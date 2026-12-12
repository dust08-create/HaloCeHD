# Tools

Run from the repository root. Game images and captures are local inputs.
[Architecture](../docs/ARCHITECTURE.md) describes module ownership. Every PC program is Go (D-proc-142..144);
the Python that remains is listed for the #737 clean-up.

| Entry point | Purpose |
|---|---|
| `tools/h7` (Go; `h7 help`) | The gate and the build: `h7 build` (one image, `--all` for the three flavours; xbe, map, syms, nm, json), `h7 cave`, `h7 info`, `h7 check` (author pass), `h7 gate --merge` (merge verdict), `h7 merge-check`, `h7 wt`, `h7 map`, `h7 analysis`. Install: `go build -o toolchain/bin/h7.exe ./tools/h7`; test: `go test ./tools/h7/...`. The recipe is `src/recipe/*.tsv`; [gate details](../docs/modules/gate.md) |
| `tools/xbx` (Go; `xbx help`) | The only console path (D-proc-142..144): seat, link, status, peek/poke, files, deploy, launch, shots, scenes, crash and telemetry capture (`xbx telem`, `xbx crash`). The old hw.py / xbox_agent.py / hw_bridge.py / measure job flow was archived in #634 |
| `re` (`tools/re`, Go; `toolchain/bin/re.exe`) | Query an ignored local export using committed trust-labelled knowledge: `re fn\|xrefs\|callers\|callees\|find\|stats\|asm\|lint`; [RE details](re/README.md) |
| `tools/re/GhidraApplyKnowledge.java`, `tools/re/GhidraApplyNames.java`, `tools/re/GhidraExport.java` | Ghidra scripts: apply reviewed knowledge and produce a local export |
| `tools/hooks/pre-push` | Refuses direct pushes to main (D-proc-42); checked by `h7 check push-hook` |
| `tools/seam_progs.toml` | GEAA vertex and pixel programs, the readable source of `src/seam_tab.h` (frozen, edit both by hand; #757) |
| `tools/halomap.py` | Read locally supplied Halo maps |
| `tools/occ_proxy.py`, `tools/occ_view.py` | Build/inspect occluder proxies |
| profile attribution (was `prof_attr`; archived) | Moves into xbx under #737 |
| `tools/packet_runner.py` | Runs bounded implementation packets (packet_make and packet_check are archived with the old build; the packet tools move to `xbx` under #737) |
| `tools/aa_eval/selftest.py` | Evaluator self-tests; scoring/temporal/registration helpers are in the same folder |
| `tools/aa_eval/seam_eval.py`, `tools/aa_eval/seam_step.py` | Offline AA seam evaluators on files that `xbx` fetched |

Optional image-analysis dependencies are in `tools/aa_eval/requirements-windows.txt`.
The console is reached only through `xbx`; there is no bridge, job file or token any more.
The generated code map is `h7 map` (git-ignored `builds/codemap/`); [context tools](ctx/README.md) are retired.
