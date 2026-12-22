package main

func init() {
	register(&Cmd{
		Name:  "hash",
		Short: "crc32 and size of console files",
		Usage: "xbx --ticket N hash [--against LOCALFILE] PATH...",
		Help: `
Computes console CRC-32 and size for PATH..., optionally comparing --against a local file.
Example: xbx --ticket 630 hash dev.xbe
Exit codes: 0 ok/equal; 1 missing/differs/failed; 2 refused; 3 console down.`,
		Setup: func(fs xfs) xrun {
			against := fs.String("against", "", "local file to compare with")
			return func(c *Ctx, pos xss) int {
				if len(pos) == 0 || (*against != "" && len(pos) != 1) {
					return c.Refuse("usage", "give PATH... (exactly one with --against); see: xbx hash --help")
				}
				var names xss
				for _, p := range pos {
					n, err := checkRemote(p, false)
					if err != nil {
						return c.RefuseErr("bad-name", err)
					}
					names = append(names, n)
				}
				var lsize int64
				var lcrc uint32
				if *against != "" {
					var err error
					if lsize, lcrc, err = crcFile(*against); err != nil {
						return c.RefuseErr("bad-file", err)
					}
				}
				return c.withSession(func(s *Session) int {
					code := ExitOK
					var b xsb
					var rows []M
					for _, n := range names {
						crc, size, ok, err := s.HashIf(n, s.Soon())
						if err != nil {
							return c.Fatal(s, err)
						}
						row := M{"path": n, "present": ok}
						if !ok {
							code = ExitFailed
							xfp(&b, "%s: missing\n", n)
						} else {
							row["crc32"], row["size"] = xsp("%08x", crc), size
							xfp(&b, "%s: crc32 %08x size %d", n, crc, size)
							if *against != "" {
								same := int64(size) == lsize && crc == lcrc
								row["same"] = same
								if same {
									xfp(&b, " (same as %s)", *against)
								} else {
									code = ExitFailed
									xfp(&b, " (DIFFERS from %s: crc32 %08x size %d)", *against, lcrc, lsize)
								}
							}
							b.WriteString("\n")
						}
						rows = append(rows, row)
					}
					c.Detail = xsp("%d files", len(names))
					c.Emit(M{"ok": code == ExitOK, "files": rows}, b.String())
					return code
				})
			}
		},
	})
}
