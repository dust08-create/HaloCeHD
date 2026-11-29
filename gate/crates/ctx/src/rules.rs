//! The layer-contract checks (was tools/ctx/rules_gate.py; docs/ARCHITECTURE.md, docs/modules/shadows.md) for the
//! layered sources (src/stock L0, src/hal L1, src/features L3): the rule table (rule | check | result | detail), exit
//! 1 on any FAIL. A check that cannot be made yet prints NOT YET with what is missing (never a silent PASS). The
//! layer objects are compiled (release and TELEM) with the build's own flags (gate/crates/build `layer_flags`) in a
//! temporary directory and read with `nm`.

use std::collections::BTreeSet;
use std::fmt::Write as _;
use std::path::{Path, PathBuf};
use std::process::Command;

use build::cmod::{INT_ONLY, STRICT, Toolchain, layer_src};
use codemap::json::{self, Value};
use codemap::py;
use regex::Regex;

use crate::text::{chars, repr_dict, repr_list};

macro_rules! re {
    ($p:expr) => {{
        static R: std::sync::LazyLock<Regex> = std::sync::LazyLock::new(|| Regex::new($p).expect("valid regex"));
        &*R
    }};
}

/// One table row: rule, check, result (PASS, FAIL or a state such as NOT YET), detail.
pub type Row = (String, String, String, String);

fn layer(p: &str) -> Option<&'static str> {
    if p.starts_with("src/stock/") {
        Some("stock")
    } else if p.starts_with("src/hal/") {
        Some("hal")
    } else if p.starts_with("src/features/") {
        Some("features")
    } else {
        None
    }
}

fn strip_comments(s: &str) -> String {
    re!(r"(?s)/\*.*?\*/|//[^\n]*").replace_all(s, "").into_owned()
}

/// `os.path.normpath` of a relative path.
fn normpath(p: &str) -> String {
    codemap::index::normpath(p)
}

/// The `glob.glob(dir/*.[ch])` names of a directory in directory order (hidden names skipped), relative.
fn listdir(root: &Path, dir: &str) -> Vec<String> {
    let Ok(rd) = std::fs::read_dir(root.join(dir)) else { return vec![] };
    rd.flatten()
        .map(|e| e.file_name().to_string_lossy().into_owned())
        .filter(|n| !n.starts_with('.'))
        .map(|n| format!("{dir}/{n}"))
        .collect()
}

/// `glob.glob('src/**/*.*', recursive=True)`, in glob's order: each directory (preorder, directory order) then its
/// matching names.
fn glob_all(root: &Path) -> Vec<String> {
    fn dirs(root: &Path, dir: &str, out: &mut Vec<String>) {
        out.push(dir.to_owned());
        for p in listdir(root, dir) {
            if root.join(&p).is_dir() {
                dirs(root, &p, out);
            }
        }
    }
    let mut ds = Vec::new();
    dirs(root, "src", &mut ds);
    let mut out = Vec::new();
    for d in ds {
        out.extend(listdir(root, &d).into_iter().filter(|p| p.rsplit('/').next().is_some_and(|n| n.contains('.'))));
    }
    out
}

fn read(root: &Path, p: &str) -> Result<String, String> {
    crate::text::read_text(&root.join(p))
}

fn run(argv: &[String]) -> Result<String, String> {
    let o = Command::new(&argv[0]).args(&argv[1..]).output().map_err(|e| format!("FileNotFoundError: {e}: '{}'", argv[0]))?;
    if !o.status.success() {
        eprint!("{}", String::from_utf8_lossy(&o.stderr));
        return Err(format!(
            "subprocess.CalledProcessError: Command '{}' returned non-zero exit status {}.",
            repr_list(argv),
            o.status.code().unwrap_or(-1)
        ));
    }
    Ok(String::from_utf8_lossy(&o.stdout).into_owned())
}

/// The rule table of the tree at `root`.
///
/// # Errors
/// What the Python raised: an unreadable source, a failed compile or `nm`, a malformed manifest.
pub fn rows(root: &Path) -> Result<Vec<Row>, String> {
    let mut rows: Vec<Row> = Vec::new();
    let mut row = |rule: &str, check: &str, ok: Result<bool, &str>, detail: String| {
        let result = match ok {
            Ok(true) => "PASS".to_owned(),
            Ok(false) => "FAIL".to_owned(),
            Err(state) => state.to_owned(),
        };
        rows.push((rule.to_owned(), check.to_owned(), result, detail));
    };
    let mut files: Vec<String> = Vec::new();
    for d in ["stock", "hal", "features"] {
        files.extend(listdir(root, &format!("src/{d}")).into_iter().filter(|p| p.ends_with(".c") || p.ends_with(".h")));
    }
    files.sort();
    let mut code: Vec<(String, String)> = Vec::new();
    for p in &files {
        code.push((p.clone(), strip_comments(&read(root, p)?)));
    }
    let src = |p: &str| code.iter().find(|(k, _)| k == p).map(|(_, s)| s.as_str()).ok_or_else(|| format!("KeyError: '{p}'"));
    let std_h = ["stdint.h", "stddef.h"];
    let mut bad: Vec<String> = Vec::new();
    for (p, s) in &code {
        for c in re!(r#"#\s*include\s*[<"]([^>"]+)[>"]"#).captures_iter(s) {
            let inc = &c[1];
            if std_h.contains(&inc) {
                continue;
            }
            let dir = p.rsplit_once('/').map_or("", |(d, _)| d);
            let tgt = normpath(&format!("{dir}/{inc}"));
            let lt = layer(&tgt);
            let ok = match layer(p) {
                Some("hal") => matches!(lt, Some("hal" | "stock")),
                Some("features") => matches!(lt, Some("hal" | "stock")) || tgt == format!("{}.h", &p[..p.len() - 2]),
                _ => false,
            };
            if !ok {
                bad.push(format!("{p} -> {inc}"));
            }
        }
    }
    for p in listdir(root, "src").into_iter().filter(|p| p.ends_with(".c") || p.ends_with(".h")) {
        let text = read(root, &p)?;
        for c in re!(r#"#\s*include\s*"((?:hal|features|stock)/[^"]+)""#).captures_iter(&text) {
            if !["hal/gown_ids.h", "hal/fmath.h"].contains(&&c[1]) {
                bad.push(format!("{p} -> {}", &c[1]));
            }
        }
    }
    let detail = if bad.is_empty() { format!("{} files", files.len()) } else { bad.join("; ") };
    row("L layers", "inc_graph", Ok(bad.is_empty()), detail);
    let mods = json::parse(&read(root, "docs/modules/modules.json")?)?;
    row("L layers", "modules_json", Ok(["shadows", "hal", "stock"].iter().all(|k| mods.has(k))), "shadows / hal / stock entries".into());
    let need = ["-std=c11", "-Wall", "-Wextra", "-Werror", "-Wconversion", "-Wswitch-enum", "-Wshadow", "-Wstrict-prototypes"];
    let lsrc = layer_src();
    let mut cs: Vec<&str> = files.iter().filter(|p| p.ends_with(".c")).map(String::as_str).collect();
    cs.sort_unstable();
    let mut ls: Vec<&str> = lsrc.clone();
    ls.sort_unstable();
    let uncovered: Vec<&str> = cs.iter().filter(|p| !lsrc.contains(p)).copied().collect::<BTreeSet<_>>().into_iter().collect();
    row(
        "T2/T3 types",
        "cflags",
        Ok(need.iter().all(|f| STRICT.contains(f)) && cs == ls),
        format!(
            "strict flags in tools/build_c.py STRICT; uncovered: {}",
            if uncovered.is_empty() { "none".into() } else { repr_list(&uncovered) }
        ),
    );
    let dflt: Vec<&str> = code.iter().filter(|(_, s)| re!(r"\bdefault\s*:").is_match(s)).map(|(p, _)| p.as_str()).collect();
    let detail = if dflt.is_empty() { "no default: label (exhaustive switches, -Wswitch-enum)".into() } else { dflt.join(", ") };
    row("T3 enums", "no_default", Ok(dflt.is_empty()), detail);
    let tmp = std::env::temp_dir().join(format!("rules_{}", std::process::id()));
    std::fs::create_dir_all(&tmp).map_err(|e| format!("OSError: {e}"))?;
    let tc = Toolchain::from_env();
    let root_s = root.display().to_string();
    let mut wr: Vec<((String, bool), Vec<String>)> = Vec::new();
    let compiled = (|| -> Result<(), String> {
        for fl in [false, true] {
            let defines: Vec<&str> = if fl { vec!["TELEM"] } else { vec![] };
            for rel in &lsrc {
                let o: PathBuf = tmp.join(format!("{}{}.o", rel.replace('/', "_"), if fl { "_t" } else { "" }));
                let mut argv = tc.layer_flags(&root_s, rel, &defines, None);
                argv.extend(["-c".to_owned(), root.join(rel).display().to_string(), "-o".to_owned(), o.display().to_string()]);
                run(&argv)?;
                let syms = run(&["nm".to_owned(), o.display().to_string()])?;
                let last = |l: &str| py::split_ws(l).last().map(|s| (*s).to_owned()).unwrap_or_default();
                let lines: Vec<&str> = syms.split('\n').collect();
                let writable: Vec<String> = lines.iter().filter(|l| re!(r"^[0-9a-f]+ [bBdDgGsS] ").is_match(l)).map(|l| last(l)).collect();
                let und: Vec<String> = lines.iter().filter(|l| re!(r"^\s+U ").is_match(l)).map(|l| last(l)).collect();
                let alloc: Vec<&String> = und.iter().filter(|u| re!(r"(?i)alloc|pool|contiguous|malloc|free$").is_match(u)).collect();
                if !alloc.is_empty() {
                    row("M1 no heap", "no_alloc", Ok(false), format!("{rel} imports {}", repr_list(&alloc)));
                }
                wr.push((((*rel).to_owned(), fl), writable));
            }
        }
        Ok(())
    })();
    let _ = std::fs::remove_dir_all(&tmp);
    compiled?;
    let over: Vec<(String, String)> = wr
        .iter()
        .filter(|(_, v)| v.len() > 1)
        .map(|((r, f), v)| (format!("{r}{}", if *f { " (TELEM)" } else { "" }), repr_list(v)))
        .collect();
    let mut sorted = wr.clone();
    sorted.sort();
    let detail = if over.is_empty() {
        sorted
            .iter()
            .map(|((r, f), v)| {
                let base = r.rsplit('/').next().unwrap_or(r);
                format!("{base}{}:{}", if *f { "/T" } else { "" }, if v.is_empty() { "-".into() } else { repr_list(v) })
            })
            .collect::<Vec<_>>()
            .join(", ")
    } else {
        repr_dict(&over)
    };
    row("T4 one state", "nm_writable", Ok(over.is_empty()), detail);
    drop(row);
    if !rows.iter().any(|r| r.1 == "no_alloc") {
        rows.push((
            "M1 no heap".into(),
            "no_alloc".into(),
            "PASS".into(),
            "no pool / contiguous / malloc import in any layer object".into(),
        ));
    }
    let mut row = |rule: &str, check: &str, ok: Result<bool, &str>, detail: String| {
        let result = match ok {
            Ok(true) => "PASS".to_owned(),
            Ok(false) => "FAIL".to_owned(),
            Err(state) => state.to_owned(),
        };
        rows.push((rule.to_owned(), check.to_owned(), result, detail));
    };
    let rel_sw = wr
        .iter()
        .find(|(k, _)| k.0 == "src/features/shadows.c" && !k.1)
        .map(|(_, v)| v.clone())
        .ok_or("KeyError: ('src/features/shadows.c', False)")?;
    let shadows = src("src/features/shadows.c")?;
    let ab = re!(r"#define SHD_AB\(\) shd_S\.ab").replace_all(shadows, "");
    row(
        "release shadow policy",
        "no_rel_switch",
        Ok(rel_sw == ["shd_S"] && !ab.contains("shd_S.ab")),
        format!("release writable: {}; the A / B byte read only through SHD_AB() (0u outside TELEM)", repr_list(&rel_sw)),
    );
    let stock_h = src("src/stock/stock.h")?;
    let structs: Vec<String> = re!(r"struct (stock_\w+)\s*\{").captures_iter(stock_h).map(|c| c[1].to_owned()).collect();
    let exempt = ["stock_cam"];
    let na: Vec<&String> = structs
        .iter()
        .filter(|s| !exempt.contains(&s.as_str()))
        .filter(|s| !Regex::new(&format!(r"_Static_assert\([^;]*struct {s}\b")).is_ok_and(|r| r.is_match(stock_h)))
        .collect();
    row(
        "T5 layouts",
        "static_assert",
        Ok(na.is_empty()),
        format!("unasserted: {}; exempt: {}", if na.is_empty() { "none".into() } else { repr_list(&na) }, repr_list(&exempt)),
    );
    let bf: Vec<&str> = code
        .iter()
        .filter(|(_, s)| re!(r"(?m)^\s*(?:unsigned|signed|int|uint\d+_t|int\d+_t|u8|u16|u32)\s+\w+\s*:\s*\d+\s*;").is_match(s))
        .map(|(p, _)| p.as_str())
        .collect();
    row("T5 layouts", "no_bitfield", Ok(bf.is_empty()), if bf.is_empty() { "none".into() } else { bf.join(", ") });
    let mut raw: Vec<String> = Vec::new();
    for (p, s) in &code {
        if layer(p) == Some("stock") {
            continue;
        }
        let s2 = re!(r"0x[0-9A-Fa-f]{1,4}u?\b").replace_all(s, "");
        let s3 = s2.replace("0x7FFFFFFF", "").replace("0x80000000", "").replace("0xFFFFFFFF", "");
        if re!(r"0x[0-9A-Fa-f]{5,}").is_match(&s3) {
            raw.push(format!("{p} literal"));
        }
        if re!(r"\(\s*(?:const\s+)?(?:volatile\s+)?\w+\s*\*\s*\)\s*\(?\s*(?:uintptr_t|uint32_t|0x)").is_match(s) {
            raw.push(format!("{p} cast"));
        }
    }
    let detail = if raw.is_empty() { "no stock address literal / int->pointer cast outside src/stock".into() } else { raw.join(", ") };
    row("L0 stock", "raw_addr", Ok(raw.is_empty()), detail);
    let known = [("src/asm/43_lights.asm", 2usize), ("src/asm/45_occ_glue.asm", 1), ("src/asm/46_sky.asm", 3)];
    let mut seen: Vec<(String, usize)> = Vec::new();
    for r in glob_all(root) {
        if r == "src/hal/scis.c" || r == "src/stock/stock.h" || !(r.ends_with(".c") || r.ends_with(".h") || r.ends_with(".asm")) {
            continue;
        }
        let Ok(s) = py::read_lossy(&root.join(&r)) else { continue };
        let body = if r.ends_with(".asm") { re!(r";[^\n]*").replace_all(&s, "").into_owned() } else { strip_comments(&s) };
        let n = re!(r"call\s+D3D_SetScissors|0x181D50|STK_D3D_SETSCIS|stk_d3d_set_scissors").find_iter(&body).count();
        let defs = re!(r"%define\s+D3D_SetScissors").find_iter(&s).count();
        if n > defs {
            seen.push((r, n - defs));
        }
    }
    let allowed = |k: &str| known.iter().find(|(x, _)| *x == k).map_or(0, |(_, n)| *n);
    let new: Vec<(String, String)> = seen.iter().filter(|(k, v)| *v > allowed(k)).map(|(k, v)| (k.clone(), v.to_string())).collect();
    let legacy: Vec<(String, String)> =
        seen.iter().filter(|(k, _)| known.iter().any(|(x, _)| x == k)).map(|(k, v)| (k.clone(), v.to_string())).collect();
    row(
        "T6 gpu_own",
        "scis_owner",
        Ok(new.is_empty()),
        format!(
            "new writers: {}; legacy (allow-list, D6 next slice): {}",
            if new.is_empty() { "none".into() } else { repr_dict(&new) },
            repr_dict(&legacy)
        ),
    );
    let scis = src("src/hal/scis.c")?;
    row(
        "T6 gpu_own",
        "scis_region",
        Ok(scis.matches("stk_d3d_set_scissors").count() == 1
            && re!(r"gown_begin\(GOR_SCIS\);\s*stk_d3d_set_scissors\([^;]*\);\s*gown_end\(GOR_SCIS, GO_SCIS\)").is_match(scis)),
        "the one D3D call in hal/scis sits in gown_begin / gown_end".into(),
    );
    let man = json::parse(&read(root, "src/features/shadows.json")?)?;
    let contains = |v: &Value, needle: &str| match v {
        Value::Str(s) => s.contains(needle),
        Value::Arr(a) => a.iter().any(|x| x.as_str() == Some(needle)),
        Value::Obj(o) => o.iter().any(|(k, _)| k == needle),
        _ => false,
    };
    let int_only: BTreeSet<&str> = INT_ONLY.iter().copied().collect();
    let floats: Vec<&str> = lsrc.iter().filter(|r| !int_only.contains(*r)).copied().collect::<BTreeSet<_>>().into_iter().collect();
    row(
        "S2 simd",
        "simd_ctx",
        Ok(int_only == ["src/hal/rt.c", "src/hal/scis.c"].into()
            && man.get("hooks").arr().iter().all(|h| contains(h.get("simd"), "allowed"))),
        format!("int-only: {}; float files: {} (every hook thunk saves xmm0-7)", repr_list(&INT_ONLY), repr_list(&floats)),
    );
    let scan: Vec<&str> = files.iter().filter(|p| p.ends_with(".c")).map(String::as_str).collect();
    let mut joined = String::new();
    for p in &scan {
        joined.push_str(src(p)?);
    }
    let used: BTreeSet<String> =
        re!(r"\b(stk_\w+)\s*\(").captures_iter(&joined).map(|c| c[1].to_owned()).filter(|u| u != "stk_ptr" && u != "stk_off").collect();
    let vias: Vec<&str> = man.get("reads").arr().iter().chain(man.get("writes").arr()).map(|r| r.get("via").str()).collect();
    let via_text = vias.join(" ");
    let via: BTreeSet<&str> = re!(r"\bstk_\w+\b").find_iter(&via_text).map(|m| m.as_str()).collect();
    let miss: Vec<&String> = used.iter().filter(|u| !via.contains(u.as_str())).collect();
    row(
        "T1 no mirror",
        "manifest_stock",
        Ok(miss.is_empty()),
        format!(
            "accessors ({} files) not in the manifest reads / writes: {} (mirrors themselves: REVIEW)",
            scan.len(),
            if miss.is_empty() { "none".into() } else { repr_list(&miss) }
        ),
    );
    let pt = read(root, "src/asm/11_patch_table.asm")?;
    let own: Vec<&str> = man
        .get("hooks")
        .arr()
        .iter()
        .map(|h| h.get("thunk").str())
        .filter(|t| !Regex::new(&format!(r"{t}[^\n]*; owner shadows")).is_ok_and(|r| r.is_match(&pt)))
        .collect();
    row(
        "runtime patch ownership",
        "patch_owner",
        if own.is_empty() { Ok(true) } else { Err("NOT YET") },
        format!(
            "shadows rows tagged; {}. The other ~300 rows carry no owner tag yet (generator L0 / single patch table missing)",
            if own.is_empty() { "all 4 hooks".into() } else { format!("untagged: {}", repr_list(&own)) }
        ),
    );
    row(
        "R-5",
        "lever_reg",
        if man.get("levers") == &Value::Arr(vec![]) { Ok(true) } else { Err("NOT YET") },
        "manifest: no levers; the registry cross-check needs the shared cost/lever registry file (not built)".into(),
    );
    let raw_shadows = read(root, "src/features/shadows.c")?;
    let ship = ["SHD_RCV_SCIS", "SHD_RCV_SKIP"]
        .iter()
        .all(|d| Regex::new(&format!(r"(?m)^#define {d} 0\b")).is_ok_and(|r| r.is_match(&raw_shadows)));
    row(
        "ship",
        "ship_state",
        Ok(ship),
        "SHD_RCV_SCIS 0 + SHD_RCV_SKIP 0 (flip needs the 197 record + a real SHD_CLIP_CAP: shadows.md 3)".into(),
    );
    row(
        "M2 bytes",
        "manifest_bytes",
        Ok(man.get("bytes").get("permanent").int() == Some(64) && re!(r"sizeof\(struct shd_state\) == 64u").is_match(shadows)),
        "manifest permanent 64 = the _Static_assert; arena sum vs budget: NOT YET (no arena budget table)".into(),
    );
    row(
        "equiv",
        "shd_equiv",
        Err("see suite"),
        "tests/emu_shadows.py (run_all suite shadows) vs tests/fixtures/shadows_old_g197h.json".into(),
    );
    row("T7 contracts", "cbmc", Err("see trial"), "tests/cbmc/run.sh (D7 trial; gate use = owner decision)".into());
    row("B1", "cost_ratchet", Err("NOT YET"), "no baseline file of main yet: emu_shadows prints the first counts (B5)".into());
    Ok(rows)
}

/// The printed table and its count line.
#[must_use]
pub fn table(rows: &[Row]) -> String {
    let w = [
        rows.iter().map(|r| chars(&r.0)).max().unwrap_or(0),
        rows.iter().map(|r| chars(&r.1)).max().unwrap_or(0),
        rows.iter().map(|r| chars(&r.2)).max().unwrap_or(0),
    ];
    let pad = |s: &str, n: usize| format!("{s}{}", " ".repeat(n.saturating_sub(chars(s))));
    let mut out = format!("{} | {} | {} | detail\n", pad("rule", w[0]), pad("check", w[1]), pad("result", w[2]));
    for r in rows {
        let _ = writeln!(out, "{} | {} | {} | {}", pad(&r.0, w[0]), pad(&r.1, w[1]), pad(&r.2, w[2]), r.3);
    }
    let pass = rows.iter().filter(|r| r.2 == "PASS").count();
    let fail = rows.iter().filter(|r| r.2 == "FAIL").count();
    let _ = writeln!(out, "{} checks: {pass} PASS, {fail} FAIL, {} other", rows.len(), rows.len() - fail - pass);
    out
}

/// `rules_gate.py`: the table of the tree at `root`; exit 1 on any FAIL.
#[must_use]
pub fn main(args: &[String]) -> i32 {
    const USAGE: &str = "usage: gate rules [-h] [--root DIR]";
    let mut root = crate::root();
    let mut it = args.iter();
    while let Some(a) = it.next() {
        match a.as_str() {
            "-h" | "--help" => {
                println!("{USAGE}\n\nLayer-contract checks for the layered sources; exit 1 on any FAIL.");
                return 0;
            }
            "--root" => match it.next().filter(|v| crate::is_value(v)) {
                Some(v) => root = PathBuf::from(v),
                None => return crate::usage_error(USAGE, "gate rules", "argument --root: expected one argument"),
            },
            _ => return crate::usage_error(USAGE, "gate rules", &format!("unrecognized arguments: {a}")),
        }
    }
    match rows(&root) {
        Ok(rows) => {
            print!("{}", table(&rows));
            i32::from(rows.iter().any(|r| r.2 == "FAIL"))
        }
        Err(e) => {
            eprintln!("{e}");
            1
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn table_pads_to_the_rows() {
        let rows = vec![
            ("L layers".to_owned(), "inc_graph".to_owned(), "PASS".to_owned(), "16 files".to_owned()),
            ("B1".to_owned(), "cost_ratchet".to_owned(), "NOT YET".to_owned(), "x".to_owned()),
        ];
        assert_eq!(
            table(&rows),
            "rule     | check        | result  | detail\nL layers | inc_graph    | PASS    | 16 files\nB1       | cost_ratchet | NOT YET | x\n2 checks: 1 PASS, 0 FAIL, 1 other\n"
        );
        assert_eq!(normpath("src/features/../hal/rt.h"), "src/hal/rt.h");
        assert_eq!(layer("src/hal/x.c"), Some("hal"));
    }
}
