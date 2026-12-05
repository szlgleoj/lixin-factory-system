# Lixin Factory System / 利鑫金属 订单管理系统

A local order-management system for a sheet-metal shop: upload a customer purchase order, recognize it, generate work orders, match drawings, record actual quantities after production, then print delivery notes and shipping marks (唛头), and follow through shipping lists and invoicing.

Built for 深圳市利鑫金属制品有限公司 (Lixin Metal, Shenzhen). The UI is Simplified Chinese. Stack: Python, Flask, Waitress, SQLite. Primarily used on Windows; also runs on Linux and macOS.

This repository was prepared with AI-assisted development. **Sample purchase orders and demo data in this repo are fictional** (redacted / replaced). They are for trying the parser and walking through the workflow, not real customer records.

The app is served at **http://localhost:5000** (bookmark it; you do not have to launch the browser from the start script every time).

---

## English

### Features

- **Orders**: upload a text-layer PDF purchase order for automatic recognition (header + line items). The review and edit pages can change every header field and every line (part number, description, quantity, unit, price, delivery date, line notes, production status), add or delete lines (a line that already has shipments cannot be deleted), replace the original PO file (optionally re-parse it), and delete an order after typing the PO number to confirm.
- **Order list**: filter by customer, status, PO date range, overdue, or due within 7 days; sort by delivery date; each row shows ordered / shipped / remaining. Overdue dates are red, due-within-7-days are yellow. Excel export (orders + line items; staff exports omit prices).
- **Production status**: each line is 待生产 / 生产中 / 已完成. When a line is fully shipped it is marked completed automatically.
- **Product master**: part number, name, spec, material, thickness, process, default unit price, drawing status. Created or updated automatically when a PO is uploaded or edited (material, thickness, and process are inferred from the description), and can be edited by hand.
- **Customers**: add, edit, delete (a customer with orders cannot be deleted). The customer page lists that customer's orders.
- **Shipping**: edit or delete shipments (delete requires admin). The work-order page shows shipment history. Delivery-note numbers increment daily and deleted numbers are not reused. One part number per delivery note.
- **Invoicing**: mark shipments invoiced, edit invoice number/date, or undo invoicing.
- **Dashboard**: overdue, due within 7 days, today's shipments, and missing drawings (grouped by order, only lines not fully shipped).
- **Audit log**: logins, failed logins, order create/edit/delete (with diffs), shipments, invoicing, user and settings changes (admins only).
- **Print**: delivery notes (several templates), shipping marks (唛头) at CAD 1:1, shipping lists, and work orders. Packing photos can be taken on a phone and are compressed automatically.

### Recommended workflow

1. Maintain customer name, contact, phone, and ship-to address under **客户** (a name can also be created automatically when a PO is recognized).
2. Use **＋新建订单** to upload a **text-layer PDF** purchase order. The system reads the PO number, part numbers, quantities, and prices, creates a work order (status: 待生产), reserves a delivery-note number per part, and matches the drawing library.
3. Check the review page and confirm. Fix anything that was misread before confirming.
4. Scanned PDFs or photos: if `OPENAI_API_KEY` is set, image recognition is attempted; otherwise fill the form by hand (the original is shown beside the form).
5. After production, on each work-order line choose **生产完成·出货**, enter the **actual quantity**, carton counts, and notes, then print that part's delivery note and shipping marks. Different part numbers are never combined on one delivery note.
6. **发货清单** summarizes by date and customer (print or Excel/CSV). **开票** lists uninvoiced amounts and marks invoices.

The default delivery-note template is “A 图纸标题栏”. Change it under **设置**, or switch it on the print page. Print at A4, 100% scale, default or no margins. Shipping marks are 1:1, one label per carton, 8 labels per A4 page (2×4, 80×60 mm). Different part numbers are not mixed on the same sheet.

### Windows install (once)

1. Install **Python 3.12** from https://www.python.org/downloads/. Tick “Install launcher for all users”. Adding `python.exe` to PATH is not required. The installer looks first for:

   `%LOCALAPPDATA%\Programs\Python\Python312\python.exe`

   Do not rely on a bare `python` command (it may be the Windows Store stub).

2. Unzip this folder to a stable path, for example `C:\lixin-factory-system`. Do not put it in a temp directory that gets cleaned.

3. Double-click **`安装.bat`** (or `install.bat`). It will locate Python 3.12, create a virtual environment, install dependencies from the Tsinghua PyPI mirror, create a desktop shortcut named「利鑫订单系统」, add a logon startup item (starts the service in the background, no browser, no console window), and open the app.

After that you should not need the console `start.bat` for daily use.

### Daily use (Windows)

- **Desktop shortcut「利鑫订单系统」**: starts the service in the background if it is not running, then opens the browser. If it is already running, only the browser opens.
- **Bookmark** http://localhost:5000. After a reboot the service starts in the background; open the bookmark directly.
- **Stop**: double-click `停止系统.bat` (or `stop.bat`).
- **Fallback**: `start.bat` shows a console window; closing that window stops the service.

### Login and users

- First login: username `admin`, initial password `admin123`. **The first login forces a password change** (at least 6 characters; a 6-digit numeric password is allowed; it cannot be `admin123` or the username).
- Change your password later from the username menu in the top right.
- Admins add staff accounts, reset passwords, disable or delete accounts, and clear login lockouts on the **用户** page.
- Forgotten admin password / lockout: on the machine that runs the system, double-click **`reset_admin.bat`** and type YES. The admin password is reset to `admin123` (must be changed at the next login) and all lockouts are cleared.
- `FACTORY_PASSWORD` is used only when the admin account is **first created**. After that the stored (hashed) password wins.

#### Edit-password gate

- On by default. Creating, editing, or deleting **orders or customers**, and downloading a full backup, prompts for an **edit password**. Uploading or managing drawings does not.
- After an admin first resets the login password, **that password is also used as the edit password** (before that, the initial value is `123456`). A separate 6-digit edit password and a re-prompt interval can be set under **设置**.
- The nav bar shows unlock status; click to lock again.

#### Roles

| Action | Admin | Staff |
|---|---|---|
| View orders, work orders, customers, products, drawings | Yes | Yes |
| Change production status | Yes | Yes |
| Complete production / ship, edit shipments, upload packing photos, print delivery notes / marks / shipping lists | Yes | Yes |
| See unit prices and amounts | Yes | No by default (can be granted per user) |
| Create / edit / delete orders, replace the original PO | Yes | No |
| Delete shipments or photos, invoice / edit / undo invoices | Yes | No |
| Create / edit / delete customers, products, drawings | Yes | No |
| User management, audit log, settings, backups | Yes | No |

### Environment variables (all optional)

See `.env.example`. The process reads environment variables; it does not auto-load a `.env` file.

- `PORT`: default `5000`.
- `HOST`: force the bind address (usually leave unset). Unset: listen on **127.0.0.1 only**. `ALLOW_LAN=1`, or “allow LAN access” under **设置 → 网络**, binds `0.0.0.0`.
- `ALLOW_LAN`: `1` allows other devices on the same LAN (for example a shop-floor phone taking packing photos).
- `IP_ALLOWLIST`: comma-separated IPs or CIDRs, e.g. `192.168.1.20,192.168.1.0/24`. Also editable under **设置 → 网络**. `127.0.0.1` is always allowed.
- `FACTORY_HTTPS`: `1` adds the Secure flag to the login cookie (set this only when the app is reached over HTTPS).
- `IDLE_TIMEOUT_HOURS`: auto-logout after idle, default `8`.
- `MAX_UPLOAD_MB`: per-file upload limit, default `30`.
- `FACTORY_PASSWORD`: initial admin password on first create (see above).
- `FACTORY_NAME` / `FACTORY_SHORT` / `FACTORY_ADDR` / `FACTORY_PHONE`: company name and contact printed on delivery notes and shipping lists. Defaults in `app.py` are placeholders except the company name; fill in the real factory address and phone before production use.
- `OPENAI_API_KEY` / `OPENAI_MODEL` / `OPENAI_BASE_URL`: optional, only for scanned or image purchase orders.
- `TAX_RATE`: default `0.13`, used only to estimate tax when the PO does not state it.

### Backup and restore

All data lives under `data/` (`factory.db`, uploaded POs / drawings / photos, and the login key `secret.key`). The log is `data/app.log`. None of this is in the git repository.

- **Full backup** (recommended): an admin uses **设置 → 备份 → 下载完整备份** and stores the zip on a USB drive or another computer.
- **Automatic backups**: a database-only copy is written daily to `data/backups/auto-YYYYMMDD.zip` and kept for 30 days (drawings and photos are omitted so the disk is not filled). Use a full backup regularly for those files.
- **Restore**: run `停止系统.bat`, put `data/factory.db` (and `data/uploads/`) from the backup zip back into `data/`, then start from the desktop shortcut. The zip includes restore notes.
- Automatic backups sit on the same machine; copy a full backup elsewhere.
- Do not back up or delete `venv/`; recreate it with `安装.bat`.

### Demo data and reset

A fresh database has only the admin login. To load fictional sample orders:

```
venv\Scripts\python.exe seed_demo.py
```

To clear business data (orders, customers, products, drawings, shipments; users, audit log, and settings are kept):

```
venv\Scripts\python.exe clear_data.py
```

Or type the confirmation phrase on the **设置** page. Back up `data/` first.

Sample purchase-order PDFs are in `samples/` and can be used to try **上传识别**. They are synthetic.

Regenerate the sample PDFs (optional; the complex layout script needs `reportlab` in addition to the app dependencies):

```
python tools_make_sample_po.py samples
```

### Linux / macOS

```
chmod +x start.sh
./start.sh
```

Or:

```
python3 -m venv venv
./venv/bin/pip install -r requirements.txt
./venv/bin/python app.py
```

Then open http://localhost:5000. You can also run `python3 launcher.pyw --no-browser` in the background.

Regression tests (start a test instance first): `python3 tests/regression.py http://127.0.0.1:5000 .`

### Security notes

Defaults are the safe defaults:

1. **Localhost only** unless you turn on LAN access. Do not port-forward port 5000 to the public internet, and do not use a plain-HTTP tunnel such as 花生壳. If you need remote access, use HTTPS (Cloudflare Tunnel, or a reverse proxy with a certificate) or a VPN, and set `FACTORY_HTTPS=1` when serving over HTTPS.
2. Passwords are stored as PBKDF2-SHA256 (600,000 iterations). The first login forces replacement of `admin123`.
3. Five failed logins in 15 minutes lock that IP or username for 15 minutes.
4. Session cookie is HttpOnly + SameSite=Lax (Secure when HTTPS). The signing key is generated into `data/secret.key`. Idle timeout 8 hours; logout invalidates the session.
5. CSRF tokens on state-changing requests.
6. Upload allow-list (pdf, png, jpg, jpeg, dwg, dxf, step, stp, xlsx) with content checks, 30 MB cap, randomized stored names, login required to fetch files.
7. Security headers: frame deny, nosniff, CSP, referrer policy.
8. Parameterized SQL; auto-escaped templates.
9. Staff cannot delete data and cannot see prices by default; sensitive actions are audited.
10. Daily database backups; a full backup zip omits the login key.

Do not share the admin account. Disable departing staff on the **用户** page. Keep the host PC locked, updated, and backed up off-box.

---

## 中文

给深圳市利鑫金属制品有限公司用的工单系统：客户下采购单 → 上传识别生成工单 → 匹配图纸 → 生产完成后填实际数量，打印送货单和麦头 → 发货清单、开票。

界面为简体中文。技术：Python、Flask、Waitress、SQLite。主要在 Windows 上使用，也可在 Linux / macOS 上运行。本仓库在开发过程中使用了 AI 辅助。**仓库里的示例采购单和演示数据都是虚构的**（已脱敏/替换），只用来试用识别和走流程，不是真实客户资料。

浏览器地址固定为：**http://localhost:5000**（可收藏为书签，不必每次从启动脚本打开）。

### Windows 安装（只需一次）

1. 先安装 **Python 3.12**（建议从 https://www.python.org/downloads/ 安装）。安装时勾选 “Install launcher for all users”。不强制勾选 “Add python.exe to PATH”。本系统会优先使用：

   `%LOCALAPPDATA%\Programs\Python\Python312\python.exe`

   不要依赖命令行里的 `python`（有时会指向微软应用商店的空壳程序）。

2. 把本文件夹解压到一个固定目录，例如 `C:\lixin-factory-system`。不要放在会定期清理的临时目录。

3. 双击 **`安装.bat`**（或 `install.bat`）。它会：
   - 自动找到 Python 3.12，创建虚拟环境并用清华镜像安装依赖；
   - 在桌面创建图标「利鑫订单系统」；
   - 在「启动」文件夹加入开机项（开机后只在后台启动服务，不弹出浏览器、没有黑窗口）；
   - 然后自动打开系统。

安装完成后再也不需要双击带黑窗口的 `start.bat`。

### 日常使用

- **双击桌面图标「利鑫订单系统」**：若服务还没启动，会在后台启动（无黑窗口），然后打开浏览器。若服务已在运行，只打开浏览器，不会重复启动。
- **收藏书签**：在浏览器里把 http://localhost:5000 加到收藏。电脑开机后服务会自动在后台运行，之后直接点收藏即可，不必再开图标。
- **停止服务**：双击 `停止系统.bat`（或 `stop.bat`）。
- **备用启动**：若图标方式异常，仍可双击 `start.bat`。它会显示一个黑色命令窗口，关掉窗口服务也会停止。

登录后即可从首页、订单、客户、新建订单等页面随意切换。服务在后台稳定运行，不要关闭电脑后还指望页面能打开。

### 登录与用户

- 首次登录：用户名 `admin`，初始密码 `admin123`。**第一次登录会强制修改密码**（至少 6 位，支持 6 位数字密码；不能是 admin123，不能与用户名相同）。
- 之后在右上角点自己的用户名即可修改密码。
- 管理员在「用户」页新增员工帐号、重置密码、停用或删除帐号，也可解除登录锁定。
- 忘记管理员密码 / 被锁定：在运行系统的电脑上双击 **`reset_admin.bat`**，输入 YES。admin 密码会被重置为 `admin123`（登录后必须立即改），并解除所有锁定。
- `FACTORY_PASSWORD` 环境变量只在**第一次创建** admin 帐号时作为初始密码使用，之后以系统里保存的（加密）密码为准。

#### 编辑密码验证（防误改与防泄密）

- 默认开启编辑保护，新建/编辑/删除**订单信息、客户信息**及下载完整备份时会弹出**密码验证窗口**；上传或管理图纸不需要验证。
- 管理员首次重置登录密码后，**该密码会自动同步作为编辑验证密码**（未修改前初始为 `123456`）；也可在「设置」中单独设一个 6 位数字密码或调整免重输时长。
- 导航栏右上角显示当前解锁状态，点击「解锁状态」可随时手动重新锁定。

#### 角色权限

| 功能 | 管理员 | 员工 |
|---|---|---|
| 查看订单、工单、客户、产品资料、图纸 | ✔ | ✔ |
| 修改生产状态（待生产/生产中/已完成） | ✔ | ✔ |
| 生产完成·出货、修改出货、上传包装照片、打印送货单/麦头/发货清单 | ✔ | ✔ |
| 看单价、金额 | ✔ | 默认不能（可在「用户」里单独开启“可看价格”） |
| 新建/编辑/删除订单、替换采购单原件 | ✔ | ✘ |
| 删除出货、删除照片、开票/修改发票/撤销开票 | ✔ | ✘ |
| 客户、产品资料、图纸库的新增/修改/删除 | ✔ | ✘ |
| 用户管理、操作日志、设置、备份 | ✔ | ✘ |

### 主要功能

- **订单**：上传文字层 PDF 采购单自动识别（抬头 + 明细）；核对页、编辑页可修改**全部**抬头字段和每一行（零件号、描述、数量、单位、单价、交期、行备注、生产状态），可增删行（已有出货记录的行不能删）；可替换采购单原件（可选重新识别）；删除订单需输入采购单号确认。
- **订单列表**：按客户、状态、采购日期范围、逾期、7 天内到期筛选；按交期排序；每行显示 订购/已出/剩余。逾期交期红色、7 天内到期黄色。可导出 Excel（订单 + 明细两张表，员工导出不含价格）。
- **生产状态**：每行 待生产 / 生产中 / 已完成；全部出完会自动标为已完成。
- **产品资料**：零件号、名称、规格、材质、厚度、工艺、默认单价、图纸状态。上传或修改采购单时自动新增/更新（材质、厚度、工艺从描述自动识别），也可手工修改。
- **客户**：新增、修改、删除（有订单的客户不能删），客户页可看该客户全部订单。
- **出货**：修改、删除（删除需管理员），工单页显示出货历史。送货单号每天连续递增，删除的号码不会再被重用。送货单是**一个零件号一张**。
- **开票**：勾选出货标记开票，可修改发票号/日期、撤销开票。
- **首页看板**：逾期未交、7 天内到期、今日出货、缺图纸（按订单分组，只列未出齐的明细）。
- **操作日志**：登录、登录失败、新建/修改/删除订单（含修改前后差异）、出货、开票、用户和设置变更等都有记录（管理员在「操作日志」查看）。

### 推荐流程

1. 在「客户」中维护客户名称、联系人、电话、收货地址（也可在识别采购单时自动新增名称）。
2. 「＋新建订单」上传客户发来的**文字层 PDF 采购单**。系统用文字层自动识别采购单号、零件号、数量、价格等，并生成工单（状态：待生产），为每个型号预留送货单号、匹配图纸库。
3. 在核对页检查识别结果，一键「确认无误，进入工单」。识别不准时可直接改。
4. 若 PDF 是扫描件或图片：当设置了 `OPENAI_API_KEY` 时，会尝试图像识别；否则请手工补全（原件显示在表单旁）。
5. 生产完成后，在工单每一行点「生产完成·出货」，只填**实际数量**、箱数/每箱数量、备注，确认后即可打印该型号的送货单和麦头。送货单是**一个零件号一张**，不会把不同型号写在同一张单上。
6. 「发货清单」可按日期、客户汇总，打印或导出 Excel / CSV。「开票」列出未开票金额并可标记已开票。

送货单默认模板为「A 图纸标题栏」，可在「设置」中改成原版、B 折弯板件或 C 角尺精密；打印页也可临时切换。打印时请选 A4、缩放 100%、页边距默认或无。麦头按 CAD 1:1，每箱一张，一页 8 张（2×4，80×60mm），同一张 A4 不混不同型号。

包装照片支持手机拍照上传，系统会自动压缩（长边约 1600 像素）。

### 环境变量（都可不设，用默认值）

说明见上文英文部分和 `.env.example`。程序读取的是进程环境变量，不会自动加载 `.env` 文件。

公司名称、简称、地址、电话可用 `FACTORY_NAME` / `FACTORY_SHORT` / `FACTORY_ADDR` / `FACTORY_PHONE` 覆盖（也会印在送货单和发货清单上）。仓库里的默认地址和电话是占位符，正式使用前请改成工厂自己的信息。

### 备份与恢复

全部数据在 `data/` 目录（数据库 `factory.db`、上传的采购单/图纸/照片、登录密钥 `secret.key`）。运行日志在 `data/app.log`。这些都不会进入 git 仓库。

- **一键备份**（推荐）：管理员在「设置 → 备份」点「下载完整备份」，得到一个 zip（数据库 + 全部上传文件），请存到 U 盘或另一台电脑。
- **自动备份**：系统每天自动把数据库复制一份到 `data/backups/auto-年月日.zip`，保留最近 30 天。自动备份**只含数据库**（不含图纸和照片，避免占满硬盘），图纸照片请定期用一键备份。
- **恢复**：先运行 `停止系统.bat`，把备份 zip 里的 `data/factory.db`（和 `data/uploads/`）放回本目录的 `data/`，再双击桌面图标启动。zip 里附有恢复说明。
- 自动备份放在同一台电脑上，硬盘坏了会一起丢失，**一定要定期把一键备份拷到别处**。

不要备份或删除 `venv/`，那只是程序运行环境，可用 `安装.bat` 重新生成。

### 从旧版本升级（保留数据）

1. 双击 `停止系统.bat` 停止旧系统。
2. **先把旧目录里的 `data/` 文件夹复制一份**到别处备份。
3. 把新压缩包解压，用新文件覆盖旧目录（或解压到新目录后把旧的 `data/` 整个复制进去）。**不要删除 `data/`**。
4. 双击 `安装.bat`（会更新依赖，桌面图标不变）。
5. 打开系统，用 admin 登录：若还是 admin123，会要求立即设置新密码。数据库会自动升级（增加新字段、产品资料、用户表等），原有订单、客户、出货记录全部保留；已出齐的明细自动标为“已完成”。
6. 注意：新版本默认**只允许本机访问**。如果以前用手机或其它电脑打开，需要管理员到「设置 → 网络」打开“允许局域网访问”，再重启系统（停止系统.bat → 双击桌面图标）。

### 演示数据与清空

出厂数据库是空的，只有管理员登录。如需示例：

```
venv\Scripts\python.exe seed_demo.py
```

清空全部业务数据（订单、客户、产品资料、图纸、出货；保留用户帐号、操作日志和设置）：

```
venv\Scripts\python.exe clear_data.py
```

也可在系统「设置」页输入确认语后一键清除。清空前请先备份 `data/`。

样品采购单 PDF 在 `samples/` 目录，可用于试用「上传识别」。这些都是虚构数据。

### Linux / macOS

```
chmod +x start.sh
./start.sh
```

或在本目录执行：

```
python3 -m venv venv
./venv/bin/pip install -r requirements.txt
./venv/bin/python app.py
```

然后打开 http://localhost:5000 。也可用 `python3 launcher.pyw --no-browser` 在后台启动。

回归测试（需先启动一个测试实例）：`python3 tests/regression.py http://127.0.0.1:5000 .`

### 安全说明（防止别人盗取信息）

本系统已经做了以下防护，默认设置即为安全设置：

1. **默认只能本机访问**：服务只监听 127.0.0.1，同一 WiFi 里的其他人、外网都连不上。需要车间手机或其它电脑使用时，才在「设置 → 网络」打开局域网访问，并建议同时填写“IP 白名单”，只允许自己的电脑/手机 IP。
2. **密码加密保存**：密码用 PBKDF2-SHA256（60 万次）加盐哈希保存，数据库被拷走也看不到原密码。首次登录强制修改默认密码 admin123。
3. **防暴力破解**：同一 IP 或同一用户名 15 分钟内连续输错 5 次，锁定 15 分钟（锁定期间输对也不能登录）。登录失败记录在「操作日志」，管理员可在「用户」页提前解锁。
4. **会话安全**：登录 Cookie 设置 HttpOnly + SameSite=Lax（HTTPS 时加 Secure），密钥随机生成保存在 `data/secret.key`；8 小时不操作自动退出；退出登录后旧会话失效。
5. **防跨站伪造（CSRF）**：所有提交操作都带一次性校验码，别的网站无法冒充你提交删除、修改等操作。
6. **上传文件白名单**：只允许 pdf、png、jpg、jpeg、dwg、dxf、step、stp、xlsx，并检查文件内容是否与扩展名相符；单个文件最大 30MB；保存时改成随机文件名；上传文件只有登录用户才能查看，不能通过路径穿越读取其它文件。
7. **浏览器安全头**：禁止被别的网站嵌入（防点击劫持）、禁止 MIME 嗅探、内容安全策略（CSP）、不泄露来源地址。
8. **防注入**：数据库全部使用参数化查询；页面自动转义，防止脚本注入。
9. **权限分级**：员工帐号不能删除数据，默认看不到价格；敏感操作都写入操作日志。
10. **备份**：每天自动备份数据库，另可一键下载完整备份（备份里不含登录密钥）。

**如果要在外面（不在工厂局域网）访问：**

- **绝对不要**在路由器上做端口映射/端口转发把 5000 端口直接暴露到公网，也不要用“花生壳”一类直接映射 HTTP。这样密码和数据会以明文在网上传输。
- 正确做法是只通过 **HTTPS** 访问，例如：
  - **Cloudflare Tunnel**（推荐，免费）：在这台电脑上安装 cloudflared，把一个域名隧道指向 `http://127.0.0.1:5000`，并在 Cloudflare Zero Trust 里加一层 Access 登录（只允许你自己的邮箱）。系统本身保持只监听 127.0.0.1。
  - 或者公司已有的 **反向代理**（Nginx / Caddy 等）配置 HTTPS 证书后转发到本机。
  - 走 HTTPS 时请设置环境变量 `FACTORY_HTTPS=1`。
- 也可以用 VPN（如路由器自带的 VPN、Tailscale 等）先连回工厂网络，再访问。

**日常注意：**

- 每个人用自己的帐号，不要共用 admin；离职员工及时在「用户」页停用。
- 密码不要写在纸上贴在电脑旁；定期查看「操作日志」里有没有异常登录失败。
- 电脑本身要设开机密码、开启 Windows 更新和杀毒软件——系统再安全，电脑被别人直接操作也挡不住。
- 定期把「一键备份」拷到 U 盘或另一台电脑。
