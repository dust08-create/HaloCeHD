# Deterministic context tools (task 087)

The tools are Rust subcommands of the one `gate` binary (gate/crates/ctx, D-proc-81, D-proc-82, #63 063a; they were the
Python in this directory). No compiler, parser package or LLM is needed for indexing/retrieval.
All generated maps are UTF-8, sorted deterministically and omit timestamps. Nothing commits or changes runtime code.

```sh
(cd gate && cargo run --release -p gate -- codemap --write)        # regenerate the docs/codemap reports, cards, hooks.tsv (Rust, gate/crates/codemap)
(cd gate && cargo run --release -p gate -- codemap --root /path/to/repo --check)
cargo run --release --manifest-path gate/Cargo.toml -p gate -- pack docs/modules/geaa.md --max-tokens 6000 -o /tmp/context.md
(cd gate && cargo run --release -p gate -- ask 'Can the contrast pass reuse the quarter target?' --box 192.168.12.135)
(cd gate && cargo run --release -p gate -- ask 'Where is se_kalloc used?' --haiku)
(cd gate && cargo run --release -p gate -- rules)                  # the layer-contract table (was rules_gate.py)
(cd gate && cargo test --release -p ctx)                          # the tests of the retired test_ctx_tools.py
```

`gate pack` and `gate ask` accept `--repo PATH` for a different tree; retrieval always scans that tree afresh, so stale generated
Markdown cannot silently supply stale line numbers. `gate pack` writes stdout by default. Its complete output is capped at
`4 * max_tokens` characters; this is an estimate, not a model tokenizer. Each excerpt has an original file:line header.
Functions are ranked by exact names, identifier fragments, purpose groups and weighted word matches; the top eight seeds
are expanded by one caller/callee level (up to 24 functions total). Resource reader/writer mentions also participate.
Budget shares reserve room for module facts, helper signatures, resources, design sections and source excerpts; remaining
space is filled by relevance. Long excerpts end with a trim marker. Broad questions can miss relevant evidence: use explicit
symbols or a larger task pack. All function/phase/build-flavour variants remain candidates; no preprocessor runs.
Named files: every repo path or bare file name in the task gets a `mention` section (header comment or docstring plus the
definitions most relevant to the task terms; unresolved names say `Not in repo`). Tooling tasks (tools/ or tests/ paths, or
job / console / xbx / measure words) also get ranked `tools/*.py` sections (`tooling`; `tools/measure` went in #634 S9) and
`docs/ARCHITECTURE.md` sections (`ops`); those shares come from the C helper and code budget.

`gate ask` uses batch-mode SSH (normal SSH config/keys) to run **remote Python 3**. That process reads JSON on stdin and calls
`http://127.0.0.1:8080/v1/models`, then `/chat/completions`, using the served model id, `temperature=0.2` and
`chat_template_kwargs.enable_thinking=false`. The worker must support that Qwen/llama.cpp-style reasoning switch.
No local listener, API key or third-party HTTP library is needed. The live model/SSH path is deliberately not exercised by
the offline tests. `--haiku` prints the same system instructions plus ~6k-token pack and never contacts a model.
It records a `PROMPT_ONLY` verdict; the PM sends the printed pack to Haiku and audits that agent's eventual answer separately.

Every query appends one physical JSON line to `builds/librarian-audit.md`, with UTC time, model, full question/answer, verdict
and warnings. Embedded newlines are escaped; no logs are overwritten. Worker errors also receive an ERROR record and exit 1.
A normal answer exits 0, including one carrying citation warnings. Requested citation format is
`SYMBOL at src/occ.c:210` (backticks optional); prose citations use a literal word from the cited design section.
Each reference must resolve inside the repo, have an existing 1-based line, and contain its paired symbol within +/-5 lines.
Other citation formats are flagged as unpaired. Verification checks proximity, **not whether the claim is true**. Answers
without citations are unverified unless exactly `not found`. Never use a citation verdict as a correctness review.

Reports:

- `SYMBOLS.tsv`, `CALLS.tsv`, `FILES.md`: original names/formats retained, with improved body boundaries and asm data excluded
  from callable symbols. Empty summaries use `-`. NASM `GM_THUNK` entries and `OCC_` C aliases are recognized. Python inventory is retained; C calls
  never resolve to Python functions. Internal edges distinguish same-name statics and functions sharing a source line.
- `MODULES.md`: module purpose, export candidates, neighbouring modules, candidate global reads/writes, frame markers,
  ownership ids, build-map evidence and diagrams capped at 25 nodes. Long lists are capped with an explicit count.
- `RESOURCES.md`: grouped declarations/allocations plus the stock/mod target tables from `docs/modules/memory.md`. Sizes remain
  formulas; entries may alias or describe the same allocation. Static headers persist from boot; this does not make their
  backing memory permanent. Dynamic lifetime labels are hints or unknown, never a proven free window. A no-observed-readers
  list is an investigation queue, **not permission to remove memory**.
- `HELPERS.md`: all C functions, heuristic purpose groups, signatures, locations and candidate duplicates. Small bodies are
  hashed as lexical tokens with comments/whitespace removed and strings/asm literals preserved. Name stems deliberately
  yield false positives; parameter types, alignment, calling conventions and flavour contracts still need review.
- `PIPELINE.md`: one small frame-marker diagram per subsystem, plus hook/doc evidence. GM numbers order stages; GOR numbers
  identify ownership. Conditional paths are combined; same-stage order comes from the cited source/doc, not the diagram.

Static limits: this is a conservative source scanner, not C/NASM semantic analysis. It follows direct calls, jumps, simple
allocation wrappers, C include relationships and literal asm `[symbol]` operands. It cannot fully resolve indirect calls,
macro-generated code, pointer aliases, arbitrary register-size expressions, shadowed locals, structure field lifetimes,
conditional compilation or callbacks. Pointer/address arguments count as possible writes; asm address references retain indirect-access warnings; ordinary reads can be overreported.
C function-local static arrays are included, but stack arrays are not persistent resources. NASM data without colons and
multiline data records are included. NASM symbol maps supply names/evidence, not types or access intent; map-only symbols
retain unknown ownership. Missing `builds/*.map` inputs are explicitly reported. Stock targets come from the design doc and
retain its confidence labels; their documented rows are evidence locations, not newly discovered allocation instructions.

## gate usage

The gate runs fragcheck on merge-base..head (`gate check frag`; Rust since 048g, gate/crates/checks/src/frag.rs; its
`Sizes` evaluator is gate/crates/codemap/src/sizes.rs). By hand:

```sh
(cd gate && cargo run --release -p gate -- frag "$BASE_REF" HEAD)
```

`BASE_REF` must be the branch's starting commit (or the intended merge base). The optional second revision defaults to `HEAD`.
Both revisions are committed Git trees, read with `git show`; dirty and untracked files are excluded. The tool works in linked
worktrees, reuses fresh codemap indexes in memory, and writes no reports, temporary trees, or Python caches. It compares endpoints,
so additions subsequently removed are absent.

Exit codes: **0 OK**, **1 WARN** (PM reviews reuse candidates), **2 FAIL** (gate blocks). A template that continues on warnings must
explicitly handle status 1; the gate itself passes WARN and fails FAIL. Text output is capped at 40 lines (the omitted count is
printed; its pointer to `--json` is the Python's wording, kept for parity). Invalid refs/Git errors fail with 2. The cases of
the retired test_fragcheck.py are Rust unit tests (`cargo test -p checks frag`).

Findings cover:

- New duplicate function bodies (including changes that introduce duplicates): FAIL. Hashing uses codemap's normalized lexical
  body, preserves literals, and has no small-body length cap. Unchanged duplicate definitions and line shifts are ignored.
- New helper names with an existing stem or a specific purpose group: WARN with an existing helper to inspect. Codemap's generic
  `subsystem helpers` bucket supplies no purpose evidence. These are heuristic candidates, not proof of equivalent contracts.
- New allocation sites, static buffers and documented targets, plus growth/changed size formulas: WARN with size/formula and the
  nearest base resource of the same kind. Known byte sizes rank by absolute size difference; unknown sizes use name similarity.
  Known reductions or unchanged byte footprints are ignored; repeated allocation sites still count separately. An existing
  resource is only a reuse candidate: aliasing, lifetime and format compatibility still need review.
- A resource **over 65,536 bytes**: FAIL unless newly added Markdown under `docs/`, or a `RESOURCES.md` file, mentions its identifier
  (the enclosing function for an unassigned allocation). Unchanged notes and deleted lines do not qualify. Documentation reduces
  the finding to WARN, so the PM still reviews it. Integer constants, enums, basic 32-bit types, simple C/NASM size arithmetic and
  common allocation arguments are evaluated safely. Runtime expressions, ambiguous conditional constants and unknown struct
  layouts remain explicit unknown-size warnings. Surface dimensions with known format names give a lower bound excluding mips;
  documented targets use their explicit KB/MB figures. Unknown sizes never silently become zero.
- New GPU push/report calls or emitting macro bodies outside `src/gpu_own.c`: FAIL unless textually enclosed by matching
  `gown_begin(GOR_*)` / `gown_end(GOR_*, ...)` calls using a region defined in `src/gpu_own.c`. Raw report entry calls must use
  `gown_report`, even inside a region. Existing violations are not repeated; removing ownership from an existing site fails.
  Direct C/NASM calls, common push macros, raw report aliases and literal report-entry calls are recognized. This is lexical
  checking: branches, caller-provided regions, indirect calls and unrecognized wrappers require review, not a claim of GPU safety.

## Offline map and agent cards

Build the offline bundle with `gate map`. Open
`docs/codemap/map.html` beside `map-data.js` and `source-data.js`. The bundle is
generated only and ignored by git: even after removing raw build evidence its
three files exceed the 12 MB repository budget. No network or package install is
needed. Source text is stored once in source-data.js. Exact byte counts stay in
the data; presentation uses binary KB / MB (1 KB = 1,024 B), three significant
digits, with exact counts in titles.

The page and Markdown cards use the same source index, authored descriptions,
frame flow, technique figures, size table and hook facts. Both are regenerated
together. The page has one human rendering; routine pages retain a Contract
heading. Cards are the agent rendering and are committed for GitHub and briefs.

```sh
(cd gate && cargo run --release -p gate -- map)
(cd gate && cargo run --release -p gate -- codemap --check)
(cd gate && cargo test --release -p ctx)
(cd gate && cargo run --release -p gate -- check refs)
```

The check regenerates expected facts in memory and fails for stale reports,
cards, or any present offline bundle. Missing ignored HTML/data is allowed;
the ctx tests build their own bundle in memory, including navigation checks.
It needs neither builds/, the game image, nor re/export. Serialization sorts
keys and glob paths: directory enumeration order previously changed the source
digest embedded in map-data.js between an author checkout and a fresh checkout.

Authored descriptions live in `docs/codemap/descriptions.tsv`: id, kind,
owner_text, agent_text. IDs derive from kind, path, name and variant occurrence.
Every indexed item needs a row; unresolved explanations begin `unclear:`. The
check rejects placeholders, repeated owner prose and more than 3% unresolved
routines. Flow entries and figure stages cite current source lines; validation
checks those anchors and referenced symbols, not diagram semantics.

Figure citation rules for Rust files (gate/crates/..., #74; the test `rust_figure_citations_survive_an_inserted_line`
in gate/crates/codemap/tests/tree.rs enforces them): a figure citation into a Rust file is at line 1 (the `//!` module
doc, quoted exactly in `text`) or names the function or type with `symbol` (found by name in the index, wherever it
moves); a citation with a bare mid-file line number is not allowed, because the next inserted line moves it and fails the
code map for drift nobody changed on purpose. To point at a routine, cite line 1 and add `"symbol": "name"`. The same
test covers every Rust file the `tooling` and `gate` figures cite. When only the derived files (cards, reports,
hooks.tsv) drift, the gate regenerates them itself (gate/README.md), but figure and flow citations are authored and are
never regenerated.

Refresh measured sizes only after the PM/gate builds all five variants:

```sh
(cd gate && cargo run --release -p gate -- codemap --sizes TAG)
(cd gate && cargo run --release -p gate -- --fix-codemap)    # or: build the five flavours of HEAD, capture, regenerate
```

This reads builds/TAG{r,p,,s,pta}.{json,map,nm} and writes only sizes.tsv.
The six columns are build, symbol, start, bytes, file, module. Metadata rows use
@used, @capacity, @asm, @offset, @c, @tag and @commit; a meta/source_sha256 row
binds evidence to product source. Spans include following alignment; ambiguous
names and the assembly-to-C gap remain unattributed. No proportional estimates
are used. The check enforces a complete partition and at least 90% attribution.
Evidence links open the corresponding sizes.tsv row. Raw maps/manifests are
local build outputs and are never copied into docs.

Memory totals sum known requests by lifetime, not a physical peak. Pool backing
and suballocations can overlap; pool slices are excluded. Optional requests keep
their conditions; unknown sizes and lifetimes remain visible. Mechanical rules
retain their recorded check status; a test name does not assert that it ran.

Call graphs show conservative lexical edges, separately distinguishing incoming
hooks, outgoing retail calls and unresolved indirect dispatch. Frame diagrams
show phase order and source branches; boxes within a phase are not a serial
order, and split screen/mirrors may repeat windows. Numeric sorts use exact data.
The Node verifier (`node tools/ctx/views/verify.js DIR`, manual) exercises the offline scripts using a dependency-free
DOM; the Rust page parser (page.rs) separately checks local dependencies, links and source ranges.

Use `gate codemap --card shadows` (from gate/: `cargo run --release -p gate -- codemap --card shadows`) for a brief, or add
`--routine shd_walk_begin` for its contract, source location, callers and callees.
`codemap --write` writes all committed cards. Large sections have a short selection
and an explicit link to the complete inventory; cards target 6,000 characters.
Use `gate pack TICKET --module shadows` to include the complete
card plus INVARIANTS instead of the older helper/module/resource excerpts.
Multiple modules can follow --module, and the option can be repeated. The pack
rejects an insufficient budget instead of truncating a card or invariant.

`gate codemap --hooks` refreshes hooks.tsv. It reads only
functions.tsv entry/size and call xrefs.tsv when the local ignored re/export is
present. It never reads decomp/. Containment uses the exported entry/size range;
gaps stay unresolved. Without the export, committed containment and root paths
are retained by hook address and entry, while tree facts and ledger names are
refreshed. The read-only check always uses this offline mode. Root paths use
named frame/window drivers and at most four stock nodes; callbacks are reachable
static direct-call candidates. Save lists describe explicit thunk saves, not a
proved ABI. Data pointer patches have no frame root path.

The table includes all 210 symbolic patch rows across build guards, including
instrumentation macros and data pointers. The previous 130 count is the page's
release-only indexed hook count; it excludes guarded and unindexed macro sites.
No stock source, disassembly or decompilation is included in generated assets.

The current generated bundle is 19.5 MB total: map.html 78.1 KB,
map-data.js 12.1 MB, source-data.js 7.34 MB (binary units). It exceeds the
12 MB threshold, so none of these three artifacts is committed. refcheck allows
these three generated destinations even before building; other missing paths
still fail. Module documents are held once in source-data.js and referenced
there by the page records.
