"""PDF view of a passport (pure). Every field of the document is shown, as in ``render``."""

from __future__ import annotations

import io
from functools import cache
from pathlib import Path
from typing import Any
from xml.sax.saxutils import escape

from reportlab.lib import colors
from reportlab.lib.pagesizes import A4
from reportlab.lib.styles import ParagraphStyle
from reportlab.lib.units import mm
from reportlab.pdfbase import pdfmetrics
from reportlab.pdfbase.ttfonts import TTFont
from reportlab.platypus import Flowable, Paragraph, SimpleDocTemplate, Spacer, Table, TableStyle

from app.passports.render import _flat, _scalar, _sections, _sql, _table, title

FONTS = Path(__file__).with_name("fonts")
WIDTH = A4[0] - 36 * mm


@cache
def _glyphs() -> frozenset[int]:
    for name, file in (("Body", "DejaVuSans"), ("Bold", "DejaVuSans-Bold"),
                       ("Mono", "DejaVuSansMono")):  # fmt: skip
        pdfmetrics.registerFont(TTFont(name, str(FONTS / f"{file}.ttf")))
    pdfmetrics.registerFontFamily("Body", normal="Body", bold="Bold", italic="Body",
                                  boldItalic="Bold")  # fmt: skip
    return frozenset.intersection(
        *(frozenset(pdfmetrics.getFont(n).face.charToGlyph) for n in ("Body", "Bold", "Mono"))
    )


def _text(value: str) -> str:
    """Escaped for reportlab's markup. A character the fonts do not have is written as its code,
    so nothing is lost without a trace."""
    known = _glyphs()
    shown = "".join(
        c if c == "\n" or ord(c) in known else " " if c in "\t\r" else f"\\u{ord(c):04x}"
        for c in value
    )
    return escape(shown).replace("\n", "<br/>")


def _style(name: str, size: float, **more: Any) -> ParagraphStyle:
    options = {"leading": size * 1.35, "spaceAfter": 2, "splitLongWords": 1} | more
    return ParagraphStyle(name, fontName=more.get("fontName", "Body"), fontSize=size,
                          **{k: v for k, v in options.items() if k != "fontName"})  # fmt: skip


BODY = _style("body", 8.5)
CELL = _style("cell", 7)
CODE = _style("code", 7.5, fontName="Mono", backColor=colors.HexColor("#f4f4f4"), borderPadding=3,
              spaceBefore=4, spaceAfter=6)  # fmt: skip
HEADINGS = [
    _style(f"h{n}", size, fontName="Bold", spaceBefore=8, keepWithNext=1)
    for n, size in enumerate((16, 13, 11, 9.5, 9, 8.5))
]


def _mono(text: str) -> Paragraph:
    lines = []
    for line in _text(text).split("<br/>"):
        indent = len(line) - len(line.lstrip(" "))
        lines.append("&nbsp;" * indent + line[indent:])
    return Paragraph("<br/>".join(lines), CODE)


def _blocks(key: str, value: Any, depth: int) -> list[Flowable]:
    heading = Paragraph(_text(title(key)), HEADINGS[min(depth, 6) - 1])
    if (sql := _sql(key, value)) is not None:
        return [heading, _mono(sql)]
    if _flat(value):
        shown = "none" if value in ({}, []) else _scalar(value)
        return [Paragraph(f"<b>{_text(title(key))}:</b> {_text(shown)}", BODY)]
    out: list[Flowable] = [heading]
    if isinstance(value, dict):
        for k, v in value.items():
            out += _blocks(str(k), v, depth + 1)
    elif (columns := _table(value)) is not None:
        rows = [[Paragraph(f"<b>{_text(title(c))}</b>", CELL) for c in columns]]
        rows += [[Paragraph(_text(_scalar(i.get(c))), CELL) for c in columns] for i in value]
        table = Table(rows, colWidths=[WIDTH / len(columns)] * len(columns), repeatRows=1,
                      splitInRow=1)  # fmt: skip
        table.setStyle(TableStyle([
            ("GRID", (0, 0), (-1, -1), 0.4, colors.HexColor("#cccccc")),
            ("VALIGN", (0, 0), (-1, -1), "TOP"),
        ]))  # fmt: skip
        out += [table, Spacer(0, 6)]
    else:
        for number, item in enumerate(value, 1):
            if _flat(item):
                out.append(Paragraph(f"• {_text(_scalar(item))}", BODY))
            else:
                out += _blocks(f"{key} {number}", item, depth + 1)
    return out


def to_pdf(document: dict[str, Any], digest: str, signature: str | None = None) -> bytes:
    _glyphs()  # registers the fonts
    story: list[Flowable] = [
        Paragraph("Change passport", HEADINGS[0]),
        Paragraph(f"SHA-256 of the document: {digest}", BODY),
    ]
    if signature:
        story.append(Paragraph(f"Ed25519 signature: {_text(signature)}", BODY))
    for key, value in _sections(document):
        story += _blocks(key, value, 2)
    buffer = io.BytesIO()

    def footer(canvas: Any, doc: Any) -> None:
        canvas.setFont("Body", 7)
        canvas.drawString(18 * mm, 10 * mm, f"Change passport {digest[:16]}")
        canvas.drawRightString(A4[0] - 18 * mm, 10 * mm, f"Page {doc.page}")

    SimpleDocTemplate(
        buffer, pagesize=A4, leftMargin=18 * mm, rightMargin=18 * mm, topMargin=16 * mm,
        bottomMargin=18 * mm, title="Change passport", author="DBChangeLab",
    ).build(story, onFirstPage=footer, onLaterPages=footer)  # fmt: skip
    return buffer.getvalue()
