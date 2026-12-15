"""Walmart "Orders & Invoices" HTML export parsing (skill parser + site import)."""
import sys
from pathlib import Path

from skills.walmart_orders.walmart_parser import WalmartPDFParser

_BACKEND = Path(__file__).resolve().parent.parent / "order_explorer_site" / "backend"


def _tile(name, qty, price, extra=""):
    return f"""
    <div data-testid="itemtile-stack">
      <div data-testid="productName"><span>{name}</span></div>
      <div>{extra}</div>
      <div>Qty {qty}</div>
      <div data-testid="line-price">${price:.2f}</div>
    </div>"""


# Order 1: tracker step labels, "If unavailable:" notes (must NOT exclude items),
# a delivered group, an unavailable group, a cancel group, and a per-tile Canceled.
ORDER_1 = f"""
<section class="wie-invoice" data-order-number="200015500116007">
  <h1>Nov 30, 2026 order</h1><div>Order# 2000155-00116007</div>
  <div>Delivery from store</div><h2>Delivered Mon, Nov 30, 6:31pm</h2>
  <div>Not complete,</div><div>Delivered</div>
  <div>2 items delivered</div>
  {_tile("Whole Milk, Gallon", 3, 7.62, "$2.54 ea")}
  <div>If unavailable:</div><div>Don't replace</div>
  {_tile("Baguette", 1, 1.97)}
  <div>If unavailable, replace with:</div><div>Best match</div>
  {_tile("Socks 3-Pack", 1, 4.00, "<div>Canceled</div>")}
  <div>1 unavailable item</div>
  {_tile("Cilantro", 1, 0.97)}
  <div>Sorry, we had to cancel these items.</div>
  {_tile("Shirtdress", 1, 32.30)}
  <div>Items (5)</div><div>$50.00</div>
  <div>Subtotal</div><div>$9.59</div>
  <div>Taxes</div><div>Taxes</div><div>$0.40</div>
  <div>Driver tip</div><div>$2.00</div>
  <div>Total</div><div>$11.99</div>
</section>
"""

# Order 2: fully canceled, uses the "Subtotal (N items)" label.
ORDER_2 = f"""
<section class="wie-invoice" data-order-number="200015735417042">
  <h1>Nov 17, 2026 order</h1><div>Order# 2000157-35417042</div>
  <h2>Canceled on Nov 18</h2>
  <div>The item has been canceled as per your request.</div>
  {_tile("Frying Pan", 1, 12.00, "<div>Canceled</div>")}
  <div>Subtotal (1 items)</div><div>$0.00</div>
  <div>Taxes</div><div>$0.00</div>
  <div>Total</div><div>$0.00</div>
</section>
"""


def _write(tmp_path):
    p = tmp_path / "Walmart_Orders_Invoices.html"
    p.write_text(f"<html><body>{ORDER_1}{ORDER_2}</body></html>", encoding="utf-8")
    return p


def test_parse_invoice_html_keeps_only_charged_items(tmp_path):
    orders = WalmartPDFParser.parse_invoice_html(str(_write(tmp_path)))
    assert len(orders) == 2

    order, items, skipped = orders[0]
    assert order["order_id"] == "2000155-00116007"  # displayed form, matches XLSX imports
    assert order["order_date"] == "2026-11-30"
    assert order["subtotal"] == 9.59
    assert order["tax"] == 0.40
    assert order["total_amount"] == 11.99
    assert order["tip"] == 2.00  # driver tip is its own field...
    assert order["shipping"] == 0.0  # ...not lumped into delivery fees

    assert [i["name"] for i in items] == ["Whole Milk, Gallon", "Baguette"]
    assert items[0]["quantity"] == 3 and items[0]["unit_price"] == 2.54
    assert round(sum(i["total_price"] for i in items), 2) == order["subtotal"]
    assert items[0]["delivery_status"] == "Delivered Mon, Nov 30, 6:31pm"

    assert {s["name"]: s["delivery_status"] for s in skipped} == {
        "Socks 3-Pack": "Canceled",
        "Cilantro": "Unavailable",
        "Shirtdress": "Canceled",
    }


def test_parse_invoice_html_fully_canceled_order(tmp_path):
    order, items, skipped = WalmartPDFParser.parse_invoice_html(str(_write(tmp_path)))[1]
    assert order["subtotal"] == 0.0 and order["total_amount"] == 0.0
    assert items == []
    assert [s["name"] for s in skipped] == ["Frying Pan"]


def test_site_import_skips_canceled_orders(tmp_path, monkeypatch):
    monkeypatch.syspath_prepend(str(_BACKEND))
    sys.modules.pop("order_import", None)
    import order_import

    monkeypatch.setattr(order_import, "WALMART_DB", tmp_path / "walmart.db")
    monkeypatch.setattr(order_import, "UPLOAD_ARCHIVE", tmp_path / "uploads")
    path = _write(tmp_path)

    preview = order_import.run_import("walmart", path, path.name, commit=False)
    assert preview["orders_found"] == 1
    assert preview["new_orders"] == 1
    assert preview["items_found"] == 2
    assert preview["total_amount"] == 11.99
    assert preview["error_count"] == 1
    assert "2000157-35417042" == preview["errors"][0]["order_id"]

    done = order_import.run_import("walmart", path, path.name, commit=True)
    assert done["committed"] is True
    import sqlite3
    with sqlite3.connect(tmp_path / "walmart.db") as conn:
        assert conn.execute("SELECT tip FROM orders WHERE order_id = '2000155-00116007'").fetchone() == (2.0,)
    again = order_import.run_import("walmart", path, path.name, commit=False)
    assert again["new_orders"] == 0 and again["existing_orders"] == 1


def test_reimport_overwrites_existing_order(tmp_path, monkeypatch):
    """Uploading an order the site already has replaces it with the file's version."""
    monkeypatch.syspath_prepend(str(_BACKEND))
    sys.modules.pop("order_import", None)
    import sqlite3

    import order_import

    db = tmp_path / "walmart.db"
    monkeypatch.setattr(order_import, "WALMART_DB", db)
    monkeypatch.setattr(order_import, "UPLOAD_ARCHIVE", tmp_path / "uploads")
    path = _write(tmp_path)
    order_import.run_import("walmart", path, path.name, commit=True)
    with sqlite3.connect(db) as conn:  # user re-files the milk by hand
        conn.execute("UPDATE order_items SET category = 'Beverages' WHERE item_name LIKE 'Whole Milk%'")

    # Same order, new content: baguette gone, cheese added, new totals, no tip.
    order = {"order_id": "2000155-00116007", "order_date": "2026-11-30", "subtotal": 12.62,
             "tax": 0.50, "shipping": 0.0, "total_amount": 13.12}
    items = [
        {"name": "Whole Milk, Gallon", "quantity": 3, "unit_price": 2.54, "total_price": 7.62},
        {"name": "Cheddar", "quantity": 1, "unit_price": 5.00, "total_price": 5.00},
    ]
    order_import._write_store("walmart", [(order, items)], "newer.xlsx")

    with sqlite3.connect(db) as conn:
        assert conn.execute("SELECT count(*) FROM orders").fetchone() == (1,)
        assert conn.execute(
            "SELECT total_amount, subtotal, tax, tip, pdf_filename FROM orders"
        ).fetchone() == (13.12, 12.62, 0.50, None, "newer.xlsx")
        assert dict(conn.execute("SELECT item_name, category FROM order_items")) == {
            "Whole Milk, Gallon": "Beverages",  # hand-set category survives
            "Cheddar": order_import.WalmartOrderDB.categorize_item("Cheddar"),
        }


def test_generic_reimport_overwrites_existing_order(tmp_path, monkeypatch):
    monkeypatch.syspath_prepend(str(_BACKEND))
    sys.modules.pop("order_import", None)
    import order_import

    monkeypatch.setattr(order_import, "GENERIC_DB", tmp_path / "generic.db")

    def order(total, items):
        return {"vendor": "Target", "external_id": "T1", "order_date": "2026-11-01",
                "total_amount": total, "items": [
                    {"name": n, "quantity": 1, "unit_price": p, "total_price": p} for n, p in items]}

    order_import._write_generic([order(9.0, [("Soap", 4.0), ("Towels", 5.0)])], "a.csv")
    order_import._write_generic([order(3.0, [("Soap", 3.0)])], "b.csv")

    conn = order_import.generic_connect()
    try:
        assert [tuple(r) for r in conn.execute("SELECT total_amount, source_file FROM orders")] == [(3.0, "b.csv")]
        assert [tuple(r) for r in conn.execute("SELECT item_name, total_price FROM order_items")] == [("Soap", 3.0)]
    finally:
        conn.close()
