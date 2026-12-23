# Phase17-R10 Base/QEMU Artifact 취득 승인 경계

R9 Runtime 준비와 구분해 다운로드·정적 검증만 승인 요청한다.
기존 Wheel9개·순수 ZIP6개·20개 Lock을 재다운로드/재생성하지 않는다.
Runtime Gate가 미완료라는 이유로 이 제한된 취득 검토를 실행 불가로 묶지 않는다.
새 정확 SHA 승인 전 실제 네트워크 요청·세션 활성화는0회다.

## 선택과 공급 경로

공식 Python3.12.15-slim ARM64 Manifest
`sha256:16bf2b5c59a08523519d3c8589deca849285dee1d62a3653e124c3dba340f15e`
후보를 최소 standalone 기반으로 선택한다. Config+Layer4개43539039bytes와
Manifest1748bytes다. ROS core/base 후보는151912349/285222298bytes로 더 크고
ROS2 목적이 다르다. Python tag는 실제 Interpreter·Loader/GLIBC 증거가 아니다.
과거 메타데이터는 취득 목표이며 실제 응답의 SHA·크기·Config 아키텍처를 재검증한다.

QEMU는 로컬 서명 Ubuntu APT 메타데이터의 host-amd64
qemu-user-static1:8.2.2+ds-0ubuntu1.18,14709858bytes,
SHA5bb397f66063efa349f6fd5cb3b68cd96f29edd0994e4ba5115cf0859a716bf0이다.
고정 공식 URL은 검토 자료에 보존한다. DEB control/data를 읽어 실행 파일 SHA와
host ELF/PT_DYNAMIC/PT_INTERP를 확인한다. 설치·maintainer script·QEMU 실행·binfmt 변경은 없다.

## 요청·용량·시간

세션600초 중 정리/독립 복원45초를 예약하고, 동시1개·재시도0회다. 기본 HTTPS8회는 auth.docker.io의
library/python:pull 익명 token1회, Manifest1회, Config1회, Layer4회, DEB1회다.
Config/Layer 각각 redirect1회까지 포함하면 최대13회이며 연결 전 예약·Audit한다.
허용 redirect host는 제안 allowlist production.cloudflare.docker.com 및
production.cloudfront.docker.com이다. 실제 관측된 redirect라고 주장하지 않는다.
경로는 고정 SHA의 `/registry-v2/docker/registry/v2/blobs/sha256/.../<SHA>/data`로 제한한다.
서명 query와 token은 메모리에만 두며 Registry Authorization을 CDN으로 전달하지 않는다.
다른 host/path·두 번째 redirect·HTTP/TLS 오류는 재시도·확대 없이 HALT한다.

Artifact58250645bytes, token body65536bytes, 초과 감지 요청당1byte를 포함해
읽기 body 상한58316194bytes다. redirect body는 읽지 않는다. TLS/HTTP 헤더·패킷·DNS는
이 payload 합계가 아니다. 개별 Content-Length·실제 body·SHA를 검사한다.
고정 시스템 CA로 인증서/hostname을 검증하며 proxy·사용자 CA·TLS 우회는 없다.
요청60초/socket5초/세션deadline을 검사하지만 동기 DNS/OS 지연의 하드 실시간 보증은 없다.

최소 저장 공간2GiB, Base decompression1GiB, DEB data768MiB,
파일당256MiB/멤버100000개 상한이다. 요청 전·stream read 사이에 Host 가용1GiB,
Memory full PSI10%, Swap 증가256MiB, OOM 증가0 조건을 관측한다.
배경 Runtime watchdog이나 CPU/RAM/PID cgroup 강제 제한으로 표시하지 않는다.
Managed·이전 HALTED 보호 정책은 변경하지 않는다.

## 정적 검사·Audit·실행 제외

기존 FileInspection/apply_layer로 파일 SHA, Layer DiffID, Whiteout·Link·UID/GID·권한을
가상 인덱스로 검사한다. RootFS 추출·OCI 이미지/Archive 생성은 없다.
기존 IntegrationApproval/PersistentAttemptAudit/Receipt·Ledger를 재사용한다.
새 실행 경로를 배타적으로 생성하고 실패 partial·원본은 격리 보존한다.
Audit COMMIT·Checkpoint·독립 프로세스 read-only 복원 후 완료를 보고한다.
독립 복원 실패는 HALTED completion으로 남기며 Ledger/Receipt를 고쳐 쓰지 않는다.

Pydantic11건의 정확한 파일/Scanner/매치 SHA와 R9 Mount 설계를 참조하되 approval=null이다.
취득 승인은 콘텐츠 예외·Payload Runtime 재사용·Mount/Import 승인이 아니다.
/work noexec, native 전용 read-only exec overlay, UID/GID65532는 후속 Runtime 검토 대상이다.
실제 Base/Loader/ABI 검증 전 최종 Runtime Lock VERIFIED를 부여하지 않는다.
Docker/QEMU/Agent 실행·이미지 생성·pip/APT 설치·추가 다운로드를 금지한다.
Phase6A BLOCKED / INCONCLUSIVE를 유지한다.

## 취득 후 오프라인 파서 복구

원본 Live의 HALTED/Receipt/Audit는 변경하지 않는다. 실제 Ubuntu DEB의
control/data.tar.zst는 기존 설치된 /usr/bin/dpkg-deb의 정적 tar 출력으로만
bounded stream 검사한다. maintainer script나 QEMU 바이너리는 실행하지 않는다.
Static PIE의 PT_DYNAMIC은 self relocation일 수 있으므로 ET_DYN·완전한 ELF 파싱·
DT_NEEDED 부재·PT_INTERP 부재를 함께 확인한다. 외부 라이브러리나 Loader가 있는
ELF와 계측 UNKNOWN을 static 성공으로 바꾸지 않는다. 오프라인 수정으로 구현 해시가
바뀌면 기존 승인으로 네트워크를 재개하지 않는다. 새 Runtime/다운로드는 새 SHA 승인 대상이다.
