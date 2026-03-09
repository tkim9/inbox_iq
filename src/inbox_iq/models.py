from typing import Optional
from pydantic import BaseModel, Field


class LineItem(BaseModel):
    name: str
    price: float
    quantity: int = 1


class ParsedReceipt(BaseModel):
    email_id: str
    vendor: str
    order_date: Optional[str] = None       # ISO date string or None
    total_amount: Optional[float] = None
    currency: str = "USD"
    items: list[LineItem] = Field(default_factory=list)
    category: Optional[str] = None         # Food, Electronics, Clothing, Travel, Subscriptions, Other
    raw_subject: str
    confidence: float = 0.0                # 0.0–1.0; 0.0 = not a receipt


class SpendingSummary(BaseModel):
    period_days: int
    total_spend: float
    currency: str = "USD"
    top_vendors: list[dict] = Field(default_factory=list)   # [{vendor, total, count}]
    by_category: list[dict] = Field(default_factory=list)   # [{category, total}]
    receipt_count: int
    unparseable_count: int
