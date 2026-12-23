# Phase 10C-R2 — Acquisition and CPU Sandbox Readiness

기존 Worker·Scoring·ReasoningSupport·Approval 계약을 유지한다. 다운로드, Sandbox Fixture 실행, 모델 설치, 모델 로딩/추론은 각각 별도 권한이다. 오프라인 검토 JSON은 실행 승인이 아니다. 후속 사용자 지시는 고정 모델/필수 Wheel 다운로드만 허용한다.

## 확보 계획

모델은 `convaiinnovations/laya` revision `1c5edc17a7acd8701df6fc341c0d179f1c62c982`의 `multilingual` 5개 파일(678,201,636 bytes)이다. R1 Manifest는 보존한다. SHA-256 게시 파일 2개는 크기/해시를 대조한다. JSON 3개는 원본 bytes의 `SHA1("blob " + decimal-size + NUL + bytes)`를 Git blob과 대조하고 SHA-256을 별도 계산한다. 재직렬화한 JSON으로 원본 해시를 만들지 않는다.

`acquisition_closure`는 Python 3.12.14/Linux x86_64, extras 없음, CPU Torch만 허용한다. roots는 Laya 0.4.12, Torch 2.14.1+cpu, NumPy 2.5.3이다. 활성 Requires-Dist 순회 결과 35개가 모두 도달 가능하며, 13개 로컬/22개 미확보(23,060,424 bytes)이다. 후보 목록을 무조건 다운로드하지 않는다. 이는 확보용 메타데이터 Lock이며, 확보 후 원본 METADATA/RECORD/Requires-Dist 검증이 필요하다. mpmath의 Requires-Python은 UNKNOWN이다.

새 전용 디렉터리와 배타 생성 파일을 사용한다. 인증 없는 HTTPS 공식 출처만 허용하고 프록시·자동 재시도를 사용하지 않는다. 파일 크기/전체 수신량/시간을 제한하며 첫 오류에서 전체 다운로드 흐름을 중단한다. Hugging Face 공식 resolve/CDN 리다이렉트는 host/경로를 검사하고 signed URL query를 기록하지 않는다. 기존 파일을 덮어쓰지 않으며 실패/부분 파일을 모델 실행 입력으로 등록하지 않는다.

Wheel은 ZIP 데이터로만 읽는다. 코드 import, 설치 스크립트, `.pth`, 모델 로더를 실행하지 않는다. 기존 streaming verifier로 전체 RECORD·안전 경로를 검사하고 METADATA/WHEEL/Python tag/활성 의존성을 대조한다. 추가 의존성이나 불일치는 자동 다운로드로 해결하지 않는다.

## 모델 없는 Sandbox Fixture

`tests/fixtures/laya_cpu_sandbox_probe.py`는 UID/Capability/NNP/Seccomp, host 대비 User Namespace, CPU/RAM/PID/swap cgroup, loopback 인터페이스, 읽기 전용 입력/root 및 전용 출력 쓰기를 검사하도록 준비했다. 실행하지 않았다. Timeout/OOM/cleanup 분류는 Mock 검증이며 실제 강제/회수 관측이 아니다.

향후 드라이버는 기존 `DockerBuildSandbox`의 pinned preflight/inspection/owned-ID cleanup을 재사용한다. 실제 이미지/Runtime 미확정으로 완전한 host argv는 null이다. 모델·engine mount 없이 읽기 전용 probe/input과 제한된 `/output`만 사용한다. Fixture 실행도 별도 승인이 필요하며, 의도적 OOM/Timeout stress는 추가 범위 검토가 필요하다.

## 모델 실행 차단

확보 성공도 실행 승인이 아니다. RAM 2GiB를 유지하며 초기화/로딩/추론 Peak RSS는 실측 전 UNKNOWN이다. CPU1/PID16/초기화20초·추론10초, 별도 User Namespace, cgroup 강제, 네트워크 차단, 비특권 실행, 읽기 전용 root/model, 정확한 이미지/Runtime/의존성/구현 해시와 새 승인이 필요하다. 예산 초과 시 새 검토 없이 상한을 올리지 않는다.

INITIAL 3후보 중 Core FIT/PASS 부분집합만 같은 비교 집합으로 점수화한다. ADAPTATION M3(worker count)는 인터페이스 미지원으로 제외한다. Laya 점수는 참고 신호이며 OpenAI 후속 CONNECT, 사용자 승인, Benchmark/Evaluator 채택 기준과 Baseline 유지 정책을 바꾸지 않는다.

오프라인 결과와 개별 해시는 `artifacts/phase10c-r2-sandbox-readiness-20261020`, 후속 확보 결과는 `artifacts/phase10c-r2-online-acquisition-20261020`에 분리한다. Phase 6A **BLOCKED / INCONCLUSIVE**를 유지한다.

## 온라인 시도 결과와 진단

다운로드 1회에서 `annotated_doc-0.0.5-py3-none-any.whl` 5,302 bytes를 HTTP 200으로 수신했다. 게시 SHA-256과 전체 RECORD는 일치했다. 이후 확보 스크립트가 `audit_wheel(expected=...)`에 METADATA 해시를 결합하지 않아 `WHEEL_METADATA_HASH_MISMATCH`로 중단했다. 이는 확보 스크립트의 계약 연결 오류이며 패키지 변조를 입증하는 증거가 아니다. 첫 실패 후 추가 네트워크 요청과 자동 재시도는 0회다. 기존 실패 Receipt·마커·실행 스크립트는 보존한다.

오프라인으로 추가한 `audit_acquired_wheel`은 먼저 게시 전체 SHA/RECORD를 검증한 뒤 원본 METADATA 해시를 결합하고 기존 `audit_wheel`을 호출한다. 관리형 설치기의 사전 METADATA 해시 요구나 정책 예외를 변경하지 않는다. Fixture로 이 경계를 검증했으며, 받은 파일의 사후 읽기 전용 감사에서 METADATA/WHEEL/Requires-Python/Requires-Dist/tag 검증도 통과했다. 이 결과는 다운로드 재개나 전체 Lock 검증이 아니다.

모델 확보는 0/5개이며 의존성은 기존 13개+신규 1개, 21개 미확보다. 새로운 다운로드 실행 검토와 별도 승인이 필요하다. 설치·모델 로딩·추론·Sandbox·OpenAI·Agent·SOC 실행은 모두 0회다. 실제 CPU 추론 자료는 계속 **BLOCKED_NOT_EXECUTABLE**로 유지한다.
