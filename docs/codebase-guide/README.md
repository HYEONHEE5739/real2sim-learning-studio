# Agent Real2Sim 개발자 학습 가이드

이 프로젝트는 **실제 작업 공간을 시뮬레이터에 옮기고, 로봇이 그 안에서 학습하거나 평가할 수 있게 만드는 도구**다. 사진과 메모를 주면 Codex가 어떤 물체가 있는지, 어떻게 모델링하고 배치할지 제안한다. Python Builder는 그 제안을 검사하고, Blender로 실제 3D 파일을 만들고, MuJoCo나 Isaac이 읽을 수 있는 형태로 패키징한다.

예를 들어 “파란 상자의 한 변은 24 mm”라고 적고 세 방향에서 촬영했다고 하자. Codex는 사진에서 같은 상자를 찾고 24 mm라는 문구를 인용한다. Builder는 인용과 단위를 검사해 0.024 m를 해당 물체의 보호 치수로 기록한다. 이후 Real/Sim에서 로봇을 다른 자세로 움직여 얻은 영상은 상자가 화면의 어디에 와야 하는지 확인하는 자료다. 같은 실측 크기를 유지하면서 상자의 위치나 카메라 보정을 개선할 수 있다.

## 지금 어디까지 되는가

- **저장된 실제 장면을 다시 열고 MuJoCo로 볼 수 있다.** 이전 온라인 Codex가 분석·모델링·배치한 장면을 Qt에서 다시 열고, 보관된 실물 Capture의 관절값으로 MuJoCo Pose 렌더를 실행한 증거가 있다.
- **정합의 개선은 아직 제한적이다.** 한 저장 실행에서 Builder의 Side 영상 오차가 줄었고 Wrist는 그대로였다. 다른 관절 자세를 Workbench에서 다시 비교했을 때 Side 오차가 오히려 증가했다.
- **같은 사용자 장면의 물리 실행은 막혀 있다.** 기록에서 MuJoCo Physics는 Wrist 마운트 링크의 관성 정보, Isaac은 로봇 Articulation USD 바인딩이 부족했다. 합성 물리 시험과 Isaac USD 파싱은 별도 결과다. [완성도와 근거](05-bug-fixes-explained.md)

이 가이드는 2026-11-20의 `feat/agent-real2sim` 작업 트리를 설명한다. Git HEAD는 `56cb96d`이며 Agent 전환의 미커밋 소스도 조사 대상이다. 현재 가이드 작성에서는 기존 실행 증거를 읽었다. 사용 절차만 빠르게 확인하려면 UI 안내와 운영 가이드를 먼저 보면 된다. [UI 안내](../auto-reconstruction-ui.md) · [설정과 실행 명령](../../real2sim_builder/AUTO_SCENE_FITTING.md)

## 화면에서 일어나는 일

| 화면 또는 작업 | 하는 일 | 결과 |
|---|---|---|
| Scene Prepare | 사진·참고 이미지·메모·선택 Rig를 저장하고 **Scene 만들기**를 시작한다 | 수정 가능한 Candidate, 모델 버전, 첫 렌더와 작업 기록 |
| Real/Sim | 등록된 장면을 열고 같은 로봇 자세에서 실제 영상과 Sim 영상을 비교한다 | RGB·측정 관절값이 묶인 Capture와 그 파생 Pair |
| 정밀 정합 | 여러 자료를 사용해 장면 수정안을 제안하고 기존 결과와 비교한다 | 보호 조건과 영상 비교를 통과한 결과 또는 검토 요청 |
| Native Export와 Workspace Pipeline | 엔진이 읽는 패키지를 만들고 준비된 물리 프로필로 로봇 시연·학습·평가를 이어 간다 | 엔진별 Scene, Dataset, 정책, 평가 기록 |

**개발자가 처음 기억할 한 가지**는 `Candidate`가 편집 중인 초안이고 `Export`는 특정 순간을 봉인한 패키지라는 점이다. 초안의 위치를 바꿔도 이전 Export는 그대로다. 화면에 보이는 3D의 유효성, 실물과의 영상 정합, 접촉을 포함한 물리 유효성도 각각 따로 확인한다.

## 읽는 순서

| 장 | 답하는 질문 |
|---|---|
| [01. 시스템 구조](01-system-architecture.md) | 어느 프로세스에서 무슨 일을 하고 어디에 저장하나 |
| [02. Scene Prepare와 Agent 정합](02-scene-reconstruction.md) | 버튼이 Python과 Codex를 거쳐 어떻게 새 장면과 정합 결과가 되나 |
| [03. Camera, Asset, Native Export](03-camera-assets-simulation.md) | URDF·FK·카메라·3D 모델을 어떻게 결합하고 두 엔진으로 내보내나 |
| [04. 로봇학습](04-robot-learning.md) | 준비된 Scene이 어떻게 시연·Dataset·학습·평가로 이어지나 |
| [05. 구현 상태와 남은 과제](05-bug-fixes-explained.md) | 무엇이 검증됐고 무엇을 먼저 해결해야 하나 |
| [06. 실제 소스코드 지도](06-source-code-atlas.md) | 기능별 시작 함수와 다음 파일은 어디인가 |
| [07. 기록 읽기와 디버깅](07-execution-and-debugging.md) | 다시 실행하지 않고 실패 경계를 어떻게 찾나 |
| [08. 용어와 학습 경로](08-glossary-and-learning-path.md) | 어떤 개념을 먼저 이해하면 코드를 따라갈 수 있나 |
