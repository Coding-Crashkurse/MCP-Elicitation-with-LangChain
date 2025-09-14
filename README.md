# Elicitation Demo (MCP)

Minimal Model Context Protocol project showing server-driven elicitation with two clients: a CLI client and an LLM-backed client.

## Files
- `server.py` — MCP server that books hotels; elicits `city`, `hotel`, `nights`, and `confirm` using JSON Schema.
- `raw_client.py` — CLI client that parses options and asks you interactively, including manual confirmation.
- `client.py` — LLM-based client that fills elicited fields from the schema and auto-confirms safely.

## Prerequisites
- Python 3.11+
- uv
- `OPENAI_API_KEY` in your environment (for `client.py`). You can place it in a `.env` file.

## Install
```bash
uv sync
```

## Run
```bash
# Start the server
uv run python server.py

# Simple CLI client
uv run python raw_client.py

# LLM client
uv run python client.py
```

## What this demonstrates
- Server issues `elicitation/create` with a `requestedSchema`.
- Clients return `accept` | `decline` | `cancel`.
- `client.py` converts JSON Schema → Pydantic, avoids default leaks, and fast-paths `confirm=True` unless the message clearly instructs to cancel.
