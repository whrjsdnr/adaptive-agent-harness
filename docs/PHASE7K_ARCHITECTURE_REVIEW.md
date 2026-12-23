# Phase 7K — 아키텍처·보안 경계·코드 품질 검토

2026-10-16. Phase 7A~7J의 정적 분석·고정 Mock·로컬 SQLite 범위를 검토했다.
실제 SOC 설치/추론·Docker·외부 네트워크·Credential 발급·서버 실행은 수행하지 않는다.
Phase 6A는 **설치 BLOCKED / 전체 INCONCLUSIVE**다. 이 보고서는 보안 인증이나
실제 Agent/서버의 인수 판정이 아니다. 새 기능·스케줄러·보안 판정 엔진은 추가하지 않았다.

## 기준과 보존

- HEAD 및 로컬에 저장된 origin/main: `ee2af0376fea257efcde3e99c5fb2c854d737424`.
  네트워크 금지에 따라 fetch하지 않았으므로 현재 원격 서버의 HEAD는 확인하지 않았다.
- 작업 전 소스/테스트/문서/설정 199개와 Git 상태·index를 별도 사본/해시로 보존했다.
  기존 Phase 6A~7J 미커밋 변경을 기준으로 필요한 부분만 수정했다. Stage/Commit/Push하지 않는다.
- AGENTS, PROJECT_SPEC, ARCHITECTURE, LOCAL_FEATURE_FIRST, ACCEPTANCE_CRITERIA 및
  Phase 7A~7J 문서와 관련 계약/구현/테스트를 검토했다. 과거 단계별 수치·실패 기록은 보존한다.
- 증거 디렉터리: `artifacts/phase7k-architecture-security-review-20261016/`.
  before.json/사본, 재현 실패 로그, pytest XML/시간, import-review.json, 최종 변경 목록을 기록한다.
  SOC/ML 저장소와 원본 Wheel/모델을 수정하거나 새로운 실행에 사용하지 않는다.

## 책임과 의존 방향

| 영역 | 현재 책임·연결 | 검토 결과 |
| --- | --- | --- |
| Agent Analyzer | 기존 metadata/AST와 bounded 파일 읽기 → source-bound 요구/Evidence | Agent import/실행·환경변수 값 조회 없음; 구문과 런타임 필수 여부 분리 |
| Compatibility / Harness Generator | 프로파일/근거 비교·정적 후보·명세 | UNKNOWN 보존, 정적 계획으로 장치/네트워크/Tool 권한 부여 없음 |
| Adaptation / Candidate Planner | 기존 실측 경로와 별도 SIMULATED 후보 생성·비교·선택 | Mock 후보는 UNVALIDATED, 실제 비교 결정은 INCONCLUSIVE; 별도 실행 검토 필요 |
| Porting Manager | 기존 연결·데이터·환경/패키징 경계에 위임 | 새 Connector 엔진 없음; 불투명 참조와 명시 binding만 계획 |
| Host Manager / FIFO | 단일 잠금의 FIFO/공유 CPU·RAM 예약·확정 종료 | 보고 상태와 예약을 분리; 실제 quota/인증/종료 관찰자는 주입 경계 |
| SOC Adapter / Collector | READ-only 결과 참조·Schema/Binding/Sequence·주기 수신 | upstream 정책을 덮어쓰지 않고 응답 권한 없음; 현재 provider는 Mock |
| SQLite / Recovery / Registry | 기존 엔진의 checkpoint·원장·복원·중앙 조회 | 자동 실행 없음; 활성 Run UNKNOWN/예약 유지, Pending 수동 조정 |

91개 Python 모듈의 AST import를 검사했다. 함수 내부/TYPE_CHECKING을 제외한 **즉시
import 그래프에는 순환이 발견되지 않았다**. 이를 동적 import 전체의 무순환 증명으로
확대하지 않는다. 전체 import 그래프에는 계약 validator의 지연 import,
IncubationEngine↔MockWorkflow, dependency resolver↔distribution/policy의 연결이 있다.
현재 import 실패는 재현되지 않지만 결합도와 초기화 순서 의존은 기술 부채다.

특히 `storage/reporting.py`가 `orchestration/security_reports.py`의 Receiver를 import한다.
저장 계층이 상위 orchestration 구현을 아는 의존 역전이다. 실제 순환은 아니며 기존 수신
검증을 재사용하고 있다. 이번에 Receiver를 복제하거나 공개 API/모듈을 대규모 이동하지 않는다.
후속에는 공통 수신 Port/검증 구현의 위치를 정리하고 기존 import를 호환 재노출해야 한다.

## 발견 사항·심각도·조치

심각도는 이번 로컬 기능 범위의 영향이다. 배포 전 필수 준비 항목은 구현 결함과 구분한다.

| ID | 심각도 / 상태 | 재현·영향·조치 |
| --- | --- | --- |
| K-01 | 중간 / 수정 | DROP_ACK 또는 DROP_BEFORE 후 재시도 직전 REQUESTED Audit 실패 → 기존 `_fail(... uncertain=False)`가 Pending을 삭제하고 FAILED로 전환. 이미 수신됐을 수 있는 기록의 수동 조정이 불가능해짐. 기존 outbox가 있으면 DELIVERY_UNKNOWN과 원래 digest/Sequence를 보존하며 자동 요청 중지. 신규 4개 단위+2개 재시작 회귀 |
| K-02 | 중간 / 수정 | Mock 평가에서 서로 다른 Run의 max CPU seconds와 max wall seconds를 비교해 개별 Run 예산 초과 누락. 4-core 후보의 (wall=1s, CPU=4.01s)를 다른 Run의 1.02s로 가리면 MOCK_ACCEPTED. 같은 Run의 CPU/wall 쌍으로 검사해 거절/Baseline 유지. 신규 E2E 회귀 1개 |
| K-03 | 중간 / 기술 부채 | Storage→Orchestration import와 private 필드에 의존하는 state_codec. 필드 변경 시 복원 누락 위험; 직렬화 어댑터가 한 곳에 모인 장점은 유지. 향후 호환 checkpoint Port를 작은 단위로 추출 |
| K-04 | 중간 / 기술 부채 | SQLite 조회/commit마다 전체 snapshot Pydantic 검증·Audit/commit 체인 재검사. 한도 내에서도 이력 증가에 따른 지연/메모리 비용. 이번에는 검증을 생략하거나 cache로 우회하지 않음; 후속 부하 측정 후 bounded 인덱스/검증 checkpoint 설계 |
| K-05 | 낮음 / 문서 수정 | 전체 MVP의 GPU 슬롯·무조건 예약 반환·영속 저장 후속 표기가 현재 CPU/RAM FIFO/SQLite Mock과 혼동될 수 있음. 현재 구현과 제안/과거 이력을 구분하고 종료 확인 조건을 명시 |

K-01은 새 테스트 4개가 수정 전 모두 실패했고 수정 후 통과했다. K-02도 수정 전
MOCK_ACCEPTED를 재현하고 수정 후 MOCK_REJECTED를 확인한다. 기존 실패를 신규 결과로
덮어쓰지 않는다. 실제 실행 권한 상승이나 실제 SOC 영향이 검증됐다는 의미는 아니다.

## 보안·상태 일관성 점검

| 경계 | 코드·Mock/로컬 회귀에서 확인한 범위 | 실제 미검증 경계 |
| --- | --- | --- |
| STATIC / SIMULATED / MEASURED | 정적 보고서 execution_verified=false; Mock 실제 실행 권한 false; 기본 비교 실측 gate 유지 | 실제 Agent 평가/모델 동등성 |
| 승인·Credential·Tool | 정확한 요청/계획/파일 hash 재검증, 미승인 연결/예외·권한 Patch 차단 | 로컬 Python 호출자 신뢰를 대체하는 운영자 인증·서명·실제 Credential 연동 |
| UNKNOWN | 미확인 자원/연결/실행·Restricted Response를 정상/READY로 승격하지 않음 | 실제 SOC 종료/Health 관찰자 |
| FIFO·예약·상태 | 선두 대기·취소/실패·중복 반환·재시작 UNKNOWN/예약 유지, 확정 종료 후 반환 | 별도 Manager/DB 간 전역 예약·실제 quota·고아 프로세스 정리 |
| Registry·Collector | Harness/Agent/Host/Run 바인딩, 과거 보고와 현재 위험 분리 | 실제 Source 인증 및 네트워크 transport |
| Sequence·Ack/Nack | 원장 대조, 중복·변조·오래된 보고 거절, ACK 유실/재시작 수동 조정 | 실제 통신 exactly-once 또는 악성 원격 송신자 |
| 트랜잭션·Audit | SQL rollback·barrier 실패·손상/버전 불일치·체인 변조 거절 | SIGKILL/전원 장애/ENOSPC 실측, DB 전체 되돌리기·동일 UID의 전체 체인 재작성 |
| 파일 경로 | SQLite private 0700/0600·O_NOFOLLOW·inode·link count·sidecar, 요구분석/패키징 경로 회귀 | 동일 UID 공격의 모든 TOCTOU 제거, Windows Junction/네트워크 FS |

SQLite 체인은 **로컬 무결성 검사**이고 외부 인증 anchor가 없다. SOC Audit의
NOT_VERIFIED와 Mock의 SIMULATED는 유지한다. Python private 속성/Facade guard는 신뢰된
프로세스 내부 API 규칙이며 같은 인터프리터의 악성 코드를 격리하는 Sandbox가 아니다.
실제 서버에 이 Mock Facade나 종료 선언을 그대로 인증/생존 증거로 사용하면 안 된다.

## 코드 품질과 유지보수

- Pydantic frozen/extra-forbid/UTC·JSON 재검증 및 기존 optional 필드 생략 방식을 유지했다.
  이번 변경에는 공개 API·JSON·SQLite DDL/버전·승인 예외 변경이 없다.
- 새 Validator/스케줄러/비교 엔진 없이 기존 `_fail`과 `ExperimentEvaluator`만 보완했다.
  관측값 누락은 UNKNOWN이며 임의 0을 생성하지 않는다. Warmup 제외 정책도 유지한다.
- 큰 모듈: dependencies 1,290행, incubation 1,047행, environments 653행,
  reporting 약 624행. 줄 수는 결함 증명이 아니지만 Mock/실측 조정과 I/O 경계가 한 파일에
  모여 있다. 후속 분리는 공개 API 호환 재노출·기존 회귀를 전제로 한다.
- SQLite capture/restore의 bounded dict/list/JSON 복사는 rollback과 검증에 필요하다.
  이번에는 근거 없이 제거하지 않았다. 조회 때마다 반복되는 full validation 비용은 별도 부채다.
- 공개 메서드의 반환형과 내부 helper 일부가 미지정이다. Ruff는 타입 검사기가 아니므로
  정적 타입 검사 완료를 주장하지 않는다. 새 패키지는 설치하지 않았다.
- 일부 unit 테스트가 integration Fixture helper를 import한다. 중복 Fixture는 줄지만 테스트
  계층 결합이 있다. 후속 shared helper 이동 시 테스트 수집/legacy import 회귀가 필요하다.
- 여러 문서 상단의 Phase 요약 반복과 과거/현재 상태 혼재는 유지보수 비용이다.
  기존 감사 이력을 삭제하지 않고 최신 요약과 연결된 단계별 기록을 구분한다.

이번 작업의 변경 파일은 다음 10개다. 기존 변경과 구분한 diff/hash는 증거 디렉터리에 보존한다.

- `src/adaptive_agent_harness/orchestration/reporting.py`
- `src/adaptive_agent_harness/optimizer/evaluator.py`
- `tests/unit/test_central_reporting.py`
- `tests/integration/test_persistent_recovery.py`
- `tests/integration/test_mock_optimization.py`
- `docs/PHASE7K_ARCHITECTURE_REVIEW.md` (추가)
- `docs/ARCHITECTURE.md`
- `docs/LOCAL_FEATURE_FIRST.md`
- `docs/ACCEPTANCE_CRITERIA.md`
- `docs/PROJECT_SPEC.md`

## 로컬 테스트 실행 전략

기본 pytest의 autouse 경계는 subprocess/network 연결을 차단하고 실행형 Docker 그룹은
별도 옵션이 없으면 skip한다. 이번에는 실행 옵션을 사용하지 않는다.

```bash
# 변경 모듈을 우선 선택하되 다음 보안·자원·보고 단위 그룹을 함께 확인한다.
.venv/bin/python -m pytest -q tests/unit/test_requirement_evidence.py tests/unit/test_hardware_planning.py tests/unit/test_porting_connections.py tests/unit/test_host_fifo.py tests/unit/test_soc_security_reports.py tests/unit/test_central_reporting.py tests/unit/test_harness_state_store.py tests/unit/test_management_contracts.py

# 최적화 또는 영속/Host/보고 계약을 바꾸면 해당 Mock 통합을 생략하지 않는다.
.venv/bin/python -m pytest -q tests/integration/test_mock_workflow.py tests/integration/test_mock_optimization.py tests/integration/test_persistent_recovery.py tests/integration/test_central_management.py --durations=15

# 공개 계약·보안·공통 저장 변경의 최종 오프라인 회귀
.venv/bin/python -m pytest --durations=25
.venv/bin/ruff check .
.venv/bin/ruff format --check .
git diff --check
```

변경 전 전체는 **1194 passed / 34 skipped / 189.63초**다. XML의 testcase 시간 합계는
unit 1,034개 약 29.30초, Mock 통합은 workflow 48개 23.26초, optimization 46개 34.79초,
recovery 35개 55.23초, central management 31개 45.82초였다. 합계는 pytest 전체 wall time과
같지 않으며 호스트 부하/캐시에 따라 달라진다. 단일 느린 테스트는 central restart 6.28초,
대용량 streaming 5.61초다. 시간을 줄이려고 보안·무결성·대용량 버퍼·재시작 테스트를 삭제하지 않는다.

선택적 실행 그룹은 docker(16), build_sandbox(12), installation_fixture(5), observer_fixture(1)다.
`--run-docker`, `--run-build-sandbox`, `--run-installation-fixture`, `--run-observer-fixture`는
각각 해당 이미지/도구/입력/명령/예산의 **새 실행 승인이 있을 때만** 사용한다. 문서의 옵션은
실행 승인이 아니다. 서버 SOC/성능/실제 모델 인수는 이 Fixture 그룹 통과와도 별개다.

## 최종 검증 결과

최종 검증은 다음과 같다. 중간 재현 실패와 형식 검사 실패도 원래 로그로 보존했다.

| 검사 | 결과 |
| --- | --- |
| 변경 전 전체 오프라인 pytest | 1194 passed / 34 skipped / 0 failed, 189.63초 |
| 수정 후 중앙 보고 단위 | 67 passed, 신규 재현/회귀 4개 포함 |
| 수정 후 신규 SQLite 재시작 경계 | 2 passed |
| 수정 후 Mock 최적화 통합 | 47 passed, 신규 Run별 CPU 예산 회귀 1개 포함 |
| 최종 전체 오프라인 pytest | **1201 passed / 34 skipped / 0 failed, 195.56초** |
| Ruff check / format --check | PASS / PASS (174개 Python 파일) |
| git diff --check / 작업 파일별 whitespace | PASS / 10개 파일 PASS |
| 관련 문서 상대 링크 | 84개, 누락 0 |

최종 XML/로그는 `final-offline.xml`, `final-offline.log`다. 변경 전 대비 신규 회귀는 7개다.
이전 파일 190개는 바이트 동일, 9개 최소 수정과 문서 1개 추가이며 삭제는 없다.
HEAD/index와 이전 설치 차단 승인 자료 2개의 SHA-256은 유지됐다. Docker/실제 SOC 실행은
이번에 검증하지 않았으며 34 skipped를 실행 성공으로 합산하지 않는다.

## 실제 서버 이전 체크리스트 — 아직 미검증

아래는 실제 서버에서 별도로 충족해야 할 조건이다.

| 항목 | 필요한 확인·증거 |
| --- | --- |
| OS/CPU/Runtime | Linux x86_64·ABI·커널, 고정 Python 3.12.14의 실행/stdlib/공유 라이브러리 해시와 독립 sys.path |
| Docker/cgroup v2 | Engine/도구/고정 image digest, CPU/RAM/PID·timeout·RO/no-network/cap-drop/no-new-privileges·Socket 미노출 실제 probe |
| User Namespace | 현재 공유 이력 명시; 필수 정책이면 실행 차단. 서버 설정 자동 변경 금지 |
| 입력 공급 | 기존 35+4 Wheel·공식 모델 10개를 Manifest로 재검증, SOC 고정 commit/source·데이터/evaluator/설정 pin; 운영 Journal/비밀 미마운트 |
| 설치 승인 | 미승인 Credential 예외 3개와 pydantic UNKNOWN, 정확한 .pth/Runtime/환경 binding·자연 시작·새 실행계획 승인 |
| 자원/저장 | 현재 자원 재측정·관리 pool과 물리 용량 구분·동시성 상한. 이전 8GiB RAM/4GiB tmpfs는 약 7.63GiB 로컬 총량에서 BLOCKED. 7GiB 디스크 대안도 hard quota/권한/cleanup 미검증 |
| Runtime Adapter | 실제 SOC READ-only provider·상태/종료 관찰·건강/오류·UNKNOWN mapping. Mock 종료 선언을 실제 종료 확인으로 사용하지 않음 |
| 인증/네트워크 | 운영자·Source 인증, exact approval expiry/hash 재검증, 최소 권한·출처/ACK 인증·replay·timeout·로그 비밀 제거. 외부 보안 엔진 경계 유지 |
| Audit/복구 | private DB/동시 접근·백업·명시 migration·외부 anchor·보존/회전 정책, 실제 SIGKILL/디스크 장애/장기 Pending·수동 종료 확인 및 복구 |
| 기능/성능 인수 | import→모델 로딩→Quality/Edge/DNS→Mock LLM headless→정책/상태 동등성→최소 3회 Baseline. 동등성 확보 후에만 별도 승인된 후보 실행·장시간/다중 Harness 실측 |

설치량/실행 RAM은 archive 크기와 다르다. 기존 추정/측정은
[설치 실행 준비](PHASE6A_EXECUTION_READINESS.md)를 참조하며 이번에 서버 자원·설치 크기를
새로 측정하지 않았다. 원본/마지막 검증 버전 보존, 실패한 staging만 정리, 승인 없는 운영
전환·재실행·Agent 코드 변경 금지를 유지한다.

우선순위는 **P0 실제 실행 전 인증/정확한 승인·설치/자원·종료 observer·복구 인수**, 다음
**P1 지속 이력의 검증 비용/상한·Storage 의존 방향**, 그다음 **P2 모듈/타입·Fixture/문서 정리**다.
이번 로컬 검토 성공을 실제 SOC/서버 VERIFIED로 바꾸지 않는다.
