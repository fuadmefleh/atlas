"""Sort uncategorized ("Other") items into real categories with Atlas's LLM.

Runs as a background job in this process: distinct item names currently in
"Other" go to the configured LLM (CHAT_PROVIDER — the local llama server on
this install) in batches. Only rows still in "Other" are changed, so nothing a
user categorized by hand is touched. Every change is logged to
data/categorize_runs/<run>.json so the last run can be undone.
"""

from __future__ import annotations

import asyncio
import json
import logging
import sqlite3
import sys
from datetime import datetime
from pathlib import Path
from typing import Any, Dict, List, Optional

from database import AMAZON_DB, GENERIC_DB, WALMART_DB

log = logging.getLogger(__name__)

_REPO_ROOT = Path(__file__).resolve().parent.parent.parent
RUNS_DIR = _REPO_ROOT / "data" / "categorize_runs"
BATCH = 40

# Kept to the names already used in the databases so charts don't split one
# category under two names; the last four are new.
CATEGORIES = [
    "Food", "Beverages", "Household", "Kitchen Supplies", "Personal Care", "Health",
    "Baby & Kids", "Clothing", "Toys", "Electronics", "Home & Garden", "Pet Supplies",
    "Books & Media", "Office & School", "Holiday & Gifts", "Tools & Auto", "Other",
]
_GUIDE = (
    "Food = groceries, snacks, produce, dairy, meat, frozen, pantry. "
    "Household = cleaning supplies, paper towels, trash bags, laundry, batteries, light bulbs. "
    "Kitchen Supplies = cookware, bowls, utensils, food storage, foil. "
    "Clothing = clothes, shoes, socks, jewelry, bags and accessories for anyone, including kids. "
    "Baby & Kids = diapers, wipes, baby care and baby gear (not kids' clothes or toys). "
    "Toys = toys, games, puzzles, LEGO. "
    "Home & Garden = furniture, decor, bedding, storage, plants, soil, outdoor. "
    "Holiday & Gifts = seasonal decorations, ornaments, gift sets, cards, wrapping, party supplies. "
    "Health = medicine, vitamins, first aid. Personal Care = toiletries, cosmetics, hair and skin care. "
    "Use Other only if nothing fits."
)

# Item tables per database: (path, table).
_DBS = [
    (AMAZON_DB, "order_items"),
    (WALMART_DB, "order_items"),
    (GENERIC_DB, "order_items"),
]

_state: Dict[str, Any] = {"running": False}
_task: Optional[asyncio.Task] = None


def _uncategorized_names() -> List[Dict[str, Any]]:
    """Distinct item names in "Other" across all stores, biggest spend first."""
    agg: Dict[str, Dict[str, Any]] = {}
    for path, table in _DBS:
        if not Path(path).exists():
            continue
        conn = sqlite3.connect(path)
        try:
            for name, spend, n in conn.execute(
                f"SELECT item_name, SUM(total_price), COUNT(*) FROM {table} "
                "WHERE (category = 'Other' OR category IS NULL OR category = '') AND item_name IS NOT NULL "
                "GROUP BY item_name"
            ):
                a = agg.setdefault(name, {"name": name, "spend": 0.0, "lines": 0})
                a["spend"] += spend or 0.0
                a["lines"] += n
        finally:
            conn.close()
    return sorted(agg.values(), key=lambda a: -a["spend"])


def summary() -> Dict[str, Any]:
    names = _uncategorized_names()
    last = _last_run_file()
    return {
        "uncategorized_items": len(names),
        "uncategorized_spend": round(sum(n["spend"] for n in names), 2),
        "job": {k: v for k, v in _state.items() if not k.startswith("_")},
        "last_run": json.loads(last.read_text())["summary"] if last else None,
    }


def _last_run_file() -> Optional[Path]:
    if not RUNS_DIR.exists():
        return None
    runs = sorted(p for p in RUNS_DIR.glob("*.json") if not p.name.endswith(".undone.json"))
    return runs[-1] if runs else None


def _parse(content: str, n: int) -> Dict[int, str]:
    """{index: category} from the model's JSON, ignoring anything malformed."""
    text = content.strip()
    if text.startswith("```"):
        text = text.strip("`")
        text = text[text.find("{"):]
    try:
        data = json.loads(text[text.find("{"): text.rfind("}") + 1])
    except (ValueError, TypeError):
        return {}
    out: Dict[int, str] = {}
    valid = {c.lower(): c for c in CATEGORIES}
    for row in data.get("items", []) if isinstance(data, dict) else []:
        try:
            i = int(row.get("i"))
        except (TypeError, ValueError, AttributeError):
            continue
        cat = valid.get(str(row.get("c", "")).strip().lower())
        if cat and 0 <= i < n:
            out[i] = cat
    return out


async def _classify(names: List[str]) -> Dict[int, str]:
    if str(_REPO_ROOT) not in sys.path:
        sys.path.insert(0, str(_REPO_ROOT))
    from src.core.llm.factory import get_llm_provider

    prompt = (
        "Categorize each shopping item into exactly one category from this list: "
        + ", ".join(CATEGORIES) + ".\n" + _GUIDE + "\n"
        'Return JSON only: {"items": [{"i": <index>, "c": "<category>"}]}, one entry per item.\n\n'
        + "\n".join(f"{i}. {n[:160]}" for i, n in enumerate(names))
    )
    resp = await get_llm_provider().complete(
        [{"role": "user", "content": prompt}], response_format="json", temperature=0
    )
    return _parse(resp.content or "", len(names))


def _apply(name: str, category: str) -> int:
    """Set category for rows of this item that are still uncategorized."""
    changed = 0
    for path, table in _DBS:
        if not Path(path).exists():
            continue
        conn = sqlite3.connect(path)
        try:
            cur = conn.execute(
                f"UPDATE {table} SET category = ? WHERE item_name = ? "
                "AND (category = 'Other' OR category IS NULL OR category = '')",
                (category, name),
            )
            conn.commit()
            changed += cur.rowcount
        finally:
            conn.close()
    return changed


async def _run(limit: Optional[int]) -> None:
    names = _uncategorized_names()
    if limit:
        names = names[:limit]
    run_id = datetime.now().strftime("%Y%m%d_%H%M%S")
    RUNS_DIR.mkdir(parents=True, exist_ok=True)
    run_file = RUNS_DIR / f"{run_id}.json"
    changes: List[Dict[str, Any]] = []
    _state.update({
        "running": True, "run_id": run_id, "total": len(names), "done": 0,
        "categorized": 0, "left_as_other": 0, "errors": 0, "error": None,
        "started_at": datetime.now().isoformat(timespec="seconds"), "finished_at": None,
    })

    def save() -> None:
        by_cat: Dict[str, int] = {}
        for c in changes:
            by_cat[c["category"]] = by_cat.get(c["category"], 0) + 1
        run_file.write_text(json.dumps({
            "summary": {"run_id": run_id, "items": len(changes), "by_category": by_cat,
                        "finished_at": _state.get("finished_at")},
            "changes": changes,
        }, indent=1))

    try:
        for start in range(0, len(names), BATCH):
            batch = names[start:start + BATCH]
            try:
                result = await _classify([b["name"] for b in batch])
            except Exception as e:  # LLM down/paused (e.g. image generation has the GPU)
                log.warning("categorize batch failed: %s", e)
                _state["errors"] += 1
                _state["error"] = f"Couldn't reach the LLM: {e}"
                if _state["errors"] >= 3:
                    break
                await asyncio.sleep(5)
                result = {}
            for i, b in enumerate(batch):
                cat = result.get(i)
                if cat and cat != "Other":
                    rows = await asyncio.to_thread(_apply, b["name"], cat)
                    if rows:
                        changes.append({"name": b["name"], "category": cat, "rows": rows})
                        _state["categorized"] += 1
                else:
                    _state["left_as_other"] += 1
            _state["done"] = min(start + BATCH, len(names))
            save()
    finally:
        _state["running"] = False
        _state["finished_at"] = datetime.now().isoformat(timespec="seconds")
        save()


def start(limit: Optional[int] = None) -> Dict[str, Any]:
    global _task
    if _state.get("running"):
        return summary()
    _task = asyncio.create_task(_run(limit))
    _state["running"] = True
    return summary()


def undo_last() -> Dict[str, Any]:
    """Put the last run's items back in "Other" (only where they still have the category it set)."""
    if _state.get("running"):
        raise RuntimeError("Wait for the current run to finish before undoing.")
    last = _last_run_file()
    if not last:
        return {"reverted": 0}
    data = json.loads(last.read_text())
    reverted = 0
    for c in data.get("changes", []):
        for path, table in _DBS:
            if not Path(path).exists():
                continue
            conn = sqlite3.connect(path)
            try:
                cur = conn.execute(
                    f"UPDATE {table} SET category = 'Other' WHERE item_name = ? AND category = ?",
                    (c["name"], c["category"]),
                )
                conn.commit()
                reverted += cur.rowcount
            finally:
                conn.close()
    last.rename(last.with_name(last.stem + ".undone.json"))
    return {"reverted": reverted, "run_id": data["summary"]["run_id"]}
