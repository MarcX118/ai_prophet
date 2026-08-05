import importlib
import os
import sys
import tempfile
from datetime import datetime
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))


def main():
    temp_dir = tempfile.mkdtemp(prefix="ai-prophet-test-")
    os.environ["DATA_DIR"] = temp_dir
    os.environ["DATABASE_URL"] = f"sqlite:///{temp_dir}/test.db"

    database = importlib.import_module("database")
    database.init_database()
    sources = database.get_news_sources()
    assert any("reddit.com/r/MachineLearning" in row["url"] for row in sources)
    assert any("aclanthology.org/papers/index.xml" in row["url"] for row in sources)
    assert any("blog.icml.cc/feed" in row["url"] for row in sources)
    assert any("blog.neurips.cc/feed" in row["url"] for row in sources)
    tags = database.get_content_tags(active_only=True)
    assert len(tags) >= 30

    original_ids = [row["id"] for row in sources]
    assert database.reorder_news_sources(list(reversed(original_ids)))
    reordered_ids = [row["id"] for row in database.get_news_sources()]
    assert reordered_ids == list(reversed(original_ids))

    collector = importlib.import_module("graphs.nodes.news_collect_node")
    xml = """<?xml version="1.0"?><feed xmlns="http://www.w3.org/2005/Atom">
      <entry><title>Neural Network for Vision</title><link href="https://example.com/paper"/>
      <summary>A reinforcement learning paper.</summary><published>2026-07-01T12:00:00Z</published>
      <author><name>Alice</name></author><author><name>Bob</name></author></entry></feed>"""
    parsed = collector._parse_rss_xml(xml, "ACL Anthology Papers", 10)
    assert parsed[0]["authors"] == "Alice、Bob"
    assert parsed[0]["published_at"].startswith("2026-07-01")
    assigned = collector._assign_tags(parsed[0], tags)
    assert "学术论文" in assigned and "神经网络" in assigned and "强化学习" in assigned
    assert collector._filter_incremental_items(parsed, "2026-06-30T00:00:00+00:00") == parsed
    assert collector._filter_incremental_items(parsed, "2026-07-02T00:00:00+00:00") == []

    row_id = database.insert_news_pool({
        "title": parsed[0]["title"], "url": parsed[0]["url"], "source": parsed[0]["site_name"],
        "authors": parsed[0]["authors"], "tags": assigned,
        "published_at": parsed[0]["published_at"], "news_date": "2026-07-01",
    })
    saved = database.get_news_pool(limit=1)[0]
    assert saved["id"] == row_id and saved["authors"] == "Alice、Bob"
    assert "神经网络" in saved["tags"] and str(saved["published_at"]).startswith("2026-07-01")

    source = next(row for row in sources if "aclanthology.org" in row["url"])
    database.record_source_collection(1, source, "failed", 0, "HTTP 429", datetime.now())
    failed_source = next(row for row in database.get_news_sources() if row["id"] == source["id"])
    assert failed_source["last_fetched"] is None
    database.record_source_collection(2, source, "success", 1, "", datetime.now())
    successful_source = next(row for row in database.get_news_sources() if row["id"] == source["id"])
    assert successful_source["last_fetched"] is not None
    success_cursor = successful_source["last_fetched"]
    with database.get_db() as db:
        from sqlalchemy import text
        db.execute(text("UPDATE news_sources SET last_fetched='2099-01-01 00:00:00' WHERE id=:id"),
                   {"id": source["id"]})
    database._repair_source_success_cursors()
    repaired_source = next(row for row in database.get_news_sources() if row["id"] == source["id"])
    assert repaired_source["last_fetched"] == success_cursor
    summary = database.get_source_collection_summary()
    acl = next(row for row in summary if row["source_name"] == source["name"])
    assert acl["status"] == "success" and acl["item_count"] == 1

    database.insert_review_queue(0, "news", {
        "url": "https://example.com/rejected", "title": "Rejected AI News",
        "site_name": "test", "audit_reason": "test",
    })
    with database.get_db() as db:
        db.execute(text("UPDATE review_queue SET status='rejected' WHERE url=:url"),
                   {"url": "https://example.com/rejected"})
    dedup = importlib.import_module("graphs.nodes.news_dedup_node")
    historical_urls, _ = dedup._get_historical_urls_and_titles()
    assert "https://example.com/rejected" in historical_urls

    scheduler = importlib.import_module("scheduler")
    daily = scheduler.validate_collection_schedule({"mode": "daily", "time": "08:30"})
    assert daily["mode"] == "daily" and daily["time"] == "08:30"
    weekly = scheduler.validate_collection_schedule({"mode": "weekly", "time": "10:00", "weekday": 6})
    assert weekly["weekday"] == 6
    scheduler._news_task_lock.acquire()
    try:
        assert scheduler._run_news_task("incremental_collect", {"trigger_source": "test"}) is None
    finally:
        scheduler._news_task_lock.release()
    runs = database.get_task_runs(limit=1)["items"]
    assert runs[0]["status"] == "partial" and "已有资讯任务" in runs[0]["error_msg"]

    assert database.add_news_source("待删除测试源", "https://delete.example/feed", "rss")
    deleted_source = next(row for row in database.get_news_sources() if row["name"] == "待删除测试源")
    database.insert_news_pool({
        "title": "即将隐藏的资讯", "url": "https://delete.example/news/1",
        "source": "待删除测试源",
    })
    database.record_source_collection(99, deleted_source, "success", 1, "", datetime.now())
    assert any(row["source"] == "待删除测试源" for row in database.get_news_pool())
    assert any(row["source_name"] == "待删除测试源" for row in database.get_source_collection_summary())
    assert database.delete_news_source(deleted_source["id"])
    assert not any(row["source"] == "待删除测试源" for row in database.get_news_pool())
    assert not any(row["source_name"] == "待删除测试源" for row in database.get_source_collection_summary())
    print("collection metadata tests passed")


if __name__ == "__main__":
    main()
