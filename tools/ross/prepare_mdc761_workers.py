"""Prepare an isolated, offline-only MDC 7.6.1 worker check from a packaged P01 snapshot."""
from hashlib import sha256
from pathlib import Path
import os
import subprocess
import sys
import tempfile
import zipfile


PINS = {
    "Start_MDC_V7.ps1": "acfb30b08ecda6134fbc277249501d8005439b267c38b88cbea89f41ba523c23",
    "Market_Data_Collector_v7.py": "e88cdc6689865c6835c10a8cf702d30bf4d18e4244a15cbae1c8165aaa44c7c0",
}


def prepare(package, home, python, site):
    folders = [p for p in home.glob("MDC_V7_6_1_Ross_Research_*")
               if all((p / name).is_file() and sha256((p / name).read_bytes()).hexdigest() == pin
                      for name, pin in PINS.items())]
    if not folders or not site.is_dir() or not python.is_file():
        raise SystemExit("Run from the PyCharm project with its .venv and extracted MDC 7.6.1.")
    folder = max(folders, key=lambda p: p.name)
    root = Path(tempfile.mkdtemp(dir=home, prefix="Ross761Workers_"))
    with zipfile.ZipFile(package) as z:
        for name in z.namelist():
            if name == "verified_rss.txt" or (name.startswith("src/") and name.endswith(".py")):
                if ".." in name or "\\" in name or ":" in name:
                    raise ValueError("unexpected package member")
                z.extract(name, root)
    # Dedicated interpreter with access to installed project dependencies only.
    subprocess.run([str(python), "-I", "-m", "venv", "--without-pip", str(root / ".venv")], check=True)
    packages = root / ".venv" / "Lib" / "site-packages"
    if os.name != "nt":
        packages = next((root / ".venv" / "lib").glob("python*/site-packages"))
    (packages / "ross_project_packages.pth").write_text(str(site.resolve()) + "\n", encoding="ascii")
    return root, folder


def verify(root, folder):
    print("Worker folder", root, flush=True)
    proc = subprocess.run(["powershell.exe", "-NoProfile", "-ExecutionPolicy", "Bypass",
                           "-File", str(folder / "Start_MDC_V7.ps1"), "-CheckOnly",
                           "-ProjectRoot", str(root)], cwd=root, capture_output=True)
    print(proc.stdout.decode(errors="replace"))
    if proc.returncode or b"Project float/RSS offline checks PASSED" not in proc.stdout:
        print(proc.stderr.decode(errors="replace"))
        raise SystemExit("Worker check incomplete. Keep the current collector running.")
    if b"MDC V7 research imports OK" not in proc.stdout:
        raise SystemExit("Research packages incomplete. Keep the current collector running.")
    print("Both worker checks passed offline. Provider responses remain unverified.")
    print("Current recording unchanged. No collector started.")


if __name__ == "__main__":
    project = Path.cwd() / ".venv"
    verify(*prepare(sys.argv[0], Path.home(), project / "Scripts/python.exe",
                    project / "Lib/site-packages"))
