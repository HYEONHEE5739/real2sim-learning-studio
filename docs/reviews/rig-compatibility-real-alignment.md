# 실제 Capture 7쌍과 카메라 장착 Rig의 호환성

기준은 `feat/simfoundry-style-reconstruction`의 `56cb96d`와 현재 미커밋 Initial Scene 구현이다. **기록된 q로 팔 동작을 재생하는 것은 가능하다. 실제 Side/Wrist 정합에 대한 최종 판정은 UNVERIFIED다.** 두 URDF의 공통 기구학은 일치한다. 실물 렌즈가 당시 어느 위치에 고정됐는지를 기록된 데이터로 독립 확인할 수 없어 기존 제품의 Rig 검사와 허용 범위를 유지했다.

| 항목 | Capture Rig | Initial Scene Rig | 판정 |
|---|---|---|---|
| Joint Structure | 가동 6개와 고정 tool0 1개 | 같은 7개에 마운트·광학 고정 Joint 2개 추가 | 공통 Joint의 부모·자식·종류·순서 동일 |
| Joint Axis/Origin | SO-ARM101 원본의 축·XYZ/RPY·limit·mimic 정의 | 공통 Joint XML의 속성과 하위 구조 동일 | 독립 Base 보정 없음 |
| Joint Mapping | shoulder_pan → shoulder_lift → elbow_flex → wrist_flex → wrist_roll → gripper, URDF rad | Scene의 joint_names는 정확히 역순 | 같은 이름으로 재색인. 부호 +1, 추가 offset 0. 원본 q는 쓰지 않음 |
| Gripper FK | 7개 실제 자세, base·shoulder·upper_arm·lower_arm·wrist·gripper·tool0·jaw | 동일 Base에서 같은 이름의 좌표로 FK | 공통 8개 링크의 위치 차 최대 0 m, 회전 차 최대 0 rad. 인접 자세 간 상대운동도 동일 |
| Camera Link | Capture URDF에 optical link 없음. USB 장치·640×480·수신 시간 기록 | gripper → wrist_camera_mount_link → camera_optical_frame. mount=estimated, calibration=uncalibrated | 실제 렌즈의 공통 hand-eye 및 보정 허용 범위 미검증 |
| Visual/Collision | 공통 8개 Link | Mesh 참조 경로 변경. 공통 Link 정의는 Mesh 파일 SHA로 대조했을 때 전부 동일. 마운트에 Visual 2개·Collision 5개 추가 | SHA 차이는 실제 카메라 형상·고정 프레임 추가와 경로 변경을 포함 |

**수치 검증의 범위.** 기존 Builder `calibration.geometry.link_transforms`로 봉인된 각 Capture의 상태 q를 적용했고 14개 이미지 각각의 측정 q도 이름 매핑 후 행렬 단위로 비교했다. 모두 일치했다. 두 URDF가 같은 계산을 한다는 결과이며, 실물의 관절 영점 정확도는 별도다. 원본 모터별 방향·영점·한계와 두 고정 프레임의 수치는 [실제 FK 및 Rig 대조 JSON](../../workbench_runs/diagnostics/rig-alignment-OIy3ak/audit.json)에 있다.

## 자료와 식별값

- 실제 자료는 `workbench_runs/scenes/scene-pickplace-colorblock/input/captures/session_20261119_01/capture_001…007/`에 있다. 각 Capture의 `capture_manifest.yaml`, `state.json`, 이미지별 `metadata.json`, RGB와 참조 파일을 기존 Snapshot Reader로 읽었다. `model/urdf/so101_isaaclab.urdf` SHA는 일곱 건 모두 `31da65a5af2b9b49531a79a410ca84e1cfe3eeac850818a330c2c8514f992960`이다.
- 목표 URDF는 같은 Project의 `input/robot/assets/so101-with-camera/so101_with_camera.urdf`, SHA `e25eb2e51f7d5ded2e4dcd5f8154629f219acba9171c8fb8115f7fb50c3c6a5b`이다. Stage 10 초기 Scene과 일치하고 그 Rig는 위 Capture URDF SHA를 원본으로 기록했다. Project input에서 Xacro 파일은 발견되지 않았다.
- 일곱 Capture의 매핑 SHA는 `bcee6d870a3fc3c10283dbc564fad8f45ca2a1a89c67114a0af8054fd33b0f24`이다. `workbench_runs/devices/so101-pickplace/precision/follower.json`에 대응 프로필 ID가 있다. 원본 상태는 관절 6개 모두 REVIEWED_MANUAL, physical_verified=false다. 각 q는 이미 URDF 라디안이므로 모터 변환을 다시 적용하지 않았다.
- Side/Wrist 장치 설정은 같은 Device의 `cameras.json`에 있다. 초기 Scene의 카메라는 외부 사진 5개다. 이전 별도 Project의 `pickplace-colorblock/exports/scene-v9-task-objects/authored_scene.json`에는 최적화한 Side 및 robot_link_gripper 기준 Wrist Pose/K가 있으나 현재 촬영과 같은 물리적 배치·장착을 입증하는 기록이나 광학 보정 한도는 확인되지 않았다.

## 정합 실행과 자료 적격성

실제 입력은 앞선 독립 진단의 [Stage 10 초기 Scene](../../workbench_runs/diagnostics/initial-alignment-SdwEnc/scenes/capture-replay-2/scratch/agent/draft/reconstruction/simfoundry/stage_10/attempt_001/compiled_scene.yaml)이다. 로봇과 24mm 블록 세 개가 들어 있다. cup_1/v001·cup_2/v001 자산은 존재하지만 이 장면에 컵 Instance와 Pose는 없다. 현재 Project Evidence에는 승인한 Mask·랜드마크가 각 0건이다. 기존 자산만으로 두 컵의 어느 위치가 맞는지 정하지 않았다.

일곱 Capture 선택을 실제 제품의 초기 Scene 입력 판정에 전달하면 `same Robot Rig and mapping`에서 차단된다. 소프트웨어 기구학 검사를 통과한 공통 링크 외에, 새 광학 링크에 대응하는 Capture 시점의 측정 외부 파라미터가 없고 장착 오차의 허용 한도도 없다. 일괄 SHA 예외를 등록하거나 기존 Pose를 검증된 변환으로 지정할 근거가 없다.

| 실제 자료 | 상태 |
|---|---|
| 001·003·005 | 원본 Side에 안정된 측정 구간 부족 경고. 정적 보정 쌍으로 사용하기 어렵다. |
| 002·004·006·007 | 원본 이미지 양쪽 모두 적격. 현재 Project에서는 센서 보정 미연결. 광학 기준을 확보하면 우선 재검토할 자료다. |
| 독립 평가 | 원래 14개 이미지 모두 train. 이번에 정합용·검증용으로 사용한 쌍은 각각 0이다. |
| 실제 정합 결과 | Native 렌더 0, 수치 최적화 0, 신규 Alignment Candidate 없음. Side/Wrist 비교 이미지·RGB 오차·Mask IoU·그리퍼 윤곽·재투영 오차·Pose/센서 보정량·미사용 자세 오차는 모두 미산출이다. |

## 검증과 다음 작업

관련 집중 시험 **15개 통과, 실패 0개**. 동일 Rig 및 주석만 바뀐 URDF의 FK, 축·원점 변경 거부 근거, 순서·단위·부호 변경 매핑 거부, 실제 촬영별 q 재색인, 실제 제품의 7쌍 입력 차단, 강체 Pose 허용·Geometry/마운트 보호 및 저장·재로드를 확인했다. 다른 SHA의 합성 Rig에 대한 양성 시험은 계산 등가성 시험이며 제품 실행 권한을 부여하지 않는다. 보호 범위 745개 파일의 전후 SHA 목록이 동일했다. 제품 코드·실물 장치·원본 설정 변경 및 커밋은 없다. [집중 시험 기록](../../workbench_runs/diagnostics/rig-alignment-OIy3ak/focused.log) · [진단 코드](../../workbench_runs/diagnostics/rig-alignment-OIy3ak/audit.py)

다음에 필요한 것은 두 URDF를 동일하게 다시 저장하는 작업이 아니다. 촬영 당시의 Wrist 장착과 동일함을 확인할 수 있는 렌즈–그리퍼 변환 및 허용 오차, Side 카메라의 동일 배치와 내부 파라미터 근거, 신뢰할 수 있는 관절 매핑을 연결해야 한다. 당시 설치가 유지됐고 이를 확인할 수 있다면 기존 네 쌍의 재사용을 먼저 검토한다. 이후 서로 다른 자세의 독립 검증 쌍을 예약하고 블록·그리퍼 윤곽을 확인한다. 당시 설치 상태를 소급 확인할 수 없으면 현재 Rig/센서 설정으로 새 Capture를 확보해야 한다.
