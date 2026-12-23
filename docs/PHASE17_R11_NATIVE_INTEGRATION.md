# Phase17-R11 ARM64 Native Integration

R10의 고정 ARM64 Python Base·QEMU DEB와 R6C/R8의 Wheel9개·순수 ZIP6개·20개
패키지 증거를 재사용한다. 기존 HALTED/COMPLETE 세션의 승인이나 예산은 재사용하지 않는다.

`native_base_inventory`는 기존 Resolver의 SONAME 카탈로그를 Base의 가상 RootFS와
결합한다. AArch64·정적 파싱·파일 해시·파일/상위 디렉터리 접근 권한을 확인한 Base
후보와 Wheel의 정확한 SONAME만 연결한다. 파일명 유사성이나 Pillow의 해시 접미사
libxcb를 시스템 libxcb.so.1 제공 증거로 사용하지 않는다. Base 제공자의 전이 의존성도
보존한다. 후보 중복, 제외된 제공자, 누락 항목을 명시한다.

`native_root_requirements`는 정확한 cv2 진입 ELF에서 DT_NEEDED 카탈로그를 순회해
직접/전이 링크 경로와 그 경로에 없는 플러그인 요구사항을 구분한다. 이는 dlopen 관측이
아니며 플러그인이 실행 중 불필요하다는 판정도 아니다. 전체8개 누락과 cv2 링크 경로의
3개 누락을 별도 기록해 최소 공급 패키지 조사의 우선순위를 정한다.

카탈로그는 동적 링커 탐색을 구현하지 않는다. RPATH의 전이 탐색과 RUNPATH의 직접
의존성 탐색은 다르며, 현재 심볼 버전·실제 Mount·실제 로딩은 UNKNOWN/NOT_RUN이다.
OpenCV/Pillow 정적 RPATH 예외는 실제 Runtime 경로 승인이 아니다. Base GLIBC2.41과
Wheel의 manylinux 선언만으로 GLIBCXX/NumPy ABI를 통과시키지 않는다.

`scripts.prepare_arm64_native_integration`은 원본 파일을 수정하거나 패키징하지 않고
기존 원본/Manifest/Receipt/Audit를 검증한다. pandas 원본 콘텐츠 차단과396개 파생본을
구분하고, Pydantic11건을 재탐지해 Base Digest·ARM64·Python3.12.15·용도에 결합한
미승인 콘텐츠 자료를 만든다. 누락 시스템 라이브러리의 공급 패키지·URL·버전·해시는
실제 ARM64 메타데이터가 없으면 null이다. amd64 Ubuntu 인덱스를 Debian13 ARM64
파일의 출처나 해시 증거로 사용하지 않는다.

실행 설계는 기존 Host 예약·Generated Harness·Vision 단계별 기록·Collector·SQLite·
PersistentAttemptAudit를 재사용한다. 명시적 QEMU 부모만으로 foreign execve가 처리된다고
가정하지 않는다. 기존 guest의 subprocess.Popen 경로를 Host Supervisor에서 명시적으로
QEMU 호출하도록 연결해야 하며 원본 Agent는 수정하지 않는다. 이 연결이 구현·검증되고
명령/해시가 고정되기 전에는 실행 가능 상태가 아니다.

Mount 초안은 /work noexec, 읽기 전용 패키지와 원래 상대 경로의 정확한 Native ELF
오버레이, UID/GID65532, 읽기 전용 RootFS/QEMU를 요구한다. 현재 호스트 소스·inode·
권한·Mountinfo·임시 공간·실행 Timeout은 미결합이며 초안을 실제 승인으로 사용하지 않는다.
실행기는 각 Import·Schema·FFmpeg·AVI 검사를 독립 기록하고 ABI 통과 후에만 원본
MOG2를 실행하도록 준비해야 한다. 실패 시 이전 단계 증거와 원인을 보존한다.

필수 제공자/Runtime 연결이 부족하면 통합 검토는 BLOCKED_NOT_REQUESTED이며 세션 ID,
만료, 실행 명령과 승인 권한은 비어 있다. 정확한 검토 파일 해시는 무결성 참조일 뿐 실행
승인 요청이 아니다. 추가 메타데이터 취득이 필요하면 정확한 공급 URL·요청 예산·구현을
별도 고정한 단일 승인 자료를 먼저 완성한다. 이 단계는 네트워크·설치·Docker·QEMU·Agent
실행·이미지 생성을 하지 않는다. Phase6A BLOCKED/INCONCLUSIVE를 유지한다.
