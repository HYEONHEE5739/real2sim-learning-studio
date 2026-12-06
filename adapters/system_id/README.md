# SO-101 동적 System ID

이 도구는 한 축의 저속 시험 궤적을 생성하고, 기록된 Follower 명령과 피드백을 MuJoCo 응답과 비교합니다. Scene Revision, 실행 URDF, MuJoCo 설정, Follower Precision 및 P2 프로필 SHA를 묶어 보관합니다. Scene 매니페스트에 고정된 보정을 우선 사용하며, 스냅샷이 없는 경우 Workbench와 같은 장치 프로필 선택 규칙을 따릅니다. 세 명령은 모두 오프라인에서 동작합니다.

## 오프라인 예제

저장소 루트에서 Workbench 백엔드에 사용하는 Python으로 실행합니다. 아래 중립 자세는 `refit_001-cup-ids`의 **시뮬레이션 검증용**입니다. 현장 시험의 중립 자세는 현장에서 확인한 관절 측정값으로 지정하세요.

```bash
WORKBENCH_PYTHON=/home/hyeonhee/miniconda3/envs/lerobot-arena/bin/python
export PYTHONPATH="$PWD:$PWD/robot_learning_workbench/src:$PWD/scene_contract/src:$PWD/real2sim_builder/src"
SYSID_OUT=$(mktemp -d /tmp/workbench-system-id.XXXXXX)
sysid() {
  "$WORKBENCH_PYTHON" -B -m adapters.system_id.cli "$@" \
    --project workbench_runs/scenes/colorblock-pickplace --revision refit_001-cup-ids \
    --device workbench_runs/devices/so-101-device/capture.yaml
}

sysid plan --axis shoulder_pan --shape step --amplitude-rad 0.035 \
  --neutral-rad 0 -1.5 .6 .4 0 .65 --output "$SYSID_OUT/step.json"

sysid synthetic --plan "$SYSID_OUT/step.json" --delay-ms 82 \
  --tau-ms 117 --gain .89 --output "$SYSID_OUT/feedback.json"

sysid compare --plan "$SYSID_OUT/step.json" --telemetry "$SYSID_OUT/feedback.json" \
  --output "$SYSID_OUT/comparison"
```

`--shape`은 `step`, `ramp`, `sine`을 받습니다. Step은 급격한 목표 점프 대신 짧은 코사인 상승 뒤 일정한 목표를 유지합니다. Ramp는 가운데를 일정 속도로 움직이고 구간 양끝의 속도를 부드럽게 바꿉니다. Sine은 0.4Hz이며 처음과 마지막 주기에 진폭을 서서히 바꿉니다. 모든 파형이 같은 중립 자세로 돌아옵니다.

### 궤적 사전 검증

- 한 축의 최대 진폭은 0.04 rad, 최대 속도는 0.15 rad/s, 최대 가속도는 1 rad/s²입니다.
- Follower 모터·URDF 교집합과 P2 변환 후의 MuJoCo 한계에서 각각 0.02 rad 여유를 둡니다. 중립 자세와 궤적 전체를 검사합니다.
- 발행된 Scene의 작업대·물체와 움직이는 로봇 사이, 로봇의 떨어진 링크 사이에 최소 10mm 모델 여유를 확인합니다. 원래 붙어 있는 인접·고정 링크는 자기 충돌 검사에서 제외됩니다. 최대 0.001 rad 간격으로 궤적을 샘플링하고, MuJoCo 거리 계산이 0으로 퇴화하면 두 형상의 투영 구간으로 동일한 최소 여유를 증명할 수 있는 경우에만 통과시킵니다.
- 실제 장착물, 케이블, 손 및 Scene 발행 후 달라진 배치는 오프라인 모델에 없을 수 있습니다. 현장 시험 전에 시작 자세와 작업 공간을 직접 대조하고, 기존 장치 운용 절차에 따라 비상정지를 준비하세요. 아래 로그는 현장에서 승인된 별도 측정에서 받습니다.

## 실물 로그 연결

`synthetic` 대신 장치 운용 측에서 받은 로그를 같은 JSON 계약으로 저장합니다. 한 파일에 명령과 피드백 배열을 따로 넣습니다. 시각은 모두 **같은 호스트 monotonic clock의 정수 ns**입니다. 각 `commands` 행에는 SDK로 실제 전송된 목표와 전송 시작 시각을, `feedback` 행에는 실제 측정 위치와 피드백 수신 시각을 기록합니다. 명령의 예정 시각이나 바로 앞의 관절 측정 시각을 전송 시각 자리에 넣으면 지연 추정에 편향이 생깁니다. Phase 3의 기존 Real Eval 로그에는 이 전송 시각 필드가 없으므로 새 측정에서 확보해야 합니다.

| 필드 | 값 |
|---|---|
| `schema` | `so101.system-id.telemetry/1` |
| `source`, `clock` | `hardware`, `host_monotonic_ns` |
| `trajectory_sha256` | `sha256sum "$SYSID_OUT/step.json"`의 첫 열 |
| `joint_order` | `shoulder_pan`, `shoulder_lift`, `elbow_flex`, `wrist_flex`, `wrist_roll`, `gripper` |
| `joint_space` | `real_model_rad` |
| `commands[]` | `time_ns`와 `q_rad` 6개. 첫 행은 중립 hold, 마지막 행은 기록 종료를 감싸는 마지막 전송 목표 |
| `feedback[]` | `time_ns`, 측정된 `q_rad` 6개. 선택적으로 `velocity_rad_s`, `servo_load_raw`, `servo_current_a` 6개씩 |

각 배열 내부의 시각은 증가해야 합니다. 시작 hold의 첫 250ms에 정지 피드백 4행 이상이 필요하고, 피드백 간격이 200ms를 넘으면 차단됩니다. 한 축씩 여러 중립 자세와 양·음 방향에서 반복하면 축별 결과를 뒷받침할 수 있습니다. 보고서는 가진 로그에서 충분히 자극된 축에만 지연·상승 시간과 Domain Randomization 범위를 산출합니다.

비교할 때 실제 전송된 원본 6축과 실물 피드백을 P2로 변환합니다. 시뮬레이터에는 각 명령을 다음 명령 전까지 유지하고, 물리 응답을 실제 피드백 시각에 보간합니다. 실제 첫 관절 위치에서 시작하며 속도 로그가 없으면 정지 구간 검증 후 0으로 초기화합니다. 궤적 RMSE에서 실물과 Sim의 시간축을 임의로 이동하지 않습니다.

## 결과 해석

- `report.json`, `report.md`는 축별 추종 지연, 10–90% 상승 시간, 정상상태 오차 및 궤적 RMSE를 포함합니다. Sine에는 정적 plateau 오차가 없으므로 이를 비워 둡니다.
- `response.png`는 목표·P2 실물 로그·MuJoCo 결과와 오차를 표시합니다. `sim_replay.json`에는 원래 명령 시각과 원본/변환 명령, 피드백 시각의 MuJoCo 위치·속도가 들어 있습니다.
- 지연·시정수·이득은 관측 응답의 등가 파라미터입니다. 위치 응답만으로 질량·마찰·댐핑·PD 게인을 따로 추정하기 어려우므로 실제 파라미터를 자동 반영하지 않습니다. Domain Randomization은 유효하게 맞은 축의 응답 파라미터에 대한 시뮬레이션 탐색 범위입니다. 합성 로그의 범위는 예시이며 실물 반복값으로 확인해야 합니다.

[MuJoCo 거리 질의와 충돌 알고리즘](https://mujoco.readthedocs.io/en/3.3.7/computation/index.html#geom-distance) · [MuJoCo 시뮬레이션과 제어 입력](https://mujoco.readthedocs.io/en/3.3.7/programming/simulation.html)
