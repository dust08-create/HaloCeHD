"""Offline policy boundaries and CLI/ledger integration tests."""

import csv
REFCHECK_FIXTURES = {"ticket.md", "missing.md"}  # temp ticket files the CLI tests write or expect missing
from dataclasses import replace
import itertools
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))
from tools.pm.routing import classes, route, route_profile


HERE = ROOT / "tools" / "pm" / "routing"
VALID = dict(sites="5", files="1", located="yes", checker="yes", hardware="no", design="no")


def body(**changes):
    fields = dict(VALID, **changes)
    return "Ticket prose\n```route\n" + "\n".join(f"{k}: {v}" for k, v in fields.items()) + "\n```\n"


def attempt(agent="bonsai", class_name="C0", outcome="pass", ticket="#test", **changes):
    values = dict(date="2026-11-26", ticket=ticket, class_name=class_name,
                  agent=agent, outcome=outcome, reason="checked, reviewed, merged without rework")
    return route.Attempt(**dict(values, **changes))


def history(outcomes, agent="bonsai", class_name="C0"):
    return [attempt(agent, class_name, "pass" if outcome == "P" else "fail", f"#{i}")
            for i, outcome in enumerate(outcomes, 1)]


def pick_small_piece(class_name, rows):
    # Existing proof/cadence tests use a piece satisfying the Bonsai context rule.
    profile = route_profile.Profile(5, 2, True, True, False, False, piece_lines=800)
    return route.pick(class_name, rows, profile)


class ProfileTests(unittest.TestCase):
    def test_piece_lines_optional_and_nonnegative_integer(self):
        self.assertIsNone(route_profile.parse_profile(body()).piece_lines)
        for value in ("0", "800", "801"):
            self.assertEqual(route_profile.parse_profile(body(piece_lines=value)).piece_lines, int(value))
        for value in ("-1", "1.5", "unknown", "", "+2"):
            with self.subTest(value=value), self.assertRaisesRegex(ValueError, "piece_lines"):
                route_profile.parse_profile(body(piece_lines=value))
        for value in (True, -1, 1.5):
            with self.subTest(value=value), self.assertRaisesRegex(ValueError, "piece_lines"):
                replace(route_profile.parse_profile(body()), piece_lines=value)
        with self.assertRaisesRegex(ValueError, "piece_lines: duplicate"):
            route_profile.parse_profile(body(piece_lines="1\npiece_lines: 2"))

    def test_valid_comments_and_prose(self):
        parsed = route_profile.parse_profile(body(sites="5 # estimate", files="2 # context"))
        self.assertEqual(parsed, route_profile.Profile(5, 2, True, True, False, False))

    def test_every_missing_field_names_it(self):
        for name in VALID:
            with self.subTest(name=name):
                text = body().replace(f"{name}: {VALID[name]}\n", "")
                with self.assertRaisesRegex(ValueError, name):
                    route_profile.parse_profile(text)

    def test_every_malformed_field_names_it(self):
        bad = {"sites": ("-1", "1.5", "NaN", "", "many", "+2"),
               "files": ("-1", "1.5", "", "one"),
               **{name: ("true", "YES", "1", "", "maybe") for name in VALID if name not in ("sites", "files")}}
        for name, values in bad.items():
            for value in values:
                with self.subTest(name=name, value=value):
                    with self.assertRaisesRegex(ValueError, name):
                        route_profile.parse_profile(body(**{name: value}))

    def test_malformed_syntax_duplicate_and_unknown_fields(self):
        for text, name in ((body().replace("sites: 5", "sites 5"), "sites"),
                           (body().replace("sites: 5", "sites: 5\nsites: 2"), "sites"),
                           (body().replace("sites: 5", "sitez: 5"), "sitez")):
            with self.subTest(text=text), self.assertRaisesRegex(ValueError, name):
                route_profile.parse_profile(text)

    def test_requires_one_closed_route_block(self):
        for text in ("no profile", body() + body(), body().rsplit("```", 1)[0],
                     body().replace("```route", "```python")):
            with self.subTest(text=text), self.assertRaisesRegex(ValueError, "route"):
                route_profile.parse_profile(text)

    def test_unrelated_fence_does_not_supply_fields(self):
        text = "````text\n" + body() + "````\n" + body(sites="6")
        self.assertEqual(route_profile.parse_profile(text).sites, 6)

    def test_tilde_fences_crlf_indentation_and_blank_comments(self):
        text = body().replace("```", "~~~").replace("sites:", "# note\n\nsites:")
        text = "\r\n".join("  " + line for line in text.splitlines())
        self.assertEqual(route_profile.parse_profile(text).sites, 5)

    def test_direct_profile_values_are_validated(self):
        for name, value in (("sites", -1), ("sites", True), ("files", 1.5), ("located", "yes")):
            with self.subTest(name=name, value=value), self.assertRaisesRegex(ValueError, name):
                replace(route_profile.parse_profile(body()), **{name: value})


class ClassTests(unittest.TestCase):
    def test_every_threshold_and_flag_combination_matches_exactly_once(self):
        for sites, located, checker, hardware, design in itertools.product(
                (0, 1, 4, 5, 6, 24, 25, 26, 57), (False, True), (False, True), (False, True), (False, True)):
            with self.subTest(sites=sites, located=located, checker=checker, hardware=hardware, design=design):
                p = route_profile.Profile(sites, 1, located, checker, hardware, design)
                if hardware or design or not checker:
                    expected = "C3"
                elif not located:
                    expected = "C2"
                elif sites <= 5:
                    expected = "C0"
                elif sites <= 25:
                    expected = "C1"
                else:
                    expected = "C3"
                matches = [name for name, _, predicate in classes.CLASS_TABLE if predicate(p)]
                self.assertEqual(matches, [expected])
                self.assertEqual(classes.classify(p), expected)

    def test_file_count_is_not_a_threshold(self):
        for files in (0, 1, 5, 25, 26, 1000):
            self.assertEqual(classes.classify(route_profile.Profile(5, files, True, True, False, False)), "C0")


class ProofTests(unittest.TestCase):
    def test_untried_and_trial_states(self):
        self.assertEqual(route.agent_stats([], "C0", "bonsai").state, "untried")
        for outcomes in ("P", "F", "PP", "PF", "PPF", "FPFP"):
            with self.subTest(outcomes=outcomes):
                self.assertEqual(route.agent_stats(history(outcomes), "C0", "bonsai").state, "trial")

    def test_three_of_last_four_passes_proves(self):
        for outcomes in ("PPP", "FPPP", "PFPP", "PPFP", "PPPF", "FFPPP"):
            with self.subTest(outcomes=outcomes):
                self.assertEqual(route.agent_stats(history(outcomes), "C0", "bonsai").state, "proven")

    def test_old_passes_do_not_prove(self):
        stats = route.agent_stats(history("PPPFFPP"), "C0", "bonsai")
        self.assertEqual(stats.state, "trial")
        self.assertEqual((stats.attempts, stats.passes), (7, 5))

    def test_two_failures_demote_even_with_only_two_attempts(self):
        for outcomes in ("FF", "FFP", "FPF", "PFF", "PPPPPFF"):
            with self.subTest(outcomes=outcomes):
                self.assertEqual(route.agent_stats(history(outcomes), "C0", "bonsai").state, "demoted")

    def test_recent_successes_recover_from_demotion(self):
        self.assertEqual(route.agent_stats(history("FFPPP"), "C0", "bonsai").state, "proven")

    def test_history_is_per_agent_and_class_in_append_order(self):
        rows = history("PP", "codex") + history("PPPP", "bonsai", "C2") + history("FF", "sonnet")
        rows.append(attempt("codex", date="2026-01-01"))
        stats = route.agent_stats(rows, "C0", "codex")
        self.assertEqual((stats.attempts, stats.passes, stats.state), (3, 3, "proven"))


class PickTests(unittest.TestCase):
    def test_seeded_picks_and_cited_evidence(self):
        rows = route.load_ledger()
        self.assertEqual(len(rows), 13)
        self.assertEqual((rows[1].ticket, rows[2].ticket), ("#44", "#44"))
        for class_name, agent in (("C0", "bonsai"), ("C2", "codex")):
            decision = pick_small_piece(class_name, rows)
            self.assertEqual((decision.agent, decision.trial, decision.fallback), (agent, True, "sonnet"))
            self.assertIn("ledger.tsv:", decision.why)
        self.assertIn("bonsai=demoted 0/4", pick_small_piece("C2", rows).why)
        self.assertIn("ledger.tsv:4", pick_small_piece("C2", rows).why)

    def test_empty_ledger_bootstrap_for_all_classes(self):
        for class_name, agent in (("C0", "bonsai"), ("C1", "bonsai"), ("C2", "codex"), ("C3", "opus")):
            with self.subTest(class_name=class_name):
                result = pick_small_piece(class_name, [])
                self.assertEqual(result.agent, agent)
                self.assertEqual(result.trial, class_name != "C3")
                self.assertEqual(result.fallback, "sonnet" if result.trial else "")
                self.assertIn("no rows in this class", result.why)

    def test_cheapest_proven_pick(self):
        rows = history("PPP", "opus") + history("PPP", "haiku") + history("PPP", "codex")
        self.assertEqual(pick_small_piece("C0", rows).agent, "codex")
        self.assertFalse(pick_small_piece("C0", rows).trial)

    def test_bootstrap_skips_demoted_agents_in_cost_order(self):
        for class_name, start in (("C0", "bonsai"), ("C1", "bonsai"), ("C2", "codex")):
            rows = []
            agents = route.COST_ORDER[route.COST_ORDER.index(start):]
            for expected in agents:
                with self.subTest(class_name=class_name, expected=expected):
                    result = pick_small_piece(class_name, rows)
                    self.assertEqual(result.agent, expected)
                    self.assertNotEqual(route.agent_stats(rows, class_name, result.agent).state, "demoted")
                    if result.fallback:
                        self.assertNotEqual(result.agent, result.fallback)
                        self.assertNotEqual(route.agent_stats(rows, class_name, result.fallback).state, "demoted")
                    rows += history("FF", expected, class_name)
            with self.assertRaisesRegex(ValueError, "no eligible agent"):
                pick_small_piece(class_name, rows)

    def test_bootstrap_fallback_skips_demoted_sonnet_and_opus(self):
        for demoted, expected in ((("sonnet",), "opus"), (("opus",), "sonnet"),
                                 (("sonnet", "opus"), "")):
            rows = [row for agent in demoted for row in history("FF", agent)]
            with self.subTest(demoted=demoted):
                result = pick_small_piece("C0", rows)
                self.assertEqual(result.agent, "bonsai")
                self.assertEqual(result.fallback, expected)
                self.assertEqual(result.trial, bool(expected))

    def test_c3_demotion_does_not_bypass_guard(self):
        rows = history("FF", "opus", "C3") + history("PPP", "codex", "C3")
        with self.assertRaisesRegex(ValueError, "opus is demoted"):
            pick_small_piece("C3", rows)
        rows += history("P", "codex", "C3")
        self.assertEqual(pick_small_piece("C3", rows).agent, "codex")

    def test_demotion_excludes_formerly_proven_agent(self):
        rows = history("PPPFF") + history("PPP", "sonnet")
        result = pick_small_piece("C0", rows)  # Ninth result is exploration, but Bonsai is demoted.
        self.assertEqual((result.agent, result.trial, result.fallback), ("codex", True, "sonnet"))

    def test_exploration_every_third_result_and_fallback(self):
        rows = history("PPP", "sonnet")
        self.assertEqual(pick_small_piece("C0", rows).agent, "sonnet")  # next 4
        rows += history("F", "haiku")
        self.assertEqual(pick_small_piece("C0", rows).agent, "sonnet")  # next 5
        rows += history("F", "haiku")
        result = pick_small_piece("C0", rows)  # next 6
        self.assertEqual((result.agent, result.trial, result.fallback), ("bonsai", True, "sonnet"))
        self.assertEqual(pick_small_piece("C0", rows), result)  # pick does not consume a result

    def test_other_classes_do_not_advance_exploration(self):
        rows = history("PPP", "sonnet") + history("PP", "bonsai", "C2")
        self.assertEqual(pick_small_piece("C0", rows).agent, "sonnet")

    def test_repeated_ticket_attempts_advance_exploration(self):
        rows = history("PPP", "sonnet") + [attempt("haiku", outcome="fail", ticket="#same")] * 2
        self.assertTrue(pick_small_piece("C0", rows).trial)

    def test_four_attempt_limit_excludes_cheaper_trial(self):
        rows = history("FPFP") + history("PPP", "sonnet") + history("P", "opus")
        self.assertEqual(pick_small_piece("C0", rows).agent, "codex")  # next 9, Bonsai exhausted

    def test_no_eligible_cheaper_trial_keeps_proven_pick(self):
        rows = history("FF") + history("PPP", "codex")
        result = pick_small_piece("C0", rows)
        self.assertEqual((result.agent, result.trial), ("codex", False))

    def test_no_exploration_when_cheapest_agent_is_proven(self):
        rows = history("PPP") + history("PP", "sonnet")
        result = pick_small_piece("C0", rows)
        self.assertEqual((result.agent, result.trial), ("bonsai", False))

    def test_c3_four_total_passes_required_in_addition_to_current_proof(self):
        rows = history("PPP", "bonsai", "C3")
        self.assertEqual(pick_small_piece("C3", rows).agent, "opus")
        rows += history("P", "bonsai", "C3")
        self.assertEqual(pick_small_piece("C3", rows).agent, "bonsai")
        rows += history("FF", "bonsai", "C3")
        self.assertEqual(pick_small_piece("C3", rows).agent, "opus")

    def test_c3_never_explores_lower_on_third_result(self):
        rows = history("PPPPP", "opus", "C3")
        result = pick_small_piece("C3", rows)
        self.assertEqual((result.agent, result.trial), ("opus", False))

    def test_c3_cheapest_qualified_agent_and_no_exploration(self):
        rows = history("PPPP", "codex", "C3") + history("PPPP", "sonnet", "C3")
        result = pick_small_piece("C3", rows)  # ninth result would normally trial Bonsai
        self.assertEqual((result.agent, result.trial), ("codex", False))

    def test_invalid_class_refused(self):
        with self.assertRaisesRegex(ValueError, "class"):
            pick_small_piece("C4", [])


class PieceRoutingTests(unittest.TestCase):
    def test_bonsai_size_rule_applies_to_every_selection_path(self):
        for class_name, rows in (
                ("C0", []), ("C1", []),  # bootstrap
                ("C0", history("PPP")),  # proven
                ("C0", history("PPPPP", "sonnet")),  # every-third exploration
                ("C3", history("PPPP", "bonsai", "C3"))):
            for files, lines, eligible in ((1, 0, True), (2, 800, True), (3, 800, False),
                                           (2, None, False), (2, 801, False)):
                with self.subTest(class_name=class_name, rows=len(rows), files=files, lines=lines):
                    profile = route_profile.Profile(5, files, True, True, False, False, lines)
                    decision = route.pick(class_name, rows, profile)
                    self.assertEqual(decision.agent == "bonsai", eligible)
                    self.assertEqual(decision.bonsai_skipped, not eligible)
                    self.assertNotEqual(decision.fallback, "bonsai")

    def test_absent_profile_cannot_bootstrap_bonsai(self):
        self.assertEqual(route.pick("C0", []).agent, "codex")
        self.assertTrue(route.pick("C0", []).bonsai_skipped)


class LedgerTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.path = Path(self.temp.name) / "ledger.tsv"

    def test_empty_and_header_only_ledgers_are_equivalent(self):
        for initial in (b"", ("\t".join(route.HEADER) + "\n").encode()):
            with self.subTest(initial=initial):
                self.path.write_bytes(initial)
                self.assertEqual(route.load_ledger(self.path), [])
                self.assertEqual(self.path.read_bytes(), initial)
                row = attempt()
                route.append_record(row, self.path)
                self.assertEqual(route.load_ledger(self.path), [row])
                self.assertEqual(len(self.path.read_bytes().splitlines()), 2)
                self.assertEqual(self.path.read_text().splitlines()[0], "\t".join(route.HEADER))

    def test_wrong_header_is_refused_on_read_and_append(self):
        for initial in (b"wrong header\n", b"\n", b"date\tticket\tclass\tagent\toutcome\treason\ttokens_k\twall_min\n"):
            with self.subTest(initial=initial):
                self.path.write_bytes(initial)
                with self.assertRaisesRegex(ValueError, "invalid header"):
                    route.load_ledger(self.path)
                with self.assertRaisesRegex(ValueError, "invalid header"):
                    route.append_record(attempt(), self.path)
                self.assertEqual(self.path.read_bytes(), initial)

    def test_append_round_trip_header_and_existing_bytes(self):
        row = attempt(reason='review said "approved"', wall_min="0", tokens_k="2.5")
        route.append_record(row, self.path)
        before = self.path.read_bytes()
        second = attempt(outcome="fail", reason="review rejected")
        route.append_record(second, self.path)
        self.assertTrue(self.path.read_bytes().startswith(before))
        self.assertEqual(route.load_ledger(self.path), [row, second])
        self.assertEqual(before.splitlines()[0].decode().split("\t"), list(route.HEADER))

    def test_rejects_invalid_records_without_mutation(self):
        route.append_record(attempt(), self.path)
        before = self.path.read_bytes()
        cases = (("date", "2026-02-30"), ("date", "20261126"), ("ticket", ""),
                 ("class_name", "C9"), ("agent", "qwen"), ("outcome", "partial"),
                 ("reason", ""), ("reason", " \t"), ("reason", "two\nrows"),
                 ("ticket", "#9\tC3"), ("reason", "nul\x00"), ("reason", " padded "),
                 ("wall_min", "-1"), ("tokens_k", "-0.5"), ("wall_min", "nan"),
                 ("tokens_k", "Infinity"), ("wall_min", "many"))
        for name, value in cases:
            with self.subTest(name=name, value=value):
                with self.assertRaisesRegex(ValueError, "class" if name == "class_name" else name):
                    route.append_record(replace(attempt(), **{name: value}), self.path)
                self.assertEqual(self.path.read_bytes(), before)

    def test_invalid_first_record_does_not_create_ledger(self):
        with self.assertRaises(ValueError):
            route.append_record(attempt(outcome="skip"), self.path)
        self.assertFalse(self.path.exists())

    def test_corrupt_existing_ledger_is_not_extended(self):
        for text in ("wrong header\n", "\t".join(route.HEADER) + "\nshort\trow\n",
                     "\t".join(route.HEADER) + "\n" + "\t".join(attempt(outcome="unknown").values()) + "\n",
                     "\t".join(route.HEADER), "\t".join(route.HEADER) + '\n"unclosed\n'):
            with self.subTest(text=text):
                self.path.write_text(text, encoding="utf-8")
                before = self.path.read_bytes()
                with self.assertRaises((ValueError, csv.Error)):
                    route.append_record(attempt(), self.path)
                self.assertEqual(self.path.read_bytes(), before)


class CLITests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.directory = Path(self.temp.name)
        for name in ("route.py", "route_profile.py", "classes.py", "ledger.tsv"):
            shutil.copyfile(HERE / name, self.directory / name)
        self.ledger = self.directory / "ledger.tsv"

    def run_cli(self, *args, script="route.py", stdin=None):
        return subprocess.run([sys.executable, "-B", str(self.directory / script), *args],
                              input=stdin, capture_output=True, text=True, cwd=self.directory)

    def test_bonsai_skip_message_for_large_or_unknown_piece(self):
        for changes, expected in ((dict(files="2", piece_lines="800"), "bonsai"),
                                  (dict(files="3", piece_lines="800"), "codex"),
                                  (dict(files="2"), "codex"),
                                  (dict(files="2", piece_lines="801"), "codex")):
            with self.subTest(changes=changes):
                result = self.run_cli("pick", "-", stdin=body(**changes))
                self.assertEqual(result.returncode, 0, result.stderr)
                self.assertEqual(result.stdout.splitlines()[0], f"C0 {expected} TRIAL fallback sonnet")
                self.assertEqual(route.BONSAI_SKIP in result.stdout.splitlines(), expected != "bonsai")

    def test_pick_file_and_stdin_are_read_only_and_two_lines(self):
        ticket = self.directory / "ticket.md"
        ticket.write_text(body(piece_lines="800"), encoding="utf-8")
        before = self.ledger.read_bytes()
        for source, stdin in ((str(ticket), None), ("-", body(piece_lines="800"))):
            result = self.run_cli("pick", source, stdin=stdin)
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertEqual(result.stdout.splitlines()[0], "C0 bonsai TRIAL fallback sonnet")
            self.assertEqual(len(result.stdout.splitlines()), 2)
            self.assertIn("ledger.tsv:2", result.stdout)
        self.assertEqual(self.ledger.read_bytes(), before)

    def test_profile_cli_file_and_default_stdin(self):
        ticket = self.directory / "ticket.md"
        ticket.write_text(body(files="3"), encoding="utf-8")
        for args, stdin in (((str(ticket),), None), ((), body(files="3"))):
            result = self.run_cli(*args, script="route_profile.py", stdin=stdin)
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertIn("files: 3", result.stdout)

    def test_routing_directory_does_not_shadow_standard_library_profile(self):
        result = subprocess.run([sys.executable, "-B", "-c", "import cProfile"],
                                capture_output=True, text=True, cwd=self.directory)
        self.assertEqual(result.returncode, 0, result.stderr)

    def test_located_overflow_stays_c3_and_recommends_split(self):
        message = "split recommended: located sites > 25, split into tickets of <= 25 sites (C1)"
        for changes, expected_class, split in (
                (dict(sites="25"), "C1", False),
                (dict(sites="26"), "C3", True),
                (dict(sites="57", hardware="yes"), "C3", True),
                (dict(sites="26", located="no"), "C2", False)):
            with self.subTest(changes=changes):
                result = self.run_cli("pick", "-", stdin=body(piece_lines="800", **changes))
                self.assertEqual(result.returncode, 0, result.stderr)
                lines = result.stdout.splitlines()
                self.assertEqual(lines[0].split()[0], expected_class)
                self.assertEqual(message in lines, split)
                self.assertEqual(len(lines), 3 if split else 2)

    def test_pick_output_never_names_demoted_bootstrap_or_fallback(self):
        for class_name, agent, expected, ticket_body in (
                ("C0", "bonsai", "codex", body(piece_lines="800")),
                ("C2", "codex", "haiku", body(located="no", piece_lines="800"))):
            with self.subTest(class_name=class_name):
                self.ledger.unlink()
                for row in history("FF", agent, class_name) + history("FF", "sonnet", class_name):
                    route.append_record(row, self.ledger)
                result = self.run_cli("pick", "-", stdin=ticket_body)
                self.assertEqual(result.returncode, 0, result.stderr)
                self.assertEqual(result.stdout.splitlines()[0],
                                 f"{class_name} {expected} TRIAL fallback opus")

    def test_record_command_validates_and_appends_final_result(self):
        before = self.ledger.read_bytes()
        result = self.run_cli("record", "#10", "C1", "haiku", "pass", "checked reviewed merged", "12.5", "8")
        self.assertEqual(result.returncode, 0, result.stderr)
        rows = route.load_ledger(self.ledger)
        self.assertEqual(len(rows), 14)
        self.assertEqual(rows[-1].values()[1:], ("#10", "C1", "haiku", "pass", "checked reviewed merged", "12.5", "8"))
        self.assertEqual(rows[-1].date, route.datetime.now(route.timezone.utc).date().isoformat())
        self.assertTrue(self.ledger.read_bytes().startswith(before))

    def test_zero_byte_ledger_supports_pick_table_and_record(self):
        self.ledger.write_bytes(b"")
        result = self.run_cli("pick", "-", stdin=body(piece_lines="800"))
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(result.stdout.splitlines()[0], "C0 bonsai TRIAL fallback sonnet")
        result = self.run_cli("table")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("C0\tbonsai\t0\t0\tuntried", result.stdout)
        self.assertEqual(self.ledger.read_bytes(), b"")
        result = self.run_cli("record", "#new", "C0", "bonsai", "fail", "checker failed")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(len(route.load_ledger(self.ledger)), 1)
        self.assertEqual(self.ledger.read_text().splitlines()[0], "\t".join(route.HEADER))

    def test_record_optional_metrics_can_be_omitted(self):
        result = self.run_cli("record", "#11", "C0", "codex", "fail", "review rejected")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(route.load_ledger(self.ledger)[-1].values()[-2:], ("", ""))

    def test_invalid_record_cli_does_not_append(self):
        before = self.ledger.read_bytes()
        for tail in (("C7", "bonsai", "pass", "done"), ("C0", "inkling", "fail", "retired"),
                     ("C0", "haiku", "fail", ""), ("C0", "haiku", "skip", "unchecked"),
                     ("C0", "haiku", "fail", "check failed", "-1")):
            result = self.run_cli("record", "#bad", *tail)
            self.assertNotEqual(result.returncode, 0)
            self.assertNotIn("Traceback", result.stderr)
            self.assertEqual(self.ledger.read_bytes(), before)

    def test_table_contains_all_twenty_class_agent_pairs(self):
        result = self.run_cli("table")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(len(result.stdout.splitlines()), 21)
        self.assertIn("C0\tbonsai\t1\t1\ttrial", result.stdout)
        self.assertIn("C2\tbonsai\t4\t0\tdemoted", result.stdout)
        self.assertIn("C3\topus\t0\t0\tuntried", result.stdout)

    def test_missing_file_and_bad_profile_fail_cleanly(self):
        result = self.run_cli("pick", "missing.md")
        self.assertNotEqual(result.returncode, 0)
        self.assertNotIn("Traceback", result.stderr)
        result = self.run_cli("pick", "-", stdin=body(checker="maybe"))
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("checker", result.stderr)
        self.assertNotIn("Traceback", result.stderr)


if __name__ == "__main__":
    unittest.main()
