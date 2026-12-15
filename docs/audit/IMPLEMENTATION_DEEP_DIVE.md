# Real2Sim Learning Studio 구현서

조사 기준은 `feat/agent-real2sim`의 `2ce5e10`이다. 이 문서는 코드가 어떤 입력을 받아 무엇을 보장하는지 설명한다. 장치의 현재 연결 상태, 특정 실행의 성공률이나 실제 지연 시간은 측정 대상이다. 아래의 주기와 제한 시간은 소스에 설정된 값이다. 파일 링크의 줄 번호도 이 커밋을 기준으로 한다.

## 1장. 전체 지도와 패키지 경계

### 1.1 한 장의 사진에서 모터 명령까지

이 프로젝트에서 같은 탁자를 세 번 다룬다. Scene 제작에서는 사진에서 탁자와 로봇의 상대 위치를 추정한다. 시뮬레이션에서는 특정 버전의 탁자와 로봇을 고정하고 시연을 반복한다. 실물 평가에서는 정책이 학습한 좌표계를 실제 장치의 관측·명령 좌표계와 연결한다. 세 단계가 같은 파일을 계속 고쳐 쓰면 과거 시연이 어느 배치·카메라·보정으로 만들어졌는지 알 수 없다. 그래서 편집 가능한 Candidate, 검증되는 실행 패키지, 실행별 Recipe와 영수증을 구분한다. [Candidate.create](../../real2sim_builder/src/real2sim_builder/candidate.py#L122) · [SceneIdentity](../../scene_contract/src/scene_contract/package.py#L126) · [PreparedRun](../../robot_learning_workbench/src/robot_learning_workbench/recipe.py#L411)

```mermaid
flowchart TD
    H["Side/Wrist RGB + Follower 측정 q + 시각"] --> C["Project 캡처·사진·메모"]
    C --> A["Builder Candidate · 입력 동결과 Agent 제출"]
    A --> V["Builder가 다중 포즈 비교 · 초안/검증 영수증"]
    V --> R["등록 Revision · scene.json + 엔진 자산 + manifest.json"]
    R --> P["Real/Sim Pose · 실물 측정 자세를 Sim에 재현"]
    P -->|"새 Pair로 Refit"| A
    R --> S["Source Demo · Leader로 Sim Physics 조작"]
    S --> N["Annotation · 시연의 구간/신호"]
    N --> D["Mimic / Datagen · 시뮬레이션 궤적 생성"]
    D --> L["데이터 변환/병합 · LeRobot Dataset"]
    L --> T["정책 학습 · 체크포인트"]
    T --> E["Sim Eval · 선택한 Revision에서 정책 롤아웃"]
    T --> O["Real Evaluation · 관측 → 정책 추론"]
    R --> E
    O --> M["execute 승인·제한 충족 시 Follower 명령"]
```

화살표는 입력을 소비할 수 있는 경로를 뜻한다. 한 단계를 마치면 다음 단계나 모터 구동까지 자동 승인된다는 뜻은 없다. 예를 들어 Source는 Leader를 읽어 Sim을 움직이고, Real/Sim의 감독하 Teleop과 실물 정책 실행에는 각자의 장치 바인딩과 제어기가 있다. [단계 선언과 모드별 실행기](../../robot_learning_workbench/src/robot_learning_workbench/recipe.py#L133) · [Real Evaluation 제어 구현](../../robot_learning_workbench/src/robot_learning_workbench/robot/live.py)

### 1.2 누가 무엇을 소유하는가

| 구성요소 | 받는 것 → 내부 책임 → 내보내는 것 | 의존 경계와 실제 진입점 |
|---|---|---|
| `scene_contract` | 패키지 디렉터리, 선언된 파일 해시, 보정 레코드 → 경로·스키마·참조·좌표계를 검사 → `ScenePackage`, 변환, 관절 매퍼 | Builder·Workbench가 함께 import한다. 소비자가 모델 파일의 내용을 임의로 재해석할 필요가 없다. [load_scene](../../scene_contract/src/scene_contract/package.py#L546) · [PrecisionMapper](../../scene_contract/src/scene_contract/so101.py#L348) |
| `real2sim_builder` | Project 입력 → Candidate 제작·검토·자산 등록 → 발행된 엔진 파일 및 프로젝트 등록 행 | 공통 계약을 사용하며 Workbench UI 실행을 요구하지 않는다. CLI의 `reconstruct`·`refit-pairs`가 제작으로 들어간다. [CLI](../../real2sim_builder/src/real2sim_builder/cli.py) · [자동화](../../real2sim_builder/src/real2sim_builder/automation.py) |
| `robot_learning_workbench` | Recipe와 등록 Scene → 입력·엔진·장치 검증 → 시연, 데이터셋, 학습, 평가, 화면 이벤트 | 공통 계약과 일부 Builder 함수를 직접 재사용한다. 예를 들어 Snapshot 저장은 Builder 캡처 등록을, 장치 프로필 로드는 Builder의 SHA 검사를 호출한다. 실행 데이터는 패키지로 인계한다. [SnapshotStore](../../robot_learning_workbench/src/robot_learning_workbench/robot/snapshots.py#L287) · [pipeline_joint_adapter](../../robot_learning_workbench/src/robot_learning_workbench/robot/effective_profile.py#L65) |
| `lerobot_policy_simvla` | LeRobot 정책 설정과 배치 → 등록된 정책 클래스·프로세서 → action 또는 학습 체크포인트 | `PreTrainedConfig.register_subclass("simvla")`가 설정 타입을 등록한다. Workbench 학습·추론은 정책 경로와 체크포인트를 매개로 연결한다. [설정 클래스](../../lerobot_policy_simvla/src/lerobot_policy_simvla/configuration_simvla.py) · [Workbench 정책 로더](../../robot_learning_workbench/src/robot_learning_workbench/learning/policy.py) · [학습 진입점](../../robot_learning_workbench/src/robot_learning_workbench/learning/train.py) |
| `adapters` | 저장된 에피소드·Scene 또는 식별용 기록 → 오프라인 변환 → ROS용 데이터·rosbag 또는 응답 분석 결과 | 별도 도구가 Workbench 판독기를 이용한다. ROS 2가 Studio의 매 제어 틱에 개입하는 구조와 구별한다. [export_episode](../../adapters/ros2/export_episode.py#L198) · [rosbag 브리지](../../adapters/ros2/rosbag_bridge.py) · [System ID CLI](../../adapters/system_id/cli.py) |

**경계를 읽는 방법.** Python import는 같은 프로세스에서 함수를 부를 수 있다는 뜻이다. 반면 Builder가 어제 만든 Revision은 Builder 프로세스가 오늘 없어도 Workbench가 읽을 수 있다. `load_scene`이 디스크에서 동일성과 파일을 검사하기 때문이다. 마찬가지로 학습 결과는 체크포인트 경로로 평가 단계에 넘어가며 Qt 위젯 참조를 넘기지 않는다. [패키지 판독](../../scene_contract/src/scene_contract/package.py#L546) · [정책 로딩](../../robot_learning_workbench/src/robot_learning_workbench/learning/policy.py)

### 1.3 Project · Candidate · Revision · Recipe

| 이름 | 어느 시점의 데이터인가 | 다시 열 때 보는 것 |
|---|---|---|
| Project | 하나의 작업 공간에서 입력과 등록된 실행 패키지를 조직하는 단위 | `project.yaml`의 `real2sim.project/1`과 소유 정보, `input/evidence.yaml`을 읽는다. 작업 공간 루트는 Project 디렉터리의 두 단계 위다. [Project](../../real2sim_builder/src/real2sim_builder/project.py#L75) · [workspace](../../real2sim_builder/src/real2sim_builder/project.py#L198) |
| Candidate | 원본을 보존하며 변경을 시도하는 편집 단위. 초기 제작과 Refit 모두 만들 수 있다 | `scratch/agent/<이름>/candidate.json`과 `candidate_scene.yaml`, 제출·검증 영수증, 이전 Revision의 출처를 읽는다. [Candidate.create / scene](../../real2sim_builder/src/real2sim_builder/candidate.py#L111) |
| Revision | 특정 Scene을 실행할 수 있도록 패키징한 버전. 프로젝트 등록 행의 경로는 패키지 **디렉터리**다 | `scene.json`, `calibration.json`, `manifest.json`을 읽고 `scene_id`, `revision`, 매니페스트 SHA로 식별한다. 자동 Export는 최상위 `exports/`를 쓴다. [등록](../../real2sim_builder/src/real2sim_builder/registration.py#L95) · [자동 발행](../../real2sim_builder/src/real2sim_builder/automation.py#L67) |
| Recipe | 특정 단계가 어느 입력·엔진·물체·함수·출력 폴더를 사용할지 선언한 YAML | `inputs.scene_revision`으로 버전을 고정할 수 있다. 준비 단계가 이를 실제 파일과 설정으로 해석해 `PreparedRun`을 만들고 실행 워커가 다시 대조한다. [Recipe 스키마](../../robot_learning_workbench/src/robot_learning_workbench/recipe.py#L88) · [Scene 준비](../../robot_learning_workbench/src/robot_learning_workbench/scene_preparation.py) · [워커](../../robot_learning_workbench/src/robot_learning_workbench/run.py#L257) |

Track 1의 `STAGE_SPECS`는 읽기 전용 `MappingProxyType`에 20개 단계의 허용 입력·실행 설정·함수 역할·엔진 모드·실행기 이름을 보관한다. 예를 들어 `paired_session`은 `native_mode='pose'`, 실행기는 `robot.real_sim.run`이다. `_run_stage`는 준비된 단계에서 실행기 문자열을 고르고 마지막 점에서 모듈과 함수를 분리한 뒤 `importlib.import_module`과 `getattr`로 실행한다. Physics 단계의 엔진 자리에는 정규화된 엔진명이 들어간다. 이 방식으로 설정 창을 여는 시점과 실제 엔진을 import하는 시점이 분리된다. [StageSpec](../../robot_learning_workbench/src/robot_learning_workbench/recipe.py#L88) · [_run_stage](../../robot_learning_workbench/src/robot_learning_workbench/run.py#L217)

### 1.4 Studio가 시작될 때 선택되는 Python

1. `run_workbench_ui.sh`는 스크립트 위치로 저장소 루트를 계산한다. `QT_PYTHON`의 기본은 `<repo>/workbench_runs/runtime/qt/bin/python3.11`, `BACKEND_PYTHON`의 기본은 `$HOME/miniconda3/envs/lerobot-arena/bin/python`, `WORKBENCH_WORKSPACE`의 기본은 `<repo>/workbench_runs`다. `--backend-python`을 여러 번 주면 마지막 인자가 적용된다. 두 Python 중 하나라도 실행 가능한 일반 파일이 아니면 종료 코드 2다. [런처](../../run_workbench_ui.sh#L4)
2. 명시한 `ISAACLAB_ROOT`는 `source/isaaclab`이 있어야 한다. 미지정이면 `$HOME/IsaacLab/source/isaaclab`이 있는 경우에만 경로를 보탠다. `PYTHONPATH`에는 차례로 공통 계약, Builder, Workbench의 `src`, 선택한 Isaac Lab 소스, 기존 경로가 들어간다. 셸에서 conda 환경을 재활성화하지 않는다. [환경 구성](../../run_workbench_ui.sh#L21)
3. 런처는 `HF_HUB_OFFLINE=1`, `HF_DATASETS_OFFLINE=1`, `PYTHONDONTWRITEBYTECODE=1`을 설정한다. `exec "$qt_python" -B -m robot_learning_workbench.ui.app`에 Backend Python·작업 모듈 목록·Workspace를 넘긴다. UI 프로세스는 Qt에 맞는 라이브러리를 쓰고, 실제 연산은 지정 Backend Python의 모듈 집합에서 수행할 수 있다. Isaac Physics 단계는 실행기에서 `isaaclab.app.AppLauncher(enable_cameras=True, device='cuda:0', ...)`를 연다. [런처 끝부분](../../run_workbench_ui.sh#L31) · [엔진 실행](../../robot_learning_workbench/src/robot_learning_workbench/run.py#L217)

## 2장. 실행 아키텍처와 동시성

### 2.1 버튼을 누른 뒤 실제로 일하는 곳

**화면 위젯과 이벤트 루프는 Qt 메인 스레드가 소유하고, 애플리케이션 전체는 여러 프로세스와 스레드로 실행된다.** 장시간 걸리는 추론·렌더·영상 인코딩을 GUI 콜백에서 기다리지 않도록 분리했다. 그렇다고 GUI가 절대로 멈추지 않는다는 보장은 없다. 예를 들어 `SessionClient.connect_session`은 YAML을 동기로 읽고, 폴링은 로컬 상태 파일을 읽는다. 다음 타이머 호출은 현재 콜백이 반환해야 가능하다. [ui/app.py](../../robot_learning_workbench/src/robot_learning_workbench/ui/app.py) · [SessionClient](../../robot_learning_workbench/src/robot_learning_workbench/ui/session_client.py#L16)

| 실행 주체 | 수명과 통신 | 이곳에서 처리하는 일 |
|---|---|---|
| Qt 메인 스레드 | `QApplication.exec()`, signal/slot, `QTimer` | Workflow 타이머 34 ms, 장치 Session은 실행 중 80 ms 간격으로 폴링한다. 후자는 종료 레코드를 기다릴 때 250 ms 간격으로 바뀐다. 이 주기는 물리 스텝·모터 명령 주기와 독립이다. [workflow.py](../../robot_learning_workbench/src/robot_learning_workbench/ui/workflow.py#L92) · [session_client.py](../../robot_learning_workbench/src/robot_learning_workbench/ui/session_client.py#L88) |
| 단발성 Backend 작업 | Qt `QProcess`, stdin에 JSON 한 개, stdout에 결과 한 개 | Prepare·Start 등의 요청을 처리하고 종료한다. Start의 성공 응답은 실행 핸들이다. [BackendJob](../../robot_learning_workbench/src/robot_learning_workbench/ui/jobs.py#L12) |
| 배치 편집기, Curation 재생 | 지속되는 자식 프로세스, JSON 한 줄당 요청/응답 한 개 | 같은 MuJoCo 미리보기 모델 또는 열린 에피소드를 여러 마우스 조작·프레임 조회에서 재사용한다. [JsonLineRpcClient](../../robot_learning_workbench/src/robot_learning_workbench/ui/rpc_client.py#L7) |
| 실행 모니터와 단계 워커 | `subprocess.Popen`으로 띄운 CLI 모니터, 실행 자식, 실행별 파일 IPC | UI와 별도로 실행을 소유하고 프로세스 종료와 단계 결과를 구분해 기록한다. [run.start](../../robot_learning_workbench/src/robot_learning_workbench/run.py#L145) · [CLI](../../robot_learning_workbench/src/robot_learning_workbench/cli.py) |
| 실물 Teleop 제어 | 전용 daemon 스레드, 잠긴 상태 스냅샷 | SDK 피드백 읽기와 Leader → Follower 안전 명령을 한 소유자가 순서대로 처리한다. [TeleoperationLoop](../../robot_learning_workbench/src/robot_learning_workbench/robot/teleop_loop.py#L10) |
| Sim 렌더 | 장치 세션과 별도 프로세스 그룹 | 엔진 시작·렌더가 직렬 포트 제어 루프를 점유하지 않게 한다. [RenderProcess](../../robot_learning_workbench/src/robot_learning_workbench/robot/render_transport.py#L37) |
| Snapshot 저장 | `spawn`한 writer 프로세스 하나와 제한된 작업 큐 | 메인 세션이 보존한 관측을 검증·압축·봉인하고 프로젝트에 등록한다. [snapshot_writer](../../robot_learning_workbench/src/robot_learning_workbench/robot/snapshots.py#L10) |
| 영상 기록과 정책 추론 | 인코더별 스레드, 실물 execute용 단일 추론 스레드 | 인코더는 프레임을 파일에 기록한다. 추론 스레드는 action을 계산해 돌려주고, 전송은 제어 루프가 소유한다. [AsyncVideoWriter](../../robot_learning_workbench/src/robot_learning_workbench/data/video.py#L32) · [live.py](../../robot_learning_workbench/src/robot_learning_workbench/robot/live.py#L102) |

```mermaid
flowchart LR
    UI["Qt 메인 스레드"] -->|"stdin JSON"| Job["단발 QProcess · ui.operations"]
    UI <-->|"JSON Lines"| Edit["배치 또는 Curation 워커"]
    Job -->|"start / 핸들 반환"| Mon["CLI 종료 모니터"]
    Mon --> W["단계 워커"]
    UI <-->|"명령·ACK·이벤트·PPM 슬롯"| IPC["실행 디렉터리"]
    W <--> IPC
    W -->|"장치 세션"| T["Teleop 스레드"]
    W -->|"Real/Sim"| R["별도 렌더 프로세스 그룹"]
    W -->|"Capture"| S["spawn 저장 프로세스"]
    W -->|"녹화"| V["인코딩 스레드"]
    W -->|"Real Eval execute"| I["추론 스레드 · Future"]
```

### 2.2 두 가지 요청 프로토콜

**단발성 작업.** `BackendJob.start`가 Backend Python으로 `-B -m robot_learning_workbench.ui.operations`를 실행한다. Qt가 `{"operation": ..., "arguments": {...}}`를 쓰고 쓰기 채널을 닫는다. 자식은 stdin 전체를 한 번 읽는다. 연산 중 텍스트는 stderr로 보내고 stdout에 `{"ok":true,"result":...}` 또는 `{"ok":false,"error":...}`로 응답한다. UI는 `readyReadStandardOutput` 등으로 수집하고 종료 시 JSON을 해석한다. 일부 USD 관련 작업은 필요한 환경을 구성하고 원 요청을 임시 파일 stdin으로 연결해 `os.execve`한다. PID를 유지해야 Qt가 추적하는 프로세스와 실제 작업자가 일치한다. [BackendJob](../../robot_learning_workbench/src/robot_learning_workbench/ui/jobs.py#L12) · [operations.execute](../../robot_learning_workbench/src/robot_learning_workbench/ui/operations.py#L184) · [_exec_runtime / main](../../robot_learning_workbench/src/robot_learning_workbench/ui/operations.py#L333)

**연속 조작.** `JsonLineRpcClient`는 읽기 통지가 JSON 한 개와 정확히 일치한다고 가정하지 않는다. 받은 바이트를 모아 개행으로 완성된 응답을 전달한다. 배치 워커는 기존 `PlacementPreview`에 시점 변경, 선택, 포인터 이동, 회전, 안착 요청을 적용한다. 출력 이미지는 PNG를 Base64로 만들어 JSON에 실어 보낸다. Curation 워커는 `(source, selection_id, epoch)`가 바뀔 때 `EpisodeReview`를 교체한다. 응답에 `id, epoch, seek`를 돌려주고 RGB만 별도 프리뷰 슬롯에 보낸다. 빠르게 다른 에피소드나 시점을 선택해도 어느 요청의 결과인지 식별할 수 있다. [RPC 수신기](../../robot_learning_workbench/src/robot_learning_workbench/ui/rpc_client.py) · [배치 워커](../../robot_learning_workbench/src/robot_learning_workbench/engines/mujoco/placement_worker.py) · [재생 워커](../../robot_learning_workbench/src/robot_learning_workbench/ui/review_worker.py#L7)

### 2.3 한 실행의 디스크 수명주기

1. **예약.** `start(StartRequest)`는 경로와 요청을 정규화한다. 기본 실행 루트는 지정 출력 디렉터리 **부모**의 `.workbench-runs/`다. `requests/<요청 ID의 SHA>.json`을 `O_CREAT|O_EXCL`로 한 번만 만들고 `<uuid>/`를 배정한다. 같은 ID·같은 payload는 기존 핸들을 회수한다. 다른 내용의 같은 ID는 `REQUEST_CONFLICT`, 불완전한 예약은 `RUN_STATE_UNKNOWN`이다. 별도로 출력 경로 자체도 해시로 식별해 `.workbench-output-<해시>.json`과 `flock`으로 예약한다. 요청 중복과 서로 다른 요청의 출력 충돌은 별개의 검사다. [예약과 재개](../../robot_learning_workbench/src/robot_learning_workbench/run.py#L104)
2. **기동.** `<uuid>/worker_request.json`에 요청·실행 ID·Python·워커 토큰을 저장하고 그 바이트 SHA를 claim에 넣는다. `worker --monitor`의 출력은 `stdout.log`로 보낸다. `spawn.json`에는 기동 확인을, 관측 가능한 Linux 프로세스에는 PID·시작 tick·boot ID도 기록한다. 실행 자식의 `worker.claim`은 이 요청의 실행 소유권을 확인한다. 비정상 종료 시 모니터의 `process_exit.json`을 단계가 직접 기록한 완료 상태와 구별할 수 있다. [start / _monitor](../../robot_learning_workbench/src/robot_learning_workbench/run.py#L82) · [_execute](../../robot_learning_workbench/src/robot_learning_workbench/run.py#L257)
3. **입력 확정.** 자식이 YAML과 task 모듈 목록을 다시 읽어 예상 SHA를 대조한다. `prepare_recipe`로 계획을 다시 만들고 요청에 고정된 계획 SHA가 있으면 일치해야 한다. 실행 디렉터리에 실제 `recipe.yaml`, 사용한 `task_modules.yaml`, `prepared.json`을 남긴 후 `verify_prepared_inputs`를 호출한다. Prepare 후 파일이 바뀌었다면 실행을 차단한다. [_execute](../../robot_learning_workbench/src/robot_learning_workbench/run.py#L257)
4. **명령과 응답.** `send_command`가 `control.lock` 아래 순번을 부여하고 `commands/<id>.json`에 쓴다. 워커가 현재 episode·env·tick과 명령 대상을 대조하고 `acks/<id>.json`과 `command_ack` 이벤트를 기록한다. `save/discard/mark/skip/step`의 완료에는 적용 tick이 필요하다. UI에서 버튼을 눌렀다는 사실과 워커가 특정 프레임에서 처리했다는 증거를 구분할 수 있다. [명령 발행과 소비](../../robot_learning_workbench/src/robot_learning_workbench/ipc.py#L202) · [ACK](../../robot_learning_workbench/src/robot_learning_workbench/ipc.py#L273)
5. **이벤트.** `events.jsonl`의 레코드는 실행 ID·순번·종류·payload를 가진다. `events.idx`에는 레코드 시작 바이트 위치를 little-endian 8바이트 정수로 쓴다. 따라서 UI는 전체 로그를 매번 읽지 않고 이전 순번부터 다음 페이지를 읽을 수 있다. 이벤트 크기 한도는 64 KiB이며 RGB 전송은 별도다. 로그와 인덱스에 `fsync`한 뒤 현재 상태를 `run.json`에 게시한다. [_append_event / read_events](../../robot_learning_workbench/src/robot_learning_workbench/ipc.py#L108)
6. **250 ms 진행 합치기.** 활성 단계의 running 상태에서 `progress`와 `tick`이 함께 있고 같은 env의 같은 episode가 이미 기록됐으면, 마지막 프레임 진행 발행 후 0.25초 이내에는 반복 디스크 기록을 생략한다. env·episode 미지정은 단일 스트림으로 처리한다. 타이머는 공통이고 에피소드 경계는 env별로 추적한다. 생략한 틱도 메모리의 명령 context와 시도 집계를 갱신한다. 첫 에피소드 상태·ACK·오류·에피소드 커밋·종료는 이 조건을 통과하지 않는다. Annotation의 수동 step 완료는 다음 상태를 즉시 게시하도록 해당 env 기록을 푼다. [상태 처리](../../robot_learning_workbench/src/robot_learning_workbench/ipc.py#L273) · [워커 상태 초기화](../../robot_learning_workbench/src/robot_learning_workbench/run.py#L257)

**누가 살아 있다는 신호인가.** Qt의 `SessionClient.poll`은 장치 세션에서 약 400 ms가 지나면 heartbeat를 보낸다. 일반 이벤트는 한 번에 최대 200개씩 읽고, 종료를 알리기 전에는 남은 이벤트를 비운다. 프로세스 종료 기록만 늦으면 최대 5초 동안 추가 확인한다. 반면 장치 제어 스레드는 1/30초 주기로 동작한다. 화면 갱신, 사용자 세션 생존 신호, 모터 제어는 목적도 시계도 다르다. [SessionClient.poll](../../robot_learning_workbench/src/robot_learning_workbench/ui/session_client.py#L91) · [read_events](../../robot_learning_workbench/src/robot_learning_workbench/ipc.py#L129)

### 2.4 프리뷰 한 프레임의 수명

`preview_session`이 현재 프로세스의 `video._preview_sink`를 임시로 설치한다. 프레임은 `side/wrist/sim_side/sim_wrist` 중 하나이며 선택된 `env_index`와 일치해야 한다. 기본 발행 간격은 카메라당 1/30초다. 다른 쓰기와 경합하면 비차단 `RLock` 획득을 포기한다. 이때 생략되는 데이터는 미리보기이며 녹화의 프레임 승인과는 별도다. [preview_session](../../robot_learning_workbench/src/robot_learning_workbench/preview.py#L15)

| 순서 | 실제 메모리·파일 작업 | 필요한 이유 |
|---|---|---|
| 1 | 카메라별 `generation`을 증가시키고 `slot = generation % 2`로 `preview/<camera>-0.ppm` 또는 `-1.ppm`을 고른다 | 슬롯 두 개로 공간을 제한하면서 직전 프레임을 동시에 읽을 수 있다 |
| 2 | 파일을 `mmap`한 뒤 첫 바이트를 `X`로 무효화한다. 연속 RGB 바이트와 P6 헤더를 쓰고 맨 마지막에 첫 바이트를 `P`로 바꾼다 | 헤더 주석에 실행 ID·카메라·20자리 세대 번호가 들어간다. 쓰는 중인 프레임을 판독기가 거를 수 있다 |
| 3 | 메타데이터를 `<camera>.json.tmp`에 쓰고 `os.replace`로 `<camera>.json`을 게시한다 | 픽셀 슬롯은 제자리에서 갱신한다. 원자 교체 대상은 현재 유효 슬롯을 가리키는 작은 JSON이다 |
| 4 | 판독기는 실행 ID·카메라·슬롯을 확인하고 PPM 바이트와 파일을 다시 열어 읽은 접두부를 모두 검증한다. 불일치하면 `None`이다 | 읽는 도중 슬롯이 재사용된 경우와 이전 실행의 프레임을 화면에 붙이지 않는다 |

세션 종료 시 sink를 복원하고 mmap·파일을 닫고 프리뷰 폴더를 정리한다. Curation 재생은 `interval_s=0`을 전달해 명시적으로 요청한 프레임을 게시한다. Real/Sim 렌더 자식의 내부 PPM 전송은 `render_transport.write_live_rgb`가 관리하는 별도 단계다. [슬롯 판독](../../robot_learning_workbench/src/robot_learning_workbench/preview.py#L75) · [재생 워커](../../robot_learning_workbench/src/robot_learning_workbench/ui/review_worker.py#L7) · [렌더 전송](../../robot_learning_workbench/src/robot_learning_workbench/robot/render_transport.py#L20)

### 2.5 제어·렌더·저장에 각각 소유자가 필요한 이유

- **Teleop.** `TeleoperationLoop`의 daemon 스레드가 `control.tick()`을 호출하고 한 주기에서 이미 쓴 시간을 제외해 대기한다. 목표는 30 Hz이며 SDK I/O 소요 시간이 길면 주기를 넘길 수 있다. `RLock`으로 최신 결과와 이력을 교환한다. 제어 이력은 180개, 소비 대기 한계는 300개다. 중단 시 이벤트를 세우고 최대 1초 join하며 상태를 확정하지 못하면 `unknown`을 전파한다. 제어기는 추종 오차 0.15 rad와 직전 목표 대비 변화량 0.05 rad의 교집합을 사용한다. 한 축에서 측정이 0.94 rad이고 직전 목표가 1.00 rad라면 허용 구간은 [0.79, 1.09]와 [0.95, 1.05]의 교집합 [0.95, 1.05] rad다. 정지한 Leader의 1.00 rad 목표는 여전히 그 안에 있다. 직전 목표와 측정의 차이가 0.15 rad를 넘으면 새 명령을 거부한다. [TeleoperationLoop](../../robot_learning_workbench/src/robot_learning_workbench/robot/teleop_loop.py#L10) · [Teleoperation](../../robot_learning_workbench/src/robot_learning_workbench/robot/supervised.py)
- **Real/Sim 렌더.** `RenderProcess`가 `start_new_session=True`로 자식을 띄운다. 최신 자세를 보여주는 live 요청과 특정 자세를 동결하는 capture 요청을 구분하며 캡처 ID가 일치해야 결과를 소비한다. `close`는 stop 파일, 최대 2초 대기, 그룹 `SIGTERM` 순으로 정리한다. 그룹이 5초 남으면 `SIGKILL`한다. 시리얼 제어기가 엔진을 직접 초기화하거나 캡처 PNG를 매 틱 디코딩하지 않아도 된다. [RenderProcess](../../robot_learning_workbench/src/robot_learning_workbench/robot/render_transport.py#L37) · [render_worker.run](../../robot_learning_workbench/src/robot_learning_workbench/robot/render_worker.py)
- **Snapshot.** `snapshot_writer`는 `ProcessPoolExecutor(max_workers=1)`에 `spawn` context를 준다. 부모의 열린 시리얼 자원을 fork로 물려받지 않게 한다. writer 초기화 시 OpenCV 스레드를 1개로 제한한다. `CaptureQueue`는 raw 저장 2건과 영속화 후 후처리 참조 2건을 구분한다. `SnapshotStore.prepare`가 `pending_<id>/`에 두 PNG와 `state.json`, `metadata.json`, 매니페스트·완료 표시를 만든다. `finish`에서 프로젝트 잠금 안에 누락 참조를 정리한 뒤 번호 디렉터리 발행과 인덱스 등록을 진행한다. 이전에 삭제된 번호가 새 캡처를 가리키는 일을 막는다. [writer와 큐](../../robot_learning_workbench/src/robot_learning_workbench/robot/snapshots.py#L10) · [저장소 구현](../../robot_learning_workbench/src/robot_learning_workbench/robot/snapshots.py#L287)
- **영상.** `AsyncVideoWriter`는 640×480 `uint8` RGB 프레임을 복사해 용량 8의 큐에 보낸다. 소비 스레드가 PyAV `libx264`, 30 fps, `yuv420p`, CRF 18, `veryfast`, 인코더 스레드 1개로 기록한다. `write`는 가득 찬 큐에 재시도하고 `offer`는 수용 여부를 즉시 돌려준다. 종료 시 인코더를 flush하고 기록한 수를 확인한다. 저장과 표시에서 어떤 프레임을 버릴 수 있는지 API에 드러난다. [data/video.py](../../robot_learning_workbench/src/robot_learning_workbench/data/video.py#L32)
- **실물 정책.** execute에서 `_InferenceWorker`는 크기 1인 큐를 가진 재사용 daemon 스레드다. 요청 결과를 `Future`로 돌려주며 드라이버를 호출하지 않는다. 제어 루프는 추론 대기 중에도 중단을 확인하고, 전송 시점의 관측으로 역변환·관절 한계·속도·스텝 제한을 적용한다. 종료 시 한정된 1초만 join하고 추론이 종료된 경우에만 정책을 reset한다. 느린 예측이 실행 종료나 안전 정지를 무기한 붙잡는 것을 막는다. [추론 워커와 제어 루프](../../robot_learning_workbench/src/robot_learning_workbench/robot/live.py#L102)

### 2.6 잠금, 원자 교체, 임시 디렉터리의 차이

| 보호 단위 | 쓰기 프로토콜 | 중단·동시 실행에서 얻는 성질 |
|---|---|---|
| Project의 Candidate 변경 | `candidate.py`의 모듈 함수 `exclusive(project)`가 working 디렉터리 FD에 `flock(LOCK_EX &#124; LOCK_NB)`를 획득하고 `run.lock`에 소유 정보를 남긴다. 같은 프로세스 안의 재진입을 구분한다 | 서로 다른 제작자가 같은 Project를 동시에 수정하지 못한다. 파일 이름의 존재만으로 활성 작가를 판정하지 않는다. [exclusive](../../real2sim_builder/src/real2sim_builder/candidate.py#L57) |
| 공용 Object Library | 등록 잠금과 버전 번호의 최댓값을 별도로 보존하고 등록할 자산을 검증한 뒤 공개한다 | 수동으로 최신 버전 폴더를 지워도 같은 번호를 새 내용에 발급하는 일을 막는다. [object_assets.py](../../real2sim_builder/src/real2sim_builder/object_assets.py) |
| 실행·상태 파일 | claim은 배타 생성, 공유 상태 JSON은 임시 파일 작성·동기화 후 `os.replace`. 출력 소유자는 별도 잠금 | 배타 생성은 첫 작성자를 선택하고, 원자 교체는 독자에게 이전 또는 새 완성본을 보인다. [IPC 기록](../../robot_learning_workbench/src/robot_learning_workbench/ipc.py#L23) · [출력 예약](../../robot_learning_workbench/src/robot_learning_workbench/run.py#L145) |
| Native 에피소드 | `.staging`에서 작업 파일을 준비하고 에피소드·세그먼트의 발행 절차를 거친다. `episode_committed` 소비 시 실제 발행 근거를 확인한다 | 중단된 녹화의 임시 프레임과 재개 시 읽을 수 있는 에피소드를 구별한다. [Native 저장소](../../robot_learning_workbench/src/robot_learning_workbench/data/native.py) · [커밋 이벤트 검증](../../robot_learning_workbench/src/robot_learning_workbench/ipc.py#L273) |

## 3장. 하드웨어 좌표계, 관절 보정과 카메라 광학

### 3.1 하나의 자세가 세 가지 숫자로 표현되는 이유

모터가 반환한 정수 엔코더 카운트, SDK가 사용자에게 보여주는 각도 또는 개방률, URDF의 회전 관절 좌표는 기준점과 단위가 다르다. 팔을 움직이는 계산에 필요한 것은 **이름과 순서가 확인된 여섯 개의 모델 라디안**이다. 그 위에 실물의 영점·처짐을 Sim 외형에 맞추는 보정이 추가된다. 어느 단계에서 변환했는지 구별해야 명령을 두 번 보정하거나 50% 개방을 50도로 해석하는 일을 피할 수 있다. [JOINTS와 보정 클래스](../../scene_contract/src/scene_contract/so101.py#L18) · [캡처 시 저장 필드](../../robot_learning_workbench/src/robot_learning_workbench/robot/capture.py#L213)

| 인덱스 | 이름 | SDK 정규화 | Precision 적용 후 |
|---|---|---|---|
| 0 | `shoulder_pan` | `DEGREES` | 베이스에 대한 어깨 회전, rad |
| 1 | `shoulder_lift` | `DEGREES` | 어깨 피치, rad |
| 2 | `elbow_flex` | `DEGREES` | 팔꿈치, rad |
| 3 | `wrist_flex` | `DEGREES` | 손목 굽힘, rad |
| 4 | `wrist_roll` | `DEGREES` | 손목 롤, rad |
| 5 | `gripper` | `RANGE_0_100`, 범위 0~100 개방률 | URDF의 그리퍼 회전 관절, rad. 모델 각도의 끝점은 해당 프로필과 URDF에서 읽는다 |

SDK 정규화 모드도 연결 검사 대상이다. 이 표의 순서가 `q_measured`, Sim 자세, 정책의 여섯 축을 비교할 때 쓰이는 순서다. 패킷 내부 사전의 반복 순서에 의존하지 않는다. [장치 검사](../../robot_learning_workbench/src/robot_learning_workbench/robot/devices.py#L208) · [values / joint_specs](../../scene_contract/src/scene_contract/so101.py#L142)

### 3.2 1단계 · SDK가 어떤 모터를 어떤 보정으로 여는가

장치 등록기는 Leader와 Follower에 각각 USB 식별자, 포트, SDK ID, `use_degrees=True`와 `calibration_dir`을 담은 프로필을 만든다. 보정 위치는 `calibration/<leader|follower>/<sdk-id>.json`이다. `capture.yaml`의 `inputs.device_profile`과 `leader_device_profile`이 해당 프로필을 연결한다. 실제 SDK 구성 시 지정된 보정 파일 이름이 `cfg.id + '.json'`이고 부모가 SDK의 보정 디렉터리인지 확인한다. 동명이거나 다른 장치의 편리한 기본 경로를 우연히 읽는 것을 방지한다. [장치 프로필 생성](../../robot_learning_workbench/src/robot_learning_workbench/robot/registration.py#L245) · [SDK 구성 검사](../../robot_learning_workbench/src/robot_learning_workbench/robot/configuration.py#L17)

관절별 `range_min=lo`, `range_max=hi`, 엔코더 분해능을 `P`라 하면 팔의 SDK 값은 `(raw − (lo+hi)/2) × 360 / (P−1)`도다. 그리퍼는 `100 × (raw−lo)/(hi−lo)`이고 drive mode 반전이 적용되는 설정에서는 `100−값`을 쓴다. `hi <= lo`이면 계산을 거부한다. 이 변환의 기준은 SDK 보정 구간이지 URDF의 0 rad 자세가 아니다. [native_from_raw / raw_from_native](../../scene_contract/src/scene_contract/so101.py#L229)

### 3.3 2단계 · Precision이 카운트를 모델 관절로 옮기는 법

1. **기준점으로 기울기와 영점을 정한다.** 프로필 스키마는 `so101.precision-calibration/1`, 매핑 메타데이터는 `so101.precision-joint-mapping/1`이다. 관절 항목에는 `anchor_raw`, `reference_angle_rad`, `rad_per_count`, 모델의 `limits`, 모터 분해능이 있다. 변환은 `q = reference_angle_rad + rad_per_count × (x − anchor_raw)`다. 부호 역시 이 기울기의 일부다. 예를 들어 기준점과 같은 정수 위치에서는 기울기의 부호와 무관하게 기준 각도가 나온다. [fit_joint / joint_angle](../../scene_contract/src/scene_contract/so101.py#L245)
2. **한 바퀴의 경계를 해소한다.** 기준점 부근의 변위는 `(raw − anchor + P/2) % P − P/2`다. 반 바퀴에서 2 count 미만으로 가까우면 어느 방향인지 정할 수 없어 거부한다. 런타임 `joint_raw_coordinate`는 URDF 각도 양 끝을 카운트로 역산해 범위를 만들고, `raw + nP`가 그 범위에 들어가는 정수 `n`을 찾는다. 가능한 가지가 0개면 한계 초과, 2개 이상이면 모호한 관측이다. 짧은 교정 시연의 최소·최대 카운트를 전체 가동 범위로 잘못 쓰지 않는다. [unwrap / joint_raw_limits / joint_raw_coordinate](../../scene_contract/src/scene_contract/so101.py#L245)
3. **관측과 명령의 권한을 나눈다.** `PrecisionMapper`의 관측 경로는 실제 raw와 SDK 정규화 값의 정합을 확인하고, 짧은 한계 초과가 관측되면 정해진 분기로 실제 값을 보존할 수 있다. 명령 경로는 모델·모터 한계의 공통 구간과 실제 표현 가능한 정수 goal을 요구한다. 일부 축만 교정한 프로필은 나머지 축에 기존 변환을 표시해 유지할 수 있지만, 해당 사실이 곧 6축 실물 구동 승인으로 이어지지는 않는다. [PrecisionMapper](../../scene_contract/src/scene_contract/so101.py#L348) · [command_limits](../../scene_contract/src/scene_contract/so101.py#L402) · [실물 구동 검사](../../robot_learning_workbench/src/robot_learning_workbench/robot/live.py)
4. **숫자와 URDF를 묶는다.** `mapper_from_scene`은 패키지 파일 검증 후 보정 레코드의 `kind='encoder_mapping'`, `application.mode='runtime'`, 요청된 phase와 role을 대조한다. 원본·실행 모델 SHA와 매핑을 확인한다. 고정 카메라 링크만 추가한 관측 모델 등 지원하는 파생 관계는 소스·실행 모델을 실제로 비교한다. 이미 모델에 구운 geometry 보정이 encoder 명령으로 다시 적용되는 일을 여기서 차단한다. [profile_for_model / profile_for_observation_model](../../scene_contract/src/scene_contract/so101.py#L489) · [mapper_from_scene](../../scene_contract/src/scene_contract/so101.py#L614)

**그리퍼 숫자를 해석하는 예.** 기존 `SO101SimJointMapper`의 기본값은 1%당 π/180 rad여서 100%가 100°에 해당한다. 이 경로의 근거 표시는 `legacy_unverified`다. 현재 장치에서 쓰는 Precision 좌표에는 교정된 그리퍼의 `rad_per_count`, 기준점, 모델 한계를 적용해야 한다. 캡처에 여섯 숫자가 있다는 사실만으로 둘 중 어느 변환을 적용했는지 알 수 없으므로 `sim_joint_mapping`과 `mapping_sha256`를 함께 보관한다. [기존 매퍼의 명시적 단위](../../scene_contract/src/scene_contract/so101.py#L152) · [매핑과 함께 캡처](../../robot_learning_workbench/src/robot_learning_workbench/robot/capture.py#L213)

### 3.4 3단계 · P2와 유효 관절 보정

**P2가 들어가는 위치.** 여기서 `q_real`은 Precision으로 디코딩한 여섯 개의 모델 라디안이다. P2는 특정 장치에서 선택·승인한 `effective_calibration.json` 프로필의 이름이며, 코드가 언제나 더하는 전역 상수 이름이 아니다. 파일 스키마는 `so101.device-effective-calibration/1`이다. `device_id`, `profile_name`, `mapping_identity`, `gravity_identity` 및 관절 계수를 검사한다. 실측 원본과 별도인 Sim용 자세를 산출하므로 같은 캡처를 다시 열 때 원래 측정값을 복원할 수 있다. [레코드 검사와 어댑터](../../scene_contract/src/scene_contract/effective_calibration.py#L63) · [프로필 승인](../../robot_learning_workbench/src/robot_learning_workbench/robot/effective_profile.py#L118)

**정변환.** 앞 다섯 축 각각에 다음 식을 적용하고 `q_sim[5] = q_real[5]`로 그리퍼를 통과시킨다.

```text
q_sim[i] = scale[i] × q_real[i] + offset_rad[i] + sag_rad_per_nm[i] × tau_g[i]
```

`scale`은 0.95~1.05, 오프셋 절댓값은 최대 0.15 rad다. 처짐 계수는 피치 축 세 개에서만 허용하고 절댓값은 최대 0.5 rad/(N·m)다. `DeviceJointAdapter` 구성 시 `GravityTorques`가 URDF의 시각·충돌 노드를 제외하고 `fusestatic=false`로 MuJoCo 모델을 한 번 컴파일한다. 별도 `MjData`와 이름으로 찾은 qpos·dof 인덱스를 사용한다. 매 틱 처짐 계수가 전부 0이면 토크 계산을 생략한다. 하나라도 있으면 중력을 `R_world_base.T @ [0,0,−9.81]`로 옮기고 `qvel=0`, `mj_forward` 후 `qfrc_bias`의 해당 여섯 값을 복사한다. 표시용/물리 실행용 시뮬레이터의 상태를 토크 계산이 변경하지 않는다. [EffectiveJointCalibration.apply](../../scene_contract/src/scene_contract/so101.py#L25) · [GravityTorques](../../scene_contract/src/scene_contract/so101.py#L103) · [DeviceJointAdapter](../../scene_contract/src/scene_contract/effective_calibration.py#L89)

**역변환.** 정책의 `q_sim_target`이 주어지면 실제 보낼 수 있는 `q_real_target`을 다음처럼 구한다. 정방향 `real_to_sim` 자체에서 모든 관측을 클램프하는 구조와 구분해야 한다.

| 조건 | 실제 연산 | 결과 또는 실패 |
|---|---|---|
| 공통 | 입력이 길이 6인 유한 벡터인지 확인. URDF 각 축의 범위와 호출자가 공급한 `(6,2)` 실물 한계의 교집합 계산 | 빈 교집합이면 명시적 오류 |
| 처짐 0 | 그리퍼용 scale=1, offset=0을 붙이고 `clip((target−offset)/scale, lower, upper)` | 선형 역산 한 번으로 종료 |
| 처짐 있음 | 위 선형해에서 시작해 `next = clip(q + (target − real_to_sim(q))/scale, lower, upper)`를 최대 10회 수행 | `max(abs(scale × (next−q))) <= 1e−6`이면 수렴. 한계 밖 방향의 잔차는 투영으로 제거 |
| 아직 미수렴 | `scipy.optimize.root(method='hybr', options={'maxfev':80})`로 투영 방정식을 푼 뒤, 유한성과 클램프된 해의 최대 잔차를 다시 검사 | 잔차가 1e−6을 넘으면 `ValueError`. 미검증 목표를 반환하지 않는다 |

실물 제어는 이 역변환 뒤에도 전송 시점의 속도·변화량 검사를 거친다. 프로필과 Precision 좌표 지문이 다르면 어댑터 구성부터 실패한다. 처짐이 동역학에 묶인 기록은 중력 기준 모델을 확인하고, 운동학 전용 지문이 있는 기록은 링크·조인트·한계를 확인한다. [sim_to_real](../../scene_contract/src/scene_contract/effective_calibration.py#L120) · [RealPolicyCalibrationAdapter](../../robot_learning_workbench/src/robot_learning_workbench/robot/effective_profile.py#L167)

**어떤 프로필을 쓰는가.** `pipeline_profile`의 탐색 순서는 ① 패키지 매니페스트에 고정된 파일 ② 선택된 configuration 옆 ③ 장치 프로필 경로 옆 ④ 확인된 Workspace의 `devices/so-101-device/effective_calibration.json`이다. 발견하지 못하면 미적용 사유 `profile_missing`, 실행 설정에서 껐으면 `disabled`가 기록된다. Prepare로 정해진 파일은 실행 때 SHA를 다시 검사한다. Source가 Leader로 조작되더라도 이 유효 보정의 기준은 패키지 안의 유일한 Follower 관측 매핑이다. [pipeline_profile / pipeline_joint_adapter](../../robot_learning_workbench/src/robot_learning_workbench/robot/effective_profile.py#L42) · [load_device_profile](../../real2sim_builder/src/real2sim_builder/device_calibration.py#L27)

### 3.5 광학 좌표와 세 종류의 픽셀 격자

카메라의 내부 파라미터 `K = [[fx,0,cx],[0,fy,cy],[0,0,1]]`는 카메라 좌표의 방향을 픽셀로 옮긴다. 초점거리와 주점 단위는 px다. 점 `(X,Y,Z)`는 카메라 **오른쪽 +X, 아래 +Y, 앞 +Z**로 표현한다. 핀홀 투영은 `u=fx·X/Z+cx, v=fy·Y/Z+cy`다. 1차 방사왜곡만 있는 예에서 정규화한 `x=X/Z, y=Y/Z`에 `1+k1·(x²+y²)`를 곱한 뒤 투영한다. 지원 벡터 전체는 OpenCV 모델을 사용한다. 광학 프레임을 렌더 카메라로 옮길 때 Y와 Z축을 뒤집는다. [카메라 규약](../../real2sim_builder/src/real2sim_builder/cameras.py#L9) · [render_pose](../../real2sim_builder/src/real2sim_builder/cameras.py#L276) · [project_pixels](../../real2sim_builder/src/real2sim_builder/cameras.py#L334)

| 격자 | 실제 변환 | 어디에 쓰는가 |
|---|---|---|
| 촬영 원본 | 센서 해상도, `raw_K`, `raw_distortion` 유지. 장치 Side 레코드는 `camera_source,resolution,K,distortion` 네 키, 640×480, 선택된 소스와 일치를 요구 | 원본 좌표의 CAD 특징점, 렌즈 왜곡을 포함한 Side TF 계산. 테스트 소스의 P2 예는 `fx=fy=678.4583967113678`, 주점 `(319.5,239.5)`, `k1=0.20032733099157438`이다. 이 예의 카메라 ID는 `memory:side`이며 실제 장치 설정을 조사한 값으로 해석해서는 안 된다. [Side 프로필](../../real2sim_builder/src/real2sim_builder/device_calibration.py#L10) · [코드의 수치 예](../../robot_learning_workbench/tests/test_mujoco_model.py#L393) |
| 실행용 무왜곡 | 왜곡이 있으면 `cv2.getOptimalNewCameraMatrix(K,D,size,0,size)[0]`, 없으면 K 유지. RGB는 `cv2.undistort` 또는 캐시한 `initUndistortRectifyMap(CV_32FC1)`과 선형 `remap` 사용. 라벨은 최근접 보간 | `camera_projection.json`에 원본과 `newCameraMatrix`를 같이 기록한다. 점 좌표도 같은 새 K로 `undistortPointsIter`(40회, ε=1e−12)해 이미지와 일치시킨다. [보정과 캐시](../../real2sim_builder/src/real2sim_builder/cameras.py#L135) · [Export 시 기록](../../real2sim_builder/src/real2sim_builder/export.py#L552) |
| 엔진 래스터 | 각 엔진의 광학 중심·픽셀 중심 약속으로 환산하고 필요한 경우 목표 격자로 리샘플링 | 동일한 행렬을 파일에 그대로 복사하는 것으로 엔진 간 픽셀 좌표 일치를 보장할 수 없기 때문이다. [MuJoCo / Isaac 래스터 변환](../../real2sim_builder/src/real2sim_builder/cameras.py#L111) |

MuJoCo 카메라에 쓰는 네 값은 `[fx, fy, w/2−(cx+0.5), (cy+0.5)−h/2]`다. 예를 들어 640×480에서 중앙 주점 `(319.5,239.5)`이면 마지막 두 값은 정확히 0이다. USD에서는 선택한 초점길이 `f`와 동일한 단위로 수평·수직 aperture를 각각 `w·f/fx, h·f/fy`, offset을 `−(cx−w/2)·f/fx, (cy−h/2)·f/fy`로 설정한다. Isaac의 정사각 픽셀 래스터에서는 `min(fx,fy)`로 시야를 확보하고 주점을 축별로 조정하며 스키마 주점에는 0.5를 더한다. 실행용 OpenCV pinhole 스키마는 왜곡 계수를 0으로 설정한다. 이 절차는 픽셀의 대응을 정의한다. 두 렌더러의 조명·셰이딩 결과까지 동일하게 만드는 검사는 아니다. [usd_pinhole_properties](../../real2sim_builder/src/real2sim_builder/cameras.py#L19) · [set_usd_pinhole / isaac_raster_intrinsics](../../real2sim_builder/src/real2sim_builder/cameras.py#L84)

### 3.6 로봇만 사용해 Side 카메라의 6자유도를 잠그는 과정

1. `robot_view`가 로봇 참조/링크만 남기고 `_level_scene`은 베이스 원점과 yaw를 유지하면서 world roll·pitch를 수평으로 만든다. 기존 측정 필드에는 `preserve`를 적용한다. 입력은 허용된 Side 이미지별 `{image_id, link, point_m, uv_px}`다. 3차원 점은 지정 링크의 로컬 m 좌표, 2차원 점은 원본 촬영 격자의 픽셀이다. [robot_view / _level_scene](../../real2sim_builder/src/real2sim_builder/calibration/side_lock.py#L18)
2. `align_side`는 적격 train 이미지와 캡처의 모델·매핑 정체성을 대조한다. 각 포즈의 측정 q와 유효 보정을 적용한 FK로 `T_world_link · [point_m,1]`를 계산한다. 같은 이미지·링크·점을 중복 제출하거나 화면 밖 UV를 주면 거부한다. 탁자·블록 위치, K와 관절 오프셋은 이 최적화의 변수가 아니다. [align_side](../../real2sim_builder/src/real2sim_builder/calibration/side_lock.py#L82)
3. `_fit`은 점 4개 이상, 평균을 뺀 점의 랭크 2 이상을 요구한다. `cv2.solvePnP(..., flags=cv2.SOLVEPNP_SQPNP)`로 초기 회전벡터와 평행이동을 얻고, `scipy.optimize.least_squares(loss='soft_l1', f_scale=4, max_nfev=200)`로 픽셀 잔차와 깊이 패널티를 줄인다. 투영 분모는 최소 0.005 m, 패널티는 `min(depth−0.02,0)×2000`이다. 해의 야코비안 랭크 6과 모든 점의 깊이 >0.02 m를 검사한다. 독립적으로 확정된 기존 포즈를 보호하는 분기는 그 포즈에서 오차를 평가한다. [_fit](../../real2sim_builder/src/real2sim_builder/calibration/side_lock.py#L50) · [확정 포즈·오차](../../real2sim_builder/src/real2sim_builder/calibration/side_lock.py#L176)
4. 같은 `q_measured`를 한 그룹으로 묶어 한 포즈씩 제외한다(LOO). 추정 포즈의 fold는 남은 점만으로 초기화한다. 베이스와 움직이는 링크의 점, 두 포즈 이상, 모든 적격 뷰의 대응점, 평가 가능한 모든 fold가 있어야 `READY_FOR_VISUAL_LOCK`이 된다. `report.json`은 정규화 야코비안 조건수, 적합 평균·최대 px, 포즈별 오차, 점 수로 가중한 LOO 평균·최대 px와 `physical_verified:false`를 담는다. 임의의 1~2 px 통과 임계값은 이 분기에 없다. [LOO와 보고](../../real2sim_builder/src/real2sim_builder/calibration/side_lock.py#L183)
5. Builder는 `side_lock.reviewed=true`와 위 상태를 함께 요구한다. 다음에는 FK에 붙은 Wrist의 `wrist_lock=true`와 적격 Wrist별 Native 렌더가 필요하다. 두 잠금 이후에야 환경 물체를 바꿀 수 있다. 잠긴 프레임의 월드 행렬 검사는 `atol=1e−9, rtol=0`이다. [제출 단계 게이트](../../real2sim_builder/src/real2sim_builder/submission_compiler.py#L514)

### 3.7 캡처의 시각 계약과 흐림 측정

- **정지 창.** `Stability`는 증가하는 host monotonic ns 샘플을 최대 600개 보관한다. 적어도 3개가 있고 0.6초 창의 시작을 덮어야 한다. 인접 샘플 간 공백 ≤0.2초, 팔 다섯 축 각각의 peak-to-peak ≤1°, 그리퍼 ≤2 percentage points일 때 안정이다. tip 위치가 있으면 중앙값으로부터의 최대 거리를 mm로 기록하며 이 수치는 안정 판정식에 들어가지 않는다. [Stability.assess](../../robot_learning_workbench/src/robot_learning_workbench/robot/capture.py#L36)
- **픽셀에 붙일 q.** `align_measured`는 `np.searchsorted`로 이미지 시각의 좌우 샘플을 찾는다. 정확히 같은 시각이면 그 행, 양끝 바깥이면 100 ms 이내인 가장 가까운 끝점, 사이면 양쪽이 각각 100 ms 이내일 때 선형 보간한다. 그리퍼는 왼쪽 값을 유지한다. 미래에 일어난 개폐를 이전 프레임에 섞지 않기 위해서다. [align_measured](../../robot_learning_workbench/src/robot_learning_workbench/robot/capture.py#L90)
- **저장 판정.** `prepare_snapshot`은 Side/Wrist 두 RGB, 해상도·축 순서·매핑, 최신 feedback과 history의 일치를 확인한다. 피드백과 카메라의 현재 시각 대비 나이는 각각 최대 200 ms, 프레임 읽기 종료와 feedback 차이는 최대 100 ms다. `covered`는 안정 상태, 100 ms 이하 샘플 간격, 프레임 읽기 시작~종료 전체가 안정 창에 포함됨을 요구한다. calibration 수집은 coverage 부족 시 거부하고 observation 수집은 저장 가능한 프레임에 `eligible=False`를 기록할 수 있다. [prepare_snapshot](../../robot_learning_workbench/src/robot_learning_workbench/robot/capture.py#L213)
- **영상 내용과 시간의 분리.** 프레임별 `blur_variance`는 회색 RGB에 `cv2.Laplacian(..., CV_64F).var()`를 적용한 값이다. `eligible = covered`이므로 민무늬 컵 안쪽이 흐림 지표만 낮다는 이유로 시간 정합에서 탈락하지 않는다. 결과에는 `q_measured, joint_skew_ns, read_start_ns, timestamp_ns, sequence, resolution` 등이 들어간다. `timestamp_kind='host_read_interval_not_exposure'`, `hardware_synchronized=False`도 함께 남겨 하드웨어 노출 동기와 구분한다. [blur_variance와 출력 스키마](../../robot_learning_workbench/src/robot_learning_workbench/robot/capture.py#L208)

## 4장. Builder가 Scene을 제작하고 검증·발행하는 과정

### 4.1 같은 Candidate 안에서도 쓰기 권한과 평가 권한이 다르다

`automation.run_scene_agent`가 `run_workspace`를 호출하면 호스트는 `_WorkspaceRun`을 만든다. 호출 순서는 입력 준비 → 체크포인트 확인·재개 → 제출 검토 루프 → 보고서 정리다. Agent는 작업 디렉터리에서 모델을 제안하고 실험할 수 있다. 정식 자산 등록·선택 점수·Candidate 저장·패키지 발행 권한은 Builder가 가진다. 예를 들어 Agent가 제출에 “검증 완료”라고 써도 Builder의 `validated.json`이 생기는 조건을 대신하지 못한다. [제작 진입점](../../real2sim_builder/src/real2sim_builder/automation.py#L67) · [run_workspace](../../real2sim_builder/src/real2sim_builder/agent_workspace.py#L344)

**동결된 Project의 깊이.** 신규 입력은 Candidate 기준 `workspace/work/inputs/project/root/`에 만든다. 이 임시 Project에서 `root.parent.parent`는 `inputs/`다. 따라서 원본에서 Project와 같은 Workspace에 있던 `../../object_assets/<id>/<version>/...`를 복사본에서도 같은 상대 경로로 해석한다. `inputs/root/` 한 단계로 줄이면 같은 표현이 작업 영역의 다른 부모를 가리킨다. 임시 Project에는 `project.yaml`, `working/owner.json`, `working/state.json`, 허용된 `input/evidence.yaml`만 필요한 범위로 구성한다. Agent용 `inputs/AGENTS.md`는 배포된 Scene 제작 지침에서 복사한다. [Project.workspace](../../real2sim_builder/src/real2sim_builder/project.py#L198) · [frozen_project_path](../../real2sim_builder/src/real2sim_builder/files.py#L158) · [_prepare_inputs](../../real2sim_builder/src/real2sim_builder/agent_workspace.py#L392)

| 입력 종류 | Agent 작업공간에 들어가는 것 | Builder가 지키는 경계 |
|---|---|---|
| 정합 `training_ids` | 허용된 실제 RGB, q, 모델/매핑 식별 정보, 바인딩된 train 마스크·랜드마크. 존재하면 허용된 Pair 기준 영상·레코드도 동결 | 소스 SHA 확인 → 격리 루트 내부 경로 확인 → 복사 → 목적지 SHA 대조. 데이터가 복사 도중 바뀌면 중단 |
| 휴대폰 사진·외형 근거·기타 자료 | 선택한 사진과 모델 참조, 허용된 SDK 외형 참고, 문서·로봇 파일·영상. 자료에는 출처 경로·확장자·MIME·SHA를 기록하고 영상에는 허용된 `frame_ids`를 기록 | CAD/URDF/USD의 종속 파일도 확인한다. 선택 자료의 결함은 `reference_issues`에 기록할 수 있다. 외형 근거를 측정 q가 있는 기하 근거로 승격하지 않는다 |
| `comparison_ids` | 작업용 context에는 빈 목록. 이 뷰의 원본 RGB를 모델링 Agent에게 주지 않는다 | 호스트는 선택한 비교 뷰를 후보 퇴보 검사에 쓸 수 있다. 이 용도로 사용한 뷰와 최종 독립평가용 뷰를 구분한다 |
| 독립/예약된 근거 | 입력 후보를 만들 때 validation 행과 예약 ID를 따로 모으고, 같은 RGB SHA·그룹 및 관련 경로·원본 영상 해시를 검사한다 | 다른 이름의 파일, 같은 원본에서 추출한 프레임, 같은 세션의 매니페스트를 통해 숨긴 대상이 따라오는 것을 막는다 |
| 공용 Library | 버전별 매니페스트와 구성 파일의 바이트, `library.json`의 ID·버전·치수·충돌 상태 | 목록을 동결할 때 손상된 버전은 개별 격리한다. 제출 때는 그 시점의 카탈로그 SHA와 다시 대조한다 |

**캡처 매니페스트도 데이터다.** `_freeze_capture_sessions`는 허용된 뷰를 매니페스트와 Snapshot ID별로 묶는다. 해당 Snapshot의 모든 원본 RGB가 허용된 경우만 `COMPLETE`, `metadata.json`, 선언된 파일들을 포함한다. 세션 전체가 허용됐으면 기존 SHA를 유지한다. 일부 Snapshot만 허용됐으면 `snapshots` 배열을 다시 만들고 **새 매니페스트의 SHA**를 작업용 `capture_sessions`에 기록한다. 이로써 미리보기에서도 봉인된 캡처를 재검사할 수 있고 제외한 캡처의 행과 해시는 노출하지 않는다. [세션 동결](../../real2sim_builder/src/real2sim_builder/workspace_inputs.py#L108) · [자료·영상·카탈로그 동결](../../real2sim_builder/src/real2sim_builder/workspace_inputs.py#L164) · [입력 역할 결정](../../real2sim_builder/src/real2sim_builder/workspace_inputs.py#L499)

### 4.2 Codex와 Blender는 어떻게 호출되는가

- **계정 조회와 제작 실행.** `codex_cli.AppServer`는 `codex app-server --listen stdio://`를 단시간 띄워 `initialize` 후 한 줄씩 JSON 요청을 보낸다. 증가하는 요청 ID·selector·기한을 써서 응답을 대응시킨다. CLI 버전·로그인·지원 모델·사용량을 조회하는 경로다. 실제 제작은 `_execute_session`에서 별도 `codex ... exec` 명령으로 수행한다. 실행 과정은 JSON 이벤트로 읽고, 재개할 때는 `resume <thread-id> -`를 쓴다. 종료 코드뿐 아니라 세션 이벤트와 이번 시도의 새 제출 여부를 확인한다. [AppServer](../../real2sim_builder/src/real2sim_builder/codex_cli.py#L221) · [상태 조회](../../real2sim_builder/src/real2sim_builder/codex_cli.py#L288) · [실제 제출 요청](../../real2sim_builder/src/real2sim_builder/agent_workspace.py#L135)
- **재개.** 공식 대화의 식별자와 Candidate의 파일은 별도로 관리한다. 대화를 재개할 수 없는 경우 기존 작업 파일을 읽는 복구 모드가 있다. Builder는 재개 전 동결 입력의 파일 해시, 구성과 seed 서명, draft/validated 영수증을 확인한다. 강제 종료 전에 나온 제출 파일은 검증 절차에 다시 넣는다. 이미 확정된 영수증과 현재 Scene 서명이 일치하면 같은 제출을 다시 생성할 필요가 없다. [CLI 이벤트 처리](../../real2sim_builder/src/real2sim_builder/codex_cli.py#L80) · [재개와 복구](../../real2sim_builder/src/real2sim_builder/agent_workspace.py#L473)
- **외부 Blender.** 호스트의 `rendering.invoke`는 기능 가용성을 확인하고 `request.json`을 쓴다. `blender --background -noaudio --factory-startup --python-exit-code 1 --python blender_worker.py -- --blender-worker <request.json>`을 독립 프로세스 그룹으로 실행한다. stdout·stderr는 `blender.log`, 성공 출력은 `result.json`이다. sandbox 대상은 별도 환경과 실행 prefix를 사용한다. 이 함수의 기본 제한 600초는 한 Blender 호출의 기한이다. 루프는 0.1초마다 자식과 중단 요청을 확인하고 필요 시 그룹을 종료한다. Agent의 모델링 실험과 호스트의 공식 MuJoCo 관측 검토는 서로 다른 호출이다. [invoke](../../real2sim_builder/src/real2sim_builder/rendering.py#L183) · [Blender 작업자](../../real2sim_builder/src/real2sim_builder/blender_worker.py) · [Agent의 파일 접근 설정](../../real2sim_builder/src/real2sim_builder/codex_cli.py#L384)

**파일 시스템의 경계.** 제작 CLI에는 작업 디렉터리 쓰기, `inputs/` 등 명시 경로 읽기, Codex 자격·세션 저장소 접근 거부 규칙을 전달한다. 실험 셸의 네트워크와 웹 검색을 끄고 환경 상속에서 자격 관련 키를 제외한다. 로컬 실험용 `trial_result`는 처음에 동결 입력을 `work/preview/`로 복사해 변경 가능한 시험 Project를 열고, 그곳에 제출을 컴파일한다. 이 실험의 점수가 곧 호스트 영수증이 되지는 않는다. [sandbox_args](../../real2sim_builder/src/real2sim_builder/codex_cli.py#L384) · [실행 인자](../../real2sim_builder/src/real2sim_builder/agent_workspace.py#L223) · [trial_result](../../real2sim_builder/src/real2sim_builder/agent_workspace.py#L32)

### 4.3 제출을 Scene으로 컴파일할 때 무엇을 신뢰하는가

1. `compile_scene`이 허용하는 최상위 키는 `scene, assets, needs, decision, landmarks, remove_objects, side_lock, wrist_lock`이다. Scene 안에서 편집 가능한 그룹은 `objects, cameras, frames, lights, uncertainties, geometry_constraints`다. 원래의 자산 사전, Scene 정체성, Rig·workflow·evidence 연결을 통째로 갈아 끼울 수 없다. `world`와 `robot_link_*` FK 프레임은 원본과 대조한다. [compile_scene](../../real2sim_builder/src/real2sim_builder/submission_compiler.py#L107)
2. 기존 Asset Version을 제안하면 `_asset_operation`이 매니페스트가 동결 카탈로그에 있고 SHA가 같은지 검사한다. 새 USDA면 `owned_file`로 제출 소유 경로인지 확인한다. 경로 탈출·심볼릭 링크·외부 하드링크를 배제하고 Native 종속 파일도 대조한다. 검증된 치수·종속 파일 SHA·선택적 blend SHA가 생성 요청의 식별에 쓰인다. 정식 등록 뒤 `instance_operation`으로 시각 모델·충돌·버전을 Scene 인스턴스에 연결한다. 영수증에는 `manifest_sha256`과 `EXACT_LIBRARY_VERSION` 또는 `VALIDATED_USDA_SUBMISSION`이 남는다. [owned_file / _asset_operation](../../real2sim_builder/src/real2sim_builder/submission_compiler.py#L11)
3. Object Library의 `inspect_usda`는 default Prim, 미터 단위·Z up, 루트 identity 변환, Mesh 존재, 정적인 속성을 확인한다. 조작 물체 자산 자체에 RigidBody/ArticulationRoot를 구워 넣는 것을 거부한다. 같은 컵을 Scene마다 다른 포즈와 물리 역할로 배치할 수 있도록 자산의 모양과 인스턴스의 물리를 나눈 것이다. `library_write`는 Project 잠금과 공용 `.register.lock`을 함께 잡는다. [Library 잠금과 USD 검사](../../real2sim_builder/src/real2sim_builder/object_assets.py#L43)
4. `editing.preserve`는 측정·보정 근거가 있는 필드를 보존한다. 특정 물체에 한정된 편집에서는 `check_scope`가 다른 물체·허용 외 필드·이미 채택된 자산 제자리 변경을 거부한다. `use_object_asset`에서도 기존 실측 축과 버전 치수를 대조한다(`rtol=.02, atol=1e−5`). 제출자가 새 치수를 “실측”이라고 주장하면 공인된 메모 문구와 축별 근거가 필요하다. 초안 모드는 부분적으로 유효한 물체·카메라를 보존하고 결함을 `needs`에 남길 수 있다. 완성 제출의 미확인 collision과 동일하게 취급하지 않는다. [preserve / check_scope / apply](../../real2sim_builder/src/real2sim_builder/editing.py#L10) · [측정과 초안](../../real2sim_builder/src/real2sim_builder/submission_compiler.py#L36)
5. 관측 연결은 호스트에서 수행한다. Agent가 제출한 랜드마크에 원본 이미지·프레임 근거를 요구하고, 바뀐 관측 기준으로 비교할 경우 이전 후보도 같은 근거로 평가한다. Refit은 출발 Scene에서 유효한 잠금을 상속할 수 있다. 카메라 물리 이동으로 다시 잠그도록 선택했으면 Side → Wrist → 물체 순으로 진행한다. 사용자가 고정한 물체나 FK 변경 권한이 여기서 새로 생기지 않는다. [랜드마크·관측 바인딩](../../real2sim_builder/src/real2sim_builder/submission_compiler.py#L297) · [잠금 상속과 단계 검사](../../real2sim_builder/src/real2sim_builder/submission_compiler.py#L468) · [Refit 초기화](../../real2sim_builder/src/real2sim_builder/agent_workspace.py#L392)

### 4.4 각 관측을 재현하고 채택을 결정하는 법

**호스트에서 하는 비교.** `alignment_metrics`는 관측 행에 맞는 실물 RGB와 자세를 불러오고 `observation_scene`에서 측정 관절·FK·장착 카메라를 해당 포즈로 재현한다. MuJoCo GL이 이미 다른 설정으로 초기화된 호스트는 호환 가능한 별도 비교 워커를 사용할 수 있다. 렌더러는 구조 재사용 여부와 현재 관측 Scene을 구별해 갱신한다. 따라서 2번째 포즈의 랜드마크는 그 포즈의 카메라로 투영한다. 마스크가 있는 물체는 실루엣 IoU·중심 오차, 바인딩된 랜드마크가 있는 물체·프레임은 재투영 오차, RGB에서는 MAE·RMSE·edge IoU 등을 계산한다. `side_by_side, overlay, diff, outline` 이미지와 카메라별 시트가 이 비교에서 나온다. [관측별 렌더러](../../real2sim_builder/src/real2sim_builder/rendering.py#L28) · [Renderer](../../real2sim_builder/src/real2sim_builder/mujoco_renderer.py#L112) · [alignment_metrics와 비교 워커](../../real2sim_builder/src/real2sim_builder/validation.py#L800) · [관측 Scene 구성](../../real2sim_builder/src/real2sim_builder/capture.py)

**서로 비교할 수 있는 값 만들기.** `fitting_scores`는 `[image_id, camera_type, q_measured, split]`에 물체·지표명·근거 출처까지 붙여 키를 만든다. train과 선택 보호용으로 명시한 validation만 들어가며 `use_for_best_selection=False`는 제외된다. 마스크의 IoU가 0이라 중심이 없으면 해상도의 대각선 길이를 중심 오차로 쓴다. RGB 프록시는 유한한 세 값이 모두 있을 때만 사용하며 `robot_context_only`에는 이 프록시를 추가하지 않는다. [fitting_scores](../../real2sim_builder/src/real2sim_builder/fitting_scores.py#L17)

**균등 평균의 예.** 같은 카메라·이미지·물체/링크에서 여러 px 지표가 있으면 그 평균을 먼저 낸다. 이어 그 이미지의 물체들, 그 카메라의 이미지들, 마지막으로 카메라들의 평균을 낸다. 예를 들어 Side 8장의 평균이 2 px, Wrist 2장의 평균이 8 px면 종합값은 5 px다. 관측이 많은 Side가 80%를 차지하지 않는다. `max_group_px`는 원시 특징점 하나의 최댓값이 아니다. 구현은 요약에 들어온 **개별 px 지표 행**(랜드마크 그룹 RMSE 또는 중심 오차)의 최댓값을 쓴다. 같은 물체의 RMSE와 중심 오차를 먼저 평균한 값의 최댓값과도 다를 수 있다. [_pixel_summary](../../real2sim_builder/src/real2sim_builder/fitting_scores.py#L61)

| 판정 순서 | 조건 | 결과 |
|---|---|---|
| ① 근거 일치 | 공통 지표가 없거나 이전에 보호하던 기하 근거가 사라짐. 교체한 Agent 추정 형상에만 의존하던 관측에는 별도 예외가 있다 | `INCOMPARABLE` |
| ② 심각한 국소 악화 | 개별 px 행에서 `after−before > 3` **동시에** `after > 6`, 또는 전체 최대 그룹 오차가 3 px 초과 증가 | `REGRESSED` |
| ③ 비교 뷰·실루엣 보호 | 비교 세트의 균등 평균 증가, 비교 세트 최대 그룹 오차 3 px 초과 증가, 또는 실루엣 IoU 0.10 초과 하락 | `REGRESSED`. px 경계 반올림 여유 1e−9, IoU 여유 1e−6 |
| ④ 채택 | 위를 통과하고 전체 대응 px 균등 평균이 0.25 px 이상 감소 | `IMPROVED`. 결과에 `pixels, train_pixels, comparison_pixels`와 카메라별 요약을 기록 |
| ⑤ 픽셀 근거가 없는 경우 | train 실루엣 개선, 또는 대응 기하가 없고 일부 train RGB 프록시 개선 | 조건에 맞으면 `IMPROVED`. 프록시만 있으면 `geometry_evaluated=False` |
| ⑥ 나머지 | 비교 가능하지만 위 채택 조건에 미달 | `NO_CHANGE`. 기존 선택을 유지 |

예를 들어 다른 조건이 같고 Side가 5→3 px, Wrist가 4→4.5 px이면 평균은 4.5→3.75 px다. Wrist가 train이라면 +0.5 px는 구체적인 경고로 남으면서 채택 가능하다. Wrist가 유일한 **별도 비교** 뷰라면 비교 평균이 증가하므로 같은 숫자로도 거부된다. RGB 프록시 악화 경고 자체는 기하 결과의 거부권이 없다. 0.001 px는 개별 변화 기록을 위한 노이즈 기준이다. [compare_fitting_scores](../../real2sim_builder/src/real2sim_builder/fitting_scores.py#L87)

**순수 판정과 저장을 분리한 이유.** `review_transition`은 선택 결과·미완성 여부·누락 뷰·점수·Refit·Agent 결정을 받아 `(partial, retain_previous, rejection, publish_draft)`만 돌려준다. `receipt_transition`은 현재 서명과 seed·draft·validated 사이의 관계로 `current/replay`를 선택하거나 중간 변경을 거부한다. 두 함수 모두 파일을 쓰지 않는다. `_WorkspaceRun._review_submissions`가 이 결정을 소비하고 `_publish_scene_receipt`가 Scene 검증·scope·측정 보호를 확인한 뒤 영수증부터 게시하고 Candidate를 저장한다. 저장 도중 종료된 경우 재개가 가능한 순서다. 처리 가능한 저장 예외에는 이전 영수증을 복구한다. [순수 상태 전이](../../real2sim_builder/src/real2sim_builder/fitting_scores.py#L183) · [영수증 게시](../../real2sim_builder/src/real2sim_builder/agent_workspace.py#L312) · [검토 루프](../../real2sim_builder/src/real2sim_builder/agent_workspace.py#L548)

### 4.5 결과를 찾는 법과 Track 2의 증거 저장 구조

아래는 코드가 쓰는 신규 Candidate의 상대 경로다. 번호와 SHA는 실행마다 바뀐다. 해당 검토·발행 단계에 도달했을 때만 각 파일이 생긴다.

```text
scratch/agent/<candidate>/
├── candidate_scene.yaml
├── metrics.json
├── workspace/
│   ├── draft.json                         초안 영수증
│   ├── validated.json                     검증 영수증
│   ├── work/inputs/project/root/          Agent 실험용 입력 Project
│   ├── work/feedback.json                  Agent에게 공개한 검토 결과
│   ├── work/review_images/<sha256>.png     허용된 피드백 이미지 사본
│   └── validations/review_NNN/            Builder의 검토 회차
├── evidence/assets/<sha256>.png           호스트가 소유하는 이미지 원본
├── evidence/index.html                    사람이 여는 보고서
├── fitting/final/manifest.json            채택한 비교 매니페스트 참조
└── checkpoints/checkpoint_NNN/
    ├── manifest.json                      서명·점수·구성 파일 참조
    ├── scene.yaml                         복구할 Scene
    └── payload/                           보존할 가변 파일
```

- **이미지 한 벌, 용도별 참조.** `publish_comparison`이 비교 루트의 시트와 `previews/<뷰>/*.png`를 읽어 각 바이트 SHA를 계산한다. 새 해시는 목적지 부모에 `NamedTemporaryFile`을 만들고 복사 → SHA 재검사 → `os.replace` 순으로 게시한다. 기존 해시는 실제 바이트를 검증해 재사용한다. `real2sim.comparison-assets/1` 매니페스트가 논리 이미지명에 `{path,sha256}`를 연결한 다음에만 원래 위치의 PNG를 지운다. 여기서 원자 교체가 보장하는 것은 미완성 PNG가 정식 해시 이름으로 노출되지 않는다는 점이다. [_publish_bytes / publish_comparison](../../real2sim_builder/src/real2sim_builder/visual_evidence.py#L32)
- **선택과 복구.** `visual_review.json`에는 비교 디렉터리·상태와 매니페스트 참조가, `fitting/final/manifest.json`에는 채택된 비교의 참조가 들어간다. `retain_fitting`은 Scene·scope·지표의 입력 서명을 검사하고, 새 체크포인트를 임시 디렉터리에서 조립한다. `real2sim.fitting-checkpoint/2`는 이미지에는 기존 참조를, 보존해야 할 가변 파일에는 번호가 붙은 payload 경로를 기록한다. 따라서 체크포인트마다 `files/fitting/final/previews/...` 트리를 다시 만들 필요가 없다. [최종 비교와 체크포인트](../../real2sim_builder/src/real2sim_builder/visual_evidence.py#L107)
- **Agent와 사람에게 주는 것이 다르다.** `_save_review_feedback`은 train ID로 관측 행·변화 행을 제한하고, 피드백용 나란히 보기 이미지를 작업 디렉터리에 별도로 복사한다. 호스트 증거와 하드링크를 공유하면 Agent의 쓰기가 공식 증거를 바꿀 수 있기 때문이다. 같은 피드백도 검토 폴더의 `feedback.json`은 보관본 상대 경로, 작업용 `feedback.json`은 Agent가 열 수 있는 사본 경로를 쓴다. [호스트/작업용 피드백](../../real2sim_builder/src/real2sim_builder/agent_workspace.py#L919) · [feedback_image](../../real2sim_builder/src/real2sim_builder/visual_evidence.py#L97)
- **사람용 보고서와 구형 데이터.** `rebuild_index`는 공식 비교·잠금·검토에서 최종 요약, 회차별 지표, Side/Wrist 시트와 개별 뷰를 연결한다. `files.evidence_path`는 Candidate 밖 경로·상위 이동·symlink를 거부하고 `evidence_member`는 SHA를 검사한다. 과거의 `difference.png`와 `silhouette_overlay.png`, `fitting/checkpoints/.../files/`, `inputs/scenes/experiment`에는 각각 구형 판독 경로가 있다. 신규 파일의 표준명은 `diff.png`, `outline.png`다. 예전 산출물을 읽기 위해 재생성할 필요가 없다. [HTML 재구성](../../real2sim_builder/src/real2sim_builder/visual_evidence.py#L386) · [경로와 호환 판독기](../../real2sim_builder/src/real2sim_builder/files.py#L143)
- **검증 영수증의 의미.** `draft.json`은 staged Scene 경로·SHA, 부모 서명, 결과 서명, `needs`를 담는다. `validated.json`은 검증된 Scene SHA·서명·보고서·검증기 지문과 `validation_contract_version`을 가진다. 현재 버전은 `workspace-validation/1`이다. 검증기 소스 묶음의 해시는 출처로 보존한다. 버전이 있는 영수증은 64자리 지문 형식과 계약 버전을 확인하고, 버전 없는 과거 영수증은 명시한 여섯 지문만 허용한다. 이 호환성 검사는 실제 Scene이나 입력 해시 검사를 대체하지 않는다. [draft 영수증](../../real2sim_builder/src/real2sim_builder/agent_workspace.py#L333) · [validated 영수증](../../real2sim_builder/src/real2sim_builder/agent_workspace.py#L957) · [지문 정책](../../real2sim_builder/src/real2sim_builder/workspace_fingerprints.py#L29)

### 4.6 같은 Scene을 두 엔진으로 발행하는 과정

**발행 시점.** 자동화는 초기 제작에서 저장된 구조 초안인 `PARTIAL_DRAFT`, 또는 선택 체크포인트가 있는 `DRAFT_READY`를 구분한다. Refit의 부분 초안에는 초기 제작의 구조 초안 예외를 쓰지 않는다. 리뷰 패키지 이름은 `<candidate>-review-<checkpoint>` 또는 초안 서명 기반이다. 기존 목적지가 있으면 매니페스트·출처·서명을 확인해 재사용하거나 다른 이름을 확보한다. 검토용 발행에는 `allow_unvalidated` 경로가 있으므로 단지 `exports/`에 보인다는 사실만으로 독립평가 통과를 추론할 수 없다. [run_scene_agent](../../real2sim_builder/src/real2sim_builder/automation.py#L67) · [export_revision](../../real2sim_builder/src/real2sim_builder/export.py#L454)

| 파일 | 누가 만들며, 다음 단계가 무엇을 읽는가 |
|---|---|
| `authored_scene.json` | Builder가 제작 Scene과 자산 참조를 패키지 안에서 해석 가능한 형태로 보존한다. Workbench/검증기는 여기서 제작 시 카메라 역할과 장착 등도 확인한다. [export_revision](../../real2sim_builder/src/real2sim_builder/export.py#L454) · [native_profiles](../../real2sim_builder/src/real2sim_builder/registration.py#L8) |
| `scene.json`, `calibration.json` | 공통 패키지 로더가 읽는 Scene/보정 계약. 프레임, 물체, 로봇, 엔진 asset 경로와 관측·명령 매핑을 담는다. 필요한 경우 `effective_calibration.json`도 별도 파일로 고정한다. [_scene_spec](../../real2sim_builder/src/real2sim_builder/export.py#L230) · [load_scene](../../scene_contract/src/scene_contract/package.py#L546) |
| `camera_projection.json` | 변환 대상 카메라의 원본 K·왜곡과 실행용 무왜곡 K를 함께 담는다. 원자료와 학습/센서 입력 픽셀을 왕복 해석할 때 사용한다. [카메라 Export](../../real2sim_builder/src/real2sim_builder/export.py#L552) |
| `scene.xml`, `scene_base.xml`, `objects/<id>.xml` | 신규 모듈형 MuJoCo 바인딩의 전체 진입점·상시 모델·Recipe 선택 물체. 어떤 파일이 어느 역할인지는 `robot.bindings.mujoco.modules`에 선언한다. [export_articulation](../../real2sim_builder/src/real2sim_builder/exporters/mjcf.py#L138) |
| `scene.usda`, Isaac robot asset | OpenUSD Scene 레이어와 참조할 로봇 Articulation. 엔진의 Scene 진입점과 `robot.bindings.isaac.asset_path`는 서로 다른 역할이다. [usd.export](../../real2sim_builder/src/real2sim_builder/exporters/usd.py#L18) · [compose_robot](../../real2sim_builder/src/real2sim_builder/exporters/isaac_robot.py#L323) |
| `manifest.json`, `provenance.json`, `execution_profiles.json` | 순서대로 파일별 식별, 제작 출처, 엔진별 Pose/Physics 실행 설정을 보존한다. 같은 Scene 이름만 보고 실행 경로를 선택하지 않아도 된다. [Export 최종화](../../real2sim_builder/src/real2sim_builder/export.py#L703) · [등록](../../real2sim_builder/src/real2sim_builder/registration.py#L95) |

**MuJoCo 모델을 굽는 순서.**

1. `mjcf.export`가 Scene의 배치·카메라·조명·자산을 MJCF로 옮긴다. `robot_xml`은 URDF를 파싱해 고정 베이스가 하나이고 가동 관절 집합이 SO-101의 6개 이름과 정확히 같은지 검사한다. 부모·자식 링크를 따라 joint origin의 XYZ·RPY, 축, 한계, 명시적 관성과 충돌·시각 형상을 옮긴다. 회전행렬에서 만든 SciPy quaternion(x,y,z,w)은 MJCF 순서(w,x,y,z)로 바꾼다. 모델에 구운 잔차를 이 단계에서 다시 오프셋으로 더하지 않는다. [mjcf.export](../../real2sim_builder/src/real2sim_builder/exporters/mjcf.py#L32) · [robot_xml](../../real2sim_builder/src/real2sim_builder/exporters/mjcf_articulation.py#L40)
2. `export_articulation`이 전체 조립 모델에서 `spawn_mode(obj)=='recipe'`인 top-level body만 꺼낸다. task object에는 독립 `freejoint`가 필요하다. 각 모듈에는 해당 body가 참조하는 자산만 포함한다. include 사이에 같은 이름이 충돌하지 않도록 내부 선언명을 다시 쓰고, 실제 메시 파일은 기존 상대 경로를 사용한다. 베이스에는 로봇·액추에이터·고정 환경·카메라·조명이 남고, 전체 진입점은 base와 물체 모듈을 `<include>`한다. [export_articulation](../../real2sim_builder/src/real2sim_builder/exporters/mjcf.py#L138)
3. `verify_articulation`은 전체 진입점과 base를 실제 MuJoCo로 로드해 등록된 모듈 목록, 이름 있는 관절·액추에이터, 물체 포함 범위, 카메라 격자를 확인한다. 이 구조는 같은 엔진에서 전체 물체를 보는 Pose 실행과 일부만 선택하는 Physics 실행이 같은 base를 쓰게 한다. 베이크가 `ValueError`로 불가능한 리뷰 패키지는 `articulation_bake_error`를 남길 수 있다. 이때의 파서 성공과 모듈형 Physics 준비 성공을 구분한다. [verify_articulation](../../real2sim_builder/src/real2sim_builder/exporters/mjcf.py#L202) · [베이크 실패 처리](../../real2sim_builder/src/real2sim_builder/export.py#L705)

**Isaac 모델을 굽고 참조하는 순서.**

1. `exporters/usd.py:export`는 Scene 레이어를 **USDA 텍스트**로 작성한다. default prim `Scene`, 미터 단위·Z up, Xform·Mesh·카메라·조명·재질·충돌 선언을 기록한다. 로봇의 운동학 레이어를 만들고 검증하는 작업은 `exporters/isaac_robot.py`가 맡는다. Rig companion 또는 출발 Revision에 고정된 Isaac 자산은 `resolve_isaac_robot_asset`이 출처와 종속 파일 SHA를 확인해 선택한다. [usd.export](../../real2sim_builder/src/real2sim_builder/exporters/usd.py#L18) · [로봇 자산 선택](../../real2sim_builder/src/real2sim_builder/export.py#L423)
2. `author_articulation`은 `Usd.Stage.CreateNew`, `UsdGeom.Xform.Define`으로 계층을 만들고, 링크에 `UsdPhysics.RigidBodyAPI`와 `MassAPI`를 적용한다. 메시·박스·구·원통은 `UsdGeom.Mesh/Cube/Sphere/Cylinder`, collision은 `CollisionAPI`와 메시용 `MeshCollisionAPI`, 시각 재질은 `UsdShade.Material/Shader/MaterialBindingAPI`가 담당한다. 그리퍼 패드에는 물리 재질을 바인딩한다. PhysX 패드·finger hull의 접촉 속성은 `prim.AddAppliedSchema('PhysxCollisionAPI')`와 `CreateAttribute`로 직접 작성한다. contact offset은 0.0005 m, rest offset은 0 m이고 패드 물리 재질의 정·동마찰은 각각 1, 반발계수는 0이다. 이 함수에 `from pxr import PhysxSchema`가 필요하다고 가정할 이유는 없다. [형상·재질](../../real2sim_builder/src/real2sim_builder/exporters/isaac_robot.py#L60) · [관성과 패드](../../real2sim_builder/src/real2sim_builder/exporters/isaac_robot.py#L134)
3. 고정 베이스의 `ArticulationRootAPI`는 world와 base를 연결하는 **root fixed joint**에 적용한다. 각 회전축은 정규화한 URDF 축에 로컬 X를 맞추는 `Rotation.align_vectors`로 두 링크의 joint frame을 구성한다. USD 축 속성은 X, 회전 한계는 URDF rad를 degree로 바꾼 값이다. `DriveAPI.Apply(...,'angular')`에 force·최대 effort·목표 0을 기록한다. 고정 링크와 광학 프레임도 변환 계층에 남긴다. `verify_articulation`은 0자세 FK, 충돌과 관성, 축·한계·드라이브를 대조한다. [관절 저작](../../real2sim_builder/src/real2sim_builder/exporters/isaac_robot.py#L203) · [검증](../../real2sim_builder/src/real2sim_builder/exporters/isaac_robot.py#L237)
4. `compose_robot`이 Scene을 `Usd.Stage.Open`으로 열고 `/Scene/Robot` 아래 `GetReferences().AddReference`로 로봇 자산을 **패키지 상대 경로**로 참조한다. Robot Xform과 root joint의 world anchor에 정식 베이스 자세를 반영한다. 기존 시각 참조 로봇은 중복 표시되지 않게 처리한다. USD Stage를 파싱하는 이 과정에는 Isaac Sim 전체를 띄울 필요가 없다. [compose_robot](../../real2sim_builder/src/real2sim_builder/exporters/isaac_robot.py#L323)

### 4.7 무결성 확인, 공식 등록, 실행 준비는 서로 다른 결론이다

1. **바이트가 맞는가.** Export는 staging에서 매니페스트 자체를 제외한 모든 파일의 `{path,size_bytes,sha256}`를 정렬해 `schema_version:1`로 쓴다. `scene_contract.package.load_scene`이 상대 경로와 파일 내용, Scene/Calibration 스키마, 모델과 보정의 관계를 검사한다. 패키지 식별자는 `(scene_id, revision, SHA256(manifest의 실제 바이트))`다. 호출자가 예상 식별자를 넘기면 그것도 대조한다. [매니페스트 생성](../../real2sim_builder/src/real2sim_builder/export.py#L703) · [파일 검증](../../scene_contract/src/scene_contract/package.py#L62) · [패키지 로딩](../../scene_contract/src/scene_contract/package.py#L546)
2. **종속 파일까지 있는가.** Builder의 `verify_package`가 `load_scene` 결과를 받아 엔진 진입점·로봇 바인딩의 Native 참조를 재귀 확인한다. 메인 XML 해시만 맞고 포함된 메시가 등록되지 않은 경우 `ASSET_UNREGISTERED`다. 모듈형 MJCF면 추가 관절 검사를 수행한다. 발행 도중에는 `mujoco.MjModel.from_xml_path`와 `Usd.Stage.Open`을 실제 호출한다. Isaac의 이 결과는 `loader_validation.status='PARSED', runtime='NOT_TESTED'`로 구분된다. [verify_package](../../real2sim_builder/src/real2sim_builder/export.py#L339) · [파서 검증](../../real2sim_builder/src/real2sim_builder/export.py#L715)
3. **이 모드를 준비할 수 있는가.** `native_profiles`는 Follower 관측 매핑, 로봇 링크 collision, 고정된 Side와 로봇에 장착된 Wrist, 두 카메라의 640×480 격자, 초기 자세 등 공통 전제를 검사한 뒤 엔진별 Pose/Physics 가능 여부와 원인을 구성한다. `execution_profiles.json`과 `scene.json.validation.native_readiness`를 갱신하고 최종 매니페스트를 다시 만든다. 이 입력 검증만으로 물리 접촉 실험·실물 평가의 성공을 보증하지 않는다. [native_profiles](../../real2sim_builder/src/real2sim_builder/registration.py#L8) · [결과 기록](../../real2sim_builder/src/real2sim_builder/export.py#L722)
4. **언제 공식 목록에 보이는가.** 제작 중 Project 서명이 변하지 않았는지 확인하고 staging 파일을 `fsync`한 다음 목적지가 비어 있을 때 디렉터리를 rename한다. 부모 디렉터리의 내구성 확인이 실패하면 `EXPORT_STATE_UNKNOWN`을 반환한다. 패키지가 이미 이동됐을 수 있으므로 무조건 재시도할 수 없는 경우다. 쓰기 가능한 Project에서 `register_export`는 패키지를 다시 검증하고 Project 잠금 안에서 지원하는 엔진·모드별 `configuration/native-<전체 manifest SHA>-<engine>-<mode>.json`을 만든다. 마지막으로 `project.yaml.execution_packages`에 `path,scene_id,revision,manifest_sha256,source_project_id,engine_config,engine_profiles,execution_readiness`를 등록한다. [원자적 발행](../../real2sim_builder/src/real2sim_builder/export.py#L730) · [등록 행 생성](../../real2sim_builder/src/real2sim_builder/registration.py#L95)
5. **재시작하면 같은 결과인가.** 같은 경로·같은 Scene/Revision·같은 매니페스트와 프로필이면 기존 등록을 재사용한다. 같은 이름에 내용이 달라지면 `Conflicting immutable native revision`으로 막고, 등록 중 오류에는 이번 호출에서 만든 설정만 되돌린다. 이후 UI가 Revision을 선택하면 Recipe에 고정한 식별자로 그 패키지를 다시 찾는다. 따라서 “HTML에 초안이 있다”, “패키지가 등록됐다”, “선택 엔진·모드가 READY다”, “실물에서 검증됐다”는 네 문장에는 각각 다른 근거가 필요하다. [등록 충돌 검사](../../real2sim_builder/src/real2sim_builder/registration.py#L95) · [Workbench의 Scene 해석](../../robot_learning_workbench/src/robot_learning_workbench/scene_preparation.py)

## 5장. Recipe 엔진과 Stage 실행 계약

### 5.1 StageSpec을 읽는 법

Recipe는 실행 전에 해석하는 문서다. 예를 들어 `source`의 `inputs.scene`은 프로젝트 폴더를 가리킬 수 있다. 실제로 어떤 Revision과 파일을 열지 결정한 결과가 `PreparedRun`에 들어간다. Track 1에서 이 두 표현을 잇는 **단계별 계약**을 `recipe.py`의 `STAGE_SPECS` 한 곳으로 모았다. 레지스트리는 `MappingProxyType`이고 항목은 `@dataclass(frozen=True)`다. 필수 키는 튜플, 선택 키와 함수 역할은 `frozenset`으로 정규화한다. [StageSpec 정의와 파생 속성](../../robot_learning_workbench/src/robot_learning_workbench/recipe.py#L87) · [UI 기본 경로 소비자](../../robot_learning_workbench/src/robot_learning_workbench/ui/paths.py)

| 실제 필드(총 18개) | 실행 중 의미 |
|---|---|
| `runner`, `mode_runners` | 기본 실행 함수와 모드별 대체 함수. 모드가 명시되지 않거나 재지정되지 않으면 기본값을 쓴다. |
| `required_inputs`, `optional_inputs` | 입력의 필수 키, 추가 허용 키. 참조를 연 뒤의 객체 타입·내용 검증은 Prepare에서 이어진다. |
| `required_execution`, `optional_execution`, `modes` | 실행 옵션 키와 허용 모드. 예컨대 실물 실행 승인은 키 존재 여부 외에 값 간 조건까지 검사한다. |
| `function_roles`, `decision_role` | 선언 가능한 함수 그룹과 채택·성공 결정을 담당하는 그룹. 신호와 측정값을 수집하는 것만으로 성공이 확정되지는 않는다. |
| `allows_objects`, `allows_output_repo` | Recipe의 물체 생성 목록, 출력의 `repo_id` 허용 여부. Annotation은 기록된 초기 상태를 복원한다. |
| `scene_binding`, `native_mode`, `legacy_scene_engine` | 프로젝트/기록 Scene 해석 방법, Native `pose`/`physics`, 구형 Scene 엔진 일치 검사. `requires_engine`, `checks_scene_engine`은 여기서 계산한다. |
| `vector_pause`, `dataset_format` | Isaac 다중 환경 일시정지 대상인지, 재생·공식 LeRobot·발행 입력 중 어느 형식을 준비할지 지정한다. |
| `append_counter`, `sdk_calibration` | 추가 수집의 기존 누적 카운터 키, 세션/모터 경로의 SDK 보정 처리. `hub_transfer`는 `repo_type` 필수 여부에서 파생한다. |

### 5.2 실제 20개 선언

표는 단계별 *선언 키*를 펼친 것이다. `source`/`registered`/`recorded` Scene 바인딩에서는 공통 검사기가 선택 입력 `scene_revision`도 허용한다. YAML 외곽의 `schema_version`, `stage`, `engine`, `output` 등은 단계별 입력 칸에 반복하지 않았다. 키가 선택 사항이어도 조합에 따라 필수가 된다. 예를 들어 Source와 Datagen은 `num_episodes` 또는 기존 누적 카운터 중 정확히 하나를 요구한다. [외곽 및 단계별 값 검사](../../robot_learning_workbench/src/robot_learning_workbench/recipe.py#L265) · [추가 수집 규칙](../../robot_learning_workbench/src/robot_learning_workbench/recipe.py#L332)

| 단계(선언 위치) | 필수 inputs | 선택 inputs | 필수 execution | 선택 execution |
|---|---|---|---|---|
| [precision_session](../../robot_learning_workbench/src/robot_learning_workbench/recipe.py#L134) | `configuration`, `device_profile`, `robot_model` | `calibration_profile`, `source_robot_model` | `device_source`, `role` | — |
| [scene_capture](../../robot_learning_workbench/src/robot_learning_workbench/recipe.py#L138) | `camera_config`, `project` | `calibration_profile`, `device_profile`, `leader_calibration_profile`, `leader_device_profile`, `robot_model`, `source_robot_model` | `device_source` | — |
| [sdk_calibration](../../robot_learning_workbench/src/robot_learning_workbench/recipe.py#L144) | `device_profile` | — | `confirm_on_site` | `timeout_s` |
| [capture_session](../../robot_learning_workbench/src/robot_learning_workbench/recipe.py#L147) | `calibration_profile`, `camera_config`, `device_profile`, `project`, `robot_model` | `leader_calibration_profile`, `leader_device_profile`, `source_robot_model` | `device_source` | — |
| [paired_session](../../robot_learning_workbench/src/robot_learning_workbench/recipe.py#L152) | `calibration_profile`, `camera_config`, `device_profile`, `engine_config`, `project`, `robot_model`, `scene` | `device_effective_calibration`, `effective_calibration`, `leader_calibration_profile`, `leader_device_profile`, `source_robot_model` | `device_source` | `device_effective_enabled`, `sync_mode` |
| [teleoperation](../../robot_learning_workbench/src/robot_learning_workbench/recipe.py#L160) | `calibration_profile`, `device_profile` | `camera_config`, `leader_calibration_profile`, `leader_device_profile`, `scene` | `mode` | `gripper_target_rad`, `max_frames`, `max_gripper_delta_raw` |
| [source](../../robot_learning_workbench/src/robot_learning_workbench/recipe.py#L166) | `scene` | `device_profile`, `engine_config`, `leader_calibration_profile`, `resume_dataset`, `source_dataset`, `source_robot_model` | — | `device_effective_enabled`, `env_num`, `episode_time_s`, `episodes`, `headless`, `num_envs`, `num_episodes`, `reset_time_s`, `resume`, `single_task` |
| [annotation](../../robot_learning_workbench/src/robot_learning_workbench/recipe.py#L175) | `dataset` | `engine_config`, `scene` | `mode` | `env_num`, `headless`, `num_envs` |
| [datagen](../../robot_learning_workbench/src/robot_learning_workbench/recipe.py#L182) | `dataset`, `scene` | `engine_config`, `resume_dataset` | `max_attempts`, `seed` | `env_num`, `headless`, `max_episode_steps`, `mimic_object`, `mimic_target`, `num_envs`, `num_episodes`, `resume`, `target_successes` |
| [simulation_evaluation](../../robot_learning_workbench/src/robot_learning_workbench/recipe.py#L191) | `policy`, `scene` | `engine_config`, `policy_contract`, `resume_dataset` | `episodes`, `seed` | `env_num`, `headless`, `inference_device`, `num_envs`, `task_instruction`, `timeout_s` |
| [real_evaluation](../../robot_learning_workbench/src/robot_learning_workbench/recipe.py#L198) | `device_profile`, `policy` | `calibration_profile`, `camera_config`, `capture_session`, `policy_contract`, `scene` | `episodes` | `device_effective_enabled`, `enable_motion`, `inference_device`, `inference_timeout_s`, `max_frames`, `max_gripper_delta_raw`, `max_joint_delta_rad`, `max_joint_speed_rad_s`, `mode`, `task_instruction`, `timeout_s` |
| [train](../../robot_learning_workbench/src/robot_learning_workbench/recipe.py#L207) | `dataset`, `training_config` | `checkpoint`, `policy` | `mode` | — |
| [offline_validation](../../robot_learning_workbench/src/robot_learning_workbench/recipe.py#L212) | `dataset`, `policy` | `policy_contract` | — | `batch_size`, `inference_device`, `max_batches` |
| [convert](../../robot_learning_workbench/src/robot_learning_workbench/recipe.py#L216) | `dataset` | `feature_mapping` | — | `task_instruction` |
| [merge](../../robot_learning_workbench/src/robot_learning_workbench/recipe.py#L221) | `datasets` | — | — | `task_instruction` |
| [hub_upload](../../robot_learning_workbench/src/robot_learning_workbench/recipe.py#L225) | `artifact`, `repo_id` | `revision` | `confirm_upload`, `parent_commit`, `private`, `repo_type` | — |
| [hub_download](../../robot_learning_workbench/src/robot_learning_workbench/recipe.py#L229) | `repo_id` | `revision` | `repo_type` | — |
| [capture](../../robot_learning_workbench/src/robot_learning_workbench/recipe.py#L232) | `camera_config`, `device_profile` | `calibration_profile`, `capture_session`, `robot_model`, `scene` | — | `episodes`, `max_frames`, `mode` |
| [precision_calibration](../../robot_learning_workbench/src/robot_learning_workbench/recipe.py#L238) | `device_profile` | `calibration_profile` | `mode` | — |
| [real_sim](../../robot_learning_workbench/src/robot_learning_workbench/recipe.py#L242) | `device_profile`, `scene` | `calibration_profile`, `camera_config`, `capture_session`, `engine_config`, `robot_model` | `mode` | — |

다음 표에서 `L`은 같은 `mode_runners` 선언을 뜻한다. `offline → robot.offline.run`, `fake_all → robot.teleoperation.run`이며, 먼저 각 행의 허용 모드 검사를 통과해야 한다. `{engine}`은 실행 시 `mujoco` 또는 `isaac`이 된다. `—`는 기본값(빈 집합·튜플, `None` 또는 `False`)이다. [레지스트리](../../robot_learning_workbench/src/robot_learning_workbench/recipe.py#L130) · [실행기 선택](../../robot_learning_workbench/src/robot_learning_workbench/run.py#L217)

| 단계 | 기본 runner | 허용 modes | function_roles / decision_role | scene_binding / native_mode | dataset_format / append_counter | 활성 플래그·SDK 정책 |
|---|---|---|---|---|---|---|
| `precision_session` | `robot.precision.run` | — | — / — | — / — | — / — | SDK session |
| `scene_capture` | `robot.scene_observation.run` | — | — / — | — / — | — / — | SDK session |
| `sdk_calibration` | `robot.sdk_calibration.run` | — | — / — | — / — | — / — | — |
| `capture_session` | `robot.session.run` | — | — / — | — / — | — / — | SDK session |
| `paired_session` | `robot.real_sim.run` | — | — / — | — / `pose` | — / — | SDK session |
| `teleoperation` | `robot.teleoperation.run` | `fake_all`, `observe_only`, `gripper_once` | — / — | — / — | — / — | SDK motor |
| `source` | `engines.{engine}.source.run` | — | `metrics`, `signals` / — | `source` / `physics` | — / `episodes` | 물체 · SDK motor |
| `annotation` | `engines.{engine}.annotation.run` | `manual`, `auto` | `acceptance`, `metrics`, `signals` / `acceptance` | `registered` / `physics` | `replay` / — | 벡터 일시정지 |
| `datagen` | `engines.{engine}.datagen.run` | — | `acceptance`, `metrics`, `signals` / `acceptance` | `recorded` / `physics` | `replay` / `target_successes` | 물체 · 벡터 일시정지 |
| `simulation_evaluation` | `engines.{engine}.evaluation.run` | — | `metrics`, `signals`, `success` / `success` | `registered` / `physics` | — / — | 물체 · 벡터 일시정지 |
| `real_evaluation` | `robot.live.run` + L | `offline`, `observe_only`, `execute`, `gripper_once`, `fake_all` | — / — | `registered` / — | — / — | SDK motor |
| `train` | `learning.train.train` | `scratch`, `finetune`, `resume` | — / — | — / — | `official` / — | — |
| `offline_validation` | `learning.validate.evaluate` | — | — / — | — / — | `official` / — | — |
| `convert` | `data.lerobot.run` | — | — / — | — / — | `publication` / — | 출력 repo |
| `merge` | `data.lerobot.run` | — | — / — | — / — | `publication` / — | 출력 repo |
| `hub_upload` | `learning.hub.run` | — | — / — | — / — | — / — | — |
| `hub_download` | `learning.hub.run` | — | — / — | — / — | — / — | — |
| `capture` | `robot.live.run` + L | `offline`, `observe_only`, `live_capture` | — / — | — / — | — / — | SDK motor |
| `precision_calibration` | `robot.live.run` + L | `offline` | — / — | — / — | — / — | SDK motor |
| `real_sim` | `robot.live.run` + L | `offline` | `metrics`, `signals` / — | — / — (legacy 엔진 검사) | — / — | SDK motor |

### 5.3 YAML에서 Worker 실행까지

1. **구문·도메인 검증.** `read_recipe()`가 원본 바이트와 SHA-256을 보관한다. `_parse_recipe()`의 YAML 로더는 중복 키와 alias를 거부하고 `_validate()`가 스키마 버전 1, 키·값 타입, 모드, 함수 역할을 검사한다. 예를 들어 `env_num`과 `num_envs`를 동시에 지정하거나 `resume: true`에 기존 방식의 `resume_dataset`을 섞으면 여기서 멈춘다. [파서와 읽기](../../robot_learning_workbench/src/robot_learning_workbench/recipe.py#L369) · [조합 검사](../../robot_learning_workbench/src/robot_learning_workbench/recipe.py#L321)
2. **참조 해석과 사전 검사.** `prepare_recipe()` 내부에서 `resolve_recipe_inputs()`를 호출한다. 프로젝트 입력은 등록 Revision, 기록 기반 입력은 데이터셋의 provenance까지 따라가며 Source에서는 장치 입력도 확장한다. 이어 Scene·Native 모드·데이터 형식·작업 함수·출력 경로를 검사한다. UI의 저장된 버전과 구체적인 `scene.json` 경로를 연결하는 지점이다. [입력 해석](../../robot_learning_workbench/src/robot_learning_workbench/recipe_inputs.py#L60) · [Prepare](../../robot_learning_workbench/src/robot_learning_workbench/recipe.py#L568)
3. **실행 계획 고정.** `PreparedRun.summary()`는 Recipe SHA, stage/engine, `resolved_inputs`, Scene identity, 물체 순서, 함수 바인딩, 유효 설정, 코드 identity, 출력 경로, 보류 검사를 직렬화한다. `sha256`은 이 요약의 해시다. 메모리의 `scene`·`tasks` 객체 자체는 요약에서 빠진다. [PreparedRun](../../robot_learning_workbench/src/robot_learning_workbench/recipe.py#L411)
4. **프로세스 경계 재검사.** `start()`가 요청 ID와 출력 경로를 예약하고 별도 Worker를 시작한다. `_execute()`는 인터프리터·요청·Recipe 및 모듈 목록 SHA를 다시 확인하고 자체적으로 Prepare한다. 요청에 계획 SHA가 있으면 대조하고 `recipe.yaml`·`prepared.json`을 남긴 후 `verify_prepared_inputs()`를 실행한다. 즉 마지막 검사는 **Worker 안에서 Stage 진입 직전**에 일어난다. Scene은 기대 identity로 다시 열고, Native는 카탈로그 identity, 공식 LeRobot은 메타데이터와 bulk 크기, 일반 파일과 task code는 해시를 다시 검사한다. 입력 종류별 검증 강도가 다르다. [예약](../../robot_learning_workbench/src/robot_learning_workbench/run.py#L145) · [Worker의 검사 순서](../../robot_learning_workbench/src/robot_learning_workbench/run.py#L257) · [입력별 재검사](../../robot_learning_workbench/src/robot_learning_workbench/recipe.py#L747)
5. **지연 실행.** `_run_stage()`의 타깃은 실제 파일에서 `engines.mujoco.annotation.run`처럼 점으로 구분한다. `rsplit('.', 1)` → 모듈 파일 존재 검사 → `importlib.import_module('.'+module, package='robot_learning_workbench')` → `getattr(...,function)(plan, events=..., commands=...)` 순이다. `recipe.py`의 선언을 읽는 것만으로 Qt·MuJoCo·Isaac 런타임을 초기화할 필요가 없다. 실제 Physics를 시작하는 Isaac Worker만 여기서 `AppLauncher`를 연다. 반환 `StageResult`의 상태·카운터·파일 존재 여부도 확인한다. [디스패치](../../robot_learning_workbench/src/robot_learning_workbench/run.py#L217) · [결과 검증](../../robot_learning_workbench/src/robot_learning_workbench/run.py#L302)

`_parallel_mujoco()`의 조건은 Linux, 엔진 `mujoco`, 등록된 `native_mode == 'physics'`, `env_num`(구형 `num_envs`) > 1이다. 이 함수는 병렬 렌더 환경을 준비할지를 판별한다. 각 Stage의 실제 환경 수·입력 제약은 따로 적용된다. [판별 및 Worker 환경](../../robot_learning_workbench/src/robot_learning_workbench/run.py#L336)

### 5.4 함수 선택, 집기 성공, 충돌면 배치

- **어떤 Python이 실행되는가.** 기본 `task_modules.yaml`에는 `robot_learning_workbench.tasks.pick_place`와 `robot_learning_workbench.tasks.placement`가 명시된다. `read_module_names()`와 `load_registry()`가 지정 모듈만 import하고 각 `FUNCTIONS` 매핑에서 고유한 함수명, callable/파라미터 타입, 선택적 `validate_params(params, scene)`, tracker 제공자의 지원 Stage·엔진을 확인한다. 모듈 로드 실패는 `TASK_IMPORT_ERROR`, 선언 중복·호환되지 않는 tracker는 `TASK_DECLARATION_INVALID`다. Recipe의 `function`은 이 레지스트리의 이름이다. 준비 단계에서 역할·인자와 Scene 참조를 결합하고 Worker는 목록의 바이트 SHA도 대조한다. 이 목록은 실행할 모듈을 명시하는 수단이므로, 목록 자체를 수정할 권한은 코드 실행 권한으로 취급해야 한다. [기본 모듈 목록](../../robot_learning_workbench/task_modules.yaml) · [함수 레지스트리](../../robot_learning_workbench/src/robot_learning_workbench/tasks/registry.py#L178) · [목록 SHA 검사](../../robot_learning_workbench/src/robot_learning_workbench/run.py#L278)
- **집는 순간과 유지.** `StableGrasp`는 양 손가락 접촉, 물체와 EEF가 각각 ≥ 5 mm 움직임, 상대 위치 변화 ≤ 6 mm, 상대 각도 변화 ≤ 10°, 유지 시간 ≥ 0.20 s를 본다. 같은 tick은 중복 집계하지 않고 tick이 건너뛰면 표본 창을 비운다. `completed |= stable`로 한 번 통과한 신호가 남으므로 이것만으로 마지막 프레임의 접촉까지 입증할 수는 없다. 엔진별 접촉 출처와 quaternion 순서도 에피소드 안에서 일관되어야 한다. [StableGrasp 및 상수](../../robot_learning_workbench/src/robot_learning_workbench/tasks/pick_place.py#L51)
- **컵 안에 정지했는가.** `PlacementGeometry`와 `placement_details()`는 물체의 여덟 모서리를 타깃 로컬 좌표에서 검사한다. 컵 판정은 바닥·테두리 높이, 각 높이의 내부 반경, 선속도(기본 < 0.03 m/s)를 함께 쓴다. `inside_region_and_settled`는 대신 명시한 축별 경계를 쓴다. 추론 가능한 빈 컵에서는 `infer_container_geometry()`가 각 convex mesh에 스케일과 로컬 변환을 적용하고 중심축을 덮는 바닥 파트를 찾는다. 25개 정규 높이와 중간 파트 경계 양쪽 단면에서 닫힌 벽과 내부 반경을 확인한다. 결과는 m 단위 `wall_m`(대표 단면 두께의 중앙값), `floor_z_m`, `floor_bottom_z_m`, `floor_thickness_m`, `bottom_diameter_m`, `rim_z_m`, `radial_sections_m`다. 단일 convex solid면 `UnsupportedContainer`로 거부한다. [판정](../../robot_learning_workbench/src/robot_learning_workbench/tasks/pick_place.py#L140) · [충돌 단면 추출](../../scene_contract/src/scene_contract/container_geometry.py#L147)
- **어디에 놓을 수 있는가.** `plan_reset_poses()`가 지정 frame과 support에 대해 물체별 결과를 계획한다. 일반 `fixed_xy`/`random_xy`의 박스 규칙과 `rules: collision_contact`의 실제 충돌면 규칙은 계산이 다르다. 후자는 회전된 하단이 지지 평면에 닿도록 `contact_pose()`로 높이를 맞추고, 지지면에서 물체 발자국을 뺀 허용 영역을 구한다. `geometry2d`의 convex hull·다각형 거리·반평면 클리핑이 경계와 이웃 충돌 판정에 쓰인다. `min_center_distance_m`를 켜면 표면 간격 외에 평면상 중심 사이의 거리도 검사한다. `surface_object`로 지정한 작업판의 좌표계·충돌면, `yaw_rad`, random bounds를 이 계산에 전달한다. 배치 실패는 물리 스텝에 잘못된 자세를 보내기 전에 드러난다. [높이와 영역](../../robot_learning_workbench/src/robot_learning_workbench/tasks/placement.py#L258) · [충돌·중심 거리 검사](../../robot_learning_workbench/src/robot_learning_workbench/tasks/placement.py#L479) · [작업판 해석](../../robot_learning_workbench/src/robot_learning_workbench/tasks/placement.py#L565) · [리셋 계획](../../robot_learning_workbench/src/robot_learning_workbench/tasks/placement.py#L805) · [2D 기하](../../robot_learning_workbench/src/robot_learning_workbench/tasks/geometry2d.py)

## 6장. 같은 Scene을 실행하는 두 시뮬레이터

### 6.1 MuJoCo 모델과 한 제어 tick

`real2sim_builder/native_mujoco`가 패키지에서 모델을 만드는 코드를 소유한다. Workbench의 `engines/mujoco/model.py`와 `control.py`는 같은 구현에 접근할 수 있게 한다. 신규 패키지의 `robot.bindings.mujoco.modules`에서 base와 활성 물체 모듈을 고른다. 전체 선택이면 `mujoco.MjModel.from_xml_path(scene.xml)`, 부분 선택이면 임시 XML에 패키지의 절대 `assetdir`와 각 `include`를 넣어 같은 API로 연다. 이때 모델 identity는 Manifest SHA와 선택한 include 경로 목록을 함께 해시한다. 모듈 선언이 없는 이전 패키지는 별도 조립 경로를 사용한다. [Builder 모델 소유자](../../real2sim_builder/src/real2sim_builder/native_mujoco/model.py) · [Workbench 진입점](../../robot_learning_workbench/src/robot_learning_workbench/engines/mujoco/model.py)

`build_model()`이 관절 이름 → joint ID → `jnt_qposadr`/`jnt_dofadr`을 구하고, actuator·카메라·손가락 body·EEF site를 찾아 `ModelBindings`에 고정한다. 제어 가능 범위는 관절 한계와 actuator control range의 교집합이다. 초기 `MjData`에 q를 쓰고 `mj_forward`한 베이스와 Scene `robot_base`가 절대 오차 `1e-6` 내에서 맞아야 한다. 한 Physics tick은 ① `command_target()`의 6축·한계 검사 ② `data.ctrl[actuator_ids] = q` ③ `bindings.decimation`번 `mujoco.mj_step` ④ `mj_forward` ⑤ 유한 q/qvel, 시간 증가, MuJoCo 경고 카운터 확인 순이다. 명령을 적용한 뒤의 실패는 효과가 불확실한 실행 오류다. [바인딩과 초기 자세](../../real2sim_builder/src/real2sim_builder/native_mujoco/model.py#L100) · [제어](../../real2sim_builder/src/real2sim_builder/native_mujoco/control.py#L18) · [포즈·접촉 상태 읽기](../../real2sim_builder/src/real2sim_builder/native_mujoco/state.py)

### 6.2 GL 소유권과 병렬 루프

`_worker_environment()`는 Linux 병렬 Physics Worker에서 OSMesa 명시 설정을 존중한다. 기본/GLFW 계열 선택은 EGL 경로로 보낸다. EGL 장치·벤더를 이미 지정했으면 이를 쓰고, 그렇지 않으면 NVIDIA ICD를 찾는다. 별도 인터프리터가 작은 `MjModel`·`mujoco.Renderer`로 16×16 프레임을 실제로 그린 후 `eglQueryString(..., EGL_VENDOR)`에서 NVIDIA를 확인해야 선택한다(타임아웃 10 s). 실패하면 Builder의 기본 `software-egl` 환경으로 간다. 병렬 Worker는 첫 렌더 스레드 전에 `GLContext(16,16).free()`로 공유 디스플레이를 초기화한다. 이는 코드의 선택 규칙이며 이번 문서 작업에서 특정 GPU의 FPS를 측정하지 않았다. [프로브와 환경 선택](../../robot_learning_workbench/src/robot_learning_workbench/run.py#L336) · [Worker 선초기화](../../robot_learning_workbench/src/robot_learning_workbench/run.py#L296) · [Builder GL 모드](../../real2sim_builder/src/real2sim_builder/rendering.py)

`RendererSlot`은 해당 환경의 첫 이미지 요청 때 Renderer를 만들고 에피소드 사이에서 재사용한다. `render_workers()`는 슬롯별 단일 스레드 executor를 두어 생성·렌더·해제가 같은 스레드에서 이루어진다. `camera_rgb()`가 `renderer.update_scene` 후 선택 카메라를 렌더하고 공통 표시용 RGB 변환을 적용한다. 멀티 환경에서 공유할 수 있는 모델과 환경마다 별도로 가져야 하는 `MjData`·시각 컨텍스트·에피소드 버퍼가 분리된다. [렌더 슬롯 수명주기](../../robot_learning_workbench/src/robot_learning_workbench/engines/mujoco/rendering.py#L16) · [RGB](../../robot_learning_workbench/src/robot_learning_workbench/engines/mujoco/rendering.py#L70)

| 단계 | 한 환경에서 하는 일 | 다중 환경의 실행 단위 |
|---|---|---|
| Source | `collect_episode`가 Leader 또는 저장 명령을 받아 pre-step을 기록하고 Physics를 전진시킨다. 실제 Leader를 조작하는 경로는 단일 환경이다. | 기록된 입력은 `run_recorded → collect_streams`로 분배한다. [Source](../../robot_learning_workbench/src/robot_learning_workbench/engines/mujoco/source.py#L186) · [기록 재생](../../robot_learning_workbench/src/robot_learning_workbench/engines/mujoco/source.py#L282) |
| Annotation | `replay_episode`가 원본 초기 상태와 명령을 재생하고 post-step 신호·채택 사유를 기록한다. | `replay_parallel`이 Source 에피소드별 작업을 빈 슬롯에 예약한다. [재생](../../robot_learning_workbench/src/robot_learning_workbench/engines/mujoco/annotation.py#L25) · [병렬](../../robot_learning_workbench/src/robot_learning_workbench/engines/mujoco/annotation.py#L118) |
| Datagen | `generate_attempt`가 reset 배치, 하위 궤적, IK 명령을 따라 실행하고 시도별 판정을 기록한다. | `run_parallel`이 환경별 데이터와 IK 상태를 분리하고 성공 수와 시도 예산을 관리한다. [생성](../../robot_learning_workbench/src/robot_learning_workbench/engines/mujoco/datagen.py#L43) · [병렬](../../robot_learning_workbench/src/robot_learning_workbench/engines/mujoco/datagen.py#L164) |
| Sim Eval | `rollout`이 관측 → 정책 action → 한계 검사 → Physics → 성공 판정을 반복한다. | `rollout_parallel`에서 슬롯마다 rollout용 정책 실행 상태를 구분한다. 청크에 남은 다음 명령이 다른 에피소드로 넘어가면 안 된다. [rollout](../../robot_learning_workbench/src/robot_learning_workbench/engines/mujoco/evaluation.py#L25) · [병렬](../../robot_learning_workbench/src/robot_learning_workbench/engines/mujoco/evaluation.py#L156) |

**같은 모델로 다른 질문에 답하는 두 뷰.** 배치 편집기는 `PlacementPreview.pick()`에서 화면 광선과 `mj_ray`로 물체를 선택한다. `plane_hit`·`constrain_xy`로 지지면상의 좌표를 얻고 회전된 충돌 하단으로 Snap 높이를 계산한다. `set_pose`의 `mj_forward`로 변경을 바로 표시하며, 별도 `check_settling()`에서 임시 상태로 물리 안착을 확인할 수 있다. Real/Sim의 `PoseRenderer._advance()`는 측정 q와 선택된 보정으로 로봇을 그린다. 이 Native Pose 경로에서는 접촉을 풀기 위해 시간을 적분하지 않으므로 화면에서 손가락을 블록에 대도 블록이 밀리지 않는다. [선택·드래그](../../robot_learning_workbench/src/robot_learning_workbench/engines/mujoco/placement_preview.py#L378) · [안착 확인](../../robot_learning_workbench/src/robot_learning_workbench/engines/mujoco/placement_preview.py#L494) · [측정 자세 렌더](../../robot_learning_workbench/src/robot_learning_workbench/robot/pose_render.py#L100)

### 6.3 Isaac Lab 환경을 실제로 조립하는 API

Workbench의 Physics Stage는 `AppLauncher` 이후 `ManagerBasedEnv(cfg=...)` 계열을 사용한다. `DirectRLEnv` 상속이나 RL reward/done 루프를 전제로 하지 않는다. `build_env_cfg()`는 `ManagerBasedEnvCfg`를 만들고 그 내부 `cfg.sim.dt`·`cfg.sim.render_interval`·`device` 및 `cfg.decimation`·`cfg.seed`를 채운다. 별도로 Builder의 Native 비교 렌더러에서는 실제로 `sim.SimulationContext(sim.SimulationCfg(dt=1/30, device='cuda:0'))`를 직접 생성한다. [기동](../../robot_learning_workbench/src/robot_learning_workbench/run.py#L217) · [Workbench 환경 구현](../../robot_learning_workbench/src/robot_learning_workbench/engines/isaac/env_cfg.py#L238) · [Physics 실행 소비자](../../robot_learning_workbench/src/robot_learning_workbench/engines/isaac/source.py#L195) · [Builder 비교 렌더러](../../real2sim_builder/src/real2sim_builder/isaac_render.py#L23)

| 소유 경계 | 실제 클래스·API | 이 프로젝트가 전달하는 값과 역할 |
|---|---|---|
| 실행 입력 | `scene_execution_inputs`, `execution_inputs`, `write_scene_assets` | Scene identity·로봇 USD·관절 순서·초기 q·활성 물체를 묶는다. `static.usda`는 발행 `/Scene`을 참조하고 중복 로봇·미선택 물체·원래 카메라 등을 비활성화한다. 실행용 물체·부착물 레이어는 패키지 밖에 쓴다. [입력](../../robot_learning_workbench/src/robot_learning_workbench/engines/isaac/env_cfg.py#L53) · [레이어](../../robot_learning_workbench/src/robot_learning_workbench/engines/isaac/env_cfg.py#L130) |
| USD 합성·물리 | `Usd.Stage`, `Usd.EditContext`, `Usd.PrimRange`, `UsdGeom.Xform`/`Xformable`/`Mesh`/`Cube`/`Camera`, `Gf.Matrix4d`/`Vec3f`/`Quatf`, `UsdPhysics.ArticulationRootAPI`/`RigidBodyAPI`/`MassAPI`/`CollisionAPI`/`MeshCollisionAPI`/`MaterialAPI`, `UsdShade.Material`/`MaterialBindingAPI` | 레퍼런스 배치, collision 근사·질량·마찰·시각 재질 바인딩, 정확히 상자 형태인 8개 정점의 충돌 mesh 처리. `spawn_from_usd`로 발행 articulation을 가져온다. [USD 레이어와 충돌 처리](../../robot_learning_workbench/src/robot_learning_workbench/engines/isaac/env_cfg.py#L105) · [로봇 스폰](../../robot_learning_workbench/src/robot_learning_workbench/engines/isaac/env_cfg.py#L222) |
| 물리 세계와 자산 | `InteractiveSceneCfg`, `AssetBaseCfg`·`ArticulationCfg`·`RigidObjectCfg` 및 각 `InitialStateCfg`, `ImplicitActuatorCfg`, `sim.UsdFileCfg`·`RigidBodyPropertiesCfg`·`ArticulationRootPropertiesCfg`·`MassPropertiesCfg`·`CollisionPropertiesCfg`·`DomeLightCfg` | `env_spacing=2.` m, 고정 로봇 root, 6축 이름별 stiffness/damping, effort limit 30, 작업 물체와 kinematic 타깃을 구분한다. 공통 dome light를 추가한다. [환경 조립](../../robot_learning_workbench/src/robot_learning_workbench/engines/isaac/env_cfg.py#L321) |
| 카메라·센서 | `Camera`를 상속한 `RuntimeCamera`, `CameraCfg`·`CameraCfg.OffsetCfg`, `sim.PinholeCameraCfg`, `FrameTransformerCfg`·`FrameCfg`·`OffsetCfg`, `ContactSensorCfg` | Side는 world, Wrist는 지정 링크의 `T_parent_camera`; offset convention은 `ros`다. EEF frame sensor와 두 손가락의 물체별 접촉 필터를 만든다. `combine_frame_transforms`·`convert_camera_frame_orientation_convention`이 부착 변환을 처리한다. [카메라 클래스](../../robot_learning_workbench/src/robot_learning_workbench/engines/isaac/env_cfg.py#L268) · [EEF·RGB·접촉 설정](../../robot_learning_workbench/src/robot_learning_workbench/engines/isaac/env_cfg.py#L358) |
| 렌즈 스키마 | `Plug.Registry().RegisterPlugins`, `prepare_camera_schema`, `set_usd_pinhole`, `_native_pinhole_matrix` | OpenUSD에서 `OmniLensDistortionOpenCvPinholeAPI`를 사용할 수 있게 하고 발행 실행 격자의 fx/fy/cx/cy를 센서 prim에 쓴다. imageSize, 0인 왜곡 계수, 유한 초점과 무스큐 K를 확인하고 센서 intrinsic buffer를 다시 읽어 채운다. 원본 사진의 k1을 이 격자에 또 걸지 않는다. [플러그인·스키마](../../real2sim_builder/src/real2sim_builder/cameras.py#L33) · [K 검증·읽기](../../robot_learning_workbench/src/robot_learning_workbench/engines/isaac/env_cfg.py#L18) |
| 액션·관측·이벤트 | `configclass`, `JointPositionActionCfg`, `ObservationGroupCfg`, `ObservationTermCfg`, `SceneEntityCfg`, `EventTermCfg`, `ManagerBasedEnvCfg` | 로컬 `Actions`/`Policy`/`Observations`/`Events`. 절대 관절 목표는 scale=1, `use_default_offset=False`, `preserve_order=True`. `official_mdp.joint_pos`/`joint_vel`/`image` 및 `mdp.ee_state`를 별도 관측으로 둔다. RGB `normalize=False`, 관측 `concatenate_terms=False`. [관리자 구성](../../robot_learning_workbench/src/robot_learning_workbench/engines/isaac/env_cfg.py#L368) |
| 공통 기록 | `isaaclab.utils.datasets.EpisodeData`, `HDF5DatasetFileHandler` | 두 엔진이 같은 Native HDF5 에피소드 표현과 공식 handler를 사용한다. MuJoCo 기록 환경에도 이 Python API가 필요한 이유다. MuJoCo 물리 자체는 앞 절의 `mj_step`에서 진행된다. [지연 로드](../../robot_learning_workbench/src/robot_learning_workbench/data/native.py#L39) · [공통 프레임 기록](../../robot_learning_workbench/src/robot_learning_workbench/data/recording.py) |

**카메라와 접촉점의 좌표 변환.** Isaac Physics 입력은 첫 패키지 USD Stage를 열기 전에 `prepare_camera_schema()`를 호출한다. `RuntimeCamera._update_poses`는 Wrist 부모에 대한 `physics_sim_view.create_rigid_body_view`를 한 번 만들고, 매번 부모 pose와 카메라 offset을 합성한다. Isaac Source가 스텝 후 `collection/recorded_mimic_actions`에 따로 남기는 실현 EEF 회전 증분은 `matrix_from_quat → quat_from_matrix → axis_angle_from_quat` 순서로 계산한다. 스텝 전에 `record_frame`이 기록한 목표 증분과 실제 증분을 따로 볼 수 있다. Annotation의 컵 내부 판정은 `subtract_frame_transforms`로 물체를 타깃 좌표계에 옮기고 `quat_apply`로 여덟 모서리를 회전시킨다. [Prepare 순서](../../robot_learning_workbench/src/robot_learning_workbench/recipe_inputs.py#L69) · [Wrist 센서](../../robot_learning_workbench/src/robot_learning_workbench/engines/isaac/env_cfg.py#L305) · [Source](../../robot_learning_workbench/src/robot_learning_workbench/engines/isaac/source.py#L31) · [Annotation](../../robot_learning_workbench/src/robot_learning_workbench/engines/isaac/annotation.py#L24)

**상태 복원 순서가 중요한 이유.** `mdp.ee_state`는 센서의 EEF position과 quaternion을 source frame에서 `torch.cat`한다. 기본 reset은 `reset_scene_to_default(..., reset_joint_targets=True)`다. 기록을 재생할 때 `restore_episode`는 env ID·모든 rigid object·고정 베이스·관절 한계를 먼저 검사한다. 선택 env만 reset → 상대 좌표 기록이면 위치에 `env_origins` 더하기 → 로봇의 joint position/velocity 및 target과 물체별 root pose/velocity 쓰기 → `scene.write_data_to_sim() → sim.forward() → scene.update(physics_dt) → observation_manager.compute()` 순이다. 고정 베이스의 관측 미세 드리프트를 root 명령으로 되먹이지 않는다. 다음 실제 tick은 `apply_joint_targets`의 [N,6] float32 검증 → `env.step` → 관절·물체의 유한성 검사다. [MDP](../../robot_learning_workbench/src/robot_learning_workbench/engines/isaac/mdp.py#L7) · [경계 상태 복원](../../robot_learning_workbench/src/robot_learning_workbench/engines/isaac/state.py#L43)

### 6.4 병렬 스텝과 엔진 사이의 보장 범위

`collect_vector`, `replay_vector`, `run_vector`, `rollout_vector`는 env별 generator가 제출한 목표를 `advance_streams`에서 모은다. 완료한 슬롯은 먼저 발행·정리하고, 진행할 때는 기존 target 배열의 준비된 행만 교체해서 **한 번의 전체 `env.step`**을 호출한다. 미활성 슬롯은 기존 actuator target을 유지하며 그 tick의 기록 행을 만들지 않는다. 개별 실패도 구별한다. Datagen 배치가 `TaskError`면 `invalid_placement`를 기록·커밋하고 슬롯을 다시 쓸 수 있다. 예기치 않은 reset 오류는 `effect='unknown'`으로 기록 후 다시 발생시킨다. 다른 슬롯의 정상 프레임으로 실패를 덮지 않는다. [공통 벡터 스텝](../../robot_learning_workbench/src/robot_learning_workbench/engines/isaac/mdp.py#L60) · [Source](../../robot_learning_workbench/src/robot_learning_workbench/engines/isaac/source.py#L355) · [Annotation](../../robot_learning_workbench/src/robot_learning_workbench/engines/isaac/annotation.py#L189) · [Datagen](../../robot_learning_workbench/src/robot_learning_workbench/engines/isaac/datagen.py#L170) · [Sim Eval](../../robot_learning_workbench/src/robot_learning_workbench/engines/isaac/evaluation.py#L156)

| 비교 항목 | 공통으로 보장하는 계약 | MuJoCo | Isaac Lab |
|---|---|---|---|
| 모델·상태 | Scene/Revision, 활성 물체, URDF identity, 6축 이름·절대 model rad | MJCF·MjData, 각 슬롯 독립 step | USD·PhysX, world origin이 다른 슬롯을 묶어 step |
| 시간·영상 | pre-step 정책 관측, post-step 판정, Source 기록 640×480·30 fps·libx264 CRF 18 | OpenGL Renderer·표시 RGB 변환 | RTX Camera sensor·무왜곡 렌즈 스키마 |
| 집기·평가 | 같은 역할의 tracker·판정과 공통 시도 예산·결과 발행 | body pair와 접촉 거리 | 센서/직접 contact view와 힘 임계값 |
| 재생 | 에피소드 경계, Scene·URDF와 엔진별 모델 identity 검사 | 자체 native integration 상태 복원 | articulation·rigid object·target 복원 |
| 실험 해석 | 공통 형식으로 데이터 비교 가능 | 적분기·충돌 solver·래스터 경로가 개별 구현 | Annotation 계약에 `physics_equivalence_verified=False`를 기록한다. 동일한 픽셀·접촉·궤적은 별도의 측정 대상이다. |

공통 코드의 실제 경계는 `source_execution_contract`, `plan_placement_reset`, `run_generation_attempts`, `run_evaluation_attempts`, `annotation_execution_contract`, `finish_annotation`이다. 이 함수들이 예산·입력·발행 의미를 공유하고 실제 센서와 스텝은 엔진에 맡긴다. [engines/common.py](../../robot_learning_workbench/src/robot_learning_workbench/engines/common.py#L17)

## 7장. 시연 한 프레임이 학습과 실물 명령에 도달하는 과정

### 7.1 Source와 Annotation에서 시간축 보존하기

제어 tick `t`의 데이터 한 줄은 **명령 직전의 관측**과 **바로 다음 물리 스텝에 적용할 명령**을 짝지은 것이다. `record_frame()`이 NumPy 표본을 복사해 `torch.from_numpy`로 `EpisodeData.add`에 넘긴다. 실행을 마친 상태에서 집기·놓기 신호를 측정한다. 따라서 같은 번호의 q가 목표와 다를 수 있다. 목표에 도달한 뒤의 관측을 현재 행의 학습 입력에 섞으면 정책이 정답을 미리 보게 된다. [기록 계약](../../robot_learning_workbench/src/robot_learning_workbench/data/recording.py#L8) · [Source의 실제 기록·스텝 순서](../../robot_learning_workbench/src/robot_learning_workbench/engines/mujoco/source.py#L40) · [Annotation 재생](../../robot_learning_workbench/src/robot_learning_workbench/engines/isaac/annotation.py#L85)

| HDF5 `data/demo_N/` 아래 키 | 한 tick의 모양·단위 | 실제 소비자 |
|---|---|---|
| `obs/policy/joint_pos` | 6, 측정된 절대 model rad. `shoulder_pan, shoulder_lift, elbow_flex, wrist_flex, wrist_roll, gripper` | 학습 `observation.state`, 재생·오차 비교 |
| `joint_targets` | 6, 해당 스텝에 적용한 절대 관절 위치 목표, 그리퍼 포함 모두 rad | 재생과 LeRobot `action`의 교사 데이터. 실제 피드백과 별도로 저장한다. |
| `commands/requested_joint_rad`, `applied_joint_rad`, `saturation_mask`, `saturation_delta_rad` | 요청 명령이 제공된 경로에 한해 원요청·적용값·축별 포화·차이 저장 | `checked_target` 재계산 결과가 실제 적용 payload와 같은지 검사, Curation에서 포화량 추적 |
| `actions` | 7, `[p*−p_prev (3 m), rotvec(R* R_prevᵀ) (3 rad), gripper_target (1 rad)]`. 이전 pose를 넘기지 않은 경우 측정 EEF를 기준으로 쓴다. | 물체 상대 EEF 궤적을 구성하는 Mimic. 6축 절대 위치 정책의 정답으로 이 배열을 잘라 쓰면 단위와 좌표계가 바뀐다. |
| `obs/datagen_info/{eef_pose,target_eef_pose}/tool0`, `object_pose/<id>`, `subtask_term_signals/<name>` | 4×4 float32 SE(3) 행렬, 구간 종료 신호는 uint8. pose frame은 `robot_base` | Mimic 구간 자르기·목표 변환. `initial_state`는 별도 보관하는 시뮬레이션 경계 상태다. |
| `obs/timestamp`, `action_timestamp`, `obs/camera_timestamps/{side,wrist}` | 시뮬레이션 기록 시간(s). 두 카메라 RGB는 segment 안의 별도 영상 | 숫자·영상 행 정렬. `collection/state`·`collection/action`에 있는 구형 표시용 gripper fraction을 정책 입력과 혼용하지 않는다. |

[각 열의 쓰기와 그리퍼 변환](../../robot_learning_workbench/src/robot_learning_workbench/data/recording.py#L25) · [공식 Policy feature 투영](../../robot_learning_workbench/src/robot_learning_workbench/data/lerobot.py#L237)

Annotation은 원 Source 에피소드의 초기 상태와 `joint_targets`를 다시 실행해 `post_step` 신호를 얻는다. `accept_annotation`은 물리 판정을 먼저 요구한다. 기본 `pick_place.annotation`의 수동 모드는 양 끝을 제외한 grasp mark가 정확히 하나 있어야 한다. 다른 수동 acceptance는 `finish_annotation`에서 명명된 `event_marks`가 하나 이상이고 모든 값이 에피소드 내부 프레임인지 검사한다. 자동 모드의 물리 통과와 사람이 남긴 mark는 서로 다른 데이터다. 발행 시 원 Source 참조를 묶어 나중에 같은 시연에서 갈라진 에피소드를 알아볼 수 있다. [acceptance별 수동 처리](../../robot_learning_workbench/src/robot_learning_workbench/engines/common.py#L215) · [공통 수락 기준](../../robot_learning_workbench/src/robot_learning_workbench/tasks/evaluation.py#L6) · [결과·계보 발행](../../robot_learning_workbench/src/robot_learning_workbench/data/publication.py#L48)

### 7.2 Mimic이 새 배치의 관절 명령을 만드는 방법

1. **시연 풀.** `configuration(pick, place)`는 잡기 신호로 끝나는 첫 구간(끝 offset 범위 0~10)과 마지막 놓기 구간을 만든다. `source_pool()`이 고유하고 순서가 있는 에피소드 ID, T×7 actions, EEF·대상별 T×4×4 행렬을 받는다. `joint_targets`가 있으면 그리퍼와 `actions[:,-1]`이 절대오차 `1e-6` 안에서 맞아야 한다. 종료 신호는 첫 값 0, 감소 없는 0→1 전환이 필요하다. CPU float32 계획용 복사본을 만들어 `DataGenInfoPool`에 넣는다. [계획 설정·입력](../../robot_learning_workbench/src/robot_learning_workbench/generation/mimic.py#L48) · [풀 구현](../../robot_learning_workbench/src/robot_learning_workbench/generation/reference/datagen_info_pool.py)
2. **물체 상대 재배치.** `randomize_boundaries`가 유효 구간을 만들고 `plan_subtask`가 첫 구간의 원 시연을 선택한다(기본 `nearest_neighbor_object`, `nn_k=3`). 다음 구간은 같은 시연을 이어 쓴다. 같은 기준좌표로 표현한 변환이라면 새 EEF 목표는 `T_obj,new · inverse(T_obj,src,start) · T_eef,src,target(t)`다. 예를 들어 블록이 오른쪽으로 옮겨지면 블록과 그리퍼의 상대 접근 자세를 보존하면서 목표가 함께 이동한다. `WaypointSequence`·`WaypointTrajectory.merge`가 시작·구간 사이를 기본 5스텝 보간한다(고정 0, action noise 0). [구간 선택·구성](../../robot_learning_workbench/src/robot_learning_workbench/generation/mimic.py#L199) · [행렬 곱 순서](../../robot_learning_workbench/src/robot_learning_workbench/generation/reference/data_generator.py#L32) · [waypoint](../../robot_learning_workbench/src/robot_learning_workbench/generation/reference/waypoint.py)
3. **IK의 입출력 경계.** `bind_kinematics`가 실행 URDF와 모델 SHA·관절 순서를 묶는다. `solve_dls`는 `frame='robot_base'`, `units='m_rad'`, 측정/직전 적용 명령 6축을 확인한다. `SO101Kinematics.inverse_kinematics`의 미지수는 팔 5축이다. 그리퍼는 시연의 절대 rad를 따로 검증해 결과의 6번째에 붙인다. [IK 진입점](../../robot_learning_workbench/src/robot_learning_workbench/generation/mimic.py#L276) · [관절 선택](../../robot_learning_workbench/src/robot_learning_workbench/generation/mimic.py#L326)

**실제 반복식.** `pin.forwardKinematics → pin.updateFramePlacements`로 현재 EEF 자세를 구한다. `e = [p*−p, pin.log3(R* Rᵀ)]`, `W = diag(1,1,1,0.01,0.01,0.01)`, `Jw = W J_arm`이다. `J_arm`은 `pin.computeFrameJacobian(..., pin.ReferenceFrame.LOCAL_WORLD_ALIGNED)`에서 지정한 팔 속도 열만 뽑은 것이다. 다음 계산을 최대 200회 반복한다. [운영 파라미터](../../robot_learning_workbench/src/robot_learning_workbench/generation/mimic.py#L242) · [Pinocchio·NumPy 구현](../../robot_learning_workbench/src/robot_learning_workbench/generation/mimic.py#L377)

`Δq = 0.3 Jwᵀ solve(Jw Jwᵀ + 0.001 I, W e)`

각 갱신 후 모델 관절 한계를 적용하며 `‖W e‖ < 0.001`이면 수렴이다. 별도로 FK 잔차 ≤ 3 mm 및 ≤ 0.12 rad인지를 진단에 쓴다. `best_effort_candidate`는 유효한 모양·유한값·관절 한계와 직전 적용 명령 대비 팔 축별 최대 점프 ≤ 0.5 rad를 검사한다. 수렴 여부·공통 pose 기준·실제 명령 적용 여부는 별도 기록이다. IK가 수렴하지 않아도 유효 후보를 반환할 수 있고, 불법 후보는 `IKFailure`로 차단된다. 이 0.5 rad는 시뮬레이션 Mimic 후보 검사값이다. [후보·진단](../../robot_learning_workbench/src/robot_learning_workbench/generation/mimic.py#L253) · [실제 시도 루프](../../robot_learning_workbench/src/robot_learning_workbench/engines/mujoco/datagen.py#L43)

### 7.3 발행 단위, 중단 복구와 이어 수집

`NativeRun`은 디렉터리와 쓰기 락을 소유하고, `NativeSegment`는 외부에 한 번에 보이게 할 기록 묶음을 소유한다. 하나의 attempt와 하나의 성공 episode도 구별한다. 예를 들어 배치 실패는 attempt 진단을 발행할 수 있지만 학습 가능한 episode는 0건이다. [NativeRun](../../robot_learning_workbench/src/robot_learning_workbench/data/native.py#L236) · [결과 종류별 발행](../../robot_learning_workbench/src/robot_learning_workbench/data/publication.py#L48)

| 시점 | 파일·동작 | 독자에게 보이는 결과 |
|---|---|---|
| 런 열기 | `.writer.lock`에 비차단 배타 `flock`. `run.json`(schema_version=1, dataset_id, execution, closed), `provenance.json.gz`, `segments/`, `.claims/`, `attempts/`, `.staging/` 생성 | 카탈로그는 런의 존재와 발행된 segment를 구별한다. [Native 카탈로그](../../robot_learning_workbench/src/robot_learning_workbench/data/native.py#L95) |
| 시도와 기록 | `claim_attempt`·`segment`가 ID와 대상 위치 확보. 임시 segment 아래 `data.hdf5`와 `media/demo_N/{side,wrist}.mp4` 기록 | `.staging`에 남아 있는 일부 HDF5·영상은 공개 episode로 세지 않는다. [예약](../../robot_learning_workbench/src/robot_learning_workbench/data/native.py#L301) · [파일 쓰기](../../robot_learning_workbench/src/robot_learning_workbench/data/native.py#L367) |
| 최종 발행 | handler flush/close → h5py로 `data` 키와 `num_samples` 대조 → HDF5 fsync → `segment.json.gz`(complete·episode 순서·attempt·실행 identity) → 영상 fsync → `os.rename`으로 `segments/<id>/`에 게시하고 부모 디렉터리 동기화 | 완전한 기록이 디렉터리 단위로 보인다. 발행된 segment 안의 HDF5를 다시 열어 뒤에 붙이지 않는다. [commit](../../robot_learning_workbench/src/robot_learning_workbench/data/native.py#L406) |
| 취소·장애 | `abort`·`discard_source_attempt`, 비활성 소유자에서 `recover`. 미발행 claim을 명시적으로 `interrupted_unknown` 처리할 수 있다. | 복구는 완료 건수·미해결 intent를 구분하고 임시 데이터를 자동 승격하지 않는다. [폐기](../../robot_learning_workbench/src/robot_learning_workbench/data/native.py#L439) · [복구](../../robot_learning_workbench/src/robot_learning_workbench/data/native.py#L503) |

**같은 출력에 추가하기와 새 출력에서 이어가기.** `NativeRun(..., append=True)`는 기존 루트의 락·메타데이터를 확인하고 다음 순번에 *새 segment*를 쓴다. `resume_to(previous, output, execution)`는 이전 런이 비활성이고 미해결 intent가 없는지 확인하고, 새 루트에 기존의 닫힌 segment를 hardlink/복사해 부모 dataset ID·metadata SHA를 남긴다. 공통 `_validate_continuation`은 Scene, 보정, 모델, 물체, 태스크, recording과 예산·이력 일치를 본다. Datagen은 seed·annotated input·pool 순서·IK까지, Sim Eval은 정책·평가 계약까지 필요하다. [동일 경로](../../robot_learning_workbench/src/robot_learning_workbench/data/native.py#L274) · [공통 검사와 새 출력](../../robot_learning_workbench/src/robot_learning_workbench/data/native.py#L524)

`workflow_contract_version='native-collection/1'`은 **호환 가능성**을, `workflow_code`의 파일별 SHA는 **어떤 생산 코드였는지**를 나타낸다. 양쪽이 현행 버전이면 버전 일치와 유효한 provenance를 요구한다. 버전 필드가 없는 기록은 `_legacy_v1`·`same_workflow_after_package_split` 등 승인된 이력 비교를 거친다. 새 버전 문자열을 맞춰도 모델·보정·Task·이력 검사가 우회되지는 않는다. 재개안이 세그먼트를 공유하는 경우 예전 producer identity도 `execution_history`로 보존한다. [시맨틱 버전과 이행](../../robot_learning_workbench/src/robot_learning_workbench/data/workflow_migration.py#L49) · [호환성 진입점](../../robot_learning_workbench/src/robot_learning_workbench/data/workflow_migration.py#L114) · [생성자 이력 보존](../../robot_learning_workbench/src/robot_learning_workbench/data/native.py#L565)

### 7.4 Curation과 LeRobot Dataset

`save_curation`은 원본을 편집하는 대신 부모 identity와 선택 ID·순서·프레임 범위·split을 기록한다. `episode_origin`/`episode_lineage`는 원 dataset/episode, Native alias, 기록된 source episode/session 계보를 꺼낸다. `lineage_groups`는 공유 키가 하나라도 있는 에피소드들을 연결 성분으로 묶는다. 예를 들어 A와 B가 같은 시연에서 나오고 B와 C가 또 다른 원본을 공유하면 세 에피소드가 함께 이동한다. `split_dataset`은 seed로 순서를 정한 뒤 `closest_train_groups`로 목표 train 건수에 가까운 **그룹 집합**을 고른다. 단독 그룹들만 있으면 개별 비복원 추출을 한다. 양 split이 비거나, 파생 에피소드의 계보를 증명할 수 없거나, 같은 조상이 양쪽에 걸치면 검사를 통과하지 못한다. [선택 뷰](../../robot_learning_workbench/src/robot_learning_workbench/data/curation.py#L48) · [split](../../robot_learning_workbench/src/robot_learning_workbench/data/curation.py#L306) · [계보·그룹·목표 건수](../../robot_learning_workbench/src/robot_learning_workbench/data/lineage.py#L49)

`data.lerobot.materialize`/`merge`는 선택 범위를 실제 LeRobot 0.4.1 데이터셋으로 발행한다. 순서는 다음과 같다. [버전 및 staging](../../robot_learning_workbench/src/robot_learning_workbench/data/lerobot.py#L33) · [materialize](../../robot_learning_workbench/src/robot_learning_workbench/data/lerobot.py#L237)

1. Native HDF5에서 `obs/policy/joint_pos → observation.state`, `joint_targets → action`을 매핑한다. 계약이 있는 데이터는 축 순서·(6,) 모양·float32/64와 카메라별 shape/fps를 검사한다. 원본 프레임 번호와 시간이 증가하며 기록 FPS에 맞아야 한다.
2. 선택 구간의 숫자·작업 문장을 준비해 공식 `compute_episode_stats`, `ds._save_episode_data`, `ds.meta.save_episode`로 Parquet 행·episode 메타데이터를 작성한다. 출력 상대 시계 `timestamp`와 원본 `source.timestamp`, `source.frame_index`를 함께 보관한다.
3. MP4는 원본별 `share_file`로 링크/복사하고 metadata의 `from_timestamp/to_timestamp`로 구간을 가리킨다. `_video_window`는 PyAV를 사용해 선택 구간·통계를 검사한다. 프레임 선택을 이유로 매번 영상을 재인코딩하지 않는다. `meta/info.json`과 `workbench.json`에 feature_map·control_contract·출처·split을 쓰고 staging을 발행한다. [영상 구간 읽기](../../robot_learning_workbench/src/robot_learning_workbench/data/lerobot.py#L126) · [Parquet·영상·출처 메타](../../robot_learning_workbench/src/robot_learning_workbench/data/lerobot.py#L389)

### 7.5 정책 학습, 오프라인 검증과 Sim Eval

| 모델 | 실제 학습 진입점 | 저장·로딩에서 주의할 계약 |
|---|---|---|
| ACT | `learning.train.training_command` → 현재 Python의 `-m lerobot.scripts.lerobot_train --config_path=...` | 공식 학습 설정과 선택한 Dataset·출력을 대조한다. resume은 닫힌 체크포인트·동일 dataset identity·더 큰 cumulative steps를 요구한다. [학습 명령](../../robot_learning_workbench/src/robot_learning_workbench/learning/train.py#L53) · [학습 실행](../../robot_learning_workbench/src/robot_learning_workbench/learning/train.py#L205) |
| SmolVLA | `-m robot_learning_workbench.learning.smol_compat` | `lerobot.policies.smolvla.modeling_smolvla` 원본 SHA `f3195d94eac083b3360e0b8596f8fb6816f375d576f4d579698153b6e6846ec3`를 확인한 프로세스에서만 loss의 `action_is_pad` 키와 유효 action scalar 분모를 보완한다. 패치 ID는 `smolvla-0.4.1-valid-action-loss-v1`이며 Workbench 체크포인트 재개·로드 때 대조한다. [수정·import 경계](../../robot_learning_workbench/src/robot_learning_workbench/learning/smol_compat.py#L15) · [로드 검사](../../robot_learning_workbench/src/robot_learning_workbench/learning/policy.py#L264) |
| SimVLA | `-m lerobot_policy_simvla.train`. `@PreTrainedConfig.register_subclass('simvla')`와 `SimVLAPolicy(PreTrainedPolicy)` | config의 `variant`가 모델을 결정한다. v1은 `AutoModelForImageTextToText` + `SimVLA1Core`, v2는 `SiglipVisionModel` + `SimVLA2Core`다. 로컬 `AutoTokenizer`·backbone 구성, 6축 입출력, 공식 pre/post processor를 묶어 저장·복원한다. [설정 등록](../../lerobot_policy_simvla/src/lerobot_policy_simvla/configuration_simvla.py#L52) · [모델](../../lerobot_policy_simvla/src/lerobot_policy_simvla/modeling_simvla.py#L35) · [프로세서](../../lerobot_policy_simvla/src/lerobot_policy_simvla/processor_simvla.py) · [학습 어댑터](../../lerobot_policy_simvla/src/lerobot_policy_simvla/train.py#L111) |

SimVLA 등록에는 두 층이 있다. 패키지를 import하면 `SimVLAConfig`가 등록된다. 0.4.1 학습 진입점은 해당 프로세스에서만 `factory.get_policy_class`와 `trainer.make_pre_post_processors`를 연결한다. 신규 학습의 `make_simvla_pre_post_processors`는 feature 검증 후 `make_act_pre_post_processors(config, dataset_stats)`를 재사용하고, 저장 processor가 있는 경우에는 원래 로더를 호출한다. [패키지 진입점](../../lerobot_policy_simvla/src/lerobot_policy_simvla/__init__.py) · [트레이너 바인딩](../../lerobot_policy_simvla/src/lerobot_policy_simvla/train.py#L125) · [프로세서 팩터리](../../lerobot_policy_simvla/src/lerobot_policy_simvla/processor_simvla.py#L5)

SimVLA의 `ARCHITECTURES` 튜플(폭/깊이/헤드/영상 변 길이/기본 LR)은 `v1_small=(768,12,12,384,1e-4)`, `v1_large=(1024,24,16,384,2e-4)`, `v2=(1024,24,16,256,5e-4)`다. config 기본 `chunk_size=n_action_steps=flow_steps=10`, 관측 1개다. STATE/ACTION은 processor에서 MEAN_STD, VISUAL은 IDENTITY이며 모델의 영상 전처리가 뒤따른다. `select_action`은 예측 청크를 큐에서 하나씩 반환하고 `reset`이 에피소드 경계를 만든다. LoRA, backbone freeze, gradient accumulation, 8-bit optimizer, v2 EMA는 설정과 환경에 따라 선택한다. [모델별 상수](../../lerobot_policy_simvla/src/lerobot_policy_simvla/configuration_simvla.py#L9) · [입출력·큐·optimizer](../../lerobot_policy_simvla/src/lerobot_policy_simvla/modeling_simvla.py#L143)

`load_policy`는 로컬 체크포인트 identity·config·weights·processors·feature 모양을 검증하고 `.to(device).eval()` 및 `reset()`을 호출한다. `observation_batch`는 6축 측정값을 float32 [1,6], 640×480 uint8 RGB 두 장을 [1,3,480,640] float [0,1]로 변환하고 언어 입력은 `task=[문장]`으로 전한다. `infer`는 `torch.inference_mode`에서 `pre → policy.select_action → post`를 거친 뒤 유한한 6축 절대 model rad인지 검사한다. 모델 파일 로드만으로 로봇 명령 권한이 생기지 않는다. [관측 변환](../../robot_learning_workbench/src/robot_learning_workbench/learning/policy.py#L156) · [저장 모델 로드](../../robot_learning_workbench/src/robot_learning_workbench/learning/policy.py#L264) · [추론](../../robot_learning_workbench/src/robot_learning_workbench/learning/policy.py#L313)

- **Offline Validation**은 `LeRobotDataset`과 순차 `DataLoader(batch_size=1, shuffle=False)`로 독립 데이터셋의 정답 action과 비교한다. 에피소드마다 큐를 reset한다. 학습 데이터와 계보 중복을 확인하고 축별 MAE/RMSE와 추론 지연을 `validation.json`에 남긴다. `physical_success='unmeasured'`이며 단위 근거가 없는 외부 모델은 일반 MAE/RMSE로 표기한다. [독립성·지표](../../robot_learning_workbench/src/robot_learning_workbench/learning/validate.py#L10)
- **Sim Eval**은 모델의 출력으로 엔진을 실제 step하고 `post_evaluation`에서 tracker와 선택한 success 함수를 호출한다. 놓기/집기/성공 최초 tick 및 조건부 drop 근거를 저장한다. 기본 시간 예산은 `ceil(timeout_s × 30)`, 기본 timeout 10 s다. 첫 step 이전에 성공 조건이 참이면 `initial_state_satisfied`, `success=False`, `policy_executed=False`로 구분한다. 학습 loss나 오프라인 관절 오차만으로 물체를 집어 놓는 성공률을 대체할 수 없는 이유다. [평가 계약·초기 성공](../../robot_learning_workbench/src/robot_learning_workbench/tasks/evaluation.py#L15) · [스텝별 판정](../../robot_learning_workbench/src/robot_learning_workbench/tasks/evaluation.py#L43)

### 7.6 실물 SO-101의 관측·추론·명령 경계

| 항목 | Leader → Follower Teleoperation | Policy → Follower Real Evaluation |
|---|---|---|
| 진입 | `Teleoperation.start`의 세션·1회 시작 명령·모드·토크·초기 목표 점검. 이미 켜진 축과 새로 활성화하는 축을 구별 | `observe_only`는 정책을 실행하고 명령 미리보기를 기록한다. `execute`는 1 episode, `enable_motion=true`, Scene·Follower Precision·카메라, 명령 매핑이 필요하다. `policy_approve`에서 `workspace_clear`·`emergency_stop_ready` 둘 다 true, 제한 15 s, 같은 poll의 cancel 우선 |
| 주기·추종 | 30 Hz 루프. `abs(last_goal−q)>0.15 rad`면 차단. 허용 구간은 측정 q±0.15와 직전 목표±0.05 rad의 교집합. Leader/Follower age 한도 100 ms | 30 Hz 예산에서 `min(max_joint_delta_rad, max_joint_speed_rad_s × 1/30)`. 기본 `min(0.05, 0.5/30) ≈ 0.01667 rad/tick`. 첫 목표는 측정 자세, 이후 0.25 s ramp. 측정값과 직전 적용값 차이 > 0.15 rad면 차단 |
| 입력과 출력 | 유효 model/Precision/SDK 구간에 들어가는 정수 명령만 전달 | `q_measured → real_to_sim → 무왜곡 Side/Wrist + task → policy → sim_to_real → 최신 피드백 재확인 → PolicyActuation.send`. 관절 한계·추종창·변화량창 교집합에 encoder 반 카운트 여유를 두고 실제 양자화 결과도 재검사 |
| 지연·정지 | heartbeat, stale read, 전송 오류가 있으면 supervised stop으로 전이 | 카메라–관절 시차 ≤ 100 ms, 프레임 age ≤ 200 ms, 송신 직전 피드백 age ≤ 100 ms. `_InferenceWorker`는 daemon 1개·길이 1 큐. 전처리를 포함해 기본 0.1 s 이내, 대기 중에도 약 3 ms 간격으로 취소·기한 확인. 명령 전송은 제어 스레드만 담당 |
| 종료 증거 | `Follower.stop()`가 인가된 축을 현재 위치에서 hold하고 readback 확인. 실패 시 해제 결과를 검사 | `close()`에서 세션 소유 토크의 해제를 집계한다. `unknown`은 `command_effect='unknown'` 및 오류로 전파한다. 추론 스레드 join은 최대 1 s이며 멈추지 않은 정책을 동시에 reset하지 않는다. |

[Teleop 수명주기](../../robot_learning_workbench/src/robot_learning_workbench/robot/teleop_loop.py) · [Teleop 창](../../robot_learning_workbench/src/robot_learning_workbench/robot/supervised.py#L274) · [PolicyActuation](../../robot_learning_workbench/src/robot_learning_workbench/robot/supervised.py#L390) · [실행 모드 검사](../../robot_learning_workbench/src/robot_learning_workbench/recipe.py#L321) · [실행 승인](../../robot_learning_workbench/src/robot_learning_workbench/robot/live.py#L95) · [루프·기한·송신](../../robot_learning_workbench/src/robot_learning_workbench/robot/live.py#L489) · [stop 및 disconnect](../../robot_learning_workbench/src/robot_learning_workbench/robot/devices.py#L297)

### 7.7 외부 어댑터가 받는 것과 내보내는 것

- **ROS 2**는 Native episode·Scene을 읽어 로봇 설명, 카메라 격자, 시간표, 정적·동적 TF와 `episode.json`/`frames.jsonl`을 준비한다. 실물에서 보정이 실제로 활성화된 경우에만 보정된 policy 필드를 sim model rad로 쓰고, 미보정이면 측정 필드를 real model rad로 쓴다. ROS 측 `rosbag2_py.SequentialWriter`/`SequentialReader`가 CDR·sqlite3 bag을 기록/검사한다. 토픽은 `/joint_states`, `/tf`, `/tf_static`, `/robot_description`, 각 `/side`·`/wrist` 아래 `image`·`camera_info`다. `probe_replay`에서는 재생 `/clock`과 TF 조회도 검사한다. [엔진 밖 추출](../../adapters/ros2/export_episode.py#L96) · [토픽·bag](../../adapters/ros2/rosbag_bridge.py#L26) · [재생 검사](../../adapters/ros2/rosbag_bridge.py#L256)
- **System ID**의 입력은 선택한 축의 step/ramp/sine 계획, Scene·장치 identity, 명령·피드백 시간열과 6축 real model rad다. `read_plan/read_telemetry`로 입력을 검사하고 같은 명령을 `mujoco_replay.replay`로 재생한다. `fit_response`·`compare_responses`가 지연, 시정수/이득, 상승시간·오차를 비교하고 `sim_replay.json`, `report.json`, `report.md`, `response.png`를 작성한다. 합성 입력과 실측 로그를 구별하므로 합성 응답만으로 실물의 동특성을 확정할 수 없다. [계획·CLI](../../adapters/system_id/cli.py#L17) · [입력](../../adapters/system_id/records.py#L40) · [재생](../../adapters/system_id/mujoco_replay.py#L207) · [분석](../../adapters/system_id/analysis.py#L15) · [리포트](../../adapters/system_id/report.py#L10)

## 8장. End-to-End 데이터 계약과 파일 지도

### 8.1 한 실행을 앞뒤로 추적하는 10단계 표

왼쪽에서 오른쪽으로 읽으면 각 단계의 입출력과 거부 조건이 보인다. 문제가 생겼을 때는 거꾸로 읽는다. 예를 들어 Sim Eval 결과에서 `policy_checkpoint_step`과 `policy_identity`를 찾고, 체크포인트의 dataset identity → `workbench.json`의 source identity → Native segment의 원본 episode 계보 순으로 내려가면 학습 데이터의 출처를 확인할 수 있다. [평가 identity 기록](../../robot_learning_workbench/src/robot_learning_workbench/tasks/evaluation.py#L25) · [체크포인트 봉인](../../robot_learning_workbench/src/robot_learning_workbench/learning/policy.py#L200) · [데이터 출처 기록](../../robot_learning_workbench/src/robot_learning_workbench/data/lerobot.py#L389)

| 단계 | 진입점(UI/CLI/Worker) | 읽는 입력 파일·필드 | 내부 핵심 변환 | 생성·발행 산출물 | 다음 단계로 넘기는 불변 계약 | 위반 시 차단 지점 |
|---|---|---|---|---|---|---|
| 1. 장치·Rig 등록 | Scene Prepare 장치 설정·Precision 세션 | 장치 구성, SDK 모터 보정, Leader/Follower Precision, 원본·실행 URDF, 카메라 구성·유효 보정 | 장치 ID·축 이름·모델 지문 바인딩, raw encoder ↔ model rad 매핑 | `devices/<id>/capture.yaml` 및 참조 프로필, 프로젝트의 장치/Rig 바인딩 | 동일한 축 순서·모델 SHA·역할·단위. 명령용 매핑은 별도 해석 | 다른 장치/모델 또는 모호한 명령 매핑은 `binding`/`follower_command`에서 실패. [장치 등록](../../robot_learning_workbench/src/robot_learning_workbench/robot/registration.py) · [세션 바인딩](../../robot_learning_workbench/src/robot_learning_workbench/robot/session_devices.py#L21) · [명령 확인](../../robot_learning_workbench/src/robot_learning_workbench/robot/configuration.py#L145) |
| 2. 동기 캡처 | Scene Prepare 연결·캡처 → `HardwareSession`, snapshot writer | monotonic timestamp가 있는 Side/Wrist RGB, 구간별 q, 장치/보정 identity | `prepare_snapshot`이 카메라 시점의 q와 구간 안정성을 계산. `SnapshotStore`와 Builder가 봉인·등록 | `input/captures/<session>/capture_NNN/{metadata.json,state.json,side.png,wrist.png,capture_manifest.yaml,COMPLETE}`, `input/evidence.yaml` | `q_measured`·관측 시간·RGB/모델 SHA. 정합 적격과 외형 참고 구분 | 시간 구간 미충족은 정합 근거에서 제외. 손상·잘못된 모델은 등록/검증에서 격리 또는 차단. [준비](../../robot_learning_workbench/src/robot_learning_workbench/robot/capture.py#L213) · [저장](../../robot_learning_workbench/src/robot_learning_workbench/robot/snapshots.py#L287) · [재수입](../../real2sim_builder/src/real2sim_builder/capture.py#L901) |
| 3. Scene 제작·Refit | `reconstruct` / `refit-pairs` → `run_scene_agent` | evidence, q/FK, Library 버전·실측·메모, Refit은 기준 Revision과 선택 Pair | 허용 입력 동결 → Stage 1/2 잠금 또는 승계 → 제출 컴파일 → 관측 자세별 검토·선택 | Candidate 초안, `workspace/{draft,validated}.json`, `metrics.json`, 체크포인트·`evidence/index.html`(도달한 검사에 따라) | 원본/holdout 분리, Scene 서명·검증 계약 버전, 이미지 SHA | `compile_scene`·기하 선택·영수증 검증. 부분 초안도 기록하므로 저장 여부만으로 READY를 판단하지 않는다. [자동화](../../real2sim_builder/src/real2sim_builder/automation.py#L67) · [Agent 루프](../../real2sim_builder/src/real2sim_builder/agent_workspace.py) · [선택](../../real2sim_builder/src/real2sim_builder/fitting_scores.py) |
| 4. Export·공식 등록 | Builder `export_revision → verify_package → register_export` | 선택된 Scene·로봇/물체 자산·보정·카메라와 엔진 준비 조건 | 모듈형 MJCF·USD, 무왜곡 격자와 profile 생성, 종속 파일 검증 후 원자 발행 | `exports/<revision>/scene.json`·모델·`manifest.json`, `configuration/native-*.json`, `project.yaml.execution_packages` | `scene_id + revision + manifest_sha256` 및 엔진별 Pose/Physics 준비 상태 | 누락 자산/잘못된 SHA·충돌하는 불변 Revision·모드 준비 실패를 별개로 처리. [발행](../../real2sim_builder/src/real2sim_builder/export.py#L454) · [패키지 로더](../../scene_contract/src/scene_contract/package.py#L546) · [등록](../../real2sim_builder/src/real2sim_builder/registration.py#L95) |
| 5. Real/Sim | UI `real_sim_setup` → Stage `paired_session` → `RealSimSession` | 등록된 Scene·Native **pose** 설정·장치 구성·P2·동기 RGB/q | Leader/Follower 감독 제어와 측정 자세의 Sim 투영. 레거시 `real_sim` Stage와 UI `paired_session`을 구별 | 원본 캡처 + `pair.json`·`pair-manifest.json`·Sim/무왜곡 RGB와 세션 보고서 | 측정 q와 촬영 시각, 원본 메타 SHA와 기준 Revision. 새 Pair는 Refit 입력 | `resolve_registered_pose`에서 다른 모드/등록 거부. 장치 상태·시간 및 Pair 파일 SHA 별도 검사. [UI 구성](../../robot_learning_workbench/src/robot_learning_workbench/ui/session_operations.py#L135) · [세션](../../robot_learning_workbench/src/robot_learning_workbench/robot/real_sim.py#L57) · [Pair 봉인](../../robot_learning_workbench/src/robot_learning_workbench/robot/pairs.py#L39) |
| 6. Source Demo | Studio Source → Stage `source` → 엔진별 `source.run` | Recipe `inputs.scene`과 선택 입력 `inputs.scene_revision`, `objects`, `single_task`, Leader 또는 recorded Source | 지지면 배치와 reset → pre-step 6축 상태·RGB·target → Physics step → 저장/폐기 | `source/<run>/` Native HDF5·MP4·초기 상태·recording/Scene identity | pre-step state, 6축 절대 위치 목표(rad), `actions` 7D, 양 카메라 30 fps, episode 경계 | Prepare Physics 바인딩, `record_frame` 및 `NativeSegment.commit`. Live Leader 수집은 한 환경이다. [입력](../../robot_learning_workbench/src/robot_learning_workbench/scene_preparation.py#L386) · [기록](../../robot_learning_workbench/src/robot_learning_workbench/data/recording.py#L25) · [발행](../../robot_learning_workbench/src/robot_learning_workbench/data/native.py#L406) |
| 7. Annotation | Stage `annotation`, `manual`/`auto` | 온전한 Source episode, 기록된 초기 상태·적용 명령·에피소드 범위, `functions.acceptance` | 동일 모델 좌표에서 물리 재생, post-step tracker·marks와 acceptance 평가 | `annotation/<run>/segments/...`, 구간 종료 신호·원 Source 참조·시도 사유 | `tool0`·물체 pose(t), 단조 grasp 신호와 재생 출처. 실패 attempt는 성공 episode와 별개 | 불완전한 범위·모델 불일치·유효하지 않은 marks 또는 물리 판정. [재생 계약](../../robot_learning_workbench/src/robot_learning_workbench/engines/common.py#L201) · [물리·manual 수락](../../robot_learning_workbench/src/robot_learning_workbench/engines/common.py#L215) |
| 8. Mimic/Datagen | Stage `datagen` → `source_pool/plan_subtask/solve_dls` | 해당 엔진·Scene과 호환되는 Annotation, pick/place ID, `seed/max_attempts`, 물체 배치 | 원본과 새 물체 frame 사이 retarget → 5축 DLS + 1축 그리퍼 → 물리 실행·태스크 판정 | `datagen/<run>/`의 성공 episode, 시도 결과·IK·선택 시연 계보 | 명령과 실제 post-step 신호, annotated input·pool 순서·IK 지문·시도 번호 | 모델·partition·grasp 전환, IK 관절/점프 한계, 성공 수/시도 수 예산. [입력·시도](../../robot_learning_workbench/src/robot_learning_workbench/engines/mujoco/datagen.py#L20) · [IK](../../robot_learning_workbench/src/robot_learning_workbench/generation/mimic.py#L298) · [발행](../../robot_learning_workbench/src/robot_learning_workbench/data/publication.py#L62) |
| 9. Curation/LeRobot | Data Curation 및 Stage `convert`/`merge` | Native/선택 뷰·episode ID·부모 identity·범위·영상·학습 역할 | ancestry 연결 성분 단위 split, 6축 feature·카메라·언어 변환, Parquet·영상 구간 색인 | Curation revision JSON, `dataset/<name>/{meta,data,videos,workbench.json}` | `action=joint_targets`, `observation.state=obs/policy/joint_pos`, feature names 및 원본 범위·시간 보존 | 조상 공유/불명 계보, 출력 충돌, 잘못된 shape·시계·혼합 카메라 조건. [split](../../robot_learning_workbench/src/robot_learning_workbench/data/curation.py#L306) · [변환](../../robot_learning_workbench/src/robot_learning_workbench/data/lerobot.py#L237) |
| 10. Train → Sim/Real Eval | Stage `train`, `offline_validation`, `simulation_evaluation`, `real_evaluation` | 공식 Dataset·학습 config → weights/processors/제어 계약. Sim은 Scene/Physics, 실물은 장치·광학 격자·명령 보정·이번 실행 승인 | 학습·체크포인트 봉인 → 시연 정답 오차 / 폐루프 물리 성공 / 실물 정변환·추론·역변환·제한 송신 | `policy/<run>/checkpoints/`, `validation.json`, `evaluation/<run>/` 시도·episode·지표 또는 실물 모드별 보고 | 체크포인트·데이터 identity, 축 순서/단위, 카메라 feature. 각 평가의 success 의미를 따로 보존 | 학습 재개 config·검증 split·정책 feature·실물 `policy_approve`·시간·토크 검사. [학습](../../robot_learning_workbench/src/robot_learning_workbench/learning/train.py#L53) · [오프라인](../../robot_learning_workbench/src/robot_learning_workbench/learning/validate.py#L10) · [Sim](../../robot_learning_workbench/src/robot_learning_workbench/tasks/evaluation.py#L43) · [실물](../../robot_learning_workbench/src/robot_learning_workbench/robot/live.py#L139) |

### 8.2 workbench_runs/ 트리와 소유자·소비자

아래는 조사 시점에 존재하는 **최상위 디렉터리 20개 전체**와 실행을 추적할 때 필요한 하위 경로다. 반복되는 실행 ID·해시·segment와 설치 환경/진단의 내부는 패턴으로 접었다. `<...>`는 변하는 이름이며 `{a,b}`는 같은 수준의 항목이다. 4.5절은 새 Candidate의 생성 규칙, 여기의 `auto_003`·`refit_001`은 기존 데이터의 이름이다. 실제 모든 하위 디렉터리 이름은 저장소 루트에서 읽기 전용 명령 `find -P workbench_runs -type d -print`로 펼칠 수 있다. UI가 제시하는 기본값은 `ui.paths`에서 결정하며 저장된 Recipe에는 실제 `output.directory`가 고정된다. [경로 규칙](../../robot_learning_workbench/src/robot_learning_workbench/ui/paths.py#L9) · [데이터셋 탐색기](../../robot_learning_workbench/src/robot_learning_workbench/data/curation.py#L17)

```text
workbench_runs/
├── devices/
│   ├── .active_configuration.json
│   └── so-101-device/
│       ├── capture.yaml · cameras.json · leader.json · follower.json · effective_calibration.json
│       ├── calibration/{leader,follower}/<sdk-id>.json
│       └── precision/{leader.json,follower.json,source-model.urdf.source}
├── calibration/sessions/{precision_<date>_<n>.yaml,precision_<date>_<n>/,.workbench-runs/}
├── robot_rigs/so101_wrist_cam/
│   ├── rig.yaml · URDF · XML
│   ├── {assembly,fingertip_pads,source,urdf_meshes}/
│   └── isaac/{binding.json,so101_wrist_cam.usdc}
├── object_assets/{.versions/,<asset_id>/vNNN/{manifest.json,usd/,visual_*.obj,collision_*.obj}}
├── .assets/<sha256>
├── capture/{session_<date>_<n>.yaml,session_<date>_<n>/,.workbench-runs/}
├── scenes/colorblock-pickplace/
│   ├── project.yaml · history.jsonl
│   ├── configuration/native-<manifest SHA>-<engine>-<mode>.json
│   ├── input/{evidence.yaml,scene_memo.txt,robot/,assets/,scene_photos/}
│   ├── input/captures/<session>/capture_NNN/
│   │   ├── capture_manifest.yaml · COMPLETE · metadata.json · state.json · model/
│   │   ├── side.png · wrist.png
│   │   └── pair.json · pair-manifest.json · sim_*.png · real_rectified_*.png  [Pair]
│   ├── scratch/agent/{auto_003,refit_001}/
│   │   ├── candidate.json · candidate_scene.yaml · metrics.json · reconstruction.json
│   │   ├── evidence/index.html · fitting/ · modeling/ · workspace/
│   │   └── alignment_source.yaml · reconstruction_memo.json                 [기존 Refit]
│   ├── exports/{refit_001-cup-ids,refit_001-fingertip-contact-review}/
│   │   ├── manifest.json · scene.json · authored_scene.json · provenance.json
│   │   ├── calibration.json · effective_calibration.json · camera_projection.json
│   │   └── execution_profiles.json · scene.xml · scene_base.xml · scene.usda · objects/ · assets/
│   ├── working/{capture_import.json,state.json,owner.json,calibration_holdout_usage.jsonl}
│   └── _removed_captures/<id>/
├── real_sim/{real_sim_<date>_<n>.yaml,real_sim_<date>_<n>/,.workbench-runs/}
├── scripts/{source,annotation,datagen,simulation_evaluation,train}/
├── source/<run>/                    예: red_to_cup_1_20ep
├── annotation/<run>/                예: red_to_cup
├── datagen/<run>/                   예: red_to_cup_50
├── curation/{source,datagen}/<dataset>/<revision>.json
├── dataset/<name>/
│   ├── meta/{info.json,episodes/,…} · data/chunk-*/file-*.parquet
│   └── videos/<feature>/chunk-*/file-*.mp4 · workbench.json · workbench-publication.json
├── policy/
│   ├── <run>.official-config.json · <run>.official.log · <run>.training-intent.json
│   └── <run>/{checkpoints/<step>/{pretrained_model/,training_state/},training-result.json}
├── evaluation/<run>/                예: train_002_act_cup_1/evaluation-summary.json
├── runtime/{qt/{bin,include,lib,lib64,pyvenv.cfg},reconstruction.yaml}
├── diagnostics/<진단별 작업 디렉터리>/
├── .review/
└── review_bundles/
```

**같은 이름을 쓰는 두 종류의 런.** `source`·`annotation`·`datagen`·평가에는 다음 두 구조가 나란히 생길 수 있다. 예를 들어 녹화가 실패했을 때 Worker가 왜 종료됐는지는 ①에서 보고, 실제로 학습에 읽힐 episode가 몇 개인지는 ②에서 확인한다. [요청 예약 및 실행](../../robot_learning_workbench/src/robot_learning_workbench/run.py#L145) · [Native 카탈로그](../../robot_learning_workbench/src/robot_learning_workbench/data/native.py#L95)

```text
① <출력 부모>/.workbench-runs/
   ├── requests/<요청 해시>.json
   └── <run_id>/{run.json,worker_request.json,prepared.json,recipe.yaml,events.jsonl,
                 events.idx,commands/,acks/,preview/,result.json,…}
   <출력 부모>/.workbench-output-<해시>.{json,lock}   같은 목적지의 동시 소유 방지

② <출력 부모>/<dataset-run>/
   ├── run.json · provenance.json.gz · .writer.lock
   ├── .claims/ · attempts/ · .staging/
   └── segments/<ordinal>-<intent>/
       ├── segment.json.gz · data.hdf5                 HDF5 그룹 data/demo_N/
       └── media/demo_N/{side,wrist}.mp4
```

| 폴더 | 작성·관리 책임 → 주 소비자 |
|---|---|
| `devices`, `calibration`, `robot_rigs` | 장치 설정·Precision 세션·리그 작성 → `session_devices.construct`, Builder, Source/Real Eval 입력 바인딩. 공용 장치의 현재 프로필과 과거 패키지에 고정된 사본의 수명주기가 다르다. [장치](../../robot_learning_workbench/src/robot_learning_workbench/robot/session_devices.py#L21) · [Rig 선택](../../robot_learning_workbench/src/robot_learning_workbench/scene_preparation.py#L64) |
| `object_assets`, `.assets` | Builder가 물체 ID별 버전·매니페스트를 관리 → 제작 Agent/Export가 읽는다. 별개로 `scene_migration.own_file`는 이전 자산 바이트를 해시 풀에 담고 목적지에 hardlink한다. [Library](../../real2sim_builder/src/real2sim_builder/object_assets.py) · [이관 풀](../../robot_learning_workbench/src/robot_learning_workbench/scene_migration.py#L9) |
| `scenes` | Project·Candidate 작성자 → 검토자는 `evidence/index.html`, 실행기는 특정 Revision의 `scene.json`을 읽는다. `working`과 `_removed_captures`는 작업 상태·과거 자료이며 실행 목록은 `project.yaml`의 등록을 따른다. [Project](../../real2sim_builder/src/real2sim_builder/project.py) · [실행 Scene 선택](../../robot_learning_workbench/src/robot_learning_workbench/scene_preparation.py#L275) |
| `capture`, `real_sim` | UI가 세션 Recipe와 출력 경로를 확보 → 장치 Worker가 실행 결과를 기록 → 정합은 프로젝트에 등록된 캡처/Pair를 읽는다. 세션 출력과 프로젝트 원본 폴더의 용도가 다르다. [저장 경로](../../robot_learning_workbench/src/robot_learning_workbench/ui/paths.py#L40) · [세션 기록](../../robot_learning_workbench/src/robot_learning_workbench/robot/snapshots.py) · [Refit 선택](../../real2sim_builder/src/real2sim_builder/automation.py#L288) |
| `scripts` | Source/단계별 설정 패널이 Recipe를 저장 → Prepare와 Worker가 저장된 YAML의 SHA를 확인한다. [Source 설정](../../robot_learning_workbench/src/robot_learning_workbench/ui/source_settings.py) · [파이프라인 설정](../../robot_learning_workbench/src/robot_learning_workbench/ui/pipeline_settings.py) |
| `source` → `annotation` → `datagen` | 수집 → 물리 재생 → Mimic 시도 작성자가 각각 Native 런을 소유. 다음 Stage와 Curation은 발행된 segment만 연다. [공통 계약](../../robot_learning_workbench/src/robot_learning_workbench/engines/common.py#L17) · [NativeRun](../../robot_learning_workbench/src/robot_learning_workbench/data/native.py#L236) |
| `curation` → `dataset` | 선택 뷰 관리자가 부모와 선택 범위를 기록 → 변환기가 공식 Dataset을 발행 → Trainer와 Offline Validation이 읽는다. [선택](../../robot_learning_workbench/src/robot_learning_workbench/data/curation.py#L48) · [발행](../../robot_learning_workbench/src/robot_learning_workbench/data/lerobot.py#L237) |
| `policy` → `evaluation` | 학습 실행기가 공식 로그·체크포인트를 봉인 → 평가 실행기가 고정된 모델을 읽고 결과를 별도 출력에 저장한다. [저장](../../robot_learning_workbench/src/robot_learning_workbench/learning/train.py#L205) · [정책 로드](../../robot_learning_workbench/src/robot_learning_workbench/learning/policy.py#L264) |
| `runtime` | Studio launcher가 `qt/bin/python3.11`을 기본 UI 인터프리터로 사용한다. Builder 설정 파일은 `runtime/reconstruction.yaml`이다. [기동 경계](../../run_workbench_ui.sh#L5) · [제작 UI](../../real2sim_builder/src/real2sim_builder/ui_reconstruction.py) |
| `diagnostics`, `.review`, `review_bundles` | 조사 시점에 diagnostics 아래에는 개별 진단 디렉터리 94개가 있었고 뒤 두 디렉터리는 비어 있었다. 이들은 실행 Recipe의 공통 필수 입력으로 선언되어 있지 않다. 개별 진단 결과의 생성자는 해당 작업별로 다르며, 디렉터리 존재만으로 실물 검증이나 현재 사용 여부를 판단할 수 없다. [단계 입력 선언](../../robot_learning_workbench/src/robot_learning_workbench/recipe.py#L134) · [일반 데이터 탐색 범위](../../robot_learning_workbench/src/robot_learning_workbench/data/curation.py#L17) |
