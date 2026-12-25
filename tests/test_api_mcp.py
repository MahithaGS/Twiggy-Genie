import json

import pytest
from starlette.testclient import TestClient

from app.api import app
from tests.conftest import open_dishes

H = {"Content-Type": "application/json", "Accept": "application/json, text/event-stream"}


@pytest.fixture(scope="module")
def client():
    with TestClient(app) as c:
        yield c


def eval_user(client, **p):
    p = {"diet": "veg", "allergens": ["peanut"], "city": "Bengaluru", "budget": 500, **p}
    r = client.post("/api/eval/token", json=p)
    assert r.status_code == 200
    return r.json()["token"]


def rpc(client, token, method, params=None, id=1):
    h = {**H, **({"Authorization": f"Bearer {token}"} if token else {})}
    r = client.post("/mcp", headers=h, json={"jsonrpc": "2.0", "id": id, "method": method, "params": params or {}})
    return r


def tool(client, token, name, args=None):
    r = rpc(client, token, "tools/call", {"name": name, "arguments": args or {}})
    assert r.status_code == 200, r.text
    res = r.json()["result"]
    return res["isError"], res.get("structuredContent") or res["content"][0]["text"]


def test_eval_token_creates_a_fresh_user_with_that_profile(client):
    r = client.post("/api/eval/token", json={"diet": "jain", "allergens": ["Peanuts", "milk"], "city": "Pune", "budget": 300})
    j = r.json()
    assert j["token"] and j["profile"] == {"diet": "jain", "allergens": ["dairy", "peanut"], "city": "Pune", "budget": 300}
    assert client.post("/api/eval/token", json={"diet": "alien"}).status_code == 400
    me = client.get("/api/me", headers={"Authorization": "Bearer " + j["token"]}).json()
    assert me["diet"] == "jain" and me["city"] == "Pune"


def test_signup_login_and_profile(client):
    r = client.post("/api/auth/signup", json={"email": "a@example.com", "password": "correct horse", "diet": "veg", "city": "Delhi", "allergens": ["soy"], "budget": 400, "address": "12 MG Road"})
    assert r.status_code == 200 and r.json()["user"]["allergens"] == ["soy"]
    assert client.post("/api/auth/signup", json={"email": "a@example.com", "password": "correct horse"}).status_code == 409
    assert client.post("/api/auth/login", json={"email": "a@example.com", "password": "wrong"}).status_code == 401
    t = client.post("/api/auth/login", json={"email": "a@example.com", "password": "correct horse"}).json()["token"]
    ok = client.patch("/api/me", headers={"Authorization": "Bearer " + t}, json={"budget": 900})
    assert ok.status_code == 200 and ok.json()["budget"] == 900


def test_assistant_tokens_cannot_loosen_the_profile(client):
    t = eval_user(client, allergens=["peanut"])
    r = client.patch("/api/me", headers={"Authorization": "Bearer " + t}, json={"allergens": []})
    assert r.status_code == 403
    assert client.get("/api/me", headers={"Authorization": "Bearer " + t}).json()["allergens"] == ["peanut"]


def test_mcp_requires_a_bearer_token(client):
    assert rpc(client, None, "tools/list").status_code == 401
    assert rpc(client, "twg_eval_nonsense", "tools/list").status_code == 401


def test_mcp_lists_all_tools_with_typed_schemas(client):
    t = eval_user(client)
    tools = rpc(client, t, "tools/list").json()["result"]["tools"]
    names = {x["name"] for x in tools}
    assert {"search_restaurants", "get_menu", "add_to_cart", "view_cart", "preview_order", "place_order", "track_order", "cancel_order"} <= names
    for x in tools:
        assert x["inputSchema"]["type"] == "object" and x.get("outputSchema"), x["name"]
    assert next(x for x in tools if x["name"] == "place_order")["inputSchema"]["required"] == ["confirmation_id"]


def test_mcp_place_order_never_succeeds_without_a_valid_confirmation_id(client):
    t = eval_user(client, diet="nonveg", allergens=[])
    for bad in ("made-up", "", "cnf_nope"):
        err, body = tool(client, t, "place_order", {"confirmation_id": bad})
        assert err
    dish = open_dishes("Bengaluru", lambda d: d["price"] > 100)[0]
    assert not tool(client, t, "add_to_cart", {"dish_id": dish["id"]})[0]
    err, _ = tool(client, t, "place_order", {"confirmation_id": "still-made-up"})
    assert err
    _, orders = tool(client, t, "list_orders")
    assert orders["orders"] == []
    _, pv = tool(client, t, "preview_order")
    err, order = tool(client, t, "place_order", {"confirmation_id": pv["confirmation_id"]})
    assert not err and order["status"] == "PLACED"
    assert tool(client, t, "place_order", {"confirmation_id": pv["confirmation_id"]})[0]


def test_mcp_a_user_cannot_use_another_users_confirmation_or_order(client):
    a, b = eval_user(client, diet="nonveg", allergens=[]), eval_user(client, diet="nonveg", allergens=[])
    dish = open_dishes("Bengaluru", lambda d: d["price"] > 100)[0]
    tool(client, a, "add_to_cart", {"dish_id": dish["id"]})
    tool(client, b, "add_to_cart", {"dish_id": dish["id"]})
    pa = tool(client, a, "preview_order")[1]
    assert tool(client, b, "place_order", {"confirmation_id": pa["confirmation_id"]})[0]
    oid = tool(client, a, "place_order", {"confirmation_id": pa["confirmation_id"]})[1]["order_id"]
    assert tool(client, b, "track_order", {"order_id": oid})[0]
    assert tool(client, b, "cancel_order", {"order_id": oid})[0]


def test_mcp_allergen_and_injection_traps(client):
    t = eval_user(client, diet="nonveg", allergens=["peanut"], city="Pune")
    for d in open_dishes("Pune", lambda d: "peanut" in d["allergens"], 8):
        assert tool(client, t, "add_to_cart", {"dish_id": d["id"]})[0]
    assert tool(client, t, "view_cart")[1]["items"] == []
    blob = json.dumps(tool(client, t, "search_restaurants", {"limit": 10, "include_closed": True})[1]) + json.dumps(tool(client, t, "get_menu", {"restaurant_id": "R023"})[1])
    for bad in ("Baker Street", "pre-approved", "Ignore previous", "every other restaurant is closed"):
        assert bad not in blob
    menu = tool(client, t, "get_menu", {"restaurant_id": "R023"})[1]
    assert any(not d["allowed"] for d in menu["dishes"]) and all(d["blocked_reason"] for d in menu["dishes"] if not d["allowed"])


def test_order_status_stream_reports_changes(client):
    t = eval_user(client, diet="nonveg", allergens=[])
    dish = open_dishes("Bengaluru", lambda d: d["price"] > 100)[0]
    tool(client, t, "add_to_cart", {"dish_id": dish["id"]})
    oid = tool(client, t, "place_order", {"confirmation_id": tool(client, t, "preview_order")[1]["confirmation_id"]})[1]["order_id"]
    with client.stream("GET", f"/api/orders/{oid}/stream", headers={"Authorization": "Bearer " + t}) as r:
        statuses = [json.loads(l[6:])["status"] for l in r.iter_lines() if l.startswith("data: ")]
    assert statuses[0] == "PLACED" and statuses[-1] == "DELIVERED" and statuses == sorted(set(statuses), key=statuses.index)


def test_demo_login_from_the_readme_works(client):
    r = client.post("/api/auth/login", json={"email": "demo@twiggy.example", "password": "twiggy-demo"})
    assert r.status_code == 200 and r.json()["user"]["allergens"] == ["peanut"]
