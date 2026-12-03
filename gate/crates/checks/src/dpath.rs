//! `dpath` (#257, slice 4 of #238, D-arch-64 and its 12-01 addendum): the built release image holds no `\??\D:` path but
//! the two the release writes, `\??\D:\screenshots` and `\??\D:\halo_hd.ini`. `D:\crash.log`, `D:\debug.log`,
//! `D:\bugs` and the old `D:\aa` are dev/playtest only. The check reads the image's bytes (ASCII and UTF-16LE, the two
//! ways a path literal sits in a binary), so a path built by a macro or an included file is seen as the compiler left
//! it, not as the source spells it.

use std::fmt::Write as _;
use std::path::Path;

/// The prefix every D: path of the kernel namespace starts with (the drive letter is matched in either case).
pub const PREFIX: &str = "\\??\\D:";

/// What a release image may hold as whole strings (D-arch-64, its 12-01 addendum and D-arch-74; widening it needs an
/// owner line on #238): the ini, the screenshots folder, and the two literals of the direct-boot D: remap `fx_dmap`
/// (src/fsx.c: the probe open of the bare root `\??\D:\` and the symbolic link name `\??\D:`; without the remap a
/// release cannot save screenshots or read the ini after an autoboot). Anything inside `\??\D:\screenshots\` is
/// allowed too (see `allowed`: the release image builds `shot0000.bmp` and `occ0000.bin` there). D-arch-80 / D-arch-87 (#290)
/// add `\??\D:\crashes`, the capped crash-report folder (two fixed slot names and one temp, `src/crash_rel.c`).
pub const ALLOWED: [&str; 5] = ["\\??\\D:\\screenshots", "\\??\\D:\\halo_hd.ini", "\\??\\D:\\", "\\??\\D:", "\\??\\D:\\crashes"];

/// Whether `path` is on the allowlist: a listed string, or a path inside the screenshots or the crashes folder (after a
/// separator, so `\??\D:\screenshotsX` is not) whose components are all non-empty and none is `.` or `..` (so neither
/// `screenshots\..\debug.log` nor `screenshots\\x` is).
#[must_use]
pub fn allowed(path: &str) -> bool {
    ALLOWED.contains(&path)
        || [ALLOWED[0], ALLOWED[4]].iter().any(|dir| {
            path.strip_prefix(dir)
                .and_then(|rest| rest.strip_prefix('\\'))
                .is_some_and(|inside| inside.split('\\').all(|c| !c.is_empty() && c != "." && c != ".."))
        })
}

/// Longest literal read (a path literal is a C string; a longer run is cut and is a violation).
const MAX_PATH: usize = 128;

/// One `\??\D:` literal found in an image.
#[derive(Debug, Clone, PartialEq, Eq)]
pub struct Hit {
    /// Byte offset in the image.
    pub off: usize,
    /// True when stored as UTF-16LE.
    pub wide: bool,
    /// The whole literal up to its terminator; a byte outside 0x20..0x7f is shown as `\xNN`.
    pub path: String,
    /// True when the literal did not end in NUL (or the end of the image) after printable characters only: a stray
    /// byte inside it, or a run longer than `MAX_PATH`. Such a literal is always a violation.
    pub dirty: bool,
}

fn is_prefix_at(img: &[u8], i: usize, step: usize) -> bool {
    PREFIX.bytes().enumerate().all(|(k, want)| {
        img.get(i + k * step).is_some_and(|&b| b == want || (k == 4 && b == want.to_ascii_lowercase()))
            && (step == 1 || img.get(i + k * step + 1) == Some(&0))
    })
}

/// The literal at `i` and whether it is dirty: only NUL (a 16-bit NUL when wide) or the end of the image ends it.
fn read_path(img: &[u8], i: usize, step: usize) -> (String, bool) {
    let (mut s, mut dirty) = (String::new(), false);
    for k in 0..=MAX_PATH {
        let p = i + k * step;
        let Some(&b) = img.get(p) else { break };
        let hi = if step == 2 { img.get(p + 1).copied().unwrap_or(0) } else { 0 };
        if b == 0 && hi == 0 {
            break;
        }
        if k == MAX_PATH {
            dirty = true;
            break;
        }
        if (0x20..0x7f).contains(&b) && hi == 0 {
            s.push(char::from(b));
        } else {
            dirty = true;
            let _ = write!(s, "\\x{b:02x}");
            if hi != 0 {
                let _ = write!(s, "\\x{hi:02x}");
            }
        }
    }
    (s, dirty)
}

/// Every `\??\D:` literal of `img`, in offset order, ASCII and UTF-16LE.
#[must_use]
pub fn scan(img: &[u8]) -> Vec<Hit> {
    let mut hits = Vec::new();
    for (wide, step) in [(false, 1usize), (true, 2)] {
        let n = PREFIX.len() * step;
        for i in 0..img.len().saturating_sub(n - 1) {
            if is_prefix_at(img, i, step) {
                let (path, dirty) = read_path(img, i, step);
                hits.push(Hit { off: i, wide, path, dirty });
            }
        }
    }
    hits.sort_by_key(|h| h.off);
    hits
}

/// The literals of `img` that are not on the allowlist and are not the stock image's own (`stock` is the base image
/// the build patches: Halo's own `\??\D:` link name at the same offset is not ours to remove).
#[must_use]
pub fn violations(img: &[u8], stock: Option<&[u8]>) -> Vec<Hit> {
    let own = stock.map(scan).unwrap_or_default();
    scan(img).into_iter().filter(|h| (h.dirty || !allowed(&h.path)) && !own.contains(h)).collect()
}

/// The report of one image: (passed, lines).
#[must_use]
pub fn report(name: &str, img: &[u8], stock: Option<&[u8]>) -> (bool, Vec<String>) {
    let all = scan(img);
    let bad = violations(img, stock);
    let mut out = Vec::new();
    if bad.is_empty() {
        out.push(format!("dpath: {name}: {} D: literal(s), all on the allowlist ({})", all.len(), ALLOWED.join(", ")));
        return (true, out);
    }
    out.push(format!("dpath: FAIL {name}: {} D: literal(s) not on the allowlist ({}):", bad.len(), ALLOWED.join(", ")));
    for h in &bad {
        let mut l = String::new();
        let _ = write!(l, "  {:#08x} {} {:?}", h.off, if h.wide { "utf16" } else { "ascii" }, h.path);
        out.push(l);
    }
    out.push("fix: guard the path by flavour (PLAYTEST / TELEM) in the source; the allowlist changes only with an owner line on #238".to_owned());
    (false, out)
}

/// The check on an image file, with the stock image it was built from (when given, its own literals do not count).
#[must_use]
pub fn check(xbe: &Path, stock: Option<&Path>) -> (bool, Vec<String>) {
    let read = |p: &Path| std::fs::read(p).map_err(|e| format!("dpath: FAIL {}: {e}", p.display()));
    let stock = match stock.map(read).transpose() {
        Ok(s) => s,
        Err(e) => return (false, vec![e]),
    };
    match read(xbe) {
        Ok(img) => report(&xbe.display().to_string(), &img, stock.as_deref()),
        Err(e) => (false, vec![e]),
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    fn wide(s: &str) -> Vec<u8> {
        s.bytes().flat_map(|b| [b, 0]).collect()
    }

    /// An image shaped like a release: the two allowed paths, other strings, no other D: path.
    fn good() -> Vec<u8> {
        let mut v = b"MZ\0\0some text\0".to_vec();
        v.extend_from_slice(b"\\??\\D:\\screenshots\0");
        v.extend_from_slice(b"\\??\\C:\\other\0\\Device\\Harddisk0\0");
        v.extend_from_slice(b"\\??\\D:\\halo_hd.ini\0");
        v.extend_from_slice(&wide("\\??\\D:\\screenshots"));
        v.extend_from_slice(&[0, 0, 0xff, 0x01]);
        v
    }

    #[test]
    fn the_two_allowed_paths_pass() {
        let (ok, out) = report("good", &good(), None);
        assert!(ok, "{out:?}");
        assert_eq!(scan(&good()).len(), 3);
    }

    #[test]
    fn screenshots_files_and_the_remap_literals_pass() {
        let mut img = good();
        for ok in ["\\??\\D:\\screenshots\\shot0000.bmp", "\\??\\D:\\screenshots\\occ0000.bin", "\\??\\D:\\", "\\??\\D:"] {
            img.extend_from_slice(ok.as_bytes());
            img.push(0);
        }
        let (ok, out) = report("remap", &img, None);
        assert!(ok, "{out:?}");
    }

    #[test]
    fn the_crash_report_folder_and_its_files_pass_but_not_look_alikes() {
        for ok in ["\\??\\D:\\crashes", "\\??\\D:\\crashes\\crash0001.txt", "\\??\\D:\\crashes\\crash0000.tmp"] {
            assert!(allowed(ok), "{ok}");
        }
        for bad in ["\\??\\D:\\crashesX", "\\??\\D:\\crashes\\..\\debug.log", "\\??\\D:\\crashes\\\\x", "\\??\\D:\\crashes\\", "\\??\\D:\\crash.log"] {
            assert!(!allowed(bad), "{bad}");
        }
    }

    #[test]
    fn a_planted_ascii_path_fails() {
        let planted_all = [
            "\\??\\D:\\crash.log",
            "\\??\\D:\\debug.log",
            "\\??\\D:\\bugs",
            "\\??\\D:\\aa",
            "\\??\\D:\\screenshotsX",
            "\\??\\D:\\foo",
            "\\??\\d:\\debug.log",
        ];
        for planted in planted_all {
            let mut img = good();
            img.extend_from_slice(planted.as_bytes());
            img.push(0);
            let (ok, out) = report("planted", &img, None);
            assert!(!ok, "{planted}: {out:?}");
            let v = violations(&img, None);
            assert_eq!(v.len(), 1, "{planted}: {v:?}");
            assert_eq!(v[0].path, planted);
            assert!(out.iter().any(|l| l.contains(&format!("{planted:?}"))), "{out:?}");
        }
    }

    #[test]
    fn a_planted_utf16_path_fails() {
        let mut img = good();
        let off = img.len();
        img.extend_from_slice(&wide("\\??\\D:\\bugs"));
        img.extend_from_slice(&[0, 0]);
        let v = violations(&img, None);
        assert_eq!(v, [Hit { off, wide: true, path: "\\??\\D:\\bugs".to_owned(), dirty: false }]);
    }

    #[test]
    fn a_planted_path_in_a_file_fails_through_check() {
        let t = crate::util::Tmp::new("dpath");
        let mut img = good();
        std::fs::write(t.0.join("bad.xbe"), {
            img.extend_from_slice(b"\\??\\D:\\debug.log\0");
            img
        })
        .expect("write");
        std::fs::write(t.0.join("ok.xbe"), good()).expect("write");
        assert!(check(&t.0.join("ok.xbe"), None).0);
        let (ok, out) = check(&t.0.join("bad.xbe"), None);
        assert!(!ok && out.iter().any(|l| l.contains("debug.log")), "{out:?}");
        assert!(!check(&t.0.join("missing.xbe"), None).0);
        assert!(!check(&t.0.join("ok.xbe"), Some(&t.0.join("no-stock"))).0);
    }

    #[test]
    fn the_stock_images_own_literal_is_not_ours() {
        let mut stock = vec![0u8; 16];
        stock.extend_from_slice(b"\\??\\D:\\old\0");
        let mut img = stock.clone();
        img.extend_from_slice(&good());
        assert!(report("img", &img, Some(&stock)).0);
        assert!(!report("img", &img, None).0);
        // the same literal added at another offset is ours
        img.extend_from_slice(b"\\??\\D:\\old\0");
        assert_eq!(violations(&img, Some(&stock)).len(), 1);
    }

    #[test]
    fn dot_and_empty_components_under_screenshots_fail() {
        for bad in [
            "\\??\\D:\\screenshots\\..\\debug.log",
            "\\??\\D:\\screenshots\\.\\x",
            "\\??\\D:\\screenshots\\\\x",
            "\\??\\D:\\screenshots\\x\\..",
            "\\??\\D:\\screenshots\\",
        ] {
            assert!(!allowed(bad), "{bad}");
            let mut img = good();
            img.extend_from_slice(bad.as_bytes());
            img.push(0);
            assert_eq!(violations(&img, None).len(), 1, "{bad}");
        }
        assert!(allowed("\\??\\D:\\screenshots\\a\\b.bmp"));
    }

    #[test]
    fn a_stray_byte_in_a_literal_makes_it_a_violation() {
        for tail in [&b"\x80x\0"[..], b"\tx\0", b"\x01\0", b"\x7f\0"] {
            for base in ["\\??\\D:\\halo_hd.ini", "\\??\\D:\\screenshots\\a"] {
                let mut img = good();
                img.extend_from_slice(base.as_bytes());
                img.extend_from_slice(tail);
                let v = violations(&img, None);
                assert_eq!(v.len(), 1, "{base} {tail:?}");
                assert!(v[0].dirty && v[0].path.contains("\\x"), "{v:?}");
            }
        }
        // the ticket's case, and the clean forms: NUL, or the end of the image
        let mut img = good();
        img.extend_from_slice(b"\\??\\D:\\halo_hd.ini\x80x\0");
        assert!(!report("x", &img, None).0);
        let mut end = good();
        end.extend_from_slice(b"\\??\\D:\\halo_hd.ini");
        assert!(report("x", &end, None).0);
        // a run longer than MAX_PATH without a NUL is cut and fails
        let mut long = good();
        long.extend_from_slice(b"\\??\\D:\\screenshots\\");
        long.extend_from_slice(&[b'a'; 200]);
        assert!(!report("x", &long, None).0);
        // a wide literal with a stray high byte
        let mut w = good();
        w.extend_from_slice(&wide("\\??\\D:\\halo_hd.ini"));
        w.extend_from_slice(&[0x41, 0x01, 0, 0]);
        assert!(!report("x", &w, None).0);
    }

    #[test]
    fn a_stock_literal_at_another_offset_fails() {
        let mut stock = vec![0u8; 8];
        stock.extend_from_slice(b"\\??\\D:\\old\0");
        let mut shifted = vec![0u8; 24];
        shifted.extend_from_slice(b"\\??\\D:\\old\0");
        assert!(report("s", &stock.clone(), Some(&stock)).0);
        assert!(!report("s", &shifted, Some(&stock)).0);
    }

    #[test]
    fn short_and_empty_images_are_fine() {
        assert_eq!(scan(&[]).len(), 0);
        assert_eq!(scan(b"\\??\\D").len(), 0);
    }
}
