#!/usr/bin/env python3
"""Launch IPTV Intelligence locally.

    python run.py                        start the dashboard
    python run.py --revoke-all-devices   sign out every paired device

Then open http://localhost:8000 on this machine, or http://<LAN-IP>:8000
from your phone on the same Wi-Fi, and enter the PIN printed here.
"""
import sys

import uvicorn

from app.config import load_config

if __name__ == "__main__":
    if "--revoke-all-devices" in sys.argv[1:]:
        from app.main import auth
        print(f"Revoked {auth.revoke_all()} device(s).")
        sys.exit(0)
    cfg = load_config()
    scheme = "https" if cfg.ssl_certfile else "http"
    print(f"IPTV Intelligence → {scheme}://{cfg.host}:{cfg.port}  (Ctrl+C to stop)", flush=True)
    # proxy_headers is off so a client cannot forge its address and evade the
    # PIN lockout with X-Forwarded-For.
    uvicorn.run("app.main:app", host=cfg.host, port=cfg.port, reload=False,
                proxy_headers=False, server_header=False,
                ssl_certfile=cfg.ssl_certfile, ssl_keyfile=cfg.ssl_keyfile)
