# iBillboard native client for jailbroken devices. Build both packages with ./build.sh
#   rootful  (iphoneos-arm):   armv7 + arm64 in one binary, iOS 4.0 and up
#   rootless (iphoneos-arm64): arm64 under /var/jb, iOS 15 and up
# armv7 uses the 9.3 SDK. Xcode's linker refuses deployment targets below 4.3, so it links
# for 4.3 and is relabelled 4.0 afterwards (see before-package below).
# arm64 uses the 16.5 SDK: the 9.3 SDK's stubs list arm64 next to the simulator
# architectures, and the current linker then takes them for simulator libraries.
ifeq ($(THEOS_PACKAGE_SCHEME),rootless)
TARGET := iphone:clang:16.5:15.0
ARCHS := arm64
else ifeq ($(IBB_SLICE),arm64)
TARGET := iphone:clang:16.5:7.0
ARCHS := arm64
else
TARGET := iphone:clang:9.3:4.3
ARCHS := armv7
endif
INSTALL_TARGET_PROCESSES = iBillboard

include $(THEOS)/makefiles/common.mk

APPLICATION_NAME = iBillboard
iBillboard_FILES = main.m
iBillboard_FRAMEWORKS = UIKit Foundation CoreGraphics QuartzCore
# Manual retain/release: ARC is not fully available on the oldest targets.
iBillboard_CFLAGS = -fno-objc-arc -Wno-deprecated-declarations
# NSObject lives in CoreFoundation before iOS 7 and libobjc after; flat namespace finds it in either.
iBillboard_LDFLAGS = -Wl,-flat_namespace

include $(THEOS_MAKE_PATH)/application.mk

APP_BIN = $(THEOS_STAGING_DIR)/Applications/iBillboard.app/iBillboard
ARM64_BIN = build/iBillboard-arm64

before-package::
ifneq ($(THEOS_PACKAGE_SCHEME),rootless)
	@test -f $(ARM64_BIN) || { echo "missing $(ARM64_BIN): build with ./build.sh"; exit 1; }
	lipo -create $(APP_BIN) $(ARM64_BIN) -output $(APP_BIN).fat
	xcrun vtool -arch armv7 -set-version-min ios 4.0 9.3 -replace -output $(APP_BIN) $(APP_BIN).fat
	rm $(APP_BIN).fat
endif
	ldid -S $(APP_BIN)
