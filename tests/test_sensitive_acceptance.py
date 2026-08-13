import json

from database import _with_audit_evidence
from graphs.graph import classify_audit
from graphs.nodes import fact_check_node as fact_module
from graphs.nodes.sensitive_check_node import (
    _check_sensitive,
    news_precheck_node,
    sensitive_check_node,
)
from graphs.nodes.wechat_push_node import _build_review_alert_card


def test_review_explanation_separates_short_reason_from_detailed_analysis():
    summary, analysis = fact_module._review_explanation({
        "audit_level": "通过",
        "audit_reason": "",
        "fact_check": "存疑",
        "fact_reason": "标题声称性能提升50%，但摘要没有提供对照实验或数据来源。",
    })

    assert summary == "标题与摘要的一致性或事实表述需要核实"
    assert "对照实验" in analysis
    assert summary != analysis


def test_sensitive_category_drives_harmful_classification_and_keeps_positions():
    result = _check_sensitive(
        "普通标题包含自定义危险词",
        [{"word": "自定义危险词", "category": "violence", "is_active": 1}],
    )

    assert result["level"] == "有害"
    assert result["matched_words"] == ["自定义危险词"]
    assert result["matches"] == [{
        "word": "自定义危险词", "start": 6, "end": 12, "category": "violence"
    }]


def test_sensitive_word_store_failure_is_fail_closed(monkeypatch):
    class State:
        translated_news = [{
            "title": "正常标题",
            "snippet": "正常摘要",
            "url": "https://example.com/fail-closed",
        }]

    monkeypatch.setattr(
        "graphs.nodes.sensitive_check_node._load_active_words",
        lambda: (_ for _ in ()).throw(RuntimeError("db unavailable")),
    )
    result = sensitive_check_node(State(), None, None).audit_results[0]

    assert result["audit_level"] == "存疑"
    assert "敏感词库读取失败" in result["audit_reason"]


def test_sensitive_hit_reason_contains_word_and_position(monkeypatch):
    class State:
        translated_news = [{
            "title": "命中测试词",
            "snippet": "摘要",
            "url": "https://example.com/hit",
        }]

    monkeypatch.setattr(
        "graphs.nodes.sensitive_check_node._load_active_words",
        lambda: [{"word": "测试词", "category": "general", "is_active": 1}],
    )
    result = sensitive_check_node(State(), None, None).audit_results[0]

    assert result["audit_level"] == "存疑"
    assert result["matched_words"] == ["测试词"]
    assert "测试词[2:5]" in result["audit_reason"]


def test_mixed_batch_blocks_only_flagged_items_and_persists_evidence(monkeypatch):
    audit_results = [
        {
            "title": "有害资讯", "url": "https://example.com/harmful",
            "audit_level": "有害", "audit_reason": "命中危险词[0:3]",
            "matched_words": ["危险词"],
            "matches": [{"word": "危险词", "start": 0, "end": 3, "category": "violence"}],
        },
        {"title": "安全资讯", "url": "https://example.com/safe", "audit_level": "通过"},
        {"title": "存疑资讯", "url": "https://example.com/suspicious", "audit_level": "存疑"},
    ]

    class State:
        filtered_news = [
            {"title": "有害资讯", "url": "https://example.com/harmful", "site_name": "测试源"},
            {"title": "安全资讯", "url": "https://example.com/safe", "site_name": "测试源"},
            {"title": "存疑资讯", "url": "https://example.com/suspicious", "site_name": "测试源"},
        ]

    State.audit_results = audit_results
    inserted_news = []
    inserted_reviews = []
    audit_log = []
    monkeypatch.setattr(fact_module, "chat_completion_with_json", lambda **kwargs: [
        {"fact_check": "通过", "reason": "一致"},
        {"fact_check": "通过", "reason": "一致"},
    ])
    monkeypatch.setattr(fact_module, "insert_news_pool", lambda item: inserted_news.append(item) or 1)
    monkeypatch.setattr(fact_module, "get_review_queue_by_url", lambda url: None)
    monkeypatch.setattr(
        fact_module, "insert_review_queue",
        lambda **kwargs: inserted_reviews.append(kwargs["content_snapshot"]) or len(inserted_reviews),
    )
    monkeypatch.setattr(
        fact_module, "record_content_audits",
        lambda items, index: audit_log.extend(items),
    )

    output = fact_module.fact_check_node(State(), None, None)

    assert [item["url"] for item in inserted_news] == ["https://example.com/safe"]
    assert {item["audit_level"] for item in inserted_reviews} == {"存疑"}
    assert len(audit_log) == 3
    assert output.audit_status == "存疑"
    assert {item["audit_level"] for item in output.review_items} == {"存疑"}


def test_harmful_routing_is_item_level():
    class DailyState:
        audit_status = "有害"
        workflow_mode = "daily_news"

    class HourlyState:
        audit_status = "有害"
        workflow_mode = "hourly_collect"

    assert classify_audit(DailyState()) == "生成早报"
    assert classify_audit(HourlyState()) == "生成早报"


def test_precheck_removes_harmful_before_ranking_and_only_queues_suspicious(monkeypatch):
    class State:
        deduped_news = [
            {"title": "正常资讯", "snippet": "安全", "url": "https://example.com/pass"},
            {"title": "待核实资讯", "snippet": "广告词", "url": "https://example.com/review"},
            {"title": "危险资讯", "snippet": "暴力词", "url": "https://example.com/harmful"},
        ]

    monkeypatch.setattr(
        "graphs.nodes.sensitive_check_node._load_active_words",
        lambda: [
            {"word": "广告词", "category": "ad", "is_active": 1},
            {"word": "暴力词", "category": "violence", "is_active": 1},
        ],
    )
    queued = []
    audited = []
    monkeypatch.setattr("database.get_review_queue_by_url", lambda url: None)
    monkeypatch.setattr(
        "database.insert_review_queue",
        lambda **kwargs: queued.append(kwargs["content_snapshot"]) or 7,
    )
    monkeypatch.setattr(
        "database.record_content_audits",
        lambda items, index: audited.extend(items),
    )

    output = news_precheck_node(State(), None, None)

    assert [item["url"] for item in output.deduped_news] == ["https://example.com/pass"]
    assert [item["audit_level"] for item in output.precheck_review_items] == ["存疑"]
    assert [item["audit_level"] for item in queued] == ["存疑"]
    assert {item["audit_level"] for item in audited} == {"存疑", "有害"}


def test_review_snapshot_and_notification_expose_sensitive_evidence():
    snapshot = {
        "audit_level": "有害",
        "audit_reason": "命中敏感词及位置：危险词[3:6]",
        "matched_words": ["危险词"],
        "matches": [{"word": "危险词", "start": 3, "end": 6, "category": "violence"}],
    }
    item = _with_audit_evidence({
        "summary": "", "fact_check_result": json.dumps(snapshot, ensure_ascii=False)
    })
    card = _build_review_alert_card({**item, "title": "测试资讯", "id": 8})

    assert item["audit_level"] == "有害"
    assert item["matches"][0]["start"] == 3
    assert "有害内容通知" in card
    assert "命中敏感词及位置" in card
