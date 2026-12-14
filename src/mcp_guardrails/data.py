"""Synthetic sample data for a fictional coffee-equipment shop.

Nothing here is real: the shop, products, sales and policies are made up so the server has
something to serve. Sales are computed from a fixed formula, so every run returns the same numbers.
"""

from __future__ import annotations

import re
from typing import Any

PRODUCTS: list[dict[str, Any]] = [
    {"id": "P1", "name": "Pour-over kettle", "category": "brewing", "price": 49.00},
    {"id": "P2", "name": "Burr grinder", "category": "grinding", "price": 129.00},
    {"id": "P3", "name": "Espresso tamper", "category": "espresso", "price": 24.50},
    {"id": "P4", "name": "Milk pitcher", "category": "espresso", "price": 18.00},
    {"id": "P5", "name": "Scale with timer", "category": "brewing", "price": 39.90},
]

_BASE_UNITS = {"P1": 120, "P2": 45, "P3": 80, "P4": 95, "P5": 60}
_MONTH_FACTOR = {
    "2026-01": 1.00,
    "2026-02": 0.90,
    "2026-03": 1.05,
    "2026-04": 1.10,
    "2026-05": 1.20,
    "2026-06": 1.15,
}
MONTHS = list(_MONTH_FACTOR)

DOCS: list[dict[str, str]] = [
    {
        "slug": "returns",
        "title": "Returns policy",
        "text": "Unused items can be returned within 30 days of delivery for a full refund. "
        "Opened grinders can be returned within 14 days if they are in working order. "
        "Refunds go back to the original payment method within 5 business days.",
    },
    {
        "slug": "shipping",
        "title": "Shipping",
        "text": "Orders over 75 dollars ship free. Smaller orders pay a flat 6.50 dollar shipping fee. "
        "Orders placed before noon ship the same day.",
    },
    {
        "slug": "warranty",
        "title": "Warranty",
        "text": "Grinders and kettles have a 2 year warranty against manufacturing defects. "
        "Accessories such as tampers and pitchers have a 1 year warranty. "
        "Warranty claims need the order number.",
    },
]


def list_products(category: str | None = None) -> list[dict[str, Any]]:
    items = PRODUCTS if not category else [p for p in PRODUCTS if p["category"] == category.lower()]
    return [dict(p) for p in items]


def monthly_sales(month: str) -> dict[str, Any] | None:
    """Units and revenue per product for one month, or ``None`` if there's no data for it."""
    factor = _MONTH_FACTOR.get(month)
    if factor is None:
        return None
    lines = []
    for product in PRODUCTS:
        units = round(_BASE_UNITS[product["id"]] * factor)
        lines.append(
            {
                "product_id": product["id"],
                "name": product["name"],
                "units": units,
                "revenue": round(units * product["price"], 2),
            }
        )
    return {
        "month": month,
        "lines": lines,
        "total_units": sum(line["units"] for line in lines),
        "total_revenue": round(sum(line["revenue"] for line in lines), 2),
    }


def search_docs(query: str, limit: int = 3) -> list[dict[str, Any]]:
    """A small keyword search: documents ranked by how many query words they contain."""
    words = {w for w in re.findall(r"[a-z0-9]+", query.lower()) if len(w) > 2}
    scored = []
    for doc in DOCS:
        haystack = re.findall(r"[a-z0-9]+", (doc["title"] + " " + doc["text"]).lower())
        score = sum(haystack.count(w) for w in words)
        if score:
            scored.append((score, doc))
    scored.sort(key=lambda pair: -pair[0])
    return [
        {"source_id": f"doc:{doc['slug']}", "title": doc["title"], "text": doc["text"], "score": score}
        for score, doc in scored[:limit]
    ]
