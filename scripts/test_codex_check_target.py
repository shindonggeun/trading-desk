import io
import json
import os
import unittest
from contextlib import closing, redirect_stdout
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import Mock, patch
from uuid import uuid4

import codex_live as live
import codex_team as team


class CheckTargetTests(unittest.TestCase):
    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.path = Path(temp.name) / "team.sqlite"
        self.owner, self.ide, self.cli = [str(uuid4()) for _ in range(3)]
        self.cwd = temp.name
        with closing(team.Team(self.path)) as store:
            store.join("supervisor", self.owner, self.cwd)
            store.join("S1", self.ide, self.cwd)
        self.client = live.Client.__new__(live.Client)
        self.client.call = Mock(side_effect=self.rpc)
        self.client.close = Mock()
        self.loaded = [self.cli, self.ide]
        self.row = {"id": self.ide, "name": "Same name", "source": "vscode", "cwd": self.cwd,
                    "status": {"type": "idle"}}

    def rpc(self, method, params):
        if method == "thread/loaded/list":
            return {"data": self.loaded}
        if method == "thread/read":
            self.assertEqual({"threadId": self.ide, "includeTurns": False}, params)
            return {"thread": self.row}
        self.fail(f"Unexpected RPC: {method}")

    def check(self, thread=None, role="S1", caller=None):
        out = io.StringIO()
        argv = ["codex_team.py", "check-target", role, "--thread", thread or self.ide]
        with (
            patch.object(team, "state_path", return_value=self.path),
            patch.object(team, "codex", return_value="mock.exe") as executable,
            patch.object(live, "Client", return_value=self.client),
            patch.object(live, "same_repo"),
            patch.dict(os.environ, {"CODEX_THREAD_ID": caller or self.owner}),
            patch.object(team.sys, "argv", argv),
            redirect_stdout(out),
        ):
            status = team.main()
        return status, json.loads(out.getvalue()), executable.call_count

    def test_checks_only_bound_identity_at_the_same_working_path(self):
        original = self.path.read_bytes()
        self.row.update(approvalPolicy="never", sandboxPolicy={"type": "dangerFullAccess"})
        status, report, opened = self.check()
        self.assertEqual((0, 1), (status, opened))
        self.assertEqual(("match", self.ide, "vscode"), (report["result"], report["boundThreadId"],
                                                        report["target"]["source"]))
        self.assertEqual("확인 불가", report["target"]["effectivePolicy"])
        self.assertNotIn("approvalPolicy", report["target"])
        self.assertNotIn("sandboxPolicy", report["target"])
        self.assertEqual(["thread/loaded/list", "thread/read"], [c.args[0] for c in self.client.call.call_args_list])
        self.assertEqual(original, self.path.read_bytes())

    def test_different_uuid_is_reported_before_any_server_connection(self):
        status, report, opened = self.check(self.cli)
        self.assertEqual((2, "mismatch", self.ide, self.cli, 0),
                         (status, report["result"], report["boundThreadId"], report["confirmedThreadId"], opened))
        self.client.call.assert_not_called()

    def test_disconnected_and_same_uuid_reconnected(self):
        self.loaded = [self.cli]
        status, report, _ = self.check()
        self.assertEqual((2, "not_loaded"), (status, report["result"]))
        self.client.call.assert_called_once_with("thread/loaded/list", {})
        self.loaded.append(self.ide)
        self.row.pop("source")
        self.row.pop("status")
        status, report, _ = self.check()
        self.assertEqual((0, "match"), (status, report["result"]))
        self.assertIsNone(report["target"]["source"])
        self.assertIsNone(report["target"]["status"])
        self.assertEqual("확인 불가", report["effectivePolicy"])

    def test_unloaded_response_wrong_uuid_and_unsupported_method_are_distinct(self):
        self.row["status"]["type"] = "notLoaded"
        self.assertEqual("not_loaded", self.check()[1]["result"])
        self.row["id"] = self.cli
        code, report, _ = self.check()
        self.assertEqual((1, "unverified"), (code, report["result"]))
        self.assertIn("수신 ID", report["reason"])
        self.client.call.side_effect = live.LiveError("공용 서버가 thread/read 메서드를 지원하지 않습니다")
        self.assertIn("지원하지", self.check()[1]["reason"])

    def test_concurrent_rebinding_never_reports_old_window_as_current(self):
        def rebind(method, params):
            if method == "thread/read":
                with closing(team.Team(self.path)) as writer:
                    writer.join("S1", self.cli, self.cwd, takeover=True)
            return self.rpc(method, params)

        self.client.call.side_effect = rebind
        code, report, _ = self.check()
        self.assertEqual((2, "mismatch", self.cli), (code, report["result"], report["boundThreadId"]))
        self.assertNotIn("target", report)

    def test_unowned_role_and_missing_state_never_start_server_or_create_db(self):
        self.assertEqual((1, 0), self.check(caller=self.cli)[::2])
        self.assertEqual((1, 0), self.check(role="supervisor")[::2])
        self.path = self.path.parent / "missing" / "team.sqlite"
        code, report, opened = self.check()
        self.assertEqual((1, "unverified", 0), (code, report["result"], opened))
        self.assertFalse(self.path.parent.exists())


if __name__ == "__main__":
    unittest.main()
