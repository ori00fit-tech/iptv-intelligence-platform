#!/usr/bin/env python3
"""Build the release ZIP from a git commit: python tools/build_zip.py [OUT_DIR]

Only committed files are included, so local data, keys and logs cannot get in.
The same commit gives the same bytes on every computer: content comes from git,
times from the commit, and nothing depends on the local compression library.
"""
import hashlib
import re
import subprocess
import sys
import time
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
NOT_SHIPPED = (".github/", ".gitignore", ".gitattributes")


def git(*args: str) -> bytes:
    return subprocess.run(["git", *args], cwd=ROOT, check=True, stdout=subprocess.PIPE).stdout


def build(out_dir: Path, commit: str = "HEAD") -> Path:
    init = git("show", f"{commit}:app/__init__.py").decode()
    version = re.search(r'__version__ = "([^"]+)"', init).group(1)
    date = time.gmtime(int(git("show", "-s", "--format=%ct", commit)))[:6]
    out_dir.mkdir(parents=True, exist_ok=True)
    out = out_dir / f"iptv-intelligence-{version}.zip"
    with zipfile.ZipFile(out, "w", zipfile.ZIP_STORED) as z:
        for entry in git("ls-tree", "-rz", commit).decode().split("\0")[:-1]:
            meta, name = entry.split("\t", 1)
            mode, _, blob = meta.split()
            if name.startswith(NOT_SHIPPED):
                continue
            info = zipfile.ZipInfo(f"iptv-intelligence/{name}", date)
            info.create_system = 3
            info.external_attr = int(mode, 8) << 16
            z.writestr(info, git("cat-file", "blob", blob))
    return out


if __name__ == "__main__":
    path = build(Path(sys.argv[1]) if len(sys.argv) > 1 else ROOT / "dist")
    print(f"{hashlib.sha256(path.read_bytes()).hexdigest()}  {path.name}")
