"""Shared OpenAI Chat Completions JSON-object client for Phase 2."""

from __future__ import annotations

import json
import re
import time
from typing import Any

import requests

from darkdata_scraper.config import LLMConfig


def _strip_json_fences(raw_text: str) -> str:
    txt = raw_text.strip()
    if txt.startswith("```"):
        txt = re.sub(r"^```(?:json)?\s*", "", txt, flags=re.I)
        txt = re.sub(r"\s*```$", "", txt)
    return txt.strip()


class Phase2LLMClient:
    """OpenAI Chat Completions client enforcing JSON-object responses for Phase 2."""

    def __init__(
        self,
        config: LLMConfig | None = None,
        session: requests.Session | None = None,
    ) -> None:
        self.config = config or LLMConfig()
        self.session = session or requests.Session()

    def complete_json(
        self,
        system_prompt: str,
        user_payload: dict[str, Any] | str,
        *,
        model_override: str | None = None,
    ) -> dict[str, Any]:
        """Execute a chat completion expecting a valid JSON object response."""
        if not self.config.configured:
            raise RuntimeError(
                "OPENAI_API_KEY is not configured in environment or .env. "
                "Add your OpenAI API key to .env to run Phase 2 analysis."
            )

        model_name = (model_override or self.config.effective_phase2_model).strip()
        user_content = (
            user_payload
            if isinstance(user_payload, str)
            else json.dumps(user_payload, ensure_ascii=False)
        )
        effective_system = system_prompt
        if "json" not in effective_system.lower() and "json" not in user_content.lower():
            effective_system = f"{effective_system.rstrip()}\n\nRespond strictly with a valid JSON object."
        endpoint = f"{self.config.base_url}/chat/completions"
        headers = {
            "Authorization": f"Bearer {self.config.api_key}",
            "Content-Type": "application/json",
        }
        payload: dict[str, Any] = {
            "model": model_name,
            "reasoning_effort": self.config.reasoning_effort,
            "response_format": {"type": "json_object"},
            "messages": [
                {"role": "system", "content": effective_system},
                {"role": "user", "content": user_content},
            ],
        }

        req_timeout = max(self.config.timeout_seconds, 240.0)
        resp: requests.Response | None = None
        last_exc: Exception | None = None
        for attempt in range(2):
            try:
                resp = self.session.post(
                    endpoint,
                    headers=headers,
                    json=payload,
                    timeout=req_timeout,
                )
                if resp.status_code == 400 and "reasoning_effort" in resp.text:
                    payload.pop("reasoning_effort", None)
                    resp = self.session.post(
                        endpoint,
                        headers=headers,
                        json=payload,
                        timeout=req_timeout,
                    )
                if resp.status_code in {429, 500, 502, 503, 504} and attempt == 0:
                    time.sleep(2.0)
                    continue
                break
            except (requests.Timeout, requests.ConnectionError) as exc:
                last_exc = exc
                if attempt == 0:
                    time.sleep(2.0)
                    continue
                raise

        if resp is None:
            raise RuntimeError(f"OpenAI request failed ({model_name}): {last_exc}")

        if resp.status_code >= 400:
            raise RuntimeError(
                f"OpenAI API error {resp.status_code} ({model_name}): {resp.text[:350]}"
            )

        data = resp.json()
        choices = data.get("choices") or []
        if not choices:
            raise RuntimeError(f"OpenAI response contained no choices ({model_name})")

        content = ((choices[0].get("message") or {}).get("content")) or ""
        cleaned = _strip_json_fences(content)
        try:
            parsed = json.loads(cleaned)
        except json.JSONDecodeError as exc:
            raise RuntimeError(f"Model returned invalid JSON payload: {exc}") from exc
        if not isinstance(parsed, dict):
            raise RuntimeError("Model JSON payload must be a JSON object")
        return parsed
