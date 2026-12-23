# Phase 8F-R5 — Trusted Product Build

## 범위와 신뢰 모델

제품 빌드는 R4의 검토된 122개 파일 스냅샷만 사용한다. 실행 구현은 이번 R5 코드다.
따라서 이 스냅샷에서 생성할 Wheel에는 R5 실행기 수정이 포함되지 않는다.
최신 제품 배포에는 새 스냅샷 검토와 신뢰 기준·승인 갱신이 필요하다.

SecureSourceBuildPlan의 product_policy_sha256이 없는 기존 경로는
UNTRUSTED_AGENT_BUILD이며 기존 uv_build/Hatchling 동작을 유지한다.
TRUSTED_PRODUCT_BUILD는 prepare_product를 통해 준비한다. 별도 엔진을 만들지 않는다.
제품 이름이나 호출자의 신뢰 문자열만으로 허용하지 않는다. 코드에 고정된 R4 전체
파일 경로/해시 집합, 제품 이름/버전, 정확한 Backend 5개 해시가 일치해야 한다.
Backend의 실제 METADATA·RECORD·의존성은 기존 검증기를 재사용한다.
외부 Agent가 이름만 변경해도 파일 집합 검증에서 거부된다. 정확히 동일한 바이트의
복사본은 같은 제품 입력이며, 경로 소유권·권한·링크 검사는 별도로 적용한다.

정책 해시와 실행 구현 해시를 계획에 포함한다. 승인에는 정확한 계획 해시·만료·단일
실행 ID를 결합한다. 기존 승인은 재사용할 수 없다. execute와 Docker Adapter에서
승인 범위를 재확인하며 Docker 호출 전 staging 소스도 다시 검증한다.
동일 승인 재시도는 기존 EXCL 시작 마커로 차단한다.

## 격리와 한계

제품 전용 정책은 별도 User Namespace를 선택 사항으로 한다. 공유 User Namespace는
호스트 커널 경계의 위험을 남긴다. 완전한 보안 보장이나 서버 검증이 아니다.
실제 separate_user_namespace_observed와 제품 정책 충족 판정을 구분해 Receipt에 기록한다.
외부 Hatchling 입력은 기존 별도 User Namespace 필수 검사를 유지한다.
Agent Runtime의 require_separate_user_namespace 기본값과 실행 승인 계약은 변경하지 않는다.

CPU 1코어, RAM 512MiB, PID16, timeout180초, CPU time60초, 주소 공간512MiB,
출력 tmpfs 최대128MiB, 로그64KiB다. 네트워크 none, UID/GID10001, 읽기 전용
root/input, 모든 capability 제거, no-new-privileges, Docker socket 비노출을 유지한다.
Python3.12.15와 고정 이미지의 실제 상태는 승인 후 Backend 실행 전에 검사한다.
이미지 다운로드·교체는 허용하지 않는다. 제품 Wheel 확보는 설치나 Agent 실행 승인이 아니다.

## 승인 절차

검토 자료:
artifacts/phase8f-r5-trusted-product-20261019/execution-approval-request.json

자료에는 plan.json, approval-scope.json, execute_once.py의 파일 해시, 구현/Driver/
정책/소스/Backend 해시, 이미지, 실행 명령, 출력 경로와 예산을 포함한다.
검토 파일 SHA-256에 대한 별도 사용자 승인이 있어야 execute_once.py를 실행한다.
명령의 SHA256_OF_THIS_REVIEW는 외부에서 확인한 승인 해시로 대체한다.
현재 상태는 REQUIRES_EXPLICIT_APPROVAL이며 자동 실행하지 않는다.

기존 Sandbox가 단일 attempt의 컨테이너 종료·정리를 확인한다. 실패 시 후속 빌드나
재시도 없이 중단하고 Receipt/시작 마커를 보존한다. 정리 미확인은 UNKNOWN이다.
source/backend/driver 복사본만 정리하며 원본과 이전 기록은 보존한다.

## 검증 수준

오프라인 테스트는 고정 입력/정책/승인 변조와 외부 입력 거부, 자원 조건, staging,
Timeout/OOM/격리 실패 후 정리와 중복 실행 차단을 검증한다. 기존 테스트의 수작업
Fixture Wheel로 파일 목록·RECORD·진입점 및 uv_build/Hatchling 회귀를 검증한다.
실제 Backend, Docker, 제품 빌드, CLI 설치는 실행하지 않는다.
실제 격리·OOM·Timeout 동작은 이번 오프라인 테스트로 새로 검증됐다고 주장하지 않는다.

판정은 IMPLEMENTED / OFFLINE_VERIFIED, 실제 빌드는 REQUIRES_APPROVAL이다.
BUILD_VERIFIED, PERSONAL_E2E_VERIFIED, SERVER_VERIFIED는 부여하지 않는다.
서버급 심층 격리와 부하는 DEFERRED_SERVER_VALIDATION이다.
Phase 6A는 BLOCKED / INCONCLUSIVE를 유지한다.
