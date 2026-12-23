# Phase 10C — Laya CPU Inference Readiness & Harness Scoring Benchmark

구현/합성 검증과 실제 모델 검증을 구분한다. 모델·패키지 다운로드, 설치, 실제 Laya/Worker/Docker/OpenAI/Agent/SOC 실행은 0회다. Phase 6A BLOCKED/INCONCLUSIVE와 이전 승인·Receipt·실행 마커를 유지한다. 이번 자료는 실행 승인이 아니다.

## 공급망 확인

선택 후보는 논리 모델 `convaiinnovations/laya-multilingual`, 실제 배포 repository `convaiinnovations/laya`의 `multilingual` subfolder, revision `1c5edc17a7acd8701df6fc341c0d179f1c62c982`다. 두 repository의 revision을 혼용하지 않는다. [공식 체크포인트 목록](https://raw.githubusercontent.com/NandhaKishorM/laya/main/verify/checkpoints.json)과 [고정 weights 메타데이터](https://huggingface.co/convaiinnovations/laya/blob/1c5edc17a7acd8701df6fc341c0d179f1c62c982/multilingual/model.safetensors)는 weights 643,835,514 bytes, SHA-256 `9d628fd971b700382ac6f65920a86f149777b2e748e0c955fb3b19695aa8f204`를 게시한다. 이는 publisher 정보이며 로컬 검증 완료가 아니다.

| 상대 파일 | 원격 크기 | 원격 SHA-256 | 로컬 상태 |
|---|---|---|---|
| model.safetensors | 643835514 bytes | 위 해시 | 지정 모델 미확보 |
| tokenizer/tokenizer.json | 34.4 MB 표시, 정확한 bytes UNKNOWN | `609d8f4c067cd3950f88594c5a802616cea245823836ef5848ee4fc40aab5b6f` | 미확보 |
| tokenizer/tokenizer_config.json | 524 bytes | UNKNOWN | 미확보 |
| encoder/config.json | 1.94 kB 표시, 정확한 bytes UNKNOWN | UNKNOWN | 미확보 |
| rl_agent_config.json | 472 bytes | UNKNOWN | 미확보 |

[Tokenizer 메타데이터](https://huggingface.co/convaiinnovations/laya/blob/1c5edc17a7acd8701df6fc341c0d179f1c62c982/multilingual/tokenizer/tokenizer.json)와 [고정 tree](https://huggingface.co/convaiinnovations/laya/tree/1c5edc17a7acd8701df6fc341c0d179f1c62c982/multilingual)를 확인했다. 표시된 디렉터리 약 678 MB는 정확한 수신량 상한이 아니다. 보조 파일 전체 hash/bytes, 전체 다운로드량 및 GitHub 실행 코드 commit pin은 UNKNOWN이다. 공식 API의 상세 metadata endpoint가 조회 도구에서 열리지 않은 사실도 기록한다. 모델 본문을 다운로드하거나 표시된 JSON을 재직렬화해 원본 파일 해시라고 주장하지 않는다.

[모델 카드](https://huggingface.co/convaiinnovations/laya/blob/1c5edc17a7acd8701df6fc341c0d179f1c62c982/README.md)와 [코드 라이선스](https://raw.githubusercontent.com/NandhaKishorM/laya/main/LICENSE)는 Apache-2.0이다. 재배포 고지·encoder/tokenizer 및 전이 의존성 라이선스 inventory는 별도 검토 대상이다. 모델 카드의 속도·보정 주장이나 GPU 실험을 현재 WSL2 Harness 추천 성능으로 승계하지 않는다.

[선언 의존성](https://raw.githubusercontent.com/NandhaKishorM/laya/main/pyproject.toml)은 Laya 0.4.12 / Python>=3.10, torch>=2, transformers>=4.48, safetensors>=0.4, huggingface_hub>=0.20, numpy>=1.20이다. fast/serve/onnx 등 선택 extra는 기본 후보에서 제외한다. 이것은 정확한 lock이 아니다. [encoder config](https://huggingface.co/convaiinnovations/laya/blob/1c5edc17a7acd8701df6fc341c0d179f1c62c982/multilingual/encoder/config.json)는 modernbert 및 transformers_version 5.0.0을 기록하므로 선언 최저 버전만으로 호환성을 보장하지 않는다.

기존 SOC 관련 보관 경로의 Torch 2.14.1+cpu와 NumPy 2.5.3 Wheel을 읽기 전용으로 확인했다. 기존 해시와 재계산한 전체 Wheel SHA가 일치하고, 기존 `verify_distribution_metadata`로 METADATA identity/Requires-Python/Requires-Dist를 검증했다. Python 3.12.14는 두 파일의 Requires-Python 범위에 든다. RECORD 전체·native ABI·import·CPU 실행은 이번 단계에서 재검증하지 않았으며 이 파일들을 설치 승인에 자동 편입하지 않는다. 정확한 크기·해시는 dependency-inventory.json에 있다. Torch의 활성 기본 요구사항(filelock, typing-extensions, setuptools, sympy, networkx, jinja2, fsspec)과 Laya/Transformers 등의 전체 전이 closure는 미확정이다. 현재 프로젝트 venv에는 Laya/Torch/Transformers/Safetensors/Hub/NumPy 배포가 설치되어 있지 않다. 다른 사용자 환경과 SOC 모델 경로는 조사/변경하지 않았다.

### 모델 로딩·원격 코드

[Agent 구현](https://raw.githubusercontent.com/NandhaKishorM/laya/main/laya/agent.py)은 device=cpu, eager, compile/fast 비활성, local expected_sha256 검사를 제공한다. local 경로 부재 시 다운로드 경로와 tokenizer 설정 수정 경로도 있다. [모델 생성 경로](https://raw.githubusercontent.com/NandhaKishorM/laya/main/laya/common.py)는 로컬 encoder config를 사용하거나 pretrained fallback을 호출한다. 코드/의존성 import 자체도 실행 코드다.

현재 Agent 생성자는 trust_remote_code 인자를 노출하지 않으며 검토한 두 소스에 True 설정은 발견하지 못했다. 이것을 실제 로더의 False 강제 검증으로 승격하지 않는다. 검토된 Transformers 이미지·코드에서 원격 코드 비활성/로컬 전용 로딩이 확정되기 전까지 BLOCKED다. 원격 Python 파일은 모델 manifest에서 허용하지 않는다. 고정 tokenizer config는 PreTrainedTokenizerFast와 dictionary 형식 extra_special_tokens를 표시해 기존 repair 조건과 충돌하지 않을 가능성이 있지만, 정확한 hash와 read-only 모델 로딩 성공은 아직 확인하지 않았다. 보안 완화나 원본 config 자동 패치는 하지 않는다.

## 현재 WSL2 자원과 실행 예산

hardware-sample.json은 free -h, /proc/meminfo, /proc/pressure/memory, nproc, Python 버전을 읽기 전용으로 수집한다. 관측 시 WSL2 총 RAM 8,192,147,456 bytes(7.63GiB), MemAvailable 4,291,223,552 bytes(4.00GiB), Swap 2GiB 중 약 0.86GiB 사용, CPU affinity/nproc 12, Python 3.12.14였다. 메모리 PSI some/full avg10/60/300은 0이었다. 순간 available과 이전 Swap 사용은 다른 지표다. Windows 물리 RAM은 이번에 측정하지 않았으며 과거 사용자 제공 16GB와 WSL 할당량을 구분한다. /dev/dxg는 존재하지만 GPU 연산 지원은 UNKNOWN이다. Fixture의 GPU 없음은 합성 선언이며 실제 GPU 실측으로 표시하지 않는다.

| 항목 | 제안 / 구현 경계 |
|---|---|
| 프로세스/동시성 | 기존 Docker CPU Worker, 공유 HostHarnessManager 1슬롯, 같은 SQLite ledger |
| CPU | 1 core quota, native/torch intra/inter-op thread 1, GPU 미사용 |
| RAM | 2GiB cgroup 상한, swap=0, 별도 available headroom 1GiB. 실행 직전 재측정 |
| 시간 | Worker 프로세스 총 30초(사전 staging·정리는 별도), 초기화 20초 + 추론 10초를 새 WorkerPlan의 선택적 단계 예산으로 결합 |
| 입력/출력 | Context 16KiB, stdout 32KiB, 유효 후보 최대3, sequence 검토안1024 tokens |
| 격리 | network=none, private 최소 env, UID10001, RO root/model/engine/input, cap-drop ALL, nnp, seccomp, 별도 User Namespace |
| 쓰기 | 기존 16MiB /output tmpfs만 허용; host credential/home/socket mount 없음 |
| 실패 | 첫 실패 중단, 재시도/예산 상향 없음. 종료/정리 미확인 시 staging·예약·ledger 보존 |

단계 Deadline은 기존 bounded 도구를 재사용한다. None 기본값은 기존 전체 Timeout 동작/JSON을 유지한다. 둘 다 설정하면 합이 전체 예산 이하여야 하며 한쪽만 설정하면 거부한다. child Timeout exit73을 부모가 TIMEOUT으로 분류한다. 실제 Docker/cgroup/namespace enforcement는 이번에 실행하지 않았고, 단계 Timer도 Mock으로만 검증했다. native 작업의 지연된 signal 처리는 host 전체 deadline과 종료 확인이 보완한다. 제한 없는 subprocess·venv를 Sandbox로 사용하지 않는다.

현재 available은 2GiB+1GiB 검토 예산보다 크지만 모델이 그 안에서 로드된다는 뜻은 아니다. Swap을 추가 RAM으로 계산하지 않는다. PSI 상승·available 부족/UNKNOWN·기존 예약·모델 peak 불명 시 실행을 차단한다. 모델 로딩/추론 RSS·native ABI·1024 tokens의 전체 입력 수용과 시간 예산은 NOT_TESTED다. 승인 후 OOM/Timeout이 발생해도 자동 확장하지 않는다.

## Benchmark Fixture / 3-Candidate 정책

`benchmark/scoring.py`의 benchmark_fixture(INITIAL/ADAPTATION)는 결정적인 UUID/semantic hash의 구조화된 합성 프로필과 관측값을 만든다. Agent 역할은 CPU 영상 분석이라는 선언이며 실제 영상 Agent 분석·실행·성능 증거가 아니다. HostProfile의 실제 자원은 UNKNOWN이고 Target CPU4/RAM4GiB/GPU없음은 DECLARED다.

| INITIAL | CPU | RAM | 목적 |
|---|---:|---:|---|
| A | 1 | 1GiB | 자원 절약 |
| B | 2 | 2GiB | 균형 |
| C | 3 | 3GiB | 지연 개선 후보 |

합성 Agent 최소 요구 CPU1/RAM1GiB를 명시해 세 후보가 Core FIT/PASS를 통과하는 Fixture다. 다른 요구사항이나 실제 Agent에 대한 적합성 보장이 아니다.

ADAPTATION은 기존 CPU2/RAM2GiB 설정, CPU 사용률0.95 fraction, RAM peak floor(1.4GiB) bytes, 지연1.2s/목표1.0s를 **SIMULATED** BenchmarkResult로 기록한다. 뒤의 시간 수치는 목표 미달 검증을 위한 추가 합성 값이다. 실측으로 승격하지 않는다.

| 후보 | 설정 변경 | Core/Scoring 경계 |
|---|---|---|
| M1 | CPU2→3, RAM2GiB | 기존 ConfigurationPatch/자원 검사, FIT/PASS이면 평가 |
| M2 | CPU2, RAM2→3GiB | 동일 검사, FIT/PASS이면 평가 |
| M3 | CPU2/RAM2GiB, worker1→2 제안 | 승인된 NumericConfiguration/argv 슬롯이 없어 UNKNOWN으로 제외 |

M3를 단순히 CPU/RAM이 같은 정상 후보로 치환하지 않는다. 세 제안을 모두 보존하고 Core 증거와 제외 사유를 기록하며 실제 비교 집합은 M1/M2 두 개다. M3 도입에는 기존 NumericConfiguration/Optimizer 인터페이스와 자원·기능 검토가 먼저 필요하다. 새 worker-count 실행 경로를 만들지 않았다.

기존 Scoring은 실측 ADAPTATION 입력만 받는다. 합성 비교는 명시적인 `adaptation_fixture_context`를 사용하며 backend=MOCK/mode=ADVISORY에만 허용한다. benchmark_evidence=SIMULATED를 hash와 출력에 남긴다. 실제 WorkerRequest와 비-Mock Advisor는 합성 Benchmark를 거부한다. UNKNOWN을 실측으로 바꾸거나 실행 정책을 완화하지 않는다.

## 비교 설계와 지표

| 구성 | 이번 오프라인 상태 | 후속 실험 |
|---|---|---|
| A OpenAI+Core | Core 입력만 준비, 실제 OpenAI 추천 없음 | 새 CONNECT 후 Laya 비활성 추천 |
| B OpenAI+Mock+Core | 고정 Mock 점수/계약 검증, 실제 LLM 추천 없음 | 별도 Mock LLM 및 Privacy/승인 회귀 재사용 |
| C OpenAI+Laya+Core | NOT_RUN, 모든 성능/비용 UNKNOWN | 별도 모델 Worker 승인 및 새 CONNECT 이후 비교 |

case hash와 유효 candidate-set hash가 다른 행은 비교를 거부한다. 각 점수 기록은 모델/정책/입력/목적/후보 집합 hash에 연결된다. 원본 후보·Baseline을 바꾸지 않는다. 원문 로그/Agent 소스는 모델에 보내지 않고 scores/숫자 요약은 외부 참고 데이터로만 취급한다. 높은 Laya 점수로 Core 부적합이나 Evaluator 기준을 뒤집을 수 없다.

- 추천 품질: 사전 고정된 독립 정답/평가자 근거가 확보되기 전에는 accuracy=null. Mock 점수의 정렬을 정답으로 삼지 않는다.
- Compatibility 위반률: 제안 ID를 현재 Core 증거와 대조한 정적 규칙 비율이다. 제안이 없으면 null이며 실제 실행 성공률이 아니다.
- 실제 개선율: 기존 BaselineRunner/Benchmark/Evaluator, 기능 동등성·최소 반복·최소 개선/자원 evidence 정책으로만 판정한다. 현재 null, Baseline 유지.
- 초기화/추론 지연·CPU: 별도 시작/ready/end 시각 및 WorkerReceipt CPU seconds. 현재 모두 null.
- Peak RSS: 로딩/추론 단계별 host cgroup sampler가 필요하다. 기존 child ru_maxrss는 수명 누적값이므로 두 단계 peak로 복제하지 않는다.
- 토큰/비용: 승인된 OpenAI 요청의 Input/Output/Total/Thinking usage와 당시 가격 evidence. 미측정은 null, 자동 fallback/retry 없음.
- 실패 복구: Timeout/OOM/Schema/cleanup 불명/SQLite 중단을 구분하고 종료 확인 후에만 자원을 반환한다.

ScoringBenchmarkObservation은 현재 오프라인 전용 계약이다. NOT_RUN을 성공으로 바꾸거나 미실측 RSS/토큰/비용을 채우면 거부한다. 실제 실험에는 별도 승인된 Receipt 기반 관측 계약을 사용해야 하며 기존 오프라인 행을 덮어쓰지 않는다.

## Phase 10C-R1 최소 조건

1. 모델 5개 파일의 정확한 bytes/hash와 전체 immutable manifest, upstream 코드 commit 확보. 필요한 추가 파일이 발견되면 새 검토.
2. Laya 및 전체 CPU 전이 의존성의 정확한 Wheel/해시·RECORD/라이선스/ABI 정적 검증. 기존 Torch/NumPy 재사용 여부도 새 계획에 결합.
3. CPU offline 이미지·Python/Docker/엔진 hash, local-only/trust_remote_code=False 로딩 경계 확인.
4. read-only 모델 구성과 Namespace/cgroup/CPU/RAM/PID/네트워크/종료 probe를 별도 승인 범위로 검토.
5. 입력·목적·유효 후보 집합·Model/정책/구현·단계/전체 Timeout·출력/ledger·만료를 고정한 새 TOOL 검토 자료.
6. 첫 실제 검증은 INITIAL Worker 최대1회 제안. ADAPTATION 및 OpenAI 비교·추가 요청·Agent Benchmark는 각각 별도 승인. 실패 시 자동 재실행하지 않음.

현재는 위 항목이 미충족이므로 execution-approval-review.json은 BLOCKED_NOT_EXECUTABLE, approval_id/command_argv/request=null이다. 고정되지 않은 Docker 이미지나 존재하지 않는 CLI 명령을 실행 가능한 것처럼 제공하지 않는다. 기존 R7/Live/10B 검토 자료는 재사용하지 않는다.
