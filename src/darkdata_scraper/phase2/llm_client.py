"""Shared OpenAI Chat Completions JSON-object client for Phase 2."""

from __future__ import annotations

import json
import re
import time
from typing import Any

import requests

from darkdata_scraper.config import LLMConfig
from darkdata_scraper.cost_tracker import RunCostTracker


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
        cost_tracker: RunCostTracker | None = None,
    ) -> None:
        self.config = config or LLMConfig()
        self.session = session or requests.Session()
        self.cost_tracker = cost_tracker

    def complete_json(
        self,
        system_prompt: str,
        user_payload: dict[str, Any] | str,
        *,
        model_override: str | None = None,
        step_key: str | None = None,
        operation: str | None = None,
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
        t0 = time.perf_counter()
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
        if self.cost_tracker is not None:
            self.cost_tracker.record_call(
                step_key=step_key or "impact_report",
                operation=operation or "phase2_llm_call",
                model_requested=model_name,
                model_response=str(data.get("model") or model_name),
                raw_usage=data.get("usage"),
                latency_ms=int((time.perf_counter() - t0) * 1000),
            )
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

    @staticmethod
    def _extract_responses_text_and_search_calls(data: dict[str, Any]) -> tuple[str, int]:
        """Extract assistant output text and count web_search_call items from a /responses payload."""
        search_calls = 0
        text_parts: list[str] = []

        output_items = data.get("output")
        if isinstance(output_items, list):
            for item in output_items:
                if not isinstance(item, dict):
                    continue
                item_type = str(item.get("type") or "").lower()
                if item_type == "web_search_call":
                    search_calls += 1
                    continue
                content_list = item.get("content")
                if isinstance(content_list, list):
                    for part in content_list:
                        if isinstance(part, dict) and isinstance(part.get("text"), str):
                            text_parts.append(part["text"])
                elif isinstance(item.get("text"), str):
                    text_parts.append(item["text"])

        combined_text = "\n".join(text_parts).strip()
        if not combined_text and isinstance(data.get("output_text"), str):
            combined_text = data["output_text"].strip()
        return combined_text, search_calls

    def complete_with_web_search(
        self,
        system_prompt: str,
        user_payload: dict[str, Any] | str,
        *,
        json_schema: dict[str, Any] | None = None,
        schema_name: str = "structured_output",
        model_override: str | None = None,
        step_key: str | None = None,
        operation: str | None = None,
    ) -> dict[str, Any]:
        """Execute an OpenAI Responses API call with live `web_search`, falling back safely to Chat JSON."""
        if not self.config.configured:
            raise RuntimeError(
                "OPENAI_API_KEY is not configured in environment or .env. "
                "Add your OpenAI API key to .env to run web search."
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

        endpoint = f"{self.config.base_url}/responses"
        headers = {
            "Authorization": f"Bearer {self.config.api_key}",
            "Content-Type": "application/json",
        }
        text_format: dict[str, Any] = (
            {
                "type": "json_schema",
                "name": schema_name,
                "strict": True,
                "schema": json_schema,
            }
            if json_schema
            else {"type": "json_object"}
        )
        payload: dict[str, Any] = {
            "model": model_name,
            "instructions": effective_system,
            "input": user_content,
            "tools": [{"type": "web_search"}],
            "reasoning": {"effort": self.config.reasoning_effort},
            "text": {"format": text_format},
        }

        req_timeout = max(self.config.timeout_seconds, 240.0)
        resp: requests.Response | None = None
        last_exc: Exception | None = None
        t0 = time.perf_counter()

        for attempt in range(2):
            try:
                resp = self.session.post(
                    endpoint,
                    headers=headers,
                    json=payload,
                    timeout=req_timeout,
                )
                if resp.status_code == 400 and "reasoning" in resp.text and "reasoning" in payload:
                    payload.pop("reasoning", None)
                    resp = self.session.post(
                        endpoint,
                        headers=headers,
                        json=payload,
                        timeout=req_timeout,
                    )
                if resp.status_code == 400 and json_schema and "format" in resp.text:
                    payload["text"] = {"format": {"type": "json_object"}}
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
                resp = None
                break

        if resp is None or resp.status_code in {400, 404, 405}:
            return self.complete_json(
                effective_system,
                user_content,
                model_override=model_override,
                step_key=step_key,
                operation=operation,
            )

        if resp.status_code >= 400:
            raise RuntimeError(
                f"OpenAI Responses API error {resp.status_code} ({model_name}): {resp.text[:350]}"
            )

        data = resp.json()
        content, search_calls = self._extract_responses_text_and_search_calls(data)
        if self.cost_tracker is not None:
            self.cost_tracker.record_call(
                step_key=step_key or "impact_report",
                operation=operation or "phase2_web_search",
                model_requested=model_name,
                model_response=str(data.get("model") or model_name),
                raw_usage=data.get("usage"),
                latency_ms=int((time.perf_counter() - t0) * 1000),
                web_search_calls=search_calls,
            )

        if not content:
            return self.complete_json(
                effective_system,
                user_content,
                model_override=model_override,
                step_key=step_key,
                operation=operation,
            )

        cleaned = _strip_json_fences(content)
        try:
            parsed = json.loads(cleaned)
        except json.JSONDecodeError:
            # Try recovering outermost JSON object if citations or prose wrapped it
            match = re.search(r"\{.*\}", cleaned, flags=re.S)
            if not match:
                return self.complete_json(
                    effective_system,
                    user_content,
                    model_override=model_override,
                    step_key=step_key,
                    operation=operation,
                )
            parsed = json.loads(match.group(0))
        if not isinstance(parsed, dict):
            raise RuntimeError("Model JSON payload must be a JSON object")
        return parsed


def resolve_brain_model(llm_client: Any) -> str | None:
    """Return the configured brain model name when `llm_client` is a Phase2LLMClient."""
    if isinstance(llm_client, Phase2LLMClient):
        return llm_client.config.effective_brain_model
    return None


def call_phase2_json(
    llm_client: Any,
    system_prompt: str,
    user_payload: dict[str, Any] | str,
    *,
    step_key: str,
    operation: str,
    model_override: str | None = None,
) -> dict[str, Any]:
    """Call complete_json passing cost-step & model metadata when supported by Phase2LLMClient."""
    if isinstance(llm_client, Phase2LLMClient):
        return llm_client.complete_json(
            system_prompt,
            user_payload,
            model_override=model_override,
            step_key=step_key,
            operation=operation,
        )
    return llm_client.complete_json(system_prompt, user_payload)


def call_phase2_web_search(
    llm_client: Any,
    system_prompt: str,
    user_payload: dict[str, Any] | str,
    *,
    json_schema: dict[str, Any] | None = None,
    schema_name: str = "structured_output",
    step_key: str,
    operation: str,
    model_override: str | None = None,
) -> dict[str, Any]:
    """Call complete_with_web_search on Phase2LLMClient, falling back cleanly for stubs."""
    if isinstance(llm_client, Phase2LLMClient):
        return llm_client.complete_with_web_search(
            system_prompt,
            user_payload,
            json_schema=json_schema,
            schema_name=schema_name,
            model_override=model_override,
            step_key=step_key,
            operation=operation,
        )
    if hasattr(llm_client, "complete_with_web_search"):
        return llm_client.complete_with_web_search(
            system_prompt,
            user_payload,
            json_schema=json_schema,
            schema_name=schema_name,
        )
    return llm_client.complete_json(system_prompt, user_payload)
