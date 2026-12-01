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

**Scene Revision 하나에 MuJoCo용 MJCF(`scene.xml`)와 Isaac용 USD(`scene.usda`)가 함께 들어간다.** 두 파일은 같은 Scene에서 만들어지지만, Workbench는 실행할 엔진과 모드에 맞춰 런타임 모델을 구성한다. `refit_001-isaac-mujoco`의 색상 차이는 그 구성 과정에서 MuJoCo Physics가 패키지 조명 대신 자체 기본값을 사용하고, 영상 출력 경로에서도 색상 변환을 생략한 결과였다. [두 엔진 Export 호출부](../../real2sim_builder/src/real2sim_builder/export.py#L488)

### Export에서 만들어지는 파일

`Scene 만들기`와 `정밀 정합`은 실행 패키지를 발행하는 단계에 도달하면 `export_revision()`을 호출한다. Export는 Candidate의 Scene과 사용 중인 자산·로봇·카메라 정보를 임시 디렉터리에 복사하고 검증한 뒤, 프로젝트의 `exports/<revision>/`에 발행한다. 두 엔진 파일을 파서로 열고 엔진별 Pose/Physics 프로필을 생성한다. `register_export()`는 `project.yaml`의 `execution_packages`에 경로·Revision·Manifest SHA를 기록하고, `configuration/native-<manifest SHA>-<engine>-<mode>.json`으로 각 프로필을 연결한다. [자동 발행](../../real2sim_builder/src/real2sim_builder/automation.py#L337) · [Export 후 검증과 저장](../../real2sim_builder/src/real2sim_builder/export.py#L603) · [프로필 등록](../../real2sim_builder/src/real2sim_builder/registration.py#L91)

#### 신규 MuJoCo 실행 패키지

완성 가능한 로봇·물리 입력이 있으면 Export가 아래 실행 파일을 굽는다. `robot.bindings.mujoco.modules`가 베이스와 물체 모듈을 연결한다. `verify_package()`는 Manifest의 SHA와 상대 참조를 확인하고 두 엔트리를 MuJoCo로 열어 여섯 관절·액추에이터·카메라·물체 바인딩을 검증한다. [MJCF 발행 및 검증](../../real2sim_builder/src/real2sim_builder/exporters/mjcf.py)

| 파일 | 내용 |
|---|---|
| `scene_base.xml` | URDF에서 구운 SO-101 관절·관성·액추에이터·충돌·외형, 고정 환경 물체, 조명과 무왜곡 실행 카메라 |
| `objects/<object_id>.xml` | `spawn: recipe` 물체의 지오메트리와 자산 선언. 작업 물체는 free joint·질량·관성·마찰을 포함한다. |
| `scene.xml` | 베이스와 모든 선택형 물체를 include하는 엔트리. MuJoCo에서 직접 열 수 있다. |

Real/Sim은 전체 엔트리를 열고 q를 반영한 뒤 `mj_forward()`만 실행한다. Free joint가 있는 물체도 저장된 배치에 머문다. Source Demo에서 Recipe가 물체 일부를 선택하면 Workbench가 임시 디렉터리에 베이스와 해당 모듈만 include하는 엔트리를 만든다. 전체 선택은 같은 `scene.xml`을 연다. 임시 엔트리는 원래 패키지를 자산 기준 디렉터리로 사용한다. 모델에 구운 K는 유지하고 Real/Sim이 원본 렌즈 격자와 비교할 때 필요한 변환은 이미지에 적용한다. [모델 로드](../../robot_learning_workbench/src/robot_learning_workbench/engines/mujoco/model.py) · [비교 렌더](../../robot_learning_workbench/src/robot_learning_workbench/robot/scene_render.py)

#### 기존에 발행된 `refit_001-isaac-mujoco`

다음은 실제 `workbench_runs/scenes/colorblock-pickplace/exports/refit_001-isaac-mujoco/`에 남아 있는 레거시 패키지 구성이다. 이 Revision은 기존 경로로 실행하며 새 구조 검증에는 별도의 임시 Revision을 사용했다.

| 파일 | 내용과 사용처 |
|---|---|
| `scene.json` | 실행 진입점. Scene ID·Revision, 좌표 프레임, 물체·Visual/Collision·물성, 로봇과 6축 순서, 카메라 K, 엔진별 파일 경로를 담는다. |
| `authored_scene.json` | 패키지에 맞게 경로를 정리한 공통 Scene 정의. 엔진 조립에 필요한 로봇 링크 소유 관계와 물체·카메라 정의를 조회한다. |
| `scene.xml` | MuJoCo용 MJCF. 자세가 잡혀 있는 지오메트리, 재질·텍스처, 별도 충돌 지오메트리, 조명, 카메라를 담는다. 이 Revision의 파일에서 관절 선언은 **0개**다. |
| `scene.usda` | Isaac용 텍스트 USD 레이어. 기본 Prim은 `/Scene`이며 오브젝트 자산·재질·카메라·조명과 `/Scene/Robot`의 Articulation USD 참조를 포함한다. |
| `assets/so101-wrist-cam-2/isaac/so101_wrist_cam.usdc` | 바이너리 USD 로봇. `scene.json`에서 `robot.bindings.isaac.asset_path`로 가리킨다. 링크 관성·충돌·광학 프레임, 고정 베이스, 회전 관절과 각 관절의 드라이브가 들어 있다. |
| `assets/so101-wrist-cam/so101_wrist_cam.urdf` | 관절 이름·축·한계와 로봇 기구학의 기준 파일. `*.mujoco-dynamics.urdf` 파생 파일에는 MuJoCo 동역학에 필요한 손목 마운트 관성이 포함된다. |
| `camera_projection.json`, `calibration.json`, `effective_calibration.json` | 원본 렌즈 격자와 무왜곡 격자의 관계, 센서·관절 매핑, 이 Revision이 보관한 P2 보정 스냅샷을 각각 담는다. |
| `manifest.json`, `execution_profiles.json`, `provenance.json` | 보관 파일의 크기·SHA, 엔진별 Pose/Physics 설정, Candidate·원본 Scene·변환 출처다. |

카메라에 원본 렌즈 왜곡이 있으면 Export가 실행용 Scene에 `newCameraMatrix`와 0 왜곡 계수를 저장한다. `camera_projection.json`은 원본 K와 왜곡 계수를 함께 보존한다. 이 패키지의 Side/Wrist 실행 입력은 둘 다 640×480이다. MuJoCo는 K를 MJCF의 `resolution`·`sensorsize`·`focal`·`principal`로 표현한다. Isaac 런타임은 같은 실행용 K를 USD 카메라 aperture·offset과 네이티브 핀홀 렌즈 스키마에 연결한다. [실행용 투영 생성](../../real2sim_builder/src/real2sim_builder/export.py#L489) · [MJCF 카메라](../../real2sim_builder/src/real2sim_builder/exporters/mjcf.py#L102) · [Isaac 핀홀 변환](../../robot_learning_workbench/src/robot_learning_workbench/engines/isaac/env_cfg.py#L17)

### Workspace Pipeline에서 선택한 Scene을 읽는 순서

실제 `test_demo1.yaml`에서 선택과 물체 생성에 관여한 필드만 발췌했다. `scene`은 프로젝트 폴더를 지정하고 `scene_revision`은 그 프로젝트에 등록된 실행 버전을 고정한다.

```yaml
stage: source
engine: mujoco
inputs:
  scene: /home/hyeonhee/imitation_learnig_project/workbench_runs/scenes/colorblock-pickplace
  scene_revision: refit_001-isaac-mujoco
execution:
  single_task: "pick red block and place it in to the far paper cup"
objects: {}
```

1. **설정 저장.** `SourceSettings.select_revision()`이 선택을 YAML에 반영한다. `save_and_apply()`가 파일을 저장하면 `SourcePage.apply_script()`가 Prepare를 호출한다. [Revision 선택](../../robot_learning_workbench/src/robot_learning_workbench/ui/source_settings.py#L139) · [저장과 적용](../../robot_learning_workbench/src/robot_learning_workbench/ui/source_settings.py#L230) · [Prepare 호출](../../robot_learning_workbench/src/robot_learning_workbench/ui/source_page.py#L72)
2. **등록된 패키지 조회.** `prepare_recipe()` → `source_inputs()` → `registered_scene()` 순으로 호출된다. `scene_registration()`은 지정된 Revision을 정확히 찾고, Revision이 생략된 레거시 Recipe는 마지막 등록을 사용한다. `load_scene()`은 등록된 ID·Revision·Manifest SHA와 실제 파일의 SHA·크기·참조를 확인한다. Source는 그 Revision의 `physics` 프로필과 프로젝트에서 연결된 Leader 설정을 받는다. [Prepare](../../robot_learning_workbench/src/robot_learning_workbench/recipe.py#L400) · [Scene 조회와 Source 바인딩](../../robot_learning_workbench/src/robot_learning_workbench/scene_preparation.py#L219) · [Manifest 검증](../../scene_contract/src/scene_contract/package.py#L518)
3. **런타임 모델 생성.** MuJoCo Source의 `source.run()`은 `resolved_model_config()`로 Physics 설정과 Recipe의 물체 선택을 합성하고 `build_model()`을 호출한다. `objects: {}`이면 이 Revision에서 `spawn: recipe`인 블록 세 개가 런타임 모델에서 제외된다. 작업 문장은 학습·실행 기록에 전달되며 조작 물체 목록을 결정하는 필드는 `objects`다. 책상, 작업판, 두 컵과 롤러는 이 실행에서도 존재했다. [Recipe의 물체 순서](../../robot_learning_workbench/src/robot_learning_workbench/recipe.py#L587) · [Scene 물체 선택 규칙](../../scene_contract/src/scene_contract/objects.py#L4) · [Source 설정과 실행](../../robot_learning_workbench/src/robot_learning_workbench/engines/mujoco/source.py#L125)
4. **자세·영상 전달.** Source는 Leader 입력을 model rad로 변환하고, 보정이 켜져 있으면 해시로 고정한 P2 프로필을 Sim 입력에 적용한다. 이 실행은 패키지에 들어 있는 P2를 사용했다. MuJoCo의 `collect_episode()`는 현재 시뮬레이션 상태에서 Side/Wrist를 렌더하고, 같은 RGB 버퍼를 라이브 미리보기와 MP4 기록에 전달한다. [보정 프로필 우선순위](../../robot_learning_workbench/src/robot_learning_workbench/robot/effective_profile.py#L20) · [Leader 입력과 보정](../../robot_learning_workbench/src/robot_learning_workbench/engines/mujoco/source.py#L216) · [렌더 호출](../../robot_learning_workbench/src/robot_learning_workbench/engines/mujoco/source.py#L73) · [미리보기와 영상 기록](../../robot_learning_workbench/src/robot_learning_workbench/data/video.py#L31)

Real/Sim의 `real_sim_setup()`은 같은 등록 패키지의 `pose` 프로필을 선택한다. `PoseRenderer`는 Follower 측정 q를 읽는 세션에서 보정을 적용한 값을 Sim `qpos`에 넣고 `mj_forward()`로 자세를 갱신한다. 이 모드에서는 Scene의 저장 배치를 전부 표시한다. Source의 Physics에서는 Leader의 목표에 따라 물리 스텝을 진행하고, 선택한 블록이 다른 물체와 접촉하거나 움직일 수 있다. 두 실행의 로봇 자세나 물체 위치가 다르면 같은 조명 아래에서도 그림자는 달라질 수 있다. [Real/Sim 프로필 조회](../../robot_learning_workbench/src/robot_learning_workbench/ui/session_operations.py#L217) · [Pose의 q 적용](../../robot_learning_workbench/src/robot_learning_workbench/robot/pose_render.py#L100) · [Source의 스텝 실행](../../robot_learning_workbench/src/robot_learning_workbench/engines/mujoco/source.py#L86)

### 레거시 MuJoCo에서 색과 그림자가 달라졌던 코드

두 실행 기록은 모두 `exports/refit_001-isaac-mujoco/scene.json`을 가리켰다. 매니페스트 SHA도 `18ece7292b91050f9ff06d49b5f047eb5a272f0d0628f62367783aaa9703d579`로 일치했다. 실행 설정의 접미사만 Real/Sim은 `-mujoco-pose.json`, Source는 `-mujoco-physics.json`이었다.

| 차이가 생긴 경계 | 수정 전 동작 | 현재 동작 |
|---|---|---|
| `engines/mujoco/model.py`의 `build_model()` | `pose_only`일 때 패키지의 `<visual>`과 `<light>`를 복사했다. Physics는 자체 headlight와 방향광을 생성했다. 이 Revision의 패키지 headlight diffuse는 `0.7`이었고, Physics의 자체 값은 `0.2`였다. Physics의 방향광에는 `castshadow="false"`가 들어갔다. | `_apply_revision_lighting()`을 두 모드에서 호출한다. 패키지의 `<visual>`, `<statistic>`, `<worldbody/light>`를 적용한다. 따라서 `light_capture_key`의 방향·색과 그림자, headlight, 렌더 설정이 같이 전달된다. |
| 로봇 외형 재질 | 구형 패키지에 임시 재질이 들어 있는 경우 Pose 코드만 리그 기본 외형 보완을 적용했다. | `_restore_unassigned_robot_colors()`를 공통 적용한다. 지정된 호환 리그의 미지정 외형에만 적용하며, 패키지에 명시된 재질과 색 근거가 있으면 보존한다. |
| `engines/mujoco/rendering.py`의 `camera_rgb()` | 공통 카메라 함수는 MuJoCo 버퍼를 바로 반환했다. Real/Sim의 `NativeRenderer.render()`만 Pose 결과를 sRGB로 변환했다. Source는 변환 전 버퍼를 영상에 사용했다. | 공통 카메라 함수가 RGB 변환을 한 번 적용한다. Real/Sim·Source 모두 변환된 프레임을 받는다. MuJoCo Annotation·DataGen·Sim Eval의 이 함수 호출도 같은 RGB 처리를 받는다. |

레거시 Physics는 저장 상태 호환을 위해 기존 방식대로 모델 SHA를 계산한다. 신규 MJCF의 모델 SHA는 패키지 Manifest와 선택한 모듈 경로에서 계산한다. 두 모드에서 같은 모듈을 열면 모델 SHA도 같다. 이미 저장된 MP4는 수집 당시 프레임을 보존한다. [조명·재질 생성과 레거시 상태 지문](../../real2sim_builder/src/real2sim_builder/exporters/mjcf_articulation.py) · [공통 카메라 RGB](../../robot_learning_workbench/src/robot_learning_workbench/engines/mujoco/rendering.py#L9) · [sRGB 변환](../../real2sim_builder/src/real2sim_builder/rendering.py#L501)

### Isaac이 USD를 읽어서 실행하는 방식

`usd.export()`가 Scene 물체를 USD Prim으로 표현하고, 라이브러리 자산은 USD 참조로 연결한다. 재질은 `UsdPreviewSurface`와 필요 시 텍스처를 쓰며, Collision과 마찰·질량은 USD Physics 속성으로 표현된다. 이 Revision의 `scene.usda`에는 `light_capture_key`와 Exporter가 추가한 `AmbientLight`·`KeyLight`도 들어 있다. `compose_robot()`은 `/Scene/Robot`에 `.usdc`를 참조시키고 Scene의 로봇 베이스 자세를 적용한다. [USD Exporter](../../real2sim_builder/src/real2sim_builder/exporters/usd.py#L18) · [USD 조명](../../real2sim_builder/src/real2sim_builder/exporters/usd.py#L102) · [Scene에 로봇 USD 결합](../../real2sim_builder/src/real2sim_builder/exporters/isaac_robot.py#L305)

Isaac Source의 `build_env_cfg()`는 다음 순서로 Scene을 조립한다.

1. `scene_execution_inputs()`가 패키지에 등록된 Articulation USD와 URDF·관절 순서·초기 q·카메라를 확인한다. Workbench의 입력 q는 model rad이고, Articulation USD에 기록된 회전 관절 한계는 URDF의 rad 값을 도로 변환해 작성한다. [Isaac 실행 입력 검사](../../robot_learning_workbench/src/robot_learning_workbench/engines/isaac/env_cfg.py#L392) · [USD 관절 한계와 드라이브](../../real2sim_builder/src/real2sim_builder/exporters/isaac_robot.py#L185)
2. `write_scene_assets()`가 패키지의 `/Scene`을 참조하는 런타임 `static.usda`와 물체별 레이어를 만든다. 중복 로봇·카메라를 비활성화하고, Recipe에서 제외한 물체를 빼고, 물리 모드의 가동 물체와 컵을 별도 인스턴스로 배치할 수 있게 구성한다. 이 파생 레이어는 실행 디렉터리에 쓴다. [USD 런타임 레이어](../../robot_learning_workbench/src/robot_learning_workbench/engines/isaac/env_cfg.py#L129)
3. `ArticulationCfg`로 로봇 USD를 Spawn하고, `RigidObjectCfg`로 물체·컨테이너를 연결하며, Scene의 좌표계에서 계산한 Side/Wrist 카메라를 생성한다. IsaacLab이 추가하는 런타임 `DomeLight`도 있다. [Isaac 로봇·물체·센서 구성](../../robot_learning_workbench/src/robot_learning_workbench/engines/isaac/env_cfg.py#L318) · [Isaac Source 진입점](../../robot_learning_workbench/src/robot_learning_workbench/engines/isaac/source.py#L196)

기존 `refit_001-isaac-mujoco`를 MuJoCo에서 열면 `scene.xml`의 지오메트리·재질·조명에 URDF의 관절을 연결한다. 신규 패키지에서는 이 결합이 Export에서 끝난다. Isaac은 별도로 발행한 Articulation USD를 Spawn한다. 같은 Revision을 쓰면 두 엔진이 공통 배치·카메라·물성 선언을 출발점으로 사용한다. 엔진 간 색과 접촉 결과는 조명·렌더러·충돌 및 물리 솔버의 차이를 포함해 별도로 확인한다. [MuJoCo 모델 로더](../../robot_learning_workbench/src/robot_learning_workbench/engines/mujoco/model.py)

### 확인 결과와 재현 근거

| 검증 | 관찰 결과 |
|---|---|
| 실제 패키지 재조회 | `verify_package()`로 Manifest의 177개 파일과 엔진 참조를 확인했다. USD Stage의 기본 Prim은 `/Scene`, Articulation Root는 `/Scene/Robot/Joints/root_joint`였다. 회전 관절 6개가 존재했다. |
| 수정 전 집중 검사 | Physics의 패키지 조명 `light_revision_key` 조회와 Source 미리보기의 sRGB 일치 검사에서 각각 실패했다. |
| 수정 후 MuJoCo Native 비교 | 실제 `refit_001-isaac-mujoco`에서 q·카메라 픽셀 격자·물체 배치를 동일하게 설정했다. Real/Sim Pose와 Source Physics의 **Side·Wrist 모두 차이 픽셀 0개**, RGB 채널 최대 차이 0이었다. `objects: {}`를 재현한 별도 렌더에서는 세 블록만 제외되고 Scene 조명과 그림자가 남았다. |
| 기존 상태 및 집중 검사 | `demo_004`의 기존 모델 SHA가 같았으며, 저장된 integration state를 원래 배열과 정확히 동일하게 복원했다. 관련 집중 테스트 13개와 `git diff --check`가 통과했다. |
| 검증 범위 | 이번 Isaac 검사는 저장된 패키지의 파일 무결성과 USD의 관절·Articulation 구조까지다. 패키지에는 두 엔진의 Pose/Physics 준비가 `READY`로 기록돼 있고 `physical_verified`는 `false`다. 이번 외형 비교에서 Isaac 실행 영상이나 엔진 간 물리 동등성은 확인되지 않았다. |

검증 이미지와 기존 실행 로그는 다음 로컬 경로에서 열 수 있다. 비교 시트는 각 행의 왼쪽이 Side, 오른쪽이 Wrist다. 수정 후 시트의 첫 두 행은 같은 물체 배치이며 마지막 행은 Recipe에 블록을 지정하지 않은 경우다. [조명 일치 테스트](../../robot_learning_workbench/tests/test_mujoco_appearance.py#L22) · [Source 미리보기와 MP4 테스트](../../robot_learning_workbench/tests/test_source_preview_marker.py#L38)

```text
수정 전 비교  /tmp/real2sim-source-appearance-3d9gv7t4/comparison.png
수정 후 비교  /tmp/real2sim-source-scene-lighting-oc7k15e1/comparison.png
집중 테스트   /tmp/verify-real2sim-x3ye9qtn/tests.log
Source 실행   workbench_runs/source/demo_004/run.json
```
