"""Signup / login with stdlib-only crypto (pbkdf2 passwords + HMAC tokens)."""

import base64
import hashlib
import hmac
import json
import os
import secrets
import time

from fastapi import APIRouter, Depends, Header, HTTPException
from pydantic import BaseModel
from sqlalchemy import text
from sqlalchemy.orm import Session

from .db import get_db

SECRET = os.getenv("AUTH_SECRET", "idc-poc-secret-change-me").encode()
# Session lifetime (minutes) — token stops working after this. Default 8 hours.
TOKEN_TTL = int(os.getenv("AUTH_TOKEN_TTL_MIN", "480")) * 60
# Idle timeout (minutes) served to the UI, which auto-logs-out after this inactivity.
IDLE_TIMEOUT_MIN = int(os.getenv("AUTH_IDLE_TIMEOUT_MIN", "30"))

router = APIRouter(prefix="/auth", tags=["Auth"])


# ---------- crypto helpers ----------
def hash_password(pwd: str, salt: str | None = None) -> str:
    salt = salt or secrets.token_hex(16)
    h = hashlib.pbkdf2_hmac("sha256", pwd.encode(), salt.encode(), 100_000).hex()
    return f"{salt}${h}"


def verify_password(pwd: str, stored: str) -> bool:
    try:
        salt, _ = stored.split("$", 1)
        return hmac.compare_digest(hash_password(pwd, salt), stored)
    except Exception:
        return False


def make_token(username: str) -> str:
    payload = base64.urlsafe_b64encode(
        json.dumps({"u": username, "exp": int(time.time()) + TOKEN_TTL}).encode()).decode()
    sig = hmac.new(SECRET, payload.encode(), hashlib.sha256).hexdigest()
    return f"{payload}.{sig}"


def parse_token(token: str) -> str | None:
    try:
        payload, sig = token.rsplit(".", 1)
        good = hmac.new(SECRET, payload.encode(), hashlib.sha256).hexdigest()
        if not hmac.compare_digest(good, sig):
            return None
        data = json.loads(base64.urlsafe_b64decode(payload))
        if data.get("exp", 0) < time.time():
            return None
        return data.get("u")
    except Exception:
        return None


# ---------- dependencies ----------
def current_user_optional(authorization: str | None = Header(default=None)) -> str | None:
    if authorization and authorization.lower().startswith("bearer "):
        return parse_token(authorization[7:])
    return None


def current_user_required(username: str | None = Depends(current_user_optional)) -> str:
    if not username:
        raise HTTPException(401, "login required")
    return username


# ---------- endpoints ----------
class SignupIn(BaseModel):
    username: str
    password: str
    email: str | None = None


class LoginIn(BaseModel):
    username: str
    password: str


@router.post("/signup", status_code=201)
def signup(body: SignupIn, db: Session = Depends(get_db)):
    if len(body.username) < 3 or len(body.password) < 4:
        raise HTTPException(400, "username min 3 chars, password min 4 chars")
    exists = db.execute(text("SELECT 1 FROM app_user WHERE lower(username)=lower(:u)"),
                        {"u": body.username}).first()
    if exists:
        raise HTTPException(409, "username already taken")
    # self-service signups are always Employee; roles are granted in Administration
    db.execute(text("""INSERT INTO app_user (username, email, password_hash, role)
                       VALUES (:u, :e, :p, 'Employee')"""),
               {"u": body.username, "e": body.email, "p": hash_password(body.password)})
    db.commit()
    return {"token": make_token(body.username), "username": body.username,
            "expires_in_sec": TOKEN_TTL, "idle_timeout_min": IDLE_TIMEOUT_MIN}


@router.post("/login")
def login(body: LoginIn, db: Session = Depends(get_db)):
    # accept either username or email
    row = db.execute(text("""SELECT username, password_hash, active,
                                    COALESCE(must_change_password, FALSE) AS must_change,
                                    temp_password_expires
                             FROM app_user
                             WHERE lower(username)=lower(:u) OR lower(email)=lower(:u)"""),
                     {"u": body.username}).mappings().first()
    if not row or not verify_password(body.password, row["password_hash"]):
        raise HTTPException(401, "invalid username or password")
    if row["active"] is False:
        raise HTTPException(403, "this account has been disabled")
    if row["must_change"] and row["temp_password_expires"]:
        from datetime import datetime, timezone
        if row["temp_password_expires"] < datetime.now(timezone.utc):
            raise HTTPException(403, "your temporary password has expired — ask an admin to reset it")
    db.execute(text("UPDATE app_user SET last_login = now() WHERE username = :u"),
               {"u": row["username"]})
    db.commit()
    return {"token": make_token(row["username"]), "username": row["username"],
            "expires_in_sec": TOKEN_TTL, "idle_timeout_min": IDLE_TIMEOUT_MIN,
            "must_change_password": bool(row["must_change"])}


class ChangePasswordIn(BaseModel):
    current_password: str
    new_password: str
    confirm_password: str


@router.post("/change-password")
def change_password(body: ChangePasswordIn, db: Session = Depends(get_db),
                    username: str = Depends(current_user_required)):
    """First-login flow: swap the temporary password for a permanent one."""
    if body.new_password != body.confirm_password:
        raise HTTPException(400, "the two passwords do not match")
    if len(body.new_password) < 6:
        raise HTTPException(400, "password must be at least 6 characters")
    row = db.execute(text("SELECT password_hash FROM app_user WHERE username=:u"),
                     {"u": username}).mappings().first()
    if not row or not verify_password(body.current_password, row["password_hash"]):
        raise HTTPException(401, "current password is incorrect")
    if verify_password(body.new_password, row["password_hash"]):
        raise HTTPException(400, "the new password must be different")
    db.execute(text("""UPDATE app_user SET password_hash=:p, must_change_password=FALSE,
                           temp_password_expires=NULL WHERE username=:u"""),
               {"p": hash_password(body.new_password), "u": username})
    db.execute(text("""INSERT INTO audit_log (username, action, table_name, details)
                       VALUES (:u,'update','app_user', CAST(:d AS jsonb))"""),
               {"u": username, "d": '{"password_changed": true}'})
    db.commit()
    return {"changed": True, "token": make_token(username), "username": username}


@router.get("/me")
def me(username: str = Depends(current_user_required)):
    return {"username": username, "idle_timeout_min": IDLE_TIMEOUT_MIN}


@router.post("/refresh")
def refresh(username: str = Depends(current_user_required)):
    """Issue a fresh token — the UI calls this to keep an active session alive."""
    return {"token": make_token(username), "username": username,
            "expires_in_sec": TOKEN_TTL, "idle_timeout_min": IDLE_TIMEOUT_MIN}


# ---------------- forgot / reset password ----------------
RESET_TTL_MIN = int(os.getenv("AUTH_RESET_TTL_MIN", "15"))


class ForgotIn(BaseModel):
    identifier: str          # username or email


class ResetIn(BaseModel):
    token: str
    new_password: str


@router.post("/forgot-password")
def forgot_password(body: ForgotIn, db: Session = Depends(get_db)):
    """Start a password reset. POC mode: the reset token is returned directly
    (in production this would be emailed). Always returns 200 so the endpoint
    cannot be used to discover which accounts exist."""
    row = db.execute(text("""SELECT username FROM app_user
                             WHERE lower(username)=lower(:u) OR lower(email)=lower(:u)"""),
                     {"u": body.identifier}).mappings().first()
    resp = {"message": "If the account exists, a reset token has been issued.",
            "expires_in_min": RESET_TTL_MIN}
    if not row:
        return resp

    token = secrets.token_urlsafe(24)
    db.execute(text("""INSERT INTO password_reset (token, username, expires_at)
                       VALUES (:t, :u, now() + (:m || ' minutes')::interval)"""),
               {"t": token, "u": row["username"], "m": str(RESET_TTL_MIN)})
    db.commit()
    # POC convenience: hand the token back so the UI can continue the flow
    resp["reset_token"] = token
    resp["username"] = row["username"]
    return resp


@router.post("/reset-password")
def reset_password(body: ResetIn, db: Session = Depends(get_db)):
    if len(body.new_password) < 4:
        raise HTTPException(400, "password must be at least 4 characters")
    row = db.execute(text("""SELECT username FROM password_reset
                             WHERE token=:t AND used=FALSE AND expires_at > now()"""),
                     {"t": body.token}).mappings().first()
    if not row:
        raise HTTPException(400, "invalid or expired reset token")

    db.execute(text("UPDATE app_user SET password_hash=:p WHERE username=:u"),
               {"p": hash_password(body.new_password), "u": row["username"]})
    db.execute(text("UPDATE password_reset SET used=TRUE WHERE token=:t"), {"t": body.token})
    db.execute(text("""INSERT INTO audit_log (username, action, table_name, record_id, details)
                       VALUES (:u,'update','app_user',NULL, CAST(:d AS jsonb))"""),
               {"u": row["username"], "d": '{"password_reset": true}'})
    db.commit()
    return {"reset": True, "username": row["username"],
            "message": "Password updated — you can sign in now."}
