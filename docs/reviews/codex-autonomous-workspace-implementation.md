# Codex 자율 작업 환경 구현 및 검증

이 문서는 2026-11-23 구현과 당시 실행을 기록한다. 최신 Capture 선택, 검증 재제출과 재개 방식은 자율 실행 후속 검증 (`git show f37be8a:docs/reviews/agent-workspace-autonomy-2026-11-26.md`)에 있다.

2026-11-23 · `feat/agent-real2sim` · 기준 HEAD `56cb96d`. 새 Scene 제작과 Real/Sim 정합에서는 **Codex가 한 작업 폴더에서 코드를 작성하고 도구를 실행하며 결과를 반복 검토한다.** Builder가 제출 검증, Asset Version, Candidate 저장, Native Export를 담당한다.

실제 온라인 Codex는 사용자 사진 두 장으로 스크립트를 쓰고 MuJoCo 렌더를 반복했다. 온라인 턴은 420초 제한에 걸렸고, 저장 제안에서 한 휴대폰 시점이 하우징으로 화면 전체를 채웠다. **최종 코드에서 같은 제안의 게시를 거부했다.** 실제 제작 실험은 확인했으며 사용자 장면의 온라인 완성은 미검증이다.

## 기존 구조와 참고한 공개 구현

이전 신규 작업은 `automation._run_experiments → authoring.run_codex_modeling`을 통해 분석, 형상 제작, 배치, 검토에 응답을 각각 요청했다. 정형 응답은 입력 검증과 단계별 재사용에 유리했다. 실험을 추가하거나 순서를 바꾸려면 요청을 한 번 더 하거나 Builder의 허용 행동을 확장해야 했다.

| 참고 구현 | 확인한 방법과 적용 |
|---|---|
| RoboSimStudio | Agent가 Scene 파일을 고치고 Snapshot, Camera fit, Compare 및 물리 결과를 재사용한다. Studio에서는 Agent가 기존 Native 미리보기를 직접 실행하고 수정 코드와 비교 기록을 함께 보관한다. [Agent 지침](https://github.com/robosimstudio/robosimstudio/blob/ba3650c4669fffabb7bd52802f4fdf6cdc66cb19/examples/live/AGENTS.md) · [도구 안내](https://github.com/robosimstudio/robosimstudio/blob/ba3650c4669fffabb7bd52802f4fdf6cdc66cb19/examples/live/REFERENCE.md) |
| GPT-6 Blender Reconstruction | 한 입력 이미지로 Blender MCP를 직접 조작하고 결과를 보며 형상을 고친다. Studio는 설치된 Blender를 일반 스크립트 작업 환경에 연결했다. 기존 USDA 계약이 Visual, Collision과 치수를 검증한다. [제작 프롬프트](https://github.com/anhao-zhang/gpt6-blender-reconstruction/blob/6fc99fd3ef08be976909713ef181e34192bb3436/prompts/reconstruction_base.md) |
| GPT6-real2sim | 장면별 Python이 특징점·Camera·FK를 계산하고 동일 q에서 관측을 비교한다. MuJoCo 접촉과 Blender 시각 비교의 근거가 분리된다. Studio도 Native Pose 비교와 Physics·Task를 별도로 검증한다. [실행과 접촉 사례](https://github.com/lingxiao-guo/GPT6-real2sim/blob/736da5c2c6da040a653e581b8f8052ae5559ad51/real2sim_pipeline.md) |

외부 소스를 제품에 복사하지 않았다. 기존 저장·Native 경계에 일반 코드 실행과 작은 파일 제출 계약을 연결했다.

## 현재 실행 구조

```mermaid
flowchart LR
    SP["Scene Prepare · Scene 만들기"] --> CLI["reconstruct / refit-pairs"]
    RS["Real/Sim · 정합"] --> CLI
    CLI --> I["Builder · 읽기 전용 Scene·RGB·q·Asset Version"]
    I --> C["Codex · 격리 작업 폴더"]
    C --> T["Agent 스크립트 · Blender / Native / 수치 실험"]
    T --> C
    C --> S["submission.json · 공통 Scene과 자산 참조"]
    S --> V["Builder · 별도 Native 재렌더 및 검증"]
    H["비교 전용 Capture"] --> V
    V --> |"검증 통과"| R["Candidate · 미승인 Review Package"]
    R --> M["MJCF · MuJoCo"]
    R --> U["USD · Isaac"]
    R --> W["기존 Workbench 등록"]
```

- **Scene Prepare**는 저장된 사진, Model Reference, Memo, Rig와 명시 선택 버전을 전달한다. 같은 배치의 Capture를 이용할 수 있다. 다른 배치로 명시한 자료는 Robot 및 센서 관측에 사용한다. 휴대폰 사진에 기록되지 않은 q를 주입하지 않는다.
- **Real/Sim**은 `refit_pairs`가 검증한 Source와 Capture에서 시작한다. Agent는 정합용 RGB와 q를 사용한다. Builder가 비교용 RGB를 별도로 보관하고 같은 시점과 q에서 변경 전후를 다시 렌더한다. 실제 관측과 결합된 특징점이나 마스크가 있으면 물체별 오차로 평가한다.
- **실행과 제출**을 분리했다. Codex는 Python·Blender·Native 실행을 선택하고 새 스크립트와 실험을 만들 수 있다. 제출은 기존 `real2sim.scene/1`과 사용할 USDA 또는 정확한 Library 버전으로 구성된다. 확정 측정과 Calibration은 보호한다. 신규 측정 축을 지정하려면 Memo의 실제 주체·축·스칼라·단위가 일치해야 한다.
- **권한**은 Codex의 기존 프로필을 사용한다. Builder가 필요한 입력을 복사하고 `inputs/`를 읽기 전용으로 둔다. 장면별 코드만 작업 폴더에 쓰게 한다. 도구 네트워크는 제한된다. 실제 프로필로 Python 코드 실행, USD·MuJoCo import, 작업 파일 쓰기와 동결 입력 쓰기 거부를 확인했다. [Sandbox 검사](../../workbench_runs/diagnostics/autonomous-workspace-zhImdh/sandbox-probe.json)
- **복구**는 `workspace/run.json`, 시도 기록, 원본 및 제출 SHA를 사용한다. 중단된 턴의 스크립트와 영상은 같은 Candidate에 남는다. 수집·검증된 Scene은 온라인 호출 없이 게시를 재개한다. 같은 결과의 재개에서 Review Package가 중복되던 문제를 수정했다. 검증 코드가 바뀌면 새 Candidate에서 검증한다.

## 파일과 기존 계약

| 변경 파일 | 내용 |
|---|---|
| [agent_workspace.py](../../real2sim_builder/src/real2sim_builder/agent_workspace.py) | 입력 동결, Codex 작업 폴더, 선택형 Native 미리보기, 제출·Asset·관측 검사, 채택 및 복구 |
| [automation.py](../../real2sim_builder/src/real2sim_builder/automation.py) | 두 기존 UI/CLI 경로를 새 작업 폴더로 연결. 기존 Export와 Registration 사용. 기록된 `codex-first/2`의 재개는 기존 방식 유지 |
| [codex_cli.py](../../real2sim_builder/src/real2sim_builder/codex_cli.py) · [authoring.py](../../real2sim_builder/src/real2sim_builder/authoring.py) | 기존 권한과 실행 경계를 사용하고 Camera와 원본의 EXIF·Pixel Affine 결합 코드 공유 |
| [object_assets.py](../../real2sim_builder/src/real2sim_builder/object_assets.py) | 신규 제출의 Collision 요구를 등록기에 추가. 기존 closure, Manifest, 불변 버전, 명시 게시 사용 |
| [ui_reconstruction.py](../../real2sim_builder/src/real2sim_builder/ui_reconstruction.py) | 코드·렌더 실행, Builder 검증, 결과 저장 표시. 기존 계정, 중단 및 후보 선택 재사용 |
| [WORKSPACE.md](../../real2sim_builder/agent/WORKSPACE.md) · [pyproject.toml](../../real2sim_builder/pyproject.toml) | 현재 제품 Agent가 실제 읽는 기술 지침 및 wheel 포함 |
| [test_agent_workspace.py](../../real2sim_builder/tests/test_agent_workspace.py) · [test_codex_scene_plan.py](../../real2sim_builder/tests/test_codex_scene_plan.py) · [검증 실행기](../../.agents/skills/verify-real2sim/scripts/check.py) | 측정·경로 보호, 시야 오류, 자체 스크립트, 중단·재개, Native 재렌더 및 양 엔진 Package 확인 |
| [AGENTS.md](../../AGENTS.md) · [README](../../README.md) · [Builder README](../../real2sim_builder/README.md) · [통합 안내](../../real2sim_builder/AUTO_SCENE_FITTING.md) · 학습 가이드 (`git show f37be8a:docs/codebase-guide/02-scene-reconstruction.md`) · [UI 안내](../auto-reconstruction-ui.md) | 현재 경로와 이전 실행의 범위 동기화. 종전 미완료 작업의 재개를 위해 그때 쓰는 기술 Guide의 SHA 유지 |

공통 master Scene과 Object Instance·Asset Version은 기존 계약을 유지한다. 새 형상은 Project-local에 등록한다. 공용 게시는 사용자가 **Library에 게시**로 선택한다. Scene 검증에 실패해도 Project-local 형상과 실험 파일은 남을 수 있다. Teleop, Mimic, Source/DataGen, 학습·평가 코드는 수정하지 않았다.

## 실제 온라인 실험과 시야 오류

실제 `scene1.jpg` 2160×3840, `scene6.jpg` 3840×2160과 원본 Memo를 사용했다. 기존 장면의 격리 복사에서 빨간 블록의 형상을 비워 시작했다. Codex는 기존 초록 블록의 USDA Mesh·UV를 활용해 빨간 재질을 만들었다. 신규 USDA 버전이 생겼고 기본 Mesh는 재사용했다. 다른 물체도 기존 자산을 사용했다. [입력 SHA](../../workbench_runs/diagnostics/autonomous-workspace-zhImdh/live-input.json) · [제작 코드](../../workbench_runs/diagnostics/autonomous-workspace-zhImdh/scenes/autonomous-live/scratch/agent/live_scene/workspace/work/prepare.py) · [Agent 특징점 정합 코드](../../workbench_runs/diagnostics/autonomous-workspace-zhImdh/scenes/autonomous-live/scratch/agent/live_scene/workspace/work/fit.py)

| 시도 · gpt-6.2-astra medium | 결과 | 시간과 토큰 |
|---|---|---|
| 1 | CLI 종료 0, 명령 실행 이벤트 0, 제출 없음 | Backend 39.57초, 입력 60,330 중 cache 35,712, 출력 333 |
| 2 | 도구 설정과 stdin 전달을 함께 보완. 명령 완료 30건. 직접 작성한 Python과 두 시점 반복 렌더·재투영 실험이 저장됨. 최종 턴 TIMEOUT | 420초 한도, Backend 423.15초. 완료 usage 이벤트가 없어 토큰 UNKNOWN |

설정별 원인은 분리하지 않았다. 이후 온라인 작업을 늘리지 않고 저장된 실험을 검증했다. 입력이 다른 이전 실행과의 토큰 절감률은 산출하지 않았다. [실행 이벤트](../../workbench_runs/diagnostics/autonomous-workspace-zhImdh/scenes/autonomous-live/scratch/agent/live_scene/workspace/attempts/attempt_002/events.json) · [시간 기록](../../workbench_runs/diagnostics/autonomous-workspace-zhImdh/live-retry-time.json)

| 원본 시점 | 첫 렌더 RGB MAE | 특징점 실험 | 수정 렌더 | 관찰 |
|---|---:|---:|---:|---|
| scene1.jpg | 0.35262 | 0.27198 | 0.24165 | 마지막 Edge IoU 0. 하우징 한 부품이 8,294,400픽셀 전체를 가림. |
| scene6.jpg | 0.26970 | 0.27280 | 0.22583 | 두 컵과 세 블록 및 작업지가 보임. 로봇 자세와 물체별 정확도는 미확정. |

[첫 실제 비교 이미지](../../workbench_runs/diagnostics/autonomous-workspace-zhImdh/scenes/autonomous-live/scratch/agent/live_scene/workspace/work/initial.jpg) · [수정 비교 이미지](../../workbench_runs/diagnostics/autonomous-workspace-zhImdh/scenes/autonomous-live/scratch/agent/live_scene/workspace/work/revised.jpg) · [저장 제출의 실제 재렌더](../../workbench_runs/diagnostics/autonomous-workspace-zhImdh/saved-final-comparison.jpg)

저장 제출을 처음 재생했을 때는 RGB 생성과 Scene 유효성 검사를 지나 격리된 진단 Package가 생겼다. 그림과 ID 마스크 대조에서 한 View가 실패한 사실을 확인했다. 같은 제출을 최종 검사로 다시 렌더했을 때 **`NEEDS_MORE_DATA`, Package 미게시**였다. 외부 전체 Scene에서 빈 렌더와 한 표면이 화면 전체를 가린 경우를 막고, 기록된 관측 물체의 누락도 지원되는 ID 마스크에서 확인한다. 이전 진단 Package는 실패 증거로 보존했다. [정식 거부 결과](../../workbench_runs/diagnostics/autonomous-workspace-zhImdh/visibility-guard-result.json)

### 실제 Blender 신규 제작과 재사용

합성 24mm 테스트에서 실제 Codex 권한 프로필로 Blender Python을 실행했다. 새 Visual bevel과 별도 Collision을 만들고 `.blend`와 USDA를 확인했다. 일반 headless 프로세스가 파일 출력 뒤 종료에서 멈추는 현상을 재현했다. 스크립트가 정상으로 반환된 뒤 배치 프로세스를 끝내는 선택형 명령을 추가하고 실제로 실행했다. USD 검증 후 Project-local 등록, 명시 게시, 다른 Project의 동일 버전 재사용이 통과했다. 이 제작 스크립트는 테스트 자료이며 온라인 Agent의 신품 형상 제작으로 간주하지 않는다. [실제 Blender 출력](../../workbench_runs/diagnostics/autonomous-workspace-zhImdh/blender-explicit-exit.json) · [등록 및 재사용](../../workbench_runs/diagnostics/autonomous-workspace-zhImdh/fresh-asset-result.json)

## 실제 Capture 재생 및 두 엔진

기존 온라인 작업에 저장된 **Side Pose 수정안**을 새 제출·Native 검증 경로로 재생했다. 이번 정밀 재생의 모델 호출은 0회다. 실제 004·007을 정합용, 006을 채택 비교용으로 사용했다. 비교용 RGB가 Agent 입력에 없음을 검사했다. 같은 q의 여섯 시점을 다시 렌더했다. RGB 대리지표 9개가 개선됐고 악화 지표는 없었다. 물체별 실측 대응이나 Real Mask는 충분하지 않았다. [실제 정합 결과](../../workbench_runs/diagnostics/autonomous-workspace-zhImdh/precision/replay-result.json)

| Capture | Side RGB MAE 전 → 후 | Wrist RGB MAE 전 → 후 |
|---|---:|---:|
| 004 · 정합 | 0.199330 → 0.193607 | 0.254937 → 0.254937 |
| 006 · 별도 비교 | 0.178834 → 0.167491 | 0.214242 → 0.214242 |
| 007 · 정합 | 0.175530 → 0.163261 | 0.188501 → 0.188501 |

| 확인 대상 | 결과 |
|---|---|
| MuJoCo MJCF와 Isaac USD | **PASS**. 같은 정의에서 Export, closure, 두 형식 Native 파싱. |
| MuJoCo Pose · 실제 Rig q | **PASS**. 게시 Package를 실제 Workbench PoseRenderer로 열어 저장 q를 적용했다. Side/Wrist 640×480 이미지 6장, q 일치, 물리 스텝 0. [실제 Workbench 재생](../../workbench_runs/diagnostics/autonomous-workspace-zhImdh/workbench-pose/result.json) |
| MuJoCo Physics · 실제 Rig | **BLOCKED**. Wrist 마운트 링크의 질량과 관성 텐서 필요. 별도 합성 Physics의 실제 중력·접촉은 통과. |
| Isaac Pose / PhysX | **BLOCKED**. 같은 Rig의 physics-enabled USD Articulation 필요. |
| Qt 및 복구 | **PASS**. 집중 Qt의 두 진입점과 후보 선택, 합성 중단·재개, 검증 완료 Package 재사용. 실제 Qt 버튼에서 온라인 응답까지 전체 실행은 **NOT_RUN**. |
| 원본 보존 | 기존 SHA 인벤토리 **1,091개 일치**, 누락·추가 0. 별도 Worktree, Commit/Push/Merge, 실물 로봇 연결과 구동이 없었다. [원본 및 Rig 대조](../../workbench_runs/diagnostics/autonomous-workspace-zhImdh/preservation.json) |

## 검증 명령과 남은 과제

```bash
"$R2S_PYTHON" -B .agents/skills/verify-real2sim/scripts/check.py agent-reconstruction
"$R2S_PYTHON" -B .agents/skills/verify-real2sim/scripts/check.py --level runtime agent-reconstruction
"$R2S_PYTHON" -B .agents/skills/verify-real2sim/scripts/check.py --level runtime precision-alignment
"$R2S_PYTHON" -B .agents/skills/verify-real2sim/scripts/check.py --level runtime native-simulation
"$R2S_PYTHON" -B .agents/skills/verify-real2sim/scripts/check.py ui-integration
```

최종 코드에서 직접 관련된 테스트 **20개 통과**와 `git diff --check`를 확인했다. 기능별 검증에서 합성 Native Physics도 실제로 실행했다. 화면 전체 가림을 집중 RED에서 재현하고 GREEN 및 실제 저장 제안의 게시 거부를 확인했다. 전체 회귀는 실행하지 않았다. [최종 집중 결과](../../workbench_runs/diagnostics/autonomous-workspace-zhImdh/final-focused.log) · [기능별 로그](../../workbench_runs/diagnostics/autonomous-workspace-zhImdh/focused.log)

- **온라인 전체 장면 완성**은 미검증이다. 실제 코드 작성과 렌더 실험은 확인했다. 여러 사진의 명확한 특징점과 원본 휴대폰 사진의 로봇 자세 근거가 부족했다.
- **정밀 정확도**는 공유 Side Pose의 개선 범위까지만 확인했다. Wrist 광학 보정과 Robot Base, 물체별 깊이, 별도 독립 Capture는 미해결이다.
- **실제 Rig Physics와 학습**에 마운트 관성 및 Isaac 바인딩이 필요하다. 실제 접촉·Action Replay·Task·학습 End-to-End는 **NOT_RUN**이다.
- 저장 진단은 작업 중 시점별 실행을 남긴다. 최종 코드의 게시 거부를 이전 실험의 Package 생성보다 우선해 판정한다.
