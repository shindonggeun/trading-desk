#!/bin/sh
# #1301 잠금 파일로 의존성을 설치한다. backend.Dockerfile(운영) · CI(개발 잠금)가 같은 순서로 쓴다.
#   sh install-locked.sh requirements.lock        # 운영 이미지
#   sh install-locked.sh requirements-dev.lock    # CI
# 설치할 venv 의 python · pip 가 PATH 앞에 있어야 한다. trading-desk 자신은 부르는 쪽이 --no-deps 로 설치하고 pip check 한다.
#
# 1. 빌드 도구(setuptools)를 해시로 설치 → 2. 잠금 전체를 해시로, 격리 빌드 없이(빌드 도구도 해시로 확인한 것만 쓴다)
# 3. TradingAgents 를 pyproject 의 git 커밋 SHA 로 --no-deps 설치 — git 의존성은 해시를 걸 수 없어 SHA 가 내용을 고정한다
# 4. 설치된 배포판이 잠금과 정확히 같은지 확인한다(빠진 것 · 더 들어온 것 · 버전 차이 모두 실패).
#    개발 잠금이면 운영 잠금(requirements.lock)과 겹치는 패키지의 버전이 같은지도 본다 — CI 가 시험한 버전 = 이미지 버전
set -eu
lock=${1:?"usage: install-locked.sh requirements.lock|requirements-dev.lock"}
here=$(cd "$(dirname "$0")" && pwd)

pip install --require-hashes --no-deps -r "$here/requirements-build.lock"
pip install --require-hashes --no-deps --no-build-isolation -r "$here/$lock"
ta=$(python -c '
import sys, tomllib
deps = tomllib.load(open(sys.argv[1], "rb"))["project"]["dependencies"]
pinned = [d for d in deps if d.replace(" ", "").startswith("tradingagents@git+")]
assert len(pinned) == 1 and len(pinned[0].rsplit("@", 1)[1]) == 40, "tradingagents must be one git URL pinned to a full commit SHA"
print(pinned[0])' "$here/pyproject.toml")
pip install --no-deps --no-build-isolation "$ta"

python - "$here/requirements.lock" "$here/requirements-build.lock" "$here/$lock" <<'PY'
import re, sys
from importlib.metadata import distributions

def canon(name):
    return re.sub(r"[-_.]+", "-", name).lower()

def pins(path):
    found = {}
    for line in open(path, encoding="utf-8"):
        m = re.match(r"([A-Za-z0-9][A-Za-z0-9._-]*)==([^\s;\\]+)", line)
        if m:
            found[canon(m[1])] = m[2]
    return found

runtime, want = pins(sys.argv[1]), {**pins(sys.argv[2]), **pins(sys.argv[3])}
drift = [f"  {n}: requirements.lock {v} / {sys.argv[3].rsplit('/', 1)[-1]} {want.get(n)}"
         for n, v in sorted(runtime.items()) if want.get(n) != v]
if drift:
    sys.exit("the lock files disagree - rerun bash scripts/lock-backend.sh:\n" + "\n".join(drift))
have = {canon(d.metadata["Name"]): d.version for d in distributions()}
outside = {"pip", "tradingagents", "trading-desk"}
bad = [f"  {n}: lock {want.get(n)} / installed {have.get(n)}"
       for n in sorted((set(want) | set(have)) - outside) if want.get(n) != have.get(n)]
if "tradingagents" not in have:
    bad.append("  tradingagents: not installed")
if bad:
    sys.exit("installed packages differ from the lock files:\n" + "\n".join(bad))
print(f"lock ok: {len(want)} pinned packages + tradingagents")
PY
