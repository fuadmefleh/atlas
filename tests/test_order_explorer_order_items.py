"""GET /orders/{id}/items on the order-explorer backend.

get_order_items() rows carry no `date` (the order's date lives on the order),
so the response model must not require it — under Pydantic v2 an
``Optional[str]`` field with no default is required, which made this endpoint
500 for every order.
"""
import sys
from pathlib import Path

from fastapi.testclient import TestClient

_BACKEND = Path(__file__).resolve().parent.parent / "order_explorer_site" / "backend"


def test_order_items_without_date_load(monkeypatch):
    monkeypatch.syspath_prepend(str(_BACKEND))
    for mod in ("main", "database", "order_import"):
        sys.modules.pop(mod, None)
    import main

    rows = [{
        "name": "Whole Milk, Gallon", "price": 2.54, "quantity": 3, "total_price": 7.62,
        "category": "Food", "source": "Walmart", "order_id": "walmart_2000155-00116007",
        "delivery_status": "Delivered",
    }]
    monkeypatch.setattr(main, "get_order_items", lambda order_id: rows)
    client = TestClient(main.app)

    resp = client.get("/orders/walmart_2000155-00116007/items", headers={"X-API-Key": main.API_KEY})

    assert resp.status_code == 200
    body = resp.json()
    assert body[0]["name"] == "Whole Milk, Gallon"
    assert body[0]["quantity"] == 3
    assert body[0]["date"] is None


def test_bulk_category_update(monkeypatch):
    monkeypatch.syspath_prepend(str(_BACKEND))
    for mod in ("main", "database", "order_import"):
        sys.modules.pop(mod, None)
    import main

    calls = []
    monkeypatch.setattr(main, "update_item_category", lambda n, c: calls.append((n, c)) or n != "Gone")
    client = TestClient(main.app)
    h = {"X-API-Key": main.API_KEY}

    resp = client.patch("/items/category/bulk", headers=h,
                        json={"item_names": ["Soil", "Bowls", "Soil", "Gone"], "new_category": " Home & Garden "})
    assert resp.status_code == 200
    assert resp.json() == {"success": True, "updated": 2, "requested": 3}
    assert calls == [("Soil", "Home & Garden"), ("Bowls", "Home & Garden"), ("Gone", "Home & Garden")]

    assert client.patch("/items/category/bulk", headers=h, json={"item_names": ["Soil"], "new_category": "  "}).status_code == 400
