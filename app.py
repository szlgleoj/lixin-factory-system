# -*- coding: utf-8 -*-
import os, re, io, csv, json, base64, sqlite3, secrets, urllib.request, uuid, sys, logging, traceback, threading
import time, hmac, ipaddress, zipfile, tempfile
from logging.handlers import RotatingFileHandler
from datetime import date, datetime, timedelta
from functools import wraps
from flask import (Flask, g, request, redirect, url_for, render_template, session,
                   send_from_directory, abort, flash, Response, jsonify)
from werkzeug.security import generate_password_hash, check_password_hash
from werkzeug.exceptions import HTTPException

BASE = os.path.dirname(os.path.abspath(__file__))
try:
    os.chdir(BASE)
except OSError:
    pass
DATA = os.path.join(BASE, "data")
UPLOADS = os.path.join(DATA, "uploads")
for d in ("po", "drawings", "photos"):
    os.makedirs(os.path.join(UPLOADS, d), exist_ok=True)
DB = os.path.join(DATA, "factory.db")
LOG_FILE = os.path.join(DATA, "app.log")
PID_FILE = os.path.join(DATA, "server.pid")
HOST = os.environ.get("HOST", "")  # see bind_host(): default 127.0.0.1, ALLOW_LAN=1 -> 0.0.0.0
PORT = int(os.environ.get("PORT", "5000"))


class _LogStream:
    """File-like stdout/stderr that never raises and works when pythonw sets them to None."""
    encoding = "utf-8"
    errors = "replace"
    def __init__(self, logger, level):
        self.logger = logger
        self.level = level
        self._buf = ""
        self.closed = False
    def write(self, s):
        if not s:
            return 0
        if isinstance(s, bytes):
            s = s.decode("utf-8", "replace")
        self._buf += s
        while "\n" in self._buf:
            line, self._buf = self._buf.split("\n", 1)
            if line.strip():
                try:
                    self.logger.log(self.level, line)
                except Exception:
                    pass
        return len(s)
    def flush(self):
        if self._buf.strip():
            try:
                self.logger.log(self.level, self._buf)
            except Exception:
                pass
            self._buf = ""
    def isatty(self):
        return False
    def reconfigure(self, **kwargs):
        return None
    def fileno(self):
        raise io.UnsupportedOperation("fileno")
    def close(self):
        self.flush()
        self.closed = True
    def writable(self):
        return True
    def readable(self):
        return False
    def seekable(self):
        return False


def configure_logging():
    os.makedirs(DATA, exist_ok=True)
    fmt = logging.Formatter("%(asctime)s [%(levelname)s] %(name)s: %(message)s")
    fh = RotatingFileHandler(LOG_FILE, maxBytes=2_000_000, backupCount=3, encoding="utf-8")
    fh.setFormatter(fmt)
    root = logging.getLogger()
    for h in list(root.handlers):
        root.removeHandler(h)
    root.addHandler(fh)
    root.setLevel(logging.INFO)
    for name in ("waitress", "werkzeug", "flask", "flask.app", "launcher"):
        logging.getLogger(name).setLevel(logging.INFO)
    # pythonw: sys.stdout / sys.stderr are None; writing to them crashes the process.
    # Windows console (cp936): encode Chinese as replacement instead of raising.
    if sys.stdout is None or sys.stderr is None:
        sys.stdout = _LogStream(logging.getLogger("stdout"), logging.INFO)
        sys.stderr = _LogStream(logging.getLogger("stderr"), logging.ERROR)
    else:
        for stream in (sys.stdout, sys.stderr):
            try:
                stream.reconfigure(errors="replace")
            except Exception:
                pass
    def _excepthook(typ, val, tb):
        logging.getLogger("fatal").error("Uncaught exception", exc_info=(typ, val, tb))
        if sys.stderr is not None:          # console run (scripts / start.bat): also show it
            try:
                sys.__excepthook__(typ, val, tb)
            except Exception:
                pass
    sys.excepthook = _excepthook
    def _thread_hook(args):
        logging.getLogger("fatal").error(
            "Uncaught thread exception",
            exc_info=(args.exc_type, args.exc_value, args.exc_traceback),
        )
    try:
        threading.excepthook = _thread_hook
    except Exception:
        pass


configure_logging()

COMPANY = dict(
    name=os.environ.get("FACTORY_NAME") or "深圳市利鑫金属制品有限公司",
    short=os.environ.get("FACTORY_SHORT") or "利鑫金属",
    addr=os.environ.get("FACTORY_ADDR") or "广东省深圳市（请在此填写工厂地址）",
    phone=os.environ.get("FACTORY_PHONE") or "0755-00000000",
)
STATUSES = ["待生产", "生产中", "待发货", "部分出货", "已出货", "已开票"]
LINE_STATUSES = ["待生产", "生产中", "已完成"]
ROLES = {"admin": "管理员", "staff": "员工"}
DEFAULT_PASS = "admin123"
DEFAULT_EDIT_PASS = "123456"
EDIT_PW_TTLS = [
    ("0", "每次编辑/删除操作均需验证"),
    ("300", "验证一次后 5 分钟内免重复输入"),
    ("900", "验证一次后 15 分钟内免重复输入（推荐）"),
    ("1800", "验证一次后 30 分钟内免重复输入"),
    ("3600", "验证一次后 1 小时内免重复输入"),
]
DEFAULT_TAX = float(os.environ.get("TAX_RATE", "0.13"))
IDLE_HOURS = float(os.environ.get("IDLE_TIMEOUT_HOURS", "8") or 8)
MAX_UPLOAD_MB = float(os.environ.get("MAX_UPLOAD_MB", "30") or 30)
LOCK_MAX, LOCK_MINUTES = 5, 15
PW_METHOD = "pbkdf2:sha256:600000"
BACKUP_DIR = os.path.join(DATA, "backups")
BACKUP_KEEP = 30
UPLOAD_EXT = {
    "po": {".pdf", ".png", ".jpg", ".jpeg"},
    "drawings": {".pdf", ".png", ".jpg", ".jpeg", ".dwg", ".dxf", ".step", ".stp", ".xlsx"},
    "photos": {".png", ".jpg", ".jpeg"},
}

app = Flask(__name__)
app.config.update(
    TEMPLATES_AUTO_RELOAD=True,
    MAX_CONTENT_LENGTH=int(float(os.environ.get("MAX_REQUEST_MB", "120"))) * 1024 * 1024,
    SESSION_COOKIE_NAME="lixin_session",
    SESSION_COOKIE_HTTPONLY=True,
    SESSION_COOKIE_SAMESITE="Lax",
    SESSION_COOKIE_SECURE=os.environ.get("FACTORY_HTTPS", "") == "1",
    PERMANENT_SESSION_LIFETIME=timedelta(hours=IDLE_HOURS),
)


def _load_secret():
    kf = os.path.join(DATA, "secret.key")
    if not os.path.exists(kf) or os.path.getsize(kf) < 32:
        with open(kf, "w", encoding="ascii") as f:
            f.write(secrets.token_hex(32))
    try:
        os.chmod(kf, 0o600)
    except OSError:
        pass
    with open(kf, encoding="ascii") as f:
        return f.read().strip()


app.secret_key = _load_secret()

SCHEMA = """
CREATE TABLE IF NOT EXISTS orders(
 id INTEGER PRIMARY KEY, po_no TEXT, version TEXT, po_date TEXT, print_date TEXT,
 supplier_code TEXT, currency TEXT DEFAULT 'CNY', approver TEXT, customer TEXT, customer_id INTEGER,
 subtotal REAL, tax REAL, total REAL, status TEXT DEFAULT '待生产',
 po_file TEXT, note TEXT, created TEXT,
 cust_address TEXT, cust_tel TEXT, cust_fax TEXT, ship_to TEXT, approved_at TEXT, updated TEXT);
CREATE TABLE IF NOT EXISTS items(
 id INTEGER PRIMARY KEY, order_id INTEGER, seq TEXT, part_no TEXT, type TEXT, rev TEXT,
 description TEXT, delivery_date TEXT, qty REAL, actual_qty REAL, unit TEXT DEFAULT 'PCS',
 price REAL, discount REAL, net_price REAL, subtotal REAL,
 line_status TEXT DEFAULT '待生产', note TEXT);
CREATE TABLE IF NOT EXISTS shipments(
 id INTEGER PRIMARY KEY, order_id INTEGER, ship_date TEXT, note TEXT,
 invoiced INTEGER DEFAULT 0, invoice_no TEXT, delivery_no TEXT, is_draft INTEGER DEFAULT 0, created TEXT,
 invoice_date TEXT);
CREATE TABLE IF NOT EXISTS ship_lines(
 id INTEGER PRIMARY KEY, shipment_id INTEGER, item_id INTEGER, qty REAL, cartons TEXT, remark TEXT, delivery_no TEXT);
CREATE TABLE IF NOT EXISTS photos(
 id INTEGER PRIMARY KEY, shipment_id INTEGER, filename TEXT, created TEXT);
CREATE TABLE IF NOT EXISTS drawings(
 id INTEGER PRIMARY KEY, part_key TEXT, filename TEXT, orig TEXT, created TEXT);
CREATE TABLE IF NOT EXISTS customers(
 id INTEGER PRIMARY KEY, name TEXT UNIQUE, contact TEXT, phone TEXT, address TEXT, created TEXT,
 fax TEXT, note TEXT, short_name TEXT, payment_terms TEXT, tax_id TEXT, bank_info TEXT, email TEXT);
CREATE TABLE IF NOT EXISTS settings(
 key TEXT PRIMARY KEY, value TEXT);
CREATE TABLE IF NOT EXISTS products(
 id INTEGER PRIMARY KEY, part_no TEXT UNIQUE, name TEXT, spec TEXT, material TEXT, thickness TEXT,
 process TEXT, default_price REAL, unit TEXT, customer_id INTEGER, note TEXT, created TEXT, updated TEXT);
CREATE TABLE IF NOT EXISTS users(
 id INTEGER PRIMARY KEY, username TEXT UNIQUE, pw_hash TEXT, role TEXT DEFAULT 'staff',
 can_see_prices INTEGER DEFAULT 0, active INTEGER DEFAULT 1, must_change INTEGER DEFAULT 0,
 created TEXT, last_login TEXT, sess_ver INTEGER DEFAULT 0);
CREATE TABLE IF NOT EXISTS login_fail(
 id INTEGER PRIMARY KEY, ip TEXT, username TEXT, ts REAL, kind TEXT DEFAULT 'login');
CREATE TABLE IF NOT EXISTS audit_log(
 id INTEGER PRIMARY KEY, ts TEXT, username TEXT, ip TEXT, action TEXT, entity TEXT, entity_id INTEGER, detail TEXT);
CREATE TABLE IF NOT EXISTS shiplist_docs(
 id INTEGER PRIMARY KEY, doc_no TEXT, ship_date TEXT, customer TEXT, phone TEXT,
 items_json TEXT, splits_json TEXT, created TEXT);
CREATE TABLE IF NOT EXISTS shiplist_photos(
 id INTEGER PRIMARY KEY, doc_id INTEGER, filename TEXT, created TEXT);
"""

def db():
    if "db" not in g:
        g.db = sqlite3.connect(DB, timeout=30)
        g.db.row_factory = sqlite3.Row
        g.db.execute("PRAGMA busy_timeout=30000")
    return g.db

@app.teardown_appcontext
def close_db(e):
    d = g.pop("db", None)
    if d: d.close()

def q(sql, a=(), one=False):
    cur = db().execute(sql, a)
    r = cur.fetchall()
    return (r[0] if r else None) if one else r

def ex(sql, a=()):
    cur = db().execute(sql, a); db().commit(); return cur.lastrowid

# ---------- helpers ----------
def num(v, default=None):
    try:
        s = str(v).replace(",", "").strip()
        return float(s) if s != "" else default
    except Exception:
        return default

def fmt_n(v, nd=None):
    if v is None or v == "": return ""
    try:
        v = float(v)
    except Exception:
        return ""
    if nd is not None: return f"{v:,.{nd}f}"
    return str(int(v)) if v == int(v) else f"{v:g}"

def cn_date(s):
    try:
        d = datetime.strptime(s, "%Y-%m-%d"); return f"{d.year}年{d.month}月{d.day}日"
    except Exception:
        return s or ""


def cn_money(amount):
    """人民币大写，如 396.46 -> 人民币叁佰玖拾陆元肆角陆分"""
    if amount is None or amount == "":
        return ""
    nums = "零壹贰叁肆伍陆柒捌玖"
    amount = round(float(amount) + 1e-10, 2)
    sign = "负" if amount < 0 else ""
    amount = abs(amount)
    yuan = int(amount)
    cents = int(round(amount * 100)) % 100
    if yuan == 0 and cents == 0:
        return "人民币零元整"

    def sect(n):
        out, zero = "", False
        for i, u in enumerate(("仟", "佰", "拾", "")):
            d = (n // 10 ** (3 - i)) % 10
            if d == 0:
                zero = True
            else:
                if zero and out:
                    out += "零"
                out += nums[d] + u
                zero = False
        return out

    parts, x = [], yuan
    while True:
        parts.append(x % 10000)
        x //= 10000
        if not x:
            break
    out = ""
    units = ["", "万", "亿", "兆"]
    for i in range(len(parts) - 1, -1, -1):
        n = parts[i]
        if n == 0:
            if out and i > 0 and any(parts[:i]) and not out.endswith("零"):
                out += "零"
            continue
        if i < len(parts) - 1 and n < 1000 and out and not out.endswith("零"):
            out += "零"
        out += sect(n) + units[i]
    jiao, fen = divmod(cents, 10)
    if yuan == 0:
        body = (nums[jiao] + "角" if jiao else "") + (nums[fen] + "分" if fen else "")
        return "人民币" + sign + body
    body = out + "元"
    if cents == 0:
        body += "整"
    else:
        if jiao:
            body += nums[jiao] + "角"
        elif fen:
            body += "零"
        if fen:
            body += nums[fen] + "分"
    return "人民币" + sign + body
ADD_COLS = {
    "orders": [("customer_id", "INTEGER"), ("cust_address", "TEXT"), ("cust_tel", "TEXT"), ("cust_fax", "TEXT"),
               ("ship_to", "TEXT"), ("approved_at", "TEXT"), ("updated", "TEXT")],
    "items": [("line_status", "TEXT DEFAULT '待生产'"), ("note", "TEXT"), ("actual_qty", "REAL")],
    "shipments": [("delivery_no", "TEXT"), ("is_draft", "INTEGER DEFAULT 0"), ("invoice_date", "TEXT")],
    "ship_lines": [("delivery_no", "TEXT")],
    "customers": [("fax", "TEXT"), ("note", "TEXT"), ("short_name", "TEXT"), ("payment_terms", "TEXT"),
                  ("tax_id", "TEXT"), ("bank_info", "TEXT"), ("email", "TEXT")],
    "users": [("sess_ver", "INTEGER DEFAULT 0")],
    "login_fail": [("kind", "TEXT DEFAULT 'login'")],
}


def migrate():
    """Idempotent upgrade of an existing data/factory.db. Safe to run on every start."""
    c = sqlite3.connect(DB, timeout=30)
    def cols(table):
        return {r[1] for r in c.execute("PRAGMA table_info(%s)" % table)}
    added = set()
    for table, add in ADD_COLS.items():
        have = cols(table)
        for name, typ in add:
            if name not in have:
                c.execute("ALTER TABLE %s ADD COLUMN %s %s" % (table, name, typ))
                added.add((table, name))
    if ("items", "line_status") in added:
        # first upgrade: lines that were already fully shipped are obviously produced
        c.execute("""UPDATE items SET line_status='已完成' WHERE ifnull(qty,0)>0 AND qty <= (
                       SELECT ifnull(SUM(sl.qty),0) FROM ship_lines sl JOIN shipments s ON s.id=sl.shipment_id
                       WHERE sl.item_id=items.id AND ifnull(s.is_draft,0)=0)""")
        c.execute("UPDATE items SET line_status='待生产' WHERE line_status IS NULL OR line_status=''")
    for sql in ("CREATE INDEX IF NOT EXISTS ix_items_order ON items(order_id)",
                "CREATE INDEX IF NOT EXISTS ix_ship_order ON shipments(order_id)",
                "CREATE INDEX IF NOT EXISTS ix_sl_ship ON ship_lines(shipment_id)",
                "CREATE INDEX IF NOT EXISTS ix_sl_item ON ship_lines(item_id)",
                "CREATE INDEX IF NOT EXISTS ix_fail_ts ON login_fail(ts)",
                "CREATE INDEX IF NOT EXISTS ix_audit_ts ON audit_log(ts)"):
        c.execute(sql)
    # move a shipment-level number onto its first line if the line has none
    for r in c.execute("SELECT s.id, s.delivery_no FROM shipments s WHERE s.delivery_no IS NOT NULL AND s.delivery_no<>''").fetchall():
        line = c.execute("SELECT id, delivery_no FROM ship_lines WHERE shipment_id=? ORDER BY id", (r[0],)).fetchone()
        if line and not line[1]:
            c.execute("UPDATE ship_lines SET delivery_no=? WHERE id=?", (r[1], line[0]))
    now = datetime.now().isoformat(timespec="seconds")
    for r in c.execute("SELECT DISTINCT customer FROM orders WHERE ifnull(customer,'')<>''").fetchall():
        row = c.execute("SELECT id FROM customers WHERE name=?", (r[0],)).fetchone()
        if not row:
            c.execute("INSERT INTO customers(name,created) VALUES(?,?)", (r[0], now))
            cid = c.execute("SELECT last_insert_rowid()").fetchone()[0]
        else:
            cid = row[0]
        c.execute("UPDATE orders SET customer_id=? WHERE customer=? AND (customer_id IS NULL OR customer_id=0)", (cid, r[0]))
    c.execute("UPDATE items SET line_status='待生产' WHERE line_status IS NULL OR line_status=''")
    if not c.execute("SELECT 1 FROM settings WHERE key='delivery_style'").fetchone():
        c.execute("INSERT INTO settings(key,value) VALUES('delivery_style','A')")
    for sk, sv in (("edit_pw_enabled", "1"), ("edit_pw_ttl", "900"), ("edit_pw_is_default", "1"), ("edit_pw_sync_login", "1")):
        if not c.execute("SELECT 1 FROM settings WHERE key=?", (sk,)).fetchone():
            c.execute("INSERT INTO settings(key,value) VALUES(?,?)", (sk, sv))
    if not c.execute("SELECT 1 FROM settings WHERE key='edit_pw_hash'").fetchone():
        c.execute("INSERT INTO settings(key,value) VALUES('edit_pw_hash',?)",
                  (generate_password_hash(DEFAULT_EDIT_PASS, method=PW_METHOD),))
    # first run / upgrade from the single-password version: create the admin account
    if not c.execute("SELECT 1 FROM users").fetchone():
        pw = os.environ.get("FACTORY_PASSWORD") or DEFAULT_PASS
        c.execute("INSERT INTO users(username,pw_hash,role,can_see_prices,active,must_change,created) VALUES(?,?,?,?,?,?,?)",
                  ("admin", generate_password_hash(pw, method=PW_METHOD), "admin", 1, 1,
                   1 if pw == DEFAULT_PASS else 0, now))
    # product master: backfill from existing order lines (upgrade path)
    if not c.execute("SELECT 1 FROM products").fetchone():
        for r in c.execute("""SELECT i.part_no, i.type, i.description, i.price, i.unit, o.customer_id
                              FROM items i JOIN orders o ON o.id=i.order_id
                              WHERE ifnull(i.part_no,'')<>'' ORDER BY i.id""").fetchall():
            if c.execute("SELECT 1 FROM products WHERE part_no=?", (r[0],)).fetchone():
                continue
            sp = guess_specs(r[2])
            c.execute("""INSERT INTO products(part_no,name,spec,material,thickness,process,default_price,unit,customer_id,created,updated)
                         VALUES(?,?,?,?,?,?,?,?,?,?,?)""",
                      (r[0], r[1] or "", r[2] or "", sp["material"], sp["thickness"], sp["process"], r[3], r[4] or "PCS", r[5], now, now))
    c.commit(); c.close()


MATERIAL_PATTERNS = [
    r"SUS\s*\d{3}|不锈钢\s*\d{3}|不锈钢", r"铝\s*\d{4}|AL\s*\d{4}|铝", r"黄铜|紫铜|铜",
    r"SGCC|镀锌板", r"SECC|电解板", r"SPCC|冷轧板?", r"Q235|铁|钢",
]
PROCESS_WORDS = ["激光", "冲压", "折弯", "焊接", "压铆", "攻牙", "拉丝", "喷粉", "喷涂", "阳极", "氧化", "电镀",
                 "钝化", "丝印", "抛光", "镀锌", "镀镍"]


def guess_specs(desc):
    d = desc or ""
    mat = ""
    for pat in MATERIAL_PATTERNS:
        m = re.search(pat, d, re.I)
        if m:
            mat = re.sub(r"\s+", "", m.group(0))
            break
    th = ""
    m = re.search(r"厚度?\s*[:：]?\s*(\d+(?:\.\d+)?)\s*mm", d, re.I) or re.search(r"\bT\s*=?\s*(\d+(?:\.\d+)?)\b", d)
    if m:
        th = m.group(1)
    proc = "+".join(w for w in PROCESS_WORDS if w in d)
    return dict(material=mat, thickness=th, process=proc)


def _used_delivery_seq(prefix):
    used = set()
    for sql in ("SELECT delivery_no FROM ship_lines WHERE delivery_no LIKE ?",
                "SELECT delivery_no FROM shipments WHERE delivery_no LIKE ?"):
        for r in q(sql, (prefix + "%",)):
            try:
                used.add(int(str(r["delivery_no"])[len(prefix):]))
            except Exception:
                pass
    return used

_DN_LOCK = threading.Lock()


def alloc_delivery_nos(ship_date, count):
    """Allocate new 送货单号. Numbers only ever go up within a day (a deleted / voided
    number is never handed out again, so a printed note can't collide with a new one)."""
    d = (ship_date or date.today().isoformat()).replace("-", "")
    prefix = f"LX-{d}-"
    with _DN_LOCK:
        used = _used_delivery_seq(prefix)
        hi = max(max(used, default=0), int(num(get_setting(f"dn_hi_{d}"), 0) or 0))
        out = [f"{prefix}{hi + k:03d}" for k in range(1, count + 1)]
        set_setting(f"dn_hi_{d}", str(hi + count))
    return out

def ensure_line_delivery_nos(s, lines):
    """Give every ship line a stable 送货单号 (one number per part / line)."""
    need = [l for l in lines if not (l["delivery_no"] if "delivery_no" in l.keys() else None)]
    nos = alloc_delivery_nos(s["ship_date"], len(need)) if need else []
    i = 0
    out = []
    for l in lines:
        no = l["delivery_no"] if "delivery_no" in l.keys() else None
        if not no:
            no = nos[i]; i += 1
            ex("UPDATE ship_lines SET delivery_no=? WHERE id=?", (no, l["id"]))
        out.append(no)
    return out



def get_setting(key, default=None):
    try:
        r = q("SELECT value FROM settings WHERE key=?", (key,), one=True)
        return r["value"] if r and r["value"] not in (None, "") else default
    except Exception:
        return default

def set_setting(key, value):
    ex("INSERT INTO settings(key,value) VALUES(?,?) ON CONFLICT(key) DO UPDATE SET value=excluded.value", (key, value))

def default_style():
    st = get_setting("delivery_style", "A")
    return st if st in DELIVERY_STYLES else "A"

def customer_of(o):
    if o is None:
        return {"id": None, "name": "", "contact": "", "phone": "", "address": ""}
    cid = o["customer_id"] if "customer_id" in o.keys() else None
    if cid:
        c = q("SELECT * FROM customers WHERE id=?", (cid,), one=True)
        if c:
            return c
    name = (o["customer"] if "customer" in o.keys() else "") or ""
    if name:
        c = q("SELECT * FROM customers WHERE name=?", (name,), one=True)
        if c:
            return c
    return {"id": None, "name": name, "contact": "", "phone": "", "address": ""}

def resolve_customer(form):
    cid = num(form.get("customer_id"))
    if cid:
        c = q("SELECT * FROM customers WHERE id=?", (int(cid),), one=True)
        if c:
            return c["id"], c["name"]
    name = (form.get("customer") or "").strip()
    if not name:
        return None, ""
    c = q("SELECT * FROM customers WHERE name=?", (name,), one=True)
    if c:
        return c["id"], c["name"]
    cid = ex("INSERT INTO customers(name,created) VALUES(?,?)", (name, datetime.now().isoformat(timespec="seconds")))
    return cid, name

def list_customers():
    return q("SELECT * FROM customers ORDER BY name")


app.jinja_env.filters["n"] = fmt_n
app.jinja_env.filters["cn_date"] = cn_date
app.jinja_env.filters["cn_money"] = cn_money
app.jinja_env.globals.update(C=COMPANY, STATUSES=STATUSES)

@app.context_processor
def _inject_defaults():
    return dict(default_style=default_style())


def norm(s): return re.sub(r"\s+", "", (s or "")).upper()

def find_drawings(part_no):
    k = norm(part_no)
    if not k: return []
    out = []
    for d in q("SELECT * FROM drawings ORDER BY filename"):
        dk = d["part_key"]
        if dk == k or (dk.startswith(k) and not dk[len(k)].isalnum() and (dk[len(k)] != "." or True)
                       and not re.match(r"\.\d", dk[len(k):])):
            out.append(d)
    return out

def unit_net(it):
    p = it["price"] or 0
    if it["price"] is None and it["net_price"] is not None: return it["net_price"]
    return p * (1 - (it["discount"] or 0) / 100.0)

def order_tax_rate(o):
    if o["subtotal"] and o["tax"] is not None and o["subtotal"] > 0:
        return o["tax"] / o["subtotal"]
    return DEFAULT_TAX

def shipped_map(order_id):
    r = q("""SELECT sl.item_id, SUM(sl.qty) s FROM ship_lines sl JOIN shipments sh ON sh.id=sl.shipment_id
             WHERE sh.order_id=? AND ifnull(sh.is_draft,0)=0 GROUP BY sl.item_id""", (order_id,))
    return {x["item_id"]: x["s"] or 0 for x in r}


def recompute_status(oid):
    o = q("SELECT * FROM orders WHERE id=?", (oid,), one=True)
    if not o:
        return
    items = q("SELECT * FROM items WHERE order_id=?", (oid,))
    ships = q("SELECT * FROM shipments WHERE order_id=? AND ifnull(is_draft,0)=0", (oid,))
    sm = shipped_map(oid)
    for i in items:  # a fully shipped line is finished in production too
        if (i["qty"] or 0) > 0 and sm.get(i["id"], 0) >= (i["qty"] or 0) and i["line_status"] != "已完成":
            ex("UPDATE items SET line_status='已完成' WHERE id=?", (i["id"],))
    if not ships:
        all_done = items and all((i["line_status"] or "") == "已完成" for i in items)
        busy = any((i["line_status"] or "") in ("生产中", "已完成") for i in items)
        if all_done:
            st = "待发货"
        elif busy:
            st = "生产中"
        elif o["status"] in ("生产中", "待发货"):
            st = o["status"]
        else:
            st = "待生产"
    else:
        full = items and all(sm.get(i["id"], 0) >= (i["qty"] or 0) for i in items)
        st = "已出货" if full else "部分出货"
        if full and all(s["invoiced"] for s in ships):
            st = "已开票"
    if st != o["status"]:
        ex("UPDATE orders SET status=? WHERE id=?", (st, oid))


def cartons_list(s):
    return [x for x in (num(t) for t in re.split(r"[,，+\s/]+", s or "")) if x]


class UploadError(ValueError):
    pass


MAGIC = {
    ".pdf": [b"%PDF"], ".png": [b"\x89PNG"], ".jpg": [b"\xff\xd8"], ".jpeg": [b"\xff\xd8"],
    ".xlsx": [b"PK"], ".dwg": [b"AC10", b"AC1."], ".step": [b"ISO-10303"], ".stp": [b"ISO-10303"],
}


def check_upload(f, sub):
    """Whitelist extension, size limit and file signature. Returns the lower-case extension."""
    name = os.path.basename((f.filename or "").replace("\\", "/"))
    ext = os.path.splitext(name)[1].lower()
    if ext not in UPLOAD_EXT.get(sub, set()):
        raise UploadError(f"不允许的文件类型：{name or '(无文件名)'}（允许：{'、'.join(sorted(e[1:] for e in UPLOAD_EXT[sub]))}）")
    st = f.stream
    try:
        st.seek(0, os.SEEK_END); size = st.tell(); st.seek(0)
    except Exception:
        size = 0
    if size > MAX_UPLOAD_MB * 1024 * 1024:
        raise UploadError(f"文件太大：{name}（{size / 1048576:.1f} MB，上限 {MAX_UPLOAD_MB:g} MB）")
    if size == 0:
        raise UploadError(f"空文件：{name}")
    head = st.read(2048); st.seek(0)
    sigs = MAGIC.get(ext)
    if ext == ".dxf":
        ok = b"SECTION" in head.upper() or head.startswith(b"AutoCAD Binary DXF")
    elif sigs:
        ok = any(head.startswith(s) or (s == b"ISO-10303" and s in head[:200]) or
                 (s == b"AC1." and re.match(rb"AC1\d{3}", head)) for s in sigs)
    else:
        ok = True
    if not ok:
        raise UploadError(f"文件内容与扩展名不符：{name}")
    return ext


def save_file(f, sub):
    ext = check_upload(f, sub)
    name = uuid.uuid4().hex + ext
    f.save(os.path.join(UPLOADS, sub, name))
    return name


def save_photo(f):
    """Compress packing photos: long edge ~1600px, JPEG quality 80."""
    from PIL import Image, ImageOps
    check_upload(f, "photos")
    name = uuid.uuid4().hex + ".jpg"
    path = os.path.join(UPLOADS, "photos", name)
    try:
        img = Image.open(f.stream)
        img.load()
        try:
            img = ImageOps.exif_transpose(img)
        except Exception:
            pass
        if img.mode != "RGB":
            img = img.convert("RGB")
        w, h = img.size
        if max(w, h) > 1600:
            sc = 1600 / float(max(w, h))
            img = img.resize((max(1, int(w * sc)), max(1, int(h * sc))), Image.Resampling.LANCZOS)
        img.save(path, "JPEG", quality=80, optimize=True)
        return name
    except Exception:
        raise UploadError(f"无法读取图片：{f.filename}")


def add_photos(sid, files=None):
    n = 0
    for fl in (files if files is not None else request.files.getlist("photos")):
        if not (fl and fl.filename):
            continue
        try:
            name = save_photo(fl)
        except UploadError as e:
            flash(f"照片未保存：{e}")
            continue
        ex("INSERT INTO photos(shipment_id,filename,created) VALUES(?,?,?)",
           (sid, name, datetime.now().isoformat(timespec="seconds")))
        n += 1
    if n:
        audit("上传照片", "shipment", sid, f"{n} 张")
    return n

# ---------- security: users, roles, CSRF, lockout, headers ----------
def client_ip():
    return request.remote_addr or ""


def current_user():
    if "user" in g:
        return g.user
    u = None
    uid = session.get("uid")
    if uid:
        u = q("SELECT * FROM users WHERE id=? AND active=1", (uid,), one=True)
        # server-side revocation: logout / password change bumps sess_ver, old cookies die
        if u and int(u["sess_ver"] or 0) != int(session.get("sv", -1)):
            u = None
    g.user = u
    return u


def is_admin():
    u = current_user()
    return bool(u and u["role"] == "admin")


def can_prices():
    u = current_user()
    return bool(u and (u["role"] == "admin" or u["can_see_prices"]))


def audit(action, entity="", entity_id=None, detail=""):
    try:
        u = current_user() if session else None
        ex("INSERT INTO audit_log(ts,username,ip,action,entity,entity_id,detail) VALUES(?,?,?,?,?,?,?)",
           (datetime.now().isoformat(timespec="seconds"), (u["username"] if u else session.get("audit_user", "")),
            client_ip(), action, entity, entity_id, (detail or "")[:4000]))
    except Exception:
        logging.getLogger("audit").exception("audit write failed")


def login_required(fn):
    @wraps(fn)
    def w(*a, **k):
        if not current_user():
            return redirect(url_for("login", next=request.path))
        return fn(*a, **k)
    return w


def admin_required(fn):
    @wraps(fn)
    def w(*a, **k):
        if not current_user():
            return redirect(url_for("login", next=request.path))
        if not is_admin():
            abort(403)
        return fn(*a, **k)
    return w


def edit_pw_enabled():
    return get_setting("edit_pw_enabled", "1") == "1"


def edit_pw_ttl():
    try:
        return max(0, int(get_setting("edit_pw_ttl", "900") or 0))
    except ValueError:
        return 900


def edit_pw_is_default():
    return get_setting("edit_pw_is_default", "0") == "1"


def verify_edit_password(pw):
    h = get_setting("edit_pw_hash")
    if h:
        return check_password_hash(h, pw or "")
    u = current_user()
    return bool(u and check_password_hash(u["pw_hash"], pw or ""))


def is_edit_unlocked():
    if not edit_pw_enabled():
        return True
    if edit_pw_ttl() > 0:
        return float(session.get("edit_pw_until") or 0) > time.time()
    return False


def _grant_edit_unlock():
    ttl = edit_pw_ttl()
    now = time.time()
    if ttl > 0:
        session["edit_pw_until"] = now + ttl
    session["edit_pw_grace_until"] = now + 20
    once_tok = secrets.token_urlsafe(24)
    session["edit_pw_once_tok"] = once_tok
    session["edit_pw_once_exp"] = now + 3600
    form_tok = secrets.token_urlsafe(24)
    session["edit_pw_form_tok"] = form_tok
    session["edit_pw_form_exp"] = now + 7200
    return once_tok


def _clear_edit_unlock():
    for k in ("edit_pw_until", "edit_pw_grace_until", "edit_pw_once_tok", "edit_pw_once_exp",
              "edit_pw_form_tok", "edit_pw_form_exp"):
        session.pop(k, None)


def _check_edit_post_token():
    now = time.time()
    sent = request.form.get("_edit_pw_tok") or request.headers.get("X-Edit-Token") or ""
    if sent:
        once = session.get("edit_pw_once_tok") or ""
        if once and float(session.get("edit_pw_once_exp") or 0) > now and hmac.compare_digest(sent, once):
            session.pop("edit_pw_once_tok", None)
            session.pop("edit_pw_once_exp", None)
            return True
        ftok = session.get("edit_pw_form_tok") or ""
        if ftok and float(session.get("edit_pw_form_exp") or 0) > now and hmac.compare_digest(sent, ftok):
            return True
    inline_pw = request.form.get("_edit_pw") or ""
    if inline_pw and verify_edit_password(inline_pw):
        _grant_edit_unlock()
        return True
    return False


def edit_pw_required(fn):
    @wraps(fn)
    def w(*a, **k):
        if not current_user():
            return redirect(url_for("login", next=request.path))
        if not is_admin():
            abort(403)
        if not edit_pw_enabled() or is_edit_unlocked():
            return fn(*a, **k)
        now = time.time()
        if request.method == "GET":
            if float(session.get("edit_pw_grace_until") or 0) > now:
                session["edit_pw_form_tok"] = secrets.token_urlsafe(24)
                session["edit_pw_form_exp"] = now + 7200
                return fn(*a, **k)
            target = request.full_path.rstrip("?")
            return redirect(url_for("edit_unlock", next=target))
        if _check_edit_post_token():
            return fn(*a, **k)
        flash("此操作需要通过编辑密码验证。")
        return redirect(url_for("edit_unlock", next=request.referrer or "/"))
    return w


def csrf_token():
    t = session.get("_csrf")
    if not t:
        t = session["_csrf"] = secrets.token_urlsafe(32)
    return t


def _allowlist():
    raw = os.environ.get("IP_ALLOWLIST")
    if raw is None:
        raw = get_setting("ip_allowlist", "") or ""
    nets = []
    for tok in re.split(r"[\s,;，]+", raw.strip()):
        if not tok:
            continue
        try:
            nets.append(ipaddress.ip_network(tok, strict=False))
        except ValueError:
            pass
    return nets


def ip_allowed(ip):
    try:
        addr = ipaddress.ip_address(ip)
    except ValueError:
        return False
    if addr.is_loopback:
        return True
    nets = _allowlist()
    return not nets or any(addr in n for n in nets)


OPEN_ENDPOINTS = {"login", "static", "logout"}


@app.before_request
def security_gate():
    if not ip_allowed(client_ip()):
        logging.getLogger("security").warning("Blocked IP %s (not in allowlist) %s", client_ip(), request.path)
        abort(403)
    if request.endpoint == "static":
        return None
    if request.method in ("POST", "PUT", "PATCH", "DELETE"):
        sent = request.form.get("csrf_token") or request.headers.get("X-CSRFToken") or ""
        good = session.get("_csrf") or ""
        if not good or not hmac.compare_digest(sent, good):
            logging.getLogger("security").warning("CSRF rejected %s %s from %s", request.method, request.path, client_ip())
            abort(400, description="CSRF 校验失败：页面已过期，请刷新后重试。")
    if session.get("uid"):
        now = time.time()
        last = session.get("t", now)
        if now - last > IDLE_HOURS * 3600:
            session.clear()
            flash(f"超过 {IDLE_HOURS:g} 小时未操作，已自动退出，请重新登录。")
            return redirect(url_for("login", next=request.path))
        session["t"] = now
        session.permanent = True
        u = current_user()
        if not u:
            session.clear()
            return redirect(url_for("login"))
        if u["must_change"] and request.endpoint not in ("account_password", "logout", "static"):
            flash("请先设置新密码（不能继续使用默认密码 admin123）。")
            return redirect(url_for("account_password"))
    return None


CSP = ("default-src 'self'; script-src 'self' 'unsafe-inline'; style-src 'self' 'unsafe-inline'; "
       "img-src 'self' data: blob:; font-src 'self' data:; object-src 'none'; base-uri 'self'; "
       "form-action 'self'; frame-src 'self'; frame-ancestors 'none'")
_FORM_RE = re.compile(r"(<form\b[^>]*\bmethod\s*=\s*[\"']?post[\"']?[^>]*>)", re.I)


@app.after_request
def security_headers(resp):
    h = resp.headers
    is_file = request.endpoint == "files"
    h["X-Content-Type-Options"] = "nosniff"
    h["Referrer-Policy"] = "same-origin"
    h["Permissions-Policy"] = "geolocation=(), microphone=()"
    if is_file:
        h["X-Frame-Options"] = "SAMEORIGIN"   # the PO PDF preview iframe on the review page
        h["Cache-Control"] = "private, max-age=600"
    else:
        h["X-Frame-Options"] = "DENY"
        h["Content-Security-Policy"] = CSP
        if resp.mimetype == "text/html":
            h["Cache-Control"] = "no-store"
    if app.config["SESSION_COOKIE_SECURE"]:
        h["Strict-Transport-Security"] = "max-age=31536000"
    if resp.mimetype == "text/html" and not resp.direct_passthrough:
        try:
            body = resp.get_data(as_text=True)
            if "<form" in body.lower():
                tok = csrf_token()
                etok = session.get("edit_pw_form_tok") if (edit_pw_enabled() and float(session.get("edit_pw_form_exp") or 0) > time.time()) else ""
                extra = f'<input type="hidden" name="csrf_token" value="{tok}">' + (
                    f'<input type="hidden" name="_edit_pw_tok" value="{etok}">' if etok else "")
                body = _FORM_RE.sub(lambda m: m.group(1) + extra, body)
                resp.set_data(body)
        except Exception:
            pass
    return resp


@app.errorhandler(UploadError)
def _upload_error(e):
    flash(str(e))
    return redirect(request.referrer or url_for("dashboard"))


@app.errorhandler(HTTPException)
def _http_error(e):
    msgs = {400: "请求无效", 403: "没有权限（或本机 IP 不在允许列表中）", 404: "找不到页面",
            413: f"上传太大（单个文件上限 {MAX_UPLOAD_MB:g} MB）", 405: "不支持的操作"}
    desc = e.description if e.code == 400 and e.description and "CSRF" in str(e.description) else msgs.get(e.code, e.name)
    return render_template("error.html", code=e.code, msg=desc), e.code


@app.errorhandler(Exception)
def _server_error(e):
    logging.getLogger("fatal").exception("Unhandled error on %s", request.path)
    return render_template("error.html", code=500, msg="系统内部错误，已记录到 data/app.log。"), 500


def _fail_counts(ip, username, kind="login"):
    since = time.time() - LOCK_MINUTES * 60
    a = q("SELECT COUNT(*) c FROM login_fail WHERE ip=? AND ts>? AND ifnull(kind,'login')=?", (ip, since, kind), one=True)["c"]
    b = q("SELECT COUNT(*) c FROM login_fail WHERE username=? AND ts>? AND ifnull(kind,'login')=?", (username, since, kind), one=True)["c"] if username else 0
    return a, b


def _lock_wait(ip, username, kind="login"):
    since = time.time() - LOCK_MINUTES * 60
    r = q("""SELECT MAX(ts) t FROM (SELECT ts FROM login_fail WHERE (ip=? OR username=?) AND ts>? AND ifnull(kind,'login')=?)""",
          (ip, username, since, kind), one=True)
    return max(1, int(((r["t"] or time.time()) + LOCK_MINUTES * 60 - time.time()) / 60 + 0.999))


def safe_next(n):
    return n if (n and n.startswith("/") and not n.startswith("//") and "\\" not in n) else "/"


@app.route("/login", methods=["GET", "POST"])
def login():
    if request.method == "POST":
        ip = client_ip()
        username = (request.form.get("u") or "").strip()[:64]
        pw = request.form.get("p") or ""
        a, b = _fail_counts(ip, username)
        if a >= LOCK_MAX or b >= LOCK_MAX:
            session["audit_user"] = username
            audit("登录被锁定", "user", None, f"{username} @ {ip}")
            flash(f"连续登录失败 {LOCK_MAX} 次，已锁定 {LOCK_MINUTES} 分钟。请约 {_lock_wait(ip, username)} 分钟后再试。")
            return render_template("login.html", username=username), 429
        u = q("SELECT * FROM users WHERE username=? AND active=1", (username,), one=True)
        if u and check_password_hash(u["pw_hash"], pw):
            ex("DELETE FROM login_fail WHERE (ip=? OR username=?) AND ifnull(kind,'login')='login'", (ip, username))
            session.clear()
            session.update(uid=u["id"], sv=int(u["sess_ver"] or 0), t=time.time(), _csrf=secrets.token_urlsafe(32))
            session.permanent = True
            g.pop("user", None)
            ex("UPDATE users SET last_login=? WHERE id=?", (datetime.now().isoformat(timespec="seconds"), u["id"]))
            if pw == DEFAULT_PASS and not u["must_change"]:
                ex("UPDATE users SET must_change=1 WHERE id=?", (u["id"],))
            audit("登录", "user", u["id"], ip)
            return redirect(safe_next(request.args.get("next")))
        ex("INSERT INTO login_fail(ip,username,ts,kind) VALUES(?,?,?,'login')", (ip, username, time.time()))
        session["audit_user"] = username
        audit("登录失败", "user", None, f"{username} @ {ip}")
        left = LOCK_MAX - max(a, b) - 1
        flash("用户名或密码错误" + (f"，再错 {left} 次将锁定 {LOCK_MINUTES} 分钟。" if left > 0 else f"。已锁定 {LOCK_MINUTES} 分钟。"))
        return render_template("login.html", username=username), 401
    return render_template("login.html", username="")


@app.route("/logout")
def logout():
    if current_user():
        audit("退出", "user", current_user()["id"])
        ex("UPDATE users SET sess_ver=ifnull(sess_ver,0)+1 WHERE id=?", (current_user()["id"],))
    session.clear()
    return redirect(url_for("login"))


def check_new_password(pw, pw2, username):
    if pw != pw2:
        return "两次输入的新密码不一致。"
    if len(pw) < 6:
        return "新密码至少 6 位。"
    if pw == DEFAULT_PASS or pw.lower() == (username or "").lower():
        return "新密码不能是 admin123，也不能与用户名相同。"
    if pw.isdigit() and len(set(pw)) <= 2:
        return "新密码太简单（不能全相同数字）。"
    return None


@app.route("/account/password", methods=["GET", "POST"])
@login_required
def account_password():
    u = current_user()
    if request.method == "POST":
        if not check_password_hash(u["pw_hash"], request.form.get("old") or ""):
            flash("原密码不正确。")
        else:
            err = check_new_password(request.form.get("new") or "", request.form.get("new2") or "", u["username"])
            if err:
                flash(err)
            else:
                new_hash = generate_password_hash(request.form["new"], method=PW_METHOD)
                ex("UPDATE users SET pw_hash=?, must_change=0, sess_ver=ifnull(sess_ver,0)+1 WHERE id=?",
                   (new_hash, u["id"]))
                session["sv"] = int(u["sess_ver"] or 0) + 1   # keep this browser, log out the others
                synced = False
                if u["role"] == "admin" and get_setting("edit_pw_sync_login", "1") == "1":
                    set_setting("edit_pw_hash", new_hash)
                    set_setting("edit_pw_is_default", "0")
                    synced = True
                audit("修改密码", "user", u["id"], u["username"] + ("（同步更新编辑密码）" if synced else ""))
                flash("密码已修改。" + ("同时已将其设为编辑订单/客户信息的验证密码。" if synced else ""))
                return redirect(url_for("dashboard"))
    return render_template("account_password.html", u=u)


FILE_NAME_RE = re.compile(r"^[A-Za-z0-9_\-]{6,64}\.[a-z0-9]{2,5}$")


@app.route("/files/<sub>/<name>")
@login_required
def files(sub, name):
    if sub not in UPLOAD_EXT or not FILE_NAME_RE.match(name):
        abort(404)
    ext = os.path.splitext(name)[1].lower()
    inline = ext in (".pdf", ".png", ".jpg", ".jpeg")
    dl = None
    if sub == "drawings":
        d = q("SELECT orig FROM drawings WHERE filename=?", (name,), one=True)
        dl = d["orig"] if d else None
    return send_from_directory(os.path.join(UPLOADS, sub), name, as_attachment=not inline,
                               download_name=dl or name)


# ---------- users (admin) ----------
@app.route("/users")
@admin_required
def users_list():
    since = time.time() - LOCK_MINUTES * 60
    locked = q("SELECT username, ip, COUNT(*) c FROM login_fail WHERE ts>? AND ifnull(kind,'login')='login' GROUP BY username, ip HAVING c>=1", (since,))
    return render_template("users.html", users=q("SELECT * FROM users ORDER BY role, username"), locked=locked,
                           roles=ROLES, me=current_user())


def _user_form_save(uid=None):
    f = request.form
    username = (f.get("username") or "").strip()
    role = f.get("role") if f.get("role") in ROLES else "staff"
    prices = 1 if (role == "admin" or f.get("can_see_prices")) else 0
    active = 1 if f.get("active", "1") == "1" else 0
    pw, pw2 = f.get("password") or "", f.get("password2") or ""
    if not re.fullmatch(r"[A-Za-z0-9_.\-\u4e00-\u9fff]{2,32}", username):
        return "用户名 2-32 位，可用字母、数字、中文、_ . -"
    other = q("SELECT id FROM users WHERE username=?", (username,), one=True)
    if other and other["id"] != uid:
        return "用户名已存在"
    if uid is None or pw:
        err = check_new_password(pw, pw2, username)
        if err:
            return err
    if uid:
        old = q("SELECT * FROM users WHERE id=?", (uid,), one=True)
        admins = q("SELECT COUNT(*) c FROM users WHERE role='admin' AND active=1 AND id<>?", (uid,), one=True)["c"]
        if old["role"] == "admin" and (role != "admin" or not active) and admins == 0:
            return "至少要保留一个启用的管理员"
        ex("UPDATE users SET username=?, role=?, can_see_prices=?, active=? WHERE id=?", (username, role, prices, active, uid))
        if pw:
            ex("UPDATE users SET pw_hash=?, must_change=1, sess_ver=ifnull(sess_ver,0)+1 WHERE id=?", (generate_password_hash(pw, method=PW_METHOD), uid))
        audit("修改用户", "user", uid, f"{username} 角色={ROLES[role]} 看价格={prices} 启用={active}" + (" 重置密码" if pw else ""))
    else:
        uid = ex("INSERT INTO users(username,pw_hash,role,can_see_prices,active,must_change,created) VALUES(?,?,?,?,?,?,?)",
                 (username, generate_password_hash(pw, method=PW_METHOD), role, prices, active, 1,
                  datetime.now().isoformat(timespec="seconds")))
        audit("新增用户", "user", uid, f"{username} 角色={ROLES[role]}")
    return None


@app.route("/users/new", methods=["GET", "POST"])
@admin_required
def user_new():
    if request.method == "POST":
        err = _user_form_save()
        if not err:
            flash("用户已新增。首次登录需修改密码。")
            return redirect(url_for("users_list"))
        flash(err)
    return render_template("user_form.html", u={}, roles=ROLES)


@app.route("/users/<int:uid>/edit", methods=["GET", "POST"])
@admin_required
def user_edit(uid):
    u = q("SELECT * FROM users WHERE id=?", (uid,), one=True) or abort(404)
    if request.method == "POST":
        err = _user_form_save(uid)
        if not err:
            flash("用户已保存")
            return redirect(url_for("users_list"))
        flash(err)
    return render_template("user_form.html", u=u, roles=ROLES)


@app.route("/users/<int:uid>/delete", methods=["POST"])
@admin_required
def user_delete(uid):
    u = q("SELECT * FROM users WHERE id=?", (uid,), one=True) or abort(404)
    if uid == current_user()["id"]:
        flash("不能删除自己")
    elif u["role"] == "admin" and q("SELECT COUNT(*) c FROM users WHERE role='admin' AND active=1", one=True)["c"] <= 1:
        flash("至少要保留一个管理员")
    else:
        ex("DELETE FROM users WHERE id=?", (uid,))
        audit("删除用户", "user", uid, u["username"])
        flash("已删除用户")
    return redirect(url_for("users_list"))


@app.route("/users/unlock", methods=["POST"])
@admin_required
def users_unlock():
    ex("DELETE FROM login_fail")
    audit("解除登录锁定", "user")
    flash("已解除全部登录锁定")
    return redirect(url_for("users_list"))


@app.route("/audit")
@admin_required
def audit_page():
    kw = (request.args.get("q") or "").strip()
    user = (request.args.get("user") or "").strip()
    sql, a = "SELECT * FROM audit_log WHERE 1=1", []
    if kw:
        sql += " AND (action LIKE ? OR detail LIKE ? OR entity LIKE ?)"; a += [f"%{kw}%"] * 3
    if user:
        sql += " AND username=?"; a.append(user)
    rows = q(sql + " ORDER BY id DESC LIMIT 500", a)
    users = [r["username"] for r in q("SELECT DISTINCT username FROM audit_log WHERE ifnull(username,'')<>'' ORDER BY username")]
    return render_template("audit.html", rows=rows, kw=kw, user=user, users=users)


@app.context_processor
def _inject_security():
    en = edit_pw_enabled()
    un = is_edit_unlocked()
    return dict(U=current_user(), is_admin=is_admin(), can_prices=can_prices(), can_contact=is_admin(),
                csrf_token=csrf_token, LINE_STATUSES=LINE_STATUSES, ROLES=ROLES,
                edit_pw_enabled=en, edit_unlocked=un, need_edit_pw_now=(en and not un),
                edit_pw_is_default=edit_pw_is_default(), edit_pw_ttl=edit_pw_ttl(),
                edit_pw_sync_login=(get_setting("edit_pw_sync_login", "1") == "1"))


def _try_verify_edit_pw(pw):
    u = current_user()
    ip = client_ip()
    key = u["username"] if u else ""
    a, b = _fail_counts(ip, key, kind="edit_pw")
    if a >= LOCK_MAX or b >= LOCK_MAX:
        audit("编辑密码锁定", "user", u["id"] if u else None, f"{key} @ {ip}")
        return False, f"连续输错编辑密码 {LOCK_MAX} 次，请约 {_lock_wait(ip, key, kind='edit_pw')} 分钟后再试。", 429
    if verify_edit_password(pw):
        ex("DELETE FROM login_fail WHERE (ip=? OR username=?) AND ifnull(kind,'login')='edit_pw'", (ip, key))
        tok = _grant_edit_unlock()
        audit("编辑密码验证", "user", u["id"] if u else None, "验证通过")
        return True, tok, 200
    ex("INSERT INTO login_fail(ip,username,ts,kind) VALUES(?,?,?,'edit_pw')", (ip, key, time.time()))
    audit("编辑密码错误", "user", u["id"] if u else None, f"{key} @ {ip}")
    left = LOCK_MAX - max(a, b) - 1
    msg = "编辑密码错误" + (f"，再错 {left} 次将锁定 {LOCK_MINUTES} 分钟。" if left > 0 else f"。已锁定 {LOCK_MINUTES} 分钟。")
    return False, msg, 401


@app.route("/api/edit-pw/verify", methods=["POST"])
@admin_required
def api_edit_pw_verify():
    data = request.get_json(silent=True) or request.form
    pw = data.get("password") or ""
    ok, res, code = _try_verify_edit_pw(pw)
    if ok:
        return jsonify(ok=True, ttl=edit_pw_ttl(), once_tok=res)
    return jsonify(ok=False, msg=res), code


@app.route("/edit-unlock", methods=["GET", "POST"])
@admin_required
def edit_unlock():
    nxt = safe_next(request.args.get("next") or request.form.get("next"))
    if not edit_pw_enabled() or is_edit_unlocked():
        return redirect(nxt)
    if request.method == "POST":
        ok, res, code = _try_verify_edit_pw(request.form.get("password") or "")
        if ok:
            flash("编辑密码验证通过。")
            return redirect(nxt)
        flash(res)
        return render_template("edit_unlock.html", next_url=nxt), code
    return render_template("edit_unlock.html", next_url=nxt)


@app.route("/edit-pw/lock", methods=["POST"])
@login_required
def edit_pw_lock():
    _clear_edit_unlock()
    flash("已重新锁定编辑权限。")
    return redirect(safe_next(request.form.get("next") or request.referrer))

# ---------- orders: list / filters / export ----------
def effective_qty(i):
    if i is None:
        return 0
    try:
        aq = i["actual_qty"] if "actual_qty" in i.keys() else None
    except Exception:
        aq = i.get("actual_qty") if isinstance(i, dict) else None
    if aq is not None:
        return aq
    try:
        return i["qty"] or 0
    except Exception:
        return (i.get("qty") if isinstance(i, dict) else 0) or 0


def order_lines(oid, sm=None):
    sm = sm if sm is not None else shipped_map(oid)
    today_d = date.today()
    today = today_d.isoformat()
    soon = (today_d + timedelta(days=7)).isoformat()
    out = []
    for i in q("SELECT * FROM items WHERE order_id=? ORDER BY id", (oid,)):
        shipped = sm.get(i["id"], 0)
        eff = effective_qty(i)
        remain = max(eff - shipped, 0)
        dd = i["delivery_date"] or ""
        due, due_label = "", ""
        if remain > 0 and dd:
            due = "overdue" if dd < today else ("soon" if dd <= soon else "")
            try:
                diff = (datetime.strptime(dd, "%Y-%m-%d").date() - today_d).days
                if diff < 0:
                    due_label = f"逾期{-diff}天"
                elif diff == 0:
                    due_label = "今天到期"
                elif diff <= 7:
                    due_label = f"剩{diff}天"
            except ValueError:
                pass
        out.append(dict(i=i, shipped=shipped, actual_qty=eff, remain=remain, due=due, due_label=due_label))
    return out


def _order_flow_info(o, lines):
    st = o["status"] or "待生产"
    miss_dw = any(x["remain"] > 0 and x["i"]["part_no"] and not find_drawings(x["i"]["part_no"]) for x in lines)
    remain = sum(x["remain"] for x in lines)
    if st == "已开票":
        return dict(step=5, hint="✅ 订单已完成（生产→出货→开票全流程完结）", action="", btn="", miss_dw=False)
    if st == "已出货":
        return dict(step=4, hint="下一步：已全部出货，请到「开票/对账」登记发票", action="invoicing", btn="去开票对账", miss_dw=False)
    if st in ("待发货", "部分出货") or (lines and all(x["i"]["line_status"] == "已完成" for x in lines) and remain > 0):
        return dict(step=3, hint="下一步：生产已完工，可打印送货单/麦头并「确认出货」", action="quick_ship", btn="📦 确认出货", miss_dw=miss_dw)
    if st == "生产中":
        tip = "（有零件缺图纸，可先传图纸）" if miss_dw else ""
        return dict(step=2, hint=f"下一步：车间生产中，完工后点「生产完毕·待发货」{tip}", action="finish_prod", btn="✔ 生产完毕·待发货", miss_dw=miss_dw)
    tip = "⚠ 缺图纸：建议先到图纸库上传，也可直接开始生产" if miss_dw else "下一步：点击「开始生产」推动订单进入生产"
    return dict(step=1, hint=tip, action="start_prod", btn="▶ 开始生产", miss_dw=miss_dw)


def order_rows(args):
    kw = (args.get("q") or "").strip()
    st = args.get("status") or ""
    cid = args.get("customer_id", type=int)
    d1, d2 = args.get("from") or "", args.get("to") or ""
    overdue = args.get("overdue") == "1"
    due7 = args.get("due7") == "1"
    sort = args.get("sort") or "due"
    sql = "SELECT o.* FROM orders o WHERE 1=1"; a = []
    if kw:
        sql += """ AND (o.po_no LIKE ? OR o.customer LIKE ? OR EXISTS
                 (SELECT 1 FROM items i WHERE i.order_id=o.id AND (i.part_no LIKE ? OR i.description LIKE ?)))"""
        a += [f"%{kw}%"] * 4
    if st:
        sql += " AND o.status=?"; a.append(st)
    if cid:
        sql += " AND o.customer_id=?"; a.append(cid)
    if d1:
        sql += " AND coalesce(nullif(o.po_date,''), substr(o.created,1,10)) >= ?"; a.append(d1)
    if d2:
        sql += " AND coalesce(nullif(o.po_date,''), substr(o.created,1,10)) <= ?"; a.append(d2)
    rows = []
    for o in q(sql + " ORDER BY o.id DESC", a):
        lines = order_lines(o["id"])
        open_dates = [x["i"]["delivery_date"] for x in lines if x["remain"] > 0 and x["i"]["delivery_date"]]
        r = dict(o=o, lines=lines, next_due=min(open_dates) if open_dates else "",
                 ordered=sum(x["i"]["qty"] or 0 for x in lines), shipped=sum(x["shipped"] for x in lines),
                 remain=sum(x["remain"] for x in lines),
                 overdue=any(x["due"] == "overdue" for x in lines),
                 soon=any(x["due"] == "soon" for x in lines),
                 flow=_order_flow_info(o, lines))
        if overdue and not r["overdue"]:
            continue
        if due7 and not (r["soon"] or r["overdue"]):
            continue
        rows.append(r)
    if sort in ("due", "due_desc"):
        rows.sort(key=lambda r: (r["next_due"] == "", r["next_due"]), reverse=False)
        if sort == "due_desc":
            rows = [r for r in rows if r["next_due"]][::-1] + [r for r in rows if not r["next_due"]]
    return rows, dict(q=kw, status=st, customer_id=cid, d1=d1, d2=d2, overdue=overdue, due7=due7, sort=sort)


@app.route("/orders")
@login_required
def index():
    from werkzeug.datastructures import MultiDict
    rows, f = order_rows(request.args)
    all_rows, _ = order_rows(MultiDict())
    tab_counts = {s: 0 for s in STATUSES}
    for r in all_rows:
        st = r["o"]["status"]
        if st in tab_counts:
            tab_counts[st] += 1
    tab_counts["all"] = len(all_rows)
    tab_counts["overdue"] = sum(1 for r in all_rows if r["overdue"])
    tab_counts["due7"] = sum(1 for r in all_rows if (r["soon"] or r["overdue"]))
    summary = dict(
        count=len(rows),
        ordered=sum(r["ordered"] for r in rows),
        shipped=sum(r["shipped"] for r in rows),
        remain=sum(r["remain"] for r in rows),
        total=sum((r["o"]["total"] or 0) for r in rows),
    )
    return render_template("index.html", rows=rows, f=f, customers=list_customers(),
                           summary=summary, tab_counts=tab_counts, qs=request.query_string.decode())


@app.route("/orders/export.xlsx")
@login_required
def orders_xlsx():
    from openpyxl import Workbook
    from openpyxl.styles import Font, PatternFill
    rows, _ = order_rows(request.args)
    show = can_prices()
    wb = Workbook(); ws = wb.active; ws.title = "订单"
    head = ["采购单号", "客户", "采购日期", "状态", "最早未交交期", "订购数量", "已出", "未交", "逾期"]
    if show:
        head += ["小计", "税", "总价", "币种"]
    ws.append(head)
    for r in rows:
        o = r["o"]
        row = [o["po_no"], o["customer"], o["po_date"], o["status"], r["next_due"], r["ordered"], r["shipped"], r["remain"],
               "是" if r["overdue"] else ""]
        if show:
            row += [o["subtotal"], o["tax"], o["total"], o["currency"]]
        ws.append(row)
    ws2 = wb.create_sheet("明细")
    head2 = ["采购单号", "客户", "项号", "零件号", "类型", "版本", "描述", "交期", "数量", "单位", "已出", "未交", "生产状态", "备注"]
    if show:
        head2 += ["单价", "净价", "小计"]
    ws2.append(head2)
    for r in rows:
        o = r["o"]
        for x in r["lines"]:
            i = x["i"]
            row = [o["po_no"], o["customer"], i["seq"], i["part_no"], i["type"], i["rev"], i["description"], i["delivery_date"],
                   i["qty"], i["unit"], x["shipped"], x["remain"], i["line_status"], i["note"] or ""]
            if show:
                row += [i["price"], i["net_price"], i["subtotal"]]
            ws2.append(row)
    fill = PatternFill("solid", fgColor="DDE5EA")
    for sh, widths in ((ws, (14, 28, 12, 10, 14, 10, 10, 10, 6, 12, 12, 12, 6)),
                       (ws2, (14, 28, 6, 20, 10, 6, 44, 12, 9, 6, 9, 9, 10, 16, 10, 10, 12))):
        for c in sh[1]:
            c.font = Font(bold=True); c.fill = fill
        for idx, w in enumerate(widths):
            sh.column_dimensions[chr(65 + idx)].width = w
        sh.freeze_panes = "A2"
    b = io.BytesIO(); wb.save(b)
    audit("导出订单Excel", "order", None, f"{len(rows)} 张订单")
    return Response(b.getvalue(), mimetype="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
                    headers={"Content-Disposition": f"attachment; filename=orders_{date.today().isoformat()}.xlsx"})


PO_PROMPT = ("你是采购单(PO)识别助手。从图片中提取并只返回JSON，字段: customer(客户/买方公司名), po_no(采购单号，常见格式如右上角“采购单: P900003”或“采购单号：...”中的P900003), "
             "version(版本号), po_date(采购单日期,YYYY-MM-DD), print_date(打印日期,YYYY-MM-DD), supplier_code(供应商编号), "
             "currency(币种), approver(审批人), subtotal(订单小计,数字), tax(税,数字), total(总价,数字), "
             "items:[{seq(项号),part_no(零件号),type(类型),rev(版本),description(描述),delivery_date(发货日期YYYY-MM-DD),"
             "qty(数量,数字),unit(单位),price(价格,数字),discount(折扣率,数字),net_price(净价,数字),subtotal(小计,数字)}]。"
             "没有的字段用null。")

def po_images(path):
    ext = os.path.splitext(path)[1].lower()
    if ext == ".pdf":
        import fitz
        doc = fitz.open(path)
        return [("image/png", doc[i].get_pixmap(dpi=150).tobytes("png")) for i in range(min(3, len(doc)))]
    mime = {".jpg": "image/jpeg", ".jpeg": "image/jpeg", ".png": "image/png", ".webp": "image/webp"}.get(ext)
    if not mime: return []
    return [(mime, open(path, "rb").read())]

def extract_po_vision(path):
    key = os.environ.get("OPENAI_API_KEY")
    if not key:
        return None, "未设置 OPENAI_API_KEY。"
    try:
        imgs = po_images(path)
        if not imgs:
            return None, "无法把文件转成图片。"
        content = [{"type": "text", "text": PO_PROMPT}] + [
            {"type": "image_url", "image_url": {"url": f"data:{m};base64,{base64.b64encode(b).decode()}"}} for m, b in imgs]
        body = json.dumps({"model": os.environ.get("OPENAI_MODEL", "gpt-4o-mini"),
                           "messages": [{"role": "user", "content": content}],
                           "response_format": {"type": "json_object"}}).encode()
        req = urllib.request.Request(os.environ.get("OPENAI_BASE_URL", "https://api.openai.com/v1") + "/chat/completions",
                                     body, {"Content-Type": "application/json", "Authorization": "Bearer " + key})
        r = json.load(urllib.request.urlopen(req, timeout=120))
        return json.loads(r["choices"][0]["message"]["content"]), "已通过图像识别提取，请仔细核对后确认。"
    except Exception as e:
        return None, f"图像识别失败（{e}）。"

def extract_po(path, orig_filename=None):
    """Primary: pdfplumber text layer. Optional fallback: OpenAI vision and filename PO fallback."""
    from po_parse import parse_text_pdf, po_from_filename
    fn_po = po_from_filename(orig_filename or os.path.basename(path))
    ext = os.path.splitext(path)[1].lower()
    if ext == ".pdf":
        try:
            data, msg = parse_text_pdf(path, orig_filename=orig_filename)
        except Exception as e:
            data, msg = None, f"文字层解析出错（{e}）。"
        good = data and data.get("items") and (data.get("po_no") or data.get("customer"))
        if good:
            if not data.get("po_no") and fn_po:
                data["po_no"] = fn_po
            return data, msg
        if os.environ.get("OPENAI_API_KEY"):
            vdata, vmsg = extract_po_vision(path)
            if vdata and vdata.get("items"):
                if not vdata.get("po_no") and fn_po:
                    vdata["po_no"] = fn_po
                return vdata, vmsg
        if not data and fn_po:
            data = {"po_no": fn_po}
        elif data and not data.get("po_no") and fn_po:
            data["po_no"] = fn_po
        return data, msg or "未能自动识别，请手工填写。"
    if os.environ.get("OPENAI_API_KEY"):
        vdata, vmsg = extract_po_vision(path)
        if vdata and not vdata.get("po_no") and fn_po:
            vdata["po_no"] = fn_po
        return vdata, vmsg
    return ({"po_no": fn_po} if fn_po else None), "图片采购单需要设置 OPENAI_API_KEY 才能自动识别；如客户提供文字层 PDF，上传即可自动识别。请手工填写。"

# ---------- orders: create / edit / review / view ----------
HEADER_FIELDS = [("po_no", "采购单号"), ("version", "版本号"), ("po_date", "采购单日期"), ("print_date", "打印日期"),
                 ("supplier_code", "供应商编号"), ("ship_to", "收货方编号"), ("currency", "币种"),
                 ("approver", "审批人"), ("approved_at", "审批时间"), ("cust_address", "客户地址"),
                 ("cust_tel", "客户电话"), ("cust_fax", "客户传真"),
                 ("subtotal", "订单小计"), ("tax", "税"), ("total", "总价"), ("note", "备注")]
MONEY_FIELDS = ("subtotal", "tax", "total")
ITEM_FIELDS = ["seq", "part_no", "type", "rev", "description", "delivery_date", "qty", "unit", "price",
               "discount", "net_price", "subtotal", "line_status", "note"]


def _fix_item(i):
    if i.get("net_price") is None and i.get("price") is not None:
        i["net_price"] = round(i["price"] * (1 - (i.get("discount") or 0) / 100.0), 4)
    if i.get("subtotal") is None and i.get("net_price") is not None and i.get("qty") is not None:
        i["subtotal"] = round(i["qty"] * i["net_price"], 2)
    if i.get("line_status") not in LINE_STATUSES:
        i["line_status"] = "待生产"
    return i


def read_order_form():
    f = request.form
    o = {k: (f.get(k) or "").strip() for k, _ in HEADER_FIELDS if k not in MONEY_FIELDS}
    o["customer_id"], o["customer"] = resolve_customer(f)
    for k in MONEY_FIELDS:
        o[k] = num(f.get(k))
    L = lambda n: f.getlist(n)
    parts = L("part_no")
    def col(name, i, default=""):
        v = L(name)
        return v[i] if i < len(v) else default
    items = []
    for i in range(len(parts)):
        if not parts[i].strip():
            continue
        items.append(_fix_item(dict(
            item_id=int(col("item_id", i) or 0) or None, seq=col("seq", i).strip(), part_no=parts[i].strip(),
            type=col("type", i).strip(), rev=col("rev", i).strip(), description=col("description", i).strip(),
            delivery_date=col("delivery_date", i).strip(), qty=num(col("qty", i), 0),
            actual_qty=num(col("actual_qty", i)), unit=col("unit", i).strip() or "PCS",
            price=num(col("price", i)), discount=num(col("discount", i), 0), net_price=num(col("net_price", i)),
            subtotal=num(col("isubtotal", i)), line_status=col("line_status", i) or "待生产", note=col("inote", i).strip())))
    for n, it in enumerate(items, 1):
        if not it["seq"]:
            it["seq"] = f"{n:03d}"
    if o["subtotal"] is None and items and any(i["subtotal"] for i in items):
        o["subtotal"] = round(sum(i["subtotal"] or 0 for i in items), 2)
    return o, items


def insert_items(oid, items):
    for i in items:
        _fix_item(i)
        ex("""INSERT INTO items(order_id,seq,part_no,type,rev,description,delivery_date,qty,actual_qty,unit,price,discount,net_price,subtotal,line_status,note)
           VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""", (oid, i.get("seq"), i.get("part_no"), i.get("type"), i.get("rev"),
              i.get("description"), i.get("delivery_date"), i.get("qty"), i.get("actual_qty"), i.get("unit") or "PCS", i.get("price"),
              i.get("discount"), i.get("net_price"), i.get("subtotal"), i.get("line_status") or "待生产", i.get("note") or ""))


def ensure_customer(name, contact="", phone="", address="", fax=""):
    name = (name or "").strip()
    if not name:
        return None, ""
    c = q("SELECT * FROM customers WHERE name=?", (name,), one=True)
    if c:
        for k, v in (("contact", contact), ("phone", phone), ("address", address), ("fax", fax)):
            if v and not c[k]:
                ex(f"UPDATE customers SET {k}=? WHERE id=?", (v, c["id"]))
        return c["id"], c["name"]
    cid = ex("INSERT INTO customers(name,contact,phone,address,fax,created) VALUES(?,?,?,?,?,?)",
             (name, contact or "", phone or "", address or "", fax or "", datetime.now().isoformat(timespec="seconds")))
    return cid, name


def upsert_products(items, customer_id=None):
    now = datetime.now().isoformat(timespec="seconds")
    for i in items:
        pn = (i.get("part_no") or "").strip()
        if not pn:
            continue
        sp = guess_specs(i.get("description"))
        p = q("SELECT * FROM products WHERE part_no=?", (pn,), one=True)
        if not p:
            ex("""INSERT INTO products(part_no,name,spec,material,thickness,process,default_price,unit,customer_id,created,updated)
                  VALUES(?,?,?,?,?,?,?,?,?,?,?)""", (pn, i.get("type") or "", i.get("description") or "", sp["material"],
                  sp["thickness"], sp["process"], i.get("price"), i.get("unit") or "PCS", customer_id, now, now))
            continue
        upd = {"default_price": i.get("price") if i.get("price") is not None else p["default_price"]}
        for k, v in (("name", i.get("type")), ("spec", i.get("description")), ("material", sp["material"]),
                     ("thickness", sp["thickness"]), ("process", sp["process"]), ("unit", i.get("unit")),
                     ("customer_id", customer_id)):
            if v and not p[k]:
                upd[k] = v
        upd["updated"] = now
        ex("UPDATE products SET " + ", ".join(f"{k}=?" for k in upd) + " WHERE id=?", (*upd.values(), p["id"]))


def _insert_order(o, items, pofile=None, status="待生产"):
    now = datetime.now().isoformat(timespec="seconds")
    oid = ex("""INSERT INTO orders(po_no,version,po_date,print_date,supplier_code,currency,approver,customer,
             customer_id,subtotal,tax,total,status,po_file,note,created,cust_address,cust_tel,cust_fax,ship_to,approved_at,updated)
             VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
             (o.get("po_no"), o.get("version"), o.get("po_date"), o.get("print_date"), o.get("supplier_code"),
              o.get("currency") or "CNY", o.get("approver"), o.get("customer"), o.get("customer_id"),
              o.get("subtotal"), o.get("tax"), o.get("total"), status, pofile, o.get("note") or "", now,
              o.get("cust_address") or "", o.get("cust_tel") or "", o.get("cust_fax") or "", o.get("ship_to") or "",
              o.get("approved_at") or "", now))
    insert_items(oid, items)
    create_line_drafts(oid)
    upsert_products(items, o.get("customer_id"))
    return oid


def _diff(old, new, fields):
    out = []
    for k, label in fields:
        a, b = old.get(k) if isinstance(old, dict) else old[k], new.get(k)
        if (a in (None, "") and b in (None, "")) or str(a) == str(b) or (num(a) is not None and num(a) == num(b)):
            continue
        out.append(f"{label}: {a if a not in (None, '') else '空'} → {b if b not in (None, '') else '空'}")
    return out


ITEM_LABELS = [("seq", "项号"), ("part_no", "零件号"), ("type", "类型"), ("rev", "版本"), ("description", "描述"),
               ("delivery_date", "交期"), ("qty", "数量"), ("actual_qty", "实际数量"), ("unit", "单位"), ("price", "单价"), ("discount", "折扣"),
               ("net_price", "净价"), ("subtotal", "小计"), ("line_status", "生产状态"), ("note", "备注")]


def save_order(oid, o, items):
    """Update header and sync lines (update / add / delete). Returns (ok, message)."""
    old = q("SELECT * FROM orders WHERE id=?", (oid,), one=True)
    existing = {r["id"]: r for r in q("SELECT * FROM items WHERE order_id=?", (oid,))}
    keep = {i["item_id"] for i in items if i.get("item_id") in existing}
    removed = [existing[k] for k in existing if k not in keep]
    for r in removed:
        if q("""SELECT 1 FROM ship_lines sl JOIN shipments s ON s.id=sl.shipment_id
                WHERE sl.item_id=? AND ifnull(s.is_draft,0)=0 AND ifnull(sl.qty,0)>0""", (r["id"],), one=True):
            return False, f"零件号 {r['part_no']} 已有出货记录，不能删除该行（可先删除对应出货记录）。"
    changes = _diff(dict(old), o, [("customer", "客户")] + HEADER_FIELDS)
    ex("""UPDATE orders SET po_no=?,version=?,po_date=?,print_date=?,supplier_code=?,currency=?,approver=?,customer=?,
       customer_id=?,subtotal=?,tax=?,total=?,note=?,cust_address=?,cust_tel=?,cust_fax=?,ship_to=?,approved_at=?,updated=? WHERE id=?""",
       (o["po_no"], o["version"], o["po_date"], o["print_date"], o["supplier_code"], o["currency"] or "CNY", o["approver"],
        o["customer"], o["customer_id"], o["subtotal"], o["tax"], o["total"], o["note"], o.get("cust_address", ""),
        o.get("cust_tel", ""), o.get("cust_fax", ""), o.get("ship_to", ""), o.get("approved_at", ""),
        datetime.now().isoformat(timespec="seconds"), oid))
    for r in removed:
        for d in q("""SELECT s.id FROM shipments s JOIN ship_lines sl ON sl.shipment_id=s.id
                      WHERE sl.item_id=? AND ifnull(s.is_draft,0)=1""", (r["id"],)):
            ex("DELETE FROM ship_lines WHERE shipment_id=?", (d["id"],)); ex("DELETE FROM shipments WHERE id=?", (d["id"],))
        ex("DELETE FROM ship_lines WHERE item_id=?", (r["id"],))
        ex("DELETE FROM items WHERE id=?", (r["id"],))
        changes.append(f"删除行 {r['seq']} {r['part_no']}")
    new_items = []
    for i in items:
        if i.get("item_id") in existing:
            ch = _diff(dict(existing[i["item_id"]]), i, ITEM_LABELS)
            if ch:
                changes.append(f"行 {i['part_no']}: " + "；".join(ch))
            ex("""UPDATE items SET seq=?,part_no=?,type=?,rev=?,description=?,delivery_date=?,qty=?,actual_qty=?,unit=?,price=?,
               discount=?,net_price=?,subtotal=?,line_status=?,note=? WHERE id=?""",
               (i["seq"], i["part_no"], i["type"], i["rev"], i["description"], i["delivery_date"], i["qty"],
                i.get("actual_qty"), i["unit"], i["price"], i["discount"], i["net_price"], i["subtotal"],
                i["line_status"], i["note"], i["item_id"]))
        else:
            new_items.append(i)
            changes.append(f"新增行 {i['seq']} {i['part_no']} ×{fmt_n(i['qty'])}")
    insert_items(oid, new_items)
    create_line_drafts(oid)
    upsert_products(items, o.get("customer_id"))
    recompute_status(oid)
    audit("修改订单", "order", oid, f"{o['po_no']}：" + ("；".join(changes) if changes else "无变化"))
    return True, "订单已保存。" + (f"（{len(changes)} 处修改）" if changes else "")


def _po_dict_from_extract(data):
    o = {k: (data.get(k) or "") for k in ("po_no", "version", "po_date", "print_date", "supplier_code", "currency",
                                          "approver", "approved_at", "ship_to", "note")}
    o["cust_address"], o["cust_tel"], o["cust_fax"] = data.get("address") or "", data.get("tel") or "", data.get("fax") or ""
    if data.get("customer"):
        o["customer_id"], o["customer"] = ensure_customer(data["customer"], phone=data.get("tel") or "",
                                                          address=data.get("address") or "", fax=data.get("fax") or "")
    else:
        o["customer_id"], o["customer"] = None, ""
    for k in MONEY_FIELDS:
        o[k] = num(data.get(k))
    return o


def _form_catalogs():
    custs = list_customers()
    cmap = {
        str(c["id"]): dict(
            name=c["name"] or "",
            address=c["address"] or "",
            phone=c["phone"] or "",
            fax=c["fax"] or "",
            payment_terms=c["payment_terms"] if "payment_terms" in c.keys() else "",
        )
        for c in custs
    }
    prods = q("SELECT part_no, name, spec, unit, default_price, material, thickness, process FROM products ORDER BY part_no")
    pmap = {
        p["part_no"]: dict(
            type=p["name"] or "",
            description=p["spec"] or "",
            unit=p["unit"] or "PCS",
            price=p["default_price"],
        )
        for p in prods
    }
    return custs, json.dumps(cmap, ensure_ascii=False), prods, json.dumps(pmap, ensure_ascii=False)


@app.route("/orders/new", methods=["GET", "POST"])
@admin_required
@edit_pw_required
def order_new():
    data, msg, pofile = {}, "", ""
    if request.method == "POST":
        f = request.files.get("po")
        if f and f.filename:
            pofile = save_file(f, "po")
            data, msg = extract_po(os.path.join(UPLOADS, "po", pofile), orig_filename=f.filename)
            data = data or {}
            if data.get("items"):
                o = _po_dict_from_extract(data)
                oid = _insert_order(o, data["items"], pofile)
                audit("上传采购单建单", "order", oid, f"{o.get('po_no')} {o.get('customer')}：{len(data['items'])} 行")
                flash(msg or "已根据采购单生成工单，请核对。")
                return redirect(url_for("order_review", oid=oid))
            msg = (msg or "未能自动识别") + " 请在下面补全后保存。"
        else:
            msg = "未选择文件，手工录入。"
    o = dict(data)
    if data:
        o.update(cust_address=data.get("address"), cust_tel=data.get("tel"), cust_fax=data.get("fax"))
    elif request.method == "GET":
        copy_id = request.args.get("copy_from", type=int)
        cid_arg = request.args.get("customer_id", type=int)
        if copy_id:
            src = q("SELECT * FROM orders WHERE id=?", (copy_id,), one=True)
            if src:
                o = {k: src[k] for k in src.keys() if k not in ("id", "po_no", "po_file", "created", "updated", "status", "approved_at")}
                o["po_date"] = date.today().isoformat()
                o["print_date"] = date.today().isoformat()
                src_items = [dict(r) | {"item_id": None, "line_status": "待生产"} for r in q("SELECT * FROM items WHERE order_id=? ORDER BY id", (copy_id,))]
                data["items"] = src_items
                msg = f"已从订单 {src['po_no'] or copy_id} 复制客户与产品明细，请填写新采购单号和交期后保存。"
        elif cid_arg:
            c = q("SELECT * FROM customers WHERE id=?", (cid_arg,), one=True)
            if c:
                o.update(customer_id=c["id"], customer=c["name"], cust_address=c["address"] or "",
                         cust_tel=c["phone"] or "", cust_fax=c["fax"] or "", po_date=date.today().isoformat())
        if not o.get("po_date"):
            o["po_date"] = date.today().isoformat()
    custs, custs_json, prods, prods_json = _form_catalogs()
    return render_template("order_form.html", o=o, items=data.get("items") or [{}], msg=msg,
                           pofile=pofile, action=url_for("order_create"), new=True,
                           show_upload=(request.method == "GET"), customers=custs,
                           customers_json=custs_json, products=prods, products_json=prods_json,
                           header_fields=HEADER_FIELDS, review=False, today=date.today().isoformat())


@app.route("/orders/create", methods=["POST"])
@admin_required
@edit_pw_required
def order_create():
    o, items = read_order_form()
    pofile = request.form.get("pofile") or None
    if pofile and not (FILE_NAME_RE.match(pofile) and os.path.isfile(os.path.join(UPLOADS, "po", pofile))):
        pofile = None
    oid = _insert_order(o, items, pofile)
    audit("新建订单", "order", oid, f"{o['po_no']} {o['customer']}：{len(items)} 行")
    return redirect(url_for("order_view", oid=oid))


def create_line_drafts(oid):
    """Reserve one 送货单号 per order line (pending shipment draft)."""
    items = q("SELECT * FROM items WHERE order_id=? ORDER BY id", (oid,))
    now = datetime.now().isoformat(timespec="seconds")
    sm = shipped_map(oid)
    for i in items:
        exists = q("""SELECT sl.id FROM ship_lines sl JOIN shipments s ON s.id=sl.shipment_id
                   WHERE s.order_id=? AND sl.item_id=? AND ifnull(s.is_draft,0)=1""", (oid, i["id"]), one=True)
        if exists:
            continue
        # already shipped (or over-shipped): don't open a new reserved number automatically
        if sm.get(i["id"], 0) >= (i["qty"] or 0):
            continue
        sid = ex("INSERT INTO shipments(order_id,ship_date,note,is_draft,created) VALUES(?,?,?,?,?)",
                 (oid, date.today().isoformat(), "", 1, now))
        ex("INSERT INTO ship_lines(shipment_id,item_id,qty,cartons,remark) VALUES(?,?,?,?,?)",
           (sid, i["id"], None, "", ""))
        srow = q("SELECT * FROM shipments WHERE id=?", (sid,), one=True)
        lines = q("SELECT * FROM ship_lines WHERE shipment_id=?", (sid,))
        ensure_line_delivery_nos(srow, lines)

def draft_for_item(oid, item_id):
    return q("""SELECT s.*, sl.id AS line_id, sl.qty, sl.cartons, sl.remark, sl.delivery_no AS line_no, sl.item_id
             FROM shipments s JOIN ship_lines sl ON sl.shipment_id=s.id
             WHERE s.order_id=? AND sl.item_id=? AND ifnull(s.is_draft,0)=1
             ORDER BY s.id LIMIT 1""", (oid, item_id), one=True)



def _order_form(oid, review):
    o = q("SELECT * FROM orders WHERE id=?", (oid,), one=True) or abort(404)
    if request.method == "POST":
        n, items = read_order_form()
        if not items:
            flash("至少保留一行明细。")
            return redirect(request.url)
        ok, msg = save_order(oid, n, items)
        flash(msg)
        if not ok:
            return redirect(request.url)
        return redirect(url_for("order_view", oid=oid))
    items = [dict(r) | {"item_id": r["id"]} for r in q("SELECT * FROM items WHERE order_id=? ORDER BY id", (oid,))]
    sm = shipped_map(oid)
    for i in items:
        i["_shipped"] = sm.get(i["id"], 0)
    msg = "请核对识别结果（抬头和每一行都可修改、增删），确认无误后进入工单。每条明细已预留送货单号。" if review else ""
    custs, custs_json, prods, prods_json = _form_catalogs()
    return render_template("order_form.html", o=o, items=items or [{}], msg=msg, pofile=o["po_file"] or "",
                           action=url_for("order_review" if review else "order_edit", oid=oid), new=False,
                           show_upload=False, customers=custs, customers_json=custs_json,
                           products=prods, products_json=prods_json, review=review, header_fields=HEADER_FIELDS,
                           today=date.today().isoformat())


@app.route("/orders/<int:oid>/edit", methods=["GET", "POST"])
@admin_required
@edit_pw_required
def order_edit(oid):
    return _order_form(oid, review=False)


@app.route("/orders/<int:oid>/review", methods=["GET", "POST"])
@admin_required
@edit_pw_required
def order_review(oid):
    return _order_form(oid, review=True)


@app.route("/orders/<int:oid>/po", methods=["POST"])
@admin_required
@edit_pw_required
def order_replace_po(oid):
    o = q("SELECT * FROM orders WHERE id=?", (oid,), one=True) or abort(404)
    f = request.files.get("po")
    if not (f and f.filename):
        flash("请选择新的采购单文件。")
        return redirect(request.referrer or url_for("order_view", oid=oid))
    name = save_file(f, "po")
    old = o["po_file"]
    ex("UPDATE orders SET po_file=?, updated=? WHERE id=?", (name, datetime.now().isoformat(timespec="seconds"), oid))
    detail = f"{o['po_no']}：替换原件 {f.filename}"
    if request.form.get("reparse") == "1":
        data, msg = extract_po(os.path.join(UPLOADS, "po", name), orig_filename=f.filename)
        if data and data.get("items"):
            nh = _po_dict_from_extract(data)
            sets = {k: v for k, v in nh.items() if v not in (None, "")}
            if sets:
                ex("UPDATE orders SET " + ", ".join(f"{k}=?" for k in sets) + " WHERE id=?", (*sets.values(), oid))
            real = q("SELECT 1 FROM shipments WHERE order_id=? AND ifnull(is_draft,0)=0", (oid,), one=True)
            if real:
                flash("已有出货记录：只更新了原件和抬头，明细未覆盖（请在编辑页手动调整）。")
            else:
                ex("DELETE FROM ship_lines WHERE shipment_id IN (SELECT id FROM shipments WHERE order_id=?)", (oid,))
                ex("DELETE FROM shipments WHERE order_id=?", (oid,))
                ex("DELETE FROM items WHERE order_id=?", (oid,))
                insert_items(oid, data["items"])
                create_line_drafts(oid)
                upsert_products(data["items"], nh.get("customer_id"))
                flash(f"已按新采购单重新识别：{len(data['items'])} 行明细。")
            detail += f"，重新识别 {len(data['items'])} 行"
            recompute_status(oid)
            audit("替换采购单原件", "order", oid, detail)
            return redirect(url_for("order_review", oid=oid))
        flash(f"新文件未能识别明细（{msg}），只替换了原件。")
    if old and old != name and FILE_NAME_RE.match(old):
        try:
            os.remove(os.path.join(UPLOADS, "po", old))
        except OSError:
            pass
    audit("替换采购单原件", "order", oid, detail)
    flash("采购单原件已替换。")
    return redirect(request.referrer or url_for("order_view", oid=oid))


@app.route("/orders/<int:oid>")
@login_required
def order_view(oid):
    o = q("SELECT * FROM orders WHERE id=?", (oid,), one=True) or abort(404)
    create_line_drafts(oid)
    sm = shipped_map(oid)
    its = []
    for x in order_lines(oid, sm):
        x["drawings"] = find_drawings(x["i"]["part_no"])
        x["draft"] = draft_for_item(oid, x["i"]["id"])
        x["product"] = q("SELECT id, material, thickness, process FROM products WHERE part_no=?", (x["i"]["part_no"],), one=True)
        its.append(x)
    confirmed = []
    for sh in q("SELECT * FROM shipments WHERE order_id=? AND ifnull(is_draft,0)=0 ORDER BY ship_date, id", (oid,)):
        lines = q("""SELECT sl.*, i.part_no, i.description, i.unit FROM ship_lines sl JOIN items i ON i.id=sl.item_id
                  WHERE sl.shipment_id=? ORDER BY sl.id""", (sh["id"],))
        nos = ensure_line_delivery_nos(sh, lines)
        lines = [dict(l) | {"delivery_no": nos[n]} for n, l in enumerate(lines)]
        confirmed.append(dict(s=sh, lines=lines, photos=q("SELECT * FROM photos WHERE shipment_id=?", (sh["id"],))))
    history = q("""SELECT * FROM audit_log WHERE (entity='order' AND entity_id=?) OR
                   (entity='shipment' AND entity_id IN (SELECT id FROM shipments WHERE order_id=?))
                   ORDER BY id DESC LIMIT 30""", (oid, oid))
    return render_template("order_view.html", o=o, cust=customer_of(o), its=its, ships=confirmed, history=history,
                           ordered=sum(x["i"]["qty"] or 0 for x in its), shipped=sum(x["shipped"] for x in its),
                           remain=sum(x["remain"] for x in its), flow=_order_flow_info(o, its))


@app.route("/orders/<int:oid>/advance", methods=["POST"])
@login_required
def order_advance(oid):
    o = q("SELECT * FROM orders WHERE id=?", (oid,), one=True) or abort(404)
    act = request.form.get("action") or ""
    if act == "start_prod":
        ex("UPDATE items SET line_status='生产中' WHERE order_id=? AND ifnull(line_status,'待生产')='待生产'", (oid,))
        ex("UPDATE orders SET status='生产中', updated=? WHERE id=?", (datetime.now().isoformat(timespec="seconds"), oid))
        audit("推进流程", "order", oid, f"{o['po_no']}: 开始生产")
        flash("已推动为「生产中」。")
    elif act == "finish_prod":
        ex("UPDATE items SET line_status='已完成' WHERE order_id=?", (oid,))
        recompute_status(oid)
        o2 = q("SELECT status FROM orders WHERE id=?", (oid,), one=True)
        if o2 and o2["status"] in ("待生产", "生产中"):
            ex("UPDATE orders SET status='待发货', updated=? WHERE id=?", (datetime.now().isoformat(timespec="seconds"), oid))
        audit("推进流程", "order", oid, f"{o['po_no']}: 生产完毕·待发货")
        flash("已标为「待发货」，可打印送货单/麦头或确认出货。")
    elif act == "quick_ship":
        return order_quick_ship(oid)
    nxt = request.form.get("next")
    return redirect(safe_next(nxt)) if nxt else redirect(url_for("order_view", oid=oid))


@app.route("/orders/<int:oid>/quick-ship", methods=["POST"])
@login_required
def order_quick_ship(oid):
    o = q("SELECT * FROM orders WHERE id=?", (oid,), one=True) or abort(404)
    create_line_drafts(oid)
    sm = shipped_map(oid)
    items = q("SELECT * FROM items WHERE order_id=? ORDER BY id", (oid,))
    ship_date = request.form.get("ship_date") or date.today().isoformat()
    to_ship = [(i, max(effective_qty(i) - sm.get(i["id"], 0), 0)) for i in items]
    to_ship = [(i, rem) for i, rem in to_ship if rem > 0]
    if not to_ship:
        flash("该订单全部明细已出齐。")
        return redirect(safe_next(request.form.get("next")) if request.form.get("next") else url_for("order_view", oid=oid))
    sid = ex("INSERT INTO shipments(order_id,ship_date,note,is_draft,created) VALUES(?,?,?,?,?)",
             (oid, ship_date, "一键确认出货", 0, datetime.now().isoformat(timespec="seconds")))
    for i, rem in to_ship:
        lid = ex("INSERT INTO ship_lines(shipment_id,item_id,qty,cartons,remark) VALUES(?,?,?,?,?)",
                 (sid, i["id"], rem, "", ""))
        d = draft_for_item(oid, i["id"])
        if d:
            no = d["line_no"] or d["delivery_no"]
            if no:
                ex("UPDATE ship_lines SET delivery_no=? WHERE id=?", (no, lid))
            ex("DELETE FROM ship_lines WHERE shipment_id=?", (d["id"],))
            ex("DELETE FROM shipments WHERE id=?", (d["id"],))
        ex("UPDATE items SET line_status='已完成' WHERE id=?", (i["id"],))
    lines2 = q("SELECT * FROM ship_lines WHERE shipment_id=?", (sid,))
    ensure_line_delivery_nos(q("SELECT * FROM shipments WHERE id=?", (sid,), one=True), lines2)
    recompute_status(oid)
    audit("确认出货", "shipment", sid, f"{o['po_no']}：整单 {len(to_ship)} 行")
    flash("已生成正式出货记录！现在可在发货清单、送货单、开票中查看。")
    nxt = request.form.get("next")
    return redirect(safe_next(nxt)) if nxt else redirect(url_for("order_view", oid=oid) + f"#s{sid}")


def _parse_id_list(*names):
    out = []
    for n in names:
        for raw in request.args.getlist(n):
            for tok in str(raw).split(","):
                tok = tok.strip()
                if tok.isdigit():
                    v = int(tok)
                    if v not in out:
                        out.append(v)
    return out


def _po_display(o):
    return ((o["po_no"] or "").strip() if o else "") or (f"LX-{o['id']:04d}" if o and "id" in o.keys() else "")


def _order_printable_lines(oid):
    create_line_drafts(oid)
    sm = shipped_map(oid)
    items = q("SELECT * FROM items WHERE order_id=? ORDER BY id", (oid,))
    out = []
    fake_s = {"ship_date": date.today().isoformat(), "note": ""}
    for i in items:
        eff = effective_qty(i)
        draft_qty = max(eff - sm.get(i["id"], 0), 0) or eff
        draft = draft_for_item(oid, i["id"])
        if draft:
            s_obj = q("SELECT * FROM shipments WHERE id=?", (draft["id"],), one=True)
            row = q("""SELECT sl.*, i.part_no, i.description, i.price, i.discount, i.net_price, i.unit, i.qty AS item_qty, i.actual_qty
                       FROM ship_lines sl JOIN items i ON i.id=sl.item_id WHERE sl.id=?""", (draft["line_id"],), one=True)
            if row:
                nos = ensure_line_delivery_nos(s_obj, [row])
                drow = dict(row) | {"delivery_no": nos[0], "qty": draft_qty, "item_id": i["id"]}
                out.append((s_obj, drow))
                continue
        conf = q("""SELECT sl.*, s.ship_date, s.note AS snote, s.id AS sid, i.part_no, i.description, i.price, i.discount, i.net_price, i.unit, i.qty AS item_qty, i.actual_qty
                    FROM ship_lines sl JOIN shipments s ON s.id=sl.shipment_id JOIN items i ON i.id=sl.item_id
                    WHERE sl.item_id=? AND ifnull(s.is_draft,0)=0 ORDER BY s.id DESC LIMIT 1""", (i["id"],), one=True)
        if conf:
            s_obj = q("SELECT * FROM shipments WHERE id=?", (conf["sid"],), one=True)
            nos = ensure_line_delivery_nos(s_obj, [conf])
            use_q = i["actual_qty"] if ("actual_qty" in i.keys() and i["actual_qty"] is not None) else conf["qty"]
            out.append((s_obj, dict(conf) | {"delivery_no": nos[0], "qty": use_q, "item_id": i["id"]}))
        else:
            no = alloc_delivery_nos(date.today().isoformat(), 1)[0]
            drow = dict(id=i["id"], item_id=i["id"], part_no=i["part_no"], description=i["description"], price=i["price"],
                        discount=i["discount"], net_price=i["net_price"], unit=i["unit"],
                        qty=eff, item_qty=eff, cartons="", remark="", delivery_no=no)
            out.append((fake_s, drow))
    return out


def _build_delivery_xlsx(sheet_items, show_prices=False):
    from openpyxl import Workbook
    from openpyxl.styles import Font, Alignment, Border, Side, PatternFill
    wb = Workbook()
    wb.remove(wb.active)
    thin = Side(style="thin", color="333333")
    bd = Border(left=thin, right=thin, top=thin, bottom=thin)
    hdr_fill = PatternFill("solid", fgColor="DDE5EA")
    sum_fill = PatternFill("solid", fgColor="F3F6F9")
    used_names = set()
    for idx, (o, cust, s_obj, sh) in enumerate(sheet_items, 1):
        raw_name = re.sub(r'[\\/*?:\[\]]', '_', sh["part"] or f"送货单{idx}")[:26] or f"送货单{idx}"
        name = raw_name
        k = 2
        while name in used_names:
            name = f"{raw_name[:25]}_{k}"; k += 1
        used_names.add(name)
        ws = wb.create_sheet(title=name)
        ws.page_setup.paperSize = ws.PAPERSIZE_A4
        ws.page_setup.orientation = ws.ORIENTATION_PORTRAIT
        po_str = _po_display(o)
        cust_name = (cust["name"] if cust and cust["name"] else (o["customer"] if o else "")) or "—"
        ship_dt = cn_date(s_obj["ship_date"] if s_obj else date.today().isoformat())
        ws.merge_cells("A1:I1")
        ws["A1"] = f"{COMPANY['name']}  送货单"
        ws["A1"].font = Font(bold=True, size=15)
        ws["A1"].alignment = Alignment(horizontal="center", vertical="center")
        ws.row_dimensions[1].height = 28

        ws.merge_cells("A2:D2"); ws["A2"] = f"收货单位：{cust_name}"
        ws.merge_cells("E2:G2"); ws["E2"] = f"采购单号：{po_str}"
        ws.merge_cells("H2:I2"); ws["H2"] = f"日期：{ship_dt}"
        ws.merge_cells("A3:D3"); ws["A3"] = f"送货方：{COMPANY['name']}"
        ws.merge_cells("E3:I3"); ws["E3"] = f"电话：{COMPANY['phone']}"
        ws.merge_cells("A4:I4"); ws["A4"] = f"送货地址：{COMPANY['addr']}"
        for rr in (2, 3, 4):
            ws.row_dimensions[rr].height = 20
            for cc in range(1, 10):
                ws.cell(rr, cc).font = Font(size=10)
                ws.cell(rr, cc).alignment = Alignment(vertical="center")

        headers = ["序号", "品名/零件号", "描述/规格", "数量", "单位", "箱数", "单价", "小计", "备注"]
        ws.append(headers)
        ws.row_dimensions[5].height = 22
        for cc in range(1, 10):
            c = ws.cell(5, cc)
            c.font = Font(bold=True, size=10)
            c.fill = hdr_fill
            c.border = bd
            c.alignment = Alignment(horizontal="center", vertical="center")

        for rno, r in enumerate(sh["rows"], 1):
            ws.append([
                rno, r["part"], r["desc"], r["qty_n"], r["unit"], r["boxes"],
                (r["price"] if show_prices else "/"),
                (r["amt"] if show_prices else "/"),
                r["remark"],
            ])
        for _ in range(3):
            ws.append(["", "", "", "", "", "", "", "", ""])
        last_row = ws.max_row
        for rr in range(6, last_row + 1):
            ws.row_dimensions[rr].height = 22
            for cc in range(1, 10):
                c = ws.cell(rr, cc)
                c.border = bd
                c.alignment = Alignment(horizontal=("left" if cc in (2, 3, 9) else "center"), vertical="center", wrap_text=True)

        ws.append(["合计", "", "", sh["total_qty"], "", sh["total_boxes"], "", (sh["total"] if show_prices else "/"), ""])
        sum_r = ws.max_row
        ws.merge_cells(start_row=sum_r, start_column=1, end_row=sum_r, end_column=3)
        ws.row_dimensions[sum_r].height = 22
        for cc in range(1, 10):
            c = ws.cell(sum_r, cc)
            c.font = Font(bold=True, size=10)
            c.fill = sum_fill
            c.border = bd
            c.alignment = Alignment(horizontal="center", vertical="center")

        if show_prices:
            ws.append([f"金额大写：{sh['total_cn']}"])
            ws.merge_cells(start_row=ws.max_row, start_column=1, end_row=ws.max_row, end_column=9)
        ws.append([f"说明：{DELIVERY_NOTE}"])
        ws.merge_cells(start_row=ws.max_row, start_column=1, end_row=ws.max_row, end_column=9)
        ws.append(["送货人（签字/盖章）：____________", "", "", "收货人（签字/盖章）：____________", "", "", "日期：____________", "", ""])
        sig_r = ws.max_row
        ws.merge_cells(start_row=sig_r, start_column=1, end_row=sig_r, end_column=3)
        ws.merge_cells(start_row=sig_r, start_column=4, end_row=sig_r, end_column=6)
        ws.merge_cells(start_row=sig_r, start_column=7, end_row=sig_r, end_column=9)
        ws.row_dimensions[sig_r].height = 26

        for col_letter, w in zip("ABCDEFGHI", (6, 20, 32, 10, 7, 7, 10, 12, 16)):
            ws.column_dimensions[col_letter].width = w
    b = io.BytesIO()
    wb.save(b)
    return b.getvalue()


@app.route("/orders/<int:oid>/delivery")
@login_required
def order_print_delivery(oid):
    o = q("SELECT * FROM orders WHERE id=?", (oid,), one=True) or abort(404)
    pairs = _order_printable_lines(oid)
    if not pairs:
        flash("该订单还没有明细行，请先添加明细。")
        return redirect(url_for("order_view", oid=oid))
    show = request.args.get("prices") == "1" and can_prices()
    style = request.args.get("style") or default_style()
    if style not in DELIVERY_STYLES:
        style = default_style()
    blank = 4 if style == "classic" else 3
    all_sheets = [_line_sheet(s_obj, l, show, blank) | {"item_id": l.get("item_id") or l["id"]} for s_obj, l in pairs]
    sel_ids = _parse_id_list("item", "items", "line")
    if sel_ids:
        sheets = [sh for sh in all_sheets if sh["item_id"] in sel_ids or sh["line_id"] in sel_ids]
    else:
        sheets = all_sheets
        sel_ids = [sh["item_id"] for sh in all_sheets]
    if not sheets:
        sheets = all_sheets
    sh0 = sheets[0]
    s0 = pairs[0][0]
    tpl = DELIVERY_STYLES[style][1]
    return render_template(
        tpl, s=s0, o=o, cust=customer_of(o), show=show, style=style, styles=DELIVERY_STYLES,
        note_std=DELIVERY_NOTE, sheets=sheets, all_sheets=all_sheets,
        sel_ids=sel_ids, select_param="item",
        xlsx_url=url_for("order_delivery_xlsx", oid=oid),
        line=(sel_ids[0] if len(sel_ids) == 1 and len(all_sheets) > 1 else None),
        n_sheets=len(all_sheets),
        rows=sh0["rows"], delivery_no=sh0["delivery_no"],
        total=sh0["total"], total_num=sh0["total_num"], total_cn=sh0["total_cn"],
        total_qty=sh0["total_qty"], total_boxes=sh0["total_boxes"], blank=sh0["blank"])


@app.route("/orders/<int:oid>/delivery.xlsx")
@login_required
def order_delivery_xlsx(oid):
    o = q("SELECT * FROM orders WHERE id=?", (oid,), one=True) or abort(404)
    pairs = _order_printable_lines(oid)
    if not pairs:
        flash("该订单还没有明细行。")
        return redirect(url_for("order_view", oid=oid))
    show = request.args.get("prices") == "1" and can_prices()
    sel_ids = _parse_id_list("item", "items", "line")
    cust = customer_of(o)
    sheet_items = []
    for s_obj, l in pairs:
        iid = l.get("item_id") or l["id"]
        if sel_ids and iid not in sel_ids and l["id"] not in sel_ids:
            continue
        sheet_items.append((o, cust, s_obj, _line_sheet(s_obj, l, show, 3)))
    if not sheet_items:
        sheet_items = [(o, cust, s_obj, _line_sheet(s_obj, l, show, 3)) for s_obj, l in pairs]
    data = _build_delivery_xlsx(sheet_items, show_prices=show)
    po_name = re.sub(r"[^A-Za-z0-9_\-]", "_", _po_display(o))
    audit("导出送货单Excel", "order", oid, f"{_po_display(o)}：{len(sheet_items)} 个工作表")
    return Response(data, mimetype="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
                    headers={"Content-Disposition": f"attachment; filename=delivery_{po_name}.xlsx"})


@app.route("/orders/<int:oid>/maitou")
@login_required
def order_print_maitou(oid):
    o = q("SELECT * FROM orders WHERE id=?", (oid,), one=True) or abort(404)
    pairs = _order_printable_lines(oid)
    po_str = _po_display(o)
    sel_ids = _parse_id_list("item", "items", "line")
    all_opts, all_labels = [], []
    if not sel_ids:
        sel_ids = [(l.get("item_id") or l["id"]) for _, l in pairs]
    for s_obj, l in pairs:
        oid_k = l.get("item_id") or l["id"]
        qv = l["qty"] if (l["qty"] is not None and l["qty"] > 0) else (l.get("item_qty") or 0)
        boxes_n, split_str, cl = _resolve_maitou_cartons(oid_k, qv, l["cartons"])
        ship_dt = cn_date(s_obj["ship_date"])
        all_opts.append(dict(id=oid_k, part_no=l["part_no"], qty=qv, boxes=boxes_n, split=split_str,
                             date=ship_dt, po=po_str))
        if oid_k in sel_ids:
            all_labels.extend(_maitou_labels_for_line(s_obj["ship_date"], po_str, l["part_no"], qv, cl, opt_id=oid_k))
    pages = _pack_maitou_pages(all_labels)
    return render_template("print_maitou.html", pages=pages, total_labels=len(all_labels), M=MT, tw=mt_width,
                           s=pairs[0][0] if pairs else {"ship_date": date.today().isoformat()}, o=o,
                           all_opts=all_opts, sel_ids=sel_ids, select_param="item")


@app.route("/orders/<int:oid>/workorder")
@login_required
def order_workorder(oid):
    o = q("SELECT * FROM orders WHERE id=?", (oid,), one=True) or abort(404)
    sm = shipped_map(oid)
    its = []
    for x in order_lines(oid, sm):
        x["product"] = q("SELECT id, material, thickness, process FROM products WHERE part_no=?", (x["i"]["part_no"],), one=True)
        x["drawings"] = find_drawings(x["i"]["part_no"])
        its.append(x)
    return render_template("print_workorder.html", o=o, cust=customer_of(o), its=its,
                           today=date.today().isoformat())


@app.route("/orders/<int:oid>/lines/<int:iid>/actual-qty", methods=["POST"])
@login_required
def line_actual_qty(oid, iid):
    i = q("SELECT * FROM items WHERE id=? AND order_id=?", (iid, oid), one=True) or abort(404)
    raw = (request.form.get("actual_qty") or "").strip()
    aq = num(raw) if raw != "" else None
    if raw != "" and (aq is None or aq < 0):
        flash("实际数量格式不正确。")
    else:
        ex("UPDATE items SET actual_qty=? WHERE id=?", (aq, iid))
        audit("修改实际数量", "order", oid, f"{i['part_no']}: {fmt_n(effective_qty(i))} → {fmt_n(aq) if aq is not None else '同订购数'}")
        flash(f"已更新 {i['part_no']} 实际数量为 {fmt_n(aq if aq is not None else i['qty'])}。")
    nxt = request.form.get("next")
    return redirect(safe_next(nxt)) if nxt else redirect(url_for("order_view", oid=oid) + f"#line{iid}")


@app.route("/orders/<int:oid>/actual-qty-all", methods=["POST"])
@login_required
def order_actual_qty_all(oid):
    q("SELECT id FROM orders WHERE id=?", (oid,), one=True) or abort(404)
    items = q("SELECT * FROM items WHERE order_id=? ORDER BY id", (oid,))
    changed = []
    for i in items:
        key = f"actual_qty_{i['id']}"
        if key not in request.form:
            continue
        raw = (request.form.get(key) or "").strip()
        aq = num(raw) if raw != "" else None
        if raw != "" and (aq is None or aq < 0):
            flash(f"{i['part_no']} 实际数量格式不正确，已跳过。")
            continue
        old_val = i["actual_qty"]
        if aq != old_val:
            ex("UPDATE items SET actual_qty=? WHERE id=?", (aq, i["id"]))
            changed.append(f"{i['part_no']}: {fmt_n(effective_qty(i))} → {fmt_n(aq) if aq is not None else '同订购数'}")
    if changed:
        audit("批量修改实际数量", "order", oid, "；".join(changed))
        flash(f"已一键保存 {len(changed)} 项实际数量。")
    else:
        flash("实际数量已核对保存（无变化）。")
    return redirect(url_for("order_view", oid=oid))


@app.route("/orders/<int:oid>/lines/<int:iid>/status", methods=["POST"])
@login_required
def line_status(oid, iid):
    i = q("SELECT * FROM items WHERE id=? AND order_id=?", (iid, oid), one=True) or abort(404)
    st = request.form.get("line_status")
    if st in LINE_STATUSES and st != i["line_status"]:
        ex("UPDATE items SET line_status=? WHERE id=?", (st, iid))
        o = q("SELECT status FROM orders WHERE id=?", (oid,), one=True)
        if st in ("生产中", "已完成") and o["status"] == "待生产":
            ex("UPDATE orders SET status='生产中' WHERE id=?", (oid,))
        audit("生产状态", "order", oid, f"{i['part_no']}: {i['line_status']} → {st}")
    return redirect(url_for("order_view", oid=oid) + f"#line{iid}")


@app.route("/orders/<int:oid>/status", methods=["POST"])
@login_required
def order_status(oid):
    o = q("SELECT * FROM orders WHERE id=?", (oid,), one=True) or abort(404)
    st = request.form.get("status")
    if st in STATUSES and st != o["status"]:
        ex("UPDATE orders SET status=? WHERE id=?", (st, oid))
        if st == "生产中":
            ex("UPDATE items SET line_status='生产中' WHERE order_id=? AND ifnull(line_status,'待生产')='待生产'", (oid,))
        elif st == "待发货":
            ex("UPDATE items SET line_status='已完成' WHERE order_id=?", (oid,))
        audit("订单状态", "order", oid, f"{o['po_no']}: {o['status']} → {st}")
    nxt = request.form.get("next")
    return redirect(safe_next(nxt)) if nxt else redirect(url_for("order_view", oid=oid))


@app.route("/orders/<int:oid>/delete", methods=["POST"])
@admin_required
@edit_pw_required
def order_delete(oid):
    o = q("SELECT * FROM orders WHERE id=?", (oid,), one=True) or abort(404)
    if request.form.get("confirm") != (o["po_no"] or "删除"):
        flash(f"请输入采购单号「{o['po_no'] or '删除'}」确认删除。")
        return redirect(url_for("order_view", oid=oid))
    for s in q("SELECT id FROM shipments WHERE order_id=?", (oid,)):
        for p in q("SELECT filename FROM photos WHERE shipment_id=?", (s["id"],)):
            try: os.remove(os.path.join(UPLOADS, "photos", p["filename"]))
            except OSError: pass
        ex("DELETE FROM ship_lines WHERE shipment_id=?", (s["id"],)); ex("DELETE FROM photos WHERE shipment_id=?", (s["id"],))
    n_items = len(q("SELECT id FROM items WHERE order_id=?", (oid,)))
    ex("DELETE FROM shipments WHERE order_id=?", (oid,)); ex("DELETE FROM items WHERE order_id=?", (oid,))
    ex("DELETE FROM orders WHERE id=?", (oid,))
    if o["po_file"] and FILE_NAME_RE.match(o["po_file"]):
        try: os.remove(os.path.join(UPLOADS, "po", o["po_file"]))
        except OSError: pass
    audit("删除订单", "order", oid, f"{o['po_no']} {o['customer']}（{n_items} 行，总价 {fmt_n(o['total'], 2)}）")
    flash(f"已删除订单 {o['po_no'] or '(无单号)'}")
    nxt = request.form.get("next")
    return redirect(safe_next(nxt)) if nxt else redirect(url_for("index"))


# ---------- shipping ----------
@app.route("/orders/<int:oid>/ship", methods=["GET", "POST"])
@login_required
def ship_new(oid):
    o = q("SELECT * FROM orders WHERE id=?", (oid,), one=True) or abort(404)
    items = q("SELECT * FROM items WHERE order_id=? ORDER BY id", (oid,))
    sm = shipped_map(oid)
    if request.method == "POST":
        f = request.form
        sid = ex("INSERT INTO shipments(order_id,ship_date,note,created) VALUES(?,?,?,?)",
                 (oid, f.get("ship_date") or date.today().isoformat(), f.get("note", "").strip(),
                  datetime.now().isoformat(timespec="seconds")))
        n = 0
        for i in items:
            qty = num(f.get(f"qty_{i['id']}"), 0)
            cartons = f.get(f"cartons_{i['id']}", "").strip()
            cl = cartons_list(cartons)
            if cl and not qty: qty = sum(cl)
            if qty and qty > 0:
                lid = ex("INSERT INTO ship_lines(shipment_id,item_id,qty,cartons,remark) VALUES(?,?,?,?,?)",
                   (sid, i["id"], qty, cartons, f.get(f"remark_{i['id']}", "").strip())); n += 1
                d = draft_for_item(oid, i["id"])
                if d:
                    no = d["line_no"] or d["delivery_no"]
                    if no:
                        ex("UPDATE ship_lines SET delivery_no=? WHERE id=?", (no, lid))
                    ex("DELETE FROM ship_lines WHERE shipment_id=?", (d["id"],))
                    ex("DELETE FROM shipments WHERE id=?", (d["id"],))
        if not n:
            ex("DELETE FROM shipments WHERE id=?", (sid,)); flash("请至少填写一行出货数量"); return redirect(request.url)
        add_photos(sid)
        recompute_status(oid)
        audit("新建出货", "shipment", sid, f"{o['po_no']}：{n} 行")
        return redirect(url_for("order_view", oid=oid) + f"#s{sid}")
    return render_template("ship_form.html", o=o, items=items, sm=sm, today=date.today().isoformat())

def get_shipment(sid):
    s = q("SELECT * FROM shipments WHERE id=?", (sid,), one=True) or abort(404)
    o = q("SELECT * FROM orders WHERE id=?", (s["order_id"],), one=True)
    lines = q("""SELECT sl.*, i.part_no, i.description, i.price, i.discount, i.net_price, i.unit, i.qty AS item_qty, i.actual_qty FROM ship_lines sl
              JOIN items i ON i.id=sl.item_id WHERE sl.shipment_id=? ORDER BY sl.id""", (sid,))
    return s, o, lines

@app.route("/shipments/<int:sid>/photos", methods=["POST"])
@login_required
def photos_add(sid):
    s = q("SELECT * FROM shipments WHERE id=?", (sid,), one=True) or abort(404)
    add_photos(sid)
    return redirect(url_for("order_view", oid=s["order_id"]) + f"#s{sid}")

@app.route("/photos/<int:pid>/delete", methods=["POST"])
@admin_required
@edit_pw_required
def photo_delete(pid):
    p = q("SELECT p.*, s.order_id FROM photos p JOIN shipments s ON s.id=p.shipment_id WHERE p.id=?", (pid,), one=True) or abort(404)
    try: os.remove(os.path.join(UPLOADS, "photos", p["filename"]))
    except OSError: pass
    ex("DELETE FROM photos WHERE id=?", (pid,))
    audit("删除照片", "shipment", p["shipment_id"], p["filename"])
    return redirect(url_for("order_view", oid=p["order_id"]) + f"#s{p['shipment_id']}")

@app.route("/shipments/<int:sid>/delete", methods=["POST"])
@admin_required
@edit_pw_required
def ship_delete(sid):
    s = q("SELECT * FROM shipments WHERE id=?", (sid,), one=True) or abort(404)
    desc = "; ".join(f"{l['part_no']} ×{fmt_n(l['qty'])} {l['delivery_no'] or ''}" for l in q(
        "SELECT sl.*, i.part_no FROM ship_lines sl JOIN items i ON i.id=sl.item_id WHERE sl.shipment_id=?", (sid,)))
    for p in q("SELECT filename FROM photos WHERE shipment_id=?", (sid,)):
        if FILE_NAME_RE.match(p["filename"] or ""):
            try: os.remove(os.path.join(UPLOADS, "photos", p["filename"]))
            except OSError: pass
    audit("删除出货", "shipment", sid, f"{s['ship_date']}：{desc}")
    ex("DELETE FROM ship_lines WHERE shipment_id=?", (sid,)); ex("DELETE FROM photos WHERE shipment_id=?", (sid,))
    ex("DELETE FROM shipments WHERE id=?", (sid,)); recompute_status(s["order_id"])
    return redirect(url_for("order_view", oid=s["order_id"]))

# ---------- printables ----------
DELIVERY_STYLES = {
    "classic": ("原版", "print_delivery.html"),
    "A": ("A 图纸标题栏", "print_delivery_A.html"),
    "B": ("B 折弯板件", "print_delivery_B.html"),
    "C": ("C 角尺精密", "print_delivery_C.html"),
}
DELIVERY_NOTE = "请当面点清数量，如有异议请于3日内提出。本单仅作交货凭证，不作为发票。"

def _line_sheet(s, l, show, blank):
    eff = l["actual_qty"] if ("actual_qty" in l.keys() and l["actual_qty"] is not None) else (l["item_qty"] if "item_qty" in l.keys() else 0)
    qty_val = l["qty"] if (l["qty"] is not None and l["qty"] > 0) else eff
    up = l["price"] if l["price"] is not None else l["net_price"]
    up = (up or 0) * (1 - (l["discount"] or 0) / 100.0)
    amt = up * (qty_val or 0)
    cl = cartons_list(l["cartons"])
    boxes = len(cl) if cl else None
    row = dict(
        part=l["part_no"], desc=l["description"] or "", qty=fmt_n(qty_val), qty_n=qty_val or 0,
        unit=l["unit"] or "", boxes=str(boxes) if boxes else "/",
        price=(fmt_n(up, 4).rstrip("0").rstrip(".") if show else "/"),
        amt=(fmt_n(amt, 2) if show else "/"),
        remark=l["remark"] or s["note"] or "")
    return dict(
        line_id=l["id"], part=l["part_no"], delivery_no=l["delivery_no"],
        rows=[row], total=fmt_n(amt, 2), total_num=amt,
        total_cn=cn_money(amt) if show else "/",
        total_qty=fmt_n(qty_val or 0),
        total_boxes=(fmt_n(boxes) if boxes else "/"),
        blank=blank)

@app.route("/shipments/<int:sid>/delivery")
@login_required
def print_delivery(sid):
    s, o, lines = get_shipment(sid)
    if not lines:
        abort(404)
    show = request.args.get("prices") == "1" and can_prices()
    style = request.args.get("style") or default_style()
    if style not in DELIVERY_STYLES:
        style = default_style()
    nos = ensure_line_delivery_nos(s, lines)
    # refresh delivery_no on rows after assign
    lines = [dict(l) | {"delivery_no": nos[i]} for i, l in enumerate(lines)]
    blank = 4 if style == "classic" else 3
    all_sheets = [_line_sheet(s, l, show, blank) for l in lines]
    sel_ids = _parse_id_list("line", "lines", "item")
    sheets = [sh for sh in all_sheets if sh["line_id"] in sel_ids] if sel_ids else all_sheets
    if not sheets:
        abort(404)
    if not sel_ids:
        sel_ids = [sh["line_id"] for sh in all_sheets]
    # first sheet vars kept for templates that still read them at top-level (title, etc.)
    sh0 = sheets[0]
    tpl = DELIVERY_STYLES[style][1]
    return render_template(
        tpl, s=s, o=o, cust=customer_of(o), show=show, style=style, styles=DELIVERY_STYLES,
        note_std=DELIVERY_NOTE, sheets=sheets, all_sheets=all_sheets,
        sel_ids=sel_ids, select_param="line",
        xlsx_url=url_for("shipment_delivery_xlsx", sid=sid),
        line=(sel_ids[0] if len(sel_ids) == 1 and len(all_sheets) > 1 else None), n_sheets=len(all_sheets),
        rows=sh0["rows"], delivery_no=sh0["delivery_no"],
        total=sh0["total"], total_num=sh0["total_num"], total_cn=sh0["total_cn"],
        total_qty=sh0["total_qty"], total_boxes=sh0["total_boxes"], blank=sh0["blank"])


@app.route("/shipments/<int:sid>/delivery.xlsx")
@login_required
def shipment_delivery_xlsx(sid):
    s, o, lines = get_shipment(sid)
    if not lines:
        abort(404)
    show = request.args.get("prices") == "1" and can_prices()
    nos = ensure_line_delivery_nos(s, lines)
    lines = [dict(l) | {"delivery_no": nos[i]} for i, l in enumerate(lines)]
    sel_ids = _parse_id_list("line", "lines", "item")
    chosen = [l for l in lines if not sel_ids or l["id"] in sel_ids] or lines
    cust = customer_of(o)
    sheet_items = [(o, cust, s, _line_sheet(s, l, show, 3)) for l in chosen]
    data = _build_delivery_xlsx(sheet_items, show_prices=show)
    po_name = re.sub(r"[^A-Za-z0-9_\-]", "_", _po_display(o))
    audit("导出送货单Excel", "shipment", sid, f"{_po_display(o)}：{len(sheet_items)} 个工作表")
    return Response(data, mimetype="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
                    headers={"Content-Disposition": f"attachment; filename=delivery_{po_name}_{sid}.xlsx"})


# 麦头 geometry measured from /workspace/maitou.dxf (mm; origin = page top-left)
MT = dict(x0=17.5, y0=13.5, w=80, h=60, pitch_x=95, pitch_y=70, hdr=15.41, row=11.08, col=21.61)

def mt_width(t, size):
    t = "" if t is None else str(t)
    return sum(size * (1.0 if ord(c) > 255 else 0.58) for c in t)


def _even_split(total_qty, n):
    n = max(1, min(int(n or 1), 200))
    if n == 1:
        return [total_qty]
    total_qty = total_qty or 0
    if abs(total_qty - round(total_qty)) < 1e-6:
        base, rem = divmod(int(round(total_qty)), n)
        return [base + (1 if k < rem else 0) for k in range(n)]
    each = round(total_qty / n, 2)
    res = [each] * (n - 1)
    res.append(round(total_qty - sum(res), 2))
    return res


def _resolve_maitou_cartons(opt_id, qty_val, default_cartons):
    boxes_n = request.args.get(f"boxes_{opt_id}", type=int)
    raw_split = (request.args.get(f"split_{opt_id}") or "").strip()
    split_list = cartons_list(raw_split)
    base_list = cartons_list(default_cartons) or [qty_val]
    if boxes_n is not None and boxes_n >= 1:
        boxes_n = min(boxes_n, 200)
        if split_list and len(split_list) == boxes_n:
            cl = split_list
        else:
            cl = _even_split(qty_val, boxes_n)
    elif split_list:
        cl = split_list
    else:
        cl = base_list
    return len(cl), "+".join(fmt_n(c) for c in cl), cl


def _maitou_labels_for_line(ship_date, po_str, part_no, qty_val, cartons, opt_id=None):
    cl = cartons if isinstance(cartons, list) else (cartons_list(cartons) or [qty_val])
    d_str = cn_date(ship_date)
    return [
        dict(date=d_str, po=po_str, part=part_no, qty=f"{fmt_n(c)}pcs", qty_num=fmt_n(c),
             opt_id=opt_id, box_idx=idx)
        for idx, c in enumerate(cl)
    ]


def _pack_maitou_pages(labels):
    """Pack up to 8 Maitou labels (2 cols x 4 rows, 80x60mm 1:1) per A4 page."""
    return [labels[i:i + 8] for i in range(0, len(labels), 8)] or [[]]


@app.route("/shipments/<int:sid>/maitou")
@login_required
def print_maitou(sid):
    s, o, lines = get_shipment(sid)
    sel_ids = _parse_id_list("line", "lines", "item")
    if sel_ids and not any(l["id"] in sel_ids for l in lines):
        abort(404)
    if not sel_ids:
        sel_ids = [l["id"] for l in lines]
    po_str = _po_display(o)
    ship_dt = cn_date(s["ship_date"])
    all_opts, all_labels = [], []
    for l in lines:
        eff = l["actual_qty"] if ("actual_qty" in l.keys() and l["actual_qty"] is not None) else (l["item_qty"] if "item_qty" in l.keys() else 0)
        qv = l["qty"] if (l["qty"] is not None and l["qty"] > 0) else eff
        boxes_n, split_str, cl = _resolve_maitou_cartons(l["id"], qv, l["cartons"])
        all_opts.append(dict(id=l["id"], part_no=l["part_no"], qty=qv, boxes=boxes_n, split=split_str,
                             date=ship_dt, po=po_str))
        if l["id"] in sel_ids:
            all_labels.extend(_maitou_labels_for_line(s["ship_date"], po_str, l["part_no"], qv, cl, opt_id=l["id"]))
    pages = _pack_maitou_pages(all_labels)
    return render_template("print_maitou.html", pages=pages, total_labels=len(all_labels), M=MT, tw=mt_width, s=s, o=o,
                           all_opts=all_opts, sel_ids=sel_ids, select_param="line")

# ---------- drawings ----------
@app.route("/drawings", methods=["GET", "POST"])
@login_required
def drawings():
    if request.method == "POST":
        if not is_admin():
            abort(403)
        n = 0
        for f in request.files.getlist("files"):
            if not f.filename:
                continue
            try:
                name = save_file(f, "drawings")
            except UploadError as e:
                flash(str(e)); continue
            stem = os.path.splitext(os.path.basename(f.filename.replace("\\", "/")))[0]
            ex("INSERT INTO drawings(part_key,filename,orig,created) VALUES(?,?,?,?)",
               (norm(stem), name, os.path.basename(f.filename.replace("\\", "/")), datetime.now().isoformat(timespec="seconds"))); n += 1
        if n:
            audit("上传图纸", "drawing", None, f"{n} 个")
            flash(f"已上传 {n} 个图纸")
        return redirect(url_for("drawings"))
    kw = request.args.get("q", "").strip()
    ds = q("SELECT * FROM drawings WHERE orig LIKE ? OR part_key LIKE ? ORDER BY orig", (f"%{kw}%", f"%{norm(kw)}%"))
    return render_template("drawings.html", ds=ds, kw=kw, exts="、".join(sorted(e[1:] for e in UPLOAD_EXT["drawings"])))


@app.route("/drawings/<int:did>/delete", methods=["POST"])
@admin_required
def drawing_delete(did):
    d = q("SELECT * FROM drawings WHERE id=?", (did,), one=True) or abort(404)
    if FILE_NAME_RE.match(d["filename"] or ""):
        try: os.remove(os.path.join(UPLOADS, "drawings", d["filename"]))
        except OSError: pass
    ex("DELETE FROM drawings WHERE id=?", (did,))
    audit("删除图纸", "drawing", did, d["orig"])
    return redirect(request.referrer or url_for("drawings"))


# ---------- 产品资料 (part master) ----------
PRODUCT_FIELDS = [("part_no", "零件号"), ("name", "名称/类型"), ("spec", "规格/描述"), ("material", "材质"),
                  ("thickness", "厚度(mm)"), ("process", "工艺（折弯/焊接/表面处理）"), ("default_price", "默认单价"),
                  ("unit", "单位"), ("note", "备注")]


@app.route("/products")
@login_required
def products():
    kw = (request.args.get("q") or "").strip()
    sql, a = "SELECT p.*, c.name AS cname FROM products p LEFT JOIN customers c ON c.id=p.customer_id WHERE 1=1", []
    if kw:
        sql += " AND (p.part_no LIKE ? OR p.name LIKE ? OR p.spec LIKE ? OR p.material LIKE ? OR p.process LIKE ?)"
        a += [f"%{kw}%"] * 5
    rows = []
    for p in q(sql + " ORDER BY p.part_no", a):
        n = q("SELECT COUNT(DISTINCT order_id) c FROM items WHERE part_no=?", (p["part_no"],), one=True)["c"]
        rows.append(dict(p=p, drawings=find_drawings(p["part_no"]), n_orders=n))
    return render_template("products.html", rows=rows, kw=kw)


def _product_form_read():
    f = request.form
    d = {k: (f.get(k) or "").strip() for k, _ in PRODUCT_FIELDS}
    d["default_price"] = num(d["default_price"])
    d["customer_id"] = num(f.get("customer_id"))
    d["customer_id"] = int(d["customer_id"]) if d["customer_id"] else None
    return d


@app.route("/products/new", methods=["GET", "POST"])
@admin_required
def product_new():
    if request.method == "POST":
        d = _product_form_read()
        if not d["part_no"]:
            flash("请填写零件号")
        elif q("SELECT 1 FROM products WHERE part_no=?", (d["part_no"],), one=True):
            flash("该零件号已存在")
        else:
            now = datetime.now().isoformat(timespec="seconds")
            pid = ex("""INSERT INTO products(part_no,name,spec,material,thickness,process,default_price,unit,note,customer_id,created,updated)
                        VALUES(?,?,?,?,?,?,?,?,?,?,?,?)""", (d["part_no"], d["name"], d["spec"], d["material"], d["thickness"],
                        d["process"], d["default_price"], d["unit"] or "PCS", d["note"], d["customer_id"], now, now))
            audit("新增产品", "product", pid, d["part_no"])
            return redirect(url_for("product_view", pid=pid))
        return render_template("product_form.html", p=d, drawings=[], lines=[], customers=list_customers(), fields=PRODUCT_FIELDS)
    return render_template("product_form.html", p={}, drawings=[], lines=[], customers=list_customers(), fields=PRODUCT_FIELDS)


@app.route("/products/<int:pid>", methods=["GET", "POST"])
@login_required
def product_view(pid):
    p = q("SELECT * FROM products WHERE id=?", (pid,), one=True) or abort(404)
    if request.method == "POST":
        if not is_admin():
            abort(403)
        d = _product_form_read()
        if not d["part_no"]:
            flash("请填写零件号")
        elif q("SELECT 1 FROM products WHERE part_no=? AND id<>?", (d["part_no"], pid), one=True):
            flash("该零件号已存在")
        else:
            ch = _diff(dict(p), d, PRODUCT_FIELDS)
            ex("""UPDATE products SET part_no=?,name=?,spec=?,material=?,thickness=?,process=?,default_price=?,unit=?,note=?,
                  customer_id=?,updated=? WHERE id=?""", (d["part_no"], d["name"], d["spec"], d["material"], d["thickness"],
                  d["process"], d["default_price"], d["unit"] or "PCS", d["note"], d["customer_id"],
                  datetime.now().isoformat(timespec="seconds"), pid))
            audit("修改产品", "product", pid, f"{d['part_no']}：" + ("；".join(ch) or "无变化"))
            flash("产品资料已保存")
            return redirect(url_for("product_view", pid=pid))
    lines = q("""SELECT i.*, o.po_no, o.customer, o.id AS oid FROM items i JOIN orders o ON o.id=i.order_id
                 WHERE i.part_no=? ORDER BY o.id DESC LIMIT 50""", (p["part_no"],))
    return render_template("product_form.html", p=p, drawings=find_drawings(p["part_no"]), lines=lines,
                           customers=list_customers(), fields=PRODUCT_FIELDS)


@app.route("/products/<int:pid>/drawing", methods=["POST"])
@admin_required
def product_drawing(pid):
    p = q("SELECT * FROM products WHERE id=?", (pid,), one=True) or abort(404)
    n = 0
    for f in request.files.getlist("files"):
        if not f.filename:
            continue
        name = save_file(f, "drawings")
        ext = os.path.splitext(f.filename)[1].lower()
        ex("INSERT INTO drawings(part_key,filename,orig,created) VALUES(?,?,?,?)",
           (norm(p["part_no"]), name, p["part_no"] + ext, datetime.now().isoformat(timespec="seconds"))); n += 1
    if n:
        audit("上传图纸", "product", pid, f"{p['part_no']}：{n} 个")
        flash(f"已上传 {n} 个图纸")
    return redirect(url_for("product_view", pid=pid))


@app.route("/products/<int:pid>/delete", methods=["POST"])
@admin_required
def product_delete(pid):
    p = q("SELECT * FROM products WHERE id=?", (pid,), one=True) or abort(404)
    ex("DELETE FROM products WHERE id=?", (pid,))
    audit("删除产品", "product", pid, p["part_no"])
    flash(f"已删除产品资料 {p['part_no']}（订单明细和图纸不受影响）")
    return redirect(url_for("products"))

# ---------- invoicing (admin: shows prices) ----------
def shipment_amount(sid, o=None):
    amt = 0
    for l in q("SELECT sl.qty, i.price, i.discount, i.net_price FROM ship_lines sl JOIN items i ON i.id=sl.item_id WHERE sl.shipment_id=?", (sid,)):
        amt += (l["qty"] or 0) * unit_net(l)
    return amt


@app.route("/invoicing", methods=["GET", "POST"])
@admin_required
def invoicing():
    if request.method == "POST":
        no = (request.form.get("invoice_no") or "").strip()
        dt = request.form.get("invoice_date") or date.today().isoformat()
        oids, sids = set(), []
        for sid in request.form.getlist("sid"):
            s = q("SELECT order_id FROM shipments WHERE id=?", (sid,), one=True)
            if s:
                oids.add(s["order_id"]); sids.append(sid)
                ex("UPDATE shipments SET invoiced=1, invoice_no=?, invoice_date=? WHERE id=?", (no, dt, sid))
        for oid in oids:
            recompute_status(oid)
        if sids:
            audit("标记开票", "shipment", None, f"发票号 {no or '—'} 日期 {dt}：出货 {', '.join(map(str, sids))}")
            flash(f"已标记 {len(sids)} 笔出货为已开票")
        else:
            flash("请勾选要开票的出货")
        return redirect(url_for("invoicing"))
    cust = request.args.get("customer", "")
    groups = {}
    sql = """SELECT s.*, o.po_no, o.customer, o.subtotal, o.tax FROM shipments s JOIN orders o ON o.id=s.order_id
             WHERE s.invoiced=0 AND ifnull(s.is_draft,0)=0"""
    a = []
    if cust:
        sql += " AND o.customer=?"; a.append(cust)
    for s in q(sql + " ORDER BY o.customer, s.ship_date", a):
        amt = shipment_amount(s["id"]); rate = order_tax_rate(s)
        groups.setdefault(s["customer"] or "(未填客户)", []).append(dict(s=s, amt=amt, tax=amt * rate, tot=amt * (1 + rate)))
    dsql = """SELECT s.*, o.po_no, o.customer, o.subtotal, o.tax FROM shipments s JOIN orders o ON o.id=s.order_id
              WHERE s.invoiced=1 AND ifnull(s.is_draft,0)=0"""
    if cust:
        dsql += " AND o.customer=?"
    done = [dict(s=s, amt=shipment_amount(s["id"])) for s in q(dsql + " ORDER BY coalesce(s.invoice_date,s.ship_date) DESC, s.id DESC LIMIT 100", a)]
    names = [c["name"] for c in list_customers()]
    return render_template("invoicing.html", groups=groups, done=done, cust=cust, customers=names,
                           today=date.today().isoformat())


@app.route("/shipments/<int:sid>/invoice", methods=["POST"])
@admin_required
@edit_pw_required
def invoice_edit(sid):
    s = q("SELECT * FROM shipments WHERE id=?", (sid,), one=True) or abort(404)
    no = (request.form.get("invoice_no") or "").strip()
    dt = request.form.get("invoice_date") or s["invoice_date"] or date.today().isoformat()
    ex("UPDATE shipments SET invoice_no=?, invoice_date=? WHERE id=?", (no, dt, sid))
    audit("修改发票", "shipment", sid, f"发票号 {s['invoice_no'] or '空'} → {no or '空'}；日期 {s['invoice_date'] or '空'} → {dt}")
    flash("发票信息已更新")
    return redirect(request.referrer or url_for("invoicing"))


@app.route("/shipments/<int:sid>/uninvoice", methods=["POST"])
@admin_required
@edit_pw_required
def uninvoice(sid):
    s = q("SELECT * FROM shipments WHERE id=?", (sid,), one=True) or abort(404)
    ex("UPDATE shipments SET invoiced=0, invoice_no=NULL, invoice_date=NULL WHERE id=?", (sid,))
    recompute_status(s["order_id"])
    audit("撤销开票", "shipment", sid, f"原发票号 {s['invoice_no'] or '—'}")
    flash("已撤销开票")
    return redirect(request.referrer or url_for("invoicing"))


# ---------- 发货清单 ----------
def shiplist_pending(cust=""):
    sql = """SELECT o.id AS oid, o.po_no, o.customer, o.po_date, o.status AS order_status,
                    i.id AS iid, i.part_no, i.description, i.delivery_date, i.qty, i.actual_qty, i.unit, i.line_status
             FROM items i JOIN orders o ON o.id=i.order_id
             WHERE o.status NOT IN ('已出货','已开票')"""
    a = []
    if cust:
        sql += " AND o.customer=?"; a.append(cust)
    sql += " ORDER BY o.customer, coalesce(nullif(i.delivery_date,''),'9999-12-31'), o.id, i.id"
    pgroups = {}
    sm_cache = {}
    for r in q(sql, a):
        oid = r["oid"]
        if oid not in sm_cache:
            create_line_drafts(oid)
            sm_cache[oid] = shipped_map(oid)
        shipped = sm_cache[oid].get(r["iid"], 0)
        eff = effective_qty(r)
        remain = max(eff - shipped, 0)
        if remain <= 0:
            continue
        dr = draft_for_item(oid, r["iid"])
        pgroups.setdefault(r["customer"] or "(未填客户)", []).append(dict(
            r=r, actual_qty=eff, remain=remain, delivery_no=(dr["line_no"] if dr else ""), draft_sid=(dr["id"] if dr else None)
        ))
    return pgroups


@app.route("/shiplist/delivery.xlsx")
@login_required
def shiplist_delivery_xlsx():
    ids = _parse_id_list("item", "items")
    if not ids:
        flash("请先勾选要生成送货单 Excel 的明细行。")
        return redirect(url_for("shiplist"))
    show = request.args.get("prices") == "1" and can_prices()
    sheet_items = []
    for iid in ids:
        i = q("SELECT * FROM items WHERE id=?", (iid,), one=True)
        if not i:
            continue
        o = q("SELECT * FROM orders WHERE id=?", (i["order_id"],), one=True)
        if not o:
            continue
        pairs = _order_printable_lines(o["id"])
        cust = customer_of(o)
        for s_obj, l in pairs:
            if (l.get("item_id") or l["id"]) == iid:
                sheet_items.append((o, cust, s_obj, _line_sheet(s_obj, l, show, 3)))
                break
    if not sheet_items:
        flash("未找到所选明细行。")
        return redirect(url_for("shiplist"))
    data = _build_delivery_xlsx(sheet_items, show_prices=show)
    audit("批量导出送货单Excel", "order", None, f"{len(sheet_items)} 个工作表")
    return Response(data, mimetype="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
                    headers={"Content-Disposition": f"attachment; filename=deliveries_{date.today().isoformat()}.xlsx"})


@app.route("/shiplist/maitou")
@login_required
def shiplist_maitou():
    ids = _parse_id_list("item", "items")
    if not ids:
        flash("请先勾选要打印麦头的明细行。")
        return redirect(url_for("shiplist"))
    all_labels, all_opts = [], []
    first_o, first_s = None, {"ship_date": date.today().isoformat()}
    for iid in ids:
        i = q("SELECT * FROM items WHERE id=?", (iid,), one=True)
        if not i:
            continue
        o = q("SELECT * FROM orders WHERE id=?", (i["order_id"],), one=True)
        if not o:
            continue
        if not first_o:
            first_o = o
        pairs = _order_printable_lines(o["id"])
        for s_obj, l in pairs:
            if (l.get("item_id") or l["id"]) == iid:
                first_s = s_obj
                qty_val = l["qty"] if (l["qty"] is not None and l["qty"] > 0) else (l.get("item_qty") or 0)
                po_str = _po_display(o)
                boxes_n, split_str, cl = _resolve_maitou_cartons(iid, qty_val, l["cartons"])
                all_opts.append(dict(id=iid, part_no=l["part_no"], qty=qty_val, boxes=boxes_n, split=split_str,
                                     date=cn_date(s_obj["ship_date"]), po=po_str))
                all_labels.extend(_maitou_labels_for_line(s_obj["ship_date"], po_str, l["part_no"], qty_val, cl, opt_id=iid))
                break
    pages = _pack_maitou_pages(all_labels)
    return render_template("print_maitou.html", pages=pages, total_labels=len(all_labels), M=MT, tw=mt_width, s=first_s,
                           o=first_o or {"po_no": "多单合并"}, all_opts=all_opts, sel_ids=[x["id"] for x in all_opts], select_param="item")


def shiplist_data():
    today = date.today().isoformat()
    d1 = request.args.get("from") or today; d2 = request.args.get("to") or d1
    cust = request.args.get("customer", "")
    sql = """SELECT s.ship_date, s.id sid, sl.id slid, o.id oid, o.po_no, o.customer, i.part_no, i.description, sl.qty, i.unit, sl.cartons, sl.remark, sl.delivery_no
             FROM ship_lines sl JOIN shipments s ON s.id=sl.shipment_id JOIN orders o ON o.id=s.order_id
             JOIN items i ON i.id=sl.item_id WHERE s.ship_date BETWEEN ? AND ? AND ifnull(s.is_draft,0)=0"""
    a = [d1, d2]
    if cust: sql += " AND o.customer=?"; a.append(cust)
    sql += " ORDER BY o.customer, s.ship_date, o.po_no, sl.id"
    groups = {}
    for r in q(sql, a):
        n = len(cartons_list(r["cartons"]))
        groups.setdefault(r["customer"] or "(未填客户)", []).append(dict(r=r, boxes=n or ""))
    names = [x["name"] for x in q("SELECT name FROM customers ORDER BY name")]
    extra = [x["customer"] for x in q("SELECT DISTINCT customer FROM orders WHERE ifnull(customer,'')<>'' ORDER BY customer")]
    customers = list(dict.fromkeys(names + extra))
    return d1, d2, cust, groups, customers

@app.route("/shiplist")
@login_required
def shiplist():
    d1, d2, cust, groups, customers = shiplist_data()
    pgroups = shiplist_pending(cust)
    saved_docs = q("SELECT * FROM shiplist_docs ORDER BY id DESC LIMIT 10")
    return render_template("shiplist.html", d1=d1, d2=d2, cust=cust, groups=groups, pgroups=pgroups, customers=customers, saved_docs=saved_docs)


def _summary_item_records(row_keys, split_overrides=None):
    split_overrides = split_overrides or {}
    out, linked_photos, seen_ship_photos = [], [], set()
    custs = []
    default_ship_date = date.today().isoformat()
    for rk in row_keys:
        rk = str(rk).strip()
        if rk.startswith("item_"):
            try:
                iid = int(rk[5:])
            except ValueError:
                continue
            i = q("SELECT * FROM items WHERE id=?", (iid,), one=True)
            if not i:
                continue
            o = q("SELECT * FROM orders WHERE id=?", (i["order_id"],), one=True)
            if not o:
                continue
            pairs = _order_printable_lines(o["id"])
            matched = None
            for s_obj, l in pairs:
                if (l.get("item_id") or l["id"]) == iid:
                    matched = (s_obj, l)
                    break
            qty_val = matched[1]["qty"] if matched else effective_qty(i)
            cartons_raw = matched[1]["cartons"] if matched else ""
            cobj = customer_of(o)
            cust_name = (cobj["name"] if cobj else "") or o["customer"] or ""
            po_no = _po_display(o)
            part_no = i["part_no"]
            sp = (split_overrides.get(rk) or request.args.get(f"split_{rk}") or cartons_raw or fmt_n(qty_val)).strip()
        elif rk.startswith("sl_"):
            try:
                slid = int(rk[3:])
            except ValueError:
                continue
            sl = q("""SELECT sl.*, s.ship_date, s.id sid, o.id oid, o.po_no, o.customer, o.customer_id, i.part_no
                      FROM ship_lines sl JOIN shipments s ON s.id=sl.shipment_id
                      JOIN orders o ON o.id=s.order_id JOIN items i ON i.id=sl.item_id
                      WHERE sl.id=?""", (slid,), one=True)
            if not sl:
                continue
            default_ship_date = sl["ship_date"] or default_ship_date
            cobj = customer_of(sl)
            cust_name = (cobj["name"] if cobj else "") or sl["customer"] or ""
            po_no = _po_display(dict(id=sl["oid"], po_no=sl["po_no"]))
            part_no = sl["part_no"]
            qty_val = sl["qty"] or 0
            sp = (split_overrides.get(rk) or request.args.get(f"split_{rk}") or sl["cartons"] or fmt_n(qty_val)).strip()
            for p in q("SELECT * FROM photos WHERE shipment_id=? ORDER BY id", (sl["sid"],)):
                if p["filename"] not in seen_ship_photos:
                    seen_ship_photos.add(p["filename"])
                    linked_photos.append(dict(id=None, filename=p["filename"], from_ship=True))
        else:
            continue
        parts = cartons_list(sp) or ([qty_val] if qty_val else [])
        boxes = len(parts) if parts else 1
        per_box = "+".join(fmt_n(x) for x in parts) if parts else fmt_n(qty_val)
        row_qty = sum(parts) if parts else qty_val
        if cust_name and cust_name not in custs:
            custs.append(cust_name)
        out.append(dict(row_key=rk, po_no=po_no, part_no=part_no, split=per_box, boxes=boxes, per_box=per_box, qty=row_qty))
    return out, custs, default_ship_date, linked_photos


@app.route("/shiplist/summary")
@login_required
def shiplist_summary():
    doc_id = request.args.get("doc_id", type=int)
    doc = q("SELECT * FROM shiplist_docs WHERE id=?", (doc_id,), one=True) if doc_id else None
    splits_saved = {}
    row_keys = []
    doc_photos = []
    if doc:
        row_keys = json.loads(doc["items_json"] or "[]")
        splits_saved = json.loads(doc["splits_json"] or "{}")
        doc_photos = [dict(p) | {"from_ship": False} for p in q("SELECT * FROM shiplist_photos WHERE doc_id=? ORDER BY id", (doc["id"],))]
    else:
        for iid in _parse_id_list("item", "items"):
            rk = f"item_{iid}"
            if rk not in row_keys:
                row_keys.append(rk)
        for slid in _parse_id_list("sl", "ship_line"):
            rk = f"sl_{slid}"
            if rk not in row_keys:
                row_keys.append(rk)
        if not row_keys:
            # default to current pending rows so opening directly still shows helpful data
            pg = shiplist_pending("")
            for xs in pg.values():
                for x in xs:
                    row_keys.append(f"item_{x['r']['iid']}")
    rows, custs, def_date, linked_photos = _summary_item_records(row_keys, splits_saved)
    if not rows:
        flash("请先勾选要生成出货清单（总单）的款式。")
        return redirect(url_for("shiplist"))
    ship_date = (doc["ship_date"] if doc and doc["ship_date"] else request.args.get("ship_date") or def_date)
    doc_no = (doc["doc_no"] if doc and doc["doc_no"] else request.args.get("doc_no") or f"SL-{ship_date.replace('-', '')}")
    customer = (doc["customer"] if doc and doc["customer"] else request.args.get("customer") or ("、".join(custs) or "—"))
    phone = (doc["phone"] if doc and doc["phone"] else request.args.get("phone") or COMPANY["phone"])
    all_photos = doc_photos + linked_photos
    return render_template(
        "print_shiplist_summary.html",
        doc=doc, doc_id=doc["id"] if doc else None, doc_no=doc_no, ship_date=ship_date,
        customer=customer, phone=phone, rows=rows, row_keys=row_keys,
        total_boxes=sum(r["boxes"] for r in rows), total_qty=sum(r["qty"] for r in rows),
        photos=all_photos, C=COMPANY,
    )


@app.route("/shiplist/summary/save", methods=["POST"])
@login_required
def shiplist_summary_save():
    doc_id = request.form.get("doc_id", type=int)
    row_keys = json.loads(request.form.get("row_keys_json") or "[]")
    splits = {rk: (request.form.get(f"split_{rk}") or "").strip() for rk in row_keys if (request.form.get(f"split_{rk}") or "").strip()}
    ship_date = (request.form.get("ship_date") or date.today().isoformat()).strip()
    doc_no = (request.form.get("doc_no") or f"SL-{ship_date.replace('-', '')}").strip()
    customer = (request.form.get("customer") or "").strip()
    phone = (request.form.get("phone") or COMPANY["phone"]).strip()
    now = datetime.now().isoformat(timespec="seconds")
    if doc_id and q("SELECT id FROM shiplist_docs WHERE id=?", (doc_id,), one=True):
        ex("UPDATE shiplist_docs SET doc_no=?, ship_date=?, customer=?, phone=?, items_json=?, splits_json=? WHERE id=?",
           (doc_no, ship_date, customer, phone, json.dumps(row_keys), json.dumps(splits, ensure_ascii=False), doc_id))
    else:
        doc_id = ex("INSERT INTO shiplist_docs(doc_no,ship_date,customer,phone,items_json,splits_json,created) VALUES(?,?,?,?,?,?,?)",
                    (doc_no, ship_date, customer, phone, json.dumps(row_keys), json.dumps(splits, ensure_ascii=False), now))
    added = 0
    for fl in request.files.getlist("photos"):
        if not (fl and fl.filename):
            continue
        try:
            name = save_photo(fl)
            ex("INSERT INTO shiplist_photos(doc_id,filename,created) VALUES(?,?,?)", (doc_id, name, now))
            added += 1
        except UploadError as e:
            flash(str(e))
    audit("保存出货总单", "shiplist_doc", doc_id, f"{doc_no}：{len(row_keys)} 款，新增照片 {added} 张")
    flash(f"已保存出货总单 {doc_no}" + (f"，上传 {added} 张实物照片。" if added else "。"))
    return redirect(url_for("shiplist_summary", doc_id=doc_id))


@app.route("/shiplist/summary/photos/<int:pid>/delete", methods=["POST"])
@login_required
def shiplist_summary_photo_del(pid):
    p = q("SELECT * FROM shiplist_photos WHERE id=?", (pid,), one=True) or abort(404)
    if FILE_NAME_RE.match(p["filename"] or ""):
        try:
            os.remove(os.path.join(UPLOADS, "photos", p["filename"]))
        except OSError:
            pass
    ex("DELETE FROM shiplist_photos WHERE id=?", (pid,))
    audit("删除总单照片", "shiplist_doc", p["doc_id"], p["filename"])
    return redirect(url_for("shiplist_summary", doc_id=p["doc_id"]))

@app.route("/shiplist/print")
@login_required
def shiplist_print():
    d1, d2, cust, groups, customers = shiplist_data()
    scope = request.args.get("scope") or ""
    if scope == "pending" or (not groups and scope != "confirmed"):
        pg = shiplist_pending(cust)
        if pg:
            # adapt pending rows into print_shiplist format
            adapted = {}
            for c, xs in pg.items():
                for x in xs:
                    rr = dict(x["r"]) | {"ship_date": x["r"]["delivery_date"] or d1, "qty": x["remain"], "remark": f"{x['delivery_no']} ({x['r']['order_status']})"}
                    adapted.setdefault(c, []).append(dict(r=rr, boxes=""))
            groups = adapted
    return render_template("print_shiplist.html", d1=d1, d2=d2, cust=cust, groups=groups)

def export_rows():
    d1, d2, cust, groups, _ = shiplist_data()
    scope = request.args.get("scope") or ""
    head = ["客户", "日期", "采购单号", "零件号", "描述", "出货数量", "单位", "箱数", "备注"]
    rows = [[c, x["r"]["ship_date"], x["r"]["po_no"], x["r"]["part_no"], x["r"]["description"], (int(x["r"]["qty"]) if x["r"]["qty"]==int(x["r"]["qty"]) else x["r"]["qty"]),
             x["r"]["unit"], x["boxes"], x["r"]["remark"] or ""] for c, xs in groups.items() for x in xs]
    if scope == "pending" or (not rows and scope != "confirmed"):
        pg = shiplist_pending(cust)
        for c, xs in pg.items():
            for x in xs:
                r = x["r"]
                qval = int(x["remain"]) if x["remain"] == int(x["remain"]) else x["remain"]
                rows.append([c, r["delivery_date"] or d1, r["po_no"], r["part_no"], r["description"], qval, r["unit"], "", f"待出货 {x['delivery_no']}"])
    return d1, d2, head, rows

@app.route("/shiplist/export.csv")
@login_required
def shiplist_csv():
    d1, d2, head, rows = export_rows()
    out = io.StringIO(); w = csv.writer(out); w.writerow(head); w.writerows(rows)
    return Response("\ufeff" + out.getvalue(), mimetype="text/csv; charset=utf-8",
                    headers={"Content-Disposition": f"attachment; filename=shiplist_{d1}_{d2}.csv"})

@app.route("/shiplist/export.xlsx")
@login_required
def shiplist_xlsx():
    from openpyxl import Workbook
    from openpyxl.styles import Font
    d1, d2, head, rows = export_rows()
    wb = Workbook(); ws = wb.active; ws.title = "发货清单"
    ws.append([f"{COMPANY['name']} 发货清单  {d1} ~ {d2}"]); ws["A1"].font = Font(bold=True, size=14)
    ws.append(head)
    for c in ws[2]: c.font = Font(bold=True)
    for r in rows: ws.append(r)
    for col, w in zip("ABCDEFGHI", (24, 12, 12, 20, 40, 10, 8, 8, 14)): ws.column_dimensions[col].width = w
    b = io.BytesIO(); wb.save(b)
    return Response(b.getvalue(), mimetype="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
                    headers={"Content-Disposition": f"attachment; filename=shiplist_{d1}_{d2}.xlsx"})



# ---------- 生产完成·出货（单型号） ----------
@app.route("/orders/<int:oid>/lines/<int:iid>/complete", methods=["GET", "POST"])
@login_required
def complete_line(oid, iid):
    o = q("SELECT * FROM orders WHERE id=?", (oid,), one=True) or abort(404)
    item = q("SELECT * FROM items WHERE id=? AND order_id=?", (iid, oid), one=True) or abort(404)
    sm = shipped_map(oid)
    shipped = sm.get(iid, 0)
    remain = max(effective_qty(item) - shipped, 0)
    draft = draft_for_item(oid, iid)
    if request.method == "POST":
        f = request.form
        qty = num(f.get("qty"), 0)
        nbox = num(f.get("nbox"))
        per = (f.get("per") or "").strip()
        cartons = ""
        cl = cartons_list(per)
        if cl:
            cartons = ",".join(fmt_n(x) for x in cl)
            if not qty:
                qty = sum(cl)
        elif nbox and nbox > 0 and per and num(per):
            cartons = ",".join([fmt_n(num(per))] * int(nbox))
            if not qty:
                qty = num(per) * int(nbox)
        elif nbox and nbox > 0 and qty:
            each = qty / int(nbox)
            cartons = ",".join(fmt_n(each) for _ in range(int(nbox)))
        if not qty or qty <= 0:
            flash("请填写实际出货数量，或填写每箱数量。")
            return redirect(request.url)
        remark = (f.get("remark") or "").strip()
        ship_date = f.get("ship_date") or date.today().isoformat()
        if draft:
            sid = draft["id"]
            ex("UPDATE shipments SET ship_date=?, note=?, is_draft=0 WHERE id=?", (ship_date, remark, sid))
            ex("UPDATE ship_lines SET qty=?, cartons=?, remark=? WHERE id=?", (qty, cartons, remark, draft["line_id"]))
            # if reserved number missing, assign now
            srow = q("SELECT * FROM shipments WHERE id=?", (sid,), one=True)
            lines = q("SELECT * FROM ship_lines WHERE shipment_id=?", (sid,))
            ensure_line_delivery_nos(srow, lines)
        else:
            sid = ex("INSERT INTO shipments(order_id,ship_date,note,is_draft,created) VALUES(?,?,?,?,?)",
                     (oid, ship_date, remark, 0, datetime.now().isoformat(timespec="seconds")))
            ex("INSERT INTO ship_lines(shipment_id,item_id,qty,cartons,remark) VALUES(?,?,?,?,?)",
               (sid, iid, qty, cartons, remark))
            srow = q("SELECT * FROM shipments WHERE id=?", (sid,), one=True)
            lines = q("SELECT * FROM ship_lines WHERE shipment_id=?", (sid,))
            ensure_line_delivery_nos(srow, lines)
        add_photos(sid)
        if item["line_status"] != "已完成":
            ex("UPDATE items SET line_status='已完成' WHERE id=?", (iid,))
        recompute_status(oid)
        audit("生产完成·出货", "shipment", sid, f"{o['po_no']} {item['part_no']}：{fmt_n(qty)} {item['unit'] or ''} 箱 {cartons or '—'}")
        return redirect(url_for("shipped_done", sid=sid))
    default_qty = remain if remain > 0 else (item["qty"] or 0)
    return render_template("complete_ship.html", o=o, item=item, shipped=shipped, remain=remain,
                           draft=draft, today=date.today().isoformat(), default_qty=default_qty)

@app.route("/shipments/<int:sid>/done")
@login_required
def shipped_done(sid):
    srow, o, lines = get_shipment(sid)
    return render_template("shipped_done.html", s=srow, o=o, lines=lines, cust=customer_of(o))

@app.route("/shipments/<int:sid>/edit", methods=["GET", "POST"])
@login_required
def ship_edit(sid):
    srow, o, lines = get_shipment(sid)
    if srow["is_draft"]:
        # jump to the line complete form
        if lines:
            return redirect(url_for("complete_line", oid=o["id"], iid=lines[0]["item_id"]))
    items = q("SELECT * FROM items WHERE order_id=? ORDER BY id", (o["id"],))
    sm_all = shipped_map(o["id"])
    this = {l["item_id"]: l for l in lines}
    sm_other = {}
    for i in items:
        sm_other[i["id"]] = (sm_all.get(i["id"], 0) - (this[i["id"]]["qty"] if i["id"] in this and this[i["id"]]["qty"] else 0))
    if request.method == "POST":
        f = request.form
        ex("UPDATE shipments SET ship_date=?, note=? WHERE id=?",
           (f.get("ship_date") or srow["ship_date"], f.get("note", "").strip(), sid))
        n = 0
        for i in items:
            qty = num(f.get(f"qty_{i['id']}"), 0)
            cartons = f.get(f"cartons_{i['id']}", "").strip()
            cl = cartons_list(cartons)
            if cl and not qty:
                qty = sum(cl)
            remark = f.get(f"remark_{i['id']}", "").strip()
            existing = this.get(i["id"])
            if qty and qty > 0:
                n += 1
                if existing:
                    ex("UPDATE ship_lines SET qty=?, cartons=?, remark=? WHERE id=?",
                       (qty, cartons, remark, existing["id"]))
                else:
                    ex("INSERT INTO ship_lines(shipment_id,item_id,qty,cartons,remark) VALUES(?,?,?,?,?)",
                       (sid, i["id"], qty, cartons, remark))
            elif existing:
                ex("DELETE FROM ship_lines WHERE id=?", (existing["id"],))
        if not n:
            flash("请至少保留一行出货数量"); return redirect(request.url)
        lines2 = q("SELECT * FROM ship_lines WHERE shipment_id=?", (sid,))
        ensure_line_delivery_nos(q("SELECT * FROM shipments WHERE id=?", (sid,), one=True), lines2)
        recompute_status(o["id"])
        audit("修改出货", "shipment", sid, f"{o['po_no']} 日期 {f.get('ship_date') or srow['ship_date']}：" + "; ".join(
            f"{i['part_no']}={f.get('qty_' + str(i['id'])) or 0}" for i in items))
        flash("出货记录已更新")
        return redirect(url_for("order_view", oid=o["id"]) + f"#s{sid}")
    return render_template("ship_form.html", o=o, items=items, sm=sm_other, today=srow["ship_date"],
                           edit=True, shipment=srow, this_map=this)

# ---------- 首页看板 ----------
@app.route("/")
@login_required
def dashboard():
    if request.args.get("q") or request.args.get("status"):
        return redirect(url_for("index", **request.args))
    counts = {st: 0 for st in STATUSES}
    total = 0
    for r in q("SELECT status, COUNT(*) c FROM orders GROUP BY status"):
        counts[r["status"]] = r["c"]; total += r["c"]
    today = date.today().isoformat()
    today_ships = q("""SELECT s.id, s.order_id, s.ship_date, o.po_no, o.customer, i.part_no, sl.qty, i.unit,
        sl.delivery_no AS line_no
        FROM shipments s JOIN orders o ON o.id=s.order_id
        JOIN ship_lines sl ON sl.shipment_id=s.id JOIN items i ON i.id=sl.item_id
        WHERE s.ship_date=? AND ifnull(s.is_draft,0)=0 ORDER BY s.id""", (today,))
    overdue, soon, missing, ready = [], [], [], []
    for o in q("SELECT * FROM orders WHERE status NOT IN ('已出货','已开票') ORDER BY id DESC"):
        lines = order_lines(o["id"])
        flow = _order_flow_info(o, lines)
        od = [x for x in lines if x["due"] == "overdue"]
        sn = [x for x in lines if x["due"] == "soon"]
        if od:
            overdue.append(dict(o=o, lines=od, flow=flow))
        if sn:
            soon.append(dict(o=o, lines=sn, flow=flow))
        miss = [x for x in lines if x["remain"] > 0 and x["i"]["part_no"] and not find_drawings(x["i"]["part_no"])]
        if miss:
            missing.append(dict(o=o, lines=miss, flow=flow))
        if o["status"] == "待发货":
            ready.append(dict(o=o, lines=lines, flow=flow))
    key = lambda g: min(x["i"]["delivery_date"] for x in g["lines"])
    overdue.sort(key=key); soon.sort(key=key)
    cust_count = q("SELECT COUNT(*) c FROM customers", one=True)["c"]
    open_amount = q("SELECT ifnull(SUM(total),0) s FROM orders WHERE status NOT IN ('已出货','已开票')", one=True)["s"]
    return render_template("dashboard.html", counts=counts, total=total, today=today, today_ships=today_ships,
                           overdue=overdue, soon=soon, missing=missing, ready=ready,
                           n_missing=sum(len(g["lines"]) for g in missing),
                           cust_count=cust_count, open_amount=open_amount)


# ---------- 客户 ----------
def _customer_stats(cid):
    total_amt = q("SELECT ifnull(SUM(total),0) s FROM orders WHERE customer_id=?", (cid,), one=True)["s"]
    uninv_amt = 0.0
    inv_amt = 0.0
    for s in q("""SELECT s.id, s.invoiced, o.subtotal, o.tax
                  FROM shipments s JOIN orders o ON o.id=s.order_id
                  WHERE o.customer_id=? AND ifnull(s.is_draft,0)=0""", (cid,)):
        amt = shipment_amount(s["id"]) * (1 + order_tax_rate(s))
        if s["invoiced"]:
            inv_amt += amt
        else:
            uninv_amt += amt
    return dict(total_amt=total_amt, inv_amt=inv_amt, uninv_amt=uninv_amt, shipped_amt=inv_amt + uninv_amt)


@app.route("/customers")
@login_required
def customers_list():
    kw = (request.args.get("q") or "").strip()
    rows = []
    for c in list_customers():
        search_cols = ("name", "short_name", "contact", "phone", "address", "payment_terms")
        if kw and kw.lower() not in " ".join(str(c[k] or "") for k in search_cols if k in c.keys()).lower():
            continue
        n = q("SELECT COUNT(*) c FROM orders WHERE customer_id=?", (c["id"],), one=True)["c"]
        n_open = q("SELECT COUNT(*) c FROM orders WHERE customer_id=? AND status NOT IN ('已出货','已开票')", (c["id"],), one=True)["c"]
        st = _customer_stats(c["id"]) if can_prices() else dict(total_amt=0, uninv_amt=0)
        rows.append(dict(c=c, n=n, n_open=n_open, **st))
    return render_template("customers.html", rows=rows, kw=kw)


CUSTOMER_FIELDS = [
    ("name", "客户名称"),
    ("short_name", "客户简称"),
    ("contact", "联系人"),
    ("phone", "电话"),
    ("fax", "传真"),
    ("email", "邮箱 / 微信"),
    ("payment_terms", "结算方式"),
    ("tax_id", "开票税号 / 信用代码"),
    ("bank_info", "开户行及账号"),
    ("address", "收货地址"),
    ("note", "备注"),
]
PAYMENT_TERMS_OPTIONS = ["月结30天", "月结60天", "月结90天", "款到发货", "货到付款", "预付30%尾款发货", "现金/微信"]


def _customer_form(c=None):
    return render_template("customer_form.html", c=c or {}, payment_options=PAYMENT_TERMS_OPTIONS)


def _customer_read():
    return {k: (request.form.get(k) or "").strip() for k, _ in CUSTOMER_FIELDS}


@app.route("/customers/new", methods=["GET", "POST"])
@admin_required
@edit_pw_required
def customer_new():
    if request.method == "POST":
        d = _customer_read()
        if not d["name"]:
            flash("请填写客户名称"); return _customer_form(d)
        if q("SELECT 1 FROM customers WHERE name=?", (d["name"],), one=True):
            flash("已有同名客户"); return _customer_form(d)
        cid = ex("""INSERT INTO customers(name,short_name,contact,phone,fax,email,payment_terms,tax_id,bank_info,address,note,created)
                    VALUES(?,?,?,?,?,?,?,?,?,?,?,?)""",
                 (d["name"], d["short_name"], d["contact"], d["phone"], d["fax"], d["email"],
                  d["payment_terms"], d["tax_id"], d["bank_info"], d["address"], d["note"],
                  datetime.now().isoformat(timespec="seconds")))
        audit("新增客户", "customer", cid, d["name"])
        flash("客户已新增")
        return redirect(safe_next(request.args.get("next")) if request.args.get("next") else url_for("customer_view", cid=cid))
    return _customer_form()


@app.route("/customers/<int:cid>")
@login_required
def customer_view(cid):
    c = q("SELECT * FROM customers WHERE id=?", (cid,), one=True) or abort(404)
    rows, _ = order_rows(request.args.__class__({"customer_id": str(cid), "sort": "new"}))
    stats = _customer_stats(cid) if can_prices() else {}
    return render_template("customer_view.html", c=c, rows=rows, stats=stats,
                           products=q("SELECT * FROM products WHERE customer_id=? ORDER BY part_no", (cid,)))


@app.route("/customers/<int:cid>/edit", methods=["GET", "POST"])
@admin_required
@edit_pw_required
def customer_edit(cid):
    c = q("SELECT * FROM customers WHERE id=?", (cid,), one=True) or abort(404)
    if request.method == "POST":
        d = _customer_read()
        if not d["name"]:
            flash("请填写客户名称"); return _customer_form(dict(c) | d)
        if q("SELECT 1 FROM customers WHERE name=? AND id<>?", (d["name"], cid), one=True):
            flash("已有同名客户"); return _customer_form(dict(c) | d)
        ch = _diff(dict(c), d, CUSTOMER_FIELDS)
        ex("""UPDATE customers SET name=?, short_name=?, contact=?, phone=?, fax=?, email=?,
              payment_terms=?, tax_id=?, bank_info=?, address=?, note=? WHERE id=?""",
           (d["name"], d["short_name"], d["contact"], d["phone"], d["fax"], d["email"],
            d["payment_terms"], d["tax_id"], d["bank_info"], d["address"], d["note"], cid))
        ex("UPDATE orders SET customer=? WHERE customer_id=?", (d["name"], cid))
        audit("修改客户", "customer", cid, f"{d['name']}：" + ("；".join(ch) or "无变化"))
        flash("客户资料已保存")
        return redirect(url_for("customer_view", cid=cid))
    return _customer_form(c)


@app.route("/customers/<int:cid>/delete", methods=["POST"])
@admin_required
@edit_pw_required
def customer_delete(cid):
    c = q("SELECT * FROM customers WHERE id=?", (cid,), one=True) or abort(404)
    n = q("SELECT COUNT(*) c FROM orders WHERE customer_id=?", (cid,), one=True)["c"]
    if n:
        flash(f"该客户还有 {n} 张订单，不能删除。请先删除或改挂这些订单。")
        return redirect(url_for("customer_view", cid=cid))
    ex("UPDATE products SET customer_id=NULL WHERE customer_id=?", (cid,))
    ex("DELETE FROM customers WHERE id=?", (cid,))
    audit("删除客户", "customer", cid, c["name"])
    flash("已删除客户")
    return redirect(url_for("customers_list"))


# ---------- backup ----------
def snapshot_db(dest):
    src = sqlite3.connect(DB, timeout=30)
    dst = sqlite3.connect(dest)
    try:
        src.backup(dst)
    finally:
        dst.close(); src.close()


def make_backup_zip(path, with_uploads=True):
    tmpdb = path + ".db.tmp"
    snapshot_db(tmpdb)
    try:
        with zipfile.ZipFile(path, "w", zipfile.ZIP_DEFLATED) as z:
            z.write(tmpdb, "data/factory.db")
            if with_uploads:
                for root, _, fns in os.walk(UPLOADS):
                    for fn in fns:
                        fp = os.path.join(root, fn)
                        z.write(fp, "data/" + os.path.relpath(fp, DATA).replace("\\", "/"))
            z.writestr("data/README-恢复说明.txt",
                       "恢复：先运行 停止系统.bat，把压缩包里的 data 文件夹覆盖到系统目录下的 data，再双击桌面图标启动。\n"
                       "登录密钥 secret.key 不在备份中，恢复后会自动生成，需要重新登录一次。\n")
    finally:
        try: os.remove(tmpdb)
        except OSError: pass
    return path


def daily_backup():
    """Keep one automatic copy per day (database snapshot) in data/backups, last 30."""
    os.makedirs(BACKUP_DIR, exist_ok=True)
    path = os.path.join(BACKUP_DIR, f"auto-{date.today():%Y%m%d}.zip")
    if not os.path.exists(path):
        make_backup_zip(path, with_uploads=False)
        logging.getLogger("backup").info("Daily backup written: %s", path)
    autos = sorted(f for f in os.listdir(BACKUP_DIR) if re.fullmatch(r"auto-\d{8}\.zip", f))
    for old in autos[:-BACKUP_KEEP]:
        try: os.remove(os.path.join(BACKUP_DIR, old))
        except OSError: pass
    return path


def _backup_loop():
    while True:
        try:
            daily_backup()
        except Exception:
            logging.getLogger("backup").exception("Daily backup failed")
        time.sleep(3600)


@app.route("/settings/backup", methods=["POST"])
@admin_required
def settings_backup():
    fd, path = tempfile.mkstemp(suffix=".zip"); os.close(fd)
    make_backup_zip(path, with_uploads=True)
    audit("下载备份", "settings", None, f"{os.path.getsize(path) / 1048576:.1f} MB")
    data = open(path, "rb").read()
    try: os.remove(path)
    except OSError: pass
    return Response(data, mimetype="application/zip", headers={
        "Content-Disposition": f"attachment; filename=lixin-backup-{datetime.now():%Y%m%d-%H%M}.zip"})


@app.route("/settings/backups/<name>")
@admin_required
def settings_backup_file(name):
    if not re.fullmatch(r"auto-\d{8}\.zip", name):
        abort(404)
    return send_from_directory(BACKUP_DIR, name, as_attachment=True)


# ---------- 设置 ----------
def lan_addresses():
    import socket
    ips = set()
    try:
        for info in socket.getaddrinfo(socket.gethostname(), None, socket.AF_INET):
            ips.add(info[4][0])
    except Exception:
        pass
    try:
        s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM); s.connect(("10.255.255.255", 1)); ips.add(s.getsockname()[0]); s.close()
    except Exception:
        pass
    return sorted(i for i in ips if not i.startswith("127."))


@app.route("/settings", methods=["GET", "POST"])
@admin_required
def settings():
    if request.method == "POST":
        what = request.form.get("what")
        if what == "style":
            st = request.form.get("delivery_style") or "A"
            if st in DELIVERY_STYLES:
                set_setting("delivery_style", st)
                audit("设置", "settings", None, f"默认送货单模板 = {st}")
                flash("已保存默认送货单模板")
        elif what == "edit_pw":
            en = "1" if request.form.get("edit_pw_enabled") == "1" else "0"
            sync_login = "1" if request.form.get("edit_pw_sync_login") == "1" else "0"
            ttl = request.form.get("edit_pw_ttl") or "900"
            if ttl not in {k for k, _ in EDIT_PW_TTLS}:
                ttl = "900"
            old_pw = request.form.get("old_edit_pw") or ""
            new_pw = request.form.get("new_edit_pw") or ""
            new_pw2 = request.form.get("new_edit_pw2") or ""
            u = current_user()
            set_setting("edit_pw_sync_login", sync_login)
            if new_pw or new_pw2:
                if not (verify_edit_password(old_pw) or (u and check_password_hash(u["pw_hash"], old_pw))):
                    flash("原密码不正确，未修改密码。")
                    return redirect(url_for("settings"))
                if new_pw != new_pw2:
                    flash("两次输入的新编辑密码不一致。")
                    return redirect(url_for("settings"))
                if len(new_pw) < 6:
                    flash("编辑密码至少需要 6 位。")
                    return redirect(url_for("settings"))
                set_setting("edit_pw_hash", generate_password_hash(new_pw, method=PW_METHOD))
                set_setting("edit_pw_is_default", "0")
                set_setting("edit_pw_sync_login", "0")
                set_setting("edit_pw_enabled", en)
                set_setting("edit_pw_ttl", ttl)
                _clear_edit_unlock()
                if en == "1":
                    _grant_edit_unlock()
                audit("修改编辑密码", "settings", None, f"启用={en} 有效期={ttl}s")
                flash("编辑验证密码及安全设置已更新。")
            else:
                if edit_pw_enabled() and (en != get_setting("edit_pw_enabled", "1") or ttl != str(edit_pw_ttl())):
                    if not (is_edit_unlocked() or verify_edit_password(old_pw) or (u and check_password_hash(u["pw_hash"], old_pw))):
                        flash("更改编辑密码开关或有效期，请先验证密码。")
                        return redirect(url_for("settings"))
                if sync_login == "1" and u:
                    set_setting("edit_pw_hash", u["pw_hash"])
                    set_setting("edit_pw_is_default", "0")
                set_setting("edit_pw_enabled", en)
                set_setting("edit_pw_ttl", ttl)
                if en == "0":
                    _clear_edit_unlock()
                audit("设置编辑密码规则", "settings", None, f"启用={en} 同步登录密码={sync_login} 有效期={ttl}s")
                flash("安全设置已保存。")
        elif what == "network":
            lan = "1" if request.form.get("allow_lan") == "1" else "0"
            raw = (request.form.get("ip_allowlist") or "").strip()
            bad = []
            for tok in re.split(r"[\s,;，]+", raw):
                if tok:
                    try: ipaddress.ip_network(tok, strict=False)
                    except ValueError: bad.append(tok)
            if bad:
                flash("以下 IP 格式不对：" + "、".join(bad))
            else:
                old_lan = get_setting("allow_lan", "0")
                set_setting("allow_lan", lan); set_setting("ip_allowlist", raw)
                audit("设置", "settings", None, f"局域网访问={lan} IP白名单={raw or '不限'}")
                flash("网络设置已保存。" + ("局域网开关需要重启系统（停止系统.bat 后再双击桌面图标）才生效。" if old_lan != lan else ""))
        return redirect(url_for("settings"))
    os.makedirs(BACKUP_DIR, exist_ok=True)
    backups = sorted((f for f in os.listdir(BACKUP_DIR) if re.fullmatch(r"auto-\d{8}\.zip", f)), reverse=True)
    backups = [(f, os.path.getsize(os.path.join(BACKUP_DIR, f)) / 1024) for f in backups]
    return render_template("settings.html", style=default_style(), styles=DELIVERY_STYLES, backups=backups,
                           allow_lan=get_setting("allow_lan", "0") == "1", ip_allowlist=get_setting("ip_allowlist", ""),
                           env_lan=os.environ.get("ALLOW_LAN"), env_allow=os.environ.get("IP_ALLOWLIST"),
                           bound=app.config.get("BOUND_HOST", ""), port=PORT, lan_ips=lan_addresses(),
                           idle=IDLE_HOURS, https=app.config["SESSION_COOKIE_SECURE"], max_mb=MAX_UPLOAD_MB,
                           edit_pw_ttls=EDIT_PW_TTLS, edit_pw_ttl_val=str(edit_pw_ttl()))


@app.route("/settings/clear", methods=["POST"])
@admin_required
def settings_clear():
    if request.form.get("confirm") != "确认清空":
        flash("请输入「确认清空」以清除全部业务数据。")
        return redirect(url_for("settings"))
    clear_business_data()
    audit("清空业务数据", "settings")
    flash("已清空订单、客户、产品、图纸和出货记录。用户帐号、操作日志与设置保留。")
    return redirect(url_for("dashboard"))


def init_db():
    c = sqlite3.connect(DB, timeout=30)
    c.execute("PRAGMA journal_mode=WAL")
    c.execute("PRAGMA busy_timeout=30000")
    c.executescript(SCHEMA)
    c.commit()
    c.close()
    migrate()

def clear_business_data():
    """Wipe orders, customers, files. Keep login secret and settings (e.g. 送货单模板)."""
    c = sqlite3.connect(DB, timeout=30)
    tables = [r[0] for r in c.execute("SELECT name FROM sqlite_master WHERE type='table'")]
    for t in ("photos", "drawings", "ship_lines", "shipments", "items", "orders", "customers", "products"):
        if t in tables:
            c.execute("DELETE FROM %s" % t)
    c.commit(); c.close()
    for sub in ("po", "drawings", "photos"):
        d = os.path.join(UPLOADS, sub)
        if os.path.isdir(d):
            for fn in os.listdir(d):
                fp = os.path.join(d, fn)
                if os.path.isfile(fp):
                    try:
                        os.remove(fp)
                    except OSError:
                        pass




def write_pid():
    try:
        with open(PID_FILE, "w", encoding="utf-8") as f:
            f.write(str(os.getpid()))
    except OSError:
        logging.getLogger(__name__).exception("Could not write PID file")


def clear_pid():
    try:
        if os.path.exists(PID_FILE):
            with open(PID_FILE, "r", encoding="utf-8") as f:
                old = f.read().strip()
            if old == str(os.getpid()):
                os.remove(PID_FILE)
    except OSError:
        pass




def bind_host():
    if os.environ.get("HOST"):
        return os.environ["HOST"]
    lan = os.environ.get("ALLOW_LAN")
    if lan is None:
        try:
            c = sqlite3.connect(DB, timeout=10)
            r = c.execute("SELECT value FROM settings WHERE key='allow_lan'").fetchone()
            c.close()
            lan = r[0] if r else "0"
        except Exception:
            lan = "0"
    return "0.0.0.0" if str(lan).strip() == "1" else "127.0.0.1"


def run_server():
    from waitress import serve
    log = logging.getLogger("waitress")
    host = bind_host()
    app.config["BOUND_HOST"] = host
    write_pid()
    threading.Thread(target=_backup_loop, name="daily-backup", daemon=True).start()
    log.info("Starting Lixin factory system on %s:%s (pid %s, threads=8)", host, PORT, os.getpid())
    try:
        serve(app, host=host, port=PORT, threads=8, ident="LixinFactory", channel_timeout=120)
    finally:
        clear_pid()
        log.info("Waitress stopped (pid %s)", os.getpid())


try:
    init_db()
except Exception:
    logging.getLogger("fatal").exception("Database init failed")
    raise

if __name__ == "__main__":
    try:
        run_server()
    except Exception:
        logging.getLogger("fatal").exception("Server exited with an error")
        try:
            sys.stderr.write(traceback.format_exc())
        except Exception:
            pass
        sys.exit(1)
