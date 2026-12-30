// 비서 화면. 점수와 날짜는 다시 계산하지 않고 서버가 준 값(agent/screen.py의 Screen)을 그대로 그린다.
"use strict";

const PATHS = {
  home: "M4 11l8-7 8 7v9h-5v-6H9v6H4z", chat: "M4 5h16v11H11l-5 4v-4H4z", belt: "M7 3.5h10v6a5 5 0 01-10 0zM7 5.5H3.5v1.5a4 4 0 004 4M17 5.5h3.5v1.5a4 4 0 01-4 4M12 14.5v3M7.5 17.5h9v3.5h-9z",
  cal: "M4 6h16v14H4zM4 10.5h16M8 3.5v4M16 3.5v4", acts: "M5 6.5h14M5 12h14M5 17.5h9", check: "M5 12.5l4.5 4.5L19 7.5", right: "M9 5.5l6.5 6.5L9 18.5",
  left: "M15 5.5L8.5 12l6.5 6.5", down: "M5.5 9l6.5 6.5L18.5 9", up: "M12 19V5M6 11l6-6 6 6", x: "M7 7l10 10M17 7L7 17", out: "M14 4h6v6M20 4l-9 9M18 14v6H4V6h6",
  user: "M12 12.5a4 4 0 100-8 4 4 0 000 8zM4.5 20c1-4 4-5.5 7.500-5.500s6.500 1.500 7.500 5.500", bell: "M6 17V11a6 6 0 0112 0v6l1.500 1.500h-15zM10 21h4", ask: "M12 8v5M12 16.500v.01M12 3.500a8.500 8.500 0 100 17 8.500 8.500 0 000-17z",
};
const icon = (name, size = 21, width = 1.8) => `<svg width="${size}" height="${size}" viewBox="0 0 24 24" stroke-width="${width}" aria-hidden="true"><path d="${PATHS[name]}"/></svg>`;
const esc = (v) => String(v ?? "").replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" })[c]);
const safe = (url) => (/^https?:\/\//.test(url || "") ? esc(url) : "");
const num = (n) => Number(n).toLocaleString("ko-KR");
const link = (url, label, cls = "lk", mark = true) => (safe(url) ? `<a class="${cls}" href="${safe(url)}" target="_blank" rel="noopener noreferrer">${label}${mark ? icon("out", 15, 2) : ""}</a>` : "");
const $ = (id) => document.getElementById(id);
const WEEK = "일월화수목금토";
const day = (text) => new Date(`${text.slice(0, 10)}T00:00:00`);
const iso = (d) => `${d.getFullYear()}-${String(d.getMonth() + 1).padStart(2, "0")}-${String(d.getDate()).padStart(2, "0")}`;

let st = null; // 서버에서 받은 것
const ui = { view: "home", tab: "open", notice: null, picks: {}, chat: [], others: false, filled: false, month: null, day: null, adding: false, busy: false };

// --- 서버 ---------------------------------------------------------------------

async function send(path, body) {
  const options = body === undefined ? {} : { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(body) };
  let response;
  try {
    response = await fetch(path, options);
  } catch {
    throw new Error("벨로와 연결이 끊겼어요. 서버가 켜져 있는지 확인해 주세요.");
  }
  const value = await response.json();
  if (!response.ok) throw new Error(value.error || "처리하지 못했어요.");
  return value;
}

async function run(work) {
  if (ui.busy) return;
  ui.busy = true;
  try {
    await work();
  } catch (error) {
    toast(error.message);
  } finally {
    ui.busy = false;
  }
}

function take(reply, quiet = false) {
  if (reply.people) st = reply;
  else st.screen = reply.screen;
  draw();
  if (!quiet && reply.lines?.length) toast(reply.lines.join(" "), reply.undo);
}

let timer;
const bar = $("toast");
const place = () => (document.querySelector("dialog[open]") || document.body).append(bar); // 창이 떠 있으면 창 안에 넣어야 가려지지 않고 누를 수 있다.
function toast(text, undo) {
  place();
  $("toast").innerHTML = `<span>${esc(text)}</span>${undo ? `<button data-do="undo" data-value="${esc(undo.value)}">${esc(undo.label)}</button>` : ""}`;
  $("toast").classList.add("on");
  clearTimeout(timer);
  timer = setTimeout(() => $("toast").classList.remove("on"), Math.max(undo ? 8000 : 5000, text.length * 90));
}

// --- 틀 -----------------------------------------------------------------------

const MENU = [["home", "홈"], ["chat", "대화"], ["belt", "내 벨트"], ["acts", "활동"], ["cal", "일정"]];

function go(view, rest = "") {
  location.hash = rest ? `${view}/${rest}` : view;
}

function route() {
  const [view, ...rest] = decodeURIComponent(location.hash.slice(1)).split("/");
  ui.view = MENU.some(([v]) => v === view) ? view : "home";
  if (ui.view === "acts") {
    if (["open", "going", "rest"].includes(rest[0])) [ui.tab, ui.notice] = [rest[0], null];
    else ui.notice = rest[0] || null;
  }
  draw();
  $("main").scrollTop = 0;
  window.scrollTo(0, 0);
}

function draw() {
  if (!st) return;
  const s = st.screen;
  const item = ([v, label], size) => `<a href="#${v}" ${ui.view === v || size === 25 && v === "home" && ui.view === "acts" ? 'aria-current="page"' : ""}>${icon(v, size)}${label}${size === 21 && v === "acts" && s.cards.length ? `<em>${s.cards.length}</em>` : ""}</a>`;
  $("side").innerHTML = `<div class="logo">BELT Mate</div>${MENU.map((m) => item(m, 21)).join("")}
    <button class="who" data-do="me"><span>${icon("user", 18)}</span><span class="grow"><p class="b">${st.mine ? "내 정보" : "가상 학생"}</p><p class="m sm">${me(s)}</p></span></button>`;
  $("tabs").innerHTML = MENU.filter(([v]) => v !== "acts").map((m) => item(m, 25)).join("");
  const box = document.activeElement?.name === "text" ? document.activeElement : null;
  const kept = box ? [box.value, box.closest("form").dataset.at] : null;
  $("main").innerHTML = { home, chat, belt, acts, cal }[ui.view]();
  if (kept) {
    const next = document.querySelector(`form[data-at="${kept[1]}"] input`);
    if (next) [next.value] = kept, next.focus();
  }
}

const me = (s) => `${s.student.grade ? `${s.student.grade}학년, ` : ""}목표 ${esc(s.student.target_belt)}`;
const avatar = () => `<div class="av ${st.avatar ? "pic" : ""}">${icon("belt", 24, 2)}</div>`;
const today = () => { const d = day(st.screen.now); return `${d.getMonth() + 1}월 ${d.getDate()}일 ${WEEK[d.getDay()]}요일`; };
const left = (n) => (n === null || n === undefined ? "" : n < 0 ? "지남" : n === 0 ? "오늘" : `D-${n}`);
const hot = (n) => (n !== null && n <= 5 ? "hot" : "");
const tag = (c) => `<span class="tag ${c.quiet ? "n" : ""}">${esc(c.chip)}</span>`;

// --- 활동 하나 ------------------------------------------------------------------

function chosen(c) {
  if (ui.picks[c.notice_id] !== undefined) return ui.picks[c.notice_id];
  if (!c.pick) { const open = c.rows.filter((r) => r.state === "good"); return open.length === 1 ? c.rows.indexOf(open[0]) : -1; }
  const good = c.rows.findIndex((r) => r.offering_id === c.pick && r.state === "good" && (!c.pick_start || r.start === c.pick_start));
  return good >= 0 ? good : c.rows.findIndex((r) => r.offering_id === c.pick);
}

function bars(row, [from, to]) {
  const at = (h) => Math.min(Math.max(((h - from) / (to - from)) * 100, 0), 100);
  const box = (s, cls) => `<i class="${cls}" style="left:${at(s.start)}%;width:${at(s.end) - at(s.start)}%"></i>`;
  const hits = row.busy.map((b) => ({ start: Math.max(b.start, row.mine.start), end: Math.min(b.end, row.mine.end) })).filter((h) => h.end > h.start);
  return row.busy.map((b) => box(b, "busy")).join("") + box(row.mine, hits.length ? "mine cross" : "mine") + hits.map((h) => box(h, "hit")).join("");
}

function dates(c, legend = false) {
  const at = chosen(c);
  if (c.rows.length < 2) return c.rows[0]?.when ? `<p class="m" style="margin-top:8px">${esc([`${c.rows[0].when} ${c.rows[0].clock}`.trim(), c.rows[0].short].filter(Boolean).join(", "))}</p>` : "";
  const drawn = c.rows.every((r) => r.mine);
  const named = !drawn || c.rows.some((r) => r.label.length > 5);
  const rows = c.rows.map((r, n) => `<button class="dr ${named ? "named" : ""} ${drawn ? "bars" : ""}" role="radio" aria-checked="${n === at}" ${r.button ? "" : "disabled"} data-do="pick" data-notice="${esc(c.notice_id)}" data-row="${n}">
      <span class="rd"></span><span class="name">${esc(drawn && !named ? r.when : r.label)}${drawn && !named ? `<span>${esc(r.clock)}</span>` : ""}</span>
      ${drawn ? `<span class="tl" title="${esc(`${r.when} ${r.clock}`)}">${bars(r, c.hours)}</span>` : `<span class="mid m">${esc(r.when)}</span>`}
      <span class="end">${esc(r.short)}</span></button>`);
  const [from, to] = c.hours;
  const hours = [];
  for (let h = from; h <= to; h += 3) hours.push(`<span style="left:${((h - from) / (to - from)) * 100}%">${h}시</span>`);
  const key = `<div class="key"><span><i class="k-mine"></i>내 일정</span><span><i style="background:var(--b)"></i>고른 활동</span><span><i style="background:#f3c9c5;border:1px solid #cf7a73"></i>겹치는 시간</span></div>`;
  return `<div class="dates" role="radiogroup" aria-label="${c.same ? "날짜" : "활동"} 고르기">${rows.join("")}</div>${drawn && !named ? `<div class="dates" style="margin-top:0"><div class="ticks"><div>${hours.join("")}</div></div></div>${legend ? key : ""}` : ""}`;
}

function buttons(c, size = "") {
  const row = c.rows[chosen(c)] || (c.rows.length === 1 ? c.rows[0] : null);
  const back = c.buttons.find((b) => b.action === "restore");
  if (back) return `<button class="btn t ${size}" data-do="act" data-action="restore" data-id="${esc(back.offering_id)}">되돌리기</button>`;
  const drop = c.buttons.find((b) => b.action === "dismiss");
  if (c.quiet || !drop) return "";
  const main = row?.button ? `<button class="btn ${size}" data-do="act" data-action="select" data-id="${esc(row.offering_id)}" data-start="${esc(row.start)}">${esc(row.button)}</button>` : `<button class="btn ${size}" disabled>하나를 골라 주세요</button>`;
  return `${main}<button class="btn q ${size}" data-do="act" data-action="dismiss" data-id="${esc(drop.offering_id)}">관심 없어요</button>`;
}

const until = (c) => (c.opens_text ? `신청 ${esc(c.opens_text)}부터 ${c.due_text ? `${esc(c.due_text)}까지` : ""}` : c.due_text ? `신청 마감 ${esc(c.due_text)}` : "마감은 공지에서 확인");
const notes = (c) => (c.notes.length ? `<ul class="notes">${c.notes.map((n) => `<li>${esc(n)}</li>`).join("")}</ul>` : "");

const plain = (s) => (s.plain_count ? `<p class="m sm" style="margin-top:10px">신청할 활동이 없는 안내 공지 ${s.plain_count}개는 뺐어요.</p>` : "");

const hero = (c) => `<article class="card hero"><div class="hero-top">${tag(c)}<h2>${esc(c.name)}</h2><span class="m">${until(c)}</span></div>
  <p class="line">${esc(c.line)}</p>${dates(c)}${notes(c)}
  <div class="acts">${buttons(c)}<a class="lk" href="#acts/${esc(c.notice_id)}">이유 보기</a></div></article>`;

const line = (c) => `<li class="li"><div class="grow"><p class="row gap" style="flex-wrap:wrap">${tag(c)}<a class="b" href="#acts/${esc(c.notice_id)}">${esc(c.name)}</a></p><p class="m sm" style="margin-top:3px">${esc(c.hint)}</p></div>${c.dismissed ? buttons(c, "s") : icon("right", 18)}</li>`;

function going(rows) {
  const list = rows.map((g) => `<li class="li" style="flex-wrap:wrap"><div class="grow" style="min-width:200px"><p class="b">${esc(g.name)}</p><p class="sm ${g.ask ? "" : "m"}">${esc(g.text)}</p>${g.note ? `<p class="sm b" style="color:var(--r)">${esc(g.note)}</p>` : ""}</div>
    <div class="row gap" style="flex-wrap:wrap">${g.buttons.map((b, n) => `<button class="btn s ${n ? "q" : "t"}" data-do="act" data-action="${esc(b.action)}" data-id="${esc(b.offering_id)}">${esc(b.label)}</button>`).join("")}${link(g.source_url, "공지")}</div></li>`);
  return `<ul>${list.join("")}</ul>`;
}

// --- 홈 ------------------------------------------------------------------------

function home() {
  const s = st.screen, rest = [...s.cards.slice(1), ...s.others], asks = s.going.some((g) => g.ask);
  const mine = s.going.length ? `<section class="card"><h2>고른 활동</h2>${going(s.going)}</section>` : "";
  return `<div class="home"><div class="center">
    <header class="top">${avatar()}<div class="grow"><p class="m">${today()}</p><h1>${esc(s.headline)}</h1></div><button class="phone x" data-do="me" aria-label="내 정보">${icon("user", 23)}</button></header>
    <div class="indent">${!st.mine && !st.people.some((p) => p.key === "me") ? `<section class="card row sp" style="gap:16px;flex-wrap:wrap"><div class="grow" style="min-width:200px"><p class="b">지금은 가상 학생의 화면이에요</p><p class="m sm">내 정보를 넣으면 나에게 맞는 공지와 남은 점수를 알려 드려요.</p></div><button class="btn s t" data-do="fresh">내 정보로 시작하기</button></section>` : ""}${s.data_origin === "manual" ? `<section class="card row sp" style="gap:16px;flex-wrap:wrap"><div class="grow" style="min-width:200px"><p class="b">아직 JUMP 엑셀이 없어요</p><p class="m sm">넣어 주시면 이미 채운 항목은 빼고 알려 드려요.</p></div><button class="btn s t" data-do="me">엑셀 넣기</button></section>` : ""}${asks ? mine : ""}${s.cards[0] ? hero(s.cards[0]) : `<section class="card"><p>맞는 공지가 올라오면 알려 드릴게요. 따로 확인하지 않으셔도 돼요.</p></section>`}
      ${rest.length ? `<section class="card" style="padding-block:15px"><button class="fold" data-do="others" aria-expanded="${ui.others}"><b class="b">나머지 공지 ${s.others_count}개</b><span class="m sm">${esc(s.others_text)}</span>${icon("down", 19)}</button>${ui.others ? `<ul style="margin-top:8px">${rest.map(line).join("")}</ul>${plain(s)}` : ""}</section>` : ""}
      ${asks ? "" : mine}<a class="btn t phone" href="#acts" style="width:100%;margin-top:12px">활동 전체 보기</a></div>
    <div class="talk">${talk(ui.chat.slice(-2))}</div>${composer("home")}
  </div><aside class="aside">${side()}</aside></div>`;
}

function side() {
  const s = st.screen, soon = s.entries.filter((e) => e.kind !== "deadline" && !e.past).slice(0, 4);
  const todos = s.todos.length ? s.todos : s.cards.filter((c) => c.due).sort((a, b) => a.due.localeCompare(b.due)).slice(0, 3).map((c) => ({ title: `${c.name} 신청`, text: c.due_text, days_left: c.days_left, notice: c.notice_id }));
  return `<section><div class="row sp"><h2>${s.todos.length ? "해야 할 일" : "곧 마감되는 신청"}</h2><span class="m sm">${todos.length ? `${todos.length}개` : ""}</span></div>
      ${todos.length ? `<ul>${todos.map((t) => `<li class="li"><span class="d ${hot(t.days_left)}">${left(t.days_left)}</span><div class="grow"><p class="b">${esc(t.title)}</p><p class="m sm">${esc(t.text)}</p></div>${t.notice ? `<a class="btn s t" href="#acts/${esc(t.notice)}">보기</a>` : link(t.source_url, "공지 열기", "btn s t", false)}</li>`).join("")}</ul>` : `<p class="empty">마감이 다가온 것이 없어요.</p>`}</section>
    <section><div class="row sp"><h2>내 벨트</h2><a class="lk" href="#belt">자세히</a></div><p class="big">${s.data_origin === "manual" ? `목표 ${esc(s.belt)}` : esc(s.belt_headline.replace(" 남았어요", ""))}</p>${strips(s)}<div style="margin-top:8px">${s.meters.map(meter).join("")}</div></section>
    <section><div class="row sp"><h2>다가오는 일정</h2><a class="lk" href="#cal">일정</a></div>${soon.length ? soon.map((e) => `<div class="row gap" style="padding:7px 0"><span class="b" style="width:74px">${short(e.day)}</span><span class="grow">${esc(e.title)}</span><span class="m sm">${esc(e.clock.split("~")[0])}</span></div>`).join("") : `<p class="empty">일정을 알려 주시면 비어 있는 날짜를 골라 드려요.</p>`}</section>`;
}

const short = (text) => { const d = day(text); return `${d.getMonth() + 1}/${d.getDate()}(${WEEK[d.getDay()]})`; };

// --- 대화 ----------------------------------------------------------------------

function talk(rows) {
  return rows.map(({ q, a }, n) => `<p class="bub">${esc(q)}</p>${a ? `<div class="say">${avatar()}<div class="body">${a.lines.map((l) => `<p>${esc(l)}</p>`).join("")}
    ${a.items.length ? `<ul class="found">${a.items.map((i) => `<li class="li"><div class="grow"><p class="b">${esc(i.title)}</p>${i.text ? `<p class="m sm">${esc(i.text)}</p>` : ""}</div>${i.chip ? `<span class="tag n">${esc(i.chip)}</span>` : ""}${i.notice_id ? `<a class="btn s t" href="#acts/${esc(i.notice_id)}">보기</a>` : link(i.source_url, "공지 열기", "btn s t", false)}</li>`).join("")}</ul>` : ""}
    ${a.buttons.length ? `<div class="row gap" style="margin-top:11px;flex-wrap:wrap">${a.buttons.map((b) => (b.kind === "url" ? link(b.value, esc(b.label), "btn s t") : b.kind === "undo" && (n < rows.length - 1 || a.gone) ? "" : `<button class="btn s ${["card", "act"].includes(b.kind) ? "t" : "q"}" data-do="follow" data-kind="${esc(b.kind)}" data-value="${esc(b.value)}">${esc(b.label)}</button>`)).join("")}</div>` : ""}</div></div>` : ""}`).join("");
}

function composer(at) {
  const last = ui.chat.at(-1)?.a, chips = (last?.more.length ? last.more : st.examples).slice(0, 4);
  return `<div class="foot"><div class="chips">${chips.map((c) => `<button class="chip" data-do="ask" data-value="${esc(c)}">${esc(c)}</button>`).join("")}</div>
    <form class="ask" data-do="send" data-at="${at}"><input name="text" autocomplete="off" maxlength="300" aria-label="질문" placeholder="${at === "belt" ? "내 벨트에 대해 물어보세요. 예: 선택 점수는 뭘로 채워?" : "질문, 공지 주소, 내 일정을 입력하세요"}"><button aria-label="보내기">${icon("up", 19, 2.3)}</button></form>
    ${at === "chat" ? `<p class="hint">"월요일은 피하고 싶어", "1월 8일 9시~12시 치과"처럼 말하면 기억해요. 이름과 학번은 적지 마세요.</p>` : ""}</div>`;
}

function chat() {
  return `<div class="chat"><header class="top">${avatar()}<div><h1 style="font-size:20px">벨로</h1><p class="m sm">내 벨트, 공지, 일정에 대해 답해요</p></div></header>
    <div class="talk" aria-live="polite">${ui.chat.length ? talk(ui.chat) : `<div class="say">${avatar()}<div class="body"><p>${esc(st.screen.headline)}.</p><p>${esc(st.screen.belt_headline)}.</p></div></div>`}</div>${composer("chat")}</div>`;
}

async function ask(text) {
  if (!text.trim()) return;
  if (ui.view !== "home" || matchMedia("(max-width: 900px)").matches) go("chat");
  const reply = await send("/api/ask", { text });
  ui.chat.push({ q: text.trim(), a: reply.answer });
  take(reply, true);
  requestAnimationFrame(() => { const box = $("main"); box.scrollTop = box.scrollHeight; if (matchMedia("(max-width: 900px)").matches) window.scrollTo(0, document.body.scrollHeight); });
}

// --- 내 벨트 --------------------------------------------------------------------

const strips = (s) => `<div class="belts">${s.belts.map((b) => `<div class="${b.state}"><i class="${b.belt}"></i><p>${b.belt}</p><p>${{ done: "완료", now: "진행 중", next: "다음" }[b.state]}</p></div>`).join("")}</div>`;
const wide = (m) => { const have = m.have ?? (m.left === 0 ? m.need : 0); return [Math.min(have / m.need, 1) * 100, Math.max(Math.min((m.planned ?? have) / m.need, 1) - Math.min(have / m.need, 1), 0) * 100]; };
const track = (m, plan) => { const [a, b] = wide(m); return `<div class="bar" role="img" aria-label="${esc(m.label)} ${m.have === null ? "" : num(m.have)} / ${num(m.need)}${m.unit}"><i style="width:${a}%"></i>${plan && b ? `<i class="p" style="width:${b}%"></i>` : ""}</div>`; };
const goal = (m) => (m.have === null && m.left === 0 ? ` ${num(m.need)}${m.unit} 이상` : ` / ${num(m.need)}${m.unit}`);
const have = (m) => (m.have !== null ? num(m.have) : m.left === 0 ? "채움" : "확인 필요");
const apart = (m) => [m.waiting && `승인 대기 ${num(m.waiting)}점은 아직 더하지 않았어요`, m.marked && `들어왔다고 표시한 ${num(m.marked)}점은 엑셀로 확인한 뒤에 더해요`].filter(Boolean).map((t) => `<p class="m sm" style="margin-top:6px">${t}</p>`).join("");
const meter = (m) => `<div class="meter"><div class="row sp"><span class="b">${m.label}</span><span><b>${have(m)}</b><span class="m">${goal(m)}</span></span></div>${track(m, false)}${apart(m)}</div>`;

function belt() {
  const s = st.screen, p = s.plan, synced = day(s.synced_at), names = { doing: "하는 중", now: "지금 신청할 것", anytime: "공지 없이 할 수 있는 것", wait: "공지를 기다릴 것" };
  const step = (t) => `<li class="li"><div class="grow"><p class="row gap" style="flex-wrap:wrap"><span class="b">${esc(t.title)}</span><span class="tag n">${{ required: "필수", elective: "선택", total: "총점" }[t.kind]}${t.points && t.when !== "wait" ? ` +${num(t.points)}점` : ""}</span></p><p class="m sm" style="margin-top:2px">${esc(t.text)}</p></div>${t.when === "now" ? (card(t.offering_id || t.offering_ids[0]) ? `<a class="btn s t" href="#acts/${esc(card(t.offering_id || t.offering_ids[0]).notice_id)}">보기</a>` : link(t.source_url, "공지", "lk")) : t.when === "wait" ? `<span class="m sm row" style="gap:5px">${icon("bell", 17)}</span>` : link(t.source_url, "공지", "lk")}</li>`;
  const groups = Object.entries(names).map(([w, name]) => [name, p.steps.filter((t) => t.when === w)]).filter(([, rows]) => rows.length);
  const most = Math.max(...s.breakdown.map((b) => b.points), 1), elective = s.meters.find((m) => m.key === "elective");
  const filled = `<section class="card"><h2>채운 필수 ${s.filled.length}개</h2>${s.filled.length ? `<ul class="checks">${s.filled.map((f) => `<li class="li">${icon("check", 19, 2.2)}<span class="grow">${esc(f.name)}</span><span class="m sm">${esc(f.detail)}</span></li>`).join("")}</ul>` : `<p class="empty">아직 없어요.</p>`}</section>`;
  const bare = !(elective && s.breakdown.length) && !p.ways.length; // 선택 점수가 없는 벨트는 채운 필수를 옆에 둔다.
  return `<div class="page"><header class="row sp" style="gap:24px;flex-wrap:wrap;margin-bottom:20px"><div class="row" style="gap:14px">${avatar()}<div><h1>${esc(s.belt_headline)}</h1><p class="m sm">${s.data_origin === "manual" ? "JUMP 엑셀을 넣기 전이라 이미 채운 항목은 빠져 있어요" : `JUMP 자료 ${synced.getFullYear()}년 ${synced.getMonth() + 1}월 ${synced.getDate()}일 기준`}</p></div></div><div style="width:min(360px,100%)">${strips(s)}</div></header>
    <div class="three">${s.meters.map((m) => `<section class="card"><h3>${m.label}</h3><p class="num">${have(m)}<span class="m">${goal(m)}</span></p>${track(m, true)}<div class="row sp m sm" style="margin-top:9px"><span>${m.left === null ? "엑셀을 올려 주세요" : m.left ? `${num(m.left)}${m.unit} 남음` : "다 채움"}</span>${m.planned !== null && wide(m)[1] ? `<span>모두 하면 ${num(m.planned)}${m.unit}</span>` : ""}</div>${apart(m)}</section>`).join("")}</div>
    <p class="legend">${s.meters.some((m) => wide(m)[1]) ? `<i></i>옅은 부분은 하는 중인 것과 지금 신청할 활동 ${p.forecast.activities}개를 모두 했을 때예요.` : ""}</p>
    <div class="two"><div><section class="card"><h2>이 순서로 하면 돼요</h2>${p.lines.map((l) => `<p class="m" style="margin-top:3px">${esc(l)}</p>`).join("")}${groups.map(([name, rows]) => `<p class="group">${name}</p><ul>${rows.map(step).join("")}</ul>`).join("")}</section>
      ${bare ? "" : filled}</div>
    <div>${bare ? filled : ""}${elective && s.breakdown.length ? `<section class="card"><h2>선택 점수 ${num(elective.have ?? 0)}점의 구성</h2><div style="margin-top:8px">${s.breakdown.map((b) => `<div class="part" title="${esc(b.name)} ${num(b.points)}점"><span class="sm">${esc(b.name)}</span><i style="width:${(b.points / most) * 100}%"></i><b class="sm">${num(b.points)}점</b></div>`).join("")}</div></section>` : ""}
      ${p.ways.length ? `<section class="card"><h2>선택 점수를 채우는 방법</h2><ul>${p.ways.slice(0, ui.ways ? 99 : 5).map((w) => `<li class="li"><div class="grow"><p class="b">${esc(w.name)}</p><p class="m sm">${esc(w.when)}</p></div><span class="tag n">${esc(w.points)}</span></li>`).join("")}</ul>${p.ways.length > 5 ? `<button class="lk" data-do="ways" style="margin-top:8px">${ui.ways ? "줄이기" : `${p.ways.length}개 모두 보기`}</button>` : ""}</section>` : ""}
      ${p.ahead.length ? `<section class="card"><h2>그다음 벨트</h2>${p.ahead.map((a) => `<div class="li"><span class="b grow">${a.belt}</span><span class="m sm">${[a.required && `필수 ${a.required}개`, a.elective && `선택 ${num(a.elective)}점`, a.total && `총점 ${num(a.total)}점`].filter(Boolean).join(", ")} 남음</span></div>`).join("")}</section>` : ""}
      ${s.notes.length ? `<section class="card"><h2>확인해 주세요</h2><ul class="notes">${s.notes.map((n) => `<li>${esc(n)}</li>`).join("")}</ul></section>` : ""}</div></div></div>`;
}

const all = () => [...st.screen.cards, ...st.screen.others];
const card = (id) => all().find((c) => c.rows.some((r) => r.offering_id === id));

// --- 활동 ----------------------------------------------------------------------

function acts() {
  const s = st.screen, small = matchMedia("(max-width: 900px)").matches;
  const near = [...s.cards].sort((a, b) => (a.due || "9").localeCompare(b.due || "9"));
  if (ui.notice && s.others.some((c) => c.notice_id === ui.notice)) ui.tab = "rest";
  else if (ui.notice && s.cards.some((c) => c.notice_id === ui.notice)) ui.tab = "open";
  const rows = ui.tab === "rest" ? s.others : near;
  const open = all().find((c) => c.notice_id === ui.notice) || (small || ui.tab === "going" ? null : rows[0]);
  const tabs = [["open", `신청 가능 ${s.cards.length}`], ["going", `고른 활동 ${s.going.length}`], ["rest", `나머지 ${s.others.length}`]];
  const pick = (c) => `<a class="pick" href="#acts/${esc(c.notice_id)}" ${open === c ? 'aria-current="true"' : ""}><div class="row sp">${tag(c)}<span class="d ${hot(c.days_left)}" style="width:auto">${c.quiet ? "" : left(c.days_left)}</span></div><h3>${esc(c.name)}</h3><p class="m sm">${c.quiet ? esc(c.hint) : until(c)}</p>${c.quiet ? "" : `<p class="sm" style="margin-top:5px${c.pick ? ";color:var(--g)" : ""}">${esc(c.hint)}</p>`}</a>`;
  const list = ui.tab === "going" ? (s.going.length ? `<section class="card">${going(s.going)}</section>` : `<p class="empty">아직 고른 활동이 없어요.</p>`) : `<p class="m sm">${ui.tab === "open" ? "마감이 가까운 순서" : "지금 신청하지 않아도 되는 공지"}</p>${rows.map(pick).join("") || `<p class="empty">없어요.</p>`}${ui.tab === "rest" ? plain(s) : ""}`;
  const elective = s.meters.find((m) => m.key === "elective");
  const sum = ui.tab === "open" && elective && elective.planned > elective.have ? `<p class="sm m" style="margin-top:14px">계획대로 하면 선택 점수가 ${num(elective.planned)}점이 돼요.</p>` : "";
  return `<div class="split ${ui.notice ? "open" : ""}"><div class="list"><h1>활동</h1><div class="seg" role="tablist">${tabs.map(([k, label]) => `<button role="tab" aria-selected="${ui.tab === k}" data-do="tab" data-value="${k}">${label}</button>`).join("")}</div>${list}${sum}</div>
    <div class="detail">${open ? detail(open) : `<div class="in"><p class="empty">${ui.tab === "going" ? "신청하거나 다녀온 뒤 버튼을 눌러 주시면 점수를 이어서 계산해 드려요." : "왼쪽에서 활동을 골라 주세요."}</p></div>`}</div></div>`;
}

function detail(c) {
  const mark = { pass: ["check", 2.3], fail: ["x", 2.2], check: ["ask", 1.8] };
  return `<div class="in"><div class="row sp"><a class="back x" href="#acts/${c.quiet ? "rest" : "open"}" aria-label="목록으로">${icon("left", 24, 2)}</a><span class="grow">${tag(c)}</span>${link(c.source_url, "공지 원문")}</div>
    <h1>${esc(c.name)}</h1><p class="m">${esc(c.organizer)}${c.organizer ? ", " : ""}${until(c)}</p><p style="margin-top:12px">${esc(c.quiet ? c.hint : c.line)}</p>
    ${c.rows.length > 1 || c.rows[0]?.when ? `<section><h2>${c.rows.length > 1 && !c.quiet ? (c.same ? "날짜 고르기" : "활동 고르기") : "일정"}</h2>${dates(c, true)}</section>` : ""}${notes(c)}<hr>
    <div class="pair"><section><h2>${c.quiet ? "이렇게 봤어요" : "추천한 이유"}</h2>${c.reasons.map((r) => `<div class="why ${r.state}">${icon(...[mark[r.state][0], 20, mark[r.state][1]])}<div><p class="b">${esc(r.text)}</p>${r.detail ? `<p class="m sm">${esc(r.detail)}</p>` : ""}</div></div>`).join("")}</section>
    ${c.quotes.length ? `<section><h2>공지에서 확인한 내용</h2><div class="quote">${c.quotes.map((q) => `<p>${esc(q.label)}: <mark>${esc(q.text)}</mark></p>`).join("")}</div></section>` : ""}</div></div>
    ${buttons(c) ? `<div class="bot">${buttons(c)}<span class="m sm">${c.quiet ? "" : "할 일과 일정에 넣어요. 신청은 공지에서 직접 해요."}</span></div>` : ""}`;
}

// --- 일정 ----------------------------------------------------------------------

function cal() {
  const s = st.screen, now = day(s.now), first = s.entries.find((e) => day(e.day) >= now);
  ui.month ||= iso(first ? day(first.day) : now).slice(0, 7);
  const [y, m] = ui.month.split("-").map(Number), blank = new Date(y, m - 1, 1).getDay(), count = new Date(y, m, 0).getDate(), cells = [];
  for (let n = 1; n <= count; n++) {
    const key = `${ui.month}-${String(n).padStart(2, "0")}`, rows = s.entries.filter((e) => e.day === key), kinds = [...new Set(rows.map((e) => e.kind))];
    cells.push(`<button class="day ${rows.length ? "has" : ""} ${key === iso(now) ? "today" : ""}" aria-pressed="${ui.day === key}" aria-label="${m}월 ${n}일, 일정 ${rows.length}개" data-do="day" data-value="${key}"><span>${n}</span><span class="dots" style="width:auto;height:5px;display:flex">${kinds.map((k) => `<i class="k-${k}"></i>`).join("")}</span></button>`);
  }
  const rows = s.entries.filter((e) => (ui.day ? e.day === ui.day : e.day.startsWith(ui.month)));
  const entry = (e) => { const d = day(e.day), drop = e.number !== null ? `data-number="${e.number}"` : e.weekly !== null ? `data-weekly="${e.weekly}"` : ""; return `<li class="li"><span class="when"><b>${d.getDate()}</b><br><span class="m sm">${WEEK[d.getDay()]}</span></span><span class="stripe k-${e.kind}"></span><div class="grow"><p class="b">${esc(e.title)}</p><p class="m sm">${esc(e.clock) || (e.kind === "deadline" ? "시각은 공지에서 확인" : "")}</p></div>${drop ? `<button class="x" data-do="drop" ${drop} aria-label="${esc(e.title)} 지우기">${icon("x", 18)}</button>` : link(e.source_url, "공지 열기", "btn s t", false)}</li>`; };
  return `<div class="page"><header class="row sp" style="margin-bottom:16px"><div class="row" style="gap:6px"><h1>${y}년 ${m}월</h1><button class="x" data-do="month" data-value="-1" aria-label="지난달">${icon("left", 20)}</button><button class="x" data-do="month" data-value="1" aria-label="다음 달">${icon("right", 20)}</button></div><button class="btn s t" data-do="adding">${ui.adding ? "닫기" : "내 일정 넣기"}</button></header>
    ${ui.adding ? `<form class="card" data-do="event" novalidate style="margin-bottom:14px"><h2>내 일정 넣기</h2><p class="m sm">이 시간과 겹치는 날짜는 권하지 않아요. 대화에서 "1월 8일 9시~12시 아르바이트"라고 하셔도 돼요.</p><div class="form"><label class="f">이름<input name="label" maxlength="20" placeholder="아르바이트"></label><label class="f">날짜<input name="day" type="date" required value="${ui.day || iso(now)}"></label><label class="f">시작<input name="from" type="time" required value="13:00"></label><label class="f">끝<input name="to" type="time" required value="17:00"></label><button class="btn">넣기</button></div></form>` : ""}
    <div class="cal"><section class="card"><div class="month">${[...WEEK].map((d) => `<span>${d}</span>`).join("")}${"<i></i>".repeat(blank)}${cells.join("")}</div><div class="key" style="justify-content:center;margin-top:12px"><span><i class="dot k-deadline"></i>신청 마감</span><span><i class="dot k-belt"></i>벨트 활동</span><span><i class="dot k-mine"></i>내 일정</span></div></section>
    <section class="card"><h2>${ui.day ? short(ui.day) : `${m}월 일정`}</h2>${rows.length ? `<ul>${rows.map(entry).join("")}</ul>` : `<p class="empty">일정이 없어요.</p>`}</section></div></div>`;
}

// --- 내 정보 --------------------------------------------------------------------

const DAYS = [["MON", "월"], ["TUE", "화"], ["WED", "수"], ["THU", "목"], ["FRI", "금"], ["SAT", "토"], ["SUN", "일"]];

function openMe(fresh = false) {
  const s = st.screen, who = fresh ? { preference: { avoid_days: [] } } : s.student, own = st.people.some((p) => p.key === "me");
  const field = (q) => {
    const value = who[q.field], label = `${esc(q.text)}${q.required ? "" : " <small>모르면 비워 두세요</small>"}`;
    if (q.kind === "choice" || q.kind === "yes_no") {
      const options = q.kind === "yes_no" ? { true: "예", false: "아니요" } : q.choices;
      return `<label class="f">${label}<select name="${q.field}" ${q.required ? "required" : ""}><option value="">고르기</option>${Object.entries(options).map(([k, v]) => `<option value="${esc(k)}" ${String(value ?? "") === k ? "selected" : ""}>${esc(v)}</option>`).join("")}</select></label>`;
    }
    return `<label class="f">${label}<input name="${q.field}" ${q.kind === "number" ? 'type="number" min="1" max="20"' : 'maxlength="60"'} value="${esc(Array.isArray(value) ? value.join(", ") : value ?? "")}"></label>`;
  };
  if ($("me").contains(bar)) document.body.append(bar);
  $("me").innerHTML = `<div class="row sp"><h2 style="font-size:20px">${fresh ? "내 정보로 시작하기" : "내 정보"}</h2><button class="x" data-do="close" aria-label="닫기">${icon("x", 22)}</button></div>
    <p class="m sm">답은 이 컴퓨터에만 저장하고 AI 모델에는 보내지 않아요.${st.mine || fresh ? "" : " 지금은 가상 학생이라 고친 것을 저장하지 않아요."}</p>
    ${fresh ? "" : `<section><h3>누구의 화면인가요</h3><div class="chips" style="margin:8px 0 0">${st.people.map((p) => `<button class="chip" aria-pressed="${p.key === st.who}" data-do="who" data-value="${p.key}">${esc(p.label.split(" · ")[0].replace(/^가상 /, ""))}</button>`).join("")}${own ? "" : `<button class="chip" data-do="fresh">내 정보로 시작하기</button>`}</div></section>`}
    ${st.mine && !fresh ? `<section><h3>JUMP 엑셀</h3><p class="m sm">벨트 이수현황과 포인트 승인내역을 넣어 주세요. 하나씩 올려도 먼저 올린 것은 그대로 남아요. 학기에 한두 번이면 충분해요.</p><label class="btn t s" style="margin-top:9px;cursor:pointer">엑셀 고르기<input type="file" accept=".xlsx" multiple hidden data-do="excel"></label></section>` : ""}
    <form data-do="${fresh ? "start" : "save"}" novalidate><section class="form">${st.questions.map(field).join("")}</section>
      ${fresh ? "" : `<section><h3>취향</h3><p class="m sm">날짜가 여럿일 때 고르는 데만 써요.</p><p class="sm" style="margin-top:10px">피하고 싶은 요일</p><div class="chips" style="margin-top:6px">${DAYS.map(([k, v]) => `<button type="button" class="chip" name="avoid" value="${k}" aria-pressed="${who.preference.avoid_days.includes(k)}" data-do="toggle">${v}</button>`).join("")}</div>
      <label class="f" style="max-width:240px">좋아하는 시간<select name="like_time">${[["", "상관없어요"], ["morning", "오전"], ["afternoon", "오후"], ["evening", "저녁"]].map(([k, v]) => `<option value="${k}" ${(who.preference.like_time || "") === k ? "selected" : ""}>${v}</option>`).join("")}</select></label></section>`}
      <button class="btn" style="width:100%;margin-top:22px">${fresh ? "시작하기" : "저장하기"}</button></form>
    ${fresh ? "" : `<section><h3>시연용 날짜</h3><p class="m sm">공지는 예시예요. 날짜를 옮기면 다녀온 뒤의 화면을 볼 수 있어요.</p><form data-do="now" novalidate class="row gap" style="margin-top:8px"><label class="f"><input type="date" name="now" required aria-label="시연용 날짜" value="${s.now.slice(0, 10)}" style="margin:0"></label><button class="btn q">옮기기</button></form></section>`}`;
  if (!$("me").open) $("me").showModal();
}

function values(form) {
  const body = {};
  for (const q of st.questions) {
    const raw = form.elements[q.field].value.trim();
    body[q.field] = raw === "" ? (q.kind === "text" ? (q.field === "majors" ? [] : "") : null)
      : q.kind === "yes_no" ? raw === "true" : q.field === "majors" ? raw.split(/[,/]/).map((v) => v.trim()).filter(Boolean) : q.kind === "number" || q.field === "grade" ? Number(raw) : raw;
  }
  return body;
}

function openSheet(sheet) {
  $("sheet").innerHTML = `<div class="row" style="gap:13px">${avatar()}<div><h2 style="font-size:20px">${esc(sheet.title)}</h2><p class="m">${esc(sheet.text)}</p></div></div>
    <ol class="steps">${sheet.steps.map((t, n) => `<li><span>${n + 1}</span><div><p class="b">${esc(t.name)}</p><p class="m sm">${esc(t.detail)}</p></div></li>`).join("")}</ol>
    <div class="stack">${link(sheet.source_url, "공지 열고 신청하기", "btn")}<button class="btn q" data-do="close">나중에 할게요</button><button class="plain" data-do="undo" data-value="missed:${esc(sheet.offering_id)}">할 일에서 빼기</button></div>`;
  $("sheet").showModal();
}

// --- 누르기 ---------------------------------------------------------------------

const closeAll = () => document.querySelectorAll("dialog[open]").forEach((d) => d.close());

async function act(action, id, start) {
  const reply = await send("/api/act", { action, offering_id: id, start });
  if (action === "select") delete ui.picks[card(id)?.notice_id]; // 남은 활동은 줄 순서가 달라진다.
  if (ui.view === "acts" && action === "select") go("acts", "going");
  take(reply, Boolean(reply.sheet));
  if (reply.sheet) openSheet(reply.sheet);
}

const DO = {
  me: () => openMe(), fresh: () => openMe(true), close: closeAll,
  others: () => { ui.others = !ui.others; draw(); }, ways: () => { ui.ways = !ui.ways; draw(); },
  adding: () => { ui.adding = !ui.adding; draw(); }, tab: (d) => go("acts", d.value),
  pick: (d) => { ui.picks[d.notice] = Number(d.row); draw(); document.querySelector(`[data-notice="${CSS.escape(d.notice)}"][data-row="${d.row}"]`)?.focus(); },
  day: (d) => { ui.day = ui.day === d.value ? null : d.value; draw(); },
  month: (d) => { const [y, m] = ui.month.split("-").map(Number); ui.month = iso(new Date(y, m - 1 + Number(d.value), 1)).slice(0, 7); ui.day = null; draw(); },
  toggle: (d, el) => el.setAttribute("aria-pressed", el.getAttribute("aria-pressed") !== "true"),
  act: (d) => run(() => act(d.action, d.id, d.start)),
  ask: (d) => run(() => ask(d.value)),
  undo: (d) => run(async () => { closeAll(); $("toast").classList.remove("on"); if (d.value === "memory") { const last = ui.chat.at(-1)?.a; if (last) last.gone = true; take(await send("/api/undo", {})); } else await act(...d.value.split(/:(.*)/s)); }),
  follow: (d) => { if (d.kind === "ask") return DO.ask(d); if (d.kind === "undo") return DO.undo(d); if (d.kind === "card") return go("acts", d.value); if (d.kind === "act") return run(() => act(...d.value.split(/:(.*)/s))); if (d.value === "me") return openMe(); const [view, tab] = d.value.split(":"); go(view, { rest: "rest", going: "going" }[tab]); },
  drop: (d) => run(async () => take(await send("/api/event/drop", d.number !== undefined ? { number: Number(d.number) } : { weekly: Number(d.weekly) }))),
  who: (d) => run(async () => { bar.classList.remove("on"); Object.assign(ui, { picks: {}, chat: [], month: null, day: null }); take(await send("/api/who", { who: d.value })); openMe(); }),
};

document.addEventListener("close", place, true); // 창을 닫아도 안내는 남긴다.

document.addEventListener("click", (event) => {
  const el = event.target.closest("[data-do]");
  if (el && el.tagName !== "FORM" && el.tagName !== "INPUT" && DO[el.dataset.do]) DO[el.dataset.do](el.dataset, el);
  else if (event.target.tagName === "DIALOG") event.target.close();
});

const SUBMIT = {
  send: (form) => { const text = form.elements.text.value; form.elements.text.value = ""; return ask(text); },
  event: async (form) => { const v = (n) => form.elements[n].value; const reply = await send("/api/event", { label: v("label"), start: `${v("day")}T${v("from")}`, end: `${v("day")}T${v("to")}` }); ui.adding = false; ui.month = v("day").slice(0, 7); take(reply); },
  save: async (form) => { const avoid = [...form.querySelectorAll('[name=avoid][aria-pressed="true"]')].map((b) => b.value); const reply = await send("/api/me", { ...values(form), preference: { avoid_days: avoid, like_time: form.elements.like_time.value || null } }); closeAll(); ui.picks = {}; take(reply); },
  start: async (form) => { const state = await send("/api/start", values(form)); Object.assign(ui, { picks: {}, chat: [], month: null, day: null }); take(state); openMe(); toast("저장했어요. JUMP 엑셀을 넣으시면 이미 채운 항목까지 확인해 드려요."); },
  now: async (form) => { const state = await send("/api/now", { now: `${form.elements.now.value}T18:00` }); Object.assign(ui, { picks: {}, month: null, day: null }); closeAll(); take(state); },
};

// 브라우저의 말풍선 대신 칸 이름 옆에 무엇이 빠졌는지 적는다.
function mark(el) {
  const label = el.closest("label.f"), v = el.validity;
  label?.querySelector(".err")?.remove();
  el.toggleAttribute("aria-invalid", !v.valid);
  if (v.valid || !label) return v.valid;
  el.setAttribute("aria-invalid", "true");
  const said = v.badInput ? (el.type === "number" ? "숫자로 적어 주세요" : "다시 확인해 주세요") : v.rangeUnderflow || v.rangeOverflow ? `${el.min}~${el.max} 사이로 적어 주세요` : v.stepMismatch ? "소수점 없이 적어 주세요" : el.tagName === "SELECT" || el.type === "date" ? "골라 주세요" : "적어 주세요";
  const err = Object.assign(document.createElement("span"), { className: "err", textContent: said });
  label.insertBefore(err, label.querySelector("small, input, select"));
  return false;
}

function complete(form) {
  const wrong = [...form.elements].filter((el) => el.willValidate && !mark(el));
  wrong[0]?.focus({ preventScroll: true });
  wrong[0]?.closest("label.f")?.scrollIntoView({ block: "center", behavior: "smooth" });
  return !wrong.length;
}

for (const kind of ["input", "change"]) document.addEventListener(kind, (event) => { if (event.target.hasAttribute?.("aria-invalid")) mark(event.target); });

document.addEventListener("submit", (event) => {
  const work = SUBMIT[event.target.dataset.do];
  if (!work) return;
  event.preventDefault();
  if (!complete(event.target)) return;
  run(() => work(event.target));
});

document.addEventListener("change", (event) => {
  if (event.target.dataset.do !== "excel") return;
  run(async () => {
    const files = await Promise.all([...event.target.files].map((f) => new Promise((done, fail) => { const r = new FileReader(); r.onload = () => done(r.result.split(",")[1] || ""); r.onerror = () => fail(new Error("파일을 읽지 못했어요.")); r.readAsDataURL(f); })));
    event.target.value = "";
    if (!files.length) return;
    const reply = await send("/api/excel", { files });
    closeAll();
    take(reply);
  });
});

document.addEventListener("keydown", (event) => { // 날짜는 화살표로도 옮긴다.
  const row = event.target.closest?.('[role="radio"]');
  if (!row || !["ArrowDown", "ArrowUp"].includes(event.key)) return;
  event.preventDefault();
  const rows = [...row.parentElement.querySelectorAll('[role="radio"]:not(:disabled)')], at = rows.indexOf(row) + (event.key === "ArrowDown" ? 1 : -1);
  rows[(at + rows.length) % rows.length].click();
});

window.addEventListener("hashchange", route);
send("/api/state").then((state) => { st = state; route(); }, (error) => { $("main").innerHTML = `<p class="loading">${esc(error.message)}</p>`; });
