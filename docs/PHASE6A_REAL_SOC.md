# Phase 6A — Real SOC Agent 준비 및 미완료 보고

최신 방향 보완은 [독립 환경 생성·Harness 적응 보고서](PHASE6A_ENVIRONMENTS.md)를 따른다. 아래 내용은 보존한 준비 이력이다. 이후 승인된 Native 진단은 Quality에서 실패했고, 별도 import-only 5개는 성공했으나 기존 ML 환경을 참조했다. 현재 새 빈 uv 환경 생성까지 확인했으며 SOC 독립 환경의 기능 검증은 INCONCLUSIVE다. 과거의 실행 승인 대기 표현을 현재 승인의 재사용 근거로 삼지 않는다.

2026-10-15 KST. **INCONCLUSIVE / 미완료**. 실제 SOC 소스를 정적으로 분석하고 검토용 Container Harness를 생성했다. Agent import/실행, 의존성 설치, 이미지 빌드, Baseline 실측, 후보 실험은 수행하지 않았다. 패키지 생성·무결성 검증을 실제 실행 성공으로 해석하지 않는다.

아래 최초 준비 기록의 Docker/네트워크 차단은 당시 환경의 이력이다. 현재 기준 커밋과 실행 검토 상태는 문서 끝의 **e7ffeb9 고정 및 Native/Container 추가 조건** 절을 따른다. 과거 v3/v4 승인 요청은 사용하지 않는다. 최초 패키지와 이후 부분 산출물은 덮어쓰지 않았다.

## 최초 사전 점검 기록

- Harness 시작 상태: `main`, `ee2af03`, 작업 트리 clean. 로컬 `origin/main`도 같은 커밋이다. `git ls-remote --heads origin`은 github.com DNS 해석 실패로 원격 최신 상태를 확인하지 못했다.
- Python 3.12.14, uv 0.12.8, 프로젝트 `.venv` 사용. `env -u VIRTUAL_ENV UV_CACHE_DIR=.cache/uv uv sync --locked --offline` 성공(13 resolved/12 checked). 다른 프로젝트 환경은 수정하지 않았다.
- Linux x86_64. Docker CLI 29.1.3 / Compose 2.40.3은 존재하지만 Engine 소켓 접근은 permission denied다. 소켓·그룹·권한 변경이나 우회 실행은 하지 않았다.
- Harness AGENTS.md와 docs 7개, SOC AGENTS.md 및 선택 경로의 소스·관련 문서를 검토했다. SOC 전체 문서의 운영 기능을 이번 실행 범위로 승인한 것은 아니다.
- Phase 5C~5D의 exact source/package/plan 승인과 unknown 검토, 데이터 승인, 후보별 정확한 diff 승인, 최소 3회 실측·품질 gate를 유지한다. 승인 객체를 자동 생성하지 않았다.

## Real Agent Requirements Report

| 항목 | 확인 내용 및 미확인 범위 |
| --- | --- |
| Agent 위치 | `<workspace>/autonomous-soc-agent` 실제 존재. `src/soc_agent` Python 패키지 |
| Git revision | `6cc6643a9e2b1964178956d2b8bd3782b0583b78`. 기존 수정·untracked 파일 다수 있음. HEAD를 현재 소스 전체의 식별자로 사용하지 않음 |
| Agent Source Hash | `56cd1d7aeb994227a801f7c0aff375b59b5123413d5bb4a3fb2fddd9fe41323f`. 기존 Analyzer가 분석한 705개 파일의 경로/내용 SHA-256 지문. 전체 저장소 백업 해시가 아님 |
| Python / OS / Architecture | Agent 선언 Python >=3.12. 제안 실행 환경 Python 3.12/Linux amd64. Agent의 OS·architecture 필수 요구는 UNKNOWN. 다른 장비는 미검증 |
| Runtime Dependencies | numpy >=2.5.3, pydantic >=2.13.5, pydantic-settings >=2.15.0, python-dotenv >=1.2.3, scikit-learn >=1.9.1, xgboost >=3.4.1. uv.lock에는 각각 2.5.3/2.13.5/2.15.0/1.2.3/1.9.1/3.4.1이 있고 선언 만족. 이는 정적 metadata 비교이며 wheel 가용성·ABI·설치 성공의 증거가 아님 |
| Build Dependencies | pyproject의 uv_build >=0.12.8,<0.13.0. 생성 Dockerfile은 PROJECT 설치. 실제 설치/해결된 container dependency lock은 없음 |
| Entry Point | `python -B -m soc_agent.demo seed --directory /tmp/soc-harness --scenario b`. 기존 CLI를 그대로 사용. `serve` 및 Linux live runtime은 실행 대상에서 제외 |
| Required Data | `demo/scenarios.py`의 고정 합성 authentication scenario b. 2026-01-01, demo-bob, 실패 3회, 문서용 IP. 외부 데이터·운영 로그·모델 artifact 없음. 입력 함수 소스 해시를 report에 기록. 외부 LocalFilePipeline 연결은 미검증 |
| Required Tools | compose_demo가 synthetic read_demo_authentication/read_demo_network와 simulated disable_demo_account를 등록. 선택된 seed 경로는 ingest/start/step만 수행하며 승인/response execute를 제출하지 않음. 실제 Tool 호출·결과는 실행 전이므로 UNKNOWN |
| Environment Variables | 선택 seed 경로의 CLI에는 필수 credential 선언 없음. 전체 정적 분석에서 SystemRoot, SOC_EXTERNAL_ARTIFACT_ROOT, SOC_EXTERNAL_INFERENCE_PYTHON, RUN_LIVE_LLM_TESTS 이름을 발견. 선택 경로의 필수성은 UNKNOWN이며 바인딩하지 않음. 환경/비밀 파일 및 실제 자격 증명 값은 열람·출력하지 않음 |
| Network Requirements | 선택 seed는 scripted DemoLLM과 로컬 합성 Tool 사용. runtime network none. 빌드의 기반 이미지/패키지 다운로드는 별도 네트워크 또는 사전 준비 이미지가 필요하며 미승인·미실행 |
| Filesystem Requirements | 설치된 Python package와 dashboard/style.css 필요. `/tmp/soc-harness`에 0700 전용 디렉터리·SQLite·manifest 생성. 원본/호스트 mount 없음. 읽기 전용 분석은 외부 시스템에 대한 의미이며 container rootfs 전체 read-only는 아님 |
| Hardware Requirements | 제안 CPU 2코어/RAM 1GiB/PID 256. 최소 필요량을 측정한 값이 아님. GPU/CUDA 모델 실행은 선택하지 않으며 실제 최소 메모리·CPU 요구는 UNKNOWN |
| Unknown Requirements | dependency ABI/설치, 동적 import/추가 자산 완전성, image digest, 실제 실행 성공, runtime 환경 필수성, 실제 Tool 결과·품질·자원 사용량. source_complete UNKNOWN 유지 |
| Functional Evaluation Contract | 아래 계약은 제안이며 구현/실행되지 않았다. 단순 stdout 동일성이나 exit 0만으로 기능 품질 PASS 처리하지 않음 |

## 기능 평가 및 승인 전 준비 조건

의미적 평가에는 고정 scenario b와 source hash, 평가기 hash를 연결해야 한다. 새 전용 상태에서 synthetic ingestion → 실제 read-only 조사 → Evidence/trace 생성 → 사람 승인 대기 경계를 확인하고, 실제 response 실행 0건, 승인 생성 0건, 모델 미설정의 not_run 상태를 검증해야 한다. 예상 Tool 성공/실패 수와 trace 상태는 기존 SOC 시나리오 계약을 검토해 고정해야 한다. Agent의 UUID·시각·SQLite 식별자는 실행마다 달라지므로 원시 DB/로그 bytes 동일성을 품질 기준으로 삼을 수 없다.

현재 Phase 5 evaluator는 exact stdout 비교다. 선택 CLI의 고정 안내문만으로는 위 의미적 기준을 증명하지 못한다. 독립 읽기 전용 상태 평가 adapter가 필요하며 아직 구현하지 않았다. Agent 소스 수정이나 출력 하드코딩으로 평가를 대신하지 않는다.

실행 승인 요청은 Docker 접근 복구, 설치 전략/고정 이미지·의존성, 소스 완전성 검토, 의미적 평가기와 기대값이 준비된 다음 정확한 source/bundle/spec/manifest/data/evaluator 해시를 제시하고 한다. 사용자 요청 §5에 따른 별도 승인이 필요하다. 현재 승인 객체는 없고 실행을 시도하지 않았다. 모든 후보는 Baseline의 실제 병목 증거 확보 후 제안하고 Phase 5C~5D exact 계획별 승인을 받아야 한다.

## 생성 패키지와 호환성 문제

`PortingManager.prepare_harness`가 기존 CompatibilityEngine → HarnessSpecificationGenerator → ContainerHarnessBuilder를 연결한다. 실행 권한·정책을 변경하지 않는다. `porting.soc`는 AgentAnalyzer와 AgentDataRequirementAnalyzer로 정적 snapshot을 기록하고 명시적 allowlist로 package를 준비하는 CLI다.

로컬 Git 제외 산출물: `artifacts/phase6a-soc-review-20261015-v3/`. 원본 Agent를 소스 커밋에 포함하지 않는다.

```text
agent.json / host.json / target.json / request.json
data-requirements.json
inconclusive.json
harness-f1d8b177-4bf3-56f6-b010-2f2790353e28/
  Dockerfile / compose.yaml / harness.yaml / manifest.json
  agent/                 # 369개 명시적 runtime source/metadata/assets
  ...                    # 기존 Builder의 환경 템플릿·안내·해시
```

- source bundle SHA-256: `3b8bd248f74be4c81bc28ab8bf3246b7c274c9986f15a433aec5eeca8974b746`
- specification SHA-256: `2a4e4737d7c92556707b437600d4416894ef9aa3953679e39d4b05b8cba04c49`
- manifest bytes SHA-256: `f63843e70f82f49743c63d6f40cd1b7a598a54971fbe5672fbd65d72ff3ea352`

소스 allowlist는 src/soc_agent의 Python 파일, pyproject.toml, README.md, dashboard/style.css다. 테스트·Git·가상환경·모델 파일·비밀 파일을 복사하지 않는다. 런타임 package의 동적 import가 많아 임의로 하위 모듈을 삭제하지 않았으며, source completeness는 여전히 UNKNOWN이다. CSS는 `api/dashboard/render.py`가 import 시 읽으므로 Python 파일만 복사하면 실패할 수 있다.

기존 authentication CLI의 외부 JSON 이벤트 경로도 조사했다. 기존 pipeline JSON 출력은 배열인데 그 CLI는 단일 객체를 기대하며, Incident UUID 출력도 exact stdout 평가와 맞지 않는다. 이번에는 기존 built-in seed 경로를 선택했다. 이는 외부 JSON 데이터 연결 문제가 해결되었다는 의미가 아니다.

생성 설정은 UID/GID 65532, privileged=false, cap_drop ALL, no-new-privileges, network none, CPU 2/RAM 1073741824/PID 256, mounts/environment references 없음이다. Compose 파일과 Dockerfile은 생성되었지만 실제 inspect·cgroup 강제 적용은 미검증이다. SQLite를 위한 disposable container 쓰기 공간만 제안하며 host 원본을 쓰기 가능하게 노출하지 않는다.

준비 중 첫 시도는 AgentSource의 created_at 메타데이터까지 비교해 불변 검사가 잘못 실패했다. 내용 해시·파일별 해시 비교로 수정했고 별도 새 디렉터리 v2/v3에 준비했다. 이전 부분 산출물은 보존하며 v3만 최신 검토 자료다. 재생성은 기존 출력 덮어쓰기를 거절한다.

## Baseline / 후보 / 비교 / 최종 패키지

`inconclusive.json`에 계획 warmup 1회/측정 3회, 실제 runs=[], 시간·CPU·RAM·성공률·Timeout/OOM·데이터 지연·Tool 결과 null, functional UNKNOWN을 기록했다. 이 파일은 미실행 준비 보고서이며 BaselineResult 형식의 실측 JSON이 아니다. 후보 기록은 빈 배열이다. Baseline 증거 없이 CPU/RAM 후보 2개를 임의 생성하지 않았다.

최종 판정은 INCONCLUSIVE_NO_MEASURED_BASELINE. Validated Package 없음. 검토용 Generated Harness만 있으며 최적화 채택/성능 향상 판단 없음. 기존 생성 패키지 및 원본 SOC 저장소는 변경하지 않았다. 원본 불변 확인 범위는 분석 대상 파일과 패키지에 선택한 추가 자산의 전후 해시이며 전체 저장소 백업 검증은 아니다.

## 검증

- 변경 전 `.venv/bin/pytest -q`: **311 passed, 1 failed, 16 skipped**. 실패는 `test_directory_mount_cannot_smuggle_sockets`의 AF_UNIX bind가 환경에서 EPERM으로 금지됨. 기존 테스트를 삭제/skip 처리하지 않았다.
- 신규 준비 테스트: Agent 실행 시 예외를 내는 fixture의 정적 분석, 의존성 lock 비교, CSS 누락, 소스/출력 overlap·symlink 차단, source 경쟁 변경 차단, 패키지 생성/변조 탐지, 정책 유지, JSON 복원·미실측 null, 원본 bytes 보존. fixture는 실제 SOC 실행 검증이 아니다.
- 실제 SOC: 위 CLI로 정적 분석 705개·패키지 369개 생성, Builder.verify 및 전후 source/asset SHA 검사 성공. 의존성 설치는 수행하지 않음.
- `.venv/bin/pytest --run-docker -q tests/integration --maxfail=1`: **1 setup error**, Docker info permission denied. Agent 실행 단계에 도달하지 않음. 나머지 통합 테스트 미실행.
- 최종 전체 pytest/Ruff 결과는 아래 최종 검증 기록 참조. 기본 Docker skip은 통과 증거가 아니다.

최종 검증 기록:

| 명령 | 결과 |
| --- | --- |
| `.venv/bin/pytest -q --junitxml=artifacts/phase6a-soc-review-20261015-v3/pytest.xml` | 318 passed / 1 failed / 16 skipped, exit 1. 신규 7개 통과. 실패는 변경 전과 같은 AF_UNIX bind EPERM |
| `.venv/bin/ruff check .` | PASS, exit 0 |
| `.venv/bin/ruff format --check .` | 66 files already formatted, exit 0 |
| `git diff --check` | PASS, exit 0 |

검토용 패키지 재생성 명령(출력 경로는 매번 존재하지 않는 새 경로):

```bash
.venv/bin/python -m adaptive_agent_harness.porting.soc \
  --source <workspace>/autonomous-soc-agent \
  --output <repo>/artifacts/phase6a-new-review
```

Agent/Host/Target/request/data 요구사항은 기존 Pydantic 계약 JSON이다. `inconclusive.json`은 별도 preparation-v1 요약이며 BaselineResult/ExperimentOutcome으로 로드하지 않는다. 실제 실행 결과가 없어 해당 저장소의 실제 SOC 결과 복원 검증은 미완료다. 준비 JSON의 재파싱과 패키지 manifest 검증만 수행했다.

## 다음 단계와 Git

1. Docker Engine 및 Unix socket 테스트가 허용되는 실행 환경을 제공하고 기존 전체 회귀를 통과시킨다.
2. 의존성·이미지·source completeness와 의미적 평가 adapter를 확정한다. 필요 빌드 네트워크도 별도로 명시한다.
3. 정확한 실행 패키지/데이터/Tool/권한/평가 기준에 대한 사용자 승인을 받은 뒤 warmup 1회와 동일 입력 실측 3회 이상을 수행한다.
4. 관측 병목에서 서로 다른 후보 2개 이상을 도출하고 각 diff 승인 후 실측·기능 평가·비교를 수행한다. 개선 없으면 기준 Harness 유지.

Phase 6A 완료 기준이 충족되지 않았으므로 요청된 완료 커밋 및 origin/main push는 수행하지 않는다. 원본 SOC 파일 수정/삭제/설치/커밋 없음. 외부 API, 실제 보안 대응, Scheduler, Coding Agent, 하드웨어·로봇·드론 실행은 미수행이다.

## 추가 준비·승인 대기 — 2026-10-15

이번 세션 시작 시 `main / ee2af03`과 원격 main이 일치했다. 기존 Phase 6A 준비 변경 7개 파일을 해시 및 private 사본으로 보존하고 이어서 작업했다. Docker Engine/CLI 29.1.3, Compose 2.40.3에 접근 가능하며 권한·그룹을 변경하지 않았다. 기준 전체 pytest는 319 passed / 16 skipped였고 기존 reference Docker 통합 16개는 549.91초에 모두 통과했다. 이 Docker 실행은 SOC Agent 실행이 아니다.

SOC 작업 트리의 동시 수정이 감지되어, 작업 트리 기반 v3의 실행 요청은 보류했다. 원본에는 쓰지 않고 SOC 커밋 `6cc6643a9e2b1964178956d2b8bd3782b0583b78`의 명시적 runtime Python/CSS/프로젝트 metadata 365개만 `artifacts/phase6a-soc-6cc6643-source/`에 복사했다. 각 파일의 Git blob object ID와 복사 bytes를 대조했다. 원본 repository 전체 또는 계속 변하는 작업 트리의 불변성을 주장하지 않으며, 이번 실험에 선택한 고정 코드 스냅샷의 불변성을 검증한다.

당시 검토 산출물은 `artifacts/phase6a-reviewed-20261015-v4/`다. 이후 e7ffeb9 고정 요구로 실행 대상에서 제외했다. 분석된 코드 지문, 복사한 Agent payload와 Harness 평가기를 구분한다.

| 항목 | 값 |
| --- | --- |
| Agent Source SHA-256 | `f55152b374c8be3bda1da917978d211070c6a61f9eac05dcf20efb170d13d2b5` |
| Copied source bundle SHA-256 | `a5fe21e27f692fb36f036a7ec4c6becf787eb25fc3a5a96f8b21e2dc22134aba` |
| Specification SHA-256 | `8e6275aeacea8ce24c0b436694916f2b4f70a4a6fca715c9043e88204c32c61a` |
| Manifest SHA-256 | `76d458f44741d85d961d801f75bbbe473d3419b7f803c833b14d69c7bf704bd4` |
| Evaluator SHA-256 | `fa4ff2c47c4a0379bcfddbc2307a27a41fdfebddb62d1b218030aeb35359d3af` |
| Evaluated input SHA-256 | `21f1a8f147b992a823938c0fdff71e822f0ac7ccda919b4bf3590dfd4bf60570` |
| Package | `harness-069364e0-57a8-5324-8a97-9a53ac38c091` |
| Base image | `python@sha256:a6e34c598f2467ed0e9a8d349809fcd8b5c603269512df273a0bb1784edc11b1`, Linux amd64 |
| Execution approval / actual runs | absent / 0 |

`porting.soc_trial.prepare_trial`는 기존 정적 준비·Porting Manager·LocalFilePipeline·Generator·Builder를 연결한다. 사용자 요청이 허용한 자체 합성 selector 데이터의 읽기·검증 승인과 Agent 실행 승인은 별개다. 데이터 승인은 새로 만든 공개 합성 입력의 준비만 가리키며 실행 승인은 생성하지 않는다. 원본 데이터·자격 증명·운영 로그·원본 Git/가상환경은 포함하지 않는다.

데이터는 JSONL 10행의 `{"scenario":"b"}` selector다. 기존 Agent가 제공하는 `seed(..., scenario="b")` 인터페이스를 10개 독립된 임시 SQLite 상태에서 호출한다. 이벤트 내용은 고정 SOC source의 기존 `scenario_event("b")`에서 생성되며 Agent source hash가 그 버전을 묶는다. 임의 운영 이벤트 주입이나 전체 SOC 기능 검증이 아니다. Pipeline은 필수 string 필드 검사, buffer 1 record/256 bytes, 최대 10 records, 입력/출력 4096 bytes, 읽기 전용 `/opt/data/input.jsonl`을 사용한다. 준비 측정과 Agent 소비 시간은 구분한다.

`soc_evaluator.py`는 승인된 컨테이너에서만 Agent를 import한다. Host에서 모듈을 import하거나 준비 API를 실행하면 Agent 코드는 실행하지 않는다. UID 65532/container marker/fresh state를 추가 확인하되 이를 승인이나 sandbox의 대체 수단으로 취급하지 않는다. 기존 `open_demo`, checkpoint/Incident/Evidence/trace reader를 사용하여 실제 Tool 결과의 Incident·source digest 연결, failure 3/success 0, scripted assessment high, authoritative Incident severity info, 사람 대기/비종료, 모델 not_run, execution/review/authorizations 0, SQLite integrity를 검증한다. 검증한 실제 상태를 정규화해서 출력하며 단순 완료 문구/exit 0을 성공으로 취급하지 않는다. 이 한 시나리오의 scripted 계약이 실제 LLM·탐지 정확도·운영 SOC 기능 품질을 증명하지 않는다.

발견한 호환성 문제와 변경:

- 명령행 제어 문자·인라인 Python 실행 금지에 평가기 전달이 차단됐다. 정책을 완화하지 않고 해시가 명시된 `support_files`를 `harness/`에 별도 저장하고 root 소유/0444로 이미지에 복사한다. Agent source bundle과 분리하며 후보 패키지도 동일 파일을 보존한다. 추가/누락/해시/권한 변경을 검증한다.
- PROJECT 설치가 매번 의존성을 새로 선택하지 않도록 선택적 `resolved_requirements`를 추가했다. SOC uv.lock의 Linux/Python 3.12 runtime closure와 검토한 uv_build 0.12.8, 총 17개 버전을 고정한다. 바이너리 배포만 설치하고 프로젝트는 `--no-deps --no-build-isolation`으로 설치한다. 공개 PyPI에서 직접 runtime 선언 버전 및 backend 배포 파일 존재를 확인했으나 설치/ABI 성공이나 wheel-content hash 잠금을 주장하지 않는다. 컨테이너에서 실제 설치 버전을 다시 확인한다.
- 식별 LABEL을 의존성 설치 뒤로 옮겨 자원 설정만 다른 후보의 동일 의존성 layer 재사용을 허용한다. 기반 이미지·Agent source·의존성 버전은 변경하지 않는다.
- BaselinePlan의 선택적 `evaluator_sha256`으로 의미적 평가기 source hash를 비교 조건에 연결한다. None이면 기존 exact-stdout fingerprint 방식으로 동작하며 과거 JSON/API를 유지한다.

예정 실행: warmup 1회 + 측정 3회, 각 10개 합성 사례. CPU 2코어/RAM 1GiB/PID 256, UID/GID 65532, cap_drop ALL, no-new-privileges, privileged=false, runtime network none, host mounts/environment bindings 없음. 컨테이너 임시 SQLite를 위한 writable rootfs를 명시하며 원본/호스트 파일은 쓰기 가능하게 연결하지 않는다. 실행 120초/회, build 900초, 총 budget 3600초다. 공개 패키지 다운로드를 위한 build network만 별도로 요청했다. 실제 설치·ABI 및 선택 경로에서의 환경변수 필요성 등 14개 UNKNOWN의 명시적 검토가 필요하다.

추가 준비 테스트는 실제 Agent를 import하면 실패하는 fixture를 사용한다. semantic 계약 위반, 승인 부재 유지, 실제 파일 해시·readonly data/support 파일, pin 제한, 원본 bytes 보존을 검증한다. 이 시점의 Docker 없는 전체 테스트는 **336 passed / 16 skipped**였다. 이후 reference Docker 포함 전체 **352 passed / 534.00초**로 완료됐다. 실제 SOC 이미지 빌드·Baseline·후보·성능 개선은 미실행이었다. 위 v4 패키지의 실행 승인 요청은 이후 기준 커밋 고정으로 사용하지 않는다.

## e7ffeb9 고정 및 Native/Container 추가 조건 — 2026-10-15

**현재 판정: INCONCLUSIVE / 실제 SOC 실행 승인 대기.** Docker 접근 차단은 해소됐으나 기능 동등성 증거는 아직 없다. 기존 SOC 보고의 VERIFIED·WSL Journal 560건·Native 추론 결과를 이번 실험의 결과로 복사하지 않았다. 새 승인 요청은 아래 Native 3모델 진단에 한정하며 Container 실행 및 후보 승인 객체는 없다.

### 고정 소스와 Artifact

- SOC `git cat-file -t e7ffeb957b1ec4baf9ef7d42f1130278f6a4245b` → commit. 현재 HEAD도 같은 커밋이지만 미커밋 변경 다수가 있으므로 작업 트리는 실행 입력으로 사용하지 않는다.
- `git ls-tree`와 `git archive`로 해당 커밋의 runtime/test Python·CSS·프로젝트 metadata 700개를 `artifacts/phase6a-soc-e7ffeb9-source/`에 별도로 복사했다. 모든 파일 bytes와 Git blob object ID를 대조하고 0444로 저장했다. 원본 저장소의 checkout/설치/수정/커밋은 하지 않았다. 소유자의 변경까지 막는 mount 또는 ACL 보장은 아니므로 실행 직전 재해싱이 필요하다.
- Analyzer Source SHA-256: `a49de4811339d3441ea689edde8a9da2dfce8cbaea61ad8590676cbb06c95ead`. 분석 대상 파일의 지문이며 Git commit hash 또는 모델 inventory hash와 다르다.
- Snapshot provenance SHA-256: `4b5a2a32c47a4269eddd89cc882c2bb15c125beb9262698ba3b074e98e45d30c`.
- 공식 Catalog SHA-256 `c0764aa7e32a92e0baf3b271fc48ce50c1ac0a1c68084744de06677213a14a23`를 고정했다. 기존 임시 Native 환경의 모델 원본을 읽어서 **10개, 49,053,810 bytes 전부** 파일별 size/SHA와 대조했다. 새 `artifacts/phase6a-e7ffeb9-model-review/`에 허용된 10개만 읽기 전용 복사했다. 이 결과는 **HASH_VERIFIED**이며 모델 로딩·역직렬화 안전성·ABI·추론 성공을 뜻하지 않는다.
- Artifact inventory SHA-256: `12b927e0353665f406d22b35afb5879f133f07177a8daf06754593079af04388`. `integrity.json`에 10개 파일별 해시와 제한을 기록했다. 단일 파일 최대 48MiB, 총 64MiB, 정확히 10개, symlink/ancestor/traversal 금지, 실패 시 결과 디렉터리 생성 전 거절한다.
- 외부 계약 code pin은 SOC가 요구하는 `56293972d069dffaf564a390ab7a4c4554c2a2a5b2ab6be6f6f758b5ea3cce44`와 일치한다. 설치된 세 외부 패키지의 명시적 Python/JSON/CSV·METADATA 37개도 private snapshot에 읽기 전용 복사했다. 기존 환경과 가상환경에는 설치하거나 쓰지 않았다.

### 실행 전 고정한 동등성 기준

`contracts/equivalence.py`는 정확한 SOC revision, Agent/source/input/artifact/config/evaluator/dependency 지문을 연결한다. Native와 Container는 각각 새로운 Run ID를 가져야 하며 서로 다른 계획·동일 Run ID·이전 검증 요약은 비교 입력으로 거부한다. 숫자만 `abs(container-native) <= 1e-6 + 1e-5 * abs(native)`를 허용한다. NaN/Inf·shape/type 불일치는 거부하며 모델 label/class/identity와 정책·승인·상태/assessment 의미 지문은 정확히 같아야 한다. UTC/UUID 등 실행별 metadata를 의미적 사실로 비교하지 않도록 실제 수집기에서 사전 정의한 필드만 사용해야 한다.

비교 함수는 모든 10개 항목이 MATCH일 때만 VERIFIED/optimization_eligible=true를 반환한다. 실패·의미 불일치는 FAILED, 일부만 일치하면 PARTIALLY_VERIFIED, 모두 미확인이면 INCONCLUSIVE다. NOT_TESTED와 UNSUPPORTED를 빈 성공으로 바꾸지 않는다. 이 계약은 아직 실제 SOC 관측 생산자·후속 후보 실행기에 연결되지 않았으며 범용 IncubationEngine의 실행 권한을 바꾸지 않는다.

| 검증 항목 | 이번 Native 실행 | 이번 Container 실행 | 비교 |
| --- | --- | --- | --- |
| 초기화 및 종료 | NOT_TESTED | NOT_TESTED | NOT_TESTED |
| Artifact 로딩 | NOT_TESTED (정적 10파일 해시만 확인) | NOT_TESTED | NOT_TESTED |
| Quality / Edge / DNS 추론 | NOT_TESTED | NOT_TESTED | NOT_TESTED |
| SOCRuntime 상태 전이 | NOT_TESTED | NOT_TESTED | NOT_TESTED |
| Assessment | NOT_TESTED | NOT_TESTED | NOT_TESTED |
| Policy Engine | NOT_TESTED | NOT_TESTED | NOT_TESTED |
| READ-only Tool | NOT_TESTED | NOT_TESTED | NOT_TESTED |
| Audit Event | NOT_TESTED | NOT_TESTED | NOT_TESTED |
| Restore / 재시작 | NOT_TESTED | NOT_TESTED | NOT_TESTED |
| 오류 / Restricted UNKNOWN | NOT_TESTED | NOT_TESTED | NOT_TESTED |

UNKNOWN이 READY로 승격되지 않는 기존 SOC 테스트와 Runtime/Policy 경로는 정적으로 확인했다. 이 코드를 Harness가 덮어쓰거나 자동 재시도하지 않는다. 표의 항목은 실제 실행하지 않았으므로 보안 동등성 통과로 보고하지 않는다. Network/DNS 운영 입력 NOT_INFERABLE 및 WRITE_DENIED도 실제 실행에서 별도 확인해야 한다.

### 구체적인 Native 진단 승인 자료와 남은 호환성 문제

검토 파일: `artifacts/phase6a-e7ffeb9-native-review-v2/execution-review.json`, SHA-256 `b506d80174f1090f9a6cf991c70dcfa496b6b40439827f5e9a1fc33d016703fc`.

승인 대상은 고정된 기존 `tests.diagnose_external_context`를 기존 격리 Python으로 실행하는 진단이다. 해당 script SHA-256은 `73eb96b589cf2f15de042fea646a86292ae352a66ab1855b2067b9de412dab91`이다. Quality/Edge/DNS 공식 순서의 모든 Feature가 1.0인 공개 합성 입력이며 고정 시각·UUID를 사용한다. 새 `fixture.json` SHA-256은 `e33aa343889ee4c64784925086a85bf10d0fb6c609280833975b15d609bc19f2`이다. 실제 호출 전·후 observation payload와 이 입력 계약의 일치 확인이 필요하다. 원본 diagnostic이 입력 JSON 파일을 직접 읽는다고 주장하지 않는다.

승인 시 실행은 모델당 1회, 총 3회이다. Provider/LLM 호출·시스템 Tool·실제 보안 대응·패키지 설치는 없다. 검토 JSON에 argv·cwd·120초 제한과 새 결과 파일의 절대 경로를 기록했다. 환경변수는 고정 allowlist만 전달하고 PYTHONPATH는 고정 SOC/외부 패키지 snapshot을 우선한다. 기존 임시 Native Python은 다른 환경의 의존성을 읽기 전용 참조하므로 클린 독립 설치가 아니다. 이 진단만으로 Runtime/Policy/UNKNOWN 동등성이 확보되는 것은 아니다.

Container에는 기본 SOC lock 외에 세 ML 패키지, LightGBM/PyTorch/LiteRT/pandas 등의 실제 dependency closure가 필요하다. 현재 17개 SOC 기본 pins만으로는 실제 3모델 실행 환경이 완성되지 않는다. Quality 모델은 48,637,456 bytes로 기존 Harness 기본 단일 파일 한도 16MiB를 넘는다. Porting packaging·Runner verification의 동일한 명시적 자산 한도 또는 검증된 별도 image 경계가 필요하며 제한을 몰래 완화하거나 host mount 거부를 우회하지 않는다. 모델을 포함한 Container 검토 패키지·설치/ABI·기능 관측기는 아직 미완료다.

기능 동등성 전에는 Baseline 최적화 실험을 진행하지 않는다. 실제 Native/Container 결과, warmup/최소 3회 Baseline, 후보 2개와 최종 검증 패키지는 모두 미생성이다. 실제 실행한 최적화 후보 수는 **0**, 성능 수치는 **null**, 최적화 가능 여부는 **현재 허용 안 됨**이다.

### 추가 검증과 변경 관리

- `.venv/bin/pytest -q`: **366 passed, 16 skipped / 8.93초**. Docker 옵션 미지정 16개는 통과로 합산하지 않는다.
- 앞선 `.venv/bin/pytest --run-docker -q` (동등성 순수 모듈 28개 추가 전): **352 passed / 534.00초**. 16개 모두 실제 reference Docker 통합이며 SOC 실행은 아니다.
- 추가 동등성·Artifact 단위 검증: **29개 전체 pytest에서 통과**. 허용 오차·정확 의미 불일치·미검증/실패 gate·동일 Run/다른 계획·과거 보고 거절·JSON 복원·원본 불변·읽기 전용 복사·symlink/ancestor/content/catalog/size 공격·원본/출력 overlap 거절을 확인했다. 초기 2개 실패는 테스트 fixture의 얕은 복사가 Native와 Container numeric dict를 공유한 문제였고 독립 deep copy로 수정한 뒤 통과했다. Harness support 파일도 단일 크기 제한을 저장 전에 검사하고 부분 패키지를 남기지 않는 회귀를 추가했다. 이 회귀의 초기 1개 실패는 기존 fixture 원본 디렉터리까지 비어 있어야 한다는 테스트 assertion 문제였고, 실행 전후 기존 파일 집합 보존 검사로 수정한 뒤 통과했다.
- `ruff check .`, `ruff format --check .`, `git diff --check`: PASS. 원격 fetch 후 Harness HEAD와 origin/main 차이 0/0. Docker Engine 29.1.3, Compose 2.40.3 접근 성공.
- 이번 추가 파일: `contracts/equivalence.py`, `benchmark/equivalence.py`, `porting/soc_artifacts.py`, `tests/unit/test_soc_equivalence.py`. README/Architecture/완료 기준과 이 보고서를 최신 상태로 맞췄다. 기존 준비 코드·tests·변경 7개는 보존했다. 전체 미커밋 목록은 Git 상태로 확인 가능하다.
- `artifacts/`의 Agent 원본·모델·private 검토 자료는 Git 제외 대상이며 Stage하지 않았다. SOC 원본 저장소/가상환경/원본 모델은 수정하지 않았다. 실제 LLM API·Journal 접근·OS 보안 조치·Windows/물리 서버 검증은 하지 않았다.
- Phase 6A 인수 조건 미충족이므로 완료 커밋·Push는 하지 않는다. 원래 요청 §5의 명시적 실제 실행 승인을 받은 뒤 고정 입력의 Native 결과부터 생성하고, 이후 모델 포함 Container 패키지 검토·동등성·Baseline·후보 순으로 이어간다.
