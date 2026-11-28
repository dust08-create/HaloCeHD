#!/usr/bin/env python3
"""Read a ticket's fenced route profile from a UTF-8 file or stdin."""

import argparse
from dataclasses import asdict, dataclass
import re
import sys
from pathlib import Path


REQUIRED_FIELDS = ("sites", "files", "located", "checker", "hardware", "design")
FIELDS = REQUIRED_FIELDS + ("piece_lines",)


@dataclass(frozen=True)
class Profile:
    sites: int
    files: int
    located: bool
    checker: bool
    hardware: bool
    design: bool
    piece_lines: int | None = None

    def __post_init__(self):
        for name in FIELDS:
            value = getattr(self, name)
            if name == "piece_lines" and value is None:
                continue
            if name in ("sites", "files", "piece_lines"):
                if type(value) is not int or value < 0:
                    raise ValueError(f"{name}: expected a nonnegative integer")
            elif type(value) is not bool:
                raise ValueError(f"{name}: expected yes or no")


def parse_profile(body):
    """Require exactly one complete route block; reject typos and duplicates."""
    blocks = []
    fence = None
    route_lines = None
    for line in body.splitlines():
        match = re.fullmatch(r"\s{0,3}(`{3,}|~{3,})([^`~]*)", line)
        if fence is None:
            if match:
                fence = match[1]
                route_lines = [] if match[2].strip() == "route" else None
        elif match and match[1][0] == fence[0] and len(match[1]) >= len(fence) and not match[2].strip():
            if route_lines is not None:
                blocks.append(route_lines)
            fence = None
            route_lines = None
        elif route_lines is not None:
            route_lines.append(line)
    if route_lines is not None:
        raise ValueError("route: unclosed block")
    if len(blocks) != 1:
        raise ValueError("route: expected one fenced block with " + ", ".join(FIELDS))

    values = {}
    for line in blocks[0]:
        entry = line.split("#", 1)[0].strip()
        if not entry:
            continue
        name, colon, value = entry.partition(":")
        name = name.strip()
        if not colon:
            raise ValueError(f"{entry.split()[0]}: expected field: value")
        if name not in FIELDS:
            raise ValueError(f"{name}: unknown field")
        if name in values:
            raise ValueError(f"{name}: duplicate field")
        value = value.strip()
        if name in ("sites", "files", "piece_lines"):
            if not re.fullmatch(r"[0-9]+", value):
                raise ValueError(f"{name}: expected a nonnegative integer")
            values[name] = int(value)
        else:
            if value not in ("yes", "no"):
                raise ValueError(f"{name}: expected yes or no")
            values[name] = value == "yes"
    for name in REQUIRED_FIELDS:
        if name not in values:
            raise ValueError(f"{name}: missing field")
    return Profile(**values)


def read_profile(path="-"):
    return parse_profile(sys.stdin.read() if str(path) == "-" else Path(path).read_text(encoding="utf-8"))


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("ticket_file", nargs="?", default="-", help="default: stdin")
    args = parser.parse_args(argv)
    try:
        profile = read_profile(args.ticket_file)
    except (OSError, UnicodeError, ValueError) as error:
        parser.error(str(error))
    for name, value in asdict(profile).items():
        if value is None:
            continue
        print(f"{name}: {('yes' if value else 'no') if type(value) is bool else value}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
