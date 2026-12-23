# Phase 6A — 의존성 제약 분석과 독립 환경 설치 검토

후속 [환경 호환성 탐색](PHASE6A_COMPATIBILITY.md)에서 기존 Resolver를 확장하고 7개 정적 구성을 비교했다. 원본 소스를 보존하는 전체 3모델 해는 아직 없어 BLOCKED/INCONCLUSIVE다. 다음 metadata 조회의 새 승인 자료를 준비했으며 아래 소비된 승인을 재사용하지 않는다.

**최신 원본 메타데이터 검증:** 승인 SHA `f0cd2fc7…b40c456`의 Wheel 2개/버전 JSON 2개 요청을 각각 1회 완료했다. 원본 Wheel의 SHA·METADATA가 캐시와 일치해 아래 Python 제약 모순을 확인했다. backend archive의 URL/hash도 확보했지만 내려받거나 설치하지 않았다. 전체 환경 BLOCKED/Phase 6A INCONCLUSIVE를 유지한다. 아래 최초 검토·승인 요청은 실행 전 이력이며, 사용된 승인을 재실행 근거로 삼지 않는다. 최신 Receipt·그래프·환경 명세와 결과는 문서 끝의 **승인된 원본 메타데이터 검증 결과**를 따른다.

2026-10-15. **독립 SOC 3모델 환경: BLOCKED. Phase 6A: INCONCLUSIVE.** 실제 다운로드·설치·Wheel 빌드·SOC import/실행·Container 실행을 하지 않았다. 기존 환경/소스/Artifact/진단 결과를 보존했다. 이 보고서는 [이전 환경 준비 기록](PHASE6A_ENVIRONMENTS.md)의 후속이며 기존 검증 결과를 새 실행으로 승계하지 않는다.

## 분석 범위와 Resolver 변경

SOC 기준은 `e7ffeb957b1ec4baf9ef7d42f1130278f6a4245b`, source SHA-256은 `a49de4811339d3441ea689edde8a9da2dfce8cbaea61ad8590676cbb06c95ead`다. 700개 파일의 보존 스냅샷을 사용했다. SDK 3개는 검토된 34개 Python/JSON/CSV 파일과 현재 소스를 비교해 모두 일치함을 확인하고 pyproject/README/lock과 함께 별도 읽기 전용 스냅샷으로 저장했다. SOC 원본 checkout과 SDK 원본은 수정하지 않았다.

SOC 및 network-security-ai/dns-security-ai/security-ai의 pyproject와 **네 개 uv.lock**을 분석했다. dev 그룹은 runtime에 넣지 않았다. Quality/Edge/LiteRT extra와 비선택 TensorFlow 등의 조건을 구분했다. 일반적인 lock의 dependencies 행은 실제 Requires-Dist의 전체 버전 범위를 담지 않으므로, 로컬 Wheel과 uv **캐시 archive의 METADATA**를 정적으로 보완했다. 기존 가상환경의 site-packages를 설치 입력으로 사용하거나 읽어 연결하지 않았다. 캐시 패키지를 import·재포장하지 않았다.

`EnvironmentDependencyResolver.reconcile`와 `PortingManager.reconcile_environment`는 기록된 버전만 대상으로 제한된 backtracking을 수행한다. 후보 순서는 입력 lock 순서를 유지하며 최신 버전 자동 선택을 하지 않는다. 직접/전이/선택 요구, 환경 marker, extras, Requires-Python, Requires-Dist를 검사하고 활성/비활성 edge와 근거를 남긴다. 최대 search steps와 그래프 크기를 제한한다. 정보 부재·검색 예산 초과·기록된 후보 집합의 충돌을 구분한다.

기존 `resolve` API와 불완전한 과거 기록 로딩을 유지했다. Wheel의 선택적 `metadata_sha256`은 미지정 시 직렬화에서 제외해 과거 환경/승인 해시를 유지한다. Builder는 아카이브 해시뿐 아니라 검토된 METADATA 해시도 설치 전에 대조한다. 실제 Wheel의 Python/Requires-Dist 검증도 기존 경로를 유지한다.

## 잠금 버전 차이와 실제 제약

| 항목 | 분석과 제안 |
| --- | --- |
| numpy 2.5.3 / 2.5.4 | 직접 선언은 `>=2.5.3`. 버전 차이 자체는 충돌이 아니다. 관찰한 전이 제약을 만족하고 메타데이터가 있는 SOC lock의 2.5.3을 우선 보존한다. ABI/추론 성공은 미검증이다. |
| pydantic 2.13.5 / 2.14.1 | 직접 선언은 `>=2.13.5`. 2.13.5와 그 METADATA가 요구하는 **pydantic-core==2.46.5**를 함께 선택한다. 두 lock의 core 버전도 다르므로 pydantic만 따로 바꾸지 않는다. 2.14.1의 전체 Wheel 메타데이터는 이번 선택의 검증 근거가 아니다. |
| narwhals 2.26.0 / 2.27.1 | 관찰한 scikit-learn 요구는 `>=2.0.1`. 2.26.0을 유지할 수 있다. 두 버전의 차이를 hard conflict로 취급하지 않는다. |
| NCCL 2.31.2 / 2.30.7 | 관찰한 torch 2.14.1의 Linux 요구는 **`==2.30.7`**, xgboost 3.4.1의 요구에는 버전 고정이 없다. Quality/Edge 구성은 2.30.7을 선택한다. SOC lock의 2.31.2를 그대로 합치면 torch 제약에 어긋난다. |
| filelock | 관련 network SDK lock의 4.0.12와 관찰한 메타데이터를 사용할 수 있다. security-ai lock의 4.1.1로 무조건 올리지 않는다. |

위 판단은 정적 선언/메타데이터 수준이다. 캐시 METADATA는 설치할 Wheel의 원본 아카이브 SHA와 아직 결합되지 않았으므로 실제 다운로드 후 다시 검사해야 한다. 그래프의 `WHEEL_METADATA_BINDING_REQUIRED`와 UNKNOWN을 삭제하지 않았다.

## 세 모델 전체의 추가 차단 원인

보존된 메타데이터에는 다음 요구 경로가 있다.

```text
고정 SOC 소스: DNSConfig(..., runtime="litert")
dns-security-ai[litert]==0.1.0
  → ai-edge-litert==2.3.0
    → backports.strenum (Python marker 없이 요구)
      → backports-strenum==1.3.1
        Requires-Python: >=3.8.6,<3.11
대상 Python: 3.12.14
```

`py3-none-any` Wheel tag만으로는 이 Python 상한을 해결할 수 없다. **관찰한 메타데이터 기준 제약 모순**은 확인됐지만, 캐시가 잠긴 원본 Wheel과 동일하다는 최종 증거는 없다. 그래서 두 아카이브를 hash 검증한 후 METADATA를 확인하는 최소 범위만 승인 요청한다. 모델 손상이나 이전 Quality 추론 실패의 원인으로 단정하지 않는다.

검토된 SOC 경로는 LiteRT를 명시한다. SDK에 TensorFlow 옵션이 있다고 SOC를 자동으로 바꾸지 않는다. Python을 3.10으로 내리면 SOC의 `>=3.12` 요구에 어긋난다. `--ignore-requires-python`, METADATA 수정, 필수 의존성 누락, 검증되지 않은 SDK/Agent patch로 우회하지 않는다. 원본 아카이브에서도 모순이 확인되면 별도 검토한 upstream 패키징/지원 버전이 필요하다.

| 분석 범위 | 정적 결과 | 의미 |
| --- | --- | --- |
| SOC 기본 | 17개 버전 선택, registry Wheel 16개 | 관찰한 제약 만족. 캐시 메타데이터 바인딩·SOC Wheel 부재로 UNKNOWN |
| Quality/Edge 의존성 부분집합 | 48개 버전 선택, registry Wheel 44개 | 관찰한 제약 만족. 새 Agent 실행이나 DNS 포함 기능 검증이 아니다. 설치/ABI는 UNKNOWN |
| SOC Quality/Edge/DNS 전체 | CONFLICT | 기록된 LiteRT→backport Python 제약 때문에 전체 설치 BLOCKED |

## 소스 패키지 네 개의 Wheel 계획

기존 network-security-ai 0.1.0 Wheel은 검토 소스의 **`network_security_ai/preprocessing.py`가 빠져** inventory 검증에서 거절했다. 원본은 보존했다. 이름/버전 일치만으로 승인하지 않았다.

| 패키지 | 버전 | 계획한 build backend | 상태 |
| --- | --- | --- | --- |
| autonomous-soc-agent | 0.1.0 | uv_build==0.12.8 | 별도 보존 소스에서 빌드 필요 |
| network-security-ai | 0.1.0 | uv_build==0.12.8 | 기존 Wheel 거절, 빌드 필요 |
| dns-security-ai | 0.1.0 | uv_build==0.13.0 | 빌드 필요 |
| security-ai | 0.1.0 | uv_build==0.13.0 | 빌드 필요 |

두 backend 범위는 서로 다르므로 별도 build 환경을 사용한다. 원본 소스에 설치하지 않으며 editable path를 독립 환경에 연결하지 않는다. 모두 정적 PEP 621/uv_build 구조를 확인했지만 실제 Wheel build는 수행하지 않았다. backend archive의 정확한 URL/hash도 아직 확보되지 않았다. 두 버전의 공식 PyPI JSON 조회만 요청하고, 응답에 포함된 URL을 자동 다운로드하지 않는다.

향후 빌드는 네트워크 없는 전용 build 환경과 읽기 전용 소스, 새 출력/임시 폴더를 사용한다. 출력의 Python·리소스 inventory, Requires-Python/Requires-Dist, 실제 Wheel SHA를 검증하고 최종 설치 manifest에 연결해야 한다. 승인되지 않은 backend나 build hook을 실행하지 않는다.

## Native / Docker 구축 계획

실제 계획과 argv는 `artifacts/phase6a-dependency-resolution-20261015/review-v2/environment-build-plans.final.json`에 있다. **모든 설치/빌드 명령은 실행 불가인 계획 템플릿**이다.

- Native: 해시를 고정한 base Python 3.12.14와 uv로 새로운 venv를 생성한다. 고정 Wheelhouse에서만 offline/no-index/no-build/no-deps/require-hashes 설치한다. 기존 site-packages/.pth는 사용하지 않는다. 모델 10개는 검증된 스냅샷을 별도 sandbox에서 읽기 전용으로 연결한다. venv 자체를 sandbox로 취급하지 않는다.
- Docker: 기존 검토에 기록된 Python image digest를 고정한다. 정확한 Python patch/공유 라이브러리·libgomp/ABI는 아직 확인되지 않아 추가 차단 요인이다. 임의 apt 설치나 호스트 라이브러리 마운트는 계획하지 않는다. 최종 실행 정책은 UID/GID 65532, network none, cap-drop ALL, no-new-privileges, read-only rootfs·모델·합성 데이터, private `/tmp` tmpfs다. Docker socket은 노출하지 않는다.
- 모델/데이터 전달 시 기존 private 스냅샷의 0700 디렉터리를 그대로 UID 65532에 노출하면 읽을 수 없다. 원본 권한은 바꾸지 않고, 승인된 새 staging 사본의 디렉터리 0555/파일 0444와 해시를 검증한 뒤 read-only 연결하는 경계가 필요하다. 이 연결 구현과 실행은 아직 승인/검증하지 않았다.
- 기존 제안의 2 CPU/1GiB 예산을 보존했다. 실제 ML 실행에 충분하다고 검증한 값이 아니다. build의 `--network none`을 daemon registry 차단 보장으로 해석하지 않는다.
- Native 설치와 Docker image build는 서로 다른 승인 단계다. SOC import/모델 로딩/추론/런타임/최적화는 두 설치 승인에도 포함되지 않는다. 모델의 기존 16MiB source-package 한도를 몰래 올리지 않으며 별도 read-only 전달 경계도 실제 package 승인에서 확인해야 한다.
- 새 candidate만 생성하고 이전 환경을 변경/활성화하지 않는다. 실패 시 확실히 종료한 candidate만 정리하고, 종료/정리가 불확실하면 UNKNOWN으로 예약을 유지한다. 설치 예산은 각각 최대 1,800초, source Wheel은 패키지당 120초를 제안하며 현재 승인하지 않았다.

전체 lock projection은 registry Wheel **53개/3,169,925,751bytes**와 미생성 source Wheel 4개다. 이는 설치 가능한 lock이 아니라 제약 차단을 표시한 목록이다. 53개에 대해 버전·정확한 URL·archive hash·크기를 기록했다. 크기는 lock의 선언값이며 실제 다운로드 측정값이 아니다. source Wheel 크기와 설치 후 실제 크기는 null/미측정이다. Native·Docker·Wheelhouse·복사/캐시를 포함한 **40GiB 디스크 예약은 보수적 추정**이고 quota 강제나 측정 결과가 아니다.

## 단일 승인 요청

유효한 요청 파일은 다음 **최종본 하나**다. 다른 draft는 실행 근거가 아니다.

`artifacts/phase6a-dependency-resolution-20261015/review-v2/approval-request.final.json`

SHA-256: `f0cd2fc7ec66387312b7e262f58eaa95f9a1e7cdc0f93bde847c98c68b40c456`

현재 요청 가능한 범위는 다음과 같다.

1. 잠긴 ai-edge-litert 2.3.0 Wheel(21,781,762bytes)과 backports-strenum 1.3.1 Wheel(8,304bytes) 다운로드 후 SHA/길이/안전 ZIP/METADATA 검사. **설치하지 않는다.**
2. uv-build **0.12.8과 0.13.0**의 공식 version JSON 두 개만 조회한다. 각 응답 최대 2MiB이며 반환된 package archive는 다운로드하지 않는다.
3. HTTPS `files.pythonhosted.org`, `pypi.org`만 허용하고 redirect·자격 증명·자동 재시도는 금지한다. 총 수신 예산 25,984,370bytes, 총 600초, archive별 180초/metadata별 60초, URL당 1회다. 전용 디스크 예약은 추정 256MiB다.
4. 실제 curl binary hash, 목록 argv, 소스·모델 지문, 파일별 hash, 새 `acquisition-candidate/` 경로를 요청에 기록했다. 대상 디렉터리가 이미 있으면 거부한다. `.part`를 사용하고 검증 후 원자적 receipt를 남긴다. 실패한 새 partial만 정리하며 기존 산출물은 덮어쓰지 않는다.

**Native 설치와 Docker build는 현재 승인 불가/BLOCKED이며 이 요청에 포함하지 않는다.** 차단 원인 해결과 네 source Wheel·완전한 hash manifest가 준비되면 별도 정확한 승인 자료가 필요하다. 이 최소 검증만으로도 전체 SOC 설치가 가능해진다고 약속하지 않는다. 승인 자료를 생성했을 뿐 이번 작업에서 네트워크 접근은 하지 않았다.

## 산출물·회귀·남은 제약

산출물 루트 `artifacts/phase6a-dependency-resolution-20261015/review-v2/`에는 세 범위의 graph JSON, 선택/대체 버전, metadata inventory, 소스 스냅샷/빌드 검토, 거절된 Wheel 기록, manifest diff, **NOT-INSTALLABLE** 전체 projection, 두 **BLOCKED** 환경 명세, 최종 구축 계획·승인 요청이 있다. `artifacts/`는 Git 제외 대상이다. 정적 준비 중 private-path inventory guard와 stale Wheel guard에서 멈춘 이전 준비 기록도 보존했다.

변경 전 전체 pytest는 **407 passed, 16 skipped / 10.04초**였다. 최종 검사 결과는 이 절의 후속 기록과 `verification.json`을 따른다. Docker/실제 SOC 실행은 이번 단계에서 재실행하지 않는다. 이전 reference Docker 16개 통과는 과거 결과다.

현재 새 검증은 Python/버전/marker/extra 제약 탐색과 설치 전 guard에 한정한다. 실제 Wheel/ABI/모델 로딩·기능/정책·Native/Container 동등성·성능·물리 Target·Windows는 미검증이다. 원래 Quality 실패의 하위 원인은 여전히 UNKNOWN이다. SOC 원본과 기존 환경을 보존하고 Commit/Push를 보류한다.

최종 검증:

| 명령/확인 | 결과 |
| --- | --- |
| `.venv/bin/pytest -q --junitxml=/tmp/aah-dependency-followup-final.xml` | **418 passed, 16 skipped / 10.32초** |
| `.venv/bin/ruff check .` | PASS |
| `.venv/bin/ruff format --check .` | PASS, 84개 파일 |
| `git diff --check` | PASS |
| 과거 환경 명세 semantic hash | 기존 `3cf5bd88…`와 동일 |
| 보호 대상 818파일 | 변경 없음 |

기존 테스트 실패는 없었고 신규 11개 테스트를 추가했다. 제약 충돌·버전 차이·선택 extra·Python 상한·정보 부재·검색 예산·기존 site-packages 거부·실제 metadata hash 불일치·과거 직렬화 지문을 검사한다. 기본 pytest의 Docker skip 16개는 통과로 계산하지 않는다. 이번 변경 파일은 `contracts/environment.py`, `porting/dependencies.py`, `porting/manager.py`, `porting/provisioning.py`, `tests/unit/test_environment_provisioning.py`, 새 `tests/unit/test_dependency_reconciliation.py`, 이 문서와 README/Architecture/인수 기준/기존 환경 안내다. 시작 시 27개 WIP를 백업했으며 18개는 bytes 그대로이고 관련 9개만 확장했다. Stage/Commit/Push는 하지 않았다.

최종 검사에서 **SOC live 작업 트리 상태 해시는 준비 시점과 달라졌다**. 변경 주체는 확인하지 못했다. 관측된 HEAD는 `9cd1de1266eb148dde8035ae4a999ee91c486cf1`이며 이를 실험 입력으로 채택하지 않았다. 본 작업은 SOC 저장소의 파일 쓰기·checkout·병합·커밋 명령을 수행하지 않았다. 고정 e7ffeb9 소스/모델/과거 환경·증거 818파일과 SDK 원본/스냅샷 해시는 유지됐다. 따라서 `postflight.json`의 준비 완료 시점 검사와 최종 `verification.json`의 live 상태 변경 관측을 구분하며 원본 작업 트리 전체가 동일하다고 주장하지 않는다. 입력 재생성이나 실제 실행 전에는 이 상태를 다시 확인해야 한다.

## 승인된 원본 메타데이터 검증 결과

2026-10-15 02:04:37 UTC. 검토 파일 SHA-256 `f0cd2fc7ec66387312b7e262f58eaa95f9a1e7cdc0f93bde847c98c68b40c456`, 참조 파일·curl 바이너리·실제 argv·출처·용량 한도를 실행 전에 대조했다. 새 private 디렉터리 `artifacts/phase6a-dependency-resolution-20261015/review-v2/acquisition-candidate/`에만 다운로드했다. 승인 파일은 수정하지 않고 실행 Receipt에 이번 사용을 기록했다.

| 원본 Wheel | 실제 bytes | 검증된 SHA-256 |
| --- | --- | --- |
| ai-edge-litert 2.3.0, cp312/Linux x86_64 | 21,781,762 | `dc9f56c23e0dcf182b6c35f23fbb102ed048296588882b806d5eff7654c04c88` |
| backports-strenum 1.3.1, py3-none-any | 8,304 | `cdcfe36dc897e2615dc793b7d3097f54d359918fc448754a517e6f23044ccf83` |

추가로 승인된 uv-build 0.12.8/0.13.0 version JSON 두 개만 조회했다. 네 요청의 수신 파일 총량은 **21,827,176bytes**, 시간은 **0.79초**, URL당 시도는 1회, 재시도 0회였다. 총 승인 한도 25,984,370bytes/600초 이내다. 파일별 전송 Exit Code는 0이며 HTTP status는 별도 수집하지 않아 null로 기록했다. JSON에서 반환된 다른 URL에는 접근하지 않았다.

원본 METADATA SHA는 각각 `da985cbb4e108b24bc042bd4a12239b752510b31e91112c6446cfcc7baa5e4b7`, `00c9808e6b16b66f0800c99a7764ec880cc3e4213aefcc969549aa638dc2ceb1`이고 기존 캐시와 **bytes 동일**하다. ZIP 경로·symlink·크기·metadata identity 검사를 통과했으며 METADATA만 읽고 모듈을 import하지 않았다.

- LiteRT 2.3.0에는 Requires-Python 선언이 없으며, `Requires-Dist: backports.strenum`에는 Python marker나 extra 조건이 없다. 따라서 기본 기능에서도 이 요구가 활성화된다.
- LiteRT의 `npu-intel`, `npu-sdk`, `model-utils` extra 전용 요구는 이번 기본 LiteRT 구성에서 비활성이다. 새 NPU/기타 패키지는 다운로드하지 않았다.
- backports-strenum 1.3.1 원본에는 **`Requires-Python: >=3.8.6,<3.11`**이 있다. pure Python Wheel tag가 맞더라도 Python 3.12.14의 선언상 지원 범위를 만족하지 않는다.
- 따라서 승인된 고정 아카이브 조합의 Python 제약 충돌은 **CONFIRMED**다. 실제 import/ABI/추론 성공·실패를 실행한 결과는 아니다. 원래 Quality 실패의 하위 원인과도 구분한다.

공식 JSON에서 확보한 Linux x86_64 build backend pin은 다음과 같다. 두 backend Wheel은 **미다운로드·미설치**이며 아래 archive hash는 JSON 선언값이다.

| backend | Wheel bytes(선언) | SHA-256(공식 JSON) |
| --- | --- | --- |
| uv-build 0.12.8 | 1,601,353 | `bb68e5da4e6a79aa24eb03f31b41130f98cddc5d4077f8758e0712c1790d2e5d` |
| uv-build 0.13.0 | 1,499,225 | `450818d52535a43663982fa8306e4b8057986234b94a6cecb964958fd49b5602` |

두 backend의 JSON Requires-Python `>=3.8`과 Wheel tag는 대상에 맞는다. 실제 archive/공유 라이브러리/실행 검증은 별도다. 기존의 backend hash UNKNOWN 항목은 새 계획에서 위 pin으로 보완했다.

새 산출물은 `acquisition-candidate/reassessment/`에 저장했다. `graphs/*.json`은 원본 두 패키지의 근거를 UNBOUND_CACHE에서 hash-verified Wheel metadata로 바꿨다. 원본 `graphs/`와 승인된 예전 명세를 덮어쓰지 않았다.

| 새 산출물 | 내용 |
| --- | --- |
| `python-compatibility.json` | Requires-Python/Requires-Dist/marker/extra/대상 tag와 캐시 비교 |
| `graphs/{soc-base,quality-edge,three-model}.json` | 새 근거의 재계산 결과: UNKNOWN / UNKNOWN / CONFLICT |
| `possible-combinations.json` | 기본·Quality/Edge 정적 후보와 전체 세 모델 BLOCKED 구분 |
| `build-backend-lock.json` | 공식 JSON 출처·응답 hash·정확한 Wheel URL/hash·미취득 상태 |
| `runtime-archive-availability.json` | registry 53개 중 실제 SHA 검증 2개, 나머지 51개 미취득 |
| `native-specification-BLOCKED.json`, `container-specification-BLOCKED.json` | 이전 명세를 parent로 연결한 새 차단 명세 |
| `environment-build-plans.json`, `summary.json` | backend pin 보완·미해결 사항·다음 승인 경계 |

가능한 기본/Quality·Edge 버전 조합은 앞선 표와 같으며 설치 성공으로 승격하지 않았다. 남은 51개 runtime archive, 네 source Wheel, backend archive, Native/Docker 공유 라이브러리·모델 staging·ABI는 미검증이다. 다른 LiteRT/backport 버전이나 TensorFlow 대체는 이번에 조사·실행하지 않았다.

다음 환경 구축 순서는 **정상 Python 제약을 제공하는 upstream 패키징/지원 조합 확정 → 새 아카이브/소스 pin 검토 → 별도 backend 다운로드·source Wheel build 승인 → Native 설치와 Docker image build의 각 승인 → 설치 후 import/모델/추론/기능·정책·동등성 검증**이다. Python 상한 무시·필수 의존성 누락·원본 METADATA 변경·Agent 소스 수정·자동 재시도로 우회하지 않는다. 이번 승인은 모두 소진됐으며 후속 다운로드·설치·빌드 권한을 포함하지 않는다.

이번 변경은 이 문서와 README, Git 제외 디렉터리의 새 실행/재평가 산출물에 한정한다. 제품 Python 코드와 테스트는 변경하지 않았다. 고정 소스·모델·이전 환경/증거 818파일을 다시 해싱해 유지됨을 확인했다. `.venv/bin/pytest -q`: **418 passed, 16 skipped / 12.05초**. Ruff lint/format과 `git diff --check`는 PASS다. Docker skip은 성공 증거로 계산하지 않는다. 설치·Wheel/Docker build·SOC 실행·모델 추론·LLM 호출은 0회이며 Stage/Commit/Push를 하지 않았다.
