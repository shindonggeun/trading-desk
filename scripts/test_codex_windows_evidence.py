import copy
import json
import subprocess
import sys
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory

import check_codex_windows_evidence as evidence

HERE = Path(__file__).resolve().parent
SAMPLE = HERE / "tests" / "fixtures" / "codex-windows-evidence.json"


class WindowsEvidenceTests(unittest.TestCase):
    def setUp(self):
        self.sample = json.loads(SAMPLE.read_text(encoding="utf-8"))

    def run_cli(self, path):
        child = subprocess.run(
            [sys.executable, "-B", "-X", "utf8", str(HERE / "check_codex_windows_evidence.py"), str(path)],
            capture_output=True, encoding="utf-8", timeout=20, check=False,
        )
        self.assertEqual("", child.stderr)
        return child.returncode, json.loads(child.stdout)

    def test_independent_cli_reports_a_synthetic_match(self):
        self.assertEqual((0, {"result": "match", "kind": "synthetic", "issues": []}), self.run_cli(SAMPLE))

    def test_cli_works_with_database_and_live_process_access_disabled(self):
        probe = """
from runpy import run_path
from unittest.mock import patch
import sys

script, sample = sys.argv[1:]
sys.argv = [script, sample]
with (
    patch("sqlite3.connect", side_effect=AssertionError("unexpected DB access")),
    patch("subprocess.Popen", side_effect=AssertionError("unexpected process")),
    patch("socket.create_connection", side_effect=AssertionError("unexpected connection")),
):
    run_path(script, run_name="__main__")
"""
        child = subprocess.run(
            [sys.executable, "-B", "-X", "utf8", "-c", probe,
             str(HERE / "check_codex_windows_evidence.py"), str(SAMPLE)],
            capture_output=True, encoding="utf-8", timeout=20, check=False,
        )
        self.assertEqual((0, ""), (child.returncode, child.stderr))
        self.assertEqual("match", json.loads(child.stdout)["result"])

    def test_valid_observed_summary_retains_its_evidence_kind(self):
        self.sample["kind"] = "observed"
        self.assertEqual({"result": "match", "kind": "observed", "issues": []}, evidence.check_summary(self.sample))

    def test_supervisor_injection_and_changed_ack_are_mismatches(self):
        self.sample["supervisor"].update(report_items_in_turn=1, new_report_turns=1)
        self.sample["reports"][0].update(reopened_id="different", reopened_state="received")
        self.assertEqual(
            {"result": "mismatch", "kind": "synthetic",
             "issues": ["supervisor.report_items_in_turn", "supervisor.new_report_turns",
                        "reports[0].reopened_id", "reports[0].reopened_state"]},
            evidence.check_summary(self.sample),
        )

    def test_worker_acceptance_requires_display_mapping_and_ack(self):
        self.sample["workers"][0].update(displayed_id="other-report", ack_state="pending")
        self.sample["workers"][1].update(target_thread_id="wrong-target", prior_turn_id="different-turn")
        self.assertEqual(
            ["workers[0].displayed_id", "workers[0].ack_state",
             "workers[1].target_thread_id", "workers[1].prior_turn_id"],
            evidence.check_summary(self.sample)["issues"],
        )

    def test_conflicting_threads_reports_and_ack_order_fail(self):
        self.sample["workers"][0].update(thread_id="supervisor", target_thread_id="supervisor")
        self.sample["workers"][1]["message_id"] = self.sample["reports"][0]["message_id"]
        self.sample["reports"][1]["ack_sequence"] = ["started", "completed"]
        self.assertTrue({"workers[0].thread_id", "reports.senders", "reports[1].ack_sequence",
                         "summary.duplicate_message_id"} <= set(evidence.check_summary(self.sample)["issues"]))

    def test_incomplete_capture_is_unverified(self):
        cases = (
            ("reports[0].active_turn", lambda sample: sample["reports"][0].update(
                sent_at=sample["supervisor"]["finished_at"])),
            ("reports[1].active_turn", lambda sample: sample["reports"][1].update(active_turn_id_at_send="other")),
            ("reports.plain_and_legacy_live", lambda sample: sample["reports"][1].update(legacy_live=False)),
            ("summary.isolated_state_confirmed", lambda sample: sample.update(isolated_state_confirmed=False)),
            ("supervisor.observation_window", lambda sample: sample["supervisor"].update(
                observed_until=sample["supervisor"]["finished_at"])),
            ("workers.idle_and_active", lambda sample: sample["workers"][1].update(before_status="idle")),
            ("summary.cli_and_ide", lambda sample: sample["workers"][0].update(source="vscode")),
        )
        for code, mutate in cases:
            with self.subTest(code=code):
                sample = copy.deepcopy(self.sample)
                mutate(sample)
                with self.assertRaises(evidence.Unverified) as error:
                    evidence.check_summary(sample)
                self.assertEqual(code, str(error.exception))

    def test_exit_codes_and_output_do_not_echo_supplied_values(self):
        with TemporaryDirectory() as tmp:
            path = Path(tmp) / "summary.json"
            self.assertEqual((2, {"result": "unverified", "issues": ["summary.file"]}), self.run_cli(path))
            for content in (b'{"private": "marker", "private": "marker"}', b'x' * (evidence.MAX_SUMMARY_BYTES + 1)):
                path.write_bytes(content)
                self.assertEqual((2, {"result": "unverified", "issues": ["summary.file"]}), self.run_cli(path))
            self.sample["reports"][1]["transport"] = "private-marker"
            path.write_text(json.dumps(self.sample), encoding="utf-8-sig")
            self.assertEqual((1, {"result": "mismatch", "kind": "synthetic", "issues": ["reports[1].transport"]}),
                             self.run_cli(path))
            del self.sample["reports"][1]["transport"]
            path.write_text(json.dumps(self.sample), encoding="utf-8")
            self.assertEqual((2, {"result": "unverified", "issues": ["reports[1].transport"]}), self.run_cli(path))


if __name__ == "__main__":
    unittest.main()
