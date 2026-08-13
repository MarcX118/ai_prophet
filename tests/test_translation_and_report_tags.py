import datetime
import os

from pypdf import PdfReader

from graphs.nodes.daily_report_gen_node import _report_items
import pytest

from graphs.nodes import news_translate_node as translate_module
from graphs.nodes.news_translate_node import _reconcile_translations
from graphs.nodes.sensitive_check_node import sensitive_check_node
from doc_gen import generate_daily_report_pdf


def test_translation_reconciles_by_url_and_never_drops_input():
    originals = [
        {
            "title": "First paper",
            "snippet": "First abstract",
            "url": "https://example.com/first",
            "site_name": "Example",
            "authors": "Alice",
            "tags": ["学术论文", "神经网络"],
        },
        {
            "title": "Second industry update",
            "snippet": "Company news",
            "url": "https://example.com/second",
            "tags": ["行业动态", "计算机视觉"],
        },
    ]
    translations = [
        {"title": "未知额外资讯", "snippet": "应被忽略", "url": "https://unknown.test"},
        {"title": "第一篇论文", "snippet": "这是第一篇论文的核心摘要。", "url": "https://example.com/first"},
    ]

    result = _reconcile_translations(originals, translations)

    assert [item["url"] for item in result] == [item["url"] for item in originals]
    assert len(result) == len(originals)
    assert result[0]["title_cn"] == "第一篇论文"
    assert result[0]["authors"] == "Alice"
    assert result[0]["keywords"] == ["学术论文", "神经网络"]
    assert result[1]["translation_degraded"] is True
    assert "原文摘要" in result[1]["snippet_cn"]
    assert result[1]["keywords"] == ["行业动态", "计算机视觉"]


def test_daily_report_uses_controlled_tags_as_keywords(tmp_path, monkeypatch):
    class State:
        filtered_news = [{
            "title_cn": "行业资讯标题",
            "snippet_cn": "这是一条不采用问题方法结论结构的行业核心摘要。",
            "url": "https://example.com/news",
            "site_name": "Example",
            "tags": ["行业动态", "计算机视觉"],
            "importance": "high",
            "relevance_score": 0.9,
        }]
        audit_results = []

    items = _report_items(State())
    assert items[0]["tags"] == ["行业动态", "计算机视觉"]

    monkeypatch.setattr("doc_gen.REPORTS_DIR", str(tmp_path))
    path = generate_daily_report_pdf(items, datetime.datetime(2026, 8, 3, 9, 0))
    try:
        assert os.path.basename(path) == "每日AI早报-2026.08.03-090000-000000.pdf"
        text = "\n".join(page.extract_text() or "" for page in PdfReader(path).pages)
        assert "行业动态" in text
        assert "计算机视觉" in text
        assert "问题—方法—结论" not in text
        assert "聚焦最重要的 AI 动态" not in text
    finally:
        if os.path.exists(path):
            os.remove(path)


def test_translation_degradation_is_not_treated_as_content_suspicion(monkeypatch):
    class State:
        translated_news = [{
            "title": "AI资讯｜Untranslated title",
            "snippet": "原文摘要：Untranslated summary",
            "url": "https://example.com/degraded",
            "translation_degraded": True,
        }]

    monkeypatch.setattr("graphs.nodes.sensitive_check_node._load_active_words", lambda: [])
    output = sensitive_check_node(State(), None, None)
    assert output.audit_results[0]["audit_level"] == "通过"
    assert "翻译" not in output.audit_results[0]["audit_reason"]


def test_translation_retries_missing_item_instead_of_sending_it_to_review(monkeypatch):
    class State:
        filtered_news = [{
            "title": "English title",
            "snippet": "English summary",
            "url": "https://example.com/retry",
            "tags": [],
        }]

    responses = [[], [{
        "title": "完整中文标题",
        "snippet": "这是补译后的完整中文摘要。",
        "url": "https://example.com/retry",
    }]]
    monkeypatch.setattr(
        translate_module, "_translate_batch", lambda *args, **kwargs: responses.pop(0)
    )

    output = translate_module.news_translate_node(State(), None, None)

    assert output.filtered_news[0]["translation_degraded"] is False
    assert output.filtered_news[0]["title_cn"] == "完整中文标题"


def test_translation_fails_after_retries_remain_incomplete(monkeypatch):
    class State:
        filtered_news = [{
            "title": "English title",
            "snippet": "English summary",
            "url": "https://example.com/fail",
            "tags": [],
        }]

    monkeypatch.setattr(translate_module, "_translate_batch", lambda *args, **kwargs: [])

    with pytest.raises(RuntimeError, match="AI翻译.*仍有 1 条不完整"):
        translate_module.news_translate_node(State(), None, None)
