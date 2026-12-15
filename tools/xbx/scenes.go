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
// .bin lives on the console (D:\h720dev\scenes\NAME.bin). Two sidecars list the scenes, one row each (name,
// level, map, difficulty, one-line note): data/scenes.tsv (tracked: the shared library, edited by
// the PM in a ticket) and agent/scenes.local.tsv (local and untracked: what `scene save` writes, so
// saving never dirties the checkout). The two are merged when read; a local row of the same name
// wins. Convention: scenes are named <level>_<zone or encounter> (a30_cliff, b30_beach,
// c20_library_2), so a later agent can jump straight to a zone.

// SceneRow is one row of a scenes sidecar.
type SceneRow struct {
	Name, Level, Map, Diff, Note string
}

func sceneRows(rows []map[string]string, where string) ([]SceneRow, error) {
	var out []SceneRow
	for i, r := range rows {
		if !sceneNameRe.MatchString(r["name"]) {
			return nil, fmt.Errorf("%s row %d: bad scene name %q", where, i+1, r["name"])
		}
		out = append(out, SceneRow{r["name"], r["level"], r["map"], r["diff"], r["note"]})
	}
	return out, nil
}

func localScenesPath() (string, error) {
	a, err := agentDir()
	if err != nil {
		return "", err
	}
	return filepath.Join(a, "scenes.local.tsv"), nil
}

// loadLocalScenes reads agent/scenes.local.tsv (none yet is not an error).
func loadLocalScenes() ([]SceneRow, error) {
	p, err := localScenesPath()
	if err != nil {
		return nil, err
	}
	rows, err := readTSVFile(p)
	if os.IsNotExist(err) {
		return nil, nil
	}
	if err != nil {
		return nil, err
	}
	return sceneRows(rows, "agent/scenes.local.tsv")
}

// loadScenes is the library: the tracked data/scenes.tsv merged with agent/scenes.local.tsv.
func loadScenes() ([]SceneRow, error) {
	rows, err := loadDataTSV("scenes.tsv")
	if err != nil {
		return nil, err
	}
	out, err := sceneRows(rows, "data/scenes.tsv")
	if err != nil {
		return nil, err
	}
	local, err := loadLocalScenes()
	if err != nil {
		return nil, err
	}
	for _, r := range local {
		out = upsertScene(out, r)
	}
	return out, nil
}

var tabNL = regexp.MustCompile(`[\t\r\n]+`)

// saveLocalScenes rewrites agent/scenes.local.tsv (sorted by level, then name), LF endings.
func saveLocalScenes(rows []SceneRow) error {
	p, err := localScenesPath()
	if err != nil {
		return err
	}
	if err := os.MkdirAll(filepath.Dir(p), 0o755); err != nil {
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
	b.WriteString("# Local, untracked: the scenes this machine's agents saved (xbx scene save). The shared library is tools/xbx/data/scenes.tsv.\n")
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

// resolveScene validates a scene name and resolves its level and difficulty from rows, flags, or name prefix.
func resolveScene(rows []SceneRow, name, mp, diff string) (level string, d uint32, code, msg string) {
	row, known := findScene(rows, name)
	level = row.Level
	if mp != "" {
		var err error
		if level, err = levelOf(mp); err != nil {
			return "", 0, "bad-map", err.Error()
		}
	}
	if level == "" {
		level = levelFromSceneName(name)
	}
	if level == "" {
		return "", 0, "no-level", fmt.Sprintf("scene %q has no row and its name does not start with a level: give --map LEVEL", name)
	}
	ds := diff
	if ds == "" && known {
		ds = row.Diff
	}
	var err error
	if d, err = diffOf(ds); err != nil {
		return "", 0, "bad-diff", err.Error()
	}
	if !sceneNameRe.MatchString(name) {
		return "", 0, "bad-name", fmt.Sprintf("scene name %q: want 1 to 32 characters of A-Z a-z 0-9 _ -", name)
	}
	return level, d, "", ""
}
