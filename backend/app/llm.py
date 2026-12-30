import asyncio
from typing import Any, Optional

import httpx


class LLMError(Exception):
    pass


class LLMClient:
    """Minimal client for any OpenAI-compatible chat completions endpoint."""

    def __init__(self, base_url: str, api_key: str, model: str, timeout: float = 180.0, retries: int = 4):
        self.base_url = base_url
        self.api_key = api_key
        self.model = model
        self.timeout = timeout
        self.retries = retries
        self._transport: Optional[httpx.AsyncBaseTransport] = None

    async def chat(self, messages: list[dict], tools: list[dict]) -> dict[str, Any]:
        if not self.api_key:
            raise LLMError("No LLM API key is configured. Set LLM_API_KEY in .env and restart.")
        payload = {
            "model": self.model,
            "messages": messages,
            "tools": tools,
            "tool_choice": "auto",
            "temperature": 0.2,
            "max_tokens": 4096,
        }
        last = ""
        for attempt in range(self.retries):
            try:
                async with httpx.AsyncClient(timeout=self.timeout, transport=self._transport) as client:
                    resp = await client.post(
                        f"{self.base_url}/chat/completions",
                        json=payload,
                        headers={"Authorization": f"Bearer {self.api_key}"},
                    )
            except httpx.HTTPError as exc:
                last = f"{type(exc).__name__}: {exc}"
            else:
                if resp.status_code == 200:
                    try:
                        message = resp.json()["choices"][0]["message"]
                    except (ValueError, KeyError, IndexError):
                        last = f"unexpected response: {resp.text[:300]}"
                    else:
                        return message
                elif resp.status_code in (408, 429) or resp.status_code >= 500:
                    last = f"HTTP {resp.status_code}: {resp.text[:300]}"
                else:
                    raise LLMError(f"LLM request failed with HTTP {resp.status_code}: {resp.text[:500]}")
            if attempt < self.retries - 1:
                await asyncio.sleep(min(2**attempt, 8))
        raise LLMError(f"LLM request failed after {self.retries} attempts ({last})")
