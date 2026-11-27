# 07. 다시 실행하기 전에 남은 기록 읽기

## 파일에서 실행으로 거슬러가기

| 화면 증상 | 처음 볼 파일 또는 함수 | 해당 파일에서 확인할 것 |
|---|---|---|
| Scene 사진을 저장했는데 제작이 중단됨 | `input/evidence.yaml`, Candidate의 `reconstruction.json` | Scene Photo 역할, 선택 배치, 파일 SHA, `needs`. [입력 검사](../../real2sim_builder/src/real2sim_builder/observations.py#L38) |
| Codex 작업이 오래 걸리거나 멈춤 | 최신 `modeling/codex/request_NNN/status.json`, `events.json`이 있으면 함께 확인 | 어떤 요청이 실행됐는지, 최종 응답이 수집됐는지, 중단/Timeout이 어느 프로세스에서 발생했는지. [실행기](../../real2sim_builder/src/real2sim_builder/codex_cli.py#L116) |
| Agent 답은 있지만 물체가 목록에 없음 | 같은 요청의 `answer.json`, `modeling/tasks.json`, `modeling/results.json`, 등록 Asset 버전 | 대상 Object ID와 모델 그룹, 실제 Blender 결과에 연결된 Manifest SHA, 독립 Visual/Collision. [제작 결과 등록](../../real2sim_builder/src/real2sim_builder/authoring.py#L907) |
| Candidate는 있는데 Real/Sim에서 선택 불가 | `reconstruction.json`의 Review Package, `project.yaml`의 등록, Export의 `scene.json`과 `execution_profiles.json` | 완료된 체크포인트와 출발 Revision, 엔진별 Pose 조건과 준비 실패 사유. [등록](../../real2sim_builder/src/real2sim_builder/registration.py#L91) |
| Capture는 있지만 Pair가 보이지 않음 | `capture_manifest.yaml`, `COMPLETE`, Snapshot 아래 Pair와 Evidence 등록 | Raw 봉인과 파생 Pair와 등록의 세 상태, 같은 Source SHA와 q. [Capture 복구](../../robot_learning_workbench/src/robot_learning_workbench/robot/snapshots.py#L263) |
| 한 자세에서만 Real/Sim이 맞음 | `metrics.json`, 비교 이미지, Camera K·Pose·Mount, Capture의 q 및 Mapping | 같은 RGB 픽셀 격자, 동일한 FK와 관측 출처인지, 여러 자세에 같은 파라미터를 썼는지, 테스트 자료의 독립성. [Builder 비교](../../real2sim_builder/src/real2sim_builder/validation.py#L475) · [렌더 경로 차이](05-bug-fixes-explained.md) |
| 학습 Worker의 상태와 파일이 다름 | `run.json`, `process_exit.json`, 게시된 결과와 준비 Manifest | 사용자 취소, 산출물 게시, Worker 종료를 각각 확인한다. [상태 읽기](../../robot_learning_workbench/src/robot_learning_workbench/run.py#L130) |

## 표준 기록을 열어 보는 실습

로컬에 해당 진단이 남아 있으면 아래 명령으로 대표 증거의 위치를 찾을 수 있다. 새 Project, 렌더, 모델 요청과 장치 연결을 시작하는 명령은 포함하지 않았다.

```bash
evidence=workbench_runs/diagnostics/agent-real2sim-trv4WN
rg --files "$evidence" | rg '(retirement-verified\.xml|actual-ui-reopen\.json|precision-scores\.json|render-profile-comparison\.json)$'
rg -n '"(status|selected_checkpoint|pose_engine|physics_steps)"' \
  "$evidence/result.json" "$evidence/actual-ui-reopen.json" "$evidence/retirement-native/result.json"
```

1. `result.json`에서 `status`, `selected_checkpoint`, `review_package`, `needs`를 각각 읽어 본다. 예제의 Review Package는 선택할 수 있는 장면을 담고 있고, `needs`에는 남은 카메라와 물체 문제가 있다.
2. Qt 재열기 결과에서 `new_codex_requests`와 `robot_device`를 확인한다. 실제 코드로 자료를 열 수 있었는지와, 어떤 외부 실행을 포함했는지가 따로 기록된다.
3. MuJoCo 결과에서 `measured_q_rad`, `applied_sim_joint_rad`, `physics_steps`를 비교한다. 장면이 화면에 나와도 물리 실행은 별도 모드라는 점을 직접 확인할 수 있다.
4. 유사한 문제가 코드 변경 후 생겼다면 관련 기능만 QUICK으로 검사한다. 허용된 환경과 입력이 준비됐을 때 RUNTIME으로 실제 실행을 따로 관측한다. FULL은 요청된 범위에만 해당한다. [현재 검증 Skill](../../.agents/skills/verify-real2sim/SKILL.md)

자주 바뀌는 실행 명령과 설정은 운영 문서에서 관리한다. 작업 중 계정이나 사용자의 사진·Memo가 포함될 수 있는 `input_manifest.json`과 `answer.json`은 필요한 필드만 읽는다. [Agent 운영 가이드](../../real2sim_builder/AUTO_SCENE_FITTING.md)
