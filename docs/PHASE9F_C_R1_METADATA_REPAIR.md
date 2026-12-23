# Phase 9F-C-R1 — Metadata validation and failure evidence

## 확인된 사실과 한계

9F-C의 Backend/컨테이너 종료 코드는 0이며 verify_artifact의
BUILT_WHEEL_PROJECT_METADATA_MISMATCH 분기에서 거절됐다. 이 분기는 Requires-Dist,
Requires-Python, Provides-Extra를 비교한다. 그 이전 이름·버전·Tag·payload·entrypoint
검사를 지났다는 사실은 코드 순서로 추적되지만 실패 Wheel/실제 METADATA는 기존 정리로
삭제됐다. 당시 실제 필드 차이와 Wheel 해시는 UNKNOWN이며 복원하거나 추측하지 않는다.

검토된 제품의 requires-python 기대 원문은 >=3.12,<3.13이다. 해시가 고정된
Hatchling 1.27.0 Wheel의 hatchling/metadata/core.py 638/643행은 SpecifierSet 파싱 후
str() 결과를 사용한다. metadata/spec.py는 그 값을 Requires-Python 헤더에 기록한다.
따라서 <3.13,>=3.12가 생성되는 경로와 기존 원문 비교의 거짓 거절을 오프라인 Fixture로
재현했다. 이것은 확인된 검증기 결함이며 실제 실패의 유일 원인이라는 증거는 아니다.

## 최소 변경

Requires-Python만 양쪽을 SpecifierSet으로 파싱/문자열 정규화해 비교한다.
샘플 Python 버전에서 동작한다는 이유로 범위를 동일시하지 않는다. None과 빈 문자열,
다른 상한/하한, 잘못된 문법은 여전히 구분한다. uv_build와 Hatchling에 동일 규칙을 적용한다.

프로젝트/파일명/dist-info/METADATA 이름은 기존 canonicalize_name, 버전은 기존 검사,
WHEEL Tag와 대상 플랫폼, entrypoint·소스 파일 집합/해시, 미승인 dist-info 항목,
Requires-Dist/extras, Hatchling RECORD 검사는 유지한다. 새로운 우회 예외는 없다.

## 실패 증거

SecureBuildResult에 선택적 WheelFailureEvidence를 추가한다. 이전 JSON/API는 유지한다.
실제 출력 바이트 검증에 진입한 뒤 실패하면 Wheel SHA-256·크기·검증 구현 해시와 단계를
남긴다. Metadata 실패는 세 필드의 일치 여부와 기대/실제 값의 SHA-256만 기록한다.
실패 코드는 기존 result.error_code를 사용한다. 임의 METADATA 내용이나 Credential은
Receipt에 쓰지 않는다. 미검증 Wheel은 기존 정리 경로에서 삭제하고 성공 Artifact 경로를
발급하지 않는다. 파일 보존/격리 기능이나 권한은 이번 변경에 추가하지 않는다.

## 새 승인과 경계

새 검토 자료는 artifacts/phase9f-c-r1-metadata-20261019/execution-approval-request.json.
동일한 불변 9F-A 135개 소스/Backend5개/고정 이미지/3.12.15/CPU1/RAM512MiB/PID16/180초를
새 구현 해시·새 plan/approval ID·만료·검토 SHA에 결합한다. 기존 고정 출력 루트를 사용하지만
새 UUID attempt와 EXCL 승인 마커로 분리하고 기존 실패 기록은 삭제/덮어쓰지 않는다.
제품 스냅샷에는 이번 실행기 수정이 포함되지 않는다.
실제 빌드/설치/Docker/API 실행은 0회. 이전 승인은 재사용하지 않는다.
실제 이미지/Python/격리 지원은 새 승인 후 Backend 전 preflight가 다시 확인한다.

오프라인 Fixture는 제약 순서 정규화, 실제 다른 제약·이름·버전·dist-info·Tag·entrypoint·
RECORD 변조 거절, 안전한 실패 Receipt와 삭제/원본 보존, 기존 uv_build/Hatchling 경계를 검사한다.
실제 Wheel 성공은 별도 승인된 재빌드 전 UNKNOWN이다. Phase 6A BLOCKED / INCONCLUSIVE 유지.
