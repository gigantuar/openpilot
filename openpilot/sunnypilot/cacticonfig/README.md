# CactiConfig

A web page served by the device itself, for looking at its settings and status from a browser on the same Wi-Fi
network. Nothing goes through a server elsewhere: the browser talks to the device directly.

It runs only while you run it. The manager never starts it, and nothing of it runs unless you start it.

## Starting it

Over SSH, with the device on Wi-Fi:

```
/data/openpilot/cacticonfig.sh
```

or in one line from a computer: `ssh -t <device> /data/openpilot/cacticonfig.sh`.

It prints the address to open and a token:

```
CactiConfig is running.

  Open:   http://192.168.1.50:8282/?token=ABCD-EFGH
  Token:  ABCD-EFGH

Ctrl-C stops it.
```

Open the link, or open the address on another device and type the token. Ctrl-C stops the server; so does the end
of the SSH session that started it.

Options: `--port` for another port, `--host` for another address than the Wi-Fi one, `--verbose` to print every
request.

## Who can use it

- The server listens on the device's Wi-Fi address only.
- A new token is made each time it starts and is kept in memory only: it ends with the server. Anyone on the
  network who has the token can use the page; nobody else gets anything of the device. After five wrong tokens in
  a minute, signing in is held for a minute.
- The page is plain HTTP: someone on the same network who captures its traffic can read it. Use it on a network
  you trust.
- It answers only requests made to its own address, and refuses requests that another website makes a browser
  send.

## What it shows

- **Status:** the build and its update state, the device, its network, the car it has seen, which services are
  on, the alerts shown while parked, and openpilot's processes.
- **All settings:** every saved value the build knows, with its type, flags, default and what is stored now. The
  ones on the device's settings pages carry their title. Values that look like passwords or tokens are shown only
  when asked for.

## Files

| File | What it is |
| --- | --- |
| `__main__.py` | Starts the server and prints where to open it |
| `server.py` | The web server and its checks |
| `access.py` | The token and the sign-in |
| `settings.py` | Every saved value, as stored |
| `device.py` | What the status page shows |
| `live.py` | The device's live messages, for the status page |
| `network.py` | The Wi-Fi address |
| `web/` | The page: plain HTML, CSS and JavaScript, with nothing fetched from elsewhere |
