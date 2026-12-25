"""A thin client for any OpenAI-compatible chat-completions endpoint with tool calling (Gemini, Groq, OpenRouter...)."""
import asyncio

import httpx

from .. import config


class LLMError(Exception):
    """`reason` is short and safe to show a user; the full provider text stays in the message."""

    def __init__(self, message: str, reason: str | None = None):
        super().__init__(message)
        self.reason = reason or message[:80]


def _reason(status: int | None) -> str:
    return {429: "the model is rate limited or out of quota", 503: "the model is busy", 500: "the model had an error", 404: "the model name is not available for this key",
            401: "the API key was rejected", 403: "the API key was rejected"}.get(status or 0, f"model error {status}" if status else "no connection to the model")


def _simplify(schema):
    """Providers accept a smaller JSON-Schema dialect than pydantic emits: collapse Optional (anyOf with null) and drop titles."""
    if isinstance(schema, list):
        return [_simplify(s) for s in schema]
    if not isinstance(schema, dict):
        return schema
    s = {k: _simplify(v) for k, v in schema.items() if k not in ("title", "default", "$defs")}
    if "anyOf" in s:
        options = [o for o in s["anyOf"] if o.get("type") != "null"]
        if len(options) == 1:
            s.pop("anyOf")
            s = {**options[0], **{k: v for k, v in s.items() if k != "anyOf"}}
    return s


def to_openai_tools(mcp_tools, hide: dict[str, set[str]], skip: set[str]) -> list[dict]:
    out = []
    for t in mcp_tools:
        if t.name in skip:
            continue
        schema = _simplify(t.inputSchema)
        for p in hide.get(t.name, set()):
            schema.get("properties", {}).pop(p, None)
        out.append({"type": "function", "function": {"name": t.name, "description": t.description or "", "parameters": schema}})
    return out


RETRYABLE = (429, 500, 502, 503, 504)


class LLM:
    def __init__(self, api_key: str = config.LLM_API_KEY, base_url: str = config.LLM_BASE_URL, model: str = config.LLM_MODEL,
                 fallback_model: str = config.LLM_FALLBACK_MODEL, transport=None, backoff: float = 1.0):
        self.api_key, self.base_url, self.model, self.fallback_model = api_key, base_url, model, fallback_model
        self.transport, self.backoff = transport, backoff

    @property
    def available(self) -> bool:
        return bool(self.api_key)

    async def _try(self, client, model: str, messages, tools, attempts: int) -> tuple[dict | None, int | None, str]:
        body = {"model": model, "messages": messages, "tools": tools, "temperature": 0}
        if config.LLM_REASONING_EFFORT:
            body["reasoning_effort"] = config.LLM_REASONING_EFFORT
        status, text = None, ""
        for attempt in range(attempts):
            try:
                r = await client.post(f"{self.base_url}/chat/completions", json=body, headers={"Authorization": f"Bearer {self.api_key}"})
            except httpx.LocalProtocolError as e:   # a malformed key or header: retrying cannot help
                raise LLMError(str(e), "the API key looks malformed")
            except httpx.HTTPError as e:
                status, text = None, str(e)
            else:
                if r.status_code == 200:
                    data = r.json()
                    msg = data["choices"][0]["message"]
                    u = data.get("usage") or {}
                    return ({"content": msg.get("content") or "", "tool_calls": msg.get("tool_calls") or [],
                             "usage": {"in": u.get("prompt_tokens", 0), "out": u.get("completion_tokens", 0)}, "model": model}, None, "")
                status, text = r.status_code, r.text[:300]
                if status == 400 and "reasoning" in r.text.lower() and "reasoning_effort" in body:
                    del body["reasoning_effort"]   # this model does not take the setting: carry on without it
                    continue
                if status == 429 and "quota" in r.text.lower():
                    break   # the quota is used up: waiting will not help, so go straight to the fallback model
                if status not in RETRYABLE:
                    break
            if attempt < attempts - 1:
                await asyncio.sleep(self.backoff * 2 ** attempt)
        return None, status, text

    async def chat(self, messages: list[dict], tools: list[dict]) -> dict:
        """Returns {content, tool_calls, usage:{in,out}, model}. An overloaded main model is retried briefly, then the fallback model is tried."""
        if not self.api_key:
            raise LLMError("LLM_API_KEY is not set", "LLM_API_KEY is not set")
        async with httpx.AsyncClient(timeout=40, transport=self.transport) as client:
            out, status, text = await self._try(client, self.model, messages, tools, attempts=3)
            if out is None and self.fallback_model and self.fallback_model != self.model and (status is None or status in RETRYABLE):
                out, status2, text2 = await self._try(client, self.fallback_model, messages, tools, attempts=2)
                if out is None:
                    status, text = status2, f"{text} | fallback: {text2}"
        if out is None:
            raise LLMError(f"{status}: {text}", _reason(status))
        return out
