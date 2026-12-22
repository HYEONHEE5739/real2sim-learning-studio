# 외부 자산과 실행 환경

저장소에는 소스, 테스트와 [설정 예제](../examples/README.md)가 있다. 실제 로봇 구성, Scene, 시연, 학습 결과는 각각 준비한다. 다른 사람의 장치 ID나 측정값을 사용하지 않는다.

| 하려는 일 | 필요한 항목 |
| --- | --- |
| Qt Studio | Qt용 Python, 백엔드 Python, 화면 표시 환경. [시작 스크립트](../run_workbench_ui.sh)에서 환경 변수와 기본 경로를 확인한다. |
| 장치와 하드웨어 보정 | SO-101 모델과 메시, 선택한 Leader·Follower의 장치 설정, Side·Wrist 설정, 호환되는 LeRobot 통신 환경 |
| Scene 제작 | 사용 권한이 있는 사진, 로봇 모델, 자산 및 카메라 정보. 자동 제작에는 Codex CLI, Blender, 격리 실행 환경이 필요하다. |
| MuJoCo | 네이티브 로더용 모델과 메시, MuJoCo, 사용할 수 있는 렌더링 백엔드 |
| Isaac | 해당 환경에서 호환되는 Isaac Sim·Isaac Lab과 USD 자산. 필요하면 `ISAACLAB_ROOT`를 설정한다. |
| 데이터·학습 | 해당 단계의 HDF5, 영상 처리, LeRobot과 PyTorch 환경. 선택한 정책에 따라 별도 의존성이 있다. |

설치 기준은 [공통 계약](../scene_contract/pyproject.toml), [Builder](../real2sim_builder/pyproject.toml), [Workbench](../robot_learning_workbench/pyproject.toml)의 패키지 정의다. 선택한 엔진과 실행 경로를 먼저 정한 뒤 해당 환경의 모듈을 확인한다. 실제 장치가 없는 파일 검사 방법은 [로컬 검증](local-runtime-validation.md)에 있다.

## 공개 범위

[서드파티 고지](../THIRD_PARTY_NOTICES.md)와 [기존 Scene의 자산 출처 검토 목록](scene-asset-inventory.csv)을 보존한다. 목록은 당시 검토 대상이며 새 프로젝트에 필요한 다운로드 명세로 사용하지 않는다. 원 모델, 파생 충돌 메시, 텍스처와 재질별로 출처 및 배포 권한을 확인한다. 원본 사진과 개인 장치 파일, 학습 데이터와 체크포인트를 공개 코드 묶음에 포함하지 않는다.

과거 일부 개발 검사는 Git에 포함되지 않는 로컬 `docs/evidence/` 자료를 참조한다. 해당 원본이 없으면 필요한 환경을 명시해 미실행으로 기록한다. 새 테스트는 임시 폴더에 재생성 가능한 입력을 준비한다. 임의 파일로 옛 검증 결과를 대체하지 않는다.
