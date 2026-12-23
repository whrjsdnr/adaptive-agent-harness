# Phase 14 — 사용자 Agent 부화·시뮬레이션 적응

Phase 15의 [입력 중심 흐름](PHASE15_USER_ONBOARDING.md)은 기존 계약을 재사용하며
`benchmark_requested=false`인 기능 시험을 1회 준비할 수 있다. 기본값 true는
기존 Wire에 추가되지 않는다. 비교 정책의 최소 3회는 유지하고, false 요청은
Adaptation 평가에 사용할 수 없다. 기존 승인·실행·성공 증거는 변경하지 않는다.

기존 Analyzer/Compatibility/Harness Generator/Porting Manager/Simulation Adapter/
BenchmarkComparisonEngine/ExperimentEvaluator/SQLiteHarnessStateStore/TUI를 연결한다.
Agent·맵을 생성하거나 원본 코드를 고치지 않는다. 준비와 실측·승인·운영 채택은
각각 별개이며 Phase 6A BLOCKED / INCONCLUSIVE를 유지한다.

## 입력과 재사용

`SimulationIncubationRequest`는 명시적 Agent 계약, Host/Target, Harness 요청,
검증된 PX4 Runtime, Phase 13 결과·이미지 수용 Receipt SHA, 맵 출처·Capability,
Baseline/비교 정책을 결합한다. Agent 계약은 출처 USER/FIXTURE, 진입점·실행 방식,
읽기 전용 Topic/타입, 출력 DataSchema, 요구 자원·의존성·Health/종료 계약을 담는다.
정적 분석은 Agent 코드를 import/실행하지 않는다. Core FIT는 실행 성공이 아니다.

USER 맵은 기존 `maps/` 검사기를 사용한다. 같은 검사기를 승인된 Runtime의
`worlds/default.sdf`에도 재사용하되, default는 Runtime inventory의 지문과 실제
파일 SHA를 확인하고 사용자 맵으로 등록하지 않는다. 외부 URI/링크 탈출/변조/
미지원 SDF/플러그인 등은 기존 실패 경계를 유지한다. 맵을 만들거나 편집하지 않는다.

Runtime은 `sha256:070ca77a7dfeda860c17f1dac7fa2352de6d920476250392bf035d60185d8a8b`로
고정한다. Phase 13 내부 파일·링크·권한 검증을 재사용하고 현재 이미지 metadata를
읽기 전용으로 재확인한다. 이전 소진·완료 세션과 승인은 재사용하지 않는다.

## 사용

```sh
.venv/bin/python -m adaptive_agent_harness simulation prepare \
  --request /absolute/incubation-request.json --output /absolute/new-private-output
.venv/bin/python -m adaptive_agent_harness simulation show \
  --state /absolute/new-private-output/state.sqlite --command /simulation
.venv/bin/python -m adaptive_agent_harness chat \
  --simulation-state /absolute/new-private-output/state.sqlite
```

프로젝트의 실제 Fixture/default 요청 예시는 실행 Artifact에 저장한다. 사용자
입력은 같은 계약으로 검증한다. 준비 출력은 Agent·맵 트리 밖의 새 경로여야 한다.
`prepare`는 새 checkpoint와 검토 자료를 만들며 컨테이너나 승인·활성 Ledger를
만들지 않는다. 기존 검증 Fixture의 바이트가 일치할 때만 기존 PX4 simulation
실행 계약으로 Warm-up 1회+관측 3회의 새 scope, 명령·환경·입력 해시와 PREPARED
checkpoint를 구체화한다. 검토 상한은 4회/900초/동시1개/컨테이너150초/CPU2/
RAM3GiB/PID128/Network none/Cleanup5초다. 검토는 REQUESTED이며 승인 자체가 아니다.
후보 실행은 이 Fixture 관측 검토의 승인 범위에 포함되지 않는다.

사용자 Agent·맵, JSONL/native 등의 다른 실행 계약은 구체적인 읽기 전용 실행기/
Mount/의존성/타입/명령 binding이 확인되기 전 BLOCKED다. 임의 ROS Agent가 제어
Topic을 발행하지 못한다는 보장 없이 탑재하지 않는다. Arming/Offboard/모터/
실제 하드웨어 제어, 설치·다운로드·이미지 변경은 이 경로에서 수행하지 않는다.

## 수집·비교·복원

`collect_agent_processing`은 기존 DataSchema validator와 Metric 계약을 재사용한다.
실행 근거가 없으면 SIMULATED만 허용하고, 기존 Runner의 안전한 종료·정리·제한/
지문이 결합된 BaselineResult만 MEASURED로 연결한다. 같은 clock의 처리 구간에서
지연·처리량, 로컬 캡처 입력 ID 대비 처리 성공률·Queue Loss를 구분한다.
발행자 유실률·절대 지연은 UNKNOWN이다. 미측정 CPU/RSS+Swap/Timeout은 null이다.
안전하게 정리된 실패·Timeout도 수집·Audit에 남기며 성공으로 바꾸지 않는다.

Collector → `record_agent_processing` → 기존 SQLite/Audit 저장 및 읽기 전용 복원을
사용한다. 동일 Run 중복, 기록 덮어쓰기, Agent/맵/이미지/입력 지문 불일치를
거절한다. 새 세션 계약은 `SIMULATION_INCUBATION_V1` discriminator로 구분하며
기존 DB를 다른 종류로 초기화·마이그레이션하지 않는다.

`ExperimentConditions.simulation_fingerprints`는 맵·Runtime·고정 입력·Agent 계약을
기존 DataPipeline 지문과 별도로 결합한다. 기본값은 직렬화에서 제외하여 legacy
wire 형식을 유지한다. 기존 비교기의 signature에 포함하므로 서로 다른 월드나
입력·환경·방법을 같은 실험으로 채택하지 않는다. Live 시뮬레이션의 매번 달라지는
스트림은 그 자체로 동일한 고정 입력 재생의 증거가 아니다.

적응 평가는 원본 Agent/이미지·보안·맵을 보존한 자식 Harness의 Core 검증과
실측 BaselineResult를 요구한다. 기존 strict evaluator, 최소 반복, 기능 동등성,
변동성·개선 기준을 재사용한다. 최종 CPU/수명 메모리가 UNKNOWN이거나 실제 처리
Collection·로컬 Queue Loss·출력 동등성 근거가 부족하면 HOLD다. 개선이 확인돼도
운영 자동 채택하지 않는다. CPU/RAM/timeout/선언된 수치 인자/Queue 등의 기존
CandidatePlanner 지원 범위만 사용한다. 미선언 Worker/Batch/Schedule/새 Affinity
실행기 기능을 추정하거나 Agent 코드를 patch하지 않는다.

## TUI와 포팅

`/agent /harness /maps /simulation /benchmark /adaptation /porting-status /history`
모두 동일한 저장된 checkpoint를 조회한다. 읽기 전용 전용 모드는 Provider·Chat
DB·유료 API·Docker를 생성/호출하지 않는다. 기존 LLM TUI는 그대로 유지하며
명시적 configuration과 함께 사용할 때도 조회는 실행 권한이 아니다.
기록된 상태와 현재 liveness UNKNOWN을 구분하고 목표·구성·요청 자원·실측 비교·
후보 판정·승인 필요 작업·Receipt/Audit를 표시한다.

완료된 Fixture 실행은 `attach_fixture_live`로 원래 scope·Receipt의 SHA와
Agent/이미지/기본 월드 계약을 검증한 뒤 별도 checkpoint에 연결한다. 기존
checkpoint와 실행 Receipt는 덮어쓰지 않는다. 8개 조회는 매번 증거 해시·Topic·
실제 컨테이너 제한·종료 결과를 재검사하며 변조·중복 Run·이력 삭제를 거절한다.
기록된 Live 수신·자원 샘플은 처리 Benchmark와 분리한다. Callback 수신 간격은
Agent 처리 지연이 아니며 최종 CPU/수명 RSS+Swap이 없으면 적응은 HOLD다.
조회 코드 변경 후 과거 실행을 새 구현의 Live 실행 증거로 승계하지 않는다.

배포 Manifest는 이미지·Agent 파일·월드 파일·ROS 의존성·센서·요구 자원을
결합한 비실행 검토 자료다. Runtime amd64 증거와 새 Agent 실행을 구분한다.
ARM64 소스 검토 가능성과 실제 빌드/실행, GPU/NPU/전력/열/드라이버/실제 센서
특성은 각각 UNKNOWN으로 유지한다.

## 현재 검증 경계

초기 Phase 14 준비 실행은 0회였으며, 후속 승인 세션에서 Fixture/default Live
4/4 성공을 기록했다. 증거는 `artifacts/phase14-incubation-live-20261023/final-report.json`에
있다. 해당 세션은 COMPLETE이고 잔여 실행 권한이 없다. 사용자 Agent·맵,
처리 Benchmark·적응 효과·ARM64 포팅은 이 성공에서 승계하지 않는다.
Mock 개선 결과는 사용자 Agent의 실측 개선이 아니다.

## Phase 14-R1: 동일 입력과 처리 Benchmark

기존 Live 로그에는 처리 입력의 요약 해시만 있으므로 원문 메시지 재생이나
처리 지연·최종 CPU·수명 메모리를 소급 생성하지 않는다. 새 검토는 Live 캡처 1회와
고정 입력 재생 22회를 분리한다. Runtime 이미지는 그대로 쓰고 APT/빌드/다운로드는
없다. 원본 Fixture 파일을 바꾸지 않으며 동일 바이트의 읽기 전용 사본을 검증한다.

캡처 오버레이는 원래 Reader의 `summarize` 호출 전후를 Monotonic Clock으로
계측하고 실제 사용 필드·정확한 출력 oracle을 별도 sidecar에 저장한다. 텔레메트리
schema와 Gazebo/PX4/DDS 실행기는 유지한다. 입력은 최대 1,024개이며 초과·부적합
입력·Capture 실패는 중단한다. 원래 supervisor를 별도 읽기 전용 파일로 재사용한다.

성공 Receipt·Topic 4종·정책·Cleanup·Audit 검증 후에만 입력을 배타적으로 반출한다.
반출 SHA를 새 Ledger에 한 번 결합하고, 동일한 입력 SHA 외의 설정 치환은 금지한다.
그 전에는 재생 승인이 발급되지 않는다. 새로운 입력에 대한 최종 plan과 승인된
조건부 recipe의 계보를 유지한다. 기존 승인·Ledger·Receipt는 변경하지 않는다.

재생은 실제 Runtime 컨테이너에서 원본 Fixture의 동일 처리 함수를 256회 반복한다.
이는 온라인 ROS 통신과 구별되는 **Live 캡처 기반 고정 입력 재생**이다. 입력→출력
처리 구간과 oracle 검사를 기록하되 ROS 절대 지연·발행자 유실률은 UNKNOWN이다.
Queue는 동기 재생의 1개 활성 슬롯이며 DDS/ROS 전체 Queue 측정으로 표시하지 않는다.

최초 후보는 RAM Budget 3GiB→2GiB 하나다. CPU quota 2, Affinity 0/1, 단일 Worker,
입력·Queue·이미지·측정 코드는 동일하다. 기존 Generator/Core FIT를 사용하며 기존
Affinity/Quota 계약을 완화하지 않는다. 두 Warm-up 뒤 5개 ABBA 블록(20개 측정)을
Phase 11 `schedule`과 공유 `block_bootstrap`으로 평가한다. Bootstrap은 seed 0,
2,000회, 전체 블록 재표집이다. 5개 블록의 percentile CI는 탐색적 추정이며
독립성이나 정확한 p-value를 입증하지 않는다. Phase 11의 고정 hashes/s 식을 ROS
처리량으로 재사용하지 않고 실제 검증 레코드 수/처리 구간을 사용한다.

평균은 Run별 처리 평균, P95는 Run별 P95들의 nearest-rank P95이며 pooled P95가
아니다. CPU는 `wait4` 자식 최종 user+system 시간이고 수명 RSS는 Linux wait4 peak다.
RSS+Swap은 `memory.swap.max=0`의 커널 근거가 있어야 수명 RSS와 같다고 판정한다.
그 외에는 UNKNOWN/HOLD다. Docker 샘플은 시뮬레이터 전체/컨테이너 자원으로 별도
보관한다. 양쪽 실제 CPU/Memory/PID/Swap 상한도 커널 값과 비교한다.

Positive CI·최소 5% median 개선·CV≤0.10·동일 출력·모든 MEASURED 근거와 안전 검증이
있을 때만 OPTIMIZATION_VERIFIED다. 개선 없는 완전한 측정은 ADAPTATION_EVALUATED이며
운영 자동 채택하지 않는다. 실패/Timeout/UNKNOWN은 제외하거나 0으로 바꾸지 않는다.
계측 방법의 Source SHA도 plan에 고정한다. 방법이 바뀐 뒤 과거 trial을 새 방법으로
재평가해 승격하지 않으며 METHOD_CHANGED/HOLD로 표시한다. 재생에서의 개선은
해당 Fixture 처리 함수·캡처 입력·자원 조건에 한정된다. ROS 전체 온라인 지연,
시뮬레이터를 포함한 운영 Harness나 실제 하드웨어 개선으로 승계하지 않는다.

```sh
.venv/bin/python -m adaptive_agent_harness simulation prepare-benchmark \
  --state /absolute/prior/live-state.sqlite --output /absolute/new-artifact-root
.venv/bin/python -m adaptive_agent_harness simulation show \
  --state /absolute/new-artifact-root/state.sqlite --command /benchmark
```

`/benchmark /adaptation /history`는 동일 SQLite의 새 trial과 SHA-bound Receipt를 조회한다.
기존 payload/조회 동작은 optional 필드가 비어 있으면 유지된다. 이력 삭제·plan 재결합은
거절하고, 성공 Capture의 입력을 한 번 결합하는 전이만 허용한다.

새 검토는 최대 컨테이너 23개/30분/동시1개/CPU2/RAM최대3GiB/PID128/Network none,
Capture 150초·Reader 60초·재생 30초·Cleanup5초를 제안한다. 승인 전 활성화하지 않는다.
이는 기존 Phase13 10회 세션의 상한을 변경하는 정책이 아니다. 별도 새 Authority가
기존 append-only SQLite 체인 구현을 재사용하며 RESERVE 후 오류도 누적한다.
미완료 예약·Safety HALT·만료·재시작은 예산 초기화를 허용하지 않는다. 정확한 새 검토의
SESSION_OPEN/EXECUTE_AGENT/TERMINATE_AGENT 3종이 있어야 `run-benchmark`가 진입한다.
첫 예상 밖 실패에서 정리 후 중단한다. 오류 수정은 오프라인에서 수행하고 변경된
측정 조건을 이전 ABBA 근거에 혼합하지 않는다.
