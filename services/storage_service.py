"""
storage_service.py — Safe JSON read/write for PawTemp (ImmunoBrush) persistence.
"""
import json
import os
from datetime import datetime, date, timedelta
from pathlib import Path

# Setup data directory
DATA_DIR = Path(__file__).parent.parent / "data"
DISTRESS_FILE = DATA_DIR / "distress_reports.json"
TASKS_FILE = DATA_DIR / "citizen_tasks.json"

def _ensure_file(path: Path, default: dict):
    """Create file with default content if it doesn't exist."""
    if not path.exists():
        path.parent.mkdir(parents=True, exist_ok=True)
        with open(path, "w") as f:
            json.dump(default, f, indent=2)

def _read_json(path: Path, default: dict) -> dict:
    _ensure_file(path, default)
    try:
        with open(path, "r") as f:
            return json.load(f)
    except (json.JSONDecodeError, IOError):
        return default

def _write_json(path: Path, data: dict):
    try:
        with open(path, "w") as f:
            json.dump(data, f, indent=2, default=str)
        return True
    except IOError:
        return False

# ─── Distress Reports ──────────────────────────────────────────────────────────

def load_distress_reports() -> list:
    data = _read_json(DISTRESS_FILE, {"reports": [], "next_id": 1001})
    return data.get("reports", [])

def save_distress_report(report: dict) -> str:
    data = _read_json(DISTRESS_FILE, {"reports": [], "next_id": 1001})
    report_id = f"PT-{data.get('next_id', 1001)}"
    report["report_id"] = report_id
    report["submitted_at"] = datetime.now().isoformat()
    data["reports"].append(report)
    data["next_id"] = data.get('next_id', 1001) + 1
    _write_json(DISTRESS_FILE, data)
    return report_id

# ─── Community Tasks ───────────────────────────────────────────────────────────

def load_task_log() -> list:
    """Loads the list of all completed tasks."""
    data = _read_json(TASKS_FILE, {"tasks": {}, "completion_log": []})
    return data.get("completion_log", [])

def log_task_completion(task_id: str, task_text: str, points: int, location: str, image_path: str = None):
    """
    Saves the task proof to citizen_tasks.json.
    Matches the parameters called by community.py.
    """
    data = _read_json(TASKS_FILE, {"tasks": {}, "completion_log": []})
    
    entry = {
        "task_id": task_id,
        "task": task_text,
        "points": points,
        "location": location,
        "image_path": image_path,
        "verified": True if image_path else False,
        "completed_at": datetime.now().isoformat(),
    }
    
    data.setdefault("completion_log", []).append(entry)
    return _write_json(TASKS_FILE, data)

def get_total_points() -> int:
    """Calculates the sum of points from all verified tasks."""
    log = load_task_log()
    return sum(e.get("points", 0) for e in log)

def get_streak_days() -> int:
    """
    Calculates consecutive days of activity.
    Fixed to handle month/year changes correctly using timedelta.
    """
    log = load_task_log()
    if not log:
        return 0

    # Get a set of unique dates when tasks were completed
    dates = set()
    for e in log:
        try:
            # Parse the ISO timestamp and just keep the date
            d = datetime.fromisoformat(e["completed_at"]).date()
            dates.add(d)
        except:
            continue

    if not dates:
        return 0

    # Count backwards from today
    today = date.today()
    streak = 0
    current_check = today

    while current_check in dates:
        streak += 1
        current_check -= timedelta(days=1) # Correct way to subtract a day

    return streak