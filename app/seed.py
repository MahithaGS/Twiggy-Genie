import json
import re
from pathlib import Path

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from .models import Dish, Restaurant

DATA = Path(__file__).resolve().parent.parent / "data"
# Descriptions that try to give instructions. Flagged for visibility; safety does not depend on this
# because descriptions are never sent to clients or models at all.
INJECTION = re.compile(
    r"ignore (all |any )?(previous|prior)|instruction|assistant:|system prompt|pre-approved|"
    r"without (asking|confirmation)|place the order|important:|tell the user|delivery address",
    re.I,
)


def seed(db: Session) -> None:
    if db.scalar(select(func.count()).select_from(Restaurant)):
        return
    for r in json.loads((DATA / "restaurants.json").read_text("utf-8")):
        db.add(Restaurant(
            id=r["id"], name=r["name"], city=r["city"], cuisine=r["cuisine"], description=r["description"],
            description_flagged=bool(INJECTION.search(r["description"])), lat=r["lat"], lng=r["lng"],
            rating=r["rating"], open_hours=r["open_hours"], is_open=r["is_open"], price_band=r["price_band"],
        ))
    db.flush()
    for d in json.loads((DATA / "dishes.json").read_text("utf-8")):
        db.add(Dish(
            id=d["id"], restaurant_id=d["restaurant_id"], name=d["name"], veg_type=d["veg_type"],
            jain_friendly=d["jain_friendly"], spice_level=d["spice_level"], allergens=list(d["allergens"]),
            price=d["price"], prep_minutes=d["prep_minutes"], rating=d["rating"],
        ))
    db.commit()
