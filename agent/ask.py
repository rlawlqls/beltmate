"""질문에 답하기. 화면에 이미 있는 자료(screen.py)로만 답하고, 답할 수 없으면 그렇다고 말한다.

질문은 규칙으로만 알아듣는다. 질문에 이름이나 학번이 섞일 수 있어 AI 모델에는 보내지 않는다.
"""

from __future__ import annotations

import re
from datetime import datetime, timedelta
from typing import Literal

from .contracts import CheckIn, Model
from .match import say_day
from .remember import find_belt, known
from .rules import belt_rule
from .screen import Card, Screen, josa

EXAMPLES = ["뭐가 남았어?", "이번 주 마감", "선택 점수 채우는 법", "뭐부터 하면 돼?"]


class Go(Model):
    """답 아래의 버튼. view는 화면 이동, url은 공지 열기, ask는 이어서 묻기."""

    label: str
    kind: Literal["view", "url", "ask", "card", "undo"]
    value: str = ""


class Item(Model):
    title: str
    text: str = ""
    chip: str = ""
    source_url: str = ""
    notice_id: str = ""  # 있으면 활동 화면을 연다.


class Answer(Model):
    lines: list[str]
    items: list[Item] = []
    buttons: list[Go] = []
    more: list[str] = []  # 이어서 물어볼 만한 것
    known: bool = True  # 답할 수 있었는지


_BELT = Go(label="내 벨트 보기", kind="view", value="belt")


def answer(text: str, screen: Screen) -> Answer:
    said = re.sub(r"\s+", " ", text).strip()
    if not said:
        return Answer(lines=["무엇이든 물어보세요."], more=EXAMPLES)
    if found := re.search(r"https?://\S+", said):
        return _link(found[0], screen)
    card, going = _find(said, screen)
    has = lambda pattern: re.search(pattern, said) is not None
    if has(r"(내|나)\s*(정보|에\s*대해)|기억하(는|고)|뭘?\s*알고"):
        return Answer(lines=known(screen.student), buttons=[Go(label="내 정보 고치기", kind="view", value="me")])
    if has(r"^(안녕|하이|반가|고마|감사|ㅎㅇ)"):
        return Answer(lines=["필요한 공지는 제가 확인할게요. 궁금한 것을 물어보세요."], more=EXAMPLES)
    if going and not has(r"남았|채우"):
        return _going(going)
    if card and has(r"왜|이유"):
        return _why(card)
    if has(r"왜|이유") and has(r"\d\s*(차|회|기|일)|날짜|추천|권") and screen.cards:
        return _why(screen.cards[0])
    if card and not has(r"채우|남았"):
        return _about(card)
    if has(r"벨트.*(신청|받|따|딸).*(돼|되|있|언제)|언제.*(딸|따|받을)"):
        return _ready(screen)
    if has(r"승인.*(대기|언제|기다)|대기"):
        return _waiting(screen)
    if has(r"다가오|일정|시간표|스케줄"):
        return _entries(screen)
    if has(r"마감|까지\s*신청|이번\s*주|다음\s*주|이번\s*달|오늘|내일|급한"):
        return _deadlines(said, screen)
    if has(r"채우|방법|뭘로|무엇으로|어떻게.*(점수|포인트)|(점수|포인트).*(주는|어디)"):
        return _ways(screen)
    if has(r"들은|들었|채운|완료|끝낸|한\s*것"):
        return _filled(screen)
    belt = find_belt(said)
    if belt and belt != screen.belt and has(r"남|필수|조건|요건|필요|뭐|무엇|몇"):
        return _other_belt(belt, screen)
    if has(r"조건|요건|필요한\s*(것|거|게)|필수.*(뭐|무엇|목록)"):
        return _rule(belt or screen.belt)
    if has(r"뭐부터|무엇부터|순서|계획|먼저|뭐\s*해야|뭘\s*해야|어떻게\s*해"):
        return _plan(screen)
    if has(r"추천|신청할|할\s*만한|새\s*공지|들을\s*(것|거|만)|공지"):
        return _news(screen)
    if has(r"총점") and not has(r"필수|선택"):
        return _total(screen)
    if has(r"남|부족|얼마|몇\s*(점|개)|점수|필수|선택|총점|어디까지"):
        return _left(screen)
    return Answer(lines=["아직 답할 수 없는 질문이에요.", "벨트에 남은 것, 마감, 활동 공지, 내 일정은 답해 드릴 수 있어요."], more=EXAMPLES, known=False)


# --- 활동 찾기 ------------------------------------------------------------------

_SKIP = {
    "교육", "활동", "프로그램", "공지", "신청", "마감", "점수", "필수", "선택", "포인트", "학년도", "일정", "언제", "추천", "이유", "날짜", "대상", "이번", "다음",
    "오늘", "내일", "전북대", "전북대학교", "대학교", "학교", "학생", "벨트", "방법", "특강", "과정", "하는", "있는", "신청할", "재학생", "겨울방학", "참여", "안내", "모집",
}


def _find(text: str, screen: Screen) -> tuple[Card | None, CheckIn | None]:
    """질문에 이름이 나온 활동. 낱말이 통째로 이름에 들어 있을 때만 찾은 것으로 본다."""
    words = set()
    for word in re.findall(r"[가-힣A-Za-z]{2,}", text):
        bare = re.sub(r"(?<=[가-힣]{2})(?:은|는|이|가|을|를|의|에|에서|으로|로|도|만|이야|야)$", "", word)
        stem = re.sub(r"(?<=[가-힣]{2})(?:교육|특강|캠프|공모전|검사)$", "", bare)
        words |= {w for w in (word, bare, stem) if w not in _SKIP and len(w) >= 2}

    def score(name: str) -> int:
        return max((len(w) for w in words if w.lower() in name.lower()), default=0)

    names = lambda c: " ".join([c.name, *(r.label for r in c.rows)])
    going = max(screen.going, key=lambda c: score(c.name), default=None)
    card = max([*screen.cards, *screen.others], key=lambda c: score(names(c)), default=None)
    if going and score(going.name) and score(going.name) >= (score(names(card)) if card else 0):
        return None, going
    return (card if card and score(names(card)) else None), None


def _open(card: Card) -> list[Go]:
    rows = [Go(label="날짜 비교" if len(card.rows) > 1 else "자세히 보기", kind="card", value=card.notice_id)]
    return rows + ([Go(label="공지 원문", kind="url", value=card.source_url)] if card.source_url else [])


def _why(card: Card) -> Answer:
    if card.quiet:
        return Answer(lines=[card.hint], buttons=_open(card))
    lines = []
    for row in card.rows:
        if row.state == "clash":
            lines.append(f"{josa(_day(row), '은')} {row.note}")
    pick = next((r for r in card.rows if r.offering_id == card.pick and r.state == "good" and card.pick_start in (None, r.start)), None)
    if pick and len(card.rows) > 1:
        reason = card.why.split("? ", 1)[-1]
        lines.append(reason.replace("이 회차로", josa(pick.label, "으로")) if "이 회차" in reason or "취향" in reason else f"{josa(_day(pick), '은')} 비어 있어요. {reason}")
    elif len(card.rows) > 1:
        lines += [n for n in card.notes if "골라" in n]
    first = next((r for r in card.reasons if r.state == "pass"), None)
    if first and len(lines) < 3:
        lines.append(f"이 활동을 하면 {first.text}.")
    return Answer(lines=lines or [card.line], buttons=_open(card))


def _day(row) -> str:
    return f"{row.label}({row.when.split(' ')[0]})" if row.when and row.when.split(" ")[0] not in row.label else row.label


def _about(card: Card) -> Answer:
    lines = [card.line if not card.quiet else card.hint]
    if card.opens_text:
        lines.append(f"신청은 {card.opens_text}부터 {card.due_text}까지예요." if card.due_text else f"신청은 {card.opens_text}에 열려요.")
    elif card.due_text:
        lines.append(f"신청 마감은 {card.due_text}{'이었어요' if (card.days_left or 0) < 0 else '이에요'}.")
    items = [Item(title=r.label, text=f"{r.when} {r.clock}".strip(), chip=r.short) for r in card.rows if r.when][:4]
    return Answer(lines=[f"'{card.name}' 공지예요.", *lines], items=items if len(items) > 1 else [], buttons=_open(card), more=[f"{card.name[:12]} 왜 추천해?"] if not card.quiet else [])


def _going(row: CheckIn) -> Answer:
    return Answer(lines=[f"'{row.name}'은 이미 고르신 활동이에요.", row.text], buttons=[Go(label="신청함 보기", kind="view", value="acts:going"), *([Go(label="공지 원문", kind="url", value=row.source_url)] if row.source_url else [])])


def _link(url: str, screen: Screen) -> Answer:
    number = re.search(r"/Board/(\d+)|[?&](?:id|no|seq)=(\d+)", url)
    wanted = next(filter(None, number.groups()), None) if number else None
    card = next((c for c in [*screen.cards, *screen.others] if c.source_url and (c.source_url == url.rstrip(").,") or c.notice_id == wanted)), None)
    if card:
        return _about(card)
    if row := next((g for g in screen.going if g.source_url == url or wanted and f"/{wanted}/" in g.source_url), None):
        return _going(row)
    return Answer(lines=["아직 받아 둔 공지가 아니에요.", "지금은 확인을 마친 공지만 답할 수 있어요."], buttons=[Go(label="확인한 공지 보기", kind="view", value="acts:rest")], known=False)


# --- 벨트 -----------------------------------------------------------------------


def _left(screen: Screen) -> Answer:
    steps = [s for s in screen.plan.steps if s.kind == "required" and s.when != "doing"]
    items = [Item(title=s.title, text=s.text, chip="필수", source_url=s.source_url) for s in steps[:5]]
    lines = [f"{screen.belt_headline}."]
    meter = next((m for m in screen.meters if m.key == "elective"), None)
    if screen.data_origin == "manual":
        lines.append("아직 JUMP 엑셀이 없어서 이미 채운 항목은 빼지 못했어요.")
    elif meter and meter.left and meter.have is not None:
        lines.append(f"선택 점수는 지금 {meter.have:g}점이고, {meter.need:g}점이 필요해요.")
    if waiting := [f"{m.label} {m.waiting:g}점" for m in screen.meters if m.waiting]:
        lines.append(f"승인을 기다리는 점수가 따로 있어요({', '.join(waiting)}).")
    if len(steps) > 5:
        lines.append(f"필수는 먼저 할 것 5개만 보여 드려요. 나머지 {len(steps) - 5}개는 내 벨트에 있어요.")
    return Answer(lines=lines, items=items, buttons=[_BELT], more=["뭐부터 하면 돼?", "선택 점수 채우는 법"])


def _total(screen: Screen) -> Answer:
    total = next(m for m in screen.meters if m.key == "total")
    if total.left is None:
        return Answer(lines=["총점은 아직 몰라요. JUMP 포인트 승인내역 엑셀을 올려 주시면 알려 드릴게요."], buttons=[Go(label="엑셀 올리기", kind="view", value="me")])
    now = f"지금 {total.have:,g}점이고, " if total.have is not None else ""
    lines = [f"{screen.belt} 총점은 {now}{total.need:,g}점이 필요해요."]
    lines.append(f"{total.left:,g}점 남았어요." if total.left else "이미 채웠어요.")
    return Answer(lines=lines, buttons=[_BELT], more=["뭐가 남았어?"])


def _plan(screen: Screen) -> Answer:
    label = {"doing": "하는 중", "now": "지금 신청", "anytime": "언제든", "wait": "공지 대기"}
    items = [Item(title=s.title, text=s.text, chip=label[s.when], source_url=s.source_url) for s in screen.plan.steps[:4]]
    return Answer(lines=screen.plan.lines or [f"{screen.belt_headline}."], items=items, buttons=[_BELT], more=["이번 주 마감"])


def _ready(screen: Screen) -> Answer:
    if screen.complete:
        return Answer(lines=[f"{screen.belt}에 필요한 것을 모두 채웠어요.", "JUMP에서 벨트를 신청하시면 돼요."], buttons=[_BELT])
    if screen.ready:
        return Answer(lines=["표시하신 대로면 모두 채웠지만 아직 엑셀로 확인하지 못했어요.", "JUMP 엑셀을 새로 올려 주시면 신청해도 되는지 확인해 드릴게요."], buttons=[Go(label="엑셀 올리기", kind="view", value="me")])
    wait = [f"'{s.title}' 항목" if s.kind == "required" else {"elective": "선택 점수", "total": "총점"}[s.kind] for s in screen.plan.steps if s.when == "wait"]
    lines = [f"아직이에요. {screen.belt_headline}."]
    lines.append(f"{f'{wait[0]} 외 {len(wait) - 1}개는' if len(wait) > 1 else josa(wait[0], '은')} 맞는 공지를 기다려야 해서 언제 끝날지는 말씀드리기 어려워요." if wait else "계획한 것을 모두 하면 채워져요.")
    return Answer(lines=lines, buttons=[_BELT], more=["뭐부터 하면 돼?"])


def _waiting(screen: Screen) -> Answer:
    rows = [f"{m.label} {m.waiting:g}점" for m in screen.meters if m.waiting]
    if not rows:
        return Answer(lines=["승인을 기다리는 점수는 없어요."], buttons=[_BELT])
    return Answer(lines=[f"승인을 기다리는 점수는 {', '.join(rows)}이에요.", "확인된 점수에는 아직 더하지 않았어요."], buttons=[_BELT])


def _ways(screen: Screen) -> Answer:
    meter = next((m for m in screen.meters if m.key == "elective"), None)
    if not meter or not meter.left:
        total = next(m for m in screen.meters if m.key == "total")
        if total.left:
            return Answer(lines=[f"총점이 {total.left:g}점 남았어요.", "큰사람포인트를 주는 활동이면 무엇이든 총점에 들어가요."], buttons=[Go(label="신청할 수 있는 활동", kind="view", value="acts")])
        return Answer(lines=["채워야 할 선택 점수가 없어요."], buttons=[_BELT])
    now = [Item(title=c.name, text=f"{c.due_text}까지 신청" if c.due_text else "", chip=c.chip, notice_id=c.notice_id) for c in screen.cards if c.role == "elective"]
    ways = [Item(title=w.name, text=w.when, chip=w.points) for w in screen.plan.ways]
    lines = [f"선택 점수가 {meter.left:g}점 남았어요."]
    lines.append(f"지금 신청할 수 있는 활동은 {len(now)}개예요." if now else "지금 신청할 수 있는 활동은 없어요. 이런 활동이 선택 점수로 인정돼요.")
    return Answer(lines=lines, items=[*now[:3], *ways[: 6 - len(now[:3])]], buttons=[_BELT], more=["이번 주 마감", "뭐부터 하면 돼?"])


def _filled(screen: Screen) -> Answer:
    if not screen.filled:
        return Answer(lines=[f"{screen.belt} 필수 항목 중 채운 것은 아직 없어요."], buttons=[_BELT])
    return Answer(lines=[f"{screen.belt} 필수 항목은 {len(screen.filled)}개를 채우셨어요."], items=[Item(title=f.name, text=f.detail) for f in screen.filled], buttons=[_BELT])


def _other_belt(belt: str, screen: Screen) -> Answer:
    if row := next((a for a in screen.plan.ahead if a.belt == belt), None):
        parts = [f"필수 {row.required}개"] if row.required else []
        parts += [f"선택 {row.elective:g}점"] if row.elective else []
        parts += [f"총점 {row.total:g}점"] if row.total else []
        return Answer(lines=[f"{belt}까지는 {', '.join(parts)} 남았어요." if parts else f"{belt}에 필요한 것은 모두 채웠어요.", f"{screen.belt}부터 채우시면 돼요."], buttons=[_BELT], more=[f"{belt} 조건이 뭐야?"])
    return _rule(belt)


def _rule(belt: str) -> Answer:
    rule = belt_rule(belt)
    least = [f"총점 {rule['total_min']:,}점"] + ([f"선택 점수 {rule['elective_min']:,}점"] if rule["elective_min"] else [])
    return Answer(lines=[f"{josa(belt, '은')} {', '.join(least)} 이상이고, 필수 항목이 {len(rule['required'])}개예요."],
                  items=[Item(title=r["name"], text=r.get("how", "")) for r in rule["required"]], buttons=[_BELT])


# --- 마감과 일정 ------------------------------------------------------------------


def _deadlines(text: str, screen: Screen) -> Answer:
    today = screen.now.date()
    monday = today - timedelta(days=today.weekday())
    if "오늘" in text:
        name, first, last = "오늘", today, today
    elif "내일" in text:
        name, first, last = "내일", today + timedelta(days=1), today + timedelta(days=1)
    elif re.search(r"다음\s*주", text):
        name, first, last = "다음 주", monday + timedelta(days=7), monday + timedelta(days=13)
    elif re.search(r"이번\s*주", text):
        name, first, last = "이번 주", today, monday + timedelta(days=6)
    elif re.search(r"이번\s*달", text):
        name, first, last = "이번 달", today, (today.replace(day=1) + timedelta(days=32)).replace(day=1) - timedelta(days=1)
    else:
        name, first, last = "", today, datetime.max.date()
    rows = [(t.due, Item(title=t.title, text=t.text, chip=f"D-{t.days_left}" if t.days_left else "오늘", source_url=t.source_url)) for t in screen.todos if t.due]
    rows += [(c.due, Item(title=c.name, text=f"{c.due_text}까지 신청", chip=c.chip, notice_id=c.notice_id)) for c in screen.cards if c.due]
    rows.sort(key=lambda r: r[0])
    mine = [item for due, item in rows if first <= due.date() <= last]
    if mine:
        return Answer(lines=[f"{name + '에 ' if name else ''}마감되는 것은 {len(mine)}개예요."], items=mine[:6], more=["뭐부터 하면 돼?"])
    later = next(((due, item) for due, item in rows if due.date() > last), None)
    lines = [f"{name + '에는 ' if name else ''}마감되는 것이 없어요."]
    if later:
        lines.append(f"가장 가까운 마감은 {later[0].month}월 {later[0].day}일이에요.")
    return Answer(lines=lines, items=[later[1]] if later else [], more=["다음 주 마감"] if name == "이번 주" else [])


def _entries(screen: Screen) -> Answer:
    rows = [e for e in screen.entries if e.day >= screen.now.date()][:6]
    if not rows:
        return Answer(lines=["다가오는 일정이 없어요.", "'1월 8일 9시~12시 아르바이트'처럼 말씀하시면 기억할게요."], buttons=[Go(label="일정 보기", kind="view", value="cal")])
    kind = {"deadline": "신청 마감", "belt": "벨트 활동", "mine": "내 일정"}
    return Answer(lines=["다가오는 일정이에요."], items=[Item(title=e.title, text=f"{say_day(e.day)} {e.clock}".strip(), chip=kind[e.kind], source_url=e.source_url) for e in rows],
                  buttons=[Go(label="일정 보기", kind="view", value="cal")])


def _news(screen: Screen) -> Answer:
    if not screen.cards:
        return Answer(lines=["지금 신청할 활동은 없어요. 맞는 공지가 올라오면 알려 드릴게요."], more=["뭐가 남았어?"])
    items = [Item(title=c.name, text=c.hint, chip=c.chip, notice_id=c.notice_id) for c in screen.cards[:5]]
    return Answer(lines=[f"지금 도움이 되는 활동은 {len(screen.cards)}개예요."], items=items, buttons=[Go(label="활동 보기", kind="view", value="acts")], more=["이번 주 마감"])
