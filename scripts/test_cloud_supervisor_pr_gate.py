"""Exercise the Cloud supervisor's PR merge restrictions without a network."""

import importlib.util
import json
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

PATH = (
    Path(__file__).resolve().parents[1]
    / ".agents/skills/cloud-supervisor/scripts/pr_gate.py"
)
SPEC = importlib.util.spec_from_file_location("pr_gate", PATH)
gate = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(gate)

HEAD = "a" * 40
BASE = "b" * 40
BRANCH = "feature/infra/123-codex-supervisor"


def job(workflow, name, conclusion="SUCCESS", status="COMPLETED"):
    return {
        "__typename": "CheckRun", "workflowName": workflow, "name": name,
        "status": status, "conclusion": conclusion,
    }


class CheckTest(unittest.TestCase):
    def test_canonical_ci_with_conditional_skips(self):
        gate.validate_checks([job("ci", "ci-ok"), job("ci", "images", "SKIPPED")], ["README.md"])

    def test_missing_failed_or_cancelled_checks_hold(self):
        good = job("ci", "ci-ok")
        scenarios = [
            [],
            [job("other", "ci-ok")],
            [job("ci", "ci-ok", "SKIPPED")],
            [good, job("ci", "backend", "", "IN_PROGRESS")],
            [good, job("ci", "frontend", "CANCELLED")],
            [good, job("ci", "deploy-scripts", "FAILURE")],
        ]
        for checks in scenarios:
            with self.subTest(checks=checks), self.assertRaises(gate.Hold):
                gate.validate_checks(checks, ["README.md"])

    def test_codex_workflow_is_required_for_the_configured_paths(self):
        paths_to_check = [
            ".agents/skills/orchestrator/SKILL.md", ".claude/skills/orchestrator/SKILL.md",
            ".agents/agents/architect.md", ".antigravity/agent-models.json", "GEMINI.md",
            "scripts/test_sync_agent_skills.py", ".github/workflows/codex-check.yml",
        ]
        good = job("ci", "ci-ok")
        for path in paths_to_check:
            with self.subTest(path=path):
                with self.assertRaises(gate.Hold):
                    gate.validate_checks([good], [path])
                gate.validate_checks([good, job("codex-check", "sync")], [path])


class MergeTest(unittest.TestCase):
    def setUp(self):
        self.args = SimpleNamespace(
            pr=456, issue=123, branch=BRANCH, head=HEAD, merge=True,
            reviewed_ci_change=False,
        )
        self.pr = {
            "state": "OPEN", "isDraft": False, "isCrossRepository": False,
            "baseRefName": "develop", "headRefName": BRANCH, "headRefOid": HEAD,
            "body": "Issue Number: #123\n", "mergeable": "MERGEABLE",
            "mergeStateStatus": "CLEAN", "reviewDecision": "",
            "changedFiles": 1, "closingIssuesReferences": [], "mergeCommit": None,
            "statusCheckRollup": [job("ci", "ci-ok")],
        }
        self.paths = [{"filename": "README.md"}]
        self.current = dict(self.pr)
        self.base = BASE
        self.initial_base = BASE
        self.comparison = "ahead"
        self.rules = []
        self.calls = []

    def gh(self, *args):
        self.calls.append(args)
        if args[:2] == ("pr", "view"):
            view_count = sum(call[:2] == ("pr", "view") for call in self.calls)
            if view_count == 1:
                return json.dumps(self.pr)
            if view_count == 2:
                return json.dumps(self.current)
            return json.dumps(dict(self.current, state="MERGED", mergeCommit={"oid": "c" * 40}))
        if args[0] == "api":
            if "/files?" in args[1]:
                return json.dumps([self.paths])
            if "/git/ref/" in args[1]:
                count = sum(call[0] == "api" and "/git/ref/" in call[1] for call in self.calls)
                return self.initial_base if count == 1 else self.base
            if "/compare/" in args[1]:
                return self.comparison
            if "/rules/" in args[1]:
                return json.dumps(self.rules)
        if args[:2] == ("pr", "merge"):
            return ""
        self.fail(f"Unexpected command: {args!r}")

    def assert_held_without_merge(self):
        with patch.object(gate, "gh", side_effect=self.gh), self.assertRaises(gate.Hold):
            gate.run_gate(self.args)
        self.assertFalse(any(call[:2] == ("pr", "merge") for call in self.calls))

    def test_preview_is_read_only(self):
        self.args.merge = False
        with patch.object(gate, "gh", side_effect=self.gh):
            self.assertEqual(gate.run_gate(self.args)["status"], "ready")
        self.assertFalse(any(call[:2] == ("pr", "merge") for call in self.calls))

    def test_rebase_is_pinned_to_the_validated_head(self):
        with patch.object(gate, "gh", side_effect=self.gh):
            self.assertEqual(gate.run_gate(self.args)["merge_sha"], "c" * 40)
        self.assertIn(
            ("pr", "merge", "456", "--repo", gate.REPO, "--rebase", "--match-head-commit", HEAD),
            self.calls,
        )

    def test_changed_head_holds(self):
        self.current["headRefOid"] = "d" * 40
        self.assert_held_without_merge()

    def test_changed_base_holds(self):
        self.base = "d" * 40
        self.assert_held_without_merge()

    def test_branch_behind_develop_holds(self):
        self.comparison = "diverged"
        self.assert_held_without_merge()

    def test_wrong_issue_holds(self):
        self.pr["body"] = "Issue Number: #124\n"
        self.assert_held_without_merge()

    def test_merge_queue_holds(self):
        self.rules = [{"type": "merge_queue"}]
        self.assert_held_without_merge()

    def test_workflow_rename_requires_review(self):
        self.paths = [{"filename": "docs/old.yml", "previous_filename": ".github/workflows/old.yml"}]
        self.assert_held_without_merge()
