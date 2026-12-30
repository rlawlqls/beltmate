"""공지 본문 HTML을 규칙이 읽을 수 있는 글로 바꾼다.

문단과 <br>은 줄바꿈이 되고, 표는 한 행이 '칸 | 칸 | 칸' 한 줄이 된다.
"""

from __future__ import annotations

import re
from html.parser import HTMLParser

_BLOCK = {"p", "div", "li", "ul", "ol", "dl", "dt", "dd", "h1", "h2", "h3", "h4", "h5", "h6", "section", "article", "blockquote", "pre", "hr", "caption", "center"}
_VOID = {"br", "hr", "img", "input", "meta", "link", "col", "wbr", "area", "source", "embed"}
_SKIP = {"script", "style", "head", "title", "noscript", "template"}
_STRUCK = {"s", "strike", "del"}
_LONG_CELL = 4  # 이 줄 수를 넘는 '이름 | 내용' 칸은 문단으로 둔다.


def to_text(html: str) -> str:
    reader = _Reader()
    # Word에서 붙여 넣은 '<![if ...]>' 표시는 글이 아니고 해석기를 멈추게 한다.
    reader.feed(re.sub(r"<!\[(?:[^<>]*>)?", " ", html))
    reader.close()
    return reader.text()


class _Table:
    def __init__(self) -> None:
        self.rows: list[list[tuple[str, int, int]]] = []  # (글, rowspan, colspan)
        self.nested = False


class _Reader(HTMLParser):
    """글은 가장 안쪽 칸(parts의 끝)에 모으고, 칸과 표가 닫힐 때 바깥으로 옮긴다."""

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.parts: list[list[str]] = [[]]
        self.tables: list[_Table] = []
        self.cells: list[tuple[int, int, int] | None] = []  # 표마다 열린 칸의 (rowspan, colspan, 열린 태그 수)
        self.open: list[tuple[str, bool]] = []  # (태그, 버릴 글인지)

    def handle_starttag(self, tag, attrs) -> None:
        values = dict(attrs)
        if tag == "br" or tag in _BLOCK:
            self._write("\n")
        if tag in _VOID:
            return
        if tag == "table":
            self.tables.append(_Table())
            self.cells.append(None)
        elif tag == "tr" and self.tables:
            self._end_cell()
            self.tables[-1].rows.append([])
        elif tag in ("td", "th") and self.tables:
            self._end_cell()
            if not self.tables[-1].rows:
                self.tables[-1].rows.append([])
            self.cells[-1] = (_span(values.get("rowspan")), _span(values.get("colspan")), len(self.open))
            self.parts.append([])
        # 줄을 그어 지운 글은 끝났거나 바뀐 값이므로 새 값과 섞이지 않게 모두 버린다.
        struck = tag in _STRUCK or "line-through" in (values.get("style") or "").lower()
        self.open.append((tag, tag in _SKIP or struck))

    def handle_startendtag(self, tag, attrs) -> None:
        self.handle_starttag(tag, attrs)
        if tag not in _VOID:
            self.handle_endtag(tag)

    def handle_endtag(self, tag) -> None:
        if tag in ("td", "th") and self.tables:
            self._end_cell()
        elif tag == "table" and self.tables:
            self._end_table()
        if tag in _BLOCK:
            self._write("\n")
        # 닫는 태그가 빠진 HTML이 많아 짝이 있을 때만 거기까지 닫는다.
        inside = self.cells[-1][2] if self.cells and self.cells[-1] else 0
        for index in range(len(self.open) - 1, inside - 1, -1):
            if self.open[index][0] == tag:
                del self.open[index:]
                break

    def handle_data(self, data: str) -> None:
        if not any(skip for _, skip in self.open):
            # HTML 소스의 줄바꿈은 화면에서 빈칸이다.
            self._write(re.sub(r"[ \t\r\n\xa0\u200b\ufeff]+", " ", data))

    def text(self) -> str:
        while self.tables:
            self._end_table()
        return _lines("".join(self.parts[0]))

    def _write(self, text: str) -> None:
        self.parts[-1].append(text)

    def _end_cell(self) -> None:
        if self.cells[-1]:
            rows, columns, depth = self.cells[-1]
            self.cells[-1] = None
            del self.open[depth:]
            self.tables[-1].rows[-1].append((_lines("".join(self.parts.pop())), rows, columns))

    def _end_table(self) -> None:
        self._end_cell()
        self.cells.pop()
        table = self.tables.pop()
        if self.tables:
            self.tables[-1].nested = True
        self._write("\n" + _table_text(table) + "\n")


def _span(value: str | None) -> int:
    digits = re.match(r"\s*([0-9]{1,4})", value or "")
    return min(max(int(digits[1]), 1), 50) if digits else 1


def _lines(text: str) -> str:
    lines = (re.sub(r" +", " ", line).strip() for line in text.split("\n"))
    return "\n".join(line for line in lines if line)


def _grid(table: _Table) -> list[list[str]]:
    """합친 칸의 글을 그 칸이 덮은 행과 열에 모두 적는다."""
    grid: list[list[str]] = []
    carried: dict[int, tuple[str, int]] = {}  # 열 → (위에서 내려온 글, 남은 행 수)
    for cells in table.rows:
        row: list[str] = []
        waiting = list(cells)
        while waiting or len(row) in carried:
            column = len(row)
            if column in carried:
                text, left = carried.pop(column)
                row.append(text)
                if left > 1:
                    carried[column] = (text, left - 1)
                continue
            text, rows, columns = waiting.pop(0)
            for shift in range(columns):
                row.append(text)
                if rows > 1:
                    carried[column + shift] = (text, rows - 1)
        if any(row):
            grid.append(row)
    return grid


def _table_text(table: _Table) -> str:
    # 표 안에 표가 있으면 바깥 표는 자리를 잡는 데 쓴 것이다.
    if table.nested:
        return "\n".join(text for cells in table.rows for text, _, _ in cells if text)
    out = []
    for row in _grid(table):
        filled = [cell for cell in dict.fromkeys(row) if cell]
        long = "\n" in filled[-1] and filled[-1].count("\n") >= _LONG_CELL
        if len(filled) == 1:
            out += [filled[0]] if out[-1:] != filled else []
        elif len(filled) == 2 and long:
            out.append(f"{_flat(filled[0])} | {filled[1]}")
        else:
            out.append(" | ".join(map(_flat, row)))
    return "\n".join(out)


def _flat(cell: str) -> str:
    # '|'는 칸을 나누는 글자라 칸 안에서는 쓰지 않는다.
    return cell.replace("\n", " ").replace("|", "/")
