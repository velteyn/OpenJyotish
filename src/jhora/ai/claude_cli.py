"""Claude Code CLI backend — runs ``claude -p`` as a subprocess.

Lets the AI Chat / Teacher tabs use the locally installed, already
authenticated ``claude`` command-line tool instead of an OpenAI-compatible
HTTP server. No API key is handled by the app: the CLI uses whatever login
the user set up (``claude`` → /login, or ANTHROPIC_API_KEY in its env).

The CLI is run non-interactively and sandboxed down to a plain text model:
no built-in tools, no MCP servers, no user/project settings, no session
files. The prompt goes in on stdin (chart anchors can exceed argv limits);
the answer streams back as ``stream-json`` partial-message events, so tokens
reach the GUI live exactly like the HTTP providers.

Override the binary with the ``JHORA_CLAUDE_BIN`` environment variable.
"""

import json
import os
import shutil
import subprocess
import tempfile
import threading
from typing import Callable, List, Optional, Tuple

PROVIDER = "claude-cli"

# "default" = whatever model the user's Claude Code is configured for.
# The aliases are resolved by the CLI itself to the current model of that
# family, so they never go stale.
MODELS = ("default", "sonnet", "opus", "haiku")

# Prompt budget used for compaction/truncation decisions. Claude models have
# far larger windows; this keeps anchors generous without paying for tokens
# the readings do not need.
CONTEXT_TOKENS = 100_000

DEFAULT_TIMEOUT = 300  # seconds; long readings on large models take a while


def find_binary() -> Optional[str]:
    """Path to the ``claude`` executable, or None when not installed."""
    override = os.environ.get("JHORA_CLAUDE_BIN", "").strip()
    if override:
        return override if (os.path.isfile(override)
                            or shutil.which(override)) else None
    return shutil.which("claude")


def not_installed_message() -> str:
    return (
        "\n\n---\nThe Claude Code CLI ('claude') was not found on PATH.\n\n"
        "Install it (https://claude.com/claude-code), run `claude` once to "
        "log in, then try again. Set JHORA_CLAUDE_BIN to point at a "
        "non-standard install."
    )


def messages_to_prompt(messages: List[dict]) -> Tuple[str, str]:
    """Split OpenAI-style messages into (system_prompt, stdin_prompt).

    System messages are joined into the CLI's ``--system-prompt``. A single
    user turn is passed through verbatim; a multi-turn thread is rendered as
    a labelled transcript ending with the latest user question, since
    ``claude -p`` takes one prompt per invocation.
    """
    system = "\n\n".join(m.get("content") or "" for m in messages
                         if m.get("role") == "system").strip()
    turns = [m for m in messages if m.get("role") != "system"]
    if len(turns) == 1 and turns[0].get("role") == "user":
        return system, turns[0].get("content") or ""
    lines = ["Conversation so far:\n"]
    for m in turns[:-1]:
        who = "User" if m.get("role") == "user" else "Assistant"
        lines.append(f"{who}: {m.get('content') or ''}\n")
    last = turns[-1].get("content") if turns else ""
    lines.append(f"\nReply to the user's latest message:\n\n{last or ''}")
    return system, "\n".join(lines)


def build_command(binary: str, system: str, model: str = "") -> List[str]:
    cmd = [
        binary, "-p",
        "--output-format", "stream-json",
        "--verbose",  # required by stream-json in print mode
        "--include-partial-messages",
        "--tools", "",  # plain text model: no file/shell/web tools
        "--strict-mcp-config",  # ignore the user's MCP servers
        "--setting-sources", "",  # ignore user/project settings and hooks
        "--no-session-persistence",
    ]
    if system:
        cmd += ["--system-prompt", system]
    model = (model or "").strip()
    if model and model != "default":
        cmd += ["--model", model]
    return cmd


def stream_chat(messages: List[dict], model: str = "",
                on_token: Optional[Callable[[str], None]] = None,
                timeout: int = DEFAULT_TIMEOUT) -> str:
    """Run one completion through ``claude -p`` and stream the answer.

    Mirrors the HTTP providers' contract: ``on_token`` receives visible
    answer text only, failures come back (and are emitted) as a readable
    message rather than raised, and truncation is flagged with a suffix.
    """
    def emit(text: str) -> str:
        if on_token and text:
            on_token(text)
        return text

    binary = find_binary()
    if not binary:
        return emit(not_installed_message())
    system, prompt = messages_to_prompt(messages)
    cmd = build_command(binary, system, model)
    try:
        proc = subprocess.Popen(
            cmd, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
            stderr=subprocess.PIPE, text=True, encoding="utf-8",
            errors="replace", bufsize=1,
            # Neutral cwd: never let the CLI pick up a project CLAUDE.md.
            cwd=tempfile.gettempdir(),
        )
    except OSError as e:
        return emit(f"\n\n---\nCould not start the Claude CLI: {e}")

    assert proc.stdin and proc.stdout and proc.stderr
    stdin, stdout, stderr_pipe = proc.stdin, proc.stdout, proc.stderr
    timed_out = threading.Event()

    def _kill():
        timed_out.set()
        proc.kill()

    timer = threading.Timer(timeout, _kill)
    timer.daemon = True
    timer.start()

    # stderr is drained on a thread so a chatty CLI can't block the pipe.
    err_chunks: List[str] = []
    err_thread = threading.Thread(
        target=lambda: err_chunks.append(stderr_pipe.read() or ""),
        daemon=True)
    err_thread.start()

    full: List[str] = []
    stop_reason = None
    result_error = ""
    try:
        try:
            stdin.write(prompt)
            stdin.close()
        except (BrokenPipeError, OSError):
            pass
        for line in stdout:
            line = line.strip()
            if not line:
                continue
            try:
                ev = json.loads(line)
            except json.JSONDecodeError:
                continue
            kind = ev.get("type")
            if kind == "stream_event":
                inner = ev.get("event") or {}
                itype = inner.get("type")
                if itype == "content_block_delta":
                    delta = inner.get("delta") or {}
                    if delta.get("type") == "text_delta":
                        text = delta.get("text") or ""
                        if text:
                            full.append(text)
                            emit(text)
                elif itype == "message_delta":
                    sr = (inner.get("delta") or {}).get("stop_reason")
                    if sr:
                        stop_reason = sr
            elif kind == "assistant" and not full:
                # No partial events (older CLI): take the whole message.
                for block in (ev.get("message") or {}).get("content") or []:
                    if block.get("type") == "text" and block.get("text"):
                        full.append(block["text"])
                        emit(block["text"])
            elif kind == "result":
                stop_reason = ev.get("stop_reason") or stop_reason
                if ev.get("is_error"):
                    result_error = str(ev.get("result")
                                       or ev.get("subtype") or "error")
        proc.wait()
    finally:
        timer.cancel()
        err_thread.join(timeout=2)

    text = "".join(full).strip()
    stderr = "".join(err_chunks).strip()
    if timed_out.is_set():
        msg = ("\n\n---\nThe Claude CLI timed out. Try a simpler question "
               "or a faster model (e.g. haiku).")
        emit(msg)
        return (text + msg) if text else msg
    if result_error or (proc.returncode and not text):
        detail = result_error or stderr or f"exit code {proc.returncode}"
        msg = (f"\n\n---\nThe Claude CLI could not generate a reply: "
               f"{detail[:300]}\n\nCheck that `claude` works in a terminal "
               f"and that you are logged in.")
        emit(msg)
        return (text + msg) if text else msg
    suffix = ""
    if stop_reason == "max_tokens":
        suffix = "\n\n[truncated — output budget exhausted]"
    elif stop_reason and stop_reason not in ("end_turn", "stop_sequence"):
        suffix = f"\n\n[stopped early — reason: {stop_reason}]"
    if suffix:
        emit(suffix)
        return (text + suffix) if text else suffix
    return text


def health_check(timeout: float = 15.0) -> dict:
    """Is the CLI installed and runnable? (Does not spend a model call.)"""
    binary = find_binary()
    if not binary:
        return {"ok": False, "error": "claude CLI not found on PATH — "
                                      "install Claude Code and log in"}
    try:
        out = subprocess.run([binary, "--version"], capture_output=True,
                             text=True, timeout=timeout)
    except (OSError, subprocess.TimeoutExpired) as e:
        return {"ok": False, "error": f"claude CLI failed to run: {e}"}
    if out.returncode != 0:
        return {"ok": False, "error": (out.stderr or out.stdout
                                       or "claude --version failed")[:200]}
    version = (out.stdout or "").strip()
    return {"ok": True, "models": list(MODELS), "status": "ok",
            "model": "default", "available": list(MODELS),
            "message": f"Claude CLI {version} at {binary}",
            "version": version, "context_tokens": CONTEXT_TOKENS}
