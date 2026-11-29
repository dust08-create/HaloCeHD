//! An NV2A vertex-program assembler for the subset `tools/seam_progs.toml` uses, encoding exactly as nv2a-vsh 0.1.12
//! (`nv2a_vsh.assemble(src)`, the last instruction marked final) does: MAC ops (MOV ADD ARL MAD MUL MAX MIN SGE SLT DP3
//! DP4 DPH DST), ILU ops (RCP RCC RSQ EXP LOG LIT), and one MAC + ILU pair on a line (`MUL ... + RCC ...`). Registers:
//! R0..R12 (R12 reads oPos), v0..v15, c[n], c[A0+n], the o outputs and A0; swizzles and write masks in xyzw or rgba.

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

/// (mnemonic, unit and opcode, source count)
const OPS: [(&str, Unit, usize); 19] = [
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
    ("EXP", Unit::Ilu(5), 1),
    ("LOG", Unit::Ilu(6), 1),
    ("LIT", Unit::Ilu(7), 1),
];

const OUTPUTS: [(&str, u32); 19] = [
    ("opos", 0),
    ("od0", 3),
    ("odiffuse", 3),
    ("od1", 4),
    ("ospecular", 4),
    ("ofog", 5),
    ("opts", 6),
    ("ob0", 7),
    ("obackdiffuse", 7),
    ("ob1", 8),
    ("obackspecular", 8),
    ("otex0", 9),
    ("ot0", 9),
    ("otex1", 10),
    ("ot1", 10),
    ("otex2", 11),
    ("ot2", 11),
    ("otex3", 12),
    ("ot3", 12),
];

const INPUT_ALIASES: [(&str, u32); 13] = [
    ("ipos", 0),
    ("iweight", 1),
    ("inormal", 2),
    ("idiffuse", 3),
    ("ispecular", 4),
    ("ifog", 5),
    ("ipts", 6),
    ("ibackdiffuse", 7),
    ("ibackspecular", 8),
    ("itex0", 9),
    ("itex1", 10),
    ("itex2", 11),
    ("itex3", 12),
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

/// `c[40]`, `c40`, `c[A0+39]`, `c[39+A0]` -> (index, relative)
fn constant(s: &str) -> Option<(u32, bool)> {
    let body = s.strip_prefix('c').or_else(|| s.strip_prefix('C'))?;
    let body = body.trim();
    if let Some(inner) = body.strip_prefix('[').and_then(|b| b.strip_suffix(']')) {
        let inner: String = inner.chars().filter(|c| !c.is_whitespace()).collect();
        let lower = inner.to_ascii_lowercase();
        if let Some(n) = lower.strip_prefix("a0+") {
            return n.parse().ok().map(|n| (n, true));
        }
        if let Some(n) = lower.strip_suffix("+a0") {
            return n.parse().ok().map(|n| (n, true));
        }
        return inner.parse().ok().map(|n| (n, false));
    }
    body.parse().ok().map(|n| (n, false))
}

/// Splits `reg.suffix` at the last `.` outside brackets.
fn split_suffix(s: &str) -> (&str, Option<&str>) {
    let close = s.rfind(']').map_or(0, |i| i + 1);
    match s[close..].rfind('.') {
        Some(i) => (&s[..close + i], Some(&s[close + i + 1..])),
        None => (s, None),
    }
}

fn parse_src(s: &str) -> Result<Src, String> {
    let s = s.trim();
    let (neg, s) = s.strip_prefix('-').map_or((false, s), |r| (true, r.trim_start()));
    let (reg, suf) = split_suffix(s);
    let swz = suf.map_or(Ok([0, 1, 2, 3]), swizzle)?;
    let lower = reg.to_ascii_lowercase();
    let (file, index, rel) = if let Some(n) = lower.strip_prefix('r').and_then(|n| n.parse::<u32>().ok()) {
        if n > 12 {
            return Err(format!("no register {reg}"));
        }
        (File::Temp, n, false)
    } else if let Some(n) = lower.strip_prefix('v').and_then(|n| n.parse::<u32>().ok()) {
        if n > 15 {
            return Err(format!("no register {reg}"));
        }
        (File::Input, n, false)
    } else if let Some(&(_, n)) = INPUT_ALIASES.iter().find(|(a, _)| *a == lower) {
        (File::Input, n, false)
    } else if let Some((n, rel)) = constant(reg) {
        (File::Const, n, rel)
    } else {
        return Err(format!("unsupported input register {reg}"));
    };
    Ok(Src { file, index, swz, rel, neg })
}

fn parse_dst(s: &str) -> Result<Dst, String> {
    let (reg, suf) = split_suffix(s.trim());
    let mask = suf.map_or(Ok(15), write_mask)?;
    let lower = reg.to_ascii_lowercase();
    if let Some(n) = lower.strip_prefix('r').and_then(|n| n.parse::<u32>().ok()) {
        if n > 11 {
            return Err(format!("unsupported output target {reg}"));
        }
        return Ok(Dst { file: DstFile::Temp, index: n, mask });
    }
    if lower == "a0" {
        return Ok(Dst { file: DstFile::Address, index: 0, mask });
    }
    if let Some(&(_, n)) = OUTPUTS.iter().find(|(o, _)| *o == lower) {
        return Ok(Dst { file: DstFile::Output, index: n, mask });
    }
    match constant(reg) {
        Some((_, true)) => Err("Unsupported write to relative constant register.".into()),
        Some((n, false)) => Ok(Dst { file: DstFile::Const, index: n, mask }),
        None => Err(format!("unsupported output target {reg}")),
    }
}

#[derive(Debug, Clone)]
struct Op {
    unit: Unit,
    is_mov: bool,
    is_add: bool,
    dst: Dst,
    src: [Option<Src>; 3],
}

/// Splits at commas or `+` outside brackets.
fn split_top(s: &str, sep: char) -> Vec<&str> {
    let mut out = Vec::new();
    let (mut depth, mut start) = (0i32, 0usize);
    for (i, c) in s.char_indices() {
        match c {
            '[' => depth += 1,
            ']' => depth -= 1,
            c if c == sep && depth == 0 => {
                out.push(&s[start..i]);
                start = i + 1;
            }
            _ => {}
        }
    }
    out.push(&s[start..]);
    out
}

fn parse_op(text: &str) -> Result<Op, String> {
    let text = text.trim();
    let (mn, rest) = text.split_once(char::is_whitespace).ok_or_else(|| format!("no operands: {text}"))?;
    let up = mn.to_ascii_uppercase();
    let &(_, unit, n) = OPS.iter().find(|(m, ..)| *m == up).ok_or_else(|| format!("unknown opcode {mn}"))?;
    let parts = split_top(rest, ',');
    if parts.len() != n + 1 {
        return Err(format!("{mn}: {} operand(s), want {}", parts.len(), n + 1));
    }
    let dst = parse_dst(parts[0])?;
    if dst.file == DstFile::Address && up != "ARL" {
        return Err("only ARL writes A0".into());
    }
    let mut src = [None, None, None];
    for (k, p) in parts[1..].iter().enumerate() {
        src[k] = Some(parse_src(p)?);
    }
    Ok(Op { unit, is_mov: up == "MOV", is_add: up == "ADD", dst, src })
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
    let ops: Vec<Op> = split_top(line, '+').iter().map(|p| parse_op(p)).collect::<Result<_, _>>()?;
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
            if mac.is_mov || ilu.is_mov {
                return Err(format!("a paired MOV is not supported here: {line}"));
            }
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

/// `nv2a_vsh.assemble(src)`: one 4-word instruction per non-empty line, the last one marked final.
///
/// # Errors
/// A line the assembler does not accept.
pub fn assemble(src: &str) -> Result<Vec<[u32; 4]>, String> {
    let mut out = Vec::new();
    for (n, line) in src.lines().enumerate() {
        let code = line.split(';').next().unwrap_or("").trim();
        if code.is_empty() {
            continue;
        }
        out.push(encode_line(code).map_err(|e| format!("line {}: {e}", n + 1))?);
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
        assert!(assemble("MOV R0, R1, R2\n").unwrap_err().contains("operand"));
        assert!(assemble("MUL R0, R1, R2 + MAD R3, R1, R2, R3\n").unwrap_err().contains("pairing"));
        assert!(assemble("MOV c[A0+3], R1\n").unwrap_err().contains("relative"));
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
