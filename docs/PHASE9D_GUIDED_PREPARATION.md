# Phase 9D — Guided Preparation

## 범위

기존 AgentPreparation 앞에 로컬 준비 도우미를 추가한다. Analyzer/Requirement Analyzer,
HostProfile, Compatibility, Generator, Porting, Builder, Approval, SQLite Session을 재사용한다.
새 Generator나 실행 엔진은 없다. API·Docker·Agent 실행은 하지 않는다.

구현·오프라인 검증은 제한된 Python 파일 진입점/CPU/외부 연결 없는 준비 경로에 적용된다.
임의 Agent의 모든 배포 설정을 지원한다는 의미가 아니다. 외부 경로·GPU·네트워크·Credential
연결은 기존 대화형 Core가 지원하지 않으므로 별도 검토가 필요하다. Phase 6A BLOCKED /
INCONCLUSIVE를 유지한다.

## 사용

기존 개발 환경에서:

```bash
uv run --no-sync aah chat --project ./my-agent --output /absolute/private-chat
```

출력 디렉터리·세션 생성에는 기존 승인 UI가 적용된다. 실제 LLM 연결 없이 `/preparation`으로
시작할 수 있다. 준비가 없는 상태에서 Harness/하네스/Dockerfile이 포함된 요청도 로컬 준비
흐름을 시작한다. 모든 자연어의 의도를 이해한다고 주장하지 않는다.

- `/preparation`, `/questions`: 후보와 현재 질문. 취소 후 `/preparation`은 새 초안.
- `/answer TEXT` 또는 질문 중 일반 입력: 로컬 검증 후 사용자 선언으로 저장.
- `보류`, `skip`, `unknown`: 필수 필드는 UNKNOWN으로 유지.
- `/review`: 기존 Core로 정적 검증·Artifact 미리보기. Diff·SHA·경로·권한·UNKNOWN 표시.
- `/confirm`: 정확한 해시를 별도 승인 UI에서 확인해야 Preparation 생성.
- `/back`: 마지막 확인을 취소하고 이전 승인/계획 사용 차단.
- `/cancel`: 취소. 소스·기존 산출물을 삭제하지 않음.
- `/resume`: 저장 답변 재검증, 승인 삭제. CLI 재시작은 동일 인자에 `--resume` 추가.
- `/prepare FILE`: 기존 JSON 경로 유지. 진행 중 초안을 먼저 취소해야 설정을 교체할 수 있음.

답변 예: `src/main.py --count 2`, 검토한 `repository@sha256:<64자리 digest>`, `3.12.14`,
`CPU 2코어, RAM 2GB`, `없음`, `none`, `yes`. GB/MB는 십진, GiB/MiB는 이진 단위다.
이미지/Runtime 버전은 사용자 선언이며 실제 이미지 검사 증거가 아니다. Shell·inline Python은
지원하지 않는다. 프로그램 인자는 제한된 문자 집합만 허용하며 외부/상위 경로는 거부한다.

완료 후 `/tool generate_harness_plan`, `/tool plan_container`로 로컬 계획·Diff를 확인한다.
`/tool generate_docker_artifacts`는 **새 PACKAGE 승인**이 있어야 저장한다. 실제 Provider가
승인된 환경에서는 자연어/기존 14개 Tool 흐름도 재개할 수 있다. 이미지 빌드·Agent 실행은
별도 승인이다. 준비 승인으로 실행 권한을 얻지 않는다.

## 계약과 Evidence

`contracts/preparation.py`: PreparationDraft, Field, Candidate, Question, Answer, Evidence,
ValidationResult, SessionState. 소스 해시, 후보 근거, 확인 상태를 연결한다. 기존 요구사항의
파일/위치/파일 해시·관찰 수준을 재사용하고 코드 원문은 저장하지 않는다. 진입점 후보는 정적
관찰이며 실제 argv는 사용자 선택을 검증한다. 정적으로 알 수 없는 CLI 인자, 모델 로딩,
네트워크의 런타임 필수 여부는 UNKNOWN이다. LLM origin 응답은 사용자 확인으로 채택하지 않는다.

Host CPU/RAM 용량은 상한 검사에만 사용한다. 가용 자원·격리·GPU Runtime·디스크 충족은 실제
실행 전에 재평가해야 한다. 총 RAM을 지금 예약 가능한 RAM으로 표시하지 않는다. Hardware
fingerprint는 OS/아키텍처/CPU/RAM 용량/GPU 관측값에 묶이며 변경 시 CONFLICT로 차단한다.

질문은 실행 파일, 이미지, 이미지 Python 버전, 자원, GPU, 외부 데이터/모델 경로,
네트워크/Tool, Credential, 의존성 준비 방식, read-only 호환성 순서다. 전체 UNKNOWN 목록을
설정값으로 바꾸지 않는다. Credential은 원문을 받지 않으며 현재 흐름에서 참조 연결도 허용하지
않는다. 키로 의심되는 입력은 저장 전에 거부한다. 정적 민감정보 검사는 완전한 비밀 탐지가 아니다.

## 상태와 복구

DISCOVERING → NEEDS_INPUT → VALIDATING → READY_FOR_REVIEW → USER_APPROVED → MATERIALIZED.
허용 전이를 검사하고 BLOCKED/CONFLICT/CANCELLED/EXPIRED를 구분한다. 필수 값 누락 시 검토
준비가 되지 않는다. READY_FOR_REVIEW는 정적 Preparation 검토 가능이며 Runtime READY가 아니다.
초안은 1시간 후 만료된다. `/back`과 재개는 승인을 삭제한다. Source/Hardware 변경은 자동
재분석·재승인이 아니라 CONFLICT다. 취소 후 새 초안을 시작한다.

기존 InteractiveSessionState에 선택적 preparation 필드를 추가한다. 기존 JSON은 호환되며
기존 SQLite writer lock/transaction/Audit/경로 검사를 사용한다. 운영 DB migration은 없다.
정책 구현 해시 변경은 과거 세션의 자동 복원을 차단할 수 있다. 전체 대화·전체 소스·API Key·
환경변수 값은 저장하지 않는다. 확인된 argv/이미지/자원 선언과 Evidence 참조만 저장한다.
사용자 확인 뒤에도 실제 파일 존재·소스·예산·Core 정책을 재검사한다. 불명 Runtime 실행을
자동 시작하거나 기존 예약을 반환하지 않는다.

## 제한과 후속 검증

로컬 응답 해석은 제한된 문법이다. 임의 자연어의 LLM 해석, GPU/외부 Binding 설정, Python
모듈/console-script 진입점 선택, 이미지 내부 Python·의존성 검사는 미검증/별도 검토다.
일반적인 참조·경로를 임의로 구현하여 기존 거부 정책을 완화하지 않는다.

실제 무료 API 조건과 Personal E2E 입력/이미지/격리는 아직 확정되지 않았다.
`artifacts/phase9d-guided-20261019/next-live-review.blocked.json`은 실행 불가 검토 자료이며
기존 승인을 재사용하지 않는다. API_VERIFIED/PERSONAL_E2E_VERIFIED가 아니다.
