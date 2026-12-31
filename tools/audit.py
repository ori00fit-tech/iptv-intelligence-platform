#!/usr/bin/env python3
"""Check the runtime dependencies for known vulnerabilities (needs pip-audit).

An accepted vulnerability must have no released fix. As soon as one exists the
check fails, so an exception cannot be forgotten.
"""
import json
import subprocess
import sys
from pathlib import Path

ACCEPTED = {
    "CVE-2026-137940": "pillow ImageMath; installed by reportlab, never called by this app",
}


def problems(report: dict) -> list[str]:
    out = []
    for dep in report["dependencies"]:
        if "skip_reason" in dep:
            out.append(f"{dep['name']}: not checked: {dep['skip_reason']}")
        for v in dep.get("vulns", []):
            fixes = ", ".join(v["fix_versions"])
            known = ACCEPTED.keys() & {v["id"], *v.get("aliases", [])}
            line = f"{dep['name']} {dep['version']} {v['id']}"
            if fixes:
                out.append(f"{line}: fixed in {fixes}")
            elif not known:
                out.append(f"{line}: no fix released")
            else:
                print(f"accepted: {line}: {ACCEPTED[known.pop()]}")
    return out


def main() -> int:
    req = Path(__file__).resolve().parent.parent / "requirements.txt"
    r = subprocess.run([sys.executable, "-m", "pip_audit", "-r", str(req), "-f", "json",
                        "--progress-spinner", "off"], stdout=subprocess.PIPE, text=True)
    if not r.stdout.strip():
        print("pip-audit gave no report")       # its own error is on stderr
        return 2
    found = problems(json.loads(r.stdout))
    print("\n".join(found) or "No unaccepted vulnerabilities.")
    return bool(found)


if __name__ == "__main__":
    sys.exit(main())
