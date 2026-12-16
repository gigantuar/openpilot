# CactiConfig

A web page served by the device itself, for looking at its status and changing its settings from a browser on the
same Wi-Fi network. Nothing goes through a server elsewhere: the browser talks to the device directly.

It runs only while you run it: nothing of it runs unless you start it, from the device's screen or over SSH.

## Starting it

### From the device's screen

On the comma four, in Device settings:

- **cacticonfig** is the switch. Its second line says what it is doing: the address it serves on, "waiting for
  wi-fi", "port in use" when a copy started over SSH already has the port, or "not running" if it stopped by
  itself (turn the switch off and on). It stays on, parked or driving, until you turn it off or the device
  restarts: a restart always leaves it off.
- **cacticonfig link**, next to it, can be opened while the page is served. It shows a QR code that opens the page
  already signed in; a swipe shows the web address and the token to type instead.

It follows the device's Wi-Fi address: when the device joins another network or becomes the hotspot, it serves
there, and the link pages show the new address. A browser signed in on the old address signs in again on the new
one; the token stays the same for as long as the switch is on. So away from home, turn on the device's hotspot, join it with a
phone, and scan the code. The switch is on the screen only: it can't be turned from sunnylink or from the page
itself, and it isn't part of a settings backup.

### Over SSH

With the device on Wi-Fi:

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
- Started from the screen, the token is shown on the screen only, to whoever can open the link pages there. It is
  never printed, and it isn't in the settings store: the screen reads it from a file in memory that only the
  device's own user can read.
- As the hotspot, the device is reached by whoever knows the hotspot's password. Set one of your own before using
  the page that way.
- The page is plain HTTP: someone on the same network who captures its traffic can read it. Use it on a network
  you trust.
- It answers only requests made to its own address, and refuses requests that another website makes a browser
  send.

The page itself fetches nothing from elsewhere. Two things make the device ask the internet, each as sunnypilot's
own menus do: choosing a map region reads the list of regions from the map service's repository on GitHub, and
taking the SSH keys of a GitHub account reads them from GitHub.

## What it does

- **Status:** the build and its update state, the device, its network, the car it has seen, which services are
  on, the alerts shown while parked, and openpilot's processes.
- **Settings:** the device's own settings pages, drawn from the same list the device uses
  (`sunnylink/settings_ui.json`), with each setting's title, description, choices and range. Then pages for what
  that list leaves out: what the device shares with comma and with sunnylink, OwnTracks and the rsync backup, the
  last two with their settings files.
- **Models:** on the Models page, the driving model in use and the ones to choose from, by folder, with a search
  and favorites; a download as it goes, with a way to cancel it; reading the lists anew and clearing the cache.
- **Maps:** the region the offline maps are of, choosing another, downloading them again and deleting them; when
  the last download was started and how long ago. Nothing checks whether there are newer maps to have.
- **The device's functions,** on the pages where its own menus have them: restart, power off and resetting the
  calibration (Device); checking for an update, downloading and installing one, the branch updates are taken from,
  and uninstalling (Software); the SSH keys of a GitHub account (Developer); the pairing links for comma connect
  and sunnylink, and sunnylink's backup and restore of the settings (Data sharing).
- **All values:** every saved value the build knows, with its type, flags, default and what is stored now. Values
  that look like passwords or tokens are shown only when asked for, which is noted on the terminal. Any of them can
  be changed or removed by hand.
- **Logs,** for troubleshooting: what openpilot's processes report (the log openpilot keeps on the device), by
  level, by process, by words in the line and up to a time, newest first, further back when asked, and followed as
  it is written; the system journal, the same way; what openpilot prints on its console; crash reports and
  OwnTracks' troubleshooting log; and what the updater last did. Recorded drives aren't shown.
- **Light or dark:** the page follows the system's setting. The switch at the top right picks one, and the browser
  remembers it.

## Changing things

Whoever has the token can change whatever someone with SSH could. What keeps a change from being made is when
it is made, and whether the value fits:

- **A setting on a settings page** follows the rules the device's list gives it: some only while offroad, some
  not while openpilot is engaged, some only with a car that supports them or with another setting on. A setting
  that can't be changed now says why. The value has to be one the setting offers: one of its choices, or a number
  in its range and steps. The server checks all of this itself when a change arrives, whatever the page showed.
  Turning on one of the three test modes (joystick, longitudinal maneuvers, lateral maneuvers) turns the other two
  off, as on the device's own menu.
- **Everything else changes only while offroad:** the sharing switches, the settings files, and values changed by
  hand. To change them in the car, turn on Always Offroad first (Device page); that itself is refused while
  openpilot is engaged or steering.
- **Models and maps** are asked of openpilot's own model and map managers, as sunnypilot's menus ask them, and
  the managers do the downloading and checking. A model is chosen only while offroad, which is when its manager
  runs; so are maps. Neither is asked for while openpilot isn't running: nothing would carry it out. Marking a
  favorite is possible at any time.
- **The device's functions** are carried out as its menus do it: a request that openpilot's manager acts on, a
  signal to the updater, or the values the menu writes. They are offered only while offroad, and one that changes
  something asks first. Power off isn't offered while the car is on, and the update functions wait while the updater
  is busy. **Uninstall erases the device** and takes typing the word. SSH keys are replaced only by an answer from GitHub that is a list of keys:
  otherwise the ones on the device are kept. A pairing link changes nothing on the device, so it can be made at any
  time; it is shown in the browser and never printed on the terminal.
- **By hand,** only the value's type is checked: a number has to be a number. Nothing checks that openpilot can use
  the value, and the page asks before saving. Requests to the device (restart, power off, uninstall) aren't values
  to set by hand.
- **The sharing switches** take the same steps as on the device's screen: one that is turned on shares only what is
  recorded from then on. sunnylink can be turned on here only after its terms were agreed to on the device.
- **A settings file** is saved as the text it is, if it is valid TOML, and the page then says what the feature makes
  of it. A password in a file is masked: saved with the mask in place, the stored password is kept. The mask stands
  for the password only where the password goes: a file with it anywhere else isn't saved. Showing the password is
  noted on the terminal.

Every change is printed on the terminal that started CactiConfig, with the address it came from. Values that look
like passwords or tokens are left out of that line. Started from the screen, these lines go to the console of
openpilot's manager, which the Logs view shows; they aren't saved.

Looking at the logs changes nothing on the device. They are shown as they were written: a log can name the device,
its networks and addresses, and OwnTracks' troubleshooting log holds positions.

## Files

| File | What it is |
| --- | --- |
| `__main__.py` | Starts the server over SSH and prints where to open it |
| `cacticonfigd.py` | The server as started from the screen: it follows the Wi-Fi address |
| `status.py` | What that server tells the screen: whether it serves, where, and the token |
| `server.py` | The web server and its checks |
| `access.py` | The token and the sign-in |
| `settings.py` | Every saved value, as stored, and the device's settings list |
| `rules.py` | The list's rules: whether one holds now, and in words what it would take |
| `pages.py` | The settings pages as the browser gets them |
| `changes.py` | Changing a setting, from a page or by hand |
| `files.py` | The settings files of OwnTracks and the rsync backup |
| `models.py` | The driving models: the one in use, the ones to choose from, a download as it goes |
| `maps.py` | The offline maps: the region, downloading and deleting |
| `actions.py` | The device's functions: power, updates, uninstall, SSH keys, pairing, sunnylink's backups |
| `logs.py` | The logs: openpilot's own, the system journal, the console, crash reports, the updater's last result |
| `errors.py` | What the server answers a request it won't carry out |
| `device.py` | What the status page shows, and whether the device is parked, driving or engaged |
| `live.py` | The device's live messages: its readings, and whether openpilot is engaged |
| `network.py` | The Wi-Fi address |
| `../../selfdrive/ui/sunnypilot/mici/widgets/cacticonfig.py` | The switch and the link pages on the comma four's screen |
| `web/` | The page: plain HTML, CSS and JavaScript, with nothing fetched from elsewhere |
