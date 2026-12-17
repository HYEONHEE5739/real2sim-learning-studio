# Teleoperation 설정 정리·Precision 기준각·Builder Export 연결

> 2026-11-18 후속: Authored 실행은 제거됐다. 현재 모든 Export/Real-Sim 실행은 [Native-only 전환](reviews/native-only-simulation.md)을 따른다. 아래 이전 실행 기록은 당시 상태다.

2026-10-30. 기준 `b6ba771d9bae5b0e5c992075fd351e617666a633`, 새 브랜치 `precision-export-integration`. 기존 Scene/Calibration 원본은 유지하고 세 요청 범위를 구현했다. main 변경·Push·Merge·실제 장치 연결·모터 명령·새 학습은 수행하지 않았다.

## Teleoperation

목표 변화/추종 오차 수동 입력 팝업·장치 설정 필드·Recipe/Worker 전달·해당 값에 종속된 검사를 삭제했다. 숨겨진 rad 기본값도 없다. URDF/승인 motor 교집합, inward Saturation, Precision inverse, SDK 정수 인코딩/양자화 범위, 실제 Feedback, 초기 Leader/Follower/Goal 정합, 현장 승인, 통신 deadline/watchdog, Stop/Cancel/정리는 유지한다. 초기 자세 정합은 SDK 정수 Encoder 좌표로 확인한다.

**현재 장치에는 급격한 명령 변화와 추종 실패를 판정할 검증된 제어 사양이 없다. 실물 Teleoperation은 `ARM_CONTROL_SPEC_UNVERIFIED`로 거부한다.** 입력창을 없앤 결과를 실물 구동 복구로 표시하지 않는다. Memory 경로는 실제 serial 장치를 만들지 않으며 기존 승인·제어·중단 시험을 유지한다. Gripper/자율 Policy에 새로운 권한을 부여하지 않는다.

## Precision 사용 순서

**4 · Calibration → 관절 보정**에서 Leader와 Follower 각각의 영점과 범위를 측정하고 새 보정본을 발행한다. 그리퍼를 포함한 6축 모두 영점을 저장하면 엔코더 이동량이 각도(°)로 표시된다. 기존 Profile과 Scene에 봉인한 사본은 계속 읽을 수 있다. `precision_calibration`은 오프라인 검사로 유지한다. 이전의 기준점 편집과 임의 프로필 덮어쓰기 절차는 폐기했다.

**Sim / Real 오차 보정**은 기존 Scene과 선택한 관절 보정본으로 Real / Sim에서 수집한다. [20초 녹화와 로컬 검토](data-contracts.md#기존-scene에서-오차-보정용-영상-만들기)를 거쳐 승인한 보정본을 직접 선택한다. 고정 발행은 선택 사항이다.

## Builder Export → Real/Sim

성공한 기존 `export_revision`이 Manifest/Native closure를 검증한 뒤 Builder 소유 `registration.register_export`로 Project의 기존 `execution_packages`에 등록한다. 새 Scene Manager/Exporter/Adapter는 없다. 이관 코드의 소유 파일 복사 책임은 유지하되 등록 Metadata 작성은 같은 함수가 맡는다. 읽기 전용 원본 Project는 등록을 위해 수정하지 않는다.

- Scene 이름·Revision·Project ID·지원 선언 엔진을 Real/Sim 목록에 표시한다. Project Metadata 변경 시 자동 갱신하며 활성 Session 중에는 선택을 바꾸지 않는다. 손상된 Package는 제외하고 빈 목록에서는 이전 실행 Recipe/연결 상태도 지운다.
- Scene을 선택하면 기존 장치 Binding, Model/Precision/Camera, 해당 Revision의 엔진 설정을 복원한다. Export/목록 조회/선택만으로 장치·Simulation을 실행하지 않는다. Model/Mapping/Camera가 부족한 Scene은 등록과 연결 준비 상태를 구분한다.
- 일반 Export에는 재배치된 authoring Scene을 `authored_scene.json`으로 Manifest에 포함한다. 원 provenance와 실행 자산을 보존하며 원 Project 경로를 FK 입력으로 사용하지 않는다. 명시 외부 Export 경로도 등록된 Package identity로 검사한다.
- 일반 Export의 `render_type: authored`는 기존 Builder FK/기하/카메라로 **측정 q 그대로** 정적 렌더한다. 기존 v8 NativeRenderer와 책임을 구분한다. URDF SHA/6축 순서·Mapping·Side/Wrist640×480, 있으면 Scene 관측 Calibration까지 확인한다. 물리/Task Step이나 승인되지 않은 q offset은 없다. 엔진 선언/Parser 통과는 실제 물리 실행 인증이 아니다.

## 검증과 제한

- Builder 전체·Scene Contract 전체 및 직접 영향을 받는 Workbench 주요 회귀 **376 passed**. 최종 리뷰 수정 뒤 해당 화면/Worker/Teleop/Export·제어 주기 집중 **68 passed**, 마지막 SDK 파일 결합 공통화 후 해당 identity/장치/화면 집중 **32 passed**. 중복 실행 수를 더해 전체 시험 수로 보고하지 않는다. 과거 가중치/USD Evidence를 삭제한 상태에서 전체 역사 E2E를 재생성하거나 새 Training을 실행하지 않았다.
- Raw 기준 수집→Fit→별도 자세 Review→불변 저장→승인 적용은 Memory 시험으로 확인했다. 실제 R03 자식 Worker에서도 Memory SDK 측정·기준 기록·영속 ACK·종료를 확인했다. 실제 장치를 대체한 시험임을 구분한다.
- 작은 합성 6축 Builder Export→등록→Real/Sim 준비→실제 MuJoCo RGB를 확인했다. 별도 Isaac 시험도 두 q에서 Side/Wrist640×480 uint8 RGB 변화와 측정 q 적용을 확인했다. 기존 v8 Physics 동등성/실물 정확도 시험은 아니다.
- Isaac의 standalone STOP callback으로 렌더러 종료가 멈추는 문제를 재현하고, 설치된 Isaac Lab의 public context cleanup 순서로 수정했다. 이후 렌더 결과는 완료됐으나 SDK `SimulationApp.close()`의 framework 종료 대기가 남아 시험 소유 프로세스는 timeout으로 정리했다. 제품의 기존 렌더 자식 TERM/KILL 상한은 유지한다. SDK Material cache 쓰기는 보호 audit가 거부했으며 경고 없는 정상 종료로 보고하지 않는다.
- 실제 Qt 화면을 확인했다. 독립 Spec/Standards 리뷰의 관절별 표시 경합·빈 catalog 잔존·폐기 UI 설정을 RED→GREEN으로 고쳤고 최종 High/Medium 잔여0 확인을 받았다.
- 기존 Workspace v8 Package/Project/원 장치 구성·Profile **96개 SHA 변화0**, 이전 정리 시 보존한 Runtime/Scene/config **98개 SHA 변화0**을 확인했다. 원본/설치 SDK 전체 binary corpus 전수 hash를 주장하지 않는다. `.gitignore`·자산/Runtime/Evidence 공개 제외 정책을 유지한다.

현재 장치 측정은 `robot/sdk_calibration.py`, 보정 녹화와 승인 요청은 `robot/p2_video.py`, Scene 발행은 Builder가 담당한다. 위 시험 수치는 당시 검증 범위에만 해당한다.

로컬 근거: `docs/evidence/precision-export-integration/`의 재현/수정 로그, `targeted-tests.xml`, `final-focused-tests.xml`, `isaac-result.json`, `precision-tab.png`, 보존 대조. 이 폴더는 Git 공개 제외다.
