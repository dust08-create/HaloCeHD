# gate

## Purpose

Decide whether a change may merge, and say in one line per failure how to fix it. The gate is `h7` (Go, stdlib only, `tools/h7`; D-proc-142..144, #734): every rule is a check in `tools/h7/check_*.go`, run by `h7 check` (author pass, working tree) and `h7 gate` (merge verdict, committed HEAD). The old gate is retired (#757): its source is the tag `archive/gate-pre-h7` and a copy lives in the project folder's `archive/`.

## Owns

`tools/h7` (commands, checks, recipe reader, build, cache), its data (`tools/h7/data/`: `allocators.tsv`, `commit_emails.allow`, `isa_mnemonics.tsv`, `meter_exceptions.tsv`, `baselines.txt`) and the baselines the checks read (`tests/integ_<check>_baseline.txt`, `tests/stack_baseline.txt`). The image recipe it builds from is `src/recipe/*.tsv` (the build module owns the values, `tooling` owns `h7 build`).
No runtime buffers or stock game hooks.

## Does NOT own

The data the checks judge stays with its owners: the RE ledger `re/names.tsv`, `docs/modules/modules.json`, `entries.toml`, `knobs.tsv`, `pure.tsv`. The offline map page and the context tools are retired (D-proc-232 Q3); `h7 map` writes a generated map into git-ignored `builds/codemap/`. The emulator suites were dropped from the gate (D-proc-232 Q1, after #733: behaviour is proven on the console). `docs/codemap/flow.json`, `figures/*.json` and `hooks.tsv` are not checked any more (see Rules, #757).

## Entry points and who calls them

- `h7 check [ID...]`: the author pass. Judges the working tree (staged, unstaged, untracked) against `--base`; only the checks the diff selects run, `-v` and `--json` say why each ran or was skipped.
- `h7 gate [--merge]`: the merge verdict on committed HEAD (dirty tracked tree refused, exit 2). It writes `builds/gate/<head>.json`, git-ignored.
- `h7 gate --merge` (#757): makes the merge of HEAD into `origin/main` in a temporary worktree `builds/merge/<head>-<pid>-<n>` (unique per run), runs every check there, removes it, and stamps the PR head. A conflict is a FAIL on the check `merge`.
- The contract of the merge step (`pm_merge`, PM tooling outside the repo): run `h7 gate --merge` on the PR head, then accept `builds/gate/<head>.json` only when `verdict` is PASS, `base` is `origin/main`, `merge` is true, `head` is the PR head, `base_sha` is `origin/main` now and `merge_base` equals `git merge-base origin/main <head>`; when `origin/main` moved, gate again. A stamp without `merge: true` judged the branch alone and does not allow a merge (`--allow-base` stamps share the file name and carry another `base`).
- `h7 merge-check [--apply]`: does HEAD merge cleanly with `origin/main` (git merge-tree, nothing touched), and `--apply` merges it into the branch. It replaces `merge_main`; the code map it used to regenerate is no longer committed.
- `h7 wt BRANCH DIR` / `h7 wt --remove DIR`: a ready-to-build worktree (branch, stock xbe sha-checked, `re/maps`) and its removal. It replaces `wt_setup`.
- `h7 build`, `cave`, `info`, `analysis`, `map`: the build and its evidence (see tooling). `h7 checks` lists every check with its rule, inputs and budget; `h7 help` is the whole surface.
- The stock xbe is local only. `H7_BASE_XBE=<file>`, else `<root>/base/defaultHaloCE.xbe`, else `base/` or `HaloCeHD/base/` of a parent folder: so a clean clone, a reviewer's checkout and the gate's merge worktree find it, and the `-tags real` tests run.

## Budgets

Release cave bytes: zero; host tool. Per-frame GPU work: none. Each check has a wall budget (`h7 checks`); an overrun is a BUDGET verdict, never a pass (exit 3). Builds are cached in `%LOCALAPPDATA%/h7/cache` by the git tree id of `src/`, the stock sha and the toolchain, so a cached tree costs a lookup. `go test ./tools/h7/...` runs in at most 20 s idle: the git-heavy matrix (every fault, refusal, the merge conflict, `wt`, every baseline case) is behind `-tags e2e`, because each fixture run is a dozen git processes and a spawn is slow on Windows; run `go test -tags e2e ./tools/h7/` when you change the flow in `cmd_check.go`, `merge.go` or `baselines.go`. No test asserts a wall clock (`TestNoSleepsInThisPackage`).

## Rules

- D-proc-78 / D-proc-86: the gate checks architecture compliance on the changed code; behaviour is proven on hardware; bottlenecks are measured, not guessed. [check: `h7 gate` budgets]
- D-proc-79 (retired, #757): the old rule fixed the gate's language; every PC program is now Go (D-proc-142..144) and `no-python` refuses a new `.py`. [check: no-python]
- D-proc-103: every commit of the range has an author and committer email on the allowlist (hashes only; the repo is public). [check: emails]
- D-arch-2: every source file has exactly one module owner (`modules.json`) and the hand inputs parse; a missing code map description prints a draft row and never blocks. [check: owners]
- D-arch-18 / #84: an integration baseline only shrinks: a new key, a stale key, a line added against the merge base all FAIL. [check: asm, own, dead, dupbin, lever, reuse, reuse_asm]
- #757 (baseline loophole, S6 review): a baseline file the merge base does not have is a new baseline, and must be listed in `tools/h7/data/baselines.txt` (`path`, max rows at creation, the PM or owner line) as that file stands at the merge base, within its max. A change cannot allow its own new baseline; the row is a change of its own. A test requires every baseline path the code names to be listed. [check: the check of that baseline]
- #757 (code map consistency): `flow.json`, `figures/*.json` and `hooks.tsv` are not checked: the old `codemap --check` guarded them for the retired map page, nothing in h7 reads them (`h7 map` reads `modules.json`, `entries.toml`, `descriptions.tsv`), and a citation-drift check over files no one consumes costs a gate row for no reader. They are #737's to delete or regenerate when a reader appears.
- D-arch-129: assembly only shrinks. The check counts non-blank, non-comment lines per `*.asm`/`*.inc` under `src/` (key `lines <path>`) and the global labels (`label <name>`, count 1) against `tests/integ_asm_baseline.txt`; a grown file, a new file or a new label FAILs, and so does a count below the baseline (lower the line). [check: asm]
- D-arch-18 check 1 (#113): a call between modules goes through an entry the owner declares in `entries.toml`. C edges are the call relocations of the analysis objects, asm edges come from a call/jmp scanner (also the invocation of a `%macro` whose body calls its k-th argument); the rest is the shrink-only `tests/integ_own_baseline.txt` and `integ_own_asm_baseline.txt`. [check: own]
- D-arch-18 check 3 (#120): a function or object that the analysis link (`ld --gc-sections`, the asm's names as roots) discards in every flavour that compiles it is dead; a symbol a tool reads by name goes in `tests/integ_dead_allow.txt`. D-arch-18 check 2 (#121): two functions of 14 bytes or more with equal bytes (relocations zeroed) are duplicates (`tests/integ_dupbin_baseline.txt`). [check: dead, dupbin]
- D-arch-18 check 4 / D-proc-96 (#133): every knob of the code map has a row in `knobs.tsv` (lever, fixed or opt); a lever has an `LR_*` id and is written only by the governor or its module. [check: lever]
- #199 / #448 (check 5a of #56): a registered pure value (`pure.tsv`) is computed once by its filler: a call, a raw address (`in` row) or a read of its context struct on the tick path anywhere else is a finding, and assembly may not spell a registered raw input in any spelling (`reuse_asm`). Baselines `tests/integ_reuse_baseline.txt`, `integ_reuse_asm_baseline.txt`. [check: reuse, reuse_asm]
- D-arch-64 / D-arch-74 (#257): the release image holds no `\??\D:` literal (ASCII or UTF-16LE) except `\??\D:\halo_hd.ini`, `\??\D:\screenshots` and what is inside it, the two direct-boot remap literals of `fx_dmap` and what the stock image has at the same offset. A path assembled at run time is not seen. The allowlist changes only with an owner line on #238. [check: dpath]
- #445 / #750: the release image holds no symbol that only a dev or playtest build defines (derived from the sources with `gcc -E` and `nasm -E` views, never listed) and no kernel import beyond the stock thunk table plus `tests/rel_kernel_allow.txt`. [check: reldev]
- D-arch-237 / D-proc-124: allocation sites that exist only in playtest or dev go through the dev region (`allocators.tsv`); the dev cap is in the image. [check: alloc-dev, dev-cap]
- D-arch-86 / D-arch-93 / D-proc-124: `rdtsc`, `rdpmc`, `wrmsr` only in the profiling module, else on the shrink-only `tools/h7/data/meter_exceptions.tsv`. [check: meter]
- P3: every instruction of the C module and the asm is MMX/SSE1 at most (objdump over the build's objects). [check: isa]
- D-arch-13 / D-arch-238: every flavour (release, playtest, dev) builds and fits its cave; the release delta against main is printed (identical sha, or the module deltas), never a limit. [check: build, cave, release, folders]
- D-proc-42: the pre-push hook refuses `main` and `v1`. #155: tracked shell scripts keep mode 100755. #209: no control byte in a changed text file. #44: an asm routine reserves at most 4096 bytes of stack. RE ledger: `names.tsv` valid. [check: push-hook, exec-bit, control_char, stack, relint]
- #757 (merge result, from the #746 review): a branch can merge textually clean onto a newer main and not compile; the merge verdict is `h7 gate --merge`. [check: gate --merge]

## Design

One binary, one `cmd_*.go` per command and one `check_*.go` per check, registered from `init()`. A check declares input globs, a budget and a rule; one pure function selects the checks the diff needs (`diff.go`). Verdict exit codes: 0 PASS, 1 FAIL, 2 REFUSED, 3 BUDGET, 4 TOOL. The runner (`runner.go`) runs the selected checks in parallel under `context.WithTimeout`, killing the process tree on overrun. In gate mode every file is read from the commit (`git cat-file --batch`), never the working tree. The tools (gcc, nasm, objdump, ld) are found by walking up from the current directory or `h7.exe` to a `toolchain/bin`; outside the project folder set `H720_TOOLCHAIN`.

## Open questions

- The gate does not run `go vet` and `go test ./tools/...` when `tools/` changes (the design's `go-tools` row): the author and reviewer run them. A check for it is a separate ticket.
- Alloc outside the memory module (`alloc-mgr`) waits on #32/#435 and #54/#228 (S10 of #734); `tests/alloc_baseline.txt` stays for it.
- Not caught: a call through a function pointer, an address built from a sum, tick-path code reached only through a patch-table hook (reuse); a path assembled at run time (dpath); a static function the compiler inlined, a definition made by a macro (reldev).
