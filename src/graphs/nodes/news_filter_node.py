"""资讯筛选节点 - 大模型智能筛选和排序资讯"""
import os
import json
import re
import time
import datetime
import math
import logging
from typing import List, Dict, Any
from jinja2 import Template
from langchain_core.runnables import RunnableConfig
from langgraph.runtime import Runtime
from coze_coding_utils.runtime_ctx.context import Context
from llm_client import chat_completion_with_json
from graphs.state import NewsFilterInput, NewsFilterOutput

logger = logging.getLogger(__name__)


def _extract_llm_groups(result: Any) -> tuple[List[Dict[str, Any]], List[Dict[str, Any]]]:
    """严格校验 LLM 顶层返回结构，不接受旧式列表或其他字段别名。"""
    if not isinstance(result, dict):
        raise ValueError("筛选结果必须是JSON对象")
    selected = result.get("selected")
    excluded = result.get("excluded")
    if not isinstance(selected, list) or not isinstance(excluded, list):
        raise ValueError("筛选结果必须同时包含selected和excluded数组")
    return selected, excluded


def _reconcile_filter_results(
    input_news: List[Dict[str, Any]],
    selected_news: List[Dict[str, Any]],
    excluded_news: List[Dict[str, Any]],
) -> tuple[List[Dict[str, Any]], List[Dict[str, Any]]]:
    """按输入 URL 对账，保证每条资讯恰好进入入选或筛除集合。"""
    originals = {
        str(item.get("url") or ""): item
        for item in input_news if str(item.get("url") or "")
    }
    selected: List[Dict[str, Any]] = []
    excluded: List[Dict[str, Any]] = []
    selected_urls: set[str] = set()
    excluded_urls: set[str] = set()

    for item in selected_news:
        if not isinstance(item, dict):
            continue
        url = str(item.get("url") or "")
        if not url or url not in originals or url in selected_urls:
            continue
        merged = dict(originals[url])
        merged.update(item)
        selected.append(merged)
        selected_urls.add(url)

    for item in excluded_news:
        if not isinstance(item, dict):
            continue
        url = str(item.get("url") or "")
        if not url or url not in originals or url in selected_urls or url in excluded_urls:
            continue
        merged = dict(originals[url])
        merged.update(item)
        excluded.append(merged)
        excluded_urls.add(url)

    # LLM 漏返回的项目不能静默消失：统一归入筛除集合并明确标注原因。
    for url, original in originals.items():
        if url not in selected_urls and url not in excluded_urls:
            missing = dict(original)
            missing.update({
                "relevance_score": 0.0,
                "reason": "模型未返回判定",
            })
            excluded.append(missing)
            excluded_urls.add(url)

    return selected, excluded


def _valid_score(value: Any) -> tuple[bool, float]:
    """仅接受 JSON 数值，拒绝布尔值、数字字符串、NaN、无穷和越界值。"""
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return False, 0.0
    score = float(value)
    if not math.isfinite(score) or not 0.0 <= score <= 1.0:
        return False, 0.0
    return True, score


def _reason_or(item: Dict[str, Any], default: str) -> str:
    reason = str(item.get("reason") or "").strip()
    return reason or default


def _validate_and_finalize_filter_results(
    input_news: List[Dict[str, Any]],
    selected_news: List[Dict[str, Any]],
    excluded_news: List[Dict[str, Any]],
    min_score: float,
    max_selected: int = 10,
) -> tuple[List[Dict[str, Any]], List[Dict[str, Any]]]:
    """逐条校验并形成可执行结果，最后验证集合不变量。"""
    selected, excluded = _reconcile_filter_results(
        input_news, selected_news, excluded_news)

    passed: List[Dict[str, Any]] = []
    rejected: List[Dict[str, Any]] = []

    for item in selected:
        score_ok, score = _valid_score(item.get("relevance_score"))
        normalized = dict(item)
        normalized["relevance_score"] = score
        if not score_ok:
            normalized["reason"] = "评分无效"
            rejected.append(normalized)
        elif score < min_score:
            normalized["reason"] = _reason_or(item, f"低于阈值({min_score})")
            rejected.append(normalized)
        else:
            normalized["reason"] = _reason_or(item, "达到筛选阈值")
            passed.append(normalized)

    for item in excluded:
        score_ok, score = _valid_score(item.get("relevance_score"))
        normalized = dict(item)
        normalized["relevance_score"] = score
        if not score_ok:
            normalized["reason"] = "评分无效"
        else:
            normalized["reason"] = _reason_or(item, "未达到筛选标准")
        rejected.append(normalized)

    passed.sort(key=lambda item: item["relevance_score"], reverse=True)
    overflow = passed[max_selected:]
    passed = passed[:max_selected]
    for item in overflow:
        item = dict(item)
        item["reason"] = "超出本期名额"
        rejected.append(item)

    # 最终不变量：全集不丢失、两组互斥、入选数量/阈值全部合规。
    input_urls = {
        str(item.get("url") or "") for item in input_news if str(item.get("url") or "")
    }
    selected_urls = {str(item.get("url") or "") for item in passed}
    excluded_urls = {str(item.get("url") or "") for item in rejected}
    if selected_urls & excluded_urls:
        raise RuntimeError("筛选结果不变量失败：入选与筛除集合重叠")
    if selected_urls | excluded_urls != input_urls:
        raise RuntimeError("筛选结果不变量失败：存在遗漏或未知资讯")
    if len(passed) > max_selected:
        raise RuntimeError("筛选结果不变量失败：入选数量超过上限")
    if any(item["relevance_score"] < min_score for item in passed):
        raise RuntimeError("筛选结果不变量失败：低分资讯进入入选集合")
    if any(not str(item.get("reason") or "").strip() for item in passed + rejected):
        raise RuntimeError("筛选结果不变量失败：存在空白判定理由")

    return passed, rejected


def _build_filter_failure_exclusions(
    input_news: List[Dict[str, Any]], min_score: float
) -> List[Dict[str, Any]]:
    """筛选服务失败时生成全量筛除记录，绝不绕过阈值进入下游。"""
    excluded: List[Dict[str, Any]] = []
    for original in input_news:
        item = dict(original)
        item["relevance_score"] = 0.0
        item["filter_degraded"] = True
        item["reason"] = f"筛选服务不可用，未取得可信评分（阈值{min_score}）"
        excluded.append(item)
    return excluded


def news_filter_node(state: NewsFilterInput, config: RunnableConfig, runtime: Runtime[Context]) -> NewsFilterOutput:
    """
    title: 资讯筛选
    desc: 使用大模型对去重后的资讯进行智能筛选和排序，保留高质量AI前沿资讯
    integrations: 大语言模型
    """
    deduped_news: List[Dict[str, Any]] = state.deduped_news

    if not deduped_news:
        return NewsFilterOutput(filtered_news=[])

    # 读取配置文件
    cfg_file: str = os.path.join(os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))), "..", "config", "news_filter_llm_cfg.json")
    with open(cfg_file, 'r', encoding='utf-8') as fd:
        _cfg: Dict[str, Any] = json.load(fd)

    llm_config: Dict[str, Any] = _cfg.get("config", {})
    sp: str = _cfg.get("sp", "")
    up: str = _cfg.get("up", "")

    # 渲染用户提示词
    news_json: str = json.dumps(deduped_news, ensure_ascii=False)
    up_tpl = Template(up)
    user_prompt: str = up_tpl.render({"news_list": news_json})

    temperature: float = float(llm_config.get("temperature", 0.3))
    max_tokens: int = int(llm_config.get("max_completion_tokens", 4096))

    # 分数阈值：低于阈值不进早报（可通过环境变量调整）
    try:
        min_score = float(os.getenv("FILTER_MIN_SCORE", "0.6"))
        if not math.isfinite(min_score) or not 0.0 <= min_score <= 1.0:
            raise ValueError("阈值必须在0到1之间")
    except (TypeError, ValueError) as e:
        logger.warning(f"FILTER_MIN_SCORE配置无效，回退到0.6: {e}")
        min_score = 0.6

    # 调用大模型（使用通用LLM客户端）
    excluded_news: List[Dict[str, Any]] = []
    try:
        result = chat_completion_with_json(
            system_prompt=sp,
            user_prompt=user_prompt,
            temperature=temperature,
            max_tokens=max_tokens,
        )
        selected_raw, excluded_raw = _extract_llm_groups(result)
        filtered_news, excluded_news = _validate_and_finalize_filter_results(
            deduped_news, selected_raw, excluded_raw, min_score, max_selected=10)
    except Exception as e:
        # 无法取得可信评分时不得绕过阈值放行；全部明确记为筛除，等待下轮重试。
        logger.error(f"筛选LLM调用失败，本轮资讯不放行并记录筛除原因: {e}")
        try:
            from utils.alert import send_alert
            send_alert("llm_failed", "筛选LLM不可用，本轮资讯未放行", str(e))
        except Exception:
            pass
        filtered_news = []
        excluded_news = _build_filter_failure_exclusions(deduped_news, min_score)

    # 保留筛除原因：写入日志 + 落盘（/data/reports/filter_excluded_日期.jsonl）
    if excluded_news:
        for ex in excluded_news:
            logger.info(f"筛除 [{ex.get('title', '')[:40]}] 原因: {ex.get('reason', '未说明')}")
        try:
            reports_dir = os.path.join(os.getenv("DATA_DIR", "/data"), "reports")
            os.makedirs(reports_dir, exist_ok=True)
            excl_path = os.path.join(
                reports_dir, f"filter_excluded_{datetime.date.today().isoformat()}.jsonl")
            with open(excl_path, "a", encoding="utf-8") as fd:
                for ex in excluded_news:
                    fd.write(json.dumps(ex, ensure_ascii=False) + "\n")
        except Exception as e:
            logger.warning(f"筛除记录落盘失败: {e}")

    logger.info(
        f"资讯筛选完成：{len(deduped_news)} → {len(filtered_news)} 条"
        f"（阈值 {min_score}，筛除 {len(excluded_news)} 条，原因已保留）")
    return NewsFilterOutput(filtered_news=filtered_news)
