# Codebase Audit — Architecture, Modularity & Performance Report

- **기준 커밋 / 브랜치:** `6458b77` (`feat/agent-real2sim`)
- **코드베이스 규모:** 5개 소스 루트, ~200개 소스 파일, 총 **50,576 LOC**
  - `scene_contract/src`: 6 files (978 LOC)
  - `real2sim_builder/src`: 45 files (18,824 LOC)
  - `robot_learning_workbench/src`: 135 files (27,402 LOC)
  - `adapters/{ros2,system_id}`: 11 files (1,353 LOC)
  - `lerobot_policy_simvla/src`: 10 files (1,721 LOC)

---

## 1. 전체 모듈 의존성 및 데이터·실행 흐름 요약

### 1.1 패키지 간 실제 의존성 그래프 (AST 전수 분석 결과)

정적 AST 분석 결과 **최상위(top-level) 모듈 순환 import는 0건**이나, 함수 내부 지연(lazy) import를 포함하면 `real2sim_builder`와 `robot_learning_workbench` 사이에 **강한 양방향 패키지 순환 의존성**(23개 역방향 import vs 134개 정방향 import)이 존재하며, **65개 모듈이 하나의 거대 순환 SCC(Strongly Connected Component)**로 묶여 있다.

```mermaid
flowchart TD
    SC["scene_contract/src (978 LOC)\nScene Schema · Frames · Container · Naming"]
    R2S["real2sim_builder/src (18,824 LOC)\nAgent Workspace · Calib · Render · Export"]
    RLW["robot_learning_workbench/src (27,402 LOC)\nRun · Recipe · Robot(P2) · Engines · Data · Learning · UI"]
    SIMVLA["lerobot_policy_simvla/src (1,721 LOC)\nSimVLA v1/v2 Policy · Flow Matching · Train"]
    ADP["adapters/ (1,353 LOC)\nROS 2 Bridge · System ID Replay"]

    R2S -->|"23 imports"| SC
    RLW -->|"57 imports"| SC
    RLW -->|"134 imports"| R2S
    R2S -.->|"23 REVERSE imports (ARCH-001)"| RLW
    RLW -->|"2 imports"| SIMVLA
    ADP -->|"15 imports"| RLW
    ADP -->|"4 imports"| R2S
    ADP -->|"2 imports"| SC
```

> **내부 소규모 순환 SCC (지연 import 포함):**
> - `scene_contract.package` ↔ `scene_contract.transforms`
> - `robot_learning_workbench.robot.scene_observation` ↔ `robot_learning_workbench.robot.snapshots`
> - `real2sim_builder.automation` ↔ `real2sim_builder.agent_workspace` ↔ `real2sim_builder.visual_evidence`

### 1.2 End-to-End 데이터 및 실행 파이프라인

```mermaid
flowchart LR
    A["1. Scene Prepare & Capture\nreal2sim_builder/capture.py\nworkbench/robot/scene_observation.py"] --> B["2. Agent Real2Sim & Refit\nreal2sim_builder/automation.py\nreal2sim_builder/agent_workspace.py\nreal2sim_builder/codex_cli.py"]
    B --> C["3. Immutable Native Export\nreal2sim_builder/export.py\nexporters/{mjcf,mjcf_articulation,usd,isaac_robot}.py\nscene_contract/package.py"]
    C --> D["4. Source / Annotate / Mimic DataGen\nworkbench/recipe.py · run.py\nengines/{mujoco,isaac}/*.py\ngeneration/mimic.py · tasks/placement.py"]
    D --> E["5. Native HDF5 · Curation · LeRobot\ndata/{native,curation,revisions,lerobot,lineage}.py\nui/{curation,review_client,review_worker}.py"]
    E --> F["6. Train (ACT / SmolVLA / SimVLA)\nlearning/{train,policy,smol_compat}.py\nlerobot_policy_simvla/modeling_simvla.py"]
    F --> G["7. Sim Eval · Real Eval (P2)\nengines/{mujoco,isaac}/evaluation.py\nrobot/{live,supervised,devices,calibration,effective_profile}.py"]
    C --> H["8. ROS 2 & System ID\nadapters/ros2/{export_episode,rosbag_bridge}.py\nadapters/system_id/{cli,mujoco_replay}.py"]
    G --> H
```

| 계층 | 핵심 엔트리/모듈 | 역할 및 데이터 경계 |
| --- | --- | --- |
| **Scene 계약** | `scene_contract/src/scene_contract/{package,transforms,objects,container_geometry,naming}.py` | 불변 Scene 패키지(`scene.json`, `manifest.json`, `calibration.json`), 프레임 그래프, 볼록 컨테이너 기하 |
| **Real2Sim Builder** | `real2sim_builder/src/real2sim_builder/{automation,agent_workspace,codex_cli,capture,observations,export,rendering,isaac_render,validation}.py` | 격리 `workspace/work` Codex 실행, 관측/FK 결합, Blender/MuJoCo/Isaac 비교 렌더, MJCF/USD 발행 |
| **Workbench 오케스트레이션** | `robot_learning_workbench/src/robot_learning_workbench/{cli,recipe,run,commands,attempt_progress,scene_preparation}.py` | Recipe 검증/코드 해시 봉인, 워커 프로세스 관리, 파일 기반 명령/이벤트 IPC(250ms 스로틀), mmap PPM 프리뷰 |
| **실물 로봇 & P2 보정** | `robot_learning_workbench/src/robot_learning_workbench/robot/{calibration,effective_profile,devices,supervised,live,session,real_sim,render_transport}.py` | SO-101 6축 라디안 매핑, P2 중력·오프셋 정/역변환, LeRobot 0.4.1 시리얼/카메라 제어, Live/Teleop/Real-Sim |
| **시뮬레이션 & Mimic** | `engines/mujoco/*.py`, `engines/isaac/*.py`, `tasks/{placement,pick_place,registry}.py`, `generation/mimic.py` | MuJoCo(NVIDIA EGL) / Isaac Lab 병렬 실행, 충돌 인식 배치 플래너, SE(3) Mimic + Pinocchio IK |
| **데이터 & 학습** | `data/{native,lerobot,curation,review,revisions,lineage,validation,publication,video}.py`, `learning/{train,policy,validate,experiment,smol_compat}.py`, `lerobot_policy_simvla/` | 트랜잭션 Native HDF5/MP4, 계보 보호 분할, LeRobot v3 구체화, ACT/SmolVLA/SimVLA 학습 및 추론 |
| **Studio Qt UI** | `robot_learning_workbench/src/robot_learning_workbench/ui/{app,workflow,session_page,real_sim_page,curation,placement_editor,operations,session_operations}.py` | Qt6 메인 프로세스 + `BackendJob`(`QProcess`) 분리 아키텍처, `run_workbench_ui.sh` 듀얼 인터프리터 런처 |
| **외부 어댑터** | `adapters/ros2/{export_episode,rosbag_bridge,contract}.py`, `adapters/system_id/{cli,mujoco_replay,analysis,records,report}.py` | Native HDF5 → ROS 2 rosbag2/RViz2 변환 및 P2 기반 실물-MuJoCo System ID 리플레이 |

---

## 2. Performance & Resource Optimization (`PERF-001` ~ `PERF-018`)

> 코드상 명확히 확인된 병목(`CONFIRMED`)과 워크로드/하드웨어 조건에 따른 실측이 필요한 후보(`HYPOTHESIS`)를 엄격히 구분한다.

### PERF-001: 에피소드마다 `mujoco.Renderer` 및 EGL/OpenGL 컨텍스트 생성·파괴 반복
- **신뢰도:** CONFIRMED (심각도: High)
- **파일:라인:** `robot_learning_workbench/src/robot_learning_workbench/engines/mujoco/source.py:57,222`, `engines/mujoco/annotation.py:143`, `engines/mujoco/datagen.py:66`, `engines/mujoco/evaluation.py:48`
- **현재 문제:** 4개 MuJoCo 단계 모두 에피소드 단위 함수 내부에서 `with mujoco.Renderer(model, height=480, width=640) as renderer:`를 매번 생성·해제한다(해상도도 `b.height, b.width` 대신 하드코딩). 100-attempt DataGen/Eval 실행 시 EGL 컨텍스트 초기화와 GPU 메시/텍스처 업로드가 100회 반복되며 병렬 `ThreadPoolExecutor` 스레드에서도 중복 발생한다.
- **개선 방향:** 워커/env 슬롯당 1개의 `mujoco.Renderer(model, height=b.height, width=b.width)`를 생성해(`threading.local` 또는 슬롯 컨텍스트) 에피소드 간 재사용하고 `finally:`에서 한 번만 닫는다.
- **변경 위험도:** Low — EGL 컨텍스트는 생성 스레드에 바인딩되므로 스레드당 1개 재사용 원칙만 지키면 안전하다.

### PERF-002: Isaac 스텝 루프 내 대량 GPU→CPU 동기화 스톰, 비관측 RGB 복사, $O(N^2)$ 코너 변환
- **신뢰도:** CONFIRMED (심각도: High)
- **파일:라인:** `robot_learning_workbench/src/robot_learning_workbench/engines/isaac/state.py:80-105`, `engines/isaac/annotation.py:21-38`, `tasks/pick_place.py:161-216`, `engines/isaac/mdp.py:48-55`, `engines/isaac/env_cfg.py:312-313`
- **현재 문제:**
  1. `read_sample()`이 `episode_start`/`post_step`/`episode_end` 등 카메라가 불필요한 단계에서도 두 640×480×3 RGB 텐서(~1.84 MB/env)를 포함해 ~15–20회 `.detach().cpu().numpy()`를 동기 실행한다.
  2. `task_sample()`은 개별 `env_index`마다 호출되면서 매번 GPU `corners` 텐서를 새로 할당하고 **전체 `env.num_envs`**에 대해 `subtract_frame_transforms` + `quat_apply`를 수행한 뒤 `N-1`행을 버린다($O(N^2)$).
  3. GPU float32 텐서를 `placement_details()`로 그대로 넘겨 호출당 7–8회 CUDA 스트림 동기화 + `radial_sections_m` CPU→GPU 업로드가 발생하며, 스텝당 4–5회 반복 호출된다.
  4. `validate_post_state()`가 객체별 `bool(torch.isfinite(...).all())` 동기화를 `2 + K`회 수행하고, `RuntimeCamera._update_poses()`가 매 업데이트마다 상수 offset 텐서를 GPU에 재할당한다.
  16-env 기준 스텝당 **1,000회 이상의 동기 CUDA stall**과 ~30 MB/step의 불필요한 PCIe 전송이 발생한다.
- **개선 방향:** `read_sample(..., include_cameras=(phase=='pre_step'))` 분리; `task_sample`은 `[env_index]` 슬라이스 또는 스텝당 1회 배치 계산 후 `(8,3)`/`(3,)` 소형 텐서만 1회 CPU 전송; `validate_post_state`는 GPU 단일 reduction 후 1회 `.item()`; `RuntimeCamera` offset 텐서 캐싱.
- **변경 위험도:** Medium — float32 수치 동일성 검증(`test_pick_place.py`, Isaac parity 테스트) 필요.

### PERF-003: SimVLA 학습/추론의 `B+4`회 CUDA 동기화, 스텝당 >1.2 GB CPU EMA 복사, 전 마이크로배치 VRAM 동시 적재
- **신뢰도:** CONFIRMED (심각도: High)
- **파일:라인:** `lerobot_policy_simvla/src/lerobot_policy_simvla/upstream/flow_v1.py:53,94-98`, `upstream/flow_v2.py:38,71-74`, `modeling_simvla.py:185,223-231`, `train.py:22,34,39,80-91`
- **현재 문제:**
  1. `flow_v1/v2`가 `modeling_simvla.py:171`의 all-ones `image_mask`에 대해서도 매 forward마다 `flat_images[flat_mask]` + `for b in range(B): valid_per_sample[b].item()`으로 `B+1`회 CUDA 동기화를 유발하고, `modeling_simvla.py:185`(`backward` 전 `loss.detach().item()`) 및 `train.py:22,34,39`가 추가 3회 동기화를 일으킨다.
  2. `modeling_simvla.py:223-231`의 EMA `update()`가 매 옵티마이저 스텝마다 전 파라미터(~300M+ → >1.2 GB FP32)를 PCIe로 동기 복사해 단일 스레드 CPU `lerp_`를 수행한다.
  3. `train.py:80-91`의 `accumulated_batches`가 `gradient_accumulation_steps`개 배치를 CPU에서 하나로 concat해 `preprocessor`가 전체 메가배치 이미지(예: 64×2×3×480×640 FP32 ≈ 472 MiB)를 한꺼번에 GPU VRAM에 올린다.
- **개선 방향:** `image_mask.all()` fast-path로 순수 GPU 텐서 뷰 연산 전환, 가중치 누적은 GPU 텐서 유지 및 `.item()` 로깅 지연; EMA는 GPU `torch._foreach_lerp_` 또는 비동기/주기 갱신; 마이크로배치별 `preprocessor` 적용으로 입력 VRAM 절감.
- **변경 위험도:** Medium — 학습 수치/체크포인트 포맷 불변 유지 확인 필요(`test_simvla_policy.py`).

### PERF-004: 비-SimVLA 정책 CPU 추론 강제, 병렬 롤아웃 전체 모델 `deepcopy`, 큐 액션 팝 시 디바이스 전체 `cuda.synchronize`
- **신뢰도:** CONFIRMED (심각도: High)
- **파일:라인:** `robot_learning_workbench/src/robot_learning_workbench/learning/policy.py:40-45,310-319,337`, `learning/validate.py:14`
- **현재 문제:**
  1. `policy.py:337`이 `type == 'simvla'` 외 모든 정책(450M SmolVLA, ACT 등)에 `device='cpu'`를 강제하고, `validate.py:14`는 SimVLA 포함 전 정책에 `device='cpu'`를 강제한다.
  2. `policy.py:45`가 병렬 롤아웃 env마다 전체 정책 번들을 `deepcopy(bundle)`해 가중치 RAM/VRAM이 `N_envs`배로 증폭된다.
  3. `policy.py:311-317`이 단순 큐 팝(`queued_action`) 및 전처리에도 디바이스 전체 `torch.cuda.synchronize(index)`를 호출해 Isaac Sim 렌더 스트림 등 타 CUDA 작업까지 블로킹한다.
- **개선 방향:** 설정된 추론 디바이스(`inference_device`/정책 config) 존중, eval 가중치 공유 + 액션 큐/상태만 복제, 동기화는 `model_forward` 시 스트림 로컬 `torch.cuda.Event`로 한정.
- **변경 위험도:** Medium — `test_policy_requested_device.py` 계약 확인 후 명시적 디바이스 설정 경로와 정합화 필요.

### PERF-005: 30Hz 실시간 Teleoperation 제어 스레드에서 초당 90회 `SysFS` 탐색 + 전체 프로필 JSON/SHA-256 해싱
- **신뢰도:** CONFIRMED (심각도: High)
- **파일:라인:** `robot_learning_workbench/src/robot_learning_workbench/robot/supervised.py:117,119`, `robot/devices.py:101-125,185`, `robot/calibration.py:461-467`
- **현재 문제:** 33ms 주기 `Teleoperation.tick()` 1회당 `_check_identity()`가 3회 호출된다(Leader, Follower, `follower.encode_goal()`). 매 호출마다 Linux `SysFS` 디렉터리 탐색(`verify_serial`), 캘리브레이션 파일 디스크 읽기+SHA-256, `precision_mapper.metadata()['sha256']`(전체 프로필+레퍼런스 `json.dumps(sort_keys=True)` + SHA-256), `motor_specs` 재구성을 수행한다(90회/초).
- **개선 방향:** 불변 매핑 해시/`motor_specs` 캐싱, 파일 검증은 `(mtime_ns, size, inode)` 감시 + `SysFS` 검사 ≤1Hz 스로틀링, `tick()` 내 `encode_goal()`의 중복 `_check_identity()` 제거.
- **변경 위험도:** Low — 연결 시(`hardware=True`) 전체 검증은 유지하고 핫 루프의 중복 계산만 제거.

### PERF-006: 에피소드 커밋마다 전체 Native 카탈로그 HDF5 오픈·gzip 해제·SHA-256 재계산 ($O(N^2)$)
- **신뢰도:** CONFIRMED (심각도: High)
- **파일:라인:** `robot_learning_workbench/src/robot_learning_workbench/data/publication.py:8-10,25,43,68-73`, `data/native.py:173-193`
- **현재 문제:** `publish_annotation`, `publish_generation`, `publish_attempt`가 에피소드 1건 커밋할 때마다 `load_catalog(owner.root)`를 1–2회 호출해 기존 모든 세그먼트의 `segment.json.gz`, `data.hdf5`를 재오픈하고 MP4 `stat` + 전체 SHA-256을 다시 계산한다. 1,000 에피소드 실행 시 수십만 회의 중복 파일 오픈이 발생한다.
- **개선 방향:** `NativeRun` 인스턴스에 불변 발행 완료 세그먼트의 헤더/카운트/다이제스트를 증분 캐싱해 커밋 시 신규 세그먼트만 반영한다.
- **변경 위험도:** Low — 발행 완료된 세그먼트 디렉터리는 불변이므로 `NativeRun` 소유 스코프 내 캐시 일관성이 보장된다.

### PERF-007: `_video_window()`가 seek 없이 프레임 0부터 순차 디코드 ($O(E^2)$ LeRobot v3 샤드 디코딩)
- **신뢰도:** CONFIRMED (심각도: High)
- **파일:라인:** `robot_learning_workbench/src/robot_learning_workbench/data/lerobot.py:185-206`
- **현재 문제:** `curation.py:387`과 달리 `_video_window()`는 `container.seek()`를 호출하지 않고 항상 프레임 0부터 디코딩해 앞선 에피소드 프레임을 전부 버린다. 100개 에피소드가 묶인 LeRobot v3 MP4 샤드를 구체화/병합할 때 ~50배의 불필요한 비디오 디코딩이 발생한다.
- **개선 방향:** `container.seek(int((offset + start / fps) / stream.time_base), stream=stream, backward=True)`로 키프레임 점프 후 목표 구간만 디코드한다.
- **변경 위험도:** Low — `curation.py:387`에 이미 검증된 seek 패턴 존재.

### PERF-008: Agent 턴당 `inputs/`·`preview/` 전체 2회 해싱 후 폐기 + `codex_cli` 이벤트당 `os.fsync()`
- **신뢰도:** CONFIRMED (심각도: High)
- **파일:라인:** `real2sim_builder/src/real2sim_builder/agent_workspace.py:979-986,1675,1706`, `real2sim_builder/src/real2sim_builder/codex_cli.py:88-93`
- **현재 문제:**
  1. `agent_workspace.py:1675,1706`이 `_workspace_files(work)`로 동결된 모든 캡처·영상·URDF·Object Library가 담긴 `inputs/`와 `preview/`까지 재귀 SHA-256 해싱(수백 MB 디스크 읽기)한 뒤 comprehension으로 즉시 버린다.
  2. `codex_cli.py:88-93`의 `event()`가 JSONL 스트림의 매 이벤트 라인마다 `events.json` 전체 리스트를 직렬화하고 temp+`os.fsync()`+`os.replace()`를 수행한다($O(E^2)$ 직렬화 + $O(E)$ fsync).
- **개선 방향:** `_workspace_files(work, exclude_dirs=('inputs', 'preview'))`에서 `os.walk` `dirnames[:]` 인플레이스 가지치기; `codex_cli.py`는 `drain()` 1회 배치 종료 시점에 `events.json`을 한 번만 flush.
- **변경 위험도:** Low.

### PERF-009: Builder 렌더/캘리브레이션 핫루프 병목 (객체별 `cv2.remap`, 뷰별 렌더러 재생성, `least_squares` 내 URDF/MuJoCo 재컴파일)
- **신뢰도:** CONFIRMED (심각도: High)
- **파일:라인:** `real2sim_builder/src/real2sim_builder/rendering.py:605,621,645-690`, `isaac_render.py:136-142`, `reconstruction.py:234`, `calibration/geometry.py:315,432,549,613,766-775`, `calibration/markerless.py:386,771-787,896-924`, `capture.py:512`
- **현재 문제:**
  1. `Renderer.visible_silhouettes()`가 객체 루프 안에서 매번 `np.isin` + 전체 해상도 `cv2.remap`을 수행하고, `IsaacRenderer`는 `visible_silhouettes()`가 없어 객체 수만큼 `mask()`를 반복 호출한다. `depth()`/`mask()` 초기화 시 불필요한 `rgb()` 렌더도 실행한다.
  2. `validate_scene()`(`reconstruction.py:234`)이 `render_views()` 대신 뷰마다 `for_observation()`으로 `MjModel`/EGL 컨텍스트를 새로 컴파일·파괴한다.
  3. `calibration/geometry.py`의 `fit()`/`fit_groups()`/`assess_camera()`가 `least_squares` 잔차 함수 안에서 매 평가·랜드마크마다 `observation_scene()`을 호출해 URDF XML 재파싱 및 `DeviceJointAdapter`(MuJoCo `GravityTorques` 모델 컴파일)를 수천 회 반복한다.
  4. `fit_base_first()`가 고정 관측 마스크의 `edge_points`와 `cKDTree`를 ~100회 매 평가마다 재구축한다.
- **개선 방향:** 세그멘테이션 버퍼를 프레임당 1회만 `cv2.remap` 후 `geom_id -> obj_id` LUT 분배; `validate_scene()`에 `render_views()` 적용; `least_squares` 진입 전 관측별 FK 링크 변환 및 `DeviceJointAdapter` LRU 캐싱; 관측 마스크 `cKDTree` 1회 사전 계산.
- **변경 위험도:** Low–Medium — 수치 불변 캐싱으로 기존 캘리브레이션 결과에 영향 없음.

### PERF-010: 캡처 수 $N$배 중복 패키지/스냅샷/프로젝트 SHA 검증 및 매 `validate()`의 $O(F \times V)$ 메시 볼록성 검사
- **신뢰도:** CONFIRMED (심각도: High)
- **파일:라인:** `real2sim_builder/src/real2sim_builder/automation.py:614-668,767-788,969-972`, `capture.py:644-646,760,909-912`, `project.py:226-255`, `scene.py:96-108,259-265`, `export.py:702-744`
- **현재 문제:** `initial_alignment_source`와 `select_refit_pairs`가 캡처 $N$개 루프 안에서 `verify_package`, `validate(scene)`, `load_snapshots`, `load_robot_rig`를 $N$회 반복하고, `refit_pairs --dataset`은 `load_snapshots`를 3중 호출하며, `Project.signature()`가 단일 `DRAFT_READY` 완료 과정에 7–8회, `Candidate.promote()`에 5회 재호출된다. `scene.py:96-108`은 매 `validate()`마다 Python 루프로 $O(F \times V)$ 메시 볼록성과 전체 자산 SHA를 재검사한다.
- **개선 방향:** 공통 패키지/리그/스냅샷 로딩을 루프 밖으로 호이스팅, 단일 락 스코프 내 `signature` 전달, `(resolved_path, mtime_ns, size)` 기반 메시 볼록성 캐시 및 벡터화.
- **변경 위험도:** Low.

### PERF-011: 완료된 `WorkflowPage`의 영구 30Hz 폴링, 상시 가동 14개 유휴 `QTimer`, Builder UI의 500ms GUI 스레드 PNG 디코드/위젯 덮어쓰기
- **신뢰도:** CONFIRMED (심각도: High)
- **파일:라인:** `robot_learning_workbench/src/robot_learning_workbench/ui/workflow.py:82,231-240,350-428`, `ui/session_client.py:19`, `ui/real_sim_page.py:76,161-176`, `real2sim_builder/src/real2sim_builder/ui.py:33,176-228`
- **현재 문제:** Workbench 실행 시 8개 `WorkflowPage.timer`(34ms) + 5개 `SessionClient.timer`(80ms)가 유휴 상태에서도 상시 기동하며, 완료된 `WorkflowPage`는 `self.handle`을 비우지 않아 **종료 후에도 영구적으로 30Hz 파일 I/O(페이지당 ~250 syscalls/s)**를 지속한다. `RealSimPage.catalog_timer`(1500ms)는 탭이 숨겨져 있어도 glob + `BackendJob` Python 서브프로세스를 스폰한다. Builder `ui.py:176-228`은 500ms마다 GUI 스레드에서 YAML/JSON 재파싱, 3장 PNG 디코드·리사이즈, `setPlainText()`(스크롤/선택 초기화)를 반복한다.
- **개선 방향:** 실행 시작 시 타이머 가동·종료 검증 완료 시 즉시 정지, `hideEvent()`/`showEvent()`에서 카탈로그 폴러 일시 정지, Builder `ui.py`에 `(mtime_ns, size)` 핑거프린트 변경 감지 도입.
- **변경 위험도:** Low.

### PERF-012: Qt 메인 스레드 동기 블로킹 (원본 PNG 메모리 적재, 매 프레임 `glReadPixels`, 로그 전체 재독해, 3–4s `waitForFinished`)
- **신뢰도:** CONFIRMED (심각도: High)
- **파일:라인:** `robot_learning_workbench/src/robot_learning_workbench/ui/snapshot_table.py:84-86`, `ui/asset_viewport.py:149-187,282-292`, `ui/session_results.py:45-53`, `ui/learning.py:22-40`, `ui/pipeline_settings.py:234,265-269`, `ui/device_setup.py:49-56`, `ui/review_client.py:63-70`, `ui/dataset_input.py:55-61`, `real2sim_builder/src/real2sim_builder/ui_refit_inputs.py:81-188`
- **현재 문제:**
  - `SnapshotTable`이 셀마다 `setCellWidget()` + 원본 640×480 `QPixmap`을 메인 스레드에서 디코드·상주시켜 150쌍 기준 ~737 MB RAM/VRAM 점유 및 프리징.
  - `AssetViewport.paintGL()`이 마우스 드래그/줌 매 프레임마다 `grabFramebuffer()`(`glReadPixels` GPU 파이프라인 stall)와 썸네일 재할당을 유발하고, `collision_topology()` 순수 Python 에지 웰딩을 `paintGL()` 안에서 실행.
  - `LossChart.refresh()`가 34ms `poll()`에서 `.official.log` 전체를 바이트 0부터 재독해+정규식 스캔.
  - `session_results` 비교 이미지 생성(SHA-256 + 6 PNG 저장), `pipeline_settings`/`device_setup` 씬·장치 카탈로그 스캔, `review_client`/`dataset_input`의 최대 3–4초 `waitForFinished()`가 모두 GUI 스레드를 멈춘다.
- **개선 방향:** `QImageReader.setScaledSize()` + `QStyledItemDelegate`로 썸네일 경량화; `grabFramebuffer`는 최초 페이로드 로드 1회로 한정; `LossChart`는 바이트 오프셋 증분 tail(≤1–2Hz); 무거운 스캔/이미지 연산은 기존 `BackendJob`으로 오프로드; 워커 종료는 비동기 `terminate()` + 짧은 `QTimer` `kill()`.
- **변경 위험도:** Low–Medium.

### PERF-013: 멀티-env 실행 시 `run.py` per-env 스로틀링에 의한 `os.fsync()` 증폭
- **신뢰도:** CONFIRMED (심각도: Medium)
- **파일:라인:** `robot_learning_workbench/src/robot_learning_workbench/run.py:275-294,480-495`
- **현재 문제:** `_FRAME_PROGRESS_INTERVAL_S = 0.25`가 전역이 아닌 `env_index`별로 적용되고, 통과한 이벤트마다 `_append_event()`가 전역 `RLock` 하에서 4회 동기 `os.fsync()`와 전체 `run.json` 재기록을 수행한다. 16-env 시 최대 64 writes/s = **256 fsync/s**로 시뮬레이션 워커들을 직렬화한다.
- **개선 방향:** 비종료(non-terminal) 진행률 텔레메트리는 전역 0.25s 단위로 병합하고 `fsync`는 명령/커밋/종료 이벤트에만 유지한다.
- **변경 위험도:** Low.

### PERF-014: 시뮬레이션 리셋·FK·IK·메시 검증의 불필요한 계산
- **신뢰도:** CONFIRMED (심각도: Medium)
- **파일:라인:** `engines/isaac/{source,datagen,evaluation,state}.py`, `engines/mujoco/source.py:80`, `generation/mimic.py:406-426`, `tasks/placement.py:331-340`, `real2sim_builder/src/real2sim_builder/validation.py:547-562`
- **현재 문제:**
  - Isaac 에피소드 리셋 시 `env.reset()` 직후 `reset_placements()` → `restore_episode()`가 `env.reset()` + `sim.forward()` + `scene.update()`를 2–3중 반복.
  - `engines/mujoco/source.py:80`과 `validation.py:547-562`(`physics_probe`)가 순수 기구학(`xpos`/`xmat`)만 필요한 곳에서 충돌·솔버 포함 `mj_forward()`를 매 스텝 실행.
  - `SO101Kinematics.inverse_kinematics()`가 200회 IK 반복 내부에서 매번 `getJointId(name)` 문자열 조회를 수행.
  - `tasks/placement.py:340`의 `_convex_mesh()`가 `list`인 `directed`에 대해 `in` 멤버십 검사로 $O(E^2)$ 탐색 수행.
- **개선 방향:** `restore_episode(..., reset_first=False)` 옵션 추가; 순수 FK 구간은 `mujoco.mj_kinematics()` 사용; `SO101Kinematics.__init__`에서 `v_indices`/`lower`/`upper` 캐싱; `directed_set = set(directed)` 전환.
- **변경 위험도:** Low.

### PERF-015: 카메라·프리뷰 고대역폭 중복 복사/해싱 및 에피소드당 HDF5/`LeRobotDataset` 다중 재오픈
- **신뢰도:** CONFIRMED (심각도: Medium)
- **파일:라인:** `robot/devices.py:444,460`, `robot/render_transport.py:82-100`, `data/{curation,review,quality,validation,lerobot}.py`
- **현재 문제:** `CameraReader._run()`과 `nearest()`가 매 프레임 이중 `.copy()`(~110 MB/s)를 수행하고, `RenderProcess._read()`가 일회성 실시간 프리뷰를 매 프레임 디스크에서 SHA-256 해싱 + PIL 디코드(~220 MB/s)한다. 또한 `review_frame`, `episode_plot`, `episode_quality`, `materialize`가 동일 `data.hdf5`/`LeRobotDataset`/`segment.json.gz`를 에피소드당 3–10회 재오픈하며, `quality.py:55-69`가 Python per-frame 루프로 norm을 계산한다.
- **개선 방향:** `rgb.setflags(write=False)`로 무복사 공유; 라이브 프리뷰는 `run.py:751`과 동일한 원자적 헤더/세대 번호로 SHA-256 생략; 에피소드당 열린 `h5py.File`/캐시 공유 및 `quality.py` `np.diff` 벡터화.
- **변경 위험도:** Low.

### PERF-016: ROS 2 내보내기 프레임별 URDF XML 재파싱 및 `load_scene()`의 선택적 외부 evidence 무조건 동기 해싱
- **신뢰도:** CONFIRMED (심각도: Medium)
- **파일:라인:** `adapters/ros2/export_episode.py:134-137` (`real2sim_builder/.../calibration/geometry.py:148-175`), `scene_contract/src/scene_contract/package.py:395-415,544-580`
- **현재 문제:** ROS 2 내보내기 루프가 매 프레임 `link_transforms(urdf, ...)`를 호출해 디스크에서 URDF XML을 $N$회 재파싱하고 $O(J^2)$ 위상정렬을 반복한다. `scene_contract.package.load_scene()`은 `verify_files()`로 전체 매니페스트(예: `refit_001-cup-ids` 202파일/135 MB)를 해싱한 뒤 `calibration.json`/`parameters_file`을 다시 디스크에서 읽고, 실행을 차단하지 않는 선택적 로컬 외부 evidence 파일까지 무조건 동기 SHA-256 해싱한다.
- **개선 방향:** URDF 기구학 트리를 루프 밖에서 1회 파싱; `load_scene()`에서 검증된 메타 바이트 재사용 및 실행 호출자용 선택적 evidence 해싱 지연 옵션 제공.
- **변경 위험도:** Low.

### PERF-017: `[HYPOTHESIS]` MuJoCo 병렬 평가 스레드 GPU 추론 경합, `ReviewPlot` 30Hz CPU 재드로잉, `PlacementEditor` 휠 줌 미병합
- **신뢰도:** HYPOTHESIS (병목 구조는 코드상 확인, 실제 프레임 드롭/지연 폭은 실측 필요) (심각도: Medium)
- **파일:라인:** `engines/mujoco/evaluation.py:170-185`, `ui/plots.py:42-50,89-176`, `ui/placement_editor.py:356-361`
- **현재 문제:** `rollout_parallel`이 `ThreadPoolExecutor` 스레드별로 `infer()`를 개별 호출해 GPU 배칭 이점을 잃고 GIL/기본 CUDA 스트림에서 경합할 가능성이 있다. `ReviewPlot.paintEvent()`는 16ms 재생 타이머마다 회전행렬을 중복 계산하고 최대 6,144개 `drawLine()`과 메시 삼각형 Python 루프를 매번 다시 그린다. `PlacementEditor.send()`는 `pointer`/`yaw`는 병합하지만 `zoom` 휠 이벤트는 병합하지 않아 연속 스크롤 시 MuJoCo 렌더+PNG+base64 왕복이 누적된다.
- **개선 방향:** 실제 GPU 프로파일링 후 필요 시 배치 추론 큐 도입; `ReviewPlot` 정적 액션 커브 오프스크린 `QPixmap` 캐싱 및 `drawPolyline`; `PlacementEditor` `zoom` 델타 병합.
- **변경 위험도:** Low–Medium.

### PERF-018: `[HYPOTHESIS]` SimVLA 단일 태스크 문장 매 스텝 CPU 재토크나이징 및 `_distortion_map` 캐시 스래싱
- **신뢰도:** HYPOTHESIS (심각도: Low)
- **파일:라인:** `lerobot_policy_simvla/src/lerobot_policy_simvla/modeling_simvla.py:165-166`, `real2sim_builder/src/real2sim_builder/cameras.py:345-352`
- **현재 문제:** `TOKENIZERS_PARALLELISM='false'` 환경에서 동일한 단일 태스크 문장을 매 마이크로배치/추론 프레임마다 CPU 토크나이저로 재실행한다. `cameras.py:_distortion_map`은 `lru_cache(maxsize=8)`로 제한되어 9개 이상의 고유 해상도/`K` 외부 사진을 반복 평가할 때 40-iteration `cv2.undistortPointsIter`가 스래싱될 수 있다.
- **개선 방향:** `(tuple(instructions), max_length)` 소형 LRU 캐시 추가, `_distortion_map` `maxsize=32` 확대(메모리 상한 확인 후).
- **변경 위험도:** Low.

---

## 3. Architecture, Modularity & Code Quality (`ARCH-001` ~ `ARCH-009`)

> High Cohesion / Low Coupling / KISS 원칙에 따라 기존 데이터 계약·UI·프레임워크를 유지하면서 점진적으로 해소할 수 있는 구조 개선안만 제안한다.

### ARCH-001: `real2sim_builder` ↔ `robot_learning_workbench` 양방향 패키지 순환 의존성
- **신뢰도:** CONFIRMED (심각도: High)
- **파일:라인:** `real2sim_builder/src/real2sim_builder/{agent_workspace.py:754,1438,1441; automation.py:394; capture.py:510-511; cli.py:78; export.py:364,645,661-662,691; registration.py:16,24,66,69; calibration/markerless.py:12; calibration/side_lock.py:84; exporters/mjcf.py:140,206; exporters/mjcf_articulation.py:40,174,246}` (총 23건, 이 중 `markerless.py:12`는 top-level import) vs Workbench → Builder 134건
- **현재 문제:** `real2sim_builder/pyproject.toml`은 `robot-learning-workbench` 의존성을 선언하지 않았지만, 실제로는 `JOINTS`, `PrecisionMapper`, `EffectiveJointCalibration`, `GravityTorques`, `DeviceJointAdapter`, `execution_urdf`, `mujoco_dynamics_urdf`, `ModelConfig`를 쓰기 위해 `robot_learning_workbench` 내부를 23곳에서 역참조한다. 이로 인해 `BUG-033`(패키징/PYTHONPATH 누락)과 65개 모듈 거대 순환 SCC가 발생했다.
- **개선 방향:** 순수 도메인 계약(`JOINTS`, SO-101 URDF 해석, `EffectiveJointCalibration`, `GravityTorques`, `PrecisionMapper` 핵심 수학)만 최하위 공용 패키지 `scene_contract`로 하향 이동하여 `scene_contract ← real2sim_builder ← robot_learning_workbench ← adapters` 단방향 DAG를 확립한다. (`agent_workspace.py:754`의 `_runtime()`은 optional 탐색으로 전환.)
- **변경 위험도:** Medium — 기존 import 경로는 `robot_learning_workbench.robot.calibration` 등에서 re-export를 유지하면 하위 호환성을 깨지 않고 단계적 이관 가능.

### ARCH-002: `engines/mujoco/*` ↔ `engines/isaac/*` (~2,113 LOC) 단계 로직 대규모 복제
- **신뢰도:** CONFIRMED (심각도: High)
- **파일:라인:** `robot_learning_workbench/src/robot_learning_workbench/engines/mujoco/{source,annotation,datagen,evaluation}.py` (1,048 LOC) vs `engines/isaac/{source,annotation,datagen,evaluation}.py` (1,065 LOC)
- **현재 문제:** Source, Annotation, DataGen, Evaluation 4단계의 에피소드 루프, Mimic/IK 제어, 시도 집계, 명령 처리, 메타데이터 기록이 두 엔진 폴더에 거의 그대로 복제되어 있다. 이번 감사에서 발견된 **`BUG-021`, `BUG-023`, `BUG-024`, `BUG-044`, `BUG-045`, `BUG-046` 등 6건 이상**이 한쪽 엔진만 수정하고 다른 쪽을 누락해 발생한 직접적인 패리티 결함이다.
- **개선 방향:** 엔진 프레임워크를 갈아엎지 않고, 공통 단계 헬퍼(배치 리셋/장애물 필터, 어노테이션/데이터젠/평가 발행 및 메타 조립, `record_frame` 스키마, 누적 시도 가드)를 `engines/common.py`(또는 단계별 공통 드라이버)로 추출하고 각 엔진은 네이티브 스텝/벡터화 어댑터만 구현한다.
- **변경 위험도:** Medium — 기존 `code_identity` 목록과 단계별 단위 테스트를 함께 갱신해야 함.

### ARCH-003: 핵심 오케스트레이션·빌더 God-Module 과비대화
- **신뢰도:** CONFIRMED (심각도: High)
- **파일:라인:**
  - `real2sim_builder/src/real2sim_builder/agent_workspace.py` (2,122 LOC; `run_workspace()` 단독 640 LOC)
  - `real2sim_builder/src/real2sim_builder/calibration/markerless.py` (1,122 LOC)
  - `real2sim_builder/src/real2sim_builder/automation.py` (1,073 LOC)
  - `real2sim_builder/src/real2sim_builder/rendering.py` (1,017 LOC; 파일 중간 docstring/import 산재)
  - `robot_learning_workbench/src/robot_learning_workbench/tasks/placement.py` (929 LOC)
  - `robot_learning_workbench/src/robot_learning_workbench/run.py` (821 LOC)
  - `robot_learning_workbench/src/robot_learning_workbench/recipe.py` (748 LOC; `prepare_recipe()` 단독 306 LOC)
- **현재 문제:** 단일 파일이 4–6개의 이질적 책임을 동시에 소유해 제어 흐름 추적이 어렵고 `BUG-004`(예외 누락), `BUG-005`(영수증 선기록), `BUG-043`(`code_names` 사후 수정) 같은 유지보수 버그가 반복된다. 또한 `automation` ↔ `agent_workspace` ↔ `visual_evidence`가 3각 순환을 이룬다.
- **개선 방향:** 책임을 응집도 높은 소수 모듈로 점진 분리(기존 public 심볼 re-export 유지):
  - `agent_workspace.py` → `workspace_inputs.py`(동결/셋업) + `submission_compiler.py`(컴파일/게이트) + `fitting_scores.py`(3각 순환 해소)
  - `rendering.py` → `blender_worker.py` / `mujoco_renderer.py`
  - `run.py` → `ipc.py`(명령/이벤트 프로토콜) + `preview.py`(mmap PPM)
  - `recipe.py` → 테이블 기반 스테이지 입력 리졸버 분리
  - `tasks/placement.py` → `tasks/geometry2d.py`(볼록껍질/클리핑/거리) 분리
- **변경 위험도:** Low–Medium — 기존 진입점 re-export 유지 시 외부 호출자 변경 최소화.

### ARCH-004: Qt UI 위젯과 도메인·IPC·YAML 패치 로직의 강한 결합
- **신뢰도:** CONFIRMED (심각도: High)
- **파일:라인:** `robot_learning_workbench/src/robot_learning_workbench/ui/{workflow.py:213-224; placement_editor.py:21-62,168-180; curation.py:1-456; session_page.py:1-497; real_sim_page.py:1-350; recipe_editor.py:51-61; jobs.py:25-33; operations.py:1-331; session_operations.py:1-315}`
- **현재 문제:**
  - `RecipeEditor.save()`(`recipe_editor.py:51-61`)가 Qt 위젯 부모 체인을 거슬러 올라가며 `getattr(owner, 'backend_python', ...)`를 탐색하는 암묵적 결합을 갖는다.
  - 범용 `QProcess` 래퍼 `BackendJob`(`jobs.py:25-33`)이 `if operation == 'object_library':`를 하드코딩해 메인 스레드에서 `real2sim_builder.project.Project`를 직접 import한다.
  - 13개 UI 파일에 40개 이상의 `real2sim_builder` 내부 직접 import가 산재해 있다.
  - `WorkflowPage`, `PlacementEditor`, `CurationPage`, `CapturePage`, `RealSimPage`에 도메인 검증·YAML AST 수술·타임스탬프 재생 엔진이 직접 박혀 있다.
- **개선 방향:** `RecipeEditor`에 `backend_python`/`workspace` 명시 주입; `object_library` 환경 구성은 `operations.py`로 이동; UI-독립 컨트롤러(`RunController`, `JsonLineRpcClient` 공통화)와 단일 `real2sim_facade`를 점진 도입.
- **변경 위험도:** Low–Medium.

### ARCH-005: `data/` 계층 비대화, 순환 lazy-import, 레이어 역전 및 취약한 해시 키
- **신뢰도:** CONFIRMED (심각도: Medium)
- **파일:라인:** `robot_learning_workbench/src/robot_learning_workbench/data/{native.py:1-657,486; lerobot.py:1-509; curation.py:1-460; recording.py:160-162; review_scene.py; real_evaluation.py:143}`, `learning/{experiment.py:102; smol_compat.py:69}`
- **현재 문제:** `native.py` ↔ `curation.py` ↔ `lerobot.py` ↔ `quality.py` ↔ `validation.py` ↔ `review.py`가 private 함수(`_chunks`, `_origin`, `_plain` 등)를 상호 lazy-import한다. 하위 계층인 `data/recording.py:160-162`가 상위 `engines.mujoco.source`/`engines.isaac.source`를 역참조하고, `data/real_evaluation.py:143`이 `learning.experiment`를 역참조한다. 또한 `native.py:486`의 17개 파일명 하드코딩 allowlist와 `smol_compat.py:69`의 `.py` 파일 전체 바이트 해시는 단순 리팩토링·주석 수정만으로도 기존 체크포인트/재개 호환성을 깬다.
- **개선 방향:** 공용 `data/io_primitives.py`(JSON/fsync/FPS 파싱) 및 `data/video_io.py`(seek 지원 CFR 리더) 추출, 모든 계보 검증을 `data/lineage.py`로 일원화(`BUG-018` 근본 해결), `data/recording.py`의 엔진 의존성을 호출자 주입으로 역전, `smol_compat.py`는 시맨틱 패치 버전 문자열 해싱으로 전환.
- **변경 위험도:** Medium — 기존 체크포인트/resume 호환 정책과 마이그레이션 테스트 주의 필요.

### ARCH-006: 패키지 전반의 중복 구현 및 동작 분기
- **신뢰도:** CONFIRMED (심각도: Medium)
- **파일:라인:**
  1. **캐노니컬 JSON SHA-256 (7개 복제):** `real2sim_builder/{files.py:114, observations.py:15, project.py:253, scene.py:55, object_assets.py:291,337,366,386, capture.py:199,214}` — separators·`allow_nan` 설정이 제각각.
  2. **경로/심볼릭링크 가드 (4개 복제):** `real2sim_builder/{scene.py:64, capture_archive.py:16, visual_evidence.py:35,103, agent_workspace.py:19}` — 분기 결과 `BUG-050` 유발.
  3. **카메라 설정 검증 (4개 복제):** `robot/{live.py:51-60, session_devices.py:59-73, scene_observation.py:57-66, devices.py}` — 분기 결과 `BUG-042` 유발.
  4. **세션 루프 (`robot/session.py` vs `robot/real_sim.py`):** 분기 결과 `BUG-015`/`BUG-041` 유발.
  5. **UI 설정/세션/RPC 복제:** `PipelineSettings` vs `SourceSettings`(`BUG-038` 유발), `CapturePage` vs `RealSimPage`(`BUG-053` 유발), `ReviewClient` vs `PlacementEditor` JSON-line RPC, PPM 디코드 5곳.
  6. **MJCF 충돌 검증 (`exporters/mjcf.py:255` vs `mjcf_articulation.py:173`)** 및 **`adapters/{ros2/contract.py:73, system_id/records.py:17}`의 `new_output()`**(`system_id`는 `workbench_runs` 하드코딩, `ros2`는 가드 부재).
- **개선 방향:** 각 쌍을 소형 공용 유틸 함수/믹스인 1곳으로 통합하고 기존 호출부를 위임시킨다.
- **변경 위험도:** Low.

### ARCH-007: `lerobot_policy_simvla/upstream/` v1 ↔ v2 대규모 코드 복제 및 dead AdaLN 블록
- **신뢰도:** CONFIRMED (심각도: Medium)
- **파일:라인:** `lerobot_policy_simvla/src/lerobot_policy_simvla/upstream/{transformer_v1.py:1-458, transformer_v2.py:1-244, flow_v1.py:1-255, flow_v2.py:1-214}`
- **현재 문제:** `transformer_v1.py`와 `transformer_v2.py`가 `basic_init`, `timestep_embedding`, `Mlp`, `Attention`, `TransformerBlock`을 중복 정의하고, `flow_v1.py`와 `flow_v2.py`가 Flow Matching 손실·Euler 샘플러·뷰 수집 루프(`BUG-052`, `PERF-003`)를 그대로 복제했다. 또한 `transformer_v1.py`의 `DiTBlock`/`FinalLayer`/`_forward_adaln`(~170 LOC)은 `SimVLA1Core`가 `use_adaln=False`를 하드코딩해 전혀 사용되지 않으며, line 335의 `self.apply(basic_init)`가 lines 213–214, 243–246의 AdaLN zero-init을 덮어쓰는 잠재 결함도 포함한다.
- **개선 방향:** 공통 `ActionTransformer`(선택적 `attn_mask`)와 `FlowMatchingBase`로 통합하고 SmolVLM/SigLIP2 백본 인코딩만 분리 유지. (단, 기존 `state_dict` 키 이름은 100% 보존하여 저장된 체크포인트 호환성을 유지한다.)
- **변경 위험도:** Medium — `state_dict` 키 호환성 테스트 필수.

### ARCH-008: `adapters/ros2/` 비패키지 구조 및 소규모 내부 순환
- **신뢰도:** CONFIRMED (심각도: Low)
- **파일:라인:** `adapters/ros2/{export_episode.py:13, rosbag_bridge.py:20}`, `scene_contract/src/scene_contract/{package.py, transforms.py}`, `robot_learning_workbench/src/robot_learning_workbench/robot/{scene_observation.py, snapshots.py}`
- **현재 문제:** `adapters/ros2/`는 `__init__.py` 없이 bare `from contract import ...`에 의존해 `sys.path[0]` 환경이나 동명 서드파티 모듈과 충돌 위험이 있다(반면 `adapters/system_id/`는 정상 패키지 구조).
- **개선 방향:** `adapters/ros2/__init__.py` 및 상대/패키지 import 지원 추가(기존 스크립트 직접 실행 호환 유지), `package.py` ↔ `transforms.py` 경계 정리.
- **변경 위험도:** Low.

### ARCH-009: 검증된 미사용 / 테스트 전용 코드 후보 (전 레포지토리 참조·동적 로딩·CLI·YAML 확인 완료)
- **신뢰도:** CONFIRMED (심각도: Low)
- **파일:라인 및 확인 결과:**

| 위치 | 심볼 / 모듈 | 확인된 참조 범위 | 권고 |
| --- | --- | --- | --- |
| `real2sim_builder/.../candidate.py:289,333-339` | `compare` import 및 `if not render_only:` 분기 | `else:` 블록 내 도달 불가 데드 코드 | 제거 |
| `real2sim_builder/.../capture_archive.py:328,334,346` | `if not missing:` 분기 | line 307–310 조기 반환 이후 도달 불가 | 제거 |
| `real2sim_builder/.../calibration/geometry.py:800` | `array(path)` | `src/`·`tests/` 전체 0건 | 제거 후보 |
| `real2sim_builder/.../reconstruction.py:35` | `reports(project, candidate, engine)` | `src/`·`tests/` 전체 0건 | 제거 후보 |
| `robot_learning_workbench/.../scene_migration.py:76` | `adopt_registered_geometry` | `src/`·`tests/` 전체 0건 (`scene_migration.py` 전체가 테스트 전용) | `adopt_registered_geometry` 제거 후보, 마이그레이션 유틸은 유지 여부 결정 |
| `robot_learning_workbench/.../engines/isaac/evaluation.py:171` | `env.cfg.workbench_settings` | 전체 0건 (`BUG-024` 원인) | `workbench_inputs`로 교체 |
| `robot_learning_workbench/.../ui/operations.py:164-177,207-209,269-285` & `ui/session_operations.py:284-286,299-301,312-314` | 9개 레거시 UI 백엔드 오퍼레이션 (`precision_profile`, `episode_plot`, `positions`, `precision_revision`, `frame`, `save_curation`, `session_robot_rig`, `session_bind`, `session_snapshots`) | `ui/` 내 프로덕션 호출자 0건 (단, 테스트/CLI 계약 참조 확인 필요) | 테스트 의존성 확인 후 정리 |
| `real2sim_builder/.../calibration/physics.py`, `calibration/camera.py:172,204`, `validation.py:427`, `candidate.py:510`, `scene.py:460`, `evidence.py:14` | 테스트 전용/레거시 함수군 | `src/` 프로덕션/CLI/UI 호출 0건, 단위 테스트에서만 참조 | 레거시 보존 또는 명시적 deprecation |
| `lerobot_policy_simvla/.../upstream/transformer_v1.py:201-251,375-420` | `DiTBlock`, `FinalLayer`, `_forward_adaln` | `use_adaln=False` 하드코딩으로 미사용 | `ARCH-007` 통합 시 정리 |

- **개선 방향:** 도달 불가 데드 코드와 0-caller 함수부터 소규모 커밋으로 정리하고, 테스트 전용 레거시 API는 의도적 보존 여부를 확인한 뒤 제거한다.
- **변경 위험도:** Low.
