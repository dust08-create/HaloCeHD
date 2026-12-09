package main

import (
	"flag"
	"fmt"
	"strings"
)

func init() {
	register(&Cmd{
		Name:    "hash",
		Short:   "crc32 and size of console files",
		Summary: "crc32 and size of files on the console, optionally compared with local files",
		Usage:   "xbx --ticket N hash [--against LOCALFILE] PATH...",
		Help: `
The console reads each file and reports its CRC-32 (the same CRC-32 as zip and the put/get streams)
and size. With --against the one PATH is compared with a local file: exit 0 when both size and
crc match, 1 when they differ. A file that is not there is reported as missing (exit 1).

Arguments:
  --against FILE   compare the (single) console PATH with this local file

Example:
  xbx --ticket 630 hash dev.xbe good.xbe
  xbx --ticket 630 hash --against builds/t630pta1.xbe dev.xbe

The console runs ONE job at a time (ls, rm, df, hash, put, get share its slot): while an earlier
transfer is still held (it ends after 60 s without progress) this waits, then says the slot stayed busy.

Exit codes: 0 all hashed (and equal with --against); 1 a file is missing, the console failed, or the files differ; 2 refused (bad name, no seat); 3 console down.`,
		Setup: func(fs *flag.FlagSet) func(*Ctx, []string) int {
			against := fs.String("against", "", "local file to compare with")
			bind := fs.String("bind", "", "PC adapter address")
			return func(c *Ctx, pos []string) int {
				if len(pos) == 0 || (*against != "" && len(pos) != 1) {
					return c.Refuse("usage", "give PATH... (exactly one with --against); see: xbx hash --help", nil)
				}
				var names []string
				for _, p := range pos {
					n := normRemote(p)
					if err := checkRemoteName(n); err != nil {
						return c.Refuse("bad-name", err.Error(), nil)
					}
					names = append(names, n)
				}
				var lsize int64
				var lcrc uint32
				if *against != "" {
					var err error
					if lsize, lcrc, err = crcFile(*against); err != nil {
						return c.Refuse("bad-file", err.Error(), nil)
					}
				}
				s, rc := c.Open(*bind)
				if s == nil {
					return rc
				}
				defer s.Close()
				code := ExitOK
				var b strings.Builder
				var rows []map[string]any
				for _, n := range names {
					crc, size, ok, err := s.HashIf(n, s.Soon())
					if err != nil {
						return c.Fatal(s, err)
					}
					row := map[string]any{"path": n, "present": ok}
					if !ok {
						code = ExitFailed
						fmt.Fprintf(&b, "%s: missing\n", n)
					} else {
						row["crc32"], row["size"] = fmt.Sprintf("%08x", crc), size
						fmt.Fprintf(&b, "%s: crc32 %08x size %d", n, crc, size)
						if *against != "" {
							same := int64(size) == lsize && crc == lcrc
							row["same"] = same
							if same {
								fmt.Fprintf(&b, " (same as %s)", *against)
							} else {
								code = ExitFailed
								fmt.Fprintf(&b, " (DIFFERS from %s: crc32 %08x size %d)", *against, lcrc, lsize)
							}
						}
						b.WriteString("\n")
					}
					rows = append(rows, row)
				}
				c.Detail = fmt.Sprintf("%d files", len(names))
				c.Emit(map[string]any{"ok": code == ExitOK, "files": rows}, b.String())
				return code
			}
		},
	})
}
