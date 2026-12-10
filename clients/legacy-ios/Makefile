# iBillboard legacy client: jailbroken armv7 devices, iOS 4.0 - 10
# (iPhone 3GS/4/4S/5, iPod touch 4/5, iPad 1-4). Build: make package
# Xcode's linker refuses deployment targets below 4.3, so link for 4.3 and
# relabel the binary as 4.0 afterwards (see before-package below).
TARGET := iphone:clang:9.3:4.3
ARCHS := armv7
INSTALL_TARGET_PROCESSES = iBillboard

include $(THEOS)/makefiles/common.mk

APPLICATION_NAME = iBillboard
iBillboard_FILES = main.m
iBillboard_FRAMEWORKS = UIKit Foundation CoreGraphics QuartzCore
# Manual retain/release: ARC is not fully available on the oldest targets.
iBillboard_CFLAGS = -fno-objc-arc
# NSObject lives in CoreFoundation before iOS 7 and libobjc after; flat namespace finds it in either.
iBillboard_LDFLAGS = -Wl,-flat_namespace

include $(THEOS_MAKE_PATH)/application.mk

APP_BIN = $(THEOS_STAGING_DIR)/Applications/iBillboard.app/iBillboard

before-package::
	xcrun vtool -set-version-min ios 4.0 9.3 -replace -output $(APP_BIN).tmp $(APP_BIN)
	mv $(APP_BIN).tmp $(APP_BIN)
	ldid -S $(APP_BIN)
