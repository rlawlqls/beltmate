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
.venv\Scripts\python -m pytest
```

내 JUMP 엑셀로 남은 요건을 보려면 파일을 `local/`에 두고 실행합니다. 이 폴더는 깃에 올라가지 않습니다.

```powershell
.venv\Scripts\python -m agent status local\벨트이수현황.xlsx local\포인트승인내역.xlsx --current BLUE --target RED
```

## AI 모델

글자로 된 공지와 HWP·HWPX·DOCX·PDF 첨부는 모델 없이도 읽습니다. **포스터 이미지와 스캔한 PDF는 모델이 있어야 읽습니다.** 환경 변수 `ANTHROPIC_API_KEY`가 있으면 Claude를 쓰고, 없으면 규칙으로만 읽으면서 읽지 못한 자료를 표시합니다. 다른 모델을 쓰려면 `agent/llm.py`만 바꾸면 됩니다.

모델이 읽은 날짜와 점수는 원문 근거에서 코드가 다시 계산합니다. 근거가 없거나 요일이 틀리면 확정하지 않고 `확인 필요`로 표시합니다. 모델에는 공지 내용만 보내고 학생 정보는 보내지 않습니다.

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

- `store`에는 `list_tasks(student_id, offering_id=None)`와 `upsert_task(task)`가 있어야 합니다. `agent/tasks.py`의 `MemoryStore`가 예시입니다.
- 할 일은 `task_key`로 구분합니다. 같은 값이면 새로 만들지 않고 갱신하며, 학생이 완료하거나 취소한 할 일은 바꾸지 않습니다.
- `JumpExcelError`의 메시지는 학생에게 그대로 보여줘도 됩니다.
- 화면에서 점수를 다시 계산하지 않습니다.

## 개인정보

이 저장소는 공개입니다. 실제 학생 엑셀, 성적, 학번, 이름, API 키는 올리지 않습니다. 테스트와 예시는 가상 학생만 씁니다.
