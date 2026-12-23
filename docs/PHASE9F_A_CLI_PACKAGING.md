# Phase 9F-A — Personal CLI Packaging Readiness

이번 단계는 정적 패키징 준비와 Mock CLI 검증이다. 제품 Wheel 빌드·독립 설치·
Docker·실제 LLM/Agent 실행을 하지 않는다. INSTALLED_CLI_VERIFIED가 아니다.
Phase 6A BLOCKED / INCONCLUSIVE와 이전 승인/실패 기록을 유지한다.

## 소스 CLI와 설치 CLI

pyproject.toml의 `aah = adaptive_agent_harness.cli:main`, `__main__.py`, 대화형 CLI를
동일 패키지에 포함한다. 현재 소스 환경은 다음 명령으로 사용할 수 있다.

```bash
.venv/bin/python -m adaptive_agent_harness --help
.venv/bin/python -m adaptive_agent_harness chat --help
```

루트 `./aah`도 저장소 로컬 launcher이며 설치된 console_script의 증거가 아니다.
배포 Wheel을 독립 설치한 뒤에만 `aah`, `aah chat --project ./my-agent`를 설치 검증으로
판정한다. 이번 작업은 기존 .venv/Conda/SOC 환경을 변경하지 않는다.

## 새 Manifest와 빌드 계획

`examples/prepare_personal_cli_package.py`는 기존 deployment_audit, read_regular,
SourceWheelBuilder, SecureSourceBuildExecutor를 재사용한다. src의 모든 Python 모듈과
README/pyproject/uv.lock/requirements-build.lock/.gitignore를 독립 스냅샷으로 기록한다.
파일 해시·모드·소유권·크기·링크 검사와 예상 Wheel 모듈 목록을 남긴다. tests/docs/
examples/artifacts/가상환경/pycache는 제품 입력에서 제외한다. 알 수 없는 패키지 데이터는
조용히 제외하지 않고 거절한다. `.gitignore`는 기존 Hatchling 선택 의미를 보존한다.

Backend 5개의 고정 해시·METADATA·RECORD·의존성 검사는 기존 Hatchling Adapter를 사용한다.
Hatchling 1.27.0, Python 3.12.15, CPU1/RAM512MiB/PID16/180초, network none,
UID10001, read-only root/inputs, cap-drop ALL, no-new-privileges, 출력 tmpfs128MiB를 계획한다.
고정 Docker 이미지 ID는 기존 증거를 참조할 뿐 현재 존재/격리 성공을 새로 확인하지 않았다.

## 중요한 정책 차단

Trusted Product Build의 SOURCE_INVENTORY는 R4의 122개 파일에 고정되어 있다.
새 Phase 9E 소스는 이 집합과 다르며 prepare_product가 UNREVIEWED_PRODUCT_INPUT으로
거절한다. 일반 Hatchling 정적 계획 생성 성공은 Trusted 승인이 아니다.
이전 R5의 공유 User Namespace 예외를 새 입력에 상속하지 않는다.

최소 해결 조건은 새 Manifest를 검토한 별도 제품 신뢰 기준과 정책/구현 해시를 연결하고,
기존 R4·외부 Agent 경계를 보존한 회귀 후 새 실행 승인을 받는 것이다. 현재 보안 기본값,
기존 Manifest와 승인 파일은 변경하지 않는다. 차단된 계획에 실행 승인 토큰/만료를 발급하지 않는다.

## 설치 검토

빌드와 설치 자료를 분리한다. 제품 Wheel이 없으므로 설치 명령·Wheel 해시를 확정하지 않는다.
`install-review.blocked.json`의 command=null은 실행 가능한 placeholder가 아니다.
제품 Wheel 확보 후 파일명/크기/hash/METADATA/WHEEL/RECORD/aah entrypoint 및 전체 모듈을
검증하고, pyproject의 Pydantic/packaging 및 전이 의존성까지 정확한 오프라인 Wheel 집합을
고정해야 한다. Backend Wheel 5개가 제품 실행 의존성 전체를 의미하지 않는다.

설치는 독립 Sandbox 출력의 venv에만 수행하도록 새 승인을 준비한다. offline/no-index/
no-build/require-hashes, 고정 Python·설치 도구 해시, 기존 site-packages/PYTHONPATH 참조 금지,
소스 트리 밖 cwd, root/Wheel read-only, 네트워크 차단, 별도 출력·시간·디스크 한도를 검토한다.
설치 후 배포 메타데이터, RECORD, console_scripts, script shebang, sys.path를 검사한다.
`aah --help`, `aah chat --help`, `aah doctor`의 종료 코드/오류를 기록한다.
doctor의 Runtime BLOCKED/UNKNOWN은 설치 실패와 구분하며 실제 실행 가능성으로 승격하지 않는다.
실패 시 기존 환경은 불변이며 승인된 staging만 정리하고 로그/Receipt는 보존한다.

## 오프라인 사용자 흐름

기존 Mock 테스트에서 CLI 프로젝트 지정 → 정적 Hardware/Agent 분석 → 자연어 후보 →
확인 → 기존 Preparation/Compatibility/Harness/Porting → Docker Artifact Diff/해시 검토 →
별도 저장 승인 및 SQLite 재개를 검증한다. 실제 Provider 연결은 하지 않는다.
실제 설치/콘솔 스크립트/Runtime 격리 검증과 분리한다.

새 자료는 artifacts/phase9f-a-packaging-20261019/review-ready 아래에 생성한다.
완료 보고서는 같은 상위 디렉터리의 completion-report.json에 테스트/해시를 기록한다.

최신 스냅샷은 135개 파일(패키지 Python 모듈 130개)이다. 개발용 pytest/Ruff는
설치 대상 런타임 의존성과 분리되어 있으며 새 의존성을 추가하지 않았다.
README/Entry Point가 요구하는 모든 대화형 모듈을 포함하고, 설치 후 실제 CLI 검증은 보류한다.
초기 정적 준비 과정의 두 오류 로그와 스냅샷도 상위 artifacts 경로에 남겼다.
오류는 새 source inventory 해시 갱신 누락과 LocalWheel 보고서 직렬화였으며
해당 준비 스크립트만 수정했다. Backend·제품·컨테이너는 실행되지 않았다.
