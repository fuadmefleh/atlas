"""Spending analytics for the Analytics page: one call returns everything for a period.

Money model: an order's *total* (after tax, fees and tips) is what you spent;
its items' line totals are the pre-tax split by category. The gap between the
two is reported as "Tax, fees & tips" so monthly stacks add up to real spend.
"""

from __future__ import annotations

from collections import defaultdict
from datetime import date, datetime, timedelta
from typing import Any, Dict, List, Optional, Set, Tuple

import rocketmoney
from database import AMAZON_DB, GENERIC_DB, ITEM_RENAMES_DB, ROCKETMONEY_DB, WALMART_DB, get_db_connection, load_item_notes, load_item_renames

UNCATEGORIZED = {"Other", "", None}
OVERHEAD = "Tax, fees & tips"


def _iso(d: Optional[str]) -> Optional[str]:
    if not d:
        return None
    d = d.strip()[:10]
    try:
        datetime.strptime(d, "%Y-%m-%d")
        return d
    except ValueError:
        return None


def _load() -> Tuple[List[Dict[str, Any]], List[Dict[str, Any]]]:
    """All store orders and their items, keyed by the site's order ids."""
    orders: List[Dict[str, Any]] = []
    items: List[Dict[str, Any]] = []
    renames = load_item_renames(ITEM_RENAMES_DB)
    notes = load_item_notes(ITEM_RENAMES_DB)

    for path, prefix, store in ((AMAZON_DB, "amazon_", "Amazon"), (WALMART_DB, "walmart_", "Walmart")):
        conn = get_db_connection(path)
        if not conn:
            continue
        try:
            cols = {r[1] for r in conn.execute("PRAGMA table_info(orders)")}
            tip = "tip" if "tip" in cols else "NULL"
            for r in conn.execute(
                f"SELECT order_id, order_date, total_amount, subtotal, tax, shipping, {tip} AS tip FROM orders"
            ):
                d = _iso(r["order_date"])
                if not d:
                    continue
                total = r["total_amount"] or 0.0
                if total <= 0:
                    total = sum(v or 0.0 for v in (r["subtotal"], r["tax"], r["shipping"], r["tip"]))
                orders.append({"id": prefix + r["order_id"], "date": d, "store": store, "total": total,
                               "tip": r["tip"] or 0.0, "tax": r["tax"]})
            for r in conn.execute(
                "SELECT oi.order_id, oi.item_name, oi.quantity, oi.unit_price, oi.total_price, oi.category, "
                "o.order_date FROM order_items oi JOIN orders o ON o.order_id = oi.order_id"
            ):
                d = _iso(r["order_date"])
                if not d or not r["item_name"]:
                    continue
                items.append({"order_id": prefix + r["order_id"], "date": d, "store": store,
                              "name": renames.get(r["item_name"], r["item_name"]), "orig": r["item_name"],
                              "note": notes.get((prefix + r["order_id"], r["item_name"])),
                              "qty": r["quantity"] or 1,
                              "unit": r["unit_price"], "total": r["total_price"] or 0.0,
                              "category": r["category"] or "Other"})
        finally:
            conn.close()

    conn = get_db_connection(GENERIC_DB)
    if conn:
        try:
            for r in conn.execute("SELECT id, vendor, order_date, total_amount FROM orders"):
                d = _iso(r["order_date"])
                if d:
                    orders.append({"id": f"gen_{r['id']}", "date": d, "store": r["vendor"],
                                   "total": r["total_amount"] or 0.0, "tip": 0.0, "tax": None})
            for r in conn.execute(
                "SELECT o.id, o.vendor, o.order_date, oi.item_name, oi.quantity, oi.unit_price, "
                "oi.total_price, oi.category FROM order_items oi JOIN orders o ON o.id = oi.order_pk"
            ):
                d = _iso(r["order_date"])
                if d and r["item_name"]:
                    items.append({"order_id": f"gen_{r['id']}", "date": d, "store": r["vendor"],
                                  "name": renames.get(r["item_name"], r["item_name"]), "orig": r["item_name"],
                                  "note": notes.get((f"gen_{r['id']}", r["item_name"])),
                                  "qty": r["quantity"] or 1,
                                  "unit": r["unit_price"], "total": r["total_price"] or 0.0,
                                  "category": r["category"] or "Other"})
        finally:
            conn.close()

    # Rocket Money: bank/card spending. Amazon/Walmart charges only fill months
    # with no imported orders for that store, so nothing is counted twice.
    covered: Dict[str, set] = defaultdict(set)
    for o in orders:
        covered[o["store"]].add(o["date"][:7])
    for t in rocketmoney.spending(ROCKETMONEY_DB, covered):
        d = _iso(t["date"])
        if not d:
            continue
        oid = t["oid"]
        yearly = d[:4] if t["yearly"] else None
        orders.append({"id": oid, "date": d, "store": t["store"], "total": t["amount"], "tip": 0.0, "tax": None,
                       "yearly": yearly})
        # An itemized charge contributes its items; the charge minus them is overhead.
        for line in rocketmoney.lines_of(t):
            items.append({"order_id": oid, "date": d, "store": t["store"], "name": line["name"], "qty": line["qty"],
                          "unit": None, "total": line["amount"], "category": line["category"],
                          "rm_id": t["id"], "item_id": line["item_id"], "yearly": yearly, "note": line.get("note"),
                          "txn_name": t["name"] if t.get("items") else None})
    return orders, items


def _in_period(x: Dict[str, Any], start: str, end: str) -> bool:
    """Whether an order/item falls in [start, end]. A yearly expense isn't in any month:
    it belongs to its year's "Yearly" period, so it counts only when the range
    covers that whole year."""
    y = x.get("yearly")
    if y:
        return start <= f"{y}-01-01" and end >= f"{y}-12-31"
    return start <= x["date"] <= end


def _month_of(x: Dict[str, Any]) -> str:
    """The month bucket: 'YYYY-MM', or 'YYYY-13' for a yearly expense."""
    return f"{x['yearly']}-13" if x.get("yearly") else x["date"][:7]


def _months_between(start: str, end: str) -> List[str]:
    y, m = int(start[:4]), int(start[5:7])
    ey, em = int(end[:4]), int(end[5:7])
    out = []
    while (y, m) <= (ey, em):
        out.append(f"{y:04d}-{m:02d}")
        m += 1
        if m > 12:
            y, m = y + 1, 1
    return out


def _gap_ranges(missing: List[str], months: List[str]) -> List[Dict[str, Any]]:
    """Collapse missing months into runs like {"from": "2026-03", "to": "2026-10", "months": 8}.

    The current (possibly just-started) month is never a gap.
    """
    current = date.today().strftime("%Y-%m")
    missing_set = {m for m in missing if m != current}
    runs: List[Dict[str, Any]] = []
    for m in months:
        if m in missing_set:
            if runs and runs[-1]["_open"]:
                runs[-1]["to"] = m
                runs[-1]["months"] += 1
            else:
                runs.append({"from": m, "to": m, "months": 1, "_open": True})
        elif runs:
            runs[-1]["_open"] = False
    for r in runs:
        r.pop("_open")
    return runs


def _pct(cur: float, prev: float) -> Optional[float]:
    return round((cur - prev) / prev * 100, 1) if prev > 0 else None


def _norm_name(n: str) -> str:
    return " ".join(n.lower().split())


def get_analytics(start: Optional[str], end: Optional[str], store: Optional[str] = None) -> Dict[str, Any]:
    orders, items = _load()
    all_stores = sorted({o["store"] for o in orders})
    if store:
        orders = [o for o in orders if o["store"] == store]
        items = [i for i in items if i["store"] == store]

    today = date.today().isoformat()
    first = min((o["date"] for o in orders), default=today)
    start = _iso(start) or first
    end = _iso(end) or today
    if start > end:
        start, end = end, start

    # Previous period: same length, immediately before.
    s_dt, e_dt = date.fromisoformat(start), date.fromisoformat(end)
    span = (e_dt - s_dt).days + 1
    p_end = (s_dt - timedelta(days=1)).isoformat()
    p_start = (s_dt - timedelta(days=span)).isoformat()

    cur_o = [o for o in orders if _in_period(o, start, end)]
    prev_o = [o for o in orders if _in_period(o, p_start, p_end)]
    cur_i = [i for i in items if _in_period(i, start, end)]
    prev_i = [i for i in items if _in_period(i, p_start, p_end)]

    total = sum(o["total"] for o in cur_o)
    prev_total = sum(o["total"] for o in prev_o)
    item_spend = sum(i["total"] for i in cur_i)
    tips = sum(o["tip"] for o in cur_o)
    months_span = _months_between(max(start, first), end)
    # Months with no orders at all are almost always a missing export, not a
    # month of zero spending, so averages use months that have data and the
    # gaps are reported separately.
    active_months = sorted({o["date"][:7] for o in cur_o})
    n_months = max(len(active_months), 1)
    gaps = _gap_ranges([m for m in months_span if m not in set(active_months)], months_span)

    kpis = {
        "total": round(total, 2),
        "prev_total": round(prev_total, 2),
        "total_change_pct": _pct(total, prev_total),
        "orders": len(cur_o),
        "prev_orders": len(prev_o),
        "avg_order": round(total / len(cur_o), 2) if cur_o else 0.0,
        "per_month": round(total / n_months, 2),
        "months": n_months,
        "months_in_range": len(months_span),
        "item_spend": round(item_spend, 2),
        "overhead": round(max(total - item_spend, 0.0), 2),
        "tips": round(tips, 2),
        "units": sum(i["qty"] for i in cur_i),
    }

    # ---- categories ------------------------------------------------------
    cat_cur: Dict[str, Dict[str, Any]] = defaultdict(lambda: {"spend": 0.0, "units": 0, "items": defaultdict(lambda: [0.0, 0])})
    for i in cur_i:
        c = cat_cur[i["category"]]
        c["spend"] += i["total"]
        c["units"] += i["qty"]
        c["items"][i["name"]][0] += i["total"]
        c["items"][i["name"]][1] += i["qty"]
    cat_prev: Dict[str, float] = defaultdict(float)
    for i in prev_i:
        cat_prev[i["category"]] += i["total"]
    categories = []
    for name, c in cat_cur.items():
        top = sorted(c["items"].items(), key=lambda kv: -kv[1][0])[:6]
        categories.append({
            "category": name,
            "spend": round(c["spend"], 2),
            "prev_spend": round(cat_prev.get(name, 0.0), 2),
            "change_pct": _pct(c["spend"], cat_prev.get(name, 0.0)),
            "share": round(c["spend"] / item_spend * 100, 1) if item_spend else 0.0,
            "units": c["units"],
            "top_items": [{"name": n, "spend": round(v[0], 2), "qty": v[1]} for n, v in top],
        })
    categories.sort(key=lambda c: -c["spend"])

    # ---- monthly trend (trailing 12 months, or the whole range if longer) --
    # Exactly 12 calendar months ending with the range's last month.
    ey, em = int(end[:4]), int(end[5:7]) - 11
    while em < 1:
        ey, em = ey - 1, em + 12
    window_start = f"{ey:04d}-{em:02d}-01"
    chart_start = start if start < window_start else window_start
    chart_months = _months_between(max(chart_start, first[:7] + "-01"), end)
    m_items: Dict[str, Dict[str, float]] = defaultdict(lambda: defaultdict(float))
    m_total: Dict[str, float] = defaultdict(float)
    m_orders: Dict[str, int] = defaultdict(int)
    for i in items:  # yearly expenses ('YYYY-13') sit outside the month bars
        if _month_of(i) in chart_months:
            m_items[_month_of(i)][i["category"]] += i["total"]
    for o in orders:
        if _month_of(o) in chart_months:
            m_total[_month_of(o)] += o["total"]
            m_orders[_month_of(o)] += 1
    monthly = []
    for m in chart_months:
        by_cat = {k: round(v, 2) for k, v in m_items[m].items()}
        overhead = max(m_total[m] - sum(m_items[m].values()), 0.0)
        monthly.append({
            "month": m,
            "total": round(m_total[m], 2),
            "orders": m_orders[m],
            "by_category": by_cat,
            "overhead": round(overhead, 2),
            "in_range": start[:7] <= m <= end[:7],
        })

    # ---- stores ------------------------------------------------------------
    st_cur: Dict[str, List[float]] = defaultdict(lambda: [0.0, 0])
    for o in cur_o:
        st_cur[o["store"]][0] += o["total"]
        st_cur[o["store"]][1] += 1
    st_prev: Dict[str, float] = defaultdict(float)
    for o in prev_o:
        st_prev[o["store"]] += o["total"]
    stores = sorted(
        ({"store": s, "spend": round(v[0], 2), "orders": int(v[1]),
          "share": round(v[0] / total * 100, 1) if total else 0.0,
          "prev_spend": round(st_prev.get(s, 0.0), 2), "change_pct": _pct(v[0], st_prev.get(s, 0.0))}
         for s, v in st_cur.items()),
        key=lambda s: -s["spend"],
    )

    # ---- items -------------------------------------------------------------
    grouped: Dict[str, Dict[str, Any]] = {}
    for i in cur_i:
        g = grouped.setdefault(_norm_name(i["name"]), {
            "name": i["name"], "category": i["category"], "spend": 0.0, "qty": 0,
            "purchases": 0, "last_date": i["date"], "stores": set(),
        })
        g["spend"] += i["total"]
        g["qty"] += i["qty"]
        g["purchases"] += 1
        g["last_date"] = max(g["last_date"], i["date"])
        g["stores"].add(i["store"])
    for g in grouped.values():
        g["spend"] = round(g["spend"], 2)
        g["stores"] = sorted(g["stores"])
    top_items = sorted(grouped.values(), key=lambda g: -g["spend"])[:15]
    frequent = sorted(grouped.values(), key=lambda g: (-g["purchases"], -g["spend"]))[:15]

    biggest = sorted(cur_i, key=lambda i: -i["total"])[:10]
    biggest = [{"name": i["name"], "spend": round(i["total"], 2), "qty": i["qty"], "date": i["date"],
                "store": i["store"], "category": i["category"], "order_id": i["order_id"]} for i in biggest]

    # ---- price watch (all-time; real per-line prices only) ------------------
    # Amazon's order-history CSV splits an order's subtotal evenly across its
    # items, so those "prices" aren't real and are left out here.
    hist: Dict[str, List[Tuple[str, float, str]]] = defaultdict(list)
    for i in items:
        if i["store"] == "Amazon" or not i["unit"] or i["unit"] <= 0:
            continue
        hist[_norm_name(i["name"])].append((i["date"], float(i["unit"]), i["name"]))
    price_watch = []
    for rows in hist.values():
        if len(rows) < 3:
            continue
        rows.sort()
        (d0, p0, name), (d1, p1, _) = rows[0], rows[-1]
        if (date.fromisoformat(d1) - date.fromisoformat(d0)).days < 30 or p0 <= 0:
            continue
        change = (p1 - p0) / p0 * 100
        if abs(change) < 5:
            continue
        price_watch.append({"name": name, "first_price": round(p0, 2), "first_date": d0,
                            "last_price": round(p1, 2), "last_date": d1,
                            "change_pct": round(change, 1), "purchases": len(rows)})
    price_watch.sort(key=lambda r: -abs(r["change_pct"]))

    uncategorized = sum(i["total"] for i in cur_i if i["category"] in UNCATEGORIZED)

    return {
        "range": {"start": start, "end": end, "prev_start": p_start, "prev_end": p_end},
        "store": store,
        "stores_available": all_stores,
        "kpis": kpis,
        "monthly": monthly,
        "categories": categories,
        "stores": stores,
        "top_items": top_items,
        "frequent": frequent,
        "biggest": biggest,
        "price_watch": price_watch[:12],
        "gaps": gaps,
        "uncategorized": {"spend": round(uncategorized, 2),
                          "share": round(uncategorized / item_spend * 100, 1) if item_spend else 0.0},
    }


# ---------------------------------------------------------------------------
# Records › Breakdown: "what did I spend on, by category, in this period?"
# ---------------------------------------------------------------------------

def _shift_month(ym: str, n: int) -> str:
    y, m = int(ym[:4]), int(ym[5:7]) + n
    while m < 1:
        y, m = y - 1, m + 12
    while m > 12:
        y, m = y + 1, m - 12
    return f"{y:04d}-{m:02d}"


def get_category_breakdown(start: Optional[str], end: Optional[str], store: Optional[str] = None,
                           matrix_months: int = 12, yearly: Optional[str] = None) -> Dict[str, Any]:
    """Every category's spend in [start, end], with its line items, how it compares with
    the previous period of the same length and with a typical month, plus a
    month × category grid of the ``matrix_months`` months ending with ``end``.

    ``yearly="2025"`` asks for that year's Yearly period instead: just the charges
    marked as yearly expenses (compared with the year before). Those charges are
    otherwise left out of month and quarter ranges, and counted in any range
    covering their whole year.

    Category amounts are pre-tax item totals; the order-total remainder is the
    "Tax, fees & tips" row, so the rows add up to what was actually spent.
    """
    orders, items = _load()
    all_orders, all_items = orders, items
    all_stores = sorted({o["store"] for o in orders})
    if store:
        orders = [o for o in orders if o["store"] == store]
        items = [i for i in items if i["store"] == store]

    today = date.today()
    year = yearly if yearly and len(yearly) == 4 and yearly.isdigit() else None
    if year:
        start, end = f"{year}-01-01", f"{year}-12-31"
        prev_year = str(int(year) - 1)
        p_start, p_end = f"{prev_year}-01-01", f"{prev_year}-12-31"
        cur_o = [o for o in orders if o.get("yearly") == year]
        cur_i = [i for i in items if i.get("yearly") == year]
        prev_o = [o for o in orders if o.get("yearly") == prev_year]
        prev_i = [i for i in items if i.get("yearly") == prev_year]
    else:
        start = _iso(start) or today.replace(day=1).isoformat()
        end = _iso(end) or today.isoformat()
        if start > end:
            start, end = end, start
        s_dt, e_dt = date.fromisoformat(start), date.fromisoformat(end)
        span = (e_dt - s_dt).days + 1
        p_end = (s_dt - timedelta(days=1)).isoformat()
        p_start = (s_dt - timedelta(days=span)).isoformat()
        cur_o = [o for o in orders if _in_period(o, start, end)]
        cur_i = [i for i in items if _in_period(i, start, end)]
        prev_o = [o for o in orders if _in_period(o, p_start, p_end)]
        prev_i = [i for i in items if _in_period(i, p_start, p_end)]

    total = sum(o["total"] for o in cur_o)
    item_spend = sum(i["total"] for i in cur_i)
    prev_total = sum(o["total"] for o in prev_o)
    prev_item_spend = sum(i["total"] for i in prev_i)

    # Typical: for a month range, the per-category average over the 6 months before
    # it that have any orders (a month with no data is a missing export, not $0),
    # scaled to the range's length; yearly expenses aren't part of any month.
    # For a Yearly period, the average of the up-to-3 years before that had any.
    base_sum: Dict[str, float] = defaultdict(float)
    if year:
        prior = [str(int(year) - k) for k in (1, 2, 3)]
        active = {i["yearly"] for i in items if i.get("yearly") in prior}
        for i in items:
            if i.get("yearly") in active:
                base_sum[i["category"]] += i["total"]
        n_base, scale = len(active), 1
    else:
        base_months = [_shift_month(start[:7], -k) for k in range(1, 7)]
        active = {o["date"][:7] for o in orders if not o.get("yearly") and o["date"][:7] in base_months}
        for i in items:
            if not i.get("yearly") and i["date"][:7] in active:
                base_sum[i["category"]] += i["total"]
        n_base, scale = len(active), len(_months_between(start, end))

    by_cat: Dict[str, Dict[str, Any]] = {}
    for i in sorted(cur_i, key=lambda i: (i["date"], i["name"])):
        c = by_cat.setdefault(i["category"], {"spend": 0.0, "units": 0, "orders": set(), "lines": []})
        c["spend"] += i["total"]
        c["units"] += i["qty"]
        c["orders"].add(i["order_id"])
        c["lines"].append({"date": i["date"], "name": i["name"], "store": i["store"], "qty": i["qty"],
                           "unit": round(i["unit"], 2) if i["unit"] else None,
                           "total": round(i["total"], 2), "order_id": i["order_id"],
                           "rm_id": i.get("rm_id"), "item_id": i.get("item_id"), "yearly": i.get("yearly"), "note": i.get("note"),
                           "txn_name": i.get("txn_name"), "orig": i.get("orig")})
    prev_cat: Dict[str, float] = defaultdict(float)
    for i in prev_i:
        prev_cat[i["category"]] += i["total"]

    categories = []
    for name in set(by_cat) | set(prev_cat):
        c = by_cat.get(name, {"spend": 0.0, "units": 0, "orders": set(), "lines": []})
        typical = base_sum.get(name, 0.0) / n_base * scale if n_base else None
        categories.append({
            "category": name,
            "spend": round(c["spend"], 2),
            "share": round(c["spend"] / item_spend * 100, 1) if item_spend else 0.0,
            "units": c["units"],
            "orders": len(c["orders"]),
            "prev_spend": round(prev_cat.get(name, 0.0), 2),
            "change": round(c["spend"] - prev_cat.get(name, 0.0), 2),
            "change_pct": _pct(c["spend"], prev_cat.get(name, 0.0)),
            "typical": round(typical, 2) if typical is not None else None,
            "lines": sorted(c["lines"], key=lambda l: -l["total"]),
        })
    categories.sort(key=lambda c: (-c["spend"], -c["prev_spend"]))

    overhead = round(max(total - item_spend, 0.0), 2)
    prev_overhead = round(max(prev_total - prev_item_spend, 0.0), 2)

    # Yearly expenses: how much of this range is yearly, and how much was charged
    # inside it but moved out to a Yearly period (month and quarter views).
    yearly_in = sum(o["total"] for o in cur_o if o.get("yearly"))
    moved_out = [o for o in orders if o.get("yearly") and start <= o["date"] <= end and not _in_period(o, start, end)]

    # Month × category grid, ending with the period's last month, with each year's
    # Yearly column ('YYYY-13') after its December (or at the end).
    months = [_shift_month(end[:7], -k) for k in range(matrix_months - 1, -1, -1)]
    columns: List[str] = []
    for m in months:
        columns.append(m)
        if m.endswith("-12"):
            columns.append(f"{m[:4]}-13")
    if f"{months[-1][:4]}-13" not in columns:
        columns.append(f"{months[-1][:4]}-13")
    cset = set(columns)
    cells: Dict[str, Dict[str, float]] = defaultdict(lambda: defaultdict(float))
    m_total: Dict[str, float] = defaultdict(float)
    m_any: Set[str] = set()
    for i in items:
        if _month_of(i) in cset:
            cells[i["category"]][_month_of(i)] += i["total"]
    for o in orders:
        if _month_of(o) in cset:
            m_total[_month_of(o)] += o["total"]
            m_any.add(_month_of(o))
    rows = []
    for name, by_m in cells.items():
        vals = [round(by_m.get(m, 0.0), 2) for m in columns]
        rows.append({"category": name, "values": vals, "total": round(sum(vals), 2)})
    rows.sort(key=lambda r: -r["total"])

    # Income and what was saved (income − spending). Not for one store's view, and
    # the Yearly period has no income of its own.
    income_on = not store
    inc = rocketmoney.income(ROCKETMONEY_DB) if income_on else []
    if income_on and not year:
        cur_inc = sorted((x for x in inc if start <= x["date"] <= end), key=lambda x: x["date"], reverse=True)
        income_total = round(sum(x["amount"] for x in cur_inc), 2)
        prev_income = round(sum(x["amount"] for x in inc if p_start <= x["date"] <= p_end), 2)
    else:
        cur_inc, income_total, prev_income = [], None, None
    saved = round(income_total - total, 2) if income_total is not None else None
    m_income: Dict[str, float] = defaultdict(float)
    for x in inc:
        if x["date"][:7] in cset:
            m_income[x["date"][:7]] += x["amount"]

    # Your budgets for this period (monthly budget × months; none for the Yearly period).
    budget_total = None
    projection = None
    if not year:
        import budget as _budget
        try:
            pb = _budget.period_budgets(all_orders, all_items, _months_between(start, end))
        except Exception:  # a broken budget file shouldn't take Breakdown down
            pb = None
        if pb:
            budget_total = round(sum(b["amount"] for b in pb["budgets"].values()), 2)
            for c in categories:
                b = pb["budgets"][pb["resolve"](c["category"])]
                c["budget"] = {**b, "own": b["name"] == c["category"]}
            # If every budget gets fully used (one already over counts at what was
            # actually spent): what's left to spend, and what that leaves saved.
            bs = list(pb["budgets"].values())
            left = sum(max(b["amount"] - b["spent"], 0.0) for b in bs)
            over = sum(max(b["spent"] - b["amount"], 0.0) for b in bs)
            spend_if_used = sum(max(b["amount"], b["spent"]) for b in bs)
            projection = {
                "budget_left": round(left, 2),
                "over_budget": round(over, 2),
                "over_count": sum(1 for b in bs if b["spent"] > b["amount"] + 0.005),
                "spend_if_used": round(spend_if_used, 2),
                "spent": round(sum(b["spent"] for b in bs), 2),
                "saved_if_used": round(income_total - spend_if_used, 2) if income_total is not None else None,
            }

    return {
        "budget_total": budget_total,
        "projection": projection,
        "income": [{k: x[k] for k in ("id", "date", "name", "amount", "account", "note", "manual")} for x in cur_inc],
        "range": {"start": start, "end": end, "prev_start": p_start, "prev_end": p_end},
        "yearly": year,
        "store": store,
        "stores_available": all_stores,
        "summary": {
            "total": round(total, 2), "prev_total": round(prev_total, 2),
            "change_pct": _pct(total, prev_total),
            "item_spend": round(item_spend, 2), "overhead": overhead, "prev_overhead": prev_overhead,
            "orders": len(cur_o), "prev_orders": len(prev_o),
            "categories": sum(1 for c in categories if c["spend"] > 0),
            "typical_months": n_base,
            "yearly_spend": round(yearly_in, 2),
            "income": income_total, "prev_income": prev_income, "saved": saved,
            "prev_saved": round(prev_income - prev_total, 2) if prev_income is not None else None,
            "savings_rate": round(saved / income_total * 100, 1) if saved is not None and income_total > 0 else None,
            "moved_to_yearly": {"total": round(sum(o["total"] for o in moved_out), 2), "count": len(moved_out),
                                "years": sorted({o["yearly"] for o in moved_out})},
        },
        "categories": categories,
        "matrix": {
            "months": columns,
            "has_data": [m in m_any for m in columns],
            "totals": [round(m_total.get(m, 0.0), 2) for m in columns],
            # Per month: income and what was saved (None where it doesn't apply:
            # a Yearly column, or a single store's view).
            "income": [None if (not income_on or m.endswith("-13")) else round(m_income.get(m, 0.0), 2) for m in columns],
            "saved": [None if (not income_on or m.endswith("-13")) else round(m_income.get(m, 0.0) - m_total.get(m, 0.0), 2)
                      for m in columns],
            "rows": rows,
        },
    }
