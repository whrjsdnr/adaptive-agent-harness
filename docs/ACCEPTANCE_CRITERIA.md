# 검증 및 완료 기준

Phase18 [최종 통합 인수](PHASE18_FINAL_ACCEPTANCE.md)는 x86 핵심 인수와 ARM64 포팅을 독립 판정한다.
현재 코드의 오프라인 계약, 고정된 과거 Camera/Benchmark 증거, 새 Revision의 Runtime/Stop Live를
구분하며 이전 VERIFIED를 새 코드의 실행 성공으로 승계하지 않는다. 새 실제 실행에는 정확 SHA와
유효한 신규 DEV_TEST 세션이 필요하다. 미제공 드론 사양·최소 요구량은 UNKNOWN을 유지한다.


Phase 16 [실제 소스 인수](PHASE16_REAL_AGENT.md)는 원본 등록·정적 패키지 binding,
실제 사용자 Agent Simulation, 환경/아키텍처와 물리 장치 실행을 분리한다. 의미가 다른
입력·미설치 의존성·종료된 Fixture 세션은 Live 검증으로 승격하지 않는다.

Phase 15 [독립 인수 경계](PHASE15_USER_ONBOARDING.md)를 따른다. 등록·하드웨어 선언
검증·Harness 정적 생성/탑재·맵 검사·사용자 Live·포팅·TUI를 각각 판정한다.
실제 사용자 입력/장치가 없는 Live는 NOT_TESTED/UNKNOWN이다. 선택하지 않은
Benchmark를 강제하지 않고, 비교 근거 없는 적응은 채택하지 않는다.

Phase 14의 [독립 판정 경계](PHASE14_SIMULATION_INCUBATION.md)를 따른다. 사용자
맵/Agent 연결, Simulation E2E, Benchmark, Adaptation, Porting, TUI를 각각 판정한다.
Fixture/default·Mock·정적 검증과 사용자 Live를 구분하고, 실제 새 증거가 없는
항목은 VERIFIED로 표시하지 않는다. 최종 CPU/수명 메모리 UNKNOWN이면 strict HOLD,
Phase 6A BLOCKED/INCONCLUSIVE는 별도로 유지한다.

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

Phase 8C는 [실측 최적화 준비 명세](PHASE8C_INCUBATION.md)를 따른다. 기존 Host/FIFO/Runner/Incubation/Evaluator를 재사용하며 새 고정 작업 Baseline 승인 후 실측 근거로 후보를 계획한다. Baseline과 후보는 별도 정확한 SHA 승인 대상이며, 현재 새 실행은 0회다. CPU 최종량·수명 RAM peak가 UNKNOWN이면 strict 평가 HOLD를 유지한다. Phase 6A BLOCKED/INCONCLUSIVE와 기존 기록을 보존한다.

Phase 8B 인수는 [통합 구현·검증 표](PHASE8B_INTEGRATION.md)를 기준으로 IMPLEMENTED와 LOCALLY_VERIFIED, BLOCKED, NOT_TESTED를 분리한다. 새 Docker 경로는 정확한 검토 SHA 승인 후 실제 Receipt·종료·반환·원본 보존을 확인해야 한다. 기존 8A 6건이나 오프라인 장애 주입 테스트를 8B 전체 운영 인수로 간주하지 않는다.

Phase 7K는 [종합 검토 보고서](PHASE7K_ARCHITECTURE_REVIEW.md)의 재현 결함 수정·보안/상태 회귀·테스트 시간과 서버 준비 항목을 기준으로 한다. 로컬 검토 통과는 실제 SOC/서버 인수가 아니다. Phase 6A 설치 BLOCKED/전체 INCONCLUSIVE와 과거 실행 기록을 유지한다.

Phase 7J는 기존 Host FIFO·Collector·SQLite를 재사용해 단일 Host의 Harness Registry·중앙 Python 조회·Harness별 위험/신선도 집계를 추가했다. [중앙 관리 명세](PHASE7J_CENTRAL_MANAGEMENT.md)의 Mock/공유 예약·종료 미확인 보존 경계를 따른다. 실제 서버·SOC·분산 통신 검증이 아니며 Phase 6A 설치 BLOCKED/전체 INCONCLUSIVE를 유지한다.

Phase 7I는 기존 Host/FIFO·보고·MockWorkflow에 선택적 SQLite 저장·재시작 복원·명시적 전달 조정을 추가했다. [영속 상태·복원 명세](PHASE7I_PERSISTENT_RECOVERY.md)의 단일 소유자/Mock 범위를 따른다. 활성 Run은 UNKNOWN과 예약을 보존하고 자동 재실행하지 않는다. Audit 체인 검사는 로컬 저장 무결성에 한하며 실제 SOC Audit 인증을 의미하지 않는다. Phase 6A 설치 BLOCKED/전체 INCONCLUSIVE를 유지한다.

Phase 7H는 기존 IncubationEngine·가설/후보 계획·비교 정책을 명시적 SIMULATED 경로로 재사용하고, 선택 결과를 Phase 7G Porting/FIFO/보안 보고까지 연결했다. [Phase 7H 명세](PHASE7H_MOCK_OPTIMIZATION.md)의 예산·원본 보호·새 요청 검토를 따른다. MOCK_ACCEPTED는 실제 ACCEPTED/실행 승인이 아니며 Phase 6A 설치 BLOCKED/전체 INCONCLUSIVE를 유지한다.

Phase 7G는 기존 분석·Hardware/Porting 계획·FIFO·Mock SOC·중앙 주기 수신을 하나의 호출자 구동 Mock 워크플로로 연결했다. [Phase 7G 명세](PHASE7G_MOCK_E2E.md)의 단계별 지문·고정 Fixture·가상 Clock·실패/정리 경계를 따른다. Mock 완료도 실제 실행 승인이나 VERIFIED가 아니며 Phase 6A 설치 BLOCKED/전체 INCONCLUSIVE를 유지한다.

Phase 7F는 기존 SOC 보고 검증을 재사용해 가상 Clock 기반 주기 수집·로컬 Envelope/Ack/Nack·중복/누락·제한된 재전송·메모리 Audit와 Host 조회를 연결했다. [Phase 7F 명세](PHASE7F_CENTRAL_REPORTING.md)의 Mock/단일 프로세스 범위다. 보고 실패·STALE·불명 전달은 Agent 실행이나 자원 반환을 유발하지 않으며 실제 인증 통신·영속 보관은 미검증이다. Phase 6A 설치 BLOCKED/전체 INCONCLUSIVE를 유지한다.

Phase 7E는 SOC Runtime Adapter Port·SecurityReport 계약·제한된 메모리 수신함과 Host FIFO 조회 연결을 구현했다. Mock/SIMULATED와 실제 관측을 구분하며 보고서가 실행 승인·보안 판정·자원 반환을 수행하지 않는다. [Phase 7E 명세](PHASE7E_SOC_REPORTS.md)의 읽기 전용/Mock 범위를 따른다. 실제 SOC 연결은 미검증이며 Phase 6A 설치 BLOCKED/전체 INCONCLUSIVE를 유지한다.

Phase 7D는 기존 HostHarnessManager에 단일 호스트 FIFO·공유 자원 예약·취소·상태 전이를 추가했다. 가용량 UNKNOWN과 종료 미확인 예약을 보존하고, 승인된 handle 경계와 기존 API를 유지한다. [Phase 7D 명세](PHASE7D_HOST_FIFO.md)의 메모리/Mock 범위를 따른다. 실제 SOC/서버 실행 검증이 아니며 Phase 6A BLOCKED/INCONCLUSIVE는 유지한다.

Phase 7C는 기존 Porting 연결 계획에 8종 Connection Contract·명시 binding·지문 검증·환경 차이 비교와 메모리 기반 Mock 검증을 추가했다. 인증/스키마/필수 여부의 UNKNOWN을 보존하며 Mock 성공은 실제 연결·권한·승인이 아니다. [Phase 7C 명세](PHASE7C_CONNECTIONS.md)를 따른다. Phase 6A 설치 BLOCKED/전체 INCONCLUSIVE와 기존 API·기록을 유지한다.

Phase 7B는 기존 Compatibility·Harness·Candidate Planner·Porting Manager를 확장하여 Evidence/Target 지문에 결합된 정적 Hardware 후보·적응 검토·연결 계획을 제공한다. UNKNOWN·자원 부족을 보존하고 실행/권한/성능 개선을 자동 승인하지 않는다. [Phase 7B 명세](PHASE7B_HARDWARE_PLANNING.md)와 실행 검증의 구분을 따른다. Phase 6A BLOCKED/INCONCLUSIVE는 유지한다.

Phase 7A는 선택적인 `AgentAnalyzer.analyze(..., include_requirement_analysis=True)`와 source-bound 공통 요구사항 보고서, Harness/Porting/Planner 조회·검토 연결을 구현했다. 정적 구문·추정·명시 선언·UNKNOWN을 구분하며 실행/필수 자원·연결 권한으로 승격하지 않는다. 기본 API/legacy JSON·소스 지문은 유지한다. [Phase 7A 명세](PHASE7A_REQUIREMENTS.md)를 따른다. Phase 6A 설치 BLOCKED/INCONCLUSIVE와 기존 기록은 유지한다.

## 현재 적용 기준: 로컬 기능 완료와 실제 통합 인수 분리

현재 개발 우선순위와 상태는 [로컬 개발 전략](LOCAL_FEATURE_FIRST.md)을 따른다. WSL2/RAM 16GB/GPU 없음의 사용자 환경에서 변경 모듈·계약·오프라인 통합으로 구현을 검증하고, 대규모 실제 설치·추론·부하 검증은 서버 통합 단계로 분리한다. 아래의 기존 실제 실행 인수 기준을 삭제하거나 완화한 것이 아니다.

| 판정 대상 | 필요한 증거 | 이를 대신할 수 없는 증거 |
| --- | --- | --- |
| 로컬 기능 변경 완료 | 변경 모듈의 정상/실패·복구 테스트, Pydantic/Mock 통합, 승인·해시·권한·경로·예산 gate 회귀, Ruff lint/format·diff 검사, 구현/미구현/미검증 목록 | 문서에 계획만 기재, 테스트 0건, 필수 실패/skip 은폐 |
| 작은 Sandbox/설치 Fixture | 명시적 opt-in, 정확한 승인 입력/명령/예산, 실제 격리·제한·정리 Receipt | 단위 fake의 제한값·가상 결과 또는 이전 다른 Fixture 결과 |
| 실제 SOC 독립 실행·동등성 | 동일 source/data/model/config/evaluator, 39개 설치, 고정 Python 3.12.14 Native/Container 새 관측, 기능·정책·수치 오차 기준, 원본 보존 | Wheel SATISFIABLE/무결성, Mock·소형 Fixture, 과거 SOC의 VERIFIED |
| 서버 Scheduler·성능 | 실제 동시 Harness·예약 반환·간섭·CPU/RAM·장시간 안정성, 하드웨어/환경/측정 방법 일치, 품질 유지와 충분한 반복 | 단일 호스트 fake handle 또는 목표 장비 없는 추정치 |
| SecurityReport·중앙 수신 | 버전/출처·무결성·권한·중복/stale/실패 계약 및 로컬 Mock 검증; 실제 제공자 연동은 별도 증거 | 보고서 수신만으로 실행 승인/안전 보장 또는 보안 엔진 구현 완료 선언 |

기본 개발 루프에서는 대규모 Docker/SOC 설치·ML 추론·장시간 부하를 요구하지 않는다. 해당 실측 gate는 **미검증/환경 차단으로 남기고** 기능 개발을 계속할 수 있다. 보안 승인·무결성·실행 권한 경계 테스트는 축소 대상이 아니다. 기능 구현 완료를 실제 Agent/서버/목표 장비의 VERIFIED로 승격하지 않는다.

보존 상태: **SOC 설치 BLOCKED / Phase 6A INCONCLUSIVE**. 기존 Wheel 39개·모델·승인/실패/실험 기록을 보존한다. 최신 설치 준비 기록은 [실행 준비](PHASE6A_EXECUTION_READINESS.md)와 `artifacts/phase6a-execution-readiness-20261016/completion-report.json`이다. 과거 일반 회귀 716 passed/34 skipped 및 별도 Docker Fixture 5 passed는 해당 범위의 증거이며 이번 전략 문서 작업의 새 실행 결과가 아니다. 현재 설치 정책 통과 35개와 archive 무결성 확인 39개를 구분한다. Credential/Setuptools 자연 시작/저장 Backend/자원·실행 승인은 그대로 남는다.

이하 기존 Phase별 기록은 각 실행 당시의 증거로 유지한다. 예전의 미구현/누락 설명과 현재 상태가 다르면 위 최신 상태 및 연결된 보고서를 우선 확인하며 과거 원시 결과·기준을 덮어쓰지 않는다.

이전 Phase 6A 독립 환경 생성·당시 누락 의존성·실행 gate 기록은 [환경 보고서](PHASE6A_ENVIRONMENTS.md), 이전 검토·진단은 [SOC 이력](PHASE6A_REAL_SOC.md)에 보존한다. 과거 socket bind 환경 실패는 당시 후속 회귀에서 재현되지 않았다. 현재 설치 차단은 위 실행 준비 보고서를 따른다. 빈 uv 환경 생성과 SOC 실행 환경 완성을 구분하며 독립 SOC 실행·동등성·Baseline·후보 2개·품질 검증은 미완료다. 아래 Phase 5까지의 과거 실측 성공 기록은 SOC 인수 성공으로 승계하지 않는다.

## 1. 현재 단계와 MVP 인수의 구분

Phase 3까지의 계약·분석·패키징 및 Phase 4 reference fixture 인수를 유지한다. Phase 5A~5B의 데이터 파이프라인·비교·병목·계획과 Simulator 계약/Mock 검증은 12절을 따른다. 아래 이전 기록과 10절의 환경 차단, 11절의 Phase 4 검증을 구분한다. fixture 인수는 사용자 Agent·목표 장비·전체 MVP 인수 증거가 아니다.

## 2. 초기 문서·구조 단계의 완료 기준 (이전 단계)

| ID | 기준 | 필요한 증거 |
| --- | --- | --- |
| S-01 | 요청 문서 6개가 존재하고 목적·범위·원칙 10개를 반영 | 파일 존재·내용 검토, 문서 간 상대 링크 확인 |
| S-02 | 기존 파일과 관리 디렉터리를 임의 변경하지 않고 기본 구조 생성 | 초기 파일 확인 결과, 생성 파일 목록·관리 영역 쓰기 없음 |
| S-03 | Python·도구·Docker 가용성과 의존성 제약을 명시 | 실제 버전·경로·설치 메타데이터·기본 import 결과, 미검증 사항 |
| S-04 | 설정이 파싱되고 설명용 패키지가 Python 3.12에서 import 가능 | TOML 파싱·Python 문법·import, Ruff lint·format 검사 |
| S-05 | 비즈니스 로직·CLI·컨테이너 생성 및 실행을 구현하지 않음 | 소스 검토·테스트 수집 결과, 현재 상태와 후속 구현 계획 구분 |
| S-06 | 변경 파일·주요 결정·실행 검증·다음 작업 보고 | 작업 완료 보고 |

위 조건은 초기 문서·구조 작성 당시의 기준이다. 계약·분석 단계의 기준은 8절, reference fixture의 Docker 실측은 11절에 기록한다. 후보 비교·성능 개선은 아직 인수하지 않았다.

## 3. 후속 MVP 검증 매트릭스

전체 MVP는 아직 인수하지 않았다. 공통 계약·정적 분석·Harness·Baseline Runner는 단위 검증을 제공하며 reference fixture의 실제 Docker 실행을 확인했다. 아래 매트릭스의 사용자 Agent·목표 장비·최적화 등 후속 항목은 별도 인수가 필요하다.

| 요구사항 | 인수 시나리오 | 통과 기준·증거 |
| --- | --- | --- |
| FR-01 기존 Agent | 제공된 기존 Agent 등록, 정보 누락·경로 탈출·분석 오류 | 유효 입력 등록·invalid 거절, 정적 분석 중 미실행, 작업 전후 원본 파일 해시 동일 |
| FR-02 분석 | 목표·호스트 프로파일 비교, 아키텍처·가속기·미확인 정보 | 두 프로파일이 분리되며 항목별 근거·unknown·불일치가 보존됨 |
| FR-03 Harness | 같은 입력으로 기준 Harness 생성, 컨텍스트 검토 | 코드 변경 없이 실행 자료 생성, 구성 해시 추적, 비밀·호스트 관리 파일 제외, 실제 Docker 빌드 성공 |
| FR-04 실행 | 기존 Agent 정상 실행, nonzero·timeout·OOM·취소 | 실제 결과·로그·이미지 digest·호스트 기록; 제한 적용·오류 구분·정리 확인. Docker 없음은 통과 불가 |
| FR-05 벤치마크 | 고정 입력으로 워밍업·실측 반복, 지표 누락·변동·간섭 | 최소 3회 실측, 워밍업 제외, 원시 값·집계·품질 평가, null 이유·비교 가능성·변동 판정 |
| FR-06 최적화 | 실제 실행 근거로 후보 제안·재실행·판정, 예산·중복 종료 | 유형별 고정 처방 없음, 후보별 근거·diff·결과 존재, 품질 저하 기각·비교 불가 보류; 개선 없으면 기준 유지 |
| FR-07 코드 변경 | 미승인·범위 초과·stale 승인 거절, 정확히 승인된 패치 시험 | 원본 미변경, 사본 적용, 전후 기능·품질 테스트, 원복 해시·원복 후 실행, 승인·테스트·롤백 연결 |
| FR-08 Scheduler | FIFO·동시성·자원 초과·독점 측정·취소 경쟁 | 설정 한도 유지, 불가능 요청 거절, 종료가 확인된 성공·실패·취소만 예약 반환, UNKNOWN 예약 유지, 터미널 상태 한 번만 기록 |
| FR-09 보안 계약 | 네 가지 응답, timeout·스키마·요청·해시·만료 불일치 | allow 외 상태의 게이트 동작, 변경 후 재검토, 서비스 부재는 unavailable; 가짜 응답은 계약 테스트로만 기록 |
| FR-10 Porting Lite | 호환·불일치·unknown 목표 패키지 생성과 체크섬 검증 | 보고·manifest·Dockerfile·의존성·해시·안내 포함, 경고·미검증 표시, 에뮬레이션·VM·배포 호출 없음 |
| FR-11 기록 | 기준·후보·승인·실행·패키지 이력 재구성 | ID·해시·버전으로 추적, 기존 ID 덮어쓰기 거절, 원자적 저장·비밀 마스킹, 실측·모의·추정 구분 |

최소 MVP 인수 증거는 사용자가 제공한 기존 Agent 1개로 Docker 기준 실행과 후보 재실행·비교까지 연결한 결과다. Scheduler 큐·취소, Porting Lite 생성, 코드 변경 통제, 실패 경로는 별도 시나리오로 검증한다. 새 Agent나 단위 테스트용 가짜 실행만으로 실제 Agent 인수를 대체하지 않는다. 테스트용 fixture·가짜 보안 응답은 계약 검증에만 사용한다.

## 4. 최적화 채택 조건

다음 조건을 모두 만족해야 후보를 채택한다.

1. 동일 원본 Agent, 데이터·평가 버전·seed 정책·실행 호스트·측정 방식의 비교 가능한 기준과 후보가 있다. 승인된 코드 후보는 원본 차이와 승인 범위를 별도로 추적한다.
2. 사전에 확정한 기능 테스트와 품질 한도를 충족한다. 기본 제안은 품질 저하 0이며, 다른 한도는 실험 전에 manifest에서 확정한다.
3. 사전에 정한 성능 지표와 최소 개선 폭을 만족한다. 초기 제안은 최소 3회 실측 중앙값의 5% 개선이다. 변동이 개선 폭을 설명하면 보류·재측정하며 수치만 보고 자동 채택하지 않는다.
4. 제한·보안 게이트·예산을 준수하고 원시 실행·측정·결정 근거가 연결되어 있다.
5. Agent 코드 변경이 있으면 정확한 승인과 변경 전후·롤백 테스트가 모두 통과했다.

기준 실행이 실패한 경우에는 최초 기능 성공을 별도 결과로 보고하고, 성공 기준선이 마련되기 전 성능 개선률을 계산하지 않는다. 목표 하드웨어가 없으면 호스트에서 관찰한 개선만 보고한다. 개선 후보가 없다는 결론도 유효하지만 미측정 후보를 최적 구성이라고 부르지 않는다.

## 5. 테스트 계층과 완료 판정

- 단위·계약: 입력 검증, 정적 분석, 후보 근거·예산·판정, Scheduler 자원·상태, 보안 계약·승인·저장 경계를 검증한다.
- Docker 통합: 실제 빌드·실행·자원 제한·로그·취소·정리·실제 Agent 동등성을 검증한다. `docker` marker로 구분한다.
- 인수: 제공된 기존 Agent에서 기준선 → 후보 → 비교 → 결정 → 이식 패키지·보고까지 추적한다. `acceptance` marker로 구분한다.
- Agent 코드 변경: 승인된 작업 사본의 실제 전후 실행과 원복 결과를 별도로 검증한다. 승인 없는 원본 변경은 어떤 경우에도 인수 실패다.
- 외부 보안: 계약 적합성 통과와 실제 서비스 연결 통과를 별도 항목으로 기록한다. 외부 엔진의 내부 보안 성능은 이 프로젝트 인수 범위 밖이다.

Python 3.12 프로젝트 환경에서 `ruff check .`, `ruff format --check .`, 해당 `pytest`를 실행한다. 실측 기능 인수에서는 Docker 사전 점검과 Docker 테스트를 반드시 수행한다. 실패한 필수 테스트가 있으면 완료가 아니며, 0건·skip·xfail·미실행·환경 차단은 그 기능의 통과 증거가 아니다.

초기 구조 단계는 테스트 0건·exit 5였다. 현재 단위 테스트는 외부 명령·소켓 연결을 차단하며 Docker 통합 테스트는 명시적 opt-in으로 별도 수행한다.

## 6. 필수 검증 기록

검증 보고에는 날짜·작업 경로·인터프리터·의존성·Docker 버전, 정확한 명령과 exit code, 통과·실패·skip·미실행 건수, 원본·Harness·이미지·벤치마크 해시, 호스트와 목표 하드웨어, 원시 측정·로그 위치, 승인·롤백 참조, 한계·차단 원인·재현 방법을 포함한다.

이번 단계의 실제 검증 명령과 결과는 작업 완료 보고에 남긴다. [README 환경 표](../README.md)에는 초기 확인 결과를 기록했다. 후속 구현의 검증 보고는 실행별 산출물과 연결하여 저장한다.

## 7. 초기 구조 작성 시 실행한 검증

2026-10-14, `<repo>`에서 수행했다. 아래 결과는 초기 문서·구조 작성 당시의 기록이다. 현재 상태는 8~11절을 따른다.

| 실행 명령 | 결과 | 의미 |
| --- | --- | --- |
| `pwd`, `ls -la`, `rg --files --hidden` | 작업 경로와 초기 파일 상태 확인 | 일반 프로젝트 파일 없음; 관리용 숨김 디렉터리 보존 |
| `python3.12 --version`, `python --version`, `uv --version`, `pytest --version`, `ruff --version` | Python 3.12.14, uv 0.12.8, pytest 9.1.1, Ruff 0.16.7 | 명령 가용성 확인; 현재 python·pytest·Ruff는 다른 프로젝트 환경 |
| `command -v docker` | Docker CLI 없음 | 데몬·이미지 빌드·실행 미검증 |
| `python`의 `importlib.metadata` 확인·Pydantic import/검증 스크립트 | Pydantic 2.13.5에서 정수 필드 기본 검증 성공 | 다른 프로젝트 환경에서 해당 버전의 기본 동작만 확인 |
| `ruff check . --no-cache` | exit 0, `All checks passed!` | 현재 파일의 lint 검사 통과 |
| `ruff format --check . --no-cache` | exit 0, `7 files already formatted` | 현재 파일의 format 검사 통과 |
| `PYTHONDONTWRITEBYTECODE=1 python3.12`의 표준 라이브러리 검증 스크립트 | exit 0 | TOML 파싱·Python AST·설명용 패키지 import, 문서 6개·상대 링크 11개·빈 자리표시자 20개 확인 |
| `PYTEST_DISABLE_PLUGIN_AUTOLOAD=1 PYTHONDONTWRITEBYTECODE=1 pytest --collect-only -q -p no:cacheprovider` | exit 5, `no tests collected` | 테스트 0건 확인; 기능 검증 통과가 아님 |

소스 AST 검사는 Python 파일이 설명용 `__init__.py` 하나이고 모듈 docstring만 가진다는 점을 확인했다. 실행 가능한 CLI·Dockerfile·기능 테스트는 없다. 프로젝트 가상환경 생성, 의존성 해결·잠금, 패키지 빌드, Docker 실행, 외부 보안 연동, 목표 하드웨어 실측은 수행하지 않았다.

## 8. 공통 계약·분석 단계의 완료 기준과 증거

2026-10-14, 프로젝트 전용 `.venv`의 Python 3.12.14로 검증했다. 설치 버전은 Pydantic 2.14.1, packaging 26.3, pytest 9.1.1, Ruff 0.16.10이며 uv 0.12.8로 잠금 파일을 관리한다.

| 기준 | 검증 |
| --- | --- |
| 프로젝트 독립 환경과 의존성 잠금 | uv sync, sys.executable·sys.prefix 경로 확인, uv.lock 포함 |
| 아홉 모델의 JSON·필수 필드·타입·UTC·스키마 버전 | 모든 모델 왕복, 누락/알 수 없는 필드·자원 오류·UNKNOWN 모순 거절 |
| Agent 정적 분석 | TOML·requirements·진입점·환경변수 이름·설정 선언, 정상·누락·깨진 입력·symlink·경로 탈출·파일 한도·원본 파일 불변 |
| Target Profiler | 주입한 프로브로 OS·CPU·RAM·GPU·Docker·Python 정상/실패 관측, GPU/CUDA·데몬 접근/실행의 분리 |
| 호환성 네 가지 판정 | 플랫폼·런타임·물리 자원·가상 제한·GPU·CUDA·Docker 권한·의존성 미확인 근거 |
| 향후 Incubation 기록 | 여러 반복, 원본·파생 버전, 예상/검증 분리, 품질 저하·미실측 채택 거절, 코드 변경 승인/테스트/롤백 참조 |
| 오프라인 테스트 | 테스트 fixture가 외부 명령·소켓 연결을 차단. Docker 실행·외부 네트워크 없이 75개 통과; skip/xfail 없음 |

실행 명령: `env -u VIRTUAL_ENV UV_CACHE_DIR=.cache/uv uv sync --python <python3.12>`, `env -u VIRTUAL_ENV UV_CACHE_DIR=.cache/uv uv sync --locked`, `.venv/bin/pytest -q`, `.venv/bin/ruff check .`, `.venv/bin/ruff format --check .`. pytest는 75 passed, Ruff는 lint·format 통과다.

`env -u VIRTUAL_ENV UV_CACHE_DIR=.cache/uv uv build --offline`로 sdist·wheel을 빌드했다. 소스 배포 파일에 캐시·가상환경·Git 메타데이터·개인 설정·환경 파일이 포함되지 않음을 검사했고, wheel에 구현된 계약·분석 모듈이 포함됨을 확인했다. 패키지 빌드는 컨테이너 Harness 빌드와 별개다. 빌드 시 소스 내부 캐시 경고가 있었으나 실제 sdist 파일 목록에서 제외를 확인했다.

위 기록은 Phase 2 당시 결과다. Phase 3 패키징은 9절, Phase 4 실행 어댑터와 검증 상태는 10~11절을 따른다. 코드 변경·최적화·Scheduler·Hardware Emulator·보안 실제 연동·Porting Lite 전체 기능은 미구현이다.

## 9. Phase 3 완료 기준과 검증 증거

2026-10-14, 프로젝트 전용 Python 3.12.14 환경에서 Docker·외부 명령·네트워크 없이 검증했다. 기존 75개는 유지하고 총 147개 단위 테스트를 통과한다. 이 단계의 인수는 명세·파일 패키징·정적 정책이며 Docker 빌드/실행 인수가 아니다.

| 기준 | 검증 범위 |
| --- | --- |
| 명세 생성·스키마·추적 | v1.0 유지·v1.1 상속/JSON, 원본/입력 지문, 부모 버전, 같은 입력의 재현성, 생성기 파일 I/O 없음 |
| 누락·호환성 | 명령 누락 UNKNOWN 사유, UNKNOWN 기본값 미확정, UNSUPPORTED·오래된 보고서·이미지 아키텍처/런타임 충돌 차단 |
| 자원 제한 | CPU/RAM 출력, Target 한도 초과 거절, 부분 요청에서도 Target RAM/CPU 제한 유지, 실제 용량과 가상 제한 구분 |
| 파일 생성 | Dockerfile·Compose·명세·환경 템플릿·안내문·Manifest·소스 해시, 고정 exec-form, 입력 소스 불변 |
| 보안 | non-root·cap_drop ALL·no-new-privileges, read-only 조건 적용, 네트워크 deny/선언 allowlist, bind allowlist·소켓 차단, 비밀 값/소스 차단 |
| 출력 경계 | 상대 경로 탈출·symlink·기존 출력 거절, 쓰기 실패 정리·기존 파일 보존, 크기 한도 |
| 무결성 | 파일 추가/누락·내용·권한·명세/Manifest ID·소스 번들 변경 감지 |
| ARM64 / Buildx | x86_64 호스트와 ARM64 목표/컨테이너 메타데이터 분리, 다중 플랫폼 인자 표현, 미실행/미빌드 플래그 |

실행 명령은 `.venv/bin/pytest -q`, `.venv/bin/ruff check .`, `.venv/bin/ruff format --check .`, `git diff --check`이며 최종 완료 보고에 결과를 남긴다. 단위 테스트에서는 subprocess 및 외부 socket 연결을 차단한다. 성공한 기존 fixture를 입력으로 실제 파일 예시 `artifacts/phase3-arm64-example/`를 생성하고 `ContainerHarnessBuilder.verify()`로 검증했다.

예시는 실제 AI Agent가 아니며 테스트 코드가 실행되면 의도적으로 예외를 발생시킨다. ARM64 목표는 선언, 패키징 호스트는 실제 x86_64 관측이며 상태는 REVIEW_REQUIRED다. image_built=false, execution_verified=false, security_review=UNVERIFIED다. Docker/Compose CLI의 구문 검증·실제 이미지 빌드·Agent 실행·ARM64 실장비·CUDA/TensorRT·성능/기능 동등성은 미실행으로 남긴다. 패키지는 Git에서 제외하며 이를 전체 MVP 완료로 보고하지 않는다.

## 10. Phase 4 구현 및 환경 차단 기록

이 절은 Docker 그룹 권한을 복구하기 전의 기록이다. 현재 검증과 인수 범위는 11절을 따른다. 당시 실패 기록과 산출물은 덮어쓰지 않았다.

2026-10-14, 프로젝트 `.venv` Python 3.12.14에서 확인했다. 기준 브랜치 main과 원격 main은 모두 `b79f8b3d9d7c2f524755443fa8d7d5d7be953d30`이며 시작 작업 트리는 깨끗했다. Phase 1~3 계약과 147개 기존 테스트를 유지했다. 새 런타임 의존성을 추가하지 않아 기존 uv.lock을 유지한다. Pydantic 2.14.1, packaging 26.3, pytest 9.1.1, Ruff 0.16.10을 설치 확인했다.

| 실행 명령 / 확인 | 결과 | 판정 |
| --- | --- | --- |
| `git status --short`, `git log -5 --oneline`, `git ls-remote origin refs/heads/main` | main·원격 커밋 일치. 원격 조회는 네트워크 권한 확장 후 성공 | Git 기준 확인 |
| `docker version` | CLI 29.1.3, API 1.52; Engine socket permission denied | Engine 접근 차단 |
| `docker compose version` | 2.40.3+ds1-0ubuntu1~24.04.1 | CLI 확인 |
| 사용자 제공 CPU 2코어/RAM 1GiB/python:3.12-slim 실행 정보 재검증 | Docker 접근 거부로 run 단계에 도달하지 못함 | 이번 세션 미검증 |
| 변경 전 `.venv/bin/pytest -q` | sandbox 146 passed/1 failed(Unix socket bind 금지); 권한 확장 147 passed | 기존 테스트 정상, 환경 제한 구분 |
| `env -u VIRTUAL_ENV UV_CACHE_DIR=.cache/uv uv sync --locked --offline` | exit 0; 13 packages resolved, 12 packages checked | 프로젝트 환경·잠금 검증 |
| 변경 후 `.venv/bin/pytest -q` (권한 확장) | 182 passed, 8 skipped, exit 0 | 기존 147 + 신규 단위 35 통과; 기본 미허용 Docker 8 skip |
| `.venv/bin/pytest --run-docker -q tests/integration --maxfail=1` (권한 확장) | 1 setup error, exit 1; `docker info` permission denied | 실제 통합 검증 차단. 나머지 7개 미실행 |
| `.venv/bin/ruff check .` | All checks passed, exit 0 | lint 통과 |
| `.venv/bin/ruff format --check .` | 36 files already formatted, exit 0 | format 통과 |
| `git diff --check` | exit 0 | 공백 검사 통과 |

실행 파이프라인의 환경 실패도 JSON으로 보존했다. 최신 기록은 로컬 Git 제외 경로 `artifacts/phase4-environment-check-c38b8c02-cb7b-4437-9ddd-d850a7cf3d79/61a59610-7b58-4bf1-a709-bcd0b1fb53e3.json`이며 SHA-256은 `fbbfbbb88e4ec1416f059e8746fc0ece94bca386245d491cc6135f168f07c000`이다. execution_evidence=UNVERIFIED, functional_validation=UNKNOWN, error_code=DOCKER_COMMAND_FAILED이며 wall-clock·CPU·메모리·Peak는 모두 null이다. **실제 Baseline 측정 성공 결과는 없다.** 이전 환경 점검 기록은 덮어쓰지 않고 같은 로컬 디렉터리에 보존했다.

원본 fixture 분석 해시는 `cf126d954d096bef7855c612f469741dfd2850b6cd758a843ac6f0ec83738a8b`, 소스 bundle 해시는 `93db58e05c7b48f4278c1717e02f0909f1d75d26ca4bc0157345ca3a28bf79fd`, 명세 해시는 `d3febad66e0e1e6d095d092e805d19a0e078be178da3b0320ab8c966de03b21a`다. 이미지 ID·실제 시작/종료 시각·컨테이너 종료/정리 증거는 생성되지 않았다.

변경 파일은 다음과 같다.

- `src/adaptive_agent_harness/contracts/runtime.py`
- `src/adaptive_agent_harness/runtime/docker.py`
- `src/adaptive_agent_harness/orchestration/baseline.py`
- `src/adaptive_agent_harness/benchmark/baseline.py`
- `src/adaptive_agent_harness/storage/baseline.py`
- `tests/conftest.py`
- `tests/unit/test_baseline_runner.py`
- `tests/integration/test_docker_baseline.py`
- `tests/fixtures/reference_agent/app.py`
- `AGENTS.md`, `README.md`
- `docs/PROJECT_SPEC.md`, `docs/ARCHITECTURE.md`, `docs/DEVELOPMENT_PLAN.md`
- `docs/ACCEPTANCE_CRITERIA.md`, `docs/PHASE4_BASELINE.md`

신규 단위 검증은 패키지/승인 변조 거절, 빌드·create·start·wait 실패 보존, timeout·OOM·nonzero 분리, 제한·네트워크·권한 inspect 대조, stdout/stderr 크기 제한, attach 시작·종료 및 subprocess 종료 처리, 기능 UNKNOWN/FAIL, JSON 왕복·비덮어쓰기·버전 추적, 반복/워밍업, telemetry 누락, 정리 실패 중단을 포함한다. fake runtime 결과는 코드 경계 테스트이며 실측 증거로 사용하지 않는다.

실제 Docker build·정상 실행 3회·CPU/RAM cgroup·권한/네트워크·오류·timeout 강제 종료·OOM·실측 telemetry·cleanup은 통합 테스트를 준비했으나 미검증이다. Compose 서비스 실행, 실사용 Agent, 목표 장비, 실제 메모리 lifetime peak, 별도 기능 검증 명령, 외부 보안 서비스, crash 복구, 통계 비교·최적화·자동 변경·Scheduler·에뮬레이션·드론 배포는 미구현 또는 미검증이다. 자세한 경계와 CPU/메모리 정의는 [Phase 4 안내](PHASE4_BASELINE.md)를 따른다.

테스트 성공 후 커밋·일반 push라는 사용자 조건은 실제 통합 검증 실패로 충족되지 않았다. 변경사항을 작업 트리에 보존하며 커밋·push는 수행하지 않았다. Docker 접근 복구 후 통합 테스트와 전체 회귀를 통과시키고 커밋·origin/main 일반 push를 진행해야 한다. Phase 5 제안은 [개발 계획](DEVELOPMENT_PLAN.md#phase-4-이후-진행-조건)의 실측 기준선·비교 가능성·통계·품질 기준 순서를 따른다.

## 11. Phase 4 실제 Docker 검증

2026-10-14, WSL2 Ubuntu의 일반 사용자 권한으로 검증했다. 이 세션의 기존 프로세스에는 새 보조 그룹이 반영되지 않아 기본 호출은 permission denied였으나, `getent group docker`로 사용자 등록을 확인하고 `sg docker` 하위 프로세스에서 접근과 실제 실행을 확인했다. sudo·소켓 권한 변경·패키지 설치 없이 기존 설계를 유지했다. 제품 코드의 추가 수정은 필요하지 않았으며 기존 Phase 4 구현·테스트·문서 변경을 보존했다.

프로젝트 `.venv` Python 3.12.14, Pydantic 2.14.1, packaging 26.3, pytest 9.1.1, Ruff 0.16.10과 기존 uv.lock을 사용했다. 실행 Engine은 Linux x86_64, Docker 29.1.3, cgroup v2다. 별도 목표 장비에서의 성능 측정은 아니다.

| 실행 명령 / 확인 | 결과 | 판정 |
| --- | --- | --- |
| `git fetch origin`, `git rev-list --left-right --count HEAD...origin/main` | 기준 main과 origin/main 차이 0/0 | 기존 이력 보존 |
| `sg docker -c 'id && docker info --format "{{.ServerVersion}}" && docker run --rm hello-world'` | exit 0, Engine 29.1.3, 실제 hello-world 출력 | 일반 사용자 Docker 접근 복구 |
| `env -u VIRTUAL_ENV UV_CACHE_DIR=.cache/uv uv sync --locked --offline` | exit 0, 13 packages resolved, 12 packages checked | 독립 환경·잠금 유지 |
| `sg docker -c 'env -u VIRTUAL_ENV UV_CACHE_DIR=.cache/uv uv run --locked --offline pytest --run-docker -q tests/integration/test_docker_baseline.py --basetemp=artifacts/phase4-docker-validation-20261014/integration --junitxml=artifacts/phase4-docker-validation-20261014/integration-real.xml'` | 8 passed, 59.41초, exit 0 | 실제 Docker 통합 검증 |
| `sg docker -c 'env -u VIRTUAL_ENV UV_CACHE_DIR=.cache/uv uv run --locked --offline pytest --run-docker -q --basetemp=/tmp/aah-p4-full-20261014 --junitxml=artifacts/phase4-docker-validation-20261014/full-real.xml'` | 190 passed, 64.31초, 실패·skip·xfail 없음, exit 0 | 기존 147 + Phase 4 단위 35 + Docker 8 |
| 프로젝트 환경의 `ruff check .`, `ruff format --check .` | exit 0, All checks passed, 36 files already formatted | lint·format 통과 |
| `git diff --check` | exit 0 | 공백 검사 통과 |

실행 준비 중 오류도 별도로 보존했다. 최초 통합 호출은 `--basetemp` 상위 디렉터리 미생성으로 8 setup errors였으며 `integration.xml`에 남겼다. 상위 경로 준비 후 위 실제 통합 8개를 통과했다. 최초 전체 호출은 긴 artifacts 임시 경로가 AF_UNIX의 경로 길이 제한을 넘어 189 passed/1 failed였으며 `full.xml`에 남겼다. 짧은 `/tmp` 경로에서 위 전체 190개를 통과했다. 두 준비 오류는 Docker/Runner 결함이나 성공 증거로 분류하지 않는다. 기존 파일이나 소켓 보안 테스트를 약화하지 않았다.

| 실제 시나리오 | 확인한 결과 |
| --- | --- |
| 정상 3회 반복 | exit 0, functional PASS, 실제 이미지 ID·시작/종료 UTC·CPU/RAM 샘플·제한 inspect·정리 기록 |
| CPU/RAM·권한·네트워크 | 실제 cgroup cpu.max의 quota/period=2, memory.max=1073741824, non-root·CapEff=0·NoNewPrivs=1·loopback만 존재 |
| 비정상 종료 | exit 7, NONZERO_EXIT, stderr 기록, functional FAIL |
| Timeout | SIGTERM 무시 fixture를 1초 timeout 후 강제 종료, exit 137, TIMEOUT, functional FAIL |
| OOM | RAM 64MiB에서 실제 OOMKilled=true, exit 137, OOM, functional FAIL; exit code만으로 OOM 추정하지 않음 |
| 기대 출력 불일치 | exit 0이지만 functional FAIL |
| 로그 한도 | stdout/stderr 각각 최대 4096 bytes, logs_truncated=true, 불완전 로그로 PASS 판정하지 않음 |
| 빌드 실패 | 의도적으로 없는 이미지 태그, DOCKER_COMMAND_FAILED, 실행 증거 UNVERIFIED·기능 UNKNOWN·시간/CPU/RAM null |
| JSON·정리·원본 | 통합별 실행 10개 JSON 왕복, UUID·승인·버전·해시 연결, 0600 결과 파일, 원본 fixture와 패키지 사본 동일, 전용 잔여 컨테이너 및 image tag 0개 |

마지막 전체 실행의 정상 run ID는 `1c1a0f4d-dd9e-48d0-8cbf-caca2484fb23`, `b0924704-26cd-4e27-8106-a3e7e3f264eb`, `b8b8414f-4f76-4910-a0e5-ba8e9a50c83d`다. wall_clock은 각각 4.385480, 4.191052, 4.203498초였으며 CPU와 메모리 샘플을 각각 2개씩 수집했다. kernel lifetime memory_peak는 세 실행 모두 null이다. 이 수치는 기준선의 관측이며 성능 개선·통계적 우위의 증거가 아니다.

검증 산출물은 Git 제외 경로 `artifacts/phase4-docker-validation-20261014/`에 보관했다. 최종 `results/`에는 실행 10개의 BaselineResult JSON이 있고 각 파일 안에 BenchmarkResult·RuntimeRecord·계획·승인이 들어 있다. 디렉터리는 0700, 결과 파일은 0600이다. `validation-manifest.json`은 실행 ID·시나리오·파일 SHA-256과 XML/요약 SHA-256을 연결하며 해시는 `39e6e5c4c598fcb60d2d58771717d53ade173a8cb7955aabae7be2ad284e7360`이다. 원본 fixture `app.py` 파일 SHA-256은 `a8520333ec67a884ef0bd7f4cee9cd5eb5b6bfd43b4d224177e4279474645e5b`다. 실행 원문·원본 Agent·대용량 결과·자격 증명을 소스 커밋에 포함하지 않는다. 기존 환경 차단 산출물과 초기 실패 보고서도 보존했다.

**Phase 4의 현재 구현 범위인 승인된 reference fixture 빌드·실행·제한·관측·반복·저장·실패 구분·정리의 완료 기준은 충족했다. 전체 MVP는 인수하지 않았다.** 실사용 Agent·품질 동등성, 별도 목표 실장비·ARM64·GPU, Compose 서비스 실행, 실측 워밍업, 사용자 취소 API, crash 복구, 실제 memory lifetime peak, 외부 보안 서비스, 통계 비교·자동 최적화는 미검증 또는 후속 범위다. 단위 테스트의 fake 결과는 실측으로 사용하지 않는다. 다음 작업은 별도 승인된 기존 사용자 Agent의 기준선과 Phase 5 비교 가능성·품질·통계 기준이며 이번 변경에는 추가하지 않는다.

## 12. Phase 5A~5B 완료 기준과 검증

2026-10-14, 기준 main/origin/main `208121a`의 깨끗한 작업 트리에서 시작했다. 기존 Phase 4 소스·reference fixture·기록을 보존하고 프로젝트 전용 Python 3.12.14/uv.lock을 재사용했다. Pydantic 2.14.1, packaging 26.3, pytest 9.1.1, Ruff 0.16.10이며 새 의존성이나 시스템 패키지를 설치하지 않았다. 실제 Docker는 기존 docker 그룹을 sg 하위 프로세스에 적용한 WSL2 Ubuntu/Linux x86_64/Engine 29.1.3/cgroup v2다.

| 완료 기준 | 실행 검증과 결과 |
| --- | --- |
| 정적 요구사항·명시적 계약 | AST read/write/directory/format/env/CLI 관찰, source hash 재확인, 미확인 필요성/schema/주기/순서는 UNKNOWN, Agent import/실행 없음 |
| 로컬 데이터·Replay | CSV/JSON/JSONL→세 출력 format, 필수 field/type·중복 key·NaN/overflow·문법·빈 입력, REJECT/QUARANTINE, 원본 불변, projection·결정성·파생 버전/parent·별도 프로세스 복원 |
| 안전한 스트리밍·저장 | 16MiB 초과 JSON/18,000개 record를 4개/8KiB buffer로 처리, fixture setup을 제외한 tracemalloc peak < 5MiB, source/record/output/count 한도, symlink/traversal/root 교체, write 실패 정리, 기존 빈 version 디렉터리 비덮어쓰기 |
| Harness / Baseline | exact data approval·version/schema/actual bytes 재검증, 누락/UNKNOWN/다른 Agent/plan hash 차단, private package, actual container FILE_ARG/ENV_PATH, root 소유 0444 file·0555 parent 읽기/쓰기 차단, CPU/RAM 제한·network/security 유지, 데이터 측정과 미실행 Agent 구분 |
| 비교·분석·계획 | warmup 제외·통계·독립 preparation 중복 제거, source/data/evaluator/Target/Host/Engine/method 비교, 품질 저하 거절·증거 부족/불안정 보류, OOM/timeout/nonzero/CPU와 추가 측정, 다른 조건끼리 변동 계산 금지, frozen baseline·budget·scope·apply/execute=false |
| Simulator 경계 | requirement/capability JSON, 선택적 기능 UNKNOWN/UNSUPPORTED, backend 없는 선언을 성공으로 반환하지 않음, Mock 응답 SIMULATED, 연결 역할은 Porting Manager |
| 기존 기능 | 기존 182개 단위 + Phase 4 Docker 8개 그대로 통과, 기존 실제 Phase 4 JSON 10개 재해석 성공, 원본 reference fixture 변경 없음 |

최종 명령과 exit code:

| 명령 | 결과 |
| --- | --- |
| `git fetch origin`, `git rev-list --left-right --count HEAD...origin/main` (작업 시작) | 0/0, exit 0 |
| `env -u VIRTUAL_ENV UV_CACHE_DIR=.cache/uv uv sync --locked --offline` | 13 packages resolved/12 checked, exit 0, 기존 lock 유지 |
| `sg docker -c '.venv/bin/pytest --run-docker -q --basetemp=/tmp/aah-p5-accepted-20261014 --junitxml=artifacts/phase5-validation-20261014/accepted.xml'` | **289 passed, 132.46초, 실패·skip·xfail 0, exit 0** |
| `.venv/bin/ruff check .` | All checks passed, exit 0 |
| `.venv/bin/ruff format --check .` | 54 files already formatted, exit 0 |
| `git diff --check` | exit 0 |
| 새로운 `.venv/bin/python` 프로세스의 `PreparedData.load(...).replay()` | `[id=1,2,3]` 재현, 해시/schema/count 검증, exit 0 |
| `sg docker -c 'docker ps -aq --filter label=org.adaptive-harness.run && docker image ls -q --filter reference=adaptive-baseline:*'` | 출력 없음, 전용 잔여 container/tag 0, exit 0 |

기존 190개를 유지하고 신규 단위 93개(데이터 53, Docker 상태 관측 2, 비교/가설/계획 26, Harness 연결 9, Simulator Mock 3)와 Docker 데이터 6개를 추가했다. 기본 pytest에서는 명시적 미허용 Docker 14개를 skip하며 통과 증거가 아니다. 위 최종 전체 실행은 --run-docker로 모두 실제 수행했다. 단위 테스트의 synthetic measured 입력은 계약 경계용이며 실제 최적화 성과로 사용하지 않는다.

문제와 수정도 구분했다. 변경 전 전체 회귀는 189 passed/1 failed였고 OOM 사례가 exit 137/OOMKilled=false로 관측됐다. Docker adapter에서 종료 상태를 최대 1초 재조회하며 OOMKilled=true 관측만 OOM으로 판정한다. 새 데이터 Docker 6개는 처음 COPY --chmod의 BuildKit 의존성 때문에 실패했다. private context·일반 COPY·고정 exec-form 권한 설정으로 legacy builder에서 재검증했다. 중간 검사에서 비교 fixture의 evaluator를 원래와 같은 해시로 변경한 테스트 오류 및 import 순환·format 차이도 수정했다. 이를 최종 실패/skip으로 숨기지 않았으며 최종 실패는 없다.

실제 Docker 결과는 16개(기존 정상 3회 및 오류/정책/로그/빌드 7개, 데이터 6개)다. 최종 Git 제외 경로 `artifacts/phase5-validation-20261014/accepted-results/`에 0700/0600으로 보존했다. `accepted-manifest.json`은 run/benchmark/pipeline version ID와 JSON SHA-256을 연결하며 해시는 `6aca97002389850ea6dec7a95c42febf2f0e6ca0285d687d70c7c8ba9419c64a`다. `replay-example/`은 별도 프로세스에서 재검증한 private artifact다. 기존 Phase 4 결과와 중간 검증 기록은 덮어쓰지 않았다. 원본 데이터·Agent·대용량 결과·자격 증명은 소스 커밋에 넣지 않는다.

실제 비교 예시는 정상 실측 3개를 2/1개 그룹으로 나눈 `accepted-comparison.json`이다. 통계는 실제 값에서 계산했지만 품질 동등성 증거와 충분한 독립 반복이 없으므로 **INCONCLUSIVE**, improvement_fraction은 UNKNOWN/null이며 성능 향상 수치를 생성하지 않았다. `accepted-bottlenecks.json`은 실제 CPU 활동·OOM·timeout·nonzero와 근거 run ID를 연결한다. `planned-only-experiment.json`은 OOM 기록에 근거한 Harness 가설·frozen baseline·4회/120초 예산·검증 기준이며 apply_changes=false다. 후보 적용/실행은 0회다. 역할과 API는 [Phase 5 안내](PHASE5_FOUNDATION.md)를 따른다.

변경 파일:

```text
AGENTS.md
README.md
docs/ACCEPTANCE_CRITERIA.md
docs/ARCHITECTURE.md
docs/DEVELOPMENT_PLAN.md
docs/PHASE4_BASELINE.md
docs/PHASE5_FOUNDATION.md
docs/PROJECT_SPEC.md
src/adaptive_agent_harness/analyzer/__init__.py
src/adaptive_agent_harness/analyzer/data.py
src/adaptive_agent_harness/benchmark/baseline.py
src/adaptive_agent_harness/benchmark/bottleneck.py
src/adaptive_agent_harness/benchmark/comparison.py
src/adaptive_agent_harness/contracts/base.py
src/adaptive_agent_harness/contracts/data.py
src/adaptive_agent_harness/contracts/harness.py
src/adaptive_agent_harness/contracts/incubation.py
src/adaptive_agent_harness/contracts/optimization.py
src/adaptive_agent_harness/contracts/runtime.py
src/adaptive_agent_harness/contracts/simulator.py
src/adaptive_agent_harness/data/__init__.py
src/adaptive_agent_harness/data/local.py
src/adaptive_agent_harness/harness/_utils.py
src/adaptive_agent_harness/harness/builder.py
src/adaptive_agent_harness/harness/data.py
src/adaptive_agent_harness/harness/generator.py
src/adaptive_agent_harness/orchestration/baseline.py
src/adaptive_agent_harness/porting/simulator.py
src/adaptive_agent_harness/runtime/docker.py
tests/fixtures/data_reader/app.py
tests/integration/test_docker_data_pipeline.py
tests/unit/test_data_pipeline.py
tests/unit/test_docker_observation.py
tests/unit/test_empirical_optimization.py
tests/unit/test_harness_data.py
tests/unit/test_simulator.py
```

**현재 Phase 5A~5B 완료 기준을 위 검증 범위에서 충족했다.** 실제 사용자 Agent·LLM API E2E, 목표 실장비/ARM64/GPU/Windows/Junction, 실제 Simulator/PX4/Gazebo/ROS 2/AirSim, 외부 API/DB/영상/broker, nested schema, end-to-end consumer 지연, pipeline OS CPU/RAM quota, crash journal/recovery, 후보 적용/반복 실행·Agent patch·coding agent·자동 최적화·Scheduler·에뮬레이션·드론 배포는 미검증 또는 미구현이다. 검증한 이미지 계열은 python:3.12-slim이며 다른 이미지의 필수 build 도구/권한 호환성은 별도 확인이 필요하다. 비교의 변동/효과 정책은 통계적 유의성 보장이 아니다. Phase 5C는 별도 승인된 사용자 Agent/evaluator, 독립 반복·품질 기준, exact diff·승인·budget·rollback부터 시작하고 Phase 5D에서만 후보 실행·판정을 연결한다.

## 13. Phase 5C~5D 검증

기준 `main/origin/main 2ae8f7c`의 깨끗한 worktree에서 시작했다. `git fetch origin` 이후 0/0을 확인했다. 프로젝트 Python 3.12.14, uv 0.12.8, 기존 uv.lock/Pydantic 2.14.1/pytest 9.1.1/Ruff 0.16.10을 재사용하고 새 의존성·시스템 패키지를 설치하지 않았다. Docker Engine 29.1.3/Compose 2.40.3/cgroup v2를 WSL2 Ubuntu에서 기존 docker 그룹의 sg 하위 프로세스로 사용했다. 소켓 권한·사용자 설정·다른 프로젝트를 변경하지 않았다.

변경 전 전체 Docker 회귀는 **289 passed, 139.69초, 실패/skip 0**이었다. 기존 Ruff lint/format(54 files)와 diff check도 통과했다. 기존 Agent/data_reader fixture, data/local.py, SimulatorAdapter, contracts/optimization의 계획 전용 권한, uv.lock, 이전 실험 JSON은 변경하지 않았다.

| 요구사항 | 검증 범위 |
| --- | --- |
| 책임 분리 | optimizer의 순수 가설/계획/평가, PortingService/PortingManager의 기존 로컬 준비·패키징·Compatibility·Mock invoke/validate, 주입된 Runner/저장소, 실제 simulator 없음 |
| 근거·Patch·승인 | 실측 finding/run ID 연결, unknown/외부 근거, exact 계획 해시/승인/unknown 검토, stale 변경, CLI interface 및 numeric bounds, 금지 privilege/network/mount/code 필드, Target 자원 초과/UNKNOWN 차단 |
| 후보 실행·버전 | 실제 CPU/RAM/timeout/CLI 변경, 새 Harness/parent/source/approval/run ID 연결, 독립 image/container, 동일 Agent·데이터/pipe version, 결과 JSON 보존 |
| 평가·반복 | 동일 evaluator/환경/Target/수집 방법, warmup 제외, 3회 이상 측정, exact-output 품질 동등성, 기능 실패·변동/부족·조건 불일치, 중복/시간/횟수/개선 없음 예산, 매 반복 재계획과 외부 승인, 목표 조기 종료 |
| 실패·복귀 | build/create/wait/timeout/remove 실패 주입, 실패 후보 discarded와 이전 최적 후보 유지, 원본 bundle/manifest 재검증, 실제 timeout·OOM/nonzero 기존 Docker 회귀, 컨테이너/tag 정리 |
| 데이터 변경 | 별도 DataApproval과 exact 파생 buffer 명세, PortingManager.prepare_data, 부모 version/output hash 보존; pipeline version 차이는 INVALID로 개선 채택 금지 |
| 저장·보안 | 원자적 비덮어쓰기/partial write 실패, UUID JSON 재해석, 저장 경로 symlink/inode 교체 거절, verify 후 spec 교체 해시 재검증, 새 plan/approval credential sentinel 차단 |
| 원본·이전 기록 | source/data byte 불변, 이전 public API/false-only 계획 계약 회귀, 이전 결과·immutable baseline package 변경 없음; 운영 자동 배포/source patch 없음 |

명령과 최종 결과는 아래에 확정한다. 단위 fake/synthetic timings과 Mock SIMULATED는 실제 성능 증거가 아니다. 실제 fixture만 Docker로 실행하며 사용자 Agent/LLM API E2E는 실행하지 않았다.

최종 명령과 결과:

| 명령 | 결과 |
| --- | --- |
| `env -u VIRTUAL_ENV UV_CACHE_DIR=.cache/uv uv sync --locked --offline` | 13 resolved/12 checked, exit0, 기존 lock 유지 |
| `sg docker -c '.venv/bin/pytest --run-docker -q --basetemp=/tmp/aah-p5cd-stable-20261014 --junitxml=artifacts/phase5cd-validation-20261014/stable.xml --tb=short'` | **328 passed, 540.69초, 실패/skip/xfail0, exit0** |
| `.venv/bin/ruff check .` | PASS, exit0 |
| `.venv/bin/ruff format --check .` | 64 files already formatted, exit0 |
| `git diff --check` | PASS, exit0 |
| 별도 Python 프로세스의 결과/패키지 복원 | 실제 결과46개/후보7개/보고서2개/검증 패키지2개 Pydantic·SHA·manifest·0700/0600 검증 PASS |
| 기존 결과 재해석 및 보존 | Phase4/5 JSON26개 PASS, 기존 accepted-manifest SHA 변경 없음 |
| `docker ps -a`, 전용 `adaptive-baseline:*` image 조회 | 최종 출력 없음, Agent 및 build intermediate container/tag 잔여0 |

기존275 단위+14 Docker=289개를 유지하고 새 단위37+Docker2개를 추가해 **312 단위+16 Docker=328개**를 통과했다. Docker 옵션 없는 기본 실행에서 통합16개 skip은 실제 통과 증거가 아니다.

최종 fixture 실측(초, warmup 제외3회 median):

| 변경 | Baseline | 후보 | 판정 |
| --- | --- | --- | --- |
| CPU1→2 | 6.212260 | 6.219741 | REGRESSED/최소 개선 미달로 거절 |
| RAM512MiB→1GiB | 6.212260 | 6.206600 | REGRESSED/최소 개선 미달로 거절 |
| Timeout10→0.1초 | 6.212260 | 1.181660 | 실제 TIMEOUT·기능 실패로 거절; 성능 개선으로 취급하지 않음 |
| --mode0→1 | 6.212260 | 6.245750 | exit0이지만 wrong-output 기능 FAIL로 거절 |
| --delay6→2초 | 6.212260 | 2.214799 | IMPROVED, exact-output 품질 유지, CV0.001458 |
| adaptive mode 실패 후 delay 재계획 | 6.212260 | 2.233068 | IMPROVED, CV0.009467, 목표3초 달성 후 GOAL_REACHED |

CPU/RAM quota는 Docker inspect와 기존 cgroup 테스트에서 검증했다. sampled resource telemetry를 보존하며 짧은 실행의 미수집 CPU/RAM과 kernel lifetime peak는 null/UNKNOWN이다. 공급 metrics는 동일 preparation의 사전 측정으로 별도 유지하고 end-to-end consumer latency로 해석하지 않는다.

최종 artifact manifest SHA-256은 `d8e2e451f01ac5cdf9669566a0c49f1794d811936f8bd8e870b5d1f7bdc9d704`다. 검증된 package copies는 `packages/4f0aa370-2830-4140-b52b-ad296f919fa3`와 `packages/e988acbf-b5d6-4d25-b160-99c7a359d650`이며 Agent source SHA는 `83bdc217a88fceae34c63583c5304f8f2535166d54d76175aa5d01cee8fa67f6`이다. 원래 immutable 보고서의 test path는 수정하지 않고 manifest에서 persistent copy와 hash를 연결한다. Source/data·앞선 실패/관측 기록은 덮어쓰지 않았다. 이 검증은 repository fixture의 대기 설정 실험이며 사용자 Agent의 성능 개선을 증명하지 않는다.

새 실제 통합은 `test_docker_incubation.py`의 후보/적응 루프와 build 취소 2개 시나리오다. Baseline warmup 1+측정 3회, CPU 1→2, RAM 512MiB→1GiB, timeout 10→0.1초, numeric --mode 0→1(품질 실패), --delay 6→2초의 **후보 5개/20회** 및 측정 기반 adaptive loop의 **추가 후보 2개/6회**를 검사한다. 후보 총7개, Agent 실행 총30회이며 기존 데이터 version을 유지한다. Harness 자원 확대의 인과적 개선을 주장하지 않는다. 명시적 delay knob는 fixture의 알려진 대기만 줄이고 출력 동등성을 검사하는 실험 입력이다.

후보 파일/출력은 Git 제외 private `artifacts/phase5cd-validation-20261014/`에 보존한다. 최종 manifest는 원래 테스트 경로와 각 실제 결과의 ID·SHA-256, 최종 검증 package 참조를 연결한다. 중간 전체 회귀는 324 passed였고, 보강 후 327개 실행에서 326 passed/1 failed가 있었다. 원인은 timeout 후보의 네 번째 Docker build가 fixture의 30초 제한을 초과한 것이다. Agent 미실행을 UNVERIFIED/INVALID로 기록한 것은 올바른 판정이었다. --force-rm으로 legacy build 실패/취소의 intermediate container 정리를 보강하고 fixture의 build timeout 60초·후보 budget 180초·초기 캠페인 900초로 단계별 예산을 분리했다. 실제 build 취소/중간 컨테이너 제거는 별도 테스트에서 1 passed/5.51초였다. 최초 실패의 stopped build container 한 개는 exact 후보 Harness ID 소유권을 확인한 뒤 정리했다. 기존 결과/다른 컨테이너는 삭제하지 않았다. 다음 전체 회귀는 327 passed/1 failed였고 짧은 --delay 후보의 실제 변동계수 17.2% 때문에 INCONCLUSIVE였다. wall-clock 0.815269/0.833952/1.096856초를 관측했고 엔진은 개선을 확정하지 않았다. fixture의 승인된 설정을 baseline wait 6초/후보 2초/목표3초로 조정해 Docker 시작 지연의 상대 영향을 낮췄다. 비교의 최소3회·CV<=0.1·효과/변동·품질 기준은 완화하지 않았다. 두 중간 실패는 신규 시나리오의 테스트 설정 문제이며 변경 전 기존289개는 통과했다. 원시 결과와 실패 XML은 보존한다. 실패한 package를 포함한 감사 자료를 자동 삭제하지 않는다. Runtime이 만든 전용 container/tag만 정리한다. 과거 Phase 4/5A~5B artifact는 덮어쓰지 않았다.

변경 파일:

```text
AGENTS.md
README.md
docs/PROJECT_SPEC.md
docs/ARCHITECTURE.md
docs/DEVELOPMENT_PLAN.md
docs/ACCEPTANCE_CRITERIA.md
docs/PHASE5_FOUNDATION.md
docs/PHASE5_INCUBATION.md
src/adaptive_agent_harness/contracts/adaptation.py
src/adaptive_agent_harness/optimizer/planner.py
src/adaptive_agent_harness/optimizer/evaluator.py
src/adaptive_agent_harness/orchestration/baseline.py
src/adaptive_agent_harness/orchestration/incubation.py
src/adaptive_agent_harness/runtime/docker.py
src/adaptive_agent_harness/porting/manager.py
src/adaptive_agent_harness/storage/experiments.py
tests/fixtures/configurable_reader/app.py
tests/unit/test_adaptation.py
tests/integration/test_docker_incubation.py
```

현재 제한은 concurrency=1, 최대20후보/100실행/86400초이며 안전한 정리의 bounded command 시간 때문에 총 경과 시간은 budget을 초과할 수 있다. Data Pipeline 설정 후보는 별도 exact 데이터 승인을 요구하고 version 불일치 비교는 INVALID다. 외부 secret bindings를 가진 Agent의 incubation 비교, 범용 기능 품질 evaluator, SIGKILL journal/자동 resume, 여러 프로세스 간 Scheduler는 미지원이다. Agent-internal diagnostic backend가 없으므로 자동 코드 수정 필요성 확정은 하지 않고 NEEDS_INVESTIGATION을 반환한다. 계약의 AGENT_MODIFICATION_REQUIRED는 독립 진단·실패/실측·예상 scope·사용자 승인 필요성을 요구한다.

사용자 Agent·실제 LLM/SDK·목표 실장비·ARM64/GPU/Windows native/Junction, PX4/Gazebo/ROS 2/AirSim/실제 드론/하드웨어 에뮬레이션, Coding Agent/source patch, 운영 자동 배포와 복잡한 Scheduler는 미구현 또는 미실행이다. Fixture 실측·Mock·정적 호환성은 이를 대체하지 않는다. 이후 단계는 승인된 사용자 Agent의 별도 기능 품질 evaluator와 환경 지문, external binding 안전 비교, 독립 pipeline 반복/비교 정책, SIGKILL 이력/취소 경계, 실제 Simulator backend 요구사항을 먼저 확정한다. API와 예산·보존 경계는 [후보 실행 안내](PHASE5_INCUBATION.md)를 따른다.

Phase 6A 추가 인수 조건: SOC 기준 커밋 `e7ffeb957b1ec4baf9ef7d42f1130278f6a4245b`와 같은 입력·공식 모델·설정·평가기의 새 Native/Container 관측을 비교한다. 정책·승인·상태는 정확히 일치하고 수치 오차는 실행 전 `atol=1e-6`, `rtol=1e-5`로 고정한다. 10개 동등성 항목에 미검증·불일치가 있으면 최적화 실험을 진행하지 않는다. 현재 모델 10개 정적 무결성 및 비교 계약 단위 검증까지이며 실제 동등성 인수는 미완료다. 과거 Native 결과와 기존 reference Docker 테스트는 이를 대체하지 않는다. [최신 준비 보고](PHASE6A_REAL_SOC.md)를 참조한다.

독립 환경 인수는 잠금 버전 차이 자체를 충돌로 간주하지 않고 실제 Python/전이/선택 기능 제약을 확인해야 한다. archive SHA·metadata·source Wheel inventory/리소스·모델 무결성, 새 환경 설치·기능 검증이 모두 필요하다. UNBOUND_CACHE/UNKNOWN/검색 한도/기록된 후보 집합의 CONFLICT를 설치 성공으로 바꾸지 않는다. 과거 LiteRT/backport Python 충돌은 원본으로 확인한 backports-strenum 1.2.8 정적 후보에서 해소됐으나 전체 구성의 설치·실행 검증은 남았다. [의존성 보고서](PHASE6A_DEPENDENCIES.md)의 이전 이력과 [하드웨어 의존성 보고서](PHASE6A_HARDWARE_DEPENDENCIES.md)의 최신 판정을 구분한다.

환경 호환성 탐색은 확인된 metadata와 유한 runtime/Backend 후보만 사용하고, 미확인 버전·기능 누락·호출 경계 없는 분리를 해결책으로 채택하지 않아야 한다. dependency diff·archive/source build·자원 비용의 불확실성·증거 지문·설치/검증/복구/승인 계획을 남긴다. STATIC_COMPATIBLE은 실행/ABI/기능/정책 동등성을 대체하지 않는다. [호환성 탐색 보고서](PHASE6A_COMPATIBILITY.md)의 7개 BLOCKED 구성은 과거 탐색 이력이며 Phase 6A는 여전히 INCONCLUSIVE다.

하드웨어 의존성 인수는 Target의 OS·CPU architecture·Python ABI·GPU/CUDA·RAM/저장 공간과 Agent의 명시적 요구를 보존해야 한다. CPU/GPU 후보별 원본 METADATA binding·Wheel tag·marker/extra·전이 그래프를 확인하고, 다른 distribution 이름이나 미확인 버전을 임의 대체하지 않는다. 압축 archive 크기를 설치 크기나 RAM으로 취급하지 않으며 미확인 값은 null이다. 공식 조회·다운로드·설치·실행은 각각 정확한 승인 범위를 요구한다. 현재 분석 API와 오프라인 회귀만 검증했고 CPU 배포본 확인·설치·Native/Container 동등성은 미완료다.

## Phase 6A Wheel 준비의 인수 한계

[Source Wheel 준비](PHASE6A_WHEEL_READINESS.md)의 소스 hash/목록·Backend pin·계획 승인·예산, .pth default deny/정확한 예외+시작 증거, exact URL/metadata/tag, READY/BLOCKED/UNKNOWN 검사는 오프라인 Fixture로 검증한다. 정적 계획과 handcrafted Wheel 검증을 실제 소스 빌드 또는 SOC 실행으로 합산하지 않는다. SOC 설치는 현재 BLOCKED, Phase 6A는 INCONCLUSIVE이며 실제 빌드/설치·시작 효과·Native/Container 동등성을 별도로 검증해야 한다.

[Secure Build 기반](PHASE6A_SECURE_BUILD.md)은 별도 명시적 `--run-build-sandbox` 옵션으로 최소 Fixture의 실제 격리·자원 제한·timeout/실패/정리·Wheel 검증을 확인한다. 격리 강제 확인 실패 시 Backend 미실행, 미승인/중복 실행 차단, 실제 source-bound manifest 유지가 필요하다. Fixture 성공을 실제 uv_build/SOC Wheel 빌드나 Python 3.12.14 기능·정책 동등성으로 승계하지 않는다. 실제 4개 빌드는 새 정확한 envelope 승인, 설치와 실제 Setuptools 시작 검증은 독립 승인이 필요하다.

## Phase 8E 공통 운영 모드

[Dual-mode 명세](PHASE8E_DUAL_MODE.md)를 따른다. Personal/Server는 같은 Platform/Host/Porting/Incubation/SQLite를 사용한다. 정적 준비·오프라인 검증과 실제 개인/서버 E2E 인수는 별개다. Portable 의존성 lock 및 서버 인증은 미검증/후속 범위다.

## Phase 8F-R0 배포 준비

[배포 준비 명세](PHASE8F_R0_READINESS.md)를 따른다. Source export/정적 packaging 검사와
깨끗한 설치를 구분한다. Doctor/Preflight는 실행 권한이 아니며 namespace 설정 조회만으로
실제 격리를 승인하지 않는다. 전체 Personal E2E는 새 설치·컨테이너·후보 승인 후의 실제
Receipt/품질/SQLite/자원 반환 증거가 있어야 완료로 판정한다.

## Personal 판정 기준

| 판정 | 필수 근거 | 현재 범위 |
| --- | --- | --- |
| PERSONAL_IMPLEMENTED | 기존 Core와 연결된 실제 CLI/API | 분석·생성·승인 기반 부화·SQLite 조회 코드 존재 |
| PERSONAL_OFFLINE_VERIFIED | 관련 계약/CLI/정책 테스트 통과 | 실행 권한·설치 성공으로 확대하지 않음 |
| PERSONAL_E2E_VERIFIED | 깨끗한 소스 설치 → CLI → Harness → 승인된 실제 Baseline/후보 → 평가 → SQLite 조회 → 종료·반환 Receipt | 아직 부여하지 않음; 과거 Fixture 실측만으로 대체 금지 |
| DEFERRED_SERVER_VALIDATION | 서버 인수로 분리한 검증 목록·보존된 코드/테스트 | SOC 대형 설치·심층 격리·장시간 다중 Harness·부하·전체 대규모 회귀 |
| BLOCKED | 개인 경로의 필수 입력·권한·격리·설치 증거 누락 | 제품 Wheel/CLI 설치 미검증, 새 실행 승인 및 허용 격리 조건 필요 |

각 기능별로 판정하며 서버 연기를 PERSONAL_E2E_VERIFIED로 해석하지 않는다.
Phase 6A SOC 설치 BLOCKED / 전체 INCONCLUSIVE는 그대로 유지한다.

## Personal CLI 설치 경계 (Phase 9F-D-R4)

[설치 명세](PHASE9F_D_R4_PERSONAL_INSTALL.md)에 따라 PERSONAL_CLI_INSTALL의 일반 venv 계획·사용자 검토·Mock 검증을
MANAGED_SECURE_INSTALL 및 EXTERNAL_AGENT_RUNTIME과 분리한다. venv는 보안 Sandbox가 아니며
Personal 설치 성공은 Agent 실행 권한·관리형 Credential 예외·Namespace 검증을 부여하지 않는다.
PERSONAL_INSTALL_IMPLEMENTED / PERSONAL_INSTALL_OFFLINE_VERIFIED는 계획·승인 인터페이스·Mock 범위다.
실제 설치·Console Script 검증 전에는 PERSONAL_INSTALL_VERIFIED로 표시하지 않는다.
현재 HEAD·미커밋 작업 트리·검증된 frozen Wheel을 구분하며 공개 배포/설치 검증은 후속 승인 대상이다.


## Phase 10A DecisionAdvisor

[DecisionAdvisor 명세](PHASE10A_DECISION_ADVISOR.md)에 따라 기본 DISABLED 및 명시적 ADVISORY Mock 연결을 검증한다. 기존 Compatibility/Evaluator/승인 결과는 불변이며 EVALUATED는 활성화하지 않는다. SQLite Audit·Model/Evidence hash·실패 fallback·기존 Core 회귀를 완료 기준으로 한다. 실제 CPU 모델 다운로드·설치·추론·worker 메모리/종료 검증 및 성능 비교는 별도 Phase 10B 승인 대상이다. 오프라인 통과를 실제 Laya 검증으로 승격하지 않고 Phase 6A BLOCKED/INCONCLUSIVE를 유지한다.


## Phase 10A-R1 ReasoningSupport

[ReasoningSupport 명세](PHASE10A_R1_REASONING_SUPPORT.md)에 따라 Laya는 숫자형 추론 참고 신호만 제공한다. OpenAI는 새 Privacy/CONNECT 검토 후 신호를 참고하거나 다른 판단을 제안할 수 있으며, 최종 Compatibility/Evaluator·Baseline·사용자 승인 경계는 유지한다. Disabled 공개 API/기존 경로·Mock Responses 후속 승인·SQLite 재개·Prompt Injection 차단을 검증한다. 실제 모델 다운로드/추론·CPU Worker는 Phase 10B 별도 승인 대상이고 Phase 6A BLOCKED/INCONCLUSIVE를 유지한다.


## Phase 10B CPU Worker Readiness

[CPU Worker 명세](PHASE10B_LAYA_CPU_WORKER.md)에 따라 기존 Docker Sandbox·Host Manager·SQLite Audit를 재사용하는 단일 CPU 모델 Worker의 계약·실행 어댑터·Mock 검증을 추가한다. 기본 Laya Adapter는 비활성/미승인 상태를 유지하고 WorkerRequest의 정확한 별도 TOOL 승인을 요구한다. 모델/구현 해시·입력/출력·CPU/RAM/PID·네트워크·Namespace·종료 확인과 예약 보존을 검증한다. 실제 Worker·모델 다운로드/추론·메모리 실측은 별도 승인 전까지 NOT_TESTED/BLOCKED이며, 기존 Core/Evaluator/Approval/Runtime 정책과 Phase 6A BLOCKED/INCONCLUSIVE를 유지한다.

Phase 10B 추가 Scoring은 INITIAL/ADAPTATION에 공통 3후보 계약을 사용한다. 기존 Compatibility가 FIT/PASS로 검증한 집합만 평가하고, 전부 부적합하면 BLOCKED와 새 CONNECT 필요를 반환한다. 후보 집합·실측 Baseline·Model/정책 지문을 결합하며 점수로 설정/채택/승인을 변경하지 않는다. [세부 계약과 Phase 10C 계획](PHASE10B_LAYA_CPU_WORKER.md)을 따른다.

## Phase 10C — Scoring Benchmark Readiness

[Phase 10C 명세](PHASE10C_LAYA_BENCHMARK.md)에 따라 CPU4/RAM4GiB INITIAL 및 합성 병목 ADAPTATION Fixture, 동일 후보 집합의 A/B/C 비교 계약을 검증한다. 합성 관측은 SIMULATED로 보존하고 실제 Worker는 거부한다. Worker 수 설정 인터페이스가 없는 M3는 UNKNOWN으로 제외한다. 모델·전체 CPU 의존성·격리·성능 실측이 없으면 BLOCKED_NOT_EXECUTABLE이며 실제 다운로드/설치/추론/API는 별도 승인 대상이다. Core/Evaluator/승인/Phase 6A 경계를 유지한다.

## Phase 10C-R1 — Model / Runtime Readiness

[공급망·Runtime 준비 명세](PHASE10C_R1_MODEL_RUNTIME_READINESS.md)에 따라 모델 파일 전체 bytes/Git digest와 CPU Wheel 후보를 고정하고 기존 Wheel의 RECORD를 스트리밍 감사한다. 메타데이터 후보·로컬 파일·native 실행 검증을 구분한다. 전체 SHA-256/원본 Wheel closure/2GiB Peak RSS/실제 namespace·cgroup 근거가 없으면 BLOCKED_NOT_EXECUTABLE이며, readiness 보고서는 실행 승인이 아니다. 기존 Worker/Scoring/Core/Approval 정책을 유지한다.

## Phase 10C-R2 — Acquisition / Sandbox

[모델 확보·Sandbox 준비 명세](PHASE10C_R2_ACQUISITION_SANDBOX.md)에 따라 도달 가능한 고정 의존성 Lock, 모델 5개 원본 bytes 검증, 모델 없는 CPU Sandbox Mock을 분리한다. 다운로드는 후속 명시 승인 범위에서만 수행하고 설치/추론/실제 Sandbox 승인을 승계하지 않는다. 실제 격리·2GiB Peak RSS가 UNKNOWN이면 모델 실행은 BLOCKED_NOT_EXECUTABLE이다. 기존 Scoring·Core·Approval와 Phase 6A BLOCKED/INCONCLUSIVE를 유지한다.

## Phase 10C-R2-R1 — Personal Laya uv

[Personal Laya 경로](PHASE10C_R2_R1_PERSONAL_LAYA.md)는 전용 `environments/laya/uv.lock`과 루트 `.venv-laya`, 승인된 단일 CPU subprocess를 사용한다. Docker/수동 Wheel 완비/관리형 설치는 Personal 선행 조건이 아니다. 기존 AAH `.venv`/루트 Lock, 관리형 Worker와 외부 Agent Runtime 정책은 유지한다. uv 해결·Mock 성공과 실제 설치/import/모델 추론을 구분하며 설치·모델 확보·첫 추론은 각각 별도 승인 대상이다. 설치 명령과 현재 차단 조건은 [전용 uv 프로젝트](../environments/laya/README.md)를 따른다.

## Personal Laya Linux process lifecycle

[Linux 관측·결과 보존 계약](PHASE10C_LINUX_PROCESS_MONITORING.md)에 따라 TGID/살아 있는 TID의 공유 메모리를 한 번만 계수하고, 정상 종료와 실행 중 관측 실패를 구분한다. 검증된 결과도 안전 조건이 미충족이면 격리하며 ReasoningSupport로 전달하지 않는다. 실제 무모델 Linux Fixture와 전체 단위 회귀를 검증하고, 실제 모델 재실행은 새 정확한 TOOL 승인 전까지 수행하지 않는다. 기존 Managed 정책과 Phase 6A BLOCKED/INCONCLUSIVE를 유지한다.

## Personal Laya automatic cleanup

[자동 종료·회수 계약](PHASE10C_PERSONAL_CLEANUP.md)에 따라 정상 완료는 신호 없이 wait로 회수하고, 실패·명시적 종료는 기존 5초 안에서 SIGTERM·유예·SIGKILL 및 자손 확인을 수행한다. 신원 미확인 Signal과 Zombie 리더만을 근거로 한 종료를 금지한다. 정리 실패는 BLOCKED·결과 격리·예약 보존이며 중복 Cleanup은 실행을 반복하지 않는다. 실제 무모델 Linux Fixture와 전체 회귀를 검증하고 Laya 재실행은 새 정확한 TOOL 승인 대상으로 유지한다. Managed 정책과 Phase 6A BLOCKED/INCONCLUSIVE는 유지한다.

## Personal Laya result acceptance finalization

[종료 전이·결과 수용 계약](PHASE10C_RESULT_ACCEPTANCE.md)에 따라 동일한 무모델 Linux Fixture에서 관측 개선과 ACK 방식의 구조를 비교한다. 선택한 관측 경로는 모든 TID의 종료 근거·신원·관측 창을 검증하고 기존 Host 예산 내에서만 종료를 기다린다. 단순 필드 누락이나 나중의 Exit 0으로 실행 중 오류를 무시하지 않는다. 수용 후에만 ReasoningSupport로 전달하고 기존 격리 결과는 재사용하지 않는다. 전체 회귀와 과거 Audit 호환성을 확인하며 실제 모델은 새 정확한 TOOL 승인 대상으로 유지한다. Managed 정책과 Phase 6A BLOCKED/INCONCLUSIVE를 유지한다.

## Phase 10D Personal conversational integration

[통합 계약](PHASE10D_PERSONAL_INTEGRATION.md)의 자연어 Draft 확인·3후보 제안·Core FIT/PASS 필터·수용된 Laya 결과·별도 CONNECT 추천·사용자 선택·Builder Preview/PACKAGE·SQLite 복원을 Mock으로 검증한다. 관측 실패와 QUARANTINED 결과는 전달하지 않는다. 중복·승인 재사용·진행 중 복원은 차단한다. OFFLINE_VERIFIED와 LIVE_INTEGRATION_VERIFIED, HARNESS_E2E_VERIFIED를 구분하며 기존 개별 Live 성공을 전체 통합 증거로 승계하지 않는다. Managed 정책과 Phase 6A BLOCKED/INCONCLUSIVE는 유지한다.


## Personal DEV_TEST 통합 Live 검증

[Phase 10D 통합 명세](PHASE10D_PERSONAL_INTEGRATION.md)에 따라 명시적 DEV_TEST 활성화와
사용자 검토 SHA·만료·테스트 경로·합성 입력·누적 SQLite 예산에 결합된 새 승인만 발급한다.
OpenAI 최대 20회/$1 로컬 추정 예산, Laya 기존 자원·시간 제한을 유지하고 사용량 UNKNOWN은
예약량을 보존한다. PRODUCTION 기본 승인 및 실제 사용자 Harness·Managed Runtime은 변경하지 않는다.
실제 INITIAL OpenAI 후보 생성·Core FIT/PASS·Laya ACCEPTED·ReasoningSupport·별도 OpenAI 추천과
테스트 PACKAGE 저장·SQLite 재시작 복원은 HARNESS_E2E_VERIFIED 범위로 검증됐다.
ADAPTATION의 실제 Benchmark 개선·Docker/Agent 실행·설치 Wheel 갱신은 미검증이다.
Phase 6A BLOCKED / INCONCLUSIVE는 유지한다.


## Phase 11 Personal measured adaptation readiness

[측정·승인 명세](PHASE11_PERSONAL_ADAPTATION.md)에 따라 기존 incubation_agent와 고정 작업을
재사용한다. PersonalBenchmarkRunner는 새 정확한 EXECUTE_AGENT 승인 전에는 실행하지 않는다.
기존 DEV_TEST의 TOOL/CONNECT/PACKAGE/SESSION_OPEN과 운영 Runtime 정책은 유지한다.
CPU/입력/평가 방법과 warmup·측정 반복을 고정하고, 실패·미측정을 제외하거나 실측으로 승격하지 않는다.
기존 BenchmarkResult·SQLite·비교 정책을 재사용하며 실제 Baseline과 새 후보의 승인·자원·동일 조건을
확인한 후에만 ADAPTATION_E2E_VERIFIED를 판단한다. 성능 개선이 없으면 OPTIMIZATION_VERIFIED가 아니다.
이전 Baseline 검토의 BLOCKED 기록은 보존한다. 이후 명시된 Phase 11 DEV_TEST Scope로
Agent 8회·Laya 1회·OpenAI 3회를 수행하고 Artifact·SQLite 복원을 검증하여
ADAPTATION_E2E_VERIFIED를 확인했다. 평균·P95 지연은 악화되었으며 최소 개선 기준에
미달하여 비교 판정 REJECTED, 채택 HOLD를 유지한다. OPTIMIZATION_VERIFIED가 아니다.
기존 운영 정책은 유지하며 누적 예산·정확한 개별 실행 승인·Ledger를 적용한다.
Phase 6A BLOCKED / INCONCLUSIVE를 유지한다.


## Phase 11-R1/R2 — 교차 측정과 병렬 CPU 준비

[ABBA·병렬 설정 명세](PHASE11_R1_R2_BENCHMARK.md)에 따라 Warm-up 1회와 각 구성
10회 이상 측정, ABBA 블록 Bootstrap 95% 구간·paired 효과·CV를 구현한다. 실패와
Timeout을 제거하지 않으며 비교 가능한 입력·환경·소스 지문과 SQLite Audit를 검증한다.
Worker 수 1/2/4는 명시적인 ProcessPool spawn 계약이며 CPU affinity와 구분한다.
기존 CPU/RAM 전용 확인 경로에서 Worker 변경을 묵시적으로 적용하지 않는다.
기존 DEV_TEST는 원래 Fixture·1코어 및 소진된 4+4회에 결합되어 있다. 새 Fixture와
확대된 실행 횟수는 별도 범위 승인 전까지 BLOCKED이며, Mock·Linux 경량 프로세스
검증을 실제 병렬 Agent 성능이나 새로운 ADAPTATION E2E 성공으로 표시하지 않는다.
운영 Runtime·Evaluator·승인 경계 및 Phase 6A BLOCKED / INCONCLUSIVE를 유지한다.


Phase 11-R1/R2의 후속 명시 승인으로 새 DevPairedPolicy와 과거 비용을 승계한
Ledger를 적용했다. 실제 44회 ABBA 측정·OpenAI 2회·Laya 1회·테스트 Artifact와
복원을 검증했으며, Worker2/4는 사전 정의한 지역 합성 작업 개선 기준을 충족했다.
초기 BLOCKED 준비 기록은 보존한다. 최종 모델 추천 이후 추가 Agent 실행은 없으며
이미 측정한 Worker4 설정에 맞는 테스트 Artifact만 저장했다. 운영 자동 채택이나
Managed/Docker 검증으로 확대하지 않는다. 상세 근거는 [명세](PHASE11_R1_R2_BENCHMARK.md)와
`artifacts/phase11-parallel-dev-test-20261020`에 기록한다. Phase6A는 유지한다.
