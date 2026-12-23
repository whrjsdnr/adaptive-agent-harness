# 개발 계획 — 로컬 기능 우선 및 단계별 실측 검증

Phase 14 [Agent 부화·시뮬레이션 적응](PHASE14_SIMULATION_INCUBATION.md)은 기존
구현을 재사용해 계약·맵·Harness·Collector·비교·복원·TUI를 먼저 연결한다.
새 유효한 승인 후 Fixture/default 통합과 고정 입력 실측을 수행하며, 사용자
입력·최종 자원·기능 동등성 없이 실제 사용자 성공이나 적응 효과를 주장하지 않는다.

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

Phase 8B는 [단계별 통합·인수 기록](PHASE8B_INTEGRATION.md)을 따른다. 계약/지문 → 정적 onboarding/패키징 → Host/SQLite 실행 intent/종료 → 기존 후보 실행/비교 → 보고/CLI → 오프라인 회귀 → 새 승인 후 Docker Baseline → 새 실측에 근거한 후보 검토 순서다. 실제 후보 승인·SOC 설치·서버 인수는 미완료로 남기며 기존 기록을 재사용하지 않는다. 중단 시 artifacts/phase8b-integration-20261016/progress.json에서 재개한다.

Phase 7J는 기존 Host FIFO·Collector·SQLite를 재사용해 단일 Host의 Harness Registry·중앙 Python 조회·Harness별 위험/신선도 집계를 추가했다. [중앙 관리 명세](PHASE7J_CENTRAL_MANAGEMENT.md)의 Mock/공유 예약·종료 미확인 보존 경계를 따른다. 실제 서버·SOC·분산 통신 검증이 아니며 Phase 6A 설치 BLOCKED/전체 INCONCLUSIVE를 유지한다.

Phase 7I는 기존 Host/FIFO·보고·MockWorkflow에 선택적 SQLite 저장·재시작 복원·명시적 전달 조정을 추가했다. [영속 상태·복원 명세](PHASE7I_PERSISTENT_RECOVERY.md)의 단일 소유자/Mock 범위를 따른다. 활성 Run은 UNKNOWN과 예약을 보존하고 자동 재실행하지 않는다. Audit 체인 검사는 로컬 저장 무결성에 한하며 실제 SOC Audit 인증을 의미하지 않는다. Phase 6A 설치 BLOCKED/전체 INCONCLUSIVE를 유지한다.

Phase 7H는 기존 IncubationEngine·가설/후보 계획·비교 정책을 명시적 SIMULATED 경로로 재사용하고, 선택 결과를 Phase 7G Porting/FIFO/보안 보고까지 연결했다. [Phase 7H 명세](PHASE7H_MOCK_OPTIMIZATION.md)의 예산·원본 보호·새 요청 검토를 따른다. MOCK_ACCEPTED는 실제 ACCEPTED/실행 승인이 아니며 Phase 6A 설치 BLOCKED/전체 INCONCLUSIVE를 유지한다.

Phase 7G는 기존 분석·Hardware/Porting 계획·FIFO·Mock SOC·중앙 주기 수신을 하나의 호출자 구동 Mock 워크플로로 연결했다. [Phase 7G 명세](PHASE7G_MOCK_E2E.md)의 단계별 지문·고정 Fixture·가상 Clock·실패/정리 경계를 따른다. Mock 완료도 실제 실행 승인이나 VERIFIED가 아니며 Phase 6A 설치 BLOCKED/전체 INCONCLUSIVE를 유지한다.

Phase 7F는 기존 SOC 보고 검증을 재사용해 가상 Clock 기반 주기 수집·로컬 Envelope/Ack/Nack·중복/누락·제한된 재전송·메모리 Audit와 Host 조회를 연결했다. [Phase 7F 명세](PHASE7F_CENTRAL_REPORTING.md)의 Mock/단일 프로세스 범위다. 보고 실패·STALE·불명 전달은 Agent 실행이나 자원 반환을 유발하지 않으며 실제 인증 통신·영속 보관은 미검증이다. Phase 6A 설치 BLOCKED/전체 INCONCLUSIVE를 유지한다.

Phase 7E는 SOC Runtime Adapter Port·SecurityReport 계약·제한된 메모리 수신함과 Host FIFO 조회 연결을 구현했다. Mock/SIMULATED와 실제 관측을 구분하며 보고서가 실행 승인·보안 판정·자원 반환을 수행하지 않는다. [Phase 7E 명세](PHASE7E_SOC_REPORTS.md)의 읽기 전용/Mock 범위를 따른다. 실제 SOC 연결은 미검증이며 Phase 6A 설치 BLOCKED/전체 INCONCLUSIVE를 유지한다.

## 현재 실행 계획: 로컬 기능 우선

이하 이전 Phase 7 계획은 [로컬 개발 전략](LOCAL_FEATURE_FIRST.md)의 당시 10개 우선순위 기록이다. 당시 WSL2/RAM 약 8GB에서 추가 비용 없이 기존 기능과 빠른 단위·계약·Mock 통합을 개발한다. 기존 SOC 설치 BLOCKED와 Phase 6A INCONCLUSIVE를 유지하며 설치 차단 해소를 모든 기능 개발의 선행 조건으로 삼지 않는다.

| 순서 | 로컬 구현 작업 | 종료 조건 |
| --- | --- | --- |
| 1 | Agent 분석·요구사항 추출 고도화 | 미실행 정적 분석, 데이터·Tool·서비스 요구와 근거/UNKNOWN 추적, 원본 보존 |
| 2 | Hardware-aware Harness 생성 | Host/Target·Python ABI·OS/CPU/GPU 제약 보존, 누락 정보 보류, 실행 권한 없는 재현 가능한 명세 |
| 3~4 | Agent별 실험 적응·최적화와 후보 평가/선택 | 기존 엔진 재사용, 유형별 처방 없음, exact Patch/승인/예산·비교 가능성·품질 gate를 Mock으로 회귀; 실측 없이 실제 채택/성능 개선 선언 금지 |
| 5~6 | 데이터·도구·서비스 분석과 Porting 연결/배포 명세 | 확인/사용자 보완 항목 분리, 승인된 경로·secret 참조만 사용, 외부 연결/자동 배포 없이 검증 가능한 계획 |
| 7 | Host Manager 최소 스케줄링 | 기존 Manager를 확장해 단일 호스트 FIFO·기본 동시성 1·예약/반환·조회/취소, UNKNOWN 종료는 예약 유지; fake handle 경합/실패 테스트 |
| 8 | SOC Adapter | 고정 원본·모델·입력·정책/equivalence 계약 연결, Mock/실제 경로 구분, 실행 승인 없는 분석·계획 지원 |
| 9 | 주기적 SecurityReport 계약·중앙 수신 | 별도 보안 Agent와 버전/식별/시각/출처/무결성/오류 계약 합의, 로컬 주입 어댑터로 수신·중복·stale·변조·서비스 부재 검증; 자체 보안 판정 엔진 없음 |
| 10 | Mock 전체 부화장 흐름 | 등록→분석→Harness/Porting 계획→가상 기준/후보→평가/선택→이력 복원·보고, 실패/승인 부재/예산/UNKNOWN 포함. SIMULATED 증거만 생성 |

각 작업은 기존 모듈/계약에 필요한 만큼 확장한다. 구현부터 늘리기 전에 현재 코드와 테스트를 확인하고 중복 생성하지 않는다. Phase 7A에서 1번·5번의 초기 요구사항/근거/UNKNOWN 연결과 공통 소비자 gate를 구현했다([명세](PHASE7A_REQUIREMENTS.md)). Phase 7B에서 2번의 근거 기반 Hardware 후보·적응 검토와 5~6번 연결 조건 계획을 구현했다([명세](PHASE7B_HARDWARE_PLANNING.md)). Phase 7C에서 명시 binding·연결 계약/검증 결과의 Mock 통합을 구현했다([명세](PHASE7C_CONNECTIONS.md)). Phase 7D에서 최소 Host FIFO·자원 예약/취소를 구현했다([명세](PHASE7D_HOST_FIFO.md)). Phase 7E에서 SOC Mock Adapter·보안 보고 계약과 메모리 수신/Host 조회를 구현했다([명세](PHASE7E_SOC_REPORTS.md)). Phase 7F에서 주기 수집·In-memory Transport·중앙 메모리 수신/Audit를 구현했다([명세](PHASE7F_CENTRAL_REPORTING.md)). Phase 7G에서 전체 Mock 흐름 연결을 구현했다([명세](PHASE7G_MOCK_E2E.md)). Phase 7H에서 기존 적응 엔진의 SIMULATED 후보 생성/평가/선택을 전체 Mock 흐름에 연결했다([명세](PHASE7H_MOCK_OPTIMIZATION.md)). 실제 후보 인수와 기록 복원·영속 경계는 후속이다. 실제 연결·실행·성능은 별도 검증이다. 나머지는 이 순서를 기준으로 범위를 나눠 진행한다. 이번 전략 정리 자체는 위 기능의 신규 구현 완료를 의미하지 않는다.

기본 검증은 변경 모듈 단위·Pydantic 계약·Mock 통합, 승인/무결성/권한 회귀, Ruff lint/format, diff 검사다. 전체 대규모 회귀는 DEFERRED_SERVER_VALIDATION이며 로컬은 변경 경계 중심으로 검증한다. 소형 Docker Fixture는 필요할 때만 명시적으로 선택한다. 대규모 설치·ML 추론·장시간 부하는 기본 루프에 포함하지 않는다.

서버 통합은 SOC 39개 설치→고정 Python 3.12.14 import/모델/추론/Runtime→Native/Container 기능·정책 동등성→Baseline/후보 실측 순서의 기존 gate를 유지한다. 여기에 다중 Harness 동시성·실제 CPU/RAM·장시간 안정성·서버 예약/회수·하드웨어별 성능 비교를 별도로 인수한다. 서버/권한/의존성·데이터·실행 예산이 없으면 BLOCKED 또는 NOT_TESTED이며 Mock으로 완료하지 않는다.

## 아래 10영업일 계획의 해석

아래는 전체 MVP의 기존 단계·의존성 참고 계획이다. 현재 일정 약속이나 매 로컬 변경의 필수 실행 목록이 아니다. D3/D5/D7/D10의 실제 Docker·Agent 실측은 해당 기능의 **실제 실행 인수** 단계에서 적용한다. 로컬 기능 개발 완료와 전체 MVP/실제 SOC 인수는 [완료 기준](ACCEPTANCE_CRITERIA.md)의 서로 다른 gate다. 과거 실측과 승인 기록은 변경하지 않는다.

## 계획의 기준

이 계획은 전체 MVP 구현 계획이다. D1~D3 계약·분석·Harness 패키징, Phase 4 실행/저장, Phase 5A~5B 로컬 데이터·반복 통계·비교·병목 가설·계획 계약을 구현했다. Simulator는 계약·선택적 Adapter·Mock까지다. Phase 5C~5D는 exact 승인된 제한 후보 실행·평가·반복과 Porting Manager를 구현했다. 실제 사용자 Agent 인수·운영 배포·Agent 코드 변경은 후속 작업이다. D1~D10은 착수 후 영업일이며 실제 일정은 별도 확정한다.

단일 개발 흐름, 단일 Docker 호스트, 기존 Agent 1개, 벤치마크 1종, 목표 프로파일 1개로 검증하는 최소 MVP를 기준으로 한다. 먼저 수직 실행 경로를 만들고, 실측이 확보된 뒤 최적화와 이식 패키지로 확장한다. 성능 개선 자체는 보장할 수 없으며 개선 없음·판정 보류도 근거를 갖춘 유효 결과다.

## 착수 전 선행 조건

- 사용자가 제공하는 기존 Agent 경로·실행 명령·입출력·의존성·기능 테스트를 확보한다. 새 Agent를 만들어 대신하지 않는다.
- 벤치마크 데이터·평가 버전·품질 기준·목표 지표·반복·예산을 확정한다.
- 실제 Docker 호스트, CPU·메모리·가속기 및 실행 권한을 확인한다. 현재 WSL2 호스트에서는 docker 그룹 적용 후 Engine 접근과 reference fixture 실행을 확인했다. 다른 호스트의 권한·환경은 별도로 검증한다.
- Python 3.12 프로젝트 가상환경에서 의존성을 해결하고 잠금 파일·빌드 가능 여부를 검증한다. 다른 프로젝트의 가상환경을 변경하지 않는다.
- 목표 하드웨어 프로파일과 실행 호스트 프로파일을 별도로 확보한다. 목표 장비가 없으면 해당 장비의 성능 검증을 범위에서 제외하고 미검증으로 기록한다.
- 보안 하부 Agent 팀과 계약 버전·응답 형태·timeout을 합의한다. 서비스가 없으면 계약 테스트까지만 가능하다. 실제 실행을 위한 보안 게이트 또는 명시적인 제한적 로컬 시험 모드를 정한다.
- Agent 코드 변경 승인 주체·기록 방식·승인 범위를 정한다. 승인이 없으면 차단 경로만 검증하고 실제 코드 변경은 하지 않는다.

선행 조건이 늦어지면 독립적인 계약·정적 분석 작업을 진행하되, 실측 단계는 차단으로 기록하고 일정 재산정 사유를 남긴다. 모의 실행으로 일정상 완료를 채우지 않는다.

## 일별 작업과 종료 기준

| 영업일 | 구현 작업 | 결과물 | 그날 실행할 검증과 종료 기준 |
| --- | --- | --- | --- |
| D1 | 프로젝트 환경·잠금·패키지 빌드 검증, 핵심 Pydantic 계약·오류·ID·경로 규칙 | 검증된 환경, 입력·결과 모델, 계약 테스트 | Python 3.12 설치·import·빌드, 잘못된 필드·음수 자원·경로 탈출 거절; 환경 제약 기록 |
| D2 | 기존 Agent manifest 등록·정적 분석, 목표와 실제 호스트 프로파일 구분 | AgentProfile·TargetProfile·HostProfile·초기 호환성 보고서 | 누락 정보 unknown 처리, 분석 중 원본 해시 보존·Agent 미실행; 다른 아키텍처·가속기 사례 판정 |
| D3 | 코드 변경 없는 기준 Harness 파일 생성·저장 | Dockerfile·spec·산출물 해시와 안전한 컨텍스트 | 생성 파일 검토, 명령 인자·마운트·비밀 제외 검증; Docker 가능 호스트에서 최초 이미지 빌드 |
| D4 | Docker 실행 어댑터·사전 점검·제한·로그·정리 | 기존 Agent 실제 실행 기록 | 정상 실행, nonzero·timeout·OOM·취소; 잔여 프로세스·컨테이너 정리, 원본 보존; Docker 미제공이면 실측 차단 |
| D5 | 벤치마크 반복·원시 지표·집계·비교 가능성 | 실측 기준선과 고정 BenchmarkPlan | 워밍업 제외, 최소 3회 실측·기능 및 품질 평가, 단위·null·호스트 추적; 처음부터 끝까지 실행 경로 확보 |
| D6 | 측정·실패 기반 Harness 후보 생성, 소규모 변경·중복·예산 처리 | 근거 실행을 가진 후보와 변경 이력 | 관측이 바뀌면 같은 유형에서도 후보가 달라지는 사례, 근거 없는 후보 거절, 중복·예산 종료 검증 |
| D7 | 후보 재실행·비교·채택/기각/보류, orchestration 반복 | 제한된 적응형 탐색과 결과 보고서 | 기존 Agent로 실제 후보 비교; 품질 저하·측정 간섭·변동·개선 없음·실패 후보 처리; 기준 구성이 보존됨 |
| D8 | 최소 Scheduler와 보안 하부 Agent 계약 어댑터 | FIFO·자원 예약·취소, 버전 있는 외부 계약 | 동시성 한도·예약 반환·독점 벤치마크·취소 경쟁; allow/deny/needs_review/unavailable·timeout·변경 후 재검토 계약 테스트 |
| D9 | Hardware Porting Lite 패키지, 승인·패치 사본·테스트·롤백 경로 | 호환성 보고·체크섬 패키지, 변경 통제 증거 | FIT/ADAPT_REQUIRED/UNSUPPORTED/UNKNOWN 호환성 표기·비밀 제외·파일 해시; 미승인·stale 거절, 승인된 시험 패치 전후·원복 테스트 |
| D10 | 전체 인수 시나리오·회귀·문서·완료 판정 | 요구사항별 증거 목록·검증된 범위·미검증 보고 | Ruff·pytest·Docker 실제 인수 실행, 원본 해시·예산·로그·패키지 확인; 증거 없는 항목은 완료에서 제외 |

D9의 승인된 패치 시험은 승인자가 검토한 기존 Agent 작업 사본에서만 수행한다. 실제 승인이 없으면 미승인·오래된 승인 차단 테스트만 통과할 수 있고, 적용·롤백의 실제 Agent 검증은 미완료로 남긴다. 외부 보안 서비스가 없으면 어댑터 계약 테스트 결과와 실제 연동 결과를 구분한다.

## 주요 점검 시점

- D3: 환경·입력·Harness 생성의 재현성 점검. Docker 빌드가 불가능하면 후속 실측 일정 조정.
- D5: 기존 Agent 기준선의 실제 실행 증거 점검. 성공 기준선이 없으면 성능 개선 판정 금지.
- D7: 근거 생성 → 실행 → 비교의 반복이 연결되는지 점검. 채택 후보가 없어도 유효한 기각·보류 보고서를 확인.
- D10: [완료 기준](ACCEPTANCE_CRITERIA.md)의 요구사항별 검증 결과로 인수 범위를 결정.

## 의도적으로 확장하지 않는 기능

새 Agent 생성, Agent 유형별 고정 최적화 처방, 분산 Scheduler·자동 스케일링, 보안 판정 엔진, 하드웨어 에뮬레이션, VM, 이미지 교차 실행, 실제 드론 배포, 웹 UI는 이 계획에 포함하지 않는다.

## 매일 남길 기록

변경 파일·요구사항 ID·설계 결정, 실제 실행 명령·도구 버전·결과·exit code, 실측 실행 ID와 산출물 해시, 실패·skip·미실행·차단 사유, 다음 단계의 선행 조건을 기록한다. 계획에 적힌 작업을 완료 상태로 자동 전환하지 않는다.

## Phase 4 이후 진행 조건

Docker socket 접근을 복구하고 실제 통합 테스트 8개, CPU 2코어/RAM 1GiB 제한, 정상 3회 측정과 오류·timeout·OOM의 실제 JSON을 확보했다. 다음은 별도 승인된 기존 사용자 Agent 1개를 같은 API로 검증하는 작업이다. fixture만으로 사용자 Agent 인수를 대체하지 않는다. 현재 취소 API·crash 복구와 실측 워밍업 검증은 수행하지 않았으며 전체 MVP 실행 인수와 구분한다.

Phase 5A~5B에서 데이터 계약·로컬 파이프라인·Replay·Harness 연결과 warmup 제외 통계·비교 가능성·변동·품질 gate·병목 가설·계획을 구현했다. Phase 5C~5D는 별도 승인된 사용자 Agent/evaluator와 충분한 실측으로 시작하며, 정확한 diff·승인·budget·rollback 검증 뒤 후보 실행·비교·채택/거절/보류를 연결한다. Phase 5C~5D 구현은 정확한 외부 승인 이후에만 후보 실행·측정 기반 재계획을 진행한다. 운영 배포·source patch는 자동 진행하지 않는다. [후보 실행 안내](PHASE5_INCUBATION.md)를 따른다. Simulator backend는 Porting Manager 책임으로 별도 요구사항/Capability·연결·timeout/error 검증을 확보한 뒤 구현한다. [Phase 5 안내](PHASE5_FOUNDATION.md)를 따른다.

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

## Phase 10C-R10-R1 — Personal initialization time budget

[초기화 시간 예산 V2](PHASE10C_R10_R1_TIME_BUDGET.md)는 명시적인 초기화 전용 계약에 사전검사30초, staging30초, 초기화60초, Host90초, 전체165초를 결합한다. 기존20/30초·추론10초·Managed 정책은 유지한다. 60초의 실제 충분성은 UNKNOWN이며 새 SHA 검토와 TOOL 승인 전에는 모델을 실행하지 않는다. R10 Watchdog 수정과 Phase 6A BLOCKED/INCONCLUSIVE를 유지한다.

## Autonomous Personal Laya Choice integration

[로컬 3후보 Scoring 경로](PHASE10C_AUTONOMOUS_LAYA_SCORING.md)는 자식 실행기 검증5초와 모델 검증20초를 분리하고, 파일 신원에 결합된 3GiB/초기화60초/추론10초 요청을 기존 Core·Worker·SQLite·ReasoningSupport에 연결한다. 실제 모델 로딩·Choice1회는 새 정확한 TOOL 승인 후에만 수행한다. Mock과 실제 결과를 구분하며 자동 채택·외부 API·Managed 정책 변경은 허용하지 않는다.

## Personal Laya Linux process lifecycle

[Linux 관측·결과 보존 계약](PHASE10C_LINUX_PROCESS_MONITORING.md)에 따라 TGID/살아 있는 TID의 공유 메모리를 한 번만 계수하고, 정상 종료와 실행 중 관측 실패를 구분한다. 검증된 결과도 안전 조건이 미충족이면 격리하며 ReasoningSupport로 전달하지 않는다. 실제 무모델 Linux Fixture와 전체 단위 회귀를 검증하고, 실제 모델 재실행은 새 정확한 TOOL 승인 전까지 수행하지 않는다. 기존 Managed 정책과 Phase 6A BLOCKED/INCONCLUSIVE를 유지한다.

## Personal Laya automatic cleanup

[자동 종료·회수 계약](PHASE10C_PERSONAL_CLEANUP.md)에 따라 정상 완료는 신호 없이 wait로 회수하고, 실패·명시적 종료는 기존 5초 안에서 SIGTERM·유예·SIGKILL 및 자손 확인을 수행한다. 신원 미확인 Signal과 Zombie 리더만을 근거로 한 종료를 금지한다. 정리 실패는 BLOCKED·결과 격리·예약 보존이며 중복 Cleanup은 실행을 반복하지 않는다. 실제 무모델 Linux Fixture와 전체 회귀를 검증하고 Laya 재실행은 새 정확한 TOOL 승인 대상으로 유지한다. Managed 정책과 Phase 6A BLOCKED/INCONCLUSIVE는 유지한다.

## Personal Laya result acceptance finalization

[종료 전이·결과 수용 계약](PHASE10C_RESULT_ACCEPTANCE.md)에 따라 동일한 무모델 Linux Fixture에서 관측 개선과 ACK 방식의 구조를 비교한다. 선택한 관측 경로는 모든 TID의 종료 근거·신원·관측 창을 검증하고 기존 Host 예산 내에서만 종료를 기다린다. 단순 필드 누락이나 나중의 Exit 0으로 실행 중 오류를 무시하지 않는다. 수용 후에만 ReasoningSupport로 전달하고 기존 격리 결과는 재사용하지 않는다. 전체 회귀와 과거 Audit 호환성을 확인하며 실제 모델은 새 정확한 TOOL 승인 대상으로 유지한다. Managed 정책과 Phase 6A BLOCKED/INCONCLUSIVE를 유지한다.

## Phase 10D Personal conversational integration

[통합 계약](PHASE10D_PERSONAL_INTEGRATION.md)에 따라 기존 Responses·3후보 Core 필터·Personal Choice Worker·ReasoningSupport·Preparation·Builder·SQLite를 연결한다. INITIAL과 실측 Baseline에 결합된 ADAPTATION은 같은 흐름을 사용한다. 실제 실행 전 CONNECT, TOOL, 사용자 후보 확인, PACKAGE를 각각 검토하며 동적 결과에 의존하는 승인은 이후 정확한 해시로 확정한다. 전체 Mock E2E는 OFFLINE_VERIFIED 범위이며 통합 Live·Artifact 인수는 새 승인 후 별도 판정한다. Phase 6A BLOCKED/INCONCLUSIVE를 유지한다.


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
