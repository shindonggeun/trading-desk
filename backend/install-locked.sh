#!/bin/sh
# #1301 잠금 파일로 의존성을 설치한다. backend.Dockerfile(운영) · CI(개발 잠금)가 같은 순서로 쓴다.
#   sh install-locked.sh requirements.lock        # 운영 이미지
#   sh install-locked.sh requirements-dev.lock    # CI
# 설치할 venv 의 python · pip 가 PATH 앞에 있어야 한다. trading-desk 자신은 부르는 쪽이 --no-deps 로 설치하고 pip check 한다.
#
# 0. 설치 전 확인: 잠금에는 `이름==버전 \` · `--hash=sha256:…` · 주석만 있어야 한다(--extra-index-url 같은 옵션 줄 거부).
#    개발 잠금이면 운영 잠금(requirements.lock)과 겹치는 패키지의 버전이 같은지 본다 — CI 가 시험한 버전 = 이미지 버전.
#    pyproject 의 TradingAgents 는 포크 저장소 URL + 40자 커밋 SHA 여야 한다
# 1. 빌드 도구(setuptools)를 해시로 설치 → 2. 잠금 전체를 해시로, 격리 빌드 없이(빌드 도구도 해시로 확인한 것만 쓴다)
# 3. TradingAgents 를 그 SHA 로 --no-deps 설치 — git 의존성은 해시를 걸 수 없어 SHA 가 내용을 고정한다
# 4. 설치된 배포판이 잠금과 정확히 같은지(빠진 것 · 더 들어온 것 · 버전 차이 모두 실패), TradingAgents 가 그 커밋인지 확인한다
set -eu
lock=${1:?"usage: install-locked.sh requirements.lock|requirements-dev.lock"}
here=$(cd "$(dirname "$0")" && pwd)
check=$(mktemp)
trap 'rm -f "$check"' EXIT

cat > "$check" <<'PY'
import json, re, sys, tomllib
from importlib.metadata import distribution, distributions

TA = re.compile(r"tradingagents @ git\+https://github\.com/shindonggeun/TradingAgents\.git@([0-9a-f]{40})")
PIN = re.compile(r"([a-z0-9][a-z0-9._-]*)==(\S+) \\")
HASH = re.compile(r"    --hash=sha256:[0-9a-f]{64}( \\)?")


def canon(name):
    return re.sub(r"[-_.]+", "-", name).lower()


def pins(path):
    found = {}
    for no, line in enumerate(open(path, encoding="utf-8"), 1):
        line = line.rstrip("\n")
        if not line or line.lstrip().startswith("#") or HASH.fullmatch(line):
            continue
        m = PIN.fullmatch(line)
        if not m:
            sys.exit(f"{path}:{no}: only pins, hashes and comments belong in a lock file: {line!r}")
        found[canon(m[1])] = m[2]
    return found


def tradingagents(pyproject):
    deps = tomllib.load(open(pyproject, "rb"))["project"]["dependencies"]
    matches = [TA.fullmatch(d) for d in deps if canon(d.split("@")[0].strip()) == "tradingagents"]
    if len(matches) != 1 or matches[0] is None:
        sys.exit("pyproject: tradingagents must be the fork URL pinned to a full 40-hex commit SHA")
    return matches[0]


mode, pyproject, runtime_lock, build_lock, lock = sys.argv[1:6]
runtime, want = pins(runtime_lock), {**pins(build_lock), **pins(lock)}
ta = tradingagents(pyproject)
if mode == "pre":
    drift = [f"  {n}: requirements.lock {v} / {lock.rsplit('/', 1)[-1]} {want.get(n)}"
             for n, v in sorted(runtime.items()) if want.get(n) != v]
    if drift:
        sys.exit("the lock files disagree - rerun bash scripts/lock-backend.sh:\n" + "\n".join(drift))
    print(ta[0])
    sys.exit(0)

have = {canon(d.metadata["Name"]): d.version for d in distributions()}
outside = {"pip", "tradingagents", "trading-desk"}
bad = [f"  {n}: lock {want.get(n)} / installed {have.get(n)}"
       for n in sorted((set(want) | set(have)) - outside) if want.get(n) != have.get(n)]
try:
    origin = json.loads(distribution("tradingagents").read_text("direct_url.json") or "{}")
except Exception:
    origin = {}
if origin.get("vcs_info", {}).get("commit_id") != ta[1]:
    bad.append(f"  tradingagents: want commit {ta[1]}, installed {origin.get('vcs_info', {}).get('commit_id')}")
if bad:
    sys.exit("installed packages differ from the lock files:\n" + "\n".join(bad))
print(f"lock ok: {len(want)} pinned packages + tradingagents {ta[1][:12]}")
PY

run_check() {
  python -I "$check" "$1" "$here/pyproject.toml" "$here/requirements.lock" "$here/requirements-build.lock" "$here/$lock"
}
ta=$(run_check pre)
pip install --require-hashes --no-deps -r "$here/requirements-build.lock"
pip install --require-hashes --no-deps --no-build-isolation -r "$here/$lock"
pip install --no-deps --no-build-isolation "$ta"
run_check post
