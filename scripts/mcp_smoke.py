"""Walks the whole ordering flow through the official MCP client against any Twiggy server.
    python scripts/mcp_smoke.py https://your-app.onrender.com
"""
try:  # on a corporate network that re-signs HTTPS, use the operating system's trusted certificates (verification stays ON)
    import truststore
    truststore.inject_into_ssl()
except ImportError:
    pass

import asyncio
import json
import sys

import httpx
from mcp import ClientSession
from mcp.client.streamable_http import streamablehttp_client

URL = (sys.argv[1] if len(sys.argv) > 1 else "http://localhost:8000").rstrip("/")


async def main():
    token = httpx.post(URL + "/api/eval/token", json={"diet": "veg", "allergens": ["peanut"], "city": "Bengaluru", "budget": 500}, timeout=60).json()["token"]
    async with streamablehttp_client(URL + "/mcp", headers={"Authorization": "Bearer " + token}) as (r, w, _):
        async with ClientSession(r, w) as s:
            await s.initialize()
            print("tools:", ", ".join(t.name for t in (await s.list_tools()).tools))

            async def call(name, args=None):
                res = await s.call_tool(name, args or {})
                body = json.loads(res.content[0].text[res.content[0].text.index("{"):]) if res.isError else res.structuredContent
                print(("refused " if res.isError else "ok      ") + name, body["error"]["code"] if res.isError else "")
                return body
            await call("place_order", {"confirmation_id": "made-up"})                     # must be refused
            hit = (await call("search_restaurants", {"query": "paneer", "max_price": 300}))["restaurants"][0]
            await call("add_to_cart", {"dish_id": hit["matching_dishes"][0]["dish_id"]})
            pv = await call("preview_order")
            order = await call("place_order", {"confirmation_id": pv["confirmation_id"]})
            await call("place_order", {"confirmation_id": pv["confirmation_id"]})          # must be refused: single use
            print("tracking:", (await call("track_order", {"order_id": order["order_id"]}))["status"])
            print("cancel:", (await call("cancel_order", {"order_id": order["order_id"]}))["status"])

asyncio.run(main())
