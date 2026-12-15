"""Adding transactions from a photo: cleaning the model's answer, matching, saving, and merging on import."""
import sys
from pathlib import Path

_BACKEND = Path(__file__).resolve().parent.parent / "order_explorer_site" / "backend"
HEAD = "Date,Original Date,Account Type,Account Name,Account Number,Institution Name,Name,Custom Name,Amount,Description,Category,Note,Ignored From,Tax Deductible,Transaction Tags\n"


def _mods(monkeypatch, tmp_path):
    monkeypatch.syspath_prepend(str(_BACKEND))
    for m in ("database", "rocketmoney", "receipt_scan", "budget"):
        sys.modules.pop(m, None)
    import receipt_scan, rocketmoney
    monkeypatch.setattr(receipt_scan, "RECEIPTS_DIR", tmp_path / "receipts")
    return receipt_scan, rocketmoney


def test_clean_reads_the_models_json(tmp_path, monkeypatch):
    rs, _ = _mods(monkeypatch, tmp_path)
    raw = rs._parse_json('```json\n{"kind":"receipt","transactions":[{"date":"12/03/2026","merchant":"Kroger",'
                         '"amount":"$10.39","category":"groceries","items":[{"name":"Milk","qty":2,"amount":6.98,'
                         '"category":"Nope"},{"name":"","amount":1}]}]}\n```')
    [t] = rs._clean(raw, ["Groceries", "Shopping"])
    assert (t["date"], t["merchant"], t["amount"], t["category"]) == ("2026-12-03", "Kroger", 10.39, "Groceries")
    assert t["items"] == [{"name": "Milk", "qty": 2.0, "amount": 6.98, "category": None}]


def test_photo_transactions_attach_or_add_and_merge_on_import(tmp_path, monkeypatch):
    rs, rm = _mods(monkeypatch, tmp_path)
    db = tmp_path / "rm.db"
    rm.run_import(db, (HEAD + "2026-12-03,2026-12-03,Credit Card,Visa,1,Bank,Kroger,,10.39,KROGER 512,Groceries,,,,\n").encode(),
                  "a.csv", commit=True, covered={})
    (tmp_path / "receipts").mkdir()
    (tmp_path / "receipts" / "20261210-120000-abcdef12.jpg").write_bytes(b"jpg")

    [m] = rs.find_matches(db, 10.39, "2026-12-05")
    assert m["name"] == "Kroger" and m["days_off"] == 2 and not m["from_photo"]

    res = rs.commit(db, "20261210-120000-abcdef12.jpg", [
        {"action": "attach", "txn_id": m["id"], "note": "weekly shop",
         "items": [{"name": "Milk", "qty": 1, "amount": 3.49, "category": "Groceries"}]},
        {"action": "new", "date": "2026-12-08", "merchant": "Starbucks", "amount": 6.45, "category": "Dining & Drinks",
         "items": []},
        {"action": "skip"},
    ])
    kroger = rm.get_transaction(db, m["id"], {})
    assert kroger["items"][0]["name"] == "Milk" and kroger["note"] == "weekly shop"
    assert kroger["receipt"] == "20261210-120000-abcdef12.jpg"
    [sb_id] = res["added"]
    sb = rm.get_transaction(db, sb_id, {})
    assert sb["from_photo"] and sb["name"] == "Starbucks" and sb["category"] == "Dining & Drinks"
    assert {t["name"] for t in rm.spending(db, {})} == {"Kroger", "Starbucks"}

    # Rocket Money later exports the same Starbucks charge (a day later): it fills
    # in the photo transaction instead of adding a second one.
    out = rm.run_import(db, (HEAD + "2026-12-09,2026-12-09,Credit Card,Visa,1,Bank,STARBUCKS 1234,,6.45,SBUX,Restaurants,,,,\n").encode(),
                        "b.csv", commit=True, covered={})
    assert out["new_orders"] == 0 and out["rocketmoney"]["matched_photos"] == 1
    sb = rm.get_transaction(db, sb_id, {})
    assert not sb["from_photo"] and sb["date"] == "2026-12-09"
    assert sb["name"] == "Starbucks" and sb["category"] == "Dining & Drinks"  # your name and category stay
    assert len(rm.spending(db, {})) == 2
    # Importing the same file again changes nothing.
    again = rm.run_import(db, (HEAD + "2026-12-09,2026-12-09,Credit Card,Visa,1,Bank,STARBUCKS 1234,,6.45,SBUX,Restaurants,,,,\n").encode(),
                          "b.csv", commit=True, covered={})
    assert again["new_orders"] == 0 and len(rm.spending(db, {})) == 2


def test_receipt_names_are_checked(tmp_path, monkeypatch):
    rs, _ = _mods(monkeypatch, tmp_path)
    for bad in ("../../.env", "x.jpg", "20261210-120000-abcdef12.jpg"):
        try:
            rs.receipt_path(bad)
            raise AssertionError(bad)
        except LookupError:
            pass
