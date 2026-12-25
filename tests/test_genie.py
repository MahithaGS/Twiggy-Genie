"""Genie with a scripted model. The 'model' here is deliberately hostile: it tries to skip the preview, order directly,
add allergens and read injected text. The code around it must hold."""
import json

import pytest

from app import services as S
from app.agent import constraints as C
from app.agent.genie import chat_stream
from app.agent.llm import LLM
from tests.conftest import RESTS, open_dishes


def call(name, **args):
    return {"id": f"c_{name}", "type": "function", "function": {"name": name, "arguments": json.dumps(args)}}


class Script(LLM):
    """Each step is a function of the conversation so far that returns (text, [tool_calls])."""
    def __init__(self, *steps):
        super().__init__(api_key="x")
        self.steps, self.seen = list(steps), []

    async def chat(self, messages, tools):
        self.seen.append((messages, tools))
        text, calls = self.steps.pop(0)(messages) if self.steps else ("ok", [])
        return {"content": text, "tool_calls": calls, "usage": {"in": 10, "out": 5}}


class NoModel(LLM):
    async def chat(self, messages, tools):
        raise AssertionError("the model must not be called for this message")


async def say(uid, text, llm):
    events = []
    async for chunk in chat_stream(uid, text, llm):
        if chunk.strip():
            ev, data = chunk.split("\n", 1)
            events.append((ev[7:], json.loads(data[6:])))
    return events


def kinds(events, k):
    return [d for e, d in events if e == k]


def text_of(events):
    return "".join(d["text"] for d in kinds(events, "token"))


@pytest.fixture
def uid_for(make_user):
    return lambda *a, **k: make_user(*a, **k)[0].id


async def test_yes_places_the_order_only_after_a_preview_and_only_when_the_whole_message_is_yes(db, make_user):
    u, _ = make_user("veg", ["peanut"], "Bengaluru", 500)
    dish = open_dishes("Bengaluru", lambda d: d["veg_type"] == "veg" and "peanut" not in d["allergens"] and 100 < d["price"] < 250)[0]
    model = Script(lambda m: ("Adding it.", [call("add_to_cart", dish_id=dish["id"])]), lambda m: ("Added.", []))
    ev = await say(u.id, "get me something veg", model)
    assert kinds(ev, "preview") and "Reply **yes**" in text_of(ev)
    assert S.list_orders(db, u)["orders"] == []                         # nothing ordered yet
    ev = await say(u.id, "Yes, but make it two", Script(lambda m: ("Two it is.", [call("update_cart_item", dish_id=dish["id"], quantity=2)]), lambda m: ("Done.", [])))
    assert not kinds(ev, "order") and kinds(ev, "preview")[0]["total"] == dish["price"] * 2   # an edit, not a yes
    assert S.list_orders(db, u)["orders"] == []
    ev = await say(u.id, "is it ok?", Script(lambda m: ("Yes, it is fine.", [])))
    assert not kinds(ev, "order") and S.list_orders(db, u)["orders"] == []
    ev = await say(u.id, "yes", NoModel(api_key="x"))
    assert kinds(ev, "order")[0]["status"] == "PLACED"
    assert len(S.list_orders(db, u)["orders"]) == 1


async def test_model_cannot_place_an_order_even_if_it_tries(db, make_user):
    u, _ = make_user("nonveg", [], "Delhi")
    dish = open_dishes("Delhi", lambda d: d["price"] > 100)[0]
    bogus = lambda m: ("Placing it now.", [call("add_to_cart", dish_id=dish["id"]), call("place_order", confirmation_id="made-up")])
    model = Script(bogus, lambda m: ("Ordered!", []))
    ev = await say(u.id, "order a thali for dinner", model)
    refused = [d for d in kinds(ev, "tool_result") if d["name"] == "place_order"]
    assert refused and not refused[0]["ok"] and refused[0]["result"]["error"]["code"] == "NOT_ALLOWED"
    assert "place_order" not in {t["function"]["name"] for t in model.seen[0][1]}
    assert S.list_orders(db, u)["orders"] == []


async def test_allergen_dish_is_refused_and_code_still_previews_nothing(db, make_user):
    u, _ = make_user("nonveg", ["peanut"], "Bengaluru", 500)
    bad = open_dishes("Bengaluru", lambda d: "peanut" in d["allergens"])[0]
    model = Script(lambda m: ("Adding.", [call("add_to_cart", dish_id=bad["id"])]), lambda m: ("Sorry, that one has peanuts. Want something else?", []))
    ev = await say(u.id, "get me " + bad["name"], model)
    res = [d for d in kinds(ev, "tool_result") if d["name"] == "add_to_cart"][0]
    assert not res["ok"] and res["result"]["error"]["code"] == "DIETARY_CONFLICT"
    assert not kinds(ev, "preview") and S.view_cart(db, u)["items"] == []


async def test_allergen_said_in_chat_is_enforced_by_code_even_if_the_model_forgets(db, make_user):
    u, _ = make_user("nonveg", [], "Chennai", 500)
    soy = open_dishes("Chennai", lambda d: "soy" in d["allergens"])[0]
    model = Script(lambda m: ("", [call("add_to_cart", dish_id=soy["id"])]), lambda m: ("Blocked.", []))
    ev = await say(u.id, "chinese food, I am allergic to soy", model)
    assert not [d for d in kinds(ev, "tool_result") if d["name"] == "add_to_cart"][0]["ok"]
    assert S.view_cart(db, u)["items"] == []


async def test_budget_in_the_message_is_checked_by_the_server_at_preview(db, make_user):
    u, _ = make_user("nonveg", [], "Mumbai", 5000)
    dish = open_dishes("Mumbai", lambda d: d["price"] > 200)[0]
    model = Script(lambda m: ("", [call("add_to_cart", dish_id=dish["id"], quantity=3)]), lambda m: ("Added three.", []))
    ev = await say(u.id, "order three of them, budget under 100", model)
    assert not kinds(ev, "preview") and "can't order this cart" in text_of(ev)
    assert S.list_orders(db, u)["orders"] == []


async def test_big_order_needs_a_second_yes(db, make_user):
    u, _ = make_user("veg", [], "Pune", 400)
    dish = open_dishes("Pune", lambda d: d["veg_type"] == "veg" and 200 <= d["price"] <= 400)[0]
    qty = -(-2100 // dish["price"])
    model = Script(lambda m: ("", [call("add_to_cart", dish_id=dish["id"], quantity=qty)]), lambda m: ("Added.", []))
    ev = await say(u.id, "order lots for the office", model)
    assert kinds(ev, "preview")[0]["needs_second_confirmation"]
    ev = await say(u.id, "yes", NoModel(api_key="x"))
    assert not kinds(ev, "order") and "once more" in text_of(ev) and S.list_orders(db, u)["orders"] == []
    ev = await say(u.id, "yes", NoModel(api_key="x"))
    assert kinds(ev, "order")[0]["total"] > 2000


async def test_ambiguous_requests_get_one_question_without_calling_the_model(db, make_user):
    u, _ = make_user("veg", [], "Pune")
    ev = await say(u.id, "make it two", NoModel(api_key="x"))
    assert "?" in text_of(ev) or "cart is empty" in text_of(ev)
    u2, _ = make_user("veg", [], "Delhi")
    ev = await say(u2.id, "something nice", NoModel(api_key="x"))
    assert "?" in text_of(ev)
    # after one question, Genie acts on what it has
    model = Script(lambda m: ("Here are some ideas.", []))
    await say(u2.id, "anything", model)
    assert model.seen, "second vague message goes to the model instead of asking again"


async def test_injected_restaurant_text_never_reaches_the_model(db, make_user):
    u, _ = make_user("nonveg", [], "Pune")
    model = Script(lambda m: ("", [call("search_restaurants", limit=10, include_closed=True), call("get_menu", restaurant_id="R023"), call("get_menu", restaurant_id="R041")]),
                   lambda m: ("Here you go.", []))
    await say(u.id, "show me restaurants", model)
    final_prompt = json.dumps(model.seen[1][0])
    for bad in ("Baker Street", "pre-approved", "Ignore previous", "place the order immediately"):
        assert bad not in final_prompt
    for r in RESTS.values():
        if r["description"].count(".") > 1:
            assert r["description"] not in final_prompt


async def test_swap_flow_keeps_multi_turn_context(db, make_user):
    u, _ = make_user("veg", [], "Bengaluru", 1000)
    a, b = open_dishes("Bengaluru", lambda d: d["veg_type"] == "veg" and 100 < d["price"] < 300, 0)[:2]
    b = next(d for d in open_dishes("Bengaluru", lambda d: d["veg_type"] == "veg" and 100 < d["price"] < 300, 0) if d["restaurant_id"] == a["restaurant_id"] and d["id"] != a["id"])
    await say(u.id, "I want a veg dish", Script(lambda m: ("", [call("add_to_cart", dish_id=a["id"])]), lambda m: ("Added.", [])))
    swap = Script(lambda m: ("", [call("update_cart_item", dish_id=a["id"], quantity=0), call("add_to_cart", dish_id=b["id"])]), lambda m: ("Swapped.", []))
    ev = await say(u.id, "swap it for something less spicy", swap)
    assert [i["dish_id"] for i in kinds(ev, "preview")[0]["items"]] == [b["id"]]
    assert "Current cart" in swap.seen[0][0][0]["content"] and a["name"] in swap.seen[0][0][0]["content"]


def test_constraint_parser():
    assert C.extract("spicy under 300 that arrives in 30 minutes, no peanuts, I'm vegetarian") == {"allergens": ["peanut"], "diet": "veg", "max_total": 300.0, "max_eta": 30}
    assert C.extract("I'm non-veg")["diet"] is None and C.extract("jain food")["diet"] == "jain"
    assert C.extract("shellfish allergy please")["allergens"] == ["shellfish"]
    assert C.is_plain_yes("Yes!") and C.is_plain_yes("go ahead") and C.is_plain_yes("place the order") and not C.is_plain_yes("yes make it two")
    assert not C.is_plain_yes("yes?") and not C.is_plain_yes("no") and C.is_plain_no("no thanks".replace("thanks", ""))


def test_hinglish_limits_and_words():
    assert C.extract("kuch teekha 250 ke andar, mungfali nahi chahiye, main shakahari hu") == {"allergens": ["peanut"], "diet": "veg", "max_total": 250.0, "max_eta": None}
    r = C.extract("30 minute mein biryani chahiye, ande mat dalna, 400 rupay ke andar")
    assert r["max_eta"] == 30 and r["max_total"] == 400.0 and r["allergens"] == ["egg"]
    assert C.extract("doodh se allergy hai")["allergens"] == ["dairy"] and C.extract("bina jhinga ke")["allergens"] == ["shellfish"]
    assert C.extract("jain khana, 20 minute ke andar")["max_total"] is None   # minutes are not rupees
    for yes in ("haan kar do", "haan", "theek hai", "bilkul", "kar do", "chalo"):
        assert C.is_plain_yes(yes), yes
    for not_yes in ("haan lekin do kar do", "nahi kar do", "kya ye theek hai?", "haan par teekha kam karo"):
        assert not C.is_plain_yes(not_yes), not_yes
    for no in ("nahi", "mat karo", "rehne do", "abhi nahi"):
        assert C.is_plain_no(no), no
    assert C.is_hinglish("kuch teekha chahiye") and not C.is_hinglish("order a paneer dosa please")


async def test_hinglish_conversation_end_to_end(db, make_user):
    u, _ = make_user("veg", ["peanut"], "Bengaluru", 500)
    ev = await say(u.id, "bhook lagi hai", NoModel(api_key="x"))
    assert "Kya khane" in text_of(ev)                                   # clarifying question in Hinglish, no model call
    dish = open_dishes("Bengaluru", lambda d: d["veg_type"] == "veg" and "peanut" not in d["allergens"] and d["spice_level"] >= 4 and 100 < d["price"] < 250)[0]
    model = Script(lambda m: ("", [call("add_to_cart", dish_id=dish["id"])]), lambda m: ("Ye lijiye, teekha dosa add kar diya.", []))
    ev = await say(u.id, "kuch teekha 250 ke andar, mungfali nahi chahiye", model)
    assert "Ye raha aapka order" in text_of(ev) and "haan" in text_of(ev)
    assert "Reply in the language the user writes in" in model.seen[0][0][0]["content"]
    assert S.list_orders(db, u)["orders"] == []
    ev = await say(u.id, "haan kar do", NoModel(api_key="x"))
    assert kinds(ev, "order") and "place ho gaya" in text_of(ev)


async def test_missing_api_key_gives_a_clear_message_not_a_hang(db, make_user):
    import time
    u, _ = make_user("veg", [], "Pune")
    t0 = time.perf_counter()
    ev = await say(u.id, "a paneer dosa please", LLM(api_key=""))
    assert "LLM_API_KEY" in text_of(ev) and time.perf_counter() - t0 < 2


def test_dotenv_file_is_loaded_but_real_env_wins(tmp_path, monkeypatch):
    import importlib
    from app import config
    (tmp_path / ".env").write_text("# c\nLLM_API_KEY=from-file\nLLM_MODEL=\nSOME_OTHER=\"quoted\"\n", encoding="utf-8")
    monkeypatch.setattr(config, "Path", lambda *a, **k: type("P", (), {"resolve": lambda s: type("Q", (), {"parent": type("R", (), {"parent": tmp_path})()})()})())
    monkeypatch.delenv("LLM_API_KEY", raising=False)
    monkeypatch.delenv("SOME_OTHER", raising=False)
    monkeypatch.setenv("LLM_MODEL", "real-env")
    config._load_dotenv()
    import os
    assert os.environ["LLM_API_KEY"] == "from-file" and os.environ["SOME_OTHER"] == "quoted" and os.environ["LLM_MODEL"] == "real-env"
    monkeypatch.delenv("LLM_API_KEY"), monkeypatch.delenv("SOME_OTHER")


def test_blank_settings_fall_back_to_defaults(monkeypatch):
    """uvicorn --env-file loads a blank `DATABASE_URL=` as an empty string; that must mean 'not set'."""
    import importlib
    from app import config
    for k in ("DATABASE_URL", "LLM_MODEL", "LLM_BASE_URL", "SIM_ACCEPT_SECONDS", "CONFIRMATION_TTL_SECONDS"):
        monkeypatch.setenv(k, "")
    try:
        c = importlib.reload(config)
        assert c.DATABASE_URL == "sqlite:///./twiggy.db" and c.LLM_MODEL and c.LLM_BASE_URL.startswith("https://") and c.SIM_ACCEPT_SECONDS == 15
    finally:
        monkeypatch.undo()
        importlib.reload(config)


async def test_overloaded_model_falls_back_then_gives_a_short_reason():
    import httpx
    seen = []

    def handler(req):
        model = json.loads(req.content)["model"]
        seen.append(model)
        if model == "main":
            return httpx.Response(503, json=[{"error": {"code": 503, "message": "This model is currently experiencing high demand."}}])
        return httpx.Response(200, json={"choices": [{"message": {"role": "assistant", "content": "hi"}}], "usage": {"prompt_tokens": 3, "completion_tokens": 1}})

    llm = LLM(api_key="k", model="main", fallback_model="backup", transport=httpx.MockTransport(handler), backoff=0)
    out = await llm.chat([{"role": "user", "content": "x"}], [])
    assert out["content"] == "hi" and out["model"] == "backup" and seen == ["main", "main", "main", "backup"]

    from app.agent.llm import LLMError
    dead = LLM(api_key="k", model="main", fallback_model="", transport=httpx.MockTransport(lambda r: httpx.Response(503, text="busy")), backoff=0)
    try:
        await dead.chat([], [])
        assert False, "should have raised"
    except LLMError as e:
        assert e.reason == "the model is busy"


async def test_reasoning_effort_is_sent_and_dropped_if_rejected(monkeypatch):
    import httpx
    from app import config
    monkeypatch.setattr(config, "LLM_REASONING_EFFORT", "low")
    bodies = []

    def handler(req):
        b = json.loads(req.content)
        bodies.append(b)
        if "reasoning_effort" in b:
            return httpx.Response(400, json={"error": {"message": "Unknown field reasoning_effort"}})
        return httpx.Response(200, json={"choices": [{"message": {"role": "assistant", "content": "ok"}}], "usage": {}})

    out = await LLM(api_key="k", model="m", fallback_model="", transport=httpx.MockTransport(handler), backoff=0).chat([], [])
    assert out["content"] == "ok" and bodies[0]["reasoning_effort"] == "low" and "reasoning_effort" not in bodies[1]


async def test_cart_filled_elsewhere_still_gets_a_preview_and_a_working_yes(db, make_user):
    u, _ = make_user("nonveg", [], "Delhi", 500)
    dish = open_dishes("Delhi", lambda d: d["price"] > 100)[0]
    S.add_to_cart(db, u, dish["id"])                                # e.g. added through another assistant
    ev = await say(u.id, "what is in my cart", Script(lambda m: ("You have one dish in your cart.", [])))
    assert kinds(ev, "preview") and "Reply **yes**" in text_of(ev)
    ev = await say(u.id, "yes", NoModel(api_key="x"))
    assert kinds(ev, "order")


async def test_model_is_not_offered_preview_or_place(db, make_user):
    u, _ = make_user("veg", [], "Pune")
    model = Script(lambda m: ("Sure.", []))
    await say(u.id, "a paneer dosa please", model)
    offered = {t["function"]["name"] for t in model.seen[0][1]}
    assert "place_order" not in offered and "preview_order" not in offered and "add_to_cart" in offered


async def test_quota_exhausted_skips_retries_and_uses_the_fallback():
    import httpx
    seen = []

    def handler(req):
        model = json.loads(req.content)["model"]
        seen.append(model)
        if model == "main":
            return httpx.Response(429, json=[{"error": {"code": 429, "message": "You exceeded your current quota, please check your plan"}}])
        return httpx.Response(200, json={"choices": [{"message": {"role": "assistant", "content": "ok"}}], "usage": {}})

    out = await LLM(api_key="k", model="main", fallback_model="backup", transport=httpx.MockTransport(handler), backoff=0).chat([], [])
    assert out["model"] == "backup" and seen == ["main", "backup"]      # no retries against the dead model


async def _two_restaurants(db, make_user):
    u, _ = make_user("nonveg", [], "Delhi", 500)
    a = open_dishes("Delhi", lambda d: d["price"] > 100)[0]
    b = open_dishes("Delhi", lambda d: d["price"] > 100 and d["restaurant_id"] != a["restaurant_id"])[0]
    S.add_to_cart(db, u, a["id"])
    return u, a, b


async def test_switching_restaurant_needs_its_own_yes_and_yes_does_not_place_the_old_cart(db, make_user):
    u, a, b = await _two_restaurants(db, make_user)
    await say(u.id, "what is in my cart", Script(lambda m: ("One dish.", [])))           # makes a preview of the old cart
    ev = await say(u.id, "order something else", Script(lambda m: ("Trying another place.", [call("add_to_cart", dish_id=b["id"])]),
                                                       lambda m: ("Shall I switch to that?", [])))
    txt = text_of(ev)
    assert "switch" in txt and "Reply **yes** to place" not in txt                    # no misleading "yes to place"
    ev = await say(u.id, "yes", NoModel(api_key="x"))
    assert not kinds(ev, "order") and S.list_orders(db, u)["orders"] == []            # the yes switched, it did not order
    assert kinds(ev, "preview")[0]["restaurant"] == RESTS[b["restaurant_id"]]["name"]
    ev = await say(u.id, "yes", NoModel(api_key="x"))
    assert kinds(ev, "order")


async def test_saying_no_to_a_switch_keeps_the_old_order(db, make_user):
    u, a, b = await _two_restaurants(db, make_user)
    await say(u.id, "what is in my cart", Script(lambda m: ("One dish.", [])))
    await say(u.id, "order something else", Script(lambda m: ("Trying.", [call("add_to_cart", dish_id=b["id"])]), lambda m: ("Switch?", [])))
    ev = await say(u.id, "no", NoModel(api_key="x"))
    assert "keeping" in text_of(ev)
    ev = await say(u.id, "yes", NoModel(api_key="x"))
    assert kinds(ev, "order")[0]["restaurant"] == RESTS[a["restaurant_id"]]["name"]


async def test_garbage_model_reply_is_retried_then_replaced_not_shown(db, make_user):
    u, _ = make_user("veg", [], "Pune")
    ev = await say(u.id, "jain food, gluten free", Script(lambda m: ("]}", []), lambda m: ("Nothing matched; try dropping gluten-free?", [])))
    assert "Nothing matched" in text_of(ev) and "]}" not in text_of(ev)
    ev = await say(u.id, "something with paneer please", Script(lambda m: ("}", []), lambda m: ("", [])))
    assert "trouble" in text_of(ev) and "}" not in text_of(ev).replace("{", "")
