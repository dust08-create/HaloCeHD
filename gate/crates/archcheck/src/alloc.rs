//! alloc - task 044a (issue #44 rule 1, #438): a direct kernel allocation (contiguous memory, kernel pool, system memory,
//! virtual memory) lives in the memory module only.
//!
//! Scans src/ (.c .h .asm .inc; src/gen is generated and skipped) for a use of
//!   - a name: `MmAllocateContiguousMemory` / `MmAllocateContiguousMemoryEx` (also the asm pointer
//!     `ptr_MmAllocateContiguous`), `XPhysicalAlloc`, `D3D_AllocContiguousMemory`, and the contiguous wrappers of this
//!     tree: `se_kalloc`, `GS_KALLOC`, `gsurf_perm_alloc`, `gsurf_fbp_alloc`, `gsurf_mode_alloc`, `fr_contig_alloc`,
//!     `fb_pool_alloc`; and (#438) the other kernel allocators: `ExAllocatePool`, `ExAllocatePoolWithTag`,
//!     `MmAllocateSystemMemory`, `NtAllocateVirtualMemory`, with the pool wrappers of this tree `EXALLOC_OCC`,
//!     `fr_pool_alloc` and the asm define `KIMP_EXALLOCATEPOOL` (`EXALLOC` of src/dev is `dv_pool_alloc`, #466: not a primitive);
//!   - a numeric literal (any spelling: 0x1D6728, 0x001D6728, 1926952, 1D6728h) equal to a stock import slot:
//!     0x1D6728 (`MmAllocateContiguousMemoryEx`), 0x1D66D4 (`MmAllocateContiguousMemory`), 0x1D66A0 (`ExAllocatePool`),
//!     0x1D67DC (`ExAllocatePoolWithTag`), 0x1D6704 (`MmAllocateSystemMemory`) or 0x1D6688 (`NtAllocateVirtualMemory`),
//!     or the call encoding
//!     slot << 8 | 0x15 (0x1D672815, FF 15 imm32 read as a dword in the patch tables);
//!   - a kernel export ordinal through `kx_export(...)` / `fr_kimport(...)` / `pc_export(...)` equal to 165 / 166 (contiguous), 14 / 15 (pool), 167 (system memory) or 184 (virtual memory), any spelling.
//!
//! Comments and string / char literals are blanked first, so a mention in a comment does not count. The memory module
//! (the "memory" entry of docs/modules/modules.json) is exempt. DEV AND PLAYTEST CODE has no baseline (D-arch-151, #466): a site under
//! src/dev/ or src/playtest/ outside the memory module fails even when listed; it goes through `dv_pool_alloc` / `dv_contig_alloc` /
//! `dv_page_alloc` (src/dev/dv_mem.c, which keeps `dv_mem`). Any other site must be listed in
//! tests/alloc_baseline.txt as `path:function reason`, function = the innermost enclosing C function (a prototype or a
//! definition header counts as its own function; file scope: '<top>') or the nearest asm label. One line covers every
//! site in that function. A baseline line that matches no site is reported as stale (a note, not a failure).
//! Out of scope (known holes): the other kernel allocators (`ExAllocatePool` is covered, `MmAllocateContiguousMemory`
//! is covered, but e.g. `MmCreateKernelStack`, `ObCreateObject`, `RtlAllocateHeap`), D3D `CreateTexture` / `CreateSurface` / `CreateVertexBuffer`, `XMemAlloc`, names pasted
//! together by the preprocessor, and an indirect call through a register loaded with a slot value elsewhere.

use std::collections::{BTreeMap, BTreeSet, HashMap};
use std::path::Path;

use crate::Report;
use crate::util::{asm_labels, label_at, line_of, load_allow, py_glob, py_int, py_space, py_word, read_text, rel_of, walk_src};

pub const BASELINE: &str = "tests/alloc_baseline.txt";
const EXTS: [&str; 4] = [".c", ".h", ".asm", ".inc"];
/// In regex alternation order (`MmAllocateContiguous(?:Memory(?:Ex)?)?` tried longest first).
const NAMES: [&str; 20] = [
    "MmAllocateContiguousMemoryEx",
    "MmAllocateContiguousMemory",
    "MmAllocateContiguous",
    "XPhysicalAlloc",
    "D3D_AllocContiguousMemory",
    "se_kalloc",
    "GS_KALLOC",
    "gsurf_perm_alloc",
    "gsurf_fbp_alloc",
    "gsurf_mode_alloc",
    "fr_contig_alloc",
    "fb_pool_alloc",
    "MEM_KALLOC",
    "ExAllocatePoolWithTag",
    "ExAllocatePool",
    "MmAllocateSystemMemory",
    "NtAllocateVirtualMemory",
    "EXALLOC_OCC",
    "fr_pool_alloc",
    "KIMP_EXALLOCATEPOOL",
];
/// Stock kernel import slots: the two contiguous allocators, then ExAllocatePool, ExAllocatePoolWithTag,
/// MmAllocateSystemMemory, NtAllocateVirtualMemory (#438).
const SLOTS: [u128; 6] = [0x1D_6728, 0x1D_66D4, 0x1D_66A0, 0x1D_67DC, 0x1D_6704, 0x1D_6688];
/// `MmAllocateContiguousMemory`, `MmAllocateContiguousMemoryEx`, `ExAllocatePool`, `ExAllocatePoolWithTag`,
/// `MmAllocateSystemMemory`, `NtAllocateVirtualMemory`.
const ORDINALS: [u128; 6] = [165, 166, 14, 15, 167, 184];
const C_KEYWORDS: [&str; 8] = ["if", "while", "for", "switch", "sizeof", "return", "__attribute__", "defined"];
const C_TYPES: [&str; 13] =
    ["void", "int", "char", "float", "double", "long", "short", "unsigned", "signed", "struct", "const", "static", "inline"];

/// One allocation site.
#[derive(Debug, Clone, PartialEq, Eq)]
pub struct Site {
    pub path: String,
    pub line: usize,
    pub func: String,
    pub kind: &'static str,
    pub token: String,
}

/// The int of a NASM / C numeric spelling; None where Python's `numval` raises `ValueError`.
#[must_use]
pub fn numval(tok: &str) -> Option<u128> {
    if tok.len() >= 2 && tok[..2].eq_ignore_ascii_case("0x") {
        return py_int(&tok[2..], 16);
    }
    if let Some(body) = tok.strip_suffix(['h', 'H']) {
        return py_int(body, 16);
    }
    py_int(tok, 10)
}

fn starts_at(t: &[char], i: usize, pat: &str) -> bool {
    (i..).zip(pat.chars()).all(|(k, c)| k < t.len() && t[k] == c)
}

fn find_from(t: &[char], from: usize, pat: &str) -> Option<usize> {
    (from..t.len()).find(|&k| starts_at(t, k, pat))
}

/// Text with comments and string / char literals blanked to spaces (newlines kept, so offsets map to lines).
#[must_use]
pub fn strip(text: &str, asm: bool) -> Vec<char> {
    let t: Vec<char> = text.chars().collect();
    let n = t.len();
    let mut out = Vec::with_capacity(n);
    let mut i = 0;
    while i < n {
        let c = t[i];
        if !asm && starts_at(&t, i, "/*") {
            let j = find_from(&t, i + 2, "*/").map_or(n, |j| j + 2);
            out.extend(t[i..j].iter().map(|&ch| if ch == '\n' { '\n' } else { ' ' }));
            i = j;
            continue;
        }
        if (!asm && starts_at(&t, i, "//")) || (asm && c == ';') {
            let j = (i..n).find(|&k| t[k] == '\n').unwrap_or(n);
            out.extend(std::iter::repeat_n(' ', j - i));
            i = j;
            continue;
        }
        if c == '"' || c == '\'' {
            let mut j = i + 1;
            while j < n && t[j] != c && t[j] != '\n' {
                j += if !asm && t[j] == '\\' { 2 } else { 1 };
            }
            let end = if j < n && t[j] == c { j + 1 } else { j };
            out.push(c);
            out.extend(std::iter::repeat_n(' ', j - i - 1));
            if end > j {
                out.push(c);
            }
            i = end;
            continue;
        }
        out.push(c);
        i += 1;
    }
    out
}

/// `\b([A-Za-z_]\w*)\s*\(` matches in `pending`, in order.
fn c_call_names(p: &[char]) -> Vec<String> {
    let n = p.len();
    let mut out = Vec::new();
    let mut i = 0;
    while i < n {
        if (p[i].is_ascii_alphabetic() || p[i] == '_') && (i == 0 || !py_word(p[i - 1])) {
            let mut j = i + 1;
            while j < n && py_word(p[j]) {
                j += 1;
            }
            let mut k = j;
            while k < n && py_space(p[k]) {
                k += 1;
            }
            if k < n && p[k] == '(' {
                out.push(p[i..j].iter().collect());
                i = k + 1;
                continue;
            }
        }
        i += 1;
    }
    out
}

fn is_c_type(name: &str) -> bool {
    let mut cs = name.chars();
    if let Some(first) = cs.next()
        && (first == 'u' || first == 's')
        && name.len() > 1
        && cs.all(|c| c.is_ascii_digit())
    {
        return true;
    }
    C_TYPES.contains(&name)
}

/// The function a file-scope '{' opens: the first `name(` in the header text that is not a keyword or type.
#[must_use]
pub fn c_func_name(pending: &[char]) -> Option<String> {
    c_call_names(pending).into_iter().find(|n| !C_KEYWORDS.contains(&n.as_str()) && !is_c_type(n))
}

/// {position: enclosing C function, '<top>' at file scope}. A position in a function header (before its '{') belongs
/// to that function; in a prototype (ended by ';') it belongs to '<top>'.
#[must_use]
pub fn c_enclosing(text: &[char], positions: &[usize]) -> HashMap<usize, String> {
    let mut res = HashMap::new();
    let mut todo = positions.to_vec();
    todo.sort_unstable();
    let mut k = 0;
    let mut depth = 0usize;
    let mut name = String::from("<top>");
    let mut pend: Vec<char> = Vec::new();
    let mut pend_pos: Vec<usize> = Vec::new();
    for (i, &ch) in text.iter().enumerate() {
        while k < todo.len() && todo[k] == i {
            if depth == 0 {
                pend_pos.push(i);
            } else {
                res.insert(i, name.clone());
            }
            k += 1;
        }
        if ch == '{' {
            if depth == 0 {
                let fname = c_func_name(&pend).unwrap_or_else(|| "<top>".into());
                for p in pend_pos.drain(..) {
                    res.insert(p, fname.clone());
                }
                name = fname;
                pend.clear();
            }
            depth += 1;
        } else if ch == '}' {
            depth = depth.saturating_sub(1);
            if depth == 0 {
                name = "<top>".into();
                pend.clear();
                pend_pos.clear();
            }
        } else if depth == 0 {
            if ch == ';' {
                for p in pend_pos.drain(..) {
                    res.insert(p, "<top>".into());
                }
                pend.clear();
            } else {
                pend.push(ch);
            }
        }
    }
    for p in pend_pos {
        res.insert(p, "<top>".into());
    }
    res
}

/// `(?:(?<=ptr_)|(?<!\w))(NAMES)(?!\w)` at `i`: the matched name.
fn name_at(t: &[char], i: usize) -> Option<&'static str> {
    let before_ok = i == 0 || !py_word(t[i - 1]) || (i >= 4 && starts_at(t, i - 4, "ptr_"));
    if !before_ok {
        return None;
    }
    NAMES.into_iter().find(|name| {
        let len = name.chars().count();
        starts_at(t, i, name) && (i + len >= t.len() || !py_word(t[i + len]))
    })
}

/// `(?<![\w.])(0[xX][0-9A-Fa-f]+|[0-9][0-9A-Fa-f]*[hH]|[0-9]+)(?![\w.])` at `i`: the end of the match.
fn num_at(t: &[char], i: usize) -> Option<usize> {
    let n = t.len();
    let free = |k: usize| k >= n || !(py_word(t[k]) || t[k] == '.');
    if i > 0 && !free(i - 1) {
        return None;
    }
    if !t[i].is_ascii_digit() {
        return None;
    }
    let hex_run = |from: usize| {
        let mut k = from;
        while k < n && t[k].is_ascii_hexdigit() {
            k += 1;
        }
        k
    };
    if t[i] == '0' && i + 1 < n && (t[i + 1] == 'x' || t[i + 1] == 'X') {
        let e = hex_run(i + 2);
        if e > i + 2 && free(e) {
            return Some(e);
        }
    }
    let e = hex_run(i + 1);
    if e < n && (t[e] == 'h' || t[e] == 'H') && free(e + 1) {
        return Some(e + 1);
    }
    let mut e = i + 1;
    while e < n && t[e].is_ascii_digit() {
        e += 1;
    }
    free(e).then_some(e)
}

/// `(kx_export|fr_kimport|pc_export)\(\s*([0-9A-Za-z_]+)\s*\)` at `i`: (end of the match, the argument token).
fn ord_at(t: &[char], i: usize) -> Option<(usize, String)> {
    let head = ["kx_export(", "fr_kimport(", "pc_export("].into_iter().find(|h| starts_at(t, i, h))?;
    let n = t.len();
    let mut k = i + head.len();
    while k < n && py_space(t[k]) {
        k += 1;
    }
    let s = k;
    while k < n && (t[k].is_ascii_alphanumeric() || t[k] == '_') {
        k += 1;
    }
    if k == s {
        return None;
    }
    let tok: String = t[s..k].iter().collect();
    while k < n && py_space(t[k]) {
        k += 1;
    }
    (k < n && t[k] == ')').then(|| (k + 1, tok))
}

/// [(offset, kind, token)]: names, numeric slot values (normalised), kernel ordinals; sorted.
#[must_use]
pub fn hits(t: &[char]) -> Vec<(usize, &'static str, String)> {
    let mut out = Vec::new();
    let n = t.len();
    let mut i = 0;
    while i < n {
        if let Some(name) = name_at(t, i) {
            out.push((i, "name", name.to_owned()));
            i += name.chars().count();
        } else {
            i += 1;
        }
    }
    let mut i = 0;
    while i < n {
        if let Some(e) = num_at(t, i) {
            let tok: String = t[i..e].iter().collect();
            if let Some(v) = numval(&tok) {
                if SLOTS.contains(&v) {
                    out.push((i, "slot", tok));
                } else if SLOTS.contains(&(v >> 8)) && (v & 0xFF) == 0x15 {
                    out.push((i, "slot-call", tok));
                }
            }
            i = e;
        } else {
            i += 1;
        }
    }
    let mut i = 0;
    while i < n {
        if let Some((e, tok)) = ord_at(t, i) {
            if numval(&tok).is_some_and(|v| ORDINALS.contains(&v)) {
                out.push((i, "ordinal", t[i..e].iter().collect()));
            }
            i = e;
        } else {
            i += 1;
        }
    }
    out.sort();
    out
}

/// [(line, function, kind, token)] for one file's source text.
#[must_use]
pub fn sites_in(src: &str, asm: bool) -> Vec<(usize, String, &'static str, String)> {
    let text = strip(src, asm);
    let found = hits(&text);
    let positions: Vec<usize> = found.iter().map(|h| h.0).collect();
    let enc: HashMap<usize, String> = if asm {
        let labels = asm_labels(&text);
        positions.iter().map(|&p| (p, label_at(&labels, p))).collect()
    } else {
        c_enclosing(&text, &positions)
    };
    found.into_iter().map(|(p, kind, tok)| (line_of(&text, p), enc[&p].clone(), kind, tok)).collect()
}

/// Every site under src/.
#[must_use]
pub fn scan(root: &Path) -> Vec<Site> {
    let mut out = Vec::new();
    for path in walk_src(root, &EXTS) {
        let Ok(src) = read_text(&path) else { continue };
        let asm = path.extension().is_some_and(|e| e == "asm" || e == "inc");
        let rel = rel_of(&path, root);
        for (line, func, kind, token) in sites_in(&src, asm) {
            out.push(Site { path: rel.clone(), line, func, kind, token });
        }
    }
    out
}

/// Every site as `path:line in function: kind token` (the `--dump` view, for comparing with another implementation).
#[must_use]
pub fn dump(root: &Path) -> Vec<String> {
    scan(root).into_iter().map(|s| format!("{}:{} in {}: {} {}", s.path, s.line, s.func, s.kind, s.token)).collect()
}

/// The files of the 'memory' module (docs/modules/modules.json), as repo-relative paths.
///
/// # Errors
/// modules.json is missing or is not JSON (the Python check failed the same way).
pub fn memory_files(root: &Path) -> Result<BTreeSet<String>, String> {
    let p = root.join("docs/modules/modules.json");
    let text = read_text(&p).map_err(|e| format!("{}: {e}", p.display()))?;
    let mods: serde_json::Value = serde_json::from_str(&text).map_err(|e| format!("{}: {e}", p.display()))?;
    let mut out = BTreeSet::new();
    if let Some(pats) = mods.get("memory").and_then(|v| v.as_array()) {
        for pat in pats.iter().filter_map(|v| v.as_str()) {
            for m in py_glob(root, pat) {
                out.insert(rel_of(&m, root));
            }
        }
    }
    Ok(out)
}

/// Dev and playtest code: no baseline, the memory module (src/dev/dv_mem.c) is the only place that names a kernel allocator (#466).
#[must_use]
pub fn is_dev_path(p: &str) -> bool {
    p.starts_with("src/dev/") || p.starts_with("src/playtest/")
}

/// (new offenders, allowlisted count, stale allowlist keys).
#[must_use]
pub fn judge(sites: &[Site], allow: &BTreeMap<String, String>, exempt: &BTreeSet<String>) -> (Vec<Site>, usize, Vec<String>) {
    let mut offenders = Vec::new();
    let mut used = BTreeSet::new();
    let mut allowed = 0;
    for s in sites {
        if exempt.contains(&s.path) {
            continue;
        }
        let key = format!("{}:{}", s.path, s.func);
        if !is_dev_path(&s.path) && allow.contains_key(&key) {
            used.insert(key);
            allowed += 1;
        } else {
            offenders.push(s.clone());
        }
    }
    let stale = allow.keys().filter(|k| !used.contains(*k)).cloned().collect();
    (offenders, allowed, stale)
}

/// The check: exit status 1 (ok = false) on any site outside the memory module that is not baselined, or on a
/// baseline line without a reason.
#[must_use]
pub fn run(root: &Path) -> Report {
    let mut r = Report::default();
    let allow = load_allow(&root.join(BASELINE));
    let sites = scan(root);
    let exempt = match memory_files(root) {
        Ok(e) => e,
        Err(e) => {
            r.lines.push(format!("FAIL cannot read the memory module: {e}"));
            r.lines.push("alloc: FAILED (0 new site(s))".into());
            return r;
        }
    };
    let (offenders, allowed, stale) = judge(&sites, &allow.allow, &exempt);
    for (n, s) in &allow.bad {
        r.lines.push(format!("FAIL tests/alloc_baseline.txt:{n} needs `path:function reason`: {s}"));
    }
    for s in &offenders {
        r.lines.push(format!(
            "FAIL {}:{} in {}: direct kernel allocation ({} {}) outside the memory module",
            s.path, s.line, s.func, s.kind, s.token
        ));
        if is_dev_path(&s.path) {
            r.lines.push("     fix: dev / playtest code has no baseline: use dv_pool_alloc / dv_contig_alloc / dv_page_alloc (src/dev/dv_mem.c, #466)".into());
            continue;
        }
        r.lines.push(format!(
            "     fix: go through the memory module (src/dev/mem64.c), or allowlist `{}:{} <reason>` in tests/alloc_baseline.txt",
            s.path, s.func
        ));
    }
    for k in &stale {
        r.lines.push(format!("note: tests/alloc_baseline.txt entry {k} matches no site (remove it)"));
    }
    if !allow.bad.is_empty() || !offenders.is_empty() {
        r.lines.push(format!("alloc: FAILED ({} new site(s))", offenders.len()));
        return r;
    }
    let files: BTreeSet<&str> = sites.iter().map(|s| s.path.as_str()).collect();
    r.lines.push(format!(
        "alloc: {} site(s) in {} file(s), {} baselined, 0 new (memory module exempt: {} file(s))",
        sites.len(),
        files.len(),
        allowed,
        exempt.len()
    ));
    r.ok = true;
    r
}

#[cfg(test)]
mod tests {
    //! Ported from tests/test_check_alloc.py: in-process snippets, temp trees, the whole check on temp trees and on
    //! the real tree.
    use super::*;
    use crate::util::Allow;
    use crate::util::testutil::{TempTree, repo_root};

    fn sites(src: &str, asm: bool) -> Vec<(String, &'static str, String)> {
        sites_in(src, asm).into_iter().map(|(_, f, k, t)| (f, k, t)).collect()
    }
    fn s3(f: &str, k: &'static str, t: &str) -> (String, &'static str, String) {
        (f.into(), k, t.into())
    }

    fn write_tree(files: &[(&str, &str)], modules: Option<&str>) -> TempTree {
        let t = TempTree::new("alloc");
        for (rel, text) in files {
            t.write(rel, text);
        }
        t.write("docs/modules/modules.json", modules.unwrap_or(r#"{"memory": ["src/mem64.c", "src/seam_model_cache.c"]}"#));
        t
    }

    /// The whole check on a temp repo with the given baseline: (ok, output).
    fn run_tree(files: &[(&str, &str)], baseline: &str) -> (bool, String) {
        let t = write_tree(files, None);
        t.write(BASELINE, baseline);
        let r = run(&t.0);
        (r.ok, r.text())
    }

    #[test]
    fn comments_and_strings_blanked_lines_kept() {
        let out: String = strip("a /* MmAllocateContiguousMemory\n */ b // XPhysicalAlloc\n\"MmAllocateContiguousMemory\" c", false)
            .into_iter()
            .collect();
        assert!(!out.contains("MmAllocate"));
        assert!(!out.contains("XPhysical"));
        assert_eq!(out.matches('\n').count(), 2);
    }

    #[test]
    fn asm_comment_is_semicolon() {
        assert_eq!(sites("mov eax, 1 ; MmAllocateContiguousMemory\n", true).len(), 0);
    }

    #[test]
    fn c_direct_call_is_a_site_in_its_function() {
        let src = "static void *grab(void) {\n    return MmAllocateContiguousMemoryEx(4096, 0, 0, 4096, 4);\n}\n";
        assert_eq!(sites(src, false), vec![s3("grab", "name", "MmAllocateContiguousMemoryEx")]);
    }

    #[test]
    fn comment_only_mention_is_not_a_site() {
        assert_eq!(sites("/* XPhysicalAlloc(4096) is a comment only */\nint x;\n", false).len(), 0);
    }

    #[test]
    fn wrapper_names_are_primitives() {
        for name in
            ["se_kalloc", "GS_KALLOC", "gsurf_perm_alloc", "gsurf_fbp_alloc", "gsurf_mode_alloc", "fr_contig_alloc", "fb_pool_alloc"]
        {
            assert_eq!(sites(&format!("void f(void) {{ {name}(4096, 4); }}\n"), false).len(), 1, "{name}");
        }
    }

    #[test]
    fn wrapper_definition_is_its_own_function() {
        let src = "u32 se_kalloc(u32 n, u32 prot)\n{\n    return gsurf_perm_alloc(n, prot);\n}\n";
        assert_eq!(sites(src, false), vec![s3("se_kalloc", "name", "se_kalloc"), s3("se_kalloc", "name", "gsurf_perm_alloc")]);
    }

    #[test]
    fn prototype_is_file_scope() {
        assert_eq!(sites("u32 fr_contig_alloc(u32 n);\n", false), vec![s3("<top>", "name", "fr_contig_alloc")]);
    }

    #[test]
    fn xphysical_and_d3d_names() {
        let src = "void f(void) { XPhysicalAlloc(1); D3D_AllocContiguousMemory(2); }\n";
        let toks: Vec<String> = sites(src, false).into_iter().map(|s| s.2).collect();
        assert_eq!(toks, ["XPhysicalAlloc", "D3D_AllocContiguousMemory"]);
    }

    #[test]
    fn identifier_prefix_is_not_a_call() {
        assert_eq!(sites("%define ORDINAL_MmAllocateContiguous 0xA6\n", true).len(), 0);
    }

    #[test]
    fn asm_pointer_prefix_is_a_site() {
        let src = "resolve:\n    mov [ptr_MmAllocateContiguous], eax\n    ret\n";
        assert_eq!(sites(src, true), vec![s3("resolve", "name", "MmAllocateContiguous")]);
    }

    #[test]
    fn asm_site_named_by_nearest_label() {
        let src = "alpha:\n    ret\nbeta:\n    FR_KCALL call, ptr_MmAllocateContiguous, x\n.local:\n    ret\n";
        assert_eq!(sites(src, true), vec![s3("beta", "name", "MmAllocateContiguous")]);
    }

    #[test]
    fn slot_spellings_normalised() {
        let dec_ex = 0x1D_6728.to_string();
        let dec = 0x1D_66D4.to_string();
        for tok in ["0x1D6728", "0x001D6728", "0x1d6728", &dec_ex, "1D6728h", "0x1D66D4", &dec, "0x0001D66D4"] {
            assert_eq!(sites(&format!("p = {tok};\n"), false).len(), 1, "{tok}");
        }
    }

    #[test]
    fn slot_call_encoding_spellings() {
        assert_eq!(sites("PATCH_D32 0x188B46, 0x1D672815, x\n", true).len(), 1);
        assert_eq!(sites(&format!("PATCH_D32 0x188B46, {}, x\n", (0x1D_6728 << 8) | 0x15), true).len(), 1);
    }

    #[test]
    fn free_slot_and_neighbours_are_not_sites() {
        assert_eq!(sites("q = 0x1D66DC;\n", false).len(), 0);
        assert_eq!(sites("x = 0x1D67280;\n", false).len(), 0);
        assert_eq!(sites(&format!("x = {};\n", 0x1D_6728 + 1), false).len(), 0);
    }

    #[test]
    fn kernel_ordinals_165_166_any_spelling() {
        for tok in ["165", "0xA5", "0x0A5", "166", "0xA6", "0x00A6"] {
            assert_eq!(sites(&format!("f = kx_export({tok});\n"), false).len(), 1, "{tok}");
        }
        assert_eq!(sites("f = kx_export(164);\n", false).len(), 0);
        assert_eq!(sites("f = kx_export(wr ? 236 : 219);\n", false).len(), 0);
    }

    #[test]
    fn kernel_pool_names_are_sites() {
        for name in [
            "ExAllocatePool",
            "ExAllocatePoolWithTag",
            "MmAllocateSystemMemory",
            "NtAllocateVirtualMemory",
            "EXALLOC_OCC",
            "fr_pool_alloc",
            "KIMP_EXALLOCATEPOOL",
        ] {
            assert_eq!(sites(&format!("void f(void) {{ p = {name}(64); }}
"), false), vec![s3("f", "name", name)], "{name}");
        }
        assert_eq!(sites("void f(void) { p = EXALLOC_OCCX(64); q = MY_EXALLOC(1); }
", false).len(), 0);
    }

    #[test]
    fn kernel_pool_slot_spellings() {
        for slot in [0x1D_66A0u32, 0x1D_67DC, 0x1D_6704, 0x1D_6688] {
            for tok in [format!("0x{slot:X}"), format!("0x00{slot:x}"), slot.to_string(), format!("{slot:X}h")] {
                assert_eq!(sites(&format!("p = {tok};
"), false).len(), 1, "{tok}");
            }
        }
        assert_eq!(sites("p = 0x1D66A4;
", false).len(), 0);
    }

    #[test]
    fn kernel_pool_ordinals() {
        for tok in ["14", "0xE", "15", "0x0F", "167", "0xA7", "184", "0xB8"] {
            assert_eq!(sites(&format!("f = kx_export({tok});
"), false).len(), 1, "{tok}");
        }
        assert_eq!(sites("f = kx_export(16);
", false).len(), 0);
    }

    #[test]
    fn pool_slot_call_encoding_in_asm() {
        assert_eq!(sites("PATCH_D32 0x188B46, 0x1D66A015, x
", true).len(), 1);
        assert_eq!(sites("FR_KCALL call, 0x1D66A0, fr_pool_alloc
", true).len(), 2);
    }

    #[test]
    fn cli_pool_alloc_outside_memory_fails_inside_passes() {
        let src = "void f(void) { p = (*(void *(**)(u32))0x1D66A0)(64); }
";
        let (ok, out) = run_tree(&[("src/hang.c", src)], "");
        assert!(!ok && out.contains("src/hang.c") && out.contains("direct kernel allocation"), "{out}");
        let (ok, out) = run_tree(&[("src/mem64.c", src)], "");
        assert!(ok, "{out}");
    }

    #[test]
    fn dev_and_playtest_paths_have_no_baseline() {
        let t = write_tree(
            &[
                ("src/dev/x.c", "void f(void) { GS_KALLOC(4096, 0, 1, 0x1000, 4); }
"),
                ("src/playtest/y.c", "void g(void) { p = fr_pool_alloc(8); }
"),
                ("src/z.c", "void h(void) { XPhysicalAlloc(1); }
"),
            ],
            None,
        );
        let allow = BTreeMap::from([
            ("src/dev/x.c:f".to_string(), "r".to_string()),
            ("src/playtest/y.c:g".to_string(), "r".to_string()),
            ("src/z.c:h".to_string(), "r".to_string()),
        ]);
        let (off, allowed, stale) = judge(&scan(&t.0), &allow, &BTreeSet::new());
        let got: Vec<&str> = off.iter().map(|o| o.path.as_str()).collect();
        assert_eq!((got, allowed, stale.len()), (vec!["src/dev/x.c", "src/playtest/y.c"], 1, 2));
        let mem = BTreeSet::from(["src/dev/x.c".to_string()]);
        assert_eq!(judge(&scan(&t.0), &BTreeMap::new(), &mem).0.len(), 2);
    }

    #[test]
    fn dv_wrappers_are_not_primitives_and_fr_kimport_ordinals_are() {
        assert_eq!(sites("void f(void) { p = dv_pool_alloc(64); q = EXALLOC(8); dv_contig_alloc(1, 2, 3, 4, 5); dv_page_alloc(0x6000000); }
", false).len(), 0);
        assert_eq!(sites("void f(void) { a = fr_kimport(166); b = pc_export(0xA6); c = fr_kimport(181); }
", false).len(), 2);
    }

    #[test]
    fn deliberate_violation_fails() {
        let t =
            write_tree(&[("src/hang.c", "void f(void) { MmAllocateContiguousMemory(4096); }\n")], Some(r#"{"memory": ["src/mem64.c"]}"#));
        let (off, _, _) = judge(&scan(&t.0), &BTreeMap::new(), &BTreeSet::new());
        assert_eq!((off[0].path.as_str(), off[0].func.as_str()), ("src/hang.c", "f"));
    }

    #[test]
    fn memory_module_is_exempt() {
        let t =
            write_tree(&[("src/mem64.c", "void f(void) { MmAllocateContiguousMemory(4096); }\n")], Some(r#"{"memory": ["src/mem64.c"]}"#));
        assert_eq!(judge(&scan(&t.0), &BTreeMap::new(), &memory_files(&t.0).unwrap()).0.len(), 0);
    }

    #[test]
    fn baselined_function_passes_other_function_fails() {
        let t = write_tree(&[("src/a.c", "void f(void) { XPhysicalAlloc(1); }\nvoid g(void) { XPhysicalAlloc(2); }\n")], None);
        let allow = BTreeMap::from([("src/a.c:f".to_string(), "reason".to_string())]);
        let (off, allowed, _) = judge(&scan(&t.0), &allow, &BTreeSet::new());
        let got: Vec<(&str, &str)> = off.iter().map(|o| (o.path.as_str(), o.func.as_str())).collect();
        assert_eq!(got, [("src/a.c", "g")]);
        assert_eq!(allowed, 1);
    }

    #[test]
    fn stale_baseline_reported() {
        let t = write_tree(&[("src/a.c", "int x;\n")], None);
        let allow = BTreeMap::from([("src/a.c:gone".to_string(), "old".to_string())]);
        assert_eq!(judge(&scan(&t.0), &allow, &BTreeSet::new()).2, ["src/a.c:gone"]);
    }

    #[test]
    fn baseline_line_needs_reason() {
        let t = write_tree(&[], None);
        t.write("b.txt", "# header\nsrc/a.c:f\nsrc/a.c:g why it is here\n");
        let Allow { allow, bad } = load_allow(&t.0.join("b.txt"));
        assert_eq!(allow, BTreeMap::from([("src/a.c:g".to_string(), "why it is here".to_string())]));
        assert_eq!(bad.iter().map(|b| b.0).collect::<Vec<_>>(), [2]);
    }

    #[test]
    fn current_tree_is_clean_against_the_baseline() {
        let root = repo_root();
        let allow = load_allow(&root.join(BASELINE));
        assert_eq!(allow.bad.len(), 0);
        let (off, _, stale) = judge(&scan(&root), &allow.allow, &memory_files(&root).unwrap());
        assert_eq!(off.len(), 0, "{off:?}");
        assert_eq!(stale.len(), 0);
    }

    #[test]
    fn cli_mem_kalloc_call_fails() {
        let (ok, out) = run_tree(&[("src/ui_x.c", "void f(void) { g = MEM_KALLOC(4096, 0, 1, 0x1000, 4); }
")], "");
        assert!(!ok);
        assert!(out.contains("FAIL src/ui_x.c:1 in f"), "{out}");
        assert!(out.contains("MEM_KALLOC"), "{out}");
    }

    #[test]
    fn cli_wrapper_call_fails() {
        let (ok, out) = run_tree(&[("src/hang.c", "void f(void) { se_kalloc(4096, 4); }\n")], "");
        assert!(!ok);
        assert!(out.contains("FAIL src/hang.c:1 in f"), "{out}");
    }

    #[test]
    fn cli_leading_zero_slot_fails() {
        let (ok, out) = run_tree(&[("src/hang.c", "void f(void) { p = (void *)0x001D66D4; }\n")], "");
        assert!(!ok && out.contains("src/hang.c"), "{out}");
    }

    #[test]
    fn cli_decimal_slot_fails() {
        let src = format!("u32 p = {};\n", 0x1D_6728);
        let (ok, out) = run_tree(&[("src/hang.c", &src)], "");
        assert!(!ok && out.contains("src/hang.c"), "{out}");
    }

    #[test]
    fn cli_ordinal_spelling_fails() {
        let (ok, out) = run_tree(&[("src/hang.c", "void f(void) { kx_export(0x0A5); }\n")], "");
        assert!(!ok && out.contains("src/hang.c"), "{out}");
    }

    #[test]
    fn cli_clean_tree_exits_zero() {
        let (ok, out) = run_tree(
            &[
                ("src/hang.c", "/* se_kalloc(4096) in a comment */\nint x;\n"),
                ("src/asm/a.asm", "%define ORDINAL_MmAllocateContiguous 0xA6\n"),
            ],
            "",
        );
        assert!(ok, "{out}");
        assert!(out.contains("alloc:"));
    }

    #[test]
    fn cli_memory_module_exits_zero() {
        let (ok, out) = run_tree(&[("src/mem64.c", "void f(void) { se_kalloc(4096, 4); }\n")], "");
        assert!(ok, "{out}");
    }

    #[test]
    fn cli_baseline_allows_the_site() {
        let (ok, out) = run_tree(&[("src/hang.c", "void f(void) { se_kalloc(4096, 4); }\n")], "src/hang.c:f reason\n");
        assert!(ok, "{out}");
    }

    #[test]
    fn cli_stale_baseline_is_a_note() {
        let (ok, out) = run_tree(&[("src/hang.c", "int x;\n")], "src/hang.c:gone reason\n");
        assert!(ok && out.contains("note:"), "{out}");
    }

    #[test]
    fn cli_baseline_without_reason_fails() {
        let (ok, out) = run_tree(&[("src/hang.c", "int x;\n")], "src/hang.c:f\n");
        assert!(!ok, "{out}");
    }

    #[test]
    fn cli_real_tree_exits_zero() {
        let r = run(&repo_root());
        assert!(r.ok, "{}", r.text());
    }
}
