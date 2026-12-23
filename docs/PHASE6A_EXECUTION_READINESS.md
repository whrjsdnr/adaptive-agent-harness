# Phase 6A — SOC 설치 실행 준비 (2026-10-16)

설치 상태는 **BLOCKED**, Phase 6A는 **INCONCLUSIVE**다. 이 단계에서는 실제 SOC/SDK
39개 Wheel 설치, Setuptools Hook 재실행, SOC import/추론, 다운로드, 이미지 build 및
commit/push를 하지 않는다. 과거 검증 기록과 원본을 보존한다.

## 다중 배치 실행과 검증

기존 PortingManager / SecureOfflineInstallationExecutor / DockerBuildSandbox를 확장한다.
`SecureOfflineInstallationPlan`은 선택적인 `batches`와 `layouts`를 정확한 승인 hash에
포함한다. 필드가 비어 있는 과거 명세의 직렬화는 유지한다. 소스/모델과 Runtime/uv/Wheel
재검증, 일회 실행 원장, 승인 만료, container cleanup과 원본 보호 경계는 그대로 사용한다.

전체 Wheel의 원본 METADATA에 대해 Marker/Extra/버전/루트 요구사항 폐쇄를 검증하고,
각 배치의 의존성이 이전 배치 또는 같은 배치에 있는지 확인한다. 누락·중복·순서·lock·명령·
Wheel/layout hash 변조를 거절한다. SOC 정적 계획은 35개 + 4개이며, 마지막 4개는
`setuptools`, `torch`, `network-security-ai`, `security-ai`다. 39개를 모두 설치하기 전의
부분 환경을 Agent 기능 검증에 사용하지 않는다.

Guest는 배치 전후 파일 inventory를 비교한다. 이전 파일 변경을 거절하며 배치별 파일
Manifest와 hash/상태, uv 종료 코드를 Receipt에 남긴다. 두 번째 배치 실패 시 첫 배치의
Manifest는 증거로 남지만, 설치 환경 전체는 컨테이너와 함께 폐기한다. cleanup이 불명확하면
UNKNOWN이며 자동 재시도하지 않는다. 영속 환경 전환/active pointer 변경은 없다.

`installation_layout`은 PEP 427 `.data`의 purelib/platlib/data/headers/scripts를 명시적으로
venv 내부에 mapping한다. 예약 경로, startup module, 충돌, traversal, link를 거절한다.
원본 파일 hash, 통제된 Python shebang 재작성, uv가 생성한 console script를 구분한다.
console entry point는 module:attribute 메타데이터를 검증하고, 고정 uv launcher AST 및
정확한 interpreter/trampoline과 비교한다. launcher와 설치된 패키지는 실행/import하지 않는다.
GUI launcher 등 미지원 형식은 차단한다. RECORD는 venv 내부의 **해당 Wheel 소유 파일**만
참조할 수 있고, 재배치된 파일의 hash/크기와 누락·중복을 확인한다.

고정 uv 오프라인/no-index/no-build/no-deps/require-hashes 정책과 동시성 1을 유지한다.
`--no-deps`는 제약 무시 허용이 아니다. 전체 및 prefix 폐쇄 검사와 별도로 함께 적용한다.

## 시작 코드와 Credential

기본 거부를 유지한다. pandas 파일 1개와 scikit-learn 파일 2개는 기존 오탐 근거를
정확한 Wheel/member/rule/scanner/환경 및 새 설치 context hash에 결합한 **승인 후보**다.
실제 예외는 발급하지 않는다. pydantic 파일 1개는 UNKNOWN이며 계속 차단한다.
실제 Credential 값은 로그에 기록하지 않는다.

Setuptools 84.0.0의 과거 PASS는 정확한 Python 3.12.14/Runtime/라이브러리/Wheel/Hook/
Docker evidence와 연결된 **explicit site.addsitedir 진단**이다. 최종 39개 환경의 자연 시작을
검증한 결과가 아니다. package .pth는 현재 실행기에서 계속 차단한다. 새 예외/최종 자연
시작 범위 검증 및 이를 처리하는 별도 승인 경계가 필요하다. Fixture의 uv scaffold Hook은
기존과 같이 정확한 hash 확인 후 quarantine하며 실행하지 않는다.

## Host 자원과 저장 공간

호스트 RAM/가용 RAM/CPU는 HostProfile과 `/proc/meminfo`로, cgroup v2 limit/headroom은
현재 그룹과 보이는 조상에서, Docker 용량은 로컬 daemon에서 읽는다. 디스크 여유는 statvfs,
tmpfs 지원은 `/proc/filesystems`에서 관측한다. 미확인 항목은 Fact UNKNOWN이다.

이번 호스트와 Docker RAM 총량은 **8,192,147,456 bytes (약 7.63GiB)**, CPU는 12개다.
요청한 8GiB는 **8,589,934,592 bytes**로 총량보다 크다. 가용 RAM은 시점에 따라 변한다.
따라서 8GiB RAM/4GiB tmpfs 제안은 이 호스트에서 BLOCKED다. 현재 정책의 tmpfs <= RAM/2
검사를 완화하거나 조용히 더 작은 제한으로 바꾸지 않는다. 정확한 측정값/UTC 시점은
`host-capacity.json`에 기록한다. 메모리 여유는 예약 또는 설치 peak RAM 실측이 아니다.

기존 정적 추정은 archive 582,722,334 bytes, 선언 해제량 1,421,423,795 bytes,
출력 최소 추정 3,553,597,864 bytes다. RO 입력 사본 제안 1GiB와 출력/export/여유를 포함한
**7GiB 영속 디스크 대안**도 검토한다. 디스크 여유만으로 hard quota·UID 10001 접근 권한·
부분 실패 cleanup·inactive export가 검증되지는 않는다. 이 Backend는 미구현/미검증이며
BLOCKED다. 임의 writable bind를 quota 대안으로 사용하지 않는다. 실제 SOC 설치 크기와
peak RAM/임시량, Native ABI는 여전히 UNKNOWN이다.

## Sandbox와 검증 범위

기존 고정 로컬 이미지/도구와 외부의 고정 Python 3.12.14 Runtime을 사용한다.
UID/GID 10001, network none, RO root/입력, cap-drop ALL, no-new-privileges,
CPU/RAM/swap/PID/timeout 제한, UID 10001 출력 tmpfs의 강제 크기 제한을 유지한다.
User Namespace는 SHARED다. 별도 User Namespace 필수 정책에서는 차단한다.
SOC 소스/모델은 설치 컨테이너에 노출하지 않는다. Docker Socket도 노출하지 않는다.

실제 Docker Fixture는 opt-in으로만 실행한다. 35+4 검증은 **작고 무해한 Fixture 39개**이며
SOC 의존성을 설치한 것이 아니다. import/launcher를 실행하면 실패하는 payload를 사용한다.
정상 35+4, `.data`/console 생성 파일, 두 번째 배치 실패 후 전체 rollback, 기존 정상 설치와
ENOSPC 및 timeout cleanup을 검증한다. CPU 1/RAM 512MiB/PID 16/출력 32MiB의 결과를
대규모 SOC 설치나 8GiB 예산 성공으로 확대하지 않는다. 실제 OOM은 유발하지 않으며,
메모리 부족/실패 상태는 단위 테스트와 실제 자원 관측을 구분한다.

```bash
.venv/bin/python -m pytest -q
.venv/bin/python -m pytest -q tests/integration/test_offline_installation_sandbox.py \
  --run-installation-fixture
.venv/bin/ruff check .
.venv/bin/ruff format --check .
git diff --check
```

## 다음 승인 전 조건

1. pydantic UNKNOWN 해소 또는 deny 유지, 오탐 후보 3개에 대한 명시적인 운영자 결정.
2. 실제 host에서 강제 가능한 저장 Backend 선택. 영속 disk quota/UID/cleanup/inactive export
   Fixture를 먼저 구현·검증하거나, 호스트 용량 변경을 별도로 승인받아야 한다.
3. 최종 환경의 Setuptools 자연 시작과 package .pth 처리에 대한 정확한 새 승인 계획.
4. 공유 User Namespace 수용 여부와 최종 자원·명령·입력·실행기 hash에 대한 새 설치 승인.

`artifacts/phase6a-execution-readiness-20261016/`에 원본 재검증, 배치와 파일 mapping,
Credential 후보, 과거 Hook 범위, Host 측정, Fixture Receipt, 테스트 로그와
`next-soc-installation-approval-review-BLOCKED.json`을 보존한다. 이 자료는 실행 권한이 없는
BLOCKED 검토안이며, 현재 조건에서 실제 설치를 승인 가능한 READY 명세로 제시하지 않는다.
