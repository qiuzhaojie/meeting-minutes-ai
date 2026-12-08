"""文档导出：把纪要与知识库对照报告渲染成 Word（.docx）与 PDF。

说明：模块只负责排版，不处理权限。调用方需先按角色过滤复核字段，
本模块仅在字段存在时才输出对应内容。
"""
from typing import Any, Dict, List
import html
import io


def _text(value: Any) -> str:
    """把任意值转成去空白的文本。"""
    if value is None:
        return ""
    if isinstance(value, str):
        return value.strip()
    return str(value).strip()


def _items(value: Any) -> List[Any]:
    """把字段统一转成列表。"""
    if isinstance(value, list):
        return value
    if value in (None, ""):
        return []
    return [value]


def _item_text(value: Any) -> str:
    """把字符串或字典条目转成可读文本。"""
    if isinstance(value, dict):
        parts = [
            value.get(key) for key in
            ("content", "task", "item", "result", "title", "status", "evidence", "suggestion")
            if value.get(key)
        ]
        return "｜".join(_text(part) for part in parts) or "无"
    return _text(value) or "无"


def minute_blocks(minute: Dict[str, Any]) -> List[Dict[str, Any]]:
    """把纪要组织成通用的排版块。"""
    blocks: List[Dict[str, Any]] = [
        {"type": "title", "text": f"会议纪要：{_text(minute.get('title')) or '未命名会议'}"},
        {"type": "meta", "text": f"生成时间：{_text(minute.get('created_at'))}"},
        {"type": "heading", "text": "一、会议摘要"},
        {"type": "paragraph", "text": _text(minute.get("summary")) or "无"},
        {"type": "heading", "text": "二、议题"},
    ]

    topics = [_item_text(item) for item in _items(minute.get("topics"))]
    blocks.append({"type": "bullets", "items": topics or ["无"]})

    blocks.append({"type": "heading", "text": "三、决议"})
    decision_rows = [
        [_text(item.get("content")), _text(item.get("evidence"))]
        for item in _items(minute.get("decisions")) if isinstance(item, dict)
    ]
    blocks.append({
        "type": "table",
        "headers": ["决议内容", "原文依据"],
        "rows": decision_rows or [["无", ""]],
        "widths": [80, 80],
    })

    blocks.append({"type": "heading", "text": "四、待办事项"})
    action_rows = [
        [_text(item.get("task")), _text(item.get("owner")),
         _text(item.get("deadline")), _text(item.get("evidence"))]
        for item in _items(minute.get("action_items")) if isinstance(item, dict)
    ]
    blocks.append({
        "type": "table",
        "headers": ["任务", "负责人", "截止时间", "原文依据"],
        "rows": action_rows or [["无", "", "", ""]],
        "widths": [55, 22, 25, 58],
    })

    blocks.append({"type": "heading", "text": "五、风险与待确认事项"})
    blocks.append({
        "type": "bullets",
        "items": [_item_text(item) for item in _items(minute.get("risks"))] or ["无"],
    })

    blocks.append({"type": "heading", "text": "六、逐项提取结论"})
    blocks.append({
        "type": "bullets",
        "items": [_item_text(item) for item in _items(minute.get("per_item_results"))] or ["无"],
    })

    # 复核字段由调用方按权限过滤；字段不存在时不输出该章节
    if _text(minute.get("review_action")) or _text(minute.get("human_note")):
        blocks.append({"type": "heading", "text": "七、人工复核"})
        review_lines = [f"复核状态：{_text(minute.get('review_action')) or '未复核'}"]
        if _text(minute.get("reviewer_label")):
            review_lines.append(f"复核人身份：{_text(minute.get('reviewer_label'))}")
        if _text(minute.get("reviewed_at")):
            review_lines.append(f"复核时间：{_text(minute.get('reviewed_at'))}")
        review_lines.append(f"复核意见：{_text(minute.get('human_note')) or '无'}")
        blocks.append({"type": "paragraph", "text": "\n".join(review_lines)})

    return blocks


def report_blocks(report: Dict[str, Any]) -> List[Dict[str, Any]]:
    """把知识库对照报告组织成通用的排版块。"""
    blocks: List[Dict[str, Any]] = [
        {"type": "title", "text": f"知识库对照报告 #{_text(report.get('id'))}"},
        {"type": "meta", "text": f"生成时间：{_text(report.get('created_at'))}"},
        {"type": "heading", "text": "一、总体结论"},
        {"type": "paragraph", "text": _text(report.get("summary")) or "无"},
        {"type": "heading", "text": "二、逐条对照结果"},
    ]
    rows = [
        [_text(item.get("title")), _text(item.get("category")), _text(item.get("status")),
         _text(item.get("evidence")), _text(item.get("suggestion"))]
        for item in _items(report.get("items")) if isinstance(item, dict)
    ]
    blocks.append({
        "type": "table",
        "headers": ["知识库条目", "分类", "对照状态", "依据片段", "复核建议"],
        "rows": rows or [["无", "", "", "", ""]],
        "widths": [32, 22, 20, 43, 43],
    })
    return blocks


def render_docx(blocks: List[Dict[str, Any]]) -> bytes:
    """把排版块渲染为 Word 文档字节。"""
    from docx import Document
    from docx.oxml.ns import qn
    from docx.shared import Pt

    document = Document()
    normal = document.styles["Normal"]
    normal.font.name = "宋体"
    normal.font.size = Pt(10.5)
    normal._element.get_or_add_rPr().get_or_add_rFonts().set(qn("w:eastAsia"), "宋体")

    for block in blocks:
        kind = block["type"]
        if kind == "title":
            document.add_heading(block["text"], level=0)
        elif kind == "heading":
            document.add_heading(block["text"], level=1)
        elif kind == "meta":
            paragraph = document.add_paragraph(block["text"])
            paragraph.style = document.styles["Normal"]
        elif kind == "paragraph":
            document.add_paragraph(block["text"])
        elif kind == "bullets":
            for item in block["items"]:
                document.add_paragraph(item, style="List Bullet")
        elif kind == "table":
            table = document.add_table(rows=1, cols=len(block["headers"]))
            table.style = "Table Grid"
            for index, header in enumerate(block["headers"]):
                table.rows[0].cells[index].text = header
            for row in block["rows"]:
                cells = table.add_row().cells
                for index, value in enumerate(row[:len(block["headers"])]):
                    cells[index].text = _text(value)

    buffer = io.BytesIO()
    document.save(buffer)
    return buffer.getvalue()


def render_pdf(blocks: List[Dict[str, Any]]) -> bytes:
    """把排版块渲染为中文 PDF 字节（使用内置中文字体，无需额外字体文件）。"""
    from reportlab.lib import colors
    from reportlab.lib.pagesizes import A4
    from reportlab.lib.styles import ParagraphStyle, getSampleStyleSheet
    from reportlab.lib.units import mm
    from reportlab.pdfbase import pdfmetrics
    from reportlab.pdfbase.cidfonts import UnicodeCIDFont
    from reportlab.platypus import Paragraph, SimpleDocTemplate, Spacer, Table, TableStyle

    pdfmetrics.registerFont(UnicodeCIDFont("STSong-Light"))
    styles = getSampleStyleSheet()
    title_style = ParagraphStyle(
        "cnTitle", parent=styles["Title"], fontName="STSong-Light", fontSize=16, leading=22,
    )
    heading_style = ParagraphStyle(
        "cnHeading", parent=styles["Heading2"], fontName="STSong-Light", fontSize=12, leading=18,
    )
    body_style = ParagraphStyle(
        "cnBody", parent=styles["BodyText"], fontName="STSong-Light", fontSize=9.5, leading=14,
    )
    cell_style = ParagraphStyle(
        "cnCell", parent=body_style, fontSize=8, leading=11,
    )

    def para(text: Any) -> Paragraph:
        # 段落文本需要转义 XML 特殊字符并把换行转成 <br/>
        safe = html.escape(_text(text)).replace("\n", "<br/>")
        return Paragraph(safe or " ", cell_style)

    story: List[Any] = []
    for block in blocks:
        kind = block["type"]
        if kind == "title":
            story.append(Paragraph(html.escape(block["text"]), title_style))
            story.append(Spacer(1, 4 * mm))
        elif kind == "heading":
            story.append(Spacer(1, 3 * mm))
            story.append(Paragraph(html.escape(block["text"]), heading_style))
        elif kind in ("meta", "paragraph"):
            story.append(Paragraph(html.escape(block["text"]).replace("\n", "<br/>"), body_style))
        elif kind == "bullets":
            for item in block["items"]:
                story.append(Paragraph("• " + html.escape(_text(item)), body_style))
        elif kind == "table":
            headers = block["headers"]
            widths = block.get("widths") or [round(160 / len(headers))] * len(headers)
            data = [[para(header) for header in headers]]
            data += [[para(value) for value in row[:len(headers)]] for row in block["rows"]]
            table = Table(data, colWidths=[width * mm for width in widths], repeatRows=1)
            table.setStyle(TableStyle([
                ("BACKGROUND", (0, 0), (-1, 0), colors.HexColor("#DCE6F7")),
                ("GRID", (0, 0), (-1, -1), 0.4, colors.HexColor("#9BA7B7")),
                ("VALIGN", (0, 0), (-1, -1), "TOP"),
                ("LEFTPADDING", (0, 0), (-1, -1), 4),
                ("RIGHTPADDING", (0, 0), (-1, -1), 4),
                ("TOPPADDING", (0, 0), (-1, -1), 3),
                ("BOTTOMPADDING", (0, 0), (-1, -1), 3),
            ]))
            story.append(table)
            story.append(Spacer(1, 3 * mm))

    buffer = io.BytesIO()
    SimpleDocTemplate(
        buffer, pagesize=A4,
        leftMargin=20 * mm, rightMargin=20 * mm, topMargin=18 * mm, bottomMargin=18 * mm,
        title="会议纪要导出",
    ).build(story)
    return buffer.getvalue()
