package main

import (
	"encoding/binary"
	"math"
	"sort"
	"strings"
)

const (
	navAddrObsBase, navObsStride, navAddrPlayerCtrl = 0x271550, 0x29C, 0x276794
	navAddrObjTab, navAddrCluster, navAddrTagArray  = 0x2FC6AC, 0x2FEDC4, 0x39CE24
	navMaxObjects, navObjHdrSize                    = 2048, 12
	navDatumReadLen, navSmallDatumLen, navRad2Deg   = 0x2A4, 0x70, 180 / math.Pi
)

var (
	navTypeNames = strings.Fields("biped vehicle weapon equipment garbage projectile scenery machine control light_fixture placeholder sound_scenery")
	navLE        = binary.LittleEndian
)

func navTypeName(t uint8) string {
	if int(t) < len(navTypeNames) {
		return navTypeNames[t]
	}
	return xsp("type_%d", t)
}

func navClassMask(q string) (uint16, bool) {
	switch q {
	case "", "all", "*":
		return 0xFFFF, true
	case "device", "devices":
		return 0x0380, true
	case "ai":
		return 1, true
	}
	for i, tn := range navTypeNames {
		if q == tn || q == tn+"s" {
			return 1 << uint(i), true
		}
	}
	return 0, false
}

func navClassMatches(q string, t uint8) bool {
	m, ok := navClassMask(strings.ToLower(strings.TrimSpace(q)))
	return ok && (m == 0xFFFF || (t < 16 && m&(1<<t) != 0))
}

type (
	navMem   interface{ Peek(xpr) (xps, error) }
	xlNavMem struct {
		x  *XL
		dl xtm
	}
)

func (m xlNavMem) Peek(r xpr) (xps, error) { return m.x.Peek(r, m.dl) }

type NavPlayer struct {
	Player     int        `json:"player"`
	UnitHandle string     `json:"unit_handle"`
	Tag        string     `json:"tag,omitempty"`
	Pos        [3]float32 `json:"pos"`
	Vel        [3]float32 `json:"vel"`
	CamPos     [3]float32 `json:"cam_pos"`
	CamFwd     [3]float32 `json:"cam_fwd"`
	YawDeg     float32    `json:"yaw_deg"`
	PitchDeg   float32    `json:"pitch_deg"`
	Health     float32    `json:"health"`
	Shield     float32    `json:"shield"`
	Cluster    int32      `json:"cluster"`
	Vehicle    string     `json:"vehicle,omitempty"`
	Seat       int16      `json:"seat"`
	InVehicle  bool       `json:"in_vehicle"`
}

type NavObject struct {
	Handle     string     `json:"handle"`
	Type       string     `json:"type"`
	Tag        string     `json:"tag"`
	Pos        [3]float32 `json:"pos"`
	Dist       float32    `json:"dist"`
	BearingDeg float32    `json:"bearing_deg"`
	BearingDir string     `json:"bearing_dir"`
}

func navLe(b []byte, o, n int) uint32 {
	if o < 0 || o+n > len(b) {
		return 0
	}
	if n == 2 {
		return uint32(navLE.Uint16(b[o:]))
	}
	return navLE.Uint32(b[o:])
}

func navF32(b []byte, o int) float32 { return math.Float32frombits(navLe(b, o, 4)) }
func navV3(b []byte, o int) [3]float32 {
	return [3]float32{navF32(b, o), navF32(b, o+4), navF32(b, o+8)}
}
func navValidPtr(p uint32) bool { return p >= 0x10000 && p < 0xF0000000 }

func navAnglesFromFwd(f [3]float32) (float32, float32) {
	return float32(math.Atan2(float64(f[1]), float64(f[0])) * navRad2Deg),
		float32(math.Asin(max(-1.0, min(1.0, float64(f[2])))) * navRad2Deg)
}

func navBearing(a, f, b [3]float32) (dist, deg float32, dir string) {
	dx, dy, dz := float64(b[0]-a[0]), float64(b[1]-a[1]), float64(b[2]-a[2])
	dist, fx, fy := float32(math.Sqrt(dx*dx+dy*dy+dz*dz)), float64(f[0]), float64(f[1])
	if math.Hypot(fx, fy) < 1e-6 {
		return dist, 0, "ahead"
	}
	ang := math.Atan2(dx*fy-dy*fx, dx*fx+dy*fy) * navRad2Deg
	deg, aa, s := float32(ang), math.Abs(ang), "left"
	if aa < 5 {
		dir = "ahead"
	} else if aa > 175 {
		dir = "behind"
	} else {
		if ang > 0 {
			s = "right"
		}
		dir = xsp("%.0f deg %s", aa, s)
	}
	return
}

func navPeekRange(m navMem, addr uint32, n int) ([]byte, bool, error) {
	if !navValidPtr(addr) || n <= 0 {
		return nil, false, nil
	}
	out, reqs := make([]byte, 0, n), make(xpr, 0, 16)
	for o := 0; o < n; {
		reqs = reqs[:0]
		for ; len(reqs) < 16 && o < n; o += 512 {
			reqs = append(reqs, PeekReq{addr + uint32(o), min(n-o, 512)})
		}
		res, err := m.Peek(reqs)
		if err != nil {
			return nil, false, err
		}
		for _, r := range res {
			if r.Status != 0 {
				return nil, false, nil
			}
			out = append(out, r.Data...)
		}
	}
	return out, len(out) == n, nil
}

func navResolveTagName(m navMem, ta, tid uint32, tc map[uint16]string) string {
	if !navValidPtr(ta) || tid == 0xFFFFFFFF {
		return ""
	}
	idx := uint16(tid)
	if s, ok := tc[idx]; ok {
		return s
	}
	tc[idx] = ""
	if rp, ok, _ := navPeekRange(m, ta+uint32(idx)*0x20+0x10, 4); ok {
		if raw, ok, _ := navPeekRange(m, navLe(rp, 0, 4), 96); ok {
			for i, c := range raw {
				if c == 0 {
					raw = raw[:i]
					break
				}
				if c < 0x20 || c > 0x7E {
					return ""
				}
			}
			tc[idx] = string(raw)
		}
	}
	return tc[idx]
}

type navWorld struct {
	playerCtrl, objTab, objHdrBase, tagArray uint32
	objMax                                   int
	camPos, camFwd                           [3]float32
	cluster                                  int32
}

func navReadWorld(m navMem, pi int) (w navWorld, err error) {
	res, err := m.Peek(xpr{{navAddrPlayerCtrl, 4}, {navAddrObjTab, 4}, {navAddrObsBase + uint32(pi)*navObsStride, 0x2C}, {navAddrCluster, 4}, {navAddrTagArray, 4}})
	if err != nil || len(res) != 5 {
		if err == nil {
			err = xef("short peek response (%d/5)", len(res))
		}
		return
	}
	r32 := func(i int) (v uint32) {
		if res[i].Status == 0 {
			v = navLe(res[i].Data, 0, 4)
		}
		return
	}
	w.playerCtrl, w.objTab, w.cluster, w.tagArray = r32(0), r32(1), int32(r32(3)), r32(4)
	if d := res[2].Data; res[2].Status == 0 && len(d) >= 0x2C {
		w.camPos, w.camFwd = navV3(d, 0), navV3(d, 0x20)
	}
	if navValidPtr(w.objTab) {
		hdr, ok, e := navPeekRange(m, w.objTab, 0x38)
		if e != nil {
			return w, e
		}
		if ok {
			w.objMax, w.objHdrBase = min(int(navLe(hdr, 0x20, 2)), navMaxObjects), navLe(hdr, 0x34, 4)
		}
	}
	return
}

func navReadObj(m navMem, w navWorld, h uint32, n int) (b []byte, ok bool, err error) {
	if slot := int(h & 0xFFFF); h != 0xFFFFFFFF && slot < w.objMax {
		if b, ok, err = navPeekRange(m, w.objHdrBase+uint32(slot)*navObjHdrSize, navObjHdrSize); err == nil && ok {
			if ptr := navLe(b, 8, 4); uint16(navLe(b, 0, 2)) == uint16(h>>16) && navValidPtr(ptr) {
				return navPeekRange(m, ptr, n)
			}
			b, ok = nil, false
		}
	}
	return
}

func navReadPlayer(m navMem, w navWorld, pi int, tc map[uint16]string) (NavPlayer, error) {
	yaw, pitch := navAnglesFromFwd(w.camFwd)
	p := NavPlayer{Player: pi, UnitHandle: "0xffffffff", Pos: w.camPos, CamPos: w.camPos, CamFwd: w.camFwd, YawDeg: yaw, PitchDeg: pitch, Cluster: w.cluster, Seat: -1}
	if !navValidPtr(w.playerCtrl) || !navValidPtr(w.objHdrBase) || w.objMax <= 0 {
		return p, nil
	}
	hb, ok, err := navPeekRange(m, w.playerCtrl+0x10+uint32(pi)*0x40, 4)
	if err != nil || !ok {
		return p, err
	}
	h := navLe(hb, 0, 4)
	p.UnitHandle = xsp("0x%08x", h)
	d, ok, err := navReadObj(m, w, h, navDatumReadLen)
	if err != nil || !ok {
		return p, err
	}
	p.Tag, p.Pos, p.Vel, p.Health, p.Shield = navResolveTagName(m, w.tagArray, navLe(d, 0, 4), tc), navV3(d, 0x50), navV3(d, 0x18), navF32(d, 0x90), navF32(d, 0x94)
	if vd, vok, _ := navReadObj(m, w, navLe(d, 0xCC, 4), navSmallDatumLen); vok {
		p.Vehicle, p.Seat, p.InVehicle, p.Vel = navResolveTagName(m, w.tagArray, navLe(vd, 0, 4), tc), int16(navLe(d, 0x2A0, 2)), true, navV3(vd, 0x18)
	}
	return p, nil
}

func navFindObjects(m navMem, w navWorld, p NavPlayer, q string, mr float32, lim int, tc map[uint16]string) ([]NavObject, error) {
	if !navValidPtr(w.objHdrBase) || w.objMax <= 0 {
		return nil, nil
	}
	hb, ok, err := navPeekRange(m, w.objHdrBase, w.objMax*navObjHdrSize)
	if err != nil || !ok {
		return nil, err
	}
	skipH := uint32(0xFFFFFFFF)
	if strings.HasPrefix(p.UnitHandle, "0x") && len(p.UnitHandle) == 10 {
		skipH = 0
		for _, c := range []byte(p.UnitHandle[2:]) {
			skipH = (skipH << 4) | (uint32(c&15) + uint32(c>>6)*9)
		}
	}
	refs := make([][2]uint32, 0, min(w.objMax, 256))
	for i := range w.objMax {
		o := i * navObjHdrSize
		s, ptr := uint16(navLe(hb, o, 2)), navLe(hb, o+8, 4)
		if h := uint32(s)<<16 | uint32(i); s != 0 && navValidPtr(ptr) && h != skipH {
			refs = append(refs, [2]uint32{h, ptr})
		}
	}
	ql := strings.ToLower(strings.TrimSpace(q))
	cm, isC := navClassMask(ql)
	var out []NavObject
	reqs := make(xpr, 0, 16)
	for i := 0; i < len(refs); i += 16 {
		reqs = reqs[:0]
		for _, r := range refs[i:min(i+16, len(refs))] {
			reqs = append(reqs, PeekReq{r[1], navSmallDatumLen})
		}
		res, err := m.Peek(reqs)
		if err != nil {
			return nil, err
		}
		for k, r := range res {
			if r.Status != 0 || len(r.Data) < navSmallDatumLen {
				continue
			}
			t := r.Data[0x64]
			if isC && cm != 0xFFFF && (t >= 16 || cm&(1<<t) == 0) {
				continue
			}
			tn := navResolveTagName(m, w.tagArray, navLe(r.Data, 0, 4), tc)
			if !isC && !strings.Contains(strings.ToLower(tn), ql) {
				continue
			}
			pos := navV3(r.Data, 0x50)
			if pos == ([3]float32{}) {
				continue
			}
			dist, deg, dir := navBearing(p.Pos, p.CamFwd, pos)
			if mr > 0 && dist > mr {
				continue
			}
			out = append(out, NavObject{xsp("0x%08x", refs[i+k][0]), navTypeName(t), tn, pos, dist, deg, dir})
		}
	}
	sort.Slice(out, func(i, j int) bool { return out[i].Dist < out[j].Dist })
	if lim > 0 && len(out) > lim {
		out = out[:lim]
	}
	return out, nil
}

func init() {
	regS("nav", "player pos/facing/vehicle and nearby objects", "xbx --ticket N nav [--player 0] | nav find QUERY [--limit 8] [--radius R]", "Reads live Halo CE world nav state over xl peeks. Exit: 0 ok, 1 fail, 2 refused, 3 down.", func(fs xfs) xrun {
		pi, lim, rad := fs.Int("player", 0, "player 0..3"), fs.Int("limit", 8, "max results"), fs.Float64("radius", 0, "max dist")
		return func(c *Ctx, pos xss) int {
			if *pi < 0 || *pi > 3 {
				return c.Refuse("bad-player", "player index must be 0..3")
			}
			isF, q := len(pos) > 0 && pos[0] == "find", ""
			if isF {
				if len(pos) < 2 {
					return c.use("want: xbx nav find QUERY")
				}
				q = strings.Join(pos[1:], " ")
			} else if len(pos) > 0 {
				return c.use("unknown subcommand " + pos[0])
			}
			return c.withSession(func(s *Session) int {
				m, tc := xlNavMem{s.X, s.Deadline}, map[uint16]string{}
				w := mustS(navReadWorld(m, *pi))
				p := mustS(navReadPlayer(m, w, *pi, tc))
				f3 := func(v [3]float32, f string) string { return xsp(f, v[0], v[1], v[2]) }
				if !isF {
					veh := "on foot"
					if p.InVehicle {
						veh = xsp("%s (seat %d)", p.Vehicle, p.Seat)
					}
					c.Detail = xsp("pos=(%s) yaw=%.0f", f3(p.Pos, "%.1f,%.1f,%.1f"), p.YawDeg)
					return c.okE(M{"ok": true, "player": p}, xsp("player %d (%s) pos=(%s) vel=(%s) yaw=%.1f pitch=%.1f\nhealth=%.2f shield=%.2f cluster=%d vehicle=%s\n",
						p.Player, p.UnitHandle, f3(p.Pos, "%.2f, %.2f, %.2f"), f3(p.Vel, "%.2f, %.2f, %.2f"), p.YawDeg, p.PitchDeg, p.Health, p.Shield, p.Cluster, veh))
				}
				objs, txt := mustS(navFindObjects(m, w, p, q, float32(*rad), *lim, tc)), ""
				for _, o := range objs {
					txt += xsp("%-10s %-36s %6.2f wu  bearing %-14s pos=(%s) [%s]\n", o.Type, o.Tag, o.Dist, o.BearingDir, f3(o.Pos, "%.2f, %.2f, %.2f"), o.Handle)
				}
				if txt == "" {
					txt = xsp("no loaded objects matching %q\n", q)
				}
				c.Detail = xsp("find=%q n=%d", q, len(objs))
				return c.okE(M{"ok": true, "query": q, "player": p, "objects": objs}, txt)
			})
		}
	})
}
