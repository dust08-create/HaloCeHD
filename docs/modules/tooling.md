# tooling

## Purpose

Build images and inspect source, tests, captures and retail knowledge (`tools/README.md`).
Provide deterministic code maps and cited context (`codemap.build_index`, `pack.build_pack`).
Keep host checks and reference checks runnable without a console (`gate/crates/checks/src/refcheck.rs`).

## Owns

Existing host tool files under the module-map globs; `tools/README.md` is the tool inventory.
No runtime buffers or stock game hooks. Tools consume local builds/captures and committed ledgers (`gate/crates/build`, `tools/re/re.py`). The image build is Rust (`h720-build`, #48 048h); `tools/build.py` and `tools/build_c.py` are shims over it. No language rule applies to host tooling (D-proc-86): pick what removes the bottleneck.

## Does NOT own

Console bridge/worker runtime and owner journals are local infrastructure.
Generated `docs/codemap` artifacts derive from source plus authored descriptions/flow; the gate module generates and checks them (`gate codemap --write`), never edit the snapshots.

## Entry points and who calls them

Use `tools/build_all.py`, `tests/run_all.py`, host unittest discovery, `gate pack` and `tools/re/re.py` as documented in the tools readme.
`gate map` reads module globs and source/document summaries; `gate pack` retrieves current architecture/modules instead of removed operations material.

## Budgets



Release cave bytes: zero; these are host tools. Per-frame GPU work: no runtime pass.

## Rules

- D-proc-29: use HaloCeHD and its Issues as the repository source of truth; keep owner journals local and README blank until public V2. [no check yet]
- D-proc-31: keep invariants concise, living module documents current and generated maps synchronized; clean and verify the repository before pushing. [no check yet]
- D-proc-36 / D-proc-37: the code map is a bespoke tool (call graph, frame flow, memory, shape page); agents get the same data as text cards; paths into stock code are facts (addresses, names, preserved registers), never decompiled code. Keep engineering overviews at most 320 characters and distinct from contracts; preserve complete description coverage and fresh offline artifacts. [check: gate codemap]
- Keep generated seam tables and code maps synchronized and authored file references resolvable. [check: gate seamtab, refcheck, re lint, codemap]
- D-proc-88 (#71): 30 console minutes per ticket, summed over all its jobs (slicing a test does not help). A job id starts with its issue number (`071-link` = #71; HTTP jobs send `ticket`). A job with no ticket, or on a spent ticket, is refused NOT SENT, with the minutes used and left. A job is stopped at what its ticket has left, with every process it started (`HW_JOB_END`; hw.py deadlines stop at `HW_JOB_SOFT`, a minute earlier; only an in-process script that lifts `hw.DEADLINE` for its restore uses that minute, and nothing is sent past `HW_JOB_END`). The next job then waits until hw inflight is clear, with the reason in its status and bridge.log, at most 10 min (then each next job is refused naming the queue); a bridge start-up with a non-empty queue holds the same way. Owner waivers and the standing default build are lines in `docs/console_budget.tsv`. A line that does not parse, or a banned default (`hw.BANNED_DEFAULTS`, t215p: #72), refuses the job. Housekeeping (`hk-…`: ensure_build of that default, health, state, release) is logged and charged to nobody (`tools/hw.py budget_gate`, `tools/hw_bridge.py run_one`). [check: tests/host/test_console_budget.py]
- D-proc-88 enforced (#110): the budget cannot be walked around. `hw.py` sends nothing to the console (`hw.agent`, the one mailbox write, and every CLI command except `assumptions`, `log`, `inflight`, `lease`, `console-up`, and `--dry-run`; `state` and `health` send mailbox commands, so they are job-only too, which the `hk-` housekeeping jobs already are) unless it runs inside a job the bridge started: `HW_JOB_ID` and an unpassed `HW_JOB_END` in the environment AND `agent/jobs/<id>.status.json` saying `running` (the bridge writes that before it spawns the job, so setting the two variables by hand is not enough). Test mock agent dirs are recognised by a `hw_mock_agent` file in the dir, honoured only when none of the real agent's own files (its config, bridge token and supervisor lock) is there: the marker cannot turn the real dir into a mock, and a made-up dir has no agent behind it. A job's ticket must be a real open issue: the bridge refuses ticket 0, and numbers not in `agent/open_tickets.txt` (first line `# written <ISO time>` with a Z or a UTC offset, e.g. `2026-11-30T04:46:27-06:00`; a time without one is refused, never read as the PC's local time; then one open issue number per line; the PM writes it from `gh issue list --state open`). A missing file, no header or a header older than 3 days refuses every job with "the PM must refresh"; `hk-` jobs keep their housekeeping-only rule and skip the list. [check: tests/host/test_console_budget.py]
- #72 (deploy safety, from the 11-29 boot loop of a build 7,168 B short whose fallback was the same build): a deploy launches nothing the console has not confirmed. After every upload the agent requires the console's own crc (the close reply) to equal the PC's and a fresh pong's upload counters to read the file size twice; otherwise it refuses before the launch. Before a deploy uploads, `D:\good.xbe` is read back and matched by crc to a known build (`builds/<tag>.xbe` with its `.json`); the deploy is refused, nothing uploaded, when it is the build being deployed, a banned build (`deploy_safety.BANNED_BUILDS`) or not any known build. `hw.py good_build` shows it, `hw.py set_good TAG` repairs it. A redeploy of the installed dev.xbe does not copy it over good.xbe. The standing default build ("restore default") must be a fresh build of main (sidecar commit on origin/main, clean tree) or the installed dev.xbe, never a dated file. A failed deploy reads `D:\h720boot.flg` and logs it (error text and `hw_log.jsonl` `boot_record`). [check: tests/host/test_deploy_safety.py, tests/test_hw.py]
- #86 (follow-up of #72): what the upload check can and cannot see. After an upload the console's file on D: is checked by its size and last 1 KB chunk (two `G` reads); only dev.xbe and a console that cannot give a size are read back whole and matched by crc. So a non-dev upload corrupted mid-file with the same size and the same last chunk passes the check and launches; the boot guard (src/dev/hang.c) then falls back to `D:\good.xbe`, which is the design: the guard, not the upload check, is the defence against a bad build body. The fallback is identified the same way (known size, then the last chunk must match the known build, else the whole file is read and matched by crc). The console keeps its last `G` read file open (`tl_gh`, telem.c `tl_get`) until a read under 1 KB, and refuses an upload of that name while it is open, so every error path in `console_probe` / `download_or_release` closes it (`console_release`: a read past the end). Hardware arm: `hw.py deploy_fault TAG [fault=tail|short]`, jobs only (`HW_JOB=1`), uploads a damaged copy as `D:\fault_test.xbe` (never dev / test / good) and shows `verify_upload` refusing it with no launch (`xbox_agent.py c_deploy_fault`). [check: tests/host/test_deploy_safety.py]

- #73 hw.py test hooks: `READ_JSON_S` (default 3 s, unchanged in production) is read_json's retry window, a parameter so tests/test_hw.py can size it above a host stall; `hw.Sim` clamps its clock step to dt >= 0 so a wall clock step back cannot run ticks negative. tests/test_hw.py sizes its real-clock floors (MAILBOX_S, SNAP_IO_S 6 s, READ_JSON_S 12 s) above the 4.66 s WSL VM stall measured every ~82 s; cases that expect no reply use a short local limit. [no check yet]

## Design

Index current files when packing context so generated line numbers cannot silently override source (`codemap.build_index`, `pack.build_pack`). The lexical fragmentation gate detects new duplicate helpers/resources and undeclared GPU emissions; it cannot prove semantic equivalence or GPU safety (`gate/crates/checks/src/frag.rs`, Rust since 048g). Living-doc changes follow the module globs (`living_doc` there).
The reference checker scans authored source/tools/tests/docs and root Markdown, resolves relative and rooted references, and reports absent literal source/document targets. Generated codemap snapshots, declared synthetic test fixtures, templates, external machine paths and ignored runtime outputs are classified separately; they are not claims about committed source files (`gate/crates/checks/src/refcheck.rs`).
The GEAA seam programs are data (`tools/seam_progs.toml`); `gate seamtab --write` assembles them into `src/seam_tab.h` and the gate fails a header that differs. `tools/seam_gen.py` stays the library `tests/emu_gpu.py` imports.

The AA evaluator separates colour/linear-luma/depth/edge-mask inputs (`tools/aa_eval/common.py`), image-quality scoring (`tools/aa_eval/score.py`), temporal crawl and burst registration (`tools/aa_eval/crawl.py`, `tools/aa_eval/burstscore.py`, `tools/aa_eval/g0_register.py`) and pass-count/area cost estimates (`tools/aa_eval/costest.py`). Cost estimates are screening evidence, not hardware timings. Fixed-function passes use the encoded combiner/dependent-texture subset (`tools/aa_eval/rc.py`, `tools/aa_eval/screen.py`); unmodelled hardware behavior still needs a capability probe and matched console measurements. Historical candidate design narratives are not maintained as modules.

## Open questions

Description semantics and frame-order evidence require review beyond mechanical coverage/freshness checks; hardware transport dependency separation remains incomplete.
No complete runtime-module manifest gate exists beyond the current layers/shadow checks (`gate rules`, gate/crates/ctx/src/rules.rs). The context tools are Rust subcommands of the one `gate` binary (#63 063a): `gate map`, `gate pack`, `gate ask`, `gate commentdiff`, `gate rules`, `gate paint` (gate/crates/ctx).
- #81 (job 079-camoon: a peek of address 0 looped 12 min): the agent answers a peek of an unreadable address ok with an empty hex, and `hw._peek` kept asking for the same 1 KB piece. Now `_peek` refuses an address below `PEEK_MIN` 0x10000 as `NotSent` before anything is sent, and a piece shorter than asked is an `HwError` at once (one send, no retry: only a lost reply is retried, twice, then `NoReply`). Every caller (`hw.peek`, `_u32`, the measure rigs through `rig.con._call(hw._peek, ...)`) gets the bound. Test: `tests/test_hw.py` `test_peek_bounded_and_low_address`.
