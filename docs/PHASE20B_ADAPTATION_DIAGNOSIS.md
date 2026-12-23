# Phase 20-B — Real source diagnosis and adaptation candidates

이번 단계는 오프라인 진단이며 Runtime 실행이 아니다.

기존 Analyzer·CompatibilityEngine·Harness Generator·EnvironmentDependencyResolver·CandidatePlanner·
PortingManager·World inspector를 재사용한다. `porting/agent_diagnosis.py`는 실제 소스/지원 리소스의
해시를 결합하는 제한된 adapter이며 설치·빌드·Simulator·Agent 실행기를 추가하지 않는다.

## Chat 도구와 권한

기존 14개에 다음 3개 도구를 추가했다. 인자는 계속 빈 object만 허용한다.

| 도구 | 권한 | 범위 |
|---|---|---|
| inspect_gazebo_world | INVOKE_TOOL | 소스에 결합된 World/Model/ELF와 구성 후보의 읽기 전용 진단 |
| diagnose_adaptation | INVOKE_TOOL | 기존 Resolver/Planner/Porting의 정적 평가·차단 분류 |
| generate_adaptation_artifacts | PACKAGE | 정확한 검토 파일/바이트/변경 내역의 새 private 구성 패키지 발행 |

모델이 경로·Shell·권한을 인자로 전달할 수 없다. PACKAGE는 TOOL 승인으로 실행할 수 없고,
생성은 Runtime 승인과 별개다. 출력에는 최대 Artifact 256MiB와 정확한 파일 SHA/크기를 표시한다.
Runtime image/Lock이 없으면 실행 가능한 Harness를 만들지 않는다. 자료 패키지의 GENERATED는
Agent 또는 Gazebo 실행 성공이 아니다. 출력 파일을 덮어쓰지 않는다.

자연어 예: “드론 Agent 분석하고 Gazebo 맵 확인한 다음 Harness 생성 준비해줘.”
분석→World 진단→적응 진단→Compatibility→Harness 계획→Runtime 정적 조회로 연결된다.
기존 blanket predecessor 차단을 도구별 선행 조건으로 바꿨다. Harness가 BLOCKED여도 독립
진단은 계속하며, 그 Harness를 요구하는 Incubation은 PREDECESSOR_BLOCKED로 남는다.
무결성·권한·예외 실패는 정상 준비 결과로 대체하지 않는다.

## World 후보의 의미

원본 World의 절대 plugin filename을 기본 정책에서 허용하지 않는다. 유일한 로컬 공급자의
정확한 SHA를 결합한 **별도 후보**에서 basename으로 바꾼다. Model namespace, 명시적
프로파일 override, bare include, 제공된 legacy material 리소스를 닫힌 상대 경로로 배치한다.
Symlink/Hardlink·원격 URI·경로 이탈·모호한 공급자는 차단한다. 기존 World inspector의 정책은 유지한다.

원본 충실도 후보가 256MiB 정적 한도를 넘으면 전역 상한을 올리지 않는다. 제공된 대형
지면 PBR을 제외한 진단용 후보를 별도로 평가한다. 이는 지오메트리·센서·자세·관성·joint·physics
서브트리 해시를 보존하지만 **시각적으로 원본과 동등하지 않다**. 원본 텍스처나 SDF를 수정하지 않는다.
실제 Runtime에서 이 후보를 선택하려면 명시적인 Scene 선택과 새 정확 SHA 승인이 필요하다.
원본 충실도 시험/성능 비교의 대체 입력으로 사용할 수 없다. Shader 전이 참조와 실제 렌더링은 UNKNOWN이다.

AArch64 plugin의 경로를 바꿔도 x86 ABI가 되지 않는다. 현재 필요한 사용자 plugin은
libWildSeedSprites.so이며, 나머지 공급 ELF 목록과 실제 선택된 공급자를 분리한다.
과거 MOG2 이미지의 Import 증거는 현재 ML Agent 또는 현재 Docker 이미지 상태의 증거가 아니다.
opencv-contrib-python을 opencv-python의 충족 증거로 바꾸지 않는다.

## 의존성과 증거

기존 Resolver의 Linux CP312 후보 경로를 사용한다. Mac 관측 pin과 Linux Wheel/ABI/전이 Lock을
구분한다. 직접 제약 충돌과 LOCK_VERSION_REQUIRED를 별도 기록한다. Artifact가 없으면 UNKNOWN/
BLOCKED를 유지한다. CPU/offscreen은 소스가 지원하는 후보이며 실제 추론 성공/자원 적합성은 미검증이다.

기록: `artifacts/phase20b-adaptation-20261102/`. 원본 후보/실패·리소스 초과·진단용 후보·Task/Audit/
독립 SQLite 복원·정적 비교 자료를 보존한다. 화면은 터미널에만 표시한다. 프레임·Gazebo 화면·
성능 측정을 만들지 않으며 SVG/PNG는 실제 코드/메트릭/PTY 셀에 근거한 명시적 정적 시각화다.

실제 실행은 새로운 정확한 SHA·유효 DEV_TEST 계약 전 금지한다. X86_CORE_ACCEPTED는 과거
고정 Revision 증거로 보존한다. ARM64 DEFERRED, Phase6A BLOCKED / INCONCLUSIVE, 최적화 HOLD 유지.
