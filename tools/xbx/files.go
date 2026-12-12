package main

import (
	"encoding/json"
	"errors"
	"fmt"
	"hash/crc32"
	"io/fs"
	"os"
	"path/filepath"
	"sort"
	"strings"
	"time"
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
	if ft == 0 {
		return ""
	}
	const epoch = 11644473600
	sec := int64(ft/10000000) - epoch
	if sec < 0 {
		return ""
	}
	return time.Unix(sec, 0).UTC().Format("2006-01-02 15:04:05")
}

// Ls lists one folder (every page). An empty path is the root.
func (s *Session) Ls(path string, deadline time.Time) ([]LsEntry, error) {
	var out []LsEntry
	skip := uint32(0)
	for {
		r, err := s.X.RunJob(jobLs, skip, 0, []string{path}, s.Bulk, deadline)
		if err != nil {
			return nil, err
		}
		d := r.Data
		for o := 0; o+20 <= len(d); {
			nl := int(le32(d, o+16))
			if o+20+nl > len(d) {
				break
			}
			e := LsEntry{Size: le32(d, o), Attr: le32(d, o+4), MTime: filetimeText(uint64(le32(d, o+12))<<32 | uint64(le32(d, o+8)))}
			e.Dir = e.Attr&0x10 != 0
			name := strings.TrimRight(string(d[o+20:o+20+nl]), "\x00")
			if path == "" || path == "." {
				e.Path = name
			} else {
				e.Path = path + "/" + name
			}
			out = append(out, e)
			o += 20 + (nl+3)&^3
		}
		skip += r.V0
		if r.V1 == 0 || r.V0 == 0 {
			return out, nil
		}
	}
}

// Walk lists path and everything under it (folders first, then their contents, sorted).
func (s *Session) Walk(path string, deadline time.Time) ([]LsEntry, error) {
	top, err := s.Ls(path, deadline)
	if err != nil {
		return nil, err
	}
	var out []LsEntry
	for _, e := range top {
		out = append(out, e)
		if e.Dir {
			sub, err := s.Walk(e.Path, deadline)
			if err != nil {
				return nil, err
			}
			out = append(out, sub...)
		}
	}
	sort.SliceStable(out, func(i, j int) bool { return out[i].Path < out[j].Path })
	return out, nil
}

// IsDir: path lists as a folder on the console (a file or a missing name does not).
func (s *Session) IsDir(path string, deadline time.Time) (bool, error) {
	_, err := s.Ls(path, deadline)
	var je *JobError
	if errors.As(err, &je) {
		return false, nil
	}
	return err == nil, err
}

// Hash gives the crc32 and size of a console file.
func (s *Session) Hash(path string, deadline time.Time) (crc, size uint32, err error) {
	r, err := s.X.RunJob(jobHash, 0, 0, []string{path}, s.Bulk, deadline)
	if err != nil {
		return 0, 0, err
	}
	return r.V0, r.V1, nil
}

// HashIf is Hash, but a file that is not there is (0, 0, false, nil).
func (s *Session) HashIf(path string, deadline time.Time) (crc, size uint32, ok bool, err error) {
	crc, size, err = s.Hash(path, deadline)
	var je *JobError
	if errors.As(err, &je) && je.notFound() {
		return 0, 0, false, nil
	}
	return crc, size, err == nil, err
}

// Df gives free and total bytes of the console's disk.
func (s *Session) Df(deadline time.Time) (free, total uint64, err error) {
	r, err := s.X.RunJob(jobDf, 0, 0, nil, s.Bulk, deadline)
	if err != nil {
		return 0, 0, err
	}
	if len(r.Data) < 8 {
		return 0, 0, errors.New("df result is too short")
	}
	return uint64(r.V1)<<32 | uint64(r.V0), uint64(le32(r.Data, 4))<<32 | uint64(le32(r.Data, 0)), nil
}

// Rm deletes a file or an empty folder.
func (s *Session) Rm(path string, dir bool, deadline time.Time) error {
	if err := s.savesGuard(path); err != nil { // #778: the one place every delete goes through (rm, sweep, put caps, wipes)
		return err
	}
	a0 := uint32(0)
	if dir {
		a0 = 1
	}
	_, err := s.X.RunJob(jobRm, a0, 0, []string{path}, s.Bulk, deadline)
	return err
}

// Copy copies a console file to another console name (checked by the console's crc).
func (s *Session) Copy(from, to string, deadline time.Time) (crc, size uint32, err error) {
	r, err := s.X.RunJob(jobCopy, 0, 0, []string{from, to}, s.Bulk, deadline)
	if err != nil {
		return 0, 0, err
	}
	return r.V0, r.V1, nil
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

func putStatePath() (string, error) {
	a, err := agentDir()
	if err != nil {
		return "", err
	}
	return filepath.Join(a, "xbx_put.json"), nil
}

func streamKey(files []PutFile) string {
	h := crc32.NewIEEE()
	for _, f := range files {
		fmt.Fprintf(h, "%s\x00%d\x00%08x\n", f.Remote, f.Size, f.CRC)
	}
	return fmt.Sprintf("%d:%08x", len(files), h.Sum32())
}

func loadPutState() *putState {
	p, err := putStatePath()
	if err != nil {
		return nil
	}
	b, err := os.ReadFile(p)
	if err != nil {
		return nil
	}
	var st putState
	if json.Unmarshal(b, &st) != nil {
		return nil
	}
	return &st
}

func savePutState(st *putState) {
	p, err := putStatePath()
	if err != nil {
		return
	}
	if st == nil {
		os.Remove(p)
		return
	}
	b, _ := json.Marshal(st)
	os.WriteFile(p, b, 0o644)
}

// PutResult is what a put did.
type PutResult struct {
	Files    int       // sent
	Skipped  []string  // already identical on the console (resume)
	Resumed  bool      // picked up a job the console still held
	Stats    xferStats // of the data transfer
	Total    int64     // stream bytes
	JobID    uint32
	StartedF int // files in the stream
}

// bootFile: a name the console boots from. A raw put to one of them is refused unless the caller
// says so (--boot-file); deploy and good set write them on purpose.
func bootFile(remote string) bool {
	switch strings.ToLower(remote) {
	case "dev.xbe", "good.xbe", "test.xbe", "rescue.xbe":
		return true
	}
	return false
}

// PutFiles sends files as one bundle. With resume, a file that the console already holds with
// the same size and crc is skipped, and a put job that an earlier, interrupted run left on the
// console is picked up where it stopped. The console writes each file as <name>.tmp and renames
// it over the name only when the crc holds: a refused upload leaves the old file.
func (s *Session) PutFiles(files []PutFile, resume bool) (*PutResult, error) {
	res := &PutResult{}
	full := streamKey(files)
	if resume {
		// 1. a put the console still holds (a one-job console: look before any other job is sent)
		if st := loadPutState(); st != nil && st.Full == full {
			if r, err := s.attach(st, res); r || err != nil {
				return res, err
			}
		}
		// 2. otherwise: what the console already holds is not sent again
		var todo []PutFile
		for _, f := range files {
			crc, size, ok, err := s.HashIf(f.Remote, s.Soon())
			if err != nil {
				return res, err
			}
			if ok && int64(size) == f.Size && crc == f.CRC {
				res.Skipped = append(res.Skipped, f.Remote)
				continue
			}
			todo = append(todo, f)
		}
		files = todo
	}
	if len(files) == 0 {
		return res, nil
	}
	if s.Hello.BulkBS == 0 || s.Hello.BulkRB == 0 {
		return res, fmt.Errorf("this console build (%q) did not report its bulk block size: it predates the bulk path", s.Hello.Tag)
	}
	src, err := newBundle(files)
	if err != nil {
		return res, err
	}
	defer src.Close()
	id := jobID()
	// the record first, then the submit: a death between them leaves a record of a job the console
	// never saw, which the next run finds dead and ignores; the other order could lose a live job
	st := &putState{Full: full, ID: id, Total: src.total, Taken: time.Now().Unix(), Files: files}
	savePutState(st)
	if err := s.X.Submit(id, jobPut, uint32(src.total), uint32(len(files)), nil, s.Bulk, s.Soon()); err != nil {
		savePutState(nil)
		return res, err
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
			return true, fmt.Errorf("the console held an interrupted put, but %s is not what it was (changed or gone): the job was ended; run the command again", f.Local)
		}
	}
	src, err := newBundle(st.Files)
	if err != nil || src.total != st.Total {
		if src != nil {
			src.Close()
		}
		s.X.JobEnd(st.ID, s.Soon())
		savePutState(nil)
		return true, fmt.Errorf("the held put cannot be rebuilt from the local files: the job was ended; run the command again")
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
	t0 := time.Now()
	err := s.X.putStream(id, src, int(src.total), s.Hello.BulkBS, s.Hello.BulkRB, s.Bulk, &res.Stats, time.Time{})
	if err != nil {
		var je *JobError
		switch {
		case errors.As(err, &je):
			savePutState(nil)
		case errors.Is(err, errTimeout), errors.Is(err, errFault):
			// the console may come back: keep the state, a rerun picks the job up
		default:
			s.X.JobEnd(id, time.Now().Add(2*time.Second))
			savePutState(nil)
		}
		return err
	}
	r, err := s.X.WaitJob(id, false, s.Bulk, s.Soon())
	res.Stats.Dur = time.Since(t0)
	if err != nil {
		var je *JobError
		if errors.As(err, &je) {
			savePutState(nil)
		}
		return err
	}
	savePutState(nil)
	if int(r.V0) != len(sent) || int64(r.V1) != src.total {
		return fmt.Errorf("the console reports %d files / %d bytes written, expected %d / %d", r.V0, r.V1, len(sent), src.total)
	}
	res.Files = len(sent)
	for _, f := range sent {
		res.Stats.Bytes += f.Size
	}
	return nil
}

// putAlive: the console still holds put job id (queued or running).
func (s *Session) putAlive(id uint32) bool {
	r, err := s.X.callNamed("putsync", le32b(id), time.Now().Add(s.Bulk.SyncWait))
	if err != nil {
		return false
	}
	p, err := check(r.Op, r)
	return err == nil && len(p) >= 20 && (le32(p, 8) == jobQueued || le32(p, 8) == jobRunning)
}

func le32b(v uint32) []byte { return []byte{byte(v), byte(v >> 8), byte(v >> 16), byte(v >> 24)} }

// ---- get

// GetFiles fetches remote files (names relative to D:\) into local paths given by dest. It
// batches the names into jobs that fit one request. With resume, a file whose local copy already
// has the console's size and crc is skipped.
func (s *Session) GetFiles(remotes []string, dest map[string]string, resume bool) (*GetResult, error) {
	res := &GetResult{}
	todo := remotes
	if resume {
		todo = nil
		for _, r := range remotes {
			crc, size, err := s.Hash(r, s.Soon())
			if err != nil {
				return res, fmt.Errorf("%s: %w", r, err)
			}
			if sz, c, err := crcFile(dest[r]); err == nil && sz == int64(size) && c == crc {
				res.Skipped = append(res.Skipped, r)
				continue
			}
			todo = append(todo, r)
		}
	}
	if s.Hello.BulkBS == 0 {
		return res, fmt.Errorf("this console build (%q) did not report its bulk block size: it predates the bulk path", s.Hello.Tag)
	}
	for len(todo) > 0 {
		n, used := 0, 0
		for n < len(todo) && n < 64 && used+len(todo[n])+1 <= s.Bulk.MaxReqName {
			used += len(todo[n]) + 1
			n++
		}
		if n == 0 {
			return res, fmt.Errorf("the name %q is too long for one request", todo[0])
		}
		if err := s.getBatch(todo[:n], dest, res); err != nil {
			return res, err
		}
		todo = todo[n:]
	}
	return res, nil
}

// GetResult is what a get did.
type GetResult struct {
	Files   []string // local paths written
	Skipped []string
	Stats   xferStats
}

func (s *Session) getBatch(names []string, dest map[string]string, res *GetResult) error {
	t0 := time.Now()
	id := jobID()
	if err := s.X.Submit(id, jobGet, uint32(len(names)), 0, names, s.Bulk, s.Soon()); err != nil {
		return err
	}
	r, err := s.X.WaitJob(id, true, s.Bulk, s.Soon())
	if err != nil {
		var je *JobError
		if errors.As(err, &je) && int(je.V0) < len(names) {
			return fmt.Errorf("%s: %w", names[je.V0], err)
		}
		return err
	}
	total, nf := int(r.V0), int(r.V1)
	if nf != len(names) {
		return fmt.Errorf("the console prepared %d files for %d names", nf, len(names))
	}
	want := map[string]string{}
	for _, n := range names {
		want[n] = dest[n]
	}
	sink := newBundleSink(func(remote string) (string, bool) { p, ok := want[remote]; return p, ok })
	var st xferStats
	if err := s.X.getStream(id, total, s.Hello.BulkBS, s.Bulk, sink.Write, &st, time.Time{}); err != nil {
		sink.Abort()
		if !errors.Is(err, errTimeout) {
			s.X.JobEnd(id, time.Now().Add(2*time.Second))
		}
		return err
	}
	if !sink.Done() {
		sink.Abort()
		return errors.New("the stream ended without its END record")
	}
	st.Dur = time.Since(t0)
	if _, err := s.X.WaitJob(id, false, s.Bulk, s.Soon()); err != nil {
		return err
	}
	st.Bytes = sink.Bytes
	res.Files = append(res.Files, sink.Written...)
	res.Stats.add(&st)
	return nil
}

// add folds the stats of one batch into a total.
func (s *xferStats) add(o *xferStats) {
	s.Bytes += o.Bytes
	s.Dur += o.Dur
	s.Sent += o.Sent
	s.Resent += o.Resent
	s.Rounds += o.Rounds
	s.Lossy += o.Lossy
	s.Short += o.Short
	s.NotReady += o.NotReady
	if o.WMin != 0 && (s.WMin == 0 || o.WMin < s.WMin) {
		s.WMin = o.WMin
	}
	if o.WMax > s.WMax {
		s.WMax = o.WMax
	}
	s.WEnd = o.WEnd
	if o.RTTN > 0 {
		if s.RTTN == 0 || o.RTTMin < s.RTTMin {
			s.RTTMin = o.RTTMin
		}
		if o.RTTMax > s.RTTMax {
			s.RTTMax = o.RTTMax
		}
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
		name := filepath.ToSlash(rel)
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

// Rename moves a console file over another name (the console renames over an existing target,
// keeping the old one aside until the new one has the name).
func (s *Session) Rename(from, to string, deadline time.Time) error {
	if err := s.savesGuard(from, to); err != nil {
		return err
	}
	_, err := s.X.RunJob(jobRename, 0, 0, []string{from, to}, s.Bulk, deadline)
	return err
}
