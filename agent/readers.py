"""포스터와 첨부파일 읽기.

글자는 코드로 꺼내고, 글자가 없는 PDF와 이미지는 AI 모델에 보낼 수 있는 크기로 준비한다.
파일 안의 매크로나 프로그램은 실행하지 않는다.
"""

from __future__ import annotations

import io
import re
import struct
import zipfile
import zlib
from dataclasses import dataclass, field
from xml.etree import ElementTree

MAX_BYTES = 20 * 1024 * 1024
MAX_UNPACKED = 80 * 1024 * 1024
MAX_PDF_PAGES = 5
MAX_TILES = 6
_TILE_WIDTH = 1200
_TILE_HEIGHT = 1500
_MAX_PIXELS = 80_000_000


@dataclass
class ReadResult:
    kind: str
    text: str = ""
    images: list[bytes] = field(default_factory=list)
    problem: str = ""


def read_file(name: str, data: bytes) -> ReadResult:
    """확장자가 아니라 파일 내용으로 종류를 판단한다."""
    if len(data) > MAX_BYTES:
        return ReadResult("too_large", problem=f"{name}: 20MB가 넘어 열지 않았습니다.")
    try:
        if data[:5] == b"%PDF-":
            return _read_pdf(data)
        if data[:8] == b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1":
            return ReadResult("hwp", _clean(read_hwp(data)))
        if data[:2] == b"PK":
            return _read_zip(name, data)
        if data[:3] == b"\xff\xd8\xff" or data[:8] == b"\x89PNG\r\n\x1a\n" or data[:4] in (b"GIF8", b"RIFF"):
            return ReadResult("image", images=prepare_image(data))
    except Exception as error:  # 손상된 파일 하나 때문에 전체 처리가 멈추지 않게 한다.
        return ReadResult("error", problem=f"{name}: 파일을 읽지 못했습니다({type(error).__name__}).")
    return ReadResult("unsupported", problem=f"{name}: 지원하지 않는 형식입니다.")


def _clean(text: str) -> str:
    lines = (re.sub(r"[ \t\xa0\u200b\ufeff]+", " ", line).strip() for line in text.splitlines())
    return "\n".join(line for line in lines if line)


# --- HWP ------------------------------------------------------------------

_PARA_TEXT = 67
_SINGLE = {0, 10, 13, 24, 25, 26, 27, 28, 29, 30, 31}


def read_hwp(data: bytes) -> str:
    import olefile

    with olefile.OleFileIO(io.BytesIO(data)) as ole:
        flags = struct.unpack_from("<I", ole.openstream("FileHeader").read(), 36)[0]
        if flags & 2:
            raise ValueError("암호가 걸린 HWP")
        folder = "ViewText" if flags & 4 else "BodyText"
        if flags & 4:
            raise ValueError("배포용 HWP")
        sections = sorted(
            (e for e in ole.listdir() if e[0] == folder), key=lambda e: int(re.sub(r"\D", "", e[-1]) or 0)
        )
        parts = []
        for entry in sections:
            raw = ole.openstream(entry).read()
            parts.append(hwp_records_to_text(_inflate(raw) if flags & 1 else raw))
    return "\n".join(parts)


def _inflate(raw: bytes) -> bytes:
    engine = zlib.decompressobj(-15)
    out = engine.decompress(raw, MAX_UNPACKED)
    if engine.unconsumed_tail:
        raise ValueError("압축을 풀면 너무 큰 파일")
    return out


def hwp_records_to_text(data: bytes) -> str:
    lines, position = [], 0
    while position + 4 <= len(data):
        header = struct.unpack_from("<I", data, position)[0]
        tag, size = header & 0x3FF, header >> 20
        position += 4
        if size == 0xFFF:
            size = struct.unpack_from("<I", data, position)[0]
            position += 4
        if tag == _PARA_TEXT:
            lines.append(_hwp_paragraph(data[position : position + size]))
        position += size
    return "\n".join(lines)


def _hwp_paragraph(raw: bytes) -> str:
    units = struct.unpack(f"<{len(raw) // 2}H", raw[: len(raw) // 2 * 2])
    out, index = [], 0
    while index < len(units):
        unit = units[index]
        if unit < 32:
            out.append("\n" if unit in (10, 13) else " ")
            # 표·그림 같은 개체 표시는 여덟 칸을 차지한다.
            index += 1 if unit in _SINGLE else 8
        else:
            out.append(chr(unit))
            index += 1
    return "".join(out).encode("utf-16", "surrogatepass").decode("utf-16", "replace")


# --- HWPX, DOCX -----------------------------------------------------------


def _read_zip(name: str, data: bytes) -> ReadResult:
    with zipfile.ZipFile(io.BytesIO(data)) as archive:
        if sum(i.file_size for i in archive.infolist()) > MAX_UNPACKED:
            return ReadResult("too_large", problem=f"{name}: 압축을 풀면 너무 큽니다.")
        names = archive.namelist()
        sections = sorted(
            (n for n in names if re.fullmatch(r"Contents/section\d+\.xml", n)), key=lambda n: int(re.findall(r"\d+", n)[0])
        )
        if sections:
            return ReadResult("hwpx", _clean("\n".join(_xml_text(archive.read(n)) for n in sections)))
        if "word/document.xml" in names:
            return ReadResult("docx", _clean(_xml_text(archive.read("word/document.xml"))))
    return ReadResult("unsupported", problem=f"{name}: 압축 파일과 엑셀은 자동으로 열지 않습니다.")


def _xml_text(data: bytes) -> str:
    """문단(p)마다 줄을 바꾸며 글자(t)를 모은다. HWPX와 DOCX가 같은 구조를 쓴다."""
    if b"<!DOCTYPE" in data[:2048]:
        raise ValueError("허용하지 않는 XML")
    out: list[str] = []

    def walk(node: ElementTree.Element) -> None:
        tag = node.tag.rsplit("}", 1)[-1]
        if tag == "t":
            out.append("".join(node.itertext()))
            return
        if tag in ("tab", "br", "lineBreak"):
            out.append(" ")
        for child in node:
            walk(child)
        if tag == "p":
            out.append("\n")

    walk(ElementTree.fromstring(data))
    return "".join(out)


# --- PDF, 이미지 ----------------------------------------------------------


def _read_pdf(data: bytes) -> ReadResult:
    import pymupdf

    with pymupdf.open(stream=data, filetype="pdf") as document:
        if document.needs_pass:
            return ReadResult("error", problem="암호가 걸린 PDF입니다.")
        text = _clean("\n".join(page.get_text() for page in document))
        if len(text) >= 40 * len(document) or len(text) >= 400:
            return ReadResult("pdf", text)
        images = []
        for page in list(document)[:MAX_PDF_PAGES]:
            images += prepare_image(page.get_pixmap(dpi=130).tobytes("png"))
        problem = f"PDF {len(document)}쪽 중 {MAX_PDF_PAGES}쪽까지만 읽었습니다." if len(document) > MAX_PDF_PAGES else ""
        return ReadResult("pdf_image", text, images[:MAX_TILES], problem)


def prepare_image(data: bytes) -> list[bytes]:
    """가로 폭을 줄이고, 세로로 긴 포스터는 조금씩 겹치게 잘라 JPEG로 돌려준다."""
    from PIL import Image

    with Image.open(io.BytesIO(data)) as image:
        if image.width * image.height > _MAX_PIXELS:
            raise ValueError("이미지가 너무 큼")
        image = image.convert("RGB")
        if image.width > _TILE_WIDTH:
            image = image.resize((_TILE_WIDTH, round(image.height * _TILE_WIDTH / image.width)))
        tiles, top, overlap = [], 0, 120
        while True:
            bottom = min(top + _TILE_HEIGHT, image.height)
            out = io.BytesIO()
            image.crop((0, top, image.width, bottom)).save(out, "JPEG", quality=88)
            tiles.append(out.getvalue())
            if bottom >= image.height or len(tiles) >= MAX_TILES:
                return tiles
            top = bottom - overlap
