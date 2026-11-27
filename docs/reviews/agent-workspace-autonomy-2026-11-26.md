# Agent Real2Sim 자율 제작·정합과 재개

2026-11-26 · `feat/agent-real2sim` · 시작 HEAD `56cb96d`

이 문서는 당시의 파일 기반 복구 방식을 기록한다. 현재의 공식 대화 재개는 [Codex 세션 저장 및 재개](agent-codex-session-resume.md)를 참고한다.

새 `codex-workspace/1` 제작은 같은 배치의 적격 Scene Prepare Capture 전체로 하나의 Master Scene을 비교한다. Codex가 여러 휴대폰 사진과 Memo로 형상을 설계하고, 측정 q와 공유 광학 모델을 사용해 로봇·카메라·물체를 조정한다. Builder는 수정안의 관측별 영향을 다시 계산하고, 채택을 보류한 때에는 같은 작업 공간에서 다음 실험을 지원한다.

## 기존 제약과 변경

| 이전 동작 | 새 동작과 이유 |
|---|---|
| `agent_workspace._initial_capture()`가 적격 Capture 중 마지막 한 건을 고름 | `_initial_captures()`가 동일 배치의 모든 적격 쌍을 선택한다. 서로 다른 q가 손목 시점을 다양하게 만든다. 정지 품질, 두 카메라의 완전성, 배치, 센서 ID·격자, 봉인된 RGB·q 및 Rig/Mapping을 대조한다. 제외된 ID와 이유를 보존한다. |
| 휴대폰 사진은 동결됐고 카메라 렌더는 센서 비교 경로에 묶임 | 해당 원본은 모두 읽을 수 있다. Agent는 Blender 실험을 직접 하거나 Native 미리보기에 `--phone-view IMAGE_ID`를 반복 지정해 가상 카메라에서 같은 형상을 비교한다. 전화기 시점은 필수 센서 채택 점수에 넣지 않는다. |
| `editing.check_wrist_optical_pose()`가 보정된 공차가 없는 링크 상대 수정도 차단함 | 추정값에는 실제 근거가 담긴 `evidence`와 `estimated` 또는 `optimized` 출처를 요구한다. 확정 보정과 실측 공차가 있으면 보호한다. 실험적인 추정이 채택돼도 물리 검증 상태는 별도다. |
| `run_workspace()`가 첫 부적합 제출에서 종료함 | 제출·Native 비교·장면별 오차를 번호가 붙은 검토 폴더에 남긴다. 작업용 관측의 이미지와 항목별 변화량을 Agent에 전달해 다음 제안을 받는다. 유효한 새 실험이 있으면 반복할 수 있다. |
| `automation.run_scene_agent()`가 초기 6회, 정밀 정합 3회, 기본 턴 900초를 전달함 | 새 경로는 고정 시간·횟수 상한을 전달하지 않는다. Qt의 최대 Codex 실행 입력을 제거했다. 이전 `codex-first/2` 경로를 다시 열 때만 과거 예산 계약이 남는다. CLI의 해당 옵션도 그 호환 경로에서 쓰인다. |
| 실행 실패 이후 재개는 기존 작업 파일을 주로 사용함 | 산출물 목록과 직전 상태가 담긴 `continuation.json`, Agent가 작업 중 기록하는 `WORKLOG.md`, 마지막 `feedback.json`을 다음 턴에 제공한다. 자료가 충분한 정상 완료와 추가 관측 필요, 사용량 소진, Stop, 오류를 구분한다. |

## 입력과 한 장면의 공유 모델

Scene Prepare는 휴대폰 사진의 배치와 센서 Capture의 배치를 구분한다. 사용 가능한 센서 배치가 하나면 그 배치의 모든 Capture를 사용한다. 여러 배치가 모호하면 `initial_capture_id`가 대상 배치를 식별한다. 명시적으로 같은 배치라고 확인한 Capture 배치도 포함할 수 있다. 장면 사진과 Capture에서 물체가 이동했을 때 지침은 차이를 기록하고 Capture 배치를 정합 기준으로 삼는다. 같은 배치라는 사용자의 기록이나 증거는 보존하며, 이미지나 q의 무결성만으로 배치의 물리적 동일성을 확정하지 않는다.

Agent 입력은 읽기 전용 원본 사본, `context.json`, 시작 Scene, Library 목록, 관측 메타데이터와 필요한 의존 파일이다. 첫 CLI 메시지에는 휴대폰 사진의 축소 모음과 대표 센서 원본을 첨부한다. 나머지 원본은 Agent의 이미지 도구로 읽는다. 각 Capture는 자기 영상 시각에 대응하는 측정 q를 유지한다. 프레임마다 세계에 고정된 Side와 하나의 링크 상대 Wrist 광학 변환을 사용한다. Wrist의 World 변환은 `World←Base × Base←Link(q) × Link←Optical`이다. 고정 Side는 Robot Base에 종속되지 않으며, 추정 상태인 Robot Base나 물체 Pose는 조정할 수 있다.

Real/Sim에서 **정합**으로 선택한 전체 관측을 동결한다. **별도 비교**는 Builder 후보 채택 검사에만 참여한다. **독립 평가용으로 제외**는 양쪽에서 빠진다. 독립 관측과 사용 중인 관측의 이미지 SHA·그룹이 겹치면 구분이 모호하므로 차단한다. 새 Workspace 검증의 서명과 Export 소스 기록도 해당 입력 범위에 묶는다. 원본 Evidence는 이전 위치와 내용으로 유지한다.

## 형상과 카메라의 실험

Agent는 휴대폰 사진의 실제 각도와 Model Reference를 이용해 외곽 비율, 개구부·속공간, 뒷면·바닥, 재질 및 작업에 필요한 Collision을 확인한다. Blender 및 Python 실험에서 본체 형상을 바꾸고, 필요하면 가상 Camera를 추정해 여러 각도로 되돌려 비교할 수 있다. Native 미리보기의 전화기 비교는 `experiments/<label>/`에 별도 결과를 쓰며, 그 실행에 로봇 측정 q를 대신 끼우지 않는다.

권위 있는 Library Manifest 재사용과 제출된 Visual·Collision USDA는 각각 `EXACT_LIBRARY_VERSION`, `VALIDATED_USDA_SUBMISSION`으로 기록한다. 두 번째 레이블은 제출 파일과 형상이 검증됐다는 의미다. 재질 변경과 새로운 형상 제작을 구분하려면 생성 스크립트 또는 Blender Source와 변한 형상의 증거를 함께 검토한다. 사용자 지정 Asset과 확정 실측은 그대로 적용한다. 생성 요청을 해시할 때 USDA와 의존 파일, 치수 증거, 제출된 Blender Source를 반영한다.

미보정 Side Pose·K·왜곡, Wrist 링크 상대 광학 변환, Robot Base, 물체 Pose는 실험 변수다. 고정 마운팅 구조와 FK·매핑·측정 q·확정 보정은 보호한다. 최종 후보의 Wrist 공차가 사전에 주어지지 않았으면 여러 q에서 렌더해 일관성을 확인하고 남은 불확실성을 기록한다. q가 여러 개라는 사실만으로 모든 파라미터가 관측 가능하거나 보정이 완료됐다고 볼 수 없다.

## 정합 개선과 채택

Builder는 원본 Source와 수정안을 동일한 관측으로 다시 렌더한다. 실제 근거가 있는 Landmark, 실루엣, 중심점의 변화와 RGB·Edge 대용 지표를 구분한다. 비교 기준이 바뀌거나 개별 기하 항목이 악화되면 평균 개선만으로 후보를 채택하지 않는다. RGB 대용 점수만 악화되면 `INCONCLUSIVE_IMAGE_PROXY`로 구분한다. 렌더 누락과 예상 물체 가림도 별도 원인이다.

검토가 끝나면 Candidate의 채택 Scene을 바꾸기 전에 `workspace/validations/review_NNN/`에 제출과 비교를 저장한다. Agent에는 자신의 정합 관측만 포함한 `feedback.json`과 비교 이미지가 제공된다. 가림, 잘못된 모델·좌표, 광학 모델 또는 조명에 대한 가설과 결과를 기록하고 수정할 수 있다. 정확히 같은 거절 제안을 반복하거나 Agent가 근거와 함께 `decision: needs_data`를 제출하면 추가 자료 필요 상태로 돌아온다. Native 오류로 중단된 경우에도 제출과 실패 메시지가 남아 있다. 유효한 체크포인트만 미승인 Review Package를 만들고, 사용자 승인과 Promote는 기존 동작을 유지한다.

```mermaid
flowchart TD
    input["전화기 다각도 사진·Memo·선택 Rig"] --> freeze["같은 배치의 적격 Side/Wrist/q 동결"]
    freeze --> studio["Codex의 Blender·Python·Native 실험"]
    studio --> attempt["공통 Scene과 자산 제출"]
    attempt --> builder["Builder 관측별 재렌더와 검증"]
    builder -->|수정 필요| evidence["검토 데이터·이미지·피드백"]
    evidence --> studio
    builder -->|검증 통과| scene["Candidate 체크포인트와 Library 버전"]
    scene --> review["MuJoCo MJCF·Isaac USD Review Package"]
    studio -->|Stop·사용량 제한·실행 오류| resume["파일과 실험 기록 보존"]
    resume -->|같은 Candidate에서 이어서 실행| studio
```

## 종료와 복구

| 결과 | 저장 및 재개 |
|---|---|
| 정상 제출과 검증 성공 | `DRAFT_READY`, 제출과 검증 서명을 저장한다. 다음 재개는 이미 검증된 결과의 게시를 재사용한다. |
| Capture 부족 또는 해결 불가 | `PARTIAL_DRAFT` 또는 `NEEDS_MORE_DATA`, 필요한 관측과 진행 기록을 남긴다. 장면 입력 범위를 바꾼 경우 새 Candidate에서 기존 자산을 재사용한다. |
| 사용자 Stop | `STOPPED`, 기존 제어 파일과 소유 자식 프로세스 정리를 사용한다. |
| 계정 한도 소진 | `PAUSED`와 `USAGE_LIMIT`, 자동 재시작하지 않는다. 같은 계정의 사용량이 돌아오거나 공식 UI에서 계정을 바꾼 뒤 재개한다. |
| 인증·네트워크·시뮬레이터 실패 | `FAILED`와 분류된 코드 또는 오류를 남긴다. 원인을 바로잡고 같은 작업을 이어간다. |

설치된 Codex CLI 0.166.0의 `codex exec resume --help`에서 저장 세션 ID 재개를 확인했다. Builder의 새 작업은 `--ephemeral`을 유지하므로 동일한 대화 세션을 강제로 복구하지 않는다. 공식 로그인·모델 조회를 다시 한 뒤 보존된 Candidate 파일로 새 CLI 턴을 시작한다. 이 방식은 프로젝트 파일을 계정 홈과 분리하고, 다른 계정에서도 이전 작업의 코드·자산·검토를 읽을 수 있게 한다. Real/Sim 창은 Source·배치·Capture 역할·엔진이 같은 열린 후보를 디스크에서 다시 찾는다. 이전 온라인 진단에 실제 `USAGE_LIMIT` 이벤트가 있으며, 이번 새 코드에서는 그 의미를 모사한 JSON 이벤트와 로컬 실행을 검증했다.

## 변경 위치

| 영역 | 파일과 책임 |
|---|---|
| Workspace 및 검토 | [agent_workspace.py](../../real2sim_builder/src/real2sim_builder/agent_workspace.py)의 Capture 정리, 동결, 선택형 전화기 미리보기, 제출·검토·재개 |
| Codex 자식 프로세스 | [codex_cli.py](../../real2sim_builder/src/real2sim_builder/codex_cli.py)의 선택적 시간 제한, JSON 한도 감지와 Stop 정리 |
| Scene·Capture 연결 | [automation.py](../../real2sim_builder/src/real2sim_builder/automation.py), [observations.py](../../real2sim_builder/src/real2sim_builder/observations.py), [project.py](../../real2sim_builder/src/real2sim_builder/project.py)의 선택·무결성·Evidence 범위 |
| 채택 및 실행 | [candidate.py](../../real2sim_builder/src/real2sim_builder/candidate.py), [editing.py](../../real2sim_builder/src/real2sim_builder/editing.py), [validation.py](../../real2sim_builder/src/real2sim_builder/validation.py), [export.py](../../real2sim_builder/src/real2sim_builder/export.py), [isaac_render.py](../../real2sim_builder/src/real2sim_builder/isaac_render.py) |
| 사용자 UI | [ui_reconstruction.py](../../real2sim_builder/src/real2sim_builder/ui_reconstruction.py)의 선택 재개, 독립 평가 역할, 최대 실행 입력 제거와 한도 안내 |
| 검증 | `test_agent_workspace.py`, `test_capture_sensor_contract.py`, `test_initial_alignment.py`, `test_codex_scene_plan.py`, `test_codex_cli.py`, `test_reconstruction_ui.py`, `verify-real2sim/scripts/check.py` |

제품 소스 파일 자체를 추가하거나 삭제하지 않았다. 문서는 루트 AGENTS·README, Agent의 WORKSPACE와 이전 Agent AGENTS 안내, Builder의 AUTO_SCENE_FITTING·CODEX_SCENE_GUIDE·README, Scene UI 안내, 자동화 이력의 현재 링크, 코드 가이드 02·03, verify-real2sim을 동기화했다.

## 실제 검증과 한계

적격 묶음을 실제 `scene-pickplace-colorblock` 저장 증거에서 읽기 전용으로 확인했다. 휴대폰 사진 5장, Side/Wrist Capture 4쌍, 서로 다른 Wrist q 4개를 확인했다. 3쌍은 정지 품질 플래그로 제외됐다. 사용한 4쌍의 Manifest·RGB SHA 및 이미지 시각 q를 봉인 기록과 대조했다. 실물 장치를 열지 않았다.

합성 Project에서는 봉인된 Capture 두 쌍을 실제 MuJoCo에서 렌더했다. Side World Pose와 Wrist 링크 상대 Pose는 각 q에서 공유되며 Wrist World Pose는 q에 따라 달라졌다. 휴대폰 가상 시점의 별도 렌더도 실행했다. 악화된 정합안을 거부한 다음 같은 후보에서 후속안과 피드백을 연결해 실제 렌더 후 게시했다. 기존 Blender 생성 테스트는 실제 메시와 별도 Collision을 등록했고, 열린 합성 컵 바닥의 MuJoCo 접촉을 실행했다. 두 엔진의 Review Export를 생성하고 읽었다. Isaac 시뮬레이션을 켜서 실제 사용자 장면을 정합한 결과는 아니다.

Codex 응답은 합성 또는 대역을 썼다. 한도 소진·다른 CLI Home으로 재개와 Native 오류 이후 재개, 사용자 Stop 후 소유 프로세스 정리를 로컬에서 확인했다. 기존 실제 계정 한도 초과 기록은 과거 작업의 근거다. 새 온라인 Codex를 실제 사용자 Scene에 연결해 만든 결과, 실제 한도 충전 후 동일 계정 재개, 실제 계정 전환, OS 재시작, 사용자 손목 정합 정확도 및 Isaac 실행은 이번에 미검증이다. 제한 없는 작업 도중 네이티브 렌더러가 한 C 호출 안에서 멈추면 그 호출이 반환되기 전에는 협동 Stop을 처리할 수 없는 경로가 있다. 소유 CLI 또는 분리 실행한 Isaac Worker의 정리와 구분한다.

### 실행 명령

```bash
REAL2SIM_BLENDER=/path/to/blender \
  bash docs/evidence/builder/run_tests.sh -q --tb=short \
  real2sim_builder/tests/test_agent_workspace.py \
  real2sim_builder/tests/test_initial_alignment.py \
  real2sim_builder/tests/test_codex_cli.py \
  real2sim_builder/tests/test_reconstruction_ui.py \
  real2sim_builder/tests/test_refit_capture_selection.py \
  real2sim_builder/tests/test_codex_scene_plan.py::test_agent_precision_reuses_source_and_rerenders_a_review_correction \
  real2sim_builder/tests/test_codex_scene_plan.py::test_agent_reconstruction_renders_and_reopens_native_package \
  real2sim_builder/tests/test_modeling_handoff.py::test_blender_selective_authoring_creates_real_usda_and_separate_collision \
  real2sim_builder/tests/test_modeling_handoff.py::test_open_cup_keeps_visual_and_convex_collision_separate_and_block_reaches_bottom \
  --junitxml=/tmp/real2sim-autonomy-focused.xml

"$R2S_PYTHON" -B .agents/skills/verify-real2sim/scripts/check.py agent-reconstruction
"$R2S_PYTHON" -B .agents/skills/verify-real2sim/scripts/check.py --level runtime agent-reconstruction
"$R2S_PYTHON" -B .agents/skills/verify-real2sim/scripts/check.py --level runtime precision-alignment
git diff --check
```

관련 집중 묶음 86개가 통과했다. 검증 Skill의 QUICK 제작 14개, RUNTIME 제작 5개, RUNTIME 정밀 정합 3개가 각각 통과했다. 묶음 사이 중복 검사를 합산하지 않았다. Git Index와 기존 사용자 원본을 보존했다.
