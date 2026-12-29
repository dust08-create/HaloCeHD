package main

import (
	"hash/crc32"
	"io/fs"

	"path/filepath"
	"sort"
)

// Session-level file operations on the console's disk (D:\), shared by ls, rm, df, hash, put,
// get and deploy. Every call is one or more console jobs (xlbulk.go).

// LsEntry is one directory entry of a console listing.
type LsEntry struct {
	Path  string `json:"path"` // relative to D:\, '/' separated
	Size  uint32 `json:"size"`
	Attr  uint32 `json:"attr"`
	Dir   bool   `json:"dir"`
	MTime string `json:"mtime,omitempty"`
}

// filetimeText prints a Windows FILETIME (100 ns since 1601) as UTC, "" when 0.
func filetimeText(ft uint64) string {
	const epoch = 11644473600
	sec := int64(ft/10000000) - epoch
	if sec < 0 {
		return ""
	}
	return xunix(sec, 0).UTC().Format("2006-01-02 15:04:05")
}

func (s *Session) Ls(path string, deadline xtm) (out []LsEntry, err error) {
	skip := uint32(0)
	for {
		r, err := s.X.RunJob(jobLs, skip, 0, xss{path}, s.Bulk, deadline)
		if err != nil {
			return nil, err
		}
		d := r.Data
		for o := 0; o+20 <= len(d); {
			nl := int(le32(d, o+16))
			if o+20+nl > len(d) {
				break
			}
			attr := le32(d, o+4)
			name := xtrr(string(d[o+20:o+20+nl]), "\x00")
			if path != "" && path != "." {
				name = path + "/" + name
			}
			out = append(out, LsEntry{name, le32(d, o), attr, attr&0x10 != 0, filetimeText(uint64(le32(d, o+12))<<32 | uint64(le32(d, o+8)))})
			o += 20 + (nl+3)&^3
		}
		if skip += r.V0; r.V1 == 0 || r.V0 == 0 {
			return out, nil
		}
	}
}

func (s *Session) Walk(path string, deadline xtm) (out []LsEntry, err error) {
	top, err := s.Ls(path, deadline)
	if err != nil {
		return
	}
	for _, e := range top {
		out = append(out, e)
		if e.Dir {
			sub, e2 := s.Walk(e.Path, deadline)
			if e2 != nil {
				return nil, e2
			}
			out = append(out, sub...)
		}
	}
	sort.SliceStable(out, func(i, j int) bool { return out[i].Path < out[j].Path })
	return
}

func (s *Session) IsDir(path string, deadline xtm) (bool, error) {
	_, err := s.Ls(path, deadline)
	var je *JobError
	if xas(err, &je) {
		return false, nil
	}
	return err == nil, err
}

func (s *Session) Hash(path string, deadline xtm) (crc, size uint32, err error) {
	if r, e := s.X.RunJob(jobHash, 0, 0, xss{path}, s.Bulk, deadline); e != nil {
		err = e
	} else {
		crc, size = r.V0, r.V1
	}
	return
}

func (s *Session) HashIf(path string, deadline xtm) (crc, size uint32, ok bool, err error) {
	crc, size, err = s.Hash(path, deadline)
	var je *JobError
	if xas(err, &je) && je.notFound() {
		return 0, 0, false, nil
	}
	return crc, size, err == nil, err
}

func (s *Session) Df(deadline xtm) (free, total uint64, err error) {
	defer catch(&err)
	r := try(s.X.RunJob(jobDf, 0, 0, nil, s.Bulk, deadline))
	if len(r.Data) < 8 {
		bail("df result is too short")
	}
	return uint64(r.V1)<<32 | uint64(r.V0), uint64(le32(r.Data, 4))<<32 | uint64(le32(r.Data, 0)), nil
}

func (s *Session) Rm(path string, dir bool, deadline xtm) error {
	if err := s.savesGuard(path); err != nil {
		return err
	}
	a0 := uint32(0)
	if dir {
		a0 = 1
	}
	_, err := s.X.RunJob(jobRm, a0, 0, xss{path}, s.Bulk, deadline)
	return err
}

func (s *Session) Copy(from, to string, deadline xtm) (crc, size uint32, err error) {
	if r, e := s.X.RunJob(jobCopy, 0, 0, xss{from, to}, s.Bulk, deadline); e != nil {
		err = e
	} else {
		crc, size = r.V0, r.V1
	}
	return
}

// ---- put

// putState is the resume record of an interrupted put: the console keeps a put job alive for 60 s
// without blocks, and the same id picks it up where it stopped. The files are kept too, so a
// rerun of another command (deploy without --ini, say) can still finish the held stream.
type putState struct {
	Full  string    `json:"full"` // identity of the whole input: the files, sizes and crcs
	ID    uint32    `json:"job"`
	Total int64     `json:"total"`
	Taken int64     `json:"taken"`
	Files []PutFile `json:"files"` // the files of the stream (those the console did not already hold)
}

func streamKey(files []PutFile) string {
	h := crc32.NewIEEE()
	for _, f := range files {
		xfp(h, "%s\x00%d\x00%08x\n", f.Remote, f.Size, f.CRC)
	}
	return xsp("%d:%08x", len(files), h.Sum32())
}

func loadPutState() *putState {
	var st putState
	if p, err := agentPath("xbx_put.json"); err == nil && readJSON(p, &st) {
		return &st
	}
	return nil
}

func savePutState(st *putState) {
	p, err := agentPath("xbx_put.json")
	if err != nil {
		return
	}
	if st == nil {
		xrm(p)
		return
	}
	writeJSON(p, st, false)
}

// PutResult is what a put did.
type PutResult struct {
	Files    int       // sent
	Skipped  xss       // already identical on the console (resume)
	Resumed  bool      // picked up a job the console still held
	Stats    xferStats // of the data transfer
	Total    int64     // stream bytes
	JobID    uint32
	StartedF int // files in the stream
}

// bootFile: a name the console boots from. A raw put to one of them is refused unless the caller
// says so (--boot-file); deploy and good set write them on purpose.
func bootFile(remote string) bool {
	switch xlow(remote) {
	case "dev.xbe", "good.xbe", "test.xbe", "rescue.xbe":
		return true
	}
	return false
}

// PutFiles sends files as one bundle. With resume, a file that the console already holds with
// the same size and crc is skipped, and a put job that an earlier, interrupted run left on the
// console is picked up where it stopped. The console writes each file as <name>.tmp and renames
// it over the name only when the crc holds: a refused upload leaves the old file.
func (s *Session) PutFiles(files []PutFile, resume bool) (res *PutResult, err error) {
	defer catch(&err)
	res, full := &PutResult{}, streamKey(files)
	if resume {
		if st := loadPutState(); st != nil && st.Full == full {
			if try(s.attach(st, res)) {
				return
			}
		}
		var todo []PutFile
		for _, f := range files {
			crc, size, ok, e := s.HashIf(f.Remote, s.Soon())
			tryOK(e)
			if ok && int64(size) == f.Size && crc == f.CRC {
				res.Skipped = append(res.Skipped, f.Remote)
				continue
			}
			todo = append(todo, f)
		}
		files = todo
	}
	if len(files) == 0 {
		return
	}
	if s.Hello.BulkBS == 0 || s.Hello.BulkRB == 0 {
		bail("this console build (%q) did not report its bulk block size: it predates the bulk path", s.Hello.Tag)
	}
	src := try(newBundle(files))
	defer src.Close()
	id := jobID()
	savePutState(&putState{full, id, src.total, xnow().Unix(), files})
	if err = s.X.Submit(id, jobPut, uint32(src.total), uint32(len(files)), nil, s.Bulk, s.Soon()); err != nil {
		savePutState(nil)
		return
	}
	return res, s.runPut(src, files, id, res)
}

// attach finishes the put job of st if the console still holds it. true: it did (res is filled).
// A held job whose files changed here is ended, and the error says so.
func (s *Session) attach(st *putState, res *PutResult) (bool, error) {
	if len(st.Files) == 0 || !s.putAlive(st.ID) {
		return false, nil
	}
	for _, f := range st.Files {
		if size, crc, err := crcFile(f.Local); err != nil || size != f.Size || crc != f.CRC {
			s.X.JobEnd(st.ID, s.Soon())
			savePutState(nil)
			return true, xef("the console held an interrupted put, but %s is not what it was (changed or gone): the job was ended; run the command again", f.Local)
		}
	}
	src, err := newBundle(st.Files)
	if err != nil || src.total != st.Total {
		if src != nil {
			src.Close()
		}
		s.X.JobEnd(st.ID, s.Soon())
		savePutState(nil)
		return true, xef("the held put cannot be rebuilt from the local files: the job was ended; run the command again")
	}
	defer src.Close()
	res.Resumed = true
	return true, s.runPut(src, st.Files, st.ID, res)
}

// ResumeHeld finishes a put the console still holds from an interrupted run, whatever files the
// next command is about (so a rerun with other arguments never hits the busy job slot). It does
// nothing when there is none.
func (s *Session) ResumeHeld() (*PutResult, error) {
	res := &PutResult{}
	st := loadPutState()
	if st == nil {
		return nil, nil
	}
	ok, err := s.attach(st, res)
	if !ok && err == nil {
		return nil, nil
	}
	return res, err
}

// runPut sends the stream of job id and waits for the console to commit it.
func (s *Session) runPut(src *bundleSrc, sent []PutFile, id uint32, res *PutResult) error {
	res.Total, res.StartedF, res.JobID = src.total, len(sent), id
	t0 := xnow()
	err := s.X.putStream(id, src, int(src.total), s.Hello.BulkBS, s.Hello.BulkRB, s.Bulk, &res.Stats, xtm{})
	if err != nil {
		var je *JobError
		switch {
		case xas(err, &je):
			savePutState(nil)
		case xis(err, errTimeout), xis(err, errFault):
			// the console may come back: keep the state, a rerun picks the job up
		default:
			s.X.JobEnd(id, xnow().Add(2*xsec))
			savePutState(nil)
		}
		return err
	}
	r, err := s.X.WaitJob(id, false, s.Bulk, s.Soon())
	res.Stats.Dur = xsince(t0)
	if err != nil {
		var je *JobError
		if xas(err, &je) {
			savePutState(nil)
		}
		return err
	}
	savePutState(nil)
	if int(r.V0) != len(sent) || int64(r.V1) != src.total {
		return xef("the console reports %d files / %d bytes written, expected %d / %d", r.V0, r.V1, len(sent), src.total)
	}
	res.Files = len(sent)
	for _, f := range sent {
		res.Stats.Bytes += f.Size
	}
	return nil
}

// putAlive: the console still holds put job id (queued or running).
func (s *Session) putAlive(id uint32) bool {
	r, err := s.X.callNamed("putsync", appendU32(nil, id), xnow().Add(s.Bulk.SyncWait))
	if err != nil {
		return false
	}
	p, err := check(r.Op, r)
	return err == nil && len(p) >= 20 && (le32(p, 8) == jobQueued || le32(p, 8) == jobRunning)
}

// ---- get

// GetFiles fetches remote files (names relative to D:\) into local paths given by dest. It
// batches the names into jobs that fit one request. With resume, a file whose local copy already
// has the console's size and crc is skipped.
func (s *Session) GetFiles(remotes xss, dest xmss, resume bool) (res *GetResult, err error) {
	defer catch(&err)
	res, todo := &GetResult{}, remotes
	if resume {
		todo = nil
		for _, r := range remotes {
			crc, size, e := s.Hash(r, s.Soon())
			if e != nil {
				bail("%s: %w", r, e)
			}
			if sz, c, e := crcFile(dest[r]); e == nil && sz == int64(size) && c == crc {
				res.Skipped = append(res.Skipped, r)
				continue
			}
			todo = append(todo, r)
		}
	}
	if s.Hello.BulkBS == 0 {
		bail("this console build (%q) did not report its bulk block size: it predates the bulk path", s.Hello.Tag)
	}
	for len(todo) > 0 {
		n, used := 0, 0
		for n < len(todo) && n < 64 && used+len(todo[n])+1 <= s.Bulk.MaxReqName {
			used += len(todo[n]) + 1
			n++
		}
		if n == 0 {
			bail("the name %q is too long for one request", todo[0])
		}
		tryOK(s.getBatch(todo[:n], dest, res))
		todo = todo[n:]
	}
	return
}

// GetResult is what a get did.
type GetResult struct {
	Files   xss // local paths written
	Skipped xss
	Stats   xferStats
}

func (s *Session) getBatch(names xss, dest xmss, res *GetResult) (err error) {
	defer catch(&err)
	t0, id := xnow(), jobID()
	tryOK(s.X.Submit(id, jobGet, uint32(len(names)), 0, names, s.Bulk, s.Soon()))
	r, e := s.X.WaitJob(id, true, s.Bulk, s.Soon())
	if e != nil {
		var je *JobError
		if xas(e, &je) && int(je.V0) < len(names) {
			bail("%s: %w", names[je.V0], e)
		}
		return e
	}
	total, nf := int(r.V0), int(r.V1)
	if nf != len(names) {
		bail("the console prepared %d files for %d names", nf, len(names))
	}
	want := xmss{}
	for _, n := range names {
		want[n] = dest[n]
	}
	sink := newBundleSink(func(remote string) (string, bool) { p, ok := want[remote]; return p, ok })
	var st xferStats
	if e := s.X.getStream(id, total, s.Hello.BulkBS, s.Bulk, sink.Write, &st, xtm{}); e != nil {
		sink.Abort()
		if !xis(e, errTimeout) {
			s.X.JobEnd(id, xnow().Add(2*xsec))
		}
		return e
	}
	if !sink.Done() {
		sink.Abort()
		bail("the stream ended without its END record")
	}
	st.Dur = xsince(t0)
	try(s.X.WaitJob(id, false, s.Bulk, s.Soon()))
	st.Bytes = sink.Bytes
	res.Files = append(res.Files, sink.Written...)
	res.Stats.add(&st)
	return
}

func (s *xferStats) add(o *xferStats) {
	s.Bytes += o.Bytes
	s.Dur += o.Dur
	s.Sent += o.Sent
	s.Resent += o.Resent
	s.Rounds += o.Rounds
	s.Lossy += o.Lossy
	s.Short += o.Short
	s.NotReady += o.NotReady
	if o.WMin != 0 {
		s.WMin = min(xor(s.WMin, o.WMin), o.WMin)
	}
	s.WMax, s.WEnd = max(s.WMax, o.WMax), o.WEnd
	if o.RTTN > 0 {
		if s.RTTN == 0 {
			s.RTTMin = o.RTTMin
		} else {
			s.RTTMin = min(s.RTTMin, o.RTTMin)
		}
		s.RTTMax = max(s.RTTMax, o.RTTMax)
		s.RTTSum += o.RTTSum
		s.RTTN += o.RTTN
	}
}

// ---- local trees

// localFiles expands a local file or folder into PutFiles under the remote name. A folder's
// contents go under remote/ (the folder's own name is not added).
func localFiles(local, remote string, isDir bool) ([]PutFile, error) {
	if !isDir {
		size, crc, err := crcFile(local)
		if err != nil {
			return nil, err
		}
		return []PutFile{{Local: local, Remote: remote, Size: size, CRC: crc}}, nil
	}
	var out []PutFile
	err := filepath.WalkDir(local, func(p string, d fs.DirEntry, err error) error {
		if err != nil {
			return err
		}
		if d.IsDir() {
			return nil
		}
		rel, err := filepath.Rel(local, p)
		if err != nil {
			return err
		}
		name := xts(rel)
		if remote != "" {
			name = remote + "/" + name
		}
		size, crc, err := crcFile(p)
		if err != nil {
			return err
		}
		out = append(out, PutFile{Local: p, Remote: name, Size: size, CRC: crc})
		return nil
	})
	sort.Slice(out, func(i, j int) bool { return out[i].Remote < out[j].Remote })
	return out, err
}

func (s *Session) rename(from, to string, isDir uint32, deadline xtm) error {
	if err := s.savesGuard(from, to); err != nil {
		return err
	}
	_, err := s.X.RunJob(jobRename, isDir, 0, xss{from, to}, s.Bulk, deadline)
	return err
}

// Rename moves a console file over another name (the console renames over an existing target,
// keeping the old one aside until the new one has the name).
func (s *Session) Rename(from, to string, deadline xtm) error {
	return s.rename(from, to, 0, deadline)
}
