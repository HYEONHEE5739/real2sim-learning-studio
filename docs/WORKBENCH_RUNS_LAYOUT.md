# workbench_runs 폴더와 파일을 읽는 법

2026-12-08 조사 기준. 실제 [Workspace](../workbench_runs/)와 실행 코드의 저장·조회 경로를 대조했다. **Scene을 실행할 때는 `scenes/<프로젝트>/exports/<Revision>/`, 제작 과정을 볼 때는 `scratch/agent/<Candidate>/evidence/index.html`, 실행 설정을 편집할 때는 `scripts/<단계>/`부터 열면 된다.** 출력은 Recipe의 `output.directory`로 바꿀 수 있으므로 표의 위치는 UI 기본값과 현재 로컬 사례다. [기본 출력 경로](../robot_learning_workbench/src/robot_learning_workbench/ui/paths.py#L8) · [Scene 등록](../real2sim_builder/src/real2sim_builder/registration.py#L95) · [제작 기록 생성](../real2sim_builder/src/real2sim_builder/visual_evidence.py#L240)

## 1. 바깥 폴더 20개

`du -x -h --max-depth=1` 한 번으로 집계한 디스크 사용량이다. 보이는 크기는 반올림됐고, 하드링크 블록은 한 번만 센다. 각 항목을 지울 때 확보되는 공간은 이 수치와 다를 수 있다.

| 경로 | 조사 시 크기 | 생성 시점과 사용처 |
|---|---:|---|
| `scenes/` | 2.7 GiB | Scene Prepare가 만드는 Project. 장치·Rig와 연결하고, 입력을 등록하고, Candidate를 거쳐 실행 Revision을 발행한다. |
| `devices/` | 136 KiB | 장치 구성, 카메라, SDK 및 Precision 관절 매핑과 장치 공용 P2. 최근 선택도 여기 보관한다. |
| `robot_rigs/` | 47 MiB | 로봇 모델, 메쉬, 카메라 마운트, 관절·충돌 및 엔진용 Robot Articulation. |
| `object_assets/` | 9.5 MiB | 여러 Project가 쓰는 공용 Object Library. Asset ID 밑에 불변 버전을 두고 발급 이력을 별도 유지한다. |
| `capture/` | 291 MiB | Scene Prepare 연결의 Recipe, 세션 보고서, 워커 실행 기록. Project의 등록된 Capture와 경로가 별개다. |
| `real_sim/` | 295 MiB | Real/Sim 연결 Recipe와 세션 리포트, 렌더 작업공간. Project에 게시된 Pair는 `scenes/<project>/input/captures/`에서 찾는다. |
| `calibration/` | 24 MiB | Precision/SDK 보정 작업의 입력 및 세션 결과 위치. 선택 장치에 연결한 프로필은 `devices/` 쪽에서 확인한다. |
| `scripts/` | 164 KiB | UI에서 저장한 단계별 Recipe YAML과 학습 설정. 같은 이름의 데이터 폴더와 별도로 관리한다. |
| `source/` | 38 MiB | Leader로 Sim을 조작해 저장한 데모. 상태·동작·영상과 수집 시도 이력. |
| `annotation/` | 85 MiB | Source 재생에서 확보한 grasp·placement 등 사건 표식, 재생 결과 및 저장된 영상. |
| `datagen/` | 80 MiB | 주석 시연을 재배치해 만든 Mimic 결과. 실패 시도와 발행된 에피소드가 따로 있다. |
| `curation/` | 56 KiB | Native 데이터의 선택·제외·프레임 범위·split을 담은 Revision. 기존 데이터·부모 Revision을 참조할 수 있다. |
| `dataset/` | 58 MiB | 변환·병합된 LeRobot Dataset. `meta/`, Parquet 데이터, 카메라 영상과 Workbench 계보를 둔다. |
| `policy/` | 2.4 GiB | 학습 결과와 여러 step의 checkpoint. 가중치 외에 학습 재개용 optimizer·RNG 상태 등도 체크포인트에 들어간다. |
| `evaluation/` | 121 MiB | Sim·오프라인·실물 평가의 기본 출력 그룹. 현재 로컬의 대표 Sim Eval은 `train_002_act_cup_1`이다. |
| `runtime/` | 823 MiB | 로컬 Qt 인터프리터 `qt/`와 `reconstruction.yaml`. 기본 런처와 검증 도구가 Qt 바이너리를 이 위치에서 찾는다. |
| `diagnostics/` | 4.3 GiB | 과거 검증·보정 실험의 격리 결과. 이 안의 `scenes/` 등은 실험용 하위 Workspace일 수 있다. 개별 진단에 대한 소스·테스트 참조는 정리 감사 문서에서 확인한다. |
| `review_bundles/` | 1.6 MiB | 조사 시 교차 리뷰용 ZIP 1건. 파일 이름이나 용량만으로 다른 리뷰 증거의 대체 가능 여부를 알 수 없다. |
| `.assets/` | 277 MiB | Scene 자산 이관에서 쓰는 SHA 이름의 파일 풀. 코드는 내용을 검증한 뒤 Project 쪽 경로에 하드링크를 만든다. |
| `.review/` | 8 KiB | Curation UI의 임시 프리뷰 위치. 개별 세션 UUID 경로를 사용한다. |

근거는 [Scene Prepare 세션 경로](../robot_learning_workbench/src/robot_learning_workbench/ui/session_page.py#L418), [Real/Sim 세션 경로](../robot_learning_workbench/src/robot_learning_workbench/ui/real_sim_page.py#L293), [Precision 보정 저장](../robot_learning_workbench/src/robot_learning_workbench/robot/precision_storage.py#L18), [Recipe 폴더](../robot_learning_workbench/src/robot_learning_workbench/ui/pipeline_settings.py#L35), [런처 환경](../run_workbench_ui.sh#L5), [하드링크 복제](../robot_learning_workbench/src/robot_learning_workbench/scene_migration.py#L9), [Curation 프리뷰](../robot_learning_workbench/src/robot_learning_workbench/ui/curation.py#L24), [배포 전 정리 조사](release-cleanup-audit.md)에서 확인할 수 있다.

### 보정 세션, 실행 환경, 진단에서 끝 파일을 찾는 법

| 탐색 경로 | 실제 끝 파일과 역할 |
|---|---|
| `calibration/sessions/precision_20261030_01.yaml` → `calibration/sessions/precision_20261030_01/` | `precision-report.json`이 보정 세션 결과다. 같은 상위의 `.workbench-runs/<run-id>/commands/<id>.json` 등은 이 세션을 실행한 워커 쪽 기록이다. 사용 장치에 실제로 연결된 보정은 `devices/so-101-device/precision/{leader,follower}.json`에서 확인한다. |
| `runtime/reconstruction.yaml` · `runtime/qt/` | 전자는 Builder 실행 환경 설정이다. 후자는 `pyvenv.cfg`, `bin/python3.11`, `lib/python3.11/site-packages/PyQt6/…`까지 포함하는 Qt 환경이다. 여기의 `Qt6/qml/…`이나 `__pycache__/…pyc`는 Qt·Python 설치 트리다. |
| `.assets/<64자리 SHA>` | 확장자 없는 파일 한 개가 실제 leaf다. 이관이 만든 Project 쪽 입력 파일과 같은 내용을 하드링크로 공유할 수 있다. 사람용 파일명과 이관 원본은 Project의 `input/migration/provenance.json`이 있을 때 확인할 수 있다. |
| `.review/981d47ebed6144e2ba3047986e99c1e8/` | 조사 시 이 UUID 폴더는 비어 있었다. Curation이 프리뷰를 위해 만드는 임시 위치다. 데이터 자체는 `source/`·`datagen/`·`evaluation/` 등에 있다. |
| `review_bundles/agent-real2sim-gemini-review-dc8688f.zip` | 리뷰용으로 묶은 압축 파일 한 건이다. Scene 및 모델 등록 경로가 따로 있으므로 이 ZIP에 든 사본을 실행판으로 선택할 이유는 없다. |
| `diagnostics/agent-full-e2e-9rDrsu/…` | 별도 E2E 실험의 Scene·Capture·코드 결과가 같이 있다. `scenes/…/scratch/agent/…/fitting/reviews/review_002/trial-selection.json`처럼 구형 제작 구조까지 보관되어 있다. |
| `diagnostics/markerless-optional.CRmAK9/final-fixture/…` | 테스트 픽스처·이관·패키지 사본이 다시 겹쳐 들어간 예다. 경로에 `projects/…/exports/scene-v8-native/assets/<SHA>/soarm_isaaclab/…/usd/configuration/`까지 나타나는 이유는 옛 로봇 소스의 내부 디렉터리를 패키지 자산 아래에 보존한 사본이 있기 때문이다. |

[Precision 리포트 예시](../workbench_runs/calibration/sessions/precision_20261030_01/precision-report.json) · [Builder 런타임 설정 탐색](../real2sim_builder/src/real2sim_builder/files.py#L143) · [Qt 실행 환경](../run_workbench_ui.sh#L5) · [이관 자산 풀](../robot_learning_workbench/src/robot_learning_workbench/scene_migration.py#L9) · [Curation 임시 경로](../robot_learning_workbench/src/robot_learning_workbench/ui/curation.py#L24)
## 2. Scene 한 개가 왜 이렇게 깊은가

실제 프로젝트인 `colorblock-pickplace`를 기준으로 운영자가 많이 여는 경로를 표시했다. `<…>`는 실행마다 달라지는 경로이고, 보정·캡처·단계에 따라 생성되는 파일이 달라진다.

```text
workbench_runs/scenes/colorblock-pickplace/
├── project.yaml
├── history.jsonl
├── input/
│   ├── scene_memo.txt
│   ├── scene_photos/
│   ├── evidence.yaml
│   ├── assets/ · robot/
│   └── captures/
│       ├── session_20261130_05/capture_001/
│       │   ├── capture_manifest.yaml
│       │   ├── state.json · metadata.json
│       │   └── Side/Wrist 이미지 파일
│       └── real_sim_20261130_01/capture_005/  # 실제 RGB와 Sim 비교 이미지
├── _removed_captures/<작업 ID>/              # 이전 제외/백업 기록
├── working/
│   ├── owner.json · state.json
│   └── capture_import.json · calibration_holdout_usage.jsonl
├── configuration/native-<manifest SHA>-<엔진>-<pose|physics>.json
├── scratch/agent/
│   ├── auto_003/
│   └── refit_001/
│       ├── candidate.json · candidate_scene.yaml
│       ├── alignment_source.yaml · reconstruction_memo.json
│       ├── reconstruction-config.yaml · reconstruction.json · metrics.json
│       ├── workspace/
│       │   ├── run.json · codex-session.json
│       │   ├── draft.json                         # 있는 Candidate만
│       │   ├── validated.json · validated_scene.json
│       │   ├── attempts/ · validations/
│       │   └── work/
│       │       ├── inputs/scenes/experiment/      # 동결된 격리 Project
│       │       ├── inputs/{context,scene,library}.json
│       │       ├── submission.json · feedback.json · alignment_checkpoint.json
│       │       └── scripts/ · experiments/ · preview/
│       ├── modeling/
│       ├── fitting/{checkpoints,final}/
│       └── evidence/index.html
└── exports/
    ├── refit_001-fingertip-contact-review/
    └── refit_001-cup-ids/
        ├── manifest.json · scene.json · authored_scene.json · provenance.json
        ├── calibration.json · effective_calibration.json · camera_projection.json
        ├── execution_profiles.json · scene_memo.txt
        ├── scene.xml · scene_base.xml · objects/<id>.xml
        ├── scene.usda
        └── assets/ · evidence/
```

| 묶음 | 사람이 확인할 내용 | 코드가 이 폴더를 따로 두는 이유 |
|---|---|---|
| `input/` | 촬영 원본, 사용자가 준 자료, 원래 메모. `evidence.yaml`은 자료의 위치·세션·해시와 함께 목록을 제공한다. | 원본 증거와 제작 결과를 따로 관리한다. Camera의 read 구간, 관절 측정과 품질 근거를 보존한다. [Capture 게시](../robot_learning_workbench/src/robot_learning_workbench/robot/capture.py#L375) · [Evidence 저장](../real2sim_builder/src/real2sim_builder/project.py#L155) |
| `project.yaml`·`working/` | 등록된 Revision과 활성 장치·Rig, 프로젝트 작업 상태. `working/current_scene.yaml`은 코드가 읽는 선택적 작업 Scene이며 조사한 프로젝트에는 없었다. | 같은 프로젝트에서 여러 Refit과 발행본을 다룬다. 조회는 누락 항목을 건너뛰고 쓰기 경계에서만 유령 인덱스를 정리한다. [인덱스 정리](../real2sim_builder/src/real2sim_builder/project.py#L168) |
| `scratch/agent/<Candidate>/` | `candidate_scene.yaml`은 작업 중 Scene. `alignment_source.yaml`은 Refit 시작 기준 전체 Scene. `reconstruction_memo.json`은 그때 입력한 개선 요청과 기준 Revision. `refit_001`의 이번 메모는 빈 문자열이다. | 기준 스냅샷을 해시 검사하며 새 후보와 대조한다. 작업 메모·선택 입력·과거 제출을 다시 열 수 있게 보관한다. [Candidate와 기준 스냅샷](../real2sim_builder/src/real2sim_builder/candidate.py#L122) · [메모 저장](../real2sim_builder/src/real2sim_builder/automation.py#L740) |
| `workspace/work/inputs/` | `scene.json`은 시작 작업안, `context.json`은 캡처 선택·메모·환경 문맥, `library.json`은 이용 가능 자산 목록이다. 내부 `scenes/experiment/`는 실험에 쓰이는 작은 Project 구조다. | Agent가 정해진 근거만 읽고 같은 구조의 도구로 실험할 수 있다. 그래서 실제 Project 아래에 또 `scenes/…/input/…`이 나타난다. 독립 평가 캡처는 작업 입력에서 분리한다. [입력 동결](../real2sim_builder/src/real2sim_builder/workspace_inputs.py#L164) · [실험 Project 구성](../real2sim_builder/src/real2sim_builder/workspace_inputs.py#L322) |
| `workspace/validations/`·`fitting/`·`evidence/` | 제출별 공식 렌더·비교, 선택 체크포인트, 최종 이미지와 HTML. `work/experiments/`에는 Agent가 시도한 별도 렌더와 실험 파일이 있다. | 도중 실패·재개에서 근거를 유지하고 편집 후보와 정합 점수를 연결한다. HTML은 이미지의 위치를 링크하므로 HTML 한 파일만 옮기면 이미지가 끊길 수 있다. [재개](../real2sim_builder/src/real2sim_builder/agent_workspace.py#L494) · [체크포인트](../real2sim_builder/src/real2sim_builder/visual_evidence.py#L26) · [HTML](../real2sim_builder/src/real2sim_builder/visual_evidence.py#L240) |
| `exports/<Revision>/`·`configuration/` | 해당 버전의 엔진 파일, 자산, 캘리브레이션, Pose/Physics 설정. `scene.json`은 실행 계약이고 `authored_scene.json`은 제작 모델을 보존한다. | Package는 필요한 자산을 복사해 배포 범위를 닫고 SHA를 고정한다. Scene과 실행 설정이 동일 Revision을 가리키는지 대조한다. [발행](../real2sim_builder/src/real2sim_builder/export.py#L454) · [등록](../real2sim_builder/src/real2sim_builder/registration.py#L95) |

`scene.xml`은 전체 MuJoCo 모델을 로드하는 진입점이다. `scene_base.xml`에 고정 환경·카메라·조명·로봇이 들어가며, Recipe에서 선택하는 동적 물체는 `objects/` 모듈로 고른다. Isaac은 `scene.usda`와 패키지에 포함된 로봇 Articulation 및 참조 레이어를 사용한다. `manifest.json`은 파일 무결성, `camera_projection.json`은 원본 렌즈와 무왜곡 실행 격자, `effective_calibration.json`은 패키지에 고정된 유효 관절 보정을 담당한다. [MJCF 모듈 생성](../real2sim_builder/src/real2sim_builder/exporters/mjcf.py#L138) · [MuJoCo 모듈 로드](../real2sim_builder/src/real2sim_builder/native_mujoco/model.py#L170) · [Isaac 로봇 합성](../real2sim_builder/src/real2sim_builder/exporters/isaac_robot.py#L323) · [무왜곡 격자](../real2sim_builder/src/real2sim_builder/cameras.py#L188)

### 경로 끝까지 따라가기 · `refit_001/fitting/checkpoints/checkpoint_001`

아래는 실제 확인한 전체 경로다. 이 절에서 `<Candidate>`는 `workbench_runs/scenes/colorblock-pickplace/scratch/agent/refit_001`를 뜻한다.

```text
/home/hyeonhee/imitation_learnig_project/workbench_runs/scenes/colorblock-pickplace/scratch/agent/refit_001/fitting/checkpoints/checkpoint_001/files/fitting/final/previews/pair_7a0c34c66b7b443e8c98e4aa62ff13a7_pair_7a0c34c66b7b443e8c98e4aa62ff13a7_side/
```

| 경로의 조각 | 실제 역할 |
|---|---|
| `scenes/colorblock-pickplace/` | Project. 입력 `input/`, 제작 `scratch/`, 실행 `exports/`를 나눈다. |
| `scratch/agent/refit_001/` | 정밀 정합 작업 하나. `candidate.json`이 출발 Revision, 작업 범위와 시작 시점의 서명을 기록한다. |
| `fitting/checkpoints/checkpoint_001/` | 선택된 제작 결과의 보존 지점. `001`은 이 Candidate에서 발급한 체크포인트 번호다. |
| `files/` | 체크포인트에 복사된 파일을 넣는 자리. 원래 Candidate 기준 상대 경로를 유지한다. |
| `fitting/final/previews/` | 복사되기 전 원래 상대 경로. 그래서 앞의 `fitting/checkpoints/…` 안에 `fitting/final/`이 한 번 더 나온다. |
| `pair_7a0…_pair_7a0…_side/` | 재렌더링한 **한 관측, 한 카메라**의 이미지 폴더. 전체 디렉터리명이 `metrics.json`의 `images[].image_id`와 같다. |

Builder가 Candidate 끝의 `fitting/final/previews/…` 파일을 체크포인트에 복사할 때 **`Candidate/<상대 경로> → checkpoint_001/files/<같은 상대 경로>`**를 적용한다. 아래 실제 체크포인트의 `manifest.json.files`에는 275개가 기록되어 있다. 34뷰의 PNG 272개와 지표·설정·모델링 기록 세 파일이다. `scene.yaml`과 `report.json`은 `files/` 밖에 별도 저장되고 manifest의 `scene_sha256`·`report_sha256`으로 묶인다. `native/scene.xml`이나 최종 카메라 요약 시트는 이 체크포인트의 복사 목록에 없으며 Candidate의 `fitting/final/`에서 확인할 수 있다. [체크포인트 실물](../workbench_runs/scenes/colorblock-pickplace/scratch/agent/refit_001/fitting/checkpoints/checkpoint_001/) · [복사·SHA 기록 구현](../real2sim_builder/src/real2sim_builder/visual_evidence.py#L61)

```text
checkpoint_001/
├── manifest.json              # scores, signature, files, authoring_run, scene/report SHA
├── scene.yaml                 # 선택 시점의 Scene 스냅샷
├── report.json                # 선택 시점의 판정과 검토 사항
└── files/
    ├── metrics.json           # 34뷰의 지표·q·카메라 변환
    ├── reconstruction-config.yaml
    ├── modeling/results.json
    └── fitting/final/previews/<image_id>/
        ├── real.png
        ├── sim.png
        ├── side_by_side.png
        ├── overlay.png
        ├── diff.png · difference.png
        └── outline.png · silhouette_overlay.png
```

`workspace/validated.json`은 검증된 Scene·입력 서명과 `checkpoint` 경로를 잇는다. 이후 `reconstruction.json`의 `selected_checkpoint`와 Export 결과가 이 선택을 기록한다. 실제 예시에서 체크포인트의 `report.json`에는 `DRAFT_READY`와 `export_status: NOT_RUN`, Candidate 최상위 `reconstruction.json`에는 `REVIEW_PACKAGE_READY`가 남아 있다. 체크포인트가 발행보다 먼저 기록되므로, 현재 Export가 있는지는 이 과거 상태 대신 **Project의 `project.yaml` 등록과 실제 `exports/`**를 보면 된다. [검증 영수증](../workbench_runs/scenes/colorblock-pickplace/scratch/agent/refit_001/workspace/validated.json) · [선택 기록](../real2sim_builder/src/real2sim_builder/agent_workspace.py#L1076) · [그다음 자동 발행](../real2sim_builder/src/real2sim_builder/automation.py#L67)

#### Pair ID가 두 번 나오는 이유와 원본 찾기

Builder가 정하는 관측 ID는 `<source_dataset_id 또는 session_id>_<snapshot_id>_<camera>`다. 여기서는 Pair 하나가 자체 캡처 아카이브 한 건으로 들어갔고, 그 아카이브의 `dataset_id`와 사진의 `snapshot_id`가 모두 `pair_7a0c34c66b7b443e8c98e4aa62ff13a7`다. 마지막 `side`가 카메라를 구분한다. `wrist`로 끝나는 관측은 같은 Capture의 손목 뷰다. 이 긴 이름은 3단계를 연결하는 식별자다. [ID 조합](../real2sim_builder/src/real2sim_builder/capture.py#L146) · [아카이브 ID 정규화](../real2sim_builder/src/real2sim_builder/capture.py#L783) · [ID를 렌더 폴더명으로 사용](../real2sim_builder/src/real2sim_builder/validation.py#L832)

1. **비교 출력에서 원본 찾기.** `checkpoint_001/files/metrics.json`의 `images[]`에서 긴 `image_id`를 찾는다. 이 행의 `image`는 `input/captures/real_sim_20261130_01/capture_002/side.png`다. `split: train`, `resolution: [640, 480]`, `comparison_scope: full_scene`이며 `q_measured`와 `render_context`에 그 렌더의 관절·카메라·로봇 링크 변환이 들어 있다. [실제 지표](../workbench_runs/scenes/colorblock-pickplace/scratch/agent/refit_001/fitting/checkpoints/checkpoint_001/files/metrics.json) · [지표 생성](../real2sim_builder/src/real2sim_builder/validation.py#L851)
2. **Project에서 등록 근거 찾기.** `input/evidence.yaml`의 동일 ID 행에 원본 파일 경로, 캡처 매니페스트, 해시, Pair 참조가 있다. Real/Sim 당시 보던 Sim을 찾으려면 `runtime_baseline_ref`가 가리키는 `pair.json`을 따라간다. 이 Pair의 `scene_identity.revision`은 `auto_003-review-checkpoint_001`이다. [Project Evidence](../workbench_runs/scenes/colorblock-pickplace/input/evidence.yaml) · [실제 Pair](../workbench_runs/scenes/colorblock-pickplace/input/captures/real_sim_20261130_01/capture_002/pair.json)
3. **현장 원본에서 왜곡·시간·자세 확인.** `capture_002/`의 `side.png`와 `wrist.png`가 실물 원본이다. `state.json`에는 장치·관절·시각, `metadata.json`에는 파일 SHA와 품질 경고, `capture_manifest.yaml`에는 센서·로봇·캡처 스키마가 있다. `real_rectified_side.png`·`real_rectified_wrist.png`는 당시 무왜곡 격자로 만든 파생 RGB, `sim_side.png`·`sim_wrist.png`는 **촬영할 당시의** 기준 Sim이다. `pair-manifest.json`이 파생 파일을 봉인된 원본 metadata의 SHA에 연결한다. [실제 원본 폴더](../workbench_runs/scenes/colorblock-pickplace/input/captures/real_sim_20261130_01/capture_002/) · [Pair 게시](../robot_learning_workbench/src/robot_learning_workbench/robot/pairs.py#L9)

#### 한 관측 폴더 안의 PNG 8개

| 파일 | 어느 경우에 열면 되는가 |
|---|---|
| `real.png` | Builder 비교에 사용한 Real RGB. 이 예시의 관측은 `capture_002/side.png`에서 읽었다. |
| `sim.png` | 이 검토안으로 렌더한 Sim RGB. 원본 Pair 아래의 `sim_side.png`는 그보다 앞선 촬영 당시 Revision을 렌더한 이미지다. |
| `side_by_side.png` | 왼쪽 Real, 오른쪽 Sim. 이 사례에서는 640×480 두 장을 붙인 1280×480이다. |
| `overlay.png` | Real·Sim을 50:50으로 겹쳐 물체나 로봇의 두 윤곽이 어느 방향으로 어긋났는지 확인한다. |
| `diff.png` · `difference.png` | RGB 채널별 절대 차이 그림. 이 폴더의 두 파일은 같은 바이트다. 밝은 영역에는 위치 차이뿐 아니라 색과 조명 차이도 들어간다. |
| `outline.png` · `silhouette_overlay.png` | Real 위에 Sim에서 보이는 물체와 로봇 윤곽을 표시한다. 이 예시의 두 이름은 같은 바이트다. Real 마스크가 없으면 이 그림만으로 물체 실루엣 IoU를 알 수 없다. |

같은 관측 이름의 폴더가 `refit_001` 안에서 **16곳** 발견됐다. 이 중 공식 `comparison/`, `fitting/final/`, `checkpoint_001/files/fitting/final/` 세 위치에는 같은 PNG 8개가 들어 있으며 각각 SHA가 일치했다. 정량 지표는 동일한 ID의 `metrics.json` 행에서 읽는다. 예를 들어 이 **한 장**의 RGB `mae`는 0.17478에서 0.15050, `edge_iou`는 0.05279에서 0.06313으로 바뀌었다. 둘 다 정규화 영상 지표다. 검토 전체의 기하 오차는 아래 `selection.json`의 px 수치를 본다. [이 관측의 이미지 폴더](../workbench_runs/scenes/colorblock-pickplace/scratch/agent/refit_001/fitting/checkpoints/checkpoint_001/files/fitting/final/previews/pair_7a0c34c66b7b443e8c98e4aa62ff13a7_pair_7a0c34c66b7b443e8c98e4aa62ff13a7_side/) · [RGB 비교식](../real2sim_builder/src/real2sim_builder/validation.py#L49) · [Sim 윤곽 생성](../real2sim_builder/src/real2sim_builder/validation.py#L75)

#### 같은 관측이 다른 위치에도 있는 이유

| `<Candidate>` 아래 위치 | 생성 주체·시점 | 읽을 파일 |
|---|---|---|
| `workspace/work/inputs/scenes/experiment/input/captures/…` | Builder가 Agent에게 노출할 입력을 SHA 검증 후 동결한다. 안쪽 `project.yaml`·`working/`·`input/evidence.yaml`까지 있는 이유는 Agent 실험도 Project를 읽는 도구를 재사용하기 때문이다. | 동결된 원본, `inputs/context.json`, `inputs/scene.json`, `inputs/library.json`. |
| `workspace/work/preview/scenes/experiment/…` | 첫 Preview에서 동결 입력을 작업용으로 한 번 복제한다. 변경 가능한 실험 Project다. | Preview가 읽는 입력과 작업 설정. |
| `workspace/work/experiments/balanced_lit/previews/<image_id>/` | Agent가 검토 전에 실행한 이름 있는 실험. 실제 `balanced_lit` 결과는 정합용 6쌍의 12뷰다. | 같은 실험의 `scene.json`·`result.json`·`metrics.json`·`native/scene.xml`와 비교 PNG. |
| `workspace/attempts/attempt_001/`, `attempt_002/` | Codex 호출별로 기록한다. Builder가 제출을 채택한 횟수는 `workspace/validations/`에서 확인한다. | 실제 예의 `prompt.txt`, `answer.txt`, `codex.log`, `events.json`, `runtime.json`, `submission.json`. |
| `workspace/validations/review_001/` | 첫 Builder 제출 검토. 실제 저장 결과는 `REVISE_AND_RETRY`이며 `red_block`의 보호된 형상/프레임 변경이 이유 중 하나였다. | `submission.json`, `feedback.json`. 이 검토에는 `comparison/`가 없었다. |
| `workspace/validations/review_002/baseline/previews/<image_id>/` | 채택 판정을 위해 종전 Scene을 같은 관측으로 재렌더한다. | `baseline/metrics.json`와 영상. |
| `workspace/validations/review_002/comparison/previews/<image_id>/` | 수정안을 같은 관측에서 렌더한 공식 비교. 이 비교의 34뷰는 정합용 6쌍과 별도 비교용 11쌍이다. | `comparison/metrics.json`, `selection.json`, `visual_review.json`, 카메라 요약 시트. |
| `fitting/final/previews/<image_id>/` | 현재 게시된 Candidate의 최종 비교 경로. `_publish_review()`가 선택된 비교 폴더를 이 위치에 복사한다. | 개별 PNG와 `fitting/final/metrics.json`, `native/scene.xml`, Side/Wrist 요약 시트. |
| `fitting/checkpoints/checkpoint_001/files/fitting/final/previews/<image_id>/` | 선택 시점의 비교 PNG를 옛 상태로 보존한다. 뒤에 새 결과를 게시하더라도 어느 결과를 선택했는지 근거가 남는다. | 8개 PNG, 체크포인트 루트의 `manifest.json`. |
| `evidence/index.html` | 보존한 검토·최종 비교를 사람에게 보여 주는 페이지. 실제 `refit_001` HTML은 `workspace/validations/`와 `fitting/final/`을 링크한다. | `FINAL_SUMMARY`, `03_iteration_001`, 개별 뷰 상세, 카메라 시트. |

[동결 복사](../real2sim_builder/src/real2sim_builder/workspace_inputs.py#L185) · [Agent 실험 생성](../real2sim_builder/src/real2sim_builder/agent_workspace.py#L39) · [Builder 검토 폴더](../real2sim_builder/src/real2sim_builder/agent_workspace.py#L633) · [기존안 동일 근거 재평가](../real2sim_builder/src/real2sim_builder/agent_workspace.py#L783) · [최종 비교 게시](../real2sim_builder/src/real2sim_builder/agent_workspace.py#L986) · [실제 제작 기록](../workbench_runs/scenes/colorblock-pickplace/scratch/agent/refit_001/evidence/index.html)

실제로 Codex는 **2회 호출**됐고 첫 Builder 검토는 수정 요청으로 끝났다. 두 번째에서 처음으로 비교 이미지와 판정이 나왔으므로 HTML의 **배치·정합 반복은 1회**, 선택 번호는 **`checkpoint_001`**이다. `review_002/selection.json`의 균등 평균 기하 오차는 **9.77 → 7.68 px**, 최대 그룹 오차는 **17.84 → 13.47 px**, 판정은 `IMPROVED`다. 이 값은 해당 검토의 비교 근거에 한정된다. 별도 비교 11쌍에는 `validation` 표기가 붙지만, 독립 평가로 완전히 제외해 둔 Capture와 용도가 다르다. [실제 selection.json](../workbench_runs/scenes/colorblock-pickplace/scratch/agent/refit_001/workspace/validations/review_002/selection.json) · [세트 분리](../real2sim_builder/src/real2sim_builder/automation.py#L716) · [HTML 타임라인 번호](../real2sim_builder/src/real2sim_builder/visual_evidence.py#L294)

### 원본 Capture와 렌더 세션의 실제 끝 경로

```text
scenes/colorblock-pickplace/input/captures/
├── session_20261130_05/
│   └── capture_001/
│       ├── COMPLETE
│       ├── capture_manifest.yaml · metadata.json · state.json
│       ├── side.png · wrist.png
│       └── model/meshes/base_so101_v2.stl
└── real_sim_20261130_01/
    └── capture_002/
        ├── COMPLETE
        ├── capture_manifest.yaml · metadata.json · state.json
        ├── side.png · wrist.png
        ├── model/urdf/so101_isaaclab.urdf
        ├── pair.json · pair-manifest.json
        ├── real_rectified_side.png · real_rectified_wrist.png
        └── sim_side.png · sim_wrist.png
```

`COMPLETE`는 스냅샷 쓰기 작업의 완료 표시다. `model/`의 파일은 당시 캡처가 참조한 로봇/엔진 자산과 연결된다. 이 표시와 `metadata.json`, `capture_manifest.yaml`은 서로 다른 목적이며, 동일 번호의 `capture_001`도 상위 세션이 다르면 다른 원본이다. [일반 캡처 파일 목록](../workbench_runs/scenes/colorblock-pickplace/input/captures/session_20261130_05/capture_001/) · [캡처 완료 기록](../robot_learning_workbench/src/robot_learning_workbench/robot/snapshots.py#L347)

```text
capture/session_20261130_05.yaml
capture/session_20261130_05/
├── session-report.json
└── teleoperation/
    ├── run.json
    └── segments/00000000-control-1/
        ├── data.hdf5
        └── segment.json.gz

real_sim/real_sim_20261130_01.yaml
real_sim/real_sim_20261130_01/
├── session-report.json
└── renderer/
    ├── config.json · ready.json · stdout.log · stop
    ├── latest.json · capture.json · live-result.json
    ├── live/0/side.png · live/0/wrist.png
    ├── live/1/side.png · live/1/wrist.png
    ├── captures/
    └── runtime/
```

**두 위치를 구분하는 법.** `capture/<세션>/session-report.json`과 `real_sim/<세션>/session-report.json`은 연결·관절 제어·캡처의 세션 리포트다. 보관된 Project 촬영 원본은 `scenes/<Project>/input/captures/…`에서 열린다. 제어 기록이 있을 때 `teleoperation/segments/…/data.hdf5`는 제어 횟수·명령의 시계열이다. 카메라 한 컷마다 하나 생기는 파일과는 다른 저장 단위다. [촬영 세션 리포트](../workbench_runs/capture/session_20261130_05/session-report.json) · [Real/Sim 세션 리포트](../workbench_runs/real_sim/real_sim_20261130_01/session-report.json)

**`renderer/` 내부.** `config.json`은 렌더 프로세스 요청, `ready.json`은 초기화 완료와 Scene identity, `latest.json`은 실시간 렌더 요청, `capture.json`은 봉인 캡처용 요청, `live-result.json`은 결과 슬롯 위치와 세대 번호를 담는다. 이 실제 옛 세션의 `live/{0,1}/`에는 PNG가 남았다. 현재 코드는 live 슬롯에 PPM을 쓰고 캡처용 `captures/<요청 ID>/`에는 SHA가 고정되는 PNG를 쓴다. 빈 `captures/`가 있어도 게시된 Pair 유무는 Project의 원본 폴더에서 따로 확인할 수 있다. [렌더 워커 초기화](../robot_learning_workbench/src/robot_learning_workbench/robot/render_worker.py#L9) · [live와 frozen 영상 저장](../robot_learning_workbench/src/robot_learning_workbench/robot/render_worker.py#L67)

**제외 기록.** `_removed_captures/<작업 ID>/receipt.yaml`에는 원래 경로와 작업 기록이 남는다. 보관 방식으로 처리한 배치에는 `input/captures/…`가 그 아래에 재현된다. 실제 `_removed_captures/9f93ff9662fd4f89bf6d4a0a2da1b797/`에는 receipt만 남아 있고, `_removed_captures/e229504fa439441ca81897b8a1e7e786/`에는 receipt와 별도 `input/`이 있다. [제외 처리 코드](../real2sim_builder/src/real2sim_builder/capture_archive.py#L282)
### 현재 이름과 연결 관계

| 확인한 기록 | 연결되는 Revision 또는 역할 |
|---|---|
| `auto_003`, `refit_001` | 제작 Candidate 2개다. `refit_001/candidate.json`에 기록된 역사적 출발 Revision은 `auto_003-review-checkpoint_001`이다. 조사 시 그 이름의 디렉터리는 활성 `exports/` 목록에 없었다. |
| `refit_001-fingertip-contact-review`, `refit_001-cup-ids` | `project.yaml`에 실제 등록된 두 실행 Revision이다. 둘 다 MuJoCo/Isaac 프로필을 선언한다. |
| `source/red_to_cup_1_10`, `source/red_to_cup_1_20ep`, `annotation/red_to_cup`, `datagen/red_to_cup_50`, `evaluation/train_002_act_cup_1` | 각 `run.json`이 `refit_001-cup-ids`를 기록한다. |
| `source/red_to_far_10` | `run.json`은 `refit_001-fingertip-contact-review`를 기록한다. 따라서 이 발행본에도 현재 디스크의 기록 참조가 있다. |

같은 Scene 이름 아래 있어도 **기존 시연을 재생할 때는 기록된 Scene identity**를 사용한다. 최근 Revision으로 자동 교체하면 당시 배치나 자산을 달리 적용할 수 있다. 한편 옛 위치에서 같은 바이트로 이관된 패키지는 등록표의 `previous_path`와 manifest SHA가 일치하면 새 위치로 찾아갈 수 있다. [입력 Dataset의 Scene 바인딩](../robot_learning_workbench/src/robot_learning_workbench/ui/pipeline_inputs.py#L21) · [이관된 Revision 찾기](../real2sim_builder/src/real2sim_builder/files.py#L79)

## 3. 장치, Rig, 공용 물체의 안쪽 구조

| 실제 경로 | 파일 그룹이 맡는 역할 |
|---|---|
| `devices/.active_configuration.json` → `devices/so-101-device/capture.yaml` | 마지막 활성 구성을 찾거나 Project가 연결한 장치를 연다. `capture.yaml`은 장치·모델·카메라·보정 경로를 묶는 진입점이다. [장치 등록 및 복원](../robot_learning_workbench/src/robot_learning_workbench/robot/registration.py#L152) |
| `devices/so-101-device/{leader,follower,cameras}.json` · `calibration/<role>/` · `precision/` | 장치 역할과 SDK 보정, Precision 관측·명령 변환의 입력. `effective_calibration.json`은 Precision으로 읽은 뒤 적용하는 별도의 Sim-Real 프로필이다. [장치·관절 바인딩](../robot_learning_workbench/src/robot_learning_workbench/robot/configuration.py#L72) · [장치 보정 선택](../robot_learning_workbench/src/robot_learning_workbench/robot/effective_profile.py#L42) |
| `robot_rigs/so101_wrist_cam/rig.yaml` · `*.urdf` · `*.xml` · `isaac/` · `assembly/` · `fingertip_pads/` · `source/` · `urdf_meshes/` | Rig 진입점과 설명, URDF/MJCF, Isaac Articulation, 카메라 어셈블리, 그리퍼 패드, 원본 모델과 시각·충돌 메쉬. Rig 선택 결과는 Project에 저장한다. [Rig 목록](../robot_learning_workbench/src/robot_learning_workbench/scene_preparation.py#L32) · [Rig 로드](../real2sim_builder/src/real2sim_builder/evidence.py#L497) |
| `object_assets/<Asset ID>/vNNN/manifest.json` · `usd/` · 시각·충돌 메쉬 | 여러 Scene에서 사용할 한 버전의 자산 패키지. 예를 들어 `red_block/v003`은 등록 매니페스트와 USDA, `visual_*.obj`, `collision_*.obj`를 갖는다. 같은 Asset의 다른 버전과 Scene 안의 Instance ID로 추적한다. [자산 등록](../real2sim_builder/src/real2sim_builder/object_assets.py#L281) · [자산 검증](../real2sim_builder/src/real2sim_builder/object_assets.py#L368) |
| `object_assets/.versions/<Asset ID>.json` · `.register.lock` | 이미 발급된 버전에 대한 기록과 동시 등록 보호. 활성 버전 폴더의 이름만 세어 다음 번호를 정하면 지운 번호를 다시 쓸 수 있다. [등록 잠금](../real2sim_builder/src/real2sim_builder/object_assets.py#L43) · [발급 이력](../real2sim_builder/src/real2sim_builder/object_assets.py#L248) |

조사한 활성 공용 자산은 9개다. `blue_block`·`printed_cup`·`red_block`은 `v001~v003`, `green_block`은 `v001~v002`, `desk`·`foam_roller`는 `v002`, `bordered_paper`·`marked_paper`·`side_panel`은 `v001`이 디스크에 있었다. 버전 폴더에 존재하는 것과 개별 메시의 시각·충돌 검증 상태는 별개의 정보다. [활성 자산 목록 구현](../real2sim_builder/src/real2sim_builder/object_assets.py#L404)

### 장치 파일부터 Rig와 발행 패키지까지

```text
devices/
├── .active_configuration.json
└── so-101-device/
    ├── capture.yaml
    ├── leader.json · follower.json · cameras.json
    ├── calibration/leader/so101_leader.json
    ├── calibration/follower/my_follower_arm.json
    ├── precision/leader.json · precision/follower.json
    ├── precision/source-model.urdf.source
    └── effective_calibration.json

robot_rigs/so101_wrist_cam/
├── rig.yaml
├── so101_wrist_cam.urdf · so101_wrist_cam.fingertips.urdf · so101_wrist_cam.xml
├── source/assets/so101-isaaclab/urdf/so101_isaaclab.urdf
├── source/assets/so101-isaaclab/meshes/moving_jaw_so101_v1.stl
├── urdf_meshes/visual_0.obj · urdf_meshes/visual_0.mtl
├── assembly/manifest.json · assembly/visual_0.obj · assembly/collision_0.obj
├── assembly/texture_131666a43ac60600.png
├── fingertip_pads/binding.json · fingertip_pads/gripper_fingertip_pad_contact.obj
└── isaac/binding.json · isaac/so101_wrist_cam.usdc

object_assets/
├── .versions/red_block.json
├── .register.lock
└── red_block/v003/
    ├── manifest.json
    ├── usd/red_block_pigment_refit.usda
    ├── visual_0.obj
    └── collision_0.obj
```

| 확인하고 싶은 것 | 따라갈 마지막 파일 |
|---|---|
| 현재 앱이 장치를 어떻게 고르는가 | Project의 `project.yaml.device_configuration` 또는 `devices/.active_configuration.json` → 장치의 `capture.yaml` → `inputs`가 가리키는 장치·카메라·보정 파일. `follower.json`과 `precision/follower.json`은 각각 장치 프로필과 엔코더→model rad 보정 파일이다. |
| 픽셀 격자와 관절 P2를 누가 보존하는가 | 장치 폴더의 `effective_calibration.json`은 공용 원본이고, 발행본 안의 같은 이름은 그 Revision에 고정된 사본이다. `camera_projection.json`은 패키지의 원본 렌즈 및 무왜곡 비교 격자를 확인하는 파일이다. |
| 로봇의 제작 원본과 실행 모델은 어떤 관계인가 | `rig.yaml`의 원본·실행 URDF 및 장착 자산 정의 → `source/assets/…/urdf/so101_isaaclab.urdf`와 원본 STL → 리그의 선택 URDF와 참조 OBJ/MTL → 발행본 `assets/` 및 엔진 바인딩. 카메라 어셈블리와 손끝 패드는 각자의 manifest 또는 binding과 메쉬를 갖는다. |
| 물체 이름과 모델 버전이 어떻게 이어지는가 | Scene `authored_scene.json`의 object instance → object asset ID와 버전·출처 기록 → Library의 `v003/manifest.json`에 고정한 시각·충돌 파일 → 발행본 `scene.json.objects`와 패키지 내부 자산. `red_block/v003`의 `visual_0.obj`와 `collision_0.obj`는 둘 다 메쉬지만 쓰이는 곳이 다르다. |

[장치 입력 파일](../workbench_runs/devices/so-101-device/capture.yaml) · [Rig 매니페스트](../workbench_runs/robot_rigs/so101_wrist_cam/rig.yaml) · [Library 버전 매니페스트](../workbench_runs/object_assets/red_block/v003/manifest.json) · [출력 자산 참조 복사](../real2sim_builder/src/real2sim_builder/export.py#L94) · [등록 모듈](../real2sim_builder/src/real2sim_builder/exporters/mjcf.py#L138)

### 발행본 `refit_001-cup-ids` 안에서 열 파일

| 파일 | 실제 쓰임 |
|---|---|
| `scene.json` · `manifest.json` | 앞 파일은 실행 스키마와 프레임·물체·로봇·엔진을 담고, 뒤 파일은 패키지의 파일 경로와 SHA를 담는다. 실행 로더의 출발점이다. |
| `authored_scene.json` · `scene_memo.txt` | 제작 기준 Scene과 메모를 발행 시점 값으로 보존한다. Refit이나 사람이 원래 구성의 출처를 찾을 때 본다. |
| `provenance.json` · `evidence/` | 출발 Candidate, 변환·재발행 이력, 근거와 해시. 이 Revision의 `candidate` 값은 `refit_001`이다. |
| `execution_profiles.json` → Project의 `configuration/native-87dceb…-mujoco-pose.json` 등 | 발행본이 가진 준비된 설정을 등록 시 Project의 모드별 설정 파일로 저장한다. 같은 manifest SHA에 서로 다른 `pose`와 `physics` 설정이 있다. |
| `scene.xml` → `scene_base.xml`과 `objects/{red_block,green_block,blue_block}.xml` | MuJoCo 전체·모듈 진입 경로. 이름이 맞는 오브젝트 모듈과 메쉬는 Manifest에 고정된다. |
| `scene.usda` → `assets/`의 USD 레이어와 로봇 Articulation | Isaac용 시작 레이어. 실제 로봇 asset의 경로는 `scene.json.robot.bindings.isaac.asset_path`로 좁힐 수 있다. |

[실제 발행본](../workbench_runs/scenes/colorblock-pickplace/exports/refit_001-cup-ids/) · [이 Revision의 출처](../workbench_runs/scenes/colorblock-pickplace/exports/refit_001-cup-ids/provenance.json) · [설정 경로 생성](../real2sim_builder/src/real2sim_builder/registration.py#L110)
## 4. Recipe, 워커 기록, 에피소드의 안쪽 구조

### 서로 다른 세 층의 기록

| 열어 볼 파일 | 사람이 읽는 용도 | 실제 작업 시 쓰이는 정보 |
|---|---|---|
| `scripts/<stage>/<name>.yaml` 또는 세션 출력 옆의 `<session>.yaml` | 무엇을 어떤 엔진·Scene·옵션으로 실행했는지 | Prepare가 읽는 입력. Project를 지정했다면 명시한 Revision과 설정을 찾아 고정한다. [Recipe Prepare](../robot_learning_workbench/src/robot_learning_workbench/recipe.py#L433) |
| `<출력의 부모>/.workbench-runs/<run-id>/run.json` · `worker_request.json` · `events.jsonl` · `stdout.log` · `preview/` | 시작 실패, 요청, 진행률, 오류, 기록 완료, 렌더 미리보기 확인 | Worker와 UI 사이의 실행 상태. 영상 프리뷰는 번갈아 쓰는 PPM 슬롯, ACK와 생명주기는 이벤트로 전달한다. 출력 예약 `.workbench-output-*.lock/.json`과 요청 claim은 동시 실행과 재개 제어에 쓰인다. [실행 요청과 예약](../robot_learning_workbench/src/robot_learning_workbench/run.py#L104) · [워커 시작](../robot_learning_workbench/src/robot_learning_workbench/run.py#L145) · [이벤트 저장](../robot_learning_workbench/src/robot_learning_workbench/ipc.py#L108) · [프리뷰 슬롯](../robot_learning_workbench/src/robot_learning_workbench/preview.py#L15) |
| `<실제 출력>/run.json` · `provenance.json.gz` · `attempts/` · `segments/` | 어떤 데이터로 만들었고 무엇이 저장됐는지 확인 | Native Dataset 인덱스다. 성공 에피소드는 발행된 segment를 기준으로 읽고, attempts는 실패·취소 등 번호가 부여된 시도의 이력을 보여 준다. `.claims/`, `.staging/`, `.writer.lock`도 쓰기·복구 계약에 관여한다. [Native 데이터 열기](../robot_learning_workbench/src/robot_learning_workbench/data/native.py#L95) · [Native Run](../robot_learning_workbench/src/robot_learning_workbench/data/native.py#L236) · [발행되는 segment](../robot_learning_workbench/src/robot_learning_workbench/data/native.py#L344) |

특히 **`run.json`이라는 파일명이 세 군데서 겹친다.** Agent Candidate의 `workspace/run.json`은 제작·재개, `.workbench-runs/…/run.json`은 워커 상태, 데이터 폴더의 `run.json`은 에피소드 데이터 인덱스다. 경로를 함께 기록하면 오류를 분석할 때 다른 파일을 여는 일을 피할 수 있다. [Builder 작업 기록](../real2sim_builder/src/real2sim_builder/agent_workspace.py#L381) · [Worker 상태](../robot_learning_workbench/src/robot_learning_workbench/run.py#L270) · [데이터 인덱스](../robot_learning_workbench/src/robot_learning_workbench/data/native.py#L95)

```text
source/red_to_cup_1_10/                 # annotation/, datagen/, evaluation/도 Native 골격 공유
├── run.json · provenance.json.gz · index.html
├── attempts/<시도 번호>.json · .claims/ · .writer.lock
└── segments/00000000-source-1/
    ├── segment.json.gz
    ├── data.hdf5                        # 상태·명령·장면 Pose·타임스탬프·이벤트
    └── media/demo_0/{side,wrist}.mp4    # 카메라 기록

dataset/red_to_cup_50_lerobot/
├── meta/{info.json,stats.json,tasks.parquet,episodes/}
├── data/chunk-000/
├── videos/{observation.images.side,observation.images.wrist}/
└── workbench.json · workbench-publication.json

policy/train_002/
├── training-result.json
└── checkpoints/
    ├── 010000/ · 020000/ · 030000/ · 040000/ · last
    └── 040000/
        ├── pretrained_model/
        │   └── config.json · model.safetensors · 전처리/후처리 설정 · train_config.json
        ├── training_state/              # 학습 재개 상태
        └── workbench-checkpoint.json    # step, 설정·Dataset·파일 출처 고정
```

Native `data.hdf5`와 영상은 에피소드에서 함께 읽는다. 기본 정책 좌표는 6축 절대 model rad다. LeRobot 변환은 HDF5의 `joint_targets`를 `action`으로 옮긴다. 이름이 비슷한 HDF5의 `actions`에는 별도 EEF 증분 표현이 저장된다. 선택·split JSON은 메가바이트 단위 영상을 줄여 놓은 독립 Dataset이 아니라 기존 자료를 가리키는 정의일 수 있다. [프레임 기록](../robot_learning_workbench/src/robot_learning_workbench/data/recording.py#L25) · [Curation Revision 로드](../robot_learning_workbench/src/robot_learning_workbench/data/curation.py#L104) · [LeRobot 발행](../robot_learning_workbench/src/robot_learning_workbench/data/lerobot.py#L237) · [체크포인트 출처](../robot_learning_workbench/src/robot_learning_workbench/learning/experiment.py#L121)

### 실제 Source 실행에서 `acks/`와 `media/demo_0/`까지

아래 두 경로는 실제로 존재하는 예시다. 첫 번째 워커는 `demo-b633eb88`로 실행하려던 시도이며 저장된 status는 `failed`다. 두 번째 경로는 별도의 정상 저장 `red_to_cup_1_10` 데이터다. 둘이 같은 실행인지 확인하려면 `worker_request.json.request.output_path`부터 대조한다.

```text
source/.workbench-runs/374eb34eae944a8f96e1c1422312d3fd/
├── run.json · worker_request.json · worker.claim
├── recipe.yaml · task_modules.yaml · prepared.json
├── spawn.json · stdout.log · result.json
├── events.jsonl · events.idx
├── commands/<command-id>.json  # 사용자 명령이 들어오면 생성
└── acks/<command-id>.json      # 적용·거부 결과가 있으면 생성

source/red_to_cup_1_10/
├── run.json · provenance.json.gz
├── attempts/00000001.json · .claims/source-1.json
└── segments/00000000-source-1/
    ├── segment.json.gz
    ├── data.hdf5
    └── media/demo_0/side.mp4 · media/demo_0/wrist.mp4
```

| 경로 끝 파일 | 읽는 법 |
|---|---|
| `.workbench-runs/requests/<요청 SHA>.json`와 `<출력의 부모>/.workbench-output-<출력 SHA>.json`·`.lock` | 같은 요청이 가리키는 Run과 동일 출력 예약을 찾을 때 본다. 오류 메시지는 워커의 `run.json.error`와 `stdout.log`로 이어진다. |
| `worker_request.json` · `prepared.json` · `recipe.yaml` | 처음 받은 요청, 준비한 실행 내용, 워커가 고정한 Recipe. UI에서 나중에 편집한 YAML과 비교할 때 사용한다. |
| `events.jsonl` · `events.idx` · `commands/` · `acks/` | 시간순 워커 이벤트, 해당 로그의 바이트 오프셋, 명령 원문과 승인 결과. `events.idx`는 바이너리 인덱스이고 진행 내용은 JSONL에 있다. |
| `spawn.json` · `stdout.log` · `result.json` | 프로세스 기동 정보, 워커 로그, 완료/실패 시의 결과와 출력 참조. 실행 결과가 저장되기 전에 실패한 경우엔 값이 없거나 일부만 남을 수 있다. |
| Native `run.json` · `attempts/00000001.json` · `.claims/source-1.json` | 최종 데이터셋 식별·실행 조건, 개별 시도 결과, 저장 예약. 시도 번호와 세그먼트·episode 키를 따로 기록한다. |
| `segments/00000000-source-1/segment.json.gz`의 `episodes.demo_0` | 이 저장 세그먼트의 첫 에피소드. 디스크의 예시는 **357프레임**을 기록하며 `side`와 `wrist` 미디어가 연결돼 있다. `00000000`은 세그먼트 순서, `source-1`은 시도 키, `demo_0`는 세그먼트의 에피소드 이름이다. |

[실제 실패 워커](../workbench_runs/source/.workbench-runs/374eb34eae944a8f96e1c1422312d3fd/) · [실제 저장 세그먼트](../workbench_runs/source/red_to_cup_1_10/segments/00000000-source-1/) · [워커 요청과 출력 예약](../robot_learning_workbench/src/robot_learning_workbench/run.py#L145) · [이벤트와 인덱스 쓰기](../robot_learning_workbench/src/robot_learning_workbench/ipc.py#L108) · [명령 저장](../robot_learning_workbench/src/robot_learning_workbench/ipc.py#L202) · [세그먼트 읽기](../robot_learning_workbench/src/robot_learning_workbench/data/native.py#L95)

### Annotation에서 Eval까지 실제 저장 끝 경로

| 단계 | 확인한 파일과 다음 연결 |
|---|---|
| Recipe와 Train JSON | `scripts/annotation/red_to_cup_1_10_annotation.yaml` → 입력 Dataset, 선택한 Scene, 저장 위치. `scripts/datagen/red_to_cup_50_datagen.yaml` → 생성 대상과 조건. `scripts/train/red_to_cup_50_act_workers4.yaml`의 `inputs.training_config`는 옆의 `red_to_cup_50_act_workers4.json`, `output.directory`는 `policy/train_002`다. `scripts/train/lerobot_defaults/` 안의 `pi0.json`·`pi05.json`·`groot.json` 등은 모델별 설정 예시다. |
| Annotation | `annotation/red_to_cup/segments/00000000-annotation-0/data.hdf5` → 같은 폴더의 `segment.json.gz`와 `media/demo_0/{side,wrist}.mp4`. 상위 `run.json` 및 `provenance.json.gz`로 원본과 실행 조건을 확인한다. |
| Datagen | `datagen/red_to_cup_50/segments/00000000-datagen-1/data.hdf5` → `segment.json.gz`와 `media/demo_0/{side,wrist}.mp4`. `attempts/…json`은 생성이 성공해 발행됐는지, 실패·취소됐는지 확인하는 파일이다. |
| Curation | `curation/datagen/red_to_cup_1_generated/cup_1_split_r001.json`의 `source.path`는 `datagen/red_to_cup_1_generated`로 간다. 실제 `splits`는 train 2건, val 1건이며 선택 ID로 원본을 찾는다. `curation/source/demo_test/test1_r001/train.json`과 `val.json`은 또 다른 Curation 산출물이다. |
| LeRobot Dataset | `dataset/red_to_cup_50_lerobot/data/chunk-000/file-000.parquet`가 프레임 자료, `meta/episodes/chunk-000/file-000.parquet`가 에피소드 인덱스다. `videos/observation.images.side/chunk-000/file-000.mp4` 및 Wrist 대응 경로가 영상이다. `meta/{info.json,stats.json,tasks.parquet}`는 데이터 기능·통계·태스크, `workbench.json.source_locations`는 원본 `datagen/red_to_cup_50`를 가리킨다. |
| 학습 체크포인트 | `policy/train_002/checkpoints/040000/workbench-checkpoint.json`이 step 40000과 `dataset/red_to_cup_50_lerobot` identity를 고정한다. 예측은 `pretrained_model/model.safetensors`·`config.json`과 전처리/후처리 설정을 읽는다. 학습 재개는 `training_state/{optimizer_state.safetensors,rng_state.safetensors,training_step.json}`도 사용한다. 이 훈련의 `last`는 `040000`으로 가는 링크다. |
| 평가 | `scripts/simulation_evaluation/train_002_act_cup_1.yaml`에서 `refit_001-cup-ids`와 `policy/train_002/checkpoints/040000`을 고른다. 집계는 `evaluation/train_002_act_cup_1/evaluation-summary.json`, 개별 결과는 `attempts/00000001.json` 및 해당 `segments/…/segment.json.gz`를 본다. 세그먼트에서 `media/demo_0/side.mp4`·`wrist.mp4`와 `data.hdf5`로 내려간다. |

[실제 Train YAML](../workbench_runs/scripts/train/red_to_cup_50_act_workers4.yaml) · [실제 split](../workbench_runs/curation/datagen/red_to_cup_1_generated/cup_1_split_r001.json) · [LeRobot 원본 출처](../workbench_runs/dataset/red_to_cup_50_lerobot/workbench.json) · [실제 체크포인트 매니페스트](../workbench_runs/policy/train_002/checkpoints/040000/workbench-checkpoint.json) · [실제 평가 집계](../workbench_runs/evaluation/train_002_act_cup_1/evaluation-summary.json)
## 5. 용량과 정리 기준

- **공간의 큰 항목.** `diagnostics/` 약 4.3 GiB, 두 Candidate의 `scratch/` 합계 약 2.4 GiB, `policy/` 약 2.4 GiB가 주요 점유 영역이다. 실제 발행된 두 `exports/`는 합계 약 195 MiB다. 따라서 Scene 폴더를 정리하는 판단은 실행 패키지와 제작 자료에서 각각 다르다.
- **보존 범위는 필요한 기능으로 판단한다.** 실행에 쓰는 Revision·엔진 설정·장치 파일은 실행의 출처다. 같은 Candidate에서 이어서 제작하거나 예전 정합을 재현하려면 `workspace/`와 `fitting/`도 필요하다. 제작 HTML을 유지할 때는 HTML이 링크하는 비교 이미지도 함께 보존한다. [재개와 복구](../real2sim_builder/src/real2sim_builder/agent_workspace.py#L494) · [갤러리 링크 생성](../real2sim_builder/src/real2sim_builder/visual_evidence.py#L211)
- **묶음 단위로 읽는 데이터.** Native 에피소드, 그 에피소드를 가리키는 Curation Revision, LeRobot 학습 데이터와 체크포인트는 보존 목적이 다르다. 시도가 많다고 전부 저장 에피소드인 것은 아니다. 완료 개수는 Native 카탈로그에서 확인한다. [카탈로그 Reader](../robot_learning_workbench/src/robot_learning_workbench/data/native.py#L95) · [Curation 평가 집계](../robot_learning_workbench/src/robot_learning_workbench/data/curation.py#L241)
- **로컬 보기 단순화와 배포는 다른 작업이다.** 실행 구조는 현재 등록 경로·해시·부모 식별자로 이어진다. 폴더를 통째로 평탄화하기 전에 UI에서 Project별 `입력 / 제작 기록 / Revision / 실행 결과` 진입점을 정리하면 사람이 훨씬 적은 경로를 따라가도 된다. 외부로 보낼 경우 실행 패키지의 필수 자산과 장치의 개인 설정을 별도로 검토한다. [패키지 경로 검증](../scene_contract/src/scene_contract/package.py#L23) · [별도 배포 정리](release-cleanup-audit.md)
- **루트 `materials/` 처리.** 실제 폴더는 `materials/textures/texture_237a7eb0cbc26c0e.png` 한 장(517,815 B)이었다. 활성 Scene·Rig·공용 자산의 텍스트 및 모델 파일에서 이 경로·파일명 참조를 찾지 못했고 과거 진단에는 SHA가 같은 사본이 남아 있다. 이 폴더를 제거한 상태에서 두 활성 Revision의 Builder 패키지 검증과 현재 SO-101 Isaac USD 의존성 확인을 마쳤다. 두 Manifest SHA는 제거 전과 일치했다. [패키지 검증 구현](../real2sim_builder/src/real2sim_builder/export.py#L339)

## 6. 코드 파일 수보다 먼저 볼 응집도와 결합도

현재 자체 Python 구현 파일은 Builder 60개, Workbench 143개, scene_contract 11개, SimVLA 5개다. 테스트와 `reference/`·`upstream/`은 이 수치에서 제외했다. Workbench의 143개 중 UI 42개, 하드웨어 28개, 엔진 구현 21개, 데이터 21개다. 이런 역할의 차이는 파일 분리에 이유가 있다. 같은 Scene 조회를 고치려는데 UI와 세션을 동시에 알아야 하는 식의 의존이 유지보수 비용을 늘린다.

### 기존에 적용한 변경

- **실행 Scene 목록과 Pose Revision 해석을 `scene_preparation.py`로 모았다.** 변경 전 Pipeline이 Physics Scene 목록을 얻기 위해 Real/Sim UI의 `session_operations`를 import했다. 이제 두 화면이 Scene 준비 모듈의 카탈로그를 사용하고, Real/Sim 세션은 선택한 Scene을 넘겨 Pose Profile을 받은 뒤 장치 설정을 결합한다. UI의 호출 데이터와 기존 import 진입점은 호환된다. [공통 카탈로그](../robot_learning_workbench/src/robot_learning_workbench/scene_preparation.py#L275) · [Pose 바인딩](../robot_learning_workbench/src/robot_learning_workbench/scene_preparation.py#L322) · [Pipeline 호출](../robot_learning_workbench/src/robot_learning_workbench/ui/pipeline_inputs.py#L14) · [Real/Sim 호출](../robot_learning_workbench/src/robot_learning_workbench/ui/session_operations.py#L135)
- **등록 해석을 하는 곳에서 해시 확인도 처리한다.** 목록과 연결 준비는 등록된 manifest 및 `scene.json` identity를 같은 함수로 확인한다. 목록은 엔진별 설정 오류를 항목으로 보고하고, 실제 Prepare는 필수 자산까지 검증한다. 네 관련 테스트 파일에서 변경 전후 동일하게 24건을 통과했다. [공통 메타데이터 검사](../robot_learning_workbench/src/robot_learning_workbench/scene_preparation.py#L229) · [전체 입력 재검사](../robot_learning_workbench/src/robot_learning_workbench/recipe.py#L610)

### 이어서 볼 설계 지점

| 대상 | 현재 같이 바뀌는 부분 | 응집도 관점의 개선 방향 |
|---|---|---|
| Builder 제작 검토 | `_review_submissions()`에 제출 처리, 이전 근거 대조, 비교 점수 채택, 저장 순서가 몰려 있다. | 점수 계산은 이미 `fitting_scores.py`에 있다. 다음에는 검토 결과를 받아 파일에 게시하는 코드와, 근거를 읽어 판정을 내리는 작업의 접점을 줄인다. 정상·부분·퇴보·재개가 만드는 영수증으로 검증한다. [검토 루프](../real2sim_builder/src/real2sim_builder/agent_workspace.py#L577) · [게시](../real2sim_builder/src/real2sim_builder/agent_workspace.py#L986) |
| Recipe와 단계 실행 | Recipe 허용 키, 입력 해석, 함수 레지스트리, 워커 엔진 선택을 여러 위치에서 읽는다. | 단계 정의를 수정할 때 허용 입력과 출력·실행기 계약을 한 곳에서 추적할 수 있게 한다. 공통화하기 전에 잘못된 입력의 오류 코드와 이전 Recipe 동작을 보존 기준으로 둔다. [스키마](../robot_learning_workbench/src/robot_learning_workbench/recipe.py#L106) · [Runner 연결](../robot_learning_workbench/src/robot_learning_workbench/run.py#L220) |
| Native 데이터 수명주기 | 같은 Run이 시도 예약, HDF5 쓰기, 발행, 이어쓰기 규칙을 담당한다. | 발행 가능한 episode의 조건을 하나의 소유자로 좁힌다. 관리 기능이 락·staging 파일을 직접 해석할 필요를 줄이고 독립된 Curation Reader를 계속 사용한다. [Native Run](../robot_learning_workbench/src/robot_learning_workbench/data/native.py#L236) · [이어쓰기](../robot_learning_workbench/src/robot_learning_workbench/data/native.py#L565) |
| Pose/Physics와 장치 관측 | Pose와 Physics는 검사 깊이와 실행 계약이 다르며, 실제 로봇의 연결·추론·정지에는 추가 제약이 있다. | 공용화 범위는 등록된 Scene과 장치 정의의 해석까지가 적합하다. IO·토크·제어 수명주기는 기존 소유 모듈 안에서 검증한다. [실물 세션](../robot_learning_workbench/src/robot_learning_workbench/robot/real_sim.py#L57) · [Live 안전 경계](../robot_learning_workbench/src/robot_learning_workbench/robot/live.py#L307) |

이 문서의 파일 구조는 실제 로컬 스냅샷과 저장 코드 기준이다. 이전 Scene 선택 리팩토링의 테스트 범위는 등록·Manifest 오류·이관 호환·Real/Sim 설정·Pipeline 선택·오프스크린 Qt였다.

## 7. 실제 최하위 경로 인덱스

파일 시스템의 **최상위 20개 영역**을 심볼릭 링크를 따라가지 않고 끝까지 열거했다. 조사 시 파일 엔트리는 **88,633개**였다. 아래에는 영역별 폴더·파일 수와 실제 가장 깊은 파일 경로 하나를 남겼다. 같은 깊이에서 여러 파일이 있으면 사람이 확인하기 쉬운 메타데이터를 우선했다. `diagnostics/`의 바로 아래 항목 94개도 모두 접이식 표에 넣었다. 반복 생성되는 PNG·에피소드·Qt 의존 파일은 앞 절의 생성 규칙과 마지막 파일 이름으로 찾을 수 있다. 표의 경로는 모두 `workbench_runs/` 기준이다.

| 영역 | 폴더 | 파일 | 실제 최하위 파일 예시 |
|---|---:|---:|---|
| `.assets/` | 1 | 663 | `.assets/00ad526920bc60baf1d2b860f4165a2e7470d0fa38960f5bf11ee95970e1f8f9` |
| `.review/` | 2 | 0 | `.review/981d47ebed6144e2ba3047986e99c1e8/` (빈 폴더) |
| `annotation/` | 250 | 522 | `annotation/red_to_cup/segments/00000000-annotation-0/media/demo_0/side.mp4` |
| `calibration/` | 20 | 90 | `calibration/sessions/.workbench-runs/3314d3875a574587ad1e0d36d1b3df06/acks/b0d1b66d79aa4f51a21418a7fe9d4e73.json` |
| `capture/` | 487 | 2,059 | `capture/session_20261030_10/teleoperation/segments/00000000-control-1/data.hdf5` |
| `curation/` | 7 | 8 | `curation/source/demo_test/test1_r001/train.json` |
| `datagen/` | 174 | 340 | `datagen/red_to_cup_1_generated/segments/00000000-datagen-1/media/demo_0/side.mp4` |
| `dataset/` | 34 | 127 | `dataset/red_to_cup_1_train/meta/episodes/chunk-000/file-000.parquet` |
| `devices/` | 6 | 11 | `devices/so-101-device/calibration/follower/my_follower_arm.json` |
| `diagnostics/` | 35,321 | 61,467 | `diagnostics/markerless-base-first-final.AB0OoS/fixture/test_follower_motion_updates_n0/projects/scene-observation/exports/scene-v8-native/assets/3b1f4afb02f7b062fff2d0823d014fa808bfeaa05b4a6e0518edc3b1b1f1cc44/miniconda3/envs/lerobot-arena/lib/python3.11/site-packages/isaacsim/kit/mdl/core/Base/OmniPBR.mdl` |
| `evaluation/` | 311 | 620 | `evaluation/train_002_act_cup_1/segments/00000000-evaluation-1/media/demo_0/side.mp4` |
| `object_assets/` | 43 | 382 | `object_assets/blue_block/v001/usd/blue_block.usda` |
| `policy/` | 23 | 88 | `policy/train_002/checkpoints/010000/pretrained_model/config.json` |
| `real_sim/` | 295 | 1,363 | `real_sim/real_sim_20261030_04/renderer/runtime/native/scene/cube_blue.usda` |
| `review_bundles/` | 1 | 1 | `review_bundles/agent-real2sim-gemini-review-dc8688f.zip` |
| `robot_rigs/` | 13 | 63 | `robot_rigs/so101_wrist_cam/source/assets/so101-isaaclab/urdf/so101_isaaclab.urdf` |
| `runtime/` | 923 | 10,561 | `runtime/qt/lib/python3.11/site-packages/PyQt6/Qt6/qml/QtQuick/Controls/FluentWinUI3/dark/images/checkbox-indicator-checked-disabled.png` |
| `scenes/` | 2,045 | 9,674 | `scenes/colorblock-pickplace/scratch/agent/refit_001/workspace/work/inputs/scenes/experiment/scratch/agent/auto_003/exports/review-checkpoint_001/assets/so101-wrist-cam/source/assets/so101-isaaclab/meshes/base_motor_holder_so101_v1.stl` |
| `scripts/` | 7 | 29 | `scripts/train/lerobot_defaults/groot.json` |
| `source/` | 158 | 565 | `source/red_to_cup_1_10/segments/00000000-source-1/media/demo_0/side.mp4` |

<details>
<summary>diagnostics의 94개 항목과 각각의 실제 끝 경로</summary>

| 진단 묶음 | 파일 | 실제 최하위 파일 예시 |
|---|---:|---|
| `agent-full-e2e-9rDrsu` | 416 | `diagnostics/agent-full-e2e-9rDrsu/scenes/scene-pickplace-focused/scratch/agent/precision_online/fitting/reviews/review_002/trial-selection.json` |
| `agent-live-bl5eRU` | 6,891 | `diagnostics/agent-live-bl5eRU/batch-fixtures/test_progressive_agent_renders0/scenes/progressive/scratch/agent/draft/fitting/checkpoints/checkpoint_001/files/fitting/final/previews/diagonal_057a37f9d4b3876277a0/difference.png` |
| `agent-open-loop-7pWYKA` | 1,998 | `diagnostics/agent-open-loop-7pWYKA/final-schema-fixtures/test_agent_analysis_reads_memo0/inline-agent/scratch/agent/analysis/evidence/01_scene_analysis/attempt_001/artifacts/answer.json` |
| `agent-progressive-gZurQF` | 15 | `diagnostics/agent-progressive-gZurQF/isaac-render-report.json` |
| `agent-real2sim-trv4WN` | 84 | `diagnostics/agent-real2sim-trv4WN/scenes/scene-pickplace-colorblock/scratch/agent/agent_001/modeling/codex/request_005/status.json` |
| `auto002-scale-3wN7go` | 54 | `diagnostics/auto002-scale-3wN7go/projects/stage5-replay/scratch/agent/replay/stage5/iteration_000/geometry_build_plan.json` |
| `auto005-robot-kinematics` | 214 | `diagnostics/auto005-robot-kinematics/isaac-probe/rig/source/assets/so101-isaaclab/meshes/base_motor_holder_so101_v1.stl` |
| `auto_version_removal_20261118_001` | 11 | `diagnostics/auto_version_removal_20261118_001/active-process-check.json` |
| `autonomous-workspace-zhImdh` | 89 | `diagnostics/autonomous-workspace-zhImdh/fresh-asset/scenes/fresh/input/object_assets/fresh_part/v001/usd/textures/color_0C0C0C.exr` |
| `base-yaw-auto005.xzv0Ex` | 35 | `diagnostics/base-yaw-auto005.xzv0Ex/B-20-yaw-reg/settings.json` |
| `camera-reprojection` | 34 | `diagnostics/camera-reprojection/images/mujoco/scene.xml` |
| `capture-joint-ruuDx9` | 2,158 | `diagnostics/capture-joint-ruuDx9/scenes/capture-replay-2/scratch/agent/assisted/fitting/checkpoints/checkpoint_001/files/fitting/final/previews/snapshot_4294c71c244141c3b7e262c3771b2ffe_snapshot_4294c71c244141c3b7e262c3771b2ffe_side/difference.png` |
| `capture_git_checkpoint_20261118_001` | 676 | `diagnostics/capture_git_checkpoint_20261118_001/review-tree/docs/evidence/b01/runspace/soarm101_lab/outputs/real2sim/environments/scene2_builder/v8/assets/SO101/urdf/so101_isaaclab.urdf` |
| `capture_history_popups_20261117_001` | 284 | `diagnostics/capture_history_popups_20261117_001/source-before/robot_learning_workbench/src/robot_learning_workbench/engines/isaac/__init__.py` |
| `capture_latency_followup_20261117_001` | 740 | `diagnostics/capture_latency_followup_20261117_001/replay-projects/after-fast-png/input/captures/replay/capture_001/model/urdf/so101_isaaclab.urdf` |
| `capture_panel_layout_20261117_001` | 421 | `diagnostics/capture_panel_layout_20261117_001/source-before/robot_learning_workbench/src/robot_learning_workbench/engines/isaac/__init__.py` |
| `capture_pipeline_improvement_20261117_001` | 1,321 | `diagnostics/capture_pipeline_improvement_20261117_001/pipeline-real_sim-final/projects/session-project/input/captures/session_output/capture_001/model/urdf/so101_isaaclab.urdf` |
| `codex_vlm_live_validation` | 44 | `diagnostics/codex_vlm_live_validation/synthetic-scenes/codex-vlm-synthetic-cup/scratch/agent/live_analysis/live_vlm/input_manifest.json` |
| `codex_vlm_migration` | 95 | `diagnostics/codex_vlm_migration/source-before/real2sim_builder/src/real2sim_builder/calibration/canonicalization.py` |
| `codex_vlm_timeout_analysis` | 75 | `diagnostics/codex_vlm_timeout_analysis/synthetic-scenes/codex-vlm-synthetic-cup/scratch/agent/live_analysis/live_vlm/answer.json` |
| `collision_xray_20261113_213859` | 89 | `diagnostics/collision_xray_20261113_213859/baseline_sources/real2sim_builder/src/real2sim_builder/calibration/joint.py` |
| `cup-id-migration.eU0J3C` | 84 | `diagnostics/cup-id-migration.eU0J3C/annotation-replay-check/segments/00000000-annotation-0/media/demo_0/side.mp4` |
| `cup_viewer_fix_20261113_151359` | 104 | `diagnostics/cup_viewer_fix_20261113_151359/baseline_sources/real2sim_builder/src/real2sim_builder/calibration/joint.py` |
| `draft-publication-TeTTCs` | 54 | `diagnostics/draft-publication-TeTTCs/final/scenes/scene-pickplace-colorblock/scratch/agent/auto_005/workspace/validations/review_001/comparison/previews/snapshot_4294c71c244141c3b7e262c3771b2ffe_snapshot_4294c71c244141c3b7e262c3771b2ffe_side/side_by_side.png` |
| `flux_inpainting_validation` | 163 | `diagnostics/flux_inpainting_validation/source-before/real2sim_builder/src/real2sim_builder/calibration/canonicalization.py` |
| `hybrid-native-IZtZl4` | 82 | `diagnostics/hybrid-native-IZtZl4/projects/read-only-inputs-replay/scratch/agent/offline/stage5/iteration_000/geometry_build_plan.json` |
| `initial-alignment-SdwEnc` | 1,157 | `diagnostics/initial-alignment-SdwEnc/scenes/capture-replay-2/scratch/agent/joint_trial_01/fitting/checkpoints/checkpoint_001/files/fitting/final/previews/snapshot_4294c71c244141c3b7e262c3771b2ffe_snapshot_4294c71c244141c3b7e262c3771b2ffe_side/difference.png` |
| `joint-alignment-CtDJBt` | 45 | `diagnostics/joint-alignment-CtDJBt/native/scene.xml` |
| `joint-landmarks-auto005.2gXDbC` | 170 | `diagnostics/joint-landmarks-auto005.2gXDbC/final/settings.json` |
| `live_camera_full_frame_20261118_001` | 22 | `diagnostics/live_camera_full_frame_20261118_001/source-before/robot_learning_workbench/src/robot_learning_workbench/ui/view.py` |
| `local_runtime_integration` | 90 | `diagnostics/local_runtime_integration/untracked-before/real2sim_builder/src/real2sim_builder/calibration/canonicalization.py` |
| `local_runtime_validation` | 115 | `diagnostics/local_runtime_validation/source-before/real2sim_builder/src/real2sim_builder/calibration/canonicalization.py` |
| `markerless-base-first-final.AB0OoS` | 1,788 | `diagnostics/markerless-base-first-final.AB0OoS/fixture/test_follower_motion_updates_n0/projects/scene-observation/exports/scene-v8-native/assets/3b1f4afb02f7b062fff2d0823d014fa808bfeaa05b4a6e0518edc3b1b1f1cc44/miniconda3/envs/lerobot-arena/lib/python3.11/site-packages/isaacsim/kit/mdl/core/Base/OmniPBR.mdl` |
| `markerless-base-first.sMcn38` | 1,888 | `diagnostics/markerless-base-first.sMcn38/final-fixture/test_follower_motion_updates_n0/projects/scene-observation/exports/scene-v8-native/assets/3b1f4afb02f7b062fff2d0823d014fa808bfeaa05b4a6e0518edc3b1b1f1cc44/miniconda3/envs/lerobot-arena/lib/python3.11/site-packages/isaacsim/kit/mdl/core/Base/OmniPBR.mdl` |
| `markerless-captures.gnHiIy` | 12 | `diagnostics/markerless-captures.gnHiIy/results/native/scene.xml` |
| `markerless-check.z6FHhq` | 1,191 | `diagnostics/markerless-check.z6FHhq/pytest/test_follower_motion_updates_n0/projects/scene-observation/exports/scene-v8-native/assets/3b1f4afb02f7b062fff2d0823d014fa808bfeaa05b4a6e0518edc3b1b1f1cc44/miniconda3/envs/lerobot-arena/lib/python3.11/site-packages/isaacsim/kit/mdl/core/Base/OmniPBR.mdl` |
| `markerless-final.7LOQvL` | 7 | `diagnostics/markerless-final.7LOQvL/results/native/scene.xml` |
| `markerless-optional-final.Kzaexc` | 1,785 | `diagnostics/markerless-optional-final.Kzaexc/fixture/test_follower_motion_updates_n0/projects/scene-observation/exports/scene-v8-native/assets/3b1f4afb02f7b062fff2d0823d014fa808bfeaa05b4a6e0518edc3b1b1f1cc44/miniconda3/envs/lerobot-arena/lib/python3.11/site-packages/isaacsim/kit/mdl/core/Base/OmniPBR.mdl` |
| `markerless-optional.CRmAK9` | 25,270 | `diagnostics/markerless-optional.CRmAK9/final-fixture/test_follower_motion_updates_n0/projects/scene-observation/exports/scene-v8-native/assets/3b1f4afb02f7b062fff2d0823d014fa808bfeaa05b4a6e0518edc3b1b1f1cc44/miniconda3/envs/lerobot-arena/lib/python3.11/site-packages/isaacsim/kit/mdl/core/Base/OmniPBR.mdl` |
| `markerless-real-sim-overlay.iW8m6i` | 2 | `diagnostics/markerless-real-sim-overlay.iW8m6i/native/scene.xml` |
| `markerless-release.O4gSPl` | 1,712 | `diagnostics/markerless-release.O4gSPl/pytest/test_follower_motion_updates_n0/projects/scene-observation/exports/scene-v8-native/assets/3b1f4afb02f7b062fff2d0823d014fa808bfeaa05b4a6e0518edc3b1b1f1cc44/miniconda3/envs/lerobot-arena/lib/python3.11/site-packages/isaacsim/kit/mdl/core/Base/OmniPBR.mdl` |
| `markerless-runtime.hDb9yX` | 8 | `diagnostics/markerless-runtime.hDb9yX/results/native/scene.xml` |
| `markerless-side-only-final.qREdNq` | 66 | `diagnostics/markerless-side-only-final.qREdNq/fixture/test_charuco_candidate_fit_use0/golden-board/scratch/agent/static_camera/candidate.json` |
| `markerless-side-only.O7GxF4` | 119 | `diagnostics/markerless-side-only.O7GxF4/final-fixture/test_charuco_candidate_fit_use0/golden-board/scratch/agent/static_camera/candidate.json` |
| `markerless-validation.FWnv67` | 2 | `diagnostics/markerless-validation.FWnv67/focused.xml` |
| `markerless-verification.n9JE8F` | 1,703 | `diagnostics/markerless-verification.n9JE8F/pytest/test_follower_motion_updates_n0/projects/scene-observation/exports/scene-v8-native/assets/3b1f4afb02f7b062fff2d0823d014fa808bfeaa05b4a6e0518edc3b1b1f1cc44/miniconda3/envs/lerobot-arena/lib/python3.11/site-packages/isaacsim/kit/mdl/core/Base/OmniPBR.mdl` |
| `markerless-whole-body-final.IcsZcM` | 114 | `diagnostics/markerless-whole-body-final.IcsZcM/fixture/test_charuco_candidate_fit_use0/golden-board/scratch/agent/static_camera/candidate.json` |
| `markerless-whole-rigid.86rrTG` | 112 | `diagnostics/markerless-whole-rigid.86rrTG/fixture/test_charuco_candidate_fit_use0/golden-board/scratch/agent/static_camera/candidate.json` |
| `markerless.1n6dKs` | 4 | `diagnostics/markerless.1n6dKs/results/inputs.json` |
| `markerless.IuaPME` | 12 | `diagnostics/markerless.IuaPME/results/native/scene.xml` |
| `markerless.qMygZr` | 8 | `diagnostics/markerless.qMygZr/results/native/scene.xml` |
| `mujoco-e2e-b10-q6joogdx` | 4 | `diagnostics/mujoco-e2e-b10-q6joogdx/effective_calibration.before.json` |
| `mujoco-multi-env.qyoMhg` | 401 | `diagnostics/mujoco-multi-env.qyoMhg/annotation-2-initial/segments/00000000-annotation-0/media/demo_0/side.mp4` |
| `native_capture_checkpoint_20261118_001` | 13 | `diagnostics/native_capture_checkpoint_20261118_001/before.json` |
| `native_capture_improvement_20261118_001` | 394 | `diagnostics/native_capture_improvement_20261118_001/render-benchmark/workspace/scenes/export-review-2/exports/synthetic-native/assets/robot/robot.urdf` |
| `native_only_transition_20261118_001` | 711 | `diagnostics/native_only_transition_20261118_001/isaac-pose-attempt-2/workspace/scenes/export-review/exports/native/assets/synthetic-robot/synthetic_robot.usda` |
| `native_pipeline_checkpoint_20261118_001` | 13 | `diagnostics/native_pipeline_checkpoint_20261118_001/data-preservation-before.json` |
| `object_library_advanced_20261114_001346` | 86 | `diagnostics/object_library_advanced_20261114_001346/baseline_sources/real2sim_builder/src/real2sim_builder/calibration/joint.py` |
| `object_library_summary_20261113_235958` | 11 | `diagnostics/object_library_summary_20261113_235958/before.json` |
| `photo-alignment-5nurSQ` | 880 | `diagnostics/photo-alignment-5nurSQ/scenes/photo-replay/input/robot/assets/so101-with-camera/source/assets/so101-isaaclab/meshes/base_motor_holder_so101_v1.stl` |
| `photo-overlay-32ovow` | 696 | `diagnostics/photo-overlay-32ovow/scenes/photo-replay/input/robot/assets/so101-with-camera/source/assets/so101-isaaclab/meshes/base_motor_holder_so101_v1.stl` |
| `pose-models-auto005.8j8x26` | 65 | `diagnostics/pose-models-auto005.8j8x26/inputs/grid.json` |
| `project_isolation_20261116_001` | 29 | `diagnostics/project_isolation_20261116_001/all-local-references.json` |
| `publish-auto005-b10.99E23c` | 14 | `diagnostics/publish-auto005-b10.99E23c/native/scene.xml` |
| `real_sim_capture_latency_20261118_001` | 18 | `diagnostics/real_sim_capture_latency_20261118_001/source-before/robot_learning_workbench/src/robot_learning_workbench/robot/authored_render.py` |
| `real_sim_disconnect_20261118_001` | 33 | `diagnostics/real_sim_disconnect_20261118_001/source-before/robot_learning_workbench/src/robot_learning_workbench/engines/isaac/env_cfg.py` |
| `real_sim_startup_analysis_20261118_001` | 9 | `diagnostics/real_sim_startup_analysis_20261118_001/baseline.json` |
| `reconstruction_gate_review` | 55 | `diagnostics/reconstruction_gate_review/audit-summary.json` |
| `reconstruction_integration_followup` | 107 | `diagnostics/reconstruction_integration_followup/synthetic-scenes/codex-vlm-synthetic-cup/scratch/agent/live_analysis/live_vlm/answer.json` |
| `red-to-far-pipeline.eU5DTD` | 434 | `diagnostics/red-to-far-pipeline.eU5DTD/annotation/red_to_near/segments/00000000-annotation-0/media/demo_0/side.mp4` |
| `rig-alignment-OIy3ak` | 4 | `diagnostics/rig-alignment-OIy3ak/audit.json` |
| `robot-rig-consolidation-ajmk_khd` | 9 | `diagnostics/robot-rig-consolidation-ajmk_khd/before/pickplace-new/project.yaml` |
| `robot_rig_rename_20261117_001` | 17 | `diagnostics/robot_rig_rename_20261117_001/completion-check.json` |
| `scene_memo_constraint_binding_20261116_001` | 494 | `diagnostics/scene_memo_constraint_binding_20261116_001/runtime/scenes/binding-validation/scratch/agent/auto_001_audit/semantic-stage3/semantic/frame_000/sam3/sam31/ultralytics/Ultralytics/settings.json` |
| `scene_memo_semantic_audit_20261116_001` | 396 | `diagnostics/scene_memo_semantic_audit_20261116_001/runtime/scenes/pickplace-new-semantic-audit/scratch/agent/auto_001_audit/semantic-stage3/semantic/frame_000/sam3/sam31/ultralytics/Ultralytics/settings.json` |
| `shared_resource_audit_20261117_001` | 10 | `diagnostics/shared_resource_audit_20261117_001/completion-check.json` |
| `simfoundry_checkpoint` | 24 | `diagnostics/simfoundry_checkpoint/before.json` |
| `simfoundry_migration` | 293 | `diagnostics/simfoundry_migration/sources/scripts/cfg/task/droid/cluttered_scene/nv_desk_place_baseball_in_bowl.yaml` |
| `smartek-refine.RlmiQ0` | 301 | `diagnostics/smartek-refine.RlmiQ0/package-work/scenes/camera-revision/input/object_assets/smartek_wrist_camera/v001/usd/textures/appearance_atlas.png` |
| `smartek-symmetry.fkfAIH` | 118 | `diagnostics/smartek-symmetry.fkfAIH/package-work/scenes/camera-revision/input/object_assets/smartek_wrist_camera/v001/usd/textures/appearance_atlas.png` |
| `so101-appearance-B1hlxf` | 2 | `diagnostics/so101-appearance-B1hlxf/pixel-samples.json` |
| `studio_integration` | 261 | `diagnostics/studio_integration/head-baseline/robot_learning_workbench/src/robot_learning_workbench/generation/reference/UPSTREAM.json` |
| `studio_ui_refresh_20261117_001` | 482 | `diagnostics/studio_ui_refresh_20261117_001/source-before/robot_learning_workbench/src/robot_learning_workbench/engines/isaac/__init__.py` |
| `teleop_capture_investigation_20261117_001` | 106 | `diagnostics/teleop_capture_investigation_20261117_001/probe-projects/empty-evidence/input/captures/probe/capture_001/model/urdf/so101_isaaclab.urdf` |
| `ui-audit` | 58 | `diagnostics/ui-audit/captures.json` |
| `ui-audit-redesign` | 19 | `diagnostics/ui-audit-redesign/captures.json` |
| `visual-fit-auto005.cmTIRz` | 495 | `diagnostics/visual-fit-auto005.cmTIRz/baseline/settings.json` |
| `wireframe_features_20261113_223252` | 129 | `diagnostics/wireframe_features_20261113_223252/baseline_sources/real2sim_builder/src/real2sim_builder/calibration/joint.py` |
| `workspace-scene-cleanup-o535fhee` | 8 | `diagnostics/workspace-scene-cleanup-o535fhee/archive.json` |
| `workspace_pipeline_20261114_005446` | 199 | `diagnostics/workspace_pipeline_20261114_005446/workspace/annotation/smoke/segments/00000000-annotation-0/media/demo_0/side.mp4` |
| `workspace_storage_capture_ui_20261117_001` | 115 | `diagnostics/workspace_storage_capture_ui_20261117_001/source-before/robot_learning_workbench/src/robot_learning_workbench/robot/capture.py` |
| `wrist-b10.niVC4T` | 284 | `diagnostics/wrist-b10.niVC4T/package-work/scenes/camera-revision-2/input/object_assets/smartek_wrist_camera/v001/usd/textures/appearance_atlas.png` |
| `wrist_camera_finalization_20261116_001` | 20 | `diagnostics/wrist_camera_finalization_20261116_001/completion-check.json` |
| `wrist_camera_refinement_20261116_001` | 17 | `diagnostics/wrist_camera_refinement_20261116_001/final/replay.json` |

</details>

### 지금 디스크 상태로 전체 경로가 필요할 때

아래 조회는 영상·모델·문서 본문을 열지 않고 파일명과 경로만 출력한다. `find` 뒤에 `workbench_runs`를 주면 전체 트리, `workbench_runs/scenes/colorblock-pickplace/scratch/agent/refit_001/fitting`을 주면 그 하위 트리만 볼 수 있다. 출력 순서는 경로 이름순이며 숨김 폴더도 포함한다.

```bash
find workbench_runs -mindepth 1 -printf '%y %p\n' | LC_ALL=C sort
```
