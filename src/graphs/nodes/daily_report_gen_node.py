"""每日早报生成节点：从本轮采集结果中生成 TOP 10 快速扫读 PDF。"""
import datetime
import logging
import os
import re
import json
from typing import Any, Dict, List

from coze_coding_utils.runtime_ctx.context import Context
from langchain_core.runnables import RunnableConfig
from langgraph.runtime import Runtime

from database import get_db, get_review_approved_pending, news_pool_mark_pushed
from graphs.state import DailyReportGenInput, DailyReportGenOutput
from sqlalchemy import bindparam, text

logger = logging.getLogger(__name__)


def _importance_rank(value: str) -> int:
    return {"high": 0, "medium": 1, "low": 2}.get(value.lower(), 1)


def _score(item: Dict[str, Any]) -> float:
    try:
        value = item.get("relevance_score")
        return 0.5 if value is None else float(value)
    except (TypeError, ValueError):
        return 0.5


def _one_sentence(value: str, max_length: int = 140) -> str:
    """将摘要规整为适合扫读的一句话。"""
    clean = re.sub(r"\s+", " ", str(value or "")).strip()
    clean = re.split(r"\s*[|｜]\s*关键词[:：]", clean, maxsplit=1)[0].strip()
    if not clean:
        return "暂无摘要。"
    match = re.match(r"^(.+?[。！？!?])(?:\s|$|.+)", clean)
    sentence = match.group(1) if match else clean
    if len(sentence) > max_length:
        sentence = sentence[:max_length].rstrip("，,；;：: ") + "……"
    elif sentence[-1] not in "。！？!?":
        sentence += "。"
    return sentence


def _tags(value: Any) -> List[str]:
    if isinstance(value, str):
        try:
            value = json.loads(value)
        except (json.JSONDecodeError, TypeError):
            value = re.split(r"[,，、|]", value)
    if not isinstance(value, list):
        return []
    result: List[str] = []
    for tag in value:
        clean = str(tag or "").strip()
        if clean and clean not in result:
            result.append(clean)
    return result[:6]


def _passed_urls(audit_results: List[Dict[str, Any]]) -> set[str]:
    """只保留本轮规则检测和事实核查均通过的资讯。"""
    return {
        str(item.get("url", ""))
        for item in audit_results
        if item.get("url")
        and item.get("audit_level", "通过") not in ("存疑", "有害")
        and item.get("fact_check", "通过") != "存疑"
    }


def _report_items(
    state: DailyReportGenInput,
    approved_pending: List[Dict[str, Any]] | None = None,
) -> List[Dict[str, Any]]:
    """构建 TOP 10；人工审核通过的待发项优先进入下一期早报。"""
    current_news = [dict(item) for item in state.filtered_news]
    passed = _passed_urls(state.audit_results)
    if state.audit_results:
        current_news = [item for item in current_news if str(item.get("url", "")) in passed]

    approved_news = [dict(item) for item in (approved_pending or [])]
    current_urls = {str(item.get("url") or "") for item in current_news}
    candidates = [
        item for item in approved_news
        if str(item.get("url") or "") not in current_urls
    ] + current_news

    candidates.sort(
        key=lambda item: (
            0 if item.get("review_approved") else 1,
            _importance_rank(str(item.get("importance", "medium"))),
            -_score(item),
        )
    )

    report_items: List[Dict[str, Any]] = []
    for item in candidates[:10]:
        title_cn = str(
            item.get("title_cn")
            or item.get("translated_title")
            or item.get("title")
            or "无标题"
        ).strip()
        summary = str(
            item.get("snippet_cn")
            or item.get("summary")
            or item.get("snippet")
            or ""
        )
        report_items.append({
            "id": item.get("id"),
            "title": title_cn,
            "summary": _one_sentence(summary),
            "url": str(item.get("news_url") or item.get("url") or "").strip(),
            "source": str(item.get("site_name") or item.get("source") or "").strip(),
            "tags": _tags(item.get("tags")),
            "importance": str(item.get("importance", "medium")),
            "relevance_score": _score(item),
        })
    return report_items


def _mark_report_items_pushed(items: List[Dict[str, Any]]) -> None:
    ids = [int(item["id"]) for item in items if item.get("id")]
    urls = [str(item["url"]) for item in items if item.get("url")]
    if urls:
        with get_db() as db:
            rows = db.execute(
                text("SELECT id FROM news_pool WHERE url IN :urls").bindparams(
                    bindparam("urls", expanding=True)
                ),
                {"urls": urls},
            ).fetchall()
            ids.extend(int(row[0]) for row in rows)
    if ids:
        news_pool_mark_pushed(sorted(set(ids)))


def daily_report_gen_node(
    state: DailyReportGenInput,
    config: RunnableConfig,
    runtime: Runtime[Context],
) -> DailyReportGenOutput:
    """
    title: 早报生成
    desc: 从本轮采集且审核通过的资讯中选取最重要的前十条，生成快速扫读 PDF 早报
    integrations: 本地文件存储, SQLite数据库
    """
    if getattr(state, "workflow_mode", "daily_news") == "hourly_collect":
        logger.info("增量采集流程不生成早报，跳过 PDF 生成")
        return DailyReportGenOutput(daily_report_url="")

    approved_pending = get_review_approved_pending(100)
    report_items = _report_items(state, approved_pending)
    if not report_items:
        logger.info("本轮没有审核通过的资讯，不生成早报")
        return DailyReportGenOutput(daily_report_url="")

    now = datetime.datetime.now()
    try:
        from doc_gen import generate_daily_report_pdf
        from storage import save_file_to_local

        local_path = generate_daily_report_pdf(report_items, now)
        save_file_to_local(local_path, "reports")
        report_url = f"/files/reports/{os.path.basename(local_path)}"
        _mark_report_items_pushed(report_items)
        logger.info(
            "每日早报已生成：本轮候选 %s 条，人工通过待发 %s 条，入选 TOP %s：%s",
            len(state.filtered_news), len(approved_pending), len(report_items), report_url,
        )
        return DailyReportGenOutput(daily_report_url=report_url)
    except Exception as exc:
        logger.error("早报生成失败: %s", exc, exc_info=True)
        return DailyReportGenOutput(daily_report_url="")
