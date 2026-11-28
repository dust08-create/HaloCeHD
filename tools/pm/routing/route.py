#!/usr/bin/env python3
"""Offline ticket routing and validated append-only result recording."""

# Cheapest first; changing prices changes this policy constant only.
COST_ORDER = ("bonsai", "codex", "haiku", "sonnet", "opus")

import argparse
import csv
from dataclasses import dataclass
from datetime import date, datetime, timezone
from decimal import Decimal, InvalidOperation
from pathlib import Path
import sys

if __package__:
    from .classes import CLASSES, classify
    from .route_profile import read_profile
else:
    from classes import CLASSES, classify
    from route_profile import read_profile


LEDGER = Path(__file__).with_name("ledger.tsv")
HEADER = ("date", "ticket", "class", "agent", "outcome", "reason", "wall_min", "tokens_k")
BONSAI_SKIP = "bonsai skipped: divide into pieces of <= 2 files / <= 800 lines"


def bonsai_eligible(profile):
    return (profile is not None and profile.files <= 2 and profile.piece_lines is not None
            and profile.piece_lines <= 800)


@dataclass(frozen=True)
class Attempt:
    date: str
    ticket: str
    class_name: str
    agent: str
    outcome: str
    reason: str
    wall_min: str = ""
    tokens_k: str = ""

    def values(self):
        return (self.date, self.ticket, self.class_name, self.agent, self.outcome,
                self.reason, self.wall_min, self.tokens_k)

    def validate(self):
        for name, value in zip(HEADER, self.values()):
            if not isinstance(value, str) or value != value.strip() or any(
                    ord(char) < 32 or ord(char) == 127 for char in value):
                raise ValueError(f"{name}: expected a single trimmed TSV field")
            if not value and name not in ("wall_min", "tokens_k"):
                raise ValueError(f"{name}: required")
        try:
            valid_date = date.fromisoformat(self.date).isoformat() == self.date
        except ValueError:
            valid_date = False
        if not valid_date:
            raise ValueError("date: expected YYYY-MM-DD")
        if self.class_name not in CLASSES:
            raise ValueError("class: expected " + ", ".join(CLASSES))
        if self.agent not in COST_ORDER:
            raise ValueError("agent: expected " + ", ".join(COST_ORDER))
        if self.outcome not in ("pass", "fail"):
            raise ValueError("outcome: expected pass or fail")
        for name in ("wall_min", "tokens_k"):
            value = getattr(self, name)
            if not value:
                continue
            try:
                number = Decimal(value)
            except InvalidOperation:
                raise ValueError(f"{name}: expected a finite nonnegative number") from None
            if not number.is_finite() or number < 0:
                raise ValueError(f"{name}: expected a finite nonnegative number")
        return self


def load_ledger(path=LEDGER):
    """Physical append order determines recency, including repeated tickets."""
    with Path(path).open(encoding="utf-8", newline="") as stream:
        reader = csv.reader(stream, delimiter="\t", strict=True)
        header = next(reader, None)
        if header is None:
            return []
        if header != list(HEADER):
            raise ValueError("ledger: invalid header")
        rows = []
        for fields in reader:
            if len(fields) != len(HEADER):
                raise ValueError(f"ledger row {reader.line_num}: expected {len(HEADER)} fields")
            try:
                rows.append(Attempt(*fields).validate())
            except ValueError as error:
                raise ValueError(f"ledger row {reader.line_num}: {error}") from error
    return rows


def append_record(attempt, path=LEDGER):
    """The only ledger writer, shared by record and historical seed creation."""
    attempt.validate()
    path = Path(path)
    exists = path.exists()
    has_content = exists and path.stat().st_size > 0
    if exists:
        load_ledger(path)  # Refuse to extend damaged evidence.
    if has_content:
        with path.open("rb") as stream:
            stream.seek(-1, 2)
            if stream.read(1) != b"\n":
                raise ValueError("ledger: missing final newline")
    with path.open("a", encoding="utf-8", newline="") as stream:
        writer = csv.writer(stream, delimiter="\t", lineterminator="\n")
        if not has_content:
            writer.writerow(HEADER)
        writer.writerow(attempt.values())


@dataclass(frozen=True)
class Stats:
    history: tuple

    @property
    def attempts(self):
        return len(self.history)

    @property
    def passes(self):
        return sum(row.outcome == "pass" for row in self.history)

    @property
    def state(self):
        if sum(row.outcome == "fail" for row in self.history[-3:]) >= 2:
            return "demoted"
        if sum(row.outcome == "pass" for row in self.history[-4:]) >= 3:
            return "proven"
        return "trial" if self.history else "untried"


def agent_stats(rows, class_name, agent):
    return Stats(tuple(row for row in rows if row.class_name == class_name and row.agent == agent))


@dataclass(frozen=True)
class Decision:
    class_name: str
    agent: str
    trial: bool
    fallback: str
    why: str
    bonsai_skipped: bool = False

    def summary(self):
        suffix = f" TRIAL fallback {self.fallback}" if self.trial else ""
        return f"{self.class_name} {self.agent}{suffix}"


def pick(class_name, rows, profile=None):
    if class_name not in CLASSES:
        raise ValueError("class: expected " + ", ".join(CLASSES))
    class_rows = [(line, row) for line, row in enumerate(rows, 2) if row.class_name == class_name]
    stats = {agent: agent_stats(rows, class_name, agent) for agent in COST_ORDER}
    agents = tuple(agent for agent in COST_ORDER if agent != "bonsai" or bonsai_eligible(profile))
    proven = [agent for agent in agents if stats[agent].state == "proven"
              and (class_name != "C3" or agent == "opus" or stats[agent].passes >= 4)]
    next_number = len(class_rows) + 1
    trial, fallback = False, ""
    if proven:
        chosen = proven[0]
        policy = "cheapest proven, not demoted"
        cheaper = agents[:agents.index(chosen)]
        candidates = [agent for agent in cheaper if stats[agent].attempts < 4
                      and stats[agent].state != "demoted"]
        if class_name != "C3" and next_number % 3 == 0 and candidates:
            fallback, chosen = chosen, candidates[0]
            trial = True
            policy = "every-third-result exploration of cheapest eligible cheaper agent"
    elif class_name == "C3":
        if stats["opus"].state == "demoted":
            raise ValueError("C3: no eligible agent; opus is demoted and no cheaper agent qualifies")
        chosen = "opus"
        policy = "C3 guard: no cheaper proven agent with four total C3 passes"
    else:
        start = "bonsai" if class_name in ("C0", "C1") else "codex"
        eligible = [agent for agent in COST_ORDER[COST_ORDER.index(start):]
                    if agent in agents and stats[agent].state != "demoted"]
        if not eligible:
            raise ValueError(f"{class_name}: no eligible agent; all bootstrap agents are demoted")
        chosen = eligible[0]
        fallbacks = [agent for agent in eligible[1:] if agent in ("sonnet", "opus")]
        fallback = fallbacks[0] if fallbacks else ""
        trial = bool(fallback)
        policy = "no proven agent; class bootstrap skipping demoted agents"
    states = ", ".join(f"{agent}={s.state} {s.passes}/{s.attempts}" for agent, s in stats.items())
    evidence = "; ".join(
        f"ledger.tsv:{line} [{row.date} {row.ticket} {row.agent} {row.outcome}: {row.reason}]"
        for line, row in class_rows) or "no rows in this class"
    why = f"next {class_name} result #{next_number}; {policy}; {states}; evidence: {evidence}"
    return Decision(class_name, chosen, trial, fallback, why, "bonsai" not in agents)


def print_table(rows):
    print("class\tagent\tattempts\tpasses\tstate")
    for class_name in CLASSES:
        for agent in COST_ORDER:
            stats = agent_stats(rows, class_name, agent)
            print(f"{class_name}\t{agent}\t{stats.attempts}\t{stats.passes}\t{stats.state}")


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    choose = commands.add_parser("pick", help="classify a ticket and explain its routing")
    choose.add_argument("ticket_file", help="UTF-8 ticket body, or - for stdin")
    commands.add_parser("table", help="show per-class per-agent proof state")
    record = commands.add_parser("record", help="append a final checked/reviewed/merged result")
    record.add_argument("ticket")
    record.add_argument("class_name")
    record.add_argument("agent")
    record.add_argument("outcome")
    record.add_argument("reason")
    record.add_argument("wall_min", nargs="?", default="")
    record.add_argument("tokens_k", nargs="?", default="")
    args = parser.parse_args(argv)
    try:
        if args.command == "pick":
            profile = read_profile(args.ticket_file)
            decision = pick(classify(profile), load_ledger(), profile)
            print(decision.summary())
            print("why: " + decision.why)
            if decision.bonsai_skipped:
                print(BONSAI_SKIP)
            if profile.located and profile.sites > 25:
                print("split recommended: located sites > 25, split into tickets of <= 25 sites (C1)")
        elif args.command == "table":
            print_table(load_ledger())
        else:
            today = datetime.now(timezone.utc).date().isoformat()
            attempt = Attempt(today, args.ticket, args.class_name, args.agent, args.outcome,
                              args.reason, args.wall_min, args.tokens_k)
            append_record(attempt)
            print(f"recorded {attempt.ticket} {attempt.class_name} {attempt.agent} {attempt.outcome}")
    except (OSError, UnicodeError, ValueError, csv.Error) as error:
        parser.error(str(error))
    return 0


if __name__ == "__main__":
    sys.exit(main())
