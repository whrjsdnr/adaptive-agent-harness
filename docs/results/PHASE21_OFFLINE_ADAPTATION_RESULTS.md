# Phase 21 오프라인 Harness 적응 캠페인 결과

증거 범위: **OFFLINE_FIXTURE — 합성 Fixture·정적 분석**. 실제 Agent·Docker·Gazebo·QEMU
실행은 0회다. 이 결과는 실제 드론 추론 성공이나 실측 성능 최적화의 입증이 아니다.

- 캠페인 작성 시각: 2026-11-03 (UTC)
- 원시 관측: [`phase21-candidate-comparison.csv`](phase21-candidate-comparison.csv)
  (84행, SHA-256 `2538a4afa6d17e8940abd8f591c5aaa82f1c0a35b349fbc640dedd6ea00390ee`)
- 구현 스냅샷 내용 SHA-256: `83283fba218c7b9690a404f2ccbe7e7365cd0917e079b6668effbc68dbb1754b`
  (미커밋 작업 트리의 내용 지문이며 Git Commit ID가 아니다)
- 원본 보고서·사이클 JSON·SQLite Checkpoint는 대용량·로컬 경로를 포함하므로 저장소에 넣지 않았다.
  아래 수치는 공개한 CSV만으로 다시 계산할 수 있다.

## 요약

| 항목 | 값 | CSV 재계산 방법 |
|---|---:|---|
| 적응 사이클 | **33** | 고유 `cycle_id` 수 (Agent 3종 × 유형 11종) |
| 변경 후보 | **51** | `variant == candidate` 행 수 |
| Baseline 관측 | 33 | `variant == baseline` 행 수 |
| 채택 (ADOPT_OFFLINE) | **30** | 사이클별 `cycle_decision` |
| 보류 (HOLD) | **3** | 사이클별 `cycle_decision` (3종 모두 CPU 유형) |
| 전체 사이클 기각 | 0 | |
| 실측 지표가 채워진 칸 | 0 | `*_actual*` 열 5개가 모두 빈 값 |

## Agent별 결과

| Agent | 사이클 | 후보 | ADOPT_OFFLINE | HOLD |
|---|---:|---:|---:|---:|
| 경량 Python Fixture (`lightweight_python`) | 11 | 17 | 10 | 1 |
| 기존 MOG2 Vision (`existing_mog2`) | 11 | 17 | 10 | 1 |
| 드론 Vision (`real_drone`) — 실제 소스 정적 분석 | 11 | 17 | 10 | 1 |
| **합계** | **33** | **51** | **30** | **3** |

## 유형별 변경과 판정

| 유형 | 후보 수 | Fixture 설정 변경 | 판정 |
|---|---:|---|---|
| MEMORY | 6 | 메모리 예약 2배/4배 (예: 151→302/604 MiB) | ADOPT_OFFLINE |
| CPU | 6 | 1→2/4 cores. 4 cores는 용량 초과로 제외, 1·2 cores는 비용·지연 상충 | **HOLD** |
| BUFFER | 3 | 프레임 버퍼 32→16 | ADOPT_OFFLINE |
| BATCH | 3 | batch 4→2 | ADOPT_OFFLINE |
| QUEUE | 3 | queue 8→4 | ADOPT_OFFLINE |
| CHECKPOINT | 3 | 파일 간격 128→64 | ADOPT_OFFLINE |
| IO | 3 | 스트림 처리 16→8 MiB/s | ADOPT_OFFLINE |
| RUNTIME | 6 | Python/Wheel Tag 호환·불명 후보 비교 | ADOPT_OFFLINE |
| DEPENDENCY | 6 | 합성 메타데이터 충돌/해결/불명 후보 비교 | ADOPT_OFFLINE |
| TOPIC | 6 | 선언 Topic 계약·합성 RGB→BGR Adapter 비교 | ADOPT_OFFLINE |
| ABI | 6 | x86/ARM Native 카탈로그 후보 비교 | ADOPT_OFFLINE |

## 평가 방식

1. 필수 조건 실패 관측을 제외한다: 84개 중 24개 (의도적으로 실패하도록 설계한 Baseline 21개 +
   용량을 초과한 CPU 4 cores 후보 3개).
2. 판단 근거가 UNKNOWN인 후보 12개를 선정 대상에서 제외한다.
3. 남은 48개 관측을 Pareto 비교한다. 가중합 점수는 쓰지 않는다. 유일한 우위 후보가 없으면 HOLD다.

`service_latency_model`, `tail_latency_proxy_model`, `throughput_model`은 선언된 수식으로 계산한
**모델값**이다. 실제 P50/P95 지연·FPS·CPU·RSS는 측정하지 않았다(CSV에서 빈 값).

## 자동화 범위

| 분류 | 내용 |
|---|---|
| AAH 자동 | 소스 분석, Harness 명세·Binding 생성, 21개 관측 기반 문제 진단, 후보 51/51 생성, 사이클 33/33 평가·판정·Checkpoint |
| 사람/코딩 도구 보조 | Fixture 시나리오·보정 모델 설계, 범용 Backend·테스트 개선 |
| 미검증 | 실제 Runtime 적용, 30개 채택 설정을 하나의 Harness로 병합한 실행 |

51/51과 33/33은 후보 생성·평가에 한정한 분모이며 전체 통합이 자동화됐다는 뜻이 아니다.
나머지 12개 사이클은 관측 실패가 아니라 명시적으로 주어진 Fixture 최적화 가설에서 출발했다.

## 독립 복원

별도 Python 프로세스가 증거 파일 56개의 해시를 검증하고 SQLite 3개에서 33개 사이클을 읽기
전용으로 복원했다. Planner·Evaluator 호출을 막은 상태에서도 복원이 성공했으며 재평가는 0회다.
이는 로컬 저장 무결성 확인이며 실제 Agent 결과 수집 증거가 아니다.

## 한계와 후속 상태

- 각 사이클은 독립 실험이다. 30개 채택은 공동 Runtime Harness로 합쳐 실행하지 않았다.
- Phase 22에서 드론 Agent의 10개 Baseline/Adapted 쌍을 재검증해 고정했고(HOLD 3개 유지),
  실제 Payload 구성을 1회 시도했으나 853/22,052 파일 시점에서 I/O 압박 일시정지 예산 소진으로
  **HALTED**됐다.
- 실제 Vision Agent의 Payload 구성·Mount·Native Loader·모델 로드·추론·Gazebo E2E는 **미완료**다.
