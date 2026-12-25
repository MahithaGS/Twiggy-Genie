"""Times your language model on its own, with no Twiggy code in the way.

    python scripts/llm_speed.py

Reads LLM_API_KEY, LLM_BASE_URL, LLM_MODEL and LLM_FALLBACK_MODEL from .env. Prints only timings, never the key.
If one call takes 10+ seconds here, the model (or your key's free-tier queue) is the slow part, not the app.
"""
import asyncio
import json
import time
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import httpx

from app import config
from app.agent.genie import HIDDEN, NEVER_OFFERED
from app.agent.llm import to_openai_tools
from app.mcp_server import mcp


async def timed(label, model, messages, tools, effort):
    body = {"model": model, "messages": messages, "temperature": 0}
    if tools:
        body["tools"] = tools
    if effort:
        body["reasoning_effort"] = effort
    t0 = time.perf_counter()
    try:
        async with httpx.AsyncClient(timeout=120) as c:
            r = await c.post(f"{config.LLM_BASE_URL}/chat/completions", json=body, headers={"Authorization": f"Bearer {config.LLM_API_KEY}"})
        secs = time.perf_counter() - t0
        extra = ""
        if r.status_code == 200:
            msg = r.json()["choices"][0]["message"]
            u = r.json().get("usage") or {}
            extra = f"tool_calls={len(msg.get('tool_calls') or [])} tokens in/out={u.get('prompt_tokens')}/{u.get('completion_tokens')}"
        else:
            extra = r.text[:120].replace("\n", " ")
        print(f"{secs:6.1f}s  HTTP {r.status_code}  {label:<40} {extra}")
    except Exception as e:
        print(f"{time.perf_counter() - t0:6.1f}s  FAILED     {label:<40} {str(e)[:100]}")


async def main():
    if not config.LLM_API_KEY:
        raise SystemExit("LLM_API_KEY is not set in .env")
    tools = to_openai_tools(await mcp.list_tools(), HIDDEN, NEVER_OFFERED)
    hi = [{"role": "user", "content": "Say hi in one word."}]
    order = [{"role": "system", "content": "You are a food ordering assistant. Use the tools."}, {"role": "user", "content": "find me a spicy veg dosa under 300"}]
    models = [m for m in dict.fromkeys([config.LLM_MODEL, config.LLM_FALLBACK_MODEL]) if m]
    for m in models:
        print(f"--- {m}")
        await timed("tiny prompt, default effort", m, hi, None, None)
        await timed("tiny prompt, effort=low", m, hi, None, "low")
        await timed("real tools + order request, default", m, order, tools, None)
        await timed("real tools + order request, effort=low", m, order, tools, "low")

asyncio.run(main())
