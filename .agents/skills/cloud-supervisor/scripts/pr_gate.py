#!/usr/bin/env python3
"""Check one assigned Trading Desk PR and optionally request a rebase merge."""

import argparse
import json
import os
import re
import subprocess
import sys
from pathlib import PurePosixPath

REPO = "shindonggeun/trading-desk"
BASE = "develop"
PR_FIELDS = (
    "state,isDraft,isCrossRepository,baseRefName,headRefName,headRefOid,"
    "body,mergeable,mergeStateStatus,reviewDecision,statusCheckRollup,changedFiles,"
    "closingIssuesReferences,mergeCommit"
)
SHA = re.compile(r"[0-9a-f]{40}")


class Hold(Exception):
    """The supervisor must recheck or resolve a condition before merging."""


def gh(*args):
    run = subprocess.run(
        ["gh", *args], capture_output=True, text=True, encoding="utf-8",
        env={**os.environ, "GH_HOST": "github.com"}, timeout=12, check=False,
    )
    if run.returncode:
        raise Hold(run.stderr.strip() or f"gh {args[0]} 종료 코드 {run.returncode}")
    return run.stdout


def pr_snapshot(pr):
    return json.loads(gh("pr", "view", str(pr), "--repo", REPO, "--json", PR_FIELDS))


def validate_pr(pr, issue, branch, head):
    if (
        pr["state"] != "OPEN" or pr["isDraft"] or pr["isCrossRepository"]
        or pr["baseRefName"] != BASE or pr["headRefName"] != branch
        or pr["headRefOid"] != head
    ):
        raise Hold("열린 작업 PR의 저장소, 브랜치 또는 검증한 HEAD가 배정과 다릅니다.")
    links = re.findall(r"(?m)^Issue Number:[ \t]*#([0-9]+)[ \t]*\r?$", pr["body"])
    if links != [str(issue)]:
        raise Hold("PR 본문의 Issue Number가 배정 이슈와 일치해야 합니다.")
    if pr["closingIssuesReferences"]:
        raise Hold("자동 종료 링크 대신 이슈의 완료 기준을 머지 후 확인합니다.")
    if (
        pr["reviewDecision"] not in ("", "APPROVED")
        or pr["mergeable"] != "MERGEABLE" or pr["mergeStateStatus"] != "CLEAN"
    ):
        raise Hold("GitHub 리뷰, 체크 또는 머지 가능 상태가 준비되지 않았습니다.")


def requires_codex_check(paths):
    return any(
        path in {"CLAUDE.md", "AGENTS.md", "GEMINI.md", ".github/workflows/codex-check.yml"}
        or path.startswith((".claude/agents/", ".claude/skills/", ".agents/", ".codex/", ".antigravity/"))
        or (PurePosixPath(path).parent == PurePosixPath("scripts") and path.endswith(".py"))
        for path in paths
    )


def validate_checks(checks, paths):
    required = {("ci", "ci-ok")}
    if requires_codex_check(paths):
        required.add(("codex-check", "sync"))
    passed = set()
    for check in checks:
        check_type = check["__typename"]
        if check_type == "CheckRun":
            key = check["workflowName"], check["name"]
            conclusion = check["conclusion"]
            if check["status"] == "COMPLETED" and conclusion == "SUCCESS":
                passed.add(key)
                continue
            if (
                check["status"] == "COMPLETED" and conclusion == "SKIPPED"
                and key[0] == "ci" and key not in required
            ):
                continue
        elif check_type == "StatusContext" and check["state"] == "SUCCESS":
            continue
        raise Hold(f"현재 HEAD의 체크 대기 또는 실패: {check.get('name', check.get('context'))}")
    if required - passed:
        missing = ", ".join("/".join(key) for key in sorted(required - passed))
        raise Hold(f"현재 HEAD에서 필수 성공 체크를 찾지 못했습니다: {missing}")


def changed_paths(number, expected_files):
    pages = json.loads(gh(
        "api", f"repos/{REPO}/pulls/{number}/files?per_page=100", "--paginate", "--slurp",
    ))
    files = [entry for page in pages for entry in page]
    if not files or len(files) != expected_files:
        raise Hold("PR 변경 경로 전체를 확인할 수 없습니다.")
    return {
        entry[field] for entry in files
        for field in ("filename", "previous_filename") if field in entry
    }


def base_head():
    return gh("api", f"repos/{REPO}/git/ref/heads/{BASE}", "--jq", ".object.sha").strip()


def run_gate(args):
    if not re.fullmatch(rf"[a-z]+/(be|fe|infra|common)/{args.issue}-[a-z0-9][a-z0-9-]*", args.branch):
        raise Hold("이슈 번호를 포함한 전용 작업 브랜치가 필요합니다.")

    initial = pr_snapshot(args.pr)
    validate_pr(initial, args.issue, args.branch, args.head)
    paths = changed_paths(args.pr, initial["changedFiles"])
    if not args.reviewed_ci_change and any(
        p.startswith((".github/workflows/", ".github/actions/")) for p in paths
    ):
        raise Hold("이 HEAD의 CI 정의 및 검증 범위를 감독이 먼저 검토해야 합니다.")

    base = base_head()
    if not SHA.fullmatch(base):
        raise Hold("현재 develop HEAD를 확인할 수 없습니다.")
    comparison = gh("api", f"repos/{REPO}/compare/{base}...{args.head}", "--jq", ".status").strip()
    if comparison != "ahead":
        raise Hold("작업 HEAD가 최신 develop보다 앞서 있어야 합니다.")
    if args.merge:
        rules = json.loads(gh("api", f"repos/{REPO}/rules/branches/{BASE}"))
        if any(rule["type"] == "merge_queue" for rule in rules):
            raise Hold("develop이 GitHub 머지 큐를 요구합니다. 적용되는 머지 방식을 확인하세요.")

    current = pr_snapshot(args.pr)
    validate_pr(current, args.issue, args.branch, args.head)
    validate_checks(current["statusCheckRollup"], paths)
    if base_head() != base:
        raise Hold("검증 중 develop HEAD가 변경됐습니다.")

    if not args.merge:
        return {"status": "ready", "pr": args.pr, "head": args.head, "base": base}

    gh("pr", "merge", str(args.pr), "--repo", REPO, "--rebase", "--match-head-commit", args.head)
    merged = pr_snapshot(args.pr)
    if merged["state"] != "MERGED" or not merged["mergeCommit"]:
        raise Hold("머지 결과가 미확인 상태입니다. GitHub에서 PR 상태를 재조회하세요.")
    return {
        "status": "merged", "pr": args.pr, "head": args.head,
        "merge_sha": merged["mergeCommit"]["oid"],
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("pr", type=int)
    parser.add_argument("--issue", required=True, type=int)
    parser.add_argument("--branch", required=True)
    parser.add_argument("--head", required=True)
    parser.add_argument("--merge", action="store_true")
    parser.add_argument("--reviewed-ci-change", action="store_true")
    args = parser.parse_args()
    if min(args.pr, args.issue) < 1 or not SHA.fullmatch(args.head):
        parser.error("양의 PR·이슈 번호와 40자리 HEAD SHA를 입력하세요.")
    try:
        print(json.dumps(run_gate(args), ensure_ascii=False))
    except (Hold, OSError, subprocess.TimeoutExpired, ValueError, KeyError, TypeError) as error:
        print(json.dumps({"status": "hold", "reason": str(error)}, ensure_ascii=False), file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
