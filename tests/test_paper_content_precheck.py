import asyncio
from io import BytesIO

import pytest
from fastapi import HTTPException, UploadFile

import main


def _upload(filename="paper.pdf"):
    return UploadFile(filename=filename, file=BytesIO(b"%PDF-test"))


def test_harmful_paper_is_rejected_before_file_save(tmp_path, monkeypatch):
    monkeypatch.setattr(main, "DATA_DIR", str(tmp_path))
    monkeypatch.setattr(main, "_extract_pdf_text", lambda content: "正文包含危险词")
    monkeypatch.setattr(
        "graphs.nodes.sensitive_check_node._load_active_words",
        lambda: [{"word": "危险词", "category": "violence", "is_active": 1}],
    )
    monkeypatch.setattr(main.database, "record_content_audits", lambda items: None)
    monkeypatch.setattr(
        main.database,
        "create_paper_task",
        lambda **kwargs: (_ for _ in ()).throw(AssertionError("有害内容不得创建任务")),
    )

    with pytest.raises(HTTPException) as error:
        asyncio.run(main.api_upload_paper(_upload(), "测试论文", {"id": 1, "username": "user"}))

    assert error.value.status_code == 400
    assert "已阻止上传" in error.value.detail
    assert not (tmp_path / "papers").exists()


def test_suspicious_paper_waits_for_manual_review(tmp_path, monkeypatch):
    monkeypatch.setattr(main, "DATA_DIR", str(tmp_path))
    monkeypatch.setattr(main, "_extract_pdf_text", lambda content: "正文包含待核实词")
    monkeypatch.setattr(
        "graphs.nodes.sensitive_check_node._load_active_words",
        lambda: [{"word": "待核实词", "category": "other", "is_active": 1}],
    )
    monkeypatch.setattr(main.database, "record_content_audits", lambda items: None)
    created = []
    queued = []
    monkeypatch.setattr(
        main.database,
        "create_paper_task",
        lambda **kwargs: created.append(kwargs) or 12,
    )
    monkeypatch.setattr(
        main.database,
        "insert_review_queue",
        lambda **kwargs: queued.append(kwargs["content_snapshot"]) or 34,
    )

    response = asyncio.run(
        main.api_upload_paper(_upload(), "测试论文", {"id": 1, "username": "user"})
    )

    assert response.status_code == 202
    assert created[0]["status"] == "pending_review"
    assert queued[0]["item_type"] == "paper"
    assert queued[0]["paper_task_id"] == 12
    assert (tmp_path / "papers").is_dir()


def test_image_only_pdf_is_fail_closed_to_manual_review(tmp_path, monkeypatch):
    monkeypatch.setattr(main, "DATA_DIR", str(tmp_path))
    monkeypatch.setattr(main, "_extract_pdf_text", lambda content: "")
    monkeypatch.setattr(
        "graphs.nodes.sensitive_check_node._load_active_words", lambda: [])
    monkeypatch.setattr(main.database, "record_content_audits", lambda items: None)
    created = []
    monkeypatch.setattr(
        main.database,
        "create_paper_task",
        lambda **kwargs: created.append(kwargs) or 20,
    )
    monkeypatch.setattr(main.database, "insert_review_queue", lambda **kwargs: 21)

    response = asyncio.run(
        main.api_upload_paper(_upload(), "扫描论文", {"id": 1, "username": "user"})
    )

    assert response.status_code == 202
    assert created[0]["status"] == "pending_review"
