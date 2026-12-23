# Phase 6A — Source Wheel 준비와 설치 정책

후속 상태: 아래 초기 단계는 보존된 과거 기록이다. 실행 어댑터·격리 강제·파일명/출처 연결은 [Secure Build 실행 기반](PHASE6A_SECURE_BUILD.md)을 따른다. 이후 v5에서 SOC/SDK Wheel 4개가 실제 생성됐고 Python 3.12.14 Docker의 제한된 Setuptools 시작 진단이 PASS했다. 최신 정책·설치 차단은 마지막 항목을 따른다. 실제 독립 환경 설치와 SOC 실행은 미실행이다.

2026-10-15. 이 단계는 **정적 준비·승인 계약·검증기**만 제공한다. 실제 소스 빌드, 패키지 설치, Docker 빌드, Agent import/실행, 추론, 다운로드는 수행하지 않았다. Phase 6A는 INCONCLUSIVE다. 과거 진단과 다운로드 증거는 변경하지 않는다.

## Porting 경계

- `contracts/wheel_build.py`: 전체 소스 inventory digest, 고정 Backend/도구 해시, Python/태그, 명령·권한·예산, 정확한 계획 승인, 산출물/실패, 설치 준비 계약.
- `SourceWheelBuilder.plan` / `PortingManager.plan_source_wheel`: 안전한 src-layout과 정적인 uv_build 선언만 지원한다. 소스 파일의 추가·삭제·변조·symlink, 도구·Backend 해시/태그, 원본과 출력 경로 중첩을 검사한다. source tree 전체 inventory와 AgentAnalyzer의 analyzed-files hash는 다른 지문이다.
- 명령은 고정된 uv venv → backend만 hash-pinned offline install → 고정 PEP 517 Wheel hook으로 구성하며 Shell을 사용하지 않는다. source/Backend 사본은 read-only, 쓰기는 새 candidate의 임시/캐시/결과 경로만 허용하는 **미래 sandbox 내부 명령**이다. 원본 source/기존 환경에서 실행하는 명령이 아니다.
- `SourceBuildBudget`: 계획 전체의 wall timeout, CPU seconds, 주소 공간, 프로세스 수, 파일 수·소스·출력 용량, 1회 상한. 기본 120초/CPU 60초/주소 공간 2GiB/출력 128MiB다. 주소 공간 제한은 RSS 실측값이 아니다. 현재 실행 어댑터, cgroup·디스크 quota·프로세스 그룹 종료·예산 소비 ledger·sandbox staging/cleanup은 구현하지 않았다. venv/환경변수만으로 네트워크·파일시스템·자원 격리를 주장하지 않는다. 계획에는 항상 `BUILD_EXECUTION_ADAPTER_NOT_IMPLEMENTED`가 남고 실행 메서드는 없다.
- `SourceBuildApproval`: operator/만료/semantic plan hash에 묶인 한 소스의 빌드만 표현한다. 현재 자료는 승인 요청 준비이며 실행 승인이 아니다. 실행 어댑터·격리/자원 강제가 준비되면 최종 명령과 승인 hash를 다시 확정해야 한다.
- `verify_artifact`는 외부에서 제공된 파일을 읽기 전용으로 검사한다. `verify_result`는 추가로 계획 승인/시간 예산을 검사한다. 전체 src payload의 파일 집합·해시, 코드가 들어갈 수 있는 dist-info 파일, project metadata, entry point, 태그를 검사하며 원본에 없는 코드/진입점은 거절한다. 이 검사 성공은 실제 빌드를 실행했다는 증거가 아니다. 지원하지 않는 생성 파일/layout도 거절한다.
- `record_failure`는 코드만 기록하고 원본을 덮어쓰지 않는다. 원본 재검증 실패나 중단은 UNKNOWN이다. fsync/exclusive publication은 기존 어댑터를 재사용한다. 실제 빌드가 없으므로 실행 실패·복구는 단위 Fixture 경계만 검증했다.

## .pth 정책

`analyze_wheel_pth`는 고정 archive hash/size에 대해 최대 64KiB의 .pth를 UTF-8 정적 분석한다. Python site의 실제 규칙대로 import-space/tab 시작 줄을 실행 코드로 구분하고, 경로 줄·외부 경로·구문 오류를 표시한다. 코드나 환경변수 값은 분석 계약에 복사하지 않는다. 최상위 `.dist-info`만 배포본 metadata로 검사하며 vendored metadata를 경쟁 배포본으로 세지 않는다. sitecustomize/usercustomize 등의 기존 거부는 유지한다.

기본값은 모든 .pth 거부다. 예외를 활성화하려면 다음이 모두 필요하다.

1. 만료되지 않은 `PthExceptionApproval`: 배포본·버전·Wheel SHA·파일 경로/SHA·정적 분석 SHA·환경 지문·허용 효과·위험에 대한 명시적 APPROVE.
2. 별도로 승인된 격리 시작 검증에서 신뢰된 observer가 제공한 `PthStartupValidation`: 같은 승인 ID/파일/Wheel/환경, 실행 ID, 실제 보고서 hash/reference 및 PASS.

환경 지문은 예외/검증 기록 자체를 제외한 전체 EnvironmentSpecification의 semantic hash다. 예외가 추가돼도 순환 참조가 없고 Python/Target/설정/다른 의존성이 바뀌면 재검증해야 한다. 계약은 신뢰된 운영자/observer 경계의 입력이며 Agent 출력은 승인이나 측정 증거가 아니다. 인증/서명 검증은 별도 보안 경계의 책임이다. 시작 검증 실행기 자체는 이번에 구현하지 않았다.

Setuptools 84.0.0의 `distutils-precedence.pth`는 기본 local 설정에서 `_distutils_hack.add_shim()`을 호출해 sys.meta_path의 import 동작을 변경한다. `-I`는 site 처리를 끄지 않는다. 파일/환경변수 조작, Wheel 재작성, -S 사용으로 우회하지 않았으며 **실제 Setuptools 예외/시작 검증은 0개**다. 테스트의 승인/PASS는 명시적인 주입 Fixture이며 실제 안전성 검증이 아니다.

## 배포 출처

`DistributionSourceApproval`은 HTTPS exact URL·파일명·크기·archive SHA·metadata SHA·태그·operator/만료에 묶인다. download-r2.pytorch.org는 이런 정확한 승인이 있을 때만 provenance로 표현한다. host 전체 허용, mirror URL 교체, source_url 생략, redirect 허용은 제공하지 않는다. 기존 official provenance 핀의 직렬화/공개 API는 유지하며 새 필드가 없을 때 과거 semantic hash도 유지한다.

`validate_distribution_request`는 URL/GET/redirect=0/만료를 검사할 뿐 네트워크 요청을 하지 않는다. `inspect_wheel(expected=...)`는 실제 archive size/hash, 최상위 metadata hash/identity, filename/WHEEL tag를 재검증하고 승인된 원본 URL을 결과에서 보존한다. `%2B` local-version URL을 정확히 decode해 파일명을 판단하되 승인 URL 문자열 자체는 재작성하지 않는다. 설치 명세의 ProvisionApproval은 여전히 별도로 필요하다.

## 설치 준비

`PortingManager.installation_readiness`는 READY/BLOCKED/UNKNOWN을 구분한다. Wheel 전체 집합/실제 metadata의 marker·extras·버전 폐쇄성, strict WHEEL 태그/Requires-Python, source-bound artifact 재검증, .pth 승인·시작 증거, 실제 ABI 관측, 고정 도구/원본/모델 해시, private managed root·원본과의 분리를 확인한다. 필요한 자료가 없으면 UNKNOWN, 누락·정책 거절은 BLOCKED다. READY는 정적 설치 준비이며 설치/추론 성공이 아니다. 이미 있는 EnvironmentBuilder의 승인·copy·예산·source/model 전후 검사·실패 cleanup은 유지한다. 설치 뒤에도 검증 사본의 해시를 확인하고 바뀌었으면 Python 시작 전에 실패한다.

기존 호출 API는 변경 없이 유지하며, 이번에 실제 설치는 호출하지 않았다. 역사적 fixture/archive의 WHEEL 누락을 허용하던 기본 검사도 유지하지만 신규 expected-pinned 설치 준비/소스 결과 검사는 WHEEL을 요구한다.

## SOC 적용 결과와 미완료

별도 ignored 산출물은 `artifacts/phase6a-wheel-builder-readiness-20261015/`다. 네 소스 계획, 정확한 내부 명령/권한/예산·도구 hash를 담은 `source-build-execution-review.json`, 아직 승인되지 않은 Torch exact source 제안, .pth 거절 보고서, 설치 준비 보고서를 저장했다. 기존 35개 registry Wheel/39개 정적 의존성 SATISFIABLE 기록을 설치 성공으로 승계하지 않는다.

실제 판정은 **BLOCKED**다. 소스 Wheel 4개 미빌드, Torch exact source 승인 미확정, Setuptools .pth 거절, ABI 미검증이 남는다. 추가로 실제 검사에서 `pydantic-settings`의 `pydantic_settings/sources/providers/secrets.py`가 기존 private 파일명 거부와 충돌했다. 이를 단순히 안전한 코드라고 간주해 자동 허용하거나 privacy 규칙을 완화하지 않았다. 별도 내용·정확한 배포/파일 범위에 대한 정책 검토가 필요하다.

다음 단계는 실행 어댑터의 sandbox·자원 강제/종료/기록 준비와 정확한 소스 빌드 승인 확정이다. Wheel 빌드 후 새 hash·소스 바인딩을 검증하고, 출처/.pth/private-name 문제를 해결한 다음 Native 설치와 Docker 빌드를 각각 승인받는다. 실제 SOC import·모델·기능/정책·Native/Container 동등성은 계속 별도 승인/검증 단계다.

## 이번 단계 검사 결과

변경 전 전체 pytest는 490 passed, 16 skipped였다. 신규 오프라인 검증 47개를 포함한 최종 전체 결과는 **537 passed, 16 skipped / 13.48초**다. 첫 전체 회귀에서 신규 expected 인자와 기존 source dictionary의 변수명 충돌 1건을 발견해 수정했고, 그 실패 기록과 최종 통과 로그를 모두 보존했다. Ruff lint, Ruff format --check(96 files), git diff --check도 통과했다. Docker 16개는 명시적 실행 승인이 없어 skip했으며 실제 빌드/설치·startup·SOC 증거로 합산하지 않는다.

실행은 이 프로젝트 `.venv/bin/python -B -m pytest -q -p no:cacheprovider`(plugin 자동 로딩 차단, 새 짧은 전용 임시 경로), `.venv/bin/ruff check --no-cache .`, `.venv/bin/ruff format --check --no-cache .`, `git diff --check`로 수행했다. source/모델/과거 기록과 별도 프로젝트를 수정하거나 Git stage/commit/push하지 않았다. 기존 WIP는 변경 전에 private artifact에 백업했고 이번 변경분만 별도 diff로 남겼다.

## 독립 SOC 환경 설치 준비 — 2026-10-15

외부 Wheel 35개와 v5 실제 source-bound Wheel 4개를 원본 archive에서 다시 검증했다.
39개 모두 크기·SHA-256·최상위 METADATA·내부 WHEEL 태그와 Python 3.12.14/Linux
x86_64 조건이 일치한다. 실제 Wheel의 Requires-Python/Requires-Dist/Marker/Extra로
재계산한 그래프는 **SATISFIABLE**, 기존 버전 선택 및 외부 metadata 차이는 없다.
XGBoost의 Linux NCCL 요구는 유지하므로 CPU 중심 구성이 GPU 라이브러리 없는 구성을
뜻하지 않는다. 소스 4개 미빌드 및 pydantic-settings 파일명 문제는 과거 기록이며,
이번에는 source-bound 결과와 개선된 기존 검사기로 확인했다.

`audit_wheel`은 기존 archive/path/hash/metadata/tag 검사를 재사용하되, 실행형 hook과
내용 정책 거절을 **설치 권한 없이** 관측한다. `WheelAudit.installation_authorized`는
항상 false다. 설치 경로의 `inspect_wheel`은 여전히 거절하고 별도 승인/시작 증거를
요구한다. 무결성이 맞는 것과 설치 정책이 통과한 것을 구분하기 위한 읽기 전용 API다.
정책 거절에는 member 참조만 남기며 의심 문자열·Credential 값은 기록하지 않는다.

현재 정적 설치 판정은 **BLOCKED**다. 39개 archive 무결성과 별개로 정책 통과는 35개다.

- pandas의 테스트 파일 1개, pydantic/networks.py, scikit-learn의 표현/테스트 파일 2개가
  기존 Credential 패턴에 걸린다. 실제 비밀인지 문서/Fixture 문자열인지 이 결과만으로
  단정하지 않는다. member hash/패턴 위치를 보존하고 정책을 완화하거나 원본을 재포장하지 않는다.
- Setuptools 84.0.0의 151바이트 distutils-precedence.pth는 기본 설정에서
  `_distutils_hack.add_shim()`을 호출한다. 예상 효과는 sys.meta_path에
  `_distutils_hack.DistutilsMetaFinder` 1개 추가다. Python 3.12.14의 선언·구문 조건은
  맞지만 실제 hook, distutils 동작과 native ABI는 미검증이다.
- 기존 NativeProvisioningRuntime의 uv offline/venv 분리는 OS 격리가 아니다.
  실제 설치 전 외부 network/filesystem/resource 강제 어댑터 검증과 별도 승인이 필요하다.

새 명세·requirements.lock·Wheel/모델 지문·단계별 검증 계획과 승인 제안은 ignored
`artifacts/phase6a-installation-readiness-20261015/`에 있다. Python은 고정된 base
3.12.14이며 기존 SOC/ML site-packages를 참조하지 않는다. 설치 입력 wheelhouse와
candidate를 분리하고 원본을 변경하지 않는다. archive 합계는 582,722,334바이트,
ZIP 선언 해제량은 1,421,423,795바이트다. 설치 전용 6GiB는 복사·캐시·임시 공간을 포함한
제안 예산이며 실측 설치 크기가 아니다. 실행 RAM 요구량 역시 UNKNOWN이다.
계획은 1회/600초, 고정 버전/hash, uv offline/no-index/no-build/no-deps/require-hashes다.
실패 시 소유한 새 candidate만 정리하고 이전 환경을 보존한다. filesystem과 Receipt를
하나의 원자 트랜잭션으로 주장하지 않으며, 중단·정리 불확실은 UNKNOWN/재시도 금지다.

최소 다음 실행 제안은 Python 3.12.14의 **단일 Setuptools hook 진단**이다. 정확한 Wheel,
pth/모듈·observer/launcher·도구/BPF·base Python 파일 hash와 명령을 별도 검토 파일에
묶었다. bwrap의 최소 readonly runtime/input, 별도 network/PID namespace, seccomp,
NNP/비특권·기한·rlimit probe를 먼저 확인한 뒤에만 명시적 site.addsitedir를 1회 수행하는
미실행 제안이다. 실제 sandbox 강제는 아직 검증하지 않았다. 제안 launcher는 설치 실행기가
아니며 주소 공간/NPROC rlimit을 RAM 실측이나 cgroup 예약이라고 표시하지 않는다.
이 한 Wheel의 diagnostic fingerprint는 최종 39개 installed 환경 지문과 다르므로,
향후 PASS라도 설치 승인/시작 증거로 자동 재사용할 수 없다. 활성 예외/승인은 만들지 않았다.

이번 전체 회귀는 **576 passed, 28 skipped**다. 새 6개 오프라인 사례는 audit와 설치 권한의
분리, hash/metadata/tag/path 검증, 내용 노출 없이 거절 유지, 설치 경로의 기본 차단을
검증한다. 실제 설치·hook 실행·SOC/모델·Docker 실행은 하지 않았다. Phase 6A는
**INCONCLUSIVE**이며 Native/Container 기능 동등성을 승계하지 않는다.

## 최종 설치 정책과 오프라인 uv 계획 — 2026-10-15

39개 Wheel의 원본 무결성과 실제 metadata/tag·의존성을 정적으로 재검증한다.
설치 권한과 원본 검증을 구분하며 원본 Wheel을 다시 포장하거나 소스/모델을 편집하지 않는다.
`PortingManager.prepare_offline_installation`은 기존 `EnvironmentBuilder`와 Wheel 검사기를
사용해 **계획만** 만든다. 실제 설치 Adapter는 아직 없으며 `executor_implemented=false`,
`execute_authorized=false`다. 기존 NativeProvisioningRuntime의 offline 환경변수를
OS Sandbox 증거로 사용하지 않는다. 이 단계에서는 실제 설치·컨테이너·Hook을 실행하지 않는다.

`CredentialContentReview`는 배포본·버전·Wheel/내부 파일 hash, 기존 zero-based 규칙 ID,
매치 위치와 값 대신 span hash, scanner 구현 hash, 판정·근거에 묶인다. 이 기록은 권한이 아니다.
별도의 `CredentialContentApproval`은 명시적인 승인자·만료·review hash·최종 환경 지문을
요구한다. FALSE_POSITIVE로 검토된 **정확한 파일과 매치 전체**만 예외 후보가 되며,
UNKNOWN/CONFIRMED_SECRET, 다른 환경·파일·Wheel·규칙·위치·내용·만료·중복 승인은 거절한다.
정적 결과에서 승인을 자동 발급하지 않는다. 원래 전역 Credential 검사 및 `.pth` 기본 거부는
그대로이며 내용 예외로 startup 승인을 우회할 수 없다. 인증·폐기 확인은 신뢰된 승인 경계의
책임이며 이 계약이 운영자 인증이나 별도의 보안 Agent를 구현하지 않는다.

정확한 원본 파일의 AST·기존 매치 위치/hash를 다시 확인했다. pandas 테스트 1개와
scikit-learn 렌더러/테스트 2개는 기존 오탐 근거가 유지된다. pydantic의 11개 매치는
docstring이지만 일부 문자열의 불확실성이 남아 UNKNOWN이며 예외를 제안 승인하지 않는다.
그 밖의 세 파일도 승인 없는 상태에서는 차단된다. 새 빈 정책 필드는 직렬화에서 제외해
과거 EnvironmentSpecification과 hash의 하위 호환성을 유지한다.

`StartupDiagnosticBinding`은 승인 review, Runtime manifest, 공유 라이브러리 manifest,
Wheel/Hook·Driver, 이미지 ID, 실제 Receipt·관찰 보고서 hash를 연결한다. 실제 진단의
Runtime 지문은 `96d0fd8fb77cb6ae1b84631b2c1c150baed0ed2ba08a9ba2fe90b1bcc12f9cec`다.
이는 **한 번의 explicit site.addsitedir** 증거다. 39개 최종 Native 환경 지문과 다르므로
만료된 진단 승인을 복원하거나 설치 `.pth` 예외/자연 시작 PASS로 승격하지 않는다.
정책 hash는 순환 참조 방지를 위해 승인·검토·시작 증거를 제외하되 실제 환경 구성 전체를
포함하며, 전체 실행 승인은 그 기록까지 포함한 정확한 설치 명세/계획 hash에 묶어야 한다.

설치 제안은 Python 3.12.14, 39개 고정 버전/hash, uv offline/no-index/no-build/no-deps/
require-hashes, 상속하지 않는 환경변수 목록과 고정 argv를 사용한다. 기존 SOC/ML
site-packages를 연결하지 않는다. Native venv는 고정된 **bare base Python**을 사용하며
자체 site-packages를 갖는다. 이 방식은 Python Runtime/호스트 libc가 완전히 독립된 VM이나
다른 호스트로 이동 가능한 패키지를 의미하지 않는다. Sandbox에서는 manifest의 Runtime
사본만 동일한 절대 prefix에 RO bind하고 고정 loader/공유 라이브러리와 uv 사본도 RO로 제공한다.
venv 절대경로는 candidate/output/venv로 유지하고 완성된 venv 디렉터리를 rename하지 않는다.
검증된 Receipt 이후 active pointer만 원자적으로 발행하는 후속 실행 설계다.

기존 고정 Docker Sandbox의 network none, RO root, nonroot10001, cap-drop ALL,
NNP·CPU/RAM/PID/Timeout을 계획에 유지한다. 원본 소스/모델은 RO이며 candidate 전체를
RW로 중복 노출하지 않는다. 공유 User Namespace는 알려진 제약이다. 기본 strict 계획은
차단하고, shared-userns 제안은 새 명시적 정책 승인 없이는 사용할 수 없다.

**아직 해결되지 않은 설치 실행 조건**이 있다. UID1000 소유 private host 출력과 guest10001의
영속 쓰기/정리 권한을 실제로 검증해야 한다. 필요한 좁은 ACL·export 방식을 별도 검토해야 하며
world-writable 디렉터리·sudo/chown·권한 자동 완화로 우회하지 않는다. 6GiB 제안 디스크
예산/현재 free space는 quota 강제 증거가 아니다. 설치 RAM 요구량과 uv ABI도 UNKNOWN이다.
uv venv가 생성할 수 있는 `_virtualenv.pth` 등 scaffolding의 실제 목록·시작 효과를 고정해야 하며
이를 확인하기 전 자연 Python 시작을 실행할 수 없다. 실패 시 실행 종료/컨테이너 부재를 확인한
후 소유한 candidate만 정리하고 원본·이전 정상 환경·Receipt는 보존한다. 정리 불확실은 UNKNOWN,
자동 재시도는 금지다. 기존 Fake runtime 회귀는 정리 계약을 검증하며 실제 설치 Sandbox 성공은 아니다.

최신 검토·세 파일의 **미승인** 예외 초안·pydantic UNKNOWN·strict/shared 설치 계획·명령·자원·
복구·Receipt 요구사항은 ignored `artifacts/phase6a-final-install-policy-20261015/`에 저장한다.
`installation-approval-draft-BLOCKED.json`은 차단 사유를 포함한 초안이며 실행 가능한 승인이 아니다.
다음 최소 단계는 pydantic 불확실성의 정적 검토와 설치 전용 Sandbox Fixture/시작 inventory
검증 준비다. 실제 Fixture/39개 패키지 설치는 별도 승인을 받아야 한다. **설치는 BLOCKED**,
SOC 실제 독립 실행과 Native/Container 기능 동등성 전까지 **Phase 6A는 INCONCLUSIVE**다.

## 후속 설치 실행기 — Fixture 검증

위 최종 정책 준비 기록은 당시의 read-only 계획이다. 후속
[Secure Offline Installation Executor](PHASE6A_OFFLINE_INSTALLATION.md)는 별도 exact-plan
승인 아래 Docker tmpfs에서 **테스트용 Wheel만** 설치하고 Manifest를 발행한다.
uv 생성 Hook은 실행하지 않고 격리하며, 패키지 `.pth` 및 미검토 설치 layout은 차단한다.
39개 SOC 환경 설치·영속 전환·기능 동등성은 여전히 미검증이다. 과거 계획과 승인 기록은
변경하지 않으며 새로운 실행 envelope가 기존 blocker를 명시적으로 재평가한다.
