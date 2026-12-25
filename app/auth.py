"""Accounts and tokens. Passwords: scrypt with a per-user salt. Tokens: random, stored only as SHA-256."""
import hashlib
import hmac
import re
import secrets
from datetime import timedelta

from sqlalchemy import select
from sqlalchemy.orm import Session

from . import config, policy
from .errors import AppError
from .geo import CITY_CENTERS
from .models import AuthToken, Cart, User, now

EMAIL = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")


def _hash_password(password: str, salt: bytes | None = None) -> str:
    salt = salt or secrets.token_bytes(16)
    digest = hashlib.scrypt(password.encode(), salt=salt, n=2**14, r=8, p=1, dklen=32)
    return f"{salt.hex()}${digest.hex()}"


def _check_password(password: str, stored: str) -> bool:
    salt_hex, digest_hex = stored.split("$")
    probe = hashlib.scrypt(password.encode(), salt=bytes.fromhex(salt_hex), n=2**14, r=8, p=1, dklen=32)
    return hmac.compare_digest(probe.hex(), digest_hex)


def _sha(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()


def issue_token(db: Session, user_id: str, kind: str) -> str:
    raw = f"twg_{kind}_{secrets.token_urlsafe(32)}"
    db.add(AuthToken(token_hash=_sha(raw), user_id=user_id, kind=kind, expires_at=now() + timedelta(days=config.TOKEN_TTL_DAYS)))
    db.commit()
    return raw


def resolve_token(db: Session, raw: str | None) -> tuple[User, str] | None:
    if not raw:
        return None
    row = db.get(AuthToken, _sha(raw))
    if not row or row.expires_at.replace(tzinfo=row.expires_at.tzinfo or now().tzinfo) < now():
        return None
    user = db.get(User, row.user_id)
    return (user, row.kind) if user else None


def _clean_profile(p: dict) -> dict:
    out: dict = {}
    if "diet" in p:
        if p["diet"] not in policy.DIETS:
            raise AppError("INVALID_PROFILE", f"diet must be one of {', '.join(policy.DIETS)}")
        out["diet"] = p["diet"]
    if "allergens" in p:
        out["allergens"] = policy.normalize_allergens(p["allergens"])
    if "city" in p:
        if p["city"] not in CITY_CENTERS:
            raise AppError("INVALID_PROFILE", f"city must be one of {', '.join(CITY_CENTERS)}")
        out["city"] = p["city"]
    if "budget" in p:
        if not isinstance(p["budget"], (int, float)) or p["budget"] <= 0:
            raise AppError("INVALID_PROFILE", "budget must be a positive number")
        out["budget"] = int(p["budget"])
    for k in ("name", "address"):
        if k in p:
            out[k] = str(p[k])[:300]
    return out


def _new_user(db: Session, **fields) -> User:
    user = User(id="u_" + secrets.token_hex(8), **fields)
    db.add(user)
    db.flush()  # the cart row has a foreign key to the user; Postgres enforces the insert order
    db.add(Cart(user_id=user.id, version=0))
    return user


def signup(db: Session, email: str, password: str, profile: dict) -> tuple[User, str]:
    email = email.strip().lower()
    if not EMAIL.match(email):
        raise AppError("INVALID_EMAIL", "Enter a valid email address.")
    if len(password) < 8:
        raise AppError("WEAK_PASSWORD", "Password must be at least 8 characters.")
    if db.scalar(select(User).where(User.email == email)):
        raise AppError("EMAIL_TAKEN", "An account with this email already exists.", 409)
    user = _new_user(db, email=email, password_hash=_hash_password(password), **_clean_profile(profile))
    db.commit()
    return user, issue_token(db, user.id, "web")


def login(db: Session, email: str, password: str) -> tuple[User, str]:
    user = db.scalar(select(User).where(User.email == email.strip().lower()))
    ok = bool(user and user.password_hash and _check_password(password, user.password_hash))
    if not ok:
        raise AppError("BAD_LOGIN", "Wrong email or password.", 401)
    return user, issue_token(db, user.id, "web")


def create_eval_user(db: Session, profile: dict) -> tuple[User, str]:
    """A fresh user with the given profile, for automated tests. The token works as the MCP bearer token."""
    user = _new_user(db, **_clean_profile(profile))
    db.commit()
    return user, issue_token(db, user.id, "eval")


def update_profile(db: Session, user: User, profile: dict) -> User:
    for k, v in _clean_profile(profile).items():
        setattr(user, k, v)
    db.commit()
    return user


DEMO_EMAIL, DEMO_PASSWORD = "demo@twiggy.example", "twiggy-demo"


def ensure_demo_user(db: Session) -> None:
    """A shared login for reviewers, listed in the README. Turn off with DEMO_LOGIN=false."""
    if db.scalar(select(User).where(User.email == DEMO_EMAIL)):
        return
    _new_user(db, email=DEMO_EMAIL, password_hash=_hash_password(DEMO_PASSWORD), name="Demo", city="Bengaluru", diet="veg",
              allergens=["peanut"], budget=500, address="12 MG Road, Bengaluru")
    db.commit()
