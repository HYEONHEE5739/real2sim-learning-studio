# SO-101 동적 응답 비교

합성 지연·감쇠 주입 로그와 MuJoCo를 비교했습니다. Scene은 `refit_001-cup-ids`이고 확정 보정은 `P2`입니다.

명령 211개, 피드백 350개. 피드백 간격 중앙값 20.00 ms. 물리 틱으로 인한 최대 명령 적용 지연 3.33 ms.

![축별 응답 및 오차](response.png)

| 축 | 식별 상태 실물 로그 / Sim | 지연 ms | 상승 10–90% ms | 정상상태 오차 rad | 궤적 RMSE rad |
|---|---|---:|---:|---:|---:|
| shoulder_pan | identified / identified | 82.03 / 2.56 | 257.07 / 22.08 | 0.00385 / 0.00000 | 0.00374 |
| shoulder_lift | unexcited / unexcited | — / — | — / — | — / — | 0.00154 |
| elbow_flex | unexcited / unexcited | — / — | — / — | — / — | 0.01611 |
| wrist_flex | unexcited / unexcited | — / — | — / — | — / — | 0.01064 |
| wrist_roll | unexcited / unexcited | — / — | — / — | — / — | 0.00059 |
| gripper | unexcited / unexcited | — / — | — / — | — / — | 0.00018 |

지연·상승 시간·정상상태 오차 칸은 로그 / MuJoCo 순서입니다. RMSE는 원래 피드백 시각에서 계산했습니다.

## 식별 한계 및 Domain Randomization

- Position-only data cannot uniquely identify mass, inertia, friction, damping or PD gains.
- Fitted delay combines actuation, feedback and timestamp effects; test additional poses and directions.
- Response rise time is fitted 10–90%; steady-state error is signed target minus feedback during a dwell.
- Randomization ranges describe effective response in simulation and need independent physical repetitions.
- `shoulder_pan` 시뮬레이션 탐색 범위는 추가 지연 59.5~99.5 ms, 시정수 편차 86.9~126.9 ms, 응답 이득비 0.845~1.000입니다.
- 이 범위는 합성 검증 예시입니다. 실물 반복 측정에서 범위를 다시 산출합니다.

선택 로그 필드의 개수와 축별 최대 크기, SHA 및 시뮬레이션 태그는 `report.json`에 기록했습니다.
