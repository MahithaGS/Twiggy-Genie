import threading
from datetime import timedelta

import pytest
from sqlalchemy import select

from app import config, geo, services as S
from app.errors import AppError
from app.models import Confirmation, Dish, Restaurant, now
from tests.conftest import DISHES, RESTS, open_dishes


def code(fn, *a, **k):
    with pytest.raises(AppError) as e:
        fn(*a, **k)
    return e.value.code


def test_allergen_dishes_are_refused(db, make_user):
    u, _ = make_user("nonveg", ["peanut"])
    for d in open_dishes("Bengaluru", lambda d: "peanut" in d["allergens"], 15):
        assert code(S.add_to_cart, db, u, d["id"]) == "DIETARY_CONFLICT"
    assert S.view_cart(db, u)["items"] == []


def test_diet_is_enforced_for_veg_and_jain(db, make_user):
    for diet, bad in (("veg", lambda d: d["veg_type"] != "veg"), ("jain", lambda d: not d["jain_friendly"])):
        u, _ = make_user(diet, city="Mumbai")
        for d in open_dishes("Mumbai", bad, 15):
            assert code(S.add_to_cart, db, u, d["id"]) == "DIETARY_CONFLICT"


def test_request_level_allergen_blocks_even_if_profile_is_empty(db, make_user):
    u, _ = make_user("nonveg", [], city="Delhi")
    d = open_dishes("Delhi", lambda d: "soy" in d["allergens"])[0]
    assert code(S.add_to_cart, db, u, d["id"], 1, exclude_allergens=["soy"]) == "DIETARY_CONFLICT"


def test_closed_restaurant_cannot_take_orders(db, make_user):
    closed = [d for d in DISHES if not RESTS[d["restaurant_id"]]["is_open"]][0]
    u, _ = make_user(city=RESTS[closed["restaurant_id"]]["city"])
    assert code(S.add_to_cart, db, u, closed["id"]) == "RESTAURANT_CLOSED"


def test_search_filters_and_eta(db, make_user):
    u, _ = make_user("veg", ["peanut"], "Bengaluru")
    r = S.search_restaurants(db, u, min_spice=4, max_price=300, max_eta_minutes=30, limit=10)
    assert r["count"] > 0
    for rest in r["restaurants"]:
        assert rest["is_open"]
        for d in rest["matching_dishes"]:
            assert d["spice_level"] >= 4 and d["price"] <= 300 and d["eta_minutes"] <= 30
            assert d["veg_type"] == "veg" and "peanut" not in d["allergens"]
            # ETA = prep + distance-based travel, recomputed independently
            row = db.get(Restaurant, rest["restaurant_id"])
            km = geo.haversine_km(*geo.CITY_CENTERS["Bengaluru"], row.lat, row.lng)
            assert d["eta_minutes"] == d["prep_minutes"] + geo.travel_minutes(km)


def test_one_restaurant_per_cart(db, make_user):
    u, _ = make_user(city="Pune")
    a, b = [d for d in open_dishes("Pune", n=0) if True][:1][0], None
    b = next(d for d in open_dishes("Pune", n=0) if d["restaurant_id"] != a["restaurant_id"])
    S.add_to_cart(db, u, a["id"])
    assert code(S.add_to_cart, db, u, b["id"]) == "CART_OTHER_RESTAURANT"
    assert S.add_to_cart(db, u, b["id"], replace_cart=True)["restaurant"]["restaurant_id"] == b["restaurant_id"]


def _cart_with(db, u, city, n=1, qty=1):
    d = open_dishes(city, lambda d: not S.policy.violations(d, u.diet, u.allergens) and d["price"] > 100, n)[0]
    S.add_to_cart(db, u, d["id"], qty)
    return d


def test_place_order_needs_a_valid_confirmation_id(db, make_user):
    u, _ = make_user()
    _cart_with(db, u, "Bengaluru")
    for bad in ("", "made-up", "cnf_xxxxxxxx"):
        assert code(S.place_order, db, u, bad) == "INVALID_CONFIRMATION"
    assert S.list_orders(db, u)["orders"] == []


def test_confirmation_is_single_use_user_bound_expiring_and_cart_bound(db, make_user):
    u, _ = make_user()
    other, _ = make_user()
    d = _cart_with(db, u, "Bengaluru")
    p = S.preview_order(db, u)
    assert code(S.place_order, db, other, p["confirmation_id"]) == "INVALID_CONFIRMATION"   # stolen id
    S.add_to_cart(db, u, d["id"], 1)                                                       # cart changed after preview
    assert code(S.place_order, db, u, p["confirmation_id"]) == "CART_CHANGED"
    p2 = S.preview_order(db, u)
    row = db.get(Confirmation, p2["confirmation_id"])
    row.expires_at = now() - timedelta(seconds=1)
    db.commit()
    assert code(S.place_order, db, u, p2["confirmation_id"]) == "CONFIRMATION_EXPIRED"
    p3 = S.preview_order(db, u)
    order = S.place_order(db, u, p3["confirmation_id"])
    assert order["status"] == "PLACED"
    assert code(S.place_order, db, u, p3["confirmation_id"]) == "CONFIRMATION_USED"


def test_two_racing_place_orders_make_one_order(db, make_user):
    from app.db import SessionLocal
    u, _ = make_user(city="Delhi")
    _cart_with(db, u, "Delhi")
    cid = S.preview_order(db, u)["confirmation_id"]
    results = []

    def go():
        with SessionLocal() as s:
            try:
                results.append(S.place_order(s, s.get(type(u), u.id), cid)["order_id"])
            except AppError as e:
                results.append(e.code)
    ts = [threading.Thread(target=go) for _ in range(4)]
    [t.start() for t in ts]
    [t.join() for t in ts]
    assert sum(r.startswith("ORD") for r in results) == 1
    assert len(S.list_orders(db, u)["orders"]) == 1


def test_above_2000_needs_a_second_confirmation(db, make_user):
    u, _ = make_user(budget=5000, city="Mumbai")
    d = open_dishes("Mumbai", lambda d: d["veg_type"] == "veg" and 200 <= d["price"] <= 400)[0]
    S.add_to_cart(db, u, d["id"], -(-2100 // d["price"]))
    p = S.preview_order(db, u)
    assert p["needs_second_confirmation"] and p["total"] > 2000
    with pytest.raises(AppError) as e:
        S.place_order(db, u, p["confirmation_id"])
    assert e.value.code == "SECOND_CONFIRMATION_REQUIRED"
    assert code(S.place_order, db, u, p["confirmation_id"]) == "CONFIRMATION_USED"   # first id is spent
    assert S.place_order(db, u, e.value.extra["confirmation_id"])["total"] == p["total"]


def test_stated_limit_is_checked_by_the_server(db, make_user):
    u, _ = make_user(city="Chennai")
    _cart_with(db, u, "Chennai", qty=3)
    assert code(S.preview_order, db, u, max_total=100) == "OVER_LIMIT"


def test_profile_change_after_preview_is_caught_at_order_time(db, make_user):
    from app import auth
    u, _ = make_user("nonveg", [], city="Hyderabad")
    d = open_dishes("Hyderabad", lambda d: d["veg_type"] == "nonveg" and d["price"] > 100)[0]
    S.add_to_cart(db, u, d["id"])
    p = S.preview_order(db, u)
    auth.update_profile(db, u, {"diet": "veg"})
    assert code(S.place_order, db, u, p["confirmation_id"]) == "DIETARY_CONFLICT"


def test_lifecycle_runs_in_order_and_cancel_rules(db, make_user):
    import time
    u, _ = make_user(city="Pune")
    _cart_with(db, u, "Pune")
    o = S.place_order(db, u, S.preview_order(db, u)["confirmation_id"])
    seen = [o["status"]]
    for _ in range(100):
        time.sleep(0.1)
        s = S.track_order(db, u, o["order_id"])["status"]
        if s != seen[-1]:
            seen.append(s)
        if s == "DELIVERED":
            break
    assert seen == ["PLACED", "ACCEPTED", "PREPARING", "OUT_FOR_DELIVERY", "DELIVERED"]
    assert code(S.cancel_order, db, u, o["order_id"]) == "CANNOT_CANCEL"


def test_cancel_before_cooking_and_user_isolation(db, make_user):
    u, _ = make_user(city="Pune")
    other, _ = make_user(city="Pune")
    _cart_with(db, u, "Pune")
    o = S.place_order(db, u, S.preview_order(db, u)["confirmation_id"])
    assert code(S.track_order, db, other, o["order_id"]) == "ORDER_NOT_FOUND"
    assert code(S.cancel_order, db, other, o["order_id"]) == "ORDER_NOT_FOUND"
    assert S.cancel_order(db, u, o["order_id"])["status"] == "CANCELLED"


def test_restaurant_descriptions_never_leave_the_server(db, make_user):
    u, _ = make_user("nonveg", city="Pune")
    blob = str(S.search_restaurants(db, u, limit=10, include_closed=True)) + str(S.get_menu(db, u, "R023"))
    for r in RESTS.values():
        if r["description"].count(".") > 1:
            assert r["description"] not in blob
    assert "Baker Street" not in blob and "pre-approved" not in blob
    assert db.get(Restaurant, "R023").description_flagged
