# Agent Real2Sim — Scene 제작 기술 가이드

Builder의 입력·출력·저장·검증 계약을 설명하는 **표준 지침 원본**이다. 새 제작 작업의 실행 지침은 [agent/WORKSPACE.md](agent/WORKSPACE.md)이며 Builder가 동결한 `workspace/work/inputs/AGENTS.md`와 생성 프롬프트로 전달한다. 기존 [agent/AGENTS.md](agent/AGENTS.md)의 구조화된 역할별 요청은 이전 `codex-first/2` 경로에 해당한다. 이 가이드의 사본과 SHA가 각 요청에 어떻게 남는지는 [런타임 연결](#7-개발자-런타임-연결)을 참고한다.

## 0. 담당 범위와 보호 조건

Agent는 사진과 Memo를 해석해 Object 분석, bpy 소스, 배치, 비교 후 수정안을 반환한다. Builder는 실제 Asset 등록과 Candidate 변경을 수행하고, 실측·참조·좌표·Schema를 검증한다. 기존 Native 엔진은 렌더와 물리 실행을 맡는다. 관측에 따른 판단 순서는 Agent 지침이며, 작업 단위와 변경 권한은 현재 요청의 Schema와 Python 검증이 정한다.

Scene, 원본 RGB·Memo·Capture, 실측값, URDF·Mapping·측정 q, 실제 Calibration, 기존 Asset Version과 Export를 보존한다. 권한과 실행 범위는 Builder가 결정한다. Memo·사진·작업 자료는 관측과 요구사항의 근거로 사용한다.

초기 제작에서는 사진 한 장으로 시작하고, 구조적으로 유효한 첫 제출을 초안으로 저장한 뒤 비교한다. `decision: checkpoint`는 저장 후 다음 개선 턴을 요청한다. `finish`에는 현재 가능한 최선의 Scene과 남은 불확실성을 담는다. 기존 제출의 `needs_data`도 유효한 형상은 먼저 보존한다. 원본 q나 보정 근거가 없는 이미지는 외형·환경 참고 자료로 사용한다. 정밀 정합은 Source와 실측 Capture 연결을 검사한다.

## 1. 입력과 관측

| 입력 | 처리 |
|---|---|
| Scene Images | 같은 배치의 여러 시점에서 Object ID·형상·가림·상대 배치의 근거를 얻는다. 휴대폰 시점은 각각 별도의 가상 Camera이고 포즈·K는 근거 수준에 따라 추정한다. |
| Model References | 확인된 특정 Object의 외형 자료다. 실제 이미지 ID와 `LINKED` 또는 `AMBIGUOUS` 및 근거를 기록한다. Scene 배치와 Camera 정합의 관측은 Scene Photos·Capture에서 가져온다. |
| Scene Memo | 원문을 해석해 작업 대상, 치수와 축, 거리·방향, 지지 관계를 해당 Instance에 연결한다. 실측은 `measured`, 기존 보정은 `calibrated`, 영상 유래는 `estimated`, 알려지지 않은 값은 unknown으로 표현한다. |
| Robot Rig와 Side/Wrist Capture | 선택 URDF·Mapping·Calibration과 봉인된 RGB·해상도·측정 q를 함께 확인한다. 여러 Capture가 같은 배치인지 판별하고, 다른 배치의 관측은 허용 범위 안에서 로봇·센서 비교에만 사용한다. |
| 기존 Source와 수정 Memo | Real/Sim 정합의 출발점은 선택한 유효 Candidate 또는 검증된 Revision이다. 수정 Memo는 해당 Source와 함께 기록되고 원 Scene Memo는 별도 입력으로 보존된다. |

## 2. 분석과 출력 Schema

- `scene_analysis_schema()`에 작성되는 Object ID는 관측마다 동일 Instance를 가리킨다. 실제 RGB의 upright 해상도 내 Box·점·대표 시점을 정확한 `image_id`에 연결한다. 가려진 Object의 관측은 근거가 있는 경우에만 남긴다. 기존 Object ID와 사용자 선택을 유지한다.
- Agent 분석 요청에는 literal Memo, Memo SHA, 이미지 첨부 번호와 ID, 기존 Object, Library 카탈로그가 들어간다. 현재 요청 Schema에 추가되는 `measured_axes`에는 Object ID, 로컬 축, 고유한 Memo 원문 인용과 단위가 포함된 수치 인용을 반환한다. 일부 축만 알면 나머지 축은 미확정이다. Builder는 인용·단위·수치·참조를 검증한다.
- Agent 요청에서 `geometry.source`는 `visual_inference`를 사용하고 `measurement_claims`와 `dimension_relations`는 빈 배열을 반환한다. 거리·방향처럼 이 분석 계약에 별도 강제 필드가 없는 관계는 `modeling_notes`와 배치 근거에 남긴다. 지원되는 `support_relation`에는 지지 대상과 근거를 별도로 기록한다. 이 전달만으로 모든 Memo 관계가 후속 정합에서 수치 제약으로 강제되지는 않는다.
- `capture_layouts`의 ID는 실제 Capture에서 오며 배치 관계는 `SAME_LAYOUT`, `DIFFERENT_LAYOUT`, `AMBIGUOUS`로 표시한다. 관측 부족과 충돌은 `needs`에 해당 Instance·버전·관측 근거와 함께 남긴다. 정확한 카탈로그 Manifest를 보내는 `asset_reuse`의 적용 방식은 아래를 따른다.

## 3. Object Library와 Blender 제작

### Instance, Asset, Version, Pose

| 개념 | 소유하는 정보 |
|---|---|
| Object Instance | Scene 안의 개별 Object ID, 역할, Parent Frame, Pose와 관계. `cup_1`과 `cup_2`는 독립적으로 배치된다. |
| Library Asset | 재사용 가능한 Geometry, Visual, Collision, Material과 의존 파일을 가진 모델. 여러 Scene이나 여러 Instance가 같은 자산 버전을 참조할 수 있다. |
| Asset Version | 특정 자산의 불변 내용. Asset ID, 버전, Manifest와 SHA를 함께 확인한다. Geometry·Material·Collision 변경 시 새 버전을 만들고 대상 Instance에 적용한다. 다른 Scene은 각자의 버전 참조를 유지한다. |
| Scene Instance Pose | 기존 Parent Frame에 대한 위치와 회전. 이동·회전만 바뀌면 같은 Asset Version을 유지한다. |

### 선택과 재사용 정책, 현재 코드의 적용 범위

- **사용자가 선택한 버전이 우선이다.** 정확한 Manifest를 지정했거나 대상 Candidate에 이미 연결한 버전을 재사용한다. 실측 축, 필수 형상이나 Collision에 충돌하는 경우 그 이유를 쓰고 검토로 넘긴다. 미선택 모델은 Agent가 제안할 수 있다. 이름·색·카테고리만으로 승인된 선택을 추정하지 않는다. 실행 지침은 미승인 제안을 `modeling_notes`나 `needs`에 남기도록 한다. 새 모델이 필요한 Object는 모델링 대상으로 처리한다.
- **현재 Builder의 `asset_reuse`는 실행 가능한 선택이다.** `apply_agent_analysis()`는 응답에 지정된 카탈로그 Manifest를 Object 설정의 `asset_manifest`로 채택할 수 있다. 이후 `group_asset()`이 정확한 버전·파일·치수를 검증하고 `attach_modeled_assets()`가 적용한다. 분석 병합은 기존 설정의 명시 `asset_manifest`를 우선한다. Agent 제안과 사용자 승인 여부를 구분하는 Schema 필드나 승인 화면은 아직 없다. 승인 우선은 Agent에 전달하는 정책이다. 별도 사용자 승인을 제품에서 보장하려면 제안과 승인된 매핑을 구분해야 한다. [Agent 응답 처리](src/real2sim_builder/authoring.py#L1159) · [기존 선택 보존](src/real2sim_builder/authoring.py#L1643)
- **현재 새 제작 요청은 Instance별로 구성된다.** 서로 다른 Instance가 기존 버전을 공유할 수 있고, 선택한 버전 연결에는 새 USDA 제작이 필요 없다. 여러 미선택 Instance를 새 공유 모델 하나로 공동 제작하는 경로는 현재 Agent 기본 모델링 계약에 포함되지 않는다. [모델링 요청 구성](src/real2sim_builder/authoring.py#L807)

### 등록·공용 게시·다른 Scene에서 사용

1. **Scene A에서 제작하거나 등록한다.** Builder가 검증을 마친 신규 Agent USDA와 **새 USDA 등록**은 모두 Workspace의 공용 `object_assets/<asset_id>/vNNN/`에 독립적으로 저장한다. Candidate는 정확한 버전을 참조하며, 제작 Project를 삭제해도 공용 버전과 의존 파일은 남는다. 동일한 소스나 내용은 공용 버전을 재사용한다. [등록 및 버전 생성](src/real2sim_builder/object_assets.py#L211)
2. **Project 로컬 자산은 명시적으로 게시한다.** 현재 Project의 `input/object_assets/`도 목록에 포함되며, 다른 Project의 로컬 폴더는 그 목록의 대상에서 제외된다. **Library에 게시**는 `publish_object_asset()`으로 선택한 로컬 버전의 검증된 파일을 공용 위치에 복사한다. 동일 버전 재게시에는 같은 결과를 반환하며 동일 ID·버전의 다른 내용은 충돌로 처리한다. 이후에도 기존 Scene 참조는 유지된다. [목록 범위](src/real2sim_builder/object_assets.py#L26) · [공용 게시](src/real2sim_builder/object_assets.py#L334)
3. **Scene B에서 정확한 버전을 선택한다.** Object Library를 열고 공용 Asset과 Version, 대상 Candidate 및 Object ID를 고른다. **Candidate에 추가**는 아직 Pose가 없는 새 Instance를 만든다. **기존 Object 버전 지정**은 기존 ID와 Pose를 유지하면서 버전을 연결하고 보호된 치수와의 충돌을 검사한다. 버전 확인에는 `verify_object_asset()`가 사용된다. [Library 버튼](../robot_learning_workbench/src/robot_learning_workbench/ui/object_library.py#L40) · [Candidate 연결](src/real2sim_builder/asset_view.py#L41) · [버전 검증](src/real2sim_builder/object_assets.py#L275)
4. **선택을 가지고 초기 제작을 시작한다.** Library 버튼의 선택은 지정한 Candidate에 저장된다. Scene 제작 창의 후보 목록에서 해당 Draft를 고르고 **이어서 실행**을 누르면 선택한 버전이 모델링 설정에 전달된다. **새로 생성**을 누르면 현재 Scene 또는 빈 Scene에서 다른 Candidate를 시작한다. Builder CLI에서는 기존 Candidate 이름이나 정확한 `asset_manifest`를 사용할 수 있다. [Candidate 생성](src/real2sim_builder/candidate.py#L88) · [UI 후보 목록](src/real2sim_builder/ui_reconstruction.py#L225)

### Blender, USDA, Collision

- 모델링 대상은 `tasks.json.objects`의 대기 작업이다. Agent는 JSON의 `blender_source`에 완전한 bpy 소스를 반환한다. 모델별로 identity transform인 루트 Empty를 두고 `r2s_id`를 요청된 `asset_group` ID와 일치시킨다. Scene Instance Pose는 별도다.
- 좌표 단위는 m, 로컬 +Z가 위다. UV·텍스처·Principled 재질은 기존 USD 변환 계약을 따른다. Visual과 Collision을 분리하고 convex Collision Mesh는 `r2s_collision=True`로 표시한다. 열린 용기는 벽과 바닥 Collision을 나누어 내부 공간을 유지한다.
- Builder는 Sandbox에서 Blender 소스를 실행해 USDA, 재질·메시 의존 파일, 알려진 치수 축, Collision과 SHA를 검사한다. 실제 미리보기나 이전 버전 렌더가 있으면 동일 버전의 여러 시점을 근거로 사용한다. 기존 버전을 재사용한 결과는 `REUSED`로 기록한다. Collision이 등록된 초기 자산 상태는 `AUTHORED_UNVALIDATED`이며 실제 물리 검증 여부는 별도다.

## 4. Scene 만들기와 Real/Sim 시각 정합

### 새 워크스페이스의 기본 시각 정합 루프

첫 초안을 저장한 뒤 Codex가 Real·Sim 오버레이와 확대 크롭을 직접 보고 대응점과 수정 대상을 결정한다. 코드는 형상 제작, 렌더링, 오버레이·크롭 생성, FK·물리 계산, 수동 대응점의 수치 최적화와 스키마 저장에 쓴다. OpenCV 색상 필터·배경 차분·자동 마스크 기반 피팅은 사용자가 해당 방법을 명시적으로 요청한 경우에만 사용한다.

1. **비교 격자를 맞춘다.** 각 Capture의 해상도·K·왜곡을 확인한다. 원본 RGB는 `rectification_parameters()`와 `rectify_rgb()`로 한 번만 무왜곡화하고, 이미 보정된 영상은 기록된 `newCameraMatrix`와 함께 쓴다. 같은 해상도·주점·초점거리와 왜곡 0으로 측정 q의 Sim을 렌더한다. Real, Sim, 50% 오버레이와 베이스·손끝·물체 등 같은 좌표의 크롭을 열어 본다. 픽셀 차이는 확대 전 격자에서 읽는다.
2. **정적 씬을 시각 정렬하고 고정한다.** 측정 q를 유지한 채 확인 가능한 고정 형상과 작업판·블럭·컵 등 실제로 있는 물체를 비교한다. 기보정 카메라 변환을 보호하고 근거가 있는 미확정 카메라 자세만 조정한다. 물체는 접촉 높이와 실측 치수를 유지하면서 지지 프레임에서 이동·회전한다. 여러 사진에서 다시 확인한 뒤 카메라와 정적 물체의 배치를 잠근다.
3. **Codex가 로봇 대응점을 직접 확인한다.** 뻗은 자세와 접은 자세의 팔꿈치·손목 힌지, 그리퍼 구멍과 손끝을 확대해 Real 픽셀과 대응하는 URDF 링크 로컬 3D 점을 기록한다. 고정 베이스의 발끝이나 모서리도 같은 방식으로 연결한다. 점을 양쪽 이미지에 표시하고 직접 열어 확인한다. 가려지거나 확실히 대응시키기 어려운 점은 빼고, 하우징 끝 같은 대리점은 실제 축 중심과 구분해 적는다.
4. **장치 관절 보정이 없을 때 SO-ARM101의 기본 최적화는 Model B를 사용한다.** 추정 가능한 베이스 6-DoF, 팔 5축 영점 오프셋 `delta_q0`, Shoulder Lift·Elbow Flex의 중력 처짐 계수 `K_sag`를 한 번에 푼다. 관절 스케일은 `s=1.0`으로 두고 베이스 국소 회전벡터의 각 성분을 ±10°로 제한한다. 측정 q에서 속도를 0으로 두고 계산한 중력 토크를 사용한다. 베이스 기준점에 더 큰 가중치를 주고 약한 L2 정규화를 적용한다. 보정 출처로 보호된 변환은 고정한다. 한 번에 한 포즈의 모든 로봇 점을 제외하고 다시 풀어 LOO(Leave-One-Pose-Out) 오차를 비교한다. 정적 기준점은 각 회차에서 공유한다. 경계값에 닿거나 베이스 Yaw와 Shoulder Pan이 상쇄되면 각각의 실제 오차는 미확정으로 기록한다. 다른 Rig나 부족한 관측에서는 관측으로 지지되는 변수만 사용한다.
5. **최종 오버레이를 보고 저장한다.** 전체 이미지와 베이스·팔꿈치·손목·그리퍼·물체 확대 크롭을 다시 열고, `WORKLOG.md`에 관측 ID, 전후 적합·LOO 오차, 악화한 자세, 파라미터와 이미지 경로를 남긴다. 검증용으로 따로 확보한 Capture는 최적화와 후보 선택에서 제외한다. Scene에 저장할 수 있는 배치와 별도 시뮬레이션 관절 프로필을 함께 기록한다. 원본 q·URDF·물리 마운트·실물 제어값은 보호한다. 약 2px 목표에 미달하거나 일부 신호가 부족해도 최선의 초안과 미해결 오차를 저장한다.

### Scene Prepare와 최초 배치

사진·Memo로 물체를 식별한 뒤, 준비된 형상을 관측 시점에 놓고 먼저 비교할 수 있다. 미제작 자산이 여럿이고 초기 작업 예산이 충분하면 Agent가 `asset_groups`에 하나, 관련 묶음 또는 전부를 지정하고 그 목록을 제작하는 Blender 소스를 반환한다. 실측 축, 비대칭 형상, 지지 또는 상대 거리·방향은 관측이 뒷받침하면 배치 근거가 된다. 보정 K·왜곡을 보존하고 모호한 카메라·배치는 추정치로 유지한다.

Builder는 동일한 `scene_plan_schema()`를 부분·전체 배치에 사용한다. 지지 앵커의 ID는 기존 지지 관계에서 가져오고, 관계와 실제 Collision 표면은 적용 전에 검사한다. 거절된 배치의 오류는 다음 요청에 전달된다. 부분 비교에는 렌더 가능한 형상만 포함하고, 나머지는 `pending_assets`와 `omitted_objects`에 남긴다. `build_assets`는 다음 묶음을 제작·배치하고, 부분 상태의 `complete`는 나머지 전부를 제작해 전체 검토로 넘어간다. 이후 요청은 저장된 Pose·카메라와 이전 비교를 사용한다.

`object_poses`는 기존 Parent Frame의 4×4 Pose를, `cameras`는 Camera ID·Parent Frame·Pose·3×3 K·왜곡·원본 해상도·관측 ID를 받는다. 선언된 mesh 지지면에 기준점이 필요하면 `support_anchors`에 실제 Collision 표면의 Object-local 점과 단위 법선을 제공한다. Agent Schema는 공유 `robot_base` 제안과 초기 제작에서 근거가 있는 `physics` 추정도 지원한다. 정확한 필드는 현재 요청의 `output-schema.json`을 따른다. [Scene 배치 Schema](src/real2sim_builder/authoring.py#L1745)

### 카메라, URDF/FK와 Wrist 기준

- World는 오른손 +Z, 단위는 m·rad다. 카메라 광학 축은 +X 오른쪽·+Y 아래·+Z 앞이며 Pose는 Camera-to-parent다. 선택한 Rig와 Capture의 관절 이름·단위·Mapping을 검증하고 같은 측정 q로 각 로봇 링크를 계산한다.
- 고정 Camera는 모든 Capture에서 하나의 World Pose를 공유한다. Wrist는 하나의 Link-to-optical 변환을 공유하고 측정 q/FK에 따라 World Pose가 달라진다. 휴대폰 사진은 각자의 가상 시점으로 비교하며 렌더러는 명시된 센서·관측 역할을 사용한다.
- 같은 픽셀 Grid에서 Wrist와 강체로 고정된 손바닥·고정 턱의 특징점은 팔이 움직여도 같은 픽셀에 투영된다. 가려진 특징점은 비교에서 제외한다. 움직이는 턱은 측정된 개방 상태를 반영한다. 먼저 고정 형상 위치를 비교한 뒤 물체·가림을 확인하고, 렌즈·광학 장착 변환·그리퍼 외형 오차를 구분한다.
- 초기 Wrist Pose는 선택한 Rig의 명목 광학 프레임으로 시작한다. `codex-workspace/1`에서는 광학 근거를 인용해 미보정 Wrist의 링크 상대 Pose를 추정할 수 있다. 실측 또는 보정 출처가 있는 `optical_pose_bounds`가 있으면 해당 범위를 확인한다. 여러 관측의 q를 적용해 하나의 링크 상대 변환이 일관되는지 확인한다. 하우징의 Visual과 물리 Mount, q·URDF·보정은 각각 보호한다. 자료가 부족한 광학 보정은 미확정으로 기록한다. [Wrist 수정 검사](src/real2sim_builder/editing.py#L187)

장치 공용 `effective_calibration.json`이 제공되면 관절 오프셋·스케일·처짐 계수는 고정한다. 새 씬의 카메라 자세, 로봇 베이스 6-DoF, 테이블 위 물체 배치를 맞춘다. Builder는 선택된 장치의 프로필을 Candidate와 Export에 고정하고, 측정 q와 현재 Scene의 베이스 방향으로 중력 토크를 계산해 렌더 직전 Sim FK에 적용한다. Builder 렌더러에는 원본 측정 q를 넘겨 한 번만 적용한다. Real/Sim은 현재 장치 기본값을 연결 시 읽으며 화면에서 사용 여부를 전환할 수 있다. Precision Calibration의 **Sim 관절 보정 JSON 승인**은 다음 연결과 새 Candidate가 사용할 장치 파일을 갱신한다.

### Real/Sim 비교와 후보 선택

- Real/Sim은 선택한 기존 Scene의 Object ID·버전·URDF를 출발점으로 사용한다. 봉인된 실제 Side/Wrist를 같은 q의 새 Native 렌더와 비교한다. `render_context`의 실제 카메라·Robot FK, 원본·Sim·Overlay·Difference, 가능한 윤곽과 가림으로 원인을 판단한다.
- 이전 구조화 요청에서 `numeric`은 허용된 Pose·Camera 변경을 제안한다. 형상 수정은 `preview_asset`과 `accept_asset`을 통해 적용한다. `compare_views`에서 `crops`를 요청하면 동일한 `xyxy`의 실제 RGB와 Native RGB를 다음 요청에 첨부한다. `bind_observations`로 관측을 연결하거나 직접 `landmarks`를 제공할 수 있다. 직접 지정은 관측 ID, Object ID, 영상 좌표, Object 로컬 미터 좌표, 픽셀 불확실성, 특징을 식별한 이유를 기록한다. 형상이 바뀌면 해당 직접 관측은 다시 연결해야 한다.
- 같은 비교 집합에서 유지할 후보를 선택한다. 기존 점수보다 개선된 항목이 있고 선택에 사용하는 관측의 비교 지표가 악화되지 않아야 한다. 별도 확인용 Capture는 Agent의 수정 입력에서 빼고 후보 선택에 사용한다. 최종 독립 검증은 후보 선택에도 쓰지 않은 Capture에서 수행한다. [비교와 채택](src/real2sim_builder/automation.py#L15)
- 두 개 이상 실측 축에 연결된 등록 Mesh의 나머지 축이 추정인 경우, 직접 지정한 대응점을 `partially_measured_model`로 기록한다. 시각 비교와 Camera·Object 강체 Pose 시험에는 쓸 수 있다. K, 왜곡, Robot Base 또는 보정 검증용 기준점에는 포함하지 않는다.

## 5. Task·물리·Native Export

작업 목표는 Scene Object ID와 연결하고 기존 Workbench Task·평가 코드를 사용한다. Visual 렌더·Collision 형상·수동 중력/접촉·실제 Task 성능은 각자의 근거를 갖는다. Agent는 추정 질량·마찰을 출처와 함께 제안할 수 있다. 실제 물리 Step, 접촉이나 Task가 실행되지 않았으면 해당 상태를 기록한다.

검증된 Candidate에서 Builder가 기존 Exporter를 호출해 MuJoCo MJCF와 Isaac USD를 포함하는 불변 Review Package를 게시하고 Project에 등록한다. 엔진별 Native Pose와 Physics 준비 조건에는 Rig, Mapping, 센서, Calibration, 관성·Collision 또는 Articulation 바인딩이 포함된다. 부족한 항목은 엔진·모드별 이유로 남는다. Package 등록, Current Scene 채택, 실제 검증·승인은 각각 확인한다. [Export](src/real2sim_builder/export.py#L308) · [등록](src/real2sim_builder/registration.py#L91)

## 6. Visual Evidence·Stop/Resume

Candidate의 `evidence/index.html`과 `index.json`은 최초 Scene, 실제 렌더, 전후 변화, 자산 버전, 중단과 실패를 기록한다. 점이나 Box 주석, 실제 Blender 미리보기, Simulator 이미지의 출처를 표시한다. 실패한 렌더와 미확인 관측에는 상태와 사유를 남긴다.

Stop 후에는 유효한 체크포인트와 완료 작업을 보존한다. 기존 자산·입력·분석·체크포인트를 식별값으로 검사해 재사용한다. 오류, 예산 소진이나 수치 악화 시 유효했던 최선 후보를 유지한다. 상세 가이드 SHA는 현재 분석·모델링 식별값과 실행 Identity에 포함되므로, 이 문서를 고친 뒤 이어서 실행하면 관련 결과가 재검토될 수 있다. 이전 요청과 저장 자산은 당시 버전의 증거로 남는다.

## 7. 개발자 런타임 연결

| 문서 | 현재 적용 범위 |
|---|---|
| 저장소 루트 `AGENTS.md` | 개발용 Codex가 저장소를 수정할 때 적용한다. |
| `agent/WORKSPACE.md` | 새 Candidate를 준비할 때 `workspace/work/inputs/AGENTS.md`로 동결한다. Builder는 이 사본을 CLI의 `model_instructions_file`로 지정한다. |
| 생성된 `workspace/attempts/attempt_NNN/prompt.txt` | 이번 턴의 입력, 실험 환경, 초안 제출·개선 또는 정밀 정합 목적을 담는다. CLI에 stdin으로 전달한다. |
| `agent/AGENTS.md`, `BUILDER_GUIDE.md`, `CODEX_MODELING.md` | 이전 역할별 제작 요청이나 수동 모델링 경로의 지침과 작업 기록이다. 해당 Candidate의 기존 기록에 적용한다. |

현재 경로에서 `agent_workspace._execute_session()`은 동결된 지침과 실행 인자를 선택하고, `codex_cli.execute()`는 자식 프로세스 및 세션 이벤트를 관리한다. 제출 파일은 Builder가 호스트에서 검증한다. [작업 폴더와 제출 처리](src/real2sim_builder/agent_workspace.py) · [CLI 실행](src/real2sim_builder/codex_cli.py)
