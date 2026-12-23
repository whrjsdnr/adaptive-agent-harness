# Phase 13 Gazebo Runtime Failure Recovery

이번 변경은 소진된 실행 `294ecd67-11a4-4a27-aaab-ee69419a6b4d`의 증거를 보존하고
오프라인 수정·다음 검토 자료만 준비한다. 새 Gazebo/PX4/DDS 실행, 설치, 다운로드,
컴파일, 이미지 생성은 0회다. Managed 정책·기존 이미지·Agent·맵·타입지원·Lock은 유지한다.

## 실패 원인과 증거의 한계

실행 Receipt의 SHA-256은
`6f1a37966218b253bc21cdb400303537b3cfa52219703735de538d174b2acb1c`이다.
전체 33.32초 중 Supervisor의 Gazebo 발견 예산은 30초다. Gazebo leader는 실행됐지만
준비 상태는 확인되지 않았다. 로그 순서는 `/work/fuel is not a directory` 두 건,
`libGstCameraSystem.so` 로딩 오류다. 로그에 개별 시각은 없어 두 오류의 정확한
발생 시각은 UNKNOWN이다. 이후 `GAZEBO_DISCOVERY_TIMEOUT`이 발생했고, 부모 실행기는
이를 `SIMULATION_COMPONENT_FAILED_OR_UNREAPED`로 차단했다. 이 일반 오류명이 Gazebo의
정리 실패를 의미하지는 않는다. 시작한 Gazebo의 cleanup은 clean=true이고, 다른 세
컴포넌트는 시작하지 않았다. Topic·Adapter 검증도 수행하지 못했다.

`/work`의 실제 mountinfo는 tmpfs/rw/noexec/nosuid/nodev/64MiB이고 UID/GID65532,
mode0700이었다. RootFS read-only와 network none은 별도 inspect로 확인됐다.
`GZ_FUEL_CACHE_PATH=/work/fuel`인데 기존 Supervisor에는 해당 디렉터리 생성이 없다.
캐시 경로 오류를 RootFS 전체의 쓰기 불가나 외부 Fuel 접속 필요로 해석하지 않는다.

수정 Supervisor는 정확한 `/work/fuel`만 mode0700으로 생성하며 symlink·소유자·권한을
검사하고 작은 쓰기 probe를 생성·삭제한다. 기존 tmpfs 안에서만 쓰며 외부 다운로드는 없다.

## 필수 플러그인 누락

보존된 `server.config`는 `custom::GstCameraSystem`을 `libGstCameraSystem.so`로 참조한다.
default.sdf 자체에는 이 참조가 없고 서버 설정에서 전체 world에 주입한다. Bundle의
7개 라이브러리와 상속 이미지 파일 목록 모두에 해당 파일이 없다. 경로는 이미
`GZ_SIM_SYSTEM_PLUGIN_PATH=/opt/aah-runtime/lib`이고 LD_LIBRARY_PATH도 같은 위치를
우선한다. 검색 경로 변경만으로 누락된 파일이 생기지는 않는다.

실제 빌드의 `px4-CMakeCache.txt`에는 GSTREAMER_FOUND와 GSTREAMER_APP_FOUND가 모두
비어 있다. 원본 gstreamer/CMakeLists.txt는 두 pkg-config 모듈 중 하나라도 없으면
GstCameraSystem 타깃을 생성하지 않는다. 원본 소스에는 GZ_ADD_PLUGIN과
`custom::GstCameraSystem` alias 등록이 있지만 이는 생성된 ELF 등록 증거가 아니다.
누락 파일의 ELF 아키텍처·DT_NEEDED·RPATH/RUNPATH·등록 심볼은 모두 UNKNOWN/null이다.

기존 `inspect_gazebo_plugins` 정적 경로는 설정에서 custom plugin을 열거하고 ELF64
little-endian AMD64 shared object, Harmonic major, 정의된 exported GzPluginHook,
직접 의존성 이름의 존재를 검사한다. dlopen이나 host ldd를 실행하지 않는다. 현재
OpticalFlowSystem은 이 정적 검사를 통과하고, 누락된 GstCameraSystem 때문에 전체는
BLOCKED다. 직접 SONAME 존재 검사는 전이 의존성 ABI·실제 로더 성공과 구분한다.
Gazebo 자체 표준 플러그인은 상속 이미지 검증 대상으로 별도 표시한다.

필수 플러그인을 제거하거나 무시하지 않는다. 새 Supervisor도 누락/ELF 오류를
Gazebo 시작 전에 차단한다. 누락된 GStreamer 개발 의존성과 plugin target의 별도
제한 빌드·새 이미지 생성·검증 계획은 `image-repair-plan.json`에 분리했다. 새 이미지
Digest와 의존성 Lock이 없으므로 해당 계획도 실행 승인이 될 수 없다.

## Discovery와 준비 상태 판단 수정

보존된 Transport13 헤더의 TopicList는 WaitForInit을 호출하고 초기화는 두 번의
1000ms heartbeat cycle을 기다린다. 기존 Supervisor는 매번 새 `gz topic -l`을
1초에 종료하고 Timeout/오류를 버렸다. 이는 정상 graph의 발견도 방해할 수 있는
실행기 결함이다. 과거 조회 stdout/종료 코드가 없으므로 당시 서버가 실제로 ready였다는
판정이나, 모든 실패를 이 결함 하나로 설명하는 판정은 하지 않는다.

새 조회는 프로세스 그룹별로 최대 4초, 합계 최대 8개 query이며 Gazebo 전체 발견
30초·컨테이너150초·cleanup5초·전체215초 예산은 유지한다. 조회 대기 중에도 50ms
poll로 중단/자원 gate를 확인한다. 출력·오류·종료 코드·query cleanup을 보존하며
출력은 query당 합계64KiB를 제한한다. 실패한 query 자손 정리를 확인하지 못하면 차단한다.

준비 성공은 정확한 `/world/default/stats` Topic 발견과 읽기 전용 `/gazebo/worlds`
요청의 `default` 응답, Gazebo 생존을 모두 요구한다. 프로세스 생존이나 비슷한 이름의
외부 world는 준비 증거가 아니다. `/gazebo/worlds`는 world 조회이며 제어 요청은 없다.

Network none·단일 컨테이너·동일 partition을 유지한다. guest에서 lo만 존재하고 UP인지,
GZ_IP=127.0.0.1과 workload별 GZ_PARTITION이 일치하는지, 실제 network namespace를
기록한다. 실제 multicast delivery는 성공 응답 전 UNKNOWN이다. Transport13의 기본
multicast 주소는239.255.0.7, message/service discovery UDP는10317/10318이며 이 포트를
호스트에 공개하지 않는다. 공식 [환경 변수](https://gazebosim.org/api/transport/13/envvars.html)와
[Discovery 설명](https://gazebosim.org/api/transport/13/development.html)을 참고했다.

## 새 검토 자료와 판정

`artifacts/phase13-gazebo-runtime-recovery-20261022/review-final/execution-approval-request.json`
SHA-256: `cf94e700f6ce13dda7dbe9239b8b9aa8b6a631d00a3ba092649ef4cfefdada41`.
새 실행 ID·session·PREPARED DB·출력 경로·Supervisor SHA·실행 argv·자원/시간/namespace를
고정했고 승인 3종은 REQUESTED다. 기존 Ledger/마커/Receipt는 재사용하거나 초기화하지 않는다.
새 driver는 execution_readiness가 차단 상태이면 승인 객체를 읽거나 SQLite를 열기 전 거부한다.

현재 고정 이미지 `sha256:68b5446cd0650554d091753d80c901bbd003212ae545846c2d9f4bebb8017da4`는
보존됐지만 필수 plugin이 없으므로 이 검토 자료는 **BLOCKED_NOT_EXECUTABLE**이다.
이 SHA만 승인해 Live를 진행할 수 없다. 별도 이미지 보완 후 새 Digest·정적/로더 검증·
구현 및 입력 지문을 결합한 후속 검토를 작성해야 한다. 소진된 승인은 1/1로 유지한다.

오프라인 경계 테스트는 Fuel 누락/권한/쓰기 실패, plugin 누락/ELF/ABI/등록/직접 의존성,
loopback/network/partition, 2초 이상 query 초기화, 무응답·잘못된 world·조기 종료,
timeout·출력 제한·query cleanup 실패, 기존 승인/무결성/SQLite 회귀를 검증한다.
Mock 성공을 실제 Gazebo 검증으로 승격하지 않는다.

- 구현/Mock 경계: GAZEBO_RUNTIME_OFFLINE_VERIFIED.
- 전체 판정: BLOCKED — 필수 plugin과 새 이미지 증거가 없다.
- GAZEBO_DISCOVERY_READY / SITL_LIVE_REVIEW_READY: 부여하지 않음.
- GAZEBO_DISCOVERY_VERIFIED: 실제 Live 성공 전 부여 금지.
- 최종 CPU량·수명 RAM peak UNKNOWN, strict HOLD 유지.
- Phase 6A BLOCKED / INCONCLUSIVE 유지.

후속 명시 승인으로 시작한 GStreamer 패키지 확보의 정확한 Lock, HTTP404 중단 및
미실행 경계는 [GStreamer 복구 기록](PHASE13_GSTREAMER_RECOVERY.md)을 따른다.
기존 오프라인 보고서와 차단된 검토 자료는 역사 기록으로 보존한다.
