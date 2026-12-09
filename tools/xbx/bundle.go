package main

import (
	"encoding/binary"
	"errors"
	"fmt"
	"hash/crc32"
	"io"
	"os"
	"path/filepath"
	"sort"
	"strings"
)

// The stream format of put and get (console side: xw.c). One stream serves a file and a bundle:
//
//	record = 16 B {'XLBF', u32 size, u16 nlen, u16 flags, u32 0} + name (nlen bytes, NUL padded to 4)
//	         + data (size) + pad to 4 + u32 crc32 of the data
//	END    = 16 B {'XLBE', u32 file count, 0, 0}
//
// Names are relative to the console's D:\ with '/' as separator. The console writes each file as
// <name>.tmp, checks its crc and only then renames it over <name>, so a bad upload leaves the old
// file where it was.

const (
	bundleMagicF = "XLBF"
	bundleMagicE = "XLBE"
	// What the console accepts as a name (xw_path): at most 110 bytes, parts of at most 42, none
	// empty or starting with a dot, printable ASCII without : * ? " < > |
	maxRemoteName  = 110
	maxNamePart    = 42
	maxStreamBytes = 0x7FFFF000
)

// checkRemoteName says why the console would refuse the name (before anything is sent).
func checkRemoteName(n string) error {
	if n == "" {
		return errors.New("empty name")
	}
	if len(n) > maxRemoteName {
		return fmt.Errorf("%q is %d bytes, the console takes at most %d", n, len(n), maxRemoteName)
	}
	if strings.HasPrefix(n, "/") || strings.HasSuffix(n, "/") || strings.Contains(n, "//") {
		return fmt.Errorf("%q: no empty path part (use a/b/c, relative to the console's D:\\)", n)
	}
	for _, part := range strings.Split(n, "/") {
		if len(part) > maxNamePart {
			return fmt.Errorf("%q: the part %q is over %d bytes", n, part, maxNamePart)
		}
		if part[0] == '.' {
			return fmt.Errorf("%q: a part may not start with a dot", n)
		}
	}
	for i := 0; i < len(n); i++ {
		c := n[i]
		if c < 0x20 || c > 0x7E || strings.IndexByte(`:*?"<>|\`, c) >= 0 {
			return fmt.Errorf("%q: character %q is not allowed on the console", n, c)
		}
	}
	return nil
}

// normRemote turns a user's remote path into the console's form: forward slashes, no leading "./"
// or "/", no trailing "/".
func normRemote(p string) string {
	p = strings.ReplaceAll(p, "\\", "/")
	p = strings.TrimPrefix(p, "D:/")
	p = strings.TrimPrefix(p, "d:/")
	for strings.HasPrefix(p, "./") {
		p = p[2:]
	}
	p = strings.Trim(p, "/")
	if p == "." {
		p = ""
	}
	return p
}

// PutFile is one file of an upload.
type PutFile struct {
	Local  string
	Remote string
	Size   int64
	CRC    uint32
}

// crcFile computes size and crc32 of a local file.
func crcFile(path string) (int64, uint32, error) {
	f, err := os.Open(path)
	if err != nil {
		return 0, 0, err
	}
	defer f.Close()
	h := crc32.NewIEEE()
	n, err := io.Copy(h, f)
	return n, h.Sum32(), err
}

// bundleSrc is the stream of a set of files, readable at any offset (a lost block is sent again).
type bundleSrc struct {
	segs  []bseg
	total int64
	files []PutFile
	// a read-ahead of the file under the cursor
	cf    *os.File
	cfIdx int
	cbuf  []byte
	coff  int64
}

type bseg struct {
	off, n int64
	mem    []byte // header / name / pad / crc bytes
	file   int    // index of the file whose data this is, if mem == nil
}

const bundleReadAhead = 256 << 10

func pad4(n int) int { return (4 - n&3) & 3 }

// newBundle lays out the stream; crc and size of each file must be filled in (crcFile).
func newBundle(files []PutFile) (*bundleSrc, error) {
	b := &bundleSrc{files: files, cfIdx: -1}
	add := func(m []byte) {
		if len(m) > 0 {
			b.segs = append(b.segs, bseg{off: b.total, n: int64(len(m)), mem: m})
			b.total += int64(len(m))
		}
	}
	for i, f := range files {
		if err := checkRemoteName(f.Remote); err != nil {
			return nil, err
		}
		if f.Size >= int64(maxStreamBytes) {
			return nil, fmt.Errorf("%s is %d bytes: the console takes a stream of less than 2 GiB", f.Local, f.Size)
		}
		h := make([]byte, 16, 16+len(f.Remote)+3)
		copy(h, bundleMagicF)
		binary.LittleEndian.PutUint32(h[4:], uint32(f.Size))
		binary.LittleEndian.PutUint16(h[8:], uint16(len(f.Remote)))
		h = append(h, f.Remote...)
		h = append(h, make([]byte, pad4(len(f.Remote)))...)
		add(h)
		if f.Size > 0 {
			b.segs = append(b.segs, bseg{off: b.total, n: f.Size, file: i})
			b.total += f.Size
		}
		tail := make([]byte, pad4(int(f.Size)), pad4(int(f.Size))+4)
		crc := f.CRC
		if faultCRC && i == 0 {
			crc ^= 0x1 // --fault crc: the console must refuse this stream
		}
		add(binary.LittleEndian.AppendUint32(tail, crc))
	}
	e := make([]byte, 16)
	copy(e, bundleMagicE)
	binary.LittleEndian.PutUint32(e[4:], uint32(len(files)))
	add(e)
	if b.total >= int64(maxStreamBytes) {
		return nil, fmt.Errorf("the stream is %d bytes: the console takes less than 2 GiB per put", b.total)
	}
	return b, nil
}

func (b *bundleSrc) Close() {
	if b.cf != nil {
		b.cf.Close()
		b.cf = nil
	}
}

// ReadAt implements io.ReaderAt over the stream.
func (b *bundleSrc) ReadAt(p []byte, off int64) (int, error) {
	n := 0
	for n < len(p) {
		pos := off + int64(n)
		if pos >= b.total {
			return n, io.EOF
		}
		i := sort.Search(len(b.segs), func(i int) bool { return b.segs[i].off+b.segs[i].n > pos })
		s := b.segs[i]
		in := pos - s.off
		take := int(min(int64(len(p)-n), s.n-in))
		if s.mem != nil {
			copy(p[n:], s.mem[in:in+int64(take)])
		} else if err := b.readFile(s.file, in, p[n:n+take]); err != nil {
			return n, err
		}
		n += take
	}
	return n, nil
}

func (b *bundleSrc) readFile(idx int, off int64, dst []byte) error {
	for len(dst) > 0 {
		if b.cfIdx != idx || off < b.coff || off >= b.coff+int64(len(b.cbuf)) {
			if b.cfIdx != idx {
				b.Close()
				f, err := os.Open(b.files[idx].Local)
				if err != nil {
					return err
				}
				b.cf, b.cfIdx = f, idx
			}
			want := min(int64(bundleReadAhead), b.files[idx].Size-off)
			if int64(cap(b.cbuf)) < want {
				b.cbuf = make([]byte, want)
			}
			b.cbuf = b.cbuf[:want]
			if _, err := b.cf.ReadAt(b.cbuf, off); err != nil && !(errors.Is(err, io.EOF) && int64(len(b.cbuf)) == want) {
				return fmt.Errorf("%s: %w (changed while sending?)", b.files[idx].Local, err)
			}
			b.coff = off
		}
		k := copy(dst, b.cbuf[off-b.coff:])
		dst, off = dst[k:], off+int64(k)
	}
	return nil
}

// ---- reading a stream (get)

// bundleSink consumes the bytes of a get stream in order: it checks every record's crc and writes
// each file under Root as <path>.xbxpart, renaming it over the final name once its crc holds.
type bundleSink struct {
	// Map turns a remote name into the local file path; nil refuses the record.
	Map func(remote string) (string, bool)

	phase   int // 0 header, 1 name, 2 data, 3 pad+crc, 4 end seen
	need    int
	buf     []byte
	size    int64
	nlen    int
	name    string
	local   string
	f       *os.File
	crc     uint32
	left    int64
	files   int
	Bytes   int64
	Written []string // local paths finished
}

func newBundleSink(m func(string) (string, bool)) *bundleSink {
	s := &bundleSink{Map: m}
	s.setPhase(0, 16)
	return s
}

func (s *bundleSink) setPhase(ph, need int) {
	s.phase, s.need = ph, need
	s.buf = s.buf[:0]
}

// Abort drops a half written file.
func (s *bundleSink) Abort() {
	if s.f != nil {
		name := s.f.Name()
		s.f.Close()
		os.Remove(name)
		s.f = nil
	}
}

// Done: the END record came and the file count matches.
func (s *bundleSink) Done() bool { return s.phase == 4 }

func (s *bundleSink) Write(p []byte) error {
	for len(p) > 0 {
		switch s.phase {
		case 4:
			return nil // the block's zero tail after END
		case 2:
			m := int(min(int64(len(p)), s.left))
			if _, err := s.f.Write(p[:m]); err != nil {
				return err
			}
			s.crc = crc32.Update(s.crc, crc32.IEEETable, p[:m])
			s.left -= int64(m)
			s.Bytes += int64(m)
			p = p[m:]
			if s.left == 0 {
				s.setPhase(3, pad4(int(s.size))+4)
			}
		default:
			m := min(len(p), s.need-len(s.buf))
			s.buf = append(s.buf, p[:m]...)
			p = p[m:]
			if len(s.buf) < s.need {
				continue
			}
			if err := s.step(); err != nil {
				return err
			}
		}
	}
	return nil
}

func (s *bundleSink) step() error {
	switch s.phase {
	case 0:
		switch string(s.buf[:4]) {
		case bundleMagicE:
			if int(le32(s.buf, 4)) != s.files {
				return fmt.Errorf("the stream ends after %d files but says %d", s.files, le32(s.buf, 4))
			}
			s.phase = 4
			return nil
		case bundleMagicF:
		default:
			return fmt.Errorf("bad record magic %q in the stream", s.buf[:4])
		}
		s.size, s.nlen = int64(le32(s.buf, 4)), int(le16(s.buf, 8))
		if s.nlen == 0 || s.nlen > 120 {
			return fmt.Errorf("bad name length %d in the stream", s.nlen)
		}
		s.setPhase(1, (s.nlen+3)&^3)
	case 1:
		s.name = string(s.buf[:s.nlen])
		local, ok := s.Map(s.name)
		if !ok {
			return fmt.Errorf("the console sent %q, which was not asked for", s.name)
		}
		if err := os.MkdirAll(filepath.Dir(local), 0o755); err != nil {
			return err
		}
		f, err := os.Create(local + ".xbxpart")
		if err != nil {
			return err
		}
		s.f, s.local, s.crc, s.left = f, local, 0, s.size
		if s.size > 0 {
			s.setPhase(2, 0)
		} else {
			s.setPhase(3, 4)
		}
	case 3:
		if want := le32(s.buf, len(s.buf)-4); want != s.crc {
			s.Abort()
			return fmt.Errorf("crc of %s differs (console %08x, received %08x): file dropped", s.name, want, s.crc)
		}
		part := s.f.Name()
		if err := s.f.Close(); err != nil {
			s.f = nil
			return err
		}
		s.f = nil
		if err := os.Rename(part, s.local); err != nil {
			return err
		}
		s.Written = append(s.Written, s.local)
		s.files++
		s.setPhase(0, 16)
	}
	return nil
}

// localJoin maps a remote relative name onto a local root, refusing anything that would leave it.
func localJoin(root, remote string) (string, bool) {
	if remote == "" || strings.Contains(remote, "..") || strings.HasPrefix(remote, "/") || strings.ContainsAny(remote, `\:`) {
		return "", false
	}
	return filepath.Join(root, filepath.FromSlash(remote)), true
}
