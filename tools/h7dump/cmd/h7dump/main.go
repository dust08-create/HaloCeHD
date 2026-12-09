// h7dump decodes a capture of the dw arena: h7dump [-last N] [-ring NAME] [-tsc N] FILE
// FILE comes from `xbx --ticket N ram --out FILE 0x84C00000 0x2A000` (the control block through the end of the rings).
package main

import (
	"flag"
	"fmt"
	"os"

	"halo720/tools/h7dump"
)

func main() {
	last := flag.Int("last", 0, "also print the newest N records of each ring (or of -ring)")
	ring := flag.String("ring", "", "only this ring: scope gpu wait crumb frame fop")
	tsc := flag.Float64("tsc", 1400, "TSC cycles per microsecond (the console's hello says: tsc 1400/us)")
	flag.Parse()
	if flag.NArg() != 1 {
		fmt.Fprintln(os.Stderr, "usage: h7dump [-last N] [-ring NAME] [-tsc N] FILE")
		os.Exit(2)
	}
	b, err := os.ReadFile(flag.Arg(0))
	if err != nil {
		fmt.Fprintln(os.Stderr, "h7dump:", err)
		os.Exit(1)
	}
	a, err := h7dump.Parse(b)
	if err != nil {
		fmt.Fprintln(os.Stderr, "h7dump:", err)
		os.Exit(1)
	}
	fmt.Print(a.Summary(*tsc))
	if *last <= 0 {
		return
	}
	for r := 0; r < h7dump.NRing; r++ {
		if *ring != "" && *ring != h7dump.RingNames[r] {
			continue
		}
		rec := a.Records(r)
		if len(rec) > *last {
			rec = rec[len(rec)-*last:]
		}
		fmt.Printf("-- %s (newest %d)\n", h7dump.RingNames[r], len(rec))
		for _, w := range rec {
			fmt.Println(h7dump.Format(r, w))
		}
	}
}
