# auto_005에서 실제 손끝과 Sim 손끝이 어긋나는 이유

2026-11-27 · `scene-pickplace-colorblock` · SO-ARM101 + Wrist Camera · `feat/agent-real2sim` · HEAD `56cb96d` 및 현재 작업 트리.

## 최신 결과 · 이 Scene의 Side 손끝만 맞춘 경우

**이 Scene의 세 자세에서는 Sim의 어깨 들기 관절에 +4.02°를 더하면 손끝 위치 오차가 22.3 → 4.9 px로 줄었다. 따로 남긴 세 자세에서는 15.2 → 18.9 px로 커졌다.** 이 값을 장비 공용 Calibration으로 채택할 근거는 부족하다. 이전 7일 실험에는 다른 Scene도 포함됐다. 이번 결과의 입력은 `scene-pickplace-colorblock/session_20261119_01`의 Side 사진과 측정 q, `auto_005/candidate_scene.yaml`에 저장된 형상·URDF·Side 카메라·로봇 베이스다.

640×480 실사진에서 보라색 **고정 손가락의 맨 아래 끝**을 하나씩 표시했다. Native MuJoCo 렌더에서는 같은 부품의 가시 픽셀 중 최하단 행의 가로 중앙을 읽었다. Side 카메라 및 베이스는 저장 초안 위치에 고정했다. Wrist 영상, 작업지 모서리, 블록 및 컵 위치는 이번 보정의 오차 계산에 쓰지 않았다. 저장 초안의 카메라 자세 자체에는 이전 Scene 정합의 영향이 있으므로 관절과 카메라 오차를 독립적으로 분리한 실험은 아니다.

| Capture | 실물 손끝 (x, y) px | 측정 q 그대로 (Δx, Δy) px | 공통 +4.02° (Δx, Δy) px | 사진별로 맞춘 재생 (Δx, Δy) px |
|---|---:|---:|---:|---:|
| 004 · 추정 | (254, 254) | (−14.5, −15) | (−5.5, +4) | (0, 0) |
| 006 · 추정 | (337, 121) | (−3.5, −17) | (−0.5, −1) | (−0.5, 0) |
| 007 · 추정 | (222, 136) | (−5, −27) | (0, −5) | (0, 0) |
| 001 · 별도 비교 | (368, 57) | (−6.5, +5) | (−13, +25) | (−0.5, 0) |
| 003 · 별도 비교 | (311, 334) | (−17.5, −10) | (−10.5, +9) | (0, 0) |
| 005 · 별도 비교 | (401, 252) | (−13.5, −6) | (−7, +6) | (0, 0) |

Δ는 Sim에서 실물을 뺀 값이다. 가로는 오른쪽, 세로는 아래가 양수다. 높이 오차만 보면 추정 세 장에서 20.4 → 3.7 px RMS, 별도 세 장에서 7.3 → 15.7 px RMS다. 002번은 손끝이 화면 밖이어서 제외했다. 별도 세 장에는 원본에 `capture_quality_not_static` 표시가 있고 일곱 장 모두에 `unbound_capture_calibration` 표시가 있다. 공통 보정값은 004·006·007에서만 구했다. 별도 세 장은 이 공통값이 다른 자세로 옮겨 가는지 살피는 참고 자료다.

- **공통값 선택.** 그리퍼 개폐는 고정하고 팔 5축 각각, 2축의 모든 조합, 5축 전체를 비교했다. 관절 한도와 ±6° 범위 안에서 가로·세로 재투영 오차와 보정량을 함께 최소화했다. 세 장 중 한 장씩 빼서 계산한 예측 RMS가 최저값에서 1 px 이내인 후보 중 축 수가 가장 적은 모델을 골랐다. 선택된 어깨 들기 값은 어느 한 장을 뺐는지에 따라 +3.56°~+4.28°다. +4.02°의 부호는 **측정 q에서 Sim 재생 q로 가는 덧셈**이다.
- **사진별 정합.** 각 사진에서 독립적으로 다섯 관절에 작은 변화를 허용하면 여섯 장 모두 선택한 손끝이 표시점에서 0~0.5 px에 놓인다. 이는 같은 사진으로 맞추고 잰 잔차로, 수동 표시의 실제 정확도나 다음 자세의 예측 오차와 구분해야 한다. 손끝 한 점은 사진에서 가로·세로 두 값만 제공한다. 사진별 2×5 투영 미분행렬의 계수는 모두 2였으며 같은 손끝에 대응하는 관절값은 여러 개다.
- **적용 및 검증 범위.** 원본 raw 피드백과 각 Capture의 매핑으로 여섯 관절의 측정 q를 재현했다. 저장 초안·URDF·Scene 자산·Capture 등 입력 152개는 실행 전후 SHA가 일치했다. Native 재생과 수정 q 기록은 진단 폴더에 저장했다. UI의 장비 Calibration, 실물 명령, Scene 배치는 수정하지 않았다. 영상에서 본 세로 오차를 세계 좌표 높이(mm)로 환산하지 않았다.

[여섯 사진의 실물·기본·공통 보정·사진별 재생 비교](../../workbench_runs/diagnostics/auto005-robot-kinematics/saved-draft-side-tip/side-tip-replay.jpg) · [공통값 평가와 원본 SHA](../../workbench_runs/diagnostics/auto005-robot-kinematics/saved-draft-side-tip/side-tip-fit.json) · [사진별 Sim 재생 q와 오차](../../workbench_runs/diagnostics/auto005-robot-kinematics/saved-draft-side-tip/side-tip-replay.json)

## 이전 조사 · Wrist 및 여러 날짜를 사용한 실험

**같은 Follower에서 보정값을 재사용할 수 있는지 7일치 Capture로 추가 확인했다.** 새 후보는 제외한 날짜들의 Side 손가락 구멍 오차를 평균 10.88 → 6.73 px RMS로 줄였다. 11월 9일에는 손끝 높이 오차가 5.43 → 13.08 px로 커졌다. 현재 적용 범위는 저장된 관절값을 이용한 오프라인 Sim 재생이다. [여러 날짜의 추정·재생 결과](#같은-follower의-보정값을-재사용하는-실험)

**관절 피드백을 잘못 전달해서 생긴 오차라는 증거는 없었다. 실제로 어긋나는 것은 영상에 투영한 로봇의 형상이다.** 007에서 Sim 고정 손가락의 구멍 중심은 실물보다 7.9 px 위에, 같은 부품의 끝은 23.4 px 위에 있다. 같은 영상에서 작업지와 세 블록 상면의 기준점은 네 자세에 공통인 Side 카메라로 2.12 px RMS까지 맞는다. 어느 관절이 몇 도 처졌는지, 정확히 몇 mm 차이인지는 이 사진에서 결정할 수 없다.

**우선 손끝을 맞추려고 어깨 영점이나 Side 카메라를 바꾸지 않는 편이 타당하다.** 어깨를 +2.315° 바꾸자 세 자세 모두 Side 손끝은 개선됐지만 004번 Wrist의 작업지 모서리 오차는 1.9 → 32.1 px가 됐다. Wrist 안에서도 고정 손가락과 움직이는 손가락의 오차가 다르다. 먼저 실물 손가락의 표식과 정지된 공간의 높이가 알려진 표식을 함께 관측하면, 카메라와 함께 움직이는 오차와 월드에서만 보이는 오차를 나눌 수 있다.

[Side 실사진과 전후 윤곽][side] · [Wrist 실사진과 전후 윤곽][wrist] · [어깨를 바꿨을 때 Wrist에서 생기는 오차][trade]

## 어떤 결과를 다시 실행했나

| 자료 | 확인한 내용 |
|---|---|
| 입력 | `session_20261119_01`의 002·004·006·007. 각각 실물 Side/Wrist RGB 640×480와 Follower 기록. 동결된 `training_ids` 8개와 파일 SHA 대조. `refit=false`인 Scene Prepare 자료다. 당시 Real/Sim에서 추가로 찍었다는 뜻이 아니다. |
| 다른 촬영 | 동일 세션의 001·003·005는 동결된 문맥에서 `capture_quality_not_static`로 제외됐다. 이 분류만으로 팔이 실제 움직였다고 판단할 수 없다. 네 적격 자세 모두 기존 Scene 피팅에 쓰였다. 신규 독립 검증 자세는 0개다. |
| UI의 저장 초안 | `candidate_scene.yaml`, `workspace/draft.json`이 가리키는 `review_002`. 이 초안은 관측 바인딩을 붙이기 전 형태다. 진단 복사본에 같은 Rig SHA의 이름 매핑과 항등 픽셀 변환을 적용했다. 개별 사진의 월드 카메라 Pose를 주입한 경우는 0개다. 초안의 K·배치·형상으로 다시 렌더한 8장 모두 저장된 해당 비교 RGB와 픽셀 차이 0. |
| 마지막 실험 | `workspace/work/experiments/studio_complete/scene.json`, fit17. 작업로그에 인용된 23 px의 출처다. 같은 방법으로 다시 렌더한 8장 모두 원래 실험 RGB와 픽셀 차이 0. 초안과 마지막 실험의 Side 초점거리 fx는 각각 약 847, 869 px다. 아래 표에는 어느 것을 비교했는지 표시했다. |
| 실행 범위 | Builder MuJoCo 실제 RGB 및 가시 형상 ID, Workbench의 관절형 MuJoCo 모델, 분리한 Isaac/PhysX 관절형 모델. 실제 로봇 연결, 새 사진·온라인 Agent·전체 회귀 없음. 실험에서 바꾼 관절값과 카메라 값은 진단 복사본에만 적용했다. |

[동결된 입력][ctx] · [저장 초안 포인터][draft] · [마지막 실험 작업로그][log] · [저장 초안 재현 수치][saved] · [마지막 실험 재현 수치][fitstats]

## 측정 q가 모델과 카메라에 도달하는 경로

1. **모터 → 측정값.** Workbench의 `Follower.read()`가 여섯 모터의 `Present_Position`을 한 번에 읽는다. 동일 raw 패킷에서 LeRobot 정규화 값도 계산한다. 팔 다섯 축은 calibration-relative degree, 그리퍼의 native 값은 0–100%다. 저장된 `q_measured`는 두 값의 단위를 혼용하지 않고 Follower precision profile로 변환한 여섯 개의 모델 rad다. Leader 목표나 실제 손끝 위치 측정과는 의미가 다르다. [장치 읽기](../../robot_learning_workbench/src/robot_learning_workbench/robot/devices.py#L143) · [관측값 변환](../../robot_learning_workbench/src/robot_learning_workbench/robot/calibration.py#L264)
2. **영점·방향·단위.** 관측기는 raw/native 일관성을 검사하고 encoder 주기의 가지를 정한 뒤 `(raw_unwrapped − anchor_raw) × rad_per_count + reference_angle_rad`를 사용한다. 이 세션에서는 여섯 축 모두 수동 검토 프로파일에 있고 `physical_verified=false`다. 아래 표의 양의 기울기는 각 **URDF 로컬 관절축**에 대한 방향이다. 002의 실물 raw 그리퍼 1915와 영점 2026은 −0.16717 rad로 재현된다. 네 Capture의 저장 raw/native로 재계산한 여섯 q와 저장 q의 최대 차이는 0 rad다. [기준점 피팅](../../robot_learning_workbench/src/robot_learning_workbench/robot/calibration.py#L150) · [002 원본 매핑][manifest]
3. **측정 시각 → 각 RGB.** 장치 읽기가 끝난 호스트 monotonic 시각으로 이력을 쌓는다. 카메라에는 호스트 읽기 구간이 기록된다. Builder는 이미지별 시각을 감싸는 측정 샘플에서 보간하고, 이산 축이 선언되면 왼쪽 값을 유지한다. 8개 RGB가 모두 이력 안에 있었다. 가장 가까운 샘플은 5.62–16.06 ms 떨어져 있었고, 각 Capture의 약 0.6초·19개 샘플 동안 여섯 q의 기록상 변화 폭은 전부 0 rad였다. 이번 정지 자세에서 보간이 23 px를 만들었다는 근거는 약하다. 노출 자체의 하드웨어 timestamp나 링크의 미세 진동은 이 자료에 없다. [수집](../../robot_learning_workbench/src/robot_learning_workbench/robot/session.py#L45) · [카메라 시각](../../robot_learning_workbench/src/robot_learning_workbench/robot/devices.py#L401) · [보간](../../real2sim_builder/src/real2sim_builder/capture.py#L253) · [이미지 결합](../../real2sim_builder/src/real2sim_builder/capture.py#L661)
4. **Capture → 선택한 Rig.** Capture 원본 URDF와 장착 카메라가 있는 선택 Rig는 파일 identity와 관절 나열 순서가 다르다. `alignment_observation()`은 바인딩과 양쪽 모델 정보를 확인하고 이름으로 재배열한다. 여섯 축을 이름 사전으로 대조했고, 네 q에서 두 URDF가 공유하는 모든 링크의 base-relative FK 행렬 차이는 0이었다. Wrist mount/optical은 선택 Rig 쪽 추가 프레임이다. [관측 바인딩](../../real2sim_builder/src/real2sim_builder/capture.py#L124) · [재배열](../../real2sim_builder/src/real2sim_builder/observations.py#L79) · [선택된 URDF][urdf]
5. **Rig → World → 두 영상.** `link_transforms()`는 부모에서 자식으로 URDF joint origin의 xyz/rpy를 먼저 적용하고 해당 로컬 축의 회전을 곱한다. 이 Rig의 가동축 여섯 개는 모두 로컬 +Z다. `observation_scene()`은 측정 q로 매 이미지의 링크 프레임과 링크에 붙은 Visual을 같이 갱신한다. Side 카메라는 World에 고정된다. Wrist는 `T_world_base × FK(base→gripper) × T_gripper_mount × T_mount_optical × T_optical_camera`다. `gripper` 링크에 달린 고정 손가락과 mount는 함께 움직이고, 가동 손가락 `jaw`만 여섯 번째 관절로 더 회전한다. TCP `tool0`는 고정 손가락 링크의 로컬 z=−0.1 m에 정의되어 사진의 최하단 픽셀과 일치해야 하는 점은 아니다. K, 왜곡, 픽셀 변환이 마지막 투영을 정한다. [FK](../../real2sim_builder/src/real2sim_builder/calibration/geometry.py#L132) · [프레임 갱신](../../real2sim_builder/src/real2sim_builder/capture.py#L469) · [월드 변환](../../real2sim_builder/src/real2sim_builder/scene.py#L282) · [픽셀 투영](../../real2sim_builder/src/real2sim_builder/cameras.py#L138)
6. **Pose와 Physics.** Builder 비교는 링크에 붙인 Visual의 FK를 갱신한 뒤 MuJoCo RGB와 가시 형상 ID를 얻는다. 별도의 관절형 Workbench Pose 경로는 MuJoCo의 이름별 qpos와 0 qvel에 `mj_forward`를, Isaac에서는 이름별 joint state·0 속도·forward/update를 사용한다. 시간 적분에 따른 모터 추종, 중력 처짐과 접촉을 검사하는 실험과는 목적이 다르다. [Builder 렌더](../../real2sim_builder/src/real2sim_builder/rendering.py#L498) · [Workbench 두 엔진](../../robot_learning_workbench/src/robot_learning_workbench/robot/pose_render.py#L9) · [MuJoCo 공식 함수 설명](https://mujoco.readthedocs.io/en/3.3.7/APIreference/APIfunctions.html#mj-forward)

| 축 | 기준 raw | rad/count | 수동 참조 raw 범위 |
|---|---:|---:|---|
| Shoulder pan | 2028 | +0.001548 | 2028–3043 |
| Shoulder lift | 2073 | +0.001534 | 2073–3097 |
| Elbow flex | 2084 | +0.001537 | 2084–3106 |
| Wrist flex | 2062 | +0.001521 | 2062–3095 |
| Wrist roll | 2047 | +0.001534 | 2047 한 지점 |
| Gripper | 2026 | +0.001506 | 2026–3069 |

기준각은 여섯 축 모두 수치적으로 0에 가깝다. Wrist roll의 한 점은 offset을 정하고 기울기는 motor/native 환산에 의존한다. 네 자세 모두 Wrist roll과 그리퍼 raw가 수동 참조 범위 밖이다. 이는 **실측으로 검증되지 않은 구간의 외삽**이다. URDF 한도와 수동 참조 범위는 다른 개념이며 Capture의 `joint_limit_warnings`는 비어 있다. 두 구간을 혼동해 q를 경계에서 자르면 원관측을 잃는다.

### 두 Native 엔진과 FK의 수치 대조

| 실험 | 비교한 좌표와 결과 | 검증 범위 |
|---|---|---|
| Builder FK ↔ 관절형 MuJoCo | 네 자세의 base부터 jaw, tool0, mount, optical까지 10프레임. 두 Scene을 통틀어 World 위치 최대 차이 **5.69×10⁻¹³ m 미만**, 회전행렬 성분 차이 **2.50×10⁻¹² 미만** | Workbench `robot_xml(pose_only=True)`로 생성한 모델에 q를 이름으로 입력. tool0는 site로 비교. RGB를 그린 Builder의 강체 배치와 별개의 관절형 경로다. |
| Builder FK ↔ Isaac Sim 5.1 / PhysX | 같은 URDF 복사본을 새 Stage에 fixed base, fixed joint 보존으로 실제 import. 4자세 × 동일한 10프레임 모두 조회. 실측 q를 float32로 기록·재조회한 차이 0. **base-relative 위치 최대 2.25×10⁻⁷ m 미만**, 회전행렬 성분 차이 **1.05×10⁻⁶ 미만** | PhysX 관절 transform을 갱신한 뒤 비교. RGB·동역학 검증은 범위 밖이다. Importer가 카메라 mount의 질량 누락을 경고했고 광학 프레임에 대체 관성을 할당했다. 이 수치로 질량이나 접촉의 정확도를 판정할 수 없다. |
| Studio에서 저장 초안 실행 | `auto_005` Review Package의 MuJoCo·Isaac Pose/Physics 모두 `BLOCKED`. 실행 프로파일 파일은 빈 객체이고 기록된 이유는 manifest에 결합된 Follower 매핑 1개가 필요하다는 것이다. | 개별 Capture에 precision 매핑이 있고 진단기에서 해당 q를 읽을 수 있는 것과, 발행 Package가 실행 매핑을 제공하는 것은 별개다. 이번 조사에서 Studio 버튼을 통한 해당 Package 실행은 검증하지 않았다. |

[MuJoCo 결과][fitstats] · [Isaac 실제 링크별 결과][isaac] · [Isaac importer 로그][ilog] · [Candidate 실행 준비 기록][rec]

## 실사진에서 어디까지 차이를 찾을 수 있나

아래 오차는 **Sim − 실제**이고 x는 오른쪽, y는 아래쪽이 양수다. 수치는 원본 640×480의 px다. Side의 구멍과 손끝은 동결 실험의 수동 표식과 CAD 투영을 사용했다. 손끝은 보이는 고정 손가락의 아래 윤곽을 썼다. 투영한 연속 좌표와 가장 아래에 실제로 칠해진 래스터 픽셀의 결과를 함께 확인했다.

| Capture | Side 바닥발·어깨 주변 | Side 말단 구멍 (Δx, Δy) | Side 손끝 (Δx, Δy) | Wrist 고정 / 가동 손가락 위쪽 Δy | URDF의 수평 TCP 도달거리 |
|---|---|---:|---:|---:|---:|
| 002 | 발과 어깨·상완 일부. 어깨 부근 왼쪽 윤곽 Δx +10 | 화면 밖 | 화면 밖 | +2 / +8 | 216.4 mm |
| 004 | 윤곽 +9. 손목·카메라 하우징·그리퍼가 함께 보임 | −4.1, −3.2 | −13.3, −13.1 | +3 / +9 | 273.6 mm |
| 006 | 윤곽 +19. 몸체는 오른쪽, 손가락은 화면 상단 | +4.3, −1.8 | −3.7, −13.4 | +3 / +8 | 202.0 mm |
| 007 | 윤곽 +16. 손목 일부와 고정 손가락이 보임 | +4.4, −7.9 | −4.8, −23.4 | +3 / +10 | 273.4 mm |

- **Base에서 시작하는가?** 보이는 오른쪽 발의 `x=625`에서 기존 실사진 표식은 y≈282, 렌더는 저장 초안 281, fit17 283이다. 발끝의 이 단면은 잘 맞지만 베이스 반대편과 회전축은 잘려 있다. 전체 Base 6자유도가 맞았다는 근거로는 부족하다.
- **어느 링크부터인가?** 책상과 맞닿아 보이는 어깨 부근에서 이미 어긋난 외곽선이 있다. y=183 주변 5행의 명암 경계와 Native 가시 로봇 경계를 비교했다. 004는 어두운 문턱을 85에서 65로 바꾸면 실사진의 다른 경계로 넘어가므로 근거가 약하다. 002·006·007은 같은 변화에서 약 1 px 이내다. 팔꿈치 축은 네 영상에서 신뢰할 대응점을 잡을 수 없고, 손목 회전축도 004의 보이는 하우징 윤곽과 구분하기 어렵다. **처음 어긋난 부품의 윤곽과 처음 잘못된 관절은 같은 결론이 아니다.**
- **그리퍼만 다른가?** 004에서 검은 카메라 몸체의 아래 경계는 실제 y≈189–194, Sim 173이었다(같은 x=132–157 구간). 손가락 이외에도 차이가 있다. 반대로 같은 고정 손가락의 구멍→끝 세로 간격 자체가 세 자세에서 Sim 쪽이 약 10.0·11.6·15.5 px 짧다. 화면 전체를 평행 이동해도 이 **부품 내부의 차이**는 남는다. 물체의 3D 기울기·원근·실물 팁 외피·CAD 외형과 손끝 표식의 정의가 모두 영향을 줄 수 있다.
- **수평으로 뻗을수록 처지는가?** 004와 007의 모델상 수평 도달거리는 0.2 mm 차이인데 Side 손끝 세로 오차는 약 10 px 차이다. 수평거리 하나만으로 설명하기 어렵다. 관절 조합, 카메라에 대한 방향과 하중의 모멘트는 다를 수 있고 실제 중력 방향 변위는 측정되지 않았다.
- **UI 초안에서도 같은가?** Side 손끝의 래스터 Δy는 004·006·007에서 저장 초안 −15·−17·−27, fit17 −14·−14·−24다. 따라서 문제 자체는 두 결과에 공통이다. 007의 “23 px”와 “27 px”는 서로 다른 Scene 및 표식 측정 방식에 대응한다.

[실사진과 링크별 윤곽][side] · [측정 수치와 민감도][landmarks] · [원래 손끝·구멍 표식][fitresume] · [마지막 fit 원시 잔차][fitlog]

### Wrist가 말해 주는 것

실제 왼쪽 고정 손가락의 보라색 끝은 네 자세에서 y=357·356·356·356, 오른쪽 가동 손가락은 366·365·366·364였다. Native 가시 윤곽은 각각 359와 374다. 실제 사진에서 아래쪽에 이어지는 보라색 성분을 좌우로 나눠 측정했다. 테이프와 흐린 밝은 팁을 포함한 전체 손가락 길이를 측정한 것은 아니다. 채도 문턱을 48–85로 바꿨을 때도 가동 쪽 잔차가 더 컸다. y=420에서 가동 손가락 바깥 가장자리는 실제 x=453–457, Sim x=445였다. **가동 손가락에서 높이와 옆 윤곽 모두 차이가 있다.**

손목 카메라와 고정 손가락은 같은 상위 링크에 붙어 있다. 따라서 어깨나 베이스를 돌리면 두 부품이 함께 움직인다. 실제로 어깨 실험에서 Wrist 영상 속 두 손가락의 위쪽 잔차는 네 자세 모두 그대로였고, **세상에 고정된 작업지와 컵**은 크게 움직였다. 이 성질 덕분에 Wrist 안의 손가락 오차를 베이스 처짐으로만 설명할 수 없다는 결론을 얻을 수 있다. 반대로 실제 물체의 Wrist 오차는 팔 전체의 FK와 장착 카메라 양쪽에 민감하다. [Wrist 윤곽 비교][wrist]

## 무엇을 바꾸면 좋아지는가

각 실험은 독립적으로 시행했다. 형상·블록·컵·Side 카메라와 원 측정값은 보존했고, 가상 관절 오프셋은 실험 복사본의 FK에만 입력했다. 두 자세로 오프셋을 구하고 세 번째에서 확인하는 검사도 했다. 이때 빼 둔 자세는 이 **오프셋**을 정하는 데만 쓰지 않았다. 기존 fit17부터 완전히 독립적인 검증 Capture는 없다.

| 한 번에 바꾼 변수 | 세 자세를 사용한 값 | 다른 관측에 생긴 결과 |
|---|---:|---|
| Base 높이 | −6.75 mm | 손끝 오차 일부 감소. 기존 발–책상 접촉을 깨고 Wrist 작업지 모서리 오차는 002·004·006·007 순서로 5.5·10.2·12.4·8.6 px가 된다. |
| Shoulder lift | +2.315° | Side 손끝 거리오차 18.7·13.9·23.9 → 8.3·4.8·10.8 px. 004·006의 구멍 오차는 5.2·4.6 → 11.3·6.9 px로 악화. |
| Elbow flex | +1.90° | Side 손끝이 개선돼도 004 Wrist 작업지 오차가 42.8 px가 된다. |
| Wrist flex | +2.18° | 004 Wrist 작업지 오차 45.9 px. |
| Shoulder pan | −3.14° | 004 Wrist 작업지 오차 75.5 px. |
| Wrist 주점 cy | −3 px | 002·004·006의 고정 손가락 위쪽으로만 결정. 007의 고정 손가락 Δy +3 → 0, 가동 +10 → +7. 같은 변경으로 004 작업지 오차 1.9 → 4.9 px. 주점이나 마운트 오차가 단독 원인이라는 근거가 없다. |

**어깨 변경을 뺀 자세에 적용해도 손끝만 보면 좋아 보인다.** 004·006·007을 차례로 제외해 나머지 두 자세로 맞춘 각도는 +2.53°·+2.35°·+1.91°다. 제외했던 자세에서 손끝 거리 오차는 7.7·4.7·13.1 px까지 줄지만, 같은 자세의 구멍 오차는 12.5·7.0·3.6 px다. 손끝만으로 영점을 결정하면 그 문제를 발견할 수 없다.

**같은 장면을 실제 재렌더한 결과** 어깨를 바꾼 004 하우징의 아래 끝은 y=173 → 192로 좋아졌다. Side의 세 블록 가시 마스크 변화는 네 자세 모두 0픽셀이었다. 반면 Wrist 모서리 거리 오차는 3.3·1.9·2.1·6.1 → 15.0·32.1·5.2·16.0 px였다. 가까운 컵 입구의 가장 왼쪽 x 오차는 006에서 −14.2 → −32.6 px로 악화되고, 007에서 +23.0 → −6.5 px로 개선된다. 컵 폭·높이와 위치는 같은 값으로 유지했다. 이 사례에서는 전체 RGB 평균이나 한 컵의 윤곽만으로 보정 채택을 판단하면 잘못된 결론이 나온다. [실사진 위의 작업지 오차][trade] · [실제 Native 마스크 및 재투영 결과][ablation]

**가동 손가락만 움직이는 추가 실험.** 주점 −3 px를 유지하고, 실제 URDF 한도 내에서 그리퍼 오프셋 −0.4°~+6°의 10개 값을 네 Wrist 자세에 각각 적용했다. 실제 Native 세그멘테이션으로 손가락 끝 높이와 네 수평 단면의 바깥쪽 x를 측정했다. 002·004·006에서 선택한 +0.5°는 다섯 좌표의 RMS를 4.89 → 4.08 px로 줄였고, 선택에서 제외한 007에서도 5.92 → 4.07 px였다. 그러나 007의 끝 높이는 여전히 6 px 어긋났고, y=470의 바깥 경계는 1 → 6 px로 악화됐다. 원 네 자세의 그리퍼 q는 두 값뿐이며 차이가 0.086°다. 이 실험은 **어느 윤곽이 개도에 민감한가**를 보여 준다. 그리퍼 영점이나 각도당 개구폭을 정할 만큼 개도가 다양하지 않다. [40개 Wrist 마스크 실험의 수치][jaw]

### 다섯 관절을 함께 바꾸면 얼마나 맞는가

fit17의 Scene, 베이스, 카메라, 손가락 형상을 고정하고 네 자세에 공통인 `q_sim = q_measured + δ`를 추정했다. Side에서 보이는 고정 손가락 구멍의 x·y와 손끝의 최하단 y, Wrist에서 보이는 작업지 모서리의 x·y를 사용했다. 각 관측 좌표의 픽셀 잔차와 관절당 1°당 1 px 상당의 영점 편차 페널티를 제곱해 합산했다. 각도 탐색 범위는 ±6°와 모든 측정 자세의 URDF 허용 범위의 교집합이다. 가동 손가락은 이 표식들을 움직이지 않으므로 앞 절의 별도 개도 실험으로 평가했다.

전체 자료에서 얻은 가상 보정값은 어깨 좌우 +0.01°, 어깨 들기 +0.86°, 팔꿈치 +0.77°, 손목 굽힘 −1.03°, 손목 회전 −0.18°였다. 네 자세에서 이 조합으로 MuJoCo의 Side/Wrist를 다시 렌더했다.

| 픽셀 RMS | 기존 fit17 | 네 자세로 맞춤 | 한 자세씩 빼고 추정한 뒤 제외 자세에서 평가 |
|---|---:|---:|---:|
| Side 손끝 높이, 3자세 | 17.3 | 11.4 | 11.7 |
| Side 손가락 구멍의 2D 거리, 3자세 | 6.6 | 5.2 | 8.7 |
| Wrist 작업지 모서리의 2D 거리, 4자세 | 3.7 | 6.1 | 17.5 |

표는 FK와 카메라 투영으로 계산한 기하 표식의 오차다. 이미지는 같은 각도로 실제 렌더한 가시 표면의 윤곽이다. 004를 제외했을 때 팔꿈치 추정이 +0.77°에서 −0.38°로 부호까지 바뀌었다. 이 자료로는 손끝을 가깝게 만드는 조합을 찾을 수 있지만 관절별 물리 보정값을 확정하기 어렵다. 제외한 자세도 기존 fit17 Scene에는 쓰였으며 이번 각도 추정에서만 제외했다. 영점 후보를 원래 Capture, Rig, 모터 명령에 적용하지 않았다.

[실사진과 공동 보정 전후의 Native 윤곽](../../workbench_runs/diagnostics/auto005-robot-kinematics/coupled-capture-comparison.jpg) · [자세별 추정값과 가중치 민감도](../../workbench_runs/diagnostics/auto005-robot-kinematics/coupled-offsets.json) · [공동 추정 스크립트](../../workbench_runs/diagnostics/auto005-robot-kinematics/coupled_probe.py)

## 원인별 판단과 다음 관측

| 원인 후보 | 이번 판단 | 가장 적은 추가 관측으로 구분하는 방법 |
|---|---|---|
| q 순서·부호·단위 전달 오류, FK 엔진 차이 | 기록된 raw→q→이름→시뮬레이터 경로가 재현됐다. 수치적으로 이번 차이를 설명하기 어렵다. 실제 기계 관절의 독립 각도는 미측정이다. | 진단을 반복한다면 같은 q로 링크 행렬 대조를 유지한다. 물리 영점의 검증에는 외부 각도 또는 위치 표식이 필요하다. |
| RGB–q 시차 | 정지 구간에서 기록 q 변화가 0이므로 현재 증거의 주된 설명으로 약하다. | 움직이는 장면을 평가할 때만 정지·이동 구간을 분리하고 노출 시각을 독립 확인한다. |
| Side 카메라와 베이스의 상대 위치·자세 | 평면 기준점과 발의 일부는 잘 맞는다. 다른 깊이의 점과 가려진 베이스까지 독립적으로 구속하지 못한다. 영상만으로 베이스와 카메라 보정을 맞교환할 수 있다. | 고정 카메라에서 베이스의 여러 비공선 표식과 높이가 다른 고정 표식을 함께 본다. 같은 설치에서 내부 파라미터를 따로 확인한다. |
| Wrist 광학 중심·마운트 | fit17은 URDF 광학 프레임 위에 추정 translation 약 (+0.34,+7.21,+18.00) mm와 회전을 더한다. Side는 radial 한 항, Wrist는 왜곡 0으로 맞춘 추정값이다. 이 값에 FK·외형의 일부 오차가 섞였을 가능성이 있다. 주점 변경은 양쪽 손가락을 같이 이동시켰다. | 먼저 고정 손가락과 하우징에 식별되는 표식을 사용한다. 서로 다른 wrist 회전과 시야 위치에서 같은 격자/고정 표식을 보며 K·왜곡과 link→optical 변환을 분리한다. |
| 손끝 외피·가동 손가락·조립 형상 | 구멍과 끝이 다르게 어긋나고 고정·가동 손가락의 Wrist 잔차도 다르다. 흐린 가장자리, 실제 팁 덧댐과 CAD 차이가 섞여 있다. 어느 부품의 길이를 얼마 바꿀 근거는 없다. | 카메라가 고정 손가락을 보는 상태에서 닫힘·중간·열림의 실제 개구폭과 양쪽 표식 위치를 잰다. 금속 축 중심, 플라스틱 끝, 덧댄 부분의 끝을 서로 다른 표식으로 기록한다. |
| 개별 관절 영점·link origin/길이 | 서로 다른 가상 영점이 모두 Side 손끝을 개선했다. 원인 식별이 불충분하다. 수동 참조 범위 밖, 특히 roll과 gripper를 확인할 가치가 있다. | 팔꿈치·손목·고정 손가락에 반복 식별되는 표식을 두고 접은 자세와 편 자세 모두에서 같은 기준점에 대한 위치를 관찰한다. |
| 백래시·하중·유연 변형 | **미확정.** 같은 목표에 반대 방향에서 도달한 반복, 동일 형상의 하중 대조, 독립 3D 측정이 없다. 거의 같은 수평 도달거리에서도 이미지 잔차가 달랐다. | 먼저 무하중에서 같은 목표에 양방향으로 접근한 정지 Capture를 반복한다. 반복 산포보다 큰 방향성 잔차가 재현되는지 본 다음에만 동일 자세의 알려진 하중 대조를 추가한다. |

**추천하는 첫 측정**은 현재 카메라를 유지하고 고정 손가락에 표식 하나, 가동 손가락에 하나, 책상과 그보다 높은 위치에 좌표가 알려진 기준점을 두는 것이다. Side에 팔꿈치·손목·손끝이 동시에 들어오는 자세를 포함해, 접은 자세·편 자세·손목 회전 자세를 찍는다. 최소 한 자세와 한 접근 방향은 맞추는 과정에서 아예 제외한다. 표식이 알려진 두 높이에 닿은 사진은 작업지 평면 정합만으로 결정하기 어려웠던 깊이 방향을 시험할 수 있다. mm 정확도는 알려진 3D 접점과의 거리로 별도로 평가한다.

채택 기준은 (1) 같은 자세 반복에서의 표식 판독 산포 측정, (2) 제외한 자세에서 Side 링크별 오차와 Wrist 고정·가동·외부 표식 오차가 그 산포를 넘게 개선되는지 확인, (3) 이미 맞는 고정물과 접촉점의 악화 여부 대조다. 손끝 하나만 좋아지거나 다른 카메라가 체계적으로 악화될 때는 실험값으로 보관한다.

## 제품에는 어디까지 반영할 것인가

- **지금은 측정값을 유지하고 초안을 계속 만든다.** Agent는 기존 workspace 안에서 원본과 같은 q, 카메라, 오차 부호를 명시한 가설별 렌더를 비교할 수 있다. 손끝·고정부·작업물별 잔차와 시야 밖 항목을 검토 근거로 남긴다. 쓸 만한 Scene 저장과 grasp-accurate 등록을 독립적으로 취급한다. 이 실험값으로 사용자의 Rig·카메라 또는 Scene을 갱신할 근거는 부족하다.
- **영점이 확인되면** 기존 PrecisionMapper, 버전·SHA 검증, Follower 식별과 선택 Rig 바인딩을 먼저 활용한다. Capture의 raw, 기존 q와 적용 당시 프로파일을 보존하고, 재해석한 q에는 어떤 보정 버전을 썼는지 따로 기록한다. 특히 관측용 오프셋을 명령용 역변환에 자동 반영하지 않는다. [기존 프로파일](../../robot_learning_workbench/src/robot_learning_workbench/robot/calibration.py#L418) · [Rig 읽기](../../real2sim_builder/src/real2sim_builder/evidence.py#L448) · [Capture와 Rig 호환성](../../real2sim_builder/src/real2sim_builder/capture.py#L124)
- **장착·광학만 확인되면** 카메라 식별, 해상도와 crop, Rig SHA, 장착 기준 링크를 함께 고정한 K·왜곡·고정 optical transform을 같은 장비의 다른 Scene에서 재사용한다. 월드에 두는 Side 카메라와 로봇 Base는 설치가 달라질 수 있어서 Scene 또는 설치 단위에 둔다. 기존 initialize_alignment_sensors()와 camera_calibration_signature()가 재사용할 경계다. [센서 초기화](../../real2sim_builder/src/real2sim_builder/calibration/wrist.py#L45) · [카메라 식별](../../real2sim_builder/src/real2sim_builder/scene.py#L45)
- **실물 조립 치수가 확인되면** 특정 로봇·장착 상태에 대응하는 새로운 Rig 버전으로 관리한다. 모든 엔진이 같은 보정 체인을 읽고 TCP·jaw·mount·optical을 함께 재검증한다. 카메라 외관 Mesh의 이동과 촬상 광학 중심의 보정은 의미가 다르다. 학습용 개구폭·접촉까지 바뀌는 변경이라면 Visual, Collision 및 양쪽 엔진의 Physics를 각각 확인한다. 이번 Isaac import의 자동 관성은 실측 물성으로 채택할 수 없다. [Native 프로파일 등록](../../real2sim_builder/src/real2sim_builder/registration.py#L8) · [Isaac의 관절·자산 입력](../../robot_learning_workbench/src/robot_learning_workbench/engines/isaac/env_cfg.py#L127)
- **자세·하중 의존성이 입증되면** 그때 시각 재생용 오차 모델과 물리적 컴플라이언스 모델을 구분한다. 시각 보정이 필요해도 파생 관측에 버전을 붙이고 원시 시연과 기존 Dataset은 같은 의미로 다시 열 수 있게 한다. Teleop 명령의 안전범위, Mimic의 TCP/접촉 표식, DataGen의 grasp 시점, 학습·평가의 q/action 좌표계가 달라지는 변경은 각각 검증해야 한다. 이번에는 이러한 제어·학습 경로 및 실제 파지 정밀도를 시험하지 않았다.

## 실험 재현과 원본 보호

실제 RGB 8장, 각 Capture의 상태·매핑, Candidate Scene·실험본과 사용한 자산 등을 포함해 시작 시 기록한 **395개 파일의 SHA-256과 목록**을 종료 시 대조했다. 일치했다. 이 수치는 해당 입력과 자산 범위에 한한다. 본 보고서와 독립 진단 폴더에 분석 결과를 작성했다. 전체 회귀·실물 구동·Git Commit/Push는 수행하지 않았다.

진단 폴더는 Git에서 제외된 로컬 산출물이다. 아래 순서로 같은 로컬 환경에서 다시 실행할 수 있다. replay.py는 원본을 읽어 Scene 두 개의 실렌더를 각각 만들고, variants.py는 두 가지 가상 변경의 실렌더를 만든다. figures.py의 작업지·컵 수치는 알려진 3D 표식의 투영이고 그리퍼/하우징 윤곽과 블록 가시성은 실제 렌더러의 ID 버퍼에서 읽는다.

```bash
D=workbench_runs/diagnostics/auto005-robot-kinematics
bash "$D/run.sh" replay.py
bash "$D/run.sh" samples.py
bash "$D/run.sh" variants.py
bash "$D/run.sh" figures.py
bash "$D/run.sh" jaw.py
# Isaac은 자체 Kit / USD 환경에서 별도 프로세스로 실행한다.
PYTHONPATH="$PWD/real2sim_builder/src:$PWD/scene_contract/src" \
  /home/hyeonhee/miniconda3/envs/lerobot-arena/bin/python -B "$D/isaac_probe.py"
bash "$D/run.sh" replay.py verify
```

[실험 폴더와 소스][diag] · [최초 해시 목록][ledger] · [저장 초안 원본][original] · [Native RGB 및 ID 마스크][native]

[ctx]: ../../workbench_runs/scenes/scene-pickplace-colorblock/scratch/agent/auto_005/workspace/work/inputs/context.json
[draft]: ../../workbench_runs/scenes/scene-pickplace-colorblock/scratch/agent/auto_005/workspace/draft.json
[rec]: ../../workbench_runs/scenes/scene-pickplace-colorblock/scratch/agent/auto_005/reconstruction.json
[original]: ../../workbench_runs/scenes/scene-pickplace-colorblock/scratch/agent/auto_005/candidate_scene.yaml
[manifest]: ../../workbench_runs/scenes/scene-pickplace-colorblock/input/captures/session_20261119_01/capture_002/capture_manifest.yaml
[urdf]: ../../workbench_runs/scenes/scene-pickplace-colorblock/input/robot/assets/so101-with-camera/so101_with_camera.urdf
[log]: ../../workbench_runs/scenes/scene-pickplace-colorblock/scratch/agent/auto_005/workspace/work/WORKLOG.md
[fitlog]: ../../workbench_runs/scenes/scene-pickplace-colorblock/scratch/agent/auto_005/workspace/work/analysis/fit17.log
[fitresume]: ../../workbench_runs/scenes/scene-pickplace-colorblock/scratch/agent/auto_005/workspace/work/scripts/fit_resume.py
[diag]: ../../workbench_runs/diagnostics/auto005-robot-kinematics
[side]: ../../workbench_runs/diagnostics/auto005-robot-kinematics/side-links.jpg
[wrist]: ../../workbench_runs/diagnostics/auto005-robot-kinematics/wrist-links.jpg
[trade]: ../../workbench_runs/diagnostics/auto005-robot-kinematics/shoulder-wrist-tradeoff.jpg
[ablation]: ../../workbench_runs/diagnostics/auto005-robot-kinematics/render-ablation.json
[landmarks]: ../../workbench_runs/diagnostics/auto005-robot-kinematics/landmarks.json
[jaw]: ../../workbench_runs/diagnostics/auto005-robot-kinematics/jaw-probe.json
[isaac]: ../../workbench_runs/diagnostics/auto005-robot-kinematics/isaac-probe/result.json
[ilog]: ../../workbench_runs/diagnostics/auto005-robot-kinematics/isaac-probe.log
[saved]: ../../workbench_runs/diagnostics/auto005-robot-kinematics/saved/stats.json
[fitstats]: ../../workbench_runs/diagnostics/auto005-robot-kinematics/fit17/stats.json
[native]: ../../workbench_runs/diagnostics/auto005-robot-kinematics/fit17
[ledger]: ../../workbench_runs/diagnostics/auto005-robot-kinematics/before.json

## 같은 Follower의 보정값을 재사용하는 실험

10월 31일과 11월 3·9·16·17·18·19일의 Scene Prepare 및 Real/Sim 실물 기록에서 17개 Capture를 사용했다. Follower ID `my_follower_arm`, 수동 Precision 매핑 SHA와 촬영 당시 URDF SHA를 대조하고, 원시 엔코더에서 저장된 여섯 `q_measured`를 재현했다. 같은 날 연속 촬영한 11월 18일 Real/Sim 10건은 대표 1건만 썼다. 날짜가 달라도 자세가 비슷한 사진이 있어 17개가 모두 독립적인 기구학 조건을 주지는 않는다.

**먼저 11월 19일 네 자세로 구했던 각도를 고정해 검증했다.** 다른 날의 Side 사진 11장에서 고정 손끝의 세로 오차는 8.26 → 6.63 px, 구멍 중심의 2차원 오차는 11.87 → 13.33 px였다. 11월 9일 Wrist에서 002의 작업지 네 모서리로 평면의 위치를 정한 뒤, 다른 두 자세의 모서리를 FK로 예측한 오차는 16.44 → 16.94 px였다. 004로 기준 사진을 바꿔도 12.46 → 13.00 px였다. 네 자세만으로 구한 값을 실물 영점에 추가할 근거는 얻지 못했다. [날짜별 원시 좌표·잔차·입력 SHA](../../workbench_runs/diagnostics/auto005-robot-kinematics/cross-session/metrics.json)

**다음으로 7일치 자료에서 다섯 관절에 공통으로 쓸 각도 오프셋을 추정했다.** 각 관절에는 모든 사진에서 같은 오프셋을 썼고, 카메라·URDF·Scene 물체 위치를 고정했다. Side에서는 실제 고정 손가락의 끝과 구멍을, Wrist에서는 같은 세션에서 정지해 있는 작업지의 모서리를 썼다. 날짜와 지표마다 관측 수가 달라 같은 날짜에 사진이나 모서리가 많다는 이유로 추정을 지배하지 않도록 가중했다. 영점 변화는 작게 선호하고 전체 입력을 URDF 관절 범위 안에서 재생할 수 있도록 제한했다.

| 정지 영상의 평가 항목 | 관측 수 | 수동 Precision만 사용 | 촬영일을 하나씩 제외해 추정한 보정으로 그날을 예측 |
|---|---:|---:|---:|
| Side 고정 손끝 높이 | 14장 | 10.84 px | 8.93 px |
| Side 고정 손가락 구멍 중심 | 13장 | 10.88 px | 6.73 px |
| Wrist가 다른 자세로 움직인 뒤의 작업지 모서리 | 2개 날짜에서 10점 | 14.90 px | 14.60 px |

수치는 640×480 원본 픽셀의 RMS다. 마지막 열은 날짜마다 나머지 날짜로 다시 구한 모델들의 결과다. 실제 보관된 단일 프로파일은 7일 전체로 추정했다. 이 단일 프로파일 자체를 추정 이후 새로 찍은 데이터로 시험한 결과는 없다. Wrist는 각 날짜의 기준 사진 한 장으로 작업지의 위치를 잡았고, 그 사진은 해당 날짜의 Wrist 오차 집계에서 제외했다. 기존 카메라 파라미터를 잡는 데 11월 19일 자료가 쓰였으므로 날짜 분리는 관절 오프셋 추정에 대한 검증이다. [날짜별 추정값·검증 수치](../../workbench_runs/diagnostics/auto005-robot-kinematics/cross-session/multiday-fit.json)

| Sim 재생 시 측정 q에 더한 각도 | 어깨 회전 | 어깨 들기 | 팔꿈치 | 손목 굽힘 | 손목 회전 |
|---|---:|---:|---:|---:|---:|
| 7일 전체로 구한 후보 | −2.182° | +0.794° | −0.859° | +0.242° | −1.022° |

그리퍼 개폐는 측정값을 그대로 사용했다. 어깨 회전 −2.182°만 적용한 FK와 베이스 좌표계를 어깨축 주위로 같은 각도만큼 돌린 FK를 비교하면, 17개 자세의 손끝·그리퍼·광학 프레임 변환행렬 성분 차이는 최대 8×10⁻¹⁶ 미만이다. 즉 **말단 표식만으로 이 값이 어깨 영점에서 왔는지 베이스 방향에서 왔는지 구분할 수 없다.** 손목 굽힘 +0.242°는 허용한 상한에 닿았다. 여러 날을 써도 이 두 수치를 개별 관절의 실제 오차로 해석하기 어렵다. 11월 9일을 제외해 평가한 손끝 높이 RMS가 5.43 → 13.08 px로 악화된 경우도 있다. [FK 대조 및 재생 검사](../../workbench_runs/diagnostics/auto005-robot-kinematics/cross-session/preview-check.json)

Side 촬영일 간 화면 이동은 손가락과 별도로 컵·작업지 특징을 양방향으로 추적해 2D 평행이동으로 근사했다. 최대 이동은 가로 약 5.3 px, 세로 약 2.2 px였다. 10월 31일 004는 직접 대응점이 부족해 같은 날 001을 거쳤다. 카메라와 베이스 사이의 3D 변환을 독립 실측한 자료는 없다. Wrist의 평면 자세는 추정된 K와 147×151 mm 직사각형을 사용했고 가려진 모서리는 제외했다. 픽셀 위치는 원본에서 사람이 판독했다. 하드웨어 동기화가 기록되지 않은 정지 Capture이며 하중, 접근 방향, 연속 운동 시 지연을 분리하는 실험은 수행하지 않았다. Wrist의 0.30 px 차이를 보정 효과로 확정하기 어렵다.

**적용할 수 있는 범위.** 같은 Follower·엔코더 Calibration·매핑·촬영 Rig·재생 URDF를 확인하는 오프라인 프로파일을 저장했다. 재생기는 원본 `q_measured_rad`와 `q_preview_rad`를 함께 반환한다. 17개 Capture에서 이름별 값을 검사하고, 다른 Follower·다른 매핑·관절 한도 초과의 세 경우를 거부하는 것을 확인했다. 세 자세에서 기존 수동값과 7일 후보로 실제 MuJoCo Side RGB와 가시 윤곽을 각각 렌더했다. 아래 이미지 왼쪽은 실사진, 가운데와 오른쪽의 청록선은 각각의 렌더 윤곽, 노란 십자는 실사진에서 읽은 표식이다. 이 이미지에는 7일 전체로 구한 값이 적용됐다. [실사진과 MuJoCo 전후 비교](../../workbench_runs/diagnostics/auto005-robot-kinematics/cross-session/multiday-native-comparison.jpg) · [오프라인 보정 프로파일](../../workbench_runs/diagnostics/auto005-robot-kinematics/cross-session/sim-preview-profile.json)

진단 도구는 저장소 루트에서 아래처럼 재생한다. 제품 UI·실물 명령·기존 Capture에는 이 후보를 적용하지 않았다. 기존 수동 Calibration은 계속 사용한다. 입력·자산 보호 목록 합집합 473개 파일의 SHA를 대조했다. 전체 회귀와 실물 구동은 수행하지 않았다.

```bash
D=workbench_runs/diagnostics/auto005-robot-kinematics
CAP=workbench_runs/scenes/pickplace-new/input/captures/session_20261109_01/capture_003
RIG=workbench_runs/scenes/scene-pickplace-colorblock/input/robot/assets/so101-with-camera/so101_with_camera.urdf
bash "$D/run.sh" preview_offsets.py "$CAP" "$RIG"
```

실제 로봇의 보정값을 확정하는 데 가장 필요한 것은 **베이스 방향을 고정할 독립 기준과 중간 링크 측정**이다. 베이스 기준 좌표를 아는 표식과 팔꿈치·손목·고정 손가락의 표식을 함께 촬영하고, 팔을 접은 자세와 편 자세에서 동일한 알려진 3D 점에 손끝을 맞춘다. 같은 점에 양방향에서 접근해 반복하면 고정 영점과 백래시·처짐을 구별하는 근거가 된다. 추정에서 제외한 자세·접근 방향에서 링크별 잔차와 실제 손끝 거리(mm)가 함께 개선되는지 본 뒤 장비 공용 적용을 결정하는 것이 타당하다.
