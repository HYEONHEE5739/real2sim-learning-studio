# Real2Sim Builder

Builder owns Scene creation, Candidate review, the versioned Object Library, Capture and calibration bindings, and immutable Scene Packages. Codex CLI writes and runs scene-specific code, inspects renders, and submits a Scene from an isolated workspace. Workbench owns the Native execution and Dataset workflows.

Scene Prepare의 **Scene 만들기**와 Real/Sim의 정합 버튼은 모두 기존 Codex CLI로 Agent를 실행합니다. Scene Prepare는 읽을 수 있는 Scene 이미지 한 장으로 시작해 첫 초안을 Candidate에 저장합니다. 같은 배치의 유효한 Capture가 있으면 실제 q로 렌더하고, 고정된 턴 예산 없이 저장된 실험을 이어갈 수 있습니다. 통합 안내에 UI·Backend 연결, 입력과 저장 위치, CLI 예시, 중단·재개, 검증 결과가 있습니다. [Agent Real2Sim 통합 안내](AUTO_SCENE_FITTING.md)

Agent가 Python·Blender 실험을 직접 실행하며 부분 Scene부터 렌더를 비교할 수 있습니다. Builder가 최종 제출과 자산 버전을 별도로 검증합니다. [실행과 검증 보고서](../docs/reviews/codex-autonomous-workspace-implementation.md)

GLB/glTF 입력·Scan 모듈/CLI/UI는 제거했습니다. 과거 의존 자산은 원본 그대로 보존하며 새 정합/Export에서 `LEGACY_UNSUPPORTED`를 반환합니다. 실측 Geometry constraint는 `candidate PROJECT constrain NAME --options constraints.yaml`로 사용합니다.

과거 SimFoundry Stage·Runtime·Solver 실행은 구현 이력에서 확인할 수 있습니다. [Reconstruction 기록](../docs/automated-reconstruction.md)

### CLI로 사진을 등록할 때

`python -m real2sim_builder.cli add PROJECT PHOTO --kind image`는 Scene 사진을 등록합니다. 물체의 형태만 참고할 사진은 `--kind reference`로 등록합니다. 같은 카메라에 같은 사진을 같은 역할로 다시 넣으면 기존 항목을 사용합니다. 역할이 다르면 오류로 알리고 기존 역할은 보존합니다.

출력의 `candidate_images`는 이번 요청에서 사용할 수 있는 고유 Scene 사진 수입니다. 참고 사진은 제외합니다. `automatic_alignment: false`는 사진 등록만으로 정합을 시작하지 않는다는 뜻입니다. 측정 자세가 없는 사진도 외형 초안에 쓸 수 있습니다. 자세를 대조할 때는 동기화된 Capture를 개별 검사하므로, 같은 묶음에서 일부 관측이 손상돼도 유효한 쌍은 남습니다.

Use `python -m real2sim_builder.cli --help`. Existing unmarked projects open read-only. `clone SOURCE NEW_DESTINATION` creates a separate editable project. Agent authoring and alignment can publish an unapproved Review Package while keeping the Candidate open. Manual `export PROJECT --destination NEW_PACKAGE` requires a fresh successful review unless `--allow-unvalidated` is specified. `verify NEW_PACKAGE` verifies the Scene and native file closure.

Every export, including direct `export_revision()`, checks Native execution readiness per engine and mode. Real/Sim selects Pose. Source, DataGen and physical evaluation select Physics. Supply a Scene-bound Follower Mapping and six initial model radians (`--initial-joint-rad Q1 Q2 Q3 Q4 Q5 Q6`) or a matching measured Capture. `--mapping FILE` can supply explicit Mapping metadata. A blocked mode records its reason in `native_readiness` and only ready modes receive execution settings. The manifest-covered `authored_scene.json` remains the shared Scene source for the Native loaders. [Native-only execution](../docs/reviews/native-only-simulation.md)

MuJoCo and OpenUSD bindings are required for Export parsing. The Qt UI launches a separately selected Backend Python. Runtime settings for Codex CLI, Blender and USD are documented in the [Agent guide](AUTO_SCENE_FITTING.md#실행중단재개).

Run a scoped check for the change:

```bash
python -B .agents/skills/verify-real2sim/scripts/check.py agent-reconstruction
```

The Agent transition checked actual MuJoCo rendering and synthetic physics along with USD/MJCF export. Independent sensor alignment, Isaac PhysX and real-robot execution have separate verification requirements. [Transition evidence](AUTO_SCENE_FITTING.md#제거한-엔진과-검증-근거)
