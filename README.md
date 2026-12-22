# Real2Sim Learning Studio

SO-101로 시연을 수집하고, 실제 카메라에서 본 작업대를 시뮬레이션에 재구성한 뒤, 적은 시연을 여러 배치로 확장해 정책을 학습·평가하는 Qt 애플리케이션이다.

**처음 실행할 때** 먼저 [외부 자산과 환경](docs/external-assets.md)을 확인한다. Qt와 백엔드에 필요한 패키지는 각각의 `pyproject.toml`에서 확인한다. 저장소 루트에서 실행한다.

```bash
./run_workbench_ui.sh
```

다른 환경을 쓸 때는 `QT_PYTHON`과 `BACKEND_PYTHON`에 각 Python 실행 파일 경로를 지정한다. `WORKBENCH_WORKSPACE`로 작업공간을 바꿀 수 있다. 기본 위치는 저장소의 `workbench_runs/`다.

## 이미 보정한 장치로 새 실험을 시작하려면

1. 기존 작업공간을 그대로 연다. **Scene Prepare → 장치 설정**에서 저장한 장치를 고른다. [파일 검사](docs/local-runtime-validation.md)로 양쪽 로봇의 보정이 유효한지 확인한다.
2. **새 프로젝트**를 만든다. 사용할 보정본을 선택하고 필요하면 **프로젝트에 적용**한다. 새 실험을 만든다는 이유로 영점을 다시 측정할 필요는 없다.
3. **Scene Prepare**에서 사진과 여러 자세의 Side·Wrist 캡처를 모아 **Scene 만들기**로 초기 Scene을 만든다. 이때 관절 영상 보정은 넣지 않는다.
4. **Real / Sim**에서 같은 초기 Scene을 열고 Teleop 추종 중 **녹화 시작 → 녹화 종료 · 저장**을 누른다. 녹화와 제어 종료는 별개다. 연결을 종료한 뒤 **정밀 정합 · 새 Scene 만들기**에서 분석 이미지를 검토한다. 승인한 비교 이미지만 Codex CLI로 보내거나 로컬 정합을 선택한다. 별도 검증에서 개선되면 새 버전을 발행한다.
5. **Workspace Pipeline**에서 검토한 Scene으로 새 Source Demo를 수집한다. Annotation, Datagen, 선별, 학습, 평가를 진행한다. 같은 위치에서만 성공하면 초기 물체 좌표 분포부터 확인한다.
6. **Real Evaluation**에서 같은 최종 Scene과 Follower를 선택하고 관측 전용으로 자세와 잔차를 확인한다. **역변환 검증·승인**에서 설치 점검 근거와 독립 자세의 실측값을 검토한다. 승인 후에도 실물 동작마다 현장 확인이 필요하다. **승인 취소**는 해당 장치 설정의 구동 승인을 해제한다.

새 결과를 만들 때는 같은 경로에 빈 폴더라도 있으면 이름을 바꿔야 한다. 기존 결과 폴더를 삭제했다면 같은 이름을 쓸 수 있다. Studio가 종료를 확인한 작업의 요약은 결과 폴더의 `execution.log`에서 확인한다. 녹화 영상과 정합 보고서는 `recordings/` 안의 같은 회차 폴더에서 확인한다. [폴더별 예시](docs/WORKBENCH_RUNS_LAYOUT.md)

## 문서 안내

| 궁금한 점 | 읽을 문서 |
| --- | --- |
| 파일 구조와 호출 순서는 어떻게 되나? | [아키텍처와 코드 읽기](docs/architecture.md) |
| 영점과 가동 범위가 Sim에 어떻게 전달되나? | [하드웨어와 Real/Sim 보정](docs/calibration-and-feedback.md) |
| 사진으로 Scene을 만들고 검토하려면? | [Scene 제작](docs/builder-scene-guide.md) |
| 학습과 평가에서 어떤 값을 쓰나? | [데이터·제어·평가](docs/data-contracts.md) |
| 결과를 옮기거나 같은 이름을 다시 쓰려면? | [저장 경로와 삭제](docs/WORKBENCH_RUNS_LAYOUT.md) |
| 모터를 움직이지 않고 확인하려면? | [로컬 검증](docs/local-runtime-validation.md) |
| 어떤 외부 파일과 도구가 필요한가? | [외부 자산과 환경](docs/external-assets.md) |

[예제 설정](examples/README.md) · [개발 작업 지침](AGENTS.md) · [서드파티 고지](THIRD_PARTY_NOTICES.md)

자동 보정의 실물 정확도와 정책 성공률은 실제로 선택한 장치와 장면에서 따로 측정한다. 시뮬레이션 결과를 실물 실험 성적으로 표시하지 않는다.
