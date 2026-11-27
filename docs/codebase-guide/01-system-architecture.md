# 01. 시스템 구조와 저장 위치

## 패키지 세 개가 하나의 Scene을 공유한다

`real2sim_builder`는 장면을 편집·검증·내보내는 생산자다. `scene_contract`는 장면 ID, 좌표, 파일 경로와 SHA를 검사하는 공유 계약이다. `robot_learning_workbench`는 Qt 화면, 장치와 세션, 엔진 실행, Dataset과 정책 학습을 소유한다. 예를 들어 패키지가 이동해도 Workbench는 `scene_contract`를 통해 같은 Scene과 구성 파일인지 확인할 수 있다. [Builder CLI](../../real2sim_builder/src/real2sim_builder/cli.py#L8) · [공유 Package Reader](../../scene_contract/src/scene_contract/package.py#L518) · [Workbench CLI](../../robot_learning_workbench/src/robot_learning_workbench/cli.py#L20)

```mermaid
flowchart LR
    UI["Qt · Scene Prepare / Real-Sim"] --> B["Builder · Project / Candidate"]
    UI --> W["Workbench · Capture / Native Session"]
    B --> A["Codex CLI · Scene과 수정안 제안"]
    A --> B
    B --> BL["Blender · Visual과 Collision 제작"]
    BL --> B
    B --> P["scene_contract · 불변 Native Package"]
    W --> P
    P --> W
    W --> C["봉인 Capture · Real RGB / q / Pair"]
    C --> B
    W --> R["Workspace Pipeline · 시연 / Dataset / 학습 / 평가"]
```

## 실행 진입점과 프로세스 경계

| 진입점 | 다음 호출과 소유권 |
|---|---|
| `run_workbench_ui.sh` | Qt용 Python과 Backend용 Python, Workspace 위치를 설정한다. `ui.app.main()`이 창과 탭을 만든다. [실행 스크립트](../../run_workbench_ui.sh) · [Qt Window](../../robot_learning_workbench/src/robot_learning_workbench/ui/app.py#L13) |
| 짧은 저장·조회·설정 버튼 | Workbench의 `BackendJob`과 작업별 Python 핸들러를 거친다. Qt는 결과를 받아 화면에 표시한다. [BackendJob](../../robot_learning_workbench/src/robot_learning_workbench/ui/jobs.py#L9) · [세션 작업](../../robot_learning_workbench/src/robot_learning_workbench/ui/session_operations.py#L125) |
| Scene 만들기와 Real/Sim 정밀 정합 | `ReconstructionDialog.start_cli()`가 별도 Builder 프로세스에서 `reconstruct` 또는 `refit-pairs`를 실행한다. Builder가 자신의 Codex·Blender Child를 관리한다. [QProcess 진입점](../../real2sim_builder/src/real2sim_builder/ui_reconstruction.py#L457) · [공통 Agent 실행기](../../real2sim_builder/src/real2sim_builder/automation.py#L208) |
| 실시간 Real/Sim과 Workspace 작업 | Workbench 세션의 Render Worker와 R03 작업 Worker를 사용한다. 세션·엔진·학습별 실행 함수와 종료 상태를 구분한다. [렌더 Worker](../../robot_learning_workbench/src/robot_learning_workbench/robot/render_worker.py#L9) · [R03 시작](../../robot_learning_workbench/src/robot_learning_workbench/run.py#L171) · [작업 분기](../../robot_learning_workbench/src/robot_learning_workbench/run.py#L448) |

**같은 화면처럼 보여도 디버깅 위치가 다르다.** 버튼 슬롯의 중단점은 Qt에서, `apply_scene_plan()` 중단점은 Builder Child에서, 엔진 Joint 상태 확인은 Sim Worker에서 관측해야 한다.

## Project를 열었을 때 보이는 파일

아래는 실제 코드에 존재하는 경로를 조합한 예다. 입력 종류·실행 단계에 따라 일부 파일은 나중에 생긴다.

```text
<workspace>/
  robot_rigs/<rig>/rig.yaml                 # 선택 가능한 공용 Rig
  object_assets/<asset>/<version>/          # 게시한 공용 자산
  scenes/<project>/
    project.yaml                            # Project ID와 등록된 Revision
    input/
      evidence.yaml                        # 역할·경로·SHA·관측 기록
      scene_photos/                        # 장면 사진
      model_references/                    # 물체 외관 참고
      captures/<session>/<capture>/         # 원본 RGB, q, 시각, 봉인·파생 Pair
      object_assets/<asset>/<version>/      # Project에서 등록한 자산
    configuration/                         # 등록된 Native 실행 설정
    working/
      current_scene.yaml                     # 채택한 작업 Scene이 있을 때
      state.json                            # 진행·정지·오류 표시의 원천
    scratch/agent/<candidate>/
      candidate.json                        # 초안 ID, 상태, 출발 Revision
      candidate_scene.yaml                  # 편집 중인 Scene
      modeling/codex/request_NNN/           # 응답 원본·요청·상태
      fitting/                             # 비교 렌더·후보 기록
      evidence/                            # 제작 기록 UI에서 열 자료
      exports/                             # Candidate의 Review Package
    exports/                               # Project 수준으로 내보낸 패키지
```

폴더의 표시 이름은 탐색을 돕는다. Project는 생성한 ID를 쓰고, Source Revision은 Scene ID·Revision·Manifest SHA로 식별한다. Candidate는 시작 Scene과 입력 서명을 기록하고 편집 권한 및 보호 필드를 검사한다. 현재 작업 Scene으로 채택하는 `promote()`와 Review Package를 만들고 엔진 프로필을 등록하는 일은 별도다. [Project.create](../../real2sim_builder/src/real2sim_builder/project.py#L94) · [Project.signature](../../real2sim_builder/src/real2sim_builder/project.py#L162) · [Candidate.create](../../real2sim_builder/src/real2sim_builder/candidate.py#L89) · [Candidate.promote](../../real2sim_builder/src/real2sim_builder/candidate.py#L355)

### 파일을 여러 곳에서 볼 수 있는 경우

Rig의 원본 선택 위치는 Workspace `robot_rigs/`다. Capture는 검증 가능한 URDF 의존 파일 묶음을 `share_model()`로 만들어 Manifest에 경로와 SHA를 넣는다. Export도 이식성을 위해 의존 파일을 패키지 안에 닫는다. [Rig 선택](../../robot_learning_workbench/src/robot_learning_workbench/scene_preparation.py#L20) · [Capture 봉인](../../robot_learning_workbench/src/robot_learning_workbench/robot/snapshots.py#L284) · [Export 게시](../../real2sim_builder/src/real2sim_builder/export.py#L308)
