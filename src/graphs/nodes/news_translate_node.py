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


def _translate_batch(
    items: List[Dict[str, Any]], system_prompt: str, user_prompt_template: str,
    temperature: float, max_tokens: int,
) -> List[Dict[str, Any]]:
    """调用模型翻译一批资讯并规范化返回结构。"""
    user_prompt = Template(user_prompt_template).render({
        "filtered_news": json.dumps(items, ensure_ascii=False),
    })
    result = chat_completion_with_json(
        system_prompt=system_prompt,
        user_prompt=user_prompt,
        temperature=temperature,
        max_tokens=max_tokens,
    )
    return _translation_items(result)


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

    temperature: float = float(llm_config.get("temperature", 0.2))
    max_tokens: int = int(llm_config.get("max_completion_tokens", 8192))

    # 先整批翻译；对模型漏项或不完整项再单独重试，翻译失败不应转嫁给人工内容审核。
    translated_news: List[Dict[str, Any]] = []
    try:
        translated_news = _translate_batch(filtered_news, sp, up, temperature, max_tokens)
    except Exception as e:
        logger.warning(f"翻译LLM整批调用失败，将逐条重试: {e}")

    enriched_news = _reconcile_translations(filtered_news, translated_news)
    for retry in range(2):
        missing_urls = {
            str(item.get("url") or "")
            for item in enriched_news if item.get("translation_degraded")
        }
        if not missing_urls:
            break
        missing_items = [
            item for item in filtered_news if str(item.get("url") or "") in missing_urls
        ]
        logger.warning("发现 %s 条翻译不完整，执行第 %s 次逐项补译", len(missing_items), retry + 1)
        for item in missing_items:
            try:
                translated_news.extend(
                    _translate_batch([item], sp, up, temperature, max_tokens)
                )
            except Exception as error:
                logger.warning("资讯补译失败 (%s): %s", item.get("url", ""), error)
        # 后返回的补译结果应覆盖整批调用中的不完整结果。
        latest_by_url: Dict[str, Dict[str, Any]] = {}
        for translated in translated_news:
            url = str(translated.get("url") or "").strip()
            if url:
                latest_by_url[url] = translated
        enriched_news = _reconcile_translations(filtered_news, list(latest_by_url.values()))

    degraded_items = [item for item in enriched_news if item.get("translation_degraded")]
    if degraded_items:
        urls = "、".join(str(item.get("url") or "未知URL") for item in degraded_items[:3])
        raise RuntimeError(
            f"AI翻译在整批调用和逐项重试后仍有 {len(degraded_items)} 条不完整：{urls}"
        )
    translated_for_audit = [
        {**item, "title": item["title_cn"], "snippet": item["snippet_cn"]}
        for item in enriched_news
    ]

    logger.info("翻译完成并按URL对账：输入 %s 条，完整输出 %s 条", len(filtered_news), len(enriched_news))
    return NewsTranslateOutput(translated_news=translated_for_audit, filtered_news=enriched_news)
