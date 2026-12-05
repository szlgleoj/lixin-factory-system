# -*- coding: utf-8 -*-
"""Single-instance launcher for the Lixin factory system.

Run by venv\\Scripts\\pythonw.exe so there is no console window.
  launcher.pyw              start server if needed, then open the browser
  launcher.pyw --no-browser start server if needed (used at Windows logon)
  launcher.pyw --stop       stop the background server
"""
import os
import sys
import time
import socket
import signal
import logging
import subprocess
import webbrowser
from logging.handlers import RotatingFileHandler
from urllib.request import Request, urlopen
from urllib.error import URLError, HTTPError

BASE = os.path.dirname(os.path.abspath(__file__))
try:
    os.chdir(BASE)
except OSError:
    pass

DATA = os.path.join(BASE, "data")
os.makedirs(DATA, exist_ok=True)
LOG_FILE = os.path.join(DATA, "app.log")
PID_FILE = os.path.join(DATA, "server.pid")
HOST_CHECK = "127.0.0.1"
PORT = int(os.environ.get("PORT", "5000"))
URL = "http://localhost:%s" % PORT
WAIT_SECONDS = 45


def _setup_logging():
    if sys.stdout is None or sys.stderr is None:
        try:
            f = open(LOG_FILE, "a", encoding="utf-8", errors="replace", buffering=1)
        except OSError:
            f = open(os.devnull, "w")
        if sys.stdout is None:
            sys.stdout = f
        if sys.stderr is None:
            sys.stderr = f
    else:
        for stream in (sys.stdout, sys.stderr):
            try:
                stream.reconfigure(errors="replace")
            except Exception:
                pass
    fmt = logging.Formatter("%(asctime)s [%(levelname)s] %(name)s: %(message)s")
    fh = RotatingFileHandler(LOG_FILE, maxBytes=2_000_000, backupCount=3, encoding="utf-8")
    fh.setFormatter(fmt)
    log = logging.getLogger("launcher")
    if not log.handlers:
        log.addHandler(fh)
    log.setLevel(logging.INFO)
    log.propagate = False
    return log


log = _setup_logging()


def alert(title, message, error=False):
    """Show a message. Never print Chinese to a Windows console."""
    log.error("%s: %s", title, message) if error else log.info("%s: %s", title, message)
    if sys.platform == "win32":
        try:
            import ctypes
            flags = 0x00000010 if error else 0x00000040
            ctypes.windll.user32.MessageBoxW(None, message, title, flags)
        except Exception:
            pass


def port_open():
    try:
        s = socket.create_connection((HOST_CHECK, PORT), timeout=0.6)
        s.close()
        return True
    except OSError:
        return False


def http_up():
    try:
        req = Request(URL + "/login", method="GET")
        urlopen(req, timeout=1.5)
        return True
    except HTTPError:
        return True
    except URLError:
        return False
    except Exception:
        return False


def server_answers():
    return port_open() or http_up()


def read_pid():
    try:
        with open(PID_FILE, "r", encoding="utf-8") as f:
            v = f.read().strip()
        return int(v) if v else None
    except (OSError, ValueError):
        return None


def pid_alive(pid):
    if not pid:
        return False
    if sys.platform == "win32":
        try:
            import ctypes
            kernel = ctypes.windll.kernel32
            SYNCHRONIZE = 0x00100000
            handle = kernel.OpenProcess(SYNCHRONIZE, 0, int(pid))
            if handle:
                kernel.CloseHandle(handle)
                return True
            return False
        except Exception:
            return False
    else:
        try:
            os.kill(pid, 0)
            return True
        except OSError:
            return False


def _pids_listening_on_port():
    pids = set()
    if sys.platform == "win32":
        try:
            out = subprocess.check_output(
                ["netstat", "-ano", "-p", "tcp"],
                text=True, errors="replace", timeout=8,
            )
        except Exception:
            return pids
        for line in out.splitlines():
            if "LISTENING" not in line.upper() and "LISTEN" not in line.upper():
                continue
            if ":%s" % PORT not in line.replace(" ", ""):
                # still try token match
                if (":%s " % PORT) not in line and (":%s\t" % PORT) not in line:
                    continue
            parts = line.split()
            if parts and parts[-1].isdigit():
                pids.add(int(parts[-1]))
        return pids
    # Linux: ss or fuser
    try:
        out = subprocess.check_output(
            ["ss", "-ltnp"], text=True, errors="replace", timeout=8
        )
        import re
        for line in out.splitlines():
            if ":%s " % PORT not in line and ":%s\n" % PORT not in line + "\n":
                if not (":%s " % PORT in line or line.rstrip().endswith(":%s" % PORT)):
                    continue
            for m in re.finditer(r"pid=(\d+)", line):
                pids.add(int(m.group(1)))
    except Exception:
        pass
    if not pids:
        try:
            out = subprocess.check_output(
                ["fuser", "%s/tcp" % PORT], text=True, errors="replace",
                stderr=subprocess.DEVNULL, timeout=8,
            )
            for tok in out.replace(":", " ").split():
                if tok.isdigit():
                    pids.add(int(tok))
        except Exception:
            pass
    return pids


def _kill_pid(pid):
    if sys.platform == "win32":
        try:
            subprocess.call(
                ["taskkill", "/PID", str(pid), "/F", "/T"],
                stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=10,
            )
        except Exception as e:
            log.exception("taskkill failed for pid %s: %s", pid, e)
    else:
        try:
            os.kill(pid, signal.SIGTERM)
        except OSError:
            return
        for _ in range(20):
            if not pid_alive(pid):
                return
            time.sleep(0.1)
        try:
            os.kill(pid, signal.SIGKILL)
        except OSError:
            pass


def stop_server():
    pids = set()
    pid = read_pid()
    if pid:
        pids.add(pid)
    pids |= _pids_listening_on_port()
    # never kill ourselves
    pids.discard(os.getpid())
    if not pids and not server_answers():
        try:
            if os.path.exists(PID_FILE):
                os.remove(PID_FILE)
        except OSError:
            pass
        log.info("Stop requested; no server was running")
        return True
    log.info("Stopping server pids %s", sorted(pids))
    for p in list(pids):
        _kill_pid(p)
    # wait for the port to free
    for _ in range(40):
        if not server_answers():
            break
        time.sleep(0.1)
    try:
        if os.path.exists(PID_FILE):
            os.remove(PID_FILE)
    except OSError:
        pass
    ok = not server_answers()
    if not ok:
        log.error("Port %s is still in use after stop", PORT)
    return ok


def python_for_server():
    """Prefer the venv interpreter that launched us; fall back to venv paths."""
    candidates = []
    if sys.executable:
        candidates.append(sys.executable)
    if sys.platform == "win32":
        candidates.append(os.path.join(BASE, "venv", "Scripts", "pythonw.exe"))
        candidates.append(os.path.join(BASE, "venv", "Scripts", "python.exe"))
    else:
        candidates.append(os.path.join(BASE, "venv", "bin", "python"))
    seen = set()
    for c in candidates:
        c = os.path.abspath(c)
        if c in seen:
            continue
        seen.add(c)
        if os.path.isfile(c):
            return c
    return sys.executable or "python3"


def start_server_detached():
    exe = python_for_server()
    app_py = os.path.join(BASE, "app.py")
    log.info("Starting server: %s %s", exe, app_py)
    kwargs = dict(
        cwd=BASE,
        stdin=subprocess.DEVNULL,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        close_fds=True,
    )
    if sys.platform == "win32":
        DETACHED_PROCESS = 0x00000008
        CREATE_NEW_PROCESS_GROUP = 0x00000200
        CREATE_NO_WINDOW = 0x08000000
        kwargs["creationflags"] = DETACHED_PROCESS | CREATE_NEW_PROCESS_GROUP | CREATE_NO_WINDOW
        # pythonw already has no console; these flags still help if python.exe is used
        try:
            si = subprocess.STARTUPINFO()
            si.dwFlags |= subprocess.STARTF_USESHOWWINDOW
            si.wShowWindow = 0
            kwargs["startupinfo"] = si
        except Exception:
            pass
    else:
        kwargs["start_new_session"] = True
    try:
        proc = subprocess.Popen([exe, app_py], **kwargs)
    except Exception:
        log.exception("Failed to spawn server process")
        return None
    log.info("Spawned server pid %s", proc.pid)
    return proc


def wait_until_up(timeout=WAIT_SECONDS):
    deadline = time.time() + timeout
    while time.time() < deadline:
        if server_answers():
            return True
        time.sleep(0.25)
    return server_answers()


def open_browser():
    try:
        webbrowser.open(URL)
        log.info("Opened browser at %s", URL)
    except Exception:
        log.exception("Could not open browser")


def main():
    args = [a.lower() for a in sys.argv[1:]]
    if "--stop" in args:
        ok = stop_server()
        if not ok:
            alert("利鑫订单系统", "未能停止服务，请查看 data\\app.log。", error=True)
            return 1
        return 0

    no_browser = "--no-browser" in args

    if server_answers():
        log.info("Server already answering on port %s", PORT)
        if not no_browser:
            open_browser()
        return 0

    proc = start_server_detached()
    if proc is None:
        alert("利鑫订单系统", "无法启动服务，请查看 data\\app.log。", error=True)
        return 1

    if wait_until_up():
        if not no_browser:
            open_browser()
        return 0

    # If the child exited immediately, the log should say why.
    code = proc.poll()
    msg = "服务未能在规定时间内启动（端口 %s）。请查看 data\\app.log。" % PORT
    if code is not None:
        msg += " 进程已退出，代码 %s。" % code
    alert("利鑫订单系统", msg, error=True)
    return 1


if __name__ == "__main__":
    try:
        sys.exit(main() or 0)
    except Exception:
        log.exception("Launcher crashed")
        try:
            alert("利鑫订单系统", "启动器出错，请查看 data\\app.log。", error=True)
        except Exception:
            pass
        sys.exit(1)
