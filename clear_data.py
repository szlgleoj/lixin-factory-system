# -*- coding: utf-8 -*-
"""清空全部业务数据（订单、客户、图纸、出货和上传文件）。保留登录密钥与设置。"""
import os, sys
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from app import app, clear_business_data

if __name__ == "__main__":
    with app.app_context():
        clear_business_data()
    print("Cleared business data (orders, customers, products, drawings, shipments). Users, audit log and settings kept.")
