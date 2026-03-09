# inbox_iq

A Gmail receipt analytics MCP (Model Context Protocol) server for Claude Desktop. Connect it once, then ask Claude natural language questions about your purchases, spending habits, and order history — Claude handles the rest.

## What it does

inbox_iq gives Claude Desktop four tools that work directly on your Gmail inbox:

| Tool | What Claude can do with it |
|------|---------------------------|
| `search_receipts` | "Find all my Amazon orders from last month" |
| `analyze_receipts` | "Parse my last 30 emails and extract every purchase" |
| `get_purchases` | "List everything I bought this year with prices and quantities" |
| `spending_summary` | "How much did I spend last month? Break it down by category" |

Example prompts to try in Claude Desktop after setup:
- *"Show me my spending summary for the last 90 days"*
- *"What did I buy from electronics stores this year?"*
- *"How much have I spent on subscriptions this month?"*
- *"List all my food and grocery orders from the last two weeks"*

---

## Prerequisites

- Python 3.12+
- [uv](https://docs.astral.sh/uv/) package manager
- Claude Desktop installed
- A Google account with Gmail

---

## Setup

### Step 1 — Clone and install dependencies

```bash
git clone <this-repo>
cd inbox_iq
uv sync
```

### Step 2 — Create Google OAuth2 credentials

1. Go to [Google Cloud Console](https://console.cloud.google.com/)
2. Create a new project (name it anything, e.g. `inbox_iq`)
3. Enable the **Gmail API**: APIs & Services → Library → search "Gmail API" → Enable
4. Create credentials: APIs & Services → Credentials → **Create Credentials** → **OAuth client ID**
   - Application type: **Desktop app**
   - Name: `inbox_iq`
5. Click **Download JSON**, rename the file to `credentials.json`, and place it in the project root:
   ```
   inbox_iq/credentials.json
   ```
6. On the **OAuth consent screen**, add your Gmail address as a **Test User**

### Step 3 — Create your `.env` file

```bash
# inbox_iq/.env
ANTHROPIC_API_KEY=sk-ant-...
```

### Step 4 — Authorize Gmail access (one-time)

Run this once. It opens a browser window where you log in with Google and grant read-only Gmail access. A `token.json` file is saved automatically and reused on every subsequent run.

```bash
uv run python -c "from inbox_iq.gmail_client import get_service; get_service()"
```

### Step 5 — Add to Claude Desktop

Edit `~/Library/Application Support/Claude/claude_desktop_config.json`:

```json
{
  "mcpServers": {
    "inbox_iq": {
      "command": "/Users/<your-username>/.pyenv/shims/uv",
      "args": [
        "--directory",
        "/path/to/inbox_iq",
        "run",
        "inbox-iq"
      ],
      "env": {
        "ANTHROPIC_API_KEY": "sk-ant-..."
      }
    }
  }
}
```

> **Note:** Use the full absolute path to `uv` (find it with `which uv`). Claude Desktop does not inherit your shell's PATH, so shims may not resolve correctly otherwise.

### Step 6 — Restart Claude Desktop

Quit and relaunch Claude Desktop. The `inbox_iq` tools will appear in Claude's tool picker.

---

## Updating the server

When you edit Python files, you don't need a full restart. In Claude Desktop go to:

**Settings → Developer → Reload MCP servers**

Only restart fully when changing `claude_desktop_config.json`.

---

## Privacy & permissions

- Gmail access is **read-only** (`gmail.readonly` scope). inbox_iq cannot send, delete, or modify any emails.
- OAuth credentials (`credentials.json`, `token.json`) stay local on your machine and are excluded from version control via `.gitignore`.
- Email content is sent to the Anthropic API for parsing. Only the text body of receipt emails is transmitted — never your full inbox.

---

## Project structure

```
inbox_iq/
├── credentials.json        # Google OAuth2 app credentials (you provide, not committed)
├── token.json              # Auto-generated OAuth token (not committed)
├── .env                    # ANTHROPIC_API_KEY (not committed)
├── pyproject.toml          # Dependencies and entry point
└── src/
    └── inbox_iq/
        ├── server.py       # FastMCP server — the four tools Claude Desktop calls
        ├── gmail_client.py # Gmail API auth, search, and MIME decoding
        ├── receipt_agent.py# Multi-agent orchestrator + Claude Haiku sub-agents
        ├── models.py       # Pydantic data models
        └── prompts.py      # System prompt for the receipt parser sub-agent
```

For a detailed breakdown of how the code is structured internally, see [src/inbox_iq/ARCHITECTURE.md](src/inbox_iq/ARCHITECTURE.md).

---

## Troubleshooting

**Tools don't appear in Claude Desktop**
- Confirm you fully quit and relaunched (not just closed the window)
- Check the Developer logs in Claude Desktop Settings for startup errors
- Verify the `uv` path in the config is absolute (`which uv`)

**`credentials.json not found` error**
- Make sure the file is named exactly `credentials.json` and is in the project root (not inside `src/`)

**`token.json` error / auth loop**
- Delete `token.json` and re-run Step 4 to re-authorize

**Receipts not being found**
- Try `search_receipts` first with no arguments to verify Gmail connectivity
- Gmail search uses the Promotions and Updates filters — if your receipts land there, they will still be found (the query excludes the `category:promotions` label)
