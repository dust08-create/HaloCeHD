//! The code map on the real tree and on fixtures: the checks of the retired `tests/host/test_codemap.py`,
//! `test_codemap_agents.py` and `test_shape.py` (and the two report tests of `test_ctx_tools.py`), against the Rust
//! port itself (nothing stubbed: each test runs the generator or the check on real or fixture input and mutates only
//! that input).
#![forbid(unsafe_code)]

use std::collections::{BTreeMap, BTreeSet};
use std::path::{Path, PathBuf};
use std::sync::LazyLock;

use build::flavour::CAVE_SIZES;
use codemap::check::{self, Data};
use codemap::json::{self, Value};
use codemap::{cards, descr, hooks, index, py, reports, shape};

/// The synthetic checkout of `tests/host/test_ctx_tools.py` (a frame render module, a helper, timing hooks, a patch
/// table, a map and the memory document).
fn synthetic_tree(name: &str) -> PathBuf {
    let d = tmp(name);
    let put = |rel: &str, text: &str| {
        let p = d.join(rel);
        std::fs::create_dir_all(p.parent().expect("parent")).expect("dir");
        std::fs::write(p, text).expect("write");
    };
    put(
        "src/main.c",
        "/* Synthetic frame render module. */\n#define HIDDEN static\nstatic unsigned char ring[16], spare[32];\nstatic unsigned char staging[64] __attribute__((aligned(8)));\nstruct header { unsigned data; };\n#ifdef TELEM\nstatic int alpha(int x)\n{\n    static unsigned char local_cache[4] = {0,1,2,3};\n    ring[0] = (unsigned char)x;\n    spare[0] += ring[1];\n    return beta(x);\n}\n#else\nstatic int alpha(int x) { return x; }\n#endif\nvoid parent(void) { alpha(3); }\nvoid alloc_boot(void)\n{\n    void *arena;\n    arena = MmAllocateContiguousMemoryEx(4096 * 2, 0, 0xffff, 4096, 4);\n}\nstatic int one(int x) { return x + 1; }\nstatic int two(int x) { return x + 1; }\nstatic int text_a(void) { return consume(\"abcd\"); }\nstatic int text_b(void) { return consume(\"efgh\"); }\nHIDDEN int hidden(void) { return 0; }\n#ifdef TELEM\n#include \"helper.c\"\n#endif\n",
    );
    put(
        "src/helper.c",
        "/* GPU push helper module. */\n#define GOR_SEAM 4\nstatic int beta(int x) { gown_begin(GOR_SEAM); return grandchild(x); }\nstatic int grandchild(int x) { return x * 2; }\n",
    );
    put("src/other.c", "static int beta(int x) { return x - 3; }\n");
    put(
        "src/asm/40_gpu_timing.asm",
        "; Frame timing and hook entries\nGM_WB equ 0\nGM_POST equ 22\nGM_SCOPEA equ 23\nGM_SCOPEB equ 24\nGM_PRESENT equ 25\ngm_post:\n    push dword GM_POST\n    mov eax, [OCC_ring]\n    mov [OCC_spare], eax\n    inc dword [asm_ring]\n    lea ecx, [staging]\n    call OCC_parent\n    mov eax, [map_pool]\n    ret\nGM_THUNK gm_wb, GM_WB, 0x800e0\nasm_ring: times 8 dd 0\nasm_header:\n    dd 0, 0\n    dd 0, 0\nbare_ring resb 128\n",
    );
    put("src/asm/11_patch_table.asm", "; Runtime hooks\n    PATCH_D32 0x12345, 0, gm_post - (0x12344 + 5)\n");
    put("builds/test.map", "-- Symbols\n00000000 00400000 OCC_ring\n00000010 00400010 OCC_parent\n00000020 00400020 map_pool\n");
    put(
        "docs/modules/memory.md",
        "# Render target reuse\n\n## 1. The machinery\nAt POST `gm_post` executes, with `alpha`, `parent` and `seam_post` before HUD.\nThe scene view aliases the live backbuffer. Never sum aliased memory.\n\n## 2. The map\n| id / case | globals | size | memory | written | read | valid | active |\n|---|---|---|---|---|---|---|---|\n| quarter | target | 320x180 | 230 KB | POST | parent | POST to HUD | all |\n\n## 3. Reuse verdicts\nReuse quarter as contrast target only after its last reader.\n",
    );
    d
}

#[test]
fn reports_deterministic_and_small_diagrams() {
    let d = synthetic_tree("reports");
    let first = reports::reports(&index::build(&d, None).expect("index"), check::GENERATOR).expect("reports");
    let again = reports::reports(&index::build(&d, None).expect("index"), check::GENERATOR).expect("reports");
    assert_eq!(first, again);
    assert_eq!(first.len(), 7);
    assert!(first["CALLS.tsv"].contains("caller\tcallee"));
    assert!(first["MODULES.md"].contains("src/helper.c"));
    for report in ["MODULES.md", "PIPELINE.md"] {
        for diagram in first[report].split("```mermaid").skip(1) {
            let content = diagram.split("```").next().unwrap_or("");
            assert!(content.matches("[\"").count() <= 25, "{report}");
        }
    }
    for title in ["render", "SEAM/GEAA", "culler", "telemetry", "governor"] {
        assert!(first["PIPELINE.md"].contains(&format!("## {title}")), "{title}");
    }
    let _ = std::fs::remove_dir_all(&d);
}

#[test]
fn duplicates_preserve_literals() {
    let d = synthetic_tree("duplicates");
    let helpers = &reports::reports(&index::build(&d, None).expect("index"), check::GENERATOR).expect("reports")["HELPERS.md"];
    let dup = helpers.split("## Likely duplicates").nth(1).expect("duplicates section");
    let groups: Vec<&str> = dup.lines().filter(|l| l.starts_with("- identical")).collect();
    assert!(groups.iter().any(|g| g.contains("`one`") && g.contains("`two`")), "{dup}");
    assert!(!groups.iter().any(|g| g.contains("`text_a`") && g.contains("`text_b`")), "{dup}");
    let _ = std::fs::remove_dir_all(&d);
}

fn root() -> PathBuf {
    let p = Path::new(env!("CARGO_MANIFEST_DIR")).join("../../..").canonicalize().expect("repository root");
    // Windows: canonicalize gives a verbatim path that never equals the plain paths the tree walk returns
    match p.to_str().and_then(|s| s.strip_prefix(r"\\?\")) {
        Some(plain) => PathBuf::from(plain),
        None => p,
    }
}

/// The page data of the tree, built once per test binary.
static DATA: LazyLock<Data> = LazyLock::new(|| check::load(&root()).expect("the tree's code map loads"));

fn data() -> Data {
    DATA.clone()
}

fn tmp(name: &str) -> PathBuf {
    let d = std::env::temp_dir().join(format!("codemap-test-{name}-{}", std::process::id()));
    let _ = std::fs::remove_dir_all(&d);
    std::fs::create_dir_all(&d).expect("temp dir");
    d
}

fn verify_err(d: &Data) -> String {
    match check::verify(d) {
        Ok(n) => panic!("verify passed ({n} links) on mutated data"),
        Err(e) => e,
    }
}

#[test]
fn fresh_complete_map() {
    let o = check::check(&root());
    assert!(o.ok, "{}", o.lines.join("\n"));
    assert!(o.lines[0].starts_with("codemap OK:"), "{}", o.lines[0]);
    assert!(!o.stale_sizes);
}

#[test]
fn artifact_links_and_embedded_code() {
    let d = &*DATA;
    let links = check::verify(d).expect("verify");
    assert!(links > d.recs.list.len(), "{links} links for {} records", d.recs.list.len());
    for r in d.recs.list.iter().filter(|r| r.kind == "function") {
        let f = r.file.as_deref().expect("function file");
        let source = py::splitlines(&d.ix.files[f].text);
        assert!(r.line >= 1 && r.end <= source.len() && r.line <= r.end, "{}", r.id);
        assert!(!source[r.line - 1..r.end].is_empty(), "{}", r.id);
    }
}

#[test]
fn dead_data_arrow_is_rejected() {
    let mut d = data();
    let to = d.flow.get_mut("edges").and_then(|e| e.idx_mut(0)).and_then(|e| e.get_mut("to")).expect("a flow edge");
    *to = Value::Str("missing-phase".into());
    let e = verify_err(&d);
    assert!(e.contains("dead map links") && e.contains("phase:missing-phase"), "{e}");
}

#[test]
fn each_view_rejects_missing_symbols() {
    for kind in ["call", "branch", "memory", "operation", "unknown", "chart"] {
        let mut d = data();
        let v = &mut d.views;
        match kind {
            "call" => v.edges[0].target = "missing-symbol".into(),
            "branch" => {
                v.branches.iter_mut().find(|(_, rows)| !rows.is_empty()).expect("a branch").1[0].taken.push("missing-symbol".into());
            }
            "memory" => v.memory[0].allocated.push(codemap::model::MemSite {
                symbol: "missing-symbol".into(),
                file: String::new(),
                line: 0,
                badges: vec![],
            }),
            "operation" => v.operations[0].buffers.push("missing-symbol".into()),
            "unknown" => v.unknown[0].symbol = "missing-symbol".into(),
            _ => v.charts.iter_mut().find(|(c, _)| c == "frame").expect("frame chart").1[0][0] = "missing-symbol".into(),
        }
        let e = verify_err(&d);
        assert!(e.contains("dead map links") && e.contains("missing-symbol"), "{kind}: {e}");
    }
}

#[test]
fn truncated_function_source_is_rejected() {
    let mut d = data();
    let r = d.recs.list.iter_mut().find(|r| r.kind == "function").expect("a function");
    r.end = py::splitlines(&DATA.ix.files[r.file.as_deref().expect("file")].text).len() + 1;
    assert!(verify_err(&d).contains("missing/truncated source"));
}

#[test]
fn missing_module_shape_fails() {
    let mut d = data();
    d.shape.modules.retain(|(m, _)| m != "shadows");
    assert!(verify_err(&d).contains("no shape data"));
}

fn fixture_index(sources: &[(&str, &str)]) -> index::Index {
    let s: BTreeMap<String, String> = sources.iter().map(|(k, v)| ((*k).to_owned(), (*v).to_owned())).collect();
    index::build(&root(), Some(&s)).expect("fixture index")
}

#[test]
fn buffers_are_named_storage_not_registers_temporaries_or_calls() {
    let ix = fixture_index(&[
        (
            "src/map_fixture.c",
            "static void *saved;\nstatic void *buffer_ptr;\nvoid allocate(void) {\n    void *temporary = malloc(16);\n    malloc(32);\n    saved = malloc(64);\n    saved = malloc(128);\n    buffer_ptr = malloc(256);\n}\nvoid other_scope(void) { void *scratch = malloc(8); }\n",
        ),
        ("src/map_other.c", "void unrelated(void) {\n    static char scratch[16];\n}\n"),
        (
            "src/map_fixture.asm",
            "named: dd 0\nstart:\n    call salloc\n    mov edi, eax\n    call salloc\n    mov [edi], eax\n    call salloc\n    mov [named], eax\n    call salloc\n    mov [named], eax\n    ret\n",
        ),
    ]);
    let res: Vec<(&str, &str)> = ix.resources.iter().map(|r| (r.file.as_str(), r.name.as_str())).collect();
    let set: BTreeSet<(&str, &str)> = res.iter().copied().collect();
    let want = BTreeSet::from([
        ("src/map_fixture.c", "saved"),
        ("src/map_fixture.c", "buffer_ptr"),
        ("src/map_other.c", "scratch"),
        ("src/map_fixture.asm", "named"),
    ]);
    assert_eq!(set, want);
    assert_eq!(res.len(), set.len());
    let mut alloc: Vec<&str> = ix.resources.iter().filter(|r| r.kind.starts_with("allocation")).map(|r| r.name.as_str()).collect();
    alloc.sort_unstable();
    assert_eq!(alloc, ["named", "saved"]);
}

#[test]
fn allocation_result_cannot_cross_call_branch_or_return_register_overwrite() {
    for barrier in ["call unrelated", "jmp elsewhere", "mov eax, 0", "ret"] {
        let asm = format!("start:\n    call salloc\n    {barrier}\n    mov [OCC_saved], eax\n");
        let ix = fixture_index(&[("src/map_fixture.c", "static void *saved;\n"), ("src/map_fixture.asm", &asm)]);
        assert!(!ix.resources.iter().any(|r| r.kind.starts_with("allocation")), "{barrier}");
    }
    // the same shape without a barrier is an allocation (the fixture can fail)
    let ix = fixture_index(&[
        ("src/map_fixture.c", "static void *saved;\n"),
        ("src/map_fixture.asm", "start:\n    call salloc\n    mov [OCC_saved], eax\n"),
    ]);
    assert!(ix.resources.iter().any(|r| r.kind.starts_with("allocation")));
}

#[test]
fn measured_partition_and_coverage() {
    let r = root();
    let m = shape::read_sizes(&r).expect("sizes.tsv");
    let names: Vec<String> = descr::modules(&r).expect("modules").into_iter().map(|(m, _)| m).collect();
    assert_eq!(shape::attribution_errors(&m, &names), Vec::<String>::new());
    let b = m.build("release").expect("release");
    assert_eq!(b.spans.iter().map(|s| s.bytes).sum::<i128>(), b.num("used"));
    // size-independent: release bytes have no limit (D-arch-13), so no literal pins
    assert!(b.num("used") <= b.num("capacity"));
    let cave = CAVE_SIZES.iter().find(|(f, _)| *f == "release").expect("release cave").1;
    assert_eq!(b.num("capacity"), i128::from(cave));
    // every span's evidence (the page links docs/codemap/sizes.tsv#L<line>) exists and names that span
    let evidence = r.join(shape::SIZES);
    assert!(evidence.is_file(), "{}", evidence.display());
    let rows: Vec<String> = py::read_text(&evidence).expect("sizes.tsv").lines().map(str::to_owned).collect();
    for s in &b.spans {
        assert!(rows.get(s.line - 1).is_some_and(|l| l.contains(&s.name)), "evidence line {} for {}", s.line, s.name);
    }
    let mut low = m.clone();
    for (n, b) in &mut low.builds {
        if n == "release" {
            for s in &mut b.spans {
                if s.module == "culler" {
                    s.module = "unattributed".into();
                }
            }
        }
    }
    assert!(shape::attribution_errors(&low, &names).contains(&"release attribution coverage below 90%".to_owned()));
    let mut gap = m.clone();
    gap.builds.iter_mut().find(|(n, _)| n == "release").expect("release").1.spans[0].bytes += 1;
    assert!(shape::attribution_errors(&gap, &names).iter().any(|e| e.contains("partition")));
}

#[test]
fn size_table_round_trip_keeps_partitions_and_row_links() {
    let m = shape::read_sizes(&root()).expect("sizes.tsv");
    let d = tmp("sizes");
    std::fs::create_dir_all(d.join("docs/codemap")).expect("dir");
    let text = shape::sizes_text(&m);
    std::fs::write(d.join(shape::SIZES), &text).expect("write");
    let again = shape::read_sizes(&d).expect("re-read");
    assert_eq!(m, again);
    let rows: Vec<&str> = text.lines().collect();
    for (_, b) in &again.builds {
        assert_eq!(b.spans.iter().map(|s| s.bytes).sum::<i128>(), b.num("used"));
        for s in &b.spans {
            assert!(rows[s.line - 1].contains(&s.name), "{} not on line {}", s.name, s.line);
        }
    }
    let _ = std::fs::remove_dir_all(&d);
}

#[test]
fn capture_reads_builds_and_writes_only_compact_input() {
    let d = tmp("capture");
    for sub in ["builds", "docs/modules", "docs/codemap"] {
        std::fs::create_dir_all(d.join(sub)).expect("dir");
    }
    std::fs::write(d.join("docs/modules/modules.json"), r#"{"fixture": ["src/fixture.*"]}"#).expect("modules");
    std::fs::create_dir_all(d.join("src")).expect("src");
    std::fs::write(d.join("src/fixture.c"), "void unit(void) {}\n").expect("source");
    for (suffix, flavour) in [("r", "release"), ("p", "playtest"), ("", "telem"), ("s", "study"), ("pta", "ptagent")] {
        let stem = d.join(format!("builds/test{suffix}"));
        let manifest = format!(
            r#"{{"flags": {{"flavour": "{flavour}"}}, "cave_used": 32, "cave_size": 64, "asm_used": 8, "occ_size": 16, "commit": "fixture"}}"#
        );
        std::fs::write(stem.with_extension("json"), manifest).expect("json");
        std::fs::write(stem.with_extension("map"), "00000010  OCC_OFF\nSection .text\n00000000 003B5000 unit\n").expect("map");
        std::fs::write(stem.with_extension("nm"), "003b5010 T unit\n").expect("nm");
    }
    let wrote = check::write_sizes(&d, "test", None).expect("capture");
    assert_eq!(wrote.len(), 1);
    let m = shape::read_sizes(&d).expect("read back");
    let builds: BTreeSet<&str> = m.builds.iter().map(|(n, _)| n.as_str()).collect();
    assert_eq!(builds, BTreeSet::from(["release", "playtest", "telem", "study", "ptagent"]));
    let listed: Vec<PathBuf> = std::fs::read_dir(d.join("docs/codemap")).expect("ls").flatten().map(|e| e.path()).collect();
    assert_eq!(listed, [d.join(shape::SIZES)]);
    assert_eq!(m.build("release").expect("release").spans.iter().map(|s| s.bytes).sum::<i128>(), 32);
    // a separate builds directory (the --fix-codemap worktree) reads the same files
    let elsewhere = tmp("capture-builds");
    std::fs::rename(d.join("builds"), elsewhere.join("b")).expect("move builds");
    std::fs::remove_file(d.join(shape::SIZES)).expect("rm");
    check::write_sizes(&d, "test", Some(&elsewhere.join("b"))).expect("capture from a builds dir");
    assert_eq!(shape::read_sizes(&d).expect("read"), m);
    let _ = std::fs::remove_dir_all(&d);
    let _ = std::fs::remove_dir_all(&elsewhere);
}

#[test]
fn cards_are_small_complete_renderings_and_can_add_contract() {
    let d = &*DATA;
    for (m, text) in check::all_cards(d).expect("cards") {
        assert!(py::len(&text) < check::CARD_LIMIT, "{m}");
        let committed = py::read_text(&root().join(format!("docs/codemap/cards/{m}.md"))).expect("committed card");
        assert_eq!(text, committed, "{m}");
    }
    let text = cards::card(&d.recs, &d.views, &d.shape, "shadows", Some("shd_walk_begin")).expect("contract");
    for marker in ["## Contract: shd_walk_begin", "- Callers:", "- Callees:", "shd_S", "64 B"] {
        assert!(text.contains(marker), "{marker}");
    }
    assert_ne!(text, cards::card(&d.recs, &d.views, &d.shape, "shadows", None).expect("card"));
}

#[test]
fn offline_hooks_keep_paths_and_detect_tree_change() {
    let d = &*DATA;
    let committed = hooks::read_hooks(&d.ix.root).expect("hooks.tsv");
    // offline (use_export false): the derivation never reads re/export, and still reproduces the committed table
    let (text, _) = check::hooks_text(d, false).expect("derive");
    assert_eq!(text, hooks::table(&committed));
    let mut changed = data();
    let id = changed.flow.get_mut("phases").and_then(|p| p.idx_mut(0)).and_then(|p| p.get_mut("id")).expect("a phase");
    *id = Value::Str("new-setup".into());
    assert_ne!(check::hooks_text(&changed, false).expect("derive").0, text);
    let path = |r: &hooks::Row| r.get("stock_path").cloned().unwrap_or_default();
    assert!(committed.iter().any(|r| !path(r).is_empty()));
    assert!(committed.iter().all(|r| path(r).split(" -> ").count() <= 4));
    assert_eq!(committed.iter().filter(|r| r.get("module").map(String::as_str) == Some("shadows")).count(), 9);
}

fn figures() -> Vec<(String, Value)> {
    let r = root();
    descr::modules(&r)
        .expect("modules")
        .into_iter()
        .map(|(m, _)| {
            let v = json::parse(&py::read_text(&r.join(format!("docs/codemap/figures/{m}.json"))).expect("figure")).expect("json");
            (m, v)
        })
        .collect()
}

fn figure_mut<'a>(figs: &'a mut [(String, Value)], module: &str) -> &'a mut Value {
    &mut figs.iter_mut().find(|(m, _)| m == module).expect("module figure").1
}

#[test]
fn all_figure_claims_have_current_source_anchors() {
    let figs = figures();
    assert_eq!(shape::validate_figures(&DATA.ix, &figs).expect("validate"), Vec::<String>::new());
    for (m, spec) in &figs {
        if spec.get("skip").truthy() {
            assert!(["stock", "hal", "gate", "profiling", "ui"].contains(&m.as_str()), "{m} skips its figure");
        } else {
            let kinds: Vec<&str> = spec.get("figures").arr().iter().map(|f| f.get("kind").str()).collect();
            assert!(kinds.contains(&"pipeline") && kinds.contains(&"comparison"), "{m}");
        }
    }
}

#[test]
fn deleted_symbol_or_address_in_a_figure_fails() {
    for (key, value) in [("symbol", "not_a_real_shape_symbol"), ("address", "0xDEADBEEF")] {
        let mut figs = figures();
        let c = figure_mut(&mut figs, "shadows")
            .get_mut("figures")
            .and_then(|f| f.idx_mut(0))
            .and_then(|f| f.get_mut("nodes"))
            .and_then(|n| n.idx_mut(0))
            .and_then(|n| n.get_mut("citations"))
            .and_then(|c| c.idx_mut(0))
            .expect("a node citation");
        if let Value::Obj(o) = c {
            o.retain(|(k, _)| k != key);
            o.push((key.to_owned(), Value::Str(value.to_owned())));
        }
        assert!(!shape::validate_figures(&DATA.ix, &figs).expect("validate").is_empty(), "{key}");
    }
}

/// The Rust citations of the tooling and gate figures survive an ordinary edit: with a line inserted below each
/// cited file's module doc (above every function the figures describe) the figures still validate.
#[test]
fn rust_figure_citations_survive_an_inserted_line() {
    let figs: Vec<(String, Value)> = figures().into_iter().filter(|(m, _)| m == "tooling" || m == "gate").collect();
    assert_eq!(figs.len(), 2);
    let mut cited = BTreeSet::new();
    for (_, spec) in &figs {
        collect_rust_files(spec, &mut cited);
    }
    assert!(cited.contains("gate/crates/ctx/src/page.rs"), "{cited:?}");
    let t = tmp("rust-anchors");
    for rel in &cited {
        let text = std::fs::read_to_string(root().join(rel)).expect("cited file");
        let (first, rest) = text.split_once('\n').expect("more than one line");
        let dest = t.join(rel);
        std::fs::create_dir_all(dest.parent().expect("parent")).expect("mkdir");
        std::fs::write(dest, format!("{first}\n//! (an inserted line)\n{rest}")).expect("write");
    }
    let mut ix = DATA.ix.clone();
    ix.root.clone_from(&t);
    assert_eq!(shape::validate_figures(&ix, &figs).expect("validate"), Vec::<String>::new());
    let _ = std::fs::remove_dir_all(&t);
}

fn collect_rust_files(v: &Value, out: &mut BTreeSet<String>) {
    match v {
        Value::Obj(o) => {
            if let Some(f) = v.get("file").as_str().filter(|f| Path::new(f).extension().is_some_and(|e| e == "rs")) {
                out.insert(f.to_owned());
            }
            for (_, x) in o {
                collect_rust_files(x, out);
            }
        }
        Value::Arr(a) => a.iter().for_each(|x| collect_rust_files(x, out)),
        _ => {}
    }
}

/// Removes the pristine trees that earlier test processes left in the temp dir (a static cannot drop at exit): those
/// untouched for an hour. The files are read-only, so the flag is cleared first. Errors are ignored, because a
/// concurrent run may own a younger tree.
fn remove_stale_pristine() {
    fn writable(dir: &Path) {
        for e in std::fs::read_dir(dir).into_iter().flatten().flatten() {
            let p = e.path();
            if p.is_dir() {
                writable(&p);
            } else if let Ok(m) = std::fs::metadata(&p) {
                let mut perm = m.permissions();
                #[allow(clippy::permissions_set_readonly_false)]
                perm.set_readonly(false);
                let _ = std::fs::set_permissions(&p, perm);
            }
        }
    }
    let hour = std::time::Duration::from_secs(3600);
    for e in std::fs::read_dir(std::env::temp_dir()).into_iter().flatten().flatten() {
        let p = e.path();
        let old = e.metadata().and_then(|m| m.modified()).ok().and_then(|t| t.elapsed().ok()).is_some_and(|age| age > hour);
        if old && p.is_dir() && e.file_name().to_string_lossy().starts_with("codemap-test-pristine-") {
            writable(&p);
            let _ = std::fs::remove_dir_all(&p);
        }
    }
}

/// The tree's files (tracked and new, not ignored), copied once per test process: the pristine tree no test writes.
static PRISTINE: LazyLock<(PathBuf, Vec<String>)> = LazyLock::new(|| {
    remove_stale_pristine();
    let t = tmp("pristine");
    let out = std::process::Command::new("git")
        .args(["ls-files", "-z", "--cached", "--others", "--exclude-standard"])
        .current_dir(root())
        .output()
        .expect("git ls-files");
    let listing = String::from_utf8(out.stdout).expect("utf8 paths");
    let rels: Vec<String> = listing.split('\0').filter(|r| !r.is_empty() && root().join(r).is_file()).map(str::to_owned).collect();
    let dirs: BTreeSet<PathBuf> = rels.iter().map(|rel| t.join(rel).parent().expect("parent").to_path_buf()).collect();
    for dir in &dirs {
        std::fs::create_dir_all(dir).expect("dir");
    }
    // the first test of every process waits for this copy, and each fresh file is slow to write (the virus scanner): in parallel
    let workers = 8;
    std::thread::scope(|s| {
        for w in 0..workers {
            let (t, rels) = (&t, &rels);
            s.spawn(move || {
                for rel in rels.iter().skip(w).step_by(workers) {
                    let (from, to) = (root().join(rel), t.join(rel));
                    std::fs::copy(&from, &to).expect("copy");
                    if !rel.starts_with("docs/") {
                        // linked into every test tree: read-only, so a write through a link fails instead of spreading
                        let mut perm = std::fs::metadata(&to).expect("metadata").permissions();
                        perm.set_readonly(true);
                        std::fs::set_permissions(&to, perm).expect("read-only");
                    }
                }
            });
        }
    });
    (t, rels)
});

/// A copy of the tree's files (tracked and new, not ignored) to mutate. The code map writes only under `docs/`, so
/// those files are copied from the pristine tree; every other file (`src/`, `gate/`, `tools/`, `tests/`, `re/`, the
/// root files) is a hard link to the pristine one (a copy where linking fails): read-only, so a test that edits one
/// goes through `rewrite`, which replaces the link. A fresh file is slow to read once (the virus scanner), a link is
/// not, which is why the copy is kept small.
fn copy_tree(name: &str) -> PathBuf {
    let t = tmp(name);
    let (pristine, rels) = &*PRISTINE;
    let mut made = BTreeSet::new();
    for rel in rels {
        let (from, to) = (pristine.join(rel), t.join(rel));
        let dir = to.parent().expect("parent");
        if made.insert(dir.to_path_buf()) {
            std::fs::create_dir_all(dir).expect("dir");
        }
        if rel.starts_with("docs/") || std::fs::hard_link(&from, &to).is_err() {
            std::fs::copy(&from, &to).expect("copy");
        }
    }
    t
}

/// #74: derived files that fell behind the tree are line-number drift: `--check` says so, `fix_drift` regenerates them
/// and the map is clean again, byte-identical to the committed one.
#[test]
fn drift_only_is_regenerated() {
    let t = copy_tree("drift");
    let sym = t.join("docs/codemap/SYMBOLS.tsv");
    let good = std::fs::read(&sym).expect("SYMBOLS.tsv");
    let mut bad = good.clone();
    bad.extend_from_slice(b"a stale row\n");
    std::fs::write(&sym, &bad).expect("write");
    let o = check::check(&t);
    assert!(!o.ok && o.drift_only && !o.stale_sizes, "{}", o.lines.join("\n"));
    assert!(o.lines.iter().any(|l| l.starts_with("fix:") && l.contains("codemap --write")), "{:?}", o.lines);
    let fixed = check::fix_drift(&t);
    assert!(fixed.ok && fixed.regenerated >= 1, "{}", fixed.lines.join("\n"));
    assert_eq!(std::fs::read(&sym).expect("SYMBOLS.tsv"), good);
    // a clean map is left alone
    assert_eq!(check::fix_drift(&t).regenerated, 0);
    let _ = std::fs::remove_dir_all(&t);
}

/// #491: a union merge leaves two `@tag`/`@commit` rows for one build; `--check` must refuse that sizes.tsv and name the fix.
#[test]
fn duplicated_sizes_rows_fail_the_check() {
    let t = copy_tree("sizes-dup");
    let path = t.join(shape::SIZES);
    let good = std::fs::read_to_string(&path).expect("sizes.tsv");
    let ok = check::check(&t);
    assert!(ok.ok, "{}", ok.lines.join("
"));
    let row = good.lines().find(|l| l.contains("\t@tag\t")).expect("@tag row");
    std::fs::write(&path, good.replacen(row, &format!("{row}
{row}"), 1)).expect("write");
    let o = check::check(&t);
    assert!(!o.ok, "{}", o.lines.join("
"));
    assert!(o.lines.iter().any(|l| l.contains("rows differ from their own round trip")), "{:?}", o.lines);
    assert!(o.lines.iter().any(|l| l.starts_with("fix:") && l.contains("--fix-codemap")), "{:?}", o.lines);
    let _ = std::fs::remove_dir_all(&t);
}

/// #497: a card of 6000 characters or more fails `--check` with a fix line (a purpose too long to trim drives the real check).
#[test]
fn oversize_card_fails_the_check() {
    let t = copy_tree("card-size");
    assert!(check::check(&t).ok, "clean copy");
    let doc = t.join("docs/modules/culler.md");
    let good = std::fs::read_to_string(&doc).expect("culler.md");
    let long = "Decide filler words that nobody trims. ".repeat(80);
    std::fs::write(&doc, good.replacen("## Purpose

", &format!("## Purpose

{long}
"), 1)).expect("write");
    let o = check::check(&t);
    assert!(!o.ok, "{}", o.lines.join("
"));
    assert!(o.lines.iter().any(|l| l.contains("card too long: culler") && l.contains("fix:")), "{:?}", o.lines);
    let _ = std::fs::remove_dir_all(&t);
}

/// Shifts the first cited line of `rel` (a docs/codemap json file) by `by`, as an edit above the cited text would.
fn shift_first_citation(t: &Path, rel: &str, by: usize) -> Vec<u8> {
    let p = t.join(rel);
    let good = std::fs::read(&p).expect("json");
    let text = String::from_utf8(good.clone()).expect("utf8");
    let at = text.find("\"line\": ").expect("a citation") + 8;
    let end = at + text[at..].find(|c: char| !c.is_ascii_digit()).expect("digits");
    let n: usize = text[at..end].parse().expect("line number");
    std::fs::write(&p, format!("{}{}{}", &text[..at], n + by, &text[end..])).expect("write");
    good
}

/// #155: cited lines in flow.json and the figures that went stale are renumbered by `fix_drift` from their text, on
/// an uncommitted tree (this copy has no git at all), and `--check` names that command.
#[test]
fn stale_figure_and_flow_citations_are_renumbered() {
    let t = copy_tree("cites");
    let fig = std::fs::read_dir(t.join("docs/codemap/figures"))
        .expect("figures")
        .flatten()
        .map(|e| format!("docs/codemap/figures/{}", e.file_name().to_string_lossy()))
        .find(|f| std::fs::read_to_string(t.join(f)).is_ok_and(|s| s.contains("\"line\": ")))
        .expect("a figure with a citation");
    let good_fig = shift_first_citation(&t, &fig, 7);
    let good_flow = shift_first_citation(&t, "docs/codemap/flow.json", 5);
    let o = check::check(&t);
    assert!(!o.ok && !o.drift_only, "{}", o.lines.join("\n"));
    assert!(o.lines.iter().any(|l| l.starts_with("fix:") && l.contains("--fix-drift")), "{:?}", o.lines);
    let fixed = check::fix_drift(&t);
    assert!(fixed.ok, "{}", fixed.lines.join("\n"));
    assert_eq!(fixed.regenerated, 2, "{}", fixed.lines.join("\n"));
    assert_eq!(std::fs::read(t.join(&fig)).expect("fig"), good_fig);
    assert_eq!(std::fs::read(t.join("docs/codemap/flow.json")).expect("flow"), good_flow);
    // a citation whose text is gone is not drift: left alone, still an error
    let p = t.join("docs/codemap/flow.json");
    let text = std::fs::read_to_string(&p).expect("flow");
    let gone = text.replacen("\"text\": \"", "\"text\": \"no such line in the file: ", 1);
    std::fs::write(&p, gone).expect("write");
    assert!(!check::fix_drift(&t).ok);
    let _ = std::fs::remove_dir_all(&t);
}

/// #211: a stale citation in overview.json is re-anchored like flow.json and the figures.
#[test]
fn overview_citations_are_reanchored() {
    let t = tmp("cites_overview");
    let put = |rel: &str, text: &str| {
        let p = t.join(rel);
        std::fs::create_dir_all(p.parent().expect("parent")).expect("dir");
        std::fs::write(p, text).expect("write");
    };
    put("src/x.c", "int a;\nint b;\nint c;\nvoid seam_post(void) {}\n");
    let ov = "{\"c\": {\"file\": \"src/x.c\", \"line\": 2, \"symbol\": \"seam_post\", \"text\": \"void seam_post(void)\"}}\n";
    put("docs/codemap/overview.json", ov);
    let r = codemap::cites::reanchor(&t).expect("reanchor");
    assert!(r.ambiguous.is_empty(), "{r:?}");
    assert_eq!(r.moved.len(), 1, "{r:?}");
    let after = std::fs::read_to_string(t.join("docs/codemap/overview.json")).expect("overview");
    assert_eq!(after, ov.replacen("\"line\": 2", "\"line\": 4", 1));
    let _ = std::fs::remove_dir_all(&t);
}

/// #211 review: the real overview.json (citations carry a `symbol`) is re-anchored after a shifted citation.
#[test]
fn real_overview_citation_is_reanchored() {
    let t = copy_tree("cites_real_overview");
    let good = shift_first_citation(&t, "docs/codemap/overview.json", 5);
    let r = codemap::cites::reanchor(&t).expect("reanchor");
    assert!(r.ambiguous.is_empty(), "{r:?}");
    assert_eq!(r.moved.len(), 1, "{r:?}");
    assert_eq!(std::fs::read(t.join("docs/codemap/overview.json")).expect("overview"), good);
    let _ = std::fs::remove_dir_all(&t);
}

/// #155 review: a citation whose text is on several other lines (a prototype and its definition) is never moved to
/// the nearest one; `reanchor` names the candidates and leaves the file alone. A text on exactly one line still moves.
#[test]
fn duplicate_text_citations_are_not_guessed() {
    let t = tmp("cites_dup");
    let put = |rel: &str, text: &str| {
        let p = t.join(rel);
        std::fs::create_dir_all(p.parent().expect("parent")).expect("dir");
        std::fs::write(p, text).expect("write");
    };
    put("src/x.c", "void f(void) {}\nint a;\nint b;\nint c;\nint d;\nint e;\nvoid f(void) {}\nint only_here;\n");
    let cite = |line: u32, text: &str| format!("{{\"file\": \"src/x.c\", \"line\": {line}, \"text\": \"{text}\"}}");
    let flow = format!("[{}, {}, {}]\n", cite(3, "void f(void)"), cite(3, "only_here"), cite(1, "void f(void)"));
    put("docs/codemap/flow.json", &flow);
    let r = codemap::cites::reanchor(&t).expect("reanchor");
    assert_eq!(r.ambiguous.len(), 1, "{r:?}");
    assert!(r.ambiguous[0].contains("ambiguous: 2 candidates at lines 1, 7"), "{r:?}");
    let after = std::fs::read_to_string(t.join("docs/codemap/flow.json")).expect("flow");
    assert_eq!(after, flow.replacen("\"line\": 3, \"text\": \"only_here\"", "\"line\": 8, \"text\": \"only_here\"", 1));
    let _ = std::fs::remove_dir_all(&t);
}

/// #185: a figure citation whose text is on a forward prototype and on the definition moves to the definition; two
/// definitions stay ambiguous. A moved function plus a new prototype is fixed in one run.
#[test]
fn prototype_and_definition_resolve_to_the_definition() {
    let t = tmp("cites_proto");
    let put = |rel: &str, text: &str| {
        let p = t.join(rel);
        std::fs::create_dir_all(p.parent().expect("parent")).expect("dir");
        std::fs::write(p, text).expect("write");
    };
    // the function moved down (cited line 2 is now blank-ish) and a prototype of it was added at the top
    put("src/hang.c", "static void dump(int a);\nint a;\nint b;\nint c;\nstatic void dump(int a) {\n    dump(1);\n}\n");
    let cite = |line: u32, text: &str| format!("{{\"file\": \"src/hang.c\", \"line\": {line}, \"text\": \"{text}\"}}");
    let fig = format!("[{}, {}]\n", cite(2, "static void dump(int a)"), cite(2, "    dump(1);"));
    put("docs/codemap/figures/crash.json", &fig);
    let r = codemap::cites::reanchor(&t).expect("reanchor");
    assert!(r.ambiguous.is_empty(), "{r:?}");
    let after = std::fs::read_to_string(t.join("docs/codemap/figures/crash.json")).expect("fig");
    assert_eq!(
        after,
        fig.replacen("\"line\": 2, \"text\": \"static", "\"line\": 5, \"text\": \"static", 1).replacen(
            "\"line\": 2, \"text\": \"    dump",
            "\"line\": 6, \"text\": \"    dump",
            1
        )
    );
    let _ = std::fs::remove_dir_all(&t);
}

/// #155: a missing description is reported with the exact tab-separated row to add.
#[test]
fn missing_description_prints_the_row_to_add() {
    let t = copy_tree("missing_row");
    let p = t.join("docs/codemap/descriptions.tsv");
    let text = std::fs::read_to_string(&p).expect("descriptions.tsv");
    let mut lines: Vec<&str> = text.lines().collect();
    let gone = lines.remove(2);
    let id = gone.split('\t').next().expect("id");
    let kind = gone.split('\t').nth(1).expect("kind");
    std::fs::write(&p, lines.join("\n") + "\n").expect("write");
    let o = check::check(&t);
    assert!(o.lines.iter().any(|l| l.contains("descriptions.tsv") && l.contains("add these rows")), "{}", o.lines.join("\n"));
    assert!(o.lines.iter().any(|l| l.trim_start().starts_with(&format!("{id}\t{kind}\t"))), "{}", o.lines.join("\n"));
    let e = check::write_all(&t).expect_err("write must fail");
    assert!(e.contains(&format!("{id}\t{kind}\t")), "{e}");
    let _ = std::fs::remove_dir_all(&t);
}

/// #74: a missing description is not drift (it needs an author), `--check` lists every one, and so does `--write`
/// (it used to name only the first).
#[test]
fn missing_descriptions_are_not_drift_and_all_listed() {
    let t = copy_tree("missing");
    let p = t.join("docs/codemap/descriptions.tsv");
    let text = std::fs::read_to_string(&p).expect("descriptions.tsv");
    let mut lines: Vec<&str> = text.lines().collect();
    assert!(lines.len() > 4);
    let (r1, r2) = (lines.remove(2), lines.remove(2));
    std::fs::write(&p, lines.join("\n") + "\n").expect("write");
    let o = check::check(&t);
    assert!(!o.ok && !o.drift_only, "{}", o.lines.join("\n"));
    let missing = o.lines.iter().filter(|l| l.contains("missing description:")).count();
    assert!(missing >= 2, "{}", o.lines.join("\n"));
    assert!(!check::fix_drift(&t).ok, "a missing description must not be papered over");
    let e = check::write_all(&t).expect_err("write must fail");
    assert_eq!(e.matches("missing description:").count(), missing, "write lists all, check lists {missing}: {e} (rows {r1:?} {r2:?})");
    let _ = std::fs::remove_dir_all(&t);
}

/// #498: the rows printed for a missing description carry the routine's leading comment as the agent-text DRAFT and the
/// owner-text placeholder; the two texts differ, the file is not written, and the rows pasted unchanged still fail.
#[test]
fn missing_description_rows_carry_the_leading_comment_as_a_draft() {
    let t = copy_tree("draft");
    let p = t.join("docs/codemap/descriptions.tsv");
    let text = std::fs::read_to_string(&p).expect("descriptions.tsv");
    let kept: Vec<&str> = text.lines().filter(|l| !l.starts_with("function:")).collect();
    assert!(kept.len() < text.lines().count());
    std::fs::write(&p, kept.join("\n") + "\n").expect("write");
    let before = std::fs::read(&p).expect("read");
    let o = check::check(&t);
    let rows: Vec<&String> = o.lines.iter().filter(|l| l.trim_start().starts_with("function:")).collect();
    assert!(!rows.is_empty(), "{}", o.lines.join("\n"));
    assert!(o.lines.iter().any(|l| l.contains("write the OWNER text yourself")), "the field to write is named");
    let drafted: Vec<&&String> = rows.iter().filter(|r| r.contains("DRAFT, rewrite: ")).collect();
    assert!(!drafted.is_empty(), "some routine has a leading comment: {}", o.lines.join("\n"));
    for r in &drafted {
        let f: Vec<&str> = r.trim_start().split('\t').collect();
        assert_eq!(f.len(), 4, "{r}");
        assert_eq!(f[2], descr::PLACEHOLDERS[0], "the owner text stays the placeholder: {r}");
        assert_ne!(f[2], f[3]);
    }
    assert_eq!(std::fs::read(&p).expect("read"), before, "the check never writes rows");
    // an owner text written but the DRAFT kept as the agent text still fails
    let d = drafted[0].trim_start().split('\t').collect::<Vec<_>>();
    let half = format!("{}{}\t{}\tWrites the thing for the player.\t{}\n", kept.join("\n") + "\n", d[0], d[1], d[3]);
    std::fs::write(&p, half).expect("write");
    let o = check::check(&t);
    assert!(o.lines.iter().any(|l| l.contains("unrewritten DRAFT description")), "{}", o.lines.join("\n"));
    // pasting the printed rows unchanged still fails as placeholders
    let mut pasted = kept.join("\n") + "\n";
    for r in &rows {
        pasted += r.trim_start();
        pasted.push('\n');
    }
    std::fs::write(&p, pasted).expect("write");
    let o = check::check(&t);
    assert!(o.lines.iter().any(|l| l.contains("placeholder description: function:")), "{}", o.lines.join("\n"));
    let _ = std::fs::remove_dir_all(&t);
}

#[test]
fn changed_caption_evidence_fails() {
    let mut figs = figures();
    let t = figure_mut(&mut figs, "memory")
        .get_mut("figures")
        .and_then(|f| f.idx_mut(0))
        .and_then(|f| f.get_mut("citations"))
        .and_then(|c| c.idx_mut(0))
        .and_then(|c| c.get_mut("text"))
        .expect("a caption citation");
    *t = Value::Str("a deleted source line".into());
    assert_ne!(shape::validate_figures(&DATA.ix, &figs).expect("validate"), [] as [std::string::String; 0]);
}

/// Writes `bytes` as a new file at `p`: the old file is unlinked first, so a hard link to the pristine tree is
/// replaced, never written through (a write through it would change every other test's tree).
fn rewrite(p: &Path, bytes: &[u8]) {
    std::fs::remove_file(p).expect("unlink");
    std::fs::write(p, bytes).expect("write");
}

/// Applies a source rename to every file under `dir`, as an editor's whole-word replace would (its own regex, not the
/// code under test).
fn rename_in_src(dir: &Path, old: &str, new: &str) -> usize {
    let re = regex::Regex::new(&format!(r"\b{old}\b")).expect("regex");
    let mut changed = 0;
    for e in std::fs::read_dir(dir).expect("dir").flatten() {
        let p = e.path();
        if p.is_dir() {
            changed += rename_in_src(&p, old, new);
        } else if let Ok(text) = std::fs::read_to_string(&p)
            && re.is_match(&text)
        {
            rewrite(&p, re.replace_all(&text, new).as_bytes());
            changed += 1;
        }
    }
    changed
}

/// #193: a function renamed in src/ is one command for the code map. The tree is the real one; `hg_sec` is renamed in
/// every src/ file and nothing else is edited by hand: `--check` first names the command (and the lane list it would
/// otherwise silently lose the function from), then `rename` moves the descriptions, the flow, the figures, the lane
/// and the derived files, and the map is clean and byte-stable again, with the size evidence carried over.
#[test]
fn rename_is_one_command() {
    let t = copy_tree("rename");
    let (old, new) = ("hg_sec", "hg_sec_renamed");
    assert!(rename_in_src(&t.join("src"), old, new) >= 1);
    let before = check::check(&t);
    assert!(!before.ok, "{}", before.lines.join("\n"));
    let text = before.lines.join("\n");
    assert!(text.contains(&format!("--rename {old}={new}")), "{text}");
    assert!(text.contains("lanes.tsv") && text.contains("not a function of the tree"), "{text}");
    let rep = codemap::rename::rename(&t, &[(old.into(), new.into())]).expect("rename");
    assert!(rep.notes.iter().any(|n| n.contains("size evidence carried over")), "{:?}", rep.notes);
    let after = check::check(&t);
    assert!(after.ok && !after.stale_sizes, "{}", after.lines.join("\n"));
    for rel in ["descriptions.tsv", "flow.json", "lanes.tsv", "figures/crash.json", "sizes.tsv", "hooks.tsv", "SYMBOLS.tsv"] {
        let text = std::fs::read_to_string(t.join("docs/codemap").join(rel)).expect("file");
        assert!(!replace_old(&text, old), "{rel} still has {old}");
    }
    let d = check::load(&t).expect("the renamed map loads");
    let crash = d.views.charts.iter().find(|(k, _)| k == "crash").expect("crash chart");
    assert!(crash.1[0].iter().any(|id| id.ends_with(&format!(":{new}"))), "{:?}", crash.1);
    assert_eq!(check::fix_drift(&t).regenerated, 0);
    // the command is exact: an old name still in src/ or a new name that is not there is refused, nothing is written
    assert!(codemap::rename::rename(&t, &[("hg_boot".into(), new.into())]).expect_err("old still in src").contains("still in src/"));
    assert!(codemap::rename::rename(&t, &[(old.into(), "no_such_symbol_x".into())]).expect_err("new absent").contains("not in src/"));
    let _ = std::fs::remove_dir_all(&t);
}

/// #552: a rename that moves an id's place (`hg_stop` -> `hg_aaa_stop` sorts before `hg_arm`) leaves descriptions.tsv sorted.
#[test]
fn rename_that_moves_an_id_keeps_descriptions_sorted() {
    let t = copy_tree("rename_moves");
    let (old, new) = ("hg_stop", "hg_aaa_stop");
    assert!(rename_in_src(&t.join("src"), old, new) >= 1);
    let rep = codemap::rename::rename(&t, &[(old.into(), new.into())]).expect("rename");
    assert!(rep.notes.iter().any(|n| n.contains("descriptions.tsv")), "{:?}", rep.notes);
    let text = std::fs::read_to_string(t.join("docs/codemap/descriptions.tsv")).expect("descriptions.tsv");
    let ids: Vec<&str> = text.lines().skip(1).map(|l| l.split('\t').next().expect("id")).collect();
    assert!(ids.windows(2).all(|w| w[0] < w[1]), "descriptions.tsv must stay sorted by id after a rename");
    let at = |id: &str| ids.iter().position(|i| *i == id).expect("row");
    assert!(at("function:src/dev/hang.c:hg_aaa_stop") < at("function:src/dev/hang.c:hg_arm"), "the renamed row moved to its sorted place");
    let after = check::check(&t);
    assert!(after.ok, "{}", after.lines.join("\n"));
    let _ = std::fs::remove_dir_all(&t);
}

fn replace_old(text: &str, old: &str) -> bool {
    regex::Regex::new(&format!(r"\b{old}\b")).expect("regex").is_match(text)
}

#[test]
fn rename_replaces_whole_words_and_not_paths() {
    let (out, n) = codemap::rename::replace_word("hg_sec hg_sec_x x_hg_sec src/hg_sec.c hg_sec.c a/hg_sec src/hg_sec/b (`hg_sec`) hg_sec()", "hg_sec", "hg_set");
    assert_eq!(out, "hg_set hg_sec_x x_hg_sec src/hg_sec.c hg_sec.c a/hg_set src/hg_sec/b (`hg_set`) hg_set()");
    assert_eq!(n, 4);
    assert_eq!(codemap::rename::parse_pair("a_b=c_d").expect("pair"), ("a_b".to_owned(), "c_d".to_owned()));
    assert!(codemap::rename::parse_pair("a=a").is_err() && codemap::rename::parse_pair("a").is_err() && codemap::rename::parse_pair("1a=b").is_err());
}

/// Every file the rename may touch, by relative path.
fn docs_state(t: &Path) -> BTreeMap<String, Vec<u8>> {
    fn rec(dir: &Path, base: &Path, out: &mut BTreeMap<String, Vec<u8>>) {
        for e in std::fs::read_dir(dir).expect("dir").flatten() {
            let p = e.path();
            if p.is_dir() {
                rec(&p, base, out);
            } else {
                out.insert(p.strip_prefix(base).expect("under base").display().to_string(), std::fs::read(&p).expect("read"));
            }
        }
    }
    let mut out = BTreeMap::new();
    rec(&t.join("docs/codemap"), t, &mut out);
    out.insert("entries.toml".into(), std::fs::read(t.join("docs/modules/entries.toml")).expect("entries.toml"));
    out
}

/// #205: two pairs in one run, one of them named in docs/modules/entries.toml; then the same command again changes
/// nothing and reports no stale evidence (an idempotent rerun).
#[test]
fn rename_multi_pair_entries_and_rerun() {
    let t = copy_tree("rename_multi");
    let pairs = [("hg_sec", "hg_sec_renamed"), ("hg_crashed", "hg_crashed_renamed")];
    for (o, n) in pairs {
        assert!(rename_in_src(&t.join("src"), o, n) >= 1, "{o}");
    }
    let pairs: Vec<(String, String)> = pairs.iter().map(|(o, n)| ((*o).into(), (*n).into())).collect();
    let rep = codemap::rename::rename(&t, &pairs).expect("rename");
    assert!(rep.notes.iter().any(|n| n.contains("entries.toml") && n.contains("renamed")), "{:?}", rep.notes);
    let entries = std::fs::read_to_string(t.join("docs/modules/entries.toml")).expect("entries.toml");
    assert!(entries.contains("hg_crashed_renamed") && !replace_old(&entries, "hg_crashed"), "{entries}");
    let after = check::check(&t);
    assert!(after.ok && !after.stale_sizes, "{}", after.lines.join("\n"));
    let state = docs_state(&t);
    let again = codemap::rename::rename(&t, &pairs).expect("rerun");
    assert!(again.wrote.is_empty(), "{:?}", again.wrote);
    assert!(!again.notes.iter().any(|n| n.contains("stale")), "{:?}", again.notes);
    assert!(again.notes.iter().any(|n| n.contains("size evidence already current")), "{:?}", again.notes);
    assert_eq!(docs_state(&t), state);
    assert_eq!(check::fix_drift(&t).regenerated, 0);
    let _ = std::fs::remove_dir_all(&t);
}

/// #205: a refused rename writes nothing, whichever check refuses it (snapshot of every file before and after).
#[test]
fn rename_refusals_write_nothing() {
    let t = copy_tree("rename_refuse");
    let before = docs_state(&t);
    let pair = |o: &str, n: &str| vec![(o.to_owned(), n.to_owned())];
    // the old name is still in src/ (a comment counts, and the message says so)
    let e = codemap::rename::rename(&t, &pair("hg_boot", "hg_arm")).expect_err("old still in src");
    assert!(e.contains("still in src/") && e.contains("including comments"), "{e}");
    assert!(codemap::rename::rename(&t, &pair("no_such_symbol_a", "no_such_symbol_x")).expect_err("new absent").contains("not in src/"));
    assert!(codemap::rename::rename(&t, &[("a_b".into(), "a_b2".into()), ("a_b2".into(), "c_d".into())]).expect_err("chain").contains("both an old and a new"));
    assert!(codemap::rename::rename(&t, &[]).is_err());
    assert_eq!(docs_state(&t), before);
    // the new name already has a description row in that file: a collision, refused before anything is written
    assert!(rename_in_src(&t.join("src"), "hg_arm", "hg_gate") >= 1);
    let e = codemap::rename::rename(&t, &pair("hg_arm", "hg_gate")).expect_err("collision");
    assert!(e.contains("second row") && e.contains("function:src/dev/hang.c:hg_gate"), "{e}");
    assert_eq!(docs_state(&t), before);
    let _ = std::fs::remove_dir_all(&t);
}

/// #552: an unsorted file with exact duplicate rows (a union merge of an old-order branch with the re-sorted main) is
/// sorted and deduplicated by `fix_drift`; the same id with different text stays an error naming the id.
#[test]
fn fix_drift_sorts_and_drops_exact_duplicate_description_rows() {
    let t = copy_tree("descr_dup");
    let p = t.join("docs/codemap/descriptions.tsv");
    let text = std::fs::read_to_string(&p).expect("descriptions.tsv");
    let lines: Vec<&str> = text.lines().collect();
    let mut body: Vec<&str> = lines[1..].to_vec();
    body.reverse();
    let dups = [lines[5], lines[100], lines[200]];
    body.extend(dups);
    std::fs::write(&p, format!("{}\n{}\n", lines[0], body.join("\n"))).expect("write");
    assert!(!check::check(&t).ok, "unsorted and duplicated must fail");
    let o = check::fix_drift(&t);
    assert!(o.ok, "{}", o.lines.join("\n"));
    assert!(o.lines.iter().any(|l| l.contains("dropped 3 exact duplicate")), "{}", o.lines.join("\n"));
    assert_eq!(std::fs::read_to_string(&p).expect("descriptions.tsv"), text, "back to the committed, sorted file");
    // the same id with other text is not an exact duplicate: kept, and the error names the id
    let id = lines[5].split('\t').next().expect("id");
    std::fs::write(&p, format!("{text}{id}\tfunction\tother owner\tother agent\n")).expect("write");
    let o = check::fix_drift(&t);
    assert!(!o.ok && o.lines.iter().any(|l| l.contains("duplicate description ids") && l.contains(id)), "{}", o.lines.join("\n"));
    let _ = std::fs::remove_dir_all(&t);
}

/// #205: a run that fails after it began writing (here: an unrelated function lost its description, so the derived
/// files cannot be regenerated) puts every file back.
#[test]
fn rename_failure_partway_restores_the_tree() {
    let t = copy_tree("rename_rollback");
    let p = t.join("docs/codemap/descriptions.tsv");
    let text = std::fs::read_to_string(&p).expect("descriptions.tsv");
    let kept: Vec<&str> = text.lines().filter(|l| !l.starts_with("function:src/dev/hang.c:hg_stop\t")).collect();
    assert!(kept.len() < text.lines().count());
    std::fs::write(&p, kept.join("\n") + "\n").expect("write");
    assert!(rename_in_src(&t.join("src"), "hg_sec", "hg_sec_renamed") >= 1);
    let before = docs_state(&t);
    let e = codemap::rename::rename(&t, &[("hg_sec".into(), "hg_sec_renamed".into())]).expect_err("regeneration fails");
    assert!(e.contains("missing description") && e.contains("nothing was changed"), "{e}");
    assert_eq!(docs_state(&t), before);
    let _ = std::fs::remove_dir_all(&t);
}

/// #205: when src/ changed by more than the rename the size evidence stays stale, says so, and the derived files wait
/// for `--fix-codemap`; the hand-written files are renamed all the same.
#[test]
fn rename_with_other_src_changes_leaves_sizes_stale() {
    let t = copy_tree("rename_stale");
    assert!(rename_in_src(&t.join("src"), "hg_sec", "hg_sec_renamed") >= 1);
    let hang = t.join("src/dev/hang.c");
    let text = std::fs::read_to_string(&hang).expect("hang.c");
    rewrite(&hang, format!("{text}\n/* an unrelated edit */\n").as_bytes());
    let sizes = std::fs::read(t.join(shape::SIZES)).expect("sizes.tsv");
    let rep = codemap::rename::rename(&t, &[("hg_sec".into(), "hg_sec_renamed".into())]).expect("rename");
    assert!(rep.notes.iter().any(|n| n.contains("size evidence is stale")), "{:?}", rep.notes);
    assert!(rep.notes.iter().any(|n| n.contains("derived files not regenerated")), "{:?}", rep.notes);
    assert_eq!(std::fs::read(t.join(shape::SIZES)).expect("sizes.tsv"), sizes);
    let descr = std::fs::read_to_string(t.join("docs/codemap/descriptions.tsv")).expect("descriptions.tsv");
    assert!(descr.contains("hg_sec_renamed") && !replace_old(&descr, "hg_sec"));
    let _ = std::fs::remove_dir_all(&t);
}

/// #205: `--check` requires the name lists: without a file the lanes, the crash chart, the lifetimes and the phase
/// anchors would silently be empty.
#[test]
fn check_requires_the_name_list_files() {
    for file in ["lanes.tsv", "lifetimes.tsv", "phase_anchors.tsv"] {
        let t = copy_tree("lists");
        std::fs::remove_file(t.join("docs/codemap").join(file)).expect("rm");
        let o = check::check(&t);
        assert!(!o.ok, "{file}: {}", o.lines.join("\n"));
        assert!(o.lines.iter().any(|l| l.contains(file) && l.contains("is missing")), "{file}: {}", o.lines.join("\n"));
        let _ = std::fs::remove_dir_all(&t);
    }
}

/// #553: with sizes.tsv present the cards, reports and hooks on disk are exactly what the generators print (nothing
/// about the missing-file path changes them), and `--check` raises no size note.
#[test]
fn sizes_present_cards_match_committed() {
    let t = copy_tree("sizes-present");
    let o = check::check(&t);
    assert!(o.ok, "{}", o.lines.join("\n"));
    assert!(!o.lines.iter().any(|l| l.contains("no size evidence")), "{:?}", o.lines);
    let d = check::load(&t).expect("load");
    let cards = check::all_cards(&d).expect("cards");
    assert!(cards.len() > 1, "{} cards", cards.len());
    for (m, text) in cards {
        let disk = py::newlines(&std::fs::read_to_string(t.join(format!("docs/codemap/cards/{m}.md"))).expect("card"));
        assert_eq!(disk, text, "card {m}");
        assert!(!text.contains("Release cave: n/a"), "{m}");
    }
    let _ = std::fs::remove_dir_all(&t);
}

/// #553: a tree without sizes.tsv has no size evidence: cards read n/a, the size checks are skipped with one note, and
/// every other output still generates and checks clean once the derived files are regenerated.
#[test]
fn no_sizes_file_is_no_size_evidence() {
    let t = copy_tree("sizes-absent");
    std::fs::remove_file(t.join(shape::SIZES)).expect("remove sizes.tsv");
    let m = shape::read_sizes(&t).expect("absent file reads as no evidence");
    assert!(m.absent && m.builds.is_empty());
    assert_eq!(check::sizes_round_trip_error(&t), None);
    // the committed cards still carry bytes, so they are stale (not a size error); regenerate them
    let o = check::fix_drift(&t);
    assert!(o.ok, "{}", o.lines.join("\n"));
    let o = check::check(&t);
    assert!(o.ok, "{}", o.lines.join("\n"));
    assert!(!o.stale_sizes && !o.sizes_round_trip);
    assert_eq!(o.lines.iter().filter(|l| l.contains("no size evidence")).count(), 1, "{:?}", o.lines);
    // exactly the verdict line and the one note: no size error of any kind
    assert_eq!(o.lines.len(), 2, "{:?}", o.lines);
    assert!(o.lines[0].starts_with("codemap OK:") && o.lines[0].ends_with("errors=0"), "{:?}", o.lines);
    assert!(o.lines[1].starts_with("codemap note: no size evidence"), "{:?}", o.lines);
    assert!(o.no_size_evidence);
    let d = check::load(&t).expect("load");
    assert!(matches!(d.shape.json.get("coverage"), Value::Null));
    let mut routines = 0;
    let Value::Obj(modules) = d.shape.json.get("modules") else { panic!("modules object") };
    for (_, m) in modules {
        for r in m.get("routines").arr() {
            assert!(matches!(r.get("bytes"), Value::Null), "routine bytes are null, not 0, without evidence");
            routines += 1;
        }
    }
    assert!(routines > 1, "{routines} routines");
    let cards = check::all_cards(&d).expect("cards");
    assert!(cards.len() > 1, "{} cards", cards.len());
    for (m, text) in &cards {
        assert!(text.contains("Release cave: n/a (includes alignment)."), "{m}");
        let disk = py::newlines(&std::fs::read_to_string(t.join(format!("docs/codemap/cards/{m}.md"))).expect("card"));
        assert_eq!(&disk, text, "card {m}");
    }
    assert!(!t.join(shape::SIZES).exists(), "check must not recreate sizes.tsv");
    let reps = reports::reports(&index::build(&t, None).expect("index"), check::GENERATOR).expect("reports");
    assert!(!reps.is_empty());
    let _ = std::fs::remove_dir_all(&t);
}
