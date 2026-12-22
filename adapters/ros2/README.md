# Workbench ROS 2 에피소드 브리지

저장된 Native HDF5 에피소드 한 개를 ROS 2 Humble bag으로 내보내고 RViz2에서 재생합니다. Workbench Python은 검증된 Scene, HDF5, MP4를 읽고 `episode.json`, `frames.jsonl`, RGB 파일, URDF를 새 폴더에 씁니다. ROS 2 시스템 Python은 이 파일만 읽어 표준 메시지를 직렬화합니다. 두 환경에 서로의 패키지를 설치할 필요가 없습니다.

## 1. Native 에피소드 내보내기

저장소 루트에서 Workbench 백엔드에 사용하는 Python으로 실행합니다. 아래 예제는 등록된 `refit_001-cup-ids`의 Source Demo 첫 60프레임을 사용합니다. 실제 사용하는 에피소드 ID와 **기록 당시** Scene 패키지의 `scene.json`을 지정하세요. `--limit`을 생략하면 전체 에피소드를 변환합니다.

```bash
WORKBENCH_PYTHON=/home/hyeonhee/miniconda3/envs/lerobot-arena/bin/python
BRIDGE_OUT=$(mktemp -d /tmp/workbench-ros2.XXXXXX)
PYTHONPATH="$PWD/robot_learning_workbench/src:$PWD/scene_contract/src:$PWD/real2sim_builder/src" \
  "$WORKBENCH_PYTHON" -B adapters/ros2/export_episode.py \
  workbench_runs/source/red_to_cup_1_20ep source-1 \
  --scene workbench_runs/scenes/colorblock-pickplace/exports/refit_001-cup-ids/scene.json \
  --output "$BRIDGE_OUT/episode" --limit 60
```

보존된 Native 기록 중 6축 model rad와 두 카메라가 있는 에피소드를 지원합니다. Scene ID·Revision과 실행 URDF의 관절 구성를 대조합니다. ROS 2에 저장하는 RGB는 녹화된 MP4를 RGB8로 디코딩한 결과입니다. 640×480의 경우 카메라 두 대가 합쳐 프레임당 약 1.84 MB를 사용하며, 중간 파일과 bag이 각각 이 용량을 사용합니다.

## 2. Bag 기록과 검사

ROS 2 Humble 환경을 source한 셸에서 시스템 Python을 사용합니다.

```bash
source /opt/ros/humble/setup.bash
/usr/bin/python3 -B adapters/ros2/rosbag_bridge.py record "$BRIDGE_OUT/episode" "$BRIDGE_OUT/bag"
/usr/bin/python3 -B adapters/ros2/rosbag_bridge.py verify "$BRIDGE_OUT/bag" --tolerance-ms 20
ros2 bag info "$BRIDGE_OUT/bag"
```

`verify`는 bag을 다시 열어 기대한 프레임과 실제 메시지를 비교합니다. 누락률, 중복·역순·타임스탬프 불일치, signed median과 절대 p95/max 카메라–관절 시차, RGB·카메라 행렬·TF 무결성을 JSON으로 출력합니다. `--tolerance-ms`는 보고서의 시간 허용차이며 메시지나 원본 기록을 바꾸지 않습니다. 카메라 원래 시각이 없으면 해당 행의 관절 시각으로 표시용 스탬프를 채우고 `unavailable_source_stamps`에서 별도로 집계합니다. 이 행들은 실제 시차 통계에서 빠집니다.

## 3. RViz2와 재생

동일한 ROS domain의 두 터미널에서 실행합니다. `BRIDGE_OUT`은 위에서 생성한 실제 경로를 사용하세요.

```bash
source /opt/ros/humble/setup.bash
export ROS_LOCALHOST_ONLY=1 ROS_DOMAIN_ID=83
rviz2 -d adapters/ros2/episode.rviz --ros-args -p use_sim_time:=true
```

```bash
source /opt/ros/humble/setup.bash
export ROS_LOCALHOST_ONLY=1 ROS_DOMAIN_ID=83
ros2 bag play "$BRIDGE_OUT/bag" --clock --loop --delay 2
```

설정은 Fixed Frame `world`에 URDF와 TF, Side/Wrist RGB를 띄웁니다. 로봇 메시 경로는 검증한 원래 Scene 패키지의 로컬 `file://` URI입니다. 같은 머신에서 열거나, Scene을 옮긴 경우 새 위치에서 다시 내보내세요. 브리지 bag에 URDF와 전체 링크 TF가 포함돼 별도 `robot_state_publisher`가 필요하지 않습니다.

DDS 수신까지 검사하려면 `probe-replay`를 먼저 실행합니다. 큰 이미지의 Best Effort 드롭을 분리하려면 다음처럼 Reliable 설정으로 한 번 재생합니다.

```bash
/usr/bin/python3 -B adapters/ros2/rosbag_bridge.py probe-replay "$BRIDGE_OUT/bag" --reliable-images &
probe=$!
ros2 bag play "$BRIDGE_OUT/bag" --clock --delay 3 --rate 0.5 \
  --qos-profile-overrides-path adapters/ros2/replay_reliable.yaml \
  --disable-keyboard-controls
wait "$probe"
```

## 메시지 및 시계

| 토픽 | 형식 | 좌표계 및 QoS |
|---|---|---|
| `/joint_states` | `sensor_msgs/JointState` | `robot_base`, shoulder_pan → shoulder_lift → elbow_flex → wrist_flex → wrist_roll → gripper, rad, Reliable |
| `/side/image`, `/wrist/image` | `sensor_msgs/Image` | 각 카메라 optical frame, RGB8, Best Effort |
| `/side/camera_info`, `/wrist/camera_info` | `sensor_msgs/CameraInfo` | 짝이 되는 RGB와 같은 해상도·frame ID·스탬프, Reliable |
| `/tf` | `tf2_msgs/TFMessage` | 관절별 URDF 링크와 `robot_base → eef → wrist_camera_optical_frame`, Reliable |
| `/tf_static`, `/robot_description` | `tf2_msgs/TFMessage`, `std_msgs/String` | `world → robot_base`, Side 고정 optical 및 URDF 고정 링크, Reliable + Transient Local |

픽셀과 CameraInfo가 같은 격자를 사용합니다. Sim 영상에는 패키지의 실행용 무왜곡 `K`와 `D=0`을, Real Evaluation 원본 RGB에는 패키지의 원래 센서 `K`와 왜곡을 넣습니다. 예제의 P2 Side 원본은 `fx=fy=678.4584`, `k1=0.2003273`이며, 해당 Revision의 Sim 격자에서는 `fx=fy=720.2343`입니다.

Sim은 기록된 모델 관절값을 쓰고, Real Evaluation은 보정 적용 기록이 있으면 저장된 정책 관측 관절값을 이를 `/joint_states`와 `/tf`에 함께 사용합니다. 해당 Real 실측값은 `q_measured_rad`에 따로 보존됩니다. 과거 Real 기록에 정책 관측과 보정 적용 증거가 모두 없으면 `joint_space: real_model_rad`로 내보냅니다. 좌표 출처와 실제 적용한 관절 보정 정보는 `bridge_index.json`에서 확인할 수 있습니다.

bag 기록 순서는 관절 행의 기록 시간입니다. 메시지 스탬프는 공통 에피소드 시간축으로 옮긴 관절·카메라 시각이며, 실물 시각은 호스트 수신 기반입니다. UTC나 센서 노출 시각으로 변환하지 않습니다. `ros2 bag play --clock`이 재생 중 `/clock`을 발행합니다. 동적 TF는 관절 시각에 있으므로 카메라가 앞서거나 뒤따른 경우 TF 소비자에게 인접 관절 샘플이 필요할 수 있습니다.

참조 · [ROS 2 Humble CameraInfo](https://github.com/ros2/common_interfaces/blob/humble/sensor_msgs/msg/CameraInfo.msg) · [rosbag2 재생과 QoS](https://github.com/ros2/rosbag2/tree/humble) · [ROS 2 TF 발행 관례](https://raw.githubusercontent.com/ros/robot_state_publisher/humble/README.md)
