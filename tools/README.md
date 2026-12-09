# Tools

Run from the repository root with Python 3. Game images and captures are local
inputs. [Architecture](../docs/ARCHITECTURE.md) describes module ownership.

| Entry point | Purpose |
|---|---|
| `python3 tools/build_all.py TAG --base HEAD` | All five flavours and cave/assembly/C size table; clean committed tree required |
| `python3 tools/build.py TAG` | One image and manifest; `--help` lists flags (a shim: the build is Rust, `gate/crates/build`, `h720-build`) |
| `tools/build_c.py`, `tools/check_isa.py` | Pentium III compiler/linker support (a shim over the Rust build) and ISA validation (the gate's `isa` row runs check_isa.py, #374 S3) |
| `tools/xbe_info.py`, `h720-build --add-section` | Inspect an image and prepare a local cave section |
| `python3 -m unittest discover -s tests/host -p 'test_*.py'` | Offline Python host checks |
| `gate check refs` (gate/README.md) | Check authored references; nonzero on missing targets |
| `gate rules` | Check migrated layers; print unfinished checks explicitly |
| `gate frag BASE [HEAD]` (gate/README.md) | Endpoint comparison for new duplication/resources/GPU ownership findings |
| `gate pack ISSUE --max-tokens 6000` | Cited context from a local issue/brief file |
| `gate map` | Clickable offline owner view (the reports, cards and their check: `gate codemap`, gate/README.md) |
| `gate ask` | Citation-checked query; `--haiku` prints a prompt offline |
| `tools/re/re.py` | Query an ignored local export using committed trust-labelled knowledge |
| `tools/re/import_names.py`, `tools/re/migrate_trust.py`, `tools/re/audit_jumptables.py` | Maintain/validate RE ledger inputs; [RE details](re/README.md) |
| `tools/re/GhidraApplyKnowledge.java`, `tools/re/GhidraApplyNames.java`, `tools/re/GhidraExport.java`, `tools/re/box_apply_export.sh` | Apply reviewed knowledge and produce a local export |
| `tools/re/doom3/check_parsers.py` | Reference-game parser checks; [parser details](re/doom3/README.md) |
| `tools/halomap.py` | Read locally supplied Halo maps |
| `tools/seam_progs.toml`, `tools/seam_gen.py`, `tools/seam_count.py` | GEAA programs (`gate seamtab --write` generates src/seam_tab.h; seam_gen.py is the emulator's library) and edge inspection |
| `tools/occ_proxy.py`, `tools/occ_view.py` | Build/inspect occluder proxies |
| `tools/crashlog.py`, `tools/bug040_trap.py` | Decode crash/PGRAPH evidence |
| `tools/xbx` (Go; `xbx help`) | The only console path (D-proc-142..144): seat, link, status, peek/poke, files, deploy, launch, shots, scenes, crash and telemetry capture (`xbx telem`, `xbx crash`). The old hw.py / xbox_agent.py / hw_bridge.py / measure job flow was archived in #634 |
| `tools/prof_attr.py` | Read profiles from a local image |
| `tools/fr_log.py`, `tools/fr_view.py` | Read flight-recorder logs |
| `tools/packet_make.py`, `tools/packet_check.py`, `tools/packet_runner.py` | Prepare, validate and run bounded implementation packets |
| `tools/aa_eval/selftest.py` | Evaluator self-tests; scoring/temporal/registration helpers are in the same folder |
| `tools/aa_eval/seam_eval.py`, `tools/aa_eval/seam_step.py` | Offline AA seam evaluators on files that `xbx` fetched |

Optional image-analysis dependencies are in `tools/aa_eval/requirements-windows.txt`.
The console is reached only through `xbx`; there is no bridge, job file or token any more.
Generated-map completion is a separate job. See
[context tools](ctx/README.md) for retrieval behavior and limitations.
