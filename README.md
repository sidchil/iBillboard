# iBillboard

Use multiple iPhones, iPods, iPads as one big screen. Put them down however
you want, take a photo of them, and each one figures out which part of the image
to show.

Theoretically, this should work with other devices as well, but this is designed 
with older, mobile Apple devices in mind, hence the ipa format. This exists because
iOS 9(?) and earlier seem to not allow webpages to keep the screen awake.

Goal is iOS 3 through current. So far it's been run on two iPhone 4S (iOS 5.1.1),
iPhone 5 (iOS 13), iOS/iPadOS 27 devices, and a few others.

## How it works

The host is a Python server on any computer on the same Wi-Fi. Each device opens
the host's page and shows a unique ArUco marker. You take one photo of all of
them and upload it on the admin page. The host finds the markers, works out where
every screen is (including rotation, bezels, and different screen sizes), and
sends each device its slice of the image.

## Running it

```sh
python3 -m venv .venv
.venv/bin/pip install -r requirements.txt
.venv/bin/python host/server.py
```

The server prints two URLs:

- `http://<host-ip>:8080/` goes on each display device. Add it to the home screen
  for fullscreen and set Auto-Lock to Never.
- `http://<host-ip>:8080/admin` goes on the phone taking the photo.

Old devices need 2.4 GHz WPA2 Wi-Fi, and plain http since iOS 3-6 can't do
modern TLS. If a device doesn't get found in the photo, get closer or cut the glare.

## Native app (jailbroken, armv7, iOS 4-10)

`clients/legacy-ios` is a small app that shows the same page fullscreen, keeps the
screen on, and finds the host over Bonjour. Hold two fingers for 2 seconds to get
its setup screen.

```sh
cd clients/legacy-ios
make package FINALPACKAGE=1
```

Install it from Cydia: either the public repo at `http://cydia.s1dc.net/`, or the
host itself after running `tools/make_repo.py` (add `http://<host-ip>:8080/repo/`
as a source).

Xcode's linker won't go below iOS 4.3, so the Makefile builds for 4.3 and then
marks the binary as 4.0. The iPhone 3G (armv6) isn't built yet.

## Tests

```sh
.venv/bin/python tests/test_synthetic.py out/
```

Fakes a photo of 8 devices at an angle with blur and noise and checks the solved
layout against the real one. Worst case is about 0.2 mm off.

## Files

```
host/calib.py      markers, detection, layout solver
host/render.py     per-device frames, test pattern
host/server.py     the host
host/web/          device page (old-Safari-safe JS) and admin page
clients/legacy-ios native app for jailbroken devices
tools/make_repo.py builds a local Cydia repo
tests/             synthetic test
```

## To do

- Synced video: cut a separate H.264 file per device with ffmpeg, sync clocks,
  start together
- armv6 build for the iPhone 3G
- Modern app (arm64, iOS 12+)
- Save the layout so a host restart doesn't need a new photo
- Live streaming
