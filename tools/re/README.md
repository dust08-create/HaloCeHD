# Halo720 headless RE database

Python tools require only Python 3's standard library. Java scripts target Ghidra
12.1.4 and run against the already loaded, analyzed retail NTSC program. Nothing
here loads the mod XBE or runs auto-analysis. Keep the Ghidra project closed in
other processes while applying names/exporting.

## RE knowledge lives in git (owner 11-15)

1. Query `tools/re/re.py` against the local export first. For an export outside
   the checkout, supply `--export /opt/h720/re/export --knowledge "$TASK_REPO/re"`.
2. Record findings in `re/names.tsv` (names, C signatures, comments), `re/types.h`
   (types), or `re/jumptables.tsv` (switch overrides). Every row/declaration needs
   trust and evidence: a commit, task/test, cited legacy RE notes lines, or `librarian q_`.
   `re/names.tsv` is the only retail name ledger. The `xbsdb_names.tsv` library
   scan and HS catalogs carry provenance as reference inputs. Select
   applicable findings into names/types/jumptables; catalog offsets are not VAs.
3. Run targeted host tests, commit, and stop at the gate. The PM gates and merges.
4. On every merge touching `re/`, the PM installs/runs the CPU job template
   `tools/re/box_apply_export.sh` from that merge's frozen snapshot. It applies
   types and switches, then names/signatures/comments, then re-exports to
   `/opt/h720/re/export_new` and atomically publishes `/opt/h720/re/export`.
   Retrieve that completed snapshot into ignored `re/export/` for offline reads.

Trust values are exactly `hw-verified`, `reviewed`, `provisional`. Hardware trust
requires explicit hardware evidence, not legacy RE notes's static confidence **H**. Migrated
legacy RE notes/symbols/HS and XbSymbolDatabase rows are reviewed; explicit hardware findings
retain hardware trust. A `q_` suggestion is provisional until independently checked
and renamed. Apply scripts **skip provisional entries**, including TODO switches.
Do not use them unchecked. Export-only analysis, decompilation, strings and xref
edges are always presented as provisional with their export source; a user-defined
Ghidra symbol alone is not proof of review.

`names.tsv` columns: `addr name signature comment trust evidence kind` (literal tabs).
Kind is `func`, `data`, `label`, or `unknown`; keep unknown classifications explicit.
Python readers use `tools/re/knowledge.py` exclusively. The retired symbols.tsv
was consolidated without losing notes, confidence, aliases or provenance.
Two/four-column legacy files and the previous six-column format remain readable;
missing kind defaults to func for a signature, otherwise unknown. Legacy provenance
defaults to reviewed with source evidence (q_ stays provisional). The Java consumer
accepts the same formats and skips provisional rows. The authored ledger must pass:

```sh
(cd gate && cargo run --release -p gate -- check relint)   # or python3 tools/re/re.py lint, which runs it
```

Lint (Rust since 048g, gate/crates/checks/src/relint.rs) needs no Ghidra export. It rejects duplicate addresses, names reused across
addresses, invalid trust/kind, empty evidence, and addresses without exactly eight
hex digits (optional `0x`). Every named absolute address macro in `src/stock/stock.h`
must have a ledger row; member offsets do not count. New header-only findings start
provisional with the header line as evidence. `migrate_trust.py --root REPO` performs
the idempotent legacy migration while preserving existing cells and comments.

Each `types.h` declaration starts with
`// RE_TYPE NAME<TAB>TRUST<TAB>EVIDENCE`, and ends before the next marker. Define
dependencies first. Types cover only legacy RE notes's documented layout; unknown bytes and
uncertain fields stay opaque. Xbox pointers are represented as 32-bit integers to
keep layouts independent of the host. Structs can be partial prefixes/stride views;
padding is not evidence of a field's meaning or the complete allocation size.

`jumptables.tsv` columns: `addr table_addr case_count status trust evidence comment`.
`addr` is the indirect jump VA; fixed rows describe absolute little-endian 32-bit
VA tables, with one ordinal override per entry (including repeated targets).
TODO rows keep unknown table/count cells empty and trust provisional. The frozen
export has 43 warning occurrences, 42 distinct jumps: 12 reviewed table definitions
and 30 TODOs, mostly import/callback tail calls that must not be forced into switches.
Reproduce the static audit with the unmodified retail XBE and optional capstone:

```sh
python3 tools/re/audit_jumptables.py --export /opt/h720/re/export --out /tmp/jumps.tsv
```

The audit uses XBE section mappings, verifies the retail SHA-256 and instruction
boundaries, and records table targets and boundary bytes for review. A pointer run
is only a candidate: inspect the surrounding disassembly and decomp before promoting
a result. Only exact table/count matches to the committed fixed inventory retain
reviewed trust; new candidates stay provisional TODOs. It refuses an absent export
rather than replacing the inventory with nothing.

## Import, apply, export, query

From the repository root, optionally import additional candidate names:

```sh
python3 tools/re/import_names.py 2> /tmp/h720-name-conflicts.log
cat /tmp/h720-name-conflicts.log
```

The importer preserves authored rows in `re/names.tsv`, including signatures,
comments and provenance, and only adds missing addresses. New source-derived
candidates outside explicitly supplied legacy RE notes are provisional. Review its conflict log before
committing. All addresses are hexadecimal VAs; text uses the export escaping below.

The source priority is the authored `re/names.tsv`, explicitly supplied legacy RE notes,
`tools/halomap.py`, `src/asm/00_header.asm`, then newest `builds/*.map` and newest
`builds/*.syms`. Within a source, first occurrence wins. Repeated identical names
collapse; competing names and their sources are reported to stderr. Candidates
reusing an existing name at another address are skipped with a conflict report.
New candidates have kind unknown until classified. Output is
sorted by address and is byte-identical for the same inputs. Newest means highest
mtime in nanoseconds, then filename to break ties; preserve mtimes in snapshots
if build files are included.

legacy RE notes parsing accepts explicit backtick pairs, identifier/address prose pairs,
simple Markdown tables, and simple address-first code lines. It deliberately
misses ambiguous natural-language descriptions. `halomap.py` is parsed with AST,
never imported/executed: literal dicts, pair lists, and integer constants work in
either address/name order. This checkout's halomap.py currently has no symbol
address tables. NASM equates and `%define` literals work; obvious size/count/offset
constants are excluded. NASM maps use their **virtual** address column; `.syms`
accepts NASM equates, address/name pairs, and nm-style address/type/name rows.
New candidates must satisfy `0x10000 <= addr < 0x3B0000`; authored rows are preserved.
This is the conservative stock cutoff; stock image end is actually 0x3B47A0 and
`.cave` starts at 0x3B5000 (legacy RE notes §2; docs/ARCHITECTUlegacy RE notes cave notes).

On the worker, use the actual path of the frozen repo snapshot as `TASK_REPO`:

```sh
TASK_REPO=/opt/h720/snap/merge-src
/opt/ghidra/current/support/analyzeHeadless /opt/h720/ghidra halo \
  -process defaultHaloCE.xbe -noanalysis -scriptPath "$TASK_REPO/tools/re" \
  -postScript GhidraApplyKnowledge.java "$TASK_REPO/re/types.h" "$TASK_REPO/re/jumptables.tsv"
/opt/ghidra/current/support/analyzeHeadless /opt/h720/ghidra halo \
  -process defaultHaloCE.xbe -noanalysis -scriptPath "$TASK_REPO/tools/re" \
  -postScript GhidraApplyNames.java "$TASK_REPO/re/names.tsv"
/opt/ghidra/current/support/analyzeHeadless /opt/h720/ghidra halo \
  -process defaultHaloCE.xbe -noanalysis -readOnly -scriptPath "$TASK_REPO/tools/re" \
  -postScript GhidraExport.java "$TASK_REPO/re/export"
```

The apply script renames existing function entries and makes labels for data or
interior instruction addresses; it never invents function bodies. Conflicting
unmanaged user-defined primary names/signatures, duplicate names at another global
address, duplicate addresses with different rows, bad signatures, and unmapped addresses are reported
and skipped. Imported/analysis names can be replaced. Each row has an independent
transaction; a failed row rolls back. Comments append once without replacing
existing notes. Reapplying the same file keeps the same names/comments/signatures.
Signatures require an existing function entry and known program datatypes; the
signature's name must match the name column. Use ordinary C prototypes supported
by Ghidra's FunctionSignatureParser. Optional `__cdecl`, `__stdcall`, `__fastcall`,
or `__thiscall` tokens set that convention; without one, the existing convention
is preserved. Register-specific/custom-storage ABIs need
a custom-storage implementation; keep their contracts in git comments until then.
An `undefined` return preserves Ghidra's existing return type; `undefined4` arguments
mean a documented 32-bit slot with an unknown C type. Managed names, signatures and
types can be corrected by later git edits; diverging manual changes conflict.
Types parse in isolation with program dependencies, then resolve in the data type
manager. Switches validate computed jumps, mapped instruction targets, ownership,
and existing user overrides/references before writing references and Ghidra jump-table
overrides and repairing function bodies. Successful rows are saved even if other
rows conflict, so inspect the `CONFLICT` log lines.

After retrieving the completed export directory to `re/export`:

```sh
python3 tools/re/re.py fn 0x56960
python3 tools/re/re.py fn main_game --lines 20
python3 tools/re/re.py callers main_game
python3 tools/re/re.py callees main_game
python3 tools/re/re.py xrefs 0x2FC6C0
python3 tools/re/re.py find visibility
python3 tools/re/re.py stats
python3 tools/re/re.py --export /path/to/export fn main_game --full
python3 -m unittest discover -s tests/host -p test_re_tools.py -v
```

`fn` returns the git name/signature/trust/evidence/comment, callers/callees, and
exported decompilation. The export's old name remains an alias until re-export.
`--knowledge DIR` selects the git metadata (default: the export's parent, or this
checkout's `re/` for the default export). No provenance is inferred from Ghidra's
`source` column. `tools/ctx/ask.py` currently retrieves code/design context rather
than querying the RE export; use `re.py` for these deterministic RE answers.

`fn` accepts a function entry VA (with or without `0x`), an exact name, a qualified
`namespace::name`, or an unambiguous case-insensitive name substring. Exact names
win over hexadecimal parsing. Ambiguous names produce a compact error; use an
entry address to disambiguate. `xrefs` accepts raw data/string/instruction VAs too:
it shows both incoming and outgoing references, matching function entry IDs or
exact reference addresses. `callers`/`callees` show distinct functions on call
edges only. `find` searches function names and decoded string text without regard
to case. No matches produce empty output. `stats` prints metadata.

All commands cap stdout at 60 lines including a truncation notice unless
`--full`. `fn` defaults to 40 decompilation lines; `--lines N` adjusts that within
the overall cap. `--full` removes both defaults; an explicit `--lines N` still
trims decompilation. Python options may precede or follow the subcommand. The
scripts remove their own directory from Python's import path before loading
stdlib modules, because the requested `re.py` filename would otherwise shadow
Python's regex module.

## Export contract and limits

TSVs have a header, UTF-8 encoding, literal tabs between columns, and **no CSV
quoting**. Backslash, tab, CR, LF become `\\`, `\t`, `\r`, `\n` in every cell.
A leading quote in a string is ordinary text. Addresses are `0x` plus at least
eight hex digits; non-memory reference targets retain Ghidra's space-qualified
address text. Fields:

- `re/export/functions.tsv`: `entry name size calling_convention signature caller_count
  callee_count namespace source` (tab separated). Size is body byte count, not
  max-minus-min. Counts are distinct known caller/callee functions, including
  recursion, derived from the same exported call references.
- `re/export/xrefs.tsv`: `from_func from_addr to_func to_addr type`. Function columns are
  entry addresses or empty when no function contains the location. All existing
  memory/external call and data references are traversed, including data outside
  functions and references into function interiors. Duplicate operand references
  with the same source, target, and coarse type collapse. Jumps/fallthroughs,
  stack/register references, and unresolved indirect calls are omitted.
- `re/export/strings.tsv`: `addr length text referencing_funcs`. Length is defined storage
  bytes (including a terminator, if present). Function IDs are comma separated,
  unique, sorted; references into the string's interior count too. Only defined
  strings in initialized memory are visited, including nested composite data.
- `decomp/<entry>.c`: eight-digit hex entry **without `0x`**. Each internal function
  gets a 60-second decompiler request; errors/timeouts produce a C error comment.
  External-only functions have no bodies and are not in the function/decomp list;
  their space-qualified targets can still occur in xrefs.
- `re/export/meta.json`: function/xref/string/decompiler-failure counts, Ghidra version,
  program name, stored executable SHA-256, hash algorithm, UTC export time.
  The hash describes the loaded executable, not later database naming edits;
  it is empty if the loader did not retain SHA-256.

`source` maps USER_DEFINED to `user`, IMPORTED to `import`, and DEFAULT/ANALYSIS
to `analysis`. Only explicit `xbsymbol` evidence in the namespace or function tags
produces `xbsymbol`; ordinary imported names cannot reliably identify their loader.
Apply promotes changed names to USER_DEFINED. Export is a snapshot of existing
analysis: missing functions, indirect targets, unknown types, and unrecognized
strings remain missing. Querying reads tables into memory and does not require
Ghidra. Do not query while exporting: export removes `re/export/meta.json` first, rewrites
tables/decomp files (including deleting stale `decomp/*.c`), and writes metadata
last as the completion marker. Use a dedicated export directory. A reboot or
cancellation leaves no completion marker; rerun from the beginning.

API references checked against the pinned Ghidra source:
[DefinedDataIterator](https://github.com/NationalSecurityAgency/ghidra/blob/Ghidra_12.1.4_build/Ghidra/Framework/SoftwareModeling/src/main/java/ghidra/program/util/DefinedDataIterator.java),
[ApplyFunctionSignatureCmd](https://github.com/NationalSecurityAgency/ghidra/blob/Ghidra_12.1.4_build/Ghidra/Features/Base/src/main/java/ghidra/app/cmd/function/ApplyFunctionSignatureCmd.java).
In this version, string traversal uses `byDataInstance` with
`StringDataInstance.isString`; do not substitute `definedStrings` from older
examples. The worker's headless script provider compiles Java on first use.
The host tests use synthetic files and do not compile or exercise Ghidra.

## Worker CPU job

The PM installs this wrapper as a `1xx-*.sh` CPU job for each merge touching `re/`:

```sh
#!/bin/sh
# class: cpu
set -eu
TASK_REPO=/opt/h720/snap/merge-src
export TASK_REPO
exec sh "$TASK_REPO/tools/re/box_apply_export.sh"
```

Defaults match the existing worker: headless `/opt/ghidra/current/support/analyzeHeadless`,
project `/opt/h720/ghidra halo`, program `defaultHaloCE.xbe`, output `/opt/h720/re`.
The template accepts `TASK_HEADLESS`, `TASK_GHIDRA_PROJECT`, `TASK_GHIDRA_NAME`,
`TASK_PROGRAM`, and `TASK_RE_ROOT` overrides for host fixtures/other installations.
Queue and serialize through the existing worker tooling; no other process may open
the project. The template itself does not enqueue a job or touch console hardware.
It does not regenerate names from notes on merge: committed apply files are canonical.

The template lints the ledger before opening the project, locks `/opt/h720/re/apply.lock`, checks completion messages and
`CONFLICT` logs even when headless exits zero, validates export metadata, and stamps
`re/export/knowledge_commit.txt`. Linux `renameat2(RENAME_EXCHANGE)` swaps complete directories
without a missing-path window; the previous snapshot is retained as
`export_previous_<time_ns>`. If exchange is unavailable it fails without changing
the live export. Initial publication is a single directory rename.

Inspect `/opt/h720/re/apply-export.log` after every job. Conflicts save successful
rows but prevent publishing an export; fix the committed knowledge and rerun.
After a crash, inspect/remove a stale lock or move aside `export_new` before
rerunning. Never discard an uninspected generation. Applies are idempotent;
exports always rewrite into the separate staging directory. The PM decides when
to archive old generations. Exports contain game code and stay gitignored.

Targeted host tests (no Ghidra project or hardware):

```sh
python3 -m unittest discover -s tests/host -p test_re_tools.py -v
sh -n tools/re/box_apply_export.sh
# Optional compile-only gate if Ghidra and javac are installed:
TASK_CP=$(find -L /opt/ghidra/current/ -name '*.jar' -print | tr '\n' ':')
TASK_CLASSES=$(mktemp -d)
javac -proc:none -cp "$TASK_CP" -d "$TASK_CLASSES" tools/re/Ghidra*.java
```

Legacy Markdown imports are optional: use `--legacy-notes PATH` with the name importer or trust migration tool when supplying an archived input.
