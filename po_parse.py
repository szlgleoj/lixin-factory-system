# -*- coding: utf-8 -*-
"""Text-layer purchase-order parser (pdfplumber). No API required.

Rules (2026-12):
- Only rows INSIDE the item table become order lines. The table starts at the
  column-header row (项号/項號/序号 + 零件号 + 数量 ...) and ends at the totals
  block (小计 / 税 / 总价 / 审批人 / a bare amount line / page footer).
- An item row must start with a 3-digit 项号 (001, 002 ...) immediately followed
  by a part number. Typical part: D10.DEM10001.00  ([A-Z]\\d{2}\\.[A-Z]{3}\\d{5}\\.\\d{2}).
- Wrapped description lines are appended only while still inside the table,
  and never if they look like header text (电话/地址/ROOM/BUILDING ...).
- Multi-page: every page is scanned for its own table header; repeated headers
  and page footers are skipped.
"""
from __future__ import annotations

import re
from datetime import datetime

# --- part numbers --------------------------------------------------------
PART_STRICT = re.compile(r"[A-Z]\d{2}\.[A-Z]{3}\d{5}\.\d{2}")
# looser fallback, only accepted when anchored right after a 3-digit 项号 inside the table
PART_LOOSE = re.compile(r"[A-Z][A-Z0-9]{1,5}[.\-][A-Z0-9]{3,10}(?:[.\-][A-Z0-9]{1,4})?")
BAD_PART = re.compile(r"^(NO|RM|ROOM|TEL|FAX|P|PO|BLDG)[.\-]", re.I)

ROW_START = re.compile(r"^\s*(\d{3})\s*(" + PART_STRICT.pattern + r")(?![\dA-Z])")
ROW_START_LOOSE = re.compile(r"^\s*(\d{3})\s+(" + PART_LOOSE.pattern + r")(?![\dA-Z])")

DATE_RE = re.compile(r"(20\d{2})[-/.年](\d{1,2})[-/.月](\d{1,2})日?")
NUM = r"-?\d{1,3}(?:,\d{3})+(?:\.\d+)?|-?\d+(?:\.\d+)?"
UNITS = r"PCS|PC|EA|SET|SETS|KG|M|套|件|个|只|片|箱|米|台|对|根|块"
# date  qty [unit]  price  [discount[%]]  net  subtotal
TAIL_RE = re.compile(
    r"(20\d{2}[-/.]\d{1,2}[-/.]\d{1,2})\s+(" + NUM + r")\s*(" + UNITS + r")?\s+(" + NUM + r")\s+"
    r"(?:(" + NUM + r")\s*%?\s+)?(" + NUM + r")\s+(" + NUM + r")(?=\s|$)",
    re.I,
)
TABLE_HEAD = re.compile(r"(项号|項號|项號|序号|序號).{0,6}(零件号|零件號|料号|品号)|(零件号|零件號|料号).*(数量|數量)")
TABLE_END = re.compile(
    r"^\s*(订单小计|訂單小計|本页小计|小\s*计|小\s*計|合\s*计|合\s*計|税\s*[:：]|稅\s*[:：]|总\s*价|總\s*價|总\s*计|"
    r"价税合计|價稅合計|审批人|審批人|备注|備註|说明|說明|注意|第\s*\d+\s*页|页码|頁碼|\d\s*[.、]\s*\S)"
)
AMOUNT_ONLY = re.compile(r"^\s*[¥￥]?\s*(" + NUM + r")\s*$")
HEADERISH = re.compile(
    r"(电话|電話|传真|傳真|地址|TEL|FAX|ROOM|BUILDING|ROAD|STREET|TOWN|DISTRICT|PROVINCE|采购单号|采購單號|采购单[:：]|采購單[:：]|"
    r"供应商|供應商|收货方|收貨方|审批|打印日期|页码|有限公司|采购员|申请人|联系人|付款)",
    re.I,
)

PO_NO_PATTERNS = [
    r"(?:采购单(?:号|编号)?|采購單(?:號|編號)?|订单(?:号|编号)?|訂單(?:號|編號)?|PO\s*(?:No\.?|Number|#)?|P\.?O\.?\s*(?:No\.?|Number)?|Purchase\s*Order\s*(?:No\.?|Number|#)?)[ \t]*[:：#]\s*([A-Z]{0,4}-?\d{5,12})",
    r"(?:采购单号|采購單號|采购单[编編]号|采購單編號|订单号|訂單號|PO\s*(?:No\.?|Number|#)|P\.?O\.?\s*No\.?)[ \t]*[:：#]?[ \t]*([A-Z]{0,4}-?\d{5,12})",
    r"(?:采购单|采購單|订单|訂單)[ \t]+([A-Z]{1,4}\d{5,12})(?![\dA-Z])",
]

HEADER_PATTERNS = {
    "po_no": PO_NO_PATTERNS[0],
    "version": r"(?:版本号|版本號)[ \t]*[:：]?[ \t]*([0-9A-Z]{1,4})\b",
    "po_date": r"(?:采购单日期|采购日期|订单日期|訂單日期|PO\s*Date)[ \t]*[:：]?[ \t]*(20\d{2}[-/.年]\d{1,2}[-/.月]\d{1,2}日?)",
    "print_date": r"(?:打印日期|列印日期|Print\s*Date)[ \t]*[:：]?[ \t]*(20\d{2}[-/.年]\d{1,2}[-/.月]\d{1,2}日?)",
    "supplier_code": r"(?:供应商编号|供應商編號|供应商代码|供应商代號|供应商|供應商|Vendor\s*(?:Code|No)|Supplier\s*Code)[ \t]*[:：]?[ \t]*([A-Z]{1,4}\d{1,6})\b",
    "ship_to": r"(?:收货方|收貨方|Ship\s*To)[ \t]*[:：]?[ \t]*([A-Z]{1,4}\d{1,6})\b",
    "currency": r"(?:币种|幣別|币別|Currency)[ \t]*[:：]?[ \t]*([A-Z]{3}|人民币|人民幣)",
    "approver": r"(?:审批人|審批人|核准人|Approved\s*By)[ \t]*[:：]?[ \t]*([A-Za-z]{2,12}|[\u4e00-\u9fff]{2,4})",
}
CUSTOMER_LABEL = r"(?:买方|買方|客户名称|客戶名稱|购货单位|購貨單位|Customer|Bill\s*To|Buyer)[ \t]*[:：][ \t]*([A-Za-z0-9 &().\-\u4e00-\u9fff]{3,80})"
CN_COMPANY = re.compile(r"([\u4e00-\u9fff（）()]{2,40}?(?:有限责任公司|股份有限公司|有限公司|公司|工厂|厂))")
EN_COMPANY = re.compile(r"([A-Z][A-Z0-9 &.,\-]{2,60}?(?:CO\.,?\s*LTD\.?|LIMITED|LTD\.?|INC\.?|ELECTRONICS?|TECHNOLOGY|INDUSTRIAL))", re.I)
TOTALS = {
    "subtotal": r"(?:订单小计|訂單小計|未税合计|未稅合計|货品金额|貨品金額|Subtotal|小[ \t]*计|小[ \t]*計)[ \t]*[:：]?[ \t]*[¥￥]?[ \t]*(" + NUM + r")[ \t]*$",
    "tax": r"(?:税[ \t]*额|增值税|增值稅|Tax(?:[ \t]*Amount)?|(?<![价價])税|(?<![价價])稅)[ \t]*[:：][ \t]*[¥￥]?[ \t]*(" + NUM + r")",
    "total": r"(?:价税合计|價稅合計|总[ \t]*价|總[ \t]*價|总计金额|總計金額|总[ \t]*计|Grand[ \t]*Total|Total[ \t]*Amount)[ \t]*(?:[(（][A-Z]{3}[)）])?[ \t]*(?:/[^:：\n]*)?[:：]?[ \t]*[¥￥]?[ \t]*(" + NUM + r")",
}
ADDR_EN = re.compile(r"\b(ROOM|RM\.?|BUILDING|BLDG|FLOOR|NO\.\s*\d+|ROAD|RD\.|STREET|ST\.|AVENUE|DISTRICT|TOWN|INDUSTRIAL\s+PARK)\b", re.I)
ADDR_END_WORDS = r"(GUANGDONG|GUANG\s*DONG|DONGGUAN|SHENZHEN|GUANGZHOU|FOSHAN|HUIZHOU|ZHONGSHAN|JIANGSU|ZHEJIANG|SHANGHAI|CHINA|P\.?R\.?C\.?|HONG\s*KONG|PROVINCE)"


def _norm_date(s):
    if not s:
        return None
    m = DATE_RE.search(str(s).strip())
    if not m:
        return None
    try:
        return datetime(int(m.group(1)), int(m.group(2)), int(m.group(3))).strftime("%Y-%m-%d")
    except ValueError:
        return None


def _num(s, default=None):
    if s is None or s == "":
        return default
    try:
        return float(str(s).replace(",", "").replace("¥", "").replace("￥", "").replace("%", "").strip())
    except Exception:
        return default


def _clean(s):
    return re.sub(r"[ \t]+", " ", (s or "").replace("\u3000", " ")).strip()


def _first(pat, text):
    m = re.search(pat, text, re.I | re.M)
    return m.group(1).strip() if m else None


def _last(pat, text):
    ms = list(re.finditer(pat, text, re.I | re.M))
    return ms[-1].group(1).strip() if ms else None


# --- header ---------------------------------------------------------------
def _customer(lines):
    text = "\n".join(lines)
    v = _first(CUSTOMER_LABEL, text)
    if v:
        v = re.split(r"[\n\r]|采购|供應|供应商|电话|地址|打印|日期", v)[0].strip(" :：")
        if len(v) >= 3:
            return v
    for ln in lines[:12]:
        for m in CN_COMPANY.finditer(ln):
            name = m.group(1)
            if "利鑫" in name:
                continue
            return name
    for ln in lines[:12]:
        m = EN_COMPANY.search(ln)
        if m and "LIXIN" not in m.group(1).upper() and "PURCHASE" not in m.group(1).upper():
            return _clean(m.group(1))
    return None


def _address(lines):
    """First English street address in the header (before the item table)."""
    for idx, ln in enumerate(lines[:20]):
        t = _clean(ln)
        if not ADDR_EN.search(t) or not re.search(r"\d", t):
            continue
        # cut anything after the last region word (e.g. a logo printed on the same line)
        ends = list(re.finditer(ADDR_END_WORDS, t, re.I))
        if ends:
            t = t[:ends[-1].end()]
        t = re.sub(r"\s*,\s*", ", ", t).strip(" ,")
        post = re.search(r"(?<!\d)(\d{6})(?!\d)", t)
        if not post:
            for nxt in lines[idx + 1: idx + 3]:
                pm = re.search(r"(?<![\d\-])(\d{6})(?![\d\-])", nxt)
                if pm:
                    t = f"{t} {pm.group(1)}"
                    break
        return t
    return None


def _phone(label, text):
    for m in re.finditer(label + r"[ \t]*[:：][ \t]*(\+?\d[\d\- ]{5,}\d)", text):
        return m.group(1).strip()
    return None


def po_from_filename(filename):
    """Extract a PO number from an uploaded filename like 'P900003.pdf' or 'PO-P900003.pdf'."""
    if not filename:
        return None
    import os
    stem = os.path.splitext(os.path.basename(str(filename).replace("\\", "/")))[0].strip()
    if not stem:
        return None
    m = re.search(r"(?<![A-Z0-9])(P\d{5,12})(?![A-Z0-9])", stem, re.I)
    if m:
        return m.group(1).upper()
    m = re.search(r"(?<![A-Z0-9])(PO[-_]?\d{5,12})(?![A-Z0-9])", stem, re.I)
    if m:
        return m.group(1).upper().replace("_", "-")
    if re.fullmatch(r"[A-Z]{0,4}\d{5,12}", stem, re.I):
        return stem.upper()
    return None


def _extract_po_no(head, full_text):
    for src in (head, full_text):
        for pat in PO_NO_PATTERNS:
            v = _first(pat, src)
            if v:
                return v.upper()
    # Standalone header PO code (e.g. 'P900003' under barcode in top-right header)
    m = re.search(r"(?<![A-Z0-9.\-])(P\d{6,10})(?![A-Z0-9.\-])", head, re.I)
    if m:
        return m.group(1).upper()
    return None


def extract_headers(text):
    lines = [_clean(l) for l in text.splitlines() if _clean(l)]
    head_lines = []
    for ln in lines:
        if TABLE_HEAD.search(ln):
            break
        head_lines.append(ln)
    head = "\n".join(head_lines) or text
    out = {}
    for k, pat in HEADER_PATTERNS.items():
        if k == "po_no":
            continue
        src = text if k == "approver" else head
        v = _first(pat, src)
        if k in ("po_date", "print_date"):
            v = _norm_date(v)
        elif k == "currency" and v in ("人民币", "人民幣"):
            v = "CNY"
        if v:
            out[k] = v
    po_no = _extract_po_no(head, text)
    if po_no:
        out["po_no"] = po_no
    if "currency" not in out:
        m = re.search(r"[(（](CNY|RMB|USD|HKD|EUR)[)）]", text)
        if m:
            out["currency"] = "CNY" if m.group(1) == "RMB" else m.group(1)
    m = re.search(r"(?:审批人|審批人)[^\n]*?(?:时间|時間|日期)[ \t]*[:：]?[ \t]*(20\d{2}-\d{2}-\d{2}(?:[ \t]+\d{1,2}:\d{2}(?::\d{2})?)?)", text)
    if m:
        out["approved_at"] = m.group(1)
    cust = _customer(head_lines or lines)
    if cust:
        out["customer"] = cust
    addr = _address(head_lines or lines)
    if addr:
        out["address"] = addr
    tel = _phone(r"(?:电话|電話|TEL)", head)
    fax = _phone(r"(?:传真|傳真|FAX)", head)
    if tel:
        out["tel"] = tel
    if fax:
        out["fax"] = fax
    for k, pat in TOTALS.items():
        v = _last(pat, text)
        if v is not None:
            out[k] = _num(v)
    return out


# --- items ---------------------------------------------------------------
def _blank_item():
    return dict(seq="", part_no="", type="", rev="", description="", delivery_date="",
                qty=None, unit="PCS", price=None, discount=0, net_price=None, subtotal=None)


def _parse_item(seq, part, rest_lines):
    """rest_lines[0] is the remainder of the row after the part number; the rest are wrapped lines."""
    item = _blank_item()
    item["seq"], item["part_no"] = seq, part
    joined = " ".join(_clean(x) for x in rest_lines if _clean(x))
    m = TAIL_RE.search(joined)
    if m:
        pre, post = joined[:m.start()], joined[m.end():]
        item["delivery_date"] = _norm_date(m.group(1)) or ""
        item["qty"] = _num(m.group(2))
        if m.group(3):
            u = m.group(3)
            item["unit"] = u.upper() if u.isascii() else u
        item["price"] = _num(m.group(4))
        item["discount"] = _num(m.group(5), 0) or 0
        item["net_price"] = _num(m.group(6))
        item["subtotal"] = _num(m.group(7))
    else:
        pre, post = joined, ""
        dm = DATE_RE.search(pre)
        if dm:
            item["delivery_date"] = _norm_date(dm.group(0)) or ""
            nums = re.findall(NUM, pre[dm.end():])
            if nums:
                item["qty"] = _num(nums[0])
            if len(nums) > 1:
                item["price"] = _num(nums[1])
            if len(nums) > 2:
                item["subtotal"] = _num(nums[-1])
            um = re.search(r"\b(" + UNITS + r")\b", pre[dm.end():], re.I)
            if um:
                item["unit"] = um.group(1).upper() if um.group(1).isascii() else um.group(1)
            pre = pre[:dm.start()]
    tokens = _clean(pre).split()
    if tokens:
        item["type"] = tokens.pop(0)
    if tokens and re.fullmatch(r"[A-Z0-9]{1,2}", tokens[0]) and len(tokens) > 1:
        item["rev"] = tokens.pop(0)
    desc = " ".join(tokens)
    if post.strip():
        desc = (desc + " " + _clean(post)).strip()
    item["description"] = desc
    if item["net_price"] is None and item["price"] is not None:
        item["net_price"] = round(item["price"] * (1 - (item["discount"] or 0) / 100.0), 4)
    if item["subtotal"] is None and item["qty"] is not None and item["net_price"] is not None:
        item["subtotal"] = round(item["qty"] * item["net_price"], 2)
    return item


def _row_start(line, loose):
    m = ROW_START.match(line)
    if m:
        return m
    if loose:
        m = ROW_START_LOOSE.match(line)
        if m and not BAD_PART.match(m.group(2)) and re.search(r"\d", m.group(2)) and not DATE_RE.search(m.group(2)):
            return m
    return None


def items_from_pages(pages_text):
    """Strict table-region scan. Returns list of item dicts."""
    items, seen = [], set()
    any_header = any(TABLE_HEAD.search(_clean(l)) for t in pages_text for l in t.splitlines())
    for text in pages_text:
        lines = [_clean(l) for l in text.splitlines()]
        in_table = not any_header  # no recognisable header at all: accept anchored rows anywhere (strict part only)
        cur = None  # (seq, part, [lines])
        wraps = 0

        def flush():
            nonlocal cur
            if cur:
                key = (cur[0], cur[1])
                if key not in seen:
                    seen.add(key)
                    items.append(_parse_item(cur[0], cur[1], cur[2]))
            cur = None

        for ln in lines:
            if not ln:
                continue
            if TABLE_HEAD.search(ln):
                flush()
                in_table = True
                continue
            if not in_table:
                continue
            m = _row_start(ln, loose=any_header)
            if m:
                flush()
                cur = (m.group(1), m.group(2), [ln[m.end():]])
                wraps = 0
                continue
            if TABLE_END.search(ln) or AMOUNT_ONLY.match(ln):
                flush()
                if any_header:
                    in_table = False
                continue
            if cur is None:
                continue
            # wrapped description line: only short, table-looking text; never header text
            if HEADERISH.search(ln) or wraps >= 3 or len(ln) > 80:
                flush()
                if any_header:
                    in_table = False
                continue
            cur[2].append(ln)
            wraps += 1
        flush()
    return items


def parse_text_pdf(path, orig_filename=None):
    """Return (data_dict or None, message). data always uses the extract_po schema."""
    try:
        import pdfplumber
    except ImportError:
        return None, "未安装 pdfplumber，无法解析文字层 PDF。"
    texts = []
    try:
        with pdfplumber.open(path) as pdf:
            if not pdf.pages:
                return None, "PDF 没有页面。"
            for page in pdf.pages:
                texts.append(page.extract_text() or "")
    except Exception as e:
        return None, f"打开 PDF 失败（{e}）。"
    data, msg = parse_text(texts)
    if data and not data.get("po_no") and orig_filename:
        fn_po = po_from_filename(orig_filename)
        if fn_po:
            data["po_no"] = fn_po
            if data.get("items"):
                msg = f"已从 PDF 文字层识别（{len(data['items'])} 条明细，采购单号按文件名识别为 {fn_po}），请核对后确认。"
    return data, msg


def parse_text(texts):
    if isinstance(texts, str):
        texts = [texts]
    text = "\n".join(texts)
    if len(re.sub(r"\s+", "", text)) < 20:
        return None, "PDF 没有可用的文字层（可能是扫描件）。"
    headers = extract_headers(text)
    items = items_from_pages(texts)
    lines_sum = round(sum(i["subtotal"] or 0 for i in items), 2)
    if headers.get("subtotal") is None:
        if headers.get("total") is not None and headers.get("tax") is not None:
            headers["subtotal"] = round(headers["total"] - headers["tax"], 2)
        elif items:
            headers["subtotal"] = lines_sum
    data = {
        "customer": headers.get("customer"),
        "address": headers.get("address"),
        "tel": headers.get("tel"),
        "fax": headers.get("fax"),
        "po_no": headers.get("po_no"),
        "version": headers.get("version"),
        "po_date": headers.get("po_date") or (headers.get("approved_at") or "")[:10] or None,
        "print_date": headers.get("print_date"),
        "supplier_code": headers.get("supplier_code"),
        "ship_to": headers.get("ship_to"),
        "currency": headers.get("currency") or "CNY",
        "approver": headers.get("approver"),
        "approved_at": headers.get("approved_at"),
        "subtotal": headers.get("subtotal"),
        "tax": headers.get("tax"),
        "total": headers.get("total"),
        "items": items,
    }
    n = len(items)
    warn = ""
    if items and data["subtotal"] is not None and abs(lines_sum - data["subtotal"]) > 0.05:
        warn = f" 注意：明细小计合计 {lines_sum:,.2f} 与订单小计 {data['subtotal']:,.2f} 不一致，请核对。"
    if data.get("po_no") and items:
        return data, f"已从 PDF 文字层识别（{n} 条明细，采购单号 {data['po_no']}），请核对后确认。" + warn
    if items or data.get("po_no"):
        return data, "文字层识别不完整，请核对并补全后保存。" + warn
    return None, "未能从 PDF 文字层识别出采购单号或明细，请手工填写。"


if __name__ == "__main__":
    import sys, json
    d, m = parse_text_pdf(sys.argv[1])
    sys.stdout.reconfigure(errors="replace")
    print(m)
    print(json.dumps(d, ensure_ascii=False, indent=2))
