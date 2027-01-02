# LanguageCRM Backend

FastAPI + SQLAlchemy + SQLite backend for LanguageCRM.

## Local Run

```bash
cd backend
uv sync --extra dev
uv run uvicorn app.main:app --reload --port 8000 --env-file ../.env
```

## NLP & Intent Parsing (`POST /api/command`)

Incoming English and Romanian messages (with or without diacritics) are parsed in `app/nlp/`:

- **Primary (Conversational Tool-Calling Agent):** When `OPENROUTER_API_KEY` is configured, `app/agent.py` runs a multi-turn conversational loop using `OPENROUTER_CHAT_MODEL` (default `nvidia/nemotron-3.5-super-vl:free`, reasoning disabled) with deterministic SQLite tools (`list_products`, `check_stock`, `place_order`, `create_client`), replying naturally in whichever language the user writes (Romanian or English). If OpenRouter is unavailable, `app/dialogue.py` falls back seamlessly to the deterministic dialogue engine and `perplexity/pplx-decider-flash-v1.3:free`.
- **Fallback (Deterministic Multi-Language Parser):** If `OPENROUTER_API_KEY` is unset or an API error/timeout occurs, `app/nlp/fallback.py` classifies the intent and extracts entities locally using `app/nlp/normalizer.py` and the language packs under `app/nlp/lang/` (`ro.py`, `en.py`).
- **Localization (`app/locales/`):** User-facing reply templates are stored in JSON catalogs (`ro.json`, `en.json`). Pass `"locale": "en"` or `"locale": "ro"` in `POST /api/command` (defaults to `"ro"`).
- **Supported Intents:** `order`, `stock_query`, `add_client`, `greeting`, `unknown`.
- **Extracted Entities:** `product` (`str | null`), `quantity` (`int | null`), `client` (`str | null`), `phone` (`str | null`, canonical `+40…`), `email` (`str | null`, lowercase).

## Order Placement via Chat (US-11)

When an `order` request has all required slots (`product`, `quantity`, `client`)—either in one message or after multi-turn clarification—`app/order_service.py` executes the full flow atomically:

1. Looks up the product by normalized name and verifies available stock (`stock_quantity >= quantity`).
2. Atomically decrements `Product.stock_quantity`.
3. Reuses an existing `Client` (by phone, email, or normalized name) or creates a new one if missing.
4. Saves the `Order` with status `"Nouă"`, unit price, and computed `total_price`.
5. Returns a localized confirmation containing the order number (`#id`) and total in `RON`, along with `order_record` and `client_record`.

### Stock Validation & Atomic Updates (US-12)

- **Valid only with enough stock:** an order is placed only if `stock_quantity >= quantity`; otherwise it is refused with the available quantity and nothing is written.
- **One transaction:** the stock decrement, the client (if new) and the order are written in a single transaction. Any failure (client conflict, invalid data, a database error at commit) rolls everything back, so stock is never decremented without an order and no client is left behind.
- **Concurrent orders:** the decrement is a conditional `UPDATE products SET stock_quantity = stock_quantity - :qty WHERE id = :id AND stock_quantity >= :qty`. SQLite runs it under its single-writer lock, so two orders cannot sell the same units; the loser gets the insufficient-stock reply with the fresh quantity. The `stock_quantity >= 0` check constraint is a last safeguard.
- **Busy database:** an order that finds the database locked by another writer is retried (3 attempts with backoff). If it is still locked, the chat answers `order_processing_failed` ("nothing was changed, please try again") instead of an HTTP 500.
- Tests in `tests/test_order_atomicity.py` run real concurrent orders on a temporary SQLite file.

### Alternatives for Insufficient Stock (US-13)

When an order asks for more than is in stock, the order is still refused and the stock is
unchanged, but the reply (`app/stock_offer.py`) states what is available and offers:

- the **available quantity**, if it is above 0;
- up to **3 similar products**: with at least the **requested quantity** in stock, in the
  same `category`, closest in price (`inventory_service.find_similar_products`). Products in
  the default category `Altele` have no alternatives.

An order the local parser can read (product and quantity, e.g. `Vreau 10 Dell Latitude 5540`
or `I want 10 ... for John Smith`) that exceeds the stock is answered by the server before
the LLM agent runs, so the agent cannot answer it in its own words. If the order names no
client, accepting the offer asks for one; that answer is also read by the local parser.

An order for a kind of product (`I want 5 laptops`, `Vreau 5 laptopuri`) lists only the
products whose name or category matches and that have at least that quantity in stock
(`inventory_service.find_matching_products`); if none has enough, it lists those in stock.
The quantity and client are remembered: asking `what laptops do you have?` repeats the same
list, and naming one of them continues the order. The answer is matched against the listed
products only (`inventory_service.match_choice`): filler words such as `I want the` are
ignored, so `I want the e16 gen 1` picks the ThinkPad E16; an unclear answer (`the
ThinkPad`) lists the products again. A product that cannot fill the quantity
gets the stock offer at once. The agent's `list_products` tool takes an optional
`min_quantity` for the same filter.

Product names may be shortened: `Dell Latitude 5540` or `laptopuri E14` find the one catalog
product whose name contains those words (`inventory_service.find_product_by_name`). A short
name that matches several products (`Dell Latitude`) finds none.

The offer is remembered in the conversation (in memory, like a clarification, and it
expires with it). The next message is read before the agent or the parser:

- `da` / `yes` (optionally with `te rog`, …) orders the available quantity; `ok, 2` orders 2;
- naming a suggested product (a distinctive word of its name, e.g. `MX Master`) orders it,
  with the quantity in the message or the original quantity;
- anything else drops the offer and is handled as a normal message.

Accepted offers go through the same atomic order flow, so asking for more than is
available gets a new offer. The LLM agent's `place_order` tool returns the same offer:
the reply is the server's template, so it always matches what the next turn accepts.
The accept words live in the language packs (`offer_accept_pattern`, `offer_filler_pattern`).

## Order History & Recommendations (US-15)

`app/history_service.py` reads a client's past orders (newest first) and recommends products.

- **Staff only:** operators and managers can ask in the chat (`Ce a comandat Ion Popescu?`,
  `Istoricul comenzilor pentru Ion Popescu`, `What did John Smith order?`) or call
  `GET /api/clients/{id}/orders` (`401`/`403` for others, `404` for an unknown client).
  Recognized questions are answered before the LLM agent; other phrasings reach the
  agent's staff-only `get_order_history` tool. Customers get `role_forbidden`. The chat
  lists the latest 10 orders; a client with no orders gets a neutral message.
- **Recommendations:** every successful order confirmation (any role, rules or agent)
  ends with up to 3 in-stock products from the categories of the client's past orders and
  of the current order. The product just ordered is never recommended; products the client
  has not bought come first, then the current order's category, then the closest price.
  Customers see only names; staff also see stock and price. Products in `Altele` give no
  recommendations. The history question patterns live in the language packs
  (`order_history_patterns`).

## Conversational RBAC & TOTP 2FA (US-19)

Chat sessions start in the **`customer`** role by default (catalog browsing, stock checks, and placing own orders). Staff roles (**`operator`** and **`manager`**) authenticate directly in chat using an RFC 6238 Authenticator App (Google Authenticator / Authy) without a separate login page:

- **Setup Authenticator App (local dev):** Run `cd backend && uv run python -m app.auth` to print the `otpauth://` URIs, Base32 secrets (`OPERATOR_TOTP_SECRET`, `MANAGER_TOTP_SECRET`), and current 6-digit codes (or `uv run python -m app.auth --new` to generate fresh random Base32 secrets for `.env`).
- **Elevate role in chat:** Say `"I am manager"` (or `"sunt operator"`), then reply with the 6-digit code from your authenticator app (or pass it in one message: `"I am manager, code 123456"`). Verification runs locally in `app/auth.py` and `app/dialogue.py`—TOTP codes are never forwarded to OpenRouter.
- **Return to customer:** `"logout"` or `"ieșire"`.
- **Signed Tokens & Endpoint Permissions (`app/auth.py`):**
  - `POST /api/clients/resolve` & `GET /api/clients`: requires `operator` or `manager` (`401` if unauthenticated, `403` if insufficient role).
  - `POST /api/products`: requires `manager`.
  - `GET /api/products` & `POST /api/command`: accessible to all roles (`create_client` tool/flow is disabled for `customer`).

## LLM Agent Guardrails (US-20)

When `OPENROUTER_API_KEY` is set, `app/guardrails.py` and `app/agent.py` add these protections. Without a key, the deterministic flow is unchanged.

- **Personal data stays local:** phone numbers and emails in the current message and the chat history are replaced with placeholders (`[phone_1]`, `[email_1]`) before anything is sent to OpenRouter. The real values are kept per conversation (`ConversationState.contact_vault`) and restored only when a tool runs. Tool results go back to the model with placeholders only.
- **Client isolation:** for the `customer` role, the contact details of an *existing* client are partially masked in `client_record` and `entities` (`+407** *** 456`, `i***@exemplu.ro`). This applies to both the agent and the deterministic flow. Staff roles see full details.
- **Server-side tool checks:** every tool call is checked against `TOOL_ROLES` (`create_client` is for `operator`/`manager` only) and its arguments are validated with Pydantic: required fields, names up to 120 characters, an integer quantity from 1 to `MAX_ORDER_QUANTITY` (1000), and valid phone/email. Unknown or forbidden tools and invalid arguments are refused without touching the database.
- **Prompt injection:** RO/EN rules (`prompt_injection_pattern` in `app/nlp/lang/`) catch attempts to override instructions, reveal the system prompt or change role. They get the localized `guardrail_injection` reply without calling OpenRouter. The system prompt also forbids revealing instructions and treats tool results (wrapped in `untrusted_data`) as data. Off-topic requests make the model answer `OFF_TOPIC`, which becomes the localized `guardrail_off_topic` reply. A reply that quotes the system prompt is blocked.
- **Grounded replies:** order confirmations are always built from the saved order (`order_confirmed` template). Any other reply containing a number that is not in the tool results, the user's message or the history is replaced with the deterministic reply for the last tool result. If no tool ran, the deterministic dialogue engine answers instead.

## Safety Filter for Harmful Messages (US-21)

`app/safety.py` checks every `POST /api/command` message **before** the parser, the LLM
agent and all tools. Blocked messages get a polite localized reply (self-harm: an
empathetic one that mentions 112), are never sent to an LLM, change nothing in the
database and are not kept in the chat history. The response has `intent: "blocked"` and
`safety_category`: `threats`, `harassment`, `sexual`, `self_harm`, `illegal` or `spam`.

1. **Rules (always on):** RO/EN patterns in the language packs (`safety_patterns`),
   matched on lowercase text without diacritics, plus spam checks (the same message of 8+
   characters 3 times within 2 minutes, one word repeated 8 times in a row, or a long run of
   one character). If a rule blocks the message, Claude is not called.
2. **Claude (optional):** when `ANTHROPIC_API_KEY` is set, the remaining messages are
   classified by Claude (`ANTHROPIC_MODERATION_MODEL`, default `claude-sonnet-5-5`) through the
   official `anthropic` SDK, with a JSON-schema answer `{"harmful", "category"}` and
   `effort: "low"`. The message is passed as data inside `<message>` tags; phone numbers,
   emails and 6-digit one-time codes are masked first. A refusal counts as harmful. On a
   timeout (15 s, no retries), an API error or an incomplete answer, the rules' verdict stands.

   ```bash
   ANTHROPIC_API_KEY=...   # in .env; https://platform.claude.com
   ```
3. **Cooldown:** 3 blocked messages in one conversation within 10 minutes pause it for
   5 minutes; every message in the pause gets a localized "try again in N min" reply.

Logs record only the category and the time, never the message text or personal data.
The rules are tested for no false positives on orders and stock questions for all 50 demo
products (`tests/test_safety.py`).

## Client Resolution (US-06)

`POST /api/clients/resolve` reuses a stored client by normalized name, phone number or email, and creates one when no match exists. Romanian local numbers such as `07xxxxxxxx` are stored in canonical international form (`+407xxxxxxxx`); emails are stored lowercase. A lookup without a name that finds no client returns `404`; identifiers that match different clients return `409`.

```json
{ "name": "Ion Popescu", "phone": "07 22-123-456", "email": "ion@exemplu.ro" }
```

The response contains the client fields and a `created` flag. `name`, `phone` and `email` may be sent individually for lookup, but **creating** a client requires all three (US-05); otherwise the request returns `422`. A matched client gets a missing phone or email filled in.

### Example Request & Response

```json
// POST /api/command
{ "prompt": "Creează o comandă de 3 laptopuri pentru Ion Popescu", "locale": "ro" }

// 200 OK
{
  "received_prompt": "Creează o comandă de 3 laptopuri pentru Ion Popescu",
  "intent": "order",
  "confidence": 0.986,
  "entities": {
    "product": "laptopuri",
    "quantity": 3,
    "client": "Ion Popescu"
  },
  "source": "openrouter",
  "reply": "Am înțeles intenția de comandă: 3x laptopuri pentru Ion Popescu."
}
```

## Clarification Dialogue (US-04)

When a request is understood but incomplete, `app/dialogue.py` asks for exactly the missing details instead of guessing:

- **Required slots:** `order` needs `product`, `quantity` and `client`; `stock_query` needs `product`. The client is asked for last (`"Pe ce nume plasez comanda…?"`) and is filled automatically if it was already named in the conversation. When it is the only thing asked for, replies such as `"Sunt Ion Popescu"`, `"ion popescu"` or `"I'm John Doe"` are accepted.
- **Conversation context:** every response carries a `conversation_id`. Send it back on the next request so short answers such as `"5"`, `"cinci"` or `"3 laptopuri"` complete the pending request.
- **State storage:** pending requests live only in memory (`app/conversation.py`, 15-minute TTL). They are never written to the database, so no partial orders or clients are created. State is lost on backend restart.
- **Client memory:** a client named in any message of the conversation (e.g. `"Sunt Ion Popescu"`) is remembered and applied to later requests in the same conversation; a newly named client replaces it. Cancelling a request keeps the client.
- **Cancel / give up:** `"anulează"` / `"cancel"` drops the pending request, and so do 3 consecutive answers that fill nothing.
- **Response fields:** `needs_clarification` (`bool`), `missing_fields` (`["product" | "quantity" | "client" | "phone" | "email"]`), `order_ready` (`true` when an order is complete; order placement itself is US-11).

```json
// POST /api/command
{ "prompt": "Vreau să comand laptopuri pentru Ion Popescu" }
// → { "intent": "order", "needs_clarification": true, "missing_fields": ["quantity"],
//     "conversation_id": "3f9c…", "reply": "Câte bucăți de laptopuri dorești să comanzi?", ... }

// POST /api/command
{ "prompt": "5", "conversation_id": "3f9c…" }
// → { "intent": "order", "order_ready": true,
//     "entities": { "product": "laptopuri", "quantity": 5, "client": "Ion Popescu" }, ... }
```

## Stock Queries (US-09)

Complete `stock_query` requests look up products in the SQLite `products` table.
Each product stores its display `name` and current `stock_quantity`; names are
matched case- and diacritic-insensitively. The reply reports the product and its
available quantity, reports zero-stock products as unavailable, and clearly
identifies names that are not in the catalog. This lookup is read-only and does
not change inventory. Products come from the demo catalog or `POST /api/products`
(US-08, below).

## Products & Initial Stock (US-08)

Each product has a unique `name` (case-, whitespace- and diacritic-insensitive), a
unit `price` in RON, a `stock_quantity` and a required `category` (US-13, e.g.
`Laptopuri`, `Cabluri`). Negative prices or stock are rejected. A category that differs
from an existing one only in case or diacritics reuses the existing spelling.

- `POST /api/products` with `{"name": "Cablu HDMI 2m", "category": "Cabluri", "price": 39, "stock_quantity": 80}`
  returns `201` and the stored product, `409` if a product with the same name exists,
  or `422` for invalid data.
- `GET /api/products` lists all products with current stock, ordered by name (the
  stock list UI is US-10).
- **Demo catalog:** `app/data/demo_products.json` holds 50 office/IT products whose
  names deliberately overlap (three ThinkPads, two M185 mice, three HDMI cables, three
  iPhone 15 models, HP 59A vs 59X toner, …) so the chatbot's disambiguation can be shown.
  A few items are out of stock or low on stock. The catalog is loaded automatically when
  the `products` table is empty at startup, and can be (re)applied with
  `uv run python -m app.seed`. Seeding only inserts missing products; existing products
  and their stock are never changed.
- Databases created before US-08 get the `price` column (default `0`) on startup.
- Databases created before US-13 get the `category` column on startup: products found in
  the demo catalog get its category, all others get `Altele`.

## Client Creation from Chat (US-05)

An explicit "add client" message creates a client in SQLite once its name, phone number and email are known and valid:

- **Trigger:** `"Adaugă clientul …"`, `"Client nou: …"`, `"Add a new client named …"`, `"Register customer …"`. Orders never create clients.
- **Extraction:** `app/nlp/contact.py` finds phone numbers (`0722 123 456`, `+40 733 111 222`, `0040…`, dotted/dashed) and emails, validated with `app/identity.py`. The name comes from the language-pack patterns (lowercase names are accepted right after "clientul"/"client").
- **Clarification:** missing fields are asked for (`missing_fields` may contain `client`, `phone`, `email`) using the US-04 dialogue, so one answer can fill several of them. Invalid values (e.g. `0722 12`, `ion@`) are reported back and asked for again; nothing is written until all three are valid. Cancel and give-up behave as in US-04.
- **Duplicates:** an existing client with the same name/phone/email is reused (`created: false`). A phone or email that belongs to a client with a different name is reported as a conflict and nothing is written.
- **Response:** `client_record` (`id`, `name`, `phone`, `email`, `created`) is set when the client is stored, and the client is remembered for later orders in the same conversation.
- **Listing:** `GET /api/clients` returns all clients, newest first (the dashboard table is US-07).

```json
// POST /api/command
{ "prompt": "Adaugă clientul Ion Popescu, telefon 0722 123 456" }
// → { "intent": "add_client", "needs_clarification": true, "missing_fields": ["email"],
//     "reply": "Care este adresa de email a clientului Ion Popescu?", "conversation_id": "7b1e…", ... }

// POST /api/command
{ "prompt": "ion@exemplu.ro", "conversation_id": "7b1e…" }
// → { "intent": "add_client", "reply": "Am creat clientul Ion Popescu (telefon +40722123456, email ion@exemplu.ro).",
//     "client_record": { "id": 1, "name": "Ion Popescu", "phone": "+40722123456", "email": "ion@exemplu.ro", "created": true }, ... }
```

## Testing

```bash
cd backend
uv run --extra dev pytest --cov=app --cov-report=term-missing
```
