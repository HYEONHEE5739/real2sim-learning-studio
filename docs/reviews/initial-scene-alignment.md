# 초기 Scene 제작과 Real/Sim 정합

2026-11-20 후속 실행은 아래 [실제 Capture 공동 정합](#실제-capture-공동-정합)을 참고한다. 이전 Rig SHA 차단 사례는 당시 기록으로 남겼다.

브랜치 `feat/simfoundry-style-reconstruction`, 기준 커밋 `56cb96d`. Auto Reconstruction은 사진과 Memo로 물체 자산과 초기 배치를 만든다. Real/Sim은 저장된 초기 Scene을 별도 Candidate로 열어 동일한 실측 관절값에서 Side/Wrist 관측을 정합한다. 이번 실제 자료에서는 초기 배치까지 확인했고, 실물 Capture와의 정합은 Rig 식별 단계에서 중단됐다.

## 변경한 경계

| 경로 | 종전 문제와 변경 내용 |
|---|---|
| `automation.py`, `reconstruction_stages.py`, `cli.py` | 사진으로 자산을 만들 수 있어도 Robot World 또는 센서 등록이 Scene 제작의 완료 조건에 들어갔다. 기본 Auto는 Stage 10에서 초기 Scene을 게시한다. 실측 크기는 고정하고 배치가 가능하면 근거와 함께 추정 Pose를 기록한다. 미배치 또는 미완성 형상이 남으면 부분 결과로 표시한다. |
| `stage_resume.py` | 실행 책임 변경으로 공통 파일 SHA가 달라졌다. 확인한 코드 버전에 한해 Stage 1–4의 기존 입력·설정·런타임 및 출력 파일 검증을 유지하며 재사용할 수 있게 했다. |
| `candidate.py`, `editing.py`, `export.py` | 정합 Candidate의 기준 Scene과 SHA를 보관한다. 저장·편집·게시 경로에서 기준과 비교하며 형상 교체, 크기 변경, 마운트 변형 또는 별도 로봇 파일을 통한 우회를 거부한다. |
| `automation.py`, `observations.py` | 초기 Scene의 Stage 10 Manifest와 파일 SHA, 선택한 Capture의 봉인된 RGB·q·Rig·Joint Mapping을 조사한다. 기존 수치 정합기를 사용하며 학습용 뷰와 최종 검증용 뷰를 구분한다. |
| `ui_reconstruction.py`, Workbench `real_sim_page.py` | Scene Prepare에서 초기 제작 상태를 표시하고 Real/Sim의 촬영 기록 창에서 초기 Candidate 및 같은 배치의 Capture들을 선택한다. |

DA3, SAM, Adaptive Primitive/Parametric/Mesh, Blender 자산 제작 및 기존 CPD 경로를 재사용한다. Native Simulation의 실행 엔진과 물리 계산은 기존 모듈이 담당한다.

### 허용하는 정합

움직일 수 있는 작업 물체와 용기의 강체 Pose, Robot Base의 강체 변환, 고정 Side 센서 및 Wrist 센서의 공유 광학 파라미터를 대상으로 한다. 기존 실측·보정값 보호는 계속 적용한다. Wrist는 정해진 로봇 링크에 결합하며 실측·보정 근거가 있는 공칭 광학 변환과 이동·회전 허용 범위를 검사한다. 카메라 본체·하우징·마운트와 Object의 Mesh·치수·Collision은 정합 대상에서 제외한다. 이미지마다 Wrist Pose를 독립적으로 맞추는 변경도 거부한다.

정합에 사용하지 않은 Capture와 검증된 관절 매핑, Side/Wrist 양쪽의 렌더·기하 비교가 필요하다. 공유 광학 모델이나 데이터가 부족하면 결과는 초안 또는 검토 상태에 머문다. 최종 독립 영상 평가 경로는 MuJoCo를 사용한다. 물리·Task 평가는 별도다.

## 실제 자료 결과

- 기존 `auto_002`의 Stage 1–4 Artifact 파일 검증과 구현 식별값 대조가 네 단계 모두 통과했다. 사용자 Candidate에서 이어서 실행한 시험은 아니다.
- 독립 Project에서 기존 Stage 2/4 데이터, 블록 관측점, Memo에서 나온 24mm 치수 및 기존 Rig를 사용했다. 빨강·초록·파랑 각각에 24×24×24mm 자산을 생성했고 Pose 단계의 scale은 모두 1이었다. 보이는 표면의 중앙값으로 배치했으므로 중심 편향과 yaw 불확실성을 결과에 기록했다. `INITIAL_SCENE_READY`는 이 세 블록을 대상으로 한 재생 결과다. 전체 테이블 Scene의 위치 정확도는 미검증이다.
- 기존 cup_1/v001 및 cup_2/v001의 Manifest와 의존 파일을 각 73개 확인했다. 컵을 신규 배치하거나 컵의 정합 오차를 측정한 시험은 아니다.
- 실제 capture_001–007 Manifest의 URDF SHA는 모두 `31da65a5…`, 초기 Scene Rig는 `e25eb2e5…`였다. 실제 선택 결과는 `NEEDS_MORE_DATA / INITIAL_ALIGNMENT_INPUT`이다. 기존 데이터에서 모델 대응을 임의로 가정하지 않았고 실제 Side/Wrist 위치 오차 감소, 광학 보정량, 독립 검증 점수는 산출되지 않았다.
- 원본 보존 대장에 포함된 742개 파일의 SHA 변경은 0개였다. 실제 로봇, 실제 Isaac, 전체 회귀는 실행하지 않았다.

검증은 초기 출판·보호, 수치 정합, Capture 선택, Reconstruction UI, Stage 재개, Adaptive Geometry 및 기존 Source 재정합 한 사례에 한정했다. **72 passed, 0 failed, 55.41초**. 중간 검사에서 Stage 1–4 재사용 회귀를 찾아 수정했고 최종 묶음에 포함했다. 주요 추가 시험은 `real2sim_builder/tests/test_initial_alignment.py`에 있다. [실제 재생 기록](../../workbench_runs/diagnostics/initial-alignment-SdwEnc/result.log) · [자산·캐시·Rig 대조](../../workbench_runs/diagnostics/initial-alignment-SdwEnc/check.log) · [집중 시험 로그](../../workbench_runs/diagnostics/initial-alignment-SdwEnc/focused.log)

## UI에서 이어가기

Scene Prepare → Auto Reconstruction에서 초기 Scene을 저장한다. 제작 기록에서 미배치 물체와 추정 Pose를 확인한다. Real/Sim → 촬영 기록 / Scene 재정합 → Initial Scene 정합에서 해당 Candidate와 같은 배치의 Capture들을 고른다. 이 장면의 실제 정합에는 초기 Scene과 동일한 Rig 및 검증된 관절 매핑으로 기록한 Side/Wrist 쌍이 필요하다. 서로 다른 자세에서 기록하고, 일부 Capture는 정합에 사용하지 않고 독립 검증용으로 남긴다. 기존 일곱 Capture와 현재 Rig 사이의 물리적 동등성은 확인되지 않았다.

## 실제 Capture 공동 정합

2026-11-20 기준 `feat/simfoundry-style-reconstruction` / `56cb96d`. 저장된 실물 Capture에서 측정 q를 적용해 **MuJoCo Native Side/Wrist 렌더를 생성하고 정합 후보를 평가했다.** Side 일부는 개선됐으나 초록 블록이 악화돼 후보를 기각했다. 최종 상태는 `ALIGNMENT_NEEDS_DATA`이며 `INITIAL_ALIGNED_SCENE`은 게시되지 않았다.

| 단계 | 진입점과 입력 | 출력과 판정 |
|---|---|---|
| 1. 초안 | Scene Prepare → Auto Reconstruction → `automation.reconstruct` → Stage 10. 휴대폰 사진 기반 Object Geometry와 초기 배치 | `RECONSTRUCTION_SCENE`. 실제 재생의 Stage 10에는 24mm 블록 3개와 로봇이 있다. 컵 두 개의 자산 파일은 확인했지만 Scene에 두 Instance와 Pose를 넣을 근거가 부족하다. |
| 2. 초기 공동 정합 | Scene Prepare → 초기 Scene 정합 → 같은 배치의 Side/Wrist 쌍 선택 → `automation.initial_alignment_source`, `refit_pairs` | 기존 Rig/URDF 비교와 봉인된 q 검증을 통과한 Capture를 공통 Sensor Pose와 Native 측정 자세로 렌더한다. 기존 `joint.fit_joint_scene`과 `hybrid.fit_scene`을 사용한다. 비교가 개선된 Candidate만 `INITIAL_ALIGNED_SCENE`으로 저장한다. |
| 3. 정밀 정합 | Real/Sim → 촬영 기록 / Scene 재정합 → 초기 정합 결과로 정밀 정합 → `precision_checkpoint`, `refit_pairs` | 채택된 초기 체크포인트를 불러와 동일 수치 정합기로 새 Capture를 비교한다. 이전 정합 및 검증 Capture의 ID와 RGB SHA 재사용을 거부한다. 실제 새 Capture를 통한 이 단계는 미검증이며 체크포인트 계승과 새 Capture 선택은 집중 테스트로 확인했다. |

`capture.py`와 `observations.py`는 봉인된 URDF와 정해진 카메라 링크만 추가된 Rig의 공통 로봇 링크를 비교하고, 실제 q를 관절 이름으로 연결한다. 원본에 기록된 라디안 값과 순서는 보존한다. `calibration/wrist.py`는 기존 렌즈·Pose 또는 초기 가상 카메라를 추정값으로 사용한다. Capture별 독립 Wrist Pose를 허용하지 않는다. `calibration/joint.py`는 광학 허용범위 근거가 없는 Wrist Pose를 고정하며, 허용범위가 있으면 누적 변위를 기준으로 후보를 제한한다. `candidate.py`와 `editing.py`는 Mesh, Collision, Scale, 물리 마운트, 실측 및 공통 프레임을 보호한다.

Real/Sim 상단의 장치 연결 및 라이브 비교 Scene 목록은 기존 등록된 Native Pose Package를 사용한다. 초기 공동 정합의 Stage 10 및 정밀 정합의 체크포인트 선택은 두 정합 대화상자를 통해 이루어진다. 채택된 초기 정합 결과가 없어 이번 실물 자료로는 해당 초안의 라이브 실행 Package나 정밀 정합 Scene을 게시하지 않았다.

### 실제 실행 범위와 결과

- 작업 위치는 기존 진단 프로젝트 `capture-replay-2`의 새 정합 Candidate다. 입력은 그곳의 `draft` Stage 10과 실제 Scene Prepare 세션의 `capture_002`, `004`, `006`이다. `007`은 최적화 입력에서 제외했다. 초기 렌더는 별도로 생성했으므로 완전히 비공개로 남겨둔 독립 검증 표본으로 계산하지 않았다. 센서별 원본 RGB SHA와 사용한 q는 선택 기록에 있다. [Capture 선택·q](../../workbench_runs/diagnostics/joint-alignment-CtDJBt/selection.json)
- 이전 불변 Package의 Side Pose와 K를 시작값으로 썼다. 세 블록 대응에서 구한 평면 좌표계 변환 잔차는 20.90mm였다. Wrist는 URDF 광학 프레임과 공유 추정 K를 사용했다. 작업판·두 컵의 윤곽과 가려진 블록은 대응에서 제외했다. 보이는 블록에만 진단용 수동 윤곽 11개를 사용했다. 검증된 CAD 모서리 대응이 없어 재투영 오차는 산출하지 않았다. [초기값 기록](../../workbench_runs/diagnostics/joint-alignment-CtDJBt/sensor-seeds.json)
- 6개 정합 뷰에서 공통 Side 카메라 Pose 6자유도를 대상으로 MuJoCo 평가 40회를 실행했다. Wrist, Robot Base, Object Pose, K, Scale은 이 시험에서 고정했다. 후보의 Side 위치 변화는 약 `[+19.93, +0.04, −0.23]`mm이며 회전 변화는 0°였다. 전체 훈련 손실은 **1.01530 → 0.87612**였고 평가 한도에서 종료돼 수렴을 확인하지 못했다. 기존 관측별·물체별 비교를 통과하지 못해 초기값을 복원했다. [실제 정합 기록](../../workbench_runs/diagnostics/joint-alignment-CtDJBt/fit-03.json)

| capture_002 Side | 실루엣 IoU 초기 → 후보 | 실루엣 중심 거리 초기 → 후보 |
|---|---:|---:|
| Red | 0.0000 → 0.0000 | 100.59 → 75.67px |
| Green | 0.0084 → 0.0000 | 56.14 → 69.56px |
| Blue | 0.2608 → 0.9035 | 33.59 → 0.29px |

중심 거리는 두 실루엣의 2D 중심 거리다. 처음부터 화면 밖에 있는 물체의 중심 거리는 `null`로 기록한다. 후보 선택에만 영상 대각선에 해당하는 벌점을 적용해 첫 렌더에 보이지 않는 물체가 이후 나타날 수 있도록 했다. `capture_002` Wrist에서 Green의 중심 거리는 양쪽 모두 `null`이었다. [실물·초기 Sim·미채택 후보 비교 이미지](../../workbench_runs/diagnostics/joint-alignment-CtDJBt/real-sim-comparison.jpg)

### 보존과 재개

- 진단에서 28개 Scene 자산 파일의 SHA와 모든 Object·프레임, 두 렌더에 사용한 측정 q가 일치했다. 작업 대상 원본 Scene, Capture, 공유 Assets, Rig, 진단 입력과 기존 Stage 10 초안의 4,730개 파일에서 내용 변경·누락·추가가 모두 0이었다. [불변성 기록](../../workbench_runs/diagnostics/joint-alignment-CtDJBt/protected-check.json) · [후보 변화량 및 보호 확인](../../workbench_runs/diagnostics/joint-alignment-CtDJBt/trial-protection.json)
- 기존 `auto_002`의 Stage 1–4는 파일 및 입력 Closure가 일치할 때 재사용한다. 수치 정합은 검증된 체크포인트를 먼저 복원하고 미완료 반복부터 시작한다. 중단으로 남은 임시 Pose를 다음 실행의 기준으로 삼던 결함을 재현하고 수정했다. 집중 테스트 119개가 통과했다. 별도로 새 Capture에 맞춰 Rig 연결 근거를 바꾸는 정밀 정합 전달 시험을 재실행해 통과했다. [재사용 확인](../../workbench_runs/diagnostics/joint-alignment-CtDJBt/source-and-stage-cache.log) · [재개 수정 전 실패](../../workbench_runs/diagnostics/joint-alignment-CtDJBt/resume-red.log) · [집중 테스트](../../workbench_runs/diagnostics/joint-alignment-CtDJBt/verified.log) · [정밀 전달](../../workbench_runs/diagnostics/joint-alignment-CtDJBt/precision-handoff.log)
- 실제 통합 결과는 기존 Stage 10의 세 블록 초안과 MuJoCo 추정 정합까지다. 실제 정밀 정합에는 블록·작업판의 검토된 다중 뷰 대응, 가림이 적고 두 축 이상의 회전이 있는 Wrist q, 별도 미사용 검증 쌍이 필요하다. Isaac, 실물 구동, 물리 검증 및 Mimic 데이터 생성은 이번 실행에서 검증하지 않았다.
