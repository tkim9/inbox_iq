import asyncio
import logging
import sys

from dotenv import load_dotenv
from fastmcp import FastMCP

from .gmail_client import (
    RECEIPT_QUERY_TEMPLATE,
    extract_email_text,
    search_emails,
)
from .receipt_agent import aggregate_spending, parse_receipts_batch

# Load ANTHROPIC_API_KEY from .env (if present)
load_dotenv()

# All logs must go to stderr — stdout is the MCP JSON-RPC channel
logging.basicConfig(stream=sys.stderr, level=logging.INFO, format="%(levelname)s %(name)s: %(message)s")
logger = logging.getLogger("inbox_iq")

mcp = FastMCP("inbox_iq")

_MAX_SEARCH_RESULTS = 300
_MAX_ANALYZE_EMAILS = 300
_MAX_PURCHASE_EMAILS = 200
_MAX_SUMMARY_EMAILS = 300


def _bounded(value: int, low: int, high: int) -> int:
    return min(max(low, value), high)


def _receipt_likelihood_score(email: dict) -> int:
    """Heuristic score: keep recall high but remove obvious marketing noise."""
    haystack = " ".join(
        (
            email.get("subject", ""),
            email.get("snippet", ""),
            email.get("body_text", "")[:1500],
        )
    ).lower()

    positive_terms = (
        "receipt",
        "invoice",
        "order confirmation",
        "order #",
        "payment received",
        "total",
        "charged",
        "shipped",
        "tracking",
    )
    negative_terms = (
        "unsubscribe",
        "newsletter",
        "flash sale",
        "limited time",
        "coupon",
        "clearance",
        "deal",
        "promo",
        "promotion",
    )

    score = 0
    for term in positive_terms:
        if term in haystack:
            score += 1
    for term in negative_terms:
        if term in haystack:
            score -= 1
    return score


def _filter_receipt_candidates(emails: list[dict]) -> list[dict]:
    """Drop only very unlikely candidates to preserve recall."""
    if not emails:
        return []
    return [email for email in emails if _receipt_likelihood_score(email) >= -1]


@mcp.tool
def search_receipts(query: str = "", max_results: int = 50) -> list[dict]:
    """Search Gmail for receipt/order emails and return metadata.

    Args:
        query: Gmail search query. Leave empty to use default receipt keyword search.
        max_results: Maximum number of emails to return (1-300, default 50).

    Returns:
        List of email metadata: id, subject, date, snippet.
    """
    if not query:
        query = RECEIPT_QUERY_TEMPLATE.format(days=30)

    emails = search_emails(query, max_results=_bounded(max_results, 1, _MAX_SEARCH_RESULTS))
    return [
        {
            "id": e["id"],
            "subject": _get_header(e, "Subject"),
            "date": _get_header(e, "Date"),
            "snippet": e.get("snippet", ""),
        }
        for e in emails
    ]


@mcp.tool
async def analyze_receipts(days_back: int = 30, max_emails: int = 20) -> dict:
    """Fetch receipt emails and parse them with Claude sub-agents to extract purchase data.

    Args:
        days_back: How many days back to search (default 30).
        max_emails: Maximum emails to process (1-300, default 20).

    Returns:
        Dict with parsed_count, failed_count, and list of structured receipts
        (vendor, order_date, total_amount, items with name/price/quantity, category).
    """
    query = RECEIPT_QUERY_TEMPLATE.format(days=days_back)
    raw_emails = search_emails(query, max_results=_bounded(max_emails, 1, _MAX_ANALYZE_EMAILS))
    logger.info("Fetched %d emails for analysis", len(raw_emails))

    email_data = [{"id": m["id"], "snippet": m.get("snippet", ""), **extract_email_text(m)} for m in raw_emails]
    filtered_email_data = _filter_receipt_candidates(email_data)
    parsed = await parse_receipts_batch(filtered_email_data)

    return {
        "parsed_count": len(parsed),
        "failed_count": len(filtered_email_data) - len(parsed),
        "filtered_out_count": len(raw_emails) - len(filtered_email_data),
        "receipts": [r.model_dump() for r in parsed],
    }


@mcp.tool
async def get_purchases(days_back: int = 30) -> list[dict]:
    """Get a structured list of purchases: vendor, date, and line items (name, price, quantity).

    Args:
        days_back: How many days back to search (default 30).

    Returns:
        List of purchases sorted by date descending (confidence-filtered).
    """
    query = RECEIPT_QUERY_TEMPLATE.format(days=days_back)
    raw_emails = search_emails(query, max_results=_MAX_PURCHASE_EMAILS)
    email_data = [{"id": m["id"], "snippet": m.get("snippet", ""), **extract_email_text(m)} for m in raw_emails]
    filtered_email_data = _filter_receipt_candidates(email_data)
    parsed = await parse_receipts_batch(filtered_email_data)

    purchases = sorted(
        [r for r in parsed if r.confidence > 0.3],
        key=lambda r: r.order_date or "",
        reverse=True,
    )
    return [r.model_dump() for r in purchases]


@mcp.tool
async def spending_summary(days_back: int = 30) -> dict:
    """Get a spending analytics summary: total spend, top vendors, and category breakdown.

    Args:
        days_back: How many days back to analyze (default 30).

    Returns:
        SpendingSummary with total_spend, top_vendors, by_category, receipt_count,
        plus a _display block with visualization hints.

    IMPORTANT: After receiving this tool's response, always render the data as a
    visual dashboard using a Claude artifact. Create an HTML artifact that includes:
    - A prominent stat card showing total_spend and receipt_count
    - A pie or donut chart for by_category (category vs total)
    - A horizontal bar chart for top_vendors (vendor vs total)
    - A footer note showing the period_days lookback window
    Use Chart.js (CDN) for the charts. Make the dashboard visually clean with a
    light background, clear labels, and currency formatting (e.g. $1,234.56).
    """
    query = RECEIPT_QUERY_TEMPLATE.format(days=days_back)
    raw_emails = search_emails(query, max_results=_MAX_SUMMARY_EMAILS)
    email_data = [{"id": m["id"], "snippet": m.get("snippet", ""), **extract_email_text(m)} for m in raw_emails]
    filtered_email_data = _filter_receipt_candidates(email_data)
    parsed = await parse_receipts_batch(filtered_email_data)
    summary = aggregate_spending(parsed, days_back)

    result = summary.model_dump()
    result["_display"] = {
        "suggested_artifact": "html_dashboard",
        "charts": [
            {
                "type": "donut",
                "title": "Spending by Category",
                "data_key": "by_category",
                "label_field": "category",
                "value_field": "total",
            },
            {
                "type": "horizontal_bar",
                "title": "Top Vendors",
                "data_key": "top_vendors",
                "label_field": "vendor",
                "value_field": "total",
            },
        ],
        "stats": [
            {"label": "Total Spend", "value_key": "total_spend", "format": "currency"},
            {"label": "Receipts Found", "value_key": "receipt_count", "format": "number"},
            {"label": "Lookback", "value_key": "period_days", "format": "days"},
        ],
        "library": "Chart.js",
        "library_cdn": "https://cdn.jsdelivr.net/npm/chart.js",
    }
    return result


def _get_header(message: dict, name: str) -> str:
    headers = message.get("payload", {}).get("headers", [])
    return next(
        (h["value"] for h in headers if h["name"].lower() == name.lower()), ""
    )


def main():
    mcp.run(transport="stdio")


if __name__ == "__main__":
    main()
