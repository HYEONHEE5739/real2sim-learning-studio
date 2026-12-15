# Real2Sim Learning Studio 배포 전 정리 조사

2026-12-08 · `feat/agent-real2sim` · `f8b0c49`

**지금 로컬에서 먼저 정리할 만한 것은 VS Code의 C++ 검색 인덱스 약 1.38 GiB와 과거 테스트가 만든 임시 작업공간 16곳 약 151 MiB다.** 두 그룹만으로 약 **1.53 GiB**를 회수할 수 있다. Scene, 촬영 원본, 데모, 학습 결과를 건드릴 필요가 없다. 문서를 단순하게 만드는 데는 옛 예제와 구현 일지 정리가 효과적이지만, 디스크 공간의 대부분은 다른 곳에 있다.

| 번호 | 무엇을 정리하려는가 | 이번 조사에서 확인한 규모 | 권장 결정 |
|---|---|---:|---|
| 01 | 저장소 전체 작업 폴더 | 약 15.38 GiB (`.git/` 제외) | 개발자의 작업 폴더 전체를 배포하는 방식은 피한다. |
| 02 | `workbench_runs/` | 11.26 GiB | 개인 작업공간 전체를 기본 배포에서 제외한다. 로컬 삭제는 표 3의 지정 경로로 제한한다. |
| 03 | `docs/evidence/` | 3.03 GiB, Git 추적 파일 0개 | 배포 제외. 과거 검증에 쓴 데이터·모델·테스트 입력·캐시가 섞여 있다. |
| 04 | Git이 추적하는 `docs/` | 169개, 파일 내용 합계 4.51 MiB | 사용자 문서와 개발 기록을 분리한다. Markdown 삭제로 확보할 수 있는 공간은 작다. |

판정에서 **로컬 삭제 후보**는 앱·편집기·관련 테스트를 닫은 상태에서 지워도 재생성 가능하거나 용도가 끝난 항목이다. **조건부**는 참조 교체나 원본 보존 확인이 먼저인 항목이다. **로컬 보존**은 현재 사용자 데이터, 제품 구성, 또는 재현에 필요한 검증 자료를 뜻한다. 배포 제외와 로컬 삭제는 독립된 결정이다.

## 1. 로컬 삭제 후보와 판단이 필요한 산출물

| 번호 | 경로 | Git / 크기 | 용도와 참조 근거 | 결정 |
|---|---|---|---|---|
| 05 | `.vscode/browse.vc.db` 및 같은 이름의 `.lock`, `-shm`, `-wal` | 무시 / 4개, 약 1.38 GiB | VS Code C/C++ 검색 DB. Studio 실행 경로에서 읽지 않는다. | **로컬 삭제 후보 1순위.** VS Code를 먼저 종료한다. 같은 폴더의 `settings.json`, `c_cpp_properties.json` 및 루트 `robot_development.code-workspace`는 개인 설정으로 따로 보존한다. |
| 06 | 소스·테스트 트리의 `__pycache__/`, `*.pyc`, `.pytest_cache/` | 무시 / 조사한 Python 캐시 파일 92개 약 2.55 MiB, pytest 캐시 10개 약 36 KiB | Python과 pytest가 재생성한다. | 로컬 삭제 후보. 설치된 Python 환경 및 사용자 작업공간 전체에 재귀 삭제 규칙을 적용하지 않는다. |
| 07 | `real2sim_builder/build/`, `real2sim_builder/config/`, 루트 `MUJOCO_LOG.TXT` | build 무시 / 34개 약 727 KiB, config 빈 폴더, 로그 **추적** / 334 B | Builder 빌드 복사본, 빈 디렉터리, 오래된 MuJoCo 경고 2줄. | 로컬 삭제 후보. 로그 제거는 추적 파일 변경으로 검토한다. `src/real2sim_builder.egg-info/`는 현재 editable 설치를 점검하거나 재설치할 때 정리한다. |
| 08 | `docs/evidence/*/cache/` 바로 아래 `fontconfig`, `matplotlib`, `mesa_shader_cache`, `thumbnails` | 무시 / 확인된 하위 디렉터리 45곳, 약 23 MiB | 폰트·그림·셰이더·썸네일 캐시. | 로컬 삭제 후보. **네 이름에만 해당한다.** |
| 09 | `docs/evidence/builder/cache/datasets/` | 무시 / 약 508 MiB | 실제로 Arrow 9,125개, JSON 9,125개, lock 27,375개가 있다. 데이터의 파생 사본일 수 있으나 단지 이름이 cache라는 이유로 복구 가능하다고 단정할 수 없다. | **조건부.** 이 검증 데이터를 계속 재현할지, 원본이 따로 있는지 확인한 뒤 정리한다. |
| 10 | `docs/evidence/{leader-teleop-recovery,real-sim-observation}/{ui-workspace,ui-workspace-release,ui-workspace-final}/` | 무시 / 6곳, 내부 고유 블록 약 58.8 MiB, 그룹 전용 약 9.6 MiB | UI 검증용 작업공간 사본. 다른 위치와 하드링크를 공유한다. | 조건부. 옛 UI 재현을 폐기할 때 이 6곳만 지정한다. |
| 11 | `materials/textures/texture_237a7eb0cbc26c0e.png` | 무시 / 517,815 B | 동일 SHA 파일을 runs에서 26곳 확인했다. 추적 소스에 파일명 직접 참조를 찾지 못했다. 외부 도구·바이너리 자산이 경로를 참조할 가능성은 남는다. | 배포 제외. 독립적으로 보관 중인 모델의 텍스처 경로까지 확인한 뒤 로컬 삭제한다. |
| 12 | `docs/agent-skills.md`, `.agents/skills/verify-real2sim/`, `.planning/` | 스킬 목록은 **미추적**, 실제 스킬은 추적, `.planning/`은 현재 없음 | 사용자용 스킬 목록과 실행되는 `SKILL.md`·`scripts/check.py`는 역할이 다르다. | 스킬 목록과 실제 스킬 모두 로컬 보존. 미추적 파일을 일괄 삭제하면 목록이 소실된다. |

## 2. 옛 설정·예제·스크립트·문서

| 번호 | 경로 / Git | 무엇이 오래됐고 어디서 참조하는가 | 권장 결정 |
|---|---|---|---|
| 13 | `examples/` · 추적 12개, 10.7 KiB | `source-mujoco.yaml`은 `../assets-private/scene-v8-native/scene.json`과 현재 Source 계약에 없는 `execution.seed`를 사용한다. Annotation·Datagen·Eval 예제도 옛 Scene·물체명 또는 예시 입력 경로를 사용한다. Train ACT/SmolVLA YAML·smoke JSON, Hub 다운로드/업로드, Precision offline 예제는 별도 용도의 예시다. 루트 README에서 연결한다. | **옛 예제 정리 1순위.** 신규 사용자에게 v8 세트를 안내하지 않는다. 전체 예제를 없애려면 README 링크를 같이 정리한다. 예제를 하나 남긴다면 현재 Revision을 선택하는 짧은 Source Recipe를 권한다. [기존 안내](../examples/README.md) · [실제 허용 키](../robot_learning_workbench/src/robot_learning_workbench/recipe.py) |
| 14 | `tasks/plan.md`, `tasks/todo.md` · 추적 2개, 73.8 KiB | 과거 구현 계획과 할 일. 루트 README 및 여러 SPEC 문서가 연결한다. 실행용 작업 함수는 `robot_learning_workbench/src/robot_learning_workbench/tasks/`에 따로 있다. | 루트의 **두 계획 문서**는 링크 정리 후 삭제 후보. 패키지 내부의 `tasks/`와 `task_modules.yaml`은 보존한다. |
| 15 | `docs/codex-first-scene-builder.md`, `codex-vlm-{migration,live-validation,timeout-analysis}.md`, `simfoundry-{algorithm-completion,checkpoint,reconstruction-migration,runtime-setup}.md`, `flux-inpainting-validation.md`, `mast3r-colmap-backend.md`, `geometry-backend-integration.md` · 추적 | 예전 제작 엔진·시각 백엔드의 이행 및 검증 기록. 새 Candidate의 Agent 입력은 현재 Builder 지침에서 구성한다. 단, SimFoundry 출처 고지가 `simfoundry-reconstruction-migration.md`를 명시한다. | 배포 문서에서 제외. 옛 경로를 설명하는 본문은 저장소 삭제 후보이며, 출처 설명·라이선스와 살아 있는 링크를 우선 보존한다. [고지 파일](../real2sim_builder/third_party/SIMFOUNDRY_NOTICE.md) |
| 16 | `docs/{architecture-proposal,real2sim-multiview-architecture,github-upload-preparation,hardware-read-plan,scene-preparation-v8,e01-v8-collision-recovery}.md`, `docs/{b00,b01,b02,b03,s01,s02,t01,t02,t03,t04}-*.md`, 단계별 `*-bundle.md` · 추적 | 과거 설계안·구현 완료·시험 기록. 당시의 지표나 구조를 오늘의 실행 설명으로 읽기 쉽다. | 사용자 배포 제외. 다른 문서가 실제로 가리키는 설명은 현재 가이드로 연결한 뒤 옛 본문을 정리한다. 동일 이름의 `docs/evidence/` 자료까지 함께 지우지 않는다. |
| 17 | `docs/evidence/builder/{port_bu01.py,port_bu01_tests.py,port_bu04.py,port_reconstruction.py,update_docs.py,run_tests.sh,dist/}` · 무시 | 일회성 포팅·검증 스크립트와 예전 빌드 wheel. `run_tests.sh`는 당시 개발 PC의 고정 경로를 사용한다. 현재 검증기는 `.agents/skills/verify-real2sim/scripts/check.py`다. | 과거 포팅 과정 재현을 종료했다면 로컬 삭제 후보. `docs/evidence/builder/` 전체에는 산출물·리포트도 있으므로 위 경로로 한정한다. |
| 18 | 루트 `SPEC-*.md`, `CAPABILITY-MAP.md`, `docs/audit/`, `docs/codebase-guide/`, `docs/reviews/` · 추적 | 사양, 학습 정리, 조사 보고서. `docs/audit/` 4개 약 384 KiB, `docs/codebase-guide/` 9개 약 79 KiB. 과거에 영구 보존한 `docs/reviews/phase1-5-verification/`은 이미지·JSON 포함 18개 약 1.10 MiB. 제작 가이드가 일부 리뷰도 연결한다. | 사용자 배포에서 선별 제외하되 개발 저장소에 보존. 특히 `STUDY_NOTES.md`와 Phase 1~5 증거는 보존한다. 일반 사용자 첫 화면은 루트 README와 설치·실행·Scene 제작 안내로 좁힌다. |
| 19 | `README.md` · 추적 | 현재 사용자 진입점이지만 137행은 옛 예제로, 142행부터는 B-10 중심 사용법으로, 198행은 옛 계획으로 안내한다. 실제 장치 공용 프로필의 `profile_name`은 `P2`다. | README는 유지하고 이 세 안내를 함께 갱신하는 것이 옛 Markdown을 일괄 삭제하는 것보다 배포 효과가 크다. [현재 README](../README.md) |

## 3. 실제 `workbench_runs/`에서 남길 것과 정리할 것

다음은 현재 존재하는 최상위 항목 **20개 전부**다. 모두 Git 무시 대상이다. 크기는 각각을 독립적으로 잰 근삿값이라 하드링크가 있는 행을 단순 합산하면 전체 사용량과 달라진다.

| 번호 | 경로 (`workbench_runs/` 기준) | 크기 | 실행 연결 및 로컬 결정 |
|---|---|---:|---|
| 20 | `scenes/` | 2,741 MiB | **전체 보존.** 현재 프로젝트는 `colorblock-pickplace`. 아래 두 등록 Revision, `input/evidence.yaml`, 캡처·로컬 자산, Candidate 원본, HTML 및 연결된 이미지·시트를 보존한다. |
| 21 | `devices/`, `robot_rigs/`, `object_assets/` | 0.13 / 46.38 / 9.50 MiB | **전체 보존.** `so-101-device`의 P2·Side K·Precision·장치 설정, `so101_wrist_cam`, 공용 자산 9 ID·16버전 및 `.versions/`가 있다. |
| 22 | `capture/`, `calibration/`, `real_sim/` | 290.82 / 23.80 / 294.84 MiB | **보존.** Scene 폴더 밖의 촬영·보정 세션·Real/Sim 실행 기록도 사용자 데이터다. |
| 23 | `source/`, `annotation/`, `datagen/`, `dataset/` | 37.71 / 84.53 / 82.87 / 61.08 MiB | **전체 보존.** 원본, 어노테이션, 생성된 에피소드, 학습용 Dataset은 서로 다른 단계 산출물이다. `far`, `v2`, `replay` 등의 이름만으로 중복 판정할 수 없다. |
| 24 | `policy/`, `evaluation/`, `curation/` | 2,364 / 120.58 / 0.05 MiB | **보존.** `train_002/checkpoints/040000`은 저장된 Sim Eval YAML의 입력이다. 앞선 체크포인트와 `last` 링크, Curation 선택도 보존한다. |
| 25 | `scripts/` | 0.16 MiB | **보존.** 5개 단계의 Recipe·학습 JSON 29개. `source/test_demo1.yaml`도 Scene을 고정한 저장 Recipe다. 루트의 옛 `examples/`와 구별한다. |
| 26 | `runtime/` | 822.42 MiB | **현재 PC에서는 보존.** `runtime/qt/bin/python3.11`은 UI 실행기의 기본 Python이다. `reconstruction.yaml`은 Builder가 워크스페이스에서 조회한다. 배포본에서는 새 환경을 설치하거나 `QT_PYTHON`·`BACKEND_PYTHON`을 지정한다. [UI 실행기](../run_workbench_ui.sh) · [Builder 설정 로더](../real2sim_builder/src/real2sim_builder/files.py) |
| 27 | `.assets/` | 276.62 MiB | **보존.** 파일 소유권 이관에 사용하는 공용 저장소로, 같은 inode를 가리키는 다른 파일명이 많다. 하나의 경로를 제거해도 다른 경로에서 앞으로 이 자산을 찾을 수 있다는 보장은 없다. [자산 이관 코드](../robot_learning_workbench/src/robot_learning_workbench/scene_migration.py) |
| 28 | `.review/`, `review_bundles/` | 약 8 KiB / 1.57 MiB | `.review/981d47ebed6144e2ba3047986e99c1e8`은 조사 시 비어 있었다. Curation 종료 후 이 빈 폴더는 정리 가능. `review_bundles/agent-real2sim-gemini-review-dc8688f.zip`은 과거 리뷰 시점의 코드·지침 묶음이므로 전달 사본이 더 필요 없을 때 정리한다. |
| 29 | `diagnostics/` | 4.38 GiB, 하위 94곳 | **선별 정리.** 테스트용 복사본, 실제 보정 증거, 모델, 렌더, UI 캡처, 과거 데이터셋이 한곳에 있다. 아래 표의 경로 단위로 판정한다. |

### 현재 프로젝트와 학습 자료에서 확인한 연결

| 번호 | 실제로 읽은 자료 | 보존 이유 |
|---|---|---|
| 30 | `colorblock-pickplace/project.yaml` 및 `exports/{refit_001-fingertip-contact-review,refit_001-cup-ids}/` | 현재 등록된 Revision은 **이 두 개**다. 각각 `scene.json`, `manifest.json`, `scene.xml`, `scene_base.xml`, `scene.usda`, `effective_calibration.json`이 있다. `refit_001-cup-ids`는 현재 Recipe에, `refit_001-fingertip-contact-review`는 Real/Sim 관측 테스트에 지정돼 있다. 과거 대화의 `refit_001-modular-isaac-mujoco`는 현재 등록 목록에 없다. [실제 테스트](../robot_learning_workbench/tests/test_real_sim_observation.py) |
| 31 | `scratch/agent/{auto_003,refit_001}/evidence/index.html`, 각 Candidate의 `workspace/validated.json` 및 Scene `input/` | 두 HTML은 모두 존재한다. HTML 한 파일만 남기면 연결된 비교 그림을 잃는다. `input/captures/session_20261130_05`의 매니페스트 11건과 `real_sim_20261130_01`의 6건도 보존 대상이다. |
| 32 | 저장 Recipe가 가리키는 데이터 흐름 | `source/red_to_cup_1_10` → `annotation/red_to_cup` → `datagen/red_to_cup_50`. 학습 Recipe는 `dataset/red_to_cup_50_lerobot`과 `scripts/train/red_to_cup_50_act_workers4.json`을 읽어 `policy/train_002`에 저장한다. 평가 Recipe는 그중 `040000`을 읽어 `evaluation/train_002_act_cup_1`에 기록한다. |

### diagnostics 안에서 정확히 어디까지 지울 수 있는가

| 번호 | 경로 (`workbench_runs/diagnostics/` 기준) | 판정 |
|---|---|---|
| 33 | 아래 목록의 **16개 하위 디렉터리** | 내부에 pytest의 `test_…` 작업 구조가 남은 복사본이다. 17,282개 파일·링크 항목, 고유 블록 약 303 MiB 중 **이 그룹만 점유하는 블록 약 151 MiB**. 테스트를 종료했고 과거 fixture 재현이 필요 없으면 로컬 삭제 후보. 부모 폴더의 리포트·원본은 별개다. |
| 34 | `publish-auto005-b10.99E23c/`, `auto005-robot-kinematics/isaac-probe/rig/` | **개발 증거로 보존.** 레거시 재생 테스트가 세 결과 파일과 URDF를 찾는다. 여기 있는 `so101_with_camera.urdf`의 실제 SHA가 당시의 모델 SHA와 일치했다. 제거하면 로컬 검증이 skip될 수 있다. |
| 35 | `markerless-optional.CRmAK9/` 약 761 MiB, `photo-alignment-5nurSQ/` 약 524 MiB, `capture-joint-ruuDx9/` 약 431 MiB, `initial-alignment-SdwEnc/` 약 392 MiB, `photo-overlay-32ovow/` 약 388 MiB | 큰 과거 실험이지만 결과·사진·렌더·픽스처가 섞였다. **부모 폴더 통삭제 보류.** 33번에서 특정한 자식만 먼저 정리한다. |
| 36 | `red-to-far-pipeline.eU5DTD/`, `ui-audit/`, `ui-audit-redesign/`, `cup-id-migration.eU0J3C/`, `so101-appearance-B1hlxf/` 및 그 밖의 diagnostics | 과거 파이프라인 데이터, 요청해 남긴 UI 캡처, 컵 이름 이관, 로봇 외관 검증이 포함된다. 사용자 배포에서 제외하고 로컬 보존한다. 본문 검색에서 현재 참조를 찾지 못했다는 이유만으로 유일한 결과물을 지우지 않는다. |
| 37 | 각 단계의 `.workbench-runs/`, `.workbench-output-*`, `.staging`, writer/등록 lock | 기록·출력 예약·동시 쓰기·복구에 쓰일 수 있다. **일괄 삭제 대상에서 제외.** 진행 중인 프로세스와 해당 실행 종료 기록을 함께 확인해야 한다. [실행 소유권 코드](../robot_learning_workbench/src/robot_learning_workbench/run.py) |

33번의 경로는 아래와 같다. 중괄호는 지정한 하위 이름만 줄여 쓴 표기다.

```text
agent-live-bl5eRU/{final-fixtures,focused-fixtures}
markerless-base-first-final.AB0OoS/fixture
markerless-base-first.sMcn38/{final-fixture,fixture}
markerless-check.z6FHhq/pytest
markerless-optional-final.Kzaexc/fixture
markerless-optional.CRmAK9/{final-fixture,focused-fixture}
markerless-release.O4gSPl/pytest
markerless-side-only-final.qREdNq/fixture
markerless-side-only.O7GxF4/{final-fixture,pytest}
markerless-verification.n9JE8F/pytest
markerless-whole-body-final.IcsZcM/fixture
markerless-whole-rigid.86rrTG/fixture
```

## 4. 삭제 전에 지켜야 하는 코드·문서·테스트 경계

| 번호 | 대상 | 현재 소비자와 제거 영향 | 결정 |
|---|---|---|---|
| 38 | `real2sim_builder/agent/{AGENTS.md,WORKSPACE.md}`, `real2sim_builder/CODEX_SCENE_GUIDE.md` | 세 파일은 Builder wheel의 data-files다. 새 Candidate에서 `WORKSPACE.md`를 찾아 격리된 작업공간의 Agent 지침으로 복사한다. | **제품에 포함.** 루트 `AGENTS.md`, `SCENE_RULES.md`, `AUTO_SCENE_FITTING.md`, 개발용 `.agents/skills/verify-real2sim/`도 개발 저장소에 유지한다. [패키지 선언](../real2sim_builder/pyproject.toml) · [작업공간 구성](../real2sim_builder/src/real2sim_builder/agent_workspace.py) |
| 39 | `scene_contract/`, `real2sim_builder/`, `robot_learning_workbench/`의 제품 소스·패키지 선언, `run_workbench_ui.sh`, `task_modules.yaml` | Scene 해석·제작, Workbench UI/CLI, Prepare와 작업 함수 등록에 필요하다. | **제품에 포함.** SimVLA를 제공하는 배포에는 `lerobot_policy_simvla/`도 포함한다. 별도 기능인 `adapters/{ros2,system_id}/`는 지원 범위에 따라 따로 묶을 수 있다. |
| 40 | `THIRD_PARTY_NOTICES.md`, `real2sim_builder/third_party/`, Mimic의 `generation/reference/`, SimVLA의 라이선스·NOTICE·upstream | Builder가 제3자 고지를 패키징하고 Workbench Mimic은 reference 구현을 사용한다. | 해당 구성요소 배포 시 함께 보존. 저장소 루트에는 별도 `LICENSE` 파일이 보이지 않으므로 외부 공개 전 프로젝트 자체의 라이선스 표기는 따로 결정한다. [현재 고지](../THIRD_PARTY_NOTICES.md) |
| 41 | `test_device_effective_calibration.py`, `test_pipeline_effective_calibration.py`의 `auto_005` 재생 | 전자는 옛 Scene 경로의 로컬 증거가 없으면 skip한다. 후자는 34번 진단 번들도 탐색한다. 같은 테스트 파일 안에 현재 장치 복원·정역변환·Side 광학 검증도 있다. | B-10 **로컬 재생 케이스**를 폐기할 때만 별도로 결정한다. 테스트 파일 전체나 P2가 함께 쓰는 보정 모듈은 보존한다. [장치 테스트](../robot_learning_workbench/tests/test_device_effective_calibration.py) · [파이프라인 테스트](../robot_learning_workbench/tests/test_pipeline_effective_calibration.py) |
| 42 | `test_agent_workspace.py`, `test_agent_mujoco_pipeline.py`, `test_gripper_only.py`, `test_device_registration.py` 안의 B-10 이름 | 합성 프로필을 사용해 GL 초기화·패키지 바인딩·장치 운용·명령 제한 같은 현재 계약을 시험한다. 실장치 P2 프로필과 Side K는 `devices/so-101-device/effective_calibration.json`에서 확인했다. | 이름 일괄 치환·삭제 제외. 옛 실험 재생과 현재 동작을 검증하는 fixture를 분리해서 판단한다. |
| 43 | Workbench `data/{workflow_migration.py,_legacy_workflow_pins.py}`, `tests/fixtures/datagen_workflow_history.json` | Native dataset 이어쓰기·다른 출력으로 재개 시 기존 생산자 지문을 비교한다. 현재 보존 중인 Source·Annotation·Datagen 대표 런 3개의 `run.json`도 버전 필드 없이 `workflow_code`를 기록한 형식이다. | 호환 계층과 [계약 회귀 테스트](../robot_learning_workbench/tests/test_workflow_contract_migration.py)를 보존한다. JSON fixture는 개발 테스트 전용이다. [비교 코드](../robot_learning_workbench/src/robot_learning_workbench/data/workflow_migration.py) · [실제 소비자](../robot_learning_workbench/src/robot_learning_workbench/data/native.py) |
| 44 | Builder `workspace_fingerprints.py`의 `_LEGACY_V1`, `accepts_validation_receipt()` | 저장된 Candidate의 검증 영수증 재사용에 관여한다. `auto_003`, `refit_001` 두 영수증에는 `validation_contract_version`이 없다. | 파일·기존 영수증 보존. 오래된 SHA를 무조건 통과시키는 변경은 무결성 계약을 바꾼다. [판정 코드](../real2sim_builder/src/real2sim_builder/workspace_fingerprints.py) · [Agent 회귀 테스트](../real2sim_builder/tests/test_agent_workspace.py) |
| 45 | `engines/mujoco/{model,control,state}.py` 및 `robot/calibration.py` | 전자는 Builder의 `native_mujoco` 구현을 기존 import 경로로 노출한다. 후자는 현재 Source·Isaac·정책·Precision UI·기록 코드가 `JOINTS`, `load_profile` 등을 읽는 진입점이다. | **제품에 포함.** 줄 수가 작고 compatibility라고 적혀 있어도 제거하면 import가 깨질 수 있다. [모델 진입점](../robot_learning_workbench/src/robot_learning_workbench/engines/mujoco/model.py) · [보정 진입점](../robot_learning_workbench/src/robot_learning_workbench/robot/calibration.py) |
| 46 | `docs/evidence/` 중 테스트가 경로로 지목하는 그룹 | 확인한 이름은 `b01`, `b02`, `b03`, `hardware-read-gripper`, `e01-v8-collision`, `mujoco-workflows`, `simulation-engine`, `simulation-workflows`, `random-placement`, `p01-rollout`, `architecture-completion`, `l03-lerobot`, `learning-bundle`, `workbench-expansion`이다. 예를 들어 Precision은 URDF와 카메라 probe를 읽으며 Native Dataset 테스트는 모듈을 불러올 때 JSON을 연다. | **개발 사본 보존.** 일반 사용자에게 3 GiB를 보낼 필요는 없다. 로컬에서 없애려면 해당 테스트를 작은 독립 fixture로 바꾸고 `check.py`의 관련 선택을 확인한다. [Precision 테스트](../robot_learning_workbench/tests/test_precision_calibration.py) · [Dataset 테스트](../robot_learning_workbench/tests/test_native_dataset.py) · [Datagen 테스트](../robot_learning_workbench/tests/test_datagen_workflows.py) |

**구형 자료의 실제 호환 범위.** 30~32번 자료를 읽기 전용으로 열어 현재 코드의 지문 판정만 별도로 호출했다. 두 Candidate의 검증 영수증은 모두 `accepts_validation_receipt() == False`였다. 대표 런 `source/red_to_cup_1_10`, `annotation/red_to_cup`, `datagen/red_to_cup_50`도 현재의 구버전 서명 허용표에서 strict·append 모두 일치하지 않았다. 이는 **기존 검증 결과를 신뢰해 재개할 수 있는지**에 관한 판정이다. 이 검사만으로 발행된 Scene을 열 수 없다거나 기록된 에피소드를 학습에 쓸 수 없다고 결론 내릴 수 없다. 실제 이어쓰기와 후보 재실행은 이번 조사에서 수행하지 않았다. 재현·이관 근거가 되는 원본을 보존한다.

## 배포 준비 순서

배포본에서 사용자가 열 문서는 우선 [설치·시작 README](../README.md), [Scene 제작·정합 흐름](../real2sim_builder/AUTO_SCENE_FITTING.md), [외부 자산·환경 요구사항](external-assets.md), [제3자 고지](../THIRD_PARTY_NOTICES.md)로 좁힐 수 있다. 배포 시점의 UI와 맞춰 첫 세 문서를 한 차례 갱신한다. 예를 들어 [과거 Pipeline UI 문서](pipeline-script-ui.md)는 편집기를 흰색으로 설명하고 Real Evaluation을 `observe_only`로 한정한다. 이 문서는 구현 기록으로 남기고 새 사용자 안내에서는 현재 Recipe와 실행 모드에 맞는 설명을 제공하는 편이 정확하다. [현재 모드 계약](../robot_learning_workbench/src/robot_learning_workbench/recipe.py)

1. **로컬 공간 확보.** VS Code를 종료한 뒤 05번을, 관련 테스트를 종료한 뒤 06~08번과 33번의 지정 경로를 정리한다. 09번의 데이터 캐시와 34번의 보정 증거는 이 범위에서 분리한다.
2. **사용자에게 보이는 문서 정리.** 13~16번에서 구버전 안내를 걷어내면서 루트 README·SPEC·출처 고지의 링크를 갱신한다. 설치와 실행, 장치 등록, Scene 만들기·정합, Source Demo 이후 파이프라인에 필요한 안내를 남긴다. 기존 개인 Recipe를 예제로 공개하려면 로컬 절대경로와 장치 식별자를 별도로 정리해야 한다.
3. **배포물을 별도로 구성.** 제품 패키지, 실행기, `task_modules.yaml`, Builder Agent 지침·기술 가이드, 라이선스와 사용자 안내를 포함한다. 개인 `workbench_runs/`, `docs/evidence/`, IDE DB, 검증용 wheel과 실험 산출물은 제외한다. 이 중 상당수는 이미 `.gitignore` 대상이지만 전체 작업 폴더를 zip으로 묶으면 그대로 들어간다. 반대로 Git 추적된 옛 문서·테스트는 Git 추적 파일만 묶어도 포함된다. 패키지를 실제로 설치한 깨끗한 환경에서 시작하는지 확인하는 것이 다음 배포 점검이다.

**조사 범위와 한계.** Git 추적·미추적·무시 상태, 실제 디렉터리와 파일 크기, 심볼릭 링크·하드링크, 소스 import, 문서 링크, 테스트 안의 경로, 프로젝트·Recipe·런 메타데이터를 대조했다. `.git/`, 가상환경 내부 소스 및 제3자 내부 소스는 제외했고 설치 환경의 위치와 점유 용량은 확인했다. diagnostics 외부에서 그 안의 개별 폴더명을 가리키는 경로를 찾는 추가 탐색에는 일반 텍스트 메타데이터 4,341개를 사용했다. 20 MiB 초과 파일 10개와 HDF5·USDC 등 바이너리 내부 경로, 외부 프로그램·개인 스크립트의 참조까지 확인한 결과는 아니다. 크기는 시점별 근삿값이며 하드링크 그룹의 회수 추정은 그룹 밖에 파일명이 남은 inode를 제외했다. 이번 작업은 조사와 이 문서 작성까지이며 패키지 빌드, 테스트, 장치 구동, 데이터 삭제·수정은 수행하지 않았다.
