package main

import (
	"encoding/json"
	"fmt"
	"os"
	"path/filepath"
)

// The campaign level carousel (data/levels.tsv): it wraps and opens on the level last played from it.

func loadLevels() ([]string, error) {
	rows, err := loadDataTSV("levels.tsv")
	if err != nil {
		return nil, err
	}
	var out []string
	for _, r := range rows {
		out = append(out, r["level"])
	}
	return out, nil
}

func indexOf(l []string, v string) int {
	for i, x := range l {
		if x == v {
			return i
		}
	}
	return -1
}

// carouselPresses is the shortest way round the wrapping carousel: RIGHT presses or LEFT presses.
func carouselPresses(levels []string, from, to string) ([]string, error) {
	a, b := indexOf(levels, from), indexOf(levels, to)
	if a < 0 || b < 0 {
		return nil, fmt.Errorf("levels %q -> %q: both must be campaign levels (%v)", from, to, levels)
	}
	n := len(levels)
	d := (b - a + n) % n
	var out []string
	if d <= n/2 {
		for i := 0; i < d; i++ {
			out = append(out, "RIGHT")
		}
	} else {
		for i := 0; i < n-d; i++ {
			out = append(out, "LEFT")
		}
	}
	return out, nil
}

func menuLastPath() (string, error) {
	a, err := agentDir()
	if err != nil {
		return "", err
	}
	return filepath.Join(a, "menu_last.json"), nil
}

func readMenuLast() string {
	p, err := menuLastPath()
	if err != nil {
		return ""
	}
	b, err := os.ReadFile(p)
	if err != nil {
		return ""
	}
	var v struct{ Level string }
	json.Unmarshal(b, &v)
	return v.Level
}

func writeMenuLast(level string) {
	if p, err := menuLastPath(); err == nil {
		b, _ := json.Marshal(map[string]string{"level": level})
		os.WriteFile(p, b, 0o644)
	}
}

// staleStart works out where the carousel really opened, from the level the walk ended up in: it
// opened on the level that is `presses` away from got (RIGHT = +1, LEFT = -1). That level is what
// `--from` should have said. "" when got is not a carousel level.
func staleStart(levels []string, got string, presses []string) string {
	g := indexOf(levels, got)
	if g < 0 || len(levels) == 0 {
		return ""
	}
	d := 0
	for _, p := range presses {
		if p == "RIGHT" {
			d++
		} else if p == "LEFT" {
			d--
		}
	}
	n := len(levels)
	return levels[((g-d)%n+n)%n]
}
