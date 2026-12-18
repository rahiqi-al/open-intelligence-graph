"""Data for the Evaluation page: the saved retrieval and answer evaluation results."""
import json
from pathlib import Path

from open_intelligence import settings


def results_dir() -> Path:
    return settings.ROOT / settings.load_config()["evaluation"]["results_dir"]


def latest(kind: str) -> dict | None:
    """kind = 'retrieval' or 'answers'. The newest full result file (with per-question rows)."""
    files = sorted(results_dir().glob(f"{kind}_2*.json"))
    return json.loads(files[-1].read_text()) if files else None


def history(kind: str) -> list[dict]:
    """Summary of every saved run, oldest first (to see progress over time)."""
    runs = []
    for f in sorted(results_dir().glob(f"{kind}_2*.json")):
        data = json.loads(f.read_text())
        runs.append({"file": f.name, "created_at": data.get("meta", {}).get("created_at"),
                     "questions": data.get("meta", {}).get("questions"), "summary": data.get("summary", {})})
    return runs


def summary_rows(summary: dict, keys: list[str]) -> list[dict]:
    """{'vector': {...}, 'hybrid': {...}} -> rows for a table."""
    return [{"system": system, **{k: values.get(k) for k in keys}} for system, values in summary.items()]