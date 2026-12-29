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
	navAddrObsBase    = uint32(0x00271550)
	navObsStride      = uint32(0x29C)
	navAddrPlayerCtrl = uint32(0x00276794)
	navAddrObjTab     = uint32(0x002FC6AC)
	navAddrCluster    = uint32(0x002FEDC4)
	navAddrTagArray   = uint32(0x0039CE24)
	navMaxObjects     = 2048
	navObjHdrSize     = 12
	navDatumReadLen   = 0x2A4 // covers up to +0x2A0 s16 seat
	navSmallDatumLen  = 0x70  // covers tag_id, pos, vel, world_center, radius, obj_type
)

var navTypeNames = []string{
	"biped", "vehicle", "weapon", "equipment", "garbage", "projectile",
	"scenery", "machine", "control", "light_fixture", "placeholder", "sound_scenery",
}

func navTypeName(t uint8) string {
	if int(t) < len(navTypeNames) {
		return navTypeNames[t]
	}
	return xsp("type_%d", t)
}

func navClassMatches(query string, objType uint8) bool {
	q := strings.ToLower(strings.TrimSpace(query))
	if q == "" || q == "all" || q == "*" {
		return true
	}
	if q == "device" || q == "devices" {
		return objType == 7 || objType == 8 || objType == 9
	}
	if q == "ai" {
		return objType == 0
	}
	tn := navTypeName(objType)
	return q == tn || q == tn+"s"
}

type navMem interface {
	Peek(reqs xpr) (xps, error)
}

type xlNavMem struct {
	x  *XL
	dl xtm
}

func (m xlNavMem) Peek(reqs xpr) (xps, error) {
	return m.x.Peek(reqs, m.dl)
}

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

func navLeU32(b []byte, off int) uint32 {
	if off < 0 || off+4 > len(b) {
		return 0
	}
	return binary.LittleEndian.Uint32(b[off : off+4])
}

func navLeU16(b []byte, off int) uint16 {
	if off < 0 || off+2 > len(b) {
		return 0
	}
	return binary.LittleEndian.Uint16(b[off : off+2])
}

func navLeF32(b []byte, off int) float32 {
	return math.Float32frombits(navLeU32(b, off))
}

func navValidPtr(p uint32) bool {
	return p >= 0x00010000 && p < 0xF0000000
}

func navAnglesFromFwd(fwd [3]float32) (yawDeg, pitchDeg float32) {
	yaw := math.Atan2(float64(fwd[1]), float64(fwd[0])) * 180.0 / math.Pi
	fz := float64(fwd[2])
	if fz > 1.0 {
		fz = 1.0
	} else if fz < -1.0 {
		fz = -1.0
	}
	pitch := math.Asin(fz) * 180.0 / math.Pi
	return float32(yaw), float32(pitch)
}

// navBearing computes signed bearing in [-180, 180] degrees relative to forward XY:
// positive = right, negative = left, 0 = straight ahead.
func navBearing(from, fwd, to [3]float32) (dist float32, deg float32, dir string) {
	dx, dy, dz := float64(to[0]-from[0]), float64(to[1]-from[1]), float64(to[2]-from[2])
	dist = float32(math.Sqrt(dx*dx + dy*dy + dz*dz))
	fx, fy := float64(fwd[0]), float64(fwd[1])
	flen := math.Hypot(fx, fy)
	if flen < 1e-6 {
		return dist, 0, "ahead"
	}
	fx /= flen
	fy /= flen
	dotFwd := dx*fx + dy*fy
	dotRight := dx*fy - dy*fx // Z-up RH: fwd x up = (fy, -fx)
	ang := math.Atan2(dotRight, dotFwd) * 180.0 / math.Pi
	deg = float32(ang)
	absA := math.Abs(ang)
	switch {
	case absA < 5.0:
		dir = "ahead"
	case absA > 175.0:
		dir = "behind"
	case ang > 0:
		dir = xsp("%.0f deg right", absA)
	default:
		dir = xsp("%.0f deg left", absA)
	}
	return dist, deg, dir
}

func navPeekRange(m navMem, addr uint32, total int) ([]byte, bool, error) {
	if !navValidPtr(addr) || total <= 0 {
		return nil, false, nil
	}
	const chunk = 512
	var reqs xpr
	for off := 0; off < total; off += chunk {
		n := total - off
		if n > chunk {
			n = chunk
		}
		reqs = append(reqs, PeekReq{Addr: addr + uint32(off), Len: n})
	}
	out := make([]byte, 0, total)
	for i := 0; i < len(reqs); i += 16 {
		end := i + 16
		if end > len(reqs) {
			end = len(reqs)
		}
		res, err := m.Peek(reqs[i:end])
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

func navResolveTagName(m navMem, tagArray uint32, tagID uint32, cache map[uint16]string) string {
	if !navValidPtr(tagArray) || tagID == 0xFFFFFFFF {
		return ""
	}
	idx := uint16(tagID & 0xFFFF)
	if s, ok := cache[idx]; ok {
		return s
	}
	entAddr := tagArray + uint32(idx)*0x20 + 0x10
	res, err := m.Peek(xpr{{Addr: entAddr, Len: 4}})
	if err != nil || len(res) != 1 || res[0].Status != 0 {
		cache[idx] = ""
		return ""
	}
	strPtr := navLeU32(res[0].Data, 0)
	if !navValidPtr(strPtr) {
		cache[idx] = ""
		return ""
	}
	res2, err := m.Peek(xpr{{Addr: strPtr, Len: 96}})
	if err != nil || len(res2) != 1 || res2[0].Status != 0 {
		cache[idx] = ""
		return ""
	}
	raw := res2[0].Data
	end := len(raw)
	for i, c := range raw {
		if c == 0 {
			end = i
			break
		}
		if c < 0x20 || c > 0x7E {
			end = 0
			break
		}
	}
	name := string(raw[:end])
	cache[idx] = name
	return name
}

type navWorld struct {
	playerCtrl uint32
	objTab     uint32
	objMax     int
	objHdrBase uint32
	tagArray   uint32
	camPos     [3]float32
	camFwd     [3]float32
	cluster    int32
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
	if res[0].Status == 0 {
		w.playerCtrl = navLeU32(res[0].Data, 0)
	}
	if res[1].Status == 0 {
		w.objTab = navLeU32(res[1].Data, 0)
	}
	if res[2].Status == 0 && len(res[2].Data) >= 0x2C {
		w.camPos = [3]float32{navLeF32(res[2].Data, 0x00), navLeF32(res[2].Data, 0x04), navLeF32(res[2].Data, 0x08)}
		w.camFwd = [3]float32{navLeF32(res[2].Data, 0x20), navLeF32(res[2].Data, 0x24), navLeF32(res[2].Data, 0x28)}
	}
	if res[3].Status == 0 {
		w.cluster = int32(navLeU32(res[3].Data, 0))
	}
	if res[4].Status == 0 {
		w.tagArray = navLeU32(res[4].Data, 0)
	}
	if navValidPtr(w.objTab) {
		hdr, ok, err := navPeekRange(m, w.objTab, 0x38)
		if err != nil {
			return w, err
		}
		if ok {
			w.objMax = int(navLeU16(hdr, 0x20))
			if w.objMax > navMaxObjects {
				w.objMax = navMaxObjects
			}
			w.objHdrBase = navLeU32(hdr, 0x34)
		}
	}
	return w, nil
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
	hRes, err := m.Peek(xpr{{Addr: w.playerCtrl + 0x10 + uint32(playerIdx)*0x40, Len: 4}})
	if err != nil || len(hRes) != 1 || hRes[0].Status != 0 {
		return p, err
	}
	handle := navLeU32(hRes[0].Data, 0)
	p.UnitHandle = xsp("0x%08x", handle)
	if handle == 0xFFFFFFFF {
		return p, nil
	}
	slot := int(handle & 0xFFFF)
	if slot >= w.objMax {
		return p, nil
	}
	entRes, err := m.Peek(xpr{{Addr: w.objHdrBase + uint32(slot)*navObjHdrSize, Len: navObjHdrSize}})
	if err != nil || len(entRes) != 1 || entRes[0].Status != 0 {
		return p, err
	}
	salt := navLeU16(entRes[0].Data, 0)
	datumPtr := navLeU32(entRes[0].Data, 8)
	if salt != uint16(handle>>16) || !navValidPtr(datumPtr) {
		return p, nil
	}
	datum, ok, err := navPeekRange(m, datumPtr, navDatumReadLen)
	if err != nil || !ok {
		return p, err
	}
	p.Tag = navResolveTagName(m, w.tagArray, navLeU32(datum, 0x00), tagCache)
	// Use world bounding center (+0x50) so seated players report world position (not parent-relative +0x0C).
	p.Pos = [3]float32{navLeF32(datum, 0x50), navLeF32(datum, 0x54), navLeF32(datum, 0x58)}
	p.Vel = [3]float32{navLeF32(datum, 0x18), navLeF32(datum, 0x1C), navLeF32(datum, 0x20)}
	p.Health = navLeF32(datum, 0x90)
	p.Shield = navLeF32(datum, 0x94)
	parentH := navLeU32(datum, 0xCC)
	if parentH != 0xFFFFFFFF {
		pslot := int(parentH & 0xFFFF)
		if pslot < w.objMax {
			pe, err := m.Peek(xpr{{Addr: w.objHdrBase + uint32(pslot)*navObjHdrSize, Len: navObjHdrSize}})
			if err == nil && len(pe) == 1 && pe[0].Status == 0 {
				if navLeU16(pe[0].Data, 0) == uint16(parentH>>16) {
					vPtr := navLeU32(pe[0].Data, 8)
					if navValidPtr(vPtr) {
						vd, vok, _ := navPeekRange(m, vPtr, navSmallDatumLen)
						if vok {
							p.Vehicle = navResolveTagName(m, w.tagArray, navLeU32(vd, 0x00), tagCache)
							p.Seat = int16(navLeU16(datum, 0x2A0))
							p.InVehicle = true
							p.Vel = [3]float32{navLeF32(vd, 0x18), navLeF32(vd, 0x1C), navLeF32(vd, 0x20)}
						}
					}
				}
			}
		}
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
	type slotRef struct {
		handle uint32
		ptr    uint32
	}
	var refs []slotRef
	for i := 0; i < w.objMax; i++ {
		off := i * navObjHdrSize
		salt := navLeU16(hdrBytes, off)
		ptr := navLeU32(hdrBytes, off+8)
		if salt == 0 || !navValidPtr(ptr) {
			continue
		}
		h := (uint32(salt) << 16) | uint32(i)
		if xsp("0x%08x", h) == p.UnitHandle {
			continue
		}
		refs = append(refs, slotRef{handle: h, ptr: ptr})
	}
	qLow := strings.ToLower(strings.TrimSpace(query))
	isClassQ := qLow == "" || qLow == "all" || qLow == "*" || qLow == "device" || qLow == "devices" || qLow == "ai"
	for _, tn := range navTypeNames {
		if qLow == tn || qLow == tn+"s" {
			isClassQ = true
			break
		}
	}
	var found []NavObject
	for i := 0; i < len(refs); i += 16 {
		end := i + 16
		if end > len(refs) {
			end = len(refs)
		}
		var reqs xpr
		for _, r := range refs[i:end] {
			reqs = append(reqs, PeekReq{Addr: r.ptr, Len: navSmallDatumLen})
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
			if isClassQ && !navClassMatches(qLow, objType) {
				continue
			}
			tagID := navLeU32(r.Data, 0x00)
			tagName := navResolveTagName(m, w.tagArray, tagID, tagCache)
			if !isClassQ && !strings.Contains(strings.ToLower(tagName), qLow) {
				continue
			}
			pos := [3]float32{navLeF32(r.Data, 0x50), navLeF32(r.Data, 0x54), navLeF32(r.Data, 0x58)}
			if pos[0] == 0 && pos[1] == 0 && pos[2] == 0 {
				continue // attached child placeholder without world bounding center (e.g. mounted turret gun)
			}
			dist, deg, dir := navBearing(p.Pos, p.CamFwd, pos)
			if maxRadius > 0 && dist > maxRadius {
				continue
			}
			found = append(found, NavObject{
				Handle:     xsp("0x%08x", refs[i+k].handle),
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
				if !isFind {
					veh := "on foot"
					if p.InVehicle {
						veh = xsp("%s (seat %d)", p.Vehicle, p.Seat)
					}
					txt := xsp("player %d (%s) pos=(%.2f, %.2f, %.2f) vel=(%.2f, %.2f, %.2f) yaw=%.1f pitch=%.1f\nhealth=%.2f shield=%.2f cluster=%d vehicle=%s\n",
						p.Player, p.UnitHandle, p.Pos[0], p.Pos[1], p.Pos[2], p.Vel[0], p.Vel[1], p.Vel[2],
						p.YawDeg, p.PitchDeg, p.Health, p.Shield, p.Cluster, veh)
					c.Detail = xsp("pos=(%.1f,%.1f,%.1f) yaw=%.0f", p.Pos[0], p.Pos[1], p.Pos[2], p.YawDeg)
					return c.okE(M{"ok": true, "player": p}, txt)
				}
				objs := mustS(navFindObjects(m, w, p, query, float32(*radius), *limit, tagCache))
				txt := ""
				if len(objs) == 0 {
					txt = xsp("no loaded objects matching %q\n", query)
				} else {
					for _, o := range objs {
						txt += xsp("%-10s %-36s %6.2f wu  bearing %-14s pos=(%.2f, %.2f, %.2f) [%s]\n",
							o.Type, o.Tag, o.Dist, o.BearingDir, o.Pos[0], o.Pos[1], o.Pos[2], o.Handle)
					}
				}
				c.Detail = xsp("find=%q n=%d", query, len(objs))
				return c.okE(M{"ok": true, "query": query, "player": p, "objects": objs}, txt)
			})
		}
	})
}
