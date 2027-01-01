# AGENTS.md

Guidance for coding agents working in the **LanguageCRM** repository.

## Repository Structure

- `backend/` — Python 3.12 FastAPI + SQLAlchemy + SQLite backend (`uv` / `pyproject.toml`)
  - `backend/app/` — Application package (`main.py`, `database.py`, `schemas.py`, `auth.py` conversational TOTP RBAC & signed role tokens, `agent.py` conversational tool-calling LLM agent, `guardrails.py` LLM guardrails (contact masking, role redaction, prompt-injection detection, reply grounding), `safety.py` harmful-message safety filter (RO/EN rules, optional Claude moderation via the `anthropic` SDK, cooldown), `client_service.py` client resolution, `inventory_service.py` products/stock and demo-catalog seeding, `order_service.py` atomic order placement, `stock_offer.py` insufficient-stock alternatives (available quantity and similar products), `history_service.py` client order history and product recommendations, `seed.py` seed CLI, `data/demo_products.json` demo catalog, `identity.py` name/phone/email normalization, `conversation.py` in-memory clarification, stock-offer & chat history state, `dialogue.py` multi-turn clarification, client-creation, and order-placement flow)
  - `backend/app/locales/` — User-facing i18n JSON message catalogs (`ro.json`, `en.json`)
  - `backend/app/nlp/` — Message parsing & intent detection (OpenRouter `perplexity/pplx-decider-flash-v1.3:free` client, fallback parser, `contact.py` phone/email extraction, and `lang/` NLP rule packs for `ro.py` and `en.py`)
  - `backend/tests/` — `pytest` test suite (`conftest.py` in-memory DB fixture, `test_health.py`, `test_parser.py`, `test_clarification.py`, `test_clients.py`, `test_client_creation.py`, `test_inventory.py`, `test_products.py`, `test_orders.py`, `test_order_atomicity.py`, `test_stock_alternatives.py`, `test_order_history.py`, `test_rbac.py`, `test_guardrails.py`, `test_safety.py`)
- `frontend/` — TypeScript + Vite frontend (`package.json`, Node 20)
  - Multi-page app (`vite.config.ts`): chat page (`index.html`, `src/main.ts`) and clients dashboard (`dashboard.html`, `src/dashboard.ts`); shared styles in `src/style.css`, shared API base URL/types in `src/api.ts`
  - Uses `import.meta.env.VITE_API_URL` (defaults to `http://localhost:8000`)
- `scripts/` — Cross-platform developer helpers (`setup.py`)
- `.githooks/` — Shared Git hooks (`pre-commit` runs backend `pytest` + frontend `npm run build`)
- `.github/workflows/` — GitHub Actions CI (`ci.yml` runs backend `pytest` and frontend `npm run build` on PRs and pushes to `main`)
- `docs/` — Course & planning documentation (requirements, agile planning, Planning Poker screenshots)
- `docker-compose.yml` — Multi-service local development setup

## Language Conventions

- **Engineering artifacts in English:** Write all code, comments, docstrings, config descriptions, commit messages, and `README.md` updates in **English**.
- **User-facing copy & NLP rules separated:** Keep user-facing reply templates in JSON catalogs under `backend/app/locales/` (`ro.json`, `en.json`) and language-specific NLP rules/patterns under `backend/app/nlp/lang/` (`ro.py`, `en.py`) rather than hardcoding non-English strings or language-specific patterns inline across Python modules.
- **Course deliverables in Romanian:** Files under `docs/` (`requirements_document.md`, `agile_planning.md`, `workplace_setup.txt`) are maintained in **Romanian** for coursework. Do not translate them to English unless explicitly requested.

## Running & Verifying Changes

- **One-time local setup (Windows/macOS/Linux):** `python scripts/setup.py` (enables `.githooks`, installs backend/frontend deps, and runs checks)
- **Run all checks:** `python scripts/setup.py test`
- **Full stack (Docker):** `docker compose up --build` (or `python scripts/setup.py up`)
  - Frontend: `http://localhost:5173`
  - Backend API: `http://localhost:8000` (`/health`, `/docs`)
- **Backend tests:** `cd backend && uv run --extra dev pytest`
- **Frontend build/typecheck:** `cd frontend && npm run build` (`tsc && vite build`)
- **Backend local run:** `cd backend && uv run uvicorn app.main:app --reload --port 8000` (Python `>=3.12`, dependencies in `backend/pyproject.toml`)

## Security & Git Hygiene

- Never commit secrets, `.env` files, API keys, or local SQLite database files (`*.db`, `*.sqlite`, `*.sqlite3`)—these are ignored in `.gitignore`.
- Do not commit editor-specific folders like `.vscode/` or `.idea/`.
- Use feature branches and Pull Requests rather than committing directly to `main` (see `CONTRIBUTING.md`).
- Keep `AGENTS.md`, `CONTRIBUTING.md`, and `README.md` up to date whenever project structure, setup commands, or conventions change.
