#!/usr/bin/env bash
# #1301 백엔드 Python 의존성 잠금 파일(해시 포함)을 만든다 · 갱신한다. 절차는 docs/deploy.md "백엔드 의존성 잠금".
#
#   bash scripts/lock-backend.sh                          # pyproject 를 바꾼 뒤 — 있는 고정은 두고 필요한 것만 바꾼다
#   bash scripts/lock-backend.sh --upgrade-package fastapi  # 한 패키지만 올린다
#   bash scripts/lock-backend.sh --upgrade                # 전부 최신으로 (변경이 크다 — 따로 PR)
#
# 결과 (backend/)
#   requirements-build.lock  sdist 빌드 도구(setuptools). 이미지 · CI 가 먼저 설치하고 --no-build-isolation 으로 빌드한다
#   requirements.lock        운영 의존성 — backend.Dockerfile
#   requirements-dev.lock    운영 + [dev] — CI. requirements.lock 을 제약으로 걸어 겹치는 패키지는 같은 버전이다
#   requirements-audit.lock  CI pip-audit 잡의 도구(pip-audit). 시험 venv 와 따로 설치한다. 겹치는 패키지가 같은 버전이도록
#                            개발 잠금을 제약으로 건다(pip-audit 은 한 번에 읽는 잠금에 같은 패키지의 다른 버전이 있으면 멈춘다)
#
# TradingAgents 는 잠금에 넣지 않는다(--no-emit-package): pip 는 git 의존성에 해시를 걸 수 없다(--require-hashes 가 거부).
# pyproject 의 커밋 SHA 가 내용을 고정하고 backend/install-locked.sh 가 --no-deps 로 따로 설치한다. 그 하위 의존성은 잠금에 들어간다.
# 그래서 TradingAgents SHA 를 올리면 이 스크립트를 다시 돌린다 — 새 SHA 의 요구가 잠금과 어긋나면 이미지 빌드의 pip check 가 멈춘다.
#
# 대상은 이미지 · CI 와 같은 CPython 3.12 / Linux x86_64 다. 베이스 이미지의 Python 마이너를 올리면 --python-version 도 같이 올린다.
# PC(Windows) 개발 설치는 여전히 pip install -e ".[dev]" 이고 이 잠금을 쓰지 않는다.
set -euo pipefail

UV_VERSION=0.13.13
have=$(uv --version 2>/dev/null | awk '{print $2}' || true)
if [ "$have" != "$UV_VERSION" ]; then
  echo "uv $UV_VERSION 이 필요하다 (지금: ${have:-없음}). 예: python -m pip install uv==$UV_VERSION" >&2
  exit 1
fi

cd "$(dirname "$0")/../backend"
common=(--generate-hashes --python-version 3.12 --python-platform x86_64-manylinux_2_28 --quiet
        --custom-compile-command "bash scripts/lock-backend.sh")
uv pip compile requirements-build.in -o requirements-build.lock "${common[@]}" "$@"
uv pip compile pyproject.toml --no-emit-package tradingagents -o requirements.lock "${common[@]}" "$@"
uv pip compile pyproject.toml --extra dev --constraint requirements.lock --no-emit-package tradingagents \
  -o requirements-dev.lock "${common[@]}" "$@"
uv pip compile requirements-audit.in --constraint requirements-dev.lock -o requirements-audit.lock "${common[@]}" "$@"
echo "갱신: backend/requirements-build.lock requirements.lock requirements-dev.lock requirements-audit.lock"
