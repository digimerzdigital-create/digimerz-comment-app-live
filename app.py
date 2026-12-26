"""DIGIMERZ | Media & Technologies: auto DMs and comment replies for Instagram + Facebook Pages.
Many clients, each with their own login and connected Pages. Uses Meta's official API.

Run:             python app.py
Password reset:  python app.py reset someone@example.com
"""
import base64, csv, hashlib, hmac, io, json, os, random, re, secrets, sqlite3, sys, threading, time, webbrowser
from concurrent.futures import ThreadPoolExecutor
from functools import wraps
from urllib.parse import urlencode
import requests
from cryptography.fernet import Fernet
from dotenv import load_dotenv
from flask import Flask, Response, abort, flash, g, redirect, render_template, request, session
from werkzeug.security import check_password_hash, generate_password_hash

HERE = os.path.dirname(os.path.abspath(__file__))
load_dotenv(os.path.join(HERE, ".env"))
env = lambda k, d="": os.getenv(k, d).strip() or d

DATA = env("DATA_DIR", os.path.join(HERE, "data"))
os.makedirs(DATA, exist_ok=True)
DB = os.path.join(DATA, "digimerg.db")
PORT = int(env("PORT", "8000"))
PUBLIC_URL = env("PUBLIC_URL", f"http://localhost:{PORT}").rstrip("/")
ADMIN_EMAIL = env("ADMIN_EMAIL", "admin@example.com").lower()
APP_NAME = env("APP_NAME", "DIGIMERZ | Media & Technologies")
WHATSAPP = re.sub(r"\D", "", env("CONTACT_WHATSAPP"))
COMPANY, CONTACT = env("COMPANY_NAME", APP_NAME), env("CONTACT_EMAIL", ADMIN_EMAIL)
APP_ID, APP_SECRET, VERIFY_TOKEN = env("META_APP_ID"), env("META_APP_SECRET"), env("VERIFY_TOKEN")
CONFIG_ID, VERSION = env("META_CONFIG_ID"), env("GRAPH_VERSION", "v25.0")
API = f"https://graph.facebook.com/{VERSION}"
SCOPES = env("META_SCOPES", "pages_show_list,pages_messaging,pages_manage_metadata,pages_read_engagement,"
             "pages_read_user_content,pages_manage_engagement,instagram_basic,instagram_manage_messages,"
             "instagram_manage_comments")
META_READY = bool(APP_ID and APP_SECRET)
DRY_RUN = env("DRY_RUN", "true").lower() != "false" or not META_READY
COOLDOWN = int(env("COOLDOWN_MINUTES", "60")) * 60
DAILY_CAP = int(env("DAILY_CAP", "500"))
KEEP_DAYS = int(env("KEEP_DAYS", "90"))
STOP_WORDS = {"stop", "unsubscribe", "band karo", "बंद करो"}
START_WORDS = {"start", "subscribe"}
DONE_WORDS = {"done", "followed", "following", "i followed", "yes", "ok", "ho gaya", "kar diya"}
SOURCES = ("comment", "dm", "story", "mention")
FOLLOW_TEXT = "Follow us first, then tap the button below and I'll send it over."
ASK_TEXT = {"email": "Reply with your email address and I'll send it over.",
            "phone": "Reply with your phone number and I'll send it over."}
RULE_EXTRAS = ("button_text", "button_url", "follow_text", "ask", "ask_text")


def secret_key():
    path = os.path.join(DATA, "secret.key")
    if not os.path.exists(path):
        with os.fdopen(os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600), "wb") as f:
            f.write(Fernet.generate_key())
    with open(path, "rb") as f:
        return f.read()


KEY = secret_key()
BOX = Fernet(KEY)                       # encrypts Meta tokens in the database
app = Flask(__name__)
app.secret_key = hashlib.sha256(b"session" + KEY).digest()
app.config.update(MAX_CONTENT_LENGTH=1024 * 1024, SESSION_COOKIE_SAMESITE="Lax", SESSION_COOKIE_HTTPONLY=True,
                  SESSION_COOKIE_SECURE=PUBLIC_URL.startswith("https://"), PERMANENT_SESSION_LIFETIME=14 * 86400)
app.jinja_env.filters["when"] = lambda t: time.strftime("%d %b, %H:%M", time.localtime(t))


# ---------- database ----------
def db():
    c = sqlite3.connect(DB, timeout=15, isolation_level=None)
    c.row_factory = sqlite3.Row
    c.execute("PRAGMA foreign_keys=ON")
    return c


def q(sql, args=()):
    c = db()
    try:
        return c.execute(sql, args).fetchall()
    finally:
        c.close()


def one(sql, args=()):
    return next(iter(q(sql, args)), None)


def init_db():
    c = db()
    c.executescript("""
    PRAGMA journal_mode=WAL;
    CREATE TABLE IF NOT EXISTS users(id INTEGER PRIMARY KEY, email TEXT UNIQUE NOT NULL, name TEXT NOT NULL,
      pw TEXT DEFAULT '', role TEXT DEFAULT 'client', active INTEGER DEFAULT 1,
      link_hash TEXT DEFAULT '', link_until REAL DEFAULT 0);
    CREATE TABLE IF NOT EXISTS pages(id INTEGER PRIMARY KEY, user_id INTEGER NOT NULL REFERENCES users ON DELETE CASCADE,
      page_id TEXT UNIQUE NOT NULL, name TEXT, ig_id TEXT DEFAULT '', ig_name TEXT DEFAULT '', token TEXT DEFAULT '',
      fb_user TEXT DEFAULT '', paused INTEGER DEFAULT 0, broken INTEGER DEFAULT 0, demo INTEGER DEFAULT 0);
    CREATE TABLE IF NOT EXISTS rules(id INTEGER PRIMARY KEY, page INTEGER NOT NULL REFERENCES pages ON DELETE CASCADE,
      name TEXT, platform TEXT, source TEXT, keywords TEXT, post_id TEXT, reply TEXT, comment_reply TEXT,
      active INTEGER DEFAULT 1);
    CREATE TABLE IF NOT EXISTS jobs(event_id TEXT PRIMARY KEY, page INTEGER NOT NULL REFERENCES pages ON DELETE CASCADE,
      payload TEXT, attempts INTEGER DEFAULT 0, next_at REAL, done INTEGER DEFAULT 0);
    CREATE TABLE IF NOT EXISTS log(id INTEGER PRIMARY KEY, page INTEGER NOT NULL REFERENCES pages ON DELETE CASCADE,
      at REAL, platform TEXT, source TEXT, user_id TEXT, incoming TEXT, rule_id INTEGER, rule TEXT, status TEXT, detail TEXT);
    CREATE INDEX IF NOT EXISTS log_page ON log(page, at);
    CREATE TABLE IF NOT EXISTS optout(page INTEGER NOT NULL REFERENCES pages ON DELETE CASCADE, platform TEXT,
      user_id TEXT, PRIMARY KEY(page, platform, user_id));
    CREATE TABLE IF NOT EXISTS waiting(page INTEGER NOT NULL REFERENCES pages ON DELETE CASCADE, platform TEXT,
      user_id TEXT, rule INTEGER, kind TEXT, at REAL, PRIMARY KEY(page, platform, user_id));
    CREATE TABLE IF NOT EXISTS contacts(id INTEGER PRIMARY KEY, page INTEGER NOT NULL REFERENCES pages ON DELETE CASCADE,
      platform TEXT, user_id TEXT, name TEXT DEFAULT '', email TEXT DEFAULT '', phone TEXT DEFAULT '',
      first_at REAL, last_at REAL, UNIQUE(page, platform, user_id));
    CREATE TABLE IF NOT EXISTS pending(user_id INTEGER PRIMARY KEY REFERENCES users ON DELETE CASCADE, data TEXT, at REAL);
    CREATE TABLE IF NOT EXISTS attempts(who TEXT, at REAL);
    """)
    have = [r["name"] for r in c.execute("PRAGMA table_info(rules)")]
    for col in RULE_EXTRAS:
        if col not in have:
            c.execute(f"ALTER TABLE rules ADD COLUMN {col} TEXT DEFAULT ''")
    if "follow" not in have:
        c.execute("ALTER TABLE rules ADD COLUMN follow INTEGER DEFAULT 0")
    c.close()
    if not one("SELECT 1 FROM users WHERE role='admin'"):
        q("INSERT INTO users(email,name,role) VALUES(?,?,'admin')", (ADMIN_EMAIL, "Admin"))
    elif env("ADMIN_EMAIL") and not one("SELECT 1 FROM users WHERE email=?", (ADMIN_EMAIL,)):
        # ADMIN_EMAIL was changed in .env: the admin keeps the same password.
        q("UPDATE users SET email=? WHERE id=(SELECT MIN(id) FROM users WHERE role='admin')", (ADMIN_EMAIL,))


def password_link(uid):
    token = secrets.token_urlsafe(32)
    q("UPDATE users SET link_hash=?, link_until=? WHERE id=?",
      (hashlib.sha256(token.encode()).hexdigest(), time.time() + 7 * 86400, uid))
    return f"{PUBLIC_URL}/set-password/{token}"


# ---------- matching ----------
def split_keywords(s):
    return [k.strip().casefold() for k in re.split(r"[,\n]", s or "") if k.strip()]


def variants(s):
    return [x.strip() for x in (s or "").splitlines() if x.strip()]


def find_rule(page, platform, source, text, post_id=""):
    """First active match wins. Keyword rules are tried before catch-all rules."""
    text = text.casefold()
    rules = [r for r in q("""SELECT * FROM rules WHERE page=? AND active=1 AND platform IN (?, 'both')
                             AND source=? ORDER BY id""", (page, platform, source))
             if not r["post_id"] or r["post_id"] == post_id]
    for r in rules:
        if any(re.search(rf"(?<!\w){re.escape(k)}(?!\w)", text) for k in split_keywords(r["keywords"])):
            return r
    match = next((r for r in rules if not split_keywords(r["keywords"])), None)
    if not match and source == "story":        # no story rule: treat it as a normal DM
        return find_rule(page, platform, "dm", text)
    return match


# ---------- reading Meta's webhooks ----------
def parse(body):
    platform = {"instagram": "instagram", "page": "facebook"}.get(body.get("object"))
    if not platform:
        return
    column = "ig_id" if platform == "instagram" else "page_id"
    for entry in body.get("entry", []):
        page = one(f"""SELECT p.* FROM pages p JOIN users u ON u.id=p.user_id
                       WHERE p.{column}=? AND p.{column}<>'' AND u.active=1""", (str(entry.get("id")),))
        if not page:
            continue
        own = {page["page_id"], page["ig_id"]}
        base = dict(page=page["id"], platform=platform)
        for m in entry.get("messaging", []):
            msg, user = m.get("message") or {}, str((m.get("sender") or {}).get("id", ""))
            tap = m.get("postback") or {}
            if not user or user in own:
                continue
            if tap.get("payload"):
                yield dict(base, id=str(tap.get("mid") or f"{user}-{m.get('timestamp')}"), source="button", user=user,
                           text=tap.get("title") or "Button", payload=tap["payload"], post="")
                continue
            if msg.get("is_echo") or not msg.get("mid"):
                continue
            mention = any(a.get("type") == "story_mention" for a in msg.get("attachments") or [])
            if mention:
                source, text = "mention", "Mentioned you in a story"
            else:
                source, text = "story" if (msg.get("reply_to") or {}).get("story") else "dm", msg.get("text")
            if text:
                yield dict(base, id=msg["mid"], source=source, user=user, text=text, post="")
        for ch in entry.get("changes", []):
            v = ch.get("value") or {}
            user = str((v.get("from") or {}).get("id", ""))
            if platform == "instagram" and ch.get("field") == "comments":
                cid, text, post_id = v.get("id"), v.get("text"), (v.get("media") or {}).get("id", "")
            elif (platform == "facebook" and ch.get("field") == "feed"
                  and v.get("item") == "comment" and v.get("verb") == "add"):
                cid, text, post_id = v.get("comment_id"), v.get("message"), v.get("post_id", "")
            else:
                continue
            if cid and text and user not in own:
                who = v.get("from") or {}
                yield dict(base, id=str(cid), source="comment", user=user, text=text, post=str(post_id),
                           name=who.get("username") or who.get("name") or "")


# ---------- talking to Meta ----------
class Retry(Exception):
    pass


class MetaError(Exception):
    pass


def proof(token):
    return hmac.new(APP_SECRET.encode(), token.encode(), hashlib.sha256).hexdigest()


def graph(method, path, token, **params):
    """Setup calls (connect, subscribe, disconnect)."""
    try:
        r = requests.request(method, f"{API}/{path}", params={**params, "appsecret_proof": proof(token)},
                             headers={"Authorization": f"Bearer {token}"}, timeout=20)
        body = r.json()
    except (requests.RequestException, ValueError):
        raise MetaError("Could not reach Meta. Try again in a minute.")
    if not r.ok:
        raise MetaError(body.get("error", {}).get("message", f"HTTP {r.status_code}"))
    return body


def post(page, path, data):
    if DRY_RUN or page["demo"]:
        return "test", "nothing was sent", {}
    if page["broken"] or not page["token"]:
        return "failed", "Page needs to be reconnected", {}
    token = BOX.decrypt(page["token"].encode()).decode()
    try:
        r = requests.post(f"{API}/{path}", params={"appsecret_proof": proof(token)}, json=data,
                          headers={"Authorization": f"Bearer {token}"}, timeout=20)
    except requests.ConnectTimeout:
        raise Retry("Could not connect to Meta")
    except requests.RequestException as e:
        # It may have been delivered, so never risk a duplicate.
        return "failed", f"No answer from Meta ({type(e).__name__}); not retried", {}
    if r.ok:
        try:
            return "sent", "", r.json()
        except ValueError:
            return "sent", "", {}
    try:
        err = r.json().get("error", {})
    except ValueError:
        err = {}
    msg = err.get("message") or f"HTTP {r.status_code}"
    if err.get("code") == 190:
        q("UPDATE pages SET broken=1 WHERE id=?", (page["id"],))
    elif r.status_code == 429 or err.get("is_transient") or err.get("code") in (4, 32, 613):
        raise Retry(msg)
    return "failed", msg, {}


def with_button(text, button):
    return {"attachment": {"type": "template",
                           "payload": {"template_type": "button", "text": text, "buttons": [button]}}}


def is_following(page, ev):
    """True or False, or None when Meta will not say (the person has not messaged the account yet)."""
    if DRY_RUN or page["demo"]:
        return True
    try:
        token = BOX.decrypt(page["token"].encode()).decode()
        return graph("GET", ev["user"], token, fields="is_user_follow_business").get("is_user_follow_business")
    except (MetaError, ValueError):
        return None


def next_message(page, ev, rule):
    """Returns (label, message, what we now wait for). Order: follow check, question, then the real DM."""
    if rule["follow"] and ev["platform"] == "instagram" and ev["stage"] != "final":
        # Commenters cannot be checked until they message or tap, so they always get the request first.
        ok = is_following(page, ev) if ev["source"] != "comment" else None
        if ok is None and ev["stage"] == "check":
            if ev["source"] == "button":
                return "Follow check", {"text": "Please type DONE here so I can check."}, "follow"
            ok = True   # Meta still will not say: do not leave the person stuck
        if not ok:
            text = (rule["follow_text"] or FOLLOW_TEXT)
            if ev["stage"] == "check":
                text = "I can't see your follow yet. " + text
            return "Follow request", with_button(text[:640], {
                "type": "postback", "title": "I'm following", "payload": f"F:{rule['id']}"}), "follow"
    if rule["ask"] and ev["stage"] != "final":
        c = one("SELECT * FROM contacts WHERE page=? AND platform=? AND user_id=?", (page["id"], ev["platform"], ev["user"]))
        if not c or not c[rule["ask"]]:
            return "Question", {"text": rule["ask_text"] or ASK_TEXT[rule["ask"]]}, rule["ask"]
    if rule["button_url"]:
        return "DM", with_button(rule["reply"], {"type": "web_url", "title": rule["button_text"], "url": rule["button_url"]}), None
    return "DM", {"text": rule["reply"]}, None


def send_dm(page, ev, rule):
    label, message, wait = next_message(page, ev, rule)
    if ev["source"] == "comment":
        data = {"recipient": {"comment_id": ev["id"]}}
    else:
        data = {"recipient": {"id": ev["user"]}, "messaging_type": "RESPONSE"}
    status, detail, body = post(page, f"{page['page_id']}/messages", {**data, "message": message})
    if status in ("sent", "test"):
        for user in {ev["user"], str(body.get("recipient_id") or "")} - {""}:
            q("DELETE FROM waiting WHERE page=? AND platform=? AND user_id=?", (page["id"], ev["platform"], user))
            if wait:
                q("INSERT INTO waiting VALUES(?,?,?,?,?,?)", (page["id"], ev["platform"], user, rule["id"], wait, time.time()))
    return label, status, detail


def send_comment(page, ev, rule):
    edge = "replies" if ev["platform"] == "instagram" else "comments"
    status, detail, _ = post(page, f"{ev['id']}/{edge}", {"message": random.choice(variants(rule["comment_reply"]))})
    return "Comment reply", status, detail


# ---------- handling one comment or DM ----------
def find_answer(kind, text):
    if kind == "email":
        m = re.search(r"[\w.+-]+@[\w-]+(?:\.[\w-]+)+", text)
        return m[0].lower() if m else ""
    m = re.search(r"\+?\d[\d\s().-]{8,18}\d", text)
    digits = re.sub(r"[^\d+]", "", m[0]) if m else ""
    return digits if 10 <= len(digits.lstrip("+")) <= 15 else ""


def handle(ev, last_try=False):
    pid = ev["page"]
    page = one("SELECT p.*, u.active FROM pages p JOIN users u ON u.id=p.user_id WHERE p.id=?", (pid,))
    if not page or not page["active"]:
        return

    def log(status, detail="", rule=None):
        q("""INSERT INTO log(page,at,platform,source,user_id,incoming,rule_id,rule,status,detail)
             VALUES(?,?,?,?,?,?,?,?,?,?)""",
          (pid, time.time(), ev["platform"], ev["source"], ev["user"], ev["text"][:500],
           rule["id"] if rule else None, rule["name"] if rule else "", status, detail))

    now, who = time.time(), (pid, ev["platform"], ev["user"])
    typed = ev["source"] in ("dm", "story")
    word = ev["text"].strip().casefold().rstrip(".!")
    if typed and word in STOP_WORDS:
        q("INSERT OR IGNORE INTO optout VALUES(?,?,?)", who)
        q("DELETE FROM waiting WHERE page=? AND platform=? AND user_id=?", who)
        return log("opted out", "No more automatic replies to this person")
    if typed and word in START_WORDS:
        q("DELETE FROM optout WHERE page=? AND platform=? AND user_id=?", who)
    if page["paused"]:
        return log("skipped", "Replies are paused")
    if one("SELECT 1 FROM optout WHERE page=? AND platform=? AND user_id=?", who):
        return log("skipped", "Person opted out")
    if ev["user"]:
        q("""INSERT INTO contacts(page,platform,user_id,name,first_at,last_at) VALUES(?,?,?,?,?,?)
             ON CONFLICT(page,platform,user_id) DO UPDATE SET last_at=excluded.last_at,
             name=CASE WHEN excluded.name<>'' THEN excluded.name ELSE name END""", (*who, ev.get("name", ""), now, now))

    # A retry carries on with the same rule and only does what is still left.
    done, retrying = ev.setdefault("done", []), "rule" in ev
    by_id = lambda rid: one("SELECT * FROM rules WHERE id=? AND page=? AND active=1", (rid, pid))
    rule = None
    if retrying:
        rule = by_id(ev["rule"])
    elif ev["source"] == "button":
        if re.fullmatch(r"F:\d+", ev.get("payload", "")):
            rule, ev["stage"] = by_id(int(ev["payload"][2:])), "check"
    else:
        w = one("SELECT * FROM waiting WHERE page=? AND platform=? AND user_id=? AND at>?", (*who, now - 86400)) if typed else None
        if w and w["kind"] == "follow" and word in DONE_WORDS:
            rule, ev["stage"] = by_id(w["rule"]), "check"
        elif w and w["kind"] in ASK_TEXT and (answer := find_answer(w["kind"], ev["text"])):
            q(f"UPDATE contacts SET {w['kind']}=? WHERE page=? AND platform=? AND user_id=?", (answer, *who))
            rule, ev["stage"] = by_id(w["rule"]), "final"
        rule = rule or find_rule(pid, ev["platform"], ev["source"], ev["text"], ev["post"])
    if not rule:
        return log("no match")
    ev.setdefault("stage", "start")
    if not retrying and ev["user"] and ev["stage"] != "final":
        # Someone part-way through a flow is blocked only if they already got the real DM.
        only = " AND detail LIKE 'DM%'" if ev["stage"] == "check" else ""
        if one(f"""SELECT 1 FROM log WHERE page=? AND platform=? AND user_id=? AND rule_id=?
                   AND status IN ('sent','test') AND at>?{only}""", (*who, rule["id"], now - COOLDOWN)):
            return log("skipped", "Same person got this reply recently", rule)
    ev["rule"] = rule["id"]
    actions = []
    if ev["source"] == "comment" and variants(rule["comment_reply"]):
        actions.append(("comment", send_comment))
    if rule["reply"]:
        actions.append(("dm", send_dm))
    waiting = None
    for key, action in actions:
        if key in done:
            continue
        if one("SELECT COUNT(*) n FROM log WHERE page=? AND status='sent' AND at>?", (pid, now - 86400))["n"] >= DAILY_CAP:
            return log("skipped", "Daily limit reached", rule)
        try:
            label, status, detail = action(page, ev, rule)
        except Retry as e:
            if not last_try:
                waiting = e
                continue
            label, status, detail = "Comment reply" if key == "comment" else "DM", "failed", f"gave up after retries: {e}"
        done.append(key)
        log(status, f"{label}: {detail}" if detail else label, rule)
    if waiting:
        raise waiting


def run_page_jobs(jobs):
    for j in jobs:
        n, ev = j["attempts"] + 1, json.loads(j["payload"])
        try:
            handle(ev, last_try=n >= 4)
        except Retry:
            q("UPDATE jobs SET attempts=?, next_at=?, payload=? WHERE event_id=?",
              (n, time.time() + 30 * 4 ** (n - 1), json.dumps(ev), j["event_id"]))
            continue
        except Exception:
            app.logger.exception("Job failed")
        q("UPDATE jobs SET done=1, attempts=? WHERE event_id=?", (n, j["event_id"]))


POOL = ThreadPoolExecutor(8)


def run_due_jobs():
    """Pages run side by side; jobs of one Page run in order."""
    by_page = {}
    for j in q("SELECT * FROM jobs WHERE done=0 AND next_at<=? ORDER BY next_at LIMIT 200", (time.time(),)):
        by_page.setdefault(j["page"], []).append(j)
    list(POOL.map(run_page_jobs, by_page.values()))


def clean_up():
    now = time.time()
    q("DELETE FROM log WHERE at<?", (now - KEEP_DAYS * 86400,))
    q("DELETE FROM jobs WHERE done=1 AND next_at<?", (now - 8 * 86400,))
    q("DELETE FROM waiting WHERE at<?", (now - 86400,))
    q("DELETE FROM contacts WHERE email='' AND phone='' AND last_at<?", (now - KEEP_DAYS * 86400,))
    q("DELETE FROM pending WHERE at<?", (now - 3600,))
    q("DELETE FROM attempts WHERE at<?", (now - 3600,))


def worker():
    cleaned = 0
    while True:
        try:
            run_due_jobs()
            if time.time() - cleaned > 3600:
                clean_up()
                cleaned = time.time()
        except Exception:
            app.logger.exception("Worker error")
        time.sleep(1)


# ---------- endpoints Meta calls ----------
@app.get("/webhook")
def verify():
    a = request.args
    if VERIFY_TOKEN and a.get("hub.mode") == "subscribe" and hmac.compare_digest(
            a.get("hub.verify_token", "").encode(), VERIFY_TOKEN.encode()):
        return Response(a.get("hub.challenge", ""), mimetype="text/plain")
    abort(403)


@app.post("/webhook")
def webhook():
    raw = request.get_data()
    good = "sha256=" + hmac.new(APP_SECRET.encode(), raw, hashlib.sha256).hexdigest()
    if not APP_SECRET or not hmac.compare_digest(good.encode(), request.headers.get("X-Hub-Signature-256", "").encode()):
        abort(403)
    for ev in parse(json.loads(raw)):
        # The primary key drops events that Meta delivers twice.
        q("INSERT OR IGNORE INTO jobs(event_id,page,payload,next_at) VALUES(?,?,?,?)",
          (f"{ev['platform']}:{ev['id']}", ev["page"], json.dumps(ev), time.time()))
    return "ok"


def signed_user():
    try:
        sig, payload = request.form["signed_request"].split(".", 1)
        unb64 = lambda s: base64.urlsafe_b64decode(s + "=" * (-len(s) % 4))
        good = hmac.new(APP_SECRET.encode(), payload.encode(), hashlib.sha256).digest()
        if APP_SECRET and hmac.compare_digest(unb64(sig), good):
            return str(json.loads(unb64(payload))["user_id"])
    except (KeyError, ValueError, TypeError):
        pass
    abort(400)


@app.post("/meta/deauthorize")
def deauthorize():
    q("UPDATE pages SET token='', broken=1 WHERE fb_user=? AND fb_user<>''", (signed_user(),))
    return "ok"


@app.post("/meta/data-deletion")
def data_deletion():
    q("DELETE FROM pages WHERE fb_user=? AND fb_user<>''", (signed_user(),))
    code = secrets.token_hex(8)
    return {"url": f"{PUBLIC_URL}/data-deletion?code={code}", "confirmation_code": code}


@app.get("/data-deletion")
def deletion_info():
    return render_template("legal.html", kind="deletion", company=COMPANY, contact=CONTACT, days=KEEP_DAYS,
                           code=re.sub(r"[^0-9a-f]", "", request.args.get("code", ""))[:16])


@app.get("/privacy")
def privacy():
    return render_template("legal.html", kind="privacy", company=COMPANY, contact=CONTACT, days=KEEP_DAYS)


# ---------- login ----------
PUBLIC = {"verify", "webhook", "deauthorize", "data_deletion", "deletion_info", "privacy", "login", "login_post",
          "set_password", "set_password_post", "static", "home"}
META_POSTS = {"webhook", "deauthorize", "data_deletion"}


@app.before_request
def guard():
    g.user = g.owner = None
    if request.endpoint in META_POSTS:
        return
    if "csrf" not in session:
        session["csrf"] = secrets.token_urlsafe(24)
    if request.method == "POST" and not hmac.compare_digest(
            request.form.get("csrf", "").encode(), session["csrf"].encode()):
        abort(400, "This page expired. Go back, refresh, and try again.")
    u = one("SELECT * FROM users WHERE id=? AND active=1", (session.get("uid", 0),))
    # The stamp changes with the password, so a reset signs out old sessions.
    if u and u["pw"] and hmac.compare_digest(session.get("stamp", ""), stamp(u)):
        g.user = g.owner = u
        if u["role"] == "admin" and session.get("view"):
            g.owner = one("SELECT * FROM users WHERE id=?", (session["view"],)) or u
    elif request.endpoint not in PUBLIC and request.endpoint:
        return redirect("/login")


@app.after_request
def headers(r):
    r.headers["X-Frame-Options"] = "DENY"
    r.headers["X-Content-Type-Options"] = "nosniff"
    r.headers["Referrer-Policy"] = "no-referrer"
    if request.endpoint not in ("static", None):
        r.headers["Cache-Control"] = "no-store"
    return r


@app.context_processor
def shared():
    return dict(user=g.get("user"), owner=g.get("owner"), csrf=session.get("csrf", ""), app_name=APP_NAME, dry=DRY_RUN, meta=META_READY)


def stamp(u):
    return hashlib.sha256(u["pw"].encode()).hexdigest()[:20]


def sign_in(u):
    session.clear()
    session.update(uid=u["id"], stamp=stamp(u), csrf=secrets.token_urlsafe(24))
    session.permanent = True


DUMMY = generate_password_hash(secrets.token_hex(8))


@app.get("/login")
def login():
    return redirect("/") if g.user else render_template("auth.html", mode="login")


@app.post("/login")
def login_post():
    email = request.form.get("email", "").strip().lower()
    keys = ("e:" + email, "i:" + (request.remote_addr or ""))
    since = time.time() - 900
    tries = [one("SELECT COUNT(*) n FROM attempts WHERE who=? AND at>?", (k, since))["n"] for k in keys]
    if tries[0] >= 8 or tries[1] >= 40:
        flash("Too many tries. Wait 15 minutes and try again.")
        return redirect("/login")
    u = one("SELECT * FROM users WHERE email=? AND active=1", (email,))
    ok = check_password_hash(u["pw"] if u and u["pw"] else DUMMY, request.form.get("password", ""))
    if not (u and u["pw"] and ok):
        for k in keys:
            q("INSERT INTO attempts VALUES(?,?)", (k, time.time()))
        flash("Wrong email or password.")
        return redirect("/login")
    sign_in(u)
    return redirect("/")


@app.post("/logout")
def logout():
    session.clear()
    return redirect("/login")


def link_user(token):
    return one("SELECT * FROM users WHERE link_hash=? AND link_until>? AND active=1",
               (hashlib.sha256(token.encode()).hexdigest(), time.time()))


@app.get("/set-password/<token>")
def set_password(token):
    return render_template("auth.html", mode="set", who=link_user(token))


@app.post("/set-password/<token>")
def set_password_post(token):
    u, pw = link_user(token), request.form.get("password", "")
    if not u:
        return redirect(request.path)
    if len(pw) < 10:
        flash("Use at least 10 characters.")
        return redirect(request.path)
    q("UPDATE users SET pw=?, link_hash='', link_until=0 WHERE id=?", (generate_password_hash(pw), u["id"]))
    sign_in(one("SELECT * FROM users WHERE id=?", (u["id"],)))
    return redirect("/")


# ---------- admin ----------
def admin_only(f):
    @wraps(f)
    def inner(*a, **k):
        if g.user["role"] != "admin":
            abort(404)
        return f(*a, **k)
    return inner


@app.get("/admin")
@admin_only
def admin():
    clients = q("""SELECT u.*, (SELECT COUNT(*) FROM pages p WHERE p.user_id=u.id) pages,
        (SELECT COUNT(*) FROM log l JOIN pages p ON p.id=l.page WHERE p.user_id=u.id AND l.status='sent' AND l.at>?) sent
        FROM users u WHERE role='client' ORDER BY name""", (time.time() - 30 * 86400,))
    return render_template("admin.html", clients=clients, link=session.pop("link", None))


@app.post("/admin/clients")
@admin_only
def add_client():
    name, email = request.form.get("name", "").strip(), request.form.get("email", "").strip().lower()
    if not name or not re.fullmatch(r"[^@\s]+@[^@\s]+\.[^@\s]+", email):
        flash("Add a name and a valid email.")
    elif one("SELECT 1 FROM users WHERE email=?", (email,)):
        flash("That email already has an account.")
    else:
        q("INSERT INTO users(email,name) VALUES(?,?)", (email, name[:80]))
        session["link"] = [name, password_link(one("SELECT id FROM users WHERE email=?", (email,))["id"])]
    return redirect("/admin")


@app.post("/admin/clients/<int:uid>/<action>")
@admin_only
def client_action(uid, action):
    u = one("SELECT * FROM users WHERE id=? AND role='client'", (uid,)) or abort(404)
    if action == "open":
        session["view"] = uid
        return redirect("/")
    if action == "link":
        session["link"] = [u["name"], password_link(uid)]
    elif action == "toggle":
        q("UPDATE users SET active=1-active WHERE id=?", (uid,))
    elif action == "delete":
        for p in q("SELECT * FROM pages WHERE user_id=?", (uid,)):
            unsubscribe(p)
        q("DELETE FROM users WHERE id=?", (uid,))
        flash(f"{u['name']} and all their data were deleted.")
    else:
        abort(404)
    return redirect("/admin")


@app.post("/admin/back")
@admin_only
def admin_back():
    session.pop("view", None)
    return redirect("/admin")


# ---------- connecting a Page ----------
@app.get("/")
def home():
    if not g.user:
        return render_template("landing.html", contact=CONTACT, whatsapp=WHATSAPP, company=COMPANY)
    if g.user["role"] == "admin" and not session.get("view") and not request.args.get("mine"):
        return redirect("/admin")
    return render_template("pages.html", pages=q(
        """SELECT p.*, (SELECT COUNT(*) FROM rules r WHERE r.page=p.id AND active=1) rules,
           (SELECT COUNT(*) FROM log l WHERE l.page=p.id AND l.status='sent' AND l.at>?) sent
           FROM pages p WHERE user_id=? ORDER BY name""", (time.time() - 30 * 86400, g.owner["id"])))


@app.post("/connect")
def connect():
    if not META_READY:
        n = secrets.token_hex(4)
        q("INSERT INTO pages(user_id,page_id,name,ig_id,ig_name,demo) VALUES(?,?,?,?,?,1)",
          (g.owner["id"], f"demo-{n}", "Demo Page", f"demo-ig-{n}", "demo_account"))
        return redirect("/?mine=1")
    session["state"], session["connect_for"] = secrets.token_urlsafe(24), g.owner["id"]
    args = dict(client_id=APP_ID, redirect_uri=f"{PUBLIC_URL}/connect/callback", state=session["state"], response_type="code")
    args.update({"config_id": CONFIG_ID} if CONFIG_ID else {"scope": SCOPES})
    return redirect(f"https://www.facebook.com/{VERSION}/dialog/oauth?{urlencode(args)}")


@app.get("/connect/callback")
def connect_callback():
    state, owner = session.pop("state", ""), session.pop("connect_for", None)
    if not state or not hmac.compare_digest(state.encode(), request.args.get("state", "").encode()) or owner != g.owner["id"]:
        abort(400, "This connection link expired. Go back and press Connect again.")
    if not request.args.get("code"):
        flash("Facebook was not connected because the request was cancelled.")
        return redirect("/?mine=1")
    try:
        def token_call(**p):
            r = requests.get(f"{API}/oauth/access_token", timeout=20,
                             params=dict(client_id=APP_ID, client_secret=APP_SECRET, **p))
            if not r.ok:
                raise MetaError("Facebook did not accept the login. Press Connect to try again.")
            return r.json()["access_token"]
        token = token_call(redirect_uri=f"{PUBLIC_URL}/connect/callback", code=request.args["code"])
        token = token_call(grant_type="fb_exchange_token", fb_exchange_token=token)  # long-lived
        fb_user = str(graph("GET", "me", token, fields="id")["id"])
        found, after = [], {}
        for _ in range(10):
            r = graph("GET", "me/accounts", token, limit=100,
                      fields="id,name,access_token,instagram_business_account{id,username}", **after)
            found += [p for p in r.get("data", []) if p.get("access_token")]
            if not r.get("paging", {}).get("next"):
                break
            after = {"after": r["paging"]["cursors"]["after"]}
    except requests.RequestException:
        flash("Could not reach Meta. Try again in a minute.")
        return redirect("/?mine=1")
    except MetaError as e:
        flash(str(e))
        return redirect("/?mine=1")
    if not found:
        flash("No Facebook Page was shared. Press Connect again and select your Page.")
        return redirect("/?mine=1")
    data = BOX.encrypt(json.dumps({"fb_user": fb_user, "pages": found}).encode()).decode()
    q("INSERT OR REPLACE INTO pending VALUES(?,?,?)", (g.owner["id"], data, time.time()))
    return redirect("/connect/choose")


def pending():
    r = one("SELECT data FROM pending WHERE user_id=? AND at>?", (g.owner["id"], time.time() - 1800))
    return json.loads(BOX.decrypt(r["data"].encode())) if r else None


@app.get("/connect/choose")
def choose():
    p = pending()
    return render_template("choose.html", found=p["pages"]) if p else redirect("/?mine=1")


@app.post("/connect/choose")
def choose_post():
    p, picked = pending(), set(request.form.getlist("page"))
    if not p:
        flash("That took too long. Press Connect again.")
        return redirect("/?mine=1")
    for x in p["pages"]:
        if x["id"] not in picked:
            continue
        old = one("SELECT user_id FROM pages WHERE page_id=?", (x["id"],))
        if old and old["user_id"] != g.owner["id"]:
            flash(f"{x['name']} is already connected to another account here.")
            continue
        try:
            graph("POST", f"{x['id']}/subscribed_apps", x["access_token"], subscribed_fields="messages,messaging_postbacks,feed")
        except MetaError as e:
            flash(f"{x['name']} was not connected: {e}")
            continue
        ig = x.get("instagram_business_account") or {}
        q("""INSERT INTO pages(user_id,page_id,name,ig_id,ig_name,token,fb_user) VALUES(?,?,?,?,?,?,?)
             ON CONFLICT(page_id) DO UPDATE SET name=excluded.name, ig_id=excluded.ig_id, ig_name=excluded.ig_name,
             token=excluded.token, fb_user=excluded.fb_user, broken=0 WHERE user_id=excluded.user_id""",
          (g.owner["id"], x["id"], x["name"], ig.get("id", ""), ig.get("username", ""),
           BOX.encrypt(x["access_token"].encode()).decode(), p["fb_user"]))
        flash(f"{x['name']} is connected." + ("" if ig else " No Instagram professional account is linked to it, so only Facebook will work."))
    q("DELETE FROM pending WHERE user_id=?", (g.owner["id"],))
    return redirect("/?mine=1")


def unsubscribe(p):
    if p["token"] and META_READY:
        try:
            graph("DELETE", f"{p['page_id']}/subscribed_apps", BOX.decrypt(p["token"].encode()).decode())
        except MetaError:
            pass  # the token may already be dead; our copy is deleted anyway


# ---------- one Page: rules and activity ----------
def my_page(pid):
    """Every Page and rule request goes through here, so nobody can reach another client's data."""
    return one("SELECT * FROM pages WHERE id=? AND user_id=?", (pid, g.owner["id"])) or abort(404)


@app.get("/p/<int:pid>")
def page_view(pid):
    page = my_page(pid)
    counts = {r["status"]: r["n"] for r in q(
        "SELECT status, COUNT(*) n FROM log WHERE page=? AND at>? GROUP BY status", (pid, time.time() - 86400))}
    return render_template("page.html", page=page, counts=counts,
                           rules=q("SELECT * FROM rules WHERE page=? ORDER BY id", (pid,)),
                           logs=q("SELECT * FROM log WHERE page=? ORDER BY id DESC LIMIT 50", (pid,)),
                           edit=one("SELECT * FROM rules WHERE id=? AND page=?", (request.args.get("edit", 0, type=int), pid)))


@app.post("/p/<int:pid>/rules")
def save_rule(pid):
    my_page(pid)
    back = redirect(f"/p/{pid}")
    f = {k: request.form.get(k, "").strip() for k in
         ("id", "name", "platform", "source", "keywords", "post_id", "reply", "comment_reply", *RULE_EXTRAS)}
    if f["platform"] not in ("instagram", "facebook", "both") or f["source"] not in SOURCES or f["ask"] not in ("", "email", "phone"):
        abort(400)
    f["follow"] = 1 if request.form.get("follow") else 0
    if f["source"] != "comment":
        f["post_id"] = f["comment_reply"] = ""
    if f["source"] in ("story", "mention"):
        f["platform"] = "instagram"
    if f["source"] == "mention":
        f["keywords"] = ""
    if not f["reply"] and (f["button_text"] or f["button_url"] or f["ask"] or f["follow"]):
        flash("Not saved. Write the DM first. The link button, follow check and question are part of the DM.")
        return back
    if bool(f["button_text"]) != bool(f["button_url"]) or (f["button_url"] and not re.match(r"https://[^\s/]+\.[^\s]+$", f["button_url"])):
        flash("Not saved. A link button needs both a label and a link that starts with https://")
        return back
    if len(f["button_text"]) > 20 or len(f["follow_text"]) > 640 or len(f["ask_text"].encode()) > 1000 or (f["button_url"] and len(f["reply"]) > 640):
        flash("Not saved. Button labels can be up to 20 characters. A DM with a button can be up to 640.")
        return back
    if not f["name"] or not (f["reply"] or variants(f["comment_reply"])):
        flash("Not saved. Add a name and at least one reply. DM rules need a DM text.")
        return back
    if len(f["reply"].encode()) > 1000:
        flash("Not saved. The DM is too long. DMs can be up to 1,000 bytes; Hindi letters and emoji use 3 to 4 each.")
        return back
    vals = tuple(f[k] for k in ("name", "platform", "source", "keywords", "post_id", "reply", "comment_reply", *RULE_EXTRAS, "follow"))
    if f["id"]:
        q("""UPDATE rules SET name=?,platform=?,source=?,keywords=?,post_id=?,reply=?,comment_reply=?,
             button_text=?,button_url=?,follow_text=?,ask=?,ask_text=?,follow=?
             WHERE id=? AND page=?""", (*vals, f["id"], pid))
    else:
        q(f"""INSERT INTO rules(name,platform,source,keywords,post_id,reply,comment_reply,
              {",".join(RULE_EXTRAS)},follow,page) VALUES({",".join("?" * 14)})""", (*vals, pid))
    flash("Rule saved.")
    return back


@app.post("/p/<int:pid>/rules/<int:rid>/<action>")
def rule_action(pid, rid, action):
    my_page(pid)
    if action == "toggle":
        q("UPDATE rules SET active=1-active WHERE id=? AND page=?", (rid, pid))
    elif action == "delete":
        q("DELETE FROM rules WHERE id=? AND page=?", (rid, pid))
    else:
        abort(404)
    return redirect(f"/p/{pid}")


@app.get("/p/<int:pid>/results")
def results(pid):
    page, since = my_page(pid), time.time() - 30 * 86400
    total = one("""SELECT COUNT(*) sent, COUNT(DISTINCT platform || user_id) people FROM log
                   WHERE page=? AND status='sent' AND at>?""", (pid, since))
    leads = one("SELECT SUM(email<>'') emails, SUM(phone<>'') phones FROM contacts WHERE page=?", (pid,))
    by_rule = q("""SELECT rule, COUNT(*) sent, COUNT(DISTINCT platform || user_id) people FROM log
                   WHERE page=? AND status='sent' AND at>? GROUP BY rule_id ORDER BY sent DESC LIMIT 20""", (pid, since))
    return render_template("results.html", page=page, total=total, leads=leads, by_rule=by_rule,
                           contacts=q("SELECT * FROM contacts WHERE page=? ORDER BY last_at DESC LIMIT 200", (pid,)))


@app.get("/p/<int:pid>/contacts.csv")
def contacts_csv(pid):
    my_page(pid)
    safe = lambda s: "'" + s if s[:1] in "=+-@\t\r" and s else s   # stops spreadsheet formulas
    out = io.StringIO()
    w = csv.writer(out)
    w.writerow(["Platform", "Name", "Email", "Phone", "Last seen"])
    for c in q("SELECT * FROM contacts WHERE page=? ORDER BY last_at DESC", (pid,)):
        w.writerow([c["platform"], safe(c["name"]), safe(c["email"]), safe(c["phone"]),
                    time.strftime("%Y-%m-%d %H:%M", time.localtime(c["last_at"]))])
    return Response("\ufeff" + out.getvalue(), mimetype="text/csv",
                    headers={"Content-Disposition": "attachment; filename=contacts.csv"})


@app.post("/p/<int:pid>/contacts/<int:cid>/delete")
def delete_contact(pid, cid):
    my_page(pid)
    c = one("SELECT * FROM contacts WHERE id=? AND page=?", (cid, pid)) or abort(404)
    for table in ("contacts", "waiting", "log"):
        q(f"DELETE FROM {table} WHERE page=? AND platform=? AND user_id=?", (pid, c["platform"], c["user_id"]))
    flash("Contact and their messages were deleted.")
    return redirect(f"/p/{pid}/results")


@app.post("/p/<int:pid>/<action>")
def page_action(pid, action):
    page = my_page(pid)
    if action == "pause":
        q("UPDATE pages SET paused=1-paused WHERE id=?", (pid,))
    elif action == "disconnect":
        unsubscribe(page)
        q("DELETE FROM pages WHERE id=?", (pid,))
        flash(f"{page['name']} was disconnected and its data deleted.")
        return redirect("/?mine=1")
    elif action == "try":
        f = request.form
        r = find_rule(pid, f.get("platform", ""), f.get("source", ""), f.get("text", ""), f.get("post_id", "").strip())
        if r:
            parts = [f"Comment reply: {' / '.join(variants(r['comment_reply']))}"] if variants(r["comment_reply"]) else []
            parts += ["Follow check (Instagram)"] if r["follow"] and f.get("platform") == "instagram" else []
            parts += [f"Asks for {r['ask']}"] if r["ask"] else []
            parts += [f"DM: {r['reply']}"] if r["reply"] else []
            parts += [f"Button: {r['button_text']}"] if r["button_url"] else []
            flash(f"“{r['name']}” would send. " + "  |  ".join(parts))
        else:
            flash("No rule matches, so nothing would be sent.")
    else:
        abort(404)
    return redirect(f"/p/{pid}")


def main():
    init_db()
    if sys.argv[1:2] == ["reset"]:
        u = one("SELECT * FROM users WHERE email=?", (" ".join(sys.argv[2:]).strip().lower(),))
        return print(password_link(u["id"]) if u else "No account with that email.")
    from waitress import serve
    threading.Thread(target=worker, daemon=True).start()
    print(f"{APP_NAME}: {PUBLIC_URL}\nMode: {'TEST, nothing is sent' if DRY_RUN else 'LIVE'}")
    a = one("SELECT * FROM users WHERE role='admin'")
    link = PUBLIC_URL
    if not a["pw"]:
        link = password_link(a["id"])
        print(f"First time? Set the password for {a['email']} here:\n{link}")
    if env("OPEN_BROWSER"):
        threading.Timer(1.5, webbrowser.open, [link]).start()
    proxy = dict(trusted_proxy="*", trusted_proxy_count=1, trusted_proxy_headers={"x-forwarded-for"}) \
        if env("BEHIND_PROXY").lower() == "true" else {}
    serve(app, host=env("HOST", "127.0.0.1"), port=PORT, threads=8, **proxy)


if __name__ == "__main__":
    main()
