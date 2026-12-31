#!/usr/bin/env python3
"""Launch IPTV Intelligence locally.

    python run.py                             start the dashboard
    python run.py --backup FILE               write a passphrase-protected backup
    python run.py --restore FILE              replace all data with a backup
    python run.py --decrypt-backup FILE OUT   write a backup as a readable SQLite
                                              file (UNENCRYPTED), e.g. for v0.2.0
    python run.py --revoke-all-devices        sign out every paired device

Then open http://localhost:8000 on this machine, or http://<LAN-IP>:8000
from your phone on the same Wi-Fi, and enter the PIN printed here.
Stop the dashboard before using --restore.
"""
import argparse
import getpass
import socket
import sys
from pathlib import Path

from app import __version__
from app.analysis.probe import FFMPEG_MISSING, ffmpeg_missing
from app.backup import BackupError, decrypt_backup, encrypt_backup, write_private
from app.crypto import VaultError


def _command_line() -> argparse.Namespace:
    p = argparse.ArgumentParser(description="IPTV Intelligence")
    g = p.add_mutually_exclusive_group()
    g.add_argument("--backup", metavar="FILE", type=Path)
    g.add_argument("--restore", metavar="FILE", type=Path)
    g.add_argument("--decrypt-backup", metavar=("FILE", "OUT"), nargs=2, type=Path)
    g.add_argument("--revoke-all-devices", action="store_true")
    return p.parse_args()


def _open(path: Path, device_key) -> bytes:
    blob = path.read_bytes()
    head = blob[:1024]
    passphrase = getpass.getpass("Backup passphrase: ") if b'"passphrase"' in head else None
    return decrypt_backup(blob, passphrase=passphrase, device_key=device_key)


def _lan_ip() -> str | None:
    """This computer's address on the local network. Nothing is sent."""
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
        try:
            s.connect(("192.0.2.1", 9))           # reserved for documentation
            ip = s.getsockname()[0]
        except OSError:
            return None
    return None if ip.startswith(("127.", "0.")) else ip


def main() -> None:
    args = _command_line()
    from app.main import app, auth, cfg, db
    if args.revoke_all_devices:
        print(f"Revoked {auth.revoke_all()} device(s).")
    elif args.backup:
        passphrase = getpass.getpass("New backup passphrase: ")
        if getpass.getpass("Repeat it: ") != passphrase:
            raise BackupError("The passphrases do not match.")
        write_private(args.backup, encrypt_backup(db.snapshot(), passphrase=passphrase))
        print(f"Backup written: {args.backup}. It cannot be opened without the passphrase.")
    elif args.restore:
        from app.database import restorable_content
        content = restorable_content(_open(args.restore, db.cipher))
        copy = db.replace_content(content)
        print(f"Restored {len(content['sources'])} source(s) and {len(content['runs'])} "
              f"result(s). The previous data was saved to {copy}.")
    elif args.decrypt_backup:
        source, out = args.decrypt_backup
        write_private(out, _open(source, db.cipher))
        print(f"Written: {out}. This file is NOT encrypted. Delete it when you are done.")
    else:
        import uvicorn
        scheme = "https" if cfg.ssl_certfile else "http"
        everywhere = cfg.host in ("0.0.0.0", "::")
        print(f"IPTV Intelligence {__version__}  (Ctrl+C to stop)")
        print(f"  This computer: {scheme}://{'localhost' if everywhere else cfg.host}:{cfg.port}")
        if everywhere and (ip := _lan_ip()):
            print(f"  Same Wi-Fi:    {scheme}://{ip}:{cfg.port}")
        if ffmpeg_missing():
            print(f"\nWARNING: {FFMPEG_MISSING}")
        sys.stdout.flush()
        # proxy_headers is off so a client cannot forge its address and evade the
        # PIN lockout with X-Forwarded-For.
        uvicorn.run(app, host=cfg.host, port=cfg.port, proxy_headers=False,
                    server_header=False, ssl_certfile=cfg.ssl_certfile,
                    ssl_keyfile=cfg.ssl_keyfile,
                    # An open browser tab must not keep the app from stopping.
                    timeout_graceful_shutdown=3)


if __name__ == "__main__":
    try:
        main()
    except (BackupError, VaultError) as e:
        sys.exit(f"Error: {e}")
    except FileExistsError as e:
        sys.exit(f"Error: {e.filename} already exists and was not replaced.")
    except FileNotFoundError as e:
        sys.exit(f"Error: {e.filename} was not found.")
