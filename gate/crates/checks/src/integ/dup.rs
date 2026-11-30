//! Integration check `dup` (#56): a stub until its slice lands. The slice replaces `run` and only this file; it
//! judges its findings with `ctx.judge_set` or `ctx.judge_counts` (baseline `tests/integ_dup_baseline.txt`).

use super::{Ctx, Outcome};

/// The check's name (its baseline file and its row).
pub const NAME: &str = "dup";

/// SKIP until built.
#[must_use]
pub fn run(_ctx: &Ctx) -> Outcome {
    Outcome::Skip("duplicate check (the same logic written twice): not built yet")
}
