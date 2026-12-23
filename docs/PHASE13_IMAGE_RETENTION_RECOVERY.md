# Phase 13 설치 이미지 보존 복구

이 변경은 PX4 설치 이미지 보존 경로만 다룬다. 사용자 맵, AAH Core, Managed Runtime 정책, 기존 승인·Receipt·Audit는 변경하지 않는다. 실제 설치·이미지 생성·PX4 컴파일은 새 승인 전에는 실행하지 않는다.

## 확인된 원인과 UNKNOWN

기존 실행에서 646개 패키지 설치와 의존성 검증은 성공했다. 설치 컨테이너 Exit Code는 0이고 OOMKilled는 false다. APT는 `14 upgraded, 632 newly installed`, 다운로드 `0 B/389 MB`, 추가 디스크 공간 `1818 MB`를 출력했다. 이는 패키지 설치 계획의 표시값이며 실제 Writable Layer 크기나 압축된 이미지 크기가 아니다.

기존 실행기는 `docker commit --change LABEL ... <소유 설치 컨테이너> <고유 태그>`에만 90초 상한을 적용했다. Docker 데몬 로그에는 2026-10-21 07:22:41.858 UTC에 다음 오류가 남았다.

`Handler for POST /v1.52/commit returned error: failed to export layer: CreateDiff: Canceled: context canceled`

이는 실행기의 90초 취소 시점과 일치한다. Commit 클라이언트 종료 코드는 143, 실행기 코드는 1이다. 전체 1800초 예산이 소진된 것은 아니다. 파일시스템 변경 레이어를 내보내던 요청이 취소된 것이 확인되며, 그 작업이 90초를 넘긴 근본적인 저장소 처리량·CPU·메모리 병목은 UNKNOWN이다. 과거의 계측값을 현재 Host 수치로 대체하지 않는다.

현재 Docker는 29.1.3, Storage Driver는 `overlayfs`, `io.containerd.snapshotter.v1`을 사용하며 Docker Root는 WSL2 ext4의 `/var/lib/docker`다. 종료 후 기존 소유 컨테이너는 제거됐고, 검토된 설치 이미지 태그도 없다. Build Cache 항목이 남아 있어도 설치 이미지가 검증됐다는 뜻이 아니다. 이미 제거한 컨테이너의 성공한 설치 환경을 이번 작업에서 복구할 수는 없다.

## 방식 비교

| 방식 | 재현성·무결성 | 시간·디스크·캐시 | AAH 연동·안전성 | 선택 |
|---|---|---|---|---|
| A. 제한 컨테이너 + Commit | 정확한 Lock/실제 Receipt/Base 계보를 결합. 타임스탬프 등으로 바이트 동일 재현성은 UNKNOWN | 전체 변경 레이어 내보내기 비용 필요. 설치 자체 캐시 재사용은 제한적 | 검증된 CPU/RAM/PID/Network none 경로 재사용. 출력 Image ID/RootFS/Label 검증 | 현재 자원 정책을 유지할 수 있는 새 승인 후보 |
| B. Dockerfile + BuildKit | 고정 Base·서명 Repository·Recipe를 통한 재현성 추적에 유리. 최종 Digest는 별도 검증 | 캐시 재사용 가능하나 Export 비용은 여전히 존재. 캐시 성공은 이미지 성공이 아님 | 현재 Engine BuildKit 전송은 CPU/RAM/PID 상한을 결합·검증하지 않는다. 기존 Context는 파일 16MiB/총 64MiB인데 Repository는 약 389MB | 우선 설계로 Recipe 보존. 현재는 실행 차단 |
| C. Export/Import | RootFS를 평탄화하며 Image Config·계보를 별도로 복원해야 함 | 전체 RootFS Export와 Import가 필요하고 디스크·I/O를 더 요구할 수 있음. 기존 Layer 캐시 이점 감소 | CPU/RAM/PID 강제 문제를 해결하지 못하고 검증·복구 범위 증가 | 미선정, 미구현 |

B를 선호하지만, 현재 구현의 자원 강제·Context 한계를 완화하지 않는다. 따라서 이번 새 검토 자료는 A를 명시적 대안으로 사용한다. BuildKit을 실행 가능하다고 표시하거나 두 Backend를 동시에 Live 구현하지 않는다. 기존 Dockerfile의 읽기 전용 RUN Mount·고정 Base·로컬 설치 Recipe는 후속 BuildKit 경로를 위해 보존했다.

## 새 시간 예산 후보

`PX4RetentionBudget`은 실행 중 변경되지 않는 정책 계약이다. 다음 값은 새 검토 후보이며 실제로 충분하다고 검증된 값이 아니다.

| 단계 | 초 |
|---|---:|
| 사전검사 | 180 |
| 오프라인 설치 | 240 |
| 이미지 Export | 360 |
| 이미지 ID·계보 검증 | 60 |
| Probe·PX4 컴파일 | 900 |
| 증거·이벤트 회수 | 55 |
| Cleanup | 5 |
| 전체 | 1800 |

설치 240초 후보는 기존 약 145.55초 관측을 참고했지만 성공을 보장하지 않는다. Export 360초 후보는 기존 90초가 작업 중 취소됐다는 증거에 따른 별도 검토 대상이며 충분한 처리량은 미측정이다. 컴파일 완료 시간도 UNKNOWN이다. 합계가 전체 상한을 넘으면 Pydantic 계약이 거부한다. 새 Policy Hash·구현 Hash·출력 경로·실행 ID와 새 승인이 필요하며 기존 90초 승인을 확대 해석하지 않는다.

## 보존 실패 후 설치 환경 유지

기본 Cleanup 동작은 유지된다. 새 정책에 `retain_stopped_install_on_capture_failure=true`가 정확히 승인된 경우에만 다음 조건의 컨테이너를 정지 체크포인트로 유지한다.

1. 설치 646개와 dpkg/apt 검증 완료
2. Image Export를 실제 시도했으나 검증된 이미지가 없음
3. 원래 Container ID·이름·소유 Label 일치
4. Running false, PID 0, Exit 0, OOM/Dead/Paused 없음
5. Package Lock·설치 Receipt·dpkg 상태·Policy Hash를 결합한 전용 체크포인트 저장 성공

파일 권한은 0600이며 독점 생성한다. 체크포인트 저장 실패나 상태 불일치는 BLOCKED/Cleanup 실패로 남는다. 중복 Cleanup은 같은 체크포인트 무결성을 재검사한다. 설치 실패 컨테이너를 보존하거나 실행 중 컨테이너를 정지 체크포인트로 승격하지 않는다.

체크포인트 유효기간은 최대 24시간이며 자동 연장·자동 재시도·자동 재시작은 없다. 만료는 자동 삭제 권한도 아니며 저장 공간의 자동 회수를 보장하지 않는다. 이후 재사용·제거는 정확한 체크포인트와 Container ID에 결합된 별도 승인 및 설치 상태 재검증이 필요하다. 이번 단계는 재사용 승인을 발급하지 않는다. 정상 Image 보존·검증 후에는 기존 소유 컨테이너를 정리한다.

## 계측과 후속 빌드

명령별 Monotonic 시작·경과시간·실패 원인을 기록한다. 이미지 보존 전에 `docker inspect --size`로 SizeRw/SizeRootFs를 기록한다. 값이 없으면 UNKNOWN으로 보존한다. 새 실행기에는 Host Memory/IO PSI·Diskstats·CPU 누적 카운터의 전후 스냅샷과 소유 컨테이너의 Docker 이벤트 회수를 준비했다. Host 전체 수치는 단일 Commit의 자원 사용량으로 해석하지 않는다. Guest Receipt에는 cgroup memory.peak/memory.events/cpu.stat를 별도로 기록한다.

이미지 검증 → ZeroMQ/CPPZMQ 실제 Probe·C++ Compile/Link → PX4 Configure/Generate → 컴파일 → ELF·공유 라이브러리·Artifact SHA-256 순서를 유지한다. 첫 오류와 증거 회수/Cleanup 오류를 분리한다. 정지 체크포인트나 캐시를 이미지로 간주하지 않는다. 실제 ABI, 설치 이미지 생성, PX4 컴파일은 이번 작업에서 UNKNOWN이다.

SITL·Gazebo·DDS·비행 제어·외부 다운로드는 이 검토 범위에 없다. Phase 6A BLOCKED / INCONCLUSIVE를 유지한다.

## 새 검토 자료와 검증 결과

`artifacts/phase13-image-retention-recovery-20261021/review-final-v2/execution-approval-request.json`

SHA-256: `d5b7b436f5172f4b895f873e98883e758282495217620c9bebafd53cd0d49111`

만료는 2026-10-22 15:11:01 KST다. 상태는 BLOCKED_NOT_EXECUTABLE이며 승인 발급·실제 설치·이미지 생성·컴파일은 0회다. v2 실행기는 Scope Subject·정책 예산·Recipe 표기를 추가로 검증한다. 이전 초안은 수정하지 않고 별도 superseded 기록으로 구분했다. 초안이나 소진된 Live 승인을 재사용하지 않는다.

관련 오프라인 회귀 63개와 전체 단위 테스트 2603개가 통과했다. 실제 생성 이미지 Manifest·C++ ABI·PX4 빌드 성공을 검증한 결과는 아니다.
