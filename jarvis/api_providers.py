"""BYO API-key LLM backends: Google Gemini, Anthropic Claude, OpenAI, and NVIDIA NIM presets."""

from __future__ import annotations

import base64
import json
import logging
from pathlib import Path
from typing import Any

import httpx

from jarvis.llm import LLMResponse, LLMUnavailableError, ToolCall, _parse_args

logger = logging.getLogger(__name__)

PROVIDER_PRESETS: dict[str, dict[str, str]] = {
    "openai_api": {
        "label": "OpenAI API",
        "base_url": "https://api.openai.com/v1",
        "default_model": "gpt-4.1-mini",
    },
    "nvidia_nim": {
        "label": "NVIDIA NIM",
        "base_url": "https://integrate.api.nvidia.com/v1",
        "default_model": "meta/llama-3.3-70b-instruct",
    },
    "openrouter": {
        "label": "OpenRouter",
        "base_url": "https://openrouter.ai/api/v1",
        "default_model": "google/gemini-2.5-flash",
    },
    "gemini_api": {
        "label": "Google Gemini API",
        "base_url": "https://generativelanguage.googleapis.com/v1beta",
        "default_model": "gemini-2.5-flash",
    },
    "anthropic_api": {
        "label": "Anthropic API",
        "base_url": "https://api.anthropic.com/v1",
        "default_model": "claude-sonnet-4-20250514",
    },
}


class GeminiAPIClient:
    """Direct Google Gemini REST client using the user's own Gemini API key."""

    def __init__(
        self,
        api_key: str,
        model: str = "gemini-2.5-flash",
        timeout: float = 60.0,
    ) -> None:
        self.api_key = (api_key or "").strip()
        self.model = (model or "gemini-2.5-flash").strip()
        self.timeout = timeout

    def status_summary(self) -> str:
        if not self.api_key:
            return "Gemini API: Key missing"
        return f"Gemini API ({self.model}): Ready"

    def chat(
        self,
        messages: list[dict[str, Any]],
        tools: list[dict[str, Any]] | None = None,
        image_path: Path | None = None,
    ) -> LLMResponse:
        if not self.api_key:
            raise LLMUnavailableError("Gemini API key is not configured.")

        system_parts: list[dict[str, str]] = []
        contents: list[dict[str, Any]] = []
        for msg in messages:
            role = msg.get("role", "user")
            content = msg.get("content", "")
            if role == "system":
                if isinstance(content, str) and content.strip():
                    system_parts.append({"text": content})
                continue
            if role == "tool":
                contents.append(
                    {
                        "role": "user",
                        "parts": [
                            {
                                "functionResponse": {
                                    "name": str(msg.get("name", "tool")),
                                    "response": {"result": str(content)},
                                }
                            }
                        ],
                    }
                )
                continue
            g_role = "model" if role == "assistant" else "user"
            parts: list[dict[str, Any]] = []
            if isinstance(content, str) and content:
                parts.append({"text": content})
            if role == "assistant" and msg.get("tool_calls"):
                for tc in msg["tool_calls"]:
                    fn = tc.get("function", {})
                    parts.append(
                        {
                            "functionCall": {
                                "name": fn.get("name", ""),
                                "args": _parse_args(fn.get("arguments", {})),
                            }
                        }
                    )
            if parts:
                contents.append({"role": g_role, "parts": parts})

        if image_path is not None and image_path.is_file() and contents:
            try:
                mime = "image/png" if image_path.suffix.lower() == ".png" else "image/jpeg"
                b64 = base64.b64encode(image_path.read_bytes()).decode("ascii")
                contents[-1]["parts"].append(
                    {"inlineData": {"mimeType": mime, "data": b64}}
                )
            except OSError:
                pass

        payload: dict[str, Any] = {"contents": contents}
        if system_parts:
            payload["systemInstruction"] = {"parts": system_parts}
        if tools:
            decls = []
            for item in tools:
                fn = item.get("function", {})
                if fn.get("name"):
                    decls.append(
                        {
                            "name": fn["name"],
                            "description": fn.get("description", ""),
                            "parameters": fn.get("parameters", {"type": "object", "properties": {}}),
                        }
                    )
            if decls:
                payload["tools"] = [{"functionDeclarations": decls}]

        url = f"{PROVIDER_PRESETS['gemini_api']['base_url']}/models/{self.model}:generateContent"
        try:
            with httpx.Client(timeout=self.timeout) as client:
                resp = client.post(url, params={"key": self.api_key}, json=payload)
                resp.raise_for_status()
                data = resp.json()
        except httpx.HTTPError as exc:
            raise LLMUnavailableError(f"Gemini API error: {exc}") from exc

        candidates = data.get("candidates") or []
        parts = ((candidates[0].get("content") or {}).get("parts") or []) if candidates else []
        texts: list[str] = []
        calls: list[ToolCall] = []
        for idx, part in enumerate(parts):
            if "text" in part and part["text"]:
                texts.append(str(part["text"]))
            elif "functionCall" in part:
                fc = part["functionCall"]
                calls.append(
                    ToolCall(
                        id=f"gem_{idx}",
                        name=str(fc.get("name", "")),
                        arguments=_parse_args(fc.get("args", {})),
                    )
                )
        return LLMResponse(
            content="\n".join(texts).strip(),
            tool_calls=calls,
            provider="gemini_api",
            model=self.model,
        )


class AnthropicAPIClient:
    """Direct Anthropic Messages API client using the user's own API key."""

    def __init__(
        self,
        api_key: str,
        model: str = "claude-sonnet-4-20250514",
        timeout: float = 60.0,
    ) -> None:
        self.api_key = (api_key or "").strip()
        self.model = (model or "claude-sonnet-4-20250514").strip()
        self.timeout = timeout

    def status_summary(self) -> str:
        if not self.api_key:
            return "Anthropic API: Key missing"
        return f"Anthropic API ({self.model}): Ready"

    def chat(
        self,
        messages: list[dict[str, Any]],
        tools: list[dict[str, Any]] | None = None,
        image_path: Path | None = None,
    ) -> LLMResponse:
        if not self.api_key:
            raise LLMUnavailableError("Anthropic API key is not configured.")

        system_text = ""
        anth_msgs: list[dict[str, Any]] = []
        for msg in messages:
            role = msg.get("role", "user")
            content = msg.get("content", "")
            if role == "system":
                system_text = (system_text + "\n\n" + str(content)).strip()
            elif role == "tool":
                anth_msgs.append(
                    {
                        "role": "user",
                        "content": [
                            {
                                "type": "tool_result",
                                "tool_use_id": str(msg.get("tool_call_id", "tool_0")),
                                "content": str(content),
                            }
                        ],
                    }
                )
            elif role == "assistant" and msg.get("tool_calls"):
                blocks: list[dict[str, Any]] = []
                if content:
                    blocks.append({"type": "text", "text": str(content)})
                for tc in msg["tool_calls"]:
                    fn = tc.get("function", {})
                    blocks.append(
                        {
                            "type": "tool_use",
                            "id": str(tc.get("id", "tool_0")),
                            "name": str(fn.get("name", "")),
                            "input": _parse_args(fn.get("arguments", {})),
                        }
                    )
                anth_msgs.append({"role": "assistant", "content": blocks})
            else:
                anth_msgs.append({"role": "assistant" if role == "assistant" else "user", "content": str(content)})

        if image_path is not None and image_path.is_file() and anth_msgs and anth_msgs[-1]["role"] == "user":
            try:
                mime = "image/png" if image_path.suffix.lower() == ".png" else "image/jpeg"
                b64 = base64.b64encode(image_path.read_bytes()).decode("ascii")
                prev = anth_msgs[-1]["content"]
                text_block = [{"type": "text", "text": prev}] if isinstance(prev, str) else list(prev)
                text_block.append(
                    {
                        "type": "image",
                        "source": {"type": "base64", "media_type": mime, "data": b64},
                    }
                )
                anth_msgs[-1]["content"] = text_block
            except OSError:
                pass

        payload: dict[str, Any] = {
            "model": self.model,
            "max_tokens": 1024,
            "messages": anth_msgs,
        }
        if system_text:
            payload["system"] = system_text
        if tools:
            payload["tools"] = [
                {
                    "name": item["function"]["name"],
                    "description": item["function"].get("description", ""),
                    "input_schema": item["function"].get("parameters", {"type": "object", "properties": {}}),
                }
                for item in tools
                if item.get("function", {}).get("name")
            ]

        headers = {
            "x-api-key": self.api_key,
            "anthropic-version": "2023-06-01",
            "content-type": "application/json",
        }
        try:
            with httpx.Client(timeout=self.timeout, headers=headers) as client:
                resp = client.post(f"{PROVIDER_PRESETS['anthropic_api']['base_url']}/messages", json=payload)
                resp.raise_for_status()
                data = resp.json()
        except httpx.HTTPError as exc:
            raise LLMUnavailableError(f"Anthropic API error: {exc}") from exc

        texts: list[str] = []
        calls: list[ToolCall] = []
        for idx, block in enumerate(data.get("content") or []):
            if block.get("type") == "text":
                texts.append(str(block.get("text", "")))
            elif block.get("type") == "tool_use":
                calls.append(
                    ToolCall(
                        id=str(block.get("id") or f"anth_{idx}"),
                        name=str(block.get("name", "")),
                        arguments=_parse_args(block.get("input", {})),
                    )
                )
        return LLMResponse(
            content="\n".join(texts).strip(),
            tool_calls=calls,
            provider="anthropic_api",
            model=self.model,
        )
