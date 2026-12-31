# Installation

The app runs on a computer. Phones and other devices open it in their browser; there
is no Android app.

| Step | Windows | Ubuntu / Debian |
|------|---------|-----------------|
| Python 3.11+ | [python.org](https://www.python.org/downloads/), tick "Add python.exe to PATH" | `sudo apt install python3 python3-venv` |
| FFmpeg | `winget install Gyan.FFmpeg` | `sudo apt install ffmpeg` |
| Check | `python --version` and `ffmpeg -version` in a **new** window | `python3 --version` and `ffmpeg -version` |

Ubuntu 22.04 and Debian 11 have an older Python; 24.04 and Debian 12 are fine.

## Windows

1. Extract the ZIP, for example to `C:\iptv-intelligence`.
2. Open that folder, click the address bar, type `cmd` and press Enter.
3. Run:

```bat
python -m venv .venv
.venv\Scripts\activate
pip install -r requirements.txt
python run.py
```

4. If Windows asks about network access, allow **private networks** only.

Next time, only the second and fourth commands are needed.

## Linux

```bash
unzip iptv-intelligence-*.zip && cd iptv-intelligence
python3 -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt
python run.py
```

Next time: `source .venv/bin/activate && python run.py`

## First start

The window shows something like this:

```
IPTV Intelligence 0.4.0  (Ctrl+C to stop)
  This computer: http://localhost:8000
  Same Wi-Fi:    http://192.168.1.20:8000

  Pairing PIN (one device, single use): 1234 5678
```

1. Open the first address on the computer and enter the PIN. A new PIN appears for
   the next device.
2. **Import** a playlist you own or may test, then press **Test** on the Dashboard.
3. In **Settings**, download an encrypted backup and keep it somewhere else.

Testing takes time: with the default settings, about 5 minutes for 10 live channels
that work.

## Android phone

1. Connect the phone to the **same Wi-Fi** as the computer. Leave the app running.
2. In Chrome, open the "Same Wi-Fi" address, including `http://` and `:8000`.
3. Enter the latest PIN from the computer's window.
4. Optional: Chrome menu → **Add to Home screen**.

Settings lists every paired device; revoke one that is lost. Other devices with a
modern browser work the same way, but only Chromium is tested.

## Finding your best channels

1. Dashboard → **Channels**: press ☆ on the ones you watch, choose **Favorites**, then
   **Test**. A channel needs 2 tests for a score, better at different times of the day.
2. **Compare**: see which version of a channel is best. Answer **Same** or
   **Different** where the app asks.
3. Compare → **Create playlist…** makes an M3U file for your player. It contains your
   subscription's passwords, so keep it private.

When your provider sends a new list, choose **Update: …** in Import. That keeps the history.

## Updating from v0.2.1

1. In **Settings**, download a backup. Stop the old version.
2. Extract the new ZIP to a **new** folder and copy the old `data` folder into it.
3. Use the new `config.yaml`, with your own changes. Install and start as above.

Results, paired devices and the encryption key are kept. "Best sports" and similar stay
empty until such channels have been tested again.

## Updating from v0.2.0

1. Stop the old version. Keep its folder until you are satisfied.
2. Extract the new ZIP to a **new** folder.
3. Copy the old `data` folder into it.
4. Use the new `config.yaml`; the old one has different settings.
5. Install and start as above. The database in the new folder is encrypted at the
   first start. The old folder still holds your URLs in readable form, so delete it
   once everything works.

## Problems

| What you see | What to do |
|--------------|------------|
| `FFmpeg was not found` | Install it, open a **new** window, start again |
| `address already in use` | The app is already running, or change `port` in `config.yaml` |
| The phone cannot open the address | Same Wi-Fi? Not a guest network? Firewall: allow Python on private networks (Windows), or `sudo ufw allow from 192.168.0.0/16 to any port 8000 proto tcp` (Linux) |
| `Unrecognized Host header` | Open the app by its IP address, or add the name to `allowed_hosts` in `config.yaml` |
| `Too many wrong PINs` | Wait 15 minutes, then use the latest PIN shown |
| `The encryption key … is missing` | Put the key file back, or restore a passphrase backup (see the README) |
| A source is `INCOMPLETE` | Too few channels could be measured. Open **History** and press a date to see why |
| Every channel is refused (403 or 4xx) | Close other players: many subscriptions allow one connection |
