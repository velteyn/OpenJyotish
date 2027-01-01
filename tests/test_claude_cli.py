"""Tests for the Claude Code CLI provider (``claude -p`` subprocess).

A fake ``claude`` script stands in for the real binary (via
JHORA_CLAUDE_BIN), so these run offline and never spend a model call.
"""

import stat
import sys

import pytest

from jhora.ai import claude_cli
from jhora.ai.engine import PROVIDERS, AiConfig, AiEngine


def _fake_claude(tmp_path, body: str):
    """Write an executable fake `claude` that runs ``body`` (Python)."""
    script = tmp_path / "claude"
    script.write_text(f"#!{sys.executable}\n{body}\n")
    script.chmod(script.stat().st_mode | stat.S_IEXEC)
    return str(script)


_STREAM_OK = r'''
import json, sys
args = sys.argv[1:]
if args == ["--version"]:
    print("9.9.9 (Claude Code)"); sys.exit(0)
prompt = sys.stdin.read()
def ev(inner):
    print(json.dumps({"type": "stream_event", "event": inner}), flush=True)
print(json.dumps({"type": "system", "subtype": "init"}))
ev({"type": "content_block_delta", "delta": {"type": "text_delta", "text": "Sun in "}})
ev({"type": "content_block_delta", "delta": {"type": "text_delta", "text": "Leo."}})
ev({"type": "message_delta", "delta": {"stop_reason": "%STOP%"}})
print(json.dumps({"type": "result", "is_error": False, "stop_reason": "%STOP%",
                  "argv": args, "stdin": prompt}))
'''


@pytest.fixture
def fake_ok(tmp_path, monkeypatch):
    path = _fake_claude(tmp_path, _STREAM_OK.replace("%STOP%", "end_turn"))
    monkeypatch.setenv("JHORA_CLAUDE_BIN", path)
    return path


class TestPromptBuilding:
    def test_single_turn_passthrough(self):
        system, prompt = claude_cli.messages_to_prompt([
            {"role": "system", "content": "SYS"},
            {"role": "user", "content": "What is my lagna?"},
        ])
        assert system == "SYS"
        assert prompt == "What is my lagna?"

    def test_multi_turn_transcript_ends_with_latest(self):
        system, prompt = claude_cli.messages_to_prompt([
            {"role": "system", "content": "SYS"},
            {"role": "user", "content": "Q1"},
            {"role": "assistant", "content": "A1"},
            {"role": "user", "content": "Q2"},
        ])
        assert system == "SYS"
        assert "User: Q1" in prompt and "Assistant: A1" in prompt
        assert prompt.rstrip().endswith("Q2")

    def test_command_is_sandboxed(self):
        cmd = claude_cli.build_command("claude", "SYS", "sonnet")
        assert cmd[:2] == ["claude", "-p"]
        i = cmd.index("--tools")
        assert cmd[i + 1] == ""
        for flag in ("--strict-mcp-config", "--no-session-persistence",
                     "--include-partial-messages"):
            assert flag in cmd
        assert cmd[cmd.index("--model") + 1] == "sonnet"
        assert cmd[cmd.index("--system-prompt") + 1] == "SYS"

    def test_default_model_omits_flag(self):
        assert "--model" not in claude_cli.build_command("claude", "", "default")
        assert "--model" not in claude_cli.build_command("claude", "", "")


class TestStreaming:
    def test_streams_text_deltas(self, fake_ok):
        tokens = []
        out = claude_cli.stream_chat(
            [{"role": "user", "content": "hi"}], on_token=tokens.append)
        assert out == "Sun in Leo."
        assert tokens == ["Sun in ", "Leo."]

    def test_max_tokens_flags_truncation(self, tmp_path, monkeypatch):
        path = _fake_claude(tmp_path,
                            _STREAM_OK.replace("%STOP%", "max_tokens"))
        monkeypatch.setenv("JHORA_CLAUDE_BIN", path)
        out = claude_cli.stream_chat([{"role": "user", "content": "hi"}])
        assert out.startswith("Sun in Leo.")
        assert "truncated" in out

    def test_error_result_is_reported(self, tmp_path, monkeypatch):
        path = _fake_claude(tmp_path, r'''
import json, sys
sys.stdin.read()
print(json.dumps({"type": "result", "is_error": True,
                  "result": "Not logged in"}))
''')
        monkeypatch.setenv("JHORA_CLAUDE_BIN", path)
        tokens = []
        out = claude_cli.stream_chat([{"role": "user", "content": "hi"}],
                                     on_token=tokens.append)
        assert "Not logged in" in out
        assert tokens  # surfaced to the UI, not swallowed

    def test_nonzero_exit_uses_stderr(self, tmp_path, monkeypatch):
        path = _fake_claude(tmp_path, r'''
import sys
sys.stdin.read()
sys.stderr.write("boom")
sys.exit(2)
''')
        monkeypatch.setenv("JHORA_CLAUDE_BIN", path)
        out = claude_cli.stream_chat([{"role": "user", "content": "hi"}])
        assert "boom" in out

    def test_missing_binary(self, monkeypatch, tmp_path):
        monkeypatch.setenv("JHORA_CLAUDE_BIN", str(tmp_path / "nope"))
        out = claude_cli.stream_chat([{"role": "user", "content": "hi"}])
        assert "not found" in out

    def test_timeout_kills_process(self, tmp_path, monkeypatch):
        path = _fake_claude(tmp_path, "import time, sys\nsys.stdin.read()\n"
                                      "time.sleep(30)")
        monkeypatch.setenv("JHORA_CLAUDE_BIN", path)
        out = claude_cli.stream_chat([{"role": "user", "content": "hi"}],
                                     timeout=1)
        assert "timed out" in out


class TestEngineIntegration:
    def test_provider_registered_without_url(self):
        assert claude_cli.PROVIDER in PROVIDERS
        eng = AiEngine(AiConfig(provider=claude_cli.PROVIDER))
        assert eng.config.base_url == ""
        assert eng.config.model == "default"

    def test_health_check(self, fake_ok):
        eng = AiEngine(AiConfig(provider=claude_cli.PROVIDER))
        res = eng.health_check()
        assert res["ok"] is True
        assert "9.9.9" in res["message"]
        assert res["models"] == list(claude_cli.MODELS)

    def test_health_check_missing(self, monkeypatch, tmp_path):
        monkeypatch.setenv("JHORA_CLAUDE_BIN", str(tmp_path / "nope"))
        res = AiEngine(AiConfig(provider=claude_cli.PROVIDER)).health_check()
        assert res["ok"] is False

    def test_catalog_and_context(self, fake_ok):
        eng = AiEngine(AiConfig(provider=claude_cli.PROVIDER))
        ids = [m["id"] for m in eng.catalog_detail()]
        assert ids == list(claude_cli.MODELS)
        assert eng.detect_context_length() == claude_cli.CONTEXT_TOKENS
        assert eng._ensure_chat_model() is None

    def test_chat_completion_routes_to_cli(self, fake_ok, monkeypatch):
        import requests

        def _no_http(*a, **k):
            raise AssertionError("claude-cli must not make HTTP calls")
        monkeypatch.setattr(requests, "post", _no_http)
        monkeypatch.setattr(requests, "get", _no_http)
        eng = AiEngine(AiConfig(provider=claude_cli.PROVIDER, model="haiku"))
        out = eng._chat_completion([{"role": "system", "content": "S"},
                                    {"role": "user", "content": "Q"}])
        assert out == "Sun in Leo."
        assert eng.config.max_context_tokens == claude_cli.CONTEXT_TOKENS

    def test_teacher_routes_to_cli(self, fake_ok, monkeypatch):
        from jhora.ai.teacher import AiTeacher
        t = AiTeacher(provider=claude_cli.PROVIDER, base_url="",
                      model="default")
        assert t._stream([{"role": "user", "content": "Q"}]) == "Sun in Leo."


def test_embeddings_fall_back_to_auto():
    from jhora.ai.embeddings import _detect_provider
    prov, _ = _detect_provider("claude-cli", "")
    assert prov != "claude-cli"
