# Real2Sim Studio의 장면 제작 순서 재설계

2026-11-19 · feat/simfoundry-style-reconstruction · HEAD 56cb96d와 기존 미커밋 Stage 5 진단 변경을 포함한 작업 트리 기준.

**추천은 실측 형상과 좌표 기준을 먼저 세우고, 다중 시점에서 카메라와 물체를 배치한 뒤, 측정 q의 Side/Wrist 영상으로 검증하는 방식이다.** 상자 하나의 크기와 위치는 별개 문제다. Memo가 한 변 24mm를 확정하면 상자 자산은 즉시 만들 수 있다. 작업판 위 어디에 어떤 방향으로 놓였는지는 관측으로 풀고, 독립 검증 전에는 그 위치를 미확정으로 둔다. 이 분리가 현재 가장 가치 있는 변경이다.

## Part A. 현재 구현과 실제 근거

### UI 입력이 뜻하는 것

| 입력 | 읽기 전용 조사에서 확인한 사실 | 설계에 미치는 영향 |
|---|---|---|
| Scene Photos | 해당 프로젝트에 휴대폰 사진 5장. 세로 2160×3840 두 장, 가로 3840×2160 세 장. 조사한 파일에서 렌즈·초점거리 EXIF를 확인할 수 없었다 | 같은 장면이어도 사진별 카메라 자세가 필요하다. 같은 렌즈·줌이라는 가정은 검증해야 한다 |
| 저장/Identity | Scene Prepare가 파일 SHA, 촬영 그룹, 외부 시점 ID를 만든다. 저장 시 생성되는 그룹 이름과 사진별 ID 자체에는 물리 렌즈 또는 배치가 동일하다는 증거가 없다 | 메타데이터와 실제 영상 대응을 함께 사용한다 |
| Model Reference / Memo | 외형 참고 사진은 별도 입력 역할이다. Memo는 Codex가 구조화하고 Builder가 단위·출처·대상 ID를 검사한다 | 참고 사진에서 형상을 보완할 수 있다. 촬영 위치를 알 수 없는 참고 사진을 Scene pose 잔차에 넣으면 안 된다. 유사한 컵 두 개의 Instance ID도 유지해야 한다 |
| Side/Wrist | 실제 프로젝트의 Evidence 이미지 19개는 외부 사진 5개와 Capture 7쌍이다. 캡처에는 Side/Wrist PNG·state·Manifest가 있고 7쌍의 측정 q가 서로 다르다. 노출의 하드웨어 동기화는 확인되지 않는다 | 한 쌍은 동일 관측 그룹으로 취급한다. 호스트 시각 간격과 이동량이 큰 표본은 제외 또는 저가중 처리한다. q 개수만으로 hand-eye 해가 보장되지 않는다 |
| Rig | 선택 가능한 so101_with_camera의 gripper → mount → optical 고정 사슬. rig.yaml에서 mount는 estimated, calibration은 uncalibrated, K/distortion은 null이다. 캡처 모델 SHA 31da65…는 조립 Rig의 source_robot_sha256과 일치하고 조립 후 URDF SHA는 e25eb2…다 | 기존 URDF 형상과 관절축을 사용한다. FK·매핑의 대응 확인 후 외형 마운트를 초기값으로 사용한다. 조립 파일의 존재는 광학 보정 증거가 아니다 |

저장/소비 경계는 [Scene Prepare](../../robot_learning_workbench/src/robot_learning_workbench/scene_preparation.py), [Evidence](../../real2sim_builder/src/real2sim_builder/evidence.py), [Rig 기록](../../workbench_runs/robot_rigs/so101_with_camera/rig.yaml), [실제 입력 등록부](../../workbench_runs/scenes/scene-pickplace-colorblock/input/evidence.yaml)에서 추적할 수 있다. workbench_runs 링크는 로컬 자료다.

### 현재 Stage의 입출력과 평가

기본 경로는 UI → automation.reconstruct → Candidate의 Stage Artifact → Native Package 등록 → Workbench다. 다음은 실행 코드의 책임이다. auto_002가 각 행을 모두 실행했다는 뜻은 아니다. [조율 코드](../../real2sim_builder/src/real2sim_builder/automation.py) · [Stage 처리 함수](../../real2sim_builder/src/real2sim_builder/reconstruction_stages.py)

| Stage | 현재 주요 계약 | 설계 판단 |
|---|---|---|
| 1 prepare | 사진·영상 → frame ID/SHA, 픽셀 변환 | 보존. 원해상도와 렌즈 후보 그룹을 후속 계산에 전달 |
| 2 depth | 다중 RGB → DA3 Z/conf/K/W2C, 중첩 청크 Sim(3) | 초기 카메라·면 순서의 강한 후보. metric 검증 책임 축소 |
| 3 support | 지지면·대표 프레임, 의미 후보와 Instance Mask | 대표 뷰는 제작에 유용. 다른 뷰의 이미 계산한 Mask도 포즈에 사용 |
| 4 world | 평면 법선·원점 → support frame, metric QA | +Z 정렬과 길이 검증, Robot Base 등록을 각각 평가 |
| 5 decompose | Memo 귀속·관측 XYZ·형상 계획, 필요 시 이미지 제거·깊이 보완 | 크기가 확정된 Primitive까지 불확실한 깊이에 묶이는 결합을 해소. 원관측과 생성된 영역 분리 |
| 6 prepare_objects | 관측 Crop/RGBA 또는 생성 Infill/Upsample/RemBG | 관측 Crop 우선. 숨은 형상·재질을 만드는 작업에만 생성 비용 지불 |
| 7 meshes | 의미 분석·형상 계획 → Native 자산 또는 Codex/Blender 제작 | 검증된 자산·Primitive·Parametric 우선. 복잡한 외형만 선택 제작 |
| 8 poses | 관측점과 Mesh, CPD·선택 refinement → scale/자세 후보 | 2D 다중 뷰 목적함수를 추가. 보호 치수 고정, CPD는 깊이가 유효한 구간에서 사용 |
| 9 articulate | 신규 관절 지원 여부 | 기등록 Rig의 FK 유지. 미지원 관절 작업은 명시 차단 |
| 10 compile_scene | 자산 자세와 support, sensor/world 등록 → Candidate Scene | 공유 좌표계 계약 보존. 현재 downstream 등록이 Stage 8 점군을 요구하는 경로는 2D 기준 등록과 분리할 대상 |
| 11 simulation_ready | Visual/Collision 및 물성 출처 검증 | 시각용 자산과 Task 접촉에 필요한 자산의 합격 기준 분리 |
| 12 stabilize | 물리 probe, 안정성·침투·검토된 Pose 반영 | 독립 물리 검증. 시각 정합 결과가 움직였으면 영상 검증도 갱신 |
| 13 package_scene | 불변 Native Review Package, 등록 | 기존 원자적 게시·멱등 등록·미승인 상태 보존 |
| 14 simulator_integration | 등록 Profile, 최신 Pose 및 실제 센서 렌더 | 최종 엔진 계약 유지. 초기에 저렴한 투영 비교를 먼저 도입 |

**이미 쓸 수 있는 수학과 빠진 연결**. camera_from_correspondences는 2D/3D PnP와 미지 초점 후보를 다루며 미지 K의 단일 평면 입력에 제한이 있다. wrist_from_motion은 여러 FK와 카메라 Pose로 공통 변환과 scale을 추정하고 rank를 검사한다. fit_joint_scene은 초기 카메라와 구조화 landmark가 필요하며 mask_loss가 명시적으로 NOT_IMPLEMENTED다. fit_scene/view_loss·자산 표면 추출·엔진별 렌더·기존 holdout 처리를 활용할 수 있다. 현재 UI에 사진을 추가하면 원본 해상도 landmark·실측 보드·FK가 자동으로 이 솔버에 완전히 연결된다는 근거는 없다. [등록](../../real2sim_builder/src/real2sim_builder/calibration/registration.py) · [공동 정합](../../real2sim_builder/src/real2sim_builder/calibration/joint.py) · [기존 fitting](../../real2sim_builder/src/real2sim_builder/calibration/hybrid.py)

### auto_001과 auto_002가 실제로 증명하는 범위

auto_001은 STOPPED이고 Stage 1–5 폴더와 이전 시도 산출물이 남아 있다. auto_002는 저장된 Stage 5 NEEDS_REVIEW다. 두 Candidate의 과거 결과를 이어붙여 하나의 최종 Scene 품질로 해석할 수 없다. 앞선 독립 재생은 수정 중인 코드에서 METRIC_SCALE_UNRESOLVED를 반환했다. 최종 Native Scene의 실측 중심오차는 이 자료로 산출할 수 없다.

- **길이**. 실측 작업판 147×151mm의 바깥 코너를 수동 표시한 기존 진단에서 사진 5장에 보이는 변 17개를 대조했다. scene4의 151mm 변은 Z와 K로 역투영하면 292.8mm다. scene6 한 장에서도 네 변에 필요한 배율이 순서대로 0.543, 0.704, 0.512, 0.694다. 앞 두 변은 처리 격자 ±1px의 기존 민감도 범위에서도 겹치지 않는다. 사진별 상수 하나를 허용해도 이 차이가 남는다.
- **Mask와 깊이**. 빨강·초록·파랑 블록의 전체 Z 범위 68.9/57.6/75.0mm는 경계 1픽셀을 빼면 20.4/19.1/12.7mm다. 내부점의 최대 XYZ 축 범위는 여전히 46.3/42.9/44.7mm로 24mm 상자 대각선 41.57mm보다 크다. 경계 효과는 관측됐다. SAM 오분류, 국소 Z 편향, K 또는 왜곡의 개별 책임은 실측 픽셀 깊이 없이 확정할 수 없다.
- **격자**. 대표 뷰 원본은 2160×3840이고 계산 격자는 196×196이다. 저장 affine을 적용해 다시 표본화한 RGB 상관 0.9892, 단계 사이 Mask·Z·K 일치는 내부 데이터 연결의 증거다. 그 K가 물리 카메라의 K라는 독립 증거는 없다.
- **실제 비용**. auto_002 timing.jsonl에서 완료 Stage 2는 32.4초, Stage 3은 381.8초였다. 후자에 VLM 167.4초와 5개 뷰 segments 호출 31.5~40.8초씩이 포함된다. Stage 5 검토까지 128.7초 중 Memo VLM 78.6초였다. 자식 시간은 부모 시간에 포함된다. 여러 attempt가 있어 행 전체 합을 정상 1회 실행시간으로 사용하면 안 된다. 이 사례의 최우선 비용 절감 대상은 완료된 의미·Mask 결과 재사용이다.
- **이번 추가 계산**. 저장 anchors.json에서 코너 4개가 있는 사진만 골라 known_mm의 변 순서로 평면 직사각형을 만들었다. 저장된 processed 좌표·프레임별 K, 왜곡 0 가정으로 OpenCV solvePnPGeneric(SOLVEPNP_IPPE)의 두 해를 원래 네 점에 projectPoints로 투영했다. 점별 2D 거리의 RMS는 아래와 같다. DA3의 Z나 블록 크기는 사용하지 않았다.

| 사진 | 작은 잔차 / 다른 해 (처리 격자 px) |
|---|---:|
| scene1 | 7.382 / 12.612 |
| scene6 | 1.447 / 9.912 |
| scene7 | 1.151 / 3.468 |
| scene9 | 3.189 / 26.196 |

일부 뷰에는 깊이 없이도 시험할 초기 자세가 있다. 코너 4개를 맞추고 같은 4개로 계산한 값이므로 독립 포즈 오차가 아니다. 작은 RMS만으로 두 해의 물리적 정답이나 미터 정확도를 결정할 수 없다. scene4는 한 변만 보여 이 계산에서 제외했다. 자동 코너 검출률도 아직 측정하지 않았다. [기존 진단 및 사진](../../workbench_runs/diagnostics/auto002-scale-3wN7go/report.md) · [재계산 입력](../../workbench_runs/diagnostics/auto002-scale-3wN7go/anchors.json) · [Stage 시간 원장](../../workbench_runs/scenes/scene-pickplace-colorblock/scratch/agent/auto_002/reconstruction/simfoundry/timing.jsonl)

**사진마다 달라지는 배율**. 같은 초점거리에서 24mm 블록을 절반 거리에서 찍으면 정면 폭은 대략 두 배의 픽셀을 차지한다. 투영에서 폭은 대략 fx·24mm/Z다. 이 효과는 사진별 자세와 점별 깊이로 표현한다. 물리 Scene에서는 모든 사진에 1m의 의미가 같아야 한다. 리사이즈·회전·크롭은 사진별 픽셀 변환이고 줌·렌즈 교체는 K가 바뀌는 조건이다. DA3 다중 뷰는 뷰별 카메라·깊이를 다루고 현재 구현은 청크 사이에 중첩 카메라로 Sim(3)을 추정한다. 이는 각 이미지에 독립적인 사후 물리 배율을 맞추는 동작과 다르다. [DA3 공식 구현](https://github.com/ByteDance-Seed/Depth-Anything-3) · [OpenCV 투영 모델](https://docs.opencv.org/4.x/d9/d0c/group__calib3d.html)

## Part B. 세 대안의 선택 비용

A는 현재 RGB → DA3 → SAM → 점군 → Mesh/CPD 경로에 독립 metric·다중 뷰 QA를 삽입한다. B는 Memo → 라이브러리/Blender → 빠른 초안 → 렌더 비교를 반복한다. C는 실측·영상 대응 → 카메라/좌표계 → 제약된 형상과 Pose → FK 기반 센서 등록 → 공동 검증 순이다. 아래 평가는 설계 판단이며 세 방법을 같은 장비에서 실행한 벤치마크는 없다.

| 비교 항목 | A. 깊이 우선 | B. 초안 렌더 우선 | C. 다중 뷰·실측 우선 |
|---|---|---|---|
| 자동화 | 현 입력 경로 대부분 사용 | 자산 식별과 초기 배치가 명확하면 단순 | 대응 검출과 렌즈·배치 판별 자동화가 관건 |
| Geometry | 자유 형상 표면 후보 풍부. 가림·국소 깊이 취약 | 표준 부품·기본형에 유리. 보이지 않는 내부는 불명 | 실측 기본형과 관측된 자유곡면을 별도 취급 |
| Object pose | 깊이 편향이 병진·scale에 전파 | 초기값 근처에서는 실루엣 개선 가능. 카메라 오차와 상쇄 위험 | 앵커를 먼저 고정하고 여러 시점의 윤곽·모서리로 제약 |
| Camera | DA3/후단 등록에 의존 | 비슷하게 보이는 오답 위험 | 사진별 Pose, 센서별 K, 공유 Side/Mount, 측정 q를 명시 |
| Metric | 공통 배율이 독립 검증될 때 유효 | 자산 크기는 고정 가능. 배치에는 독립 앵커 필요 | 실측 기준을 투영식에 직접 사용. 기준 없으면 상대계만 산출 |
| 시간 | 점군·의미 호출이 초기에 집중 | 초안은 빠를 가능성, 반복 Blender·렌더는 고가 | CPU 매칭·최적화 우선, 비정형 물체에만 GPU. 처리시간 미측정 |
| GPU 8GB | DA3/SAM/생성 모델 순차 실행 필요 | 단순 Mesh·MuJoCo로 시작 가능 | CPU 투영·최적화 가능, DA3/SAM 선택 실행. Isaac 별도 프로세스 |
| 구현 난도 | 낮음~중간 | 중간. 자동 초기값과 평가함수 필요 | 가장 높음. 대응·대칭·퇴화·holdout을 함께 처리 |
| 일반화 | 기하 앵커가 부족해도 상대 복원 가능 | 자산에 없는 비정형 형상 불리 | 기준 물체를 교체 가능. 무텍스처·동일 반복물·평면뿐인 장면 취약 |
| 실패 대응 | 잘못된 점군은 검토로 중단 | 오차의 원인을 국소화하기 어려움 | 식별 가능한 변수만 게시, 모호한 해와 추가 관측을 명시 |
| Native | 현 Stage 10–14 재사용 | 유효한 초안 이후 같은 exporter | 최종 Scene을 현 Native 계약으로 전달. 중간 수치 솔버는 엔진 독립 |

**auto_002라면** A는 경계 이상점을 분리하지만 작업판 두 축이 동시에 맞지 않아 metric Pose가 계속 보류된다. B는 24mm 블록 3개와 Rig를 즉시 준비할 수 있지만 Side 한 장에서 일치하는 가짜 배치가 가능하다. C는 작업판 코너와 원본 RGB로 사진 카메라를 초기화하고, 알려진 상자의 여러 뷰 투영을 맞춰 깊이 없이 배치를 시험할 수 있다. 원본 코너 사례가 있어 C를 시험할 이유는 충분하다. C가 최종적으로 통과했다는 실험 결과는 없다.

**도구 선택**. 희소 특징 매칭과 bundle adjustment는 사진 사이 관측과 카메라를 연결한다. 휴대폰·USB 센서의 intrinsics 공유는 같은 광학 조건일 때만 유효하다. COLMAP의 CPU 특징 매칭을 나중에 독립 비교군으로 둘 수 있으나 이번에 제거된 COLMAP/MASt3R 실행기를 복구할 필요는 없다. MASt3R 같은 learned matching은 무늬가 적거나 겹침이 작은 구간의 후보를 늘리는 선택지이며 설치·가중치·VRAM과 별도 검증이 든다. known mesh와 RGB-D가 있는 경우 FoundationPose도 초기화 후보지만 같은 편향 Z를 입력하면 독립 metric 기준이 생기지 않는다. 단순 상자는 꼭짓점·선분과 실루엣 거리로 미분 가능 렌더러 없이 최적화할 수 있다. 복잡한 곡면에서만 추가 런타임과 gradient 이득을 비교한다. [COLMAP 공식 FAQ](https://colmap.github.io/faq.html) · [MASt3R 원저자 구현](https://github.com/naver/mast3r) · [FoundationPose 원저자 구현](https://github.com/NVlabs/FoundationPose)

## Part C. 추천하는 처리 순서

**C를 기본으로 채택하고 B의 빠른 형상 제작과 초기 렌더 비교를 사용한다.** 장면의 기준이 되는 실측 물체가 작업판일 필요는 없다. 같은 배치에서 크기·대응이 확인된 고정 구조물, 등록 Rig의 보이는 치수·특징도 조건에 맞으면 사용할 수 있다. 사진·Memo·Capture를 입력하고 한 번 실행하는 UX를 유지한다.

| 순서 | 입력 → 알고리즘 → 출력/다음 소비자 | 추정 / 고정 | 검증과 실패 시 동작 |
|---|---|---|---|
| 1 관측 정리 | 사진·Memo·Rig·Capture → 구조화 ID, 이미지 변환, 렌즈·배치 후보, q와 시각, fit/held-out 그룹 → 관측 목록 | 추정은 ID 대응·배치 후보. SHA, 원본, q, 측정 단위 고정 | 같은 물체가 이동하면 해당 Pose를 배치별 분리. 같은 사진 파생본·같은 q 근접 연속샷은 그룹 전체를 한쪽에 배정 |
| 2 형상 초안 | Memo와 라이브러리·참고 이미지 → Task에 맞는 기본형/자산 선택 → 실제 크기와 불확실성을 가진 초안 | 명시 측정 축·로봇 URDF 고정. 미측정 축만 후보 | 24mm 블록은 Box, 컵은 입구·안벽·바닥이 열린 compound collision 후보, 로봇·카메라 외형은 Rig 재사용. 컵 높이만으로 벽 두께·용량 확정 금지. 불명 형상은 새 버전 후보 |
| 3 사진 카메라·기준계 | 원 RGB에서 직선·코너·교차 뷰 특징 자동 검출. Memo의 길이·SAM의 영역·DA3 초기 K/E로 후보 제한. RANSAC, 평면 PnP 다중해, 비평면 트랙 삼각측량, robust BA → 사진별 Pose와 metric support | 원점·축·단위 한 번 고정. 렌즈 그룹별 초점, 사진별 R,t부터 추정. 주점/왜곡은 충분한 관측에서만 해제 | 깊이 양수, 양 축, 대칭 순열, 시차, 시야 전체 잔차와 held-out 확인. 순수 회전·정면 평면·좁은 범위에서 K/깊이 혼동 시 상대계나 미확정으로 보존 |
| 4 물체 배치 | 원본 RGB의 다중 뷰 선·Mask·ID에 자산 꼭짓점·외곽 투영 → Pose 후보/가림 순서 | 지지판에 닿는 상자는 우선 x,y,yaw, 바닥 접촉·크기 고정. 기울기·높이는 증거가 있을 때만 해제 | 블록 회전은 무늬/면 식별 없으면 대칭 동치. 컵은 타원 림과 여러 뷰, 손잡이 유무로 yaw 구분. Mask 오염은 robust 경계 손실로 제한. 복잡한 물체만 DA3/CPD/선택 Blender로 보강 |
| 5 Base·센서 초기화 | 고정 기준점과 Side/Wrist의 2D 관측 → PnP, URDF의 관절·그리퍼 특징 및 여러 q FK → 공통 Base/Side/Mount | Side 위치 하나, mount 하나, 센서별 K. 측정 q·축·오프셋 계약 고정 | 설치/렌즈가 바뀐 세션을 분리. 로봇 광학 프레임과 엔진 축 변환을 한 번 적용. Jacobian rank·조건수·재표본 안정성 검사. 실패한 파라미터는 추정값으로 표시 |
| 6 공동 개선 | 카메라·물체 초안 → CPU 투영과 유효한 Native Pose 초안의 ID 렌더 → robust 비선형 최적화 → 최선 Candidate | 고정 Rig/치수 유지. 카메라, Pose를 순차 해제한 뒤 제한적 공동 개선. RGB 재질은 마지막 | 독립 뷰·독립 q에서 Side와 Wrist를 각각 평가. 악화하면 최선 반복 복구. 광택·노출 차이는 재질 단계에서 처리 |
| 7 물리와 게시 | 검증된 시각 Scene → collision, 질량·마찰 근거, 안정화, Native Package·등록 → Workbench | IK로 입력 q를 바꾸지 않는다. 추정 물성 범위와 provenance 유지 | Pose와 Physics에 각자 검증 상태. 컵 입구 통과·물체 지지·충돌·관통·그립/미끄럼 검사. 실물 접촉 증거가 없으면 transfer는 미검증 |

### 카메라·로봇·물체가 서로의 오류를 흡수하지 않게 하는 조건

T_A_B를 B의 점을 A로 옮기는 변환이라 하면, 각 Capture i에서 **T_world_wrist(i) = T_world_base · FK_base_link(q_i) · T_link_optical**이다. Side에는 모든 i에 하나의 T_world_side를 쓴다. 같은 고정 작업판 점을 각 카메라 좌표로 역변환해 K와 왜곡으로 투영한다. 움직이는 그리퍼 점에는 같은 FK를 적용한다. Rig가 이미 optical까지 정의하면 기존 T_link_optical에 하나의 잔차 변환만 합성한다. CAD 고정 조인트와 별도 보정에서 같은 거리를 두 번 더하지 않는다.

1. 휴대폰 사진의 원본 픽셀 좌표에서 정지 기준물의 위치·크기·방향을 확정한다. 작업판의 거의 정사각형인 치수만으로 X/Y·부호가 모호하면 고정된 비대칭 표지나 배경 특징에 대한 여러 대응을 유지한다. 사진 회전·크롭·렌즈 모드의 변환은 명시적으로 추적한다. 같은 모드의 정규화 센서 좌표에서만 K를 공유한다. 미지 렌즈를 사진마다 임의 K와 scale까지 모두 자유화하면 퇴화하기 쉽다.
2. 고정점으로 Side를 먼저 등록한다. Side에서 여러 q의 링크 랜드마크를 관찰해 Base를 제약한다. Wrist에서도 기준물이 보이면 q별 카메라 자세를 구하고 서로 다른 자세의 상대운동으로 공통 mount를 초기화한다. 그 뒤 Base·mount를 함께 개선한다. 이미 미터 기준이 서면 추가 scale 자유도는 1로 고정한다. 기존 wrist_from_motion의 scale 추정을 그대로 통과 기준으로 쓰지 않는다.
3. 고정 Side 영상에 로봇만 보이면 대개 Side와 Base의 상대변환만 구할 수 있다. Wrist 자세들이 같은 축 회전에 몰리면 mount의 일부 병진·회전이 잘 구분되지 않는다. 여러 q에서 같은 고정 특징이 보여야 하며 회전축 다양성·병진 시차를 확인한다. 시간차와 q 오프셋 오류도 mount 보정으로 흡수하지 않는다. 기존 자료가 부족할 때만 필요한 축으로 자세가 달라지고 고정 특징이 보이는 추가 Capture, 또는 같은 광학 모드로 기준물과 비평면 특징이 동시에 보이는 사진을 요청한다. 수동 K 입력은 기본 절차에서 제외한다.
4. 물체만 이동한 Capture는 같은 센서 설치를 검증하는 데 쓸 수 있지만 해당 물체의 옛 위치를 정답으로 쓰면 안 된다. 모호한 동일 컵은 ID 후보를 두고, 관측이 없는 숨은 형상에는 불확실성을 유지한다. 물체 Pose 검증에 쓸 블록을 사진 카메라·배율 검증의 유일한 기준으로 쓰지 않는다.

### Real/Sim 정합과 최종 합격의 의미

초기에는 기준점 재투영·그리퍼 특징의 px 오차, 외곽 양방향 거리와 가림 순서를 쓴다. 그다음 Instance별 IoU, 그리퍼 대비 물체의 영상 위치, 여러 뷰의 지지·접촉 제약을 추가한다. 면적이 큰 책상이 모든 오차를 지배하지 않도록 센서·물체별로 정규화하고, Wrist 우선순위를 주되 Side·실측·FK 악화는 별도 거부 조건으로 둔다. 마지막에 노출을 고려한 RGB 잔차를 참조한다. 센서 실측 깊이가 없는 곳에서는 DA3 깊이와 렌더 깊이의 차이를 독립 거리오차로 쓰지 않는다.

반복은 대칭·평면 반사 후보를 여러 초기값에서 시험한 뒤 예산과 수렴 조건으로 끝낸다. 최적화에 쓰는 그룹, 후보 선택용 그룹, 최종 평가 그룹을 분리한다. 7쌍으로 충분히 분리하기 어려우면 q 그룹 단위 교차검증을 탐색 결과로 표시하고 최종 독립 확인을 유보한다. 미사용 휴대폰 사진의 카메라를 추정해야 한다면 평가할 물체를 제외한 기준점만으로 그 자세를 정한다. 최종 평가 결과로 재튜닝하면 새 holdout이 필요하다.

Dashboard에는 Side/Wrist 각각 원해상도 중앙값·상위 분위수 px 오차, 물체별 IoU/윤곽 거리, 독립 길이 mm 오차, 다른 q에서의 변환 일관성, 가시 관측 수를 기록한다. 실제 6DoF 참값이 없으면 3D 중심·회전의 참오차는 UNKNOWN이다. 반복 적합의 분산은 불확실성 추정으로 표시한다. 허용치는 Task의 그리퍼 여유·컵 입구 간극과 관측의 반복 주석/센서 오차에서 먼저 정하고, 결과를 본 뒤 넓히지 않는다.

MuJoCo는 CPU 수치 기하 이후 첫 Native Pose·충돌 검사를 맡기기 적합하다. Isaac은 선택 엔진에서 카메라 투영·가림·PhysX 접촉이 유지되는지 별도로 확인한다. 초기 CPU 투영 그림은 미승인 진단 산출물로 저장한다. Native Profile이 유효해야 실제 엔진 렌더를 요청한다. Physics 모드가 준비된 Package의 Source에서 Task ID·전체 동적 물체·정적 환경·초기 상태를 기록해 Annotation → Mimic/DataGen → LeRobot Dataset → 학습/Sim Eval로 전달한다. 엔진·Rig/자산·보정·Task·Dataset 버전을 고정한다. 정적 영상 일치만으로 질량·마찰·집기 성공이나 실물 정책 제어 권한이 생기지 않는다. [Export](../../real2sim_builder/src/real2sim_builder/export.py) · [Workbench Recipe](../../robot_learning_workbench/src/robot_learning_workbench/recipe.py)

## Part D. 구현 순서와 결정 기준

| 우선순위 | 기존 소유 모듈과 최소 변경 | 단계별 검증 |
|---|---|---|
| P0. 원본 픽셀/관측 | scene_preparation, observations, Stage 1/3의 frame·affine·ID 재사용. 원본 격자 코너/선·가림·신뢰도·광학 그룹·split을 기록하는 작은 관측 추출 함수 추가 | 회전·크롭 왕복, 혼합 렌즈, 숨은 코너, 컵 ID 교환, Layout 변경·holdout 누출을 독립 fixture로 검증 |
| P1. metric 카메라와 기본형 | calibration/registration·joint에 평면 다중해/비평면 트랙 초기화와 단계적 BA 추가. adaptive_geometry와 Stage 5/7은 형상 제작 가능 여부와 위치 검증을 별도 판정 | 양 축과 미사용 뷰의 길이·재투영, 앵커 없는 경우와 평면 퇴화 차단, 동일 24mm 자산의 여러 Pose 후보 |
| P2. 다중 뷰 Pose·광학 등록 | Stage 8/10, joint·hybrid의 표면/렌더 기능에 가시 윤곽 잔차 연결. 동일 Mount와 Base를 q 전체에 공유. 이전 미터 점군만 받던 등록 분기 단순화 | q 그룹 제외 예측, 잘못된 joint mapping·변환 역방향·광학변환 중복 검출, Side/Wrist 별도 점수 |
| P3. 비정형 형상·물리·게시 | Stage 5/6의 FLUX/PDA/RemBG, Stage 7 모델링, Stage 8 CPD는 품질 근거가 필요한 대상에만 호출. 기존 9–14 및 scene_contract의 Native Profile, Workbench 소비 경계 유지 | 미지원 관절·닫힌 컵 collision·미상 물성 처리, 패키지 등록/재개와 Source→DataGen의 작업 구성 검증, 엔진별 독립 판정 |

**유지할 것과 줄일 것**. 1–14 번호와 Candidate를 당분간 실행·재개 경계로 유지한다. 3–5에 분산된 의미 분석은 이미지·질문·Memo·모델·스키마·입력 SHA가 동일한 결과를 재사용한다. 비용이 큰 다중 뷰 Mask는 먼저 유효 시점을 고르고 부족할 때 추가한다. 정밀 기하 계산이 필요할 때는 저해상도 Mask를 원본 격자로 확대만 하지 말고 원본 관측의 선/코너로 보강한다. 식별된 상자의 생성 이미지·재추정 깊이·CPD 필수 의존을 순차 제거한다. 자유 형상과 실제 가림 복원의 지원 분기는 비교 실험 전 보존한다. 전역 Manager나 새 Scene 형식 도입은 필요하지 않다.

**재개·버전·화면**. 관측 키에는 원본 SHA/픽셀 변환/ID·배치, 모델링 키에는 치수/참조/Task collision 조건, 정합 키에는 관측·split·Rig/매핑/K·제약·솔버 버전을 반영한다. Phase 결과는 임시 디렉터리에서 게시하고 완료 Manifest와 입력·출력 SHA가 일치할 때만 재사용한다. Stage 5 안에서 멈춘 경우에도 완료된 관측/의미 Worker를 재사용한다. Pose 변경만으로 자산을 재제작하지 않고, 자산 형상 변경은 새 버전으로 남긴다. 기존 Package·Candidate는 소급 인증하지 않는다. Dashboard에는 각 물체의 ‘형상 준비 / 배치 추정 / 독립 검증’, 센서별 holdout 원본과 렌더 Overlay, 가장 큰 잔차 위치, 사용/제외 근거와 다음에 필요한 사진 한 종류를 보여준다. [재개 코드](../../real2sim_builder/src/real2sim_builder/stage_resume.py) · [기존 Dashboard](../../real2sim_builder/src/real2sim_builder/evidence_dashboard.py)

### 가장 먼저 판별할 세 가설

1. **기존 사진으로 작업판과 사진 카메라를 자동 등록할 수 있는가.** 기존 수동 17변은 평가용으로 격리한다. 원본에서 자동 코너·고정 비평면 트랙을 추출하고 DA3 K 고정, 공유 초점 추정, 조건부 렌즈 그룹을 같은 split으로 비교한다. 미사용 변과 기준점의 원본 px·mm 잔차, 방향별 편향, 검출 실패율과 해의 민감도를 보고한다. planar 네 점 자기 재투영만 작거나 독립 길이 기준이 없으면 해당 범위는 미판정이다.
2. **블록 세 개의 배치를 DA3 절대 깊이 없이 복원할 수 있는가.** 동일 관측·동일 카메라에서 기존 Z/점군 방식과 24mm Box의 다중 뷰 접촉·윤곽 방식 비교. 사진 하나씩 제외해 그 사진의 가시 모서리·실루엣·블록 사이 거리의 독립 근거를 평가한다. 정사각 대칭 회전은 동치 처리한다. 한 뷰 개선으로 다른 뷰가 악화되거나 기준 카메라가 불안정하면 채택을 보류한다.
3. **7쌍과 기존 Rig로 Base·Side·Wrist mount를 구분할 수 있는가.** 저장 q와 원본 사진만 오프라인 재생한다. 작업판·로봇 특징을 구분해 공통 Base/Side/Mount를 적합하고 별도 q에서 gripper와 물체를 동시에 예측한다. Rig 초기값 그대로의 예측과 비교해 센서별 잔차·최악 q·조건수·초기값 변화에 따른 변환 분산·시간차를 보고한다. 자세마다 mount를 새로 맞춰야 하거나 동등한 해가 여럿이면 식별 실패다. 어느 방향의 움직임/시야가 부족했는지 그때 특정한다.

**결정 시점**. 1이 실패하면 카메라와 앵커 관측을 먼저 보완한다. 1·2가 통과하면 measured primitive 경로를 먼저 전환할 근거가 생긴다. 3까지 통과해야 관측된 설치와 q 범위에 대해 Real/Sim 센서 정합을 주장할 수 있다. Native Physics 및 Task는 이후 별도 합격 항목이다. 이번 조사에서 새로 실행한 계산은 저장된 네 사진 코너의 CPU 평면 자세 진단이다. 추천 방식의 전체 속도·최종 독립 정확도·물리 및 정책 전이는 미측정이다.
