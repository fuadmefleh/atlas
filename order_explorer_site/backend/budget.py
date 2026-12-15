"""Monthly budget per category.

Your budgets are set on budget categories (Groceries, Dining & Drinks, …). Spending
is counted under the category each item or charge has; a category with no budget of
its own counts toward the budget it's mapped to, or "Everything Else".

Store orders (Amazon, Walmart, …) carry tax, fees and tips on top of their items;
that is split across the order's items in proportion to their totals, so a budget
sees what was actually paid. Yearly expenses aren't in any month, so they're left
out of monthly budgets.
"""

from __future__ import annotations

import sqlite3
from collections import defaultdict
from datetime import date, datetime
from pathlib import Path
from typing import Any, Dict, List, Optional

import analytics
from database import _REPO_ROOT

BUDGET_DB = str(_REPO_ROOT / "data" / "ledger" / "budget.db")
EVERYTHING_ELSE = "Everything Else"

# Your budget (set up from your Rocket Money budget screen on 2026-12-10).
DEFAULT_BUDGETS = [
    ("Auto & Transport", 80), ("Cell Service", 385), ("Charitable Donations", 0),
    ("Dining & Drinks", 200), ("Entertainment & Rec.", 200), ("Furniture", 57),
    ("Groceries", 700), ("Home & Garden", 120), ("Insurance", 230), ("Internet", 95),
    ("Loan Payment", 4415), ("Nedal School", 377), ("Personal Care", 200),
    ("Power and Gas", 500), ("Shopping", 400), ("Software & Tech", 65), ("Water", 120),
    (EVERYTHING_ELSE, 0),
]

# Categories with no budget of their own (mostly store-item categories) → the
# budget they count toward. Anything unlisted counts toward Everything Else.
DEFAULT_MAP = {
    "Food": "Groceries", "Beverages": "Groceries",
    "Household": "Home & Garden",
    "Health": "Personal Care", "Health & Wellness": "Personal Care",
    "Amazon Shopping": "Shopping", "Clothing": "Shopping", "Electronics": "Shopping",
    "Toys": "Shopping", "Books & Media": "Shopping", "Baby & Kids": "Shopping",
    "Pet Supplies": "Shopping", "Pets": "Shopping", "Other": "Shopping",
}

SCHEMA = """
CREATE TABLE IF NOT EXISTS budgets (
    category TEXT PRIMARY KEY,
    amount REAL NOT NULL DEFAULT 0,
    position INTEGER NOT NULL DEFAULT 0
);
CREATE TABLE IF NOT EXISTS budget_map (
    category TEXT PRIMARY KEY,
    budget TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS meta (key TEXT PRIMARY KEY, value TEXT);
"""


def connect(path: Optional[str] = None) -> sqlite3.Connection:
    path = path or BUDGET_DB
    Path(path).parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(path)
    conn.row_factory = sqlite3.Row
    conn.executescript(SCHEMA)
    if not conn.execute("SELECT 1 FROM meta WHERE key = 'seeded'").fetchone():
        conn.executemany("INSERT OR IGNORE INTO budgets (category, amount, position) VALUES (?, ?, ?)",
                         [(c, a, i) for i, (c, a) in enumerate(DEFAULT_BUDGETS)])
        conn.executemany("INSERT OR IGNORE INTO budget_map (category, budget) VALUES (?, ?)", DEFAULT_MAP.items())
        conn.execute("INSERT INTO meta (key, value) VALUES ('seeded', ?)", (datetime.now().isoformat(timespec="seconds"),))
        conn.commit()
    return conn


def _settings(conn) -> tuple:
    budgets = [dict(r) for r in conn.execute("SELECT category, amount FROM budgets ORDER BY position, category")]
    mapping = {r["category"]: r["budget"] for r in conn.execute("SELECT category, budget FROM budget_map")}
    return budgets, mapping


def _resolve(category: str, names: set, mapping: Dict[str, str]) -> str:
    if category in names:
        return category
    target = mapping.get(category)
    return target if target in names else EVERYTHING_ELSE


def _spend_by_category(orders, items) -> Dict[str, Dict[str, float]]:
    """month → category → spend, with each order's tax/fees split across its items."""
    by_order: Dict[str, List[Dict[str, Any]]] = defaultdict(list)
    for i in items:
        if not i.get("yearly"):
            by_order[i["order_id"]].append(i)
    out: Dict[str, Dict[str, float]] = defaultdict(lambda: defaultdict(float))
    for o in orders:
        if o.get("yearly"):
            continue
        month = o["date"][:7]
        its = by_order.get(o["id"], [])
        item_sum = sum(i["total"] for i in its)
        if not its or abs(item_sum) < 0.005:
            out[month]["Uncategorized"] += o["total"]
            continue
        scale = o["total"] / item_sum
        for i in its:
            out[month][i["category"] or "Uncategorized"] += i["total"] * scale
    return out


def _shift(ym: str, n: int) -> str:
    y, m = int(ym[:4]), int(ym[5:7]) + n
    while m < 1:
        y, m = y - 1, m + 12
    while m > 12:
        y, m = y + 1, m - 12
    return f"{y:04d}-{m:02d}"


def get_budget(month: Optional[str] = None, history: int = 6, db_path: Optional[str] = None) -> Dict[str, Any]:
    today = date.today()
    month = month if month and len(month) == 7 else today.strftime("%Y-%m")
    conn = connect(db_path)
    try:
        budgets, mapping = _settings(conn)
    finally:
        conn.close()
    names = {b["category"] for b in budgets}
    if EVERYTHING_ELSE not in names:
        budgets.append({"category": EVERYTHING_ELSE, "amount": 0.0})
        names.add(EVERYTHING_ELSE)

    orders, items = analytics._load()
    spend = _spend_by_category(orders, items)
    past = [_shift(month, -k) for k in range(history, 0, -1)]
    with_data = [m for m in past if spend.get(m)]

    rows: Dict[str, Dict[str, Any]] = {
        b["category"]: {"category": b["category"], "budget": round(b["amount"], 2), "spent": 0.0,
                        "sources": defaultdict(float), "history": {m: 0.0 for m in past}}
        for b in budgets}
    for cat, amt in spend.get(month, {}).items():
        r = rows[_resolve(cat, names, mapping)]
        r["spent"] += amt
        r["sources"][cat] += amt
    for m in past:
        for cat, amt in spend.get(m, {}).items():
            rows[_resolve(cat, names, mapping)]["history"][m] += amt

    out_rows = []
    for b in budgets:
        r = rows[b["category"]]
        spent = round(r["spent"], 2)
        avg = sum(r["history"][m] for m in with_data) / len(with_data) if with_data else None
        out_rows.append({
            "category": r["category"], "budget": r["budget"], "spent": spent,
            "left": round(r["budget"] - spent, 2),
            "pct": round(spent / r["budget"] * 100, 1) if r["budget"] else None,
            "sources": sorted(({"category": c, "spent": round(v, 2)} for c, v in r["sources"].items()
                               if abs(v) >= 0.005), key=lambda s: -s["spent"]),
            "history": [{"month": m, "spent": round(r["history"][m], 2)} for m in past],
            "avg": round(avg, 2) if avg is not None else None,
        })

    # Every spending category seen, and the budget it counts toward.
    seen: Dict[str, float] = defaultdict(float)
    for m in past + [month]:
        for cat, amt in spend.get(m, {}).items():
            seen[cat] += amt
    all_cats = set(seen) | set(mapping)
    categories = sorted(
        ({"category": c, "budget": _resolve(c, names, mapping), "own": c in names,
          "mapped": c in mapping and c not in names, "recent": round(seen.get(c, 0.0), 2)}
         for c in all_cats if c not in names),
        key=lambda x: (-x["recent"], x["category"]))

    y, m = int(month[:4]), int(month[5:7])
    days = (date(y + (m == 12), m % 12 + 1, 1) - date(y, m, 1)).days
    is_current = month == today.strftime("%Y-%m")
    total_budget = round(sum(r["budget"] for r in out_rows), 2)
    total_spent = round(sum(r["spent"] for r in out_rows), 2)
    return {
        "month": month,
        "is_current": is_current,
        "day": today.day if is_current else days,
        "days": days,
        "total_budget": total_budget,
        "total_spent": total_spent,
        "total_left": round(total_budget - total_spent, 2),
        "rows": out_rows,
        "categories": categories,
        "history_months": past,
        "has_data": bool(spend.get(month)),
    }


def period_budgets(orders, items, months: List[str], db_path: Optional[str] = None) -> Dict[str, Any]:
    """Budgets over ``months`` (each monthly budget × the number of months), what was
    spent against each, and which budget every spending category counts toward."""
    conn = connect(db_path)
    try:
        budgets, mapping = _settings(conn)
    finally:
        conn.close()
    names = {b["category"] for b in budgets} | {EVERYTHING_ELSE}
    spend = _spend_by_category(orders, items)
    spent: Dict[str, float] = defaultdict(float)
    seen: set = set()
    for m in months:
        for cat, amt in spend.get(m, {}).items():
            spent[_resolve(cat, names, mapping)] += amt
            seen.add(cat)
    amounts = {b["category"]: b["amount"] for b in budgets}
    amounts.setdefault(EVERYTHING_ELSE, 0.0)
    out = {}
    for name, amt in amounts.items():
        sources = sorted(c for c in seen if _resolve(c, names, mapping) == name)
        out[name] = {"name": name, "amount": round(amt * len(months), 2), "monthly": round(amt, 2),
                     "spent": round(spent.get(name, 0.0), 2), "sources": sources}
    return {"budgets": out, "resolve": lambda cat: _resolve(cat, names, mapping), "months": len(months)}


def save_budgets(rows: List[Dict[str, Any]], db_path: Optional[str] = None) -> None:
    """Replace the budget list (order kept). Everything Else always stays."""
    clean, seen = [], set()
    for r in rows:
        name = str(r.get("category") or "").strip()
        if not name or name.lower() in seen:
            continue
        try:
            amount = round(float(r.get("amount") or 0), 2)
        except (TypeError, ValueError):
            raise ValueError(f"{name}: the budget must be a number")
        if amount < 0:
            raise ValueError(f"{name}: the budget can't be negative")
        seen.add(name.lower())
        clean.append((name, amount))
    if EVERYTHING_ELSE.lower() not in seen:
        clean.append((EVERYTHING_ELSE, 0.0))
    conn = connect(db_path)
    try:
        conn.execute("DELETE FROM budgets")
        conn.executemany("INSERT INTO budgets (category, amount, position) VALUES (?, ?, ?)",
                         [(c, a, i) for i, (c, a) in enumerate(clean)])
        conn.commit()
    finally:
        conn.close()


def set_mapping(category: str, budget: Optional[str], db_path: Optional[str] = None) -> None:
    """Count ``category`` toward ``budget`` (None/Everything Else → drop the mapping)."""
    category = (category or "").strip()
    if not category:
        raise ValueError("Which category?")
    conn = connect(db_path)
    try:
        if not budget or budget == EVERYTHING_ELSE:
            conn.execute("DELETE FROM budget_map WHERE category = ?", (category,))
        else:
            if not conn.execute("SELECT 1 FROM budgets WHERE category = ?", (budget,)).fetchone():
                raise ValueError(f"No budget called “{budget}”")
            conn.execute("INSERT INTO budget_map (category, budget) VALUES (?, ?) "
                         "ON CONFLICT(category) DO UPDATE SET budget = excluded.budget", (category, budget))
        conn.commit()
    finally:
        conn.close()
