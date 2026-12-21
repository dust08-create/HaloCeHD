package main

import (
	"errors"
	"path/filepath"
)

func init() {
	register(&Cmd{
		Name:  "put",
		Short: "upload files or a folder to the console disk",
		Usage: "xbx --ticket N put [--resume] [--dry-run] LOCAL... REMOTE",
		Help: `
Uploads files or folders to D:\ on the console via CRC-verified atomic .tmp -> rename.

Arguments:
  --resume     skip identical files; resume interrupted upload
  --boot-file  allow dev.xbe/good.xbe/test.xbe/rescue.xbe
  --dry-run    show plan only
  --fault F    self-test: crc or abort=N

Example:
  xbx --ticket 630 put builds/tdev.xbe h720dev/xbx/tdev.xbe

Exit codes: 0 sent; 1 failed; 2 refused; 3 console down.`,
		Setup: func(fs xfs) xrun {
			resume := fs.Bool("resume", false, "skip identical files, continue an interrupted put")
			dry := fs.Bool("dry-run", false, "show the plan only")
			bootOK := fs.Bool("boot-file", false, "allow a put to dev.xbe, good.xbe, test.xbe or rescue.xbe")
			fault := fs.String("fault", "", "self-test: crc or abort=N (see help)")
			return func(c *Ctx, pos xss) int {
				if err := parseFault(*fault); err != nil {
					return c.RefuseErr("bad-fault", err)
				}
				defer parseFault("")
				if len(pos) < 2 {
					return c.Refuse("usage", "want LOCAL... REMOTE (see: xbx put --help)")
				}
				locals, rem := pos[:len(pos)-1], pos[len(pos)-1]
				trail := xsuf(rem, "/") || xsuf(rem, "\\")
				remote := normRemote(rem)
				var files []PutFile
				seen := map[string]string{}
				for _, l := range locals {
					fi, err := xst(l)
					if err != nil {
						return c.RefuseErr("bad-file", err)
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
						return c.RefuseErr("bad-file", err)
					}
					for _, f := range fl {
						if err := checkRemoteName(f.Remote); err != nil {
							return c.RefuseErr("bad-name", err)
						}
						if err := checkPutName(f.Remote); err != nil {
							return c.RefuseErr("outside-owning-folder", err)
						}
						if o, dup := seen[f.Remote]; dup {
							return c.Refuse("duplicate", xsp("%s and %s would both be %s on the console", o, f.Local, f.Remote))
						}
						seen[f.Remote] = f.Local
						files = append(files, f)
					}
				}
				if len(files) == 0 {
					return c.Refuse("nothing", "there is no file to send (empty folder?)")
				}
				var total int64
				for _, f := range files {
					if bootFile(f.Remote) && !*bootOK {
						return c.Refuse("boot-file", xsp("%s is a boot file: a raw put could replace what the console boots. --boot-file allows it", f.Remote))
					}
					total += f.Size
				}
				if *dry {
					if rc, ok := c.RequireSeat(); !ok { // every console command holds the seat, also the one that sends nothing
						return rc
					}
					b := ""
					var rows []M
					for _, f := range files {
						b += xsp("%s -> %s (%d bytes, crc32 %08x)\n", f.Local, f.Remote, f.Size, f.CRC)
						rows = append(rows, M{"local": f.Local, "remote": f.Remote, "size": f.Size, "crc32": xsp("%08x", f.CRC)})
					}
					b += xsp("%d files, %d bytes; nothing sent (--dry-run)\n", len(files), total)
					c.Emit(M{"ok": true, "dry_run": true, "files": rows, "bytes": total}, b)
					return ExitOK
				}
				return c.withSession(func(s *Session) int {
					res, rotated, rc := c.putWithRoom(s, files, *resume)
					if rc != ExitOK {
						return rc
					}
					var b xsb
					writeRotated(&b, rotated)
					for _, k := range res.Skipped {
						xfp(&b, "skipped %s (already the same on the console)\n", k)
					}
					if res.Files == 0 {
						xfp(&b, "nothing to send: all %d files are already on the console\n", len(files))
					} else {
						if res.Resumed {
							xfp(&b, "continued the put job the console still held\n")
						}
						xfp(&b, "put %d files, %d bytes: %s\n", res.Files, res.Stats.Bytes, res.Stats.String())
					}
					for _, f := range files { // #823: the symbols of a build on the console stay under agent/syms/<tag>/
						if t := xbeTag(f.Remote); t != "" && keepDeploySyms(xpdir(f.Local), t) {
							noteConsoleTag("put:"+xlow(f.Remote), t, t)
							xfp(&b, "kept the symbols of %s in agent/syms/%s/\n", t, t)
						}
					}
					return c.emitXfer(res.Files, res.Skipped, res.Stats, M{"files": res.Files, "resumed": res.Resumed, "stream_bytes": res.Total}, &b)
				})
			}
		},
	})
}

func (c *Ctx) putWithRoom(s *Session, files []PutFile, resume bool) (*PutResult, xss, int) {
	var rotated xss
	if rc := c.makeRoomFor(s, files, &rotated); rc != ExitOK {
		return nil, nil, rc
	}
	res, err := s.PutFiles(files, resume)
	if err != nil {
		return nil, nil, c.TransferFail(s, err, "put")
	}
	return res, rotated, ExitOK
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
	return c.FailErr(err)
}

func writeRotated(b *xsb, rotated xss) {
	for _, k := range rotated {
		xfp(b, "removed %s (the oldest, over the folder's cap)\n", k)
	}
}

// putWriteRefused: the job statuses a write-protected game partition produces (write error, access denied,
// STATUS_MEDIA_WRITE_PROTECTED).
func putWriteRefused(st uint32) bool {
	return st == 0x4A || st == 0xC0000022 || st == 0xC00000A2
}
