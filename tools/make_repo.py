#!/usr/bin/env python3
"""Build a Cydia/APT repo from the client .deb packages, into host/repo/.

The host serves it at http://<host>:8080/repo/ ; add that URL as a source in
Cydia on a jailbroken device to install or update the iBillboard app.

Usage: python3 tools/make_repo.py   (after `make package` in clients/legacy-ios)
"""
import bz2
import glob
import gzip
import hashlib
import os
import shutil
import subprocess
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
REPO = os.path.join(ROOT, "host", "repo")
SOURCES = [os.path.join(ROOT, "clients", "legacy-ios", "packages", "*.deb")]


def control(deb):
    out = subprocess.run(["dpkg-deb", "-f", deb], check=True, capture_output=True, text=True).stdout
    return out.strip()


def main():
    debs = sorted(d for pat in SOURCES for d in glob.glob(pat))
    if not debs:
        sys.exit("no .deb found; run `make package FINALPACKAGE=1` in clients/legacy-ios first")
    # keep only the newest build of each package (Theos names them pkg_version_arch.deb)
    newest = {}
    for d in debs:
        fields = dict(l.split(": ", 1) for l in control(d).splitlines() if ": " in l)
        key = fields["Package"]
        if key not in newest or os.path.getmtime(d) > os.path.getmtime(newest[key]):
            newest[key] = d

    if os.path.isdir(REPO):
        shutil.rmtree(REPO)
    os.makedirs(os.path.join(REPO, "debs"))

    stanzas = []
    for d in newest.values():
        name = os.path.basename(d)
        dst = os.path.join(REPO, "debs", name)
        shutil.copy2(d, dst)
        data = open(dst, "rb").read()
        stanzas.append("%s\nFilename: debs/%s\nSize: %d\nMD5sum: %s\nSHA1: %s\nSHA256: %s\n" % (
            control(dst), name, len(data), hashlib.md5(data).hexdigest(),
            hashlib.sha1(data).hexdigest(), hashlib.sha256(data).hexdigest()))
        print("added", name)

    packages = "\n".join(stanzas).encode()
    open(os.path.join(REPO, "Packages"), "wb").write(packages)
    open(os.path.join(REPO, "Packages.bz2"), "wb").write(bz2.compress(packages))
    with gzip.open(os.path.join(REPO, "Packages.gz"), "wb") as f:
        f.write(packages)
    open(os.path.join(REPO, "Release"), "w").write(
        "Origin: iBillboard\nLabel: iBillboard\nSuite: stable\nVersion: 1.0\n"
        "Codename: ios\nArchitectures: iphoneos-arm\nComponents: main\n"
        "Description: iBillboard clients\n")
    print("repo ready in", REPO)


if __name__ == "__main__":
    main()
