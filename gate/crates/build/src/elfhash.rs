//! Per-function byte hashes of the analysis objects (#121, slice S5b of #56, D-arch-18): the input of the `dupbin` half
//! of the `dup` check. The analysis objects are compiled with `-ffunction-sections` and inlining and folding off, so
//! every function is one `.text.<name>` section; this reads the ELF32 relocatable objects directly (no objdump) and
//! hashes each such section with its relocations normalised: the bytes a relocation covers are zeroed and only the
//! relocation's offset and type stay, so a call to `foo` and a call to `bar` compare equal. A relocation against a
//! mergeable constant section (a string literal in `.rodata.str1.1`, a float in `.rodata.cst4`) keeps the constant
//! itself (the link merges equal constants, so the object offset says nothing), because `puts("a")` and `puts("b")`
//! are not the same code. Output line: `<hash16> <bytes> <name>`.

use std::fmt::Write as _;

use sha2::{Digest, Sha256};

use crate::cmod::section_symbol;
use crate::proc::{Fail, Res};

const SHT_SYMTAB: u32 = 2;
const SHT_RELA: u32 = 4;
const SHT_REL: u32 = 9;
const EM_386: u32 = 3;
const SHF_EXECINSTR: u32 = 4;
const SHF_MERGE: u32 = 0x10;
const SHF_STRINGS: u32 = 0x20;
const STT_SECTION: u8 = 3;

fn u16_at(b: &[u8], o: usize) -> Option<u32> {
    Some(u32::from(u16::from_le_bytes(b.get(o..o + 2)?.try_into().ok()?)))
}
fn u32_at(b: &[u8], o: usize) -> Option<u32> {
    Some(u32::from_le_bytes(b.get(o..o + 4)?.try_into().ok()?))
}
fn us(v: u32) -> usize {
    v as usize
}

/// One section header (the fields this reads).
struct Sec {
    name: u32,
    kind: u32,
    flags: u32,
    off: usize,
    size: usize,
    link: usize,
    info: usize,
    entsize: usize,
}

fn sections(b: &[u8]) -> Option<Vec<Sec>> {
    if b.get(..6)? != [0x7f, b'E', b'L', b'F', 1, 1] {
        return None; // not ELF32 little-endian
    }
    let (shoff, shentsize, shnum) = (us(u32_at(b, 0x20)?), us(u16_at(b, 0x2E)?), us(u16_at(b, 0x30)?));
    (0..shnum)
        .map(|i| {
            let h = shoff + i * shentsize;
            Some(Sec {
                name: u32_at(b, h)?,
                kind: u32_at(b, h + 4)?,
                flags: u32_at(b, h + 8)?,
                off: us(u32_at(b, h + 16)?),
                size: us(u32_at(b, h + 20)?),
                link: us(u32_at(b, h + 24)?),
                info: us(u32_at(b, h + 28)?),
                entsize: us(u32_at(b, h + 36)?),
            })
        })
        .collect()
}

fn cstr(b: &[u8], at: usize) -> &[u8] {
    let s = b.get(at..).unwrap_or_default();
    &s[..s.iter().position(|c| *c == 0).unwrap_or(s.len())]
}

/// Bytes a relocation of ELF type `t` covers (i386).
fn width(t: u32) -> usize {
    match t {
        20 | 21 => 2, // R_386_16, R_386_PC16
        22 | 23 => 1, // R_386_8, R_386_PC8
        _ => 4,
    }
}

/// `(hash16, size, name)` of every `.text.<name>` function section of one object (`obj` is its bytes).
///
/// # Errors
/// The bytes are not a well-formed ELF32 object.
pub fn object_hashes(obj: &[u8]) -> Result<Vec<(String, usize, String)>, String> {
    let bad = || "not a well-formed ELF32 relocatable object".to_owned();
    let secs = sections(obj).ok_or_else(bad)?;
    let machine = u16_at(obj, 0x12).ok_or_else(bad)?;
    if machine != EM_386 {
        return Err(format!("unsupported e_machine {machine}: only i386 (EM_386, 3) objects can be hashed"));
    }
    if secs.iter().any(|s| s.kind == SHT_RELA) {
        return Err("SHT_RELA relocation section found: only SHT_REL (i386) objects can be hashed".to_owned());
    }
    let shstr = secs.get(us(u16_at(obj, 0x32).ok_or_else(bad)?)).ok_or_else(bad)?;
    let name_of = |s: &Sec| String::from_utf8_lossy(cstr(obj, shstr.off + us(s.name))).into_owned();
    let mut out = Vec::new();
    for (i, s) in secs.iter().enumerate() {
        let sname = name_of(s);
        if s.kind != 1 || s.flags & SHF_EXECINSTR == 0 || !sname.starts_with(".text.") {
            continue;
        }
        let Some(fname) = section_symbol(&sname) else { continue };
        let mut code = obj.get(s.off..s.off + s.size).ok_or_else(bad)?.to_vec();
        let mut extra = String::new();
        for r in secs.iter().filter(|r| r.kind == SHT_REL && r.info == i) {
            let sym = secs.get(r.link).filter(|y| y.kind == SHT_SYMTAB).ok_or_else(bad)?;
            for e in (0..r.size / 8).map(|k| r.off + k * 8) {
                let (at, info) = (us(u32_at(obj, e).ok_or_else(bad)?), u32_at(obj, e + 4).ok_or_else(bad)?);
                let w = width(info & 0xFF);
                let field = code.get_mut(at..at + w).ok_or_else(bad)?;
                let mut a = [0u8; 4];
                a[..w].copy_from_slice(field);
                field.fill(0);
                // a PC-relative field holds `offset - width`
                let pc = matches!(info & 0xFF, 2 | 21 | 23);
                let addend = us(u32::from_le_bytes(a).wrapping_add(if pc { u32::try_from(w).unwrap_or(0) } else { 0 }));
                // the symbol's section: a mergeable constant keeps its value
                let se = sym.off + us(info >> 8) * 16;
                let (st, shndx) = (obj.get(se + 12).ok_or_else(bad)? & 0xF, us(u16_at(obj, se + 14).ok_or_else(bad)?));
                let tsec = secs.get(shndx).filter(|t| st == STT_SECTION && t.flags & SHF_MERGE != 0);
                let _ = write!(extra, "{at}:{};", info & 0xFF);
                if let Some(t) = tsec {
                    let v = if t.flags & SHF_STRINGS != 0 {
                        cstr(obj, t.off + addend).to_vec()
                    } else {
                        obj.get(t.off + addend..t.off + addend + t.entsize.max(1)).unwrap_or_default().to_vec()
                    };
                    let _ = write!(extra, "{v:02x?};");
                }
            }
        }
        let mut h = Sha256::new();
        h.update(&code);
        h.update(extra.as_bytes());
        let d = h.finalize();
        out.push((
            d[..8].iter().fold(String::new(), |mut a, x| {
                let _ = write!(a, "{x:02x}");
                a
            }),
            code.len(),
            fname,
        ));
    }
    Ok(out)
}

/// The sorted `hash16 bytes name` lines of every `*.o` in `dir`.
///
/// # Errors
/// The directory or an object cannot be read or parsed.
pub fn dir_hashes(dir: &str) -> Res<Vec<String>> {
    let mut files: Vec<_> = std::fs::read_dir(dir)
        .map_err(|e| Fail::os(&e, dir))?
        .flatten()
        .map(|e| e.path())
        .filter(|p| p.extension().is_some_and(|x| x == "o"))
        .collect();
    files.sort();
    let mut lines = Vec::new();
    for f in files {
        let name = f.to_string_lossy().into_owned();
        let b = std::fs::read(&f).map_err(|e| Fail::os(&e, &name))?;
        for (h, n, sym) in object_hashes(&b).map_err(|e| Fail::exit(format!("{name}: {e}")))? {
            lines.push(format!("{h} {n} {sym}"));
        }
    }
    lines.sort();
    lines.dedup();
    Ok(lines)
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::cmod::Toolchain;

    /// Compiles `src` the way the analysis objects are (the build's own flags, one section per function, nothing
    /// inlined or folded) and returns the `(hash, bytes, name)` of its functions.
    pub fn compile(tag: &str, src: &str) -> Vec<(String, usize, String)> {
        object_hashes(&compile_obj(tag, src)).unwrap()
    }

    /// The bytes of the object `compile` hashes.
    fn compile_obj(tag: &str, src: &str) -> Vec<u8> {
        let dir = std::env::temp_dir().join(format!("elfhash-{tag}-{}", std::process::id()));
        let _ = std::fs::remove_dir_all(&dir);
        std::fs::create_dir_all(&dir).unwrap();
        let (c, o) = (dir.join("t.c"), dir.join("t.o"));
        std::fs::write(&c, src).unwrap();
        let tc = Toolchain::from_env();
        let mut cmd = std::process::Command::new(&tc.cc);
        cmd.args(tc.cflags(None))
            .args(["-ffunction-sections", "-fno-inline", "-fno-ipa-icf", "-fno-ipa-cp", "-c"])
            .arg(&c)
            .arg("-o")
            .arg(&o);
        let out = cmd.output().unwrap();
        assert!(out.status.success(), "{}", String::from_utf8_lossy(&out.stderr));
        let r = std::fs::read(&o).unwrap();
        let _ = std::fs::remove_dir_all(&dir);
        r
    }

    const CALLER: &str = "extern int foo(int);\nint a(int x) { return foo(x + 1) * 3; }\n";

    #[test]
    fn rejects_non_i386_machine() {
        let mut o = compile_obj("machine", CALLER);
        assert!(object_hashes(&o).is_ok(), "the unpatched i386 object hashes");
        o[0x12..0x14].copy_from_slice(&62u16.to_le_bytes()); // EM_X86_64
        let e = object_hashes(&o).unwrap_err();
        assert!(e.contains("e_machine 62") && e.contains("EM_386"), "{e}");
    }

    #[test]
    fn rejects_rela_section() {
        let mut o = compile_obj("rela", CALLER);
        let rel = sections(&o).unwrap().iter().position(|s| s.kind == SHT_REL).expect("the call has a .rel section");
        let shoff = us(u32_at(&o, 0x20).unwrap());
        let h = shoff + rel * usize::from(u16::from_le_bytes([o[0x2E], o[0x2F]])) + 4;
        o[h..h + 4].copy_from_slice(&SHT_RELA.to_le_bytes());
        let e = object_hashes(&o).unwrap_err();
        assert!(e.contains("SHT_RELA"), "{e}");
    }

    fn of<'a>(v: &'a [(String, usize, String)], name: &str) -> &'a str {
        &v.iter().find(|x| x.2 == name).unwrap_or_else(|| panic!("{name} missing from {v:?}")).0
    }

    #[test]
    fn rejects_non_elf() {
        assert!(object_hashes(b"hello").is_err());
    }

    #[test]
    fn calls_to_other_targets_compare_equal_and_other_code_does_not() {
        let v = compile(
            "calls",
            "extern int foo(int); extern int bar(int);\n\
             int a(int x) { int y = foo(x + 1); return y * 3 + x; }\n\
             int b(int x) { int y = bar(x + 1); return y * 3 + x; }\n\
             int c(int x) { int y = foo(x + 2); return y * 3 + x; }\n\
             int d(int x) { int y = foo(x + 1); return y * 5 + x; }\n",
        );
        assert_eq!(of(&v, "a"), of(&v, "b"), "same code, another callee");
        assert_ne!(of(&v, "a"), of(&v, "c"), "another constant");
        assert_ne!(of(&v, "a"), of(&v, "d"), "another multiplier");
        assert!(v.iter().all(|x| x.1 > 0), "{v:?}");
    }

    #[test]
    fn string_and_float_constants_stay_distinct() {
        let v = compile(
            "consts",
            "extern int use(const char *);\n\
             int p(void) { return use(\"one\"); }\n\
             int q(void) { return use(\"two\"); }\n\
             int r(void) { return use(\"one\"); }\n\
             float f1(float x) { return x * 2.5f + x; }\n\
             float f2(float x) { return x * 3.5f + x; }\n\
             float f3(float x) { return x * 2.5f + x; }\n",
        );
        assert_ne!(of(&v, "p"), of(&v, "q"), "other string");
        assert_eq!(of(&v, "p"), of(&v, "r"), "the same string is the same code");
        assert_ne!(of(&v, "f1"), of(&v, "f2"), "other float");
        assert_eq!(of(&v, "f1"), of(&v, "f3"));
    }
}
