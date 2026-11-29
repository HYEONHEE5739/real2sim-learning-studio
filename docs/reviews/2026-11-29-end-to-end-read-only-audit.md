# Real2Sim Studio 새 Scene 실행 사전 감사

2026-11-29 KST · `feat/agent-real2sim` · `ff651a1bf929e887b287b90721f747893c605a2b`

## 결론

**11월 30일에 새 Scene 초안 제작은 시작할 수 있다. 현재 설정으로 첫 Export부터 실물 Real Evaluation까지 한 번에 연결할 수는 없다.** 첫 Package의 Follower 매핑과 초기 q는 채택된 Capture에 달려 있다. 해당 조건을 충족해도 Source의 Leader 바인딩, 현재 카메라 장착 리그의 Physics 입력, Real Evaluation의 Follower Calibration 선택은 각각 별도의 차단 조건이다. Workspace Real Evaluation의 최종 동작은 실물 관측·정책 추론·명령 미리보기까지다.

| 구간 | 판정 | 확인 내용 |
|---|---|---|
| Scene Prepare | 시작 가능 | 실제 장치·리그·B-10 파일을 읽기 검증했다. Qt에서 자동 저장·재로드·장치 복원·촬영 기록 삭제를 확인했다. |
| Scene 만들기 | 초안 가능 · 신규 온라인 실행 미검증 | 휴대폰 이미지로 구조 초안을 저장한다. 새 온라인 응답·신규 Blender 형상 제작은 이번에 실행하지 않았다. |
| 첫 Export → Real/Sim | 조건부 · 기존 활성 Review Package는 차단 | 등록된 Pose 프로필이 있어야 한다. 현재 활성 영역에서 해당 조건을 충족한 Package는 없었다. |
| Source → Annotation → Mimic → Dataset → Train → Sim Eval | 현재 첫 Export와 리그 기준 차단 | Source가 Physics와 Leader 매핑을 요구한다. 이후는 단계마다 Recipe 및 이전 산출물을 선택한다. |
| Real Evaluation | 현재 장치 파일로 Prepare 차단 | Follower 관측 Calibration ID가 없다. 연결이 준비되면 정책 추론과 명령 미리보기까지 가능하다. |
| Precision Calibration | 독립된 단계 · 합성 검증 | 엔코더 프로필을 만들고 구성에 적용한다. 필요한 경우 Capture 전에 수행하며 기존 B-10과 Package의 승인 상태는 따로 관리된다. |

## 아키텍처와 데이터 흐름

| 계층 | 책임과 의존성 |
|---|---|
| `scene_contract` | Package 상대경로·Manifest·Scene identity, 좌표·Calibration 관계와 Object 멤버십의 공유 계약이다. 엔진·Qt 없이 검증한다. [Package 로더](../../scene_contract/src/scene_contract/package.py#L518) · [Calibration 관계](../../scene_contract/src/scene_contract/package.py#L231) · [Object 멤버십](../../scene_contract/src/scene_contract/objects.py#L9) |
| `real2sim_builder` | Project/Evidence, Candidate, Object Library, Codex 입력 동결·제출 검증, Native Export를 소유한다. Codex가 형상·배치 실험을 하고 Builder가 Scene·관측·불변 Package를 검증한다. 첫 초안을 관측 결합·렌더 전에 저장한다. [입력 동결](../../real2sim_builder/src/real2sim_builder/agent_workspace.py#L997) · [첫 초안](../../real2sim_builder/src/real2sim_builder/agent_workspace.py#L1186) · [Review Export](../../real2sim_builder/src/real2sim_builder/automation.py#L247) |
| `robot_learning_workbench` | Qt UI, 장치·Capture, Recipe·R03 Worker, MuJoCo/Isaac 실행, 데이터셋, 학습·평가를 맡는다. Real/Sim은 등록된 Pose를 쓰고 Source·Annotation·DataGen·Sim Eval은 Physics 설정 또는 기록된 Physics 구성을 소비한다. [Real/Sim 준비](../../robot_learning_workbench/src/robot_learning_workbench/ui/session_operations.py#L131) · [Source 준비](../../robot_learning_workbench/src/robot_learning_workbench/scene_preparation.py#L173) · [Worker 분배](../../robot_learning_workbench/src/robot_learning_workbench/run.py#L451) |

```mermaid
flowchart LR
    D["SDK · Precision · B-10"] --> P["Scene Prepare · Capture"]
    R["공용 Rig · URDF · Mount/FK"] --> A["Codex Workspace · Candidate"]
    P --> A
    A --> E["Manifest로 고정한 Scene Package"]
    E --> RS["Real/Sim · Native Pose"]
    RS -->|봉인 Pair와 원본 q| A
    E -->|Native Physics| S["Source Demo · Leader"]
    S --> AN["Annotation"]
    AN --> M["Mimic / DataGen"]
    M --> L["Data Curation · 공식 LeRobot 변환"]
    L --> T["Train · Checkpoint"]
    E --> SE["Sim Eval"]
    E --> RE["Real Eval · 관측과 추론"]
    T --> SE
    T --> RE
    C["Precision Calibration"] --> D
    D --> RE
```

Workspace는 단계별로 Recipe를 저장하고 Dataset·Scene Revision·Task·Checkpoint를 선택한다. Native Episode를 Train에 직접 넣으면 Prepare가 공식 LeRobot 변환을 요구한다. Scene에서 Task를 자동으로 채우려면 Package에 `reconstruction_configuration`이 있고 해당 의도가 등록 함수로 연결돼야 한다. 현재 자동 번역기는 pick/place에 한정되고, 새 Agent 제출에서 workflow 설정은 Builder 소유다. 새 장면의 Memo만으로 학습용 Task·Episode 수집·성공 조건까지 자동 구성된다고 볼 수 없다. [Dataset과 Scene 연결](../../robot_learning_workbench/src/robot_learning_workbench/ui/pipeline_inputs.py#L34) · [Materialization 요구](../../robot_learning_workbench/src/robot_learning_workbench/recipe.py#L417) · [Task 매핑](../../robot_learning_workbench/src/robot_learning_workbench/tasks/scene.py#L5) · [Builder 소유 필드](../../real2sim_builder/src/real2sim_builder/agent_workspace.py#L116) · [Trainer 설정](../../robot_learning_workbench/src/robot_learning_workbench/learning/train.py#L12)

### 실제 로컬 입력 상태

- `so-101-device`는 현재 복원 대상으로 확인됐다. `capture.yaml`이 참조하는 Follower·Leader SDK 설정, 두 Precision 파일, 카메라 설정, 두 모델 경로가 존재한다. 실제 Follower Precision 위치는 `inputs.calibration_profile`이 결정한다. Side/Wrist 설정은 각각 640×480·30 FPS로 파싱됐다. Follower와 Leader의 로컬 장치 JSON에는 모두 `calibration_id`가 없다.
- `SO-101 Wrist Cam`의 리그와 고정 장착 FK를 읽기 검증했다. Device URDF는 리그의 기준 원본 SHA와 일치한다. 승인된 B-10은 현재 Precision 매핑으로 기준 URDF와 장착 URDF 모두에서 어댑터 검사를 통과했다. 이 결과는 현재 형상 리그와 B-10의 호환성을 입증하며 새 Export에 포함됐는지는 별도 판정이다.
- `colorblock-pickplace`에는 사진 5장, 장치·Rig 설정이 있고 Capture와 실행 Package는 0건이다. `scene-pickplace-colorblock`에는 저장 Capture 26건이 있다. 등록된 `auto_005` Review Package 한 건에서 Follower/Leader 매핑과 B-10 파일이 없고 두 엔진의 Pose/Physics 모두 차단 상태임을 확인했다. 이 수치는 기존 Package에 해당한다.
- Qt·Builder·MuJoCo·IsaacLab·LeRobot 모듈 검색과 설정된 Blender·USD 관련 로컬 경로 존재를 확인했다. 온라인 Codex 로그인/새 응답, Blender 렌더, PhysX 실행, USB 연결은 이번 확인에 포함하지 않았다.

### 첫 Package의 매핑과 B-10

| 데이터 | 출판 조건 | 소비 경로 |
|---|---|---|
| Follower measured-q | 채택된 봉인 Capture에서 `robot_model.mapping`을 만든다. 원본과 Scene URDF가 같은 경우 SHA를 확인한다. 검증된 고정 카메라 파생 Rig면 선택된 관측의 원본 URDF를 함께 복사하고 파생 모델용 매핑을 생성한다. Package 내 자동 발행 ID는 `follower_mapping`이다. [Capture 바인딩](../../real2sim_builder/src/real2sim_builder/automation.py#L932) · [파생 Rig Export](../../real2sim_builder/src/real2sim_builder/automation.py#L292) · [매핑 출판](../../real2sim_builder/src/real2sim_builder/export.py#L421) | Native Pose·Physics 준비, Source의 B-10 검증, Real Evaluation의 Follower 관측. |
| B-10 | 새 Agent 작업이 Project의 장치·Precision·Gravity identity를 검증하고 Candidate의 `reconstruction_state.device_joint_calibration`에 동결한다. 독립 파일로 Package Manifest에 포함된다. 불일치하면 작업 입력에 이유를 남긴다. B-10은 관절 보정값이며 Follower 매핑과 초기 q는 별도로 필요하다. [프로필 동결](../../real2sim_builder/src/real2sim_builder/agent_workspace.py#L934) · [Package 저장](../../real2sim_builder/src/real2sim_builder/export.py#L457) | Real/Sim은 장치 파일 우선, Source·Real Eval은 Package 우선. Source는 Leader 모델 rad를 정변환하고, Real Eval은 관측 정변환과 출력 역변환 미리보기를 제공한다. |
| Leader | 장치 Capture Recipe에는 `leader_calibration_profile`이 있다. 자동 Agent Export는 이를 Package에 넘기지 않는다. [Agent 호출](../../real2sim_builder/src/real2sim_builder/automation.py#L269) · [Source 입력](../../robot_learning_workbench/src/robot_learning_workbench/scene_preparation.py#L193) | Scene Prepare와 Real/Sim은 로컬 Leader를 구성할 수 있다. Live Source는 Package의 Leader 관측 매핑을 요구한다. |

## P0 · 새 Scene 실행을 막는 조건

### P0-1 · 사진만으로 만든 첫 Package의 Follower 매핑과 초기 q가 비어 있을 수 있음

**원인과 증거** · Rig와 B-10을 선택해도 Follower 매핑은 적격 봉인 Capture에서 생산한다. 파생 Rig에서는 `agent_export_inputs()`가 `view_registrations`에 들어간 관측으로 원본 URDF와 초기 q를 얻는다. Capture를 확보했어도 카메라 결합이 실패하면 그 관측을 Export가 이용할 수 없다. 기존 로컬 Review Package에서 `One manifest-bound Follower measured-q Mapping is required`를 확인했다. [Capture 선택](../../real2sim_builder/src/real2sim_builder/agent_workspace.py#L840) · [관측 결합](../../real2sim_builder/src/real2sim_builder/agent_workspace.py#L264) · [Export 입력](../../real2sim_builder/src/real2sim_builder/automation.py#L292) · [Native 준비 판정](../../real2sim_builder/src/real2sim_builder/registration.py#L18)

**권장 수정** · 초안 저장 가능 여부와 실행 Package 준비를 분리해 표시한다. 실제 장치 Precision, 봉인 q, Rig, 카메라 바인딩을 Export 전에 대조하고 선택된 입력을 증거로 남긴다. 자료가 부족해도 초안 저장은 유지한다.

### P0-2 · 첫 Agent Export의 Leader 매핑이 Live Source Prepare와 연결되지 않음

**원인과 증거** · `source_inputs()`는 Leader JSON만 넘긴다. `create_leader()`는 Package에서 Leader 역할의 `device_observation` 매핑을 찾는다. 자동 Export는 Follower만 발행한다. 현재 장치 JSON과 Package를 사용한 읽기 전용 호출에서 `Source needs one Scene-bound Leader device_observation mapping`을 확인했다. 새 Package에서 Physics가 준비돼도 별도의 Leader 바인딩이 필요하다. B-10을 꺼도 동일하다. [Source 입력](../../robot_learning_workbench/src/robot_learning_workbench/scene_preparation.py#L193) · [Prepare](../../robot_learning_workbench/src/robot_learning_workbench/ui/operations.py#L94) · [Leader 검증](../../robot_learning_workbench/src/robot_learning_workbench/robot/configuration.py#L52)

**권장 수정** · Source가 선택된 장치의 별도 Leader Precision을 SHA로 고정하고, Package 실행 모델의 축·부호·좌표 계약과 대조하는 연결을 우선 검토한다. 두 역할을 모두 Package에 담는 방식을 택한다면 생산자와 검증기도 함께 수정해야 한다. 현재 Export는 encoder 레코드가 하나라도 있으면 Follower 자동 생성을 건너뛰고, Native 준비 검사는 역할과 무관하게 관측 레코드가 정확히 한 건이어야 한다. 공유 Schema도 같은 적용 문맥의 중복을 검사한다. Leader 읽기와 Follower 명령 권한은 분리된 상태로 유지한다. [Encoder 자동 생성](../../real2sim_builder/src/real2sim_builder/export.py#L421) · [관측 개수 검사](../../real2sim_builder/src/real2sim_builder/registration.py#L20) · [공유 Schema 중복 검사](../../scene_contract/src/scene_contract/package.py#L360)

### P0-3 · 현재 장착 리그의 Physics 관성과 Isaac Articulation 연결이 부족함

**원인과 증거** · 로컬 리그의 `wrist_camera_mount_link`는 Visual/Collision을 갖고 inertial이 없다. MuJoCo URDF 로더는 고정 부품을 Pose에서 허용하며 Physics에서는 질량·관성 텐서를 요구한다. 자동 Agent Export는 별도 실행 MJCF와 Isaac Articulation USD를 연결하는 인자를 전달하지 않는다. `scene.usda`가 파싱되더라도 Isaac Pose/Physics의 로봇 Articulation 요건은 계속 적용된다. Task 물체의 mass/friction·Collision도 Physics 준비 조건이다. [URDF 관성 검사](../../robot_learning_workbench/src/robot_learning_workbench/engines/mujoco/model.py#L80) · [Agent Export 인자](../../real2sim_builder/src/real2sim_builder/automation.py#L279) · [Isaac Articulation 검사](../../robot_learning_workbench/src/robot_learning_workbench/engines/isaac/env_cfg.py#L335) · [Physics 준비 판정](../../real2sim_builder/src/real2sim_builder/registration.py#L53)

**권장 수정** · 질량·관성·Collision·동일 FK를 검증한 파생 실행 리그를 만들고 엔진별 바인딩을 전달한다. 동역학 변경 후 B-10의 Gravity identity를 재검증한다. MuJoCo 접촉과 Isaac PhysX를 각각 별도 Fixture에서 확인한다.

### P0-4 · 왜곡 Camera를 쓰면 Real/Sim Pose에서 열려도 Physics가 차단됨

**원인과 재현** · Native Pose는 투영 어댑터를 쓰지만 Physics 준비는 같은 어댑터 없이 모델을 구성한다. 현재 MuJoCo와 Isaac 로더는 이 경계에서 0이 아닌 왜곡을 거부한다. 합성 왜곡 Package의 **MuJoCo Pose READY / Physics BLOCKED**를 집중 테스트로 재현했다. [Export의 원본/비교 투영](../../real2sim_builder/src/real2sim_builder/export.py#L398) · [Pose와 Physics 옵션](../../real2sim_builder/src/real2sim_builder/registration.py#L64) · [MuJoCo 검사](../../robot_learning_workbench/src/robot_learning_workbench/engines/mujoco/model.py#L340) · [Isaac 검사](../../robot_learning_workbench/src/robot_learning_workbench/engines/isaac/env_cfg.py#L356)

**권장 수정** · 학습용 실행 Camera에 Manifest로 고정된 무왜곡 격자와 `newCameraMatrix`를 쓰고 실물 Policy 입력도 같은 전처리를 적용한다. 원본 보정·이미지는 출처로 보존한다.

### P0-5 · Real Evaluation의 Follower 관측 ID가 자동 연결되지 않음

**원인과 증거** · Real Eval UI는 Scene·장치·Precision·Camera를 별도로 선택한다. `open_inputs()`는 `device_profile.calibration_id`를 요구한다. 현 로컬 장치 파일로 연결 없이 호출해 `Explicit observation Calibration ID required`를 확인했다. 이 ID를 연결해도 학습 Checkpoint의 Scene identity 및 Calibration SHA가 평가 입력과 정확히 일치해야 한다. 학습 뒤 정합 Revision을 바꾸면 호환성을 다시 검사해야 한다. [UI 입력](../../robot_learning_workbench/src/robot_learning_workbench/ui/pipeline_settings.py#L16) · [Prepare](../../robot_learning_workbench/src/robot_learning_workbench/ui/operations.py#L70) · [관측 매핑](../../robot_learning_workbench/src/robot_learning_workbench/robot/live.py#L31) · [Policy 계약](../../robot_learning_workbench/src/robot_learning_workbench/learning/policy.py#L272)

**권장 수정** · 선택한 Scene과 장치에서 역할·단계·Precision identity·모델 지문을 만족하는 Follower 매핑을 고정하고 Prepare에서 검증한다. UI에 원본 q·정변환 정책 입력·역변환 명령 미리보기의 관계와 읽기 전용 실행 범위를 표시한다. [실행과 보고](../../robot_learning_workbench/src/robot_learning_workbench/robot/live.py#L106)

## P1 · 정합 정확도와 운영 안정성

| 이슈 | 원인과 영향 | 권장 수정 |
|---|---|---|
| **P1-1 · B-10 선택 우선순위가 화면마다 다름** | Real/Sim은 선택 장치 우선, Source·Real Eval은 Package 우선이다. Package에 파일이 없으면 Pipeline은 다른 장치를 골라도 `devices/so-101-device`를 탐색한다. 서로 다른 프로필이나 업데이트 시점에서 동일 q에 다른 보정이 적용될 수 있다. [Real/Sim 선택](../../robot_learning_workbench/src/robot_learning_workbench/ui/session_operations.py#L156) · [Pipeline 선택](../../robot_learning_workbench/src/robot_learning_workbench/robot/effective_profile.py#L20) | 프로필 선택 규칙을 공유하고 UI·Recipe·Capture에 선택 출처와 SHA를 고정한다. |
| **P1-2 · Pair와 Policy가 다른 이미지 격자 사용 가능** | Pair는 `newCameraMatrix`로 비교하지만 Real Eval은 원래 `packet['rgb']`를 Policy에 전달한다. Policy 계약은 색·FPS·해상도는 비교하되 K·왜곡·Crop identity를 비교하지 않는다. [Pair 파생 이미지](../../robot_learning_workbench/src/robot_learning_workbench/robot/pairs.py#L34) · [실물 입력](../../robot_learning_workbench/src/robot_learning_workbench/robot/live.py#L106) · [Policy 카메라 계약](../../robot_learning_workbench/src/robot_learning_workbench/learning/policy.py#L279) | Dataset·Checkpoint·실물 입력까지 센서와 전처리 identity를 연결하고 대응 영상으로 확인한다. |
| **P1-3 · 보정 토글 표시가 현재 렌더보다 앞설 수 있음** | 토글은 송신 상태를 바꾼 즉시 ACK하고 화면은 비동기 `last_live`를 표시한다. 배지와 실제 프레임이 잠시 다를 수 있다. 대기 Capture는 요청 당시 보정 상태를 보존한다. [ACK](../../robot_learning_workbench/src/robot_learning_workbench/robot/real_sim.py#L129) · [미리보기](../../robot_learning_workbench/src/robot_learning_workbench/robot/real_sim.py#L172) · [Capture 동결](../../robot_learning_workbench/src/robot_learning_workbench/robot/snapshots.py#L124) | 렌더 응답의 실제 보정 상태로 표시하고 대기 중에는 전환 상태를 표시한다. |
| **P1-4 · Scene 자동 저장의 부분 성공 처리** | Rig·Memo·파일이 순서대로 저장된다. 뒤 파일이 실패하면 앞의 항목은 디스크에 남고 전체 요청이 실패로 표시된다. 정상 종료는 flush하지만 전원 차단 시 debounce 직전 편집은 메모리에 있다. [저장 순서](../../robot_learning_workbench/src/robot_learning_workbench/ui/session_operations.py#L69) · [실패 처리](../../robot_learning_workbench/src/robot_learning_workbench/ui/session_page.py#L229) · [종료 flush](../../robot_learning_workbench/src/robot_learning_workbench/ui/app.py#L90) | 항목별 저장 결과를 응답하고 다시 열 때 실제 확정 상태와 대조한다. 전원 차단 복구를 지원하려면 draft 저널과 복구 테스트를 추가한다. |
| **P1-5 · 촬영 삭제 중 강제 종료 복구** | `pending.yaml`을 쓴 뒤 폴더를 옮기고 인덱스를 갱신한다. 예외는 롤백하지만 강제 종료 후 pending을 해석하는 진입점은 확인되지 않았다. [참조 보호](../../real2sim_builder/src/real2sim_builder/capture_archive.py#L62) · [보관 순서](../../real2sim_builder/src/real2sim_builder/capture_archive.py#L149) | Project 열기에서 pending을 식별하고 완료 또는 원래 위치 복원을 제공한다. |
| **P1-6 · Workspace에서 Scene/엔진 변경 시 기존 설정이나 Task가 남음** | 외부 Package 선택은 Scene 경로만 바꾼다. Task 조회가 NO_TASK이거나 기존 Recipe 함수가 채워져 있으면 이전 값이 유지된다. ID가 같은 다른 Scene이면 이전 Task 설정이 남을 수 있다. [Scene 전환](../../robot_learning_workbench/src/robot_learning_workbench/ui/pipeline_settings.py#L129) · [Task 응답](../../robot_learning_workbench/src/robot_learning_workbench/ui/pipeline_settings.py#L199) | Package/엔진 교체 때 종속 설정을 초기화하고, 자동 생성 값과 직접 편집한 값을 구분한다. |
| **P1-7 · Precision 변경 후 장치 설정·B-10·Package 적용 시점이 다름** | Precision 저장은 구성 경로를 재사용하거나 새 구성으로 Project를 옮긴다. B-10은 장치별 파일이며 mapping identity를 검증한다. 기존 장치 파일을 직접 수정하면 Project가 고정한 SHA 때문에 카탈로그 전체 로드가 실패할 수 있다. [Precision 저장](../../robot_learning_workbench/src/robot_learning_workbench/robot/precision_storage.py#L37) · [장치 바인딩 SHA](../../robot_learning_workbench/src/robot_learning_workbench/robot/registration.py#L72) · [B-10 identity](../../robot_learning_workbench/src/robot_learning_workbench/robot/effective_profile.py#L189) | 장치 재적용, B-10 재검증, 새 실행 Package 발행의 상태를 따로 보여준다. 기존 자료는 원래 identity로 해석한다. |

### 6축 model rad와 그리퍼

표준 순서는 `shoulder_pan → shoulder_lift → elbow_flex → wrist_flex → wrist_roll → gripper`다. 장치의 Precision 변환이 엔코더의 부호와 영점을 모델 rad에 연결한다. 원본 Capture q는 보존되며 B-10은 첫 5축에 적용된다. Source의 Legacy `collection/state`와 `collection/action`의 그리퍼는 표시용 비율이다. 정책 입력과 학습 타깃은 pre-step `obs/policy/joint_pos`와 6열 `joint_targets`의 절대 모델 rad다. Mimic의 `actions`는 EE 표현과 마지막 그리퍼 rad로 구성되며, 그리퍼는 `joint_targets`와 대조한다. Dataset은 feature 이름과 순서를 검증한다. 외부 Dataset과 잘린 Native Episode, 다른 Scene Revision을 쓰는 경우에는 명시 계약 또는 원래 Package가 필요하다. [축 선언](../../robot_learning_workbench/src/robot_learning_workbench/robot/calibration.py#L16) · [기록 계약](../../robot_learning_workbench/src/robot_learning_workbench/data/recording.py#L8) · [Mimic 검사](../../robot_learning_workbench/src/robot_learning_workbench/generation/mimic.py#L112) · [변환 경계](../../robot_learning_workbench/src/robot_learning_workbench/data/lerobot.py#L349) · [Scene·초기 상태 검사](../../robot_learning_workbench/src/robot_learning_workbench/recipe.py#L501)

## P2 · 구조 정리와 이식성

| 이슈 | 원인과 권장 방향 |
|---|---|
| **P2-1 · Builder와 Workbench가 실행 경계에서 양방향 의존** | Builder가 매핑·등록·렌더 엔진을 Workbench에서 import하고 Workbench는 Scene/Capture에서 Builder를 호출한다. Builder 설치 선언에는 Workbench가 없다. 통합 설치는 해당 모듈을 모두 제공하며, 별도 설치에서 빠질 수 있다. 공유 모델·좌표 검증은 공유 계약 또는 소비자 어댑터로 옮기고 통합 실행 의존성을 명시한다. [Builder Export](../../real2sim_builder/src/real2sim_builder/export.py#L421) · [등록](../../real2sim_builder/src/real2sim_builder/registration.py#L61) · [설치 의존성](../../real2sim_builder/pyproject.toml#L10) |
| **P2-2 · 공통 유틸과 구형 실행 분기** | Builder와 Workbench에 각각 파일 해시와 원자 쓰기가 있다. 해시처럼 의미가 같은 부분부터 통합한다. `codex-first/2` 재개와 `session_robot_rig` 작업 분기가 남아 있으며 현재 Scene 입력은 `session_materials`를 쓴다. 구형 재개는 기록 호환 범위를 명시한다. 활성 제품 소스에서 `auto_005`와 `scene-pickplace-colorblock` 전용 분기는 발견하지 않았다. [Builder 유틸](../../real2sim_builder/src/real2sim_builder/files.py#L18) · [Workbench 유틸](../../robot_learning_workbench/src/robot_learning_workbench/data/native.py#L54) · [구형 재개](../../real2sim_builder/src/real2sim_builder/automation.py#L238) · [Rig 작업 분기](../../robot_learning_workbench/src/robot_learning_workbench/ui/session_operations.py#L195) |
| **P2-3 · 로컬 경로의 수명** | 현재 Device URDF는 과거 Workspace Export에 있다. 경로는 지금 유효하며 Export를 다시 옮기면 재설정이 필요하다. SDK의 절대경로는 로컬 경계이고 벤더 `/home/…/IsaacLab` 문자열은 출처 기록이다. Recipe code identity는 파일의 절대경로도 해시에 포함할 수 있으므로, 소스 파일이 같아도 설치 위치 변경 시 identity가 바뀔 수 있다. [장치 경로](../../robot_learning_workbench/src/robot_learning_workbench/robot/registration.py#L102) · [Recipe 코드 키](../../robot_learning_workbench/src/robot_learning_workbench/recipe.py#L579) · [벤더 출처](../../robot_learning_workbench/src/robot_learning_workbench/generation/reference/UPSTREAM.json#L4) · [로컬 복원 안내](../robot-model-storage.md) |
| **P2-4 · Project 하나의 오류가 선택기 전체로 전파** | `list_scenes()`의 Project 로드가 행별로 격리되지 않는다. Real/Sim 카탈로그는 Package 항목 오류만 제한적으로 격리한다. 오류가 있는 Project만 이유를 표시하고 다른 Scene을 계속 선택할 수 있게 한다. [Project 목록](../../robot_learning_workbench/src/robot_learning_workbench/scene_preparation.py#L9) · [Real/Sim 카탈로그](../../robot_learning_workbench/src/robot_learning_workbench/ui/session_operations.py#L107) |

## 집중 테스트와 빠진 검증

기존 `verify-real2sim` 테스트를 두 번 실행했다. **56건 통과, 실패·스킵 0건.** 첫 묶음 25건에 ACT processor 확인 중 NVML 경고 1건이 있었고 둘째 묶음은 31건이다. [25건 JUnit](/tmp/verify-real2sim-nq88uxpq/tests.xml) · [31건 JUnit](/tmp/verify-real2sim-qknnblpd/tests.xml)

| 확인한 경계 | 검증이 비어 있는 구간 |
|---|---|
| 실제 Qt의 Scene 입력·Memo·Rig 저장과 재로드, 삭제 참조 보호와 경고 제거, 장치 복원·보정 토글 | 저장 및 촬영 보관 중 전원 차단, Precision 변경 후 UI/Package 동시 상태 갱신, 여러 Scene·엔진을 바꿀 때의 Task 상태. |
| 합성 Native Package의 MuJoCo Pose/Physics 인계와 왜곡 시 차단, Golden 재투영, Isaac intrinsics 계약 | 현재 실물 Rig 및 신규 Agent 자산을 결합한 MuJoCo 접촉과 Isaac Articulation/PhysX 실행. |
| 저장 실측 q의 B-10 왕복·클램핑, 합성 MuJoCo Source와 LeRobot/ACT 6축 전달 | Source 테스트의 `LeaderFixture`는 실제 `create_leader()`를 건너뛴다. Real Eval 테스트는 장치와 Policy를 대체한다. 새 프로젝트 → 자동 Agent Export → Source의 진짜 매핑 Prepare → Real Eval의 진짜 관측 Prepare를 한 Fixture로 이어야 한다. [Source 대역](../../robot_learning_workbench/tests/test_pipeline_effective_calibration.py#L130) · [Real Eval 대역](../../robot_learning_workbench/tests/test_pipeline_effective_calibration.py#L230) |
| Precision 기준 자세·파일 저장·메모리 SDK, Dataset 기록·변환 계약 | 실제 새 Scene 하나의 동일 Revision으로 Source → Annotation → DataGen → 학습 → Sim Eval → 실물 읽기 전용 Real Eval까지 연결한 결과. 이전 온라인 제작 기록에도 신규 Blender 제작과 Source·학습은 미실행이다. [과거 실행 범위](agent-real2sim-full-e2e-verification.md#L120) |

## 내일 진행 순서

1. 새 프로젝트에서 장치 구성과 `SO-101 Wrist Cam`을 확인하고 사진·Memo를 저장한다. 초기 배치의 Scene Prepare Capture를 확보해 측정 q와 Follower 매핑을 쓸 수 있는지 확인한다. 사진만 준비되면 초안과 외형 검토부터 시작할 수 있다.
2. 첫 Review Package의 `calibration.json`, Manifest의 B-10, `execution_profiles.json`을 확인한다. **Pose**가 등록된 엔진만 Real/Sim에서 선택한다. Source·Real Eval의 Prepare 결과까지 확인한 뒤 학습에 쓸 Revision을 확정한다.
3. 전 구간 실험을 위해 먼저 해결할 순서는 **첫 Export의 역할별 매핑 → 현 Rig의 MuJoCo Physics → Real Eval 장치 바인딩 → 동일 이미지 격자와 데이터 lineage**다. Isaac은 대응하는 실행 Articulation 자산과 실제 검증이 별도로 필요하다.

제품 코드와 사용자 Scene·Capture·장치·리그·모델은 읽기 전용으로 조사했다. 온라인 Codex, 실제 장치 연결·구동, 새 Scene의 전체 학습·정책 평가와 전체 회귀는 미실행이다.
