# Phase 6A — 실행 환경 호환성 탐색

최신 상태: 아래 표는 backports-strenum 1.3.1만 확인했던 시점의 이력이다. 이후 원본 Wheel로 확인한 1.2.8은 Python 3.12.14를 허용하며 LiteRT 2.3.0의 선언상 충돌을 해소했다. 현재 전체 57개 구성은 캐시 바인딩·소스 Wheel·자원 정보가 남아 UNKNOWN이다. CPU 배포본은 공식 메타데이터 조회 승인 전이며 [하드웨어 의존성 보고서](PHASE6A_HARDWARE_DEPENDENCIES.md)에 현재 판정과 승인 범위를 기록했다. Phase 6A는 INCONCLUSIVE를 유지한다.

2026-10-15. 정적 탐색·계획 API와 오프라인 검증을 추가했다. **SOC 독립 3모델 환경은 BLOCKED, Phase 6A는 INCONCLUSIVE**다. 이번 작업에서는 네트워크·다운로드·설치·Wheel/Image 빌드·SOC import·추론·Container 실행을 하지 않았다. 과거 승인과 실패 기록을 재사용해 실행하지 않았다.

## 기존 Resolver / Porting Manager 확장

`PortingManager.search_environment_compatibility` → 기존 `EnvironmentDependencyResolver.search/reconcile` 경로를 사용한다. 별도 충돌 판정 엔진이나 Agent별 처방을 만들지 않았다. 호출자는 검토한 유한 Python/OS/Architecture/Backend/인터페이스 조합을 제공하고, Resolver가 각 조합의 기록된 패키지 버전을 실제 Requires-Python/Requires-Dist/marker/extra 제약으로 backtracking한다. lock에 있어도 버전 메타데이터가 없는 선택지는 제외하고 NEEDS_EVIDENCE로 남긴다. 미확인 최신 버전을 생성하거나 선택하지 않는다.

최대 32개 후보·후보당 4개 환경·전체 최대 10,000 search steps, 환경당 256개 의존성을 제한한다. 입력 lock은 최대 32개, 각 lock 최대 2,000개 항목이며 metadata는 최대 4,096개다. 중복 후보·모호한 metadata/archive hash·Agent source hash 불일치는 거절한다. 검색 한도는 검색 결과의 불확실성이며 실행 횟수·성능 수치가 아니다.

새 계약은 `CompatibilityTarget`, `CompatibilityUnit`, `EnvironmentSearchOption`, `SplitEnvironmentBoundary`, `CompatibilityUnitResult`, `EnvironmentCandidate`, `EnvironmentResolutionPlan`이다. 계획에는 lock/metadata/source 지문, Python 변경, 패키지 전후 diff, 필요한 Wheel과 보유 archive를 제외한 신규 다운로드, source Wheel 빌드, ABI·기능·보안·통신 위험, 설치/검증/복구/승인 단계를 담는다. 파일이 실제로 존재하는지는 호출자가 검증한 `available_wheels` inventory에 근거한다. 이 인자는 다른 환경의 site-packages를 연결하지 않는다.

`STATIC_COMPATIBLE`은 확인한 정적 제약에 모순이 없다는 뜻이며 설치·기능·보안 동등성 검증 성공이 아니다. UNBOUND_CACHE, 미확인 Wheel tag, 미확인 target kernel marker, 검색 한도는 NEEDS_EVIDENCE다. 알려진 충돌은 CONFLICT, 기능 누락·확인되지 않은 호출 경계·Agent 수정 필요는 BLOCKED다. 채택 가능한 정적 후보가 없으면 전체 계획은 BLOCKED다. 후보가 있으면 구조 변경·Python 변경·dependency diff가 적은 순서로 조사 우선순위를 정하며 성능 향상을 예측하지 않는다.

RAM·설치 후 디스크·검증 시간·IPC latency는 측정하지 않아 null이다. Wheel bytes는 선택된 archive의 선언된 크기 합이며 RAM이나 완전한 디스크 추정치가 아니다. CONFLICT/UNKNOWN으로 해를 얻지 못한 환경의 빈 diff/archive 목록은 변경·다운로드가 없다는 뜻이 아니며 `DEPENDENCY_DIFF_AND_ARCHIVE_INVENTORY_UNRESOLVED`로 명시한다.

기존 `resolve`, 기본 `reconcile`, EnvironmentSpecification/Builder/승인 API를 유지했다. 확장된 runtime/OS 탐색은 `reconcile(static_target=...)`의 계획 전용 분기로 들어가며 설치용 DependencyResolution을 만들지 않는다. 실제 Builder의 Python 3.12/Linux 지원·exact approval 범위는 넓히지 않았다. 새 계획은 실행 권한이 아니며 `execution_verified=false`, `apply_automatically=false`다.

## 고정 SOC에 대한 실제 정적 탐색

기준 커밋은 `e7ffeb957b1ec4baf9ef7d42f1130278f6a4245b`, 분석 source SHA-256은 `a49de4811339d3441ea689edde8a9da2dfce8cbaea61ad8590676cbb06c95ead`다. 보존된 SOC/SDK 소스, 네 uv.lock, 57개 project/distribution metadata와 승인된 원본 Wheel 두 개를 읽었다. 각 metadata 파일·원본 Wheel·모델/소스/기존 증거를 다시 해시 검증했다. 기존 SOC checkout의 새 코드나 미커밋 변경을 입력으로 합치지 않았다.

| 구성 | 결과 | 근거와 남은 조건 |
| --- | --- | --- |
| Python 3.12.14 유지 + 기록된 LiteRT/전이 버전 탐색 | CONFLICT | SDK의 LiteRT==2.3.0 고정 → backports-strenum 1.3.1의 Python >=3.8.6,<3.11. 다른 호환 버전 metadata가 없음 |
| Python 3.10 / 3.11 제약 검사 (각 1개) | CONFLICT | SOC와 DNS SDK는 >=3.12. 3.12 이상과 <3.11의 교집합이 없음 |
| DNS Backend 제외 | BLOCKED | Quality/Edge 부분집합은 48개 버전·44개 registry Wheel·source Wheel 4개를 정적으로 선택하나 캐시 바인딩 UNKNOWN. DNS 기능을 유지하지 못함 |
| SDK의 TensorFlow extra 선택 | BLOCKED | SOC는 DNSConfig(runtime="litert") 고정. SDK extra는 SOC의 Backend 선택 인터페이스가 아니며 TensorFlow 원본 metadata도 미확인 |
| SOC 3.12 + 추론 Worker 3.10 | CONFLICT | Worker가 SOC 패키지를 import하고 DNS SDK도 >=3.12를 요구 |
| SOC 3.12 + 추론 Worker 3.12 | CONFLICT | 프로세스를 나눠도 Worker 내부 LiteRT/backport 모순은 유지 |

위 7개 구성 중 추천 가능한 후보는 없다. Python 3.10.0/3.11.0은 범위 모순을 확인하는 **정적 제약 검사값**이며 설치되었거나 사용할 수 있는 interpreter라고 주장하지 않는다. 다른 OS/Architecture 변경도 Requires-Python 모순을 없애지 못한다. 다른 OS·Target 실행은 검증하지 않았다.

### 분리 환경의 실제 경계

고정 `external/service.py`는 명시적 interpreter 하나로 고정 모듈 `soc_agent.security_ai.external.inference_worker`를 실행하는 인터페이스를 제공한다. Private JSON의 InferenceRequest/NativeResult, 256KiB/512KiB 제한과 180초 timeout이 있다. Worker는 SOC의 service/inference 모듈을 가져오므로 SOC Python 계약을 적용해야 한다. DNS SDK 자체도 >=3.12이므로 standalone이라는 이름만으로 낮은 Python을 허용하지 않는다. 이 인터페이스를 모델별 독립 interpreter 선택 기능으로 확대 해석하지 않는다.

분리 후보는 request/result schema·크기·timeout·실제 호출 경로 근거와 private 파일·해시·응답 binding·네트워크 차단·소스/모델 읽기 전용 요구를 포함한다. 직렬화·프로세스 시작·결과 검증 지연, 두 환경의 중복 의존성·디스크/RAM 비용은 미측정이다. 실제 Worker 실행이나 이 경계의 보안 검증을 완료했다고 주장하지 않는다.

## 구축 계획과 다음 최소 승인 범위

**선정 후보는 없다.** 다음 조사 우선순위는 Python 3.12와 원본 소스를 유지하는 전이 의존성 호환 버전의 metadata 확인이다. LiteRT가 요구하는 backports-strenum의 다른 기록된 배포가 있는지 먼저 확인한다. 해결될 것이라는 보장은 없으며 SDK의 LiteRT==2.3.0 고정도 임의 변경하지 않는다.

새 `next-metadata-discovery-review.json`은 PyPI의 ai-edge-litert/backports-strenum package JSON **각 1회, 응답당 2MiB, 합계 4MiB, 전체 120초** 조회만 제안한다. 승인 전에는 실행하지 않는다. exact URL/argv·curl 지문·출력 경로·소스 지문·timeout·중단/보존 정책을 포함한다. 반환 URL을 자동 방문하거나 Wheel을 내려받지 않는다. 이후 특정 버전이 확인되어도 해당 버전의 원본 METADATA 검증은 추가 승인 대상이다. 이번 요청에는 설치·빌드·Agent 실행이 포함되지 않는다.

충돌이 해결된 후에만 새로운 Native/Docker 설치 manifest를 확정한다. source Wheel 네 개와 uv_build 0.12.8/0.13.0 backend archive, 나머지 runtime Wheel 검증이 필요하다. 이전 전체 lock projection 53개/3,169,925,751bytes는 **설치 불가능한 참고 목록**이며 이번 후보의 다운로드/설치 허용 목록이 아니다. 예전 40GiB 예약도 추정이며 실제 환경 비용으로 승계하지 않는다.

Native는 새 관리 디렉터리의 Python 3.12 venv·독립 site-packages·오프라인 hash-pinned 설치를 계획한다. venv 자체는 sandbox가 아니다. Docker는 검토된 digest 이미지·비특권 UID·network none·cap-drop·읽기 전용 모델/합성 데이터·전용 tmpfs를 유지한다. 어느 환경도 만들거나 실행하지 않았다. 새 후보만 생성하고 원본/이전 정상 환경을 변경·활성화하지 않으며, 실패 기록을 보존하고 identity/종료를 확인한 새 후보만 정리한다. 불확실한 결과는 자동 재시도하지 않는다.

## 산출물과 검증

Git 제외 산출물 루트는 `artifacts/phase6a-compatibility-search-20261015/`다. `results-v2/resolution-plan.json`, `summary.json`, `call-path-evidence.json`, `integrity.json`이 최신 정적 결과다. 최초 `results/`도 이력으로 보존했다. 다음 승인 자료는 루트의 `next-metadata-discovery-review.json`이다. 기존 29개 WIP를 `worktree-before/`에 백업했고, 보호 대상 874개 파일의 해시가 동일함을 확인했다.

변경 파일은 기존 `contracts/environment.py`, `porting/dependencies.py`, `porting/manager.py`, README/Architecture/Acceptance/의존성 문서와 새 본 문서·`test_environment_compatibility_search.py`다. 과거 기능 파일을 삭제하지 않았고 SOC 원본에 쓰기·Stage/Commit/Push를 하지 않았다.

작업 전 전체 pytest는 **418 passed, 16 skipped**였다. 신규 30개 테스트는 Python/전이 제약, marker/extra·OS/Architecture, 알려진 호환 조합, metadata 없는 버전 제외, cache UNKNOWN, source binding/불변, 분리 IPC·Worker 요구, 전체 검색 예산, source build/archive 구분, JSON 보존과 ABI3 tag를 검사한다. 최종 명령 결과는 아래에 기록한다. 개발 중 발견한 새 분류 오류는 수정했으며 기존 테스트 실패로 분류하지 않는다.

Docker 16개는 이번 실행 제한에 따라 skip하며 통과 증거가 아니다. 실제 SOC 설치·import·모델 로딩·추론·정책/Native-Container 동등성·최적화·Target/Windows 실행은 미검증이다. 이전 Quality 실패의 하위 원인도 이번 정적 탐색으로 확정하지 않는다.

최종 확인:

| 명령/확인 | 결과 |
| --- | --- |
| `.venv/bin/python -m pytest -q --junitxml=artifacts/phase6a-compatibility-search-20261015/pytest-final-v2.xml` | **448 passed, 16 skipped / 11.17초** |
| `.venv/bin/python -m ruff check .` | PASS |
| `.venv/bin/python -m ruff format --check .` | PASS, 86개 파일 |
| `git diff --check` | PASS |
| 보호 파일 874개 | 변경 없음 |
| 이전 WIP 29개 | 22개 바이트 동일, 관련 7개 확장; 새 소스 문서/테스트 2개 추가 |

다음 승인 검토 파일 SHA-256은 `590e6c064963a6911949cc34ad169c9f7c183cefd090542614e8074d08277a61`이다. 이는 준비된 요청의 지문이며 승인·실행 완료 증거가 아니다. 새 unit 분류 테스트 개발 중의 실패 기록도 보존했고 최종 실패는 0개다. Git Stage/Commit/Push는 하지 않았다.
