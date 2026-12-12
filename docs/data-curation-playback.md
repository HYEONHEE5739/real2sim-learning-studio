# Data Curation 사용 안내 — 파이프라인별 데이터 읽기와 선별

Studio의 **Workspace Pipeline → Data Curation**에서 저장한 에피소드를 다시 보고, 학습에 쓸 시연과 구간을 고르고, 평가 때 정책이 어떤 행동을 했는지 확인할 수 있다. 예를 들어 빨간 블록이 컵에 들어가는 장면이라도 **Source는 사람이 조작한 시연**, **Datagen은 시연을 바탕으로 생성한 궤적**, **Sim Eval은 학습된 정책이 직접 시도한 결과**다. 어떤 질문에 답하려는지에 따라 열 폴더가 달라진다.

## 1. 파이프라인에서 무엇을 열면 되나

아래 경로는 모두 `workbench_runs/` 기준이다. 목록에 표시되는 **Episode**는 저장이 완료되어 열 수 있는 기록 한 건이고, **시도**는 실행을 한 번 시도했다는 이력이다. 영상을 남기기 전에 실패하거나 취소된 시도도 있다.

| 단계 | Curation에서 고를 종류와 입력 | 여기서 확인할 것 | 다음 단계에 넘기는 것 |
|---|---|---|---|
| Scene Prepare · Real/Sim | Scene 패키지와 촬영 Pair는 각 페이지의 제작 기록·촬영 기록에서 연다 | 캡처 정합, Side/Wrist 실물·Sim 비교, Scene Revision | 발행된 Scene이 Source와 평가의 환경이 된다. Curation에서 저장하는 Revision은 **에피소드 선별본**이다. |
| 01 Source Demo | **Source** → `source/<시연 이름>/` | Leader로 Sim을 조작해 저장한 두 카메라 영상, 관절 상태와 목표, 작업 물체의 시작 위치. `Source Demo · 성공 판정 전`은 시연 저장을 뜻한다. | Annotation에 원본 또는 **에피소드 전체를 골라서** 저장한 Source Revision을 지정한다. |
| 02 Annotation | **Annotation** → `annotation/<주석 실행>/` | 같은 시연을 재생하며 판정한 잡기·배치 시점. 저장된 신호의 첫 표시를 눌러 그 순간의 Side/Wrist 장면을 확인한다. | 검증·저장된 Annotation 에피소드와 하위 작업 경계를 Datagen에 전달한다. 판정 함수를 바꾸거나 주석을 다시 찍는 작업은 Annotation 단계에서 한다. |
| 03 Mimic / Datagen | **DataGen** → `datagen/<생성 실행>/` | 바뀐 물체 배치에서 생성한 궤적, 초기 위치 분포, 관절 움직임, 저장된 성공 에피소드. 생성 실패는 시도 이력에 남을 수 있다. | 선별·분할한 뒤 **LeRobot Export**로 학습 입력을 만든다. |
| LeRobot 변환 · 병합 | **LeRobot Dataset** → `dataset/<데이터셋>/` | 학습기가 실제로 읽을 영상, `observation.state`, `action`, 에피소드별 작업 문장, 프레임 수 | 학습에는 원본 또는 내보낸 train 데이터셋 폴더를, Offline Validation에는 독립 val 폴더를 지정한다. |
| 05 모델 학습 | Curation에서는 **학습에 넣은 LeRobot Dataset**을 다시 연다 | 입력 영상과 관절 목표를 점검한다. 학습 Loss와 체크포인트는 모델 학습 화면 및 `policy/<학습 실행>/`에서 확인한다. | 선택한 정책 체크포인트를 Sim Eval 또는 Real Evaluation의 입력으로 쓴다. |
| 06 Sim Eval | **Sim Eval** → `evaluation/<평가 실행>/`. 실행 화면의 **결과 상세**로도 연다. | 전체 시도 수, 성공·실패·취소, 실패 사유별 건수, 정책 정보, 재생 가능한 시도의 영상·신호 | 정책 성능과 실패 동작을 검토한다. 평가 기록의 학습용 분할·변환은 차단된다. |
| 07 Offline Validation | 평가에 사용한 **LeRobot Dataset**의 val 데이터를 연다 | 정답 관절 목표가 담긴 프레임을 볼 수 있다. 예측 오차(MAE/RMSE, rad)와 지연 수치는 해당 실행의 `validation.json`에서 확인한다. | 저장 데이터에 대한 예측 오차 보고서가 생성된다. 새 로봇 동작 영상이나 컵 투입 성공률을 생성하는 단계는 아니다. |
| Real Evaluation | **Real Eval** → `evaluation/<실물 평가 실행>/`의 Native 기록. **결과 상세**에서도 연다. | 실물 Side/Wrist, 측정 관절, 정책 출력, 프레임별 명령 송신 여부, 종료·오류 사유를 대조한다. | 작업 성공은 직접 판정한다. 학습용 회차는 별도로 선택해 내보낸다. |
| Hub 다운로드 · 업로드 | 내려받은 **공식 LeRobot Dataset**은 **데이터 열기**로 연다 | 외부 데이터에 실제로 들어 있는 카메라·프레임·상태를 확인한다. | Hub의 모델 폴더·업로드 영수증은 각 단계에서 확인한다. |

목록은 `source/`, `annotation/`, `datagen/`, `dataset/`, `evaluation/`을 검색하고 Native의 `run.json` 또는 LeRobot의 `meta/info.json`이 있는 폴더에서 멈춘다. **데이터 열기**는 외부 데이터셋 폴더를, **Revision 열기**는 선별 JSON을 고르는 버튼이다. 평가 유형은 폴더 이름 대신 실행 메타데이터의 `stage`로 구분한다. [데이터셋 검색](../robot_learning_workbench/src/robot_learning_workbench/data/curation.py) · [화면 목록](../robot_learning_workbench/src/robot_learning_workbench/ui/dataset_picker.py) · [평가 결과 열기](../robot_learning_workbench/src/robot_learning_workbench/ui/workflow.py)

## 2. 실제 예시 — 빨간 블록을 cup_1에 넣는 데이터

아래 수치는 2026-12-10에 각 Native 실행의 발행된 세그먼트 인덱스, 공식 데이터셋의 `meta/info.json`, Sim Eval의 `evaluation-summary.json`을 읽어 확인했다. Source → Annotation → Datagen 연결은 각 실행에 저장된 입력 데이터셋 ID도 대조했다.

| 직접 열 폴더 | 저장된 에피소드 | 프레임 | 확인 예시 |
|---|---:|---:|---|
| `source/red_to_cup_1_10/` | 10 | 2,647 | 사람이 기록한 시연이다. 원본 `source-1`은 357프레임이다. |
| `annotation/red_to_cup/` | 10 | 2,647 | 위 `source-1`을 참조하는 에피소드에 자동 주석 `grasp=222`, `place=285`가 저장돼 있다. 두 지점 근처를 재생해 손가락과 블록을 볼 수 있다. |
| `datagen/red_to_cup_50/` | 50 | 14,806 | 위 Annotation에서 구간을 골라 생성한 결과다. **상세 분석 → Task objects → red_block**에서 50개 시작 위치의 분포를 본다. |
| `dataset/red_to_cup_50_lerobot/` | 50 | 14,806 | 학습용으로 변환된 30 FPS 데이터다. 두 카메라와 6축 상태·목표가 있고, `source.episode_id`·`source.frame_index` 등으로 출처를 보존한다. |
| `evaluation/train_002_act_cup_1/` | 100 | 23,484 | MuJoCo에서 체크포인트 40,000 step을 평가했다. 이 실행의 집계는 **100시도·100성공·0실패·0취소**이고, 시작부터 성공 조건을 만족한 시도는 0건이다. |

수집한 **10개**, 학습용 **50개**, 평가 **100회**는 각각 다른 모집단이다. 위 100%는 이 MuJoCo 실행의 결과다. 같은 작업의 실물 결과는 Real Evaluation 실행 뒤 **Real Eval**에서 별도로 확인한다.

## 3. Curation 화면에서 한 에피소드 읽기

1. **데이터 종류 → 데이터셋 → 원본 전체 또는 저장한 Revision** 순서로 선택한다. 이름 옆의 Episode·frame 수로 의도한 실행인지 확인한다. 다른 데이터셋으로 넘어가기 전에 보존할 선택은 **Revision 저장**을 누른다.
2. **Episode 목록**에서 항목을 클릭하면 재생 대상이 바뀐다. 왼쪽 체크박스는 저장할 선별본에 포함할지를 바꾼다. 위 필터(`작업 성공`, `작업 실패`, `Source Demo`, `train`, `val`, `확인 필요` 등)는 화면에서 보이는 행만 좁힌다. **전체·포함·제외·표시**를 따로 세는 이유다. 실패 사례를 필터로 보기만 해도 원본과 선별 상태는 그대로다.
3. **영상 · Side / Wrist**에서 두 시점을 같은 선택 프레임으로 본다. Side는 팔과 컵의 상대 위치, Wrist는 그리퍼 접촉·블록의 이탈을 보기 좋다. 재생 배속은 0.25×·0.5×·1×·2×이며, 타임라인을 움직이면 해당 프레임으로 이동한다. 기록된 이벤트는 선택 구간에서 처음 참이 된 지점에 표시한다. 해당 카메라 기록이 없으면 화면에 누락이 표시된다.
4. **로봇 · 물체 경로**에서 3D 또는 XY/XZ/YZ 투영을 고르고, 드래그로 회전하거나 휠로 확대한다. 재생기는 원 Scene과 URDF를 연결할 수 있을 때 측정 관절값으로 로봇 자세를 복원하고, 저장된 물체 자세와 말단 경로를 표시한다. 연결할 Scene이나 경로 데이터가 부족하면 사용 가능한 영상과 기록만 표시한다.
5. **상세 분석 · 초기 물체 배치 / 품질 / 관절 움직임**을 펼친다. 작업 물체 선택창에서 각 점을 누르면 그 에피소드로 이동한다. 점은 로봇 베이스 기준 미터 단위로 **원본 첫 프레임** 위치를 표시한다. Trim 후에도 같은 시작점이다. 같은 쪽에 빨간 블록이 몰렸는지 확인할 때 이 화면을 쓴다. 그 아래 시간 그래프로 관절 목표 변화를 확인한다. 긴 기록은 그래프 표시용으로 최대 512점을 뽑고, 재생과 내보내기는 저장된 프레임을 사용한다.

**프레임을 읽을 때 자주 혼동하는 값**

| 화면·파일의 값 | 의미 |
|---|---|
| `obs/policy/joint_pos` → `observation.state` | 일반 시뮬레이션 기록에서 현재 스텝 명령을 적용하기 전의 6축 관절 상태(rad). |
| `joint_targets` → `action` | Source·Annotation·Datagen에서 해당 스텝에 줄 6축 절대 관절 목표(rad). LeRobot 변환이 학습 정답으로 사용한다. Native `actions`의 7개 값은 말단 이동 3개·회전 벡터 3개·그리퍼 1개로 Mimic에 쓰인다. |
| `single_task` / `task_index` | 예를 들어 “Pick up the red block and place it in cup_1.”이라는 작업 문장이다. Curation은 기록된 문장을 표시하고 Export/Merge에 이어 준다. 문장을 보는 화면에서 목표 컵이나 성공 규칙을 변경할 수는 없다. |
| `obs/events/*`, `obs/datagen_info/subtask_term_signals/*` | 기록기가 남긴 이벤트와 하위 작업 신호다. 타임라인에서 저장 당시의 잡기·배치 시점으로 이동할 때 쓴다. |
| 실물 평가의 `joint_targets`, `obs/events/command_sent` | 실물 평가에서는 `joint_targets`에 정책 출력을 기록한다. 실제 송신은 별도 불리언으로 확인한다. `observe_only`에서 목표 그래프가 움직여도 실물 명령을 보냈다는 뜻이 아니다. |

[Qt 재생·선택 화면](../robot_learning_workbench/src/robot_learning_workbench/ui/curation.py) · [프레임·이벤트 판독](../robot_learning_workbench/src/robot_learning_workbench/data/review.py) · [시뮬레이션 기록 필드](../robot_learning_workbench/src/robot_learning_workbench/data/recording.py) · [실물 평가 기록 필드](../robot_learning_workbench/src/robot_learning_workbench/data/real_evaluation.py)

## 4. 품질 검사와 ‘확인 필요’ 읽기

| 기능 | 무엇을 검사하나 | 어떻게 쓰나 |
|---|---|---|
| **확인 필요** 필터와 주황색 표시 | 길이, 말단 정지 비율, 팔 관절 목표 변화의 흔들림 등을 원본 데이터셋의 다른 에피소드와 비교해 튀는 기록을 표시한다. | 먼저 열어 볼 시연을 고른다. 긴 정지가 시연자의 실수인지, 컵 위에서 의도적으로 대기한 것인지는 영상을 보고 정한다. 자동 제외나 실패 판정은 수행하지 않는다. |
| **품질 검사** 버튼 | 저장된 선택 범위를 에피소드별로 읽어 타임스탬프 역행·중복, 프레임 누락, NaN/Inf, 필드 누락·잘못된 배열 크기, 관절 속도 변화와 기록된 포화를 검사한다. | 결과 창에서 이상이 있는 에피소드를 찾는다. 예를 들어 기본 5 rad/s는 **연속한 두 속도 추정값 사이의 변화**에 쓰이는 참고 기준이다. 실물 구동 속도 제한과는 용도가 다르다. |
| **카메라 시간 검사** | 촬영 시각이 기록된 경우 영상 획득 시각과 관절 관측 시각의 차이·반복을 본다. 별도로 MP4 표시 시각(PTS)과 관절 시계 차이, 영상 프레임 누락·중복도 검사한다. | 센서 동기화를 확인할 때는 측정된 촬영 시각 항목을 본다. MP4의 재생 시각만 있는 기록으로 실제 센서 지연까지 알 수는 없다. |

정지 비율 계산에는 말단 속도 2 mm/s 미만, 6축 모두 1°/s 미만인 명령 같은 기준을 쓴다. 상대 경고는 비교 가능한 에피소드가 5개 이상일 때 중앙값과 절대중앙편차를 사용한다. 다른 에피소드를 제외해도 원본 비교 기준은 유지되고, Trim한 행은 선택 구간의 수치를 다시 계산한다. 미저장 편집이 있으면 Revision으로 저장한 후 품질 검사를 실행한다. [상대 품질 지표](../robot_learning_workbench/src/robot_learning_workbench/data/quality.py) · [프레임·관절·영상 검사](../robot_learning_workbench/src/robot_learning_workbench/data/validation.py) · [결과창 표시](../robot_learning_workbench/src/robot_learning_workbench/ui/curation_quality.py)

## 5. 포함·제외, Trim, Train/Val, Export, Merge

| 원하는 결과 | 조작 | 저장 효과와 주의할 점 |
|---|---|---|
| 10개 시연 중 8개만 Annotation에 사용 | Source 원본 → 2개 체크 해제 → **Revision 저장** → Annotation에서 이 Revision 선택 | 새 선별본의 전체는 8개이고 원본은 여전히 10개다. 제외한 2개를 다시 넣으려면 **원본 전체**를 연다. |
| 앞뒤 대기 시간을 뺀 학습 데이터 | **Dataset 구성 → 원본 시작 / 원본 끝(미포함)** 편집 → **Revision 저장** → **LeRobot Export** | `[30, 90)`은 원본 프레임 30부터 89까지 60개다. Trim은 저장된 원 에피소드의 성공 여부를 다시 채점하지 않는다. |
| 생성 결과를 학습·독립 검증으로 분리 | 저장한 원본/선별본에서 Train 비율·Split Seed 설정 → **Train/Val 배치 미리보기** → 분포·목록 확인 → **Revision 저장** | 기본 Train 80%, Seed 0이다. 같은 Source 에피소드 또는 기록된 수집 세션을 공유하면 하나의 그룹으로 묶으므로 실제 비율이 요청값과 다를 수 있다. |
| 직접 train/val 지정 | 상세 표의 **Split** 셀 편집 → 저장 | 역할을 쓰기 시작하면 포함할 모든 행에 역할을 정한다. 서로 다른 역할에 같은 원본 계보가 걸치거나 필요한 계보를 검증할 수 없으면 저장이 거부된다. |
| 선별본을 학습기에 전달 | train 선별본을 열어 **LeRobot Export**, val 선별본을 열어 별도로 Export | 현재 연 원본/Revision의 전체 선택 구간을 새 공식 데이터셋으로 만든다. 상위 출력 폴더를 선택하면 그 아래 새 `lerobot_…/`가 생긴다. 학습 Recipe는 해당 데이터셋 폴더를 가리킨다. |
| 여러 공식 데이터셋을 하나로 사용 | **Dataset Merge** → 공식 LeRobot 폴더 2개 이상을 직접 체크 → 출력 상위 폴더 선택 | 새 `merged_…/`에 게시한다. 병합 입력의 Scene·보정·상태·명령·카메라 계약 및 원본 중복·계보 충돌을 검사한다. 현재 화면에 열린 Native 데이터는 자동 추가되지 않는다. |

**물리 재생에 넘길 때.** Annotation과 Datagen의 물리 재생은 원본 초기 상태와 **전체 프레임 범위**가 있는 에피소드를 요구한다. 앞부분만 남기거나 뒷부분만 잘라도 `REPLAY_INITIAL_UNAVAILABLE`로 거부된다. 다음 단계가 Annotation/Datagen이라면 에피소드 단위로 선별하고, 학습용으로 자를 때는 LeRobot Export를 사용한다. [Recipe 재생 조건](../robot_learning_workbench/src/robot_learning_workbench/recipe.py)

**분할이 안 될 때.** 예를 들어 시연 A에서 파생된 두 궤적을 서로 다른 역할에 넣으면 검증 데이터에 학습에 쓰인 동작이 다시 들어간다. 자동 분할은 공통 조상으로 연결된 궤적을 통째로 배정한다. 독립 그룹이 하나뿐이면 Seed를 바꿔도 두 세트를 만들 수 없다. [분할 알고리즘](../robot_learning_workbench/src/robot_learning_workbench/data/curation.py) · [계보 판정](../robot_learning_workbench/src/robot_learning_workbench/data/lineage.py) 하위 선별에서도 상위 Train/Val 배정은 유지된다. 검증용 에피소드를 다시 골라 역할을 지우거나 학습용으로 바꿀 수 없다.

**무엇이 디스크에 생기나.** 분할 없는 선별은 `curation/<종류>/<원본 이름>/<선별 이름>_r001.json` 하나, 분할한 경우 같은 자리의 `<선별 이름>_r001/train.json`·`val.json`에 구성된 역할만 저장한다. 이 JSON은 원본 ID·무결성 정보, 포함한 에피소드·프레임 범위·역할을 참조한다. 영상과 관절 데이터를 복사하지 않으므로 **원본은 보관해야 한다**. 새 버전은 원본을 직접 참조하므로 이전 선별 JSON을 차례로 열 필요는 없다. 반면 Export/Merge 결과에는 `meta/info.json`, Parquet 데이터, 영상이 생긴다. 공유 가능한 영상은 재사용하며 Workbench 변환본은 원본 에피소드·프레임 출처도 보존한다. [Revision 저장](../robot_learning_workbench/src/robot_learning_workbench/data/revisions.py) · [LeRobot 발행](../robot_learning_workbench/src/robot_learning_workbench/data/lerobot.py) · [Split·Merge 상세 계약](curation-split-datasets.md)

**카메라와 작업 문장.** `dataset-mix`로 카메라 일부만 선택해도 해당 카메라의 보정과 원본 계보를 검사한다. 일반 병합은 입력끼리 카메라 계약이 같아야 한다. 에피소드별로 기록된 작업 문장을 보존하며 서로 다른 문장을 하나로 덮어쓰지 않는다. Hub에 공유할 때는 선택 구간만 임시로 다시 인코딩한다. 로컬에서 공유하는 MP4 전체를 그대로 올리지 않는다.

### 학습 데이터 혼합과 학습 준비

1. Data Curation → **학습 데이터 혼합**에서 한 개 이상의 원본을 추가하거나 `lerobot_mix` YAML을 연다. 소스마다 고정 수량을 주거나 가중치와 전체 수량을 정한다. 가중치는 상대값이다. 평가를 참고했다면 참고 평가에 지정한다. 해당 회차 영상이나 명령은 혼합하지 않는다.
2. 카메라, seed, 선택적 품질 조건과 새 출력 폴더를 지정해 미리 본다. CLI `dataset-mix <yaml> --dry-run`과 같은 계획이다. 포화 프레임을 제거하면 원본 1회가 연속 구간 2개로 나뉠 수 있다. 원본 수, 실제 발행 구간 수와 프레임 수를 각각 확인한다.
3. 발행 전 입력이나 작업 문장 대응표가 바뀌면 다시 미리 본다. 출력 폴더가 이미 있으면 새 경로를 지정한다. 발행 후 **학습 입력으로 사용**을 누르면 발행한 폴더와 메타데이터를 확인한 뒤 학습 초안의 Dataset을 바꾼다. 같은 경로가 다른 결과로 교체되면 기존 초안을 유지한다. 이때는 학습 화면에서 원하는 Dataset을 직접 다시 선택한다. 학습 JSON을 맞춘 뒤 **저장 및 적용**으로 검사한다. 이 동작만으로 학습이 시작되지는 않는다.
4. 학습 준비 표의 **확인 필요**는 미기록 항목 등을 직접 대조하라는 의미다. **실행 불가**이면 표시된 입력을 수정하고 다시 적용한다. 기존 모델에 데이터를 추가할 때는 Fine-tune, 같은 데이터·학습 상태에서 계속할 때는 Resume을 쓴다.
5. ACT는 Side만 남겨도 된다. 모든 영상을 빼려면 별도 환경 상태 입력이 있어야 한다. Fine-tune에서 카메라 키를 바꾸면 모델에 도착하는 이름과 원본 영상의 형상, 정규화 통계를 확인한다. 새 학습에서는 이름 변환에 의존하지 말고 원본 키를 사용한다.

### 정책이 방문한 자세를 직접 교정하고 다음 학습에 쓰기

1. **06 Sim 평가 → 실행 방식 → 전문가 교정 수집**을 선택한다. MuJoCo 단일 환경에서 Scene·체크포인트·작업 문장과 교정 라운드를 지정한다. 새 출력 폴더로 저장 및 적용한 뒤 **전문가 교정 수집 시작**을 누른다. 일반 평가와 교정 수집 사이의 이어쓰기는 지원하지 않는다.
2. 회차마다 첫 관측에서 멈춘다. **정책 복귀**를 눌러 진행하고, 교정이 필요한 곳에서 **교정 시작 · 일시정지**를 누른다. 화면의 틱과 Side·Wrist 영상이 일치하면 현재 관절 자세가 입력칸에 채워진다. 6축 절대 목표(rad)를 조절해 **목표 적용 · 한 틱**을 누른다. 다음 관측을 보고 반복하거나 정책에 돌려준다. 적용 전 거절·취소된 한 틱에는 거절 사유가 남는다. 물리 적용 여부가 불명확한 경우 자동 재전송하지 않는다. **현재 workflow 중지**로 취소한 회차는 내보낼 수 없다.
3. 완료 후 **교정 구간 검토 · LeRobot 내보내기**를 누르거나 Data Curation에서 원본을 연다. **교정 구간 내보내기**로 새 폴더를 지정한다. 적용이 확인된 연속 구간을 각각 한 에피소드로 발행한다. 예를 들어 교정한 틱이 0·1·3·4이면 두 구간 `[0, 2)`, `[3, 5)`가 된다. 교정이 없으면 발행하지 않는다. 과거 기록에 수집 시점 지문이 없으면 열람할 수 있으나 검증된 교정으로 발행할 수 없다.
4. 발행한 교정 Dataset과 같은 제어·카메라 계약의 LeRobot 시범을 **학습 데이터 혼합**에서 선택한다. 누적 Dataset에 이미 포함된 교정 원본을 다시 넣지 않는다. **학습 입력으로 사용** → 기존 정책으로 Fine-tune → 새 체크포인트 선택 → 새 라운드 순으로 반복한다. 독립 성공률을 측정할 때는 **일반 Sim 평가**로 새로 실행한다.

## 6. 평가 데이터를 읽는 법 — 실물과 시뮬레이션

**Sim Eval.** 상단에 정책과 엔진, 시도·성공·실패·취소·성공률, 존재하는 실패 사유별 건수가 나온다. 성공률 분모는 취소 등을 포함한 **원 실행에 기록된 모든 시도**다. 예를 들어 성공 8, 실패 1, 취소 1이면 80%다. 영상 없는 시도도 집계에 남고, 아래에는 저장된 에피소드만 재생할 수 있다. 실패 필터나 선별 Revision으로 일부만 보더라도 상단 요약의 범위는 원 평가 실행 전체다.

| 기록된 사유 | 빨간 블록 → 컵 작업에서 읽는 법 |
|---|---|
| `grasp_failure` | 제한 스텝까지 잡기 신호가 한 번도 확정되지 않았다. 손가락이 접근한 시점을 Wrist 영상으로 본다. |
| `drop_failure` | 잡기 확정 후 드롭 시점이 기록됐다. 블록을 놓친 위치와 그리퍼 동작을 함께 본다. |
| `place_failure` | 잡기는 기록됐고 드롭 증거는 없지만 제한 스텝까지 배치 조건을 충족하지 못했다. 어떤 컵에 놓았는지, 안착했는지 영상을 확인한다. |
| `max_steps`, `initial_state_satisfied`, `action_safety_rejection` 등 | 각각 스텝 한도, 시작부터 배치 완료 상태, 액션 안전 검사 거부를 뜻한다. 실행 중 기록된 근거에 따라 집계되는 사유가 달라진다. |

위 세 가지 잡기·드롭·배치 세분류는 **Sim Eval에서 `max_steps`로 끝나고 잡기 신호를 추적한 경우**에 적용된다. UI는 그 실행에서 관측한 사유만 필터로 추가한다. Datagen도 실패 이력을 남기지만 생성 실패 시 에피소드·MP4 발행을 생략할 수 있다. 따라서 Datagen 목록에 재생할 실패 영상이 없더라도 실패 시도가 0건이었다고 결론 내릴 수 없다. [Annotation·Datagen·Sim Eval 발행](../robot_learning_workbench/src/robot_learning_workbench/data/publication.py) · [평가 집계](../robot_learning_workbench/src/robot_learning_workbench/data/curation.py)

**Real Eval.** 실물 실행 후 **결과 상세 → Real Eval**에서 정책이 낸 목표와 실물 로봇이 한 일을 구분해서 본다.

- **관측·추론 미리보기(`observe_only`)**에서는 측정한 6축 관절과 카메라 영상으로 정책을 실행한다. 프레임에서 정책 목표가 변하는지, **명령 송신** 신호가 꺼져 있는지 확인한다.
- **실물 구동(`execute`)**에서는 같은 타임라인에서 정책 출력·실측 상태와 **명령 송신** 신호를 대조한다. Native 기록에는 가용할 때 실물 좌표로 환산한 명령 미리보기와 인코딩 목표도 들어간다. ‘명령 송신’은 해당 프레임에 명령을 보냈다는 증거이며 컵에 블록이 들어갔다는 판정과 구분한다.
- **실물 수동 판정**은 종료한 실행에서 회차를 선택해 성공·잡기 실패·이동 중 낙하·배치 실패·기타와 메모를 기록하거나 해제한다. 결과는 별도 `manual-labels.json`에 저장한다. 원본이 바뀌거나 다른 창이 먼저 저장했다면 다시 열어야 한다.
- **수동 성공률**은 채점 대상 중 성공 수를 채점한 회차 수로 나눈다. 아무도 채점하지 않았다면 값은 미정이다. `execute`의 정상 완료 기록(`unscored`) 가운데 저장된 회차를 대상으로 하며, `observe_only`, 오류·취소, 실제 정책 명령이 0건으로 확인된 회차는 제외한다. 구형 기록은 프레임별 전송 종류로 횟수를 복원하고, 근거 부족을 0건으로 간주하지 않는다. 실행 통계와 수동 판정은 따로 표시한다.
- **학습용 회차 내보내기**에서 종료된 `execute` 원본의 원하는 회차와 새 출력 폴더를 선택한다. 명령 종류, 무손실 정책 입력 영상과 연속 전송 구간이 확인돼야 한다. 초기 자세 유지 명령과 앞뒤 미전송 구간은 제외하며, 중간 공백이 있으면 그 회차를 내보낼 수 없다. 성공으로 채점해도 이 검사를 건너뛰지 않는다. 일반 변환·병합·믹서는 평가 원본을 계속 거부한다.
- **실패 위치와 재생성**에서 칸의 좌표는 물체의 **회차 시작 위치**다. 칸에 표시된 실패 수/채점 수와 선택 시 보이는 성공 수·실패율을 함께 읽는다. 미채점, 위치 없음, 범위 밖, 미저장 시도는 별도 집계한다.

#### 실패한 배치에서 더 수집하기

1. 평가를 열고 물체와 좌표계를 선택해 격자를 읽는다. Ctrl 또는 Shift로 여러 실패 칸을 고를 수 있다. 서로 떨어진 칸은 각각의 영역으로 유지한다.
2. 같은 Scene Revision의 Annotation을 사용하는 Datagen 템플릿과 새 초안 위치를 고른다. 칸별 반폭(m), 목표 회차 수, 최대 시도 수를 조정하고 **계획 다시 확인**에서 템플릿 범위 안으로 제한된 XY와 출력 위치를 확인한다.
3. **초안 저장** 후 각 행의 결과를 확인한다. 입력이나 수동 판정이 바뀌었으면 격자를 다시 읽는다. 저장된 한 행에서 **Datagen에서 열기**를 누르면 기존 Prepare까지 수행한다. 편집 중인 Datagen 초안은 먼저 저장해 둔다.
4. **데이터 생성 시작**을 눌러 실행한다. 완료된 결과에서 **학습 데이터 혼합**으로 보낸다. 학습에 채택한 구역의 기준 평가는 나중에 재사용으로 표시된다. 초안을 저장하는 것만으로는 모델의 평가 이력이 바뀌지 않는다.

[실물 기록과 미채점 처리](../robot_learning_workbench/src/robot_learning_workbench/data/real_evaluation.py) · [실물 실행 설정](../robot_learning_workbench/src/robot_learning_workbench/ui/pipeline_settings.py) · [평가 결과 표시](../robot_learning_workbench/src/robot_learning_workbench/ui/curation.py)

### 두 실행의 성공률 차이를 읽는 법

**3 · Workspace Pipeline → 왼쪽 실험 비교**에서 Sim과 Real 양쪽의 저장 결과를 읽는다. 비교 창은 현재 단계와 편집 중인 YAML을 유지한다. 창을 닫아도 실행 중인 작업에는 중단 명령을 보내지 않는다.

학습 후 모델을 평가하고 결과를 저장하면 해당 평가 화면에서 이전 모델의 평가를 찾는다. 완료한 **기존 Run 열기**에서도 같은 검사를 한다. **전후 비교 열기**는 기준과 현재 평가를 다시 확인한다. 초기 학습, 출처 부족이나 복수 후보로 기준을 정할 수 없으면 **비교 기준 선택**에서 직접 지정한다. 열려 있는 비교 창에서 직접 고른 기준을 우선한다. 자동 조회로 평가나 장치를 시작하지 않는다.

1. 이름·경로로 검색하거나 단계로 필터링한다. 목록에 없는 결과는 **폴더 추가**로 실행 폴더를 지정한다. 중첩 경로와 사용자 지정 출력도 직접 선택할 수 있다. 실행 예약이 있는 폴더는 해당 실행의 요청 경로·소유자·세대·종료 기록과 결과 지문을 대조한다. 같은 폴더의 별칭은 하나로 합친다. 긴 경로는 마우스를 올려 확인하고 선택 목록이나 후보 표에서 Ctrl+C로 복사한다.
2. 실행을 2개 이상 체크하고 **기준 실행**을 직접 선택한 뒤 **비교**를 누른다. 검색으로 숨겨진 체크도 유지한다. 기준 행은 상단에 고정된다. 후보 행을 고르면 하단에 두 실행의 조건, 원장, 출처, 지연과 경고를 나란히 표시한다. 기준을 바꾸면 같은 선택으로 다시 조회한다.
3. **실행 선택**에서 체크를 바꾸면 이전 수치가 사라진다. **새로고침** 뒤 누락·교체 표시가 붙은 실행을 새 결과로 바꾸려면 기존 체크를 해제하고 다시 고른다. 기준이 사라지면 다른 실행의 절대 점수는 유지하고 차이를 비운다. 진행 중·미저장·휴지통에 있는 결과는 완료 실행으로 선택하지 않는다.

Data Curation에서 Real 평가 채점을 저장하면 같은 실행의 라벨만 바뀌었을 때 비교와 기준 선택을 갱신한다. 폴더 교체나 다른 결과 변경이 감지되면 다시 선택해야 한다.

Sim의 분모는 취소를 포함한 원장의 전체 시도 수다. Real은 수동 판정을 받은 구동 회차만 분모에 넣는다. 6회 중 5회 채점, 3회 성공이면 **3 / 5 · 60% · 미채점 1**이다. 실행 실패·취소와 수동 판정 실패 사유를 구분한다. Real Base에는 회차 점수가 없다. 모델 학습과 오프라인 검증은 확인 가능한 지표와 연결 이력만 참고한다. **0 / 5**는 0%이고 **—**는 미측정 또는 비교 보류다. 추론 p95와 성공률 차이는 각각 따로 읽는다.

[Studio 창](../robot_learning_workbench/src/robot_learning_workbench/ui/experiment_comparison.py)과 CLI는 같은 [비교 함수](../robot_learning_workbench/src/robot_learning_workbench/learning/experiment.py)를 사용한다. Studio에서는 파일을 자동 생성하지 않는다. 보고서를 파일로 남기려면 아래 명령에 `--out 비교.md`를 추가한다.

아래 `A`와 `B`를 저장된 실행 폴더로 바꾼다. `--baseline`에 지정한 실행이 기준이고, 차이는 후보 성공률에서 기준 성공률을 뺀 퍼센트포인트(%p)다. 같은 결과를 프로그램에서 읽으려면 `--format json`을 사용한다.

```bash
python -m robot_learning_workbench.cli compare-runs A B --baseline A --format md
```

| 비교표에서 보이는 값 | 해석 |
|---|---|
| Sim의 `task`, `success`, `placements`, `seed`, `max_steps` | 실제 작업 문장과 성공 판정, 초기 배치, 난수 시드, 평가 기회를 각각 비교한다. 성공 함수가 같아도 작업 문장이 다르면 차이를 비운다. 언어 입력을 사용하지 않은 두 정책은 빈 문장으로 비교할 수 있다. |
| Real의 `strategy`, `mode`, `max_frames`, `timeout_s`, `duration_s`, `calibration` | 회차 평가는 프레임·시간 제한, Base는 실행 시간을 대조한다. 실제 활성 보정의 SHA와 보정 해제를 구별한다. 구형 기록에서 확인할 수 없는 조건은 `*_unknown`, 서로 다른 근거가 남은 조건은 `*_conflict`로 표시한다. |
| `no_scored_episodes`, `no_attempts` | 수동 채점 또는 시도가 0건이다. 0%로 처리하지 않는다. 양쪽 분모가 양수라면 회차 수가 달라도 각각의 분모를 표시한다. |
| `same_evaluation` | 평가 ID와 원본 SHA가 같은 기록이다. 폴더를 복사해 다시 채점한 경우도 두 점수는 보여 주고 개선폭은 비운다. |
| `feedback_retest` | 두 평가와 승계한 시도 중 하나가 두 모델의 학습 피드백에 포함됐다. 부모 모델 이력도 포함한다. 기준을 바꿔도 그 쌍의 차이는 보류한다. 제3의 모델이 사용했거나 두 평가가 조상만 공유하는 경우에는 이 사유로 막지 않는다. |
| `evaluation_lineage_invalid` | 재개 출처가 손상됐다. 판정 가능한 점수와 지연은 표시하지만 해당 쌍의 성공률 차이는 보류한다. |
| `unknown`, `undetermined` | 학습 사용 이력을 전부 확인하지 못했거나 해당 행에서 직접 재사용을 확인하지 못했다. 평가의 독립성을 입증하지 않는다. 두 실행 사이의 판정은 후보 행의 비교 사유를 확인한다. |
| `미측정` 또는 JSON의 `null` | 실제 차이 0과 구분한다. 부가 지표가 손상되면 경고와 함께 해당 값을 비운다. 시도 수보다 성공·실패·취소 합이 크거나 원장이 맞지 않으면 해당 행의 점수를 격리한다. 기준 실행이 손상되면 다른 기준을 자동 선택하지 않는다. |

실행별 점수가 유효하면 비교가 차단돼도 첫 표에 그대로 남는다. 두 번째 표의 ‘비교 조건 차이’와 각 실행 아래의 경고를 함께 읽는다. JSON의 `conditions.ledger`는 종료 지문 대조 완료(`verified`), 지문이 없는 구형 원장(`legacy_unsealed`), 요약만 남은 구형 결과(`summary_only`)를 구분한다. [원장과 학습 이력의 저장 계약](data-contracts.md)

<details>
<summary>이전 UI 개편 당시의 검증 기록 (2026-11)</summary>

아래 수치와 임시 경로는 당시 버전에서 기록한 결과다.

선별 데이터셋 후속 검증: 관련 집중 검사 54개 통과, 입력 선택·Recipe·공식 LeRobot
소비자 검사 4개 통과. 실제 저장된 `filltered_r001.json`을 Qt에서 열어 8개만 표시하고
`전체 8개 중 8개 포함`임을 확인했다. 이 읽기 검사 전후 Revision/원본 run.json SHA는
같다. 합성 데이터의 10→8→7 재선별·원본 payload 불변·Trim/Split 계승과 양 단계의
Revision 입력 선택도 확인했다. 실제 엔진·로봇·학습 실행 검증은 아니다.

최종 전체는 **1,130 passed / 70 failed / 28 errors**다. 직전 전체 결과와 실패/오류 ID
98개가 모두 같으며 신규 실패는 0개다. Workbench wheel의 Python 모듈 114개가 현재
소스 bytes와 일치하고 compile되며 새 선택창을 포함한다. wheel 설치는 하지 않았다.
근거는 `/tmp/revision-subset-focused.xml`, `/tmp/revision-inputs-final.log`,
`/tmp/revision-subset-full.xml`, `/tmp/revision-subset-regression-comparison.json`,
`/tmp/revision-selected-eight.json` 및 `/tmp/revision-selected-eight.png`다.

주의 표시 안정화 후속 검사는 20개 통과했다. 사용자 `new_r001.json`을 실제 Qt에서 열어
`8 Episode`·`확인 필요 0`과 1·2번 경고 해소를 확인했고, Revision/원본 run.json SHA는
불변이다. 수정 전 두 Episode의 EE 정지 비율과 정지 명령 비율은 원본/선별본에서
같았으나, 선별된 8개로 비교 기준을 다시 계산하면서 경고가 추가된 것이 원인이었다.
이제 원본 기준을 유지하되 Trim 수치는 재계산한다. 근거는
`/tmp/revision-quality-focused.xml`, `/tmp/revision-quality-full.xml`,
`/tmp/revision-quality-regression-comparison.json`, `/tmp/revision-quality-eight.png`다.

실제 로컬 `demo-b633eb88-retry6`(10 Episode/3,986 frame)을 읽기 전용으로 열었다.
짧은 시간 주의 2개, 원 Scene 기반 로봇/물체 표시, 1× 영상의 약30 표시 frame/s,
축약 Mesh 보기의 약24 표시 frame/s를 짧은 offscreen Qt 관측에서 확인했다.
전체 하드웨어·모든 Dataset의 FPS 보장은 아니다. 기존 영상에 이미 들어간
초록색 tool0 표시는 원 MP4를 편집하지 않으므로 그대로 보인다.

초기 재생 개편의 관련 회귀는 99개 통과했다. Source 문장 계승·자동 선택/개수 표시 후속
검사는 실제 Qt/Backend 경로 24개 통과, 전체 회귀는 1,112 passed / 70 failed / 28 errors이며,
이전 실행과 비교한 신규 실패/오류 ID는 0개다. 기존 실패를 이번 기능의
성공으로 합산하지 않는다. 빠른 Seek·되감기, 네 Dataset 종류, Trim/Revision,
누락 Camera의 이전 프레임 차단, 창 재열기와 소유 Worker/임시 Preview 정리를
별도 실제 Qt/Backend 경로로 확인했다. JUnit과 화면 확인 자료는 `/tmp/curation-*`에
두었고 대용량 Evidence 폴더를 새로 만들지 않았다.

</details>
