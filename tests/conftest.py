import os

import tempfile

# A real file, not :memory:, so concurrent connections behave like they do against Postgres.
os.environ["DATABASE_URL"] = os.environ.get("TEST_DATABASE_URL") or f"sqlite:///{tempfile.mkdtemp()}/test.db"
os.environ["SIM_ACCEPT_SECONDS"] = "0.2"
os.environ["SIM_PREPARE_SECONDS"] = "0.4"
os.environ["SIM_SECONDS_PER_MINUTE"] = "0.01"

import json
from pathlib import Path

import pytest

from app import auth, db as dbm
from app.seed import seed

DATA = Path(__file__).resolve().parent.parent / "data"
DISHES = json.loads((DATA / "dishes.json").read_text())
RESTS = {r["id"]: r for r in json.loads((DATA / "restaurants.json").read_text())}


@pytest.fixture(scope="session", autouse=True)
def _db():
    dbm.init_db()
    with dbm.SessionLocal() as db:
        seed(db)


@pytest.fixture
def db():
    with dbm.SessionLocal() as s:
        yield s


@pytest.fixture
def make_user(db):
    def make(diet="nonveg", allergens=(), city="Bengaluru", budget=500):
        u, token = auth.create_eval_user(db, {"diet": diet, "allergens": list(allergens), "city": city, "budget": budget})
        return u, token
    return make


def open_dishes(city, pred=lambda d: True, n=1):
    out = [d for d in DISHES if RESTS[d["restaurant_id"]]["city"] == city and RESTS[d["restaurant_id"]]["is_open"] and pred(d)]
    return out[:n] if n else out
