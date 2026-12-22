# Real2Sim Builder

로봇과 카메라 관측, 작업대 사진, 물체 자산을 이용해 시뮬레이션에 사용할 Scene을 만든다. Qt 화면의 사용 순서는 [Scene 제작](../docs/builder-scene-guide.md)에 있다.

| 작업 | 확인할 문서 |
| --- | --- |
| 새 Candidate 제작, 중단과 재개, 내보내기 | [자동 제작](../docs/builder-scene-guide.md) |
| 수동 Blender 작업과 공용 자산 | [자산 작성](SCENE_AUTHORING.md) |
| 좌표·물리·검증 기준 | [제작 규칙](SCENE_RULES.md) |
| 내부 Codex 입력과 제출물 | [작업공간](agent/WORKSPACE.md) |
| 개발용 제작 API와 변경 경계 | [기술 가이드](CODEX_SCENE_GUIDE.md) |

백엔드 환경에서 `python -B -m real2sim_builder.cli --help`로 사용 가능한 명령을 확인한다. `add PROJECT PHOTO --kind image`는 장면 관측용 사진이며 `--kind reference`는 물체 외형 참고용이다. 등록 후 `candidate_images`에는 제작용 Scene 사진만 집계한다. 실제 구도에 영향을 주는 실측 자료는 원본 상태로 유지한다.
