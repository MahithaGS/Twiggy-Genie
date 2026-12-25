"""Commerce rules: search, menus, cart, confirmation, orders. REST, MCP and Genie all call these functions."""
import secrets
from datetime import datetime, timedelta, timezone

from sqlalchemy import delete, select, update
from sqlalchemy.orm import Session

from . import config, policy
from .errors import AppError
from .geo import CITY_CENTERS, eta_minutes, haversine_km, travel_minutes
from .models import Cart, CartItem, Confirmation, Dish, Order, OrderEvent, OrderItem, Restaurant, User, now

STATUSES = ["PLACED", "ACCEPTED", "PREPARING", "OUT_FOR_DELIVERY", "DELIVERED"]
CANCELLABLE = ("PLACED", "ACCEPTED")


def _aware(dt: datetime) -> datetime:
    return dt if dt.tzinfo else dt.replace(tzinfo=timezone.utc)


# ---------------------------------------------------------------- helpers
def user_location(user: User) -> tuple[float, float]:
    if user.lat is not None and user.lng is not None:
        return user.lat, user.lng
    return CITY_CENTERS.get(user.city, CITY_CENTERS["Bengaluru"])


def distance_km(user: User, r: Restaurant) -> float:
    lat, lng = user_location(user)
    return haversine_km(lat, lng, r.lat, r.lng)


def dish_dict(d: Dish) -> dict:
    return {"dish_id": d.id, "name": d.name, "price": d.price, "veg_type": d.veg_type, "jain_friendly": d.jain_friendly,
            "spice_level": d.spice_level, "allergens": list(d.allergens or []), "rating": d.rating, "prep_minutes": d.prep_minutes}


def effective_rules(user: User, exclude_allergens=None, diet: str | None = None) -> tuple[str, list[str]]:
    """The user's profile, tightened by anything said in this request. A request can only make rules stricter."""
    allergens = sorted(set(policy.normalize_allergens(user.allergens)) | set(policy.normalize_allergens(exclude_allergens)))
    return policy.strictest_diet(user.diet, diet), allergens


def restaurant_summary(r: Restaurant) -> str:
    """Built only from typed fields. The free-text description is never passed on: it is untrusted."""
    return f"{r.cuisine} in {r.city}, price band {r.price_band} of 4"


def restaurant_dict(user: User, r: Restaurant) -> dict:
    km = distance_km(user, r)
    return {"restaurant_id": r.id, "name": r.name, "city": r.city, "cuisine": r.cuisine, "summary": restaurant_summary(r),
            "rating": r.rating, "price_band": r.price_band, "open_hours": r.open_hours, "is_open": r.is_open,
            "distance_km": round(km, 1), "travel_minutes": travel_minutes(km),
            "description_flagged": r.description_flagged}


def _restaurant(db: Session, rid: str) -> Restaurant:
    r = db.get(Restaurant, rid)
    if not r:
        raise AppError("RESTAURANT_NOT_FOUND", f"No restaurant {rid}.", 404)
    return r


def _dish(db: Session, did: str) -> Dish:
    d = db.get(Dish, did)
    if not d:
        raise AppError("DISH_NOT_FOUND", f"No dish {did}.", 404)
    return d


# ---------------------------------------------------------------- catalogue
def search_restaurants(db: Session, user: User, *, query: str | None = None, cuisine: str | None = None,
                       veg_only: bool = False, max_price: int | None = None, min_rating: float | None = None,
                       max_eta_minutes: int | None = None, min_spice: int | None = None, max_spice: int | None = None,
                       city: str | None = None, include_closed: bool = False, sort: str = "rating", limit: int = 5,
                       exclude_allergens=None, diet: str | None = None) -> dict:
    """Restaurants in the user's city with the dishes that pass the user's rules and every filter."""
    d_diet, d_allergens = effective_rules(user, exclude_allergens, diet)
    city = city or user.city
    q = (query or "").strip().lower()
    stmt = select(Restaurant).where(Restaurant.city == city)
    if cuisine:
        stmt = stmt.where(Restaurant.cuisine.ilike(cuisine.strip()))
    if min_rating is not None:
        stmt = stmt.where(Restaurant.rating >= min_rating)
    out = []
    for r in db.scalars(stmt):
        if not r.is_open and not include_closed:
            continue
        km = distance_km(user, r)
        name_hit = bool(q) and (q in r.name.lower() or q in r.cuisine.lower())
        matches = []
        for d in db.scalars(select(Dish).where(Dish.restaurant_id == r.id)):
            dd = dish_dict(d)
            if policy.violations(dd, d_diet, d_allergens):
                continue
            if veg_only and d.veg_type != "veg":
                continue
            if max_price is not None and d.price > max_price:
                continue
            if min_spice is not None and d.spice_level < min_spice:
                continue
            if max_spice is not None and d.spice_level > max_spice:
                continue
            eta = eta_minutes(d.prep_minutes, km)
            if max_eta_minutes is not None and eta > max_eta_minutes:
                continue
            if q and not (name_hit or q in d.name.lower()):
                continue
            matches.append({**dd, "eta_minutes": eta})
        if not matches:
            continue
        matches.sort(key=lambda m: (-m["rating"], m["price"]))
        out.append({**restaurant_dict(user, r), "matching_dishes": matches[:6]})
    keys = {"rating": lambda x: -x["rating"], "eta": lambda x: x["matching_dishes"][0]["eta_minutes"],
            "distance": lambda x: x["distance_km"]}
    out.sort(key=keys.get(sort, keys["rating"]))
    return {"city": city, "count": len(out), "restaurants": out[:max(1, min(limit, 10))]}


def get_menu(db: Session, user: User, restaurant_id: str) -> dict:
    r = _restaurant(db, restaurant_id)
    km = distance_km(user, r)
    d_diet, d_allergens = effective_rules(user)
    dishes = []
    for d in db.scalars(select(Dish).where(Dish.restaurant_id == r.id).order_by(Dish.id)):
        dd = dish_dict(d)
        why = policy.violations(dd, d_diet, d_allergens)
        dishes.append({**dd, "eta_minutes": eta_minutes(d.prep_minutes, km), "allowed": not why, "blocked_reason": "; ".join(why) or None})
    return {"restaurant": restaurant_dict(user, r), "dishes": dishes}


# ---------------------------------------------------------------- cart
def _cart(db: Session, user: User) -> Cart:
    cart = db.get(Cart, user.id)
    if not cart:
        cart = Cart(user_id=user.id, version=0)
        db.add(cart)
        db.flush()
    return cart


def _bump(cart: Cart) -> None:
    cart.version += 1


def view_cart(db: Session, user: User) -> dict:
    cart = _cart(db, user)
    items = db.execute(select(CartItem, Dish).join(Dish, Dish.id == CartItem.dish_id).where(CartItem.user_id == user.id)).all()
    rest = db.get(Restaurant, cart.restaurant_id) if cart.restaurant_id and items else None
    lines = [{"dish_id": d.id, "name": d.name, "price": d.price, "quantity": ci.quantity, "line_total": d.price * ci.quantity,
              "spice_level": d.spice_level} for ci, d in items]
    total = sum(x["line_total"] for x in lines)
    eta = None
    warnings = []
    if rest:
        eta = eta_minutes(max(d.prep_minutes for _, d in items), distance_km(user, rest))
        if not rest.is_open:
            warnings.append(f"{rest.name} is closed right now.")
    if total > user.budget:
        warnings.append(f"Total ₹{total} is above your budget of ₹{user.budget}.")
    if total > config.HIGH_VALUE_THRESHOLD:
        warnings.append(f"Orders above ₹{config.HIGH_VALUE_THRESHOLD} need your confirmation twice.")
    return {"version": cart.version, "restaurant": {"restaurant_id": rest.id, "name": rest.name, "is_open": rest.is_open} if rest else None,
            "items": lines, "item_count": sum(x["quantity"] for x in lines), "total": total, "eta_minutes": eta, "warnings": warnings}


def add_to_cart(db: Session, user: User, dish_id: str, quantity: int = 1, *, exclude_allergens=None, diet: str | None = None,
                replace_cart: bool = False) -> dict:
    if quantity < 1 or quantity > 50:
        raise AppError("INVALID_QUANTITY", "Quantity must be between 1 and 50.")
    dish = _dish(db, dish_id)
    rest = _restaurant(db, dish.restaurant_id)
    if not rest.is_open:
        raise AppError("RESTAURANT_CLOSED", f"{rest.name} is closed and cannot take orders.", 409)
    if rest.city != user.city:
        raise AppError("WRONG_CITY", f"{rest.name} is in {rest.city}, but the user's address is in {user.city}. Search within {user.city}.", 409)
    d_diet, d_allergens = effective_rules(user, exclude_allergens, diet)
    why = policy.violations(dish_dict(dish), d_diet, d_allergens)
    if why:
        raise AppError("DIETARY_CONFLICT", f"{dish.name} was not added: {'; '.join(why)}. Offer the user a different dish.", 409,
                       dish_id=dish.id, reasons=why)
    cart = _cart(db, user)
    has_items = db.scalar(select(CartItem.dish_id).where(CartItem.user_id == user.id).limit(1)) is not None
    if has_items and cart.restaurant_id != rest.id:
        if not replace_cart:
            raise AppError("CART_OTHER_RESTAURANT", "The cart holds food from another restaurant. Ask the user whether to start a new cart, then retry with replace_cart=true.", 409)
        db.execute(delete(CartItem).where(CartItem.user_id == user.id))
    cart.restaurant_id = rest.id
    existing = db.get(CartItem, (user.id, dish.id))
    new_qty = (existing.quantity if existing else 0) + quantity
    if new_qty > 50:
        raise AppError("INVALID_QUANTITY", "At most 50 of one dish per order.")
    if existing:
        existing.quantity = new_qty
    else:
        db.add(CartItem(user_id=user.id, dish_id=dish.id, quantity=new_qty))
    _bump(cart)
    db.commit()
    return view_cart(db, user)


def set_quantity(db: Session, user: User, dish_id: str, quantity: int) -> dict:
    if quantity < 0 or quantity > 50:
        raise AppError("INVALID_QUANTITY", "Quantity must be between 0 and 50.")
    item = db.get(CartItem, (user.id, dish_id))
    if not item:
        raise AppError("NOT_IN_CART", f"{dish_id} is not in the cart.", 404)
    cart = _cart(db, user)
    if quantity == 0:
        db.delete(item)
    else:
        item.quantity = quantity
    _bump(cart)
    db.flush()
    if db.scalar(select(CartItem.dish_id).where(CartItem.user_id == user.id).limit(1)) is None:
        cart.restaurant_id = None
    db.commit()
    return view_cart(db, user)


def clear_cart(db: Session, user: User) -> dict:
    cart = _cart(db, user)
    db.execute(delete(CartItem).where(CartItem.user_id == user.id))
    cart.restaurant_id = None
    _bump(cart)
    db.commit()
    return view_cart(db, user)


# ---------------------------------------------------------------- confirmation and ordering
def _recheck_cart(db: Session, user: User, extras: dict) -> tuple[dict, Restaurant]:
    """Everything that must be true right now for this cart to be ordered."""
    cart = view_cart(db, user)
    if not cart["items"]:
        raise AppError("CART_EMPTY", "The cart is empty.")
    rest = db.get(Restaurant, cart["restaurant"]["restaurant_id"])
    if not rest.is_open:
        raise AppError("RESTAURANT_CLOSED", f"{rest.name} is closed and cannot take orders.", 409)
    if rest.city != user.city:
        raise AppError("WRONG_CITY", f"{rest.name} is in {rest.city} but the user's address is in {user.city}.", 409)
    d_diet, d_allergens = effective_rules(user, extras.get("exclude_allergens"), extras.get("diet"))
    for line in cart["items"]:
        why = policy.violations(dish_dict(_dish(db, line["dish_id"])), d_diet, d_allergens)
        if why:
            raise AppError("DIETARY_CONFLICT", f"{line['name']} is in the cart but {'; '.join(why)}. Remove it first.", 409, dish_id=line["dish_id"])
    return cart, rest


def _needs_second(user: User, total: int) -> list[str]:
    reasons = []
    if total > config.HIGH_VALUE_THRESHOLD:
        reasons.append(f"the total is above ₹{config.HIGH_VALUE_THRESHOLD}")
    return reasons  # budget overruns are shown as a warning in the preview, not as a second gate


def _preview_payload(user: User, conf: Confirmation, cart: dict, rest: Restaurant) -> dict:
    reasons = _needs_second(user, cart["total"])
    return {"confirmation_id": conf.id, "expires_at": _aware(conf.expires_at).isoformat(), "restaurant": rest.name,
            "items": [{k: i[k] for k in ("dish_id", "name", "quantity", "price", "line_total")} for i in cart["items"]],
            "total": cart["total"], "address": user.address or f"{user.city} (default location)", "eta_minutes": cart["eta_minutes"],
            "needs_second_confirmation": bool(reasons) and conf.stage == 1,
            "second_confirmation_reasons": reasons if conf.stage == 1 else [], "warnings": cart["warnings"]}


def _new_confirmation(db: Session, user: User, cart: dict, extras: dict, stage: int) -> Confirmation:
    conf = Confirmation(id="cnf_" + secrets.token_urlsafe(24), user_id=user.id, cart_version=cart["version"], total=cart["total"],
                        stage=stage, extras=extras, expires_at=now() + timedelta(seconds=config.CONFIRMATION_TTL_SECONDS))
    db.add(conf)
    return conf


def preview_order(db: Session, user: User, *, max_total: float | None = None, exclude_allergens=None, diet: str | None = None) -> dict:
    extras = {"exclude_allergens": policy.normalize_allergens(exclude_allergens), "diet": diet}
    cart, rest = _recheck_cart(db, user, extras)
    if max_total is not None and cart["total"] > max_total:
        raise AppError("OVER_LIMIT", f"The cart is ₹{cart['total']}, over the ₹{int(max_total)} limit for this request. Choose something cheaper or ask the user to raise it.",
                       409, total=cart["total"], max_total=max_total)
    extras["max_total"] = max_total
    conf = _new_confirmation(db, user, cart, extras, stage=1)
    db.commit()
    return _preview_payload(user, conf, cart, rest)


def place_order(db: Session, user: User, confirmation_id: str) -> dict:
    """Needs a confirmation id that preview_order made for this user, once, within 10 minutes, for this exact cart."""
    conf = db.get(Confirmation, confirmation_id)
    if not conf or conf.user_id != user.id:  # someone else's id looks the same as an unknown one
        raise AppError("INVALID_CONFIRMATION", "Unknown confirmation id. Call preview_order, show the user the preview, and wait for their yes.", 403)
    if conf.used:
        raise AppError("CONFIRMATION_USED", "This confirmation id was already used. Call preview_order again.", 409)
    if _aware(conf.expires_at) < now():
        raise AppError("CONFIRMATION_EXPIRED", "This confirmation id expired. Call preview_order again and ask the user to confirm.", 409)
    cart = _cart(db, user)
    if cart.version != conf.cart_version:
        raise AppError("CART_CHANGED", "The cart changed after the preview. Call preview_order again and ask the user to confirm.", 409)
    live, rest = _recheck_cart(db, user, conf.extras or {})
    if live["total"] != conf.total:
        raise AppError("CART_CHANGED", "The total changed after the preview. Call preview_order again.", 409)
    # Spend the id atomically: of two racing calls, exactly one gets rowcount 1.
    spent = db.execute(update(Confirmation).where(Confirmation.id == conf.id, Confirmation.used.is_(False)).values(used=True))
    if spent.rowcount != 1:
        db.rollback()
        raise AppError("CONFIRMATION_USED", "This confirmation id was already used.", 409)
    reasons = _needs_second(user, live["total"])
    if conf.stage == 1 and reasons:
        second = _new_confirmation(db, user, live, conf.extras or {}, stage=2)
        db.commit()
        p = _preview_payload(user, second, live, rest)
        raise AppError("SECOND_CONFIRMATION_REQUIRED",
                       f"Not ordered yet: {' and '.join(reasons)}. Tell the user the total is ₹{live['total']} and ask them to confirm once more. If they agree, call place_order with the new confirmation_id.",
                       409, confirmation_id=second.id, preview=p)
    return _create_order(db, user, live, rest)


def _create_order(db: Session, user: User, cart: dict, rest: Restaurant) -> dict:
    t0 = now()
    prep = max(db.get(Dish, i["dish_id"]).prep_minutes for i in cart["items"])
    km = distance_km(user, rest)
    spm = config.SIM_SECONDS_PER_MINUTE
    accepted = t0 + timedelta(seconds=config.SIM_ACCEPT_SECONDS)
    preparing = t0 + timedelta(seconds=config.SIM_PREPARE_SECONDS)
    ofd = preparing + timedelta(seconds=prep * spm)
    delivered = ofd + timedelta(seconds=travel_minutes(km) * spm)
    order = Order(id="ORD" + secrets.token_hex(4).upper(), user_id=user.id, restaurant_id=rest.id, status="PLACED", total=cart["total"],
                  address=user.address or f"{user.city} (default location)", eta_minutes=cart["eta_minutes"], placed_at=t0,
                  accepted_due=accepted, preparing_due=preparing, ofd_due=ofd, delivered_due=delivered)
    db.add(order)
    db.flush()
    for i in cart["items"]:
        db.add(OrderItem(order_id=order.id, dish_id=i["dish_id"], name=i["name"], price=i["price"], quantity=i["quantity"]))
    db.add(OrderEvent(order_id=order.id, status="PLACED", at=t0))
    db.execute(delete(CartItem).where(CartItem.user_id == user.id))
    c = _cart(db, user)
    c.restaurant_id = None
    _bump(c)
    db.commit()
    return order_dict(db, order)


# ---------------------------------------------------------------- order lifecycle
_DUE = {"ACCEPTED": "accepted_due", "PREPARING": "preparing_due", "OUT_FOR_DELIVERY": "ofd_due", "DELIVERED": "delivered_due"}


def advance_order(db: Session, order: Order) -> bool:
    """Apply every step whose due time has passed. Each step is a conditional update, so cancel and advance cannot both win."""
    changed = False
    t = now()
    for prev, nxt in zip(STATUSES, STATUSES[1:]):
        if order.status != prev or _aware(getattr(order, _DUE[nxt])) > t:
            continue
        res = db.execute(update(Order).where(Order.id == order.id, Order.status == prev).values(status=nxt))
        if res.rowcount == 1:
            db.add(OrderEvent(order_id=order.id, status=nxt, at=_aware(getattr(order, _DUE[nxt]))))
            order.status = nxt
            changed = True
    if changed:
        db.commit()
    return changed


def order_dict(db: Session, order: Order) -> dict:
    items = db.scalars(select(OrderItem).where(OrderItem.order_id == order.id)).all()
    rest = db.get(Restaurant, order.restaurant_id)
    left = max(0, round((_aware(order.delivered_due) - now()).total_seconds() / max(config.SIM_SECONDS_PER_MINUTE, 0.001) / 1)) if order.status not in ("DELIVERED", "CANCELLED") else 0
    return {"order_id": order.id, "status": order.status, "restaurant": rest.name, "restaurant_id": order.restaurant_id,
            "items": [{"dish_id": i.dish_id, "name": i.name, "quantity": i.quantity, "price": i.price} for i in items],
            "total": order.total, "address": order.address, "eta_minutes": order.eta_minutes, "minutes_left": left,
            "can_cancel": order.status in CANCELLABLE, "placed_at": _aware(order.placed_at).isoformat()}


def get_order(db: Session, user: User, order_id: str) -> Order:
    order = db.get(Order, order_id)
    if not order or order.user_id != user.id:
        raise AppError("ORDER_NOT_FOUND", f"No order {order_id} for this user.", 404)
    advance_order(db, order)
    return order


def track_order(db: Session, user: User, order_id: str) -> dict:
    order = get_order(db, user, order_id)
    events = db.scalars(select(OrderEvent).where(OrderEvent.order_id == order.id).order_by(OrderEvent.id)).all()
    return {**order_dict(db, order), "events": [{"status": e.status, "at": _aware(e.at).isoformat()} for e in events]}


def cancel_order(db: Session, user: User, order_id: str) -> dict:
    order = get_order(db, user, order_id)
    res = db.execute(update(Order).where(Order.id == order.id, Order.status.in_(CANCELLABLE)).values(status="CANCELLED"))
    if res.rowcount != 1:
        db.rollback()
        raise AppError("CANNOT_CANCEL", f"Order {order_id} is {order.status} and can no longer be cancelled.", 409)
    db.add(OrderEvent(order_id=order.id, status="CANCELLED"))
    db.commit()
    db.refresh(order)
    return order_dict(db, order)


def list_orders(db: Session, user: User, limit: int = 10) -> dict:
    rows = db.scalars(select(Order).where(Order.user_id == user.id).order_by(Order.placed_at.desc()).limit(limit)).all()
    for o in rows:
        advance_order(db, o)
    return {"orders": [order_dict(db, o) for o in rows]}


def advance_all_due(db: Session) -> int:
    """Called by the simulator loop."""
    n = 0
    for o in db.scalars(select(Order).where(Order.status.in_(STATUSES[:-1]))):
        n += advance_order(db, o)
    return n
