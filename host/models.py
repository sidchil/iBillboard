"""Rough typical maximum brightness (cd/m², SDR) by model identifier, for the starting
guess when matching brightness. Spec-sheet numbers; the panels vary, so this only gets
the sliders close and you finish by eye."""

MODELS = [  # (identifier prefix, name, nits); first match wins, so specific before general
    ("iPhone1,1", "iPhone", 400), ("iPhone1,2", "iPhone 3G", 400), ("iPhone2,1", "iPhone 3GS", 450),
    ("iPhone3,", "iPhone 4", 500), ("iPhone4,1", "iPhone 4S", 500), ("iPhone5,", "iPhone 5/5c", 500),
    ("iPhone6,", "iPhone 5s", 500), ("iPhone7,2", "iPhone 6", 500), ("iPhone7,1", "iPhone 6 Plus", 500),
    ("iPhone8,1", "iPhone 6s", 500), ("iPhone8,2", "iPhone 6s Plus", 500), ("iPhone8,4", "iPhone SE", 500),
    ("iPhone9,", "iPhone 7", 625), ("iPhone10,1", "iPhone 8", 625), ("iPhone10,4", "iPhone 8", 625),
    ("iPhone10,2", "iPhone 8 Plus", 625), ("iPhone10,5", "iPhone 8 Plus", 625), ("iPhone10,", "iPhone X", 625),
    ("iPhone12,8", "iPhone SE (2nd gen)", 625), ("iPhone14,6", "iPhone SE (3rd gen)", 625),
    ("iPhone15,4", "iPhone 15", 1000), ("iPhone15,5", "iPhone 15 Plus", 1000),
    ("iPhone16,1", "iPhone 15 Pro", 1000), ("iPhone16,2", "iPhone 15 Pro Max", 1000),
    ("iPod1,", "iPod touch", 400), ("iPod2,", "iPod touch 2", 400), ("iPod3,", "iPod touch 3", 400),
    ("iPod4,", "iPod touch 4", 380), ("iPod5,", "iPod touch 5", 450), ("iPod7,", "iPod touch 6", 500),
    ("iPod9,", "iPod touch 7", 500),
    ("iPad1,", "iPad", 400), ("iPad2,5", "iPad mini", 400), ("iPad2,", "iPad 2", 400),
    ("iPad3,", "iPad 3/4", 450), ("iPad4,4", "iPad mini 2", 450), ("iPad4,7", "iPad mini 3", 450),
    ("iPad4,", "iPad Air", 450), ("iPad5,3", "iPad Air 2", 450), ("iPad5,4", "iPad Air 2", 450),
    ("iPad5,", "iPad mini 4", 500), ("iPad16,1", "iPad mini (A17 Pro)", 500), ("iPad16,2", "iPad mini (A17 Pro)", 500),
]


def lookup(model):
    """(name, nits) for a hw.machine identifier like 'iPhone4,1', or (None, None)."""
    for prefix, name, nits in MODELS:
        if model and model.startswith(prefix):
            return name, nits
    return None, None
