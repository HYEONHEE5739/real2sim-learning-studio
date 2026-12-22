# 로컬 검증

## 보정본을 파일로만 확인하기

저장소 루트에서 Workbench 백엔드 환경을 사용한다. 아래 예시에서 `DEVICE`는 장치 구성 폴더 이름이다. 다른 작업공간에서는 먼저 `WORKBENCH_WORKSPACE`를 지정한다. 이 명령은 현재 선택한 파일과 저장한 장치 구성을 확인한다. USB 연결, 레지스터 읽기·쓰기, 토크 변경, 프로젝트 적용을 하지 않는다.

```bash
export PYTHONPATH="$PWD/scene_contract/src:$PWD/real2sim_builder/src:$PWD/robot_learning_workbench/src${PYTHONPATH:+:$PYTHONPATH}"
DEVICE=so-101-device "${BACKEND_PYTHON:-python}" -B - <<'PY'
from pathlib import Path
import os
from scene_contract.calibration_set import read_set
from real2sim_builder.files import read
from robot_learning_workbench.robot.registration import validate_device_configuration
from robot_learning_workbench.robot.sdk_calibration import _measured, require_recovered

root = Path(os.environ.get("WORKBENCH_WORKSPACE") or "workbench_runs").resolve()
cfg = root / "devices" / os.environ["DEVICE"] / "capture.yaml"
validate_device_configuration(root, cfg)
record = read_set(cfg)
if not record:
    raise ValueError("선택한 장치에 하드웨어 보정본이 없습니다.")
print(record["revision"], Path(record["path"]).name, "attached correction", bool(record.get("effective")))
inputs = {k: str((cfg.parent / v).resolve()) for k, v in read(cfg)["inputs"].items()}
for role, prefix in (("leader", "leader_"), ("follower", "")):
    if role not in record["roles"]:
        print(role, "미등록")
        continue
    require_recovered(root, read(inputs[prefix + "device_profile"]))
    if not _measured(inputs, prefix):
        raise ValueError(role + "의 장치와 6축 보정 파일을 확인하세요.")
    print(role, "측정 파일 확인")
    for name in record["joint_order"]:
        joint = record["roles"][role]["profile"]["joints"][name]
        limits = joint["motor"]["calibration"]
        print(name, "zero", joint["anchor_raw"], "min", limits["range_min"], "max", limits["range_max"])
PY
```

### 읽는 방법

양쪽을 측정한 장치라면 역할마다 6개 관절이 나와야 한다. `zero`는 호밍이 반영된 영점 RAW다. `min`과 `max`는 실제로 기록한 가동 범위다. `attached correction`은 장치 보정본의 영상 보정 유무만 나타낸다. 새 Scene 내부 보정 여부는 선택한 Revision에서 확인한다.

| 메시지 | 먼저 확인할 항목 |
| --- | --- |
| 파일 없음 | 보고 있는 작업공간과 `capture.yaml`의 상대경로 |
| 지문 불일치 | 선택한 보정 버전과 해당 폴더의 원본·파생 파일. 원본을 찾아 대조하고 불일치 파일을 임의로 다시 봉인하지 않는다. |
| 역할 미등록 | Leader만 저장한 버전을 고르지 않았는지 확인한다. |
| 복구 미확인 | 해당 장치에 중단된 레지스터 기록이 있는지 확인한다. 저널을 지워 해결하지 않는다. |

파일 확인으로 현재 모터의 레지스터나 조립 상태까지 확인할 수는 없다. 모터를 교체했거나 혼을 다시 조립했다면 영향을 받은 축을 점검한다.

## 개발용 검사

변경한 경로만 선택한다. 필요한 의존성이 있는 환경에서 아래 명령 중 해당하는 것을 실행한다. Qt와 물리 엔진의 네이티브 라이브러리가 충돌한다면 환경별로 나눠 실행하고 각각의 결과를 남긴다.

```bash
python -B .agents/skills/verify-real2sim/scripts/check.py --test robot_learning_workbench/tests/test_calibration_contract.py::test_per_axis_zero_before_range_is_independent_of_previous_sdk
python -B .agents/skills/verify-real2sim/scripts/check.py --test real2sim_builder/tests/test_effective_joint_calibration.py::test_recorded_scene_keeps_validation_separate
python -B .agents/skills/verify-real2sim/scripts/check.py --test robot_learning_workbench/tests/test_mujoco_model.py::test_recording_refit_reexports_cameras_and_only_forward_correction
python -B .agents/skills/verify-real2sim/scripts/check.py capture
python -B .agents/skills/verify-real2sim/scripts/check.py ui-integration
python -B .agents/skills/verify-real2sim/scripts/check.py --level runtime native-simulation
git diff --check
```

기본 검사는 임시 자료를 사용한다. 실제 MuJoCo 렌더, Isaac 물리 실행, 실물 영상 보정, 정책의 실물 성공률은 별도 결과다. 의존성이 없어 검사를 시작하지 못한 경우 통과에 포함하지 않는다.

Qt 수명주기 검사는 일부 테스트가 백엔드 프로세스에서도 PyQt6를 불러온다. 두 환경이 같은 Python 버전과 ABI를 사용한다면 다음처럼 해당 검사에만 Qt 경로를 추가한다. 임시 경로의 상위 폴더에 `.git`이 있으면 Studio가 새 데이터셋 생성을 차단하므로 저장소 밖의 쓰기 가능한 임시 경로를 쓴다.

```bash
backend="${BACKEND_PYTHON:-python}"
qt="${QT_PYTHON:-$PWD/workbench_runs/runtime/qt/bin/python3.11}"
backend_lib=$("$backend" -B -c 'import sysconfig; print(sysconfig.get_path("purelib"))')
qt_lib=$("$qt" -B -c 'import sysconfig; print(sysconfig.get_path("purelib"))')
TMPDIR=/var/tmp PYTHONPATH="$backend_lib:$qt_lib" "$backend" -B .agents/skills/verify-real2sim/scripts/check.py \
  --test robot_learning_workbench/tests/test_qt_lifecycle.py \
  --test robot_learning_workbench/tests/test_qt_workflow.py
```

## 녹화와 정합 확인

[Real / Sim 화면](builder-scene-guide.md)에서 초기 Scene을 선택하고 연결을 종료한 뒤 녹화 폴더를 연다. **정밀 정합 · 새 Scene 만들기**에서 비교 이미지를 확인한다. **로컬 정합만 진행**을 누르면 외부 판독을 생략한다. 전송을 승인한 경우에도 정합용 Side 비교 이미지 한 장만 사용한다.

같은 녹화 폴더의 `refinement.html`에서 정합에 쓰지 않은 뒤쪽 자세의 Side 윤곽과 Wrist 특징점 오차를 비교한다. 검증 기준을 통과하면 새 Scene이 등록된다. 통과하지 못하면 보고서에 남은 이유를 확인하고 초기 Scene을 계속 사용할 수 있다. 영상 파일이 생성되었다는 사실만으로 자세 수와 관측 품질을 판단할 수 없다.
