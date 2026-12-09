package main

import (
	"fmt"
	"os"
	"path/filepath"
	"regexp"
	"sort"
	"strings"
)

// The scene library. A scene is Halo's own core save (0x345000 bytes of game state, #631): the
// .bin lives on the console (D:\scene_NAME.bin), the sidecar data/scenes.tsv has one row per scene:
// name, level, map, difficulty and a one-line note. Convention: scenes are named <level>_<zone or
// encounter> (a30_cliff, b30_beach, c20_library_2), so a later agent can jump straight to a zone.

// SceneRow is one row of data/scenes.tsv.
type SceneRow struct {
	Name, Level, Map, Diff, Note string
}

func scenesPath() (string, error) {
	d, err := dataDir()
	if err != nil {
		return "", err
	}
	return filepath.Join(d, "scenes.tsv"), nil
}

func loadScenes() ([]SceneRow, error) {
	rows, err := loadDataTSV("scenes.tsv")
	if err != nil {
		return nil, err
	}
	var out []SceneRow
	for i, r := range rows {
		if !sceneNameRe.MatchString(r["name"]) {
			return nil, fmt.Errorf("data/scenes.tsv row %d: bad scene name %q", i+1, r["name"])
		}
		out = append(out, SceneRow{r["name"], r["level"], r["map"], r["diff"], r["note"]})
	}
	return out, nil
}

var tabNL = regexp.MustCompile(`[\t\r\n]+`)

// saveScenes rewrites the sidecar (sorted by level, then name), LF endings.
func saveScenes(rows []SceneRow) error {
	p, err := scenesPath()
	if err != nil {
		return err
	}
	sort.SliceStable(rows, func(i, j int) bool {
		if rows[i].Level != rows[j].Level {
			return rows[i].Level < rows[j].Level
		}
		return rows[i].Name < rows[j].Name
	})
	var b strings.Builder
	b.WriteString("name\tlevel\tmap\tdiff\tnote\n")
	b.WriteString("# One row per saved scene (the .bin is on the console, D:\\scene_NAME.bin; never in the repo). Names: <level>_<zone or encounter>, e.g. a30_cliff. xbx scene save adds a row.\n")
	for _, r := range rows {
		fmt.Fprintf(&b, "%s\t%s\t%s\t%s\t%s\n", r.Name, r.Level, r.Map, r.Diff, tabNL.ReplaceAllString(r.Note, " "))
	}
	tmp := p + ".tmp"
	if err := os.WriteFile(tmp, []byte(b.String()), 0o644); err != nil {
		return err
	}
	return os.Rename(tmp, p)
}

func findScene(rows []SceneRow, name string) (SceneRow, bool) {
	for _, r := range rows {
		if r.Name == name {
			return r, true
		}
	}
	return SceneRow{}, false
}

// levelFromSceneName reads the level out of the convention: the part before the first underscore
// when it looks like a level name (a30, b30, c20).
func levelFromSceneName(name string) string {
	l, _, ok := strings.Cut(name, "_")
	if ok && levelRe.MatchString(l) && len(l) <= 4 {
		return l
	}
	return ""
}

// upsertScene replaces the row of the same name or adds one.
func upsertScene(rows []SceneRow, r SceneRow) []SceneRow {
	for i := range rows {
		if rows[i].Name == r.Name {
			rows[i] = r
			return rows
		}
	}
	return append(rows, r)
}
