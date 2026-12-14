package main

import (
	"errors"
	"flag"
	"fmt"
	"os"
	"path/filepath"
	"strings"
)

func init() {
	register(&Cmd{
		Name:    "put",
		Short:   "upload files or a folder to the console disk",
		Summary: "upload files or a folder to the console's disk as one bundle, checked by crc, resumable",
		Usage:   "xbx --ticket N put [--resume] [--dry-run] LOCAL... REMOTE",
		Help: `
Uploads to the console's D: drive. The last argument is the console side. All files go in one
bundle stream: per file a header, the name, the data and a crc32. The console writes each file as
<name>.tmp, checks the crc and only then renames it over the name: a corrupt upload is refused
and leaves the old file where it was (exit 1, "crc mismatch").

  LOCAL file, REMOTE not ending in /     REMOTE is the file's new name (one LOCAL only)
  LOCAL file(s), REMOTE ending in /      the files go into that folder, under their own names
  LOCAL folder                           its contents go under REMOTE/ (REMOTE is the folder)

Names are relative to D:\ with / as separator: at most 110 bytes, parts of at most 42, no part
starting with a dot. The console keeps 64 MiB free and takes at most 700 entries per folder, and it
refuses to overwrite the game's own files. It also lists a stream of 2 GiB or more as too big.

Where (#700, D-proc-216): the game root stays clean, so xbx refuses (exit 2, "outside-owning-folder") any put that is not
a boot-chain name in the root (dev.xbe, good.xbe, test.xbe, rescue.xbe, halo_hd.ini; replay.dwb) or a file in
h720dev/xbx/ (agent scratch: at most 64 entries and 256 MiB, the oldest go first, wiped when you release the seat),
h720dev/scenes/ or h720dev/rec/.

With --resume: a file that the console already holds with the same size and crc is skipped, and if
an earlier, interrupted put of exactly these files is still held by the console (it waits 60 s for
blocks), this run continues that put from where it stopped instead of starting over. Without it
every file is sent.

Rate: about 5 MB/s over Wi-Fi (#629 hardware); the report shows bytes, MB/s, the share of blocks
sent again and the RTT.

Arguments:
  --resume    skip identical files; continue an interrupted put
  --boot-file allow a put to dev.xbe, good.xbe, test.xbe or rescue.xbe (refused otherwise)
  --dry-run   show what would be sent and send nothing (still needs the seat, not the console)
  --fault F   self-test of the hardware proofs: crc (send a wrong crc for the first file: the console must
              refuse and keep the old file) or abort=N (stop after N blocks as if this process died; the
              same command run again continues the put)

Example:
  xbx --ticket 630 put --boot-file build/dev.xbe dev.xbe
  xbx --ticket 630 put --resume big/ h720dev/xbx/big

Exit codes: 0 sent (or nothing to send); 1 the console refused or failed; 2 refused (bad name or file, no seat); 3 console down.`,
		Setup: func(fs *flag.FlagSet) func(*Ctx, []string) int {
			resume := fs.Bool("resume", false, "skip identical files, continue an interrupted put")
			dry := fs.Bool("dry-run", false, "show the plan only")
			bootOK := fs.Bool("boot-file", false, "allow a put to dev.xbe, good.xbe, test.xbe or rescue.xbe")
			bind := fs.String("bind", "", "PC adapter address")
			fault := fs.String("fault", "", "self-test: crc or abort=N (see help)")
			return func(c *Ctx, pos []string) int {
				if err := parseFault(*fault); err != nil {
					return c.Refuse("bad-fault", err.Error(), nil)
				}
				defer parseFault("")
				if len(pos) < 2 {
					return c.Refuse("usage", "want LOCAL... REMOTE (see: xbx put --help)", nil)
				}
				locals, rem := pos[:len(pos)-1], pos[len(pos)-1]
				trail := strings.HasSuffix(rem, "/") || strings.HasSuffix(rem, "\\")
				remote := normRemote(rem)
				var files []PutFile
				seen := map[string]string{}
				for _, l := range locals {
					fi, err := os.Stat(l)
					if err != nil {
						return c.Refuse("bad-file", err.Error(), nil)
					}
					var fl []PutFile
					switch {
					case fi.IsDir():
						fl, err = localFiles(l, remote, true)
					case trail || len(locals) > 1 || remote == "":
						name := filepath.Base(l)
						if remote != "" {
							name = remote + "/" + name
						}
						fl, err = localFiles(l, name, false)
					default:
						fl, err = localFiles(l, remote, false)
					}
					if err != nil {
						return c.Refuse("bad-file", err.Error(), nil)
					}
					for _, f := range fl {
						if err := checkRemoteName(f.Remote); err != nil {
							return c.Refuse("bad-name", err.Error(), nil)
						}
						if err := checkPutName(f.Remote); err != nil {
							return c.Refuse("outside-owning-folder", err.Error(), nil)
						}
						if o, dup := seen[f.Remote]; dup {
							return c.Refuse("duplicate", fmt.Sprintf("%s and %s would both be %s on the console", o, f.Local, f.Remote), nil)
						}
						seen[f.Remote] = f.Local
						files = append(files, f)
					}
				}
				for _, f := range files {
					if bootFile(f.Remote) && !*bootOK {
						return c.Refuse("boot-file", fmt.Sprintf("%s is a boot file: a raw put could replace what the console boots. --boot-file allows it", f.Remote), nil)
					}
				}
				if len(files) == 0 {
					return c.Refuse("nothing", "there is no file to send (empty folder?)", nil)
				}
				var total int64
				for _, f := range files {
					total += f.Size
				}
				if *dry {
					if rc, ok := c.RequireSeat(); !ok { // every console command holds the seat, also the one that sends nothing
						return rc
					}
					var b strings.Builder
					var rows []map[string]any
					for _, f := range files {
						fmt.Fprintf(&b, "%s -> %s (%d bytes, crc32 %08x)\n", f.Local, f.Remote, f.Size, f.CRC)
						rows = append(rows, map[string]any{"local": f.Local, "remote": f.Remote, "size": f.Size, "crc32": fmt.Sprintf("%08x", f.CRC)})
					}
					fmt.Fprintf(&b, "%d files, %d bytes; nothing sent (--dry-run)\n", len(files), total)
					c.Emit(map[string]any{"ok": true, "dry_run": true, "files": rows, "bytes": total}, b.String())
					return ExitOK
				}
				s, rc := c.Open(*bind)
				if s == nil {
					return rc
				}
				defer s.Close()
				var rotated []string
				if rc := c.makeRoomFor(s, files, &rotated); rc != ExitOK {
					return rc
				}
				res, err := s.PutFiles(files, *resume)
				if err != nil {
					return c.TransferFail(s, err, "put")
				}
				var b strings.Builder
				for _, k := range rotated {
					fmt.Fprintf(&b, "removed %s (the oldest, over the folder's cap)\n", k)
				}
				for _, k := range res.Skipped {
					fmt.Fprintf(&b, "skipped %s (already the same on the console)\n", k)
				}
				if res.Files == 0 {
					fmt.Fprintf(&b, "nothing to send: all %d files are already on the console\n", len(files))
				} else {
					if res.Resumed {
						fmt.Fprintf(&b, "continued the put job the console still held\n")
					}
					fmt.Fprintf(&b, "put %d files, %d bytes: %s\n", res.Files, res.Stats.Bytes, res.Stats.String())
				}
				for _, f := range files { // #823: the symbols of a build on the console stay under agent/syms/<tag>/
					if t := xbeTag(f.Remote); t != "" && keepDeploySyms(filepath.Dir(f.Local), t) {
						noteConsoleTag("put:"+strings.ToLower(f.Remote), t, t)
						fmt.Fprintf(&b, "kept the symbols of %s in agent/syms/%s/\n", t, t)
					}
				}
				c.Detail = fmt.Sprintf("%d files %.2fMB/s skipped=%d", res.Files, res.Stats.MBps(), len(res.Skipped))
				m := map[string]any{"ok": true, "files": res.Files, "skipped": res.Skipped, "resumed": res.Resumed, "bytes": res.Stats.Bytes, "stream_bytes": res.Total}
				if res.Files > 0 {
					m["transfer"] = res.Stats.json()
				}
				c.Emit(m, b.String())
				return ExitOK
			}
		},
	})
}

// TransferFail reports a failed put or get: no reply is exit 3, the console's refusal or any
// other failure exit 1. A put that was cut off says how to continue it.
func (c *Ctx) TransferFail(s *Session, err error, what string) int {
	if errorsIsDown(err) {
		if what == "put" {
			c.Errorf("xbx: the console stopped answering; run the same put again with --resume to continue it\n")
		}
		return c.Fatal(s, err)
	}
	var je *JobError
	if what == "put" && errors.As(err, &je) && putWriteRefused(je.Status) {
		return c.Fail(err.Error() + "\nhint: " + writesHintMsg)
	}
	return c.Fail(err.Error())
}

// putWriteRefused: the job statuses a write-protected game partition produces (write error, access denied,
// STATUS_MEDIA_WRITE_PROTECTED).
func putWriteRefused(st uint32) bool {
	return st == 0x4A || st == 0xC0000022 || st == 0xC00000A2
}
