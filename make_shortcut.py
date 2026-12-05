# -*- coding: utf-8 -*-
"""Create Desktop and Startup shortcuts (Windows). Called by install.bat."""
import os
import sys
import tempfile
import subprocess

BASE = os.path.dirname(os.path.abspath(__file__))
NAME = "利鑫订单系统"
PYTHONW = os.path.join(BASE, "venv", "Scripts", "pythonw.exe")
LAUNCHER = os.path.join(BASE, "launcher.pyw")
ICON = os.path.join(BASE, "static", "lixin.ico")


def _ps_escape(s):
    return s.replace("'", "''")


def main():
    if sys.platform != "win32":
        print("Skip shortcuts (not Windows).")
        return 0
    if not os.path.isfile(PYTHONW):
        print("ERROR: venv\\Scripts\\pythonw.exe not found. Run install.bat first.")
        return 1
    if not os.path.isfile(LAUNCHER):
        print("ERROR: launcher.pyw not found.")
        return 1

    app = _ps_escape(os.path.abspath(BASE))
    target = _ps_escape(os.path.abspath(PYTHONW))
    launcher = _ps_escape(os.path.abspath(LAUNCHER))
    icon = _ps_escape(os.path.abspath(ICON)) if os.path.isfile(ICON) else ""
    name = _ps_escape(NAME)

    # UTF-8 BOM so PowerShell 5.x reads the Chinese shortcut name correctly.
    ps = """
$ErrorActionPreference = 'Stop'
$shell = New-Object -ComObject WScript.Shell
$app = '%s'
$target = '%s'
$launcher = '%s'
$icon = '%s'
$name = '%s'

function Make-Shortcut([string]$path, [string]$arguments) {
    $sc = $shell.CreateShortcut($path)
    $sc.TargetPath = $target
    $sc.Arguments = $arguments
    $sc.WorkingDirectory = $app
    if ($icon -and (Test-Path -LiteralPath $icon)) {
        $sc.IconLocation = $icon + ',0'
    }
    $sc.WindowStyle = 1
    $sc.Description = $name
    $sc.Save()
    Write-Output ("created " + $path)
}

$desktop = [Environment]::GetFolderPath('Desktop')
$startup = [Environment]::GetFolderPath('Startup')
if (-not $desktop) { throw 'Desktop folder not found' }
if (-not $startup) { throw 'Startup folder not found' }

Make-Shortcut (Join-Path $desktop ($name + '.lnk')) ('"' + $launcher + '"')
Make-Shortcut (Join-Path $startup ($name + '.lnk')) ('"' + $launcher + '" --no-browser')
""" % (app, target, launcher, icon, name)

    fd, path = tempfile.mkstemp(suffix=".ps1")
    os.close(fd)
    try:
        with open(path, "w", encoding="utf-8-sig", newline="\n") as f:
            f.write(ps)
        r = subprocess.run(
            [
                "powershell",
                "-NoProfile",
                "-ExecutionPolicy", "Bypass",
                "-File", path,
            ],
            capture_output=True,
        )
        out = (r.stdout or b"").decode("utf-8", "replace")
        err = (r.stderr or b"").decode("utf-8", "replace")
        if out.strip():
            print(out.strip())
        if r.returncode != 0:
            if err.strip():
                print(err.strip())
            print("ERROR: failed to create shortcuts (exit %s)." % r.returncode)
            return r.returncode
    finally:
        try:
            os.remove(path)
        except OSError:
            pass
    return 0


if __name__ == "__main__":
    sys.exit(main())
