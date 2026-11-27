# Scene 만들기에서 첫 결과를 저장하고 계속 개선하는 방법

2026-11-27 · `feat/agent-real2sim` · 기준 HEAD `56cb96d26e417e496e8143eb3d37378643402fd9`. 현재 작업 트리의 Studio Agent 실행 경로를 조사·수정했다.

**결과.** 기존 `auto_005`의 제출을 읽은 격리된 Project에서 Candidate를 다시 열었을 때 Scene 항목 27개와 Object–Asset 연결 8개가 남았다. 측정 q를 사용해 실제 MuJoCo Side/Wrist 비교 이미지 8장을 새로 계산했다. 다음 온라인 턴 직전에 의도적으로 중단해도 Scene이 열렸다. 가장 불확실한 항목은 Wrist 영상의 그리퍼·컵 정합이다. [복구 결과](../../workbench_runs/diagnostics/draft-publication-TeTTCs/final/result.json) · [비교 이미지 모음](../../workbench_runs/diagnostics/draft-publication-TeTTCs/final/scenes/scene-pickplace-colorblock/scratch/agent/auto_005/evidence/index.html)

**사용 방법.** 열려 있던 Studio를 다시 시작한 뒤 Scene Prepare → Scene 만들기에서 기존 `auto_005`를 선택하고 **이어서 실행**을 누르면 된다. 원본 Candidate에는 개발 검증 결과를 쓰지 않았다. 재개 시 Builder가 같은 내용의 보존된 제출을 발견하면 일반 검증을 거쳐 복구하고 이후 Codex 작업을 이어간다. **새로 생성**은 새 Candidate를 만든다. 사용자는 Candidate에서 현재 결과를 확인하고 공용 Library 게시와 Scene 승인을 따로 결정할 수 있다.

## 1. 기존 실행 흐름과 실패 지점

Scene Prepare의 제작 창이 Builder CLI의 `reconstruct`를 시작한다. `automation.reconstruct → run_scene_agent → agent_workspace.run_workspace`가 입력을 선택하고 Candidate 아래에 동결한다. CLI 세션에서 Agent는 사진과 Memo를 읽고 코드·모델·실험을 작성해 `work/submission.json`을 제출한다. Builder가 Scene을 해석하고 자산 참조, 관측, Native 렌더, 채택 및 Review Package 등록을 담당한다. Real/Sim은 `refit-pairs`로 Source와 비교 Capture를 선택한 다음 같은 Agent 작업 경계를 사용한다. [제작 창](../../real2sim_builder/src/real2sim_builder/ui_reconstruction.py) · [CLI](../../real2sim_builder/src/real2sim_builder/cli.py) · [실행 및 Export 연결](../../real2sim_builder/src/real2sim_builder/automation.py)

이전에는 `needs_data`를 Scene 해석·자산 등록보다 먼저 종료 신호로 사용했다. 또 유효한 Scene의 Candidate 게시가 Native 비교와 최종 선택 뒤에 있었다. Agent 작업 폴더에는 형상이 있어도 사용자가 여는 Candidate에는 원래 로봇만 남을 수 있었다. 해당 초기 제출로 재현한 결과가 `NEEDS_MORE_DATA`, 19개 항목, 자산 연결 0개, 저장된 초안 없음이다. [수정 전 결과](../../workbench_runs/diagnostics/draft-publication-TeTTCs/red/result.json)

## 2. 시작·중단·저장 조건의 조사 결과

현재 UI의 새 제작과 이어하기, 제출 처리, 선택, Export 경계에 대한 조사다. 상태의 적용 범위가 중요하다.

| 조건 | 보호하려던 대상과 이전 문제 | 현재 적용 범위 |
|---|---|---|
| Project, Candidate, 소유권, 잠금 | 동시 쓰기 및 닫힌 Candidate 수정 방지 | 유지. 쓰기 권한이 없는 작업 및 다른 작업의 변경과 충돌하는 재개는 중단한다. |
| Scene RGB 수, SHA, 디코딩 | 입력 재현성. 일부 손상된 파일 때문에 나머지 사진도 쓰지 못할 수 있었다. | 초기 제작은 역할에 맞는 읽을 수 있는 RGB 한 장부터 시작한다. 손상된 행은 사유를 남긴다. 적격 Scene RGB가 전혀 없으면 `NEEDS_MORE_DATA`다. |
| 휴대폰 여러 시점, Model Reference, Memo | 같은 배치와 물체 모양을 해석하는 근거 | 각도별 입력을 동결하고 연락 시트와 원본을 제공한다. Model Reference·Memo·실측은 선택 사항이다. 다른 배치 사진의 좌표를 함께 맞추지 않는다. Model Reference만으로 Scene 배치를 관측했다고 처리하지 않는다. |
| 불완전한 Capture, 흐림, 배치·Rig 불일치 | 같은 물리 배치와 시각의 정합 보장. 이전에는 활용 가능한 RGB까지 잃었다. | 적격한 같은 배치의 모든 Side/Wrist 쌍을 사용한다. q·쌍·배치 근거가 부족한 읽을 수 있는 촬영 RGB는 외형 참고로 사용하고 정합 등록·관련 주석에서 제외한다. |
| 평가용 Capture와 파일 별칭 | 독립 평가 누출 방지 | 예약된 Capture와 동일 RGB/그룹은 제작에서 제외한다. 비교에 쓰인 Capture를 새로운 독립 증거로 계산하지 않는다. 정밀 정합의 UI도 초기 제작 입력에 이미 포함된 Capture를 기존 비교로 표시한다. |
| q, FK, 모델·매핑 SHA, 명시 선택 Rig | 로봇 자세·광학 프레임 보존 | 원본과 대조한 Capture만 FK에 반영한다. 대조에 실패한 q가 Candidate에 먼저 로봇을 설치하는 순서도 수정했다. 명시 Rig 자체가 바뀐 경우에는 다른 모델을 자동 선택하지 않는다. |
| Memo 인용과 실측, Library 선택 | 수치와 사용자 선택 위조 방지. 축별 증빙 부족이 형상 저장을 막았다. | 사진 기반 크기와 미확인 Memo 주장은 추정으로 표시해 형상을 저장한다. 기존 확정 치수·사용자 선택 Version은 보호한다. 변경 시도는 검토 사유로 남긴다. |
| 제출 형식, 경로, 원본 Asset | 신뢰할 수 없는 제출이 Project 밖 파일·권위 있는 Scene 필드를 바꾸는 것 방지 | 유지. 파일 폐쇄성, SHA, World/FK, Scene ID, 권한 범위는 Builder가 검사한다. 사용 가능한 형상이 없는 제출에는 제작을 요청하고 작업 코드와 피드백을 남긴다. |
| 일부 Object·Camera·지지 관계 | 과거에는 하나의 실패가 전체 결과를 무효화했다. | 초기 제안을 항목별로 검사한다. 신규 실패 항목은 이유를 남기고 기존 항목은 보존한다. 미확인 지지는 제안으로 유지한다. 공유 World/프레임 구조까지 손상돼 구조 검사에 실패하면 해당 Scene 제출은 채택할 수 없다. |
| Visual, Collision, 물성 | 실행 시 충돌과 물리 근거 보장 | 유효한 Visual 자산을 Project에 등록할 수 있다. Collision 누락은 Object별로 기록한다. 선택 시각 실험의 파생 복사본에서만 미완성 Collider를 제외한다. Physics 요청은 실제 Scene으로 검사한다. |
| 카메라 K·왜곡·포즈·장착 프레임 | 실제 관측과 동일 시점의 투영 보장 | 초안 게시 후 검증한다. 초기 제작에서 연결할 수 없는 시점은 사유를 남긴다. 예컨대 Wrist 장착 프레임이 잘못되어도 등록 가능한 Side는 남긴다. Real/Sim 정밀 정합에서는 선택 Rig의 장착 조건을 계속 적용한다. |
| 가림, 누락 시점, RGB·Edge·Mask·Landmark | 허위 정합·평균값만의 개선 방지 | 시점별 렌더 실패와 가능한 비교를 함께 기록한다. 가림 또는 비교 누락은 피드백이다. 이미 비교 가능한 초안 이후의 악화된 제안은 별도 보관하며 채택 근거를 요구한다. 관측이 없으면 물체 정확도를 주장할 수 없다. |
| `needs_data`, 같은 제출의 반복, 종료 | Agent가 부족한 관측을 설명하거나 생산성 없는 반복을 끝내기 위한 신호 | 초기 제작에서 먼저 유효한 Scene을 게시한다. 구체적인 작업 요청과 리뷰를 제공한다. 동일 실행에서 내용·자산·결정이 반복되고 남은 초안이 있으면 `PARTIAL_DRAFT`, 유효 결과가 계속 없으면 실패로 기록한다. 고정 턴 수·시간 상한 추가 없음. |
| Stop, 사용량, 통신·인증, 세션 손실 | 외부 실행 중단과 재개 | Stop은 `STOPPED`, 사용량 소진은 `PAUSED`, 실행 실패는 오류와 작업 경로를 남긴다. 저장된 최초 Scene과 이후 선택된 버전은 다시 열 수 있다. 새로 쓴 제출이 있으면 정상 검증을 거친다. |
| 입력·설정·버전 변경 후 재개 | 다른 원본이나 수동 수정 위에 오래된 결과를 덮어쓰는 것 방지 | 입력 바인딩, 서명과 SHA를 확인한다. 불일치는 명시적으로 중단한다. 예전 검증 완료 기록의 검증기 버전이 바뀐 경우 기존 결과를 열고 새 Candidate에서 다시 검토한다. |
| Native Export, Pose, Physics, 최종 승인 | 실행 Package의 참조·엔진 준비 상태·실측 보호 | 구조를 만족하는 부분 초안도 미승인 Review Package 제작을 시도할 수 있다. 실패 이유는 Export에 남기고 Scene은 보존한다. 성공한 Package에도 엔진·모드별 준비 상태를 기록한다. 승인·학습 적합성은 독립 판정이다. |

이 변경은 현재 `codex-workspace/1` 제작 경로에 적용했다. 기록된 `codex-first/2` Candidate와 명시적으로 모델링을 생략한 경로는 기존 실행 계약을 사용한다. [입력·제출·재개 구현](../../real2sim_builder/src/real2sim_builder/agent_workspace.py) · [관측 판정](../../real2sim_builder/src/real2sim_builder/validation.py) · [Export 판정](../../real2sim_builder/src/real2sim_builder/export.py)

## 3. 새 실행 흐름과 저장 규칙

```mermaid
flowchart TD
    A[Scene Prepare 사진·Memo·선택 Rig] --> B[입력 동결과 역할 지정]
    B --> C[Codex 작업과 자율 실험]
    C --> D[Scene과 자산 제출]
    D --> E[Builder가 개별 자산·보호 조건 검증]
    E -->|유효한 시각 형상| F[Project Asset Version과 첫 Candidate Scene 저장]
    E -->|유효 형상 없음| C
    F --> G[사용 가능한 관측 바인딩과 Native 비교]
    G -->|불확실·누락·악화| H[시점별 피드백과 실험 파일]
    H --> C
    G -->|선택 가능| I[선택한 Scene과 근거 보존]
    H -->|더 진행할 근거 없음| J[부분 초안과 남은 문제]
    I --> K[구조 검사와 미승인 Review Export]
    J --> K
    K --> L[Real/Sim에서 추가 Pair로 정밀 정합]
```

- **Master Scene과 Candidate.** 기존 Master Scene 형식을 그대로 사용한다. 작업 결과의 현재 버전은 `scratch/agent/<id>/candidate_scene.yaml`, 시도별 초안은 `workspace/validations/review_*/draft.json`이다. `workspace/draft.json`은 파일 SHA, Scene 서명, 직전 Candidate 서명과 검토 사유를 보관한다. 게시 기록을 먼저 쓰고 Candidate를 원자적으로 교체한다. 그 사이 프로세스가 죽으면 다음 실행이 직전 서명과 일치하는 경우에만 교체를 마친다. 비교 가능한 기존 결과보다 나빠진 후속 초안도 시도별 경로에서 열 수 있다. 승인된 Master Scene을 자동으로 덮어쓰지 않는다.
- **Object Library.** 사진에서 만든 USDA는 Builder가 참조 파일과 Visual을 검사하고 `input/object_assets/<asset>/<version>/`에 등록한다. Instance는 Manifest 경로와 SHA로 그 버전을 가리킨다. Agent가 동결된 catalogue에서 재사용한 버전과 새로 제출한 자산은 서로 다른 제작 출처로 기록한다. 여러 Instance가 같은 버전을 가리킬 수 있다. 기존 Library UI가 Project 버전도 보여 주며, 다른 Project에서 사용할 공용 Library 게시에는 별도 사용자 동작이 필요하다. [자산 등록](../../real2sim_builder/src/real2sim_builder/object_assets.py) · [Candidate 저장](../../real2sim_builder/src/real2sim_builder/candidate.py)
- **Agent 지침과 실제 프롬프트.** 새 작업은 `agent/WORKSPACE.md`를 읽기 전용 `inputs/AGENTS.md`로 동결하고 CLI의 `model_instructions_file`로 전달한다. 생성 프롬프트 역시 사진으로 추정하고 불확실성을 기록하면서 첫 유효 작업은 `decision=checkpoint`, 충분히 검토한 작업은 `finish`로 제출하라고 지시한다. Agent는 실제 Python·Blender 실험과 반복 수정 방법을 선택한다. 이전 Candidate에서 동결된 지침을 소급 수정하지 않으므로 Builder는 그 지침에서 나온 `needs_data`도 복구한다.
- **초기 제작과 정밀 정합.** 초기 제작은 있는 사진으로 가능한 만큼 형상과 배치를 만든다. 검증된 같은 배치의 실제 Capture가 있으면 같은 Scene으로 각 q의 Side/Wrist를 비교한다. Real/Sim은 기존 Scene을 Source로 보존하고 새로운 Pair와 기존 결과 비교를 이용한다. 단일 이미지 가설·부분 초안·시각 비교·독립 기하 검증·Native Pose·Physics·학습 적합성은 각각 별도로 기록한다.
- **정지와 재개.** Candidate가 보관하는 세션 ID와 동결 입력으로 공식 CLI 대화를 재개한다. 로컬 세션을 사용할 수 없을 때의 파일 복구와 `WORKLOG.md`, 실험 및 `feedback.json`도 유지한다. 이전 `needs_data`의 미처리 제출은 마지막 보관본과 실제 작업 파일의 SHA가 일치할 때만 다시 읽는다. Studio가 유효한 제출을 한 번도 받지 못했다면 작업 중 파일만으로 Scene 저장 성공을 표시할 수 없다. [세션 계약과 과거 실행 범위](agent-codex-session-resume.md)

## 4. 실제 auto_005에서 확인한 결과

원본 Project는 `scene-pickplace-colorblock`이다. 격리본은 기존 사진·작업 폴더·Project와 Library 파일을 읽어서 복사했다. 새 Asset 생성 능력을 시험하기 위해 모델을 다시 부르지 않았다.

| 실험 | 실제 결과 |
|---|---|
| 첫 보관 제출을 수정 전 구현에 전달 | Scene 19항목, 새 자산 연결 0, 초안 없음, `NEEDS_MORE_DATA` |
| 같은 첫 제출을 변경된 구현에 전달 | Scene 27항목과 자산 연결 8개. 당시 모든 모델 파일의 과거 버전이 개별 보관된 것은 아니므로 첫 제출 실험은 남아 있는 작업 파일 기준이다. |
| 마지막 보관 제출로 재개 | `attempt_002`의 SHA `7635f357a6875146a0e61cb43710c1bf0019a5f3acf6d42f0035a7358b697224`. Candidate 재열기 27항목, 자산 8개 연결. 원 작업 폴더에 실험 결과 8개가 있었다. 새 독립 비교 8뷰는 이 실험 수와 별도다. |
| 형상 및 출처 | 기존 로봇 19항목 외 책상, 작업면, 빨강·초록·파랑 블록, 컵 2개, 폼롤러. 두 컵 Instance의 Manifest SHA가 같아 8개 연결에 고유 SHA는 7개다. 격리본의 조회 가능한 자산 버전 수는 11에서 18이 됐다. |
| 실제 카메라 비교 | 휴대폰 사진 5장과 기존 Capture 4쌍이 기록된 제출. Builder가 같은 Scene을 640×480 Side 4장, Wrist 4장으로 MuJoCo에서 다시 렌더했다. 렌더별 q와 변환은 `metrics.json`에 있다. |
| 종료 및 원본 | 다음 온라인 턴 시작점에서 의도적인 Stop을 발생시켰다. 최종 `STOPPED`와 `scene_saved=true`가 함께 성립했다. 검사한 원본 Candidate·Project input/working·공용 자산의 기존 파일 2,073개 SHA가 실행 전후 같았다. |
| UI 재열기 | 별도의 격리본에서 실제 Qt Object Library와 Builder CLI로 `foam_roller/v002`를 열고 기존 버전을 새 테스트 Instance로 추가했다. Candidate를 다시 읽어 Manifest SHA를 대조했다. Qt offscreen이므로 모니터 표시와 OpenGL 프레임버퍼 화질은 미검증이다. |

[수정 전](../../workbench_runs/diagnostics/draft-publication-TeTTCs/red/result.json) · [첫 제출 복구](../../workbench_runs/diagnostics/draft-publication-TeTTCs/native/result.json) · [마지막 제출 재개 결과](../../workbench_runs/diagnostics/draft-publication-TeTTCs/final/result.json) · [Qt 재열기 기록](../../workbench_runs/diagnostics/draft-publication-TeTTCs/qt-reopen.json)

| 기존 Capture | Side RGB MAE / Edge IoU | Wrist RGB MAE / Edge IoU |
|---|---:|---:|
| 002 | 0.1450 / 0.0942 | 0.1839 / 0.0864 |
| 004 | 0.1849 / 0.0760 | 0.1400 / 0.0722 |
| 006 | 0.1535 / 0.0922 | 0.2012 / 0.0576 |
| 007 | 0.1545 / 0.0902 | 0.1859 / 0.0400 |

RGB MAE는 0–1 영상에서 낮을수록 색상 차이가 작고, Edge IoU는 높을수록 추출한 윤곽이 겹친다. 두 값 모두 배경·조명 영향을 받는다. 이 8장은 모두 제작에 사용된 뷰다. 독립 검증 Capture와 물체별 정답 Mask가 없어 mm 단위 위치 정확도, Wrist 광학 보정, 실제 접촉이나 집기 성공을 판정할 수 없다. 특히 007 Wrist의 윤곽 중첩은 0.0400이다. [비교 수치·카메라·q](../../workbench_runs/diagnostics/draft-publication-TeTTCs/final/scenes/scene-pickplace-colorblock/scratch/agent/auto_005/workspace/validations/review_001/comparison/metrics.json) · [Side 실사진과 렌더](../../workbench_runs/diagnostics/draft-publication-TeTTCs/final/scenes/scene-pickplace-colorblock/scratch/agent/auto_005/workspace/validations/review_001/comparison/previews/snapshot_4294c71c244141c3b7e262c3771b2ffe_snapshot_4294c71c244141c3b7e262c3771b2ffe_side/side_by_side.png) · [Wrist 실사진과 렌더](../../workbench_runs/diagnostics/draft-publication-TeTTCs/final/scenes/scene-pickplace-colorblock/scratch/agent/auto_005/workspace/validations/review_001/comparison/previews/snapshot_4294c71c244141c3b7e262c3771b2ffe_snapshot_4294c71c244141c3b7e262c3771b2ffe_wrist/side_by_side.png)

## 5. 변경 파일과 이유

경로를 줄인 제품 파일은 `real2sim_builder/src/real2sim_builder/` 아래에 있다. 아래 목록은 이 작업에서 변경한 책임을 기준으로 작성했다. 브랜치의 다른 미커밋 이력을 포함하지 않는다.

| 파일 | 반영한 변경 |
|---|---|
| `agent_workspace.py` | 입력의 외형·정합·평가 용도 분리, 선택적 런타임 탐지, 개별 자산·카메라·관계 검증, 최초/후속 초안·SHA 게시 및 재개, 반복 제출 판단, Agent 프롬프트·피드백과 비교 이미지 기록. 조기 종료 분기를 제거했다. |
| `project.py`, `evidence.py` | 필요한 Evidence 범위만 해석하고 외형 이미지에서 q·정합 근거를 제외한다. Memo 등 메타데이터를 열 때 관련 없는 Pair의 해석 실패에 묶이지 않게 했다. |
| `automation.py` | 원본 대조 후 Capture FK 적용, 구조 검사를 통과한 부분 초안의 기존 Review Export 경로 연결. |
| `rendering.py`, `validation.py` | 선택 시각 실험용 Visual 파생 Scene, 시점별 비교 실패 격리. 사용자 Stop은 그대로 전달한다. |
| `export.py` | 구조적 초안 Export의 제출 경로·서명·SHA 검증과 미승인 상태 기록. 실제로 획득하지 않은 정합 Evidence를 승인 값으로 사용하지 않는다. |
| `cli.py`, `ui_reconstruction.py` | 저장한 부분 결과의 CLI 종료 상태, 작업 중단/저장 상태·비교 건수·Native 사유 표시, 정밀 정합에서 이전에 본 Capture의 용도 구분. |
| `tests/test_agent_workspace.py`, `tests/test_reconstruction_ui.py` | 단일 사진, 외형 전용, 부분 Object·Camera 실패, Stop·소진·강제 종료·재개, 실제 Qt 선택 및 새로운 Capture 구분 등의 회귀를 검증한다. |
| `.agents/skills/verify-real2sim/{SKILL.md,scripts/check.py}` | 제작 검증의 QUICK과 RUNTIME에서 해당 기능을 선택하도록 정리했다. |

별도 Scene DB, 실행기, 단계별 모델 또는 자동 게시 파이프라인은 추가하지 않았다. Candidate 쓰기와 Library 등록, 기존 파일 원자적 교체, 공식 세션, 기존 Native Export를 사용한다.

**지침과 사용 문서.** 저장소 [AGENTS.md](../../AGENTS.md), [README](../../README.md), [Builder README](../../real2sim_builder/README.md), [실제 내부 Agent 지침](../../real2sim_builder/agent/WORKSPACE.md), [제작 기술 가이드](../../real2sim_builder/CODEX_SCENE_GUIDE.md), [제작 규칙](../../real2sim_builder/SCENE_RULES.md), [Auto Scene Fitting](../../real2sim_builder/AUTO_SCENE_FITTING.md), [UI 안내](../auto-reconstruction-ui.md), [코드 읽기](../codebase-guide/02-scene-reconstruction.md)에 현재 경계를 반영했다. 세션 이력 문서는 당시 실험 기록으로 유지한다.

## 6. 검증 범위와 재현

| 경우 | 실행 방법과 관찰 |
|---|---|
| 사진 한 장, 휴대폰 사진만, 보정·q 없음 | 임시 Project와 스크립트 제출. 첫 장면을 저장하고 다시 열었다. 유효한 제출 없이 자료만 요청하면 다음 턴에 제작 피드백이 전달됐다. |
| q 불일치·외형 전용·독립 평가 | 원본과 다른 q를 주입한 Capture가 FK를 설치하지 않음을 확인했다. 외형만 쓰는 한 장도 동결했고 잘못된 Mask는 정합에 포함되지 않았다. |
| 한 Object가 실패하거나 Collision·실측 증빙이 없음 | 실제 USDA에서 Collision을 뺀 합성 사례. 정상 Visual은 Project 버전으로 등록되고 없는 형상은 사유로 남았다. Native Export 실패와 Candidate 저장 성공을 동시에 확인했다. |
| Wrist 렌더 실패·잘못된 장착·심한 가림·악화 | 렌더 실패를 주입해 실제 Side 비교가 피드백에 남음을 확인했다. 잘못된 Wrist 장착은 초기 연결에서 해당 시점만 제외하고 정밀 정합에서 오류를 유지한다. 한 표면의 가림은 관측 검토로 기록된다. 악화된 후속 Scene은 보존하되 선택에서 제외하는 비교는 제어된 점수로 검증했다. |
| 강제 종료·소진·Stop·인증/재개 경계 | 게시 기록을 쓴 직후, Candidate 교체 전에 별도 테스트 프로세스를 `os._exit(71)`로 종료시켜 다음 실행에서 복구했다. 사용량 소진·네트워크 예외·Stop과 세션/파일 재개는 모의 CLI/세션으로 검사했다. 실제 계정 한도를 소비하거나 다른 계정으로 전환하지 않았다. |
| UI·Export·Sim | 실제 Qt 이벤트와 Backend 파일 재열기, 합성 Project의 Native Package 생성·검사, 실제 MuJoCo 비교. 실제 사용자 제출의 재생과 합성 테스트는 서로 다른 실험이다. |

재현에 사용한 명령이다. `D`는 이 작업의 격리 진단 디렉터리다. 재생할 때 `REPLAY_LABEL`에는 존재하지 않는 디렉터리 이름을 사용한다.

```bash
D=workbench_runs/diagnostics/draft-publication-TeTTCs
bash docs/evidence/builder/run_tests.sh \
  real2sim_builder/tests/test_agent_workspace.py \
  real2sim_builder/tests/test_fitting_checkpoint.py::test_agent_checkpoint_rejects_regression_in_a_comparison_capture \
  real2sim_builder/tests/test_builder_export.py::test_failed_export_and_stale_signature_never_publish \
  real2sim_builder/tests/test_object_assets.py::test_register_reuse_instances_remove_and_portable_export \
  real2sim_builder/tests/test_reconstruction_ui.py::test_real_sim_can_select_a_published_agent_scene_for_precision \
  -q --tb=short --junitxml="$D/product.xml"
REPLAY_LABEL=final bash docs/evidence/builder/run_tests.sh "$D/test_replay.py" -q --tb=short --junitxml="$D/final-replay.xml"
# 프로젝트의 기존 Builder Python 및 USD 라이브러리 환경에서 실행
"$R2S_PYTHON" -B .agents/skills/verify-real2sim/scripts/check.py --level quick agent-reconstruction
"$R2S_PYTHON" -B .agents/skills/verify-real2sim/scripts/check.py --level runtime agent-reconstruction
```

제품 집중 묶음 **34 passed**, 기존 사용자 제출의 격리 재생 **1 passed**. 검증 Skill의 QUICK **24 passed**, RUNTIME **9 passed**는 일부 같은 시험을 선택하므로 합산하지 않는다. 로그에는 변경 전 `needs_data` 결과 유실, q/FK 선반영, 잘못된 Wrist 장착이 모든 비교를 막은 재현을 남겼다. [집중 테스트](../../workbench_runs/diagnostics/draft-publication-TeTTCs/product.log) · [실제 제출 재생](../../workbench_runs/diagnostics/draft-publication-TeTTCs/final-replay.log) · [QUICK](../../workbench_runs/diagnostics/draft-publication-TeTTCs/skill-quick.log) · [RUNTIME](../../workbench_runs/diagnostics/draft-publication-TeTTCs/skill-runtime.log)

## 7. 남은 제약과 미검증 항목

- **온라인 Codex 신규 제작은 0회다.** 재생은 이미 있는 실제 Agent 작업을 제품 코드가 보존하고 평가하는지 검증한다. 임의의 새 사진 한 장으로 사실적인 3D를 매번 생성한다는 정확도 근거는 아직 없다.
- **부분 저장에는 실제로 사용할 수 있는 환경 형상과 일관된 Scene 구조가 필요하다.** JSON에 물체 이름만 쓰거나 원본 SHA가 다르거나 보호된 입력이 바뀐 경우에는 해당 제출을 승인할 수 없다. 읽을 수 있는 입력만으로 작업을 시작할 수 있는 것과 결과를 보장하는 것은 별개다.
- **정합 점수는 장면 완성도와 별개다.** 실제 `auto_005`에서 새 학습/검증 분할, 측정된 Wrist 외부 파라미터, 정답 Object Mask가 확보되지 않았다. 이번 결과로 그리퍼 위치나 블록의 3D 거리 정확도를 보증할 수 없다.
- **실행 가능성은 엔진마다 다르다.** 격리된 실제 제출은 MuJoCo Pose 비교까지 실행했다. 다음 Agent 턴에서 Stop했으므로 이 복구본의 최종 Review Export와 물리 검증은 `NOT_RUN`이다. 합성 Package의 MJCF·USD 검사 결과는 실제 Isaac Kit/PhysX, 실물 로봇, Mimic/DataGen/학습 성공의 증거가 아니다.
- **복구가 적용되는 경계가 있다.** Agent가 디스크에 유효한 제출을 썼거나 Builder가 초안을 게시한 뒤부터 복구할 수 있다. 입력 또는 후보가 바뀐 경우 수동 변경을 덮어쓰지 않는다. 실제 전원 차단에 따른 디스크 손상 및 다중 계정 온라인 대화 재개는 이번 실험 범위 밖이다.

실제 실행 결과·이미지·Qt 기록은 Git 제외 로컬 진단 폴더에 있다. 사용자 원본에 복구 결과를 소급 적용하거나 기존 Scene을 승인·게시하는 작업은 수행하지 않았다.
