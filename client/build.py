"""Build in a dedicated venv. No credentials in command-line arguments or spec."""
import argparse
from pathlib import Path
import os
import sys
import subprocess
import hashlib
import ssl
import tempfile
from app_config import LOCAL, read_config

root = Path(__file__).resolve().parent
parser = argparse.ArgumentParser()
parser.add_argument("output", type=Path, nargs="?", default=root/"release")
parser.add_argument("--credentials-stdin", action="store_true",
                    help="Read private JSON from a trusted release process instead of config.local.json")
args = parser.parse_args()
out = args.output.resolve()
try:
    api_id, api_hash = read_config(sys.stdin.buffer.read(2049) if args.credentials_stdin else LOCAL.read_bytes())
except (ValueError, OSError):
    sys.exit("Missing or invalid Telegram registration. See config.example.json and README.md.")
if (root / "_neirocomm_build.py").exists() or (root / "_neirocomm_build.pyc").exists():
    sys.exit("Unexpected registration module in source directory")
env = dict(os.environ, PYTHONHASHSEED="0",SOURCE_DATE_EPOCH="1798156800",
           QT_QPA_PLATFORM="offscreen", PYTHONNOUSERSITE="1", PYTHONDONTWRITEBYTECODE="1")
env.pop("PYTHONPATH",None)


def run(*args):
    subprocess.run(list(map(str,args)),check=True,cwd=root,env=env,timeout=900)


run(sys.executable,"main.py","--self-test")
with tempfile.TemporaryDirectory(prefix="neirocomm-build-") as tmp:
    private = Path(tmp)
    env["PYINSTALLER_CONFIG_DIR"] = str(private / "cache")
    icon = root / "installer" / "neirocomm.ico"
    run(sys.executable,"window/build_window.py",private/"window")
    run(sys.executable,"installer/build.py",private/"installer")
    launcher = private/"installer"/"neirocommSetup.exe"
    launcher_hash = hashlib.sha256(launcher.read_bytes()).hexdigest()
    (private/"_neirocomm_build.py").write_text(
        f"APP_ID = {api_id!r}\nAPP_HASH = {api_hash!r}\nLAUNCHER_SHA256 = {launcher_hash!r}\n",encoding="ascii")
    # Some Python distributions load extra trust policy next to ssl.py.
    # Preserve this policy when freezing. Stock CPython needs no extra file.
    trust = Path(ssl.__file__).with_name("codex-rejected-cas.pem")
    policy = ["--add-data", str(trust)+os.pathsep+"."] if trust.is_file() else []
    run(sys.executable,"-m","PyInstaller","--noconfirm","--noupx","--windowed","--onefile",
        "--paths",private,"--distpath",private/"dist","--workpath",private/"work",
        "--specpath",private,"--icon",icon,
        "--add-data",str(icon)+os.pathsep+"installer",
        "--add-data",str(launcher)+os.pathsep+"installer",
        "--add-data",str(private/"window")+os.pathsep+"window",
        "--add-data",str(root/"ui.zip")+os.pathsep+".", *policy,
        "--name","neirocomm","--exclude-module","tkinter","main.py")
    # Only promote the executable if the frozen process sees the exact build input.
    binary = private/"dist/neirocomm.exe"
    env["NEIRO_TEST_REGISTRATION"] = hashlib.sha256(f"{api_id}:{api_hash}".encode()).hexdigest()
    run(binary,"--self-test")
    out.mkdir(parents=True,exist_ok=True)
    exe = out/"neirocomm.exe"
    import shutil
    shutil.copyfile(binary,exe)
print(exe,exe.stat().st_size,hashlib.sha256(exe.read_bytes()).hexdigest())
