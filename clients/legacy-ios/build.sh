#!/bin/sh
# Builds both Cydia packages into packages/: rootful (armv7 + arm64) and rootless (arm64).
set -e
cd "$(dirname "$0")"
rm -rf .theos packages build
mkdir build
make FINALPACKAGE=1 IBB_SLICE=arm64
cp .theos/obj/arm64/iBillboard.app/iBillboard build/iBillboard-arm64
rm -rf .theos
make package FINALPACKAGE=1
rm -rf .theos
make package FINALPACKAGE=1 THEOS_PACKAGE_SCHEME=rootless
ls packages
