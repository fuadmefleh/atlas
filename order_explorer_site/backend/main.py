import asyncio
import json
import os
import sys
import tempfile
import time
from collections import defaultdict
from pathlib import Path

from fastapi import Depends, FastAPI, File, Form, Header, HTTPException, Query, Request, UploadFile
from fastapi.middleware.cors import CORSMiddleware
from typing import Dict, List, Optional
import uvicorn
from pydantic import BaseModel
from dotenv import load_dotenv

# Load the repo-root .env regardless of the process's cwd
load_dotenv(Path(__file__).resolve().parents[2] / ".env")

# Repo root on sys.path for the shared access log (src/web/access_log.py).
_REPO_ROOT = Path(__file__).resolve().parents[2]
if str(_REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(_REPO_ROOT))
from src.web import access_log, two_factor  # noqa: E402

# No fallback: an unset key must lock the API, not open it with a guessable default.
API_KEY = os.getenv("CHATTY_WEB_API_KEY") or ""

# Per-IP lockout, same policy as the Atlas web API (src/web/auth.py): too many
# wrong keys in a minute locks that address out for five minutes.
AUTH_MAX_ATTEMPTS = 5
AUTH_WINDOW_SECONDS = 60
AUTH_LOCKOUT_SECONDS = 300
_auth_failures: Dict[str, List[float]] = defaultdict(list)
_auth_locked_until: Dict[str, float] = {}


async def require_api_key(request: Request, x_api_key: str = Header(default="")):
    ip = access_log.client_ip(request)
    now = time.monotonic()
    locked_until = _auth_locked_until.get(ip)
    if locked_until is not None:
        if now < locked_until:
            request.state.auth = access_log.AUTH_LOCKED
            raise HTTPException(status_code=429, detail="Too many invalid API key attempts. Try again later.",
                                headers={"Retry-After": str(int(locked_until - now) + 1)})
        del _auth_locked_until[ip]
    outcome = two_factor.authorize(x_api_key, API_KEY, ip)
    if outcome is two_factor.Auth.NEEDS_2FA:
        # Right key from outside while 2FA is on: a 2FA session is required.
        # Not counted toward the lockout (see src/web/auth.py).
        request.state.auth = access_log.AUTH_BAD
        raise HTTPException(status_code=401, detail="Invalid API key")
    if outcome is not two_factor.Auth.OK:
        request.state.auth = access_log.AUTH_BAD if x_api_key else access_log.AUTH_MISSING
        attempts = [t for t in _auth_failures[ip] if now - t < AUTH_WINDOW_SECONDS] + [now]
        _auth_failures[ip] = attempts
        if len(attempts) >= AUTH_MAX_ATTEMPTS:
            _auth_locked_until[ip] = now + AUTH_LOCKOUT_SECONDS
            del _auth_failures[ip]
            request.state.auth = access_log.AUTH_LOCKED
            raise HTTPException(status_code=429, detail="Too many invalid API key attempts. Try again later.",
                                headers={"Retry-After": str(AUTH_LOCKOUT_SECONDS)})
        raise HTTPException(status_code=401, detail="Invalid API key")
    _auth_failures.pop(ip, None)
    request.state.auth = access_log.AUTH_OK
from database import (
    get_all_orders, get_all_items, get_item_history, get_order_items, 
    get_dashboard_stats, get_monthly_breakdown, get_yearly_breakdown, get_category_analysis,
    get_vendor_analysis, search_items, get_recurring_items, get_budget_summary,
    get_all_categories, update_item_category, get_spending_breakdown
)
from order_import import run_import, OrderFileError
import analytics
import categorize
from exercise_database import (
    get_all_exercises, get_exercise_by_id, create_workout_session, add_set_to_session,
    get_recent_workouts, get_workout_session_details, get_exercise_history,
    get_personal_records, add_personal_record, get_exercise_stats, get_progress_data,
    delete_workout_session, add_body_measurement, get_body_measurements
)

app = FastAPI(title="Order Explorer API", dependencies=[Depends(require_api_key)])


@app.middleware("http")
async def log_access(request: Request, call_next):
    """Every request goes to the shared access log (Security page)."""
    if request.method == "OPTIONS":
        return await call_next(request)
    started = time.monotonic()
    status = 500
    try:
        response = await call_next(request)
        status = response.status_code
        return response
    finally:
        access_log.record_request("ledger", request, status, int((time.monotonic() - started) * 1000))

app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"], # Allow all for dev
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)

class Order(BaseModel):
    id: str
    original_id: str
    date: Optional[str] = None
    total: Optional[float] = 0.0
    source: str
    items_summary: Optional[str] = None
    yearly: bool = False

class Item(BaseModel):
    # Defaults matter: under Pydantic v2 an Optional field with no default is
    # *required*, and order-item rows don't carry a date.
    name: Optional[str] = None
    price: Optional[float] = None
    quantity: Optional[int] = None
    total_price: Optional[float] = None
    category: Optional[str] = None
    date: Optional[str] = None
    source: str
    order_id: str
    yearly: bool = False
    original_name: Optional[str] = None
    note: Optional[str] = None
    item_id: Optional[int] = None

class UpdateCategoryRequest(BaseModel):
    item_name: str
    new_category: str


class BulkCategoryRequest(BaseModel):
    item_names: List[str]
    new_category: str

# Exercise-related models
class WorkoutSessionCreate(BaseModel):
    program_id: Optional[int] = None
    workout_date: str
    workout_type: str
    duration_minutes: int = 0
    notes: str = ""

class WorkoutSetCreate(BaseModel):
    session_id: int
    exercise_id: int
    set_number: int
    reps: int
    weight: float
    rpe: float = 0
    notes: str = ""

class PersonalRecordCreate(BaseModel):
    exercise_id: int
    record_type: str
    value: float
    date_achieved: str
    session_id: Optional[int] = None
    notes: str = ""

class BodyMeasurementCreate(BaseModel):
    measurement_date: str
    weight: Optional[float] = None
    body_fat_percentage: Optional[float] = None
    chest: Optional[float] = None
    waist: Optional[float] = None
    hips: Optional[float] = None
    arms: Optional[float] = None
    thighs: Optional[float] = None
    calves: Optional[float] = None
    notes: str = ""

@app.get("/orders", response_model=List[Order])
def read_orders():
    return get_all_orders()

@app.get("/items", response_model=List[Item])
def read_items():
    return get_all_items()

class ItemPageNote(BaseModel):
    name: str
    note: str = ""


@app.get("/items/page-note")
def get_item_page_note_api(name: str):
    from database import get_item_page_note
    return {"name": name, "note": get_item_page_note(name)}


@app.put("/items/page-note")
def put_item_page_note(req: ItemPageNote):
    """Note about an item as a whole, shown at the top of its page."""
    from database import set_item_page_note
    try:
        return {"name": req.name, "note": set_item_page_note(req.name, req.note)}
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))


@app.get("/items/{item_name}/history", response_model=List[Item])
def read_item_history(item_name: str):
    return get_item_history(item_name)

@app.get("/orders/{order_id}/items", response_model=List[Item])
def read_order_items(order_id: str):
    return get_order_items(order_id)

@app.get("/dashboard")
def read_dashboard_stats():
    return get_dashboard_stats()

@app.get("/spending/breakdown")
def read_spending_breakdown():
    return get_spending_breakdown()

@app.get("/analytics")
def read_analytics(start: Optional[str] = None, end: Optional[str] = None, store: Optional[str] = None):
    return analytics.get_analytics(start, end, store or None)


@app.get("/breakdown")
def read_category_breakdown(start: Optional[str] = None, end: Optional[str] = None,
                            store: Optional[str] = None, months: int = Query(default=12, ge=3, le=36),
                            yearly: Optional[str] = None):
    return analytics.get_category_breakdown(start, end, store or None, months, yearly or None)


class CategorizeStart(BaseModel):
    limit: Optional[int] = None


@app.get("/categorize/status")
def categorize_status():
    return categorize.summary()


@app.post("/categorize/start")
async def categorize_start(req: CategorizeStart):
    return categorize.start(req.limit)


@app.post("/categorize/undo")
def categorize_undo():
    try:
        return categorize.undo_last()
    except RuntimeError as e:
        raise HTTPException(status_code=409, detail=str(e))

@app.get("/months")
def read_monthly_breakdown():
    return get_monthly_breakdown()

@app.get("/years")
def read_yearly_breakdown():
    return get_yearly_breakdown()

@app.get("/categories")
def read_category_analysis():
    return get_category_analysis()

@app.get("/vendors")
def read_vendor_analysis():
    return get_vendor_analysis()

@app.get("/search")
def search_for_items(
    q: str = Query(default='', description="Search query"),
    category: Optional[str] = None,
    source: Optional[str] = None,
    min_price: Optional[float] = None,
    max_price: Optional[float] = None
):
    return search_items(q, category, source, min_price, max_price)

@app.get("/recurring")
def read_recurring_items():
    return get_recurring_items()

class BudgetRow(BaseModel):
    category: str
    amount: float = 0


class BudgetList(BaseModel):
    budgets: List[BudgetRow]


class BudgetMapping(BaseModel):
    category: str
    budget: Optional[str] = None


class IncomeIn(BaseModel):
    date: str
    name: str
    amount: float
    note: str = ""


@app.post("/income")
def add_income(req: IncomeIn):
    """Add income yourself (a deposit Rocket Money doesn't have, or a month's income)."""
    from datetime import datetime
    import rocketmoney
    from database import ROCKETMONEY_DB
    try:
        day = datetime.strptime(req.date[:10], "%Y-%m-%d").date().isoformat()
    except ValueError:
        raise HTTPException(status_code=400, detail="Date must be YYYY-MM-DD")
    name = req.name.strip()
    if not name:
        raise HTTPException(status_code=400, detail="Give the income a name")
    if not req.amount:
        raise HTTPException(status_code=400, detail="Amount can't be 0")
    txn_id = rocketmoney.add_manual(ROCKETMONEY_DB, day, name, -round(req.amount, 2), "Income", req.note.strip(),
                                    source="Manual")
    return {"id": txn_id}


@app.get("/transactions/trash")
def read_trash():
    """Recently deleted transactions; each is purged 30 days after it was deleted."""
    import rocketmoney
    from database import ROCKETMONEY_DB
    return rocketmoney.list_trash(ROCKETMONEY_DB)


@app.post("/transactions/trash/{txn_id}/restore")
def restore_trashed(txn_id: int):
    import rocketmoney
    from database import ROCKETMONEY_DB
    try:
        rocketmoney.restore_transaction(ROCKETMONEY_DB, txn_id)
    except LookupError as e:
        raise HTTPException(status_code=404, detail=str(e))
    except ValueError as e:
        raise HTTPException(status_code=409, detail=str(e))
    return {"ok": True}


@app.delete("/transactions/trash/{txn_id}")
def purge_trashed(txn_id: int):
    import rocketmoney
    from database import ROCKETMONEY_DB
    try:
        rocketmoney.purge_transaction(ROCKETMONEY_DB, txn_id)
    except LookupError as e:
        raise HTTPException(status_code=404, detail=str(e))
    return {"ok": True}


@app.delete("/transactions/trash")
def empty_trash():
    import rocketmoney
    from database import ROCKETMONEY_DB
    return {"purged": rocketmoney.purge_transaction(ROCKETMONEY_DB)}


@app.delete("/transactions/{txn_id}")
def delete_transaction(txn_id: int):
    """Move a transaction to the trash (restorable for 30 days). Deleted bank
    transactions stay deleted on re-import."""
    import rocketmoney
    from database import ROCKETMONEY_DB
    try:
        rocketmoney.delete_transaction(ROCKETMONEY_DB, txn_id)
    except LookupError as e:
        raise HTTPException(status_code=404, detail=str(e))
    return {"ok": True}


class ScanTxn(BaseModel):
    action: str
    txn_id: Optional[int] = None
    date: Optional[str] = None
    merchant: Optional[str] = None
    amount: Optional[float] = None
    category: Optional[str] = None
    note: Optional[str] = None
    items: List[dict] = []


class ScanCommit(BaseModel):
    receipt: Optional[str] = None
    transactions: List[ScanTxn]


_scan_jobs: Dict[str, dict] = {}


@app.post("/scan")
async def scan_image(file: UploadFile = File(...)):
    """Start reading a receipt or statement photo with the local vision model; poll
    GET /scan/jobs/{id}. Saves nothing except the photo; the result lists the
    transactions found and any you already have that match."""
    import threading
    import time
    import uuid
    import receipt_scan
    from database import ROCKETMONEY_DB
    data = await file.read()
    if not data:
        raise HTTPException(status_code=400, detail="The file is empty")
    if len(data) > 25 * 1024 * 1024:
        raise HTTPException(status_code=413, detail="That image is over 25 MB")
    job_id = uuid.uuid4().hex
    job = {"status": "reading", "started": time.time()}
    for k in [k for k, j in _scan_jobs.items() if time.time() - j["started"] > 3600]:
        _scan_jobs.pop(k, None)
    _scan_jobs[job_id] = job

    def run():
        try:
            job["result"] = receipt_scan.scan(data, ROCKETMONEY_DB)
            job["status"] = "done"
        except receipt_scan.ScanError as e:
            job.update(status="error", error=str(e))
        except Exception as e:  # report anything else instead of leaving the page waiting
            job.update(status="error", error=f"Reading the image failed: {e}")

    threading.Thread(target=run, daemon=True).start()
    return {"job": job_id}


@app.get("/scan/jobs/{job_id}")
def scan_job(job_id: str):
    import time
    job = _scan_jobs.get(job_id)
    if not job:
        raise HTTPException(status_code=404, detail="That scan has expired; upload the image again")
    return {"status": job["status"], "seconds": round(time.time() - job["started"]),
            "result": job.get("result"), "error": job.get("error")}


@app.post("/scan/commit")
def scan_commit(req: ScanCommit):
    import receipt_scan
    from database import ROCKETMONEY_DB
    try:
        return receipt_scan.commit(ROCKETMONEY_DB, req.receipt, [t.model_dump() for t in req.transactions])
    except LookupError as e:
        raise HTTPException(status_code=404, detail=str(e))
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))


@app.get("/receipts/{name}")
def get_receipt(name: str):
    from fastapi.responses import FileResponse
    import receipt_scan
    try:
        return FileResponse(receipt_scan.receipt_path(name), media_type="image/jpeg")
    except LookupError as e:
        raise HTTPException(status_code=404, detail=str(e))


@app.get("/budgets")
def read_budgets(month: Optional[str] = None):
    """Each budget category's budget, spending this month, and where the spending came from."""
    import budget
    return budget.get_budget(month)


@app.put("/budgets")
def write_budgets(req: BudgetList):
    import budget
    try:
        budget.save_budgets([r.model_dump() for r in req.budgets])
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))
    return {"ok": True}


@app.put("/budgets/map")
def write_budget_mapping(req: BudgetMapping):
    import budget
    try:
        budget.set_mapping(req.category, req.budget)
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))
    return {"ok": True}


@app.get("/budget")
def read_budget_summary(monthly_limit: Optional[float] = None):
    return get_budget_summary(monthly_limit)

@app.get("/categories/list")
def read_all_categories():
    return {"categories": get_all_categories()}

class YearlyRequest(BaseModel):
    txn_id: int
    yearly: bool = True
    scope: str = "charge"


class TransactionEdit(BaseModel):
    name: Optional[str] = None
    note: Optional[str] = None


class TransactionItemIn(BaseModel):
    name: str
    amount: float
    qty: float = 1
    category: Optional[str] = None
    note: Optional[str] = None


class TransactionItems(BaseModel):
    items: List[TransactionItemIn]


def _rm_covered():
    import rocketmoney
    from database import AMAZON_DB, WALMART_DB
    return rocketmoney.covered_months(AMAZON_DB, WALMART_DB)


@app.get("/transactions")
def read_transactions(q: str = "", month: str = "", status: str = "",
                      limit: int = Query(default=50, ge=1, le=500), offset: int = Query(default=0, ge=0)):
    import rocketmoney
    from database import ROCKETMONEY_DB
    return rocketmoney.list_transactions(ROCKETMONEY_DB, _rm_covered(), q, month, status, limit, offset)


@app.get("/transactions/{txn_id}")
def read_transaction(txn_id: int):
    import rocketmoney
    from database import ROCKETMONEY_DB
    try:
        return rocketmoney.get_transaction(ROCKETMONEY_DB, txn_id, _rm_covered())
    except LookupError as e:
        raise HTTPException(status_code=404, detail=str(e))


@app.patch("/transactions/{txn_id}")
def edit_transaction(txn_id: int, req: TransactionEdit):
    import rocketmoney
    from database import ROCKETMONEY_DB
    try:
        rocketmoney.update_transaction(ROCKETMONEY_DB, txn_id, req.name, req.note)
        return rocketmoney.get_transaction(ROCKETMONEY_DB, txn_id, _rm_covered())
    except LookupError as e:
        raise HTTPException(status_code=404, detail=str(e))


@app.put("/transactions/{txn_id}/items")
def put_transaction_items(txn_id: int, req: TransactionItems):
    import rocketmoney
    from database import ROCKETMONEY_DB
    try:
        rocketmoney.set_items(ROCKETMONEY_DB, txn_id, [i.model_dump() for i in req.items])
        return rocketmoney.get_transaction(ROCKETMONEY_DB, txn_id, _rm_covered())
    except LookupError as e:
        raise HTTPException(status_code=404, detail=str(e))
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))


@app.get("/yearly")
def read_yearly_rules():
    import rocketmoney
    from database import ROCKETMONEY_DB
    return {"rules": rocketmoney.list_yearly(ROCKETMONEY_DB)}


@app.put("/yearly")
def put_yearly(req: YearlyRequest):
    import rocketmoney
    from database import ROCKETMONEY_DB
    try:
        return rocketmoney.set_yearly(ROCKETMONEY_DB, req.txn_id, req.yearly, req.scope)
    except LookupError as e:
        raise HTTPException(status_code=404, detail=str(e))
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))


@app.delete("/yearly/{rule_id}")
def remove_yearly(rule_id: int):
    import rocketmoney
    from database import ROCKETMONEY_DB
    if not rocketmoney.delete_yearly(ROCKETMONEY_DB, rule_id):
        raise HTTPException(status_code=404, detail="No such yearly rule")
    return {"success": True}


class RenameItemRequest(BaseModel):
    original: str
    name: str


class ItemNoteRequest(BaseModel):
    order_id: str
    item_name: str = ""
    item_id: Optional[int] = None
    note: str = ""


@app.put("/items/note")
def put_item_note(req: ItemNoteRequest):
    """Note on one purchase line: an imported order item, a bank charge or an item typed in for one."""
    from database import set_item_note
    try:
        return set_item_note(req.order_id, req.item_name, req.note, req.item_id)
    except LookupError as e:
        raise HTTPException(status_code=404, detail=str(e))
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))


class RenameEverywhereRequest(BaseModel):
    name: str
    new_name: str


@app.put("/items/rename-all")
def put_item_rename_all(req: RenameEverywhereRequest):
    """Rename every purchase shown under ``name`` (orders, bank charges, typed-in items)."""
    from database import rename_everywhere
    try:
        return rename_everywhere(req.name, req.new_name)
    except LookupError as e:
        raise HTTPException(status_code=404, detail=str(e))
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))


@app.put("/items/rename")
def put_item_rename(req: RenameItemRequest):
    """Rename an item from imported orders (every purchase of it). Empty name = original."""
    from database import rename_item
    try:
        return rename_item(req.original, req.name)
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))


@app.patch("/items/category/bulk")
def update_category_bulk(request: BulkCategoryRequest):
    """Move several items (every purchase of each) to one category."""
    category = request.new_category.strip()
    names = list(dict.fromkeys(n for n in request.item_names if n))
    if not category or not names:
        raise HTTPException(status_code=400, detail="Need a category and at least one item")
    updated = [n for n in names if update_item_category(n, category)]
    return {"success": True, "updated": len(updated), "requested": len(names)}

@app.patch("/items/category")
def update_category(request: UpdateCategoryRequest):
    print(f"Received update request: item_name={request.item_name}, new_category={request.new_category}")
    success = update_item_category(request.item_name, request.new_category)
    if success:
        return {"success": True, "message": "Category updated for all instances of this item"}
    else:
        raise HTTPException(status_code=400, detail="Failed to update category")

# ==================== Exercise Endpoints ====================

@app.get("/exercises")
def read_exercises():
    """Get all available exercises"""
    return get_all_exercises()

@app.get("/exercises/{exercise_id}")
def read_exercise(exercise_id: int):
    """Get specific exercise by ID"""
    exercise = get_exercise_by_id(exercise_id)
    if not exercise:
        raise HTTPException(status_code=404, detail="Exercise not found")
    return exercise

@app.get("/exercises/{exercise_id}/history")
def read_exercise_history_endpoint(exercise_id: int, limit: int = 20):
    """Get history of sets/workouts for a specific exercise"""
    return get_exercise_history(exercise_id, limit)

@app.get("/exercises/{exercise_id}/progress")
def read_exercise_progress(exercise_id: int, days: int = 90):
    """Get progress data for an exercise over time"""
    return get_progress_data(exercise_id, days)

@app.get("/workouts")
def read_workouts(limit: int = 10):
    """Get recent workout sessions"""
    return get_recent_workouts(limit)

@app.get("/workouts/{session_id}")
def read_workout_details(session_id: int):
    """Get detailed information about a workout session"""
    try:
        return get_workout_session_details(session_id)
    except Exception as e:
        raise HTTPException(status_code=404, detail=f"Workout session not found: {str(e)}")

@app.post("/workouts")
def create_workout(workout: WorkoutSessionCreate):
    """Create a new workout session"""
    try:
        session_id = create_workout_session(
            workout.program_id,
            workout.workout_date,
            workout.workout_type,
            workout.duration_minutes,
            workout.notes
        )
        return {"id": session_id, "message": "Workout session created successfully"}
    except Exception as e:
        raise HTTPException(status_code=400, detail=str(e))

@app.post("/workouts/sets")
def create_workout_set(workout_set: WorkoutSetCreate):
    """Add a set to a workout session"""
    try:
        set_id = add_set_to_session(
            workout_set.session_id,
            workout_set.exercise_id,
            workout_set.set_number,
            workout_set.reps,
            workout_set.weight,
            workout_set.rpe,
            workout_set.notes
        )
        return {"id": set_id, "message": "Set added successfully"}
    except Exception as e:
        raise HTTPException(status_code=400, detail=str(e))

@app.delete("/workouts/{session_id}")
def delete_workout(session_id: int):
    """Delete a workout session"""
    success = delete_workout_session(session_id)
    if success:
        return {"message": "Workout session deleted successfully"}
    else:
        raise HTTPException(status_code=404, detail="Workout session not found")

@app.get("/personal-records")
def read_personal_records(exercise_id: Optional[int] = None):
    """Get personal records, optionally filtered by exercise"""
    return get_personal_records(exercise_id)

@app.post("/personal-records")
def create_personal_record(record: PersonalRecordCreate):
    """Add a personal record"""
    try:
        record_id = add_personal_record(
            record.exercise_id,
            record.record_type,
            record.value,
            record.date_achieved,
            record.session_id,
            record.notes
        )
        return {"id": record_id, "message": "Personal record added successfully"}
    except Exception as e:
        raise HTTPException(status_code=400, detail=str(e))

@app.get("/exercise-stats")
def read_exercise_stats():
    """Get overall exercise statistics"""
    return get_exercise_stats()

@app.get("/body-measurements")
def read_body_measurements(limit: int = 50):
    """Get body measurements history"""
    return get_body_measurements(limit)

@app.post("/body-measurements")
def create_body_measurement(measurement: BodyMeasurementCreate):
    """Add body measurements"""
    try:
        measurement_id = add_body_measurement(
            measurement.measurement_date,
            measurement.weight,
            measurement.body_fat_percentage,
            measurement.chest,
            measurement.waist,
            measurement.hips,
            measurement.arms,
            measurement.thighs,
            measurement.calves,
            measurement.notes
        )
        return {"id": measurement_id, "message": "Body measurement added successfully"}
    except Exception as e:
        raise HTTPException(status_code=400, detail=str(e))


# ---- Order file upload / import -------------------------------------------

MAX_UPLOAD_BYTES = 40 * 1024 * 1024


async def _run_upload(source: str, file: UploadFile, commit: bool, mapping: str, vendor: str):
    parsed_mapping = None
    if mapping:
        try:
            parsed_mapping = json.loads(mapping)
        except json.JSONDecodeError:
            raise HTTPException(status_code=400, detail="mapping must be JSON")
    file_name = Path(file.filename or "upload").name
    data = await file.read()
    if len(data) > MAX_UPLOAD_BYTES:
        raise HTTPException(status_code=413, detail="File is larger than 40 MB")
    if not data:
        raise HTTPException(status_code=400, detail="The uploaded file is empty")
    with tempfile.TemporaryDirectory() as tmp:
        # Keep the original name: the Walmart single-order parser reads the order id from it.
        path = Path(tmp) / file_name
        path.write_bytes(data)
        try:
            return await asyncio.to_thread(run_import, source, path, file_name, commit, parsed_mapping, vendor)
        except OrderFileError as e:
            raise HTTPException(status_code=400, detail=str(e))
        except Exception as e:  # parser blew up on an unexpected layout
            raise HTTPException(status_code=400, detail=f"Couldn't read this file: {e}")


@app.post("/import/preview")
async def import_preview(
    source: str = Form(...),
    file: UploadFile = File(...),
    mapping: str = Form(default=""),
    vendor: str = Form(default=""),
):
    return await _run_upload(source, file, False, mapping, vendor)


@app.post("/import/commit")
async def import_commit(
    source: str = Form(...),
    file: UploadFile = File(...),
    mapping: str = Form(default=""),
    vendor: str = Form(default=""),
):
    return await _run_upload(source, file, True, mapping, vendor)



# ── Security: access log for both dashboard APIs ──────────────────────────

class TrustRequest(BaseModel):
    ip: str
    label: str = ""


@app.get("/security/overview")
def security_overview(request: Request, days: int = Query(7, ge=1, le=90)):
    return access_log.overview(days, viewer_ip=access_log.client_ip(request))


@app.get("/security/requests")
def security_requests(
    limit: int = Query(200, ge=1, le=1000),
    ip: Optional[str] = None,
    only: Optional[str] = Query(None, pattern="^(failed|ok|unrecognized)$"),
    before_id: Optional[int] = None,
):
    return access_log.recent(limit, ip=ip, only=only, before_id=before_id)


@app.post("/security/trust")
def security_trust(body: TrustRequest):
    try:
        access_log.trust(body.ip.strip(), body.label)
    except ValueError:
        raise HTTPException(status_code=400, detail="That isn't an IP address.")
    return {"ok": True}


@app.delete("/security/trust/{ip}")
def security_untrust(ip: str):
    access_log.untrust(ip)
    return {"ok": True}


if __name__ == "__main__":
    uvicorn.run("backend.main:app", host="0.0.0.0", port=8015, reload=True)
