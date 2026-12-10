# Night Watch — Byte City Bank Real-Time Fraud Rule Engine

Submission for **RUET CSE Fest 2K27 AI Hackathon (Byte City — Mission 01: Night Watch)**.

## Live Service
- **Base URL:** `https://ruet-online-preli.onrender.com`
- **Health Endpoint:** `GET /health` → `200 {"status": "ok"}`
- **Decision Endpoint:** `POST /decide`

## Tech Stack
- **Language & Framework:** Python 3.11+, FastAPI, Uvicorn (`--workers 1`)
- **HTTP & Testing:** `httpx`, `pytest`
- **Rule Compilation:** Google Gemini (`gemini-3.5-flash-lite` primary, `gemini-3.6-flash` backup) and Groq (`openai/gpt-oss-120b` / `llama-3.1-8b-instant` fallback) via lightweight async REST calls (`httpx`) with batch compilation, in-memory AST caching, and strict schema validation.
- **Hosting:** Render Web Service (HTTPS)

## Architecture Overview
- `app/main.py` — Exposes `GET /health` and `POST /decide` with raw JSON parsing so exact specification `400` error codes are returned.
- `app/core/validator.py` — Strict request validation across all 15 event types (`MALFORMED_JSON`, `MISSING_FIELD`, `INVALID_FIELD`, `UNKNOWN_TYPE`, `UNKNOWN_SESSION`, `UNKNOWN_ACCOUNT`) with zero state mutation on `400`.
- `app/core/compiler.py` — Batches uncached natural-English rules into a single JSON-mode LLM call using the full Night Watch Keyword Table and wording conventions, validates compiled ASTs, caches by rule text, and returns `422 COMPILATION_FAILED` cleanly if compilation fails.
- `app/core/features.py` — Pure implementations of all 8 built-in facts and all 49 windowed history features in Dhaka time (`UTC+06:00`).
- `app/core/evaluator.py` — Priority/ID-sorted rule evaluation with strict JSON typing (`bool != int`), missing-fact semantics, Unicode NFC case-insensitive `contains_any`, and multi-rule outcome aggregation.
- `app/core/engine.py` — Per-`session_id` isolated state with `asyncio.Condition` locking for rush-hour concurrency, payload-verified idempotency (`409 PAYLOAD_MISMATCH`), out-of-order sequencing with `gap_timeout_ms` (`409 STALE_SEQ`), and the 7-step bank ledger pipeline (credits, permanent freezes, per-Dhaka-hour hold capacity, internal transfers, and analyst verdicts).

## AI Tools Used
- **Google Gemini:** Architecture design, code generation/review, and runtime English-to-AST rule compilation (`gemini-3.5-flash-lite`, `gemini-3.6-flash`).
- **Groq API:** Runtime failover for rule compilation (`openai/gpt-oss-120b`, `llama-3.1-8b-instant`).
- **GitHub Copilot:** IDE assistance in VS Code.

## Local Setup & Run
```bash
python -m venv .venv
# Windows PowerShell:
.\.venv\Scripts\Activate.ps1
# Linux / macOS / Git Bash:
source .venv/bin/activate

pip install -r requirements.txt

