# inbox_iq — Architecture

This document describes the internal structure of the `inbox_iq` codebase: how the modules relate, how data flows through the system, and the key design decisions behind each component.

---

## Overview

inbox_iq is a **FastMCP server** that exposes Gmail receipt analytics as tools to Claude Desktop. When Claude Desktop calls a tool, the server:

1. Fetches matching emails from Gmail via the Gmail REST API
2. Pre-filters emails using a heuristic keyword scorer to remove obvious non-receipts
3. Fans out parallel sub-agent calls — one `claude-haiku` call per email — to extract structured purchase data
4. Aggregates the results into analytics (spending totals, vendor breakdowns, category breakdowns)

---

## Request flow

```
User (Claude Desktop)
        │
        │  natural language → Claude Desktop → selects MCP tool
        ▼
┌───────────────────────────────────────────┐
│  server.py  (FastMCP stdio transport)     │
│                                           │
│  ① Receives tool call with parameters    │
│  ② Calls search_emails() via gmail_client │
│  ③ Calls extract_email_text() per message │
│  ④ Pre-filters with _filter_receipt_      │
│     candidates() (keyword heuristic)     │
│  ⑤ Calls parse_receipts_batch()          │
│  ⑥ Returns structured result to Claude  │
└───────────┬───────────────────────────────┘
            │
            │  list of decoded email dicts
            ▼
┌───────────────────────────────────────────┐
│  receipt_agent.py  (orchestrator)         │
│                                           │
│  asyncio.gather — up to 10 concurrent    │
│  ┌──────────────┐  ┌──────────────┐      │
│  │ parse_single │  │ parse_single │  ... │
│  │ _receipt()   │  │ _receipt()   │      │
│  │              │  │              │      │
│  │ Anthropic    │  │ Anthropic    │      │
│  │ Haiku API    │  │ Haiku API    │      │
│  └──────┬───────┘  └──────┬───────┘      │
│         └────────┬─────────┘             │
│                  │ list[ParsedReceipt]   │
│       aggregate_spending() (pure Python) │
└───────────────────────────────────────────┘
```

---

## Module reference

### `server.py` — MCP entry point

The top-level file. Owns the `FastMCP` instance and defines the four tools exposed to Claude Desktop.

**Transport:** stdio. stdout is the JSON-RPC channel — nothing may be printed to stdout. All logging goes to stderr.

**Tools:**

| Function | Sync/Async | Gmail limit | Description |
|---|---|---|---|
| `search_receipts` | sync | 300 | Returns email metadata only (no body parsing) |
| `analyze_receipts` | async | 300 | Full pipeline with sub-agent parsing |
| `get_purchases` | async | 200 | Like `analyze_receipts`, filtered to confidence > 0.3, sorted by date |
| `spending_summary` | async | 300 | Like `analyze_receipts`, returns aggregated `SpendingSummary` |

**Pre-filtering (`_filter_receipt_candidates`):**

Before emails are sent to the Anthropic API, a lightweight keyword heuristic assigns each email a score based on positive terms (`receipt`, `invoice`, `order #`, `total`, `charged`, etc.) and negative terms (`newsletter`, `flash sale`, `coupon`, `promo`, etc.). Emails with a score of `-2` or lower are dropped. This reduces unnecessary API calls without sacrificing recall — the threshold is intentionally lenient.

**Key constants:**

```python
_MAX_SEARCH_RESULTS  = 300   # hard cap for search_receipts
_MAX_ANALYZE_EMAILS  = 300   # hard cap for analyze_receipts
_MAX_PURCHASE_EMAILS = 200   # hard cap for get_purchases
_MAX_SUMMARY_EMAILS  = 300   # hard cap for spending_summary
_SEMAPHORE_LIMIT     = 10    # max concurrent Anthropic API calls (in receipt_agent.py)
```

---

### `gmail_client.py` — Gmail API layer

Handles all interaction with Google's Gmail REST API. This module never calls Claude — it is purely a data-fetching layer.

**Authentication (`get_service`):**

Uses Google's `InstalledAppFlow` (OAuth2 for desktop apps). On first run, a browser window opens for the user to grant `gmail.readonly` access. The resulting token is cached in `token.json` at the project root and auto-refreshed on expiry. Path resolution uses `Path(__file__).parent.parent.parent` so that the paths remain correct regardless of the working directory when Claude Desktop launches the server.

**Search (`search_emails`):**

Paginates through Gmail's `messages.list` API using `nextPageToken` until the requested number of results is collected. Each message ID is then fetched individually with `messages.get(format="full")` to retrieve headers and the full MIME payload.

**MIME decoding (`extract_email_text`, `_walk_parts`, `_decode_part`):**

Gmail encodes message bodies in base64url. The `_walk_parts` function recursively walks the MIME tree of a message and collects `text/plain` and `text/html` parts. `_decode_part` reverses the base64url encoding (padding-safe). If no `text/plain` part exists, `BeautifulSoup` strips the HTML to produce clean plain text as a fallback.

**Receipt query (`RECEIPT_QUERY_TEMPLATE`):**

```
(subject:(receipt OR "order confirmation" OR invoice OR "your order" OR "order #" OR shipped OR "payment received")
 OR ("order confirmation") OR ("payment received") OR ("order total") OR ("total charged") OR invoice)
-category:promotions
-subject:(sale OR deal OR newsletter OR "limited time" OR coupon)
newer_than:{days}d
```

The `{days}` placeholder is filled at call time. The query casts a wide net for receipt keywords while excluding Gmail's Promotions category label and obvious marketing subject lines.

---

### `receipt_agent.py` — Multi-agent orchestrator

Implements the two-tier agent pattern using Anthropic's `AsyncAnthropic` client directly (no LangChain or LangGraph — unnecessary overhead for single-turn extraction tasks).

**Why single-turn sub-agents (not agent loops):**

Receipt parsing is a structured extraction task: given one email body, produce one JSON blob. It does not require iterative tool use or multi-step reasoning. A single `messages.create` call per email is both sufficient and simpler to reason about than an agent loop.

**`parse_single_receipt` — the sub-agent:**

- Receives one email's decoded text (truncated to 4000 characters)
- Sends a single `messages.create` call to `claude-haiku-4-5-20251001`
- Parses the JSON response, strips any markdown code fences if present
- Validates the result with `ParsedReceipt.model_validate()`
- Returns `None` on any failure (JSON decode error, validation error, API error)

The email body is truncated to 4000 characters to prevent context overflow on very long receipts, while still capturing the vendor name, order total, and item list that typically appear near the top.

**`parse_receipts_batch` — the orchestrator:**

- Creates one `AsyncAnthropic` client (shared across all sub-agent calls)
- Creates one `asyncio.Semaphore(10)` to cap concurrent Anthropic API requests
- Fans out all sub-agent tasks with `asyncio.gather(..., return_exceptions=True)`
- Filters out `None` results and exceptions, logs warnings for failures

**`aggregate_spending` — pure Python:**

No LLM involved. Filters receipts to those with `confidence > 0.3` and a non-null `total_amount`, then computes totals grouped by vendor (top 5) and category. Returns a `SpendingSummary` Pydantic model.

---

### `models.py` — Data models

All Pydantic v2 models. Defined in a single file to avoid circular imports and provide a single source of truth for data shapes.

```
LineItem
  name      str       Item or product name
  price     float     Unit price (currency symbols stripped)
  quantity  int       Quantity purchased (default 1)

ParsedReceipt
  email_id      str             Gmail message ID
  vendor        str             Company or store name
  order_date    str | None      ISO 8601 date (YYYY-MM-DD), from email body (not send time)
  total_amount  float | None    Order total; null if not found in email
  currency      str             3-letter ISO code (default "USD")
  items         list[LineItem]  Line items; empty if only a total was visible
  category      str | None      Food, Grocery, Electronics, Clothing, Travel,
                                Subscriptions, Beauty, Home, Other
  raw_subject   str             Original Gmail subject line
  confidence    float           0.0–1.0 extraction confidence score

SpendingSummary
  period_days       int          Lookback window in days
  total_spend       float        Sum of all valid receipt totals
  currency          str          "USD" (multi-currency receipts counted at face value)
  top_vendors       list[dict]   [{vendor, total, count}], top 5 by spend
  by_category       list[dict]   [{category, total}], all categories descending
  receipt_count     int          Number of successfully parsed receipts with amounts
  unparseable_count int          Receipts parsed but with confidence ≤ 0.3 or no amount
```

**The `confidence` field** is set by the Haiku sub-agent based on how complete the extracted data is:
- `0.0` — email is not a purchase receipt (shipping notification, tracking update, marketing)
- `0.5` — partial receipt (has a total but no line items)
- `0.9+` — complete receipt with vendor, date, items, and total

Tools filter on `confidence > 0.3` before including a receipt in output or aggregations.

---

### `prompts.py` — System prompts

Contains `PARSER_SYSTEM_PROMPT`, the single system prompt used by every `parse_single_receipt` sub-agent call. Key instructions it encodes:

- Return a strict JSON object matching the `ParsedReceipt` schema (no markdown, no prose)
- Never hallucinate amounts — use `null` if not found
- Use the order date from the email body, not the email send timestamp
- Extract line items when listed; leave `items=[]` if only a total is visible
- Assign a confidence score based on completeness (0.0 / 0.5 / 0.9+)
- Strip currency symbols from prices

Keeping prompts in a dedicated module makes it easy to tune extraction behavior without touching agent logic.

---

## Data flow — end-to-end example

`spending_summary(days_back=30)` call:

```
1. Gmail search: RECEIPT_QUERY_TEMPLATE.format(days=30)
   → up to 300 message IDs returned by Gmail API

2. For each ID: messages.get(format="full")
   → full MIME message with headers + encoded body parts

3. extract_email_text() per message
   → {"subject", "body_text", "body_html", "date"}

4. _filter_receipt_candidates()
   → drops emails with keyword score ≤ -2
   → typically removes 5–20% of results

5. asyncio.gather() → parse_single_receipt() × N emails
   → each: one Haiku API call, returns ParsedReceipt or None
   → semaphore limits to 10 concurrent calls

6. aggregate_spending(parsed, days_back=30)
   → filters confidence > 0.3 and total_amount not None
   → sums totals, groups by vendor and category
   → returns SpendingSummary

7. summary.model_dump() → JSON dict back to Claude Desktop
```

---

## Design decisions

**FastMCP over raw MCP SDK**
FastMCP v3 reduces boilerplate significantly — tool registration, JSON schema generation, and transport setup are handled by decorators and type hints. The raw `mcp` SDK would require manual schema definitions for each tool parameter.

**Haiku for sub-agents, not Sonnet/Opus**
Receipt parsing is pattern-matched extraction. Haiku is substantially faster and cheaper, and performs as well as larger models on this task. The orchestrator logic (batching, error handling, aggregation) stays in Python, where it is deterministic and free.

**`asyncio.gather` over sequential processing**
Processing 50+ emails sequentially would be slow. Fan-out parallelism with a semaphore gives near-linear speedup up to the concurrency cap. The `return_exceptions=True` flag ensures one failing sub-agent doesn't abort the entire batch.

**No agent loops for parsing**
A receipt email contains all necessary information in a single read. There is nothing for an agent loop to iterate over. Using `messages.create` directly (instead of a full agent framework) keeps the code simpler, faster, and easier to debug.

**Read-only Gmail scope**
The server requests only `https://www.googleapis.com/auth/gmail.readonly`. It cannot send, delete, or modify emails. This is enforced at the OAuth2 consent level, not just in code.

**Stderr-only logging**
The MCP stdio transport uses stdout as the JSON-RPC channel. Any `print()` or stdout write corrupts the protocol stream. All logging is routed to stderr via `logging.basicConfig(stream=sys.stderr)`.
