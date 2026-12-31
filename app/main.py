import asyncio, logging, os, secrets
from contextlib import asynccontextmanager
from urllib.parse import urlencode, urlsplit

import httpx
from fastapi import Depends, FastAPI, Form, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import FileResponse, JSONResponse, PlainTextResponse, RedirectResponse
from fastapi.staticfiles import StaticFiles

from . import admin, agents, auth, db, jobs, leave, notify, staff
from .leave import Problem
from .staff import set_session
from .web import HERE, SignIn, conn, day, go, page

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
logging.getLogger("httpx").setLevel(logging.WARNING)  # it logs full addresses, and Chat links hold a key
log = logging.getLogger("timeoff")
env = os.environ.get
setup_code = None


@asynccontextmanager
async def life(app):
    global setup_code
    db.init()
    auth.secret()
    c = db.connect()
    if not db.one(c, "SELECT 1 FROM users"):
        setup_code = env("SETUP_CODE") or secrets.token_hex(4)
        log.info("First run. Open Time Off in a browser and enter this setup code: %s", setup_code)
    c.close()
    task = None if env("DISABLE_JOBS") else asyncio.create_task(jobs.run())
    async with agents.running():
        yield
    if task:
        task.cancel()
    notify.pool.shutdown(wait=True)


app = FastAPI(lifespan=life, docs_url=None, redoc_url=None, openapi_url=None)
app.mount("/static", StaticFiles(directory=HERE / "static"), name="static")


@app.middleware("http")
async def guard(request: Request, call_next):
    if request.method not in ("GET", "HEAD") and request.url.path not in ("/oauth/register", "/oauth/token", "/oauth/revoke"):
        site = request.headers.get("sec-fetch-site")
        origin = request.headers.get("origin", "")
        own = {request.headers.get("host", ""), urlsplit(notify.base()).netloc}
        if (site not in ("same-origin", "none")) if site else (urlsplit(origin).netloc not in own or not origin):
            return PlainTextResponse("This form was sent from another site, so it was ignored.", 403)
    r = await call_next(request)
    r.headers["X-Content-Type-Options"] = "nosniff"
    r.headers["Referrer-Policy"] = "same-origin"
    r.headers.setdefault("Content-Security-Policy", "default-src 'self'; img-src 'self' data:; frame-ancestors 'none'; base-uri 'none'; form-action 'self'")
    if notify.base().startswith("https"):
        r.headers["Strict-Transport-Security"] = "max-age=31536000"
    if not request.url.path.startswith("/static"):
        r.headers.setdefault("Cache-Control", "no-store")
    return r


@app.exception_handler(SignIn)
async def to_login(request, e):
    if request.method == "GET" and not request.url.path.startswith("/api"):
        nxt = request.url.path + (f"?{request.url.query}" if request.url.query else "")
        return RedirectResponse("/login" + (f"?{urlencode({'next': nxt})}" if nxt != "/" else ""), 303)
    return JSONResponse({"error": "You've been signed out. Sign in again."}, 401)


@app.exception_handler(Problem)
async def problem(request, e):
    if request.headers.get("x-form"):
        return JSONResponse({"error": str(e)}, 422)
    return page(request, "message", 400, title="That didn't work", text=str(e))


@app.exception_handler(RequestValidationError)
async def invalid(request, e):
    return await problem(request, Problem("Something in that form is missing or isn't valid."))


@app.exception_handler(404)
async def missing(request, e):
    return page(request, "message", 404, title="Page not found", text="Check the address, or go back to the start.")


def fresh(c):
    return not db.one(c, "SELECT 1 FROM users")


def safe(url):
    return url if url.startswith("/") and not url.startswith("//") and "\\" not in url else "/"


@app.get("/healthz")
def health(c=Depends(conn)):
    db.one(c, "SELECT 1 FROM users")
    return PlainTextResponse("ok")


@app.get("/sw.js")
def sw():
    return FileResponse(HERE / "static/sw.js", media_type="text/javascript")


@app.get("/setup")
def setup_page(request: Request, c=Depends(conn)):
    return page(request, "setup", t=db.today()) if fresh(c) else RedirectResponse("/", 303)


@app.post("/setup")
def setup(request: Request, code: str = Form(""), name: str = Form(""), email: str = Form(""), start: str = Form(""), pw: str = Form(""), c=Depends(conn)):
    auth.throttle("setup")
    if not setup_code or not secrets.compare_digest(code.strip().encode(), setup_code.encode()):
        auth.failed("setup")
        raise Problem("That setup code isn't right. It's in the container log.")
    if not name.strip() or "@" not in email:
        raise Problem("Enter your name and email address.")
    d, h = day(start, "start date"), auth.hash_pw(pw)
    with db.tx(c):
        if not fresh(c):
            raise Problem("Time Off is already set up.")
        c.execute("INSERT INTO policies VALUES(1,'Standard')")
        for i, (n, tracked, remote, paid, days, carry) in enumerate([("Vacation", 1, 0, 1, 15, 5), ("Sick", 1, 0, 1, 5, 5), ("Personal", 1, 0, 1, 3, 0),
                ("Working remotely", 0, 1, 1, 0, None), ("Bereavement", 0, 0, 1, 0, None), ("Jury duty", 0, 0, 1, 0, None), ("Unpaid leave", 0, 0, 0, 0, None)], 1):
            c.execute("INSERT INTO leave_types(id,name,tracked,remote,paid) VALUES(?,?,?,?,?)", (i, n, tracked, remote, paid))
            c.execute("INSERT INTO rules(policy_id,type_id,days,carry_cap) VALUES(1,?,?,?)", (i, days, carry))
        c.execute("INSERT INTO users(name,email,pw,role,policy_id,start_date,feed_token,created) VALUES(?,?,?,'admin',1,?,?,?)",
                  (name.strip(), email.strip().lower(), h, str(d), secrets.token_urlsafe(24), db.now()))
        y = db.today().year
        leave.add_us_holidays(c, y); leave.add_us_holidays(c, y + 1)
        db.put(c, "us_holidays", "1"); db.put(c, "holiday_year", y + 1)
        db.audit(c, name.strip(), "Set up Time Off")
        u = db.one(c, "SELECT * FROM users")
        leave.sync(c, u)
    r = go(request, "/admin", "You're set up. Check the policy first, then add your people")
    set_session(r, u)
    return r


@app.get("/login")
def login_page(request: Request, next: str = "/", c=Depends(conn)):
    if fresh(c):
        return RedirectResponse("/setup", 303)
    return page(request, "login", next=safe(next), google=bool(env("GOOGLE_CLIENT_ID")), mail=notify.mail_ready())


@app.post("/login")
def login(request: Request, email: str = Form(""), pw: str = Form(""), code: str = Form(""), next: str = Form("/"), c=Depends(conn)):
    who, ip = f"login{email.strip().lower()}", f"ip{request.client.host if request.client else ''}"
    auth.throttle(who); auth.throttle(ip, 40)
    u = db.one(c, "SELECT * FROM users WHERE email=?", email.strip())
    if not auth.check_pw(u, pw):
        auth.failed(who); auth.failed(ip)
        raise Problem("That email and password don't match.")
    if u["totp_on"]:
        if not code.strip():
            return JSONResponse({"need": "code"}) if request.headers.get("x-form") else page(request, "message", 400, title="Code needed", text="Turn on JavaScript to enter your sign-in code.")
        if not auth.check_code(u, code):
            auth.failed(who); auth.failed(ip)
            raise Problem("That code didn't match. Use the newest one in your authenticator app.")
    r = go(request, safe(next))
    set_session(r, u)
    return r


@app.post("/logout")
def logout(request: Request):
    r = go(request, "/login")
    r.delete_cookie(auth.COOKIE)
    return r


@app.get("/forgot")
def forgot_page(request: Request):
    return page(request, "forgot", mail=notify.mail_ready())


@app.post("/forgot")
def forgot(request: Request, email: str = Form(""), c=Depends(conn)):
    key = f"forgot{email.strip().lower()}"
    auth.throttle(key, 4); auth.failed(key)
    u = db.one(c, "SELECT * FROM users WHERE email=? AND active=1", email.strip())
    if u:
        notify.email(u["email"], "Reset your Time Off password", "Someone asked to reset your Time Off password. If it wasn't you, ignore this email. The link works for 7 days.",
                     f"{notify.base()}/password/{auth.password_link_token(u)}", "Choose a new password")
    return go(request, "/login", "If that address has an account, a reset link is on its way")


@app.get("/password/{token}")
def password_page(token: str, request: Request, c=Depends(conn)):
    u = auth.password_link_user(c, token)
    if not u:
        raise Problem("This link has expired or was already used. Ask an admin for a new one.")
    return page(request, "password", person=u)


@app.post("/password/{token}")
def password_save(token: str, request: Request, pw: str = Form(""), c=Depends(conn)):
    h = auth.hash_pw(pw)
    with db.tx(c):
        u = auth.password_link_user(c, token)
        if not u:
            raise Problem("This link has expired or was already used. Ask an admin for a new one.")
        c.execute("UPDATE users SET pw=?, session_ver=session_ver+1 WHERE id=?", (h, u["id"]))
        u = db.one(c, "SELECT * FROM users WHERE id=?", u["id"])
    if u["totp_on"]:
        return go(request, "/login", "Password saved. Sign in with it and your code")
    r = go(request, "/", "You're in. This is where you request time off")
    set_session(r, u)
    return r


@app.get("/google")
def google(request: Request, next: str = "/"):
    if not (env("GOOGLE_CLIENT_ID") and notify.base()):
        raise Problem("Google sign-in isn't set up.")
    state = secrets.token_urlsafe(24)
    r = RedirectResponse("https://accounts.google.com/o/oauth2/v2/auth?" + urlencode(dict(
        client_id=env("GOOGLE_CLIENT_ID"), redirect_uri=notify.base() + "/google/callback", response_type="code",
        scope="openid email", state=state, prompt="select_account")), 303)
    r.set_cookie("oauth", auth.sign("oauth", {"s": state, "n": safe(next)}), max_age=600, httponly=True, samesite="lax", secure=notify.base().startswith("https"))
    return r


@app.get("/google/callback")
def google_back(request: Request, code: str = "", state: str = "", c=Depends(conn)):
    d = auth.unsign("oauth", request.cookies.get("oauth"), 1)
    if not d or not code or not secrets.compare_digest(d["s"].encode(), state.encode()):
        raise Problem("Google sign-in didn't finish. Try again.")
    try:
        t = httpx.post("https://oauth2.googleapis.com/token", data=dict(code=code, client_id=env("GOOGLE_CLIENT_ID"), client_secret=env("GOOGLE_CLIENT_SECRET", ""),
                       redirect_uri=notify.base() + "/google/callback", grant_type="authorization_code"), timeout=15).raise_for_status().json()
        info = httpx.get("https://openidconnect.googleapis.com/v1/userinfo", headers={"Authorization": f"Bearer {t['access_token']}"}, timeout=15).raise_for_status().json()
    except (httpx.HTTPError, KeyError, ValueError):
        raise Problem("Google didn't confirm the sign-in. Try again.")
    u = info.get("email_verified") is True and db.one(c, "SELECT * FROM users WHERE email=? AND active=1", info.get("email", ""))
    if not u:
        raise Problem("That Google account isn't on the staff list. Ask an admin to add its email address.")
    r = RedirectResponse(d["n"], 303)
    set_session(r, u)
    r.delete_cookie("oauth")
    return r


app.include_router(staff.r)
app.include_router(admin.r)
app.include_router(agents.r)
app.add_middleware(agents.Gate)
