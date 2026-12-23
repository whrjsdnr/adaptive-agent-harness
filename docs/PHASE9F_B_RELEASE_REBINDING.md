# Phase 9F-B — Trusted Product Release Rebinding

보존된 Phase 9F-A 135개 파일 스냅샷을 별도 제품 릴리스로 결합한다.
R4 SOURCE_INVENTORY/POLICY/POLICY_HASH와 기존 승인·실패 기록은 유지한다.
새 RELEASE_INVENTORY는 전체 상대 경로→SHA-256 집합으로 결정하며 이름·호출자 플래그나
동적 등록 API로 신뢰 분류를 바꾸지 않는다. 외부 Agent 입력은 기존 경계를 유지한다.

새 정책은 135개 파일/제품 ID/Backend 5개/Python3.12.15/Hatchling1.27.0 및
고정 Docker 이미지·출력 경로·CPU1/RAM512MiB/PID16/180초와 결합한다.
prepare_product가 검증된 입력에 맞는 정책 해시를 선택한다. execute와 Docker Adapter에서
동일한 정책·구현·계획·승인 만료를 다시 검사하고 staging 해시를 검증한다.
출력 변경은 새 릴리스 정책에서 거절되며 기존 정책의 동작은 보존한다.

공유 User Namespace는 이 정확한 제품 빌드에만 선택 사항이다. 비특권 UID10001,
network none, read-only root/input, cap-drop ALL, no-new-privileges, 출력 tmpfs 한도와
기존 사전검사는 유지한다. Agent Runtime 기본 require_separate_user_namespace는 변경하지 않는다.
현재 Docker 존재/이미지/Python/격리 지원은 이번 단계에서 실행 확인하지 않았다.
승인 후 실제 Backend 전에 기존 preflight가 검사하며 실패 시 빌드하지 않는다.

## 소스 검토

artifacts/phase9f-b-release-20261019/source-review.json은 135개 전부의 경로·해시·모드·
링크·유형·패키지 포함 여부와 동적 호출/네트워크 흔적의 행 번호를 기록한다.
기존 reject_packaging_content를 전 파일에 적용했다. 민감 값이나 소스 원문은 보고하지 않는다.
플랫폼에는 실제 subprocess/HTTP Adapter 코드가 포함되지만 이번 검토에서 실행하지 않았다.
명시적 shell=True 호출은 없고 임의 shell 도구를 추가하지 않았다. 간접 실행·모든 비밀정보의
부재를 정적 스캔만으로 증명하지 않는다. custom Hatch build hook은 없으며 기존 고정
PEP517 build_wheel을 사용한다. 제품 모듈을 빌드 과정에서 Agent로 실행하지 않는다.

## 스냅샷과 실행 구현의 구분

빌드 대상은 Phase 9F-A 스냅샷이다. 이번 9F-B의 실행기 정책 변경은 그 Wheel에 포함되지 않는다.
새 제품에 변경까지 포함하려면 다시 Manifest를 검토해야 한다. 원본 스냅샷을 갱신하거나
이전 승인 파일을 수정하지 않는다. 구현 해시 변화는 이전 실행 승인을 무효화한다.

## 승인과 검증

새 execution-approval-request.json은 REQUIRES_EXPLICIT_APPROVAL이며 실행 권한은 false다.
approval-scope.json은 사용자 승인을 받기 위한 정확한 계획·만료 범위이며 자동 승인이 아니다.
사용자가 검토 SHA를 명시적으로 승인한 뒤에만 execute_once.py를 실행한다. 단일 시도 마커,
Receipt/실패 로그 보존과 기존 컨테이너·staging 정리를 재사용한다. 설치 권한은 포함하지 않는다.

오프라인 회귀는 새/구 신뢰 기준, 소스·Backend·구현·승인·이미지·출력·자원 변조 거절,
기존 uv_build/Hatchling 실패 정리와 CLI/Provider/Preparation 호환성을 확인한다.
실제 Docker·Wheel 빌드·설치는 0회다. IMPLEMENTED/OFFLINE_VERIFIED와 BUILD_VERIFIED를 구분한다.
Phase 6A BLOCKED / INCONCLUSIVE 유지. Git Stage/Commit/Push 없음.
