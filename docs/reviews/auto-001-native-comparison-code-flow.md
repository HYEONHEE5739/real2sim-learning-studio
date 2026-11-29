# `auto_001` 부분 Scene의 코드 흐름

대상은 `colorblock-pickplace`의 `auto_001`이다. `feat/agent-real2sim`의 HEAD `bebb6cb`와 당시 작업 트리를 기준으로 확인했다.

**Builder는 Scene 초안과 검토용 Export를 저장했다.** 측정 관절값과 카메라가 연결된 18개 뷰는 모두 MuJoCo 렌더러 초기화에서 실패했다. 별도 프로세스로 실행한 Codex Preview에는 14개 뷰의 결과가 있다. 두 실행 결과는 각자 다른 경로에 기록된다. [Candidate 실행 보고서](../../workbench_runs/scenes/colorblock-pickplace/scratch/agent/auto_001/reconstruction.json) · [Builder 비교 결과](../../workbench_runs/scenes/colorblock-pickplace/scratch/agent/auto_001/workspace/validations/review_002/comparison/metrics.json) · [Codex Preview 결과](../../workbench_runs/scenes/colorblock-pickplace/scratch/agent/auto_001/workspace/work/experiments/final_grounded/metrics.json)

## 1. 버튼에서 로그 팝업까지

```mermaid
flowchart TD
    A["Scene 만들기 · 새로 생성 / 이어서 실행"] --> B["Builder CLI · reconstruct"]
    B --> C["run_scene_agent → run_workspace"]
    C --> D["입력 동결 · B-10 프로필 확인"]
    D --> E["Codex 제출 · work/submission.json"]
    D --> F["별도 프로세스의 Codex Preview · 14/18"]
    E --> G["Candidate 초안 저장 · 18뷰 관측 바인딩"]
    G --> H["Builder 비교 · 측정 q → B-10 → FK → MuJoCo"]
    H --> I["렌더 설정 충돌 · 0/18 · PARTIAL_DRAFT"]
    I --> J["검토용 Export · MuJoCo Pose READY"]
    I --> K["reconstruction.json → 로그 팝업"]
    J --> K
```

| 연결 | 파일과 함수 | 전달되는 데이터 |
|---|---|---|
| UI → Builder CLI | `ReconstructionDialog.launch()` → `start_cli()` | 선택 Candidate와 임시 Configuration을 넘긴다. Qt의 `QProcess`가 시스템 환경을 상속해 `python -m real2sim_builder.cli reconstruct`를 실행한다. 이 함수에서 MuJoCo 렌더 모드를 지정하는 코드는 없다. [ui_reconstruction.py:527](../../real2sim_builder/src/real2sim_builder/ui_reconstruction.py#L527) · [ui_reconstruction.py:565](../../real2sim_builder/src/real2sim_builder/ui_reconstruction.py#L565) |
| CLI → 작업 실행 | `reconstruct()` → `run_scene_agent()` → `run_workspace()` | 입력 배치와 자산을 동결하고 Codex 실행과 제출 검토를 진행한다. 이 실행은 휴대폰 사진 5장과 Side/Wrist 캡처 9쌍을 연결했다. [cli.py:159](../../real2sim_builder/src/real2sim_builder/cli.py#L159) · [automation.py:225](../../real2sim_builder/src/real2sim_builder/automation.py#L225) · [agent_workspace.py:1220](../../real2sim_builder/src/real2sim_builder/agent_workspace.py#L1220) |
| Codex 제출 → 초안 → 관측 | `compile_scene()` → `_publish_draft()` → `bind_observations()` | 제출한 Scene과 자산을 검토하고 다시 열 수 있는 초안을 저장한다. 그 뒤 각 실물 RGB를 카메라, 배치, 로봇 모델 및 측정 `q`와 연결한다. 두 Builder 리뷰 모두 18뷰에 `REGISTERED_ESTIMATED` 바인딩을 만들었다. [agent_workspace.py:1452](../../real2sim_builder/src/real2sim_builder/agent_workspace.py#L1452) · [agent_workspace.py:1475](../../real2sim_builder/src/real2sim_builder/agent_workspace.py#L1475) · [agent_workspace.py:373](../../real2sim_builder/src/real2sim_builder/agent_workspace.py#L373) |
| 관측 → 비교 | `alignment_metrics()` → `observation_scene()` → `render_views()` → `Renderer` | 각 뷰의 측정 `q`에서 B-10으로 Sim 관절값을 계산하고 FK로 링크와 Wrist 카메라의 위치를 재현한다. 렌더가 성공하면 실제 RGB와 비교한다. [validation.py:591](../../real2sim_builder/src/real2sim_builder/validation.py#L591) · [capture.py:503](../../real2sim_builder/src/real2sim_builder/capture.py#L503) · [rendering.py:11](../../real2sim_builder/src/real2sim_builder/rendering.py#L11) |
| 보고서 → 로그 팝업 | `run_caption()`, `show_report()`, `open_log()` | `reconstruction.json`의 상태를 **부분 Scene**으로 표시하고, 저장 여부·검토 사항·에러·비교 뷰 수·패키지 준비 상태를 읽기 전용 팝업에 표시한다. [ui_reconstruction.py:293](../../real2sim_builder/src/real2sim_builder/ui_reconstruction.py#L293) · [ui_reconstruction.py:642](../../real2sim_builder/src/real2sim_builder/ui_reconstruction.py#L642) |

## 2. Builder 비교가 0/18이 된 이유

1. **관절 보정 코드에서 MuJoCo를 먼저 불러온다.** 새 Candidate는 `bind_device_joint_calibration()`에서 B-10 매핑과 동역학을 확인한다. `DeviceJointAdapter`가 중력 토크 계산용 `GravityTorques`를 만들 때 `calibration.py:100`에서 `import mujoco`가 실행된다. 재개 경로에서도 `observation_scene()`이 비교 렌더를 열기 전에 B-10 어댑터를 만들어 그 자세를 계산한다. [초기 프로필 확인](../../real2sim_builder/src/real2sim_builder/agent_workspace.py#L1278) · [DeviceJointAdapter](../../robot_learning_workbench/src/robot_learning_workbench/robot/effective_profile.py#L199) · [GravityTorques](../../robot_learning_workbench/src/robot_learning_workbench/robot/calibration.py#L96) · [비교 시 어댑터 적용](../../real2sim_builder/src/real2sim_builder/capture.py#L508)
2. **나중에 Renderer가 `software-egl` 설정을 요청한다.** 이 실행의 저장된 `render_options`는 비어 있다. `validation.py:612`가 기본 모드 `software-egl`을 선택한다. `Renderer.__init__()`의 `configure(mode)`는 이미 `mujoco`가 로드된 프로세스에서 `MUJOCO_GL=egl`과 `LIBGL_ALWAYS_SOFTWARE=1`을 확인한다. 하나라도 다르면 **`rendering.py:415`**에서 `Change renderer in a new worker process` 예외를 던진다. 비교용 Sim RGB를 읽는 `renderer.rgb()`까지 도달하지 못한다. [기본 모드 선택](../../real2sim_builder/src/real2sim_builder/validation.py#L612) · [Renderer 초기화](../../real2sim_builder/src/real2sim_builder/rendering.py#L484) · [예외 조건](../../real2sim_builder/src/real2sim_builder/rendering.py#L410)
3. **같은 예외가 각 뷰에 기록된다.** `run_workspace()`가 `partial_views=True`를 넘긴다. `alignment_metrics()`가 한 뷰의 오류를 `needs`에 추가하고 다음 뷰로 넘어간다. 두 리뷰 모두 `images=[]`와 동일 오류 18건이 남았다. 첫 오류가 공통 초기화 실패라 이후 뷰도 같은 지점에서 실패했다. [비교 옵션](../../real2sim_builder/src/real2sim_builder/agent_workspace.py#L1515) · [뷰별 예외 처리](../../real2sim_builder/src/real2sim_builder/validation.py#L647)
4. **초안을 보존하고 `PARTIAL_DRAFT`를 반환한다.** `required - rendered`가 비어 있지 않거나 비교 점수가 비면 `partial`이 참이 된다. 이번에는 두 조건을 모두 충족했다. `Missing Native observation views`와 `No comparable Native observation`은 이 결과를 요약한 메시지다. [비교 결과 집계](../../real2sim_builder/src/real2sim_builder/agent_workspace.py#L1527) · [부분 판정](../../real2sim_builder/src/real2sim_builder/agent_workspace.py#L1565) · [상태 반환](../../real2sim_builder/src/real2sim_builder/agent_workspace.py#L1642)

실제 `bound_draft.json`에 저장된 B-10 프로필과 URDF를 읽어 두 개의 새 Python 프로세스에서 순서만 바꿔 확인했다. GL 환경변수를 비운 뒤 **어댑터 → 렌더 설정** 순서로 실행하면 예외가 재현된다. **렌더 설정 → 어댑터** 순서에서는 동일한 `configure()` 검사를 통과한다. 당시에 어떤 환경변수가 달랐는지는 실행 로그에 남아 있지 않다. 재현 범위는 초기화 검사까지다.

## 3. Codex Preview는 왜 14/18이었나

`agent_workspace.py`의 `_runtime()`은 Preview 명령을 별도 프로세스로 구성하고, MuJoCo를 불러오기 전에 `MUJOCO_GL=egl`, `PYOPENGL_PLATFORM=egl`, `LIBGL_ALWAYS_SOFTWARE=1`을 전달한다. `trial_result()`는 동결된 입력을 작업용 Project에 복사해 비교한다. 이 실행의 Preview 결과는 **Side 7뷰, Wrist 7뷰**를 기록했다. [Preview 프로세스 설정](../../real2sim_builder/src/real2sim_builder/agent_workspace.py#L708) · [trial_result()](../../real2sim_builder/src/real2sim_builder/agent_workspace.py#L638)

추가로 빠진 뷰는 `capture_003`과 `capture_007`의 Side/Wrist 총 4개다. 이 행에는 구형 `capture_quality_not_static` 플래그가 남아 있다. `rechecked_blur_images()`는 원본 `capture_sessions`에 등록된 SHA와 매니페스트를 대조하고, 봉인된 측정 구간과 선명도 경고를 다시 확인한다. 원본 프로젝트에서는 4개 모두 재검사를 통과했다. `freeze_inputs()`는 뷰와 매니페스트 파일을 작업공간에 복사하지만, 작업용 `evidence.yaml`에 `capture_sessions`의 SHA 목록을 넣지 않는다. Preview에서는 이 대조 단계에서 4개 모두 빠졌다. 두 Project에 각각 같은 함수를 호출해 판정 차이를 확인했다. [매니페스트 복사](../../real2sim_builder/src/real2sim_builder/agent_workspace.py#L519) · [작업용 evidence 구성](../../real2sim_builder/src/real2sim_builder/agent_workspace.py#L543) · [SHA 대조](../../real2sim_builder/src/real2sim_builder/observations.py#L114) · [안정 구간과 선명도 판정](../../real2sim_builder/src/real2sim_builder/capture.py#L781)

## 4. 로그의 수치와 상태 읽기

| 로그 | 생성 위치와 의미 |
|---|---|
| `All 9 Side/Wrist pairs inspected`, `Side 1.97px`, `Wrist 17.87px`, `35.63px`, `320 steps` | Codex가 실험을 마친 뒤 제출한 `needs`에 적은 내용이다. Side·Wrist 정적 랜드마크 수치는 해당 실험의 적합 오차다. `35.63px`는 한 포즈씩 제외한 Wrist 작업면 테스트 오차다. 320스텝은 추정 물성으로 한 별도 MuJoCo 실험이다. [제출 메모 읽기](../../real2sim_builder/src/real2sim_builder/agent_workspace.py#L139) · [Codex WORKLOG](../../workbench_runs/scenes/colorblock-pickplace/scratch/agent/auto_001/workspace/work/WORKLOG.md#L20) |
| `Native 비교 영상 0 / 18개` | Builder가 비교에 필요한 18뷰 중 렌더링과 지표 계산까지 마친 뷰 수다. 이 실행에는 Builder가 계산한 정합 점수가 없다. [비교 집계](../../real2sim_builder/src/real2sim_builder/agent_workspace.py#L1527) |
| `MuJoCo Pose READY` | 구조가 유효한 초안에 대해 `run_scene_agent()`가 검토용 Export를 만들고, `native_profiles()`가 MuJoCo 실행 모델을 컴파일했다. 이 패키지의 준비 상태는 `loader=COMPILED`, `runtime=NOT_TESTED`, `physical_verified=false`다. [검토용 Export](../../real2sim_builder/src/real2sim_builder/automation.py#L237) · [준비 상태](../../real2sim_builder/src/real2sim_builder/registration.py#L65) |

## 5. 수정 지점

- **Builder 비교 실행 경계.** Builder가 MuJoCo를 처음 불러오기 전에 비교 모드에 맞춰 환경을 설정하거나, 설정을 완료한 비교 워커에서 관측 자세 재현부터 렌더까지 수행하도록 연결한다. 회귀 기준은 B-10을 유지한 채 측정 `q`로 Side/Wrist를 재현하고 비교 이미지와 지표를 생성하는 것이다.
- **Agent Preview 입력 경계.** Workspace로 넘기는 캡처에 한해 기존 안정성·시간·SHA 검사를 재현할 수 있는 근거를 동결한다. 원본과 Preview에서 동일 뷰의 적격 판정이 같고, 독립 평가에 예약된 관측은 계속 제외되는지 확인한다.

이 문서의 실행 근거는 저장된 `auto_001`의 산출물, 초기화 순서 재현, 두 Project에서의 뷰 적격 판정이다. 수정 지점은 후속 구현 대상으로 기록했다.
