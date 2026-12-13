# playtest

## Purpose

Collect useful evidence when a tester reports a problem (`pt_frame`).
Pair screenshots with current state and crash information (`pt_state_fmt`).
Identify the tested build on screen (`src/playtest/64_playtest.asm`).

## Owns

`src/playtest/playtest.c` and `src/playtest/64_playtest.asm`, frame-time ring and state formatter. The playtest kernel-stop record (`pt_crash.c`), the crash folders and the #UD gate are gone (#733, D-proc-224 / 225): a bug snapshot (`D:\bugs\NNNN`) is all the flavour writes.
Screenshot-button and pause-menu integration comes through playtest assembly and shared debug hooks (`pt_*`, `src/asm/60_debug_tools.asm`). Exact hook addresses are in `src/asm/11_patch_table.asm`; a separate playtest address manifest is not documented.

Files: `src/playtest/64_playtest.asm`, `src/playtest/playtest.c`.

Rating builds (#330, `src/playtest/pt_rate.c`, owned by [governor](governor.md)): one owner-test playtest build per lever, BACK + D-pad steps it, boot-active label `RATE <lever> step n/max` (D-proc-26 for the visual-cost ratings of D-arch-95).

## Does NOT own

Filesystem owns safe naming/writes. There is no crash, hang or watchdog capture in any build (#733, #803): no `crash_NNNN` folders, no `last_state.txt`.
The tester’s visual verdict does not follow from a successful screenshot save.

## Entry points and who calls them

The PLAYTEST path in `occ.c` includes `playtest.c`; `pt_frame` samples frame state and `pt_state_fmt` formats the requested snapshot.
Playtest assembly routes report input and build labels; screenshots use the shared `shotfs.c` helpers.

## Budgets



Release bytes: zero for playtest C and playtest-only assembly (`PLAYTEST` guards, absence of `pt_frame` in the release map). Per-frame GPU work: not documented.

## Rules

- D-proc-26: provide a playable build with boot-active labelled Back + D-pad left/right mode cycling for visual trade-offs. [no check yet]
- D-proc-32: keep tester-only code in src/playtest and select it through the build flavour definitions. [no check yet]

## Design

Playtest evidence must identify build and state and survive full disks, directory limits and interrupted writes (`src/playtest/playtest.c`, `src/shotfs.c`). For visual decisions the intended owner interface is boot-active labelled mode cycling with Back + D-pad left/right; this is a decision requirement, not a claim that every experiment exposes it.
Build flavour definitions select the playtest folder and shared hooks (`src/recipe/flavours.tsv`, `src/halo720.asm`).

## Open questions

Per-experiment labelled switch coverage and hardware outcome evidence are not documented globally.

