"""#558 S2: scene_save records the held weapon and its zoom level, scene_load reads them back, reports a difference and steps the zoom with the zoom button. The real scene_save /
scene_load / _weapon_state / _restore_zoom / _datum / _object / _u32 / _u16 run over a scripted console memory (only the peek replies and the pad press are supplied; the press
moves the scripted zoom word by the game's next-level rule, the way weapon_zoom_next_level 0xBEA30 does)."""
import json
import struct
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / 'tools'))
import hw

PC, OBJT, DATA = 0x500000, 0x600000, 0x610000         # player_control_globals block, object table, its element data
UNIT, WEAP = 0x00010003, 0x00020005                    # salt 1 index 3, salt 2 index 5
UNIT_O, WEAP_O = 0x700000, 0x710000
PISTOL, RIFLE = 0xE1E00001, 0xE1E00002


class Memory:
    """the console's memory: sparse bytes; a read of an address nothing was put at is an error (the code must not wander)"""
    def __init__(s): s.b = {}
    def put(s, a, data):
        for i, x in enumerate(data): s.b[a + i] = x
    def peek(s, a, n):
        try: return bytes(s.b[a + i] for i in range(n))
        except KeyError as e: raise AssertionError('read of unscripted memory 0x%X+%d' % (a, n)) from e
    def zoom(s, level=None):
        if level is not None: s.put(PC + 0x10 + 0x24, struct.pack('<h', level))
        return struct.unpack('<h', s.peek(PC + 0x10 + 0x24, 2))[0]


def world(weapon=PISTOL, slot=0, zoom=-1, unit=UNIT):
    m = Memory(); hw_o = hw
    m.put(hw_o.PCONTROL, struct.pack('<I', PC)); m.put(hw_o.OBJECTS, struct.pack('<I', OBJT))
    hd = bytearray(0x18); struct.pack_into('<h', hd, 0, 64); struct.pack_into('<I', hd, 0x14, DATA); m.put(OBJT + 0x20, bytes(hd))
    for h, o in ((UNIT, UNIT_O), (WEAP, WEAP_O)):                                  # object header entries: salt u16, ..., type byte +3, object pointer +8
        e = bytearray(12); struct.pack_into('<H', e, 0, h >> 16); e[3] = 0 if h == UNIT else 2; struct.pack_into('<I', e, 8, o); m.put(DATA + (h & 0xFFFF) * 12, bytes(e))
    ent = bytearray(0x28); struct.pack_into('<I', ent, 0, unit); struct.pack_into('<h', ent, 0x24, zoom); m.put(PC + 0x10, bytes(ent))
    ub = bytearray(0x2A8 + 16 - 0x2A2); struct.pack_into('<h', ub, 0, slot)
    for i in range(4): struct.pack_into('<I', ub, 6 + 4 * i, WEAP if i == 0 else 0xFFFFFFFF)
    m.put(UNIT_O + 0x2A2, bytes(ub)); m.put(WEAP_O, struct.pack('<I', weapon))
    return m


def next_level(level, count):                           # weapon_zoom_next_level (ledger 0xBEA30)
    return 0 if level < 0 or level > count - 1 else (level + 1 if level < count - 1 else -1)


class Weapon558(unittest.TestCase):
    def setUp(s):
        s.tmp = tempfile.TemporaryDirectory(); s.addCleanup(s.tmp.cleanup); s.old = (hw.AG, hw.DRY, hw.DEADLINE); hw.AG = s.tmp.name; hw.DRY = None; hw.DEADLINE = None
        s.addCleanup(lambda: (setattr(hw, 'AG', s.old[0]), setattr(hw, 'DRY', s.old[1]), setattr(hw, 'DEADLINE', s.old[2])))
        s.mem = world(); s.listed = []; s.paused = False; s.presses = []; s.count = 3; s.stuck = False
        core = {'map': 'c40', 'build': 'b1', 'difficulty': 1, 'pos': [1.0, 2.0, 3.0], 'yaw': 0.5, 'pitch': 0.0}
        def root_ls(): return (list(s.listed), False)
        def copy(op, name): s.listed[:] = [(hw.scene_file(name), str(hw.CORE_SIZE))]; return {'seconds': 1.0, 'value': hw.CORE_SIZE, 'via': 'test'}
        def press(buttons='', frames=6, release=6, **k):
            s.presses.append(buttons)
            if not s.stuck: s.mem.zoom(next_level(s.mem.zoom(), s.count))
            return {'pressed': [buttons]}
        def load(expect=None, tol=0.01): return {'after': {'pos': [1.0, 2.0, 3.0], 'yaw': 0.5, 'pitch': 0.0}, 'error_to_expect': 0.0, 'notes': []}
        for n, v in (('need', lambda *a: None), ('log', lambda *a, **k: None), ('_room', lambda *a, **k: None), ('_u8', lambda a: 0), ('_root_ls', root_ls),
                     ('_in_game', lambda: {'screen': 'game', 'map': 'c40', 'build': 'b1', 'paused': s.paused}), ('core_save', lambda: core),
                     ('_scene_copy', copy), ('_slot_put', lambda r: None), ('set_deathless', lambda on=True: {'on': on}), ('status', lambda: {}),
                     ('_view', lambda *a, **k: {'screen': 'game'}), ('_snap', lambda *a, **k: {'paused': s.paused}), ('core_load', load),
                     ('_peek', lambda a, n: s.mem.peek(a, n)), ('press', press)):
            p = mock.patch.object(hw, n, v); p.start(); s.addCleanup(p.stop)

    def test_state_reads_the_ledger_chain(s):
        s.mem = world(RIFLE, 0, 1); s.assertEqual(hw._weapon_state(), {'weapon': RIFLE, 'slot': 0, 'zoom': 1})
        s.mem = world(unit=0xFFFFFFFF); s.assertEqual(hw._weapon_state(), {'weapon': None, 'slot': None, 'zoom': None})
        s.mem = world(slot=-1, zoom=-1); s.assertEqual(hw._weapon_state(), {'weapon': None, 'slot': -1, 'zoom': -1})

    def test_save_writes_the_keys_and_load_of_a_matching_game_reports_nothing(s):
        s.mem.zoom(1); out = hw.scene_save('t558')
        s.assertEqual({k: out['record'][k] for k in ('weapon', 'slot', 'zoom')}, {'weapon': PISTOL, 'slot': 0, 'zoom': 1})
        s.assertEqual(hw._scenes()['t558']['zoom'], 1)                          # in hw_scenes.json
        L = hw.scene_load('t558', deathless=False)
        s.assertIs(L['weapon']['match'], True); s.assertEqual(s.presses, []); s.assertFalse(any('zoom' in n or 'weapon' in n for n in L['notes']), L['notes'])

    def test_load_reports_a_zoom_difference_and_restores_it_with_presses(s):
        s.mem.zoom(2); hw.scene_save('t558'); s.mem.zoom(-1)                    # saved at level 2, the game came up unzoomed: -1 -> 0 -> 1 -> 2
        L = hw.scene_load('t558', deathless=False)
        s.assertEqual(s.presses, [hw.ZOOM_BUTTON] * 3); s.assertEqual(s.mem.zoom(), 2)
        s.assertTrue(any('zoom saved 2, now -1' in n for n in L['notes']), L['notes']); s.assertTrue(any('zoom restored to 2 with 3' in n for n in L['notes']), L['notes'])
        s.assertIs(L['weapon']['match'], True); s.assertEqual(L['weapon']['zoom_restore']['presses'], 3)

    def test_zoom_wraps_through_unzoomed(s):
        s.mem.zoom(0); hw.scene_save('t558'); s.mem.zoom(2)                     # 2 -> -1 -> 0
        hw.scene_load('t558', deathless=False); s.assertEqual(len(s.presses), 2); s.assertEqual(s.mem.zoom(), 0)

    def test_a_press_that_changes_nothing_stops_and_is_reported(s):
        s.mem.zoom(1); hw.scene_save('t558'); s.mem.zoom(-1); s.stuck = True
        L = hw.scene_load('t558', deathless=False)
        s.assertEqual(len(s.presses), 1); s.assertIs(L['weapon']['match'], False); s.assertTrue(any('zoom NOT restored' in n for n in L['notes']), L['notes'])

    def test_a_paused_game_is_reported_not_pressed(s):
        s.mem.zoom(1); hw.scene_save('t558'); s.mem.zoom(-1); s.paused = True
        L = hw.scene_load('t558', deathless=False)
        s.assertEqual(s.presses, []); s.assertTrue(any('paused' in n and 'not restored' in n for n in L['notes']), L['notes'])

    def test_another_weapon_is_reported_and_the_zoom_is_left_alone(s):
        s.mem.zoom(1); hw.scene_save('t558'); s.mem = world(RIFLE, 0, -1)
        L = hw.scene_load('t558', deathless=False)
        s.assertEqual(s.presses, []); s.assertIs(L['weapon']['match'], False); s.assertTrue(any('weapon saved id %d' % PISTOL in n for n in L['notes']), L['notes'])

    def test_an_old_scene_without_the_keys_loads_unchanged(s):
        hw._scenes_set('old558', {'map': 'c40', 'build': 'b1', 'difficulty': 1, 'pos': [1.0, 2.0, 3.0]}); s.listed.append((hw.scene_file('old558'), str(hw.CORE_SIZE)))
        s.mem = Memory()                                                        # any read would fail: the old scene reads nothing
        L = hw.scene_load('old558', deathless=False); s.assertNotIn('weapon', L); s.assertEqual(s.presses, [])


if __name__ == '__main__':
    unittest.main()
