# BELT Mate

전북대학교 큰사람벨트에서 **무엇이 남았고 지금 무엇을 해야 하는지** 알려주는 AI Agent입니다.

JUMP에서 받은 엑셀로 남은 요건을 계산하고, 교내공지의 본문·포스터·첨부파일을 읽어 나에게 맞는 활동과 할 일을 정리합니다. 신청과 제출은 학생이 직접 합니다.

## 폴더

| 폴더 | 내용 | 담당 |
| --- | --- | --- |
| `agent/` | 요건 계산, 공지 읽기, 적합성 판단, 할 일 생성, 다음 행동 결정, 공지 변경 추적 | A |
| `backend/` | 새 공지 수집, 저장, 할 일·일정·알림 관리 | B |
| `frontend/` | 비서 화면. `agent/web.py`가 보여줌 | 함께 |
| `examples/` | 공지 예시와 가상 학생 | 함께 |
| `tests/` | 자동 테스트 | A |

## 비서 화면

```powershell
.venv\Scripts\python -m agent web --example
```

브라우저에 비서 화면이 열립니다. 이 컴퓨터에서만 볼 수 있고, 끝내려면 `Ctrl+C`를 누릅니다. 공지는 예시입니다.

- **홈**: 지금 필요한 활동과 날짜 고르기, 해야 할 일, 내 벨트
- **대화**: "뭐가 남았어?", "면접 왜 3차야?"에 답하고, "1월 8일 9시~12시 치과", "금요일은 피하고 싶어"를 기억. "1월 8일 치과"처럼 시각이 없으면 되묻고, "1월 8일 일정 취소해줘"로 지우고, "면접 교육 신청했어"라고 하면 누를 버튼을 보여 줌
- **내 벨트**: 필수·선택·총점과 남은 항목을 채우는 순서
- **활동**: 신청할 수 있는 공지, 고른 활동, 나머지 공지와 그 까닭
- **일정**: 신청 마감, 벨트 활동, 내 일정

홈의 `내 정보로 시작하기`를 누르면 내 정보를 넣을 수 있습니다. 왼쪽 아래 이름을 누르면 가상 학생을 바꾸거나 시연용 날짜를 옮깁니다. JUMP 엑셀은 하나씩 따로 올려도 되고, 같은 종류만 새것으로 바뀝니다. `--example` 없이 실행하면 저장한 내 정보로 시작합니다. 내 정보와 엑셀은 `local/`에만 저장합니다. 비서 벨로의 그림은 `frontend/public/bello.png`입니다.

같은 계획을 글로만 보려면 `plan`을 씁니다.

```powershell
.venv\Scripts\python -m agent plan --example
```

## 실행

Python 3.12가 필요합니다. Windows PowerShell 기준입니다.

```powershell
python -m venv .venv
.venv\Scripts\pip install -e ".[dev,llm]"
.venv\Scripts\python -m agent demo
.venv\Scripts\python -m agent run
.venv\Scripts\python -m agent talk
.venv\Scripts\python -m pytest
```

`demo`는 가상 학생의 남은 요건과 추천을, `run`은 에이전트가 공지를 조사하고 바뀐 공지에 대응하는 과정을 보여줍니다. `run --live`는 예시 공지의 포스터와 첨부를 학교 서버에서 받아 직접 읽습니다.

`talk`은 비서가 학생에게 하는 말을 보여줍니다. 새 공지가 나에게 **필수인지, 선택인지, 포인트 채우기용인지, 이미 들은 것인지** 구분하고, 여러 회차 중 시간이 되는 것을 권합니다.

내 JUMP 엑셀로 남은 요건을 보려면 파일을 `local/`에 두고 실행합니다. 이 폴더는 깃에 올라가지 않습니다.

```powershell
.venv\Scripts\python -m agent status local\벨트이수현황.xlsx local\포인트승인내역.xlsx --current BLUE --target RED
```

비서를 내 정보로 써 보려면 처음 한 번 `start`를 실행합니다. 벨트, 학년, 학적, 학과 등을 묻고 `local/profile.json`에만 저장합니다. 그 뒤로는 `talk`이 이 정보로 말하고, 휴학생 제외나 유학생 대상 같은 조건을 스스로 확인합니다. 공지는 예시를 씁니다.

```powershell
.venv\Scripts\python -m agent start
.venv\Scripts\python -m agent talk --busy "2027-01-08 09:00~12:00 아르바이트"
```

`--busy`는 여러 번 적을 수 있고, `--avoid FRI`나 `--like morning`으로 취향을 넣습니다. 가상 학생으로 보려면 `--example`을 붙입니다.

버튼은 `follow`로 써 봅니다. 활동을 고르고 `신청했어요`, `다녀왔어요`, `포인트 들어왔어요`를 번호로 누르면 엑셀을 다시 올리지 않아도 점수가 이어집니다. `2027-01-20`처럼 날짜를 적으면 그날로 옮겨 가 봅니다.

```powershell
.venv\Scripts\python -m agent follow --example
```

`start`를 했다면 `--example` 없이 내 정보로 봅니다. 누른 버튼은 `local/tasks.json`에 저장하며 `--reset`을 붙이면 지우고 처음부터 합니다.

## AI 모델

글자로 된 공지와 HWP·HWPX·DOCX·PDF 첨부는 모델 없이도 읽습니다. **포스터 이미지와 스캔한 PDF는 모델이 있어야 읽습니다.** `.env.example`을 `.env`로 복사하고 키를 하나 넣으세요. 키가 없으면 규칙으로만 읽으면서 읽지 못한 자료를 표시합니다.

| `.env`에 넣는 키 | 쓰는 모델 | 비용 |
| --- | --- | --- |
| `GEMINI_API_KEY` | Gemini(`gemini-3.5-flash-lite`) | 무료 등급 가능. 1분과 하루에 부르는 횟수가 정해져 있음 |
| `ANTHROPIC_API_KEY` | Claude(`claude-opus-5-6`) | 쓴 만큼 냄 |

키를 넣은 뒤에는 포스터 하나만 읽어 확인합니다. 모델을 한 번만 부릅니다.

```powershell
.venv\Scripts\python -m agent poster
```

- 둘 다 넣으면 Gemini를 씁니다. `BELTMATE_MODEL`에 모델 이름을 적으면 그 모델을 씁니다.
- `BELTMATE_AI=poster`로 두면 포스터를 읽을 때만 모델을 씁니다. 공지 하나에 여러 번 부르지 않아 무료 한도를 아낍니다.
- 읽은 결과는 `local/ai/`에 저장해 같은 포스터를 다시 읽지 않습니다. 다시 읽게 하려면 이 폴더를 지우세요. 위치는 `BELTMATE_SAVED`로 바꿉니다.
- 모델이 60초 안에 답하지 않거나 한도에 걸리면 예비 모델(`gemini-3.6-flash`)로 넘어갑니다. 예비 모델도 안 되면 규칙으로 이어갑니다.
- 2026년 12월 30일에 재 보니 `gemini-4-hydrogen`, `gemini-3.8-flash` 같은 최신 모델은 무료 등급에서 45초 안에 답하지 않았습니다. 위 두 모델은 포스터 네 장의 숫자를 모두 맞게 읽었습니다.
- AI로 읽지 못한 공지는 `run.problems`에 남으니, 나중에 `on_change`로 다시 부르세요.
- 다른 모델을 붙이려면 `agent/gemini.py`처럼 `chat`, `read_images`, `extract`를 가진 클래스를 만들고 `agent/llm.py`의 `model_from_env`에 더합니다.

모델이 읽은 날짜와 점수는 원문 근거에서 코드가 다시 계산합니다. 근거가 없거나 요일이 틀리면 확정하지 않고 `확인 필요`로 표시합니다. 모델에는 공지 내용만 보내고 학생 정보는 보내지 않습니다. Gemini 무료 등급에 보낸 내용은 Google이 제품 개선에 쓸 수 있으므로 이 원칙을 꼭 지킵니다.

## 공지 변경 추적

이미 읽은 교내공지의 마감·일정·서류가 바뀌었는지 학교 홈페이지에서 확인합니다. 원래 글이 고쳐진 것과, 같은 활동이 **새 글로 다시 올라온 것**을 모두 찾습니다. 학교 공지는 새 글로 올라오는 경우가 훨씬 많습니다. 공지 번호는 주소의 `/Board/` 뒤에 있는 숫자입니다.

```powershell
.venv\Scripts\python -m agent watch 221621
.venv\Scripts\python -m agent watch
.venv\Scripts\python -m agent watch --every 10
```

첫 줄은 공지를 추적 목록에 넣고, 둘째 줄은 넣어 둔 공지를 모두 다시 확인합니다. 셋째 줄은 끌 때까지 10분마다 때가 된 공지만 엽니다. 목록은 `local/notices.json`에 저장하고 `--drop 221621`로 뺍니다.

- 게시판에서는 제목이 비슷한 글만 열고, 같은 활동인지 새 차수인지는 내용을 읽어 정합니다. 새 글을 찾으면 옛 글은 더 열지 않습니다.
- 조회수처럼 본문 밖의 것이 바뀌면 지나갑니다. 글자가 바뀌었어도 신청 정보가 같으면 알리지 않습니다.
- 내용이 바뀐 공지에서만 AI를 쓰고, 전에 읽은 포스터와 첨부는 다시 읽지 않습니다.
- 새 파일을 읽지 못하면 세 번까지 다시 해 보고, 그래도 안 되면 전에 읽은 값을 그대로 둡니다.
- 공지가 열리지 않아도 취소로 보지 않습니다. 하루 넘게 열리지 않으면 고른 학생에게 확인을 부탁합니다.
- 로그인해야 보이는 취업진로처 글은 추적하지 않습니다.

## 에이전트가 하는 일

새 공지가 올라오면 AI 모델이 포스터를 읽을지, 첨부를 열지, 다른 게시판에서 같은 공지를 찾을지 결과를 보며 고릅니다. 키가 없거나 모델이 멈추면 정해진 규칙이 이어받습니다.

- 점수, 날짜, 자격, 추천 여부, 알림 내용은 코드가 정합니다. 모델에는 저장하거나 알림을 보내는 도구가 없습니다.
- 모델에는 학생별 정보 대신 `추천 2명`처럼 인원수만 알려줍니다.
- 도구는 공지 하나에 12번까지만 씁니다. 넘으면 읽은 데까지 정리하고 `확인 필요`로 끝냅니다.
- 무엇을 왜 했는지 `AgentRun`에 남습니다. `chosen_by`로 AI, 규칙, 코드 중 누가 정했는지 구분합니다.

## 담당 B가 쓰는 함수

형식은 `agent/contracts.py`에 있습니다. 시각은 모두 한국 시간입니다.

```python
from agent.fetch import load
from agent.jump_excel import build_snapshot
from agent.llm import model_from_env
from agent.pipeline import latest, overview, read_notices, select

snapshot = build_snapshot([엑셀1, 엑셀2], now, "BLUE")   # 업로드한 파일의 bytes. 순서와 종류는 상관없음
results = read_notices(notices, load=load, model=model_from_env())  # 새 공지마다 한 번
offerings = latest([o for r in results for o in r.offerings])
screen = overview(student, snapshot, offerings, store, now)  # 요건, 추천, 다음 행동
select(student, snapshot, offering, store, now)              # 학생이 활동을 고르면 할 일 생성
```

서비스를 처음 시작하는 화면의 질문은 `agent/profile.py`의 `QUESTIONS`에 있습니다. 질문마다 저장할 `Student` 항목, 보여줄 말, 묻는 까닭, 고를 값이 있으니 그대로 그리면 됩니다. `required`가 아닌 질문은 건너뛸 수 있고, `unanswered(student)`로 아직 답하지 않은 질문을 찾습니다. 답하지 않은 조건은 그 조건이 있는 공지에서만 확인을 청합니다.

비서의 말은 아래 함수로 만듭니다. AI 모델을 부르지 않으므로 화면을 열 때마다 불러도 됩니다.

```python
from agent.assistant import briefing, tell

messages = tell(student, snapshot, offerings, now, chosen=이미_고른_활동)   # 공지마다 하나, 중요한 순서
today = briefing(messages, checked=오늘_확인한_공지_수)                      # "새 공지 9개를 확인했어요. 필수 1개: …"
```

- `message.label`은 이름표(필수, 선택, 포인트 채우기, 이미 들음 …), `options`는 회차 카드, `pick`은 권하는 회차, `buttons`는 버튼입니다. 글로만 보낼 때는 `message.text`를 씁니다.
- `quiet`가 참이면 알리지 않아도 되는 공지입니다. 까닭은 `lines`에 있습니다.
- `options`의 `state`는 `good`(됨), `check`(확인 필요), `clash`(일정과 겹침), `closed`(마감), `no`(대상이 아니거나 필요 없음)입니다.
- 학생의 일정이 하나도 없으면 회차를 권하지 않고 시간표를 물어봅니다.
- `Student.preference`는 권하는 순서만 바꿉니다. 취향 때문에 활동을 빼지 않습니다.
- `MatchResult.role`과 `taken`에도 같은 구분과 전에 들은 기록이 있습니다. 승인내역 엑셀을 올려야 `이미 들음`을 알 수 있습니다.
- 꼭 필요한 활동은 확인할 것이 남았거나 모든 회차가 일정과 겹쳐도 `확인이 필요한 필수 활동`으로 알립니다.

공지 본문 HTML은 `agent/html_text.py`로 바꿔 `Notice.body_text`에 넣습니다. 직접 태그를 지우면 표의 칸이 흩어져 차수별 신청기간을 읽지 못합니다.

```python
from agent.html_text import to_text

notice = Notice(..., body_text=to_text(본문_html))
```

- 문단과 `<br>`은 줄바꿈이 되고, 표는 한 행이 `1차 | 5. 6.(수) ~ 5. 13.(수) | 5. 21.(목) 14:00` 같은 한 줄이 됩니다. 합친 칸은 해당하는 행마다 되풀이합니다.
- 취소선이 그어진 글은 버립니다. 이미 끝났거나 바뀐 내용이기 때문입니다.
- 표에 신청기간 칸이 있으면 활동(`Offering`)을 차수마다 하나씩 만듭니다. 기간이 모두 같아도 나눕니다. 신청기간이 표 밖에 한 번만 적혀 있으면 활동 하나에 일정 여러 개를 넣습니다.

새 공지와 활동 선택은 에이전트로 처리합니다.

```python
from agent.runner import on_notice, on_select

run = on_notice(notice, [(student, snapshot), ...], services, now, load=load, model=model_from_env(), known=offerings)
run.offerings   # 저장할 활동
run.steps       # 화면에 보여줄 활동 기록
on_select(student, snapshot, offering, services, now, known=offerings, start=고른_날)   # select 대신 쓰면 캘린더 일정까지 저장하고, 고른 활동끼리 겹치는지 알려줌
```

공지가 바뀌거나 시간이 지났을 때는 아래 함수를 부릅니다. 바뀐 활동의 할 일과 일정을 고치고, 관련 있는 학생에게만 알립니다.

| 언제 | 함수 |
| --- | --- |
| 10분마다: 이미 읽은 공지가 고쳐지거나 새 글로 다시 올라왔는지 확인 | `check_notices(추적 목록, people, services, now, model=..., known=저장된 활동 전체)` |
| 바뀐 공지를 직접 찾았을 때 | `on_change(notice, 그 공지의 저장된 활동, people, services, now, load=load, model=..., known=저장된 활동 전체)` |
| 같은 활동이 새 글로 다시 올라옴 | `on_notice(..., known=저장된 활동)` |
| 정해진 시간마다(예: 1시간) | `check_deadlines(people, 저장된 활동, services, now, lead=학생이 정한 시간, point_deadline=학기 포인트 신청 마감)` |
| JUMP 엑셀을 새로 올림 | `on_sync(student, 새 자료, 이전 자료, 저장된 활동, services, now)` → `(overview 결과, 기록)` |

- `run.changes`에 이전 값과 바뀐 값이 있습니다. 화면에 그대로 보여주면 됩니다.
- 공지 변경 추적은 `agent/watch.py`가 맡습니다. 담당 B는 추적 목록(`Watched`)을 저장하고 `check_notices`를 정해진 시간마다 부르면 됩니다.
  - 새 공지는 `open_notice(notice_url(번호), now)`로 열면 본문, 포스터, 첨부가 `Notice`로 나옵니다. `on_notice`로 읽은 뒤 `track(notice, run.offerings, now, run.problems)`를 추적 목록에 넣으세요. `None`이면 다시 열 수 없는 공지입니다.
  - 돌려받은 `items`로 추적 목록을 바꿔 저장하고(새 글은 뒤에 붙습니다), `runs`마다 `run.offerings`를 저장된 활동에 반영하세요.
  - 고른 활동이나 마감이 이틀 안인 활동은 1시간, 나머지는 6시간에 한 번만 엽니다. 활동이 끝나면 더 열지 않습니다.
- 저장된 활동은 `run.offerings`로 바꿔 저장합니다. 다음 변경을 찾는 기준이 됩니다.
- 캘린더 일정을 `student.events`로 다시 넣지 마세요. 자기 일정과 겹친다고 나옵니다.
- `services`에는 `store`의 함수에 더해 `search_notices`, `upsert_calendar_event`, `delete_calendar_event`, `send_notification`이 있어야 합니다. 형식은 `agent/tools.py`의 `Services`, 예시는 `MemoryServices`입니다.
- `known`에는 이미 저장한 활동을 넣습니다. 제목을 바꿔 다시 올린 공지를 알아보는 데 씁니다.
- `known`과 `latest`에는 끝난 활동도 빼지 않고 넣습니다. 지난 회차가 끝났거나, 신청이 마감된 뒤 다른 날짜로 다시 모집하는 공지는 새 회차로 보고 다른 `program_key`를 줍니다. 제목에 연장, 변경, 추가 모집, 재안내가 있으면 같은 회차입니다. `program_key`의 길이는 정해져 있지 않으니 저장할 때 자르지 마세요.
- `Offering`의 `repost`, `old_names`, `old_notices`는 공지끼리 이을 때 씁니다. 받은 그대로 저장하세요. JUMP에 처음 이름으로 올라온 기록도 `old_names`로 찾습니다.
- 바뀐 공지에서 사라진 활동도 `run.offerings`에 그대로 들어 있습니다. 고른 학생에게는 한 번 알리고 할 일은 지우지 않습니다. `offering_id`는 공지에 줄이 늘거나 줄어도 바뀌지 않습니다.
- 취소나 조기 마감 공지가 어느 차수를 말하는지 모르면 `outcome`이 `check_needed`이고 `run.offerings`는 비어 있을 수 있습니다. 고른 학생에게 확인을 부탁하며, 활동을 취소로 바꾸지 않습니다.
- 한 차수를 고르면 같은 교육의 다른 차수는 알리지 않습니다. 화면에는 남고 `to_confirm`에 이미 고른 차수를 적습니다.
- `claimed_points.value`가 비어 있고 `state`가 `check`이면 포인트를 주지만 점수가 적혀 있지 않은 공지입니다. 화면에는 `note`를 보여줍니다.
- 같은 공지로 다시 불러도 알림과 할 일은 늘지 않지만 모델 비용은 다시 듭니다. 새 공지에만 부르세요.
- `store`에는 `list_tasks(student_id, offering_id=None)`와 `upsert_task(task)`가 있어야 합니다. `agent/tasks.py`의 `MemoryStore`가 예시입니다.
- 할 일은 `task_key`로 구분합니다. 같은 값이면 새로 만들지 않고 갱신하며, 학생이 완료하거나 취소한 할 일은 바꾸지 않습니다.
- `JumpExcelError`의 메시지는 학생에게 그대로 보여줘도 됩니다.
- 화면에서 점수를 다시 계산하지 않습니다.
- 여러 날 중 하루만 가는 활동(`attendance_rule`이 `choose_one`)은 날짜 카드마다 `offering_id`가 같습니다. 고른 카드의 `Option.start`(버튼은 `Button.start`)를 `on_select`나 `select`의 `start`에 넣으세요. 고른 날은 참여 할 일의 `Task.picked_at`에 저장하고, 일정과 캘린더, 겹침 확인, "다녀오셨나요?"가 모두 그날을 따릅니다. 넣지 않으면 어느 날인지 모르는 것으로 보고 활동 날짜를 일정에 넣지 않습니다.
- 권하는 날은 `Message.pick`과 `Message.pick_start`를 함께 견주어 찾습니다.

학생이 고른 활동의 버튼은 `screen.check_ins`에 있습니다. 답이 필요한 것(`ask`가 참)부터 들어 있으니 `text`와 `buttons`를 그대로 그리고, 누르면 `on_mark`를 부릅니다.

```python
from agent.runner import on_mark

said, run = on_mark(student, snapshot, offering, button.action, services, now, known=저장된_활동)
said.lines      # 비서의 말. "수고하셨어요. 30점을 승인 대기에 넣었어요."
said.status     # 다시 계산한 요건
said.check_in   # 이어서 보여줄 버튼
```

| 버튼 | `action` | 점수 |
| --- | --- | --- |
| 신청했어요 (설문은 참여했어요, 공모전은 제출했어요) | `applied` | 아직 세지 않음. 설문과 공모전은 승인 대기 |
| 다녀왔어요 | `attended` | 승인 대기. 학생이 직접 포인트를 신청하는 활동은 아직 세지 않음 |
| 포인트 신청했어요, 다시 신청했어요 | `claimed` | 승인 대기 |
| 포인트 들어왔어요 | `approved` | 학생이 표시한 승인 |
| 안 했어요, 못 갔어요, 빼기 | `missed` | 할 일과 일정에서 뺌 |
| 되돌리기 | `undo` | 한 단계 되돌림 |

- 버튼으로 표시한 점수는 `status.pending`에 따로 있습니다. `status.elective`, `status.total`, `complete`는 엑셀로 확인된 값이니 **두 가지를 더해서 보여주지 마세요.** 막대의 연한 색은 `pending`으로, "모두 승인되면"은 `elective_left`와 `total_left`로 그립니다.
- `pending.ready`가 참이면 표시한 대로는 벨트를 다 채운 것입니다. 벨트를 신청해도 된다는 말은 `complete`가 참일 때만 합니다.
- 새 엑셀에 같은 활동이 있으면 엑셀을 따르고 버튼은 세지 않습니다. 이름이 달라도 종류, 점수, 때가 같으면 더하지 않고 `status.to_confirm`에 적습니다.
- 버튼은 할 일(`Task`)의 `status`와 `done_at`으로 저장합니다. 따로 저장할 것은 없습니다.
- 누를 수 없는 때면 `ValueError`가 나고, 그 말을 학생에게 그대로 보여주면 됩니다.
- 비서의 말(`tell`)에도 표시한 점수를 넣으려면 `agent.marks.carry(snapshot, offerings, tasks)`를 거친 자료를 넣습니다. `overview`와 `runner.py`의 함수는 스스로 합니다.
- 엑셀은 처음 한 번, 학기 포인트 신청 마감 2주 전, 표시한 대로 벨트를 다 채웠을 때만 청합니다. `point_deadline`을 넣지 않으면 활동이 끝나고 두 달 뒤에 청합니다.

화면 하나에 필요한 자료는 `agent/screen.py`의 `build`가 한 번에 만듭니다. 문구, 날짜, 막대 위치까지 들어 있어 화면은 그리기만 합니다.

```python
from agent.session import Session

s = Session(이름, student, snapshot, offerings, services, now, checked=확인한_공지_수, keep=저장할_함수, files=저장해_둔_엑셀)
s.screen()                          # 화면 자료(Screen)
s.act("select", offering_id, start) # 버튼. select, dismiss, restore와 위 표의 action
s.ask("뭐가 남았어?")                  # 질문에 답하거나, 말한 일정과 취향을 기억
s.edit({"grade": 4})                # 내 정보
s.add_event({"start": "2027-01-08T09:00", "end": "2027-01-08T12:00", "label": "치과"})
s.load_excel([엑셀1, 엑셀2])          # JUMP 엑셀
```

- 모두 `Reply`를 돌려줍니다. `lines`는 비서의 말, `answer`는 질문의 답, `undo`는 되돌리기, `screen`은 바뀐 화면입니다. 할 수 없는 일이면 `ValueError`가 나고 그 말을 그대로 보여주면 됩니다.
- `agent/web.py`는 한 사람이 자기 컴퓨터에서 쓰는 서버입니다. 로그인이 없으니 **그대로 인터넷에 올리지 마세요.** 배포할 때는 담당 B의 서버가 로그인한 사용자의 자료로 `Session`을 만들고 같은 주소(`/api/state`, `/api/act` …)로 답하면 `frontend/`를 그대로 쓸 수 있습니다.
- `keep(student, files)`은 내 정보나 엑셀이 바뀔 때 불립니다. `files`가 `None`이면 엑셀은 그대로입니다. 아니면 지금 쓰는 엑셀 전부이고, 하나하나가 `Excel(data, at)`(파일 내용, 올린 때)입니다. 둘 다 저장했다가 다음에 `Session(files=...)`로 넣어 주세요. 넣지 않으면 한 종류만 올렸을 때 다른 종류가 사라집니다. 저장한 엑셀로 `snapshot`을 만들 때는 `agent.jump_excel.snapshot_of(files, 지금_벨트)`를 씁니다. `student`에는 일정, 취향, 관심 없는 활동(`dismissed`)도 들어 있습니다.
- `Screen.plan`은 남은 항목을 채우는 순서입니다(`agent/plan.py`). `steps`의 `when`은 `doing`(하는 중), `now`(지금 신청), `anytime`(공지 없이 가능), `wait`(공지 기다리기)입니다. 화면 없이 계획만 쓰려면 `make_plan`을 부릅니다.
- `agent/data/seasons.json`은 활동마다 2026년에 모집한 달입니다. 예상일 뿐이라 "2026년에는 5월에 모집했어요"라고만 말합니다.
- 고른 활동이 내 일정과 겹치면 `Screen.going`의 `note`에 그 말이 들어 있습니다. 고른 뒤에 넣은 일정도 봅니다.
- 답의 버튼(`Go`)에서 `kind`가 `act`이면 `value`는 `applied:활동번호`입니다. 누르면 `/api/act`로 보냅니다.
- 질문 답하기와 기억은 AI 모델을 부르지 않습니다. 질문에 이름이나 학번이 들어 있을 수 있기 때문입니다. 모르는 질문에는 모른다고 답합니다.

학생이 활동을 고른 뒤의 흐름에서 지킬 것입니다.

- 신청, 참여, 취소는 할 일을 직접 바꾸지 말고 `on_mark`로 저장하세요. 신청한 활동만 포인트까지 따라갑니다.
- `actions.to_confirm`은 신청 마감이 지났는데 신청했는지 모르는 활동입니다. `check_ins`에 같은 질문이 버튼과 함께 있습니다.
- `Overview.warnings`는 이전보다 오래된 엑셀로 보일 때의 주의입니다. 이때는 새 할 일을 만들지 않습니다. 화면을 다시 그릴 때도 `overview(..., previous=바로 전에 올린 자료)`를 넣어야 같은 결과가 나옵니다.
- `overview`와 `on_sync`는 해결된 할 일을 `done`으로 저장합니다. `actions.tasks`에는 아직 남은 할 일만 있습니다.
- `snapshot`은 받은 그대로 저장하세요. `points_loaded`는 승인내역 엑셀을 올렸는지, `synced_at`은 언제 받은 자료인지 판단하는 데 씁니다. 학생이 입력한 `reject_reason`은 다음 자료에도 옮겨 적어 주세요.
- `check_deadlines`에는 끝난 활동도 포함해 저장된 활동을 모두 넣으세요. 활동 뒤 할 일과 엑셀 요청도 여기서 알립니다. 밤 시간에 보낼지는 서버가 정합니다.
- `send_notification`은 보낸 알림의 `notify_key`와 함께 `covers`의 키도 보낸 것으로 저장해 주세요. 나중에 그 키로 부르면 보내지 않고 `False`를 돌려줍니다.

## 개인정보

이 저장소는 공개입니다. 실제 학생 엑셀, 성적, 학번, 이름, API 키는 올리지 않습니다. 테스트와 예시는 가상 학생만 씁니다.
