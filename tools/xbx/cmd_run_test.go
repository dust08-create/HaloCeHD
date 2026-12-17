package main

import (
	"encoding/json"
	"os"
	"path/filepath"
	"strings"
	"testing"
)

func TestRunTarget(t *testing.T) {
	t.Parallel()
	ok := map[string]string{
		"t764dev4.xbe":                     "h720dev/xbx/t764dev4.xbe",
		filepath.Join("builds", "dev.xbe"): "h720dev/xbx/dev.xbe",
		"DEV.XBE":                          "h720dev/xbx/DEV.XBE",
		strings.Repeat("a", 31) + ".xbe":   "h720dev/xbx/" + strings.Repeat("a", 31) + ".xbe",
	}
	for local, want := range ok {
		got, err := runTarget(local)
		if err != nil || got != want {
			t.Errorf("runTarget(%q) = %q, %v; want %q, nil", local, got, err, want)
		}
	}
	for _, local := range []string{
		"", ".xbe", "dev", "dev.xbe.bak", "notes.txt",
		filepath.Join("builds", "dev"),
		strings.Repeat("a", 32) + ".xbe",
	} {
		if got, err := runTarget(local); err == nil {
			t.Errorf("runTarget(%q) = %q, nil; want an error", local, got)
		}
	}
}

func TestRunXbeStagesAndRelaunches(t *testing.T) {
	e, pokes := relaunchEnv(t)
	e.nm("t52dev", rlSyms(map[string]uint32{"xl_tick": 0x1000}))
	e.nm("t52rel", rlSyms(map[string]uint32{"main_loop": 0x1000}))

	relLocal := locFile(t, "t52rel.xbe", []byte("release-xbe-bytes"))
	e.warns(2, "no-link|runs it anyway", "run", relLocal)
	if len(*pokes) != 0 {
		t.Fatalf("refused run sent pokes: %x", *pokes)
	}
	if _, ok := e.f.files["h720dev/xbx/t52rel.xbe"]; ok {
		t.Fatal("refused run uploaded the xbe")
	}

	devLocal := locFile(t, "t52dev.xbe", []byte("dev-xbe-bytes"))
	code, out, errs := e.run("--json", "run", devLocal)
	if code != 0 {
		t.Fatalf("run dev xbe: code=%d out=%q errs=%q", code, out, errs)
	}
	var got map[string]any
	if err := json.Unmarshal([]byte(out), &got); err != nil {
		t.Fatalf("json: %v (%q)", err, out)
	}
	if got["remote"] != "h720dev/xbx/t52dev.xbe" || got["put_files"] != float64(1) {
		t.Fatalf("unexpected run json: %+v", got)
	}
	if _, ok := e.f.files["h720dev/xbx/t52dev.xbe"]; !ok {
		t.Fatal("run did not stage h720dev/xbx/t52dev.xbe")
	}

	// --resume skips re-uploading the identical file and still relaunches
	code, out, errs = e.run("--json", "run", "--resume", devLocal)
	if code != 0 {
		t.Fatalf("run --resume: code=%d out=%q errs=%q", code, out, errs)
	}
	if err := json.Unmarshal([]byte(out), &got); err != nil {
		t.Fatalf("json: %v (%q)", err, out)
	}
	if got["put_files"] != float64(0) {
		t.Fatalf("expected put_files=0 on resume, got %+v", got)
	}
}

func TestShotOut(t *testing.T) {
	e, _ := newQEnv(t, "", "")
	// default path still lands inside XBX_SHOTS
	code, out, errs := e.run("--json", "shot")
	if code != 0 {
		t.Fatalf("default shot: %d %q %q", code, out, errs)
	}
	var res map[string]any
	if err := json.Unmarshal([]byte(out), &res); err != nil {
		t.Fatalf("json: %v", err)
	}
	defPath, _ := res["path"].(string)
	if !strings.HasPrefix(defPath, os.Getenv("XBX_SHOTS")) || !exists(defPath) {
		t.Fatalf("default shot path %q not in XBX_SHOTS %q", defPath, os.Getenv("XBX_SHOTS"))
	}

	// --out writes to exact path, creating parent directories
	custom := filepath.Join(t.TempDir(), "nested", "dir", "custom_shot.png")
	code, out, errs = e.run("--json", "shot", "--out", custom)
	if code != 0 {
		t.Fatalf("shot --out: %d %q %q", code, out, errs)
	}
	if err := json.Unmarshal([]byte(out), &res); err != nil {
		t.Fatalf("json: %v", err)
	}
	if res["path"] != custom || !exists(custom) {
		t.Fatalf("shot --out path=%v want %q (exists=%v)", res["path"], custom, exists(custom))
	}

	// --out to an existing directory is refused before touching the console
	dir := t.TempDir()
	e.warns(2, "directory", "shot", "--out", dir)
	// --out and --name together are refused
	e.warns(2, "together", "shot", "--out", custom, "--name", "foo")
}
