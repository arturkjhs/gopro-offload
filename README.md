# GoPro Offload

A one-file, zero-dependency macOS tool for copying footage off a GoPro over USB.
It finds the camera on its USB network interface, talks to it through the
[Open GoPro](https://gopro.github.io/OpenGoPro/) HTTP API, and opens a local
page in your browser where you pick what to download.

No MTP, no Quik, no SD card reader, nothing to install besides Python.

![GoPro Offload: thumbnail grid grouped by day, with a download in progress](docs/screenshot.png)

## Why

GoPro discontinued Quik for desktop, and macOS has no native MTP support, so
plugging a camera into a Mac gives you nothing usable out of the box. But in
**GoPro Connect** USB mode the camera shows up as a network adapter and serves
its media over plain HTTP. This script is a small front end for that.

## Features

- Auto-detects the camera via `networksetup -listallhardwareports`; retries every 5 seconds until it appears
- Thumbnail grid grouped by shooting day, with All / New / Video / Photo filters
- Click to select, Shift-click for a range, "select day", "select new"
- Marks files that are already in the destination folder (same name and size)
- Resumable downloads: files are written as `.part` and continued with HTTP Range after an interruption or a manual stop
- Progress bar with speed and ETA for the whole queue
- Sends `keep_alive` every 5 seconds so the camera does not fall asleep mid-transfer
- Sets each downloaded file's modification time to the capture time
- Native macOS folder picker and an "Open in Finder" button
- Shows battery level and free space on the card
- Read-only towards the camera: nothing is deleted or changed on the card

## Requirements

- macOS (uses `networksetup`, `ifconfig`, `osascript` and `open`)
- Python 3.8 or newer, standard library only
- A GoPro with Open GoPro wired USB support. Tested on the HERO13 Black;
  other Open GoPro cameras (HERO9 Black and newer) should work but are untested
- A USB-C cable that carries data

## Usage

1. On the camera, set the USB connection mode to **GoPro Connect**
   (Preferences → Connections → USB Connection).
2. Connect the camera to the Mac and turn it on.
3. Run:

   ```bash
   python3 gopro_offload.py
   ```

The browser opens at `http://127.0.0.1:8765/`. Select files, press the download
button, and they land in `~/GoPro` unless you choose another folder.
Stop the script with `Ctrl+C`.

The interface is in Ukrainian.

## How it works

1. `networksetup -listallhardwareports` is scanned for a port whose name contains `HERO` or `GoPro`.
2. The Mac's address on that interface is read from `ifconfig`. The camera sits in the same /24 subnet at `.51`, for example `172.26.108.51`.
3. The script calls the Open GoPro HTTP API on port `8080`:

   | Endpoint | Purpose |
   | --- | --- |
   | `/gopro/camera/control/wired_usb?p=1` | enable wired control |
   | `/gopro/camera/state` | battery, free space, camera name |
   | `/gopro/media/list` | list of files on the card |
   | `/gopro/media/thumbnail?path=…` | thumbnails |
   | `/videos/DCIM/…` | the files themselves (supports `Range`) |
   | `/gopro/camera/keep_alive` | prevent auto power-off |

4. A small HTTP server bound to `127.0.0.1` serves the UI and a JSON API that the page uses.

## Configuration

Optional environment variables:

| Variable | Default | Meaning |
| --- | --- | --- |
| `GOPRO_IP` | auto-detect | Skip detection and use this camera address |
| `GOPRO_PORT` | `8080` | Camera HTTP API port |
| `GOPRO_UI_PORT` | `8765` | Local UI port; the next free port is used if it is taken |
| `GOPRO_DEST` | `~/GoPro` | Default destination folder |
| `GOPRO_NO_BROWSER` | unset | Set to `1` to not open the browser automatically |

Example:

```bash
GOPRO_DEST=/Volumes/Media/GoPro python3 gopro_offload.py
```

## Troubleshooting

**Camera not found.** Check that the camera is on, the USB mode is GoPro Connect
(not MTP), and the cable carries data. The camera needs a few seconds after
connecting before its interface gets an address.

**Find the address by hand.**

```bash
networksetup -listallhardwareports   # look for "HERO13 Black" and its device, e.g. en10
ifconfig en10                        # take the inet address, replace the last octet with 51
curl http://172.26.108.51:8080/gopro/camera/state
```

If `curl` answers, enter that IP in the manual field on the page or pass it as `GOPRO_IP`.

**A download stopped halfway.** Start it again. The `.part` file is continued
from where it broke off.

## Limitations

- macOS only
- Files are saved flat into one folder under their original names
- A finished download is verified by size, not by checksum
- Chaptered recordings appear as separate files, as they are stored on the card
- Grouped media (burst, time-lapse photo) has not been tested
- No deletion from the camera after copying

## License

MIT, see [LICENSE](LICENSE).

This project is not affiliated with or endorsed by GoPro, Inc. GoPro and HERO
are trademarks of GoPro, Inc.
