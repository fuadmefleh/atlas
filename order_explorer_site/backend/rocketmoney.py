"""Rocket Money transactions: a deduplicated import, and which of them count as spending.

Import
------
Each CSV row gets a stable key from the fields Rocket Money doesn't change
after the fact (original date, institution, account number, amount, raw bank
description), plus an occurrence number so two genuinely identical charges on
the same day (two $5 coffees) stay two rows. Re-importing the same file, or a
later export that overlaps it, therefore adds only new transactions; rows seen
before are refreshed (renames, Rocket Money re-categorizations) without
clobbering a category you changed on this site.

Spending
--------
Rocket Money also sees money that isn't spending, and charges that the
Amazon/Walmart order imports already itemize. A transaction counts as spending
unless:
  * it's income, a transfer, a card payment or an investment (by category, or
    a bank-to-credit-card payment by its description), or marked "ignored from everything" in Rocket Money;
  * it's money coming in that isn't a refund (a deposit in an uncategorized
    cash account: Venmo, Zelle, paychecks without a category);
  * it's an Amazon/Walmart charge in a month that store's orders were imported
    for (the orders, with their item categories, win). In months with no
    orders for that store, the bank charges fill the gap.
Refunds (money back in a spending category) count as negative spending.
"""

from __future__ import annotations

import csv
import hashlib
import io
import json
import re
import uuid
import sqlite3
from collections import Counter
from datetime import date, datetime, timedelta
from pathlib import Path
from typing import Any, Dict, Iterable, List, Optional, Set, Tuple

NOT_SPENDING = {
    "Income", "Savings Transfer", "Credit Card Payment", "Internal Transfers", "Investment", "Ignore",
}
SOURCE_LABEL = "Rocket Money"
# Paying off a credit card from the bank. Rocket Money usually tags these "Credit Card
# Payment", but not always; the card's own purchases are already counted, so the
# payment would count them twice. Bills paid by autopay (insurance, store financing)
# are real spending and deliberately don't match.
CARD_PAYMENT = re.compile(
    r"online transfer\b.*\bto wells fargo (cash back|active cash|autograph|reflect|platinum|visa)"
    r"|payment\s*-\s*thank you|crcardpmt|applecard gsbank payment|chase credit crd|"
    r"capital one\s+(mobile|online)?\s*pmt|amex epayment|discover\s+e-?payment",
    re.I,
)

COLUMNS = (
    "date", "original_date", "account_type", "account_name", "account_number", "institution_name",
    "name", "custom_name", "amount", "description", "category", "note", "ignored_from",
    "tax_deductible", "transaction_tags",
)
CSV_HEADERS = {
    "Date": "date", "Original Date": "original_date", "Account Type": "account_type",
    "Account Name": "account_name", "Account Number": "account_number",
    "Institution Name": "institution_name", "Name": "name", "Custom Name": "custom_name",
    "Amount": "amount", "Description": "description", "Category": "category", "Note": "note",
    "Ignored From": "ignored_from", "Tax Deductible": "tax_deductible",
    "Transaction Tags": "transaction_tags",
}
# Fields Rocket Money may legitimately change on a transaction it already exported.
MUTABLE = ("date", "account_name", "name", "custom_name", "note", "ignored_from", "tax_deductible",
           "transaction_tags")

SCHEMA = """
CREATE TABLE IF NOT EXISTS transactions (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    txn_key TEXT NOT NULL UNIQUE,
    date TEXT NOT NULL,
    original_date TEXT,
    account_type TEXT,
    account_name TEXT,
    account_number TEXT,
    institution_name TEXT,
    name TEXT,
    custom_name TEXT,
    amount REAL,
    description TEXT,
    category TEXT,          -- what this site shows (you can change it)
    rm_category TEXT,       -- what Rocket Money said, as of the last import
    note TEXT,
    ignored_from TEXT,
    tax_deductible TEXT,
    transaction_tags TEXT,
    csv_filename TEXT,
    imported_date TEXT
);
CREATE INDEX IF NOT EXISTS idx_date ON transactions(date);
CREATE INDEX IF NOT EXISTS idx_category ON transactions(category);
CREATE INDEX IF NOT EXISTS idx_institution ON transactions(institution_name);
CREATE INDEX IF NOT EXISTS idx_account ON transactions(account_name);

-- Yearly expenses (an HOA due, an annual membership): left out of the month they
-- were charged in and counted in their year's "Yearly" period instead.
-- kind 'charge': one transaction (txn_id); kind 'merchant': every charge whose
-- merchant name matches (digits ignored, so "WMT PLUS 2026" also covers 2027).
DROP TABLE IF EXISTS spread_rules;
CREATE TABLE IF NOT EXISTS yearly_rules (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    kind TEXT NOT NULL CHECK (kind IN ('charge', 'merchant')),
    txn_id INTEGER,
    merchant TEXT,
    label TEXT,
    created TEXT
);
CREATE UNIQUE INDEX IF NOT EXISTS idx_yearly_txn ON yearly_rules(txn_id) WHERE kind = 'charge';
CREATE UNIQUE INDEX IF NOT EXISTS idx_yearly_merchant ON yearly_rules(merchant) WHERE kind = 'merchant';

-- What a charge bought (a receipt typed in): each line has its own category. The
-- charge minus the lines is tax/fees; lines adding up to more than the charge
-- leave a negative "Discounts & adjustments" line so totals still match.
CREATE TABLE IF NOT EXISTS transaction_items (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    txn_id INTEGER NOT NULL,
    position INTEGER NOT NULL DEFAULT 0,
    name TEXT NOT NULL,
    qty REAL NOT NULL DEFAULT 1,
    amount REAL NOT NULL,
    category TEXT
);
CREATE INDEX IF NOT EXISTS idx_txn_items ON transaction_items(txn_id);

-- Bank transactions you deleted: a re-import of the same Rocket Money export skips them.
CREATE TABLE IF NOT EXISTS deleted_txns (
    txn_key TEXT PRIMARY KEY,
    date TEXT,
    name TEXT,
    amount REAL,
    deleted TEXT
);

-- Deleted transactions wait here TRASH_DAYS before they're gone for good, with
-- everything needed to put them back exactly (row, items, yearly rule).
CREATE TABLE IF NOT EXISTS trash (
    txn_id INTEGER PRIMARY KEY,
    txn_key TEXT NOT NULL,
    date TEXT,
    name TEXT,
    amount REAL,
    category TEXT,
    deleted TEXT NOT NULL,
    row_json TEXT NOT NULL,
    items_json TEXT NOT NULL,
    yearly_json TEXT
);
"""


class RocketMoneyFileError(ValueError):
    pass


# --------------------------------------------------------------------------
# Database
# --------------------------------------------------------------------------

def connect(db_path: str | Path) -> sqlite3.Connection:
    Path(db_path).parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(str(db_path))
    conn.row_factory = sqlite3.Row
    cols = {r[1] for r in conn.execute("PRAGMA table_info(transactions)")}
    if cols and "txn_key" not in cols:
        _migrate(conn, cols)
    conn.executescript(SCHEMA)
    # Your own name and note for a transaction, kept apart from Rocket Money's
    # name/note so a re-import never overwrites them.
    cols = {r[1] for r in conn.execute("PRAGMA table_info(transactions)")}
    for col in ("site_name", "site_note", "receipt"):
        if col not in cols:
            conn.execute(f"ALTER TABLE transactions ADD COLUMN {col} TEXT")
    if "note" not in {r[1] for r in conn.execute("PRAGMA table_info(transaction_items)")}:
        conn.execute("ALTER TABLE transaction_items ADD COLUMN note TEXT")
    return conn


def _migrate(conn: sqlite3.Connection, cols: Set[str]) -> None:
    """The old table was unique on (date, account, name, amount, description): that
    merged identical same-day charges and broke when Rocket Money renamed a
    merchant. Rebuild it keyed by txn_key, keeping any rows already there."""
    old = [dict(r) for r in conn.execute("SELECT * FROM transactions ORDER BY id")]
    conn.execute("ALTER TABLE transactions RENAME TO transactions_old")
    for idx in ("idx_date", "idx_category", "idx_institution", "idx_account"):
        conn.execute(f"DROP INDEX IF EXISTS {idx}")
    conn.executescript(SCHEMA)
    seen: Counter = Counter()
    for r in old:
        base = _base_key(r)
        seen[base] += 1
        _insert(conn, {c: r.get(c) for c in COLUMNS}, f"{base}#{seen[base]}",
                r.get("csv_filename") or "", r.get("imported_date") or "")
    conn.execute("DROP TABLE transactions_old")
    conn.commit()


def _base_key(r: Dict[str, Any]) -> str:
    raw = "|".join([
        (r.get("original_date") or r.get("date") or "").strip(),
        (r.get("institution_name") or "").strip().lower(),
        (r.get("account_number") or "").strip(),
        f"{float(r.get('amount') or 0):.2f}",
        " ".join((r.get("description") or "").split()).lower(),
    ])
    return hashlib.sha1(raw.encode("utf-8")).hexdigest()[:20]


def _insert(conn: sqlite3.Connection, t: Dict[str, Any], key: str, file_name: str, when: str) -> None:
    conn.execute(
        f"INSERT INTO transactions (txn_key, {', '.join(COLUMNS)}, rm_category, csv_filename, imported_date) "
        f"VALUES (?, {', '.join('?' for _ in COLUMNS)}, ?, ?, ?)",
        (key, *[t.get(c) for c in COLUMNS], t.get("category"), file_name, when),
    )


# --------------------------------------------------------------------------
# Parsing
# --------------------------------------------------------------------------

def _decode(data: bytes) -> str:
    for enc in ("utf-8-sig", "cp1252"):
        try:
            return data.decode(enc)
        except UnicodeDecodeError:
            continue
    return data.decode("utf-8", errors="replace")


def _iso(s: str) -> Optional[str]:
    s = (s or "").strip()
    for fmt in ("%Y-%m-%d", "%m/%d/%Y", "%m/%d/%y"):
        try:
            return datetime.strptime(s[:10], fmt).strftime("%Y-%m-%d")
        except ValueError:
            continue
    return None


def is_rocketmoney_csv(headers: Iterable[str]) -> bool:
    h = {x.strip() for x in headers}
    return {"Date", "Name", "Amount", "Category", "Account Name"} <= h


def parse(data: bytes) -> Tuple[List[Tuple[str, Dict[str, Any]]], List[Dict[str, Any]]]:
    """(key, transaction) pairs in file order, plus rows that couldn't be read."""
    reader = csv.DictReader(io.StringIO(_decode(data)))
    if not reader.fieldnames or not is_rocketmoney_csv(reader.fieldnames):
        raise RocketMoneyFileError(
            "This doesn't look like a Rocket Money transactions export "
            "(expected columns like Date, Name, Amount, Category, Account Name)."
        )
    out: List[Tuple[str, Dict[str, Any]]] = []
    errors: List[Dict[str, Any]] = []
    seen: Counter = Counter()
    for n, row in enumerate(reader, start=2):
        t = {CSV_HEADERS[k.strip()]: (v or "").strip() for k, v in row.items() if k and k.strip() in CSV_HEADERS}
        d = _iso(t.get("date", ""))
        if not d:
            errors.append({"row": n, "error": f"Unreadable date '{t.get('date', '')}'"})
            continue
        try:
            amount = float((t.get("amount") or "").replace("$", "").replace(",", ""))
        except ValueError:
            errors.append({"row": n, "error": f"Unreadable amount '{t.get('amount', '')}'"})
            continue
        t["date"] = d
        t["original_date"] = _iso(t.get("original_date", "")) or d
        t["amount"] = amount
        base = _base_key(t)
        seen[base] += 1
        out.append((f"{base}#{seen[base]}", t))
    return out, errors


# --------------------------------------------------------------------------
# Spending rules
# --------------------------------------------------------------------------

def store_of(name: str, description: str) -> Optional[str]:
    """'Amazon' / 'Walmart' when the charge is a purchase at a store whose orders we import.
    Subscriptions billed by them (Prime, Walmart+, AWS, Audible) aren't in the order
    exports, so they never count as covered."""
    n = (name or "").lower()
    text = f"{n} {(description or '').lower()}"
    if re.search(r"amazon prime|prime video|\baws\b|amazon web services|audible|kindle unlimited", text):
        return None
    if any(s in text for s in ("wmt plus", "walmart+", "walmart plus", "walmart.com w+")):
        return None
    if "amazon" in text or "amzn" in text:
        return "Amazon"
    if "walmart" in text or "wal-mart" in text or "wm supercenter" in text:
        return "Walmart"
    return None


def classify(t: Dict[str, Any], covered: Dict[str, Set[str]]) -> Tuple[bool, str]:
    """(counts as spending?, reason). ``covered`` maps store → months with imported orders."""
    cat = (t.get("category") or "").strip()
    if (t.get("ignored_from") or "").strip().lower() == "everything":
        return False, "ignored"
    if cat in NOT_SPENDING:
        return False, "transfer"
    amount = float(t.get("amount") or 0)
    if amount == 0:
        return False, "transfer"
    if CARD_PAYMENT.search(f"{t.get('name') or ''} {t.get('description') or ''}"):
        return False, "transfer"
    if amount < 0 and (cat in ("", "Uncategorized")) and (t.get("account_type") or "").lower() == "cash":
        return False, "transfer"  # money in with no category: a deposit, not a refund
    store = store_of(t.get("name") or "", t.get("description") or "")
    if store and (t.get("date") or "")[:7] in covered.get(store, set()):
        return False, "covered"
    return True, "spending"


def rm_name(t: Dict[str, Any]) -> str:
    """Rocket Money's name for the transaction (its custom name if you set one there)."""
    return (t.get("custom_name") or "").strip() or (t.get("name") or "").strip() or "Transaction"


def display_name(t: Dict[str, Any]) -> str:
    """The name shown on this site: yours if you renamed it here, else Rocket Money's."""
    return (t.get("site_name") or "").strip() or rm_name(t)


ADJUSTMENT = "Discounts & adjustments"


def lines_of(t: Dict[str, Any]) -> List[Dict[str, Any]]:
    """What a spending transaction breaks down into: its typed-in items, or itself.

    Items may add up to less than the charge (the rest is tax/fees, reported as the
    order's overhead) or more (a negative adjustment line makes up the difference).
    """
    items = t.get("items") or []
    if not items:
        return [{"name": t["name"], "qty": 1, "amount": t["amount"], "category": t["category"], "item_id": None,
                 "note": t.get("note")}]
    out = [{"name": i["name"], "qty": i["qty"], "amount": i["amount"],
            "category": i["category"] or t["category"], "item_id": i["id"], "note": i.get("note")} for i in items]
    over = round(sum(i["amount"] for i in items) - t["amount"], 2)
    if over > 0.004 and t["amount"] >= 0:
        out.append({"name": ADJUSTMENT, "qty": 1, "amount": -over, "category": t["category"], "item_id": None,
                    "note": None})
    return out


def covered_months(amazon_db: str | Path, walmart_db: str | Path) -> Dict[str, Set[str]]:
    """store → months that have imported orders, read straight from the order databases."""
    out: Dict[str, Set[str]] = {}
    for store, path in (("Amazon", amazon_db), ("Walmart", walmart_db)):
        months: Set[str] = set()
        if Path(path).exists():
            conn = sqlite3.connect(str(path))
            try:
                for (d,) in conn.execute("SELECT order_date FROM orders"):
                    if d and len(d) >= 7:
                        months.add(d[:7])
            except sqlite3.Error:
                pass
            finally:
                conn.close()
        out[store] = months
    return out


INCOME_CATEGORIES = ("Income",)


def income(db_path: str | Path) -> List[Dict[str, Any]]:
    """Money coming in: transactions in the Income category (Rocket Money's, or one
    you set on this site), as positive amounts; a reversal comes out negative."""
    if not Path(db_path).exists():
        return []
    conn = connect(db_path)
    try:
        rows = [dict(r) for r in conn.execute(
            f"SELECT * FROM transactions WHERE category IN ({','.join('?' for _ in INCOME_CATEGORIES)})",
            INCOME_CATEGORIES)]
    finally:
        conn.close()
    return [{"id": t["id"], "date": t["date"][:10], "name": display_name(t), "amount": round(-float(t["amount"] or 0), 2),
             "account": t.get("account_name") or t.get("institution_name") or "",
             "note": (t.get("site_note") or "").strip() or None,
             "manual": (t.get("txn_key") or "").startswith(PHOTO_PREFIX)}
            for t in rows
            if (t.get("ignored_from") or "").strip().lower() != "everything" and float(t["amount"] or 0) != 0]


def merchant_key(name: str) -> str:
    """Merchant name for matching yearly rules: case, digits and punctuation ignored."""
    return " ".join(re.sub(r"[^a-z]+", " ", (name or "").lower()).split())


def _rules(conn: sqlite3.Connection) -> Tuple[Dict[int, Dict[str, Any]], Dict[str, Dict[str, Any]]]:
    by_txn: Dict[int, Dict[str, Any]] = {}
    by_merchant: Dict[str, Dict[str, Any]] = {}
    for r in conn.execute("SELECT * FROM yearly_rules"):
        r = dict(r)
        if r["kind"] == "charge":
            by_txn[r["txn_id"]] = r
        else:
            by_merchant[r["merchant"]] = r
    return by_txn, by_merchant


def spending(db_path: str | Path, covered: Dict[str, Set[str]]) -> List[Dict[str, Any]]:
    """Every transaction that counts as spending (amount > 0 spent, < 0 refunded).

    A yearly expense carries ``yearly`` = {"year", "scope", "rule_id"}: it belongs to
    its year's Yearly period, not to the month it was charged in.
    """
    if not Path(db_path).exists():
        return []
    conn = connect(db_path)
    try:
        rows = [dict(r) for r in conn.execute(
            "SELECT id, date, account_type, name, custom_name, site_name, site_note, note, amount, description, "
            "category, ignored_from, institution_name FROM transactions"
        )]
        by_txn, by_merchant = _rules(conn)
        items = _items_by_txn(conn)
    finally:
        conn.close()
    out = []
    for t in rows:
        ok, _ = classify(t, covered)
        if not ok:
            continue
        store = store_of(t["name"] or "", t["description"] or "")
        name = display_name(t)
        rule = by_txn.get(t["id"]) or by_merchant.get(merchant_key(rm_name(t)))
        out.append({
            "id": t["id"],
            "oid": f"rm_{t['id']}",
            "date": t["date"],
            "name": name,
            "amount": float(t["amount"] or 0),
            "category": (t["category"] or "").strip() or "Uncategorized",
            "store": store or SOURCE_LABEL,
            "yearly": {"year": t["date"][:4], "scope": rule["kind"], "rule_id": rule["id"]} if rule else None,
            "note": (t["site_note"] or "").strip() or None,
            "items": items.get(t["id"], []),
        })
    return out


def _items_by_txn(conn: sqlite3.Connection) -> Dict[int, List[Dict[str, Any]]]:
    out: Dict[int, List[Dict[str, Any]]] = {}
    for r in conn.execute("SELECT * FROM transaction_items ORDER BY txn_id, position, id"):
        out.setdefault(r["txn_id"], []).append(
            {"id": r["id"], "name": r["name"], "qty": r["qty"], "amount": r["amount"], "category": r["category"],
             "note": r["note"]})
    return out


# --------------------------------------------------------------------------
# Yearly rules
# --------------------------------------------------------------------------

def list_yearly(db_path: str | Path) -> List[Dict[str, Any]]:
    conn = connect(db_path)
    try:
        rules = [dict(r) for r in conn.execute("SELECT * FROM yearly_rules ORDER BY created DESC, id DESC")]
        txns = {r["id"]: dict(r) for r in conn.execute(
            "SELECT id, date, amount, name, custom_name, site_name, category FROM transactions")}
    finally:
        conn.close()
    for r in rules:
        if r["kind"] == "charge":
            t = txns.get(r["txn_id"]) or {}
            r.update({"date": t.get("date"), "amount": t.get("amount"), "name": display_name(t) if t else r["label"],
                      "charges": 1 if t else 0})
        else:
            matches = [t for t in txns.values() if merchant_key(rm_name(t)) == r["merchant"]]
            r.update({"name": r["label"], "charges": len(matches),
                      "amount": round(sum(t["amount"] or 0 for t in matches), 2),
                      "date": max((t["date"] for t in matches), default=None)})
    return rules


def set_yearly(db_path: str | Path, txn_id: int, yearly: bool, scope: str) -> Dict[str, Any]:
    """Make one charge (scope 'charge') or every charge from its merchant ('merchant') a
    yearly expense; ``yearly=False`` turns it back into a normal monthly charge."""
    if scope not in ("charge", "merchant"):
        raise ValueError("scope must be 'charge' or 'merchant'")
    conn = connect(db_path)
    try:
        t = conn.execute("SELECT id, name, custom_name, site_name FROM transactions WHERE id = ?", (txn_id,)).fetchone()
        if not t:
            raise LookupError(f"No Rocket Money transaction {txn_id}")
        name = display_name(dict(t))
        # Rules match Rocket Money's own merchant name, so renaming a charge here
        # doesn't stop "every charge from this merchant" from finding it.
        key = merchant_key(rm_name(dict(t)))
        conn.execute("DELETE FROM yearly_rules WHERE kind = 'charge' AND txn_id = ?", (txn_id,))
        if scope == "merchant" or not yearly:
            # Turning a charge back to monthly also lifts its merchant's rule, or it would stay yearly.
            conn.execute("DELETE FROM yearly_rules WHERE kind = 'merchant' AND merchant = ?", (key,))
        if yearly:
            conn.execute(
                "INSERT INTO yearly_rules (kind, txn_id, merchant, label, created) VALUES (?, ?, ?, ?, ?)",
                (scope, txn_id if scope == "charge" else None, key if scope == "merchant" else None, name,
                 datetime.now().isoformat(timespec="seconds")),
            )
        conn.commit()
    finally:
        conn.close()
    return {"txn_id": txn_id, "yearly": yearly, "scope": scope, "merchant": name}


def delete_yearly(db_path: str | Path, rule_id: int) -> bool:
    conn = connect(db_path)
    try:
        n = conn.execute("DELETE FROM yearly_rules WHERE id = ?", (rule_id,)).rowcount
        conn.commit()
    finally:
        conn.close()
    return n > 0


# --------------------------------------------------------------------------
# Transactions: browse and edit (your name, note, and itemized receipt)
# --------------------------------------------------------------------------

STATUS_LABEL = {"spending": "Counted", "transfer": "Not spending", "ignored": "Ignored in Rocket Money",
                "covered": "Counted via orders"}


def _txn_out(t: Dict[str, Any], covered: Dict[str, Set[str]], items: List[Dict[str, Any]],
             yearly: bool) -> Dict[str, Any]:
    ok, why = classify(t, covered)
    return {
        "id": t["id"], "date": t["date"], "amount": float(t["amount"] or 0),
        "name": display_name(t), "rm_name": rm_name(t), "renamed": bool((t.get("site_name") or "").strip()),
        "note": (t.get("site_note") or "").strip() or None, "rm_note": (t.get("note") or "").strip() or None,
        "category": (t.get("category") or "").strip() or "Uncategorized",
        "account": t.get("account_name"), "institution": t.get("institution_name"),
        "description": t.get("description"), "status": why, "status_label": STATUS_LABEL[why],
        "yearly": yearly, "items": items,
        "items_total": round(sum(i["amount"] for i in items), 2),
        "receipt": t.get("receipt") or None,
        "from_photo": (t.get("txn_key") or "").startswith(PHOTO_PREFIX),
    }


def list_transactions(db_path: str | Path, covered: Dict[str, Set[str]], q: str = "", month: str = "",
                      status: str = "", limit: int = 50, offset: int = 0) -> Dict[str, Any]:
    conn = connect(db_path)
    try:
        rows = [dict(r) for r in conn.execute("SELECT * FROM transactions ORDER BY date DESC, id DESC")]
        items = _items_by_txn(conn)
        by_txn, by_merchant = _rules(conn)
    finally:
        conn.close()
    needle = q.strip().lower()
    out = []
    for t in rows:
        if month and not (t["date"] or "").startswith(month):
            continue
        if needle:
            hay = " ".join(str(t.get(c) or "") for c in ("site_name", "custom_name", "name", "description", "site_note",
                                                          "note", "category", "account_name")).lower()
            hay += " " + " ".join(i["name"].lower() for i in items.get(t["id"], []))
            try:  # "42.70" finds the charge by amount
                if abs(float(needle.lstrip("$")) - abs(float(t["amount"] or 0))) < 0.005:
                    hay += " " + needle
            except ValueError:
                pass
            if needle not in hay:
                continue
        o = _txn_out(t, covered, items.get(t["id"], []),
                     bool(by_txn.get(t["id"]) or by_merchant.get(merchant_key(rm_name(t)))))
        if status and o["status"] != status:
            continue
        out.append(o)
    return {"total": len(out), "transactions": out[offset:offset + limit]}


def get_transaction(db_path: str | Path, txn_id: int, covered: Dict[str, Set[str]]) -> Dict[str, Any]:
    conn = connect(db_path)
    try:
        t = conn.execute("SELECT * FROM transactions WHERE id = ?", (txn_id,)).fetchone()
        if not t:
            raise LookupError(f"No Rocket Money transaction {txn_id}")
        t = dict(t)
        items = _items_by_txn(conn).get(txn_id, [])
        by_txn, by_merchant = _rules(conn)
    finally:
        conn.close()
    return _txn_out(t, covered, items, bool(by_txn.get(txn_id) or by_merchant.get(merchant_key(rm_name(t)))))


def update_transaction(db_path: str | Path, txn_id: int, name: Optional[str] = None,
                       note: Optional[str] = None) -> None:
    """Rename (empty name → back to Rocket Money's) and/or set the note (empty → none)."""
    conn = connect(db_path)
    try:
        if not conn.execute("SELECT 1 FROM transactions WHERE id = ?", (txn_id,)).fetchone():
            raise LookupError(f"No Rocket Money transaction {txn_id}")
        if name is not None:
            conn.execute("UPDATE transactions SET site_name = ? WHERE id = ?", (name.strip() or None, txn_id))
        if note is not None:
            conn.execute("UPDATE transactions SET site_note = ? WHERE id = ?", (note.strip() or None, txn_id))
        conn.commit()
    finally:
        conn.close()


def set_item_note(db_path: str | Path, item_id: int, note: str) -> None:
    """Note on one typed-in item of a charge (empty → none)."""
    conn = connect(db_path)
    try:
        if not conn.execute("UPDATE transaction_items SET note = ? WHERE id = ?",
                            ((note or "").strip() or None, item_id)).rowcount:
            raise LookupError(f"No transaction item {item_id}")
        conn.commit()
    finally:
        conn.close()


def set_items(db_path: str | Path, txn_id: int, items: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    """Replace a transaction's item list. Each item: name, amount (line total), qty, category."""
    clean = []
    for n, i in enumerate(items, start=1):
        name = str(i.get("name") or "").strip()
        if not name:
            raise ValueError(f"Item {n} needs a name")
        try:
            amount = round(float(i.get("amount")), 2)
            qty = float(i.get("qty") or 1)
        except (TypeError, ValueError):
            raise ValueError(f"Item {n} ({name}) needs a number for its amount")
        if qty <= 0:
            raise ValueError(f"Item {n} ({name}) needs a quantity above 0")
        clean.append((name, qty, amount, (str(i.get("category") or "").strip() or None),
                      (str(i.get("note") or "").strip() or None)))
    conn = connect(db_path)
    try:
        if not conn.execute("SELECT 1 FROM transactions WHERE id = ?", (txn_id,)).fetchone():
            raise LookupError(f"No Rocket Money transaction {txn_id}")
        conn.execute("DELETE FROM transaction_items WHERE txn_id = ?", (txn_id,))
        conn.executemany(
            "INSERT INTO transaction_items (txn_id, position, name, qty, amount, category, note) "
            "VALUES (?, ?, ?, ?, ?, ?, ?)",
            [(txn_id, k, *row) for k, row in enumerate(clean)],
        )
        conn.commit()
        return _items_by_txn(conn).get(txn_id, [])
    finally:
        conn.close()


# --------------------------------------------------------------------------
# Import
# --------------------------------------------------------------------------

PHOTO_PREFIX = "manual:"  # transactions you added (from a photo, or income typed in)


def add_manual(db_path: str | Path, day: str, name: str, amount: float, category: Optional[str],
               note: str = "", receipt: Optional[str] = None, source: str = "Photo") -> int:
    """Add a transaction yourself. Rocket Money's sign: spending positive, income negative.
    A later import of the same transaction (same amount, within MERGE_DAYS) fills this
    one in instead of adding a copy."""
    conn = connect(db_path)
    try:
        cur = conn.execute(
            "INSERT INTO transactions (txn_key, date, original_date, account_type, account_name, institution_name, "
            "name, amount, description, category, rm_category, site_note, receipt, csv_filename, imported_date) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, NULL, ?, ?, ?, ?)",
            (PHOTO_PREFIX + uuid.uuid4().hex, day, day, source,
             "Added from a photo" if source == "Photo" else "Added by you", source, name, amount, name,
             category or "Uncategorized", note or None, receipt, receipt or source.lower(),
             datetime.now().isoformat(timespec="seconds")))
        conn.commit()
        return cur.lastrowid
    finally:
        conn.close()


TRASH_DAYS = 30


def _purge_trash(conn: sqlite3.Connection) -> None:
    cutoff = (datetime.now() - timedelta(days=TRASH_DAYS)).isoformat(timespec="seconds")
    conn.execute("DELETE FROM trash WHERE deleted < ?", (cutoff,))


def delete_transaction(db_path: str | Path, txn_id: int) -> None:
    """Move a transaction (with its items and yearly rule) to the trash for TRASH_DAYS.
    A bank transaction's key is remembered so re-importing a Rocket Money export
    doesn't bring it back, both while it's in the trash and after it's purged."""
    conn = connect(db_path)
    try:
        row = conn.execute("SELECT * FROM transactions WHERE id = ?", (txn_id,)).fetchone()
        if not row:
            raise LookupError(f"No transaction {txn_id}")
        row = dict(row)
        now = datetime.now().isoformat(timespec="seconds")
        name = row.get("site_name") or row.get("custom_name") or row.get("name")
        items = [dict(r) for r in conn.execute("SELECT * FROM transaction_items WHERE txn_id = ? ORDER BY position, id", (txn_id,))]
        yearly = conn.execute("SELECT * FROM yearly_rules WHERE kind = 'charge' AND txn_id = ?", (txn_id,)).fetchone()
        conn.execute(
            "INSERT OR REPLACE INTO trash (txn_id, txn_key, date, name, amount, category, deleted, row_json, items_json, yearly_json) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (txn_id, row["txn_key"], row["date"], name, row["amount"], row.get("category"), now,
             json.dumps(row), json.dumps(items), json.dumps(dict(yearly)) if yearly else None))
        if not (row["txn_key"] or "").startswith(PHOTO_PREFIX):
            conn.execute(
                "INSERT OR REPLACE INTO deleted_txns (txn_key, date, name, amount, deleted) VALUES (?, ?, ?, ?, ?)",
                (row["txn_key"], row["date"], name, row["amount"], now))
        conn.execute("DELETE FROM transaction_items WHERE txn_id = ?", (txn_id,))
        conn.execute("DELETE FROM yearly_rules WHERE kind = 'charge' AND txn_id = ?", (txn_id,))
        conn.execute("DELETE FROM transactions WHERE id = ?", (txn_id,))
        _purge_trash(conn)
        conn.commit()
    finally:
        conn.close()


def list_trash(db_path: str | Path) -> Dict[str, Any]:
    conn = connect(db_path)
    try:
        _purge_trash(conn)
        conn.commit()
        rows = conn.execute("SELECT txn_id, txn_key, date, name, amount, category, deleted, items_json FROM trash "
                            "ORDER BY deleted DESC, txn_id DESC").fetchall()
    finally:
        conn.close()
    out = []
    for r in rows:
        deleted = datetime.fromisoformat(r["deleted"])
        purge = deleted + timedelta(days=TRASH_DAYS)
        out.append({
            "id": r["txn_id"], "date": r["date"], "name": r["name"], "amount": r["amount"],
            "category": r["category"], "deleted": r["deleted"], "purge_on": purge.date().isoformat(),
            "days_left": max(0, (purge - datetime.now()).days),
            "item_count": len(json.loads(r["items_json"] or "[]")),
            "from_photo": (r["txn_key"] or "").startswith(PHOTO_PREFIX),
        })
    return {"days": TRASH_DAYS, "transactions": out}


def restore_transaction(db_path: str | Path, txn_id: int) -> None:
    """Put a trashed transaction back exactly as it was (same id, items, yearly rule)."""
    conn = connect(db_path)
    try:
        t = conn.execute("SELECT * FROM trash WHERE txn_id = ?", (txn_id,)).fetchone()
        if not t:
            raise LookupError(f"Transaction {txn_id} isn't in the trash")
        if conn.execute("SELECT 1 FROM transactions WHERE txn_key = ?", (t["txn_key"],)).fetchone():
            raise ValueError("That transaction is already back in your ledger")
        cols = {r[1] for r in conn.execute("PRAGMA table_info(transactions)")}
        row = {k: v for k, v in json.loads(t["row_json"]).items() if k in cols}
        conn.execute(f"INSERT INTO transactions ({', '.join(row)}) VALUES ({', '.join('?' for _ in row)})", tuple(row.values()))
        icols = {r[1] for r in conn.execute("PRAGMA table_info(transaction_items)")} - {"id"}
        for it in json.loads(t["items_json"] or "[]"):
            it = {k: v for k, v in it.items() if k in icols}
            conn.execute(f"INSERT INTO transaction_items ({', '.join(it)}) VALUES ({', '.join('?' for _ in it)})", tuple(it.values()))
        if t["yearly_json"]:
            y = {k: v for k, v in json.loads(t["yearly_json"]).items() if k != "id"}
            conn.execute(f"INSERT OR IGNORE INTO yearly_rules ({', '.join(y)}) VALUES ({', '.join('?' for _ in y)})", tuple(y.values()))
        conn.execute("DELETE FROM deleted_txns WHERE txn_key = ?", (t["txn_key"],))
        conn.execute("DELETE FROM trash WHERE txn_id = ?", (txn_id,))
        conn.commit()
    finally:
        conn.close()


def purge_transaction(db_path: str | Path, txn_id: Optional[int] = None) -> int:
    """Remove one trashed transaction for good (or the whole trash when txn_id is None).
    Bank transactions stay blocked from re-import."""
    conn = connect(db_path)
    try:
        if txn_id is None:
            n = conn.execute("DELETE FROM trash").rowcount
        else:
            n = conn.execute("DELETE FROM trash WHERE txn_id = ?", (txn_id,)).rowcount
            if not n:
                raise LookupError(f"Transaction {txn_id} isn't in the trash")
        conn.commit()
        return n
    finally:
        conn.close()


MERGE_DAYS = 5


def _photo_merges(conn: sqlite3.Connection, new: List[Tuple[str, Dict[str, Any]]]) -> Dict[str, Dict[str, Any]]:
    """Rocket Money key → the transaction added from a photo that it is (same amount,
    within MERGE_DAYS), so the import fills that one in instead of adding a copy."""
    photos = [dict(r) for r in conn.execute("SELECT * FROM transactions WHERE txn_key LIKE ?", (PHOTO_PREFIX + "%",))]
    out: Dict[str, Dict[str, Any]] = {}
    used: Set[int] = set()
    for k, t in sorted(new, key=lambda kt: kt[1]["date"]):
        try:
            d = date.fromisoformat(t["date"][:10])
        except (TypeError, ValueError):
            continue
        best = None
        for p in photos:
            if p["id"] in used or abs(float(p["amount"] or 0) - float(t["amount"] or 0)) >= 0.005:
                continue
            gap = abs((date.fromisoformat(p["date"][:10]) - d).days)
            if gap <= MERGE_DAYS and (best is None or gap < best[0]):
                best = (gap, p)
        if best:
            used.add(best[1]["id"])
            out[k] = best[1]
    return out


def run_import(db_path: str | Path, data: bytes, file_name: str, commit: bool,
               covered: Dict[str, Set[str]]) -> Dict[str, Any]:
    parsed, errors = parse(data)
    conn = connect(db_path)
    try:
        existing = {r["txn_key"]: dict(r) for r in conn.execute("SELECT * FROM transactions")}
        deleted = {r["txn_key"] for r in conn.execute("SELECT txn_key FROM deleted_txns")}
        skipped_deleted = sum(1 for k, _ in parsed if k in deleted)
        parsed = [(k, t) for k, t in parsed if k not in deleted]
        new = [(k, t) for k, t in parsed if k not in existing]
        merges = _photo_merges(conn, new)
        incoming = dict(new)
        new = [(k, t) for k, t in new if k not in merges]
        changed = []
        for k, t in parsed:
            old = existing.get(k)
            if old and (any((old.get(c) or "") != (t.get(c) or "") for c in MUTABLE)
                        or (old.get("rm_category") or "") != (t.get("category") or "")):
                changed.append((k, t))

        reasons: Counter = Counter()
        spend_new = 0.0
        for _, t in new:
            ok, why = classify(t, covered)
            reasons[why] += 1
            if ok:
                spend_new += t["amount"]

        if commit:
            now = datetime.now().isoformat(timespec="seconds")
            for k, t in new:
                _insert(conn, t, k, file_name, now)
            for k, p in merges.items():
                t = incoming[k]
                # The bank's record takes over; your name (the receipt's merchant), note,
                # items, photo and a category you picked stay.
                keep_cat = p.get("category") and p["category"] != "Uncategorized"
                conn.execute(
                    f"UPDATE transactions SET txn_key = ?, {', '.join(f'{c} = ?' for c in COLUMNS)}, rm_category = ?, "
                    "category = ?, site_name = COALESCE(NULLIF(site_name, ''), ?), csv_filename = ?, imported_date = ? "
                    "WHERE id = ?",
                    (k, *[t.get(c) for c in COLUMNS], t.get("category"),
                     p["category"] if keep_cat else t.get("category"), p.get("name"), file_name, now, p["id"]))
            for k, t in changed:
                old = existing[k]
                # Keep a category changed on this site; otherwise follow Rocket Money.
                overridden = (old.get("category") or "") != (old.get("rm_category") or "")
                conn.execute(
                    f"UPDATE transactions SET {', '.join(f'{c} = ?' for c in MUTABLE)}, rm_category = ?, "
                    "category = ? WHERE txn_key = ?",
                    (*[t.get(c) for c in MUTABLE], t.get("category"),
                     old.get("category") if overridden else t.get("category"), k),
                )
            conn.commit()
    finally:
        conn.close()

    dates = sorted(t["date"] for _, t in parsed)
    newest_first = sorted(new, key=lambda kt: kt[1]["date"], reverse=True)
    return {
        "source": "rocketmoney",
        "file_name": file_name,
        "committed": commit,
        "orders_found": len(parsed),
        "new_orders": len(new),
        "existing_orders": len(parsed) - len(new),
        "items_found": reasons["spending"],
        "total_amount": round(spend_new, 2),
        "date_range": [dates[0], dates[-1]] if dates else None,
        "sample": [
            {"order_id": k.split("#")[0][:10], "date": t["date"], "vendor": display_name(t),
             "total": t["amount"], "item_count": 1, "exists": False,
             "items": [{"name": f"{t.get('category') or 'Uncategorized'} · {t.get('account_name') or ''}",
                        "quantity": 1, "total_price": t["amount"]}]}
            for k, t in newest_first[:25]
        ],
        "errors": errors[:50],
        "error_count": len(errors),
        "rocketmoney": {
            "updated": len(changed),
            "matched_photos": len(merges),
            "skipped_deleted": skipped_deleted,
            "unchanged": len(parsed) - len(new) - len(changed),
            "new_spending": reasons["spending"],
            "new_transfers": reasons["transfer"],
            "new_ignored": reasons["ignored"],
            "new_covered": reasons["covered"],
        },
    }
