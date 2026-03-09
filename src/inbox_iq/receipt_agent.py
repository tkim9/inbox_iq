import asyncio
import json
import logging
from collections import defaultdict

import anthropic

from .models import LineItem, ParsedReceipt, SpendingSummary
from .prompts import PARSER_SYSTEM_PROMPT

logger = logging.getLogger(__name__)

# Cap concurrent Anthropic API calls to avoid rate limiting
_SEMAPHORE_LIMIT = 10


async def parse_single_receipt(
    client: anthropic.AsyncAnthropic,
    email_data: dict,
    semaphore: asyncio.Semaphore,
) -> ParsedReceipt | None:
    """
    Sub-agent: single-turn Haiku call that extracts receipt data from one email.
    Returns ParsedReceipt or None on parse/validation failure.
    """
    email_id = email_data.get("id", "unknown")
    subject = email_data.get("subject", "")
    body = email_data.get("body_text", "")[:4000]  # truncate to keep context small
    date_received = email_data.get("date", "")

    user_message = (
        f"Email ID: {email_id}\n"
        f"Subject: {subject}\n"
        f"Date received: {date_received}\n\n"
        f"Body:\n{body}"
    )

    async with semaphore:
        try:
            response = await client.messages.create(
                model="claude-haiku-4-5-20251001",
                max_tokens=1024,
                system=PARSER_SYSTEM_PROMPT,
                messages=[{"role": "user", "content": user_message}],
            )
            raw_text = response.content[0].text.strip()

            # Strip markdown code fences if present
            if raw_text.startswith("```"):
                raw_text = raw_text.split("```")[1]
                if raw_text.startswith("json"):
                    raw_text = raw_text[4:]

            data = json.loads(raw_text)
            data["email_id"] = email_id  # ensure ID is always set
            data["raw_subject"] = subject
            return ParsedReceipt.model_validate(data)

        except json.JSONDecodeError as e:
            logger.warning("JSON parse error for email %s: %s", email_id, e)
            return None
        except Exception as e:
            logger.warning("Failed to parse receipt for email %s: %s", email_id, e)
            return None


async def parse_receipts_batch(emails: list[dict]) -> list[ParsedReceipt]:
    """
    Orchestrator: fan-out parallel sub-agent calls for a batch of emails.
    Returns only successfully parsed receipts.
    """
    if not emails:
        return []

    client = anthropic.AsyncAnthropic()
    semaphore = asyncio.Semaphore(_SEMAPHORE_LIMIT)

    tasks = [parse_single_receipt(client, email, semaphore) for email in emails]
    results = await asyncio.gather(*tasks, return_exceptions=True)

    parsed = []
    for r in results:
        if isinstance(r, ParsedReceipt):
            parsed.append(r)
        elif isinstance(r, Exception):
            logger.warning("Sub-agent raised exception: %s", r)

    logger.info("Parsed %d/%d receipts", len(parsed), len(emails))
    return parsed


def aggregate_spending(receipts: list[ParsedReceipt], days_back: int) -> SpendingSummary:
    """Pure Python aggregation — no LLM needed."""
    # Only include receipts with actual purchase data (confidence > 0.3, has amount)
    valid = [r for r in receipts if r.confidence > 0.3 and r.total_amount is not None]
    unparseable = len(receipts) - len(valid)

    total_spend = sum(r.total_amount for r in valid)

    # Group by vendor
    vendor_totals: dict[str, dict] = defaultdict(lambda: {"total": 0.0, "count": 0})
    for r in valid:
        vendor_totals[r.vendor]["total"] += r.total_amount
        vendor_totals[r.vendor]["count"] += 1

    top_vendors = sorted(
        [{"vendor": v, **data} for v, data in vendor_totals.items()],
        key=lambda x: x["total"],
        reverse=True,
    )[:5]

    # Group by category
    category_totals: dict[str, float] = defaultdict(float)
    for r in valid:
        cat = r.category or "Other"
        category_totals[cat] += r.total_amount

    by_category = sorted(
        [{"category": c, "total": t} for c, t in category_totals.items()],
        key=lambda x: x["total"],
        reverse=True,
    )

    return SpendingSummary(
        period_days=days_back,
        total_spend=round(total_spend, 2),
        top_vendors=top_vendors,
        by_category=by_category,
        receipt_count=len(valid),
        unparseable_count=unparseable,
    )
