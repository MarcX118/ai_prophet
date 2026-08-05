"""敏感词检测节点 - 从数据库读取词库进行匹配，支持位置定位"""
import os
import json
import re
import time
import datetime
import logging
from typing import List, Dict, Any
from langchain_core.runnables import RunnableConfig
from langgraph.runtime import Runtime
from coze_coding_utils.runtime_ctx.context import Context
from graphs.state import (
    NewsPrecheckInput,
    NewsPrecheckOutput,
    SensitiveCheckInput,
    SensitiveCheckOutput,
)

logger = logging.getLogger(__name__)

# 高风险分类由词库 category 驱动；保留词面集合兼容存量数据中分类不规范的记录。
HIGH_RISK_CATEGORIES: set = {
    "political", "politics", "porn", "pornographic", "violence", "vice",
    "fraud", "illegal",
}
HIGH_RISK_WORDS: set = {
    "违禁", "非法", "颠覆国家", "分裂国家", "邪教", "毒品", "枪支", "暴力恐怖",
}


def _load_active_words() -> List[Dict[str, Any]]:
    """从数据库加载所有启用的敏感词（带分类）"""
    try:
        from database import get_sensitive_words
        all_words: List[Dict[str, Any]] = get_sensitive_words()
        return [w for w in all_words if int(w.get("is_active", 1)) == 1]
    except Exception as e:
        logger.error(f"加载敏感词库失败: {e}")
        raise RuntimeError("敏感词库读取失败") from e


def _check_sensitive(text: str, words: List[Dict[str, Any]]) -> Dict[str, Any]:
    """检查文本中是否包含敏感词（返回命中词 + 字符位置）

    返回:
      {
        "has_sensitive": bool,
        "matched_words": [str, ...],   # 命中的词（去重）
        "matches": [{                   # 每个命中位置的详情
          "word": str,
          "start": int,                # 起始字符下标
          "end": int,                  # 结束字符下标（开区间）
          "category": str
        }, ...],
        "level": "通过" | "存疑" | "有害"
      }
    """
    if not text or not words:
        return {"has_sensitive": False, "matched_words": [], "matches": [], "level": "通过"}

    matched_set: set = set()
    matches: List[Dict[str, Any]] = []
    text_lower: str = text.lower()

    for w in words:
        word: str = str(w.get("word", "")).strip()
        if not word:
            continue
        word_lower: str = word.lower()
        start: int = 0
        while True:
            idx: int = text_lower.find(word_lower, start)
            if idx < 0:
                break
            matched_set.add(word)
            matches.append({
                "word": word,
                "start": idx,
                "end": idx + len(word),
                "category": str(w.get("category", "general")),
            })
            start = idx + len(word)  # 允许重叠命中

    if not matched_set:
        return {"has_sensitive": False, "matched_words": [], "matches": [], "level": "通过"}

    level: str = "存疑"
    for match in matches:
        category = str(match.get("category", "general")).strip().lower()
        if category in HIGH_RISK_CATEGORIES or match.get("word") in HIGH_RISK_WORDS:
            level = "有害"
            break

    return {
        "has_sensitive": True,
        "matched_words": sorted(matched_set),
        "matches": matches,
        "level": level,
    }


def _build_audit_item(
    item: Dict[str, Any], result: Dict[str, Any], *, word_load_failed: bool = False
) -> Dict[str, Any]:
    """将匹配结果合并回原资讯，保留后续审核需要的完整快照。"""
    audit_level = result["level"]
    if word_load_failed and audit_level == "通过":
        audit_level = "存疑"
    reasons: List[str] = []
    if result["matches"]:
        positions = "、".join(
            f'{match["word"]}[{match["start"]}:{match["end"]}]'
            for match in result["matches"]
        )
        reasons.append(f"命中敏感词及位置：{positions}")
    if word_load_failed:
        reasons.append("敏感词库读取失败，已按安全策略转人工审核")
    return {
        **item,
        "audit_level": audit_level,
        "audit_reason": "；".join(reasons),
        "matched_words": result["matched_words"],
        "matches": result["matches"],
        "has_sensitive": result["has_sensitive"],
    }


def news_precheck_node(
    state: NewsPrecheckInput, config: RunnableConfig, runtime: Runtime[Context]
) -> NewsPrecheckOutput:
    """在LLM筛选排序前完成规则预检：通过继续、存疑转审、有害剔除。"""
    try:
        words = _load_active_words()
        word_load_failed = False
    except Exception:
        words = []
        word_load_failed = True

    passed_items: List[Dict[str, Any]] = []
    review_items: List[Dict[str, Any]] = []
    blocked_items: List[Dict[str, Any]] = []

    for index, item in enumerate(state.deduped_news):
        combined_text = f'{item.get("title", "")} {item.get("snippet", "")}'
        audit_item = _build_audit_item(
            item, _check_sensitive(combined_text, words),
            word_load_failed=word_load_failed,
        )
        level = audit_item["audit_level"]
        if level == "通过":
            passed_items.append(item)
        elif level == "存疑":
            url = str(item.get("url") or f"collected://precheck/{index}")
            audit_item["url"] = url
            snapshot = {
                **audit_item,
                "news_url": url,
                "review_status": "pending",
                "item_type": "news",
            }
            try:
                from database import get_review_queue_by_url, insert_review_queue
                existing = get_review_queue_by_url(url)
                if existing:
                    audit_item["id"] = existing.get("id", 0)
                else:
                    audit_item["id"] = insert_review_queue(
                        news_id=0,
                        item_type="news",
                        content_snapshot=snapshot,
                        trigger_reason=audit_item["audit_reason"],
                    )
            except Exception as error:
                logger.warning(f"预检存疑项写入审核队列失败: {error}")
            review_items.append(audit_item)
            blocked_items.append(audit_item)
        else:
            blocked_items.append(audit_item)

    if blocked_items:
        try:
            from database import record_content_audits
            index = {str(item.get("url") or ""): item for item in state.deduped_news}
            record_content_audits(blocked_items, index)
        except Exception as error:
            logger.warning(f"预检结果写入内容审计失败: {error}")

    logger.info(
        "排序前内容预检完成：通过%d条，存疑%d条，有害%d条",
        len(passed_items), len(review_items),
        sum(1 for item in blocked_items if item["audit_level"] == "有害"),
    )
    return NewsPrecheckOutput(
        deduped_news=passed_items,
        precheck_review_items=review_items,
    )


def sensitive_check_node(state: SensitiveCheckInput, config: RunnableConfig, runtime: Runtime[Context]) -> SensitiveCheckOutput:
    """
    title: 敏感词检测
    desc: 从数据库加载敏感词库，对筛选后的资讯进行敏感词筛查，标记通过/存疑/有害（含命中位置）
    """
    translated_news: List[Dict[str, Any]] = state.translated_news
    word_load_failed = False
    try:
        words: List[Dict[str, Any]] = _load_active_words()
    except Exception:
        # 安全规则不可用时必须 fail-closed：整批转人工，不允许静默放行。
        words = []
        word_load_failed = True
    logger.info(f"敏感词检测：当前词库 {len(words)} 个词")

    audit_results: List[Dict[str, Any]] = []

    for item in translated_news:
        title: str = item.get("title", "")
        snippet: str = item.get("snippet", "")
        combined_text: str = f"{title} {snippet}"

        result: Dict[str, Any] = _check_sensitive(combined_text, words)
        translation_degraded = bool(item.get("translation_degraded"))
        audit_level = result["level"]
        if (translation_degraded or word_load_failed) and audit_level == "通过":
            audit_level = "存疑"
        reasons: List[str] = []
        if result["matches"]:
            positions = "、".join(
                f'{m["word"]}[{m["start"]}:{m["end"]}]'
                for m in result["matches"]
            )
            reasons.append(f"命中敏感词及位置：{positions}")
        if translation_degraded:
            reasons.append("中文翻译不完整，已保留原资讯并转人工审核")
        if word_load_failed:
            reasons.append("敏感词库读取失败，已按安全策略转人工审核")
        audit_item: Dict[str, Any] = {
            "title": title,
            "url": item.get("url", ""),
            "snippet": snippet,
            "audit_level": audit_level,
            "audit_reason": "；".join(reasons),
            "translation_degraded": translation_degraded,
            "matched_words": result["matched_words"],
            "matches": result["matches"],
            "has_sensitive": result["has_sensitive"],
        }
        audit_results.append(audit_item)

    flagged: int = sum(1 for r in audit_results if r["has_sensitive"])
    logger.info(f"敏感词检测完成：共 {len(audit_results)} 条，命中 {flagged} 条")
    return SensitiveCheckOutput(audit_results=audit_results)
