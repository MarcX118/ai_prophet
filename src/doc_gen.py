"""PDF 报告生成工具。

使用 ReportLab 直接排版，避免依赖 Office/LibreOffice 转换；中文正文与数学符号
分别使用适合的字体，并对 Markdown、常见 LaTeX 上下标及独立公式做轻量转换。
"""
from __future__ import annotations

import datetime
import html
import logging
import os
import re
from typing import Any, Dict, List, Optional, Sequence

from reportlab.lib import colors
from reportlab.lib.enums import TA_CENTER, TA_JUSTIFY, TA_LEFT
from reportlab.lib.pagesizes import A4
from reportlab.lib.styles import ParagraphStyle, getSampleStyleSheet
from reportlab.lib.units import mm
from reportlab.pdfbase import pdfmetrics
from reportlab.pdfbase.cidfonts import UnicodeCIDFont
from reportlab.pdfbase.ttfonts import TTFont
from reportlab.platypus import (
    HRFlowable,
    KeepTogether,
    PageBreak,
    Paragraph,
    SimpleDocTemplate,
    Spacer,
    Table,
    TableStyle,
)

logger = logging.getLogger(__name__)

DATA_DIR = os.environ.get("DATA_DIR", "/data")
REPORTS_DIR = os.path.join(DATA_DIR, "reports")
os.makedirs(REPORTS_DIR, exist_ok=True)

BODY_FONT = "AIProphetCJK"
BODY_FONT_BOLD = "AIProphetCJKBold"
MATH_FONT = "AIProphetMath"
_FONTS_REGISTERED = False


def _first_existing(paths: Sequence[str]) -> Optional[str]:
    return next((path for path in paths if os.path.isfile(path)), None)


def _register_fonts() -> None:
    """注册跨平台字体；容器使用文泉驿/DejaVu，本机优先使用微软雅黑。"""
    global _FONTS_REGISTERED
    if _FONTS_REGISTERED:
        return

    regular = _first_existing([
        "/usr/share/fonts/truetype/wqy/wqy-zenhei.ttc",
        "/usr/share/fonts/opentype/noto/NotoSansCJK-Regular.ttc",
        r"C:\Windows\Fonts\msyh.ttc",
        r"C:\Windows\Fonts\simsun.ttc",
    ])
    bold = _first_existing([
        r"C:\Windows\Fonts\msyhbd.ttc",
        r"C:\Windows\Fonts\simhei.ttf",
        regular or "",
    ])
    math_font = _first_existing([
        "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf",
        r"C:\Windows\Fonts\DejaVuSans.ttf",
        r"C:\Windows\Fonts\arial.ttf",
    ])

    try:
        if regular:
            pdfmetrics.registerFont(TTFont(BODY_FONT, regular, subfontIndex=0))
            pdfmetrics.registerFont(TTFont(BODY_FONT_BOLD, bold or regular, subfontIndex=0))
        else:
            pdfmetrics.registerFont(UnicodeCIDFont("STSong-Light"))
            globals()["BODY_FONT"] = "STSong-Light"
            globals()["BODY_FONT_BOLD"] = "STSong-Light"
    except Exception as exc:
        logger.warning("中文字体注册失败，使用 PDF 内置中文字体: %s", exc)
        pdfmetrics.registerFont(UnicodeCIDFont("STSong-Light"))
        globals()["BODY_FONT"] = "STSong-Light"
        globals()["BODY_FONT_BOLD"] = "STSong-Light"

    try:
        if math_font:
            pdfmetrics.registerFont(TTFont(MATH_FONT, math_font))
        else:
            globals()["MATH_FONT"] = BODY_FONT
    except Exception as exc:
        logger.warning("数学字体注册失败，使用正文字体: %s", exc)
        globals()["MATH_FONT"] = BODY_FONT

    _FONTS_REGISTERED = True


def _styles() -> Dict[str, ParagraphStyle]:
    _register_fonts()
    base = getSampleStyleSheet()
    return {
        "body": ParagraphStyle(
            "BodyCN", parent=base["BodyText"], fontName=BODY_FONT,
            fontSize=10.5, leading=17, textColor=colors.HexColor("#334155"),
            alignment=TA_JUSTIFY, wordWrap="CJK", spaceAfter=7,
        ),
        "small": ParagraphStyle(
            "SmallCN", parent=base["BodyText"], fontName=BODY_FONT,
            fontSize=8.5, leading=13, textColor=colors.HexColor("#64748B"), wordWrap="CJK",
        ),
        "title": ParagraphStyle(
            "TitleCN", parent=base["Title"], fontName=BODY_FONT_BOLD,
            fontSize=22, leading=31, alignment=TA_CENTER,
            textColor=colors.HexColor("#1E40AF"), wordWrap="CJK", spaceAfter=8,
        ),
        "h1": ParagraphStyle(
            "H1CN", parent=base["Heading1"], fontName=BODY_FONT_BOLD,
            fontSize=16, leading=24, textColor=colors.HexColor("#1E40AF"),
            wordWrap="CJK", spaceBefore=14, spaceAfter=8,
        ),
        "h2": ParagraphStyle(
            "H2CN", parent=base["Heading2"], fontName=BODY_FONT_BOLD,
            fontSize=13, leading=20, textColor=colors.HexColor("#1E293B"),
            wordWrap="CJK", spaceBefore=11, spaceAfter=6,
        ),
        "h3": ParagraphStyle(
            "H3CN", parent=base["Heading3"], fontName=BODY_FONT_BOLD,
            fontSize=11.5, leading=18, textColor=colors.HexColor("#334155"),
            wordWrap="CJK", spaceBefore=8, spaceAfter=5,
        ),
        "formula": ParagraphStyle(
            "Formula", parent=base["BodyText"], fontName=MATH_FONT,
            fontSize=11, leading=19, alignment=TA_CENTER,
            textColor=colors.HexColor("#0F172A"), spaceBefore=7, spaceAfter=9,
        ),
        "quote": ParagraphStyle(
            "QuoteCN", parent=base["BodyText"], fontName=BODY_FONT,
            fontSize=9.5, leading=16, leftIndent=10 * mm, rightIndent=5 * mm,
            borderColor=colors.HexColor("#CBD5E1"), borderWidth=1,
            borderPadding=(5, 8, 5, 8), backColor=colors.HexColor("#F8FAFC"),
            textColor=colors.HexColor("#475569"), wordWrap="CJK", spaceAfter=8,
        ),
        "list": ParagraphStyle(
            "ListCN", parent=base["BodyText"], fontName=BODY_FONT,
            fontSize=10.5, leading=17, leftIndent=7 * mm, firstLineIndent=-4 * mm,
            textColor=colors.HexColor("#334155"), wordWrap="CJK", spaceAfter=4,
        ),
    }


_GREEK = {
    "alpha": "α", "beta": "β", "gamma": "γ", "delta": "δ", "epsilon": "ε",
    "theta": "θ", "lambda": "λ", "mu": "μ", "pi": "π", "rho": "ρ",
    "sigma": "σ", "tau": "τ", "phi": "φ", "psi": "ψ", "omega": "ω",
    "Gamma": "Γ", "Delta": "Δ", "Theta": "Θ", "Lambda": "Λ", "Sigma": "Σ",
    "Phi": "Φ", "Psi": "Ψ", "Omega": "Ω",
}
_OPERATORS = {
    "times": "×", "cdot": "·", "pm": "±", "leq": "≤", "geq": "≥",
    "neq": "≠", "approx": "≈", "infty": "∞", "sum": "∑", "prod": "∏",
    "int": "∫", "partial": "∂", "nabla": "∇", "rightarrow": "→",
    "leftarrow": "←", "leftrightarrow": "↔", "in": "∈", "notin": "∉",
}


def _latex_to_markup(expression: str) -> str:
    """将常见 LaTeX 变成 ReportLab 可排版的 Unicode/上下标标记。"""
    value = expression.strip()
    value = re.sub(
        r"\\frac\s*\{([^{}]+)\}\s*\{([^{}]+)\}",
        lambda m: f"<super>{html.escape(m.group(1))}</super>⁄<sub>{html.escape(m.group(2))}</sub>",
        value,
    )
    value = re.sub(r"\\sqrt\s*\{([^{}]+)\}", r"√(\1)", value)
    for command, symbol in {**_GREEK, **_OPERATORS}.items():
        value = value.replace(f"\\{command}", symbol)
    value = value.replace("\\left", "").replace("\\right", "")
    value = re.sub(r"\^\{([^{}]+)\}", r"<super>\1</super>", value)
    value = re.sub(r"_\{([^{}]+)\}", r"<sub>\1</sub>", value)
    value = re.sub(r"\^([A-Za-z0-9+\-])", r"<super>\1</super>", value)
    value = re.sub(r"_([A-Za-z0-9+\-])", r"<sub>\1</sub>", value)
    value = value.replace("\\,", " ").replace("\\;", " ").replace("\\ ", " ")
    value = re.sub(r"\\(?:mathrm|mathbf|text)\s*\{([^{}]+)\}", r"\1", value)
    value = value.replace("{", "").replace("}", "")
    # 保留上面生成的安全标签，同时转义公式中可能出现的 XML 字符。
    placeholders: List[str] = []
    def protect(match: re.Match[str]) -> str:
        placeholders.append(match.group(0))
        return f"@@TAG{len(placeholders) - 1}@@"
    value = re.sub(r"</?(?:super|sub)>", protect, value)
    value = html.escape(value)
    for index, tag in enumerate(placeholders):
        value = value.replace(f"@@TAG{index}@@", tag)
    return f'<font name="{MATH_FONT}">{value}</font>'


def _inline_markup(text: Any) -> str:
    """转义正文并处理链接、强调和行内公式。"""
    raw = str(text or "").strip()
    tokens: List[str] = []

    def stash(value: str) -> str:
        tokens.append(value)
        return f"@@TOKEN{len(tokens) - 1}@@"

    raw = re.sub(r"\$([^$\n]+)\$", lambda m: stash(_latex_to_markup(m.group(1))), raw)
    raw = re.sub(
        r"\[([^\]]+)\]\((https?://[^)]+)\)",
        lambda m: stash(f'<link href="{html.escape(m.group(2), quote=True)}" color="#2563EB">{html.escape(m.group(1))}</link>'),
        raw,
    )
    value = html.escape(raw)
    value = re.sub(r"\*\*([^*]+)\*\*", rf'<font name="{BODY_FONT_BOLD}">\1</font>', value)
    value = re.sub(r"(?<!\*)\*([^*]+)\*(?!\*)", r"<i>\1</i>", value)
    value = re.sub(r"`([^`]+)`", rf'<font name="{MATH_FONT}" backColor="#F1F5F9">\1</font>', value)
    for index, token in enumerate(tokens):
        value = value.replace(f"@@TOKEN{index}@@", token)
    return value


def _sanitize_report_text(value: Any) -> str:
    """移除面向模型的说明性文案，避免其进入最终早报。"""
    text = str(value or "")
    blocked = (
        "聚焦最重要的 AI 动态：中文标题、核心摘要、受控标签、原始链接",
        "聚焦最重要的AI动态：中文标题、核心摘要、受控标签、原始链接",
    )
    for phrase in blocked:
        text = text.replace(phrase, "")
    return text.strip()


def _page_footer(canvas, document) -> None:
    canvas.saveState()
    canvas.setStrokeColor(colors.HexColor("#E2E8F0"))
    canvas.line(20 * mm, 14 * mm, A4[0] - 20 * mm, 14 * mm)
    canvas.setFont(BODY_FONT, 8)
    canvas.setFillColor(colors.HexColor("#94A3B8"))
    canvas.drawString(20 * mm, 9 * mm, "AI先知情报智能体")
    canvas.drawRightString(A4[0] - 20 * mm, 9 * mm, f"第 {document.page} 页")
    canvas.restoreState()


def _pdf_document(filepath: str, title: str) -> SimpleDocTemplate:
    return SimpleDocTemplate(
        filepath, pagesize=A4, title=title, author="AI先知情报智能体",
        leftMargin=18 * mm, rightMargin=18 * mm, topMargin=18 * mm, bottomMargin=20 * mm,
    )


def generate_daily_report_pdf(items: List[Dict[str, Any]], generated_at: datetime.datetime) -> str:
    """生成适合企微阅读的 TOP 10 PDF 早报。"""
    styles = _styles()
    # 同一天可能存在定时、手动补发等多次正式推送。文件名必须唯一，
    # 否则后一次生成会覆盖前一次 PDF，历史记录也会因 filename 唯一键被更新。
    filename = f"每日AI早报-{generated_at:%Y.%m.%d-%H%M%S-%f}.pdf"
    filepath = os.path.join(REPORTS_DIR, filename)
    story: List[Any] = [
        Paragraph("AI先知 · 每日AI早报", styles["title"]),
        Paragraph(f"{generated_at:%Y年%m月%d日}", ParagraphStyle(
            "DailySubtitle", parent=styles["small"], alignment=TA_CENTER, spaceAfter=12,
        )),
        HRFlowable(width="100%", thickness=1, color=colors.HexColor("#BFDBFE"), spaceAfter=10),
    ]

    for index, item in enumerate(items, 1):
        title = _sanitize_report_text(item.get("title") or "无标题")
        summary = _sanitize_report_text(item.get("summary") or "暂无摘要。")
        source = _sanitize_report_text(item.get("source") or "原始来源")
        tags = [_sanitize_report_text(tag) for tag in (item.get("tags") or [])]
        tags = [tag for tag in tags if tag]
        url = str(item.get("url") or "").strip()

        card: List[Any] = [
            Paragraph(
                f'<font color="#2563EB">{index:02d}</font>  {_inline_markup(title)}',
                styles["h2"],
            ),
            Paragraph(_inline_markup(summary), styles["body"]),
        ]
        if tags:
            card.append(Paragraph(
                f'<font name="{BODY_FONT_BOLD}" color="#475569">关键词：</font>'
                + " · ".join(_inline_markup(tag) for tag in tags[:6]),
                styles["small"],
            ))
        source_line = f'<font color="#64748B">{_inline_markup(source)}</font>'
        if url:
            source_line += f'　<link href="{html.escape(url, quote=True)}" color="#2563EB">查看原文 ↗</link>'
        card.append(Paragraph(source_line, styles["small"]))
        story.extend([
            KeepTogether(card),
            Spacer(1, 4 * mm),
            HRFlowable(width="100%", thickness=0.45, color=colors.HexColor("#E2E8F0")),
            Spacer(1, 2 * mm),
        ])

    _pdf_document(filepath, f"每日AI早报 {generated_at:%Y-%m-%d}").build(
        story, onFirstPage=_page_footer, onLaterPages=_page_footer,
    )
    logger.info("每日早报 PDF 已生成: %s", filepath)
    return filepath


def _table_flowable(rows: List[List[str]], styles: Dict[str, ParagraphStyle], available_width: float) -> Table:
    column_count = max(len(row) for row in rows)
    normalized = [row + [""] * (column_count - len(row)) for row in rows]
    cells = [[Paragraph(_inline_markup(cell), styles["small"]) for cell in row] for row in normalized]
    table = Table(cells, colWidths=[available_width / column_count] * column_count, repeatRows=1)
    table.setStyle(TableStyle([
        ("BACKGROUND", (0, 0), (-1, 0), colors.HexColor("#DBEAFE")),
        ("TEXTCOLOR", (0, 0), (-1, 0), colors.HexColor("#1E3A8A")),
        ("FONTNAME", (0, 0), (-1, 0), BODY_FONT_BOLD),
        ("GRID", (0, 0), (-1, -1), 0.4, colors.HexColor("#CBD5E1")),
        ("VALIGN", (0, 0), (-1, -1), "TOP"),
        ("LEFTPADDING", (0, 0), (-1, -1), 6),
        ("RIGHTPADDING", (0, 0), (-1, -1), 6),
        ("TOPPADDING", (0, 0), (-1, -1), 5),
        ("BOTTOMPADDING", (0, 0), (-1, -1), 5),
    ]))
    return table


def _markdown_story(markdown_content: str, styles: Dict[str, ParagraphStyle], available_width: float) -> List[Any]:
    lines = markdown_content.splitlines()
    story: List[Any] = []
    i = 0
    while i < len(lines):
        line = lines[i].strip()
        if not line:
            i += 1
            continue
        if line in ("---", "***", "___"):
            story.append(HRFlowable(width="100%", thickness=0.6, color=colors.HexColor("#CBD5E1"), spaceBefore=5, spaceAfter=8))
            i += 1
            continue
        if line.startswith("$$") or line.startswith("\\["):
            closing = "$$" if line.startswith("$$") else "\\]"
            expression = line[2:]
            if expression.endswith(closing) and len(expression) > len(closing):
                expression = expression[:-len(closing)]
                i += 1
            else:
                parts = [expression]
                i += 1
                while i < len(lines) and closing not in lines[i]:
                    parts.append(lines[i].strip())
                    i += 1
                if i < len(lines):
                    parts.append(lines[i].split(closing, 1)[0].strip())
                    i += 1
                expression = " ".join(parts)
            story.append(Paragraph(_latex_to_markup(expression), styles["formula"]))
            continue
        heading = re.match(r"^(#{1,3})\s+(.+)$", line)
        if heading:
            level = len(heading.group(1))
            story.append(Paragraph(_inline_markup(heading.group(2)), styles["h1" if level == 1 else f"h{level}"]))
            i += 1
            continue
        if "|" in line and i + 1 < len(lines) and re.match(r"^\s*\|?\s*:?-+", lines[i + 1]):
            rows = [[cell.strip() for cell in line.strip("|").split("|")]]
            i += 2
            while i < len(lines) and "|" in lines[i]:
                rows.append([cell.strip() for cell in lines[i].strip().strip("|").split("|")])
                i += 1
            story.extend([_table_flowable(rows, styles, available_width), Spacer(1, 3 * mm)])
            continue
        if line.startswith(">"):
            quote_lines: List[str] = []
            while i < len(lines) and lines[i].strip().startswith(">"):
                quote_lines.append(lines[i].strip().lstrip("> "))
                i += 1
            story.append(Paragraph(_inline_markup(" ".join(quote_lines)), styles["quote"]))
            continue
        list_item = re.match(r"^(?:[-*+] |(\d+)\.\s+)(.+)$", line)
        if list_item:
            bullet = f"{list_item.group(1)}." if list_item.group(1) else "•"
            story.append(Paragraph(f"{bullet}　{_inline_markup(list_item.group(2))}", styles["list"]))
            i += 1
            continue

        paragraph_lines = [line]
        i += 1
        while i < len(lines) and lines[i].strip() and not re.match(
            r"^(#{1,3})\s+|^>|^\$\$|^\\\[|^(?:[-*+] |\d+\.\s+)|^(?:---|\*\*\*|___)$",
            lines[i].strip(),
        ):
            if "|" in lines[i] and i + 1 < len(lines) and re.match(r"^\s*\|?\s*:?-+", lines[i + 1]):
                break
            paragraph_lines.append(lines[i].strip())
            i += 1
        story.append(Paragraph(_inline_markup(" ".join(paragraph_lines)), styles["body"]))
    return story


def generate_pdf_from_markdown(markdown_content: str, title: str) -> str:
    """将 Markdown 论文精析生成统一字体、公式增强排版的 PDF。"""
    styles = _styles()
    safe_title = re.sub(r"[^\w\-.]+", "_", title, flags=re.UNICODE).strip("_") or "paper_report"
    filepath = os.path.join(REPORTS_DIR, f"{safe_title}.pdf")
    document = _pdf_document(filepath, title)
    story = _markdown_story(markdown_content, styles, document.width)
    document.build(story, onFirstPage=_page_footer, onLaterPages=_page_footer)
    logger.info("论文精析 PDF 已生成: %s", filepath)
    return filepath


def generate_report_html(title: str, content: str) -> str:
    """生成 HTML 报告（兼容保留）。"""
    now = datetime.datetime.now().strftime("%Y%m%d_%H%M%S")
    filepath = os.path.join(REPORTS_DIR, f"{title}_{now}.html")
    with open(filepath, "w", encoding="utf-8") as report_file:
        report_file.write(f"<!doctype html><meta charset='utf-8'><title>{html.escape(title)}</title>{content}")
    return filepath
