# Tools

Run from the repository root. Game images and captures are local inputs.
[Architecture](../docs/ARCHITECTURE.md) describes module ownership. Every PC program is Go (D-proc-142..144); console code is C and asm.
No Python, shell or JS file is tracked any more (#761).

| Entry point | Purpose |
|---|---|
| `tools/h7` (Go; `h7 help`) | The gate and the build: `h7 build` (one image, `--all` for the three flavours; xbe, map, syms, nm, json), `h7 cave`, `h7 info`, `h7 check` (author pass), `h7 gate --merge` (merge verdict), `h7 merge-check`, `h7 wt`, `h7 map`, `h7 analysis`, `h7 decision D-xxx-N` (the issue lines that state one owner decision). Install: `go build -o toolchain/bin/h7.exe ./tools/h7`; test: `go test ./tools/h7/...`. The recipe is `src/recipe/*.tsv`; [gate details](../docs/modules/gate.md) |
| `tools/scratch` (Go; `scratch help`) | The only way to start Python (D-proc-238): `scratch py FILE.py` or a heredoc, in a kill-on-close job with time, CPU and memory limits, short errors, capped output; [doc](../docs/modules/tooling.md) |
| `tools/xbx` (Go; `xbx help`) | The only console path (D-proc-142..144): seat, link, status, peek/poke, files, launch, shots, scenes, telemetry. `xbx sym` looks symbols up; `xbx prof DUMP.bin` names the functions of a profiler sample dump with the same symbols |
| `re` (`tools/re`, Go; `toolchain/bin/re.exe`) | Query an ignored local export using committed trust-labelled knowledge: `re fn\|xrefs\|callers\|callees\|find\|stats\|asm\|lint`; `re ep` writes the stock EP (DSP) program parts of the local xbe to `re/ep/local`; [RE details](re/README.md) |
| `tools/re/GhidraApplyKnowledge.java`, `tools/re/GhidraApplyNames.java`, `tools/re/GhidraExport.java` | Ghidra scripts: apply reviewed knowledge and produce a local export |
| `tools/xbepack` (Go; `xbepack probe0`, `xbepack info FILE`) | Standalone `.xbe` writer and reader plus the build of the probe0 loader probe (#776, sources in `loader/probe0`, [doc](../docs/modules/loader.md)): `go run ./tools/xbepack probe0 -out builds/probe0`; test: `go test ./tools/xbepack` |
| `tools/oxosbuild` (Go; `oxosbuild kernel\|flat\|ucode\|def\|modules\|clib`) | Builds the OXOS kernel file from the fork's source tree with LLVM and Go only: compile, link, kernel modules, and the flat kernel the loader carries (#829, [doc](../docs/modules/build.md)); test: `go test ./tools/oxosbuild` |
| `tools/hooks/pre-push` | Refuses direct pushes to main (D-proc-42); checked by `h7 check push-hook` |
| `tools/seam_progs.toml` | GEAA vertex and pixel programs, the readable source of `src/seam_tab.h` (frozen, edit both by hand; #757) |

The console is reached only through `xbx`; there is no bridge, job file or token any more.
The generated code map is `h7 map` (git-ignored `builds/codemap/`).

## Fate of the last non-Go files (#761)

Archived files are copied to the local `archive/761-last-python/` (same paths), then removed from the repo.

| File (names without their extension; all were Python unless noted) | Fate |
|---|---|
| tools/aa_eval/* (13 scripts, 2 example JSON, a requirements list) | archived (owner D-proc-235: no longer used) |
| tools/prof_attr (archived in #758) | ported: xbx prof (tools/xbx/cmd_prof.go) |
| tools/dsp/extract_ep | ported: re ep (tools/re/ep.go); re/ep/ep_map.md cites it |
| tools/decision | ported: h7 decision (tools/h7/cmd_decision.go); reviewers use it |
| tools/deploy_safety, tools/sysutil | archived: helpers of decision and packet_runner only |
| tools/occ_proxy, tools/occ_view, tools/halomap | archived: offline occluder proxy, its viewer and the map reader; no live user (xbx covers the console link) |
| tools/packet_runner | archived: pre-xbx; it drove a local model server (packet_make and packet_check went in #757) |
| tools/pm/routing/* (3 scripts and a ledger TSV), tools/pm/ctx_usage, tools/pm/review_wt (shell) | archived: old PM experiments |
| tools/ctx/views/* (4 JS and a CSS), the retired ctx README | archived: front end of the retired map page (h7 map and xbx codemap replace it) |
| tests/cbmc/run (shell) | archived: WSL-only CBMC trial; the harness C file in tests/cbmc stays |
| tools/toolchain/build_cross (shell) | archived; its recipe is in docs/modules/tooling.md, "Windows toolchain" |
| the codemap flow, overview and hooks files and the figures folder in docs/codemap | archived: artifacts of the retired map page; h7 map does not read them |
