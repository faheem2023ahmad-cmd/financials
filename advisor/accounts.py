import hashlib
import hmac
import logging
import os
import re
import secrets
import smtplib
import ssl
import time
from contextlib import closing
from email.message import EmailMessage
from email.utils import formatdate, make_msgid
from threading import Lock

from fastapi import APIRouter, HTTPException, Request, Response
from pydantic import BaseModel, Field

from . import store


router = APIRouter(prefix="/api/auth")
COOKIE = "advisor_session"
SESSION_HOURS = 12
_attempts = {}
_limit_lock = Lock()


def _throttle(request, purpose, limit):
    key = (request.client.host if request.client else "unknown", purpose)
    now = time.monotonic()
    with _limit_lock:
        if len(_attempts) >= 2048:
            for expired, (start, _) in list(_attempts.items()):
                if now - start >= 300:
                    del _attempts[expired]
        start, count = _attempts.get(key, (now, 0))
        if now - start >= 300:
            start, count = now, 0
        if count >= limit or (key not in _attempts and len(_attempts) >= 2048):
            raise HTTPException(429, "Too many attempts. Try again in a few minutes.")
        _attempts[key] = (start, count + 1)


def hash_password(password):
    salt = secrets.token_bytes(16)
    digest = hashlib.scrypt(password.encode(), salt=salt, n=2**15, r=8, p=1, maxmem=64 * 1024**2)
    return f"scrypt:{salt.hex()}:{digest.hex()}"


def _matches(password, encoded):
    _, salt, expected = encoded.split(":")
    digest = hashlib.scrypt(password.encode(), salt=bytes.fromhex(salt), n=2**15, r=8, p=1, maxmem=64 * 1024**2)
    return hmac.compare_digest(digest, bytes.fromhex(expected))


_dummy_hash = hash_password(secrets.token_urlsafe(24))


def _digest(token):
    return hashlib.sha256(token.encode()).digest()


def _email(value):
    normalized = value.strip().lower()
    if not re.fullmatch(r"[^\s@]+@[^\s@]+\.[^\s@]+", normalized):
        raise ValueError("Enter a valid email address.")
    return normalized


class Login(BaseModel):
    identity: str = Field(min_length=1, max_length=254)
    password: str = Field(min_length=1, max_length=128)


class Registration(BaseModel):
    username: str = Field(min_length=3, max_length=40)
    email: str = Field(max_length=254)
    last_name: str = Field(min_length=1, max_length=80)
    phone: str | None = Field(default=None, max_length=32)
    password: str = Field(min_length=12, max_length=128)


class Verification(Login):
    code: str = Field(min_length=12, max_length=64)


class PasswordChange(Login):
    new_password: str = Field(min_length=12, max_length=128)


def send_code(email, code):
    try:
        send_email(email, "Verify your Financial Advisor email",
                   f"Enter this code in Financial Advisor to verify your email:\n\n{code}\n\n"
                   "It expires in 30 minutes. If you did not request it, ignore this email.")
    except (OSError, smtplib.SMTPException) as exc:
        logging.getLogger(__name__).warning("Verification email delivery failed (%s).", type(exc).__name__)
        raise store.StoreError("Verification email could not be sent. Try again later.") from None


def send_email(email, subject, body):
    sender = os.getenv("SMTP_USERNAME", "").strip()
    password = os.getenv("SMTP_APP_PASSWORD", "").replace(" ", "")
    if not sender or not password:
        raise store.StoreError("Email delivery is currently unavailable. Try again after email delivery is configured.")
    message = EmailMessage()
    message["From"], message["To"], message["Subject"] = sender, email, subject
    message["Date"] = formatdate(usegmt=True)
    message["Message-ID"] = make_msgid(domain=sender.rsplit("@", 1)[-1])
    message.set_content(body)
    port = os.getenv("SMTP_PORT", "465")
    context = ssl.create_default_context()
    if port == "465":
        connection = smtplib.SMTP_SSL("smtp.gmail.com", 465, timeout=12, context=context)
    elif port == "587":
        connection = smtplib.SMTP("smtp.gmail.com", 587, timeout=12)
    else:
        raise store.StoreError("SMTP_PORT must be 465 or 587.")
    with connection as smtp:
        if port == "587":
            smtp.starttls(context=context)
        smtp.login(sender, password)
        smtp.send_message(message)


def _issue_code(user_id, email):
    code = secrets.token_urlsafe(18)
    digest = _digest(code)
    with closing(store.connection()) as conn:
        cursor = conn.execute(
            "UPDATE dbo.AdvisorUser SET VerificationHash=?, VerificationExpires=DATEADD(minute,30,SYSUTCDATETIME()), "
            "VerificationSentAt=SYSUTCDATETIME() WHERE UserId=? AND IsEnabled=1 AND VerifiedAt IS NULL "
            "AND (VerificationSentAt IS NULL OR VerificationSentAt < DATEADD(minute,-1,SYSUTCDATETIME()))",
            digest, user_id,
        )
        sent = cursor.rowcount == 1
        conn.commit()
    if not sent:
        raise HTTPException(429, "A code was requested recently. Wait a minute before requesting another.")
    try:
        send_code(email, code)
    except store.StoreError:
        with closing(store.connection()) as conn:
            conn.execute("UPDATE dbo.AdvisorUser SET VerificationHash=NULL, VerificationExpires=NULL, VerificationSentAt=NULL "
                         "WHERE UserId=? AND VerificationHash=?", user_id, digest)
            conn.commit()
        raise


def _authenticate(body):
    identity = body.identity.strip().lower()
    with closing(store.connection()) as conn:
        user = conn.execute(
            "SELECT UserId, Username, Email, PasswordHash, IsAdmin, IsEnabled, VerifiedAt, MustChangePassword "
            "FROM dbo.AdvisorUser WHERE Username=? OR Email=?", identity, identity,
        ).fetchone()
    valid = _matches(body.password, user.PasswordHash if user else _dummy_hash)
    if not user or not valid or not user.IsEnabled:
        raise HTTPException(401, "The username, email, or password is incorrect.")
    return user


def _session_cookie(request, response, token):
    loopback = request.url.hostname in {"localhost", "127.0.0.1", "::1"}
    response.set_cookie(COOKIE, token, max_age=SESSION_HOURS * 3600, httponly=True,
                        secure=not loopback or request.url.scheme == "https", samesite="strict")


def _sign_in(request, response, user_id, password_hash):
    token = secrets.token_urlsafe(32)
    with closing(store.connection()) as conn:
        cursor = conn.execute("SELECT UserId FROM dbo.AdvisorUser WITH (UPDLOCK,HOLDLOCK) "
                              "WHERE UserId=? AND IsEnabled=1 AND VerifiedAt IS NOT NULL AND PasswordHash=?",
                              user_id, password_hash)
        if not cursor.fetchone():
            raise HTTPException(401, "Sign in again to continue.")
        conn.execute("DELETE FROM dbo.AdvisorSession WHERE UserId=? AND ExpiresAt <= SYSUTCDATETIME()", user_id)
        conn.execute("INSERT dbo.AdvisorSession VALUES (?,?,DATEADD(hour,?,SYSUTCDATETIME()))",
                     _digest(token), user_id, SESSION_HOURS)
        conn.commit()
    _session_cookie(request, response, token)


def session_user(token):
    if not token or len(token) > 64:
        return None
    with closing(store.connection()) as conn:
        row = conn.execute(
            "SELECT u.UserId, u.Username, u.IsAdmin, u.MustChangePassword FROM dbo.AdvisorSession s "
            "JOIN dbo.AdvisorUser u ON u.UserId=s.UserId WHERE s.TokenHash=? AND s.ExpiresAt > SYSUTCDATETIME() "
            "AND u.IsEnabled=1 AND u.VerifiedAt IS NOT NULL", _digest(token),
        ).fetchone()
    return ({"id": row.UserId, "username": row.Username, "admin": bool(row.IsAdmin),
             "must_change_password": bool(row.MustChangePassword)} if row else None)


@router.post("/register")
def register(body: Registration, request: Request):
    _throttle(request, "register", 5)
    username = body.username.strip().lower()
    if not re.fullmatch(r"[a-z0-9][a-z0-9_.-]{2,39}", username):
        raise ValueError("Use 3–40 letters, numbers, periods, underscores or hyphens for the username.")
    email = _email(body.email)
    last_name = body.last_name.strip()
    if not last_name:
        raise ValueError("Enter a last name.")
    encoded = hash_password(body.password)
    with closing(store.connection()) as conn:
        exists = conn.execute("SELECT 1 FROM dbo.AdvisorUser WITH (UPDLOCK,HOLDLOCK) WHERE Username=? OR Email=?",
                              username, email).fetchone()
        if exists:
            raise store.Conflict("This username or email is in use. Sign in or request a verification code.")
        user_id = conn.execute("INSERT dbo.AdvisorUser (Username,Email,LastName,Phone,PasswordHash) OUTPUT INSERTED.UserId "
                               "VALUES (?,?,?,?,?)", username, email, last_name, body.phone or None, encoded).fetchval()
        conn.execute("INSERT dbo.UserStateVersion VALUES (?,0)", user_id)
        conn.commit()
    _issue_code(user_id, email)
    return {"next": "verify"}


@router.post("/login")
def login(body: Login, request: Request, response: Response):
    _throttle(request, "login", 20)
    user = _authenticate(body)
    if not user.VerifiedAt:
        return {"next": "verify"}
    if user.MustChangePassword:
        return {"next": "change_password"}
    _sign_in(request, response, user.UserId, user.PasswordHash)
    return {"next": "workspace"}


@router.post("/resend")
def resend(body: Login, request: Request):
    _throttle(request, "resend", 8)
    user = _authenticate(body)
    if user.VerifiedAt:
        raise ValueError("This email is already verified. Sign in to continue.")
    _issue_code(user.UserId, user.Email)
    return {"next": "verify"}


@router.post("/verify")
def verify(body: Verification, request: Request, response: Response):
    _throttle(request, "verify", 15)
    user = _authenticate(body)
    with closing(store.connection()) as conn:
        cursor = conn.execute("UPDATE dbo.AdvisorUser SET VerifiedAt=SYSUTCDATETIME(), "
                              "VerificationHash=NULL, VerificationExpires=NULL, VerificationSentAt=NULL "
                              "WHERE UserId=? AND IsEnabled=1 AND VerifiedAt IS NULL AND PasswordHash=? "
                              "AND VerificationHash=? AND VerificationExpires > SYSUTCDATETIME()",
                              user.UserId, user.PasswordHash, _digest(body.code.strip()))
        if cursor.rowcount != 1:
            raise ValueError("The code is invalid, expired, or already used.")
        conn.commit()
    if user.MustChangePassword:
        return {"next": "change_password"}
    _sign_in(request, response, user.UserId, user.PasswordHash)
    return {"next": "workspace"}


@router.post("/password")
def change_password(body: PasswordChange, request: Request, response: Response):
    _throttle(request, "password", 10)
    user = _authenticate(body)
    if not user.VerifiedAt or not user.MustChangePassword:
        raise HTTPException(403, "A verified temporary-password account is required.")
    if body.new_password == body.password:
        raise ValueError("Choose a different password.")
    encoded = hash_password(body.new_password)
    with closing(store.connection()) as conn:
        cursor = conn.execute("UPDATE dbo.AdvisorUser SET PasswordHash=?, MustChangePassword=0 "
                              "WHERE UserId=? AND IsEnabled=1 AND MustChangePassword=1 AND PasswordHash=?",
                              encoded, user.UserId, user.PasswordHash)
        if cursor.rowcount != 1:
            raise store.Conflict("The account changed. Sign in again.")
        conn.execute("DELETE FROM dbo.AdvisorSession WHERE UserId=?", user.UserId)
        conn.commit()
    _sign_in(request, response, user.UserId, encoded)
    return {"next": "workspace"}


@router.post("/logout")
def logout(request: Request, response: Response):
    token = request.cookies.get(COOKIE)
    if token and len(token) <= 64:
        with closing(store.connection()) as conn:
            conn.execute("DELETE FROM dbo.AdvisorSession WHERE TokenHash=?", _digest(token))
            conn.commit()
    response.delete_cookie(COOKIE)
    return {"signed_out": True}
