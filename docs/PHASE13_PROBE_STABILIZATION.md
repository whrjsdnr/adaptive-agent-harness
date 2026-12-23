# Phase 13 CMake Probe 안정화와 설치 이미지 체크포인트

이번 작업은 중단된 작업 트리에서 재개했다. 기존 `cmake_probe.py`와 10개 Probe 테스트를 보존하고, 중단된 Artifact의 사본을 `artifacts/phase13-probe-stabilization-20261021/resume-final`에서 완성했다. `/tmp/aah-prepare-probe-stabilization.py`는 내용을 검토했지만 다시 실행하지 않았다. 실제 Docker 설치·이미지 생성·Probe·PX4 빌드는 실행하지 않았다.

## Probe 계약

공식 gz-cmake3 `FindZeroMQ.cmake`는 `${ZeroMQ_FIND_VERSION}`을 pkg-config 최소 버전에 사용한다. 버전 없는 `find_package(ZeroMQ REQUIRED)`는 빈 비교 조건을 만든다. Probe는 `find_package(ZeroMQ 4 REQUIRED)`와 공식 `${ZeroMQ_TARGET}`을 사용한다. CPPZMQ::CPPZMQ, zmq.hpp, C++17 Compile/Link, gz-transport13 연결을 검사하며 임의 Alias는 만들지 않는다.

설치 전에 canonical Probe와 공식 모듈 3개의 해시·계약을 검사한다. 이는 정적 검사이며 CMake 실행·ABI 검증을 대신하지 않는다. 실제 CMake Configure, C++ Compile/Link와 ABI, PX4 컴파일은 UNKNOWN이다. 이번 호스트에는 CMake가 없고 패키지를 설치하지 않았다.

## 설치 → 보존 → 컴파일

`PX4BuildBindings`는 실행 ID, Base Digest, 패키지 Lock, Recipe, Probe, Source Manifest와 정책 해시를 결합한다. `run_staged_px4_build`는 INSTALL, IMAGE, COMPILE을 서로 다른 Approval Subject로 검증한다. REQUESTED는 실행 권한이 아니다. 단계 시작 시 만료를 다시 확인하고, 각 단계는 최대 1회이며 자동 재시도하지 않는다.

설치 단계는 서명된 로컬 Repository의 정확한 646개 버전과 dpkg/apt 검사를 검증한다. 설치 실패 시 이미지를 보존하지 않는다. 성공한 설치의 Receipt·dpkg 상태·Lock·Base Digest를 이미지 계보에 결합한다. 이후 컴파일은 변경 가능한 태그 대신 검증된 이미지 ID를 사용한다. Probe/컴파일 실패에도 설치 이미지를 보존한다.

`compile_retained_px4_image`는 새 실행 ID·새 Probe/구현·기존 이미지 계보에 결합된 새로운 BUILD 승인을 요구한다. 설치나 이미지 보존을 다시 호출하지 않으며 과거 승인을 재사용하지 않는다.

## 이미지 생성 방식 비교

| 방식 | 장점 | 제한과 선택 |
|---|---|---|
| 고정 Dockerfile + BuildKit | 고정 Base/Lock, 읽기 전용 입력 Mount, 패키지 원본을 COPY Layer에 남기지 않는 재현 가능한 Recipe | 우선 방식으로 준비했다. 현재 BuildKit RUN의 CPU/RAM/PID 강제 여부는 미확인이다. |
| 자원 제한 설치 컨테이너 + commit | 기존 컨테이너 자원 제한 경로 재사용, 설치 성공 후 한 번만 보존, 이후 Probe와 분리 | 새 검토 자료의 명시적 대안이다. 캐시·Repository 사본을 제거하고 계보 Label/RootFS를 검증한다. 바이트 단위 재현성은 주장하지 않는다. |

commit은 기존 승인에 포함됐다고 간주하지 않는다. 새 통합 승인에 IMAGE 범위를 별도로 명시했다. Docker Daemon의 이미지 보존 작업 자원 사용은 미측정이다. 로컬 Image ID와 RootFS Diff ID는 Registry OCI Manifest Digest와 다르며, 후자는 UNKNOWN으로 기록한다.

## 실행기·증거·Cleanup

`PX4CheckpointDockerBackend`는 주입된 제한 시간 명령 실행기만 사용한다. Core 서비스는 Docker를 직접 실행하거나 승인을 발급하지 않는다. 설치/컴파일 컨테이너는 Network none, CPU 2코어, RAM 3GiB, PID 128을 사용하도록 검토 자료에 고정했다. 전체 1800초 중 증거 수집 40초와 Cleanup 5초를 예약한다.

컨테이너 이름·ID·소유 Label을 검증한 뒤에만 정리한다. 최초 오류와 Cleanup 오류를 별도 보존한다. 설치·Probe·빌드의 stdout/stderr, APT/dpkg 상태, 내부 Receipt, CMake 로그와 Artifact 해시를 수집한다. 증거 수집 자체가 실패하면 그 실패도 기록하며 수집하지 못한 자료를 검증됐다고 표시하지 않는다. 다른 사용자 리소스를 삭제하지 않는다.

## 새 검토 자료

- 경로: `artifacts/phase13-probe-stabilization-20261021/resume-final/review-final/execution-approval-request.json`
- SHA-256: `e745b61ed226a05425214c1807376df06833d51c11496d4f4264db46e1bee6c1`
- 만료: 2026-10-22 15:11:01 KST
- 상태: `BLOCKED_NOT_EXECUTABLE`; 현재 실행 권한 없음
- 범위: 오프라인 설치 1회, 설치 이미지 보존 1회, 실제 Probe 1회, PX4 빌드 1회; 설치/컴파일 컨테이너 최대 2개

정확한 argv·출력 경로·마커·구현/입력/모델이 아닌 PX4 소스 해시는 검토 JSON에 고정했다. `integrated_review_runner.py --validate-only`는 Docker 호출·승인 발급·실행 마커 생성 없이 입력을 검증한다. 사용자 승인 후에도 실행 직전 해시·만료·마커·자원 검사를 다시 해야 한다. 실제 SITL/Gazebo/DDS 실행은 이 검토 범위에 없다.

Phase 6A 설치 BLOCKED / 전체 INCONCLUSIVE를 유지한다.
