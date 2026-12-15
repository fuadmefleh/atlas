"""Per-category monthly budgets."""
import sqlite3
import sys
from pathlib import Path

_BACKEND = Path(__file__).resolve().parent.parent / "order_explorer_site" / "backend"


def _setup(tmp_path, monkeypatch):
    monkeypatch.syspath_prepend(str(_BACKEND))
    for m in ("database", "analytics", "rocketmoney", "budget"):
        sys.modules.pop(m, None)
    import analytics, budget
    w = tmp_path / "walmart.db"
    with sqlite3.connect(w) as c:
        c.execute("CREATE TABLE orders (order_id TEXT, order_date TEXT, total_amount REAL, subtotal REAL, tax REAL, shipping REAL, tip REAL)")
        c.execute("CREATE TABLE order_items (id INTEGER PRIMARY KEY, order_id TEXT, item_name TEXT, quantity INTEGER, unit_price REAL, total_price REAL, category TEXT)")
        # $110 order: $60 Food + $40 Household + $10 tax split 60/40.
        c.execute("INSERT INTO orders VALUES ('W1','2025-03-10',110,100,10,0,0)")
        c.executemany("INSERT INTO order_items (order_id,item_name,quantity,unit_price,total_price,category) VALUES (?,?,?,?,?,?)",
                      [("W1", "Milk", 1, 60, 60, "Food"), ("W1", "Soap", 1, 40, 40, "Household")])
    rm = tmp_path / "rm.db"
    import rocketmoney
    head = "Date,Original Date,Account Type,Account Name,Account Number,Institution Name,Name,Custom Name,Amount,Description,Category,Note,Ignored From,Tax Deductible,Transaction Tags\n"
    rocketmoney.run_import(rm, (head + "2025-03-11,2025-03-11,Credit Card,C,1,B,Cafe,,25,CAFE,Dining & Drinks,,,,\n"
                                "2025-03-12,2025-03-12,Credit Card,C,1,B,Bank fee,,5,FEE,Fees,,,,\n"
                                "2025-02-12,2025-02-12,Credit Card,C,1,B,Cafe,,15,CAFE,Dining & Drinks,,,,\n").encode(),
                           "a.csv", commit=True, covered={})
    for name, val in (("AMAZON_DB", tmp_path / "a.db"), ("WALMART_DB", w), ("GENERIC_DB", tmp_path / "g.db"),
                      ("ROCKETMONEY_DB", rm), ("ITEM_RENAMES_DB", tmp_path / "r.db")):
        monkeypatch.setattr(analytics, name, str(val))
    monkeypatch.setattr(budget, "BUDGET_DB", str(tmp_path / "budget.db"))
    return budget


def test_budget_counts_spending_toward_budgets_with_tax_split(tmp_path, monkeypatch):
    budget = _setup(tmp_path, monkeypatch)
    d = budget.get_budget("2025-03")
    rows = {r["category"]: r for r in d["rows"]}
    assert rows["Groceries"]["budget"] == 700 and rows["Groceries"]["spent"] == 66.0  # Food + 60% of tax
    assert rows["Home & Garden"]["spent"] == 44.0
    assert rows["Dining & Drinks"]["spent"] == 25.0 and rows["Dining & Drinks"]["left"] == 175.0
    assert rows["Everything Else"]["spent"] == 5.0  # Fees has no budget or mapping
    assert d["total_spent"] == 140.0
    assert rows["Dining & Drinks"]["avg"] == 15.0  # Feb was the only earlier month with data
    assert {s["category"] for s in rows["Groceries"]["sources"]} == {"Food"}

    budget.set_mapping("Fees", "Shopping")
    budget.save_budgets([{"category": "Groceries", "amount": 650}, {"category": "Shopping", "amount": 400}])
    rows = {r["category"]: r for r in budget.get_budget("2025-03")["rows"]}
    assert list(rows) == ["Groceries", "Shopping", "Everything Else"]
    assert rows["Groceries"]["budget"] == 650
    assert rows["Shopping"]["spent"] == 5.0
    assert rows["Everything Else"]["spent"] == 25.0 + 44.0  # Dining and Household lost their budgets


def test_breakdown_shows_each_categorys_budget_for_the_period(tmp_path, monkeypatch):
    _setup(tmp_path, monkeypatch)
    import analytics
    d = analytics.get_category_breakdown("2025-03-01", "2025-03-31")
    cats = {c["category"]: c for c in d["categories"]}
    assert cats["Dining & Drinks"]["budget"]["own"] is True
    assert (cats["Dining & Drinks"]["budget"]["amount"], cats["Dining & Drinks"]["budget"]["spent"]) == (200, 25.0)
    assert cats["Food"]["budget"]["name"] == "Groceries" and cats["Food"]["budget"]["own"] is False
    assert cats["Food"]["budget"]["spent"] == 66.0
    assert d["budget_total"] == 8144
    q = analytics.get_category_breakdown("2025-01-01", "2025-03-31")
    assert {c["category"]: c for c in q["categories"]}["Dining & Drinks"]["budget"]["amount"] == 600


def test_breakdown_income_and_savings(tmp_path, monkeypatch):
    _setup(tmp_path, monkeypatch)
    import analytics, rocketmoney
    rm = analytics.ROCKETMONEY_DB
    head = "Date,Original Date,Account Type,Account Name,Account Number,Institution Name,Name,Custom Name,Amount,Description,Category,Note,Ignored From,Tax Deductible,Transaction Tags\n"
    rocketmoney.run_import(rm, (head + "2025-03-15,2025-03-15,Cash,Chk,9,B,ACME PAYROLL,,-1000,PAY,Income,,,,\n"
                                "2025-03-16,2025-03-16,Cash,Chk,9,B,Ignored pay,,-50,X,Income,,everything,,\n"
                                "2025-03-17,2025-03-17,Cash,Chk,9,B,To savings,,-300,X,Savings Transfer,,,,\n").encode(),
                           "inc.csv", commit=True, covered={})
    d = analytics.get_category_breakdown("2025-03-01", "2025-03-31")
    s = d["summary"]
    assert s["income"] == 1000.0 and s["total"] == 140.0
    assert s["saved"] == 860.0 and s["savings_rate"] == 86.0
    assert [x["name"] for x in d["income"]] == ["ACME PAYROLL"]
    i = d["matrix"]["months"].index("2025-03")
    assert d["matrix"]["income"][i] == 1000.0 and d["matrix"]["saved"][i] == 860.0
    assert d["matrix"]["saved"][d["matrix"]["months"].index("2025-13")] is None
    # Spending isn't affected by income transactions.
    assert analytics.get_category_breakdown("2025-03-01", "2025-03-31", store="Walmart")["summary"]["income"] is None


def test_income_you_add_counts_can_be_deleted_and_merges_on_import(tmp_path, monkeypatch):
    _setup(tmp_path, monkeypatch)
    import analytics, rocketmoney
    rm = analytics.ROCKETMONEY_DB
    txn_id = rocketmoney.add_manual(rm, "2025-03-20", "Side work", -500.0, "Income", "cash job", source="Manual")
    d = analytics.get_category_breakdown("2025-03-01", "2025-03-31")
    assert d["summary"]["income"] == 500.0 and d["summary"]["total"] == 140.0  # not spending
    assert d["income"][0]["manual"] is True and d["income"][0]["note"] == "cash job"
    # The bank's copy of the same deposit fills it in instead of doubling it.
    head = "Date,Original Date,Account Type,Account Name,Account Number,Institution Name,Name,Custom Name,Amount,Description,Category,Note,Ignored From,Tax Deductible,Transaction Tags\n"
    out = rocketmoney.run_import(rm, (head + "2025-03-21,2025-03-21,Cash,Chk,9,B,DEPOSIT,,-500,DEP,Uncategorized,,,,\n").encode(),
                                 "b.csv", commit=True, covered={})
    assert out["rocketmoney"]["matched_photos"] == 1
    d = analytics.get_category_breakdown("2025-03-01", "2025-03-31")
    assert d["summary"]["income"] == 500.0 and d["income"][0]["manual"] is False
    other = rocketmoney.add_manual(rm, "2025-03-25", "Gift", -50.0, "Income", source="Manual")
    rocketmoney.delete_transaction(rm, other)
    assert analytics.get_category_breakdown("2025-03-01", "2025-03-31")["summary"]["income"] == 500.0
    # A bank transaction can be deleted too, and re-importing the same export doesn't bring it back.
    rocketmoney.delete_transaction(rm, txn_id)
    assert analytics.get_category_breakdown("2025-03-01", "2025-03-31")["summary"]["income"] == 0
    out = rocketmoney.run_import(rm, (head + "2025-03-21,2025-03-21,Cash,Chk,9,B,DEPOSIT,,-500,DEP,Uncategorized,,,,\n").encode(),
                                 "b.csv", commit=True, covered={})
    assert out["new_orders"] == 0 and out["rocketmoney"]["skipped_deleted"] == 1
    assert analytics.get_category_breakdown("2025-03-01", "2025-03-31")["summary"]["income"] == 0

    # Both deletions sit in the trash; restoring puts the bank one back and lets imports see it again.
    trash = rocketmoney.list_trash(rm)
    assert {t["id"] for t in trash["transactions"]} == {txn_id, other} and trash["days"] == 30
    assert all(t["days_left"] == 29 or t["days_left"] == 30 for t in trash["transactions"])
    rocketmoney.restore_transaction(rm, txn_id)
    d = analytics.get_category_breakdown("2025-03-01", "2025-03-31")
    assert d["summary"]["income"] == 500.0 and d["income"][0]["id"] == txn_id and d["income"][0]["note"] == "cash job"
    out = rocketmoney.run_import(rm, (head + "2025-03-21,2025-03-21,Cash,Chk,9,B,DEPOSIT,,-500,DEP,Uncategorized,,,,\n").encode(),
                                 "b.csv", commit=True, covered={})
    assert out["new_orders"] == 0 and out["rocketmoney"]["skipped_deleted"] == 0
    # Purging empties the trash; anything older than 30 days goes on its own.
    assert rocketmoney.purge_transaction(rm) == 1 and rocketmoney.list_trash(rm)["transactions"] == []


def test_trash_keeps_items_and_purges_after_30_days(tmp_path, monkeypatch):
    _setup(tmp_path, monkeypatch)
    import analytics, rocketmoney, sqlite3
    rm = analytics.ROCKETMONEY_DB
    tid = rocketmoney.add_manual(rm, "2025-03-10", "Corner store", 12.0, "Groceries")
    rocketmoney.set_items(rm, tid, [{"name": "Milk", "qty": 1, "amount": 4.0, "category": "Groceries"}])
    rocketmoney.delete_transaction(rm, tid)
    assert rocketmoney.list_trash(rm)["transactions"][0]["item_count"] == 1
    rocketmoney.restore_transaction(rm, tid)
    assert [i["name"] for i in rocketmoney.get_transaction(rm, tid, {})["items"]] == ["Milk"]
    rocketmoney.delete_transaction(rm, tid)
    conn = sqlite3.connect(rm)
    conn.execute("UPDATE trash SET deleted = '2000-01-01T00:00:00'")
    conn.commit()
    conn.close()
    assert rocketmoney.list_trash(rm)["transactions"] == []


def test_breakdown_projects_savings_if_every_budget_is_used(tmp_path, monkeypatch):
    budget = _setup(tmp_path, monkeypatch)
    import analytics, rocketmoney
    budget.save_budgets([{"category": "Groceries", "amount": 50}, {"category": "Dining & Drinks", "amount": 200}])
    rocketmoney.add_manual(analytics.ROCKETMONEY_DB, "2025-03-15", "Pay", -1000.0, "Income", source="Manual")
    p = analytics.get_category_breakdown("2025-03-01", "2025-03-31")["projection"]
    # Groceries 66 of 50 (over 16); Dining 25 of 200 (175 left); Everything Else 49 of 0 (Household 44 + Fees 5).
    assert p["budget_left"] == 175.0
    assert p["over_budget"] == 16.0 + 49.0 and p["over_count"] == 2
    assert p["spend_if_used"] == 66.0 + 200.0 + 49.0
    assert p["saved_if_used"] == 1000.0 - 315.0
