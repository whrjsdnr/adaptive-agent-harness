# Phase 6A — 독립 환경 준비와 Harness 적응 경계

후속 제약 분석·설치 계획과 유효한 단일 승인 요청은 [의존성 보고서](PHASE6A_DEPENDENCIES.md)를 따른다. 아래 네 잠금 버전 차이는 그 자체로 모두 충돌인 것은 아니다. 후속 분석에서 NCCL의 전이 제약과 LiteRT/backport Python 상한을 구분했고 기존 SDK Wheel의 소스 누락을 확인했다. 아래 빈 환경 생성 및 과거 검증 기록은 보존한다.

2026-10-15. **SOC 통합 판정: INCONCLUSIVE / 미완료.** 빈 독립 Python 환경 생성은 실증했지만 SOC 의존성 설치·독립 환경의 모델 로딩·추론·Native/Container 동등성은 검증하지 않았다. 기존 진단 결과와 소스 스냅샷은 보존했다.

## 현재 구현과 변경 이유

기존 `soc_trial`은 소스·합성 데이터·검토용 Container package를 준비하고, `soc_lock.resolved_requirements`는 SOC 기본 의존성의 버전만 읽는다. 기존 Native 진단은 다른 ML 가상환경의 site-packages를 참조했다. 이 경로들은 과거 증거로 보존하되 독립 실행 환경으로 인정하지 않는다. 새 구현은 기존 AgentAnalyzer, Data Requirement Analyzer, TargetProfile, ResourceLimits, ExperimentBudget, PortingManager, DockerCLI 및 원자적 파일 어댑터를 재사용한다.

| 파일/API | 책임 |
| --- | --- |
| `contracts/environment.py` | 버전·Wheel 해시·소스·모델·Target·실행 정책·명세 승인·예산·생성 결과·실패 분류·복구 제안 계약 |
| `porting/dependencies.py` | 정적 uv.lock 합성, 환경 marker/extras와 대상 Wheel tag 확인, 로컬 Wheel metadata·소스 대조. import/설치/다운로드 없음 |
| `PortingManager.resolve_environment` | Agent 요구와 명시적으로 제공된 추가 의존성을 resolver에 연결 |
| `PortingManager.provision_python_environment` | 정확한 명세와 승인에 한정된 독립 uv/venv 생성·선택적 오프라인 설치 |
| `PortingManager.provision_container_environment` | 같은 Porting 경계로 dependency image builder와 신뢰 Docker 어댑터 연결 |
| `porting/provisioning.EnvironmentBuilder` | 원본 외부의 전용 private root, 해시 검증된 Wheel 사본, 명세·의존성·모델 manifest·환경변수 이름 템플릿·attestation·Receipt·영속 승인 예산 |
| `EnvironmentBuilder.prepare_container/build_container` | Wheel-only 의존성 기반 이미지 context 생성, 기존 DockerCLI의 로컬 빌드 재사용. SOC Agent 실행 권한은 부여하지 않음 |
| `runtime/provisioning.py` | 고정 uv 명령·정해진 표준 라이브러리 attestation만 실행하는 신뢰된 호스트 어댑터 |
| `orchestration/environments.py` | 백엔드 선택, 최소 Host 자원 예약·반환, 순차 기능 gate, 증거에 연결된 복구 제안 |

기존 Docker BaselineRunner·후보 실행·데이터·Simulator API의 기본 동작은 바꾸지 않았다. Agent 유형별 처방, Agent source patch, 외부 보안 판정 엔진, 자동 운영 배포는 추가하지 않았다.

## 독립 환경과 격리의 의미

- uv/venv는 기존 가상환경의 패키지를 참조하지 않는 의존성 분리다. 고정한 **base Python**의 실행 파일·표준 라이브러리는 공유한다. 다른 가상환경의 interpreter, site-packages, `.pth`를 설치 입력으로 받아 독립 환경이라고 표시하지 않는다.
- Python 환경 자체는 파일·프로세스·네트워크 sandbox가 아니며 CPU/RAM 제한도 강제하지 않는다. 실제 Native Agent 실행에는 별도로 승인된 sandbox와 측정 어댑터가 필요하다. 백엔드 선택도 Native sandbox가 확인되지 않으면 Python 실행을 허용하지 않는다.
- Docker는 별도 rootfs와 기존 Runner의 non-root, cap-drop, network none, CPU/RAM 정책을 적용하는 실행 백엔드다. Docker Engine 제어는 호스트 DockerCLI가 수행하며 Agent에 socket을 전달하지 않는다.
- 선택 함수는 요구 Python/Docker 방식, Linux/아키텍처, GPU/CUDA, Agent 최소 자원, Target/Host 역량과 허용 백엔드를 확인한다. 환경 선택 결과는 실행 승인과 다르다. 물리 Target 검증을 WSL 자원 예산으로 대체하지 않는다.
- 현재 새 어댑터의 지원 범위는 Python 3.12/Linux amd64, uv 생성, wheel-only 설치다. sdist 빌드, Windows, 다른 ABI/OS, 임의 installer, 원격 registry 다운로드는 지원하지 않는다.

## 재현 가능한 의존성 명세

직접 요구사항은 AgentAnalyzer를 이용한다. ML SDK처럼 선택 실행 경로에서 필요한 추가 요구사항은 근거가 있는 명시적 계약으로 보완한다. 정적 관찰과 사용자 선언을 구분하며, 버전이 여러 개면 최신 버전을 임의로 고르지 않고 `LOCK_VERSION_REQUIRED`로 남긴다. marker와 extra를 따라 transitive closure를 확장하고 Python 버전·Wheel tag에 맞는 하나의 archive의 버전·크기·SHA-256을 기록한다. lock URL은 출처 정보이며 downloader가 아니다.

로컬 Wheel은 METADATA와 파일 해시, Python 요구, 직접 URL 의존성, 경로·symlink·시작 hook을 확인한다. Agent Wheel에는 원본 `src/` Python 파일의 inventory/hash 바인딩을 요구한다. 설치 전에도 실제 Wheel의 Requires-Dist와 선택 버전의 폐쇄성을 다시 검사한다. 원본 캐시를 설치 경로로 사용하지 않고 검증한 사본만 전용 디렉터리에 둔다. 각 Wheel 최대 4GiB, 명세의 전체 기본 한도 16GiB/최대 32GiB, 최대 256개다. ZIP 파일 수·확장 크기도 제한한다. 이 한도는 가용 RAM 검증이나 설치 후 디스크 quota가 아니다.

Native library/ML ABI의 실제 가용성은 lock/파일 존재만으로 확정하지 않는다. `native_libraries`는 증거와 UNKNOWN을 표현하는 보완 계약이며 빈 값은 필요 없다는 증거가 아니다. 실행할 모델 목록은 별도 hash manifest다. Wheel/모델이 없으면 `NEEDS_DEPENDENCY`, 버전·ABI·Tool 계약이 불명확하면 UNKNOWN/미검증을 보존한다. 모델은 환경 준비 과정에서 역직렬화하지 않는다.

## 생성·승인·복구

명세의 semantic SHA-256과 CREATE_ENVIRONMENT/INSTALL_WHEELS/BUILD_IMAGE 범위를 정확히 승인한다. 실행 권한은 포함하지 않는다. 현재 builder는 `allow_network=false`만 지원한다. uv는 offline/no-index/no-build/no-deps/require-hashes와 검증 Wheel 디렉터리만 사용하며 Python·패키지를 다운로드하지 않는다. HOME/TMPDIR/cache도 새 candidate 내부로 지정하고 기존 환경변수·자격 증명을 상속하지 않는다. interpreter와 uv 바이너리 자체도 해시를 대조한다.

승인별 flock과 JSON ledger로 중복 요청, 예산 확대, 최대 횟수·시간 초과를 거절한다. 진행 중/중단된 예약은 UNKNOWN이며 자동 재시도하지 않는다. 결과는 fsync 후 exclusive link로 공개하며 기존 결과를 덮어쓰지 않는다. 시작 기록/Receipt/명세는 새 attempt ID와 연결한다. 확실히 종료한 실패 candidate만 삭제한다. 종료나 정리가 불확실하면 candidate와 예약을 유지한다. 파일시스템·ledger·Docker image는 하나의 트랜잭션이 아니며 crash exactly-once를 주장하지 않는다.

명세별 소스와 모델을 생성 전후 다시 해싱한다. 원본과 관리 경로의 overlap·symlink/root 교체를 거부한다. `CREATED_EMPTY`, `INSTALLED_UNVALIDATED`, `IMAGE_BUILT_UNVALIDATED`를 기능 검증 성공으로 바꾸지 않는다. 예산 시간은 명령 실행 한도이며 종료 확인에는 최대 5초와 pipe 정리 유예가 추가될 수 있다.

Container 기반 이미지는 digest로 고정하고 로컬 inspect 실패 시 다운로드하지 않는다. 빌드는 기존 DockerCLI의 `--network=none` 경로를 재사용한다. 이는 RUN 네트워크 정책이며 daemon/BuildKit의 registry 통신까지 격리한다는 보장은 아니다. 실제 오프라인 빌드에는 승인된 로컬 image 및 네트워크 제한이 적용된 신뢰 Engine 환경이 필요하다. 이번 SOC용 image build는 실행하지 않았다. 원본 패키지·이전 이미지·마지막 정상 환경은 변경하지 않으며 새 환경을 자동 활성화하지 않는다.

## Host Manager와 순차 검증 경계

HostHarnessManager는 주입한 승인 완료 runtime handle의 start/stop만 호출한다. CPU/RAM 총량과 동시 실행 수를 검사하고, 중복 Run ID를 거부하며, 종료 확인 후 예약을 반환한다. 종료 실패/부분 시작은 UNKNOWN으로 예약을 유지한다. CLI daemon·분산 scheduler·cross-process 예약·OS 강제 자원 제한·상태 영속화를 구현한 것은 아니다. 기존 Docker runtime을 대체하지 않는다.

EnvironmentValidationGate는 `imports → 모델 로딩 → 추론 → Scripted LLM → Headless Runtime → 기능/정책 → Native/Container 동등성 → Baseline → 후보`의 순서를 강제한다. 실패를 무시하고 다음 단계로 진행할 수 없다. 동등성은 기존 EquivalenceComparison과 정확한 plan 지문을 요구하며 boolean 성공 플래그로 대신할 수 없다. 이 gate는 호출자용 인터페이스이며 실제 SOC 관측 생성기나 기존 IncubationEngine 전체 실행에 자동 연결된 runner가 아니다.

복구 제안은 기록된 Dependency/Runtime/Filesystem/ABI/Resource/Data-Tool/Functional/UNKNOWN 실패와 증거 참조에 연결된다. 현재는 제한된 설정 영역의 제안이며 자동 변경·Agent 코드 수정은 없다. ABI/기능 원인이 불명확하면 investigation으로 남긴다. 새 환경에서 검증하지 않은 제안을 정상 버전으로 승격하지 않는다.

## 이번 SOC 적용 결과

원본 Git 기준은 `e7ffeb957b1ec4baf9ef7d42f1130278f6a4245b`, Analyzer source hash는 `a49de4811339d3441ea689edde8a9da2dfce8cbaea61ad8590676cbb06c95ead`다. 원본 WIP checkout 대신 보존된 700파일 스냅샷을 읽었다. Analyzer 대상은 그중 Python/pyproject 697파일이며 inventory 700개와 구분한다.

새 산출물은 Git 제외 경로 `artifacts/phase6a-independent-environment-20261015/`에 있다.

- `native-specification.json`, `container-specification.json`: Python 3.12.14, Linux amd64, WSL 2 CPU/1GiB **예약 명세**, source/model/target 지문, 네트워크 none/non-privileged 정책. Container base digest는 로컬 inspect로 확인했다. 이 자원이 SOC 실행에 충분하다는 측정은 없다.
- `dependency-resolution.json`, `local-wheel-availability.json`, `dependency-gap-report.json`: ML extras를 포함한 정적 의존성과 누락·복구 제안. 모델 manifest는 공식 10개만 허용한다.
- `create-only-approval.json`: 이번 독립 환경 생성 요청에 따라 **빈 환경 생성 1회/60초만** 사용. 과거 3모델/import 진단의 소진된 승인은 재사용하지 않았다.
- `provision-result.json`: `CREATED_EMPTY`. 실제 환경은 `managed/candidate-023707d7-e100-46ff-b813-883f3c761a1e/venv`다. `attestation.json`의 sys.path는 고정 base Python 표준 라이브러리와 새 site-packages만 포함하며 기존 ML/SOC site-packages는 없다.
- `preflight.json`, `postflight.json`: 보존 소스700·외부 SDK37·모델10·기존 실패9·import 결과8·승인/manifest5, 총 **769파일 해시 유지**, SOC Git 상태 유지. 원본 저장소 전체의 내용 백업을 뜻하지 않는다.

SOC 기본 lock과 ML SDK lock의 버전 합의가 필요하다. 두 lock 파일 자체를 수정하지 않았다.

| 패키지 | SOC lock | ML SDK lock |
| --- | --- | --- |
| numpy | 2.5.3 | 2.5.4 |
| pydantic | 2.13.5 | 2.14.1 |
| narwhals | 2.26.0 | 2.27.1 |
| nvidia-nccl-cu13 | 2.31.2 | 2.30.7 |

충돌 외에 식별된 registry Wheel은 **47개/2,934,237,565bytes**이며 조사한 uv cache와 로컬 SDK Wheel 디렉터리에 같은 이름·해시의 archive는 **0개**였다. unpack된 캐시나 기존 site-packages를 재포장하여 설치 성공으로 취급하지 않았다. SOC/network/dns/security-ai 4개 source-bound Wheel도 준비되지 않았다. 로컬 network-security-ai Wheel 1개는 metadata/hash를 확인했지만 검토 SDK 스냅샷과의 코드 바인딩이 미확인이라 최종 명세에 넣지 않았다. 이 네 패키지를 빌드할 backend 버전도 별도 검토가 필요하다.

**따라서 SOC 독립 실행 가능 여부는 현재 NEEDS_DEPENDENCY다.** 설치·이미지 빌드·모델 로딩·추론·실제 Tool/LLM·Container SOC 실행·기능 동등성·Baseline·최적화 후보는 수행하지 않았다. 역사적 Quality 실패 원인은 여전히 UNKNOWN이다. 별도로 승인된 과거 import-only 5개 성공과 비치명적인 joblib 공유 메모리 경고는 독립 환경 성공으로 승계하지 않는다.

## 다음 최소 작업

1. 위 네 버전의 명시적 합의, SOC/SDK 기준 소스에 바인딩한 Wheel, Python/플랫폼별 완전한 hash lock을 확정한다. 전사한 기존 환경을 해답으로 사용하지 않는다.
2. 필요한 archive·출처·해시·크기·로컬 저장 위치를 확정한 뒤, 다운로드가 필요하면 정확한 네트워크 범위와 설치/빌드 예산을 별도 승인한다. 현재 코드는 자동 downloader를 제공하지 않는다.
3. 승인된 wheelhouse로 새 환경을 설치하고 새 실행 명세로 imports부터 순차 gate를 검증한다. sandbox/source/model 읽기 전용·네트워크 차단·비특권 정책을 유지한다.
4. 모델의 기존 기본 source package 한도(단일 16MiB)를 우회하지 않고 명시적 모델 전달 경계와 실제 관측 수집기를 완성한다. Quality 모델 48,637,456bytes의 hash manifest만으로 실행 package가 완성됐다고 간주하지 않는다.
5. 동등성 충족 후에만 동일 데이터 Baseline/후보 실험을 진행한다. 지금은 성능 수치 null, 실행 후보 0개이며 완료 Commit/Push를 하지 않는다.

## 이번 변경의 검증과 보존

- 변경 전 전체 pytest: **366 passed, 16 skipped / 8.94초**. 변경 전 실패는 없었다.
- 변경 후 `.venv/bin/pytest -q`: **407 passed, 16 skipped / 13.05초**. 신규 환경 테스트 **41개**가 통과했다. 기본 실행에서 skip한 Docker 16개는 성공으로 합산하지 않는다.
- 별도 `.venv/bin/pytest --run-docker -q tests/integration`: **16 passed / 587.54초**. 기존 Baseline 8개·데이터 연결 6개·Incubation 2개를 실제 Docker로 검증했다. SOC Container나 새 환경 builder의 실제 image build 검증이 아니다.
- `.venv/bin/ruff check .`: PASS. `.venv/bin/ruff format --check .`: PASS, 82개 파일. `git diff --check`: PASS.
- 새 테스트는 정적 pin/marker·소스 바인딩, 허용/금지 Wheel, metadata 폐쇄성, 승인 일치·중복·예산, 원본/모델 변경, 외부 site-packages 거절, 부분 저장·중단 예약, 타임아웃·종료 불확실, 실패 candidate 정리·이미지 정리 불확실, Host 자원 반환, 순차 gate를 검증한다. 설치·이미지 테스트에는 주입한 어댑터를 사용했으며 실제 SOC 설치/실행 증거가 아니다.
- 이번 작업 시작 전 20개 WIP 파일을 private artifact 경로에 백업했다. 15개는 bytes가 그대로이며 README/Architecture/인수 기준/기존 SOC 보고서/PortingManager 5개에만 이번 연결과 안내를 추가했다. 기존 내용을 삭제하거나 다른 프로젝트를 변경하지 않았다.
- source/SDK/model/기존 실행 및 승인 자료 769개를 종료 시 다시 해싱해 변경 없음을 확인했다. 새 환경의 설치 distribution은 0개다. 개인 환경 값·API Key는 조회하거나 기록하지 않았다. Git stage/commit/push는 하지 않았다.
- 최신 실제 reference Docker 회귀 및 Ruff/diff 결과는 함께 저장한 `verification.json`과 아래 최종 결과를 따른다. 실제 SOC, 외부 LLM, Journal, 보안 대응, Windows/물리 서버는 이번 검증 대상이 아니다.

## 후속 Source Wheel / 설치 준비

위 과거 환경·테스트 결과는 보존한다. 최신 정적 빌드 계획·정확한 배포 출처 승인·.pth 예외/시작 검증·설치 준비 판정은 [Source Wheel 준비](PHASE6A_WHEEL_READINESS.md)를 따른다. 이번 후속 작업은 실제 빌드/설치를 실행하지 않았으며 SOC 판정은 INCONCLUSIVE다.
