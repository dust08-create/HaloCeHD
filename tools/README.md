# Tools

Run from the repository root with Python 3. Game images and captures are local
inputs. [Architecture](../docs/ARCHITECTURE.md) describes module ownership.

| Entry point | Purpose |
|---|---|
| `python3 tools/build_all.py TAG --base HEAD` | All five flavours and cave/assembly/C size table; clean committed tree required |
| `python3 tools/build.py TAG` | One image and manifest; `--help` lists flags |
| `tools/build_c.py`, `tools/check_isa.py` | Pentium III compiler/linker support and ISA validation |
| `tools/xbe_info.py`, `tools/xbe_add_section.py` | Inspect an image and prepare a local cave section |
| `python3 tests/run_all.py --help` | Emulator gate and flavour selection |
| `python3 -m unittest discover -s tests/host -p 'test_*.py'` | Offline Python host checks |
| `gate check refs` (gate/README.md) | Check authored references; nonzero on missing targets |
| `python3 tools/ctx/rules_gate.py` | Check migrated layers; print unfinished checks explicitly |
| `gate frag BASE [HEAD]` (gate/README.md) | Endpoint comparison for new duplication/resources/GPU ownership findings |
| `python3 tools/ctx/pack.py ISSUE --max-tokens 6000` | Cited context from a local issue/brief file |
| `tools/ctx/codemap.py`, `tools/ctx/codemap_html.py` | Source index library; clickable offline owner view (the reports, cards and their check: `gate codemap`, gate/README.md) |
| `tools/ctx/ask.py` | Citation-checked query; `--haiku` prints a prompt offline |
| `tools/re/re.py` | Query an ignored local export using committed trust-labelled knowledge |
| `tools/re/import_names.py`, `tools/re/migrate_trust.py`, `tools/re/audit_jumptables.py` | Maintain/validate RE ledger inputs; [RE details](re/README.md) |
| `tools/re/GhidraApplyKnowledge.java`, `tools/re/GhidraApplyNames.java`, `tools/re/GhidraExport.java`, `tools/re/box_apply_export.sh` | Apply reviewed knowledge and produce a local export |
| `tools/re/doom3/check_parsers.py` | Reference-game parser checks; [parser details](re/doom3/README.md) |
| `tools/halomap.py` | Read locally supplied Halo maps |
| `tools/seam_progs.toml`, `tools/seam_gen.py`, `tools/seam_count.py` | GEAA programs (`gate seamtab --write` generates src/seam_tab.h; seam_gen.py is the emulator's library) and edge inspection |
| `tools/occ_proxy.py`, `tools/occ_view.py` | Build/inspect occluder proxies |
| `tools/crashlog.py`, `tools/bug040_trap.py` | Decode crash/PGRAPH evidence |
| `tools/telem_parse.py`, `tools/prof_attr.py`, `tools/prof_run.py` | Read telemetry/profiles; capture needs local transport configuration |
| `tools/fr_log.py`, `tools/fr_view.py` | Read flight-recorder logs |
| `tools/fr_imports.py`, `tools/fr_guards.py` | Builder support for instrumented imports/memory guards |
| `tools/packet_make.py`, `tools/packet_check.py`, `tools/packet_runner.py` | Prepare, validate and run bounded implementation packets |
| `tools/aa_eval/selftest.py` | Evaluator self-tests; scoring/temporal/registration helpers are in the same folder |
| `tools/aa_eval/seam_eval.py`, `tools/aa_eval/seam_step.py`, `tools/aa_eval/seam_sweep.py`, `tools/aa_eval/sweep_console.py`, `tools/aa_eval/hwcap.py` | Retained AA sweep/capture clients; example configurations are in the adjacent examples folder |
| `tools/hw.py` | Retained transport/simulation helpers still imported by host/emulator tests |
| `tools/measure/hw_cmds_job.py`, `tools/measure/trap163_job.py` | Retained command/trap jobs; execution needs the external console runtime |
| `tools/measure/t0d_read.py`, `tools/measure/t0d2_bench.py`, `tools/measure/t0d2_matrix.py`, `tools/measure/t0d2_model.py` | Read/compare T0d counters and replay the measurement model |

Optional image-analysis dependencies are in `tools/aa_eval/requirements-windows.txt`.
Console/worker bridge installation is local infrastructure. The explicit direct
profiler fallback requires `H720_AGENT_CMD` to name its external command script. Retained capture and
transport clients require that environment; splitting pure helpers from transport
is later work. Generated-map completion is a separate job. See
[context tools](ctx/README.md) for retrieval behavior and limitations.
