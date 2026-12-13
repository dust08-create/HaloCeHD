package main

import (
	"bufio"
	"bytes"
	"errors"
	"fmt"
	"io"
	"sort"
	"strconv"
	"strings"
)

// #780: the console's file-system test (src/dev/xl/xf.c, job 10) and the FAT checksum job (job 11).
// This file is the PC half: the scratch-root rule, the decoding of the step records and the FAT checksum files.

const (
	jobFsTest = 10
	jobFatSum = 11

	stFsStep  = 0x4C // job result: a step failed (the records say which)
	stFsPart  = 0x4D // no partition number in the D: link
	stFsFat   = 0x4E // the FAT is not laid out as expected
	fsMaxRoot = 80
)

// fsTestRoot checks a scratch folder name the way the console does (xf_root): only below h720dev/xbx/ of the game
// folder, or Z:/h720fs/ (the level 1 rehearsal), one to three parts, each 1 to 38 characters of 0x20..0x7E without
// : * ? " < > |, none starting with a dot. Anything else (saves, default.xbe, C, E, the game folder itself) is
// refused. The result is the name as the console takes it ('/' separated).
func fsTestRoot(p string) (string, error) {
	n := strings.ReplaceAll(p, "\\", "/")
	if n == "" || len(n) > fsMaxRoot {
		return "", fmt.Errorf("scratch folder %q: empty or over %d characters", p, fsMaxRoot)
	}
	var body string
	switch {
	case len(n) > 12 && strings.EqualFold(n[:12], "h720dev/xbx/"):
		body = n[12:]
	case len(n) > 10 && strings.EqualFold(n[:10], "z:/h720fs/"):
		body = n[10:]
	default:
		return "", fmt.Errorf("scratch folder %q: only below h720dev/xbx/ of the game folder or Z:/h720fs/ is allowed", p)
	}
	parts := strings.Split(body, "/")
	if len(parts) > 3 {
		return "", fmt.Errorf("scratch folder %q: at most three parts below the fixed folder", p)
	}
	for _, part := range parts {
		if part == "" {
			return "", fmt.Errorf("scratch folder %q: an empty part", p)
		}
		if len(part) > 38 {
			return "", fmt.Errorf("scratch folder %q: the part %q is over 38 characters", p, part)
		}
		if part[0] == '.' {
			return "", fmt.Errorf("scratch folder %q: a part may not start with a dot", p)
		}
		for i := 0; i < len(part); i++ {
			if c := part[i]; c < 0x20 || c > 0x7E || strings.IndexByte(`:*?"<>|`, c) >= 0 {
				return "", fmt.Errorf("scratch folder %q: character %q is not allowed", p, c)
			}
		}
	}
	return n, nil
}

// fsZRoot: the root is on Z: (checked by the console's own drive letter, not usable with xbx get / rm).
func fsZRoot(n string) bool { return len(n) >= 2 && (n[0] == 'z' || n[0] == 'Z') && n[1] == ':' }

// The step records (16 bytes: u16 step, u16 kind, u32 nt, u32 ms, u32 det).
type fsRec struct {
	Step int    `json:"step"`
	Kind int    `json:"kind"`
	NT   uint32 `json:"status"`
	MS   uint32 `json:"ms"`
	Det  uint32 `json:"detail"`
}

// fsTrailName is the NUL-terminated name after the 16-byte records (the foreign name a clean-up stopped at).
func fsTrailName(d []byte) string {
	t := d[len(d)/16*16:]
	if i := bytes.IndexByte(t, 0); i >= 0 {
		t = t[:i]
	}
	return string(t)
}

func decodeFsRecs(d []byte) []fsRec {
	var out []fsRec
	for o := 0; o+16 <= len(d); o += 16 {
		out = append(out, fsRec{Step: int(d[o]) | int(d[o+1])<<8, Kind: int(d[o+2]) | int(d[o+3])<<8,
			NT: le32(d, o+4), MS: le32(d, o+8), Det: le32(d, o+12)})
	}
	return out
}

var fsStepNames = map[int]string{
	1: "create folders and an empty file", 2: "write 5,000 bytes, read back", 3: "append 40,000 bytes",
	4: "overwrite across a cluster border", 5: "truncate to a cluster, to 0, rewrite", 6: "rename in place",
	7: "replace-rename", 8: "file move to another folder", 9: "folder rename in place",
	10: "folder move to another parent", 11: "directory growth, delete", 12: "keep two files",
	13: "delete all", 14: "clean up a stopped run",
}

// fsKindText says what a record's kind means; ok is true for a pass (0), a skip (9) and the info records (8, 10).
func fsKindText(r fsRec) (text string, ok bool) {
	switch r.Kind {
	case 0:
		return "ok", true
	case 1:
		return fmt.Sprintf("FAIL: a call returned %s (call %d of the step)", stText(r.NT), r.Det), false
	case 2:
		return fmt.Sprintf("FAIL: size is %d, not what was written", r.Det), false
	case 3:
		return fmt.Sprintf("FAIL: the bytes differ from the pattern, first at offset %d", r.Det), false
	case 4:
		return fmt.Sprintf("FAIL: the folder listing is wrong (%s, %d entries)", fsListWhy(r.Det&0xFF), r.Det>>8), false
	case 5:
		if r.Det == 1 {
			return "FAIL: the create had to be refused but it worked; the folder it made was removed again (parent folders it may have made stay)", false
		}
		return "FAIL: the create had to be refused but it worked, and the folder could not be removed again: it is there now and empty (xbx rm -d, or --cleanup needs its marker, which this mode does not write)", false
	case 6:
		return fmt.Sprintf("FAIL: the create was refused (%s) but the folder appeared", stText(r.NT)), false
	case 7:
		return "FAIL: the scratch folder already exists (give another name, or --cleanup first)", false
	case 8:
		return "kept", true
	case 9:
		return "skipped (cluster too large for the growth step)", true
	case 10:
		return "info", true
	case 11:
		return fmt.Sprintf("REFUSED: the clean-up stopped, nothing more was deleted (seed in the marker, if any: %d)", r.Det), false
	}
	return fmt.Sprintf("FAIL: unknown record kind %d", r.Kind), false
}

func fsListWhy(code uint32) string {
	switch code {
	case 1:
		return "wrong count"
	case 2:
		return "an expected name is missing"
	case 3:
		return "a name has the wrong size or kind"
	case 0xFF:
		return "too many entries"
	}
	return fmt.Sprintf("code %d", code)
}

// ---- FAT checksum files

const fatBlock = 65536

// fatSum is the checksum record of a partition's FAT region (boot sector 4096 bytes, then the FAT), crc32 per 64 KB.
type fatSum struct {
	Partition, ClusterBytes, Clusters, EntryBytes, RegionBytes int
	BootCRC                                                    uint32
	CRC                                                        []uint32
}

func (f *fatSum) write(w io.Writer) {
	fmt.Fprintf(w, "xbx-fatsum 1\npartition %d\ncluster_bytes %d\nclusters %d\nentry_bytes %d\nregion_bytes %d\nblock_bytes %d\nboot_crc %08x\nblocks %d\n",
		f.Partition, f.ClusterBytes, f.Clusters, f.EntryBytes, f.RegionBytes, fatBlock, f.BootCRC, len(f.CRC))
	for _, c := range f.CRC {
		fmt.Fprintf(w, "%08x\n", c)
	}
}

func parseFatSum(r io.Reader) (*fatSum, error) {
	sc := bufio.NewScanner(r)
	f := &fatSum{}
	if !sc.Scan() || strings.TrimSpace(sc.Text()) != "xbx-fatsum 1" {
		return nil, errors.New("not an xbx fatsum file (first line must be \"xbx-fatsum 1\")")
	}
	blocks := -1
	for sc.Scan() {
		line := strings.TrimSpace(sc.Text())
		if blocks >= 0 { // the crc lines
			v, err := strconv.ParseUint(line, 16, 32)
			if err != nil {
				return nil, fmt.Errorf("bad crc line %q", line)
			}
			f.CRC = append(f.CRC, uint32(v))
			continue
		}
		k, v, _ := strings.Cut(line, " ")
		n, _ := strconv.ParseInt(v, 10, 64)
		switch k {
		case "partition":
			f.Partition = int(n)
		case "cluster_bytes":
			f.ClusterBytes = int(n)
		case "clusters":
			f.Clusters = int(n)
		case "entry_bytes":
			f.EntryBytes = int(n)
		case "region_bytes":
			f.RegionBytes = int(n)
		case "block_bytes":
			if n != fatBlock {
				return nil, fmt.Errorf("block_bytes %d: this xbx knows %d", n, fatBlock)
			}
		case "boot_crc":
			u, err := strconv.ParseUint(v, 16, 32)
			if err != nil {
				return nil, fmt.Errorf("bad boot_crc %q", v)
			}
			f.BootCRC = uint32(u)
		case "blocks":
			blocks = int(n)
		default:
			return nil, fmt.Errorf("unknown line %q", line)
		}
	}
	if blocks < 0 || len(f.CRC) != blocks || f.EntryBytes == 0 || f.RegionBytes == 0 || (f.RegionBytes+fatBlock-1)/fatBlock != blocks {
		return nil, errors.New("the fatsum file is incomplete")
	}
	return f, nil
}

// fatRange is a run of changed 64 KB blocks and the FAT entries (cluster numbers) they hold.
type fatRange struct {
	FirstBlock int   `json:"first_block"`
	LastBlock  int   `json:"last_block"`
	FirstEntry int64 `json:"first_entry"`
	LastEntry  int64 `json:"last_entry"`
}

// diffFatSum compares two checksum files of the same partition. boot: the 4096-byte boot sector changed.
// Block 0 holds the boot sector and the first FAT entries, so it shows as changed when the boot sector did.
func diffFatSum(a, b *fatSum) (boot bool, ranges []fatRange, err error) {
	if a.Partition != b.Partition || a.ClusterBytes != b.ClusterBytes || a.Clusters != b.Clusters || a.EntryBytes != b.EntryBytes || a.RegionBytes != b.RegionBytes {
		return false, nil, fmt.Errorf("the two files describe different volumes (partition %d/%d, cluster bytes %d/%d, clusters %d/%d)",
			a.Partition, b.Partition, a.ClusterBytes, b.ClusterBytes, a.Clusters, b.Clusters)
	}
	boot = a.BootCRC != b.BootCRC
	for i := range a.CRC {
		if a.CRC[i] == b.CRC[i] {
			continue
		}
		lo := int64(i) * fatBlock
		hi := lo + fatBlock
		if hi > int64(a.RegionBytes) {
			hi = int64(a.RegionBytes)
		}
		if lo < 0x1000 {
			lo = 0x1000
		}
		fe, le := (lo-0x1000)/int64(a.EntryBytes), (hi-0x1000)/int64(a.EntryBytes)-1
		if n := len(ranges); n > 0 && ranges[n-1].LastBlock == i-1 {
			ranges[n-1].LastBlock, ranges[n-1].LastEntry = i, le
			continue
		}
		ranges = append(ranges, fatRange{FirstBlock: i, LastBlock: i, FirstEntry: fe, LastEntry: le})
	}
	sort.Slice(ranges, func(i, j int) bool { return ranges[i].FirstBlock < ranges[j].FirstBlock })
	return boot, ranges, nil
}
