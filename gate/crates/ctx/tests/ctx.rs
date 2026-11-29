//! The offline synthetic-tree and real-repo tests of the context tools (each case of the retired
//! `tests/host/test_ctx_tools.py`, task 087, by the same name).
#![forbid(unsafe_code)]

use std::path::{Path, PathBuf};
use std::sync::atomic::{AtomicUsize, Ordering};

use codemap::index::{self, Index, Sym};
use codemap::json::{self, Value};
use ctx::ask::{self, Failure};
use ctx::{pack, page};

static N: AtomicUsize = AtomicUsize::new(0);

/// A synthetic checkout (setUp): its root and index (with the link-map evidence).
struct Tree {
    root: PathBuf,
    ix: Index,
}

impl Drop for Tree {
    fn drop(&mut self) {
        let _ = std::fs::remove_dir_all(&self.root);
    }
}

fn put(root: &Path, rel: &str, text: &str) {
    let p = root.join(rel);
    std::fs::create_dir_all(p.parent().expect("parent")).expect("mkdir");
    std::fs::write(p, text).expect("write");
}

fn build(root: &Path) -> Index {
    index::build_with(root, None, true).expect("index")
}

fn tree() -> Tree {
    let root = std::env::temp_dir().join(format!("ctx-tools-{}-{}", std::process::id(), N.fetch_add(1, Ordering::SeqCst)));
    let _ = std::fs::remove_dir_all(&root);
    put(
        &root,
        "src/main.c",
        r#"/* Synthetic frame render module. */
#define HIDDEN static
static unsigned char ring[16], spare[32];
static unsigned char staging[64] __attribute__((aligned(8)));
struct header { unsigned data; };
#ifdef TELEM
static int alpha(int x)
{
    static unsigned char local_cache[4] = {0,1,2,3};
    ring[0] = (unsigned char)x;
    spare[0] += ring[1];
    return beta(x);
}
#else
static int alpha(int x) { return x; }
#endif
void parent(void) { alpha(3); }
void alloc_boot(void)
{
    void *arena;
    arena = MmAllocateContiguousMemoryEx(4096 * 2, 0, 0xffff, 4096, 4);
}
static int one(int x) { return x + 1; }
static int two(int x) { return x + 1; }
static int text_a(void) { return consume("abcd"); }
static int text_b(void) { return consume("efgh"); }
HIDDEN int hidden(void) { return 0; }
#ifdef TELEM
#include "helper.c"
#endif
"#,
    );
    put(
        &root,
        "src/helper.c",
        "/* GPU push helper module. */\n#define GOR_SEAM 4\nstatic int beta(int x) { gown_begin(GOR_SEAM); return grandchild(x); }\nstatic int grandchild(int x) { return x * 2; }\n",
    );
    put(&root, "src/other.c", "static int beta(int x) { return x - 3; }\n");
    put(
        &root,
        "src/asm/40_gpu_timing.asm",
        "; Frame timing and hook entries\nGM_WB equ 0\nGM_POST equ 22\nGM_SCOPEA equ 23\nGM_SCOPEB equ 24\nGM_PRESENT equ 25\ngm_post:\n    push dword GM_POST\n    mov eax, [OCC_ring]\n    mov [OCC_spare], eax\n    inc dword [asm_ring]\n    lea ecx, [staging]\n    call OCC_parent\n    mov eax, [map_pool]\n    ret\nGM_THUNK gm_wb, GM_WB, 0x800e0\nasm_ring: times 8 dd 0\nasm_header:\n    dd 0, 0\n    dd 0, 0\nbare_ring resb 128\n",
    );
    put(&root, "src/asm/11_patch_table.asm", "; Runtime hooks\n    PATCH_D32 0x12345, 0, gm_post - (0x12344 + 5)\n");
    put(&root, "builds/test.map", "-- Symbols\n00000000 00400000 OCC_ring\n00000010 00400010 OCC_parent\n00000020 00400020 map_pool\n");
    put(
        &root,
        "docs/modules/memory.md",
        "# Render target reuse\n\n## 1. The machinery\nAt POST `gm_post` executes, with `alpha`, `parent` and `seam_post` before HUD.\nThe scene view aliases the live backbuffer. Never sum aliased memory.\n\n## 2. The map\n| id / case | globals | size | memory | written | read | valid | active |\n|---|---|---|---|---|---|---|---|\n| quarter | target | 320x180 | 230 KB | POST | parent | POST to HUD | all |\n\n## 3. Reuse verdicts\nReuse quarter as contrast target only after its last reader.\n",
    );
    let ix = build(&root);
    Tree { root, ix }
}

fn sym<'a>(ix: &'a Index, name: &str, file: &str) -> &'a Sym {
    ix.symbols.iter().find(|s| s.name == name && s.file == file).unwrap_or_else(|| panic!("{file}:{name}"))
}

fn has<S: AsRef<str>>(v: &[S], x: &str) -> bool {
    v.iter().any(|s| s.as_ref() == x)
}

fn pk(task: &str, root: &Path, budget: i64, ix: &Index) -> String {
    pack::build_pack(task, root, budget, Some(ix), &[]).expect("pack")
}

#[test]
fn functions_bodies_locations_and_static_visibility() {
    let t = tree();
    let first = sym(&t.ix, "alpha", "src/main.c");
    assert_eq!(first.line, 7);
    assert!(!first.body.contains("MmAllocate"));
    assert!(!sym(&t.ix, "hidden", "src/main.c").exported);
    let edge = (first.key(), sym(&t.ix, "beta", "src/helper.c").key());
    assert!(t.ix.calls.contains(&edge));
    assert!(!t.ix.calls.contains(&(edge.0.clone(), sym(&t.ix, "beta", "src/other.c").key())));
    assert!(sym(&t.ix, "beta", "src/helper.c").flavour.contains("TELEM"));
}

#[test]
fn arrays_attributes_local_statics_and_struct_exclusion() {
    let t = tree();
    let g = |n: &str| t.ix.globals.iter().find(|g| g.name == n);
    assert_eq!(g("staging").expect("staging").dims, ["64"]);
    assert_eq!(g("local_cache").expect("local_cache").dims, ["4"]);
    assert!(g("header").is_none());
    assert!(has(&sym(&t.ix, "alpha", "src/main.c").writes, "ring"));
    assert!(has(&sym(&t.ix, "alpha", "src/main.c").reads, "spare"));
    assert_eq!(g("ring").expect("ring").maps, ["builds/test.map:2"]);
}

#[test]
fn asm_operands_data_and_map_only_symbol() {
    let t = tree();
    let gm = sym(&t.ix, "gm_post", "src/asm/40_gpu_timing.asm");
    assert!(has(&gm.reads, "ring") && has(&gm.writes, "spare"));
    assert!(has(&gm.reads, "asm_ring") && has(&gm.writes, "asm_ring"));
    assert!(!has(&gm.reads, "staging"));
    assert!(has(&gm.reads, "map_pool"));
    let g = |n: &str| t.ix.globals.iter().find(|g| g.name == n).unwrap_or_else(|| panic!("{n}"));
    assert!(g("asm_header").size.contains('+'));
    assert_eq!(g("bare_ring").dims, ["128"]);
    assert!(t.ix.by_name.contains_key("gm_wb"));
}

#[test]
fn asm_numeric_imports_size_hints_and_surface_creation() {
    let t = tree();
    put(
        &t.root,
        "src/asm/alloc.asm",
        "; Boot buffers\nboot_alloc:\n    mov esi, POOL_BYTES\n    push 4\n    push esi\n    FR_KCALL call, 0x1D66A0, fr_pool_alloc\n    mov [OCC_ring], eax\n    ret\nsurface_alloc:\n    push 0x12\n    push 1\n    push 1\n    mov eax, [max_h]\n    shr eax, 1\n    push eax\n    mov eax, [max_w]\n    shr eax, 1\n    push eax\n    call D3D_CREATETEX\n    ret\n",
    );
    let ix = build(&t.root);
    let alloc = ix.resources.iter().find(|r| r.name == "OCC_ring").expect("OCC_ring");
    assert_eq!(alloc.size, "POOL_BYTES");
    assert!(alloc.readers.iter().any(|r| r.contains("gm_post")));
    let surface = ix.resources.iter().find(|r| r.kind == "allocation via D3D_CREATETEX").expect("surface");
    assert!(surface.size.contains("[max_w] >> 1") && surface.size.contains("[max_h] >> 1"), "{}", surface.size);
}

#[test]
fn preprocessor_continuations_alternative_braces_and_same_line_functions() {
    let t = tree();
    put(
        &t.root,
        "src/macros.c",
        "/* Macro parser */\n#define FLOW(x) do { \\\n x; \\\n} while (0)\nint before(void) { return 0; } int same_line(void) { return before(); }\nint branch(int x) {\n#ifdef TELEM\n if (x) {\n#else\n if (!x) {\n#endif\n x++; } return x; }\nint after(void) { return branch(1); }\n",
    );
    let ix = build(&t.root);
    let mut names: Vec<&str> = ix.symbols.iter().filter(|s| s.file == "src/macros.c").map(|s| s.name.as_str()).collect();
    names.sort_unstable();
    assert_eq!(names, ["after", "before", "branch", "same_line"]);
    let k = |n: &str| sym(&ix, n, "src/macros.c").key();
    assert!(ix.calls.contains(&(k("same_line"), k("before"))));
    assert!(ix.calls.contains(&(k("after"), k("branch"))));
}

#[test]
fn allocation_document_resources_and_accesses() {
    let t = tree();
    let alloc = t.ix.resources.iter().find(|r| r.kind.starts_with("allocation")).expect("allocation");
    assert_eq!(alloc.name, "arena");
    assert_eq!(alloc.size, "4096 * 2");
    let text = std::fs::read_to_string(t.root.join(&alloc.file)).expect("read");
    assert!(text.lines().nth(alloc.line - 1).expect("line").contains("MmAllocateContiguous"));
    let r = |n: &str| t.ix.resources.iter().find(|r| r.name == n).unwrap_or_else(|| panic!("{n}"));
    assert!(r("quarter").size.contains("230 KB"));
    assert!(r("ring").readers.iter().any(|x| x.contains("gm_post")));
    assert!(!r("spare").readers.iter().any(|x| x.contains("gm_post")));
}

#[test]
fn phase_and_region_are_separate() {
    let t = tree();
    let beta = sym(&t.ix, "beta", "src/helper.c");
    assert!(has(&beta.phases, "GM_POST"));
    assert_eq!(beta.regions, ["GOR_SEAM"]);
    assert_eq!(t.ix.hooks[0].site, "0x12345");
}

#[test]
fn pack_budget_citations_and_one_hop() {
    let t = tree();
    let text = pk("alpha", &t.root, 6000, &t.ix);
    for expected in ["## code", "## helpers", "## modules", "src/main.c:7", "## resources", "## design"] {
        assert!(text.contains(expected), "{expected}");
    }
    assert!(text.contains("return grandchild(x)"), "one-hop callee body");
    assert!(!text.contains("static int grandchild(int x)"), "second hop not expanded");
    let long = format!("alpha {}", "word ".repeat(1000));
    for budget in [1, 8, 100, 500, 6000] {
        let n = codemap::py::len(&pk(&long, &t.root, budget, &t.ix));
        assert!(n <= usize::try_from(4 * budget).expect("budget"), "{budget}: {n}");
    }
    assert_eq!(text, pk("alpha", &t.root, 6000, &t.ix));
    assert!(pk("zzzz_unfindable", &t.root, 6000, &t.ix).contains("Not found"));
}

#[test]
fn archive_docs_are_never_indexed_but_live_docs_are() {
    let t = tree();
    put(&t.root, "docs/modules/geaa.md", "# GEAA: current design\n## Purpose\nlive text\n");
    put(&t.root, "docs/design/archive/geaa/old-proposal.md", "# Old GEAA proposal\n## Heading\narchived text\n");
    let files = pack::repo_files(&t.root, &t.ix);
    assert!(has(&files, "docs/modules/geaa.md"));
    assert!(!files.iter().any(|f| f.starts_with("docs/design/archive/")));
    let text = pk("archived proposal heading", &t.root, 6000, &t.ix);
    assert!(!text.contains("archived text") && !text.contains("docs/design/archive"));
}

#[test]
fn cli_output_file() {
    let t = tree();
    let task = t.root.join("TASK.md");
    std::fs::write(&task, "alpha").expect("task");
    let output = t.root.join("pack.md");
    let s = |p: &Path| p.display().to_string();
    let args = [s(&task), "--repo".into(), s(&t.root), "--max-tokens".into(), "500".into(), "-o".into(), s(&output)];
    assert_eq!(pack::main(&args), 0);
    assert!(std::fs::metadata(&output).expect("written").len() <= 2100);
}

#[test]
fn validate_good_bad_missing_symbol_range_and_traversal() {
    let t = tree();
    assert_eq!(ask::validate("`alpha at src/main.c:7`", &t.root), Vec::<String>::new());
    assert_eq!(ask::validate("alpha at src/main.c:12", &t.root), Vec::<String>::new());
    let w = ask::validate("wrong at src/main.c:7; alpha at src/main.c:900; x at src/gone.c:1; src/main.c:7", &t.root);
    assert_eq!(w.len(), 4, "{w:?}");
    assert!(ask::validate("x at ../../escape.txt:1", &t.root)[0].contains("outside"));
    assert_ne!(ask::validate("A confident unsupported answer.", &t.root), Vec::<String>::new());
    assert_eq!(ask::validate("not found", &t.root), Vec::<String>::new());
}

#[test]
fn ssh_payload_and_host_validation_offline() {
    let (answer, model) =
        ask::read_response(r#"{"choices": [{"message": {"content": "not found"}}], "model": "Qwen-test"}"#).expect("response");
    assert_eq!(answer, "not found");
    assert_eq!(model, Value::from("Qwen-test"));
    let argv = ask::ssh_argv("user@worker").expect("argv");
    assert_eq!(argv[0], "ssh");
    let payload = json::parse(&ask::payload("test context")).expect("payload");
    assert_eq!(payload.get("temperature"), &Value::Float(0.2));
    assert_eq!(payload.get("chat_template_kwargs").get("enable_thinking"), &Value::Bool(false));
    assert!(!argv.last().expect("command").contains("test context"));
    assert_eq!(ask::ssh_argv("-oProxyCommand=evil").expect_err("refused").class, "ValueError");
}

#[test]
fn ask_audit_answer_warnings_error_and_haiku_no_network() {
    let t = tree();
    let log = t.root.join("builds/librarian-audit.md");
    let repo = t.root.display().to_string();
    let run = |args: &[&str], q: ask::Query| {
        let (mut out, mut err) = (Vec::new(), Vec::new());
        let args: Vec<String> = args.iter().map(|s| (*s).to_owned()).collect();
        let code = ask::run(&args, q, &mut out, &mut err);
        (code, String::from_utf8(out).expect("utf-8"))
    };
    let wrong = |_: &str, _: &str| Ok(("wrong at src/main.c:7".to_owned(), Value::from("model")));
    let (code, out) = run(&["question\ncontinued", "--repo", &repo], &wrong);
    assert_eq!(code, 0);
    assert!(out.contains("Citation warnings"));
    let records =
        || -> Vec<Value> { std::fs::read_to_string(&log).expect("log").lines().map(|l| json::parse(l).expect("record")).collect() };
    assert_eq!(records()[0].get("question").str(), "question\ncontinued");
    assert_eq!(records()[0].get("verdict").str(), "UNVERIFIABLE");
    let forbidden = |_: &str, _: &str| -> Result<(String, Value), Failure> { panic!("network forbidden") };
    let (code, out) = run(&["alpha", "--repo", &repo, "--haiku"], &forbidden);
    assert_eq!(code, 0);
    assert!(out.contains(ask::SYSTEM));
    let timeout = |_: &str, _: &str| Err(Failure::new("TimeoutExpired", "Command 'ssh' timed out after 1 seconds"));
    assert_eq!(run(&["alpha", "--repo", &repo], &timeout).0, 1);
    let r = records();
    assert_eq!(r.len(), 3);
    assert_eq!(r[2].get("verdict").str(), "ERROR");
}

#[test]
fn mentions_tooling_and_operations_sections_synthetic() {
    let t = tree();
    put(
        &t.root,
        "tools/measure/edgeaa_job.py",
        "\"\"\"Frozen-camera screenshot job for the console.\"\"\"\ndef pdiff(a, b):\n    return a - b\n\ndef shot_point(rig):\n    return rig\n",
    );
    put(&t.root, "tools/hw.py", "# hw bridge: one console for many agents\ndef lease_acquire(owner):\n    return owner\n");
    put(&t.root, "docs/ARCHITECTURE.md", "# OPS\n\n## GEAA acceptance\nRun edgeaa_job.py on the console.\n\n## Unrelated\nNothing.\n");
    let ix = build(&t.root);
    let task = "Extend tools/measure/edgeaa_job.py and docs/ARCHITECTURE.md; the console job uses hw.py.";
    let text = pk(task, &t.root, 6000, &ix);
    for expected in [
        "## mention — tools/measure/edgeaa_job.py:1",
        "Frozen-camera screenshot job",
        "definitions",
        "## mention — docs/ARCHITECTURE.md:1",
        "## mention — tools/hw.py:1",
        "## ops — docs/ARCHITECTURE.md:3",
        "GEAA acceptance",
    ] {
        assert!(text.contains(expected), "{expected}");
    }
    assert!(codemap::py::len(&text) <= 4 * 6000);
    assert_eq!(text, pk(task, &t.root, 6000, &ix));
    assert!(pk("see tools/nope/gone.py", &t.root, 6000, &ix).contains("Not in repo: tools/nope/gone.py"));
}

// RealRepoPack: sample tasks in this checkout (tooling task 167, C task 151d).

fn real() -> (PathBuf, Index) {
    let root = ctx::root();
    let ix = build(&root);
    (root, ix)
}

#[test]
fn tooling_pack_includes_present_tool_and_architecture() {
    let (root, ix) = real();
    let text = pk("Inspect tools/build_c.py and docs/ARCHITECTURE.md for console job context.", &root, 6000, &ix);
    assert!(text.contains("## mention — tools/build_c.py:1"));
    assert!(text.contains("## ops — docs/ARCHITECTURE.md:"));
    assert!(codemap::py::len(&text) <= 4 * 6000);
}

#[test]
fn module_pack_keeps_cards_and_invariants_without_legacy_excerpts() {
    let root = ctx::root();
    let mods = ["shadows".to_owned(), "shadows".to_owned()];
    let text = pack::build_pack("Review shadows.", &root, 6000, None, &mods).expect("pack");
    let read = |p: &str| codemap::py::read_text(&root.join(p)).expect("read");
    assert!(text.contains(&read("docs/INVARIANTS.md")));
    assert!(text.contains(&read("docs/codemap/cards/shadows.md")));
    assert_eq!(text.matches("# shadows\n").count(), 1);
    assert!(!text.contains("HELPERS /"));
    assert!(pack::build_pack("Review shadows.", &root, 20, None, &mods[..1]).expect_err("budget").contains("budget"));
}

#[test]
fn c_pack_keeps_c_helpers_and_module_design() {
    let (root, ix) = real();
    let text = pk("Explain sem_psched grouping of disjoint screen boxes in src/seam_model.c.", &root, 6000, &ix);
    assert!(text.contains("## helpers — "));
    assert!(text.contains("## code — "));
    assert!(text.contains("docs/modules/geaa.md:"));
    assert!(codemap::py::len(&text) <= 4 * 6000);
}

// CodeMap: the offline page bundle of this checkout.

#[test]
fn actual_artifact_links_and_embedded_code() {
    let (b, d) = page::bundle(&ctx::root()).expect("bundle");
    let data =
        json::parse(b.page_js.strip_prefix("window.CODEMAP_DATA=").and_then(|s| s.strip_suffix(";\n")).expect("wrapper")).expect("data");
    let sources = json::parse(b.source_js.strip_prefix("window.CODEMAP_SOURCES=").and_then(|s| s.strip_suffix(";\n")).expect("wrapper"))
        .expect("sources");
    let Value::Obj(records) = data.get("records") else { panic!("records") };
    assert!(page::verify_html(&b, &d).expect("verify") > records.len());
    for (id, row) in records {
        if row.get("kind").str() == "function" {
            let text = sources.get(row.get("file").str()).str();
            let lines: Vec<&str> = codemap::py::splitlines(text);
            let (line, end) = (
                usize::try_from(row.get("line").int().expect("line")).expect("line"),
                usize::try_from(row.get("end").int().expect("end")).expect("end"),
            );
            assert!(lines.len() >= line && end >= line, "{id}");
        }
    }
}

#[test]
fn overview_length_boundary_and_symbol_links() {
    let (b, _) = page::bundle(&ctx::root()).expect("bundle");
    assert!(!b.page.contains(">OVERVIEW</button>"));
    assert!(!b.page.contains(">CONTRACT</button>"));
    assert!(b.page.contains("E('h3','Contract')"));
    assert!(b.page.contains("h.append(link(id,r.title))"));
    assert!(!b.page.contains("Read this routine"));
}

#[test]
fn external_payload_is_local_and_digest_checked() {
    let (b, d) = page::bundle(&ctx::root()).expect("bundle");
    assert!(b.page.len() < 1_000_000);
    let blob = json::parse(&page::parse_page(&b.page).expect("parse").blob).expect("blob");
    assert_eq!(blob.get("external").str(), "map-data.js");
    let stale = page::Bundle { page: b.page.clone(), page_js: "window.CODEMAP_DATA={};\n".into(), source_js: b.source_js.clone() };
    assert!(page::verify_html(&stale, &d).expect_err("stale").contains("digest"));
}

#[test]
fn source_serialization_is_independent_of_directory_order() {
    // source_script collects into a sorted map, so the scan order cannot reach the output: equal on repeat, keys sorted
    let ix = codemap::index::build(&ctx::root(), None).expect("index");
    let a = page::source_script(&ix).expect("sources");
    assert_eq!(a, page::source_script(&ix).expect("sources"));
    let Value::Obj(o) =
        json::parse(a.strip_prefix("window.CODEMAP_SOURCES=").and_then(|s| s.strip_suffix(";\n")).expect("wrapper")).expect("json")
    else {
        panic!("object")
    };
    assert!(o.windows(2).all(|w| w[0].0 < w[1].0));
}
