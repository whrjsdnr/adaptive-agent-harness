# Phase 7A — Agent 요구사항과 근거 분석

## 구현과 범위

기존 AgentAnalyzer의 Python metadata·환경변수·CLI 결과와
AgentDataRequirementAnalyzer의 파일 관찰을 재사용한다. 새 Agent 생성, Agent import/실행,
패키지 설치, 서비스 연결, 모델 로딩/추론 또는 Docker 호출은 하지 않는다. 모델 참조를
발견했다는 이유로 모델 본문을 열지 않는다.
상세 보고서 생성은 선택 사항이며 기존 analyze() 기본 동작과 소스 지문은 유지한다.

```python
from adaptive_agent_harness.analyzer import AgentAnalyzer
from adaptive_agent_harness.contracts.requirements import RequirementType
from adaptive_agent_harness.porting.manager import PortingManager

profile = AgentAnalyzer().analyze(
    existing_agent_path,
    include_requirement_analysis=True,
    configuration_files=("agent.toml",),  # 선택: 안전한 상대 경로의 JSON/TOML
)
analysis = PortingManager.requirement_analysis(profile)
api_observations = analysis.of_type(RequirementType.EXTERNAL_API)
connection_requirements = analysis.connections
# 조회/계획 자료이며 네트워크·Tool·설치·실행 승인이 아니다.
```

상세 분석기는 `AgentRequirementAnalyzer.analyze(profile)`로 기존 profile에도 적용할 수 있다.
반환 보고서만으로 profile을 갱신하지는 않는다. 보고서를 붙일 때는
`AgentProfile.model_validate({**profile.model_dump(), "requirement_analysis": analysis})`를
사용하여 ID·소스·profile 지문 연결을 검증한다.

## 공통 계약과 증거

`contracts/requirements.py`의 RequirementAnalysis/RequirementEvidence/SourceLocation 및
RequirementType을 사용한다. 각 항목에는 다음 정보를 기록한다.

- requirement_id: profile 의미 지문·유형·파일 hash·위치·관찰에 연결된 결정적 UUID.
- requirement_type: Runtime/진입점/의존성/환경/설정, 데이터 입력·출력·Pipeline,
  API/서비스/Tool, 파일시스템/네트워크, CPU/RAM/GPU, 지속 실행/백그라운드,
  모델 Artifact/로그 출력.
- source_file, source_location, source_sha256: 안전한 상대 경로와 행 또는 metadata/구조
  selector, 실제 읽은 파일 hash. UNKNOWN/외부 명시 선언은 파일 위치가 없을 수 있다.
- evidence_type: STATIC / DECLARED / UNVERIFIED.
- verification_status: STATIC_OBSERVED / INFERRED / DECLARED / UNKNOWN.
- confidence: HIGH는 선언/구문 근거, MEDIUM은 정적 추정, UNKNOWN은 근거 부족이다.
  실행 성공 확률이나 성능 측정 신뢰 구간이 아니다.
- required: 기존 Fact 계약을 사용하며 정적 보고서에서 실제 런타임 필수 여부는 UNKNOWN이다.
  CPU/GPU 등 명시적 운영 요구는 기존 profile.requirements와 DECLARED 항목으로 보존한다.

`execution_verified=false`, `scope=STATIC_ONLY_NO_EXECUTION`을 고정한다. VERIFIED 또는
임의 필수 여부 승격, 근거 없는 source hash, 중복 ID, 상태·신뢰도 모순은 거절한다.
없는 항목은 UNKNOWN으로 채우며, 발견되지 않았다는 사실을 불필요/미사용으로 해석하지 않는다.

## 분석 가능한 항목과 한계

| 항목 | 근거 | 한계 |
| --- | --- | --- |
| Python/진입점/의존성/환경/CLI | 기존 pyproject·requirements·AST 결과와 source 위치 | 선언·참조 사실이며 설치/실행·환경변수 필수 여부는 미검증 |
| 설정 파일 | 명시적 파일 및 config/settings JSON·TOML 후보, 알려진 key의 구조 위치 | 값·임의 key·URL·Credential은 보고하지 않음. 일반 설정을 확정된 자원 요구로 변환하지 않음 |
| 데이터/파일 입력·출력 | 기존 READ/WRITE/DYNAMIC_PATH 관찰 및 일부 pandas/numpy read 호출 | 열린 파일이 실제 데이터/필수 입력인지는 INFERRED, 동적 경로와 schema/cadence/순서는 UNKNOWN |
| API/서비스 | 명시 import에 연결된 requests/httpx/urllib 및 socket/grpc 호출 구문 | endpoint·실제 접속·인증·도달 가능성 미확인. 인스턴스 호출/동적 lookup/전체 SDK 지원 아님 |
| Tool | subprocess/os 일부 API 구문, tool decorator/명시 tools 인자 등 marker | 명령·Tool 인자·실행 권한은 추출/실행하지 않음. 이름만 비슷한 marker는 INFERRED |
| 모델 Artifact | joblib/pickle/torch/onnxruntime/lightgbm 일부 loading 구문과 안전한 상대 경로 | 모델 본문·존재·hash·ABI·로딩 성공 미검증; 동적/민감 경로 값은 null |
| CPU/RAM/GPU | 명시적 OperationalRequirements 및 설정 key/GPU query 구문 | import torch만으로 GPU 필수 판정 금지, 설정 숫자·query로 실제 필요 자원량을 확정하지 않음 |
| 지속/백그라운드·보고 | while/service-loop, threading/multiprocessing/asyncio/executor, logging/print | 루프 종료·도달/실제 시작·주기·상주성·출력 목적지는 실행 전 UNKNOWN |

scope-sensitive 전체 Python 해석기가 아니다. 관찰은 죽은 코드/조건부 코드에도 존재할 수 있다.
import alias의 대입·인자·함수 이름/중복 binding·wildcard 등 불확실한 경우는 보수적으로
확인된 API로 연결하지 않는다. 기존 데이터 분석기의 관찰도 확정 I/O 권한이 아닌 추정이다.
미지원 YAML/INI는 명시 파일을 읽어 hash만 기록하고 설정 의미는 UNKNOWN으로 둔다.
잘못된 JSON/TOML, duplicate key/nonfinite JSON도 UNKNOWN이며 값을 추측하지 않는다.

## 파일·개인정보 경계

고정 legacy 분석 파일을 descriptor 기반으로 다시 읽어 hash를 대조한다. 설정은 제한된
상대 경로만 허용하고 symlink·hardlink·특수 파일·민감 파일명·traversal을 거절한다.
파일 읽기 중 metadata 변화도 거절한다. Source/모델/기존 결과는 수정하지 않는다.
Runtime 환경변수 값, HTTP endpoint 원문, 설정 값, Tool 인자, 원본 코드 행은 새 보고서에
저장하지 않는다. 민감 패턴에 걸린 참조는 UNKNOWN/생략한다. 이는 완전한 비밀 탐지 보장이
아니며 기존 패키징/Artifact Privacy 검사를 대체하지 않는다.

기본 파일 한도는 기존 Analyzer의 2,000개/파일당 2,000,000 bytes다. 명시 config는 최대
32개, conventional 후보 최대 4개, 보고 항목은 최대 10,000개, 설정 구조 방문도 10,000개로
제한한다. 재귀/구조·파일·항목 한도 초과는 안전한 오류 또는 UNKNOWN으로 처리한다.
상세 pass는 소스 바이트 전체를 중복 보관하지 않고 파일별로 읽는다. 이 한도는 OS RAM quota가
아니며 큰 저장소는 호출자가 파일/항목 예산을 줄여 분석 범위를 명시해야 한다. 전체 프로젝트
동작/동적 import·네이티브 코드·환경·서비스를 완전히 분석했다는 뜻이 아니다.

## 지문·하위 호환과 소비자 연결

AgentProfile.requirement_analysis는 선택 필드이며 None일 때 직렬화에서 생략한다.
기존 JSON 재해석·기본 API 직렬화와 legacy AgentSource 파일 지문을 보존한다. 상세 JSON은
새 계약을 아는 소비자용이며 구버전 extra-forbid reader로 읽을 수 있다고 보장하지 않는다.

설정 파일 등 추가 분석 파일은 report.analyzed_files에서 별도 hash로 추적한다. legacy
AgentSource에 조용히 추가하여 과거 SOC/source 승인 지문을 바꾸지 않는다. 따라서 설정
변화는 report 지문을 바꾸며 legacy source hash만 비교해 상세 근거가 같다고 판단하면 안 된다.
profile_sha256은 report 필드를 제외한 profile 의미 데이터에 결합한다. 다른 Agent/source,
profile 변경 후 남은 보고서는 모델 재검증에서 거절한다. 조회는 저장된 snapshot을 검증할
뿐 현재 디스크를 다시 읽지 않으므로 실행 전 실제 입력 재검증 책임은 기존 실행/Porting
어댑터에 남는다.

공통 순수 함수 `requirement_analysis_for(profile)`와 아래 세 인터페이스를 제공한다.

- HarnessSpecificationGenerator.requirement_analysis(profile)
- PortingManager.requirement_analysis(profile)
- CandidatePlanner.requirement_analysis(profile)

legacy profile에 상세 보고서가 없으면 디스크 I/O 없이 UNKNOWN view를 반환한다.
Generator는 상세 report hash와 미검증 사유를 기존 spec.unknowns에 연결하고 검토 필요로
남긴다. payload의 config/source hash 불일치도 거절한다. 네트워크·mount·argv·자원 한도를
관찰에서 자동 변경하지 않는다. Planner는 상세 profile과 Harness의 report context가 다르면
후보 계획을 거절한다. 실제 Baseline·품질·측정 근거와 승인/budget 정책은 유지한다.
정적 보고서만으로 최적화 가설/채택·설치·연결·실행 권한을 만들지 않는다.

## 검증과 다음 단계

Fixture/Mock 단위 테스트에서 정상 Python/설정/API/데이터/모델/Tool 관찰, UNKNOWN,
원본 불변·소스 변경·개인정보·path/link·한도·변조, legacy JSON/지문, 공통 소비자와
Generator/Planner gate를 검증한다. Docker·SOC 설치·모델 실행·외부 API는 수행하지 않는다.
결과는 `artifacts/phase7a-requirements-20261016/`에 보존한다.

다음 로컬 단계는 이 공통 근거를 Hardware-aware Harness의 명시적 검토와 Porting의
데이터/Tool/서비스 binding 계획에 활용하는 것이다. 미확인 요구를 사용자가 계약으로
보완하고 실행 시 입력 hash를 재검증하는 경계를 유지한다. 실제 Connector, Scheduler,
SecurityReport 중앙 수신, 실제 SOC 성능 검증은 이번 구현 범위 밖이다.
Phase 6A 설치 **BLOCKED / INCONCLUSIVE**와 원본 Wheel/모델/승인·실패 기록을 유지한다.
코드/계약 변경 후 과거 exact 실행 구현 hash 승인을 새 코드에 재사용하지 않는다.
