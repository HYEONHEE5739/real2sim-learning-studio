# Agent Real2Sim Codex 세션 저장 및 재개

2026-11-26 · `feat/agent-real2sim` · Codex CLI `0.166.0`

Studio의 **이어서 실행**은 이제 Candidate에 묶인 Codex 대화 ID로 공식 `codex exec resume`을 호출한다. 동일한 작업 공간에서 Codex가 보존한 대화와 이전 도구 기록을 사용하고, Builder가 별도로 작성한 검토 피드백과 작업 파일도 가져온다. 합성 입력으로 실제 온라인 Codex에서 새 대화, 도구 실행 중 Stop, 같은 대화 재개를 검증했다.

## 공식 기능 조사와 선택

기존 Builder는 `--ephemeral`을 사용했다. 이 옵션은 Codex가 대화 기록 파일을 로컬에 저장하는 것을 막는다. 기존 Candidate의 작업 코드와 실험은 보존되지만 그 당시의 대화는 복구할 수 없다. 새 Workspace 실행에서 이 옵션을 제거했다. Codex가 전용 Home에 대화와 도구 기록을 저장하므로 해당 디렉터리도 작업 자료로 보호해야 한다. Builder는 Project에 대화 원문이나 인증을 복사하지 않는다. [CLI 옵션](https://developers.openai.com/codex/cli/reference#codex-exec) · 이전 Builder 설계 (`git show f37be8a:docs/reviews/agent-workspace-autonomy-2026-11-26.md`)

CLI는 지정 ID의 재개를 공식 지원한다. 0.166.0 소스는 명시된 ID를 내장 App Server의 `thread/resume`에 전달하고 현재 작업 경로와 승인·권한 설정을 제공한다. App Server를 직접 사용할 경우 스레드·턴과 이벤트를 따로 관리해야 한다. TypeScript SDK도 재개 인터페이스를 제공하지만 Python Builder에 추가 실행 환경이 필요하다. 이미 사용 중인 CLI로 저장과 재개를 연결했다. Builder의 계정과 사용량 조회는 기존 App Server 경로를 사용한다. [비대화형 재개](https://developers.openai.com/codex/noninteractive#resume-a-non-interactive-session) · [0.166.0 exec 구현](https://github.com/openai/codex/blob/rust-v0.166.0/codex-rs/exec/src/lib.rs) · [App Server](https://developers.openai.com/codex/app-server#threads) · [Codex SDK](https://developers.openai.com/codex/sdk)

## Candidate와 UI 수명주기

| 동작 | 처리 |
|---|---|
| **새로 생성** | 새 Candidate와 작업 공간에서 첫 영속 대화를 시작한다. CLI가 정규 UUID를 가진 `thread.started`를 보내면 `workspace/codex-session.json`을 원자적으로 기록한다. |
| **이어서 실행** | UUID, Codex Home, 작업 디렉터리, 동결 입력 지문을 대조한다. 일치하면 명시적인 ID로 재개한다. 이미 검증한 제출이 있으면 기존 검증·게시 경로를 재사용한다. |
| **중단** | 해당 CLI가 대화를 시작했다면 SIGINT를 먼저 전달한다. 0.166.0의 SIGINT 경로가 현재 턴에 공식 `turn/interrupt`를 요청한다. 저장 시간을 준 뒤 소유 프로세스 그룹을 정리한다. 후보에는 `STOPPED`를 남긴다. |
| **사용량 소진** | CLI의 구조화된 한도 오류를 감지하고 `PAUSED`를 기록한다. 사용자가 **이어서 실행**을 누르는 시점에 활성 계정으로 같은 ID를 다시 시도한다. |
| **계정 전환** | 기존 공식 `codex logout`과 `codex login`을 같은 Home에서 실행한다. 계정 전환과 Agent 실행은 인증 잠금으로 겹치지 않게 한다. 다음 **이어서 실행**에서 로컬 ID를 새로 활성화된 로그인으로 시도한다. 로그인 단계에서는 대화를 재개하지 않는다. |
| **Studio 종료 후 열기** | 이전 Candidate와 같은 로컬 Codex Home을 다시 선택한다. 실행 중인 창을 닫으면 기존 Stop 경로가 동작한다. Real/Sim은 기존의 Source·Capture·엔진 선택을 사용한다. |
| **세션이 없는 경우** | 이전 ephemeral 후보, 저장 Home·경로 변경, 손상된 세션 레코드, 또는 설치 CLI가 명시적으로 로컬 기록 부재를 보고한 경우에만 파일 복구 경로를 사용한다. 기존 작업 파일에서 새 대화를 시작한다. |
| **작업 파일로 복구** | 재개를 방해한 실패 뒤 UI 버튼 또는 CLI `--recover-from-files`로 선택한다. 기존 대화는 Codex Home에 보존하고, Builder 포인터는 새 스레드의 시작이 확인된 뒤에만 갱신한다. |

`resume --last`는 사용하지 않는다. 다른 ID가 돌아오면 작업을 중단하고 원래 바인딩을 보호한다. 명시적으로 로컬 기록이 없다고 판정할 때만 자동으로 한 번 새 대화를 시작한다. 사용량, 인증, 네트워크 또는 일반 서비스 오류에는 자동 새 대화가 실행되지 않는다. `WORKLOG.md`, `continuation.json`, `feedback.json`은 세션 자체의 복구가 어려울 때와 Builder가 지난 턴 이후 남긴 정보에 모두 유용하다. 해당 방식은 UI와 시도별 `runtime.json`의 재개 모드로 확인할 수 있다.

새 영속 세션의 기록은 Builder의 기본 `~/.local/share/real2sim-builder/codex` 또는 `REAL2SIM_CODEX_HOME` 아래에 Codex가 소유한다. Agent 도구로부터 인증 파일과 원본 세션 디렉터리를 차단한다. 계정 바꾸기 뒤 **이어서 실행**을 누르면 기존 대화가 현재 공식 로그인으로 추론에 사용될 수 있다. 홈의 기록은 계정·장치 간 클라우드 동기화에 의존하지 않는다. 컴퓨터를 재시작한 경우에도 해당 Home과 작업 경로가 유지돼야 한다. 전원 차단 직전 저장하지 못한 도구 출력은 복구가 보장되지 않는다.

## 계정 전환의 지원 범위

설치 버전의 CLI와 로컬 App Server는 저장된 ID를 같은 로컬 Home에서 조회하고 재개할 수 있다. 로컬 기록의 존재와 새 로그인으로 온라인 턴을 시작할 권한은 별개다. OpenAI 공식 문서는 CLI 재개와 인증을 각각 설명하고, 외부 로그인 계정으로 바꾼 뒤 기존 대화 및 모든 서버 컨텍스트가 권한과 관계없이 재사용된다는 보장을 제공하지 않는다. App Server 문서에는 저장된 스레드와 활성 모델 제공자가 다를 때 재개가 거부되는 동작도 명시돼 있다. [공식 인증](https://developers.openai.com/codex/auth) · [App Server 스레드와 제공자](https://developers.openai.com/codex/app-server#threads)

로컬 검증에서는 이번에 생성한 합성 스레드의 기록 파일 하나를 인증이 없는 별도 Home에 복사했다. 실제 App Server `thread/read`가 동일 ID의 메타데이터를 읽었으며 해당 격리 Home의 공식 `logout` 이후에도 ID 조회가 가능했다. 이 복사 실험에서는 턴 페이지가 복원되지 않았다. 원래 Home에서의 세 턴 기록과 온라인 대화 재개는 별도로 확인했다. 실제 두 번째 ChatGPT 계정으로 로그인해 온라인 재개를 시도하는 검증, 실제 한도 초기화 후 재개, 실제 OS 재부팅은 이번에 수행하지 않았다. 실제 서비스가 새 계정을 거절하면 기존 기록과 Candidate를 유지하고 오류를 표시한다.

## 검증 결과

| 증거 | 결과 |
|---|---|
| 실제 CLI와 공식 로그인, 독립 합성 대화 | 첫 프로세스 종료 뒤 두 번째 프로세스의 `exec resume <id>` 성공. 재개 프롬프트에 포함하지 않은 이전 대화의 합성 표식을 정확히 출력했다. |
| 실제 Builder 실행 함수와 공식 CLI, 합성 Workspace | 새 스레드로 합성 제출을 완료했다. 두 번째 턴의 도구 실행 도중 Stop을 요청했다. 이후 같은 ID로 세 번째 턴을 열어 최초 표식을 저장했다. 표식의 입력 파일을 첫 턴 뒤 제거한 상태였다. |
| 실제 App Server | 원래 Home에서 같은 ID의 세 턴을 조회했다. 완료·중단·완료 상태와 명령 도구 항목이 포함됐다. |
| 실제 CLI의 로컬 기록 부재 | 인증이 없는 새 Home에서 존재하지 않는 합성 UUID로 재개했다. 0.166.0의 `no rollout found`를 Builder가 `SESSION_NOT_FOUND`로 분류했다. |
| 합성·모의 제어 테스트 | 한도 오류, 중단 후 같은 ID, 같은 Home에서 계정 값 변경, Home 변경, 명시적인 파일 복구, CLI의 다른 ID 반환, 인증 오류 시 무단 대체 방지와 Qt의 복구 버튼을 확인했다. |
| 관련 pytest | Builder Workspace, Codex 실행기, Qt, Pair CLI 집중 테스트 57개가 통과했다. |
| `verify-real2sim` | Agent Reconstruction QUICK 24개, Reconstruction RUNTIME 5개, Precision Alignment RUNTIME 3개가 통과했다. RUNTIME은 합성 Fixture와 대역 Agent를 사용해 Native 렌더·저장 및 정밀 정합 연결을 실행했다. |

집중 pytest와 Skill은 같은 테스트를 일부 실행한다. 실제 온라인 검증은 세션의 연속성을 대상으로 했다. 사용자 Scene을 새로 제작하거나 실제 Capture를 정합하는 검증은 이번에 실행하지 않았다.

검증 중 사용한 라이브 대화는 실험용 표식과 도구 호출만 포함했다. 기존 사용자 사진·Scene이나 원본 자산은 전달하지 않았다. 실제 시험 요약과 정제된 이벤트는 로컬 `/tmp/r2s-session-live-r1gokpcp/`, `/tmp/r2s-workspace-session-live-x4wvyl4u/`, `/tmp/r2s-live-missing-rollout-cdxh_qr5/`에 있다.

```bash
bash docs/evidence/builder/run_tests.sh -q --tb=short \
  real2sim_builder/tests/test_agent_workspace.py \
  real2sim_builder/tests/test_codex_cli.py \
  real2sim_builder/tests/test_reconstruction_ui.py \
  real2sim_builder/tests/test_pair_cli.py

"$R2S_PYTHON" -B .agents/skills/verify-real2sim/scripts/check.py agent-reconstruction
"$R2S_PYTHON" -B .agents/skills/verify-real2sim/scripts/check.py --level runtime agent-reconstruction
"$R2S_PYTHON" -B .agents/skills/verify-real2sim/scripts/check.py --level runtime precision-alignment
git diff --check
```

## 변경 위치

- [agent_workspace.py](../../real2sim_builder/src/real2sim_builder/agent_workspace.py)는 Candidate 세션 바인딩과 실행·복구를 담당한다.
- [codex_cli.py](../../real2sim_builder/src/real2sim_builder/codex_cli.py)는 공식 시작 이벤트, ID 검증, 저장 스레드 부재와 오류 분류 및 유예 중단을 처리한다.
- [ui_reconstruction.py](../../real2sim_builder/src/real2sim_builder/ui_reconstruction.py), [cli.py](../../real2sim_builder/src/real2sim_builder/cli.py), [automation.py](../../real2sim_builder/src/real2sim_builder/automation.py)는 UI와 CLI의 동일 Candidate 재개·파일 복구를 연결한다.
- 기존 [사용 안내](../../real2sim_builder/AUTO_SCENE_FITTING.md), [Studio 버튼](../auto-reconstruction-ui.md), [Agent 지침](../../real2sim_builder/agent/WORKSPACE.md), [검증 절차](../../.agents/skills/verify-real2sim/SKILL.md)를 갱신했다.

Object Library, Master Scene, Candidate의 승인 규칙과 MuJoCo·Isaac Export를 유지했다. 원본 사용자 데이터와 Git Index는 변경하지 않았다.
