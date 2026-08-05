"""资讯采集节点 - 支持 RSS 订阅 + API 调用 + DuckDuckGo搜索混合采集"""
import os
import json
import re
import time
import datetime
import logging
import urllib.request
import urllib.parse
import urllib.error
from typing import List, Dict, Any, Optional
from xml.etree import ElementTree as ET
from html.parser import HTMLParser
from langchain_core.runnables import RunnableConfig
from langgraph.runtime import Runtime
from coze_coding_utils.runtime_ctx.context import Context
from graphs.state import NewsCollectInput, NewsCollectOutput

logger = logging.getLogger(__name__)

# 默认配置文件路径
DEFAULT_SOURCES_CFG = os.path.join(os.getenv("COZE_WORKSPACE_PATH", ""), "assets", "news_sources_cfg.json")


class _MLStripper(HTMLParser):
    """简单HTML标签剥离器"""
    def __init__(self):
        super().__init__()
        self.reset()
        self.fed = []
    def handle_data(self, d):
        self.fed.append(d)
    def get_data(self):
        return ''.join(self.fed)


def _strip_html(html: str) -> str:
    """去除HTML标签"""
    s = _MLStripper()
    try:
        s.feed(html)
        return s.get_data()
    except Exception:
        return re.sub(r'<[^>]+>', '', html)


def _load_sources_config(custom_config: Optional[dict]) -> dict:
    """加载资讯源配置，按优先级：
    1. 显式传入的 custom_config
    2. 数据库 news_sources 表（用户在 UI 管理的源）
    3. 配置文件 assets/news_sources_cfg.json
    4. 内置兜底
    """
    if custom_config and isinstance(custom_config, dict):
        sources: Optional[list] = custom_config.get("sources")
        if sources and isinstance(sources, list) and len(sources) > 0:
            logger.info("使用自定义资讯源配置")
            return custom_config
    try:
        from database import get_news_sources as _get_db_sources
        db_sources = _get_db_sources()
        if db_sources:
            logger.info(f"从数据库加载 {len(db_sources)} 个资讯源")
            return {
                "sources": [
                    {
                        "name": s["name"],
                        "id": s.get("id"),
                        "sort_order": s.get("sort_order", 0),
                        "last_fetched": s.get("last_fetched"),
                        "type": s.get("source_type", "rss"),
                        "url": s["url"],
                        "enabled": bool(int(s.get("is_active", 1))),
                        "max_items": 10,
                        "description": f"DB source ({s.get('category', 'general')})",
                    }
                    for s in db_sources
                ],
                "global": {"max_total_items": 50, "request_timeout": 15},
            }
    except Exception as e:
        logger.warning(f"从数据库加载资讯源失败: {e}")

    try:
        with open(DEFAULT_SOURCES_CFG, "r", encoding="utf-8") as f:
            cfg: dict = json.load(f)
        logger.info(f"加载备用资讯源配置: {DEFAULT_SOURCES_CFG}")
        return cfg
    except Exception as e:
        logger.warning(f"加载备用资讯源配置失败: {e}")

    logger.warning("加载默认配置失败，使用内置默认源")
    return _get_builtin_defaults()


def _get_builtin_defaults() -> dict:
    """内置兜底配置"""
    return {
        "sources": [
            {
                "name": "arXiv CS.AI",
                "type": "rss",
                "url": "https://rss.arxiv.org/rss/cs.AI",
                "enabled": True,
                "max_items": 10,
                "description": "arXiv 人工智能领域最新论文",
            },
            {
                "name": "arXiv CS.CL",
                "type": "rss",
                "url": "https://rss.arxiv.org/rss/cs.CL",
                "enabled": True,
                "max_items": 10,
                "description": "arXiv 计算语言学/LLM领域最新论文",
            },
            {
                "name": "ACL Anthology Papers", "type": "rss",
                "url": "https://aclanthology.org/papers/index.xml", "enabled": True,
                "max_items": 10, "description": "ACL Anthology 官方最新论文",
            },
            {
                "name": "ICML Official Blog", "type": "rss",
                "url": "https://blog.icml.cc/feed/", "enabled": True,
                "max_items": 10, "description": "ICML 官方会议动态",
            },
            {
                "name": "NeurIPS Official Blog", "type": "rss",
                "url": "https://blog.neurips.cc/feed/", "enabled": True,
                "max_items": 10, "description": "NeurIPS 官方会议动态",
            },
            {
                "name": "Reddit r/MachineLearning", "type": "rss",
                "url": "https://www.reddit.com/r/MachineLearning/top.rss?t=day", "enabled": True,
                "max_items": 10, "description": "Reddit 机器学习热门讨论",
            },
            {
                "name": "Reddit r/LocalLLaMA", "type": "rss",
                "url": "https://www.reddit.com/r/LocalLLaMA/top.rss?t=day", "enabled": True,
                "max_items": 10, "description": "Reddit 本地大模型热门讨论",
            },
            {
                "name": "Hacker News",
                "type": "api",
                "url": "https://hacker-news.firebaseio.com/v0/topstories.json",
                "enabled": True,
                "max_items": 10,
                "description": "Hacker News 热门资讯",
            },
            {
                "name": "OpenAI News", "type": "rss",
                "url": "https://openai.com/news/rss.xml", "enabled": True,
                "max_items": 10, "description": "OpenAI 官方动态",
            },
            {
                "name": "36氪", "type": "rss", "url": "https://36kr.com/feed",
                "enabled": True, "max_items": 10, "description": "36氪科技资讯",
            },
            {
                "name": "InfoQ中文", "type": "rss", "url": "https://www.infoq.cn/feed.xml",
                "enabled": True, "max_items": 10, "description": "InfoQ 中文技术资讯",
            },
            {
                "name": "Google DeepMind", "type": "rss",
                "url": "https://deepmind.google/blog/rss.xml", "enabled": True,
                "max_items": 10, "description": "Google DeepMind 官方动态",
            },
            {
                "name": "GitHub AI & ML", "type": "rss",
                "url": "https://github.blog/ai-and-ml/feed/", "enabled": True,
                "max_items": 10, "description": "GitHub AI 与机器学习动态",
            },
        ],
        "global": {"max_total_items": 50, "request_timeout": 15},
    }


def _http_get(url: str, timeout: int = 15, headers: Optional[dict] = None,
              retries: int = 2, raise_on_failure: bool = False) -> Optional[str]:
    """简单HTTP GET请求，失败自动重试（共尝试 retries+1 次，间隔递增）"""
    if headers is None:
        headers = {"User-Agent": "Mozilla/5.0 (compatible; AI-Prophet/1.0)"}
    last_err: Optional[Exception] = None
    for attempt in range(retries + 1):
        try:
            req = urllib.request.Request(url, headers=headers)
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                return resp.read().decode("utf-8", errors="ignore")
        except Exception as e:
            last_err = e
            if attempt < retries:
                logger.debug(f"HTTP GET {url} 第{attempt + 1}次失败: {e}，重试中")
                time.sleep((attempt + 1) * 2)
    logger.warning(f"HTTP GET {url} 重试{retries}次后仍失败: {last_err}")
    if raise_on_failure:
        raise RuntimeError(f"HTTP请求失败：{last_err}")
    return None


def _parse_rss_xml(xml_text: str, source_name: str, max_items: int) -> List[Dict[str, Any]]:
    """解析 RSS/Atom，并尽量保留作者和原始发布时间。"""
    items: List[Dict[str, Any]] = []
    root = ET.fromstring(xml_text)

    def local_name(el: ET.Element) -> str:
        return el.tag.rsplit("}", 1)[-1].lower()

    def child_text(el: ET.Element, *names: str) -> str:
        wanted = {name.lower() for name in names}
        for child in list(el):
            if local_name(child) in wanted and child.text:
                return child.text.strip()
        return ""

    def original_time(raw: str) -> str:
        if not raw:
            return ""
        try:
            from email.utils import parsedate_to_datetime
            return parsedate_to_datetime(raw).isoformat()
        except Exception:
            try:
                return datetime.datetime.fromisoformat(raw.replace("Z", "+00:00")).isoformat()
            except Exception:
                return ""

    entries = [el for el in root.iter() if local_name(el) in {"item", "entry"}]
    for entry in entries[:max_items]:
        title = child_text(entry, "title")
        desc = child_text(entry, "description", "summary", "content", "encoded")
        link = child_text(entry, "link")
        if not link:
            links = [el for el in list(entry) if local_name(el) == "link"]
            preferred = next((el for el in links if el.get("rel", "alternate") == "alternate"), None)
            link = (preferred or (links[0] if links else None)).get("href", "") if links else ""
        author_names: List[str] = []
        for el in entry.iter():
            if local_name(el) in {"creator", "author"}:
                value = child_text(el, "name") if list(el) else (el.text or "").strip()
                if value and value not in author_names:
                    author_names.append(value)
        published = child_text(entry, "published", "pubdate", "date", "updated")
        clean_desc = _strip_html(desc)
        if title and link:
            items.append({
                "title": title.strip(), "url": link.strip(), "snippet": clean_desc[:300],
                "site_name": source_name, "publish_time": original_time(published),
                "published_at": original_time(published), "authors": "、".join(author_names),
                "summary": clean_desc, "source_type": "rss", "source_name": source_name,
            })
    return items


def _fetch_rss_source(source: dict, timeout: int) -> List[Dict[str, Any]]:
    """从 RSS 源采集资讯"""
    url: str = source.get("url", "")
    max_items: int = source.get("max_items", 10)
    source_name: str = source.get("name", url)
    
    xml_text = _http_get(url, timeout, raise_on_failure=True)
    
    items = _parse_rss_xml(xml_text, source_name, max_items)
    if not items:
        raise RuntimeError("响应成功，但未解析到有效 RSS/Atom 条目")
    logger.info(f"RSS源 [{source_name}] 采集 {len(items)} 条")
    return items


def _fetch_api_source(source: dict, timeout: int) -> List[Dict[str, Any]]:
    """从 API 源采集资讯（支持Hacker News等）"""
    url: str = source.get("url", "")
    max_items: int = source.get("max_items", 10)
    source_name: str = source.get("name", url)
    items: List[Dict[str, Any]] = []

    try:
        resp_text = _http_get(url, timeout, raise_on_failure=True)
        if not resp_text:
            return items
        data: Any = json.loads(resp_text)

        if isinstance(data, list):
            item_ids = data[:max_items]
            for item_id in item_ids:
                try:
                    detail_url = f"https://hacker-news.firebaseio.com/v0/item/{item_id}.json"
                    detail_text = _http_get(detail_url, timeout)
                    if not detail_text:
                        continue
                    detail: dict = json.loads(detail_text)
                    news_item: Dict[str, Any] = {
                        "title": detail.get("title", ""),
                        "url": detail.get("url", f"https://news.ycombinator.com/item?id={item_id}"),
                        "snippet": (detail.get("text", "") or "")[:300],
                        "site_name": source_name,
                        "publish_time": datetime.datetime.fromtimestamp(
                            detail.get("time", 0), tz=datetime.timezone.utc
                        ).isoformat(),
                        "published_at": datetime.datetime.fromtimestamp(
                            detail.get("time", 0), tz=datetime.timezone.utc
                        ).isoformat(),
                        "authors": str(detail.get("by") or ""),
                        "summary": detail.get("text", "") or "",
                        "source_type": "api",
                        "source_name": source_name,
                    }
                    items.append(news_item)
                except Exception:
                    continue

        logger.info(f"API源 [{source_name}] 采集 {len(items)} 条")
    except Exception as e:
        logger.warning(f"API源 [{source_name}] 采集失败: {e}")
        raise

    return items


def _load_tag_library() -> List[Dict[str, Any]]:
    try:
        from database import get_content_tags
        return get_content_tags(active_only=True)
    except Exception as e:
        logger.warning(f"加载标签库失败: {e}")
        return []


def _assign_tags(item: Dict[str, Any], tags: List[Dict[str, Any]]) -> List[str]:
    """从受控标签库中多维匹配，最多返回 6 个标签。"""
    haystack = " " + " ".join(str(item.get(k) or "") for k in
                                ("title", "snippet", "summary", "site_name", "url")).lower() + " "
    scored = []
    for tag in tags:
        matches = sum(1 for keyword in tag.get("keywords", []) if str(keyword).lower() in haystack)
        if matches:
            scored.append((matches, tag["name"], tag["dimension"]))
    scored.sort(key=lambda row: (-row[0], row[1]))
    selected = [name for _, name, _ in scored[:6]]
    source = str(item.get("source_name") or "").lower()
    fallback = "学术论文" if any(x in source for x in ("arxiv", "anthology", "acl")) else (
        "社区讨论" if any(x in source for x in ("reddit", "hacker news")) else "行业动态")
    valid_names = {tag["name"] for tag in tags}
    if not any(dimension == "内容类型" and name in selected for _, name, dimension in scored):
        if fallback in valid_names:
            selected.insert(0, fallback)
    if len(selected) == 1 and "人工智能" in valid_names:
        selected.append("人工智能")
    return list(dict.fromkeys(selected))[:6]


def _parse_cursor_datetime(value: Any) -> Optional[datetime.datetime]:
    if not value:
        return None
    try:
        parsed = datetime.datetime.fromisoformat(str(value).replace("Z", "+00:00"))
        if parsed.tzinfo is None:
            parsed = parsed.astimezone()
        return parsed.astimezone(datetime.timezone.utc)
    except (TypeError, ValueError):
        return None


def _filter_incremental_items(items: List[Dict[str, Any]], last_fetched: Any) -> List[Dict[str, Any]]:
    """仅保留游标之后发布的条目；缺少原始时间时保留并交给历史去重。"""
    cursor = _parse_cursor_datetime(last_fetched)
    if cursor is None:
        return items
    incremental: List[Dict[str, Any]] = []
    for item in items:
        published = _parse_cursor_datetime(item.get("published_at") or item.get("publish_time"))
        if published is None or published > cursor:
            incremental.append(item)
    return incremental


def _duckduckgo_search(query: str, max_results: int = 5) -> List[Dict[str, Any]]:
    """使用DuckDuckGo HTML搜索"""
    items: List[Dict[str, Any]] = []
    try:
        encoded_q = urllib.parse.quote(query)
        url = f"https://html.duckduckgo.com/html/?q={encoded_q}"
        html = _http_get(url, timeout=15, headers={
            "User-Agent": "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36"
        })
        if not html:
            return items
        
        # 简单正则解析DuckDuckGo HTML结果
        # 结果格式: <a class="result__a" href="...">title</a> ... <a class="result__snippet">snippet</a>
        result_blocks = re.findall(
            r'<a[^>]*class="result__a"[^>]*href="([^"]*)"[^>]*>(.*?)</a>.*?'
            r'<a[^>]*class="result__snippet"[^>]*>(.*?)</a>',
            html, re.DOTALL
        )
        
        for href, title_html, snippet_html in result_blocks[:max_results]:
            title = _strip_html(title_html).strip()
            snippet = _strip_html(snippet_html).strip()
            # DuckDuckGo使用uddg参数传递真实URL
            if "uddg=" in href:
                try:
                    from urllib.parse import parse_qs, urlparse
                    parsed = urlparse(href)
                    qs = parse_qs(parsed.query)
                    real_url = qs.get("uddg", [href])[0]
                    href = urllib.parse.unquote(real_url)
                except Exception:
                    pass
            
            if title and href:
                items.append({
                    "title": title,
                    "url": href,
                    "snippet": snippet[:300],
                    "site_name": urllib.parse.urlparse(href).netloc or "DuckDuckGo",
                    "publish_time": "",
                    "summary": snippet,
                    "source_type": "web_search",
                    "source_name": "Web搜索",
                })
    except Exception as e:
        logger.warning(f"DuckDuckGo搜索 '{query}' 失败: {e}")
    
    return items


def _fetch_web_search_source(source: dict) -> List[Dict[str, Any]]:
    """从 Web 搜索采集资讯（使用DuckDuckGo）"""
    keywords: List[str] = source.get("keywords", [])
    max_items: int = source.get("max_items", 5)
    source_name: str = source.get("name", "Web搜索")
    items: List[Dict[str, Any]] = []
    seen_urls: set = set()

    if not keywords:
        return items

    for keyword in keywords:
        try:
            results = _duckduckgo_search(keyword, max_items)
            for item in results:
                url: str = item.get("url", "")
                if url and url not in seen_urls:
                    seen_urls.add(url)
                    item["source_keyword"] = keyword
                    items.append(item)
        except Exception as e:
            logger.warning(f"Web搜索关键词 '{keyword}' 失败: {e}")

    logger.info(f"Web搜索源 [{source_name}] 采集 {len(items)} 条")
    return items


def news_collect_node(
    state: NewsCollectInput, config: RunnableConfig, runtime: Runtime[Context]
) -> NewsCollectOutput:
    """
    title: 资讯采集
    desc: 通过RSS订阅、API调用和DuckDuckGo搜索从arXiv、Hacker News等公开渠道采集AI前沿资讯，支持自定义资讯源配置
    integrations: Web搜索(DuckDuckGo)
    """
    # 加载资讯源配置
    sources_cfg: dict = _load_sources_config(state.news_sources_config)
    sources: list = sources_cfg.get("sources", [])
    global_cfg: dict = sources_cfg.get("global", {})
    max_total: int = global_cfg.get("max_total_items", 50)
    timeout: int = global_cfg.get("request_timeout", 15)

    # 过滤启用的源
    enabled_sources: list = [s for s in sources if s.get("enabled", True)]
    logger.info(f"开始采集，共 {len(enabled_sources)} 个启用的资讯源")

    all_news: List[Dict[str, Any]] = []
    seen_urls: set = set()
    tag_library = _load_tag_library()

    for source in enabled_sources:
        source_started = datetime.datetime.now()
        source_type: str = source.get("type", "")
        source_items: List[Dict[str, Any]] = []

        status, failure_reason = "success", ""
        try:
            if source_type == "rss":
                source_items = _fetch_rss_source(source, timeout)
            elif source_type == "api":
                source_items = _fetch_api_source(source, timeout)
            elif source_type == "web_search":
                source_items = _fetch_web_search_source(source)
            else:
                raise ValueError(f"不支持的资讯源类型：{source_type}")
            if not source_items:
                status, failure_reason = "failed", "请求完成，但没有返回可解析内容"
        except Exception as e:
            status, failure_reason, source_items = "failed", str(e), []
        if status == "success" and state.workflow_mode == "hourly_collect":
            before_count = len(source_items)
            source_items = _filter_incremental_items(source_items, source.get("last_fetched"))
            logger.info(
                f"增量游标 [{source.get('name', 'unknown')}] {before_count} → {len(source_items)} 条"
            )
        try:
            from database import record_source_collection
            record_source_collection(int(state.run_id or 0), source, status, len(source_items),
                                     failure_reason, source_started)
        except Exception as e:
            logger.warning(f"记录来源采集明细失败: {e}")

        # 去重
        for item in source_items:
            item["tags"] = _assign_tags(item, tag_library)
            url: str = item.get("url", "")
            if url and url not in seen_urls:
                seen_urls.add(url)
                if len(all_news) < max_total:
                    all_news.append(item)

    # 如果用户额外传了 search_keywords，追加 Web 搜索
    extra_keywords: List[str] = state.search_keywords
    if extra_keywords:
        extra_source = {
            "name": "自定义搜索",
            "type": "web_search",
            "keywords": extra_keywords,
            "max_items": 5,
            "enabled": True,
        }
        extra_items = _fetch_web_search_source(extra_source)
        for item in extra_items:
            url: str = item.get("url", "")
            if url and url not in seen_urls:
                seen_urls.add(url)
                all_news.append(item)

    logger.info(f"资讯采集完成，共获取 {len(all_news)} 条资讯（来自 {len(enabled_sources)} 个源）")
    return NewsCollectOutput(raw_news=all_news)
