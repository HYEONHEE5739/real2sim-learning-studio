# Scene·Recipe·Episode·실행 기록 데이터 계약

2026-10-25 최종 결정: 새 플랫폼 개발 기준은 **Isaac Sim5.1 / Isaac Lab2.3 / LeRobot0.4.1 / MuJoCo3.3.7**이다. 업그레이드는 진행하지 않는다. 최신 버전 조사는 참고 이력이며 신규 환경 분리·분리 추론·업그레이드 대응 코드는 개발 범위에 포함하지 않는다. 기존 UI/엔진 worker의 필요에 따른 프로세스 분리는 유지한다.

2026-10-25 보완: MuJoCo Finger Collision을 새 실행 패키지에 포함하고 manifest.json의 내부 상대 path/크기/SHA로 등록한다. 로더도 해당 패키지 root에서 해석하며 기존 repo의 절대 경로 fallback을 사용하지 않는다. 다른 경로·기존 repo 미노출 조건에서 loading/source hash/contact 자료를 검증해야 한다. 기존 v8은 그대로 둔다.


이 자료를 읽고 기록하는 함수의 입력·출력·오류·commit/Resume·UI 메시지 계약은 [API·Interface 명세](interfaces.md)에 구체화한다. 아래 예시는 저장 의미를 설명하며, 검증된 Schema 구현이나 실행 결과를 뜻하지 않는다.

2026-10-25 당시 구현 기록 — S01 Scene 파일 계약 (`git show f37be8a:docs/s01-scene-package.md`)과 S02 Frame/보정 관계 (`git show f37be8a:docs/s02-frames-calibration.md`)를 구현했다. 현재 reference Frame Graph와 Calibration 선언/fit binding을 검증한다. T01 (`git show f37be8a:docs/t01-task-registry.md`)에서 명시 Task 목록·선언·dataclass 파라미터/Scene ID 참조 검증을 구현했다. T02 (`git show f37be8a:docs/t02-pick-place.md`)의 v8 순수 판정/상태·입력 필드/등록과 B01 phase 대조도 구현했다. T03 (`git show f37be8a:docs/t03-placement-reset.md`)의 v8 bbox Fixed/Random·RNG/검사도 구현했다. T04 (`git show f37be8a:docs/t04-collision-contact.md`)의 지원 다면체/평면 접촉 배치도 구현했다. D01~D04 (`git show f37be8a:docs/episode-data-bundle.md`)에서 Episode 저장/영상·변환·Resume/참조 계약의 파일 범위를 구현했다. R01~R03 (`git show f37be8a:docs/recipe-execution-bundle.md`)의 저장 Recipe/준비·로컬 worker/IPC 기반도 구현했다. 당시에는 v8 변환과 실행 단계가 미구현이었다. 현행 실행 계약은 아래 5~7절과 [Stage 정의](../robot_learning_workbench/src/robot_learning_workbench/recipe.py)를 따른다.

작성일: 2026-10-25. [통합 아키텍처](architecture.md)의 구현 전 상세 설계다. 예시의 파일·함수 이름은 새 계약 제안이며 아직 실행할 수 있는 파일을 생성하지 않았다. 예시용 Scene 경로는 실제 변환된 패키지 경로가 아니다.

## 1. 계약을 나누는 기준

| 자료 | 작성자 → 소비자 | 저장 제안 | 의미 |
|---|---|---|---|
| 편집 프로젝트 | Builder → Builder | 기존 편집 기능을 정리한 프로젝트 자료 | 후보/증거/미완료 작업; 실행 Revision과 구분 |
| 실행 Scene | Builder → Workbench/개발자 | JSON + native Asset | 불변 Revision, 기준 Geometry/Calibration |
| Capture 자료 | Workbench → Builder | 작은 JSON index + 원본 이미지/측정 파일 | 타임스탬프·장치/모델 identity·measured/command·좌표/단위·원본 hash |
| Recipe | 사용자/UI → worker | YAML | 한 단계의 선언, 자체 계산 언어 없음 |
| 실행 기록 | worker → UI/재현/Resume | JSON 요약 + JSONL 이벤트 + 저장 YAML | 실제 사용 설정/입력 identity/오류/진행 |
| Episode | Source/Annotation/DataGen → 후속 단계 | JSON index + HDF5 배열 + 영상 | 기록 시점·재생 상태·Annotation 보존 |
| 공식 학습 자료 | 변환/외부 → LeRobot | 공식 Dataset/Policy 형식 | 프로젝트 전용 Reader 없이 사용 |

JSON/YAML이라고 모든 것을 문자열 딕셔너리로 넘기지 않는다. 로딩 시 검사하고 계산에는 typed dataclass 또는 배열/수치 인자를 사용한다. 별도 객체 계층을 다중 변환하지 않는다.

## 2. Scene 패키지의 실제 파일 제안

v8의 profile.json은 9,926 bytes, task.json은 6,211 bytes, physics.json은 8,788 bytes, manifest.json은 33,231 bytes였다. Object·frame 정보는 함께 조회되며 작고, 기존 profile/task/physics에는 중복·Workflow 의미가 섞여 있다. 따라서 5개 책임을 5개 파일에 기계적으로 분리하지 않는다.

```text
scene_id/revision/
  scene.json                 # Object/frame/Geometry/Joint/엔진 설정/검증 요약/참조
  calibration.json           # 보정 record와 적용 의미·모델 identity·근거 참조
  manifest.json              # 실제 파일 목록과 SHA-256
  assets/
    robot/                   # 원본 identity용 URDF, 실행용 보정 자산, collision 부품
    scene/                   # USD/MJCF, mesh, texture, object fragments
  calibration/               # 실행에 필요한 encoder/camera 등 실제 자료
```

`scene.json`에 Object/frame/검증 요약을 묶고 Calibration을 분리한다. Calibration은 장치/모델 identity·적용 순서에 대한 독립 검토 대상이며 여러 Object가 참조한다. 파일 목록은 양이 더 많고 자동 생성되므로 manifest로 분리한다. 원본 사진/실험 증거는 모두 포함하지 않고 ID/SHA-256/보존 위치를 참조한다. 이 세 파일은 현재 데이터 기반 제안이며 대형 Scene에서 실제 이점이 생기면 Schema revision으로 분할할 수 있다.

### scene.json 필드

| 필드 | 내용 / 불변 조건 |
|---|---|
| `schema_version`, `scene_id`, `revision` | 문법 버전과 Scene identity; ID와 디렉터리명은 별개 |
| `units` | length=m, angle=rad, time=s, mass=kg; 카메라 K는 pixel |
| `frames` | frame ID → parent, `T_parent_from_frame` 4×4, 기준 상태 의미 |
| `objects` | ID → name, role, frame, Geometry/Collision/Physics/Joint, engine bindings |
| `robot` | 모델/실행 자산 참조·관절 순서·기준 base·명령/관측 매핑 참조 |
| `cameras` | resolution, optical/mount frame, intrinsics/distortion 보정 record 참조; K 수치 중복 없음 |
| `supports` | 작업면 ID, frame, plane/영역, 배치 제약 참조 |
| `engines` | Isaac/MuJoCo 자산 진입점·실행 물성/센서 조건·시간 간격 |
| `calibration` | 상대 경로 `calibration.json`; 보정 값 중복 없음 |
| `manifest` | 상대 경로 `manifest.json` |
| `validation` | execution/geometry/physics/calibration 검증 상태와 보고서 참조 |

role은 `robot`, `camera`, `environment`, `task_object` 등 생성 선택 책임을 표현한다. 환경 role을 영구 정적 물체로 제한하지 않는다. Joint가 있는 문/서랍도 표현 가능하다. 실행 중 움직인 pose를 기준 Metadata에 써 넣지 않는다.

Object Geometry는 visual과 collision을 구분한다. 각 collision part는 primitive 파라미터 또는 파일/엔진 형상 참조, 로컬 Transform, scale를 가진다. 동일 mesh 바이트는 한 번 보관한다. 엔진의 convex decomposition이 다르면 engine binding에 다른 collision representation을 명시한다. Placement 판정이 과거 치수로 계산했다면 그 치수는 `task_geometry`의 의미 있는 파라미터로 보존하고 새 collision mesh에서 임의 재추정하지 않는다. T02의 task_geometry 소비 필드는 dimensions_m와 컵의 wall_m/bottom_diameter_m다. 검증된 Scene에서 private 계산 cache로 연결하고 Recipe 필드로 중복 입력하지 않는다. grasp_inputs/placement_points는 실행 중 수치 전달 자료이며 새 Metadata나 Episode 필드를 자동 생성하는 계약이 아니다.

같은 local Transform을 frames와 Geometry 양쪽에 저장하지 않는다. 이름 붙인 frame이 있으면 Geometry는 frame ID를 참조하고, 독립 좌표계로 조회할 필요가 없는 형상 offset은 해당 Geometry 안에 한 번만 둔다. camera K·distortion의 수치 원본은 Calibration record/참조 파일이며 camera 항목은 그 ID를 사용한다. 엔진이 요구하는 파생 K는 로딩 시 계산하고 적용 알고리즘/결과를 실행 기록에서 추적한다.

엔진 binding은 Object별로 명시한다. Isaac은 Asset 상대 경로·prim 경로·rigid/articulation/contact 관계를, MuJoCo는 MJCF fragment/entry와 body/joint/geom 이름을 가진다. 하나의 Object에 여러 geom을 허용한다. 실제 엔진 lookup과 대조하고 누락·중복 binding은 오류다. 비선택 Object를 제거할 수 없는 통짜 Asset은 export에서 선택 가능한 구조로 준비한다. 숨기기나 충돌 비활성을 미생성의 대체로 사용하지 않는다.

Joint 정보는 parent/child·type·axis·origin·limit·기준 joint state를 명시한다. 동적 joint frame의 Metadata Transform은 **기준 상태**이며 실시간 값은 엔진에서 얻는다. Task가 joint 값을 사용할 때 관절 이름과 단위를 검증한다.

예전 `cup_a → cup_a_visual` 대응은 새 logical Object `cup_a`의 visual/collision binding으로 명시한다. 문자열 규칙으로 `_visual`을 붙여 추측하지 않는다. 기존 기록의 ID 변환표는 migration 보고서에 남긴다. 블록 ID는 가능한 한 cube_red/blue/green을 유지한다.

### Transform과 좌표 규약

열벡터를 사용하고 `p_parent = T_parent_from_frame @ p_frame`이다. 행렬은 JSON에서 행별 배열로 저장한다. 오른손 좌표계이며 원본 optical 축 규약을 명시한다. 4×4 행렬이 기본 자세의 유일한 기준이고 quaternion/Euler를 중복 저장하지 않는다.

S02에서 Frame의 parent/T_parent_from_frame/state=reference 및 선택 dynamic_source를 검증한다. world가 유일 root이며 그 행렬은 canonical identity다. parent 누락/cycle/별도 root는 오류이고 dynamic_source의 기준값을 현재 pose로 대체하지 않는다. current 요청은 엔진 소유 상태를 사용해야 하며 공통 resolve_transform은 거부한다. Object/Robot/Camera/Support/Geometry의 명시된 frame 참조와 local_transform도 검증한다.

Recipe에서 명시 자세는 `orientation: {frame: <id>, quat_wxyz: [...]}`로 한다. quaternion은 finite·단위 길이 검사 후 사용하고 xyzw/wxyz 자동 추측을 하지 않는다. 내부 SciPy 호출에는 필요한 순서 변환을 한 지점에서 명시한다. 기본 자세 생략 시 Object 기본 frame chain으로 자세를 얻으며 Recipe 위치 frame으로 숫자를 재해석하지 않는다.

카메라 optical→MuJoCo camera convention, Isaac render intrinsics 등 기존 실행 변환은 엔진 코드가 소유한다. 원본 K/Transform을 새 Metadata로 바꾸며 렌더 편의를 위해 원본 값을 덮어쓰지 않는다.

### Calibration 적용 계약

`calibration.json`은 `schema_version`, `records`(보정별 ID), `evidence`(ID/SHA-256/location)를 둔다. 각 record는 다음 의미를 가져야 한다.

| 항목 | 요구 |
|---|---|
| 종류/대상 | encoder mapping, camera intrinsic/extrinsic, robot residual 등 구분 |
| 모델 identity | 원본 모델/보정된 실행 모델을 각각 식별; 단순 경로 비교 금지 |
| 입력/출력 의미 | raw counts, model radians, 관측/명령 구분, 관절 순서 |
| 변환 | 공식/알고리즘 version과 수치 파라미터; YAML/JSON 실행식 없음 |
| 적용 상태 | `baked`(실행 Asset에 반영) 또는 `runtime`, 단계·적용 대상·순서 |
| 결과/근거 | 실행 필수 값/파일, 외부 증거 ID, verified/estimated 등 원래 상태 |

원본 보정 프로필은 Calibration 자료로 보존하며 읽는 값의 유일한 원본 위치를 정한다. 같은 수치를 JSON record와 원본 파일 양쪽에 독립 작성하지 않는다. 기록된 적용 모드가 맞지 않으면 중단한다. v8 precision residual은 geometry 보정이지 관절 명령에 다시 더할 offset이 아니다. 기존 encoder branch 선택·round/int 양자화·역변환·limits-only model 허용 조건도 알고리즘의 일부다.

S02는 baked/result Asset SHA, runtime phase/input/output/order_index, input_calibration_ids의 dependency/순서·Frame/joint/model identity와 중복 적용을 검사한다. Leader/Follower 관측은 다른 input_space, 관측/명령은 다른 phase다. fit 근거 dependency는 그 보정이 결과 Asset에 같이 baked되었다는 뜻이 아니다. v8 precision_bound_residual의 mapping fingerprint는 실제 Encoder 파라미터와 일치해야 하며, file-based 값은 load_scene에서 읽어 Manifest bytes SHA도 확인한다. direct validate_scene은 file payload를 읽지 않으므로 이를 완료된 파일 검증으로 간주하지 않는다. 실제 계산/단계 연결과 Encoder 모델 재결합 이관은 후속 구현이다.

캡처에서 생성한 원본 장치 프로필을 Builder가 임의 재추정하지 않는다. Builder는 Scene 정합 결과와 장치 프로필 identity를 묶고 runtime 적용 여부를 명시한다. 실행기는 패키지의 보정과 실제 장치 설정의 호환성을 확인한다. 시뮬레이션 완전성은 실물 장치 연결 성공을 뜻하지 않는다.

B03 근거 (`git show f37be8a:docs/b03-calibration-device.md`)에 따라 다음 의미를 보존한다. 이는 필드를 중복 추가하거나 기존 형식을 복사하라는 요구가 아니다.

- `Present_Position`은 호밍이 적용된 정수 RAW다. 실측값과 목표값은 `JOINTS` 순서의 절대 관절각 6개(rad)다. JSON 키 순서에 의존하지 않는다. 과거 `native` 기록의 팔은 도, 그리퍼는 퍼센트다. 요청값, 정수화 후 목표, 실측값을 구분한다. SDK 쓰기 성공만으로 실물 도달을 확정하지 않는다.
- saved profile의 원 모델 identity와 limits-only 메모리 binding의 실행 identity·persisted=false를 구분한다. 동일 수치/프로필을 중복 저장하지 않으면서 필요한 정확한 모델 증거를 패키지에 포함한다. URDF baked `R_origin × R_axis` 및 USD counterpart와 residual fitting의 mapping identity를 유지하고 command에 재적용하지 않는다.
- raw K/distortion, render K, optical mount와 runtime 동적 camera pose의 출처를 명시한다. 카메라/관절 시각은 host read interval이며 exposure/hardware sync 미가용이다. Capture의 quaternion xyzw와 Episode wxyz도 계약별로 구분한다.
- REVIEWED_MANUAL·physical_verified=false, runtime READY와 Builder UNVALIDATED를 각각 보존한다. Stop/cleanup·configure/send 실패의 effect가 불명확하면 오류/미확정으로 기록하며 토크 해제·실물 Task 성공을 만들어 채우지 않는다. 실제 장치/새 변환·엔진 적용 검증은 미완료다.

### 무결성·Revision

S01에서 Manifest를 `schema_version: 1`, `files: [{path, size_bytes, sha256}, ...]`로 구체화했다. Scene ID/Revision은 scene.json에 두고 Manifest가 그 파일을 hash로 고정한다. 실행 파일 참조는 `asset_path`/`asset_paths`, 추가 의존성은 `required_files`, 보정 파라미터 파일은 `parameters_file`이다. 이 필드들은 모두 package root 기준 상대 경로이며 Manifest 등록이 필수다. `parameters_file`과 inline `parameters`는 하나만 사용한다. prim_path·body/joint 이름·일반 문자열을 파일로 추측하지 않는다.

모델에 결합된 Calibration의 source_model_sha256/execution_model_sha256 및 선언된 input_asset_sha256는 해당 바이트의 Manifest 등록을 검사한다. Finger Collision, contact pad 및 보정 근거 URDF도 실행 소비 Metadata에 선언해야 한다. native 파일 내부에만 있고 Metadata·Manifest 양쪽에서 빠진 참조를 S01이 자동 발견하지 않으며, 공식 parser를 이용한 Export closure와 실제 loader 검증은 계속 후속 범위다.

manifest에는 정규화된 상대 경로·파일 크기·SHA-256을 중복 없이 기록한다. symlink가 패키지 밖 실행 파일을 가리키면 이동 가능한 export로 승인하지 않는다. 내부 참조는 실제 엔진의 기준 파일/meshdir 규칙대로 해석해 패키지 안에 닫혀 있어야 한다.

S01은 이동성을 위해 symlink target도 상대 경로만 허용한다. 현재 패키지 내부를 가리켜도 절대 target은 이동 후 원래 위치에 의존하므로 거부한다. 상대 target 역시 최종 regular file이 패키지 내부에 있어야 한다.

해시 순환을 피하기 위해 manifest는 자기 자신을 파일 목록에서 제외하고 scene.json/calibration.json/실행 자산을 포함한다. 실행 기록에 manifest 파일 자체의 SHA-256을 남겨 전체 목록을 고정한다. 동일 패키지를 이동하면 상대 경로/내용 hash가 같으므로 identity는 유지된다. Revision 레이블만 같고 hash가 다르면 오류다.

Scene registry DB를 만들지 않는다. 사용자가 지정한 패키지 위치 또는 설정된 소수 검색 루트에서 정확한 ID/Revision/hash를 찾아야 한다. 없으면 경로 선택을 안내할 수 있으나 최신 Revision으로 대체하지 않는다. 실행은 원본 패키지에 파일을 쓰지 않는다. 선택 물체 Scene 조합은 작업 임시 공간/메모리에서 수행한다.

## 3. Recipe 계약

### 공통 규칙

- `schema_version: 1`, `stage`, `inputs`, `execution`, `output`을 공통 축으로 한다. 선택 필드 생략과 빈 값은 구분한다.
- engine은 시뮬레이션 단계에서 `isaaclab` 또는 `mujoco`; Training 등에서는 입력하면 관련 없는 필드 오류로 안내한다.
- unknown field/중복 key/잘못된 type/NaN/Infinity, 임의 YAML object tag, include/상속/표현식은 허용하지 않는다. scalar/list/mapping만 해석한다.
- Recipe의 상대 경로는 **저장된 Recipe 파일의 부모** 기준이다. Scene 안 경로는 Scene 계약 기준이다. 사용자가 셸 문자열을 실행 명령으로 넣지 않는다.
- Scene ID는 Metadata에서 읽고 run이 정확한 Revision/hash를 고정한다. Source/DataGen 신규 실행은 Scene 입력 필요; Annotation은 입력 Dataset의 Scene identity를 기준으로 해석한다. 명시 Scene 경로가 있으면 동일 identity여야 한다.
- objects는 생성 목록이다. 생성 대상이 없거나 생략됐을 때 임의 기본 블록을 추측하지 않는다. 신규 v8 제공 Recipe에는 목록·배치 규칙을 명시한다. 과거 경로의 기본 동작은 변환할 때 명시 설정으로 옮겨 보존한다.
- 기준 환경은 목록에서 제외되어도 유지한다. task_object만 선택한다. 제거한 물체를 함수가 참조하면 오류다.
- DataGen IK는 고정 **Pinocchio DLS + Best Effort**다. `ik_solver`, `ik_failure_policy`, DLS 파라미터·점프 한도 override를 Recipe 필드로 제공하지 않는다. 과거 옵션을 포함하면 해당 field의 `RECIPE_INVALID`로 시작을 막으며, 값이 고정 정책과 같아도 무시하거나 자동 변환하지 않는다. Task 함수 등록도 다른 IK 경로를 선택하는 우회 수단으로 사용하지 않는다.

### 단계별 입력/출력

| stage | 입력·필수 의미 | 허용 특수 필드 / 결과 |
|---|---|---|
| `source` | Scene, 장치 매핑 | engine/objects; source Episode, 성공 gate 불필요 |
| `annotation` | source Dataset, 기록 Scene | engine/functions, auto/manual·환경 수; annotated 새 Dataset. objects 재배치 금지 |
| `datagen` | annotated Dataset + 호환 Scene | engine/objects/functions, seed·목표 성공수·시도 budget; 생성 Episode/실패 시도 |
| `simulation_evaluation` | Policy + Scene | engine/objects/functions, Episode 수·시간 제한; 결과/영상/지표 |
| `real_evaluation` | Policy + 장치/관측/보정 계약 | engine 없음, 실물 기록; Scene 계약이 필요하면 inputs로 명시 |
| `convert`, `merge` | 내부 Episode 또는 공식 Dataset 목록 | 공식 Dataset feature mapping/출력 repo ID |
| `train` | 공식 Local/Hub Dataset, 선택 Policy/공식 config | Scene/engine/objects/functions 불필요; checkpoint/log |
| `offline_validation` | Dataset + Policy | loss batch/샘플 결과 |
| `hub_upload`, `hub_download` | Dataset/Policy 경로·repo ID/commit | 공식 Hub 결과; credential 값 기록 금지 |
| `capture`, `precision_calibration`, `real_sim` | 장치/촬영·프로필 입력; real_sim은 Scene | 실제 기존 역할에 맞는 필드; 결과 자료/프로필. 모터 명령은 명시 실행 |

Curation의 선택/재생은 UI 상호작용이다. 저장/분할 작업은 선택된 Episode ID 목록을 결과에 기록해 재현한다. 이를 임의 Task 실행으로 추상화하지 않는다. 수동 Annotation의 mark/pause/skip도 실행 중 제어 메시지이며 Recipe를 매 프레임 다시 저장하지 않는다.

### 배치와 역할별 함수

각 Object의 `placement`는 `function` + `params`로 표현한다. 제공 함수 `placement.fixed_xy`/`placement.random_xy`를 기본으로 하고 새 Reset도 같은 등록 방식으로 추가한다. `functions`는 stage의 signal/acceptance/success/metrics 등 **의미가 정해진 역할**에 등록 함수를 연결한다. 사용자 YAML이 hook 순서나 엔진 step을 프로그래밍하지 않는다.

`params`는 함수가 선언한 타입·필수값·Object/frame/support 참조 계약으로 검사한다. 단계별 함수 역할에는 반환 종류(boolean/event/pose/metric)를 검사한다. 배열 shape/단위/환경 인덱스도 호출 계약이다. UI에 새 함수 전용 입력 폼을 만들지 않는다.

v8은 제공 Recipe에서 `rules: v8_preserved`를 명시한다. 이 규칙은 v8 보존 계산·3mm 여유·margin/separation을 정의하는 제공 기능이며 Scene 기준 형상은 Metadata에서 읽는다. 새 일반 규칙 `collision_contact`는 실제 collision Geometry/자세로 계산한다. v8에 자동 교체하지 않는다. 규칙 이름·정의와 사용 버전을 결과에 기록한다.

### Source 예시

```yaml
schema_version: 1
stage: source
engine: mujoco
inputs:
  scene: ../scenes/scene2_builder/v8_migrated/scene.json
  device_profile: ../devices/leader.json
objects:
  cube_red:
    placement:
      function: placement.random_xy
      params:
        frame: workspace
        support: marker_top
        rules: v8_preserved
execution:
  episodes: 10
output:
  directory: ../runs/source_red_001
```

`marker_top`는 새 계약에서 export할 support ID 제안이다. 실제 v8 marker shape/Transform으로 도출·검증해야 하며 현재 존재하는 ID라고 주장하지 않는다. 기본 자세는 Builder Metadata에서 얻는다. 실행은 선택하지 않은 blue/green을 생성하지 않는다.

### Annotation 예시

```yaml
schema_version: 1
stage: annotation
engine: isaaclab
inputs:
  dataset: ../runs/source_red_001/dataset
functions:
  acceptance:
    function: pick_place.annotation
    params: {object: cube_red, target: cup_a}
execution:
  mode: manual
  num_envs: 1
output:
  directory: ../runs/annotated_red_001
```

입력 Dataset의 Scene identity로 정확한 패키지를 찾는다.
동일 엔진 재생과 cross-engine Annotation을 구분해 기록한다. cross-engine도 동일 Scene/Calibration Revision을 사용하되 엔진별 실제 상태 복원 가능성·제어 의미를 검사한다. MuJoCo native solver 배열을 Isaac에 그대로 대입하지 않는다. 기존 canonical 상태 replay를 유지하며 엔진 간 bitwise 동등성을 주장하지 않는다.

### DataGen 예시

```yaml
schema_version: 1
stage: datagen
engine: mujoco
inputs:
  scene: ../scenes/scene2_builder/v8_migrated/scene.json
  dataset: ../runs/annotated_red_001/dataset
objects:
  cube_red:
    placement:
      function: placement.fixed_xy
      params:
        frame: workspace
        support: marker_top
        xy_m: [0.02, -0.01]  # 형식 예시; 실제 배치 검증 필요
        rules: v8_preserved
functions:
  signals:
    grasp:
      function: pick_place.stable_grasp
      params: {object: cube_red}
  acceptance:
    function: pick_place.v8_datagen
    params: {object: cube_red, target: cup_a}
execution:
  target_successes: 100
  max_attempts: 1000
  seed: 43
output:
  directory: ../runs/generated_red_001
```

max_attempts는 생성 budget 예시이며 Random XY 물체별 1,000회와 다른 카운터다. 기존 생성 seed 규칙(명시 seed와 Source seed 관계 포함)과 budget 계산을 보존한다. DataGen subtask 계획·offset·selection은 등록된 제공 Task의 선언에서 얻고 신규 Task는 자신의 선언을 추가한다. 위 acceptance는 이미 계산된 동일 grasp tracker의 latch를 읽고 중복 tracker를 생성하지 않는다.

위 예시는 IK 선택 필드 없이 **Pinocchio DLS + Best Effort**로 실행한다. 고정 수치는 상세 SPEC (`git show f37be8a:SPEC-simulation-workflows.md`)에 정의하고 시스템이 해석된 실행 기록에 넣는다. 유효한 candidate의 적용은 성공 Episode 채택과 별개이며, `pick_place.v8_datagen`은 기존 StableGrasp latch AND Placement를 유지한다.

### Simulation Evaluation / Training 예시

```yaml
schema_version: 1
stage: simulation_evaluation
engine: isaaclab
inputs:
  scene: ../scenes/scene2_builder/v8_migrated/scene.json
  policy: ../models/act/pretrained_model
objects:
  cube_red:
    placement:
      function: placement.random_xy
      params: {frame: workspace, support: marker_top, rules: v8_preserved}
functions:
  success:
    function: pick_place.v8_evaluation
    params: {object: cube_red, target: cup_a}
  metrics:
    function: pick_place.v8_metrics
    params: {object: cube_red, target: cup_a}
execution:
  episodes: 20
  seed: 44
output:
  directory: ../runs/evaluation_001
```

```yaml
schema_version: 1
stage: train
inputs:
  dataset: hf://owner/dataset
  training_config: ../training/act.json
execution:
  mode: scratch
output:
  directory: ../models/act_run_001
```

training_config는 공식 LeRobot config다. 실행기는 Dataset·output 등 중복 필드의 불일치를 오류로 처리하고 실제 사용한 공식 config를 결과에 기록한다. hf 경로는 실행 준비에서 공식 snapshot으로 resolve하고 commit을 기록한다. CLI 자체를 YAML에 shell command로 노출하지 않는다. 외부 Dataset에 Scene/Task provenance를 요구하지 않는다.

Training Recipe는 공식 Trainer 설정을 전달하며 UI 그래프용 custom training loop·LR scheduler·optimizer·validation hook을 선언하는 필드를 만들지 않는다. 공식 config에서 지원하는 로깅 설정을 우선 사용하고 MiniVLA 전용 학습 관리/지표 Schema를 가져오지 않는다.

Offline Validation은 별도 Recipe에서 Dataset과 저장된 Policy/Checkpoint를 선택하고 별도 output/run identity로 실행한다. Training config에 프로젝트 검증 루프를 삽입하거나 자동으로 Offline Validation을 실행하지 않는다. 공식 Trainer 기본 검증 결과가 있다면 별도 Offline 결과와 출처를 구분한다.

## 4. 배치 계산의 상세 의미

Fixed XY는 물체 **원점의 X/Y**를 지정 frame에서 고정한다. 평면 작업면에서는 지정 frame의 +Z 방향으로 원점을 이동시켜 collision 최저점이 작업면에 닿게 하는 계산을 사용한다. 작업면 법선 n과 입력 frame Z축 e의 내적이 0에 가깝거나 음수라 해석이 부적합하면 오류다. World/Workspace의 XY를 서로 같은 수치로 취급하지 않는다.

수학 후보: 작업면을 `n·p=d`, z=0일 때 모든 충돌점의 world 위치를 q로 두면 `z=(d-min(n·q))/(n·e)`다. Geometry local transform·scale·물체 자세를 q에 반영한다. primitive는 해석적 support 값을, convex/mesh는 실제 충돌 표현의 support 값을 사용한다. 이것은 명시 XY를 유지하는 평면 배치이며 임의 비평면 지형/속이 빈 지지면 전체를 해결하는 알고리즘은 아니다. 미지원은 명시 오류 또는 등록된 별도 배치 함수가 필요하다.

실제 접촉 Geometry가 엔진마다 다르면 계산한 z도 다를 수 있다. 두 엔진의 차이를 기록하고 원본 v8 동작과 각 엔진 안에서 비교한다. v8 보존 경로는 기존 높이+3mm 공식을 유지한다. 일반 규칙의 검사나 Geometry를 보존 경로에 조용히 덧씌워 성공률을 바꾸지 않는다.

Random XY는 기존 uniform 분포·범위 계산·간격·배치 순서를 보존한다. 일반 Geometry 규칙에서는 허용 영역 내 후보를 뽑고 footprint/충돌 검사를 수행한다. Fixed를 먼저 배치하고 Random을 검사하는 혼합 규칙의 RNG/순서 영향은 이관 검증에 포함한다. 물체별 1,000회 소진은 작업 중단이며 이미 완료 데이터는 유지한다. 초기 겹침, metadata 오류, IK 실패, 수행 실패는 다른 오류다.

T03 지원 범위: v8_preserved의 축 계산 기준은 supports[id].placement_frame_id로 명시하고 support body는 object_id로 참조한다. 수치/기하를 중복 저장하지 않는다. v8 전용 Task 함수는 그 기록 frame에서만 동작한다. 다른 입력 frame과 일반 Collision Geometry 접촉 높이는 T04의 별도 collision_contact 함수가 지원 범위 안에서 처리한다. Fixed에 적용하는 bbox separation은 새 선행 검사이며, 원래 pose-only validator/실제 엔진 검사가 이미 수행했던 것으로 기록하지 않는다. batch 카운터·Robot reset·데이터 보존은 실행기/Writer의 후속 책임이다.

T04 구체 계약: 일반 support는 `{frame_id, region_xy_m}`이며 frame의 z=0이 평면, +Z가 법선이다. region은 반시계 convex polygon이다. object.collision은 실제 부품 목록으로 box(kind=primitive, primitive=box, dimensions_m) 또는 mesh(kind=mesh, asset_path)를 받는다. 부품별 scale(기본 [1,1,1])과 frame_id 또는 Object-local local_transform을 사용한다. mesh Asset의 현재 지원 형식은 JSON `{schema_version: 1, vertices_m, triangles}`이며 Manifest에 등록된 폐쇄 convex triangle mesh여야 한다. 원본 native Asset을 자동 변환하지 않고, 엔진별 실제 표현이 다른 경우 선택/동등성 확인을 후속 binding에 남긴다.

일반 높이는 여유 0m의 평면 접촉이다. Fixed/Random 모두 margin을 적용하고 부품별 투영 polygon의 거리로 separation을 검사한다. Random은 footprint가 들어갈 원점 영역을 계산한 뒤 입력 frame XY bounding rectangle에서 uniform 후보를 뽑고 영역·occupied 조건을 검사한다. 후보당 draw 1회, 최대 1000회이며 이 일반 규칙의 분포/RNG 소비는 v8과 다를 수 있다. v8 함수는 변경하지 않는다. 투영 검사는 보수적 2D 조건이고 물리 충돌/안정성 PASS가 아니다. curved primitive·concave 단일 mesh·비평면/구멍 support는 명시적 미지원이다. 상세 수치/자료/완료 경계는 T04 (`git show f37be8a:docs/t04-collision-contact.md`)를 따른다.

## 5. Episode·Annotation·영상·Resume

### 공식 Native 저장 구성

```text
worker_run_directory/        # 실행 상태 및 재현에 필요한 입력
  run.json                   # 상태·종료 결과·출력 참조
  prepared.json              # Prepare 요약과 원본 YAML 스냅샷(saved_yaml)
  events.jsonl               # 실행 중 발행된 이벤트
native_dataset_directory/
  run.json                   # dataset_id/execution/closed, 작은 파일
  provenance.json.gz         # 한 번 보존하는 원 attrs/근거/문자열 진단
  .writer.lock
  collection.sqlite3         # intents(재전송/복구), attempts(예약 번호·seed)를 트랜잭션으로 저장
  .staging/<intent>/         # 외부 완료 목록에 노출하지 않음
  segments/<order>-<intent>/
    data.hdf5                # 실제 공식 data/demo_N, 여러 Episode 가능
    segment.json.gz          # id/lineage/phase·영상 위치/성공과 attempt, 자체 array descriptor 아님
    demo_N/*.mp4             # 원본 bytes link 또는 명시 독립 copy
curated_v1.json              # source identity/선택/순서/범위/split만 저장
training_dataset/            # 명시 materialization 후 official Parquet·MP4·meta
```

Native 예약 기록은 실행당 SQLite 파일 하나에 누적된다. 캡처·Real/Sim의 Native 기록, Source·Annotation·Datagen·평가가 이 저장 계약을 공유한다. 저장 전 폐기한 Source 촬영은 예약 두 행을 한 트랜잭션에서 지운다. 재개 시에는 미확정 시도 번호도 보존한다. 확정된 성공·실패와 영상 참조는 발행된 세그먼트가 소유한다. 워커 종료 결과와 출력 경로는 워커의 `run.json`에서 읽고, 프로세스의 실제 종료 코드는 독립 감시자가 `process_exit.json`에 기록한다.

공식 close와 저비용 header/known-count 검사, fsync 뒤 디렉터리 publish가 완료 기준이다. 별도 자체 index/배열 Descriptor/파일 SHA 재검사는 없다. 이전 published segment를 다시 열어 쓰지 않는다. 중단된 미발행 시도는 자동 채택하지 않는다. Source·Datagen·Sim Eval은 실행 계약과 시도 이력을 검증한 뒤, 같은 출력에 이어 기록하거나 새 출력 경로에서 재개할 수 있다. Curation은 bulk payload를 복제하지 않고 학습 시 정확한 선택 rows만 공식 LeRobot으로 materialize한다. 원 MP4는 재인코딩 없이 offset 참조하며 동일 filesystem에서 hardlink한다. 독립 Export만 copy, 다른 filesystem에서 silent fallback은 없다.

원본 provenance와 S64/opaque JSON은 최소 압축 Metadata에 보존한다. 배열은 공식 HDF5 이외의 자체 bulk 포맷으로 포장하지 않는다. archive_only import는 기록에 없는 runtime identity/속도/requested/RNG state를 채우지 않으며 재생·Resume에 필요한 identity 부족은 차단한다.



### 평가 시도 수와 이력 검증

새 Sim Eval과 Real Eval은 종료할 때 `run.json`에 `attempt_ledger_version: 1`과 `attempt_ledger`를 함께 저장한다. [Native 저장소](../robot_learning_workbench/src/robot_learning_workbench/data/native.py)의 `_ledger_seal()`은 SQLite의 예약·시도 행을 키 순으로 읽어 논리 내용의 SHA-256, 시도 수(`count`), 마지막 시도 번호(`last_attempt`), 마지막 세그먼트 순번(`last_ordinal`)을 구한다. 영상이나 SQLite 파일의 페이지 전체를 다시 해시하지 않는다.

- `history(require_final=True)`는 종료 상태, 게시된 세그먼트, 시도별 예약과 지문을 대조한다. 예를 들어 성공 1건과 복구된 중단 1건이 있을 때 첫 성공 당시의 DB만 복원하면 1/1로 표시하지 않고 점수 집계를 차단한다.
- Sim 평가를 같은 폴더에 이어 쓰거나 새 폴더로 재개할 때 이전 종료 시점까지의 지문을 유지한다. 새 시도는 추가할 수 있고, 이전 범위가 달라지면 종료·복구 시 거부한다.
- 사용자가 명시적으로 중단을 확인하는 복구 절차에서는 DB 갱신 전후의 지문을 `attempt_ledger`와 `pending_ledger`로 기록한다. 복구 중 끊기면 점수를 보류하고 다시 명시적으로 복구해야 한다. 조회는 원본을 변경하지 않는다. 이 필드들은 Dataset 식별자 계산에서 제외해 기존 수동 판정의 연결을 유지한다.
- 구형 실행은 남아 있는 예약·시도와 게시 기록을 확인한다. 종료 당시 지문이 없거나 `run.json`과 원장을 함께 일치하는 과거 사본으로 교체하면 그 이전에 더 많은 시도가 있었는지 판별할 수 없다.

### 워크스페이스에서 기록이 늘어나는 단위

| 위치 | 생성 단위와 보존 이유 |
|---|---|
| `capture/`, `real_sim/`, `source/`, `annotation/`, `datagen/`, `evaluation/` | Native 실행 하나가 예약 DB 하나를 소유한다. 저장을 확정한 세그먼트마다 HDF5와 봉인 메타데이터가 생기며, 영상이 있는 에피소드에는 카메라별 MP4가 추가된다. |
| 단계별 `.workbench-runs/` | 실행별 `prepared.json`은 원본 Recipe와 선택한 모듈 YAML 바이트를 함께 보관한다. 일반 UTF-8은 문자열로 읽을 수 있고, 다른 인코딩은 Base64로 원본을 보존한다. Qt에서 다시 열 때 Recipe SHA를 검증한다. 제어 명령과 ACK는 실행의 `control.sqlite3`를 사용한다. |
| `calibration/`, `devices/`, `robot_rigs/` | Precision 연결·해제 이력은 공용 DB의 세션 행으로 쌓인다. 저장한 장치별 SDK·Precision·P2 프로필과 로봇 리그는 해당 장치나 모델을 선택하는 입력이다. |
| `scenes/`, `object_assets/`, `.assets/` | 캡처와 발행 Revision에는 봉인된 매니페스트가 있다. Candidate 검토 이미지와 버전별 자산은 참조와 SHA로 원본을 식별한다. Agent의 자유 실험은 별도 파일을 만들 수 있다. |
| `curation/`, `dataset/`, `policy/`, `scripts/` | 선별 결과·스플릿·사용자 Recipe는 별도로 선택할 수 있다. LeRobot 데이터셋, 모델 체크포인트와 프로세서에는 외부 로더가 요구하는 파일명이 있다. 워커 결과 통합은 이 영역에서 실행한 작업에도 적용된다. |
| `diagnostics/`, `runtime/`, `.review/`, `review_bundles/` | 진단 중 Native 수집을 실행하면 같은 예약 DB를 사용한다. 개별 진단 리포트, 설치된 런타임 파일과 요청 시 생성하는 리뷰 번들은 각각 생성 도구가 소유한다. |

### 이전 기록은 지금 어디서 찾나

| 이전 위치 | 현재 위치 | 확인할 내용 |
|---|---|---|
| Native 실행의 `.claims/<id>.json`, `attempts/<번호>.json` | 같은 실행의 `collection.sqlite3` | `intents`에 저장 의도와 복구 상태, `attempts`에 시도 번호와 예약 정보가 있다. |
| 워커 실행 폴더의 `recipe.yaml`, `task_modules.yaml` | `prepared.json`의 `saved_yaml.recipe`, `saved_yaml.task_modules` | 실행 당시 입력이다. 작업 함수 목록은 지정한 실행에만 있다. 사용자가 직접 작성한 Recipe는 기존 위치에서 편집한다. |
| 워커 실행 폴더의 `result.json` | 같은 폴더의 `run.json` | `status`, `error`, `output_refs`로 작업 결과를 확인한다. 실제 프로세스 종료 코드는 `process_exit.json`에 있다. |
| 관절 보정 초안과 측정 결과 | `calibration/<set_id>/rNNN/calibration.json` | 행별 저장은 측정 초안이다. 사용자 승인과 레지스터 대조를 통과해야 새 버전을 발행한다. |

**2026-12-10 로컬 이관 검증.** `workbench_runs/` 전체 파일은 37,545개에서 36,202개, 하위 폴더는 6,812개에서 6,700개로 줄었다. Native 런 56개의 568에피소드·155,589프레임과 시도·복구 이력, 워커 106건의 입력 원본 바이트와 종료 결과 103건을 대조했다. Source 10편·Datagen 50편·Sim Eval 100편은 임시 위치에서 재개했고, 당시 등록된 Scene Revision은 `refit_001-cup-ids` 한 건이었다. 폴더별 전후 집계와 복구용 원본은 로컬 백업 `~/real2sim-backups/run-metadata-ho2le6jp/`의 `verification.json`과 `original/`에 보관했다.

### 의미 계약

| 필드군 | 필수 의미 |
|---|---|
| Dataset identity | schema, Dataset ID, 작성 run, 참조 Scene ID/Revision/manifest SHA, robot/보정 계약 |
| Episode identity | 고유 ID, source lineage, 완료 상태, 생성 seed/시도, annotations |
| initial_state | robot base/joint q/qd, objects pose/velocity, 기록된 필요한 엔진 상태·적용 시점 |
| time | control dt, physics dt/decimation, tick/timestamp, pre/post-step 명시 |
| observations | measured joint, EEF/object poses, 카메라 frame index, 각 frame/unit |
| commands | requested와 실제 clipped/applied joint targets 구분; controller target EEF |
| task inputs/events | contact 정보/추출 의미, grasp latch·subtask 경계·manual marks |
| outcome | physical success, annotation acceptance, 평가 metrics와 실패 분류 각각 |

관측 obs[t]는 command[t]를 적용하기 전인지 후인지 명시한다. 기존 Source/Annotation pre-step 기록과 post-step grasp update를 그대로 보존한다. LeRobot action으로 무엇을 변환하는지 명시하고 measured q를 target으로 조용히 바꾸지 않는다. 기본 gripper를 임의로 [0,1] 정규화하지 않는다.

### 예전 시연 파일에 어떤 값이 언제 저장됐나

2026-10-25에 시연 파일 17개의 첫 에피소드에서 총 612개 배열을 대조했다. 예를 들어 블록을 집을 때에는 명령을 보내기 전의 관절 위치, 보낸 목표값, 한 스텝 뒤의 접촉 판정을 따로 읽어야 한다. 아래 규칙은 과거 파일을 해석할 때 쓴다. [시연 데이터 호환성 조사](preimplementation-checks.md#demonstration-data-compatibility) · 로컬 대조표 `docs/evidence/demonstration-data-compatibility/field-compatibility.json`

- 기존값의 `recorded`, 근거를 포함한 `derived`, `unavailable`, `not_applicable`을 구분한다. 새 수집 단계에서 요구할 값과 과거에 없는 값을 분리하며, 누락 requested/applied 명령·측정 속도·RNG state·코드 hash를 가짜로 채우지 않는다. 필수 재생/Resume 정보가 없으면 해당 사용을 차단하고, 일반 열람/공식 학습에 불필요한 필드를 강요하지 않는다.
- `joint_targets`는 먼저 **기록된 모델 관절 target** 의미로 보존한다. Native Isaac Source는 float32 target을 기록·적용하지만, Isaac Annotation/Evaluation의 저장 target은 float64이고 실제 engine payload는 float32가 될 수 있다. command 기록 dtype·전달 dtype·phase를 명시하고, 엔진 cast로 도출한 값은 실제 기록된 applied telemetry와 구분한다. Native Isaac Source에는 `collection/requested_action`이 없으며 이를 적용값으로 복제하지 않는다.
- `actions`는 `[T,7]` TCP delta m/rotvec rad+절대 그리퍼 model rad다. `collection/state/action`의 그리퍼 fraction, 6관절 target, `collection/recorded_mimic_actions`의 step 전후 raw delta와 구분한다. 저장된 float32 pose에서 원래 Action을 재계산해 덮어쓰지 않는다.
- `states/joint_pos/joint_vel`은 Native Isaac Source의 post-step telemetry로 보존하고 pre-step observation과 합치지 않는다. initial velocity의 기본 0과 측정 0도 근거가 다르다. MuJoCo opaque state는 소유 backend/model/version/state_spec와 함께 보존하며 Annotation이 상속한 Source snapshot을 실행 엔진의 현재 snapshot으로 재해석하지 않는다.
- 자동 Annotation은 B01 MuJoCo physical grasp post tick 222→저장 frame 223, Isaac 221→222다. 수동 Annotation의 mark frame·Mimic boundary와 물리 최초 판정 tick은 별개다. 최종 post-step placement를 마지막 action frame에 표시한 경우도 event의 원천/phase를 남긴다. 일반 과거 signal을 한 칸 이동해 물리 tick을 만들어내지 않는다.
- 영상은 각 카메라 frame ordinal·원래 timestamp clock·상대 MP4 PTS·SHA로 연결한다. ordinal은 검증 후 도출 가능하지만 센서 동기 시각이나 손실된 미압축 RGB를 복원했다는 뜻은 아니다.

### SO-101 joint data contract

관절 순서는 `shoulder_pan, shoulder_lift, elbow_flex, wrist_flex, wrist_roll, gripper`다. URDF 관절축과 Precision 프로필의 부호 있는 `rad_per_count`가 양의 방향을 결정한다. 장치에서 `normalize=False`로 읽은 RAW와 호스트 측정 시작·종료 시각을 보존한다. Studio가 각 축의 영점과 배율로 실측 관절각을 계산하고 RAW 왕복을 검사한다. LeRobot의 `DEGREES`와 `RANGE_0_100`은 장치 선언 검증과 구형 자료 판독에 남는다.

| 구간 | 관측과 명령 |
|---|---|
| Scene Prepare · Real/Sim | `q_measured`는 Follower 실측 rad 6개다. 범위를 벗어난 원값도 보존한다. 일반 Real/Sim 화면은 보정이 활성화된 경우에만 Sim 표시용으로 정변환을 한 번 적용한다. 오차 보정용 원본 녹화에는 적용하지 않는다. |
| 실물 Teleop | Leader의 실측 rad를 Follower의 실측 범위·URDF·제어 한계 안으로 제한한다. Follower 자체 보정으로 정수 RAW를 구하고 복원한 각도와 RAW를 재검사한다. Sim / Real 오차 보정은 적용하지 않는다. 같은 목표의 재전송을 억제한다. |
| Source Demo | 실시간 Leader 목표에만 선택한 정변환을 한 번 적용한다. 저장된 Sim Source 재생·Annotation·Datagen은 이미 Sim 좌표인 값을 사용한다. 두 엔진 모두 실행 URDF 리미트를 적용하고, 원 Leader·요청·적용 목표를 각각 기록한다. `collection/state`, `collection/action`의 마지막 칸은 레거시 표시용 `[0,1]` 값이다. |
| Mimic/DataGen · LeRobot | Mimic의 7열 `actions` 끝은 절대 그리퍼 rad이며, 함께 저장된 6열 `joint_targets`의 그리퍼와 대조한다. `observation.state`는 pre-step `obs/policy/joint_pos`, `action`은 적용한 `joint_targets`이다. 둘 다 6축 모델 rad이며 공식 Dataset의 feature 이름·순서를 검증한다. 표시용 `collection/*`와 7열 `actions`는 학습 정답으로 쓰지 않는다. |
| 학습 · Sim 평가 | 정책의 전·후처리기가 정규화와 역정규화를 수행한다. 시뮬레이터는 역정규화된 절대 모델 rad를 받으며 URDF 리미트를 검사한다. |
| Real Evaluation | 보정 사용 시 Follower 관측에 `real_to_sim`을 한 번, 정책 출력에 승인된 `sim_to_real`을 한 번 적용한다. `observe_only`는 미리보기만 제공한다. `execute`는 현장 승인 뒤 범위·추종 오차·변화량을 검사한다. 제안 목표와 실제 전송 목표를 구분한다. |

Sim / Real 오차 보정은 팔 5축에 적용하고 그리퍼 각도는 통과시킨다. 명령 범위 검사는 그리퍼에도 적용한다. MuJoCo와 Isaac 모두 모델 경계에서 절대 rad를 유지한다. ACT의 학습 통계 정규화와 출력 역정규화는 정책 처리기가 담당한다.

보정 저장 시 토크가 꺼져 있고 모든 모터가 위치 모드일 때만 새 영점 방식의 축별 양 끝에서 1°까지 관측 초과를 허용한다. 11 RAW는 허용하고 12 RAW는 거부한다. 승인 검토와 쓰기 직전에는 이전 호밍을 풀고 새 호밍을 한 번 적용한다. 쓰기 후에는 새 좌표를 그대로 읽는다. 원본 RAW와 초과량, URDF 이탈은 측정 근거에 남긴다. 영점, 모터 한계, 레지스터 재독 및 명령 검사는 유지한다.

일반 Studio에서 저장 시 관측이 허용치를 넘거나 6축 샘플이 누락·만료되면 같은 세션의 영점과 범위를 보존한다. 쓰기 후 실패 시 검증한 롤백이 끝나야 재시도할 수 있다. **보정 완료**를 다시 누르고 새 관측을 검토한 다음 직접 승인한다. 신원이나 레지스터 불일치, 롤백 미확인에는 이 재시도를 허용하지 않는다.

#### Teleop start pose

Scene Prepare와 Real / Sim은 연결·재연결 후 관측만 한다. Leader의 6축 절대 rad를 Follower 측정 범위와 URDF의 교집합으로 제한하고 정수 RAW에서 복원한 각도를 Follower 실측과 비교한다. P2와 그리퍼 개방 비율은 적용하지 않는다.

새 관절별 보정(`encoder_zero`)의 Teleop은 Leader와 Follower의 측정 범위를 최대 1° 벗어난 관측도 URDF 및 실행 모델 범위 안에서 그대로 사용한다. 팔꿈치 상한이 3080이면 3091까지 허용하고 3092부터 거부한다. 원본 RAW와 각도는 보존한다. Real Eval에는 이 여유를 적용하지 않는다.

사용자가 Teleop 시작을 눌렀을 때 토크가 꺼진 축의 관측이 이 여유 구간에 있으면 가장 가까운 측정 끝값을 초기 목표로 사용한다. 이때 최대 1° 안쪽으로 움직일 수 있다. 이미 켜진 축의 기존 목표는 유지하고 검사한다. 정지 시에는 범위를 벗어난 축의 기존 목표가 이미 그 끝값일 때만 그 목표를 유지한다. 그 외에는 기존 정지 실패 및 토크 해제 확인 절차를 따른다.

- 모든 차이가 0.35 rad 이하면 **Teleop 시작** 한 번으로 일반 추종을 시작한다. 한 축이라도 넘으면 **Leader 위치로 천천히 이동**을 안내한다. 시작 명령은 현재 미리보기 ID와 클릭 시각에 묶인다. 클릭 후 동작 구분이 바뀌면 다시 선택해야 한다.
- 저속 이동은 금지 영역과 전 경로를 대조할 수 있는 모의 장치에서 검증한다. 실물의 자체 충돌·테이블·장애물·그리퍼 끼임과 축별 속도·가속도 검증 근거가 없으면 차단 사유를 표시한다.
- 첫 클릭 때 새로 읽은 도달 가능 목표를 고정한다. 30Hz 제어 스레드가 감속까지 포함한 이동과 대기를 담당한다. 정수화한 명령의 속도·가속도, 피드백, 시야, 토크와 통신을 계속 검사한다. **이동 중 · 정지**, 취소, 정체, 시간 초과, 시야나 연결 유실 시 감독 정지를 수행한다. 정지가 확인되지 않으면 재시작을 막는다.
- 모의 이동은 6축 모두 고정 목표에서 1° 이내이고 실측 속도가 0.025 rad/s 이하로 0.6초 이상 유지되면 같은 목표에서 대기한다. **이동 완료 · Teleop 시작**을 눌러 새 관측을 검사한 뒤에만 추종한다. 다시 큰 차이가 나면 다음 저속 이동에도 별도 클릭이 필요하다.
- 이동·대기와 전환 틱은 시연과 캡처에서 제외한다. 구간을 넘어 제어 기록과 다음 관측을 연결하지 않는다. 추종에서는 기존 0.05 rad/틱 명령 변화량과 0.15 rad 추종 오차 검사를 유지한다.

#### 캡처 안정성과 시간 조건

- 실시간과 클릭 시점 모두 마지막 실측 시각까지 최근 0.6초를 검사한다. 오차 보정 전 `q_measured`의 축별 최댓값과 최솟값 차이가 모두 π/180 rad 이하여야 한다. −0.6°에서 +0.6°까지 움직이면 1.2°로 실패한다. 범위 저장, 명령 제한, 집기 성공 판정은 이 기준을 사용하지 않는다.
- Stability의 기본 최대 측정 간격은 200ms다. 보정용 캡처에는 별도로 100ms 이하의 측정 간격, 200ms 이내의 최신 관측, 카메라와 관절의 시각 차이 100ms 이하, 안정 구간 안의 새 Side·Wrist 영상이 필요하다. 보정이 빠진 축이 있으면 사유를 표시한다. 미연결 사진과 RAW는 외형 참고용으로 남길 수 있다.
- 새 기록은 `joint_span_deg`, `failed_joints`, `thresholds.span_deg`로 실제 변동폭과 기준을 표시한다. 기존 `arm_span_deg`는 도, `gripper_span_percentage_points`는 %p 단위로 읽는다.

Annotation은 원본 Dataset을 수정하지 않고 새 결과를 만든다. 실제 재시뮬레이션에서 새 관측/영상이 만들어졌다면 원본과 동일하다고 참조하지 않는다. Curation의 순수 subset/annotation-only 부가 결과는 불변 input Episode를 ID/hash로 참조하여 큰 배열/영상을 복사하지 않을 수 있다. 공유용 독립 export 시 필요한 참조를 materialize하고 누락을 검사한다.

Source·Datagen은 완료된 에피소드 경계에서 이어 간다. Scene·보정·물체·함수·입력·기록 계약을 검사하고, 실행 중간의 물리 상태는 복원하지 않는다.

| Recipe 설정 | 출력 위치 | 수량 계산 |
|---|---|---|
| `execution.resume: true` | 같은 Native 출력에 추가. `inputs.resume_dataset` 동시 지정 금지 | `num_episodes`만 허용한다. 기존 3개에 5개를 요청하면 완료 목표는 8개다. |
| `inputs.resume_dataset` | 단계·엔진이 같은 Native 원본의 완료 기록을 새 출력으로 이어 간다. 원본은 변경하지 않는다. | `num_episodes`는 추가 수량이다. 기존 `episodes`(Source)·`target_successes`(Datagen)는 누적 목표로 유지하며 추가 수량과 혼용하지 않는다. |

Datagen에서 추가 수량을 지정하면 기존에 할당된 마지막 시도 번호에 이번 `max_attempts`를 더한다. 도중에 중단된 시도 번호도 다시 쓰지 않는다. 누적 목표 방식에서는 시도 예산도 누적값이다. [공통 수집 경로](../robot_learning_workbench/src/robot_learning_workbench/engines/common.py#L17) · [목표 계산](../robot_learning_workbench/src/robot_learning_workbench/data/native.py#L850)

DataGen Resume에는 실제 IK 알고리즘·Best Effort 적용 의미·고정 파라미터·안전 조건·계산 코드 identity도 포함한다. 과거 SciPy/Strict/Hold run 또는 필수 IK identity가 확인되지 않은 run은 새 정책으로 이어 생성하지 않고 `RESUME_INCOMPATIBLE`로 거부한다. 과거 Episode 열람·변환·학습 사용이나 적합한 annotated 입력에서 시작하는 새 DataGen run까지 막는 규칙은 아니다. 과거 기록의 solver/policy 명칭·수치·실패를 새 값으로 다시 쓰지 않는다.

옛 시연 파일을 대조하면서 `scipy_ls + best_effort` 생성 자료도 확인했다. 정책 이름이 Best Effort라고 신규 Pinocchio DLS와 같게 취급하지 않는다. 옛 `_resume`의 IK 누락→SciPy/Strict 기본값 대체 및 코드 identity 미검사는 이관하지 않는다. resume_to는 identity·완료/attempt history·호환 검사를 기존 Episode 복사나 새 commit **전에** 끝낸다. 역사적인 Scene/코드 hash가 없으면 현재 hash를 당시 기록으로 소급 기재하지 않는다.

Datagen은 성공 수와 별도로 실패·중단 이력을 보존한다. 재개 시 이력과 할당 장부를 함께 확인한다. 같은 seed만으로 병렬 실행 순서나 영상의 바이트 단위 동일성을 보장하지 않는다.

Annotation의 독립 재생과 Sim Eval의 이어 실행을 구분한다. Sim Eval은 별도 평가 계약을 검사한 뒤 새 출력에서 누적 시도 목표를 사용한다. 아래 시뮬레이션 평가 절을 참고한다.

공식 학습 Resume는 공식 optimizer/checkpoint 상태를 사용한다. Scene을 사용하지 않은 학습 run에 Scene Revision을 억지로 요구하지 않는다.

## 6. 실행 기록과 오류 계약

- [명령 저장소](../robot_learning_workbench/src/robot_learning_workbench/ipc.py#L180)는 실행 기록의 `command_store`와 `control.sqlite3`의 소유 정보 및 커밋 순번을 대조한다. 연결된 저장소가 삭제·교체되거나 순번이 어긋나면 `RUN_STATE_UNKNOWN`으로 차단한다. 이 상태에서 과거 명령을 다시 보내거나 실물 정지를 확정할 수 없다.
- [실물 구동 승인](../robot_learning_workbench/src/robot_learning_workbench/robot/live.py#L275)은 연결·워밍업과 입력 재검사 뒤 워커가 발급하는 일회성 대상에 묶인다. 첫 대상은 `progress.policy_approval_target`, 후속 시도는 승인 대기 상태의 `progress.target`이다. `resume`은 다음 시도를 준비하며, 해당 대상을 명시한 새 `policy_approve`가 필요하다.

`run.json`: run ID, stage, 상태, 사용한 Recipe SHA/정규화 config, 입력 자료 ID/hash/위치, Scene/Revision/manifest SHA(사용 시), Calibration identity, 엔진·라이브러리·Task 코드 identity, 출력, 시작/종료, 완료/실패/배치 시도 통계. 저장 Dataset의 run.json/provenance/공식 파일이 데이터 identity를 소유하며 worker 실행 기록은 그 identity를 참조한다. 별도 수동 Recipe 사본 관리가 필요하지 않다.

상태는 prepared/running/completed/cancelled/failed로 충분하다. Episode Task 실패가 곧 run failed는 아니다. 오류 사건에는 code, stage, Episode/Object ID, field path, expected/actual, 시도 횟수, 관련 입력 identity를 담는다. raw 예외 traceback은 로그에 남기고 UI에는 원인과 해결 위치를 먼저 보여준다.

초기 배치 한도 소진은 `PLACEMENT_EXHAUSTED`, Fixed 무효는 `INVALID_PLACEMENT`, Scene 누락/불일치는 `SCENE_REVISION_MISSING`/`SCENE_INTEGRITY_MISMATCH`로 구분한다. 정확한 코드명은 구현 검토에서 조정 가능하나 의미를 합치지 않는다. Grasp/Task/IK 실패는 기존 DataGen 분류와 budget을 따른다.

DataGen의 IK 진단에는 고정 알고리즘/정책 identity, 파라미터, 측정 seed/직전 적용 명령·candidate/적용 명령, native 수렴·반복 수·pose 오차/진단 통과, shape/finite/limits/jump 유효성 및 중단 사유를 남긴다. 기존 진단 단위·시점을 보존하며 같은 설정은 run/generation 계약에 한 번 기록하고 Episode가 참조한다. 이는 시스템 provenance이며 사용자 선택 옵션이 아니다. 미수렴·pose 오차 초과만으로 attempt를 실패 처리하지 않으며, 부적합 candidate는 미적용·실패 attempt로 기록한다. Task 성공은 StableGrasp AND Placement로 별도 기록하고 미완료/미채택 attempt를 성공 Dataset에 넣지 않는다. B01 SciPy + Strict와의 정책 차이를 의도된 변경으로 연결한다.

무결성 확인은 수치/물리 동등성 증명이 아니다. Scene 검증 상태, 원본 증거 접근 가능성, 현재 실행 결과는 다른 필드로 유지한다. UNVALIDATED v8을 패키지화했다는 이유로 VERIFIED로 바꾸지 않는다.

## 7. 공식 Dataset / Policy 계약

- 학습 모드는 `scratch`(모델 경로 없음), `finetune`(`inputs.policy`), `resume`(`inputs.checkpoint`) 중 하나다. 비활성 경로는 준비 시 제외한다. 재개할 때는 저장된 학습 설정·상태와 입력을 대조한다.
- `offline_validation`은 정책의 액션 큐를 순서대로 소비하므로 `batch_size`를 지정한다면 1만 허용한다. 학습 DataLoader 검사와 별개다.
- Hub 다운로드는 조회한 40자리 소문자 커밋 SHA를 `inputs.revision`에 고정한다. Dataset 업로드는 스테이징 사본에서 선택 프레임만 다시 인코딩하고 메타데이터를 재작성한다. 원본 공유 영상은 변경하지 않는다.

### 평가 데이터의 학습 사용 이력

**학습 데이터 혼합**은 `schema_version: 1`, `kind: lerobot_mix`, `sampling.unit: source_episode`를 쓴다. 고정 수량은 소스별 `count`, 상대 가중치는 소스별 `weight`와 `sampling.total`로 지정한다. Studio의 발행 요청은 미리보기 계획과 재계산한 계획을 대조한다. 소스 경로와 신원, 선택 데이터와 영상 지문, 참고 평가, Recipe와 구간, 출력 위치가 달라지면 다시 미리 봐야 한다. 배정량 0인 소스의 피드백을 자동으로 물려받지 않는다.

LeRobot 원본에서는 프레임의 `task_index`와 문장을 연결하는 `meta/tasks.parquet`도 혼합 입력 지문에 포함한다. 선별본도 실제 원본의 표를 확인한다. 기존 Dataset ID는 유지한다. 발행한 폴더를 Studio가 학습으로 넘길 때는 디렉터리 세대와 발행 메타데이터를 대조한다. Recipe에는 기존 `input_identities.dataset`에 ID와 SHA를 남긴다. 이 SHA는 `meta/`와 혼합 계획을 담은 `workbench.json`을 포함한다.

**모델 학습**의 준비 검사는 로컬 메타데이터와 정책 설정으로 키·형상·시간 창·제어 계약·분할을 확인한다. Studio는 기기도 확인한다. 명시된 입력 또는 원본에서 추론한 입력에 LeRobot 0.4.1의 정책별 `validate_features()`를 적용한다. ACT는 관절 `observation.state` 외에 영상 한 뷰 이상이나 `observation.environment_state`가 필요하다. 외부 입력의 제어 이력이 없으면 확인 필요로 표시한다. 준비 중에는 학습 입력 동결이나 모델 다운로드를 하지 않는다. 실제 실행에서 저장된 입력과 봉인을 다시 검증한다.

Scratch에서는 `rename_map`을 적어도 관측 키가 바뀌지 않는다. Fine-tune과 Resume은 저장된 전처리기를 읽는다. 예를 들어 외부 데이터의 Front를 Side로 쓸 때 모델 입력은 Side로 선언하고 Front 원본의 형상·주기와 실제 시점이 맞는지 확인한다. 키 충돌, 필수 입력 누락, Workbench에 명시된 Side와 Wrist의 맞교환은 차단한다. 이 버전의 학습기는 관측만 변환하고 통계 키는 그대로 전달하므로 정규화가 필요한 입력은 대상 키에도 원본과 맞는 유효한 통계가 있어야 한다. SmolVLA가 채우는 빈 카메라 슬롯은 파일로 요구하지 않는다. 실제로 읽을 영상은 최소 한 뷰가 필요하다.

**실패 구역의 출처**는 Datagen의 선택 필드 `execution.target_feedback`에 저장된다. `evaluations`는 기준 평가 및 재개 원본의 ID·SHA이고 `partial`은 이력이 불완전한 경우를 표시한다. `label_version`, `object_id`, `frame`, `cell: [y, x]`와 실제 배치 범위·seed를 함께 추적한다. 두 번째 구역 초안에서 이전 초안을 재사용하면 `regions`에 각 구역의 `evaluation_ids`와 라벨 버전·물체·좌표계·셀을 보존한다. 마지막 구역이 현재 배치다. 이전 단일 구역 형식도 읽는다. 동일한 평가 ID·SHA는 한 번만 기록하며, 같은 ID에 서로 다른 SHA가 있으면 중단한다. 어느 한쪽이라도 이력이 불완전하면 합친 이력도 불완전하다. 발행·선별·혼합 시 `target_sources`는 선택된 원본별로, 명시한 공통 출처는 `shared_feedback`으로 전달된다. 평가를 참고한 구역을 학습한 모델과 그 평가의 비교는 양방향 모두 `feedback_retest`이며 개선폭은 `null`이다.

**자동 비교**는 새 평가의 `input_checkpoint_sha256`과 이전 평가의 `checkpoint_sha256`을 맞춘다. 부모 필드가 없는 옛 기록은 같은 데이터 신원과 봉인된 모델을 확인할 수 있는 학습 이력으로 보완한다. 부모가 이미 명시돼도 두 평가 각각의 모델 SHA와 학습 데이터 ID·SHA를 대조해 해당 스텝 봉인에만 남은 피드백도 확인한다. 다른 스텝의 이력을 빌리지 않는다. 부모 추론 근거가 서로 다르면 기준을 자동 선택하지 않는다. 파일명, 시간순, 직전 저장 스텝만으로는 연결하지 않는다. 절대 점수와 비교 보류 사유는 직접 선택한 비교와 같은 판정을 사용한다.

**Sim 평가 재개와 모델 학습 재개는 서로 다른 이력이다.** [Native 재개](../robot_learning_workbench/src/robot_learning_workbench/data/native.py)의 `resume_to`는 새 폴더에 별도 평가 ID를 발급한다. 기존 `run.json.parent`는 직전 실행을 가리킨다. 새 Sim 재개 기록은 최초 게시할 때 다음 값도 같은 파일의 `evaluation_ancestry`에 넣는다.

| 필드 | 의미 |
|---|---|
| `ancestors` | 시도를 실제로 물려받은 평가의 `dataset_id`·`metadata_sha256` 쌍. 직전 평가부터 중복 없이 기록한다. |
| `inherited_attempts` | 직전 평가에서 가져온 전체 시도 수. 성공 영상이 없는 실패 시도도 포함한다. 시도가 없으면 0이고 출처 목록도 비어 있다. |
| `partial` | 구형 기록이 중간에 있어 전체 이력을 확인할 수 없으면 `true`다. |

예를 들어 A의 실패 1회에 A1에서 성공 1회를 추가하고 A2에서 다시 성공하면, A2의 절대 점수는 2/3이고 출처 목록은 A1, A다. 조회할 때 이전 폴더를 찾거나 원장을 고쳐 쓰지 않는다. 구형 `parent`만 있는 비어 있지 않은 실행은 직전 부모까지 보수적으로 반영하고 경고한다. 구형 기록만으로는 부모에서 실제 몇 건을 이어받았는지, 그 위에 다른 평가가 있었는지 확정할 수 없다. ID·SHA 형식 오류, 자기 참조, 같은 ID의 SHA 충돌 등은 재개·피드백 등록을 막는다. 비교에서는 원장이 유효하면 점수를 남기고 `evaluation_lineage_invalid`로 차이를 보류한다.

A1과 A2를 비교하거나 같은 A의 시도를 물려받은 두 평가를 비교하면 독립 표본이 겹친다. `same_evaluation`으로 표시하고 각 실행의 점수는 그대로 두되 성능을 포함한 비교 차이는 모두 `null`로 둔다. 한쪽 학습에 어느 쪽 평가라도 쓰였다면 `feedback_retest`도 함께 표시한다.

[믹서](../robot_learning_workbench/src/robot_learning_workbench/data/lerobot.py)는 `feedback_evaluations`에 A1을 명시하면 A1과 A를 함께 기록한다. 미리보기와 발행이 같은 출처 목록을 쓰며, 일부만 확인된 이력은 `mix.plan.feedback_history_status=unknown`으로 이어진다. 이 목록은 학습에 참고한 평가를 추적한다. 일반 학습 입력에 평가 에피소드를 섞는 것은 계속 차단한다. Source·Datagen 부모는 평가 출처에 넣지 않는다.

[학습 실행기](../robot_learning_workbench/src/robot_learning_workbench/learning/train.py)는 학습을 시작할 때 확인한 입력 체크포인트와 현재 Dataset의 평가 사용 이력을 합친다. 같은 평가의 `dataset_id`와 `metadata_sha256` 쌍은 한 번만 기록한다. 각 `workbench-checkpoint.json`의 `training_lineage`에 입력 체크포인트 지문, `feedback_evaluations`, `feedback_history_status`를 넣어 학습 폴더와 분리된 모델도 이력을 전달한다. 로컬 검사에는 `ancestor_datasets`에 저장한 부모 학습 자료 경로와 신원을 함께 사용한다. `dataset_history_complete`로 계보가 완전한지 구분하며, 입력이 사라졌거나 과거 학습 자료를 확인할 수 없으면 독립 검증을 입증한 것으로 처리하지 않는다.

`experiment_manifest.json`의 `input_checkpoint`는 학습을 시작할 때 사용한 모델이다. `previous_checkpoint`는 같은 학습의 직전 저장 단계이며, 첫 저장에서는 입력 모델을 가리킬 수 있다. `training-result.json`의 단계별 `sha256`과 평가의 `checkpoint_sha256`은 체크포인트 기록의 지문이다. [비교 로더](../robot_learning_workbench/src/robot_learning_workbench/learning/experiment.py)는 이 지문과 학습 Dataset 식별자가 일치할 때 학습 결과를 연결한다. 구형 또는 외부 모델에서 확인하지 못한 이력은 `unknown`으로 표시하고, 확인된 사용 내역은 그대로 보존한다.

### MuJoCo 전문가 교정 수집과 학습용 구간

`simulation_evaluation`에서 양의 정수 `execution.expert_round`를 지정하면 단일 MuJoCo 환경의 교정 수집으로 실행한다. 작업 문장(`execution.task_instruction`)은 LeRobot의 작업 라벨에도 사용한다. 교정 수집은 새 출력에서 시작하고 일반 평가에는 이 필드를 생략한다. 교정 기록의 성공률은 `null`이며 독립 평가 비교와 실패 위치 격자에서 제외한다.

| 기록 | 뜻과 검사 |
|---|---|
| `episode_id`, `env_index=0`, `tick` | 일시정지된 제어 전 관측에 한 번만 목표를 적용한다. Studio에서 두 영상의 세대와 틱을 맞추고 워커에서 현재 회차와 틱을 대조한다. 정책 복귀 시 이전 행동 큐를 비운다. |
| `expert/frame_index`, `expert/active` | 회차의 0부터 시작하는 프레임 번호와 제어 주체(1은 전문가, 0은 정책)다. 관측·명령·두 카메라의 시간은 프레임 번호를 30으로 나눈 초 단위다. |
| `expert/policy_target_rad`, `expert/requested_rad` | 같은 관측에 대한 정책 제안과 선택한 제어 주체의 요청이다. 전문가 개입 여부는 두 값의 차이로 추정하지 않는다. |
| `joint_targets`, `commands/applied_joint_rad` | 실제 적용한 6축 절대 목표다. 요청·한계·포화 마스크와 차이를 재검사한다. 관측은 `obs/policy/joint_pos`이고 `actions`는 말단 변화량이다. |
| `expert_controls` | 수집 시 회차 ID·라운드에 연결한 SHA-256 지문이다. v1은 적용 순서대로 틱 번호, 전문가 여부, 요청 6축과 적용 6축을 리틀엔디언 `<Q?12d`로 누적한다. 내보낼 때 원장·에피소드 메타데이터·배열 재계산 결과가 일치해야 한다. |
| `source_lineage`, `mix.plan.expert_sources` | 원본 ID·SHA, 회차, 원본 프레임 구간, 교정 라운드, 정책 체크포인트 지문과 상속한 평가 사용 이력을 보존한다. 혼합 시 실제 선택된 원본의 출처를 이어받는다. |

[교정 내보내기](../robot_learning_workbench/src/robot_learning_workbench/data/lerobot.py)는 종료된 원본의 신원을 확인하고 [검증한 연속 구간](../robot_learning_workbench/src/robot_learning_workbench/data/curation.py)만 train으로 발행한다. 취소·제어 오류 회차, 정책 단독 프레임은 제외하고 기록과 적용 근거가 다르면 발행을 중단한다. 일반 평가 원본의 직접 변환·혼합 차단은 그대로 적용된다.

평가 매니페스트와 교정 실행은 같은 체크포인트 근거를 사용한다. 이력이 불완전한 경우 체크포인트 SHA와 학습 데이터 ID·메타데이터 SHA가 일치하는 학습 매니페스트, 또는 신원을 검증한 데이터에서 확인된 평가 ID를 이어받는다. 교정 구간을 혼합해 처음부터 학습해도 확인된 ID와 이력 불완전 표시(`unknown`)가 남는다.

### 학습 로그와 시각화 계약

- 공식 Trainer가 작성한 로그·결과를 원본 지표로 사용한다. 학습 loop·scheduler·optimizer·validation 처리에는 UI를 위한 변경을 가하지 않는다.
- 추가 조회 모듈이 필요하면 지표 이름·값·공식 step/time·출처 run/로그를 읽어 표시한다. 로그에 없는 LR/Validation Loss를 Trainer 내부에서 새로 수집하도록 확장하지 않는다. 누락은 미제공으로 표시하고 step/집계 의미를 임의 변경하지 않는다.
- 공식 학습 로그, 공식 Trainer 자체의 검증 로그, 별도 Offline Validation 결과를 구분한다. 서로 다른 Dataset/Checkpoint/step의 지표를 같은 Training/Validation curve로 조용히 합치지 않는다.
- 공식 로그를 불필요하게 자체 이력 DB나 두 번째 학습 관리 저장소에 복제하지 않는다. 필요한 표시용 cache는 삭제 가능한 파생 자료이며 학습 Resume/Checkpoint의 기준이 아니다.
- 읽기/파싱/시각화 실패는 조회 오류다. 공식 학습 계산·scheduler·optimizer·저장 상태를 변경하지 않는다. Offline 결과도 원래 학습 Checkpoint를 수정하지 않는다.

내부 Episode의 부가 정보는 공식 Dataset 필수 조건으로 전파하지 않는다. 공식 create/add_frame/save_episode/finalize와 공식 aggregate 기능을 사용한다. 이미지/영상 재인코딩은 공식 형식상 필요한 경우에만 수행하고 이미 호환되는 파일을 불필요하게 재저장하지 않도록 확인한다. 내부 자료와 학습 자료는 의미가 다르므로 변환 결과 생성 자체를 금지하는 것은 아니다.

Policy 입출력 feature·camera key·joint order·action 의미·normalization/processor를 검사한다. 일반 학습 호환 검사와 Sim/실물 실행 호환 검사를 분리한다. 외부 Policy에 프로젝트 provenance가 없다는 이유만으로 일반 학습/로딩을 막지 않는다. 평가에 필요한 매핑을 확인할 수 없으면 명시적으로 요구하고 추측해서 모터 명령을 만들지 않는다.

MiniVLA는 개발·이관 범위에서 제외한다. MiniVLA Checkpoint 로더·호환 계층·전용 데이터/Checkpoint 변환·학습/추론/평가 계약을 만들지 않는다. 기존 MiniVLA 자료는 원본 위치에 보존하며 새 계약으로 변환할 의무가 없다. Policy 계약은 ACT·SmolVLA 등 지원 대상의 공식 LeRobot CLI/API·processor·Checkpoint 형식을 기준으로 한다. 정책 종류를 늘리기 위한 자체 통합 프레임워크는 만들지 않는다.

2026-10-26 RO01~RO03 (`git show f37be8a:docs/robot-operations-bundle.md`): 프로필 bytes SHA와 canonical mapping hash, source/execution 모델 identity·limits-only 메모리 binding을 구분한다. Capture 준비 결과의 model_rad/관절 순서·측정 history·host receipt interval·카메라 원 RGB/해상도·mapping/model identity를 보존하고 hardware_synchronized=false를 명시한다. Unknown mapping/누락 관측/NaN을 기본값으로 채우지 않는다. Stop·SDK ACK·포트 close는 물리 정지/도달/토크 해제 증거가 아니다. 준비 계약을 검증했으며 실제 Capture 파일 publish·촬영/실물/엔진 연결·AC03은 미완료다.

2026-10-26 최종 C 전환: **공식 Native 파일 + 최소 실행 Metadata**를 구현했다. NATIVE-01/02/03의 로컬 파일·공식 CPU 소비자 관문을 통과했다. [전환 보고](native-dataset-transition.md)를 현재 계약으로 사용한다. 이전 [비교·차단 보고](dataset-storage-review.md)는 수정하지 않은 조사 이력이다. 엔진·실물·UI·공식 Trainer 학습 실행은 미검증이며 BU/E를 시작하지 않았다.


## 시뮬레이션 평가를 저장하고 이어서 실행하는 조건 (2026-10-27)

simulation_evaluation의 완료 Episode는 success=true인 Placement뿐 아니라 정상 max_steps/완결된 안전 거부의 success=false 기록도 포함한다. 적용0 frame/취소/엔진 오류로 부정확한 중간 기록은 Episode를 publish하지 않고 관측된 attempt/outcome만 남긴다. 기존 C NativeRun/segment만 사용하며 새 Dataset 형식이 아니다.

Evaluation Resume는 source/datagen과 별도로 policy_identity/evaluation_contract를 필수로 검사한다. 모델/processor/학습 Dataset·Scene/Calibration/엔진 모델·Task/단위/phase/seed/배치/시간/strict 명령 정책이 같아야 하며 새 output에 닫힌 segment를 공유한다. success attempt뿐 아니라 episode_id가 있는 failure도 완료 Episode 목록과 대조한다. episodes는 누적 평가 attempt 목표다. 기존 Source/DataGen의 성공 채택/Resume 검사는 변경하지 않았다.

원 Policy 후처리 Action인 joint_targets, commands/applied_joint_rad, pre obs와 post states, engine physics timestamps와 Episode-relative 30Hz 영상 시각을 구분한다. 큰 배열은 official HDF5에만 기록하며 summary JSON에 복제하지 않는다. [실제 결과](p01-simulation-rollout.md)를 참조한다.

관절 보정은 SDK 측정 Worker가 담당한다. 과거 Precision 프로필과 Scene에 포함된 사본은 계속 읽는다. 기존 기준점 편집기와 연결 이력 DB는 새 실행에서 만들지 않는다. `precision_calibration`은 오프라인 검사에만 사용한다.

Native의 `segment.json.gz`에서 카메라 영상 경로는 `demo_N/<camera>.mp4`다. 구형 세그먼트는 실제 경로 앞에 `media/`가 붙어 있다. 로더는 두 형식 모두 에피소드·카메라 ID가 일치해야 열고, 같은 이름의 서로 다른 두 파일이 있으면 차단한다. Dataset 지문은 기존에 발행한 논리 이름 `media/demo_N/<camera>.mp4`를 사용하므로 Curation과 Recipe에 저장된 SHA가 계속 유효하다.

Worker 명령과 응답은 실행 폴더의 `control.sqlite3`에 보관한다. 첫 명령에서만 파일을 생성하고, 명령 ID가 같은 재시도에는 저장된 응답을 반환한다. 실행 도중의 상태 전이는 기존 이벤트 타임라인에서도 확인할 수 있다. 출력 예약은 출력 상위 폴더의 잠금과 출력별 예약 JSON으로 보호한다.

## 관절 보정과 영상 검토

### 4 · Calibration → 관절 보정

1. **Scene Prepare → 장치 설정**에서 역할, USB 장치, 카메라, URDF를 확인한다. **4 · Calibration → 관절 보정**에서 구성, 프로젝트, 기준 버전, Follower 또는 Leader를 확인한다. 해당 장치와 역할의 유효한 기준본이 없으면 6축을 모두 측정한다. 기준본이 있으면 바꿀 관절만 체크한다. 행 클릭은 아래 확대 게이지의 표시 대상만 바꾼다.
2. 팔을 지지하고 정지와 토크 해제 조건을 확인한 뒤 **새 보정 시작**을 누른다. 한 축씩 URDF 영점에 놓고 **현재 위치 0° 저장**을 누른다. 응답 후 영점·최소·최대가 같은 RAW에서 시작한다. 양쪽 중 어느 쪽을 먼저 움직여도 된다. 흰 점은 현재 위치이고 막대 끝은 Worker가 기억한 극값이다. 안쪽으로 돌아와 **범위 저장**을 눌러도 두 극값이 유지된다. 영점 복귀는 필수가 아니다. 다시 영점을 지정하면 그 행만 초기화한다. 4095와 0 사이의 이동은 순환을 고려한다. 반 바퀴 부근에서 방향이 모호하거나 시각이 역행하면 측정을 중단한다.
3. 그리퍼도 **현재 위치 0° 저장 → 범위 측정 → 범위 저장** 순서로 보정한다. 6축 모두 영점 직후부터 흰 점과 현재·최소·최대 각도가 표시된다. 각도는 엔코더 경계를 고려한 영점 대비 RAW 차이에 `360° / 4095`를 곱한다. 예를 들어 2021에서 2025로 움직이면 약 +0.35°다. 열림 비율, 기준각, 검증각은 입력하지 않는다. 닫힌 자세가 영점인 그리퍼는 한쪽으로만 측정할 수 있다. 저장에는 영점을 포함해 4개 이상의 샘플과 영점에서 5° 이상의 이동이 필요하다. 팔은 영점 양쪽으로 각각 10 RAW 이상 측정한다.
4. 선택한 모든 행에 저장됨이 표시되면 **보정 완료**를 누른다. 영점에서 읽은 RAW와 호밍 후 RAW, 유지할 축, 변경 범위와 적용할 프로젝트를 대조한다. `APPLY`는 장치 쓰기의 별도 승인이다. 선택한 축의 호밍과 한계를 쓰고 잠금 복구·재독 후 새 버전을 발행한다. Follower 기준이 바뀌면 새 버전의 오차 보정을 재검토한다. 프로젝트 연결은 별도 승인한다. 실패하면 원래 값으로 복구하고 다시 읽는다. `calibration/.pending-<hash>.json`이 남으면 실물 실행을 차단한다. 같은 장치와 역할의 복구 내역을 확인하고 필요한 경우 `RESTORE`로 복구한다. 파일 버전만 바꿔서는 장치가 복구되지 않는다.

각 행의 **URDF**는 선택한 로봇 모델 파일에 정의된 관절 하한과 상한이다. 게이지의 최소·최대는 실제 측정한 범위다. URDF 끝값을 맞추기 위해 관절을 억지로 움직이지 않는다. 모델이 없거나 읽히지 않으면 화면에 `URDF —`로 표시한다.

### 하나의 보정본과 선택 규칙

- 새 보정본은 편집 가능한 카메라 설정을 처음 한 번 별도로 보관한다. 이후 같은 내용의 봉인된 버전끼리만 저장 공간을 공유할 수 있다. Leader의 Source 입력에는 그 보정에서 측정한 URDF를 지정한다. 과거 장치 설정에 별도의 `source_robot_model`이 있더라도 새 측정에 사용하지 않는다.
- Real/Sim 실시간 관측의 렌더 요청과 미리보기는 세션 전용 임시 폴더를 사용한다. 저장 중인 Pair의 이미지 처리가 끝난 뒤 임시 파일을 정리한다. 관측만 정상 종료하면 결과 폴더가 생기지 않는다. 캡처·미완료 저장·오류 등 보고할 내용이 있을 때만 실행 출력에 `session-report.json`을 기록한다. 저장한 Pair는 Scene의 Capture에 남는다.
- 장치 포트를 확보한 뒤에도 중단 기록을 다시 확인한다. 장치 쓰기 이후 설정을 발행하기 직전에 임시 파일의 장치 번호·inode·SHA-256을 기록한다. 이전 레지스터로 복구하면 이 기록과 일치하는 `capture.yaml`만 선택 목록에서 격리한다. 같은 경로에 다른 설정을 저장한 경우 그 파일은 건드리지 않는다.
- Real/Sim, 실시간 Source와 Real Eval에서 `inputs.calibration_configuration`은 저장한 장치의 `capture.yaml`을 직접 지정한다. 역할별 ID와 USB, SDK·Precision, 모델과 카메라를 대조한다. 오차 보정을 적용할 때만 별도 `inputs.p2_configuration`에 승인 구성의 `capture.yaml`을 지정한다. 직접 선택하고 P2를 생략하면 미적용, `execution.device_effective_enabled: false`는 명시적으로 끈 상태다. 실행 중 미리보기 스위치는 Sim에만 적용된다. 보정 전 녹화는 연결 전에 끄고 시작한다.
- `calibration/<set_id>/rNNN/calibration.json`의 `so101.calibration-set/1`은 부모 지문, 관절 순서, 실물 절대 위치 계약(`coordinates=real_model_rad`, `units=rad`, `command=absolute_position`, `physical_verified=false`), 장치 ID, 역할별 SDK·Precision 값, 모델·카메라 지문, 측정 증거 경로와 SHA, 승인 P2를 보존한다. `sdk/<role>/<id>.json`, `precision/<role>.json`과 승인 후의 `effective_calibration.json`은 판독기용이다. `devices/<구성>/capture.yaml`과 역할 파일이 기준 보정본을 상대 경로와 지문으로 지정한다.
- **프로젝트에 적용**은 프로젝트 기본값을 명시적으로 변경한다. 구판 설정에서 실행별 선택을 생략하면 등록된 연결과 봉인된 P2를 확인한다. 최신 폴더를 추측하지 않는다. 장치 연결과 보정 기준이 충돌하면 적용할 구성을 직접 지정한다. 준비 시 역할별 지문과 실제 선택을 기록하고 실행 직전 재검증한다. Real Eval 직접 선택은 기존 Builder의 매핑 생성기로 관측·명령 기록을 메모리에서 검증한다. 검토한 6축 기준과 교집합, 정책 계약 및 승인된 역변환이 필요하다. 구판은 Scene의 고정 매핑과 대조한다.
- 신규 전체 측정은 기존 CLI 보정 파일 없이 시작한다. 실행에는 명시적으로 연결된 `calibration.json`과 같은 버전의 파생 파일을 검증한다. 누락된 파일을 CLI 경로에서 자동으로 찾지 않는다.
- `manual_zero_sweep/4`는 새로 측정한 모든 축에 `encoder_zero`를 쓴다. 측정 당시 RAW와 기존 호밍 오프셋의 합을 4096으로 나눈 나머지가 호밍 전 위치다. 새 호밍을 적용하면 저장한 영점은 RAW 2047이 된다. 실행 시 호밍을 다시 적용하지 않는다. 영점 대비 부호 있는 카운트 차이에 `2π/4095` rad를 곱한다. 측정 범위의 한쪽 끝을 갱신해도 영점과 배율은 유지된다.
- 기존 `manual_zero_sweep/2`의 그리퍼 기준각·검증각과 `/3`의 엔코더 배율을 원래 규칙으로 확인한다. 부분 재보정 시 `retained_joints`에 명시한 축은 기존 계수와 검증 근거를 유지한다. 모터 엔코더 각도는 손가락 기구의 실측 정확도를 입증하지 않는다(`physical_verified=false`).
- Real Eval은 실측 RAW와 URDF 범위를 독립적으로 확인하며 Teleop의 끝점 여유를 적용하지 않는다. 예를 들어 `elbow_flex` 상한이 3053일 때 관측 3058은 여유 −5 counts로 기록하고 구동을 차단한다. 승인 전과 전송 직전에 확인하며, 토크 활성화 전 자세 유지와 정지 시 자세 유지 쓰기는 정책 목표 전송과 구분한다. 정지 확인 실패는 `unknown`으로 남긴다.

### 기존 Scene에서 오차 보정용 영상 만들기

1. **2 · Real / Sim**에서 등록된 Scene과 Revision, 엔진, **장치 · 관절 보정**을 고른다. Follower와 Leader가 모두 있는 구성을 사용한다. **오차 보정 → 끄기 · 오차 보정 전 수집**을 선택한다. 실제 베이스와 카메라 위치가 달라졌으면 기존 정밀 정합 기능으로 먼저 별도 초안을 검토한다.
2. 연결해 Side 영상 두 개와 보정 전 표시를 확인한다. 사용자가 Teleop을 시작하고 추종 상태에서 **오차 보정용 20초 녹화**를 한 번 누른다. 마지막 1/3에도 앞부분과 다른 팔 자세를 보인다. 녹화 취소는 추종을 종료하지 않는다. **중단**은 실제 제어 정지를 먼저 요청한다. 녹화 종료 뒤에도 Teleop은 계속될 수 있다. **경로 복사** 또는 **폴더 열기**로 저장 위치를 확인한다. 구판 수동 관측 Recipe는 기존 무토크·Follower 전용 조건이 적용된다.
3. `calibration/p2_…/session-report.json`에 실측 RAW와 rad, 렌더 요청, 읽기 구간, 원본 순번, 저장 프레임 번호, 누락 사유와 입력 지문이 남는다. `side.mp4`와 `sim_side.mp4`는 640×480, 10 fps로 저장한다. Wrist를 선택하면 동기화된 표본에 한해 독립 시각·프레임 번호와 두 채널을 보관한다. Wrist가 없거나 늦으면 해당 채널만 빠진다. 프레임 누락 시 고정 속도 MP4 재생 시간과 수집 시간이 다를 수 있다. 분석은 Side만 사용한다. 실제 시간은 단조 시계로 기록한 호스트 읽기 완료 기준이다. 노출 순간과의 차이는 알 수 없다.
4. 저장소 루트의 Workbench 백엔드 환경에서 아래 명령을 사용한다. `REC`에는 복사한 절대 경로를 넣는다. 로컬 검사가 끝나면 JSON의 `attempt`, `sha256`, `sheet_sha256`와 `analyses/<attempt>/fit.png`를 확인한다.

```bash
export PYTHONPATH="$PWD/scene_contract/src:$PWD/real2sim_builder/src:$PWD/robot_learning_workbench/src${PYTHONPATH:+:$PYTHONPATH}"
p2() { "${WORKBENCH_PYTHON:-python}" -B -m robot_learning_workbench.cli p2 "$@"; }
REC='/absolute/path/to/calibration/p2_...'
p2 history "$REC"
p2 preview "$REC"
```

5. 전송을 결정한 경우에만 다음 명령으로 선택한 모델에 분석용 시트 한 장을 보낸다. `ID`는 분석 ID, `PREVIEW`는 미리보기의 `sha256`, `SHEET`는 `sheet_sha256`, `MODEL`은 계정에서 사용 가능한 이미지 입력 모델이다. 원본 영상과 검증 표본은 보내지 않는다.

```bash
p2 analyze "$REC" --attempt "$ID" --model "$MODEL" --review-sha256 "$PREVIEW" --approve-sheet "$SHEET"
```

6. `p2 cancel "$REC" --attempt "$ID"`로 분석을 중단한다. `p2 resume "$REC" --attempt "$ID"`는 저장된 응답을 재검사해 로컬 적합을 재개한다. 응답이 없으면 미리보기까지 진행한다. 새 전송은 새 승인이 필요하다. 다른 분석은 새 `preview`로 분리한다. `p2 rebuild "$REC" --attempt "$ID"`로 원본 근거를 검증하고 누락된 HTML을 다시 만든다.
7. `analyses/<ID>/index.html`에서 분석용 6자세와 독립 검증용 3자세, 제외 이유와 지문, 원본·보정 전후·겹침, 각도와 오차를 확인한다. 유효한 쌍은 최소 18개다. 원래 시간축에서 앞 2/3와 뒤 1/3을 먼저 나눠 시차 0~50 ms와 화질을 검사한다. 각 구간의 팔 변화는 한 축 이상 0.08 rad 이상이어야 한다. 가림이나 배경 기준물 부족, 카메라 이동은 별도 확인한다. 관측할 수 없는 축과 그리퍼는 유지하고 부하 처짐을 추정하지 않는다. 검증 평균 개선폭이 시차 환산 픽셀 오차보다 크고 중앙값과 p95가 나빠지지 않는 등 기존 조건을 충족해야 후보가 나온다.
8. 완료된 검토의 `sha256`을 `REVIEW`로 지정해 `p2 approve "$REC" --attempt "$ID" --review-sha256 "$REVIEW"`를 실행하면 새 보정본이 별도로 저장된다. 사용하려면 기존 관절 보정과 새 **오차 보정** 구성을 직접 고른다. 물리적 역변환은 별도 검증·승인 후에만 `--approve-inverse`를 추가한다. 프로젝트 기본값 변경과 새 Scene 고정 발행까지 원하면 `--publish`를 명시한다. 기존 Scene과 학습 계보는 보존한다.

### 생성과 평가 기록 읽기

- 실시간 Source는 환경 1개를 사용한다. 기록 재생은 사용 가능한 독립 스트림 수 이내로 고른다. 짧은 시연이나 구간 오류가 표시되면 Curation에서 해당 회차를 확인해 사용할 시연만 직접 선택한다. Datagen은 시도 예산이 끝나도 목표 수가 모자라면 부족 수를 표시한다. 동일한 초기 XY의 반복과 시드도 확인한다.
- 혼합과 학습은 원본 분할, 라벨과 평가 재사용 계보를 검증한다. `execution_basis_sha256`은 Follower의 SDK·Precision, 실제 적용한 P2와 모델·카메라·좌표 근거를 묶는다. 다른 Revision 간 병합에는 양쪽의 일치 근거가 필요하다. 실물 적합성과 Sim 호환성은 별도로 확인한다. 로컬 학습 사본의 생략된 `push_to_hub`는 false다.
- 목표 달성과 집은 후 놓기를 구분한다. 후자는 안정된 집기 이후 접촉 해제, 상대 이동과 명령·실측 그리퍼 열림 및 놓기 근거를 사용한다. 자료가 없으면 미확인으로 남긴다. 동일 평가 복사본이나 학습에 다시 사용한 평가, 판정 조건이 다른 비교의 차이는 `null`이다.
- 실물 정책은 워밍업과 초기화 후 별도로 승인한다. 활성 상태에서 마지막 유효 목표 전송 후 200 ms 한도와 연속 누락 횟수 중 먼저 도달한 조건에 따라 중지한다. 그리퍼 단발 제안 뒤 실제 위치가 바뀌면 해당 승인을 폐기한다.
- **Real Evaluation → 그리퍼 1회 · 별도 승인**은 `mode: gripper_once`, `strategy: episodic`, `episodes: 1`, `enable_motion: false`를 사용한다. 실행 YAML에 `execution.max_gripper_delta_raw`를 직접 지정한다. 구판 Recipe도 역변환이 승인된 P2가 있어야 한다. 시작하면 제안만 표시한다. 30초의 검토 시간 안에 현재 제안과 현장 상태를 따로 승인해야 그리퍼 목표만 최대 한 번 전송한다. 팔과 토크 레지스터에는 쓰지 않는다.

| 단계 | 보정·기록 경계 |
|---|---|
| 직접 Teleop, P2 관측 | 실물 목표는 공통 Precision rad다. P2를 추가하지 않는다. |
| Scene 캡처·Real/Sim | 원래 관측을 보존하며 유효 자세가 필요한 FK·표시에 Follower 정변환을 한 번 적용한다. |
| 실시간 Source | Leader 자세를 가상 Follower 목표로 보고 활성 P2를 한 번 적용한다. Leader만 측정한 구성은 선택한 Scene에 포함된 Follower 보정만 사용한다. Scene에 P2가 없으면 추가 변환 없이 기록한다. |
| 기록 재생·Annotation·Datagen·Sim Eval·교정 수집 | Sim 좌표를 유지한다. 추가 P2를 적용하지 않는다. |
| 학습·혼합 | 명령 전 상태와 실제 적용 목표를 사용한다. 보정 사용 이력과 계보를 보존한다. |
| Real Eval | 측정 자세의 정변환이 정책 입력이다. 실물 명령은 역변환, 한계 검사와 인코딩을 거친다. 학습용 승격은 전송이 확인된 목표의 정변환만 사용한다. |
| 기존 모델 | 원래 Scene과 보정으로 재현한다. 구형 정책의 생략된 `coordinate_space`는 기존 Sim 절대 rad로 해석한다. 명시된 좌표계가 다르면 학습 계보에 기록하고 실물 적용을 보류한다. Sim 호환 판정과 실물 실행 자격은 별개다. 새 신원·보정이 검증되지 않으면 실물 사용을 보류한다. |
