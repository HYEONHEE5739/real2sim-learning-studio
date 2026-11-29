# 02. Scene Prepare에서 Codex 제작과 Real/Sim 정합까지

## Scene Prepare에서 새 장면 만들기

1. **Scene 자료 저장.** `SceneInputs`의 저장 요청은 Workbench Backend의 `scene_preparation.save_inputs()`로 이어진다. 사진 원본을 역할별로 등록하고, Memo와 선택한 Robot Rig를 저장한다. Scene Photo는 다각도 형상·배치 자료이며 Model Reference는 별도 외관 근거다. Rig를 고르면 기존 로봇과 마운트를 사용할 수 있다. [입력 UI](../../robot_learning_workbench/src/robot_learning_workbench/ui/scene_inputs.py#L14) · [save_inputs](../../robot_learning_workbench/src/robot_learning_workbench/scene_preparation.py#L79)
2. **Scene 만들기 → 새로 생성.** `open_reconstruction()`이 `ReconstructionDialog`를 열고, `start_cli()`는 새 `auto_NNN` Candidate 이름으로 Builder CLI의 `reconstruct`를 호출한다. `automation.reconstruct()`가 설정을 확정하고 `run_scene_agent()`를 시작한다. 새 작업의 `agent_workspace._setup()`은 읽을 수 있는 RGB와 봉인된 관측을 구분한다. 사진은 형상 자료로 동결하고, 한 배치의 적격 Side/Wrist Capture 전체를 각 q에서 배치 비교에 사용한다. 휴대폰 시점은 별도 가상 Camera로 형상을 검토할 수 있다. [열기](../../robot_learning_workbench/src/robot_learning_workbench/ui/scene_inputs.py#L43) · [CLI 시작](../../real2sim_builder/src/real2sim_builder/ui_reconstruction.py#L457) · [reconstruct](../../real2sim_builder/src/real2sim_builder/automation.py#L171) · [입력 Reader](../../real2sim_builder/src/real2sim_builder/observations.py#L38)
3. **입력 동결.** `run_workspace()`가 사진, 원문 Memo, Scene·Rig와 Asset Version을 작업 폴더의 읽기 전용 `inputs/`에 둔다. 정밀 정합에서는 비교 전용 Capture를 그 폴더에 복사하지 않는다. [입력과 실행 코드](../../real2sim_builder/src/real2sim_builder/agent_workspace.py)
4. **제작과 실험.** Codex는 일반 Python이나 Blender 스크립트를 작성·실행하고 이미지 파일을 열어 결과를 확인한다. 예를 들어 여러 사진에서 특징점을 고른 뒤 SciPy로 재투영 오차를 줄이고, 두 카메라의 렌더를 만들어 비교할 수 있다. 기존 라이브러리에서 정확한 버전을 읽거나 자체 USDA를 만들 수 있다. [Agent 실행 지침](../../real2sim_builder/agent/WORKSPACE.md)
5. **검증과 저장.** `submission.json`의 공통 Scene과 자산 입력을 `compile_scene()`이 검증한다. Builder가 측정·Link/Optical Frame·자산 의존·충돌 검사와 Native 재렌더를 담당한다. 검토에서 악화된 관측을 발견하면 피드백과 비교 증거를 남겨 수정안을 받는다. 초기 제작에서는 첫 구조적 초안을 비교 전에 Candidate에 저장한다. 각 수정안은 별도 파일로 남고, 비교 가능한 기존 결과의 채택에는 관측별 비악화 검사를 적용한다. 사진 한 장만 있어도 저장할 수 있다. 미승인 Review Export는 Package 요건과 모드별 준비 상태를 따로 검사한다. 독립 평가 Capture는 정합과 채택 양쪽에서 제외한다. 원본과 비교용 관측은 Builder가 소유한다. [Scene 합성과 Native 검증](../../real2sim_builder/src/real2sim_builder/agent_workspace.py) · [게시](../../real2sim_builder/src/real2sim_builder/automation.py#L208)

## Agent 작업 폴더 읽기

| 파일 | 실제 내용 |
|---|---|
| `workspace/work/inputs/scene.json` | 시작 Scene의 미터·좌표·기구학·기존 자산 참조 |
| `workspace/work/inputs/context.json` | Memo, 작업 대상 배치와 관측, 렌더 옵션 |
| `workspace/work/inputs/library.json` | Asset ID·버전과 Manifest 경로 |
| `workspace/work/experiments/<label>/` | Agent가 만든 Native Render와 평가 자료 |
| `workspace/work/submission.json` | 최종 Scene 제안과 기존 Library 또는 새 USDA의 연결 |
| `workspace/run.json`, `workspace/attempts/<attempt>/` | 입력·결과 SHA, 제한 시간, 명령 종결·토큰 사용량 및 마지막 응답 |
| `fitting/final/`, `exports/` | Builder가 실제로 검증한 비교 이미지 및 게시된 Package |

현재 Scene 제작과 Real/Sim 정합은 모두 동결 입력과 `submission.json`을 사용하는 `codex-workspace/1`로 실행한다. 이전 엔진의 Candidate는 결과를 열람할 수 있고, 새로운 실행은 새 Candidate에서 시작한다.

## Real/Sim에서 찍고 정밀 정합하기

```mermaid
sequenceDiagram
    participant U as 사용자
    participant W as Workbench 세션
    participant M as Native Pose Worker
    participant B as Builder
    participant A as Codex Agent
    U->>W: 등록 Scene 선택 · Capture
    W->>W: 원본 RGB와 Follower q 봉인
    W->>M: 같은 Source Revision과 측정 q
    M-->>W: Sim RGB · 적용 관절 상태
    W->>W: 파생 Pair 게시 · Evidence 등록
    U->>B: Pair 선택 · 초기 정합 또는 정밀 정합
    B->>A: 고정 Source와 정합용 RGB·q·K·Pose
    A->>A: 코드 실행 · Native 재렌더 · 비교
    A-->>B: Scene 및 자산 제출
    B->>B: 보호 규칙 · 관측별 비교 · 체크포인트 및 Review 게시
```

1. **장면 선택과 연결.** 목록은 등록된 Pose 프로필을 읽는다. `RealSimSession.connect()`가 장면 identity·실행 설정을 확인하고 Pose 렌더 Worker를 준비한다. 측정 q는 실물 Follower에서 오고, Sim은 그 q에 맞춰 같은 로봇을 렌더한다. 장치 연결과 Teleop은 Workbench의 사용자 조작 경로에서만 시작한다. [실행 목록](../../robot_learning_workbench/src/robot_learning_workbench/ui/session_operations.py#L72) · [RealSimSession](../../robot_learning_workbench/src/robot_learning_workbench/robot/real_sim.py#L15) · [PoseRenderer](../../robot_learning_workbench/src/robot_learning_workbench/robot/pose_render.py#L6)
2. **Capture 저장.** `CaptureQueue`가 관측을 보관하고 `SnapshotStore.prepare()`가 RGB·q·시간·Rig/Mapping 정보를 임시 경로에 봉인한다. `finish()`는 실제 Sim 결과가 도착하면 별도의 Pair를 연결하고 번호 경로에 게시해 Evidence에 등록한다. 원본 저장, Pair 완료, 등록은 별도 상태다. 비교 이미지 진단은 필요할 때 파생할 수 있다. [큐](../../robot_learning_workbench/src/robot_learning_workbench/robot/snapshots.py#L77) · [봉인](../../robot_learning_workbench/src/robot_learning_workbench/robot/snapshots.py#L284) · [게시](../../robot_learning_workbench/src/robot_learning_workbench/robot/snapshots.py#L322) · [Pair 비교](../../robot_learning_workbench/src/robot_learning_workbench/robot/pairs.py#L57)
3. **정합 자료 선택.** Real/Sim의 **촬영 자료로 Scene 재정합**은 현재 실행 Revision과 연결된 Pair를 사용한다. **저장한 Scene으로 정밀 정합**은 저장된 배치와 같은 배치의 Capture에서 시작한다. 두 경로는 공통 `refit-pairs`로 들어가 Source Revision, layout, Rig/Mapping, Capture 무결성, 실제 q를 확인한다. **별도 비교**와 **기존 결과 비교**로 지정한 뷰는 후보 악화 검사에 사용한다. 독립 평가는 제작·정합·채택에 쓰지 않은 관측으로 한다. [Real/Sim UI 연결](../../robot_learning_workbench/src/robot_learning_workbench/ui/real_sim_page.py#L65) · [자료 선택](../../real2sim_builder/src/real2sim_builder/ui_reconstruction.py#L41) · [refit_pairs](../../real2sim_builder/src/real2sim_builder/automation.py#L1209)
4. **같은 관측에서 후보 재비교.** Agent는 자체 코드를 실행해 Object Pose, Camera 또는 수정 자산을 제출한다. Builder는 시작과 제출 Scene을 같은 q와 이미지 ID에서 렌더한다. 바인딩된 Object 특징점과 마스크가 있으면 개별 점수를 사용한다. 부족하면 전체 RGB·윤곽 점수를 시각적 비교에 사용한다. 비교용 뷰가 누락되거나 악화되면 자동 채택을 중단한다. [점수와 비교](../../real2sim_builder/src/real2sim_builder/automation.py#L15) · [실제 비교 렌더](../../real2sim_builder/src/real2sim_builder/validation.py#L559)

### Capture 원본과 파생 파일 읽기

| 파일 | 실제로 담긴 자료 |
|---|---|
| `side.png`, `wrist.png`, `state.json` | 실제 Camera RGB와 Snapshot의 측정 상태 |
| `metadata.json`, `capture_manifest.yaml`, `COMPLETE` | 이미지별 시각·해상도·연결 q, 원본 파일의 SHA, Capture의 Mapping 및 Rig, 봉인 여부 |
| `sim_side.png`, `sim_wrist.png`, `pair.json`, `pair-manifest.json` | 해당 Source의 Sim 영상과 적용 상태, 비교 수치, 원본 Metadata SHA를 참조하는 파생 결과 |

이미지별 q는 Follower 피드백 이력에서 이미지 시각에 맞춰 계산한다. Pair의 대표 `measured_q_rad`와 이미지별 q는 확인할 목적이 다르다. 예를 들어 그리퍼가 움직이는 중에는 두 카메라의 시간 차이를 확인하고, 원본이 가진 정보만으로 품질을 판단한다. [관측 시각과 q 구성](../../robot_learning_workbench/src/robot_learning_workbench/robot/capture.py#L213) · [렌더 결과와 Pair 연결](../../robot_learning_workbench/src/robot_learning_workbench/robot/pairs.py#L9)

## Codex 계정, 중단과 재개

- 작업 창의 로그인·계정 전환·모델/추론 강도 선택은 설치된 Codex CLI와 공식 App Server를 사용한다. 실행 Home은 `REAL2SIM_CODEX_HOME`으로 정하며 기본은 `~/.local/share/real2sim-builder/codex`다. 사용량은 계정 조회 결과다. 진행 화면의 전체·현재 단계 경과 시간, Codex 호출 수, 모델링 수와 오류는 Builder의 작업 상태를 읽는다. [계정 화면](../../real2sim_builder/src/real2sim_builder/ui_reconstruction.py#L340) · [진행 화면](../../real2sim_builder/src/real2sim_builder/ui_reconstruction.py#L471) · [App Server 조회](../../real2sim_builder/src/real2sim_builder/codex_cli.py#L274)
- **중단**은 Project 제어 파일에 요청한다. `Project.checkpoint()`와 실행기의 종료 처리로 소유 Child를 정리하고, 완료된 작업·보호된 최선 후보·실패 기록을 남긴다. **이어서 실행**은 선택한 열린 Agent Candidate의 검증 가능한 결과를 재사용한다. 새 프로세스가 Candidate에 보관된 ID로 Codex 대화를 재개한다. 로컬 대화 기록이 없어지거나 실패하면 파일 복구를 적용할 수 있다. [Codex 세션 수명주기](../reviews/agent-codex-session-resume.md) 입력·Guide·Source가 달라졌다면 재사용 범위가 바뀐다. [중단 버튼](../../real2sim_builder/src/real2sim_builder/ui_reconstruction.py#L462) · [Checkpoint](../../real2sim_builder/src/real2sim_builder/project.py#L189) · [Codex Child 실행](../../real2sim_builder/src/real2sim_builder/codex_cli.py#L116)
- 동일 Candidate는 종전 시도 수와 실험 파일을 이어받는다. 고정된 턴 수나 제작 시간 한도 없이 검증에 따라 새 턴을 시작한다. 사용량 소진, Stop, 실행 오류가 발생하면 작업 로그와 파일을 같은 Candidate에 보존한다. 검증된 체크포인트가 있으면 서버 호출 없이 게시를 재개한다. [작업과 복구](../../real2sim_builder/src/real2sim_builder/agent_workspace.py)
