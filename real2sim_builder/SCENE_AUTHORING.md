# Scene 제작 — Agent Real2Sim

Scene Prepare에서 장면 사진, Object별 Model Reference, Scene Memo, Robot Rig를 설정한다. 버튼, 저장 위치, 실행·중단·재개와 Native Export의 전체 절차는 통합 안내를 따른다. [Agent Real2Sim 통합 안내](AUTO_SCENE_FITTING.md)

## 기본 제작

Auto Reconstruction 화면에서 로그인·모델·추론 강도를 확인하고 **새로 생성** 또는 **이어서 실행**을 선택한다. Codex는 실제 RGB와 Memo를 해석하고, Library 자산을 선택하거나 Blender 소스를 작성한다. Builder는 Native 렌더와 비교 결과를 Candidate에 저장한다.

물체마다 독립 Asset과 Instance를 기록한다. 동일 Asset 버전을 재사용할 수 있으며 각 Instance의 Pose는 별도다. 형상·재질 수정은 선택한 Object의 새 USDA 버전에, 배치 수정은 Candidate Pose에 기록한다.

## 수동 Blender 제작

별도 작성한 bpy 스크립트를 기존 Object 제작 경로에 전달할 때 다음 명령을 사용한다. 일반 생성과 정합은 통합 안내의 `reconstruct`와 `refit-pairs`를 사용한다.

```bash
python -B -m real2sim_builder.cli blender-object-author PROJECT --candidate NAME --script author.py --objects OBJECT_ID
```

## 제작 기록

Candidate `evidence/index.html`을 UI의 **제작 기록 / 결과 이미지 보기**로 연다. 원본은 Scene/Model 사진임을, Box는 Codex annotation임을, Front/Side/Top/Isometric과 Scene 비교는 실제 렌더임을 구분한다.

```text
evidence/
  01_scene_analysis/attempt_*/
  02_object_modeling/OBJECT/attempt_*/
  03_scene_composition/attempt_*/
  03_first_scene/attempt_*/
  04_iterations/iteration_*/
    real_views/ sim_before/ sim_after/ comparisons/
    changes.json checkpoint.json report.md
  05_physics/attempt_*/
  06_final_comparison/attempt_*/
  index.json index.html
```

최초 Scene/Camera/Manifest/Checkpoint는 이후 수정 전에 저장하고 같은 입력에서 덮어쓰지 않는다. 각 작업 기록에는 실행 모델·가이드 SHA·실제 파일 SHA·간결한 설계/수정 근거·상태를 연결한다. 미실행 After/Physics 이미지는 만들지 않는다. Stop 후에도 완료 자료와 최초·최선 결과는 남는다.

## 좌표와 보호

Camera plan의 pose는 Camera-to-parent optical frame, Object pose는 기존 Object parent 기준이다. Side는 공유 고정 Pose, Wrist는 기존 URDF Link의 공유 Mount와 실제 measured q/FK를 사용한다. 사진 Camera와 미보정 Mount는 estimated이며 렌즈명·사진 수만으로 보정 완료가 되지 않는다.

실측·보호 관계·기존 Calibration 변경은 Candidate의 기존 preserve/validate에서 거부한다. 확정 접촉은 부모 지지면과 실제 Collision/Anchor를 기준으로 재계산한다. World origin=바닥 가정은 하지 않는다.

## 명시 고급 기능과 Export

Precision Calibration, 명시 landmark와 카메라 보정, Teleop/Capture, Task/Recipe, Dataset/DataGen/Training은 기존 진입점을 사용한다.

검증 가능한 체크포인트가 있으면 Agent가 검토용 Native Package 게시를 시도한다. Candidate의 Current 채택에는 명시적인 Promote가 필요하다. 기존 Revision과 Manifest는 불변이다. 실행 프로필과 모드별 차단 사유는 통합 안내의 Export 절을 따른다. Photo Camera는 제작과 비교를 위해 Package에 보존하고 Real/Sim의 기본 센서는 Side/Wrist를 사용한다. [MuJoCo·Isaac Export와 실행 준비](AUTO_SCENE_FITTING.md#mujocoisaac-export와-실행-준비)

## Workspace Library와 Real/Sim 정밀 정합

Workbench Scene Prepare의 **Object Library · 3D 보기**는 검증된 실제 USDA의 Visual/Collision을 읽는다. Orbit(우클릭), Zoom(휠), Pan(가운데), Reset 및 버전 선택을 지원한다. 추가/버전 지정은 선택 Candidate에만 적용한다.

Viewer는 PyQt6 OpenGL Depth Buffer를 사용한다. Desktop OpenGL4.1 이상/X11 등 실제 GL Context가 필요하며 QPA offscreen은 지원하지 않는다. GPU가 없는 환경에서는 명시 오류를 표시하고, 원본 USDA는 바꾸지 않는다. Texture/양면/투명 Collision 지원 범위와 실제 컵 Before/After는 [렌더링 수정 기록](../docs/cup-viewer-rendering-fix.md)을 따른다.

기본 표시 설정은 **Visual100% / Collision Front0% / Collision Hidden0%** 세 슬라이더다. Front100%/Hidden20%로 기존 X-Ray를 표시하고 두 Collision 값을0%로 돌리면 Visual Only다. Visual0%에서도 Edge 판정용 Depth는 유지한다. 청록 실선은 보이는 Collision, 주황 점선은 가려진 Collision이다. Reset은 Camera만 초기화한다. [현재 UI 사용·검증](../docs/object-library-viewer-ui.md)을 따른다.

X-Ray·Feature Edges25°를 기본 방식으로 준비하고, 접힌 Advanced / Debug에서 Visible Only/All Edges/Angle·Collision Only를 사용한다. Collision Only 토글을 해제하면 기존 세 슬라이더와 표시 상태로 복귀한다. 기본 자산 정보는 크기/충돌 검증 상태이며 추가 메타데이터는 고급 영역에 있다. Feature는 기존 인접 면의 각도·Boundary·구조적 Edge와 시점 Silhouette을 사용하며 원본 Asset을 바꾸지 않는다. [Feature 수학·실제 컵 비교](../docs/object-library-wireframe-readability.md)를 따른다.

Real/Sim 정합의 두 진입점과 Capture 선택 기준은 UI 안내에 있다. [Auto Reconstruction UI](../docs/auto-reconstruction-ui.md)
