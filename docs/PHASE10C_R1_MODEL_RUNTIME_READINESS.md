# Phase 10C-R1 — Model Acquisition & Runtime Readiness

모델/패키지 파일 다운로드·설치·Laya/Worker/OpenAI/Docker/Agent/SOC 실행은 하지 않았다. 공식 HF/GitHub/PyPI의 제한된 JSON metadata만 GET으로 조회했다. Proxy/Redirect/자동 재시도 없이 TLS·10초 Timeout·응답 상한을 사용했으며 계정 Credential은 읽거나 전달하지 않았다. Git과 기존 승인/실패/모델 기록은 보존한다. 이 문서는 실행 승인이 아니며 Phase 6A BLOCKED/INCONCLUSIVE를 유지한다.

## 고정 모델 Manifest

Repository `convaiinnovations/laya`, subfolder `multilingual`, revision `1c5edc17a7acd8701df6fc341c0d179f1c62c982`를 유지한다. [공식 tree API](https://huggingface.co/api/models/convaiinnovations/laya/tree/1c5edc17a7acd8701df6fc341c0d179f1c62c982/multilingual?recursive=true&expand=false)에서 디렉터리2개/파일5개를 확인했다. 다음은 **원격 게시 정보**이며 로컬 원본 파일 검증이 아니다.

| 상대 파일 | 정확한 bytes | 게시 SHA-256 | Git blob OID |
|---|---:|---|---|
| model.safetensors | 643835514 | `9d628fd971b700382ac6f65920a86f149777b2e748e0c955fb3b19695aa8f204` | `b99c8bea239c53f6f6bce734557dc6c403fa6b3e` |
| tokenizer/tokenizer.json | 34363188 | `609d8f4c067cd3950f88594c5a802616cea245823836ef5848ee4fc40aab5b6f` | `56d765858ed38eaabd35cd90759cbb1f89b0baa4` |
| encoder/config.json | 1938 | UNKNOWN | `0de0e2d30638873790cf962def52e2acf4db3eef` |
| rl_agent_config.json | 472 | UNKNOWN | `00e35f88bb731bb9126a914666ab1cdac8a204c8` |
| tokenizer/tokenizer_config.json | 524 | UNKNOWN | `c255ac0c8cb34a37d066cd0dafe313fd769d27ae` |

전체 모델 payload는 **678201636 bytes**다. JSON 3개의 원본 총량은 **2934 bytes**지만 Git blob SHA-1에서 파일 SHA-256을 계산할 수 없다. 표시된 JSON을 재직렬화한 값도 원본 해시가 아니다. 별도 승인 후 원본 bytes를 확보하고 고정 Git blob digest와 비교한 뒤 SHA-256을 계산해야 한다. WorkerPlan의 SHA-256 요구를 Git OID로 대체하지 않는다. 파일별 고정 `/resolve/<revision>/multilingual/<path>` URL은 model-manifest.json에 있다. 이 URL로 본문을 요청하지 않았다.

[GitHub ref](https://api.github.com/repos/NandhaKishorM/laya/git/ref/heads/main)를 조회하여 관측 시 코드 commit `ffc142012af63d015fa19f05f29f9c5ff329a2cc`를 고정했다. recursive code tree에서 `laya/` Python 모듈47개와 Git blob OID를 기록했다. Agent/common/revisions/hooks/backends 등 실제 모델 로딩 코드는 검토된 Laya Wheel과 전체 CPU 의존성에 포함되어야 한다. 이 commit이 PyPI Wheel을 생성한 commit이라는 대응 관계는 아직 입증되지 않았다.

[PyPI Laya 0.4.12](https://pypi.org/pypi/laya/0.4.12/json)는 `laya-0.4.12-py3-none-any.whl`, 436585 bytes, SHA-256 `485625629bf14003e947ce13e5f901cc1ba8d298a152e52917b19017914baf80`를 게시한다. 이를 실제 파일을 확보한 것으로 기록하지 않는다. 모델 카드/코드의 Apache-2.0과 개별 전이 의존성/encoder/tokenizer의 라이선스 inventory는 구분한다.

Agent 생성자가 trust_remote_code 인자를 노출하지 않는 기존 한계는 유지한다. 코드 검토에서 True 설정이 보이지 않는 사실은 False 강제 실행 증거가 아니다. 동일한 고정 Wheel·Transformers·read-only config로 local-only/remote-code-disabled 로딩이 검증되기 전에는 실행을 차단한다. read-only tokenizer 정상 로딩과 native import도 NOT_TESTED다.

## CPU 의존성 후보와 기존 파일 검증

기존 Torch **2.14.1+cpu**와 NumPy **2.5.3**를 재사용 후보로 두었다. Transformers **5.0.0**은 고정 encoder config의 선언 버전을 검토한 후보이며 실행 성공 보장이 아니다. Tokenizers **0.22.2**, Safetensors **0.8.0**, huggingface-hub **1.3.0** 등을 포함한 기본 extras 없는 후보 집합은 35개다. CPU Torch를 유지하고 NVIDIA/GPU Wheel·sdist를 선택하지 않았다.

`cpu-dependency-candidates-final.json`에는 35개 각각의 이름/버전/파일명/크기/SHA-256, local 경로 또는 정확한 공식 URL, Python 요구사항 및 의존성 선언을 기록한다. 미확보 22개의 Wheel payload는 **23060424 bytes**다. 일차 metadata 후보 분석의 오류 기록도 별도 파일로 보존했다. 최신 metadata 후보 분석에는 활성 버전 제약 충돌이 발견되지 않았지만, 원격 release info는 실제 개별 Wheel METADATA/RECORD를 대신하지 못한다. 따라서 **실행 가능한 설치 Lock이 아니다**.

13개는 이전에 검토한 실제 Wheel이다. 원본 경로를 변경하지 않고 전체 SHA/크기를 다시 확인했다. 기존 `audit_wheel`과 `verify_cpu_wheel_compatibility`로 METADATA·Requires-Dist·Requires-Python·현재 CPython/tag를 검사했다. Torch cp312/manylinux_2_28과 NumPy cp312/manylinux_2_27/2_28은 현재 Python3.12.14/glibc2.39의 정적 tag와 맞는다. 실제 native 로더/공유 라이브러리 ABI 실행은 확인하지 않았다.

`verify_record_stream`은 기존 build_backends의 RECORD inventory parser를 재사용하여 각 member의 크기/SHA-256을 1MiB 단위로 검사한다. 대형 Torch 라이브러리를 한 번에 RAM에 읽거나 추출/설치/import하지 않는다. 기존 verified_members의 경로/RECORD/설치 정책은 유지하며 읽기 전용 감사에 설치 권한을 부여하지 않는다. member 목록·중복·경로 이탈·symlink·hardlink·압축 해제 상한·원본 전후 지문을 검사한다.

13개 모두 RECORD는 정상이었다. 12개는 Python/tag 검사도 통과했다. **mpmath 1.3.0은 Requires-Python 선언이 없어 정확한 Runtime 호환성 UNKNOWN**이다. 이를 없던 선언으로 보정하거나 예외를 발급하지 않았다. 이번 감사에서는 설치를 막는 Credential 예외를 발급하지 않았고 기존 Scanner 정책도 변경하지 않았다. 미확보 Wheel의 RECORD/native 실행/라이선스는 UNKNOWN이다.

추가 설치 전 기존 `validate_wheel_closure`와 완전히 확보한 원본 METADATA로 전이 그래프를 재검증해야 한다. 각 Wheel을 먼저 설치해 확인하거나 전역 환경에서 import하는 방식은 사용하지 않는다.

## 현재 메모리와 Runtime 경계

resource-snapshot.json에는 MemTotal/MemAvailable/Swap/PSI, Python/glibc, CPU affinity와 실제 AAH 프로세스의 제한된 식별/RSS 관측을 기록한다. 환경변수나 원문 cmdline은 출력/저장하지 않는다. 관측 값은 WSL2 약7.63GiB RAM, available 약4.06GiB, Swap 사용 약0.95GiB, affinity12, Python3.12.14/glibc2.39였다. PSI avg10은0, avg60/300에는 최근 압박 이력이 남아 있었다. Windows 물리 RAM 실측과 구분한다.

현재 AAH CLI 프로세스는 관측하지 못해 해당 RSS는 null이다. 점검용 Python 프로세스 peak RSS를 AAH CLI나 Torch 초기화 RSS로 사용하지 않는다. Torch/모델 초기화·추론 Peak RSS는 모두 UNKNOWN이다. Wheel 압축/해제 크기나 모델 파일 크기는 프로세스의 peak 메모리가 아니다. 따라서 **2GiB 내 실행 가능성은 입증되지 않았다**.

기존 Worker의 CPU1/RAM2GiB/PID16, 초기화20초/추론10초/Worker총30초, network=none, UID10001, read-only root/model/input, 전용 tmpfs 출력, cap-drop ALL, nnp, 별도 user namespace, Credential 미전달 및 재시도0 계약을 유지한다. 새 서버 Sandbox나 Native fallback은 만들지 않는다. 사전 staging/정리 시간은 프로세스 타이머와 별도이며 정확한 실행 검토에 포함해야 한다.

Runtime static flags/Mock 검증과 실제 enforcement는 다르다. 이번에는 Docker daemon/컨테이너를 실행하지 않아 현재 image·Python/native runtime·user namespace·cgroup·네트워크/정리 강제 가능성은 NOT_TESTED/UNKNOWN이다. 사용 가능 RAM이 2GiB+1GiB headroom보다 커도 실제 Worker peak 증거가 없으면 readiness는 BLOCKED다. 새로운 InferenceReadinessReport는 상태 보고서이며 IntegrationApproval이 아니다. 모든 관측이 채워져도 execution_authority=False를 유지한다.

## 검증 및 후속 승인

Mock 검증은 모델 manifest 누락/중복, 보조 파일 변조, RECORD 변조/누락/경로/원본 안전성, 의존성 충돌, Python ABI, RAM/PSI/namespace/승인 부족, 기존 Worker Timeout/OOM/정리, INITIAL/ADAPTATION 및 SQLite·Approval/Provider 경계를 포함한다. 합성 Baseline은 계속 SIMULATED이며 실제 Worker에 전달하지 않는다. M3 Worker 수 변경은 기존 구성 인터페이스 UNKNOWN으로 제외한다.

실제 CPU 추론 전에 다음 조건이 필요하다.

1. 별도 승인된 모델/JSON 원본 및 누락 Wheel 확보, 전체 모델 SHA-256과 원본 Wheel METADATA/RECORD/전이 closure 검증.
2. mpmath의 정확한 Runtime 호환성 근거와 전체 native ABI/라이선스 검토. 단순 Requires-Python 부재를 자동 허용하지 않음.
3. 동일한 모델/코드/이미지/입력·sequence budget에서 2GiB 이내 초기화·추론 Peak RSS 근거. 미측정 상태를 허용하는 Trial 정책을 자동 발급하지 않음.
4. 고정 CPU 이미지·Python/Docker/native 라이브러리 hash, remote-code-disabled/local-only·별도 namespace/cgroup/network/cleanup의 실제 근거.
5. 정확한 request/argv/입력·정책·구현·출력·ledger·예산·만료를 결합한 새 명시 승인. 기존 승인을 재사용하지 않음.

`execution-readiness-review.json`은 BLOCKED_NOT_EXECUTABLE이며 승인 ID/실행 명령/request는 null이다. 미확보 목록은 acquisition-gaps-review.json으로 구분했다. 이번 자료는 다운로드·설치·추론·OpenAI·Tool·PACKAGE 승인으로 전환되지 않는다. 기본 DISABLED, 기존 Core/Evaluator/Baseline/Runtime/Managed 정책 및 Phase 6A 상태를 유지한다.
