package main

import (
	"flag"
	"fmt"
	"os"
	"path/filepath"
	"strings"
)

func init() {
	register(&Cmd{
		Name:    "get",
		Short:   "download files or a folder from the console disk",
		Summary: "download files or a folder from the console's disk as one bundle, checked by crc, resumable by file",
		Usage:   "xbx --ticket N get [--resume] REMOTE... LOCAL",
		Help: `
Downloads from the console's D: drive. The last argument is the PC side.

  one REMOTE file, LOCAL not an existing folder   LOCAL is the file's new name
  REMOTE file(s), LOCAL a folder (or ending in /) the files go into it under their own names
  REMOTE folder                                    its contents go under LOCAL/ (the folder is made)

Every file is checked against the crc the console sends; it is written as <name>.xbxpart and
renamed only when the crc holds, so a cut-off or corrupt download never leaves a half file.
The console serves the blocks; the PC asks for ranges and never has more than 96 blocks
outstanding (a burst of 128+ overran the console's transmit pool in #629).

With --resume: a file whose local copy already has the console's size and crc is skipped. (A
single big file cut off in the middle starts again: the console cannot serve from an offset.)

Rate: about 8 MB/s over Wi-Fi (#629 hardware); the report shows bytes, MB/s, the share of blocks
asked for again and the RTT.

Arguments:
  --resume   skip files that are already here and identical

Example:
  xbx --ticket 630 get halo_hd.ini halo_hd.ini
  xbx --ticket 630 get maps/ ./maps_copy

Exit codes: 0 fetched; 1 the console refused or failed (no such file); 2 refused (bad name, no seat); 3 console down.`,
		Setup: func(fs *flag.FlagSet) func(*Ctx, []string) int {
			resume := fs.Bool("resume", false, "skip identical local files")
			bind := fs.String("bind", "", "PC adapter address")
			return func(c *Ctx, pos []string) int {
				if len(pos) < 2 {
					return c.Refuse("usage", "want REMOTE... LOCAL (see: xbx get --help)", nil)
				}
				remotes, local := pos[:len(pos)-1], pos[len(pos)-1]
				localDir := strings.HasSuffix(local, "/") || strings.HasSuffix(local, "\\")
				if fi, err := os.Stat(local); err == nil && fi.IsDir() {
					localDir = true
				}
				var names []string
				for _, r := range remotes {
					n := normRemote(r)
					if n == "" {
						continue // the root: expanded below
					}
					if err := checkRemoteName(n); err != nil {
						return c.Refuse("bad-name", err.Error(), nil)
					}
				}
				s, rc := c.Open(*bind)
				if s == nil {
					return rc
				}
				defer s.Close()
				dest := map[string]string{}
				single := len(remotes) == 1 && !localDir
				for _, r := range remotes {
					n := normRemote(r)
					isDir, err := s.IsDir(n, s.Soon())
					if err != nil {
						return c.Fatal(s, err)
					}
					if isDir {
						es, err := s.Walk(n, s.Soon())
						if err != nil {
							return c.Fatal(s, err)
						}
						single = false
						for _, e := range es {
							if e.Dir {
								continue
							}
							rel := strings.TrimPrefix(strings.TrimPrefix(e.Path, n), "/")
							dest[e.Path] = filepath.Join(local, filepath.FromSlash(rel))
							names = append(names, e.Path)
						}
						continue
					}
					if n == "" {
						return c.Refuse("bad-name", "the root is a folder: name a file", nil)
					}
					if single {
						dest[n] = local
					} else {
						dest[n] = filepath.Join(local, path_base(n))
					}
					names = append(names, n)
				}
				if len(names) == 0 {
					return c.Fail("there is no file to fetch (empty folder?)")
				}
				res, err := s.GetFiles(names, dest, *resume)
				if err != nil {
					return c.TransferFail(s, err, "get")
				}
				var b strings.Builder
				for _, k := range res.Skipped {
					fmt.Fprintf(&b, "skipped %s (the local copy is identical)\n", k)
				}
				if len(res.Files) > 0 {
					fmt.Fprintf(&b, "got %d files, %d bytes: %s\n", len(res.Files), res.Stats.Bytes, res.Stats.String())
				}
				c.Detail = fmt.Sprintf("%d files %.2fMB/s skipped=%d", len(res.Files), res.Stats.MBps(), len(res.Skipped))
				m := map[string]any{"ok": true, "files": res.Files, "skipped": res.Skipped, "bytes": res.Stats.Bytes}
				if len(res.Files) > 0 {
					m["transfer"] = res.Stats.json()
				}
				c.Emit(m, b.String())
				return ExitOK
			}
		},
	})
}

func path_base(n string) string {
	if i := strings.LastIndexByte(n, '/'); i >= 0 {
		return n[i+1:]
	}
	return n
}
