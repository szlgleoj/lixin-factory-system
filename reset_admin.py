# -*- coding: utf-8 -*-
"""本机紧急重置：把 admin 密码重置为 admin123（登录后必须修改），并解除登录锁定。
只能在运行系统的电脑上执行（需要能访问 data/ 目录）。"""
import os, sys, sqlite3
from datetime import datetime
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from werkzeug.security import generate_password_hash

DB = os.path.join(os.path.dirname(os.path.abspath(__file__)), "data", "factory.db")


def main():
    if not os.path.exists(DB):
        print("data/factory.db not found")
        return 1
    import app  # noqa: F401  (runs migrations so the users table exists)
    del app
    c = sqlite3.connect(DB, timeout=30)
    h = generate_password_hash("admin123", method="pbkdf2:sha256:600000")
    if c.execute("SELECT 1 FROM users WHERE username='admin'").fetchone():
        c.execute("UPDATE users SET pw_hash=?, must_change=1, active=1, role='admin', sess_ver=ifnull(sess_ver,0)+1 WHERE username='admin'", (h,))
    else:
        c.execute("INSERT INTO users(username,pw_hash,role,can_see_prices,active,must_change,created) VALUES('admin',?,'admin',1,1,1,?)",
                  (h, datetime.now().isoformat(timespec="seconds")))
    c.execute("DELETE FROM login_fail")
    c.execute("INSERT INTO audit_log(ts,username,ip,action,entity,detail) VALUES(?,?,?,?,?,?)",
              (datetime.now().isoformat(timespec="seconds"), "(本机脚本)", "local", "重置管理员密码", "user", "reset_admin.py"))
    c.commit(); c.close()
    print("OK: admin password reset to admin123 (must be changed at next login). Login locks cleared.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
