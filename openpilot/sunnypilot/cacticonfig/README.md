# CactiConfig

CactiConfig is a web page the device serves itself. You use it to look at the device's status and change its settings from a browser on the same Wi-Fi network. Nothing goes through an outside server, because the browser talks to the device directly.

<p align="center">
  <picture>
    <source media="(prefers-color-scheme: dark)" srcset="https://raw.githubusercontent.com/gigantuar/cactipilot-assets/main/cacticonfig/status-dark.png">
    <img src="https://raw.githubusercontent.com/gigantuar/cactipilot-assets/main/cacticonfig/status-light.png" alt="CactiConfig's status page" width="900">
  </picture>
</p>

It only runs while you run it. You start it from the device's screen or over SSH, and until you do, no part of it is running.

## Starting it

### From the device's screen

On the comma four, in Device settings:

- **cacticonfig** is the switch. Its second line says what it is doing: the address it serves on, "waiting for wi-fi", "port in use" when a copy started over SSH already has the port, or "not running" if it stopped by itself (turn the switch off and on). It stays on, parked or driving, until you turn it off or the device restarts. A restart always leaves it off.
- **cacticonfig link**, next to it, can be opened while the page is being served. It shows a QR code that opens the page already signed in. Swipe to see the web address and the token if you'd rather type them.

The server follows the device's Wi-Fi address. When the device joins another network or becomes the hotspot, it serves there, and the link pages show the new address. A browser that was signed in on the old address signs in again on the new one. The token stays the same for as long as the switch is on. So when you're away from home, turn on the device's hotspot, join it with a phone and scan the code.

The switch is on the screen only. You can't turn it from sunnylink or from the page itself, and it isn't part of a settings backup.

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

Open the link, or open the address on another device and type the token. Ctrl-C stops the server. So does ending the SSH session that started it.

It takes three options:

- `--port` for another port
- `--host` for an address other than the Wi-Fi one
- `--verbose` to print every request

## Who can use it

- The server listens on the device's Wi-Fi address only.
- A new token is made each time it starts. The token is kept in memory only and ends with the server. Anyone on the network who has the token can use the page, and nobody else gets anything from the device. After five wrong tokens in a minute, signing in is held for a minute.
- When you start it from the screen, the token is shown on the screen only, to whoever can open the link pages there. It is never printed, and it isn't in the settings store. The screen reads it instead from a file in memory that only the device's own user can read.
- When the device is the hotspot, anyone who knows the hotspot's password can reach it. Set a password of your own before you use the page that way.
- The page is plain HTTP. Someone on the same network who captures its traffic can read it, so use it on a network you trust.
- It answers only requests made to its own address, and it refuses requests that another website makes a browser send.

The page itself fetches nothing from elsewhere. Two things make the device ask the internet, the same way sunnypilot's own menus do. Choosing a map region reads the list of regions from the map service's repository on GitHub. Taking the SSH keys of a GitHub account reads them from GitHub.

## What it does

- **Status.** The build and its update state, the device, its network, the car it has seen, which services are on, the alerts shown while parked, and openpilot's processes.
- **Settings.** The device's own settings pages, drawn from the same list the device uses (`sunnylink/settings_ui.json`), with each setting's title, description, choices and range. After those come pages for what that list leaves out: what the device shares with comma and with sunnylink, OwnTracks, and the rsync backup. The last two include their settings files.
- **Models.** The Models page shows the driving model in use and the ones you can choose from, by folder, with a search and favorites. It shows a download as it runs and lets you cancel it. You can also reload the lists and clear the cache.
- **Maps.** The region the offline maps cover, with ways to choose another, download them again or delete them. It shows when the last download was started and how long ago. Nothing checks whether newer maps are available.
- **The device's functions,** on the pages where its own menus have them:
  - Device: restart, power off and resetting the calibration.
  - Software: checking for an update, downloading and installing one, the branch updates are taken from, and uninstalling.
  - Developer: the SSH keys of a GitHub account.
  - Data sharing: the pairing links for comma connect and sunnylink, and sunnylink's backup and restore of the settings.
- **All values.** Every saved value the build knows, with its type, flags, default and what is stored now. Values that look like passwords or tokens are shown only when you ask, and CactiConfig notes on the terminal that you did. You can change or remove any of them by hand.
- **Logs,** for troubleshooting:
  - What openpilot's processes report (the log openpilot keeps on the device). You can filter it by level, by process, by words in the line and up to a time. It shows the newest first, goes further back when asked, and can follow the log as it is written.
  - The system journal, the same way.
  - What openpilot prints on its console.
  - Crash reports and OwnTracks' troubleshooting log.
  - What the updater last did.

  Recorded drives aren't shown.
- **Light or dark.** The page follows the system's setting. The switch at the top right picks one, and the browser remembers it.

<p align="center">
  <img src="https://raw.githubusercontent.com/gigantuar/cactipilot-assets/main/cacticonfig/settings-dark.png" alt="A settings page in CactiConfig" width="900">
</p>

## Changing things

Whoever has the token can change whatever someone with SSH could. Two things can stop a change: when it is made, and whether the value fits.

- **A setting on a settings page** follows the rules the device's list gives it. Some can change only while offroad, some not while openpilot is engaged, and some only with a car that supports them or with another setting on. A setting that can't be changed right now says why. The value has to be one the setting offers: one of its choices, or a number within its range and steps. The server checks all of this itself when a change arrives, whatever the page showed. Turning on one of the three test modes (joystick, longitudinal maneuvers, lateral maneuvers) turns the other two off, as on the device's own menu.
- **Everything else changes only while offroad.** That covers the sharing switches, the settings files and values changed by hand. To change them in the car, turn on Always Offroad first (Device page). That switch is itself refused while openpilot is engaged or steering.
- **Models and maps** are requested from openpilot's own model and map managers, the way sunnypilot's menus do it. The managers do the downloading and checking. You can choose a model only while offroad, which is when its manager runs, and the same goes for maps. Neither can be requested while openpilot isn't running, because nothing would carry the request out. You can mark a favorite at any time.
- **The device's functions** are carried out the way its menus do it: a request that openpilot's manager acts on, a signal to the updater, or the values the menu writes. They are offered only while offroad, and one that changes something asks first. Power off isn't offered while the car is on, and the update functions wait while the updater is busy. **Uninstall erases the device,** and you have to type the word to confirm. SSH keys are replaced only if GitHub answers with a list of keys. Otherwise the keys on the device are kept. A pairing link changes nothing on the device, so you can make one at any time. It is shown in the browser and never printed on the terminal.
- **By hand,** only the value's type is checked: a number has to be a number. Nothing checks that openpilot can use the value, and the page asks before saving. Requests to the device (restart, power off, uninstall) aren't values you can set by hand.
- **The sharing switches** take the same steps as on the device's screen. One that you turn on shares only what is recorded from then on. You can turn sunnylink on here only after its terms were agreed to on the device.
- **A settings file** is saved as the text it is, if it is valid TOML. The page then says what the feature makes of it. A password in a file is masked, and if you save with the mask in place, the stored password is kept. The mask stands for the password only where the password goes, so a file with the mask anywhere else isn't saved. CactiConfig notes on the terminal when the password is shown.

Every change is printed on the terminal that started CactiConfig, with the address it came from. Values that look like passwords or tokens are left out of that line. If you started it from the screen, these lines go to the console of openpilot's manager, which the Logs view shows. They aren't saved.

Looking at the logs changes nothing on the device. Logs are shown as they were written, so a log can name the device, its networks and addresses, and OwnTracks' troubleshooting log holds positions.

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
