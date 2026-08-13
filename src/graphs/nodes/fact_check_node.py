"""事实校验节点 - 大模型校验资讯标题与内容一致性，存疑写入审核队列，通过写入待发池"""
import os
import json
import re
import time
import datetime
import logging
from typing import List, Dict, Any, Optional
from jinja2 import Template
from langchain_core.runnables import RunnableConfig
from langgraph.runtime import Runtime
from coze_coding_utils.runtime_ctx.context import Context
from llm_client import chat_completion_with_json
from graphs.state import FactCheckInput, FactCheckOutput
from database import (
    get_review_queue_by_url,
    insert_news_pool,
    insert_review_queue,
    record_content_audits,
)

logger = logging.getLogger(__name__)


def _review_explanation(item: Dict[str, Any]) -> tuple[str, str]:
    """生成面向审核员的短原因和详细分析，避免同一句话重复展示。"""
    audit_reason = str(item.get("audit_reason") or "").strip()
    fact_reason = str(item.get("fact_reason") or "").strip()
    fact_suspicious = str(item.get("fact_check") or "") == "存疑"
    if fact_suspicious and fact_reason:
        summary = "标题与摘要的一致性或事实表述需要核实"
        analysis = fact_reason
        if audit_reason and audit_reason != fact_reason:
            analysis = f"内容规则：{audit_reason}；事实核查：{fact_reason}"
        return summary, analysis
    if item.get("matched_words"):
        return "内容命中敏感词规则，需要人工判断语境", audit_reason
    if audit_reason:
        return "内容安全规则存在存疑项，需要人工核实", audit_reason
    return "内容需要人工核实", fact_reason


def _parse_json_list(text: str) -> Optional[List[Dict[str, Any]]]:
    """增强JSON解析：处理Markdown代码块包裹、前后缀文本等情况"""
    text = text.strip()
    try:
        parsed = json.loads(text)
        if isinstance(parsed, list):
            return parsed
    except (json.JSONDecodeError, TypeError):
        pass
    code_block_patterns = [
        r'```json\s*\n?(.*?)```',
        r'```\s*\n?(.*?)```',
    ]
    for pattern in code_block_patterns:
        m = re.search(pattern, text, re.DOTALL)
        if m:
            inner = m.group(1).strip()
            try:
                parsed = json.loads(inner)
                if isinstance(parsed, list):
                    return parsed
            except (json.JSONDecodeError, TypeError):
                continue
    array_match = re.search(r'\[[\s\S]*\]', text)
    if array_match:
        try:
            parsed = json.loads(array_match.group(0))
            if isinstance(parsed, list):
                return parsed
        except (json.JSONDecodeError, TypeError):
            pass
    return None


def fact_check_node(state: FactCheckInput, config: RunnableConfig, runtime: Runtime[Context]) -> FactCheckOutput:
    """
    title: 事实校验与审核分流
    desc: 使用大模型校验资讯事实一致性，存疑内容写入审核队列，通过内容写入待发池
    integrations: 大语言模型, 数据库
    """
    audit_results: List[Dict[str, Any]] = state.audit_results
    filtered_news: List[Dict[str, Any]] = state.filtered_news
    precheck_review_items: List[Dict[str, Any]] = list(
        getattr(state, "precheck_review_items", []) or [])

    if not audit_results:
        return FactCheckOutput(
            audit_results=[],
            audit_status="存疑" if precheck_review_items else "通过",
            review_items=precheck_review_items,
        )

    # 读取配置文件
    cfg_file: str = os.path.join(os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))), "..", "config", "fact_check_llm_cfg.json")
    with open(cfg_file, 'r', encoding='utf-8') as fd:
        _cfg: Dict[str, Any] = json.load(fd)

    llm_config: Dict[str, Any] = _cfg.get("config", {})
    sp: str = _cfg.get("sp", "")
    up: str = _cfg.get("up", "")

    check_items: List[Dict[str, Any]] = [
        item for item in audit_results
        if item.get("audit_level") != "有害"
    ]

    fact_results: List[Dict[str, Any]] = []
    if check_items:
        items_json: str = json.dumps(check_items, ensure_ascii=False)
        up_tpl = Template(up)
        user_prompt: str = up_tpl.render({"audit_items": items_json})
        temperature: float = float(llm_config.get("temperature", 0.3))
        max_tokens: int = int(llm_config.get("max_completion_tokens", 4096))
        try:
            result = chat_completion_with_json(
                system_prompt=sp,
                user_prompt=user_prompt,
                temperature=temperature,
                max_tokens=max_tokens,
            )
            if isinstance(result, list):
                fact_results = result
            elif isinstance(result, dict) and "items" in result:
                fact_results = result["items"]
        except Exception as e:
            logger.error(f"事实校验LLM调用失败: {e}")

    if check_items and fact_results:
        # LLM输入已排除有害项，必须按 check_items 对齐，不能按原批次下标回填。
        for item, fc in zip(check_items, fact_results):
            if isinstance(fc, dict):
                item["fact_check"] = fc.get("fact_check", "通过")
                item["fact_reason"] = fc.get("reason", "")
    elif check_items:
        # 校验失败不放行：全部转"待核实"（存疑）进人工审核，禁止直接推送
        logger.error("事实校验不可用（LLM失败或返回为空），本批全部转待核实，不直接推送")
        try:
            from utils.alert import send_alert
            send_alert("llm_failed", "事实校验LLM不可用，本批内容已全部转人工待核实")
        except Exception:
            pass
        for item in audit_results:
            if item.get("audit_level") != "有害":
                item["fact_check"] = "存疑"
                item["fact_reason"] = "事实校验暂不可用，转人工待核实"

    # 构建 news 索引
    news_index: Dict[str, Dict[str, Any]] = {}
    for news in filtered_news:
        url: str = news.get("url", "")
        if url:
            news_index[url] = news

    try:
        record_content_audits(audit_results, news_index)
    except Exception as e:
        logger.warning(f"写入内容安全审计日志失败: {e}")

    passed_items: List[Dict[str, Any]] = []
    flagged_items: List[Dict[str, Any]] = []
    harmful_items: List[Dict[str, Any]] = []

    for item in audit_results:
        level: str = item.get("audit_level", "通过")
        fact: str = item.get("fact_check", "通过")
        if level == "有害":
            harmful_items.append(item)
        elif level == "存疑" or fact == "存疑":
            flagged_items.append(item)
        else:
            passed_items.append(item)

    now_utc = datetime.datetime.now(datetime.timezone.utc)

    # 写入数据库
    try:
        for item in passed_items:
            url: str = item.get("url", "")
            news: Dict[str, Any] = news_index.get(url, {})
            try:
                rel_score = float(news.get("relevance_score", 0.5) or 0.5)
            except (ValueError, TypeError):
                rel_score = 0.5
            # 日报关键词只允许使用采集阶段从受控标签库选出的标签。
            tags = list(news.get("tags") or [])
            kw_str = " | 关键词: " + "、".join(tags[:6]) if tags else ""
            published_at = str(news.get("published_at") or news.get("publish_time") or "")
            try:
                original_date = datetime.datetime.fromisoformat(
                    published_at.replace("Z", "+00:00")
                ).date().isoformat() if published_at else datetime.date.today().isoformat()
            except (ValueError, TypeError):
                published_at = ""
                original_date = datetime.date.today().isoformat()
            pool_data: Dict[str, Any] = {
                "url": url,
                "title": str(news.get("title_cn") or news.get("title") or item.get("title", "")),
                "summary": str(news.get("snippet_cn") or news.get("snippet", "")) + kw_str,
                "source": str(news.get("site_name", "")),
                "relevance_score": rel_score,
                "authors": str(news.get("authors") or ""),
                "tags": tags,
                "published_at": published_at,
                "news_date": original_date,
            }
            try:
                insert_news_pool(pool_data)
                logger.info(f"已写入待发池: {url[:80]}")
            except Exception as e:
                logger.warning(f"写入待发池失败: {e}")

        review_candidates = flagged_items
        for item in review_candidates:
            url: str = item.get("url", "")
            news = news_index.get(url, {})
            try:
                existing = get_review_queue_by_url(url)
                if existing:
                    item["id"] = existing.get("id", 0)
                    logger.info(f"审核队列已存在，跳过: {url[:80]}")
                    continue
            except Exception as e:
                logger.warning(f"审核队列查重失败: {e}")

            source_name: str = str(news.get("site_name", item.get("site_name", "")))
            audit_summary, audit_analysis = _review_explanation(item)
            review_data: Dict[str, Any] = {
                "news_url": url,
                "title": str(news.get("title", item.get("title", ""))),
                "title_cn": str(news.get("title_cn", "")),
                "snippet": str(news.get("snippet", "")),
                "snippet_cn": str(news.get("snippet_cn", "")),
                "site_name": source_name,
                "source": source_name,
                "authors": str(news.get("authors") or ""),
                "tags": list(news.get("tags") or []),
                "published_at": str(news.get("published_at") or news.get("publish_time") or ""),
                "importance": str(news.get("importance", "medium")),
                "relevance_score": news.get("relevance_score", 0.5),
                "audit_level": str(item.get("audit_level", "存疑")),
                "audit_reason": str(item.get("audit_reason") or item.get("fact_reason") or "内容安全规则命中"),
                "audit_summary": audit_summary,
                "audit_analysis": audit_analysis,
                "matched_words": list(item.get("matched_words") or []),
                "matches": list(item.get("matches") or []),
                "fact_check": str(item.get("fact_check") or ""),
                "fact_reason": str(item.get("fact_reason") or ""),
                "review_status": "pending",
            }
            try:
                # 修正调用：函数签名是 (news_id, item_type, content_snapshot, trigger_reason)
                # 我们没有具体的 news_id（review_queue 用 item_id 关联），传 0，content_snapshot 存完整 dict
                new_id = insert_review_queue(
                    news_id=0,
                    item_type="news",
                    content_snapshot=review_data,
                    trigger_reason=review_data.get("audit_reason", "")
                )
                item["id"] = new_id
                logger.info(f"已写入审核队列: {url[:80]}")
            except Exception as e:
                logger.warning(f"写入审核队列失败: {e}")

    except Exception as e:
        logger.error(f"数据库操作失败: {e}")

    # 仅存疑项进入人工审核；有害项自动剔除，只保留内容安全审计记录。
    review_items: List[Dict[str, Any]] = precheck_review_items + flagged_items

    if review_items:
        audit_status: str = "存疑"
    elif harmful_items:
        audit_status = "有害"
    else:
        audit_status = "通过"

    logger.info(f"事实校验完成: 通过{len(passed_items)}条, 存疑{len(flagged_items)}条, 有害{len(harmful_items)}条")
    return FactCheckOutput(
        audit_results=audit_results,
        audit_status=audit_status,
        review_items=review_items
    )
