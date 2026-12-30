import io
import struct
import zipfile

import httpx
import pytest

from agent.fetch import FetchError, allowed, load
from agent.readers import hwp_records_to_text, prepare_image, read_file


def _zip(files):
    out = io.BytesIO()
    with zipfile.ZipFile(out, "w") as archive:
        for name, text in files.items():
            archive.writestr(name, text)
    return out.getvalue()


def _image(width, height):
    from PIL import Image

    out = io.BytesIO()
    Image.new("RGB", (width, height), "white").save(out, "PNG")
    return out.getvalue()


def test_hwp_paragraphs_skip_control_objects():
    text = "신청 기간".encode("utf-16-le") + struct.pack("<8H", 11, 1, 2, 3, 4, 5, 6, 11) + "~ 1. 8.(금)".encode("utf-16-le")
    record = struct.pack("<I", 67 | (len(text) << 20)) + text
    other = struct.pack("<I", 66 | (4 << 20)) + b"\0\0\0\0"
    assert hwp_records_to_text(other + record).split() == ["신청", "기간", "~", "1.", "8.(금)"]


def test_hwpx_and_docx():
    body = '<s xmlns:h="urn:h"><h:p><h:run><h:t>접수 기간: ~ 1. 8.(금)</h:t></h:run></h:p><h:p><h:run><h:t>참여시 10점</h:t></h:run></h:p></s>'
    assert read_file("안내.hwpx", _zip({"Contents/section0.xml": body})).text == "접수 기간: ~ 1. 8.(금)\n참여시 10점"
    assert read_file("안내.docx", _zip({"word/document.xml": body})).kind == "docx"


def test_pdf_text_and_scanned_pdf():
    import pymupdf

    document = pymupdf.open()
    document.new_page().insert_text((50, 80), "신청기간 2027. 1. 8.(금) 17:00까지 " * 3, fontname="korea")
    assert "1. 8.(금)" in read_file("a.pdf", document.tobytes()).text
    empty = pymupdf.open()
    empty.new_page()
    result = read_file("b.pdf", empty.tobytes())
    assert result.kind == "pdf_image" and len(result.images) >= 1


def test_file_type_is_decided_by_content():
    assert read_file("poster.hwp", _image(100, 100)).kind == "image"
    assert read_file("a.zip", _zip({"run.exe": "x"})).kind == "unsupported"
    assert read_file("a.hwp", b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1broken").kind == "error"


def test_long_poster_is_cut_with_overlap():
    assert len(prepare_image(_image(600, 800))) == 1
    assert len(prepare_image(_image(1000, 5000))) == 4


@pytest.mark.parametrize(
    "url, ok",
    [
        ("https://www.jbnu.ac.kr/common/file.do?file=a", True),
        ("https://jbnu.ac.kr.evil.com/a", False),
        ("http://www.jbnu.ac.kr/a", False),
        ("https://user@evil.com/jbnu.ac.kr", False),
        ("https://www.jbnu.ac.kr:8443/a", False),
        ("file:///c:/a", False),
    ],
)
def test_only_school_addresses(url, ok):
    assert allowed(url) is ok


def test_redirect_outside_school_is_refused():
    def handler(request):
        return httpx.Response(302, headers={"location": "http://127.0.0.1/secret"})

    with httpx.Client(transport=httpx.MockTransport(handler)) as client, pytest.raises(FetchError):
        load("https://www.jbnu.ac.kr/a", client)


def test_download_within_school():
    def handler(request):
        if request.url.path == "/a":
            return httpx.Response(302, headers={"location": "/b"})
        return httpx.Response(200, content=b"data")

    with httpx.Client(transport=httpx.MockTransport(handler)) as client:
        assert load("https://www.jbnu.ac.kr/a", client) == b"data"
