"""文档生成工具 - 使用python-docx生成Word文档（替代coze_coding_dev_sdk）"""
import os
import re
import datetime
import logging
from typing import Any, Dict, Optional, List
from docx import Document
from docx.shared import Pt, Inches, RGBColor
from docx.enum.text import WD_ALIGN_PARAGRAPH
from docx.enum.table import WD_CELL_VERTICAL_ALIGNMENT
from docx.enum.style import WD_STYLE_TYPE
from docx.oxml import OxmlElement
from docx.oxml.ns import qn
from docx.opc.constants import RELATIONSHIP_TYPE as RT

logger = logging.getLogger(__name__)

DATA_DIR = os.environ.get("DATA_DIR", "/data")
REPORTS_DIR = os.path.join(DATA_DIR, "reports")
os.makedirs(REPORTS_DIR, exist_ok=True)


def _add_heading(doc: Document, text: str, level: int = 1) -> None:
    """添加标题"""
    heading = doc.add_heading(text, level=level)
    for run in heading.runs:
        run.font.name = "Microsoft YaHei"
        run.font.color.rgb = RGBColor(0x1e, 0x40, 0xaf) if level == 1 else RGBColor(0x33, 0x33, 0x33)


def _add_paragraph(doc: Document, text: str, bold: bool = False, italic: bool = False,
                   color: Optional[tuple] = None, font_size: int = 11) -> None:
    """添加段落"""
    p = doc.add_paragraph()
    run = p.add_run(text)
    run.font.name = "Microsoft YaHei"
    run.font.size = Pt(font_size)
    run.bold = bold
    run.italic = italic
    if color:
        run.font.color.rgb = RGBColor(*color)


def _add_separator(doc: Document) -> None:
    """添加分隔线"""
    p = doc.add_paragraph()
    run = p.add_run("─" * 60)
    run.font.color.rgb = RGBColor(0xcc, 0xcc, 0xcc)
    run.font.size = Pt(8)


def _set_run_font(run, name: str = "Microsoft YaHei", size: int = 11,
                  bold: bool = False, color: Optional[tuple] = None) -> None:
    run.font.name = name
    run._element.rPr.rFonts.set(qn("w:eastAsia"), name)
    run.font.size = Pt(size)
    run.bold = bold
    if color:
        run.font.color.rgb = RGBColor(*color)


def _shade_cell(cell, fill: str) -> None:
    tc_pr = cell._tc.get_or_add_tcPr()
    shading = OxmlElement("w:shd")
    shading.set(qn("w:fill"), fill)
    tc_pr.append(shading)


def _set_cell_margins(cell, top: int = 150, start: int = 180,
                      bottom: int = 150, end: int = 180) -> None:
    tc = cell._tc
    tc_pr = tc.get_or_add_tcPr()
    tc_mar = tc_pr.first_child_found_in("w:tcMar")
    if tc_mar is None:
        tc_mar = OxmlElement("w:tcMar")
        tc_pr.append(tc_mar)
    for margin, value in (("top", top), ("start", start), ("bottom", bottom), ("end", end)):
        node = tc_mar.find(qn(f"w:{margin}"))
        if node is None:
            node = OxmlElement(f"w:{margin}")
            tc_mar.append(node)
        node.set(qn("w:w"), str(value))
        node.set(qn("w:type"), "dxa")


def _add_hyperlink(paragraph, text: str, url: str) -> None:
    relationship_id = paragraph.part.relate_to(url, RT.HYPERLINK, is_external=True)
    hyperlink = OxmlElement("w:hyperlink")
    hyperlink.set(qn("r:id"), relationship_id)
    run_node = OxmlElement("w:r")
    run_props = OxmlElement("w:rPr")
    color = OxmlElement("w:color")
    color.set(qn("w:val"), "2563EB")
    underline = OxmlElement("w:u")
    underline.set(qn("w:val"), "single")
    run_props.extend((color, underline))
    run_node.append(run_props)
    text_node = OxmlElement("w:t")
    text_node.text = text
    run_node.append(text_node)
    hyperlink.append(run_node)
    paragraph._p.append(hyperlink)


def generate_daily_report_docx(items: List[Dict[str, Any]], generated_at: datetime.datetime) -> str:
    """生成面向企业微信快速扫读的结构化 TOP 10 Word 早报。"""
    doc = Document()
    section = doc.sections[0]
    section.top_margin = Inches(0.65)
    section.bottom_margin = Inches(0.65)
    section.left_margin = Inches(0.75)
    section.right_margin = Inches(0.75)

    normal = doc.styles["Normal"]
    normal.font.name = "Microsoft YaHei"
    normal._element.rPr.rFonts.set(qn("w:eastAsia"), "Microsoft YaHei")
    normal.font.size = Pt(10.5)
    normal.paragraph_format.space_after = Pt(5)
    normal.paragraph_format.line_spacing = 1.18

    doc.core_properties.title = f"AI先知每日技术早报 {generated_at:%Y-%m-%d}"
    doc.core_properties.subject = "本轮采集资讯 TOP 10"

    title = doc.add_paragraph()
    title.alignment = WD_ALIGN_PARAGRAPH.CENTER
    title.paragraph_format.space_after = Pt(3)
    title_run = title.add_run("AI先知 · 每日技术早报")
    _set_run_font(title_run, size=23, bold=True, color=(30, 64, 175))

    subtitle = doc.add_paragraph()
    subtitle.alignment = WD_ALIGN_PARAGRAPH.CENTER
    subtitle.paragraph_format.space_after = Pt(14)
    subtitle_run = subtitle.add_run(
        f"{generated_at:%Y年%m月%d日}  |  本轮精选 TOP {len(items)}  |  快速扫读版"
    )
    _set_run_font(subtitle_run, size=10, color=(100, 116, 139))

    banner = doc.add_table(rows=1, cols=1)
    banner.autofit = True
    banner_cell = banner.cell(0, 0)
    banner_cell.vertical_alignment = WD_CELL_VERTICAL_ALIGNMENT.CENTER
    _shade_cell(banner_cell, "EFF6FF")
    _set_cell_margins(banner_cell, 150, 220, 150, 220)
    banner_p = banner_cell.paragraphs[0]
    banner_p.alignment = WD_ALIGN_PARAGRAPH.CENTER
    banner_run = banner_p.add_run("聚焦最重要的 AI 动态：中文标题、核心摘要、受控标签、原始链接")
    _set_run_font(banner_run, size=10, bold=True, color=(30, 64, 175))

    doc.add_paragraph().paragraph_format.space_after = Pt(0)

    for index, item in enumerate(items, 1):
        card = doc.add_table(rows=1, cols=1)
        card.autofit = True
        cell = card.cell(0, 0)
        cell.vertical_alignment = WD_CELL_VERTICAL_ALIGNMENT.TOP
        _shade_cell(cell, "F8FAFC" if index % 2 else "FFFFFF")
        _set_cell_margins(cell, 170, 220, 170, 220)

        heading = cell.paragraphs[0]
        heading.paragraph_format.space_after = Pt(7)
        number_run = heading.add_run(f"{index:02d}  ")
        _set_run_font(number_run, size=12, bold=True, color=(37, 99, 235))
        title_run = heading.add_run(str(item.get("title") or "无标题"))
        _set_run_font(title_run, size=13, bold=True, color=(15, 23, 42))

        summary = cell.add_paragraph()
        summary.paragraph_format.space_after = Pt(7)
        label = summary.add_run("核心摘要  ")
        _set_run_font(label, size=10, bold=True, color=(71, 85, 105))
        summary_run = summary.add_run(str(item.get("summary") or "暂无摘要。"))
        _set_run_font(summary_run, size=10, color=(51, 65, 85))

        tags = [str(tag).strip() for tag in (item.get("tags") or []) if str(tag).strip()]
        if tags:
            tag_p = cell.add_paragraph()
            tag_p.paragraph_format.space_after = Pt(7)
            tag_label = tag_p.add_run("关键词  ")
            _set_run_font(tag_label, size=9, bold=True, color=(71, 85, 105))
            tag_run = tag_p.add_run("  ·  ".join(tags[:6]))
            _set_run_font(tag_run, size=9, color=(37, 99, 235))

        link_p = cell.add_paragraph()
        link_p.paragraph_format.space_after = Pt(0)
        source = str(item.get("source") or "原始来源")
        source_run = link_p.add_run(f"{source}  ·  ")
        _set_run_font(source_run, size=9, color=(100, 116, 139))
        url = str(item.get("url") or "")
        if url:
            _add_hyperlink(link_p, "查看原始链接 ↗", url)
        else:
            missing_run = link_p.add_run("原始链接暂缺")
            _set_run_font(missing_run, size=9, color=(148, 163, 184))

        spacer = doc.add_paragraph()
        spacer.paragraph_format.space_after = Pt(1)

    footer = section.footer.paragraphs[0]
    footer.alignment = WD_ALIGN_PARAGRAPH.CENTER
    footer_run = footer.add_run(f"AI先知情报智能体自动生成  ·  {generated_at:%Y-%m-%d %H:%M}")
    _set_run_font(footer_run, size=8, color=(148, 163, 184))

    filename = f"AI先知每日早报_{generated_at:%Y-%m-%d_%H%M%S}.docx"
    filepath = os.path.join(REPORTS_DIR, filename)
    doc.save(filepath)
    logger.info("每日早报 Word 已生成: %s", filepath)
    return filepath


def _parse_inline_formatting(p, text: str) -> None:
    """解析简单行内格式：**bold** *italic* [text](url)"""
    # 简化处理：去掉markdown标记，显示纯文本
    clean = re.sub(r'\*\*(.*?)\*\*', r'\1', text)
    clean = re.sub(r'\*(.*?)\*', r'\1', clean)
    clean = re.sub(r'\[(.*?)\]\(.*?\)', r'\1', clean)
    run = p.add_run(clean)
    run.font.name = "Microsoft YaHei"
    run.font.size = Pt(11)


def generate_docx_from_markdown(markdown_content: str, title: str) -> str:
    """从Markdown内容生成Word文档，返回本地文件路径"""
    doc = Document()

    # 设置默认字体
    style = doc.styles["Normal"]
    style.font.name = "Microsoft YaHei"
    style.font.size = Pt(11)

    lines: List[str] = markdown_content.split("\n")
    i: int = 0
    in_table: bool = False
    table_rows: List[List[str]] = []

    while i < len(lines):
        line: str = lines[i].strip()

        # 空行
        if not line:
            i += 1
            continue

        # 分隔线
        if line.startswith("---"):
            _add_separator(doc)
            i += 1
            continue

        # H1标题
        if line.startswith("# ") and not line.startswith("## "):
            text = line[2:].strip()
            _add_heading(doc, text, level=1)
            i += 1
            continue

        # H2标题
        if line.startswith("## ") and not line.startswith("### "):
            text = line[3:].strip()
            _add_heading(doc, text, level=2)
            i += 1
            continue

        # H3标题
        if line.startswith("### "):
            text = line[4:].strip()
            _add_heading(doc, text, level=3)
            i += 1
            continue

        # 引用块
        if line.startswith(">"):
            text = line.lstrip("> ").strip()
            # 收集多行引用
            quote_lines: List[str] = [text]
            j = i + 1
            while j < len(lines) and lines[j].strip().startswith(">"):
                quote_lines.append(lines[j].strip().lstrip("> "))
                j += 1
            p = doc.add_paragraph()
            p.paragraph_format.left_indent = Inches(0.3)
            run = p.add_run("\n".join(quote_lines))
            run.font.name = "Microsoft YaHei"
            run.font.size = Pt(10)
            run.font.color.rgb = RGBColor(0x66, 0x66, 0x66)
            run.italic = True
            i = j
            continue

        # 表格（简单处理）
        if "|" in line and ("---" in lines[i + 1] if i + 1 < len(lines) else False):
            table_rows = []
            header = [c.strip() for c in line.strip("|").split("|")]
            table_rows.append(header)
            i += 2  # 跳过分隔行
            while i < len(lines) and "|" in lines[i]:
                row = [c.strip() for c in lines[i].strip("|").split("|")]
                table_rows.append(row)
                i += 1
            if table_rows:
                tbl = doc.add_table(rows=len(table_rows), cols=len(table_rows[0]))
                tbl.style = "Light Grid Accent 1"
                for ri, row in enumerate(table_rows):
                    for ci, cell in enumerate(row):
                        if ci < len(tbl.rows[ri].cells):
                            tbl.rows[ri].cells[ci].text = cell.replace("**", "").replace("*", "")
                            for p in tbl.rows[ri].cells[ci].paragraphs:
                                for run in p.runs:
                                    run.font.name = "Microsoft YaHei"
                                    run.font.size = Pt(10)
                                    if ri == 0:
                                        run.bold = True
            continue

        # 有序列表
        list_match = re.match(r'^(\d+)\.\s+(.*)', line)
        if list_match:
            num, text = list_match.groups()
            p = doc.add_paragraph(style="List Number")
            _parse_inline_formatting(p, text)
            i += 1
            continue

        # 普通段落
        p = doc.add_paragraph()
        _parse_inline_formatting(p, line)
        i += 1

    # 保存文件
    now = datetime.datetime.now().strftime("%Y%m%d_%H%M%S")
    filename: str = f"{title}_{now}.docx"
    filepath: str = os.path.join(REPORTS_DIR, filename)
    doc.save(filepath)
    logger.info(f"Word文档已生成: {filepath}")
    return filepath


def generate_report_html(title: str, content: str) -> str:
    """生成HTML报告（备用），返回文件路径"""
    now = datetime.datetime.now().strftime("%Y%m%d_%H%M%S")
    filename: str = f"{title}_{now}.html"
    filepath: str = os.path.join(REPORTS_DIR, filename)
    
    html = f"""<!DOCTYPE html>
<html>
<head>
    <meta charset="UTF-8">
    <title>{title}</title>
    <style>
        body {{ font-family: "Microsoft YaHei", "SimHei", sans-serif; max-width: 900px; margin: 40px auto; padding: 20px; line-height: 1.8; color: #333; }}
        h1 {{ color: #1e40af; border-bottom: 3px solid #1e40af; padding-bottom: 10px; }}
        h2 {{ color: #333; border-left: 4px solid #1e40af; padding-left: 12px; margin-top: 30px; }}
        h3 {{ color: #555; }}
        blockquote {{ border-left: 4px solid #ddd; margin: 15px 0; padding: 10px 20px; background: #f9f9f9; color: #666; }}
        a {{ color: #1e40af; text-decoration: none; }}
        a:hover {{ text-decoration: underline; }}
        hr {{ border: none; border-top: 1px solid #ddd; margin: 30px 0; }}
        .meta {{ color: #888; font-size: 12px; }}
    </style>
</head>
<body>
{content}
</body>
</html>"""
    with open(filepath, "w", encoding="utf-8") as f:
        f.write(html)
    return filepath
