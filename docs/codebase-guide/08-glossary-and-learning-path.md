# 08. 용어와 직접 코드를 읽는 순서

## 기구학과 프로젝트 저장 용어 연결하기

| 용어 | 이 프로젝트에서의 의미 |
|---|---|
| Project / Scene | Project는 자료와 결과를 담는 컨테이너다. Scene은 Object·Camera·Frame·물성 등 한 장면의 구조화된 상태다. |
| Candidate | 원본의 입력 서명과 출발 Revision을 기록한 편집 사본이다. Agent 제작과 정합은 여기서 일어난다. |
| Revision / Manifest / SHA | 게시한 Scene의 버전, 패키지 구성 목록, 파일 내용의 식별값이다. 세 가지를 함께 확인해야 같은 Scene을 다시 읽었다고 할 수 있다. |
| Scene Photo / Model Reference | 전자는 Scene을 여러 자세에서 관측한 RGB다. 후자는 특정 물체의 가려진 형태나 외관에 대한 참고다. |
| Capture / Pair | Capture는 실제 영상, 측정 q, 시각·Rig를 봉인한다. Pair는 해당 q와 Scene에서 렌더한 Sim을 연결하는 파생 자료다. |
| 학습용 비교와 독립 비교 | 정합에 사용한 영상은 수정안을 만드는 자료다. 후보 검토에 사용하지 않고 수집·관리한 관측은 일반화와 보정 정확도를 따로 확인하는 자료다. 이미 Source를 만들 때 사용한 사진은 비교용으로 격리해도 독립성이 생기지 않는다. |
| Asset / Instance | Asset은 로컬 3D 형상과 버전이다. Instance는 그 형상을 특정 Scene의 프레임과 위치에서 사용한다. |
| Joint Mapping / FK | Mapping은 실제 엔코더 읽기를 모델의 관절 이름·각도로 연결한다. FK는 q에서 링크의 위치와 방향을 계산한다. |
| K / Pose / Mount | K는 카메라 좌표를 픽셀로 투영한다. Pose는 카메라 프레임을 부모 프레임에 연결한다. Wrist Mount는 로봇 링크에 대한 공유 설치 변환이다. |
| Pose / Physics 실행 | Pose는 측정 q에 맞춰 자세를 그린다. Physics는 Step을 진행하며 모터·중력·충돌을 계산한다. |
| User Workflow / R03 | Workflow는 사용자가 원하는 작업 순서다. R03은 Workbench가 Recipe 하나를 검증, 실행, 기록하는 프로세스 계약이다. |

## 자료 하나를 생산자부터 소비자까지 따라가기

1. **UI 가볍게 따라가기.** [SceneInputs](../../robot_learning_workbench/src/robot_learning_workbench/ui/scene_inputs.py#L14)에서 `saveRequested`가 무엇을 전달하는지 읽고 [save_inputs](../../robot_learning_workbench/src/robot_learning_workbench/scene_preparation.py#L79)에서 파일에 어떻게 썼는지 찾는다. Qt의 Signal은 클릭과 저장 작업을 연결한다. Backend가 실제 파일을 쓰는 위치를 확인하면 화면 로직과 자료 계약을 나눠 볼 수 있다.
2. **Agent 응답 한 건 읽기.** [modeling_tasks](../../real2sim_builder/src/real2sim_builder/authoring.py#L1056)에서 준비한 Object ID 하나를 고르고, [apply_scene_plan](../../real2sim_builder/src/real2sim_builder/authoring.py#L1698)에서 같은 ID가 어디에 놓이는지 본다. 한 물체의 `measurements`와 `pose`가 서로 다른 시점에 쓰이는 이유를 설명해 본다.
3. **한 자세에서 손목 카메라까지.** [Capture 관측 적용](../../real2sim_builder/src/real2sim_builder/capture.py#L427)과 [PoseRenderer](../../robot_learning_workbench/src/robot_learning_workbench/robot/pose_render.py#L6)를 비교한다. 카메라 위치를 설명할 때 자료의 q, URDF 링크, 고정 Mount와 K를 순서대로 적는다.
4. **한 장면에서 두 주장 구분하기.** [verify_package](../../real2sim_builder/src/real2sim_builder/export.py#L290)와 [native_profiles](../../real2sim_builder/src/real2sim_builder/registration.py#L8)를 함께 읽는다. 같은 USD 패키지가 구문 검사를 통과하면서도 Isaac 실행 목록에서 빠질 수 있는 이유를 확인한다.
5. **한 단계에서 다음 자료로.** [run.execute](../../robot_learning_workbench/src/robot_learning_workbench/run.py#L480)에서 실행 결과를 저장하는 지점과 [prepare_recipe](../../robot_learning_workbench/src/robot_learning_workbench/recipe.py#L370)에서 후속 작업이 입력을 확인하는 지점을 비교한다.

## 읽은 것을 확인할 질문

- 파란 상자의 화면 위치만 잘못됐을 때 어떤 파일의 어떤 값을 수정하는가? 형상 자체가 잘못됐다면 무엇을 새로 만들어야 하는가?
- Wrist 이미지를 한 자세에서 잘 맞춘 Model은 왜 다른 q에서도 확인해야 하는가?
- 저장된 Agent 응답 재생이 통과했다면 현재 GPT의 어떤 동작까지 확인할 수 있는가?
- 있는 장면을 Qt에서 다시 여는 검사, 실제 카메라 촬영, MuJoCo Pose 영상, Physics 접촉의 결과는 각각 어느 파일에서 확인하는가?

관련 호출 위치는 [소스코드 지도](06-source-code-atlas.md)에서, 현재 확인 범위는 [검증과 남은 과제](05-bug-fixes-explained.md)에서 다시 찾을 수 있다.
