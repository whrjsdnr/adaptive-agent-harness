# Phase 9F-G — Personal Harness Live E2E Readiness

## 검증 범위

기존 Core와 승인 계약은 변경하지 않았다. 새 테스트 전용 Fixture는
`tests/fixtures/personal_harness_agent/app.py`이며 stdlib hashlib만 사용한다.
고정 문자열을 100회 해시하고 출력하는 작은 CPU 작업이다. 실행·import하지 않았다.
메모리·성능은 실측하지 않았다. 사용자 Agent 호환성의 일반 증거가 아니다.

기존 incubation_agent는 workload.json이 필요하지만 Guided Preparation의 기본 소스
선택에서 해당 파일이 누락됨을 테스트로 발견했다. 기존 Fixture나 선택 정책을 바꾸지 않고
이번 E2E를 외부 데이터 파일 없는 Fixture로 한정했다. 데이터 파일이 필요한 Agent는
명시적인 데이터 Binding/패키징 검토가 필요하다.

## 현재 환경

로컬 읽기 전용 Profile: Linux x86_64 / WSL2, 논리 CPU 12, affinity CPU 12,
RAM 8,192,147,456 bytes (약 7.63 GiB), Python 3.12.14, Docker CLI 존재.
사용자 제공 PC RAM 16GB와 WSL에 노출된 RAM은 구분한다.
PCI 표시 컨트롤러 탐지 true는 CUDA/GPU Runtime 성공 증거가 아니다.
Docker daemon 접근·별도 User Namespace·실제 Runtime·GPU 연산은 UNKNOWN이다.
Docker 명령은 실행하지 않았다.

## 최소 Live 계획

최종 검토: artifacts/phase9f-g-readiness-20261019/review-final/execution-approval-request.json

사람이 현재 소스 CLI를 조작하는 계획이며 자동 배치 실행기는 아니다.
기존 설치 Wheel을 업데이트하지 않으며 이전 고정 요청 승인을 재사용하지 않는다.

1. 새 출력/SQLite 세션 생성을 검토한다.
2. “현재 하드웨어 사양을 확인해줘.”: Function Calling 요청 1회.
   기존 CLI의 SSE 경로를 사용한다. inspect_hardware 빈 인자만 TOOL 승인한다.
   다른/중복 호출은 중단하며 Tool 결과를 보내는 후속 CONNECT는 거부한다.
3. `/preparation` → `/interpret 내 Agent를 분석해서 CPU 2코어, RAM 2GiB에 맞는 Harness를 설계해줘.`
   Structured Output 요청 1회. 후보 확인 전 Draft를 변경하지 않는다.
4. `/accept`와 이미지·entrypoint·Python·권한에 대한 사람의 명시 답변을 받는다.
   이미지 digest/Python 3.12.15는 과거 검토 메타데이터이며 현재 이미지 실행 증거가 아니다.
5. `/review`, `/confirm`, `/preview`, 별도 PACKAGE 승인 후 `/save`를 수행한다.
6. 종료 후 동일 설정으로 `--resume`, `/resume`, `/questions`만 확인한다.
   이전 저장 승인과 LLM 전송 승인을 재사용하지 않는다.

## 예산·승인

gpt-5.4-mini, POST /v1/responses, 최대 2회, 각 512 출력 토큰·30초.
요청 16KiB/응답 64KiB, 세션 300초·30,000 토큰 예약 한도, 로컬 Tool 최대 12회.
전체 계획 비용 $0.62, 기존 가격 증거 기반 보수적 토큰 비용 추정 $0.604608.
실제 청구 상한 보장은 아니며 사용량이 없으면 비용은 UNKNOWN이다.
가격은 이번 단계에 온라인 재조회하지 않았다. 실행 전 재검증한다.

새 명시적 비용 부담·합성 데이터 전송 승인 및 요청별 CONNECT 승인이 필요하다.
검토 파일은 실행 권한이 아니다. Tool과 저장도 별도 승인을 받는다.
키는 실행 시점에만 로드하고 이번 준비에서는 접근하지 않았다.
전체 Agent 코드·Credential을 보내지 않는다. 재시도·Fallback·예상 외 호출은 금지한다.
예상된 후속 CONNECT 거부 이후 로컬 작업은 계속할 수 있지만 예상 밖 실패에서는 중단한다.

## 증거와 한계

Mock Transport와 실제 로컬 Analyzer/Generator/Builder/SQLite로 검증했다.
Function Calling, Structured Output, 후보 확인, 미리보기/저장, CLI 재시작을 포함한다.
실제 API·Agent·Docker 실행은 0회다. 기존 합성 Live 성공 3건을 통합 Live 성공으로 승격하지 않는다.
Phase 6A BLOCKED / INCONCLUSIVE 유지.
