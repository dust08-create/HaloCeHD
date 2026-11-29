//! `difflib.SequenceMatcher` without a junk function (CPython 3.12): `find_longest_match`, `get_matching_blocks`,
//! `get_opcodes` and `ratio`, with the `autojunk` popularity heuristic (sequences of 200+ items).

use std::collections::HashMap;
use std::hash::Hash;

pub struct Matcher<'a, T: Eq + Hash> {
    a: &'a [T],
    b: &'a [T],
    b2j: HashMap<&'a T, Vec<usize>>,
}

/// One opcode: (tag, i1, i2, j1, j2).
pub type Opcode = (&'static str, usize, usize, usize, usize);

impl<'a, T: Eq + Hash> Matcher<'a, T> {
    #[must_use]
    pub fn new(a: &'a [T], b: &'a [T], autojunk: bool) -> Self {
        let mut b2j: HashMap<&T, Vec<usize>> = HashMap::new();
        for (i, x) in b.iter().enumerate() {
            b2j.entry(x).or_default().push(i);
        }
        let n = b.len();
        if autojunk && n >= 200 {
            let ntest = n / 100 + 1;
            b2j.retain(|_, idx| idx.len() <= ntest);
        }
        Matcher { a, b, b2j }
    }

    fn longest(&self, alo: usize, ahi: usize, blo: usize, bhi: usize) -> (usize, usize, usize) {
        let (a, b) = (self.a, self.b);
        let (mut bi, mut bj, mut bs) = (alo, blo, 0usize);
        let mut j2len: HashMap<usize, usize> = HashMap::new();
        for (i, ai) in a.iter().enumerate().take(ahi).skip(alo) {
            let mut next: HashMap<usize, usize> = HashMap::new();
            if let Some(js) = self.b2j.get(ai) {
                for &j in js {
                    if j < blo {
                        continue;
                    }
                    if j >= bhi {
                        break;
                    }
                    let k = j.checked_sub(1).and_then(|p| j2len.get(&p)).copied().unwrap_or(0) + 1;
                    next.insert(j, k);
                    if k > bs {
                        (bi, bj, bs) = (i + 1 - k, j + 1 - k, k);
                    }
                }
            }
            j2len = next;
        }
        // no junk function: extend over equal (popular) items on both ends
        while bi > alo && bj > blo && a[bi - 1] == b[bj - 1] {
            (bi, bj, bs) = (bi - 1, bj - 1, bs + 1);
        }
        while bi + bs < ahi && bj + bs < bhi && a[bi + bs] == b[bj + bs] {
            bs += 1;
        }
        (bi, bj, bs)
    }

    /// `get_matching_blocks()`, the (len(a), len(b), 0) sentinel included.
    #[must_use]
    pub fn blocks(&self) -> Vec<(usize, usize, usize)> {
        let (la, lb) = (self.a.len(), self.b.len());
        let mut queue = vec![(0, la, 0, lb)];
        let mut found = Vec::new();
        while let Some((alo, ahi, blo, bhi)) = queue.pop() {
            let (i, j, k) = self.longest(alo, ahi, blo, bhi);
            if k > 0 {
                found.push((i, j, k));
                if alo < i && blo < j {
                    queue.push((alo, i, blo, j));
                }
                if i + k < ahi && j + k < bhi {
                    queue.push((i + k, ahi, j + k, bhi));
                }
            }
        }
        found.sort_unstable();
        let (mut i1, mut j1, mut k1) = (0, 0, 0);
        let mut out = Vec::new();
        for (i2, j2, k2) in found {
            if i1 + k1 == i2 && j1 + k1 == j2 {
                k1 += k2;
            } else {
                if k1 > 0 {
                    out.push((i1, j1, k1));
                }
                (i1, j1, k1) = (i2, j2, k2);
            }
        }
        if k1 > 0 {
            out.push((i1, j1, k1));
        }
        out.push((la, lb, 0));
        out
    }

    #[must_use]
    pub fn opcodes(&self) -> Vec<Opcode> {
        let (mut i, mut j) = (0, 0);
        let mut out = Vec::new();
        for (ai, bj, size) in self.blocks() {
            let tag = if i < ai && j < bj {
                "replace"
            } else if i < ai {
                "delete"
            } else if j < bj {
                "insert"
            } else {
                ""
            };
            if !tag.is_empty() {
                out.push((tag, i, ai, j, bj));
            }
            (i, j) = (ai + size, bj + size);
            if size > 0 {
                out.push(("equal", ai, i, bj, j));
            }
        }
        out
    }

    #[must_use]
    pub fn ratio(&self) -> f64 {
        let m: usize = self.blocks().iter().map(|b| b.2).sum();
        let t = self.a.len() + self.b.len();
        #[allow(clippy::cast_precision_loss)]
        if t == 0 { 1.0 } else { 2.0 * m as f64 / t as f64 }
    }
}

/// `SequenceMatcher(None, a, b).ratio()` of two strings (by characters).
#[must_use]
pub fn str_ratio(a: &str, b: &str) -> f64 {
    let (x, y): (Vec<char>, Vec<char>) = (a.chars().collect(), b.chars().collect());
    Matcher::new(&x, &y, true).ratio()
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn matches_cpython() {
        // values from CPython 3.12 difflib
        assert!((str_ratio("old_clamp", "new_clamp") - 2.0 / 3.0).abs() < 1e-15);
        assert!((str_ratio("new_sqrt", "old_clamp") - 2.0 / 17.0).abs() < 1e-15);
        assert!((str_ratio("abcd", "bcde") - 0.75).abs() < 1e-15);
        assert!((str_ratio("", "") - 1.0).abs() < 1e-15);
        let a = ["a", "b", "c", "d"];
        let b = ["a", "x", "c", "d", "e"];
        assert_eq!(
            Matcher::new(&a, &b, false).opcodes(),
            vec![("equal", 0, 1, 0, 1), ("replace", 1, 2, 1, 2), ("equal", 2, 4, 2, 4), ("insert", 4, 4, 4, 5)]
        );
        let e: [&str; 0] = [];
        assert_eq!(Matcher::new(&e, &a, false).opcodes(), vec![("insert", 0, 0, 0, 4)]);
    }
}
