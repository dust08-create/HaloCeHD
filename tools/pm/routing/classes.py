"""The single ordered class table: first match wins, C3 covers overflow."""


def _automatic(profile):
    return profile.checker and not profile.hardware and not profile.design


CLASS_TABLE = (
    ("C0", "located, checker, sites <= 5, no hardware/design",
     lambda p: _automatic(p) and p.located and p.sites <= 5),
    ("C1", "located, checker, 6 <= sites <= 25, no hardware/design",
     lambda p: _automatic(p) and p.located and 6 <= p.sites <= 25),
    ("C2", "checker, not located, no hardware/design",
     lambda p: _automatic(p) and not p.located),
    ("C3", "no checker, hardware, design, or located sites > 25",
     lambda p: not _automatic(p) or (p.located and p.sites > 25)),
)
CLASSES = tuple(name for name, _, _ in CLASS_TABLE)


def classify(profile):
    return next(name for name, _, matches in CLASS_TABLE if matches(profile))
