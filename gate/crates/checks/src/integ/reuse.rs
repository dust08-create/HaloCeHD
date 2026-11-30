//! Integration check `reuse` (#56): a stub until its slice lands. The slice replaces `run` and only this file; it
//! judges its findings with `ctx.judge_set` or `ctx.judge_counts` (baseline `tests/integ_reuse_baseline.txt`).

use super::{Ctx, Outcome};

/// The check's name (its baseline file and its row).
pub const NAME: &str = "reuse";

/// SKIP until built.
#[must_use]
pub fn run(_ctx: &Ctx) -> Outcome {
    Outcome::Skip("reuse check (a new helper where an existing one serves): not built yet")
}
