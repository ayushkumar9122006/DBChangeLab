"""PDF view of a passport (pure). Every field of the document is shown, as in ``render``.

Written directly, with fonttools only for the fonts: the usual PDF libraries bring an image
library along, which has had many security fixes and is of no use here.
"""

from __future__ import annotations

import io
import zlib
from functools import cache
from pathlib import Path
from typing import Any

from fontTools import subset
from fontTools.ttLib import TTFont

from app.passports.render import _flat, _scalar, _sections, _sql, _table, title

FONTS = Path(__file__).with_name("fonts")
FILES = {"Body": "DejaVuSans", "Bold": "DejaVuSans-Bold", "Mono": "DejaVuSansMono"}
PAGE_W, PAGE_H, MARGIN = 595.0, 842.0, 50.0
WIDTH = PAGE_W - 2 * MARGIN
SIZES = (16.0, 13.0, 11.0, 9.5, 9.0, 8.5)


class _Font:
    def __init__(self, name: str) -> None:
        self.path = FONTS / f"{FILES[name]}.ttf"
        font = TTFont(self.path)
        self.cmap: dict[int, int] = {c: font.getGlyphID(g) for c, g in font.getBestCmap().items()}
        scale = 1000 / font["head"].unitsPerEm
        order = font.getGlyphOrder()
        self.widths = [font["hmtx"][g][0] * scale for g in order]
        box = (font["head"].xMin, font["head"].yMin, font["head"].xMax, font["head"].yMax)
        self.box = " ".join(str(round(v * scale)) for v in box)
        self.ascent = round(font["hhea"].ascent * scale)
        self.descent = round(font["hhea"].descent * scale)

    def width(self, text: str, size: float) -> float:
        total = sum(self.widths[self.cmap[ord(c)]] for c in text)
        return float(total) * size / 1000


@cache
def _fonts() -> dict[str, _Font]:
    return {name: _Font(name) for name in FILES}


def _known(value: str) -> str:
    """A character the fonts do not have is written as its code, so it is not lost silently."""
    fonts = _fonts().values()
    value = value.replace("\r\n", "\n").replace("\t", "    ")
    return "".join(
        c if c == "\n" or (c >= " " and all(ord(c) in f.cmap for f in fonts))
        else f"\\u{ord(c):04x}"
        for c in value
    )  # fmt: skip


def _wrap(text: str, font: str, size: float, width: float) -> list[str]:
    """Lines no wider than ``width``; a word that does not fit in one is broken."""
    face, out = _fonts()[font], []
    for paragraph in _known(text).split("\n"):
        line, used = "", 0.0
        for word in paragraph.replace(" ", " \0").split("\0"):  # words keep the space after them
            length = face.width(word, size)
            if used + face.width(word.rstrip(" "), size) <= width:
                line, used = line + word, used + length
                continue
            if line:
                out.append(line)
                line, used = "", 0.0
            for char in word:
                step = face.width(char, size)
                if line and char != " " and used + step > width:
                    out.append(line)
                    line, used = "", 0.0
                line, used = line + char, used + step
        out.append(line)
    return [line.rstrip(" ") for line in out]


class _Writer:
    def __init__(self, footer: str) -> None:
        self.pages: list[list[str]] = []
        self.used: dict[str, set[str]] = {name: set() for name in FILES}
        self.footer = footer
        self.new_page()

    def new_page(self) -> None:
        self.pages.append([])
        self.y = PAGE_H - MARGIN
        self._show(self.footer, "Body", 7, MARGIN, 28)
        number = f"Page {len(self.pages)}"
        self._show(number, "Body", 7, PAGE_W - MARGIN - _fonts()["Body"].width(number, 7), 28)

    def _show(self, text: str, font: str, size: float, x: float, y: float) -> None:
        self.used[font].update(text)
        cmap = _fonts()[font].cmap
        glyphs = "".join(f"{cmap[ord(c)]:04X}" for c in text)
        self.pages[-1].append(f"BT /{font} {size} Tf {x:.1f} {y:.1f} Td <{glyphs}> Tj ET")

    def room(self, height: float) -> bool:
        """Start a new page unless ``height`` fits; True when it did."""
        if self.y - height >= MARGIN:
            return False
        self.new_page()
        return True

    def text(self, text: str, font: str = "Body", size: float = 8.5, before: float = 0,
             keep: float = 0, shade: bool = False) -> None:  # fmt: skip
        step = size * 1.35
        self.room(before + step + keep)
        self.y -= before
        for line in _wrap(text, font, size, WIDTH - (8 if shade else 0)):
            self.room(step)
            self.y -= step
            if shade:
                self.pages[-1].append(
                    f"0.95 g {MARGIN:.1f} {self.y - 3:.1f} {WIDTH:.1f} {step:.2f} re f 0 g"
                )
            self._show(line, font, size, MARGIN + (4 if shade else 0), self.y)
        self.y -= 2

    def table(self, head: list[str], rows: list[list[str]]) -> None:
        size, step, pad = 7.0, 9.5, 3.0
        column = WIDTH / len(head)

        def wrapped(cells: list[str], font: str) -> list[list[str]]:
            return [_wrap(c, font, size, column - 2 * pad) for c in cells]

        def draw(cells: list[list[str]], font: str) -> None:
            height = max(len(c) for c in cells) * step + 2 * pad
            self.y -= height
            for number, lines in enumerate(cells):
                x = MARGIN + number * column
                self.pages[-1].append(
                    f"0.8 G 0.4 w {x:.1f} {self.y:.1f} {column:.1f} {height:.1f} re S"
                )
                for row, line in enumerate(lines):
                    top = self.y + height - pad - size
                    self._show(line, font, size, x + pad, top - row * step)

        header = wrapped(head, "Bold")
        self.y -= 3
        self.room(max(len(c) for c in header) * step + step + 4 * pad)
        draw(header, "Bold")
        for cells in rows:
            left = wrapped(cells, "Body")
            while any(left):  # a row longer than the page goes on, under the header again
                if self.room(step + 2 * pad):
                    draw(header, "Bold")
                fits = max(1, int((self.y - MARGIN - 2 * pad) / step))
                whole = max(len(c) for c in left)
                if fits < whole <= 20:  # short rows are not split
                    self.new_page()
                    draw(header, "Bold")
                    fits = whole
                draw([c[:fits] for c in left], "Body")
                left = [c[fits:] for c in left]
        self.y -= 6

    def block(self, key: str, value: Any, depth: int) -> None:
        name, level = title(key), min(depth, 6) - 1
        sql = _sql(key, value)
        if sql is None and _flat(value):
            self.text(f"{name}: {'none' if value in ({}, []) else _scalar(value)}")
            return
        self.text(name, "Bold", SIZES[level], before=8, keep=24)
        if sql is not None:
            self.text(sql, "Mono", 7.5, shade=True)
        elif isinstance(value, dict):
            for k, v in value.items():
                self.block(str(k), v, depth + 1)
        elif (columns := _table(value)) is not None:
            rows = [[_scalar(i.get(c)) for c in columns] for i in value]
            self.table([title(c) for c in columns], rows)
        else:
            for number, item in enumerate(value, 1):
                if _flat(item):
                    self.text(f"• {_scalar(item)}")
                else:
                    self.block(f"{key} {number}", item, depth + 1)


def _stream(data: bytes, extra: str = "") -> bytes:
    packed = zlib.compress(data)
    head = f"<< /Length {len(packed)} /Filter /FlateDecode{extra} >>\nstream\n"
    return head.encode() + packed + b"\nendstream"


def _font_objects(name: str, used: set[str], first: int) -> list[bytes]:
    """The five objects of an embedded font, numbered from ``first``."""
    face = _fonts()[name]
    codes = sorted(ord(c) for c in used)
    options = subset.Options(retain_gids=True, hinting=False, notdef_outline=True)
    options.layout_features = []
    options.drop_tables += ["FFTM"]
    maker = subset.Subsetter(options)
    maker.populate(unicodes=codes)
    font = TTFont(face.path)
    maker.subset(font)
    buffer = io.BytesIO()
    font.save(buffer)
    data = buffer.getvalue()
    glyphs = sorted({face.cmap[c] for c in codes})
    widths = " ".join(f"{g} [{face.widths[g]:.0f}]" for g in glyphs)
    pairs = [f"<{face.cmap[c]:04X}> <{chr(c).encode('utf-16-be').hex().upper()}>" for c in codes]
    groups = [pairs[i : i + 100] for i in range(0, len(pairs), 100)]
    to_unicode = (
        "/CIDInit /ProcSet findresource begin 12 dict begin begincmap\n"
        "/CMapName /U def /CMapType 2 def\n"
        "1 begincodespacerange <0000> <FFFF> endcodespacerange\n"
        + "\n".join(f"{len(g)} beginbfchar\n" + "\n".join(g) + "\nendbfchar" for g in groups)
        + "\nendcmap end end"
    )
    base = f"/BaseFont /DBCLAB+{FILES[name]}"
    return [
        f"<< /Type /Font /Subtype /Type0 {base} /Encoding /Identity-H "
        f"/DescendantFonts [{first + 1} 0 R] /ToUnicode {first + 4} 0 R >>".encode(),
        f"<< /Type /Font /Subtype /CIDFontType2 {base} /CIDToGIDMap /Identity /DW 600 "
        "/CIDSystemInfo << /Registry (Adobe) /Ordering (Identity) /Supplement 0 >> "
        f"/FontDescriptor {first + 2} 0 R /W [{widths}] >>".encode(),
        f"<< /Type /FontDescriptor /FontName /DBCLAB+{FILES[name]} /Flags 4 /FontBBox [{face.box}] "
        f"/ItalicAngle 0 /Ascent {face.ascent} /Descent {face.descent} /CapHeight {face.ascent} "
        f"/StemV 80 /FontFile2 {first + 3} 0 R >>".encode(),
        _stream(data, f" /Length1 {len(data)}"),
        _stream(to_unicode.encode()),
    ]


def _file(writer: _Writer) -> bytes:
    objects = [b"<< /Type /Catalog /Pages 2 0 R >>", b""]
    objects.append(b"<< /Title (Change passport) /Producer (DBChangeLab) >>")
    refs = []
    for name in FILES:
        refs.append(f"/{name} {len(objects) + 1} 0 R")
        objects += _font_objects(name, writer.used[name] | {" "}, len(objects) + 1)
    kids = []
    for page in writer.pages:
        objects.append(_stream("\n".join(page).encode()))
        objects.append(
            f"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 {PAGE_W:.0f} {PAGE_H:.0f}] "
            f"/Resources << /Font << {' '.join(refs)} >> >> "
            f"/Contents {len(objects)} 0 R >>".encode()
        )
        kids.append(f"{len(objects)} 0 R")
    objects[1] = f"<< /Type /Pages /Count {len(kids)} /Kids [{' '.join(kids)}] >>".encode()
    out, offsets = bytearray(b"%PDF-1.7\n%\xe2\xe3\xcf\xd3\n"), []
    for number, body in enumerate(objects, 1):
        offsets.append(len(out))
        out += f"{number} 0 obj\n".encode() + body + b"\nendobj\n"
    start = len(out)
    out += f"xref\n0 {len(objects) + 1}\n0000000000 65535 f \n".encode()
    out += "".join(f"{offset:010d} 00000 n \n" for offset in offsets).encode()
    out += f"trailer\n<< /Size {len(objects) + 1} /Root 1 0 R /Info 3 0 R >>\n".encode()
    return bytes(out + f"startxref\n{start}\n%%EOF\n".encode())


def to_pdf(document: dict[str, Any], digest: str, signature: str | None = None) -> bytes:
    writer = _Writer(f"Change passport {digest[:16]}")
    writer.text("Change passport", "Bold", SIZES[0])
    writer.text(f"SHA-256 of the document: {digest}")
    if signature:
        writer.text(f"Ed25519 signature: {signature}")
    for key, value in _sections(document):
        writer.block(key, value, 2)
    return _file(writer)
