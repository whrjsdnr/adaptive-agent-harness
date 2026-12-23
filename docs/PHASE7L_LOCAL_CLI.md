# Phase 7L — 로컬 관리 CLI와 읽기 전용 조회

2026-10-16. 기존 CentralHarnessManager·SQLiteHarnessStateStore·Pydantic 상태/보고 계약을
재사용한다. 새 관리 엔진·DB·HTTP 서버·복구/실행 명령은 추가하지 않는다.
Phase 6A는 **설치 BLOCKED / 전체 INCONCLUSIVE**다. 실제 SOC·모델·Docker·외부 통신은
사용하지 않고, 인증정보를 발급하거나 원본 SOC/ML·Wheel/Artifact·이전 기록을 수정하지 않는다.

## 실행 방법

프로젝트의 기존 `.venv`가 구성된 상태에서 저장소 로컬 실행기를 사용한다.
의존성을 설치하거나 기존 환경을 수정하는 명령이 아니다.

```bash
./aah --help
./aah status --db /absolute/private/central.sqlite
./aah harness list --db /absolute/private/central.sqlite
./aah harness inspect <HARNESS_UUID> --db /absolute/private/central.sqlite
./aah host resources --db /absolute/private/central.sqlite
./aah security reports --db /absolute/private/central.sqlite
./aah security stale --db /absolute/private/central.sqlite
./aah audit list --limit 20 --db /absolute/private/central.sqlite
```

각 명령에 `--json`을 붙일 수 있다. `--db`/`--json`은 명령 앞 또는 뒤에 둘 수 있다.
security reports/stale와 audit list는 선택적인 `--harness-id <UUID>`를 지원한다.
audit limit은 기본 100, 범위 1~512다. inspect의 UUID는 필수다.

표준 패키지 엔트리포인트는 `aah = adaptive_agent_harness.cli:main`이다. 이미 설치된
환경의 엔트리포인트를 갱신하려고 이번 작업에서 패키지를 재설치하지 않는다.
현재 사용 가능한 대체 명령은 `.venv/bin/python -m adaptive_agent_harness ...`이며,
저장소 디렉터리를 PATH에 둔 경우 로컬 실행기를 `aah ...`로 부를 수도 있다.

| 명령 | 기존 중앙 API / 출력 |
| --- | --- |
| status | host_status: Host ID, Harness 수·저장된 상태/신선도 집계·예약·Pending 수 |
| harness list | list_harnesses: Harness/Agent/Host ID·저장 상태·예약·마지막 보고 |
| harness inspect | harness_status: 정확한 UUID의 상세 표시 |
| host resources | host_status.resources: 구성 상한·예약·기록된 가용 pool·출처·동시성 |
| security reports | list_harnesses/harness_status: 최신 보관 보고의 ID/hash/시각·위험·Health |
| security stale | 같은 API에서 기록 시각 기준 STALE만 선택; UNKNOWN과 구분 |
| audit list | recent_audit: 최신순 고정 구조 Audit·Source/Sequence/ID/hash/사유 |

등록만 된 Harness도 보고 부재/UNKNOWN으로 표시하며 새 보고를 만들지 않는다.
표는 항목/값 형식으로 UUID와 시각을 잘라내지 않는다. JSON과 표의 데이터 의미는 같다.

## 읽기 전용 DB 경계

기존 SQLiteHarnessStateStore의 선택 인자 `read_only=True`를 사용한다. 기본 writer API는
유지한다. reader는 O_RDONLY/O_NOFOLLOW, SQLite URI `mode=ro`, connection-local
`query_only=ON`, `trusted_schema=OFF`를 적용한다. URI의 파일명은 인코딩해 `?/#/%`가
연결 옵션으로 해석되지 않도록 한다. save와 writer session claim은 거절한다.

다음 기존 검증은 그대로 적용한다.

- 절대 경로·no traversal·부모 component no-follow, UID 소유 0700 parent와 0600 regular DB.
- symlink/hardlink·inode 교체·권한 변경·안전하지 않은 sidecar 거절.
- user_version=1·application_id·page size·quick_check·snapshot SHA-256·Pydantic 계약.
- Audit/commit hash chain과 snapshot의 Audit 원장 일치.

없는 DB는 생성하지 않는다. 초기화된 스키마에 checkpoint가 없으면 EMPTY와 빈 결과를
반환한다. 0-byte 파일·깨진 DB·다른 스키마는 자동 초기화/수리하지 않고 오류로 반환한다.
hot journal/WAL/SHM이 있으면 STATE_DB_RECOVERY_REQUIRED로 거절하며 SQLite 자동 복구를
유발하지 않는다. WAL 모드도 지원 대상으로 자동 전환하지 않는다. mode=ro도 WAL/SHM을
생성할 수 있으므로 SQLite 연결 **전에** descriptor로 header의 read/write format(각 1)을
검사하고 다른 journal 형식을 거절한다. sidecar 없는 WAL Fixture에서도 파일 생성 없이 차단한다.

### 실행 중 Manager와의 충돌 정책

현재 writer는 DELETE journal과 **수명 동안의 배타 flock**을 사용한다. reader는 nonblocking
shared flock을 사용하므로 writer가 소유 중이면 SQL을 열기 전에 STATE_DB_BUSY/exit 2로
끝난다. 자동 재시도·Manager 중단·잠금 해제·journal 모드 변경을 하지 않는다. reader끼리는
동시 조회 가능하며 reader가 열려 있으면 새 writer가 기존 정책대로 소유권 획득에 실패한다.

따라서 이번 CLI는 **writer 소유권이 해제된 검증 checkpoint 조회**다. 실행 중 Manager에
대한 무중단 동시 라이브 조회는 제공하지 않는다. DELETE journal의 reader lock으로 기존
timeout=0 writer의 commit을 실패시키는 방식을 사용하지 않기 위한 제한이다. 지원하지 않는
writer가 flock을 무시하는 환경·네트워크 파일시스템·동일 UID 공격 완전 격리는 보장하지 않는다.
향후 라이브 조회는 별도 승인된 일관된 snapshot 공개 또는 WAL/동시성 설계와 장애 회귀가 필요하다.

## 조회 Facade와 상태 의미

`CentralHarnessManager.inspect_read_only(store)`는 기존 공개 조회 API만 허용한다.
기존 state_codec으로 **기록된 값의 메모리 조회 projection**을 조립한다. resume, RECOVERY
기록, checkpoint, migration, start/stop, provider poll, tick, ACK 조정을 호출하지 않는다.
Collector.snapshot의 `record_changes=False`로 기존 판정을 재사용하며 메모리 Audit/STALE latch도
변경하지 않는다. 파생된 조회 값은 DB에 저장하지 않는다. 이것은 실행 세션 복구가 아니다.
기존 일반 Manager의 조회 중 Audit/checkpoint 동작은 변경하지 않는다.

출력은 허용된 필드를 명시적으로 선택한다. 전체 PersistentHarnessState나 Workflow request,
원본 경로·Agent 소스·Mock fixture 본문·인증 참조·Credential·Tool 인자·Provider Context를
dump하지 않는다. 오류도 고정 코드/한국어 안내만 출력하며 잘못된 인자를 그대로 되풀이하지 않는다.
Audit 출력은 기존 제한된 enum/ID/hash 구조다. 로컬 chain 검사와 인증된 SOC Audit는 다르다.

- `scope=RECORDED_SIMULATED_CHECKPOINT`, `read_only=true`, `as_of`는 저장된 가상 Clock이다.
- recorded_execution_state/recorded_state_counts는 과거 저장 상태다. 실제 프로세스 생존 확인이 아니다.
- 활성 STARTING/RUNNING의 표시 execution_state와 모든 liveness는 UNKNOWN이다. 예약은 보존한다.
- reported_risk/health는 과거 보관 보고, current_risk/health는 UNKNOWN이다.
- recorded_freshness의 STALE/FRESH/UNKNOWN은 **저장된 Clock 기준**이다. CLI가 실제 시간을
  전진시키거나 보고를 요청하지 않는다. FRESH를 현재 SOC의 정상 상태로 승계하지 않는다.
- Host 가용 자원도 checkpoint의 근거/선언이며 현재 RAM/CPU probe나 OS quota가 아니다.
- 조회 성공은 SOC 기능·설치·동등성·운영 안전 VERIFIED 또는 실행 승인이 아니다.

exit 0은 유효한 조회(EMPTY 포함), exit 2는 입력/DB/검증/잠금 오류다.
Registry가 없는 legacy Workflow DB를 중앙 DB로 자동 승격하지 않는다.

## 실제 로컬 출력 예시

기존 Phase 7J의 **Mock checkpoint**를 새 CLI로 읽었다. 이전 Agent 실행을 새 결과로
재사용한 것이 아니라 조회 명령의 동작을 검증한 예제다. 원본 DB SHA-256은 실행 전후 동일했다.

```bash
./aah status --json --db "$PWD/artifacts/phase7j-central-management-20261016/multi-harness-demo/central.sqlite"
```

위 JSON의 data 발췌:

```json
{
  "harness_count": 3,
  "recorded_state_counts": {"UNKNOWN": 0, "QUEUED": 0, "RESERVED": 0, "STARTING": 0, "RUNNING": 0, "COMPLETED": 2, "FAILED": 0, "CANCELLED": 1},
  "recorded_freshness_counts": {"UNKNOWN": 1, "FRESH": 0, "STALE": 2},
  "reserved_cpu_cores": 0.0,
  "reserved_ram_bytes": 0,
  "pending_deliveries": 0
}
```

상위 metadata에는 read_only=true, host_liveness=UNKNOWN과 Phase 6A BLOCKED/INCONCLUSIVE가
있다. 7개 명령의 JSON/표 출력과 SHA 비교는
`artifacts/phase7l-local-cli-20261016/cli-examples/`에 저장했다.

## 검증과 한계

Mock SQLite Fixture로 명령별 표/JSON, EMPTY/미존재/0-byte, 버전·손상·Audit/snapshot 변조,
hot journal·잘못된 ID·인자 비공개, URI 문자·symlink/hardlink/traversal/권한, writer busy·여러
reader, SQL write/save/실행 API 차단, 기존 중앙 API 사용과 DB 바이트/mtime/권한 불변을 검증한다.
테스트 setup만 새 임시 Mock DB를 작성하며 실제 사용자 DB를 변경하지 않는다.

Audit 한도가 찼고 관측 상태가 저장된 Host 상태와 다른 checkpoint도 읽을 수 있어야 한다.
메모리 Audit append를 금지한 회귀에서 STALE 조회를 계산하되 기존 Audit·Source 상태·DB
바이트를 그대로 유지하는 것을 검증했다. 기본 writer snapshot은 계속 관측/Audit를 기록한다.

변경 파일:

- 추가: `aah`, `src/adaptive_agent_harness/cli.py`, `src/adaptive_agent_harness/__main__.py`,
  `tests/integration/test_local_cli.py`, 이 문서.
- 수정: `pyproject.toml`, `storage/harness_state.py`, `orchestration/management.py`,
  `orchestration/recovery.py`, `orchestration/reporting.py`, `orchestration/mock_workflow.py`
  (위 Python 경로는 `src/adaptive_agent_harness/` 아래), AGENTS.md, README.md,
  ARCHITECTURE.md, LOCAL_FEATURE_FIRST.md, PHASE7I_PERSISTENT_RECOVERY.md,
  PHASE7J_CENTRAL_MANAGEMENT.md (문서는 `docs/` 아래).

일반 회귀와 Ruff/diff 명령·결과·전후 소스 hash는
`artifacts/phase7l-local-cli-20261016/`에 기록한다. 실제 SOC/모델·Docker·외부 네트워크·서버
인증·라이브 프로세스 상태·장시간 동시성·Windows는 미검증이다. 감사 체인 전체 재작성/정상 DB
전체 rollback을 인증/탐지하는 외부 anchor는 없다. Git Commit/Push하지 않는다.

## 최종 검증 결과

| 검사 | 결과 |
| --- | --- |
| 직전 Phase 7K 기록 | 1201 passed / 34 skipped (이번 단계의 새 실행 아님) |
| 최종 전체 오프라인 pytest | **1236 passed / 34 skipped / 0 failed, 237.27초** |
| 신규 CLI/읽기 경계 | 35 passed, 최종 전체 실행에 포함 |
| Ruff check / format --check | PASS / PASS (178개 파일) |
| git diff --check / 변경 파일별 whitespace | PASS / 17개 파일 PASS |
| `sh -n aah` / 실제 로컬 CLI 7개 명령 | PASS / 모두 exit 0 |
| 기존 Phase 7J Mock DB | SHA-256·mtime 불변 |

명령은 `.venv/bin/python -m pytest --durations=15`와 기존 Ruff/diff 검사다. 최종 XML/로그는
`accepted-offline.xml`/`accepted-offline.log`, 실제 CLI 예제는 `accepted-cli-examples/`다.
34 skipped는 명시적 실행 옵션이 없는 Docker/Build/Installation/Observer 그룹이며 성공으로 세지 않는다.
앞선 33개 신규 테스트 단계의 전체 회귀는 1234/34였고, 단위+CLI 점검은 1071 passed였다.
Audit/WAL 경계 보완 중 진행하던 중간 회귀는 수동 SIGINT로 중단(211 passed/34 skipped)했으며
이를 전체 통과로 기록하지 않는다. 해당 로그도 보존하고 최종 전체 결과를 위에 별도로 확정했다.

기존 파일 200개 중 188개는 바이트 동일, 12개 수정·5개 추가이며 삭제는 없다. HEAD/index는
변경하지 않았고 이전 Phase 6A 설치 차단 승인 자료 2개의 해시도 유지한다. 원본 Wheel/모델을
재설치하거나 SOC/ML 저장소를 수정하지 않았다. 현재 원격 조회·Commit/Push는 수행하지 않는다.
