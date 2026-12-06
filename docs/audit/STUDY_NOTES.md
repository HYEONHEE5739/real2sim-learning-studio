# Codebase Audit 구현 학습 노트

## P0-01 · SO-101 실물 Teleoperation 시작과 추종 한계

### 1. 구현 상세

**관측과 구동의 경계.** Scene Prepare의 `HardwareSession`과 Real/Sim의 `RealSimSession`은 같은 `Teleoperation`을 호출한다. 연결된 상태에서도 실측 관절과 영상을 먼저 읽을 수 있다. UI가 보낸 `teleop_start`에 고유한 명령 ID가 있어야 `Teleoperation.start()`가 모터 명령을 준비한다. 시작을 통과하면 Python의 `threading.Thread`로 실행되는 `TeleoperationLoop` 한 곳이 30 Hz를 목표로 Leader·Follower의 직렬 읽기와 쓰기를 담당한다. UI는 모터 목표값을 직접 보내지 않는다. [Scene Prepare 세션](../../robot_learning_workbench/src/robot_learning_workbench/robot/session.py) · [Real/Sim 세션](../../robot_learning_workbench/src/robot_learning_workbench/robot/real_sim.py) · [제어 루프](../../robot_learning_workbench/src/robot_learning_workbench/robot/teleop_loop.py)

**원시 엔코더에서 모델 각도까지.** LeRobot 0.4.1의 SO-101 SDK에서 `Present_Position`과 `Goal_Position`은 `normalize=False`로 읽으면 이미 호밍이 반영된 정수 카운트다. SDK의 정규화 좌표는 팔 5축은 보정 기준 상대 도(deg), 그리퍼는 0~100%다. Precision은 축별 부호·기울기·오프셋으로 이를 모델 관절 라디안으로 변환한다. 모델 순서는 `shoulder_pan → shoulder_lift → elbow_flex → wrist_flex → wrist_roll → gripper`다. 이 관절 라디안은 Servo Precision 매핑 결과이며, Scene 동기화의 P2 실물→Sim 변환은 별도의 Sim 입력 경계에서 적용된다. [Precision 매핑](../../robot_learning_workbench/src/robot_learning_workbench/robot/calibration.py) · [SDK 장치 경계](../../robot_learning_workbench/src/robot_learning_workbench/robot/devices.py)

**시작과 첫 목표.** 시작 버튼을 받으면 Leader와 Follower 모두 6축이 `REVIEWED_MANUAL` 또는 `VALIDATED_MANUAL`인지 확인한다. 각 축의 URDF와 보정된 모터 범위 안에서 모호하지 않은 정수 목표 구간도 확인한다. Follower 측정값과 실제로 인코딩 가능한 Leader 목표의 차이가 한 축이라도 **0.35 rad(약 20.1°)**를 넘으면 시작을 거부한다. 토크가 꺼져 있던 축은 최신 Follower `Present_Position`을 홀드 목표로 먼저 쓰고 읽어 확인한다. 이미 켜져 있던 축은 기존 목표가 허용 범위와 추종 한계를 만족할 때 보존한다. 토크 인가 직전에 위치·모드·토크 상태를 다시 확인한다. [공용 명령 범위 검증](../../robot_learning_workbench/src/robot_learning_workbench/robot/configuration.py) · [Teleop 시작](../../robot_learning_workbench/src/robot_learning_workbench/robot/supervised.py)

**추종과 기록.** NumPy로 각 축의 두 허용 구간을 계산한다. 하나는 Follower 측정 각도에서 **±0.05 rad**, 다른 하나는 직전 SDK 목표 각도에서 **±0.05 rad**다. 두 구간과 URDF·모터 범위의 교집합 안에서 기존 `encode_model_target()`이 정수 엔코더 목표를 선택한다. 보낼 수 있는 카운트가 없으면 그 틱의 신규 명령을 차단한다. `commands/requested_joint_rad`는 Leader 요청, `commands/applied_joint_rad`는 인코딩된 Follower 목표, `obs/policy/joint_pos`는 Follower 실측값을 그대로 구분한다. 스텝 제한은 기존 포화 필드에도 반영된다. [목표 인코딩](../../robot_learning_workbench/src/robot_learning_workbench/robot/control.py) · [Native 제어 기록](../../robot_learning_workbench/src/robot_learning_workbench/robot/telemetry.py)

### 2. 무슨 문제가 있었나

| 이슈 | 독립 판정 | 오프라인 재현과 원인 |
| --- | --- | --- |
| `BUG-001` | **ACCEPTED** | 손목 롤의 URDF 범위가 ±160°인 픽스처에서 첫 보정점이 −30°이면, +161° 입력은 그 점에서 +191° 떨어진다. 예전 폴백은 반 바퀴를 넘는 입력을 접어 약 −169°로 반환했고 다음 제한 단계가 반대편 하한으로 포화시킬 수 있었다. |
| `BUG-002` | **ACCEPTED** | 모의 Leader를 약 0.60 rad 떨어뜨려도 시작할 수 있었다. 예전에는 토크가 꺼진 Follower에 Leader 목표를 먼저 써서 토크가 켜질 때 차이 전체가 위치 제어기에 들어갔다. 시작한 뒤 약 0.45 rad 급변도 별도의 스텝 제한 없이 인코딩됐다. |
| `BUG-007` | **ACCEPTED** | Leader나 Follower 한쪽에 5축만 등록하거나 한 축을 `CALIBRATED_MANUAL`로 두어도 시작 단계에서 검토 상태를 확인하지 않았다. 누락 축은 관측에 필요한 레거시 매핑으로 계산되므로, 같은 값이 실물 구동 목표로 이어질 수 있었다. |

### 3. 설계 의도와 트레이드오프

- **각도 복원.** URDF 양 끝을 원시 카운트로 역변환한 뒤 그 중간점을 기준으로 범위 밖 값을 복원한다. 이렇게 하면 첫 보정점을 어느 쪽에서 찍었는지에 따라 반대 극한으로 넘어가지 않는다. 기존 `unwrap()`의 반 바퀴 근방 2카운트 차단을 재사용한다. 한 시점의 주기적 엔코더 값만으로 실제 다회전과 모호한 경계의 방향을 판별할 수 없다. 모델 밖 실측 각도는 관측값으로 유지하며, 보낼 수 있는 목표는 별도 한계 검사를 거친다.
- **초기 홀드와 추종.** 0.35 rad는 시작 전 크게 어긋난 자세를 작업자가 먼저 맞추도록 하는 이 작업의 기본값이다. 그 안에서도 최신 실측점으로 토크를 켜고 0.05 rad씩만 목표를 움직인다. 직전 목표만 제한하면 정지한 Follower를 두고 여러 틱에 걸쳐 목표가 계속 앞서갈 수 있고, 실측점만 제한하면 방향을 바꿀 때 두 연속 목표가 크게 뛸 수 있다. 두 조건을 함께 적용하면 추종 지연이나 외력으로 교집합이 사라졌을 때 재시작이 필요하다. 이 수치는 명령 차이 제한이며, 실제 모터 속도·충돌 여유의 계측값은 아니다.
- **모터 경계에서 검증.** 코드상 라디안을 자른 다음 SDK에 그대로 넘기면 카운트 반올림으로 한계를 넘어갈 수 있다. 기존 URDF·모터 교집합 계산에 두 스텝 구간을 함께 넘겨 허용되는 카운트만 보내도록 했다. 검토 상태 게이트는 두 UI가 공유하는 시작 경로에 배치해서 부분 프로필을 이용한 관측·보정 작업은 계속할 수 있다.

### 4. 변경 전과 후의 흐름

| 시점 | 변경 전 | 변경 후 |
| --- | --- | --- |
| 범위 밖 엔코더 입력 | 원시 카운트 → 첫 보정점 기준 unwrap → 반대편으로 접힐 수 있음 | 원시 카운트 → URDF 중간점 기준 unwrap → 같은 쪽 초과 각도 유지 또는 모호한 입력 차단 |
| 모터 명령 시작 | `teleop_start` → Leader 목표를 Follower Goal에 기록 → 토크 인가 | `teleop_start` → 양쪽 6축 검토·초기 편차 확인 → 새로 켤 축을 최신 Follower 위치에 고정 → 읽기 확인·위치 재확인 → 토크 인가 |
| 한 틱 추종 | Leader 좌표 → 모델 라디안 → URDF·모터 한계 → SDK 전송 | Leader 좌표 → 모델 라디안 → URDF·모터·현재 실측·직전 목표 교집합 → 정수 카운트 인코딩 → 신선도와 취소 상태 확인 → SDK 전송 |

### 5. 핵심 개념

- **Angle Unwrap** — 한 바퀴마다 반복되는 카운트를 연속된 각도 구간에 옮기는 계산이다. 여기서는 손목이 끝 각도를 살짝 지났을 때 어느 쪽 끝인지 복원한다.
- **Hold-on-enable** — 서보 토크를 켜기 전에 현재 자세를 목표로 설정하는 방식이다. 토크 인가 순간에 이전 목표나 멀리 있는 Leader 목표를 향해 움직이는 위험을 줄인다.
- **Slew-rate Limiter** — 새 명령을 한 번에 얼마나 바꿀 수 있는지 제한한다. 프로젝트에서는 매 틱의 목표를 실측 위치와 직전 목표에서 각각 0.05 rad 이내로 제한한다.
- **Encoder Quantization** — 라디안 목표를 서보가 사용할 정수 카운트로 바꾸면 값이 작은 계단 단위로 반올림된다. 교집합 안의 카운트로만 보내야 최종 SDK 목표도 한계를 지킨다.

### 6. 면접 예상 질문과 30초 답변

**Q. 손목을 +161°로 돌렸는데 왜 시뮬레이터와 로봇에 반대쪽 값이 들어갈 수 있었나요?**

“엔코더는 한 바퀴마다 같은 값이 반복되어 어떤 구간으로 펼칠지 기준점이 필요합니다. 첫 보정점이 −30°일 때 +161°는 그 기준에서 반 바퀴 이상 떨어져 있어 기존 방식이 −169° 쪽으로 접었습니다. URDF 가동 범위의 중간점을 기준으로 바꾸고 반 바퀴 근처는 거부했습니다. 양방향 입력을 회귀 테스트해서 작은 초과가 반대 방향 명령으로 바뀌지 않는 것을 검증했습니다.”

**Q. Leader와 Follower 자세가 다른 상태에서 Teleop을 시작하면 어떤 순서로 제어하나요?**

“시작 요청을 받으면 양쪽 6축 Precision 검토 상태와 현재 자세 차이를 확인합니다. 자세 차이가 크면 시작을 거부합니다. 허용 범위에서는 새로 토크를 켜는 축의 현재 엔코더 값을 홀드 목표로 쓰고 읽어 확인합니다. 추종 중에는 현재 실측과 직전 SDK 목표에서 각각 0.05 rad 이내인 명령만 양자화해서 보냅니다. 모의 장치에서 시작 시 점프와 급반전 제한을 확인했습니다.”

**검증 범위.** 모의 장치와 저장된 픽스처에서 신규·갱신 회귀 14건을 통과했다. 집중 테스트 전체에서는 75건 통과와 기존 실패 3건을 확인했다. Fake Native 기록 2건은 격리된 `/dev`가 저장된 포트 별칭을 숨겨 연결 정체성 검사에 실패했다. Real/Sim 통합 1건은 Native Pose의 0스텝을 물리 실행 실패로 간주하는 단언에서 실패했다. 세 건 모두 수정 전 `47d9a52`에서 같은 지점에 실패했다. 실물 포트와 실물 로봇은 사용하지 않았다.
