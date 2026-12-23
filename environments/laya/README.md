# Personal Laya uv project

이 디렉터리는 AAH 루트 프로젝트와 독립적인 Python 3.12/Linux x86_64 의존성 프로젝트다. 루트 `uv.lock`과 `.venv`를 변경하지 않는다. 이 프로젝트의 `uv.lock`이 Personal 설치 기준이며 과거 35개 수동 Wheel 후보 목록은 공급망 검토 기록으로만 보존한다.

현재 직접 의존성은 Laya 0.4.12, Torch 2.14.1+cpu, Transformers 5.0.0, NumPy 2.5.3, Pydantic 2.13.5, Packaging 26.3이다. Pydantic/Packaging은 기존 AAH Worker 계약을 자식 프로세스에서 재사용하기 위한 의존성이다. uv가 전이 의존성까지 해결한다. Torch만 `explicit=true` CPU 인덱스에 고정하며 나머지는 PyPI에서 해결한다. CUDA/NVIDIA 패키지는 허용하지 않는다.

이번 단계에서는 uv lock 해결/검사만 실행했다. 아래 설치 명령은 **후속 설치 승인 후** 사용한다. 기존 `.venv-laya`가 있으므로 `uv venv`로 덮어쓰지 않는다. `sync`는 이 전용 환경을 Lock과 맞추며 기존 Torch 관련 버전을 일부 변경할 수 있다. 정확한 변경 범위는 설치 검토 자료에 고정한다.

```bash
# 승인 후, 저장소 루트에서. AAH의 .venv는 이 명령의 대상이 아니다.
UV_PROJECT_ENVIRONMENT="$PWD/.venv-laya" uv sync \
  --project environments/laya --locked --no-build --no-python-downloads \
  --python "$PWD/.venv-laya/bin/python"
```

최초 사용자에게 전용 환경이 없다면 별도 설치 승인 범위에서 `uv venv --python 3.12 --no-python-downloads .venv-laya`를 사용한다. Python 자동 다운로드는 실행 계획에서 허용하지 않는다. Lock 변경은 `uv lock --project environments/laya --no-build --no-python-downloads --python <확인된 Python 3.12>`로 수행하며 `sync --locked`가 자동으로 새 버전을 선택하게 하지 않는다.

설치 후 `uv pip check --python .venv-laya/bin/python`과 별도 승인된 import 검증에서 버전/CPU Torch/직접·전이 의존성을 확인한다. 모델은 별도로 고정 revision의 파일 5개를 받아 SHA-256을 검증하며 `uv sync`에 모델 다운로드 권한은 없다. Import 검증은 모델 생성/로딩/추론을 포함하지 않는다.

Personal venv는 Sandbox가 아니다. 오프라인 라이브러리 설정은 OS 네트워크 차단이 아니며 동일 UID 파일 접근을 격리하지 않는다. 실제 추론은 새 PersonalLayaRequest의 정확한 TOOL 승인 후에만 수행한다. Docker·별도 User Namespace·관리형 Wheel 설치는 이 Personal 경로의 선행 조건이 아니다.
