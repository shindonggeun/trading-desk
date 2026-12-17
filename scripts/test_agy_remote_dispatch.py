"""Antigravity Remote Agent 원격 런처(dispatch_remote_slot.py) 단위 테스트.

    python -B -X utf8 -m unittest scripts/test_agy_remote_dispatch.py
"""

import importlib.util
import io
import json
import tempfile
import unittest
from contextlib import redirect_stdout
from pathlib import Path

PATH = (
    Path(__file__).resolve().parents[1]
    / ".agents/skills/agy-cloud-supervisor/scripts/dispatch_remote_slot.py"
)
SPEC = importlib.util.spec_from_file_location("dispatch_remote_slot", PATH)
dispatcher = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(dispatcher)


class ParseLogTest(unittest.TestCase):
    def test_parses_successful_remote_vm_boot_log(self):
        log = (
            'I1216 17:41:00 server_cloud.go:580] Using cloud project "shindonggeun/trading-desk" '
            '(id=b17a38aa-e02f-437c-985c-0fc61ca42bb7)\n'
            'I1216 17:41:01 server.go:1502] Created conversation 9f557650-506b-42d4-8f09-8e41042389a1 '
            '(backend=BACKEND_TYPE_REMOTE_AICODE)\n'
            'I1216 17:41:01 server.go:2186] Sending user message to conversation '
            '9f557650-506b-42d4-8f09-8e41042389a1 (items=1, media=0, tags=0)\n'
            'I1216 17:41:12 cloudproxy: starting on ACE uVM dbx6c16f6d2a5888\n'
        )
        state = dispatcher.parse_log(log)
        self.assertEqual(state["projectName"], "shindonggeun/trading-desk")
        self.assertEqual(state["projectId"], "b17a38aa-e02f-437c-985c-0fc61ca42bb7")
        self.assertEqual(state["conversationId"], "9f557650-506b-42d4-8f09-8e41042389a1")
        self.assertTrue(state["messageSent"])
        self.assertEqual(state["vmId"], "dbx6c16f6d2a5888")
        self.assertIsNone(state["sendError"])
        self.assertFalse(state["envLimitReached"])

    def test_detects_running_environment_limit_error(self):
        log = (
            'I1216 17:42:51 server_cloud.go:580] Using cloud project "shindonggeun/trading-desk" '
            '(id=b17a38aa-e02f-437c-985c-0fc61ca42bb7)\n'
            'I1216 17:42:51 server.go:1502] Created conversation 5252d105-de62-4263-8724-e6bbbde99e9d '
            '(backend=BACKEND_TYPE_REMOTE_AICODE)\n'
            'I1216 17:42:51 server.go:2186] Sending user message to conversation '
            '5252d105-de62-4263-8724-e6bbbde99e9d (items=1, media=0, tags=0)\n'
            'E1216 17:42:52 input_loop.go:1762] SendUserMessage failed: resource_exhausted: '
            'Reached the limit of 5 running environments; wait for one to stop or delete a conversation.\n'
        )
        state = dispatcher.parse_log(log)
        self.assertFalse(state["messageSent"])
        self.assertTrue(state["envLimitReached"])
        code, message = dispatcher.classify_error(state, timeout=90)
        self.assertEqual(code, "env_limit")
        self.assertIn("5 running environments", message)

    def test_resume_conversation_id_is_preserved_when_log_omits_created_line(self):
        conv_id = "9f557650-506b-42d4-8f09-8e41042389a1"
        state = dispatcher.parse_log("cloudproxy: starting on ACE uVM dbx123\n", resume_conversation_id=conv_id)
        self.assertEqual(state["conversationId"], conv_id)
        self.assertEqual(state["vmId"], "dbx123")


class CommandAndCliTest(unittest.TestCase):
    def test_build_command_supports_new_and_resume_modes(self):
        log_path = Path("slot.log")
        new_cmd = dispatcher.build_command(
            "gemini-4-neon-xhigh", log_path, "hello", project="shindonggeun/trading-desk"
        )
        self.assertEqual(
            new_cmd,
            [
                "agy", "--remote-agent", "--model", "gemini-4-neon-xhigh",
                "--log-file", "slot.log", "--project", "shindonggeun/trading-desk", "-i", "hello",
            ],
        )
        resume_cmd = dispatcher.build_command(
            "gemini-4-neon-xhigh", log_path, "fix ci", project="proj-id", resume="conv-id"
        )
        self.assertIn("-r", resume_cmd)
        self.assertEqual(resume_cmd[resume_cmd.index("-r") + 1], "conv-id")

    def test_missing_and_empty_message_files_return_structured_json(self):
        with tempfile.TemporaryDirectory() as tmp:
            missing = Path(tmp) / "missing.txt"
            out = io.StringIO()
            with redirect_stdout(out):
                code = dispatcher.main(["--message-file", str(missing)])
            self.assertEqual(code, 1)
            self.assertEqual(json.loads(out.getvalue())["errorCode"], "missing_message")

            empty = Path(tmp) / "empty.txt"
            empty.write_text("   \n", encoding="utf-8")
            out = io.StringIO()
            with redirect_stdout(out):
                code = dispatcher.main(["--message-file", str(empty)])
            self.assertEqual(code, 1)
            self.assertEqual(json.loads(out.getvalue())["errorCode"], "empty_message")


if __name__ == "__main__":
    unittest.main()
