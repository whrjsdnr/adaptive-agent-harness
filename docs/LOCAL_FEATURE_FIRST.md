# 로컬 기능 우선 개발 전략

## 현재 우선순위 — Personal 실사용 (2026-10-19)

현재 개발환경은 **WSL2 · RAM 16GB · GPU 없음**이라는 사용자 제공 정보다.
16GB를 WSL/Docker의 현재 가용 RAM이나 실행 예약량으로 간주하지 않는다.
실행 전 기존 Host Probe와 cgroup/가용량 검사를 다시 적용한다.

개인용 경로는 기존 Analyzer → Generator/Porting → Incubation → Host FIFO/Runtime →
SQLite/CLI를 재사용한다. [Personal Quickstart](PERSONAL_QUICKSTART.md)를 현재 작업 순서로
따르며 아래의 과거 단계별 계획·실측 기록은 역사적 근거로 보존한다.

1. 확보한 Hatchling Backend Wheel 5개의 크기·해시를 재사용하고 **재다운로드하지 않는다**.
2. 제품 Wheel 한 개의 오프라인 빌드와 깨끗한 CLI 설치를 최소 자원으로 계획한다.
   빌드·설치는 별도 승인 대상이며 빌드 환경과 사용자 기존 환경을 분리한다.
3. CLI 분석·Harness 생성·Porting 계획·승인 검토·SQLite 조회를 연결한다.
4. 새 승인 후 경량 CPU Agent의 Baseline과 제한된 후보를 실제 실행·비교한다.
   실제 측정 부족은 HOLD이며 운영 Harness 자동 교체는 하지 않는다.

SOC 대형 설치·모델 추론, 서버 부하·다중 Harness 장시간 실행, 서버급 심층 User Namespace
검증, 전체 대규모 회귀는 **DEFERRED_SERVER_VALIDATION**으로 관리한다. 관련 코드·계약·
테스트는 삭제하거나 skip 정책으로 비활성화하지 않는다. 변경 경계의 승인·해시·경로·격리·
예약·복구 테스트는 로컬에서도 필수다.

서버 검증 연기는 개인 실행의 격리 면제가 아니다. 기본 separate-user-namespace 요구는
유지한다. 기존 제한적 Trial 경로는 플랫폼·Runtime·Target 정책과 정확한 입력/구현 해시,
실행 횟수·만료·자원·정리 범위가 일치하는 **새 승인**에서만 검토한다. 지원되지 않는
예외를 만들거나 기존 승인을 재사용하지 않는다. 조건 미충족 시 개인 실행도 BLOCKED다.

Phase 8B에서는 [실제 실행 통합](PHASE8B_INTEGRATION.md)을 개발한다. 기본 오프라인 루프와 WSL2 예산은 유지하되 Mock E2E만 추가하는 대신 기존 실제 Runtime/후보 엔진/Host/SQLite/CLI를 연결한다. Docker 통합은 별도 정확한 승인 후 선택 실행한다. 실제 SOC 설치·모델·서버 검증과 Phase 6A BLOCKED/INCONCLUSIVE는 분리한다.

Phase 8A의 [실제 실행 기반](PHASE8A_REAL_EXECUTION.md)은 소형 의존성 없는 Python Fixture에 한해 실제 Runtime과 기존 Host FIFO를 연결하는 후속 단계다. 기본 오프라인 루프는 유지하고, Docker 실행/이미지 조립은 정확한 검토 자료에 대한 새 명시 승인 후 선택한다. 실제 SOC 39개 설치·모델·서버 인수는 계속 제외한다.

Phase 7L의 [읽기 전용 로컬 CLI](PHASE7L_LOCAL_CLI.md)를 추가했다. 기존 checkpoint의 중앙 상태·자원·보안 보고·Audit를 조회하며 DB 생성/변경·자동 실행·실제 SOC/네트워크 연결은 하지 않는다. Manager 소유 중 BUSY와 저장 상태/현재 UNKNOWN의 구분을 유지한다.

Phase 7K에서 [검토 결과·로컬 테스트 그룹·서버 이전 체크리스트](PHASE7K_ARCHITECTURE_REVIEW.md)를 정리했다. 빠른 단위 테스트 뒤 변경된 경계의 Mock/SQLite 회귀를 확인하고, 공통 계약·보안 변경에는 관련 경계 회귀를 수행한다. 전체 대규모 회귀는 서버 검증으로 분리한다. 실제 서버 검증과 Phase 6A BLOCKED/INCONCLUSIVE는 별개다.

Phase 7J는 기존 Host FIFO·Collector·SQLite를 재사용해 단일 Host의 Harness Registry·중앙 Python 조회·Harness별 위험/신선도 집계를 추가했다. [중앙 관리 명세](PHASE7J_CENTRAL_MANAGEMENT.md)의 Mock/공유 예약·종료 미확인 보존 경계를 따른다. 실제 서버·SOC·분산 통신 검증이 아니며 Phase 6A 설치 BLOCKED/전체 INCONCLUSIVE를 유지한다.

Phase 7I는 기존 Host/FIFO·보고·MockWorkflow에 선택적 SQLite 저장·재시작 복원·명시적 전달 조정을 추가했다. [영속 상태·복원 명세](PHASE7I_PERSISTENT_RECOVERY.md)의 단일 소유자/Mock 범위를 따른다. 활성 Run은 UNKNOWN과 예약을 보존하고 자동 재실행하지 않는다. Audit 체인 검사는 로컬 저장 무결성에 한하며 실제 SOC Audit 인증을 의미하지 않는다. Phase 6A 설치 BLOCKED/전체 INCONCLUSIVE를 유지한다.

Phase 7H는 기존 IncubationEngine·가설/후보 계획·비교 정책을 명시적 SIMULATED 경로로 재사용하고, 선택 결과를 Phase 7G Porting/FIFO/보안 보고까지 연결했다. [Phase 7H 명세](PHASE7H_MOCK_OPTIMIZATION.md)의 예산·원본 보호·새 요청 검토를 따른다. MOCK_ACCEPTED는 실제 ACCEPTED/실행 승인이 아니며 Phase 6A 설치 BLOCKED/전체 INCONCLUSIVE를 유지한다.

Phase 7G는 기존 분석·Hardware/Porting 계획·FIFO·Mock SOC·중앙 주기 수신을 하나의 호출자 구동 Mock 워크플로로 연결했다. [Phase 7G 명세](PHASE7G_MOCK_E2E.md)의 단계별 지문·고정 Fixture·가상 Clock·실패/정리 경계를 따른다. Mock 완료도 실제 실행 승인이나 VERIFIED가 아니며 Phase 6A 설치 BLOCKED/전체 INCONCLUSIVE를 유지한다.

Phase 7F는 기존 SOC 보고 검증을 재사용해 가상 Clock 기반 주기 수집·로컬 Envelope/Ack/Nack·중복/누락·제한된 재전송·메모리 Audit와 Host 조회를 연결했다. [Phase 7F 명세](PHASE7F_CENTRAL_REPORTING.md)의 Mock/단일 프로세스 범위다. 보고 실패·STALE·불명 전달은 Agent 실행이나 자원 반환을 유발하지 않으며 실제 인증 통신·영속 보관은 미검증이다. Phase 6A 설치 BLOCKED/전체 INCONCLUSIVE를 유지한다.

Phase 7E는 SOC Runtime Adapter Port·SecurityReport 계약·제한된 메모리 수신함과 Host FIFO 조회 연결을 구현했다. Mock/SIMULATED와 실제 관측을 구분하며 보고서가 실행 승인·보안 판정·자원 반환을 수행하지 않는다. [Phase 7E 명세](PHASE7E_SOC_REPORTS.md)의 읽기 전용/Mock 범위를 따른다. 실제 SOC 연결은 미검증이며 Phase 6A 설치 BLOCKED/전체 INCONCLUSIVE를 유지한다.

이하 2026-10-16의 이전 전략 기록이다. 당시 개발 호스트는 WSL2/RAM 약 8GB였다. 추가 클라우드 비용 없이
기존 부화장의 핵심 기능·계약·Mock 흐름을 개발하고, 서버 이전 후 별도의 실제 통합 인수를
수행한다. 이번 전략 정리는 문서 변경이며 아래 후속 기능을 새로 구현한 작업이 아니다.

## 보존할 기준

- 기존 Agent를 분석하고 Harness를 생성한다. Agent를 새로 만들지 않는다.
- Agent 유형별 처방을 고정하지 않는다. 후보는 실행 증거·병목·목표 제약에 근거한다.
- Harness/환경/데이터 연결 변경이 우선이며, Agent 코드 변경은 근거·별도 승인·사본·테스트·롤백을 갖춘 최후 수단이다.
- 확인된 사실, 사용자 선언, 정적 추론, Mock/SIMULATED, 실제 측정을 구분한다. UNKNOWN을 0이나 성공으로 대체하지 않는다.
- 승인·입력 hash·실행 권한·비밀 보호·원본 보존·네트워크 기본 차단·비특권 실행·예산과 실패 정리는 유지한다. 보안 하부 Agent의 판정 엔진을 중복 구현하지 않는다.
- SOC/ML 원본, 기존 가상환경, 검증된 Wheel/모델과 승인·실패·실험 기록, 미커밋 변경은 보존한다. 서버 이전은 기존 승인을 다른 입력·환경에 재사용할 근거가 아니다.

## 현재 구현과 실제 검증 상태

| 영역 | 현재 구현 | 확인한 검증 범위 / 미완료 |
| --- | --- | --- |
| Agent·데이터·환경 분석 (Phase 7A 포함) | `analyzer/agent.py`, `analyzer/data.py`, `porting/dependencies.py`, `porting/distributions.py`의 정적 요구·환경/배포본 후보 분석과 선택적 source-bound 요구사항 보고서 | 단위·오프라인 metadata 근거. 동적 Tool/SDK 요구는 명시적 계약 보완 필요; 미확인 정보 자동 확정 금지 |
| Hardware-aware Harness | Host/Target 구분, CompatibilityEngine, `harness/generator.py`·`builder.py` 명세/패키지 | 단위 및 과거 reference Docker 검증. 모든 CPU/GPU/장비의 ABI·실행 성능 검증은 아님 |
| 적응·평가 | Baseline/비교/병목, `optimizer`의 가설·구조화 Patch·평가, `orchestration/incubation.py`의 승인/예산 기반 반복 | 단위/Mock와 Phase 5 reference 실측. 실제 SOC 기능 동등성·최적화 효과는 미검증 |
| 데이터·Porting | CSV/JSON/JSONL streaming·검증·Replay, `PortingManager` 준비/패키징, 선택적 Simulator 계약·Mock | 로컬 데이터 및 Mock 검증. 외부 API/DB/실제 Simulator 연결·일반 Tool/서비스 배포는 구현 완료가 아님 |
| Host Manager | `orchestration/environments.py`의 메모리 FIFO·시작/종료/조회·취소, 공유 CPU/RAM·동시성 예약과 종료 확인 후 반환 | Mock handle 단위 검증. Phase 7I SQLite Mock 복원은 구현. 실제 서버 자원·다중 프로세스 조정은 후속 |
| SOC Adapter·독립 설치 준비 | 고정 source/model 분석, `porting/soc*.py`, 동등성 계약, Secure Build/Offline Installation Executor와 35+4 배치 | source Wheel 4개 포함 총 39개 archive 무결성, 그래프 SATISFIABLE. 설치 정책 통과는 35개 배포본; 실제 SOC 설치/실행 미검증 |
| SecurityReport·중앙 수신 | Phase 7E 계약/Port와 Phase 7F 가상 Clock 주기 수집·로컬 Envelope/Ack/Nack·중앙 메모리 수신/Audit | Mock 검증. Phase 7I SQLite 로컬 수신/전달 원장은 구현. 실제 인증 transport·SOC는 후속. 수신은 실행 승인이나 안전성 판정이 아님 |
| 전체 부화장 Mock 흐름 | Phase 7G `orchestration/mock_workflow.py`의 기존 모듈 조합 | Phase 7H의 SIMULATED 기준/후보 비교·선택→Porting/FIFO/SOC 보고/종료 Mock 통합. 실제 Agent 인수·성능·배포 검증은 후속 |

Phase 6A는 **설치 BLOCKED / 전체 INCONCLUSIVE**다. 최신 이전 실행 기록은 일반 pytest
**716 passed, 34 skipped**, 별도 설치 Docker Fixture **5 passed**다. skipped는 통과 증거가
아니다. 이 숫자는 이번 전략 작업에서 전체 회귀를 다시 수행했다는 뜻이 아니다.
[실행 준비 보고](PHASE6A_EXECUTION_READINESS.md) 및 로컬
`artifacts/phase6a-execution-readiness-20261016/completion-report.json`을 따른다.

설치 차단은 Credential 오탐 후보 3개 미승인·pydantic 1개 UNKNOWN, Setuptools 최종 환경
자연 시작/package .pth 처리, 출력 Backend·자원·공유 User Namespace 수용·정확한 실행 승인이다.
과거 explicit Hook PASS를 자연 시작으로 간주하지 않는다. 39개 Wheel·모델을 다시 수집하거나
정적 SATISFIABLE을 설치 성공으로 표시하지 않는다.

2026-10-16 당시 Host 측정의 RAM/Docker 용량은 8,192,147,456 bytes(약 7.63GiB)로, 제안된 8GiB
installer RAM보다 작다. 가용 RAM은 변동하는 관측치이며 예약량이 아니다. 4GiB tmpfs 계획을
수용하려고 한도를 완화하지 않는다. 7GiB 영속 staging 후보도 quota·UID 권한·cleanup/export가
미검증이다. 현재 환경 한계는 기능/Mock 개발을 막는 조건과 실제 설치를 막는 조건으로 나눈다.
이번 문서 작업에서 이 자원을 새로 측정하거나 서버 가용성을 확인하지 않았다.

## 이전 로컬 구현 우선순위와 구현 이력

1. **Agent 분석 및 요구사항 추출 고도화:** 기존 정적 분석에서 확인된 사실/명시적 데이터 계약/UNKNOWN을 정리한다. AST로 확인할 수 없는 설정·입력·동적 사용을 추측하지 않는다.
2. **Hardware-aware Harness 생성:** Agent 요구와 TargetProfile/HostProfile, CPU/OS/ABI/GPU/CUDA/RAM/디스크 제약을 연결한다. 실행 가능한 자원과 단순 배포 명세를 구분한다.
3. **Agent별 실험 기반 적응·최적화:** 기존 가설/계획/반복 엔진을 재사용한다. 측정 근거 부족, 중복 후보, 허용 필드/예산·승인 부재를 Mock으로 검증한다. Mock 증거를 실제 후보 채택에 사용하지 않는다.
4. **최적화 후보 평가·선택:** 비교 조건·기능 품질·성공률·변동·UNKNOWN gate와 최종 후보/기준 보존을 강화한다. 성능 수치를 만들지 않는다.
5. **데이터·도구·서비스 요구 분석:** 입력 경로·스키마·빈도/순서, Tool/API/SDK/서비스·권한·네트워크 요구를 근거와 사용자 보완 항목으로 분리한다. 실제 외부 서비스는 연결하지 않는다.
6. **Porting 연결 계획·배포 명세:** 데이터/Tool/서비스 요구에서 승인할 연결 계획, Adapter 요구·환경/패키지 manifest·읽기 전용 입력·secret 참조·검증/실패 계획을 생성한다. Incubation Engine은 연결을 직접 구현하지 않는다.
7. **Host-level 최소 스케줄링:** 기존 HostHarnessManager에 단일 호스트 FIFO·제한된 동시성(기본 1)·예약/반환·조회/취소를 연결한다. 종료 미확인은 UNKNOWN/예약 유지다. 분산·선점·자동 스케일링은 제외한다.
8. **SOC 연동 Adapter:** 고정 source/model/data/config와 기능·정책 평가 계약을 연결한다. Mock Tool/LLM과 실제 경로를 구분하고 Restricted Response UNKNOWN을 READY로 승격하지 않는다. 실제 보안 대응·SOC 소스 수정은 없다.
9. **주기적 SecurityReport 계약·중앙 수신:** 별도 보안 Agent와 계약 버전·Harness/Run/Report ID·UTC·출처·hash·상태/오류·기간/누락을 합의한다. 로컬 수신 어댑터와 Mock 주기로 스키마·권한·변조·중복·stale·서비스 부재를 검증한다. 전송/보관 크기·시간·보존 한도를 명시하고 민감 값은 전달하지 않는다. 자체 보안 판정 엔진이나 범용 운영 서버는 추가하지 않는다.
10. **Mock 전체 부화장 흐름:** 등록→분석→Harness/Porting 계획→Mock 기준/후보 실행→평가/선택→이력 복원·보고 수신을 재현한다. 승인 없음·실패·예산 소진·UNKNOWN·품질 저하·원본 보존을 포함한다. Mock-only 결과와 실제 배포 후보를 구분한다.

Phase 7A에서 1번과 5번의 초기 근거 연결을 [구현](PHASE7A_REQUIREMENTS.md)했다. 선택적인
상세 보고서와 소비자 gate의 단위 검증이며 전체 동적 요구 분석이나 실제 연결 완료가 아니다.
Phase 7B에서 2번의 Evidence/Target 지문 기반 후보·적응 검토 및 5~6번의 연결 조건 계획을 [구현](PHASE7B_HARDWARE_PLANNING.md)했다. 정적/Mock 범위이며 실제 연결·실행은 미검증이다. Phase 7C에서 명시 binding·8종 연결 계약과 검증 결과를 잇는 Mock 통합을 [구현](PHASE7C_CONNECTIONS.md)했다. 실제 연결·인증·실행 완료는 아니다. Phase 7D에서 최소 Host FIFO·공유 예약/취소를 [구현](PHASE7D_HOST_FIFO.md)했다. Phase 7E에서 SOC Mock Adapter·보안 보고 계약과 메모리 수신/Host 조회를 구현했다([명세](PHASE7E_SOC_REPORTS.md)). Phase 7F에서 주기 수집·In-memory Transport·중앙 메모리 수신/Audit를 구현했다([명세](PHASE7F_CENTRAL_REPORTING.md)). Phase 7G에서 전체 Mock 흐름 연결을 구현했다([명세](PHASE7G_MOCK_E2E.md)). Phase 7H에서 기존 적응 엔진의 전체 Mock 루프를 연결했다([명세](PHASE7H_MOCK_OPTIMIZATION.md)). Phase 7I에서 선택적 SQLite Mock 기록 복원·전달 조정을 구현했다([명세](PHASE7I_PERSISTENT_RECOVERY.md)). 실제 서버 복구·종료 관찰 검증은 후속이다.
주기적 보고 transport·실제 SOC/서버 Scheduler 검증은 문서나 Mock 결과만으로 완료 처리하지 않는다.
새 알고리즘/새 Agent 생성이나 SOC 설치 차단 수동 진단을 기본 작업으로 확장하지 않는다.

## 기본 테스트 루프

- 변경 모듈의 단위 테스트와 Pydantic 계약·Mock 통합을 먼저 실행한다.
- 승인/해시/무결성/권한/경로/예산/복구에 영향을 주면 해당 보안 경계 회귀를 반드시 포함한다.
- Ruff lint·format, `git diff --check`와 변경 파일/문서 링크 검토를 수행한다. 형식적인 문서 전용 테스트는 추가하지 않는다.
- 로컬 통합 점검은 변경 모듈과 연결 경계의 오프라인 pytest를 실행한다. 전체 대규모 회귀는 DEFERRED_SERVER_VALIDATION이다. Docker opt-in 없는 skip을 실제 통합 성공으로 세지 않는다.
- 소형 Docker Fixture는 격리/자원/정리 구현 변경 때문에 필요한 경우에만, 명시적 옵션 및 승인된 소스·이미지·입력·예산 안에서 선택한다. opt-in flag만으로 SOC 설치·다운로드·다른 실행이 승인되지는 않는다.

예시(프로젝트 환경이 이미 구성돼 있을 때):

```bash
.venv/bin/python -m pytest -q tests/unit/test_agent_analyzer.py tests/unit/test_contracts.py
# 승인·환경 gate 변경 시 관련 실패 경계도 포함
.venv/bin/python -m pytest -q tests/unit/test_adaptation.py tests/unit/test_environment_provisioning.py
.venv/bin/ruff check .
.venv/bin/ruff format --check .
git diff --check
# 서버 검증 단계의 전체 오프라인 회귀; 이번 로컬 기본 루프에서는 실행하지 않음
.venv/bin/python -m pytest -q
```

기본 제외: 대규모 Docker 설치, SOC 전체 Wheel 설치, ML 추론, 장시간 부하, 외부 LLM/운영
Tool/실제 보안 대응. 테스트 축소를 보안 정책·실행 승인 축소로 해석하지 않는다.

## 서버 이전 후 별도 인수

| 대상 | 실행 전 조건 및 통과 증거 |
| --- | --- |
| SOC 39개 Wheel 독립 설치 | 충분한 실제 RAM/디스크·검증된 quota/권한/rollback, Credential·.pth·정확한 설치 승인, 고정 Wheel/Runtime/도구와 설치 Manifest |
| Python 3.12.14 Native/Container | 기존 SOC/ML site-packages 없는 독립 환경, 같은 source/data/model/config, Runtime/ABI/sys.path·라이브러리 무결성 |
| Quality·Edge·DNS 실제 추론 | 이전 import→모델 loading gate 성공, 합성/승인 입력과 고정 Artifact, 실제 추론 결과·오류·UNKNOWN 보존 |
| 기능·정책 동등성→Baseline→후보 | 기존 tolerance/평가 기준 유지, 정책·승인·상태 exact 일치, 충분한 반복·warmup 분리, 근거 기반 후보와 품질 유지 |
| 다중 Harness·서버 자원 스케줄링 | 제한된 동시성, 실제 예약/회수·실패/취소/재시작·간섭, CPU/RAM 수집과 Run ID 연결 |
| 장시간 안정성·하드웨어별 비교 | 사전 예산/중단·cleanup·복구 기준, 실제 대상 장비와 평가/환경/측정 방법 명시; 없는 장비는 NOT_TESTED |

자원/권한/원본/데이터/승인이 없으면 BLOCKED 또는 NOT_TESTED다. 증거가 부족하면
INCONCLUSIVE를 유지하고 실제 관측 전 VERIFIED를 부여하지 않는다. 서버 이전 비용·일정·
호스트 변경·설치/추론은 이번 전략 변경에 포함되지 않는다.

## 기존 설계와의 차이 및 해석

- 기존 10영업일 계획의 D3/D5/D7/D10 Docker·Agent 실측 gate는 삭제하지 않고 **실제 실행 인수**로 분리한다. 지금의 로컬 기능 개발 순서를 막지 않는다. 날짜/완료 약속으로 재해석하지 않는다.
- README의 과거 57개 환경 조사/의존성 누락 안내를 최신 39개 정적 후보·실제 설치 BLOCKED와 구분한다. 이전 분석·실패 자료는 수정하지 않는다.
- 과거 Scheduler 미구현 설명과 현재 Phase 7D~7J의 Host FIFO·예약·SQLite Mock 복원을 구분한다. 실제 서버 스케줄링·종료 관찰·자원 강제까지 검증됐다고 하지 않는다.
- 기존 보안 review 계약과 새 SecurityReport 수신 요구는 역할이 다르다. 보고/수신을 실행 승인으로 대체하지 않고, 보안 판정은 외부 하부 Agent 책임으로 유지한다.
- 과거 플랫폼 상시 서버 비우선 원칙과는 충돌 없이 로컬 주입 수신 인터페이스부터 설계한다. 실제 중앙 전송 서비스/인증/운영 배포는 명세와 별도 실행 범위를 먼저 확정한다.
- 기존 public API·Enum/JSON·승인 계약·성능 채택 기준과 Phase 6A 판정은 변경하지 않는다. 기능 완료와 실측 인수 분리는 보안 또는 성능 기준 완화가 아니다.
