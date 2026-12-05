# -*- coding: utf-8 -*-
"""Generate sample text-layer 采购单 PDFs for testing."""
import os, sys
import fitz

FONT = "china-ss"
W, H = 595, 842  # A4 points


def _page(doc):
    return doc.new_page(width=W, height=H)


def _text(page, x, y, s, size=10, color=(0, 0, 0), bold=False):
    page.insert_text((x, y), s, fontname=FONT, fontsize=size, color=color)


def _line(page, x1, y1, x2, y2, w=0.6):
    page.draw_line((x1, y1), (x2, y2), width=w)


def header(page, po):
    _text(page, 50, 40, po["customer"], size=16)
    _text(page, 50, 58, "PURCHASE ORDER / 采 购 单", size=13)
    _line(page, 50, 66, 545, 66, 1.2)
    y = 86
    rows = [
        [("采购单号", po["po_no"]), ("版本号", po["version"])],
        [("采购单日期", po["po_date"]), ("打印日期", po["print_date"])],
        [("供应商编号", po["supplier_code"]), ("币种", po["currency"])],
        [("审批人", po["approver"]), ("供应商", po.get("supplier", "深圳市利鑫金属制品有限公司"))],
    ]
    for pair in rows:
        x = 50
        for lab, val in pair:
            _text(page, x, y, f"{lab}：{val}", size=10)
            x += 250
        y += 16
    _text(page, 50, y + 2, f"买方 / 客户名称：{po['customer']}", size=10)
    return y + 20


# column x positions (left of each col)
COLS = [
    (50, "项号"),
    (78, "零件号"),
    (178, "类型"),
    (230, "版本"),
    (258, "描述"),
    (430, "发货日期"),
    (490, "数量"),
    (520, "单位"),
]
# second header line for prices at same y? We'll put price cols on a tight row
# To keep text extractable as a table-like line, write ALL columns on one line
# using enough spacing. Description may wrap to the next line(s) without a new part no.

PRICE_LINE_NOTE = True


def table_header(page, y):
    _line(page, 50, y - 10, 545, y - 10, 0.8)
    _text(page, 50, y, "项号  零件号            类型      版本  描述                        发货日期    数量 单位    价格    折扣率    净价     小计", size=8)
    _line(page, 50, y + 6, 545, y + 6, 0.5)
    return y + 20


def write_item(page, y, it, wrap_desc=False):
    """Write one item. If wrap_desc, put 孔距… on the next line (multi-line description)."""
    desc = it["description"]
    if wrap_desc and "孔距" in desc:
        a, b = desc.split("孔距", 1)
        line1 = f"{it['seq']:<4} {it['part_no']:<16} {it['type']:<8} {it['rev']:<3} {a.strip()}"
        _text(page, 50, y, line1, size=8)
        y += 12
        line2 = f"{'':>4} {'':<16} {'':<8} {'':<3} 孔距{b}  {it['delivery_date']}  {it['qty']} {it['unit']}  {it['price']}  {it['discount']}  {it['net_price']}  {it['subtotal']}"
        _text(page, 50, y, line2, size=8)
        return y + 16
    line = (f"{it['seq']:<4} {it['part_no']:<16} {it['type']:<8} {it['rev']:<3} "
            f"{desc}  {it['delivery_date']}  {it['qty']} {it['unit']}  "
            f"{it['price']}  {it['discount']}  {it['net_price']}  {it['subtotal']}")
    _text(page, 50, y, line, size=8)
    return y + 16


def totals(page, y, po):
    _line(page, 50, y, 545, y, 0.8)
    y += 16
    _text(page, 360, y, f"订单小计：{po['subtotal']}", size=10); y += 15
    _text(page, 360, y, f"税：{po['tax']}", size=10); y += 15
    _text(page, 360, y, f"价税合计 / 总价：{po['total']}", size=10)
    return y + 20


def make_p900001(path):
    po = dict(
        customer="SAMPLE ELECTRONICS", po_no="P900001", version="00",
        po_date="2026-11-18", print_date="2026-11-19", supplier_code="SU001",
        currency="CNY", approver="ZHANG",
        subtotal="150.00", tax="19.50", total="169.50",
    )
    it = dict(seq="001", part_no="D20.DEM20001.00", type="耳夹,铁夹", rev="A",
              description="支架 铝 EI50*30 四孔 孔距:18.0*80.0",
              delivery_date="2026-11-26", qty=15, unit="PCS",
              price="10.0000", discount=0, net_price="10.00", subtotal="150.00")
    doc = fitz.open()
    page = _page(doc)
    y = header(page, po)
    y = table_header(page, y + 10)
    y = write_item(page, y, it, wrap_desc=True)
    totals(page, y + 8, po)
    doc.save(path); doc.close()
    return path


def make_multiline_multipage(path):
    po = dict(
        customer="SAMPLE ELECTRONICS", po_no="P900002", version="00",
        po_date="2026-11-28", print_date="2026-11-28", supplier_code="SU001",
        currency="CNY", approver="ZHANG",
        subtotal="550.00", tax="71.50", total="621.50",
    )
    items = [
        dict(seq="001", part_no="D20.DEM20001.00", type="耳夹,铁夹", rev="A",
             description="支架 铝 EI50*30 四孔 孔距:18.0*80.0",
             delivery_date="2026-12-05", qty=20, unit="PCS",
             price="10.0000", discount=0, net_price="10.00", subtotal="200.00"),
        dict(seq="002", part_no="D20.DEM20002.00", type="夹子", rev="A",
             description="钢夹 演示件",
             delivery_date="2026-12-05", qty=100, unit="PCS",
             price="2.00", discount=0, net_price="2.00", subtotal="200.00"),
        dict(seq="003", part_no="D20.DEM20003.00", type="弹片", rev="A",
             description="不锈钢弹片",
             delivery_date="2026-12-05", qty=50, unit="PCS",
             price="3.0000", discount=0, net_price="3.00", subtotal="150.00"),
    ]
    doc = fitz.open()
    # page 1: header + first two items
    p1 = _page(doc)
    y = header(p1, po)
    y = table_header(p1, y + 10)
    y = write_item(p1, y, items[0], wrap_desc=True)
    y = write_item(p1, y, items[1], wrap_desc=False)
    _text(p1, 50, 800, "第 1 页　共 2 页（续页）", size=8)
    # page 2: repeated table header + last item + totals
    p2 = _page(doc)
    _text(p2, 50, 40, f"{po['customer']}  采购单号：{po['po_no']}  （续页）", size=11)
    y = table_header(p2, 70)
    y = write_item(p2, y, items[2], wrap_desc=False)
    totals(p2, y + 10, po)
    _text(p2, 50, 800, "第 2 页　共 2 页", size=8)
    doc.save(path); doc.close()
    return path


# ---------------------------------------------------------------------------
# 南方示例电子有限公司 P900003 — mimics a typical Chinese ERP purchase-order layout:
# header with an English address containing "NO.100", logo text on the same line,
# supplier / ship-to blocks repeating the address, item table without a 单位 column,
# one wrapped description, unlabeled subtotal, 税 / 总价(CNY), 审批人 + 时间, notes.
def make_p900003(path):
    from reportlab.pdfgen import canvas
    from reportlab.lib.pagesizes import A4
    from reportlab.pdfbase import pdfmetrics
    from reportlab.pdfbase.cidfonts import UnicodeCIDFont
    pdfmetrics.registerFont(UnicodeCIDFont("STSong-Light"))
    F = "STSong-Light"
    c = canvas.Canvas(path, pagesize=A4)
    H_ = A4[1]

    def t(x, y, s, size=8, white=False):
        c.setFont(F, size)
        c.setFillColorRGB(*((1, 1, 1) if white else (0, 0, 0)))
        c.drawString(x, H_ - y, s)

    def hline(y, w=0.6):
        c.setLineWidth(w); c.line(40, H_ - y, 555, H_ - y)

    t(40, 40, "南方示例电子有限公司", 10)
    t(330, 40, "打印日期: 2026-11-30"); t(480, 40, "页码: 1 of 1")
    t(40, 52, "东莞市示例镇示范路100号1号楼101室")
    t(330, 54, "采购单号: P900003", 9); t(450, 54, "版本号: 00", 9)
    t(40, 64, "ROOM 101,BUILDING 1 NO.100 DEMO ROAD, SAMPLE TOWN,DONGGUAN,GUANGDONG")
    t(400, 64, "SAMPLE ELECTRONICS")
    t(40, 76, "广东省东莞市 000000"); t(400, 76, "采购员: PUR  币种: CNY", 7)
    t(40, 88, "中国"); t(400, 88, "申请人: PUR  付款期限:", 7)
    t(40, 100, "电话: 0769-00001111   传真: 0769-00002222"); t(400, 100, "联系人:  项目:", 7)
    c.setFillColorRGB(0, 0, 0); c.rect(40, H_ - 120, 515, 12, fill=1, stroke=0)
    t(44, 117, "供应商 SU001", white=True); t(300, 117, "收货方 ST001", white=True)
    t(40, 134, "深圳市利鑫金属制品有限公司"); t(300, 134, "南方示例电子有限公司")
    t(40, 145, "广东省深圳市（示例地址）"); t(300, 145, "东莞市示例镇示范路100号1号楼101室")
    t(300, 156, "ROOM 101,BUILDING 1 NO.100 DEMO ROAD, SAMPLE")
    t(300, 167, "TOWN,DONGGUAN,GUANGDONG")
    t(300, 178, "广东省东莞市 000000")
    t(300, 189, "中国")
    t(40, 200, "电话:   传真:"); t(300, 200, "电话: 0769-00001111   传真: 0769-00002222")
    hline(214, 0.8)
    X = [40, 58, 118, 145, 162, 330, 372, 405, 445, 470, 505]  # seq part type rev desc date qty price disc net sub
    heads = ["项號", "零件号", "类型", "版本", "描述", "发货日期", "数量", "价格", "折扣率", "净价", "小计"]
    y = 224
    for x, h in zip(X, heads):
        t(x, y, h, 7)
    hline(y + 4, 0.5)
    rows = [
        ("001", "D10.DEM10001.00", "外壳", "A", "铝 80.0*80.0*100.0 厚度2.0mm 折弯+焊接", None,
         "2026-12-26", "100 EA", "12.5000", "0", "12.50", "1,250.00"),
        ("002", "D10.DEM10002.00", "支架", "A", "铝支架 h型 孔距:80.0*300.0 厚度:2.0mm", "[-][-][=铝5052]",
         "2026-12-26", "50 PCS", "18.0000", "0", "18.00", "900.00"),
        ("003", "D10.DEM10003.00", "外壳", "A", "铜壳 80*120*40mm", None,
         "2026-12-26", "100 EA", "30.2500", "0", "30.25", "3,025.00"),
    ]
    y += 16
    for row in rows:
        seq, part, typ, rev, desc, wrap, dd, qty, price, disc, net, sub = row
        vals = [seq, part, typ, rev, desc, dd, qty, price, disc, net, sub]
        for k, (x, v) in enumerate(zip(X, vals)):
            w = pdfmetrics.stringWidth(v, F, 7)
            nxt = X[k + 1] if k + 1 < len(X) else 560
            assert x + w < nxt - 2, (v, x, w, nxt)
            t(x, y, v, 7)
        if wrap:
            y += 9
            t(X[4], y, wrap, 7)
        y += 12
    hline(y, 0.5)
    y += 12
    t(505, y, "5,175.00"); y += 11
    t(470, y, "税:  672.75"); y += 11
    t(440, y, "总价(CNY):  5,847.75"); y += 20
    t(40, y, "审批人:   ZHANG      时间:   2026-11-28 17:34:36"); y += 14
    for n in ["1.请供应商按期交货，如不能按期交货，须提前通知本公司。",
              "2.送货时须附送货单，注明采购单号、零件号及数量。",
              "3.ROOM 101, NO.100 仓库收货时间 8:30-17:30。",
              "4.产品不良退货，供应商须于3日内处理。"]:
        t(40, y, n, 7); y += 10
    t(500, 820, "SAMPLE ERP", 7)
    c.showPage(); c.save()
    return path


if __name__ == "__main__":
    if len(sys.argv) > 1 and sys.argv[1] == "p900003":
        print(make_p900003(sys.argv[2] if len(sys.argv) > 2 else "samples/PO-P900003-sample.pdf"))
    else:
        out = sys.argv[1] if len(sys.argv) > 1 else "samples"
        os.makedirs(out if os.path.isdir(out) or str(out).endswith("/") else os.path.dirname(out) or ".", exist_ok=True)
        base = out if os.path.isdir(out) else (os.path.dirname(out) or ".")
        for fn, maker in (
            ("PO-P900001-sample.pdf", make_p900001),
            ("PO-P900002-sample.pdf", make_multiline_multipage),
            ("PO-P900003-sample.pdf", make_p900003),
        ):
            path = maker(os.path.join(base, fn))
            print(path)
