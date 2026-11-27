# 03. Camera, Asset, URDF와 두 Native 엔진

## URDF와 측정 q에서 카메라 위치까지

`scene_preparation.robot_variants()`가 Workspace의 Rig Manifest를 찾는다. 선택한 `rig.yaml`은 URDF 및 의존 파일, Joint Mapping과 공유 좌표의 출처를 연결한다. Builder가 Project 입력으로 가져올 때 SHA와 파일 구성을 검증한다. 기존 Capture에서 Rig를 확인할 수 있는 경우도 있으며, Capture와 선택한 Rig의 비교는 소스 모델·관절 이름 및 순서·Mapping과 호환 조건에 따른다. [Rig 목록과 선택](../../robot_learning_workbench/src/robot_learning_workbench/scene_preparation.py#L20) · [import_robot_rig](../../real2sim_builder/src/real2sim_builder/evidence.py#L482) · [Capture Rig 확인](../../real2sim_builder/src/real2sim_builder/capture.py#L124)

측정 q는 Follower 피드백에서 모델 정의의 이름과 rad 단위로 바꾼 관절 벡터다. 카메라에 해당하는 관측에는 이미지와 시각·해당 q를 연결한다. 저장된 예시 Capture의 클록은 호스트 수신 시각이며 하드웨어 노출 동기화는 확인되지 않았다. 정합 디버깅에서는 q의 값과 함께 관절 순서, 방향·오프셋을 정의하는 Mapping, 캡처 시각 기준을 봐야 한다. [Capture 봉인 계약](../../robot_learning_workbench/src/robot_learning_workbench/robot/snapshots.py#L284) · [Capture 관측 Scene](../../real2sim_builder/src/real2sim_builder/capture.py#L427)

- **Side**는 World에 고정된다. 로봇이 움직일 때 카메라의 World Pose는 일정하고 로봇 및 물체의 화면 내 관계가 바뀐다.
- **Wrist**는 링크에 고정된다. World에서 카메라까지는 `World←RobotBase × RobotBase←Link(q) × Link←Camera`다. 두 사진에서 q가 달라도 마지막 Mount 변환은 공유한다. 새 Agent는 사전 범위가 없는 경우에도 광학 근거를 인용해 링크 상대 변환을 추정한다. 기존 측정 및 보정 범위가 있으면 적용하고 물리 Mount는 보호한다.
- **휴대폰** 사진의 가상 카메라는 촬영 프레임마다 독립적인 K와 Camera Pose를 가질 수 있다. 하나의 3D 장면을 투영하고, 관측만으로 추정한 K·Pose·Scale은 추정 출처를 유지한다. Model Reference에는 장면 카메라를 만들지 않는다.

Projection은 Optical Camera의 +X 오른쪽, +Y 아래, +Z 전방을 사용한다. K는 이미지의 픽셀 격자에 종속된다. 예를 들어 640×480 원본을 크기가 절반인 픽셀 격자로 옮기면 `fx`, `fy`, 주점과 픽셀 변환을 함께 다뤄야 한다. K를 바꾸지 않고 영상을 줄이면 카메라가 움직인 것처럼 비교 오차가 발생한다. [계획의 Camera 검사](../../real2sim_builder/src/real2sim_builder/authoring.py#L1698) · [Wrist 보정 검사](../../real2sim_builder/src/real2sim_builder/authoring.py#L99) · [Isaac K 변환과 조회](../../robot_learning_workbench/src/robot_learning_workbench/engines/isaac/env_cfg.py#L43)

**Precision Calibration 탭**에는 로봇 피드백과 Mapping의 관측·저장 경로가 있다. `mapper_from_scene()`가 해당 Mapping의 역할과 적용 단계, URDF 결합을 검사한다. Scene 정합은 이 측정 q를 입력으로 삼아 Camera나 Pose 제안을 평가한다. 영상 정합만으로 엔코더 Mapping이나 물리적 손목 설치가 보정되지는 않는다. [Precision UI](../../robot_learning_workbench/src/robot_learning_workbench/ui/precision_page.py#L12) · [Precision Session](../../robot_learning_workbench/src/robot_learning_workbench/robot/precision.py#L10) · [Mapping Reader](../../robot_learning_workbench/src/robot_learning_workbench/robot/calibration.py#L430) · [URDF 링크 변환](../../real2sim_builder/src/real2sim_builder/calibration/geometry.py#L132)

## Library의 Asset과 Scene의 Instance

컵 Asset 버전에는 로컬 좌표의 Visual, 별도 Collision, 재질·텍스처와 출처가 있다. Scene의 컵 Instance는 그 버전을 참조하고 World 또는 부모 프레임의 Pose를 별도 기록한다. 컵을 3 cm 옮기는 작업은 Scene Pose 수정이다. 컵 내벽 형상을 고치는 작업은 자산의 새 버전을 만든 뒤 새 버전을 연결한다. 같은 종류로 보이는 컵 두 개는 서로 다른 Object ID와 위치를 가질 수 있으며 명시적으로 검증한 같은 Asset을 사용할 수도 있다.

- **Visual**은 화면에 렌더할 모양과 표면 색·재질을 표현한다. Blender의 각 제작 그룹은 로컬 기준 Transform으로 내보낸다.
- **Collision**은 물체가 닿는 표면을 정의한다. 속이 빈 컵의 바닥과 여러 볼록 벽 조각을 따로 두면 열린 공간이 남는다. 바깥을 감싸는 볼록 덩어리 하나는 입구와 내부를 막을 수 있다.
- **물성**은 mass, inertia, friction 같은 Dynamics 입력이다. VLM의 물성 추정은 출처·근거를 남긴다. Geometry와 관성값이 유효하다는 판정은 실제 무게나 접촉 성능의 검증과 별개다.

`inspect_usda()`와 변환 경로가 단위·기본 Prim·파일 참조·메시와 재질을 읽는다. `register_object_asset()`이 Workspace Library에 버전과 내용 SHA를 등록하고 `verify_object_asset()`이 로딩 시 자료를 검사한다. `publish_object_asset()`은 기존 Project 로컬 버전이나 다른 Workspace 버전을 명시적으로 가져온다. Object Library UI가 버전과 3D Preview를 보여주고, 기존 Object에 버전을 지정하거나 Candidate에 Instance를 추가한다. [Library UI](../../robot_learning_workbench/src/robot_learning_workbench/ui/object_library.py#L9) · [USDA 읽기](../../real2sim_builder/src/real2sim_builder/object_assets.py#L56) · [등록](../../real2sim_builder/src/real2sim_builder/object_assets.py#L208) · [검증](../../real2sim_builder/src/real2sim_builder/object_assets.py#L275) · [공용 게시](../../real2sim_builder/src/real2sim_builder/object_assets.py#L334) · [Instance 편집](../../real2sim_builder/src/real2sim_builder/object_assets.py#L360)

다음은 Asset Reader가 보는 필드만 추린 예시다. `files`는 실제 USDA·텍스처·변환 산출물의 상대 경로와 SHA를 보관한다. 같은 `asset_id` 아래 동일한 내용 SHA가 있으면 기존 버전을 돌려주고, 변경된 내용에는 다음 번호를 지정한다. `collision_status`는 Collision을 제작했는지 나타내며 `physical_verified`와 분리된다. [Manifest 작성과 중복 검사](../../real2sim_builder/src/real2sim_builder/object_assets.py#L242)

```yaml
schema: real2sim.object-asset/1
asset_id: cup_example
version: v002
entry: usd/cup.usda
units: m
up_axis: Z
collision_status: AUTHORED_UNVALIDATED
physical_verified: false
```

## Native Export의 생산자와 소비자

1. **Build.** `export_revision()`은 Candidate Scene, asset 버전, Rig, Camera와 Calibration 입력에서 Manifest를 만든다. URDF→Mesh→재질→텍스처와 USD 의존 파일을 패키지 내 경로로 닫는다. `authored_scene.json`은 공통 정규 Scene 데이터를 담으며 Native 실행에서도 소비한다. [export_revision](../../real2sim_builder/src/real2sim_builder/export.py#L308)
2. **엔진 출력과 Parser.** MuJoCo용 `scene.xml`과 Isaac용 `scene.usda`를 만들고 해당 Parser로 여는 것을 확인한다. `verify_package()`는 경로·Revision·Manifest SHA와 파일 폐쇄성을 검사한다. 파일을 열 수 있어도 특정 Rig의 관절·센서 실행이나 동역학은 후속 검사 대상이다. [MJCF Exporter](../../real2sim_builder/src/real2sim_builder/exporters/mjcf.py#L30) · [USD Exporter](../../real2sim_builder/src/real2sim_builder/exporters/usd.py#L18) · [verify_package](../../real2sim_builder/src/real2sim_builder/export.py#L290)
3. **Pose/Physics 준비 및 등록.** `native_profiles()`가 URDF와 Robot Collision, model-bound Follower Mapping, Side/Wrist 역할 및 640×480, Wrist FK와 고정 Side, 시작 q를 검사한다. Physics는 동적 물체의 mass/friction과 각 엔진이 요구하는 관성 및 Articulation도 검사한다. `register_export()`는 같은 패키지의 등록을 재처리할 수 있고, 다른 SHA나 같은 Revision의 충돌은 거부한다. [Native 준비 판정](../../real2sim_builder/src/real2sim_builder/registration.py#L8) · [등록](../../real2sim_builder/src/real2sim_builder/registration.py#L91)
4. **Native 실행.** Real/Sim은 Pose 프로필에서 측정 q를 넣고 FK로 렌더한다. Workbench가 물리 단계를 동작시키는 Source/DataGen/Sim Eval은 Physics 프로필을 사용한다. MuJoCo는 설정과 URDF 기반 관절·Camera·Object를 모델로 만든다. Isaac은 카메라 스키마와 Articulation USD를 런타임에 사용한다. 입력이 부족한 엔진은 구체적인 이유와 함께 차단된다. [MuJoCo 모델](../../robot_learning_workbench/src/robot_learning_workbench/engines/mujoco/model.py#L219) · [Isaac 구성](../../robot_learning_workbench/src/robot_learning_workbench/engines/isaac/env_cfg.py#L235) · [실제 준비·차단 사례](05-bug-fixes-explained.md)
