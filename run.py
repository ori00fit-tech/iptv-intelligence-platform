#!/usr/bin/env python3
"""Launch IPTV Intelligence locally.

    python run.py

Then open http://localhost:8000 on this machine, or http://<LAN-IP>:8000
from your phone on the same Wi-Fi.
"""
import uvicorn

from app.config import load_config

if __name__ == "__main__":
    cfg = load_config()
    print(f"IPTV Intelligence → http://{cfg.host}:{cfg.port}  (Ctrl+C to stop)")
    uvicorn.run("app.main:app", host=cfg.host, port=cfg.port, reload=False)
