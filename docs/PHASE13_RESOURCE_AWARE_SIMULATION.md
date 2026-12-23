# Phase 13 Resource-Aware Simulation

이 변경은 PERSONAL DEV_TEST 시뮬레이션의 새 승인 범위를 준비한다. 기존 Managed
실행 정책, 승인 자료, HALTED 빌드 세션, Runtime 이미지, 사용자 맵과 Core는 유지한다.
실제 SITL/DDS 실행 증거와 오프라인 검증을 구분한다.

## 자원 정책

| 항목 | 기존 Simulation scope | 새 명시적 DEV_TEST scope |
|---|---|---|
| 시작 MemAvailable | 4GiB | 2GiB |
| 실행 중 낮은 RAM | 새 범위의 독립 관측 없음 | 2GiB 미만 3초 지속 시 중단 |
| 심각한 부족 | 컨테이너 한도/OOM 검사 | 1GiB 미만 즉시 중단 |
| Memory PSI some/full avg10 | 시작 gate 외 별도 계약 없음 | 20% / 10% 초과 즉시 중단 |
| CPU PSI some avg10 | 별도 계약 없음 | 80% 초과 중단 |
| Swap 증가 | 별도 계약 없음 | 실행 기준점 대비 512MiB 초과 중단 |
| 관측 | Docker 상태/CPU/RAM | 독립 호스트 관측 500ms, 최대 공백 3초 |
| 관측 오류 | 정상으로 취급하지 않음 | 허용 0회, Audit 오류도 차단 |
| 컨테이너 | CPU 2, affinity 0/1, RAM 3GiB, PID 128 | 동일 |
| 시간 | 컨테이너 150초, 정리 5초, 전체 215초 | 동일 |

Disk 여유 8GiB 하한과 호스트 OOM kill 카운터 증가/리셋 차단도 재사용한다.
CPU 사용률 자체만으로 중단하지 않는다. PSI는 지속적인 압박을 반영하는 avg10
지표이며 상한을 초과하면 추가 유예 없이 차단한다.

2GiB 시작 조건은 3GiB RAM 할당의 충분성이나 SITL 최소 자원 실측을 의미하지 않는다.
이전 실행은 4GiB 사전검사에서 중단됐으므로 SITL 최소 요구량은 UNKNOWN이다.
RAM 상한을 줄이거나 더 작은 프로파일을 실행하지 않는다. 부족하면 대기·자원 확보를
제안하며, 축소 프로파일은 실측 하한과 별도 승인이 생기기 전까지 실행 불가다.

## 계획과 관측

`simulation_admission`은 호스트 샘플과 호출자의 미시작 예약 자원, affinity를 검사한다.
이미 실행 중인 프로세스의 메모리는 MemAvailable에 반영되므로 다시 차감하지 않는다.
다른 프로젝트의 프로세스 종료·메모리 회수·컨테이너 변경은 하지 않는다.

현재 단일 PREPARED 세션의 미시작 예약은 0이다. 다른 Manager의 예약 정보를 연결하지
않은 상태는 UNKNOWN으로 기록한다. 호스트 전체를 독점 예약하거나 모든 프로젝트의
예약을 파악했다고 주장하지 않는다. Manager에서 예약 값이 제공되는 API에서는 UNKNOWN
또는 부족한 잔여량을 차단한다.

느린 Docker `stats --no-stream`과 프로젝트 경로 인자에 의한 프로세스 목록 조사는
관측 루프 밖에서 수행한다. 프로세스 목록은 동일 UID와 프로젝트 cwd 또는 명시적 경로 인자로
확인 가능한 항목만 포함한다. 일치하지 않는 프로세스는 AAH 소유로 추정하지 않는다.
호스트 관측기 자신의 PID/starttime은 별도로 검증한다. Docker 조회 실패는 실행을
차단하며 다른 사용자 리소스에 대한 실행·정리 권한을 부여하지 않는다.

주기 관측은 기존 `LinuxBuildHostSampler`, `BuildObservation`, `BuildPressureGuard`와
제한된 Audit Queue/Writer를 재사용한다. 관측 스레드에는 동기 SQLite 기록이나 Docker
API 호출이 없다. 실제 호스트 RAM/PSI/Swap/CPU/디스크 값과 관측 시점을 저장하며,
Queue Drain과 Writer 종료가 확인되지 않으면 결과를 수용하지 않는다.

## 단계별 실행

Gazebo Headless → PX4 SITL → DDS Agent → ROS 2 Reader → 부모 AAH Adapter 순서다.
각 컴포넌트 시작 전 관측과 이전 프로세스 생존을 검사한다. 일시적인 RAM 하락은
다음 시작을 보류하고 3초 지속 시 실패 처리한다. Gazebo는 월드 그래프 발견도 확인한다.
단순 프로세스 생존을 DDS 연결이나 Topic 수신 성공으로 해석하지 않는다.

게스트 관측은 해당 `/proc` namespace의 관측으로 명시하며 부모는 WSL 호스트를 독립
관측한다. 각 단계에서 컴포넌트 leader PID/starttime, CPU ticks, RSS/Swap을 기록한다.
이는 leader 수치이며 자손 트리 전체의 수치가 아니다. Docker CPU/RAM 수치는 컨테이너
전체이고, Docker 제한은 inspect와 기존 게스트 커널 probe로 별도 검증한다.

기존 3GiB 한도는 시뮬레이터·DDS·Reader 전체의 공유 한도다. Agent만의 독립 RAM/CPU
제한이 적용됐다고 표시하지 않는다. 공유 WSL 환경의 성능을 ARM64/GPU/NPU/실제 장치,
센서·전력·열 성능으로 승격하지 않는다. 절대 지연·발행자 sequence 기반 유실률도
별도 증거가 없으면 UNKNOWN이다.

정상·실패 모두 소유 컨테이너만 Stop/Kill/Remove하고 컴포넌트별 wait/자손 부재 결과를
보존한다. 최초 실패와 Cleanup 실패는 분리한다. 기존 승인으로 새 정책을 실행할 수 없다.

## 검증 및 새 검토 자료

- `tests/unit/test_simulation_resources.py`: 경계·일시/지속 부족·OOM/PSI/Swap·관측 공백,
  정책 변조·Managed 기본값 보존·예약·단계 차단·SQLite Audit Drain·Cleanup 실패.
- 기존 Simulation/BuildKit Watchdog 회귀를 유지한다.
- 별도 무모델 Linux Fixture는 짧은 Python 프로세스만 실행하여 단계별 측정과 회수를
  검증한다. Gazebo/PX4/DDS 바이너리 또는 실제 ROS 2 통신 검증이 아니다.
- `artifacts/phase13-resource-aware-simulation-20261022/`에 검사 로그와 완료 보고서를 둔다.
- 새 검토 자료는 `review-final-v3/execution-approval-request.json`이며 REQUESTED 승인만
  생성한다. PREPARED checkpoint는 실행 권한이나 실행 중 예약이 아니다.

새 명시 승인 전 실제 Gazebo/PX4/DDS 실행은 0회다. Phase 6A는 BLOCKED / INCONCLUSIVE다.
