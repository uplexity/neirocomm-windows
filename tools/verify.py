"""Check the public snapshot and optional release files offline. No client imports."""
import argparse
import hashlib
import json
import sys
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
CLIENT = ROOT / "client"
META = ROOT / "version"


def require(condition, message):
    if not condition:
        raise ValueError(message)


def digest(path):
    with path.open("rb") as fp:
        return hashlib.file_digest(fp, "sha256").hexdigest()


def sums(path):
    values = {}
    for line in path.read_text("ascii").splitlines():
        code, name = line.split("  ", 1)
        require(name not in values and len(code) == 64, f"Malformed checksum list: {path.name}")
        require(all(c in "0123456789abcdef" for c in code), "Bad digest")
        values[name] = code
    return values


def run():
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("--source", type=Path, help="Official source.zip from the release")
    cli.add_argument("--installer", type=Path, help="Official or locally compiled neirocommSetup.exe")
    cli.add_argument("--app", type=Path, help="Official installed neirocomm.exe for this exact version")
    args = cli.parse_args()
    files = sums(META / "client.sha256")
    published = sums(META / "SHA256SUMS.txt")
    require(set(published) == {"neirocommSetup.exe", "neirocomm.exe", "source.zip"}, "Wrong release file list")
    require(len(files) == 79, "Unexpected snapshot size")
    for name, expected in files.items():
        path = CLIENT / name
        require(path.resolve().is_relative_to(CLIENT.resolve()) and not path.is_symlink(), "Unexpected source path")
        require(path.is_file() and digest(path) == expected, f"Changed or missing source: {name}")
    example = json.loads((CLIENT / "config.example.json").read_text("utf-8"))
    require(example == {"api_id": "", "api_hash": ""}, "Telegram settings are not empty")
    info = (META / "release.txt").read_text("ascii").splitlines()
    require(len(info) == 5 and info[:2] == ["neirocomm/windows-x64/v1", "0.5.2"], "Wrong release")
    require(info[3] == published["neirocomm.exe"], "Application hashes disagree")
    print(f"OK: {len(files)} tracked client files for Windows {info[1]}")
    for path, key in ((args.source, "source.zip"), (args.installer, "neirocommSetup.exe"), (args.app, "neirocomm.exe")):
        if path is not None:
            require(path.is_file() and digest(path) == published[key], f"SHA-256 mismatch: {key}")
            print(f"OK: {key}  {published[key]}")
    if args.app:
        require(args.app.stat().st_size == int(info[2]), "Unexpected application length")
    if args.source:
        with zipfile.ZipFile(args.source) as archive:
            names = archive.namelist()
            require(len(names) == len(files) and set(names) == set(files), "Archive members differ")
            for name in names:
                require(archive.read(name) == (CLIENT / name).read_bytes(), f"Archive content differs: {name}")
        print("OK: source.zip and client/ tracked files are identical")
    print("Only the listed files are checked. This tool does not check signatures or monitor traffic.")


if __name__ == "__main__":
    try:
        run()
    except (OSError, ValueError, zipfile.BadZipFile) as error:
        sys.exit(f"FAILED: {error}")
