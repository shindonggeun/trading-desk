#!/usr/bin/env python3
"""Dispatch a prompt to an Antigravity Remote Agent (Google Cloud ACE uVM) without opening a terminal window.

`agy --remote-agent` does not currently support `--print` (-p), so this launcher runs
`agy --remote-agent --model <id> --log-file <log> [--project <name|id>] [-r <conv-id>] -i <prompt>`
headlessly (`CREATE_NO_WINDOW` on Windows), monitors the CLI log until the remote conversation is
created (or resumed), the user message is sent, and the cloud microVM (`ACE uVM`) boots, then
detaches cleanly and prints structured JSON metadata.
"""

import argparse
import json
import os
import re
import subprocess
import sys
import tempfile
import time
from pathlib import Path

RE_PROJECT = re.compile(r'Using cloud project "([^"]+)" \(id=([0-9a-f-]+)\)')
RE_CREATED_PROJECT = re.compile(r'Created cloud project "([^"]+)" \(id=([0-9a-f-]+)\)')
RE_CONVERSATION = re.compile(r'Created conversation ([0-9a-f-]+) \(backend=BACKEND_TYPE_REMOTE_AICODE\)')
RE_SENT = re.compile(r'Sending user message to conversation ([0-9a-f-]+)')
RE_VM = re.compile(r'cloudproxy: starting on ACE uVM (\S+)')
RE_AUTH_ERROR = re.compile(r'error getting token source: You are not logged into Antigravity')
RE_CLOUD_DISABLED = re.compile(
    r'Starting a conversation for the message failed:.*?(cloud conversations are not enabled[^\r\n]*)'
)
RE_SEND_FAILED = re.compile(r'SendUserMessage failed:\s*([^\r\n]+)')
RE_EXPERIMENTS_OK = re.compile(r'Experiments refreshed after login')


def parse_log(text: str, resume_conversation_id: str = "") -> dict:
    project_match = RE_PROJECT.search(text) or RE_CREATED_PROJECT.search(text)
    conv_match = RE_CONVERSATION.search(text)
    sent_match = RE_SENT.search(text)
    vm_match = RE_VM.search(text)
    cloud_disabled_match = RE_CLOUD_DISABLED.search(text)
    send_failed_match = RE_SEND_FAILED.search(text)

    conversation_id = (
        conv_match.group(1)
        if conv_match
        else (sent_match.group(1) if sent_match else (resume_conversation_id or None))
    )
    send_error = send_failed_match.group(1).strip() if send_failed_match else None
    env_limit = bool(send_error and "resource_exhausted" in send_error.lower())
    return {
        "projectName": project_match.group(1) if project_match else None,
        "projectId": project_match.group(2) if project_match else None,
        "conversationId": conversation_id,
        "messageSent": bool(sent_match) and not send_error,
        "vmId": vm_match.group(1) if vm_match else None,
        "experimentsRefreshed": bool(RE_EXPERIMENTS_OK.search(text)),
        "cloudDisabledError": cloud_disabled_match.group(1).strip() if cloud_disabled_match else None,
        "sendError": send_error,
        "envLimitReached": env_limit,
        "authError": bool(RE_AUTH_ERROR.search(text)),
    }


def build_command(
    model: str,
    log_path: Path,
    prompt: str,
    project: str = "",
    resume: str = "",
) -> list[str]:
    cmd = ["agy", "--remote-agent", "--model", model, "--log-file", str(log_path)]
    if project:
        cmd.extend(["--project", project])
    if resume:
        cmd.extend(["-r", resume])
    cmd.extend(["-i", prompt])
    return cmd


def classify_error(state: dict, timeout: int) -> tuple[str, str]:
    if state.get("envLimitReached"):
        return "env_limit", state["sendError"]
    if state.get("sendError"):
        return "send_failed", state["sendError"]
    if state.get("cloudDisabledError") and not state.get("experimentsRefreshed"):
        return (
            "experiments_pending",
            "Experiments did not finish refreshing before initial prompt; retry once or pass explicit --project <id>.",
        )
    if state.get("cloudDisabledError"):
        return "cloud_disabled", state["cloudDisabledError"]
    if state.get("authError") and not state.get("projectId"):
        return "auth_required", "Antigravity login not available; run `agy login` first."
    return "timeout", f"Timed out ({timeout}s) waiting for remote cloud conversation/uVM startup. Check logFile."


def terminate_process(proc: subprocess.Popen) -> None:
    if proc.poll() is not None:
        return
    try:
        proc.terminate()
        proc.wait(timeout=5)
    except (OSError, subprocess.TimeoutExpired):
        try:
            proc.kill()
            proc.wait(timeout=3)
        except (OSError, subprocess.TimeoutExpired):
            pass


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Dispatch a prompt to an Antigravity Remote Agent (Google Cloud ACE uVM)."
    )
    parser.add_argument("--message-file", type=Path, required=True, help="UTF-8 file containing the assignment prompt.")
    parser.add_argument("--model", default="gemini-4-neon-xhigh", help="Antigravity model ID.")
    parser.add_argument("--project", default="", help="Remote project name or UUID (omit for default remote project).")
    parser.add_argument("--resume", default="", help="Existing remote conversation UUID for follow-up instructions.")
    parser.add_argument("--log-file", type=Path, default=None, help="Path for CLI log file (defaults to a temp file).")
    parser.add_argument("--timeout", type=int, default=60, help="Max seconds to wait for remote VM startup (default: 60).")
    parser.add_argument(
        "--no-wait-vm",
        action="store_true",
        help="Return as soon as the message is sent without waiting for ACE uVM boot.",
    )
    parser.add_argument("--cwd", type=Path, default=Path.cwd(), help="Working directory for launching agy CLI.")
    args = parser.parse_args(argv)

    if not args.message_file.is_file():
        print(json.dumps({"ok": False, "errorCode": "missing_message", "error": f"Message file not found: {args.message_file}"}, ensure_ascii=False))
        return 1

    prompt = args.message_file.read_text(encoding="utf-8").strip()
    if not prompt:
        print(json.dumps({"ok": False, "errorCode": "empty_message", "error": "Message file is empty."}, ensure_ascii=False))
        return 1

    if args.log_file is not None:
        log_path = args.log_file.resolve()
        log_path.parent.mkdir(parents=True, exist_ok=True)
        log_path.unlink(missing_ok=True)
    else:
        fd, tmp_name = tempfile.mkstemp(prefix="agy-remote-slot-", suffix=".log")
        os.close(fd)
        log_path = Path(tmp_name)

    cmd = build_command(args.model, log_path, prompt, project=args.project, resume=args.resume)
    creationflags = subprocess.CREATE_NO_WINDOW if sys.platform == "win32" else 0
    proc = subprocess.Popen(
        cmd,
        cwd=str(args.cwd),
        stdin=subprocess.DEVNULL,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        creationflags=creationflags,
    )

    deadline = time.monotonic() + args.timeout
    try:
        while time.monotonic() < deadline:
            text = log_path.read_text(encoding="utf-8", errors="replace") if log_path.exists() else ""
            state = parse_log(text, resume_conversation_id=args.resume)
            if state.get("sendError"):
                break
            ready = bool(
                state.get("conversationId")
                and state.get("messageSent")
                and (args.no_wait_vm or state.get("vmId"))
            )
            if ready:
                time.sleep(2)
                break
            if proc.poll() is not None:
                break
            time.sleep(0.5)
    finally:
        terminate_process(proc)

    final_text = log_path.read_text(encoding="utf-8", errors="replace") if log_path.exists() else ""
    state = parse_log(final_text, resume_conversation_id=args.resume)
    ok = bool(
        state.get("conversationId")
        and state.get("messageSent")
        and not state.get("sendError")
        and (args.no_wait_vm or state.get("vmId"))
    )

    resume_parts = ["agy", "--remote-agent"]
    project_ref = state.get("projectId") or args.project
    if project_ref:
        resume_parts.extend(["--project", project_ref])
    if state.get("conversationId"):
        resume_parts.extend(["-r", state["conversationId"]])

    result = {
        "ok": ok,
        "projectName": state.get("projectName"),
        "projectId": state.get("projectId") or (args.project if re.fullmatch(r"[0-9a-f-]{36}", args.project) else None),
        "conversationId": state.get("conversationId"),
        "vmId": state.get("vmId"),
        "model": args.model,
        "messageSent": state.get("messageSent", False),
        "resumeCommand": " ".join(resume_parts) if state.get("conversationId") else None,
        "logFile": str(log_path),
    }
    if not ok:
        error_code, error_message = classify_error(state, args.timeout)
        result["errorCode"] = error_code
        result["error"] = error_message

    print(json.dumps(result, ensure_ascii=False, indent=2))
    return 0 if ok else 1


if __name__ == "__main__":
    raise SystemExit(main())
