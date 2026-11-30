# 백엔드 역할별 운영 증거 대조 (#965)

[#969](https://github.com/shindonggeun/trading-desk/pull/969)와 [#971](https://github.com/shindonggeun/trading-desk/pull/971)은 배포 선택과 근거 기록을 구현했다.
[#785](https://github.com/shindonggeun/trading-desk/issues/785)의 역할 잡 인계·권한 검증과
[#776](https://github.com/shindonggeun/trading-desk/issues/776)의 [Compose 리허설](compose-split-roundtrip.md)은
격리 환경에서 역할 분리와 워커 유지를 검증한다. 아래 절차는 승인된 운영 증거를 **이미 받은 뒤** 두 완료
기준을 대조하는 데 쓴다.

## 실행별로 필요한 증거

1. 같은 부모 실행의 대상 커밋, 시작·완료 시각, 기본 `SERVICES=auto` 사용 여부, 결과와
   `SERVICES`·`reason`·`PR` 결정 요약을 확인한다. API 전용은 API 라벨만 확인된 사례를 고른다.
   공용 변경 또는 마이그레이션은 `shared-path` 또는 `migration`과 실제 변경 근거를 대조한다.
   수동 전체 배포나 조회 실패에 따른 전체 선택으로 이 기준을 충족할 수 없다.
2. 해당 부모 실행이 준비한 이미지가 한 개인지 확인한다. 모든 하위 실행의 역할·순서·결과가 같은
   부모·대상 커밋·이미지에 연결되는지 대조한다. 원시 결과 설명에는 배포 인계 토큰이 포함되므로
   인계 파일에는 승인된 값과 일치 판정만 옮긴다.
3. 실행 직전과 정상 종료 직후 세 역할의 컨테이너 ID, 이미지 ID, 기동 시각, OCI 커밋 라벨을 대조한다.
   두 스냅숏 사이에 별도 배포·재생성·복구가 없고, 대상 기동 시각이 해당 실행 구간 안인지도 확인한다.
   준비된 이미지를 이미 쓰던 역할이나 건너뛴 역할은 그 실행의 교체 증거로 세지 않는다.
4. 파일에는 실제 값 대신 일관된 별칭을 사용할 수 있다. 같은 값은 같은 별칭, 다른 값은 다른 별칭을
   쓴다. 기동 시각은 전후에 동일한 UTC 형식(예: 둘 다 Z)과 원래 정밀도로 적는다. 호스트·자격·
   원시 로그는 인계하지 않는다.

부모·하위 실행과 스냅숏의 연결, 배포 구간, PR의 변경 종류를 승인 증거로 확인한 뒤 아래 대조를
수행한다. 하나라도 비어 있거나 관측 구간이 겹치면 운영 판정은 **미확인**이다. 결정에 맞는 충분한
자료가 있지만 하위 실행 또는 전후 상태가 어긋나면 **불일치**다.

## 오프라인 대조와 합성 예시

아래 코드를 `check-role-evidence.py`로 저장한다. `python -B check-role-evidence.py`는 네트워크 없이
합성 사례를 검증한다. `python -B check-role-evidence.py approved-summary.json`은 같은 구조로 정리한
승인 파일 한 개를 읽는다. 이 명령의 일치는 입력값 대조 결과다. 운영 완료 판단에는 위 실행별 증거도
필요하다.

```python
import copy
import json
import sys
from datetime import datetime
from pathlib import Path

ROLES = ["api", "collector", "analyst"]
FIELDS = ["id", "image", "started_at", "revision"]


def started(row):
    return datetime.fromisoformat(row["started_at"].replace("Z", "+00:00"))


def compare(data):
    try:
        scopes = {"api-only": (ROLES[:1], {"merged-pr-labels"}),
                  "shared": (ROLES, {"shared-path", "migration"})}
        expected, reasons = scopes[data["case"]]
        before, after = data["before"], data["after"]
        if not all(data[field] for field in ("mode", "reason", "image", "revision")):
            return "missing"
        if set(before) != set(ROLES) or set(after) != set(ROLES):
            return "missing"
        for states in (before, after):
            for row in states.values():
                if not all(isinstance(row[key], str) and row[key].strip() for key in FIELDS):
                    return "missing"
                if started(row).utcoffset() is None:
                    return "missing"
        if (data["mode"] != "auto" or data["reason"] not in reasons
                or data["selected"] != expected
                or data["children"] != [[role, "success"] for role in expected]):
            return "mismatch"
        for role in ROLES:
            old, new = before[role], after[role]
            if role in expected:
                if (old["id"] == new["id"] or old["image"] == data["image"] or started(new) <= started(old)
                        or new["revision"] != data["revision"] or new["image"] != data["image"]):
                    return "mismatch"
            elif any(old[key] != new[key] for key in FIELDS):
                return "mismatch"
    except (KeyError, TypeError, ValueError, AttributeError):
        return "missing"
    return "match"


def example(case):
    target = ROLES[:1] if case == "api-only" else ROLES
    before = {role: {"id": f"{role}-old", "image": "image-a", "revision": "revision-a",
                     "started_at": "2026-01-01T08:00:00Z"} for role in ROLES}
    after = copy.deepcopy(before)
    for role in target:
        after[role] = {"id": f"{role}-new", "image": "image-b", "revision": "revision-b",
                       "started_at": "2026-01-01T09:00:00Z"}
    return {"case": case, "mode": "auto", "selected": target,
            "reason": "merged-pr-labels" if case == "api-only" else "shared-path",
            "revision": "revision-b", "image": "image-b",
            "children": [[role, "success"] for role in target],
            "before": before, "after": after}


if len(sys.argv) > 1:
    try:
        result = compare(json.loads(Path(sys.argv[1]).read_text(encoding="utf-8")))
    except (OSError, ValueError):
        result = "missing"
    print(result)
    raise SystemExit({"match": 0, "mismatch": 1, "missing": 2}[result])

api, shared = example("api-only"), example("shared")
assert compare(api) == compare(shared) == "match"
already_prepared = example("api-only")
already_prepared["before"]["api"]["image"] = already_prepared["image"]
assert compare(already_prepared) == "mismatch"
api["after"]["collector"]["started_at"] = "2026-01-01T09:00:00Z"
assert compare(api) == "mismatch"
shared["after"]["analyst"] = shared["before"]["analyst"]
assert compare(shared) == "mismatch"
del shared["after"]["analyst"]
assert compare(shared) == "missing"
print("synthetic cases passed")
```

`match`는 정규화한 결정·하위 결과·전후 상태가 일치한다는 뜻이다. `mismatch` 또는 `missing`을
받으면 해당 운영 완료 기준을 보류한다. 합성 사례와 격리 리허설 결과는 두 운영 시나리오의 완료 증거로
기록하지 않는다.
