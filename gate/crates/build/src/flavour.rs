//! Build flavours, cave sizes, optimization levels and tags (docs/ARCHITECTURE.md "Build flavours"; were the tables
//! and helpers of `tools/build.py`): exactly three flavours (D-arch-238): release (default), playtest (release + bug
//! snapshots and crash capture) and dev (playtest + the telemetry / xl agent set; agent-only, the tag holds `dev`;
//! was ptagent). `--owner-test` adds OWNERTEST to a dev flavour (the owner's pad switches; the tag ends in `o` before the
//! flavour suffix).

use crate::cmod::ORG;
use crate::json::Value;

pub const STOCK_SHA: &str = "ed3a8e962351ad6c4b3b620768fb6a0bda658963390252439ea036d5ede3a3ac";
/// `CALL 0x56960` at 0x15CB1, redirected to the cave.
pub const HOOK_VA: i64 = 0x1_5CB1;
pub const HOOK_ORIG: [u8; 5] = [0xe8, 0xaa, 0x0c, 0x04, 0x00];
pub const OPT_LEVELS: [&str; 3] = ["O2", "Os", "O3"];
/// The dev region (D-arch-237): src/recipe/memory.tsv `dev_region_bytes`, given to playtest and dev C as `-DDV_CAP` (src/dev/dv_mem.c refuses past it). The parity test of tools/h7 holds the two equal.
pub const DEV_REGION_BYTES: u32 = 10_485_760;
/// Default cave size by flavour (image end = ORG + size; caves grow as features
/// require, D-arch-13 / D-arch-124: no image-end limit). MEM v0 + the shadow round batch (every flavour; release C about +0x2C00 with about 7 KB BSS-in-image).
pub const CAVE_SIZES: [(&str, i64); 3] = [("release", 0x6_F000), ("playtest", 0x7_8000), ("dev", 0xB_A000)];   // #631: the xl frame queue (src/dev/xl/xq.c) +0x2000 in the dev flavour; #633: the stream registry (src/dev/xl/xs.c) +0x1000; #736: dev = the former ptagent
/// O3: the same page growth as O2, unmeasured at O3.
pub const CAVE_SIZES_O3: [(&str, i64); 3] = [("release", 0x7_8000), ("playtest", 0x8_2000), ("dev", 0xC_B000)];

/// The cave size of a flavour at an optimization level.
#[must_use]
pub fn cave_size(name: &str, opt: &str) -> Option<i64> {
    let find = |t: &[(&str, i64)]| t.iter().find(|(n, _)| *n == name).map(|(_, s)| *s);
    if opt == "O3" { find(&CAVE_SIZES_O3).or_else(|| find(&CAVE_SIZES)) } else { find(&CAVE_SIZES) }
}

/// The flavour switches of a build. `dev` implies `playtest` ([`Flags::set_dev`]).
#[derive(Debug, Clone, Copy, Default, PartialEq, Eq)]
#[allow(clippy::struct_excessive_bools)]
pub struct Flags {
    pub playtest: bool,
    pub dev: bool,
    pub owner_test: bool,
    /// `--dbg-stats` (#381, D-arch-117): defines PFDBG, the debug detail lines of the stats page (`src/pf_ov.c`); any flavour, off by default.
    pub dbg_stats: bool,
}

impl Flags {
    /// `--dev`: the dev flavour is playtest + the dev set.
    pub fn set_dev(&mut self) {
        self.dev = true;
        self.playtest = true;
    }
    /// The flavour name.
    #[must_use]
    pub fn flavour(&self) -> &'static str {
        if self.dev {
            "dev"
        } else if self.playtest {
            "playtest"
        } else {
            "release"
        }
    }
    /// The C module's -D list: [`c_defines`], then `DV_CAP` (playtest and dev: the 10 MB dev region, D-arch-237), then OWNERTEST and PFDBG.
    #[must_use]
    pub fn defines(&self) -> Vec<String> {
        let mut d: Vec<String> = c_defines(self).iter().map(|s| (*s).to_owned()).collect();
        if self.playtest || self.dev {
            d.push(format!("DV_CAP={DEV_REGION_BYTES}"));
        }
        if self.owner_test {
            d.push("OWNERTEST".into());
        }
        if self.dbg_stats {
            d.push("PFDBG".into());
        }
        // #330: a rating build (H720_RATE=rad|dec|res|shd|geaa|ip|ptl|tl|ai) pins that one lever under the owner's BACK + D-pad (src/playtest/pt_rate.c);
        // owner-test playtest / dev only, never in the manifest (name such a tag ...r330<lever>o...)
        if let Some(n) = rate_lever(&std::env::var("H720_RATE").unwrap_or_default()).filter(|_| self.owner_test && self.playtest) {
            d.push(format!("RATE_LEV={n}"));
        }
        d
    }
    /// The nasm `%define X 1` lines, in build.py's order.
    #[must_use]
    pub fn asm_defines(&self) -> String {
        let mut s = String::new();
        for (on, name) in [(self.dev, "TELEM"), (self.playtest, "PLAYTEST"), (self.dev, "DEVBUILD"), (self.owner_test, "OWNERTEST")] {
            if on {
                s.push_str("%define ");
                s.push_str(name);
                s.push_str(" 1\n");
            }
        }
        // #330: where the asm IP wrappers read the interpolation switch: the menu's fixed byte g_ip_en in every image, the C byte rate_ip_en
        // (pt_rate.c, the owner's IP rating step) in a rating build (owner-test playtest + H720_RATE=<lever>). A text define: no bytes in any other image
        let rate = self.owner_test && self.playtest && rate_lever(&std::env::var("H720_RATE").unwrap_or_default()).is_some();
        s.push_str(if rate { "%define IP_EN_SRC OCC_rate_ip_en\n" } else { "%define IP_EN_SRC g_ip_en\n" });
        s
    }
}

/// The `RATE_LEV` number of an `H720_RATE` lever name (`RL_*` in `pt_rate.c`), `None` for any other value.
#[must_use]
pub fn rate_lever(v: &str) -> Option<u32> {
    ["rad", "dec", "res", "shd", "geaa", "ip", "ptl", "tl", "ai"].iter().position(|n| *n == v).and_then(|i| u32::try_from(i + 1).ok())
}

/// The C module's -D list per flavour (release: none); dev = TELEM + PLAYTEST + DEVBUILD. Only `dev` and `playtest` count.
#[must_use]
pub fn c_defines(f: &Flags) -> Vec<&'static str> {
    if f.dev {
        vec!["TELEM", "PLAYTEST", "DEVBUILD"]
    } else if f.playtest {
        vec!["PLAYTEST"]
    } else {
        vec![]
    }
}

/// The optimization level: `--opt` wins over the legacy `H720_COPT` (`copt`, default -O2); ordinary builds stay O2.
///
/// # Errors
/// Not one of [`OPT_LEVELS`].
pub fn optimization(opt: Option<&str>, copt: &str) -> Result<String, String> {
    let level = opt.map_or_else(|| copt.strip_prefix('-').unwrap_or(copt).to_owned(), str::to_owned);
    if OPT_LEVELS.contains(&level.as_str()) { Ok(level) } else { Err(format!("unsupported optimization {level} (use --opt O2, Os or O3)")) }
}

/// An explicit optimization owns a tag suffix (`-o2`, `-os`, `-o3`, appended once); a contradictory suffix is refused.
///
/// # Errors
/// The tag ends in another level's suffix.
pub fn opt_tag(tag: &str, opt: Option<&str>) -> Result<String, String> {
    let suffix = format!("-{}", opt.unwrap_or("O2").to_lowercase());
    if let Some(s) = ["-o2", "-os", "-o3"].iter().find(|s| tag.ends_with(**s))
        && **s != suffix
    {
        return Err(format!("tag optimization suffix conflicts with --opt {}", opt.unwrap_or("None")));
    }
    Ok(if opt.is_none() || tag.ends_with(&suffix) { tag.to_owned() } else { format!("{tag}{suffix}") })
}

/// `--dbg-stats` tags (#381): a `d` before an optional `o` (owner test), the flavour suffix (p, dev) and the level suffix
/// (t381d -> t381dp / t381d / t381ddev, t381do for a dbg-stats owner build).
#[must_use]
pub fn dbg_tag(tag: &str) -> bool {
    ["", "p", "dev"].iter().any(|f| {
        ["", "-o2", "-os", "-o3"].iter().any(|l| {
            let tail = format!("{f}{l}");
            tag.strip_suffix(&tail).is_some_and(|head| {
                let head = head.strip_suffix('o').unwrap_or(head);
                head.strip_suffix('d').is_some_and(|h| !h.is_empty() && !h.ends_with('-'))
            })
        })
    })
}

/// `--owner-test` tags: an `o` (not after `-`) before an optional flavour suffix (p, dev) and level suffix
/// (t215co, t215cop, t215codev, t215co-o3).
#[must_use]
pub fn owner_tag(tag: &str) -> bool {
    ["", "p", "dev"].iter().any(|f| {
        ["", "-o2", "-os", "-o3"].iter().any(|l| {
            let tail = format!("o{f}{l}");
            tag.strip_suffix(&tail).is_some_and(|head| !head.ends_with('-'))
        })
    })
}

/// Python's `hex(v)`.
#[must_use]
pub fn py_hex(v: i64) -> String {
    if v < 0 { format!("-0x{:x}", v.unsigned_abs()) } else { format!("0x{v:x}") }
}

/// The source ISA check's flags for a build manifest: its exact flavour and level (an old manifest is O2).
///
/// # Errors
/// What Python raised: no `cave_size` (`KeyError`), a value of the wrong type (`TypeError`).
pub fn isa_flags(manifest: &Value) -> Result<Vec<String>, String> {
    let empty = Value::Obj(vec![]);
    let flags = manifest.get("flags").unwrap_or(&empty);
    if !matches!(flags, Value::Obj(_)) {
        return Err("AttributeError: 'flags' is not a dict".into());
    }
    let mut out: Vec<String> = ["playtest", "dev"]
        .iter()
        .filter(|k| flags.get(k).is_some_and(Value::truthy))
        .map(|k| format!("--{k}"))
        .collect();
    if flags.get("owner_test").is_some_and(Value::truthy) {
        out.push("--owner-test".into());
    }
    if flags.get("dbg_stats").is_some_and(Value::truthy) {
        out.push("--dbg-stats".into());
    }
    let opt = match flags.get("opt") {
        None => "O2".to_owned(),
        Some(Value::Str(s)) => s.clone(),
        Some(_) => return Err("TypeError: opt is not a str".into()),
    };
    let cave = match manifest.get("cave_size") {
        None => return Err("KeyError: 'cave_size'".into()),
        Some(Value::Int(i)) => *i,
        Some(_) => return Err("TypeError: 'cave_size' cannot be interpreted as an integer".into()),
    };
    out.extend(["--opt".to_owned(), opt, "--cave-size".to_owned(), py_hex(cave)]);
    Ok(out)
}

/// The image end of a flavour's default cave at `opt`.
#[must_use]
pub fn image_end(name: &str, opt: &str) -> Option<i64> {
    cave_size(name, opt).map(|c| ORG + c)
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::json::parse;

    #[test]
    fn default_level_and_tag() {
        assert_eq!(optimization(None, "-O2").unwrap(), "O2");
        assert_eq!(opt_tag("t125", None).unwrap(), "t125");
    }

    #[test]
    fn explicit_and_legacy_levels() {
        for opt in OPT_LEVELS {
            assert_eq!(optimization(Some(opt), "-Os").unwrap(), opt);
        }
        assert_eq!(optimization(None, "-O3").unwrap(), "O3");
        assert_eq!(optimization(None, "-O1").unwrap_err(), "unsupported optimization O1 (use --opt O2, Os or O3)");
    }

    #[test]
    fn tags_are_unique_idempotent_and_keep_dev() {
        for opt in OPT_LEVELS {
            let tag = opt_tag("t125dev", Some(opt)).unwrap();
            assert_eq!(tag, format!("t125dev-{}", opt.to_lowercase()));
            assert_eq!(opt_tag(&tag, Some(opt)).unwrap(), tag);
        }
        for opt in [None, Some("O2"), Some("Os")] {
            assert!(opt_tag("t125-o3", opt).is_err());
        }
        assert_eq!(opt_tag("t125-o3", None).unwrap_err(), "tag optimization suffix conflicts with --opt None");
    }

    #[test]
    fn caves_only_grow_at_o3() {
        for (name, size) in CAVE_SIZES {
            assert_eq!(cave_size(name, "O2"), Some(size));
            assert_eq!(cave_size(name, "Os"), Some(size));
            assert!(cave_size(name, "O3").unwrap() > size);
            assert_eq!(cave_size(name, "O3").unwrap() % 4096, 0);
        }
    }

    #[test]
    fn manifest_isa_flags_include_level_and_flavour() {
        let m = parse(r#"{"cave_size": 724992, "flags": {"playtest": true, "dev": true, "opt": "O3"}}"#).unwrap();
        assert_eq!(isa_flags(&m).unwrap(), ["--playtest", "--dev", "--opt", "O3", "--cave-size", "0xb1000"]);
        assert_eq!(isa_flags(&parse(r#"{"cave_size": 417792}"#).unwrap()).unwrap(), ["--opt", "O2", "--cave-size", "0x66000"]);
        assert_eq!(isa_flags(&parse("{}").unwrap()).unwrap_err(), "KeyError: 'cave_size'");
    }

    /// #330: the rating-build lever names map to RL_* 1..9; anything else is no rating build.
    #[test]
    fn rate_lever_names() {
        assert_eq!(rate_lever("rad"), Some(1));
        assert_eq!(rate_lever("ai"), Some(9));
        assert_eq!(rate_lever(""), None);
        assert_eq!(rate_lever("RAD"), None);
    }

    #[test]
    fn owner_test_flag_and_tags() {
        let m = parse(r#"{"cave_size": 487424, "flags": {"playtest": true, "owner_test": true}}"#).unwrap();
        assert_eq!(isa_flags(&m).unwrap(), ["--playtest", "--owner-test", "--opt", "O2", "--cave-size", "0x77000"]);
        for tag in ["t215co", "t215cop", "t215codev", "t215co-o3"] {
            assert!(owner_tag(tag), "{tag}");
        }
        for tag in ["t215c", "t215cp", "t215cr", "t215cdev", "t215c-os", "t215cp-o2", "x-o"] {
            assert!(!owner_tag(tag), "{tag}");
        }
    }

    /// #381: `--dbg-stats` adds PFDBG to every flavour's defines, the tag carries a `d`, the manifest flag reaches the ISA check.
    #[test]
    fn dbg_stats_define_tag_and_manifest() {
        let d = Flags { dbg_stats: true, ..Flags::default() };
        assert_eq!(d.defines(), ["PFDBG"]);
        assert_eq!(Flags::default().defines(), Vec::<String>::new());
        let mut dev = Flags { dbg_stats: true, ..Flags::default() };
        dev.set_dev();
        assert_eq!(dev.defines(), ["TELEM", "PLAYTEST", "DEVBUILD", "DV_CAP=10485760", "PFDBG"]);
        for tag in ["t381d", "t381dp", "t381ddev", "t381do", "t381dop", "t381d-o3", "t381dp-os"] {
            assert!(dbg_tag(tag), "{tag}");
        }
        for tag in ["t381", "t381r", "t381p", "-d", "x-dp", "t381o", "t381dev"] {
            assert!(!dbg_tag(tag), "{tag}");
        }
        let m = parse(r#"{"cave_size": 487424, "flags": {"dbg_stats": true}}"#).unwrap();
        assert_eq!(isa_flags(&m).unwrap(), ["--dbg-stats", "--opt", "O2", "--cave-size", "0x77000"]);
    }

    #[test]
    fn flavours_and_defines() {
        let mut dev = Flags::default();
        dev.set_dev();
        let pt = Flags { playtest: true, ..Flags::default() };
        assert_eq!(Flags::default().flavour(), "release");
        assert_eq!(pt.flavour(), "playtest");
        assert_eq!(dev.flavour(), "dev");
        assert_eq!(pt.defines(), ["PLAYTEST", "DV_CAP=10485760"]);
        assert_eq!(dev.defines(), ["TELEM", "PLAYTEST", "DEVBUILD", "DV_CAP=10485760"]);
        let g = Flags { owner_test: true, ..dev };
        assert_eq!(g.defines(), ["TELEM", "PLAYTEST", "DEVBUILD", "DV_CAP=10485760", "OWNERTEST"]);
        assert_eq!(g.asm_defines(), "%define TELEM 1\n%define PLAYTEST 1\n%define DEVBUILD 1\n%define OWNERTEST 1\n%define IP_EN_SRC g_ip_en\n");
        assert_eq!(dev.asm_defines(), "%define TELEM 1\n%define PLAYTEST 1\n%define DEVBUILD 1\n%define IP_EN_SRC g_ip_en\n");
    }
}
