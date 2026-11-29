//! An NV2A vertex-program assembler that accepts a subset of what nv2a-vsh 0.1.12 accepts and encodes it exactly as
//! nv2a-vsh does (`nv2a_vsh.assemble(src)`, the last instruction marked final); what nv2a-vsh rejects, this rejects
//! too (`vsh_cases.json`: nv2a-vsh's own verdicts on fault edits of the seam programs, checked by a unit test).
//!
//! The language, as nv2a-vsh's lexer has it: one instruction per line, or a MAC op `+` an ILU op; mnemonics all upper
//! or all lower case, MAC MOV ADD ARL MAD MUL MAX MIN SGE SLT DP3 DP4 DPH DST and ILU RCP RCC RSQ EXPP LOGP LIT;
//! registers R0..R12 (R12 reads oPos, is never written), v0..v15, c0..c191 as `cN`, `c[N]`, `c[A0+N]` or `c[N+A0]`
//! (r / v / c in either case, `A0` upper case inside the brackets, no spaces inside, no leading zeros), A0 (ARL only),
//! the outputs and input aliases spelled exactly (`oPos`, `oD0`, `oTex0`, `iPos` ...); `.` swizzles and write masks
//! in xyzw or rgba (either case), whitespace allowed before the `.` but not after it; `;` and `//` comments, and
//! `/* ... */` comments that close on the line and end it. Outside the subset (rejected here although nv2a-vsh takes
//! it): two instructions on one line without `+`, a block comment over several lines, the macro, uniform and DEF
//! forms.

/// Source register files.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
enum File {
    Temp,
    Input,
    Const,
}

#[derive(Debug, Clone, Copy, PartialEq, Eq)]
struct Src {
    file: File,
    index: u32,
    /// 4 components, each 0..3 (x y z w)
    swz: [u32; 4],
    rel: bool,
    neg: bool,
}

#[derive(Debug, Clone, Copy, PartialEq, Eq)]
enum DstFile {
    Temp,
    Output,
    Const,
    Address,
}

#[derive(Debug, Clone, Copy, PartialEq, Eq)]
struct Dst {
    file: DstFile,
    index: u32,
    /// write mask bits: x 1, y 2, z 4, w 8
    mask: u32,
}

#[derive(Debug, Clone, Copy, PartialEq, Eq)]
enum Unit {
    Mac(u32),
    Ilu(u32),
}

/// (mnemonic, unit and opcode, source count); the four-letter ones first, so the longest mnemonic wins.
const OPS: [(&str, Unit, usize); 19] = [
    ("EXPP", Unit::Ilu(5), 1),
    ("LOGP", Unit::Ilu(6), 1),
    ("MOV", Unit::Mac(1), 1),
    ("MUL", Unit::Mac(2), 2),
    ("ADD", Unit::Mac(3), 2),
    ("MAD", Unit::Mac(4), 3),
    ("DP3", Unit::Mac(5), 2),
    ("DPH", Unit::Mac(6), 2),
    ("DP4", Unit::Mac(7), 2),
    ("DST", Unit::Mac(8), 2),
    ("MIN", Unit::Mac(9), 2),
    ("MAX", Unit::Mac(10), 2),
    ("SLT", Unit::Mac(11), 2),
    ("SGE", Unit::Mac(12), 2),
    ("ARL", Unit::Mac(13), 1),
    ("RCP", Unit::Ilu(2), 1),
    ("RCC", Unit::Ilu(3), 1),
    ("RSQ", Unit::Ilu(4), 1),
    ("LIT", Unit::Ilu(7), 1),
];

/// The highest constant register (c0..c191).
const C_MAX: u32 = 191;

/// Output registers, spelled exactly as nv2a-vsh's lexer has them.
const OUTPUTS: [(&str, u32); 19] = [
    ("oPos", 0),
    ("oD0", 3),
    ("oDiffuse", 3),
    ("oD1", 4),
    ("oSpecular", 4),
    ("oFog", 5),
    ("oPts", 6),
    ("oB0", 7),
    ("oBackDiffuse", 7),
    ("oB1", 8),
    ("oBackSpecular", 8),
    ("oT0", 9),
    ("oTex0", 9),
    ("oT1", 10),
    ("oTex1", 10),
    ("oT2", 11),
    ("oTex2", 11),
    ("oT3", 12),
    ("oTex3", 12),
];

/// Input aliases, spelled exactly.
const INPUT_ALIASES: [(&str, u32); 13] = [
    ("iPos", 0),
    ("iWeight", 1),
    ("iNormal", 2),
    ("iDiffuse", 3),
    ("iSpecular", 4),
    ("iFog", 5),
    ("iPts", 6),
    ("iBackDiffuse", 7),
    ("iBackSpecular", 8),
    ("iTex0", 9),
    ("iTex1", 10),
    ("iTex2", 11),
    ("iTex3", 12),
];

/// The write masks nv2a-vsh accepts (components in order), as write-mask bits.
fn write_mask(s: &str) -> Result<u32, String> {
    let t: String = s
        .chars()
        .map(|c| match c.to_ascii_lowercase() {
            'r' => 'x',
            'g' => 'y',
            'b' => 'z',
            'a' => 'w',
            c => c,
        })
        .collect();
    let order = ["x", "y", "xy", "z", "xz", "yz", "xyz", "w", "xw", "yw", "xyw", "zw", "xzw", "yzw", "xyzw"];
    order.iter().position(|o| *o == t).map(|i| u32::try_from(i + 1).unwrap_or(0)).ok_or_else(|| format!("bad write mask .{s}"))
}

/// `.xyzw`-style swizzle: missing trailing components repeat the last one.
fn swizzle(s: &str) -> Result<[u32; 4], String> {
    let mut v = Vec::new();
    for c in s.chars() {
        v.push(match c.to_ascii_lowercase() {
            'x' | 'r' => 0,
            'y' | 'g' => 1,
            'z' | 'b' => 2,
            'w' | 'a' => 3,
            _ => return Err(format!("bad swizzle .{s}")),
        });
    }
    if v.is_empty() || v.len() > 4 {
        return Err(format!("bad swizzle .{s}"));
    }
    while v.len() < 4 {
        v.push(*v.last().unwrap_or(&0));
    }
    Ok([v[0], v[1], v[2], v[3]])
}

/// A register number as nv2a-vsh's INTEGER: `0` or no leading zero.
fn number(s: &str) -> Option<u32> {
    let ok = !s.is_empty() && s.bytes().all(|b| b.is_ascii_digit()) && (s == "0" || !s.starts_with('0'));
    if ok { s.parse().ok() } else { None }
}

/// A position in one line of source.
struct Cur<'a> {
    s: &'a str,
    i: usize,
}

impl<'a> Cur<'a> {
    fn rest(&self) -> &'a str {
        &self.s[self.i..]
    }
    fn ws(&mut self) {
        let n = self.rest().len() - self.rest().trim_start_matches([' ', '\t', '\r']).len();
        self.i += n;
    }
    fn eat(&mut self, p: &str) -> bool {
        let hit = self.rest().starts_with(p);
        if hit {
            self.i += p.len();
        }
        hit
    }
    /// The run of `[A-Za-z0-9_]` here.
    fn word(&mut self) -> &'a str {
        let r = self.rest();
        let n = r.bytes().take_while(|b| b.is_ascii_alphanumeric() || *b == b'_').count();
        self.i += n;
        &r[..n]
    }
    /// The run of digits here, as a register number.
    fn int(&mut self) -> Option<u32> {
        let r = self.rest();
        let n = r.bytes().take_while(u8::is_ascii_digit).count();
        self.i += n;
        number(&r[..n])
    }
    /// `.suffix` after optional whitespace (none after the dot), or None.
    fn suffix(&mut self) -> Result<Option<&'a str>, String> {
        let at = self.i;
        self.ws();
        if !self.eat(".") {
            self.i = at;
            return Ok(None);
        }
        let r = self.rest();
        let n = r.bytes().take_while(u8::is_ascii_alphabetic).count();
        if n == 0 {
            return Err("a `.` with no swizzle or mask after it".into());
        }
        self.i += n;
        Ok(Some(&r[..n]))
    }
}

/// The index of `A0 + N]` or `N + A0]` (after `c[`), whitespace allowed between the parts.
fn relative(c: &mut Cur) -> Option<u32> {
    c.ws();
    let n = if c.eat("A0") {
        c.ws();
        c.eat("+").then_some(())?;
        c.ws();
        c.int()?
    } else {
        let n = c.int()?;
        c.ws();
        c.eat("+").then_some(())?;
        c.ws();
        c.eat("A0").then_some(())?;
        n
    };
    c.ws();
    c.eat("]").then_some(n)
}

/// A register: (kind, index, relative). Kinds: 't' temp, 'v' input, 'c' constant, 'o' output, 'a' A0.
fn register(c: &mut Cur) -> Result<(char, u32, bool), String> {
    let range = |n: u32| if n <= C_MAX { Ok(n) } else { Err(format!("no constant register c{n} (c0..c{C_MAX})")) };
    if c.eat("c[") || c.eat("C[") {
        // relative: `A0 + N` or `N + A0`, whitespace allowed between the parts
        let at = c.i;
        if let Some(n) = relative(c) {
            return Ok(('c', range(n)?, true));
        }
        // absolute: `N`, no whitespace
        c.i = at;
        let n = c.int().ok_or("bad constant index")?;
        if !c.eat("]") {
            return Err("bad constant register".into());
        }
        return Ok(('c', range(n)?, false));
    }
    let w = c.word();
    let (head, tail) = w.split_at(w.len().min(1));
    match (head, number(tail)) {
        ("r" | "R", Some(n)) if n <= 12 => return Ok(('t', n, false)),
        ("v" | "V", Some(n)) if n <= 15 => return Ok(('v', n, false)),
        ("c" | "C", Some(n)) => return Ok(('c', range(n)?, false)),
        _ => {}
    }
    if let Some(&(_, n)) = INPUT_ALIASES.iter().find(|(a, _)| *a == w) {
        return Ok(('v', n, false));
    }
    if let Some(&(_, n)) = OUTPUTS.iter().find(|(o, _)| *o == w) {
        return Ok(('o', n, false));
    }
    if w == "A0" || w == "a0" {
        return Ok(('a', 0, false));
    }
    Err(format!("unknown register {w:?}"))
}

fn parse_src(c: &mut Cur) -> Result<Src, String> {
    c.ws();
    let neg = c.eat("-");
    c.ws();
    let (kind, index, rel) = register(c)?;
    let file = match kind {
        't' => File::Temp,
        'v' => File::Input,
        'c' => File::Const,
        _ => return Err("not a source register".into()),
    };
    let swz = c.suffix()?.map_or(Ok([0, 1, 2, 3]), swizzle)?;
    Ok(Src { file, index, swz, rel, neg })
}

fn parse_dst(c: &mut Cur) -> Result<Dst, String> {
    c.ws();
    let (kind, index, rel) = register(c)?;
    let mask = c.suffix()?.map_or(Ok(15), write_mask)?;
    let file = match kind {
        't' if index <= 11 => DstFile::Temp,
        'o' => DstFile::Output,
        'c' if rel => return Err("Unsupported write to relative constant register.".into()),
        'c' => DstFile::Const,
        'a' => DstFile::Address,
        _ => return Err("not a destination register".into()),
    };
    Ok(Dst { file, index, mask })
}

#[derive(Debug, Clone)]
struct Op {
    unit: Unit,
    is_add: bool,
    dst: Dst,
    src: [Option<Src>; 3],
}

fn parse_op(c: &mut Cur) -> Result<Op, String> {
    c.ws();
    let &(mn, unit, n) = OPS
        .iter()
        .find(|(m, ..)| c.rest().starts_with(m) || c.rest().starts_with(m.to_ascii_lowercase().as_str()))
        .ok_or_else(|| format!("unknown opcode at {:?}", c.rest()))?;
    c.i += mn.len();
    let dst = parse_dst(c)?;
    if (dst.file == DstFile::Address) != (mn == "ARL") {
        return Err("ARL writes A0 and only A0".into());
    }
    let mut src = [None, None, None];
    for s in src.iter_mut().take(n) {
        c.ws();
        if !c.eat(",") {
            return Err(format!("{mn}: wants {} operands", n + 1));
        }
        *s = Some(parse_src(c)?);
    }
    Ok(Op { unit, is_add: mn == "ADD", dst, src })
}

/// The code of a line: up to a `;` or `//` comment, or up to `/* ... */` comments that close on the line and end it.
fn code_of(line: &str) -> Result<&str, String> {
    let cut = [";", "//", "/*"].iter().filter_map(|p| line.find(p).map(|i| (i, *p))).min();
    let Some((i, p)) = cut else { return Ok(line) };
    if p == "/*" {
        let mut r = &line[i..];
        loop {
            r = r.trim_start();
            if r.is_empty() {
                break;
            }
            let body = r.strip_prefix("/*").ok_or("code after a block comment")?;
            let end = body.find("*/").ok_or("a block comment that does not close on its line")?;
            r = &body[end + 2..];
        }
    }
    Ok(&line[..i])
}

/// One line's ops: one, or a MAC op `+` an ILU op.
fn parse_line(code: &str) -> Result<Vec<Op>, String> {
    let mut c = Cur { s: code, i: 0 };
    let mut ops = vec![parse_op(&mut c)?];
    c.ws();
    if c.eat("+") {
        ops.push(parse_op(&mut c)?);
        c.ws();
    }
    if !c.rest().is_empty() {
        return Err(format!("unexpected {:?}", c.rest()));
    }
    Ok(ops)
}

/// The bit fields of one instruction (words 1..3; word 0 is always 0).
#[derive(Debug, Clone, Copy)]
struct Words {
    b: u32,
    c: u32,
    d: u32,
}

fn put(w: &mut u32, lo: u32, bits: u32, v: u32) {
    let m = ((1u32 << bits) - 1) << lo;
    *w = (*w & !m) | ((v << lo) & m);
}

impl Words {
    /// nv2a-vsh's VshInstruction defaults: NOP, identity swizzles, every mux on v, temp out 7, address 0xFF, output O.
    fn new() -> Self {
        let mut w = Words { b: 0, c: 0, d: 0 };
        for k in 0..3 {
            w.swizzle(k, [0, 1, 2, 3]);
            w.mux(k, 2);
        }
        put(&mut w.d, 20, 4, 7);
        put(&mut w.d, 3, 8, 0xFF);
        put(&mut w.d, 11, 1, 1);
        w
    }
    fn swizzle(&mut self, k: usize, s: [u32; 4]) {
        let (word, x) = match k {
            0 => (&mut self.b, 6),
            1 => (&mut self.c, 23),
            _ => (&mut self.c, 8),
        };
        for (i, v) in s.iter().enumerate() {
            put(word, x - 2 * u32::try_from(i).unwrap_or(0), 2, *v);
        }
    }
    fn mux(&mut self, k: usize, v: u32) {
        match k {
            0 => put(&mut self.c, 26, 2, v),
            1 => put(&mut self.c, 11, 2, v),
            _ => put(&mut self.d, 28, 2, v),
        }
    }
    fn temp(&mut self, k: usize, v: u32) {
        match k {
            0 => put(&mut self.c, 28, 4, v),
            1 => put(&mut self.c, 13, 4, v),
            _ => {
                put(&mut self.d, 30, 2, v & 3);
                put(&mut self.c, 0, 2, (v >> 2) & 3);
            }
        }
    }
    fn negate(&mut self, k: usize) {
        match k {
            0 => put(&mut self.b, 8, 1, 1),
            1 => put(&mut self.c, 25, 1, 1),
            _ => put(&mut self.c, 10, 1, 1),
        }
    }
}

/// nv2a's output mask bits (x 8, y 4, z 2, w 1) of a write mask.
fn vsh_mask(m: u32) -> u32 {
    ((m & 1) << 3) | ((m & 2) << 1) | ((m & 4) >> 1) | ((m & 8) >> 3)
}

fn destination(w: &mut Words, d: &Dst, ilu: bool, paired: bool) {
    match d.file {
        DstFile::Temp => {
            // a paired ILU op can only write R1 (nv2a-vsh warns and emits R1)
            put(&mut w.d, 20, 4, if paired && ilu { 1 } else { d.index });
            if ilu {
                put(&mut w.d, 16, 4, vsh_mask(d.mask));
            } else {
                put(&mut w.d, 24, 4, vsh_mask(d.mask));
            }
        }
        DstFile::Output | DstFile::Const => {
            put(&mut w.d, 12, 4, vsh_mask(d.mask));
            put(&mut w.d, 2, 1, u32::from(ilu));
            if d.file == DstFile::Const {
                put(&mut w.d, 11, 1, 0);
            }
            put(&mut w.d, 3, 8, d.index);
        }
        DstFile::Address => {}
    }
}

fn sources(w: &mut Words, src: &[Option<Src>; 3]) -> Result<(), String> {
    let mut creg: Option<u32> = None;
    for (k, s) in src.iter().enumerate() {
        let Some(s) = s else { continue };
        if s.rel {
            put(&mut w.d, 1, 1, 1);
        }
        match s.file {
            File::Temp => {
                w.mux(k, 1);
                w.temp(k, s.index);
            }
            File::Const => {
                w.mux(k, 3);
                put(&mut w.b, 13, 8, s.index);
                if creg.is_some_and(|c| c != s.index) {
                    return Err(format!("Operation reads from more than one C register (c[{}] and c[{}])", creg.unwrap_or(0), s.index));
                }
                creg = Some(s.index);
            }
            File::Input => {
                w.mux(k, 2);
                put(&mut w.b, 9, 4, s.index);
            }
        }
        if s.neg {
            w.negate(k);
        }
        w.swizzle(k, s.swz);
    }
    Ok(())
}

/// One source line (one op, or a MAC op `+` an ILU op) -> its 4 words.
fn encode_line(line: &str) -> Result<[u32; 4], String> {
    let ops = parse_line(line)?;
    let mut w = Words::new();
    match ops.as_slice() {
        [op] => {
            let mut src = op.src;
            match op.unit {
                Unit::Mac(m) => {
                    put(&mut w.b, 21, 4, m);
                    destination(&mut w, &op.dst, false, false);
                }
                Unit::Ilu(i) => {
                    put(&mut w.b, 25, 3, i);
                    destination(&mut w, &op.dst, true, false);
                    // ILU ops read input C only
                    src = [None, None, src[0]];
                }
            }
            if op.is_add {
                // ADD reads A and C
                src = [src[0], None, src[1]];
            }
            sources(&mut w, &src)?;
        }
        [a, b] => {
            let (mac, ilu) = match (a.unit, b.unit) {
                (Unit::Mac(_), Unit::Ilu(_)) => (a, b),
                (Unit::Ilu(_), Unit::Mac(_)) => (b, a),
                _ => return Err(format!("Invalid pairing (two ops on one unit): {line}")),
            };
            let (Unit::Mac(m), Unit::Ilu(i)) = (mac.unit, ilu.unit) else { unreachable!() };
            put(&mut w.b, 21, 4, m);
            put(&mut w.b, 25, 3, i);
            let mut src = mac.src;
            if mac.is_add {
                src = [src[0], None, src[1]];
            }
            if src[2].is_some_and(|c| Some(c) != ilu.src[0]) {
                return Err("Invalid instruction pairing (MAC operation uses input C which does not match ILU input)".into());
            }
            src[2] = ilu.src[0];
            destination(&mut w, &ilu.dst, true, true);
            destination(&mut w, &mac.dst, false, true);
            sources(&mut w, &src)?;
        }
        _ => return Err(format!("more than two ops on one line: {line}")),
    }
    Ok([0, w.b, w.c, w.d])
}

/// `nv2a_vsh.assemble(src)`: one 4-word instruction per line that holds code, the last one marked final.
///
/// # Errors
/// A line outside the language (see the module docs).
pub fn assemble(src: &str) -> Result<Vec<[u32; 4]>, String> {
    let mut out = Vec::new();
    for (n, line) in src.lines().enumerate() {
        let at = |e: String| format!("line {}: {e}", n + 1);
        let code = code_of(line).map_err(at)?;
        if code.trim().is_empty() {
            continue;
        }
        out.push(encode_line(code).map_err(at)?);
    }
    if let Some(last) = out.last_mut() {
        last[3] |= 1;
    }
    Ok(out)
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn halo_epilogue_mad_round_trips() {
        // Halo's shader 0 word 6 (tools/seam_progs.toml HALO_EPI[1]): MAD oPos.xyz, R12, R1.x, c[59], final
        let w = assemble("MAD oPos.xyz, R12, R1.x, c[59]\n").unwrap();
        assert_eq!(w, vec![[0, 0x0087_601B, 0xC400_286C, 0x3070_E801]]);
    }

    #[test]
    fn pairing_moves_the_ilu_input_to_c_and_writes_r1() {
        let w = assemble("MUL oPos.xyz, R12, c[58] + RCC R1.x, R12.w\nMOV oPos, R0\n").unwrap();
        // the ILU write field nv2a-vsh emits (0x1018E800; Halo's own word is 0x1078E800)
        assert_eq!(w[0], [0, 0x0647_401B, 0xC436_1BFF, 0x1018_E800]);
        assert_eq!(w[1][3] & 1, 1, "the last instruction is final");
        assert_eq!(w[0][3] & 1, 0);
    }

    #[test]
    fn errors() {
        assert!(assemble("MUL R0, c[1], c[2]\n").unwrap_err().contains("more than one C register"));
        assert!(assemble("FOO R0, R1\n").unwrap_err().contains("unknown opcode"));
        assert!(assemble("MOV R0.yx, R1\n").unwrap_err().contains("write mask"));
        assert!(assemble("MOV R0, R1, R2\n").unwrap_err().contains("unexpected"));
        assert!(assemble("MUL R0, R1\n").unwrap_err().contains("operands"));
        assert!(assemble("MUL R0, v0, c[192]\n").unwrap_err().contains("c0..c191"));
        assert!(assemble("EXP R0, v0\n").unwrap_err().contains("unknown opcode"));
        assert!(assemble("MUL R0, R1, R2 + MAD R3, R1, R2, R3\n").unwrap_err().contains("pairing"));
        assert!(assemble("MOV c[A0+3], R1\n").unwrap_err().contains("relative"));
    }

    /// The fault-set sources nv2a-vsh accepts that are outside this assembler's subset.
    const OUTSIDE: [&str; 3] = ["MUL oPos.xyz, R12, c[58]\n+ RCC R1.x, R12.w\n", "MOV R0, R1 /* a\nb */\n", "MOV R0, R1 MOV R2, R3\n"];

    /// vsh_cases.json: fault edits of the seam programs with nv2a-vsh 0.1.12's own verdict (accept and the words, or
    /// reject), generated by running nv2a-vsh on each. The Rust assembler must agree on every one.
    #[test]
    fn agrees_with_nv2a_vsh_on_the_fault_set() {
        let v: serde_json::Value = serde_json::from_str(include_str!("vsh_cases.json")).unwrap();
        let cases = v["cases"].as_array().unwrap();
        let mut bad = Vec::new();
        for c in cases {
            let src = c["src"].as_str().unwrap();
            let got = assemble(src);
            let want: Option<Vec<[u32; 4]>> = c["ok"].as_bool().unwrap().then(|| {
                c["words"]
                    .as_array()
                    .unwrap()
                    .iter()
                    .map(|w| {
                        let w: Vec<u32> = w.as_array().unwrap().iter().map(|x| u32::try_from(x.as_u64().unwrap()).unwrap()).collect();
                        [w[0], w[1], w[2], w[3]]
                    })
                    .collect()
            });
            match (&got, &want) {
                (Ok(g), Some(w)) if g == w => {}
                (Err(_), None) => {}
                // outside the subset (module docs): rejected here, accepted by nv2a-vsh; never the other way round
                (Err(_), Some(_)) if OUTSIDE.contains(&src) => {}
                _ => bad.push(format!("{}: {src:?}: rust {got:?}, nv2a-vsh {want:?}", c["why"].as_str().unwrap_or(""))),
            }
        }
        assert!(cases.len() > 600, "the fault set is there");
        let rejected_by_nv2a = cases.iter().filter(|c| c["ok"] == false).count();
        assert!(rejected_by_nv2a > 300, "{rejected_by_nv2a} rejects");
        assert!(bad.is_empty(), "{} disagreements:\n{}", bad.len(), bad.join("\n"));
    }

    #[test]
    fn add_reads_a_and_c_and_relative_constants_set_a0x() {
        let add = assemble("ADD R6.x, v6.w, -v6.x\n").unwrap()[0];
        // B mux stays v (2) with the identity swizzle; C is v6.x negated
        assert_eq!((add[2] >> 11) & 3, 2);
        assert_eq!((add[2] >> 10) & 1, 1);
        let rel = assemble("MUL R3, v6.x, c[A0+39]\n").unwrap()[0];
        assert_eq!((rel[3] >> 1) & 1, 1);
        assert_eq!((rel[1] >> 13) & 0xFF, 39);
    }
}
