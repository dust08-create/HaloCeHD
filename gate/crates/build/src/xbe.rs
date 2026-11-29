//! Add a code/data section to an Xbox XBE (was `tools/xbe_add_section.py`). A local replacement for grimdoomer's
//! `XboxImageXploder`; the layout mirrors it byte for byte (stock Halo + ".cave" 0x2000 == the 720pV1.xbe header):
//!
//! ```text
//! [image hdr][cert...][section table + NEW entry][page-ref words, renumbered sequentially: sec i head=base+2i,
//! tail=base+2(i+1)][section names, NEW name last][align 4][rest of the old header blob shifted; pointers into it fixed]
//! ```
//!
//! The new section: VA = `align_up(max(va+vs), 0x1000)`; raw = `align_up(last raw end, 0x1000)`, inserted into the
//! file at that offset (later bytes shifted). `ImageSize::Xploder` adds the section size to `SizeOfImage` as
//! `XboxImageXploder` does; `Exact` (default) sets it to `align(maxVA+VS)-base`, which stays correct for large caves.

use crate::proc::{Fail, Res};

const SEC: usize = 0x38;
/// Image-header fields that are VAs pointing into the header blob after the names (debug paths, library versions,
/// kernel / xapi library, logo).
const HDR_PTRS: [usize; 7] = [0x14C, 0x150, 0x154, 0x164, 0x168, 0x16C, 0x170];

/// How `SizeOfImage` is set (`--image-size`).
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum ImageSize {
    Exact,
    Xploder,
}

impl ImageSize {
    /// The `--image-size` choice, or None.
    #[must_use]
    pub fn parse(s: &str) -> Option<Self> {
        match s {
            "exact" => Some(ImageSize::Exact),
            "xploder" => Some(ImageSize::Xploder),
            _ => None,
        }
    }
    #[must_use]
    pub fn name(self) -> &'static str {
        match self {
            ImageSize::Exact => "exact",
            ImageSize::Xploder => "xploder",
        }
    }
}

/// Where the new section landed.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub struct Info {
    pub va: i64,
    pub vs: i64,
    pub raw: i64,
    pub rs: i64,
}

struct Section {
    words: [u32; 5], // flags, va, vs, raw, raw size
    name_ptr: u32,
    name: Vec<u8>,
    refcnt: u32,
    digest: [u8; 20],
}

fn short() -> Fail {
    Fail::raised("struct.error", "unpack_from requires a buffer of at least 4 bytes")
}

fn u32_at(d: &[u8], o: i64) -> Res<u32> {
    let o = usize::try_from(o).map_err(|_| short())?;
    let b = d.get(o..o + 4).ok_or_else(short)?;
    Ok(u32::from_le_bytes([b[0], b[1], b[2], b[3]]))
}

fn put32(d: &mut [u8], o: usize, v: i64) {
    #[allow(clippy::cast_possible_truncation, clippy::cast_sign_loss)]
    let v = (v & 0xFFFF_FFFF) as u32;
    d[o..o + 4].copy_from_slice(&v.to_le_bytes());
}

fn pack(out: &mut Vec<u8>, v: i64) -> Res<()> {
    let v = u32::try_from(v).map_err(|_| Fail::raised("struct.error", "'I' format requires 0 <= number <= 4294967295"))?;
    out.extend_from_slice(&v.to_le_bytes());
    Ok(())
}

/// Python's `align(v, a)`: `(v + a - 1) & ~(a - 1)` on unbounded ints.
#[must_use]
pub fn align(v: i64, a: i64) -> i64 {
    (v + a - 1) & !(a - 1)
}

fn sections(d: &[u8]) -> Res<(i64, i64, Vec<Section>)> {
    let base = i64::from(u32_at(d, 0x104)?);
    let n = u32_at(d, 0x11C)?;
    let sh = i64::from(u32_at(d, 0x120)?) - base;
    let mut out = Vec::new();
    for i in 0..i64::from(n) {
        let o = sh + i * i64::try_from(SEC).unwrap_or(0x38);
        let w = |k: i64| u32_at(d, o + 4 * k);
        let name_ptr = w(5)?;
        let no = usize::try_from(i64::from(name_ptr) - base).map_err(|_| short())?;
        let end =
            d.get(no..).and_then(|r| r.iter().position(|&b| b == 0)).ok_or_else(|| Fail::raised("ValueError", "subsequence not found"))?;
        let od = usize::try_from(o).map_err(|_| short())?;
        let digest: [u8; 20] = d.get(od + 0x24..od + 0x38).and_then(|s| s.try_into().ok()).ok_or_else(short)?;
        out.push(Section { words: [w(0)?, w(1)?, w(2)?, w(3)?, w(4)?], name_ptr, name: d[no..no + end].to_vec(), refcnt: w(6)?, digest });
    }
    Ok((base, sh, out))
}

/// `add_section(data, name, size, flags, image_size)`: the new image and where the section is.
///
/// # Errors
/// The image is malformed, or the grown header would overrun the first section's raw data.
#[allow(clippy::similar_names)]
pub fn add_section(d: &[u8], name: &str, size: i64, flags: u32, image_size: ImageSize) -> Res<(Vec<u8>, Info)> {
    let (base, sh, secs) = sections(d)?;
    if secs.is_empty() {
        return Err(Fail::raised("ValueError", "min() arg is an empty sequence"));
    }
    let hdr_size = i64::from(u32_at(d, 0x108)?);
    let first_raw = secs.iter().map(|s| i64::from(s.words[3])).min().unwrap_or(0);
    let n = i64::try_from(secs.len()).unwrap_or(0);
    let sec = i64::try_from(SEC).unwrap_or(0x38);
    let tbl_end = sh + n * sec;
    let names_end = secs.iter().map(|s| i64::from(s.name_ptr) - base + i64::try_from(s.name.len()).unwrap_or(0) + 1).max().unwrap_or(0);
    let blob_start = align(names_end, 4);
    let refs_start = tbl_end + sec;
    let refs_end = refs_start + (n + 2) * 2;
    let mut name_b = name.as_bytes().to_vec();
    name_b.push(0);
    let names_blob: Vec<u8> = secs.iter().flat_map(|s| s.name.iter().copied().chain([0])).collect();
    let len = |v: &[u8]| i64::try_from(v.len()).unwrap_or(i64::MAX);
    let new_blob_start = align(refs_end + len(&names_blob) + len(&name_b), 4);
    let shift = new_blob_start - blob_start;
    let slice = |a: i64, b: i64| {
        let a = usize::try_from(a.max(0)).unwrap_or(0).min(d.len());
        let b = usize::try_from(b.max(0)).unwrap_or(0).min(d.len());
        &d[a..b.max(a)]
    };
    let blob = slice(blob_start, hdr_size);
    let new_hdr_end = new_blob_start + len(blob);
    if new_hdr_end > first_raw {
        return Err(Fail::exit(format!("header would overrun first section raw data (0x{new_hdr_end:x} > 0x{first_raw:x})")));
    }
    let va = align(secs.iter().map(|s| i64::from(s.words[1]) + i64::from(s.words[2])).max().unwrap_or(0), 0x1000);
    let raw = align(secs.iter().map(|s| i64::from(s.words[3]) + i64::from(s.words[4])).max().unwrap_or(0), 0x1000);
    let size = if size.rem_euclid(0x1000) != 0 { align(size, 0x1000) } else { size };
    let mut out = slice(0, sh).to_vec();
    let mut cur = base + refs_end;
    for (i, s) in (0i64..).zip(&secs) {
        for w in s.words {
            pack(&mut out, i64::from(w))?;
        }
        for v in [cur, i64::from(s.refcnt), base + refs_start + 2 * i, base + refs_start + 2 * (i + 1)] {
            pack(&mut out, v)?;
        }
        out.extend_from_slice(&s.digest);
        cur += len(&s.name) + 1;
    }
    for v in [i64::from(flags), va, size, raw, size, cur, 0, base + refs_start + 2 * n, base + refs_start + 2 * (n + 1)] {
        pack(&mut out, v)?;
    }
    out.extend_from_slice(&[0; 20]);
    let zeros = |out: &mut Vec<u8>, k: i64| out.resize(out.len() + usize::try_from(k.max(0)).unwrap_or(0), 0);
    zeros(&mut out, refs_end - refs_start);
    out.extend_from_slice(&names_blob);
    out.extend_from_slice(&name_b);
    let pad = new_blob_start - len(&out);
    zeros(&mut out, pad);
    out.extend_from_slice(blob);
    let pad = first_raw - len(&out);
    zeros(&mut out, pad);
    put32(&mut out, 0x11C, n + 1);
    let end = align(new_hdr_end, 0x1000);
    put32(&mut out, 0x108, if end >= first_raw { first_raw } else { end });
    for off in HDR_PTRS {
        let v = i64::from(u32_at(&out, i64::try_from(off).unwrap_or(0))?);
        if v != 0 && base + blob_start <= v && v < base + hdr_size {
            put32(&mut out, off, v + shift);
        }
    }
    let old = i64::from(u32_at(d, 0x10C)?);
    put32(&mut out, 0x10C, if image_size == ImageSize::Xploder { old + size } else { old.max(va + size - base) });
    let body = slice(first_raw, len(d));
    let rel = usize::try_from((raw - first_raw).max(0)).unwrap_or(0).min(body.len());
    out.extend_from_slice(&body[..rel]);
    zeros(&mut out, size);
    out.extend_from_slice(&body[rel..]);
    Ok((out, Info { va, vs: size, raw, rs: size }))
}

/// `xbe_add_section.py in.xbe out.xbe [--name .cave] [--size 0x2000] [--flags 7] [--image-size exact|xploder]`.
/// Returns (exit code, stdout).
#[must_use]
pub fn cli(args: &[String]) -> (i32, String) {
    let usage = "usage: h720-build --add-section IN OUT [--name .cave] [--size 0x2000] [--flags 7] [--image-size exact|xploder]";
    let (mut pos, mut name, mut size, mut flags, mut image) = (Vec::new(), ".cave".to_owned(), 0x2000i64, 7u32, ImageSize::Exact);
    let mut it = args.iter();
    while let Some(a) = it.next() {
        let mut val = || it.next().cloned().ok_or_else(|| format!("{a} needs a value"));
        let r: Result<(), String> = match a.as_str() {
            "--name" => val().map(|v| name = v),
            "--size" => val().and_then(|v| crate::cli::py_int0(&v).map(|n| size = n).ok_or_else(|| format!("bad --size {v}"))),
            "--flags" => val().and_then(|v| {
                crate::cli::py_int0(&v).and_then(|n| u32::try_from(n).ok()).map(|n| flags = n).ok_or_else(|| format!("bad --flags {v}"))
            }),
            "--image-size" => val().and_then(|v| ImageSize::parse(&v).map(|i| image = i).ok_or_else(|| format!("bad --image-size {v}"))),
            _ => {
                pos.push(a.clone());
                Ok(())
            }
        };
        if let Err(e) = r {
            eprintln!("{usage}\n{e}");
            return (2, String::new());
        }
    }
    let [inp, outp] = pos.as_slice() else {
        eprintln!("{usage}");
        return (2, String::new());
    };
    let data = match std::fs::read(inp) {
        Ok(d) => d,
        Err(e) => {
            eprintln!("{}", Fail::os(&e, inp).msg);
            return (1, String::new());
        }
    };
    match add_section(&data, &name, size, flags, image) {
        Ok((x, i)) => {
            if let Err(e) = std::fs::write(outp, x) {
                eprintln!("{}", Fail::os(&e, outp).msg);
                return (1, String::new());
            }
            let s = format!(
                "Section Name:    {name}\nVirtual Address: 0x{:08x}\nVirtual Size:    0x{:08x}\nFile Offset:     0x{:08x}\nFile Size:       0x{:08x}\n",
                i.va, i.vs, i.raw, i.rs
            );
            (0, s)
        }
        Err(f) => {
            eprintln!("{}", f.msg);
            (f.code, String::new())
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    /// A minimal XBE: base 0x10000, two sections, a header blob (a library-version pointer into it) after the names.
    fn tiny() -> Vec<u8> {
        let mut d = vec![0u8; 0x3000];
        let p = |d: &mut Vec<u8>, o: usize, v: u32| d[o..o + 4].copy_from_slice(&v.to_le_bytes());
        p(&mut d, 0x104, 0x10000); // base
        p(&mut d, 0x108, 0x400); // header size
        p(&mut d, 0x10C, 0x5000); // image size
        p(&mut d, 0x11C, 2); // sections
        p(&mut d, 0x120, 0x10200); // section table
        for (i, (va, raw, name)) in [(0x11000u32, 0x1000u32, 0x10300u32), (0x12000, 0x2000, 0x10306)].into_iter().enumerate() {
            let o = 0x200 + i * SEC;
            for (k, v) in [7, va, 0x800, raw, 0x1000, name, 1, 0, 0].into_iter().enumerate() {
                p(&mut d, o + 4 * k, v);
            }
        }
        d[0x300..0x306].copy_from_slice(b".text\0");
        d[0x306..0x30c].copy_from_slice(b".data\0");
        p(&mut d, 0x164, 0x10310); // lib versions, in the blob
        d[0x310..0x314].copy_from_slice(b"LIBV");
        d[0x1000] = 0xAA;
        d[0x2000] = 0xBB;
        d
    }

    #[test]
    fn layout_and_pointers() {
        let (x, i) = add_section(&tiny(), ".cave", 0x1800, 7, ImageSize::Exact).unwrap();
        assert_eq!(i, Info { va: 0x13000, vs: 0x2000, raw: 0x3000, rs: 0x2000 });
        assert_eq!(u32_at(&x, 0x11C).unwrap(), 3);
        // the shifted blob and its fixed pointer: names now end later
        let ptr = u32_at(&x, 0x164).unwrap() as usize - 0x10000;
        assert_eq!(&x[ptr..ptr + 4], b"LIBV");
        assert_eq!(u32_at(&x, 0x10C).unwrap(), 0x5000);
        assert_eq!(x.len(), 0x3000 + 0x2000);
        assert_eq!((x[0x1000], x[0x2000]), (0xAA, 0xBB));
        let (x, _) = add_section(&tiny(), ".cave", 0x1800, 7, ImageSize::Xploder).unwrap();
        assert_eq!(u32_at(&x, 0x10C).unwrap(), 0x7000);
        let (x, _) = add_section(&tiny(), ".cave", 0x10000, 7, ImageSize::Exact).unwrap();
        assert_eq!(u32_at(&x, 0x10C).unwrap(), 0x13000 + 0x10000 - 0x10000);
    }

    #[test]
    fn header_overrun_is_refused() {
        let mut d = tiny();
        d[0x108..0x10C].copy_from_slice(&0x1050u32.to_le_bytes()); // a header blob past what the grown table leaves
        let e = add_section(&d, ".cave", 0x1000, 7, ImageSize::Exact).unwrap_err();
        assert!(e.msg.starts_with("header would overrun first section raw data (0x"), "{}", e.msg);
        assert_eq!(e.code, 1);
    }
}
