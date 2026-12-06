# Robot Learning Workbench Phase 1~5 검증 기록

`/tmp/`에 있던 검증 산출물 17개를 단계별로 보존했다. 요청 목록에서 미존재하거나 용량 제한으로 제외된 파일은 0개다. 이 문서는 기존 결과를 요약하며, 이번 보존 작업에서 시뮬레이션과 실물 시험을 다시 실행하지 않았다.

| 단계 | 해결한 문제 | 보존된 검증 결과 | 검증 범위 |
| --- | --- | --- | --- |
| 1 · 랜덤 배치 | 재배치 대상의 이전 위치가 다음 배치 후보를 가리던 문제 | 빨간 블록의 3×3 격자 점유가 7/9칸에서 9/9칸으로 확대 | 동일 조건에서 수정 전후 각각 120회 MuJoCo 배치 |
| 2 · 진행 집계와 Curation | 환경별 시도 집계 확인, 평가 기록 분석, 파생 데이터의 Train/Val 누수 방지 | Source 10개 에피소드에서 읽기 오류 0건. Datagen 50개는 Train 34개, Val 16개 | 보존된 JSON은 Source 품질과 기록된 Source 계보 기반 분할을 검증 |
| 3 · 6축 Real Eval 및 계측 | P2 적용 6축 정책 실행에 승인·안전 게이트를 추가하고 지연과 실험 출처를 기록 | 30 Hz 기준 제어 주기 마감 초과가 MuJoCo 2/6회, Isaac Lab 6/6회 | 짧은 Native Sim Eval 계측과 상태 차이 비교. 실물 자율 구동 미실행 |
| 4 · ROS 2 | Native 에피소드의 ROS 2 변환, rosbag2 기록·재생, RViz2 확인 경로 제공 | 관절과 Side/Wrist 영상 각 60/60프레임, 최대 기록 시차 0 ms, TF 4/4 연결 | 저장된 Sim 에피소드 1개를 재생 |
| 5 · 관절 응답 식별 | 저속 시험 궤적과 동일 시간축의 응답 비교로 유효 지연·추종 오차를 추정 | `shoulder_pan` 합성 지연 추정 81.94~82.03 ms | 합성 피드백과 MuJoCo 재생 비교. 실물 SysID 미실행 |

## Phase 1 · 빨간 블록 시작 위치 분포

기존 배치에서는 아직 이동하지 않은 초록·파랑 블록의 Scene 초기 위치를 피해야 했다. 진단 이미지에서 빨간 블록이 놓일 수 있던 영역은 전체 빨간 블록 후보 영역의 **32%**였고, 저장된 에피소드 10개의 시작 위치가 표시돼 있다. 새 배치에서는 이번에 옮길 물체의 이전 위치를 점유 검사에서 먼저 빼고, 새로 정한 위치와 고정 물체를 기준으로 간격을 검사한다. [수정 전 위치 진단](phase1/red-start-positions.png)

`refit_001-cup-ids`의 작업판 로컬 XY에서 수정 전후 각각 120개 시작 위치를 비교했다. 가장 많이 선택된 칸의 표본은 **42개 → 19개**, 빈 칸은 **2개 → 0개**였다. 9칸 점유는 이 표본에서 확인한 공간 커버리지다. [수정 전후 분포](phase1/red-spawn-distribution.png)

## Phase 2 · 진행 집계, Curation, 데이터 품질과 분할

Annotation·Datagen·Sim Eval의 시도 집계를 전체와 환경별로 확인하고, Native 평가 기록을 Curation에서 분석할 수 있게 했다. 보존본에는 품질 점검, 분할 결과, 변경 파일 목록을 담았다. [변경 파일 목록](phase2/changed-files.txt)

| 검사 | 결과 | 근거 |
| --- | --- | --- |
| Source 데이터 품질 | 10개 에피소드, 총 3,355프레임. 에피소드당 301~380프레임, 중앙값 330.5프레임. 읽기 실패·비유한 값·관절 시간축 누락·중복은 각 0건. 관절 명령 포화 플래그가 기록된 프레임은 2,603개 | [source-quality.json](phase2/source-quality.json) |
| Train/Val 분할 | Datagen 50개를 기록된 원본 에피소드와 수집 세션의 연결 성분 3개로 묶었다. Seed 7, 목표 Train 80%, 실제 Train 34개(68%), Val 16개(32%) | [red_to_cup_50-split.json](phase2/red_to_cup_50-split.json) |

포화는 읽기 전용 품질 보고서에서 관찰한 값이다. 영상 타임스탬프는 저장 시계 기준이며 실물 카메라 수신 시차는 이 자료에서 확인할 수 없다. Train 비율은 기록된 계보를 그룹 단위로 보존한 결과다.

## Phase 3 · 6축 Real Eval 안전 게이트와 추론 지연

명시적 운영자 승인, 초기 자세 램프, 관절 한계와 스텝 변화량 제한, 타임아웃·중단 처리를 6축 자율 실행에 연결했다. 보존된 벤치마크는 엔진당 6개 Native Sim Eval 제어 주기이며 그중 모델 forward는 각각 2개다. 지연은 ms, VRAM은 MB다.

| 엔진 | 전체 제어 주기 p50 / p95 | 모델 forward p50 / p95 | 명령 전달 p50 | 33.33 ms 마감 초과 | PyTorch 최대 VRAM | 원본 지표 |
| --- | ---: | ---: | ---: | ---: | ---: | --- |
| MuJoCo | 29.99 / 920.26 | 708.79 / 722.54 | 2.21 | 2/6 | 미기록 | [MuJoCo benchmark](phase3/mujoco/inference_benchmark.json) |
| Isaac Lab | 138.37 / 1363.42 | 683.55 / 698.43 | 81.00 | 6/6 | 21.51 | [Isaac Lab benchmark](phase3/isaaclab/inference_benchmark.json) |

재현성 기록의 관절 상태 최대 차이는 `mujoco-head-vs-phase3`에서 **9.79×10⁻⁷ rad**, `isaac-head-repeat`에서 **0.00148 rad**, `isaac-head-vs-phase3`에서 **0.00304 rad**였다. 세 비교에서 `task_success`와 물리 타임스탬프의 최대 차이는 각각 0이었다. [상태 재현성 JSON](phase3/state-reproducibility.json)

짧은 시뮬레이션 계측으로 30 Hz 실물 운용 성능을 확정할 수 없다. Isaac 명령 전달에는 Native 목표 적용과 물리 스텝이 들어가며, VRAM 값은 프로세스의 PyTorch 할당 범위다. Phase 3 실물 자율 구동은 실행하지 않았다.

## Phase 4 · ROS 2 브리지와 rosbag2 재생

독립 ROS 2 브리지로 `refit_001-cup-ids`의 `source-1`을 기록·재생했다. `/joint_states` 및 Side/Wrist의 `image`·`camera_info`는 각각 **60/60프레임**, 누락과 중복은 각각 **0프레임**이었다. 비교 허용치 20 ms에서 기록 시계 기준 최대 시각 편차는 **0 ms**였고, 기록된 EEF와의 최대 차이는 **7.45×10⁻⁹ m / 1.72×10⁻⁸ rad**였다. [rosbag2 검증 JSON](phase4/verify.json)

재생에서도 관절·영상·동적 TF는 각각 60개였고, `world`에서 `robot_base`, `eef`, Side·Wrist 광학 프레임으로 이어지는 TF 4개가 모두 확인됐다. 비교에 사용된 시간은 저장된 시뮬레이션 제어 시계다. [재생 JSON](phase4/replay.json) · [RViz2 화면](phase4/rviz.png)

## Phase 5 · SO-101 오프라인 관절 응답 식별

Step·Ramp·Sine 궤적을 만들고 같은 시간축의 합성 로그와 MuJoCo 추종 응답을 비교했다. `refit_001-cup-ids`, P2, `shoulder_pan` 한 축으로 검증했다. 아래 지연·상승 시간·정상상태 오차는 **합성 로그 / MuJoCo** 순서다.

| 궤적 | 명령 / 피드백 표본 | 추정 지연 (ms) | 10–90% 상승 시간 (ms) | 정상상태 오차 (rad) | 추종 RMSE (rad) | 결과 |
| --- | ---: | ---: | ---: | ---: | ---: | --- |
| Step | 151 / 250 | 82.03 / 2.58 | 257.04 / 22.07 | 0.00385 / 0.00000 | 0.00573 | [리포트](phase5/step-report/report.md) · [응답 그래프](phase5/step-report/response.png) |
| Ramp | 211 / 350 | 82.03 / 2.56 | 257.07 / 22.08 | 0.00385 / 0.00000 | 0.00374 | [리포트](phase5/ramp-report/report.md) · [응답 그래프](phase5/ramp-report/response.png) |
| Sine | 361 / 600 | 81.94 / 2.56 | 257.28 / 22.09 | — | 0.00844 | [리포트](phase5/sine-report/report.md) · [응답 그래프](phase5/sine-report/response.png) |

피드백 간격 중앙값은 세 실행 모두 20 ms였다. 나머지 다섯 축은 별도로 가진하지 않았다. 실물에서 동일한 시험을 실행하거나 실물 지연을 측정한 기록은 없다. 이 위치 응답만으로 질량, 관성, 마찰, 감쇠와 PD 이득을 각각 식별할 수 없다. 개별 리포트의 `report.json` 언급은 원래 실행 폴더의 추가 산출물을 가리키며, 이 보존본은 요청된 Markdown과 PNG로 구성했다.
