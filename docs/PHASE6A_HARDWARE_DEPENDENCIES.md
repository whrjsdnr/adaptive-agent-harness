# Phase 6A — 하드웨어별 의존성 배포본 분석

2026-10-15. 기존 미커밋 Phase 6A 위에 정적 분석 API와 오프라인 회귀 검증을 추가했다. **Phase 6A는 INCONCLUSIVE**다. CPU 전용 Torch/XGBoost의 공식 배포 여부·버전·API 호환성은 아직 확인하지 않았다. 이번 작업에서는 외부 조회·Wheel 다운로드·설치·소스/이미지 빌드·SOC import/실행·모델 로딩/추론을 하지 않았다. 공식 문서 조회 승인 자료만 생성했다.

## 구현과 책임

이번 변경은 다음 12개 파일에 한정한다. 나머지 기존 미커밋 파일은 유지했다.

- 추가: `contracts/distributions.py`, `porting/distributions.py`(둘 다 `src/adaptive_agent_harness/` 아래), `tests/unit/test_hardware_distributions.py`, 본 문서.
- 수정: `contracts/profiles.py`, `contracts/environment.py`, `porting/dependencies.py`, `porting/manager.py`(모두 `src/adaptive_agent_harness/` 아래), `README.md`, `docs/ARCHITECTURE.md`, `docs/ACCEPTANCE_CRITERIA.md`, `docs/PHASE6A_COMPATIBILITY.md`.

`PortingManager.resolve_hardware_environment` → `EnvironmentDependencyResolver.search_hardware` → 기존 `search/reconcile`을 사용한다. `porting/distributions.py`는 네트워크·파일·subprocess 없이 호출자가 제공한 자료만 처리한다. Agent 유형으로 후보를 만들거나 GPU 패키지 이름만 보고 의존성을 삭제하지 않는다.

`contracts/distributions.py`의 `DistributionVariant`는 requirement 이름, 정확한 Wheel, Wheel별 METADATA, compute 근거, native library 요구사항을 연결한다. 같은 `name/version`의 CPU/CUDA Wheel도 archive SHA별 metadata를 분리한다. `PackageHardwareEvidence`는 특정 metadata SHA에 연결된 GPU 라이브러리/컴파일러 근거이며, resolver 내부의 Agent별 고정 목록이 아니다. 출처를 검토한 호출자가 제공한다. 잘못된 SHA의 분류는 UNKNOWN이다.

`verify_distribution_metadata`는 최대 2MiB의 검토된 METADATA 바이트를 SHA·Name·Version·Requires-Python·Requires-Dist와 대조한다. 직접 URL 의존성은 별도 검토가 필요하여 거절한다. 이 함수는 Wheel을 다운로드하거나 검증되지 않은 archive를 원본으로 승격하지 않는다. 원본 Wheel 해시와 METADATA binding은 별도 증거다. 캐시 메타데이터는 여전히 UNBOUND_CACHE다.

`HardwareEnvironmentOption`과 `HardwareResolutionPlan`은 선택된 배포본·입력/파생 lock·metadata/Agent/Target 지문, dependency diff, GPU 의존성, archive 목록, 필요한 소스 빌드, 자원 불확실성과 다음 승인을 기록한다. 최대 32개 환경·256개 배포본·전체 10,000 search steps로 제한한다. 실제 버전 제약·marker/extra를 다시 계산하며 상위 요구 버전은 임의 변경하지 않는다. 다른 distribution은 import 이름이 같아도 요구사항의 대체물이 아니다.

## Target와 과거 기록 호환성

OS/architecture·Python runtime 및 ABI·Wheel tag·Linux glibc 하한·native library·GPU/CUDA·RAM/가상 RAM 제한·저장 공간을 확인한다. Target과 marker/tag context가 다르면 거절하거나 UNKNOWN을 남긴다. 지원을 확인하지 않은 libc/플랫폼 ABI를 실행 가능으로 간주하지 않는다.

`RuntimeInfo.python_abi`와 `ResourceCapacity.storage_available_bytes`는 기존 계약에 추가한 선택 필드다. 기존 `platform.abi`는 libc 정보이므로 Python ABI로 재해석하지 않는다. 새 필드가 없는 과거 JSON은 None으로 복원하고 다시 저장할 때도 생략해 기존 의미 해시를 유지한다. 명시적 UNKNOWN Fact는 시각과 함께 보존한다. 실제 저장 공간 0은 UNKNOWN과 구분한다. Host/물리 Target의 추정·시뮬레이션 용량은 허용하지 않는다.

GPU가 UNKNOWN이면 CUDA 불가로 기록하지 않는다. CPU 경로가 정적으로 보이는 것과 Agent 전체의 GPU 요구가 없다고 확정하는 것도 다르다. 명시적인 GPU/CUDA 필수 요구를 CPU 선호로 제거할 수 없다. CUDA_REQUIRED 배포본은 Target capability 증거가 필요하고, CUDA_ENABLED는 라이브러리를 포함했다는 이유만으로 GPU 필수로 바뀌지 않는다.

STATIC_FIT는 검토한 정적 제약이 일치한다는 의미다. UNKNOWN·CONFLICT·UNSUPPORTED와 구분하며 **설치·실행·기능/정책 동등성 검증이 아니다**. 실제 설치 가용성 UNKNOWN을 포함한 기존 CompatibilityReport도 그대로 보존한다. 모든 계획은 `execution_verified=false`, `apply_automatically=false`다. Builder·기존 승인·실행 보안 정책을 넓히지 않는다.

## 고정 SOC의 실제 오프라인 분석

기준 커밋 `e7ffeb957b1ec4baf9ef7d42f1130278f6a4245b`, 정적 분석 source SHA-256 `a49de4811339d3441ea689edde8a9da2dfce8cbaea61ad8590676cbb06c95ead`를 유지했다. frozen SOC와 SDK 소스·4개 uv.lock·검증된 backport 후보 lock·기존 metadata를 읽어 새 API로 재계산했다. 모델은 로딩하지 않았다.

현재 보존된 WSL Target은 Linux x86_64/glibc 2.39/Python 3.12.14이며 GPU 존재 true, CUDA UNKNOWN이다. Python ABI와 저장 공간 필드는 없어 UNKNOWN으로 유지했다. 이 Target은 2 CPU/1GiB 가상 예산의 RESOURCE_SIMULATION이며 실배포 장비가 아니다. Agent 정적 분석의 GPU/CUDA 요구도 UNKNOWN이다. 현재 호스트를 다시 측정해 과거 Target을 덮어쓰지 않았다.

| 기록된 배포본 | 확인한 선언과 크기 | CPU 전용 대안 |
| --- | --- | --- |
| torch 2.14.1 | cp312-cp312-manylinux_2_28_x86_64, Python >=3.10, 554,618,695 bytes. Linux CUDA toolkit·cuDNN·NCCL·Triton 의존성 선언 | 공식 버전·tag·Requires-Python/Dist·크기 UNKNOWN |
| xgboost 3.4.1 | py3-none-manylinux_2_28_x86_64, Python >=3.12, 57,615,456 bytes. Linux NCCL 의존성 선언 | 공식 버전·tag·Requires-Python/Dist·크기 UNKNOWN |

위 두 배포본의 메타데이터는 캐시 출처이며 archive 자체의 무결성을 이번에 확인한 것은 아니다. 크기는 잠금 파일의 선언값이다. CPU Wheel이 존재한다고 가정하거나 `+cpu` 버전·URL을 생성하지 않았다. SOC의 직접 `xgboost>=3.4.1` 요구 때문에 다른 이름의 CPU 패키지를 임의 대입할 수도 없다.

기존 소스에서 Quality의 LightGBM CPU 모델 설정·`num_threads=1`, Edge의 `torch.load(map_location="cpu")`와 CPU tensor 경로, DNS의 LiteRT Interpreter(`num_threads=1`, 명시적 GPU delegate 없음)를 정적으로 확인한 자료를 재검토했다. 이는 CPU 경로의 근거이며 세 기능이 새 환경에서 동작하거나 다른 Wheel과 모델이 호환된다는 실측 증거는 아니다. native shared library와 모델 직렬화 호환성 검증도 남았다.

| 항목 | 기존 전체 구성 | 검토하려는 CPU 중심 구성 |
| --- | --- | --- |
| 현재 판정 | UNKNOWN, Python 선언상 기존 충돌은 backports-strenum 1.2.8로 해소 | 공식 CPU metadata 미확인으로 UNKNOWN. 현재 GPU 배포본을 그대로 CPU_ONLY라 부르는 구성은 UNSUPPORTED |
| 패키지 | 57개 = registry 53 + source 4 | 전체 그래프 UNKNOWN; 근거 없는 GPU 삭제 거절 |
| registry archive 합계 | 3,169,925,309 bytes | UNKNOWN |
| 남은 registry 다운로드 | 51개, 3,148,135,685 bytes | UNKNOWN |
| GPU/CUDA/컴파일러 하위 의존성 | 19개, 2,445,487,867 bytes | 제거 가능 여부 UNKNOWN, 절감량으로 사용하지 않음 |
| 소스 Wheel | 4개 미빌드, 크기 UNKNOWN | 동일 원본 요구; 빌드·용량 미확인 |
| 설치 크기·실행 RAM | 각각 UNKNOWN | 각각 UNKNOWN |
| 기능 품질·ABI/설치·실행 | NOT_TESTED, 원본 Wheel binding 51개 추가 확인 필요 | NOT_TESTED, 공식 배포본 근거·모델 호환성 추가 확인 필요 |

일반/CPU 경로 의존성 32개의 archive 합계는 112,203,291 bytes, Torch/XGBoost 두 개는 612,234,151 bytes다. 전체 57개 분류와 필수/선택 기능 근거는 이전 `build-backend-acquisition-once/dependency-analysis/dependency-inventory-57.json`에 보존돼 있다. SDK 선택 extra라도 요청한 Quality·Edge·DNS 기능에 필요하면 현재 환경에서 생략하지 않는다. 모델 10개의 49,053,810 bytes도 RAM 요구량이 아니다. uv_build 원본 두 개 검증은 이전 승인 작업의 결과이며 이번에 다시 다운로드하지 않았다.

## 산출물과 다음 승인

새 결과는 Git에서 제외되는 `artifacts/phase6a-hardware-aware-20261015/`에만 저장했다. `hardware-resolution-plan-final.json`은 최종 API의 정적 재검사 결과, `torch-xgboost-candidates.json`은 확인한 기존 METADATA와 미확인 CPU 필드, `comparison.json`은 크기·자원·기능 검증의 구분이다. 최초 `hardware-resolution-plan.json`은 덮어쓰지 않았다. 최종 stable ABI 검사에서 protobuf abi3에도 CPython ABI 증거 부족을 명시했고, 그래프·판정·비용은 동일하다. 그 외 의미 변경이 없음을 `static-reverification.json`으로 확인했다. `analyze-offline.py`는 정적 재현 스크립트로, 기존 파일을 덮어쓰지 않는다.

`official-metadata-approval.json`은 기존 METADATA에 실제 기록된 다음 URL 두 개만 조회하는 **미승인·미실행** 요청이다.

- https://pytorch.org/get-started/locally/
- https://xgboost.readthedocs.io/en/stable/

각 1회, 요청별 2MiB/45초, 전체 4MiB/120초이며 redirect·retry·추가 링크 조회·JavaScript 실행을 금지한다. TLS 검증을 유지하고 credential/proxy/cookie를 전송하지 않는다. 새 전용 디렉터리에만 저장하고 첫 실패에서 중단한다. 반환된 CPU 안내 링크는 데이터로만 기록한다. 정확한 Wheel/index metadata URL 확인은 후속 승인으로 분리한다. 현재 증거에 없는 CPU index 주소를 만들어 승인 범위에 넣지 않았다. 따라서 이 첫 조회만으로 Wheel tag·크기·의존성 확보를 보장하지 않는다.

이후에는 발견된 정확한 배포본 metadata·해시·tag·Requires-Dist를 승인된 범위에서 확인하고 그래프를 재계산해야 한다. 원본 Wheel 획득, source Wheel 빌드, 독립 Native 설치, Docker 빌드, 단계별 SOC 실행은 각각 후속 승인이 필요하다. 기존 환경은 변경하지 않으며 실패한 후보만 별도로 보존/정리한다. 설치 가능한 최종 환경을 확정하지 않았다.

## 검증과 남은 범위

변경 전 전체 pytest는 448 passed/16 skipped였다. 새 단위 테스트는 실제 CPU 배포본이 아닌 합성 패키지로 분기·실패 경계를 검증한다. CPU/GPU 분리, 동일 버전 archive별 metadata, ABI/tag/libc, GPU/CUDA 필수 요구, 누락·캐시 근거 UNKNOWN, marker/extra 그래프, 상위 버전 충돌, 자원 초과·0바이트 디스크, 전체 검색 예산, 기존 JSON/해시 보존을 포함한다.

최종 검사 명령은 `.venv/bin/python -m pytest -q -rs`(490 passed/16 skipped, 신규 42개 포함), `.venv/bin/ruff check .`(PASS), `.venv/bin/ruff format --check .`(PASS, 90 files), `git diff --check`(PASS)다. 결과와 원본 보존 재검사는 같은 새 산출물 디렉터리의 `validation.json`에 기록한다. Docker 통합 16개는 명시적 옵션을 주지 않아 skip이며, 실제 CPU 배포본·신규 환경 설치·SOC 기능/정책 동등성·물리 장비·Windows 검증으로 보고하지 않는다. Git commit/push는 하지 않는다.
