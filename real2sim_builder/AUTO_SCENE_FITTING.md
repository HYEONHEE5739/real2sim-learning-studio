# Agent Real2Sim 통합 안내

2026-11-26 · 새 작업은 `codex-workspace/1`을 사용한다. 이전 온라인 실행 기록은 각 실행의 구조와 결과를 설명한다.

Codex는 장면 해석·모델 작성·보정을 맡고, Builder는 입력과 출력 검증·저장·Native 실행을 맡는다. 같은 구성과 센서 조건에서 원본 RGB와 렌더를 비교할 수 있도록 각 결과를 Candidate에 남긴다.

```mermaid
flowchart LR
    prepare["Scene Prepare"] --> agent["Codex Agent"]
    agent --> library["Model Library와 Scene Candidate"]
    library --> initial["초기 Native Review Package"]
    initial --> refit["Real/Sim 정밀 정합"]
    library -->|봉인된 Capture 사용| refit
    refit --> native["MuJoCo / Isaac Export"]
```

## UI와 Backend

| 버튼 | 사용 방법 | 실제 실행 경로 |
|---|---|---|
| Scene Prepare · **Scene 입력** | 추가한 파일과 `Robot Model` 선택은 즉시 저장한다. `Scene 메모`는 입력을 멈춘 뒤 또는 탭·프로젝트를 벗어나거나 앱을 닫을 때 저장한다. | Workbench의 `session_materials`에서 파일 등록, 메모 저장, Rig 연결을 실행한다. **선택 자료 제외**는 입력 목록에서 자료를 빼며 파일은 보관한다. |
| Scene Prepare · **촬영 기록 → 선택 캡처 영구 삭제** | 확인 후 선택된 원본 캡처, 활성 관측 참조, Agent에 동결된 원본 복사본을 삭제한다. 해당 작업의 동결된 관측을 다시 구성하려면 새 Candidate를 시작한다. 발행 Export는 기존 Manifest와 패키지 내 실행 파일을 사용한다. | `session_remove_captures` → `capture_archive.remove_captures` |
| Scene Prepare · **Scene 만들기** | 작업 창에서 계정·모델·추론 강도를 확인하고 **새로 생성** 또는 **이어서 실행**을 선택한다. 물체 모델, 초기 배치, 렌더 검토, 결과 저장을 진행한다. | `SceneInputs.open_reconstruction` → `ReconstructionDialog` → Backend Python의 `real2sim_builder.cli reconstruct` → `automation.reconstruct` |
| Scene Prepare · **Object Library · 3D 보기** | 등록된 USD/USDA의 표면·Collision과 버전을 확인한다. 인스턴스를 추가하거나 버전을 지정할 때는 적용할 Candidate를 선택한다. | `ObjectLibraryDialog` → 기존 Library Worker와 `object_assets.py` |
| Real/Sim · **촬영 · 정밀 정합** | 기준 Scene과 이번 세션의 적격 Pair가 기본 선택된다. 개선 메모를 입력하고 **정밀 정합하기**를 눌러 실행 창을 연다. 이전 촬영, 비교·독립 평가 입력, 카메라 재잠금은 촬영 창의 고급 옵션에서 지정한다. 현재 촬영 0건이어도 실행 창의 저장된 작업과 결과를 열 수 있다. | `RealSimPage.open_reconstruction` → `ReconstructionDialog` → `refit-pairs` |
| 작업 창 · **제작 기록 / 결과 이미지 보기** | 선택한 Candidate의 저장 이미지·적용 변경·상태를 연다. | `ReconstructionDialog.open_evidence` → `evidence/index.html` |

버튼과 선택 화면은 [Scene 만들기 UI](../docs/auto-reconstruction-ui.md)를 참고한다. 구현 진입점은 [SceneInputs](../robot_learning_workbench/src/robot_learning_workbench/ui/scene_inputs.py), [RealSimPage](../robot_learning_workbench/src/robot_learning_workbench/ui/real_sim_page.py), [ReconstructionDialog](src/real2sim_builder/ui_reconstruction.py), [automation.py](src/real2sim_builder/automation.py)에 있다.

## 제작과 정합

1. **입력 준비.** 같은 배치의 휴대폰 사진을 한 묶음으로 저장한다. Agent는 묶음의 모든 시점과 Memo를 읽어 외형, 실측 치수, 대략적인 배치를 해석한다. Model Reference는 물체 외형에 사용한다. 휴대폰 사진별 가상 카메라는 선택적인 형상 검토에 사용한다. Native 미리보기에 `--phone-view IMAGE_ID`를 반복 지정하거나 Blender에서 각도를 따로 렌더한다.
2. **Scene Prepare 초기 정합.** 물체 배치를 유지한 상태에서 Side/Wrist를 Capture한다. Builder는 같은 배치에 속한 적격 Scene Prepare Capture를 모두 사용하고 제외 이유를 기록한다. 서로 다른 Capture 배치를 구분할 근거가 부족하면 설정의 `initial_capture_id`에 한 Snapshot ID를 명시해 해당 배치를 선택한다. Agent가 고정 Side와 FK에 연결된 Wrist의 투영으로 한 Scene을 각 이미지의 측정 q에서 반복 렌더한다. Builder는 Side와 Wrist의 Native 결과를 다시 계산해 검토하고, 원본 휴대폰 시점은 필수 정합 점수에서 제외한다. Capture가 없어도 읽을 수 있는 Scene 사진으로 제작한다. q·배치 연결이 불확실한 RGB는 외형 근거로 쓴다. 구조 조건을 갖춘 초안은 미승인 Review Package로 내보낼 수 있으며 엔진과 모드별 실행 가능 여부는 별도로 기록한다.
3. **Agent 작업 환경과 제출.** 두 진입점은 `run_scene_agent`에서 합류한다. Builder가 원본 사진·Memo·Rig·정합용 관측·정확한 Library 버전을 읽기 전용 `inputs/`에 동결한다. CLI에 휴대폰 사진 묶음 미리보기와 대표 Capture를 첨부하고 전체 적격 Capture의 원본을 작업 폴더에 둔다. Codex가 장면 전용 Python과 Blender 코드를 작성·실행·수정한다. Native 미리보기는 `experiments/<label>/`에 비교 영상을 만든다. 최종 `submission.json`은 공통 Scene과 USDA/Library 버전의 참조를 담는다. 초기 제작에서는 보호된 측정·Rig와 자산 의존 파일을 확인하고 첫 유효 Scene을 Candidate에 저장한다. 그 후 관측을 결합하고 Native 비교를 실행한다. 이후 제출은 개별 시점과 물체의 악화 여부까지 비교한다. [제작 실행 지침](agent/WORKSPACE.md)
4. **측정 q 기반 정합.** 정합의 출발점은 검증된 Source Package 또는 배치가 저장된 Candidate다. 과거 SimFoundry 실행 자체는 이어서 돌릴 수 없지만, 배치와 자산·센서 정보가 있는 저장본은 새 정합 Candidate의 출발점으로 쓸 수 있다. 직접 Pair 재정합은 같은 Revision과 배치의 Pair를 검증한다. 초기 결과를 선택하는 방식은 같은 배치의 봉인된 Capture를 검증하고, 정합용 Capture를 최소 하나 요구한다. 과거 Sim 이미지는 진단에 쓰고 새 비교는 선택한 Candidate를 해당 Capture의 측정 q로 다시 렌더한다.
5. **후보 선택.** 별도로 선택한 비교 Capture의 이미지는 Agent 수정 입력에서 제외한다. Builder는 동일한 관측 집합에서 지표 개선과 비악화를 확인하고, 관측·물체별 변화와 채택 사유를 저장한다. 조명 등에 영향을 받는 RGB·Edge 지표만 악화돼 판단할 근거가 부족하면 `INCONCLUSIVE_IMAGE_PROXY`로 보존하고 기존 체크포인트를 유지한다. Builder는 채택이 보류된 관측과 Object별 차이, 실험 이미지를 작업 폴더에 남긴다. Agent는 원인을 조사해 후속안을 제출하거나 부족한 근거를 설명하고 종료한다. 형상 수정은 해당 Candidate의 자산 버전으로 등록한다. 별도로 지정한 독립 평가 Capture는 Agent 입력과 Builder의 채택 검사 양쪽에서 제외한다.

## Robot Rig·Camera·측정 q

MuJoCo Real/Sim의 Native Pose는 저장된 물체 배치를 그대로 재생한다. 학습 Recipe에서 활성화할 물체를 선택하기 전에도 저장된 작업 물체가 영상에 나타난다. Pose는 측정 q를 적용하고 물리 Step을 실행하지 않는다. Physics 실행에서는 Recipe의 물체 선택을 적용한다. 동일 Package의 실제 Qt·MuJoCo 검증과 Side/Wrist 정합 결과는 [전체 Scene 실사용 검증](../docs/reviews/agent-real2sim-full-e2e-verification.md)에 있다.

같은 확정 지지 관계를 다시 적용할 때 기존 Scene의 지지 앵커와 근거가 유지된다. 앵커를 명시적으로 다르게 지정하면 충돌로 처리한다. Camera Pose만 정합하면 수치가 동일한 K·왜곡의 기존 근거가 유지된다.

- **Robot Rig**는 URDF·Link·Joint·Mesh와 조립 정보의 기준이다. Scene Prepare는 Workspace의 `robot_rigs/<rig>/rig.yaml` 또는 버전이 붙은 Rig를 선택한다. Scene·Capture·Export는 각자의 참조와 SHA를 유지한다. Capture를 사용할 때는 봉인된 모델·Mapping·관절 이름/순서와 rad 단위를 검증한다. 동일한 원본 링크에 고정 Camera 링크만 추가된 검증 가능한 Rig 파생본은 원본 링크의 FK를 대조해 재생할 수 있다.
- **Side**는 Robot Link와 독립된 고정 Camera다. **Wrist**는 한 URDF Link에 고정된 공유 광학 Pose를 사용한다. Wrist의 World Pose는 `T_world_base × T_base_link(q) × T_link_camera`로 계산한다. Capture가 바뀌면 q에 따른 FK가 달라진다. 미보정 Wrist 광학 Pose는 근거를 가진 추정으로 제안할 수 있다. 실측·보정 범위가 있으면 적용한다. Robot의 물리 Mount와 원본 q, 확정 보정은 보존한다.
- **사진 Camera**는 사진의 해상도와 EXIF·픽셀 변환에 연결된 가상 시점이다. 기하 단위는 m, 관절 단위는 rad, World는 오른손 +Z다. Camera Pose는 Camera-to-parent이며 광학 축은 +X 오른쪽, +Y 아래, +Z 앞이다. Camera K·왜곡·이미지 Grid와 Pose 출처는 함께 기록한다. 실제 실행 Package의 Side/Wrist 준비 조건은 아래 Export 절을 따른다. [좌표와 실측 보호](SCENE_RULES.md) · [Capture Reader](src/real2sim_builder/capture.py)

### 고정 카메라의 World 보정과 Capture 비교

테이블에 고정한 ChArUco 보드의 치수와 `T_world_board`를 별도로 측정한다. 보드 원점을 World로 택할 수 있다. 이 경우 보드의 +Z와 Studio의 World +Z 방향이 일치하도록 좌표를 선언한다. 보드의 서로 다른 원본 센서 프레임을 추정용과 검증용으로 나누고, 아래 옵션을 YAML로 저장한다. 파일 경로는 Project 기준이다.

```yaml
board:
  dictionary: DICT_4X4_50
  squares: [6, 5]
  square_length_m: 0.030
  marker_length_m: 0.021
  T_world_board:
    - [1, 0, 0, 0]
    - [0, 1, 0, 0]
    - [0, 0, 1, 0]
    - [0, 0, 0, 1]
fit_images: [input/side_board_fit.png]
validation_images: [input/side_board_holdout.png]
```

```bash
python -m real2sim_builder.cli candidate "$PROJECT" fit "$CANDIDATE" --target static-camera:side --options "$OPTIONS"
```

두 그룹 모두 최대 재투영 오차가 1px 미만이면 열린 Candidate에 `T_world_cam`을 보정된 Pose로 저장한다. 이 Pose는 이후 카메라 최적화에서 보호된다. 이 단계에는 로봇 q·FK·Base 추정이 들어가지 않는다. Wrist는 별도 Link 상대 Pose와 q 기반 FK를 사용한다. 같은 보드 위 재투영 오차는 그 공간에서의 광학 일관성을 평가한다. 실제 그리퍼 정확도에는 독립적인 3D 측정과 별도의 검증이 필요하다.

왜곡 모델이 있는 새 Real/Sim Pair는 같은 해상도에서 OpenCV `getOptimalNewCameraMatrix`의 `alpha=0` 결과를 사용한다. Pair sidecar에 원본 K·왜곡, `newCameraMatrix`, 무왜곡 Real 이미지의 경로를 저장한다. Sim RGB와 비교 지표는 그 격자에 맞춰 저장된다. 원본 Capture와 기존 Pair는 각자 기록된 격자를 유지한다. 변환한 사진·마스크·랜드마크를 Builder 자료로 쓰려면 별도로 복제한 Project에서 `rectify-evidence "$PROJECT_COPY"`를 실행한 뒤 뷰를 등록한다. [Golden 회귀 벤치마크](tests/test_reprojection_benchmark.py)

### 기존 Capture를 이용한 Markerless 관절 보정

`fit-markerless`는 봉인된 Capture에서 사용 가능한 Side/Wrist RGB와 센서별 측정 관절각을 읽는다. 현재 Scene을 쓰려면 `--candidate`를 생략한다. Rig와 관절 매핑을 확인한 뒤, 초기 카메라 Pose·렌즈 보정·로봇 Visual은 해당 관측 계산에 활용한다. 출력은 Project 밖의 새 경로에 지정한다.

```bash
python -m real2sim_builder.cli fit-markerless "$PROJECT" \
  --candidate "$CANDIDATE" --sessions "$SESSION_1" "$SESSION_2" \
  --destination "$DIAGNOSTICS/markerless-result"
```

약 80%의 Capture로 강체 위치를 먼저 맞춘 후 5축 오프셋·스케일, 세 피치축 처짐 및 Wrist 마운트를 공동 피팅한다. 처짐 입력은 공칭 URDF의 질량·관성으로 계산한 MuJoCo 중력 바이어스다. Gripper 값은 원래 측정값을 쓴다. `calibrated` 또는 `measured` 카메라·Base는 고정한다. Side 외부 기준이 모두 자유로우면 정적 World 기준점이 없는 한 공칭 Base로 좌표계를 고정한다. 자동 추출 실험은 `--options`에 `automatic_diagnostics: true`를 명시한다. 이 옵션에서 Side는 시간 중앙값 배경의 차분으로 윤곽을 구하며, 밝은 배경에서 Lab 색도와 HSV 채도가 거의 그대로인 밝기 변화로 그림자와 그림자가 걷힌 영역을 걸러낸다. Wrist는 세 시점 이상에서 교차 확인된 정적 SIFT 트랙을 사용한다. 각 세션의 배경과 트랙은 독립적으로 처리한다.

학습에 사용할 수 있는 Side 윤곽·Wrist 정적 트랙·정적 기준점을 각각 목적 함수에 넣는다. 품질이 낮거나 빠진 카메라 프레임만 제외하므로 같은 Capture의 다른 센서는 계속 쓸 수 있다. Wrist 학습 트랙이 없으면 공칭 Wrist 마운트를 고정한다. Side와 Base가 모두 자유롭고 독립 World 기준점이 없으면 공칭 Base로 모호성을 고정한다. 독립 평가가 불가능한 경우 사용할 수 있는 자료로 피팅한 후 Holdout 지표를 비워 둔다. 최적화 신호가 모두 없으면 명목 프로필과 `NO_USABLE_EVIDENCE` 진단을 저장한다.

기본 피팅은 제공된 마스크와 수동 기준점을 사용한다. 선택적인 `--options` YAML에서 `masks`는 `세션/capture_NNN`을 원본 해상도 이진 마스크의 Project 상대 경로에 연결한다. `anchors`의 각 항목은 `capture`, `camera` (`side` 또는 `wrist`), `world_m: [X, Y, Z]`, `uv_px: [u, v]`를 사용한다. `uv_px`와 제공된 마스크는 원본 격자에서 입력하고, 프로그램이 Phase 1의 `newCameraMatrix` 격자로 옮긴다. 품질 플래그가 붙은 Capture는 기본으로 제외되고 `include_flagged: true`를 쓴 피팅은 진단 용도로만 저장한다.

`inputs.json`에 입력과 제외 이유, `report.json`에 사용 신호·Train/Holdout·대응점 수·오차·IoU를 기록하고 보정 프로필 JSON을 저장한다. 렌더 가능한 Side Holdout이 있으면 `holdout-before.png`와 `holdout-after.png`에 같은 사진을 비교한다. 학습 사진만 있으면 `training-*.png`로 표시한다. 주황색은 Real 추출 윤곽이고 청록색은 MuJoCo 윤곽이다. 진단 저장에 성공하면 CLI 종료 코드는 0이다. `REVIEW_READY`와 `NEEDS_REVIEW`는 별도의 판정이다. Holdout 최대 Side 엣지 오차 <2px, 최대 Wrist 재투영 오차 <1.5px, 평균 오차와 IoU 비악화 및 관절 한계 준수는 실행용 프로필 적격 여부에만 반영한다. 실제 3D 손끝 오차는 독립 기준 좌표가 있어야 평가할 수 있다.

보라색 외장 SO-ARM101은 `--options`에 `mode: purple_base_first`를 지정할 수 있다. Phase 1의 무왜곡 Side 격자에서 HSV·Lab 색과 연결 성분을 사용해 고정 베이스까지 검출한다. URDF의 고정 링크와 가동 링크를 구분하고, 손목 카메라 고정 브랜치는 비교용 MuJoCo 장면에서 제외한다. 검은 서보는 가림 계산에 남겨 두고 보라색 실루엣에서는 제외한다.

두 단계 모두 같은 보라색 전체 로봇 마스크와 실제 MuJoCo 링크 실루엣을 비교한다. 첫 단계는 측정 q와 카메라를 고정하고 베이스의 상대 6자유도를 피팅한다. 이전 옵션 파일의 `base_refine_6dof` 값과 무관하게 평행이동 3축과 회전 3축을 함께 탐색한다. 측정·보정으로 보호된 베이스는 고정한다. `optimize_camera: true`인 경우에만 학습용 정적 기준점 네 개 이상으로 별도 Side 후보를 구해 기준점과 로봇 정합이 함께 개선되는지 확인한다. 두 번째 단계는 강체 변환을 잠그고 5축 관절 오프셋·스케일과 피치 3축 처짐만 피팅한다. 두 단계 모두 학습 전체 IoU와 양방향 엣지 거리 평균·최대가 악화되는 후보를 거부한다. 최적화는 25px에서 자른 Huber 거리와 IoU를 사용하며 보고서의 평균·최대는 자르기 전 픽셀 거리다. Holdout은 피팅 후 두 후보를 한 번씩 검사한다. 악화된 단계는 기각하고 직전 유효 프로필을 유지한다. 보고서의 단계별 수치와 그림에는 기각된 시도도 표시하며, 저장된 프로필의 단계는 `effective_stage`에 기록한다. Holdout으로 재탐색하지 않는다. `real-sim-overlay.png`는 같은 실제 사진 위에 공칭·강체·관절 보정 결과를 차례로 표시한다. `effective_calibration.json`은 자동 적용되지 않는 검토용 프로필이다.

적격 프로필을 적용하려면 기존 **MuJoCo Native Pose** `paired_session` Recipe 복사본에 다음 항목을 추가한다. `ee_ik`는 보정된 FK가 만든 EE/Wrist 목표를 Native 모델의 관절 범위 안에서 추적한다. CLI는 기존 `robot_learning_workbench.cli prepare/run` 경로를 사용한다.

```yaml
# 기존 Recipe의 대응 블록에 항목 추가
inputs:
  effective_calibration: /path/to/markerless-result/effective_calibration.json
execution:
  sync_mode: effective_joint  # 또는 ee_ik
```

프로필은 동일한 URDF·관측 매핑·공칭 프레임·렌즈 격자를 요구한다. 이 설정은 해당 세션의 Sim Pose에 적용하며 Teleop의 제어값은 기존 경로를 따른다. Capture의 측정 q와 보정 q 및 실제로 적용된 Sim q를 각각 추적한다. 기본 Studio UI는 기존 동기화를 사용한다. Isaac의 이 프로필 적용은 현재 지원하지 않는다.

## 저장 위치와 이름

`PROJECT`는 보통 `<workspace>/scenes/<project-name>`이다. 사람용 폴더 이름과 Project ID·Capture ID·Asset 버전·Revision SHA는 각각 다른 식별자다.

| 내용 | 경로와 규칙 |
|---|---|
| Scene 입력 | `PROJECT/input/scene_photos/`, `model_references/`, `scene_memo.txt`, `evidence.yaml`. 역할·배치 ID·파일 SHA를 함께 저장한다. |
| Capture와 수정 메모 | `PROJECT/input/captures/<session>/capture_NNN/`. 원본 RGB·q·시간·`capture_manifest.yaml`을 봉인하고 Pair 파일과 등록 정보를 별도로 게시한다. Real/Sim 수정 메모는 `working/reconstruction_memo.json`에 Source identity와 함께 저장한다. |
| Model Library | `<workspace>/object_assets/<asset_id>/vNNN/manifest.json`. `asset_id`, 버전, 내용 SHA를 구분한다. 동일한 내용은 기존 버전을 재사용한다. Project의 기존 `input/object_assets/`도 Library에서 조회한다. |
| 현재 작업 Scene | `PROJECT/working/current_scene.yaml`. 생성과 정합은 아래 Candidate에서 진행하며 Candidate를 Current로 채택하려면 명시적인 Promote가 필요하다. 실행 승인과 물리 검증 상태는 별개다. |
| Candidate·진행·제작 기록 | `PROJECT/scratch/agent/<name>/candidate_scene.yaml`, `candidate.json`, `reconstruction.json`. 제작 결과는 `modeling/`, 비교와 보존 Scene은 `fitting/`, 결과 이미지 색인은 `evidence/index.html`에 둔다. 현재 작업은 `PROJECT/working/state.json`에서 확인한다. |
| 내보낸 실행 Revision | 새 Review Package는 `PROJECT/exports/<revision>/`에 자동 저장된다. 이전 `scratch/agent/<name>/exports/` 패키지도 등록된 위치에서 계속 사용한다. 등록은 `project.yaml`, 엔진별 Pose/Physics 실행 설정은 `PROJECT/configuration/`에 기록된다. |

제작 기록은 최종 상태·픽셀 오차와 카메라별 비교 시트를 상단에 표시한다. 그 아래에서 Side 잠금, Wrist 잠금, Builder의 배치·정합 검토 회차를 펼쳐 볼 수 있다. 각 회차의 개별 뷰도 펼침 목록에서 확인한다. 이미 종료한 Candidate의 기록을 다시 만들 때는 Builder 환경에서 `python -m real2sim_builder.visual_evidence <candidate_dir> --backup-legacy`를 실행한다. 저장된 비교 이미지와 지표에서 페이지와 필요한 시트를 생성한다.

## 실행·중단·재개

Workbench는 별도의 Backend Python에서 설치된 `codex` CLI를 실행한다. 공식 로그인과 계정 전환·모델·추론 강도는 기존 작업 창에서 선택한다. Builder의 Codex Home은 `REAL2SIM_CODEX_HOME` 또는 기본 `~/.local/share/real2sim-builder/codex`이며 Project 밖에 둔다. UI가 선택한 모델과 추론 강도는 `REAL2SIM_CODEX_MODEL`, `REAL2SIM_CODEX_EFFORT`로 전달한다.

새 모델 제작에는 Blender와 `bwrap`이 필요하다. Blender는 Workspace `runtime/reconstruction.yaml`의 `runtimes.blender.executable`을 우선하고, 이 값이 없으면 기존 실행 파일 선택 절차에서 `REAL2SIM_BLENDER`를 사용할 수 있다. Scene 만들기와 Real/Sim 정합의 CLI 작업 프로세스는 `REAL2SIM_USD_PYTHONPATH`를 우선하며, 없으면 Workspace의 `runtimes.physics.source`를 직접 읽는다. USD 경로와 그 아래 `bin`은 해당 작업 프로세스에만 적용된다. Library Worker도 같은 Workspace 설정을 읽는다.

새 작업은 Candidate의 `workspace/work`에서 실행한다. `inputs/`는 읽기 전용이며 실험 코드, 변경한 자산, 비교 이미지와 제출 파일을 재개할 때 사용한다. Builder는 작업 폴더 밖에서 원본·비교 관측·등록을 관리한다. 이어서 실행은 `codex-workspace/1` Candidate의 동결 입력과 Codex 세션을 사용한다. 이전 엔진의 작업 기록은 열람할 수 있으며, 새 제작이나 정합은 새 Candidate에서 시작한다.

백엔드 환경에서 실행한다. 아래 `PROJECT`, `CANDIDATE`, `REFIT_CANDIDATE`, `LAYOUT`, `NEW_PACKAGE`는 실제 값으로 바꾼다.

```bash
python -B -m real2sim_builder.cli reconstruct PROJECT --candidate CANDIDATE
python -B -m real2sim_builder.cli status PROJECT
python -B -m real2sim_builder.cli control PROJECT stop
python -B -m real2sim_builder.cli refit-pairs PROJECT --candidate REFIT_CANDIDATE --scene-state LAYOUT --config refit.yaml
python -B -m real2sim_builder.cli export PROJECT --candidate CANDIDATE --destination NEW_PACKAGE --allow-unvalidated
python -B -m real2sim_builder.cli verify NEW_PACKAGE
```

저장된 Candidate를 Source로 사용할 때 `refit.yaml`의 예시는 다음과 같다. Capture ID는 `input/evidence.yaml`에 등록된 `snapshot_id`로 바꾼다. 비교용 ID는 선택한 전체 목록에 포함해야 한다. `initial_scene_candidate`를 생략하면 Source Package에 연결된 Pair 경로를 사용한다. UI는 선택한 ID를 명시적으로 전달한다.

```yaml
initial_scene_candidate: auto_001
refit_capture_ids: [snapshot_fit, snapshot_comparison]
validation_capture_ids: [snapshot_comparison]
independent_capture_ids: [snapshot_evaluation]
fitting:
  engine: mujoco
```

- **새로 생성**은 새 `auto_NNN` Candidate를 만든다. **이어서 실행**은 동일 Candidate에 연결된 Codex 대화 ID로 `codex exec resume`을 호출한다. 동결된 작업 공간에서 기존 대화와 도구 기록, `WORKLOG.md`, 최근 검토 피드백을 함께 사용한다. 세션 기록이 없거나 Codex Home이 변경됐을 때는 기존 파일로 새 대화를 시작한다. 실행 실패 후 표시되는 **작업 파일로 복구**나 CLI의 `--recover-from-files`로도 파일 복구를 선택할 수 있다. Real/Sim 창을 다시 열 때는 같은 Source, Capture 역할과 엔진을 선택한다. 수집된 제출이나 검증된 체크포인트는 같은 입력에서 온라인 호출 없이 후속 작업을 이어간다.
- **중단**은 기존 제어 파일을 통해 소유 프로세스 그룹에 전달한다. 새 Workspace 제작·정합에는 고정된 시간 및 횟수 상한이 없다. 사용량 소진은 `PAUSED`, 사용자 중단은 `STOPPED`로 남긴다. 한도가 충전되거나 공식 로그인으로 계정을 전환한 뒤 같은 후보에서 이어서 실행한다. 계정을 전환하면 같은 로컬 대화를 현재 로그인으로 재개하며, 서비스가 새 계정의 요청을 허용해야 한다. 시도 수·오류·기존 대화 재개 또는 파일 복구 여부는 UI에서 확인한다. [세션 저장과 실제 검증](../docs/reviews/agent-codex-session-resume.md)

## MuJoCo·Isaac Export와 실행 준비

Workspace Pipeline의 실행 설정에서 프로젝트와 **Scene 버전 (Revision)**을 선택한다. 저장한 Recipe는 `inputs.scene_revision`으로 그 버전을 고정한다. 프로젝트 폴더만 저장된 옛 Recipe는 준비할 때 마지막 등록 버전을 사용한다.

Agent의 부분 렌더와 분석은 `workspace/work/experiments/`에 있다. Builder가 다시 계산한 비교 영상은 `evidence/assets/`에 저장한다. 최종 비교는 `fitting/final/manifest.json`에서, 채택 당시 Scene과 지표는 `checkpoints/checkpoint_NNN/`에서 찾을 수 있다. Real 마스크가 없는 Object는 IoU가 비어 있다. 지정한 비교용 Capture는 Builder의 채택 검사에만 들어간다. 검증을 통과한 신규 USDA는 Workspace 공용 `object_assets/`에 버전으로 등록되며, 이 버전은 제작 Project를 삭제해도 남는다. 과거 Project 로컬 버전의 공용 복원은 **Library에 게시**를 사용한다.

Native MuJoCo Physics 프로필을 가진 Package에는 별도 `replay-actions PACKAGE TRACE.json` 진단을 실행할 수 있다. Trace에는 `scene_identity`, `robot_model_sha256`, `joint_order`, `initial_q_rad`, `provenance`와 순서대로 된 `samples`를 넣는다. 각 Sample은 초기화 기준 제어 시각 `time_s`, 모델 rad 명령 `target_rad`, 선택적인 실행 후 관측 `q_measured_after_rad`를 받는다. 제어 간격은 Package의 실제 Native 간격으로 확인한다. `--control-case held_initial_targets` 또는 실제 열린 각도 `gripper_open_rad`를 제공한 `open_gripper`로 대조할 수 있다. 결과에는 실제 스텝 수, q 오차, 물체 궤적과 접촉이 저장된다. Pose Replay에 사용하는 봉인된 측정 q만으로는 명령 Trace를 구성할 수 없다.

비교가 끝난 체크포인트와 구조적으로 내보낼 수 있는 초기 부분 초안은 미승인 **Review Package** 게시 대상이다. 초안의 서명과 파일을 검증하며, 초안 전용 Export는 검증 이미지와 물리 Step을 0으로 기록한다. 채택한 Scene과 승인 상태는 별도다. Package에는 `manifest.json`, `scene.json`, `authored_scene.json`, 모델·재질·Collision 의존 파일, MuJoCo MJCF·Isaac USD 및 실행 프로필이 들어간다. `verify`는 저장된 Package의 identity와 파일 closure를 확인한다.

- **Native Pose**는 Real/Sim 비교에서 측정 q를 Native Articulation에 적용한다. Native 실행 프로필은 Robot URDF와 Follower Mapping, 유효한 초기 여섯 관절 rad 또는 연결된 Capture, Robot Base, Robot Collision, 고정 Side와 공유 Link에 장착된 Wrist 및 명시적 640×480 센서 Grid를 요구한다. 수동 Export에서 초기 자세와 Mapping을 제공하려면 `--initial-joint-rad`, `--mapping`을 사용한다.
- **Native Physics**는 Source·DataGen·물리 평가에서 중력·접촉과 관절 목표 추종을 실행한다. 활성 동적 물체에는 양수 질량과 비음수 마찰이 필요하다. 준비 조건이 부족하면 엔진·모드별 이유가 `native_readiness`에 남는다. Workbench의 Real/Sim 목록은 사용할 수 있는 Pose 프로필이 있는 등록 Package를 보여 준다. [Native 실행 계약](../docs/reviews/native-only-simulation.md)

## 제거한 엔진과 검증 근거

- **제거한 실행 코드**에는 `reconstruction_stages.py`, `stage_workers.py`, `stage_runtime.py`, `stage_artifacts.py`, `stage_resume.py`가 포함된다. 전용 DA3·SAM·CPD와 FLUX·PriorDepth·Bria 경로, Hybrid/Joint Scene Solver 및 관련 Runtime 템플릿도 제거했다.
- **제거한 CLI**는 구형 `run`, 중복 `modeling-run`, `reconstruct`와 `refit-pairs`의 `--run-modeling` 옵션이다. 기존 landmark·카메라 보정과 명시적인 Blender 제작, Capture/FK, Library, Native Renderer, Export는 계속 사용한다.
- **보존한 자료**는 과거 Scene·제작 기록·로컬 환경·가중치다. 과거 Stage 기록과 시험 성적은 당시 구현 이력으로 읽는다. [전환 및 개발 이력](../docs/automated-reconstruction.md)

| 범위 | 2026-11-20 전환 작업에서 확인한 결과 |
|---|---|
| 집중 검증 | [JUnit 결과](../workbench_runs/diagnostics/agent-real2sim-trv4WN/retirement-verified.xml) **47 통과, 실패·오류·스킵 0**. Qt 신호와 Capture 계약, 테스트 응답을 쓴 Agent 경로, 실제 Blender USDA/Library, MuJoCo Pose·중력·접촉, Isaac USD Export·파싱을 포함한다. |
| 저장된 실제 자료 | 저장된 Agent Scene을 Qt에서 열고 Scene 선택·Capture 연결을 확인했다. `capture_002`의 측정 q로 MuJoCo Side/Wrist를 실제 렌더했다. 과거 `auto_002`의 배치된 객체 19개와 봉인된 Side/Wrist도 읽기 전용으로 연결했다. [Qt 기록](../workbench_runs/diagnostics/agent-real2sim-trv4WN/actual-ui-reopen.json) · [Native 렌더 기록](../workbench_runs/diagnostics/agent-real2sim-trv4WN/retirement-native/result.json) |
| 실제 정합 품질 | 저장된 정합용 Capture에서 Side MAE `0.173 → 0.169`, Wrist는 동일했다. 앞서 저장한 다른 세 자세에서는 Side 오차가 소폭 증가했다. 실제 여러 시점의 독립 정합 정확도는 미검증이다. [정합 점수](../workbench_runs/diagnostics/agent-real2sim-trv4WN/precision-scores.json) · [다른 자세 비교](../workbench_runs/diagnostics/agent-real2sim-trv4WN/precision-earlier-poses.json) |
| 보존과 미실행 | [보존 대조](../workbench_runs/diagnostics/agent-real2sim-trv4WN/preservation.json) 범위의 2,532개 파일에 변경·누락·신규가 없다. 전환 작업에서 새 온라인 Codex 전체 실행, 실제 Isaac PhysX, 실물 로봇/Task는 실행하지 않았다. |

로컬 `workbench_runs/diagnostics/`는 Git 제외 증거다. 기능별 재검증은 [verify-real2sim](../.agents/skills/verify-real2sim/SKILL.md)의 QUICK 및 필요한 RUNTIME을 사용한다.

## 공개 구현에서 확인한 방법과 적용 범위

| 공개 구현 | 확인한 동작 | 현재 적용 |
|---|---|---|
| RoboSimStudio | Scene 파일 저장 후 재빌드하고 Snapshot과 비교 이미지를 검사한다. 비교 도구는 물체별 관측과 Sim 마스크를 연결하고, 물리 도구는 고정된 로봇·열린 그리퍼 등의 대조 재생으로 접촉을 검사한다. | 기존 Builder에서 MuJoCo의 가림이 적용된 Object·그리퍼 윤곽과 수동 물리 실행의 접촉 정보를 검토에 제공한다. [실제 작업 지침](https://github.com/robosimstudio/robosimstudio/blob/ba3650c4669fffabb7bd52802f4fdf6cdc66cb19/examples/live/AGENTS.md) · [서버 실행 루프](https://github.com/robosimstudio/robosimstudio/blob/ba3650c4669fffabb7bd52802f4fdf6cdc66cb19/robosimstudio_real2sim_agent/server.py) · [비교 구현](https://github.com/robosimstudio/robosimstudio/blob/ba3650c4669fffabb7bd52802f4fdf6cdc66cb19/robosimstudio_real2sim_agent/compare.py) |
| GPT-6 Blender Reconstruction | Blender MCP로 화면을 렌더하고 여러 번 편집한다. 단일 이미지의 가려진 형상과 실제 스케일, 관통에 한계가 남는다. | 기존 `blender_source` 작업에서 직전 버전의 실제 모델 렌더와 Scene 비교를 첨부 번호로 연결한다. Agent는 메시에 필요한 bpy 소스를 작성한다. Builder가 Sandbox 실행·치수 검증·버전 등록을 맡는다. [실제 작업 프롬프트](https://github.com/anhao-zhang/gpt6-blender-reconstruction/blob/6fc99fd3ef08be976909713ef181e34192bb3436/prompts/reconstruction_base.md) · [결과와 한계](https://github.com/anhao-zhang/gpt6-blender-reconstruction/blob/6fc99fd3ef08be976909713ef181e34192bb3436/README.md) |
| GPT6-real2sim | 동기화한 q와 공유 FK로 고정·장착 Camera를 연결한다. 접촉 기반 MuJoCo 움직임과 Blender 영상을 따로 확인한다. YAM 예에서는 시각적으로 맞춘 궤적을 만들었지만 접촉만으로 마이크 세 개를 모두 부착하지 못했다. | 고정 K/마운트 조건을 유지하며 각 관측 q에서 재생하고, 접촉 시작과 힘을 별도 기록한다. 실제 관측 마스크가 없는 윤곽에는 Sim 투영만 표시한다. [실행과 실패 사례](https://github.com/lingxiao-guo/GPT6-real2sim/blob/736da5c2c6da040a653e581b8f8052ae5559ad51/real2sim_pipeline.md) · [접촉 기반 시뮬레이션](https://github.com/lingxiao-guo/GPT6-real2sim/blob/736da5c2c6da040a653e581b8f8052ae5559ad51/real2sim_ep2/simulate.py) |

분석·구성·검토에는 공통 좌표와 Object ID가 들어간다. 분석 요청은 원문 메모, 해시, 사진 번호와 자산 목록을 인라인으로 전달한다. 환경에 작업 파일 읽기 도구가 없어도 답을 구성할 수 있다. 각 치수와 자산 선택은 응답의 Object 목록 및 등록된 근거에 연결돼야 한다. 이 검사로 응답 일관성을 확인하며 사진 속 모든 물체가 포함됐는지까지 자동 보증하지는 않는다.

재모델링은 부분 치수와 로컬 원점을 보호한 새 버전을 만든다. `register_object_asset()`은 현재 Workspace Library에 버전을 등록한다. Candidate에 버전을 연결하는 작업과 `publish_object_asset()`로 기존 로컬 버전 또는 다른 Workspace의 버전을 가져오는 작업은 별개다. Builder가 새 버전의 Candidate를 렌더하고 비교 기준을 통과하면 채택할 수 있다. 이전 버전은 SHA로 검증해 다시 선택할 수 있다.

검토에 쓰는 윤곽은 Native MuJoCo가 실제 가림을 적용해 얻은 Sim Visual 투영이다. 가려진 픽셀이나 투영에서 보이지 않는 Object를 Real 관측에서 검출했다고 표시하지 않는다. Real 마스크가 확보되지 않은 경우 그 윤곽은 Agent가 이미지를 대조하는 근거일 뿐 Object IoU나 정확도 점수에 포함하지 않는다. Workbench의 MuJoCo Pose는 패키지의 조명 설정과 Builder와 동일한 화면 색 변환을 사용한다. 명시 등록된 별도 MJCF는 자체 모델·조명을 가지므로 영상이 같다고 가정하지 않는다.

Wrist 마운트의 하우징과 기구는 Physics에서 명시 관성이 필요하다. 형상이 없는 고정 광학 좌표 프레임은 질량을 가진 부품과 구분한다. 원래 Rig의 하우징 질량·관성은 검증된 값이 들어오기 전까지 미확정이다. Isaac에는 같은 Rig의 관절 및 Collision과 일치하는 Articulation USD 바인딩이 필요하다. 수동 시험의 압력·접촉과 실제 작업 접촉은 따로 검증한다.

## 2026-11-21 실제 온라인 제작·정합·물리 검증

격리된 Workspace에서 실제 휴대폰 사진 `scene1.jpg`, `scene6.jpg`, `scene9.jpg`, 원본 Memo와 Capture 002의 Side/Wrist·측정 q를 사용했다. 온라인 Codex `gpt-6.2-astra / medium`이 9개 Object를 제안했다. 블록 세 개·작업판·책상·폼롤러는 기존 버전을 재사용했다. 컵 두 개 `v002`와 옆 벽 `v001`은 실제 Blender Sandbox에서 제작해 격리 Library에 등록했다. 컵의 높이 63mm와 블록의 보호 치수 24mm를 유지했다. 새 컵 한 버전은 두 번째 격리 Workspace에서도 명시 게시의 멱등성과 다른 Project에서의 조회를 확인했다. [사용한 원본 입력](../workbench_runs/diagnostics/agent-open-loop-7pWYKA/focused-source-inputs.json) · [Library 등록·게시](../workbench_runs/diagnostics/agent-open-loop-7pWYKA/live-library-proof.json)

초기 제작 예산은 분석·모델링·구성 호출 최대 5회, 렌더 검토 최대 2회, 요청당 300초였다. 첫 실행에서 파일 읽기 도구에 의존한 분석 요청과 사용량 제한이 각각 확인됐다. 메모 SHA 제약을 추가하는 과정에서 공유 문자열 Schema까지 바뀌어 빈 Object 목록이 생성된 문제를 독립 필드 제약으로 수정했다. Capture 배치 Schema도 실제 Capture의 배치 ID만 받도록 수정했다. 새 컵의 얇은 시각 장식 메시에서 MuJoCo 컴파일이 실패했고, Visual 전용 메시에 shell inertia를 지정한 뒤 저장된 Scene 구성에서 재개했다. Collision 메시와 물리 질량은 기존 방식으로 처리한다. [실제 요청별 상태](../workbench_runs/diagnostics/agent-open-loop-7pWYKA/summary.json) · [MuJoCo mesh 정의](https://mujoco.readthedocs.io/en/3.3.7/XMLreference.html#asset-mesh)

초기 제작에서 MuJoCo로 5개 시점을 렌더했다. Capture 002의 RGB MAE는 Side `0.17775 → 0.17205`, Wrist `0.23035 → 0.20022`로 줄었고 Wrist에서 보이는 Sim 그리퍼 투영은 0에서 6,281픽셀로 늘었다. Side 그리퍼 투영은 0픽셀이었다. Real Object·그리퍼 마스크를 기록하지 않은 Capture라 실제 실루엣 IoU는 산출하지 않았다. 검토 예산 소진 뒤 선택된 `checkpoint_003`의 미승인 Package를 실제 Qt Scene Prepare에서 다시 열었고 Real/Sim 목록에서 MuJoCo Pose를 확인했다. [초기 Scene 제작 이미지](../workbench_runs/diagnostics/agent-open-loop-7pWYKA/scenes/scene-pickplace-focused/scratch/agent/auto_001/evidence/index.html) · [Qt 재열기](../workbench_runs/diagnostics/agent-open-loop-7pWYKA/live-ui-reopen.json)

정밀 정합에는 Capture 007만 Agent에 전달했다. 004·006은 후보 채택 검사에만 사용했다. 온라인 검토 한 번과 240초 중단 예산에서 Agent는 공유 Side Camera 수정안을 제안했다. 아래 값은 저장된 실제 렌더의 정규화된 RGB MAE와 RGB 전체 영상의 에지 IoU다.

| Capture | Side MAE 전 → 제안 | Side 에지 IoU 전 → 제안 | Wrist MAE 전 → 제안 |
|---|---:|---:|---:|
| 004 · 채택 검사 | 0.20330 → 0.19807 | 0.04679 → 0.04270 | 0.25494 → 0.25494 |
| 006 · 채택 검사 | 0.17589 → 0.17720 | 0.04959 → 0.05334 | 0.22851 → 0.22851 |
| 007 · 정합 입력 | 0.17193 → 0.17339 | 0.04783 → 0.05726 | 0.21101 → 0.21101 |

004의 에지와 006·007의 RGB 오차가 악화되어 이전 체크포인트를 복원했다. 실제 온라인 검토에서 Agent는 수치 수정을 제안했고 형상 재모델링의 새 버전 채택은 집중 테스트에서 검증했다. Agent와 채택 검사에서 모두 제외한 Capture 005를 Workbench MuJoCo로 재생했을 때 초기·정밀 Package 모두 Side MAE 0.21166, Wrist MAE 0.19387였다. 그 Capture는 보정에 묶이지 않았으며 정지 품질 플래그가 남아 있다. [정밀 정합 이미지](../workbench_runs/diagnostics/agent-open-loop-7pWYKA/scenes/scene-pickplace-focused/scratch/agent/precision_001/evidence/index.html) · [전후 점수](../workbench_runs/diagnostics/agent-open-loop-7pWYKA/live-precision-trial-scores.json) · [미사용 Capture](../workbench_runs/diagnostics/agent-open-loop-7pWYKA/live-holdout/result.json)

| 범위 | 실제 판정 |
|---|---|
| MuJoCo 수동 물리 | 온라인 제작 Scene의 수동 실행 500스텝 완료. 새 컵 `cup_1/v002`의 실제 Collision으로 별도 24mm 합성 블록 낙하를 600스텝 실행했다. 74스텝에서 바닥 접촉이 시작됐고 블록 중심은 15.40mm 높이에 정착했다. 질량과 접촉값은 시험 입력의 조건에 해당한다. [제작 Scene 실행](../workbench_runs/diagnostics/agent-open-loop-7pWYKA/live-focused-result.json) · [컵 바닥 접촉 기록](../workbench_runs/diagnostics/agent-open-loop-7pWYKA/cup-check-fixed/result.json) |
| Isaac PhysX | 독립 합성 낙하의 실제 CPU PhysX 180스텝 완료. 저장된 사용자 Rig와 장면의 Isaac 통합은 동일 Rig의 Articulation USD 바인딩이 필요하다. [PhysX 기록](../workbench_runs/diagnostics/agent-open-loop-7pWYKA/summary.json) |
| 사용자 장면의 Native 실행 | MuJoCo Pose는 실제 재생했다. MuJoCo Physics는 `wrist_camera_mount_link`의 관성 필요, Isaac Pose와 Physics는 Articulation 바인딩 필요로 차단된다. 이 Package 기준 Source→DataGen→학습→Task 평가는 미검증이다. [엔진별 준비 상태](../workbench_runs/diagnostics/agent-open-loop-7pWYKA/live-focused-result.json) |
| 집중 검증과 원본 보존 | 핵심 38개, 마지막 Schema 변경 관련 7개, 얇은 Visual 변경 관련 14개 묶음이 각각 통과했다. 묶음에는 중복 사례가 있으며 전체 회귀는 실행하지 않았다. 격리 입력에 사용한 원본 474개 파일의 SHA 차이가 0개였고 실물 장치를 열지 않았다. [핵심 시험](../workbench_runs/diagnostics/agent-open-loop-7pWYKA/verified.xml) · [Schema 시험](../workbench_runs/diagnostics/agent-open-loop-7pWYKA/final-schema.xml) · [MJCF 시험](../workbench_runs/diagnostics/agent-open-loop-7pWYKA/mesh-export.xml) · [원본 대조](../workbench_runs/diagnostics/agent-open-loop-7pWYKA/original-input-preservation.json) |
