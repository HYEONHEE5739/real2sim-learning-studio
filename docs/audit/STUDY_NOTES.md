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
