from agent.html_text import to_text


def test_paragraphs_and_breaks_become_lines():
    html = '<style>p{color:red}</style><p>1. 일시: 11. 10.(화)<br style="x">2. 장소: 진수당</p><!-- 메모 --><p>&nbsp;</p><div>3. 문의</div><script>a()</script>'
    assert to_text(html).split("\n") == ["1. 일시: 11. 10.(화)", "2. 장소: 진수당", "3. 문의"]


def test_table_row_is_one_line_and_merged_cells_repeat():
    html = """<table><tr><th>차수</th><th>일시</th><th>신청기간</th></tr>
    <tr><td>1차</td><td><p>5. 14.(목)</p><p>18:00~21:00</p></td><td rowspan="2">4. 20.(월) ~ 5. 6.(수)</td></tr>
    <tr><td>2차</td><td>5. 21.(목)</td></tr></table>"""
    assert to_text(html).split("\n") == [
        "차수 | 일시 | 신청기간",
        "1차 | 5. 14.(목) 18:00~21:00 | 4. 20.(월) ~ 5. 6.(수)",
        "2차 | 5. 21.(목) | 4. 20.(월) ~ 5. 6.(수)",
    ]


def test_layout_table_stays_as_paragraphs():
    html = "<table><tr><td><p>1. 대상: 재학생</p><p>2. 일시: 5. 7.(목)</p></td></tr></table>"
    assert to_text(html).split("\n") == ["1. 대상: 재학생", "2. 일시: 5. 7.(목)"]


def test_struck_text_is_dropped():
    html = '<p>신청기간: <s>~ 11. 9.(월)</s> ~ 11. 12.(목)</p><p><span style="text-decoration: line-through">1차 마감</span>2차 모집</p>'
    assert to_text(html).split("\n") == ["신청기간: ~ 11. 12.(목)", "2차 모집"]


def test_odd_html_does_not_stop_the_reader():
    html = '<![foo[<p>앞</p><![if !supportLists]><table><tr><td rowspan="²">가</td><td colspan="' + "9" * 5000 + '">나</td></tr></table>'
    assert "앞" in to_text(html) and "가" in to_text(html)
