# Agent Real2Sim — Scene 제작 기술 가이드

Builder의 입력·출력·저장·검증 계약을 설명한다. Scene 만들기와 Real/Sim 정합은 모두 `codex-workspace/1`을 사용한다. Builder는 실행 지침을 Candidate의 `workspace/work/inputs/AGENTS.md`에 동결하고 실행 목적과 입력을 프롬프트로 전달한다. [워크스페이스 지침](agent/WORKSPACE.md)

## 0. 담당 범위와 보호 조건

Agent는 사진과 Memo를 해석하고 작업 폴더 안에서 제작 코드, 형상, 배치, 렌더를 반복 수정한다. Builder는 제출된 Scene과 자산의 실측·참조·좌표·스키마를 검증하고 Candidate 및 Library에 저장한다. Native 엔진은 렌더와 물리 실행을 맡는다.

Scene, 원본 RGB·Memo·Capture, 실측값, URDF·Mapping·측정 q, 실제 Calibration, 기존 Asset Version과 Export를 보존한다. 권한과 실행 범위는 Builder가 결정한다. Memo·사진·작업 자료는 관측과 요구사항의 근거로 사용한다.

초기 제작에서는 사진 한 장으로 시작하고, 구조적으로 유효한 첫 제출을 초안으로 저장한 뒤 비교한다. `decision: checkpoint`는 저장 후 다음 개선 턴을 요청한다. `finish`에는 현재 가능한 최선의 Scene과 남은 불확실성을 담는다. 기존 제출의 `needs_data`도 유효한 형상은 먼저 보존한다. 원본 q나 보정 근거가 없는 이미지는 외형·환경 참고 자료로 사용한다. 정밀 정합은 Source와 실측 Capture 연결을 검사한다.

## 1. 입력과 관측

| 입력 | 처리 |
|---|---|
| Scene Images | 같은 배치의 여러 시점에서 Object ID·형상·가림·상대 배치의 근거를 얻는다. 휴대폰 시점은 각각 별도의 가상 Camera이고 포즈·K는 근거 수준에 따라 추정한다. |
| Model References | 확인된 특정 Object의 외형 자료다. 실제 이미지 ID와 `LINKED` 또는 `AMBIGUOUS` 및 근거를 기록한다. Scene 배치와 Camera 정합의 관측은 Scene Photos·Capture에서 가져온다. |
| Scene Memo | 원문을 해석해 작업 대상, 치수와 축, 거리·방향, 지지 관계를 해당 Instance에 연결한다. 실측은 `measured`, 기존 보정은 `calibrated`, 영상 유래는 `estimated`, 알려지지 않은 값은 unknown으로 표현한다. |
| 기타 자료와 영상 | `context.json`의 `references`에서 입력 유형·출처·SHA와 읽기 전용 파일 경로를 찾는다. 등록 영상과 프레임은 외형 근거로 쓴다. |
| Robot Rig와 Side/Wrist Capture | 선택 URDF·Mapping·Calibration과 봉인된 RGB·해상도·측정 q를 함께 확인한다. 여러 Capture가 같은 배치인지 판별하고, 다른 배치의 관측은 허용 범위 안에서 로봇·센서 비교에만 사용한다. |
| 기존 Source와 수정 Memo | Real/Sim 정합의 출발점은 선택한 유효 Candidate 또는 검증된 Revision이다. 수정 Memo는 해당 Source와 함께 기록되고 원 Scene Memo는 별도 입력으로 보존된다. |

## 2. 워크스페이스 제출

- 각 사진에서 같은 물체는 같은 Instance ID를 사용한다. 좌표와 관측 역할을 기록할 때는 실제 `image_id`, 이미지 해상도와 동일 배치 여부를 확인한다.
- 최종 제출 파일은 작업 폴더의 `submission.json`이다. `scene`에 전체 Scene 제안을 넣고, `assets`에는 변경할 Instance의 상대 USDA 경로와 선택적 Blend 경로 또는 동결 카탈로그의 정확한 `library` Manifest를 넣는다. 검토 사항과 제출 목적은 `needs`, `decision`으로 전달한다.
- 실측 치수를 제출할 때는 자산 항목의 `measurement`에 로컬 축 치수와 단위가 있는 Memo 원문을 연결한다. Builder는 원문·축·수치의 근거를 확인한다. 위치 관계처럼 판단이 남는 사항은 실험 기록과 `needs`에 남긴다. [제출 검증](src/real2sim_builder/submission_compiler.py#L107)
- `assets` 없이 `box`, `sphere`, `cylinder` 기본 형상을 먼저 비교할 수 있다. 이전 작업에서 추가한 임시 물체를 뺄 때는 해당 ID와 이유를 `remove_objects`에 기록한다. 원본 Scene의 물체, 사용자가 고정한 자산, Task 참조와 보호된 실측은 유지한다.
- `landmarks`는 `image_id`, `source_image_sha256`, 원본 픽셀 `uv_px`, 대응하는 로컬 미터 좌표 `point_m`, `object_id` 또는 `frame`, `description`을 담는다. `sigma_px`로 불확실성을 제공할 수 있다. Builder는 허용된 정합 관측에 연결한 뒤 이전 기준선도 동일한 대응점으로 평가한다. Agent 대응점은 독립 검증이나 실측 인증에 쓰지 않는다.

## 3. Object Library와 Blender 제작

### Instance, Asset, Version, Pose

| 개념 | 소유하는 정보 |
|---|---|
| Object Instance | Scene 안의 개별 Object ID, 역할, Parent Frame, Pose와 관계. `cup_1`과 `cup_2`는 독립적으로 배치된다. |
| Library Asset | 재사용 가능한 Geometry, Visual, Collision, Material과 의존 파일을 가진 모델. 여러 Scene이나 여러 Instance가 같은 자산 버전을 참조할 수 있다. |
| Asset Version | 특정 자산의 불변 내용. Asset ID, 버전, Manifest와 SHA를 함께 확인한다. Geometry·Material·Collision 변경 시 새 버전을 만들고 대상 Instance에 적용한다. 다른 Scene은 각자의 버전 참조를 유지한다. |
| Scene Instance Pose | 기존 Parent Frame에 대한 위치와 회전. 이동·회전만 바뀌면 같은 Asset Version을 유지한다. |

### 선택과 재사용 정책, 현재 코드의 적용 범위

- **사용자가 선택한 버전이 우선이다.** Candidate에서 명시된 Manifest의 자산과 치수를 유지한다. 미선택 Instance에는 동결 카탈로그의 버전을 제안할 수 있다. Builder는 제출된 Manifest의 SHA와 필수 파일 및 실측 조건을 확인한다. 제작 과정과 재사용 근거를 `WORKLOG.md`에 기록한다. [자산 검증과 등록](src/real2sim_builder/submission_compiler.py#L53)
- **같은 물체의 개선은 같은 Asset ID의 다음 버전으로 제출한다.** 모서리 라운딩, 형상·충돌 보완, 인쇄 텍스처 수정에는 기존 `asset_id`를 사용한다. Builder가 변경된 내용을 `v002`, `v003` 등으로 등록한다. `cup_near`처럼 배치를 설명하는 이름은 Scene의 Instance에 쓴다. `desk_fitted`, `roller_fitted` 같은 특정 촬영의 추정은 Instance 배치나 기본 형상, 실험 파일에서 검토한다. 새 공용 ID는 재사용할 별개의 물체에 부여한다.

### 등록·공용 게시·다른 Scene에서 사용

1. **Scene A에서 제작하거나 등록한다.** Builder가 검증을 마친 신규 Agent USDA와 **새 USDA 등록**은 모두 Workspace의 공용 `object_assets/<asset_id>/vNNN/`에 독립적으로 저장한다. Candidate는 정확한 버전을 참조하며, 제작 Project를 삭제해도 공용 버전과 의존 파일은 남는다. 동일한 소스나 내용은 공용 버전을 재사용한다. [등록 및 버전 생성](src/real2sim_builder/object_assets.py#L282)
2. **Project 로컬 자산은 명시적으로 게시한다.** 현재 Project의 `input/object_assets/`도 목록에 포함되며, 다른 Project의 로컬 폴더는 그 목록의 대상에서 제외된다. **Library에 게시**는 `publish_object_asset()`으로 선택한 로컬 버전의 검증된 파일을 공용 위치에 복사한다. 동일 버전 재게시에는 같은 결과를 반환하며 동일 ID·버전의 다른 내용은 충돌로 처리한다. 이후에도 기존 Scene 참조는 유지된다. [목록 범위](src/real2sim_builder/object_assets.py#L26) · [공용 게시](src/real2sim_builder/object_assets.py#L429)
3. **Scene B에서 정확한 버전을 선택한다.** Object Library를 열고 공용 Asset과 Version, 대상 Candidate 및 Object ID를 고른다. **Candidate에 추가**는 아직 Pose가 없는 새 Instance를 만든다. **기존 Object 버전 지정**은 기존 ID와 Pose를 유지하면서 버전을 연결하고 보호된 치수와의 충돌을 검사한다. 버전 확인에는 `verify_object_asset()`가 사용된다. [Library 버튼](../robot_learning_workbench/src/robot_learning_workbench/ui/object_library.py#L40) · [Candidate 연결](src/real2sim_builder/asset_view.py#L41) · [버전 검증](src/real2sim_builder/object_assets.py#L363)
4. **선택을 가지고 초기 제작을 시작한다.** Library 버튼의 선택은 지정한 Candidate에 저장된다. Scene 제작 창의 후보 목록에서 해당 Draft를 고르고 **이어서 실행**을 누르면 선택한 버전이 모델링 설정에 전달된다. **새로 생성**을 누르면 현재 Scene 또는 빈 Scene에서 다른 Candidate를 시작한다. Builder CLI에서는 기존 Candidate 이름이나 정확한 `asset_manifest`를 사용할 수 있다. [Candidate 생성](src/real2sim_builder/candidate.py#L88) · [UI 후보 목록](src/real2sim_builder/ui_reconstruction.py#L247)
5. **공용 자산 영구 삭제**는 선택한 `[공용]` 자산 ID의 모든 활성 버전을 삭제한다. Scene이나 Candidate가 공용 원본 파일을 직접 사용하면 삭제를 차단하고 그 작업본을 표시한다. 발행 Export는 패키지 내부의 자산을 사용하며 등록된 버전 번호는 재사용하지 않는다. 현재 Project의 별도 사본은 `[로컬]`로 계속 표시된다.

### Blender, USDA, Collision

- 작업 폴더에서 bpy 코드를 작성하고 Blender를 실행한다. 모델의 좌표 단위는 m이고 로컬 +Z가 위다. Visual과 Collision을 분리한다. 기존 Blender 변환기를 이용할 때는 모델 루트의 `r2s_id`와 Collision 표시 `r2s_collision=True`를 사용한다. 열린 용기는 벽과 바닥 Collision을 나누어 내부 공간을 유지한다.
- 제출 USDA는 작업 폴더 내부 파일을 상대 경로로 참조한다. Builder는 파일 소유권, 의존 파일, 치수 및 Collision을 검증한 뒤 등록한다. 등록된 Collision의 초기 상태는 `AUTHORED_UNVALIDATED`이며 물리 실행 결과는 별도로 기록한다.

## 4. Scene 만들기와 Real/Sim 시각 정합

### 새 워크스페이스의 기본 시각 정합 루프

첫 초안을 저장한 뒤 Codex가 Real·Sim 오버레이와 확대 크롭을 직접 보고 대응점과 수정 대상을 결정한다. 코드는 형상 제작, 렌더링, 오버레이·크롭 생성, FK·물리 계산, 수동 대응점의 수치 최적화와 스키마 저장에 쓴다. OpenCV 색상 필터·배경 차분·자동 마스크 기반 피팅은 사용자가 해당 방법을 명시적으로 요청한 경우에만 사용한다.

P2처럼 승인된 장치 Side 렌즈와 관절 프로필이 있으면 Scene Prepare와 Refit은 [장치 보정 절차](agent/WORKSPACE.md#approved-device-alignment-in-scene-prepare-and-refit)를 따른다. 수평 로봇 베이스를 기준으로 로봇 CAD 점만 사용해 Side 카메라를 먼저 맞춘다. `real2sim_builder.calibration.side_lock`은 Side 원본 픽셀 격자에서 고정 K·왜곡과 보정된 FK를 사용한다. Side Pose와 베이스가 잠기면 FK Wrist 광학을 검토하고, 두 카메라 체크포인트가 저장되면 물체를 배치한다.

1. **비교 격자를 맞춘다.** 각 Capture의 해상도·K·왜곡을 확인한다. Real과 Sim 렌더는 같은 원본 왜곡 격자 또는 같은 `newCameraMatrix` 무왜곡 격자를 사용한다. Real, Sim, 50% 오버레이와 베이스·손끝·물체 등 같은 좌표의 크롭을 열어 본다. 픽셀 차이는 확대 전 격자에서 읽는다.
2. **가용한 근거로 카메라·로봇 기준을 정한다.** 승인된 장치 보정이 없는 경우 확인 가능한 로봇이나 정적 기준을 비교해 미확정 자세를 조정한다. 보정된 카메라 변환과 실측 치수는 보호한다.
3. **Codex가 로봇 대응점을 직접 확인한다.** 뻗은 자세와 접은 자세의 팔꿈치·손목 힌지, 그리퍼 구멍과 손끝을 확대해 Real 픽셀과 대응하는 URDF 링크 로컬 3D 점을 기록한다. 고정 베이스의 발끝이나 모서리도 같은 방식으로 연결한다. 점을 양쪽 이미지에 표시하고 직접 열어 확인한다. 가려지거나 확실히 대응시키기 어려운 점은 빼고, 하우징 끝 같은 대리점은 실제 축 중심과 구분해 적는다.
4. **장치 관절 보정이 없을 때 SO-ARM101의 초기 가설로 Model B를 검토한다.** 추정 가능한 베이스 6-DoF, 팔 5축 영점 오프셋 `delta_q0`, Shoulder Lift·Elbow Flex의 중력 처짐 계수 `K_sag`를 한 번에 푼다. 관절 스케일은 `s=1.0`으로 두고 베이스 국소 회전벡터의 각 성분을 ±10°로 제한한다. 측정 q에서 속도를 0으로 두고 계산한 중력 토크를 사용한다. 베이스 기준점에 더 큰 가중치를 주고 약한 L2 정규화를 적용한다. 보정 출처로 보호된 변환은 고정한다. 한 번에 한 포즈의 모든 로봇 점을 제외하고 다시 풀어 LOO(Leave-One-Pose-Out) 오차를 비교한다. 정적 기준점은 각 회차에서 공유한다. 경계값에 닿거나 베이스 Yaw와 Shoulder Pan이 상쇄되면 각각의 실제 오차는 미확정으로 기록한다. 대안은 동일 포즈와 LOO로 비교하고 관측이 지지하는 자유도만 사용한다. 가설과 추정 결과는 기존 실측 근거와 분리해 기록한다.
5. **최종 오버레이를 보고 저장한다.** 전체 이미지와 베이스·팔꿈치·손목·그리퍼·물체 확대 크롭을 다시 열고, `WORKLOG.md`에 관측 ID, 전후 적합·LOO 오차, 악화한 자세, 파라미터와 이미지 경로를 남긴다. 검증용으로 따로 확보한 Capture는 최적화와 후보 선택에서 제외한다. Scene에 저장할 수 있는 배치와 별도 시뮬레이션 관절 프로필을 함께 기록한다. 원본 q·URDF·물리 마운트·실물 제어값은 보호한다. 약 2px 목표에 미달하거나 일부 신호가 부족해도 최선의 초안과 미해결 오차를 저장한다.

### Scene Prepare와 최초 배치

사진과 Memo에서 형상·지지·배치의 근거를 찾고, 준비된 형상으로 작업 폴더에서 부분 렌더를 할 수 있다. Agent가 필요한 모델링 묶음과 반복 순서를 정한다. Scene에는 Object와 Camera의 Parent Frame과 Pose, 카메라 K·왜곡·해상도, 지지 관계와 관측 근거를 담는다.

Builder는 구조적으로 유효한 초안을 먼저 보존한다. 이후 불변 입력, 저장된 Scene, 같은 해상도와 측정 q의 Native 비교를 이용해 제출을 검토한다. 문제는 다음 작업 턴에 전달되며 현재까지 만든 형상과 남은 작업을 기록한다.

### 카메라, URDF/FK와 Wrist 기준

- World는 오른손 +Z, 단위는 m·rad다. 카메라 광학 축은 +X 오른쪽·+Y 아래·+Z 앞이며 Pose는 Camera-to-parent다. 선택한 Rig와 Capture의 관절 이름·단위·Mapping을 검증하고 같은 측정 q로 각 로봇 링크를 계산한다.
- 고정 Camera는 모든 Capture에서 하나의 World Pose를 공유한다. Wrist는 하나의 Link-to-optical 변환을 공유하고 측정 q/FK에 따라 World Pose가 달라진다. 휴대폰 사진은 각자의 가상 시점으로 비교하며 렌더러는 명시된 센서·관측 역할을 사용한다.
- 같은 픽셀 Grid에서 Wrist와 강체로 고정된 손바닥·고정 턱의 특징점은 팔이 움직여도 같은 픽셀에 투영된다. 가려진 특징점은 비교에서 제외한다. 움직이는 턱은 측정된 개방 상태를 반영한다. 먼저 고정 형상 위치를 비교한 뒤 물체·가림을 확인하고, 렌즈·광학 장착 변환·그리퍼 외형 오차를 구분한다.
- 초기 Wrist Pose는 선택한 Rig의 명목 광학 프레임으로 시작한다. `codex-workspace/1`에서는 광학 근거를 인용해 미보정 Wrist의 링크 상대 Pose를 추정할 수 있다. 실측 또는 보정 출처가 있는 `optical_pose_bounds`가 있으면 해당 범위를 확인한다. 여러 관측의 q를 적용해 하나의 링크 상대 변환이 일관되는지 확인한다. 하우징의 Visual과 물리 Mount, q·URDF·보정은 각각 보호한다. 자료가 부족한 광학 보정은 미확정으로 기록한다. [Wrist 수정 검사](src/real2sim_builder/editing.py#L187)

장치 공용 `effective_calibration.json`이 제공되면 관절 오프셋·스케일·처짐 계수는 고정한다. Builder 렌더러에는 원본 측정 q를 넘겨 Sim FK에 한 번만 적용한다. 장치 프로필에 승인된 `side_camera`가 있으면, 새 Candidate의 미보정 Side 카메라에 원본 K와 왜곡을 적용하고 Export에 무왜곡 실행 격자를 고정한다. Side 카메라 자세는 Scene에서 따로 맞춘다. Real/Sim은 연결 시 장치의 관절 보정과 Side 렌즈 보정을 읽고, Real 영상과 Sim 렌더에 같은 `newCameraMatrix`를 사용한다. 화면의 관절 보정 토글은 q 보정에만 적용된다. Precision Calibration의 **Sim 관절 보정 JSON 승인**은 같은 장치의 유효한 Side 렌즈 보정을 유지한다.

### Real/Sim 비교와 후보 선택

- Real/Sim은 선택한 기존 Scene의 Object ID·버전·URDF를 출발점으로 사용한다. 봉인된 실제 Side/Wrist를 같은 q의 새 Native 렌더와 비교한다. `render_context`의 실제 카메라·Robot FK, 원본·Sim·Overlay·Difference, 가능한 윤곽과 가림으로 원인을 판단한다.
- Agent는 작업 폴더에서 비교 렌더와 확대 크롭을 만들어 수정할 Pose, Camera, 형상을 결정한다. 새 형상은 자산 제출에 연결하고 사용한 영상 좌표와 Object-local 대응점은 실험 기록에 남긴다. Builder는 봉인된 Capture에서 관측 기록을 다시 구성하고 최종 Scene을 독립적으로 렌더한다.
- 정합 Candidate에서 누락 물체를 추가하고 고정되지 않은 자산 버전과 조명을 수정할 수 있다. 미완성 형상이 있어도 렌더 가능한 부분을 비교한다. RGB 프록시의 악화와 근접면·가림은 검토 사항에 기록한다.
- 같은 관측에서 물체·링크별 랜드마크 RMSE와 중심 오차를 뷰 안에서 요약하고, 포즈별 평균과 카메라별 평균을 차례로 계산한다. Side와 Wrist는 두 카메라의 지표가 있으면 50:50이다. 균등 평균이 0.25 px 이상 내려가면 다음 가드를 확인한다. 개별 그룹 지표가 3 px 초과 악화되면서 6 px를 초과하거나, 비교 전체 또는 비교용 Capture의 최대 그룹 지표가 3 px 초과 증가하면 채택을 막는다. 실루엣 IoU에는 0.10 초과 하락을 별도로 검사한다. 최대 그룹 지표는 객체·링크의 랜드마크 RMSE 또는 중심 오차의 최대값이다.
- 비교용 Capture의 균등 평균 오차도 악화 없이 유지해야 한다. 독립 Capture는 최종 평가에 사용한다. 허용 범위의 0.5 px 이상 악화는 후보 판정과 Agent 피드백에 남긴다. 평균 개선이 부족하면 이전 Scene을 유지하고 이번 리뷰의 지표와 오버레이를 보존한다. [비교와 채택](src/real2sim_builder/fitting_scores.py)

## 5. Task·물리·Native Export

작업 목표는 Scene Object ID와 연결하고 기존 Workbench Task·평가 코드를 사용한다. Visual 렌더·Collision 형상·수동 중력/접촉·실제 Task 성능은 각자의 근거를 갖는다. Agent는 추정 질량·마찰을 출처와 함께 제안할 수 있다. 실제 물리 Step, 접촉이나 Task가 실행되지 않았으면 해당 상태를 기록한다.

검증된 Candidate에서 Builder가 기존 Exporter를 호출해 MuJoCo MJCF와 Isaac USD를 포함하는 불변 Review Package를 게시하고 Project에 등록한다. 엔진별 Native Pose와 Physics 준비 조건에는 Rig, Mapping, 센서, Calibration, 관성·Collision 또는 Articulation 바인딩이 포함된다. 부족한 항목은 엔진·모드별 이유로 남는다. Package 등록, Current Scene 채택, 실제 검증·승인은 각각 확인한다. [Export](src/real2sim_builder/export.py#L308) · [등록](src/real2sim_builder/registration.py#L91)

선택한 Robot Rig에 `isaac/binding.json`이 있으면 자동 Export는 Rig SHA와 USD 의존 파일 SHA를 확인하고, MuJoCo 물리 실행 URDF와 대조한 Articulation을 `robot.bindings.isaac.asset_path`에 기록한다. Refit은 출발 Package의 바인딩을 우선 승계한다. Isaac Real/Sim은 같은 Scene의 관절 보정과 무왜곡 카메라 격자를 사용한다. Source Demo용 Physics 프로필은 같은 Package에서 별도로 준비한다. [Articulation 생성·검증](src/real2sim_builder/exporters/isaac_robot.py) · [자동 바인딩](src/real2sim_builder/export.py#L355)

SO-101 Wrist Cam 공용 리그의 `fingertip_pads/binding.json`은 아이보리 패드와 분할된 손끝 충돌 메시를 포함한 `so101_wrist_cam.fingertips.urdf`를 지정한다. Scene 만들기는 패드를 로봇 외형으로 불러오고, 자동 Export는 이 URDF에서 MuJoCo MJCF와 Isaac USD를 생성한다. 해당 URDF가 이미 포함된 Revision에서 Refit하면 패키지 안의 동일한 URDF를 승계한다. 기존 Revision에서 같은 공용 리그로 Refit하면 새 Export에 패드를 포함한다. 캡처, Precision 매핑, P2는 원래 좌표용 URDF를 계속 사용한다. 기존 실행 패키지와 Recipe는 각자 기록한 Revision을 사용한다. [공용 리그 설정](../docs/wrist-camera-rig.md)

## 6. Visual Evidence·Stop/Resume

Candidate의 `evidence/index.html`과 `index.json`은 최초 Scene, 실제 렌더, 전후 변화, 자산 버전, 중단과 실패를 기록한다. 점이나 Box 주석, 실제 Blender 미리보기, Simulator 이미지의 출처를 표시한다. 실패한 렌더와 미확인 관측에는 상태와 사유를 남긴다.

Stop 후에는 제출 파일, 실험 코드, 결과 이미지와 유효한 체크포인트를 보존한다. 이어서 실행은 `codex-session.json`의 세션 ID와 동결 작업 폴더를 사용한다. 대화 재개가 실패할 때 작업 파일 기반 복구를 선택할 수 있다. 검증 코드가 변경된 뒤 완료 영수증 재사용이 거부되면 기존 Scene을 열람하고 새 Candidate에서 실행한다.

## 7. 개발자 런타임 연결

| 문서 | 현재 적용 범위 |
|---|---|
| 저장소 루트 `AGENTS.md` | 개발용 Codex가 저장소를 수정할 때 적용한다. |
| `agent/WORKSPACE.md` | 새 Candidate를 준비할 때 `workspace/work/inputs/AGENTS.md`로 동결한다. Builder는 이 사본을 CLI의 `model_instructions_file`로 지정한다. |
| 생성된 `workspace/attempts/attempt_NNN/prompt.txt` | 이번 턴의 입력, 실험 환경, 초안 제출·개선 또는 정밀 정합 목적을 담는다. CLI에 stdin으로 전달한다. |

현재 경로에서 `agent_workspace._execute_session()`은 동결된 지침과 실행 인자를 선택하고, `codex_cli.execute()`는 자식 프로세스 및 세션 이벤트를 관리한다. 제출 파일은 Builder가 호스트에서 검증한다. [작업 폴더와 제출 처리](src/real2sim_builder/agent_workspace.py) · [CLI 실행](src/real2sim_builder/codex_cli.py)

### 검토 및 독립 평가

`candidate … evaluate … --policy review`는 학습 뷰를 검토한다. `candidate … promote … --policy review`는 현재 프로젝트에 초안으로 저장한다. `--policy independent`는 사용 이력이 없는 검증 자료와 기하 기준을 요구한다. 새 검증 뷰를 지정할 때는 등록된 검증 이미지 ID마다 `--evaluation-id ID`를 준다. `validate`는 독립 평가에 MuJoCo 실행 확인과 엔진 간 파일 검사도 포함한다.

`fit_groups`의 실험 옵션은 `groups`에서 대상별 `variables`와 절대 `bounds`를 지정한다. 단일 `candidate … fit`의 옵션 파일에는 `variables`, `bounds`, `min_train_landmarks`, `min_train_poses`, `min_holdout_landmarks`를 지정할 수 있다. Bootstrap에선 `focal`, `cx`, `cy`, `tx`–`rz` 중 검증할 변수를 선택한다. 최적화 보고서에서 조건수, 자유도별 불확실성 및 별도 평가 근거를 확인한다.
