"""Tests for JARVIS assistant loop, Antigravity CLI backend, and local LLM fallback."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from jarvis.assistant import JarvisAssistant
from jarvis.config import JarvisConfig, load_config
from jarvis.gmail_client import GmailClient
from jarvis.llm import (
    AntigravityCLIClient,
    LLMResponse,
    LLMUnavailableError,
    LocalLLMClient,
    ToolCall,
    _parse_agy_json,
)
from jarvis.voice import sanitize_for_speech


class FakeLLM(LocalLLMClient):
    """Deterministic local LLM double for testing tool-calling loops."""

    def __init__(self, responses: list[LLMResponse]) -> None:
        super().__init__()
        self._responses = list(responses)
        self.recorded_messages: list[list[dict[str, Any]]] = []

    def chat(
        self,
        messages: list[dict[str, Any]],
        tools: list[dict[str, Any]] | None = None,
        image_path: Path | None = None,
    ) -> LLMResponse:
        self.recorded_messages.append(messages)
        return self._responses.pop(0)


class OfflineLLM(LocalLLMClient):
    def chat(
        self,
        messages: list[dict[str, Any]],
        tools: list[dict[str, Any]] | None = None,
        image_path: Path | None = None,
    ) -> LLMResponse:
        raise LLMUnavailableError("offline")


class FakeAgy(AntigravityCLIClient):
    """Deterministic Antigravity CLI double for testing tool-calling & session continuity."""

    def __init__(self, responses: list[LLMResponse], gmail_plugin: bool = False) -> None:
        super().__init__()
        self._responses = list(responses)
        self._gmail_plugin = gmail_plugin
        self.calls: list[tuple[str, str | None, bool]] = []

    def auth_status(self) -> tuple[bool, str]:
        return True, "Signed in as test@example.com (Google OAuth)."

    def has_gmail_plugin(self) -> bool:
        return self._gmail_plugin

    def chat_turn(
        self,
        prompt: str,
        conversation_id: str | None = None,
        allow_gmail_cli: bool = False,
        allow_screen_view: bool = True,
    ) -> LLMResponse:
        self.calls.append((prompt, conversation_id, allow_gmail_cli))
        return self._responses.pop(0)


class FakeGmail(GmailClient):
    def __init__(
        self,
        tmp_path: Path,
        connected: bool = True,
        emails: list[dict[str, Any]] | None = None,
    ) -> None:
        super().__init__(tmp_path / "credentials.json", tmp_path / "token.json")
        self._connected = connected
        self._emails = emails or []

    def is_connected(self) -> bool:
        return self._connected

    def list_latest_emails(
        self,
        max_results: int = 5,
        unread_only: bool = False,
        query: str = "",
    ) -> list[dict[str, Any]]:
        return self._emails[:max_results]


def test_config_roundtrip(tmp_path: Path) -> None:
    cfg = load_config(tmp_path)
    assert cfg.llm_provider == "auto"
    assert cfg.voice_name == "Daniel"
    assert (tmp_path / "config.json").exists()


def test_sanitize_for_speech() -> None:
    raw = "**Welcome**, sir! Check `main.py` at https://example.com or [here](https://foo.bar)."
    cleaned = sanitize_for_speech(raw)
    assert "*" not in cleaned
    assert "`" not in cleaned
    assert "https://" not in cleaned
    assert "here" in cleaned


def test_parse_agy_json_extracts_final_envelope() -> None:
    stdout = 'some diagnostic line\n{"conversation_id":"abc","status":"SUCCESS","structured_output":{"action":"reply","text":"All systems nominal, sir."}}\n'
    parsed = _parse_agy_json(stdout)
    assert parsed is not None
    assert parsed["conversation_id"] == "abc"
    assert parsed["structured_output"]["text"] == "All systems nominal, sir."


def test_antigravity_tool_calling_and_conversation_resume(tmp_path: Path) -> None:
    cfg = JarvisConfig(config_dir=str(tmp_path), llm_provider="antigravity")
    gmail = FakeGmail(
        tmp_path,
        emails=[
            {
                "id": "123",
                "from": "Pepper Potts <pepper@stark.com>",
                "subject": "Board meeting",
                "date": "Mon",
                "unread": True,
                "snippet": "Moved to 3 PM.",
            }
        ],
    )
    agy = FakeAgy(
        [
            LLMResponse(
                tool_calls=[
                    ToolCall(
                        id="agy_tool_0",
                        name="get_latest_emails",
                        arguments={"max_results": 3},
                    )
                ],
                conversation_id="conv-1",
            ),
            LLMResponse(
                content="Pepper Potts sent a note regarding the board meeting at 3 PM.",
                conversation_id="conv-1",
            ),
            LLMResponse(
                content="Yes sir, it is at 3 PM.",
                conversation_id="conv-1",
            ),
        ]
    )
    assistant = JarvisAssistant(cfg, agy=agy, gmail=gmail)
    reply1 = assistant.ask("What are my latest emails?")
    assert "Pepper Potts" in reply1
    assert agy.calls[0][1] is None
    assert agy.calls[1][1] == "conv-1"
    assert "Board meeting" in agy.calls[1][0]

    reply2 = assistant.ask("What time was it?")
    assert "3 PM" in reply2
    assert agy.calls[2][1] == "conv-1"

    assistant.reset_history()
    assert assistant._agy_conversation_id is None


def test_antigravity_uses_gmail_plugin_when_oauth_absent(tmp_path: Path) -> None:
    cfg = JarvisConfig(config_dir=str(tmp_path), llm_provider="antigravity")
    gmail = FakeGmail(tmp_path, connected=False)
    agy = FakeAgy(
        [
            LLMResponse(
                content="Your inbox has one alert from Google, sir.",
                conversation_id="conv-gmail",
            )
        ],
        gmail_plugin=True,
    )
    assistant = JarvisAssistant(cfg, agy=agy, gmail=gmail)
    reply = assistant.ask("What are my latest emails?")
    assert "Google" in reply
    assert agy.calls[0][2] is True


def test_local_llm_tool_calling_loop(tmp_path: Path) -> None:
    cfg = JarvisConfig(config_dir=str(tmp_path), llm_provider="ollama")
    gmail = FakeGmail(
        tmp_path,
        emails=[
            {
                "id": "123",
                "from": "Pepper Potts <pepper@stark.com>",
                "subject": "Board meeting",
                "date": "Mon",
                "unread": True,
                "snippet": "Moved to 3 PM.",
            }
        ],
    )
    llm = FakeLLM(
        [
            LLMResponse(
                tool_calls=[
                    ToolCall(
                        id="call_1",
                        name="get_latest_emails",
                        arguments={"max_results": 3},
                    )
                ]
            ),
            LLMResponse(
                content="You have one recent email from Pepper Potts regarding the board meeting."
            ),
        ]
    )
    assistant = JarvisAssistant(cfg, llm=llm, gmail=gmail)
    reply = assistant.ask("What are my latest emails?")

    assert "Pepper Potts" in reply
    assert len(llm.recorded_messages) == 2
    second_call = llm.recorded_messages[1]
    tool_msgs = [m for m in second_call if m["role"] == "tool"]
    assert len(tool_msgs) == 1
    payload = json.loads(tool_msgs[0]["content"])
    assert payload[0]["subject"] == "Board meeting"


def test_offline_llm_gives_clear_jarvis_message(tmp_path: Path) -> None:
    cfg = JarvisConfig(config_dir=str(tmp_path), llm_provider="ollama")
    assistant = JarvisAssistant(cfg, llm=OfflineLLM(), gmail=FakeGmail(tmp_path, connected=False))
    reply = assistant.ask("Hello")
    assert "offline" in reply.lower()
    assert "sir" in reply.lower()


def test_wake_greeting_with_unread_email(tmp_path: Path) -> None:
    cfg = JarvisConfig(config_dir=str(tmp_path), llm_provider="ollama")
    gmail = FakeGmail(
        tmp_path,
        connected=True,
        emails=[{"from": '"Happy Hogan" <happy@stark.com>', "subject": "Jet ready"}],
    )
    assistant = JarvisAssistant(cfg, llm=OfflineLLM(), gmail=gmail)
    greeting = assistant.build_wake_greeting(check_emails=True)
    assert "systems are online" in greeting.lower()
    assert "one unread email from Happy Hogan" in greeting


def test_agy_allows_configured_mcp_servers_and_dom_prompt(tmp_path: Path, monkeypatch) -> None:
    from jarvis.assistant import build_system_prompt

    monkeypatch.setattr(Path, "home", classmethod(lambda cls: tmp_path))
    cfg_dir = tmp_path / ".gemini" / "config"
    cfg_dir.mkdir(parents=True)
    (cfg_dir / "mcp_config.json").write_text(
        json.dumps(
            {
                "mcpServers": {
                    "playwright": {"command": "python", "args": ["-m", "jarvis.browser_mcp"], "disabled": False},
                    "chrome-devtools": {"command": "npx", "args": ["chrome-devtools-mcp"], "disabled": False},
                    "disabled-srv": {"command": "echo", "disabled": True},
                }
            }
        ),
        encoding="utf-8",
    )
    agy = AntigravityCLIClient(workdir=tmp_path)
    servers = agy.configured_mcp_servers()
    assert servers == ["chrome-devtools", "playwright"]
    rules = agy._build_allow_rules(allow_gmail_cli=False, allow_screen_view=True, mcp_servers=tuple(servers))
    assert "mcp(playwright/*)" in rules
    assert "mcp(chrome-devtools/*)" in rules
    assert "mcp(disabled-srv/*)" not in rules
    assert any("jarvis-(cal|legal)" in r for r in rules)

    prompt = build_system_prompt("sir")
    assert "browser_snapshot" in prompt
    assert "calibrate_pointer" in prompt
    assert "scrape_webpage" in prompt
    assert "uk_legislation_read" in prompt
    assert "apple_calendar_list" in prompt


def test_config_neon_override_and_fcc_defaults() -> None:
    cfg = JarvisConfig()
    assert cfg.openai_compat_url == "http://127.0.0.1:8082/v1"
    assert cfg.fallback_on_quota is True
    assert cfg.resolved_fallback_llm_provider() == "auto"
    assert cfg.antigravity_cooldown_seconds == 300

    neon_cfg = JarvisConfig(antigravity_model="gemini-4-neon-medium", model_speed="fast")
    assert neon_cfg.resolved_antigravity_model() == "gemini-4-neon-medium"

    speed_cfg = JarvisConfig(antigravity_model="gemini-4-hydrogen-low", model_speed="deep")
    assert speed_cfg.resolved_antigravity_model() == "gemini-4-hydrogen-high"


def test_antigravity_quota_failover_and_cooldown(tmp_path: Path) -> None:
    class QuotaExhaustedAgy(AntigravityCLIClient):
        def __init__(self) -> None:
            super().__init__()
            self.calls = 0

        def auth_status(self) -> tuple[bool, str]:
            return True, "Signed in as test@example.com (Google OAuth)."

        def chat_turn(
            self,
            prompt: str,
            conversation_id: str | None = None,
            allow_gmail_cli: bool = False,
            allow_screen_view: bool = True,
        ) -> LLMResponse:
            self.calls += 1
            raise LLMUnavailableError("Antigravity quota reached; retry after 12m")

    class FakeVisionLLM(LocalLLMClient):
        def __init__(self) -> None:
            super().__init__(provider="openai_compat", openai_compat_url="http://127.0.0.1:8082/v1")
            self.recorded_images: list[Path | None] = []
            self.calls = 0

        def status_summary(self) -> str:
            return "FCC: claude-sonnet-5-5"

        def chat(
            self,
            messages: list[dict[str, Any]],
            tools: list[dict[str, Any]] | None = None,
            image_path: Path | None = None,
        ) -> LLMResponse:
            self.calls += 1
            self.recorded_images.append(image_path)
            return LLMResponse(content="Failover active via FCC, sir.", provider="openai_compat")

    shot = tmp_path / "screen.jpg"
    shot.write_bytes(b"\xff\xd8\xff\xe0fakejpeg")
    cfg = JarvisConfig(
        config_dir=str(tmp_path),
        llm_provider="antigravity",
        fallback_on_quota=True,
        fallback_provider="openai_compat",
        antigravity_cooldown_seconds=120,
    )
    agy = QuotaExhaustedAgy()
    fb_llm = FakeVisionLLM()
    assistant = JarvisAssistant(cfg, agy=agy, llm=fb_llm, gmail=FakeGmail(tmp_path, connected=False))

    reply1 = assistant.ask(
        "What is on my screen?",
        precaptured_screen={"screenshot_path": str(shot), "width": 1440, "height": 900, "backing_scale": 2.0},
    )
    assert "Failover active via FCC" in reply1
    assert agy.calls == 1
    assert fb_llm.calls == 1
    assert fb_llm.recorded_images == [shot]
    assert assistant.backend_status_summary() == "Failover -> FCC: claude-sonnet-5-5"

    # During cooldown, Antigravity should be skipped completely.
    reply2 = assistant.ask("Follow up question")
    assert "Failover active via FCC" in reply2
    assert agy.calls == 1
    assert fb_llm.calls == 2

    assistant.reset_history()
    assert assistant._agy_cooldown_until == 0.0


def test_openai_compat_fcc_model_pick_and_multimodal_fallback(tmp_path: Path, monkeypatch) -> None:
    import copy
    import httpx
    import pytest

    shot = tmp_path / "screen.jpg"
    shot.write_bytes(b"fake-jpeg-bytes")

    client = LocalLLMClient(
        provider="openai_compat",
        openai_compat_url="http://127.0.0.1:8082/v1",
        openai_compat_api_key="test-key",
    )
    assert client._pick_model(
        ["claude-fable-5-2", "claude-opus-5-5", "claude-sonnet-5-5", "claude-haiku-5-5"],
        backend="openai_compat",
    ) == "claude-sonnet-5-5"

    posted_payloads: list[dict[str, Any]] = []

    class FakeHttpResponse:
        def __init__(self, status_code: int, json_body: dict[str, Any]) -> None:
            self.status_code = status_code
            self._json = json_body
            self.text = json.dumps(json_body)
            self.request = httpx.Request("POST", "http://127.0.0.1:8082/v1/chat/completions")

        def json(self) -> dict[str, Any]:
            return self._json

        def raise_for_status(self) -> None:
            if self.status_code >= 400:
                raise httpx.HTTPStatusError(f"HTTP {self.status_code}", request=self.request, response=self)

    class FakeHttpClient:
        def __init__(self, *args: Any, **kwargs: Any) -> None:
            self.headers = kwargs.get("headers") or {}

        def __enter__(self) -> "FakeHttpClient":
            return self

        def __exit__(self, *args: Any) -> None:
            return None

        def get(self, url: str) -> FakeHttpResponse:
            return FakeHttpResponse(200, {"data": [{"id": "claude-fable-5-2"}, {"id": "claude-sonnet-5-5"}]})

        def post(self, url: str, json: dict[str, Any]) -> FakeHttpResponse:
            posted_payloads.append(copy.deepcopy(json))
            if len(posted_payloads) == 1:
                return FakeHttpResponse(400, {"error": {"message": "image_url not supported by model"}})
            if len(posted_payloads) == 2:
                return FakeHttpResponse(
                    200,
                    {"choices": [{"message": {"content": "Text fallback succeeded."}}]},
                )
            return FakeHttpResponse(401, {"error": {"message": "No upstream provider API key configured"}})

    monkeypatch.setattr(httpx, "Client", FakeHttpClient)

    assert client.status_summary() == "FCC: claude-sonnet-5-5"
    resp = client.chat([{"role": "user", "content": "Check my desktop"}], image_path=shot)
    assert resp.content == "Text fallback succeeded."
    assert resp.provider == "openai_compat"
    assert resp.model == "claude-sonnet-5-5"
    # First request included multimodal image_url; second retried with plain string content.
    assert isinstance(posted_payloads[0]["messages"][0]["content"], list)
    assert posted_payloads[0]["messages"][0]["content"][1]["type"] == "image_url"
    assert posted_payloads[1]["messages"][0]["content"] == "Check my desktop"

    with pytest.raises(LLMUnavailableError, match="No upstream provider API key configured"):
        client.chat([{"role": "user", "content": "Hello"}])
