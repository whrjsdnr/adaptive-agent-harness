# Phase 6A — Secure Source Build Execution Foundation

2026-10-15. Secure Build Executor를 구현하고 **최소 Fixture만** 실제 로컬 Docker에서 검증했다. SOC/SDK 4개 빌드, 패키지 설치, 다운로드, 이미지 빌드/배포, SOC 실행·추론은 수행하지 않았다. 독립 SOC 실행과 Native/Container 동등성은 미검증이며 **Phase 6A는 INCONCLUSIVE**다.

## 실행 경계

`SourceWheelBuilder`의 소스 inventory, 고정 Backend/도구 해시, 산출물 검증을 재사용한다. `SecureSourceBuildExecutor.prepare`는 기존 정적 계획에 `SecureSourceBuildPlan`을 덧붙인다. `PortingManager.prepare_secure_source_build` / `execute_source_wheel`이 외부 경계다. 과거 계약과 기록은 그대로 읽을 수 있다. 과거 계획의 `execute_implemented=false`와 uv venv/pip 명령은 역사적 계획이며 실행하지 않는다.

실제 경로는 승인된 uv_build Wheel에서 해시를 검증한 **native uv-build 실행 파일 하나**를 꺼내 사본에 두고, 컨테이너에서 `/backend/uv-build build-wheel /output`을 실행한다. Backend 설치나 host Python import는 없다. 지원 범위는 기존 검증기의 src-layout, 정적 uv_build 프로젝트다. 일반 PEP 517 플러그인이나 임의 명령 실행기는 아니다.

`SourceBuildApproval`은 운영자·만료와 **보안 실행 envelope 전체의 semantic hash**에 묶인다. 소스/Backend/도구/실행 구현 hash, 이미지 ID, 명령, 예산을 실행 직전 다시 확인한다. private managed root에 exclusive+fsync 시작 기록을 남기며, 같은 승인으로 실패·중단·동시 요청을 재실행하지 않는다. 승인자 인증·서명은 기존 신뢰된 상위 경계의 책임이며 문자열 자체가 인증을 구현하지 않는다.

## 실제 강제와 실패 처리

- 이미 존재하는 고정 image ID와 해시가 고정된 Docker CLI, 로컬 Unix socket만 사용한다. pull/build/push는 없다. Docker 제어 권한은 신뢰된 호스트 프로세스에만 있으며 guest에 socket을 노출하지 않는다.
- Linux x86_64, cgroup v2, builtin seccomp, 호스트 자원 용량과 Docker inspect 설정을 검사한다. 확인되지 않는 환경은 거부한다.
- uid/gid `10001:10001`, cap-drop ALL, no-new-privileges, read-only rootfs, source/Backend/고정 driver 사본의 read-only bind, network none, IPC none을 강제한다.
- 쓰기는 크기가 제한된 `/output` tmpfs만 제공한다. noexec/nosuid/nodev이며 임시 파일도 `/output/tmp`다. `/tmp`는 읽기 전용이고 공유 메모리는 없거나 쓰기 불가여야 한다. 일반적인 `/dev/null` 등 장치 I/O는 파일 산출물 저장 공간이 아니다.
- CPU quota, RAM=swap 상한(추가 swap 0), PID, CPU seconds, 파일 크기 제한을 적용한다. 고정 driver가 RLIMIT_AS의 soft/hard를 내려 native Backend에 상속한다. Docker CLI가 지원하지 않는 `--ulimit as`에 의존하지 않는다.
- Backend 전 고정 Python `-I -B -S` driver가 실제 UID/capabilities/NNP/cgroup/rlimit/RO 쓰기 거부/출력 쓰기/인터페이스/네트워크 불가를 검사한다. 한 항목이라도 실패하면 Backend를 시작하지 않는다. TEST-NET 주소 연결 시도는 격리 내부에서 도달 불가여야 하며 외부 서비스 요청이 아니다.
- timeout 때 attach 프로세스를 종료하고 고유 이름 컨테이너를 강제 제거해 자식 프로세스 namespace와 tmpfs를 정리한다. 삭제 후 부재를 확인한다. 제어·정리 명령에는 별도의 제한 시간이 있어 전체 API 경과 시간은 실행 예산에 정리 유예(최대 약 20초 및 제어 명령 시간)가 더해질 수 있다.
- stdout/stderr는 각각 최대 64KiB로 수집하고 알려진 Credential 형식이 보이면 전체 해당 로그를 숨긴다. 종료 코드·timeout·cgroup OOM 증거를 기록한다. exit 137만으로 OOM을 단정하지 않는다.
- 산출물은 제한된 응답으로 가져와 기존 소스-bound Wheel 검사기로 파일 집합·원본 코드 hash·metadata/태그를 재검증한 뒤 공개한다. 비정상 코드·변조·예산 초과는 FAILED, 원본 변화·정리 불확실은 UNKNOWN이다. 최종 receipt 쓰기 실패 시 artifact를 철회하고 시작 기록을 남긴다. 자동 재시도는 없다.

Docker는 host kernel을 공유한다. 악의적 빌드 코드의 kernel 취약점 방어, 관리자/동일 UID 호스트 프로세스 공격, 임의 백엔드의 의미적 안전성은 증명하지 않는다. 원본 fd/hash 검사와 private RO 사본은 경로 교체 영향을 줄이지만 신뢰된 호스트 운영자 경계를 대체하지 않는다.

## 파일명과 민감정보

`.env*`, Credential 데이터 파일, 개인키·인증서, 관리/가상환경 디렉터리와 경로 탈출은 계속 차단한다. `secrets.py`, `credentials.pyi`, `tokenizer.h`처럼 유효한 소스 모듈/헤더 이름은 파일명만으로 거절하지 않는다. 소스·Wheel의 텍스트 내용은 별도로 검사한다.

Python은 실행하지 않고 tokenize해 식별자 표현식과 literal/comment를 구분한다. 예를 들어 `token = compute_some_graph_effect_token()`을 저장된 토큰으로 판정하지 않지만 문자열 Credential, private key, 알려진 API Key 형식은 거부한다. 설정/로그 및 다른 언어의 검사는 더 엄격한 기존 패턴을 유지한다. 정적 검사는 인코딩·분할·난독화·알려지지 않은 비밀 형식이나 바이너리 내부 비밀을 완전하게 찾지 못하며 오탐도 가능하다. 승인 manifest와 운영자 검토를 대체하지 않는다.

SOC 원본의 테스트 Fixture에는 Credential 모양의 합성 문자열이 있다. 이를 허용 목록으로 우회하지 않는다. 제안 빌드 manifest는 **모든 원본 src 파일과 필요한 root metadata/readme의 동일 바이트 사본**을 사용하고 배포하지 않는 테스트를 제외한다. 제외 목록·전체 원본 inventory·새 manifest hash를 승인 자료에 명시한다. 원본 소스나 테스트를 편집하지 않았으며 이 새 범위도 아직 미승인이다.

## .pth와 출처

`.pth` 기본 거부, 정적 분석, Wheel/내용/분석/runtime hash에 묶인 예외 승인을 유지한다. 새 `PthStartupValidator`는 별도의 정확한 trial 승인 후 격리를 먼저 검사하고 선택한 한 Wheel의 `.pth`를 실행한다. `sys.meta_path` 추가/삭제와 오류를 실제로 관측해 미리 정한 기대값과 비교한다. 이 제한된 효과 관측은 모든 동작의 안전성 증명이 아니다. 한 Wheel Docker trial 지문은 Native 설치 환경 지문과 다르므로 Native 설치 승인 증거로 재사용할 수 없다.

실제 실행한 것은 테스트용 Finder hook뿐이다. **Setuptools의 실제 distutils-precedence.pth는 승인·시작 검증하지 않았으며 여전히 차단된다.** `-S`는 승인 전 driver의 자동 시작 코드를 막는 수단이고 실제 설치 정책을 우회하는 수단이 아니다.

Torch CPU CDN의 기존 정확한 승인/완료 receipt를 로컬 archive·metadata·태그와 다시 결합한다. HTTPS exact URL, 파일명, 크기, archive/metadata SHA를 보존한다. `AcquiredDistributionEvidence`는 **이미 완료된 다운로드의 provenance**이며 새 네트워크 권한이 아니다. `validate_distribution_request`는 이를 새 다운로드 승인으로 받지 않는다. host 전체 허용, redirect, URL 교체, 추가 요청은 없다.

## 검증과 다음 승인

기본 `pytest`는 네트워크·subprocess를 막고 Docker 테스트를 skip한다. 실제 격리는 다음 옵션으로 **최소 Fixture만** 실행한다.

```text
.venv/bin/python -m pytest tests/integration/test_secure_build_sandbox.py --run-build-sandbox
```

기존 `--run-docker` 테스트와 구분한다. Fixture Backend는 손으로 만든 최소 빌더이며 실제 uv_build/SOC 빌드 성공을 뜻하지 않는다. 실제 성공 Wheel 생성, 원본 쓰기/네트워크 거부, PID/CPU/RAM 강제, timeout 자식 정리, 실패 코드/민감 로그 처리, Wheel 변조, 승인된 Fixture .pth, probe 실패 시 Backend 미시작을 검증한다.

고정 로컬 이미지 supervisor는 **Python 3.12.15**, host/evaluation 목표는 **3.12.14**다. 검사에서 이 차이를 숨기거나 완화하지 않는다. native uv-build의 패키징 결과와 실제 Python ABI/기능 호환성은 후속 실행에서 별도 확인해야 한다.

새 증거와 네 소스의 정확한 최종 실행 승인 요청은 ignored `artifacts/phase6a-secure-build-20261015/`에 저장한다. 기존 증거는 보존한다. 4개 소스 Wheel 미빌드, Setuptools 시작 정책 미승인, Native ABI/설치·추론 미검증 때문에 SOC 설치 준비는 **BLOCKED**다. 각 빌드 승인 이후에도 설치·모델 로딩·추론·Container 동등성 승인은 따로 필요하다. 이번에는 commit/push하지 않는다.

## 후속 staging 권한 수정 — 2026-10-15

앞의 Foundation 검증 뒤 승인된 실제 빌드는 첫 SOC 패키지에서 실패했다. Container
Python이 `/driver/runner.py`를 열 때 EACCES로 종료했고 Backend는 시작되지 않았다.
나머지 세 패키지는 실행하지 않았다. 기존 Receipt와 소비된 승인은 그대로 보존한다.
이는 Foundation Fixture 성공과 별개이며 실제 SOC Wheel 성공으로 해석하지 않는다.

원인은 실행 래퍼의 `umask 0077`이었다. `mkdir(mode=0755)`만으로는 이를 우회하지
못해 Driver/Source/Backend와 중첩 Source 디렉터리가 실제로 `0700`이 되었고, 호스트
UID 1000과 다른 Container UID 10001은 탐색할 수 없었다. 수정 전 최소 Docker Fixture로
이 모드와 동일 EACCES/Backend 미시작/컨테이너 정리를 재현했다.

`create_staging_directory`는 소유자가 일치하는 private attempt 안의 `source`, `backend`,
`driver` 하위 사본에만 명시적으로 `0755`를 적용한다. 디렉터리 fd와 O_NOFOLLOW를 사용해
symlink를 따라 원본 권한을 바꾸지 않으며 traversal과 다른 하위 영역을 거절한다.
호출자의 umask를 변경하지 않는다. 관리/attempt 부모는 계속 `0700`, 사본의 일반 파일은
`0444`, Backend 실행 파일은 `0555`다. 호스트의 다른 UID에는 private 부모가 접근을 막고,
guest에는 승인된 세 입력 디렉터리만 read-only bind로 제공한다. 동일 helper를 사용하는
명시적 Fixture .pth trial도 수정하지만 실제 Setuptools .pth 승인 정책은 바꾸지 않는다.
Driver는 읽기·탐색·Backend 실행 가능 여부도 검사한 후 기존 격리 probe를 수행한다.

수정 후 모든 build-sandbox Fixture를 `umask 0077`로 실행해 **12 passed**를 확인했다.
여기에는 실제 빌드 승인과 동일한 1 CPU / 512 MiB / 16 PID / 120초 상한의 최소 Fixture,
성공·실패·변조·민감 로그·CPU/PID 강제·OOM·Timeout 자식 정리·probe 실패·Fixture .pth가
포함된다. OOM Fixture의 RAM은 실패 유도용 128 MiB이며, 설정 한도와 실제 workload
사용량은 구분한다. 실제 SOC/SDK 빌드·설치·추론과 Native/Container 동등성은 미실행이다.

수정 전후 증거 및 전체 회귀 결과는 ignored
`artifacts/phase6a-staging-permissions-20261015/`에 별도로 저장한다. 변경된 실행 구현 hash에
묶인 `source-build-approval-request.v5.json`과 네 신규 계획은 **새 승인 필요** 상태다.
각 계획은 새로운 private output 경로와 한 번의 시도만 사용한다. 이전 v4 승인·실패 기록을
수정하거나 재사용하지 않는다. SOC 기준 커밋 e7ffeb957b1ec4baf9ef7d42f1130278f6a4245b와
원본/Backend/모델 바이트는 유지한다. **Phase 6A는 INCONCLUSIVE**, 설치 준비는 BLOCKED다.

## 후속 Setuptools 관찰기 읽기 경계 — 2026-10-15

별도 승인된 Python 3.12.14 Docker 진단에서는 Runtime 3,004개 파일, 공유 라이브러리
8개, 실제 로딩 파일 해시와 격리 사전검사 40개가 통과했다. 이후 `.pth` 처리 요청은
기존 관찰기의 `/input` 밖 읽기 거부로 실패했다. 원래 로그는 경로를 숨겼으므로 차단된
두 경로는 **UNKNOWN**이다. `site.addpackage`의 UTF-8-SIG 디코더 지연 로딩은 정적
코드에 근거한 유력 후보이며 확정 원인은 아니다. `_distutils_hack` 등록은 관찰되지 않았다.
이전 실패 Receipt·Driver·승인 자료는 그대로 보존한다.

새 stdlib-only `runtime/read_boundary.py`는 승인된 Runtime Manifest 바이트의 SHA-256을
확인하고 파일별 절대경로·내용 hash·크기와 별도로 고정한 Hook/Wheel 파일만 읽도록
검증한다. Manifest가 변경되면 기존 승인 fingerprint로 초기화할 수 없다. `/usr`, `/lib`,
전체 filesystem 허용은 없다. 디렉터리 열거는 Manifest 파일의 상위 디렉터리에만 허용하며
`/`는 제외한다. 모든 경로 구성요소를 directory fd와 O_NOFOLLOW로 열고 traversal,
symlink, regular file이 아닌 대상, hardlink(nlink != 1), writable mode, 내용 변조를 거부한다.
검증 전후 fd 상태를 비교하고 읽기·이벤트·로그 예산을 제한한다.

Manifest에 없는 bytecode cache는 읽지 않는다. 정확히 고정한 Python/Hook 소스의
부재한 CPython 3.12 cache 탐색만 DENY/ENOENT로 기록해 import의 source fallback을
허용한다. 실제로 존재하는 미승인 cache나 다른 거부는 성공 기준에서 제외할 수 없다.
Hook 실행 중 쓰기·프로세스·네트워크 금지와 `.pth` 기본 거부 정책은 유지한다.

각 기록은 정규화 경로, Manifest 일치, Runtime/Hook/Wheel 분류, 허용·거부 이유,
best-effort 호출 stack 분류와 검증기 자신의 읽기 결과를 담는다. 모르는 외부 경로는
민감정보가 들어갈 수 있어 원문 대신 경로 digest만 저장한다. 알려진 Manifest 경로와
고정 소스에서 유도된 cache 경로만 표시하며 파일 내용은 기록하지 않는다.

**CPython audit는 실행 전 요청 이벤트다.** 실제 후속 open/read 성공은 `null`로 남기며
검증기 자신의 descriptor 읽기 성공과 구분한다. 직접 `read_bytes`가 반환한 바이트는
동일 fd에서 검사한 결과다. Audit callback은 원래 CPython의 fd를 교체하지 않으므로
검사 이후 악의적인 호스트가 파일을 교체하는 race나 native syscall 전체를 보장하지
않는다. 고정 사본의 read-only bind·비특권 UID·신뢰된 호스트 경계가 필수다. 내부 검증
읽기에 한정한 thread-local 재진입 처리는 해시 검사의 재귀를 막으며, 모든 내부 syscall을
관찰했다는 증거가 아니다. 호출 stack 분류도 인증된 호출자 provenance가 아니다.

기존 DockerBuildSandbox·PthStartupValidator의 공개 API와 격리 설정은 변경하지 않는다.
외부 Runtime 진단은 별도 hash-bound Driver와 읽기 모듈을 사용하며 운영 설치 Adapter
통합 완료를 뜻하지 않는다. 새 Driver는 이전 40개 probe를 그대로 통과한 후에만 Hook을
시도한다. User Namespace가 필수라면 차단하고, 선택적인 새 승인에서만 공유 상태를
UNSUPPORTED로 명시한다. 기존 승인으로 실행할 수 없다.

기본 단위 Fixture는 실제 Setuptools 코드·전역 audit hook을 실행하지 않는다. 파일 접근
거부와 명시적 코덱 source import를 검사한다. 실제 CPython audit callback을 쓰는 최소
Docker Fixture는 다음 **별도 명시적 옵션**으로만 실행한다. 이 변경 단계에서는 실행하지
않았으며 image Python 3.12.15 Fixture 결과를 목표 3.12.14 증거로 승계하지 않는다.

```text
.venv/bin/python -B -m pytest tests/integration/test_observer_read_boundary.py --run-observer-fixture
```

새 Setuptools 시작 검토 파일은 ignored
`artifacts/phase6a-observer-read-boundary-20261015/docker-setuptools-startup-review.json`이다.
Runtime·Driver·읽기 모듈·Wheel·Hook·도구·이미지 ID·명령과 자원 예산을 새 지문에 묶는다.
이 단계에서는 복사·컨테이너·실제 Hook·설치·SOC 실행을 하지 않는다. Credential 차단
4개 파일 및 설치/ML ABI/기능 동등성은 미해결이며 **Phase 6A INCONCLUSIVE**, 설치
**BLOCKED**를 유지한다. 이전 문단들의 과거 단계 상태를 새 실행 성공으로 해석하지 않는다.
