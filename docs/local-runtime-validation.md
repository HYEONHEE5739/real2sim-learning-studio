# 로컬 검증

## 보정본을 파일로만 확인하기

저장소 루트에서 Workbench 백엔드 환경을 사용한다. 아래 예시에서 `DEVICE`는 장치 구성 폴더 이름이다. 다른 작업공간에서는 먼저 `WORKBENCH_WORKSPACE`를 지정한다. 이 명령은 현재 선택한 파일과 저장한 장치 구성을 확인한다. USB 연결, 레지스터 읽기·쓰기, 토크 변경, 프로젝트 적용을 하지 않는다.

```bash
export PYTHONPATH="$PWD/scene_contract/src:$PWD/real2sim_builder/src:$PWD/robot_learning_workbench/src${PYTHONPATH:+:$PYTHONPATH}"
DEVICE=so-101-device "${BACKEND_PYTHON:-python}" -B - <<'PY'
from pathlib import Path
import os
from scene_contract.calibration_set import read_set
root = Path(os.environ.get("WORKBENCH_WORKSPACE") or "workbench_runs")
cfg = root / "devices" / os.environ["DEVICE"] / "capture.yaml"
record = read_set(cfg, cameras=True)
if not record:
    raise ValueError("하드웨어 캘리브레이션을 선택하세요.")
for role in record["roles"]:
    print(role, record["revision"])
    for name in record["joint_order"]:
        joint = record["roles"][role]["profile"]["joints"][name]
        limits = joint["motor"]["calibration"]
        print(name, "zero", joint["anchor_raw"], "min", limits["range_min"], "max", limits["range_max"])
PY
```

각 행은 관절 이름, 호밍을 반영한 영점과 양 끝의 RAW다. Follower만 점검하려면 read_set의 roles에 ('follower',)를 지정한다. 파일을 읽어도 현재 설치 조건이나 모터 레지스터 상태는 확인할 수 없다.

## 오프라인 회귀

[검사 도구](../.agents/skills/verify-real2sim/SKILL.md)를 백엔드 Python에서 실행한다. 기존 Qt 인터프리터는 QT_PYTHON으로 지정한다. 테스트는 임시 파일, 합성 녹화와 메모리 장치를 사용한다. 개인 작업공간과 과거 증거 자료 없이 실행하도록 유지한다.

저장소의 `docs/`는 설명서 전용이다. pytest와 자식 프로세스에는 이 디렉터리가 비어 있는 읽기 전용 공간으로 보인다. 검증 로그·JUnit·임시 렌더는 검사 도구가 출력하는 시스템 임시 경로에서 확인한다. Studio의 세션과 Recipe 실행 결과는 작업공간에 저장한다. 과거 검증 폴더를 복원하거나 새로 만들 필요가 없다. Scene의 `input/evidence.yaml`과 Candidate의 검토 이미지는 해당 Scene에 속한다.

~~~bash
CHECK=.agents/skills/verify-real2sim/scripts/check.py
python -B "$CHECK" ui-integration
python -B "$CHECK" --level runtime precision-alignment
python -B "$CHECK" --test real2sim_builder/tests/test_builder_export.py
~~~

전체 회귀를 명시적으로 요청받은 경우에만 같은 도구로 --full --collect-only와 --full을 실행한다. 네트워크 차단이나 Codex 실행 격리가 실패하면 검사 환경을 확인한다. 3D 뷰포트는 데스크톱 OpenGL 컨텍스트가 필요하다. USD를 여는 검사와 물리·센서를 실제로 실행하는 검사는 구분한다.

## 보관 자료 선택 검사

합성 검사에 보관 자료 대조를 추가하려면 절대 경로를 해당 명령에만 지정한다. 카메라 입력은 Side와 Wrist의 원래 내부행렬, 부모 프레임과 광학·엔진 변환을 담은 camera-probes.json이다. 로봇 입력은 메시가 연결된 SO-101 URDF와 finger_convex_parts.json 및 usd_contact_pads.json이 있는 폴더다. 경로를 지정한 경우 읽기나 검증이 실패하면 검사도 실패한다.

~~~bash
REAL2SIM_CAMERA_PROBES="$PROBES" python -B "$CHECK" --test real2sim_builder/tests/test_builder_calibration.py::test_camera_matrices_and_projection_direction
REAL2SIM_MODEL_URDF="$URDF" REAL2SIM_FINGER_ASSETS="$PARTS" python -B "$CHECK" --test robot_learning_workbench/tests/test_mujoco_model.py::test_robot_compiler_keeps_calibrated_model_and_installs_finger_parts
~~~

## 현장 검증

[Scene 제작](builder-scene-guide.md)에서 지정한 자세로 관측 결과를 확인한다. [하드웨어와 피드백](calibration-and-feedback.md)의 설치 조건, 독립 자세 실측값과 명령 한계를 검토한다. 현장 점검이 끝나기 전에는 실물 명령을 승인하지 않는다. 모의 장치의 전송 기록은 현장 검증을 대신할 수 없다.
