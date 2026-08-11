import datetime
import os

from pypdf import PdfReader

from doc_gen import generate_daily_report_pdf, generate_pdf_from_markdown


def _pdf_text(path):
    return "\n".join(page.extract_text() or "" for page in PdfReader(path).pages)


def test_daily_report_has_required_name_and_no_prompt_copy(tmp_path, monkeypatch):
    monkeypatch.setattr("doc_gen.REPORTS_DIR", str(tmp_path))
    path = generate_daily_report_pdf([{
        "title": "模型发布",
        "summary": "聚焦最重要的 AI 动态：中文标题、核心摘要、受控标签、原始链接 新模型已经发布。",
        "source": "示例来源",
        "url": "https://example.com/news",
        "tags": ["大模型"],
    }], datetime.datetime(2026, 8, 10, 9, 0))

    assert os.path.basename(path) == "每日AI早报-2026.08.10-090000-000000.pdf"
    assert path.endswith(".pdf")
    assert "聚焦最重要的 AI 动态" not in _pdf_text(path)


def test_daily_reports_generated_on_same_day_do_not_overwrite_each_other(tmp_path, monkeypatch):
    monkeypatch.setattr("doc_gen.REPORTS_DIR", str(tmp_path))
    items = [{
        "title": "模型发布",
        "summary": "新模型已经发布。",
        "source": "示例来源",
        "url": "https://example.com/news",
        "tags": ["大模型"],
    }]

    first = generate_daily_report_pdf(items, datetime.datetime(2026, 8, 10, 9, 0, 0, 1))
    second = generate_daily_report_pdf(items, datetime.datetime(2026, 8, 10, 9, 0, 0, 2))

    assert first != second
    assert os.path.isfile(first)
    assert os.path.isfile(second)


def test_paper_report_is_pdf_and_formats_math(tmp_path, monkeypatch):
    monkeypatch.setattr("doc_gen.REPORTS_DIR", str(tmp_path))
    markdown = """# SCI论文精析报告

## 方法与公式

损失函数为 $L_{total} = L_1 + \\lambda L_2$。

$$E = mc^2$$
"""
    path = generate_pdf_from_markdown(markdown, "Paper_Analysis_20260810")

    assert path.endswith(".pdf")
    text = _pdf_text(path)
    assert "SCI论文精析报告" in text
    assert "方法与公式" in text
    assert "λ" in text
