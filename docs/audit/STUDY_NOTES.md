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

## P0-02 · 실물 제어 정지와 정책 추종

### 1. 구현 상세

**소프트웨어 정지와 서보 정지.** Scene Prepare와 Real/Sim은 공용 `TeleoperationLoop`의 제어 스레드를 사용한다. 정지 요청은 Python `threading.Event`로 전달된다. 활성 스레드가 직렬 포트를 가진 동안 UI 작업자가 같은 포트에 별도로 쓰지 않도록 한다. Real Eval에서는 `live.py`의 명령 폴링과 `guard()`가 취소·타임아웃을 확인한다. 두 경로 모두 Follower의 명령 권한을 닫고, 감독 제어 이력이 있는 연결에서만 공용 정지 처리를 실행한다. [Teleop 스레드](../../robot_learning_workbench/src/robot_learning_workbench/robot/teleop_loop.py) · [Real Eval](../../robot_learning_workbench/src/robot_learning_workbench/robot/live.py)

**홀드와 토크 소유.** LeRobot 0.4.1의 SO-101 Follower가 위치 모드인지 확인하고, 토크가 켜진 축의 최신 `Present_Position` 정수 카운트를 읽는다. `normalize=False`로 동일한 카운트를 `Goal_Position`에 한 번 쓰고 읽어서 확인한다. 정상 정지에서는 토크를 유지해 중력 방향으로 팔이 자유롭게 떨어지지 않도록 한다. 연결 종료 시에는 해당 세션이 끄기 상태에서 켜려고 한 축만 선택해서 `Torque_Enable=0`을 쓰고 확인한다. 소유권은 쓰기 전에 잡는다. 서보가 명령을 받은 직후 응답이 유실되면 SDK의 예외만으로 토크 상태를 알 수 없기 때문이다. 관측 연결, 이미 켜져 있던 축의 토크, Precision 캘리브레이션의 명시적 해제 경로는 각각 기존 권한을 유지한다. [장치 수명 및 Stop](../../robot_learning_workbench/src/robot_learning_workbench/robot/devices.py) · [감독 제어](../../robot_learning_workbench/src/robot_learning_workbench/robot/supervised.py)

**실패와 결과 기록.** 홀드 쓰기나 확인에 실패하면 세션 소유 축의 해제를 시도한다. 켜져 있던 축의 정지를 확인할 수 없으면 결과는 `unknown`이고, 해당 연결에서 다시 구동 승인할 수 없다. 이 상태에서 명시적 정지 완료 ACK를 내보내지 않는다. Real Eval의 `hardware-report.json`은 기존 키 `torque_commands`에 활성화 쓰기를 시도한 **축 수**를 기록한다. 6축 인가 패킷의 응답이 유실되어도 6으로 남는다. `arm_commands`는 별도의 정책 목표 전송 횟수다. 정지 결과에는 홀드를 확인한 축, 해제를 확인한 축, 오류가 기록된다. [Real Eval 결과](../../robot_learning_workbench/src/robot_learning_workbench/robot/live.py) · [Scene Prepare 세션](../../robot_learning_workbench/src/robot_learning_workbench/robot/session.py) · [Real/Sim 세션](../../robot_learning_workbench/src/robot_learning_workbench/robot/real_sim.py)

**정책 추종.** Follower가 읽은 모델 라디안은 P2 정변환을 거쳐 정책 입력에 들어가고, 정책 출력은 P2 역변환 이후 `PolicyActuation`에 들어온다. 이 단계의 관절 벡터는 `shoulder_pan → shoulder_lift → elbow_flex → wrist_flex → wrist_roll → gripper` 순서의 **실물 모델 라디안**이다. 첫 목표는 실측 자세를 홀드하며 이후 0.25초 동안 목표 변화 예산을 점진적으로 늘린다. 직전에 보낸 정수 목표를 라디안으로 해석한 값에서 틱별 이동량을 제한한다. 별도로 Follower 실측에서 ±0.15 rad 이내로 목표를 제한하고, 이미 이전 목표가 0.15 rad를 초과해 앞서 있으면 정지한다. 교집합과 모터 범위를 지키도록 기존 Precision 인코더의 반 카운트 여유와 마지막 수치 검사를 쓴다. [정책 제어](../../robot_learning_workbench/src/robot_learning_workbench/robot/supervised.py) · [P2 입출력과 실행](../../robot_learning_workbench/src/robot_learning_workbench/robot/live.py)

### 2. 무슨 문제가 있었나

| 이슈 | 독립 판정 | 오프라인 재현과 원인 |
| --- | --- | --- |
| `BUG-003` | **ACCEPTED** | 취소와 예외 경로가 Python 쪽 플래그를 끈 뒤 서보의 마지막 목표를 남겼다. 토크 인가 자체가 성공하고 응답만 유실된 모의 장치에서도, Follower가 조금 움직인 후 이전 목표가 남고 Real Eval의 토크 카운터가 0이었다. 읽기 전용 SDK 연결은 일괄 토크 해제를 하지 않으므로 실제 인가한 축을 따로 추적해야 한다. |
| `BUG-008` | **ACCEPTED** | 기존 정책은 직전 목표와 실측값 양쪽에서 동일한 스텝을 요구했다. 속도 설정 0.5 rad/s와 기준 30 Hz에서는 정상 스텝도 약 0.0167 rad라서 0.04 rad 지연이면 간격이 두 허용 스텝의 합인 0.0333 rad보다 커진다. 램프 초반엔 허용 폭이 더 작아 이전 목표가 정상 상태여도 보내기 전에 공집합 오류가 났다. |

### 3. 설계 의도와 트레이드오프

- **소프트웨어 정지의 물리적 의미.** 시리얼 응답이 돌아오는 동안 현재 위치를 기준으로 홀드를 확인하면, 마지막 목표를 향한 지속 구동을 멈출 수 있다. 무조건 모든 축을 끄는 방식은 팔이 처지거나 다른 작업에서 이미 인가한 토크를 끌 수 있다. 홀드 확인이 불가능할 때만 세션 소유 축을 해제하며, 물리적인 정지나 통신 두절 상태까지 소프트웨어가 보장할 수 있는 범위는 아니다. 정지 결과가 `unknown`이면 안전이 확인된 것으로 기록하지 않는다.
- **추종 가능한 속도와 위험 감시.** 속도 제한은 두 명령 사이의 변화량을 제한하고, 추종 오차 제한은 모터가 실제로 따라오는지 감시한다. 두 조건을 분리하면 작은 램프 스텝에서도 정상 지연을 허용하고, 0.15 rad 상한을 넘어선 축은 계속 밀어붙이지 않는다. 상한은 이번 작업에서 택한 소프트웨어 기본값이다. 0.04 rad는 시험에서 주입한 처짐이며 실물 하중 계측값은 아니다.
- **엔코더 해상도.** 램프의 한 틱 예산이 엔코더 한 카운트보다 작으면 해당 축은 같은 카운트를 유지할 수 있다. 예산이 커지면 정수 목표를 전진시킨다. 이렇게 하면 양자화로 인해 허용 변화량을 넘어가는 한 카운트가 전송되는 일을 피할 수 있다. 소프트웨어가 제한하는 것은 인코딩된 목표의 증분이며 모터의 순간 실제 속도는 별도로 측정해야 한다.

### 4. 변경 전과 후의 흐름

| 시점 | 변경 전 | 변경 후 |
| --- | --- | --- |
| 토크 인가 중 응답 유실 | 토크 쓰기 → SDK 예외 → 이전 목표 유지, 인가 정보 미기록 | 인가 대상과 시도 횟수 기록 → 토크 쓰기 → 응답 유실 → 실측 홀드 확인 → 연결 종료 시 소유 축 해제 |
| 중단·취소·통신 오류 | 전송 루프 정지 → 서보에 마지막 목표 잔류 | 전송 권한 종료 → 최신 실측으로 홀드 → 확인 실패 시 소유 축만 해제 → ACK와 보고서에 확인 수준 반영 |
| 정책 목표 전송 | 실측 ±스텝 ∩ 직전 목표 ±스텝 → 정상 지연에서도 공집합 | 직전 인코딩 목표 ±램프 스텝 ∩ 실측 ±0.15 rad ∩ 관절·모터 한계 → 정수 목표 검증 → SDK 전송 |

### 5. 핵심 개념

- **Active Hold** — 멈추는 순간의 실측 위치를 새 목표로 지정해 서보가 그 자세를 유지하도록 하는 방식이다. 위치 제어기가 이전 목표를 계속 추종하던 문제를 해결한다.
- **Command Acknowledgement Loss** — 모터에 쓰기가 적용됐어도 응답이 사라질 수 있는 상황이다. 이 프로젝트에서는 쓰기 전에 제어 상태를 기록해 예외 경로에서도 홀드와 해제를 수행한다.
- **Torque Ownership** — 어느 세션이 어떤 축을 켰는지 추적하는 개념이다. 종료 처리에서 해제할 권한이 있는 축을 식별한다.
- **Tracking Error** — 명령 각도와 실측 각도의 차이다. 이 프로젝트에서는 목표 변화량 제한과 별도로 검사해 과도한 지연이나 걸림에 대응한다.

### 6. 면접 예상 질문과 30초 답변

**Q. UI에서 정지를 눌렀는데 로봇이 계속 움직일 수 있는 이유는 무엇인가요?**

“서보는 새 명령이 끊겨도 내부에 저장된 마지막 위치 목표를 계속 따라갑니다. 그래서 취소나 통신 오류 시 최신 엔코더 위치를 읽어서 목표 레지스터에 한 번 쓰고 읽어 확인했습니다. 토크는 쓰기 전에 축 단위로 소유권을 기록해서, 켜지는 순간 응답이 유실돼도 종료 때 정리할 수 있게 했습니다. 확인에 실패하면 정지 성공을 보고하지 않습니다.”

**Q. 위치가 조금 늦게 따라오는 로봇을 어떻게 안전하게 제어했나요?**

“이전 명령과 실측값에 똑같은 작은 스텝을 적용하면, 0.04 rad 정도의 추종 지연에도 가능한 목표가 없어질 수 있습니다. 속도는 직전 전송값 기준으로 제한하고, 실측과의 차이는 별도의 0.15 rad 감시 한계로 분리했습니다. 남은 범위 안에서만 정수 엔코더 목표를 보내도록 해서, 작은 지연에는 추종을 이어가고 큰 지연에는 실제로 정지시켰습니다.”

**검증 범위.** 지정 3개 파일 70건 및 관련 세션·Real Eval 집중 테스트 총 98건을 통과했다. 신규 회귀 8건은 정지, 인가·홀드 응답 유실, 소유 축 해제, 서브카운트 램프·방향 전환, 과도한 추종 오류를 모의 장치로 검증했다. 실물 시리얼 포트를 열거나 실제 정지 거리·부하를 측정하지 않았다.

## P0-03 · Real Eval 제어 주기, 카메라 입력과 작업자 정리

### 1. 구현 상세

**30 Hz 주기와 실제 전송의 경계.** `live.run()`은 `time.monotonic()`으로 틱 시작을 기록한다. 카메라 선택, P2 정변환, 정책 추론, P2 역변환, 최신 Follower 피드백과 명령 인코딩, 기록까지 수행하고 목표 주기인 **33.33 ms에서 이미 사용한 시간을 뺀 만큼** 대기한다. 준비 시간이 달라질 때 연속 전송이 가까워지지 않도록, 실제 Goal 직전의 검사에도 직전 전송 시작 시각과 동일한 최소 간격을 적용한다. 대기는 최대 3 ms 단위로 나눠 취소와 실행 시간 한도를 계속 확인한다. 전송 전에는 관절·카메라 신선도를 검사하며, 이미 전송이 끝났으면 새 취소와 세션 데드라인을 확인하고 해당 틱의 전송 기록을 남긴다. [제어 루프](../../robot_learning_workbench/src/robot_learning_workbench/robot/live.py)

**카메라 소유권과 시각.** `CameraReader`는 LeRobot 0.4.1의 OpenCV 카메라를 Python `threading.Thread`에서 동기 `read()`로 읽고, 각 RGB에 호스트 단조시간 기준 수신 시작·종료 시각(ns)을 붙인다. 닫을 때 호출자는 `threading.Event`로 종료를 요청하고 최대 1.5초 동안 스레드를 기다린다. 이미 시작한 읽기 스레드는 마지막 `read()`가 반환한 다음 자기 `finally`에서 `disconnect()`하며, 미시작 실패만 호출자 쪽에서 정리한다. 대기 한도를 넘으면 카메라 종료가 확인되지 않았음을 오류로 알리고 나머지 장치 정리를 이어갈 수 있다. [카메라 소유와 종료](../../robot_learning_workbench/src/robot_learning_workbench/robot/devices.py)

**정책 입력 좌표계.** 라이브 그리퍼 정책은 Follower 측정 시각에 가장 가까운 Side·Wrist 프레임을 선택한다. 카메라와 q의 수신 종료 시각 차이는 **±100 ms**, 현재 단조시계에서 프레임 나이는 **0~200 ms** 이내여야 한다. 오프라인은 저장 당시의 카메라·q 타임스탬프를 짝지어 ±100 ms 조건을 확인한다. 저장된 단조시계와 현재 시계는 실행마다 기준이 바뀔 수 있고, 오프라인 입력은 과거 기록이므로 현재 시각 기준 나이 검사를 적용하지 않는다. 두 경로 모두 패키지가 고정한 `raw_K`, 왜곡 계수, `newCameraMatrix`로 OpenCV `remap`을 적용한 **정책용 RGB**를 만든다. 기존 640×480 라이브 영상, 기록에 남기는 원본 RGB, SO-101 6축 순서·모델 라디안·P2 수치는 그대로 사용한다. 입력 검증 오류는 라이브 그리퍼 보고서에 남으며 승인과 전송 전 경계를 통과하지 못한다. [라이브 그리퍼 정책](../../robot_learning_workbench/src/robot_learning_workbench/robot/live.py) · [오프라인 정책](../../robot_learning_workbench/src/robot_learning_workbench/robot/offline.py) · [렌즈 보정](../../real2sim_builder/src/real2sim_builder/cameras.py)

**추론과 녹화 종료.** 실물 실행 경로는 `ThreadPoolExecutor(max_workers=1)`을 실행당 한 번 만든다. 동시 진행 중인 추론은 한 건이며, 제어 스레드는 Future의 완료를 기다리는 중에도 취소·타임아웃을 확인한다. 추론 스레드는 정책 입력과 결과만 다루고 서보 명령 권한은 제어 스레드가 가진다. 종료하면 정지와 장치 정리를 먼저 수행하고, 미발행 `RealEvaluationRecording`의 영상 작성기·임시 디렉터리를 닫는다. 그다음 진행 중이던 추론이 반환하기를 기다려 작업자를 종료하고 정책 큐를 리셋한다. 이미 발행된 기록은 기존 `save_real_evaluation()` 경로에서 정리한다. [실행 수명](../../robot_learning_workbench/src/robot_learning_workbench/robot/live.py) · [Native 녹화](../../robot_learning_workbench/src/robot_learning_workbench/data/real_evaluation.py)

### 2. 무슨 문제가 있었나

| 이슈 | 독립 판정 | 원인과 재현 |
| --- | --- | --- |
| `BUG-009` | **ACCEPTED** | 실행 틱이 끝나고 33.33 ms를 더 쉬었다. 15 ms 모의 추론에서 명령 간격 중앙값은 수정 전 52.13 ms였다. 별도 시험에서 첫 Goal 전송 직후에만 카메라 나이를 201 ms 늘리자 이미 보낸 명령에 대해 관측 만료 오류가 발생했다. |
| `BUG-010` | **ACCEPTED** | 카메라 스레드가 0.5초 안에 끝나지 않아도 호출자가 `disconnect()`했다. 블로킹 `read()` 중에 해제가 호출되는 것을 카메라 대역으로 재현했다. OpenCV에서는 같은 네이티브 핸들의 읽기와 해제가 겹칠 수 있다. |
| `BUG-013` | **ACCEPTED** | 라이브 그리퍼와 오프라인 정책이 왜곡된 RGB를 그대로 받았다. 라이브에서는 q와 카메라가 서로 가깝더라도 둘 다 205 ms 지난 프레임이 정책 입력에 들어갔다. 오프라인에서는 q에서 201 ms 떨어진 저장 이미지도 입력으로 사용됐다. |
| `BUG-014` | **ACCEPTED** | 프레임마다 별도의 데몬 스레드를 만들었고, 취소 후 함수가 먼저 반환할 수 있었다. 활성 영상이 있는 상태에서 `KeyboardInterrupt`를 일으키면 기존 `except Exception`을 건너뛰는 동안 녹화가 닫히지 않았다. |

### 3. 설계 의도와 트레이드오프

- **주기와 허용 간격을 각각 확인한다.** 틱 기준 스케줄은 불필요한 대기를 없애고, 실제 전송 기준 하한은 다음 명령이 몰리는 것을 막는다. 처리가 33.33 ms보다 느린 틱은 건너뛴 시간을 보충하는 연속 전송 없이 늦어진다. 30 Hz는 스케줄 목표이며, 실물 USB·GPU 지연에 따른 실시간 운용 주기는 별도 측정 대상이다.
- **카메라 읽기와 해제의 책임을 한곳에 둔다.** 호출자가 제한 시간에 맞추려고 C++ 캡처 핸들을 강제로 닫으면 같은 핸들을 읽는 스레드를 위험하게 만든다. 종료 요청 후 읽기가 반환해야 해제를 수행할 수 있으며, 읽기가 영구적으로 막히면 닫힘 상태는 미확인으로 남는다.
- **추론 중단과 구동 중단을 분리한다.** 실행 중인 네이티브 연산을 Python 스레드에서 강제로 끊을 수 없다. 취소 시 새 구동이 불가능하도록 장치와 기록을 먼저 정리하고, 진행 중인 추론은 반환할 때까지 합류한다. 이 경우 최종 워커 종료가 늦어질 수 있다. 검증은 취소 명령, 타임아웃, Python 스택을 되감는 `KeyboardInterrupt`를 포함하며 OS 강제 종료의 정리까지 보장하지 않는다.

### 4. 변경 전과 후의 흐름

| 시점 | 변경 전 | 변경 후 |
| --- | --- | --- |
| 정책 한 틱 | 관측 → 추론 → 전송 → 관측 나이 재검사 → 33.33 ms 추가 대기 | 틱 시작 → 관측·추론 → 신선도와 최소 전송 간격 확인 → 전송 → 세션 취소·데드라인 확인 → 남은 틱 시간 대기 |
| 카메라 닫기 | 종료 요청 → 짧은 join → 읽기 완료와 관계없이 해제 | 종료 요청 → 읽기 반환 → 읽기 작업자가 네이티브 핸들 해제 → 호출자가 결과 확인 |
| 그리퍼·오프라인 정책 입력 | 저장된 또는 최신 RGB → 정책 | 관절 시각에 맞춘 Side/Wrist → 패키지 격자로 왜곡 보정 → 정책. 원본 RGB는 기록에 유지 |
| Real Eval 취소·예외 | 프레임별 스레드 생성 → 실행 종료 후 추론이 남을 수 있음 | 단일 추론 작업자 재사용 → 구동 정지·장치 및 녹화 정리 → 추론 작업자 합류 → 정책 리셋 |

### 5. 핵심 개념

- **Monotonic Clock** — 시스템 날짜나 시각 조정에 흔들리지 않는 경과 시간 기준이다. 여기서는 제어 주기, 프레임 신선도, q–카메라 시차를 계산한다.
- **Rectification** — 렌즈 왜곡을 보정해 이미지 좌표를 정의된 핀홀 카메라 격자로 옮기는 작업이다. 동일한 `newCameraMatrix`로 시뮬레이션 영상과 실물 정책 입력의 픽셀 좌표를 맞춘다.
- **Single Owner** — 한 리소스의 읽기와 해제를 한 작업자에게 맡기는 구조다. 카메라 핸들의 동시 읽기·해제를 막는다.
- **Cooperative Cancellation** — 취소 신호를 확인한 제어 루프가 새 전송을 금지하고 자원을 정리하는 방식이다. 이미 진행 중인 추론의 결과는 폐기하며, 작업자 합류를 통해 뒤이은 정책 리셋과 경합하지 않게 한다.

### 6. 면접 예상 질문과 30초 답변

**Q. 30 Hz로 설정한 제어 루프가 약 19 Hz로 동작한 이유는 무엇이었나요?**

“기존 루프는 추론과 전송을 다 마친 후에도 33 ms를 통째로 기다렸습니다. 그래서 15 ms 모의 추론에서 명령 간격이 약 52 ms였습니다. 루프 시작을 기준으로 남은 시간만 기다리게 바꾸고, 실제 전송 사이에도 최소 간격을 적용했습니다. 같은 모의 조건에서 중앙값이 약 33.4 ms가 됐습니다.”

**Q. 추론이 느려 취소할 때 로봇과 녹화 파일을 어떻게 정리하나요?**

“제어 스레드가 별도로 취소를 확인하고 구동 권한을 닫습니다. 추론 작업자는 모터 전송을 할 수 없어서, 먼저 로봇과 영상 리소스를 정리할 수 있습니다. 실행 중인 추론이 반환하면 작업자를 합류시킨 뒤 정책 상태를 리셋합니다. 카메라의 경우 읽는 스레드가 직접 해제하도록 해서 OpenCV 핸들의 읽기·해제 경합도 막았습니다.”

**검증 범위.** 15 ms 모의 추론에서 8개 Goal을 전송했고, 7개 명령 간격의 중앙값은 **52.13 ms → 33.39 ms**였다. 응답 유실이나 추론 지연, 카메라 읽기 블로킹과 `KeyboardInterrupt`는 오프라인 대역에서 재현했다. 실물 장치의 포트와 카메라는 사용하지 않았다.

## P0-04 · 관절 보정 출처, 장치 식별과 ROS 2 재생

### 1. 구현 상세

**Scene에 묶인 보정 프로필을 먼저 사용한다.** Workbench와 MuJoCo System ID가 `pipeline_profile()`로 보정 파일을 찾는다. 선택 순서는 실행 패키지에 포함된 SHA-256 고정 `effective_calibration.json` → 명시적으로 선택한 `capture.yaml`의 폴더 → 선택한 장치 JSON의 폴더 → 기존 `devices/so-101-device/` 기본값이다. 패키지에 기록이 있으면 파일 바이트를 매니페스트 해시와 대조한다. 해시가 일치하지 않으면 실행 준비가 차단된다. System ID는 같은 규칙으로 해석한 프로필에 단위 스케일과 처짐 계수 0이 포함됐는지도 확인한다. [프로필 해석과 역변환](../../robot_learning_workbench/src/robot_learning_workbench/robot/effective_profile.py) · [System ID 로드](../../adapters/system_id/mujoco_replay.py)

**역변환의 물리 범위와 좌표 단위.** 입력과 출력은 `shoulder_pan`, `shoulder_lift`, `elbow_flex`, `wrist_flex`, `wrist_roll`, `gripper` 순서의 모델 라디안이다. 정변환은 팔 5축에 스케일, 오프셋, 중력 토크 비례 보정을 적용한다. 그리퍼에는 별도의 보정 계수를 적용하지 않는다. P2처럼 처짐이 0이면 NumPy로 축별 역변환을 한 번 계산하고 URDF와 명령 리미트가 겹치는 범위로 클램프한다. 처짐이 있는 프로필은 전용 MuJoCo `MjData`로 토크를 계산하고, 최대 10회의 제한 범위 고정점 반복 뒤에도 오차가 크면 SciPy의 유한차분 기반 Powell hybrid 풀이를 사용한다. 리미트에서 바깥을 향하는 오차는 포화로 처리하고, 그 밖의 남은 잔차가 `1e-6 rad` 이내일 때만 결과를 반환한다. [관절 보정 구현](../../robot_learning_workbench/src/robot_learning_workbench/robot/effective_profile.py)

**장치의 신원과 연결 경로.** 저장된 Scene의 Precision 매핑과 사용자가 선택한 Precision 기록 사이에서 `port`만 휘발성 경로로 취급한다. 장치 ID, 역할, 모터 식별, 보정 파일 SHA-256과 모델·관절 매핑이 일치해야 한다. 라이브 실행에서는 검증한 현재 포트를 메모리의 장치 객체에 연결하며, 실제 연결에서 USB 신원과 보정 바이트를 확인한다. Leader의 SDK ID는 `so101_leader`처럼 확장자 없이 저장하고, Precision 식별자는 `so101_leader.json`처럼 모터 보정 파일명으로 저장한다. 오프라인 검증에서는 이 두 표현을 맞추고, 명령 인코딩 대역은 LeRobot `MotorsBus`의 정규화 테이블만 초기화한다. 실제 시리얼 포트의 존재는 이 대역의 전제 조건이 아니다. [장치 구성](../../robot_learning_workbench/src/robot_learning_workbench/robot/configuration.py) · [라이브 바인딩](../../robot_learning_workbench/src/robot_learning_workbench/robot/live.py) · [오프라인 인코딩](../../robot_learning_workbench/src/robot_learning_workbench/robot/offline.py)

**ROS 2 재생과 기록 출처.** Native HDF5의 `/obs/policy/joint_pos`는 Real Eval 원본 측정값을 저장한다. `/obs/evaluation/policy_observation_rad`에는 정책에 실제 입력된 모델 각도가 별도로 있다. ROS 2 브리지는 정책 입력 각도가 있는 실물 에피소드에서 같은 6축 값을 `/joint_states`와 순기구학 `/tf`에 쓰고, 원시 측정값은 `q_measured_rad`로 내보낸다. `episode.json`에 `joint_space`와 `joint_source`를 적어 축 값의 출처를 명시한다. 과거 실물 기록에 보정을 적용했다는 정보와 정책 관측이 모두 없으면 `real_model_rad`로 표시한다. 브리지는 Native HDF5에서 재생 프레임과 영상 타임스탬프를 읽으므로 LeRobot 입력은 형식 안내와 함께 종료한다. [ROS 2 브리지](../../adapters/ros2/export_episode.py) · [에피소드 리더](../../robot_learning_workbench/src/robot_learning_workbench/data/review.py)

### 2. 무슨 문제가 있었나

| 이슈 | 독립 판정 | 원인과 재현 |
| --- | --- | --- |
| `BUG-011` | **ACCEPTED** | 별도 장치 폴더에 보정을 저장해도 실행기가 공용 기본 폴더부터 읽었다. 두 폴더에 프로필을 둔 픽스처에서 선택한 장치가 무시되는 것을 확인했다. |
| `BUG-012` | **ACCEPTED** | System ID는 현재 장치 파일을 직접 읽었다. 패키지에 `0.04 rad`, 장치에 `0.09 rad` 오프셋을 둔 재생에서 같은 Scene의 해석 결과가 달랐다. |
| `BUG-034` | **ACCEPTED** | LeRobot 에피소드에는 HDF5 `group` 멤버가 생성되지 않아 형식 안내보다 먼저 `AttributeError`가 났다. Real Eval 재생의 검증 포즈에서는 원시 Shoulder Lift `0.03 rad` 대신 보정 관측 `0.0963 rad`를 써야 정책 좌표의 `/tf`가 나왔다. |
| `BUG-039` | **ACCEPTED** | 합성 중력 결합 모델에서 허용된 `0.5 rad/N·m` 계수를 주자 10회 고정점 반복으로 수렴하지 못했다. 현재 처짐 계수 0인 P2와 과거 B-10 10포즈는 별도로 검사했다. |
| `BUG-040` | **ACCEPTED** | 저장 당시와 현재의 `/dev/ttyACM*` 경로가 다르면 같은 모터·모델이라도 매핑이 거절됐다. 오프라인 Leader 검증은 SDK ID와 `.json` 보정 파일명을 그대로 비교해 정상 프로필을 거절했다. |

### 3. 설계 의도와 트레이드오프

- **재현성은 매니페스트가 결정한다.** 패키지의 보정 파일이 망가졌는데 현재 장치의 보정을 대신 적용하면 실행은 계속될 수 있지만 과거 데이터의 의미가 달라진다. 이 경우를 실행 오류로 남기고, 해당 패키지에 스냅샷이 발행된 적이 없을 때만 장치 폴백을 쓴다.
- **흔한 역변환은 빠른 경로에서 처리한다.** P2는 반복이나 중력 계산이 필요 없으므로 직접 계산한다. 처짐 프로필에서 풀이를 바꿔야 할 경우에만 추가 계산을 허용한다. 직전 틱의 값을 다음 풀이의 초기값으로 공유하면 호출 순서가 결과에 영향을 줄 수 있어 각 요청은 동일한 오프셋 역산으로 시작한다. 모든 비선형 입력에서 답이 보장되지는 않으므로 잔차 검사를 유지한다.
- **USB 포트 재열거와 장치 교체를 구분한다.** 경로 하나 때문에 같은 장치를 거절하는 문제는 제거하되, 명령 단계에서 모터 식별·엔코더 보정·관절 구간 검증과 독립된 구동 승인은 계속 필요하다. ROS 재생에서도 원시 관측과 보정된 모델 각도를 각각 보존한다.

### 4. 변경 전과 후의 흐름

| 경로 | 변경 전 | 변경 후 |
| --- | --- | --- |
| 보정 선택 | Workbench 기본 장치 경로, System ID 현재 장치 파일 | 공통 해석기 → 패키지 SHA 검증 → 패키지 미발행 시 선택 장치 폴더 해석 |
| 정책 역변환 | 목표 각도 → 고정점 반복 10회 → 미수렴 오류 | 목표 각도 → 직접 역산 또는 투영 반복 → 필요한 경우 수치 풀이 → 리미트·잔차 검증 |
| 장치 검사 | 과거 tty 이름까지 비교 → 재연결 후 거절 가능 | 휴대 가능한 식별값 비교 → 라이브에 현재 포트 연결 → 실제 장치 확인 |
| ROS 2 재생 | Real 원시 q → `/joint_states`, `/tf` | 기록된 정책 q → `/joint_states`, `/tf` · 기록된 원시 q → 별도 필드 |

### 5. 핵심 개념

- **매니페스트 해시 고정** — 파일명이 같아도 내용이 바뀌면 SHA-256이 달라진다. 선택한 Scene을 다시 실행할 때 당시 관절 보정을 그대로 읽도록 보장한다.
- **장치 식별과 포트 바인딩** — 시리얼 장치가 연결된 경로는 OS 재열거에 따라 바뀔 수 있다. 모터 구성과 보정 파일을 비교한 뒤 현재 경로로 연결해야 같은 장치를 구별할 수 있다.
- **제약이 있는 역문제** — 보정된 시뮬레이션 각도에서 실제 명령을 역산하되 움직일 수 있는 관절 범위 안에서 푼다. 특정 축이 한계에 걸려도 나머지 축의 잔차는 따로 확인한다.
- **순기구학(FK)** — 관절 각도에서 링크와 카메라의 위치·회전을 계산한다. ROS의 `/tf`와 `/joint_states`가 같은 각도를 써야 RViz 재생에서 자세가 일치한다.

### 6. 면접 예상 질문과 30초 답변

**Q. 보정 파일이 갱신되면 예전 실험을 어떻게 재현하나요?**

“Scene을 발행할 때 실행에 사용한 보정 파일과 해시를 패키지에 고정합니다. Workbench와 System ID가 그 파일을 우선 검증해서 읽습니다. 오래된 패키지에 보정 스냅샷이 없을 때는 사용자가 선택한 장치 폴더를 찾습니다. 이 방식으로 같은 Scene이 장치 보정 업데이트 때문에 다른 관절 각도로 재생되는 일을 막았습니다.”

**Q. ROS 2에서 실측 q와 보정된 각도를 왜 둘 다 보존했나요?**

“실측 q는 센서 원본이고, 정책이 보는 관절값은 보정된 모델 좌표입니다. RViz에서 정책 관측에 대응하는 자세를 그리고 싶으면 `/joint_states`와 FK에 같은 정책 관측 각도를 써야 합니다. 원래 측정값도 별도로 남겨 센서 점검과 실험 재현에 쓸 수 있도록 했습니다.”

**검증 범위.** 지정 4개 파일의 38건을 통과했다. 라이브·그리퍼·장치 프로필 관련 추가 테스트는 53건을 통과했다. 기존 테스트 1건은 원래 로컬 Scene과 당시 장치 구성이 필요해 건너뛰었다. 저장된 `auto_005` B-10 결과와 기록 당시의 URDF를 SHA-256으로 확인해 10포즈를 재현한 별도 테스트의 최대 왕복 오차는 `7.31e-7 rad`다. 회귀 8건은 독립 픽스처와 모의 장치에서 확인했다. 실물 포트나 카메라를 사용한 검증은 범위 밖이었다.

## P0-05 · 세션 진행 기록과 수동 어노테이션 동기화

### 1. 구현 상세

**관측과 상태 전환.** `HardwareSession.observe()`는 Follower 관절과 카메라 상태를, `scene_observation.run()`은 Scene Prepare의 카메라·SDK 관측을, `precision.run()`은 선택 관절의 측정값을 발행한다. 이제 반복 관측에만 0부터 증가하는 정수 `tick`을 붙인다. 이 값은 각 세션의 관측 순번이다. 실제 RGB와 실측 q를 짝짓는 `monotonic_ns` 타임스탬프, 6축 모델 라디안, SDK 원본 단위와 보정 샘플은 각각의 기존 계약을 따른다. Scene 관측은 루프가 사용한 시간을 33.33 ms에서 빼고 남은 시간만 대기한다. Precision의 루프 목표는 100 ms다. [Capture 세션](../../robot_learning_workbench/src/robot_learning_workbench/robot/session.py) · [Scene 관측](../../robot_learning_workbench/src/robot_learning_workbench/robot/scene_observation.py) · [Precision](../../robot_learning_workbench/src/robot_learning_workbench/robot/precision.py)

**파일 기반 IPC와 전달 비용.** `run.py`는 JSON 이벤트를 `events.jsonl`에 쓰고 `events.idx`에 바이트 위치를 8바이트 정수로 남긴다. `run.json`은 임시 파일을 기록하고 `os.replace()`로 교체한다. 상태 이벤트 한 건에 로그, 인덱스, 메타데이터 임시 파일, 부모 디렉터리를 포함해 `os.fsync()`가 네 번 호출된다. 워커는 같은 환경과 에피소드의 `tick`이 있는 진행 이벤트만 250 ms 동안 묶으며, 생략한 이벤트에서도 최신 `episode_id`, `env_index`, `tick`과 시도 집계를 메모리에 반영한다. 첫 에피소드 이벤트, 연결·중단·캡처 결과, 보정 명령 결과와 ACK는 즉시 기록한다. 이미지 프리뷰는 기존 mmap PPM 슬롯 경로를 사용한다. [워커 IPC](../../robot_learning_workbench/src/robot_learning_workbench/run.py) · [시도 집계](../../robot_learning_workbench/src/robot_learning_workbench/attempt_progress.py)

**Qt의 수동 스텝과 마커.** 어노테이션 명령의 대상은 `episode_id`와 `env_index`이고 완료 ACK는 `command_id`, `status`, `applied_tick`을 전달한다. `WorkflowPage`는 진행 이벤트에 있는 위치 정보만 환경별로 갱신한다. 스텝을 보낼 때는 명령 ID와 원래 대상 환경·에피소드를 기억하고, 그 명령의 완료 ACK가 도착하면 원래 에피소드의 프레임 번호만 갱신한다. 프리뷰를 다른 환경으로 옮겼거나 에피소드가 이미 바뀌었으면 해당 프리뷰에 다른 에피소드의 번호를 적용하지 않는다. 워커도 완료된 어노테이션 스텝의 환경에 한해 다음 진행 이벤트를 즉시 내보낸다. [Qt Workflow](../../robot_learning_workbench/src/robot_learning_workbench/ui/workflow.py) · [명령 처리](../../robot_learning_workbench/src/robot_learning_workbench/commands.py)

### 2. 무슨 문제가 있었나

| 이슈 | 독립 판정 | 원인과 재현 |
| --- | --- | --- |
| `BUG-015` | **ACCEPTED** | 세 세션의 반복 관측에 `tick`이 빠져 기존 스로틀링 조건을 통과하지 못했다. 모의 Capture에서 250 ms에 걸쳐 관측 9건을 발행하자 수정 전에는 모두 저장됐다. 수정 후 첫 관측과 250 ms 경계의 관측 2건을 저장했고, 연결·종료 이벤트는 모두 남았다. |
| `BUG-016` | **ACCEPTED** | `pause`/`resume`의 집계 이벤트에 표적 필드가 없어 UI가 기억한 위치를 잃었다. 별도 검증에서는 7번 프레임 다음에 스텝 완료 ACK가 8번을 확인했지만, 새 상태 이벤트 전까지 8번을 마킹할 수 없었다. 수정 후 같은 `episode_id`와 `env_index`에 `grasp: 8`이 기록됐다. |

### 3. 설계 의도와 트레이드오프

- **관측 빈도와 기록 빈도를 분리한다.** 카메라·관절을 읽고 명령을 폴링하는 루프는 계속 동작한다. 관측 수치의 화면 갱신과 기록만 이벤트 창에 맞춰 묶인다. 저장 승인과 오류 등 상태 전환에는 `tick`을 붙이지 않아 같은 250 ms 창에서도 즉시 기록된다.
- **ACK와 진행 표시의 역할을 분리한다.** 완료된 스텝 하나의 실제 적용 위치는 ACK로 확인할 수 있다. 그 환경의 다음 상태를 한 번 즉시 기록하면 테이블도 빠르게 따라오고, 멈춘 상태에서 이어지는 반복 이벤트는 다시 250 ms 규칙을 적용받는다.
- **현재 선택과 명령 당시 대상을 구분한다.** 스텝이 끝나기 전에 프리뷰를 전환할 수 있다. 대상 환경과 에피소드까지 대조하면 뒤늦게 도착한 ACK가 다른 에피소드의 마킹을 허용하는 일을 방지할 수 있다. 엔진의 물리 스텝과 마커 수락 기준은 그대로 사용한다.

### 4. 변경 전과 후의 흐름

| 경로 | 변경 전 | 변경 후 |
| --- | --- | --- |
| 관측 발행 | 관측 → `tick` 없는 상태 → 매번 디스크 동기화 | 관측 → 순번이 있는 상태 → 최신 맥락 갱신 → 250 ms 창에 따라 기록 |
| 일시정지와 재생 | ACK → 집계 전용 상태 → UI가 맥락 전체 교체 | ACK → 집계 전용 상태 → 표시 갱신과 함께 기존 프레임 맥락 유지 |
| 수동 스텝 | 물리 스텝 → ACK → 이전 `tick`으로 다음 마킹 판단 | 물리 스텝 → ACK → 명령을 보낸 환경의 `tick` 갱신 → 다음 상태 이벤트 즉시 한 번 기록 |

### 5. 핵심 개념

- **스로틀링** — 연속해서 들어오는 이벤트를 일정 간격으로 기록하는 방법이다. 이 구현은 진행 업데이트에만 250 ms 간격을 적용한다.
- **동기 파일 쓰기** — `fsync()`는 저장장치에 기록이 반영될 때까지 호출이 돌아오기를 기다린다. 반복 이벤트와 상태 전환을 구별하면 연속 관측에서 발생하는 디스크 대기를 줄일 수 있다.
- **명령 완료 ACK** — 요청 수신과 실제 적용 완료를 구분하는 확인 메시지다. `applied_tick`을 보면 스텝이 어디까지 적용됐는지 알 수 있다.
- **환경별 에피소드 맥락** — 같은 프레임 번호도 환경이나 에피소드가 다르면 다른 장면을 가리킨다. UI와 워커는 이 조합을 대조해 명령을 보낸 대상을 식별한다.

### 6. 면접 예상 질문과 30초 답변

**Q. 진행 로그를 줄이면서 정지 반응을 유지한 방법은 무엇인가요?**

“관측과 명령의 성격을 구분했습니다. 반복 관측에는 순번을 부여해 디스크 기록을 250 ms로 묶고, 가장 최근 관측은 계속 메모리에 반영합니다. 명령은 기존대로 매 루프 확인하고 ACK나 중단 상태는 즉시 기록합니다. 모의 Capture에서 관측 9건 중 2건만 이벤트 로그에 남았고 연결·종료 기록은 모두 확인했습니다.”

**Q. 스텝으로 재생한 프레임에 바로 표시할 수 있게 어떻게 고쳤나요?**

“버튼을 누를 때 명령 ID와 환경·에피소드를 기억합니다. 완료 ACK가 오면 확인된 `applied_tick`으로 그 환경의 프레임을 갱신합니다. 중간에 다른 프리뷰로 이동하거나 에피소드가 바뀌어도 해당 프레임이 잘못 열린 상태로 표시되지 않습니다.”

**검증 범위.** 지정 4개 파일 61건과 관련 집중 테스트 20건을 통과했다. 기존 테스트 3건은 수정 전 커밋에서도 실패함을 확인했고, 현재의 Capture 큐·동결 시각 계약과 Real Eval 권한 안내에 맞게 기대값을 갱신했다. 관측 9건 중 2건이 기록되는지는 제어된 시계와 메모리 장치로 재현했다. 실물 제어 주기와 저장장치 지연은 이 수치에 포함되지 않는다.

## P0-06 · Scene 제작 중단, 저장 복구와 산출물 무결성

### 1. 구현 상세

**Agent와 Builder의 경계.** `agent_workspace.py`는 Candidate의 `workspace/work`에서 받은 `submission.json`을 읽어 검증한 뒤 Scene을 저장한다. Studio 중단 명령은 Project의 제어 파일로 들어오고, `Project.checkpoint()`가 이를 소비하면 `InterruptedError`를 발생시킨다. 이 예외는 일반적인 자식 프로세스 실패 복구를 건너뛰고 `STOPPED`로 전달된다. 작업 폴더의 미검증 제출은 보존된다. 사용자가 다시 실행하면 남은 파일의 SHA-256을 확인한 뒤 정상 검증을 거친다. [Agent 흐름](../../real2sim_builder/src/real2sim_builder/agent_workspace.py) · [제어 파일 처리](../../real2sim_builder/src/real2sim_builder/project.py)

**Scene 영수증과 체크포인트.** `draft.json`과 `validated.json`은 각각 준비된 Scene 파일 경로, 파일 SHA-256과 입력 시그니처를 담는다. 초안은 부모 시그니처도 기록한다. Builder는 Scene 스키마, Candidate의 수정 범위, 원본 보존 조건을 확인한 뒤 영수증을 기록하고 Candidate를 교체한다. 교체 전 검증이 일시적으로 중단된 경우에는 앞선 영수증을 유지한다. 검증된 영수증을 쓴 직후 프로세스가 종료됐으면 재개 시 그 Scene을 확인해 교체를 마칠 수 있다. 최종 비교 이미지는 별도 폴더에 모두 복사한 뒤 `fitting/final`을 교체한다. 체크포인트 보존에서 실패하면 발행을 막고 보고서와 Project 양쪽에 `FAILED`를 기록한다. 보고서 재생성에만 필요한 메타데이터 오류는 별도 필드에 남긴다. [작성과 재생](../../real2sim_builder/src/real2sim_builder/agent_workspace.py) · [Candidate 수정 계약](../../real2sim_builder/src/real2sim_builder/candidate.py)

**Codex 자식 프로세스의 출력.** Python `subprocess`로 실행한 자식은 텍스트 이벤트를 임시 파일에 JSONL로 쓴다. 부모는 `os.pread()`로 자식의 파일 위치를 건드리지 않고 읽는다. 실행 중 한 번에 최대 `8 × 64 KiB`씩 읽어 중단 요청을 확인할 기회를 남긴다. 종료 판정 직전과 프로세스 그룹 정리 뒤에는 각각 `fstat()`으로 확인한 파일 끝까지 읽는다. 계정과 사용량을 조회하는 별도 AppServer는 JSON-RPC 표준입출력을 쓰며, 닫힌 파이프를 만났을 때 보고서에 조회 실패를 반환한다. [CLI 프로세스와 AppServer](../../real2sim_builder/src/real2sim_builder/codex_cli.py)

**프로젝트 파일과 참조.** 메타데이터를 가져올 때는 `flock` 배타 잠금 아래에서 Scene·마스크·Evidence를 검증해 두 문서를 임시 위치에 준비한다. `os.replace()`로 개별 파일을 교체하며, 두 번째 파일 교체가 오류를 반환하면 첫 문서를 원래 바이트로 복원한다. 조회 시 계산되는 SDK 역할과 ID는 원래 인덱스 행에 써 넣지 않는다. 프로젝트 복제는 `working/`에 대한 공유 잠금을 복사가 끝날 때까지 유지한다. 이전 Export 경로의 매핑은 현재 Revision 이름과 Manifest SHA-256을 확인한다. Visual Evidence는 Project 또는 공용 Library의 루트 안에 있는 파일만 인정한다. 작업 폴더의 별칭과 해당 루트 내부의 심볼릭링크를 구분한다. [메타데이터 가져오기](../../real2sim_builder/src/real2sim_builder/evidence.py) · [프로젝트 저장](../../real2sim_builder/src/real2sim_builder/project.py) · [이관된 Export 경로](../../real2sim_builder/src/real2sim_builder/files.py) · [Visual Evidence](../../real2sim_builder/src/real2sim_builder/visual_evidence.py)

### 2. 무슨 문제가 있었나

| 이슈 | 독립 판정 | 원인과 재현 |
| --- | --- | --- |
| `BUG-004` | **ACCEPTED** | `InterruptedError`가 `OSError`의 하위 클래스여서, Stop 직전에 새 `submission.json`이 생성되면 도중 실패 복구로 넘어가 Candidate가 갱신됐다. 이제 해당 턴은 `STOPPED`이고 제출은 다음 실행에서만 검증된다. |
| `BUG-005` | **ACCEPTED** | `Candidate.save()`가 거절하기 전에 새로운 영수증이 저장돼 다음 실행에서도 같은 무효 Scene을 재생했다. 최초 검증 실패는 영수증 발행 전에 차단되고, 교체 중 다시 거절되면 직전 영수증으로 복원된다. |
| `BUG-026` | **ACCEPTED** | 첫 종료 읽기가 512 KiB에서 끝났다. 약 600 KiB 뒤의 완료 이벤트가 종료 판정에서, 약 1,200 KiB 뒤의 완료 이벤트는 최종 기록에서도 빠졌다. 두 시점의 출력 끝까지 읽는 방식으로 확인했다. |
| `BUG-050` | **ACCEPTED** | 보존 실패 후 `RUNNING`이 남고 과거 비교 이미지가 섞이는 문제를 재현했다. 별도로 잠금 없는 복제·입력 편집, 메타데이터 실패 후 Current Scene 변경, 루트 별칭 거절, Scene 범위 밖 카메라 접근, 잘못된 지지 프레임 적용, AppServer 파이프 종료, 잘못된 Revision 경로, 체크포인트 자산 참조 누락을 각각 검증했다. |

### 3. 설계 의도와 트레이드오프

- **유효한 Scene에만 재생 권한을 부여한다.** `Candidate.save()`보다 무조건 먼저 영수증을 쓰면 잘못된 Scene이 재생되고, 무조건 나중에 쓰면 정상 Scene 교체 직후 종료했을 때 승인 근거를 잃는다. 선검증과 실패 시 복원을 함께 적용해 두 경우를 다룬다.
- **프로젝트 파일과 저장된 비교 결과를 섞지 않는다.** 렌더 전용 검토는 Scene의 관측 범위에 있는 카메라를 사용한다. 지지 관계를 적용할 때는 앞선 단계에서 이미 보정한 프레임을 이어서 사용한다. 공용 자산의 보관과 삭제 전에는 활동 중인 Scene뿐 아니라 재개 가능한 검증·정합 체크포인트도 확인한다. [지지면 계산](../../real2sim_builder/src/real2sim_builder/initialization.py) · [공용 자산 참조](../../real2sim_builder/src/real2sim_builder/object_assets.py)
- **오류 복원 범위를 구분한다.** Scene과 Evidence 각각의 파일 교체는 원자적이고, 두 번째 교체가 예외로 실패하는 경우의 복원을 검사했다. 두 교체 사이에 `SIGKILL`이나 전원 차단이 발생하는 상황까지 하나의 파일시스템 트랜잭션으로 묶지는 않는다. 실패한 가져오기의 원본 파일 사본이 미등록 상태로 남을 수 있다.

### 4. 변경 전과 후의 흐름

| 경로 | 변경 전 | 변경 후 |
| --- | --- | --- |
| Stop 직후 제출 | 제출 생성 → Stop 예외 → 일반 복구에서 Scene 적용 | 제출 생성 → Stop 예외 → `STOPPED` → 사용자 재개 → 보존된 제출 검증 |
| 저장과 재개 | 영수증 기록 → Scene 거절 → 재개 시 무효 Scene 재생 | Scene 선검증 → 영수증 기록 → Scene 교체 → 거절 시 영수증 복원 |
| CLI 종료 | 일정량 읽기 → 판정 → 일정량 추가 읽기 | 출력 끝 기록 → 판정 전 끝까지 읽기 → 그룹 정리 후 새 출력 끝까지 읽기 |
| 메타데이터와 복제 | Current Scene 적용 후 Evidence 확인, 잠금 확인 후 따로 복사 | 잠금 유지 → 문서 검증·준비 → 게시 및 필요 시 복원, 원본 공유 잠금에서 복사 |

### 5. 핵심 개념

- **재생 영수증** — 이미 검증한 변경을 다른 프로세스에서 이어서 적용할 수 있게 하는 기록이다. 이전 상태와 파일 해시를 대조해야 같은 Scene을 안전하게 다시 쓸 수 있다.
- **협력적 취소** — 사용자 중단 신호를 작업 코드의 검사 지점에서 확인하고 진행 중인 변경을 멈추는 방식이다. Python 예외 계층에서 일반 파일 오류와 구분해야 한다.
- **파일 잠금과 TOCTOU** — 상태를 검사한 시점과 실제 파일을 읽는 시점 사이에 다른 프로세스가 내용을 바꿀 수 있다. 복제 중 공유 잠금을 유지하면 다른 작업의 동시 쓰기를 막을 수 있다.
- **원자적 파일 교체** — 임시 파일에서 쓰기를 마친 뒤 대상 이름으로 교체해, 독자가 절반만 기록된 JSON이나 YAML을 읽을 가능성을 없앤다.

### 6. 면접 예상 질문과 30초 답변

**Q. Agent가 Scene 제출을 끝낸 직후 취소하면 어떻게 처리하나요?**

“제출은 아직 Agent의 제안 파일입니다. 중단 예외를 일반 오류 복구와 분리해 Candidate와 발행 상태를 갱신하지 않습니다. 제출은 작업 폴더에 남겨 다음 실행에서 파일 해시와 Scene 수정 범위를 검증하고 이어서 사용할 수 있게 했습니다.”

**Q. Scene 발행이 중간에 실패할 때 어떻게 같은 작업을 복구하나요?**

“Candidate 교체 전 Scene을 먼저 검증하고, 적용할 Scene의 해시와 부모 시그니처를 영수증에 기록합니다. 검증이 거절되면 앞선 영수증을 유지합니다. 검증된 Scene 교체 직전에 프로세스가 종료됐으면 재개가 같은 파일을 확인해 이어서 적용합니다. 이후 체크포인트 저장에서 실패해도 보고서와 Project에 실패 상태를 기록합니다.”

**검증 범위.** Agent QUICK 24건과 지정 파일 99건을 포함한 집중 테스트 163건을 통과했다. 두 선택에는 중복 케이스가 있다. 로컬 자식 프로세스와 합성 Capture를 사용해 리포트 상태, MuJoCo 비교 렌더, OpenUSD 패키지 검사, Candidate 복구를 확인했다. 공식 Codex CLI·외부 API·실물 로봇을 사용한 시험은 범위에 포함되지 않았다.

## P0-07 · 캡처 식별, 카메라 검증과 Native 렌더·Export

### 1. 구현 상세

**캡처와 사진 좌표계.** Builder의 `capture.py`는 봉인된 RGB와 측정값을 로드한 뒤 프로젝트 인덱스에 뷰를 추가한다. 새 스냅샷은 카메라 보정이 없어도 원본 데이터셋의 `dataset_id`, 스냅샷 ID와 카메라를 기준으로 알아본다. 이전 인덱스는 등록된 Capture Manifest의 데이터셋 정보로 대조하므로 옛 ID를 다시 쓰지 않는다. 같은 대상을 다른 학습 분할이나 다른 RGB 해시로 재등록하는 요청을 차단한다. 사진 제안과 미리보기는 Pillow의 `ImageOps.exif_transpose()`로 등록 당시의 픽셀 그리드를 사용한다. `register-views`가 Scene에 `REGISTERED_ESTIMATED`를 기록하면 CLI도 정상 종료 코드 `0`을 반환한다. [캡처 로더](../../real2sim_builder/src/real2sim_builder/capture.py) · [뷰 등록과 EXIF](../../real2sim_builder/src/real2sim_builder/observations.py) · [CLI](../../real2sim_builder/src/real2sim_builder/cli.py)

**카메라 투영과 구조 패리티.** `validation.check()`는 MJCF가 기록한 `focal`과 `principal`을 Exporter와 같은 픽셀 중심 식으로 비교한다. 이 식에는 0.5 px 보정이 있다. 모델 렌더에 필요한 핀홀 격자는 원본 K와 렌즈 왜곡으로부터 만들어 파생 Scene에 적용한다. 구조 검증은 OpenUSD의 `/Scene`에서 일반 부품과 Library 참조 자산을 각각 해당 구조로 확인한다. MJCF의 `offwidth/offheight`는 내보낸 카메라의 폭·높이 최대값을 수용한다. [구조 검증](../../real2sim_builder/src/real2sim_builder/validation.py) · [Scene 평가](../../real2sim_builder/src/real2sim_builder/reconstruction.py) · [모듈형 MJCF](../../real2sim_builder/src/real2sim_builder/exporters/mjcf_articulation.py)

**렌더러와 외형.** Isaac 렌더러는 카메라의 Replicator Render Product와 해상도 캐시를 함께 해제한다. 설치된 Isaac Lab의 `clear_instance()`는 standalone STOP 구독도 해제한다. 이 작업이 정지보다 먼저 수행돼야 콜백이 렌더 루프에 들어가지 않으므로 기존 `ExitStack` 순서를 유지했다. MuJoCo는 변경될 카메라 `mj_name2id()` 결과를 먼저 검증한다. Blender의 ID 라벨은 정수 ID를 RGB 바이트에 저장한다. 이 패스에만 한 픽셀당 한 샘플과 좁은 박스 필터를 적용하고, 디노이즈·디더링을 끈 뒤 본래 렌더 설정을 복구한다. USD의 복합 형상은 부품에 선언된 색·텍스처·PBR 속성을 보존한다. [Isaac 렌더](../../real2sim_builder/src/real2sim_builder/isaac_render.py) · [MuJoCo와 Blender 렌더](../../real2sim_builder/src/real2sim_builder/rendering.py) · [USD Export](../../real2sim_builder/src/real2sim_builder/exporters/usd.py)

**보정과 캡처 적격 판정.** SciPy의 최소제곱이 카메라 광학 깊이 0 부근을 시험할 때 수치 투영에 하한을 적용한다. 실제 깊이는 따로 전달해 최종 포즈가 카메라 뒤에 놓이는지 판정한다. 관절값이 없는 정적 사진은 고정 카메라의 기하 보정 근거가 될 수 있다. Wrist에 필요한 실측 q와 FK 조건은 기존대로 확인한다. Markerless 자동 진단을 끈 경우 Wrist 트랙 탐색이 임시 분할을 바꾸지 않으며, 학습 목적함수는 실제 학습 앵커 수로 정규화한다. Refit UI도 과거 선명도만으로 거부됐던 캡처의 봉인 Manifest, 시간 및 정지 근거를 백엔드와 같은 방식으로 확인한다. [카메라 보정](../../real2sim_builder/src/real2sim_builder/calibration/camera.py) · [랜드마크 기하](../../real2sim_builder/src/real2sim_builder/calibration/geometry.py) · [Markerless](../../real2sim_builder/src/real2sim_builder/calibration/markerless.py) · [Refit 선택기](../../real2sim_builder/src/real2sim_builder/ui_refit_inputs.py)

### 2. 무슨 문제가 있었나

| 이슈 | 원인과 재현 |
| --- | --- |
| `BUG-006` | 검증기가 실제 Export 속성과 다른 `focalpixel`·`principalpixel`을 읽었고, 픽셀 중심 보정도 누락됐다. |
| `BUG-027` | 예전 미보정 캡처의 ID가 세션과 Manifest 해시에 의존했다. 성장한 데이터셋에서 기존 뷰 2건까지 다시 등록했고, `snap_1_a`의 접두사 때문에 별도 `snap_1`도 누락될 수 있었다. |
| `BUG-028` | EXIF 90° 사진은 해상도 오류로 중단됐고, 180° 사진은 이미지 크기가 같아 반전된 픽셀을 그대로 썼다. |
| `BUG-029` | 뷰 등록이 성공해도 CLI가 `REGISTERED_ESTIMATED`를 성공 코드로 해석하지 않아 `2`를 반환했다. |
| `BUG-030` | Library가 참조 프림으로 내보낸 물체에서 인라인 메시 개수를 요구했다. 별도로 구조 검증에서 왜곡이 있는 원본을 MuJoCo Export에 전달했다. |
| `BUG-031` | 자동 진단을 끈 상태에서도 Wrist 트랙 탐색이 실행됐다. 왜곡 계수가 미정인 `null`인 경우 무왜곡 파라미터 계산도 실패했다. |
| `BUG-032` | Isaac 카메라 교체 후 해상도가 남았고, MuJoCo 조명 적용이 프레임버퍼 크기를 덮어썼다. Blender ID 패스에서는 화면 밖 물체에 속하는 ID 픽셀 150개가 생기는 장면을 재현했다. |
| `BUG-051` | Pair `same_q` 진단, 투영 깊이, 정적 사진의 `q=None`, 잘못된 용기 두께, 없는 MuJoCo 카메라의 음수 인덱스, USD 부품 재질, 구워진 보정의 상대 자산 경로, 학습 앵커 정규화, 과거 캡처 적격 판정은 재현해 수정했다. Isaac 종료 순서 변경 제안은 설치된 Isaac Lab의 STOP 콜백 구현을 근거로 `REJECTED`로 판정했다. |

### 3. 설계 의도와 트레이드오프

- **파일과 관측의 신원을 분리한다.** 스냅샷을 추가할 때 Manifest 해시는 달라질 수 있다. 원래 데이터셋과 정확한 스냅샷 ID로 기존 관측을 찾아야 중복을 피할 수 있으며, RGB 해시와 분할 검사는 그대로 필요하다.
- **수치적으로 유한한 계산과 물리적으로 유효한 결과를 함께 요구한다.** 최적화 중에는 깊이 분모를 안전한 값으로 계산한다. 결과를 저장할 때는 실제 깊이·표식·독립 비교 근거로 검증한다. 왜곡 정보가 비어 있으면 미정 상태를 보고한다.
- **렌더 이미지와 정수 라벨의 목적을 구분한다.** RGB 이미지는 부드러운 경계가 유용하지만, ID 라벨은 픽셀이 속한 물체를 정확히 식별해야 한다. 부품별 색상·PBR을 검증하는 과정에서도 실제 카메라 격자와 기하의 계약을 함께 확인한다.

### 4. 변경 전과 후의 흐름

| 경로 | 변경 전 | 변경 후 |
| --- | --- | --- |
| 캡처 등록 | 세션 해시와 접두사 → 중복 등록 또는 정상 뷰 누락 | 데이터셋·정확한 스냅샷 ID → 기존 RGB와 분할 확인 → 새로운 뷰만 등록 |
| 사진과 구조 검증 | 원본 JPEG 순서로 읽기, 서로 다른 카메라 속성으로 패리티 검사 | 등록된 EXIF 그리드로 읽기 → 핀홀 격자와 Exporter의 카메라 속성으로 검사 |
| 최적화 | `null`을 수치 배열로 해석하거나 깊이 0으로 나눔 | 미정 입력은 보류 → 유한 잔차 계산 → 실제 깊이와 독립 비교 평가 |
| 렌더와 UI | 혼합된 RGB ID, 이전 카메라 캐시, 과거 캡처 미재검사 | 분류용 라벨 패스, 카메라 자원과 캐시 함께 해제, 봉인 근거에 따른 적격 판정 |

### 5. 핵심 개념

- **EXIF Orientation** — JPEG의 원시 픽셀 배열을 화면에서 어느 방향으로 보여줄지 기록한다. 특징점 좌표와 렌더 비교가 같은 방향을 사용해야 한다.
- **광학 깊이** — 카메라 광학축 방향의 거리다. 투영 계산에서는 분모에 들어가므로, 수치 안정성과 카메라 앞에 있는지를 따로 확인한다.
- **ID 패스** — 픽셀마다 색 대신 물체 ID를 저장한 이미지다. 섞인 ID 색은 실제 장면에 없는 분류를 만들 수 있다.
- **관측 식별과 무결성** — 데이터셋·스냅샷·카메라는 관측을 찾아내고, 파일 해시는 해당 관측의 바이트가 같은지 확인한다.

### 6. 면접 예상 질문과 30초 답변

**Q. 스마트폰 사진과 시뮬레이터가 서로 다른 픽셀 좌표를 쓰면 어떻게 확인하나요?**

“사진 등록과 픽셀 제안에 같은 EXIF 회전을 적용합니다. 렌더용 핀홀 격자는 원래 K와 왜곡에서 파생하고, Export와 구조 검증이 같은 픽셀 중심 계산을 씁니다. 그래서 90°·180° JPEG 회귀와 렌더 카메라 수치 대조로 입력과 출력 모두를 검사할 수 있습니다.”

**Q. 렌더가 성공했는데 물체 마스크가 틀릴 수 있나요?**

“프리뷰는 서브픽셀 샘플을 평균해 자연스럽게 보이지만, 물체 번호를 RGB로 인코딩했을 때 그 평균이 다른 번호를 만들 수 있습니다. 라벨을 렌더할 때는 픽셀마다 단일 레이블이 나오도록 샘플링과 색 후처리를 따로 설정하고, 그 뒤 원래 RGB 렌더 설정을 복원했습니다.”

**검증 범위.** QUICK 13건과 지정 파일 83건을 포함한 집중 테스트 229건을 통과했다. 실제 MuJoCo에서 1280×720 렌더와 프레임버퍼를 확인했다. Blender 5.2.2의 회귀 장면에서 화면 밖 물체의 잘못된 라벨은 150픽셀에서 0픽셀로 줄었고, 비교한 본 렌더의 중심 RGB는 `[110, 74, 56]`이었다. Isaac 카메라 교체는 실제 OpenUSD 스테이지와 모의 Replicator로 160×120에서 192×144까지 확인했다. Isaac Sim Kit·PhysX 구동과 실물 로봇 검증은 범위에 포함되지 않았다.

## P0-08 · 데이터 발행, 검증 세트 독립성, 학습 체크포인트

### 1. 구현 상세

**Native 에피소드 기록.** 실물 평가 레코더는 PyAV로 임시 MP4를 작성하고, Native 저장소는 설치된 Isaac Lab의 `EpisodeData`와 HDF5 작성기를 사용한다. 한 에피소드는 `obs/policy/joint_pos`의 6축 측정 관절값, `joint_targets`의 6축 목표값, `obs/timestamp`의 초 단위 시계, 카메라별 MP4와 봉인 메타데이터로 연결된다. 저장소는 먼저 모든 영상의 프레임 수·FPS·해상도를 확인하고 영상 파일을 스테이징한 뒤 HDF5에 배열을 기록한다. `NativeRun`의 단일 작성자 `flock`은 초기화에서 예외가 나도 반환되고, 끝난 세그먼트는 메모리 대기열에서 빠진다. 실물 평가처럼 비공개 임시 MP4를 넘기는 경로는 명시적으로 사본을 만든다. [실물 Eval 저장](../../robot_learning_workbench/src/robot_learning_workbench/data/real_evaluation.py) · [Native 저장소](../../robot_learning_workbench/src/robot_learning_workbench/data/native.py)

**공식 LeRobot 발행과 영상 시간.** 변환기는 공식 LeRobot의 Parquet 메타데이터와 학습 특징 `observation.state`, `action`을 사용한다. MP4는 가능한 경우 재인코딩 없이 가져온다. PyAV의 FPS는 `Fraction`으로 해석하고, PTS에 영상의 time base를 곱해 초 단위로 비교한다. 영상마다 프레임 간격과 첫 프레임부터의 누적 간격을 검사한다. 해상도·FPS와 카메라 ID 집합은 그대로 대조하며, 카메라 딕셔너리의 입력 순서는 검증 결과에 영향을 주지 않는다. 영상과 관절의 시계 스큐는 각 에피소드의 실제 관측 시각을 기준으로 보고한다. 최종 폴더 이름은 데이터와 완료 마커를 동기 저장한 뒤 디렉터리 rename으로 공개한다. [LeRobot 변환](../../robot_learning_workbench/src/robot_learning_workbench/data/lerobot.py) · [PyAV 공용 도구](../../robot_learning_workbench/src/robot_learning_workbench/data/video.py) · [시계 검증](../../robot_learning_workbench/src/robot_learning_workbench/data/validation.py)

**Curation과 독립 검증.** `source_lineage`는 파생 데이터가 사용한 원본 `dataset_id`·`episode_id`를, `source_session_id`는 원본 촬영 세션을 연결한다. Curation 선택을 저장한 뒤 다시 열 때도 교차 분할을 검사한다. 평가기는 HDF5 별칭과 기존 Resume 계보 검사에 더해 해당 원본과 세션의 공유 여부를 확인한다. 이 게이트는 정책의 첫 추론 전에 적용된다. 공식 분할의 메타데이터는 실제로 남는 부모 데이터의 정체성과 Train/Val 배정 비율을 기록한다. 미리보기의 HDF5·PyAV 스코프는 첫 프레임만 읽거나 초기화가 실패해도 명시적으로 닫는다. [Curation](../../robot_learning_workbench/src/robot_learning_workbench/data/curation.py) · [리뷰](../../robot_learning_workbench/src/robot_learning_workbench/data/review.py) · [분할 발행](../../robot_learning_workbench/src/robot_learning_workbench/data/revisions.py) · [오프라인 평가](../../robot_learning_workbench/src/robot_learning_workbench/learning/validate.py)

**학습 감독.** Workbench는 공식 Trainer를 Python 자식 프로세스로 실행하고 로그를 바이트 오프셋으로 따라간다. 줄바꿈이 아직 오지 않은 로그 끝은 다음 읽기까지 보관한다. `step:2K`와 `step:1.5K`는 각각 step 2,000과 1,500을 나타낸다. 공식 로그의 반올림 때문에 `step:1K`가 여러 번 등장하면 저장된 `log_freq`와 Resume 시작 스텝으로 실제 번호를 복원한다. 주기를 확정할 수 없으면 가능한 가장 이른 이상 스텝을 봉인 상한으로 써서 손상 위험이 있는 체크포인트를 승격하지 않는다. [Trainer 감독](../../robot_learning_workbench/src/robot_learning_workbench/learning/train.py)

### 2. 무슨 문제가 있었나

| 이슈 | 독립 판정 | 원인과 재현 |
| --- | --- | --- |
| `BUG-017` | **ACCEPTED** | 임시 녹화와 결과 디렉터리의 파일시스템이 다르면 `os.link()`가 `EXDEV`를 반환했다. 실제 평가 저장 경로를 가상 Follower와 임시 MP4로 재현했다. |
| `BUG-018` | **ACCEPTED** | 두 DataGen 데이터셋에 독립된 UID가 붙어 있어도 같은 시연이나 촬영 세션에서 파생될 수 있다. 두 경우 모두 수정 전 정책 추론까지 진행됐다. 기존 Curation 선택 JSON을 다시 읽는 경로에서도 역할 간 원본 참조 충돌을 검사한다. |
| `BUG-019` | **ACCEPTED** | `2K`가 2로 읽혀 정상 step 1,000 체크포인트가 봉인되지 않을 수 있었다. `lo`와 `ss:nan`이 다른 읽기에 들어오면 실시간 감시도 이상을 놓쳤다. |
| `BUG-020` | **ACCEPTED** | 최종 폴더가 보이는 시점에도 마커가 `staging`이었다. rename 직후 읽는 테스트에서 미완료 상태를 재현했다. |
| `BUG-048` | **ACCEPTED** | 초기화 실패 시 파일 락을 유지했고, 끝난 세그먼트는 대기열에 남았다. 카메라 프레임 수 오류나 파일 복사 실패가 HDF5 기록 뒤 드러나면 부분 에피소드가 생겼다. 중간 종료하는 파일·영상 순회에는 자원 해제를 연결했다. |
| `BUG-049` | **PARTIAL** | 분수 FPS 파싱, 1 ms 격자에서 정상 30fps에 생기는 약 0.33 ms 양자화, 카메라 키 순서, 실측 시계 누락과 분할 발행의 임시 참조·비율·권한을 수정했다. 관리용 Split의 `train/val` 전용 계약은 문서와 UI에 명시돼 있어 `test` 추가 제안은 **REJECTED**로 판정했다. [관리용 분할 계약](../curation-split-datasets.md) |

### 3. 설계 의도와 트레이드오프

- **복사 비용을 평가 영상 경로에 제한한다.** 비공개 임시 영상은 어차피 녹화가 끝나면 지워지는 파일이다. 이 영상을 소유 저장소로 복사하면 마운트 경계를 안전하게 넘는다. 상호 공유를 요청한 일반 Native 저장에서 하드링크가 불가능하면 명시적인 독립 사본이 필요하다는 기존 계약을 적용한다.
- **완료된 이름만 외부에서 읽게 한다.** 운영 파일의 완성 상태를 미리 저장하고 같은 상위 디렉터리에서 rename한다. rename까지 가지 못한 `.staging`은 진단에 남고 일반 Dataset 조회에서 제외된다. [발행 순서](../../robot_learning_workbench/src/robot_learning_workbench/data/lerobot.py)
- **통계 유효성은 원본 관측을 기준으로 판단한다.** 다른 파생 파일의 행 번호나 우연히 같은 관절 배열만으로는 원본을 판별할 수 없다. 원본 에피소드·촬영 세션과 Resume 계보를 확인해 데이터 누수와 실제로 독립적인 에피소드를 구분한다.
- **시간 양자화와 가변 FPS를 구분한다.** 시간 그리드 한 틱 수준의 반올림을 수용하고, PTS가 누락되거나 증가하지 않는 영상 및 허용 범위를 넘어 드리프트하는 영상은 차단한다. 공식 LeRobot 발행의 정수 FPS 계약을 유지하므로 실제 `30000/1001` 영상의 학습용 발행에는 명시적 시간 변환이 필요하다.

### 4. 변경 전과 후의 흐름

| 경로 | 변경 전 | 변경 후 |
| --- | --- | --- |
| Native 기록 | HDF5 기록 → 영상 검사와 링크 → 실패 시 부분 에피소드 | 영상 검사와 스테이징 → HDF5 → 세그먼트 발행 → 대기열 해제 |
| LeRobot 발행 | 최종 폴더 공개 → 완료 마커 기록 | 스테이징에서 파일과 완료 마커 동기 저장 → rename → 최종 폴더 공개 |
| 독립 평가 | UID와 Resume 확인 → 추론 | UID·Resume·원본 시연·세션 확인 → 공유 근거가 있으면 추론 차단 |
| 학습 감독 | 그때 읽은 로그 조각 검사 → 축약 번호 오독 | 완성된 줄 검사 → 주기 해석 → 자식 종료 → 이상 관측 전 체크포인트 봉인 |

### 5. 핵심 개념

- **`EXDEV`와 하드링크** — 하드링크는 같은 파일시스템 안에서 하나의 파일 데이터를 여러 이름으로 가리킨다. 임시 영상과 결과물이 서로 다른 마운트에 있으면 독립 복사가 필요하다.
- **원자적 공개** — 데이터와 마커를 저장한 폴더를 한 번에 새 이름으로 바꾼다. 조회자는 발행 전에는 준비 중인 폴더만, 발행 뒤에는 완료된 폴더를 찾는다.
- **데이터 누수** — 과거 학습에 쓰인 실제 관측의 정보를 검증 세트에서도 재사용해 성능을 과대평가하는 문제다. 파일이 다르더라도 조상 시연이나 세션이 같으면 발견할 수 있다.
- **PTS와 time base** — PTS는 영상 프레임을 보여줄 시점을 정수로 기록한다. time base가 1 ms면 30fps의 33.33 ms 간격이 33 ms와 34 ms로 기록될 수 있다.

### 6. 면접 예상 질문과 30초 답변

**Q. DataGen이 만든 파일이 서로 다른데 왜 검증에 쓰면 안 되나요?**

“파일마다 새 에피소드 ID가 붙지만 원본 시연을 공유할 수 있습니다. 저장된 원본 에피소드와 촬영 세션을 기존 Resume·UID 검사에 합쳐 확인했습니다. 예를 들어 같은 시연을 두 번 변형해 Train과 Val을 만들면, 첫 정책 추론 전에 차단합니다.”

**Q. Trainer가 발산하면 정상 체크포인트를 어떻게 보존하나요?**

“공식 Trainer 로그가 두 번에 나뉘어 들어와도 한 줄로 복원해 `loss`와 gradient norm을 검사합니다. `2K`처럼 반올림된 번호는 출력 주기와 시작 스텝으로 해석합니다. NaN을 발견하면 자식 프로세스를 끊고, 이상이 처음 기록된 스텝보다 이른 완료 체크포인트를 봉인합니다. 판정은 Trainer가 실제로 출력한 지표를 근거로 합니다.”

**검증 범위.** 지정 파일 36건과 신규 회귀 27건을 포함해 오프라인 집중 테스트 157건을 통과했다. 실물 평가 저장은 모의 장치와 MP4로 검증했다. 실제 HDF5·Parquet·PyAV 사용과 공식 학습 로그·체크포인트 처리까지 확인했다. 추가 시험에서 필요한 과거 외부 픽스처의 누락과 기존 Curation 입력 계약 충돌이 확인돼 해당 사례의 통과는 확인하지 못했다. 외부 영상의 1 ms CFR 수용은 Workbench 변환과 리뷰에서 확인했다. 영상 변환 후 공식 LeRobot 학습 루프에서의 재생까지는 시험하지 않았다.

## P0-09 · 시뮬레이션 실행 경계, 배치와 Native 기록

### 1. 구현 상세

**Isaac 병렬 실행과 자원 수명.** Isaac Lab의 `ManagerBasedEnv`는 여러 환경을 한 번에 PhysX로 스텝한다. 한 환경의 Python 제너레이터는 스텝 전 관측을 기록하고 모델 라디안 6축 목표를 넘긴 뒤, 그 목표가 실제 적용되면 스텝 후 상태를 기록한다. 인코더나 실행 코드가 예외를 던지면 실패 시도와 원인을 Native에 저장하고 예외를 워커로 전달한다. 다른 환경의 진행 중 스트림도 닫는다. 환경별 IK는 실행 중인 `env.cfg.workbench_inputs['robot_urdf']`에 바인딩한다. 평가의 `ExitStack`은 Env를 닫은 뒤 임시 USD 레이어와 Native 작성자 락을 순서대로 정리한다. [Isaac DataGen](../../robot_learning_workbench/src/robot_learning_workbench/engines/isaac/datagen.py) · [Isaac 평가](../../robot_learning_workbench/src/robot_learning_workbench/engines/isaac/evaluation.py) · [Isaac Source](../../robot_learning_workbench/src/robot_learning_workbench/engines/isaac/source.py)

**초기 배치와 충돌.** Recipe 선택으로 생성하는 물체는 Scene의 `spawn: recipe`와 상위 물체의 활성 여부를 따른다. Isaac 배치 검사도 USD 조립과 동일한 `present_objects()`로 현재 존재하는 물체만 장애물로 사용한다. `random_workspace`에서 지지면과 배경을 빼는 기존 규칙은 해당 함수의 검사에만 적용한다. 같은 Recipe에서 `fixed_xy`로 놓는 다른 물체는 배경·작업면의 실제 충돌 검사를 거친다. 배치 근거에는 로컬 좌표, 월드 변환, 엔진에 적용된 값과 검사 결과가 남는다. Isaac의 float32 실제 payload도 월드 기준으로 환산해 검사한다. [배치 공통 코드](../../robot_learning_workbench/src/robot_learning_workbench/tasks/placement.py) · [MuJoCo Source](../../robot_learning_workbench/src/robot_learning_workbench/engines/mujoco/source.py)

**제어 주기와 데이터.** MuJoCo에서는 `timestep × decimation`, Isaac에서는 `env.step_dt`가 초 단위 제어 주기다. 두 엔진에서 트래커 생성 시 그 값을 전달한다. 30 Hz 설정을 유지하면서 부동소수점 오차에는 상대 허용치 `1e-9`를 적용한다. 공용 HDF5 레코더는 스텝 전 6축 위치와 속도를 `obs/policy/joint_pos`, `obs/policy/joint_vel`에 저장하고 목표값은 `joint_targets`에 기록한다. DataGen의 스텝 후 접촉 여부는 `states/finger_contact`의 좌·우 불리언 2개다. Isaac은 기존 월드 접촉력 진단도 유지한다. Annotation은 공용 발행기에서 원본 에피소드의 `source_metadata`와 `source_lineage`를 함께 기록한다. [공용 기록](../../robot_learning_workbench/src/robot_learning_workbench/data/recording.py) · [Native 발행](../../robot_learning_workbench/src/robot_learning_workbench/data/publication.py) · [StableGrasp](../../robot_learning_workbench/src/robot_learning_workbench/tasks/pick_place.py)

**Prepare·Run·리뷰.** Recipe의 `PreparedRun.code_identity`에 진행 집계와 Mimic 참조 코드의 SHA-256을 포함한다. 시작 단계는 Scene 프로젝트 또는 패키지와 입력 Dataset 각각의 경계를 해석한 뒤 출력과 실행 기록의 위치를 검사한다. 사라진 이전 실행 폴더를 가리키는 예약은 Linux `flock`으로 Native 작성자가 비활성임을 확인한 경우에만 재개한다. Launcher의 인계 기록이 있으면 Launcher 자체의 종료 코드로 실행 자식의 상태를 덮어쓰지 않는다. MuJoCo 배치 미리보기는 두 번째 Scene을 그리기 전에 이전 EGL 렌더러를 닫는다. [Prepare](../../robot_learning_workbench/src/robot_learning_workbench/recipe.py) · [Run](../../robot_learning_workbench/src/robot_learning_workbench/run.py) · [배치 미리보기](../../robot_learning_workbench/src/robot_learning_workbench/engines/mujoco/placement_worker.py)

### 2. 무슨 문제가 있었나

| 이슈 | 독립 판정 | 원인과 재현 |
| --- | --- | --- |
| `BUG-021` | **ACCEPTED** | Isaac DataGen의 env 0 인코더 예외가 일반 배치 실패처럼 처리돼 다른 시도가 계속될 수 있었다. 회귀 테스트는 실패 기록 2건을 남기고 원 예외를 상위로 전달하는지 확인했다. |
| `BUG-022` | **ACCEPTED** | Sim Eval의 `env.close()`에 도달하기 전에 활성 `static.usda`가 삭제됐다. 초기화·종료 예외를 주입해 레이어가 Env 종료 시점까지 존재하고 마지막에 락을 반환하는지 확인했다. |
| `BUG-023` | **ACCEPTED** | Isaac의 물성 목록에는 비활성 물체도 들어 있다. 물성 목록 전체를 장애물로 사용해 실제로 비어 있는 블록 위치를 거절했다. |
| `BUG-024` | **ACCEPTED** | 병렬 평가가 존재하지 않는 설정 속성 대신 원시 Recipe 설정을 다시 읽었다. 평가·DataGen·기록 Source의 환경별 IK를 실행 Env의 URDF에 연결했다. |
| `BUG-025` | **ACCEPTED** | Scene 프로젝트 입력의 경계를 한 단계 넓게 잡아 형제 출력까지 차단했다. Merge 입력 튜플에서는 입력 내부 출력이 예약 전에 걸리지 않았다. |
| `BUG-043` | **ACCEPTED** | 진행 모듈이 SHA 사전 생성 뒤 목록에 추가됐고, `generation/reference/`가 빠져 있었다. |
| `BUG-044` | **PARTIAL** | 최신 `num_episodes` Recipe의 배치 실패 조기 종료, Fixed 배치 근거 누락, 혼합 배치의 장애물 필터, MuJoCo 병렬 누적 예산을 수정했다. 구형 `target_successes` Isaac Random의 fresh worker당 1회 정책 변경은 문서화된 동작이라 **REJECTED**로 판정했다. [Random 실행 규칙](../random-placement-horizontal.md) |
| `BUG-045` | **ACCEPTED** | `1/210 × 7`과 `1/30`의 한 ULP 차이로 30 Hz 설정을 거부했다. 회귀에서 0.20초의 StableGrasp 래치와 실제 MuJoCo 수집 3프레임을 확인했다. |
| `BUG-046` | **ACCEPTED** | MuJoCo의 스텝 전 속도, Isaac DataGen의 좌·우 접촉, Isaac Annotation의 원 Source 메타데이터가 누락됐다. |
| `BUG-047` | **PARTIAL** | EGL 재열기, 관측 가능한 초기 워커 종료, 삭제된 Resume 예약, 이미 관측한 Task 모듈의 변경, 상대·심볼릭 경로를 수정했다. 자식 인계와 종료 관측자가 모두 불명인 경우는 `unknown`을 유지한다. Registry가 처음 보기 전에 외부에서 실행한 모듈 소스의 과거 바이트는 복원하지 않는다. |

### 3. 설계 의도와 트레이드오프

- **배치 실패와 실행 실패를 다르게 처리한다.** 모양상 들어가지 않는 시작 후보는 한 번의 실패로 기록하고 최신 Recipe의 남은 예산을 사용한다. 인코더나 SDK 예외에서는 상태를 신뢰할 수 없으므로 작업을 종료한다. 둘 다 저장된 시도 기록에 원인이 남는다.
- **실제 조립 상태를 조회한다.** 이미 실행 중인 환경에 바인딩된 URDF와 활성 목록을 재사용하면 원시 Recipe를 두 번째 해석하면서 생기는 차이를 막을 수 있다. 위치 검사는 각 함수에 적용되는 지지면·충돌 계약을 따른다.
- **기록 필드는 의미가 같은 경우에 공유한다.** 위치와 속도는 같은 스텝 전 관측에 속하고 좌·우 접촉은 같은 스텝 후 상태에 속한다. 엔진이 제공하는 Isaac 접촉력의 진단값을 MuJoCo용 임의 수치로 채우지 않는다.
- **종료와 소스의 증거를 보존한다.** 워커를 실제로 기다린 프로세스가 기록한 종료 코드만 사용한다. Registry는 첫 관측 해시와 달라진 Task 모듈을 같은 프로세스에서 갱신하지 않는다. 이미 만들어진 Registry가 옛 함수와 새 전역 상태를 함께 쓰는 위험을 피한다. [작업 등록기](../../robot_learning_workbench/src/robot_learning_workbench/tasks/registry.py)

### 4. 변경 전과 후의 흐름

| 경로 | 변경 전 | 변경 후 |
| --- | --- | --- |
| Isaac 병렬 실패 | 제너레이터 예외 → 실패 시도 기록 → 다음 시도 | 예외 → 실패 시도 기록 → 동료 스트림 종료 → 워커 실패 |
| 배치 검사 | 전체 물성 목록이나 전역 역할 필터 → 배치 | 실제 생성된 물체와 함수별 규칙 → 후보 및 엔진 payload 검사 → 배치 |
| 기록 | 엔진별 누락된 관측·계보 → 분석에서 분기 | 공용 스텝 전 속도·스텝 후 접촉·Source 메타데이터 → Native 저장 |
| 실행 경계 | Setup 착수 또는 새 출력 생성 후 경계 발견 | 경로 정규화와 입력 경계 확인 → 예약 → 워커 인계 및 실제 종료 관측 |

### 5. 핵심 개념

- **벡터 환경** — 같은 시뮬레이터에서 여러 환경의 목표를 모아 하나의 물리 스텝으로 처리한다. 각 슬롯의 관측·명령·실패를 따로 기록해야 한다.
- **ULP** — 부동소수점으로 표현되는 이웃 숫자 사이의 한 단계다. 30 Hz를 만드는 산식이 다르더라도 스텝 시간의 아주 작은 표현 오차가 생길 수 있다.
- **Pre-step과 Post-step** — 제어 목표를 만들 때 본 관측과 적용한 뒤 실제로 일어난 상태를 구분하는 시점이다. 학습과 성공 판정이 같은 프레임의 다른 의미를 혼동하지 않게 한다.
- **종료 상태와 인계** — Launcher와 실행 자식은 서로 다른 프로세스다. 누가 해당 프로세스를 관측했는지 확인하면 종료 코드와 시뮬레이션 결과를 혼동하지 않는다.

### 6. 면접 예상 질문과 30초 답변

**Q. 동일 Recipe가 MuJoCo와 Isaac에서 다른 위치를 거절한 이유는 무엇이었나요?**

“Isaac 배치 검사가 실행 중인 물체 대신 패키지에 물성이 정의된 물체 전체를 봤습니다. USD 조립과 배치 검사의 활성 판정을 같은 함수로 통일하고, Random 작업판 배치의 예외는 그 함수가 사용하는 장애물 검사에 한정했습니다. 그래서 실제로 존재하는 충돌체만 검사하면서 Fixed 배치의 충돌 보호를 유지했습니다.”

**Q. 병렬 시뮬레이션에서 환경 하나가 실패하면 다른 환경은 어떻게 되나요?**

“배치 후보가 불가능하면 해당 시도를 실패로 기록합니다. 인코더나 시뮬레이터 실행 예외가 발생하면 해당 시도를 봉인하고 다른 슬롯의 진행 중 스트림을 닫은 뒤 워커에도 같은 오류를 전달합니다. 평가 종료 시에는 USD 레이어를 읽고 있는 Env를 먼저 닫고 임시 파일과 Native 락을 정리합니다.”

**검증 범위.** 지정 7개 파일 175건과 신규 회귀 37건을 포함한 오프라인 집중 테스트 394건을 통과했다. 실제 MuJoCo 스텝과 EGL 렌더, OpenUSD, 오프스크린 Qt, HDF5 발행 및 로컬 자식 프로세스 종료를 확인했다. Isaac의 실패 전파와 자원 정리, 병렬 환경별 호출은 모의 환경에서 확인했다. 실제 Isaac Kit·PhysX와 물리 로봇 구동은 이번 검증 범위에 포함되지 않았다.

## P0-10 · 패키지 경계, 관측·제어 자원, ROS 2 및 SimVLA

### 1. 구현 상세

**설치와 Scene 파일.** Builder의 PyQt 워커는 사용자가 선택한 Python과 소스 디렉터리 목록으로 자식 프로세스를 시작한다. 소스 체크아웃에서는 목록에 Builder·Scene Contract·Workbench가 함께 들어간다. 배포 메타데이터의 `ui`·`simulation` extra는 직접 사용하는 Builder를 선언한다. 기본 학습 CLI는 일반 경로 해석에 Builder를 로드하지 않고, 이관된 구형 Export 경로에서만 기존 Manifest 해석기를 호출한다. `copy_named()`는 크기와 SHA-256으로 같은 파일을 식별한 뒤 준비된 파일을 발행한다. 디렉터리의 복사 준비 파일과 조회 중 사라진 항목은 기존 사본 후보에서 제외된다. 번호 경로는 점이 포함된 이름에도 확장자를 따로 붙이는 방식으로 다음 후보를 검사한다. [Builder UI](../../real2sim_builder/src/real2sim_builder/ui.py) · [Workbench 의존성](../../robot_learning_workbench/pyproject.toml) · [Recipe 경로](../../robot_learning_workbench/src/robot_learning_workbench/recipe.py) · [Scene 파일 이름](../../scene_contract/src/scene_contract/naming.py)

**Scene 기하와 스키마.** 컵 내벽의 볼록 충돌 파트는 STL 정점과 삼각형에서 복원한다. 이진 STL의 float32 정점을 float64로 변환해 교차곱과 부호 있는 평면 거리를 계산한다. 입력에서 이미 생긴 좌표 양자화와 얇은 삼각형의 법선 오차를 평면별 오차 상한으로 반영한다. 작업 단위는 미터이며 닫힌 면·부피·볼록성 검증은 유지한다. Scene 물체가 JSON 객체인지, 부모 ID가 문자열인지 먼저 검사하고 그 뒤 부모 그래프의 누락·순환을 탐색한다. [컨테이너 기하](../../scene_contract/src/scene_contract/container_geometry.py) · [Scene 검증](../../scene_contract/src/scene_contract/package.py)

**세션과 장치 소유권.** Capture 저장 워커는 별도 프로세스로 시작한다. 장치 연결 전 준비 응답이 30초를 넘기면 해당 풀의 자식 프로세스를 종료하고 실패로 정리한다. Native renderer는 전용 프로세스 그룹을 사용해 리더가 끝난 뒤에도 남은 자식에 종료 신호를 보낼 수 있다. 제어 스레드는 Stop Event를 확인하며, SDK I/O가 진행 중일 때 상태 보고용 락을 계속 잡지 않는다. 취소 ACK 전에 이후 Goal 전송을 차단하고, 정지 검증과 자원 정리의 결과는 별도 terminal 상태로 남긴다. 마지막 제어 보고서에는 완료된 시도와 미기록 행의 일관된 사본을 쓴다. [Capture 저장 워커](../../robot_learning_workbench/src/robot_learning_workbench/robot/snapshots.py) · [렌더 프로세스](../../robot_learning_workbench/src/robot_learning_workbench/robot/render_transport.py) · [제어 스레드](../../robot_learning_workbench/src/robot_learning_workbench/robot/teleop_loop.py)

**SDK 포트와 카메라.** SO-101 SDK 경계는 프로세스 간 `flock`과 Linux `TIOCEXCL`을 사용한다. Follower를 닫을 때는 필요한 소유 토크 처리 뒤 커널 잠금을 풀고 포트를 닫는다. 포트 초기화 실패가 발생하면 실제 열린 경우만 토크 유지 모드로 닫고, SDK 종료가 실패하면 `closePort()`를 시도한다. 측정·제어의 6축 모델 라디안, P2 보정, 승인된 토크 계약은 그대로 적용된다. 카메라의 정수 `0`, 경로 `/dev/video0`, 해당 장치의 심볼릭 링크는 동일한 장치로 비교한다. [장치 소유권](../../robot_learning_workbench/src/robot_learning_workbench/robot/devices.py) · [SDK 보정 절차](../../robot_learning_workbench/src/robot_learning_workbench/robot/sdk_calibration.py) · [Scene 관측](../../robot_learning_workbench/src/robot_learning_workbench/robot/scene_observation.py)

**ROS 2와 정책 입력.** ROS 2 브리지는 rosbag2 SQLite의 메시지 저장 시각과 `Image`·`CameraInfo` 헤더의 카메라 시각을 따로 사용한다. 둘 다 나노초이며 `None`인 카메라 시각만 행 기준 시각으로 보완한다. 재생에서 빈 TF 메시지는 검증 실패로 남기고 노드와 ROS 컨텍스트를 정리한다. SimVLA V1·V2는 PyTorch에서 배치×뷰 마스크로 선택된 영상 특징만 원래 슬롯 순서로 언어 토큰 앞에 배치한다. `[False, True]`는 두 번째 카메라를 뜻하며, 첫 슬롯의 패딩은 토큰으로 들어가지 않는다. [ROS 2 브리지](../../adapters/ros2/rosbag_bridge.py) · [SimVLA V1](../../lerobot_policy_simvla/src/lerobot_policy_simvla/upstream/flow_v1.py) · [SimVLA V2](../../lerobot_policy_simvla/src/lerobot_policy_simvla/upstream/flow_v2.py)

### 2. 무슨 문제가 있었나

| 이슈 | 독립 판정 | 원인과 재현 |
| --- | --- | --- |
| `BUG-033` | **ACCEPTED** | 별도 Python에서 Builder 워커가 Workbench 모듈을 찾지 못했다. UI·시뮬레이션 extras에는 런타임에 직접 쓰는 Builder 의존성이 빠져 있었다. |
| `BUG-035` | **ACCEPTED** | 동시 복사 중 다른 작업의 `.copy-*` 파일이 동일 내용으로 선택되면 반환 직후 사라졌다. 디렉터리 열거와 파일 해시 계산 사이에 사라진 파일도 스캔을 중단시켰다. |
| `BUG-041` | **ACCEPTED** | 렌더 그룹의 리더 조기 종료와 저장 워커 초기화 지연을 실제 합성 프로세스로 재현했다. Stop 예외가 취소 ACK를 막거나 물리 효과를 `not_applied`로 표시하는 경우를 함께 수정했다. Physics renderer에는 Pose 전용 보정 API가 없음을 직접 워커 테스트로 확인했다. |
| `BUG-042` | **ACCEPTED** | SDK 연결 오류가 무조건 호출된 disconnect 오류에 가려졌다. 정수 카메라 인덱스와 같은 장치의 symlink가 동시에 선택됐고, 커널 잠금이 없는 가상 시리얼 포트는 다른 열기를 허용했다. |
| `BUG-052` | **ACCEPTED** | 점이 든 번호 경로의 반복, 회전 STL의 양자화로 인한 오거부, Scene 오류 타입 누출, ROS 2의 `0 ns` 덮어쓰기·빈 TF·초기화 정리, SimVLA 비연속 마스크 오류를 재현했다. |

### 3. 설계 의도와 트레이드오프

- **취소 의도와 실제 효과를 따로 기록한다.** Stop Event는 다음 Goal을 끊을 수 있지만 이미 SDK에 전달 중인 명령의 결과를 확정할 수 없다. 취소 ACK는 요청 처리를 증명하고 실제 hold·포트 종료는 별도 관측으로 확인한다. 아직 제어 스레드가 포트를 쓰고 있으면 종료 경로에서 동시에 disconnect하지 않는다.
- **초기화 실패에만 저장 풀 강제 종료를 적용한다.** 이 단계에는 저장 중인 사용자 캡처가 없다. 이미 시작·봉인된 캡처 작업의 정상 종료 및 복구 계약을 유지한다. Python 3.14 이전에는 공개 프로세스 풀 종료 API가 없어 해당 풀의 소유 프로세스 핸들을 사용한다.
- **커널 잠금과 SDK 오류의 의미를 보존한다.** 앱의 advisory lock에 더해 커널에서 추가 시리얼 열기를 제한한다. 연결 실패 후 포트 정리 오류도 기록하되 원래 연결 예외를 보존한다. 커널 잠금은 이미 열려 있는 외부 핸들을 끊는 기능이 아니다.
- **정밀도와 단위는 입력 스키마에 맞춘다.** STL 검사는 float32 반올림 범위만 반영하고, ROS 시계의 `0`과 누락을 구분한다. SimVLA는 카메라 선택에 사용한 마스크를 토큰 선택에도 적용한다. 정책 구조와 체크포인트 키는 유지한다.

### 4. 변경 전과 후의 흐름

| 경로 | 변경 전 | 변경 후 |
| --- | --- | --- |
| 실행 종료 | 초기화 타임아웃 → 저장 풀 무기한 대기, 또는 리더 종료 → 렌더 자식 누락 | 초기화 실패로 소유 워커 종료 → 나머지 장치 정리, 렌더 그룹 별도 정리 |
| 세션 취소 | SDK stop → ACK 또는 예외로 ACK 누락 | Stop Event → 요청 ACK → 정지 검증과 cleanup 결과 |
| Scene 검증 | 임시 사본 스캔, 고정 허용 오차, 타입 예외 누출 | 영구 경로만 스캔 → 입력 정밀도 범위 내 기하 검증 → 구조화된 Scene 오류 |
| ROS·정책 입력 | 값의 참·거짓으로 시계 선택, 카메라 순서의 앞부분 사용 | `None` 여부로 시계 선택, 마스크가 지목한 슬롯 사용 |

### 5. 핵심 개념

- **프로세스 그룹** — 여러 자식 프로세스에 함께 종료 신호를 전달하는 OS 단위다. 리더가 끝나도 자식이 남을 수 있다.
- **`flock`과 `TIOCEXCL`** — 하나는 같은 규칙을 쓰는 앱 간 파일 락이고, 다른 하나는 Linux 커널에서 시리얼 장치의 후속 열기를 제한하는 모드다.
- **볼록성 검사의 평면 거리** — 볼록 물체의 면 하나를 연장한 평면에서 다른 정점은 같은 쪽에 있어야 한다. 저장 정밀도가 만든 작은 부호 오차를 정량화해야 정상 메시를 거절하지 않는다.
- **뷰 마스크** — 카메라 슬롯을 남길지 표시하는 불리언 배열이다. 유효 뷰의 개수와 각 뷰의 위치가 모두 입력을 결정한다.

### 6. 면접 예상 질문과 30초 답변

**Q. 로봇에서 취소 ACK가 왔는데 실제 정지가 확인되지 않을 수 있나요?**

“ACK는 취소 요청을 처리했고 후속 Goal을 차단했다는 의미입니다. 이미 진행 중인 SDK 호출이나 hold readback은 별도로 확인합니다. 정지를 검증할 수 없으면 워커 종료 보고서에 실패와 `unknown`을 남기고, SDK가 아직 사용 중인 포트를 다른 스레드에서 동시에 닫지 않습니다.”

**Q. 일부 카메라가 누락될 때 SimVLA의 영상과 언어 입력은 어떻게 구성하나요?**

“뷰별 불리언 마스크로 실제 영상만 인코딩합니다. 배치에서 그 결과를 모을 때도 같은 마스크를 써서 원래 카메라 슬롯 순서를 보존합니다. 두 번째 뷰만 들어오면 그 토큰만 언어 앞에 놓입니다. CPU 테스트로 선택된 입력에만 그래디언트가 흐르는 것도 확인했습니다.”

**검증 범위.** 지정 7개 파일 171건과 신규 회귀 41건을 포함한 오프라인 집중 테스트 총 323건을 통과했다. 로컬 자식 프로세스와 Linux 가상 시리얼 포트, ROS 2 Humble 메시지 직렬화·SQLite 기록, MuJoCo 워커와 오프스크린 Qt를 사용했다. SimVLA는 CPU에서 합성 인코더로 두 버전의 마스크와 역전파를 검증했다. 실물 로봇과 Isaac Kit 실행, 실제 정책 체크포인트 추론은 이번 검증 범위 밖이다.

## P0-11 · Studio UI의 명령·종료·편집 복구

### 1. 구현 상세

**Qt와 장치 세션의 경계.** Studio는 PyQt6의 `QProcess`로 Backend를 실행하고, `SessionClient`의 80 ms `QTimer`가 R03 Run의 상태와 이벤트를 읽는다. Backend의 stdout은 JSON 응답에 쓰고 stderr의 진단은 별도 `log` 시그널로 보낸다. Real/Sim과 Scene Prepare의 연결 판정은 세션 이벤트를 읽으며 진단 문자열을 제어 승인에 사용하지 않는다. Worker가 terminal 상태를 기록하면 먼저 UI의 `running`을 내리고, 남은 캡처 목록과 ACK 이벤트는 그 뒤에 읽는다. Real/Sim의 카메라 시간은 ms 단위로 표시한다. 관절 시각 차이 `joint_skew_ms`가 없는 카메라는 수신 시각 정보만 보여준다. [세션 클라이언트](../../robot_learning_workbench/src/robot_learning_workbench/ui/session_client.py) · [Real/Sim 표시](../../robot_learning_workbench/src/robot_learning_workbench/ui/real_sim_page.py)

**창과 자원의 수명.** 종료 시작 시 목록 타이머와 Curation 재생을 멈추고, 각 활성 페이지에 한 번만 중단을 요청한다. 소유한 조회 프로세스에 `terminate()`를 호출한 뒤 1초 이후에도 남아 있으면 `kill()`할 수 있다. 장치 세션과 저장 프로세스에는 기존 완료 절차를 적용한다. 15초 동안 완료를 확인하지 못하면 창을 유지하고 조작을 복구한다. 재정합과 Object Library에서 Escape도 종료 경로를 거친다. 일회성 모달은 반환값을 읽은 뒤 `deleteLater()`를 예약한다. Object Library는 선택한 버전의 Manifest 경로와 표시할 프레임의 경로가 일치할 때만 썸네일을 갱신한다. [메인 창](../../robot_learning_workbench/src/robot_learning_workbench/ui/app.py) · [Object Library](../../robot_learning_workbench/src/robot_learning_workbench/ui/object_library.py)

**Recipe와 자동 저장.** Source 화면 선택기는 PyYAML이 기록한 토큰 범위로 빈 스칼라를 채우고 새 문서가 매핑으로 파싱될 때만 편집 버퍼를 교체한다. 디스크 저장은 UTF-8 텍스트를 `QSaveFile`에 쓴 뒤 `commit()`으로 반영한다. Scene Prepare 메모의 기존 650 ms debounce는 장치 보정이나 다른 파일 작업이 진행 중일 때 입력을 유지한다. 작업이 끝나거나 실패해 쓰기 경계가 다시 열리면 대기 중인 입력을 저장한다. SDK 팝업은 polling 슬롯이 빠져나온 뒤 열리며, Run ID와 prompt ID로 응답 대상을 확인한다. [Source 선택기](../../robot_learning_workbench/src/robot_learning_workbench/ui/source_settings.py) · [Recipe 편집기](../../robot_learning_workbench/src/robot_learning_workbench/ui/recipe_editor.py) · [Scene 입력](../../robot_learning_workbench/src/robot_learning_workbench/ui/session_page.py) · [장치 설정](../../robot_learning_workbench/src/robot_learning_workbench/ui/device_setup.py)

**Curation과 Pipeline.** 리뷰 워커의 JSON-line 요청은 `id`, `epoch`, `seek`, 프레임 번호를 전달한다. 영상은 기존 mmap Preview를 이용한다. JSON 응답을 해석할 수 없으면 현재 요청을 해제하고 대기 중인 최신 요청을 보낸다. 다른 요청 ID의 응답은 현재 요청을 해제하지 않는다. Curation의 편집 구간은 정수 `[start, end)`로 검사하고 잘못된 범위에서 재생을 멈춘다. 궤적 뷰는 에피소드 행의 객체 참조를 보관하고 프레임의 변환 메시가 달라질 때 표시 범위를 다시 계산한다. Pipeline의 Real Evaluation 결과는 물리 명령·관측 근거가 든 전용 리포트를 우선 검사한다. Source의 저장·폐기 명령은 ACK가 오기까지 같은 에피소드의 읽기 컨텍스트를 보존한다. [리뷰 클라이언트](../../robot_learning_workbench/src/robot_learning_workbench/ui/review_client.py) · [Curation](../../robot_learning_workbench/src/robot_learning_workbench/ui/curation.py) · [Pipeline](../../robot_learning_workbench/src/robot_learning_workbench/ui/workflow.py)

### 2. 무슨 문제가 있었나

| 이슈 | 독립 판정 | 현상과 원인 |
| --- | --- | --- |
| `BUG-036` | **ACCEPTED** | 코덱 진단이 error 슬롯을 타면 예약된 Teleop이 취소됐다. 창 닫기 재시도마다 취소 명령이 다시 발행됐으며 조회 프로세스가 종료되지 않으면 창도 계속 대기했다. |
| `BUG-037` | **ACCEPTED** | Escape에서 Object Library의 OpenGL 정리 슬롯을 거치지 않았다. 부모에 남은 모달과 고해상도 미리보기는 반복해서 쌓였다. 리뷰 스트림의 잘못된 JSON 한 줄 때문에 다음 프레임 요청을 보내지 못했다. |
| `BUG-038` | **ACCEPTED** | `scene:` 뒤에 공백 없이 값을 붙여 YAML 매핑을 깨뜨렸다. SDK 응답 창을 띄운 사이 Worker가 종료되면 이미 끝난 세션에 명령을 보내 UI에서 예외가 발생했다. |
| `BUG-053` | **ACCEPTED** | 메모 타이머가 일찍 멈춰 쓰기 차단 해제 뒤 저장이 다시 시작되지 않았다. 검사 Worker 시작 실패가 `busy`를 남겼고, Real Evaluation의 일반 카탈로그가 전용 리포트 처리를 가렸다. 카메라 시간의 `None`, 잘못 입력한 프레임 범위, 이전 메시의 경계 캐시, 다른 자산의 썸네일, Source 명령 거부 후 컨텍스트 손실도 확인했다. |

### 3. 설계 의도와 트레이드오프

- **요청 처리와 종료 확인을 구분한다.** 중단은 세션 채널을 통해 전달한다. UI의 제한 시간은 기다리던 창을 조작 가능한 상태로 되돌리는 기준이다. 아직 진행 중인 하드웨어 정지·저장 결과의 판정을 바꾸는 데 사용하지 않는다.
- **텍스트 편집과 저장은 각각 검증한다.** YAML에는 설명 주석과 들여쓰기가 있다. 선택기 변경은 가능하면 해당 스칼라만 바꾸고, 파싱에 성공한 문서를 편집기에 표시한다. 디스크 저장은 임시 파일 발행이 성공한 시점에만 UI에 저장 완료로 표시한다.
- **리뷰 복구에는 원래 요청 신원을 사용한다.** `id`는 어느 디코딩 요청의 응답인지, `epoch`는 어떤 에피소드 선택인지, `seek`는 어느 탐색 동작인지 구분한다. 요청을 다시 보낼 수 있게 열면서 이전 프레임이 현재 화면을 덮는 것도 막는다.

### 4. 변경 전과 후의 흐름

| 경로 | 변경 전 | 변경 후 |
| --- | --- | --- |
| Teleop과 앱 종료 | stderr → 오류 슬롯 → 예약된 제어 취소, 또는 닫기 재시도 → 중단 명령 반복 | stderr → 진단 로그, 닫기 → 중단 한 번 → 조회 프로세스 정리 → 실제 종료 확인 또는 창 복구 |
| 메모와 Recipe | 이동·장치 보정 → debounce 정지 → 저장 대기 고착, 또는 빈 YAML 값에 문자열 삽입 → 파싱 오류 | 입력 유지 → 쓰기 경계 복구 → 저장 재개, 또는 스칼라 변경 → 파싱 확인 → 원자적 파일 반영 |
| Curation | 깨진 응답 → 미완료 요청 유지 → 다음 프레임 미전송 | 깨진 응답 → 오류 표시 및 요청 해제 → 최신 프레임 요청 |
| 작업 결과 | 종료 확인 작업 시작 실패 → `busy` 고착 | 시작 실패 → 검증 실패 표시 → 조작 복구 |

### 5. 핵심 개념

- **Qt 시그널과 이벤트 루프** — 백그라운드 프로세스의 출력과 버튼 이벤트가 UI 슬롯으로 들어오는 통로다. 모달 창의 중첩 이벤트 루프에서는 호출이 돌아오기 전에 Worker 상태가 바뀔 수 있다.
- **멱등 중단** — 같은 활성 Run에서 이미 요청을 보냈으면 다시 누르거나 창을 여러 번 닫아도 새 명령을 보낼 필요가 없다. 전달 자체가 실패하면 다시 시도할 수 있다.
- **원자적 발행** — 읽는 쪽은 완성된 이전 파일이나 완성된 새 파일을 본다. 저장 중간에 일부만 쓰인 YAML이 실행 준비에 전달되는 것을 방지한다.
- **응답 상관관계** — 요청 번호로 각 응답을 원래 프레임 요청과 연결한다. 빠른 탐색과 이전 응답이 교차하더라도 올바른 에피소드만 화면에 반영한다.

### 6. 면접 예상 질문과 30초 답변

**Q. UI가 종료 중 멈췄을 때 어떤 프로세스를 강제로 종료하나요?**

“UI가 소유한 조회만 강제 종료 대상으로 삼았습니다. 장치와 데이터 저장은 명령 채널로 중단을 한 번 전달하고 실제 완료를 기다립니다. 정해진 시간 안에 확인되지 않으면 앱을 다시 조작할 수 있게 열어 둡니다. UI가 응답하는 것과 로봇 정지를 확인하는 것을 분리한 설계입니다.”

**Q. Curation에서 탐색 슬라이더를 빨리 움직이면 이전 영상이 왜 화면을 덮지 않나요?**

“리뷰 워커에는 동시에 요청 하나만 보냅니다. 이전 요청을 처리하는 동안에는 가장 최근 탐색 위치를 하나 보관합니다. 응답은 요청 번호와 에피소드·탐색 세대를 확인한 뒤에만 표시합니다. 해석할 수 없는 응답이 오면 해당 요청을 해제하고 최신 위치를 다시 보낼 수 있습니다.”

**검증 범위.** 오프스크린 Qt 집중 테스트 92건에 지정 두 범위 44건과 신규 회귀 22건이 포함됐다. 로컬 프로세스로 종료 지연과 읽기·쓰기 작업의 분리를 검증했고, Curation에 저장 영상 픽스처를 사용했다. OpenGL 자원 정리 호출은 대역 뷰포트로 확인했다. 실제 OpenGL 드라이버의 GPU 자원 회수, 실물 장치와 온라인 Agent 실행은 검증 범위 밖이다. 기존 두 테스트의 픽스처에 UI 요청 인자와 모델 그리퍼 한계를 각각 명시해 에러 직렬화와 원본 명령 보존을 검사했다.

## P1-01 · MuJoCo 렌더러 재사용과 기구학·충돌 검증 비용

### 1. 구현 상세

**렌더러의 소유권.** Source, Annotation, Datagen, Sim Eval은 각각 같은 `MjModel`로 여러 에피소드를 실행한다. 단일 환경에서는 실행 하나가 `RendererSlot`을 소유하며, 첫 프레임에 만든 `mujoco.Renderer`를 다음 에피소드에서도 빌린다. Live Source는 Leader 활성화 전에 카메라가 렌더되는지 확인하고 그 렌더러를 첫 에피소드에 이어 쓴다. 병렬 실행은 환경 번호별로 작업 스레드를 하나 고정한다. 해당 환경의 `MjData`, EGL 렌더 컨텍스트와 렌더러 정리가 같은 스레드에서 처리된다. Native 에피소드 발행은 기존 조정 스레드가 계속 담당한다. 카메라 RGB 변환은 공용 `camera_rgb()`를 통과하고, 각 에피소드의 영상과 태스크 상태는 해당 에피소드마다 생성한다. 지원 해상도와 기록 속도는 Side/Wrist 각각 640×480, 30 Hz다. [렌더러 소유권](../../robot_learning_workbench/src/robot_learning_workbench/engines/mujoco/rendering.py) · [Source](../../robot_learning_workbench/src/robot_learning_workbench/engines/mujoco/source.py) · [Annotation](../../robot_learning_workbench/src/robot_learning_workbench/engines/mujoco/annotation.py) · [Datagen](../../robot_learning_workbench/src/robot_learning_workbench/engines/mujoco/datagen.py) · [Sim Eval](../../robot_learning_workbench/src/robot_learning_workbench/engines/mujoco/evaluation.py)

**목표 자세와 물리 관측.** Source는 별도 `MjData`에 보정·한계 검사를 거친 6축 모델 라디안 목표를 넣고 `tool0`의 위치와 회전행렬을 구한다. 여기에는 FK만 필요하므로 `mj_kinematics()`를 호출한다. 실제 관측과 명령 적용은 기존 시뮬레이션 데이터에서 진행된다. Builder의 수동 물리 검증도 매 스텝 통합 후의 포즈 이력에는 FK를 사용한다. 시작과 마지막 접촉 검사는 전체 `mj_forward()`를 실행하고, 스텝 중 접촉력은 기존과 같이 `mj_step()`의 결과에서 읽는다. [Source 수집](../../robot_learning_workbench/src/robot_learning_workbench/engines/mujoco/source.py) · [Builder 물리 검증](../../real2sim_builder/src/real2sim_builder/validation.py) · [MuJoCo API](https://mujoco.readthedocs.io/en/3.3.7/APIreference/APIfunctions.html#mj-kinematics)

**IK와 메시.** Pinocchio는 전체 관절의 속도 공간으로 자코비안을 계산한다. DLS는 생성 시 얻은 5개 팔 축의 속도 인덱스만 열 선택에 사용하고, 자세 반복 전에 위치 한계와 활성 좌표 가중치를 한 번 읽는다. 방정식, 감쇠항, 오차 허용치와 클램프 순서는 동일하다. 배치 검증에서는 Manifest와 SHA를 확인한 로컬 좌표계의 삼각형에 대해 기존 볼록성과 닫힌 표면 검사를 실행한다. 역방향 변의 유무는 한 번 만든 집합에서 찾는다. [Pinocchio IK](../../robot_learning_workbench/src/robot_learning_workbench/generation/mimic.py) · [배치 메시](../../robot_learning_workbench/src/robot_learning_workbench/tasks/placement.py)

### 2. 무슨 문제가 있었나

| 이슈 | 독립 판정 | 확인 내용 |
| --- | --- | --- |
| `PERF-001` | **ACCEPTED** | 네 MuJoCo 단계 모두 에피소드마다 EGL/OpenGL 컨텍스트와 렌더러를 새로 만들었다. RTX 4060에서 동일한 Side/Wrist 8쌍 렌더에 1,842.5 ms가 들었고, 실행당 한 개를 재사용하자 267.5 ms가 걸렸다. RGB SHA-256은 동일했다. |
| `PERF-014` | **PARTIAL** | Source와 Builder의 FK 경로, 반복 IK 관절 검색, 충돌 메시의 선형 역방향 변 검색은 확인해 수정했다. Isaac 환경 리셋은 같은 감사 항목 안에서 P1-02가 맡는 경로다. |

| 국소 실측 | 이전 | 변경 후 | 수치 확인 |
| --- | ---: | ---: | --- |
| Source용 목표 FK 1회 | 25.35 μs | 5.50 μs | `tool0` 위치·회전 일치 |
| 12회 반복 IK 1회 | 0.393 ms | 0.268 ms | 관절값, 수렴 여부와 잔차 일치 |
| 1,000면 볼록 충돌 메시 검증 | 51.21 ms | 21.88 ms | SHA, 볼록성, 방향·폐곡면 검사 수행 |
| 4개 병렬 환경, 각 4회 Side/Wrist 렌더 | 3,359.0 ms | 924.4 ms | RGB 32장 해시 일치 |

렌더 수치는 저장된 V8 패키지에서 EGL 렌더 시간만 비교했다. 물리, 정책 추론, 영상 인코딩을 포함한 작업 전체 FPS에는 별도 계측이 필요하다.

### 3. 설계 의도와 트레이드오프

- **MuJoCo 상태는 환경마다 따로 둔다.** 카메라 컨텍스트의 수명만 실행까지 늘렸다. 에피소드별 카메라와 조명 위치는 여전히 현재 `MjData`에서 갱신한다. 스레드를 환경에 고정하므로 사용한 환경 수만큼 렌더러 메모리가 실행 종료까지 살아 있다.
- **관측에 필요한 계산을 유지한다.** FK로 대체하는 곳은 위치와 회전만 읽는다. 물체 접촉과 힘에 사용하는 연산 및 통합 스텝은 기존 경계를 따른다. 합성 블록과 지지면에서 300스텝의 포즈 이력, 접촉·침투·힘 보고서를 전체 `mj_forward()` 기준선과 대조했다.
- **반복 단계의 상수만 옮긴다.** IK의 자코비안 열과 한계, 메시의 변 집합은 미리 구성한다. 방정식의 해, 난수·시드, 제어 간격, 데이터 스키마, 보호된 모델·P2 입력은 기존 계약을 사용한다.

### 4. 변경 전과 후의 흐름

| 경로 | 변경 전 | 변경 후 |
| --- | --- | --- |
| 렌더 | 에피소드 시작 → EGL·Renderer 생성 → RGB → 컨텍스트 해제 | 환경 스레드 → 필요할 때 한 번 생성 → 에피소드마다 현재 상태로 RGB → 실행 끝에 소유 스레드에서 해제 |
| Source·Builder | 자세가 필요할 때 전체 `mj_forward()` | 자세에는 `mj_kinematics()` → 접촉 확인 지점에는 전체 업데이트 |
| IK·메시 | 반복마다 이름으로 축 검색, 변마다 목록 전체 탐색 | 자코비안 열 매핑 한 번 계산, 변 집합으로 역방향 확인 |

### 5. 핵심 개념

- **EGL 컨텍스트의 스레드 소유권** — 오프스크린 렌더에 쓰는 OpenGL 작업 상태를 어느 스레드에서 활성화하고 해제할지 정하는 규칙이다. 이 프로젝트는 환경 하나를 같은 스레드에 고정한다.
- **전진 기구학(FK)** — 관절 자세로부터 로봇 끝단과 링크의 위치·방향을 구한다. 힘, 속도, 접촉 솔버가 필요 없는 이미지 좌표나 목표 자세 계산에 사용한다.
- **감쇠 최소제곱(DLS)** — 로봇 끝단의 위치·회전 오차를 줄이는 관절 이동량을 추정한다. 감쇠항은 특이점 근처에서 관절 이동량이 커지는 것을 완화한다.
- **닫힌 삼각형 메시** — 경계가 열린 면이나 중복 변 없이 표면을 구성한다. 이 검사는 배치에 쓰는 충돌 메시에서 각 방향 변의 짝이 있는지 확인한다.

### 6. 면접 예상 질문과 30초 답변

**Q. 로봇 시뮬레이션에서 렌더러를 왜 환경별로 고정했나요?**

“같은 모델이 에피소드마다 GPU 메시와 텍스처를 다시 올리고 있었습니다. 환경별 렌더러를 한 번 만들고, EGL 생성·사용·해제를 같은 스레드에서 수행하도록 바꿨습니다. 에피소드마다 데이터와 태스크 초기화는 기존대로 진행합니다. RTX 4060에서 동일한 두 카메라 이미지 해시와 반복 렌더 시간 감소를 확인했습니다.”

**Q. `mj_forward()`를 FK로 줄여도 충돌 정보가 유지되는 이유는 무엇인가요?**

“목표 TCP나 표시용 물체 자세를 읽는 곳은 관절로부터 위치와 회전만 계산합니다. 거기만 전진 기구학으로 바꿨습니다. 접촉력은 실제 스텝 결과에서 읽고, 시작과 마지막 접촉 보고서는 전체 계산을 합니다. 300스텝 합성 접촉 실험에서 수정 전과 포즈 이력과 접촉 보고서가 동일했습니다.”

**검증 범위.** 지정 51건과 신규 회귀 4건을 포함한 집중 테스트 182건을 오프라인에서 통과했다. 실제 MuJoCo 렌더·스텝과 Native 발행, Pinocchio IK, 배치 메시 검사를 실행했다. RTX 4060의 별도 렌더 측정에서는 1·2·4개 환경에서 새 렌더러와 재사용 렌더러의 RGB가 일치했다. 역사적 B01 경로 재현 2건은 외부 원본 HDF5 누락으로 검증할 수 없었다. 실물 장치, Isaac Kit와 전체 작업의 FPS는 측정 범위 밖이다.

## P1-02 · Isaac 관측 전송과 에피소드 리셋

### 1. 구현 상세

Isaac Lab의 `ManagerBasedEnv`가 여러 환경의 PhysX 상태를 CUDA 텐서로 유지한다. Workbench의 Source, Annotation, Datagen, Sim Eval은 스텝 직전 `pre_step` 샘플의 상태와 Side/Wrist 640×480 RGB를 기록하거나 정책에 넘긴다. `post_step`과 에피소드 경계에서는 태스크 추적기에 필요한 상태와 접촉을 읽는다. `state.read_sample()`은 GPU의 동일 장치·dtype 필드를 묶어 호스트로 보내고, 받은 버퍼를 원래 모양의 NumPy 배열로 나눈다. CPU 경로는 원본과 독립된 배열을 복사한다. 샘플에 포함된 6축 관절 위치·속도의 순서는 Scene이 고정한 모델 순서이며 단위는 rad·rad/s다. 물체와 `tool0` 포즈는 로봇 베이스 기준, 접촉력과 선속도는 월드 기준이다. [Isaac 상태 관측](../../robot_learning_workbench/src/robot_learning_workbench/engines/isaac/state.py)

태스크 판정은 현재 `env_index`의 물체와 컨테이너만 선택한다. 컨테이너 로컬 좌표계로 물체의 8개 모서리를 변환하고 바닥·벽·입구와 비교한다. 모서리와 높이별 내경, 손목 카메라의 장착 오프셋은 상수이므로 해당 장치와 dtype에 맞춰 처음에 준비해 재사용한다. `placement_details()`는 GPU의 부동소수점 정밀도로 높이·반경·속도 조건을 비교한 뒤 작은 결과 벡터를 복사한다. PhysX 전체 상태의 유한성도 GPU에서 하나의 결과로 합쳐 읽는다. [태스크 샘플](../../robot_learning_workbench/src/robot_learning_workbench/engines/isaac/annotation.py) · [컵 배치 판정](../../robot_learning_workbench/src/robot_learning_workbench/tasks/pick_place.py) · [PhysX 검증](../../robot_learning_workbench/src/robot_learning_workbench/engines/isaac/mdp.py) · [카메라 장착 변환](../../robot_learning_workbench/src/robot_learning_workbench/engines/isaac/env_cfg.py)

### 2. 무슨 문제가 있었나

| 이슈 | 독립 판정 | 확인 내용 |
| --- | --- | --- |
| `PERF-002` | **ACCEPTED** | 후처리에서도 RGB를 복사했고, 환경 하나를 평가할 때 다른 환경의 모서리까지 계산했다. 각 태스크 조건과 유한성 결과를 읽을 때마다 CPU가 CUDA 스트림을 기다렸다. |
| `PERF-014` | **ACCEPTED · Isaac 범위** | Source, Datagen, 평가에서 이미 초기화한 환경에 배치를 쓰는 과정이 `env.reset()`을 다시 호출했다. MuJoCo와 공용 IK·충돌 메시 부분은 P1-01에서 다뤘다. |

RTX 4060의 16환경 합성 CUDA 입력에서 스텝 직전 샘플은 14.36 → 7.92 ms, 물리 스텝 후 샘플은 14.16 → 2.99 ms였다. 후처리 GPU→CPU 명시 복사는 256 → 16회, 전송량은 29,496,192 → 2,944바이트였다. 물리 스텝 후 유한성 판정은 5 → 1회로 줄었다. 16환경의 컵 판정은 5.07 → 4.52 ms였고 `bool()` 및 스칼라 읽기를 각 환경의 결과 벡터 한 번 복사로 합쳤다. 이 수치는 각 관측·판정 구간을 따로 잰 시간이다.

### 3. 설계 의도와 트레이드오프

- **RGB 관측 시점을 유지한다.** `pre_step`의 같은 픽셀과 내참값을 읽어 영상과 정책에 전달한다. 이후 태스크 상태만 읽을 때는 카메라 버퍼에 접근하지 않는다. 스냅샷은 다음 스텝에서 센서가 갱신되어도 값을 보유한다.
- **검사에 쓰는 연산 정밀도를 유지한다.** 컵 안착 조건은 원래 Torch dtype에서 평가하고 호스트에서는 이미 평가된 조건을 조합한다. 예를 들어 float32 속도 `0.03`은 float32의 한계 `0.03`과 같아 기존대로 엄격한 미만 조건을 통과하지 않는다.
- **이미 끝낸 리셋만 생략한다.** 같은 슬롯의 PhysX 초기화가 끝난 성공 경로에서 `reset_first=False`로 변환과 타깃을 반영한다. 데이터 검증, 좌표 변환, 모델 관절 한계, 상태 쓰기, `sim.forward()`와 관측 갱신 순서는 유지한다. SDK 부분 쓰기 후 롤백과 독립 재생은 전체 리셋을 수행한다. 벡터 실행에서 다른 슬롯은 기존 제어 상태를 보유한다. [Source](../../robot_learning_workbench/src/robot_learning_workbench/engines/isaac/source.py) · [Datagen](../../robot_learning_workbench/src/robot_learning_workbench/engines/isaac/datagen.py) · [Sim Eval](../../robot_learning_workbench/src/robot_learning_workbench/engines/isaac/evaluation.py)

### 4. 변경 전과 후의 흐름

| 경로 | 변경 전 | 변경 후 |
| --- | --- | --- |
| 물리 스텝 후 관측 | 모든 센서 읽기 → 상태·RGB를 필드별로 전송 → 태스크 평가 | 상태·접촉만 모으기 → dtype별 한 번 전송 → 태스크 평가 |
| 컵 판정 | 환경 하나 요청 → 전체 환경의 모서리 계산 → 조건마다 CPU 대기 | 해당 환경의 모서리 계산 → GPU에서 조건을 평가 → 결과 벡터 한 번 복사 |
| 에피소드 초기 배치 | 슬롯 리셋 → 배치 계산 → 슬롯 재리셋 → 쓰기·관측 확인 | 슬롯 리셋 → 배치 계산 → 쓰기·관측 확인 |

### 5. 핵심 개념

- **CUDA 동기화** — CPU가 GPU 결과를 즉시 읽으려면 GPU가 앞서 예약된 작업을 끝낼 때까지 기다린다. 작은 조건도 여러 번 읽으면 이 대기가 누적된다.
- **프레임 변환** — 블록 모서리를 컵의 로컬 좌표로 옮기면 월드에서 컵이 회전했더라도 같은 바닥·입구·내경 기준으로 안착을 판정할 수 있다.
- **에피소드 경계 상태** — 기록을 재생하기 전에 환경 슬롯, 로봇 관절 상태와 물체 포즈를 복구하는 초기 기준이다. 고정 로봇 베이스는 Scene의 포즈를 사용한다.

### 6. 면접 예상 질문과 30초 답변

**Q. 카메라 이미지와 성공 판정을 유지하면서 Isaac 실행 비용을 어떻게 줄였나요?**

“스텝 직전은 영상과 정책에 들어가는 관측이고 스텝 직후는 태스크 판정용입니다. 두 시점에서 모두 RGB를 읽던 경로를 나눴고, 상태 텐서는 dtype별로 묶어 CPU로 옮겼습니다. 컵 안착은 필요한 환경 하나에서 같은 float32 조건을 평가합니다. 16환경에서 스텝 후 복사량이 약 29.5MB에서 2.9KB로 줄었습니다.”

**Q. 에피소드 리셋을 줄이면 초기값이 달라질 수 있지 않나요?**

“리셋 직후 같은 환경에 배치를 적용하는 호출에서만 중복 리셋을 생략했습니다. 실제 상태 복원, 관절 한계와 Scene 베이스 검증, 쓰기 후 관측 확인은 유지합니다. 부분 쓰기 오류가 나면 전체 리셋으로 롤백합니다. 병렬 검증에서 지정된 슬롯에만 값을 쓰는지도 확인했습니다.”

**검증 범위.** `check.py` 지정 91건과 신규 회귀 8건을 포함한 오프라인 집중 테스트 210건을 통과했다. 합성 CUDA 입력의 기록 RGB·관절·코너·안착 판정 해시가 일치했다. 실제 `refit_001-cup-ids` 패키지는 읽기 전용으로 열고 Isaac 2환경에서 에피소드 2회·물리 8스텝을 실행했다. 리셋 호출이 4회에서 2회로 줄었고 두 환경의 관절·물체 상태와 카메라 내참값·자세 등 RGB 외 배열 384개가 정확히 일치했다. 같은 센서 버퍼를 두 구현으로 읽은 Side/Wrist 이미지 16장도 픽셀 단위로 일치했다. 별도 Kit 프로세스 간 RTX 렌더는 기준선끼리도 비트 단위로 재현되지 않았고 변경 후 한 번은 밝기 차이가 크게 관측됐다. 전체 에피소드 처리율과 장시간 롤아웃, 실물 로봇 실행은 검증 범위 밖이다.

## P1-03 · SimVLA 마이크로배치와 정책 추론 메모리

### 1. 구현 상세

SimVLA v1과 v2는 Side/Wrist RGB와 6축 상태를 한 시점에서 받는다. LeRobot 전처리기가 관절 상태와 행동을 정규화하고, 정책은 RGB를 백본의 해상도와 정규화에 맞게 변환한다. 두 입력 영상이 준비되면 `image_mask=None`으로 고정 뷰 구성을 전달해 `[B, V, C, H, W]`를 `[B×V, C, H, W]`로 펼친 뒤 영상 토큰을 프레임 순서대로 텍스트 토큰 앞에 붙인다. 유효 뷰가 서로 다른 실험 입력은 기존 마스크를 전달해 가변 길이 패킹을 쓴다. 토크나이저가 만든 입력 ID와 마스크는 CPU에서 문장과 최대 길이별로 최대 128개 보관한다. 정책 출력은 기존 LeRobot 후처리기를 거쳐 6축 절대 모델 라디안으로 복원된다. [SimVLA 정책](../../lerobot_policy_simvla/src/lerobot_policy_simvla/modeling_simvla.py) · [v1 흐름](../../lerobot_policy_simvla/src/lerobot_policy_simvla/upstream/flow_v1.py) · [v2 흐름](../../lerobot_policy_simvla/src/lerobot_policy_simvla/upstream/flow_v2.py)

LeRobot 0.4.1의 학습 루프는 체크포인트, 옵티마이저, 스케줄러를 소유한다. SimVLA 런처는 Accelerate의 DataLoader 자동 GPU 배치를 누적 학습에서만 끄고, 원본 샘플의 묶음을 CPU에 유지한다. 고정된 마이크로배치 경계마다 전처리, 순전파, 역전파를 수행한다. 에포크 끝의 짧은 배치가 묶음 중간에 들어가면 CPU에서 기존 경계로 재구성한다. 패딩을 제외한 유효 행동 행 수로 손실을 가중하고, 옵티마이저·스케줄러·EMA는 묶음마다 한 번 갱신한다. FP32 EMA는 그림자 가중치 용량이 CUDA 여유 메모리의 ¼ 이하인 경우 GPU에서 갱신하고, 용량이 부족하면 CPU 저장 방식을 사용한다. 체크포인트의 모델·옵티마이저·전처리기·EMA 파일 규격은 기존 그대로다. [SimVLA 학습 런처](../../lerobot_policy_simvla/src/lerobot_policy_simvla/train.py) · [LeRobot v0.4.1 학습 루프](https://github.com/huggingface/lerobot/blob/v0.4.1/src/lerobot/scripts/lerobot_train.py)

평가에서는 `execution.inference_device: cuda:0`처럼 추론 장치를 지정한다. 생략하면 체크포인트의 명시적 `inference_device`, 그 설정도 없으면 CPU를 쓴다. 학습 장치 설정은 별개다. ACT와 SmolVLA의 평가 인스턴스는 모델 가중치를 공유하면서 환경마다 프로세서와 액션 큐를 갖는다. ACT의 시간 앙상블 상태도 환경마다 새로 초기화한다. 진단 계측에서 모델 순전파가 있는 틱만 해당 CUDA 스트림에 이벤트를 기록한다. [로딩과 추론](../../robot_learning_workbench/src/robot_learning_workbench/learning/policy.py) · [오프라인 검증](../../robot_learning_workbench/src/robot_learning_workbench/learning/validate.py) · [PyTorch CUDA Event](https://docs.pytorch.org/docs/2.7/generated/torch.cuda.Event.html)

### 2. 무슨 문제가 있었나

| 이슈 | 독립 판정 | 확인 내용 |
| --- | --- | --- |
| `PERF-003` | **ACCEPTED** | 모든 뷰가 유효해도 GPU 불리언 인덱싱과 샘플별 토큰 패킹이 실행됐다. 반복적인 손실 스칼라 읽기와 CPU EMA 복사가 학습 스텝을 가로막았다. 누적 배치의 이미지 전체가 GPU에 동시에 적재됐다. |
| `PERF-004` | **ACCEPTED** | ACT·SmolVLA 추론과 Offline Validation은 CPU를 강제했다. 평가 슬롯마다 모델 전체를 복사했고, 계측용 장치 전체 동기화가 전처리 및 액션 큐 읽기에도 호출됐다. |
| `PERF-017` | **PARTIAL** | RTX 4060에서 저장된 실제 ACT 모델과 합성 640×480 RGB를 사용했다. 4환경 동시 요청의 순전파 p95는 개별 실행 73.72 ms, 같은 틱을 묶어 실행하면 63.16 ms였다. 30 Hz 주기인 33.33 ms를 넘었고 최대 행동 차이는 0.0000852 rad였다. 비동기 물리 슬롯을 기다리게 하는 배치 큐는 추가하지 않았다. UI 항목은 P1-07 범위다. |
| `PERF-018` | **PARTIAL** | 같은 명령 문장을 여러 번 토크나이즈하던 경로를 확인하고 캐시를 적용했다. 카메라 왜곡 맵의 재사용은 이번 정책 태스크의 대상 밖이다. |

| RTX 4060 측정 구간 | 변경 전 | 변경 후 |
| --- | ---: | ---: |
| 두 카메라 합성 학습 입력, 8행 × 누적 4회 추가 VRAM | 225.0 MiB | 56.3 MiB |
| 같은 합성 입력의 학습 업데이트 중앙값 | 117.04 ms | 22.74 ms |
| 64 MiB FP32 EMA 업데이트 중앙값 | 25.48 ms | 1.74 ms |
| 실제 ACT, 4개 평가 복제본의 워밍업 후 GPU 할당량 | 1,031.9 MiB | 238.6 MiB |

### 3. 설계 의도와 트레이드오프

- **수치와 순서를 유지한다.** 고정 뷰 경로에서는 이미 알고 있는 뷰 수로 토큰 길이를 계산한다. 가변 마스크는 기존 동작과 검증을 유지한다. 에포크 끝에서도 같은 묶음과 잘라내기 순서를 사용해 Flow Matching의 난수 소비 순서를 보존한다.
- **학습 데이터의 GPU 수명만 줄인다.** 패딩되지 않은 토큰 수를 CPU의 마스크에서 계산한다. 역전파가 끝난 마이크로배치의 참조를 버리고 다음 배치를 올린다. EMA를 GPU에 둘 때는 그림자 가중치 크기만큼 상주 메모리가 추가된다. 64 MiB 측정에서는 정확히 그만큼 늘었으며, 여유가 작은 환경은 CPU EMA 비용을 여전히 지불한다.
- **제어 시퀀스를 분리한다.** 정책 계산용 가중치와 환경별로 갱신되는 액션 이력이 섞이지 않게 한다. 레거시 Recipe는 기존 기본 장치를 유지한다. 명시적으로 추론 장치를 변경한 경우 평가 재개 계약에 그 장치가 포함된다. 새 배칭으로 정책 호출 시점이나 기존 행동값을 바꾸지 않는다.

### 4. 변경 전과 후의 흐름

| 경로 | 변경 전 | 변경 후 |
| --- | --- | --- |
| 학습 | 배치들을 결합 → 전부 전처리·GPU 적재 → 순전파별 손실 읽기 | CPU에서 묶음 구성 → 한 배치씩 전처리·역전파 → 옵티마이저 스텝 끝에서 손실·그래디언트 노름 읽기 |
| 영상·언어 | 전체 유효 마스크 생성 → 유효 뷰 동적 선택 → 샘플별 패킹 → 매번 토크나이즈 | 고정 카메라 순서로 펼치기 → 영상 토큰 뒤에 캐시된 텍스트 토큰 연결 |
| 평가 | 환경마다 모델 복사 → 전처리·순전파·큐 읽기에서 전체 CUDA 장치 대기 | 모델 공유 → 환경별 큐·프로세서 → 순전파 진단만 해당 스트림 이벤트 대기 |

### 5. 핵심 개념

- **그래디언트 누적** — 작은 배치마다 기울기를 계산하고 여러 배치의 합으로 한 번만 가중치를 갱신한다. 시퀀스의 패딩 행은 여러 배치에 나뉘어 있어도 손실 기여분에서 제외한다.
- **EMA** — 학습 가중치를 곧바로 배포하는 대신 이전 가중치의 지수이동평균을 따로 저장한다. 이 프로젝트는 v2의 선택 기능이며 체크포인트 구성에 따라 추론에 적용한다.
- **CUDA 스트림 이벤트** — 한 CUDA 큐의 작업 완료 지점을 표시한다. 정책 순전파를 측정할 때 다른 CUDA 작업까지 완료되기를 기다리는 비용을 줄인다.
- **액션 청크와 큐** — 모델이 미래 여러 스텝의 6축 행동을 한 번에 예측하고, 환경은 자기 큐에서 한 스텝씩 꺼낸다. 시뮬레이션 환경마다 큐의 소비 시점과 리셋 시점이 다를 수 있다.

### 6. 면접 예상 질문과 30초 답변

**Q. 그래디언트 누적을 이미 쓰고 있는데도 VRAM이 왜 많이 들었나요?**

“역전파는 작은 배치로 나뉘어 있었지만, 두 카메라 영상은 누적할 배치 전체를 먼저 GPU에 올렸습니다. CPU에서 순서와 패딩 정보를 관리하고, 한 마이크로배치씩 전처리와 역전파를 실행하도록 변경했습니다. RTX 4060에서 해당 입력의 추가 VRAM이 225 MiB에서 56 MiB로 줄었고, 비교한 손실과 업데이트된 가중치는 일치했습니다.”

**Q. 병렬 평가에서 모든 작업을 배치하면 더 빠르지 않나요?**

“ACT의 동시 시작 입력을 배치하는 방식도 실측했습니다. 처리 시간은 줄었지만 4환경에서 제어 주기를 여전히 넘었고, 모델 출력에 작은 수치 차이도 있었습니다. 환경들이 서로 다른 시점에 행동 큐를 비우기 때문에 온라인 배치에는 대기 비용도 생깁니다. 이번에는 가중치를 공유하면서 슬롯별 행동 이력을 격리해 메모리부터 줄였습니다.”

**검증 범위.** 지정 30건과 신규 회귀 9건을 포함한 오프라인 집중 테스트 87건에서 마스크·텍스트 패딩, 액션 큐와 시간 앙상블, 레시피 장치 지정과 재개 지문을 확인했다. 실제 `red_to_cup_50_lerobot`의 첫 에피소드를 읽기 전용으로 열어 소형 SigLIP과 액션 헤드를 넣은 SimVLA v2 검증 모델을 CUDA에서 학습했다. 저장한 1스텝 체크포인트를 불러와 2스텝까지 진행한 결과, 이전 구현과 비교해 모델 텐서 55개, FP32 EMA 텐서 34개 및 `[1, 2, 6]` 액션 청크가 정확히 일치했다. 이 소형 실험의 재개 피크 VRAM은 102.8 → 60.6 MiB였다. ACT의 GPU 수치는 실제 체크포인트에 합성 영상을 입력해 얻었다. 공식 전체 크기의 SimVLA 학습, 물리 루프를 포함한 평가 전체 FPS, 실물 장치 실행은 검증 범위 밖이다.

## P1-04 · Teleop 신원 검사, 프리뷰, 진행 기록 쓰기

### 1. 구현 상세

Teleop 제어 스레드는 Leader의 원시 엔코더와 Follower의 피드백을 읽고, Precision으로 변환한 6축 모델 라디안 목표를 Follower의 가용 관절 범위와 현재 자세 주변의 안전 범위에 맞춘다. SDK 정규화와 정수 엔코더 양자화가 끝난 뒤 목표를 보낸다. 활성화에서는 보정 파일 바이트의 SHA-256과 SDK 보정 레지스터를 검증한다. 활성 틱은 USB serial·VID·PID를 현재 포트에서 확인하고, 보정 파일은 장치 번호·inode·크기·mtime·ctime으로 변경을 확인한다. 변경되면 즉시 파일을 다시 해싱한다. 메모리의 승인된 Precision과 모터 스펙은 현재 값과 대조한다. Leader는 읽기 전, Follower는 목표 인코딩 직전에 검사한다. [Teleop 제어](../../robot_learning_workbench/src/robot_learning_workbench/robot/supervised.py) · [장치 검증](../../robot_learning_workbench/src/robot_learning_workbench/robot/devices.py) · [pySerial Linux 포트 정보](https://pyserial.readthedocs.io/en/latest/tools.html#serial.tools.list_ports.comports) · [Python 파일 메타데이터](https://docs.python.org/3.11/library/os.html#os.stat_result.st_ctime_ns)

카메라 스레드는 재사용될 수 있는 SDK 배열에서 원본 640×480 RGB uint8을 한 번 복사해 읽기 전용 바이트로 소유한다. Scene Prepare와 Real/Sim 관측은 배열을 공유하고, 패킷의 수신 시간과 시퀀스는 독립된 메타데이터로 전달한다. 캡처와 기존 호출자가 기본 `nearest()`를 쓰면 수정 가능한 독립 배열을 받는다. Sim 렌더 자식은 실시간 이미지를 카메라 이름·세대·해상도가 포함된 PPM 슬롯으로 원자적으로 교체하고, 부모가 헤더와 RGB 길이를 대조한다. 실제 Pair는 기존 PNG·SHA-256 계약으로 저장하고 다시 검사한다. [렌더 IPC](../../robot_learning_workbench/src/robot_learning_workbench/robot/render_transport.py) · [렌더 워커](../../robot_learning_workbench/src/robot_learning_workbench/robot/render_worker.py)

워커는 `episode_id`, `env_index`, `tick`을 매 프레임 메모리에 반영한다. 환경별 시도 집계의 스냅샷을 Run 전체 250ms 창으로 발행한다. 이벤트 JSONL, 인덱스, `run.json`은 발행된 순서대로 저장한다. 새 에피소드의 첫 상태, Annotation의 수동 스텝, 결과 커밋, 명령 ACK와 종료는 진행률 창을 기다리지 않는다. [Worker 이벤트](../../robot_learning_workbench/src/robot_learning_workbench/run.py)

### 2. 무슨 문제가 있었나

| 이슈 | 독립 판정 | 확인 내용 |
| --- | --- | --- |
| `PERF-005` | **PARTIAL** | 메모리 SDK 180틱에서 Follower 신원 검사가 중복 실행됐고, 파일과 Precision 전체 해시를 반복했다. 선택한 USB 포트를 매번 검사하는 것은 이전 안전 검증의 요구라 시간 캐시를 도입하지 않았다. 전체 장치 탐색은 변경 전에도 활성 틱에 없었다. |
| `PERF-013` | **ACCEPTED** | 각 환경이 250ms 제한을 따로 적용해 16환경에서 반복 상태만 초당 64건을 저장했다. 같은 시간창을 공유하는 집계로 줄였다. |
| `PERF-015` | **ACCEPTED · 카메라와 프리뷰 범위** | 관측 배열을 꺼낼 때마다 다시 복사했고, Sim 임시 프리뷰를 파일 해싱과 이미지 디코딩까지 거쳐 읽었다. 저장 Dataset I/O는 P1-05에 포함된다. |

| 병목 구간 | 변경 전 | 변경 후 |
| --- | ---: | ---: |
| 메모리 SDK Teleop 180틱 중앙값 | 1.022 ms | 0.437 ms |
| 동일 Teleop 구간의 보정 파일 읽기·선택 포트 확인 | 540회·540회 | 0회·360회 |
| 16환경의 안정 구간 진행률 `fsync` | 256회/초 | 16회/초 |
| 카메라 버퍼에서 640×480 RGB 한 장 획득 중앙값 | 0.0228 ms | 0.0033 ms |
| 두 개의 합성 640×480 RGB 프리뷰 발행 중앙값 | 23.65 ms | 1.99 ms |
| 같은 프리뷰를 부모가 읽는 구간 중앙값 | 6.68 ms | 0.93 ms |

Teleop 원시 목표와 중복 전송 억제 결과, 매 틱 명령 컨텍스트, 전송된 RGB의 해시는 전후 일치했다. MuJoCo 집중 테스트에서 Follower 자세를 반영한 Side/Wrist 프리뷰와 네 이미지의 Pair 저장을 검증했다. 시간은 메모리 SDK와 합성 영상, 로컬 임시 저장소를 사용한 측정값이다. 실물 USB나 카메라 포트는 열지 않았으며 Isaac은 워커 설정과 프리뷰 계약만 검증했다.

별도 점검에서 `test_offline_commands.py`의 네 테스트가 실패했다. 변경 전과 후 모두 모의 Prepare 결과에 모터 파일의 `files` 지문 또는 Scene의 `cameras` 정의가 빠져 같은 위치에서 실패했으며, 이번 변경의 검증 범위는 실제 입력 스키마를 사용하는 제어·관측 테스트로 한정했다.

### 3. 설계 의도와 트레이드오프

- **장치 교체는 현재 검사에서 차단한다.** 변경되지 않은 파일의 경우 메타데이터 확인으로 반복 해싱을 피한다. 파일 경로가 교체되거나 크기와 수정 시간을 보존한 채 내용이 바뀌어도 재검증한다. 매틱 USB 확인, 목표의 정수 인코딩과 안전 한계, Age·deadline 확인은 모두 구동 경계에 남는다.
- **프리뷰는 완성된 슬롯만 읽는다.** PPM은 더 많은 바이트를 저장할 수 있지만 로컬 읽기에서 PNG 압축·해제 비용을 줄인다. 세대가 다르거나 파일 길이가 맞지 않으면 해당 프리뷰를 건너뛰고 다음 발행을 받는다. 저장 Pair는 기존 바이트 해시로 읽는다.
- **현황과 명령의 영속성을 분리한다.** 화면의 반복 진행률은 여러 환경을 한 번에 발행할 수 있다. 명령 타겟은 화면에 마지막으로 저장된 틱 대신 최신 메모리 컨텍스트로 검증한다. 승인·중단·커밋과 에피소드의 경계 기록은 기존대로 즉시 남긴다.

### 4. 변경 전과 후의 흐름

| 경로 | 변경 전 | 변경 후 |
| --- | --- | --- |
| Teleop | Leader/Follower 검사 → 피드백 → Follower 재검사 → Goal | Leader 검사 → 피드백 → Follower 최신 검사·인코딩 → Goal |
| 프리뷰 | SDK 배열 복사 → 선택 시 복사 → Sim은 PNG·SHA 검사 후 디코딩 | 소유 RGB 공유 → Sim은 세대·길이 확인 후 RGB 버퍼를 뷰로 읽기 |
| 멀티 환경 진행 | 환경별 시간창 → 환경별 이벤트·인덱스·Run 쓰기 | 매 틱 환경별 컨텍스트 갱신 → 전역 시간창 → 전체 환경 스냅샷 한 번 발행 |

### 5. 핵심 개념

- **파일 신원과 SHA-256** — inode·크기·시각 메타데이터는 파일 변경을 감지하는 데 사용한다. 승인된 바이트와 동일한지 확인하는 기준은 SHA-256이다.
- **읽기 전용 프레임 소유권** — SDK가 원래 배열을 재사용하더라도 저장한 픽셀은 독립 바이트를 참조한다. 여러 소비자가 그 픽셀을 공유해도 서로 수정할 수 없다.
- **세대 번호** — 두 개 슬롯을 반복 사용해도 현재 결과가 어떤 프레임인지 구분한다. 자식과 부모가 서로 다른 세대를 읽으면 그 프레임을 폐기한다.
- **`fsync`와 텔레메트리** — `fsync`는 OS 캐시의 데이터를 저장 장치에 반영할 때까지 기다린다. 여러 환경의 진행률을 한 번에 발행하면 이 대기 횟수를 줄일 수 있다.

### 6. 면접 예상 질문과 30초 답변

**Q. 실시간 제어를 빠르게 하면서 장치가 바뀌었는지 어떻게 확인했나요?**

“같은 Follower를 틱 안에서 두 번 검증하던 부분을 목표 인코딩 직전 한 번으로 정리했습니다. 매번 USB serial과 모터 구성을 확인하고, 보정 파일은 inode와 나노초 시각을 비교합니다. 파일이 달라지면 SHA를 다시 검증해서 명령 전에 차단합니다. 메모리 장치 180틱에서 원시 목표와 중복 전송 억제 결과가 이전과 정확히 같았습니다.”

**Q. 로그를 줄였는데 Pause나 Stop이 늦어지지 않나요?**

“화면에 보여주는 반복 진행률만 250ms 단위로 묶었습니다. 환경·에피소드·틱의 최신 값은 매 프레임 메모리에 갱신하고 명령 확인은 이 창을 기다리지 않습니다. ACK, 첫 에피소드 상태와 커밋·종료도 각 시점에 저장합니다.”

## P1-05 · Native 발행, LeRobot 영상 탐색, 품질 검사 I/O

### 1. 구현 상세

Source Demo·Annotation·Datagen·Sim Eval이 에피소드를 저장하면 `NativeSegment`가 Isaac Lab의 공식 HDF5 handler를 닫고, `data.hdf5`의 그룹과 샘플 수를 대조한다. 진행 중인 파일은 `.staging/`에 두고, `segment.json.gz`와 MP4의 저장을 확인한 뒤 `segments/`로 원자적으로 옮긴다. `NativeRun`은 `flock`으로 소유한 실행에 한해 첫 발행 통지에서 검증된 세그먼트를 읽어 인덱스를 만든다. 이후 새 세그먼트의 시도·성공·실패 건수와 canonical JSON 바이트를 증분 반영한다. 병렬 환경이 번호 순서와 다르게 완료되면 앞선 환경이 끝나는 동안 재정렬 가능한 꼬리만 유지하고, 정렬된 순서대로 SHA-256을 이어서 계산한다. `episode_committed`의 JSON 필드는 기존과 같으며 독립 로드·Prepare·종료 검증은 공식 카탈로그 로더를 사용한다. [Native 발행](../../robot_learning_workbench/src/robot_learning_workbench/data/native.py) · [발행 이벤트](../../robot_learning_workbench/src/robot_learning_workbench/data/publication.py)

LeRobot v3의 영상 선택에는 `from_timestamp`와 선택 범위 `[start, stop)`가 쓰인다. 시간 격자를 확인할 수 있는 영상은 PyAV의 stream time base 단위로 앞선 키프레임에 seek한다. 프레임의 PTS로 원하는 시작점을 찾고 기존과 같은 프레임만 선택해 LeRobot 공식 RGB 통계를 계산한다. 메타데이터나 PTS가 seek 경로의 조건에 맞지 않으면 기존 순차 ordinal 판정으로 읽는다. 원본 영상 파일을 재인코딩하지 않는다. [LeRobot 변환](../../robot_learning_workbench/src/robot_learning_workbench/data/lerobot.py) · [PyAV InputContainer.seek](https://pyav.org/docs/stable/api/container.html#av.container.InputContainer.seek)

HDF5 분석은 에피소드의 `data/demo_*` 그룹을 열린 파일에서 공유한다. 선택 프레임은 `obs/timestamp`(초), `obs/policy/joint_pos`와 `joint_targets`(6축 모델 rad), 선택적 EEF·물체 4×4 자세(robot base, m) 등에서 같은 범위로 슬라이스한다. 검토 화면은 재생과 그래프에 같은 핸들과 LeRobot 원본 로더를 쓰며 Validation과 LeRobot 변환도 각 에피소드의 관련 필드를 같은 핸들에서 읽는다. 품질 계산은 NumPy로 2,048프레임 단위의 속도·가속도를 계산하며 블록 사이에 마지막 위치·속도를 이어 붙인다. [데이터 검토](../../robot_learning_workbench/src/robot_learning_workbench/data/review.py) · [품질 지표](../../robot_learning_workbench/src/robot_learning_workbench/data/quality.py)

### 2. 무슨 문제가 있었나

| 이슈 | 독립 판정 | 원인 |
| --- | --- | --- |
| `PERF-006` | **PARTIAL** | 커밋 통지 생성, 워커 통지 검증, Sim Eval 요약에서 전체 카탈로그가 중복 로드됐다. 기존 구현이 재계산한 SHA-256은 메타데이터이며 MP4는 존재와 크기를 확인했다. |
| `PERF-007` | **ACCEPTED** | 학습 데이터 변환에서 선택 구간이 뒤쪽이어도 MP4를 처음부터 디코딩했다. |
| `PERF-015` | **ACCEPTED · 데이터 범위** | 검토 그래프, 품질, 검증, 변환이 같은 HDF5 필드를 개별적으로 열었고 품질 지표를 매 프레임 Python에서 계산했다. |

| 변경 전후 실측 | 변경 전 | 변경 후 |
| --- | ---: | ---: |
| 로컬 합성 Sim Eval 발행 60건에서 기존 HDF5 열기 | 5,490회 | 1회 |
| 위 발행 루프 중앙값 | 86.21 ms | 42.46 ms |
| `red_to_cup_50_lerobot`의 368프레임 Side 영상에서 끝 32프레임 추출 | 368프레임 디코드 · 210.80 ms | 118프레임 디코드 · 152.85 ms |
| `red_to_cup_1_20ep`의 Source 380프레임 품질 분석 | HDF5 5회 · 5.28 ms | HDF5 1회 · 1.48 ms |

영상 구간의 시작·끝 시각과 RGB 통계 SHA가 일치했다. 실사용 Source의 정지 비율, RMS jitter, 첫 물체 위치가 일치했다. 별도 합성 데이터의 4,224프레임 Trim을 scalar 기준과 대조해 float32·float64의 품질 지표와 경계 연결을 확인했다. 품질 지표는 보고용이며 기존 성공 결과와 Train/Val 계보는 바꾸지 않는다.

별도 레거시 확인에서는 같은 파일시스템에 둔 격리 픽스처를 사용했다. 기존 코드와 변경 코드 모두 45건이 통과했고, 저장소 외부 역사 샘플이 사라졌거나 계보가 비어 있는 동일한 16건이 실패했다.

### 3. 설계 의도와 트레이드오프

- 발행 도중에는 같은 writer가 이미 검증한 결과를 재사용한다. 수신한 일반 이벤트, 독립 카탈로그 조회, 무결성 검사와 종료 확인은 디스크를 검증한다. 발행 포맷이나 해시 정의는 유지하며, 순서가 밀린 구간은 앞선 에피소드가 정리될 때까지 메타데이터를 메모리에 둔다.
- 정확한 CFR 시간 격자가 확인된 구간만 빨리 건너뛴다. 키프레임 간격이 길면 seek 뒤에도 여러 프레임을 디코딩한다. 구간을 처음부터 읽는 경우의 속도는 기존과 비슷할 수 있다.
- 읽기 핸들은 작업 범위 안에서만 공유한다. 영구 캐시를 만들지 않으므로 대화상자를 닫거나 작업 중간에 예외가 나면 리소스를 해제할 수 있다.
- 벡터화 시 프레임별 차분 산식과 임계값을 유지했다. RMS처럼 합을 이용하는 지표는 NumPy의 합산 순서 때문에 부동소수점 끝자리 반올림이 달라질 수 있다.

### 4. 변경 전과 후의 흐름

| 경로 | 변경 전 | 변경 후 |
| --- | --- | --- |
| 발행 | 새 세그먼트 봉인 → 기존 HDF5와 메타데이터 재스캔 → 이벤트·요약 | 새 세그먼트 봉인 → 소유 인덱스에 새 데이터만 추가 → 같은 이벤트·요약 |
| MP4 | 첫 프레임부터 디코드 → 선택 구간까지 버리기 → 통계 | 앞선 키프레임으로 seek → PTS로 구간 확인 → 동일 통계 |
| 분석 | 필드마다 HDF5 열기 → 프레임 단위 Python 계산 | 에피소드당 한 핸들 → 같은 범위 슬라이스 → 블록 단위 NumPy 계산 |

### 5. 핵심 개념

- **증분 SHA-256** — 앞부분까지 계산한 해시 상태를 유지한 채 새 바이트를 더한다. 실행 중 결과도 기존과 같은 canonical JSON 순서로 검증할 수 있다.
- **CFR·PTS** — CFR은 일정한 프레임 간격이며 PTS는 개별 프레임의 표시 시각이다. seek로 가까운 곳에 간 뒤 PTS를 확인해야 블록이 움직이던 정확한 프레임을 고를 수 있다.
- **HDF5 hyperslab** — 파일 전체를 로드하지 않고 원하는 행·열만 읽는 방법이다. Trim의 원본 프레임 번호를 유지한다.
- **블록 경계 차분** — 전 블록의 마지막 샘플과 다음 블록의 첫 샘플 사이도 하나의 시간 간격이다. 이를 유지해야 정지 비율과 가속도 RMS가 달라지지 않는다.

### 6. 면접 예상 질문과 30초 답변

**Q. 기존 Dataset 지문을 유지하며 반복 발행을 어떻게 빠르게 했나요?**

“Native에서는 저장이 완료된 세그먼트가 불변입니다. writer가 첫 카탈로그를 검증한 뒤 세그먼트가 봉인될 때마다 새 건만 집계하고 SHA 상태에 반영합니다. 실행은 병렬이어도 세그먼트 이름 순서를 맞춰 같은 파일을 독립 로드할 때와 같은 지문을 냅니다. 60건 실험에서 반복 HDF5 열기가 5,490회에서 1회로 줄었습니다.”

**Q. 비디오와 관절을 함께 읽을 때 프레임이 틀어지지 않는 이유는 무엇인가요?**

“영상은 앞선 키프레임부터 복호화하되 저장된 PTS와 요청 구간을 대조합니다. 영상의 시간 근거가 맞지 않으면 순차 경로에서 기존 규칙으로 읽습니다. 관절·물체는 같은 에피소드 그룹 안에서 정해진 행 구간을 읽습니다. 실제 LeRobot 영상 통계와 Trim된 품질 지표로 프레임 범위를 대조했습니다.”

## P1-06 · Builder 작업공간, 정합 렌더, 패키지 검증 I/O

### 1. 구현 상세

Scene Agent는 동결 입력의 SHA-256을 별도 경로에서 검증한다. 재개 안내와 제작 결과를 수집할 때는 Python의 `os.walk`에서 작업공간 최상위의 `inputs/`와 `preview/`를 가지치기해 결과 파일만 해싱한다. 심볼릭 링크와 다른 파일의 하드링크는 기존 소유권 검사를 거친다. Codex CLI의 표준 출력은 임시 파일에 들어온다. `os.pread`로 한 번에 읽은 JSONL을 순서대로 해석하고, 허용된 메타데이터만 `events.json`에 원자적으로 쓴다. 세션 식별자 콜백은 이벤트를 읽을 때 바로 호출되고, 시작·종료와 예외 경로도 상태를 저장한다. [작업공간](../../real2sim_builder/src/real2sim_builder/agent_workspace.py) · [CLI 이벤트](../../real2sim_builder/src/real2sim_builder/codex_cli.py)

MuJoCo 비교 렌더는 호환되는 카메라 구성을 공유하며 묶음 안에서 자세를 갱신한다. 깊이와 마스크 요청은 RGB 워밍업 없이 각 native 버퍼를 받는다. MuJoCo의 지오메트리 번호와 Isaac의 semantic ID는 관측 렌즈 격자에 프레임당 한 번만 `cv2.remap`으로 옮긴다. nearest-neighbor와 빈 배경 ID를 써서 물체 사이의 레이블을 섞지 않는다. ROS 2와 정합 반복은 URDF의 부모·자식 순서, joint 원점과 단위 축을 먼저 준비한다. FK 입력은 회전축 rad와 직선축 m이고 결과는 링크별 4×4 변환이다. 장치 보정은 작업 단위의 MuJoCo 모델과 `MjData`를 공유하며 중력 처짐을 평가할 때 현재 베이스 회전을 전달한다. 고정 관측 실루엣의 SciPy `cKDTree`는 새 후보를 렌더할 때도 재사용한다. [FK와 정합](../../real2sim_builder/src/real2sim_builder/calibration/geometry.py) · [관측 보정](../../real2sim_builder/src/real2sim_builder/capture.py) · [ROS 2 내보내기](../../adapters/ros2/export_episode.py)

Capture 여러 건이 같은 출발 Revision을 쓰면 검증한 Package와 Rig를 선택 작업 안에서 공유한다. 각 행은 여전히 자체 sealed RGB, q, 매니페스트, 조인트 순서와 mapping을 검증한다. Scene의 볼록성은 SHA로 식별한 메시의 면·정점을 NumPy로 나누어 계산한다. Manifest 로더는 SHA를 확인한 `scene.json`, `calibration.json`과 파일 기반 보정 파라미터의 바이트로 파싱까지 수행한다. Workbench 실행 요청은 외부 참고 Evidence를 `unchecked`로 두고 모든 Manifest 파일, 내부 의존성, 필요한 Calibration을 검증한다. 정식 검사로 패키지를 열면 외부 Evidence 상태도 계산한다. [Refit 입력 검증](../../real2sim_builder/src/real2sim_builder/automation.py) · [Scene 패키지 로더](../../scene_contract/src/scene_contract/package.py)

### 2. 무슨 문제가 있었나

| 이슈 | 독립 판정 | 확인 내용 |
| --- | --- | --- |
| `PERF-008` | **ACCEPTED** | 출력 목록에 필요 없는 입력·프리뷰를 해싱했고, 같은 JSON 문서를 이벤트 줄마다 다시 쓰고 동기화했다. |
| `PERF-009` | **ACCEPTED** | 초기 깊이·마스크 요청에 RGB 렌더가 따라왔고, 물체별 렌즈 재투영과 관측별 모델 재컴파일, 수치 최적화에서 반복 FK 계산이 있었다. |
| `PERF-010` | **PARTIAL** | 같은 출발 Package와 Rig 검증, 초기 Pair 자료 로드, 볼록성 검사를 공유할 수 있었다. Capture마다 자체 증거를 검증하고 Export 전후에 입력 변경을 확인하는 경계는 필요하다. |
| `PERF-016` | **ACCEPTED** | ROS 2의 반복 URDF 파싱과 이미 SHA 확인한 Scene 메타데이터의 재읽기를 줄였다. 선택적 외부 Evidence 확인은 실행 경로에서 지연할 수 있었다. |
| `PERF-018` | **PARTIAL · Builder 범위** | 9개 640×480 격자를 번갈아 쓰는 픽스처에서 기존 8칸 캐시의 퇴출을 재현했다. Builder의 렌즈 맵 캐시를 개선했고 정책 토크나이저는 이 태스크 범위 밖이다. |

| 변경 전후 실측 | 변경 전 | 변경 후 |
| --- | ---: | ---: |
| 합성 작업공간의 결과 수집 해싱 | 25 MiB · 14.64 ms | 1 MiB · 0.80 ms |
| 오프라인 자식이 보낸 253건의 이벤트 처리 | 파일 저장 253회 · 1,388.52 ms | 파일 저장 3회 · 59.15 ms |
| 실제 SO-101 URDF를 읽은 600포즈 FK | XML 파싱 600회 · 287.73 ms | XML 파싱 1회 · 29.34 ms |
| 640×480 렌즈 격자 9개를 두 바퀴 평가 | 맵 생성 18회 · 1,567.07 ms | 맵 생성 9회 · 799.17 ms |

결과 파일 해시, FK 행렬 바이트와 렌즈 변환 출력이 변경 전후 일치했다. 실제 MuJoCo로 서로 다른 두 자세의 RGB와 마스크를 새로 연 렌더러와 공유 렌더러에서 비교했다. Isaac은 설치된 USD 렌즈 스키마와 합성 semantic 버퍼를 검증했다. 위 시간은 로컬 단발 측정이며 온라인 Agent나 Isaac 그래픽 처리량의 측정값은 아니다.

별도로 확인한 `test_current_calibration_protection.py`는 이미 제거된 `reconstruction.run`을 import한다. 변경 전 HEAD에서도 수집에 실패했다. 현재 경로의 보정·Refit 원본 보호는 활성 Builder와 ROS 2 테스트에서 확인했다.

### 3. 설계 의도와 트레이드오프

- 결과 탐색과 동결 입력 검증을 별개로 수행한다. 탐색기가 읽지 않는 경로의 입력 무결성은 재개 및 제출 경계에서 확인한다.
- 로그는 읽기 배치마다 저장해 입력 순서를 보존한다. 이벤트 한 건이 화면에 보이는 시점은 다음 읽기 주기까지 걸릴 수 있다.
- 충돌 메시 캐시에는 현재 바이트의 SHA를 사용한다. 빠른 파일 교체가 크기와 수정 시각을 유지해도 이전 볼록성 결과를 재사용하지 않는다.
- 렌즈 맵은 32개와 64 MiB 상한을 모두 적용한다. 단일 맵이 예산보다 크면 생성한 값을 현재 호출에서만 사용한다.

### 4. 변경 전과 후의 흐름

| 경로 | 변경 전 | 변경 후 |
| --- | --- | --- |
| 작업 결과 | 전체 디렉터리 순회·해싱 → 입력과 프리뷰 폐기 | 작업공간 최상위 가지치기 → 결과 해싱 |
| 이벤트 | JSONL 한 줄 → 이벤트 파일 저장 | JSONL 읽기 배치 → 순서대로 추가 → 이벤트 파일 저장 |
| 비교 | 관측·물체별 준비 및 렌즈 변환 | 호환 렌더 자원·FK 재사용 → ID 버퍼 한 번 변환 → 물체별 마스크 |
| Package | 파일 검증 → 메타데이터를 디스크에서 다시 읽기 | SHA로 확인한 바이트 → 그대로 파싱 → 보정·참조 유효성 검사 |

### 5. 핵심 개념

- **가시 실루엣** — 렌더 픽셀에서 실제로 앞을 차지한 물체의 영역이다. 여러 물체가 겹친 장면의 가림을 유지한다.
- **FK 모델 준비** — 변하지 않는 URDF 트리와 축을 한 번 해석하고, 측정된 q를 넣어 각 링크의 위치와 자세만 계산한다.
- **소유권 범위 캐시** — 파일의 revision이나 작업 단위를 잠가 놓은 동안 준비된 데이터를 재사용한다. 다른 작업에서 자동으로 신뢰를 이어받지 않는다.
- **LRU 및 바이트 예산** — 최근에 쓰지 않은 렌즈 맵부터 내보낸다. 고해상도 맵이 메모리 한도를 넘기지 않게 한다.

### 6. 면접 예상 질문과 30초 답변

**Q. 렌더 최적화가 정합 수치에 영향을 주지 않았다는 건 어떻게 확인했나요?**

“카메라의 색이나 투영식은 유지하고 버퍼의 처리 횟수를 줄였습니다. 렌즈 때문에 이동하는 픽셀은 ID 버퍼 전체를 한 번 옮긴 뒤 물체별로 분리했습니다. 동일한 MuJoCo 자세에서 새 렌더러와 공유 렌더러의 RGB·실루엣이 픽셀 단위로 일치했고, FK와 렌즈 결과의 SHA도 대조했습니다.”

**Q. SHA 검증을 그대로 두면 Package 로드가 어떻게 빨라지나요?**

“같은 JSON 파일을 검증용과 파싱용으로 읽던 부분을 합쳤습니다. 제어에 필요한 파일은 Manifest의 크기와 SHA를 계속 검증하고 한 번 읽은 바이트를 파서에 전달합니다. 외부 참고 자료의 접근 상태는 별도로 확인할 수 있으므로 실행 준비에서는 그 I/O를 생략할 수 있습니다.”

## P1-07 — Qt 유휴 타이머와 Studio 화면 갱신 비용

### 1. 구현 상세

- `ui/workflow.py`는 워커 핸들을 받거나 기존 Run을 열 때 PyQt6 `QTimer`를 가동한다. Run 상태는 `run.json`에서, 명령 ACK와 로그는 순서 번호가 있는 이벤트 저널에서 읽는다. 종료 후 마지막 이벤트까지 읽고 타이머를 멈춘다. 프로세스 종료 기록을 별도로 저장하는 Run에는 최대 5초 동안 250ms 간격으로 마지막 상태를 확인한다. 이때 최종 요약과 결과 폴더에 접근하는 데 필요한 핸들을 보존한다.
- `ui/session_client.py`는 장치 세션이 실행되는 동안 계속 heartbeat·명령 결과를 처리한다. `ui/real_sim_page.py`에서는 세션 폴링과 Scene 목록 갱신을 각각 관리한다. Scene 목록 타이머는 Real/Sim 탭이 보이는 동안 실행한다.
- Builder의 `ui.py`는 경로·inode·파일 크기·나노초 단위 수정 시각·상태 변경 시각을 비교한다. Evidence YAML, 상태 JSON, 비교 PNG가 바뀌었을 때 위젯을 갱신한다. 비교 탭의 크기만 바뀌면 이전에 디코딩한 PNG를 새 크기로 표시한다. 이 스탬프는 UI 표시 전용이다. 실제 Prepare의 Manifest/SHA 검증에는 기존 검증기를 사용한다.
- Capture 표와 Refit 보관 목록은 `QImageReader.setScaledSize()`로 썸네일을 읽고 Qt의 `DecorationRole`에 표시한다. 상세 보기와 파일 검증에는 원본 경로를 계속 사용한다. Object Library의 OpenGL 뷰는 에셋이 새로 로드되면 목록 썸네일을 한 번 캡처한다. 뷰포트 회전은 화면만 다시 그린다.
- Capture 비교 PNG 생성, 선택한 프로젝트의 Revision 조회, 장치 구성 의존 파일 검사, Refit Package·캡처 조회는 `BackendJob`의 `QProcess`에서 실행한다. Qt와 백엔드는 JSON 요청과 응답을 교환한다. Dataset 선택 창과 Curation 미디어 워커는 창을 닫은 뒤에도 종료 콜백 또는 시간 제한 타이머를 통해 프로세스와 임시 파일을 정리한다.
- 학습 그래프는 최대 초당 두 번 공식 로그 끝을 확인한다. 파일 오프셋 이후의 새 바이트에서 종료된 줄을 파싱하고, 줄이 반만 기록됐으면 다음 읽기까지 보관한다. 로그 교체나 잘림이 감지되면 처음부터 다시 읽는다. 기존 학습 설정과 재개 step으로 `10K`처럼 반올림된 표시의 정확한 step을 복원한다. 재생 에피소드의 6축 Target·Position 그래프는 `QPolygonF` 선과 오프스크린 `QPixmap`으로 그려 저장한다. 재생 중 움직이는 커서만 별도로 그린다.

### 2. 현상과 독립 판정

| Issue | 판정 | 확인한 코드와 적용 |
| --- | --- | --- |
| PERF-011 | ACCEPTED | 실행 전과 종료 뒤에도 34ms·80ms 타이머가 지속됐다. 세션 수명에 맞춰 시작과 종료를 연결했고, Builder에서 같은 파일을 반복 파싱하거나 같은 텍스트를 덮어쓰던 경로를 정리했다. |
| PERF-012 | PARTIAL | 전체 PNG 보관, 반복 framebuffer 읽기, 공식 로그 재스캔, 동기 비교 이미지 생성과 프로세스 종료 대기가 확인됐다. 충돌 토폴로지는 원래도 새로운 메시 버퍼 업로드 때 계산했으므로 매 회전마다 토폴로지를 새로 계산한다는 진단은 기각했다. |
| PERF-017 | PARTIAL | Qt 재생 그래프의 반복 선 그리기는 실측으로 확인했다. 3D 배치 창에서 휠 입력이 하나씩 워커 요청으로 나가는 것도 재현했다. MuJoCo 정책의 GPU 경합은 이 태스크의 Qt 측정 범위 밖이다. |

| 로컬 오프스크린 실측 | 변경 전 | 변경 후 |
| --- | ---: | ---: |
| Workflow / Session 유휴 타이머 호출, 510ms | 14회 / 6회 | 0회 / 0회 |
| 513점 × 6축 Target·Position 그래프, 120프레임씩 5회 측정한 프레임 비용의 중앙값 | 10.48ms | 0.12ms |
| 연속 휠 3건의 대기 요청 | 3개 | 1개 |

그래프 실측은 720×380 합성 Qt 위젯에서 캡처 비용을 포함했다. 물리 스텝, 실제 OpenGL 드라이버의 readback 시간과 실물 제어 주기를 측정한 수치는 아니다.

실제 `colorblock-pickplace / refit_001-cup-ids`를 읽기 전용으로 열어 MuJoCo 3개 시점과 3D 배치 → YAML → Prepare → 재로드를 확인했다. 패키지의 Manifest와 등록 파일·자산 SHA-256은 일치했다. 최종 집중 테스트는 `workbench_runs/`를 읽기 전용으로 마운트했다. 사전 학습 테스트의 임시 하드링크는 독립 복사본으로 바꿔 링크 수를 복구했으며, 같은 inode를 공유하던 예전 진단 파일 9개의 `ctime`만 달라졌다. 이후 검증에서 130,441개 경로의 스탬프가 일치했다.

### 3. 설계 의도와 트레이드오프

- 페이지가 숨겨져도 실행 중인 워커의 ACK와 heartbeat는 계속 처리한다. 종료 검증은 백엔드 작업을 유지하면서, 저장된 상태를 다시 읽는 유휴 타이머는 끈다.
- 썸네일은 목록용 해상도로 제한한다. 상세 보기에서는 원본을 읽으므로 작은 목록 이미지와 실제 캡처의 정밀도를 각각 유지한다.
- 연속 휠 입력을 전달할 때 델타는 합산하지 않는다. 카메라가 줌 한계에 닿은 뒤 반대 방향 입력이 들어오는 경우에 차이가 생기므로, 워커가 원래 순서대로 각 델타를 적용하고 중간 렌더만 생략한다.
- 저장된 장치 구성은 가벼운 목록을 먼저 표시하고 의존 파일 검사 결과를 비동기로 표시한다. 재정합 입력은 읽기가 끝난 결과에만 연결하며, 여러 조회가 밀릴 때 최신 선택을 처리한다.

### 4. 변경 전과 후의 흐름

| 경로 | 변경 전 | 변경 후 |
| --- | --- | --- |
| 워커 상태 | 창 생성 → 타이머가 계속 상태 파일 조회 | 실작업 연결 → 이벤트·종료 기록 확인 → 타이머 정지 |
| Captures | 셀마다 카메라 위젯 생성 → 원본 PNG 보관 | 목록용 썸네일 디코딩 → 상세 보기에서 원본 로드 |
| 학습 로그 | 화면 갱신 → 변경된 로그를 처음부터 읽고 파싱 | 추가 바이트만 읽기 → 완성된 기록 반영 |
| 그래프 재생 | 매 프레임 6축 선과 커서 전체 그리기 | 에피소드나 크기 변경 시 곡선 생성 → 프레임마다 커서 갱신 |
| 뷰어 닫기 | GUI가 워커 종료를 동기로 대기 | 종료 요청 → 이벤트 루프에서 종료 확인 및 임시 파일 정리 |

### 5. 핵심 개념

- **이벤트 루프** — Qt가 클릭, 키보드 입력, 화면 그리기와 타이머를 전달하는 루프다. 긴 파일 작업을 워커 프로세스에 맡기면 화면의 응답을 유지할 수 있다.
- **증분 로그 읽기** — 파일을 읽은 위치를 저장하고 뒤에 추가된 부분만 읽는 방식이다. 읽기 단위와 기록 단위가 다르므로 마지막 줄이 완성됐는지 확인해야 한다.
- **GPU framebuffer readback** — GPU에 그린 화면을 CPU 이미지로 가져오는 동작이다. 목록에 필요한 첫 썸네일만 읽으면 회전과 확대 도중 이 동기화가 반복되지 않는다.
- **입력 배치 처리** — 연달아 온 입력을 한 요청에 실어 통신과 렌더 횟수를 줄이는 방식이다. 요청 안에서 각각의 휠 입력을 순서대로 적용한다.

### 6. 면접 예상 질문과 30초 답변

**Q. 타이머를 껐는데 마지막 결과와 명령 ACK는 어떻게 보존했나요?**

“실행 워커가 종료 상태를 기록하면 UI는 이벤트 저널의 마지막 순서 번호까지 읽습니다. 워커 종료 코드가 별도로 올라오는 경우에는 짧게 추가 확인합니다. 타이머가 멈춰도 Run 핸들과 마지막 화면 상태를 남겨 결과는 다시 열 수 있습니다. 오프스크린 테스트에서 종료 뒤 도착하는 ACK 201건과 늦은 비정상 종료 기록을 모두 확인했습니다.”

**Q. 3D 배치에서 휠 응답을 부드럽게 만들면서 동작을 유지한 방법은 무엇인가요?**

“워커가 이미 렌더링 중이면 이어서 들어온 휠 입력을 같은 요청에 담았습니다. 워커는 각 입력을 원래 순서대로 적용하고 마지막 화면을 한 번 반환합니다. 줌 제한에 걸린 상태에서 스크롤 방향이 바뀌어도 같은 결과가 나오고, 뷰 전환 뒤의 휠 입력까지 앞선 요청에 섞이지 않습니다.”

## P2-01 — Builder와 Workbench의 패키지 의존성 분리

### 1. 구현 상세

- `scene_contract/so101.py`가 SO-101 관절 순서, URDF 해석, Encoder Precision 매핑, 보정 모델 검증을 제공한다. 순서는 `shoulder_pan → shoulder_lift → elbow_flex → wrist_flex → wrist_roll → gripper`다. 모터의 homed count와 관절 위치 `model rad` 변환은 같은 `PrecisionMapper`에서 수행한다.
- `scene_contract/effective_calibration.py`는 장치 보정 프로필의 검증과 Sim 관절 보정을 수행한다. NumPy로 5축 스케일·오프셋과 필요 시 중력 처짐을 계산하고, 그리퍼 축은 측정값을 전달한다. `GravityTorques`가 필요할 때 MuJoCo를 로드하고 전용 `MjData`에서 속도 0인 기준 중력 토크를 계산한다. 역변환은 기존 관절 한계와 수렴 기준을 적용한다.
- Builder의 `device_calibration.py`는 장치에 등록된 파일과 Side 렌즈 정보를 해석한다. `native_mujoco/`는 출판된 MJCF 컴파일과 초기 상태 복원·Offline Action Trace 재생을 맡는다. `native_isaac.py`는 OpenUSD에서 실행 입력을 확인한다. 장치 연결과 Isaac Lab 실행 루프는 Workbench에서 처리한다.
- 기존 `robot_learning_workbench.robot.calibration`, `robot_learning_workbench.robot.effective_profile` 및 엔진 모듈의 import 경로는 같은 클래스·함수를 다시 제공한다. Refit 위젯은 비동기 목록 조회에 필요한 Qt 백엔드 작업을 호스트에서 전달받는다.
- 관절 프로필 JSON과 Native 레코드의 파일 쓰기는 동일한 바이트 표현을 사용한다. `scene_contract/atomic.py`가 파일 `fsync`, `os.replace`, 상위 디렉터리 `fsync`의 순서를 처리한다.

### 2. 현상과 독립 판정

**ARCH-001 · ACCEPTED.** 이전 커밋에서 Builder가 Workbench를 읽는 import가 AST 기준 25건이었다. Builder를 독립 설치하면 Markerless 보정, Agent의 Python 런타임 구성, Native Export 검사에서 상위 앱의 설치가 필요했다. Workbench도 Scene 작성·패키지 규칙을 Builder에서 사용하므로 역방향 의존성이 두 패키지를 연결하고 있었다.

수정 후 Builder와 Scene Contract에서 상위 패키지 import가 0건이다. Workbench import를 강제로 차단한 프로세스에서 실제 MuJoCo Pose/Physics 프로필을 발행하고 `replay-actions`가 40개 물리 스텝을 완료했다. USD와 MJCF는 설치된 Native 파서로 검증했다. 실물 제어를 사용하는 검증은 오프라인 대역을 사용했다.

추가 Builder UI 점검에서 `test_ui_does_not_hide_corrupt_reload_or_overwrite_existing_export`의 상태 로그 기대값이 기존 `d91712f`에서도 같은 곳에서 실패했다. 이 태스크는 패키지 이동과 실행 계약을 다룬다.

기준 재현에서 임시 Fixture로 생긴 하드링크 14개를 각각 독립 복사본으로 분리했다. 공유 inode 14개의 변경 시각 흔적이 252개 경로에 남았다. 원본 경로·크기·수정 시각·링크 수를 복구·비교했고, 분리 전후 대응 원본 SHA-256이 일치했다. 이후 집중 검증에서는 사용자 워크스페이스를 읽기 전용으로 마운트했다.

### 3. 설계 의도와 트레이드오프

- 여러 앱에서 똑같이 읽어야 하는 모델 라디안·검증 규칙은 Scene Contract가 소유한다. OpenCV 무왜곡 설정과 Native 형상 컴파일은 Builder에 두어 계약 패키지의 import가 Qt와 엔진을 초기화하지 않게 했다.
- 일부 함수가 옮겨진 뒤에도 이전 import를 호출하면 같은 구현이 사용된다. 사용자 설정, JSON 필드, URDF, Calibration ID의 전달 방식이 그대로 이어진다.
- Prepare는 기존 경로와 함께 새 구현 파일의 SHA-256을 고정한다. 실행 전에 Calibration과 모델 파일뿐 아니라 코드를 검증하는 목적을 보존하기 위해서다.
- 기존 데이터의 이어 수집은 이 이관 전후의 정확한 코드 지문쌍만 동등하게 처리한다. 저장된 Producer 기록에는 각 실행의 실제 지문을 남기고, 다른 코드 변경이나 모델·보정 차이는 기존 검증을 거친다.

### 4. 변경 전과 후의 흐름

| 경로 | 변경 전 | 변경 후 |
| --- | --- | --- |
| 관절 보정 | Builder → Workbench Precision → Builder 모델·렌즈 | Builder / Workbench → Scene Contract 매핑·보정 |
| Native Export·검증 | Builder → Workbench 엔진 → Builder MJCF 구성 | Builder → Native 컴파일·선언 검사 → Package 및 실행 프로필 |
| 기존 데이터와 코드 지문 | 저장된 경로·SHA 비교 → 변경 시 이어 수집 차단 | 이전과 새 지문 확인 → 이관이 증명된 경우에 한해 계속 → 실제 Producer 지문 보존 |
| Refit UI | Builder 위젯 → Workbench 작업 모듈 import | Workbench가 조회 작업 전달 → Builder 위젯에 결과 반영 |

### 5. 핵심 개념

- **순환 의존성** — 두 패키지가 서로의 정의를 먼저 필요로 하는 구조다. 이 프로젝트에서는 공통 관절 계약의 소유 위치를 바꿔 Builder를 독립 실행할 수 있게 했다.
- **공용 계약** — 장치, 시뮬레이터, 데이터가 동일하게 해석해야 하는 순서와 단위다. 여기서는 6축 이름·`model rad`와 장치 Precision의 연결을 말한다.
- **재노출** — 이전 모듈 경로에서도 옮긴 동일 함수나 클래스에 접근하게 하는 방법이다. 기존 호출과 저장된 모델의 로딩 경로에 쓰인다.
- **코드 지문** — 파일 바이트의 SHA-256 값이다. Prepare 이후 런타임 구현이 바뀌었는지 검사하고, 어떤 코드가 데모를 만들었는지 따로 기록한다.

### 6. 면접 예상 질문과 30초 답변

**Q. 패키지를 분리하면서 관절 보정 결과가 달라지지 않게 어떻게 했나요?**

“관절 순서와 Precision 매핑, 중력 보정 계산을 하나의 공용 패키지로 옮겼습니다. 기존 Workbench import도 같은 객체를 가리킵니다. Builder에서 Workbench 없이 Native 모델을 발행하고 기록된 명령을 재생했으며, 별도의 보정 테스트로 기존 매핑과 적용값을 대조했습니다.”

**Q. 코드 파일이 이동했는데 기존 데모에 이어 쓸 수 있나요?**

“데모에는 실행 코드의 SHA가 들어 있습니다. 기존 비교를 그대로 두면 파일 경로를 옮긴 것만으로 연결이 끊기기 때문에, 검증한 이관 전후 지문만 좁게 허용했습니다. 새 데이터에는 새로운 지문을 쓰고 기존 데모에는 원래 지문을 남깁니다. 모델이나 보정이 달라지면 이어 쓰기가 차단됩니다.”

## P2-02 — MuJoCo와 Isaac 실행 단계의 공통 규칙

### 1. 구현 상세

- `engines/common.py`는 Source의 기록 계약, 배치 계획·장애물 선택·적용 전 검사, Annotation의 완료 판정과 수동 이벤트, Datagen의 실행 메타데이터와 단일 환경 시도, Sim Eval의 누적 시도 한도와 단일 환경 시도를 맡는다. 기존 `tasks/placement.py`, `data/recording.py`, `data/publication.py`도 두 엔진에서 재사용한다.
- MuJoCo는 `mujoco.MjData`를 환경별로 소유하고 Python 스레드에서 상태와 카메라를 처리한다. Isaac Lab은 벡터 환경의 인덱스별 초기 상태를 복원하고, 제너레이터가 낸 관절 명령을 모아 다음 PhysX 스텝에 적용한다. 배치 검사에는 MuJoCo의 quaternion 변환을 거친 값과 Isaac의 환경 원점·float32 payload를 각각 전달한다. 접촉 검사와 롤백은 각 엔진이 담당한다.
- Native 데이터는 HDF5의 `joint_targets`와 `obs/policy/joint_pos`에 SO-101의 공통 순서로 관절값을 기록한다. 명령과 관측은 `model rad` 계약을 따르고, `obs/events`와 `obs/datagen_info/subtask_term_signals`에는 프레임에 맞춰 `torch.uint8` 이벤트를 저장한다. 영상은 기존 Side/Wrist 640×480, 30 Hz, H.264 기록 경로를 그대로 쓴다. Source의 기존 그리퍼 입력 분수 단위와 엔진별 기록 메타데이터도 보존한다.
- `recipe.py`가 공용 헬퍼의 SHA-256을 Prepare 입력에 추가한다. `data/workflow_migration.py`는 패키지 분리와 이번 추출 전후의 검증된 지문을 기록해 기존 Producer 데이터를 재개할 때 사용한다.

### 2. 현상과 독립 판정

**ARCH-002 · ACCEPTED.** 두 엔진에서 배치 후보 검사와 적용 결과 기록, Annotation의 수동 이벤트 판정, Datagen의 배치 실패 분류, 평가 시도 한도가 반복됐다. 예를 들어 배치 후보가 지정된 작업판을 벗어났을 때 한쪽 엔진에서만 실패 분류를 수정하면, 같은 Recipe라도 단계별 시도 집계와 종료 시점이 달라질 수 있었다.

MuJoCo와 Isaac의 물리 실행과 다중 환경 스케줄에는 각 엔진에 필요한 차이가 있다. 공개 함수 경로와 실행 형식은 유지하고, 같은 규칙을 적용하던 부분의 구현을 모았다.

지정 테스트 65건을 포함한 집중 테스트 143건이 통과했다. MuJoCo는 Native 물리와 렌더를 오프라인에서 실행했다. Isaac 경로는 모의 환경에서 단계·벡터 제어와 기록을 검증했다.

### 3. 설계 의도와 트레이드오프

- 공용 코드는 엔진별 리셋·배치·실행 함수를 인자로 받는다. 단일 환경 시도 번호, 실패 기록, 종료 조건을 함께 유지하면서 각 엔진의 렌더러와 워커 리소스 수명은 그 엔진에서 결정할 수 있다.
- 성공으로 판정한 Source 결과는 기존 순서대로 에피소드 쓰기 → 임시 영상 정리 → 시도 기록 → 커밋 → `episode_committed` 발행을 거친다. 기록이 확정된 후에 이벤트가 나가므로 UI가 아직 없는 에피소드 경로를 읽지 않는다.
- 검증된 코드 이동에서 이전 지문과 새 지문의 쌍을 넘겨 주고, 그 외의 변경에는 그대로 무결성 검사를 적용한다. 기존 Producer의 기록에는 원래 지문을 보존한다.

### 4. 변경 전과 후의 흐름

| 경로 | 변경 전 | 변경 후 |
| --- | --- | --- |
| Source 배치 | 엔진별 장애물 필터 → 배치 계획 및 검사 → 리셋 | 공통 장애물 선택과 계획 → 엔진별 좌표·정밀도로 변환 → 공통 검사 → Native 리셋 |
| Annotation | 엔진별 리플레이 → 엔진별 승인·수동 프레임 기록 | Native 리플레이 → 공통 승인과 수동 프레임 기록 → Native Publisher |
| Datagen·Sim Eval | 엔진별 시도 루프 → 엔진별 한도·오류 분류 | 공통 실행 메타데이터 및 단일 환경 시도 → Native 콜백 → 기존 시도 발행 |
| 기존 데이터 재개 | 기존 Producer 지문 비교 → 이어쓰기 여부 판정 | 검증된 이전·현재 지문 대조 → 나머지 모델·태스크·보정 계약 검사 → 실제 Producer 기록 보존 |

### 5. 핵심 개념

- **엔진 어댑터** — 동일한 단계가 엔진마다 다른 API를 호출하게 만드는 경계다. 물리 명령의 원래 순서와 좌표 정확도를 유지하는 데 쓴다.
- **수동 서브태스크 경계** — 집기·접촉 등 사람이 지정한 사건의 첫 프레임이다. 프레임별 이벤트와 Mimic에서 사용하는 서브태스크 신호에 같은 값이 들어간다.
- **불변 에피소드 발행** — 성립한 에피소드와 시도 기록을 확정한 뒤 UI에 알리는 과정이다. 중단 시 일부 프레임을 완성된 에피소드로 집계하는 문제를 방지한다.
- **코드 지문** — 같은 실행 준비에서 읽은 코드와 실제 실행 사이에 바이트가 바뀌었는지 확인하는 SHA-256 값이다.

### 6. 면접 예상 질문과 30초 답변

**Q. 물리 엔진이 다른데 무엇을 공용화했나요?**

“배치 후보를 검사하는 기준, Annotation에서 사건을 기록하는 형식, Datagen과 평가의 시도 한도를 공용화했습니다. 실제 스텝과 카메라 샘플은 각 엔진에서 처리합니다. 덕분에 한쪽의 실패 분류를 수정했을 때 다른 쪽에서 그 수정이 빠질 가능성을 줄이면서, MuJoCo의 독립 상태와 Isaac의 벡터 실행을 그대로 쓸 수 있습니다.”

**Q. 기존 데모 재개와 코드 무결성 검사를 함께 유지한 방법은 무엇인가요?**

“Prepare에 새 공용 파일의 SHA를 추가했습니다. 기존 데모를 다시 열 때는 확인된 이동 전후의 정확한 지문만 이어 쓸 수 있습니다. 보정, 모델, 태스크 같은 다른 계약은 계속 비교하고, 어떤 Producer가 에피소드를 만들었는지도 원래 지문 그대로 남깁니다.”

## P2-03 — Scene 제작·Native 렌더·Worker 실행 모듈의 책임 분리

### 1. 구현 상세

- **Builder 입력과 제출.** `workspace_inputs.py`가 선택한 Capture의 RGB·측정 q·Mapping·매니페스트 SHA를 확인하고, 허용된 자료만 `workspace/work/inputs/`에 읽기 전용으로 동결한다. `submission_compiler.py`는 Agent가 작성한 JSON을 Scene으로 해석하고, 실측 근거·고정 자산·랜드마크·카메라 잠금 계약을 검사한다. `agent_workspace.py`는 Codex 턴, 취소, 재개, Candidate 저장과 Export를 연결한다.
- **Builder 점수와 렌더.** `fitting_scores.py`가 px 단위의 기하 오차, IoU 및 RGB 참고 지표를 해석한다. 실행 중의 채택 판정과 사후 HTML 보고서가 같은 함수를 쓴다. `visual_evidence.py`가 체크포인트와 보고서 파일을 소유한다. `mujoco_renderer.py`는 EGL·OSMesa 환경과 MuJoCo 오프스크린 렌더를 맡는다. `blender_worker.py`는 별도 프로세스에서 `bpy`로 JSON 요청을 실행한다. 이전 `rendering.py` 진입점으로도 기존 Worker 요청을 열 수 있다.
- **Workbench 실행과 프리뷰.** `ipc.py`는 Protocol v1 명령, ACK, `events.jsonl`, 64비트 리틀엔디언 오프셋을 담는 `events.idx`를 처리한다. `flock`으로 명령 쓰기와 읽기를 조율하고, 임시 파일·`fsync`·`os.replace`로 Run 메타데이터를 기록한다. `preview.py`는 NumPy RGB를 카메라당 두 개의 `mmap` PPM 슬롯에 쓰고 세대 번호를 확인한다. 이미지 픽셀은 프리뷰 파일에 있고, IPC 이벤트는 프레임 번호·시간·슬롯 등 메타데이터를 전달한다. `run.py`가 프로세스 기동·예약·종료와 스테이지 호출을 맡는다.
- **Recipe와 배치.** `recipe_inputs.py`의 스테이지별 Resolver가 등록된 Scene Revision과 고정된 입력 파일을 해석한다. `recipe.py`가 PreparedRun의 Task·출력·코드 지문을 구성한다. `tasks/geometry2d.py`에 볼록 껍질, 다각형 클리핑, 최근접 거리를 옮겼다. 작업판 프레임 XY와 간격은 m, yaw와 SO-101 상태·명령은 기존 라디안 계약을 사용한다.

### 2. 현상과 독립 판정

**ARCH-003 · ACCEPTED.** `agent_workspace.py` 2,187줄 안에 자료 동결, 자산 컴파일, 독립 비교 분리, 채택·복구가 함께 들어 있었다. `run.py` 869줄 안에서 프로세스 수명, 이벤트 저널, 명령 처리, 이미지 슬롯을 모두 관리했다. 최종 비교 HTML에서도 점수 계산을 쓰려고 자동 제작 모듈에 역으로 의존했다. 점수·렌더·기록 규칙의 영향 범위를 확인하려면 여러 실행 경로를 같이 읽어야 했다.

분리 후 `agent_workspace.py`는 1,031줄, `run.py`는 430줄, `rendering.py`는 417줄이다. 수치 계산, IPC 순서와 실행 승인 조건은 기존 구현을 옮겼다.

지정 검증 106건을 포함해 서로 다른 집중 테스트 253건을 통과했다. 실제 Blender에서 두 Worker 진입점으로 `.blend`를 생성했고, 격리 Worker의 USDA 내보내기와 실제 MuJoCo Native 렌더도 확인했다. Agent는 오프라인 대역을 사용했다.

### 3. 설계 의도와 트레이드오프

- 기존 공개 import 경로에서 분리된 구현을 그대로 제공한다. 예를 들어 `run.send_command`와 `ipc.send_command`는 같은 함수다. 사용 중인 CLI와 UI, 저장된 명령 기록은 같은 경로와 포맷을 이용한다.
- Host 렌더러와 Blender 쪽 코드를 분리하면 Workbench가 bpy를 직접 로드하지 않아도 된다. 기존 Blender Worker와 같은 읽기 전용 파일·출력 디렉터리 접근 경계에서 새 Worker를 검증했다.
- Prepare는 새 모듈들의 SHA를 고정한다. 이전 Workspace 검증 영수증과 Native Source는 검증한 이관 전후의 지문에서만 재개된다. 기존 모델·카메라·Calibration과 다른 Task 파일은 계속 각각 비교한다.

### 4. 변경 전과 후의 흐름

| 경로 | 변경 전 | 변경 후 |
| --- | --- | --- |
| Agent 초안·Refit | Agent 워크스페이스에서 입력 동결 → 제출·점수 처리 → 저장·발행 | Workspace 입력 동결 → 제출 컴파일·검증 → 공용 점수 계산 → Agent 오케스트레이션에서 저장·발행 |
| 보고서 | HTML 재생성 → 자동화 모듈을 통해 점수 계산 | HTML 재생성 → 공용 점수 계산 모듈 |
| Worker | 프로세스·명령·진행·이미지 갱신을 한 모듈에서 실행 | 프로세스 기동 → IPC 명령·ACK → Preview 파일 → UI |
| 작업판 배치 | 배치 모듈에서 입력 검증·거리 계산·Pose 생성 | Recipe 입력 고정 → 2D 기하 계산 → 배치 모듈에서 지지면·Pose 검증 |

### 5. 핵심 개념

- **오케스트레이션** — 실행 순서와 실패 복구를 맡는 부분이다. Candidate 발행과 Robot Workbench의 Worker 시작·종료가 이에 해당한다.
- **IPC 명령 확인(ACK)** — 사용자가 낸 명령을 워커가 수락하고 실제로 적용한 시점을 구분해 확인하는 방식이다. 재시도 때 같은 명령 ID가 두 번 실행되는 문제를 막는 데도 쓴다.
- **메모리 매핑 PPM 버퍼** — 이미지 파일 일부를 메모리처럼 갱신하는 방식이다. 두 슬롯과 세대 번호를 사용하면 UI가 쓰기 중인 프레임을 식별할 수 있다.
- **볼록 다각형 클리핑** — 다각형을 경계의 안쪽으로 잘라 가능한 배치 영역을 얻는 계산이다. 작업판 밖으로 나가지 않는 물체 원점 후보를 구하는 데 사용한다.

### 6. 면접 예상 질문과 30초 답변

**Q. 큰 파일을 쪼갤 때 어떤 기준으로 경계를 잡았나요?**

“실행 순서와 오류 복구를 맡는 부분에서, 입력을 검증하거나 파일을 읽고 쓰는 부분을 분리했습니다. 예를 들어 Agent 비교 점수 계산은 공용 모듈이 제공하고, 실행 쪽은 그 결과로 채택 여부를 정하며 HTML 쪽은 같은 결과를 표시합니다. 기존 import 경로를 유지하고 실제 Native 렌더와 작업 재개로 검증했습니다.”

**Q. Worker에서 영상과 명령을 어떻게 함께 처리하나요?**

“명령과 완료 응답은 순서와 타겟을 포함해 디스크에 기록합니다. 영상은 카메라별 두 개의 PPM 슬롯에 쓰고 UI가 세대 번호를 검사해 최신 프레임을 읽습니다. 두 경로를 모듈로 나눠도 동일한 명령 저널과 프리뷰 형식이 유지되는지 기존 Worker 테스트로 확인했습니다.”

## P2-04 — Studio UI 경계와 공용 검증·통신 유틸리티

### 1. 구현 상세

- **Recipe와 Studio 경계.** PyQt6 `RecipeEditor`는 생성 시 Backend Python을 받는다. Source·Pipeline·장치 편집기가 각자의 Python을 명시하며, 저장 시 기존 `QSaveFile` 원자적 교체를 사용한다. `recipe_editing.py`는 PyYAML의 노드 위치로 원하는 스칼라와 `objects` 블록을 바꾼다. Source와 Pipeline은 같은 함수로 Project 경로, 레거시 `scene.json`, 선택된 Revision을 해석한다.
- **Backend·프리뷰.** 범용 `BackendJob`은 JSON 요청을 QProcess로 전달한다. Object Library용 runtime 경로를 해석하고 필요하면 새 Python 프로세스로 실행하는 책임은 Backend의 `operations.py`와 `builder_facade.py`에 있다. `JsonLineRpcClient`는 줄 단위 JSON과 부분 응답을 처리한다. Review가 최근 재생 위치를 고르는 정책과 3D 배치가 포인터·휠 입력을 순서대로 보내는 정책은 각 도구가 맡는다. `run_view.py`는 PPM 슬롯의 세대 번호·환경 인덱스를 확인하고, `view.ppm_image`가 여러 패널에서 같은 Qt 디코더를 사용한다.
- **카메라와 세션.** 공용 검증기가 Side/Wrist 두 채널, 640×480·30FPS 설정, 정수 인덱스와 `/dev/video*` 심볼릭 경로의 중복을 검사한 뒤 SDK 리더를 만든다. Scene Capture, Scene Prepare와 Real/Sim, 실물 관측 실행에서 이 경계를 쓴다. 두 연속 세션은 30Hz 루프에서 명령 확인 → 3초 하트비트 확인 → 관측 순서를 공유한다. 원래 단계의 캡처 완료 확인이나 Real/Sim 렌더·정리 동작은 해당 세션에 둔다.
- **Builder와 어댑터.** Canonical JSON의 SHA-256을 공용 함수로 계산하되 해시 입력의 정렬, 공백, NaN 처리 선택은 원래 포맷에서 가져온다. 좁은 경로 가드와 MJCF 충돌 입력의 출처 검사를 재사용한다. ROS 2와 System ID의 출력 가드는 표준 라이브러리만 사용하는 공용 함수에 위임한다. System ID는 기존 보호 Workspace 정책을 적용하고 ROS 2의 시스템 Python은 Workbench 설치 없이 같은 함수를 호출한다.

### 2. 현상과 독립 판정

**ARCH-004 · ACCEPTED.** 에디터가 위젯 부모 계층에서 Backend Python을 찾았기 때문에, 같은 편집기를 다른 다이얼로그로 옮기면 보호해야 할 설치 위치 판단이 부모 구성에 따라 달라질 수 있었다. 범용 QProcess의 Object Library 분기도 GUI에서 Project 메타데이터를 열었다.

**ARCH-006 · PARTIAL.** JSON 해시 조립, 카메라 검사, 관측 루프, JSON-line 해석과 충돌 파일 검증은 구현이 반복돼 있었다. 동시에 옛 Asset Manifest와 Capture가 쓰는 JSON 바이트, Candidate 소유 경로와 출판 Asset의 상대 경로 규칙, Review와 Placement의 전송 순서에는 실제 차이가 있다. 공용 연산을 추출하고 각 호출자가 현재 계약을 선택하게 했다.

Studio·어댑터 89건, UI QUICK 3건, Builder 93건, 세션·재개 99건이 통과했다. 실제 Object Library 백엔드에 별도 런타임 경로를 넘겨 목록을 열었고, 모의 장치에서 카메라·하트비트와 캡처를 확인했다. 초기 테스트는 보호된 진단 URDF·메시의 하드링크를 임시 폴더에 만들었다. 임시 링크 140개를 독립 사본으로 교체한 뒤 진단 원본 inode 28개의 봉인 SHA-256과 링크 수를 확인했다. 파일 경로·크기·수정 시각·링크 수는 기준과 일치했고 진단 inode에는 `ctime` 기록이 남았다. 이후 테스트를 별도 파일시스템에서 실행해 추가 변경이 없음을 확인했다.

### 3. 설계 의도와 트레이드오프

- 편집창의 책임은 사용자가 편집한 내용과 저장 상태를 표시하는 데 둔다. 명시 주입을 받는 에디터는 UI 계층이 바뀌어도 같은 Backend 설치 보호 규칙을 적용한다.
- 공용 RPC는 바이트 프레이밍만 공유하고 각 도구의 요청 순서를 유지한다. Preview의 부분 줄과 무효 응답은 호출자가 에러를 표시한 뒤 후속 처리를 이어갈 수 있다.
- 파일 해시는 재계산 결과가 다르면 기존 데이터와 정합 기록을 열 수 없으므로 인코딩 선택을 이름 있는 옵션으로 남긴다. 과거 Code/Workspace 지문은 검증한 이관 쌍에서만 동등하게 비교하고 기존 Robot·Task·Calibration 검사를 유지한다.

### 4. 변경 전과 후의 흐름

| 경로 | 변경 전 | 변경 후 |
| --- | --- | --- |
| Recipe 저장 | Qt 위젯 부모 탐색 → 설치 보호 검사 → 저장 | Backend Python 명시 주입 → 설치 보호 검사 → 같은 QSaveFile 저장 |
| Object Library | GUI에서 Project 환경 로드 → Backend 실행 | GUI에서 JSON 요청 전달 → Backend가 runtime 확인·실행 → 결과 표시 |
| 영상·세션 | 탭별 PPM 검사·카메라 검증·세션 반복 | 공용 프리뷰 슬롯 확인 및 카메라 구성 → 기존 세션별 관측·렌더 |
| 무결성 | Manifest·Capture·공용 Asset별 복제 해시·경로 검사 | 소유 계약의 인코딩·경로 정책 → 공용 검증 → 기존 SHA 비교 |

### 5. 핵심 개념

- **명시 의존성 주입** — 위젯이 주변 객체를 찾아 유추하던 입력을 생성 시 전달하는 방식이다. 에디터의 파일 보호 경계에 적용했다.
- **줄 단위 JSON 프레이밍** — 한 요청이나 응답을 개행으로 끝내는 방식이다. 프로세스가 출력을 여러 번 나눠 전달해도 끝난 줄만 파싱한다.
- **경로 정규화** — 여러 이름이나 심볼릭 링크가 가리키는 실제 경로를 확인하는 과정이다. 같은 카메라를 두 번 열거나 보호 경로를 다른 이름으로 쓰는 문제를 막는다.
- **바이트 호환성** — 사람이 보기에 같은 JSON도 공백과 인코딩이 다르면 SHA가 달라진다. 포맷별 출력 바이트를 유지해야 저장된 Capture와 Asset을 계속 검증할 수 있다.

### 6. 면접 예상 질문과 30초 답변

**Q. 여러 모듈에서 해시를 계산하던 코드를 합치면서 기존 파일은 어떻게 보호했나요?**

“공백을 뺀 Capture 해시와 기존 Asset Manifest의 해시가 서로 다른 JSON 인코딩을 쓴다는 점부터 확인했습니다. SHA 계산은 하나로 합치고 인코딩 선택은 각 포맷에서 그대로 전달했습니다. 기존 바이트와 해시를 테스트에서 직접 비교했고, 변경된 파일이나 등록되지 않은 충돌 메시는 여전히 차단되는지 확인했습니다.”

**Q. 두 UI Worker의 JSON 전송을 통합하면 화면 동작도 같아지나요?**

“개행 이전까지 버퍼를 보관하고 완성된 JSON을 읽는 부분만 공유했습니다. Review는 최근 탐색 위치를 우선하고 Placement는 회전·드래그 순서를 살려야 합니다. 두 정책을 각 도구에 유지하면서 부분 응답 뒤에 다음 요청이 정상 처리되는지 검증했습니다.”

## P2-05 — Native 데이터 경계, SimVLA 공통 연산, ROS 2 모듈 진입점

### 1. 구현 상세

- **Native 메타데이터.** `data/io_primitives.py`가 JSON·gzip 바이트, 파일 SHA-256, 원자 저장과 FPS 파싱을 소유한다. 정렬된 키, 공백 없는 구분자, 유한한 JSON 값, gzip `mtime=0`을 유지했다. 인덱스 발행은 기존 `scene_contract.atomic`에서 파일을 동기화하고 이름을 원자적으로 교체한다. `data/native.py`는 HDF5 에피소드·세그먼트 발행과 이전 공개 import 경로를 유지한다.
- **숫자, 영상, 계보.** `episode_arrays.py`는 h5py hyperslab이나 LeRobot의 Hugging Face Dataset 행을 원래 dtype으로 읽는다. `video_io.py`는 PyAV로 이전 키프레임에 seek한 뒤 반열림 프레임 범위의 PTS와 RGB shape·dtype을 검증한다. Curation은 선택과 편집을 담당한다. `lineage.py`는 원본 데이터셋·에피소드·세션과 Native hardlink alias를 조합해 Curation, LeRobot 발행, Offline Validation에서 같은 원본이 역할을 가로지르는지 판정한다.
- **6축 제어 계약.** `control_contract.py`가 데이터에 기록한 관절과 카메라의 의미를 검사한다. SO-101 순서는 Shoulder Pan → Shoulder Lift → Elbow Flex → Wrist Flex → Wrist Roll → Gripper다. 정책 입력 `observation.state`는 스텝 전 모델 라디안 측정값이며 `action`은 해당 스텝에 적용하는 절대 모델 라디안 목표다. MuJoCo·Isaac DataGen은 각자의 설정 해석기를 `datagen_settings`에 전달하고 Real Evaluation의 실행기는 실험 매니페스트 작성기를 전달한다.
- **SimVLA.** `transformer_common.py`는 PyTorch `nn.Module` 기반 concat action head, 위치 임베딩, pre-LN 블록을 공유한다. `flow_common.py`는 Beta 시간 표본, 노이즈 보간, Euler 액션 청크 적분을 공유한다. v1 SmolVLM 경로, v2 시각·언어 인코딩과 텍스트 마스크, 버전별 유효 액션 행 손실 계산은 기존 방식을 사용한다. `blocks.*`, `vlm_proj`, `pos_emb`, `action_encoder`, `action_decoder`를 기존 이름과 순서로 등록한다.
- **ROS 2와 Scene 스키마.** `adapters.ros2`는 시스템 Python으로 직접 실행하거나 `python -m`으로 실행할 수 있다. 모듈 실행은 상대 import를 사용하며 패키지 자체를 import하는 데 ROS가 필요하지 않다. CameraInfo/Image, JointState, TF, rosbag2 및 나노초 시각 스키마는 기존 계약을 따른다. `scene_contract/validation.py`는 Scene 로더와 좌표 변환 스키마가 공유하는 필드·ID 검사를 소유한다.

### 2. 문제와 독립 판정

| Issue | 판정 | 확인 결과 |
| --- | --- | --- |
| ARCH-005 | PARTIAL | Curation·LeRobot의 겹친 계보 소유와 private 행·영상 reader 의존을 확인했다. 엔진 import는 `datagen_settings` 내부에서 발생했다. 정상 호출부에서 해석기를 전달하고, 두 인자 공개 API를 위한 지연 폴백을 유지했다. Native 카탈로그의 포맷별 디스패치도 유지한다. |
| ARCH-007 | PARTIAL | Concat head와 Flow Matching 수치 연산은 중복이었다. v2 마스크와 v1 Attention의 SDPA 폴백에는 동작 차이가 있었다. 플러그인 기본 v1은 concat을 쓰지만 공개 `use_adaln=True`에는 고유 체크포인트 키와 실행 동작이 있어 보존했다. |
| ARCH-008 | PARTIAL | ROS 2 스크립트의 `from contract`는 `python -m`에서 자체 계약을 해석하지 못하거나 동명 모듈을 선택할 수 있었다. ROS 패키지 진입점과 Scene·Transform 간 공용 검사를 정리했다. Snapshot 자료 저장·복구와 Scene Observation 사이의 지연 호출은 활성 R03 기능에 쓰인다. |
| ARCH-009 | PARTIAL | `capture_archive.remove_captures`에서 `permanent or missing` 반환 뒤의 `missing` 분기는 도달할 수 없었다. `reconstruction.reports`는 CLI가 호출한다. Candidate의 중첩 비교와 Isaac의 구형 설정 접근은 이미 정리되어 있었으며 기존 공개·레거시 심볼은 보존했다. |

### 3. 설계 의도와 트레이드오프

- 원본을 증명할 수 없는 데이터는 독립 분할에서 기존대로 실패한다. 영상은 PTS가 어긋났을 때 다른 프레임으로 대체하지 않는다. 두 가드를 공유하면 Curation과 학습 평가에서 원본을 판정하는 기준이 맞는다.
- 같은 위치에서 이어 쓰는 Native 세그먼트의 프로듀서 예외를 구체적인 경로로 제한했다. 엔진의 `evaluation.py`가 바뀌어도 프로듀서 이력을 별도로 기록할 수 있고, 같은 파일명의 `tasks/evaluation.py` 변경은 여전히 차단된다. 이전에 저장된 짧은 키는 지원하며 별도 경로 재개에서는 검증한 이전→현재 SHA 전이만 허용한다.
- 재개 승인과 저장된 세그먼트 재열기는 서로 다른 검사다. 승인된 코드 이관으로 실행 신원이 달라지면 새 Run의 `execution_history`에 이전 프로듀서를 기록한다. 따라서 링크한 HDF5 및 세그먼트 헤더 바이트를 유지하면서 새 Run에서 기존 Episode를 열 수 있다.
- SmolVLA 0.4.1 공식 모듈의 SHA를 먼저 검증한 뒤 패치를 적용한다. 체크포인트의 패치 신원은 시맨틱 버전과 공식 모듈 SHA에 묶었다. 주석을 다듬어도 로드할 수 있고, 검증한 예전 파일 SHA를 가진 체크포인트도 로드된다. 패치 동작이 바뀌면 버전 ID를 올린다.
- SimVLA 초기화 순서, 난수 소비, 마스크는 학습 계산에 영향을 준다. 동일한 부분을 공유하고 버전별 입력과 마스크 의미를 각 구현에 보존했다.

### 4. 변경 전과 후의 흐름

| 경로 | 변경 전 | 변경 후 |
| --- | --- | --- |
| Curation·검증 | Curation → LeRobot private 계보·정책 정보 → Curation helper | Curation·LeRobot·Offline Validation → 공용 계보·숫자·영상 계약 |
| DataGen·Real Eval | 데이터 코드 → 엔진 설정 또는 학습 리포트 import | 엔진·실행기 → 해석기 또는 작성기 전달 → 데이터 저장·검증 |
| SimVLA | v1·v2에서 별도의 concat 블록과 Euler 적분 | 각 인코더 → 공용 concat 연산과 Euler 적분 → 각 버전의 입출력 처리 |
| ROS 2 | 스크립트 폴더에서 `contract` 검색 | 직접 스크립트 → 기존 로컬 계약, 모듈 실행 → 상대 import → 동일한 ROS 메시지·rosbag2 |

### 5. 핵심 개념

- **계보 누수** — 같은 시연을 복제하거나 잘라 학습과 검증에 각각 넣으면 모델이 새로운 상황을 잘 다룬다는 증거가 약해진다. 원본 식별자와 세션을 비교해 걸러낸다.
- **CFR와 PTS** — 일정 FPS의 영상에도 프레임별 표시 시각이 있다. 앞 키프레임에서 디코딩을 시작하더라도 요청한 로봇 상태 행에 대응하는 이미지만 사용한다.
- **`state_dict` 키** — PyTorch가 각 텐서를 저장하는 모듈 경로다. 하위 모듈을 다른 객체 아래에 등록하면 텐서 shape가 같아도 체크포인트를 엄격 로드할 수 없다.
- **Euler 액션 적분** — 노이즈에서 시작해 모델이 예측한 속도로 여러 번 조금씩 이동하며 관절 목표 청크를 만든다. 시작 난수와 연산 순서를 고정하면 리팩토링 전후 값을 직접 비교할 수 있다.

### 6. 면접 예상 질문과 30초 답변

**Q. 학습 데이터와 검증 데이터가 서로 다른 폴더에 있으면 독립이라고 볼 수 있나요?**

“폴더만 다르면 같은 소스 시연을 복사한 경우를 놓칩니다. 원본 데이터셋과 에피소드 ID, 세션, hardlink 정보를 읽어 계보를 만들고 갈라진 경로가 같은 원본에 닿는지 확인합니다. Curation 저장과 학습 후 검증이 같은 계보 함수를 사용하며 원본을 증명할 수 없으면 독립으로 승인하지 않습니다.”

**Q. SimVLA 모델이 이전 체크포인트와 호환된다는 점을 어떻게 확인했나요?**

“PyTorch 하위 모듈 이름과 등록 순서를 유지하면서 concat head와 Flow Matching 계산을 공유했습니다. 변경 전 코드와 같은 작은 모델에 동일한 난수와 입력을 주고, 초기 파라미터와 체크포인트 엄격 로드, 손실, 그래디언트, Euler 액션 청크를 직접 비교했습니다. v1·v2의 인코더와 마스크 의미도 유지했습니다.”

## Review Fix A — 로봇의 목표와 실측값, 정지 확인, 기록의 출처

### 1. 구현과 데이터 흐름

- [supervised.py](../../robot_learning_workbench/src/robot_learning_workbench/robot/supervised.py)의 `Teleoperation`은 Leader가 요청한 각도를 Follower의 Precision 매핑과 6축 모델 관절 한계에 대조한다. 각도는 rad 단위다. `_step_bounds()`가 현재 실측값과 직전 목표값에서 허용 구간을 계산하고, 기존 인코더가 이 구간을 지키는 SDK 정수 목표를 만든다. 활성화할 때 이미 토크가 켜진 축은 기존 목표를 읽고, 새로 켤 축은 실측 위치로 목표를 초기화한 뒤 레지스터를 다시 읽는다.
- [teleop_loop.py](../../robot_learning_workbench/src/robot_learning_workbench/robot/teleop_loop.py)에서 30 Hz 제어 스레드가 활성 상태의 직렬 I/O를 소유한다. `threading.Event`는 중지 요청을 전달하고 `RLock`은 스레드 참조, 관측 복사본, 정지 결과를 보호한다. 제어 틱과 종료 시 장치 응답을 기다리는 작업은 관측값 게시용 락 밖에서 수행한다.
- [live.py](../../robot_learning_workbench/src/robot_learning_workbench/robot/live.py)의 `run()`은 입력·모드 검증과 실행 승인을 맡는다. `_LiveSession`이 연결과 기록을 소유한다. 한 틱 안에서 `_observe()`가 실측 6축과 Side/Wrist를 읽고, 정책 모드에서는 `_policy_tick()`이 무왜곡 입력 및 보정된 관절로 추론한다. 실물 실행 모드에서만 `_dispatch_goal()`이 역보정된 목표를 최신 피드백과 대조해 전송한다. 종료 보고서 작성과 장치 정리는 별도 메서드에서 처리한다.
- [ROS 2 Export](../../adapters/ros2/export_episode.py)는 저장된 HDF5 상태 열에서 같은 6축 순서로 관절값을 읽고, 패키지 URDF의 FK로 링크 변환을 구한다. [Qt 세션 클라이언트](../../robot_learning_workbench/src/robot_learning_workbench/ui/session_client.py)는 상태 폴링을 소유하고, [UI 백엔드](../../robot_learning_workbench/src/robot_learning_workbench/ui/operations.py)는 Object Library나 Isaac용 환경으로 실행 프로세스를 전환한다.

### 2. 결함별 재현과 수정

| 항목 | 판정 | 오프라인에서 재현한 증상 | 수정한 기준 |
|---|---|---|---|
| Critical #1 | ACCEPTED | Leader 정지 상태에서 Follower 실측값만 하중으로 0.06 rad 낮아지자 목표도 아래로 밀렸다. 이미 토크가 켜진 축은 같은 처짐으로 시작을 거부했다. | 직전 목표 ±0.05 rad와 실측값 ±0.15 rad의 교집합으로 명령한다. 직전 목표와 실측값의 차이가 0.15 rad를 초과하면 송신 전에 거부한다. 새로 토크를 켜는 축의 시작 한계는 0.05 rad다. |
| Critical #2 | ACCEPTED | 1차 종료 후 2차 활성화가 실패하면 이전 스레드를 기다린 뒤 이번 정지 결과가 사라졌다. 제어 활성화 직후 스레드 시작만 실패한 경우에도 장치가 활성 상태로 남았다. | 새 시작마다 이전 스레드와 결과를 초기화한다. 스레드를 시작할 수 없으면 즉시 제어를 중지한다. 종료된 스레드에 정지 결과가 없으면 장치의 정지 결과를 직접 받는다. |
| High #6 | ACCEPTED | 이전 전송이 늦어진 경우 다음 명령용 실측값을 주기 대기 전에 읽었다. 대기 시간이 전송 지연 통계에도 섞였다. | 다음 전송 시각까지 기다린 뒤 Follower를 다시 읽는다. 큐에 액션이 남아 있으면 틱 시작과 직전 전송 중 늦은 시각에서 한 주기를 센다. |
| High #7 | ACCEPTED | 추론이 반환하지 않으면 취소 후 워커 종료를 기다리는 동안 실행기가 빠져나오지 못했다. | 정책 호출만 담당하는 데몬 스레드 하나와 길이 1의 큐를 재사용한다. 정리 시 대기 중인 작업을 취소하고 종료 신호를 넣은 뒤 최대 1초 기다린다. 워커 종료가 확인돼야 정책을 reset한다. |
| High #8 | ACCEPTED | 정지 중 이미 해제한 토크가 연결 해제 보고서에는 `preserved`라고 표시됐다. 관측·추론 오류와 정지 확인 실패가 겹치면 후자가 사라질 수 있었다. | `Follower.close()`가 정지 중 해제한 축도 집계한다. Real Eval은 `motion_stop`과 `command_effect=unknown`을 기록하고, Capture와 Real/Sim은 원인과 정지 미확인 사유를 함께 표시한다. Real/Sim이 관측 상태로 돌아가도 그 사실은 정지 확인을 뜻하지 않는다. |
| High #9 | ACCEPTED | 미보정 실물 에피소드에 정책용 상태 열이 함께 있으면 ROS Export가 보정된 좌표라고 간주했다. | 실물 기록에서 `joint_correction.enabled`가 불리언 true일 때에만 `obs/evaluation/policy_observation_rad`와 `sim_model_rad`를 사용한다. 이때 필수 열이 없으면 예외를 낸다. 미보정 실물 기록은 실측 열과 `real_model_rad`를 사용한다. |
| High #12 | ACCEPTED | 이전 종료 알림이 새 세션 준비 중에 소비될 수 있었다. 백엔드 환경을 바꾸면 실제 처리 PID도 달라졌고, 빈 검색 경로 뒤에 구분자가 추가됐다. | 두 시작 경로에서 이전 종료 알림과 타이머를 정리하고, 준비 중 폴링을 건너뛴다. 환경 재실행은 UTF-8 요청을 임시 파일의 stdin으로 되감아 연결한 뒤 `os.execve()`로 같은 PID를 유지한다. 빈 원래 경로에는 구분자를 덧붙이지 않는다. |

검증에서는 결함 수정 전에 새 회귀 사례 22건의 실패를 재현했다. 최소 수정 후와 가독성 리팩토링 후에 같은 오프라인 집중 테스트 181건이 각각 모두 통과했다. 세 모듈의 공개 함수·메서드 인자와 반환 주석은 변경 전 코드의 Python AST와 대조했다.

### 3. 설계 의도와 한계

- 실측과 목표 사이에 하중으로 생기는 오차와 연속 명령 사이의 이동량은 다른 값이다. 처짐이 0.06 rad인 경우에는 이전 목표를 유지할 수 있어야 하고, 0.17 rad인 경우에는 즉시 중지해야 한다. 별도의 두 한계를 두면 두 경우를 모두 표현할 수 있다.
- Python에서 임의의 네이티브 추론 호출을 안전하게 강제 종료할 수는 없다. 따라서 장치 쓰기 권한은 제어 루프에만 두고, 늦게 끝난 추론 결과는 송신 경로로 돌아오지 않게 했다. 1초는 추론 워커를 기다리는 한도다. 하드웨어 정지와 파일 정리를 포함한 전체 소요 시간의 보장은 아니다.
- 안전 정지 요청, 드라이버 호출 반환, 레지스터 재확인은 서로 다른 사건이다. 재확인이 실패한 상태를 그대로 보고해야 사용자가 다음 구동 여부를 판단할 수 있다. 이번 검증은 모의 레지스터·카메라, 가상 시계, Qt 이벤트와 로컬 프로세스를 사용했다. 실제 팔의 하중 응답이나 모터 정지 시간은 측정하지 않았다.

### 4. 변경 전후의 흐름

| 경로 | 변경 전 | 변경 후 |
|---|---|---|
| 정지한 Leader를 추종 | 실측이 아래로 처짐 → 작은 이동 제한이 현재 실측에도 적용됨 → 목표가 아래로 밀림 | 실측과 이전 목표의 차이 확인 → 각 허용 구간의 교집합 → 기존 목표 유지 → 동일 명령 중복 송신 생략 |
| 정책 제어 한 틱 | 명령용 실측 → 주기 대기 → 송신 | 주기 대기·취소 확인 → 새 실측 → 인코딩·마지막 유효성 확인 → 송신 |
| 추론 중 중단 | 취소 → 장치 정리 → 추론 반환까지 대기 | 취소 → 정지 결과 기록·장치 정리 → 추론 워커 종료 신호 → 최대 1초 대기 |
| UI 백엔드 환경 전환 | Qt가 관리하는 PID → 새 자식이 요청 처리 | Qt가 관리하는 PID → 요청 stdin 복원 → 같은 PID가 새 환경에서 요청 처리 |

### 5. 핵심 개념

- **추종 오차**는 직전 목표와 현재 실측의 차이다. **스텝 제한**은 직전 목표에서 다음 목표까지 허용하는 최대 변화량이다. 둘 다 rad지만 비교 대상이 다르다.
- **단조 시계**는 경과 시간을 재는 시계다. 30 Hz의 한 주기는 약 33.3 ms이며 이전 실제 전송 시각을 기준으로 삼아 지연 직후 명령이 몰리는 것을 막는다.
- **Readback**은 하드웨어 레지스터를 다시 읽어 명령의 결과를 확인하는 절차다. 예외가 난 위치에 따라 이미 쓰기가 일어났을 수 있어 결과로 `unknown`이 필요하다.
- **프로세스 이미지 교체**는 같은 PID가 새 프로그램을 실행하는 방식이다. Qt가 갖고 있던 프로세스 핸들로 환경 전환 후에도 실제 백엔드를 중단할 수 있다.

### 6. 면접 예상 질문과 30초 답변

**Q. 처짐을 허용하면 과도한 움직임도 허용하게 되나요?**

“매 틱에 두 값을 따로 검사했습니다. 이전 목표에서 다음 목표로 가는 변화량은 최대 0.05 rad이고, 실측값이 이전 목표에서 0.15 rad를 넘게 벗어나면 명령을 거부합니다. 모의 장치에서 0.06 rad 처짐을 반복해도 목표가 유지되고, 0.17 rad 오차에는 추가 송신이 없는 것을 확인했습니다.”

**Q. 추론 함수가 멈췄을 때 사용자의 중단 명령을 어떻게 처리했나요?**

“추론 워커는 액션을 계산해 반환하고, 장치 전송은 제어 루프만 할 수 있게 했습니다. 루프가 중단을 받으면 Follower를 정지하고 확인 결과를 기록합니다. 정리할 때 추론 반환을 최대 1초 기다리고, 아직 실행 중이면 같은 정책 객체를 reset하지 않습니다.”

## Review Fix B — 장치 Side 보정과 다중 관측 MuJoCo 검증

### 1. 구현과 데이터 흐름

- `workspace_inputs.py`는 선택된 장치의 프로필을 읽고 로봇 URDF, Precision 매핑, Side 카메라 설정과 대조한다. `DeviceJointAdapter`가 관절 보정과 모델 호환성을 검사한다. `submission_compiler.apply_device_side_intrinsics()`는 승인된 광학값이 있을 때 초기 또는 추정 Side 카메라에 이미지 크기, 초점·주점 `K`(픽셀), 왜곡 계수를 연결한다. 기존 실측·보정 광학값은 출처를 확인해 보호한다. [장치 바인딩](../../real2sim_builder/src/real2sim_builder/workspace_inputs.py)
- `rendering.observation_renderers()`는 관측에 바인딩된 자세를 만들고 카메라 구성이 호환되면 기존 `MjModel`과 렌더 문맥을 재사용한다. `mujoco_renderer.Renderer.update_scene()`가 관측별 MuJoCo 카메라·물체 상태를 갱신하고 `mj_forward()`를 호출한다. `validate_scene()`는 같은 관측 상태를 받아 실제 MuJoCo RGB, 랜드마크 투영 오차와 Paired 진단을 묶는다. 카메라를 투영할 때는 +X 오른쪽, +Y 아래, +Z 앞인 광학 좌표계와 미터 단위의 월드 점을 사용한다. [렌더러 재사용](../../real2sim_builder/src/real2sim_builder/rendering.py) · [관측 검증](../../real2sim_builder/src/real2sim_builder/reconstruction.py)
- `run_workspace()`는 Candidate를 열고 결과를 반환하는 진입점이다. 내부 실행 객체가 입력 동결, 기존 영수증·제출 복구, Agent 실행 및 제출 검토, 최종 저장을 순서대로 수행한다. `run.json`은 동결 파일 해시, 시도 횟수, 대기 제출을 기록한다. `draft.json`은 복구 가능한 초안과 부모 서명을, `validated.json`은 검증된 Scene 경로·해시·검증 코드 지문을 기록한다. [실행 진입점](../../real2sim_builder/src/real2sim_builder/agent_workspace.py#L365)

### 2. 결함별 재현과 수정

| 항목 | 판정 | 수정 전 재현 | 수정 내용 |
|---|---|---|---|
| Critical #3 | ACCEPTED | 관절 전용, 관절+Side 광학 두 프로필 모두 카메라가 있는 Candidate를 바인딩할 때 `NameError`가 났다. | 두 경로가 공유하는 `apply_device_side_intrinsics()`를 명시적으로 import한다. 관절 전용 프로필은 광학값 변경 없이 통과하고 광학값이 포함된 프로필은 기존 보호 조건에 따라 Side에 반영된다. |
| Critical #4 | ACCEPTED | 가로로 0.12 m 이동한 두 번째 카메라의 RGB는 해당 자세를 독립 렌더한 결과와 픽셀 단위로 같았다. 검증은 첫 번째 자세로 랜드마크를 투영해 14.615055 px 오차를 냈다. | 자산과 오브젝트의 컴파일 기준을 별도로 복사해 보관한다. `update_scene()`이 끝나면 현재 관측을 `self.scene`에 게시한다. 두 관측에서 각각 카메라 변환, RGB 일치, 랜드마크 오차 1e-8 px 미만을 확인했다. |

리팩토링 후 오프라인 `check.py`에서 Agent Reconstruction QUICK 24건, Native Export QUICK 2건, 지정 집중 검사 78건이 통과했다. 최초 수정 검증에서 장치 보정 파일 전체를 검사했을 때 두 프로필 항목을 포함한 테스트 5건이 통과했다. 과거 `auto_005` B-10 자료를 요구하는 재생 실측 1건은 해당 자료가 없어 건너뛰었다.

### 3. 설계 의도와 트레이드오프

- 카메라 자세 변경마다 렌더러를 새로 만들면 GPU 문맥과 메시를 함께 다시 준비해야 한다. 기존 네이티브 모델을 재사용하되 구조 검사에는 컴파일 시점의 복사본을 사용하고, 투영에는 현재 관측의 자세를 사용한다. 추정 치수 변경으로 재컴파일이 필요한 경우에는 새 모델이 컴파일 기준도 함께 교체한다.
- 영수증을 쓰고 Candidate 원본을 교체하는 순서를 유지했다. 두 단계 사이에 실행이 중단되면, 재개 시 부모 서명과 스테이징 파일의 해시를 검사한 후 이미 검증한 업데이트를 적용할 수 있다. 보존된 코드 지문은 이번 두 커밋에 해당하는 정확한 전이만 허용한다. 이전 Workspace 비교 경로는 이미 관측별 자세를 직접 사용했고, 프로필 import 수정은 이전에 동결 전에 실패하던 입력을 복구한다. 출처 불명 지문이나 변경된 입력의 검증 실패는 그대로 전달한다.
- 회귀 테스트는 격리된 임시 프로젝트와 실제 MuJoCo 오프스크린 렌더를 사용했다. Scene Agent의 외부 응답은 로컬 테스트 대역으로 확인했다. 실물 카메라나 로봇 구동, 저장된 사용자 Scene을 다시 보정하는 작업은 검증 범위에 포함하지 않았다.

### 4. 변경 전후의 흐름

| 경로 | 변경 전 | 변경 후 |
|---|---|---|
| 장치 프로필 | 프로필 검증 → Candidate에 보정 기록 → Side 광학 함수 이름 해석 실패 | 프로필 검증 → 보정 기록 → 승인된 광학값이 있으면 Side에 적용 |
| 다중 관측 검증 | 새 관측으로 MuJoCo 갱신 → 최신 RGB와 최초 자세를 조합 | 새 관측으로 MuJoCo 갱신 → 활성 Scene 게시 → 같은 자세로 RGB와 랜드마크 평가 |
| Workspace 실행 | 입력 동결·재개·반복 검토·파일 쓰기가 한 함수에 섞임 | 입력 동결 → 서명 확인·복구 → 제출 검토 → 영수증·결과 기록 |

### 5. 핵심 개념

- **랜드마크 재투영 오차**는 물체의 3D 점을 카메라의 자세와 내부값으로 투영한 뒤 관측 이미지에서 표시한 픽셀과 비교한 거리다.
- **컴파일된 모델과 관측 상태**를 나누면 메시와 충돌 구조는 유지하면서 사진마다 바뀌는 센서·물체 자세만 바꿀 수 있다.
- **검증 영수증**은 승인한 스테이징 산출물의 경로와 해시를 기록해 중단 후 한 번 더 확인하고 적용할 수 있게 한다.

### 6. 면접 예상 질문과 30초 답변

**Q. 렌더 결과는 맞는데 정합 오차가 큰 경우 어디를 확인했나요?**

“같은 포즈를 독립 렌더한 RGB와 재사용 렌더러의 RGB를 먼저 픽셀 단위로 비교했습니다. 영상은 같았지만 두 번째 관측의 랜드마크가 첫 번째 카메라 자세로 투영되고 있었습니다. 컴파일된 구조와 현재 관측을 분리하고, MuJoCo 갱신이 끝났을 때 활성 Scene을 바꿔 두 경로를 일치시켰습니다.”

## Review Fix C — 코드가 바뀐 뒤에도 같은 런과 검증 영수증 이어 쓰기

### 1. 실행 계약과 저장 위치

Workbench의 `prepare_recipe()`는 선택한 단계의 구현 파일을 SHA-256으로 고정한다. Convert·Merge·Train·Offline Validation에서는 `data/publication.py`를, MuJoCo Annotation에서는 `native_mujoco/replay.py`를 추가로 기록한다. Prepare 후 실행 전 파일이 바뀌면 기존 입력 검증이 이를 감지한다. MuJoCo와 Isaac이 공용으로 쓰는 실행 계약 생성기는 Native 기록에 다음 두 필드를 함께 넣는다. [Recipe 준비](../../robot_learning_workbench/src/robot_learning_workbench/recipe.py) · [엔진 공용 실행 계약](../../robot_learning_workbench/src/robot_learning_workbench/engines/common.py)

| 기록 | 값 | 사용하는 곳 |
|---|---|---|
| Native의 `workflow_code` | 패키지 상대 모듈 경로별 SHA-256 | 어떤 코드가 세그먼트를 생성했는지 추적 |
| Native의 `workflow_contract_version` | `native-collection/1` | 새 경로 재개와 같은 경로 이어쓰기의 워크플로 호환성 판정 |
| Builder `validated.json`의 `validator` | 검증에 참여한 모듈들의 SHA-256을 모아 계산한 지문 | Candidate를 검증한 구현 추적 |
| 같은 영수증의 `validation_contract_version` | `workspace-validation/1` | 재개 시 저장된 검증 결과를 사용할 수 있는지 판정 |

Native는 `run.json`과 세그먼트 영수증, HDF5 에피소드를 관리한다. 기존 `semantic_identity()`는 세그먼트를 작성한 당시 실행 기록에 연결하는 해시이므로 계산식을 유지한다. Builder는 동결 입력과 Scene 서명을 확인하고, 중단됐던 발행을 복구할 때 스테이징 Scene의 SHA도 확인한다. 두 버전은 각각 다른 질문에 답하므로 독립적으로 관리한다. [Native 이어쓰기](../../robot_learning_workbench/src/robot_learning_workbench/data/native.py) · [Builder 재개](../../real2sim_builder/src/real2sim_builder/agent_workspace.py)

### 2. 결함과 재현 결과

- 같은 Datagen 레시피를 과거 여섯 커밋의 `prepare_recipe()`로 준비해 실제 모듈 지문을 채집했다. 초기 `d91712f`에서 34개였던 항목이 `9f15eba`에서는 47개였다. 수정 전에는 이 여섯 버전 모두 `resume_to()`와 `NativeRun(..., append=True)`에서 호환성 오류가 났다. 신규 테스트는 실제 세그먼트를 발행하고 재개한 뒤, 원래 에피소드 ID와 압축 세그먼트 영수증 바이트, 이전 실행 기록을 대조한다. [이전 버전 지문과 재개 회귀 테스트](../../robot_learning_workbench/tests/test_workflow_contract_migration.py)
- P2 직전 Candidate는 검증을 마쳤어도 `d91712f` 검증 지문이 기존 전이 목록에 없어 재개 시 `Validation code changed`가 발생했다. 수정 후에는 이 지문을 포함한 여섯 가지 과거 검증 지문 모두 추가 Agent 호출 없이 원래 검토 체크포인트를 반환한다. 검증 모듈 목록의 `observations.py`도 한 번만 열거한다. [영수증 판정](../../real2sim_builder/src/real2sim_builder/workspace_fingerprints.py) · [재개 테스트](../../real2sim_builder/tests/test_agent_workspace.py)

### 3. 호환 범위와 변경 기준

- 버전 필드가 없는 실행은 디스크에서 고쳐 쓰지 않는다. Python 판독기는 단계·엔진과 과거 Prepare의 실제 모듈 목록을 대조한다. 새 경로 재개에서는 수집 구현과 실행 조정 코드의 조합까지 확인한다. 같은 경로 이어쓰기에서는 기존 정책에 따라 실행 조정 코드 변경을 허용한다. 이 범위에는 `recipe_inputs.py`, `ipc.py`, `preview.py`, `engines/common.py`가 포함된다. 생성기 자체의 알 수 없는 변경은 양쪽 모두 거부한다. 옛 지문 표는 별도 모듈에 동결했다. [판독 정책](../../robot_learning_workbench/src/robot_learning_workbench/data/workflow_migration.py) · [옛 구현 지문](../../robot_learning_workbench/src/robot_learning_workbench/data/_legacy_workflow_pins.py)
- 일부 버전에서 `lineage.py`, `publication.py`, `native_mujoco/replay.py`의 지문이 누락되거나 `null`이었다. 이 세 키의 기록 차이는 감사한 이전 구현과 대조한다. 명시한 계약 버전이 잘못됐거나 알 수 없으면 옛 기록으로 재해석하지 않는다. Candidate 영수증도 같은 원칙을 따른다.
- 새 버전끼리는 유효한 출처 지문과 지원하는 계약 버전을 확인한다. 이어쓰기에서는 Scene, 모델, 보정, Task 함수, IK, 입력 데이터, 시드와 에피소드 이력까지 별도로 확인한다. 성공한 재개는 예전 실행 기록을 `execution_history`에 남긴다.
- 유지보수자는 파일 이동이나 함수 분할 때 계약 버전을 유지한다. 관측·액션의 의미나 단위, 재생 결정성, Candidate 검증의 승인 기준이 바뀌면 해당 버전을 올리고 과거 데이터를 다시 쓸 수 있는 조건을 테스트로 추가해야 한다. 새 산출물을 이전 프로그램으로 열어 계속 쓰는 역방향 호환은 이 이관의 검증 범위 밖이다.

### 4. 변경 전후 흐름

| 상황 | 변경 전 | 변경 후 |
|---|---|---|
| 과거 Datagen 재개 | 파일별 SHA 전이 비교 → 일부 핀 누락으로 차단 | 이전 실행 조합 확인 → 데이터·IK 계약 확인 → 이전 세그먼트를 유지하며 재개 |
| 같은 계약의 새 런 | 구현 파일 변경 → 재개용 SHA 전이 추가 필요 | 시맨틱 버전 확인 → 실행 조건 확인 → 새 생산자 SHA 기록 |
| 검증 완료 Candidate 재개 | 저장한 SHA에서 현재 SHA로 이어지는 전이 탐색 | 버전이 있으면 지원 여부 확인, 없으면 과거 지문 확인 → Scene·체크포인트 복구 |

### 5. 핵심 개념과 검증 범위

**출처 지문**은 파일 바이트가 같은지 알려준다. **시맨틱 계약 버전**은 생산자와 소비자가 데이터의 의미에 합의한 버전이다. **읽기 시 이관**은 기존 파일을 그대로 두고 현재 판독기가 이전 표현을 이해하는 방식이다.

오프라인 집중 검사 137건과 Agent Reconstruction QUICK 24건, 장치 보정 6건이 통과했다. 장치 보정 중 B-10 실측 재생 1건은 진단 폴더에 보존된 산출물과 SHA가 일치하는 URDF를 격리된 마운트에서 옛 경로로 노출해 확인했다. MuJoCo와 Isaac의 과거 지문은 로컬 코드에서 복원했고, 여섯 릴리스의 에피소드 재개 실험은 MuJoCo Datagen 픽스처로 수행했다.

### 6. 면접 예상 질문과 30초 답변

**Q. 파일 해시가 달라졌는데 같은 데이터셋에 이어 써도 되나요?**

“어떤 파일이 실행됐는지와 그 결과를 이어 쓸 수 있는지를 각각 기록합니다. 새 구간에는 실제 코드 SHA를 남기고, 이어쓰기에서는 워크플로 계약 버전과 Scene·로봇 보정·태스크·IK 조건을 확인합니다. 과거 런은 당시 Prepare가 발행한 지문으로 식별합니다. 회귀 테스트에서 여섯 버전을 두 경로로 재개하고 기존 세그먼트 영수증 바이트가 그대로인지 확인했습니다.”
