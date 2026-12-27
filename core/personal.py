"""Optional private overrides, read from data/personal.json (never committed: data/ is git-ignored).

The program ships with neutral defaults. Anything about one particular person (subjects, reminder texts,
motto, home city) lives in that file instead of in the code. Every key is optional:

    {
      "motto": ["text", "author"],
      "subjects": {"chem": {"title": "Deep work · Chemistry", "note": "", "label": "Chemistry", "learn": false}},
      "study_plan": {"mon": ["chem", "math"], ...},
      "routine_text": {"plan_pm": ["Plan tomorrow", "note"]},
      "location": {"name": "Istanbul", "lat": 41.0082, "lng": 28.9784, "tz": 3.0,
                   "diyanet_id": 9541, "diyanet_slug": "istanbul"}
    }
"""

from __future__ import annotations

import json
import logging
from pathlib import Path
from typing import Any, Dict, Optional

logger = logging.getLogger("mini_display.personal")

FILE_NAME = "personal.json"
DATA_DIR = Path(__file__).resolve().parent.parent / "data"


def load_personal(data_dir: Optional[Path] = None) -> Dict[str, Any]:
    path = (Path(data_dir) if data_dir is not None else DATA_DIR) / FILE_NAME
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return {}
    except (OSError, ValueError) as exc:
        logger.warning("Ignoring unreadable %s: %s", path.name, exc)
        return {}
    return raw if isinstance(raw, dict) else {}


PERSONAL: Dict[str, Any] = load_personal()


def section(name: str) -> Dict[str, Any]:
    v = PERSONAL.get(name)
    return v if isinstance(v, dict) else {}
