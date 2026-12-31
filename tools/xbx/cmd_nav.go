package main

import (
	"encoding/binary"
	"math"
	"sort"
	"strings"
)

// #694 (D-proc-213 / D-proc-214): xbx nav — pure PC-side Halo CE world navigation telemetry
// over existing xl UDP peeks (0 B release/playtest/dev XBE impact).
//
// Stock Halo CE addresses (RE-verified via re.exe: 0x0F9240 player_camera_unit_info,
// 0x096430 unit_damage_timers_update, src/interp.c, src/tick.c, src/occ_scenery.c):
//   0x00271550  observer camera array (0x29C B per player: +0x00 pos, +0x20 fwd)
//   0x00276794  player_control_globals ptr (+0x10 + i*0x40 = local player unit handle)
//   0x002FC6AC  object_header_data ptr (+0x20 u16 max, +0x34 u32 hdr array of 12 B entries)
//   0x002FEDC4  current BSP cluster index (s32)
//   0x0039CE24  g_tag_array ptr (0x20 B entries: +0x10 C-string tag path ptr)
// Object datum layout:
//   +0x00 u32 tag_id, +0x0C float[3] origin, +0x18 float[3] velocity,
//   +0x50 float[3] world_center, +0x5C float radius, +0x64 u8 obj_type,
//   +0x88 float max_health, +0x8C float max_shield, +0x90 float health (0..1), +0x94 float shield (0..1),
//   +0xCC u32 parent_handle, +0x2A0 s16 seat.
const (
	navAddrObsBase    = 0x271550
	navObsStride      = 0x29C
	navAddrPlayerCtrl = 0x276794
	navAddrObjTab     = 0x2FC6AC
	navAddrCluster    = 0x2FEDC4
	navAddrTagArray   = 0x39CE24
	navMaxObjects     = 2048
	navObjHdrSize     = 12
	navDatumReadLen   = 0x2A4 // covers up to +0x2A0 s16 seat
	navSmallDatumLen  = 0x70  // covers tag_id, pos, vel, world_center, radius, obj_type
	navRad2Deg        = 180 / math.Pi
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
		return (1 << 7) | (1 << 8) | (1 << 9), true
	case "ai":
		return 1 << 0, true
	}
	for i, tn := range navTypeNames {
		if q == tn || q == tn+"s" {
			return 1 << uint(i), true
		}
	}
	return 0, false
}

func navClassMatches(query string, objType uint8) bool {
	m, ok := navClassMask(strings.ToLower(strings.TrimSpace(query)))
	return ok && (m == 0xFFFF || (objType < 16 && m&(1<<objType) != 0))
}

type (
	navMem   interface{ Peek(xpr) (xps, error) }
	xlNavMem struct {
		x  *XL
		dl xtm
	}
)

func (m xlNavMem) Peek(reqs xpr) (xps, error) { return m.x.Peek(reqs, m.dl) }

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

func navLe(b []byte, off, n int) uint32 {
	if off < 0 || off+n > len(b) {
		return 0
	}
	if n == 2 {
		return uint32(navLE.Uint16(b[off:]))
	}
	return navLE.Uint32(b[off:])
}

func navV3(b []byte, off int) [3]float32 {
	return [3]float32{math.Float32frombits(navLe(b, off, 4)), math.Float32frombits(navLe(b, off+4, 4)), math.Float32frombits(navLe(b, off+8, 4))}
}
func navValidPtr(p uint32) bool          { return p >= 0x10000 && p < 0xF0000000 }

func navAnglesFromFwd(fwd [3]float32) (float32, float32) {
	return float32(math.Atan2(float64(fwd[1]), float64(fwd[0])) * navRad2Deg),
		float32(math.Asin(max(-1.0, min(1.0, float64(fwd[2])))) * navRad2Deg)
}

// navBearing computes signed bearing in [-180, 180] degrees relative to forward XY:
// positive = right, negative = left, 0 = straight ahead.
func navBearing(from, fwd, to [3]float32) (dist, deg float32, dir string) {
	dx, dy, dz := float64(to[0]-from[0]), float64(to[1]-from[1]), float64(to[2]-from[2])
	dist, fx, fy := float32(math.Sqrt(dx*dx+dy*dy+dz*dz)), float64(fwd[0]), float64(fwd[1])
	if math.Hypot(fx, fy) < 1e-6 {
		return dist, 0, "ahead"
	}
	ang := math.Atan2(dx*fy-dy*fx, dx*fx+dy*fy) * navRad2Deg // Z-up RH: fwd x up = (fy, -fx)
	deg, absA, side := float32(ang), math.Abs(ang), "left"
	switch {
	case absA < 5:
		dir = "ahead"
	case absA > 175:
		dir = "behind"
	default:
		if ang > 0 {
			side = "right"
		}
		dir = xsp("%.0f deg %s", absA, side)
	}
	return
}

func navPeekRange(m navMem, addr uint32, total int) ([]byte, bool, error) {
	if !navValidPtr(addr) || total <= 0 {
		return nil, false, nil
	}
	out := make([]byte, 0, total)
	reqs := make(xpr, 0, 16)
	for off := 0; off < total; {
		reqs = reqs[:0]
		for ; len(reqs) < 16 && off < total; off += 512 {
			reqs = append(reqs, PeekReq{addr + uint32(off), min(total-off, 512)})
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
	return out, len(out) == total, nil
}

func navResolveTagName(m navMem, tagArray, tagID uint32, cache map[uint16]string) string {
	if !navValidPtr(tagArray) || tagID == 0xFFFFFFFF {
		return ""
	}
	idx := uint16(tagID)
	if s, ok := cache[idx]; ok {
		return s
	}
	cache[idx] = ""
	if rawPtr, ok, _ := navPeekRange(m, tagArray+uint32(idx)*0x20+0x10, 4); ok {
		if raw, ok, _ := navPeekRange(m, navLe(rawPtr, 0, 4), 96); ok {
			for i, c := range raw {
				if c == 0 {
					raw = raw[:i]
					break
				}
				if c < 0x20 || c > 0x7E {
					return ""
				}
			}
			cache[idx] = string(raw)
		}
	}
	return cache[idx]
}

type navWorld struct {
	playerCtrl, objTab, objHdrBase, tagArray uint32
	objMax                                   int
	camPos, camFwd                           [3]float32
	cluster                                  int32
}

func navReadWorld(m navMem, playerIdx int) (navWorld, error) {
	var w navWorld
	obsAddr := navAddrObsBase + uint32(playerIdx)*navObsStride
	res, err := m.Peek(xpr{
		{Addr: navAddrPlayerCtrl, Len: 4},
		{Addr: navAddrObjTab, Len: 4},
		{Addr: obsAddr, Len: 0x2C}, // +0x00 pos float[3], +0x20 fwd float[3]
		{Addr: navAddrCluster, Len: 4},
		{Addr: navAddrTagArray, Len: 4},
	})
	if err != nil {
		return w, err
	}
	if len(res) != 5 {
		return w, xef("short peek response (%d/5)", len(res))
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
		hdr, ok, err := navPeekRange(m, w.objTab, 0x38)
		if err != nil {
			return w, err
		}
		if ok {
			w.objMax = min(int(navLe(hdr, 0x20, 2)), navMaxObjects)
			w.objHdrBase = navLe(hdr, 0x34, 4)
		}
	}
	return w, nil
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

func navReadPlayer(m navMem, w navWorld, playerIdx int, tagCache map[uint16]string) (NavPlayer, error) {
	yaw, pitch := navAnglesFromFwd(w.camFwd)
	p := NavPlayer{
		Player:     playerIdx,
		UnitHandle: "0xffffffff",
		Pos:        w.camPos,
		CamPos:     w.camPos,
		CamFwd:     w.camFwd,
		YawDeg:     yaw,
		PitchDeg:   pitch,
		Cluster:    w.cluster,
		Seat:       -1,
	}
	if !navValidPtr(w.playerCtrl) || !navValidPtr(w.objHdrBase) || w.objMax <= 0 {
		return p, nil
	}
	hb, ok, err := navPeekRange(m, w.playerCtrl+0x10+uint32(playerIdx)*0x40, 4)
	if err != nil || !ok {
		return p, err
	}
	handle := navLe(hb, 0, 4)
	p.UnitHandle = xsp("0x%08x", handle)
	datum, ok, err := navReadObj(m, w, handle, navDatumReadLen)
	if err != nil || !ok {
		return p, err
	}
	p.Tag = navResolveTagName(m, w.tagArray, navLe(datum, 0x00, 4), tagCache)
	// Use world bounding center (+0x50) so seated players report world position (not parent-relative +0x0C).
	p.Pos, p.Vel = navV3(datum, 0x50), navV3(datum, 0x18)
	p.Health = math.Float32frombits(navLe(datum, 0x90, 4))
	p.Shield = math.Float32frombits(navLe(datum, 0x94, 4))
	if vd, vok, _ := navReadObj(m, w, navLe(datum, 0xCC, 4), navSmallDatumLen); vok {
		p.Vehicle, p.Seat, p.InVehicle, p.Vel = navResolveTagName(m, w.tagArray, navLe(vd, 0x00, 4), tagCache), int16(navLe(datum, 0x2A0, 2)), true, navV3(vd, 0x18)
	}
	return p, nil
}

func navFindObjects(m navMem, w navWorld, p NavPlayer, query string, maxRadius float32, limit int, tagCache map[uint16]string) ([]NavObject, error) {
	if !navValidPtr(w.objHdrBase) || w.objMax <= 0 {
		return nil, nil
	}
	hdrBytes, ok, err := navPeekRange(m, w.objHdrBase, w.objMax*navObjHdrSize)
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
		off := i * navObjHdrSize
		s, ptr := uint16(navLe(hdrBytes, off, 2)), navLe(hdrBytes, off+8, 4)
		if h := uint32(s)<<16 | uint32(i); s != 0 && navValidPtr(ptr) && h != skipH {
			refs = append(refs, [2]uint32{h, ptr})
		}
	}
	qLow := strings.ToLower(strings.TrimSpace(query))
	classMask, isClassQ := navClassMask(qLow)
	var found []NavObject
	reqs := make(xpr, 0, 16)
	for i := 0; i < len(refs); i += 16 {
		reqs = reqs[:0]
		for _, r := range refs[i:min(i+16, len(refs))] {
			reqs = append(reqs, PeekReq{Addr: r[1], Len: navSmallDatumLen})
		}
		res, err := m.Peek(reqs)
		if err != nil {
			return nil, err
		}
		for k, r := range res {
			if r.Status != 0 || len(r.Data) < navSmallDatumLen {
				continue
			}
			objType := r.Data[0x64]
			if isClassQ && classMask != 0xFFFF && (objType >= 16 || classMask&(1<<objType) == 0) {
				continue
			}
			tagName := navResolveTagName(m, w.tagArray, navLe(r.Data, 0x00, 4), tagCache)
			if !isClassQ && !strings.Contains(strings.ToLower(tagName), qLow) {
				continue
			}
			pos := navV3(r.Data, 0x50)
			if pos == ([3]float32{}) {
				continue // attached child placeholder without world bounding center (e.g. mounted turret gun)
			}
			dist, deg, dir := navBearing(p.Pos, p.CamFwd, pos)
			if maxRadius > 0 && dist > maxRadius {
				continue
			}
			found = append(found, NavObject{
				Handle:     xsp("0x%08x", refs[i+k][0]),
				Type:       navTypeName(objType),
				Tag:        tagName,
				Pos:        pos,
				Dist:       dist,
				BearingDeg: deg,
				BearingDir: dir,
			})
		}
	}
	sort.Slice(found, func(i, j int) bool { return found[i].Dist < found[j].Dist })
	if limit > 0 && len(found) > limit {
		found = found[:limit]
	}
	return found, nil
}

func init() {
	regS("nav", "player position, facing, vehicle, and nearby objects", "xbx --ticket N nav [--player 0] | xbx --ticket N nav find QUERY [--limit 8] [--radius R]", `
Reads live Halo CE world navigation state over xl peeks (0 B XBE impact).
  xbx --ticket N nav                     player pos, yaw/pitch, velocity, health/shield, vehicle/seat, cluster
  xbx --ticket N nav find warthog        nearest loaded objects matching tag substring or class
                                         (biped, vehicle, weapon, equipment, scenery, device, all)

Exit codes: 0 ok; 1 unreadable/failed; 2 refused; 3 console down.`, func(fs xfs) xrun {
		playerIdx := fs.Int("player", 0, "local player index (0..3)")
		limit := fs.Int("limit", 8, "max results for nav find")
		radius := fs.Float64("radius", 0, "max distance in world units for nav find (0 = unlimited)")
		return func(c *Ctx, pos xss) int {
			if *playerIdx < 0 || *playerIdx > 3 {
				return c.Refuse("bad-player", "player index must be 0..3")
			}
			isFind := len(pos) > 0 && pos[0] == "find"
			query := ""
			if isFind {
				if len(pos) < 2 {
					return c.use("want: xbx nav find QUERY (e.g. warthog, vehicle, weapon, biped, all)")
				}
				query = strings.Join(pos[1:], " ")
			} else if len(pos) > 0 {
				return c.use("unknown subcommand " + pos[0] + " (want: xbx nav or xbx nav find QUERY)")
			}
			return c.withSession(func(s *Session) int {
				m := xlNavMem{x: s.X, dl: s.Deadline}
				tagCache := map[uint16]string{}
				w := mustS(navReadWorld(m, *playerIdx))
				p := mustS(navReadPlayer(m, w, *playerIdx, tagCache))
				f3 := func(v [3]float32, f string) string { return xsp(f, v[0], v[1], v[2]) }
				if !isFind {
					veh := "on foot"
					if p.InVehicle {
						veh = xsp("%s (seat %d)", p.Vehicle, p.Seat)
					}
					c.Detail = xsp("pos=(%s) yaw=%.0f", f3(p.Pos, "%.1f,%.1f,%.1f"), p.YawDeg)
					return c.okE(M{"ok": true, "player": p}, xsp("player %d (%s) pos=(%s) vel=(%s) yaw=%.1f pitch=%.1f\nhealth=%.2f shield=%.2f cluster=%d vehicle=%s\n",
						p.Player, p.UnitHandle, f3(p.Pos, "%.2f, %.2f, %.2f"), f3(p.Vel, "%.2f, %.2f, %.2f"), p.YawDeg, p.PitchDeg, p.Health, p.Shield, p.Cluster, veh))
				}
				objs, txt := mustS(navFindObjects(m, w, p, query, float32(*radius), *limit, tagCache)), ""
				for _, o := range objs {
					txt += xsp("%-10s %-36s %6.2f wu  bearing %-14s pos=(%s) [%s]\n", o.Type, o.Tag, o.Dist, o.BearingDir, f3(o.Pos, "%.2f, %.2f, %.2f"), o.Handle)
				}
				if txt == "" {
					txt = xsp("no loaded objects matching %q\n", query)
				}
				c.Detail = xsp("find=%q n=%d", query, len(objs))
				return c.okE(M{"ok": true, "query": query, "player": p, "objects": objs}, txt)
			})
		}
	})
}
