# rsync backup

Copies your drives to your own server with rsync over SSH while the device is on a Wi-Fi network you
choose, typically at home, and the car is off. It copies finished segments and the boot and crash logs from
`/data/media/0/realdata/`, and never deletes anything on the server: once a file is there, it stays
when the device later deletes its own copy to make room. On the device it deletes nothing either,
unless you turn on the move (below).

## Setting it up

1. On the comma four, turn on **Settings → Device → rsync backup**. This creates
   `/data/rsyncbackup/config.toml`, and `config.example.toml` next to it, which is rewritten at every
   start so it always shows the current options; your own file is never changed. The switch's second
   line shows the status.
2. Over SSH, edit `config.toml`. Changes are picked up within five seconds. Only the network and the
   destination have to be set; the rest shows its default.

   ```toml
   wifi_network = "MyNetwork"                     # REQUIRED: the Wi-Fi network's name (SSID)
   destination = "user@server.local:/backups/comma/"  # REQUIRED: SSH user, server and absolute folder
   identity_file = "/data/rsyncbackup/id_ed25519"  # optional
   known_hosts = "/data/rsyncbackup/known_hosts"   # optional
   port = 22                                       # optional
   offroad_only = true                             # optional: copy only while the car is off
   exclude = []                                    # optional: names of files not to copy
   move = false                                    # optional: remove drives from the device once copied
   move_verify = true                              # optional, with move
   move_keep_drives = 10                           # optional, with move
   ```

3. Make a key for the device with no passphrase (`ssh-keygen -t ed25519 -N "" -f /data/rsyncbackup/id_ed25519`,
   then `chmod 600` it) and add its public key to the server account.
4. Put the server's host key in `known_hosts` (for example `ssh-keyscan -p 22 server.local`, checked
   against the server). For a port other than 22 the entry reads `[server.local]:2222`. Use the real
   host name or address: the backup doesn't read `~/.ssh/config`.

The key's and `known_hosts`' paths may use letters, digits, spaces and `. _ - / + , = @`.

The server needs rsync on the account's path, and a folder the account can write.

### Recommended: limit what the device's key can do

The key is stored on the device. On the server, restrict it to rsync writing into the backup folder,
so whoever holds it can't read the backup, delete from it, or run anything else. In the account's
`~/.ssh/authorized_keys`, start the device's line with:

```
command="rrsync -wo -no-del /backups/comma",restrict ssh-ed25519 AAAA... comma
```

`rrsync` comes with rsync 3.2.4 and later (on some systems as `/usr/share/rsync/scripts/rrsync`).
`-wo` allows writing only and `-no-del` refuses rsync's delete options. With it, `destination` names a
folder relative to that one, for example `user@server.local:/`. The key can still overwrite a file it
sends again, so keep snapshots of the backup folder on the server if that matters to you. Don't add
rrsync's `-no-overwrite` to prevent that: the server then skips every file it already has without
comparing it, so a file that differs is never put right, and with the move on a segment could leave
the device although the server's copy of it was never checked.

## While the car is on

By default the backup works only while the car is off: nothing is copied, compared or removed during a
drive. If the car is started during a copy, the copy stops, and starts over once the car is off again.
That suits a device that stays powered after the car is switched off, or one that is taken indoors.

```toml
offroad_only = false
```

With `offroad_only = false` the backup also runs while the car is on, so a drive is copied as soon as
the car reaches the network, before it is switched off. A device that loses power the moment the car
is switched off needs this setting, or it is only backed up when it is powered somewhere else on the
network.

## Leaving files out

By default everything is copied. Video is most of it: each minute of driving records about 36 MB from
each of the two road cameras, 2 MB of low-resolution video and 11 MB of logs. To copy only some files,
list their names in `exclude`; `*` and `?` are wildcards, and a name can also be a folder's, which leaves
out everything in it:

```toml
exclude = ["*.hevc", "qcamera.ts"]   # logs only: no video
```

| Name | What it is |
| --- | --- |
| `fcamera.hevc` | road camera video |
| `ecamera.hevc` | wide road camera video |
| `dcamera.hevc` | driver camera video, recorded only when recording the driver camera is turned on |
| `qcamera.ts` | small, low-resolution road camera video |
| `*.hevc` | every full-size video, including from any camera added later |
| `rlog.zst`, `qlog.zst` | the full log and the small log |

A pattern applies to the boot and crash logs too: `*.zst` would leave those out as well. A file that is
left out is treated as if it weren't there, so the arrival is backed up once everything else is.

To copy everything once, excluded files included (at home, with the device plugged in, for example),
create `/data/rsyncbackup/copy_all` over SSH. The backup removes the file itself once the status says
"up to date", and the `exclude` setting applies again. It also removes it whenever it starts, so it
can't outlive a reboot. To stop a copy-all early, remove the file.

## Moving drives to the server

By default the backup only copies, and the device deletes its oldest drives by itself when its storage
runs short. With `move = true` the backup removes a drive's files from the device once they are on the
server, which keeps the device's storage small and each later backup short:

```toml
move = true
move_verify = true      # the default
move_keep_drives = 10   # the default
```

- **What stays on the device:** the newest drive, always, and `move_keep_drives` more before it
  (10 unless you set it; 0 keeps only the newest). A drive that is being recorded stays whole. The boot
  and crash logs are copied as before and never removed.
- **When a segment is removed:** only after it was copied in a run that ended without an error, and
  then only after a second pass in which the server reads its copy again and compares it with the
  device's, file by file. A file that differs is sent again. The segment must still be on the device
  exactly as it was when that pass began. The second pass reads every file once more on both sides;
  `move_verify = false` skips it, and a copy that ended without an error is then enough.
- **With `exclude` set, nothing is removed,** since part of each drive was never copied. The exception
  is a copy-all (above): while `copy_all` exists everything is copied, and the move then acts as well.
  The status says "up to date" only when both are done.
- A segment the server didn't take ("not taken by the server") stays on the device.
- With move on, the copy also waits for the server to have each file on its disk (rsync's `--fsync`),
  so the server needs rsync 3.2.4 or later. The key's `rrsync -wo -no-del` limits stay as they are:
  the device removes its own files and asks the server to delete nothing.
- **The server then holds the only copy.** Keep snapshots or a second copy of the backup folder, and
  watch its free space. What has been removed can no longer be uploaded to comma connect or sunnylink,
  or fetched from the device.

## What it does

- It copies only over Wi-Fi on the configured network: SSH is bound to the Wi-Fi interface, so it never
  uses cellular data.
- The server's name and the SSH user stay off the device's command lines, which drive logs record with
  every running program: rsync and ssh are given the name `backup`, and `/data/rsyncbackup/ssh_config`,
  written from `config.toml` before each copy, says where it leads. The folder on the server is still
  on them.
- With `offroad_only = false`, recording carries on during a copy. rsync runs at low CPU and disk
  priority, and copies finished segments: a segment still recording is copied once it closes. The exception is an uploader that
  starts during a drive, which clears the marks that say a segment is recording: that segment is then
  copied while it grows, and once more when it is complete.
- **Arrival:** everything on the device when it reached the network, including the segment recording
  at that moment, is copied first. Once all of it is on the server, the onroad view briefly shows
  "Drive backed up through arrival" (below 10 mph and with no driving alert, like the OwnTracks
  notice). Later segments are copied quietly. The onroad view's notices can only show with
  `offroad_only = false`; otherwise the arrival is whatever is on the device once the car is off.
- Leaving the network stops the copy. Back within a minute, it carries on with the same arrival;
  later, it starts a new one.
- An interrupted file is sent again from the start on the next run; half-copied files never appear on
  the server. If power is cut before the arrival is backed up, the next run copies whatever is left on
  the device.
- If the device deletes a segment before it was copied (for example when its storage is full), that
  arrival is never announced as backed up.

## Status

The switch shows the status in brief, the part before any colon. The full text is in
`/data/rsyncbackup/status` while the backup is on. Only the brief part is saved with the device's
other settings, which are copied into every drive's logs:

- "not configured: edit …" or "config error: …" with what to fix
- "waiting for Wi-Fi: MyNetwork"
- "waiting, the car is on": until the car is switched off, unless `offroad_only = false`
- "syncing, N left": segments of the arrival still to offer to the server, which takes what it doesn't
  have yet. The count falls quickly while the server already has them
- "finishing": waiting for the segment that was recording on arrival to close
- "checking copies, N left": with move on, the second pass over the segments about to be removed from
  the device
- "up to date"
- "paused, …" with the reason: Wi-Fi lost, an rsync error (its exit code, listed in `man rsync`, then
  the message that says why, for example a refused host key or an option the server won't allow),
  files deleted on the device before they were copied, or rsync couldn't start or a file couldn't be read
- "paused, N not taken by the server: …" with rsync's message: the connection works, but the server
  couldn't store a file of N segments (a full disk or a permission on the server, usually). Everything
  else is still copied, and those are offered again every ten minutes
