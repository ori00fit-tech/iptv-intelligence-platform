# Secure use on your network

The app is made for one trusted home network.

| Do | Do not |
|----|--------|
| Use it on your own Wi-Fi with a good password | Forward its port on your router or expose it to the internet |
| Revoke devices you no longer use (Settings) | Pair a device on public or shared Wi-Fi over plain HTTP |
| Allow only private networks in the firewall | Turn the firewall off |

## Only this computer

If you do not need the phone, set this in `config.yaml`:

```yaml
server:
  host: "127.0.0.1"
```

## HTTPS

Without HTTPS, someone on the same Wi-Fi who can intercept traffic could capture the
PIN, the session or a backup passphrase. To encrypt it, create a certificate with
[mkcert](https://github.com/FiloSottile/mkcert), using your computer's address:

```bash
mkcert -install
mkcert -cert-file /safe/folder/cert.pem -key-file /safe/folder/key.pem localhost 192.168.1.20
```

Keep both files outside the app's folder, then set in `config.yaml`:

```yaml
server:
  ssl_certfile: "/safe/folder/cert.pem"
  ssl_keyfile: "/safe/folder/key.pem"
```

Open `https://` instead of `http://`. For the phone to trust the certificate, copy
`rootCA.pem` from the folder shown by `mkcert -CAROOT` to it and install it under
Android's settings for CA certificates. Never copy `rootCA-key.pem` anywhere.

If the computer's address changes, the certificate must be created again. A fixed
address can usually be reserved in the router.

## Streams on your own network

Private addresses are blocked, so that a playlist cannot make the app contact your
router or other devices. To test your own server, name it exactly:

```yaml
network:
  allow_private_targets: true
  allowed_private_targets: ["192.168.1.50:8080"]
```
