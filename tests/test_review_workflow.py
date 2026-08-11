from sqlalchemy import create_engine, text
from sqlalchemy.orm import sessionmaker

import database
from graphs.nodes.daily_report_gen_node import _report_items


def _isolated_database(tmp_path, monkeypatch):
    engine = create_engine(
        f"sqlite:///{tmp_path / 'review.db'}",
        connect_args={"check_same_thread": False},
    )
    monkeypatch.setattr(database, "engine", engine)
    monkeypatch.setattr(
        database,
        "SessionLocal",
        sessionmaker(autocommit=False, autoflush=False, bind=engine),
    )
    database._init_sqlite()
    with database.get_db() as db:
        db.execute(text("""
            INSERT INTO users (id, username, password_hash, role)
            VALUES (1, 'reviewer1', 'x', 'reviewer')
        """))
    return engine


def test_frontend_review_approval_preserves_content_and_enters_pending_pool(tmp_path, monkeypatch):
    engine = _isolated_database(tmp_path, monkeypatch)
    snapshot = {
        "news_url": "https://example.com/reviewed",
        "title": "Original title",
        "title_cn": "人工通过的中文标题",
        "snippet": "Original summary",
        "snippet_cn": "这是审核通过后应进入早报的中文摘要。",
        "site_name": "测试资讯源",
        "authors": "Alice",
        "tags": ["人工智能", "行业动态"],
        "published_at": "2026-08-01T10:00:00+08:00",
        "relevance_score": 0.88,
        "audit_level": "存疑",
        "audit_reason": "需要人工确认来源",
    }
    review_id = database.insert_review_queue(0, "news", snapshot, snapshot["audit_reason"])

    assert database.review_action(review_id, "approve", "人工复核确认通过", 1) is True
    assert database.review_action(review_id, "approve", "重复提交", 1) is False

    pending = database.get_review_approved_pending()
    assert len(pending) == 1
    assert pending[0]["title"] == "人工通过的中文标题"
    assert pending[0]["summary"] == "这是审核通过后应进入早报的中文摘要。"
    assert pending[0]["source"] == "测试资讯源"
    assert pending[0]["tags"] == ["人工智能", "行业动态"]
    assert pending[0]["review_approved"] is True

    history = database.get_review_history(status="approved")
    assert history[0]["id"] == review_id
    assert history[0]["reviewer"] == "reviewer1"
    assert history[0]["audit_reason"] == "需要人工确认来源"

    with engine.connect() as conn:
        stored = conn.execute(text("""
            SELECT review_approved, is_pushed FROM news_pool
            WHERE url = 'https://example.com/reviewed'
        """)).fetchone()
    assert tuple(stored) == (1, 0)


def test_approved_pending_item_is_prioritized_in_next_report():
    class State:
        filtered_news = [
            {
                "title_cn": f"本轮资讯{i}",
                "snippet_cn": f"本轮摘要{i}",
                "url": f"https://example.com/current/{i}",
                "importance": "high",
                "relevance_score": 1.0,
            }
            for i in range(10)
        ]
        audit_results = []

    approved = [{
        "id": 99,
        "title": "人工通过资讯",
        "summary": "人工通过摘要",
        "url": "https://example.com/approved",
        "source": "测试资讯源",
        "review_approved": True,
        "importance": "high",
        "relevance_score": 0.1,
    }]

    items = _report_items(State(), approved)

    assert len(items) == 10
    assert items[0]["url"] == "https://example.com/approved"
    assert sum(item["url"] == "https://example.com/approved" for item in items) == 1


def test_paper_review_approval_releases_waiting_task(tmp_path, monkeypatch):
    engine = _isolated_database(tmp_path, monkeypatch)
    with database.get_db() as db:
        result = db.execute(text("""
            INSERT INTO paper_tasks
                (user_id, username, title, original_filename, paper_path,
                 status, progress, progress_msg, created_at, updated_at)
            VALUES
                (1, 'user1', '待审论文', 'paper.pdf', '/tmp/paper.pdf',
                 'pending_review', 0, '等待人工审核', datetime('now'), datetime('now'))
        """))
        task_id = int(result.lastrowid)
    snapshot = {
        "news_url": f"paper://task/{task_id}",
        "title": "待审论文",
        "item_type": "paper",
        "paper_task_id": task_id,
        "audit_level": "存疑",
        "audit_reason": "存在待核实内容",
    }
    review_id = database.insert_review_queue(
        task_id, "paper", snapshot, snapshot["audit_reason"])

    assert database.review_action(review_id, "approve", "人工确认论文可以分析", 1) is True

    with engine.connect() as conn:
        task = conn.execute(text(
            "SELECT status, progress_msg FROM paper_tasks WHERE id=:id"
        ), {"id": task_id}).fetchone()
        news_count = conn.execute(text("SELECT COUNT(*) FROM news_pool")).fetchone()[0]
    assert tuple(task) == ("pending", "审核通过，等待处理")
    assert news_count == 0


def test_hourly_report_does_not_consume_review_approved_pending(monkeypatch):
    from graphs.nodes import daily_report_gen_node as report_module

    class State:
        workflow_mode = "hourly_collect"
        filtered_news = [{
            "title": "增量采集资讯",
            "summary": "该内容不能生成或覆盖早报。",
            "url": "https://example.com/incremental",
        }]
        audit_results = [{
            "url": "https://example.com/incremental",
            "audit_level": "通过",
            "fact_check": "通过",
        }]

    monkeypatch.setattr(
        report_module,
        "get_review_approved_pending",
        lambda limit: (_ for _ in ()).throw(AssertionError("增量流程不应读取人工待发池")),
    )
    monkeypatch.setattr(
        report_module,
        "_report_items",
        lambda *args, **kwargs: (_ for _ in ()).throw(AssertionError("增量流程不应构建早报内容")),
    )

    output = report_module.daily_report_gen_node(State(), None, None)
    assert output.daily_report_url == ""


def test_multiple_pushed_reports_on_same_day_are_kept_separately(tmp_path, monkeypatch):
    _isolated_database(tmp_path, monkeypatch)
    monkeypatch.setattr(database, "DATA_DIR", str(tmp_path))
    reports_dir = tmp_path / "reports"
    reports_dir.mkdir()
    filenames = [
        "每日AI早报-2026.08.11-090000-000001.pdf",
        "每日AI早报-2026.08.11-093000-000002.pdf",
    ]
    for index, filename in enumerate(filenames, start=1):
        (reports_dir / filename).write_bytes(b"%PDF-1.4\n" + bytes([index]))
        saved = database.record_daily_report_pushed(
            f"/files/reports/{filename}", news_count=index,
        )
        assert saved and saved["filename"] == filename

    reports = database.get_daily_reports()
    assert len(reports) == 2
    assert {report["filename"] for report in reports} == set(filenames)


def test_source_collection_summary_is_not_mislabeled_as_audit_record(tmp_path, monkeypatch):
    _isolated_database(tmp_path, monkeypatch)
    assert database.get_source_collection_summary() == []
