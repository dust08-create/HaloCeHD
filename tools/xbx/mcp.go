package main

import (
	"bufio"
	"bytes"
	"encoding/base64"
	"encoding/json"
	"fmt"
	"io"
	"os"
	"regexp"
	"strconv"
	"strings"
	"sync"
)

// xbx mcp: a stdio MCP server inside the same binary (JSON-RPC 2.0, one message per line, standard
// library only). Its tools call the same commands as the CLI, in this process, with --json; a tool
// that acts also returns a picture as an image content block, so one call = act + see.

const mcpVersion = "2025-06-18"

var mcpKnownVersions = map[string]bool{"2024-11-05": true, "2025-03-26": true, "2025-06-18": true}

type rpcReq struct {
	JSONRPC string          `json:"jsonrpc"`
	ID      json.RawMessage `json:"id,omitempty"`
	Method  string          `json:"method"`
	Params  json.RawMessage `json:"params,omitempty"`
}

type rpcErr struct {
	Code    int    `json:"code"`
	Message string `json:"message"`
}

type rpcResp struct {
	JSONRPC string          `json:"jsonrpc"`
	ID      json.RawMessage `json:"id"`
	Result  any             `json:"result,omitempty"`
	Error   *rpcErr         `json:"error,omitempty"`
}

type mcpTool struct {
	Name        string
	Description string
	Props       map[string]any // JSON schema properties
	Required    []string
	// build gives the xbx command line of a call, and whether a picture is wanted after it
	// (when the command does not take one itself).
	build func(a map[string]any) (argv []string, lookAfter bool, err error)
}

func (t mcpTool) listing() map[string]any {
	req := t.Required
	if req == nil {
		req = []string{}
	}
	return map[string]any{
		"name": t.Name, "description": t.Description,
		"inputSchema": map[string]any{"type": "object", "properties": t.Props, "required": req},
	}
}

func str(a map[string]any, k string) string {
	switch v := a[k].(type) {
	case string:
		return v
	case float64:
		return strconv.FormatFloat(v, 'f', -1, 64)
	case bool:
		return strconv.FormatBool(v)
	case []any:
		var p []string
		for _, e := range v {
			p = append(p, fmt.Sprint(e))
		}
		return strings.Join(p, " ")
	}
	return ""
}

func num(a map[string]any, k string) (int, bool) {
	switch v := a[k].(type) {
	case float64:
		return int(v), true
	case string:
		n, err := strconv.Atoi(v)
		return n, err == nil
	}
	return 0, false
}

var sizeProp = map[string]any{"type": "string", "enum": []string{"tiny", "half", "full"}, "description": "picture size: tiny 320x180 (default, about 80 image tokens), half 640x360 (about 300), full 1280x720 (about 1200; only when detail matters)"}

func padProps(extra map[string]any) map[string]any {
	p := map[string]any{
		"buttons": map[string]any{"type": "string", "description": "buttons: A B X Y BLACK WHITE LT RT UP DOWN LEFT RIGHT START BACK L3 R3, or JUMP MELEE ACTION RELOAD SWAP GRENADE GRENADETYPE FIRE FLASHLIGHT CROUCH ZOOM; join with + for together (A+X)"},
		"ls":      map[string]any{"type": "string", "description": "left stick X,Y each -1..1: 0,1 walks forward, 0,-1 back, -1,0 left, 1,0 right"},
		"rs":      map[string]any{"type": "string", "description": "right stick X,Y each -1..1: 1,0 turns right, -1,0 left, 0,1 looks up"},
		"port":    map[string]any{"type": "integer", "description": "controller port 0 to 3 (default 0)"},
		"size":    sizeProp,
	}
	for k, v := range extra {
		p[k] = v
	}
	return p
}

// padArgv turns the common pad arguments into flags.
func padArgv(a map[string]any) []string {
	var v []string
	if s := str(a, "ls"); s != "" {
		v = append(v, "--ls", s)
	}
	if s := str(a, "rs"); s != "" {
		v = append(v, "--rs", s)
	}
	if n, ok := num(a, "port"); ok {
		v = append(v, "--port", strconv.Itoa(n))
	}
	if s := str(a, "size"); s != "" {
		v = append(v, "--size", s)
	}
	return v
}

func mcpTools(card string) []mcpTool {
	playNote := "\n\nPlay card:\n" + card
	return []mcpTool{
		{
			Name:        "step",
			Description: "Act and look in one call: press buttons (held `hold` frames), wait `wait` frames, then return a picture of the screen. Frames are console Presents (60 per second). With no buttons or sticks it is just a picture after the wait. Navigate menus by pressing and looking; check the screen id with status when a picture is not needed." + playNote,
			Props: padProps(map[string]any{
				"hold": map[string]any{"type": "integer", "description": "frames the input is held (default 6)"},
				"wait": map[string]any{"type": "integer", "description": "frames between the release and the picture (default 10)"},
			}),
			build: func(a map[string]any) ([]string, bool, error) {
				v := append([]string{"step"}, padArgv(a)...)
				if s := str(a, "buttons"); s != "" {
					v = append(v, s)
				}
				if n, ok := num(a, "hold"); ok {
					v = append(v, "--hold", strconv.Itoa(n))
				}
				if n, ok := num(a, "wait"); ok {
					v = append(v, "--wait", strconv.Itoa(n))
				}
				return v, false, nil
			},
		},
		{
			Name:        "shot",
			Description: "A picture of the console's screen (tiny 320x180 by default). Saved on the PC too: the path is in the reply.",
			Props:       map[string]any{"size": sizeProp},
			build: func(a map[string]any) ([]string, bool, error) {
				v := []string{"shot"}
				if s := str(a, "size"); s != "" {
					v = append(v, "--size", s)
				}
				return v, false, nil
			},
		},
		{
			Name:        "press",
			Description: "Press buttons one after another (each held 6 frames, 8 apart) and return a picture after the last. Example: buttons \"DOWN DOWN A\" (space separated presses; A+X presses two together).",
			Props: map[string]any{
				"buttons": map[string]any{"type": "string", "description": "presses separated by spaces, for example \"DOWN DOWN A\""},
				"port":    map[string]any{"type": "integer", "description": "controller port 0 to 3 (default 0)"},
				"size":    sizeProp,
			},
			Required: []string{"buttons"},
			build: func(a map[string]any) ([]string, bool, error) {
				b := strings.Fields(str(a, "buttons"))
				if len(b) == 0 {
					return nil, false, fmt.Errorf("press needs buttons")
				}
				v := append([]string{"press"}, b...)
				v = append(v, "--shot", firstNonEmpty(str(a, "size"), "tiny"))
				if n, ok := num(a, "port"); ok {
					v = append(v, "--port", strconv.Itoa(n))
				}
				return v, false, nil
			},
		},
		{
			Name:        "hold",
			Description: "Hold a stick and/or buttons for `frames` frames (60 per second), then return a picture: walk, turn, aim or fire. Walk forward 1.5 s: ls \"0,1\", frames 90. Turn right a bit: rs \"0.5,0\", frames 20." + playNote,
			Props: padProps(map[string]any{
				"frames": map[string]any{"type": "integer", "description": "how many frames to hold (60 = one second)"},
			}),
			Required: []string{"frames"},
			build: func(a map[string]any) ([]string, bool, error) {
				n, ok := num(a, "frames")
				if !ok || n < 1 {
					return nil, false, fmt.Errorf("hold needs frames (1 or more)")
				}
				v := append([]string{"pad"}, padArgv(a)...)
				if s := str(a, "buttons"); s != "" {
					v = append(v, s)
				}
				v = append(v, "--for", strconv.Itoa(n))
				v = append(v, "--shot", firstNonEmpty(str(a, "size"), "tiny"))
				return v, false, nil
			},
		},
		{
			Name:        "status",
			Description: "The console's state: map name, frame counters, and the screen id (which menu page is up) with no picture. Add look:true for a tiny picture too.",
			Props:       map[string]any{"look": map[string]any{"type": "boolean", "description": "also return a picture"}},
			build: func(a map[string]any) ([]string, bool, error) {
				return []string{"status", "--screen"}, str(a, "look") == "true", nil
			},
		},
		{
			Name:        "toggle",
			Description: "Switch a console feature: god (cannot die), ammo (infinite ammo), clip (bottomless clip), camo (active camo), checkpoint (Halo's own checkpoint now, action on), revert (back to the checkpoint, action on). action: on, off or show. Returns a picture too.",
			Props: map[string]any{
				"name":   map[string]any{"type": "string", "description": "god, ammo, clip, camo, checkpoint or revert"},
				"action": map[string]any{"type": "string", "enum": []string{"on", "off", "show"}},
			},
			Required: []string{"name", "action"},
			build: func(a map[string]any) ([]string, bool, error) {
				return []string{"toggle", str(a, "name"), str(a, "action")}, str(a, "action") != "show", nil
			},
		},
		{
			Name:        "scene",
			Description: "Bookmarks: the full game state of a spot. action ls lists the library (level and a note per scene); load NAME jumps there (0.4 s on the same map, 2 to 13 s from another); save NAME [note] bookmarks the current spot. Name scenes <level>_<zone>, for example a30_cliff. Returns a picture after load and save." + playNote,
			Props: map[string]any{
				"action": map[string]any{"type": "string", "enum": []string{"ls", "load", "save"}},
				"name":   map[string]any{"type": "string", "description": "scene name (load, save)"},
				"note":   map[string]any{"type": "string", "description": "one-line note for save: where this is and why"},
				"level":  map[string]any{"type": "string", "description": "ls: only this level"},
			},
			Required: []string{"action"},
			build: func(a map[string]any) ([]string, bool, error) {
				switch act := str(a, "action"); act {
				case "ls":
					v := []string{"scene", "ls"}
					if l := str(a, "level"); l != "" {
						v = append(v, "--level", l)
					}
					return v, false, nil
				case "load", "save":
					if str(a, "name") == "" {
						return nil, false, fmt.Errorf("scene %s needs a name", act)
					}
					v := []string{"scene", act, str(a, "name")}
					if n := str(a, "note"); n != "" && act == "save" {
						v = append(v, "--note", n)
					}
					return v, true, nil
				default:
					return nil, false, fmt.Errorf("scene action %q: want ls, load or save", act)
				}
			},
		},
		{
			Name:        "map",
			Description: "Go to a level through the game's own menus (checked with the screen id), for example a30. The menu route is in data/menus.tsv. Returns a picture of the level.",
			Props: map[string]any{
				"level":  map[string]any{"type": "string", "description": "a10 a30 a50 b30 b40 c10 c20 c40 d20 d40"},
				"direct": map[string]any{"type": "boolean", "description": "dev fallback: load at once, no menus (refused from the menu map when no menu is drawn: xbx launch first)"},
			},
			Required: []string{"level"},
			build: func(a map[string]any) ([]string, bool, error) {
				v := []string{"map", str(a, "level")}
				if str(a, "direct") == "true" {
					v = append(v, "--direct")
				}
				return v, true, nil
			},
		},
		{
			Name:        "menu",
			Description: "Which menu screen is up (the top widget's id) with no picture; or walk a named menu route (route), each step checked.",
			Props:       map[string]any{"route": map[string]any{"type": "string", "description": "a route name of data/menus.tsv; omit to just read the screen id"}},
			build: func(a map[string]any) ([]string, bool, error) {
				v := []string{"menu"}
				if r := str(a, "route"); r != "" {
					v = append(v, r)
				}
				return v, str(a, "route") != "", nil
			},
		},
	}
}

func firstNonEmpty(a, b string) string {
	if a != "" {
		return a
	}
	return b
}

// mcpServer is one stdio session.
type mcpServer struct {
	c     *Ctx
	tools []mcpTool
	card  string
	mu    sync.Mutex // one console call at a time
	out   io.Writer
	wmu   sync.Mutex
}

func (m *mcpServer) send(r rpcResp) {
	r.JSONRPC = "2.0"
	b, _ := json.Marshal(r)
	m.wmu.Lock()
	defer m.wmu.Unlock()
	m.out.Write(append(b, '\n'))
}

// ticket is the server's --ticket / XBX_TICKET. There is no fallback to whoever holds the seat: the
// seat holder's ticket would book one agent's console time to another's ticket (xbx mcp refuses to
// start without one).
func (m *mcpServer) ticket() string { return m.c.Ticket }

func (m *mcpServer) serve(in io.Reader) {
	sc := bufio.NewScanner(in)
	sc.Buffer(make([]byte, 1<<20), 16<<20)
	for sc.Scan() {
		line := bytes.TrimSpace(sc.Bytes())
		if len(line) == 0 {
			continue
		}
		var rq rpcReq
		if err := json.Unmarshal(line, &rq); err != nil {
			m.send(rpcResp{ID: json.RawMessage("null"), Error: &rpcErr{-32700, "parse error: " + err.Error()}})
			continue
		}
		m.handle(rq)
	}
}

func (m *mcpServer) handle(rq rpcReq) {
	isNote := len(rq.ID) == 0
	reply := func(res any) {
		if !isNote {
			m.send(rpcResp{ID: rq.ID, Result: res})
		}
	}
	fail := func(code int, msg string) {
		if !isNote {
			m.send(rpcResp{ID: rq.ID, Error: &rpcErr{code, msg}})
		}
	}
	switch rq.Method {
	case "initialize":
		var p struct {
			ProtocolVersion string `json:"protocolVersion"`
		}
		json.Unmarshal(rq.Params, &p)
		v := mcpVersion
		if mcpKnownVersions[p.ProtocolVersion] {
			v = p.ProtocolVersion
		}
		reply(map[string]any{
			"protocolVersion": v,
			"capabilities":    map[string]any{"tools": map[string]any{}},
			"serverInfo":      map[string]any{"name": "xbx", "version": "1"},
			"instructions":    "Drive the Halo720 console: every acting tool returns a picture, so one call = act + see. Frames are 60 per second.\n\n" + m.card,
		})
	case "ping":
		reply(map[string]any{})
	case "tools/list":
		var ts []map[string]any
		for _, t := range m.tools {
			ts = append(ts, t.listing())
		}
		reply(map[string]any{"tools": ts})
	case "tools/call":
		var p struct {
			Name string         `json:"name"`
			Args map[string]any `json:"arguments"`
		}
		if err := json.Unmarshal(rq.Params, &p); err != nil {
			fail(-32602, "bad params: "+err.Error())
			return
		}
		var tool *mcpTool
		for i := range m.tools {
			if m.tools[i].Name == p.Name {
				tool = &m.tools[i]
			}
		}
		if tool == nil {
			fail(-32602, "unknown tool "+p.Name)
			return
		}
		if p.Args == nil {
			p.Args = map[string]any{}
		}
		reply(m.call(tool, p.Args))
	default:
		fail(-32601, "method not found: "+rq.Method)
	}
}

func textBlock(s string) map[string]any { return map[string]any{"type": "text", "text": s} }

// call runs one tool: the command with --json, and a picture when it made one (or was asked to).
func (m *mcpServer) call(t *mcpTool, a map[string]any) map[string]any {
	if err := checkMCPArgs(t.Name, a); err != nil {
		return map[string]any{"content": []any{textBlock(fmt.Sprintf("ticket %s: %s: %v", m.ticket(), t.Name, err))}, "isError": true}
	}
	argv, look, err := t.build(a)
	if err != nil {
		return map[string]any{"content": []any{textBlock(err.Error())}, "isError": true}
	}
	m.mu.Lock()
	defer m.mu.Unlock()
	cc := &Ctx{Ticket: m.ticket(), Timeout: m.c.Timeout}
	code, res, et := cc.sub(argv)
	if code != 0 {
		msg := fmt.Sprintf("ticket %s: xbx %s failed (exit %d): %s", m.ticket(), strings.Join(argv, " "), code, et)
		if code == ExitCrashed {
			msg += " (crashed: true; the game died and was relaunched by the owner; xbx status shows the build; no crash record; do not retry in a loop)"
		}
		if bn, _ := res["boot_note"].(string); bn != "" {
			msg += " (boot_note: " + bn + ")"
		}
		if code == ExitDown {
			msg += " (the console is not answering: if it stays silent 60 s after a launch it is locked; do not retry in a loop)"
		}
		return map[string]any{"content": []any{textBlock(msg)}, "isError": true}
	}
	path, _ := res["path"].(string)
	if path == "" && look {
		lc, lres, let := cc.sub([]string{"shot"})
		if lc == 0 {
			path, _ = lres["path"].(string)
			res["path"] = path
		} else {
			res["look_failed"] = let
		}
	}
	delete(res, "ok")
	res["ticket"] = m.ticket()
	b, _ := json.Marshal(res)
	content := []any{textBlock(string(b))}
	if path != "" {
		if png, err := os.ReadFile(path); err == nil {
			content = append(content, map[string]any{"type": "image", "data": base64.StdEncoding.EncodeToString(png), "mimeType": "image/png"})
		} else {
			content = append(content, textBlock("picture saved but not readable: "+err.Error()))
		}
	}
	return map[string]any{"content": content}
}

var mcpWordRe = regexp.MustCompile(`^[a-z0-9][a-z0-9_-]{0,31}$`)

// checkMCPArgs validates a tool call before any command line is built: buttons against
// data/pads.tsv, toggle and scene names against their tables and patterns, and no string argument
// may start with "-" (it would be read as a flag, or as a global like --json, by the command line).
func checkMCPArgs(tool string, a map[string]any) error {
	for k, v := range a {
		if s, ok := v.(string); ok && strings.HasPrefix(strings.TrimSpace(s), "-") {
			return fmt.Errorf("argument %s=%q starts with \"-\": not accepted", k, s)
		}
		if l, ok := v.([]any); ok {
			for _, e := range l {
				if s := fmt.Sprint(e); strings.HasPrefix(strings.TrimSpace(s), "-") {
					return fmt.Errorf("argument %s has an element %q starting with \"-\": not accepted", k, s)
				}
			}
		}
	}
	if s := str(a, "buttons"); s != "" {
		pm, err := loadPads()
		if err != nil {
			return err
		}
		for _, tok := range strings.Fields(s) {
			for _, b := range splitButtons(tok) {
				if _, ok := pm[strings.ToUpper(b)]; !ok {
					return fmt.Errorf("no button %q (known: %s)", b, pm.names())
				}
			}
		}
	}
	for _, k := range []string{"ls", "rs"} {
		if _, err := parseStick(str(a, k)); err != nil {
			return err
		}
	}
	if s := str(a, "size"); s != "" && s != "tiny" && s != "half" && s != "full" {
		return fmt.Errorf("size %q: want tiny, half or full", s)
	}
	if n, ok := num(a, "port"); a["port"] != nil && (!ok || n < 0 || n > 3) {
		return fmt.Errorf("port %v: want 0 to 3", a["port"])
	}
	for _, k := range []string{"hold", "wait", "frames"} {
		if a[k] != nil {
			if n, ok := num(a, k); !ok || n < 0 {
				return fmt.Errorf("%s %v: want a number of frames, 0 or more", k, a[k])
			}
		}
	}
	switch tool {
	case "toggle":
		ts, err := loadToggles()
		if err != nil {
			return err
		}
		found := false
		var names []string
		for _, t := range ts {
			names = append(names, t.Name)
			found = found || t.Name == str(a, "name")
		}
		if !found {
			return fmt.Errorf("no toggle %q (known: %s)", str(a, "name"), strings.Join(names, " "))
		}
		if act := str(a, "action"); act != "on" && act != "off" && act != "show" {
			return fmt.Errorf("action %q: want on, off or show", act)
		}
	case "scene":
		if n := str(a, "name"); n != "" && !sceneNameRe.MatchString(n) {
			return fmt.Errorf("scene name %q: letters, digits, _ and - only (1 to 32)", n)
		}
		if l := str(a, "level"); l != "" && !levelRe.MatchString(l) {
			return fmt.Errorf("level %q: want a level name such as a30", l)
		}
	case "map":
		if l := str(a, "level"); !levelRe.MatchString(l) {
			return fmt.Errorf("level %q: want a level name such as a30", l)
		}
	case "menu":
		if r := str(a, "route"); r != "" && !mcpWordRe.MatchString(r) {
			return fmt.Errorf("route %q: want a route name of data/menus.tsv", r)
		}
	}
	return nil
}
