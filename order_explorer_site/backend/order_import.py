"""Upload-and-import for order files (Amazon, Walmart, and generic stores).

Amazon and Walmart files go through the existing parsers in
``skills/amazon_orders`` and ``skills/walmart_orders`` so the site and the
assistant's tools agree on how an export is read. Generic files (any store's
CSV/XLSX) are mapped column-by-column and stored in ``data/generic``.

Every import is two calls with the same file: ``preview`` (parse only, report
what would change) and ``commit`` (write it). Re-importing an order updates it
in place and keeps any category the user already set on its items.
"""

from __future__ import annotations

import csv
import hashlib
import io
import re
import shutil
import sqlite3
import sys
from datetime import datetime
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

_REPO_ROOT = Path(__file__).resolve().parent.parent.parent
for _skill in ("amazon_orders", "walmart_orders"):
    _p = str(_REPO_ROOT / "skills" / _skill)
    if _p not in sys.path:
        sys.path.append(_p)

from amazon_parser import AmazonOrderDB, AmazonPDFParser  # noqa: E402
from walmart_parser import WalmartOrderDB, WalmartPDFParser  # noqa: E402

AMAZON_DB = _REPO_ROOT / "data" / "amazon" / "amazon_orders.db"
WALMART_DB = _REPO_ROOT / "data" / "walmart" / "walmart_orders.db"
GENERIC_DB = _REPO_ROOT / "data" / "generic" / "generic_orders.db"
UPLOAD_ARCHIVE = _REPO_ROOT / "data" / "uploads"

SOURCES = ("amazon", "walmart", "generic", "rocketmoney")
ROCKETMONEY_DB = _REPO_ROOT / "data" / "rocketmoney" / "rocketmoney_transactions.db"
SAMPLE_ORDERS = 25

# (order_data, items) pairs, the shape both skill parsers already produce.
ParsedOrder = Tuple[Dict[str, Any], List[Dict[str, Any]]]


class OrderFileError(ValueError):
    """A problem with the uploaded file the user can act on."""


# --------------------------------------------------------------------------
# Generic store database
# --------------------------------------------------------------------------

def generic_connect() -> sqlite3.Connection:
    GENERIC_DB.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(str(GENERIC_DB))
    conn.row_factory = sqlite3.Row
    conn.executescript(
        """
        CREATE TABLE IF NOT EXISTS orders (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            vendor TEXT NOT NULL,
            external_id TEXT NOT NULL,
            order_date TEXT,
            total_amount REAL,
            source_file TEXT,
            imported_at TEXT,
            UNIQUE (vendor, external_id)
        );
        CREATE TABLE IF NOT EXISTS order_items (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            order_pk INTEGER NOT NULL REFERENCES orders (id),
            item_name TEXT,
            quantity INTEGER,
            unit_price REAL,
            total_price REAL,
            category TEXT
        );
        CREATE INDEX IF NOT EXISTS idx_generic_items_order ON order_items (order_pk);
        """
    )
    return conn


# --------------------------------------------------------------------------
# Generic column mapping
# --------------------------------------------------------------------------

GENERIC_FIELDS = {
    "date": ["order date", "date", "purchase date", "transaction date", "order placed", "placed"],
    "item": ["item name", "item", "product name", "product", "description", "title", "name"],
    "quantity": ["quantity", "qty", "count", "units"],
    "unit_price": ["unit price", "price each", "item price", "price", "each"],
    "total": ["item total", "line total", "total price", "amount", "total", "cost", "subtotal"],
    "order_id": ["order id", "order number", "order #", "order no", "receipt", "order"],
    "vendor": ["store", "vendor", "merchant", "retailer", "seller", "shop"],
    "category": ["category", "department"],
}
REQUIRED_GENERIC = ("date", "item")


def _norm(h: str) -> str:
    return re.sub(r"[^a-z0-9#]+", " ", (h or "").lower()).strip()


def guess_mapping(columns: List[str]) -> Dict[str, Optional[str]]:
    """Pick the best header for each field: exact synonym match first, then substring."""
    normed = {c: _norm(c) for c in columns}
    taken: set = set()
    mapping: Dict[str, Optional[str]] = {}
    for field, synonyms in GENERIC_FIELDS.items():
        found = None
        for syn in synonyms:
            found = next((c for c, n in normed.items() if n == syn and c not in taken), None)
            if found:
                break
        if not found:
            for syn in synonyms:
                found = next((c for c, n in normed.items() if syn in n and c not in taken), None)
                if found:
                    break
        mapping[field] = found
        if found:
            taken.add(found)
    # A lone "price" column with no "total" is the line's price, not unit price.
    if mapping.get("total") is None and mapping.get("unit_price") and _norm(mapping["unit_price"]) == "price":
        mapping["total"], mapping["unit_price"] = mapping["unit_price"], None
    return mapping


def read_table(path: Path) -> Tuple[List[str], List[Dict[str, str]]]:
    """Read a CSV/TSV/XLSX into (headers, rows-as-string-dicts)."""
    suffix = path.suffix.lower()
    if suffix in (".xlsx", ".xlsm"):
        import openpyxl

        wb = openpyxl.load_workbook(str(path), read_only=True, data_only=True)
        ws = wb.active
        rows_iter = ws.iter_rows(values_only=True)
        header_row = next(rows_iter, None) or []
        headers = [str(h).strip() if h is not None else f"Column {i + 1}" for i, h in enumerate(header_row)]
        rows = []
        for r in rows_iter:
            if r is None or all(v is None or str(v).strip() == "" for v in r):
                continue
            rows.append({
                headers[i]: _cell_str(v) for i, v in enumerate(r) if i < len(headers)
            })
        wb.close()
        return headers, rows
    if suffix in (".csv", ".tsv", ".txt"):
        raw = path.read_bytes()
        try:
            text = raw.decode("utf-8-sig")
        except UnicodeDecodeError:
            text = raw.decode("latin-1")
        try:
            dialect = csv.Sniffer().sniff(text[:4096], delimiters=",\t;|")
        except csv.Error:
            dialect = csv.excel
        reader = csv.DictReader(io.StringIO(text), dialect=dialect)
        headers = [h.strip() for h in (reader.fieldnames or [])]
        rows = []
        for r in reader:
            row = {(k or "").strip(): (v or "").strip() for k, v in r.items() if k is not None}
            if any(row.values()):
                rows.append(row)
        return headers, rows
    raise OrderFileError(f"Unsupported file type '{suffix}'. Upload a .csv or .xlsx file.")


def _cell_str(v: Any) -> str:
    if v is None:
        return ""
    if isinstance(v, datetime):
        return v.strftime("%Y-%m-%d")
    if isinstance(v, float) and v.is_integer():
        return str(int(v))
    return str(v).strip()


def _money(s: str) -> Optional[float]:
    if s is None:
        return None
    s = str(s).strip()
    if not s:
        return None
    neg = s.startswith("(") and s.endswith(")")
    s = re.sub(r"[^0-9.\-]", "", s)
    if s in ("", "-", ".", "-."):
        return None
    try:
        val = float(s)
    except ValueError:
        return None
    return -val if neg else val


def _date(s: str) -> Optional[str]:
    if not s:
        return None
    try:
        from dateutil import parser as date_parser

        return date_parser.parse(str(s)).strftime("%Y-%m-%d")
    except (ValueError, OverflowError, TypeError):
        return None


def parse_generic(
    path: Path, mapping: Dict[str, Optional[str]], vendor_default: str
) -> Tuple[List[Dict[str, Any]], List[Dict[str, Any]]]:
    """Turn mapped rows into orders. Returns (orders, errors).

    Each order: {vendor, external_id, order_date, total_amount, items:[...]}.
    Rows group into one order by the order-id column when mapped, otherwise by
    (store, date) — one shopping trip per store per day.
    """
    headers, rows = read_table(path)
    errors: List[Dict[str, Any]] = []
    missing = [f for f in REQUIRED_GENERIC if not mapping.get(f)]
    if missing:
        raise OrderFileError(f"Pick a column for: {', '.join(missing)}")
    if not mapping.get("total") and not mapping.get("unit_price"):
        raise OrderFileError("Pick a column for the price (line total or unit price)")
    for field, col in mapping.items():
        if col and col not in headers:
            raise OrderFileError(f"Column '{col}' (for {field}) isn't in this file")
    if not mapping.get("vendor") and not vendor_default.strip():
        raise OrderFileError("Enter the store name (or pick a store column)")

    def get(row: Dict[str, str], field: str) -> str:
        col = mapping.get(field)
        return row.get(col, "") if col else ""

    groups: Dict[Tuple[str, str], Dict[str, Any]] = {}
    for line_no, row in enumerate(rows, start=2):
        name = get(row, "item").strip()
        date = _date(get(row, "date"))
        if not name and not get(row, "date"):
            continue
        if not name:
            errors.append({"row": line_no, "error": "No item name"})
            continue
        if not date:
            errors.append({"row": line_no, "error": f"Couldn't read date '{get(row, 'date')}'"})
            continue
        qty_raw = _money(get(row, "quantity"))
        qty = int(qty_raw) if qty_raw and qty_raw > 0 else 1
        total = _money(get(row, "total"))
        unit = _money(get(row, "unit_price"))
        if total is None and unit is not None:
            total = unit * qty
        if unit is None and total is not None:
            unit = total / qty
        if total is None:
            errors.append({"row": line_no, "error": f"No price for '{name[:60]}'"})
            continue
        vendor = (get(row, "vendor").strip() or vendor_default.strip())[:80]
        oid = get(row, "order_id").strip()
        key = (vendor, oid or f"{date}")
        g = groups.setdefault(key, {
            "vendor": vendor, "external_id": oid, "order_date": date, "items": [],
        })
        g["items"].append({
            "name": name[:200],
            "quantity": qty,
            "unit_price": round(unit, 2),
            "total_price": round(total, 2),
            "category": get(row, "category").strip() or None,
        })

    orders = []
    for g in groups.values():
        if not g["external_id"]:
            # Stable id from content so re-uploading the same file doesn't duplicate.
            sig = "|".join(sorted(f"{i['name']}:{i['quantity']}:{i['total_price']}" for i in g["items"]))
            g["external_id"] = f"{g['order_date']}-{hashlib.sha1(sig.encode()).hexdigest()[:10]}"
        g["total_amount"] = round(sum(i["total_price"] for i in g["items"]), 2)
        orders.append(g)
    return orders, errors


# --------------------------------------------------------------------------
# Amazon / Walmart parsing (existing skill parsers)
# --------------------------------------------------------------------------

def parse_amazon(path: Path) -> Tuple[List[ParsedOrder], List[Dict[str, Any]]]:
    suffix = path.suffix.lower()
    if suffix == ".csv":
        with open(path, encoding="utf-8-sig", errors="replace") as f:
            header = [_norm(h) for h in next(csv.reader(f), [])]
        if "order id" not in header:
            raise OrderFileError(
                "This doesn't look like an Amazon order-history CSV (no 'order id' column). "
                "Use the Other store tab to map its columns yourself."
            )
        errors, orders = AmazonPDFParser.parse_csv(str(path))
        return orders, errors
    if suffix == ".pdf":
        text = AmazonPDFParser.extract_text_from_pdf(str(path))
        order = AmazonPDFParser.parse_order_text(text, path.name)
        if not order.get("order_id"):
            raise OrderFileError("Couldn't find an Amazon order number in this PDF.")
        return [(order, AmazonPDFParser.parse_items(text))], []
    raise OrderFileError("Amazon uploads must be the order-history .csv or an order .pdf")


def parse_walmart(path: Path) -> Tuple[List[ParsedOrder], List[Dict[str, Any]]]:
    suffix = path.suffix.lower()
    if suffix == ".xlsx":
        import openpyxl

        wb = openpyxl.load_workbook(str(path), read_only=True)
        first = [c for c in next(wb.active.iter_rows(max_row=1, values_only=True), [])]
        wb.close()
        multirow = len(first) > 4 and first[0] == "Order Number" and first[1] == "Order Date" and (
            first[4] == "Product Name" or (len(first) > 6 and first[6] == "Product Name")
        )
        if multirow:
            orders = WalmartPDFParser.parse_multirow_xlsx(str(path))
        else:
            order, items = WalmartPDFParser.parse_xlsx(str(path))
            if not order.get("order_id"):
                raise OrderFileError(
                    "Couldn't find a Walmart order number in this spreadsheet. "
                    "Use the Other store tab to map its columns yourself."
                )
            orders = [(order, items)]
        # The multi-row export leaves Order Total blank; fall back to subtotal / item sum
        # so the order doesn't show up as $0 everywhere on the site.
        for order, items in orders:
            if not order.get("total_amount"):
                order["total_amount"] = order.get("subtotal") or round(
                    sum(i.get("total_price") or 0 for i in items), 2
                )
        return orders, []
    if suffix in (".html", ".htm"):
        parsed = WalmartPDFParser.parse_invoice_html(str(path))
        if not parsed:
            raise OrderFileError(
                "Couldn't find any Walmart invoices in this page. Upload the "
                "\"Orders & Invoices\" HTML export."
            )
        orders: List[ParsedOrder] = []
        errors: List[Dict[str, Any]] = []
        for order, items, skipped in parsed:
            if not items:
                # Fully canceled: nothing was charged, so it isn't spending.
                errors.append({
                    "order_id": order["order_id"],
                    "error": f"Canceled, nothing charged ({len(skipped)} item"
                             f"{'' if len(skipped) == 1 else 's'}). Not imported.",
                })
                continue
            orders.append((order, items))
        return orders, errors
    if suffix == ".pdf":
        text = WalmartPDFParser.extract_text_from_pdf(str(path))
        order = WalmartPDFParser.parse_order_text(text, path.name)
        if not order.get("order_id"):
            raise OrderFileError("Couldn't find a Walmart order number in this PDF.")
        return [(order, WalmartPDFParser.parse_items(text))], []
    raise OrderFileError("Walmart uploads must be the orders .xlsx, the Orders & Invoices .html, or an order .pdf")


# --------------------------------------------------------------------------
# Writing
# --------------------------------------------------------------------------

def _existing_ids(db_path: Path, ids: List[str]) -> set:
    if not db_path.exists() or not ids:
        return set()
    conn = sqlite3.connect(str(db_path))
    try:
        found = set()
        for i in range(0, len(ids), 500):
            chunk = ids[i:i + 500]
            q = f"SELECT order_id FROM orders WHERE order_id IN ({','.join('?' * len(chunk))})"
            found.update(r[0] for r in conn.execute(q, chunk))
        return found
    finally:
        conn.close()


def _write_store(source: str, orders: List[ParsedOrder], file_name: str) -> int:
    """Upsert Amazon/Walmart orders, keeping categories the user already set."""
    db = AmazonOrderDB(str(AMAZON_DB)) if source == "amazon" else WalmartOrderDB(str(WALMART_DB))
    written = 0
    try:
        cur = db.cursor
        has_tip = any(o.get("tip") is not None for o, _ in orders)
        if has_tip:
            ensure_tip_column(db.conn)
        for order, items in orders:
            oid = order["order_id"]
            kept = {
                name: cat for name, cat in cur.execute(
                    "SELECT item_name, category FROM order_items WHERE order_id = ?", (oid,)
                )
            }
            order.setdefault("pdf_filename", file_name)
            db.insert_order(order, items)  # commits; replaces order + items
            if has_tip:
                cur.execute("UPDATE orders SET tip = ? WHERE order_id = ?", (order.get("tip"), oid))
            for name, cat in kept.items():
                if cat:
                    cur.execute(
                        "UPDATE order_items SET category = ? WHERE order_id = ? AND item_name = ?",
                        (cat, oid, name),
                    )
            db.conn.commit()
            written += 1
    finally:
        db.close()
    return written


def ensure_tip_column(conn: sqlite3.Connection) -> None:
    """Add orders.tip (driver tip, from Walmart invoice pages) if this DB predates it."""
    cols = {r[1] for r in conn.execute("PRAGMA table_info(orders)")}
    if "tip" not in cols:
        conn.execute("ALTER TABLE orders ADD COLUMN tip REAL")
        conn.commit()


def _write_generic(orders: List[Dict[str, Any]], file_name: str) -> int:
    conn = generic_connect()
    now = datetime.now().isoformat()
    try:
        for o in orders:
            row = conn.execute(
                "SELECT id FROM orders WHERE vendor = ? AND external_id = ?",
                (o["vendor"], o["external_id"]),
            ).fetchone()
            kept: Dict[str, str] = {}
            if row:
                pk = row["id"]
                kept = {
                    r["item_name"]: r["category"] for r in conn.execute(
                        "SELECT item_name, category FROM order_items WHERE order_pk = ?", (pk,)
                    ) if r["category"]
                }
                conn.execute(
                    "UPDATE orders SET order_date = ?, total_amount = ?, source_file = ?, imported_at = ? WHERE id = ?",
                    (o["order_date"], o["total_amount"], file_name, now, pk),
                )
                conn.execute("DELETE FROM order_items WHERE order_pk = ?", (pk,))
            else:
                pk = conn.execute(
                    "INSERT INTO orders (vendor, external_id, order_date, total_amount, source_file, imported_at) "
                    "VALUES (?, ?, ?, ?, ?, ?)",
                    (o["vendor"], o["external_id"], o["order_date"], o["total_amount"], file_name, now),
                ).lastrowid
            for it in o["items"]:
                cat = kept.get(it["name"]) or it.get("category") or AmazonOrderDB.categorize_item(it["name"])
                conn.execute(
                    "INSERT INTO order_items (order_pk, item_name, quantity, unit_price, total_price, category) "
                    "VALUES (?, ?, ?, ?, ?, ?)",
                    (pk, it["name"], it["quantity"], it["unit_price"], it["total_price"], cat),
                )
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()
    return len(orders)


def _archive(path: Path, source: str, file_name: str) -> None:
    dest_dir = UPLOAD_ARCHIVE / source
    dest_dir.mkdir(parents=True, exist_ok=True)
    stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
    safe = re.sub(r"[^A-Za-z0-9._-]+", "_", file_name)[-120:] or "upload"
    shutil.copy2(path, dest_dir / f"{stamp}_{safe}")


# --------------------------------------------------------------------------
# Entry point
# --------------------------------------------------------------------------

def run_import(
    source: str,
    path: Path,
    file_name: str,
    commit: bool,
    mapping: Optional[Dict[str, Optional[str]]] = None,
    vendor: str = "",
) -> Dict[str, Any]:
    if source not in SOURCES:
        raise OrderFileError(f"Unknown source '{source}'")

    if source == "rocketmoney":
        import rocketmoney
        try:
            res = rocketmoney.run_import(ROCKETMONEY_DB, path.read_bytes(), file_name, commit,
                                         rocketmoney.covered_months(AMAZON_DB, WALMART_DB))
        except rocketmoney.RocketMoneyFileError as e:
            raise OrderFileError(str(e))
        if commit:
            _archive(path, source, file_name)
        return res

    result: Dict[str, Any] = {"source": source, "file_name": file_name, "committed": False}

    if source == "generic":
        headers, raw_rows = read_table(path)
        if not headers:
            raise OrderFileError("The file is empty or has no header row.")
        used_mapping = {f: (mapping or {}).get(f) for f in GENERIC_FIELDS} if mapping else guess_mapping(headers)
        result.update({
            "columns": headers,
            "mapping": used_mapping,
            "sample_rows": raw_rows[:5],
            "row_count": len(raw_rows),
            "vendor": vendor,
        })
        try:
            gorders, errors = parse_generic(path, used_mapping, vendor)
        except OrderFileError as e:
            # Still return the columns so the user can fix the mapping.
            result.update({"mapping_error": str(e), "orders_found": 0, "new_orders": 0,
                           "existing_orders": 0, "items_found": 0, "total_amount": 0,
                           "date_range": None, "sample": [], "errors": []})
            return result
        conn = generic_connect()
        try:
            existing = {
                (r["vendor"], r["external_id"]) for r in conn.execute("SELECT vendor, external_id FROM orders")
            }
        finally:
            conn.close()
        n_existing = sum(1 for o in gorders if (o["vendor"], o["external_id"]) in existing)
        summary_orders = [
            {"order_id": o["external_id"], "date": o["order_date"], "vendor": o["vendor"],
             "total": o["total_amount"], "items": o["items"],
             "exists": (o["vendor"], o["external_id"]) in existing}
            for o in gorders
        ]
        if commit and gorders:
            _write_generic(gorders, file_name)
            _archive(path, source, file_name)
            result["committed"] = True
    else:
        parsed, errors = parse_amazon(path) if source == "amazon" else parse_walmart(path)
        db_path = AMAZON_DB if source == "amazon" else WALMART_DB
        existing = _existing_ids(db_path, [o["order_id"] for o, _ in parsed])
        n_existing = len(existing)
        label = "Amazon" if source == "amazon" else "Walmart"
        summary_orders = [
            {"order_id": o["order_id"], "date": o.get("order_date"), "vendor": label,
             "total": o.get("total_amount") or 0, "items": items, "exists": o["order_id"] in existing}
            for o, items in parsed
        ]
        if commit and parsed:
            _write_store(source, parsed, file_name)
            _archive(path, source, file_name)
            result["committed"] = True

    dates = sorted(o["date"] for o in summary_orders if o["date"])
    # New orders first in the sample, newest first within each group.
    new_first = sorted(summary_orders, key=lambda o: o["date"] or "", reverse=True)
    new_first.sort(key=lambda o: o["exists"])
    result.update({
        "orders_found": len(summary_orders),
        "new_orders": len(summary_orders) - n_existing,
        "existing_orders": n_existing,
        "items_found": sum(len(o["items"]) for o in summary_orders),
        "total_amount": round(sum(o["total"] or 0 for o in summary_orders), 2),
        "date_range": [dates[0], dates[-1]] if dates else None,
        "sample": [
            {**o, "item_count": len(o["items"]),
             "items": [{"name": i.get("name"), "quantity": i.get("quantity"),
                        "total_price": i.get("total_price")} for i in o["items"][:8]]}
            for o in new_first[:SAMPLE_ORDERS]
        ],
        "errors": errors[:50],
        "error_count": len(errors),
    })
    return result
