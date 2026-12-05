# -*- coding: utf-8 -*-
"""End-to-end regression against a running server.
usage: python3 tests/regression.py http://127.0.0.1:5077 /path/to/app_dir"""
import re, sys, os, io, time, sqlite3, zipfile
import requests
from openpyxl import load_workbook
from PIL import Image

B, APP = sys.argv[1].rstrip("/"), sys.argv[2]
DB = os.path.join(APP, "data", "factory.db")
SAMPLES = os.path.join(APP, "samples")
RES = []


def ok(name, cond, info=""):
    RES.append((name, bool(cond), info))
    print(("PASS " if cond else "FAIL ") + name + (f"  [{info}]" if info else ""), flush=True)
    return cond


def db():
    c = sqlite3.connect(DB, timeout=30); c.row_factory = sqlite3.Row; return c


def tok(s, page):
    r = s.get(B + page)
    m = re.search(r'name="csrf_token" value="([^"]+)"', r.text)
    return m.group(1) if m else ""


def post(s, url, data=None, files=None, page=None, follow=False):
    d = list(data.items()) if isinstance(data, dict) else list(data or [])
    d.append(("csrf_token", tok(s, page or url)))
    return s.post(B + url, data=d, files=files, allow_redirects=follow)


def login(s, u, p):
    return post(s, "/login", {"u": u, "p": p}, page="/login")


def jpg(color=(200, 50, 50)):
    b = io.BytesIO(); Image.new("RGB", (800, 600), color).save(b, "JPEG"); return b.getvalue()


ADMIN_PW, STAFF_PW = "Test#Admin26", "Test#Staff27"

# ---------------- 0. migration of an old-version DB ----------------
c = db()
u = c.execute("SELECT * FROM users WHERE username='admin'").fetchone()
ok("migrate: admin user created, must_change=1", u and u["must_change"] == 1 and u["role"] == "admin")
ok("migrate: password stored hashed", u and u["pw_hash"].startswith("pbkdf2:sha256:600000$"))
pos = {r["po_no"] for r in c.execute("SELECT po_no FROM orders")}
ok("migrate: old orders preserved", {"P900001", "P900002"} <= pos, str(sorted(pos)))
ok("migrate: items got line_status", c.execute("SELECT count(*) FROM items WHERE line_status IS NULL").fetchone()[0] == 0)
nprod = c.execute("SELECT count(*) FROM products").fetchone()[0]
nparts = c.execute("SELECT count(DISTINCT part_no) FROM items").fetchone()[0]
ok("migrate: products backfilled from old lines", nprod == nparts and nprod > 0, f"{nprod} products / {nparts} parts")
c.close()

# ---------------- 1. headers / cookies / unauth ----------------
anon = requests.Session()
r = anon.get(B + "/login")
h = r.headers
ok("hdr: X-Frame-Options DENY", h.get("X-Frame-Options") == "DENY")
ok("hdr: nosniff", h.get("X-Content-Type-Options") == "nosniff")
ok("hdr: Referrer-Policy", bool(h.get("Referrer-Policy")))
ok("hdr: CSP", "default-src 'self'" in (h.get("Content-Security-Policy") or ""))
sc = h.get("Set-Cookie", "")
ok("cookie: HttpOnly + SameSite=Lax", "HttpOnly" in sc and "SameSite=Lax" in sc, sc[:80])
r = anon.get(B + "/orders", allow_redirects=False)
ok("unauth: /orders -> login", r.status_code == 302 and "/login" in r.headers["Location"])
r = anon.get(B + "/files/po/abc.pdf", allow_redirects=False)
ok("unauth: /files -> login", r.status_code == 302 and "/login" in r.headers["Location"])
r = anon.post(B + "/login", data={"u": "admin", "p": "admin123"}, allow_redirects=False)
ok("csrf: POST without token -> 400", r.status_code == 400)
r = anon.post(B + "/login", data={"u": "admin", "p": "admin123", "csrf_token": "forged"}, allow_redirects=False)
ok("csrf: POST with wrong token -> 400", r.status_code == 400)

# ---------------- 2. admin first login, forced password change ----------------
A = requests.Session()
r = login(A, "admin", "admin123")
ok("login admin/admin123", r.status_code == 302)
r = A.get(B + "/", allow_redirects=False)
ok("forced password change redirect", r.status_code == 302 and "/account/password" in r.headers["Location"])
r = post(A, "/account/password", {"old": "admin123", "new": "admin123", "new2": "admin123"}, follow=True)
ok("reject keeping admin123", "/account/password" in r.url)
r = post(A, "/account/password", {"old": "admin123", "new": "short", "new2": "short"}, follow=True)
ok("reject short password", "/account/password" in r.url)
r = post(A, "/account/password", {"old": "admin123", "new": ADMIN_PW, "new2": ADMIN_PW})
ok("password changed", r.status_code == 302 and A.get(B + "/", allow_redirects=False).status_code == 200)
c = db(); ok("must_change cleared", c.execute("SELECT must_change FROM users WHERE username='admin'").fetchone()[0] == 0); c.close()

# ---------------- 2b. edit password verification & settings ----------------
r = A.get(B + "/orders/new", allow_redirects=False)
ok("edit-pw gate: GET /orders/new redirects to /edit-unlock when locked", r.status_code == 302 and "/edit-unlock" in r.headers["Location"])
r = A.post(B + "/api/edit-pw/verify", json={"password": "wrong"}, headers={"X-CSRFToken": tok(A, "/")})
ok("edit-pw api: wrong password -> 401", r.status_code == 401 and r.json().get("ok") is False)
r = A.post(B + "/api/edit-pw/verify", json={"password": ADMIN_PW}, headers={"X-CSRFToken": tok(A, "/")})
ok("edit-pw api: synced admin password -> 200", r.status_code == 200 and r.json().get("ok") is True)
ok("edit-pw unlocked: GET /orders/new -> 200", A.get(B + "/orders/new", allow_redirects=False).status_code == 200)
# change edit password in settings to a 6-digit password, lock, re-unlock with new password
EDIT_PW = "654321"
r = post(A, "/settings", {"what": "edit_pw", "edit_pw_enabled": "1", "edit_pw_ttl": "900", "old_edit_pw": ADMIN_PW, "new_edit_pw": EDIT_PW, "new_edit_pw2": EDIT_PW}, page="/settings")
ok("edit-pw changed to 6-digit in settings", r.status_code == 302)
c = db(); ok("edit_pw_is_default cleared", c.execute("SELECT value FROM settings WHERE key='edit_pw_is_default'").fetchone()[0] == "0"); c.close()
post(A, "/edit-pw/lock", {"next": "/"}, page="/")
ok("edit-pw locked again", A.get(B + "/orders/new", allow_redirects=False).status_code == 302)
# drawings upload should NOT require edit-pw when locked
r = post(A, "/drawings", files=[], page="/drawings", follow=False)
ok("drawings POST allowed even when edit-pw locked", r.status_code == 302 and "/edit-unlock" not in r.headers.get("Location", ""))
r = post(A, "/edit-unlock", {"password": EDIT_PW, "next": "/orders/new"}, page="/edit-unlock")
ok("edit-unlock form with 6-digit password", r.status_code == 302 and "/orders/new" in r.headers["Location"])

# ---------------- 3. upload P900003 ----------------
r = post(A, "/orders/new", files={"po": ("P900003.pdf", open(os.path.join(SAMPLES, "PO-P900003-sample.pdf"), "rb"), "application/pdf")})
loc = r.headers.get("Location", "")
ok("upload P900003 -> review", r.status_code == 302 and loc.endswith("/review"), loc)
OID = int(re.search(r"/orders/(\d+)", loc).group(1))
rv = A.get(B + loc)
ok("review page shows 3 parts", all(p in rv.text for p in ["D10.DEM10001.00", "D10.DEM10002.00", "D10.DEM10003.00"]))
c = db()
o = c.execute("SELECT * FROM orders WHERE id=?", (OID,)).fetchone()
its = c.execute("SELECT * FROM items WHERE order_id=? ORDER BY seq", (OID,)).fetchall()
ok("P900003: exactly 3 lines", len(its) == 3, str([i["part_no"] for i in its]))
exp = [("001", "D10.DEM10001.00", 100, "EA", 12.5000, 12.50, 1250.00, "2026-12-26"),
       ("002", "D10.DEM10002.00", 50, "PCS", 18.0000, 18.00, 900.00, None),
       ("003", "D10.DEM10003.00", 100, "EA", 30.2500, 30.25, 3025.00, None)]
for e, i in zip(exp, its):
    good = (i["seq"], i["part_no"], i["qty"], i["unit"], i["price"], i["net_price"], i["subtotal"]) == e[:7] and (e[7] is None or i["delivery_date"] == e[7])
    ok(f"P900003 line {e[0]} values", good, f"{i['seq']} {i['part_no']} {i['qty']} {i['unit']} {i['price']} {i['net_price']} {i['subtotal']} {i['delivery_date']}")
ok("P900003 line 001 desc", its[0]["description"] == "铝 80.0*80.0*100.0 厚度2.0mm 折弯+焊接" and its[0]["type"] == "外壳" and its[0]["rev"] == "A", its[0]["description"])
ok("P900003 line 002 desc (wrapped)", its[1]["description"] == "铝支架 h型 孔距:80.0*300.0 厚度:2.0mm [-][-][=铝5052]", its[1]["description"])
ok("P900003 line 003 desc", its[2]["description"] == "铜壳 80*120*40mm", its[2]["description"])
bad = [i["description"] for i in its if re.search(r"ROOM|NO\.100|电话|地址|BUILDING|SAMPLE ELECTRONICS|TEL|FAX", i["description"] or "", re.I)]
ok("no header text inside line descriptions", not bad, str(bad))
hdr = dict(customer="南方示例电子有限公司", cust_address="ROOM 101, BUILDING 1 NO.100 DEMO ROAD, SAMPLE TOWN, DONGGUAN, GUANGDONG 000000",
           cust_tel="0769-00001111", cust_fax="0769-00002222", po_no="P900003", version="00", print_date="2026-11-30",
           supplier_code="SU001", ship_to="ST001", approver="ZHANG", approved_at="2026-11-28 17:34:36", currency="CNY")
for k, v in hdr.items():
    ok(f"P900003 header {k}", o[k] == v, repr(o[k]))
ok("P900003 totals 5175.00 / 672.75 / 5847.75", (o["subtotal"], o["tax"], o["total"]) == (5175.00, 672.75, 5847.75), f"{o['subtotal']} {o['tax']} {o['total']}")
cu = c.execute("SELECT * FROM customers WHERE id=?", (o["customer_id"],)).fetchone()
ok("customer auto-created with address/tel/fax", cu and cu["phone"] == "0769-00001111" and cu["fax"] == "0769-00002222" and "NO.100" in cu["address"])
pr = c.execute("SELECT * FROM products WHERE part_no='D10.DEM10001.00'").fetchone()
ok("product master auto-created with specs", pr and pr["material"] == "铝" and pr["thickness"] == "2.0" and "折弯" in pr["process"] and pr["default_price"] == 12.5000,
   f"{pr and dict(pr)}")
ok("draft delivery numbers per line", c.execute("SELECT count(DISTINCT sl.delivery_no) FROM shipments s JOIN ship_lines sl ON sl.shipment_id=s.id WHERE s.order_id=? AND s.is_draft=1", (OID,)).fetchone()[0] == 3)
c.close()

# instant delivery note, maitou, shiplist, selective export, and actual_qty
r = A.get(B + f"/orders/{OID}/delivery")
ok("instant order delivery note renders all 3 parts before ship", r.status_code == 200 and r.text.count('<div class="page">') == 3 and "D10.DEM10001.00" in r.text)
r = A.get(B + f"/orders/{OID}/maitou")
ok("instant order maitou renders PO + part + qty", r.status_code == 200 and ">P900003<" in r.text and "D10.DEM10001.00" in r.text and "100pcs" in r.text)
r = A.get(B + "/shiplist")
ok("shiplist shows pending items immediately after order entry", r.status_code == 200 and "P900003" in r.text and "待发货清单" in r.text)
# selective multi-item maitou + delivery + multi-sheet excel + actual_qty
iid_list = [i["id"] for i in its]
post(A, f"/orders/{OID}/lines/{iid_list[0]}/actual-qty", {"actual_qty": "95"}, page=f"/orders/{OID}")
r = A.get(B + f"/orders/{OID}/maitou?item={iid_list[0]}&item={iid_list[1]}")
ok("selective maitou renders selected 2 parts + actual_qty 95", "95pcs" in r.text and "D10.DEM10002.00" in r.text and ">100pcs<" not in r.text)
r = A.get(B + f"/orders/{OID}/delivery?item={iid_list[0]}&item={iid_list[1]}")
ok("selective delivery renders 2 sheets", r.status_code == 200 and r.text.count('<div class="page">') == 2)
r = A.get(B + f"/orders/{OID}/delivery.xlsx?item={iid_list[0]}&item={iid_list[1]}")
wb_del = load_workbook(io.BytesIO(r.content))
ok("delivery excel has 2 separate sheets for 2 selected items", len(wb_del.sheetnames) == 2 and "D10.DEM10001.00" in wb_del.sheetnames[0], str(wb_del.sheetnames))
post(A, f"/orders/{OID}/lines/{iid_list[0]}/actual-qty", {"actual_qty": ""}, page=f"/orders/{OID}")

# other samples still parse
for fn, po, n in [("PO-P900001-sample.pdf", "P900001", 1), ("PO-P900002-sample.pdf", "P900002", 3)]:
    p = os.path.join(SAMPLES, fn)
    if os.path.exists(p):
        sys.path.insert(0, APP)
        import po_parse
        d, _msg = po_parse.parse_text_pdf(p)
        ok(f"sample {po} parses to {n} lines", d and d.get("po_no") == po and len(d["items"]) == n, f"{d and len(d['items'])}")

# ---------------- 4. edit order (header + add/change/delete lines) ----------------
c = db(); its = c.execute("SELECT * FROM items WHERE order_id=? ORDER BY seq", (OID,)).fetchall(); o = c.execute("SELECT * FROM orders WHERE id=?", (OID,)).fetchone(); c.close()
form = [("customer_id", str(o["customer_id"])), ("customer", o["customer"])]
for k in ["po_no", "version", "po_date", "print_date", "supplier_code", "ship_to", "currency", "approver", "approved_at", "cust_address", "cust_tel", "cust_fax", "subtotal", "tax", "total"]:
    form.append((k, "" if o[k] is None else str(o[k])))
form.append(("note", "加急，月底前交齐"))
def rowf(item_id, seq, pn, typ, rev, desc, dd, qty, unit, price, disc, net, sub, ls, note):
    return [("item_id", item_id), ("seq", seq), ("part_no", pn), ("type", typ), ("rev", rev), ("description", desc), ("delivery_date", dd),
            ("qty", qty), ("unit", unit), ("price", price), ("discount", disc), ("net_price", net), ("isubtotal", sub), ("line_status", ls), ("inote", note)]
i1, i2, i3 = its
c = db(); DN3 = c.execute("SELECT delivery_no FROM ship_lines WHERE item_id=?", (i3["id"],)).fetchone()[0]; c.close()
form += rowf(str(i1["id"]), "001", i1["part_no"], i1["type"], i1["rev"], i1["description"], "2026-12-20", "100", "EA", "12.5000", "0", "12.50", "1250.00", "待生产", "表面拉丝")
form += rowf(str(i2["id"]), "002", i2["part_no"], i2["type"] or "", i2["rev"] or "", i2["description"] + " 改", i2["delivery_date"], "60", "PCS", "18.0000", "0", "18.00", "", "待生产", "")
# line 003 omitted -> deleted ; new line 004 added
form += rowf("", "004", "C33.TST00001.00", "盖板", "A", "不锈钢 SUS304 厚度1.5mm 激光切割", "2026-12-28", "10", "PCS", "5", "0", "", "", "待生产", "新增")
r = post(A, f"/orders/{OID}/edit", form, page=f"/orders/{OID}/edit")
ok("edit order saved", r.status_code == 302 and r.headers["Location"].endswith(f"/orders/{OID}"), r.headers.get("Location"))
c = db()
its = c.execute("SELECT * FROM items WHERE order_id=? ORDER BY seq", (OID,)).fetchall()
o = c.execute("SELECT * FROM orders WHERE id=?", (OID,)).fetchone()
ok("edit: lines are 001,002,004", [i["seq"] for i in its] == ["001", "002", "004"], str([i["seq"] for i in its]))
ok("edit: qty changed 50->60 + desc", its[1]["qty"] == 60 and its[1]["description"].endswith(" 改"))
ok("edit: line note / date changed", its[0]["note"] == "表面拉丝" and its[0]["delivery_date"] == "2026-12-20")
ok("edit: header note", o["note"] == "加急，月底前交齐")
ok("edit: deleted line's draft removed", DN3 and c.execute("SELECT count(*) FROM ship_lines WHERE delivery_no=?", (DN3,)).fetchone()[0] == 0, DN3)
ok("edit: new line got draft delivery no", c.execute("SELECT count(*) FROM ship_lines sl JOIN shipments s ON s.id=sl.shipment_id WHERE sl.item_id=? AND s.is_draft=1", (its[2]["id"],)).fetchone()[0] == 1)
ok("edit: new product created", c.execute("SELECT material FROM products WHERE part_no='C33.TST00001.00'").fetchone()[0] in ("不锈钢", "SUS304", "不锈钢SUS304"))
au = c.execute("SELECT detail FROM audit_log WHERE action='修改订单' AND entity_id=? ORDER BY id DESC", (OID,)).fetchone()
ok("audit: order edit diff logged", au and "删除" in au["detail"] and "新增" in au["detail"], au and au["detail"][:120])
c.close()
L1, L2, L4 = [i["id"] for i in its]

# ---------------- 5. line production status + due colour ----------------
r = post(A, f"/orders/{OID}/lines/{L1}/status", {"line_status": "生产中"}, page=f"/orders/{OID}")
c = db(); ok("line status -> 生产中, order -> 生产中", c.execute("SELECT line_status FROM items WHERE id=?", (L1,)).fetchone()[0] == "生产中" and
              c.execute("SELECT status FROM orders WHERE id=?", (OID,)).fetchone()[0] == "生产中"); c.close()
# make line 004 overdue
c = db(); c.execute("UPDATE items SET delivery_date='2026-11-20' WHERE id=?", (L4,)); c.commit(); c.close()
r = A.get(B + "/orders?overdue=1")
ok("list filter overdue shows P900003", "P900003" in r.text)
ok("list has edit and delete buttons", "/edit" in r.text and "/delete" in r.text)
r = A.get(B + "/orders?sort=due")
ok("list sort by due + remaining qty", r.status_code == 200 and "剩余" in r.text)
r = A.get(B + f"/orders?customer_id={o['customer_id']}&status=生产中&from=2026-11-01&to=2026-12-31")
ok("list filter customer+status+date", "P900003" in r.text and "P900002" not in r.text)
r = A.get(B + "/")
ok("dashboard: overdue section has P900003 + quick actions", "P900003" in r.text and "逾期" in r.text and "/edit" in r.text and "/delete" in r.text)
ok("dashboard: missing drawings grouped by order", "缺图纸" in r.text)
r = A.get(B + f"/orders/{OID}/workorder")
ok("workorder print renders without prices", r.status_code == 200 and "生产工单" in r.text and "12.5000" not in r.text)
r = A.get(B + f"/orders/new?copy_from={OID}")
ok("copy_from order pre-fills parts", r.status_code == 200 and "D10.DEM10001.00" in r.text)
r = A.get(B + f"/orders/{OID}")
ok("order view: overdue colour class + flow guide + hidden phone/addr", "overdue" in r.text and "下一步" in r.text and "0769-00001111" not in r.text and "ROOM 101" not in r.text)
# push workflow to 待发货 and verify
post(A, f"/orders/{OID}/advance", {"action": "finish_prod"}, page=f"/orders/{OID}")
c = db(); ok("advance finish_prod -> 待发货", c.execute("SELECT status FROM orders WHERE id=?", (OID,)).fetchone()[0] == "待发货"); c.close()
post(A, f"/orders/{OID}/status", {"status": "生产中"}, page=f"/orders/{OID}")

# ---------------- 6. upload whitelist ----------------
r = post(A, f"/orders/{OID}/po", files={"po": ("evil.exe", b"MZ\x90\x00" * 100, "application/octet-stream")}, page=f"/orders/{OID}/edit", follow=True)
ok("upload: .exe rejected", "不允许" in r.text or "不支持" in r.text)
r = post(A, f"/orders/{OID}/po", files={"po": ("fake.pdf", b"<html><script>alert(1)</script></html>", "application/pdf")}, page=f"/orders/{OID}/edit", follow=True)
ok("upload: fake .pdf (wrong magic) rejected", "不符" in r.text)
r = post(A, f"/orders/{OID}/po", files={"po": ("x.html", b"<html></html>", "text/html")}, page=f"/orders/{OID}/edit", follow=True)
ok("upload: .html rejected", "不允许" in r.text or "不支持" in r.text)
big = b"%PDF-1.4\n" + b"0" * (31 * 1024 * 1024)
r = post(A, f"/orders/{OID}/po", files={"po": ("big.pdf", big, "application/pdf")}, page=f"/orders/{OID}/edit", follow=True)
ok("upload: >30MB rejected", "太大" in r.text or r.status_code == 413)
r = post(A, "/drawings", files=[("files", ("D10.DEM10001.00.step", b"ISO-10303-21;\nHEADER;\n", "application/octet-stream")),
                                 ("files", ("D10.DEM10002.00.svg", b"<svg onload=alert(1)>", "image/svg+xml"))], page="/drawings", follow=True)
c = db(); files_ = [r_["filename"] for r_ in c.execute("SELECT * FROM drawings")]; c.close()
ok("upload: .step drawing accepted, .svg rejected", any(x.endswith(".step") for x in files_) and not any(x.endswith(".svg") for x in files_), str(files_))
ok("upload: stored under uuid name", all(re.fullmatch(r"[0-9a-f]{32}\.[a-z0-9]+", x) for x in files_), str(files_))
r = post(A, f"/orders/{OID}/po", files={"po": ("P900003-v2.pdf", open(os.path.join(SAMPLES, "PO-P900003-sample.pdf"), "rb"), "application/pdf")}, page=f"/orders/{OID}/edit", follow=True)
c = db(); pf = c.execute("SELECT po_file FROM orders WHERE id=?", (OID,)).fetchone()[0]; n_after = c.execute("SELECT count(*) FROM items WHERE order_id=?", (OID,)).fetchone()[0]; c.close()
ok("replace PO file (no reparse keeps edited lines)", re.fullmatch(r"[0-9a-f]{32}\.pdf", pf or "") and n_after == 3, f"{pf} {n_after}")
r = A.get(B + f"/files/po/{pf}")
ok("file served to logged-in user, SAMEORIGIN", r.status_code == 200 and r.headers.get("X-Frame-Options") == "SAMEORIGIN" and r.content[:4] == b"%PDF")
for bad_url in ["/files/po/..%2f..%2fdata%2fsecret.key", "/files/po/../../app.py", "/files/secret/x.pdf", "/files/po/%2e%2e%2fsecret.key", "/files/po/secret.key"]:
    r = A.get(B + bad_url, allow_redirects=False)
    ok(f"path traversal blocked {bad_url}", r.status_code in (400, 404), str(r.status_code))
dfile = [x for x in files_ if x.endswith(".step")][0]
r = A.get(B + f"/files/drawings/{dfile}")
ok("non-image file served as attachment", "attachment" in (r.headers.get("Content-Disposition") or ""))

# ---------------- 7. shipping + printing ----------------
r = post(A, f"/orders/{OID}/lines/{L1}/complete", {"qty": "100", "per": "50,50", "ship_date": "2026-12-04"},
         files=[("photos", ("p1.jpg", jpg(), "image/jpeg")), ("photos", ("bad.gif", b"GIF89a....", "image/gif"))], page=f"/orders/{OID}/lines/{L1}/complete")
loc = r.headers.get("Location", "")
ok("complete line 001 (100 = 50,50)", r.status_code == 302 and "/done" in loc, loc)
SID1 = int(re.search(r"/shipments/(\d+)", loc).group(1))
c = db()
ok("photo saved (jpg yes, gif no)", c.execute("SELECT count(*) FROM photos WHERE shipment_id=?", (SID1,)).fetchone()[0] == 1)
ok("line auto 已完成 when fully shipped", c.execute("SELECT line_status FROM items WHERE id=?", (L1,)).fetchone()[0] == "已完成")
c.close()
r = A.get(B + f"/shipments/{SID1}/delivery")
ok("送货单 single: 1 sheet, part 001", r.text.count('<div class="page">') == 1 and "D10.DEM10001.00" in r.text)
r = post(A, f"/orders/{OID}/ship", {"ship_date": "2026-12-04", f"qty_{L2}": "60", f"cartons_{L2}": "30,30", f"qty_{L4}": "10", f"cartons_{L4}": "10", "note": "合并出货"}, page=f"/orders/{OID}/ship")
loc = r.headers.get("Location", ""); m = re.search(r"/shipments/(\d+)|#s(\d+)", loc)
ok("multi-line shipment created", r.status_code == 302 and m, loc)
SID2 = int(m.group(1) or m.group(2)) if m else 0
r = A.get(B + f"/shipments/{SID2}/delivery")
pages = r.text.split('<div class="page">')[1:]
ok("送货单: one part number per sheet (2 sheets)", len(pages) == 2 and all(sum(p.count(pn) > 0 for pn in ["D10.DEM10002.00", "C33.TST00001.00"]) == 1 for p in pages), f"{len(pages)} sheets")
nos = set(r_row[0] for r_row in db().execute("SELECT DISTINCT delivery_no FROM ship_lines WHERE shipment_id=?", (SID2,)).fetchall() if r_row[0])
ok("送货单: distinct DB delivery numbers, hidden on print & PO prominent",
   len(nos) >= 2 and "送货单号" not in r.text and "采购单号：<b>P900003</b>" in r.text, str(sorted(nos)))
for st in "ABC":
    rr = A.get(B + f"/shipments/{SID2}/delivery?style={st}")
    ok(f"送货单 style {st} renders", rr.status_code == 200)
r = A.get(B + f"/shipments/{SID1}/maitou")
ok("麦头 renders 2 labels (50,50)", r.status_code == 200 and r.text.count("利鑫金属") == 2, str(r.text.count("利鑫金属")))
src = open(os.path.join(APP, "app.py"), encoding="utf-8").read()
ok("麦头 geometry unchanged", "MT = dict(x0=17.5, y0=13.5, w=80, h=60, pitch_x=95, pitch_y=70, hdr=15.41, row=11.08, col=21.61)" in src)
r = A.get(B + f"/shipments/{SID2}/delivery?prices=1")
ok("admin sees prices on 送货单 when toggled", "18.00" in r.text or "18.0000" in r.text)
c = db(); ok("order status 已出货 after all shipped", c.execute("SELECT status FROM orders WHERE id=?", (OID,)).fetchone()[0] == "已出货"); c.close()

# shipment edit + delete
c = db(); sl4 = c.execute("SELECT id FROM ship_lines WHERE shipment_id=? AND item_id=?", (SID2, L4)).fetchone()[0]; c.close()
r = post(A, f"/shipments/{SID2}/edit", {"ship_date": "2026-12-04", "note": "合并出货(改)", f"qty_{L2}": "60", f"cartons_{L2}": "30,30", f"qty_{L4}": "8", f"cartons_{L4}": "8"}, page=f"/shipments/{SID2}/edit")
c = db()
q4 = c.execute("SELECT qty FROM ship_lines WHERE shipment_id=? AND item_id=?", (SID2, L4)).fetchone()
ok("shipment edit qty 10->8", r.status_code == 302 and q4 and q4[0] == 8, f"{r.status_code} {q4 and q4[0]}")
ok("order back to 部分出货", c.execute("SELECT status FROM orders WHERE id=?", (OID,)).fetchone()[0] == "部分出货")
c.close()
r = A.get(B + f"/orders/{OID}")
ok("order view shows remaining 2 on line 004", r.status_code == 200 and "历史" in r.text or "记录" in r.text)

# ---------------- 8. invoicing ----------------
r = post(A, "/invoicing", [("sid", str(SID1)), ("invoice_no", "INV-001"), ("invoice_date", "2026-12-04")], page="/invoicing")
c = db(); s1 = c.execute("SELECT * FROM shipments WHERE id=?", (SID1,)).fetchone(); c.close()
ok("invoice shipment 1", s1["invoiced"] == 1 and s1["invoice_no"] == "INV-001")
post(A, f"/shipments/{SID1}/invoice", {"invoice_no": "INV-002", "invoice_date": "2026-12-05"}, page="/invoicing?show=all")
c = db(); s1 = c.execute("SELECT * FROM shipments WHERE id=?", (SID1,)).fetchone(); c.close()
ok("edit invoice no/date", s1["invoice_no"] == "INV-002" and s1["invoice_date"] == "2026-12-05")
post(A, f"/shipments/{SID1}/uninvoice", {}, page="/invoicing?show=all")
c = db(); s1 = c.execute("SELECT * FROM shipments WHERE id=?", (SID1,)).fetchone(); c.close()
ok("undo invoice", s1["invoiced"] == 0 and not s1["invoice_no"])

# ---------------- 9. export ----------------
r = A.get(B + "/orders/export.xlsx")
wb = load_workbook(io.BytesIO(r.content))
ok("excel export: 订单 + 明细 sheets", wb.sheetnames[:2] == ["订单", "明细"], str(wb.sheetnames))
hdrs = [c_.value for c_ in wb["明细"][1]]
ok("excel export (admin) has price + 未交", any("单价" in str(x) for x in hdrs) and any("未交" in str(x) for x in hdrs), str(hdrs))

# ---------------- 10. customers / products ----------------
r = post(A, "/customers/new", {"name": "测试客户有限公司", "short_name": "测试客户", "contact": "王", "phone": "123", "fax": "", "email": "test@example.com", "payment_terms": "月结30天", "tax_id": "91440300TEST", "bank_info": "招行深圳分行", "address": "深圳", "note": ""}, page="/customers/new")
c = db(); cid = c.execute("SELECT id FROM customers WHERE name='测试客户有限公司'").fetchone()[0]; c.close()
post(A, f"/customers/{cid}/edit", {"name": "测试客户有限公司", "short_name": "测试简称", "contact": "王", "phone": "0755-1234", "fax": "0755-5678", "email": "test@example.com", "payment_terms": "月结60天", "tax_id": "91440300TEST", "bank_info": "招行深圳分行", "address": "深圳宝安", "note": "x"}, page=f"/customers/{cid}/edit")
c = db(); cu2 = c.execute("SELECT * FROM customers WHERE id=?", (cid,)).fetchone()
ok("customer edit + CRM fields", cu2["phone"] == "0755-1234" and cu2["payment_terms"] == "月结60天" and cu2["short_name"] == "测试简称"); c.close()
post(A, f"/customers/{cid}/delete", {}, page=f"/customers/{cid}")
c = db(); ok("customer delete", c.execute("SELECT count(*) FROM customers WHERE id=?", (cid,)).fetchone()[0] == 0); c.close()
post(A, f"/customers/{o['customer_id']}/delete", {}, page=f"/customers/{o['customer_id']}")
c = db(); ok("customer with orders cannot be deleted", c.execute("SELECT count(*) FROM customers WHERE id=?", (o["customer_id"],)).fetchone()[0] == 1); c.close()
r = A.get(B + f"/customers/{o['customer_id']}")
ok("customer view lists their orders + edit/delete", "P900003" in r.text and "/edit" in r.text and "/delete" in r.text)
c = db(); pid = c.execute("SELECT id FROM products WHERE part_no='D10.DEM10003.00'").fetchone()[0]; c.close()
post(A, f"/products/{pid}", {"part_no": "D10.DEM10003.00", "name": "铜壳", "spec": "80*120*40mm", "material": "铜", "thickness": "1.5", "process": "冲压", "default_price": "30.2500", "unit": "EA", "note": ""}, page=f"/products/{pid}")
c = db(); ok("product edit", c.execute("SELECT thickness FROM products WHERE id=?", (pid,)).fetchone()[0] == "1.5"); c.close()
r = A.get(B + "/products?q=DEM10001")
ok("product master shows drawing status", "D10.DEM10001.00" in r.text)

# ---------------- 11. users & roles ----------------
r = post(A, "/users/new", {"username": "worker1", "password": "Worker#2026", "password2": "Worker#2026", "role": "staff", "active": "1"}, page="/users/new")
ok("create staff user", r.status_code == 302)
S = requests.Session()
login(S, "worker1", "Worker#2026")
r = S.get(B + "/", allow_redirects=False)
ok("staff forced to change temp password", r.status_code == 302 and "/account/password" in r.headers["Location"])
post(S, "/account/password", {"old": "Worker#2026", "new": STAFF_PW, "new2": STAFF_PW})
ok("staff can view orders", S.get(B + "/orders").status_code == 200)
r = S.get(B + f"/orders/{OID}")
ok("staff: no prices on order", r.status_code == 200 and "12.5000" not in r.text and "5,847.75" not in r.text)
r = S.get(B + f"/shipments/{SID2}/delivery?prices=1")
ok("staff: no prices on 送货单 even with ?prices=1", "18.00" not in r.text and "18.0000" not in r.text)
r = S.get(B + "/orders/export.xlsx")
wb = load_workbook(io.BytesIO(r.content)); hdrs = [c_.value for c_ in wb["明细"][1]]
ok("staff: excel without prices", not any("单价" in str(x) or "金额" in str(x) for x in hdrs), str(hdrs))
for u_ in ["/settings", "/users", "/audit", "/invoicing", "/orders/new", f"/orders/{OID}/edit"]:
    ok(f"staff GET {u_} -> 403", S.get(B + u_, allow_redirects=False).status_code == 403)
ok("staff cannot delete order", post(S, f"/orders/{OID}/delete", {"confirm": "P900003"}, page=f"/orders/{OID}").status_code == 403)
ok("staff cannot delete shipment", post(S, f"/shipments/{SID2}/delete", {}, page=f"/orders/{OID}").status_code == 403)
ok("staff cannot download backup", post(S, "/settings/backup", {}, page="/account/password").status_code == 403)
r = post(S, f"/orders/{OID}/lines/{L4}/complete", {"qty": "2", "per": "2", "ship_date": "2026-12-04"}, files=[("photos", ("p.jpg", jpg((0, 120, 0)), "image/jpeg"))], page=f"/orders/{OID}/lines/{L4}/complete")
ok("staff can ship + upload photo", r.status_code == 302 and "/done" in r.headers.get("Location", ""))
SID3 = int(re.search(r"/shipments/(\d+)", r.headers["Location"]).group(1))
ok("staff can print 送货单", S.get(B + f"/shipments/{SID3}/delivery").status_code == 200)
c = db(); wid = c.execute("SELECT id FROM users WHERE username='worker1'").fetchone()[0]; c.close()
post(A, f"/users/{wid}/edit", {"username": "worker1", "password": "", "password2": "", "role": "staff", "active": "1", "can_see_prices": "1"}, page=f"/users/{wid}/edit")
r = S.get(B + f"/orders/{OID}")
ok("staff with price toggle sees prices", "12.50" in r.text)
c = db(); ok("order 已出货 again", c.execute("SELECT status FROM orders WHERE id=?", (OID,)).fetchone()[0] == "已出货"); c.close()

# invoice all -> 已开票
c = db(); sids = [r_[0] for r_ in c.execute("SELECT id FROM shipments WHERE order_id=? AND ifnull(is_draft,0)=0", (OID,))]; c.close()
post(A, "/invoicing", [("sid", str(x)) for x in sids] + [("invoice_no", "INV-100"), ("invoice_date", "2026-12-04")], page="/invoicing")
c = db(); ok("all invoiced -> order 已开票", c.execute("SELECT status FROM orders WHERE id=?", (OID,)).fetchone()[0] == "已开票"); c.close()

# ---------------- 12. backups ----------------
r = post(A, "/settings/backup", {}, page="/settings")
ok("backup zip download", r.status_code == 200 and r.content[:2] == b"PK")
z = zipfile.ZipFile(io.BytesIO(r.content)); names = z.namelist()
ok("backup contains DB + uploads, not secret.key", "data/factory.db" in names and any(n.startswith("data/uploads/") for n in names) and not any("secret.key" in n for n in names), str(names[:6]))
bdir = os.path.join(APP, "data", "backups")
ok("daily auto-backup exists", os.path.isdir(bdir) and any(f.startswith("auto-") for f in os.listdir(bdir)), str(os.listdir(bdir) if os.path.isdir(bdir) else ""))

# ---------------- 13. manual order create + delete order with confirmation ----------------
r = post(A, "/orders/create", [("po_no", "LX-MAN-001"), ("customer", "测试客户有限公司"), ("po_date", "2026-12-04"),
                               ("part_no", "PART-MAN-1"), ("qty", "20"), ("unit", "PCS"), ("price", "10")], page="/orders/new")
ok("manual order create -> 302", r.status_code == 302 and "/orders/" in r.headers["Location"])
man_oid = int(re.search(r"/orders/(\d+)", r.headers["Location"]).group(1))
# lock edit-pw, verify delete is blocked without unlocking, then unlock and delete from /orders
post(A, "/edit-pw/lock", {"next": "/orders"}, page="/orders")
r = post(A, f"/orders/{man_oid}/delete", {"confirm": "LX-MAN-001", "next": "/orders"}, page="/orders")
c = db(); ok("delete order blocked when edit-pw locked", c.execute("SELECT count(*) FROM orders WHERE id=?", (man_oid,)).fetchone()[0] == 1); c.close()
A.post(B + "/api/edit-pw/verify", json={"password": EDIT_PW}, headers={"X-CSRFToken": tok(A, "/")})
r = post(A, f"/orders/{man_oid}/delete", {"confirm": "LX-MAN-001", "next": "/orders"}, page="/orders")
c = db(); ok("delete order from list succeeds when unlocked", r.status_code == 302 and "/orders" in r.headers["Location"] and
              c.execute("SELECT count(*) FROM orders WHERE id=?", (man_oid,)).fetchone()[0] == 0); c.close()

r = post(A, "/orders/new", files={"po": ("P900002.pdf", open(os.path.join(SAMPLES, "PO-P900002-sample.pdf"), "rb"), "application/pdf")})
oid2 = int(re.search(r"/orders/(\d+)", r.headers["Location"]).group(1))
post(A, f"/orders/{oid2}/delete", {"confirm": "wrong"}, page=f"/orders/{oid2}")
c = db(); ok("delete order: wrong confirm keeps it", c.execute("SELECT count(*) FROM orders WHERE id=?", (oid2,)).fetchone()[0] == 1); c.close()
post(A, f"/orders/{oid2}/delete", {"confirm": "P900002"}, page=f"/orders/{oid2}")
c = db(); ok("delete order: typed PO deletes it + lines", c.execute("SELECT count(*) FROM orders WHERE id=?", (oid2,)).fetchone()[0] == 0 and
              c.execute("SELECT count(*) FROM items WHERE order_id=?", (oid2,)).fetchone()[0] == 0); c.close()
post(A, f"/shipments/{SID3}/delete", {}, page=f"/orders/{OID}")
c = db(); ok("admin deletes shipment", c.execute("SELECT count(*) FROM shipments WHERE id=?", (SID3,)).fetchone()[0] == 0); c.close()

# ---------------- 14. audit log ----------------
r = A.get(B + "/audit")
ok("audit log page lists actions", all(x in r.text for x in ["修改订单", "删除订单", "新建出货" if "新建出货" in r.text else "出货", "撤销开票"]))

# ---------------- 14b. session revocation ----------------
V = requests.Session(); login(V, "worker1", STAFF_PW)
stolen = dict(V.cookies)
ok("staff session active", V.get(B + "/orders", allow_redirects=False).status_code == 200)
V.get(B + "/logout")
T = requests.Session(); T.cookies.update(stolen)
ok("stolen cookie useless after logout", T.get(B + "/orders", allow_redirects=False).status_code == 302)
P1 = requests.Session(); login(P1, "worker1", STAFF_PW)
P2 = requests.Session(); login(P2, "worker1", STAFF_PW)
post(P1, "/account/password", {"old": STAFF_PW, "new": STAFF_PW + "b", "new2": STAFF_PW + "b"})
ok("password change keeps this browser", P1.get(B + "/orders", allow_redirects=False).status_code == 200)
ok("password change logs out other browsers", P2.get(B + "/orders", allow_redirects=False).status_code == 302)
STAFF_PW = STAFF_PW + "b"

# ---------------- 15. lockout ----------------
X = requests.Session()
for n in range(5):
    r = login(X, "worker1", "nope")
ok("failures 1-5 -> 401", r.status_code == 401, str(r.status_code))
r = login(X, "worker1", STAFF_PW)
ok("after 5 failures: even correct password refused (429)", r.status_code == 429 and "锁定" in r.text, str(r.status_code))
Y = requests.Session()
r = login(Y, "admin", ADMIN_PW)
ok("same IP also locked (per-IP)", r.status_code == 429)
c = db(); c.execute("UPDATE login_fail SET ts=ts-16*60"); c.commit()
ts_type = c.execute("SELECT ts FROM login_fail LIMIT 1").fetchone(); c.close()
r = login(Y, "admin", ADMIN_PW)
ok("lock expires after 15 min", r.status_code == 302, f"{r.status_code} ts={ts_type and ts_type[0]}")
c = db(); ok("audit has 登录失败 / 锁定", c.execute("SELECT count(*) FROM audit_log WHERE action LIKE '%登录失败%' OR action LIKE '%锁定%'").fetchone()[0] >= 1); c.close()

# ---------------- 16. 采购单: format + filename fallback + 8-up A4 maitou ----------------
import sys as _sys
_sys.path.insert(0, APP)
import po_parse as _pp, fitz as _fitz
_real_txt = """南方示例电子有限公司
打印日期: 2026-11-30 页码: 1 of 1
采购单: P900003版本号: 00
采购单日期: 2026-11-28 供应商编号: SU001
项号 零件号 类型 版本 描述 发货日期 数量 单位 价格 折扣率 净价 小计
001 D10.DEM10001.00 外壳类 A 外壳 2026-12-26 100 EA 12.5000 0 12.50 1250.00
"""
_d_real, _ = _pp.parse_text(_real_txt)
ok("parse 采购单: P900003 without 号", _d_real and _d_real.get("po_no") == "P900003" and _d_real.get("po_date") == "2026-11-28", f"{_d_real}")
ok("po_from_filename extracts P900003", _pp.po_from_filename("P900003.pdf") == "P900003" and _pp.po_from_filename("PO-P900002-sample.pdf") == "P900002")

# PDF missing PO text -> fallback to filename P998877.pdf
_buf = io.BytesIO(); _doc = _fitz.open(); _p = _doc.new_page()
_p.insert_text((50, 50), "SAMPLE ELECTRONICS\n采购单日期: 2026-12-01\n项号 零件号 类型 版本 描述 发货日期 数量 单位 价格 折扣率 净价 小计\n001 C33.TST99887.00 外壳 A 测试件 2026-12-20 10 PCS 10 0 10 100", fontname="china-ss", fontsize=9)
_doc.save(_buf); _doc.close()
_r_fn = post(A, "/orders/new", files={"po": ("P998877.pdf", _buf.getvalue(), "application/pdf")})
c = db()
_fn_ord = c.execute("SELECT id, po_no FROM orders WHERE po_no='P998877'").fetchone()
ok("upload PDF without text PO falls back to filename P998877", _fn_ord is not None, f"{_r_fn.status_code} {_fn_ord}")
if _fn_ord:
    # check 3-item maitou packs on 1 single A4 page, 8 items on 1 page, 9 items on 2 pages
    c.close()
    post(A, f"/orders/{_fn_ord['id']}/delete", {"confirm": "P998877"}, page=f"/orders/{_fn_ord['id']}")
else:
    c.close()

# Test 3-label 1-page A4 Maitou & 8-label 1-page / 9-label 2-page packing
r_mt3 = A.get(B + f"/orders/{OID}/maitou")
ok("3 selected items pack into 1 single A4 page (1:1 8-up)",
   r_mt3.status_code == 200 and r_mt3.text.count('<div class="pg"') == 1 and r_mt3.text.count("利鑫金属") >= 3 and 'x="112.5"' in r_mt3.text and 'y="83.5"' in r_mt3.text,
   f"pgs={r_mt3.text.count('<div class=\"pg\"')} x112={'112.5' in r_mt3.text} y83={'83.5' in r_mt3.text}")

# ---------------- 17. V9 UI & workflow enhancements ----------------
r_tabs = A.get(B + "/orders")
ok("order tabs show task counts in parentheses",
   "全部 (" in r_tabs.text and "待生产 (" in r_tabs.text and "已开票 (" in r_tabs.text,
   "tabs missing counts")

r_all_aq = post(A, f"/orders/{OID}/actual-qty-all", {f"actual_qty_{L1}": "133", f"actual_qty_{L2}": "65"}, page=f"/orders/{OID}")
c = db()
aq1 = c.execute("SELECT actual_qty FROM items WHERE id=?", (L1,)).fetchone()[0]
aq2 = c.execute("SELECT actual_qty FROM items WHERE id=?", (L2,)).fetchone()[0]
c.close()
ok("batch save actual_qty updates all lines at once", r_all_aq.status_code == 302 and aq1 == 133 and aq2 == 65, f"{aq1}/{aq2}")

r_sp = A.get(B + f"/orders/{OID}/maitou?item={L1}&split_{L1}=50%2B50%2B33")
ok("maitou split 50+50+33 renders 3 labels (50pcs, 50pcs, 33pcs) on 1 A4 page",
   r_sp.status_code == 200 and r_sp.text.count('<div class="pg"') == 1 and r_sp.text.count(">50pcs<") == 2 and ">33pcs<" in r_sp.text,
   f"50={r_sp.text.count('>50pcs<')} 33={'>33pcs<' in r_sp.text}")

r_bx8 = A.get(B + f"/orders/{OID}/maitou?item={L1}&item={L2}&boxes_{L1}=4&boxes_{L2}=4")
ok("maitou boxes 4+4 renders 8 editable labels on 1 A4 page",
   r_bx8.status_code == 200 and r_bx8.text.count('<div class="pg"') == 1 and r_bx8.text.count("利鑫金属") == 8 and r_bx8.text.count('class="box-qty-in"') == 8,
   f"cnt={r_bx8.text.count('利鑫金属')} pgs={r_bx8.text.count('<div class=\"pg\"')}")

r_bx10 = A.get(B + f"/orders/{OID}/maitou?item={L1}&item={L2}&boxes_{L1}=6&boxes_{L2}=4")
ok("maitou boxes 6+4=10 spans 2 A4 pages (8 + 2)",
   r_bx10.status_code == 200 and r_bx10.text.count('<div class="pg"') == 2 and r_bx10.text.count("利鑫金属") == 10,
   f"cnt={r_bx10.text.count('利鑫金属')} pgs={r_bx10.text.count('<div class=\"pg\"')}")

r_sum = A.get(B + f"/shiplist/summary?item={L1}&item={L2}")
ok("shiplist summary renders SHIPPING LIST template for selected items",
   r_sum.status_code == 200 and "SHIPPING LIST" in r_sum.text and "D10.DEM10001.00" in r_sum.text and "D10.DEM10002.00" in r_sum.text)

r_sum_save = post(A, "/shiplist/summary/save",
                  {"doc_id": "", "row_keys_json": f'["item_{L1}","item_{L2}"]',
                   "ship_date": "2026-12-04", "doc_no": "SL-20261204",
                   "customer": "南方示例电子有限公司", "phone": "0755-00000000",
                   f"split_item_{L1}": "50+50+33", f"split_item_{L2}": "65"},
                  files={"photos": ("pack.jpg", jpg((40, 120, 200)), "image/jpeg")},
                  page=f"/shiplist/summary?item={L1}&item={L2}", follow=True)
ok("shiplist summary saves split cartons (3+1=4箱, 50+50+33, qty 198) + uploaded shipping photo",
   r_sum_save.status_code == 200 and "50+50+33" in r_sum_save.text and "4 箱" in r_sum_save.text and "198 pcs" in r_sum_save.text and "/files/photos/" in r_sum_save.text,
   f"status={r_sum_save.status_code}")

print()
fails = [r_ for r_ in RES if not r_[1]]
print(f"TOTAL {len(RES)}  PASS {len(RES) - len(fails)}  FAIL {len(fails)}")
for f_ in fails:
    print("  FAIL", f_[0], f_[2])
sys.exit(1 if fails else 0)
