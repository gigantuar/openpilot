# OwnTracks location reporting

This reports the car's position to your own MQTT broker in [OwnTracks](https://owntracks.org/) format while you drive, so the car shows up in OwnTracks next to your phones. Each report can also say what openpilot is doing: whether it is steering, the cruise state, the gear and the driving model. It can also report the curves where you had to take over because the car ran out of steering.

It's off by default. With the switch off, nothing runs and nothing is sent. It only ever sends, and the device reads nothing from the broker.

## Setting it up

1. On the comma four, turn on **Settings → Device → owntracks location** (the same switch is on sunnylink's Device page). This creates `/data/owntracks/config.toml` with `config.example.toml` next to it. The example file is rewritten at every start so it always shows the current options. Your own file is never changed. The switch's second line shows the status.
2. Edit `config.toml` over SSH, or on CactiConfig's OwnTracks page. Changes are picked up within a few seconds. A working file needs only this:

   ```toml
   [broker]
   host = "broker.example.net"
   username = "car"
   password = "..."

   [owntracks]
   user = "car"
   tid = "CR"
   ```

Nothing is sent while `host` is still `mqtt.example.com`, the placeholder the file is created with. Reports go to the topic `owntracks/<user>/<device_id>`, the same as the OwnTracks apps use.

## When it reports

| Moment | Details | Needs in `extras` |
| --- | --- | --- |
| First GPS fix of a drive | As soon as GPS has a fix, moving or not | |
| Every 100 m | Counted from the last report of any kind | |
| Every 5 minutes | If nothing else was reported. Carries `"t":"t"` | |
| Out of Park | Only if GPS has a fix by then | `op_gear` |
| Into Park | At once. Without a fix (in a garage), the last one is used if it is under 10 s old | `op_gear` |
| Steering goes on or off | At most one report a second for these three | `op_steer` |
| MADS goes on or off | The driver steering along ("overriding") doesn't count, because it changes many times a minute | `op_mads` |
| Cruise goes on or off | | `op_acc` |
| You take over because the steering ran out | See `op_limit` below | `op_limit` |
| End of drive | When the device sees the car switched off | |

You can change the distance and the interval (`displacement_m`, `interval_s`). Some cars cut the device's power as soon as they are switched off, before the end of the drive can be reported. On those cars, the report at the shift into Park shows where the car was left.

## What a report holds

These are OwnTracks' own fields, as its apps send them:

| Field | Meaning |
| --- | --- |
| `lat`, `lon` | Position |
| `tst` | Time of the fix, Unix seconds, from GPS |
| `acc`, `vac` | Horizontal and vertical accuracy, m |
| `alt` | Height above sea level, m |
| `vel` | Speed, km/h. Left out at 0 |
| `cog` | Heading in degrees. Left out below 1 m/s, and at 0 |
| `tid` | The one or two characters shown on the map |
| `conn` | The connection when the report was made: `w` Wi-Fi, `m` mobile, `o` offline |
| `m` | Always `2`, OwnTracks' "move" mode |
| `t` | `"t"` on a 5-minute report, otherwise left out |

These are the fields this feature adds. Every report carries all the ones listed in `extras`, except `op_limit`:

| Field | Meaning | Values |
| --- | --- | --- |
| `op_steer` | openpilot is steering right now | `true`, `false` |
| `op_mads` | MADS state | `"disabled"`, `"paused"`, `"enabled"`, `"softDisabling"`, `"overriding"` (on, and you are pushing on the wheel) |
| `op_acc` | Cruise is on | `true`, `false` |
| `op_set` | Cruise set speed in km/h | `97` is 60 mph, `0` none set yet. A car can remember it, so it only counts while `op_acc` is `true` |
| `op_gear` | Gear | `"park"`, `"reverse"`, `"neutral"`, `"drive"`, and whatever else the car reports |
| `op_limit` | You took over because the car ran out of steering. Only on that one report | `"takeover"` |
| `op_driveid` | The drive's name, the same as its log folders have (less the segment number) | `"000003e8--a1b2c3d4e5"` |
| `op_model` | The driving model's short name, read once per drive | |
| `op_ver` | openpilot's commit, first 7 characters | `"abc1234"` |

A field is left out while its value isn't known yet, so the first report of a drive may be missing some. `op_driveid` changes each time the car is switched off and on. It stays the same if you stop in Park with the car on.

**`op_limit`** means all of this happened:

1. openpilot was steering, above 22 mph, in a real curve (the model wanted more than 1.0 m/s² sideways).
2. Its steering command was at the maximum within the last second.
3. Your hands had been off the wheel for 2 seconds.
4. You then pushed the same way it was steering.

On a map, these reports show the curves that need more steering than the car gives. Two limits apply. It misses curves where you take the wheel before the steering reaches its maximum, and it counts any push in the same direction while the command is at its maximum, whatever your reason was.

### Examples

The positions, times and drive names here are made up.

Still in Park, GPS has just found its fix:

```json
{"_type":"location","lat":40.0001234,"lon":-100.0005678,"tst":1790000000,"tid":"CR","acc":22,"alt":800,"vac":38,"conn":"m","m":2,"op_steer":false,"op_mads":"disabled","op_acc":false,"op_set":0,"op_gear":"park","op_driveid":"000003e8--a1b2c3d4e5","op_model":"DTRV6","op_ver":"abc1234"}
```

Taking over in a curve at 35 mph:

```json
{"_type":"location","lat":40.0123456,"lon":-100.0456789,"tst":1790000600,"tid":"CR","acc":1,"alt":805,"vac":1,"vel":56,"cog":258,"conn":"m","m":2,"op_steer":true,"op_mads":"overriding","op_acc":false,"op_set":0,"op_gear":"drive","op_driveid":"000003e8--a1b2c3d4e5","op_model":"DTRV6","op_ver":"abc1234","op_limit":"takeover"}
```

Parked. Cruise is off, and 92 is only the set speed the car remembers:

```json
{"_type":"location","lat":40.0234567,"lon":-100.0789012,"tst":1790001200,"tid":"CR","acc":1,"alt":810,"vac":2,"conn":"m","m":2,"op_steer":false,"op_mads":"disabled","op_acc":false,"op_set":92,"op_gear":"park","op_driveid":"000003e8--a1b2c3d4e5","op_model":"DTRV6","op_ver":"abc1234"}
```

## Dead zones and power cuts

- Every report is written to disk first (`/data/owntracks/queue`) and removed only once the broker has confirmed it. Reports go out in order, including while parked or on the next drive, so a dead zone or a power cut loses nothing.
- Report times come from GPS, so a report sent late still lands in the right place on the track.
- While a backlog is being sent, the onroad view shows "OwnTracks syncing • N left" and then "OwnTracks caught up", below 10 mph and with no driving alert.
- The queue is capped (`max_mb`, 25 MB by default). Past that size, the oldest unsent reports are dropped.
- After a change of broker or topic, what is still queued goes to the new one.

## The config file

Anything you leave out uses its default. A setting, a section or an `extras` name that the build doesn't know is an error, and **no new reports are made until it is fixed**. The status names what to fix.

| Section | Setting | Default | What it does |
| --- | --- | --- | --- |
| (top) | `debug` | `false` | Writes `debug.log` (below) |
| `[broker]` | `host` | | **Required** |
| | `port` | `8883` | 1883 is usual without TLS |
| | `username`, `password` | | **Required,** unless you log in with a client certificate |
| | `mqtt_version` | `"3.1.1"` | Or `"5"`, where the broker can say that it refused a report |
| | `qos` | `1` | 0, 1 or 2. With 0 nothing is confirmed, so a report can be lost |
| | `retain` | `true` | The broker keeps the latest position for new viewers |
| | `keepalive` | `60` | Seconds, 5 to 3600 |
| `[tls]` | `enabled` | `true` | `false` sends the password in plain text |
| | `ca_file` | `""` | Your own CA (PEM file). Empty: the device's own certificates |
| | `client_cert`, `client_key` | `""` | A client certificate and its key (PEM files, no passphrase) |
| | `insecure` | `false` | Skips the certificate and host name checks. For testing only |
| `[owntracks]` | `user` | `"username"` | **Set this.** The topic becomes `owntracks/<user>/<device_id>` |
| | `device_id` | `"comma"` | |
| | `tid` | `"OP"` | One or two characters shown on the map |
| | `topic` | `""` | Replaces the whole topic |
| | `client_id` | `""` | Empty: `<user><device_id>` |
| `[reporting]` | `displacement_m` | `100` | Report after moving this far. 0 switches distance reports off |
| | `interval_s` | `300` | Or after this many seconds, whichever comes first |
| | `altitude` | `true` | Sends `alt` and `vac` |
| | `extras` | all | Which `op_` fields to send, and with them the moments in the first table. `[]` for none |
| `[queue]` | `max_mb` | `25` | Past this size the oldest unsent reports are dropped |

## Status

The switch's second line:

| Status | Meaning |
| --- | --- |
| `connected`, `idle` | Fine. Idle: parked with nothing to send |
| `sending, N queued` | Catching up |
| `offline, N queued` | No network, or the broker can't be reached. It keeps trying, up to 2 minutes apart |
| `waiting for the clock` | The device's clock isn't set yet. It connects once the clock agrees with GPS time, so certificate checks don't fail on the clock the device starts with |
| `not configured` | `host` is still the placeholder |
| `config error` | The config file can't be used. No new reports until it is fixed |
| `login refused` | Wrong username or password |
| `certificate error`, `TLS error` | The broker's certificate, or `ca_file` |
| `connection refused` | Wrong port, or the broker is down |
| `…, broker refused reports` | No permission for the topic (MQTT 5 only). Tried again after a minute, then up to 10 minutes apart |
| `…, N dropped (queue full)` | `max_mb` was reached |

For more detail, set `debug = true` at the top of the config file. Then read `/data/owntracks/debug.log` over SSH or in CactiConfig's Logs view. It records config loads, connection attempts, and each report with the reason it was made: `first`, `distance`, `timer`, `out of park`, `park`, `mode`, `takeover` or `end of drive`. The log is kept to 2 MB, plus one older file of the same size.

## What is kept where

- The broker's address, user name and password are only in `/data/owntracks/config.toml`. They are never in the device's saved settings, because saved settings are copied into every drive's logs, and sunnylink can read them and back them up. The status doesn't hold any setting's value either.
- The queue holds positions until the broker has confirmed them, then deletes them.
- The debug log holds positions too, but never the password. Turn it off when you're done.
- No last-will message is set on the broker, so nothing is published on the device's behalf when it goes offline.

## Using the reports

- **A drive** is every report with the same `op_driveid`, in `tst` order. It starts with its first report. GPS can find its fix late, so the true starting place is where the drive before it ended. It normally ends with a report in Park.
- **A stop on the way** is a Park report with more reports of the same drive after it.
- **To color a track by mode:** each report's `op_steer`, `op_mads` and `op_acc` hold until the next one.
- **Where the steering runs out:** the reports with `op_limit`.

With an export from the OwnTracks Recorder (`ocat --user <user> --device <device> --from <time>`, which gives a `locations` list with its times in UTC):

```sh
# drives: name, start, end, gear at the end
jq -r '[.locations[]|select(.op_driveid)]|group_by(.op_driveid)[]|sort_by(.tst)|[.[0].op_driveid,(.[0].tst|todate),(.[-1].tst|todate),.[-1].op_gear]|@tsv' export.json

# steering takeovers: time, place, mph, drive
jq -r '.locations[]|select(.op_limit=="takeover")|[(.tst|todate),.lat,.lon,((.vel//0)/1.609|round),.op_driveid]|@tsv' export.json

# the same as GeoJSON, for a map
jq '{type:"FeatureCollection",features:[.locations[]|select(.op_limit=="takeover")|{type:"Feature",geometry:{type:"Point",coordinates:[.lon,.lat]},properties:{time:(.tst|todate),mph:((.vel//0)/1.609|round),drive:.op_driveid}}]}' export.json > takeovers.geojson
```
