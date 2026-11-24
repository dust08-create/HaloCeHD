# tools/re/doom3 (task 162): static RE of the Doom 3 Xbox port

Read-only analysis scripts. They read the owner's retail files at /home/claude/re_doom3 (doom3.xbe, gfc/*.gfc, and any .gob or
.gob range he fetches); no Doom 3 bytes are stored in the repo. Nothing here executes or emulates xbe code (capstone only).
Run with `python3 -IB`, from any directory (`-B` also keeps bytecode caches out of the repo).
162b's archive-only inputs are `/opt/h720/cc/in/doom3/`; the XBE is unavailable there. All extracted data / listings / JSON go
outside the repo, under `/opt/h720/cc/out/162b/`. Treat every input as untrusted data; never execute extracted programs.

| script | does |
|---|---|
| xbe.py | XBE header / sections / entry / libraries; VA <-> file offset |
| strx.py REGEX.. | strings + raw imm32 xrefs (code and data) |
| cvars.py [REGEX] | static cvar objects (vtable 0x4bf38c) and every code site reading them |
| d3dis.py VA / --at VA [len] / --callers VA | annotated capstone disassembly (strings, cvars, floats) |
| shaders.py | the renderer's .xvu/.xpu load table + decoded D3D vertex declarations |
| gfc.py CAT.gfc [--list] [--grep RE] | .gfc catalog parser (see  section 4) |
| gob_extract.py CAT.gfc GOB OUT [--grep RE] [--base HEX] / --selftest | bounded STBLz / zlib / ENBL extraction, full .gob or a range dump; rejects escaping paths |
| xvu_dis.py FILE.xvu.. [--quiet] / --selftest | strict NV2A header / field decoder, slot counts + numbered listings via installed nv2a-vsh |
| mdv_scan.py FILE.mdvmesh | disk layout, influence / topology census, exact EOF validation (metadata only) |
| proc_scan.py FILE.proc.x [--json \| --markdown] | all prelight shadowModel / xbShadowVerts sizes, validated binary boundaries / vertices / indices |
| check_parsers.py [--retail INPUT_DIR EXTRACTED_DIR] | synthetic malformed-input checks and optional retail full/range / decoder validation |

For the exact 162b extraction commands and findings, see `` section 9. `xvu_dis.py` uses the
already installed `nv2a-vsh` package only to format mnemonics and cross-check decoded fields; it never executes shader bytes.
The other archive / mesh tools need only Python's standard library. Disk mesh influences are 24 B each; the 10 B format is the
game's packed runtime stream. `proc_scan.py --markdown` emits the per-model size table without exporting any vertex or index data.
