# Phase 8C — 실제 부화장·최적화 검증 준비

구현/오프라인 검증과 실제 실행 인수를 분리한다. 현재 Phase 8C 새 Agent 실행은 **0회**다.
Baseline·후보 Docker 실행은 각각 새 승인 자료가 필요하다. Phase 8B의 과거 9건 성공이나
아래 정적 준비를 Phase 8C 성능 개선 증거로 사용하지 않는다. Phase 6A는 설치 BLOCKED / 전체 INCONCLUSIVE다.

## 기존 경로 재사용

`examples/prepare_incubation_review.py`는 PortingManager.onboard_agent → 기존 Analyzer,
Hardware/Connection 계획, ContainerHarnessBuilder를 호출해 파일만 생성한다.
`porting/incubation_review.py`는 기존 SQLite/Receipt 검증과 BottleneckAnalyzer →
HypothesisGenerator → CandidatePlanner를 연결한다. 새 최적화 엔진이나 Docker 우회 경로는 없다.

승인 후 `examples/run_incubation_review.py`는 IntegratedHarnessPlatform → HostBaselineRunner →
Host FIFO/예약 → 기존 ManagedBaselineHandle/BaselineRunner로 실행한다. 후보는 기존
IncubationEngine/CandidateExecutor/ReviewedCandidatePorting/ExperimentEvaluator를 사용한다.
후보별 JSON·비교·선택 이력은 기존 Experiment Store와 SQLite 참조에 저장한다.

기존 선택 정책 `require_resource_evidence=True`를 유지한다. 최종 CPU 총량·수명 전체 RAM peak가
미측정이면 속도가 빨라도 HOLD다. 표본 CPU 누적 하한과 RAM 표본 최댓값을 해당 지표로 바꾸지 않는다.
ACCEPT는 검증 범위 내 실험 선택이며 운영 배포 권한이 아니다.

## 고정 작업 Fixture

`tests/fixtures/incubation_agent/app.py`와 `workload.json`은 별도의 소형 Python 테스트 Agent다.
기존 Phase 8B Agent나 SOC 원본은 변경하지 않는다. 64KiB 고정 입력의 SHA-256을
32개 작업 × 1,000회 계산한다. `--workers`는 1~4, `--rounds`는 입력의 고정값과 같아야 한다.
출력의 digest와 completed_hashes를 사전 고정한 stdout과 정확히 비교한다. 네트워크·Credential·
모델·설치 의존성 없이 Python 표준 라이브러리만 사용한다. 이 단계에서는 Agent를 import/실행하지 않았다.

기존 8B normal fixture는 시간 제한형 작업이므로 고정 작업량 비교에 재사용하지 않는다.
처리량은 검증된 작업 수 / 실제 process wall time이다. 단위 작업 지연은 wall / 작업 수의
분할 평균이며 개별 연산 지연 분포가 아니다. 최종 CPU/RAM은 미측정 시 null이다.

## 단계와 승인 경계

1. 새 Baseline 패키지·4개 고유 Run ID·정확한 명령/해시/출력을 고정한다.
2. 사용자 승인 후 워밍업 1회 + 측정 3회를 순차 실행한다. CPU 1코어, RAM 128MiB,
   PID 16, build 30초/run 20초, 전체 command 360초(종료 유예 최대 10초)다.
3. 종료·정리·출력·Receipt·원본·SQLite/Audit를 검증한다. 첫 실패 또는 UNKNOWN이면 중단한다.
4. 새 실측 기록을 읽기 전용으로 검증한 뒤 후보 패키지와 별도 승인 요청을 생성한다.
5. 별도 승인 후 후보당 워밍업 1회 + 측정 3회, 최대 3후보/12회/엔진 1,000초 내에서 비교한다.
   현재 후보 준비 command 상한은 1,080초다. 동일 소스·입력·Target·측정 방법을 유지한다.

후보 검토 범위: 실제 CPU 압박 근거가 있으면 CPU 1→2, 실제 지연이 사전 기준 1초를 초과하면
명시 설정 workers 1→2, 실제 OOM이 있으면 RAM 증가를 검토한다. 기능 검증에 실패한 Baseline은
성능 비교 기준으로 허용하지 않으므로 OOM Baseline에서는 먼저 별도 실패 조사가 필요하다.
근거 없는 RAM 후보를 만들어 최소 후보 수를 채우지 않는다. 후보가 2개 미만이면 완료 조건 미충족이다.
Target 상한은 CPU 2/RAM 256MiB다. 이는 물리 하드웨어 에뮬레이션이 아니라 호스트 quota 비교다.

준비 명령(Agent/Docker 실행 없음):

```bash
.venv/bin/python examples/prepare_incubation_review.py --output <새-절대경로>
.venv/bin/python examples/prepare_incubation_review.py --output <새-후보-절대경로> --baseline-review <승인된-Baseline-review.json>
```

실제 실행 명령은 생성된 `execution-approval-request.json`의 command를 따른다. 검토 파일 SHA,
구현·도구·소스·입력·이미지·계획·출력 경로·만료를 재검증하며 REQUESTED 티켓은 자체 실행 권한이 아니다.
모든 배치 티켓을 실행 전에 확인하고 once-only 디렉터리·실행 intent로 재사용을 차단한다.
입력 변경, 승인 만료, 자원 부족, 품질 실패, UNKNOWN, 정리 실패는 자동 재시도하지 않는다.

## 저장·실패·복구

Receipt는 기존 private/no-overwrite 저장을 사용한다. live worker의 저장 완료 신호 전에는
복구용 파일 조회를 하지 않도록 수정했다. atomic link 게시 후 임시 link가 남은 순간의 경쟁 조건을
막으며, 재시작 복구의 mode 0600·소유권·nlink=1 검사는 유지한다.
HostRunner의 stop_on_failed_run은 선택적이며 기존 API 기본 동작을 보존한다.
자원 admission UNKNOWN은 실행하지 않고 QUEUED로 남겨 명시적 조정을 요구한다.
실행 실패는 failure.json에 고정 코드로 보존한다. 취소 요청만으로 종료나 자원 반환을 선언하지 않는다.
성공 기록은 outcome.json과 SQLite read-only 재개방의 restore-verification.json을 함께 확인해야 한다.
완료되지 않은 receipt/SQLite 기록을 새 실행으로 덮어쓰지 않는다.

## 검증 한계

- Phase 8B의 기존 9개 Receipt를 재검증해 기록 읽기·계획 계약 테스트에만 사용한다.
- 오프라인 실패 주입은 권한/상태 경계 테스트이며 실제 성능 Benchmark가 아니다.
- 새 Docker 이미지/컨테이너/Agent 실행은 이번 준비 단계에서 하지 않는다.
- User Namespace는 공유된 trial만 명시적으로 허용한다. 서버 정책의 별도 namespace 요구는 유지한다.
- COPY-only 빌드 작업자 CPU/RAM와 daemon 디스크 quota는 미검증이다. 설치/download/build 범위를 확대하지 않는다.
- CPU 최종량·수명 RAM peak 미측정 시 strict Evaluator는 HOLD를 유지한다.
- SOC 설치/추론, Runtime 재연결, 운영 인증 통신, 다중 서버는 별도 인수 대상이다.

오프라인 명령은 `pytest tests/unit/test_incubation_review.py`, 전체 `pytest`,
`ruff check .`, `ruff format --check .`, `git diff --check`다. Docker opt-in 옵션은 사용하지 않는다.
최신 로그·변경 전 사본·작업별 diff·완료 상태는 `artifacts/phase8c-incubation-20261019/`에 보존한다.

## 이번 준비 단계 검증 결과

2026-10-19 전체 오프라인 pytest: **1320 passed / 41 skipped**, 291.38초.
새 검토/실패 경계 모듈 16건 통과, 기존 연결 경계를 포함한 선행 관련 회귀 100건 통과.
Ruff lint PASS / format 212 files already formatted / git diff --check PASS.
skip은 별도 승인/환경이 필요한 테스트이며 통과 증거가 아니다.
Phase 8C 실측은 0회, 현재 판정은 준비 구현 PARTIAL / 실측 INCONCLUSIVE다.
최종 Baseline 검토 자료는 `artifacts/phase8c-incubation-20261019/baseline-review-final/`이며,
후보 실행 요청은 새 Baseline 이후 생성한다. 이번 단계에서는 Git commit/push하지 않았다.

## Phase 8C-R1 — User Namespace 정책 정합성

기존 Baseline 승인 SHA `76b4b881f5bd76a48447bbc08b2afe661d4891917f22b93a06cdd9995d5fe70a`의
명령은 한 번 시도됐으나 `IntegratedHarnessPlatform._validate_request`에서
`USER_NAMESPACE_UNVERIFIED`로 중단됐다. Agent/컨테이너 실행·Receipt·예약은 모두 0건이다.
실행 Receipt가 아니라 `execution-once/failure.json`과 SQLite 실패 상태가 남았다.
원인은 확인된 설정 충돌이다: 플랫폼 `require_separate_user_namespace=true`,
개별 permit `allow_shared_user_namespace=true`. 허용 permit은 더 엄격한 플랫폼 정책을 덮어쓰지 않는다.

기존 제한 trial 경로의 근거는 PlatformConfiguration의 명시적 false 설정,
ManagedExecutionApproval의 단일 trial/만료/해시/자원 계약, Phase 8B 생성기의 명시 설정이다.
R1은 이 경로를 Phase 8C 생성기에 연결하며 **전역 기본값 true를 변경하지 않는다**.
새 예외나 별도 User Namespace 지원을 만들지 않는다.

- `require_trial_namespace_policy`: 계획과 Host 실행이 같은 분기/오류를 사용한다.
  별도 namespace 필수이면 현재 adapter에서는 항상 차단한다. 승인이나 이미지로 지원을 추정하지 않는다.
- `execution_policy_binding`: 플랫폼 정책·Runtime 격리·Target·permit·실행 요청·구현 해시,
  단일 trial scope·Run ID·만료를 연결한다. Target 지문, CPU/RAM/PID 예산, 만료를 검증한다.
- Phase 8C 생성기는 정책 검사를 통과해야 승인 요청 JSON을 게시한다. 충돌 시 BLOCKED.json만 남긴다.
- 실행 driver는 once-only 디렉터리 생성이나 SQLite/Host 변경 전에 정책을 재계산하고 해시를 비교한다.
  permit/정책/hash/Target 변경은 새 승인이 필요하다. 기존 승인/실패 기록은 수정하지 않는다.
- 현재 TargetProfile에는 별도 User Namespace 보안 요구 필드가 없다. 이를 UNKNOWN/미표현으로
  기록하고 전체 Target 지문과 플랫폼 정책을 적용한다. Target 보안 적합성이 입증됐다고 표시하지 않는다.
- Docker capability는 기존 adapter의 별도 namespace 미입증 상태다. 새 계획은 STATIC_ONLY이며
  현재 daemon/image/격리 검사는 새 승인 후 수행한다. 이번 R1에서는 Docker 명령도 실행하지 않는다.

새 검토 자료·변경 사본·무결성/회귀 결과는
`artifacts/phase8c-r1-policy-reconciliation-20261019/`에 보존한다.
Phase 6A 설치 BLOCKED / 전체 INCONCLUSIVE는 유지한다.
