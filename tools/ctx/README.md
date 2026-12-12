# Context tools (retired)

The context tools (`pack`, `ask`, `paint`, `commentdiff`, the map page) were subcommands of the old gate and are gone
with it (#757; the source is the tag `archive/gate-pre-h7`). The code map is generated on demand by `h7 map` into
git-ignored `builds/codemap/` (`h7 help map`), and the hand-written inputs stay in `docs/codemap/`.

`views/` holds the front-end files of the retired map page. Nothing reads them; their fate is part of the #737 tool
clean-up.
