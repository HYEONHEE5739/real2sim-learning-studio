# Codebase Audit — Prioritized Execution Tasks (`TASKS.md`)

- **기준 커밋 / 브랜치:** `6458b77` (`feat/agent-real2sim`)
- **원칙:**
  - 각 항목은 Codex가 독립적으로 수정·검증할 수 있는 단위로 구성함.
  - 기존 데이터 포맷·외부 계약·라이브러리 버전을 유지하며, `AGENTS.md` 규칙에 따라 범위가 지정된 테스트(`.agents/skills/verify-real2sim/scripts/check.py`의 기능 키 또는 `--test 파일[::테스트]`)로 완료를 검증함.
  - 실물 로봇 구동 및 외부 API/라이브 Codex 호출 없이 오프라인 픽스처·메모리 디바이스로 검증함.

---

검증 명령은 현재 테스트 모듈을 가리킨다. 아래 통과 건수는 각 작업 당시 기록이다.

## P0 — 실물 안전 · 데이터 손상 · 명백한 버그 (`BUG-*`)

### P0-01. 실물 로봇 Teleoperation 안전 게이트 보강 (URDF unwrap 반전, 무램프 점프, 부분 캘리브레이션 차단)
- [x] **관련 Issue:** `BUG-001` ACCEPTED, `BUG-002` ACCEPTED, `BUG-007` ACCEPTED
- **수정 대상 파일:**
  - `robot_learning_workbench/src/robot_learning_workbench/robot/calibration.py`
  - `robot_learning_workbench/src/robot_learning_workbench/robot/supervised.py`
  - `robot_learning_workbench/src/robot_learning_workbench/robot/session_devices.py`
  - `robot_learning_workbench/src/robot_learning_workbench/robot/real_sim.py`
- **선행 조건:** 없음
- **완료 검증 테스트:**
  - `python3 .agents/skills/verify-real2sim/scripts/check.py --test robot_learning_workbench/tests/test_calibration_contract.py --test robot_learning_workbench/tests/test_supervised_teleop.py --test robot_learning_workbench/tests/test_qt_device.py --test robot_learning_workbench/tests/test_recipe_preparation.py`
  - 신규 회귀 테스트 포함: `wrist_roll` `anchor_raw=-30°`에서 `+161°` 입력 시 반대 극한 반전 방지, 초기 편차 초과/급변위 슬루 제한, 5축 부분 프로필 시작 거부.
  - 지정 3개 파일과 관련 모의 장치·세션 테스트를 합쳐 75건 통과, 3건 실패. 추가·갱신한 회귀 14건은 모두 통과했다.
  - 실패 3건은 변경 전 `47d9a52`에서도 재현했다. Fake Native 기록 2건은 격리된 `/dev`에서 저장된 포트를 같은 경로로 해석하지 못했고, 추가 Real/Sim 통합 테스트 1건은 Native Pose에서 물리 스텝이 0인 상태에서 `physics_steps > 0`을 기대했다.
  - 구현과 검증 범위는 [P0-01 학습 노트](STUDY_NOTES.md#p0-01--so-101-실물-teleoperation-시작과-추종-한계)에 정리했다.

### P0-02. E-Stop/취소/예외 시 안전 정지·토크 소유 추적 및 `PolicyActuation` 스텝 교집합 개선
- [x] **관련 Issue:** `BUG-003` ACCEPTED, `BUG-008` ACCEPTED
- **수정 대상 파일:**
  - `robot_learning_workbench/src/robot_learning_workbench/robot/devices.py`
  - `robot_learning_workbench/src/robot_learning_workbench/robot/supervised.py`
  - `robot_learning_workbench/src/robot_learning_workbench/robot/live.py`
- **선행 조건:** `P0-01`과 동일 파일(`supervised.py`) 수정 → 순차 진행 권장
- **완료 검증 테스트:**
  - `python3 .agents/skills/verify-real2sim/scripts/check.py --test robot_learning_workbench/tests/test_device_lifecycle.py --test robot_learning_workbench/tests/test_supervised_teleop.py --test robot_learning_workbench/tests/test_calibration_contract.py --test robot_learning_workbench/tests/test_mujoco_workflows.py --test robot_learning_workbench/tests/test_mujoco_evaluation.py`
  - 신규 회귀 테스트 포함: 토크 인가 직후 실패 시 능동 정지(`Goal_Position=Present_Position`)/안전 해제 및 `torque_commands` 집계, 중력 처짐(0.04 rad) 하 `PolicyActuation.send()` 정상 수렴.
  - 지정 3개 파일 70건 통과. Real Eval과 Teleop 활성화·스레드 경계까지 포함해 총 98건 통과, 신규 회귀 8건 통과. 실물 포트 미사용.
  - 공유 정지 결과가 Scene Prepare·Real/Sim의 ACK와 보고서에도 반영된다. 상세 근거는 [P0-02 학습 노트](STUDY_NOTES.md#p0-02--실물-제어-정지와-정책-추종)에 기록했다.

### P0-03. 실물 정책 30Hz 주기 보정, `gripper_trial`/`offline` 왜곡 보정, 추론 스레드 및 녹화 정리
- [x] **관련 Issue:** `BUG-009` ACCEPTED, `BUG-010` ACCEPTED, `BUG-013` ACCEPTED, `BUG-014` ACCEPTED
- **수정 대상 파일:**
  - `robot_learning_workbench/src/robot_learning_workbench/robot/live.py`
  - `robot_learning_workbench/src/robot_learning_workbench/robot/offline.py`
  - `robot_learning_workbench/src/robot_learning_workbench/robot/devices.py`
- **선행 조건:** `P0-02` 이후 진행 권장 (`live.py`, `devices.py` 충돌 방지)
- **완료 검증 테스트:**
  - `python3 .agents/skills/verify-real2sim/scripts/check.py --test robot_learning_workbench/tests/test_device_lifecycle.py --test robot_learning_workbench/tests/test_real_policy.py`
  - 신규 회귀 테스트 포함: `CameraReader.close()` 스레드 생존 중 `disconnect()` 미호출, `execute=True` ~30Hz 주기 유지, `gripper_trial()` `rectify_rgb` 및 200ms 신선도 검사, `BaseException` 시 `recording.close()` 호출.
  - 지정 파일 35건, 관련 경로와 신규 회귀를 포함한 집중 테스트 118건을 통과했다. 15 ms 모의 추론에서 명령 간격 중앙값은 52.13 ms에서 33.39 ms로 줄었다. 실물 포트 미사용.
  - [P0-03 학습 노트](STUDY_NOTES.md#p0-03--real-eval-제어-주기-카메라-입력과-작업자-정리)

### P0-04. P2 프로필 일관성 수정 (Workbench `pipeline_profile`, System ID `load_rig`, ROS 2 `/tf` & LeRobot 크래시, `sim_to_real` 수렴)
- [x] **관련 Issue:** `BUG-011` ACCEPTED, `BUG-012` ACCEPTED, `BUG-034` ACCEPTED, `BUG-039` ACCEPTED, `BUG-040` ACCEPTED
- **수정 대상 파일:**
  - `robot_learning_workbench/src/robot_learning_workbench/robot/effective_profile.py`
  - `robot_learning_workbench/src/robot_learning_workbench/robot/configuration.py`
  - `robot_learning_workbench/src/robot_learning_workbench/robot/live.py`
  - `robot_learning_workbench/src/robot_learning_workbench/robot/offline.py`
  - `robot_learning_workbench/src/robot_learning_workbench/data/review.py`
  - `adapters/system_id/mujoco_replay.py`
  - `adapters/ros2/export_episode.py`
- **선행 조건:** 없음 (`P0-03`과 `live.py`/`offline.py` 병합 주의)
- **완료 검증 테스트:**
  - `python3 .agents/skills/verify-real2sim/scripts/check.py --test robot_learning_workbench/tests/test_mujoco_model.py --test robot_learning_workbench/tests/test_mujoco_workflows.py --test robot_learning_workbench/tests/test_real_policy.py --test robot_learning_workbench/tests/test_qt_workflow.py --test robot_learning_workbench/tests/test_calibration_contract.py --test robot_learning_workbench/tests/test_ros2_bridge.py`
  - 지정 38건 통과, 신규 회귀 8건 포함. 관련 라이브·그리퍼·장치 프로필 53건 추가 통과. 과거 Scene과 당시 장치 구성이 필요한 기존 테스트 1건은 건너뛰었다. 보관된 `auto_005` 원본 적합값으로 10포즈를 별도로 재생해 최대 역변환 왕복 오차 `7.31e-7 rad`를 확인했다.
  - [P0-04 학습 노트](STUDY_NOTES.md#p0-04--관절-보정-출처-장치-식별과-ros-2-재생)

### P0-05. 250ms 이벤트 스로틀링 정합성 (세션 `tick` 누락 해소 + UI 수동 어노테이션 `step`/`mark` 동기화)
- [x] **관련 Issue:** `BUG-015` ACCEPTED, `BUG-016` ACCEPTED
- **수정 대상 파일:**
  - `robot_learning_workbench/src/robot_learning_workbench/robot/session.py`
  - `robot_learning_workbench/src/robot_learning_workbench/robot/scene_observation.py`
  - `robot_learning_workbench/src/robot_learning_workbench/robot/precision.py`
  - `robot_learning_workbench/src/robot_learning_workbench/run.py`
  - `robot_learning_workbench/src/robot_learning_workbench/ui/workflow.py`
- **선행 조건:** 없음
- **완료 검증 테스트:**
  - `python3 .agents/skills/verify-real2sim/scripts/check.py --test robot_learning_workbench/tests/test_engine_boundaries.py --test robot_learning_workbench/tests/test_runner_protocol.py --test robot_learning_workbench/tests/test_isaac_workflows.py --test robot_learning_workbench/tests/test_capture_sessions.py --test robot_learning_workbench/tests/test_qt_workflow.py --test robot_learning_workbench/tests/test_script_contracts.py`
  - 지정 61건과 관련 집중 테스트 20건 통과. 모의 Capture 관측 9건 중 2건을 250 ms 경계에 따라 저장했고, Qt에서 `pause` → `step` → `mark` 및 이전 에피소드의 지연 ACK 격리를 검증했다.
  - [P0-05 학습 노트](STUDY_NOTES.md#p0-05--세션-진행-기록과-수동-어노테이션-동기화)

### P0-06. Agent Workspace Stop 무시(`InterruptedError`) 및 Replay 영수증 선기록 Bricking 수정
- [x] **관련 Issue:** `BUG-004` ACCEPTED, `BUG-005` ACCEPTED, `BUG-026` ACCEPTED, `BUG-050` ACCEPTED
- **수정 대상 파일:**
  - `real2sim_builder/src/real2sim_builder/agent_workspace.py`
  - `real2sim_builder/src/real2sim_builder/codex_cli.py`
  - `real2sim_builder/src/real2sim_builder/evidence.py`
  - `real2sim_builder/src/real2sim_builder/project.py`
  - `real2sim_builder/src/real2sim_builder/visual_evidence.py`
  - `real2sim_builder/src/real2sim_builder/candidate.py`
  - `real2sim_builder/src/real2sim_builder/initialization.py`
  - `real2sim_builder/src/real2sim_builder/files.py`
  - `real2sim_builder/src/real2sim_builder/object_assets.py`
  - `real2sim_builder/src/real2sim_builder/cli.py`
- **선행 조건:** 없음
- **완료 검증 테스트:**
  - `python3 .agents/skills/verify-real2sim/scripts/check.py --level quick agent-reconstruction`
  - `python3 .agents/skills/verify-real2sim/scripts/check.py --test real2sim_builder/tests/test_agent_workspace.py --test real2sim_builder/tests/test_codex_cli.py --test real2sim_builder/tests/test_object_assets.py`
  - QUICK 24건 통과. 지정 3개 파일 99건을 포함해 저장·비교 기록·지지 관계·패키지 호환 집중 테스트 163건 통과. QUICK과 집중 테스트에는 중복 케이스가 있다.
  - [P0-06 학습 노트](STUDY_NOTES.md#p0-06--scene-제작-중단-저장-복구와-산출물-무결성)

### P0-07. Builder 구조 검증(`validation.check`), Export(`offwidth`, USD), 렌더러(Isaac/Blender) 및 캘리브레이션 버그 수정
- [x] **관련 Issue:** `BUG-006` ACCEPTED, `BUG-027` ACCEPTED, `BUG-028` ACCEPTED, `BUG-029` ACCEPTED, `BUG-030` ACCEPTED, `BUG-031` ACCEPTED, `BUG-032` ACCEPTED, `BUG-051` PARTIAL
- **수정 대상 파일:**
  - `real2sim_builder/src/real2sim_builder/validation.py`
  - `real2sim_builder/src/real2sim_builder/reconstruction.py`
  - `real2sim_builder/src/real2sim_builder/capture.py`
  - `real2sim_builder/src/real2sim_builder/observations.py`
  - `real2sim_builder/src/real2sim_builder/cli.py`
  - `real2sim_builder/src/real2sim_builder/calibration/markerless.py`
  - `real2sim_builder/src/real2sim_builder/calibration/geometry.py`
  - `real2sim_builder/src/real2sim_builder/calibration/camera.py`
  - `real2sim_builder/src/real2sim_builder/isaac_render.py`
  - `real2sim_builder/src/real2sim_builder/rendering.py`
  - `real2sim_builder/src/real2sim_builder/exporters/mjcf_articulation.py`
  - `real2sim_builder/src/real2sim_builder/exporters/usd.py`
  - `real2sim_builder/src/real2sim_builder/export.py`
  - `real2sim_builder/src/real2sim_builder/ui_refit_inputs.py`
- **선행 조건:** 없음
- **완료 검증 테스트:**
  - `python3 .agents/skills/verify-real2sim/scripts/check.py --level quick native-export`를 실행하고 같은 방식으로 `initial-alignment`, `precision-alignment`를 각각 검사한다.
  - `python3 .agents/skills/verify-real2sim/scripts/check.py --test real2sim_builder/tests/test_builder_export.py --test real2sim_builder/tests/test_builder_calibration.py --test real2sim_builder/tests/test_capture_sensor_contract.py`
  - QUICK 13건(2 / 8 / 3) 통과. 지정 3개 파일 83건을 포함해 집중 테스트 229건 통과. 실제 MuJoCo 1280×720 렌더, 실제 Blender 라벨, OpenUSD와 모의 Replicator의 카메라 교체를 확인했다.
  - `BUG-051`의 Isaac 종료 순서 변경 제안은 설치된 Isaac Lab의 STOP 구독 해제 순서를 확인해 `REJECTED`로 판정했다. 나머지 세부 항목을 수정했다. [P0-07 학습 노트](STUDY_NOTES.md#p0-07--캡처-식별-카메라-검증과-native-렌더export)

### P0-08. 데이터 무결성·누수 차단·학습 안정성 수정 (`EXDEV`, `source_lineage`, `nonfinite_step`, 원자적 LeRobot 발행, 핸들/FPS/CFR/provenance)
- [x] **관련 Issue:** `BUG-017`, `BUG-018`, `BUG-019`, `BUG-020`, `BUG-048`, `BUG-049`
- **수정 대상 파일:**
  - `robot_learning_workbench/src/robot_learning_workbench/data/real_evaluation.py`
  - `robot_learning_workbench/src/robot_learning_workbench/data/native.py`
  - `robot_learning_workbench/src/robot_learning_workbench/data/lerobot.py`
  - `robot_learning_workbench/src/robot_learning_workbench/data/curation.py`
  - `robot_learning_workbench/src/robot_learning_workbench/data/review.py`
  - `robot_learning_workbench/src/robot_learning_workbench/data/quality.py`
  - `robot_learning_workbench/src/robot_learning_workbench/data/validation.py`
  - `robot_learning_workbench/src/robot_learning_workbench/data/revisions.py`
  - `robot_learning_workbench/src/robot_learning_workbench/learning/validate.py`
  - `robot_learning_workbench/src/robot_learning_workbench/learning/train.py`
- **선행 조건:** 없음
- **완료 검증 테스트:**
  - `python3 .agents/skills/verify-real2sim/scripts/check.py --test robot_learning_workbench/tests/test_dataset_publication.py --test robot_learning_workbench/tests/test_learning_training.py --test robot_learning_workbench/tests/test_curation_lineage.py`
  - 지정 4개 파일 36건과 신규 회귀 27건을 포함한 집중 테스트 157건 통과. 공식 학습 집중 검증과 `git diff --check` 통과.
  - `BUG-049`의 관리형 `test` 분할 추가 제안은 현재 `train/val` 계약을 근거로 `REJECTED`로 판정했다. [P0-08 학습 노트](STUDY_NOTES.md#p0-08--데이터-발행-검증-세트-독립성-학습-체크포인트)

### P0-09. Isaac/MuJoCo 시뮬레이션 엔진·Run·Recipe 버그 및 패리티 수정
- [x] **관련 Issue:** `BUG-021`, `BUG-022`, `BUG-023`, `BUG-024`, `BUG-025`, `BUG-043`, `BUG-044`, `BUG-045`, `BUG-046`, `BUG-047`
- **수정 대상 파일:**
  - `robot_learning_workbench/src/robot_learning_workbench/engines/isaac/{datagen,evaluation,source,annotation}.py`
  - `robot_learning_workbench/src/robot_learning_workbench/engines/mujoco/{source,evaluation,placement_worker}.py`
  - `robot_learning_workbench/src/robot_learning_workbench/data/recording.py`
  - `robot_learning_workbench/src/robot_learning_workbench/tasks/{pick_place,evaluation,placement,registry}.py`
  - `robot_learning_workbench/src/robot_learning_workbench/run.py`
  - `robot_learning_workbench/src/robot_learning_workbench/recipe.py`
  - `robot_learning_workbench/src/robot_learning_workbench/scene_migration.py`
- **선행 조건:** `P0-05`와 `run.py` 병합 주의
- **완료 검증 테스트:**
  - `python3 .agents/skills/verify-real2sim/scripts/check.py --test robot_learning_workbench/tests/test_learning_policy.py --test robot_learning_workbench/tests/test_mujoco_evaluation.py --test robot_learning_workbench/tests/test_native_dataset.py --test robot_learning_workbench/tests/test_isaac_evaluation.py --test robot_learning_workbench/tests/test_mujoco_workflows.py --test robot_learning_workbench/tests/test_task_registry.py --test robot_learning_workbench/tests/test_engine_recording_parity.py --test robot_learning_workbench/tests/test_mujoco_placement.py --test robot_learning_workbench/tests/test_isaac_workflows.py --test robot_learning_workbench/tests/test_dataset_publication.py --test robot_learning_workbench/tests/test_pick_place.py --test robot_learning_workbench/tests/test_recipe_preparation.py --test robot_learning_workbench/tests/test_runner_protocol.py --test robot_learning_workbench/tests/test_scene_catalog.py`
  - 지정 파일 175건 및 신규 회귀 37건을 포함한 집중 테스트 394건과 `git diff --check` 통과.
  - 구형 Isaac Random의 fresh worker당 1회 동작과 종료 관측 근거가 없는 경우의 `unknown` 판정을 유지했다. [P0-09 학습 노트](STUDY_NOTES.md#p0-09--시뮬레이션-실행-경계-배치와-native-기록)

### P0-10. `scene_contract`, 패키징 의존성, ROS 2 `rosbag_bridge`, SimVLA `image_mask` 및 로봇 세션 핸들 정리
- [x] **관련 Issue:** `BUG-033`, `BUG-035`, `BUG-041`, `BUG-042`, `BUG-052`
- **수정 대상 파일:**
  - `scene_contract/src/scene_contract/{naming,container_geometry,package}.py`
  - `real2sim_builder/src/real2sim_builder/ui.py`
  - `robot_learning_workbench/pyproject.toml`
  - `adapters/ros2/rosbag_bridge.py`
  - `lerobot_policy_simvla/src/lerobot_policy_simvla/upstream/{flow_v1,flow_v2}.py`
  - `robot_learning_workbench/src/robot_learning_workbench/robot/{render_transport,render_worker,session,real_sim,teleop_loop,sdk_calibration,scene_observation,devices}.py`
- **선행 조건:** `P0-05` 이후 `session.py`/`scene_observation.py` 순차 진행 권장
- **완료 검증 테스트:**
  - `python3 .agents/skills/verify-real2sim/scripts/check.py --test scene_contract/tests/test_storage_names.py --test scene_contract/tests/test_container_geometry.py --test scene_contract/tests/test_scene_package.py --test robot_learning_workbench/tests/test_ros2_bridge.py --test robot_learning_workbench/tests/test_learning_policy.py --test robot_learning_workbench/tests/test_device_lifecycle.py --test robot_learning_workbench/tests/test_capture_sessions.py`
  - 지정 7개 파일 171건과 신규 회귀 41건을 포함한 집중 테스트 총 323건과 `git diff --check` 통과.
  - 로컬 프로세스 그룹 종료, Linux 가상 시리얼 포트의 배타 열기, ROS 2 메시지 직렬화, MuJoCo 워커 경계를 검증했다. [P0-10 학습 노트](STUDY_NOTES.md#p0-10--패키지-경계-관측제어-자원-ros-2-및-simvla)

### P0-11. Qt Studio UI 크래시·교착·리소스 누수·상태 고착 일괄 수정
- [x] **관련 Issue:** `BUG-036`, `BUG-037`, `BUG-038`, `BUG-053`
- **수정 대상 파일:**
  - `robot_learning_workbench/src/robot_learning_workbench/ui/{app,session_client,session_page,real_sim_page,object_library,scene_inputs,workflow,snapshot_table,pipeline_settings,curation,review_client,review_worker,source_settings,source_page,recipe_editor,device_setup,plots}.py`
- **선행 조건:** `P0-05`와 `ui/workflow.py` 순차 진행 권장
- **완료 검증 테스트:**
  - `python3 .agents/skills/verify-real2sim/scripts/check.py --level quick ui-integration`
  - `python3 .agents/skills/verify-real2sim/scripts/check.py --test robot_learning_workbench/tests/test_qt_shell.py --test robot_learning_workbench/tests/test_script_contracts.py --test robot_learning_workbench/tests/test_qt_workflow.py --test robot_learning_workbench/tests/test_mujoco_workflows.py --test robot_learning_workbench/tests/test_calibration_contract.py --test robot_learning_workbench/tests/test_isaac_workflows.py --test robot_learning_workbench/tests/test_qt_capture.py --test robot_learning_workbench/tests/test_qt_real_sim.py --test robot_learning_workbench/tests/test_qt_device.py`
  - 지정 두 범위 44건과 신규 회귀 22건을 포함한 집중 테스트 총 92건 및 `git diff --check` 통과.
  - 폐기된 `ui-integration` 테스트 이름을 현재 Refit 선택·재개 테스트로 교체했다. [P0-11 학습 노트](STUDY_NOTES.md#p0-11--studio-ui의-명령종료편집-복구)

---

## P1 — 확인된 성능 병목 · 리소스 누수 (`PERF-*`)

### P1-01. MuJoCo `mujoco.Renderer`/EGL 슬롯 재사용 + 순수 FK `mj_kinematics` 전환 + IK/메시 핫루프 최적화
- [x] **관련 Issue:** `PERF-001`, `PERF-014`
- **수정 대상 파일:**
  - `robot_learning_workbench/src/robot_learning_workbench/engines/mujoco/{source,annotation,datagen,evaluation}.py`
  - `robot_learning_workbench/src/robot_learning_workbench/generation/mimic.py`
  - `robot_learning_workbench/src/robot_learning_workbench/tasks/placement.py`
  - `real2sim_builder/src/real2sim_builder/validation.py`
- **선행 조건:** `P0-09` 완료 권장
- **완료 검증 테스트:**
  - `python3 .agents/skills/verify-real2sim/scripts/check.py --level quick native-simulation`
  - `python3 .agents/skills/verify-real2sim/scripts/check.py --test robot_learning_workbench/tests/test_learning_policy.py --test robot_learning_workbench/tests/test_mujoco_evaluation.py --test robot_learning_workbench/tests/test_native_dataset.py --test robot_learning_workbench/tests/test_isaac_evaluation.py --test robot_learning_workbench/tests/test_placement_geometry.py`
  - 지정 검사 51건과 신규 회귀 4건을 포함한 집중 테스트 182건 및 `git diff --check` 통과. 별도의 과거 B01 재현 2건은 원본 입력 HDF5 누락으로 최종 집계에서 제외했다.
  - RTX 4060에서 동일한 Side/Wrist 8쌍의 렌더 구간을 1,842.5 ms에서 267.5 ms로 줄였다. RGB와 합성 물리 검증의 수치 출력이 일치했다. [P1-01 학습 노트](STUDY_NOTES.md#p1-01--mujoco-렌더러-재사용과-기구학충돌-검증-비용)

### P1-02. Isaac 스텝 루프 GPU→CPU 동기화 스톰 제거, 비관측 RGB 복사 스킵, 리셋 중복 제거
- [x] **관련 Issue:** `PERF-002`, `PERF-014`
- **수정 대상 파일:**
  - `robot_learning_workbench/src/robot_learning_workbench/engines/isaac/{state,annotation,mdp,env_cfg,source,datagen,evaluation}.py`
  - `robot_learning_workbench/src/robot_learning_workbench/tasks/pick_place.py`
- **선행 조건:** `P0-09` 완료 권장
- **완료 검증 테스트:**
  - `python3 .agents/skills/verify-real2sim/scripts/check.py --test robot_learning_workbench/tests/test_pick_place.py --test robot_learning_workbench/tests/test_learning_policy.py --test robot_learning_workbench/tests/test_mujoco_evaluation.py --test robot_learning_workbench/tests/test_native_dataset.py --test robot_learning_workbench/tests/test_isaac_evaluation.py`
  - 지정 91건과 신규 회귀 8건을 포함한 오프라인 집중 테스트 210건 및 `git diff --check` 통과.
  - RTX 4060의 합성 16환경에서 스텝 후 샘플이 14.16 → 2.99 ms로 줄었다. 실제 Isaac 2환경에서 초기 배치 리셋 4 → 2회와 관절·물체 상태 일치를 확인했다. [P1-02 학습 노트](STUDY_NOTES.md#p1-02--isaac-관측-전송과-에피소드-리셋)

### P1-03. SimVLA 학습/추론 CUDA 동기화·CPU EMA 병목·VRAM 메가배치 해소 및 정책 추론 디바이스/동기화 개선
- [x] **관련 Issue:** `PERF-003`, `PERF-004`, `PERF-017` (실측 후 배치 추론 여부 결정), `PERF-018`
- **수정 대상 파일:**
  - `lerobot_policy_simvla/src/lerobot_policy_simvla/upstream/{flow_v1,flow_v2}.py`
  - `lerobot_policy_simvla/src/lerobot_policy_simvla/{modeling_simvla,train}.py`
  - `robot_learning_workbench/src/robot_learning_workbench/learning/{policy,validate}.py`
- **선행 조건:** `P0-10` (`flow_v1`/`flow_v2` `image_mask` 수정) 완료
- **완료 검증 테스트:**
  - `python3 .agents/skills/verify-real2sim/scripts/check.py --test robot_learning_workbench/tests/test_learning_policy.py`
  - 지정 30건과 신규 회귀 9건을 포함한 집중 테스트 87건 및 `git diff --check` 통과.
  - RTX 4060에서 합성 누적 배치의 추가 VRAM 225.0 → 56.3 MiB. 실제 ACT 4환경 가중치 공유와 동시 배치 후보를 계측했다. 축소 SimVLA v2의 CUDA 학습·체크포인트 재개와 변경 전후 출력 일치를 확인했다. [P1-03 학습 노트](STUDY_NOTES.md#p1-03--simvla-마이크로배치와-정책-추론-메모리)

### P1-04. 실시간 Teleoperation 핫루프 해싱/SysFS 제거, 카메라/프리뷰 중복 복사 제거, `run.py` 멀티-env `fsync` 병합
- [x] **관련 Issue:** `PERF-005` (PARTIAL), `PERF-013` (ACCEPTED), `PERF-015` (ACCEPTED · 카메라/프리뷰 구간)
- **수정 대상 파일:**
  - `robot_learning_workbench/src/robot_learning_workbench/robot/{supervised,devices,calibration,render_transport}.py`
  - `robot_learning_workbench/src/robot_learning_workbench/run.py`
- **선행 조건:** `P0-01`, `P0-05` 완료
- **완료 검증 테스트:**
  - `python3 .agents/skills/verify-real2sim/scripts/check.py --test robot_learning_workbench/tests/test_supervised_teleop.py --test robot_learning_workbench/tests/test_engine_boundaries.py --test robot_learning_workbench/tests/test_runner_protocol.py --test robot_learning_workbench/tests/test_isaac_workflows.py --test robot_learning_workbench/tests/test_capture_sessions.py`
  - 지정 테스트와 신규 회귀 4건을 포함한 집중 테스트 165건 및 `git diff --check` 통과. SDK 모의 장치에서 기존 목표값과 중복 전송 억제 결과가 일치한다.
  - 매 틱 USB 식별을 유지하면서 중복 검사와 파일 해싱을 줄였다. 16환경의 안정 구간에서 진행률 `fsync`는 초당 256회에서 16회로 감소했고, Sim 프리뷰는 동일 RGB를 전달했다. [P1-04 학습 노트](STUDY_NOTES.md#p1-04--teleop-신원-검사-프리뷰-진행-기록-쓰기)

### P1-05. 데이터 I/O 최적화 ($O(N^2)$ 카탈로그 재스캔 제거, LeRobot 비디오 seek, HDF5 재오픈 제거, `quality.py` 벡터화)
- [x] **관련 Issue:** `PERF-006` (PARTIAL), `PERF-007` (ACCEPTED), `PERF-015` (ACCEPTED · 데이터 구간)
- **수정 대상 파일:**
  - `robot_learning_workbench/src/robot_learning_workbench/data/{publication,native,lerobot,curation,review,quality,validation}.py`
- **선행 조건:** `P0-08` 완료
- **완료 검증 테스트:**
  - `python3 .agents/skills/verify-real2sim/scripts/check.py --test robot_learning_workbench/tests/test_curation_lineage.py --test robot_learning_workbench/tests/test_dataset_publication.py`
  - 지정 테스트, 신규 회귀 9건, MuJoCo Source·워커·ROS 2 읽기 계약을 포함한 집중 테스트 96건 및 `git diff --check` 통과.
  - 합성 발행 60건의 기존 HDF5 재열기 5,490회 → 1회. 실제 LeRobot 영상 후반 구간의 디코드 368 → 118프레임 및 PTS·통계 일치. [P1-05 학습 노트](STUDY_NOTES.md#p1-05--native-발행-lerobot-영상-탐색-품질-검사-io)

### P1-06. Real2Sim Builder 성능 최적화 (`_workspace_files` 가지치기, `codex_cli` 배치 flush, 렌더/FK/검증 캐싱, ROS 2/Scene Package 중복 읽기 제거)
- [x] **관련 Issue:** `PERF-008` (ACCEPTED), `PERF-009` (ACCEPTED), `PERF-010` (PARTIAL), `PERF-016` (ACCEPTED), `PERF-018` (PARTIAL · Builder 범위)
- **수정 대상 파일:**
  - `real2sim_builder/src/real2sim_builder/{agent_workspace,codex_cli,rendering,isaac_render,reconstruction,automation,capture,project,scene,export,cameras}.py`
  - `real2sim_builder/src/real2sim_builder/calibration/{geometry,markerless}.py`
  - `adapters/ros2/export_episode.py`
  - `scene_contract/src/scene_contract/package.py`
- **선행 조건:** `P0-06`, `P0-07` 완료
- **완료 검증 테스트:**
  - `python3 .agents/skills/verify-real2sim/scripts/check.py agent-reconstruction`
  - `python3 .agents/skills/verify-real2sim/scripts/check.py native-export`
  - `python3 .agents/skills/verify-real2sim/scripts/check.py --test scene_contract/tests/test_scene_package.py --test robot_learning_workbench/tests/test_ros2_bridge.py`
  - 신규 회귀 10건을 포함한 집중 테스트 334건, Agent QUICK 24건, Native Export QUICK 2건 및 `git diff --check` 통과. RGB·실루엣·FK 일치, 동일 Revision의 Capture별 검증 재사용과 SHA 실패 경계를 확인했다. [P1-06 학습 노트](STUDY_NOTES.md#p1-06--builder-작업공간-정합-렌더-패키지-검증-io)

### P1-07. Qt Studio & Builder UI 메인 스레드 블로킹 및 유휴 타이머 최적화
- [x] **관련 Issue:** `PERF-011`, `PERF-012`, `PERF-017` (`ReviewPlot`/`PlacementEditor`)
- **수정 대상 파일:**
  - `robot_learning_workbench/src/robot_learning_workbench/ui/{workflow,session_client,real_sim_page,snapshot_table,asset_viewport,collision_wireframe,session_results,learning,pipeline_settings,device_setup,review_client,dataset_input,plots,placement_editor}.py`
  - `real2sim_builder/src/real2sim_builder/{ui,ui_refit_inputs}.py`
- **선행 조건:** `P0-11` 완료
- **완료 검증 테스트:**
  - `python3 .agents/skills/verify-real2sim/scripts/check.py --test robot_learning_workbench/tests/test_mujoco_model.py --test robot_learning_workbench/tests/test_qt_native_integration.py --test robot_learning_workbench/tests/test_qt_shell.py --test robot_learning_workbench/tests/test_mujoco_placement.py --test robot_learning_workbench/tests/test_script_contracts.py`
  - 신규 회귀 12건 포함 집중 테스트 122건 및 `git diff --check` 통과. 명령 ACK와 늦게 도착하는 종료 코드, 썸네일과 로그 갱신, 실제 Scene의 읽기 전용 3D 배치 왕복을 확인했다. [P1-07 학습 노트](STUDY_NOTES.md#p1-07--qt-유휴-타이머와-studio-화면-갱신-비용)

---

## P2 — 점진적 모듈화 · 중복 제거 (`ARCH-*`)

### P2-01. `real2sim_builder` ↔ `robot_learning_workbench` 양방향 순환 의존성 해소
- [x] **관련 Issue:** `ARCH-001`
- **수정 대상 파일:**
  - `scene_contract/src/scene_contract/` (신규 소형 계약 모듈: SO-101 `JOINTS`, URDF 해석, P2 `EffectiveJointCalibration`/`GravityTorques`/`PrecisionMapper` 순수 수학 이관)
  - `robot_learning_workbench/src/robot_learning_workbench/robot/{calibration,effective_profile}.py` (하위 호환 re-export 유지)
  - `real2sim_builder/src/real2sim_builder/{agent_workspace,automation,capture,export,registration,calibration/markerless,calibration/side_lock,exporters/mjcf,exporters/mjcf_articulation}.py`
- **선행 조건:** `P0-04`, `P0-06`, `P0-07` 완료
- **완료 검증 테스트:**
  - AST 정적 검사로 `real2sim_builder -> robot_learning_workbench` import 0건 확인
  - `python3 .agents/skills/verify-real2sim/scripts/check.py agent-reconstruction`
  - `python3 .agents/skills/verify-real2sim/scripts/check.py native-export`
  - `python3 .agents/skills/verify-real2sim/scripts/check.py --test scene_contract/tests/test_scene_package.py --test robot_learning_workbench/tests/test_mujoco_model.py --test robot_learning_workbench/tests/test_mujoco_workflows.py --test robot_learning_workbench/tests/test_real_policy.py --test robot_learning_workbench/tests/test_qt_workflow.py`
  - 역방향 import 25 → 0건. 신규 회귀 7건 포함 집중 테스트 298건 통과와 로컬 B-10 샘플 부재 1건 스킵. Agent QUICK 24건, Native Export QUICK 2건 및 Native 파서 2건 통과. [P2-01 학습 노트](STUDY_NOTES.md#p2-01--builder와-workbench의-패키지-의존성-분리)

### P2-02. MuJoCo ↔ Isaac 공통 단계 헬퍼 추출로 엔진 패리티 구조화
- [x] **관련 Issue:** `ARCH-002`
- **수정 대상 파일:**
  - `robot_learning_workbench/src/robot_learning_workbench/engines/common.py` (신규)
  - `robot_learning_workbench/src/robot_learning_workbench/engines/mujoco/{source,annotation,datagen,evaluation}.py`
  - `robot_learning_workbench/src/robot_learning_workbench/engines/isaac/{source,annotation,datagen,evaluation}.py`
  - `robot_learning_workbench/src/robot_learning_workbench/recipe.py` (`code_names` 반영)
- **선행 조건:** `P0-09`, `P1-01`, `P1-02` 완료
- **완료 검증 테스트:**
  - `python3 .agents/skills/verify-real2sim/scripts/check.py --test robot_learning_workbench/tests/test_learning_policy.py --test robot_learning_workbench/tests/test_mujoco_evaluation.py --test robot_learning_workbench/tests/test_native_dataset.py --test robot_learning_workbench/tests/test_isaac_evaluation.py --test robot_learning_workbench/tests/test_recipe_preparation.py --test robot_learning_workbench/tests/test_placement_geometry.py --test robot_learning_workbench/tests/test_mujoco_placement.py --test robot_learning_workbench/tests/test_mujoco_datagen.py --test robot_learning_workbench/tests/test_isaac_workflows.py`
  - 지정 테스트 65건을 포함한 오프라인 집중 테스트 143건 통과. 공용 코드 SHA 고정, 기존 이어 수집, Annotation 수동 이벤트와 그리퍼 기록 계약을 확인했다. [P2-02 학습 노트](STUDY_NOTES.md#p2-02--mujoco와-isaac-실행-단계의-공통-규칙)

### P2-03. 거대 God-Module 점진 분리 (`agent_workspace`, `rendering`, `run`, `recipe`, `tasks/placement`)
- [x] **관련 Issue:** `ARCH-003` ACCEPTED
- **수정 대상 파일:**
  - `real2sim_builder/src/real2sim_builder/{agent_workspace,automation,visual_evidence,rendering}.py` (+ 추출 모듈 `fitting_scores.py`, `workspace_inputs.py`, `submission_compiler.py`)
  - `robot_learning_workbench/src/robot_learning_workbench/{run,recipe,tasks/placement}.py` (+ 추출 모듈 `ipc.py`, `preview.py`, `tasks/geometry2d.py`)
- **선행 조건:** `P0-06`, `P0-09`, `P1-06` 완료 (기존 public 심볼 re-export 유지)
- **완료 검증 테스트:**
  - `python3 .agents/skills/verify-real2sim/scripts/check.py agent-reconstruction`
  - `python3 .agents/skills/verify-real2sim/scripts/check.py --test robot_learning_workbench/tests/test_engine_boundaries.py --test robot_learning_workbench/tests/test_runner_protocol.py --test robot_learning_workbench/tests/test_isaac_workflows.py --test robot_learning_workbench/tests/test_recipe_preparation.py --test robot_learning_workbench/tests/test_placement_geometry.py`
  - 지정 검증 106건 포함, 중복 제외 집중 테스트 253건 통과. 실제 Blender 신규·레거시 진입점 및 격리 USDA 출력, Native MuJoCo 렌더, 기존 Workspace·Source 재개를 확인했다. [P2-03 학습 노트](STUDY_NOTES.md#p2-03--scene-제작native-렌더worker-실행-모듈의-책임-분리)

### P2-04. UI-도메인 결합 완화 및 중복 유틸·세션·RPC 클라이언트 통합
- [x] **관련 Issue:** `ARCH-004` ACCEPTED, `ARCH-006` PARTIAL
- **수정 대상 파일:**
  - `robot_learning_workbench/src/robot_learning_workbench/ui/{recipe_editor,jobs,operations,pipeline_settings,source_settings,session_page,real_sim_page,review_client,placement_editor}.py`
  - `robot_learning_workbench/src/robot_learning_workbench/robot/{session,real_sim,session_devices,scene_observation,live}.py`
  - `real2sim_builder/src/real2sim_builder/{files,observations,project,scene,object_assets,capture,capture_archive,visual_evidence,exporters/mjcf,exporters/mjcf_articulation}.py`
  - `adapters/{ros2/contract.py,system_id/records.py}`
- **선행 조건:** `P0-11`, `P1-07` 완료
- **완료 검증 테스트:**
  - `python3 .agents/skills/verify-real2sim/scripts/check.py ui-integration`
  - `python3 .agents/skills/verify-real2sim/scripts/check.py --test robot_learning_workbench/tests/test_qt_shell.py --test robot_learning_workbench/tests/test_qt_workflow.py --test robot_learning_workbench/tests/test_ros2_bridge.py --test robot_learning_workbench/tests/test_calibration_contract.py --test robot_learning_workbench/tests/test_mujoco_model.py`
  - Studio·어댑터 89건, UI QUICK 3건, Builder 93건, 세션·재개 99건 통과. 두 출력 경계의 SHA와 기존 Workspace·Source 재개를 확인했다. [P2-04 학습 노트](STUDY_NOTES.md#p2-04--studio-ui-경계와-공용-검증통신-유틸리티)

### P2-05. `data/` 레이어 경계 정리, SimVLA v1/v2 중복 통합, `adapters/ros2` 패키지화 및 데드 코드 정리
- [x] **관련 Issue:** `ARCH-005`, `ARCH-007`, `ARCH-008`, `ARCH-009`
- **수정 대상 파일:**
  - `robot_learning_workbench/src/robot_learning_workbench/data/{native,lerobot,curation,lineage,recording,real_evaluation}.py` (+ `io_primitives.py`, `video_io.py`)
  - `robot_learning_workbench/src/robot_learning_workbench/learning/smol_compat.py`
  - `lerobot_policy_simvla/src/lerobot_policy_simvla/upstream/{transformer_v1,transformer_v2,flow_v1,flow_v2}.py` (`state_dict` 키 불변 유지)
  - `adapters/ros2/{__init__.py,export_episode.py,rosbag_bridge.py}`
  - `ARCH-009` 확정 데드 코드 대상 파일 (`candidate.py`, `capture_archive.py` 등)
- **선행 조건:** `P0-08`, `P1-03`, `P1-05` 완료
- **완료 검증 테스트:**
  - `python3 .agents/skills/verify-real2sim/scripts/check.py --test robot_learning_workbench/tests/test_learning_policy.py --test robot_learning_workbench/tests/test_dataset_publication.py --test robot_learning_workbench/tests/test_ros2_bridge.py`
  - 지정·신규 집중 테스트 59건과 변경 전 SimVLA 코드 직접 대조 3건 통과. Native 재개 시 기존 세그먼트 SHA와 프로듀서 검증을 확인했다. ROS 2 직접·모듈 실행의 도움말을 대조했다.
  - 추가 검사에서 302건 통과, 25건 실패. 같은 격리 환경의 변경 전 코드에서도 동일한 25건이 실패했다. 오래된 외부 데이터 경로, 격리 파일시스템의 hardlink 가정, 기존 테스트 픽스처·스키마 문제를 확인했다. [P2-05 학습 노트](STUDY_NOTES.md#p2-05--native-데이터-경계-simvla-공통-연산-ros-2-모듈-진입점)
