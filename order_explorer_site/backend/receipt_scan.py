"""Add transactions from a photo: a receipt, or a screenshot of a statement.

The local vision model (Qwen on the GPU box, the same OpenAI-compatible server the
assistant chats with) reads the image into transactions. Nothing is saved until you
review them. Each one is matched against transactions you already have (same amount,
within a few days): a match gets the receipt's items/note/photo attached instead of
a second copy; anything else becomes a new transaction stored with your Rocket Money
ones, which a later Rocket Money import merges into rather than duplicating.
"""

from __future__ import annotations

import base64
import hashlib
import io
import json
import os
import re
import urllib.error
import urllib.request
from datetime import date, datetime, timedelta
from pathlib import Path
from typing import Any, Dict, List, Optional

import rocketmoney
from database import _REPO_ROOT

RECEIPTS_DIR = _REPO_ROOT / "data" / "ledger" / "receipts"
MATCH_DAYS = 5
MAX_SIDE = 2000
MANUAL_PREFIX = "manual:"
MANUAL_INSTITUTION = "Photo"


class ScanError(Exception):
    pass


def _llm() -> tuple:
    base = os.getenv("RECEIPT_LLM_BASE_URL") or os.getenv("LOCAL_LLM_BASE_URL") or "http://localhost:8080/v1"
    model = os.getenv("RECEIPT_LLM_MODEL") or os.getenv("LOCAL_LLM_MODEL") or "qwen3.6-27b"
    return base.rstrip("/"), model


def prepare_image(data: bytes) -> bytes:
    """Upright, at most MAX_SIDE px, as JPEG (keeps the request small and the photo storable)."""
    from PIL import Image, ImageOps
    try:
        try:
            import pillow_heif  # iPhone photos, when available
            pillow_heif.register_heif_opener()
        except ImportError:
            pass
        im = Image.open(io.BytesIO(data))
        im = ImageOps.exif_transpose(im)
    except Exception as e:  # PIL raises a variety of errors on bad files
        raise ScanError(f"That file isn't an image I can read ({e.__class__.__name__}). Try a JPG or PNG.")
    if im.mode not in ("RGB", "L"):
        im = im.convert("RGB")
    im.thumbnail((MAX_SIDE, MAX_SIDE))
    out = io.BytesIO()
    im.save(out, format="JPEG", quality=88)
    return out.getvalue()


def _prompt(categories: List[str], today: str) -> str:
    return f"""You read photos of receipts, invoices and screenshots of bank/card statements and turn them into transactions.
Today is {today}.

Reply with JSON only, no prose:
{{"kind": "receipt" | "statement" | "other",
  "transactions": [
    {{"date": "YYYY-MM-DD", "merchant": "store or payee name",
      "amount": 0.00,
      "category": "one of the categories below",
      "items": [{{"name": "item", "qty": 1, "amount": 0.00, "category": "one of the categories below"}}],
      "note": "anything useful (last 4 of card, order number), or empty"}}
  ]}}

Rules:
- A receipt or invoice is ONE transaction. "amount" is the final total actually paid (after tax, tip, discounts). List every purchased line in "items" with its line total (qty x price); put discounts/coupons as items with negative amounts. Do NOT list subtotal, tax, total, change, or payment lines as items.
- A statement or list of transactions: one transaction per row, "items" empty. Skip card payments, transfers between accounts, and deposits/income. A refund or return is a negative amount.
- Spending is a positive amount.
- If the year isn't shown, use the most recent date that is not after today.
- Clean up merchant names (e.g. "KROGER #512" -> "Kroger"), but keep item names close to what's printed, expanding obvious abbreviations.
- Pick categories only from this list: {", ".join(categories)}.
- If the image has no transactions, return {{"kind": "other", "transactions": []}}."""


def _call_model(jpeg: bytes, categories: List[str]) -> Dict[str, Any]:
    base, model = _llm()
    body = {
        "model": model,
        "temperature": 0,
        "max_tokens": 4096,
        "chat_template_kwargs": {"enable_thinking": False},
        "response_format": {"type": "json_object"},
        "messages": [
            {"role": "system", "content": _prompt(categories, date.today().isoformat())},
            {"role": "user", "content": [
                {"type": "text", "text": "Read this image and return the transactions as JSON."},
                {"type": "image_url", "image_url": {"url": "data:image/jpeg;base64," + base64.b64encode(jpeg).decode()}},
            ]},
        ],
    }
    req = urllib.request.Request(f"{base}/chat/completions", data=json.dumps(body).encode(),
                                 headers={"Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=240) as r:
            resp = json.load(r)
    except urllib.error.HTTPError as e:
        raise ScanError(f"The AI model refused the image ({e.code}): {e.read()[:300].decode(errors='replace')}")
    except (urllib.error.URLError, TimeoutError, OSError) as e:
        raise ScanError("Couldn't reach the AI model on the GPU box. It may be busy (image generation pauses it) "
                        f"or restarting; try again in a minute. ({e})")
    text = (resp.get("choices") or [{}])[0].get("message", {}).get("content") or ""
    return _parse_json(text)


def _parse_json(text: str) -> Dict[str, Any]:
    text = re.sub(r"<think>.*?</think>", "", text, flags=re.S).strip()
    m = re.search(r"```(?:json)?\s*(.*?)```", text, flags=re.S)
    if m:
        text = m.group(1)
    start, end = text.find("{"), text.rfind("}")
    if start < 0 or end < 0:
        raise ScanError("The AI model didn't return any transactions for that image.")
    try:
        return json.loads(text[start:end + 1])
    except json.JSONDecodeError:
        raise ScanError("The AI model's answer couldn't be read; try again or use a clearer photo.")


def _num(v: Any) -> Optional[float]:
    if isinstance(v, (int, float)):
        return float(v)
    if isinstance(v, str):
        s = v.replace("$", "").replace(",", "").strip()
        neg = s.startswith("(") and s.endswith(")")
        try:
            n = float(s.strip("()"))
            return -n if neg else n
        except ValueError:
            return None
    return None


def _date(v: Any) -> Optional[str]:
    s = str(v or "").strip()
    for fmt in ("%Y-%m-%d", "%m/%d/%Y", "%m/%d/%y", "%Y/%m/%d", "%d %b %Y", "%b %d, %Y", "%B %d, %Y"):
        try:
            return datetime.strptime(s, fmt).date().isoformat()
        except ValueError:
            continue
    return None


def _clean(raw: Dict[str, Any], categories: List[str]) -> List[Dict[str, Any]]:
    by_lower = {c.lower(): c for c in categories}

    def cat(v: Any) -> Optional[str]:
        return by_lower.get(str(v or "").strip().lower())

    out = []
    for t in raw.get("transactions") or []:
        if not isinstance(t, dict):
            continue
        amount = _num(t.get("amount"))
        items = []
        for i in t.get("items") or []:
            if not isinstance(i, dict) or not str(i.get("name") or "").strip():
                continue
            a = _num(i.get("amount"))
            if a is None:
                continue
            q = _num(i.get("qty")) or 1
            items.append({"name": str(i["name"]).strip()[:200], "qty": q if q > 0 else 1, "amount": round(a, 2),
                          "category": cat(i.get("category"))})
        if amount is None and items:
            amount = sum(i["amount"] for i in items)
        if amount is None:
            continue
        out.append({
            "date": _date(t.get("date")) or date.today().isoformat(),
            "date_read": bool(_date(t.get("date"))),
            "merchant": str(t.get("merchant") or "").strip()[:200] or "Unknown",
            "amount": round(amount, 2),
            "category": cat(t.get("category")),
            "items": items,
            "note": str(t.get("note") or "").strip()[:500],
        })
    return out


def _categories(db_path) -> List[str]:
    cats = set()
    conn = rocketmoney.connect(db_path)
    try:
        for (c,) in conn.execute("SELECT DISTINCT category FROM transactions WHERE category IS NOT NULL AND category != ''"):
            if c not in rocketmoney.NOT_SPENDING:
                cats.add(c)
    finally:
        conn.close()
    try:
        import budget
        conn = budget.connect()
        cats.update(r[0] for r in conn.execute("SELECT category FROM budgets") if r[0] != budget.EVERYTHING_ELSE)
        conn.close()
    except Exception:
        pass
    return sorted(cats) or ["Groceries", "Dining & Drinks", "Shopping", "Auto & Transport", "Home & Garden"]


def find_matches(db_path, amount: float, day: str) -> List[Dict[str, Any]]:
    """Transactions you already have that look like this one: same amount, within MATCH_DAYS."""
    try:
        d = date.fromisoformat(day)
    except ValueError:
        return []
    lo, hi = (d - timedelta(days=MATCH_DAYS)).isoformat(), (d + timedelta(days=MATCH_DAYS)).isoformat()
    conn = rocketmoney.connect(db_path)
    try:
        rows = [dict(r) for r in conn.execute(
            "SELECT t.*, (SELECT COUNT(*) FROM transaction_items i WHERE i.txn_id = t.id) AS n_items "
            "FROM transactions t WHERE date BETWEEN ? AND ? AND ABS(amount - ?) < 0.005", (lo, hi, amount))]
    finally:
        conn.close()
    out = []
    for r in rows:
        out.append({
            "id": r["id"], "date": r["date"], "name": rocketmoney.display_name(r), "amount": r["amount"],
            "account": r.get("account_name") or r.get("institution_name") or "",
            "category": r.get("category"), "items": r["n_items"],
            "from_photo": (r["txn_key"] or "").startswith(MANUAL_PREFIX),
            "days_off": abs((date.fromisoformat(r["date"][:10]) - d).days),
        })
    out.sort(key=lambda m: (m["days_off"], m["from_photo"]))
    return out


def scan(data: bytes, db_path) -> Dict[str, Any]:
    jpeg = prepare_image(data)
    categories = _categories(db_path)
    raw = _call_model(jpeg, categories)
    txns = _clean(raw, categories)
    RECEIPTS_DIR.mkdir(parents=True, exist_ok=True)
    name = f"{datetime.now():%Y%m%d-%H%M%S}-{hashlib.sha1(jpeg).hexdigest()[:8]}.jpg"
    (RECEIPTS_DIR / name).write_bytes(jpeg)
    for t in txns:
        t["matches"] = find_matches(db_path, t["amount"], t["date"])
    return {"kind": raw.get("kind") or "other", "receipt": name, "transactions": txns, "categories": categories}


def receipt_path(name: str) -> Path:
    if not re.fullmatch(r"[0-9]{8}-[0-9]{6}-[0-9a-f]{8}\.jpg", name or ""):
        raise LookupError("No such receipt")
    p = RECEIPTS_DIR / name
    if not p.exists():
        raise LookupError("No such receipt")
    return p


def commit(db_path, receipt: Optional[str], txns: List[Dict[str, Any]]) -> Dict[str, Any]:
    """Save reviewed transactions. Each has action 'new', 'attach' (with txn_id) or 'skip'."""
    if receipt:
        receipt_path(receipt)  # validates the name
    added, attached = [], []
    for n, t in enumerate(txns, start=1):
        action = t.get("action")
        if action == "skip":
            continue
        items = [i for i in (t.get("items") or []) if str(i.get("name") or "").strip()]
        note = (t.get("note") or "").strip()
        if action == "attach":
            txn_id = int(t.get("txn_id") or 0)
            rocketmoney.get_transaction(db_path, txn_id, {})  # LookupError if gone
            if items:
                rocketmoney.set_items(db_path, txn_id, items)
            if note:
                rocketmoney.update_transaction(db_path, txn_id, note=note)
            _set_receipt(db_path, txn_id, receipt)
            attached.append(txn_id)
        elif action == "new":
            amount = _num(t.get("amount"))
            day = _date(t.get("date"))
            merchant = (t.get("merchant") or "").strip()
            if amount is None or not day or not merchant:
                raise ValueError(f"Transaction {n} needs a date, a merchant and an amount")
            txn_id = add_manual(db_path, day, merchant, round(amount, 2), (t.get("category") or "").strip() or None,
                                note, receipt)
            if items:
                rocketmoney.set_items(db_path, txn_id, items)
            added.append(txn_id)
        else:
            raise ValueError(f"Transaction {n}: unknown action {action!r}")
    return {"added": added, "attached": attached}


def add_manual(db_path, day: str, merchant: str, amount: float, category: Optional[str], note: str,
               receipt: Optional[str]) -> int:
    return rocketmoney.add_manual(db_path, day, merchant, amount, category, note, receipt, source="Photo")


def _set_receipt(db_path, txn_id: int, receipt: Optional[str]) -> None:
    if not receipt:
        return
    conn = rocketmoney.connect(db_path)
    try:
        conn.execute("UPDATE transactions SET receipt = ? WHERE id = ?", (receipt, txn_id))
        conn.commit()
    finally:
        conn.close()
