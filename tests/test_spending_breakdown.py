"""Order-level spending breakdown (subtotal / taxes / fees / tips / total)."""
import sqlite3
import sys
from datetime import datetime
from pathlib import Path

_BACKEND = Path(__file__).resolve().parent.parent / "order_explorer_site" / "backend"


def _db(path, ddl, rows, insert):
    with sqlite3.connect(path) as conn:
        conn.execute(ddl)
        conn.executemany(insert, rows)


def test_breakdown_splits_parts_and_keeps_totals_whole(tmp_path, monkeypatch):
    monkeypatch.syspath_prepend(str(_BACKEND))
    sys.modules.pop("database", None)
    import database

    now = datetime.now()
    this_month = now.strftime("%Y-%m-15")
    last_year = f"{now.year - 1}-06-01"

    amazon = tmp_path / "amazon.db"
    _db(amazon, "CREATE TABLE orders (order_id TEXT, order_date TEXT, total_amount REAL, subtotal REAL, tax REAL, shipping REAL)",
        [("A1", this_month, 37.56, 32.19, 2.38, 2.99)],
        "INSERT INTO orders VALUES (?, ?, ?, ?, ?, ?)")
    walmart = tmp_path / "walmart.db"
    _db(walmart, "CREATE TABLE orders (order_id TEXT, order_date TEXT, total_amount REAL, subtotal REAL, tax REAL, shipping REAL, tip REAL)",
        [
            # invoice page: subtotal + express fee + tax + tip = total
            ("W1", this_month, 40.24, 27.20, 2.04, 10.00, 1.00),
            # old spreadsheet export: blank total, no tax -> not broken down
            ("W2", last_year, 0.0, 33.12, None, None, None),
        ],
        "INSERT INTO orders VALUES (?, ?, ?, ?, ?, ?, ?)")
    generic = tmp_path / "generic.db"
    _db(generic, "CREATE TABLE orders (id INTEGER, vendor TEXT, external_id TEXT, order_date TEXT, total_amount REAL)",
        [(1, "Target", "x", this_month, 19.47)],
        "INSERT INTO orders VALUES (?, ?, ?, ?, ?)")

    monkeypatch.setattr(database, "AMAZON_DB", str(amazon))
    monkeypatch.setattr(database, "WALMART_DB", str(walmart))
    monkeypatch.setattr(database, "GENERIC_DB", str(generic))

    b = database.get_spending_breakdown()

    m = b["month"]
    assert m["orders"] == 3
    assert m["subtotal"] == round(32.19 + 27.20, 2)
    assert m["tax"] == round(2.38 + 2.04, 2)
    assert m["tip"] == 1.00
    assert m["fees"] == round(2.99 + 10.00, 2)
    assert m["unbroken"] == 19.47
    assert m["total"] == round(37.56 + 40.24 + 19.47, 2)
    assert round(m["subtotal"] + m["tax"] + m["fees"] + m["tip"] + m["unbroken"], 2) == m["total"]

    a = b["all"]
    assert a["orders"] == 4
    assert a["unbroken"] == round(19.47 + 33.12, 2)  # blank total rebuilt from subtotal
    assert a["orders_unbroken"] == 2
