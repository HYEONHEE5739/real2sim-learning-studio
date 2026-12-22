# Scene 제작 실행과 검토

[Studio 조작과 보정 결과](../docs/builder-scene-guide.md) · [기술 가이드](CODEX_SCENE_GUIDE.md) · [입력과 제출 형식](agent/WORKSPACE.md)

## 제작과 정합

사진, 보정된 로봇의 실측 q와 메모를 프로젝트에 등록한다. 공용 자산 버전과 Scene에 놓는 인스턴스를 구분한다. 같은 종류의 블록 두 개는 자산 버전을 공유할 수 있지만 각자 위치, 회전, 물리 상태를 가진다.

동일한 배치의 적격 관측을 선택하고 독립 평가 이미지를 분리한다. Candidate에서 먼저 베이스·카메라·고정 배치를 검토한다. 다음으로 물체의 치수, 형상, 위치와 재질을 비교한다. 한 장에서 오차가 줄어든 후보가 다른 자세에서 나빠지지 않았는지 확인한다.

[run_scene_agent](src/real2sim_builder/automation.py)는 사진과 측정 자세를 이용해 초기 검토본을 만든다. Real / Sim 녹화는 [사용 절차](../docs/builder-scene-guide.md)를 따른다. [fit_recorded_scene](src/real2sim_builder/calibration/markerless.py)은 분석 구간의 팔 5축 오차와 조정할 수 있는 카메라 자세를 차례로 추정한다. [publish_recording_revision](src/real2sim_builder/export.py)은 별도 검증을 통과한 경우에만 초기 버전과 분리된 새 Scene을 발행한다. 카메라 자세는 Scene에, 팔 보정은 정방향 프로필에 한 번씩 저장한다.

## 실행·중단·재개

Workbench 백엔드는 설치된 Codex CLI를 실행한다. 새 모델 제작은 Blender와 `bwrap`을 사용한다. Blender 실행 경로는 작업공간 `runtime/reconstruction.yaml`의 `runtimes.blender.executable`을 먼저 확인한다. 후보별 `workspace/work`의 `inputs/`는 읽기 전용으로 둔다. 실행 중단 후 같은 Candidate에서 먼저 제출물과 로그를 확인한다. 이미 등록한 결과와 원본 사진을 지우지 않는다.

승인된 제작 환경에서 필요한 명령만 고른다. `PROJECT`, `CANDIDATE`와 `PACKAGE`는 해당 작업의 실제 값으로 바꾼다. `reconstruct`는 외부 Codex를 사용할 수 있다.

```bash
python -B -m real2sim_builder.cli status PROJECT
python -B -m real2sim_builder.cli reconstruct PROJECT --candidate CANDIDATE
python -B -m real2sim_builder.cli control PROJECT stop
python -B -m real2sim_builder.cli verify PACKAGE
```

## MuJoCo·Isaac Export와 실행 준비

- **Pose**는 저장 배치 위에서 관측 자세를 렌더한다. Side와 Wrist에서 링크 경계, 고정 기준점, 영상 격자와 손목 카메라 방향을 확인한다.
- **Physics**는 중력, 충돌과 관절 추종을 실행한다. 활성 물체의 질량과 관성, 손끝 충돌 형상, 지지면과 초기 겹침을 확인한다.
- 내보낸 `scene.json`의 `validation.native_readiness`에서 엔진과 모드별 상태를 확인한다. 한 엔진의 Pose가 성공해도 다른 엔진의 Physics 동작을 검증한 것은 아니다. 독립 시연과 실제 정책 성공률은 별도 실험으로 남긴다.
