# Codebase Audit — Bug, Safety & Data Integrity Report

- **기준 커밋 / 브랜치:** `6458b77` (`feat/agent-real2sim`)
- **감사 대상:** 전체 소스 코드베이스 (`scene_contract/src`, `real2sim_builder/src`, `robot_learning_workbench/src`, `adapters/{ros2,system_id}`, `lerobot_policy_simvla/src`, 루트 설정 및 실행 스크립트 — 총 ~50.6k LOC)
- **검증 원칙:** README나 과거 `docs/` 문서가 아닌 실제 소스코드를 직접 판독하여 확인된 이슈만 수록. 단순 코드 스타일 지적이나 비현실적 극단 시나리오는 제외.
- **활성 기준 확인 사항:**
  - P2 캘리브레이션 프로필(`EffectiveJointCalibration`, `GravityTorques`), 6축 SO-101 모델 라디안 순서(`shoulder_pan, shoulder_lift, elbow_flex, wrist_flex, wrist_roll, gripper`), 250ms 이벤트 스로틀링(`_FRAME_PROGRESS_INTERVAL_S = 0.25`), NVIDIA EGL 계약(`MUJOCO_GL=egl`)이 실제 코드에 반영되어 있으며 구형 B-10 잔재는 코드에 남아 있지 않음을 확인함.
  - 반면 P2 적용 경로 일관성, 실물 안전 게이트, 250ms 스로틀링 예외 케이스, 비동기/서브프로세스 정리, 데이터 누수/원자성, MuJoCo↔Isaac 패리티, Builder 검증 경로에서 다수의 실제 결함을 확인함.

## 요약 (심각도별 분포)

| 심각도 | 건수 | 주요 영역 |
| --- | ---: | --- |
| **Critical** | 6 | 실물 로봇 안전 (`BUG-001`~`BUG-003`), Agent Stop 무시 및 Candidate 영구 손상 (`BUG-004`~`BUG-005`), Builder 구조 검증 무조건 크래시 (`BUG-006`) |
| **High** | 32 | 실물 제어·P2·카메라 안전 (`BUG-007`~`BUG-015`), 250ms 스로틀링/UI 제어 (`BUG-016`, `BUG-036`~`BUG-038`), 데이터 무결성/누수/학습 (`BUG-017`~`BUG-020`), Isaac/MuJoCo/Run (`BUG-021`~`BUG-025`), Builder/Adapters/Contract (`BUG-026`~`BUG-035`) |
| **Medium** | 15 | P2 역변환 수렴, 세션/프로세스 정리, 코드 해시 누락, 엔진 패리티, 데이터/비디오 파싱, Builder/Contract/SimVLA/UI 상태 결함 (`BUG-039`~`BUG-053`) |
| **합계** | **53** | 전 항목 `CONFIRMED` (실제 소스 라인 대조 완료) |

---

## Critical

### BUG-001: `calibrated_to_observation()`의 `anchor_raw` 기준 unwrap이 URDF 한계 초과 시 360° 반전되어 Follower가 반대 극한으로 급선회할 수 있음
- **심각도:** Critical
- **신뢰도:** CONFIRMED
- **파일:라인:** `robot_learning_workbench/src/robot_learning_workbench/robot/calibration.py:393-399`, `robot_learning_workbench/src/robot_learning_workbench/robot/control.py:58,80`
- **원인 및 발생 조건:** 관절이 URDF 한계를 넘어가면 `PrecisionMapper.calibrated_to_observation()`이 `'Position outside URDF limits'` 예외를 잡아 `x = unwrap(position, entry['anchor_raw'], entry['motor']['resolution'])`로 폴백한다(`calibration.py:398`). 여기서 `anchor_raw`는 URDF 중간값이 아니라 첫 번째 학습 레퍼런스(`train[0]['raw']`)이다. SO-101 URDF 가동 범위는 180°를 초과한다(`wrist_roll`: `[-2.79253, +2.79253]` rad = 320°, `wrist_flex`/`elbow_flex`: 200°). 예컨대 `wrist_roll`의 `anchor_raw`가 `-30°`에서 기록된 상태에서 Leader가 `+160°`를 `1°` 초과(`+161°`)하면 `position - anchor_raw = +191° > 180°`가 되어 `unwrap()`이 반대편 `-169°` (`q = -3.47 rad`)로 접는다. 이 값이 `command_target()` → `checked_target()`(`control.py:58,80`)로 전달되면서 하한 `-2.79253 rad` (`-160°`)으로 포화(clamp)된다.
- **영향 범위:** Teleoperation 중 Leader가 한계를 불과 1°만 넘어도 실물 Follower가 반대 방향 극한으로 **320° 최대 속도 급선회**할 수 있어 손목 카메라 케이블 파손 및 하드웨어 충돌 위험이 발생한다.
- **최소 수정 방향:** `calibration.py:398`에서 `entry['anchor_raw']` 대신 URDF 원시 중간값 `mid = sum(joint_raw_limits(entry)) / 2`를 기준으로 `unwrap()`하고(SO-101의 모든 축에서 양 끝단까지 ≤160°), 반대 반바퀴 경계(`|position - mid| > period/2 - margin`) 근접 시 명시적 오류로 차단한다.
- **검증 방법:** `robot_learning_workbench/tests/test_precision_calibration.py` 및 `test_teleoperation.py`에 `anchor_raw = -30°`, Leader 입력 `+161°`인 `wrist_roll` 회귀 테스트를 추가해 상한(`+160°`)으로 유지되며 하한(`-160°`)으로 반전되지 않음을 검증.

### BUG-002: Teleoperation 시작 시 무램프(un-ramped) Leader 포즈 점프 및 `tick()` 단계 속도/변위 클램프 부재
- **심각도:** Critical
- **신뢰도:** CONFIRMED
- **파일:라인:** `robot_learning_workbench/src/robot_learning_workbench/robot/supervised.py:46,80-98,119-134`, `robot_learning_workbench/src/robot_learning_workbench/robot/devices.py:81`
- **원인 및 발생 조건:**
  1. `Teleoperation._start_state()`는 `initial_displacement_rad = (target - q).tolist()`를 계산하지만(`supervised.py:46`) 크기를 전혀 검증하지 않는다.
  2. `Teleoperation.start()`는 토크가 꺼진 축의 `Goal_Position`에 Follower `Present_Position`이 아니라 **Leader의 현재 타깃(`initial_target_raw`)**을 기록한 뒤(`supervised.py:83-85`) 즉시 전 축에 `Torque_Enable=1`을 인가한다(`supervised.py:96`).
  3. `Teleoperation.tick()`은 `self.follower.device.send_action(...)`을 틱당 최대 변위/속도 제한 없이 직접 호출하며(`supervised.py:133`), `devices.py:81`은 SDK `max_relative_target` 사용도 금지한다.
- **영향 범위:** Leader와 Follower 자세가 다른 상태에서 `teleop_start`를 누르거나 운용 중 Leader 급조작/엔코더 스파이크가 발생하면 Follower가 서보 최대 속도·최대 토크로 즉시 점프하여 충돌·파손 위험이 크다.
- **최소 수정 방향:** `Teleoperation.start()`에서 `max(|target - q|) > max_initial_displacement_rad`이면 시작을 거부하거나, `PolicyActuation`(`supervised.py:206-211`)과 동일하게 `Goal_Position = Present_Position`으로 먼저 토크를 인가한 뒤 `tick()`에서 틱당 `max_joint_delta_rad` 슬루 레이트(slew-rate) 리미터로 추종시킨다.
- **검증 방법:** `robot_learning_workbench/tests/test_teleoperation.py`에 초기 자세 편차 큰 상태에서 `start()` 거부 또는 램프 제한, `tick()` 내 급격한 Leader 점프 시 틱당 변위 제한 검증 테스트 추가.

### BUG-003: E-Stop/취소/예외/연결 종료 시 원격 `Goal_Position` 구동 지속 및 `Follower.close()` 토크 해제 계약 불일치
- **심각도:** Critical
- **신뢰도:** CONFIRMED
- **파일:라인:** `robot_learning_workbench/src/robot_learning_workbench/robot/devices.py:81,86,98,211-214`, `robot_learning_workbench/src/robot_learning_workbench/robot/supervised.py:96-106,160-164,209-220`, `robot_learning_workbench/src/robot_learning_workbench/robot/live.py:158,230`
- **원인 및 발생 조건:**
  1. `Follower.from_config()`가 `binding['read_only'] = True`를 강제하고(`devices.py:86`) `Follower.__init__`도 모든 `lerobot.*` 버스에 `self.read_only = True`를 설정하므로(`devices.py:98`), `Follower.close()`의 `release = self.role != 'calibration' and not self.read_only`는 실물 하드웨어에서 **항상 `False`**가 된다(`devices.py:211`). 이는 `devices.py:81`의 `disable_torque_on_disconnect=True` 필수 검증과 모순된다.
  2. `Teleoperation.start()`(`supervised.py:96`)와 `PolicyActuation.send()`(`supervised.py:211`)는 `Follower.activate()`를 우회해 버스에 직접 `Torque_Enable=1`을 쓰지만, `stop()`(`supervised.py:105,160`)은 버스 쓰기 없이 플래그만 내린다.
  3. `Teleoperation.start()`가 line 96 이후(예: line 99 타임아웃) 실패하거나 `PolicyActuation.send()`가 line 211 이후(line 215 `guard()` 또는 line 217 `sync_write`) 실패하면 토크가 인가된 채 제어기가 종료되며 `live.py`의 `report['torque_commands']`도 `0`으로 남는다(`live.py:158`).
- **영향 범위:** 이동 중 또는 장애물 접촉 상태에서 E-Stop/취소/예외 발생 시 서보가 원격 `Goal_Position`을 향해 계속 최대 스톨 전류로 밀어붙인다. (단, 중력 낙하 방지를 위해 단순 토크 오프 대신 안전한 정지 전략이 필요함.)
- **최소 수정 방향:** `Follower`에 세션 토크 소유 상태(`_torque_enabled_by_session`)를 명시 추적하고, 활성 중지(`stop()`) 시 오버슈트/스톨 방지를 위해 `Goal_Position = Present_Position`(능동 정지 유지)을 기록하며, 비상/연결해제 시 정책에 따라 안전하게 토크 해제 경로를 제공한다. 또한 `PolicyActuation` 토크 인가 시 `report['torque_commands']`를 갱신한다.
- **검증 방법:** `robot_learning_workbench/tests/test_robot_lifecycle.py` 및 `test_supervised_session.py`에 토크 인가 직후 `guard()`/타임아웃 실패 시 안전 정지 및 `torque_commands` 카운트 검증 추가.

### BUG-004: `agent_workspace.py`의 `except OSError`가 `InterruptedError`(사용자 Stop)를 삼켜 취소 후에도 Scene 발행 강행
- **심각도:** Critical
- **신뢰도:** CONFIRMED
- **파일:라인:** `real2sim_builder/src/real2sim_builder/agent_workspace.py:1680-1693`
- **원인 및 발생 조건:** Python 3에서 `InterruptedError`는 `OSError`의 하위 클래스다. `_execute_session` 도중 사용자가 Stop을 요청하면 `project.checkpoint()`가 `InterruptedError`를 발생시키지만, line 1682의 `except (RuntimeError, OSError, ValueError, subprocess.SubprocessError) as error:` 앞에 `except InterruptedError: raise`가 없다(반면 line 1973, 2061에는 존재). Agent가 이미 새 `submission.json`을 기록해 둔 상태라면 `session_error = error; recovering_submission = True`로 분기한다.
- **영향 범위:** 사용자 Stop 이후에도 중단되지 않고 `compile_scene`, `register_object_asset`, `_alignment_gate`(Native 렌더 실행), `_publish_draft`(`candidate_scene.yaml` 변경), `visual_evidence.record()`가 그대로 실행된다.
- **최소 수정 방향:** `agent_workspace.py:1682` 바로 앞에 `except InterruptedError: raise`를 추가한다.
- **검증 방법:** `real2sim_builder/tests/test_agent_workspace.py`에 새 `submission.json` 생성 직후 `checkpoint()`가 `InterruptedError`를 던질 때 `status == 'STOPPED'`로 즉시 반환되고 `candidate_scene.yaml`이 변경되지 않음을 검증하는 테스트 추가.

### BUG-005: `owner.save()` 검증 전에 `draft.json`/`validated.json` 영수증을 선기록하여 검증 실패 시 Candidate 영구 손상(Bricking)
- **심각도:** Critical
- **신뢰도:** CONFIRMED
- **파일:라인:** `real2sim_builder/src/real2sim_builder/agent_workspace.py:1270-1281, 1598-1620, 1768, 1781, 1932, 2053-2056`
- **원인 및 발생 조건:**
  1. `_publish_draft()`(lines 1279–1280)는 `owner.save(scene)` 호출 **전에** `workspace/draft.json`을 디스크에 기록한다. Lines 1768, 1781, 1932(특히 `bind_observations`로 새 `view_registrations`가 추가된 직후)는 최종 `draft`에 `owner.check_scope()`를 재실행하지 않고 `_publish_draft()`를 호출한다.
  2. Line 2053도 `owner.save(draft)`(line 2056) **전에** `workspace/validated.json`을 기록한다.
  `owner.save()`가 `ValueError`(`WristOpticalConflict`, `CALIBRATION_CONFLICT` 등)로 거부하면 거부된 `staged` 씬을 가리키는 영수증 파일만 디스크에 남는다.
- **영향 범위:** 이후 해당 Candidate를 재개(resume)할 때마다 lines 1598–1620이 영수증을 replay하여 동일한 무효 씬으로 `owner.save()`를 반복 호출하고 매번 크래시하여 Candidate가 영구 복구 불가 상태에 빠진다.
- **최소 수정 방향:** `draft.json`/`validated.json` 기록 전에 `validate(scene, owner.project.root)`, `owner.check_scope(scene)`, `preserve(owner.scene, scene)`을 먼저 통과시키거나, `owner.save()` 실패 시 영수증을 원복/삭제한다.
- **검증 방법:** `real2sim_builder/tests/test_agent_workspace.py`에 `owner.save()`가 `ValueError`를 발생시킬 때 `draft.json`/`validated.json`이 잔류하지 않고 후속 resume이 정상 진행됨을 검증하는 테스트 추가.

### BUG-006: `validation.check()`가 존재하지 않는 MJCF 속성(`focalpixel`/`principalpixel`)을 읽어 무조건 `TypeError` 크래시
- **심각도:** Critical
- **신뢰도:** CONFIRMED
- **파일:라인:** `real2sim_builder/src/real2sim_builder/validation.py:712-713` (대조: `exporters/mjcf.py:108-111`, `cameras.py:109-113`)
- **원인 및 발생 조건:** `exporters/mjcf.py:108-111`은 `<camera resolution="W H" sensorsize="W H" focal="fx fy" principal="px py"/>`를 기록하고 `mujoco_intrinsics(k, (w, h))`로 OpenGL `+0.5` 픽셀 중심 오프셋을 적용한다. 그러나 `validation.py:712-713`은 `node.get('focalpixel')`과 `node.get('principalpixel')`을 읽어 `None`이 반환되고, `np.fromstring(None, sep=' ')`가 무조건 `TypeError`를 일으킨다. 속성명을 고쳐도 line 713은 `+0.5` 오프셋 없이 `[w/2 - k[0,2], k[1,2] - h/2]`와 비교해 `TOLERANCE = 1e-5`를 `0.5 px` 초과하여 실패한다.
- **영향 범위:** 카메라가 1개 이상 있는 모든 Scene에서 `validation.check()` 및 `cli.py validate` (`evaluate_project()`)가 예외로 중단된다.
- **최소 수정 방향:** `node.get('focal')`, `node.get('principal')`을 `None` 가드와 함께 읽고 `mujoco_intrinsics(k, (w, h))`와 비교한다.
- **검증 방법:** `real2sim_builder/tests/test_builder_export.py`에서 카메라 포함 Scene에 대해 `validation.check(scene, root, mjcf, usd)`가 `status == 'PASS'`를 반환하는지 검증.

---

## High

### BUG-007: Teleoperation이 부분/미검증 Precision 프로필을 허용하고 미캘리브레이션 축에 `LEGACY_MAPPER` 명령 전송
- **심각도:** High
- **신뢰도:** CONFIRMED
- **파일:라인:** `robot_learning_workbench/src/robot_learning_workbench/robot/session_devices.py:50-55`, `robot/real_sim.py:74-78`, `robot/calibration.py:342,432`, `robot/supervised.py:53-143`
- **원인 및 발생 조건:** 실물 정책 실행(`live.py:218`)은 `execution_command_bounds()`(`configuration.py:156-164`)로 6축 전부가 `REVIEWED_MANUAL`/`VALIDATED_MANUAL`인지 검증한다. 반면 Teleoperation 경로(`session_devices.py`, `real_sim.py`, `supervised.py`)는 이 검사를 호출하지 않으며, `profile['joints']`에서 빠진 축은 `PrecisionMapper.urdf_to_calibrated()`(`calibration.py:432`)에서 자동으로 `LEGACY_MAPPER`(미검증 부호/오프셋)로 폴백한다.
- **영향 범위:** 일부 축만 캘리브레이션된 프로필로 Teleoperation을 시작하면 미검증 매핑으로 실물 서보에 토크가 인가되고 잘못된 방향·각도로 구동될 수 있다.
- **최소 수정 방향:** `Teleoperation.start()` 진입 전 Leader와 Follower 매퍼 모두에 `execution_command_bounds()` 검증을 강제한다.
- **검증 방법:** `robot_learning_workbench/tests/test_teleoperation.py`에 5축만 포함된 프로필로 `Teleoperation.start()` 호출 시 거부됨을 검증.

### BUG-008: `PolicyActuation.send()`의 스텝 교집합이 정상 서보 추종 지연/중력 처짐에서 공집합이 되어 정책 실행 중단
- **심각도:** High
- **신뢰도:** CONFIRMED
- **파일:라인:** `robot_learning_workbench/src/robot_learning_workbench/robot/supervised.py:178-192`
- **원인 및 발생 조건:** `send()`는 `[measured - step, measured + step]`과 `[previous - step, previous + step]`의 교집합을 강제한다(`supervised.py:180-181`). 0.25s 스타트업 램프 첫 틱(33ms, 기본 `0.5 rad/s`)에서 `step = 0.0022 rad`, 정상 상태에서도 `step = 0.0167 rad`이다. STS3215 서보에서 흔한 중력 처짐/추종 지연 `|previous - measured| > 2 * step`(초기 0.25°, 정상 1.9°)이 생기면 `lower > upper`가 되어 `ValueError('Measured Follower and previous goal have no common safe step')`가 발생한다. 교집합 폭이 1 엔코더 카운트(`~0.00153 rad`) 미만이어도 line 192에서 중단된다.
- **영향 범위:** 정상 동작 중인 실물 정책 롤아웃이 중력 처짐이나 보수적 속도 제한 하에서 불규칙하게 강제 종료된다.
- **최소 수정 방향:** 속도 제한은 `previous ± step` 기준으로 적용하고, 추종 오차 감시는 별도 상한(`|target - measured| <= max_tracking_error_rad`, 예: `0.15 rad`)으로 분리하며 양자화 반올림이 안전 구간 내부의 최근접 정수를 택하도록 보정한다.
- **검증 방법:** `robot_learning_workbench/tests/test_supervised_session.py`에 0.04 rad 중력 처짐 시나리오에서 램프 시작 및 연속 스텝이 중단 없이 수렴함을 검증.

### BUG-009: 실물 정책 실행 루프가 틱 완료 후 `_CONTROL_PERIOD_S`를 추가 대기해 주기가 10–20Hz로 저하 및 전송 후 오중단
- **심각도:** High
- **신뢰도:** CONFIRMED
- **파일:라인:** `robot_learning_workbench/src/robot_learning_workbench/robot/live.py:244,328-333,346-352`
- **원인 및 발생 조건:** `execute=True` 분기(`live.py:349`)가 모든 틱 작업(버스 읽기, 왜곡 보정, 정책 추론, 2차 버스 읽기, 명령 전송, 녹화, 이벤트 발행)이 끝난 시점에 `earliest = time.monotonic() + _CONTROL_PERIOD_S`를 설정한다(observe 분기 line 354는 `begin` 기준). 따라서 실제 주기가 `loop_work_s + 33.3ms`(50–100ms = 10–20Hz)로 늘어난다. 또한 line 329에서 이미 `actuation.send()`가 성공한 직후 `guard()`를 다시 호출해 전송 중 프레임 경과 시간이 200ms를 넘으면 정상 틱을 예외 종료시킨다.
- **영향 범위:** 30Hz 기준 학습된 정책의 실물 실행 속도가 ~2배 느려지고 `step_limit` 스케일이 왜곡되며, 이미 물리 명령이 반영된 틱에서 불필요한 타임아웃 중단이 발생한다.
- **최소 수정 방향:** `begin + _CONTROL_PERIOD_S` 기준으로 주기를 맞추고(버스 최소 간격은 별도 가드), `actuation.send()` 이후에는 사전 관측 신선도 검사가 아닌 `poll_stop()`/세션 데드라인만 확인한다.
- **검증 방법:** `robot_learning_workbench/tests/test_hardware_read_gripper.py` 또는 실물 실행 단위 테스트에서 15ms 모의 추론 시 실측 주기가 ~30Hz로 유지됨을 검증.

### BUG-010: `CameraReader.close()`가 `_run` 스레드 종료 전에 `cv2.VideoCapture.release()`를 동시 호출
- **심각도:** High
- **신뢰도:** CONFIRMED
- **파일:라인:** `robot_learning_workbench/src/robot_learning_workbench/robot/devices.py:441,466-478`
- **원인 및 발생 조건:** `close()`가 `self.thread.join(timeout=0.5)` 이후 `self.thread.is_alive()`를 확인하지 않고 무조건 `self.camera.disconnect()`(`cv2.VideoCapture.release()`)를 호출한다(`devices.py:471`). USB 카메라가 종료 시점에 500ms 이상 블로킹되면 백그라운드 스레드가 C++ `cv2.VideoCapture.read()` 안에 있는 동안 `release()`가 동시에 실행된다.
- **영향 범위:** 스레드 안전하지 않은 OpenCV `VideoCapture`의 C++ use-after-free / `SIGSEGV`로 워커가 즉시 비정상 종료되어 리포트 저장 및 다른 장치 해제가 누락될 수 있다.
- **최소 수정 방향:** `if not self.thread.is_alive():`일 때만 `disconnect()`를 호출하고, 스레드가 살아 있으면 추가 대기 후 `disconnect()`를 생략하고 close 에러로 기록한다.
- **검증 방법:** `robot_learning_workbench/tests/test_robot_lifecycle.py`에 `camera.read()`가 1초 블로킹되는 더블로 `close()` 호출 시 스레드 생존 중 `disconnect()`가 호출되지 않음을 검증.

### BUG-011: `effective_profile.pipeline_profile()`이 `devices/so-101-device/effective_calibration.json` 경로를 하드코딩
- **심각도:** High
- **신뢰도:** CONFIRMED
- **파일:라인:** `robot_learning_workbench/src/robot_learning_workbench/robot/effective_profile.py:16-36`
- **원인 및 발생 조건:** `approve_device_profile()`은 선택된 `capture.yaml` 옆(`Path(configuration).parent / 'effective_calibration.json'`)에 P2 프로필을 저장하지만(`effective_profile.py:16-17,239`), `pipeline_profile()`은 `configuration` 부모 디렉터리를 조회하지 않고 무조건 `devices / 'so-101-device' / 'effective_calibration.json'`만 확인한다(`effective_profile.py:33`).
- **영향 범위:** `so-101-device` 외 이름의 장치 구성을 사용할 때 타 로봇의 P2 프로필이 오적용되거나 P2 보정이 조용히 누락된다.
- **최소 수정 방향:** `device_profile_path(configuration)` 및 `Path(device_path).parent / FILENAME`을 우선 탐색하고, 없을 때만 레거시 기본 경로로 폴백한다.
- **검증 방법:** `robot_learning_workbench/tests/test_pipeline_effective_calibration.py`에 `devices/custom-follower/effective_calibration.json` 해석 테스트 추가.

### BUG-012: System ID `load_rig()`가 Scene 패키지 매니페스트 고정 P2 스냅샷 대신 가변 workspace 장치 파일을 로드
- **심각도:** High
- **신뢰도:** CONFIRMED
- **파일:라인:** `adapters/system_id/mujoco_replay.py:184-189` (대조: `robot_learning_workbench/.../robot/effective_profile.py:20-36`)
- **원인 및 발생 조건:** `load_rig()`가 `pipeline_profile()` 대신 `device_profile_path(device_configuration)`을 직접 로드하여 Scene 패키지에 고정된 `effective_calibration.json` 스냅샷을 무시한다. 실제 현재 워크스페이스에서도 `workbench_runs/devices/so-101-device/effective_calibration.json` (`2ec184d5...`)과 `exports/refit_001-cup-ids/effective_calibration.json` (`58c948e6...`)의 SHA-256이 이미 다르다.
- **영향 범위:** System ID 플랜/리포트의 `device_profile_sha256`과 P2 `real_to_sim` 매핑이 Workbench/ROS 2 브리지와 불일치하며, 장치 프로필 갱신 시 과거 불변 Scene 리비전에 대한 재현성이 깨진다.
- **최소 수정 방향:** `pipeline_profile(package, device_configuration, configuration=device_configuration)`로 경로와 `expected_sha256`을 얻어 `load_device_profile()`에 전달한다.
- **검증 방법:** `robot_learning_workbench/tests/test_system_id.py`에 패키지 스냅샷과 워크스페이스 장치 파일이 다를 때 패키지 스냅샷이 선택됨을 검증하는 테스트 추가.

### BUG-013: `live.py:gripper_trial()` 및 `offline.py`가 왜곡 보정(`rectify_rgb`)과 200ms 프레임 신선도 검사를 생략
- **심각도:** High
- **신뢰도:** CONFIRMED
- **파일:라인:** `robot_learning_workbench/src/robot_learning_workbench/robot/live.py:460-470,528`, `robot_learning_workbench/src/robot_learning_workbench/robot/offline.py:162-168`
- **원인 및 발생 조건:** `live.run()`(`live.py:257-275`)은 `camera.nearest(t)`, `0 <= now - stamp <= 200ms` 검사, `rectify_rgb(image, grids[name], cached=True)`를 적용하지만, `gripper_trial()`은 `c.nearest()`(타깃 시각 미지정)로 원본 왜곡 이미지를 그대로 `observation_batch()`에 입력하고(`live.py:468`), 200ms 신선도 검사도 없으며 `except DeviceError:`만 잡아(`live.py:528`) `ValueError`/`TimeoutError` 시 `gripper-report.json` 저장을 건너뛴다. `offline.py:162-168`도 원본 캡처 로드 시 왜곡 보정을 생략한다.
- **영향 범위:** 보정(rectified) 영상으로 학습된 정책에 미보정 왜곡 영상 또는 오래된 프레임이 입력되어 그리퍼 추론 품질이 저하된다.
- **최소 수정 방향:** `gripper_trial()`과 `offline.py`에서 `policy_camera_grids()` + `rectify_rgb()`, `camera.nearest(t)`, 200ms 신선도 검사를 공통 적용하고 `gripper_trial()` 예외 처리 범위를 확장한다.
- **검증 방법:** `robot_learning_workbench/tests/test_hardware_read_gripper.py` 및 `test_robot_offline_stages.py`에 비영(non-zero) 왜곡 파라미터 입력 시 `rectify_rgb` 적용 및 오래된 프레임 거부 테스트 추가.

### BUG-014: `live.py:run()` 추론 타임아웃/취소 시 GPU 추론 스레드 고아화 및 `BaseException` 시 `RealEvaluationRecording` 미정리
- **심각도:** High
- **신뢰도:** CONFIRMED
- **파일:라인:** `robot_learning_workbench/src/robot_learning_workbench/robot/live.py:115-129,281-290,414-421`
- **원인 및 발생 조건:**
  1. `_start_inference()`가 매 프레임 새 데몬 스레드를 생성한다(`live.py:128`). 타임아웃/취소 발생 시 추론 스레드가 PyTorch/CUDA 커널을 실행 중인 상태로 루프를 빠져나와 장치/프로세스 정리를 시작한다.
  2. `live.run()`의 `finally:`(`live.py:414-421`)는 `gripper_trial()`(`live.py:536`)과 달리 `recording.close()`를 호출하지 않는다. `KeyboardInterrupt`/`SIGTERM` 등 `BaseException` 시 `except Exception:`을 건너뛰므로 `AsyncVideoWriter` 스레드/ffmpeg 프로세스 및 `TemporaryDirectory`가 누수된다.
- **영향 범위:** 매 프레임 스레드 생성 오버헤드, 추론 타임아웃 종료 시 CUDA teardown 충돌 가능성, 인터럽트 시 비디오 인코더/임시 디렉터리 누수.
- **최소 수정 방향:** 단일 상주 1-worker 추론 스레드를 재사용하고, `live.run()` `finally:`에 `if recording is not None: recording.close()`를 추가한다.
- **검증 방법:** `robot_learning_workbench/tests/test_real_evaluation.py`(또는 관련 테스트)에 `KeyboardInterrupt` 발생 시 `recording.close()` 호출 검증 추가.

### BUG-015: `HardwareSession`, `scene_observation`, `PrecisionSession` 상태 이벤트에 `'tick'` 누락 → 250ms 스로틀링 우회로 초당 최대 120회 `os.fsync()`
- **심각도:** High
- **신뢰도:** CONFIRMED
- **파일:라인:** `robot_learning_workbench/src/robot_learning_workbench/robot/session.py:29-33,65-66`, `robot/scene_observation.py:171-173,227-229`, `robot/precision.py:130,163` (상호작용: `run.py:284-293,481-495`)
- **원인 및 발생 조건:** `run.py:481-495`는 `status` 이벤트 페이로드에 `'progress'`와 `'tick'`이 **모두** 있을 때만 250ms(`_FRAME_PROGRESS_INTERVAL_S`) 스로틀링을 적용한다. 스로틀링되지 않은 이벤트는 `_append_event()`(`run.py:284-293`)를 실행해 이벤트당 **4회의 동기 `os.fsync()`**(`events.jsonl`, `events.idx`, `run.json.tmp`, 부모 디렉터리)를 수행한다. `session.py`(30Hz), `scene_observation.py`(30Hz), `precision.py`(10Hz)는 주기적 관측 이벤트에서 `'tick'`을 생략한다.
- **영향 범위:** 메인 세션 루프에서 초당 최대 120회 `fsync()`가 발생해 제어 루프 지터, `events.jsonl` 급증, `teleop_stop`/`cancel` 명령 처리 지연이 유발된다.
- **최소 수정 방향:** 주기적 텔레메트리 `emit()`에 단조 증가 `tick` 카운터를 포함하고(생명주기 전환 이벤트는 `tick` 없이 내구성 유지), `scene_observation.py:229`의 `time.sleep(1/30)`도 루프 소요 시간을 차감하도록 보정한다.
- **검증 방법:** `robot_learning_workbench/tests/test_worker_protocol.py` 및 `test_session_runtime.py`에 주기적 세션 이벤트가 250ms 간격으로 병합됨을 검증하는 테스트 추가.

### BUG-016: 250ms 스로틀링 하에서 수동 어노테이션 `step`/`mark` tick 불일치 및 `pause`/`resume` 시 `self.context` 덮어쓰기
- **심각도:** High
- **신뢰도:** CONFIRMED
- **파일:라인:** `robot_learning_workbench/src/robot_learning_workbench/ui/workflow.py:195,362-369,377,381`, `robot_learning_workbench/src/robot_learning_workbench/run.py:465-495`
- **원인 및 발생 조건:**
  1. `pause`/`resume` ACK 직후 `run.py:473`은 `update_progress(state, {})`(`episode_id`, `env_index`, `tick` 없음)를 `status` 이벤트로 발행한다. `workflow.py:363`이 `self.context = payload`로 전체 교체하여 기존 `episode_id`/`env_index`/`tick`을 지운다.
  2. 사용자가 직전 `status` 발행 후 250ms 이내에 `step` 명령을 보내면 워커의 새 `tick` `status` 이벤트가 `run.py:489`에서 스로틀링으로 드롭된다. `command_ack`에는 `applied_tick`이 실려 오지만 `workflow.py:367-369`는 이를 반영하지 않는다.
- **영향 범위:** 프리뷰에는 이미 새 프레임이 표시되어 있는데도 `workflow.py:381`이 `mark` 버튼을 비활성화하고 `workflow.py:195`가 `"아직 재생하지 않은 frame은 표시할 수 없습니다"`로 거부하며, `pause`/`resume` 직후 표시가 `Env — / tick —`으로 초기화된다.
- **최소 수정 방향:** `workflow.py:363`에서 `self.context.update(payload)`로 병합하고 `command_ack['applied_tick']`으로 `env_contexts[env]['tick']`을 갱신한다. `run.py:481`에서는 `pause` 상태의 `step` 진행 시 스로틀링을 우회한다.
- **검증 방법:** `robot_learning_workbench/tests/test_ui_contracts.py` 및 `test_step_command_conflicts.py`에 250ms 이내 `pause → step → mark` 시퀀스 테스트 추가.

### BUG-017: `/tmp` → 워크스페이스 교차 파일시스템 하드링크(`EXDEV`)로 실물 평가 영상 저장 실패
- **심각도:** High
- **신뢰도:** CONFIRMED
- **파일:라인:** `robot_learning_workbench/src/robot_learning_workbench/data/real_evaluation.py:24-28,122`, `robot_learning_workbench/src/robot_learning_workbench/data/native.py:208-213,359`
- **원인 및 발생 조건:** `RealEvaluationRecording.add()`는 시스템 `/tmp`(Linux에서 흔히 `tmpfs`) 아래 `TemporaryDirectory`에 MP4를 녹화한 뒤, `save()`가 `segment.write_episode(..., media=media)`를 기본값 `independent_media=False`로 호출한다(`real_evaluation.py:122`). `share_file(..., independent=False)`는 `os.link()`만 시도하므로 서로 다른 마운트 포인트 간 `EXDEV`로 `DataError('SHARING_UNAVAILABLE')`를 발생시킨다.
- **영향 범위:** `/tmp`와 `workbench_runs/`가 다른 파일시스템인 환경에서 카메라 녹화가 포함된 모든 실물 정책 평가의 Native 데이터셋 발행이 실패한다.
- **최소 수정 방향:** `real_evaluation.py:122`에 `independent_media=True`를 전달하거나 임시 디렉터리를 `plan.output_path.parent` 아래 생성한다.
- **검증 방법:** `robot_learning_workbench/tests/test_native_dataset.py` 또는 실물 평가 저장 테스트에서 `os.link`가 `EXDEV`를 반환하도록 모킹해 `RealEvaluationRecording.save()` 성공을 검증.

### BUG-018: `learning/validate.py`의 `episode_overlap()`이 `source_lineage`/`source_session_id`를 미검사해 Train/Val 데이터 누수 미탐지
- **심각도:** High
- **신뢰도:** CONFIRMED
- **파일:라인:** `robot_learning_workbench/src/robot_learning_workbench/learning/validate.py:24-29`, `robot_learning_workbench/src/robot_learning_workbench/data/lerobot.py:248-261`
- **원인 및 발생 조건:** `curation.py:340-367`과 `lerobot.py:322-336`은 `lineage.require_disjoint_lineage`로 동일 Source 데모/세션에서 파생된 DataGen 에피소드의 교차 분할을 차단한다. 그러나 오프라인 정책 검증(`validate.py:27`)이 호출하는 `episode_overlap()`은 `origin['uid']`, `native_alias`, `_ambiguous_resume_families`만 비교하고 `ep.metadata`에 로드된 `source_lineage`/`source_session_id`를 전혀 보지 않는다.
- **영향 범위:** 동일 Source 시연에서 생성된 DataGen 서브셋 A로 학습하고 서브셋 B(또는 원본 Source/Annotation)로 검증해도 `train_val_episode_overlap: 0`으로 통과하여 검증 MAE/RMSE가 과대평가된다.
- **최소 수정 방향:** `episode_overlap()`(또는 `validate.py:27`)에서 `lineage.episode_lineage` + `lineage.require_disjoint_lineage`를 호출해 조상 계보 중복을 차단한다. (`curation.py:127` `load_curation`에도 동일 검사 보강.)
- **검증 방법:** `robot_learning_workbench/tests/test_validation_episode_lineage.py`에 동일 `source_lineage`를 공유하는 서로 다른 DataGen 에피소드 간 `validate.evaluate()`가 `DATA_LEAKAGE`를 발생시키는지 검증.

### BUG-019: `nonfinite_step()`이 LeRobot `K/M` 단위 step을 오파싱하고 청크 분할된 `loss:nan`을 실시간 탐지 실패
- **심각도:** High
- **신뢰도:** CONFIRMED
- **파일:라인:** `robot_learning_workbench/src/robot_learning_workbench/learning/train.py:169-171,210-217,232-234`
- **원인 및 발생 조건:** `nonfinite_step()`의 정규식 `r'step:([\d,]+)[^\n]*(?:loss|grdn):(?:nan|[+-]?inf)\b'`는 `parse_metrics`(line 118)와 달리 `K/M/B` 접미사를 처리하지 못한다. `step:2K ... loss:nan` 또는 `step:1.5K ... loss:nan`에서 `bad`가 `2` 또는 `1`로 오파싱되어 `seal_finished(maximum=bad-1)`가 step 2..1999 사이의 정상 유한 체크포인트 봉인을 모두 건너뛴다. 또한 lines 210–211은 새로 읽은 `chunk`만 검사하므로 줄이 두 번의 stdout flush에 걸쳐 분할되면 `loss:nan`을 놓친다.
- **영향 범위:** 1,000 스텝 이후 발산(NaN) 발생 시 직전 정상 체크포인트가 봉인되지 않아 소실되며, 분할 flush된 NaN 학습이 조기 중단되지 않고 GPU 시간을 낭비한다.
- **최소 수정 방향:** `nonfinite_step()`에서 `parse_metrics`와 동일한 단위 배수/로그 주기 파싱을 사용하고, 폴링 루프에 미완성 말미 라인 버퍼를 유지한다.
- **검증 방법:** `robot_learning_workbench/tests/test_training_resume.py`(또는 학습 단위 테스트)에 `step:2K ... loss:nan` 및 분할 청크 입력 시 `bad == 2000` 반환과 사전 체크포인트 봉인 검증 추가.

### BUG-020: `data/lerobot.py:publish()`가 `state='complete'` 기록 전에 `os.rename()`을 수행해 비원자적 발행
- **심각도:** High
- **신뢰도:** CONFIRMED
- **파일:라인:** `robot_learning_workbench/src/robot_learning_workbench/data/lerobot.py:178-182`
- **원인 및 발생 조건:** `publish()`는 `workbench-publication.json`이 여전히 `state='staging'`인 채로 `os.rename(staging, output)`을 먼저 실행하고(line 180) 그다음 line 181에서 `state='complete'`를 기록한다.
- **영향 범위:** lines 180–181 사이 프로세스 크래시/SIGKILL 시 불변 목적지 `output`에 `state='staging'` 파일이 남아 읽기(`DATA_INCOMPLETE`)도 재시도(`OUTPUT_EXISTS`)도 모두 불가능해지며, 동시 조회자도 일시 실패한다.
- **최소 수정 방향:** `atomic_json(staging/'workbench-publication.json', {'schema_version':1, 'state':'complete'})`와 `fsync`를 `os.rename(staging, output)` **이전**에 수행한다(`_publication_pending`은 `*.staging` 접미사를 이미 차단함).
- **검증 방법:** `robot_learning_workbench/tests/test_lerobot_dataset.py`에서 rename 직전 `staging/workbench-publication.json` 상태가 이미 `'complete'`인지 검증.

### BUG-021: Isaac `run_vector`가 치명적 실행 예외를 삼키고 `continue`하여 손상 상태로 `completed` 반환
- **심각도:** High
- **신뢰도:** CONFIRMED
- **파일:라인:** `robot_learning_workbench/src/robot_learning_workbench/engines/isaac/datagen.py:232-233` (대조: `engines/isaac/source.py:401-402`, `engines/mujoco/datagen.py:222`)
- **원인 및 발생 조건:** `advance_streams`가 per-env 제너레이터의 치명적 예외(`DataError`, `OSError`, CUDA/비디오 인코더 오류 등)를 `finished[i]`로 반환할 때, `engines/isaac/datagen.py:232-233`은 일반 실패 시도로 기록한 뒤 `continue`로 루프를 계속 진행한다.
- **영향 범위:** 손상된 시뮬레이션/인코더 상태로 실행이 계속되며 최종 `StageResult(status='completed')`가 반환되어 실패가 은폐된다.
- **최소 수정 방향:** `continue`를 `raise result`로 교체한다(또는 `abort_streams` 후 재발생, `engines/isaac/source.py:402`와 일치).
- **검증 방법:** Isaac vector datagen 단위 테스트에서 제너레이터가 `RuntimeError`를 던질 때 `run_vector`가 예외를 전파함을 검증.

### BUG-022: Isaac `evaluation.py`가 `env.close()` 전에 활성 USD 레이어가 들어 있는 `TemporaryDirectory`를 선삭제
- **심각도:** High
- **신뢰도:** CONFIRMED
- **파일:라인:** `robot_learning_workbench/src/robot_learning_workbench/engines/isaac/evaluation.py:129-158` (대조: `engines/isaac/{source,annotation,datagen}.py`)
- **원인 및 발생 조건:** `with tempfile.TemporaryDirectory(...) as temporary:`(line 132)가 `try:` 내부에 중첩되어 있고 `env.close()`는 바깥 `finally:`(line 157)에 있다. 정상 `return`(lines 135, 149)이나 예외 시 `TemporaryDirectory`가 먼저 삭제되어 활성 Omniverse USD Stage가 참조하는 `runtime/scene/static.usda` 등이 사라진 뒤 `env.close()`가 호출된다.
- **영향 범위:** PhysX/Kit/USD Stage 종료 중 파일 부재 경고 또는 크래시를 유발할 수 있다.
- **최소 수정 방향:** `with tempfile.TemporaryDirectory(...)`를 `try:` 바깥으로 끌어올려 `env.close()`가 디렉터리 삭제 전에 실행되게 한다.
- **검증 방법:** `robot_learning_workbench/tests/test_simulation_evaluation.py`에 모의 `env.close()` 호출 시점에 `runtime_directory`가 아직 존재함을 단언하는 테스트 추가.

### BUG-023: Isaac `reset_placements`가 비활성 `task_object`를 유령 충돌 장애물로 취급(MuJoCo 패리티 불일치)
- **심각도:** High
- **신뢰도:** CONFIRMED
- **파일:라인:** `robot_learning_workbench/src/robot_learning_workbench/engines/isaac/source.py:158-164`, `engines/isaac/env_cfg.py:152,163-164,414-418` (대조: `engines/mujoco/source.py:167-169`)
- **원인 및 발생 조건:** `env_cfg.py:414-418`은 `active_object_ids`에서 제외되어 PhysX에 스폰되지 않은 `task_object`까지 모두 `compiled_physics['objects']`에 담는다. `engines/isaac/source.py:161-164`는 `name not in initial['rigid_object']`인 경우 `else:` 분기로 빠져 해당 비활성 객체의 원시 포즈를 `occupied`에 추가한다. MuJoCo는 실제 컴파일된 바디(`b.object_body_ids`)만 순회한다.
- **영향 범위:** 다중 객체 Scene에서 일부 `task_object`만 활성화한 Recipe가 MuJoCo에서는 통과하고 Isaac에서는 존재하지 않는 유령 객체와의 충돌로 유효 배치를 거부한다.
- **최소 수정 방향:** `engines/isaac/source.py:158`에서 `present_objects(scene, env.cfg.workbench_active_objects)`에 속한 객체만 `occupied`에 포함시킨다.
- **검증 방법:** `robot_learning_workbench/tests/test_task_objects.py`에 비활성 `task_object` 위치로 활성 객체를 배치할 때 Isaac `reset_placements`가 통과함을 검증.

### BUG-024: `engines/isaac/evaluation.py:171`이 존재하지 않는 `env.cfg.workbench_settings`를 참조
- **심각도:** High
- **신뢰도:** CONFIRMED
- **파일:라인:** `robot_learning_workbench/src/robot_learning_workbench/engines/isaac/evaluation.py:171` (대조: `engines/isaac/env_cfg.py:383`)
- **원인 및 발생 조건:** `build_env_cfg()`는 `cfg.workbench_inputs`를 설정할 뿐 `workbench_settings` 속성은 코드베이스 어디에도 존재하지 않는다. `rollout_vector`에서 `hasattr(env.cfg, 'workbench_settings')`는 항상 `False`가 되어 정규화되지 않은 원본 `plan.input_documents['engine_config']`로 `execution_inputs()`를 재실행한다.
- **영향 범위:** `settings_for(plan)` 정규화(예: `active_object_ids` 주입, `package_root` 제거) 결과와 어긋나 `num_envs > 1` Isaac 평가가 실패하거나 설정이 괴리된다.
- **최소 수정 방향:** `urdf = env.cfg.workbench_inputs['robot_urdf']`로 직접 읽는다(`engines/isaac/source.py:379`, `engines/isaac/datagen.py:211`도 동일 정리).
- **검증 방법:** `robot_learning_workbench/tests/test_simulation_evaluation.py`에 정규화 전 원본 `engine_config`와 `workbench_inputs`가 다를 때 `rollout_vector`가 `workbench_inputs['robot_urdf']`를 사용함을 검증.

### BUG-025: `run.py:211-215`가 Scene Project 디렉터리 입력 시 정상 출력 경로를 오거부하고 `merge` `datasets` 튜플 검사를 누락
- **심각도:** High
- **신뢰도:** CONFIRMED
- **파일:라인:** `robot_learning_workbench/src/robot_learning_workbench/run.py:211-215` (대조: `recipe.py:430-436,646-654`)
- **원인 및 발생 조건:** `inputs.scene`이 `scene.json` 파일이 아니라 Scene Project 디렉터리일 때 `run.py:214`가 `boundary = source.parent`를 계산하여 프로젝트 한 단계 상위 폴더(`workspace/scenes/` 또는 `workspace/`) 전체를 금지 경계로 잡는다. 또한 `isinstance(value, tuple)`을 `continue`하여 `merge` 단계의 `inputs.datasets` 튜플을 경계 검사에서 완전히 제외한다.
- **영향 범위:** Scene Project 폴더와 같은 상위 디렉터리 아래 출력을 지정하면 `OUTPUT_EXISTS: immutable input boundary`로 오거부되며, `merge` 입력 내부로의 출력 시도가 사전 차단되지 않는다.
- **최소 수정 방향:** 튜플 값을 평탄화해 순회하고, `boundary = source.parent if (key == 'scene' and source.is_file()) else (source if source.is_dir() else None)`로 수정한다.
- **검증 방법:** `robot_learning_workbench/tests/test_run_claims.py` 또는 `test_recipe.py`에 Project 폴더 입력 + 형제 출력 허용 및 `merge` 입력 내부 출력 거부 테스트 추가.

### BUG-026: `codex_cli.py:drain(log)`이 자식 종료 후에도 512 KiB로 제한되어 대량 출력 시 `turn.completed` 누락
- **심각도:** High
- **신뢰도:** CONFIRMED
- **파일:라인:** `real2sim_builder/src/real2sim_builder/codex_cli.py:98,154,181`
- **원인 및 발생 조건:** `drain(log)`이 호출당 최대 `8 × 65536 = 512 KiB`만 읽는다. 자식 프로세스가 종료된 뒤에도 line 154와 `finally` line 181에서 단 한 번씩만 `drain(log)`를 호출하므로, 마지막 버스트에 512 KiB를 초과하는 JSONL(장문의 Blender/Python 셸 출력 등)이 쏟아지면 끝부분의 `turn.completed`가 파싱되지 않는다.
- **영향 범위:** 정상 완료된 Codex 턴이 `turn_completed: False` 또는 `MODELING_FAILED`로 오판되어 거부된다(`agent_workspace.py:975`).
- **최소 수정 방향:** `drain(log, drain_all=False)`를 추가해 `drain_all=True`일 때 EOF까지 루프를 돌리고 lines 154, 181에서 `drain_all=True`로 호출한다.
- **검증 방법:** `real2sim_builder/tests/test_codex_cli.py`에 600 KiB 이상 JSONL 출력 끝에 `turn.completed`가 있는 모의 프로세스 테스트 추가.

### BUG-027: `capture.py` Unbound 스냅샷 ID 형식 불일치 및 `startswith(prefix)` 접두사 충돌로 중복 제거 오작동
- **심각도:** High
- **신뢰도:** CONFIRMED
- **파일:라인:** `real2sim_builder/src/real2sim_builder/capture.py:133,136,147,429,743,883-884`
- **원인 및 발생 조건:** `_import_session`(line 429)은 `{source_dataset_id}_{sample_id}_{camera}` 형식을 쓰고 `snapshot_metadata`/`snapshot_ids`를 기록하지만, `register_unbound`(line 133)는 매니페스트 SHA가 포함된 `{session_id}_{sample_id}_{camera}` 형식을 쓰고 해당 필드를 누락한다. 또한 `_import_snapshots_transaction`(lines 883–884)은 `i.get('id', '').startswith(prefix)`로 중복을 판정한다.
- **영향 범위:** (1) Unbound 데이터셋에 새 스냅샷이 추가되어 SHA가 바뀌면 재임포트 시 기존 스냅샷 전체가 중복 등록됨; (2) `snap_1`과 `snap_1_a`처럼 ID 접두사가 겹치면 `snap_1_a` 임포트 후 `snap_1`이 영구 스킵됨.
- **최소 수정 방향:** `register_unbound`도 `source_dataset_id`를 사용하고 메타 필드를 일치시키며, 중복 판정은 접두사 매칭 대신 정확한 `(snapshot_id, source_dataset_id)` 또는 정확한 카메라 접미사 ID로 비교한다.
- **검증 방법:** `real2sim_builder/tests/test_capture_sensor_contract.py`에 성장한 unbound 데이터셋 재임포트 및 `snap_1`/`snap_1_a` 접두사 테스트 추가.

### BUG-028: `observations.py:propose_observations()`가 EXIF 회전을 무시해 회전된 사진에서 크래시 또는 180° 반전 좌표 검출
- **심각도:** High
- **신뢰도:** CONFIRMED
- **파일:라인:** `real2sim_builder/src/real2sim_builder/observations.py:485-487` (대조: `evidence.py:50-52`, `candidate.py:334`)
- **원인 및 발생 조건:** `add_image()`(`evidence.py:50-52`)는 `ImageOps.exif_transpose(im)` 적용 후의 `resolution`을 기록하지만, `observations.py:485`는 `Image.open(...).convert('RGB')`로 원시 픽셀을 그대로 읽는다.
- **영향 범위:** EXIF 회전 5–8(90°/270°) 스마트폰 사진은 line 487에서 `ValueError('Image resolution changed')`로 즉시 크래시하고, EXIF 회전 3(180°) 사진은 상하좌우 반전된 픽셀 좌표가 기록된다.
- **최소 수정 방향:** `ImageOps.exif_transpose(Image.open(...)).convert('RGB')`로 통일한다.
- **검증 방법:** `real2sim_builder/tests/` 관측 테스트에 EXIF orientation 6 및 3 JPEG fixture로 `propose_observations()` 정상 동작 검증.

### BUG-029: `real2sim_builder` CLI `register-views`가 항상 종료 코드 2를 반환
- **심각도:** High
- **신뢰도:** CONFIRMED
- **파일:라인:** `real2sim_builder/src/real2sim_builder/cli.py:165-169` (대조: `observations.py:334`)
- **원인 및 발생 조건:** `observations.register_views()`는 성공 시 `status='REGISTERED_ESTIMATED'`를 반환하지만 `cli.py:169`는 `result['status'] in ('DRAFT_READY', 'VISUAL_DRAFT_REVIEWED')`만 성공(exit 0)으로 인정한다.
- **영향 범위:** 정상 성공한 모든 `register-views` CLI 실행이 오류 종료 코드 2를 반환해 호출 스크립트/워커를 실패 처리한다.
- **최소 수정 방향:** line 169의 성공 조건에 `'REGISTERED_ESTIMATED'`를 반영한다.
- **검증 방법:** `real2sim_builder/tests/` CLI 테스트에 `register-views` 성공 반환 시 `exit_code == 0` 단언 추가.

### BUG-030: `validation.check()`의 Object Library USD 패리티 항상 실패 및 `evaluate_project()`의 미보정 카메라 크래시
- **심각도:** High
- **신뢰도:** CONFIRMED
- **파일:라인:** `real2sim_builder/src/real2sim_builder/validation.py:664-671`, `real2sim_builder/src/real2sim_builder/reconstruction.py:350`
- **원인 및 발생 조건:**
  1. `exporters/usd.py:56-62`는 `obj.get('object_asset')`가 있는 객체에 `/Scene/{name}/Asset` 참조 프림 1개만 생성하지만, `validation.py:664-671`은 무조건 `visual_i`/`collision_i` 프림 개수를 기대해 실패한다.
  2. `reconstruction.evaluate_project()`는 lines 338, 343에서 내부적으로 `pinhole_scene(scene)`을 써서 렌더/물리를 통과한 뒤, line 350에서 왜곡이 남은 원본 `scene`을 `mujoco.export()`에 직접 전달해 `ValueError`로 크래시한다.
- **영향 범위:** Object Library 자산을 포함한 Scene은 구조 패리티가 항상 `FAIL`이며, 카메라 왜곡 계수가 0이 아닌 Scene에서는 `evaluate_project()`가 중단된다.
- **최소 수정 방향:** `validation.py:664`에서 `object_asset` 분기를 추가해 `/Scene/{name}/Asset` 참조 경로를 검증하고, `reconstruction.py:350`에 `pinhole_scene(scene)`을 전달한다.
- **검증 방법:** `real2sim_builder/tests/test_object_assets.py` 및 `test_builder_export.py`에 Object Library 자산 + 비영 왜곡 카메라 Scene으로 `evaluate_project()`/`validation.check()` 통과 테스트 추가.

### BUG-031: `fit_markerless()`의 `automatic_diagnostics` 가드 누락으로 holdout 오염 및 `undistort_evidence()` `None` 크래시
- **심각도:** High
- **신뢰도:** CONFIRMED
- **파일:라인:** `real2sim_builder/src/real2sim_builder/calibration/markerless.py:582-590`, `real2sim_builder/src/real2sim_builder/calibration/geometry.py:830-832`, `calibration/camera.py:181,219`
- **원인 및 발생 조건:**
  1. `fit_markerless(..., automatic_diagnostics=False)` 기본 모드에서 `observations()`(line 566)는 `train_tracks`를 `[]`로 비활성화한다. 그러나 line 582(`if held and not train_tracks and len(wrist_views) >= 3:`)가 `automatic_diagnostics`를 확인하지 않아 SIFT+RANSAC을 강제 실행하고 `held`에서 3장 이상을 `train`으로 이동시킨 뒤, 재호출된 `observations()`가 그 트랙을 다시 버린다.
  2. `undistort_evidence()`(`geometry.py:830-832`)는 `raw_distortion['value'] is None`일 때 `np.asarray(None, float)` → `array(nan)`을 만들고 `bool(np.any(nan))`이 `True`가 되어 `rectification_parameters()`에서 크래시한다.
- **영향 범위:** Holdout 검증 분할이 무의미하게 축소·오염되며, 부분 초기화된 카메라(`distortion: null`)가 포함된 프로젝트의 증거 보정이 실패한다.
- **최소 수정 방향:** `markerless.py:582`에 `automatic_diagnostics and`를 추가하고, `geometry.py:830`과 `camera.py:181,219`에서 `value is None`을 먼저 가드한다.
- **검증 방법:** `real2sim_builder/tests/test_builder_calibration.py`에 `automatic_diagnostics=False` holdout 보존 테스트 및 `distortion.value = None` `undistort_evidence` 테스트 추가.

### BUG-032: Builder 렌더러/익스포터 3종 결함 — `IsaacRenderer.release_cameras()` 잔류 해상도, `mjcf_articulation` `offwidth` 덮어쓰기, Blender ID 마스크 AA 오염
- **심각도:** High
- **신뢰도:** CONFIRMED
- **파일:라인:** `real2sim_builder/src/real2sim_builder/isaac_render.py:77,145-157`, `exporters/mjcf_articulation.py:352,366`, `rendering.py:70-72,178-206`
- **원인 및 발생 조건:**
  1. `IsaacRenderer.release_cameras()`는 `self.cameras`만 비우고 `self.resolutions`를 지우지 않아, 같은 `camera_id`의 서로 다른 해상도 외부 사진(가로/세로 등)을 연속 렌더할 때 line 77에서 `ValueError('Isaac camera resolution changed')`로 크래시한다.
  2. `exporters/mjcf_articulation.py:352`는 `legacy_state=False`일 때 카메라 원본 해상도를 보존하지만, line 366이 `_apply_revision_lighting(..., cfg.width, cfg.height)`를 호출해 `<global offwidth/offheight>`를 640×480으로 덮어쓴다.
  3. `rendering.py:70-72,178-206`의 Blender Cycles ID 마스크 패스가 `samples=16`과 `BLACKMAN_HARRIS` 안티앨리어싱을 켜 둔 채 `index`를 RGB로 인코딩해, 경계 픽셀이 중간 정수 ID로 블렌딩되어 **다른 객체 마스크**로 오분류된다.
- **영향 범위:** 다해상도 Isaac 비교 크래시, HD 카메라 포함 exported `scene.xml`의 MuJoCo 프레임버퍼 오류, Blender 마스크 기반 IoU/중심점 진단 왜곡.
- **최소 수정 방향:** (1) `release_cameras()`에서 `self.resolutions`도 제거; (2) `legacy_state=False` 시 모든 카메라 최대 해상도로 `offwidth/offheight` 설정; (3) ID 패스 동안 `samples=1`, `use_denoising=False`, `pixel_filter_type='BOX'`, `filter_width=0.01`, `dither_intensity=0` 적용 후 복원.
- **검증 방법:** `real2sim_builder/tests/test_builder_export.py` 및 `test_isaac_render.py`에 1280×720 카메라 export `offwidth` 확인, `release_cameras()` 후 해상도 변경 테스트 추가.

### BUG-033: Builder GUI `start_worker()` `PYTHONPATH` 누락 및 Workbench `pyproject.toml` `ui`/`simulation` extra 의존성 누락
- **심각도:** High
- **신뢰도:** CONFIRMED
- **파일:라인:** `real2sim_builder/src/real2sim_builder/ui.py:137-140`, `robot_learning_workbench/pyproject.toml:14,18`
- **원인 및 발생 조건:**
  1. `real2sim_builder/ui.py:137-140`은 워커 `PYTHONPATH`를 `[real2sim_builder/src, scene_contract/src]`로만 구성하고 `robot_learning_workbench/src`를 빼먹는다(`export.py`, `capture.py`, `registration.py`가 `robot_learning_workbench`를 import함).
  2. `robot_learning_workbench/pyproject.toml`의 `ui` 및 `simulation` extra에 `real2sim-builder`가 선언되어 있지 않으나 `engines/mujoco/model.py:13`과 `ui/session_operations.py:3` 등이 최상위에서 무조건 import한다.
- **영향 범위:** 비-editable 환경에서 Builder 단독 GUI Export/Import 및 `pip install robot-learning-workbench[ui]`/`[simulation]` 설치가 `ModuleNotFoundError`로 실패한다.
- **최소 수정 방향:** `ui.py:137`에 `robot_learning_workbench/src`를 추가하고(단기), `pyproject.toml` `ui`/`simulation` extra에 `"real2sim-builder>=0.1,<0.2"`를 명시한다(중장기는 `ARCH-001`로 순환 해소).
- **검증 방법:** `robot_learning_workbench/tests/test_offline_dependencies.py` 확장 및 `ui.py` 워커 env 단위 테스트 추가.

### BUG-034: ROS 2 브리지의 LeRobot 데이터셋 `AttributeError` 크래시 및 Real 에피소드 `/tf` P2 오프셋 미적용
- **심각도:** High
- **신뢰도:** CONFIRMED
- **파일:라인:** `adapters/ros2/export_episode.py:97-99,135-149,162-166` (대조: `data/review.py:12,19-21`, `data/real_evaluation.py:107-109`)
- **원인 및 발생 조건:**
  1. `EpisodeReview.__init__`(`review.py:12,19-21`)은 `ep.format == 'isaac_hdf5'`일 때만 `self.group`을 할당한다. LeRobot 데이터셋을 `export_episode.py:97`에 넣으면 `review.group is None` 평가에서 의도한 `ValueError` 대신 `AttributeError`로 크래시한다.
  2. `engine == 'real'` 에피소드의 `obs/policy/joint_pos`는 P2 보정 전 원시 `q_measured`(`real_model_rad`)이며 P2 보정 후 각도는 `obs/evaluation/policy_observation_rad`에 있다. `export_episode.py:136-137`은 원시 `q_measured`를 P2 캘리브레이션된 Scene의 `execution_urdf` FK에 바로 넣어 `/tf`를 생성한다(현재 P2 `shoulder_lift` 오프셋 `0.0663 rad ≈ 3.8°`).
- **영향 범위:** LeRobot 입력 시 미처리 크래시; Real 에피소드 RViz2 재생 시 로봇 링크·`eef`·`wrist_camera_optical_frame`이 캘리브레이션된 Scene 및 Side 이미지 대비 ~3.8°(끝단 ~1–2 cm) 어긋난다.
- **최소 수정 방향:** `review.py`에 `self.group = None` 초기화 및 `getattr(review, 'group', None)` 가드를 추가하고, `real` 에피소드의 `/tf` FK는 P2 보정된 `sim_model_rad`(`obs/evaluation/policy_observation_rad` 또는 패키지 `effective_calibration.json` 기반 `DeviceJointAdapter`)를 사용하며 `episode.json`에 `joint_space`를 명시한다.
- **검증 방법:** `robot_learning_workbench/tests/test_ros2_bridge.py`에 LeRobot `EpisodeReview` 스텁 `ValueError` 검증 및 비영 P2 오프셋 `real` 에피소드 `/tf` 정렬 테스트 추가.

### BUG-035: `scene_contract.naming.copy_named()` 동시 실행 시 `.copy-*` 임시 파일 반환 및 `FileNotFoundError` 레이스
- **심각도:** High
- **신뢰도:** CONFIRMED
- **파일:라인:** `scene_contract/src/scene_contract/naming.py:32-50`
- **원인 및 발생 조건:** `copy_named()`가 `parent` 내부에 `.copy-*` 임시 파일을 생성하면서(line 42), 중복 검사 루프(`for file in parent.iterdir():`, lines 40–41)가 `.copy-*`를 건너뛰지 않고 `FileNotFoundError`도 잡지 않는다. 호출자 A가 복사 완료 직후 `finally: pending.unlink()` 전에 호출자 B가 스캔하면 B가 A의 `.copy-*` 경로를 매칭해 반환하고, 직후 A가 그 파일을 삭제한다.
- **영향 범위:** 동시 evidence/자산 복사 시 이미 삭제된 임시 경로 반환(데이터 유실) 또는 `FileNotFoundError` 크래시 발생.
- **최소 수정 방향:** `sorted(parent.iterdir())`로 순회하되 `file.name.startswith('.copy-')`를 건너뛰고 `source_size`를 루프 밖으로 빼며 항목별 `FileNotFoundError`를 무시한다.
- **검증 방법:** `scene_contract/tests/test_storage_names.py`에 동일 바이트의 `.copy-temp` 파일이 디렉터리에 있을 때 `copy_named()`가 이를 무시하고 영구 경로를 반환하는지 검증.

### BUG-036: `SessionClient`가 무해한 `stderr`를 `error`로 라우팅해 자동 Teleop 중단 + `Window.closeEvent()` 크래시/무한 대기
- **심각도:** High
- **신뢰도:** CONFIRMED
- **파일:라인:** `robot_learning_workbench/src/robot_learning_workbench/ui/session_client.py:18,111-117`, `ui/app.py:97-119`, `ui/session_page.py:475`, `ui/real_sim_page.py:334`
- **원인 및 발생 조건:**
  1. `operations.py:323`이 모든 stdout을 `stderr`로 리다이렉트하고 `jobs.py:15`가 이를 `BackendJob.log`로 방출하는데, `session_client.py:18`이 `self.job.log.connect(self.error)`로 연결했다. `CapturePage.show_error()`와 `RealSimPage.show_error()`는 에러 수신 시 무조건 `self.start_pending = False; self.request_control = False`를 실행해, 무해한 라이브러리 경고(`lerobot`/`mujoco`/`torch`/`pyserial`) 한 줄만 떠도 자동 Teleop 진입이 취소된다.
  2. `Window.closeEvent()`(`app.py:100-109`)는 500ms마다 `page.cancel_run()`을 반복 호출하지만 `SessionClient.cancel()`/`finish()`는 중복 방지 가드나 예외 처리가 없어 매 500ms 새 UUID 명령+`fsync`를 스팸하고 워커 종료 타이밍에 미포착 예외(`SIGABRT`)를 낼 수 있다. 또한 `catalog_timer`/`WorkflowPage.timer`를 멈추기 전에 모든 `BackendJob` 종료를 타임아웃 없이 영구 대기한다.
- **영향 범위:** 연결 시 자동 Teleop 오취소, 앱 종료 시 `SIGABRT` 크래시 또는 영구 종료 불가(hang).
- **최소 수정 방향:** `SessionClient.log` 시그널을 분리해 `job.log`를 로그 창에만 기록하고, `cancel()`/`finish()`를 멱등·예외 안전하게 만들며, `closeEvent()`에서 스폰 타이머 즉시 중지 + 조회성 `BackendJob` 중단 + 유한 타임아웃 후 `kill()`을 적용한다.
- **검증 방법:** `robot_learning_workbench/tests/test_workbench_window.py` 및 `test_real_sim_page.py`에 stderr 경고 출력 시 `request_control` 유지 테스트 및 종료 시 중복 `cancel` 미발행/타임아웃 종료 테스트 추가.

### BUG-037: `ObjectLibraryDialog` Escape 종료 시 OpenGL/서브프로세스 누수(+7개 모달 `QDialog` 누수) 및 `ReviewClient` 영구 교착
- **심각도:** High
- **신뢰도:** CONFIRMED
- **파일:라인:** `robot_learning_workbench/src/robot_learning_workbench/ui/object_library.py:192` (`scene_inputs.py:58,145`, `real_sim_page.py:140-143`, `workflow.py:94`, `snapshot_table.py:92`, `pipeline_settings.py:276-277`, `curation.py:452-453`), `ui/review_client.py:44-61`, `ui/review_worker.py:16-33`
- **원인 및 발생 조건:**
  1. `QDialog`에서 Escape는 `done(Rejected)`만 호출하고 `closeEvent()`를 우회한다. `ObjectLibraryDialog`는 `closeEvent()`만 오버라이드하여 Escape 종료 시 `AssetViewport` GL 리소스와 `self.job` 프로세스가 정리되지 않는다. 또한 7개 `.exec()` 호출부가 `WA_DeleteOnClose`/`deleteLater()` 없이 부모 위젯에 다이얼로그를 생성해 닫힌 뒤에도 메모리(`QOpenGLWidget`, 고해상도 `QPixmap`, `QProcess`)가 누적 누수된다.
  2. `review_worker.py`는 `sys.stdout`을 `stderr`로 우회하지 않아 라이브러리 출력이 JSON-line IPC 스트림을 오염시킬 수 있고, `review_client.py:48-50`은 `ValueError` 시 `self.inflight = None`을 초기화하지 않고 `continue`해 이후 모든 요청을 영구 차단한다.
- **영향 범위:** 장기 세션 시 GPU/RAM/프로세스 누수; Curation 리뷰 스크러빙/재생 영구 먹통.
- **최소 수정 방향:** `ObjectLibraryDialog.done()` 오버라이드 + 7개 모달에 `deleteLater()` 적용; `review_worker.py`에서 실제 stdout 분리 후 `sys.stdout`→`sys.stderr` 우회 및 `review_client.py:49`에서 `self.inflight = None` 복구.
- **검증 방법:** `robot_learning_workbench/tests/test_ui_contracts.py`에 Escape 종료 시 리소스 정리 및 잘못된 JSON 라인 수신 후 `ReviewClient` 복구 테스트 추가.

### BUG-038: `SourceSettings.update_choice()`의 빈 YAML 스칼라 문법 파괴 및 `DeviceSetup` 모달 `QInputDialog` 재진입 크래시
- **심각도:** High
- **신뢰도:** CONFIRMED
- **파일:라인:** `robot_learning_workbench/src/robot_learning_workbench/ui/source_settings.py:204-218`, `ui/recipe_editor.py:62`, `ui/device_setup.py:142-149`
- **원인 및 발생 조건:**
  1. YAML 키 값이 비어 있을 때(`scene:\n`) PyYAML은 `start_mark.index == end_mark.index`(콜론 직후, 공백 없음)를 반환한다. `source_settings.py:217`의 문자열 슬라이싱이 `scene:"/path"`(공백 누락)를 생성해 `yaml.safe_load`가 실패하는 깨진 YAML을 만든다. (`recipe_editor.py:62`도 비원자적 `write_text` 사용.)
  2. `DeviceSetup.calibration_progress()`는 80ms `SessionClient.poll()` 타이머 콜백 안에서 모달 `QInputDialog.getText()`를 열어 중첩 이벤트 루프를 돌린다. 대화상자가 열린 사이 워커가 종료/타임아웃되면 `self.calibration_client.running == False`가 되고, 확인 클릭 시 line 149의 `send()`가 `try/except` 없이 `ValueError`를 발생시킨다.
- **영향 범위:** Source 설정 변경 시 YAML 에디터 파괴 및 폼 잠김; SDK 캘리브레이션 타임아웃 시 Qt 슬롯 미포착 예외 크래시.
- **최소 수정 방향:** `source_settings.py:217`에서 직전 문자가 `:`이면 공백 삽입 + `yaml.safe_load` 사전 검증(또는 `RecipeEditor.update()` 재사용), `recipe_editor.py:62` 원자적 저장; `device_setup.py:142-149`는 `QTimer.singleShot(0, ...)` 지연 표시 + `running` 확인 및 `try/except` 가드.
- **검증 방법:** `robot_learning_workbench/tests/test_source_safety_ui.py` 및 `test_precision_ui.py`에 빈 스칼라 `update_choice` YAML 파싱 검증 및 워커 종료 후 `QInputDialog` 확인 테스트 추가.

---

## Medium

### BUG-039: `DeviceJointAdapter.sim_to_real()` 비감쇠 10회 고정점 반복의 수렴 실패 위험
- **심각도:** Medium
- **신뢰도:** CONFIRMED
- **파일:라인:** `robot_learning_workbench/src/robot_learning_workbench/robot/effective_profile.py:290-316`, `robot/calibration.py:52`
- **원인 및 발생 조건:** `EffectiveJointCalibration`은 `|sag_rad_per_nm| <= 0.5`를 허용하지만 `sim_to_real()`은 10회 비감쇠 피카드 반복(`estimate + residual / scale`)만 수행한다. 손목 카메라 하중 등으로 `|sag * d(tau)/dq / scale|`가 큰 자세에서는 10회 내 미수렴/진동해 `ValueError`를 발생시킨다.
- **영향 범위:** 유효한 sag 보정 프로필에서 고토크 자세 진입 시 실물 정책 실행(`live.py:299`)이 중단된다.
- **최소 수정 방향:** 감쇠 계수(under-relaxation) 또는 유한차분 1D/Newton-Raphson 보정과 직전 틱 warm-start를 적용한다.
- **검증 방법:** `robot_learning_workbench/tests/test_pipeline_effective_calibration.py`에 `sag_rad_per_nm = 0.5` 고토크 자세 역변환 수렴 테스트 추가.

### BUG-040: 휘발성 USB `port` 포함 identity 비교 및 `offline.py`의 Leader `id`(`.json`) 무조건 불일치
- **심각도:** Medium
- **신뢰도:** CONFIRMED
- **파일:라인:** `robot_learning_workbench/src/robot_learning_workbench/robot/configuration.py:112`, `robot/live.py:48`, `robot/offline.py:117`
- **원인 및 발생 조건:** `registration.py:42`와 `precision.py:21`은 `identity['port']`를 휘발성 로컬 메타로 취급하지만 `configuration.py:112`와 `live.py:48`은 `port`까지 포함해 동치 비교한다. 또한 `offline.py:117`은 `profile['identity']['id'] != cfg.id`를 비교하는데, Leader의 `identity['id']`는 항상 `'<id>.json'`(`devices.py:107`)이므로 모든 Leader 프로필에서 무조건 실패한다.
- **영향 범위:** `/dev/ttyACM*` 재열거 시 Scene 관측 바인딩 실패; Leader 프로필 오프라인 검사 100% 실패.
- **최소 수정 방향:** `port` 제외 비교 헬퍼로 통일하고, `offline.py:117`에서 `role == 'leader'`일 때 `Path(device['calibration_path']).name`과 비교한다.
- **검증 방법:** `robot_learning_workbench/tests/test_robot_offline_stages.py`에 `role='leader'` 및 변경된 `/dev/ttyACM1` 포트 테스트 추가.

### BUG-041: `RenderProcess.close()` 프로세스 그룹 종료 레이스, `writer.shutdown(wait=True)` 행, 세션 종료 ACK/lock 레이스
- **심각도:** Medium
- **신뢰도:** CONFIRMED
- **파일:라인:** `robot_learning_workbench/src/robot_learning_workbench/robot/render_transport.py:131-141`, `robot/session.py:41,101-120,146`, `robot/real_sim.py:92,118-123,226-229,252-255`, `robot/teleop_loop.py:29,34-36`, `robot/render_worker.py:34`
- **원인 및 발생 조건:**
  1. `RenderProcess.close()`가 `os.killpg`에서 `ProcessLookupError`를 잡지 않고, 리더가 먼저 종료된 경우 손자 프로세스(Isaac/Kit 등)를 정리하지 못한다.
  2. `session.py`, `real_sim.py`, `scene_observation.py`에서 `writer_ready` 타임아웃 후 `writer.shutdown(wait=True)`가 무한 대기할 수 있다.
  3. `RealSimSession.dispatch()`가 `control.stop()`을 `try/except` 밖에서 호출해 실패 시 `cancel` ACK가 누락되고, `RealSimSession.close()`가 `effect='unknown'`을 `'not_applied'`로 덮어쓰며, `HardwareSession.command()`는 `close()` 실패 시 `cancel`을 `'rejected'`로 ACK한다. `last_heartbeat_ns`/`rows`/`last_attempt`도 락 없이 스레드 간 공유된다. `render_worker.py:34`는 `physics` 모드에서 `configure_device_sync` 미존재 시 `AttributeError`를 낸다.
- **영향 범위:** 종료 시 고아 GPU 자식 프로세스 또는 워커 행(hang), 잘못된 `cancel` ACK/물리 effect 마스킹.
- **최소 수정 방향:** `killpg` 예외 가드 + 타임아웃 시 executor 자식 종료 후 `shutdown(wait=False, cancel_futures=True)`; stop/close 예외 시 `cancel` ACK 및 `effect='unknown'` 보존; `control.lock`으로 공유 상태 보호; `render_worker.py:34` `comparison` 가드.
- **검증 방법:** `robot_learning_workbench/tests/test_session_runtime.py` 및 `test_real_sim_observation.py`에 종료 실패/타임아웃/하트비트 동시성 테스트 추가.

### BUG-042: 시리얼/카메라 핸들 정리 및 중복 검증 누락, `Follower.connect()` 커널 `TIOCEXCL` 누락
- **심각도:** Medium
- **신뢰도:** CONFIRMED
- **파일:라인:** `robot_learning_workbench/src/robot_learning_workbench/robot/sdk_calibration.py:29-31`, `robot/scene_observation.py:31-36,64`, `robot/devices.py:129-131`
- **원인 및 발생 조건:** `sdk_calibration.py:31`은 `bus.is_connected` 확인 없이 `disconnect()`를 호출해 연결 실패 원인을 마스킹하고 `closePort()` 폴백이 없다. `scene_observation.py:64`는 정수 카메라 인덱스(`0`)에 `/dev/video` 접두사를 붙이지 않아 `0`과 `'/dev/video0'` 중복 오픈을 허용한다. `Follower.connect()`는 `/tmp` `flock`만 쓰고 `CalibrationDevice`(`devices.py:329`)가 쓰는 커널 `TIOCEXCL`을 생략해 외부 프로세스의 시리얼 간섭을 막지 못한다.
- **영향 범위:** 연결 실패 원인 은폐, 시리얼 FD 누수, 동일 카메라 중복 오픈, 외부 툴의 실시간 모터 버스 간섭 가능성.
- **최소 수정 방향:** `is_connected` 확인 + `closePort()` 폴백 적용, 카메라 경로 정규화 공통화, `Follower.connect()`에 `TIOCEXCL` 추가.
- **검증 방법:** `robot_learning_workbench/tests/test_sdk_setup.py` 및 `test_scene_observation.py`에 연결 실패/중복 카메라(`0` vs `/dev/video0`) 테스트 추가.

### BUG-043: `recipe.py:693`이 `code_files` 생성 이후 `code_names`에 `attempt_progress.py`를 추가해 코드 해시에서 누락
- **심각도:** Medium
- **신뢰도:** CONFIRMED
- **파일:라인:** `robot_learning_workbench/src/robot_learning_workbench/recipe.py:688-696`
- **원인 및 발생 조건:** `code_files` 딕셔너리가 line 688에서 완성된 뒤 line 693에서 `code_names += ['attempt_progress.py']`를 수행하여 죽은 코드가 되었다. 또한 `datagen` 단계에서 핵심 SE(3) 리타게팅 모듈인 `generation/reference/*.py`도 `code_names`에서 누락되어 있다.
- **영향 범위:** `PreparedRun.code_identity`와 `verify_prepared_inputs()`가 `attempt_progress.py` 및 `generation/reference/*.py` 변경을 감지하지 못한다.
- **최소 수정 방향:** `attempt_progress.py` 및 `generation/reference/*.py` 추가를 line 688 이전으로 이동한다.
- **검증 방법:** `robot_learning_workbench/tests/test_recipe_preparation.py`에서 `annotation`/`datagen`/`simulation_evaluation`의 `code_identity`에 `attempt_progress.py`가 포함됨을 단언.

### BUG-044: MuJoCo ↔ Isaac 단계 패리티 결함 4종 (`TaskError` 조기 `break`, `placements` 누락, 혼합 배치 장애물 제거, 누적 시도 가드 생략)
- **심각도:** Medium
- **신뢰도:** CONFIRMED
- **파일:라인:** `robot_learning_workbench/src/robot_learning_workbench/engines/isaac/datagen.py:167,172-174,235`, `engines/isaac/source.py:124-134,154-155`, `engines/mujoco/source.py:157-158`, `engines/mujoco/evaluation.py:136-138`
- **원인 및 발생 조건:**
  1. `engines/isaac/datagen.py:167`은 단일 env에서 첫 `TaskError` 시 `continue` 대신 `break`로 DataGen 전체를 조기 종료한다.
  2. 비-`random_workspace` 배치에서 Isaac `datagen.py:172-174,235`와 `source.py:124-134`가 `placements` 메타데이터를 버린다.
  3. `engines/mujoco/source.py:157-158` 및 `engines/isaac/source.py:154-155`는 Recipe 내 단 하나의 객체만 `random_workspace`여도 모든 형제 객체의 `occupied`에서 `background`/`workspace` 충돌체를 제거한다.
  4. `engines/mujoco/evaluation.py:136-138`은 누적 시도 상한 검사 전에 `rollout_parallel`로 분기해 이미 완료된 평가의 multi-env 재개 시 `ValueError` 대신 0건 `completed`를 반환한다.
- **영향 범위:** 동일 Recipe의 MuJoCo/Isaac 실행 결과·메타데이터 불일치 및 혼합 배치 시 배경 충돌체 관통.
- **최소 수정 방향:** `datagen.py:167`을 `continue`로 변경, `placements` 무조건 기록, `background`/`workspace` 제외는 `tasks/placement.py`에서 `WorkspaceParams` 객체에 한해 적용, `mujoco/evaluation.py` 누적 가드를 line 136 위로 이동.
- **검증 방법:** `robot_learning_workbench/tests/test_random_workspace.py`, `test_placement.py`, `test_simulation_evaluation.py`에 각 패리티 테스트 추가.

### BUG-045: `StableGrasp.update()`의 `dt_s` 정확 동치 비교 및 `trackers_for`의 `1/30` 하드코딩으로 유효 30Hz 설정 거부
- **심각도:** Medium
- **신뢰도:** CONFIRMED
- **파일:라인:** `robot_learning_workbench/src/robot_learning_workbench/tasks/pick_place.py:66`, `tasks/evaluation.py:36`, `engines/mujoco/source.py:144`
- **원인 및 발생 조건:** `engines/isaac/source.py:22`는 `np.isclose(dt * decimation, 1/30)`를 허용하지만(예: `1/210 * 7`), `tasks/evaluation.py:36`은 `'control_dt_s': 1/30`을 하드코딩하고 `tasks/pick_place.py:66`은 `sample.get('dt_s') != self.dt` 정확 동치를 요구한다. `engines/mujoco/source.py:144`도 `!= 1/30` 정확 동치를 사용한다.
- **영향 범위:** 1 ULP라도 `1/30`과 다른 유효 30Hz 타임스텝 설정이 첫 스텝에서 `TASK_SAMPLE_INVALID`로 실패하거나 MuJoCo에서 거부된다.
- **최소 수정 방향:** `trackers_for`에 실제 `dt_s`(`env.step_dt` 등)를 전달하고 `pick_place.py:66`, `mujoco/source.py:144`에 `np.isclose(..., rtol=1e-9, atol=0)`을 적용한다.
- **검증 방법:** `robot_learning_workbench/tests/test_pick_place.py`에 `dt = 1/210, decimation = 7` 테스트 추가.

### BUG-046: MuJoCo와 Isaac 간 Native HDF5 관측/상태 스키마 불일치
- **심각도:** Medium
- **신뢰도:** CONFIRMED
- **파일:라인:** `robot_learning_workbench/src/robot_learning_workbench/engines/mujoco/{source,annotation,datagen,evaluation}.py` vs `engines/isaac/{source,annotation,datagen,evaluation}.py`
- **원인 및 발생 조건:** Isaac 4단계는 `obs/policy/joint_vel`을 기록하지만 MuJoCo는 `joint_velocities`를 계산해 두고도 `data/recording.py:record_frame`이 쓰지 않아 4단계 모두 누락된다. MuJoCo DataGen은 `states/finger_contact`만, Isaac DataGen은 `states/contact_force_w`만 기록한다. Isaac Annotation(`engines/isaac/annotation.py:169,205`)은 `publish_annotation`을 우회해 `source_metadata`를 누락한다.
- **영향 범위:** 엔진 혼용 데이터셋이나 다운스트림 분석/학습 파이프라인에서 키 부재 오류 및 계보 메타 누락이 발생한다.
- **최소 수정 방향:** `data/recording.py:record_frame`에서 `joint_velocities` 존재 시 `obs/policy/joint_vel`을 공통 기록하고, Isaac DataGen에 `states/finger_contact` 추가, Isaac Annotation을 `publish_annotation` 경유로 통일한다.
- **검증 방법:** `robot_learning_workbench/tests/test_native_dataset.py`에 MuJoCo/Isaac 기록 키 집합 동치 검증 추가.

### BUG-047: `PlacementPreview` 재오픈 시 EGL 누수, 초기 모니터 크래시 누락, `sys.modules` 캐시 vs 디스크 해시 괴리, 상대경로 크래시
- **심각도:** Medium
- **신뢰도:** CONFIRMED
- **파일:라인:** `robot_learning_workbench/src/robot_learning_workbench/engines/mujoco/placement_worker.py:42-45`, `run.py:154-168,224`, `tasks/registry.py:183,224`, `scene_migration.py:23`
- **원인 및 발생 조건:**
  1. `placement_worker.py:42-45`가 두 번째 `open` 시 기존 `preview.close()` 없이 덮어써 `mujoco.Renderer`/EGL 컨텍스트가 누수된다.
  2. `run.py:160`은 `worker_identity` 기록 전 `--monitor` 프로세스가 크래시하면 `None != process.pid`로 조기 반환해 런이 `unknown`/`exit_code=None`에 고착된다. 또한 `run.py:224`는 이전 예약의 `run_dir`이 삭제된 상태에서 `resume: true` 시 `RunError`로 크래시한다.
  3. `tasks/registry.py:183,224`는 `sys.modules` 캐시 모듈을 쓰면서 디스크의 최신 바이트를 해싱해 UI 프로세스에서 태스크 파일 수정 시 메모리 검증기와 워커 실행 코드가 괴리된다.
  4. `scene_migration.py:23`은 `resolve()` 없는 `target.relative_to(workspace)` 호출로 상대/심볼릭 경로에서 `ValueError`를 낸다.
- **영향 범위:** 프리뷰 GPU 컨텍스트 누수, 초기 크래시 원인 은폐, `resume` 오실패, stale 태스크 모듈 검증 통과.
- **최소 수정 방향:** `placement_worker` 재오픈 시 기존 `preview.close()`; `run.py:160` `child_pid is not None and child_pid != process.pid` 조건 보강 및 line 224 `RunError` 처리; `registry.py` 모듈 디스크 해시 변경 시 reload/거부; `scene_migration.py:10` `target = Path(target).resolve()`.
- **검증 방법:** `test_worker_exit_status.py`, `test_task_registry.py`, `test_placement_editor.py`, `test_scene_migration.py`에 각 회귀 테스트 추가.

### BUG-048: `NativeRun` 락/세그먼트 누수 및 미디어 선검증 부재 + 제너레이터 조기 종료 시 HDF5/PyAV 핸들 누수
- **심각도:** Medium
- **신뢰도:** CONFIRMED
- **파일:라인:** `robot_learning_workbench/src/robot_learning_workbench/data/native.py:234-240,297,302-305,349-366`, `data/curation.py:286-291,385-398,409,412`, `data/review.py:19-31,46-53,72-75,113-116`, `data/quality.py:45-53`
- **원인 및 발생 조건:**
  1. `NativeRun.__init__`에서 `.writer.lock` 획득 후 초기화 실패 시 `self._lock.close()` 가드가 없어 `RUN_ACTIVE`가 남는다; `NativeSegment.commit()`이 `owner._pending`에서 세그먼트를 제거하지 않아 전체 런 메타가 RAM에 누적된다; `write_episode()`가 미디어 검증 전에 HDF5에 먼저 기록한다.
  2. `_chunks`/`_video_frames` 제너레이터가 `with h5py.File`/`with av.open`을 감싸고 있으나 호출부가 `next(...)` 또는 조기 `break` 후 제너레이터를 닫지 않는다. `EpisodeReview`도 컨텍스트 매니저와 초기화 롤백이 없다.
- **영향 범위:** 장기 실행/리뷰 UI에서 네이티브 FFmpeg 디코더 버퍼(~10–30 MB/개) 및 HDF5/락 FD 누수, 다중 에피소드 세그먼트 부분 오염.
- **최소 수정 방향:** `NativeRun.__init__`/`close()` 정리 보강, `commit()` 시 `_pending` 제거, `write_episode` 미디어 선검증; `contextlib.closing()` 적용 및 `EpisodeReview.__enter__/__exit__` 추가.
- **검증 방법:** `robot_learning_workbench/tests/test_native_dataset.py` 및 `test_curation.py`에 초기화 실패 후 재오픈, 미디어 실패 시 HDF5 미오염, `EpisodeReview` 컨텍스트 종료 후 FD 반환 검증.

### BUG-049: 분수 FPS(`30000/1001`) 파싱 크래시, 10µs 과잉 CFR 오차, 카메라 키 순서 민감 비교, `validate_dataset` 시계 오류 및 `revisions.py` 깨진 provenance
- **심각도:** Medium
- **신뢰도:** CONFIRMED
- **파일:라인:** `robot_learning_workbench/src/robot_learning_workbench/data/native.py:358`, `data/lerobot.py:31,188,193,198,396-397,421`, `data/curation.py:383,393`, `data/validation.py:121-123,160,176`, `data/revisions.py:20,101,109,114-120`
- **원인 및 발생 조건:**
  1. `native.py:358`이 `str(stream.average_rate)`(`'30000/1001'` 등)를 저장하지만 `lerobot.py`/`curation.py`/`review.py`가 `float(...)`로 파싱해 크래시한다(`frame.pts is None`도 미가드).
  2. `lerobot.py:198`과 `curation.py:393`의 `1e-5` s(10µs) PTS 허용 오차가 밀리초 타임베이스(`1/1000`) 정상 30fps MP4(`3.33e-4` s 지터)를 거부한다.
  3. `lerobot.py:421`이 `tuple(ep.media) != cameras`로 딕셔너리 삽입 순서를 비교한다.
  4. `validation.py:176`이 실제 시계 `clock` 대신 합성 `times`를 `_video_clock`에 전달하고 `('side', 'wrist')`만 하드코딩한다.
  5. `revisions.py:114-120`은 직후 삭제되는 `staging/selection.json`의 `identity`를 `split_provenance`에 저장하고 `val.json`에도 `actual_train_fraction`을 기록하며 `mkdtemp`(`0o700`) 권한 그대로 발행하고 `'test'` 분할을 거부한다.
- **영향 범위:** 외부 MP4/NTSC 데이터셋 및 다중 데이터셋 병합 실패, LeRobot 영상 클록 스큐 은폐, 깨진 분할 리비전 계보.
- **최소 수정 방향:** 공용 `parse_fps()` (`float(Fraction(...))`), PTS 허용 오차 `max(1e-5, float(stream.time_base))`, `set(ep.media) != set(cameras)`, `validation.py:176`에 `clock` 및 전체 카메라 전달, `revisions.py` 부모 영구 identity 바인딩 및 권한/분할 정합화.
- **검증 방법:** `test_lerobot_dataset.py`, `test_curation.py`, `test_split_revision_datasets.py`에 분수 FPS, 1ms 타임베이스 MP4, 키 순서 상이 병합, `revisions` provenance 검증 테스트 추가.

### BUG-050: Builder 파일/상태 무결성 결함 (`finally` 예외 `RUNNING` 고착, `fitting/final` 잔여 오염, `clone_project` TOCTOU, 상위 심볼릭링크 오탐 등)
- **심각도:** Medium
- **신뢰도:** CONFIRMED
- **파일:라인:** `real2sim_builder/src/real2sim_builder/agent_workspace.py:2024,2086-2107`, `evidence.py:344-371,426-487`, `project.py:296-306`, `visual_evidence.py:35`, `candidate.py:320,333-341`, `initialization.py:85-92`, `codex_cli.py:216,274-295`, `files.py:103-109`, `object_assets.py:506-516`, `cli.py:247-260`
- **원인 및 발생 조건:**
  - `agent_workspace.py:2086-2101`: `finally:` 내부 체크포인트 검증/보존 실패 시 `write(report_path)`와 `project.update()`를 건너뛰어 `RUNNING` 상태에 고착. Line 2024의 `shutil.copytree(..., dirs_exist_ok=True)`는 재개 시 `fitting/final`의 이전 실행 파일을 남김.
  - `evidence.py:344-371`: `project.save_scene()` 선실행 후 후속 검증 실패 시 scene/evidence 불일치 + `resolve=True` 증거 덮어쓰기 + `cli.py:247-260`의 `exclusive(project)` 미획득.
  - `project.py:296-306`: `clone_project`가 `project_busy()` 잠금 해제 후 무잠금 `copytree`(TOCTOU).
  - `visual_evidence.py:35`: `/`까지 모든 상위 부모의 심볼릭링크를 금지해 홈/워크스페이스가 심볼릭링크 아래 있으면 모든 `record()` 실패.
  - `candidate.py:320`: `evaluate(render_only=True)`가 `scene_evidence(scene)` 대신 전체 `evidence['images']`를 순회해 범위 외 카메라에서 `StopIteration`.
  - `initialization.py:90`: `project_supports`가 수정 중인 `result` 대신 원본 `scene`의 `world_pose`를 사용.
  - `codex_cli.py:216,274-295`: `AppServer.send`의 `BrokenPipeError`가 `_snapshot()`에서 미포착.
  - `files.py:103-109`: `relocated_export_path`에서 `revision='..'` 경로 탈출 가능; `object_assets.py:506-516`의 `validated_scene.json`/체크포인트 참조 스캔 누락.
- **영향 범위:** 재개/복제/아카이브/심볼릭 환경에서의 상태 고착, 데이터 오염, 예외 크래시.
- **최소 수정 방향:** 체크포인트 보존을 `try:`로 이동 및 `fitting/final` 임시 스테이징 교체; `evidence.py` 선검증+`exclusive`; `clone_project` 공유/배타 잠금 유지; `visual_evidence.py:35` `is_relative_to(project.root)` 제한; `candidate.py:320` `scene_evidence` 사용; `initialization.py:90` `world_pose(result, child)`; `AppServer.send` `OSError` 변환; `files.py` `revision` 검증 및 `object_assets.py` 스캔 경로 보강.
- **검증 방법:** `real2sim_builder/tests/test_agent_workspace.py`, `test_project_isolation.py`, `test_object_assets.py`, `test_codex_cli.py`에 각 경계 테스트 추가.

### BUG-051: Builder 캘리브레이션/렌더/익스포트 결함 (`ExitStack` 역순, `same_q` 경로 오탐, `z<=0` 미클램프, `cam_pos[-1]` 오염 등)
- **심각도:** Medium
- **신뢰도:** CONFIRMED
- **파일:라인:** `real2sim_builder/src/real2sim_builder/isaac_render.py:163-166`, `reconstruction.py:78`, `calibration/camera.py:192`, `calibration/geometry.py:66-83,512,551`, `rendering.py:571-575`, `exporters/usd.py:24-47,88`, `export.py:683`, `calibration/markerless.py:668,700`, `ui_refit_inputs.py:96,150`
- **원인 및 발생 조건:**
  - `isaac_render.py:163-166`: `ExitStack` LIFO 순서 때문에 `sim.clear_instance()`가 `sim.stop()`보다 먼저 호출됨.
  - `reconstruction.py:78`: `identity['checks']['same_q']` 대신 `identity['same_q']`를 조회해 `tracking_or_timing` 진단이 영구 비활성.
  - `calibration/camera.py:192`, `geometry.py:551`: `least_squares` 잔차에서 광학 깊이 `z <= 0`을 클램프하지 않아 `0` 나누기/`NaN` 발생 가능; `geometry.py:512`는 `q_measured=None` 정적 사진에서 `TypeError`; `geometry.py:66-83`은 컨테이너 `wall` 비양수 치수 미검증.
  - `rendering.py:571-575`: `mj_name2id`가 `-1`일 때 가드 없이 `self.model.cam_pos[-1]`을 덮어씀.
  - `exporters/usd.py:24-47,88`: `compound` 비주얼의 파트별 색상/텍스처/PBR 오버라이드 무시.
  - `export.py:683`: `mode='baked'` 캘리브레이션의 상대 `asset_paths`가 `local_path` 경로 탈출 검사를 우회.
  - `calibration/markerless.py:668,700`: 학습 앵커 정규화에 `len(landmarks)`(holdout 포함)와 `len(train)`을 잘못 사용.
  - `ui_refit_inputs.py:96,150`: 아카이브 캡처에 `rechecked_blur_images()`를 적용하지 않아 백엔드와 선택 가능 여부 불일치.
- **영향 범위:** 최적화 발산/크래시, 진단 누락, USD 외형 불일치, `export` 경로 탈출, 아카이브 캡처 선택 차단.
- **최소 수정 방향:** 각 파일의 누락된 가드/경로/순서 보정(`ExitStack` 등록 역순, `checks.same_q`, `z >= 1e-3`, `cid < 0` 검사, `local_path`, `len(train_anchors)`, 파트별 USD 재질 생성).
- **검증 방법:** `real2sim_builder/tests/test_builder_calibration.py`, `test_builder_export.py`, `test_reconstruction_ui.py`에 단위 회귀 테스트 추가.

### BUG-052: `scene_contract`, ROS 2 어댑터, SimVLA 경계 결함 (무한루프, float32 볼록 STL 오거부, `camera_ns==0`, `image_mask` 인덱싱)
- **심각도:** Medium
- **신뢰도:** CONFIRMED
- **파일:라인:** `scene_contract/src/scene_contract/naming.py:53-58`, `container_geometry.py:41-42,71-74`, `package.py:524-531`, `adapters/ros2/rosbag_bridge.py:103,261-300`, `lerobot_policy_simvla/src/lerobot_policy_simvla/upstream/flow_v1.py:84-98`, `flow_v2.py:61-74`
- **원인 및 발생 조건:**
  - `naming.py:53-58`: `suffix == ''`이고 `prefix`에 `.`이 포함되면(`'v1.0'`) `Path('v1.0_001').with_suffix('')`가 `index`와 무관하게 `'v1'`이 되어, `'v1'` 존재 시 `while True` 무한루프 발생.
  - `container_geometry.py:41-42,71-74`: 이진 STL의 float32 정점을 `float64`로 올리지 않고 고정 `_EPS = 1e-7`로 볼록성 검사하여, 회전된 정상 볼록 원통 이진 STL이 오거부됨(직접 재현: `±1.35e-7 m`).
  - `package.py:524-531`: `objects` 항목 타입/`parent_object` 문자열 검증 누락으로 `SceneError` 대신 `AttributeError`/`TypeError` 누출.
  - `rosbag_bridge.py:103`: `row['camera_ns'][name] or ns`가 유효한 `0` ns를 `ns`로 덮어씀; line 274는 빈 `/tf` 메시지에서 `IndexError`, lines 261–300은 `create_node()`가 `try...finally: shutdown()` 밖에 위치.
  - `flow_v1.py:84-98` & `flow_v2.py:61-74`: 비말단(non-trailing) 뷰 마스킹 시(`[False, True]`) `full_image_features[b, :num_valid]`가 슬롯 `0`(0 벡터)을 택하고 유효 슬롯 `1`을 버림(현재는 all-ones 마스크로 가려진 잠재 버그).
- **영향 범위:** 파일 명명 행(hang), 회전된 볼록 STL 충돌체 오거부, 계약 예외 위반, ROS 2 스탬프 불일치/종료 누수, 향후 멀티뷰 마스킹 도입 시 오추론.
- **최소 수정 방향:** `stem` 기반 경로 검사, `float64` 변환 + float32 정밀도 고려 볼록성 허용치, `package.py` 타입 가드, `is not None` 체크 및 `msg.transforms` 가드, `full_image_features[b][image_mask[b].bool()]` 인덱싱.
- **검증 방법:** `scene_contract/tests/test_storage_names.py`, `test_container_geometry.py`, `test_scene_package.py`, `robot_learning_workbench/tests/test_ros2_bridge.py`, `test_simvla_policy.py`에 각 경계 테스트 추가.

### BUG-053: Qt UI 상태·슬롯 결함 (Autosave 영구 대기, `WorkflowPage.busy` 고착, `joint_skew_ms=None` `TypeError`, `CurationPage` `plot_busy` 고착, `ReviewPlot` `id()` 캐시 오염)
- **심각도:** Medium
- **신뢰도:** CONFIRMED
- **파일:라인:** `robot_learning_workbench/src/robot_learning_workbench/ui/session_page.py:98-99,251-281,352-355,431-433`, `ui/workflow.py:232,387-390,428`, `ui/real_sim_page.py:307-308`, `ui/curation.py:177-273,323-324`, `ui/plots.py:26-38,115-127`, `ui/object_library.py:102-106,182-184`, `ui/source_page.py:68-70,113`, `ui/session_client.py:78-84`
- **원인 및 발생 조건:**
  - `session_page.py:266`: `flush_materials()`가 job busy 확인 전에 `memo_timer.stop()`을 호출하고 `project_result` 실패/`calibration_ended()`에서 재시도를 트리거하지 않아 `"로봇 연결 · Teleop"` 버튼이 영구 비활성화됨.
  - `workflow.py:388,390,428`: `job.start()` 예외 시 `self.busy = True`가 복구되지 않아 탭·윈도우 종료가 영구 잠김; `real_evaluation`에서 `run.json` 존재 시 `terminal_hardware` 검증이 스킵됨.
  - `real_sim_page.py:308`: `timing['joint_skew_ms']`가 `None`일 때 `:.0f` 포맷으로 `TypeError` 크래시(`session_page.py:453`은 가드 있음).
  - `curation.py:189,235,263,273`: 테이블 범위 오류 상태에서 슬롯 내 `frame_range()` 미포착 `ValueError` 및 `showEvent()`의 `plot_busy = True` 영구 고착.
  - `plots.py:26-38`: `bounds()` 캐시 키에 `id(self.row)`를 써서 CPython 메모리 주소 재사용 시 이전 에피소드 경계를 반환하며, `set_frame()`의 `self.mesh` 갱신이 캐시를 무효화하지 않음.
  - `object_library.py:182-184`: 비동기 렌더 완료 썸네일을 `currentItem()`에 덮어써 빠른 항목 전환 시 타 자산 썸네일 오염.
  - `source_page.py:113`: 명령 거부 시 `self.contexts` 미복구; `session_client.py:80`: 종료 상태 드레인 중 `self.running`이 `True`라 죽은 워커에 `teleop_start` 전송 가능.
- **영향 범위:** UI 버튼 영구 비활성화/잠김, 실시간 상태 갱신 크래시, 플롯 클리핑 및 썸네일 오표시.
- **최소 수정 방향:** 각 위젯의 상태 플래그 복구(`try/except`), `None` 가드, 단조 세대 카운터 캐시 키, 아이템 ID 매칭, `self.running = False` 선설정 적용.
- **검증 방법:** `robot_learning_workbench/tests/test_scene_prepare_autosave.py`, `test_real_sim_page.py`, `test_curation_ui.py`, `test_ui_contracts.py`에 회귀 테스트 추가.
