"""Run open-slot.ps1 on Windows against a fake claude; no cloud session is created."""

import json
import os
import subprocess
import tempfile
import unittest
from pathlib import Path

SCRIPT = Path(__file__).resolve().parents[1] / ".claude/skills/cloud-supervisor/scripts/open-slot.ps1"
SESSION_ID = "session_01FakeFakeFakeFakeFake"
LINK = f"https://claude.ai/code/{SESSION_ID}"
FAKE_CLAUDE = """@echo off
echo %*>>"%FAKE_CLAUDE_LOG%"
echo %FAKE_CLAUDE_OUTPUT%
exit /b %FAKE_CLAUDE_EXIT%
"""


class ScriptTextTest(unittest.TestCase):
    def test_ascii_and_fixed_options(self):
        text = SCRIPT.read_bytes().decode("ascii")
        self.assertIn(
            "--ref develop --model claude-opus-5-6 --effort high --permission-mode acceptEdits", text
        )


@unittest.skipUnless(os.name == "nt", "Windows 숨긴 콘솔 검증")
class OpenSlotTest(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.dir = Path(folder.name)
        (self.dir / "claude.cmd").write_text(FAKE_CLAUDE, encoding="ascii")
        self.log = self.dir / "calls.log"
        self.result = self.dir / "result.json"

    def run_slot(self, *extra, message="wait for the assignment", output="ready", code=0, inherit=False, stdout=subprocess.PIPE):
        env = os.environ | {
            "PATH": f"{self.dir}{os.pathsep}{os.environ['PATH']}",
            "FAKE_CLAUDE_LOG": str(self.log),
            "FAKE_CLAUDE_OUTPUT": output,
            "FAKE_CLAUDE_EXIT": str(code),
        }
        args = ["-Name", "TD S1", "-Message", message, *extra]
        command = ["powershell", "-NoProfile", "-ExecutionPolicy", "Bypass"]
        if inherit:
            # Like the supervisor's tool: an outer shell owns the pipe and does not redirect the call.
            quoted = " ".join(a if a.startswith("-") else f"'{a}'" for a in args)
            command += [
                "-Command",
                f"powershell -NoProfile -ExecutionPolicy Bypass -File '{SCRIPT}' {quoted}; exit $LASTEXITCODE",
            ]
        else:
            command += ["-File", str(SCRIPT), *args]
        return subprocess.run(
            command, env=env, stdin=subprocess.DEVNULL, stdout=stdout, stderr=subprocess.STDOUT,
            text=True, errors="replace", timeout=120,
        )

    def saved(self):
        return json.loads(self.result.read_text(encoding="utf-8"))

    def test_dry_run_output_reaches_a_caller_that_does_not_redirect(self):
        done = self.run_slot("-DryRun", output="2.1.355 (Claude Code)", inherit=True)
        self.assertEqual(done.returncode, 0, done.stdout)
        self.assertIn("2.1.355 (Claude Code)", done.stdout)
        self.assertIn("EXIT=0", done.stdout)
        self.assertEqual(self.log.read_text().split(), ["--version"])

    def test_dry_run_output_reaches_a_pipe(self):
        done = self.run_slot("-DryRun", output="2.1.355 (Claude Code)")
        self.assertEqual(done.returncode, 0, done.stdout)
        self.assertIn("2.1.355 (Claude Code)", done.stdout)

    def test_session_id_is_the_same_on_stdout_and_in_the_result_file(self):
        done = self.run_slot("-ResultFile", str(self.result), output=LINK, inherit=True)
        self.assertEqual(done.returncode, 0, done.stdout)
        self.assertEqual(done.stdout.split()[-1], f"SESSION_ID={SESSION_ID}")
        self.assertEqual(
            self.saved(),
            {"name": "TD S1", "status": "CREATED", "sessionId": SESSION_ID, "exitCode": 0},
        )
        call = self.log.read_text()
        for option in (
            "--cloud", "--ref develop", "--model claude-opus-5-6", "--effort high",
            "--permission-mode acceptEdits",
        ):
            self.assertIn(option, call)

    def test_session_id_reaches_a_redirected_file(self):
        target = self.dir / "stdout.txt"
        with target.open("wb") as stream:
            done = self.run_slot(output=LINK, stdout=stream)
        self.assertEqual(done.returncode, 0)
        self.assertIn(f"SESSION_ID={SESSION_ID}", target.read_text(errors="replace"))

    def test_created_without_an_id_differs_from_not_created(self):
        for code, status, rc in ((0, "CREATED_NO_ID", 2), (1, "NOT_CREATED", 1)):
            with self.subTest(status=status):
                done = self.run_slot(
                    "-ResultFile", str(self.result), output="session_unauthorized", code=code
                )
                self.assertEqual(done.returncode, rc, done.stdout)
                self.assertIn(f"STATUS={status}", done.stdout)
                self.assertNotIn("\nSESSION_ID=", done.stdout)
                self.assertEqual(
                    self.saved(),
                    {"name": "TD S1", "status": status, "sessionId": None, "exitCode": code},
                )

    def test_rejected_message_replaces_the_previous_result(self):
        self.result.write_text(json.dumps({"status": "CREATED", "sessionId": SESSION_ID}))
        done = self.run_slot("-ResultFile", str(self.result), message="don't", output=LINK)
        self.assertNotEqual(done.returncode, 0)
        self.assertEqual((self.saved()["status"], self.saved()["sessionId"]), ("NOT_CREATED", None))
        self.assertFalse(self.log.exists())

    def test_unwritable_result_file_stops_before_a_session_is_opened(self):
        done = self.run_slot("-ResultFile", str(self.dir / "missing" / "result.json"), output=LINK)
        self.assertNotEqual(done.returncode, 0)
        self.assertFalse(self.log.exists())


if __name__ == "__main__":
    unittest.main()
