package hosttest

import (
	"bytes"
	"compress/flate"
	"io"
	"os"
	"path/filepath"
	"regexp"
	"strconv"
	"strings"
	"testing"
)

// #55 pay-for: the MOD OPTIONS help text is one raw-DEFLATE blob in src/ui_opts.c (ui_help_z), inflated at menu inject by the
// stock zlib. This list is the canonical text, in blob order (67 release strings plus H_ST3, the TELEM/PLAYTEST stats level,
// packed in every flavour). To change a string: edit it here, then regenerate ui_help_z and the H_* offsets in src/ui_opts.c
// from this list (strings NUL-terminated, concatenated, raw DEFLATE level 9 with windowBits -12) and update UI_HELP_LEN.
// This test inflates the shipped blob and asserts all 68 strings byte-for-byte at their shipped offsets.

var uiHelpText = []struct{ name, text string }{
	{"H_LK0", "Halo HD mod settings."},
	{"H_LK1", "Resolution and dynamic resolution for the main\r\nmenu, campaign and multiplayer."},
	{"H_LK2", "Anti-aliasing and texture filtering\r\n(adaptive or static anisotropic filtering)."},
	{"H_LK3", "Target frame rate and v-sync for the main menu,\r\ncampaign and multiplayer."},
	{"H_LK4", "Adaptive quality, stats overlay, screenshot\r\nbuttons, disk speed."},
	{"H_LK5", "Dynamic resolution for the main menu, campaign and\r\nmultiplayer, and its highest and lowest resolution."},
	{"H_LK6", "Copy stock Halo saves into this game folder."},
	{"H_LK7", "OVERWRITES HALO CE HD SAVES.\r\nPress A to confirm and import from selected drive."},
	{"H_DY0", "Fixed resolution (the RESOLUTION setting for\r\nthis mode)."},
	{"H_DY1", "3D resolution scales down cleanly to hold the\r\nFRAME RATE. HUD stays crisp at native resolution."},
	{"H_DX0", "Highest 3D resolution (720p output; HUD/UI\r\nalways at 720p)."},
	{"H_DN0", "Lowest 3D resolution it may drop to."},
	{"H_FP0", "30 FPS target (original cap). Slow frames are\r\npaced evenly; objects drawn between game ticks."},
	{"H_FP1", "60 FPS target: motion drawn between the 30 Hz\r\ngame ticks (no extra lag). Lower res helps."},
	{"H_VS1", "V-sync on: frames flip on the TV refresh.\r\nNo tearing."},
	{"H_VS2", "Adaptive: v-sync, but a late frame is shown\r\nright away (one tear) instead of a refresh later."},
	{"H_VS3", "Soft: v-sync; a frame that is just late flips at\r\nonce (tear in the top 10%, mostly offscreen)."},
	{"H_RN2", "Main menu at 854x480 widescreen,\r\nscaled up to a 720p signal."},
	{"H_RN3", "Main menu at 1280x720 widescreen."},
	{"H_RN4", "Main menu at 1920x1080 interlaced. Your TV must\r\nsupport 1080i (dashboard setting is overridden)."},
	{"H_RN5", "Main menu at 1920x540 field-rendered 1080i 60Hz.\r\nRequires 60 FPS; turn on dynamic/adaptive opts."},
	{"H_RS2", "Campaign 3D at 854x480 scaled to 720p, HUD and\r\ntext sharp at 720p. Faster than 720P."},
	{"H_RS3", "Campaign at 1280x720 widescreen,\r\nwith a pillarboxed HUD."},
	{"H_RS4", "Campaign at 1920x1080 interlaced. Your TV must\r\nsupport 1080i (dashboard setting is overridden)."},
	{"H_RS5", "Campaign at 1920x540 field-rendered 1080i 60Hz.\r\nRequires 60 FPS; turn on dynamic/adaptive opts."},
	{"H_RM2", "Multiplayer at 854x480 widescreen, scaled up\r\nto 720p. Good for split screen performance."},
	{"H_RM3", "Multiplayer at 1280x720 widescreen,\r\nwith a pillarboxed HUD."},
	{"H_RM4", "Multiplayer at 1920x1080 interlaced. Your TV must\r\nsupport 1080i (dashboard setting is overridden)."},
	{"H_RM5", "MP at 1920x540 field-rendered 1080i 60Hz.\r\nRequires 60 FPS; turn on dynamic/adaptive opts."},
	{"H_AA0", "No hardware anti-aliasing."},
	{"H_AA1", "2x multisample anti-aliasing. EXPERIMENTAL:\r\nsome screen effects may break. Off at 1080I."},
	{"H_AA2", "4x multisample anti-aliasing. EXPERIMENTAL.\r\nOff at 1080I."},
	{"H_AA3", "2x multisample, quincunx filter (blurs across\r\nneighbours: smoother, softer). Off at 1080I."},
	{"H_AA4", "4x multisample, gaussian filter (softer than 4X).\r\nOff at 1080I."},
	{"H_AA5", "2x vertical supersample: smooths near-horizontal\r\nedges. EXPERIMENTAL. Not at 480P WIDE/dynamic/1080I."},
	{"H_AA6", "2x horizontal supersample: smooths near-vertical\r\nedges. EXPERIMENTAL. Not at 480P WIDE/dynamic/1080I."},
	{"H_AA7", "4x supersample, linear (very heavy GPU load).\r\nEXPERIMENTAL. Not at 480P WIDE/dynamic/1080I."},
	{"H_AA8", "4x supersample, gaussian (softer, very heavy).\r\nEXPERIMENTAL. Not at 480P WIDE/dynamic/1080I."},
	{"H_AA9", "GEAA (Geometric Edge AA): geometry edge lines.\r\nCuller on. Skips at 1080I."},
	{"H_PO0", "Fixed quality. (No-visual-change optimizations\r\nalways stay on.)"},
	{"H_PO1", "Light radius, flares and decals give a little\r\nquality first to hold the FRAME RATE."},
	{"H_AN0", "Governor adapts texture filtering (8X to 1X)\r\nfor best quality and frame rate (recommended)."},
	{"H_AN1", "Static stock 1X filtering. Overrides Adaptive\r\ntexture filtering only (ADAPTIVE recommended)."},
	{"H_AN2", "Static 2X AF. Overrides Adaptive texture\r\nfiltering only (ADAPTIVE recommended)."},
	{"H_AN3", "Static 4X AF. Overrides Adaptive texture\r\nfiltering only (ADAPTIVE recommended)."},
	{"H_AN4", "Static 8X AF (max GPU cost). Overrides Adaptive\r\ntexture filtering only (ADAPTIVE recommended)."},
	{"H_TM0", "Stock Halo mipmap filtering (point/bilinear).\r\nOverridden when Adaptive Texturing is ON."},
	{"H_TM1", "Bilinear filtering (point mip transitions).\r\nOverridden when Adaptive Texturing is ON."},
	{"H_TM2", "Trilinear filtering (smooth mip transitions).\r\nOverridden when Adaptive Texturing is ON."},
	{"H_TA0", "Manual texture filtering (uses ANISO and\r\nTEX FILTER settings above)."},
	{"H_TA1", "Governor 10-rung ladder (8x TRI down to BIL\r\n+1.0 bias). Overrides ANISO and TEX FILTER."},
	{"H_ST0", "No stats overlay. This is the highest level\r\nBACK+DOWN can reach, so it shows nothing."},
	{"H_ST1", "Highest level FPS: in game, BACK+DOWN turns\r\nthe frame rate readout on and off."},
	{"H_ST2", "Highest level DETAILED: BACK+DOWN cycles OFF,\r\nFPS, then the full top line with CPU and GPU."},
	{"H_ST3", "Highest level DEV: BACK+DOWN cycles OFF, FPS,\r\nDETAILED, then DEV (build, network, debug)."},
	{"H_SK0", "Screenshot (D:\\screenshots): hold BACK,\r\npress BLACK."},
	{"H_SK1", "Screenshot (D:\\screenshots): BACK alone.\r\n(BACK is also used by some menus.)"},
	{"H_SK2", "Screenshot (D:\\screenshots): click both\r\nthumbsticks (L3+R3)."},
	{"H_SK3", "Custom combo. After ACCEPT, hold the buttons\r\nyou want, then release them."},
	{"H_DK0", "UDMA 2 is the default."},
	{"H_DK1", "Faster level loads. Tested when applied."},
	{"H_DKU", "No faster mode here."},
	{"H_DKL", "Set by the console's system software.\r\nShown only."},
	{"H_DKT", "Not kept. UDMA 2 saved."},
	{"H_SV_INIT", "SCANNING...\r\nChecking hard disk drives for stock Halo saves."},
	{"H_ACT_SVRST", "Relaunch Halo CE HD now to swap in\r\nimported saves."},
	{"H_ACT_SVCNF", "OVERWRITES HALO CE HD SAVES.\r\nPress A to start import. Stay in menu until done."},
	{"H_ACT_SVCAN", "Cancel and return to SAVE IMPORT.\r\nNo saves will be changed."},
	{"H_LK8", "Custom fan speed floor and CPU, board and\r\nhard drive temperature targets (OXOS)."},
	{"H_FN0", "Stock Xbox SMC automatic fan control\r\n(temperature targets are not applied)."},
	{"H_FN1", "Minimum fan speed floor. Fan ramps up to 100%\r\nif CPU, board or HDD exceeds its target."},
	{"H_TC0", "Target CPU temperature. Fan ramps smoothly to\r\n100% above target (default 60C)."},
	{"H_TB0", "Target motherboard/ambient temperature. Fan\r\nramps to 100% above target (default 55C)."},
	{"H_TH0", "Target hard drive temperature via ATA SMART.\r\nFan ramps to 100% above target (default 50C)."},
}

func TestUIHelpBlob(t *testing.T) {
	b, err := os.ReadFile(filepath.Join("..", "..", "src", "ui_opts.c"))
	if err != nil {
		t.Fatal(err)
	}
	src := strings.ReplaceAll(string(b), "\r\n", "\n")
	m := regexp.MustCompile(`(?s)ui_help_z\[\] UI_A2 = \{([^}]*)\};`).FindStringSubmatch(src)
	if m == nil {
		t.Fatal("src/ui_opts.c: ui_help_z blob not found")
	}
	var comp []byte
	for _, h := range regexp.MustCompile(`0x[0-9a-f]{2}`).FindAllString(m[1], -1) {
		v, err := strconv.ParseUint(h[2:], 16, 8)
		if err != nil {
			t.Fatal(err)
		}
		comp = append(comp, byte(v))
	}
	r := flate.NewReader(bytes.NewReader(comp))
	blob, err := io.ReadAll(r)
	if err != nil {
		t.Fatalf("inflate ui_help_z (%d B): %v", len(comp), err)
	}
	if err := r.Close(); err != nil {
		t.Fatal(err)
	}
	lm := regexp.MustCompile(`#define UI_HELP_LEN\s+(\d+)u`).FindStringSubmatch(src)
	if lm == nil {
		t.Fatal("src/ui_opts.c: UI_HELP_LEN not found")
	}
	if want, _ := strconv.Atoi(lm[1]); len(blob) != want {
		t.Fatalf("inflated blob is %d B, UI_HELP_LEN says %d", len(blob), want)
	}
	offsets := map[string]int{}
	for _, e := range regexp.MustCompile(`\b(H_[A-Z0-9_]+) = (\d+)`).FindAllStringSubmatch(src, -1) {
		offsets[e[1]], _ = strconv.Atoi(e[2])
	}
	if len(offsets) != len(uiHelpText) {
		t.Fatalf("%d H_* offsets in src/ui_opts.c, want %d", len(offsets), len(uiHelpText))
	}
	at := 0
	for _, s := range uiHelpText {
		if offsets[s.name] != at {
			t.Errorf("%s offset = %d, want %d", s.name, offsets[s.name], at)
		}
		end := at + len(s.text)
		if end >= len(blob) || string(blob[at:end]) != s.text || blob[end] != 0 {
			t.Errorf("%s at %d is not %q NUL-terminated", s.name, at, s.text)
		}
		at = end + 1
	}
	if at != len(blob) {
		t.Fatalf("canonical text is %d B, inflated blob is %d B", at, len(blob))
	}
	// every H_* the tables, pages and actions name must be a canonical string
	for _, e := range regexp.MustCompile(`\bH_[A-Z0-9_]+\b`).FindAllString(src, -1) {
		if _, ok := offsets[e]; !ok {
			t.Errorf("src/ui_opts.c names %s, which has no offset", e)
		}
	}
}
