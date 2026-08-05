"""资讯翻译节点 - 将英文AI资讯翻译为专业中文"""
import os
import json
import re
import time
import datetime
import logging
from typing import List, Dict, Any
from jinja2 import Template
from langchain_core.runnables import RunnableConfig
from langgraph.runtime import Runtime
from coze_coding_utils.runtime_ctx.context import Context
from llm_client import chat_completion_with_json
from graphs.state import NewsTranslateInput, NewsTranslateOutput

logger = logging.getLogger(__name__)


def _has_chinese(value: Any) -> bool:
    return bool(re.search(r"[\u4e00-\u9fff]", str(value or "")))


def _controlled_tags(value: Any) -> List[str]:
    """规范化采集阶段从受控标签库选出的标签，禁止用 LLM 临时关键词替代。"""
    if isinstance(value, str):
        try:
            parsed = json.loads(value)
            value = parsed if isinstance(parsed, list) else [value]
        except (json.JSONDecodeError, TypeError):
            value = re.split(r"[,，、|]", value)
    if not isinstance(value, list):
        return []
    tags: List[str] = []
    for tag in value:
        clean = str(tag or "").strip()
        if clean and clean not in tags:
            tags.append(clean)
    return tags


def _translation_items(result: Any) -> List[Dict[str, Any]]:
    items = result.get("items") if isinstance(result, dict) else result
    return [item for item in items if isinstance(item, dict)] if isinstance(items, list) else []


def _reconcile_translations(
    original_items: List[Dict[str, Any]], translated_items: List[Dict[str, Any]]
) -> List[Dict[str, Any]]:
    """按 URL 一一对账，保证不因模型重排、漏项或额外返回而串条/漏条。"""
    translations_by_url: Dict[str, Dict[str, Any]] = {}
    valid_urls = {str(item.get("url") or "").strip() for item in original_items}
    for translated in translated_items:
        url = str(translated.get("url") or "").strip()
        if url and url in valid_urls and url not in translations_by_url:
            translations_by_url[url] = translated

    reconciled: List[Dict[str, Any]] = []
    for original in original_items:
        enriched = dict(original)
        url = str(original.get("url") or "").strip()
        translated = translations_by_url.get(url, {})
        original_title = str(original.get("title") or "").strip()
        original_snippet = str(original.get("snippet") or "").strip()
        title_cn = str(translated.get("title") or "").strip()
        snippet_cn = str(translated.get("snippet") or "").strip()
        title_valid = _has_chinese(title_cn)
        snippet_valid = _has_chinese(snippet_cn)

        # LLM 不可用时不伪造译文；保留原文并明确标识降级，且仍保证每条输入均有输出。
        enriched["title_cn"] = title_cn if title_valid else f"AI资讯｜{original_title or '无标题'}"
        enriched["snippet_cn"] = snippet_cn if snippet_valid else f"原文摘要：{original_snippet or '暂无摘要'}"
        enriched["translation_degraded"] = not (title_valid and snippet_valid)
        tags = _controlled_tags(original.get("tags"))
        enriched["tags"] = tags
        enriched["keywords"] = tags  # 兼容旧字段；值只来自受控标签库
        reconciled.append(enriched)
    return reconciled


def news_translate_node(state: NewsTranslateInput, config: RunnableConfig, runtime: Runtime[Context]) -> NewsTranslateOutput:
    """
    title: 专业翻译
    desc: 将英文AI资讯翻译为专业中文，技术术语首次出现时附英文原词，同时将翻译结果回填到filtered_news中
    integrations: 大语言模型
    """
    filtered_news: List[Dict[str, Any]] = state.filtered_news

    if not filtered_news:
        return NewsTranslateOutput(translated_news=[], filtered_news=[])

    # 读取配置文件
    cfg_file: str = os.path.join(os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))), "..", "config", "news_translate_llm_cfg.json")
    with open(cfg_file, 'r', encoding='utf-8') as fd:
        _cfg: Dict[str, Any] = json.load(fd)

    llm_config: Dict[str, Any] = _cfg.get("config", {})
    sp: str = _cfg.get("sp", "")
    up: str = _cfg.get("up", "")

    # 渲染用户提示词
    news_json: str = json.dumps(filtered_news, ensure_ascii=False)
    up_tpl = Template(up)
    user_prompt: str = up_tpl.render({"filtered_news": news_json})

    temperature: float = float(llm_config.get("temperature", 0.2))
    max_tokens: int = int(llm_config.get("max_completion_tokens", 8192))

    # 调用大模型
    translated_news: List[Dict[str, Any]] = []
    try:
        result = chat_completion_with_json(
            system_prompt=sp,
            user_prompt=user_prompt,
            temperature=temperature,
            max_tokens=max_tokens,
        )
        translated_news = _translation_items(result)
    except Exception as e:
        logger.warning(f"翻译LLM调用失败，使用原文: {e}")

    enriched_news = _reconcile_translations(filtered_news, translated_news)
    translated_for_audit = [
        {**item, "title": item["title_cn"], "snippet": item["snippet_cn"]}
        for item in enriched_news
    ]

    degraded = sum(bool(item.get("translation_degraded")) for item in enriched_news)
    logger.info("翻译完成并按URL对账：输入 %s 条，输出 %s 条，降级 %s 条", len(filtered_news), len(enriched_news), degraded)
    return NewsTranslateOutput(translated_news=translated_for_audit, filtered_news=enriched_news)
