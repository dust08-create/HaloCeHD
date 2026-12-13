package main

import (
	"bytes"
	"errors"
	"flag"
	"fmt"
	"os"
	"strings"
	"time"
)

const fatSumPerJob = 290 // blocks one console job returns (its result holds 293 words after the 7-word header)

func init() {
	register(&Cmd{
		Name:    "fatsum",
		Short:   "FAT checksums of the game partition; compare two files",
		Summary: "checksums of the game partition's FAT region (read only, through the partition device), and a compare that names the FAT entries that changed",
		Usage:   "xbx --ticket N fatsum --out FILE | xbx fatsum --compare A B",
		Help: `
--out FILE reads the partition the game folder D: is on (N from the D: link, \Device\Harddisk0\PartitionN, opened
for reading only) and writes FILE: the geometry, the crc32 of the 4096-byte boot sector and one crc32 per 64 KB of the
region boot sector + FAT (about 250 MB at 16 KB clusters on a big drive: some 3,800 lines). The console reads it all
(a few seconds to a minute); nothing is written to the console's disk. Take one before and one after a test, with the
game idle (a running save would show as change).

--compare A B reads two such files (no console, no seat) and prints whether the boot sector changed and which FAT entry
ranges (cluster numbers, at 64 KB granularity) differ. Block 0 holds the boot sector and the first FAT entries, so it
shows as changed when the boot sector did. Exit 0 identical, 1 different or unreadable.

If a title cannot open the partition device on a kernel (ours or the host kernel), the console answers with the status of
the open and this command says so and stops: the command is then not usable on that kernel.

Arguments:
  --out FILE     write the checksums here
  --compare A B  compare two files (give A as the flag value and B as the one argument)

Example:
  xbx --ticket 780 fatsum --out before.fat
  xbx --ticket 780 fatsum --out after.fat
  xbx fatsum --compare before.fat after.fat

Exit codes: 0 done / identical; 1 the console failed (open refused, FAT not as expected) or the files differ; 2 refused (usage, no seat); 3 console down.`,
		Setup: func(fs *flag.FlagSet) func(*Ctx, []string) int {
			out := fs.String("out", "", "write the checksums to FILE")
			cmp := fs.String("compare", "", "compare this file with the one argument")
			bind := fs.String("bind", "", "PC adapter address")
			return func(c *Ctx, pos []string) int {
				if *cmp != "" {
					if *out != "" || len(pos) != 1 {
						return c.Refuse("usage", "fatsum --compare A B: the first file is the flag value, the second the one argument", nil)
					}
					return fatCompare(c, *cmp, pos[0])
				}
				if *out == "" || len(pos) != 0 {
					return c.Refuse("usage", "give --out FILE or --compare A B; see: xbx fatsum --help", nil)
				}
				s, rc := c.Open(*bind)
				if s == nil {
					return rc
				}
				defer s.Close()
				f := &fatSum{}
				for first := 0; ; {
					r, err := s.X.RunJob(jobFatSum, uint32(first), fatSumPerJob, nil, s.Bulk, time.Now().Add(2*time.Minute))
					var je *JobError
					if errors.As(err, &je) {
						return c.Fail(fatFailText(je))
					}
					if err != nil {
						return c.Fatal(s, err)
					}
					d := r.Data
					if len(d) < 28 {
						return c.Fail("the console's fatsum answer is too short")
					}
					if first == 0 {
						f.BootCRC = le32(d, 0)
						f.RegionBytes, f.ClusterBytes, f.Clusters = int(le32(d, 4)), int(le32(d, 8)), int(le32(d, 12))
						f.EntryBytes, f.Partition = int(le32(d, 16)), int(le32(d, 20))
					} else if int(le32(d, 4)) != f.RegionBytes || le32(d, 0) != f.BootCRC {
						return c.Fail("the FAT region changed while it was being read (a write on the console): run it again with the game idle")
					}
					total := int(le32(d, 24))
					got := int(r.V0)
					if got == 0 || 28+4*got > len(d) {
						return c.Fail(fmt.Sprintf("the console returned %d blocks at block %d of %d", got, first, total))
					}
					for i := 0; i < got; i++ {
						f.CRC = append(f.CRC, le32(d, 28+4*i))
					}
					first += got
					if first >= total {
						break
					}
				}
				var b bytes.Buffer
				f.write(&b)
				if err := os.WriteFile(*out, b.Bytes(), 0o644); err != nil {
					return c.Fail(err.Error())
				}
				c.Detail = *out
				c.Emit(map[string]any{"ok": true, "file": *out, "partition": f.Partition, "cluster_bytes": f.ClusterBytes, "clusters": f.Clusters,
					"entry_bytes": f.EntryBytes, "region_bytes": f.RegionBytes, "blocks": len(f.CRC), "boot_crc": fmt.Sprintf("%08x", f.BootCRC)},
					fmt.Sprintf("wrote %s: partition %d, %d clusters of %d bytes, %d-byte FAT entries, region %d bytes in %d blocks, boot sector crc32 %08x\n",
						*out, f.Partition, f.Clusters, f.ClusterBytes, f.EntryBytes, f.RegionBytes, len(f.CRC), f.BootCRC))
				return ExitOK
			}
		},
	})
}

func fatFailText(je *JobError) string {
	switch je.Status {
	case stFsPart:
		return "fatsum: the D: link names no partition number; the command cannot be used here"
	case stFsFat:
		return "fatsum: the partition does not look like FATX with the FAT where expected (no FATX magic or no media entry); nothing was written"
	case 0xC0000034, 0xC000003A:
		return fmt.Sprintf("fatsum: the partition device was not found (%s): the device name the console built does not exist (a wrong partition number or name), which says nothing about what a title may read", stText(je.Status))
	case 0xC0000022, 0xC0000043, 0xC00000BB, 0xC0000010, 0xC0000008, 0xC0000024, 0xC0000005:
		return fmt.Sprintf("fatsum: this title could not open or read the partition device on this kernel: %s. The command is not usable on this kernel", stText(je.Status))
	}
	return fmt.Sprintf("fatsum: the console failed the job: %s (the status of the failing call; it is not known whether this is the open of the partition device)", stText(je.Status))
}

func fatCompare(c *Ctx, a, b string) int {
	rd := func(p string) (*fatSum, error) {
		raw, err := os.ReadFile(p)
		if err != nil {
			return nil, err
		}
		f, err := parseFatSum(bytes.NewReader(raw))
		if err != nil {
			return nil, fmt.Errorf("%s: %w", p, err)
		}
		return f, nil
	}
	fa, err := rd(a)
	if err != nil {
		return c.Fail(err.Error())
	}
	fb, err := rd(b)
	if err != nil {
		return c.Fail(err.Error())
	}
	boot, ranges, err := diffFatSum(fa, fb)
	if err != nil {
		return c.Fail(err.Error())
	}
	var sb strings.Builder
	if !boot && len(ranges) == 0 {
		sb.WriteString("identical: boot sector and FAT checksums are the same\n")
	} else {
		if boot {
			sb.WriteString("boot sector: CHANGED\n")
		} else {
			sb.WriteString("boot sector: same\n")
		}
		n := 0
		for _, r := range ranges {
			fmt.Fprintf(&sb, "FAT entries %d .. %d changed (blocks %d .. %d, %d of 64 KB)\n", r.FirstEntry, r.LastEntry, r.FirstBlock, r.LastBlock, r.LastBlock-r.FirstBlock+1)
			n += r.LastBlock - r.FirstBlock + 1
		}
		fmt.Fprintf(&sb, "%d of %d blocks differ (entries are cluster numbers; the granularity is 64 KB = %d entries)\n", n, len(fa.CRC), fatBlock/fa.EntryBytes)
	}
	same := !boot && len(ranges) == 0
	c.Emit(map[string]any{"ok": same, "boot_changed": boot, "ranges": ranges}, sb.String())
	if same {
		return ExitOK
	}
	return ExitFailed
}
