# Phase 9F-E-R2 Account Readiness Client

기존 추론 Provider와 분리된 `llm/account_readiness.py`는 고정
GET https://openrouter.ai/api/v1/key만 사용한다. 공식 응답 근거:
https://openrouter.ai/docs/api_reference/limits

기존 IntegrationApproval CONNECT를 새 AccountQueryPlan digest에 결합한다.
Endpoint/method/10초/64KiB/1회/구현 해시/출력/만료를 포함한다. 승인 파일 SHA는
별도 인자로 받아 검사한다. 불일치·만료·경로 오류·재사용은 키 접근 전에 차단한다.
private 출력 디렉터리 안에 O_EXCL/O_NOFOLLOW 마커와 결과 파일을 예약한다.
마커는 실패 시에도 남으며 자동 재시도하지 않는다.

키는 승인 통과 후 OPENROUTER_API_KEY 환경변수에서만 읽어 Authorization Bearer에
전달한다. GET transport는 proxy/redirect를 차단하고 기본 TLS 인증을 유지한다.
응답은 64KiB까지 메모리에서 처리한다. socket remaining timeout과 monotonic deadline을
사용한다. OS DNS resolver 지연까지 강제 중단하는 별도 프로세스 Sandbox는 아니다.

허용 결과: is_free_tier, usage(전체/일/주/월), limit, limit_remaining,
free_model_daily_requests의 used/limit/remaining. bool·유한 숫자·정수 타입을 검증하고
누락/null은 null(UNKNOWN)로 남긴다. rate_limit_per_minute 및 model_access는 UNKNOWN.
label·계정/예산 ID·원문 응답·Credential 원문/해시를 저장하지 않는다. 오류는 고정 코드만
남긴다. ACCOUNT_RESPONSE_VERIFIED는 응답 검증이며 무료 추론 가능성의 증명이 아니다.
Mock injection 결과는 SIMULATED이며 account_verified=false다.

SQLite Session/기존 실행 DB에는 자동 기록하지 않는다. 저장이 필요하면 결과의 허용된
비민감 필드만 별도 검토 후 사용한다. 기존 Provider 일일/토큰 예산 및 무료 모델 Allowlist를
변경하지 않는다. 계정 조회에는 생성 토큰이 없으며 별도 영속 1회 요청 예산을 사용한다.

## CLI

현재 소스에서:

```bash
.venv/bin/python -m adaptive_agent_harness provider status
```

기본값은 로컬 상태만 출력하고 키·네트워크·상태 파일에 접근하지 않는다.
`--remote --plan FILE --approval FILE --approval-sha256 SHA` 모두 있어야 계정 조회 경로를
사용한다. 실제 사용 시 정확한 argv는 승인 검토 자료에 고정한다. 설치된 R8 제품에는 이
신규 명령이 없으므로 현재 소스 진입점과 구분한다. 기존 Personal venv는 변경하지 않았다.

## 승인 및 검증

`artifacts/phase9f-e-r2-account-client-20261019/execution-approval-request.json`
은 REQUESTED_NOT_AUTHORIZED다. 제안 승인 내용은 검토 자료에만 포함하며 approval.json은
아직 존재하지 않는다. 사용자 승인 후 정확한 바이트를 생성하고 최대 1회 실행한다.
만료 시 새 검토가 필요하며 자동 연장하지 않는다.

Mock 및 기존 Provider/Privacy/Preparation 회귀만 수행했다. 실제 계정/추론 요청,
실제 키 조회, Docker·Agent·SOC 실행은 0회다. ACCOUNT_VERIFIED를 부여하지 않는다.
계정 응답을 받더라도 Structured Output·Privacy·요청 비용·모델 접근 UNKNOWN은 별도다.
Phase 6A BLOCKED / INCONCLUSIVE를 유지한다.
