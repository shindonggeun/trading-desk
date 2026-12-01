import contextlib
import copy
import io
import json
import sys
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from jenkins import check_backend_rollout_evidence as evidence

SAMPLE = Path(__file__).with_name("tests") / "fixtures" / "backend-rollout-evidence.json"


class BackendRolloutEvidenceTests(unittest.TestCase):
    def run_summary(self, data):
        with TemporaryDirectory() as temp:
            path = Path(temp) / "summary.json"
            path.write_text(json.dumps(data), encoding="utf-8")
            return self.run_file(path)

    def run_file(self, path):
        out = io.StringIO()
        with patch.object(sys, "argv", ["evidence", str(path)]), contextlib.redirect_stdout(out):
            status = evidence.main()
        return status, json.loads(out.getvalue())

    def sample(self):
        return json.loads(SAMPLE.read_text(encoding="utf-8"))

    def add_target(self, data, role):
        child = data["children"][0]
        data["children"].append({**child, "role": role})
        new = data["after"]["services"]["api"]
        data["after"]["services"][role] = {**new, "id": f"{role}-new"}

    def test_api_only_and_two_role_selection(self):
        self.assertEqual((0, {"result": "match", "expected": ["api"], "selected": ["api"],
                              "pr_label_roles": ["api"], "issues": []}), self.run_file(SAMPLE))
        sample = self.sample()
        self.add_target(sample, "analyst")
        sample["expectation"]["roles"].append("analyst")
        sample["parent"]["decision"] = (
            "백엔드 배포 판정: SERVICES=api,analyst reason=merged-pr-labels PR=#1:backend-api #2:backend-analyst"
        )
        status, report = self.run_summary(sample)
        self.assertEqual(0, status)
        self.assertEqual(["api", "analyst"], report["selected"])

    def test_shared_and_migration_require_all_roles_to_change(self):
        for reason in ("shared-path", "migration"):
            with self.subTest(reason=reason):
                sample = self.sample()
                sample["expectation"].pop("roles")
                sample["expectation"]["reason"] = reason
                sample["parent"]["decision"] = f"백엔드 배포 판정: SERVICES=all reason={reason} PR=#1:-"
                for role in ("collector", "analyst"):
                    self.add_target(sample, role)
                self.assertEqual(0, self.run_summary(sample)[0])
                sample["after"]["services"]["analyst"] = sample["before"]["services"]["analyst"]
                self.assertEqual(["analyst.replacement"], self.run_summary(sample)[1]["issues"])

    def test_fallback_cannot_certify_a_shared_change(self):
        sample = self.sample()
        sample["expectation"].pop("roles")
        sample["expectation"]["reason"] = "shared-path"
        for role in ("collector", "analyst"):
            self.add_target(sample, role)
        for reason in ("pr-merge-changed", "github-pr-unverified"):
            with self.subTest(reason=reason):
                sample["parent"]["decision"] = f"백엔드 배포 판정: SERVICES=all reason={reason} PR=#1:backend-api"
                status, report = self.run_summary(sample)
                self.assertEqual(1, status)
                self.assertEqual(["parent.decision"], report["issues"])

    def test_reports_child_mismatch_labels_and_preserves_timestamp_precision(self):
        sample = self.sample()
        sample["parent"]["decision"] = (
            "백엔드 배포 판정: SERVICES=api reason=merged-pr-labels PR=#1:backend-analyst"
        )
        sample["children"][0].update(parent_id="wrong-run", image="wrong-image", result="recovered")
        sample["after"]["services"]["collector"]["started_at"] = "2026-01-01T08:00:00.000000002Z"
        status, report = self.run_summary(sample)
        self.assertEqual(1, status)
        self.assertEqual(["children[0].release", "children[0].result", "parent.decision.pr",
                          "collector.unexpected_change"], report["issues"])
        self.assertNotIn("wrong-", str(report))

    def test_all_children_and_rollout_window_are_required(self):
        sample = self.sample()
        sample["children"] = []
        sample["after"]["services"]["api"]["started_at"] = "2026-01-01T09:01:00.000000001Z"
        self.assertEqual(["children.roles", "api.replacement"], self.run_summary(sample)[1]["issues"])

        incomplete = self.sample()
        incomplete["before"]["captured_at"] = "2026-01-01T08:59:00.000000001Z"
        self.assertEqual((2, {"result": "missing", "issues": ["observation_window"]}),
                         self.run_summary(incomplete))
        incomplete = self.sample()
        incomplete["expectation"]["exclusive_window_confirmed"] = False
        self.assertEqual(2, self.run_summary(incomplete)[0])

    def test_snapshot_cannot_use_one_container_for_two_roles(self):
        sample = self.sample()
        sample["after"]["services"]["analyst"]["id"] = sample["after"]["services"]["api"]["id"]
        status, report = self.run_summary(sample)
        self.assertEqual(1, status)
        self.assertIn("after.services.ids", report["issues"])

    def test_bad_files_and_incomplete_records_are_missing(self):
        with TemporaryDirectory() as temp:
            path = Path(temp) / "data.json"
            self.assertEqual(2, self.run_file(path)[0])
            for content in ("{broken", '{"parent": {}, "parent": {}}'):
                path.write_text(content, encoding="utf-8")
                self.assertEqual((2, {"result": "missing", "issues": ["summary.file"]}), self.run_file(path))

        valid = self.sample()
        for kind in ("snapshot", "time", "child", "pr"):
            with self.subTest(kind=kind):
                sample = copy.deepcopy(valid)
                if kind == "snapshot":
                    del sample["after"]["services"]["analyst"]
                elif kind == "time":
                    sample["parent"]["started_at"] = "2026-01-01T08:59:00"
                elif kind == "child":
                    del sample["children"][0]["revision"]
                else:
                    sample["parent"]["decision"] += " #1:backend-api"
                self.assertEqual(2, self.run_summary(sample)[0])


if __name__ == "__main__":
    unittest.main()
