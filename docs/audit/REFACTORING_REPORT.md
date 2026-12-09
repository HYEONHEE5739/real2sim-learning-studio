# Track 1·2 리팩토링 보고서

## 1. 변경 요약과 저장 지표

Track 1은 Recipe의 단계별 실행 계약을 한곳에 모았다. Track 2는 Builder의 검토 판정과 증거 게시를 분리하고, 신규 Candidate에서 같은 PNG를 검토·최종 결과·체크포인트에 반복 저장하는 경로를 없앴다. 루트 규칙은 소스 파일 증가를 제한하고, 새 단계는 기존 레지스트리를 확장하며, 생성물의 반복 중첩과 불변 파일 복제를 피하도록 명시한다. [루트 위생 규칙](../../AGENTS.md#directory--file-hygiene-rules-mandatory)

| 지표 | 변경 전 | 변경 후 |
|---|---:|---:|
| 저장소의 Git 추적 Python 파일 수 | 486 | 486 |
| 신규 Candidate 전체 물리 파일 수 | 154 | 95 |
| 신규 Candidate 전체 PNG 물리 파일 수 | 101 | 41 |
| 신규 Candidate 전체 중복 바이트 | 188,071 B | 60,402 B |
| 신규 Candidate 전체 폴더 수 / 최대 깊이 | 53 / 8 | 34 / 7 |
| 비교·최종·체크포인트 범위의 PNG 물리 파일 수 | 76 | 39 |
| 같은 범위의 중복 PNG 바이트 | 103,038 B | 0 B |
| 같은 범위에서 PNG를 담는 디렉터리의 최대 깊이 | 8 | 2 |
| `difference.png` / `silhouette_overlay.png` 개수 | 10 / 10 | 0 / 0 |

계측 대상은 [실제 MuJoCo를 사용하는 Refit 회귀 테스트](../../real2sim_builder/tests/test_codex_scene_plan.py#L96)의 `guard_previous_view=True` 케이스다. Track 2 직전 `5c754c8`의 임시 체크아웃과 현재 코드에서 같은 합성 Scene과 같은 두 Agent 제출로 한 번 거부 후 한 번 채택되는 Candidate를 각각 생성했다. Candidate 기준 깊이를 0으로 두고, 일반 파일을 장치·inode로 셌다. 중복 바이트는 SHA-256이 같은 파일의 첫 물리 파일을 제외한 실제 바이트 합계다. 비교 범위는 `workspace/validations/review_*/comparison/`, `fitting/final/`, 체크포인트와 비교 PNG의 새 저장소 `evidence/assets/`를 포함한다. 전체 수치에는 격리 입력, Agent 피드백 복사본, 네이티브 모델 부산물, JSON이 포함된다. 7단계 경로가 남는 예는 `workspace/work/inputs/project/root/input/…` 아래의 원본 의존 파일이다. 이 수치는 해당 픽스처의 실측값이다.

## 2. Track 1 — Recipe · Stage · Runner

Track 1은 `b961866`의 디렉터리 규칙 위에 `94d844d`로 구현했다. 변경 전 `f8b0c49`의 `recipe.py:87–116`에서는 `_SIM`, `_INPUTS`, `_EXEC`, `_ROLES`를 각각 조회했다. `recipe_inputs.py:64`의 입력 해석기는 단계명을 다시 비교하면서 Project 바인딩, 데이터셋 허용 형식, Calibration 및 엔진 준비를 결정했다. `run.py:220`과 `run.py:345`는 각 단계의 실행기와 병렬 실행 가능 여부를 따로 분기했다. UI는 `ui/paths.py:8`에서 기본 출력 폴더를 별도로 관리했다.

| 책임 | 현재 구현 |
|---|---|
| Recipe 허용·필수 키, 실행 모드, 함수와 승인 역할 | 20개 단계를 `STAGE_SPECS`에 선언한다. 파서와 `prepare_recipe()`가 같은 스펙을 조회한다. [레지스트리](../../robot_learning_workbench/src/robot_learning_workbench/recipe.py#L133) · [Prepare](../../robot_learning_workbench/src/robot_learning_workbench/recipe.py#L568) |
| 입력·저장 | `resolve_recipe_inputs()`가 Scene 바인딩, Native 모드, 데이터셋 형식 등의 계약을 읽는다. Runner는 스펙의 append 카운터로 예약 및 재개 조건을 정한다. [입력 해석](../../robot_learning_workbench/src/robot_learning_workbench/recipe_inputs.py#L60) · [출력 예약](../../robot_learning_workbench/src/robot_learning_workbench/run.py#L172) |
| 실행기 선택 | `_run_stage()`가 엔진·모드를 적용해 선택한 `module:func`만 지연 import한다. `_parallel_mujoco()`도 스펙의 모드·실행 계약을 조회한다. [디스패치](../../robot_learning_workbench/src/robot_learning_workbench/run.py#L217) · [병렬 실행](../../robot_learning_workbench/src/robot_learning_workbench/run.py#L336) |
| 화면 표현 | UI가 초안 템플릿, 선택기 순서, 기본 저장 경로, 전용 페이지 및 카메라 표시를 소유한다. `recipe.py`에는 Qt나 UI 구현에 대한 import가 없다. [초안](../../robot_learning_workbench/src/robot_learning_workbench/ui/pipeline_scripts.py#L191) · [설정 패널](../../robot_learning_workbench/src/robot_learning_workbench/ui/pipeline_settings.py#L30) · [기본 경로](../../robot_learning_workbench/src/robot_learning_workbench/ui/paths.py#L21) · [페이지 선택](../../robot_learning_workbench/src/robot_learning_workbench/ui/workflow.py#L17) |

`StageSpec`에는 실행기와 모드별 실행기, 필수·선택 입력과 실행 키, 함수·승인 역할, 오브젝트·출력 저장소 허용 여부, Scene·Native·레거시 엔진 연결, 벡터 일시정지, 데이터셋 형식, append 카운터, SDK Calibration 계약이 들어 있다. AST 회귀 테스트는 20개 단계에서 엔진 또는 모드에 따른 32개 선언 타깃의 모듈 파일과 함수 정의를 확인한다. 이 검사는 엔진을 시작하지 않는다. [StageSpec 정의](../../robot_learning_workbench/src/robot_learning_workbench/recipe.py#L88) · [AST 테스트](../../robot_learning_workbench/tests/test_engine_boundaries.py#L345)

## 3. Track 2 — 검토 판정과 증거 게시

변경 전 `5c754c8:agent_workspace.py:577`의 `_review_submissions()`는 기준선 점수를 선택하면서 같은 블록에서 거부 사유를 만들고 결과 경로를 기록했다. `_replace_final_comparison()`는 선택된 비교 디렉터리를 통째로 복사했다. `visual_evidence.py:26`의 `retain_fitting()`는 다시 Candidate의 원래 경로를 체크포인트 밑에 복제했다. 이 때문에 보관 정책이나 파일 위치를 바꾸려면 검토 실행기와 뷰어를 함께 수정해야 했다.

| 소유자 | 현재 동작 |
|---|---|
| `fitting_scores.py` | `review_transition()`이 점수, 렌더 누락, Refit 여부, 제출 의도로 부분 초안 여부와 이전 채택본 유지, 거부, 초안 게시 여부를 반환한다. `receipt_transition()`은 현재 Scene 서명, 부모 및 검증 영수증으로 중단된 저장을 재생할 수 있는지 결정한다. 두 함수는 디스크에 접근하지 않는다. [검토·복구 판정](../../real2sim_builder/src/real2sim_builder/fitting_scores.py#L183) |
| `agent_workspace.py` | 제출을 바인딩해 네이티브 렌더를 호출하고 판정 결과에 따라 재시도·게시 순서를 정한다. 기준선과 선택 후보는 같은 관측 근거로 비교한다. 복구 시에는 선택한 영수증의 Scene SHA-256을 확인한 뒤 적용한다. [검토](../../real2sim_builder/src/real2sim_builder/agent_workspace.py#L548) · [복구](../../real2sim_builder/src/real2sim_builder/agent_workspace.py#L473) |
| `visual_evidence.py` | 비교 PNG·요약 시트를 Candidate의 해시 저장소에 게시하고, 회차와 최종 선택의 매니페스트를 만든다. 체크포인트는 변경 가능한 설정·지표·물리 자료를 스냅샷으로 보관한다. PNG 참조는 Candidate 로컬 경로와 SHA를 저장한다. [비교 게시](../../real2sim_builder/src/real2sim_builder/visual_evidence.py#L56) · [체크포인트](../../real2sim_builder/src/real2sim_builder/visual_evidence.py#L143) |
| `files.py`와 뷰어 | 파일 경계는 Candidate 밖으로 나가는 경로·심볼릭 링크·SHA 불일치를 거부한다. 구형 이미지 별칭, 구형 체크포인트 멤버, 격리 Project 경로를 공통 읽기 함수로 처리한다. HTML은 검토 매니페스트를 확인해 각 PNG와 시트로 링크한다. [파일·호환 경계](../../real2sim_builder/src/real2sim_builder/files.py#L143) · [HTML](../../real2sim_builder/src/real2sim_builder/visual_evidence.py#L386) |

게시 순서는 `임시 파일에 복사 → SHA-256 검사 → os.replace → 비교 매니페스트 원자적 게시`다. 복사 도중 실패하면 해시 이름의 대상이 노출되지 않는다. 공식 이미지 파일은 Builder 측에 두고, Agent의 `feedback.json`에는 정합에 사용한 뷰의 이미지 복사본만 작업 폴더 상대 경로로 기록한다. 동일 피드백 이미지는 해당 작업 폴더에서 재사용한다. 검토 폴더에 보관한 `feedback.json`은 그 폴더 기준 상대 경로로 Builder 증거를 가리킨다. Agent 쪽 수정 권한이 Builder 소유 이미지 inode에 이어지는 경로를 피하기 위해 이 경계에서만 별도의 복사본을 둔다. [원자적 파일 게시](../../real2sim_builder/src/real2sim_builder/visual_evidence.py#L32) · [Agent 피드백](../../real2sim_builder/src/real2sim_builder/agent_workspace.py#L919)

## 4. 신규 Candidate의 실제 트리와 구형 호환

아래는 계측에 사용한 Candidate의 경로 발췌다. 뷰 ID, SHA, 에셋 파일명은 자리 표시자로 줄였다.

```text
변경 전
precision/
├── workspace/work/inputs/scenes/experiment/input/evidence.yaml
├── workspace/validations/review_002/comparison/
│   ├── metrics.json
│   ├── side_overlay_sheet.png
│   └── previews/<view>/{diff,difference,outline,silhouette_overlay}.png
├── fitting/final/previews/<view>/diff.png
└── fitting/checkpoints/checkpoint_001/
    ├── scene.yaml
    ├── report.json
    ├── manifest.json
    └── files/fitting/final/previews/<view>/diff.png

변경 후
precision/
├── workspace/work/inputs/project/root/input/evidence.yaml
├── workspace/validations/review_002/
│   ├── visual_review.json
│   └── comparison/{manifest.json,metrics.json}
├── evidence/
│   ├── index.html
│   └── assets/<sha256>.png
├── fitting/final/manifest.json
└── checkpoints/checkpoint_001/
    ├── manifest.json
    ├── scene.yaml
    └── payload/{0001-metrics.json,0002-results.json,0003-reconstruction-config.yaml}
```

- **격리 Project.** `inputs/project/root`가 동결 입력의 새 위치다. `Project.workspace`는 Project의 두 단계 위를 가리키며, 공용 자산 경로는 `../../object_assets`로 정의된다. 그 계약 때문에 두 단계 깊이는 유지한다. `context.json.project_path`, CLI 첨부 파일, Side Lock과 Capture 삭제 보호가 동일한 경계를 이용한다. 이전 `inputs/scenes/experiment` 경로도 같은 함수로 읽는다. [Project 루트](../../real2sim_builder/src/real2sim_builder/project.py#L197) · [공용 자산 경로](../../real2sim_builder/src/real2sim_builder/scene.py#L64) · [동결 입력](../../real2sim_builder/src/real2sim_builder/workspace_inputs.py#L164)
- **비교 파일과 관측 ID.** 새 비교에는 `diff.png`, `outline.png`가 각각 한 이름으로 기록된다. 보관 매니페스트는 뷰별 역할 이름을 유지하므로 실제 저장 경로가 SHA 파일명이어도 뷰어에서 조회할 수 있다. 캡처 등록은 dataset ID와 snapshot ID가 같으면 `pair_X_side`를 사용한다. 재수입은 dataset과 snapshot, 카메라, RGB SHA, split으로 동일 원본을 판별하며, 예전 인덱스에 dataset 필드가 없으면 `pair_X_pair_X_side`와 `pair_X_side`를 둘 다 인식한다. [이미지 읽기](../../real2sim_builder/src/real2sim_builder/files.py#L166) · [ID 생성](../../real2sim_builder/src/real2sim_builder/capture.py#L135) · [재수입](../../real2sim_builder/src/real2sim_builder/capture.py#L907)
- **빈 메모.** 새 Refit의 명시적 빈 문자열 또는 공백 메모는 Candidate 파일을 만들지 않는다. 명시적 빈 메모는 프로젝트 메모를 가져오는 분기에도 진입하지 않는다. 실제 메모에는 원문, SHA, Source Revision identity가 들어간다. [Refit 메모 검증](../../real2sim_builder/src/real2sim_builder/automation.py#L740) · [프로젝트 메모 저장](../../real2sim_builder/src/real2sim_builder/evidence.py#L14)
- **구형 Candidate와 Revision.** 기존 HTML은 저장된 위치의 상대 링크로 읽고, 재생성 시 `rebuild_index()`가 구형 경로·별칭을 해석한다. 신규 Candidate는 `candidate.json.evidence_layout`로 저장 형식을 결정한다. 등록 Revision의 파일·Scene 바인딩은 기존 패키지 검증 경계를 그대로 사용한다. [Candidate 메타데이터](../../real2sim_builder/src/real2sim_builder/candidate.py#L122) · [체크포인트 호환](../../real2sim_builder/src/real2sim_builder/files.py#L188) · [패키지 로더](../../scene_contract/src/scene_contract/package.py#L546)

## 5. 검증과 다음 검토 대상

Track 2는 저장된 응답과 합성 데이터로 진행했다. 네이티브 렌더를 포함한 테스트는 실제 MuJoCo를 사용했다. Isaac 쪽은 패키지 검증과 USD 의존 파일 검사를 실행한 범위이며, 실제 Isaac/PhysX 실행, 외부 Codex, 실물 로봇은 검증 범위에 없었다.

| 검사 | 결과 |
|---|---|
| QUICK `agent-reconstruction` / `native-export` / `precision-alignment` | 26 / 2 / 3건 통과 |
| Builder 집중 1 — `test_fitting_checkpoint`, `test_agent_workspace`, `test_codex_scene_plan`, `test_side_lock` | 87건 통과. 기준선 유지, 중단 후 복구, 신규 매니페스트와 회차·최종·시트 링크, 네이티브 Refit |
| Builder·Workbench 집중 2 — `test_visual_evidence`, `test_builder_validation`, `test_builder_ui`, `test_capture_sensor_contract`, `test_refit_capture_selection`, `test_object_assets`, `test_capture_storage`, `test_qt_capture`, `test_mujoco_model`, `test_qt_native_integration` | 116건 통과. PNG 게시 직전 중단·재시도, SHA 불일치, 구형·신형 재수입, 빈 메모, 캡처와 자산 참조 보호, 오프스크린 Qt |
| Track 1 AST 정적 검증 재실행 | 20건 통과. Track 1 당시 포함한 집중 검증은 285건 통과 |
| 역방향 import / `git diff --check` | Builder 소스 AST 기준 `robot_learning_workbench` import 0건 / 통과 |

이번 실행의 JUnit 집계는 254건 통과이며, QUICK과 집중 검사에 함께 포함된 항목을 한 번씩 세면 235개다. 변경 전 계측은 `/tmp/verify-real2sim-zo5m31w1/fixture`, 변경 후 계측은 `/tmp/verify-real2sim-dab5gn95/fixture`의 테스트 출력에서 재현할 수 있다.

기준 커밋의 Qt 테스트 3건도 별도 재현했다. Builder UI의 상태 읽기는 손상된 JSON을 상태 표시에서만 알리고 로그에서 누락했다. 새 코드는 같은 파일 리비전에서 한 번만 로그에 남긴다. Refit Qt 테스트 2건은 비동기 목록이 도착하기 전에 체크박스를 읽었다. 테스트가 실제 로더의 완료 신호를 처리할 때까지 이벤트 루프를 돌도록 했다. [Builder 상태 표시](../../real2sim_builder/src/real2sim_builder/ui.py#L196) · [Qt 비동기 회귀](../../real2sim_builder/tests/test_refit_capture_selection.py#L265)

`workbench_runs/` 전체 130,487개 항목의 경로·크기·타입·mtime·심볼릭 링크 목적지 집계는 전후 모두 `ec8f54a0cb0fb471e63df11c857a91126195238026850a49836da26f295013d2`였다. 보호 대상 네 디렉터리의 일반 파일 9,057개를 경로와 파일별 SHA로 집계한 결과는 전후 `dc570a4c761364777ff8f862a19ebb33b8a7de77db8c617feca85007f107b170`으로 같았다. 실제 기록에서 열람에 필요한 파일을 임시 폴더로 복사해 `auto_003`의 기존·재생성 HTML 이미지 282개와 `refit_001`의 286개가 각각 전부 열리는 경로인지 확인했다. Revision 두 개의 복사본은 `verify_package()`를 통과했다.

| 검증한 등록 Revision | 매니페스트 SHA-256 |
|---|---|
| `refit_001-cup-ids` | `87dceb9d30ebedebb17468f8512160b52dacd9966c7468db790f1b881fb5492b` |
| `refit_001-fingertip-contact-review` | `ceabf9010c5479cf3defd36c3e2b0d7de8c4d4188cbf398523726a7e65ad6943` |

- **Track 3 후보.** 입력 동결 및 편집 가능한 Preview의 전체 복사는 파일 목록·SHA를 검증하고 Agent의 쓰기를 격리한다. 이 구간의 CPU·디스크 비용을 실제 작업에서 계측한 뒤, 쓰기 격리를 보존할 수 있는 복사 방식과 필요한 파일의 범위를 비교할 수 있다. [Preview 초기화](../../real2sim_builder/src/real2sim_builder/agent_workspace.py#L33) · [입력 검증](../../real2sim_builder/src/real2sim_builder/workspace_inputs.py#L164)
- **Track 4 후보.** 로그와 렌더 부산물의 수명주기는 패키지·체크포인트·HTML 소유 관계부터 확인한다. HEAD 이후 변경된 Scene 카탈로그에는 목록 조회와 선택 시 엄격한 검증 경계가 있으므로, 로컬 정리 역시 이 경계와 충돌하는 참조인지 먼저 확인해야 한다. [Scene 선택 및 검증](../../robot_learning_workbench/src/robot_learning_workbench/scene_preparation.py) · [Evidence 링크](../../real2sim_builder/src/real2sim_builder/visual_evidence.py#L386)
- **로컬 정리 후보.** 기존 임시 실험 폴더는 참조 관계와 재현 필요성을 먼저 조사한다. 승인된 Revision과 두 Candidate의 이전 트리는 열람 데이터로 보존했다.
