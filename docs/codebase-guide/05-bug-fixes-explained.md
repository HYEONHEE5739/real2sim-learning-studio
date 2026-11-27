# 05. 현재 구현 상태, 알려진 문제와 우선순위

2026-11-21 후속 실행에서는 격리된 실제 입력으로 온라인 분석·Blender 제작·비교·Package 등록·Qt 재열기를 완료했다. 새 정밀 정합 후보는 다른 Capture의 오차가 늘어 채택하지 않았다. 합성 Isaac 접촉과 사용자 Rig의 실행 차단은 각각 기록했다. [최신 온라인 제작·정합·물리 검증](../../real2sim_builder/AUTO_SCENE_FITTING.md#2026-11-21-실제-온라인-제작정합물리-검증)

아래 내용은 2026-11-20 전환 시점의 소스와 실행 기록이다. Git으로 관리하지 않는 로컬 증거 링크는 다른 컴퓨터에서 열리지 않을 수 있다. [Agent 전환 실행 기록](../../workbench_runs/diagnostics/agent-real2sim-trv4WN/)

## 실제로 확인된 범위

| 상태 | 기능과 근거 |
|---|---|
| **구현 및 실제 동작 검증 완료** | 저장된 Agent Scene과 정밀 정합 자료를 실제 Qt에서 다시 열었다. 검증은 오프스크린 UI에서 실행했고 새 Codex 요청 없이 저장된 Scene과 등록된 MuJoCo Pose 엔진을 확인했다. 보관된 실물 Capture 002의 q로 실제 Workbench MuJoCo Pose를 렌더했다. 적용 Joint 오차는 6축 모두 0 rad, 물리 Step은 0이었다. [Qt 기록](../../workbench_runs/diagnostics/agent-real2sim-trv4WN/actual-ui-reopen.json) · [MuJoCo 기록](../../workbench_runs/diagnostics/agent-real2sim-trv4WN/retirement-native/result.json) |
| **구현 및 실제 동작 검증 완료** | Asset 버전을 등록하고 읽는 경로에서 실제 Blender와 OpenUSD를 사용했다. 테스트의 Agent 응답은 대역이고 Blender 산출물은 실제 파일이다. 같은 집중 검증에 합성 MuJoCo의 Joint 적용·중력·접촉과 Native 파일 파싱을 포함했다. 최종 지정 시험 47개가 통과했다. [저장된 집중 테스트](../../workbench_runs/diagnostics/agent-real2sim-trv4WN/retirement-verified.xml) |
| **구현됐지만 일부 검증만 완료** | 이전 온라인 Codex 호출에서 실제 Scene 사진·Memo의 분석, 모델 제작용 응답, Scene 배치 응답을 받았다. 실제 Blender 출력과 등록을 거쳐 기본 장면을 만들었으나 `REVIEW_BUDGET_EXHAUSTED`로 종료했다. 실제 정밀 검토 응답도 한 건 보관돼 있다. 후속 수치 계산은 그 응답을 같은 출발점에 재사용한 실행이다. 최종 전환 코드로 사용자가 처음부터 새 Scene을 만드는 온라인 일괄 실행은 확인되지 않았다. [온라인 모델링 상태](../../workbench_runs/diagnostics/agent-real2sim-trv4WN/scenes/scene-pickplace-colorblock/scratch/agent/agent_001/modeling/codex/request_005/status.json) · [장면 결과](../../workbench_runs/diagnostics/agent-real2sim-trv4WN/result.json) · [정밀 비교](../../workbench_runs/diagnostics/agent-real2sim-trv4WN/precision-scores.json) |
| **구현됐지만 일부 검증만 완료** | 실제 Capture에는 장치 출처와 Follower 피드백이 남아 있고 여러 자세를 재생했다. Qt Capture→정밀 정합 진입은 대역 및 저장 사례에서 확인했다. 최종 코드로 새 하드웨어 Capture, 독립적인 Hand-Eye 검증 및 실제 물체 집기를 한 번에 실행한 증거는 없다. [저장 Scene과 비교 대상](../../workbench_runs/diagnostics/agent-real2sim-trv4WN/actual-ui-reopen.json) · [실물 자세 재생](../../workbench_runs/diagnostics/agent-real2sim-trv4WN/retirement-native/result.json) |
| **코드만 있고 이 장면의 실제 실행 미확인** | Isaac Camera와 Articulation 구성이 있고 USD 파싱을 검사했다. 시험에는 초기화 계약과 대역 Launcher 검사가 포함된다. 이 Agent Scene에서 Kit/PhysX를 시작해 카메라 영상을 만들거나 물리 Step을 실행했다는 증거는 없다. Workspace Pipeline의 기능도 구현돼 있으나 이 장면에서 Source→학습→실물 평가까지 완주했다는 기록은 없다. [Isaac 런타임 구성](../../robot_learning_workbench/src/robot_learning_workbench/engines/isaac/env_cfg.py#L235) · [저장 시험](../../workbench_runs/diagnostics/agent-real2sim-trv4WN/retirement-verified.xml) |
| **미구현** | 기본 Agent 루프의 자동 Object별 실루엣·가림 점수와 독립 측정 기반의 자동 물리 승인. 관측 전용 Real Eval의 정책 출력은 기록되며 실제 로봇 팔로 보내는 정책 폐루프는 지원하지 않는다. [기본 장면 비교](../../real2sim_builder/src/real2sim_builder/validation.py#L475) · [관측 전용 Real Eval](../../robot_learning_workbench/src/robot_learning_workbench/robot/live.py#L55) |
| **알려진 문제 또는 실패** | 같은 Scene 수정도 Builder와 Workbench에서 Side 점수의 방향이 달랐다. 기록된 사용자 패키지에는 MuJoCo Physics에 필요한 `wrist_camera_mount_link`의 관성값과 Isaac의 `robot.bindings.isaac.asset_path`가 부족했다. 예전에 저장된 요청 실패에는 치수 인용·Blender 작업 계약·긴 명령 인자 문제가 포함된다. 완료된 요청도 따로 존재하고 현 소스의 모델링·stdin 경로는 관련 집중 시험을 통과했다. [렌더 차이 분석](../../workbench_runs/diagnostics/agent-real2sim-trv4WN/render-profile-comparison.json) · [Native 준비 판정 기록](../../workbench_runs/diagnostics/agent-real2sim-trv4WN/precision-multiview-result.json) · [저장 시험](../../workbench_runs/diagnostics/agent-real2sim-trv4WN/retirement-verified.xml) |

## 저장된 장면에서 겪은 품질 문제

`scene-pickplace-colorblock`의 격리된 실행에서 블록 3개, 컵 2개, 작업판, 책상, 폼롤러, 옆 벽을 배치했다. 컵 외관 방향·일부 환경 배치·원근과 렌즈 파라미터는 추정이었다. 케이블·삼각대·뒤쪽 전자기기 등은 배치하지 않았다. `REVIEW_BUDGET_EXHAUSTED`와 `needs`가 남아 있으므로 최종 장면의 완성도는 제작 기록에서 해당 화면을 열어 평가해야 한다. [장면 결과와 미해결 기록](../../workbench_runs/diagnostics/agent-real2sim-trv4WN/result.json) · [초기 Real/Sim](../../workbench_runs/diagnostics/agent-real2sim-trv4WN/initial-real-sim.jpg) · [정밀 정합 후 비교](../../workbench_runs/diagnostics/agent-real2sim-trv4WN/precision-real-sim.jpg)

다음은 정규화된 RGB MAE다. 값이 낮아질수록 같은 렌더 경로 안에서 영상 차이가 줄었다. 측정 단위는 mm가 아니다.

| 관측 | Builder 이전 → 이후 | Workbench 이전 → 이후 |
|---|---:|---:|
| Capture 007 Side, 정합에 사용 | 0.17265 → 0.16914 | 이 기록에 비교 없음 |
| Capture 007 Wrist, 정합에 사용 | 0.22194 → 0.22194 | 이 기록에 비교 없음 |
| Capture 002 Side, 기존 제작에 사용된 자세 | 0.18630 → 0.18332 | 0.18993 → 0.19067 |
| Capture 004 Side, 기존 제작에 사용된 자세 | 0.20458 → 0.20081 | 0.21627 → 0.21758 |
| Capture 006 Side, 기존 제작에 사용된 자세 | 0.17147 → 0.16888 | 0.19660 → 0.19837 |

002·004·006의 Wrist는 각 렌더 경로의 전후 값이 같았다. 기록은 아래 세 비교에 있다. [Builder 정합용](../../workbench_runs/diagnostics/agent-real2sim-trv4WN/precision-scores.json) · [Builder 기존 관측 비교](../../workbench_runs/diagnostics/agent-real2sim-trv4WN/precision-multiview-scores.json) · [Workbench 기존 관측 비교](../../workbench_runs/diagnostics/agent-real2sim-trv4WN/precision-earlier-poses.json)

두 렌더 경로의 비교 대상 초기 카메라 위치 차이는 최대 약 4.4×10⁻¹³ m였다. Builder는 Scene 조명과 linear RGB→sRGB 변환을 쓰고 Workbench는 기본 헤드라이트·방향광과 엔진 RGB를 사용했다. 조명과 색 변환을 맞춘 격리 비교에서 세 Side 중 두 자세가 개선되고 한 자세는 여전히 악화했다. 영상 오차에는 렌더 설정이 영향을 주며 남은 오차의 정확한 원인과 실제 물체 정합 수준은 확인되지 않았다. [카메라와 렌더 경로 대조](../../workbench_runs/diagnostics/agent-real2sim-trv4WN/render-profile-comparison.json) · [조명 통제 비교](../../workbench_runs/diagnostics/agent-real2sim-trv4WN/lighting-controlled.json)

## 남은 작업의 우선순위

| 순서 | 확인할 항목 | 완료를 판단할 증거 |
|---|---|---|
| 1 | 온라인 Agent부터 저장·재열기까지 현재 코드로 검증하고 Scene 누락을 줄인다 | 새 실제 입력에서 분석·모델·배치·비교·등록을 이어 실행한다. 필요한 Object와 자산 버전이 연결되고, 필수 물체 누락과 가려진 형상은 명시한다. 저장 결과를 UI에서 다시 열고 출처를 확인한다. |
| 2 | Builder와 사용자 Real/Sim의 비교 기준을 일치시키고 Side/Wrist 보정을 독립 검증한다 | 같은 Scene·q·K·픽셀 격자에서 Renderer 영상 차이를 측정한다. 다양한 q와 거리의 미사용 실제 Capture에서 각 센서의 그리퍼와 물체 위치·윤곽과 가림을 평가한다. Rig/Base와 공유 Hand-Eye의 허용 범위를 실측 근거로 정한다. |
| 3 | 실제 Rig로 두 Native 엔진의 물리 실행을 확인한다 | Wrist 링크의 관성, 로봇 Collision, 물체 물성과 Isaac Articulation을 명시한다. 두 엔진 각각 q·Camera 검증 후 실제 Step, 중력, 접촉과 작업 판정을 남긴다. |
| 4 | Library 버전과 사용자 Workflow를 여러 장면에서 연결 검증한다 | 다른 물체·Rig로 동일 모델 재사용, 새 버전 적용, 원본 SHA 보존, 중단과 재개, Scene 저장·재열기를 검증한다. 실행 가능한 Physics 패키지 하나의 Source→Dataset→정책→평가 계보를 확인한다. |

## 구형 엔진의 남은 흔적

현재 제품 경로에서 SimFoundry Stage 조율과 Worker·Artifact/Resume, DA3/SAM/Comfy 기반 추론, Adaptive Geometry와 Hybrid/Joint Solver를 제거했다. 이전 진단과 저장 자료, 라이선스 고지, 과거 형식·설정을 판별하는 분기가 남아 있다. 일부 저장 필드나 `codex-first/2`라는 파이프라인 식별자만으로 현 실행이 옛 엔진을 호출한다고 판단할 수 없다. Scene 편집과 검증, Calibration 수학, Robot Capture와 FK, Blender, Library, Native Renderer와 Export는 공통 제품 기능으로 사용한다. [현재 Agent 진입과 구형 설정 처리](../../real2sim_builder/src/real2sim_builder/automation.py#L115) · [이전 관측 필드의 처리](../../real2sim_builder/src/real2sim_builder/automation.py#L916) · [이전 소스 이력과 고지](../../real2sim_builder/third_party/SIMFOUNDRY_NOTICE.md)

이전 교재의 결함 사례를 추적하려면 `git show 56cb96d:docs/codebase-guide/05-bug-fixes-explained.md`에서 당시 기록을 읽을 수 있다. 지금도 사용하는 개별 보정 계산은 관련 기능의 진입점에서 확인한다. 예를 들어 알려진 3D 대응점으로 카메라를 보정하는 함수와 기존 랜드마크 검증에는 수치 계산이 남아 있다. [명시 대응점 보정](../../real2sim_builder/src/real2sim_builder/calibration/registration.py#L51) · [랜드마크 오차](../../real2sim_builder/src/real2sim_builder/calibration/camera.py#L34)
