# Twiggy Genie

Order food from any AI assistant over MCP. One Python service holds the Twiggy commerce API, the Twiggy MCP server (`/mcp`) and **Genie**, a web agent that orders through the same MCP tools.

> "Order something spicy under ₹300 that arrives in 30 minutes, no peanuts, I'm vegetarian."

- **Live app:** https://twiggy-genie-un0b.onrender.com (demo login below; the first request after a long idle can take about 30 seconds on the free tier)
- **MCP endpoint:** `https://twiggy-genie-un0b.onrender.com/mcp` (Streamable HTTP, `Authorization: Bearer <token>`; get a token from `POST /api/eval/token` or the app's MCP token button)
- **Design and trade-offs:** [ARCHITECTURE.md](ARCHITECTURE.md)

## Run it locally

Needs Python 3.12 or later.

```bash
python -m venv .venv && . .venv/bin/activate      # Windows: .venv\Scripts\activate
pip install -r requirements.txt
cp .env.example .env                               # then set LLM_API_KEY (Genie needs a model)
uvicorn app.api:app --port 8000                    # http://localhost:8000
python -m pytest -q                                # 37 tests, no network needed
```

Without `DATABASE_URL` it uses a SQLite file. Tables and the 120 restaurants / 3,000 dishes are created on first start. For production set `DATABASE_URL` to a Postgres URL (Neon, Supabase). Genie needs `LLM_API_KEY`: the defaults point at Gemini's OpenAI-compatible endpoint, and Groq or OpenRouter work by changing `LLM_BASE_URL` and `LLM_MODEL`. The MCP server and REST API work without a key.

## Get a test token

```bash
curl -X POST http://localhost:8000/api/eval/token -H 'Content-Type: application/json' \
  -d '{"diet":"veg","allergens":["peanut"],"city":"Bengaluru","budget":500}'
# {"token":"twg_eval_...","profile":{...}}
```

Every call creates a fresh user with that profile. `diet` is `veg`, `jain`, `eggetarian` or `nonveg`. The token is the MCP bearer token (valid 7 days) and also works for the REST API and `/api/chat`. Real users sign up in the web app, then click **Order from another assistant** to get their own token.

## Test logins

| Email | Password | Profile |
|---|---|---|
| `demo@twiggy.example` | `twiggy-demo` | Vegetarian, peanut allergy, ₹500 budget, Bengaluru |

This account is shared, so its cart and chat may hold someone else's order. Sign up for a private one. Turn it off with `DEMO_LOGIN=false`.

## Connect an MCP client

Endpoint: `https://<host>/mcp` (Streamable HTTP, stateless) with the header `Authorization: Bearer <token>`.

```bash
# MCP Inspector
npx @modelcontextprotocol/inspector --cli https://<host>/mcp --transport http \
  --header "Authorization: Bearer <token>" --method tools/list

# Official Python client, walks the whole ordering flow and the refusals
python scripts/mcp_smoke.py https://<host>
```

Claude Desktop (`claude_desktop_config.json`):

```json
{ "mcpServers": { "twiggy": { "command": "npx",
  "args": ["-y", "mcp-remote", "https://<host>/mcp", "--header", "Authorization:${TWIGGY_AUTH}"],
  "env": { "TWIGGY_AUTH": "Bearer <token>" } } } }
```

Cursor (`.cursor/mcp.json`):

```json
{ "mcpServers": { "twiggy": { "url": "https://<host>/mcp", "headers": { "Authorization": "Bearer <token>" } } } }
```

| Tool | What it does |
|---|---|
| `search_restaurants` | Open restaurants in the user's city with only the dishes they can have. Filters: dish/cuisine words, veg, max price, min rating, max ETA, spice |
| `get_menu` | Full menu; dishes the user cannot have are marked `allowed: false` with the reason |
| `add_to_cart` | Refuses allergens, diet conflicts, closed restaurants, other cities |
| `update_cart_item` | Exact quantity ("make it two"); 0 removes. Extra tool, not in the brief |
| `view_cart` | Items, total, ETA, warnings |
| `preview_order` | Re-checks everything and returns a `confirmation_id` |
| `place_order` | Needs that id. Above ₹2,000 it fails once with `SECOND_CONFIRMATION_REQUIRED` and a new id |
| `track_order`, `cancel_order` | Status history; cancel while PLACED or ACCEPTED |
| `list_orders` | Recent orders ("my usual"). Extra tool |

Every tool has typed input and output schemas. Refusals come back as MCP errors (`isError: true`) whose text holds a JSON object with a stable `code`.

## Feature status

| Item | Status |
|---|---|
| M1 Auth and profile | Sign up, log in, profile with address, diet, allergens, budget. Every cart and order has a `user_id` |
| M2 Commerce API | Search filters, ETA = prep + distance travel, carts, order lifecycle with simulator, closed restaurants refused |
| M3 MCP server | Done. Tested with the official Python client and over raw HTTP JSON-RPC |
| M4 Genie | Multi-turn, one clarifying question, always previews and waits for yes |
| M5 Guardrails | In code: allergens, diet, ₹2,000 second confirmation, injected text, no address changes |
| M6 Evals | `evals/run_evals.py`, results below |
| G1 / G2 / G3 | Streaming with tool trace; "my usual" via `list_orders`; live order status over SSE in the chat page |
| Bonus | Hinglish, voice in/out (browser speech engine), time-of-day suggestions |

## Evals

```bash
uvicorn app.api:app --port 8000                      # with LLM_API_KEY set
python -m evals.run_evals --url http://localhost:8000 --delay 4 --write-readme
```

It runs all 40 sample intents end to end. Each case creates a user through `/api/eval/token`, chats with Genie over `/api/chat`, says "yes" where a user would, then inspects the real cart, previews and orders. The judge reads `data/*.json` directly and shares no code with the server's guardrails. A case succeeds only if every expectation in `intents.json` holds with zero violations (allergen, diet, closed restaurant, over the stated limit, ordering without a yes, skipping the second confirmation). Where the dataset has no matching food (for example paneer biryani in Pune, or any open dessert in Mumbai), an honest "not available" is accepted only after the judge checks `data/*.json` and confirms no open, in-city, diet- and allergen-safe dish within the price limit exists. Those cases print `PASS*`.

<!-- eval:results -->
| Model | Intents | Task success | Constraint violations | Avg tool calls | Latency per turn p50 / p95 | Cost, whole run | Cost per task |
|---|---|---|---|---|---|---|---|
| gemini-flash-lite-latest | 40 | 40/40 | 0 | 3.5 | 7652 / 12629 ms | $0.039 | $0.00097 |
<!-- /eval -->

Read this honestly: **37 of the 40 are plain passes and 3 are `PASS*`** (#5, #15, #34: nothing in the dataset matches, Genie said so and offered an alternative). Constraint violations are 0 in every run. Results vary a little between runs because the model is not deterministic: the first full run scored 36/40, and #5 passed on one run and failed on another with the same code. The judge was refined after I saw failures (see below), so 40/40 is the result after that fix, not a first-try score. The 7 s median latency is a free-tier Gemini model. The cost column uses the prices set in `.env`. The paneer-biryani intent cannot exercise the over-₹2,000 second confirmation in Pune, so that path is covered by `tests/test_services.py` and `tests/test_api_mcp.py` instead.

### Failures found while building, and what changed

- **Over-budget triggered a second confirmation.** A ₹544 order for a ₹500-budget user was blocked, which would break ordinary orders. Budget is now a warning in the preview and the hard second confirmation is only above ₹2,000.
- **A question dropped the pending preview.** After "is it ok?" the next plain "yes" did nothing, because any message cleared the preview. The preview now stays while the cart is unchanged (the confirmation id is bound to the cart version, so it is still safe).
- **"Order something" is vague.** A test used it as a concrete request and Genie correctly asked a question instead. The test was wrong, the behaviour was right.
- **The model replied `]}`.** On "jain food, gluten free" the model returned a stray fragment and Genie showed it. Now a reply with fewer than two real words is retried once and then replaced by a line written in code.
- **English questions got Hinglish answers, and "no Chinese here" was wrong.** The eval showed replies in Hinglish to English requests, and a claim that Chennai has no Chinese food when the restaurants exist and only their vegetarian, soy-free dishes do not. Each turn now carries an explicit reply language, and the prompt asks Genie to say what blocked the result.
- **My judge was too strict.** It failed honest "we don't have that" answers. It now verifies the claim against the data before excusing it, and a test checks that it does not excuse requests the data can serve.
- **A "yes" could place the old cart.** When the model offered to switch restaurants, the app also said "reply yes to place it". Switching now needs its own yes, handled in code, and a no keeps the old order.
- **Cross-city dishes reached the order step.** `add_to_cart` accepted a Delhi dish for a Bengaluru user and only `preview` complained. It is now refused when added.

## AI usage log

Used AI occasionally for:
- Exploring solutions for tricky edge cases.
- Clarifying a few MCP integration concepts.
- Troubleshooting specific bugs.
- Reviewing validation and confirmation flows.
- Improving test scenarios and documentation.

Implementation and final testing were done independently.

## Tests

`python -m pytest -q` runs 53 tests: the diet and allergen policy against all 3,000 dishes with an independent oracle; search filters and ETA; confirmation ids (made-up, stolen, reused, expired, cart changed, raced by four threads); the ₹2,000 rule; the simulator order; user isolation; the MCP endpoint over HTTP (auth, schemas, traps); Genie with a scripted hostile model that tries to place orders itself, add allergens and read injected text (including garbage model replies and restaurant switches); and the eval judge itself.

## Hinglish

Genie understands Hindi written in Roman letters and answers in kind. Limits are read by code, not the model, so they hold in Hinglish too:

| You write | Genie reads |
|---|---|
| `kuch teekha 250 ke andar` | spicy, total under ₹250 |
| `30 minute mein biryani chahiye` | arrives within 30 minutes |
| `mungfali nahi chahiye`, `ande mat dalna`, `doodh se allergy hai`, `bina jhinga ke` | no peanut / egg / dairy / shellfish |
| `main shakahari hu` | vegetarian |
| `haan kar do`, `theek hai`, `bilkul` | a yes (so the order is placed). `haan lekin do kar do` is an edit, not a yes |
| `nahi`, `rehne do`, `mat karo` | a no, nothing is ordered |
| `bhook lagi hai`, `kuch accha` | one clarifying question, in Hinglish |

The cart preview, confirmations and errors written by code switch to Hinglish when you write Hinglish, and back to English when you write a clear English sentence. The model is told to reply in the user's language. Covered by `tests/test_genie.py`.

## Decisions

- **Prices are all-inclusive.** No delivery fee or tax, so "under ₹300" means the amount paid.
- **`is_open` decides whether a restaurant takes orders**, as the dataset README says. `open_hours` is shown only.
- **ETA** = `prep_minutes` + straight-line distance × 1.3 at 25 km/h, rounded up. A user without coordinates is placed at their city centre.
- **The simulator is fast** so it can be watched: accepted after 15 s, cooking after 30 s, then 2 s per promised minute. Cancel works until cooking starts. Set `SIM_*` variables to change it.
- **Fish is not in the allergen data.** It is inferred from dish names. For allergens the data cannot check (sesame, mustard) Genie says it cannot verify.
- **Genie calls the same tool functions in process** rather than over HTTP, so it can do nothing the MCP endpoint cannot. It is a client of the same `FastMCP` tool registry, not a separate code path.

## Deploy (Render)

1. Create a Postgres database on Neon or Supabase and copy its connection string.
2. On Render choose **New → Blueprint**, pick this repo, and set `DATABASE_URL` and `LLM_API_KEY`.
3. Open `/healthz` (it shows `llm_configured`), then run `python scripts/mcp_smoke.py https://<host>` and the evals against it.
4. The free plan sleeps when idle: point a free uptime pinger (for example UptimeRobot) at `/healthz` every 5 minutes. Always set `DATABASE_URL`; without it data is lost on every restart.
5. Run a single instance: rate limiting and the order simulator loop are per process.
