# Codex 작업 지침 — Real2Sim Learning Studio

이 문서는 저장소에서 직접 작업하는 개발용 Codex에 적용한다. 사용자의 현재 요청과 실제 코드·Schema를 기준으로 작업한다. 구현 이력과 진단은 해당 실행의 근거로 사용한다.

## 개발 작업과 데이터 보호

- 시작할 때 `pwd`, `git status --short --branch`, 현재 HEAD와 관련 구현을 확인한다. 기존 미커밋 작업과 사용자 원본을 보존한다.
- Scene·Capture·사진·Memo·실측·측정 q·URDF/FK·Calibration·Asset Version·발행 Export를 개발 검증으로 변경하지 않는다. 필요한 실험은 독립 Fixture나 격리된 Candidate에서 한다. 요청 없이 실물 로봇을 구동하거나 Git Reset/Clean, Commit/Push/Merge를 하지 않는다.
- 기존 Studio UI, Project/Candidate, 공용 Object Library, Native 실행·Export, Teleoperation과 학습 경로를 재사용한다. 구형 SimFoundry 실행기와 DA3/SAM/CPD를 복원하거나 별도 제작 프레임워크를 추가하지 않는다.
- Scene 제작과 보정에서 센서·뷰·특징점·마스크·Memo는 가용한 참고자료로 쓴다. 누락된 신호와 품질이 낮은 프레임만 제외하고, 남은 근거로 초안과 진단을 끝까지 저장한다. 관측 불가·검증 미달은 보고서에 표시하고, 기존 원본 무결성과 실행 승인 기준은 지킨다.
- 조회와 목록은 Fail-soft로 동작한다. 탐색기에서 삭제한 항목은 조용히 제외하고, 손상된 항목은 개별 격리해 정상 항목을 계속 표시한다. 조회 중에는 인덱스를 수정하지 않는다. 새 Capture 저장, 입력 변경, 새 Candidate 생성 등 쓰기 시점에 확인된 누락 참조를 Project 인덱스에서 원자적으로 정리한다.
- Prepare와 실행은 Fail-hard로 동작한다. 선택된 입력의 Manifest, SHA, 의존 파일을 엄격히 검증하고 문제를 설명하며 차단한다. 참조 보호는 디스크에 남아 있는 활성 산출물에 적용하고, 삭제된 폴더의 인덱스 잔여물은 활성 참조로 계산하지 않는다.

## 실제 제품 경로

- Scene Prepare의 Builder CLI `reconstruct`와 Real/Sim의 `refit-pairs`는 `automation.run_scene_agent()`로 이어진다. `agent_workspace.py`와 `codex_cli.py`가 입력 동결과 격리 실행을 담당한다. Agent가 Python·Blender 실험과 반복 렌더를 직접 수행한다. Builder가 제출된 자산·Scene·관측을 확인하고 저장·Native Export를 담당한다.
- Scene Prepare는 읽을 수 있는 Scene 이미지 한 장으로 시작한다. 첫 구조적 초안을 관측 결합과 Native 렌더 전에 Candidate에 저장한다. 정합 점수, 승인, Pose/Physics 준비 상태는 각각 해당 검사의 결과를 쓴다. 배치 또는 q가 불확실한 Capture는 외형 참고로만 쓴다.
- 초기 제작에서는 Agent가 자산 제작 묶음을 선택하고 준비된 형상으로 부분 Scene을 비교·수정할 수 있다. 부분 렌더, 유효한 전체 Scene의 선택 체크포인트, 승인된 실행 Revision을 각각 해당 데이터로 판정한다. [실행 흐름](real2sim_builder/AUTO_SCENE_FITTING.md#제작과-정합)
- 자산의 등록·버전 검증은 Builder의 `object_assets.py`, Candidate 변경은 `candidate.py`, 관측과 q/FK 연결은 `capture.py`와 `observations.py`가 소유한다. Native 결과를 확인할 때는 `rendering.py`, `isaac_render.py`, `export.py`, `registration.py`와 Workbench의 호출 경로를 대조한다.
- Object Instance는 Scene의 배치 단위이며 Library Asset Version은 여러 Scene에서 참조할 수 있다. Studio의 재사용 정책, 명시 선택 전달 범위와 등록·게시 계약은 상세 제작 가이드에 있다.

## 지침과 검증

- 기본 검증은 변경 모듈과 직접 관련된 pytest 파일·개별 테스트만 선택한다. 자동 검증은 `.agents/skills/verify-real2sim/scripts/check.py`의 기능 키 또는 `--test 파일[::테스트]`로 실행한다. 범위 없는 `pytest`와 전체 패키지 테스트 수집은 일반 완료 절차에서 실행하지 않는다.
- 전체 회귀는 사용자가 이번 작업에서 명시적으로 요청했을 때만 `check.py --full`로 실행한다. 전체 회귀를 포함한 모든 자동 테스트에서 실제 Codex CLI·외부 API 호출은 금지한다. 오프라인 대역을 사용하거나 라이브 전용 검사를 제외하고, 격리가 불가능하면 해당 검사를 미실행으로 보고한다.

| 문서 | 역할 |
|---|---|
| [Studio Agent 지침](real2sim_builder/agent/WORKSPACE.md) | 새 작업의 입력, 격리 실험, Scene 제출 및 검증 계약 |
| [Scene 제작 기술 가이드](real2sim_builder/CODEX_SCENE_GUIDE.md) | Scene 제작·자동화 작업 전 읽는다. 현재 Schema, Library, 정합·Export 계약 및 프롬프트 전달 범위를 확인한다. |
| [제작 규칙](real2sim_builder/SCENE_RULES.md) · [통합 안내](real2sim_builder/AUTO_SCENE_FITTING.md) | 개발 시 수치·좌표·원본 보호 기준과 UI 사용법·실행 증거를 확인한다. |
| [verify-real2sim](.agents/skills/verify-real2sim/SKILL.md) | 변경한 기능의 QUICK을 기본으로 사용한다. 실제 동작 검증이 필요할 때 해당 RUNTIME만 실행한다. |

- Builder는 새 Candidate의 `workspace/work`에 내부 Codex를 격리한다. `inputs/`는 읽기 전용이고 제출과 실험 파일은 재개할 때 남는다. Agent의 대화는 공식 Codex Home에 저장하고 Candidate는 로컬 세션 ID와 입력 바인딩을 보관한다. 저장 대화 재개가 불가능한 경우 동일 Candidate의 파일을 이용해 진행할 수 있다. 루트 지침은 개발 세션에 적용한다. 동일 배치의 적격 Capture 전체를 입력으로 동결하며 독립 평가 Capture는 정합과 후보 선택에서 제외한다. 새 Agent 작업은 고정 시간·횟수 상한 없이 실험하며 실패한 제출의 근거를 저장한다. 제작과 정합은 `codex-workspace/1`을 사용한다. 이전 엔진의 Candidate는 제작 기록을 열어 볼 수 있으며, 작업을 시작하려면 새 Candidate를 사용한다.
- 결과는 집중 테스트, 합성·저장 응답, 온라인 Agent, 실제 Native 렌더·물리, 실제 Capture·Task의 증거를 구분해 보고한다. 근거가 부족하면 해당 상태를 남긴다. 한 시점에 맞추기 위해 다른 시점·실측·q/FK의 기준을 완화하지 않는다.

## Directory & File Hygiene Rules (Mandatory)

### 1. Source Code Layout

- **No unnecessary file proliferation:** Do NOT create new `.py` files for small helpers or wrappers. Keep code cohesive in existing domain modules unless a strict dependency boundary (Qt, MuJoCo, Isaac, Hardware I/O) or independent lifecycle requires separation.
- **No per-bug test file proliferation:** Add new tests to the existing test module for that domain and runtime boundary; create a new test file only when an independent execution boundary is required.
- **Max package depth:** Stay within `src/<package>/<domain>/<module>.py` (max 2 levels below package root).
- **Single Source of Truth:** When adding or modifying a stage, schema, or contract, extend the existing registry/spec instead of duplicating branching logic across files.
- **Pre-edit declaration:** Before coding, list every file to be created or modified and justify any newly created file in 1 line.

### 2. Runtime Data Layout (`workbench_runs/` & generated outputs)

- **Temporary diagnostic runs:** Use an isolated temporary directory for tests and profiling. Publish only explicitly requested evidence to a durable location. Keep the Studio workspace for operator-selected artifacts.
- **No Matryoshka nesting:** Never nest the same domain directory inside itself (e.g., no `scenes/.../scenes/...`, no `fitting/.../fitting/...`). Keep generated paths within 4 directory levels from the run/project root whenever possible.
- **Reference over copy:** Never duplicate immutable artifacts, captures, or identical preview PNGs across checkpoints/reviews. Use manifest references (path + SHA-256) or hardlinks to a single owner path. Never emit byte-identical alias files (e.g., `diff.png` + `difference.png`).
- **One metadata file per entity:** Consolidate status, config, memo, and metrics into a single structured file (or SQLite store) for new features. Do not write empty placeholder files (e.g., empty memo JSON).
- **Distinct names & clean IDs:** Do not reuse ambiguous filenames like `run.json` for different roles in new features, and deduplicate identical prefixes when composing IDs (`a == b` → `a`, never `a_a`).
