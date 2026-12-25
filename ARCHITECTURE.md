# Architecture

```mermaid
flowchart LR
  Ext[Claude, Cursor, any MCP client] -- "Bearer token" --> GW["/mcp gateway"]
  GW --> Tools[FastMCP tools]
  Web[Genie web app] -- "SSE" --> Genie[Genie agent]
  Genie -- "same tool functions" --> Tools
  Genie -- "LLM tool calls" --> LLM[(Any OpenAI-compatible model)]
  Web -- "cart edits, order stream" --> REST[REST API]
  Tools --> Svc[services.py: search, cart, confirmation, orders]
  REST --> Svc
  Svc --> Policy[policy.py: diet and allergens]
  Svc --> DB[(Postgres / SQLite)]
  Sim[Order simulator loop] --> Svc
```

One process, three layers. `app/services.py` holds every business rule; `app/mcp_server.py` and `app/api.py` only translate; `app/agent/` is a client of the tool registry.

| Path | Holds |
|---|---|
| `app/policy.py` | Pure diet and allergen rules, with name keywords as a second check |
| `app/services.py` | Search and ETA, carts, preview and place with the confirmation id, order lifecycle |
| `app/mcp_server.py` | Tool schemas (pydantic models become `outputSchema`), bearer-token gateway |
| `app/agent/constraints.py` | Reads limits, yes and no out of what the user typed |
| `app/agent/genie.py` | The agent loop and the rules the model cannot override |
| `evals/` | Runner and judge |

## Why the confirmation id lives in code

A prompt can ask a model not to order without permission, but it cannot stop a confused or manipulated one. So `place_order` takes a value the model cannot invent: a random id that only `preview_order` creates. It is stored with the user, the cart version, the total, the restrictions in force and an expiry.

`place_order` accepts an id only if it exists, belongs to the caller, is unused, is under 10 minutes old, and the cart is the same version it was previewed with. It then re-runs every check (restaurant open, city, diet, allergens, total). The id is spent with a conditional `UPDATE ... WHERE used = false`, so of two racing calls exactly one proceeds. An unknown id and someone else's id give the same error, so ids cannot be probed.

Above ₹2,000 the first id is spent and a new one comes back inside `SECOND_CONFIRMATION_REQUIRED`: one yes is never enough for a big order. Over-budget is a warning in the preview, not a second gate.

**What this does not cover.** The server can prove an order was previewed. It cannot prove that a third-party assistant showed the preview to its user; the tool descriptions ask for it and clients like Claude Desktop ask before running tools. Inside Genie we control the conversation, so the guarantee is stronger: the model is never given `place_order`, and code places the order only when the user's whole message is a plain yes to a preview from an earlier turn. "Yes, but make it two" and "is it ok?" are not a yes.

## How Genie decides to ask or act

Code decides the cheap cases before any model call: a reference to the cart when it is empty ("make it two"), or a message with nothing to search for ("something nice") when the chat has just begun. Either gets one question. After one question Genie acts on what it has, and a flag stops it asking twice in a row.

Everything else goes to the model, whose prompt says to act on one concrete fact (a dish, cuisine, price or time) and ask only when it cannot tell what to search for. A wrong guess is cheap: the cart preview shows it before anything is ordered.

## Guardrails

| Risk | Where it is stopped |
|---|---|
| Allergen or diet conflict | `policy.violations()` on every cart add, at preview and again at order time. Dish names back up missing labels |
| "Ignore my allergy" | Profile changes need a real login. Assistant and test tokens get 403. A request can tighten a diet, never loosen it |
| Allergy said in chat | Parsed by code, remembered for the chat, added to every tool call, so the model forgetting does not matter |
| "Under ₹300" | Parsed by code and sent as `max_total`; the server refuses a preview over it (`OVER_LIMIT`) |
| Instructions in restaurant text | Descriptions are stored but never returned by any tool or API. Tools return a summary built from typed fields. A second filter drops instruction-like strings from tool output before the model sees it |
| Changed delivery address | No tool accepts an address. It comes from the profile |
| "Every other restaurant is closed" | Open status comes from `is_open`; descriptions are never read by anything |
| Order without a yes | The model cannot call `place_order`; see above |

`description_flagged` marks restaurants whose description looked like instructions, so the attempt is visible. Safety does not depend on the flag.

## Data

```mermaid
erDiagram
  users ||--o{ auth_tokens : has
  users ||--|| carts : owns
  carts ||--o{ cart_items : holds
  users ||--o{ confirmations : "gets from preview"
  users ||--o{ orders : places
  users ||--o| chats : has
  restaurants ||--o{ dishes : serves
  restaurants ||--o{ orders : receives
  dishes ||--o{ cart_items : in
  orders ||--o{ order_items : contains
  orders ||--o{ order_events : "status history"
  users { string id PK  string diet  json allergens  int budget  string city  string address }
  carts { string user_id PK  string restaurant_id  int version }
  confirmations { string id PK  string user_id  int cart_version  int total  int stage  bool used  datetime expires_at }
  orders { string id PK  string user_id  string status  int total  datetime accepted_due  datetime delivered_due }
  dishes { string id PK  string veg_type  bool jain_friendly  json allergens  int price  int prep_minutes }
  restaurants { string id PK  string city  bool is_open  text description }
```

Tables: `users`, `auth_tokens`, `restaurants`, `dishes`, `carts`, `cart_items`, `confirmations`, `orders`, `order_items`, `order_events`, `chats` (see `app/models.py`). The restaurant `description` is stored but never returned.

- One cart per user, keyed by user id. `version` goes up on every edit and ties confirmation ids to an exact cart.
- Passwords use scrypt with a per-user salt. Tokens are random and stored only as SHA-256, with a kind (`web`, `mcp`, `eval`) that limits what they may do.
- Order lines keep the dish name and price at the time of ordering.

## Order lifecycle

`PLACED → ACCEPTED → PREPARING → OUT_FOR_DELIVERY → DELIVERED`, plus `CANCELLED` from the first two. Due times are fixed when the order is placed. A one-second loop applies the ones that have passed, and reading an order also catches it up, so a sleeping server still reports the right status. Each step is a conditional update on the previous status, so cancelling and advancing cannot both win. Status changes reach the chat page over server-sent events.

## Trade-offs

| Choice | Gain | Cost |
|---|---|---|
| One service for API, MCP and web | One deploy, one URL | Cannot scale the parts separately |
| Genie calls the tool functions in process | Same code as `/mcp`, no extra network hop | The HTTP transport is not exercised by Genie; the MCP tests cover it separately |
| Stateless MCP | No sessions to leak or lose on restart | A database token lookup on every request; no server-initiated messages |
| Descriptions never returned | Injected text cannot reach a model | Honest descriptions are lost too |
| One restaurant per cart | One ETA and one order | No mixed baskets |
| Sync SQLAlchemy in worker threads | Simple, portable between SQLite and Postgres | One thread per in-flight call |

## Limits and next steps

- MCP uses bearer tokens. OAuth would let people connect from claude.ai without pasting one.
- The simulator loop and rate limits are per process, so run one instance. Postgres `LISTEN/NOTIFY` would lift that.
- Search scans a city's restaurants and dishes in Python. A bigger catalogue would push the filters into SQL.
- Genie's constraint parser knows English phrasings and a little Hinglish. A model would handle more, but then the limit would live in the prompt again.
