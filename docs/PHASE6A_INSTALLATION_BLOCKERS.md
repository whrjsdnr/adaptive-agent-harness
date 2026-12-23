# Phase 6A — SOC installation blocker resolution (2026-10-16)

## 판정과 범위

설치 준비 상태는 **BLOCKED**, Phase 6A는 **INCONCLUSIVE**다.
SOC 기준 `e7ffeb957b1ec4baf9ef7d42f1130278f6a4245b`의 고정 소스/모델과
기존 39개 Wheel을 읽기 전용으로 재검증했다. SOC 설치·추론·다운로드·이미지 build는 하지 않았다.
신뢰된 운영자 승인 없이 예외를 발급하거나 `.pth` 기본 거부를 완화하지 않는다.

`InstallationReviewPlanner`는 기존 Wheel 감사기, Credential 계약과 시작 진단 binding을
재사용한다. 의존성 폐쇄 검증을 `validate_wheel_closure()`로 공유하여 설치 사전검사와
배치 계획이 같은 Requires-Dist/Marker/Extra/버전 제약을 사용한다. 설치 권한이 없는
검토 계약은 `contracts/installation_review.py`에 있다.

## Credential 검토와 후보

각 파일의 Wheel SHA-256, 내부 파일 SHA-256, RECORD hash, 기존 scanner/rule/span hash,
AST 문자열 위치를 재검증했다. 실제 문자열과 Credential 값은 결과에 저장하지 않았다.

| 파일 | 탐지 | 재검토 결과 |
|---|---:|---|
| pandas/tests/io/formats/style/test_html.py | rule 5, 2개 | 테스트 문자열 오탐; 승인 후보 |
| sklearn/utils/_repr_html/estimator.py | rule 3, 1개 | 렌더링 문자열 오탐; 승인 후보 |
| sklearn/utils/_repr_html/tests/test_estimator.py | rule 3, 6개 | 테스트 기대 문자열 오탐; 승인 후보 |
| pydantic/networks.py | rule 5, 11개 | 모두 docstring 안에 있음; **UNKNOWN 유지** |

pydantic에서 9개 매치는 기존 placeholder 형태와 일치했지만 나머지 2개 및 실제 Credential의
유효성은 정적 분석으로 확인하지 못했다. docstring이나 배포본 RECORD에 있다는 사실만으로
비밀정보가 아니라고 단정하지 않는다. 외부 인증 요청/유효성 조회는 하지 않았다.

3개 후보는 Review/환경/설치 context hash와 정확한 Wheel/member/rule/match/scanner에 묶인다.
`decision=PENDING_HUMAN_APPROVAL`, `installation_authorized=false`다. 실제
`CredentialContentApproval`은 0개이며, 운영자가 별도로 승인자·UTC 만료를 제공해야 한다.
내용·Wheel·경로·탐지 위치/규칙·검사기·환경/context 변경, 거절·만료는 기존 검토의 재사용을
차단한다. UNKNOWN에는 후보를 만들지 않는다. 후보가 있어도 기존 `inspect_wheel`은 계속 거절한다.

## Setuptools 적용 범위

기존 PASS의 Receipt·보고서·승인 검토 파일과 연결된 모든 evidence hash를 다시 확인했다.
Python 3.12.14 Runtime manifest, 공유 라이브러리 manifest, 이미지 ID 및 Setuptools 84.0.0
Wheel/Hook hash는 제안과 일치한다. 실제 값은 별도 scope 후보 JSON에 기록했다.

그러나 과거 검증은 `/input`에서 한 번의 explicit `site.addsitedir` 처리였다. 설치된
site-packages의 자연 시작, 전체 39개 배포본, 새로운 메모리/locale/관찰 범위에 대한 승인이
아니다. 과거 runtime fingerprint도 최종 환경과 다르다. CPython 감사는 모든 native syscall의
관찰 증거가 아니다. 새 최종 환경 시작 검증/예외 승인 전에는 설치 권한으로 승계하지 않는다.

## 39개 Wheel과 배치

원본 SHA-256·크기·METADATA·WHEEL tag 및 Python 3.12 선언을 39개 모두 재검증했다.
의존성 그래프는 **SATISFIABLE**이다. 이는 native ABI/import/기능 호환성 PASS가 아니다.
공식 pin이 선언한 의존성은 GPU 관련 패키지를 포함해 임의로 제거하지 않는다.

한 번의 전체 설치 lock도 유지하며, 다음 두 단위의 **조건부 배치 계획**을 추가했다.

1. Hook 의존성을 갖지 않는 35개 패키지.
2. `setuptools`, `torch`, `network-security-ai`, `security-ai` 4개.

Torch는 `setuptools>=77.0.3`을 요구하고, 선택된 edge 기능과 그 상위 SDK도 Torch에 의존한다.
Hook 배포본의 역방향 의존성 폐쇄를 마지막 단위에 함께 묶었다. Agent 유형별 하드코딩이 아니다.
각 단위의 전이 의존성은 이전 단위 또는 같은 단위에 있어야 한다. 순환 의존성은 분리하지 않는다.
전체 Agent 루트 요구사항의 충족/기능 검증은 **39개가 모두 설치된 이후**에만 허용한다.

두 lock은 정확한 버전·SHA-256을 포함한다. 실제 실행 배열은 검토 JSON에 기록하며 고정 uv
`--offline --no-index --no-build --no-deps --require-hashes`를 유지한다. 출력 경로는 제안의
`candidate-<environment-id>/output/venv`다. 마지막 Hook 포함 단위 뒤 자연 Python 시작을
자동 수행하면 안 된다. 별도 승인된 검증 단계가 필요하다.

**현재 실행 Adapter는 다중 배치, package .pth, .data 및 미검토 console entry point를
지원하지 않는다.** 이 계획만으로 실행 가능해진 것은 아니다. 해당 배치·파일 배치 mapping과
생성 파일 검증을 구현하고 Fixture로 검증하기 전에는 계속 차단한다. 첫 실패에서 중단하며,
컨테이너 부재를 확인한 뒤 소유 candidate만 지우고 이전 환경과 Receipt를 보존한다.

## 저장 공간과 설치 자원

| 항목 | 값과 증거 |
|---|---|
| Wheel archive 총량 | 582,722,334 bytes; 원본 파일 검증 |
| 선언된 해제 총량 | 1,421,423,795 bytes; ZIP central directory |
| uv scaffold | 30,701 bytes; 이전 실제 Fixture inventory의 regular file 합 |
| 임시 복사 여유 | 1,421,423,795 bytes; 해제량 1회 추가라는 **추정 정책** |
| 안전 여유 | 710,719,573 bytes; 기본량 25%, 최소 256MiB |
| 추정 최소 출력 | 3,553,597,864 bytes |
| 제안 tmpfs | **4GiB**; 기존 512MiB 출력은 부족 |
| 제안 installer RAM 한도 | **8GiB**; 현재 tmpfs <= RAM/2 강제 정책 기준 |

임시 캐시와 quarantine, 최종 SOC 설치 크기, 설치 peak RAM은 **UNKNOWN**이다. 위 추정은
상한 보장이 아니며 실제 설치 이후 측정해야 한다. Fixture의 30,701 bytes는 SOC 전체
venv overhead 실측이 아니다. 강제 quota/실패 정리는 계속 필요하다.

`OfflineInstallationPlan.installer_resource_limits`는 선택적인 별도 설치 예산이다. 없는 과거
명세는 동일하게 직렬화되어 기존 hash를 보존한다. 새 예산/명령/계획 hash는 새 승인에 묶인다.
이번 제안은 installer CPU 1/RAM 8GiB, Agent target CPU 2/RAM 1GiB를 분리했다.
Agent Target을 몰래 늘리지 않는다. 8GiB/4GiB 실제 적용·가용량은 미검증/미승인이며,
호스트 private staging에는 입력 Wheel/Runtime/uv 사본을 위한 별도 디스크 여유도 필요하다.
기존 6GiB host planning budget을 quota 또는 설치 실측으로 해석하지 않는다.

## 남은 승인·구현 조건

- 오탐 후보 3개에 대한 실제 운영자 승인 및 pydantic UNKNOWN 해결.
- 최종 환경 Setuptools 시작 범위에 대한 별도 검증/승인.
- `.data`/console entry point mapping, 다중 배치와 Hook 포함 단위의 안전한 처리 구현·검증.
- 새로운 installer RAM/tmpfs 자원·가용량·공유 User Namespace 정책에 대한 명시적 승인.
- 영속 independent venv가 필요하면 inactive export/activation 설계와 검증. 현재 결과는 Manifest만 남긴다.
- 위 변경 이후 최종 구현/명령/입력 hash를 다시 고정하고 정확한 실행 승인을 받아야 한다.

별도 User Namespace 필수 정책에서는 차단한다. 공유 Namespace의 과거 Fixture 승인을
SOC 설치 승인으로 재사용하지 않는다. 자동 배포·재시도·원본 수정은 없다.

## 검증과 산출물

이번 일반 pytest는 **684 passed, 32 skipped**, 별도 설치 Docker Fixture는 **3 passed**다.
정상 Fixture 설치, 실패 exit 1 정리와 timeout 정리를 재검증했다. 이 검증은 CPU 1/RAM 512MiB/
PID 16/출력 32MiB의 작은 Fixture이며, 새 8GiB/4GiB SOC 환경의 실행 증거가 아니다.
Ruff lint/format 및 diff 검사를 수행한다. 실제 SOC 설치와 모델/기능 동등성은 미검증이다.

원본 검증·3개 미승인 후보·pydantic AST/hash 증거·Setuptools scope·39개 배포본과 lock·
자원 추정·BLOCKED 승인 검토 자료는 ignored
`artifacts/phase6a-installation-blockers-20261016/`에 저장한다.

별도 host 저장 공간 검토에서 새 RO 입력 사본의 크기 합은 **728,135,294 bytes**다.
25%/최소 256MiB 여유를 적용하면 입력 staging 제안은 **1GiB**다. tmpfs 출력 4GiB는
별도 RAM 예산을 사용한다. 영속 staging 대안은 출력·입력 사본·해제량 1회 export 여유와
256MiB를 합쳐 올림한 **7GiB 제안**이며, 기존 6GiB 계획과 별도 승인해야 한다.
영속 quota/export Backend는 미구현이며 설치·export 실측량을 의미하지 않는다.

최종 `installation-readiness.final.json`의 `verified_wheels=35`는 **현재 설치 정책을
통과한 배포본 수**다. archive 무결성이 확인된 수는 별도로 39다. 4개 배포본의 정책 거부와
파일 4개의 Credential 검토를 혼동하지 않는다. 최종 승인 검토 자료는
`next-soc-installation-approval-review.final-BLOCKED.json`이다. 앞선 초안도 보존한다.

## 후속 실행 준비 상태

[설치 실행 준비](PHASE6A_EXECUTION_READINESS.md)에서 다중 배치·`.data`·console script의
검증 Adapter와 inert Docker Fixture를 추가했다. 위의 Adapter 미지원 설명은 이전 검토
시점의 상태다. package `.pth`/Credential 거부는 유지한다. Host/Docker의 약 7.63GiB RAM은
8GiB 설치 계획보다 작아 자원 조건이 실제 BLOCKED임을 확인했다. 7GiB 영속 디스크 후보의
quota/UID/cleanup/export는 아직 검증되지 않았으므로 READY로 전환하지 않는다.
