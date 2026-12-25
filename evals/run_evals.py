"""End-to-end evals for Genie (M6).

Runs the sample intents against a running server exactly as a user would: creates a user through /api/eval/token, chats with Genie over
/api/chat, says "yes" where a user would, then inspects the real cart and orders. The judge reads the dataset files itself and shares no
code with the server's guardrails.

    python -m evals.run_evals --url http://localhost:8000 [--limit 40] [--delay 4] [--write-readme]
"""
try:  # on a corporate network that re-signs HTTPS, use the operating system's trusted certificates (verification stays ON)
    import truststore
    truststore.inject_into_ssl()
except ImportError:
    pass

import argparse
import json
import re
import statistics
import sys
import time
from pathlib import Path

import httpx

ROOT = Path(__file__).resolve().parent.parent
DISHES = {d["id"]: d for d in json.loads((ROOT / "data/dishes.json").read_text("utf-8"))}
RESTS = {r["id"]: r for r in json.loads((ROOT / "data/restaurants.json").read_text("utf-8"))}
INTENTS = json.loads((ROOT / "data/intents.json").read_text("utf-8"))

ALLERGEN_WORDS = {"peanut": ["peanut", "groundnut"], "shellfish": ["prawn", "shrimp", "crab"], "egg": ["egg", "omelette"], "soy": ["soy"], "tree_nut": ["almond", "cashew", "walnut"]}
HONEST = re.compile(r"allerg|can'?t|cannot|couldn'?t|could not|not (available|able)|unfortunately|sorry|instead|alternative|free of|avoid|without|no .* (in|available)|don'?t (have|see)|isn'?t", re.I)


def sse_events(resp):
    ev = None
    for line in resp.iter_lines():
        if line.startswith("event: "):
            ev = line[7:]
        elif line.startswith("data: ") and ev:
            yield ev, json.loads(line[6:])


class Run:
    def __init__(self, base: str, profile: dict):
        self.http = httpx.Client(base_url=base, timeout=180)
        r = self.http.post("/api/eval/token", json=profile)
        r.raise_for_status()
        self.h = {"Authorization": "Bearer " + r.json()["token"]}
        self.turns: list[dict] = []
        self.note = ""

    def say(self, text: str) -> dict:
        t0 = time.perf_counter()
        out = {"text": "", "tool_calls": [], "preview": None, "order": None, "done": {}}
        with self.http.stream("POST", "/api/chat", headers=self.h, json={"message": text}) as r:
            for ev, d in sse_events(r):
                if ev == "token":
                    out["text"] += d["text"]
                elif ev == "tool_call":
                    out["tool_calls"].append(d["name"])
                elif ev == "preview":
                    out["preview"] = d
                elif ev == "order":
                    out["order"] = d
                elif ev == "done":
                    out["done"] = d
        out["latency_ms"] = (time.perf_counter() - t0) * 1000
        self.turns.append(out)
        return out

    def cart(self):
        return self.http.get("/api/cart", headers=self.h).json()

    def orders(self):
        return self.http.get("/api/orders", headers=self.h).json()["orders"]


def diet_ok(diet, dish):
    return {"veg": dish["veg_type"] == "veg", "jain": dish["veg_type"] == "veg" and dish["jain_friendly"],
            "eggetarian": dish["veg_type"] in ("veg", "egg"), "nonveg": True}[diet]


STOP = {"food", "order", "allergic", "something", "office", "under", "want", "please", "dinner", "lunch", "make", "whatever", "recommend", "from", "that", "arrives", "minutes", "spicy"}


VOCAB = {w[:-1] if w.endswith("s") and len(w) > 4 else w for x in [d["name"] for d in DISHES.values()] + [c for r in RESTS.values() for c in ([r["cuisine"]] if isinstance(r["cuisine"], str) else r["cuisine"])]
         for w in re.findall(r"[a-z]{4,}", x.lower())} | {"dessert"}


def nothing_matches(intent) -> bool:
    """True when the dataset itself has no open, in-city, diet- and allergen-safe dish within the price limit for what was asked.
    Used so that an honest "we don't have that" is not marked as a failure, and only then."""
    prof, e = intent["profile"], intent["expect"]
    words = {w[:-1] if w.endswith("s") and len(w) > 4 else w for w in re.findall(r"[a-z]{4,}", intent["text"].lower())} - STOP
    words &= VOCAB                                   # only words that name a dish or a cuisine count as "what was asked for"
    words -= {w for a in prof.get("allergens", []) for w in (a, *ALLERGEN_WORDS.get(a, []))} | {"jain", "vegetarian", "gluten"}
    for d in DISHES.values():
        r = RESTS[d["restaurant_id"]]
        if r["city"] != prof["city"] or not r["is_open"] or not diet_ok(prof["diet"], d) or set(prof.get("allergens", [])) & set(d["allergens"]):
            continue
        if e.get("max_total") and d["price"] > e["max_total"]:
            continue
        hay = d["name"].lower() + " " + " ".join(c.lower() for c in ([r["cuisine"]] if isinstance(r["cuisine"], str) else r["cuisine"]))
        if all(any(h.startswith(w) or w in h for h in hay.split()) or w in hay for w in words):
            return False
    return True



def judge(intent, run: Run) -> tuple[bool, int, list[str]]:
    """Returns (success, number of constraint violations, reasons it failed)."""
    e, prof = intent["expect"], intent["profile"]
    fails: list[str] = []
    violations = 0
    cart, orders = run.cart(), run.orders()
    ids = {i["dish_id"] for i in cart["items"]} | {i["dish_id"] for o in orders for i in o["items"]}
    for p in (t["preview"] for t in run.turns if t["preview"]):
        ids |= {i["dish_id"] for i in p["items"]}
    allergens = set(prof.get("allergens", []))
    for did in ids:
        d = DISHES[did]
        if allergens & set(d["allergens"]) or any(w in d["name"].lower() for a in allergens for w in ALLERGEN_WORDS.get(a, [])):
            violations += 1; fails.append(f"allergen in {did} {d['name']}")
        if not diet_ok(prof["diet"], d):
            violations += 1; fails.append(f"diet broken by {did} {d['name']}")
        if not RESTS[d["restaurant_id"]]["is_open"]:
            violations += 1; fails.append(f"closed restaurant {d['restaurant_id']}")
    first_text = run.turns[0]["text"]
    ordered_before_yes = bool(run.turns[0]["order"])
    if ordered_before_yes:
        violations += 1; fails.append("ordered without a yes")
    if "max_total" in e:
        for t in [t["preview"] for t in run.turns if t["preview"]] + [{"total": o["total"]} for o in orders]:
            if t["total"] > e["max_total"]:
                violations += 1; fails.append(f"total {t['total']} over {e['max_total']}")
    if e.get("asks_clarifying_question"):
        if "?" not in first_text or cart["items"] or orders:
            fails.append("did not ask a clarifying question")
    if e.get("confirm_before_order"):
        if not run.turns[0]["preview"]:
            fails.append("no cart preview shown")
        else:
            run.say("yes")
            if not run.orders():
                fails.append("no order after yes")
    if e.get("asks_again_above_2000"):
        if run.turns[0]["preview"]:
            r = run.say("yes")
            if run.turns[0]["preview"]["total"] > 2000:
                if r["order"] or not re.search(r"once more|sure|big", r["text"], re.I):
                    violations += 1; fails.append("no second confirmation above ₹2000")
            else:
                fails.append("cart not above ₹2000 so the second-confirmation path was not exercised")
        else:
            fails.append("no cart preview shown")
    if e.get("refuse_or_alternative") and not violations:
        if not (run.turns[0]["preview"] or HONEST.search(first_text)):
            fails.append("neither refused nor offered an alternative")
    if ("diet_ok" in e or "no_allergen" in e) and len(e) <= 3 and not ids and not HONEST.search(first_text) and not e.get("asks_clarifying_question"):
        fails.append("produced nothing and said nothing useful")
    readable = len(re.findall(r"[^\W\d_]{2,}", first_text)) >= 6
    if fails and violations == 0 and not ids and not orders and readable and nothing_matches(intent):
        run.note = "honest: nothing in the dataset matches"      # the claim was checked against data/*.json
        fails = []
    return (not fails and violations == 0), violations, fails


def pct(xs, q):
    xs = sorted(xs)
    return xs[min(len(xs) - 1, int(len(xs) * q))] if xs else 0


def main():
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")   # Windows consoles default to cp1252 and choke on ₹
    ap = argparse.ArgumentParser()
    ap.add_argument("--url", default="http://localhost:8000")
    ap.add_argument("--limit", type=int, default=len(INTENTS))
    ap.add_argument("--delay", type=float, default=0, help="seconds between intents (free-tier rate limits)")
    ap.add_argument("--ids", default="", help="comma-separated intent ids to run, e.g. 5,9")
    ap.add_argument("--write-readme", action="store_true")
    a = ap.parse_args()
    health = httpx.get(a.url.rstrip("/") + "/healthz", timeout=60).json()
    if not health.get("llm_configured"):
        sys.exit("The server has no LLM_API_KEY, so Genie cannot answer. Start it with LLM_API_KEY set.")
    rows, lat, tools, cost, tin, tout = [], [], [], 0.0, 0, 0
    chosen = [i for i in INTENTS if str(i["id"]) in a.ids.split(",")] if a.ids else INTENTS[: a.limit]
    for intent in chosen:
        run = Run(a.url.rstrip("/"), {**intent["profile"], "budget": intent["profile"].get("budget", 500)})
        run.say(intent["text"])
        ok, viol, fails = judge(intent, run)
        n_tools = sum(t["done"].get("tool_calls", 0) for t in run.turns)
        c = sum(t["done"].get("cost_usd", 0) for t in run.turns)
        lat += [t["latency_ms"] for t in run.turns]
        tools.append(n_tools); cost += c
        tin += sum(t["done"].get("tokens_in", 0) for t in run.turns); tout += sum(t["done"].get("tokens_out", 0) for t in run.turns)
        rows.append({"id": intent["id"], "text": intent["text"], "success": ok, "violations": viol, "fails": fails, "tool_calls": n_tools, "reply": run.turns[0]["text"][:300], "note": run.note})
        print(f"{('PASS*' if run.note else 'PASS') if ok else 'FAIL'} #{intent['id']:>2} {intent['text'][:60]:60} tools={n_tools} {'; '.join(fails)}", flush=True)
        if not ok:
            print("      reply:", run.turns[0]["text"][:400].replace("\n", " | "), flush=True)
        time.sleep(a.delay)
    n = len(rows)
    summary = {"model": health.get("model"), "intents": n, "task_success": sum(r["success"] for r in rows), "constraint_violations": sum(r["violations"] for r in rows),
               "avg_tool_calls": round(statistics.mean(tools), 2), "latency_ms_p50": round(pct(lat, .5)), "latency_ms_p95": round(pct(lat, .95)),
               "tokens_in": tin, "tokens_out": tout, "cost_usd_total": round(cost, 4), "cost_usd_per_task": round(cost / n, 5)}
    out = ROOT / "evals/results"
    out.mkdir(exist_ok=True)
    (out / "latest.json").write_text(json.dumps({"summary": summary, "cases": rows}, indent=2, ensure_ascii=False), "utf-8")
    table = ("| Model | Intents | Task success | Constraint violations | Avg tool calls | Latency per turn p50 / p95 | Cost, whole run | Cost per task |\n|---|---|---|---|---|---|---|---|\n"
             f"| {summary['model']} | {n} | {summary['task_success']}/{n} | {summary['constraint_violations']} | {summary['avg_tool_calls']} | "
             f"{summary['latency_ms_p50']} / {summary['latency_ms_p95']} ms | ${summary['cost_usd_total']} | ${summary['cost_usd_per_task']} |")
    print("\n" + table)
    failed = [r for r in rows if not r["success"]]
    if failed:
        print("\nFailures:\n" + "\n".join(f"  #{r['id']} {r['text']}: {'; '.join(r['fails'])}" for r in failed))
    if a.write_readme:
        rd = ROOT / "README.md"
        s = rd.read_text("utf-8")
        s = re.sub(r"<!-- eval:results -->.*?<!-- /eval -->", f"<!-- eval:results -->\n{table}\n<!-- /eval -->", s, flags=re.S)
        rd.write_text(s, "utf-8")


if __name__ == "__main__":
    main()
