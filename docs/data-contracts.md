# 시연에서 평가까지

## 무엇을 기록하고 학습하나?

SO-101의 축 순서는 `shoulder_pan`, `shoulder_lift`, `elbow_flex`, `wrist_flex`, `wrist_roll`, `gripper`다. 이 순서대로 실물 관절과 모델 관절을 각각 6개의 절대 각도로 표현한다. 단위가 둘 다 rad여도 보정 전후의 값은 구분한다. [좌표 변환](calibration-and-feedback.md)을 참고한다.

| 시연의 프레임 필드 | 의미 | 사용처 |
| --- | --- | --- |
| `obs/policy/joint_pos` | 스텝 전 관측한 모델 관절각 6개 | LeRobot `observation.state` |
| `joint_targets` | 해당 스텝에 적용한 관절 목표 6개 | LeRobot `action` |
| `collection/requested_action` | 기록한 경우 제한 전 요청 | 요청과 적용의 차이 분석 |
| `commands/saturation_mask` | 기록한 경우 제한된 축 | 동작이 잘리는 원인 확인 |
| `actions` | TCP 이동 3개(m), 회전벡터 3개(rad), 절대 그리퍼 각도(rad) | 시연 재구성과 데이터 생성 |
| `obs/camera_timestamps/side`, `wrist` | 영상과 관절 기록을 대응시키는 시간 | 프레임 수와 순서 대조 |

예를 들어 손목 목표가 150°이고 실제 적용 가능 목표가 133.89°이면 그 스텝의 학습 행동은 적용된 약 2.337 rad다. 다음 스텝의 실측각은 마찰과 지연 때문에 다를 수 있다. 7차원 `actions`를 6축 정책의 `action`에 넣으면 의미가 달라진다.

## 한 실험의 순서

| 단계 | 확인할 사항 |
| --- | --- |
| Source | Physics 실행이 가능한 Revision과 물체 ID를 선택한다. Leader 입력으로 만든 한 회를 재생해 카메라 방향, 관절과 목표를 확인한다. |
| Annotation | 잡기와 놓기 등 하위 작업의 경계를 지정한다. 손가락이 닫혔을 때 물체가 실제로 따라오는지도 본다. |
| Datagen | 기준 좌표계와 지지면을 지정해 초기 배치를 바꾼다. 목표 수, 실제 성공 수, 실패 원인, 시작 좌표의 분포를 확인한다. |
| Data Curation | 성공·실패 구간을 검토하고 학습·검증·평가 자료를 나눈다. 같은 시연에서 파생된 구간이 분할을 넘어 섞이지 않게 한다. |
| Dataset과 혼합 | 학습용 구간을 LeRobot으로 내보낸다. 6축 순서와 단위, 관측·행동의 시간 기준, Side/Wrist 순서, 중복 출처와 혼합 비율을 확인한다. |
| Training | `scratch`는 새 학습이다. `finetune`은 `inputs.policy`에서 가중치를 읽어 새 학습을 시작한다. `resume`은 `inputs.checkpoint`에서 학습 상태를 복원한다. |
| Offline Validation | 기록한 관측으로 입력 형식과 예측 오차를 확인한다. 물체를 실제로 집을 수 있는지는 환경에서 평가한다. |
| Sim Eval | 과제 판정, 에피소드 길이, 시드 및 초기 배치 조건을 고정한다. 실험 비교 시 두 평가가 같은 시도를 공유하지 않는지 확인한다. |
| Real Eval | 먼저 관측 전용으로 영상과 예상 명령을 확인한다. 구동 기록이 있는 회차를 따로 판정한다. |

`Source`와 `Datagen`의 `num_episodes`는 추가할 새 회차 수다. 같은 폴더에 이어 쓰는 `execution.resume`과 다른 폴더에 이어 쓰는 `inputs.resume_dataset` 중 하나를 선택한다. [설정 예시](../examples/README.md)를 실제 경로와 함께 확인한다.

## 원본부터 학습본까지 남는 파일

작업공간에서 시연 `demo`를 수집해 선별 `clean`을 저장하는 경우다. [작업공간 구조](WORKBENCH_RUNS_LAYOUT.md)에 설명한 Studio 실행 요약은 아래 데이터 파일과 별개다.

| 결과 | 작업공간 기준 위치와 용도 |
| --- | --- |
| 원본 | `source/demo/run.json`에 수집 설정과 출처를 둔다. `collection.sqlite3`는 저장 요청과 시도 번호를 관리하므로 결과와 함께 보관한다. |
| 저장 단위 | `source/demo/segments/<번호-요청ID>/`에 `data.hdf5`와 `segment.json.gz`를 쓴다. 영상이 있으면 바로 아래 `demo_0/side.mp4`, `demo_0/wrist.mp4`처럼 회차별로 둔다. |
| 일반 선별 | `curation/source-demo/clean_r001.json`에 원본 참조, 순서와 프레임 범위를 저장한다. 끝 프레임은 범위에서 제외한다. 원본 영상이나 관절 배열을 복제하지 않는다. |
| 분할 선별 | 학습과 검증을 나눠 저장하면 `curation/source-demo/clean_r001/train.json`과 `val.json`이 한 번에 나타난다. 한쪽만 선택하면 해당 파일만 생긴다. |
| 학습본 | `dataset/<이름>/`에 공식 LeRobot의 `meta/`, `data/`, 영상이 있는 경우 `videos/`와 로컬 출처를 담은 `workbench.json`을 둔다. 공유할 때는 Studio의 업로드 대상 목록을 확인한다. |

기존 선별을 열어 같은 이름으로 저장하면 다음 버전이 생긴다. 원본에서 새로 만들 때는 이미 있는 이름을 쓸 수 없다. 편집 중 원본이나 선별을 삭제하고 같은 이름으로 다시 만든 경우 새 결과를 다시 연다. 손상된 원장과 빠진 원본 파일은 해당 결과에만 표시하며, 다시 수집하거나 누락된 자료를 복구한 뒤 사용한다.

## 피드백으로 다시 학습하기

1. 평가에서 물체의 **시작 좌표**와 실패 원인을 함께 본다. 시도하지 않은 구역은 성공률 미측정으로 둔다.
2. 실패가 몰린 구역의 추가 생성 초안을 검토하거나, 정책이 실패한 구간의 전문가 교정을 수집한다. 전문가가 개입한 성공을 독립 정책 성공으로 계산하지 않는다.
3. 새 데이터를 선별하고 기존 학습 분할과 혼합해 학습한다. 같은 실패 사례를 다시 시험한 결과는 재검사로 구분한다.
4. 새 모델과 기준 모델을 학습에 쓰지 않은 동일 조건에서 비교한다. 실물에서 채점하지 않은 회차도 따로 센다.

사용자가 다음 데이터를 선택하고 학습을 시작하는 피드백 과정이다. 한 에피소드 안에서 매 스텝 관측을 다시 입력하는 정책 제어와는 주기가 다르다. Sim Eval의 성공률은 종료된 Native 원장의 전체 시도 수를 분모로 쓴다. 원장이 손상되거나 없어지면 요약 파일만으로 점수를 복구하지 않는다. 학습본이 사용한 평가의 출처와 체크포인트의 계보를 대조해 재검사를 구분한다.

## Teleop start pose

접속과 재접속은 관측 상태에서 시작한다. `Teleop 시작`을 누르면 현재 Follower와 **도달할 수 있는 목표**의 차이를 확인한다. 한 축이라도 0.35 rad를 넘으면 검증된 경로에서 저속 정렬을 시도한다. 정렬을 시작할 때 결정한 목표를 사용하고 정착과 상태 확인 후 추종으로 넘어간다. 정렬과 전환 스텝은 시연 및 영상 보정 수집에서 제외한다.

일반 추종에서도 한 스텝의 목표 변화와 추종 오차를 검사한다. [supervised.py](../robot_learning_workbench/src/robot_learning_workbench/robot/supervised.py)의 기준은 각각 0.05 rad와 0.15 rad다. 연결 종료와 정지 확인은 구분한다. `unknown`을 정상 정지로 보고하지 않는다.

## 실물 저속 정렬의 설치 자료

[alignment.py](../robot_learning_workbench/src/robot_learning_workbench/robot/alignment.py)는 큰 시작 자세 차이를 처리할 때 선택한 Follower 설정 옆 `teleop-alignment.json`을 참조한다. 현장 설치와 경로 검증에 쓰는 자료다. 하드웨어 영점 저장이나 파일 점검에는 필요하지 않다. 자료가 없으면 실물의 큰 차이 정렬이 차단될 수 있다. 합성 시험값으로 이 파일을 채우지 않는다.

| 필드 | 필수 내용 |
|---|---|
| `schema`, `joint_order` | `so101.teleop-alignment/1`과 문자열 배열 `["shoulder_pan","shoulder_lift","elbow_flex","wrist_flex","wrist_roll","gripper"]`. 모든 축별 배열은 이 순서를 따른다. |
| `inspection`, `valid_until_unix_s` | 설치·하중·여유 거리 및 축별 시험 기록의 식별자 또는 경로와 점검 만료 시각(Unix 초). |
| `guarded_empty_workspace`, `unloaded_gripper` | 두 값 모두 실제 방호와 빈 작업 구역, 그리퍼 무부하를 현장에서 확인한 경우에만 JSON 불리언 `true`. |
| `follower_usb_identity`, `mapping_identity` | Follower 설정의 `usb_identity` 객체 전체와 선택된 실행 모델에 적용한 Follower 매핑의 지문. |
| `urdf_sha256`, `mesh_sha256` | 선택한 URDF 파일 SHA-256과 각 collision 메시의 URDF 원문 `filename`을 키로, 파일 SHA-256을 값으로 둔 객체. 링크별 STL/OBJ 충돌 형상이 필요하다. |
| `velocity_rad_s`, `acceleration_rad_s2` | 실제 저속 정렬에서 검증한 속도(rad/s)와 가속도(rad/s²) 상한. 각각 양수 6개. URDF 속도와 30 Hz에서 가능한 엔코더 분해능을 확인한다. |
| `tracking_error_rad`, `settled_error_rad`, `settled_speed_rad_s`, `settle_s` | 허용 추종 오차, 정착 오차, 정착 속도 배열과 지속 시간(양수 초). 정착 오차 ≤ 추종 오차 ≤ 0.15 rad. 정착 속도는 이동 속도보다 작아야 한다. |
| `adjacent_clearance_rad` | 각 인접 링크와 그리퍼의 끼임·간섭이 없음을 검증한 `[최소, 최대]` 6쌍. 양자화와 추종 여유를 포함한 전체 구간이 안에 있어야 한다. |
| `table_z_m`, `clearance_m`, `obstacles_m` | 로봇 베이스 좌표의 테이블 상면 높이, 양수 여유 거리, 방호물과 장애물의 비어 있지 않은 상자 배열. 각 상자는 미터 단위 `[[xmin,ymin,zmin],[xmax,ymax,zmax]]`. |
| `tool_envelope_m` | 고정 그리퍼 링크 좌표에서 부착물과 끼임 위험 영역을 감싸는 상자 한 개. 같은 미터 단위 형식. |

## Real Eval의 모드와 채점

| 모드 | 실제 동작 |
| --- | --- |
| `observe_only` | 관측과 정책 출력 미리보기 |
| `gripper_once` | 별도 승인된 그리퍼 목표를 최대 한 번 전송한다. `max_gripper_delta_raw`가 필요하다. |
| `execute` | `enable_motion`, 승인된 명령 좌표와 현장 확인 후 정책 목표를 전송한다. |

두 구동 모드는 영상 보정의 역변환 승인을 확인한다. 녹화 정합으로 발행한 Scene은 정방향 보정만 포함한다. 이 버전으로는 `observe_only`를 사용할 수 있다. Studio에 역변환을 승인하는 버튼은 없으며, 별도 검증과 승인을 거친 보정본이 없으면 `execute`와 `gripper_once`가 차단된다. `Base Rollout`은 시간 기준으로 동작을 확인한다. 회차별 평가의 수동 성공률은 완료한 `execute` 회차 중 실제 정책 명령이 확인되고 판정이 붙은 건을 분모로 사용한다. 실행과 회차의 모드가 모두 `execute`이고 전송 확인값이 참이며 정책 명령 수가 양수여야 한다. 초기 홀드만 보냈거나 횟수 근거가 없는 회차는 메모가 있어도 제외한다. Sim Eval의 전체 시도 수와 실물 수동 채점 수를 보고서에 각각 표시한다.

[데이터 품질](../robot_learning_workbench/src/robot_learning_workbench/data/quality.py) · [실물 채점](../robot_learning_workbench/src/robot_learning_workbench/data/real_evaluation.py) · [실험 비교](../robot_learning_workbench/src/robot_learning_workbench/learning/experiment.py)
