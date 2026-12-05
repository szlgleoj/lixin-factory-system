# -*- coding: utf-8 -*-
"""装入演示数据（客户、示例采购单、出货）。不会覆盖已有同号采购单。"""
import os, sys
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from app import (app, q, ex, ensure_customer, _insert_order, create_line_drafts,
                 ensure_line_delivery_nos, get_shipment, recompute_status, UPLOADS)
from datetime import datetime, date

def run():
    now = datetime.now().isoformat(timespec="seconds")
    with app.app_context():
        cid, name = ensure_customer(
            "SAMPLE ELECTRONICS", contact="", phone="", address="")
        print("客户:", name, "id=", cid)
        if not q("SELECT 1 FROM orders WHERE po_no='P900001'", one=True):
            oid = _insert_order(dict(
                po_no="P900001", version="00", po_date="2026-11-18", print_date="2026-11-19",
                supplier_code="SU001", currency="CNY", approver="ZHANG", customer=name,
                customer_id=cid, subtotal=150.00, tax=19.50, total=169.50, note="示例数据"),
                [dict(seq="001", part_no="D20.DEM20001.00", type="耳夹,铁夹", rev="A",
                      description="支架 铝 EI50*30 四孔 孔距:18.0*80.0", delivery_date="2026-11-26",
                      qty=15, unit="PCS", price=10.0000, discount=0, net_price=10.00, subtotal=150.00)])
            print("已创建采购单 P900001, id=", oid)
        else:
            print("已存在 P900001，跳过")
        if not q("SELECT 1 FROM orders WHERE po_no='P900002'", one=True):
            oid = _insert_order(dict(
                po_no="P900002", version="00", po_date="2026-11-28", print_date="2026-11-28",
                supplier_code="SU001", currency="CNY", approver="ZHANG", customer=name,
                customer_id=cid, subtotal=550.00, tax=71.50, total=621.50,
                note="演示：三型号，一型号一张送货单"),
                [
                    dict(seq="001", part_no="D20.DEM20001.00", type="耳夹,铁夹", rev="A",
                         description="支架 铝 EI50*30 四孔 孔距:18.0*80.0", delivery_date="2026-12-05",
                         qty=20, unit="PCS", price=10.0000, discount=0, net_price=10.00, subtotal=200.00),
                    dict(seq="002", part_no="D20.DEM20002.00", type="夹子", rev="A",
                         description="钢夹 演示件", delivery_date="2026-12-05",
                         qty=100, unit="PCS", price=2.00, discount=0, net_price=2.00, subtotal=200.00),
                    dict(seq="003", part_no="D20.DEM20003.00", type="弹片", rev="A",
                         description="不锈钢弹片", delivery_date="2026-12-05",
                         qty=50, unit="PCS", price=3.0000, discount=0, net_price=3.00, subtotal=150.00),
                ])
            print("已创建采购单 P900002, id=", oid)
        else:
            print("已存在 P900002，跳过")
        print("完成。登录后可在订单列表中查看。出货请到工单页点「生产完成·出货」。")

if __name__ == "__main__":
    run()
