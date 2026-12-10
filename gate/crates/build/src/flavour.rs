//! Build flavours, cave sizes, optimization levels and tags (docs/ARCHITECTURE.md "Build flavours"; were the tables
//! and helpers of `tools/build.py`): release (default), telem (debug), study (telem + the tick-study thunks), playtest
//! (release + bug snapshots and crash capture), ptagent (playtest + the telem network agent; agent-only, the tag holds
//! `pta`). `--owner-test` adds OWNERTEST to a dev flavour (the owner's pad switches; the tag ends in `o` before the
//! flavour suffix).

use crate::cmod::ORG;
use crate::json::Value;

pub const STOCK_SHA: &str = "ed3a8e962351ad6c4b3b620768fb6a0bda658963390252439ea036d5ede3a3ac";
/// `CALL 0x56960` at 0x15CB1, redirected to the cave.
pub const HOOK_VA: i64 = 0x1_5CB1;
pub const HOOK_ORIG: [u8; 5] = [0xe8, 0xaa, 0x0c, 0x04, 0x00];
pub const OPT_LEVELS: [&str; 3] = ["O2", "Os", "O3"];
/// Default cave size by flavour (image end = ORG + size; caves grow as features
/// require, D-arch-13 / D-arch-124: no image-end limit). MEM v0 + the shadow round batch (every flavour; release C about +0x2C00 with about 7 KB BSS-in-image).
// #683 (S14 review round: the kernel-id check of the restore and the P4 target record, dw_kpatch.c): ptagent +0x1000 (the C module was 68 B over 0xC1000).
pub const CAVE_SIZES: [(&str, i64); 5] =
    [("release", 0x6_F000), ("telem", 0xC_F000), ("study", 0xD_0000), ("playtest", 0x8_4000), ("ptagent", 0xC_5000)];   // #700 (devdir.c, the dev root D:h720dev: caps and rotation of every dev file writer; telem was 0x3E4 B over, study 0xB24 B over): telem, study +0x1000, ptagent +0x1000 (0x1C B of room left); #687 (main overflowed telem by 0x56E4, study 0x4E24, playtest 0x84A0; ptagent had 0xD5C free): each dev cave = need rounded up to 0x1000 + 0x2000 headroom, release unchanged, the O3 table remeasured the same way (O3 ptagent was 0xD1C4 over);#705 (dev probe, dw_input.c: the RNG write log and hook timers): ptagent +0x3000; #698: ptagent +0x1000 (the DSOUND pool canary, src/dw/dw_pool.c, 64-entry list); #682 (dw_input.c: the input log, replay and bundle writer; +0xC04 B over after S4): ptagent +0x1000; #673 hardware step 2 (page tables copied through the NT self map, user-VA hash pass): telem, study, ptagent +0x1000 more; #673: telem, ptagent +0x1000 and study +0x2000 (dw_dump.c: the page hash, stash and the next-boot dump, +0xC04 B of C; main's study build was already 0x204 B over its cave); #671: playtest +0x1000 (the dw detectors and the next-boot report writer replace the 4 KB pt_crash.c record; +0xF20 C bytes net); #631: the xl frame queue (src/dev/xl/xq.c) +0x2000 in the three dev flavours that carry it; #633: the stream registry (src/dev/xl/xs.c) +0x1000
/// O3: measured at -O3 in #687 (need rounded up to 0x1000 + 0x2000 headroom; release already fits). -O3 is only used by `--opt O3` builds.
pub const CAVE_SIZES_O3: [(&str, i64); 5] =
    [("release", 0x7_8000), ("playtest", 0x9_0000), ("telem", 0xE_8000), ("study", 0xE_9000), ("ptagent", 0xD_E000)];   // #700 (devdir.c): O3 telem +0x2000, study +0x1000, ptagent +0x1000 (over by 0x12A4, 0x9E4, 0x704)

/// `H720_HL=1`: the #315 hot-loop profile is compiled into telem / study (HLPROF) and their cave grows by [`HL_CAVE`].
#[must_use]
pub fn hl_enabled() -> bool {
    std::env::var("H720_HL").is_ok_and(|v| v == "1")
}
/// The cave growth of the opt-in #315 profile (telem / study; page aligned).
pub const HL_CAVE: i64 = 0x3000;

/// The cave size of a flavour at an optimization level.
#[must_use]
pub fn cave_size(name: &str, opt: &str) -> Option<i64> {
    let find = |t: &[(&str, i64)]| t.iter().find(|(n, _)| *n == name).map(|(_, s)| *s);
    let base = if opt == "O3" { find(&CAVE_SIZES_O3).or_else(|| find(&CAVE_SIZES)) } else { find(&CAVE_SIZES) };
    if hl_enabled() && matches!(name, "telem" | "study") { base.map(|b| b + HL_CAVE) } else { base }
}

/// The flavour switches of a build.
#[derive(Debug, Clone, Copy, Default, PartialEq, Eq)]
#[allow(clippy::struct_excessive_bools)]
pub struct Flags {
    pub telem: bool,
    pub guard: bool,
    pub study: bool,
    pub playtest: bool,
    pub agent: bool,
    pub owner_test: bool,
    /// `--dbg-stats` (#381, D-arch-117): defines PFDBG, the debug detail lines of the stats page (`src/pf_ov.c`); any flavour, off by default.
    pub dbg_stats: bool,
}

impl Flags {
    /// The flavour name.
    #[must_use]
    pub fn flavour(&self) -> &'static str {
        if self.playtest && self.agent {
            "ptagent"
        } else if self.telem && self.study {
            "study"
        } else if self.telem {
            "telem"
        } else if self.playtest {
            "playtest"
        } else {
            "release"
        }
    }
    /// The C module's -D list: [`c_defines`] plus GUARD and OWNERTEST.
    #[must_use]
    pub fn defines(&self) -> Vec<String> {
        let mut d: Vec<String> = c_defines(self).iter().map(|s| (*s).to_owned()).collect();
        if self.guard {
            d.push("GUARD".into());
        }
        if self.owner_test {
            d.push("OWNERTEST".into());
        }
        if self.dbg_stats {
            d.push("PFDBG".into());
        }
        // #290 / #323: a release- or playtest-flavour test build (hardware proof of the crash reset / record) forces a kernel stop or an exception;
        // never a shipped build: only this environment switch adds it (H720_RCTEST=stop | exc, optionally :FRAMES), the manifest does not carry it
        if matches!(self.flavour(), "release" | "playtest") {
            let v = std::env::var("H720_RCTEST").unwrap_or_default();
            let (kind, frames) = v.split_once(':').unwrap_or((v.as_str(), ""));
            let name = match kind {
                "stop" => Some("RCTEST_STOP"),
                "exc" => Some("RCTEST_EXC"),
                _ => None,
            };
            if let Some(n) = name {
                d.push(n.into());
                if frames.parse::<u32>().is_ok() {
                    d.push(format!("RCTEST_FRAMES={frames}"));
                }
            }
        }
        // #594 (D-arch-168): the hang record's hardware proof, H720_RCTEST=HANG_PASSIVE | HANG_DISPATCH | HANG_FXBUSY | HANG_HIGH (optionally :FRAMES), in every dev flavour
        // (playtest, ptagent, telem); never a shipped build, the manifest does not carry it. src/dev/hang.c rc_test_frame spins at that class after RCTEST_FRAMES frames.
        if matches!(self.flavour(), "playtest" | "ptagent" | "telem") {
            let v = std::env::var("H720_RCTEST").unwrap_or_default();
            let (kind, frames) = v.split_once(':').unwrap_or((v.as_str(), ""));
            let class = match kind {
                "HANG_PASSIVE" => Some(1),
                "HANG_DISPATCH" => Some(2),
                "HANG_FXBUSY" => Some(3),
                "HANG_HIGH" => Some(4),
                _ => None,
            };
            if let Some(c) = class {
                d.push(format!("RCTEST_HANG={c}"));
                if frames.parse::<u32>().is_ok() {
                    d.push(format!("RCTEST_FRAMES={frames}"));
                }
            }
        }
        // #330: a rating build (H720_RATE=rad|dec|res|shd|geaa|ip|ptl|tl|ai) pins that one lever under the owner's BACK + D-pad (src/playtest/pt_rate.c);
        // owner-test playtest / ptagent only, never in the manifest (name such a tag ...r330<lever>o...)
        if let Some(n) = rate_lever(&std::env::var("H720_RATE").unwrap_or_default()).filter(|_| self.owner_test && self.playtest) {
            d.push(format!("RATE_LEV={n}"));
        }
        // #315: the hot-loop profile (src/dev/hl315.c, the HL_* sites, prof.c's fine histogram) is opt-in: only this environment switch adds it, to telem / study
        // (H720_HL=1); without it those flavours are byte-identical to a tree without #315 (the manifest does not carry it: name such a tag ...hl)
        if hl_enabled() && matches!(self.flavour(), "telem" | "study") {
            d.push("HLPROF".into());
        }
        d
    }
    /// The nasm `%define X 1` lines, in build.py's order.
    #[must_use]
    pub fn asm_defines(&self) -> String {
        let mut s = String::new();
        for (on, name) in [
            (self.guard, "GUARD"),
            (self.telem || self.agent, "TELEM"),
            (self.study, "TICKSTUDY"),
            (self.playtest, "PLAYTEST"),
            (self.agent, "PTAGENT"),
            (self.owner_test, "OWNERTEST"),
        ] {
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

/// The C module's -D list per flavour (release: none); ptagent = PLAYTEST + TELEM + PTAGENT. Only telem, playtest,
/// agent and study count (`c_defines(telem, playtest, agent, study)`).
#[must_use]
pub fn c_defines(f: &Flags) -> Vec<&'static str> {
    let mut d: Vec<&'static str> = if f.playtest && f.agent {
        vec!["TELEM", "PLAYTEST", "PTAGENT"]
    } else if f.telem {
        vec!["TELEM", "FLIGHTREC"]
    } else if f.playtest {
        vec!["PLAYTEST"]
    } else {
        vec![]
    };
    if f.study {
        d.push("TICKSTUDY");
    }
    d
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

/// `--dbg-stats` tags (#381): a `d` before an optional `o` (owner test), the flavour suffix (r, p, s, pta) and the level suffix
/// (t381d -> t381dr / t381dp / t381d / t381ds / t381dpta, t381do for a dbg-stats owner build).
#[must_use]
pub fn dbg_tag(tag: &str) -> bool {
    ["", "r", "p", "s", "pta"].iter().any(|f| {
        ["", "-o2", "-os", "-o3"].iter().any(|l| {
            let tail = format!("{f}{l}");
            tag.strip_suffix(&tail).is_some_and(|head| {
                let head = head.strip_suffix('o').unwrap_or(head);
                head.strip_suffix('d').is_some_and(|h| !h.is_empty() && !h.ends_with('-'))
            })
        })
    })
}

/// `--owner-test` tags: an `o` (not after `-`) before an optional flavour suffix (p, s, pta) and level suffix
/// (t215co, t215cop, t215cos, t215copta, t215co-o3).
#[must_use]
pub fn owner_tag(tag: &str) -> bool {
    ["", "p", "s", "pta"].iter().any(|f| {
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
    let mut out: Vec<String> = ["telem", "study", "playtest", "agent", "guard"]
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
    fn tags_are_unique_idempotent_and_keep_pta() {
        for opt in OPT_LEVELS {
            let tag = opt_tag("t125pta", Some(opt)).unwrap();
            assert_eq!(tag, format!("t125pta-{}", opt.to_lowercase()));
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
        let m = parse(r#"{"cave_size": 724992, "flags": {"telem": true, "study": true, "opt": "O3"}}"#).unwrap();
        assert_eq!(isa_flags(&m).unwrap(), ["--telem", "--study", "--opt", "O3", "--cave-size", "0xb1000"]);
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
        for tag in ["t215co", "t215cop", "t215cos", "t215copta", "t215co-o3"] {
            assert!(owner_tag(tag), "{tag}");
        }
        for tag in ["t215c", "t215cp", "t215cr", "t215cpta", "t215c-os", "t215cp-o2", "x-o"] {
            assert!(!owner_tag(tag), "{tag}");
        }
    }

    /// #381: `--dbg-stats` adds PFDBG to every flavour's defines, the tag carries a `d`, the manifest flag reaches the ISA check.
    #[test]
    fn dbg_stats_define_tag_and_manifest() {
        let d = Flags { dbg_stats: true, ..Flags::default() };
        assert_eq!(d.defines(), ["PFDBG"]);
        assert_eq!(Flags::default().defines(), Vec::<String>::new());
        assert_eq!(Flags { dbg_stats: true, telem: true, ..Flags::default() }.defines(), ["TELEM", "FLIGHTREC", "PFDBG"]);
        for tag in ["t381d", "t381dr", "t381dp", "t381ds", "t381dpta", "t381do", "t381dop", "t381d-o3", "t381dr-os"] {
            assert!(dbg_tag(tag), "{tag}");
        }
        for tag in ["t381", "t381r", "t381p", "-d", "x-dp", "t381o"] {
            assert!(!dbg_tag(tag), "{tag}");
        }
        let m = parse(r#"{"cave_size": 487424, "flags": {"dbg_stats": true}}"#).unwrap();
        assert_eq!(isa_flags(&m).unwrap(), ["--dbg-stats", "--opt", "O2", "--cave-size", "0x77000"]);
    }

    #[test]
    fn flavours_and_defines() {
        let f = |telem, study, playtest, agent| Flags { telem, study, playtest, agent, ..Flags::default() };
        assert_eq!(f(false, false, false, false).flavour(), "release");
        assert_eq!(f(true, true, false, false).flavour(), "study");
        assert_eq!(f(false, false, true, true).flavour(), "ptagent");
        assert_eq!(f(true, false, false, false).defines(), ["TELEM", "FLIGHTREC"]);
        assert_eq!(f(false, false, true, true).defines(), ["TELEM", "PLAYTEST", "PTAGENT"]);
        assert_eq!(f(true, true, false, false).defines(), ["TELEM", "FLIGHTREC", "TICKSTUDY"]);
        let g = Flags { guard: true, owner_test: true, ..f(true, false, false, false) };
        assert_eq!(g.defines(), ["TELEM", "FLIGHTREC", "GUARD", "OWNERTEST"]);
        assert_eq!(g.asm_defines(), "%define GUARD 1\n%define TELEM 1\n%define OWNERTEST 1\n%define IP_EN_SRC g_ip_en\n");
        assert_eq!(f(false, false, true, true).asm_defines(), "%define TELEM 1\n%define PLAYTEST 1\n%define PTAGENT 1\n%define IP_EN_SRC g_ip_en\n");
    }
}
