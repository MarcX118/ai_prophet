import scheduler
from graphs.nodes import news_collect_node


def test_collection_status_treats_successful_empty_sources_as_success(monkeypatch):
    monkeypatch.setattr(
        scheduler.database,
        "get_source_collection_run_stats",
        lambda run_id: {"total": 3, "succeeded": 3, "failed": 0},
    )

    status, message, stats = scheduler._collection_status(10)

    assert status == "success"
    assert message == ""
    assert stats["succeeded"] == 3


def test_collection_status_only_reports_partial_for_real_source_failures(monkeypatch):
    monkeypatch.setattr(
        scheduler.database,
        "get_source_collection_run_stats",
        lambda run_id: {"total": 4, "succeeded": 3, "failed": 1},
    )

    status, message, _ = scheduler._collection_status(11)

    assert status == "partial"
    assert message == "1/4 个资讯源请求失败"


def test_collection_status_fails_only_when_no_source_succeeds(monkeypatch):
    monkeypatch.setattr(
        scheduler.database,
        "get_source_collection_run_stats",
        lambda run_id: {"total": 2, "succeeded": 0, "failed": 2},
    )

    status, message, _ = scheduler._collection_status(12)

    assert status == "failed"
    assert message == "全部 2 个资讯源请求失败"


def test_valid_empty_rss_response_is_a_successful_empty_result(monkeypatch):
    monkeypatch.setattr(
        news_collect_node,
        "_http_get",
        lambda *args, **kwargs: "<?xml version='1.0'?><rss><channel></channel></rss>",
    )

    items = news_collect_node._fetch_rss_source(
        {"name": "暂无更新的源", "url": "https://example.com/feed", "max_items": 10},
        timeout=5,
    )

    assert items == []
