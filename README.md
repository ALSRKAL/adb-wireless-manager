# ADB Wireless Manager

[![CI](https://github.com/ALSRKAL/adb-wireless-manager/actions/workflows/ci.yml/badge.svg)](https://github.com/ALSRKAL/adb-wireless-manager/actions/workflows/ci.yml)
[![Platform](https://img.shields.io/badge/platform-Windows%20%7C%20Linux%20%7C%20macOS-blue)](#installation)
[![Python](https://img.shields.io/badge/python-3.9%2B-green)](requirements.txt)
[![License: MIT](https://img.shields.io/badge/license-MIT-yellow)](LICENSE)
[![Release](https://img.shields.io/github/v/release/ALSRKAL/adb-wireless-manager)](https://github.com/ALSRKAL/adb-wireless-manager/releases/latest)

[التوثيق بالعربية](README.ar.md) - [Changelog](CHANGELOG.md)

Connect to Android devices over Wi-Fi from a system-tray menu or the command
line. Handles several devices at once, keeps links alive across network drops
and reboots, and mirrors screens through scrcpy.

## Demo

![Tray menu: one row per phone, with its battery and how it is connected](docs/demo/tray.png)

One row per phone, whatever it is connected through: the Galaxy S24 Ultra is
on USB and Wi-Fi at once, the Pixel 8 on Wi-Fi, and the saved tablet that is
out of reach is being reconnected automatically. Each phone's submenu groups
Screen, Control, Capture and Device actions.

<p>
  <img src="docs/demo/pairing.png" width="49%" alt="Pairing window: readiness checklist and a scannable QR code">
  <img src="docs/demo/settings.png" width="49%" alt="Settings window, Connection tab">
</p>

**Pairing** (left) checks that the phone is ready, then shows a QR code for
*Pair device with QR code* on the phone. It pairs, connects the phone that
paired and verifies the link, with a countdown and **Try again**.
**Settings** (right) holds every option in four tabs, with validation.

![About window: version, install kind and tool versions](docs/demo/about.png)

The screenshots are rendered from the real tray code with fake phones:
`QT_QPA_PLATFORM=offscreen python3 docs/demo/render_demo.py` (Arabic copies
end in `.ar.png`).

## How it connects

Android 11 introduced Wireless debugging, a TLS service the phone advertises
over mDNS on a port that changes after every reboot and Wi-Fi toggle. The older
approach, `adb tcpip <port>`, restarts `adbd` on the phone. That restart tears
down the Wireless-debugging session and leaves the developer-options toggle
switched off.

This tool therefore picks its path per device:

| Device state | Path taken | Effect on the phone |
|--------------|------------|---------------------|
| Android 11+, already advertising over mDNS | connect to the advertised port | nothing is changed |
| Android 11+, toggle off | try to set `adb_wifi_enabled`, wait for the advert | toggle switched on when the vendor allows it |
| Android 11+, toggle on but no advert yet | wait for the advert | nothing is changed |
| Android 10 or older, or no mDNS support | `adb tcpip` fallback | `adbd` restarts, toggle restored afterwards |

Enabling the toggle from adb is best effort. `settings put global
adb_wifi_enabled 1` exits successfully even when the framework discards the
write, and several vendors do exactly that: the switch is meant to be user
controlled and Android offers no sanctioned command for it. The tool reads the
value back, and if it did not stick it says so and asks you to flip the switch
yourself rather than pretending it worked.

Disconnecting is always host-side only: `adb disconnect`, never `adb usb` and
never `adb tcpip`. Your Wireless-debugging toggle stays exactly as you left it.

### Reconnecting

An mDNS advert outlives the service it describes, so a refused advert does not
mean the device is gone. Addresses are tried in this order:

1. The address currently advertised over mDNS for that serial.
2. The address saved for it last time.
3. The fixed port (5555 by default) on every host seen above, which is where a
   device that was taken wireless through the legacy path still listens.

Every connection is verified before it is reported as successful: the tool runs
a real command round-trip and compares the hardware serial against the device
it was asked to reach, so a phone that has inherited another one's DHCP address
is refused instead of silently adopted. Addresses that refuse the connection or
cannot be routed fail immediately and the next candidate is tried, rather than
consuming the whole retry budget.

## Features

| Feature | Tray | CLI |
|---------|:----:|:---:|
| Wireless handover from a USB cable, with verification | yes | yes |
| Reconnect known devices without a cable (mDNS + saved ports) | yes | yes |
| Watch mode: healing loop for dropped links | systemd | `watch` |
| Several devices connected at the same time | yes | yes |
| One menu row per physical device, whatever it is connected through | yes | - |
| Manual pause: a device you disconnect stays offline until you reconnect it | yes | yes |
| Wireless pairing for Android 11+ by QR code or pairing code, with a readiness checklist; connects the phone that paired | yes | yes |
| Low-latency screen mirroring per device (scrcpy) | yes | - |
| UHID keyboard: PC keyboard as a physical device, mouse keeps scrcpy's free default | yes | yes |
| Input only: control the phone with the PC mouse/keyboard, nothing mirrored | yes | yes |
| Screen off per device (laptop-only control), screen on | yes | yes |
| Dual transport: USB and wireless at once, video over the fastest link | yes | yes |
| Cable pulled mid-mirror: video moves to the wireless link on its own | - | yes |
| Samsung DeX on the laptop through a virtual display (scrcpy 3.0+) | yes | yes |
| Full DeX through an HDMI capture card, with laptop mouse, keyboard and sound (Linux) | yes | yes |
| Screenshot and 30-second screen recording, saved to the desktop | yes | - |
| APK installer with a drop zone, per-file progress and a working cancel | yes | - |
| Device info: battery, storage, Android version, addresses | yes | - |
| Device aliases | yes | - |
| Environment doctor: adb, scrcpy, mDNS, network, watch service | yes | yes |
| Settings window with every option in tabs, validated | yes | - |
| Arabic (right-to-left) and English interface | yes | yes |
| Update check against GitHub releases, one-click update, About window | yes | `update` |

## Requirements

| Requirement | Required | Notes |
|-------------|:--------:|-------|
| Android device with USB debugging | yes | Developer options, USB debugging |
| `adb` (Android platform-tools) | yes | Windows: `winget install Google.PlatformTools`; Debian/Ubuntu: `sudo apt install adb`; macOS: `brew install android-platform-tools` |
| Python 3.9+ with PyQt5 | for the tray | CLI-only users can skip it |
| `adb` built with mDNS | recommended | Needed for auto-discovery and QR pairing. Distribution builds often lack it; the installer then fetches Google's platform-tools into `~/.local/share/awm/`. Check with `adb mdns check` |
| `scrcpy` | optional | Screen mirroring (2.0+ gets the full low-latency profile) |
| GNOME on Linux | optional | Tray icons need AppIndicators: `gnome-extensions enable ubuntu-appindicators@ubuntu.com` |

## Installation

Linux and macOS:

```bash
git clone https://github.com/ALSRKAL/adb-wireless-manager.git
cd adb-wireless-manager

./install.sh                 # tray autostart only
./install.sh --with-watch    # tray plus the background reconnect service
```

Windows:

```powershell
git clone https://github.com/ALSRKAL/adb-wireless-manager.git
cd adb-wireless-manager
powershell -ExecutionPolicy Bypass -File install.ps1
```

The installer checks adb, scrcpy and PyQt5, registers the tray to start with
your session, and with `--with-watch` creates a systemd user service that keeps
devices connected in the background. On Linux it also adds two app-menu
entries you can search for and pin to the dock: `ADB Wireless Manager` (the
tray) and `Samsung DeX (ADB Wireless)`. The DeX entry has no terminal, so it
runs with `--notify`: its result and any error appear as a desktop
notification. `uninstall.sh` removes both.

On Windows, `install.ps1` creates the login shortcut and a Start Menu entry
(`ADB Wireless Manager`). `uninstall.ps1` removes both shortcuts and stops the
running tray; settings and saved devices are kept.

After updating the project, restart the tray (Quit from its menu, then start
`ADB Wireless Manager` again) - a tray that is already running keeps the old
menu until it restarts.

## Usage

### First time with a device

The cable is needed once, to authorise this computer.

1. Connect over USB and accept the debugging prompt on the phone.
2. Tray menu, `Connect a device over USB`. Or from the command line:

```bash
./scripts/adbconnect.sh connect                    # Linux, macOS
powershell -File scripts\adbconnect.ps1 connect    # Windows
```

3. Unplug. The device is saved.

### Fastest: pair by QR code, no cable (Android 11+)

One scan pairs the phone, connects it, verifies the link and saves it - the
same saved entry a USB connect makes, so `watch`, `reconnect` and the tray
bring it back on their own from then on.

1. On the phone: **Developer options → Wireless debugging → Pair device with
   QR code**. The phone and this computer must be on the same Wi-Fi.
2. Show the code on the computer:
   - **Tray:** `Add a device → Scan a QR code (fastest)`.
   - **Terminal:** `./scripts/adbconnect.sh qr` - the QR is drawn right in
     the terminal (`qrencode` if installed, otherwise the Python `qrcode`
     package from `requirements.txt`).
3. Scan it. That is all: within a few seconds the phone is connected and
   listed, and a mirror opens if auto-launch is on.

How it works: the QR carries a fresh random service name and password
(`WIFI:T:ADB;S:awm-…;P:…;;`). The phone advertises that name over mDNS; the
tool pairs with that exact advert, then connects only to the connect service
of the same host - never another paired phone that happens to advertise
first - and verifies it with a real command round-trip. A phone you had
disconnected by hand is resumed, since pairing it means you want it. The
code is valid for 180 seconds; in the tray, `Try again` makes a new one.

If you prefer typing, `Wireless pairing with a code` (tray) or
`adbconnect.sh pair` (CLI) uses the six-digit code the phone shows, with the
same host matching. On Windows the QR flow is in the tray; the PowerShell CLI
has `pair`.

### After that

From the tray, click the icon. Every known device appears once, with its
current transport. Use `Reconnect all`, or open a single offline device and
choose `Reconnect now`.

The panel icon is a phone with a status badge: green with the number of
connected phones, amber while an operation runs, red when none is connected,
grey when adb is missing. The menu header sums the state up
("2 connected · 1 paused"), every phone has a status dot (green connected,
amber waiting for you, blue paused by you, grey offline) and a title with its
name, battery and link ("USB + Wi-Fi"), and every item carries its icon from
your desktop's icon theme.

The menu is laid out in fixed groups, so nothing moves between refreshes. With
the language set to Arabic the tray, its menus and every dialog switch to a
right-to-left layout:

| Part | Contents |
|------|----------|
| Devices | Online devices first, then ones waiting for you (unauthorized, offline transport), then saved offline ones - each group alphabetical |
| A device's submenu | Screen: mirror, DeX desktop, full DeX via HDMI (Linux), screen off, screen on - Control: input only, phone keyboard settings - Capture: screenshot, recording - Device: info, rename, switch to wireless (or *Resume wireless* when you paused it) or disconnect |
| Connect | Reconnect all, Add a device (USB cable, pairing code, QR), Disconnect all |
| Apps | Install APK files, APK drop zone |
| Update (only when a new release exists, shown first) | Update to vX.Y.Z and restart, What's new |
| Tools | Settings, Doctor, Open log, Check for updates, About |
| | Quit |

From the command line:

```bash
./scripts/adbconnect.sh reconnect    # mDNS discovery plus saved ports
./scripts/adbconnect.sh reconnect R5CX15D4P7P   # bring back this phone only
./scripts/adbconnect.sh watch        # healing loop
./scripts/adbconnect.sh list         # current adb devices
./scripts/adbconnect.sh disconnect   # drop wireless links on this machine
./scripts/adbconnect.sh doctor       # environment diagnostics
./scripts/adbconnect.sh pair         # Android 11+ wireless pairing
./scripts/adbconnect.sh qr           # pair by scanning a QR in the terminal
./scripts/adbconnect.sh screen-off   # mirror with the physical screen off
./scripts/adbconnect.sh screen-on    # wake the physical screen
./scripts/adbconnect.sh input        # mouse/keyboard only, no screen (toggle)
./scripts/adbconnect.sh input --otg  # same, over the USB cable, no adb needed
./scripts/adbconnect.sh dex          # Samsung DeX in a window, 1920x1080/160
./scripts/adbconnect.sh desktop 2560x1440/200   # custom size and density
./scripts/adbconnect.sh dex-hdmi     # full DeX through an HDMI capture card
./scripts/adbconnect.sh links        # each phone's USB + wireless links
./scripts/adbconnect.sh update       # bring a git clone to the newest release
./scripts/adbconnect.sh --transport wifi        # force video over Wi-Fi
```

To turn a device screen off from the tray, open its menu and choose
`Screen off (laptop only)` - mirroring continues on the laptop while the
physical touch dies on its own. `Screen on` wakes it back up.

Mirroring is tuned to stay real-time: 60 fps, a 20 ms audio buffer and a
bitrate with headroom (24 Mbps over USB, 12 over Wi-Fi). Your own flags in
`scrcpy_args` / `SCRCPY_ARGS` win over all of it.

### Dual transport - USB and wireless at once

A phone plugged in by cable keeps its wireless link: nothing is dropped. The
video goes over the link the transport policy picks, the other one stays
connected, and every launch says which one it used
(`Video over USB (...) - wireless link ... stays connected as the fallback`).
Measured on a Galaxy S24 Ultra, Wi-Fi averaged 45 ms with peaks of 122 ms
while USB stayed under 5 ms, so `auto` puts video on the cable.

| Links up | `auto` (default) | `usb` | `wifi` |
|----------|------------------|-------|--------|
| USB + wireless | USB, wireless kept as fallback | USB | wireless |
| USB only | USB | USB | error, nothing launched |
| Wireless only | wireless | error, nothing launched | wireless |
| None | error from scrcpy | error | error |

- Choose with `--transport auto|usb|wifi`, `ADBC_TRANSPORT`, `TRANSPORT=` in
  the config file, or `"transport"` in `settings.json` (tray: same key). A
  forced choice never falls back silently. `-Transport` on Windows.
- Only links that adb lists as `device` count, so an unplugged cable or an
  `offline` transport left behind by a stale mDNS advert is never picked.
- One mirror, one input session and one virtual display per physical phone:
  its USB serial and its wireless address are recognised as the same device,
  so opening a mirror again never starts a second one over the other link.
- Pulling the cable mid-mirror (CLI, Linux and macOS): scrcpy exits with its
  "device disconnected" code, and the mirror is restarted over the wireless
  link within a few seconds, with the Wi-Fi bitrate. Closing the window
  yourself never triggers this. `--no-failover` or `FAILOVER=false` turns it
  off. The tray and the Windows CLI pick the link at launch only.

### Samsung DeX on the laptop - virtual display

`adbconnect.sh desktop` (alias `dex`; tray: `DeX desktop (virtual display)`)
asks scrcpy to create a separate display on the phone with
`--new-display=WxH/DPI` and shows it in its own window. The phone's own
screen stays as it is.

On Samsung phones this is real DeX, not an imitation. On current One UI
(verified on One UI 9) DeX ships inside One UI Home (`com.honeyspace.dexservice.SecondaryLauncher`)
rather than as the old `desktoplauncher` package, and it takes over any
secondary display by itself. Verified on an SM-S928U1 with One UI 9
(Android 17), with no phone setting changed: the DeX taskbar, app drawer,
system tray and clock appear, apps run in resizable freeform windows, and
when the window closes the apps move back to the phone. Nothing needs to be
downloaded. A DeX APK from a mirror site would not help anyway: DeX is a
system component signed with Samsung's platform key, so a sideloaded copy
cannot get the privileges it needs.

The `dex` profile makes the computer side behave like DeX:

| Flag | scrcpy | Effect |
|------|--------|--------|
| `--mouse-bind=++++:bhsn` | 2.5+ | Right click reaches the phone (DeX context menus); Shift+right click = Back, Shift+middle = Home |
| `--no-vd-destroy-content` | 3.1+ | Closing the window moves the open apps to the phone instead of killing them |
| `--display-ime-policy=local` | 3.2+ | The on-screen keyboard opens on the desktop, not on the phone |

- Needs scrcpy 3.0 or newer (the release that added `--new-display`); each
  profile flag is added only when the installed scrcpy supports it, and
  `DEX_PROFILE=false` (`-DexProfile:$false` on Windows) turns the profile off.
- Size and density: `desktop 2560x1440/200`, or `--size 2560x1440 --dpi 200`,
  or `DESKTOP_SIZE` / `DESKTOP_DPI`. Accepted: 320-7680 px per side and
  72-640 dpi. 160 dpi matches the phone's own external-DeX density
  (`screen_zoom_on_external_desktop_display`).
- `HID_MODE=true` adds a real UHID keyboard, so DeX shortcuts such as
  Alt+Tab reach the phone. The low-latency profile applies as for a mirror.
- Your own `SCRCPY_ARGS` always win. Flags that cannot coexist with a virtual
  display (`--display-id`, `--no-video`, `--otg`, `--video-source=camera`)
  are reported before anything is launched.
- Other brands get whatever their launcher offers on a secondary display,
  often an empty screen: start apps with `--start-app=` in `SCRCPY_ARGS`.

#### Why it now behaves like DeX on a real monitor

A scrcpy virtual display is created in fullscreen windowing mode, so every
app opened from the DeX taskbar used to fill the whole screen - unlike DeX on
an HDMI monitor, where apps open as windows. After launch the tool now finds
the new display (`cmd display get-displays`) and switches it to freeform with
`cmd window set-display-windowing-mode -d <id> 5`. Apps opened from the DeX
taskbar then get their own resizable windows (verified on the S24 Ultra: a
960x918 window, centred). This is runtime state of that one display only -
no phone setting is changed.

The launch is also checked instead of assumed:

| Outcome | What you see |
|---------|--------------|
| DeX up, windows enabled | `DeX ready: apps open in resizable windows` |
| scrcpy failed | `The virtual display did not appear - scrcpy error: ...` with scrcpy's own first error, within about 2 s |
| Phone without DeX on virtual displays (One UI 5.1 on a Note20 tested: black display) | `No DeX on this display ...` |
| Android without the window-mode command (Android 13 tested) | a warning; apps open full screen |

#### What a virtual display cannot get from DeX

Tested on the S24 Ultra (One UI 9): window title bars with minimise /
maximise / close, running apps in the DeX taskbar and multiple desks are not
available in the window. One UI attaches its desktop window manager only to
a physical external display: a desk created for the scrcpy display is
ignored, and even with `Desktop mode on external displays` and `Desktop
experience features` turned on (and a restart) the virtual display never joins
the desktop-managed displays. This is decided by the firmware and cannot be
changed without root. Windows still float and can be moved and resized from
their edges; close an app with Back, or from the phone's recent apps.

For the complete DeX on the laptop, use what One UI does manage - a real
HDMI display - through `dex-hdmi`, below.

### Full DeX through an HDMI capture card (Linux)

The phone believes it is plugged into a monitor, so you get DeX exactly as
on one: title bars with minimise / maximise / close, running apps in the
taskbar, desks. The laptop shows that picture and sends its own mouse and
keyboard to the phone.

What you need: a USB-C to HDMI adapter (one with a USB-C charging port lets
the phone charge meanwhile), a USB HDMI capture card (MS2109 / MS2130 class
"USB Video" sticks, Elgato Cam Link and similar work as standard UVC
devices), `ffplay` (`sudo apt install ffmpeg`) and the phone connected over
wireless debugging, since its USB-C port is taken by the adapter.

```bash
./scripts/adbconnect.sh dex-hdmi                      # start; again to stop
./scripts/adbconnect.sh dex-hdmi --capture /dev/video2  # pick the card
```

Tray: `Full DeX via HDMI capture` in the device's Screen group, also a toggle.

| Part | How |
|------|-----|
| Picture | `ffplay` reads the card with no input buffering, no probing and late frames dropped; it tries MJPEG at `CAPTURE_SIZE` / `CAPTURE_FPS` (1920x1080 at 60), then the card's own format, then the card's defaults, and reports ffplay's error if all three fail |
| Mouse and keyboard | A control-only scrcpy session with a UHID mouse and keyboard - real HID devices, as with a USB hub on DeX. Click the small `AWM DeX HDMI input` pad to send them to DeX; Alt or Super gives them back to the laptop |
| Sound | That same session forwards the phone's audio, which HDMI would otherwise send to the card |
| Choosing the card | Only primary video nodes whose name looks like a capture card are picked; a webcam never is. Name one with `--capture`, `CAPTURE_DEVICE` / `ADBC_CAPTURE_DEVICE` or `capture_device` in `settings.json` |

Expect the capture card's own delay on top of the picture (typically tens of
milliseconds for MJPEG cards); the mouse and keyboard go straight to the phone
and are not delayed by it. Linux only for now: the Windows CLI and the tray on
Windows / macOS do not have this mode.

### Real keyboard (UHID)

The settings checkbox `Keyboard as a real device on the phone` turns the
mirror's keyboard into an OTG cable: scrcpy asks the phone kernel for a
virtual USB keyboard, so the phone sees a genuine keyboard - keys go to the
phone exactly like a physical one while the mirror window is focused. It
works over USB and Wi-Fi and needs scrcpy 2.4+.

The mouse keeps scrcpy's default behavior: the pointer is never captured,
stays usable across the computer, and when it is over the mirror window a
click works like a touch and a drag like a swipe - exactly like plain
scrcpy. If you want the computer mouse to act as a real device on the phone
(captured pointer, with Alt or Super to release), use Input only mode
below.

Set the phone's physical-keyboard layout to match this computer once: use
`Phone keyboard settings (for UHID)` in the device menu, press MOD+k in the
scrcpy window, or open Settings, System, Languages and input, Physical
keyboard on the phone. Note that apps which detect physical input - PUBG
Mobile among them - treat the keyboard as an external device.

From the command line: `HID_MODE=true` for the bash CLI, `-HidMode` for the
Windows CLI.

### Input only - control the phone, mirror nothing

Sometimes the screen is the thing in the way: you want the computer's mouse
and keyboard to drive the phone, with no mirror and no lag in between.
`adbconnect.sh input` - or `Input only: mouse + keyboard, no screen`
in the device menu - starts scrcpy as a bare input bridge: a real UHID mouse
and keyboard on the phone, `--no-video --no-audio`, and a small
always-on-top pad window titled `AWM input` as the only UI. The phone shows
its own screen; no video is ever drawn.

- The pad window is just a handle for input, and it is focused
  automatically on launch, so the mouse is captured right away. If the
  focus goes elsewhere, input follows the computer again - click the pad to
  re-capture.
- The mouse pointer moves to the phone as a real device pointer. Press Alt
  or Super to release it back to the computer, then the same key again (or
  a click on the pad) to re-capture.
- A few keys stay on the computer in this mode: left Alt and Super always
  release the mouse, and media keys are not supported by scrcpy - everything
  else is forwarded. Use right Alt (AltGr) if an Alt key is needed inside
  the phone.
- Keys go to the phone while the pad is focused; they go to the computer
  whenever it is not.
- Running `input` again - same command, the menu item, or your hotkey -
  stops the session and the computer owns its input again.
- With the USB cable attached you can skip adb entirely: `input --otg`
  (Windows: `-Command input -Otg`). Plain `input` works over Wi-Fi too.

#### One shortcut, on GNOME

Register the toggle once so one key combination hands the phone the mouse
and keyboard and the same one takes them back:

```bash
B=/org/gnome/settings-daemon/plugins/media-keys/custom-keybindings/awm-input/
gsettings set org.gnome.settings-daemon.plugins.media-keys.custom-keybinding:$B name 'AWM input toggle'
gsettings set org.gnome.settings-daemon.plugins.media-keys.custom-keybinding:$B command "'\"/full/path/to/scripts/adbconnect.sh\" input'"
gsettings set org.gnome.settings-daemon.plugins.media-keys.custom-keybinding:$B binding '<Control><Alt>k'
# append $B to the custom-keybindings list shown by:
gsettings get org.gnome.settings-daemon.plugins.media-keys custom-keybindings
```

### What survives what

| Event | Result |
|-------|--------|
| Network drops and returns | The tray restores the link by itself within seconds (measured: 7 s); the watch service too on Linux |
| The adb server dies (crash, laptop resume) | Everything comes back (measured: 17 s) |
| The watch service crashes or is updated | It restarts in 10 s and the adb server and every phone stay connected |
| Computer reboots | The autostarted tray and watch service reconnect at login |
| Phone reboots | Its wireless port changes; mDNS discovery finds the new one |
| Android turns wireless debugging off while the cable is in | The tray switches it back on and reconnects |
| You disconnect a device yourself (tray or CLI) | Every wireless link of it is dropped and it stays offline - even when adb re-attaches it by itself - until you reconnect it |
| You unpair on the phone | Run `pair`, or connect the cable once more |
| You pull the cable mid-mirror | The CLI moves the mirror to the wireless link; the adb wireless link was never dropped |

### Updates

New versions reach you from the GitHub releases. The tray checks at start
and every 6 hours (switch it off in Settings), or on demand with
`Check for updates`. When one exists, a notification offers *Update now* and
the menu shows `Update to vX.Y.Z and restart` first. How it updates depends
on how you installed:

| Installed as | What *Update now* does |
|--------------|------------------------|
| `git clone` (the installer's way) | Fast-forwards to the release tag, then restarts the tray. It refuses, and says why, when the copy has local edits, is on another branch or has diverged - nothing is overwritten |
| Release binary | Downloads this platform's build, checks its size and SHA-256 (when GitHub publishes one), swaps it in and restarts; a bad download leaves the old build untouched |
| Anything else | Opens the release page |

From the command line, `adbconnect.sh update` does the same for a clone.
`What's new` and [CHANGELOG.md](CHANGELOG.md) list each release's changes.

## Configuration

The tray and the CLI share `~/.config/adbconnect/settings.json`, written by the
tray's settings window. That window is grouped into **General**,
**Connection**, **Mirror and DeX**, and **HDMI capture** (Linux only), and
covers every setting below. It validates the virtual display size before
saving, warns when an scrcpy flag cannot work with a virtual display, and
offers to restart `adbwatch` after the watch interval changes. **Tools →
About** shows the version, install kind and path, and the adb/scrcpy/ffplay
versions. The bash CLI also reads `KEY=VALUE` overrides from
`~/.config/adbconnect/config`:

| Key | Default | Meaning |
|-----|---------|---------|
| `START_PORT` | 5555 | First port for the tcpip fallback |
| `MAX_RETRIES` | 3 | Connection attempts per address |
| `CONNECT_TIMEOUT` | 6 | Seconds per `adb connect` |
| `MDNS_WAIT` | 20 | Seconds to wait for an mDNS advert |
| `WATCH_INTERVAL` | 20 | Seconds between healing passes of the watch service (the tray checks every 5 s) |
| `auto_reconnect` (tray, `settings.json`) | true | Reconnect dropped links without asking; false brings back the "Reconnect now?" prompt |
| `check_updates` (tray) | true | Ask GitHub for a newer release every 6 hours and on demand |
| `show_dropzone` (tray) | false | Show the APK drop zone when the tray starts |
| `AUTO_SCRCPY` | true | Launch scrcpy after a successful connect |
| `LOW_LATENCY` | true | Mirror at 60 fps with a short audio buffer; false restores scrcpy defaults |
| `HID_MODE` | false | Mirror with a UHID keyboard (real device, like OTG; scrcpy 2.4+). The mouse keeps scrcpy's default: free pointer, click inside the window = touch |
| `SCRCPY_ARGS` | empty | Extra scrcpy flags |
| `TRANSPORT` | auto | Video link: `auto` (USB first), `usb` or `wifi` |
| `FAILOVER` | true | Move a USB mirror to the wireless link when the cable is pulled (CLI) |
| `DESKTOP_SIZE` | 1920x1080 | Virtual display size |
| `DESKTOP_DPI` | 160 | Virtual display density |
| `CAPTURE_DEVICE` | auto | HDMI capture card for `dex-hdmi`, e.g. `/dev/video2` |
| `CAPTURE_SIZE` | 1920x1080 | Capture resolution |
| `CAPTURE_FPS` | 60 | Capture frame rate |
| `DEX_PROFILE` | true | DeX-style right click, app hand-back and on-screen keyboard on the virtual display |
| `PREFER_IFACES` | wlan,wifi,eth,ap | Interface order when picking an address |
| `LANG_CODE` | auto | `ar`, `en` or `auto` |

Every key can also come from the environment as `ADBC_<KEY>`. Precedence,
highest first: command-line flags, `settings.json`, the config file, then the
environment - so a value the tray saved overrides an `ADBC_` variable.

Saved devices live in `~/.local/share/adbconnect/devices.tsv`, or
`%APPDATA%\adbconnect` on Windows. One row per device, keyed on the hardware
serial.

## Project layout

```
adb-wireless-manager/
  scripts/
    adbconnect.sh      POSIX CLI (Linux, macOS, BSD)
    adbconnect.ps1     Windows CLI (PowerShell 5+)
  tray/
    adbtray.py         Cross-platform Qt tray application
  tests/
    test_core.py       Unit tests, no device required
    check_release.py   Release gate: one version everywhere + changelog
    run_tests.sh       Static analysis plus unit tests
  .github/
    workflows/ci.yml       Tests on Linux/Windows/macOS, lint, release gate
    workflows/release.yml  Tag -> verify -> binaries -> GitHub release
    dependabot.yml         Weekly updates for actions and Python pins
  docs/demo/
    render_demo.py     Renders the README screenshots (fake phones)
  CHANGELOG.md         What changed in each release
  install.sh           Linux and macOS installer
  uninstall.sh         Linux uninstaller
  install.ps1          Windows installer
  uninstall.ps1        Windows uninstaller (both shortcuts, stops the tray)
  requirements.txt     Python dependencies
```

## Tests

```bash
./tests/run_tests.sh          # static analysis plus unit tests
LIVE=1 ./tests/run_tests.sh   # also runs live adb, service and tray checks
```

The unit tests cover the connection strategy, the device-identity merge that
keeps duplicate rows out of the menu, cache de-duplication, output parsers and
headless GUI construction. The transport policy, session matching, failover
decision, virtual-display validation and scrcpy argument building of the bash
CLI are run for real in bash (skipped where no bash 4+ exists). They also
guard rules at source level: no code path may call `adb usb`, no shipped file
may contain decorative glyphs, and every CLI message exists in both languages.

## Troubleshooting

| Symptom | Fix |
|---------|-----|
| `unauthorized` | Unlock the phone and accept the prompt |
| Wireless debugging switches itself off | Fixed in 14.0.0. The tool no longer restarts `adbd` on Android 11+, and restores the toggle when the tcpip fallback is unavoidable |
| The same phone appeared twice in the menu | Fixed in 14.0.0. Rows are merged on the hardware serial; old duplicated cache files are repaired on read |
| The tool says it could not enable wireless debugging | Your vendor blocks the setting write. Turn the switch on in Developer options; everything else works normally |
| Reconnect fails right after a phone reboot | The wireless port changed. `reconnect` picks up the new one over mDNS, provided your adb has mDNS support |
| `Nothing is listening on <address>` | The mDNS advert is stale because wireless debugging went off. The fixed port on the same host is tried next automatically |
| QR pairing or auto-discovery never sees the phone | Your adb build lacks mDNS. Verify with `adb mdns check`; the installer can fetch Google's platform-tools |
| Tray icon missing on GNOME | Enable AppIndicators, then log out and back in |
| Port already in use | Ports are probed upward from 5555 to 5699 |
| scrcpy window never opens | Install scrcpy, or set `AUTO_SCRCPY=false` |
| The mirror lags behind the phone while gaming | Since 14.2.0 the default profile caps capture at 60 fps and trims the buffers. Plug the cable and open the mirror again: it follows the USB link automatically. For very low-end machines add `--max-size=1280` to the scrcpy flags |
| UHID keyboard does nothing | Needs scrcpy 2.4+. A few vendors forbid the `uhid` kernel node; test with `scrcpy --keyboard=uhid` directly. If keys type the wrong characters, set the phone's physical-keyboard layout to match this computer |
| Input only mode does nothing | Needs scrcpy 2.4+ and a live adb link. The small `AWM input` pad must be focused for input to reach the phone - it is focused automatically on launch, and a click on it re-captures the mouse. If the pointer feels captured, press Alt or Super to release it, or run `input` again to stop the session. On a cable, `input --otg` skips adb completely |
| `desktop` says scrcpy 3.0 is needed | Update scrcpy; `scrcpy --version` must report 3.0 or newer |
| `No DeX on this display` | That One UI version does not start DeX on virtual displays (a Note20 on One UI 5.1 does not; an S24 Ultra on One UI 9 does). Use DeX over HDMI on that phone, or start apps with `--start-app=` |
| `No HDMI capture card found` | The message lists the video devices it saw. Plug the card in, or name it with `--capture /dev/videoN`; a webcam is never chosen automatically |
| `The capture card picture did not start` | The error is ffplay's own. Try `CAPTURE_SIZE=1280x720` or `CAPTURE_FPS=30` for cards that cannot do 1080p60 |
| DeX over HDMI shows the picture but the mouse does nothing | Click the small `AWM DeX HDMI input` pad once; the phone must be connected over wireless debugging |
| The DeX menu entry seems to do nothing | Its messages arrive as desktop notifications; also check `/tmp/adbconnect.log`. If a DeX window is already open for the phone, the entry says so instead of opening a second one |
| The virtual display is black or empty | Not a Samsung phone, or its launcher offers nothing on secondary displays. Add `--start-app=<package>` to `SCRCPY_ARGS`, or open an app from the phone and move it there |
| `Forced transport 'usb' is not available` | The cable is not seen as `device` by adb. Check `adb devices`, accept the USB prompt, or use `--transport auto` |
| The mirror stopped when the cable was pulled | Failover needs the wireless link to be live at that moment (`links` shows it) and is CLI-only; reopen the mirror from the tray |
| Certain keys do nothing in input mode | Left Alt and Super are reserved to release the mouse (use right Alt instead), and media keys are unsupported by scrcpy - everything else is forwarded. If nothing arrives at all, click the `AWM input` pad once |
| Screenshot comes out black | The physical screen is off - use Screen on first |

## Contributing

Run `./tests/run_tests.sh` before opening a pull request; it runs what CI
runs.

| Workflow | When | What |
|----------|------|------|
| CI | every push to `main` and every pull request | release gate, unit tests on Linux / Windows / macOS, shellcheck and bash syntax, PowerShell parse check; a newer push cancels the older run |
| Release | a `vX.Y.Z` tag | refuses a tag that does not match the version in every file, builds the tray for Windows / Linux / macOS, publishes the release with its CHANGELOG section - which is what the tray's update check sees |
| Dependabot | weekly | pull requests for GitHub Actions and Python pins |

To ship a version: set it in `scripts/adbconnect.sh`, `tray/adbtray.py` and
`scripts/adbconnect.ps1`, add its `## X.Y.Z` section to `CHANGELOG.md`, merge,
then `git tag -a vX.Y.Z -m vX.Y.Z && git push origin vX.Y.Z`.

## License

[MIT](LICENSE), Mohammed Alsrkal ([@ALSRKAL](https://github.com/ALSRKAL))
