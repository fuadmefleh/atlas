"""Analytics page backend: period math, gaps, and the LLM categorization job."""
import asyncio
import json
import sqlite3
import sys
from datetime import date
from pathlib import Path

_BACKEND = Path(__file__).resolve().parent.parent / "order_explorer_site" / "backend"


def _import(monkeypatch, *mods):
    monkeypatch.syspath_prepend(str(_BACKEND))
    for m in ("database", *mods):
        sys.modules.pop(m, None)
    return [__import__(m) for m in mods]


def _walmart_db(path, orders, items):
    with sqlite3.connect(path) as c:
        c.execute("CREATE TABLE orders (order_id TEXT, order_date TEXT, total_amount REAL, subtotal REAL, tax REAL, shipping REAL, tip REAL)")
        c.execute("CREATE TABLE order_items (id INTEGER PRIMARY KEY, order_id TEXT, item_name TEXT, quantity INTEGER, unit_price REAL, total_price REAL, category TEXT)")
        c.executemany("INSERT INTO orders VALUES (?,?,?,?,?,?,?)", orders)
        c.executemany("INSERT INTO order_items (order_id, item_name, quantity, unit_price, total_price, category) VALUES (?,?,?,?,?,?)", items)


def _point_at(monkeypatch, mod, tmp_path, walmart):
    for name, val in (("AMAZON_DB", tmp_path / "none_a.db"), ("WALMART_DB", walmart), ("GENERIC_DB", tmp_path / "none_g.db"),
                      ("ROCKETMONEY_DB", tmp_path / "none_rm.db"), ("ITEM_RENAMES_DB", tmp_path / "renames.db")):
        monkeypatch.setattr(mod, name, str(val))


def test_analytics_totals_overhead_and_gaps(tmp_path, monkeypatch):
    (analytics,) = _import(monkeypatch, "analytics")
    y = date.today().year - 1  # a full past year, so the current month never matters
    db = tmp_path / "walmart.db"
    _walmart_db(db,
        [("W1", f"{y}-01-10", 12.00, 10.00, 1.00, 0.0, 1.00),
         ("W2", f"{y}-04-02", 22.00, 20.00, 2.00, 0.0, 0.0)],
        [("W1", "Milk", 2, 2.50, 5.00, "Food"), ("W1", "Soap", 1, 5.00, 5.00, "Household"),
         ("W2", "Milk", 1, 3.00, 3.00, "Food"), ("W2", "Pants", 1, 17.00, 17.00, "Other")])
    _point_at(monkeypatch, analytics, tmp_path, db)

    r = analytics.get_analytics(f"{y}-01-01", f"{y}-04-30")

    k = r["kpis"]
    assert k["total"] == 34.00 and k["orders"] == 2
    assert k["item_spend"] == 30.00 and k["overhead"] == 4.00 and k["tips"] == 1.00
    assert k["months"] == 2 and k["per_month"] == 17.00  # averaged over months with data
    assert r["gaps"] == [{"from": f"{y}-02", "to": f"{y}-03", "months": 2}]
    cats = {c["category"]: c for c in r["categories"]}
    assert cats["Food"]["spend"] == 8.00 and cats["Food"]["units"] == 3
    assert r["uncategorized"]["spend"] == 17.00
    jan = next(m for m in r["monthly"] if m["month"] == f"{y}-01")
    assert jan["total"] == 12.00 and jan["overhead"] == 2.00
    assert round(sum(jan["by_category"].values()) + jan["overhead"], 2) == jan["total"]
    assert r["stores"][0]["store"] == "Walmart" and r["stores"][0]["share"] == 100.0
    assert r["top_items"][0]["name"] == "Pants"
    assert next(i for i in r["top_items"] if i["name"] == "Milk")["purchases"] == 2


def test_categorize_only_touches_other_and_can_undo(tmp_path, monkeypatch):
    (categorize,) = _import(monkeypatch, "categorize")
    db = tmp_path / "walmart.db"
    _walmart_db(db, [("W1", "2026-01-10", 30.0, 30.0, 0.0, 0.0, 0.0)],
        [("W1", "Poplin Pants", 1, 20.0, 20.0, "Other"),
         ("W1", "Garden Soil", 1, 8.0, 8.0, "Other"),
         ("W1", "Hand Soap", 1, 2.0, 2.0, "Household")])  # user's own category: must not change
    monkeypatch.setattr(categorize, "_DBS", [(str(db), "order_items")])
    monkeypatch.setattr(categorize, "RUNS_DIR", tmp_path / "runs")

    async def fake_classify(names):
        answers = {"Poplin Pants": "Clothing", "Garden Soil": "Home & Garden", "Hand Soap": "Personal Care"}
        return {i: answers[n] for i, n in enumerate(names)}
    monkeypatch.setattr(categorize, "_classify", fake_classify)

    assert [n["name"] for n in categorize._uncategorized_names()] == ["Poplin Pants", "Garden Soil"]
    # A private loop: asyncio.run() would clear the global loop that later tests rely on.
    loop = asyncio.new_event_loop()
    try:
        loop.run_until_complete(categorize._run(None))
    finally:
        loop.close()

    cats = dict(sqlite3.connect(db).execute("SELECT item_name, category FROM order_items"))
    assert cats == {"Poplin Pants": "Clothing", "Garden Soil": "Home & Garden", "Hand Soap": "Household"}
    run = json.loads(next((tmp_path / "runs").glob("*.json")).read_text())
    assert run["summary"]["items"] == 2

    assert categorize.undo_last()["reverted"] == 2
    cats = dict(sqlite3.connect(db).execute("SELECT item_name, category FROM order_items"))
    assert cats == {"Poplin Pants": "Other", "Garden Soil": "Other", "Hand Soap": "Household"}


def test_categorize_parse_rejects_unknown_categories(monkeypatch):
    (categorize,) = _import(monkeypatch, "categorize")
    got = categorize._parse('```json\n{"items":[{"i":0,"c":"clothing"},{"i":1,"c":"Snacks"},{"i":9,"c":"Food"}]}\n```', 2)
    assert got == {0: "Clothing"}


def test_category_breakdown_month(tmp_path, monkeypatch):
    (analytics,) = _import(monkeypatch, "analytics")
    y = date.today().year - 1
    db = tmp_path / "walmart.db"
    _walmart_db(db,
        [("W0", f"{y}-02-05", 6.00, 6.00, 0.0, 0.0, 0.0),
         ("W1", f"{y}-03-10", 12.00, 10.00, 1.00, 0.0, 1.00),
         ("W2", f"{y}-04-02", 22.00, 20.00, 2.00, 0.0, 0.0),
         ("W3", f"{y}-04-20", 5.00, 5.00, 0.0, 0.0, 0.0)],
        [("W0", "Milk", 2, 3.00, 6.00, "Food"),
         ("W1", "Milk", 2, 2.50, 5.00, "Food"), ("W1", "Soap", 1, 5.00, 5.00, "Household"),
         ("W2", "Milk", 1, 3.00, 3.00, "Food"), ("W2", "Pants", 1, 17.00, 17.00, "Clothing"),
         ("W3", "Bread", 1, 5.00, 5.00, "Food")])
    _point_at(monkeypatch, analytics, tmp_path, db)

    r = analytics.get_category_breakdown(f"{y}-04-01", f"{y}-04-30")

    s = r["summary"]
    assert s["total"] == 27.00 and s["item_spend"] == 25.00 and s["overhead"] == 2.00
    assert s["orders"] == 2 and s["categories"] == 2
    cats = {c["category"]: c for c in r["categories"]}
    assert [c["category"] for c in r["categories"]][:2] == ["Clothing", "Food"]
    food = cats["Food"]
    assert food["spend"] == 8.00 and food["orders"] == 2 and food["units"] == 2
    assert [l["name"] for l in food["lines"]] == ["Bread", "Milk"]  # biggest first
    # previous period is the 30 days before April 1 (Mar 2 – Mar 31)
    assert food["prev_spend"] == 5.00 and food["change"] == 3.00
    # typical month: Feb + Mar had data → (6 + 5) / 2
    assert food["typical"] == 5.50 and s["typical_months"] == 2
    # a category spent on last period but not this one still shows, at $0
    assert cats["Household"]["spend"] == 0.0 and cats["Household"]["prev_spend"] == 5.00
    m = r["matrix"]
    # 12 months ending in April, plus each year's Yearly column ('YYYY-13')
    assert m["months"][-2:] == [f"{y}-04", f"{y}-13"] and f"{y - 1}-13" in m["months"]
    assert m["months"].index(f"{y - 1}-13") == m["months"].index(f"{y - 1}-12") + 1
    apr = m["months"].index(f"{y}-04")
    food_row = next(row for row in m["rows"] if row["category"] == "Food")
    assert food_row["values"][apr - 2:apr + 1] == [6.00, 5.00, 8.00]
    assert m["totals"][apr] == 27.00 and m["has_data"][apr] and not m["has_data"][0]


def test_renamed_item_shows_new_name_survives_reimport_and_recategorizes(tmp_path, monkeypatch):
    analytics, database = _import(monkeypatch, "analytics", "database")
    y = date.today().year - 1
    db = tmp_path / "walmart.db"
    _walmart_db(db, [("W1", f"{y}-03-10", 9.00, 9.00, 0, 0, 0)],
                [("W1", "GV WHL MLK GAL", 1, 4.00, 4.00, "Food"), ("W1", "Soap", 1, 5.00, 5.00, "Household")])
    with sqlite3.connect(db) as c:  # the Items page's query also reads delivery_status
        c.execute("ALTER TABLE order_items ADD COLUMN delivery_status TEXT")
    _point_at(monkeypatch, analytics, tmp_path, db)
    for name, val in (("AMAZON_DB", tmp_path / "none_a.db"), ("WALMART_DB", db), ("GENERIC_DB", tmp_path / "none_g.db"),
                      ("ROCKETMONEY_DB", tmp_path / "none_rm.db"), ("ITEM_RENAMES_DB", tmp_path / "renames.db")):
        monkeypatch.setattr(database, name, str(val))

    database.rename_item("GV WHL MLK GAL", "Whole milk")
    r = analytics.get_category_breakdown(f"{y}-03-01", f"{y}-03-31")
    milk = next(c for c in r["categories"] if c["category"] == "Food")["lines"][0]
    assert milk["name"] == "Whole milk" and milk["orig"] == "GV WHL MLK GAL"
    assert next(i for i in database.get_all_items() if i["original_name"] == "GV WHL MLK GAL")["name"] == "Whole milk"
    assert len(database.get_item_history("Whole milk")) == 1

    # Recategorizing by the shown name reaches the stored (original) name.
    assert database.update_item_category("Whole milk", "Dairy")
    with sqlite3.connect(db) as c:
        assert c.execute("SELECT category FROM order_items WHERE item_name='GV WHL MLK GAL'").fetchone()[0] == "Dairy"

    # The order database still has the original name, so a re-import keeps the rename.
    with sqlite3.connect(db) as c:
        assert c.execute("SELECT COUNT(*) FROM order_items WHERE item_name='Whole milk'").fetchone()[0] == 0

    database.rename_item("GV WHL MLK GAL", "")  # back to the imported name
    assert next(i for i in database.get_all_items() if i["original_name"] == "GV WHL MLK GAL")["name"] == "GV WHL MLK GAL"


def test_rename_everywhere_covers_orders_bank_charges_and_typed_items(tmp_path, monkeypatch):
    rm, database = _import(monkeypatch, "rocketmoney", "database")
    db = tmp_path / "walmart.db"
    _walmart_db(db, [("W1", "2025-03-10", 4.00, 4.00, 0, 0, 0)], [("W1", "Milk", 1, 4.00, 4.00, "Food")])
    rmdb = tmp_path / "rm.db"
    head = "Date,Original Date,Account Type,Account Name,Account Number,Institution Name,Name,Custom Name,Amount,Description,Category,Note,Ignored From,Tax Deductible,Transaction Tags\n"
    rm.run_import(rmdb, (head + "2025-03-11,2025-03-11,Credit Card,C,1,B,Milk,,3.5,MILK SHOP,Groceries,,,,\n"
                         "2025-03-12,2025-03-12,Credit Card,C,1,B,Costco,,10,COSTCO,Shopping,,,,\n").encode(),
                  "a.csv", commit=True, covered={})
    costco = next(t for t in rm.spending(rmdb, {}) if t["name"] == "Costco")["id"]
    rm.set_items(rmdb, costco, [{"name": "Milk", "amount": 10, "category": "Groceries"}])
    for name, val in (("AMAZON_DB", tmp_path / "a.db"), ("WALMART_DB", db), ("GENERIC_DB", tmp_path / "g.db"),
                      ("ROCKETMONEY_DB", rmdb), ("ITEM_RENAMES_DB", tmp_path / "renames.db")):
        monkeypatch.setattr(database, name, str(val))

    counts = database.rename_everywhere("Milk", "Whole milk")
    assert counts == {"order_items": 1, "transactions": 1, "transaction_items": 1}
    assert database.load_item_renames() == {"Milk": "Whole milk"}
    assert {t["name"] for t in rm.spending(rmdb, {})} == {"Whole milk", "Costco"}
    assert rm.get_transaction(rmdb, costco, {})["items"][0]["name"] == "Whole milk"

    # Renaming the renamed item again follows it back to the imported name.
    database.rename_everywhere("Whole milk", "Milk 1gal")
    assert database.load_item_renames() == {"Milk": "Milk 1gal"}
    try:
        database.rename_everywhere("Nope", "x")
        raise AssertionError("expected LookupError")
    except LookupError:
        pass


def test_item_notes_on_order_items_bank_charges_and_typed_items(tmp_path, monkeypatch):
    rm, database, analytics = _import(monkeypatch, "rocketmoney", "database", "analytics")
    db = tmp_path / "walmart.db"
    _walmart_db(db, [("W1", "2025-03-10", 4.00, 4.00, 0, 0, 0)], [("W1", "Milk", 1, 4.00, 4.00, "Food")])
    with sqlite3.connect(db) as c:
        c.execute("ALTER TABLE order_items ADD COLUMN delivery_status TEXT")
    rmdb = tmp_path / "rm.db"
    head = "Date,Original Date,Account Type,Account Name,Account Number,Institution Name,Name,Custom Name,Amount,Description,Category,Note,Ignored From,Tax Deductible,Transaction Tags\n"
    rm.run_import(rmdb, (head + "2025-03-11,2025-03-11,Credit Card,C,1,B,Gas,,30,GAS,Auto,,,,\n"
                         "2025-03-12,2025-03-12,Credit Card,C,1,B,Costco,,10,COSTCO,Shopping,,,,\n").encode(),
                  "a.csv", commit=True, covered={})
    txns = {t["name"]: t["id"] for t in rm.spending(rmdb, {})}
    rm.set_items(rmdb, txns["Costco"], [{"name": "Eggs", "amount": 10, "category": "Groceries"}])
    for name, val in (("AMAZON_DB", tmp_path / "a.db"), ("WALMART_DB", db), ("GENERIC_DB", tmp_path / "g.db"),
                      ("ROCKETMONEY_DB", rmdb), ("ITEM_RENAMES_DB", tmp_path / "renames.db")):
        monkeypatch.setattr(database, name, str(val))
        monkeypatch.setattr(analytics, name, str(val), raising=False)

    items = {i["name"]: i for i in database.get_all_items()}
    database.set_item_note("walmart_W1", "Milk", "for the party")
    database.set_item_note(f"rm_{txns['Gas']}", "", "road trip")
    database.set_item_note(f"rm_{txns['Costco']}", "Eggs", "dozen", item_id=items["Eggs"]["item_id"])
    database.rename_item("Milk", "Whole milk")

    items = {i["name"]: i for i in database.get_all_items()}
    assert items["Whole milk"]["note"] == "for the party"  # a rename keeps the note
    assert items["Gas"]["note"] == "road trip"
    assert items["Eggs"]["note"] == "dozen"
    assert database.get_order_items("walmart_W1")[0]["note"] == "for the party"
    lines = {l["name"]: l for c in analytics.get_category_breakdown("2025-03-01", "2025-03-31")["categories"] for l in c["lines"]}
    assert (lines["Whole milk"]["note"], lines["Gas"]["note"], lines["Eggs"]["note"]) == ("for the party", "road trip", "dozen")

    # Re-saving a charge's items keeps notes that come back with them; empty clears.
    rm.set_items(rmdb, txns["Costco"], [{"name": "Eggs", "amount": 10, "note": "dozen"}])
    assert rm.get_transaction(rmdb, txns["Costco"], {})["items"][0]["note"] == "dozen"
    database.set_item_note("walmart_W1", "Milk", "")
    assert database.load_item_notes() == {}


def test_item_page_note_follows_renames(tmp_path, monkeypatch):
    rm, database = _import(monkeypatch, "rocketmoney", "database")
    db = tmp_path / "walmart.db"
    _walmart_db(db, [("W1", "2025-03-10", 4.00, 4.00, 0, 0, 0)], [("W1", "Milk", 1, 4.00, 4.00, "Food")])
    with sqlite3.connect(db) as c:
        c.execute("ALTER TABLE order_items ADD COLUMN delivery_status TEXT")
    for name, val in (("AMAZON_DB", tmp_path / "a.db"), ("WALMART_DB", db), ("GENERIC_DB", tmp_path / "g.db"),
                      ("ROCKETMONEY_DB", tmp_path / "rm.db"), ("ITEM_RENAMES_DB", tmp_path / "renames.db")):
        monkeypatch.setattr(database, name, str(val))
    assert database.get_item_page_note("Milk") is None
    database.set_item_page_note("Milk", "buy the 2-pack")
    assert database.get_item_page_note("milk") == "buy the 2-pack"
    database.rename_everywhere("Milk", "Whole milk")
    assert database.get_item_page_note("Whole milk") == "buy the 2-pack"
    database.rename_item("Milk", "")  # back to the imported name
    assert database.get_item_page_note("Milk") == "buy the 2-pack"
    database.set_item_page_note("Milk", "")
    assert database.get_item_page_note("Milk") is None
