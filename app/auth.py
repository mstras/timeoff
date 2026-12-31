import os, secrets, time
from collections import defaultdict, deque

import bcrypt, pyotp
from itsdangerous import BadData, URLSafeTimedSerializer

from . import db
from .leave import Problem

COOKIE, SESSION_DAYS = "timeoff", 30
_secret = None
_fails = defaultdict(deque)
_used_codes = {}


def secret():
    global _secret
    if _secret is None:
        f = db.DATA / "secret.key"
        if not f.exists():
            db.DATA.mkdir(parents=True, exist_ok=True)
            fd = os.open(f, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
            os.write(fd, secrets.token_urlsafe(48).encode())
            os.close(fd)
        _secret = f.read_text().strip()
    return _secret


def sign(kind, data):
    return URLSafeTimedSerializer(secret(), salt=kind).dumps(data)


def unsign(kind, token, days):
    try:
        return URLSafeTimedSerializer(secret(), salt=kind).loads(token or "", max_age=days * 86400)
    except BadData:
        return None


def hash_pw(pw):
    if len(pw) < 10:
        raise Problem("Use at least 10 characters for the password.")
    if len(pw.encode()) > 72:
        raise Problem("Use at most 72 characters for the password.")
    return bcrypt.hashpw(pw.encode(), bcrypt.gensalt()).decode()


_dummy = bcrypt.hashpw(b"not a password", bcrypt.gensalt()).decode()


def check_pw(user, pw):
    ok = bcrypt.checkpw(pw.encode()[:72], ((user["pw"] if user else None) or _dummy).encode())
    return bool(ok and user and user["pw"] and user["active"])


def throttle(key, limit=8, window=900):
    q = _fails[key]
    while q and q[0] < time.time() - window:
        q.popleft()
    if len(q) >= limit:
        raise Problem("Too many tries. Wait 15 minutes and try again.")


def failed(key):
    _fails[key].append(time.time())


def check_code(user, code):
    code = "".join(ch for ch in code if ch.isdigit())
    if not user["totp"] or not pyotp.TOTP(user["totp"]).verify(code, valid_window=1):
        return False
    if _used_codes.get(user["id"]) == code:
        return False
    _used_codes[user["id"]] = code
    return True


def session_token(user):
    return sign("session", {"u": user["id"], "v": user["session_ver"]})


def current(c, request):
    d = unsign("session", request.cookies.get(COOKIE), SESSION_DAYS)
    return d and db.one(c, "SELECT * FROM users WHERE id=? AND session_ver=? AND active=1", d["u"], d["v"])


def password_link_token(user):
    return sign("password", {"u": user["id"], "v": user["session_ver"]})


def password_link_user(c, token):
    d = unsign("password", token, 7)
    return d and db.one(c, "SELECT * FROM users WHERE id=? AND session_ver=? AND active=1", d["u"], d["v"])
