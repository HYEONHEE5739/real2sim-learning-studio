# 내 Agent 스킬 목록

2026-12-07 기준으로 이 저장소, 사용자 스킬 폴더, Codex 시스템 폴더, 플러그인 캐시에 있는 `SKILL.md`를 확인했다. **총 148개 중 119개가 이 Codex 세션에 표시된다.** 나머지 29개는 디스크에서 확인했으며 아래에 **세션 미표시**로 표시했다. 이 목록은 확인 당시의 세션 기준이다.

| 출처 | 전체 | 세션 표시 | 위치 |
| --- | ---: | ---: | --- |
| 이 프로젝트 | 1 | 1 | [`.agents/skills/`](../.agents/skills/) |
| 사용자 공용 | 95 | 88 | `~/.agents/skills/` |
| Codex 시스템 | 6 | 4 | `~/.codex/skills/.system/` |
| 플러그인 캐시 | 46 | 26 | `~/.codex/plugins/cache/openai-curated-remote/` |
| **합계** | **148** | **119** | |

## 요청에 쓰는 방법

스킬을 지정하고 싶으면 요청에 `$스킬이름`을 넣는다. 플러그인은 표에 나온 `플러그인:스킬이름` 전체를 쓴다. 외부 서비스가 필요한 스킬은 해당 계정 연결과 접근 권한이 필요하다.

| 하고 싶은 일 | 요청 예시 |
| --- | --- |
| Real2Sim 변경 검증 | `$verify-real2sim으로 캡처 변경과 관련된 집중 테스트만 실행해 줘` |
| 특정 커밋 이후 리뷰 | `$code-review로 f3caf6c 이후 변경을 읽기 전용으로 리뷰해 줘` |
| 재현하기 어려운 버그 조사 | `$diagnosing-bugs로 Native 재개 오류를 재현하고 원인을 찾아 줘` |
| 코드 정리 | `$code-simplification으로 기존 동작을 보존하며 이 모듈을 정리해 줘` |
| 큰 작업을 단계별로 계획 | `$gsd-plan-phase로 이번 단계의 작업과 완료 기준을 정리해 줘` |
| 프로젝트 문서 갱신 | `$gsd-docs-update로 현재 코드와 문서가 어긋난 부분을 찾아 정리해 줘` |

## 이 프로젝트 전용

| 스킬 | 언제 쓰나 |
| --- | --- |
| `verify-real2sim` | Agent 제작·정합, Workbench Capture, Native 시뮬레이션과 Export 변경을 저장된 증거와 집중 테스트로 확인한다. 기본은 QUICK이며 필요한 기능의 RUNTIME만 골라 실행할 수 있다. [스킬 원문](../.agents/skills/verify-real2sim/SKILL.md) |

프로젝트의 자동 테스트는 오프라인 `check.py`로 실행한다. 전체 회귀 테스트는 명시적으로 요청한 경우에 실행한다. [저장소 지침](../AGENTS.md#지침과-검증)

## 사용자 공용 개발 스킬

각 스킬의 원문은 `~/.agents/skills/<스킬>/SKILL.md`에서 찾을 수 있다.

| 스킬 | 언제 쓰나 |
| --- | --- |
| `api-and-interface-design` | REST·GraphQL·모듈 경계와 공개 타입 계약을 설계한다. |
| `ask-matt` | 어떤 엔지니어링 스킬이나 작업 흐름을 쓸지 고른다. **세션 미표시** |
| `code-review` | 특정 커밋·브랜치·태그 기준으로 변경분이 저장소 표준과 요구사항을 충족하는지 리뷰한다. |
| `code-simplification` | 동작을 보존하며 함수와 모듈의 중첩·복잡도를 줄인다. |
| `codebase-design` | 책임을 나누고 테스트하기 쉬운 모듈 경계와 인터페이스를 찾는다. |
| `context-engineering` | 새 세션의 프로젝트 맥락, 에이전트 규칙과 구성 파일을 정리한다. |
| `deprecation-and-migration` | 구형 기능과 데이터·API의 단계적 전환 및 호환성을 설계한다. |
| `diagnosing-bugs` | 재현과 가설 검증을 반복해 난해한 버그나 성능 저하의 원인을 찾는다. |
| `documentation-and-adrs` | 구현과 설계 결정의 이유를 문서 또는 ADR로 남긴다. |
| `domain-modeling` | 프로젝트 도메인 용어, 개념 관계, 용어집을 정리한다. |
| `find-skills` | 필요한 기능을 수행하는 스킬을 찾거나 설치할 후보를 확인한다. |
| `grill-me` | 질문을 이어가며 계획이나 설계의 빈틈을 드러낸다. **세션 미표시** |
| `grill-with-docs` | 설계 질문을 진행하고 합의한 용어와 결정을 용어집·ADR에 남긴다. **세션 미표시** |
| `grilling` | 계획·의사결정의 가정을 질문으로 검토하고 선택지를 좁힌다. |
| `implement` | 기존 명세나 티켓을 기준으로 구현한다. **세션 미표시** |
| `incremental-implementation` | 큰 변경을 작고 검증 가능한 단위로 나눠 구현한다. |
| `research` | 신뢰할 만한 일차 자료를 조사하고 결과를 저장소 Markdown으로 정리한다. |
| `setup-matt-pocock-skills` | 저장소의 이슈 추적기, 분류 라벨과 도메인 문서 위치를 구성한다. **세션 미표시** |
| `source-driven-development` | 공식 문서와 출처를 확인해 라이브러리 사용과 구현 결정을 검증한다. |
| `spec-driven-development` | 새 기능의 요구사항, 범위와 완료 기준을 구현 전에 문서화한다. |
| `test-driven-development` | 실패 테스트 → 구현 → 정리 순서로 기능이나 버그 수정의 동작을 증명한다. |
| `to-spec` | 논의한 내용을 명세로 정리해 설정된 이슈 추적기에 게시한다. **세션 미표시** |
| `to-tickets` | 명세·계획을 서로의 선행 의존성이 명시된 작업 티켓으로 나눈다. **세션 미표시** |

## GSD 작업 관리 스킬

72개가 이 세션에 표시된다. 각 스킬의 원문은 `~/.agents/skills/gsd-*/SKILL.md`에서 찾을 수 있다. GSD에서 *Phase*는 마일스톤을 이루는 작업 단계, *UAT*는 사용자 관점의 인수 검증을 뜻한다.

### 시작, 탐색, 설계

| 스킬 | 언제 쓰나 |
| --- | --- |
| `gsd-new-project` | 새 프로젝트의 목표와 요구사항을 수집하고 `PROJECT.md`를 만든다. |
| `gsd-onboard` | 기존 저장소를 파악하고 문서·계획을 연결해 GSD 작업을 시작한다. |
| `gsd-new-milestone` | 다음 마일스톤 목표를 정하고 요구사항 계획을 연다. |
| `gsd-spec-phase` | 한 단계에서 제공할 내용과 모호한 부분을 정리해 `SPEC.md`를 만든다. |
| `gsd-discuss-phase` | 구현 전 질문을 통해 해당 단계의 요구사항과 선호를 수집한다. |
| `gsd-explore` | 아이디어를 질문으로 검토해 다음 조사·계획으로 연결한다. |
| `gsd-capture` | 아이디어, 작업과 메모를 적절한 계획 위치에 저장한다. |
| `gsd-spike` | 짧은 실험이나 프로토타입으로 기술적 불확실성을 줄인다. |
| `gsd-sketch` | 빠르게 버릴 수 있는 HTML 목업으로 UI 아이디어를 살펴본다. |
| `gsd-mvp-phase` | 최소 흐름을 처음부터 끝까지 보여 주는 MVP 작업 범위를 정한다. |
| `gsd-ui-phase` | 프론트엔드 단계의 디자인 계약을 `UI-SPEC.md`로 정리한다. |
| `gsd-ai-integration-phase` | AI 기능의 설계·통합 계약을 `AI-SPEC.md`로 정리한다. |
| `gsd-plan-phase` | 단계별 `PLAN.md`를 작성하고 계획과 검증 기준을 대조한다. |
| `gsd-plan-review-convergence` | 여러 AI 리뷰에서 발견된 계획 문제를 해소하며 계획을 다시 검토한다. |
| `gsd-review` | 외부 AI CLI에 계획의 교차 리뷰를 요청한다. |
| `gsd-ultraplan-phase` | Claude Code 클라우드에서 단계를 계획하고 브라우저 리뷰 후 결과를 가져온다. 베타 기능이다. |

### 실행, 진행 상황, 재개

| 스킬 | 언제 쓰나 |
| --- | --- |
| `gsd-execute-phase` | 단계 안의 계획들을 의존성 순서에 맞춰 실행한다. |
| `gsd-autonomous` | 남은 단계의 논의·계획·실행을 연속해서 진행한다. |
| `gsd-fast` | 간단한 작업을 추가 계획이나 하위 에이전트 없이 바로 처리한다. |
| `gsd-quick` | 작은 작업을 상태 기록과 개별 커밋 단위로 처리한다. |
| `gsd-quick-batch` | 서로 다른 작은 작업을 묶어서 계획·실행·통합한다. |
| `gsd-next` | 프로젝트 상태를 확인해 다음 GSD 작업으로 연결한다. |
| `gsd-progress` | 전체 진행률, 막힌 단계와 다음 작업을 확인한다. |
| `gsd-manager` | 여러 작업 단계를 한 터미널에서 관리한다. |
| `gsd-pause-work` | 작업 도중 중단할 때 재개에 필요한 상태와 맥락을 남긴다. |
| `gsd-resume-work` | 이전 세션에서 남긴 맥락을 불러와 작업을 재개한다. |
| `gsd-thread` | 여러 세션에 걸친 작업 주제와 맥락을 관리한다. |
| `gsd-workstreams` | 병렬 작업 흐름을 만들고 전환·진행 확인·완료를 관리한다. |
| `gsd-workspace` | 격리된 GSD 작업 공간을 생성·조회·정리한다. |
| `gsd-phase` | 로드맵에서 단계 추가·삽입·삭제·수정을 관리한다. |
| `gsd-review-backlog` | 대기 중인 작업을 검토하고 현재 마일스톤으로 올릴 항목을 고른다. |
| `gsd-inbox` | 열린 GitHub 이슈와 PR을 프로젝트 템플릿·기여 기준에 따라 분류한다. |

### 코드 검토, 테스트, 원인 분석

| 스킬 | 언제 쓰나 |
| --- | --- |
| `gsd-code-review` | 한 단계의 변경분을 버그, 보안, 코드 품질 관점에서 읽는다. |
| `gsd-debug` | 재현 결과와 가설을 기록하며 여러 세션에서 체계적으로 디버깅한다. |
| `gsd-forensics` | 이미 실패한 GSD 실행을 역추적해 실패 원인을 분석한다. |
| `gsd-audit-fix` | 감사에서 문제를 찾고 분류한 뒤 수정·테스트·커밋으로 이어간다. |
| `gsd-audit-milestone` | 마일스톤을 보관하기 전에 원래 목표의 충족 여부를 감사한다. |
| `gsd-audit-uat` | 여러 단계에 걸쳐 남아 있는 인수 검증과 확인 항목을 조사한다. |
| `gsd-secure-phase` | 완료한 단계에서 위협 대응이 계획대로 반영됐는지 검증한다. |
| `gsd-eval-review` | AI 기능의 평가 범위를 점검하고 보완 계획을 `EVAL-REVIEW.md`에 작성한다. |
| `gsd-ui-review` | 구현된 프론트엔드를 시각·사용성 기준으로 검토한다. |
| `gsd-verify-work` | 사용자와 구현 기능을 하나씩 확인하며 인수 검증을 진행한다. |
| `gsd-validate-phase` | 완료된 단계에서 빠진 검증과 커버리지를 찾아 보완한다. |
| `gsd-add-tests` | 완료 단계의 구현과 인수 기준을 바탕으로 테스트를 추가한다. |

### 문서, 지식, 배포 준비

| 스킬 | 언제 쓰나 |
| --- | --- |
| `gsd-map-codebase` | 코드 구조를 조사해 `.planning/codebase/`에 정리한다. |
| `gsd-graphify` | 코드·프로젝트 지식 그래프를 만들고 검색한다. |
| `gsd-ingest-docs` | 기존 ADR·PRD·명세를 읽어 GSD 계획 문서에 반영한다. |
| `gsd-import` | 외부 계획을 가져오면서 프로젝트 결정과 충돌하는 부분을 점검한다. |
| `gsd-docs-update` | 실제 코드와 맞춰 프로젝트 문서를 만들거나 갱신한다. |
| `gsd-extract-learnings` | 완료된 단계에서 결정, 반복 패턴과 교훈을 추출한다. |
| `gsd-mempalace-capture` | 단계 산출물과 결정 사항을 MemPalace에 저장한다. |
| `gsd-mempalace-recall` | 새 계획에 필요한 기존 결정과 교훈을 MemPalace에서 찾는다. |
| `gsd-milestone-summary` | 마일스톤 결과를 팀 온보딩·검토용으로 요약한다. |
| `gsd-complete-milestone` | 완료된 마일스톤을 보관하고 다음 버전을 준비한다. |
| `gsd-cleanup` | 완료한 마일스톤의 누적 단계 폴더를 보관한다. |
| `gsd-pr-branch` | PR용 브랜치에서 GSD 계획 산출물 커밋을 제외해 정리한다. |
| `gsd-ship` | 검증을 거친 변경의 PR 생성, 리뷰, 병합 준비를 진행한다. |
| `gsd-undo` | 단계나 계획의 커밋을 의존성을 점검한 뒤 Git revert로 되돌린다. |

### 설정, 상태, 통합 진입점

| 스킬 | 언제 쓰나 |
| --- | --- |
| `gsd-config` | 작업 흐름 옵션, 연동과 모델 프로필을 구성한다. |
| `gsd-settings` | GSD 실행 토글과 모델 프로필을 설정한다. |
| `gsd-surface` | 스킬 노출 프로필을 조회하거나 표시 범위를 바꾼다. |
| `gsd-profile-user` | 개발자 작업 선호 프로필을 만들고 도구에서 발견할 수 있게 기록한다. |
| `gsd-health` | 계획 디렉터리의 상태를 점검하고 요청 시 복구한다. |
| `gsd-stats` | 단계·계획·요구사항 수, Git 기록과 일정 통계를 확인한다. |
| `gsd-help` | GSD 명령과 사용법을 확인한다. |
| `gsd-update` | GSD 업데이트와 변경 이력을 확인한다. |
| `gsd-ns-context` | 맥락 파악 작업을 코드 맵, 그래프, 문서, 교훈 검색으로 연결한다. |
| `gsd-ns-ideate` | 아이디어 작업을 탐색, 기록, 목업, 실험, 명세로 연결한다. |
| `gsd-ns-manage` | 설정, 작업 공간, 병렬 작업, 세션 맥락, PR 관리로 연결한다. |
| `gsd-ns-project` | 프로젝트·마일스톤 관리, 감사, 요약으로 연결한다. |
| `gsd-ns-review` | 코드 리뷰, 디버깅, 감사, 보안·평가·UI 검토로 연결한다. |
| `gsd-ns-workflow` | 단계 논의, 계획, 실행, 검증과 진행 확인으로 연결한다. |

## Codex 시스템 스킬

| 스킬 | 언제 쓰나 |
| --- | --- |
| `create-statusline` | Codex CLI 터미널 하단에 표시할 MCP 상태 줄을 구성한다. **세션 미표시** |
| `imagegen` | 새 이미지, 사진 스타일 시안, 텍스처를 생성하거나 첨부 이미지를 편집한다. |
| `openai-docs` | Codex·ChatGPT Work 사용법과 설정을 확인하거나 첫 OpenAI API 연결을 돕는다. |
| `review-agent` | 지정한 코드 변경을 읽기 전용으로 검토하고 수정 가능한 결함을 찾는다. **세션 미표시** |
| `skill-creator` | 새 Agent 스킬과 보조 자료를 작성하거나 기존 스킬을 개선한다. |
| `skill-installer` | 설치 가능한 스킬을 확인하거나 지정한 스킬을 설치한다. |

## 세션에 표시되는 플러그인 스킬

### Notion

| 스킬 | 언제 쓰나 |
| --- | --- |
| `notion:notion-build-my-engineering-wiki` | 기술 문서와 프로젝트 자료로 엔지니어링 위키를 만든다. |
| `notion:notion-create-my-team-handbook` | 팀 기준, FAQ, 정책과 업무 절차를 핸드북으로 모은다. |
| `notion:notion-database-designer` | 업무에 맞는 추적기 데이터베이스와 속성·뷰를 설계한다. |
| `notion:notion-knowledge-capture` | 대화·결정·메모를 재사용할 수 있는 Notion 문서로 기록한다. |
| `notion:notion-meeting-prep` | 회의 배경 자료, 안건과 참석자용 사전 읽을거리를 준비한다. |
| `notion:notion-organize-my-semester` | 수업, 과제, 시험 일정과 학기 자료를 한곳에 정리한다. |
| `notion:notion-plan-marketing-campaigns` | 캠페인 목표, 채널, 일정, 담당과 추적 계획을 잡는다. |
| `notion:notion-research-documentation` | 여러 자료를 조사해 근거와 출처가 있는 Notion 보고서를 만든다. |
| `notion:notion-set-up-my-project` | 프로젝트 홈, 주요 문서와 초기 작업 추적 기반을 구성한다. |
| `notion:notion-setup` | Agent가 사용할 기본 Notion 공간과 설정을 준비한다. |
| `notion:notion-spec-to-implementation` | 제품·기술 명세를 구현 계획, 연결된 작업과 진행 추적으로 전환한다. |
| `notion:notion-weekly-project-digest` | 프로젝트 작업과 결정을 모아 주간 진행·위험·차단 사항을 요약한다. |

### Pages, Gamma, Sites, 시각화, Pets

| 스킬 | 언제 쓰나 |
| --- | --- |
| `pages:maintain-space` | 새 근거를 반영해 기존 Page나 Space를 갱신한다. |
| `pages:manage-schedules` | Space의 예약 작업을 조회하고 추가·갱신·삭제를 관리한다. |
| `pages:organize-space` | Space 안의 항목을 정리하고 배치·구성을 바꾼다. |
| `pages:page-comments` | Page 등 산출물 댓글에 들어온 요청을 확인하고 원래 스레드에서 처리한다. |
| `pages:write-page` | ChatGPT Page를 새로 작성하거나 기존 Page를 수정한다. |
| `app-698a098735908191989f5788d7ee317e:revise-deck` | 기존 Gamma 덱에서 지정한 슬라이드만 수정한다. |
| `app-698a098735908191989f5788d7ee317e:setup` | Gamma 연결과 기본 설정을 구성한다. |
| `sites:sites` | Sites에서 웹사이트를 만들거나 수정하고 게시·호스팅을 관리한다. |
| `sites:sites-remix` | 지정한 기존 Sites 사이트를 바탕으로 별도 버전을 만든다. |
| `visualize:visualize` | 대화 안에서 비교표, 차트, 지도, 시뮬레이션과 상호작용형 도구를 만든다. |
| `plugin-management:plugin-management` | 플러그인 기능·권한·연결 상태를 조사하고 설정을 돕는다. |
| `work-pets:create-pet` | ChatGPT Work용 새 애니메이션 Pet 또는 마스코트를 제작한다. |
| `work-pets:pets` | 기존 Pet을 확인·선택·다운로드·삭제한다. |
| `work-pets:update-pet` | 기존 Pet의 외형, 애니메이션이나 이름을 검토하고 수정한다. |

## 플러그인 캐시에서 확인한 문서 템플릿

`openai-templates/0.1.1/skills/`의 20개가 해당한다. 아래 템플릿은 모두 **세션 미표시**다.

| 스킬 | 산출물 |
| --- | --- |
| `artifact-template-analytics-dashboard` | 획득·참여·유지와 전환 지표를 보는 분석 스프레드시트 |
| `artifact-template-business-review` | 성과·KPI·우선순위를 검토하는 사업 발표 자료 |
| `artifact-template-design-report` | 디자인의 근거, 발견과 시사점을 정리한 문서 |
| `artifact-template-experiment-analysis` | 가설·방법·결과·해석을 정리하는 실험 분석 문서 |
| `artifact-template-financial-budget` | 예산 계획, 실적, 편차와 시나리오 예측 스프레드시트 |
| `artifact-template-investment-committee-memo` | 투자 논리, 근거와 위험을 정리한 위원회 메모 |
| `artifact-template-legal-memorandum` | 쟁점과 사실관계, 검토 의견을 담는 법률 메모 |
| `artifact-template-market-trends-report` | 시장·산업 동향과 근거를 전달하는 발표 자료 |
| `artifact-template-minimal-letterhead` | 발신인·수신인과 본문을 담는 비즈니스 서신 |
| `artifact-template-operating-calendar` | 연간·월간 운영 일정과 주요 마일스톤 표 |
| `artifact-template-operating-review` | 주간 운영 실적과 팀별 상태를 공유하는 발표 자료 |
| `artifact-template-project-kickoff` | 목표·범위·역할·일정을 정렬하는 프로젝트 시작 발표 자료 |
| `artifact-template-project-tracker` | 담당자, 우선순위, 상태와 마감일을 관리하는 작업 스프레드시트 |
| `artifact-template-sales-pipeline` | 영업 기회, 단계, 확률, 거래 규모와 예측을 추적하는 표 |
| `artifact-template-simple-dark-mode` | 어두운 배경과 단순한 구성을 사용하는 발표 자료 |
| `artifact-template-simple-light-mode` | 밝은 배경과 넓은 여백을 사용하는 발표 자료 |
| `artifact-template-strategy-memorandum` | 선택지, 판단 근거, 위험과 일정이 담긴 전략 메모 |
| `artifact-template-system-design` | 요구사항, 시스템 구성, 데이터 흐름과 API를 담는 설계 문서 |
| `artifact-template-team-alignment` | 팀 목표, 역할과 우선순위를 합의하기 위한 발표 자료 |
| `artifact-template-three-statement-forecast` | 손익·재무상태·현금흐름을 통합한 재무 예측 스프레드시트 |
