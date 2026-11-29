//! The NV2A register-combiner encoder of `tools/aa_eval/rc.py` (`encode(spec)`): a symbolic pixel-shader spec ->
//! the 60-word `D3DPIXELSHADERDEF`. Only the encoder is ported (the numpy simulator stays with the Python AA harness).

use serde_json::Value;

pub const NW: usize = 60;
const I_AIN: usize = 0;
const I_FABCD: usize = 8;
const I_FEFG: usize = 9;
const I_C0: usize = 10;
const I_C1: usize = 18;
const I_AOUT: usize = 26;
const I_RIN: usize = 34;
const I_FC0: usize = 43;
const I_FC1: usize = 44;
const I_ROUT: usize = 45;
const I_CNT: usize = 53;
const I_TM: usize = 54;

fn reg(r: &str) -> Option<u32> {
    Some(match r {
        "zero" => 0x0,
        "c0" => 0x1,
        "c1" => 0x2,
        "fog" => 0x3,
        "v0" => 0x4,
        "v1" => 0x5,
        "t0" => 0x8,
        "t1" => 0x9,
        "t2" => 0xA,
        "t3" => 0xB,
        "r0" => 0xC,
        "r1" => 0xD,
        "v1r0" => 0xE,
        "ef" => 0xF,
        _ => return None,
    })
}

fn dst(r: &str) -> Option<u32> {
    Some(match r {
        "discard" => 0x0,
        "v0" => 0x4,
        "v1" => 0x5,
        "t0" => 0x8,
        "t1" => 0x9,
        "t2" => 0xA,
        "t3" => 0xB,
        "r0" => 0xC,
        "r1" => 0xD,
        _ => return None,
    })
}

fn map(m: &str) -> Option<u32> {
    Some(match m {
        "unsigned" => 0x00,
        "inv" => 0x20,
        "expn" => 0x40,
        "expneg" => 0x60,
        "hbn" => 0x80,
        "hbneg" => 0xA0,
        "signed" => 0xC0,
        "signedneg" => 0xE0,
        _ => return None,
    })
}

fn scale(s: &str) -> Option<u32> {
    Some(match s {
        "none" => 0x00,
        "bias" => 0x08,
        "x2" => 0x10,
        "x2bias" => 0x18,
        "x4" => 0x20,
        "half" => 0x30,
        _ => return None,
    })
}

/// Python truthiness of a spec value (absent = false).
fn truthy(v: Option<&Value>) -> bool {
    match v {
        None | Some(Value::Null) => false,
        Some(Value::Bool(b)) => *b,
        Some(Value::Number(n)) => n.as_f64().is_some_and(|f| f != 0.0),
        Some(Value::String(s)) => !s.is_empty(),
        Some(Value::Array(a)) => !a.is_empty(),
        Some(Value::Object(o)) => !o.is_empty(),
    }
}

fn text<'a>(v: Option<&'a Value>, default: &'a str) -> Result<&'a str, String> {
    match v {
        None => Ok(default),
        Some(Value::String(s)) => Ok(s),
        Some(x) => Err(format!("expected a string, got {x}")),
    }
}

/// `_u32(v)`: `int(v, 0)` for a string, `int(v)` otherwise.
fn u32_of(v: Option<&Value>) -> Result<u32, String> {
    match v {
        None => Ok(0),
        Some(Value::Number(n)) => n.as_u64().and_then(|x| u32::try_from(x).ok()).ok_or_else(|| format!("not a u32: {n}")),
        Some(Value::String(s)) => {
            let t = s.trim().replace('_', "");
            let (digits, radix) = if let Some(h) = t.strip_prefix("0x").or_else(|| t.strip_prefix("0X")) {
                (h, 16)
            } else if let Some(o) = t.strip_prefix("0o").or_else(|| t.strip_prefix("0O")) {
                (o, 8)
            } else if let Some(b) = t.strip_prefix("0b").or_else(|| t.strip_prefix("0B")) {
                (b, 2)
            } else {
                (t.as_str(), 10)
            };
            u32::from_str_radix(digits, radix).map_err(|_| format!("invalid literal for int() with base 0: {s:?}"))
        }
        Some(x) => Err(format!("not an int: {x}")),
    }
}

/// `enc_input(s, alpha)`: 't0|hbn', 'r1.a|expn', 'one', 'c0.b' -> the 8-bit input byte.
fn enc_input(s: &str, alpha: bool) -> Result<u32, String> {
    let s = s.trim();
    let s = match s {
        "one" => "zero|inv",
        "half" => "zero|hbneg",
        "-half" => "zero|hbn",
        "-one" => "zero|expn",
        s => s,
    };
    let (r, mp) = s.split_once('|').unwrap_or((s, ""));
    let (r, ch) = r.split_once('.').unwrap_or((r, ""));
    let rv = reg(r).ok_or_else(|| format!("input {s:?}: register {r:?}"))?;
    let mv = if mp.is_empty() { 0 } else { map(mp).ok_or_else(|| format!("input {s:?}: mapping {mp:?}"))? };
    let chb = if alpha {
        if !matches!(ch, "" | "a" | "b") {
            return Err(format!("alpha input {s:?}: channel .{ch} (a or b)"));
        }
        if ch == "b" { 0x00 } else { 0x10 }
    } else {
        if !matches!(ch, "" | "rgb" | "a") {
            return Err(format!("rgb input {s:?}: channel .{ch} (rgb or a)"));
        }
        if ch == "a" { 0x10 } else { 0x00 }
    };
    Ok(rv | chb | mv)
}

fn enc_portion(p: Option<&Value>, alpha: bool) -> Result<(u32, u32), String> {
    if !truthy(p) {
        return Ok((0, 0));
    }
    let p = p.and_then(Value::as_object).ok_or("a combiner portion is not a table")?;
    let mut ins = 0;
    for (k, sh) in [("a", 24), ("b", 16), ("c", 8), ("d", 0)] {
        ins |= enc_input(text(p.get(k), "zero")?, alpha)? << sh;
    }
    let sc = text(p.get("scale"), "none")?;
    let mut fl = scale(sc).ok_or_else(|| format!("scale {sc:?}"))?;
    for (k, bit) in [("ab_op", 0x02), ("cd_op", 0x01)] {
        if text(p.get(k), "mul")? == "dot" {
            if alpha {
                return Err("alpha portion cannot dot".into());
            }
            fl |= bit;
        }
    }
    for (k, bit) in [("mux", 0x04), ("ab_blue_to_alpha", 0x80), ("cd_blue_to_alpha", 0x40)] {
        if truthy(p.get(k)) {
            fl |= bit;
        }
    }
    let mut outs = [0u32; 3];
    for (i, k) in ["ab", "cd", "sum"].iter().enumerate() {
        let v = text(p.get(*k), "discard")?;
        outs[i] = dst(v).ok_or_else(|| format!("output {k}={v:?}"))?;
    }
    Ok((ins, fl << 12 | outs[2] << 8 | outs[0] << 4 | outs[1]))
}

/// `encode(spec)` -> the 60 words.
///
/// # Errors
/// The spec does not encode (rc.py's `SpecError` cases).
pub fn encode(spec: &Value) -> Result<Vec<u32>, String> {
    if let Some(ws) = spec.get("words") {
        let w: Vec<u32> = ws.as_array().ok_or("words: not a list")?.iter().map(|x| u32_of(Some(x))).collect::<Result<_, _>>()?;
        if w.len() != NW {
            return Err(format!("words: {}, want 60", w.len()));
        }
        return Ok(w);
    }
    let mut w = vec![0u32; NW];
    let empty = Vec::new();
    let cs = spec.get("combiners").and_then(Value::as_array).unwrap_or(&empty);
    if cs.is_empty() || cs.len() > 8 {
        return Err(format!("combiners: 1..8 stages, got {}", cs.len()));
    }
    for (k, c) in cs.iter().enumerate() {
        (w[I_RIN + k], w[I_ROUT + k]) = enc_portion(c.get("rgb"), false)?;
        (w[I_AIN + k], w[I_AOUT + k]) = enc_portion(c.get("alpha"), true)?;
        w[I_C0 + k] = u32_of(c.get("c0"))?;
        w[I_C1 + k] = u32_of(c.get("c1"))?;
    }
    let none = Value::Object(serde_json::Map::new());
    let f = spec.get("final").filter(|v| truthy(Some(v))).unwrap_or(&none);
    let mut fab = 0;
    for (k, sh) in [("a", 24), ("b", 16), ("c", 8), ("d", 0)] {
        let b = enc_input(text(f.get(k), "zero")?, false)?;
        if b & 0xC0 != 0 {
            return Err(format!("final {k}: the final combiner takes only unsigned / inv mappings"));
        }
        fab |= b << sh;
    }
    let mut efg = 0;
    for (k, sh) in [("e", 24), ("f", 16)] {
        let b = enc_input(text(f.get(k), "zero")?, false)?;
        if b & 0xC0 != 0 {
            return Err(format!("final {k}: unsigned / inv only"));
        }
        efg |= b << sh;
    }
    let g = enc_input(text(f.get("g"), "zero")?, true)?;
    if g & 0xC0 != 0 {
        return Err("final g: unsigned / inv only".into());
    }
    efg |= g << 8;
    let clamp = f.get("clamp_sum").is_none_or(|v| truthy(Some(v)));
    efg |= if clamp { 0x80 } else { 0 }
        | if truthy(f.get("complement_v1")) { 0x40 } else { 0 }
        | if truthy(f.get("complement_r0")) { 0x20 } else { 0 };
    w[I_FABCD] = fab;
    w[I_FEFG] = efg;
    w[I_FC0] = u32_of(f.get("c0"))?;
    w[I_FC1] = u32_of(f.get("c1"))?;
    let mux_msb = spec.get("mux_msb").is_none_or(|v| truthy(Some(v)));
    w[I_CNT] = u32::try_from(cs.len()).unwrap_or(0) | 0x1000 | 0x10000 | if mux_msb { 0x100 } else { 0 };
    let tm: Vec<String> = if let Some(v) = spec.get("texmodes") {
        v.as_array().ok_or("texmodes: not a list")?.iter().map(|x| x.as_str().unwrap_or("?").to_owned()).collect()
    } else {
        let n = spec.get("nstages").and_then(Value::as_u64).unwrap_or(4);
        (0..n).map(|_| "project2d".to_owned()).collect()
    };
    let mut tmw = 0u32;
    for (s, m) in tm.iter().enumerate() {
        if m != "project2d" && m != "none" {
            return Err(format!("texmode {m:?}: the screening simulator models project2d / none only"));
        }
        tmw |= u32::from(m == "project2d") << (5 * s);
    }
    w[I_TM] = tmw;
    Ok(w)
}

#[cfg(test)]
mod tests {
    use super::*;

    /// rc.py's TFAA1X_PS against `tfaa1x_words_from_macros()` (tfaa.c's own macro values, independent of encode()).
    #[test]
    fn tfaa1x_matches_the_macro_words() {
        let spec: Value = serde_json::from_str(
            r#"{"combiners": [
                {"rgb": {"a": "t0|hbn", "b": "one", "c": "t1|inv", "d": "one", "sum": "r0"}},
                {"rgb": {"a": "t2|hbn", "b": "one", "c": "t3|inv", "d": "one", "sum": "r1"}},
                {"rgb": {"a": "r0", "b": "c0", "c": "r1", "d": "c0", "ab": "r0", "cd": "r1", "ab_op": "dot", "cd_op": "dot"}, "c0": "0x004D961C"},
                {"rgb": {"a": "t0", "b": "half", "c": "t1", "d": "half", "sum": "t0"},
                 "alpha": {"a": "r1.b|expn", "b": "r1.b|expn", "c": "r0.b|expn", "d": "r0.b|expn", "sum": "r0", "scale": "x4"}},
                {"rgb": {"a": "t2", "b": "half", "c": "t3", "d": "half", "sum": "t2"}}],
              "final": {"a": "c0", "b": "t0", "c": "t2", "d": "zero", "g": "r0.a", "c0": "0x80808080"},
              "mux_msb": false}"#,
        )
        .unwrap();
        let (t0, t1, t2, t3, r0, r1, c0, zero) = (0x8, 0x9, 0xA, 0xB, 0xC, 0xD, 0x1, 0x0);
        let (inv, expn, hbn) = (0x20, 0x40, 0x80);
        let (one, half) = (zero | inv, zero | 0xA0);
        let inp = |a: u32, b: u32, c: u32, d: u32| a << 24 | b << 16 | c << 8 | d;
        let out = |ab: u32, cd: u32, s: u32, f: u32| f << 12 | s << 8 | ab << 4 | cd;
        let mut w = vec![0u32; NW];
        w[I_RIN..I_RIN + 5].copy_from_slice(&[
            inp(t0 | hbn, one, t1 | inv, one),
            inp(t2 | hbn, one, t3 | inv, one),
            inp(r0, c0, r1, c0),
            inp(t0, half, t1, half),
            inp(t2, half, t3, half),
        ]);
        w[I_ROUT..I_ROUT + 5].copy_from_slice(&[out(0, 0, r0, 0), out(0, 0, r1, 0), out(r0, r1, 0, 3), out(0, 0, t0, 0), out(0, 0, t2, 0)]);
        w[I_AIN + 3] = inp(r1 | expn, r1 | expn, r0 | expn, r0 | expn);
        w[I_AOUT + 3] = out(0, 0, r0, 0x20);
        w[I_C0 + 2] = 0x004D_961C;
        w[I_FABCD] = inp(c0, t0, t2, zero);
        w[I_FEFG] = 0x0000_1C80;
        w[I_FC0] = 0x8080_8080;
        w[I_CNT] = 5 | 0x11000;
        w[I_TM] = 0x8421;
        assert_eq!(encode(&spec).unwrap(), w);
    }

    #[test]
    fn spec_errors() {
        let e = |s: &str| encode(&serde_json::from_str(s).unwrap()).unwrap_err();
        assert!(e(r#"{"combiners": []}"#).contains("1..8"));
        assert!(e(r#"{"combiners": [{"rgb": {"a": "q9"}}]}"#).contains("register"));
        assert!(e(r#"{"combiners": [{"alpha": {"a": "t0", "ab_op": "dot"}}]}"#).contains("cannot dot"));
        assert!(e(r#"{"combiners": [{"rgb": {"a": "t0"}}], "final": {"a": "t0|signed"}}"#).contains("final a"));
        assert!(e(r#"{"combiners": [{"rgb": {"a": "t0"}}], "texmodes": ["cube"]}"#).contains("texmode"));
        assert!(e(r#"{"words": [1, 2]}"#).contains("want 60"));
    }
}
