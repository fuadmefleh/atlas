"""Rocket Money import: no double imports, and only real spending is counted."""
import sqlite3
import sys
from datetime import date
from pathlib import Path

_BACKEND = Path(__file__).resolve().parent.parent / "order_explorer_site" / "backend"
HEAD = "Date,Original Date,Account Type,Account Name,Account Number,Institution Name,Name,Custom Name,Amount,Description,Category,Note,Ignored From,Tax Deductible,Transaction Tags\n"


def _mods(monkeypatch, *names):
    monkeypatch.syspath_prepend(str(_BACKEND))
    for m in ("database", "rocketmoney", "analytics", "order_import"):
        sys.modules.pop(m, None)
    return [__import__(m) for m in names]


def _csv(*rows):
    return (HEAD + "".join(r + "\n" for r in rows)).encode()


def row(d, name, amount, cat, acct_type="Credit Card", desc=None, ignored="", custom=""):
    return f"{d},{d},{acct_type},CARD ...1,1,Bank,{name},{custom},{amount},{desc or name.upper()},{cat},,{ignored},,"


def test_reimport_adds_nothing_and_twins_survive(tmp_path, monkeypatch):
    (rm,) = _mods(monkeypatch, "rocketmoney")
    db = tmp_path / "rm.db"
    first = _csv(row("2025-03-01", "Starbucks", 5.25, "Dining & Drinks"),
                 row("2025-03-01", "Starbucks", 5.25, "Dining & Drinks"),   # a second, identical coffee
                 row("2025-03-02", "Shell", 40, "Auto & Transport"))
    r = rm.run_import(db, first, "a.csv", commit=True, covered={})
    assert r["new_orders"] == 3 and r["existing_orders"] == 0

    again = rm.run_import(db, first, "a.csv", commit=True, covered={})
    assert again["new_orders"] == 0 and again["existing_orders"] == 3 and again["rocketmoney"]["unchanged"] == 3

    # A later export overlaps the first, renames a merchant and adds a day.
    later = _csv(row("2025-03-01", "Starbucks Coffee", 5.25, "Dining & Drinks", desc="STARBUCKS"),
                 row("2025-03-01", "Starbucks Coffee", 5.25, "Dining & Drinks", desc="STARBUCKS"),
                 row("2025-03-02", "Shell", 40, "Auto & Transport"),
                 row("2025-03-03", "Netflix", 15.49, "Entertainment & Rec."))
    r = rm.run_import(db, later, "b.csv", commit=True, covered={})
    assert r["new_orders"] == 1 and r["rocketmoney"]["updated"] == 2
    with sqlite3.connect(db) as c:
        assert c.execute("SELECT COUNT(*) FROM transactions").fetchone()[0] == 4
        assert c.execute("SELECT COUNT(*) FROM transactions WHERE name='Starbucks Coffee'").fetchone()[0] == 2


def test_site_category_change_survives_reimport(tmp_path, monkeypatch):
    (rm,) = _mods(monkeypatch, "rocketmoney")
    db = tmp_path / "rm.db"
    f = _csv(row("2025-03-02", "Shell", 40, "Shopping"))
    rm.run_import(db, f, "a.csv", commit=True, covered={})
    with sqlite3.connect(db) as c:
        c.execute("UPDATE transactions SET category='Gas'")
    rm.run_import(db, _csv(row("2025-03-02", "Shell", 40, "Auto & Transport")), "b.csv", commit=True, covered={})
    with sqlite3.connect(db) as c:
        assert c.execute("SELECT category, rm_category FROM transactions").fetchone() == ("Gas", "Auto & Transport")


def test_spending_rules(tmp_path, monkeypatch):
    (rm,) = _mods(monkeypatch, "rocketmoney")
    db = tmp_path / "rm.db"
    rm.run_import(db, _csv(
        row("2025-03-01", "Employer", -3000, "Income", acct_type="Cash"),
        row("2025-03-01", "Transfer to savings", 500, "Savings Transfer", acct_type="Cash"),
        row("2025-03-01", "Card payment", 900, "Credit Card Payment", acct_type="Cash"),
        row("2025-03-01", "Venmo", -200, "Uncategorized", acct_type="Cash"),
        row("2025-03-01", "Big thing", 999, "Shopping", ignored="everything"),
        row("2025-03-05", "Chipotle", 12.5, "Dining & Drinks"),
        row("2025-03-06", "Target", -20, "Shopping"),                      # a refund
        row("2025-03-07", "Amazon", 30, "Amazon Shopping"),               # March has Amazon orders
        row("2025-04-07", "Amazon", 45, "Amazon Shopping"),               # April doesn't
        row("2025-03-08", "Amazon Prime", 14.99, "Software & Tech"),      # subscription, never covered
        row("2025-03-09", "Walmart", 60, "Groceries", desc="WAL-MART #1"),
    ), "a.csv", commit=True, covered={})
    got = {(t["name"], t["date"]): t for t in rm.spending(db, {"Amazon": {"2025-03"}, "Walmart": {"2025-03"}})}
    assert set(n for n, _ in got) == {"Chipotle", "Target", "Amazon", "Amazon Prime"}
    assert got[("Amazon", "2025-04-07")]["store"] == "Amazon"
    assert ("Amazon", "2025-03-07") not in got
    assert got[("Target", "2025-03-06")]["amount"] == -20
    assert got[("Chipotle", "2025-03-05")]["store"] == "Rocket Money"


def test_preview_counts_without_writing(tmp_path, monkeypatch):
    (rm,) = _mods(monkeypatch, "rocketmoney")
    db = tmp_path / "rm.db"
    f = _csv(row("2025-03-05", "Chipotle", 12.5, "Dining & Drinks"),
             row("2025-03-01", "Employer", -3000, "Income", acct_type="Cash"),
             row("2025-03-07", "Amazon", 30, "Amazon Shopping"))
    r = rm.run_import(db, f, "a.csv", commit=False, covered={"Amazon": {"2025-03"}})
    assert r["new_orders"] == 3 and r["items_found"] == 1 and r["total_amount"] == 12.5
    assert r["rocketmoney"]["new_transfers"] == 1 and r["rocketmoney"]["new_covered"] == 1
    with sqlite3.connect(db) as c:
        assert c.execute("SELECT COUNT(*) FROM transactions").fetchone()[0] == 0


def test_rejects_other_csv(tmp_path, monkeypatch):
    (rm,) = _mods(monkeypatch, "rocketmoney")
    try:
        rm.run_import(tmp_path / "rm.db", b"Order ID,Item\n1,Milk\n", "x.csv", commit=False, covered={})
    except rm.RocketMoneyFileError:
        return
    raise AssertionError("expected RocketMoneyFileError")


def test_migrates_old_table(tmp_path, monkeypatch):
    (rm,) = _mods(monkeypatch, "rocketmoney")
    db = tmp_path / "rm.db"
    with sqlite3.connect(db) as c:
        c.execute("""CREATE TABLE transactions (id INTEGER PRIMARY KEY AUTOINCREMENT, date TEXT NOT NULL, original_date TEXT,
            account_type TEXT, account_name TEXT, account_number TEXT, institution_name TEXT, name TEXT, custom_name TEXT,
            amount REAL, description TEXT, category TEXT, note TEXT, ignored_from TEXT, tax_deductible TEXT,
            transaction_tags TEXT, csv_filename TEXT, imported_date TEXT,
            UNIQUE(date, account_name, account_number, name, amount, description))""")
        c.execute("INSERT INTO transactions (date, original_date, account_type, account_name, account_number, institution_name, name, amount, description, category) "
                  "VALUES ('2025-03-05','2025-03-05','Credit Card','CARD ...1','1','Bank','Chipotle',12.5,'CHIPOTLE','Dining & Drinks')")
    r = rm.run_import(db, _csv(row("2025-03-05", "Chipotle", 12.5, "Dining & Drinks")), "a.csv", commit=True, covered={})
    assert r["new_orders"] == 0  # the row already there is recognised


def test_analytics_counts_rocketmoney_once(tmp_path, monkeypatch):
    rm, analytics = _mods(monkeypatch, "rocketmoney", "analytics")
    y = date.today().year - 1
    walmart = tmp_path / "walmart.db"
    with sqlite3.connect(walmart) as c:
        c.execute("CREATE TABLE orders (order_id TEXT, order_date TEXT, total_amount REAL, subtotal REAL, tax REAL, shipping REAL, tip REAL)")
        c.execute("CREATE TABLE order_items (id INTEGER PRIMARY KEY, order_id TEXT, item_name TEXT, quantity INTEGER, unit_price REAL, total_price REAL, category TEXT)")
        c.execute("INSERT INTO orders VALUES ('W1', ?, 50, 50, 0, 0, 0)", (f"{y}-03-10",))
        c.execute("INSERT INTO order_items (order_id, item_name, quantity, unit_price, total_price, category) VALUES ('W1','Milk',1,50,50,'Food')")
    rmdb = tmp_path / "rm.db"
    rm.run_import(rmdb, _csv(row(f"{y}-03-11", "Walmart", 50, "Groceries"),    # same order, via the card
                             row(f"{y}-04-11", "Walmart", 70, "Groceries"),    # no orders imported for April
                             row(f"{y}-03-12", "Chipotle", 12, "Dining & Drinks")), "a.csv", commit=True, covered={})
    for name, val in (("AMAZON_DB", tmp_path / "a.db"), ("WALMART_DB", walmart), ("GENERIC_DB", tmp_path / "g.db"), ("ROCKETMONEY_DB", rmdb),
                      ("ITEM_RENAMES_DB", tmp_path / "renames.db")):
        monkeypatch.setattr(analytics, name, str(val))

    mar = analytics.get_category_breakdown(f"{y}-03-01", f"{y}-03-31")
    assert mar["summary"]["total"] == 62.0
    assert {c["category"]: c["spend"] for c in mar["categories"] if c["spend"]} == {"Food": 50.0, "Dining & Drinks": 12.0}
    apr = analytics.get_category_breakdown(f"{y}-04-01", f"{y}-04-30")
    assert apr["summary"]["total"] == 70.0 and apr["categories"][0]["lines"][0]["store"] == "Walmart"


def test_uncategorized_card_payment_is_not_spending(tmp_path, monkeypatch):
    (rm,) = _mods(monkeypatch, "rocketmoney")
    db = tmp_path / "rm.db"
    rm.run_import(db, _csv(
        row("2025-03-01", "ONLINE TRANSFER REF #IB1 TO WELLS FARGO CASH BACK VISA", 4000, "Uncategorized", acct_type="Cash"),
        row("2025-03-02", "USAA P&C AUTOPAY 1 FUAD", 180, "Insurance", acct_type="Cash"),
    ), "a.csv", commit=True, covered={})
    assert [t["name"] for t in rm.spending(db, {})] == ["USAA P&C AUTOPAY 1 FUAD"]


def _point(monkeypatch, analytics, tmp_path, rmdb):
    for name, val in (("AMAZON_DB", tmp_path / "a.db"), ("WALMART_DB", tmp_path / "w.db"), ("GENERIC_DB", tmp_path / "g.db"), ("ROCKETMONEY_DB", rmdb),
                      ("ITEM_RENAMES_DB", tmp_path / "renames.db")):
        monkeypatch.setattr(analytics, name, str(val))


def test_yearly_expense_leaves_its_month_for_the_yearly_period(tmp_path, monkeypatch):
    rm, analytics = _mods(monkeypatch, "rocketmoney", "analytics")
    y = date.today().year - 1
    db = tmp_path / "rm.db"
    rm.run_import(db, _csv(row(f"{y}-03-15", "HOA Dues", 1200, "Bills & Utilities"),
                           row(f"{y}-03-05", "Chipotle", 12.5, "Dining & Drinks"),
                           row(f"{y - 1}-03-15", "HOA Dues", 1100, "Bills & Utilities")), "a.csv", commit=True, covered={})
    hoa = next(t for t in rm.spending(db, {}) if t["date"] == f"{y}-03-15")
    rm.set_yearly(db, hoa["id"], True, "charge")
    _point(monkeypatch, analytics, tmp_path, db)

    mar = analytics.get_category_breakdown(f"{y}-03-01", f"{y}-03-31")
    assert mar["summary"]["total"] == 12.5
    assert mar["summary"]["moved_to_yearly"] == {"total": 1200.0, "count": 1, "years": [str(y)]}
    q1 = analytics.get_category_breakdown(f"{y}-01-01", f"{y}-03-31")
    assert q1["summary"]["total"] == 12.5

    yearly = analytics.get_category_breakdown(None, None, yearly=str(y))
    assert yearly["summary"]["total"] == 1200.0 and yearly["yearly"] == str(y)
    line = yearly["categories"][0]["lines"][0]
    assert line["yearly"] == str(y) and line["rm_id"] == hoa["id"]
    # last year's HOA wasn't marked yearly, so there's nothing to compare against
    assert yearly["summary"]["prev_total"] == 0

    full = analytics.get_category_breakdown(f"{y}-01-01", f"{y}-12-31")
    assert full["summary"]["total"] == 1212.5 and full["summary"]["yearly_spend"] == 1200.0

    m = full["matrix"]
    hoa_row = next(r for r in m["rows"] if r["category"] == "Bills & Utilities")
    assert hoa_row["values"][m["months"].index(f"{y}-13")] == 1200.0
    assert hoa_row["values"][m["months"].index(f"{y}-03")] == 0.0
    assert m["has_data"][m["months"].index(f"{y}-13")]

    rm.set_yearly(db, hoa["id"], False, "charge")
    assert analytics.get_category_breakdown(f"{y}-03-01", f"{y}-03-31")["summary"]["total"] == 1212.5


def test_yearly_by_merchant_covers_next_years_charge(tmp_path, monkeypatch):
    (rm,) = _mods(monkeypatch, "rocketmoney")
    db = tmp_path / "rm.db"
    rm.run_import(db, _csv(row("2025-06-01", "WMT PLUS 2025", 98, "Shopping")), "a.csv", commit=True, covered={})
    rm.set_yearly(db, rm.spending(db, {})[0]["id"], True, "merchant")
    rm.run_import(db, _csv(row("2026-06-01", "WMT PLUS 2026", 98, "Shopping")), "b.csv", commit=True, covered={})
    rows = rm.spending(db, {})
    assert [r["yearly"]["year"] for r in sorted(rows, key=lambda r: r["date"])] == ["2025", "2026"]
    rules = rm.list_yearly(db)
    assert len(rules) == 1 and rules[0]["charges"] == 2
    # Turning one charge back to monthly lifts the merchant rule too.
    rm.set_yearly(db, rows[0]["id"], False, "charge")
    assert rm.list_yearly(db) == [] and all(r["yearly"] is None for r in rm.spending(db, {}))


def test_rename_and_note_survive_reimport(tmp_path, monkeypatch):
    (rm,) = _mods(monkeypatch, "rocketmoney")
    db = tmp_path / "rm.db"
    f = _csv(row("2025-03-02", "SQ *JOES", 40, "Dining & Drinks"))
    rm.run_import(db, f, "a.csv", commit=True, covered={})
    tid = rm.spending(db, {})[0]["id"]
    rm.update_transaction(db, tid, name="Joe's Pizza", note="Birthday dinner")
    rm.run_import(db, _csv(row("2025-03-02", "Square Joes", 40, "Dining & Drinks", desc="SQ *JOES")), "b.csv",
                  commit=True, covered={})
    t = rm.get_transaction(db, tid, {})
    assert t["name"] == "Joe's Pizza" and t["rm_name"] == "Square Joes" and t["note"] == "Birthday dinner"
    assert rm.spending(db, {})[0]["name"] == "Joe's Pizza"
    rm.update_transaction(db, tid, name="", note="")  # back to Rocket Money's name, no note
    t = rm.get_transaction(db, tid, {})
    assert t["name"] == "Square Joes" and t["note"] is None and not t["renamed"]
    assert rm.list_transactions(db, {}, q="square")["total"] == 1


def test_renamed_charge_still_matches_merchant_yearly_rule(tmp_path, monkeypatch):
    (rm,) = _mods(monkeypatch, "rocketmoney")
    db = tmp_path / "rm.db"
    rm.run_import(db, _csv(row("2025-06-01", "WMT PLUS 2025", 98, "Shopping")), "a.csv", commit=True, covered={})
    tid = rm.spending(db, {})[0]["id"]
    rm.set_yearly(db, tid, True, "merchant")
    rm.update_transaction(db, tid, name="Walmart+ membership")
    assert rm.spending(db, {})[0]["yearly"] is not None


def test_itemized_charge_splits_categories_and_still_adds_up(tmp_path, monkeypatch):
    rm, analytics = _mods(monkeypatch, "rocketmoney", "analytics")
    y = date.today().year - 1
    db = tmp_path / "rm.db"
    rm.run_import(db, _csv(row(f"{y}-03-02", "Costco", 107.50, "Shopping"),
                           row(f"{y}-03-09", "Target", 20, "Shopping")), "a.csv", commit=True, covered={})
    costco = next(t for t in rm.spending(db, {}) if t["name"] == "Costco")["id"]
    target = next(t for t in rm.spending(db, {}) if t["name"] == "Target")["id"]
    rm.set_items(db, costco, [{"name": "Milk", "amount": 60, "qty": 2, "category": "Groceries"},
                              {"name": "Towels", "amount": 40, "category": "Household"}])
    rm.set_items(db, target, [{"name": "Toy", "amount": 25, "category": "Toys"}])  # $5 coupon at the till
    _point(monkeypatch, analytics, tmp_path, db)

    r = analytics.get_category_breakdown(f"{y}-03-01", f"{y}-03-31")
    cats = {c["category"]: c["spend"] for c in r["categories"] if c["spend"]}
    assert cats == {"Groceries": 60.0, "Household": 40.0, "Toys": 25.0, "Shopping": -5.0}
    assert r["summary"]["overhead"] == 7.5 and r["summary"]["total"] == 127.5
    milk = next(c for c in r["categories"] if c["category"] == "Groceries")["lines"][0]
    assert milk["txn_name"] == "Costco" and milk["qty"] == 2

    # Rename an item by saving the list again; a bad amount is refused.
    rm.set_items(db, costco, [{"name": "Whole milk", "amount": 60, "qty": 2, "category": "Groceries"},
                              {"name": "Towels", "amount": 40, "category": "Household"}])
    assert [i["name"] for i in rm.get_transaction(db, costco, {})["items"]] == ["Whole milk", "Towels"]
    try:
        rm.set_items(db, costco, [{"name": "Milk", "amount": "lots"}])
        raise AssertionError("expected ValueError")
    except ValueError:
        pass
    rm.set_items(db, costco, [])
    assert analytics.get_category_breakdown(f"{y}-03-01", f"{y}-03-31")["summary"]["overhead"] == 0
