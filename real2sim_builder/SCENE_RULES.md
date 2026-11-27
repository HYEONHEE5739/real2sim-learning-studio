# Scene 수치·좌표·원본 보호 규칙

2026-11-09. Agent 제작에서도 기존 Project/Candidate/Scene/Asset/Export 검증이 최종 책임을 가진다. 최신 실행 가이드는 [CODEX_SCENE_GUIDE](CODEX_SCENE_GUIDE.md)다.

## 원본과 수명

원본 RGB/영상·Scene Memo·Capture·measured q·Mapping·실측·기존 Scene/Asset Version/승인 Export는 보존한다. 사용자 사진을 수정해 정합시키지 않는다. 원본과 결과의 SHA/Identity를 비교하며 경로 이름만으로 동일성을 판단하지 않는다.

Scene 이름은 사람용 경로이고 내부 Project ID/Manifest와 별개다. `input/scene_photos`, `input/model_references`, Session/Capture의 읽기 쉬운 이름과 충돌 번호를 유지한다. 이전 불변 Package를 새 경로로 자동 Rewrite/변환하거나 Symlink를 추가하지 않는다.

Asset은 USD/USDA와 독립 Visual/Collision/Material/Version이다. 변경은 새 버전, 동일 내용은 기존 내용 SHA로 재사용한다. GLB/Scan은 새 기본 경로에 도입하지 않는다. 재생성 가능한 Cache라도 현재 Candidate/Export closure가 참조하면 자동 삭제하지 않는다.

## 수치와 출처

- 단위는 m/rad, World는 오른손 +Z다. Transform은 유한한 rigid 4×4, 회전은 proper orthonormal이다. NaN/Inf/Boolean 숫자와 퇴화 K를 거부한다.
- optical X right/Y down/Z forward, Camera pose는 Camera-to-parent다. Blender Camera의 -Z 시선과 변환한다. 원본 해상도·EXIF·crop/pixel affine을 보존한다.
- measured/calibrated는 보호한다. 사진 기반 치수/K/Pose/Mount/광원은 estimated. 수치 API의 optimized도 물리 보정 인증이 아니다. 없는 측정은 null/unknown.
- 부분 실측을 전체 축 measured로 확장하지 않는다. 제작 Asset의 전체 bounds는 estimated일 수 있으며 알려진 축의 constraints와 인용·SHA를 유지한다.
- Scene Memo 의미는 Codex가 해석하고 Python은 Schema·참조·인용·단위·유한성·원본 bounds를 검증한다. 인용과 SHA 일치는 의미 정확도의 독립 증명이 아니다.

## 배치와 센서

한 Scene 배치의 Object Pose는 여러 시점에 공통이다. 다른/모호한 Capture 배치를 같은 정적 Object 배열로 합치지 않는다. Model Reference는 특정 Object의 외형 근거이며 실제 장면 Camera Calibration/정합 View가 아니다.

Side는 하나의 고정 Camera, Wrist는 하나의 실제 URDF Link Mount다. 실제 measured q·관절 이름/순서/Mapping SHA/Robot model SHA/타임스탬프를 보존한다. 프레임별 q offset이나 임의 Wrist extrinsics로 오차를 감추지 않는다. 새 Candidate 비교는 measured q로 렌더하며 과거 runtime Sim q 차이는 진단으로 남긴다.

확정 Support는 지지면의 접선 XY·법선 Yaw와 명시 상대 자세를 사용한다. 높이/법선 정렬은 실제 Collision 극점/Contact Anchor에서 정한다. 경사면, parent-before-child, 치수/새 Asset 후 접촉 재계산을 유지한다. 보호된 Pose/관계를 Solver나 Codex가 삭제·완화할 수 없다. 영상에서 추정한 지지 관계는 PROPOSED로 기록한다. 초기 제작에서 새 관계를 검증할 수 없으면 검토 사항에 남기고 저장 가능한 Scene을 보존한다. 확정 관계와의 충돌은 해당 변경의 채택과 물리 검증에서 다룬다.

Scene Photo의 virtual/reference Camera와 실제 Side/Wrist 센서는 역할 메타데이터로 구분한다. Image role/camera_type, View 등록의 camera_type, 명시 Camera camera_type/purpose가 근거이며 ID 이름은 근거가 아니다. 충돌·누락은 오류로 남긴다. Scene/Package에는 사진 Camera와 이미지·Pose/K를 보존하고, Real/Sim 기본 렌더는 확인된 센서만 생성한다. 사진 비교는 해당 가상 Camera를 한 대씩 생성해 비교 후 자원을 해제한다. MuJoCo/Isaac에 동일하게 적용하며 GPU 메모리 문제를 이유로 원 Camera를 삭제하지 않는다.

## 렌더·반복·Evidence

실제 RGB와 실측으로 초안을 추정한다. 정합 입력의 이미지 잔차는 해당 입력에 대한 비교 결과다. 별도로 선택한 비교 Capture는 Agent 수정 입력에서 제외하고 후보 선택의 악화 검사를 위해 사용한다. 최종 독립 Test는 수정과 선택을 마친 뒤 사용한다.

여기서 최종 holdout은 **Scene을 고정한 뒤 평가할 미사용 독립 Test**다. 기존 저장 `split=validation`과 `holdout_policy`라는 이름은 호환성을 유지하지만, Candidate 비교·사용자 반복 검토에 쓰인 자료는 선택용 Validation이며 최종 Test가 아니다. 직접 수치/렌더 호출도 기존 `working/calibration_holdout_usage.jsonl`에 사용을 남긴다. 과거 사용 기록이 없다는 사실만으로 독립성을 인정하지 않는다. 새 Side/Wrist 세션을 오차 확인 전에 분리하고, 고정 Scene·Asset·K/Mount·URDF/Mapping SHA와 measured q로만 평가한다. 결과를 본 뒤 수정에 사용했다면 그 자료는 소진된 Validation이고 다음 독립 평가에는 새 자료가 필요하다. 절차·관측 지표는 [Phase 2B 감사](../docs/reviews/phase2b-final-architecture-audit.md)를 따른다. 진단 기준 통과는 독립 Calibration·Physics·Task 인증을 대신하지 않는다.

최초 Scene과 각 수정 Before는 저장 후 덮어쓰지 않는다. 실제 렌더/스크립트/자산/Scene 파일만 Evidence에 연결한다. Box annotation은 SAM Mask가 아니다. 후처리나 추정 이미지를 실제 물리 결과처럼 제시하지 않는다. 공개할 판단은 관측 근거·선택한 설계·적용한 변경 요약이며 비공개 사고 과정이 아니다.

비교 가능한 정합 View와 선택한 비교 Capture에서 어느 지표도 악화되지 않고 하나 이상 개선되면 새 후보를 채택한다. 동률·악화·실패·중단에는 저장된 최선을 유지한다. 같은 원본의 재개는 유효한 결과를 재사용하고 다른 입력이나 Memo는 실행 식별값을 구분한다.

## 물리와 승인

실제 MuJoCo/Isaac의 접촉·중력 결과, 실제 센서 비교, 정밀 Calibration, 물성·Grasp·Task 성공은 각각 별개다. RGB 일치나 낮은 loss로 마찰/질량/접촉 안정성을 인증하지 않는다. 미측정 물성에 엔진 기본값을 사용했다면 측정값이라고 표시하지 않는다.

Pose 렌더의 physics step 0과 실제 Physics stepping을 구분한다. 접촉이 관측돼도 마찰·전도·파지 안정성은 별도 근거가 필요하다. 미지원 관측과 Task는 `NOT_SUPPORTED` 또는 `NOT_VERIFIED`로 남긴다. Candidate는 기존 `validate`·`preserve`·`check_scope`를 통과해야 한다. Agent가 게시한 Review Package는 미승인 상태이며 Current 채택은 명시적으로 한다.

## 기존 고급 API

명시 Calibration, landmark, Robot FK, Collision, Renderer 및 Exporter는 기존 계약을 사용한다. 저장된 구형 추론 자료와 제작 로그는 과거 실행의 증거로 열 수 있다.

## Agent Reconstruction과 정밀 정합

Camera·객체 자세는 추정 상태와 사진 근거를 함께 저장한다. 실측 축을 고정하며 Native Geometry 수정은 별도의 Library 버전으로 기록한다.

정식 Native Export는 검토용 Package를 게시한다. 물리 Probe, 독립 센서 평가, 실제 Isaac 실행, Task 성공을 각각 보고한다.
