<p align="center">
  <picture>
    <source media="(prefers-color-scheme: dark)" srcset="https://raw.githubusercontent.com/gigantuar/cactipilot-assets/main/logo/CactiPilot-white.svg">
    <img src="https://raw.githubusercontent.com/gigantuar/cactipilot-assets/main/logo/CactiPilot-gray.svg" alt="CactiPilot" width="600">
  </picture>
</p>

CactiPilot is my personal fork of [sunnypilot](https://github.com/sunnypilot/sunnypilot). It focuses on the CAN FD Hondas, and I test and tune it on my 2026 Honda Pilot with a comma four. It follows sunnypilot and changes only what those cars need. It also adds a few features of its own, mostly about where your data goes. Anything not described here is sunnypilot.

I drive it on one car. You're welcome to use it or take from it, but I haven't tried any of it on another car, or on any device other than the comma four. If your question is about sunnypilot itself, please ask sunnypilot.

## Installing

On a comma four, enter the custom software URL for the branch you want:

| Branch | Install URL | What it is |
| --- | --- | --- |
| `cp-release` | `installer.comma.ai/gigantuar/cp-release` | Built on sunnypilot's release. It moves only when I make a release, and every release gets a tag, `cp-v<sunnypilot version>-<n>` |
| `cp-staging` | `installer.comma.ai/gigantuar/cp-staging` | Built on sunnypilot's staging branch. It moves more often and isn't tagged |

Both have everything described below.

Don't install `cp-staging-next`. That's where I work, and it gets rebuilt and force-pushed. `master` is sunnypilot's. I haven't changed it and don't use it.

The fork is a short, linear list of commits on top of sunnypilot, one per feature. Each commit message says what it does and why. The car code is in [gigantuar/opendbc](https://github.com/gigantuar/opendbc).

## For CAN FD Hondas

sunnypilot already supports these cars. The changes below sit on top of that, in the car code at [gigantuar/opendbc](https://github.com/gigantuar/opendbc). I worked them out on the 2026 Pilot and that's the only car they've been driven on. Much of this builds on what [mvl-boston](https://github.com/mvl-boston/openpilot) has done for Hondas.

### With the car's own cruise

- **The LKAS button belongs to openpilot.** On these cars the camera reads the steering wheel buttons, and pressing LKAS turns on the camera's own lane keeping alongside openpilot's. openpilot now gives the camera its own copy of the buttons with the LKAS press removed, so Honda's lane keeping stays off and the button only switches MADS. The panda lets a copy through only if it matches what the car itself sent, so openpilot can't press a button you aren't pressing. The one exception is LKAS, which it may press to turn the camera's lane keeping back off.
- **Steering starts from zero.** When the power steering stops accepting commands and then accepts them again, the torque ramps in instead of arriving in one step.
- **Speed limits from the camera.** The limits the car reads from road signs are passed to sunnypilot's speed limit features as one source.
- **The dash shows whether lane keeping is on or steering.** The lane lines are dashed when it's switched on, and solid only while a steering command below the limit is being sent.

### openpilot longitudinal control on CAN FD Hondas

**Alpha, and off unless you turn it on.** The switch is offered on every CAN FD Honda and Acura. Nothing changes for the radarless Hondas.

When you turn on "alpha longitudinal" in Developer settings, openpilot controls the gas and brake and the car's adaptive cruise no longer does. On these cars the radar runs the cruise, so openpilot tells the radar to stop transmitting and sends the radar's messages itself. With the switch off, the car's own cruise handles gas and brake and none of this code runs. If you change the switch while driving, it takes effect at the next start.

Read this before you turn it on:

- **The car's own collision mitigation braking is off while the radar is silent.**
- **openpilot must not stop while it is the cruise and the car is on.** If it does, the brake module stops getting the cruise's messages. The car shows faults and has no cruise until you switch it off and on again. Unplugging the device does this, and so does a crash of openpilot.
- **Going offroad, restarting, rebooting, powering off and uninstalling hand the cruise back first.** In Park, the request waits about five seconds for the radar to return and then goes ahead. Anywhere else it's dropped, so stop and shift to Park first.
- **To get back to the car's own cruise with the car running,** shift to Park and turn "alpha longitudinal" off. The switch reads "handing back". The radar returns by itself a few seconds later (about five on the 2026 Pilot), and openpilot restarts on the car's cruise. Don't touch anything until it has. If you turn the switch on again, openpilot takes the cruise over the way it does at any start.
- **Expect dash warnings for a few seconds at each hand-back.** The cruise and lane-keeping warnings show while the radar comes back. You may see the same two warnings for a few seconds when you start the engine after a drive with longitudinal on, before the device is up.

A few more things it does:

- The dash draws its lane and the cars ahead from openpilot's driving model, because the radar that used to draw them is silent.
- The gas command is calculated from the acceleration openpilot asks for. Three values in that calculation are learned from how the car responds, and they're kept between drives.
- A silenced radar stores a fault code for every module it can no longer hear. At the next start those codes are read, written to the log and cleared. Only the radar's codes are cleared. No other module is touched.
- The panda holds openpilot's gas and brake to the same limits as the other Bosch Hondas. Of the diagnostic requests that could be sent to the radar, it allows only the ones that silence it and keep it silent, and each must match byte for byte.

## Additional features

### CactiConfig

<p align="center">
  <a href="openpilot/sunnypilot/cacticonfig/README.md">
    <picture>
      <source media="(prefers-color-scheme: dark)" srcset="https://raw.githubusercontent.com/gigantuar/cactipilot-assets/main/cacticonfig/status-dark.png">
      <img src="https://raw.githubusercontent.com/gigantuar/cactipilot-assets/main/cacticonfig/status-light.png" alt="CactiConfig's status page" width="420">
    </picture>
  </a>
</p>

CactiConfig is a web page the device serves itself. Open it in a browser on the same Wi-Fi network, or on the device's hotspot, to see the device's status and logs, change any setting, manage the driving models and offline maps, and use the device's functions, such as restarting and updating. Nothing goes through an outside server, so it works without sunnylink and without comma connect. It only runs while you have it turned on, from Device settings or over SSH, and you sign in with a new token each time. [What it does and who can use it](openpilot/sunnypilot/cacticonfig/README.md).

### OwnTracks MQTT

This reports the car's position to your own MQTT broker in [OwnTracks](https://owntracks.org/) format, so the car shows up in OwnTracks next to your phones. Reports are saved on disk through dead zones and power cuts and sent later, in order. Each report can say what openpilot is doing, and curves where you had to take over because the car ran out of steering get a report of their own. It's off by default. [How to set it up](openpilot/sunnypilot/owntracks/README.md).

### rsync backup of your drives

This copies your drives to your own server with rsync over SSH, while the device is on a Wi-Fi network you choose and the car is off. You pick which files are copied (logs only, or video too), and it can also move finished drives to the server so the device's storage stays small. It never deletes anything on the server, and you can limit the device's key on the server to writing into one folder. [How to set it up](openpilot/sunnypilot/rsyncbackup/README.md).

### Data controls

sunnypilot uploads your drives to comma, and to sunnylink too if sunnylink is on. Three switches on the device decide what leaves it:

| Switch | Where | What it covers |
| --- | --- | --- |
| comma connect | Device settings | Drive previews (the small logs and the low-resolution video) and remote access |
| firehose | Device settings | Full logs and video, the boot, crash and device logs, statistics and live data. It needs comma connect |
| sunnylink telemetry | sunnylink menu | Everything sunnylink receives except its settings: uploads, device logs, statistics, and the backup and restore of settings |

- **Each switch shares only what is recorded after you last turned it on.** Anything recorded while it was off stays on the device for good, even if you turn the switch on again later.
- All three are on in a fresh install, the same as sunnypilot. Turning one on takes a slide to confirm. Turning one off takes a tap, and it ends any live video.
- With telemetry off, sunnylink can still read and change the settings its site shows. It gets nothing else.
- sunnylink can't change the switches, and they aren't part of a settings backup. You can only set them on the device's screen or in CactiConfig, which is local.
- No file outside the log folders is ever shared, and error log lines are kept out of the drive previews.

**A build without these switches doesn't know what they held back, and it may upload it.** Before you install sunnypilot or another fork over this one, delete the drives on the device or reset it.

### Other

- **It stays on comma's AGNOS.** sunnypilot has moved its builds to its own operating system image, which is comma's with Bluetooth added and is downloaded from sunnypilot's store. This fork keeps comma's image, from comma's servers.
- **It recovers from power cuts.** Some devices, mine included, lose power the moment the car is switched off. Segment locks left behind by that are cleared at start-up, so those segments can be uploaded and deleted again. Empty files left by an interrupted build are removed before the next build, so they no longer make it fail at every start.
- **sunnylink's list of pending uploads is kept separate from comma's.** With one shared list, each service could send what was queued for the other.

The fork's own screens and switches are only in the comma four's interface. The interface for the larger devices is sunnypilot's, unchanged.

## The car code

Everything under "For CAN FD Hondas" is in [gigantuar/opendbc](https://github.com/gigantuar/opendbc), on its `cp-staging` branch. For the details, read [its commit messages](https://github.com/gigantuar/opendbc/commits/cp-staging). They say what is sent to the car and when, and what the panda allows.

Every change to the panda's safety code there has to pass opendbc's own checks: its safety tests, full line and branch coverage, MISRA, and no surviving mutants. The car code's tests run against the safety code, and every frame the car code sends has to pass it.

## sunnypilot

[sunnypilot](https://github.com/sunnypilot/sunnypilot) is a fork of comma's [openpilot](https://github.com/commaai/openpilot), an open source driver assistance system. To learn what it is, which cars it supports and how its features work, see [its documentation](https://docs.sunnypilot.ai/) and [its community forum](https://community.sunnypilot.ai/). This fork isn't sunnypilot's, and sunnypilot doesn't support it.

## Thanks

Thank you to [sunnypilot](https://github.com/sunnypilot/sunnypilot) and [comma](https://github.com/commaai/openpilot). Nearly all of this is their work. Thank you also to [mvl-boston](https://github.com/mvl-boston/openpilot), whose Honda fork showed the way for much of the CAN FD work here, longitudinal control most of all.

## Licensing

Released under the [MIT License](LICENSE), like sunnypilot and openpilot. openpilot's license notice is reproduced below, as it requires:

> openpilot is released under the MIT license. Some parts of the software are released under other licenses as specified.
>
> Any user of this software shall indemnify and hold harmless Comma.ai, Inc. and its directors, officers, employees, agents, stockholders, affiliates, subcontractors and customers from and against all allegations, claims, actions, suits, demands, damages, liabilities, obligations, losses, settlements, judgments, costs and expenses (including without limitation attorneys’ fees and costs) which arise out of, relate to or result from any use of this software by user.
>
> **THIS IS ALPHA QUALITY SOFTWARE FOR RESEARCH PURPOSES ONLY. THIS IS NOT A PRODUCT.
> YOU ARE RESPONSIBLE FOR COMPLYING WITH LOCAL LAWS AND REGULATIONS.
> NO WARRANTY EXPRESSED OR IMPLIED.**
