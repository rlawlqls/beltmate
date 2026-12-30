# BELT Mate

전북대학교 큰사람벨트에서 **무엇이 남았고 지금 무엇을 해야 하는지** 알려주는 AI Agent입니다.

JUMP에서 받은 엑셀로 남은 요건을 계산하고, 교내공지의 본문·포스터·첨부파일을 읽어 나에게 맞는 활동과 할 일을 정리합니다. 신청과 제출은 학생이 직접 합니다.

## 폴더

| 폴더 | 내용 | 담당 |
| --- | --- | --- |
| `agent/` | 요건 계산, 공지 읽기, 적합성 판단, 할 일 생성, 다음 행동 결정 | A |
| `backend/` | 공지 수집, 저장, 할 일·일정·알림 관리 | B |
| `frontend/` | 화면 | B |
| `examples/` | 공지 예시와 가상 학생 | 함께 |
| `tests/` | 자동 테스트 | A |

## 실행

Python 3.12가 필요합니다. Windows PowerShell 기준입니다.

```powershell
python -m venv .venv
.venv\Scripts\pip install -e ".[dev,llm]"
.venv\Scripts\python -m agent demo
.venv\Scripts\python -m agent run
.venv\Scripts\python -m pytest
```

`demo`는 가상 학생의 남은 요건과 추천을, `run`은 에이전트가 공지를 조사하고 바뀐 공지에 대응하는 과정을 보여줍니다. `run --live`는 예시 공지의 포스터와 첨부를 학교 서버에서 받아 직접 읽습니다.

내 JUMP 엑셀로 남은 요건을 보려면 파일을 `local/`에 두고 실행합니다. 이 폴더는 깃에 올라가지 않습니다.

```powershell
.venv\Scripts\python -m agent status local\벨트이수현황.xlsx local\포인트승인내역.xlsx --current BLUE --target RED
```

## AI 모델

글자로 된 공지와 HWP·HWPX·DOCX·PDF 첨부는 모델 없이도 읽습니다. **포스터 이미지와 스캔한 PDF는 모델이 있어야 읽습니다.** `.env.example`을 `.env`로 복사하고 `ANTHROPIC_API_KEY`를 넣으면 Claude를 쓰고, 없으면 규칙으로만 읽으면서 읽지 못한 자료를 표시합니다. 다른 모델을 쓰려면 `agent/llm.py`만 바꾸면 됩니다.

모델이 읽은 날짜와 점수는 원문 근거에서 코드가 다시 계산합니다. 근거가 없거나 요일이 틀리면 확정하지 않고 `확인 필요`로 표시합니다. 모델에는 공지 내용만 보내고 학생 정보는 보내지 않습니다.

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

새 공지와 활동 선택은 에이전트로 처리합니다.

```python
from agent.runner import on_notice, on_select

run = on_notice(notice, [(student, snapshot), ...], services, now, load=load, model=model_from_env(), known=offerings)
run.offerings   # 저장할 활동
run.steps       # 화면에 보여줄 활동 기록
on_select(student, snapshot, offering, services, now)   # select 대신 쓰면 캘린더 일정까지 저장
```

공지가 바뀌거나 시간이 지났을 때는 아래 함수를 부릅니다. 바뀐 활동의 할 일과 일정을 고치고, 관련 있는 학생에게만 알립니다.

| 언제 | 함수 |
| --- | --- |
| 이미 읽은 공지의 내용이 바뀜(`content_hash`가 다름) | `on_change(notice, 그 공지의 저장된 활동, people, services, now, load=load, model=...)` |
| 같은 활동이 새 글로 다시 올라옴 | `on_notice(..., known=저장된 활동)` |
| 정해진 시간마다(예: 1시간) | `check_deadlines(people, 저장된 활동, services, now, lead=학생이 정한 시간)` |
| JUMP 엑셀을 새로 올림 | `on_sync(student, 새 자료, 이전 자료, 저장된 활동, services, now)` → `(overview 결과, 기록)` |

- `run.changes`에 이전 값과 바뀐 값이 있습니다. 화면에 그대로 보여주면 됩니다.
- 저장된 활동은 `run.offerings`로 바꿔 저장합니다. 다음 변경을 찾는 기준이 됩니다.
- 캘린더 일정을 `student.events`로 다시 넣지 마세요. 자기 일정과 겹친다고 나옵니다.
- `services`에는 `store`의 함수에 더해 `search_notices`, `upsert_calendar_event`, `delete_calendar_event`, `send_notification`이 있어야 합니다. 형식은 `agent/tools.py`의 `Services`, 예시는 `MemoryServices`입니다.
- `known`에는 이미 저장한 활동을 넣습니다. 제목을 바꿔 다시 올린 공지를 알아보는 데 씁니다.
- 같은 공지로 다시 불러도 알림과 할 일은 늘지 않지만 모델 비용은 다시 듭니다. 새 공지에만 부르세요.
- `store`에는 `list_tasks(student_id, offering_id=None)`와 `upsert_task(task)`가 있어야 합니다. `agent/tasks.py`의 `MemoryStore`가 예시입니다.
- 할 일은 `task_key`로 구분합니다. 같은 값이면 새로 만들지 않고 갱신하며, 학생이 완료하거나 취소한 할 일은 바꾸지 않습니다.
- `JumpExcelError`의 메시지는 학생에게 그대로 보여줘도 됩니다.
- 화면에서 점수를 다시 계산하지 않습니다.

## 개인정보

이 저장소는 공개입니다. 실제 학생 엑셀, 성적, 학번, 이름, API 키는 올리지 않습니다. 테스트와 예시는 가상 학생만 씁니다.
