import asyncio
from datetime import datetime

import pytest
from fastapi import HTTPException
from sqlalchemy import create_engine, text
from sqlalchemy.orm import sessionmaker

import database
import main


def _isolated_database(tmp_path, monkeypatch):
    engine = create_engine(
        f"sqlite:///{tmp_path / 'papers.db'}",
        connect_args={"check_same_thread": False},
    )
    monkeypatch.setattr(database, "engine", engine)
    monkeypatch.setattr(
        database,
        "SessionLocal",
        sessionmaker(autocommit=False, autoflush=False, bind=engine),
    )
    database._init_sqlite()
    return engine


def test_database_paper_query_filters_owner_username_date_and_status(tmp_path, monkeypatch):
    _isolated_database(tmp_path, monkeypatch)
    with database.get_db() as db:
        db.execute(text("""
            INSERT INTO paper_tasks
                (user_id, username, title, original_filename, paper_path, status, created_at)
            VALUES
                (1, 'alice', '视觉模型', 'a.pdf', '/tmp/a.pdf', 'completed', '2026-08-01 09:00:00'),
                (2, 'bob', '语言模型', 'b.pdf', '/tmp/b.pdf', 'failed', '2026-08-10 09:00:00'),
                (1, 'alice', '语言智能体', 'c.pdf', '/tmp/c.pdf', 'completed', '2026-08-12 09:00:00')
        """))

    own = database.query_paper_tasks(user_id=1, page_size=10)
    assert own["total"] == 2
    assert {item["username"] for item in own["items"]} == {"alice"}

    filtered = database.query_paper_tasks(
        username="bob", title="语言", date_from="2026-08-05",
        date_to="2026-08-11", status="failed", page_size=10,
    )
    assert filtered["total"] == 1
    assert filtered["items"][0]["username"] == "bob"


def test_list_permissions_force_personal_roles_to_their_own_tasks(monkeypatch):
    calls = []
    monkeypatch.setattr(
        main.database,
        "query_paper_tasks",
        lambda **kwargs: calls.append(kwargs) or {
            "items": [], "total": 0, "page": 1, "page_size": 20, "pages": 1,
        },
    )

    reviewer_result = asyncio.run(main.api_get_paper_tasks(
        username="other", user={"id": 7, "role": "reviewer"},
    ))
    assert reviewer_result["can_view_all"] is False
    assert calls[-1]["user_id"] == 7
    assert calls[-1]["username"] == ""

    admin_result = asyncio.run(main.api_get_paper_tasks(
        username="alice", user={"id": 8, "role": "admin"},
    ))
    assert admin_result["can_view_all"] is True
    assert calls[-1]["user_id"] is None
    assert calls[-1]["username"] == "alice"


def test_report_inline_and_attachment_headers_are_distinct(tmp_path, monkeypatch):
    reports_dir = tmp_path / "reports"
    reports_dir.mkdir()
    report = reports_dir / "analysis.pdf"
    report.write_bytes(b"%PDF-1.4\n%%EOF")
    monkeypatch.setattr(main, "DATA_DIR", str(tmp_path))
    monkeypatch.setattr(main.database, "get_paper_task", lambda task_id: {
        "id": task_id, "user_id": 1, "title": "测试报告",
        "status": "completed", "report_path": str(report),
    })
    user = {"id": 1, "role": "individual"}

    inline = asyncio.run(main.api_get_paper_report(1, "inline", user))
    attachment = asyncio.run(main.api_get_paper_report(1, "attachment", user))

    assert inline.media_type == "application/pdf"
    assert inline.headers["content-disposition"].startswith("inline;")
    assert attachment.headers["content-disposition"].startswith("attachment;")


def test_report_and_delete_reject_cross_user_access(monkeypatch):
    monkeypatch.setattr(main.database, "get_paper_task", lambda task_id: {
        "id": task_id, "user_id": 2, "status": "completed", "report_path": "x.pdf",
    })
    user = {"id": 1, "role": "individual"}

    with pytest.raises(HTTPException) as report_error:
        asyncio.run(main.api_get_paper_report(1, "inline", user))
    with pytest.raises(HTTPException) as delete_error:
        asyncio.run(main.api_delete_paper_task(1, user))
    assert report_error.value.status_code == 403
    assert delete_error.value.status_code == 403


def test_delete_terminal_task_removes_original_and_report(tmp_path, monkeypatch):
    papers_dir = tmp_path / "papers"
    reports_dir = tmp_path / "reports"
    papers_dir.mkdir()
    reports_dir.mkdir()
    paper = papers_dir / "source.pdf"
    report = reports_dir / "report.pdf"
    paper.write_bytes(b"paper")
    report.write_bytes(b"report")
    task = {
        "id": 3, "user_id": 1, "status": "completed", "title": "论文",
        "paper_path": str(paper), "report_path": str(report),
    }
    monkeypatch.setattr(main, "DATA_DIR", str(tmp_path))
    monkeypatch.setattr(main.database, "get_paper_task", lambda task_id: task)
    monkeypatch.setattr(main.database, "delete_terminal_paper_task", lambda task_id: True)

    result = asyncio.run(main.api_delete_paper_task(3, {"id": 1, "role": "individual"}))

    assert result["success"] is True
    assert set(result["removed_files"]) == {"原始论文", "精析报告"}
    assert not paper.exists()
    assert not report.exists()


def test_delete_running_task_returns_conflict(monkeypatch):
    monkeypatch.setattr(main.database, "get_paper_task", lambda task_id: {
        "id": task_id, "user_id": 1, "status": "analyzing",
    })
    with pytest.raises(HTTPException) as error:
        asyncio.run(main.api_delete_paper_task(5, {"id": 1, "role": "individual"}))
    assert error.value.status_code == 409


def test_admin_can_delete_another_users_terminal_task(tmp_path, monkeypatch):
    monkeypatch.setattr(main, "DATA_DIR", str(tmp_path))
    monkeypatch.setattr(main.database, "get_paper_task", lambda task_id: {
        "id": task_id, "user_id": 22, "status": "failed",
        "paper_path": str(tmp_path / "papers" / "missing.pdf"), "report_path": "",
    })
    monkeypatch.setattr(main.database, "delete_terminal_paper_task", lambda task_id: True)

    result = asyncio.run(main.api_delete_paper_task(8, {"id": 3, "role": "admin"}))

    assert result["success"] is True
    assert "原始论文文件不存在" in result["cleanup_warnings"]
