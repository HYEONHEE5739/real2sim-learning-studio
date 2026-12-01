# `auto_002` 부분 Scene 판정과 Real/Sim 진입 조건

**`auto_002`는 Scene 초안을 만들고 저장했다.** Side/Wrist 18뷰 비교도 끝났다. 두 번째 정합안은 일부 랜드마크 오차를 키워 채택되지 않았고, 첫 번째 초안으로 검토용 패키지가 등록됐다. Real/Sim 목록에서는 이 패키지를 MuJoCo로 선택할 수 있다. **현재 실시간 연결은 장치 설정이 사라진 URDF를 참조해 준비 단계에서 막힌다.** [실행 보고서](../../workbench_runs/scenes/colorblock-pickplace/scratch/agent/auto_002/reconstruction.json)

조사 기준은 `feat/agent-real2sim`의 `a9b67e8`과 현재 디스크에 등록된 `colorblock-pickplace`의 `auto_002`다. 저장 기록, Real/Sim 카탈로그, 등록 패키지 무결성, 임시 Recipe의 준비 단계까지 확인했다.

## 1. ‘부분 Scene’은 어디까지 완료됐다는 뜻인가

| 확인할 항목 | 코드와 의미 |
|---|---|
| Scene이 만들어졌는가 | 새 제작에서 유효한 시각 형상이 있는 제출을 Scene으로 조립한다. 비교 가능한 기존 체크포인트가 생기기 전에는 카메라 바인딩과 Native 비교에 앞서 첫 초안을 저장한다. `saved_draft`가 있으면 보고서에 `scene_saved=true`를 기록한다. [초안 저장](../../real2sim_builder/src/real2sim_builder/agent_workspace.py#L1515) · [비교 전에 저장](../../real2sim_builder/src/real2sim_builder/agent_workspace.py#L1538) · [저장 결과 플래그](../../real2sim_builder/src/real2sim_builder/agent_workspace.py#L1756) |
| 렌더 비교가 끝났는가 | `stages.native_comparison.views/requested`는 마지막 비교에서 이미지와 지표가 나온 뷰의 수다. 정합 품질이나 채택 여부와는 별개다. [Native 비교 집계](../../real2sim_builder/src/real2sim_builder/agent_workspace.py#L1590) |
| 마지막 제안이 채택됐는가 | `selection.status`에 이전 저장안과의 비교 결과가 남는다. `REGRESSED`와 `INCOMPARABLE`은 최신 제안의 채택을 막는다. `DRAFT_READY`는 현재 작업의 비교·저장 조건을 만족한 초안이며, 독립 검증을 통한 정밀도 승인과는 별개다. [채택 판정](../../real2sim_builder/src/real2sim_builder/agent_workspace.py#L1602) · [`DRAFT_READY` 기록](../../real2sim_builder/src/real2sim_builder/agent_workspace.py#L1715) |
| Real/Sim에서 열 수 있는가 | Candidate 저장 상태와 별도로 검토용 패키지, 프로젝트 등록, 해당 엔진의 Native Pose 프로필이 있어야 한다. 연결할 때는 실제 장치 설정과 파일도 확인한다. [검토용 Export](../../real2sim_builder/src/real2sim_builder/automation.py#L237) · [Real/Sim 설정 생성](../../robot_learning_workbench/src/robot_learning_workbench/ui/session_operations.py#L193) |

UI는 `reconstruction.json`의 `status=PARTIAL_DRAFT`를 드롭다운에서 **‘부분 Scene’**으로 바꾸고, 로그에는 **‘Scene 초안 저장 · 검토 사항 있음’**을 표시한다. 코드에서는 아래 네 가지 종료 경로가 같은 라벨을 쓴다. [드롭다운 라벨](../../real2sim_builder/src/real2sim_builder/ui_reconstruction.py#L293) · [로그 제목](../../real2sim_builder/src/real2sim_builder/ui_reconstruction.py#L657)

## 2. `PARTIAL_DRAFT`가 되는 네 가지 코드 분기

| 코드 분기 | 실제 조건과 처리 |
|---|---|
| **① 동일한 제안이 반복되고 저장된 체크포인트가 있음** | 한 실행에서 이미 검토한 제안의 해시가 다시 들어온다. 해시에는 Scene·Asset·랜드마크·제거 대상·`needs`·실험 파일·Agent 결정까지 포함된다. 같은 해시에 체크포인트가 있으면 보존한 초안을 반환한다. 체크포인트 없이 반복되면 신규 제작은 `FAILED`, Refit은 `NEEDS_MORE_DATA`로 간다. [제안 해시 및 중복 분기](../../real2sim_builder/src/real2sim_builder/agent_workspace.py#L1483) |
| **② 외형 초안은 만들었지만 새 제작에 쓸 적격 캡처 세트가 없음** | `_setup()`은 읽을 수 있는 휴대폰 사진이나 외형 참고 RGB로도 제작을 시작할 수 있다. 같은 배치로 묶어 검증에 쓸 Side/Wrist/q 세트가 없으면 `initial_capture_need`를 남긴다. `checkpoint`나 `needs_data` 제출에는 피드백을 보내고, 종료 가능한 제출이면 해당 초안을 `PARTIAL_DRAFT`로 반환한다. 읽을 수 있는 Scene 입력 자체가 없으면 `NEEDS_MORE_DATA`로 간다. [캡처·참고 RGB 선택](../../real2sim_builder/src/real2sim_builder/agent_workspace.py#L1171) · [부분 초안 반환](../../real2sim_builder/src/real2sim_builder/agent_workspace.py#L1560) |
| **③ Native 검토가 일부만 완료됨** | `partial = incomplete or bool(required - rendered) or not scores`. `incomplete`는 구조 완전성 검사 실패 또는 제출한 Object/Camera ID와 조립된 ID의 불일치다. 예를 들면 형상·Pose·치수나 카메라 내부 파라미터가 미확정인 경우다. 필요한 뷰가 바인딩·렌더에서 빠졌거나, 비교에 쓸 점수가 비어 있어도 부분 상태로 끝날 수 있다. 이전 `auto_001`의 0/18 렌더 오류는 이 유형이다. [Scene 완전성 검사](../../real2sim_builder/src/real2sim_builder/scene.py#L168) · [구조와 뷰 판정](../../real2sim_builder/src/real2sim_builder/agent_workspace.py#L1569) · [partial 계산](../../real2sim_builder/src/real2sim_builder/agent_workspace.py#L1628) · [결과 보존](../../real2sim_builder/src/real2sim_builder/agent_workspace.py#L1705) |
| **④ 마지막 `finish` 제출이 검토에서 막혔지만 이전 초안이 있음** | 검토 중 예외를 잡으면 사유와 비교 결과를 `feedback.json`에 저장한다. 신규 제작에서 Agent 결정이 `finish`이고 체크포인트가 있으며, 이전 리뷰를 한 번 이상 기록했고 이번 `draft.json`을 저장했다면 기존 초안을 남기고 `PARTIAL_DRAFT`를 반환한다. Refit에서는 `finish`에 검토용 `trial_draft`와 비교 결과가 있을 때 해당 경로가 성립한다. 이 분기는 필요한 뷰를 전부 렌더한 경우에도 탈 수 있다. **`auto_002`가 이 경우다.** [채택 실패를 피드백으로 전달](../../real2sim_builder/src/real2sim_builder/agent_workspace.py#L1620) · [finish 종료 조건](../../real2sim_builder/src/real2sim_builder/agent_workspace.py#L1680) |

사용자가 중단한 실행은 `STOPPED`, 사용량 한도는 `PAUSED`, 처리하지 못한 실행 오류는 `FAILED`로 보고한다. 초안을 저장한 뒤에도 이 상태가 나올 수 있으므로 실제 저장 여부는 `saved_draft`로 확인한다. 또한 `reconstruct` CLI는 검토용 패키지가 생기면 종료 코드 0을 반환할 수 있다. 종료 코드 0과 `DRAFT_READY`는 서로 다른 조건이다. [중단·오류 상태 처리](../../real2sim_builder/src/real2sim_builder/agent_workspace.py#L1733) · [CLI 종료 코드](../../real2sim_builder/src/real2sim_builder/cli.py#L159)

## 3. 이번 `auto_002`에서 실제로 일어난 일

1. **첫 번째 검토 `review_001`.** Agent가 `checkpoint`로 제출했다. Builder는 18뷰를 비교하고 `review_001/bound_draft.json`을 현재 Candidate에 저장했다. 로그의 `saved_draft`와 `candidate_scene.yaml` 내용이 일치한다. [첫 번째 초안](../../workbench_runs/scenes/colorblock-pickplace/scratch/agent/auto_002/workspace/validations/review_001/bound_draft.json) · [체크포인트 저장 코드](../../real2sim_builder/src/real2sim_builder/agent_workspace.py#L1634)
2. **두 번째 검토 `review_002`.** Agent가 베이스, Side/Wrist 카메라의 Pose·내부 파라미터, 일부 물체 배치를 바꿔 `finish`로 제출했다. Builder는 기존 초안도 현재 제안의 바인딩된 랜드마크 근거로 다시 평가했다. 기존안과 수정안 모두 **18뷰**를 비교했고, 렌더 사유 목록은 양쪽 모두 비었다. 이 실행의 18뷰는 모두 정합 입력(`train`)이다. [기존안 재평가 코드](../../real2sim_builder/src/real2sim_builder/agent_workspace.py#L1605) · [기존안 지표](../../workbench_runs/scenes/colorblock-pickplace/scratch/agent/auto_002/workspace/validations/review_002/baseline/metrics.json) · [수정안 지표](../../workbench_runs/scenes/colorblock-pickplace/scratch/agent/auto_002/workspace/validations/review_002/comparison/metrics.json)
3. **랜드마크 28개 지표 개선, 13개 악화.** 악화는 8개 뷰에서 발생했다. `compare_fitting_scores()`는 동일 뷰·측정 q·관측 근거의 대응 항목을 비교한다. 픽셀 지표의 수치 노이즈 허용치는 `0.001 px`이며, 전체 평균이 개선돼도 대응되는 기하 지표가 허용치보다 악화되면 `REGRESSED`다. 이번에 기준이 된 값은 이미지에 지정한 랜드마크의 재투영 RMSE이며, 실물의 물리 오차를 독립 계측한 값은 아니다. RGB 프록시의 악화는 경고로 기록한다. 렌즈, 노출, 물성 등 영문 메모는 Agent가 제출한 검토 사항이다. [점수 비교와 허용치](../../real2sim_builder/src/real2sim_builder/automation.py#L63) · [Agent 검토 사항 수집](../../real2sim_builder/src/real2sim_builder/agent_workspace.py#L139)
4. **첫 초안으로 검토용 패키지를 등록.** 두 번째 수정안의 `draft.json`, 지표와 피드백은 검토 기록으로 남았다. Builder가 첫 초안을 보존하고 그 Scene에서 `auto_002-review-draft-77f09c242b1f8c120dc9`를 만들었다. 따라서 UI의 **18/18은 마지막 수정안의 비교 수**, Real/Sim에 등록된 패키지는 **첫 번째 초안**이다. 패키지 출처에는 `scope=Structural review export`, `passed=false`, `independent_verification=false`가 기록됐다. [수정안 피드백](../../workbench_runs/scenes/colorblock-pickplace/scratch/agent/auto_002/workspace/validations/review_002/feedback.json) · [검토용 Export의 검증 기록](../../real2sim_builder/src/real2sim_builder/export.py#L378)

| 같은 근거로 비교한 항목 | 첫 초안 | 두 번째 수정안 |
|---|---:|---:|
| Side 로봇 손목 · 세션 `03`, `capture_007` | 56.16 px | 17.77 px |
| Wrist 작업판 · 세션 `04`, `capture_004` | 19.54 px | 7.71 px |
| 같은 Wrist 사진의 빨간 블록 | 6.96 px | 13.83 px |
| Side 작업판 · 세션 `04`, `capture_006` | 1.35 px | 5.01 px |

## 4. Real/Sim에서 어디까지 되는가

| 단계 | 이 Scene의 실제 확인 결과 |
|---|---|
| **목록에서 선택** | 가능하다. `execution_scenes(mode='pose')`에서 해당 Revision이 `valid=True`, `engines=['mujoco']`로 조회됐다. 목록은 등록 정보·매니페스트·`scene.json`·Native Pose 설정을 검사한다. `PARTIAL_DRAFT`라는 UI 라벨은 이 선택 조건에 들어가지 않는다. [Real/Sim 목록 코드](../../robot_learning_workbench/src/robot_learning_workbench/ui/session_operations.py#L142) |
| **패키지 무결성과 연결 설정 생성** | `verify_package()`로 등록 SHA 일치와 패키지 파일 179개를 확인했다. `real_sim_setup()`이 MuJoCo `paired_session` Recipe를 만들고 B-10을 활성 설정으로 읽었다. 패키지 기록의 `MuJoCo Pose READY`는 실행 모델 컴파일 결과이며 패키지의 `runtime`은 `NOT_TESTED`다. Isaac은 실행용 USD Articulation 바인딩 누락으로 `BLOCKED`다. [패키지 검사](../../real2sim_builder/src/real2sim_builder/export.py#L332) · [Pose 준비 판정](../../real2sim_builder/src/real2sim_builder/registration.py#L61) · [Recipe 생성](../../robot_learning_workbench/src/robot_learning_workbench/ui/session_operations.py#L193) |
| **실제 연결 버튼의 Prepare** | 임시 Recipe로 `prepare_recipe()`를 실행한 결과 **`INPUT_MISSING`**으로 막혔다. 현재 프로젝트에 바인딩된 `workbench_runs/devices/so-101-device/capture.yaml`의 `inputs.robot_model`이 예전 `scenes/pickplace-colorblock/exports/scene-v8-native/assets/…/urdf/so101_isaaclab.urdf`를 가리키며 디스크에 없다. 이 값은 `real_sim_setup()`에서 그대로 Recipe에 들어가고, `prepare_recipe()`가 입력 파일을 고정할 때 누락을 발견한다. 실물 로봇과 카메라 연결은 수행하지 않았다. [장치 경로 전달](../../robot_learning_workbench/src/robot_learning_workbench/ui/session_operations.py#L207) · [입력 존재 검사](../../robot_learning_workbench/src/robot_learning_workbench/recipe.py#L288) · [Prepare 입력 해석](../../robot_learning_workbench/src/robot_learning_workbench/recipe.py#L399) |

**결론.** Scene Prepare의 제작 결과를 Real/Sim에서 정밀 정합의 출발점으로 쓸 수 있다. 지금은 MuJoCo에서 패키지를 선택하는 데까지 가능하다. 라이브 비교를 시작하려면 장치의 `robot_model`을 실제 존재하며 Follower/Leader Precision 매핑과 일치하는 URDF에 연결해야 한다. 장치 실행 URDF가 보정 기준 모델의 파생본이면 현재 코드가 검증하는 모델 바인딩도 충족해야 한다. 수정 후 Recipe Prepare가 통과하면 보존된 초안으로 Real/Sim 비교를 이어갈 수 있다. 이번 조사에서는 장치 설정과 Scene을 수정하지 않았다. [장치 모델과 Precision 바인딩](../../robot_learning_workbench/src/robot_learning_workbench/robot/session_devices.py#L21)
