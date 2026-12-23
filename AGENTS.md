# 개발 규칙 및 아키텍처 원칙

Phase17-R14B의 LLVM 예외는 정확 DEB·ELF·RUNPATH·가상 RootFS 지문에 결합한 정적 승인만 준비한다.
`/usr/lib/lib` 부재와 root 소유 디렉터리·고정 별칭·공급자 조건을 보존하며 실제 Mount/Loader 권한을
부여하지 않는다. 기존 HALTED 기록·41개 DEB를 보존하고 새 정확 SHA 전에는 예외를 활성화하지 않는다.

Phase17-R14는 [ARM64 시스템 DEB·Runtime 폐쇄](docs/PHASE17_R14_ARM64_SYSTEM_DEBS.md)를 따른다.
고정 Debian DEB41개(arm64 37/all 4)·44,707,596bytes의 확보·정적 검사는 기존 HTTPS/Session/Audit
경로를 재사용한다. Valid-Until 부재의 freshness UNKNOWN을 설치/Runtime 신뢰로 승격하지 않는다.
실제 파일·심볼·충돌·Payload/Mount·Pydantic 환경 결합 전 Runtime은 BLOCKED_NOT_REQUESTED다.
Phase18 X86_CORE_ACCEPTED는 고정 인수 기준 Revision의 증거로 보존하며 새 코드 실행으로 승계하지 않는다.

Phase17-R13은 [ARM64 closure·최종 인수 준비](docs/PHASE17_R13_ACCEPTANCE.md)를 따른다.
야간 작업 의사 표시는 정확 SHA 승인 대체물이 아니다. Debian 메타데이터는 기존 Session/Audit/HTTPS
경로의 제한된 adapter로 확보하며 서명 없는 by-hash URL·DEB 수량을 추정하지 않는다.
과거 보고서 해시 검증은 현재 Runtime/장치 검증이 아니다. 인수 절차 준비와 최종 인수 성공을 구분한다.


Phase17-R12는 [ARM64 시스템·QEMU 자식 실행](docs/PHASE17_R12_SYSTEM_RUNTIME.md)을 따른다.
Ubuntu amd64 인덱스를 Debian13 ARM64 공급 증거로 사용하지 않는다. Base에 결합된 Debian
키링으로 서명·압축/해제 인덱스 SHA를 검증하며 명시되지 않은 버전·대안·Base 교체는 HOLD다.
QEMU 자식은 기존 MeasuredChild/Stop 경로를 재사용하고 정확한 파일/Architecture/UID를
검증한다. 코드·Mock 성공은 QEMU 실행 검증이 아니며 부족한 공급자/콘텐츠/Mount가 있으면
검토는 BLOCKED_NOT_REQUESTED다. 새 정확 SHA 승인 전에는 네트워크나 Runtime을 실행하지 않는다.

Phase17-R11은 [ARM64 Native 통합 경계](docs/PHASE17_R11_NATIVE_INTEGRATION.md)를 따른다.
R10 Base/QEMU와 기존20개 패키지 증거를 재사용하며 SONAME 카탈로그 일치를 실제 Loader
성공으로 승격하지 않는다. 해시 접미사 라이브러리는 다른 SONAME의 대체 제공자가 아니다.
누락 제공자·심볼 ABI·명시적 QEMU 자식 실행·Mount·콘텐츠 결합 전에는 실행 검토를
BLOCKED_NOT_REQUESTED로 유지한다. 새 정확 SHA 승인 없이 QEMU/Docker/Agent를 실행하지 않는다.

Phase17-R10은 [Base/QEMU Artifact 취득 경계](docs/PHASE17_R10_FOUNDATION_ACQUISITION.md)를 따른다.
취득·정적 검증과 ARM64 Runtime 승인을 분리한다. 고정 Base와 QEMU DEB만 새 정확 SHA
승인 후 요청한다. Registry 인증/redirect도 예산에 포함하며 CDN에 Authorization을 전달하지 않는다.
기존 승인/Audit/OCI 파서를 재사용하고 Wheel/ZIP·Pydantic/RPATH·Mount 권한은 확대하지 않는다.

Phase17-R9는 [ARM64 Execution Foundation](docs/PHASE17_R9_ARM64_FOUNDATION.md)을 따른다.
과거 공식 Base 메타데이터의 Digest·크기는 취득 후보이며 실제 Manifest/RootFS·Loader 검증이 아니다.
명시적 QEMU는 foreign subprocess 자동 지원으로 간주하지 않으며 전역 binfmt를 변경하지 않는다.
정확한 Base/Loader/QEMU 바이너리·Mount·콘텐츠·명령·예산 결합 전에는 통합 준비를
BLOCKED_NOT_REQUESTED로 유지한다. 기존 Artifact·세션·Phase6A 판정을 보존한다.

Phase17-R8은 [ARM64 Runtime Closure](docs/PHASE17_R8_ARM64_CLOSURE.md)를 따른다.
기존6개 순수 Python ZIP은 Manifest SHA·원본 파일/RECORD/라이선스를 재검증해 재사용한다.
Debian Depends와 upstream Requires-Dist를 구분하며 정적 BOUND_RUNTIME 메타데이터는
실제 ARM64 Import나 재사용 승인이 아니다. QEMU 후보는 로컬 서명 APT 메타데이터이며
DEB/실행 바이너리 확보로 표시하지 않는다. Base/Loader/Mount·콘텐츠 결합 전에는
Lock/Harness/실행 검토를 BLOCKED로 유지하고 기존 HALTED/COMPLETE 세션을 재사용하지 않는다.

Phase17-R7는 [ARM64 Lock·실행 환경 준비](docs/PHASE17_R7_ARM64_RUNTIME_PREPARATION.md)를 따른다.
R6C 9개 정적 Artifact와 pandas396개 파생본, 기존 순수 Python/OCI 파일 인벤토리를
재사용한다. Wheel 해시·인벤토리 해시·실제 Runtime 승인을 구분하며 QEMU/binfmt는
읽기 전용으로 관측한다. Base/Loader/콘텐츠·Mount 결합이 없으면 준비 Lock과 Harness는
BLOCKED_NOT_INSTALLABLE/NOT_EXECUTABLE이다. 미완성 검토 SHA는 실행 승인이 아니다.
기존 RPATH·Pydantic 승인을 ARM64 Runtime으로 확대하지 않으며 Phase6A를 유지한다.

Phase17-R6는 [ARM64 Artifact 확보·Lock 경계](docs/PHASE17_R6_ARM64_ARTIFACTS.md)를 따른다.
R5 JSON·Receipt·Audit를 재사용하고 9개/103146198bytes의 정확 URL·SHA만 새 검토에 고정한다.
기존 Wheel 실행기·RECORD·콘텐츠·ELF·Resolver·Porting Manager를 확장하며 다운로드는
신규 정확 SHA 승인 전 금지한다. 실패 파일은 격리 보존하고 콘텐츠 예외를 자동 부여하지 않는다.
순수 Python 새 환경 승인·전체 대상 의존성·Base/Loader가 미확정이면 Lock/Harness를 승격하지 않는다.
Docker/QEMU/설치/이미지 생성과 기존 COMPLETE/HALTED 세션 재사용은 이 범위에 포함하지 않는다.
R6 prefix-limit 복구는 기존5개 SHA/RECORD·HALTED 기록을 보존하며 ARM 전용 제한 문자열
window를 오프라인 검증한다. 후속4개/70807451bytes 요청은 새 정확 SHA 승인 대상이며
기존 세션 잔여 예산으로 재실행하지 않는다. Managed 기본 prefix·콘텐츠 정책은 유지한다.
R6 OpenCV 후속은 고정 Wheel·5개 ELF·가상 Archive 경로의 정적 RPATH 승인만 새 SHA에
결합한다. 기존6개 재사용·잔여3개/23422956bytes 요청과 Runtime 경로 승인을 구분하며
전역 $ORIGIN 정책·콘텐츠 정책은 유지한다. 실제 Mount·Loader·ARM ABI는 UNKNOWN이다.
R6B는 기존7개 원본·pandas 파생 ZIP396개 파일을 별도 증거로 결합한다. 원본 pandas는
콘텐츠 BLOCKED를 유지하고 파생 ZIP은 정적 재사용만 새 SHA에 승인한다. 잔여2개/
8218610bytes 외 요청·Runtime Mount/Import는 금지하며 최종 Lock은 UNKNOWN을 보존한다.
R6C는 Pillow Wheel·8개 ELF·pillow.libs 가상 경로만 별도 정적 RPATH 계약에 고정한다.
OpenCV/Pillow 승인 교차 적용·전역 $ORIGIN 완화는 금지한다. 기존8개와 pandas 파생본을
재사용하고 pydantic-core1개/1951772bytes만 새 정확 SHA 승인 후 요청한다.

Phase17-R5는 [ARM64 의존성·실행 준비 계약](docs/PHASE17_R5_ARM64_PORTING.md)을 따른다.
기존 Generator·Resolver·Porting Manager·메타데이터 실행기와 Audit를 재사용한다.
x86 해시·소스 METADATA를 ARM Artifact/ABI 증거로 승격하지 않는다. 대상 Image·전체
의존성·승인이 없으면 Harness 물질화·QEMU 실행을 차단한다. 공식 메타데이터 9건 조회는
별도 정확 SHA 승인 대상이며 Wheel 다운로드·설치·에뮬레이션 승인이 아니다.
기존 COMPLETE/HALTED 기록과 Phase6A BLOCKED/INCONCLUSIVE를 보존한다.

Phase17-R4는 [프레임 루프 Stop·부분 결과 계약](docs/PHASE17_R4_MID_PROCESSING.md)을 따른다.
원본 Agent를 수정하지 않고 지원 realtime CLI·고정 소스의 읽기 전용 진행 관측을 사용한다.
실제 카운터 진행과 SIGTERM 시 활성 프레임 루프 증거가 없으면 Mid-processing VERIFIED를
부여하지 않는다. PARTIAL/INTERRUPTED/INVALID를 COMPLETED로 승격하지 않는다.
R2 ABI 증거 재사용과 실행 승인을 구분하고, 새 정확 SHA 승인 전 Live/QEMU를 실행하지 않는다.
ARM64 계획 검증은 배포 가능성·실제 ABI/장치 성공이 아니다. 기존 결과·Phase6A 판정을 보존한다.

Phase17-R2/R3는 [Scheduler Stop·ARM64 준비 경계](docs/PHASE17_R2_R3_LIFECYCLE_PORTING.md)를 따른다.
기존 Host Manager·Vision 실행기·Authority·Audit·SQLite를 재사용한다. 새 검토 SHA 승인 전
Docker·Agent·QEMU를 실행하지 않는다. 실제 Agent PID/시작 식별자·SIGTERM·종료 -15·자손/cgroup
정리·독립 복원이 없으면 Live Stop VERIFIED를 부여하지 않는다. 시작 직후 Stop과 프레임 처리 중
Stop을 구분하고, 확인 실패 시 예약을 보존한다. ARM64 정적 조사 완료를 호환성·에뮬레이션·실장치
성공으로 승격하지 않는다. 기존 R1 결과·Ledger·Managed 정책·Phase6A 판정을 보존한다.

Phase17-R1은 [실행 검증 준비 경계](docs/PHASE17_R1_VALIDATION.md)를 따른다.
기존 Vision 실행기·CandidatePlanner·ABBA·Host Manager·SQLite를 재사용한다.
22 Benchmark/5 Harness/5 Probe/5 Scheduler 카운터와 실패·pending을 별도 보존한다.
고정 합성 AVI Benchmark와 실제 Camera/ARM 장치 검증을 구분하고, 새 정확 SHA·외부
승인 전에는 Docker·Agent를 실행하지 않는다. 새 Baseline·최종 CPU/RSS·출력 동등성·
독립 복원이 없으면 평가 HOLD다. 원본·기존 Ledger와 Phase6A 판정을 보존한다.

Phase 17은 [Hardware 적응·Edge 준비 경계](docs/PHASE17_EDGE_ADAPTATION.md)를 따른다.
기존 분석기·Compatibility·Generator·Porting·Benchmark·Host Manager·SQLite를 재사용한다.
RESOURCE_SIMULATION/정적 적합성/실제 Runtime/실장치를 구분하며 UNKNOWN을 PASS로 승격하지 않는다.
기본 FIFO·Managed 정책을 유지하고 우선순위는 새 로컬 Manager의 명시적 opt-in만 허용한다.
8시간·20회 등 제안 예산은 실행 승인이 아니다. 새 정확한 SHA·입력·명령·유효 세션 전에는
Docker·시뮬레이션·에뮬레이션·이미지 생성을 하지 않으며 기존 HALTED 기록을 보존한다.

Phase 16-L은 [실제 Camera E2E 경계](docs/PHASE16L_CAMERA_E2E.md)를 따른다.
Phase16K 완료 세션·원본·정적/Live 증거를 보존하고 신규 정확한 SHA 승인 전에는
Gazebo·ROS·Agent Live를 실행하지 않는다. 실제 Discovery·원본/ROS 수신·Adapter·
원본 MOG2 처리·Collector·독립 SQLite 복원·Cleanup을 각각 확인한다. 기존 실행기와
Audit/예약을 재사용하며 단일 network none 컨테이너의 loopback 통신도 Live로 검증한다.
Topic 선언·합성 AVI·과거 Standalone 성공을 Camera E2E로 승격하지 않는다.


Phase 16-K는 [실제 Vision Standalone 준비 경계](docs/PHASE16K_VISION_STANDALONE.md)를 따른다.
Phase16-J 의존성·합성 디코더 VERIFIED를 실제 Agent 처리로 승계하지 않는다. 원본의
pandas·matplotlib pin과 동일 이미지 CP312 Import 증거가 없으면 실행을 차단한다.
기존 Generator/Builder/Collector/SQLite를 재사용하며 새 정확한 승인 전에는 Docker·Agent를
실행하지 않는다. 원본·과거 HALTED 기록과 Phase6A BLOCKED/INCONCLUSIVE를 보존한다.

Phase 16-J는 [명시적 Bridge 실행·Camera 준비 계약](docs/PHASE16J_CAMERA_READINESS.md)을 따른다.
기존 설치 이미지의 명시적 명령 ABI 성공과 원본 Config 수용을 구분한다. Helper·ABI
증거를 재사용하되 토픽·영상·Agent 처리·의존성·새 세션이 미검증이면 Camera E2E를
승격하지 않는다. Export·Load·재설치·재컴파일을 준비의 기본 단계로 추가하지 않는다.

Phase 16-I는 [공식 Bridge 의존성 Closure](docs/PHASE16I_BRIDGE_CLOSURE.md)를 따른다.
검증된 Helper를 재컴파일하지 않는다. 공식 서명 인덱스·정확한 OCI 설치 상태·APT 해결
증거 없이는 의존성 LOCKED를 부여하지 않으며, 메타데이터 승인을 DEB 다운로드·설치·
파생 이미지·영상 Live 권한으로 확대하지 않는다. 기존 이미지·기록·Managed 정책을 보존한다.

개인용 Bridge 목표 기반 DEV_TEST는 같은 명세의 `BRIDGE_CONFIG_AND_ABI` 계약을 따른다.
정확한 목표 검토 SHA와 SESSION_OPEN·BUILD_IMAGE·INVOKE_TOOL·TERMINATE_AGENT 승인
후에만 새 append-only 목표 Authority를 활성화한다. 예산 예시는 권한이 아니다.
범위 내 일반 오류는 새로운 원인 분석·허용된 코드 revision·현재 회귀 증거와 함께
누적 예산에서 재시도할 수 있다. pending/실패 시도·세션 Clock·활성화 마커는 재시작에도
보존한다. OOM·압박·Audit·무결성·소유권·Cleanup·범위 위반은 목표 세션을 HALT하며
종료된 Authority를 초기화하거나 자동 재부여하지 않는다. Managed 정책은 유지한다.

Load 우회의 `BRIDGE_EXISTING_INSTALL_DIRECT_ABI_PROBE`는 별도 정확한 SHA의
SESSION_OPEN·INVOKE_TOOL·TERMINATE_AGENT 승인으로 기존 설치 이미지를 읽기 전용으로
검사하는 단일 세션이다. 이미지 생성·Load·설치는 0회이며 원본 Config 실패 판정을
변경하지 않는다. 가상 RootFS 검사·명시적 진입점 ABI·독립 RootFS 실행을 구분한다.

Phase 16-H는 [Camera Runtime Closure 경계](docs/PHASE16H_CAMERA_CLOSURE.md)를 따른다.
OCI 패키지/ABI Probe·선택 Helper 컴파일도 새 정확한 SHA 승인·유효 세션 전에는 실행하지 않는다.
출력 Schema/합성 AVI 검사와 실제 Agent 처리 증거를 구분하고 기존 성공 이미지·기록을 보존한다.
엄격 Simulation Audit는 `commit_barrier`의 실제 COMMIT 증거를 사용하며 Research 전용
`durable_at`을 기다리지 않는다. 최종 성공은 Queue Drain·Checkpoint·별도 프로세스
Receipt/Ledger 복원까지 확인한다. 기존 HALTED claim은 새 검토·세션으로 대체하되 보존한다.
Helper의 `LIVE_CP_V1`은 tmpfs에 대한 Docker cp 제약으로 실패했으며 재사용하지 않는다.
`PERSISTENT_BIND_V1`은 기존 /work 컴파일 후 전용 /artifacts Mount에 임시 복사·fsync·검증·
덮어쓰기 없는 원자적 rename을 수행한다. UID/GID·디렉터리 inode·권한은 새 검토에 결합하고
비공개 상위 경로의 새 출력 디렉터리만 RW로 제공한다. 호스트 해시와 Cleanup 이후 보존,
Receipt/Ledger 복원까지 확인한다. Bridge 소스 버전은
DEB Lock이 아니며 공식 서명·인덱스·전이 의존성·OCI ABI 증거 없이는 LOCKED/VERIFIED가 아니다.

Phase 16-G는 [카메라 선택·파일 영상 입력 계약](docs/PHASE16G_CAMERA_INPUT.md)을 따른다.
선택 모델·지원 helper·자원 해시는 신규 scope에 결합한다. 파일 Adapter의 합성 프레임
검증은 카메라/Agent Live 증거가 아니다. 원본 Timestamp와 CFR 파일 시간축을 구분하며,
Bridge ABI·디코더·출력 수집과 유효 세션이 없으면 기존 실행 차단을 유지한다.

Phase 16-F는 [카메라·ROS 2 Bridge 검토 경계](docs/PHASE16F_CAMERA_BRIDGE.md)를 따른다.
기존 모델의 선언과 실제 영상 수신을 구분한다. 단방향 Image/CameraInfo 검토 계획은
설치·ABI·DATA_FIT·Live 승인이 아니다. 소진된 16-E 권한과 기존 Artifact를 재사용하지 않는다.

Phase 16-E의 [센서 Discovery 경계](docs/PHASE16E_SENSOR_DISCOVERY.md)를 따른다.
기본 실행 모델과 설치된 다른 모델을 구분하고, 선언·Graph·수신·Agent 입력을 각각 기록한다.
새 정확한 SHA 승인 전에는 센서 Discovery Live를 실행하지 않는다.
Permission Recovery의 신규 scope는 지원 트리 UID/GID·Traverse·파일 Read/Execute·
Mount·inode/mode/hash 접근 계약을 생성 전에 검증하고 정확한 검토에 결합한다.
실패한 0700 트리와 소진된 실행 상태를 수정하거나 재사용하지 않는다.

Phase 16-D는 [데이터 호환성·센서 Adapter 경계](docs/PHASE16D_DATA_COMPATIBILITY.md)를 따른다.
센서 선언·Topic 선언·실제 수신·Agent 입력을 구분한다. 필수 DATA_FIT INCOMPATIBLE은
Harness 생성을 차단하며 UNKNOWN·오프라인 ADAPTABLE을 Live/실행 PASS로 승격하지 않는다.
기존 CompatibilityEngine·SimulatorAdapter·Generator·SQLite·TUI를 재사용한다.

현재 주력은 **Adaptive Agent Harness — Edge Agent Incubation & Porting Platform**이다.
기존 드론·로봇 Agent의 Harness 생성·탑재·센서/ROS 2 연결·적응·포팅을 지원한다.
Research Agent는 범용 Python 실험 이력으로 보존하고 신규 개발·빌드·Live를 중단한다.
아래 Research R1/R2 규칙은 보존된 과거 실험의 경계이며 신규 실행 지시가 아니다.
FILE_CLI/파일 출력과 JSONL/ROS 2 입력을 구분하며 의미 없는 텔레메트리 변환을
만들지 않는다. [현재 Edge 통합 경계](docs/PHASE16_REAL_AGENT.md)를 따른다.

Phase 16은 [실제 Agent 등록·엣지 준비 경계](docs/PHASE16_REAL_AGENT.md)를 따른다.
캐시 제외 규칙을 분석·등록에 일관되게 적용하고 원본·Lock·UNKNOWN을 보존한다.
실제 프로젝트 등록/정적 패키지 검증을 사용자 Agent의 Simulation Live나 장치 적합성으로
승격하지 않는다. 입력 의미가 다른 Agent에 임의 Topic 변환을 만들어 성공을 선언하지 않는다.
Research Agent 단독 실행은 [R1 계약](docs/PHASE16_R1_RESEARCH_STANDALONE.md)을 따른다.
원본 그래프 실행·Mock 검색·실제 검색을 구분하고 플랫폼 조건부 Lock 검사를 재사용한다.
로컬 venv 검증을 OCI 내부 설치/ABI/실행 승인으로 승격하거나 종료된 세션을 재사용하지 않는다.
Research R2는 [봉인된 OCI 실행 계약](docs/PHASE16_R2_RESEARCH_OCI.md)을 따른다.
기존 CLI·LangGraph·공식 Mock 검색을 사용하고 새 정확한 SHA 승인 4종 전에는 실행하지 않는다.
별도 Runtime Bundle은 기존 SourcePath·Managed 정책을 완화하지 않으며, 준비 Audit 복원을
실제 Agent 결과 복원으로 승격하지 않는다. 새 세션 예산과 기존 Ledger를 보존한다.
2026-10-27 R2 복구는 같은 명세의 `R2_RECOVERY_V1` 독립 세션을 사용한다.
기존 1/1 HALTED·157행/155집계를 보존하고 새 3 OCI 준비/빌드·2 Probe·5 Agent·60분
검토의 정확한 SHA 승인 4종 전에는 활성화하지 않는다. 늦은 COMMIT의 실제 저장량과
예산 내 완료량을 구분하며 Audit 배출 복구가 실패한 실행의 성공 판정을 만들지 않는다.

Phase 15는 [사용자 Agent 등록·Harness 부화·포팅 흐름](docs/PHASE15_USER_ONBOARDING.md)을
따른다. 기존 Analyzer/Core/PortingManager/Generator/Builder/Maps/Simulation/SQLite/TUI를
재사용한다. 하드웨어 선언·정적 패키지와 실제 장치/사용자 Agent/맵 Live 검증을 구분한다.
Benchmark는 선택 사항이며 생략한 기능 시험을 적응 평가로 승격하지 않는다. 새 실행은
새 정확한 검토 SHA와 유효한 DEV_TEST 세션에 결합하고 종료된 Phase 14/R1을 재사용하지
않는다. 원본·기존 증거·Managed 정책과 Phase 6A BLOCKED/INCONCLUSIVE를 보존한다.
Standalone Fixture는 `harness generate --runtime-state`로 생성한 정확한 패키지·명령·
읽기 전용 Mount를 새 검토에 고정한다. `simulation run`만 승인 3종을 검증한 후 실행하며
1회/900초의 영속 예산을 초기화하지 않는다. Agent 계측과 전체 Harness 공유 자원 상한을
구분하고 기존 same_harness_executed=false 증거를 Standalone 성공으로 승격하지 않는다.

Phase 14는 [사용자 Agent 부화·시뮬레이션 적응 명세](docs/PHASE14_SIMULATION_INCUBATION.md)를
따른다. 기존 Core/Maps/Generator/Adapter/Runner/Benchmark/Porting/SQLite/TUI를
재사용하며 USER/FIXTURE와 USER/VERIFIED_DEFAULT 맵 증거를 구분한다. 준비·조회는
실행 권한이 아니며 완료된 Phase 13 세션을 재사용하지 않는다. 입력 지문·안전한
종료·Collector·최종 CPU/수명 메모리 없는 적응은 HOLD다. 원본·Managed 정책과
Phase 6A BLOCKED/INCONCLUSIVE를 유지한다.

Phase 14-R1의 캡처·고정 입력 재생 Benchmark는 같은 Phase 14 명세의 R1 경계를
따른다. Phase 11의 5개 ABBA 블록·블록 Bootstrap을 재사용한다. 새 23개 컨테이너/
30분 검토는 REQUESTED일 뿐이며 정확한 새 SHA와 승인 3종 전에는 활성화하지
않는다. 기존 종료 세션을 재사용하지 않고, 원본 Agent·Managed 정책을 유지한다.
수명 RSS+Swap·최종 CPU·동일 입력·정리·Audit 근거가 없으면 HOLD다.

Phase 13 개인용 자율 Simulation DEV_TEST는 명시적 사용자 세션 지시가 있을 때
[세션 정책](docs/PHASE13_AUTONOMOUS_SIMULATION.md)을 따른다. 기존 정확한 SHA의
1회 실행 계약은 유지하고, 별도 영속 세션 Authority가 승인된 범위에서 새 실행별
승인 3종을 발급한다. 최대 10회/90분/동시 1개, CPU 2코어/RAM 3GiB/PID 128,
Network none/Balanced Watchdog/외부 다운로드 금지이며 실패도 누적한다.
세션 재시작은 예산을 초기화하지 않는다. 안전·무결성·Audit·Cleanup 실패는
세션 중단으로 기록한다. Managed Runtime과 Phase 6A BLOCKED/INCONCLUSIVE는 유지한다.

Phase 8C는 [실측 최적화 준비 명세](docs/PHASE8C_INCUBATION.md)를 따른다. 기존 Host/FIFO/Runner/Incubation/Evaluator를 재사용하며 새 고정 작업 Baseline 승인 후 실측 근거로 후보를 계획한다. Baseline과 후보는 별도 정확한 SHA 승인 대상이며, 현재 새 실행은 0회다. CPU 최종량·수명 RAM peak가 UNKNOWN이면 strict 평가 HOLD를 유지한다. Phase 6A BLOCKED/INCONCLUSIVE와 기존 기록을 보존한다.

Phase 8B의 [실제 실행 통합 경계](docs/PHASE8B_INTEGRATION.md)를 따른다. 기존 SQLite/Host FIFO/Runner/Porting/후보 평가기를 재사용하고 REAL_PLATFORM_V1과 SIMULATED checkpoint를 구분한다. 새 REQUESTED 승인은 실행 권한이 아니다. 실제 Docker 통합은 새 구현·입력·명령·자원에 대한 정확한 검토 SHA 승인 후에만 수행한다. 이전 Phase 8A 6건의 Container 증거를 변경된 8B 경로의 검증으로 승계하지 않는다.

Phase 8A의 [실제 실행 기반](docs/PHASE8A_REAL_EXECUTION.md)은 기존 BaselineRunner/DockerCLI와 Host FIFO Handle을 연결한다. 정확한 만료 승인·해시·로컬 고정 이미지·의존성 없는 COPY 전용 조립·종료 확인 후 예약 반환을 요구한다. 실제 Docker 6개 Fixture는 새 검토 자료에 대한 명시 승인 전까지 실행하지 않는다. Mock/조회 경로에 실행 권한을 부여하지 않으며 Phase 6A BLOCKED/INCONCLUSIVE를 유지한다.

Phase 7L의 `aah` CLI는 기존 중앙 조회와 SQLite의 `read_only=True`를 재사용한다. [로컬 CLI 명세](docs/PHASE7L_LOCAL_CLI.md)의 checkpoint-only·writer BUSY·무변경 경계를 따른다. 조회를 위해 DB를 생성/복구하거나 Manager를 resume/중단하지 않는다. 저장된 RUNNING/FRESH를 현재 생존/안전의 증거로 표시하지 않으며 Phase 6A BLOCKED/INCONCLUSIVE는 유지한다.

Phase 7J는 기존 Host FIFO·Collector·SQLite를 재사용해 단일 Host의 Harness Registry·중앙 Python 조회·Harness별 위험/신선도 집계를 추가했다. [중앙 관리 명세](docs/PHASE7J_CENTRAL_MANAGEMENT.md)의 Mock/공유 예약·종료 미확인 보존 경계를 따른다. 실제 서버·SOC·분산 통신 검증이 아니며 Phase 6A 설치 BLOCKED/전체 INCONCLUSIVE를 유지한다.

Phase 7I는 기존 Host/FIFO·보고·MockWorkflow에 선택적 SQLite 저장·재시작 복원·명시적 전달 조정을 추가했다. [영속 상태·복원 명세](docs/PHASE7I_PERSISTENT_RECOVERY.md)의 단일 소유자/Mock 범위를 따른다. 활성 Run은 UNKNOWN과 예약을 보존하고 자동 재실행하지 않는다. Audit 체인 검사는 로컬 저장 무결성에 한하며 실제 SOC Audit 인증을 의미하지 않는다. Phase 6A 설치 BLOCKED/전체 INCONCLUSIVE를 유지한다.

Phase 7H는 기존 IncubationEngine·가설/후보 계획·비교 정책을 명시적 SIMULATED 경로로 재사용하고, 선택 결과를 Phase 7G Porting/FIFO/보안 보고까지 연결했다. [Phase 7H 명세](docs/PHASE7H_MOCK_OPTIMIZATION.md)의 예산·원본 보호·새 요청 검토를 따른다. MOCK_ACCEPTED는 실제 ACCEPTED/실행 승인이 아니며 Phase 6A 설치 BLOCKED/전체 INCONCLUSIVE를 유지한다.

Phase 7G는 기존 분석·Hardware/Porting 계획·FIFO·Mock SOC·중앙 주기 수신을 하나의 호출자 구동 Mock 워크플로로 연결했다. [Phase 7G 명세](docs/PHASE7G_MOCK_E2E.md)의 단계별 지문·고정 Fixture·가상 Clock·실패/정리 경계를 따른다. Mock 완료도 실제 실행 승인이나 VERIFIED가 아니며 Phase 6A 설치 BLOCKED/전체 INCONCLUSIVE를 유지한다.

Phase 7F는 기존 SOC 보고 검증을 재사용해 가상 Clock 기반 주기 수집·로컬 Envelope/Ack/Nack·중복/누락·제한된 재전송·메모리 Audit와 Host 조회를 연결했다. [Phase 7F 명세](docs/PHASE7F_CENTRAL_REPORTING.md)의 Mock/단일 프로세스 범위다. 보고 실패·STALE·불명 전달은 Agent 실행이나 자원 반환을 유발하지 않으며 실제 인증 통신·영속 보관은 미검증이다. Phase 6A 설치 BLOCKED/전체 INCONCLUSIVE를 유지한다.

Phase 7E는 SOC Runtime Adapter Port·SecurityReport 계약·제한된 메모리 수신함과 Host FIFO 조회 연결을 구현했다. Mock/SIMULATED와 실제 관측을 구분하며 보고서가 실행 승인·보안 판정·자원 반환을 수행하지 않는다. [Phase 7E 명세](docs/PHASE7E_SOC_REPORTS.md)의 읽기 전용/Mock 범위를 따른다. 실제 SOC 연결은 미검증이며 Phase 6A 설치 BLOCKED/전체 INCONCLUSIVE를 유지한다.

Phase 7D는 기존 HostHarnessManager에 단일 호스트 FIFO·공유 자원 예약·취소·상태 전이를 추가했다. 가용량 UNKNOWN과 종료 미확인 예약을 보존하고, 승인된 handle 경계와 기존 API를 유지한다. [Phase 7D 명세](docs/PHASE7D_HOST_FIFO.md)의 메모리/Mock 범위를 따른다. 실제 SOC/서버 실행 검증이 아니며 Phase 6A BLOCKED/INCONCLUSIVE는 유지한다.

Phase 7C는 기존 Porting 연결 계획에 8종 Connection Contract·명시 binding·지문 검증·환경 차이 비교와 메모리 기반 Mock 검증을 추가했다. 인증/스키마/필수 여부의 UNKNOWN을 보존하며 Mock 성공은 실제 연결·권한·승인이 아니다. [Phase 7C 명세](docs/PHASE7C_CONNECTIONS.md)를 따른다. Phase 6A 설치 BLOCKED/전체 INCONCLUSIVE와 기존 API·기록을 유지한다.

Phase 7B는 기존 Compatibility·Harness·Candidate Planner·Porting Manager를 확장하여 Evidence/Target 지문에 결합된 정적 Hardware 후보·적응 검토·연결 계획을 제공한다. UNKNOWN·자원 부족을 보존하고 실행/권한/성능 개선을 자동 승인하지 않는다. [Phase 7B 명세](docs/PHASE7B_HARDWARE_PLANNING.md)와 실행 검증의 구분을 따른다. Phase 6A BLOCKED/INCONCLUSIVE는 유지한다.

Phase 7A는 선택적인 `AgentAnalyzer.analyze(..., include_requirement_analysis=True)`와 source-bound 공통 요구사항 보고서, Harness/Porting/Planner 조회·검토 연결을 구현했다. 정적 구문·추정·명시 선언·UNKNOWN을 구분하며 실행/필수 자원·연결 권한으로 승격하지 않는다. 기본 API/legacy JSON·소스 지문은 유지한다. [Phase 7A 명세](docs/PHASE7A_REQUIREMENTS.md)를 따른다. Phase 6A 설치 BLOCKED/INCONCLUSIVE와 기존 기록은 유지한다.

## 프로젝트 목적과 현재 단계

Adaptive Agent Harness Incubation Platform은 **기존 Agent**와 목표 하드웨어를 분석하고, Container Harness를 생성하여 실제 실행·벤치마크 결과로 구성을 개선하는 플랫폼이다. Agent를 새로 생성하는 제품이 아니다.

현재 단계는 Phase 4 Baseline Runner와 Docker 실행에 더해 Phase 5A~5B 로컬 데이터 파이프라인·Replay·Harness 연결·실측 비교·병목 가설·실험 계획 계약을 구현한 상태다. Simulator 요구사항·Capability와 선택적 Adapter 인터페이스는 Mock 단위 검증만 제공한다. WSL2 reference fixture 검증은 사용자 Agent·목표 장비나 전체 MVP 인수를 의미하지 않는다. Phase 5C~5D에서 정확히 승인된 제한 설정 후보의 Docker 실행·평가·반복을 추가했다. Porting Manager는 로컬 데이터 준비·패키징·선택적 Mock Simulator 경계를 담당한다. 운영 자동 배포·Agent 코드 patch·복잡한 Scheduler는 없다. 예약 모듈 디렉터리는 구현 완료를 의미하지 않는다. 후속 구현은 [기능 요구사항](docs/PROJECT_SPEC.md), [아키텍처](docs/ARCHITECTURE.md), [개발 계획](docs/DEVELOPMENT_PLAN.md), [완료 기준](docs/ACCEPTANCE_CRITERIA.md), [Phase 5 안내](docs/PHASE5_FOUNDATION.md)를 따른다.

## 현재 개발 전략: 로컬 기능 우선

- 현재 개발환경은 사용자 제공 기준 WSL2/RAM 16GB/GPU 없음이다. 가용량은 실행 전 별도로 확인한다. Personal CLI·경량 패키징·승인된 실제 부화·SQLite 조회를 최우선으로 개발한다. 서버 이전은 후속 검증 단계이며 현재 기능 개발의 선행 조건이 아니다.
- [로컬 개발 전략](docs/LOCAL_FEATURE_FIRST.md)의 우선순위와 [개발 계획](docs/DEVELOPMENT_PLAN.md)을 따른다. 기존 분석기·Harness·Porting Manager·비교 엔진·HostHarnessManager를 확장하고 중복 모듈을 만들지 않는다.
- 기본 루프는 변경 모듈의 단위/Pydantic 계약/Mock 통합 테스트, Ruff lint·format, diff 검사다. 승인·무결성·권한·경로·자원/복구 경계 테스트는 생략하지 않는다. 전체 대규모 회귀와 서버 부하·심층 격리 검증은 DEFERRED_SERVER_VALIDATION으로 분리한다.
- 대규모 Docker 설치·SOC 39개 Wheel 설치·ML 추론·장시간 부하는 기본 루프에서 제외한다. 작은 Docker Fixture도 명시적으로 선택하고 기존 실행 승인 범위·이미지·입력·예산을 확인한다. 문서 또는 Mock 테스트 성공은 실행 승인이 아니다.
- Phase 6A의 설치 **BLOCKED**, 전체 **INCONCLUSIVE**를 유지한다. 검증된 Wheel 39개·모델·승인/실패/실험 기록과 미커밋 코드를 보존한다. 서버 계획만으로 상태를 승격하거나 기존 승인을 다른 환경에 재사용하지 않는다.
- 구현 여부와 실제 실행 검증 여부를 따로 기록한다. Mock·정적·소형 Fixture·실제 Agent/서버/목표 장비의 증거를 구분하고 미검증 항목을 VERIFIED로 표시하지 않는다.
- Host Manager는 단일 호스트의 최소 큐·제한된 동시성·예약/반환·조회/취소까지만 확장한다. 보안 하부 Agent는 연동/보고 계약과 수신 경계만 다루며 자체 판정 엔진을 구현하지 않는다.
- 실제 설치·모델 추론·외부 다운로드 및 Git commit/push는 해당 작업의 별도 명시적 승인 전까지 진행하지 않는다. 향후 서버 인수 조건과 현재 개발 작업 완료 조건을 혼동하지 않는다.

- 확보·검증한 Hatchling Backend Wheel 5개는 해시 재확인 후 재사용하고 재다운로드하지 않는다. [Personal Quickstart](docs/PERSONAL_QUICKSTART.md)를 따른다. 서버 코드/계약/테스트와 기본 격리 정책은 유지하며 개인용 Trial도 정확한 별도 승인 없이는 실행하지 않는다.

## 반드시 지킬 원칙

1. 사용자가 제공한 Agent를 입력으로 받는다. 플랫폼이 Agent를 새로 생성하지 않는다.
2. Agent 유형으로 최적화 처방을 고정하지 않는다. 유형은 관찰 정보이며, 후보는 실제 측정·실패 기록·목표 제약에서 도출한다.
3. 기준 실행을 확보한 뒤 후보를 생성하고, 실제 실행으로 비교한다. 추정치·모의 실행을 실측으로 기록하지 않는다.
4. 의존성, 환경 변수, 실행 명령, 자원 제한, 컨테이너 구성을 먼저 변경한다. Agent 코드 수정은 Harness 대안으로 해결할 수 없다는 근거가 있을 때만 제안한다.
5. Agent 코드 변경은 정확한 패치에 대한 명시적 승인, 변경 전후 테스트, 복구 가능한 원본, 검증된 롤백을 필수로 한다. 원본을 직접 덮어쓰지 않는다.
6. Scheduler는 단일 호스트 FIFO 큐, 제한된 동시성, 자원 예약, 상태 조회·취소만 다룬다. 분산 조정·우선순위 학습·클러스터 관리로 확장하지 않는다.
7. 별도 개발 중인 보안 하부 Agent는 계약과 어댑터 경계만 설계한다. 자체 보안 판정 엔진을 구현하지 않는다.
8. Hardware Porting Lite는 호환성 분석과 이식 패키지 생성까지만 제공한다.
9. 하드웨어 에뮬레이션, VM 실행, 실제 드론 배포는 후속 범위다. 목표 하드웨어가 없으면 그 장비에서의 성능은 미검증으로 표시한다.
10. 실행하지 않은 테스트와 기능을 완료라고 보고하지 않는다. 실패·skip·미실행·환경 차단을 구분한다.

## 작업 공간과 변경 관리

- 먼저 현재 경로, 기존 파일, 적용되는 개발 지침을 확인한다. 기존 파일·사용자 변경·관리용 숨김 디렉터리를 임의로 삭제하거나 덮어쓰지 않는다.
- 쓰기 전 대상 파일의 존재와 내용을 확인한다. 기존 문서를 수정할 때는 필요한 범위만 편집한다.
- 이 작업 공간의 `.agents/`, `.aws/`, `.codex/`는 환경 관리 영역이며 임의로 초기화·권한 변경·재생성하지 않는다. `.git/`는 저장소 메타데이터로 보존한다. 매 작업에서 실제 Git 상태·원격 이력을 확인하고, 재초기화·강제 푸시를 하지 않는다.
- 다른 프로젝트의 가상환경에 설치하거나 수정하지 않는다. 개발 의존성은 이 프로젝트의 `.venv/`에 격리한다.
- 자격 증명, 개인 데이터, Agent 원본, 대용량 실행 결과를 소스 저장소에 포함하지 않는다. 산출물은 별도 경로에 저장하고 참조·해시만 관리한다.
- 완료 보고에는 변경 파일, 설계 결정, 실행한 명령과 결과, 미검증 항목, 다음 작업을 포함한다.

## 코드와 의존성 규칙

- Python 3.12를 기준으로 한다. Pydantic v2로 경계 데이터를 검증하고, pytest와 Ruff를 사용한다. Docker는 실행 백엔드 후보이며 실제 호스트에서 별도 검증한다.
- `src/` 레이아웃을 사용한다. 공개 경계에는 타입 힌트를 제공하고, 데이터 계약은 `contracts/`에서 관리한다.
- 도메인 계층은 Docker·파일 저장·외부 보안 서비스를 직접 호출하지 않는다. 어댑터를 통해 주입한다.
- import 시 컨테이너 실행, 파일 생성, 네트워크 연결을 하지 않는다.
- 오류는 명시적 코드와 원인을 보존한다. 실패한 실행을 빈 성공 결과로 바꾸지 않는다.
- 의존성 범위와 실제 설치 버전을 구분한다. 후속 구현 시작 시 프로젝트 환경에서 해결한 잠금 파일과 설치 검증 결과를 남긴다.
- subprocess 인자는 목록으로 전달한다. 문자열을 쉘 명령으로 조립하지 않고, 작업 디렉터리·시간 제한·종료 처리를 명시한다.
- 시간은 UTC로 저장하고 표시 시 변환한다. 측정값에는 단위, 출처, 실행 ID를 포함한다. 미측정 값은 `null`이며 0으로 대체하지 않는다.

## 테스트와 리뷰

- 행동·실패 경계·복구 경로를 검증한다. 구현을 그대로 복제하는 테스트나 문서 수정만을 위한 형식적 테스트를 추가하지 않는다.
- 단위 테스트와 Docker 통합 테스트를 구분한다. Docker 미설치로 생긴 skip은 통과 증거가 아니다.
- 최적화 채택은 사전에 정한 기능 동등성·품질·성능 기준과 비교 가능성 조건을 모두 충족해야 한다.
- Agent 코드 패치의 승인 ID, 패치·원본 해시, 승인 범위, 테스트 결과, 롤백 결과를 함께 리뷰한다.
- `ruff check .`, `ruff format --check .`, 구현된 범위에 해당하는 `pytest`를 실행한다. 테스트 0건은 기능 검증 통과가 아니다.
- 요구사항·인터페이스·완료 기준을 변경하면 연결 문서도 같은 변경에서 정합성을 맞춘다.
