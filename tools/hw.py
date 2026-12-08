#!/usr/bin/env python3
"""hw.py - the one shared console for many agents: a lease (L0) + primitives (L1) over the xbox_agent mailbox.
Run from mod/ in the PC's Linux VM (stdlib only, Python 3.10). Every command prints one JSON object
({"ok": true, "result": ...} or {"ok": false, "error": ..., "sent": ...}, exit 1) inside one ~170 s shell call.

  python3 tools/hw.py --owner w5 lease acquire task=003 [ttl=600] [--force]  -> prints a token: export HW_TOKEN=<it>
  python3 tools/hw.py --owner w5 --token T lease renew [ttl=600] | release | status
  python3 tools/hw.py --owner w5 --token T state | inflight | log [N] | assumptions
  python3 tools/hw.py --owner w5 --token T ensure_build v2.15-telem96 [retry=true] [--boot-strict]   deploy only if the build differs
                          (#311: the result has `boots` and `back_after_s`; > 2 boots or > 30 s back prints a WARN, --boot-strict fails before the promote)
                          (#72: the agent refuses, nothing uploaded, when D:\\good.xbe is the same build, unknown or banned; refuses to launch an
                          upload whose crc / byte count the console does not confirm; a failed deploy logs D:\\h720boot.flg. good_build = what
                          good.xbe is; set_good TAG = install a known build as the fallback; the default build must be a fresh build of main)
  python3 tools/hw.py ls [path=]  /  rm NAME[,NAME...]   (#517: ls pages through the whole folder over the telemetry link; rm is jobs only: each file is archived to archive/console-1207/ over 'G', then deleted by the console's 'D', no reboot; needs a dev build with #517)
  python3 tools/hw.py --owner w5 --token T deploy_fault TAG [fault=tail|short]   (#86, hw-bridge jobs only: a damaged upload as D:\\fault_test.xbe that must be refused)
  python3 tools/hw.py release_orphan JOB   (#275, bridge jobs only: the bridge frees the lease a FINISHED job JOB (any ticket) left behind, before it starts the next job)
  python3 tools/hw.py release_stale   (#111, bridge jobs only, no token: release a lease whose holder job ended, if that lease was taken by a job of this job's ticket)
  python3 tools/hw.py --owner w5 --token T to_game b30 [easy] [fresh=true] [via=auto|highlight|menu|pc] [load_after=drawn|early]   any state -> the map, ticking
                          (task 164: via=auto everywhere = the real menus from the ui map / title, a PC load_map inside a level)
  python3 tools/hw.py --owner w5 --token T pause | resume       game_speed 0 / 1 (no menu); --start-pause: START menu
  python3 tools/hw.py ... move LX LY TICKS [port=N] [--sample N] | look RX RY TICKS [port=N] | buttons A,X [FRAMES] [port=N]
                          (sticks -32768..32767; ly > 0 forward, rx > 0 turns right (yaw falls), ry > 0 lowers the pitch
                          (invert off, W3); port 0..3, default 0; --sample is port 0 only)
  python3 tools/hw.py ... vpad ports=0,3 [exclusive=3] | vpad off | pads       virtual pads on empty ports (task 023; telem / pta builds)
  python3 tools/hw.py ... peek ADDR|SYM [LEN] | poke ADDR|SYM HEX [--no-verify] [--allow-guarded] [--code]
                          (--code = GAME CODE: the agent writes with CR0.WP cleared; without it a poke into the read-only image code
                           0x11000..0x180E40 / 0x1AF3E0..0x1CF4E0 or read-only data (.rdata, DOLBY) is refused here, it would fault
                           the console; telem / study / ptagent builds)
  python3 tools/hw.py ... player | core-save | core-load [expect=X,Y,Z] [tol=0.01]   (one core slot per console!)
  python3 tools/hw.py ... ls [PATH] | get NAME [local=mod/...] [overwrite=true] | put LOCAL NAME [overwrite=true]
  python3 tools/hw.py ... scene-put NAME [local=mod/telemetry/scenes/NAME.bin] [overwrite=true]   PC -> D:\\scene_NAME.bin (telem builds)
  python3 tools/hw.py ... scene-load NAME [expect=X,Y,Z] [tol=0.01] [deathless=true] | scene-save NAME [overwrite=true] [from_slot=true] | scene-get NAME [local=] | scene-ls
  python3 tools/hw.py ... scene-prepare NAME [expect=X,Y,Z] [tol=0.01] [via=auto] [deathless=true]   jobs: map setup + scene-load, one core failure retry
  python3 tools/hw.py ... wait-map [timeout=60]   wait (bounded, passive) until the console reports a map other than ui (#328: after a redeploy, before scene-load)
  python3 tools/hw.py ... deathless [on=true|false] | relaunch [name=dev.xbe]   (task 164: scene-load sets deathless, lease release restores it;
                          relaunch = the kexec relaunch, back on the title)
  python3 tools/hw.py ... screenshot [fetch=true] | capture SECONDS | health | recover [--allow-reset]
  python3 tools/hw.py ... shots status | shots prune keep=N       (task 033a: screenshot folder bookkeeping; the console deletes the oldest down to N)
  python3 tools/hw.py ... burst arm [k=16] [crop=512x288[+X+Y]] [stride=1] [src=hook|final|both|hook+g0|both+g0] | burst trigger [wait=true]
                          | burst status | burst cancel | burst rm n=NNNN | burst fetch [n=NNNN] [local=mod/telemetry/burst/NNNN]
                          (task 024, telem / pta builds: K consecutive frames -> D:\\burst\\NNNN\\; fetch is resumable; task 027: +g0 = also the
                          camera + occ_zb per frame, gNN.raw, telem / study builds only: tools/aa_eval/g0_register.py)
  python3 tools/hw.py ... seam on | seam off | seam cmd mode=rebuild|probe|sweep|reset|reload
                          | seam set mode=src|sigma|kov|cap|dbg|np|lmin|kb|ko|bud|bus|reuse|flags|pre|arkb|swus|k3|k3th|pkb|mbud|tca|tcoff|mbat|pmc|pmc1|tcfd|nopf|hoff|ctr*|sbud|sb* v=X | seam phase x=PX y=PY | seam status
                          | seam fetch mode=probe|sweep [local=FILE.json] | seam slog [clear] (task 061: the skip log, batched tag peeks)
                          (tasks 031/054, telem builds: SEAM BSP + rigid, src/seam.c (the AA menu selects g_seam_on in every flavour); offline verdicts:
                          tools/aa_eval/seam_eval.py)
  python3 tools/hw.py ... occ status | occ cls off|on | occ key sid|fp|old|full | occ reset
                          (BUG-029, telem / pta / study builds: A/B pokes of the env cull's range cache. `occ cls off` = no range / chunk classification
                          (occ_cls_off = 1; the per-triangle test stays) to A/B the d20 flash; `occ key` = the range-cache key (sid = exact BSP surface identity, fp = the fingerprint, old = the
                          perf79 key, full = whole-list hash + snapshot compare) and `status` reads lookup / hit / false-hit / fallback counters; `reset` zeroes them)
  python3 tools/hw.py ... vsm     (task 030, any agent build: the hw 0..7 mirror g_vsm / g_vsm_win / g_vsm_inf, compared with the D3D shadow)
  python3 tools/hw.py ... guard [on=true|false]   (BUG-025: the agent's unattended 'E' 'X' relaunch on a hung game thread)
  python3 tools/hw.py ... hang-test confirm=true   (BUG-025 experiment, telem builds since BUG-025: deliberate game-thread hang;
                  `health` on a hung console also reads the telem breadcrumbs `where` (step + the last 8 PC datagrams) via epeek)
  python3 tools/hw.py ... [--expect S] run --  ARGS...   a measure tool under the lease + log
Read-only peeks / listings are retried twice on the agent's "no reply" (UDP loss); a write is never re-sent blindly. #266: a plain data poke
(poke(resend=True) only: an opt-in) whose reply is lost waits <= 5 s and peeks the target: bytes = the intended value -> applied, success
(logged `poke reply lost, verified by peek`); bytes = the old value -> sent once more, verified; anything else, or a second loss -> the error. Code pokes, guarded
addresses and every poke that does not pass resend=True (the default: command pokes the game consumes or resets, so a peek cannot prove the result) are never recovered.
Opted in (plain data the game neither consumes nor resets): PLAYER_COUNT in _reset_split / _set_split, DEATHLESS in set_deathless (to_game, scene_prepare).
Owner / token: --owner / --token or env HW_OWNER / HW_TOKEN. Unknown flags or arguments are an error (nothing sent).
--dry-run [--assume title|menu|game:b30|paused:b30|menupaused:b30|hung|offline]: play the command against the
built-in console model (Sim), list the agent_cmd.py calls; nothing is sent, no lease or log is written.
--budget S (default 150, max 160; job mode HW_JOB=1: max 900 and long steps carry their own deadline): wall time of this call. A command that would not finish inside the budget or the lease is
NOT SENT. A sent command without a result in time fails as "sent, outcome unknown": do NOT re-run it blindly, check
`inflight` and `state` first. Only ensure_build resumes: run it again and it attaches to the running deploy.
Console down (hard lock / no network / hang only a reset clears): ../agent/hw_console_down.json latches it; every
command and acquire then fails with exit 3 "CONSOLE DOWN: needs the owner"; state / health probe at most once a
minute across agents; `hw.py --owner pm console-up --note "..." --confirm-owner-reset` (PM, after the owner reset it),
or `console-up --self-recovered --note "..."`: pings the console NOW (2 answers >= 2 s apart, same build + boot id, presents advancing)
and decides by the boot id (task 198; without one it refuses): same boot = link gap (exit 0), another boot + a crash record naming
the latched boot = crash + reboot (exit 4); another boot without one, or anything ambiguous, is refused (exit 1: owner only, --confirm-owner-reset).
Console-behaviour assumptions: ASSUMPTIONS below (`assumptions` prints them). Lease design: tools/README.md.
"""
import glob, hashlib, json, math, os, re, shutil, socket, struct, sys, threading, time, uuid, zlib
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import deploy_safety as DS                          # #72: the pure deploy checks (fallback, default build, boot record)

MOD = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
AG = os.environ.get('HW_AGENT_DIR') or os.path.join(os.path.dirname(MOD), 'agent')
LEASE = os.environ.get('HW_LEASE')                 # default AG/hw_lease.json; records in <lease minus .json>.d/
OWNER, TOKEN = os.environ.get('HW_OWNER'), os.environ.get('HW_TOKEN')
TS = float(os.environ.get('HW_TIME_SCALE', 1))    # console waits x TS (tests, dry-run); lease times are never scaled
TTL, BUDGET = 600, 150.0                           # ttl must be >= 2 x BUDGET (one CLI call)
VOID_AGE = 10.0                                    # an empty lease record older than this (by mtime): its writer died
MARGIN = 10.0                                      # s of lease left over after any command
CAPTURE_PIECE, DEPLOY_WAIT = 110.0, 400            # capture piece (fits one default call), deploy_net wait (s)
DEPLOY_STEP_CAP_S = 300.0                          # #529: in a job one deploy step (a send, or an attach) waits at most this long (x TS), then ends as Pending: `ensure_build again attaches` (r5e: a hung deploy ate a whole job)
SNAP_IO_S = 2.0                                    # real s added to a status.json snapshot window (mount latency)
MAILBOX_S = float(os.environ.get('HW_MAILBOX_S', 5.0))                                   # real s on top of every command's wait, never scaled by TS: the agent's
                                                   # inbox poll (0.5 s) + read delay (0.2 s) + result write + 10-50 ms per
                                                   # file op on the PC mount + the status / log reads around a send
PROBE_EVERY = 60.0                                 # latched: one read-only state / health per this many s (all agents)
DRY = None                                         # a Sim: --dry-run (agent commands printed, not sent)
CALLS = []                                         # dry-run: the agent_cmd.py lines
JOB_END = float(os.environ['HW_JOB_END']) if os.environ.get('HW_JOB_END') else None   # #71: the bridge job's hard end: no command is sent past it
JOB_SOFT = float(os.environ['HW_JOB_SOFT']) if os.environ.get('HW_JOB_SOFT') else JOB_END   # (S6) work deadlines stop here; a script that lifts DEADLINE for its restore has until JOB_END
DEADLINE = JOB_SOFT                                # CLI: wall clock end of this invocation
JOB = os.environ.get('HW_JOB') == '1'              # task 164: a hw-bridge job / job runner (no ~170 s shell call around it): long
                                                   # steps carry their own deadline (_step_deadline), --budget up to JOB_BUDGET_MAX
JOB_BUDGET_MAX = 900.0
DEATHLESS = 0x2FAB50                               # u8 1 = the player takes no damage (sweep jobs since task 067; task 164: scene-load sets it)
ALLOW_GUARDED = START_PAUSE = False
GUARD = (0x2E40C0, 0x2E4300)                       # player settings + pointers: never poke wholesale (HW crash 10-24)
# the stock image's READ-ONLY code (XBE section flags without 'writable': .text 0x16, XNET 0x26, BINK* 0x36 / 0x16 / 0x6; re/names.tsv
# xbe_text_section / xbe_xnet_section). A plain `poke` into it FAULTS the console (HW 11-23: write fault at 0x71D00 inside the agent's poke
# handler; CR0.WP is set); `poke ADDR HEX --code` is the agent's code poke (K packet). The read-only data sections .rdata and DOLBY
# (flags 0x6; xbe_rdata_section / xbe_dolby_section) are refused the same way (src/dev/telem.c tl_ro has the same four ranges).
CODE_RANGES = ((0x11000, 0x180E40), (0x1AF3E0, 0x1CF4E0), (0x1D6620, 0x1F1250), (0x3A5FA0, 0x3ACD38))
CODE_MAX = 0x1F1260                                # the console's code poke accepts [0x10000, CODE_MAX) (telem.c TL_CODE_LO / TL_CODE_HI)
REQ, GAME_GLOBALS, GAME_TIME = 0x2E36CC, 0x27629C, 0x2F8CA0           # the retail RE notes 2c / 2d
PLAYERS_G, PLAYERS, OBJECTS, PCONTROL = 0x2FAD20, 0x2FAD28, 0x2FC6AC, 0x276794   # the retail RE notes 2d player chain
CINE, BSP, CAMERA = 0x2F9138, 0x1F845C, 0x271550                        # [[CINE]+9] cutscene, word BSP, observer cam 0
CORE_SAVE, CORE_LOAD, CORE_SIZE = 0x2E36B5, 0x2E36B6, 0x345000          # request bytes; d:\core\core.bin size
CORE_FILE = 'core\\core.bin'                                           # the ONE core slot of the console (D:\core\core.bin)
HANDLES, WAS_CONN, FAKE_H = 0x276A4C, 0x2E4674, 0x7AD00001              # task 023: Halo's XInput handles (ports 0-3), "was connected" bytes, fake handle of port 0 (+ port)
PLAYER_COUNT, JOIN_LIST = 0x207700, 0x2E41B4                            # s16 local players of the next game start; s16[4] join list (port of each joined player, -1 none)
VP_SYM, VP_SIZE = 'telem_vp', 84                                        # telem.c struct tl_vp: mask, excl, want, rsv, 4 x {u16 n, gamepad[18]}
SYMS = {k: int(v, 0) for k, _, v in (kv.partition('=') for kv in os.environ.get('HW_SYMS', '').split(',') if kv)}   # symbol -> address, ahead of the build's map (the Sim sets its own; tests: HW_SYMS=telem_vp=0x3F1000)
GET_KBS, PUT_KBS = 40.0, 40.0                                          # planning rates for get / put (KB/s; results report the real one)
MOUNT_S_PER_MB = float(os.environ.get('HW_MOUNT_S_PER_MB', 2.0))        # real s per MB the agent's file write / read may
                                                                       # cost on its side (never scaled by TS; tests measure it)
MIN_PONGS = 3                                                          # a speed verify gives up only after this many pongs
INI_SIZE = 4000                                                            # #417: FX_INI_SIZE (src/fsx.c)
INI_NAME = 'halo_hd.ini'                                                  # #417: the one ini `put` may write (backup first)
NAME_OK = re.compile(r'[A-Za-z0-9_.-]{1,47}')                          # the console's upload name rule (telem.c tl_upload)
SCENE_OK = re.compile(r'[A-Za-z0-9_-]{1,32}')                           # task 014: a scene name (telem.c tl_scene); the file is D:\scene_<name>.bin
SCENE_LOCAL = 'mod/telemetry/scenes'                                  # default PC folder of scene fixtures (git-ignored, )
COPY_WAIT = 40                                                        # console s allowed to a scene copy (3.4 MB read + write + rename; the agent waits 30)
READ_ONLY = ('peek', 'peek_many', 'dir')                               # retried on "no reply"; nothing else is
LINK_SAFE = READ_ONLY + ('get', 'ping', 'eping', 'epeek')              # #439: idempotent reads: sent again after a console link drop that recovers within LINK_BOUND_S. press / poke / put / ensure_build / ... never are
LINK_BOUND_S = 20.0                                                    # #439: console s a drop may last: the agent logs 11-46 drops an hour, each back in 1-4 s
LINK_RETRIES = 2                                                       # #439: link-drop resends of one call
LINK_FRESH_S = 4.0                                                     # #439: the console counts as heard again when its last datagram is this young (pongs come every 2 s)
LINK_PLAN_DROPS = 2                                                    # #439: link drops the fit check allows for in one job (a drop every 1.5-5 min, each back in 1-4 s: the allowance is per job, not per command)
LINK_RETRY_S = LINK_BOUND_S + 15.0                                     # #439: what the fit check adds per drop (x LINK_PLAN_DROPS per job): the wait for the link + one more get / peek (p95 gap ~15 s)
DIFFS = ['easy', 'normal', 'heroic', 'legendary']
BUTTONS = 'UP DOWN LEFT RIGHT START BACK L3 R3 A B X Y BLACK WHITE LT RT'.split()

# Every console / environment behaviour hw.py relies on: status verified (date + how) / refuted / unverified.
def _A(status, text, how=None): return dict(status=status, text=text, how=how)
ASSUMPTIONS = {
    'ui_map':      _A('verified', 'title screen and main menu are both the ui map (pong map "ui", map_type 2)', 'W3 10-25'),
    'title_req':   _A('refuted', 'OLD: 0x2E36CC = 1 marks a request pending on the title. Static RE (10-25): main_map_change '
                      '0xBBDC0 sets 0x2E36CC = "next game started by map_name" (read at game start 0xBCDB5 -> 0x31F30, '
                      'which applies the new-game settings such as difficulty); only the menu\'s own campaign starts clear '
                      'it (0xBD33F, 0xD392A). The real request is 0x2E369D (main loop 0xBD5DD -> 0xBCF10), set only when '
                      'game time is initialized and running/paused and word 0x2E3684 (game connection) is 0',
                      'W3 10-25: 1 on the ui map before any load and still 1 in game after it'),
    'req_clears':  _A('refuted', 'OLD: 0x2E36CC goes back to 0 when the load starts (see title_req)', 'W3 10-25'),
    'title_load':  _A('unverified', 'title vs main menu is not visible in the pong or a known byte: state reports both as '
                      '"menu". On the title a load_map is not taken (HW 10-24, DESIGN_HISTORY) and START there processes '
                      'it: to_game presses START once, only when a load_map failed while the console sat on the ui map'),
    'menu_load':   _A('verified', 'load_map from the main menu (W3) or a running level (sweeps) works without input', 'W3 10-25 from ui'),
    'ticks_pause': _A('verified', 'pong ticks (game time +0xC) stop while paused; presents keep counting', 'W3 10-25'),
    'game_speed':  _A('verified', 'float [[0x2F8CA0]+0x18] is 1.0 in play; 0.0 stops the ticks with no menu over the '
                      'scene (the ticks may run on ~2 s while the game-time accumulator drains, e.g. after a core_load: pause / resume '
                      'wait up to 6 s for flat / moving ticks); 1.0 resumes; a game start writes 1.0 (0xFA625, static)',
                      'W3 10-25 + RE; drain: task 003 HW 10-26'),
    'start_menu':  _A('unverified', 'START in game toggles the pause menu (used only with --start-pause)'),
    'difficulty':  _A('verified', 'word [0x27629C]+0xE = difficulty of the running game (0 easy .. 3)', 'W3 10-25 (0 after easy)'),
    'split':       _A('refuted', 'OLD: 0x2E36BA = 1 means split screen', 'W3 10-25: 1 on the ui map, 0 after a 1-player load'),
    'players':     _A('verified', 'word [[0x2FAD20]+0x24] = local player count (1 = no split screen); to_game reloads '
                      'when it is not 1', 'W3 10-25: 1 after the b30 load; the retail RE notes 2d'),
    'chain':       _A('verified', 'player chain of the retail RE notes 2d (handles, salts, object +0xC pos, +0x18 vel, +0x1EC aim, '
                      '+0x90/+0x94 health/shield, [[0x276794]+0x1C/+0x20] yaw/pitch)', 'W3 10-25 checks 1-4'),
    'sticks':      _A('verified', 'ly > 0 walks forward along yaw; rx > 0 turns right (yaw decreases); ry > 0 LOWERED '
                      'the pitch with invert byte 0x2E40FB = 0', 'W3 10-25'),
    'core':        _A('verified', 'in game, byte 0x2E36B5 / 0x2E36B6 = 1 is consumed (back to 0) within ~3 s and '
                      'saves / loads d:\\core\\core.bin (0x345000 B, ONE file per console); a core of another map is '
                      'skipped silently; game ticks keep counting across a load', 'W3 10-25: load exact to the bit'),
    'no_reply':    _A('verified', 'an agent "no reply" to a peek is UDP loss, not a console problem: read-only '
                      'commands are retried (twice), writes never', 'W3 10-25 (21 in agent.log, console fine)'),
    'files':       _A('unverified', 'agent get = console "G" 1 KB windowed reads of D:\\<path> (any size, subfolders '
                      'ok); upload = "U" to D:\\<name> only, name [A-Za-z0-9_.-]{1,47} (no subfolder), any size (the '
                      '64 KB buffer is flushed as it fills), CRC-checked; dir = "Z" listing, <= ~1000 B of names'),
    'scene_copy':  _A('unverified', 'the console op "F" (src/dev/telem.c tl_scene, telem / pta builds) copies D:\\scene_<name>.bin <-> '
                      'd:\\core\\core.bin through a temp file, a counted 0x345000 B check, flush and NtSetInformationFile '
                      'FileRenameInformation with ReplaceIfExists (fallback: delete + rename, reported as via 1); it stalls one '
                      'frame for the copy and answers when done (<= ~10 s expected). Static RE: ordinals 198 / 226 are in Halo\'s '
                      'kernel imports; nothing about it ran on HW yet', 'task 014 emulator tests only'),
    'hold_play':   _A('unverified', 'move --sample: an uploaded recording (D:\\hwhold.inp, HREC) played with "play" '
                      'drives port 1 by game tick while the mailbox stays free for peeks'),
    'vpad':        _A('unverified', 'task 023: telem_vp.mask bit p = a fake pad fills an EMPTY port p (a real pad there wins, also the '
                      'frame it is plugged in); excl = takeover as before. press / move / look / buttons write the 20-byte mailbox '
                      'telem_vp.inj[port] with poke (n reads of one gamepad state) after setting the port\'s mask bit; a reboot / deploy '
                      'clears the mask (pong presents restart); the console clears everything 120 s after the PC goes quiet; '
                      '`lease release` sends vpad off', 'presses worked after vpad on (W3, old takeover of port 0); the multiport design: its emulator suite is deleted (D-proc-116)'),
    'pads_xapi_connected': _A('unverified', 'the gamepad XPP type\'s dword [0x1CF4FC + 0] = bit p set while a real pad is connected in port p '
                      '(tl_xgdc reads it to tell "a pad is plugged in" from "nothing there")', 'static (the old port-0 path used bit 0); HW checklist item 2'),
    'split_pc_path': _A('unverified', 'to_game players=N: s16 0x207700 = N and s16[4] 0x2E41B4 = the seats\' ports, then load_map, start N local '
                      'players bound to those ports (0xBC0D0); written before the load, restored to 1 / {0,-1,-1,-1} at teardown. '
                      'Campaign only; multiplayer variants come from the UI', 'static RE (docs/modules/dev.md 1.3); HW checklist items 5 and 8. HW 2026-11-01 (vp23hw): campaign co-op started from the UI wrote count 2 / list {0,1,-1,-1}, a10 N=2 ports 0,3 and b30 N=4 via the PC path came up with local_players 2 / 4 and moved per port; a UI-started 4-player MULTIPLAYER game left count 1 / list all -1 (spec 1.3 is wrong for MP), so item 5 is split: campaign matches, MP does not. Status stays unverified until the PM accepts that split'),
    'burst':       _A('unverified', 'task 024 (src/dev/burst.c, telem / pta builds): one poke of burst_cfg (8 x u32, cmd last) is taken on the next '
                      'Present; ARM allocates the ring (state armed or error within a frame), TRIGGER captures K frames then writes '
                      'D:\\burst\\NNNN\\{hII,fII}.raw + burst.json one file per Present (done within ~K + 2K + 10 Presents); '
                      'burst_st[16] as BURST_ST; nothing is held in idle / done / error; task 027: src bit 4 (hook+g0, both+g0) adds one gNN.raw per frame '
                      '(160 B header + the culler\'s occ_zb 72 KB: camera, frustum, map) in the same folder, telem / study only (a ptagent build refuses it, error 1)', 'emulator suite deleted (D-proc-116)'),
    'cv0':         _A('unverified', 'task 147b (src/dev/cv0.c, telem / study / ptagent): cv0_on bits 1 cost split / 2 GPU at E + 4 fences a frame, read through '
                      'cv0_st by symbol; cv0_hold freezes one window at a frame end (cv0_held), cv0_reset starts a fresh one', 'emulator suite deleted (D-proc-116)'),
    'hyb':         _A('unverified', 'task 147d (src/dev/occ_hyb.c, telem / study / ptagent): culler hybrid V1 - hyb_on 0 off / 1 verify / 2 hybrid with '
                      'path selection / 3 forced; hyb_fl bits (1 D-STALL, 2 erode, 4 reserved, 8 slot, 16 slot always); hyb_st + hyb_ring by symbol', 'emulator suite deleted (D-proc-116)'),
    'frame':       _A('unverified', 'task 106a (src/pf.c + src/gov.c, every flavour; fine buckets in telem builds): frame attribution = per-bucket us '
                      '(mean / max of the governor\'s last 0.5 s window, last frame) read by symbol; top-level buckets + rest = the governor\'s cpu_us; '
                      'GPU idle split per busy-model sample; lever registry + measured-gain slots', 'emulator suite deleted (D-proc-116)'),
    'seam':        _A('unverified', 'task 031 (src/seam.c, every flavour; pokes / probe / sweep / spans in telem builds): g_seam_on (u8) 1 = SEAM lines from '
                      'the next frame on (window 0, before burst_post); the BSP edge set grows from the culler\'s ranges (seam_bud '
                      'triangles per frame, default 1024, and at most seam_bus us of build per frame, default 250: task 032; seam_reuse 1 (the default since task 032) '
                      'draws last frame\'s lists again when the rows, camera, ranges and culler log are unchanged); task 042 P2a: a new set is bulk-built whole at the BSP load hook, H2 first-frame fallback '
                      '(seam_pre 1; P2a load hook hk / hkbuild / hksame / hkfail / hkwhy / hkus / hkmax; build.pre / preus / premax / pretri / miss / hflip, arena arused / arpeak / arbud (seam_arkb KB overrides), scrpeak; cpl 1 = complete, else PARTIAL), '
                      'v4 cache at load (reload = retire, then cache read / fallback build); a BSP / map change or `seam cmd mode=rebuild` retires the '
                      'set behind a fence (nothing drawn for 2-3 frames); spans ids 0 lines / 3 state / 4 chain; probe / sweep results land in the block '
                      'at seam_res a few frames later; skips (counted) with gpass / a burst running, window != 0, split '
                      'screen, MSAA, culler off', 'emulator suite deleted (D-proc-116)'),
    'occ_ab':      _A('unverified', 'BUG-029 (src/occ_level.c, telem / pta / study builds): u32 pokes occ_cls_off (1 = no range / chunk classification, per-triangle '
                      'test only), occ_rk_mode (3 BSP surface identity, default; 0 fingerprint key, 1 perf79 key, 2 whole-list compare) and the cumulative counters rk_look / rk_hit / rk_false / rk_fallback '
                      '(fallback = sid lookups needing a full snapshot compare on candidate hits; false = the hit\'s whole index list differs from the one the entry was built for); each takes effect on the next frame', 'emulator suite deleted (D-proc-116)'),
    'pong_rate':   _A('verified', 'status.json pong refreshes at least every 2 s while the game thread runs', 'W3 10-25: age 0-0.5 s'),
    'hung':        _A('unverified', 'a hung game thread: eping answers, presents frozen; no pong'),
    'excl_create': _A('unverified', 'O_CREAT|O_EXCL is exclusive on the agent folder mount (was test_hw -k race; test_hw is retired, #379)'),
    'clock':       _A('unverified', 'VM clock vs file mtimes on the mount differ by < 5 s (void record age)'),
}


class HwError(Exception): pass
class NotSent(HwError): pass                       # refused before sending: safe to retry later
class Unknown(HwError): pass                       # sent, no result in time: outcome unknown, do not re-run blindly
class Pending(HwError): pass                       # deploy only: still running, ensure_build again attaches to it
class CoreLoadFailed(HwError): pass                # scene copied successfully, but its core-load failed verification
class ConsoleDown(HwError): pass                   # the latch is set: a human must look at the console (exit 3)
class _Timeout(Exception): pass


def nap(s): time.sleep(s * TS)
def P(*a): return os.path.join(AG, *a)
def agent_dir_check():
    """#532: a clear one-line error when AG is not a directory (from a worktree wt/<t> it resolves to wt/agent, which does not exist)"""
    if not os.path.isdir(AG):
        raise HwError('agent dir %s does not exist (from a worktree it resolves to wt/agent): set env HW_AGENT_DIR=<project>/agent or pass --agent-dir <project>/agent' % AG)
def lease_path(): return LEASE or P('hw_lease.json')
def lease_dir(): return os.path.splitext(lease_path())[0] + '.d'
def data_dir():
    """#111: where the local-only data (builds/, telemetry/) lives. A job the bridge runs from a branch worktree (job field "ref") has the branch's code
    but none of that data, so the bridge sets HW_DATA_DIR to the PC mirror; everything else reads it next to the code (MOD)."""
    return os.environ.get('HW_DATA_DIR') or MOD
def short(m): return (m or '').replace('/', '\\').split('\\')[-1].lower()
def iso(t): return time.strftime('%Y-%m-%dT%H:%M:%S', time.localtime(t))
def sid(tok): return hashlib.sha1(tok.encode()).hexdigest()[:8] if tok else None
def _end(sec):                                     # wall end of a console wait, never past the call's deadline
    e = time.time() + sec * TS
    return min(e, DEADLINE) if DEADLINE else e


STALL_S = 2.0                                     # #107: a real-s step this long between two polls of a TS-scaled test window is a host stall (the WSL VM freezes ~4.7 s every ~82 s)


class _Win:
    """#107: a wait window `while w.open():` that a host stall does not eat. Only when TS < 1 (tests, dry-run: console waits shrunk to well under a stall); at
    TS 1 (production) it is a plain `time.time() < end`. A gap of more than STALL_S between two polls extends the end by that gap (never past DEADLINE)."""
    def __init__(s, end): s.end = end; s.t = time.time()
    def open(s):
        now = time.time(); gap = now - s.t; s.t = now
        if TS < 1 and gap > STALL_S: s.end = min(s.end + gap, DEADLINE) if DEADLINE else s.end + gap
        return now < s.end


def cmd_s(wait=10):
    """real s one mailbox command may take (its wait x TS + MAILBOX_S): the unit of the write-back reserves"""
    return wait * TS + MAILBOX_S


def _room(sec, what):
    """refuse BEFORE the first write when the call cannot also fit the write-back (sec real s)"""
    if DEADLINE and time.time() + sec > DEADLINE:
        raise NotSent('not sent: %s needs %.0f s including its write-back, %.0f s left in this call (--budget)' % (what, sec, DEADLINE - time.time()))


def _step_deadline(real_s, what):
    """task 164: a long step (to_game, scene-load) carries its own deadline. In job mode (JOB: HW_JOB=1, set by the job
    runners hw_cmds_job / trap163_job; no shell call limit around them) the call's deadline moves out to now + real_s (the
    step's own bound, in real s: console waits x TS + mailbox round trips) when that is later, so a step no longer fails for the commands that ran before it in the same call.
    Never shortened, never moved without a deadline (library use) or outside job mode: an interactive call (160 s cap,
    the bridge's /hw kill at budget + 10) keeps its deadline and the step is refused up front when it cannot fit.
    The lease still bounds every command (need()). Returns a note for the result, or None."""
    global DEADLINE
    if not (JOB and DEADLINE): return None
    new = min(time.time() + real_s, JOB_SOFT or 1e18)
    if new <= DEADLINE: return None
    old = DEADLINE; DEADLINE = new
    return '%s: own deadline (job mode) %.0f s, the call had %.0f s left' % (what, new - time.time(), max(0.0, old - time.time()))


class _Sent:
    """with _Sent(what[, cond]): a NotSent raised inside, after a write was sent (cond() true), is reported as Unknown
    ("sent": true): the console already changed, so "not sent / safe to retry" would be wrong"""
    def __init__(s, what, cond=lambda: True): s.what, s.cond = what, cond
    def __enter__(s): return s
    def __exit__(s, t, e, tb):
        if t is not None and issubclass(t, NotSent) and s.cond():
            raise Unknown('%s: a write was already sent; then %s' % (s.what, e)) from e
        return False


def _after_write(e, what, undo):
    """an exception after a write was sent: try the idempotent write-back `undo`, then raise Unknown (sent: the write
    may have landed; never 'not sent / safe to retry')"""
    try: undo(); wb = 'written back'
    except BaseException as e2: wb = 'WRITE-BACK FAILED (%s: %s): check with peek' % (type(e2).__name__, str(e2)[:120])
    if isinstance(e, ConsoleDown) or not isinstance(e, Exception): raise e        # (Ctrl-C / SIGINT: after the write-back)
    raise Unknown('%s: %s after the write (%s: %s); %s' % (what, 'interrupted', type(e).__name__, str(e)[:200], wb))


def log(kind, cmd, args, res, must=False, **extra):
    """hw_log.jsonl: every primitive, mailbox command (before sending, then its result) and lease change.
    must: the entry is a precondition (the 'send' line inflight() relies on): a failed write raises NotSent"""
    if DRY is not None: return
    r = res if isinstance(res, str) else json.dumps(res, default=str)
    e = dict({'t': iso(time.time()), 'ts': round(time.time(), 2), 'owner': OWNER, 'sid': sid(TOKEN), 'kind': kind,
              'cmd': cmd, 'args': args, 'result': r[:300]}, **extra)
    try:
        with open(P('hw_log.jsonl'), 'a') as f: f.write(json.dumps(e, default=str) + '\n')
    except OSError as x:
        if must: raise NotSent('not sent: the %s line could not be written to hw_log.jsonl (%s)' % (kind, x))
        print('hw.py: log write failed: %s' % x, file=sys.stderr)


def log_tail(nbytes=400000, only=None):
    """the log's last entries (only: a substring a line must contain, cheap filter before parsing)"""
    try:
        with open(P('hw_log.jsonl'), 'rb') as f:
            f.seek(0, 2); n = f.tell(); f.seek(max(0, n - nbytes)); lines = f.read().decode('utf-8', 'replace').splitlines()
    except OSError: return []
    out = []
    for l in lines[1:] if n > nbytes else lines:
        if only and not any(o in l for o in ((only,) if isinstance(only, str) else only)): continue
        try: out.append(json.loads(l))
        except ValueError: pass
    return out


def job_log(job, limit=500, path=None, block=16 << 20, cut=300):
    """#278: one bridge job's slice of hw_log.jsonl: from its 'job' start line to its end line (to the end of the file for a job without one), each
    entry with `utc` (from `ts`) next to the local `t`. The file (hundreds of MB) is read in `block`-byte pieces, only a piece that contains the job id
    is split into lines, and the slice is read from the start line's offset: memory stays at one block."""
    import datetime
    needle = ('"job": "%s"' % job).encode()
    path = path or P('hw_log.jsonl'); first = None; end_ts = None; found = []
    def utc(ts): return datetime.datetime.fromtimestamp(ts, datetime.timezone.utc).strftime('%Y-%m-%dT%H:%M:%S.%f')[:-3] + 'Z'
    try: f = open(path, 'rb')
    except OSError as e: raise HwError('log: %s' % e)
    with f:
        pos = 0; carry = b''
        while True:
            chunk = f.read(block)
            if not chunk: break
            data = carry + chunk; base = pos - len(carry); pos += len(chunk)
            cut_at = data.rfind(b'\n') + 1                                       # the last partial line waits for the next block
            carry = data[cut_at:]; data = data[:cut_at]
            if needle not in data: continue
            off = base
            for l in data.split(b'\n'):
                if needle in l:
                    try: e = json.loads(l)
                    except ValueError: e = None
                    if e and e.get('kind') == 'job' and (e.get('args') or {}).get('job') == job:
                        if first is None: first = off
                        if e.get('cmd') == 'end': end_ts = e.get('ts')
                off += len(l) + 1
            if end_ts is not None: break
        if first is None: return {'job': job, 'found': False, 'lines': []}
        f.seek(first); out = []; start_ts = None; truncated = False
        for l in f:
            try: e = json.loads(l)
            except ValueError: continue
            ts = e.get('ts') if isinstance(e.get('ts'), (int, float)) else None
            if start_ts is None: start_ts = ts
            if end_ts is not None and ts is not None and ts > end_ts: break
            if len(out) >= limit: truncated = True; break
            r = e.get('result'); r = r if not isinstance(r, str) or len(r) <= cut else r[:cut] + '...'
            out.append({'utc': utc(ts) if ts is not None else None, 't': e.get('t'), 'kind': e.get('kind'), 'cmd': e.get('cmd'), 'args': e.get('args'), 'result': r})
    return {'job': job, 'found': True, 'start_utc': utc(start_ts) if start_ts else None, 'end_utc': utc(end_ts) if end_ts else None,
            'truncated': truncated, 'lines': out}


# ------------------------------------------------------------------------------------------------ console time budget (#71, D-proc-88)
# Every hw-bridge job is charged to the GitHub ticket its id starts with ("006-base" -> #6, "071b-link" -> #71: 1-4 digits, an optional
# letter, then '-' or '_'; HTTP jobs name it in a "ticket" field). A ticket gets BUDGET_MIN of console wall time in total, summed over ALL
# its jobs from the 'job' lines of hw_log.jsonl (so slicing one test into short jobs does not help), plus the owner's waivers in
# docs/console_budget.tsv ("waiver<TAB>ticket<TAB>minutes<TAB>note", one line per grant, they add up). A job without a ticket, or on a
# spent ticket, is NOT SENT; a job's own wall time is capped at what its ticket has left (the bridge stops it there; job-mode hw.py
# calls never run past HW_JOB_END). Housekeeping (id "hk-...": only ensure_build of the standing default build from that file,
# health / state / release) is logged as ticket "hk" and charged to nobody.
BUDGET_MIN, HK_MIN = 30.0, 15.0
BUDGET_FILE = os.path.join(MOD, 'docs', 'console_budget.tsv')
TICKET_ID = re.compile(r'(\d{1,4})[a-z]?[-_]')
HK_CMDS = ('health', 'state', 'release', 'keep', 'inflight')
HK_SET_GOOD = 't291cpta'      # #425: the one tag an hk- job may set_good (= img319_job.RESTORE_GOOD, the restore fallback; a host test keeps them equal): a test that left good.xbe = the default build blocks ensure_build otherwise


OPEN_FILE, OPEN_MAX_AGE = 'open_tickets.txt', 3 * 86400.0   # #110 S8: agent/open_tickets.txt, written by the PM: "# written <ISO time>", then one open issue number per line
MOCK_MARK = 'hw_mock_agent'                                  # #110 S2: the tests' mock agent dirs carry this file (MockAgent / tmpdir() write it)
REAL_AGENT_FILES = ('config.json', 'bridge_token.txt', 'supervisor.lock')   # files only the real PC agent / bridge dir has: a dir with one is never a mock
OUTSIDE_OK = ('assumptions', 'log', 'inflight', 'lease', 'console-up')   # #110 S2: read-only status / lease-file commands that run outside a job (state and health send mailbox commands: job only)
_JOBOK = {}                                                  # (agent dir, job id) -> time it was last seen running
JOBOK_GRACE_S = 30.0                                         # #597 F4: an unreadable status file counts as "still running" (for reads only) this long after the last time it was read as running (the bridge rewrites it every 2 s)


def mock_agent_dir():
    """#110 S2: True for a test's mock agent dir: the marker file is there AND none of the real agent's own files are. The real dir (config.json,
    bridge_token.txt, supervisor.lock) can therefore never be one, whatever is written into it; a dir someone makes up has no agent behind it."""
    return os.path.isfile(P(MOCK_MARK)) and not any(os.path.exists(P(f)) for f in REAL_AGENT_FILES)


READ_CMDS = ('peek', 'peek_many', 'epeek', 'get', 'ping', 'eping', 'dir', 'good_tag', 'health', 'screenshot')   # #597 F4: agent commands that only read; in_bridge_job(read=True) holds through a status file unreadable for a moment (a write is never sent on that grace)


def in_bridge_job(now=None, read=False):
    """#110 S2: this process runs inside a job the bridge started: HW_JOB_ID + HW_JOB_END in the env, the end not passed, and the bridge's own status file
    jobs/<id>.status.json says 'running' (the bridge writes it before it spawns the job): setting the two variables by hand is not enough"""
    jid, end = os.environ.get('HW_JOB_ID'), os.environ.get('HW_JOB_END')
    now = now or time.time()
    if not jid or not end or not re.fullmatch(r'[A-Za-z0-9._-]+', jid): return False
    try:
        if float(end) <= now: return False
    except ValueError: return False
    seen = _JOBOK.get((AG, jid), -1e9)
    if now - seen < 20: return True
    try: st = read_json(P('jobs', jid + '.status.json'), 2.0)
    except (OSError, ValueError):                  # #597: the bridge rewrites this file every 2 s (publish_progress, os.replace on OneDrive): a read that fails for a moment, in a job seen running
        return read and now - seen < JOBOK_GRACE_S  # seconds ago, is not the end of the job for a READ (592-d: scene-load died on its peek, after a write was sent); a write, or a job never seen running: not a job
    if not (isinstance(st, dict) and st.get('state') == 'running'): _JOBOK.pop((AG, jid), None); return False
    _JOBOK[(AG, jid)] = now; return True


def job_identity():
    """#111: (job id, ticket) of the bridge job this process runs in, ticket None for an hk job; (None, None) outside a job"""
    if not in_bridge_job(): return None, None
    jid = os.environ['HW_JOB_ID']; m = TICKET_ID.match(jid)
    return jid, int(m.group(1)) if m else None


def job_running(jid):
    """#111: the bridge's own status file says job `jid` runs; a job with no status file is not running"""
    if not isinstance(jid, str) or not re.fullmatch(r'[A-Za-z0-9._-]+', jid): raise NotSent('not sent: %r is not a job id' % (jid,))
    try: st = read_json(P('jobs', jid + '.status.json'), 0.3)
    except FileNotFoundError: return False
    except (OSError, ValueError) as e: raise NotSent('not sent: the status of job %s cannot be read (%s)' % (jid, e))
    return isinstance(st, dict) and st.get('state') == 'running'


def need_job(what):
    """#110 S2: NotSent unless a bridge job runs this (or the dir is a test's mock agent): console time is only spent in jobs, which are charged to a ticket"""
    if mock_agent_dir() or in_bridge_job(read=what.startswith('agent ') and what[6:] in READ_CMDS): return      # #597 F4: only a read command gets the status-file grace; a write never does
    raise NotSent('not sent: %s touches the console outside a bridge job (D-proc-88, #110): write agent/jobs/<ticket>-<name>.json (see tools/measure/hw_cmds_job.py); '
                  'only %s run outside one' % (what, ' / '.join(OUTSIDE_OK)))


def open_tickets(path=None, now=None):
    """#110 S8: the set of open issue numbers from agent/open_tickets.txt; NotSent when it is missing, unreadable, has no "# written <ISO time>" first
    line, is older than 3 days (by that line) or dated in the future: the PM refreshes it"""
    path, now = path or P(OPEN_FILE), now or time.time(); fix = 'the PM must refresh %s (`gh issue list --state open`: "# written <ISO time>", then one number per line)' % OPEN_FILE
    try:
        with open(path, encoding='utf-8') as f: lines = f.read().splitlines()
    except OSError as e: raise NotSent('not sent: %s is missing or unreadable (%s): %s' % (OPEN_FILE, e.__class__.__name__, fix))
    m = re.fullmatch(r'#\s*written\s+(\S+)\s*', lines[0]) if lines else None
    try:
        from datetime import datetime
        dt = datetime.fromisoformat(m.group(1).replace('Z', '+00:00'))
        t = dt.timestamp()
    except (AttributeError, ValueError): raise NotSent('not sent: %s has no "# written <ISO time>" first line: %s' % (OPEN_FILE, fix))
    if dt.tzinfo is None: raise NotSent('not sent: %s header time %r has no Z or UTC offset (e.g. 2026-11-30T04:46:27-06:00 or ...Z): %s' % (OPEN_FILE, m.group(1), fix))
    if t > now + 3600: raise NotSent('not sent: %s is dated in the future (%s): %s' % (OPEN_FILE, m.group(1), fix))
    if now - t > OPEN_MAX_AGE: raise NotSent('not sent: %s was written %.1f days ago (more than 3): %s' % (OPEN_FILE, (now - t) / 86400, fix))
    out = set()
    for n, l in enumerate(lines[1:], 2):
        l = l.strip()
        if not l or l.startswith('#'): continue
        if not re.fullmatch(r'\d{1,5}', l): raise NotSent('not sent: %s line %d %r is not an issue number' % (OPEN_FILE, n, l[:40]))
        out.add(int(l))
    return out


def ticket_gate(ticket, path=None, now=None):
    """#110 S8: a job's ticket ('hk' excepted: its own rule is job_ticket) must be a real, open issue: not 0, not a number the list does not have"""
    if ticket == 'hk': return
    if not isinstance(ticket, int) or isinstance(ticket, bool) or ticket < 1: raise NotSent('not sent: ticket %r is not an issue number (D-proc-88, #110)' % (ticket,))
    if ticket not in open_tickets(path, now):
        raise NotSent('not sent: #%d is not in the open-issue list %s (D-proc-88, #110): a job is charged to an open issue; the PM refreshes the list when one is opened' % (ticket, OPEN_FILE))


BANNED_DEFAULTS = DS.BANNED_BUILDS                # #71 M1: builds that must never be the standing default (t215p: pre-migration, boot-looped 11-29, #72)


def budget_config(path=None):
    """(waiver minutes by ticket, the standing default build) from docs/console_budget.tsv. A line it cannot read or a banned default
    is a NotSent (#71 S4: the job is refused with the reason, the queue goes on)"""
    w, default = {}, None; path = path or BUDGET_FILE
    try:
        with open(path, encoding='utf-8') as f: rows = [(i + 1, l.rstrip('\r\n').split('\t')) for i, l in enumerate(f)]
    except OSError: rows = []
    for n, r in rows:
        if not r[0].strip() or r[0].startswith('#'): continue
        try:
            if r[0] == 'waiver' and len(r) >= 3:
                t, m = int(r[1].lstrip('#')), float(r[2])
                if not (0 < t < 10000 and math.isfinite(m) and m > 0): raise ValueError('ticket 1..9999, minutes > 0')
                w[t] = w.get(t, 0.0) + m
            elif r[0] == 'default' and len(r) >= 2 and r[1].strip(): default = r[1].strip()
            else: raise ValueError('not a waiver or default line')
        except ValueError as e: raise NotSent('not sent: %s line %d %r: %s' % (os.path.basename(path), n, '\t'.join(r)[:80], e))
    if default in BANNED_DEFAULTS: raise NotSent('not sent: %s names %s as the default build, which is banned (%s)' % (os.path.basename(path), default, ', '.join(sorted(BANNED_DEFAULTS))))
    return w, default


def job_ticket(job, data=None, default=None):
    """'hk' (housekeeping), the ticket number, or a NotSent naming what is wrong"""
    if job.startswith('hk-'):
        args = (data or {}).get('args') or []; cmds, cur = [], []
        for x in args + [';;']:
            if x == ';;':
                if cur: cmds.append(cur); cur = []
            else: cur.append(x)
        ok = (data or {}).get('script') == 'tools/measure/hw_cmds_job.py' and cmds and all(
            c[0] in HK_CMDS or c == ['set_good', HK_SET_GOOD] or (c[0] == 'ensure_build' and default and c[1:2] == [default] and set(c[2:]) <= {'--require-deployed'}) for c in cmds)
        if not ok: raise NotSent('not sent: housekeeping job %s may only run hw_cmds_job.py ensure_build %s / set_good %s / %s' % (job, default, HK_SET_GOOD, ' / '.join(HK_CMDS)))
        return 'hk'
    m = TICKET_ID.match(job)
    if not m: raise NotSent('not sent: job %s names no ticket (id must start with the issue number, e.g. 071-link; D-proc-88)' % job)
    return int(m.group(1))


def budget_used(ticket, now=None, path=None):
    """console s ticket `ticket` used: the 'job' lines of hw_log.jsonl (end: its seconds; a start without an end: up to its cap)"""
    now = now or time.time(); starts, used = {}, 0.0; key = b'"kind": "job"'
    try: f = open(path or P('hw_log.jsonl'), 'rb')
    except OSError: return 0.0
    with f:
        rest = b''
        while True:
            blk = f.read(1 << 24)
            if not blk: break
            blk = rest + blk; cut = blk.rfind(b'\n') + 1; rest = blk[cut:]; i = blk.find(key, 0, cut)
            while i >= 0:
                a = blk.rfind(b'\n', 0, i) + 1; b = blk.find(b'\n', i)
                try: e = json.loads(blk[a:b])
                except ValueError: e = {}
                g = e.get('args') or {}
                if g.get('ticket') == ticket:
                    if e.get('cmd') == 'start': starts[g.get('job')] = e
                    elif e.get('cmd') == 'end': starts.pop(g.get('job'), None); used += max(0.0, float(e.get('seconds') or 0))   # (S7)
                i = blk.find(key, b, cut)
    for e in starts.values(): used += max(0.0, min(now - e['ts'], float((e.get('args') or {}).get('cap') or 0)))
    return used


def budget_gate(job, data=None, now=None, log_path=None, cfg_path=None):
    """before a job runs: {'ticket', 'used_s', 'allowed_s', 'cap_s'} or NotSent with the time used / left"""
    w, default = budget_config(cfg_path); t = job_ticket(job, data, default)
    if t == 'hk': return {'ticket': 'hk', 'used_s': 0.0, 'allowed_s': HK_MIN * 60, 'cap_s': HK_MIN * 60}
    allowed = (BUDGET_MIN + w.get(t, 0.0)) * 60; used = budget_used(t, now, log_path); left = allowed - used
    if left <= 0: raise NotSent('not sent: ticket #%d used %.1f of %.0f console min (%.1f left; D-proc-88). A waiver is an owner line in docs/console_budget.tsv'
                                % (t, used / 60, allowed / 60, max(0.0, left) / 60))
    return {'ticket': t, 'used_s': round(used, 1), 'allowed_s': allowed, 'cap_s': round(left, 1)}


READ_JSON_S = 3.0                                  # read_json's default retry window, real s (a parameter so the tests can size it above a host stall, #73)


def read_json(path, wait=None):
    """a JSON file another process writes. Through the VM mount a replace can show no file, and an in-place write
    an empty or truncated one, for a moment: retry for up to `wait` s (real time), then re-raise the last error."""
    end = time.time() + (READ_JSON_S if wait is None else wait)
    while True:
        try:
            with open(path) as f: return json.load(f)
        except (OSError, ValueError):                # missing, sharing violation, empty, truncated
            if time.time() >= end: raise
            time.sleep(0.02)


# ------------------------------------------------------------------------------------------------ L0 lease
# The lease is a sequence of records hw_lease.d/00000001.json, 00000002.json, ...; the highest one is the lease.
# A change reads the highest n, decides, creates n+1 with O_CREAT|O_EXCL (one racer wins, the other re-reads and
# decides again), writes it, then re-reads to confirm n+1 is still the top. No file is ever deleted or overwritten.
# An empty record is a write in progress until it is VOID_AGE old by its mtime (then its writer died: skipped).
# hw_lease.json is a copy of the newest record (without the token) for people; decisions never read it.
def _rec(n):
    """record n; None = not there (records are created once, never replaced: missing = not created / in old/)"""
    p = os.path.join(lease_dir(), '%08d.json' % n); hard = time.time() + VOID_AGE + 5
    while True:
        try:
            with open(p) as f: txt = f.read()
            return json.loads(txt)
        except FileNotFoundError: return None
        except (ValueError, OSError): pass
        try: age = time.time() - os.path.getmtime(p)
        except OSError: return None
        if age > VOID_AGE or time.time() > hard: return {'void': True}
        time.sleep(0.05)


def _top():
    d = lease_dir()
    if not os.path.isdir(d): return 0, None
    ns = [int(f[:8]) for f in os.listdir(d) if re.fullmatch(r'\d{8}\.json', f)]
    n = max(ns) if ns else 0
    while os.path.exists(os.path.join(d, '%08d.json' % (n + 1))): n += 1     # a directory listing may lag
    for k in range(n, 0, -1):
        r = _rec(k)
        if r is None: break
        if not r.get('void'): return n, r
    return n, None


def _change(decide):
    del _LCACHE[:]; os.makedirs(lease_dir(), exist_ok=True)
    for i in range(50):
        n, cur = _top(); new = decide(cur, time.time())
        if new is None: return cur
        new.update(n=n + 1, nonce=uuid.uuid4().hex, pid=os.getpid(), host=socket.gethostname(), written=time.time())
        p = os.path.join(lease_dir(), '%08d.json' % (n + 1))
        try: fd = os.open(p, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o644)
        except FileExistsError: time.sleep(0.02 * (1 + i % 5)); continue      # lost the race: decide again
        with os.fdopen(fd, 'w') as f:
            f.write(json.dumps(new)); f.flush()
            try: os.fsync(f.fileno())
            except OSError: pass
        if os.path.exists(os.path.join(lease_dir(), '%08d.json' % (n + 2))) or (_rec(n + 1) or {}).get('nonce') != new['nonce']:
            raise HwError('lease record %d was overtaken (written too slowly?): check lease status' % (n + 1))
        try:
            with open(lease_path(), 'w') as f:
                json.dump(dict({k: v for k, v in new.items() if k != 'token'}, note='copy of %s/%08d.json (the highest record is the lease)'
                               % (os.path.basename(lease_dir()), n + 1)), f, indent=1)
        except OSError: pass
        _compact(n + 1)
        return new
    raise HwError('lease: lost 50 races in a row')


COMPACT = 50
def _compact(n):
    """every COMPACT records, move all but the last 10 into hw_lease.d/old/ (a rename to a new name: no delete)"""
    if n % COMPACT: return
    d = lease_dir(); os.makedirs(os.path.join(d, 'old'), exist_ok=True)
    for f in os.listdir(d):
        if re.fullmatch(r'\d{8}\.json', f) and int(f[:8]) < n - 10:
            try: os.rename(os.path.join(d, f), os.path.join(d, 'old', f))
            except OSError: pass


def _rv(rec, now): return {'n': rec.get('n'), 'owner': rec.get('owner'), 'task': rec.get('task'), 'job': rec.get('job'), 'ticket': rec.get('ticket'), 'acquired': iso(rec['acquired']) if rec.get('acquired') else None,
                           'expires': iso(rec['expires']) if rec.get('expires') else None, 'remaining_s': round(rec['expires'] - now) if rec.get('owner') else None}


def _ttl(ttl):
    try: ttl = float(ttl)
    except (TypeError, ValueError): raise HwError('ttl %r is not a number' % ttl)
    if ttl < 2 * BUDGET: raise HwError('ttl %g s: must be at least 2 x the call budget (%g s)' % (ttl, 2 * BUDGET))
    return ttl


def _mine(cur, owner, token): return bool(cur and cur.get('owner') == owner and token and cur.get('token') == token)


def inflight(owner=None, token=None):
    """mailbox commands logged as sent (by anyone, or by owner; with token: by that session only, matched by the
    token hash `sid`, so an earlier session under the same owner name is not "ours") with no result file yet,
    within their wait + 60 s"""
    out, now = [], time.time(); tail = log_tail(only=('"kind": "send"', '"kind": "result"'))
    answered = {e.get('id') for e in tail if e.get('kind') == 'result'}
    for e in tail:
        if e.get('kind') != 'send' or e.get('id') in answered or (owner and e.get('owner') != owner): continue
        if token and e.get('sid') != sid(token): continue
        if now > e.get('ts', 0) + e.get('wait', 60) * TS + 60: continue                 # long gone (agent restarted?)
        if not os.path.exists(P('done', e['id'] + '.result.json')): out.append({'id': e['id'], 'owner': e.get('owner'), 'cmd': e.get('cmd')})
    return out


def queue():
    """what the agent has to do: inbox files, the command it runs, commands logged as sent without a result"""
    if not os.path.isdir(P('inbox')): return []
    q = ['inbox: ' + f for f in sorted(os.listdir(P('inbox'))) if f.endswith('.json')]
    try: b = (status().get('busy') or {}).get('cmd')
    except HwError: b = None
    if b and not os.path.exists(P('done', b + '.result.json')): q.append('running: ' + b)
    q += ['sent: %s (%s)' % (e['id'], e['owner']) for e in inflight() if not any(e['id'] in x for x in q)]
    return q


def acquire(owner, task='', ttl=TTL, force=False, token=None):
    """take the lease; returns its token (this process then acts as that holder: hw.OWNER / hw.TOKEN). Held by
    someone else (or another session of the same name): refused; expired: only with force, and only while the agent
    has nothing queued or running. token: your current token, to extend your own lease."""
    if not owner: raise HwError('no owner: --owner NAME or env HW_OWNER')
    rec = latched()
    if rec: raise ConsoleDown(_down_msg(rec))
    ttl = _ttl(ttl); token = token or (TOKEN if owner == OWNER else None)
    n, cur = _top()
    if not _mine(cur, owner, token):
        q = queue()
        if q: raise HwError('the agent still has work queued or running, not taking the lease: %s' % q)
    ev = {}; prev_dirty = bool(cur and cur.get('owner') and not _mine(cur, owner, token))     # held / expired record, not a clean release
    jid, jticket = job_identity()                             # #111: which job (and ticket) took the lease: release_stale lets that ticket's later jobs release it
    def decide(cur, now):
        ev.clear(); mine = _mine(cur, owner, token)
        if cur and cur.get('owner') and not mine:
            who = cur['owner'] + (' (another session: wrong or no --token)' if cur['owner'] == owner else '')
            if cur['expires'] > now: raise HwError('lease held by %s (task %s) for %d s more' % (who, cur.get('task'), cur['expires'] - now))
            if not force: raise HwError('lease of %s expired %d s ago: --force takes it over' % (who, now - cur['expires']))
            ev.update(takeover=cur['owner'], expired_s_ago=round(now - cur['expires']))
        live = mine and cur['expires'] > now
        return {'owner': owner, 'token': cur['token'] if mine else uuid.uuid4().hex[:16], 'task': task or (cur.get('task', '') if mine else ''),
                'ttl': ttl, 'acquired': cur['acquired'] if live else now, 'expires': now + ttl, 'by': 'takeover' if ev else 'acquire',
                'job': cur.get('job') if mine else jid, 'ticket': cur.get('ticket') if mine else jticket}
    rec = _change(decide)
    globals().update(OWNER=owner, TOKEN=rec['token'])
    out = dict(_rv(rec, time.time()), token=rec['token'], **ev)
    if prev_dirty:                                            # task 023: the last holder never handed back (the console watchdog is blind while its agent says hello)
        try: out['vpad_handback'] = _loud(_vpad_handback())
        except HwError as e: out['vpad_handback'] = {'error': str(e)[:160]}
        dl = _deathless_handback()                            # task 164: the last holder's deathless (it never released); AFTER the clean hand-back left the level (still in one: it stays on)
        if dl is not None: out['deathless_handback'] = dl
    log('lease', 'takeover' if ev else 'acquire', {'owner': owner, 'task': task, 'ttl': ttl, 'force': force}, dict(out, token='<%s>' % sid(rec['token'])))
    return out


def _renew(owner, token, ttl=None):
    ttl = _ttl(ttl) if ttl is not None else None
    def decide(cur, now):
        if not _mine(cur, owner, token): raise HwError('not your lease (holder: %s%s)' % ((cur or {}).get('owner'), ', token mismatch' if (cur or {}).get('owner') == owner else ''))
        t = ttl or cur.get('ttl', TTL)
        return dict(cur, ttl=t, expires=now + t, by='renew')
    rec = _change(decide); log('lease', 'renew', {'owner': owner, 'ttl': ttl}, _rv(rec, time.time())); return rec


def renew(owner=None, token=None, ttl=None): return _rv(_renew(owner or OWNER, token or TOKEN, ttl), time.time())


def _loud(hand):
    """D-proc-97: a hand-back that left the console unclean says so on stderr (a bridge job's log) and in hw_log: one CLEAN_FAILED line, which the bridge
    turns into the `clean_failed` field of the job's status; the hand-back itself is returned unchanged"""
    if isinstance(hand, dict) and hand.get('CLEAN_FAILED'):
        sys.stderr.write('CLEAN_FAILED: %s\n' % hand['CLEAN_FAILED']); sys.stderr.flush()
        log('lease', 'CLEAN_FAILED', {}, hand)
    return hand


def _defer_release(cur):
    """#225 round 5: a release whose cold reboot (+ the #157 retry: release_room()) does not fit before this call's deadline is DEFERRED, not run: relaunch() refuses
    a reboot it has no room for, so the lease would be freed with the console never rebooted (D-proc-102). Only inside a bridge job that holds the lease itself:
    the bridge runs `release_job` for it when the job ends (its own 470 s window, CLEAN_S), which reboots. Covers the job runner's release near HW_JOB_SOFT and every
    interactive call under the 160 s cap (console commands only run inside bridge jobs, D-proc-88). Never in release_job / release_stale (they must finish the job)."""
    jid, _tk = job_identity()
    return bool(jid and DEADLINE and cur.get('job') == jid and time.time() + release_room() > DEADLINE)


def _in_flight(owner, token):
    """#468: what a release must wait for: the holder's logged commands without a result, and any deploy_net the agent still holds (queued, running, or sent). inflight() alone lets go 60 s
    past the deploy's wait (400 s + 60 s) while the agent may still be uploading; the release is a cold reboot, so it would cut the upload (dev.xbe or test.xbe half written)"""
    out = inflight(owner, token)
    have = {e['id'] for e in out}
    return out + [{'id': i, 'owner': owner, 'cmd': 'deploy_net'} for i, _x in _deploys() if i not in have]


def release(owner=None, token=None, wait=30, _defer=True):
    """give the lease back; waits (bounded) while your own mailbox commands are still in flight, then refuses. A release that cannot also fit its cold reboot
    in this call's deadline keeps the lease for the bridge's release_job (`deferred`, _defer_release)"""
    owner, token = owner or OWNER, token or TOKEN
    n, cur = _top()
    if not cur or not cur.get('owner'): return {'released': False, 'note': 'already free'}
    if not _mine(cur, owner, token): raise HwError('not your lease (holder: %s%s)' % (cur['owner'], ', token mismatch' if cur['owner'] == owner else ''))
    end = time.time() + wait
    if DEADLINE: end = min(end, DEADLINE - 1)
    while _in_flight(owner, token) and time.time() < end: time.sleep(0.25)
    f = _in_flight(owner, token)
    if f: raise HwError('not released: your commands are still in flight %s; release again when they are done' % f)
    if _defer and _defer_release(cur):
        left = DEADLINE - time.time(); log('lease', 'release', {'owner': owner}, 'deferred')
        return {'released': False, 'deferred': 'the cold reboot of the release needs %.0f s, %.0f s are left in this call: the lease is kept and the bridge reboots the console '
                                               'and releases it when the job ends (release_job)' % (release_room(), left)}
    hand = _loud(_vpad_handback())                            # task 023 / D-proc-97: no virtual pad survives the lease, the console is left clean on the main menu
    dl = _deathless_handback()                                # task 164: scene-load's deathless goes back to its old value: on the menu now (a level the clean hand-back could not leave keeps it on)
    def decide(cur, now):
        if not cur or not cur.get('owner'): return None
        if not _mine(cur, owner, token): raise HwError('not your lease (holder: %s)' % cur['owner'])
        return {'owner': None, 'released_by': owner, 'task': cur.get('task'), 'released': now, 'by': 'release'}
    _change(decide); log('lease', 'release', {'owner': owner}, 'ok')
    if isinstance(hand, dict) and hand.get('relaunch'): _settle_mark('release reboot')       # #275: the next job's first poke waits for the rebooted console to answer
    out = {'released': True, 'vpad': hand}
    if dl is not None: out['deathless'] = dl
    return out


def release_stale():
    """#111 (item 2): release a lease whose holder job is gone, from a later job of the SAME ticket, without its token (an agent used to fake a lease
    line to get it from the job log). Only a lease that records a ticket (acquire inside a bridge job) and that ticket equal to this job's: another
    ticket's lease, one taken outside a job and one this job holds itself are refused, and so is one whose holder job still runs. The release is
    the holder's own (release(): its in-flight commands, vpad / deathless handback), made with the holder's owner and token read from the record;
    an expired record is renewed first so that handback can still talk to the console."""
    global OWNER, TOKEN
    jid, tk = job_identity()
    if jid is None or tk is None:
        raise NotSent('not sent: release_stale runs only in a bridge job whose id starts with a ticket number (D-proc-88): it releases a lease of that ticket only')
    n, cur = _top()
    if not cur or not cur.get('owner'): return {'released': False, 'note': 'already free'}
    lt, lj = cur.get('ticket'), cur.get('job')
    if lt is None or not lj: raise NotSent('not sent: the lease (holder %s, task %s) records no ticket (taken outside a bridge job, or before #111): it is not provably ticket #%d\'s' % (cur['owner'], cur.get('task'), tk))
    if lt != tk: raise NotSent('not sent: the lease (holder %s, task %s) belongs to ticket #%s, this job is #%d: only that ticket\'s jobs may release it' % (cur['owner'], cur.get('task'), lt, tk))
    if lj == jid: raise NotSent('not sent: this job took the lease itself (%s): use release' % jid)
    if job_running(lj): raise NotSent('not sent: the holder job %s still runs: the lease is not stale' % lj)
    log('lease', 'release_stale', {'job': jid, 'ticket': tk, 'holder': cur['owner'], 'holder_job': lj}, 'releasing')
    prev = OWNER, TOKEN; OWNER, TOKEN = cur['owner'], cur['token']
    try:
        if cur['expires'] <= time.time(): _renew(OWNER, TOKEN)
        out = release(OWNER, TOKEN, _defer=False)
    finally: OWNER, TOKEN = prev
    out['stale'] = {'holder': cur['owner'], 'job': lj, 'ticket': lt, 'released_by_job': jid}
    return out


def release_job():
    """D-proc-97 (#145): the bridge's own release, run (as a child with HW_JOB_ID = the ended job) after a job that failed, was killed at its budget or
    simply forgot: a lease still held by THIS job id is released the way its holder would (in-flight commands bounded by the deadline, then the clean
    hand-back: main menu, one player, virtual pads off). Another job's lease, or none, is left alone."""
    global OWNER, TOKEN
    jid, tk = job_identity()
    if jid is None: raise NotSent('not sent: release_job runs only in a bridge job (the bridge runs it for the job that ended)')
    n, cur = _top()
    if not cur or not cur.get('owner'): return {'released': False, 'note': 'already free'}
    if cur.get('job') != jid: return {'released': False, 'note': 'the lease (holder %s) is not this job\'s' % cur['owner']}
    log('lease', 'release_job', {'job': jid, 'holder': cur['owner']}, 'releasing')
    prev = OWNER, TOKEN; OWNER, TOKEN = cur['owner'], cur['token']
    try:
        if cur['expires'] <= time.time(): _renew(OWNER, TOKEN)
        return dict(release(OWNER, TOKEN, wait=ORPHAN_WAIT_S, _defer=False), by_bridge_for=jid)     # #275: wait out a deploy the job left in flight
    finally: OWNER, TOKEN = prev


ORPHAN_WAIT_S = 240.0         # #275: how long release_job / release_orphan wait for the dead holder's own in-flight commands (a deploy_net: ~220 s) before refusing


def release_orphan(holder_job):
    """#275 (case 3): the bridge, starting job J, frees a lease that a FINISHED job `holder_job` (any ticket) left behind: its release_job could not finish (a deploy
    still in flight, CLEAN_FAILED) and the lease would block every later job for its whole ttl. Safe because: it runs only inside a bridge job (J's status says
    running; the bridge runs one job at a time and has not spawned J's script yet); the lease must record exactly holder_job, whose status file must not say
    running (a job still running is never touched); and it is the holder's own release (release(): its in-flight commands first, then the clean hand-back: cold
    reboot, main menu, one player, pads off), so nothing is released while a command of the holder is still on the console: it refuses while the agent queue
    or an in-flight command remains. A lease taken outside a job (no job id) is never matched."""
    global OWNER, TOKEN
    jid, tk = job_identity()
    if jid is None: raise NotSent('not sent: release_orphan runs only in a bridge job (the bridge runs it for the job it is starting)')
    if not isinstance(holder_job, str) or not re.fullmatch(r'[A-Za-z0-9._-]+', holder_job) or holder_job == jid:
        raise NotSent('not sent: %r is not another job\'s id' % (holder_job,))
    n, cur = _top()
    if not cur or not cur.get('owner'): return {'released': False, 'note': 'already free'}
    if cur.get('job') != holder_job: raise NotSent('not sent: the lease (holder %s, task %s) records job %s, not %s: not released' % (cur['owner'], cur.get('task'), cur.get('job'), holder_job))
    if job_running(holder_job): raise NotSent('not sent: the holder job %s still runs: the lease is not stale' % holder_job)
    q = queue()
    if q: raise NotSent('not sent: the console still has work queued or running (%s): the lease of %s is released when it is done' % (q, holder_job))
    log('lease', 'release_orphan', {'job': jid, 'holder': cur['owner'], 'holder_job': holder_job}, 'releasing')
    prev = OWNER, TOKEN; OWNER, TOKEN = cur['owner'], cur['token']
    try:
        if cur['expires'] <= time.time(): _renew(OWNER, TOKEN)
        out = release(OWNER, TOKEN, wait=ORPHAN_WAIT_S, _defer=False)
    finally: OWNER, TOKEN = prev
    out['orphan'] = {'holder': cur['owner'], 'job': holder_job, 'ticket': cur.get('ticket'), 'released_by_job': jid}
    return out


def lease_status():
    n, cur = _top(); now = time.time()
    if not cur or not cur.get('owner'): return {'n': n, 'free': True, 'last': {k: v for k, v in (cur or {}).items() if k != 'token'}}
    return dict(_rv(cur, now), free=False, expired=cur['expires'] <= now)


# ------------------------------------------------------------------------------------------------ console-down latch
# hw_console_down.json exists = the console needs a human (hard lock, no network, hang that only a reset clears, or
# an ereset that leaves it on the dashboard). Every console command and acquire is refused (exit 3); state / health
# may probe once per PROBE_EVERY s across all agents; `console-up --confirm-owner-reset` or a live-proved --self-recovered moves the record to old/.
def latch_path(): return P('hw_console_down.json')


def latched():
    if DRY is not None or not os.path.exists(latch_path()): return None
    try: return read_json(latch_path(), 1.0)
    except (OSError, ValueError): return {'reason': '(record unreadable)'}


def _down_msg(rec):
    return ('CONSOLE DOWN: needs the owner (%s; %s by %s). Stop console work and report it: the PM clears this after the '
            'owner power-cycles it (console-up --owner pm --confirm-owner-reset) (%s). '
            'If health reports recovered, the PM may try console-up --self-recovered --note ... (live proof + boot id: it needs a boot id in the ping, task 198, and refuses a reboot without a crash record naming the crashed boot)' % (rec.get('reason'), rec.get('t'), rec.get('owner'), latch_path()))


def _agent_guard_lines(n=12):
    """BUG-025: the agent's GUARD lines (agent.log tail): did its unattended 'E' 'X' relaunch fire before the console went
    silent? (a relaunch from XNet's DPC, or one still booting, looks like a hard lock to `health`)"""
    try:
        with open(P('agent.log'), 'rb') as f:
            f.seek(0, 2); k = f.tell(); f.seek(max(0, k - 200000)); t = f.read().decode('utf-8', 'replace')
        return [l[:200] for l in t.splitlines() if 'GUARD' in l][-n:]
    except OSError as e: return ['(agent.log: %s)' % e]


def _evidence(extra):
    try: p = status().get('pong') or {}
    except HwError: p = {}
    ev = dict(extra, pong={k: p.get(k) for k in ('build', 'map', 'map_type', 'ticks', 'presents')}, last_log=log_tail()[-20:],
              agent_guard=_agent_guard_lines())
    try:                                           # 194b: the last answer the agent heard, the baseline --self-recovered compares with
        age = status().get('pong_age_s')
        if p.get('build') and isinstance(p.get('presents'), int) and isinstance(age, (int, float)):
            ev['last_answer'] = {'t': time.time() - age * TS, 'build': p['build'], 'presents': p['presents'], 'ticks': p.get('ticks'), 'map': p.get('map'),
                                 'boot': _boot_id(p.get('boot'))}              # 194c: None until the console's ping carries it (task 198)
    except HwError: pass
    try: since = os.path.getmtime(P('deployed.txt'))
    except OSError: since = 0
    crashes = [c for c in glob.glob(os.path.join(data_dir(), 'telemetry', 'crash_*.txt')) if os.path.getmtime(c) > since]
    if crashes:
        c = max(crashes, key=os.path.getmtime)
        with open(c, errors='replace') as f: ev['crash'] = {'file': c, 'text': f.read(3000)}
    return ev


def set_latch(reason, **extra):
    """record why the console is down (first writer wins) and raise ConsoleDown"""
    if DRY is not None: raise ConsoleDown('CONSOLE DOWN (dry run, not latched): ' + reason)
    rec = latched()
    if rec is None:
        rec = {'id': uuid.uuid4().hex[:8], 't': iso(time.time()), 'ts': time.time(), 'owner': OWNER, 'reason': reason,
               'last_probe': time.time(), 'evidence': _evidence(extra)}
        try:
            fd = os.open(latch_path(), os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o644)
            with os.fdopen(fd, 'w') as f: f.write(json.dumps(rec, indent=1, default=str))
        except FileExistsError: rec = latched() or rec
    log('hw', 'console_down', {'reason': reason}, rec.get('reason'))
    raise ConsoleDown(_down_msg(rec))


_PROBE = []                                        # non-empty while a rate-limited probe runs on a latched console
def _probe_file(rec, k): return P('hw_console_down.probes', '%s_%06d' % (rec['id'], k))


def probes(rec):
    """probes of this latch so far: hw_console_down.probes/<latch id>_<k>, each created once with O_EXCL and holding
    its time (the down record itself is never rewritten: a rewrite was not reliably visible on the PC mount)"""
    d = P('hw_console_down.probes')
    ks = [int(f[-6:]) for f in (os.listdir(d) if os.path.isdir(d) else []) if re.fullmatch(r'%s_\d{6}' % rec.get('id'), f)]
    k = max(ks) if ks else 0
    while os.path.exists(_probe_file(rec, k + 1)): k += 1                   # a directory listing may lag
    return k


def _probe_time(rec, k):
    if k == 0: return rec['ts']
    p = _probe_file(rec, k)
    try:
        with open(p) as f: return float(f.read())
    except (OSError, ValueError): pass
    try: return os.path.getmtime(p)                 # being written: its mtime (~now) -> no probe
    except OSError: return time.time()


def _probe_gate():
    """latched: allow this state / health only if nobody probed in PROBE_EVERY s; the slot is taken by creating probe
    k+1 with O_EXCL (of two agents only one gets it). Unreadable record, lagging listing, any doubt: no probe."""
    rec = latched()
    if rec is None: return None
    if not rec.get('id') or not rec.get('ts'): raise ConsoleDown(_down_msg(rec) + '; down record unreadable: no probe')
    k = probes(rec); wait = PROBE_EVERY - (time.time() - _probe_time(rec, k))
    if wait > 0: raise ConsoleDown(_down_msg(rec) + '; next probe allowed in %d s' % (wait + 1))
    os.makedirs(P('hw_console_down.probes'), exist_ok=True)
    try: fd = os.open(_probe_file(rec, k + 1), os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o644)
    except FileExistsError: raise ConsoleDown(_down_msg(rec) + '; another agent is probing')
    with os.fdopen(fd, 'w') as f: f.write('%.3f' % time.time())
    return dict(rec, probes=k + 1)


def _probe(fn):
    rec = _probe_gate()
    if rec is None: return fn()
    _PROBE.append(1)
    proof = {'latch_id': rec['id'], 'probe': rec['probes'], 'ts': time.time(), 'health': 'unconfirmed'}
    try:
        out = fn()
        if out.get('health') == 'alive' and out.get('pong'):
            first = out['pong']; nap(3)
            try: second = agent('ping', 10, timeout=3) or {}
            except HwError as e: out['recovery_note'] = 'second pong failed: %s' % e
            else:
                proof['pongs'] = [first, second]
                if _pongs_advance(first, second):
                    out['health'] = proof['health'] = 'recovered'
                    out['pongs'] = [first, second]
                    out['recovery_note'] = 'advisory only: console-up --self-recovered pings again and classifies the gap itself'
                else: out['recovery_note'] = 'recovery unconfirmed: presents did not advance on the same build'
    finally:
        del _PROBE[:]
        # 194b: nothing on disk authorizes clearing (an unsigned result file was forgeable and had no age): the latch stays,
        # console-up --self-recovered pings the console itself.
    out['console_down'] = _down_msg(rec); return out


def _pongs_advance(first, second):
    a, b = first.get('presents'), second.get('presents')
    return (isinstance(a, int) and isinstance(b, int) and bool(first.get('build')) and
            first.get('build') == second.get('build') and 0 < ((b - a) & 0xffffffff) < 0x80000000)


EXIT_SELF_CRASHED = 4                              # console-up --self-recovered: cleared after a crash + reboot (0 = link gap, 1 = refused)
AUDIT = 'hw_console_down_audit.log'


def _live_pongs():
    """two pings now, >= 2 console-s apart, each from the console itself (not from any file): [(t, pong), (t, pong)]"""
    got = []; _PROBE.append(1)                       # (no lease: the PM holds none; agent() still refuses a busy agent)
    try:
        for i in range(2):
            if i: nap(2.5)
            t = time.time(); p = agent('ping', 10, timeout=3) or {}
            got.append((t, dict({k: p.get(k) for k in ('build', 'presents', 'ticks', 'map')}, boot=_boot_id(p.get('boot')))))
    except HwError as e: raise HwError('not cleared: no live proof, the console did not answer two pings now (%s)' % str(e)[:200])
    finally: del _PROBE[:]
    return got


def _boot_id(v):
    """the console's boot id (32-bit, constant for one boot; ping reply field `boot`, task 198): an int, or hex text as the
    crash record prints it. Anything else (absent, bool, out of range, not hex) -> None"""
    if isinstance(v, bool): return None
    if isinstance(v, int): return v if 0 <= v <= 0xffffffff else None
    if isinstance(v, str):
        try: return int(v.strip(), 16) if re.fullmatch(r'(?:0x)?[0-9A-Fa-f]{1,8}', v.strip()) else None
        except ValueError: return None
    return None


def _record_names(path, boot, build):
    """does this crash record NAME the crashed boot and build, by its content (lines `boot <hex>` and `build <tag>`; each
    present only with that value)? File times and names say nothing about which boot a record belongs to."""
    try:
        with open(path, 'rb') as f: text = f.read(20000).decode('latin-1')
    except OSError: return False
    boots = {_boot_id(m) for m in re.findall(r'^boot[ \t]*[=:]?[ \t]*(\S+)[ \t]*$', text, re.M | re.I)}
    builds = set(re.findall(r'^build[ \t]*[=:]?[ \t]*(\S+)[ \t]*$', text, re.M | re.I))
    return boots == {boot} and builds == {build}


def _crash_record(boot, build, extra=()):
    """a crash record (agent-delivered mod/telemetry/crash_*.txt, or pulled from the console: `extra`) whose content names
    boot + build; None if none does"""
    paths = sorted(set(glob.glob(os.path.join(data_dir(), 'telemetry', 'crash_*.txt'))) | set(extra))
    return next((p for p in paths if _record_names(p, boot, build)), None)


def _pull_crash_log():
    """a crash the agent never received may still sit in D:\\crash.log: pull it (get archives its CRC-valid slots into
    telemetry/). Returns the saved paths; they authorize a clear only when their CONTENT names the crashed boot."""
    _PROBE.append(1)
    try: r = get('crash.log', 'mod/telemetry/console/crash_pull.log', overwrite=True)
    finally: del _PROBE[:]
    return list(r.get('reports') or [])


CRASH_DIR_FILES = re.compile(r'crash000[0-9]\.(txt|tmp)', re.I)   # the report files of the playtest build's writer (src/playtest/pt_crash.c: crash0001.txt / crash0002.txt, one crash0000.tmp)


def pull_crash_reports(local_dir='mod/telemetry/console/crashes'):
    """#323 (D-arch-91): the playtest build keeps its kernel-stop reports in D:\\crashes (crash0001.txt, crash0002.txt; a stray crash0000.tmp is a failed
    write, not a report and not pulled). Copy each report into `local_dir` (telemetry, git-ignored), next to the crash.log pull; never raises for a
    missing folder (the console has none until a stop was recorded). Returns [{'name', 'local', 'bytes'}] in name order."""
    got = []
    for name, size, kind in sorted(_ls('crashes', missing_ok=True)):
        if kind != 'f' or not CRASH_DIR_FILES.fullmatch(name) or name.lower().endswith('.tmp'): continue
        r = get('crashes\\' + name, local_dir.rstrip('/') + '/' + name, overwrite=True)
        got.append({'name': name, 'local': r['local'], 'bytes': r['bytes']})
    return got


def _self_recover(rec, owner, note):
    """live proof + classification by BOOT ID (194c). Returns (class, details); raises HwError when it must not clear.
    link gap = same boot as the latch's last answer; crash + reboot = another boot AND a crash record naming the latched boot
    and build; everything else (no boot id on either side, another boot without such a record, presents contradicting) is refused."""
    base = (rec.get('evidence') or {}).get('last_answer') or {}
    t0, b0, p0, bt = base.get('t'), base.get('build'), base.get('presents'), _boot_id(base.get('boot'))
    if not (isinstance(t0, (int, float)) and b0 and isinstance(p0, int)):
        raise HwError('not cleared: this latch records no last answer (build / presents / time) to compare with; only --confirm-owner-reset')
    if bt is None: raise HwError('not cleared: needs a boot id: task 198 (this latch\'s last answer has none); only --confirm-owner-reset')
    (t1, a), (t2, b) = _live_pongs()
    if not (a['build'] and a['build'] == b['build'] and isinstance(a['presents'], int) and isinstance(b['presents'], int)
            and (t2 - t1) / TS >= 2.0 and 0 < ((b['presents'] - a['presents']) & 0xffffffff) < 0x80000000):
        raise HwError('not cleared: the two live answers are not one build with advancing presents >= 2 s apart (%s, %s)' % (a, b))
    if a['boot'] is None or b['boot'] is None: raise HwError('not cleared: needs a boot id: task 198 (the console\'s ping has none)')
    if a['boot'] != b['boot']: raise HwError('not cleared: the boot id changed between the two live answers (%s, %s)' % (a, b))
    gap = int(time.time() - t0)
    info = {'gap_s': gap, 'build_before': b0, 'build_now': b['build'], 'presents_before': p0, 'presents_now': b['presents'],
            'boot_before': bt, 'boot_now': b['boot'], 'live_pongs': [a, b]}
    if b['boot'] == bt:                                # the console never restarted: the link was down
        if b['build'] != b0 or ((b['presents'] - p0) & 0xffffffff) >= 0x80000000:   # sanity only
            raise HwError('not cleared, contradictory: same boot id but build %s -> %s, presents %d -> %d; only --confirm-owner-reset' % (b0, b['build'], p0, b['presents']))
        return 'link-gap', info
    pulled = []                                        # another boot: only a crash record naming the latched boot clears
    crash = _crash_record(bt, b0)
    if not crash:
        try: pulled = _pull_crash_log()
        except Exception as e: info['crash_log_pull'] = 'failed: %s' % str(e)[:150]
        _PROBE.append(1)
        try: info['crash_dir_pull'] = [g['local'] for g in pull_crash_reports()]
        except Exception as e: info['crash_dir_pull'] = 'failed: %s' % str(e)[:150]
        finally: del _PROBE[:]
        crash = _crash_record(bt, b0, pulled)
    if not crash:
        raise HwError('not cleared: the console REBOOTED during the gap (boot %08X -> %08X, build %s -> %s) and no crash record names boot %08X in build %s '
                      '(crash.log: %s). An owner reset, power cycle or hard hang: owner-only (console-up --confirm-owner-reset)'
                      % (bt, b['boot'], b0, b['build'], bt, b0, info.get('crash_log_pull') or '%d report(s) pulled, none match' % len(pulled)))
    keep = os.path.join(AG, 'old', 'hw_console_down_crash_%s_%s.txt' % (time.strftime('%Y%m%d_%H%M%S'), rec['id']))
    os.makedirs(os.path.dirname(keep), exist_ok=True); shutil.copy2(crash, keep)
    info.update(crash_file=crash, crash_copy=keep, crashed_in=b0)
    return 'crash-reboot', info


def console_up(owner, note, confirm=False, self_recovered=False):
    """PM clears after the owner reset it (--confirm-owner-reset), or with live proof (--self-recovered, 194b/c): the console
    answers two pings now and the BOOT ID decides: same boot as the latch = link gap (clear, exit 0); another boot + a crash record
    naming the latched boot and build = crash + reboot (clear, exit 4); no boot id (every build before task 198), another boot
    without such a record, or anything unclear = refused. Each self-clear is appended to AUDIT after it happened. The latch is archived."""
    if confirm and self_recovered: raise HwError('choose --confirm-owner-reset or --self-recovered')
    if not (confirm or self_recovered): raise HwError('console-up needs --confirm-owner-reset: only after the owner says the console was reset; or --self-recovered (live proof)')
    if not owner or not note: raise HwError('console-up needs --owner and --note')
    if owner.lower() != 'pm': raise HwError('console-up is for the PM only (--owner pm), with owner-reset confirmation or --self-recovered')
    rec = latched()
    if rec is None: return {'cleared': False, 'note': 'not latched'}
    cls = info = None
    if self_recovered:
        try: cls, info = _self_recover(rec, owner, note)
        except HwError: raise
        except Exception as e: raise HwError('not cleared: unexpected %s: %s' % (type(e).__name__, e))
        cur = latched()
        if not cur or cur.get('id') != rec.get('id'): raise HwError('not cleared: the latch changed while proving recovery')
        msg = ('self-recovered: link gap %d s' % info['gap_s'] if cls == 'link-gap' else
               'self-recovered: CRASHED and rebooted, crash file %s' % info['crash_file'])
    os.makedirs(P('old'), exist_ok=True)
    dst = P('old', 'hw_console_down_%s_%s.json' % (time.strftime('%Y%m%d_%H%M%S'), uuid.uuid4().hex[:4]))
    os.rename(latch_path(), dst)                    # a rename to a new name: never deleted
    rec['cleared'] = {'t': iso(time.time()), 'by': owner, 'note': note, 'method': 'self-recovered:' + cls if cls else 'owner-reset'}
    if info: rec['cleared']['proof'] = info
    with open(dst, 'w') as f: f.write(json.dumps(rec, indent=1, default=str))
    out = {'cleared': True, 'moved_to': dst}
    if info:
        try:                                        # 194c: the audit line exists only for a clear that happened (the archived latch has the proof too)
            with open(P(AUDIT), 'a') as f:
                f.write(json.dumps({'t': iso(time.time()), 'class': cls, 'gap_s': info['gap_s'], 'build_before': info['build_before'],
                                    'build_now': info['build_now'], 'boot_before': info['boot_before'], 'boot_now': info['boot_now'],
                                    'crash_file': info.get('crash_file'), 'latch': rec.get('id'), 'by': owner, 'note': note}) + '\n')
        except OSError as e: out['audit_error'] = 'cleared, but the audit log is not writable: %s' % e
        out.update({'class': cls, 'event': msg, 'gap_s': info['gap_s'], 'build_before': info['build_before'], 'build_now': info['build_now']})
        if cls == 'crash-reboot':
            out.update(crash_file=info['crash_file'], crash_copy=info['crash_copy'], crashed_in=info['crashed_in'], exit_code=EXIT_SELF_CRASHED,
                       warning='the console CRASHED and rebooted during the gap; the job that was running stays failed')
    log('hw', 'console_up', {'owner': owner, 'note': note}, msg if info else dst); return out


def need(wait=0):
    """the lease must be held by OWNER + TOKEN, unexpired, and last wait (x TS) + 10 s more (renewed when needed)"""
    if DRY is not None or _PROBE: return             # (a rate-limited probe of a latched console needs no lease)
    agent_dir_check()
    rec = latched()
    if rec: raise ConsoleDown(_down_msg(rec))
    if not OWNER: raise HwError('no owner: --owner NAME or env HW_OWNER')
    if not TOKEN: raise HwError('no token: --token or env HW_TOKEN (printed by lease acquire)')
    now = time.time(); want = wait * TS + MAILBOX_S + MARGIN; c = _LCACHE
    if (c and c[0] == (OWNER, TOKEN) and now - c[1] < 15 and c[2] - now >= max(c[3] / 2, want)
            and not os.path.exists(os.path.join(lease_dir(), '%08d.json' % (c[4] + 1)))): return   # no change since
    n, cur = _top()
    if not cur or cur.get('owner') != OWNER: raise HwError('lease not held by %s (holder: %s): lease acquire first' % (OWNER, (cur or {}).get('owner')))
    if cur.get('token') != TOKEN: raise HwError('lease held by %s but another session (token mismatch)' % OWNER)
    if cur['expires'] <= now: raise HwError('your lease expired %d s ago: lease acquire again' % (now - cur['expires']))
    if cur['expires'] - now < max(cur.get('ttl', TTL) / 2, want): cur = _renew(OWNER, TOKEN)
    if cur['expires'] - time.time() < want: raise NotSent('not sent: needs %d s but the lease ttl is %d s' % (want, cur.get('ttl', TTL)))
    n, top = _top()                                  # (after a renew: the new record's number)
    _LCACHE[:] = [(OWNER, TOKEN), time.time(), cur['expires'], cur.get('ttl', TTL), n]


# need() re-reads the lease at most every 15 s while it has plenty of time left and no newer record exists (one
# exists() for record n+1: a release by another process of the same holder, then anyone's acquire, all create it).
# A live lease cannot be taken over (takeover needs expiry). Saves ~4 file operations per command on the PC mount.
_LCACHE = []


_KEEP = [0.0]
def keep():
    """inside long waits: out of budget -> stop; every 20 s re-check (and renew) the lease"""
    if DEADLINE and time.time() > DEADLINE: raise HwError('out of this call\'s budget (nothing in flight)')
    if JOB_END and time.time() > JOB_END: raise HwError('out of the job\'s ticket budget (nothing in flight; D-proc-88)')
    if time.time() - _KEEP[0] > 20: need(); _KEEP[0] = time.time()


# ------------------------------------------------------------------------------------------------ mailbox
def _fmt(v): return ('true' if v else 'false') if isinstance(v, bool) else str(v)


def wait_result(cid, end):
    res = P('done', cid + '.result.json')
    while time.time() < end:
        if os.path.exists(res):
            try: return read_json(res)              # the agent writes it in place: may be empty / half written
            except (OSError, ValueError): pass
        time.sleep(max(0.005, 0.02 * TS))         # #71: was 0.25 s
    raise _Timeout()


SETTLE_S = 120.0                                   # #275: the most the first console command after a deploy / reboot waits for a live reply (console s, x TS)
SETTLE_CMDS = ('poke', 'cpoke', 'peek', 'peek_many')   # the telemetry (UDP) commands: they need the game thread answering, not just the agent
SETTLE_MAX_AGE = 1800.0                            # a marker older than this is dropped unread: the console has long been up
_SETTLING = [False]


def _settle_path(): return P('hw_settle.json')


def _settle_mark(why):
    """#275: the console was just deployed or rebooted (its game thread may not answer yet although status.json shows it): the next telemetry command, of
    whichever process, first waits for a live reply (_settle). A file, because every hw.py call is its own process and the next job is another one."""
    if DRY is not None: return
    _menu_last_forget()                                    # #531: a reboot: the carousel may not open where we last left it (not proven on hardware): the next menu walk is the full one
    try:
        tmp = _settle_path() + '.tmp'
        with open(tmp, 'w') as f: json.dump({'t': time.time(), 'why': why}, f)
        os.replace(tmp, _settle_path())
    except OSError: pass


def _settle():
    """#275: before the first telemetry command after _settle_mark: peek one byte until the console answers (a read, retried), bounded by SETTLE_S and the call's
    deadline; then the marker goes. NotSent (nothing was sent) when it never answers: the caller's command was not tried on a console that is not live."""
    if _SETTLING[0] or DRY is not None: return
    path = _settle_path()
    try:
        with open(path) as f: mk = json.load(f)
    except (OSError, ValueError): return
    if not isinstance(mk, dict) or time.time() - mk.get('t', 0) > SETTLE_MAX_AGE:
        try: os.remove(path)
        except OSError: pass
        return
    _SETTLING[0] = True; t0 = time.time()
    try:
        end = _end(SETTLE_S); last = None
        while True:
            try: _peek(DEATHLESS, 1); break
            except NoReply as e: last = e
            except NotSent: raise
            except Unknown as e: last = e                 # sent, no result in time: no answer yet (the 274-b death)
            except HwError: break                         # the console answered, with an error: the link is live
            if time.time() >= end:
                try: os.remove(path)                      # one wait per marker: a console that is down must not cost every later command SETTLE_S again
                except OSError: pass
                raise NotSent('not sent: the console gave no reply to a read for %.0f s after its %s (%s): not live yet; nothing was written' % (time.time() - t0, mk.get('why'), last))
            nap(2.0)
        log('hw', 'settle', {'after': mk.get('why')}, {'waited_s': round(time.time() - t0, 1)})
        try: os.remove(path)
        except OSError: pass
    finally: _SETTLING[0] = False


class NoReply(HwError): pass                      # the agent heard nothing back (UDP loss): only reads are retried; a write's lost reply is this class too (#266: poke(resend=True) may recover it)


class AgentUnavailable(HwError):
    """A preflight failed while the status still reports a heard console (no request sent)."""
    def __init__(self, message, state=None, last_command=None):
        super().__init__(message)
        self.state, self.last_command = state or {}, last_command


AGENT_RETRIES = []                                # the active job binds this journal into its result.json
AGENT_PHASE = None
LAST_COMMAND = None


def agent(cmd, wait=30, resumable=False, retries=0, io_s=0.0, **a):
    """one mailbox command; retries > 0 only for READ_ONLY commands: each "no reply" is sent again as a new command
    (a new mailbox id, logged) while the budget allows. Writes are never retried (a poke may have landed).
    #439: a LINK_SAFE read that is lost to a console link drop (no result in time, no reply, a get that stopped) is sent again, at most LINK_RETRIES
    times, once the agent hears the console again within LINK_BOUND_S; every resend is logged. Anything else keeps the "outcome unknown" stop."""
    if retries and cmd not in READ_ONLY: raise HwError('agent: %s is not read-only: no retries' % cmd)
    first = None
    for k in range(LINK_RETRIES + 1):
        try: return _agent_nr(cmd, wait, resumable, retries, io_s, **a)
        except NotSent as ns:
            if first is None: raise
            raise first.__class__('%s (link resend not sent: %s)' % (first, ns))      # a resend that cannot go: the original error
        except HwError as e:
            if first is None: first = e
            if cmd not in LINK_SAFE or resumable or k == LINK_RETRIES or not _link_lost(cmd, e) or not _link_back(cmd, a, e, k + 1): raise
            first = e


def _link_lost(cmd, e):
    """#439: the error is a lost reply (the link may have dropped), not an answer: Unknown (no result in time), NoReply, or a get / download that stopped part-way"""
    if isinstance(e, (ConsoleDown, Pending)): return False
    return isinstance(e, (Unknown, NoReply)) or (cmd == 'get' and 'incomplete' in str(e))


def _link_up(s):
    age = s.get('rx_age_s')                                   # #544: freshness only: a console answering from its link-local fallback leaves console_heard_from unset but is alive
    return age is not None and age <= LINK_FRESH_S


def _link_back(cmd, a, e, k):
    """#439: wait (at most LINK_BOUND_S console s, never past the call's or the job's end) until agent/status.json says the console is heard again (and the agent
    is idle), then True: the caller sends the read again. False: still down at the bound. Logged: hw log, the job's stderr, the result journal."""
    end = time.time() + LINK_BOUND_S * TS
    if DEADLINE: end = min(end, DEADLINE)
    if JOB_END: end = min(end, JOB_END)
    event = {'kind': 'link-drop', 'time': iso(time.time()), 'cmd': cmd, 'attempt': k, 'error': str(e)[:160], 'outcome': 'waiting'}
    AGENT_RETRIES.append(event); log('hw', 'link_drop', {'cmd': cmd, 'args': a, 'attempt': k}, event['error'], must=True)
    print('hw.py: link drop on %s (%s): waiting up to %g s for the console, then resending (%d of %d)' % (cmd, event['error'][:100], LINK_BOUND_S, k, LINK_RETRIES), file=sys.stderr)
    while True:
        need()
        try: s = status()
        except HwError: s = {}
        if _link_up(s) and (DRY is not None or not queue()): outcome = 'resent'; break
        if time.time() >= end: outcome = 'still-down'; break
        time.sleep(min(1.0 * TS, max(0.0, end - time.time())))
    event['outcome'] = outcome
    log('hw', 'link_retry', {'cmd': cmd, 'attempt': k}, outcome, must=True)
    print('hw.py: link %s: %s %s' % (outcome, cmd, 'sent again' if outcome == 'resent' else 'NOT resent (the console stayed silent past the bound)'), file=sys.stderr)
    return outcome == 'resent'


def _agent_nr(cmd, wait, resumable, retries, io_s, **a):
    """agent() without the link-drop resend: the "no reply" retries of the READ_ONLY commands"""
    err = None
    for i in range(retries + 1):
        try: return _agent1(cmd, wait, resumable, io_s, **a)
        except NotSent as ns:
            if err is None: raise
            raise NoReply('%s (retry %d not sent: %s)' % (err, i, ns))   # a retry that cannot go: the original error
        except NoReply as e:
            if i == retries: raise
            err = e; log('hw', 'retry', {'cmd': cmd, 'args': a, 'attempt': i + 2}, str(e)[:200])


def _own_queue_wait(allow):
    """the agent's queue; under `hw.py run` (HW_RUN), if everything in it is this holder's own (a command the tool
    abandoned when SIGINT hit it mid-wait: its restore must not be refused), wait for that to finish while the
    call still leaves `allow` s for the next command. Anyone else's work: returned at once (NotSent)."""
    q = queue()
    if not q or not os.environ.get('HW_RUN') or not OWNER: return q
    end = (DEADLINE - allow) if DEADLINE else time.time() + allow
    while q and time.time() < end:
        mine = [e['id'] for e in inflight(OWNER, TOKEN)]; q = queue()                  # (q after mine: a command that just
        if not q: break                                                         #  finished is in neither)
        if not all(any(i in x for i in mine) for x in q): return q             # not (only) ours
        time.sleep(max(0.02, 0.1 * TS)); q = queue()
    return q


def _write_inbox(cid, cmd, a):
    tmp = P('inbox', cid + '.tmp')
    with open(tmp, 'w') as f: json.dump(dict(a, cmd=cmd, id=cid), f)
    os.replace(tmp, tmp[:-4] + '.json')          # a new name: never overwrites


def _agent1(cmd, wait=30, resumable=False, io_s=0.0, **a):
    """one mailbox command (the same JSON as the external console command client writes). Not sent (NotSent) unless it can finish
    inside the call budget and the lease and the agent is idle; logged before sending; Unknown if no result in time.
    The time allowed: wait x TS (console time) + MAILBOX_S + io_s (real s of file I/O on the agent's side)."""
    global LAST_COMMAND
    LAST_COMMAND = {'cmd': cmd, 'args': a}
    a = {k: v for k, v in a.items() if v is not None}
    line = 'agent %s --timeout %d' % (' '.join([cmd] + ['%s=%s' % (k, _fmt(v)) for k, v in a.items()]), wait)
    if DRY is not None:
        CALLS.append(line); print('DRY ' + line, file=sys.stderr); r = DRY.cmd(dict(a, cmd=cmd))
        if r.get('timeout'): raise Unknown('%s sent (sim), no result: outcome unknown. Do NOT re-run blindly: check `inflight` and `state`' % cmd)     # (#439: the Sim's lost reply)
    else:
        need_job('agent ' + cmd)                        # #110 S2: the one place a command is written to the mailbox
        if cmd in SETTLE_CMDS: _settle()                # #275: first telemetry command after a deploy / reboot: wait for a live reply (before the deadline checks below)
        allow = wait * TS + MAILBOX_S + io_s
        need((wait * TS + io_s) / TS)
        if not resumable and DEADLINE and time.time() + allow > DEADLINE:
            raise NotSent('not sent: %s may take %.1f s, %.1f s left in this call (--budget)' % (cmd, allow, DEADLINE - time.time()))
        if JOB_END and time.time() + allow > JOB_END:   # #71 S6: whatever a script set DEADLINE to, the job's budget end holds
            raise NotSent('not sent: %s may take %.1f s, the job has %.1f s of its ticket budget left (D-proc-88)' % (cmd, allow, JOB_END - time.time()))
        q = _own_queue_wait(allow)
        if q: raise NotSent('not sent: the agent is busy %s' % q)
        cid = '%s_%s_hw%s' % (time.strftime('%H%M%S'), cmd, uuid.uuid4().hex[:6])
        log('send', cmd, a, '', must=True, id=cid, wait=wait)
        try: _write_inbox(cid, cmd, a)
        except BaseException as e:                     # #278-5: a SIGINT (hw.py run) between the 'send' line and the inbox file left a command nobody would ever answer:
            if not any(os.path.exists(p) for p in (P('inbox', cid + '.json'), P('done', cid + '.cmd.json'), P('done', cid + '.result.json'))):     # inflight() and queue() then refused the tool's own restore
                try: log('result', cmd, a, {'error': 'not written: %s' % type(e).__name__}, id=cid)
                except Exception: pass
            raise
        end = time.time() + allow
        if DEADLINE: end = min(end, DEADLINE)          # (non-resumable: the pre-check already keeps it inside)
        capped = resumable and JOB and cmd == 'deploy_net' and time.time() + DEPLOY_STEP_CAP_S * TS < end      # #529: one hung deploy must not eat the job
        if capped: end = time.time() + DEPLOY_STEP_CAP_S * TS
        try: r = wait_result(cid, end)
        except _Timeout:
            if resumable: raise Pending('%s %s still running%s; run ensure_build again to attach to it' % (cmd, cid, ' after the %.0f s step cap' % DEPLOY_STEP_CAP_S if capped else ''))
            raise Unknown('%s sent as %s, no result in %.1f s: outcome unknown. Do NOT re-run blindly: check `inflight` and `state`' % (cmd, cid, allow))
        log('result', cmd, a, r if r.get('ok') else {'error': r.get('error')}, id=cid)
    _promote_notes(cmd, r)                                                 # #584: a refusal of an earlier deploy's promote rides on THIS command's result
    if not r.get('ok'):
        e = str(r.get('error'))
        raise (NoReply if 'no reply' in e else HwError)('%s: %s' % (cmd, e))
    return r['result']


STATUS_READ_S = 10.0                               # #480: the reader retries a missing / empty / torn status.json this long (real s); the agent never writes it in place any more (job 409-r2d: 3 s was too short)


def status():
    """agent/status.json (rewritten every second by the agent); a stopped agent shows as stale in _snap"""
    if DRY is not None: return DRY.status()
    try: return read_json(P('status.json'), STATUS_READ_S)
    except FileNotFoundError: raise HwError('no %s for %.0f s: is xbox_agent.py running on the PC?' % (P('status.json'), STATUS_READ_S))
    except (OSError, ValueError) as e: raise HwError('status.json unreadable for %.0f s: %s' % (STATUS_READ_S, e))


# ------------------------------------------------------------------------------------------------ L1 primitives
def _view(s0, s1, agent_ok):
    p0, p1 = s0.get('pong') or {}, s1.get('pong') or {}
    heard = bool(s1.get('in_game')) and (s1.get('pong_age_s') if s1.get('pong_age_s') is not None else 99) < 6
    moved = p1.get('presents') != p0.get('presents')
    dt = (p1.get('ticks') or 0) - (p0.get('ticks') or 0)
    ui = p1.get('map_type') == 2 or short(p1.get('map')) == 'ui'                                  # ASSUMPTIONS ui_map
    screen = 'offline' if not heard else 'menu' if ui else 'game'
    return {'screen': screen, 'map': short(p1.get('map')) or None, 'map_type': p1.get('map_type'), 'build': p1.get('build'),
            'presents': p1.get('presents'), 'ticks': p1.get('ticks'), 'ticks_advancing': moved and dt > 0,
            'paused': screen == 'game' and moved and dt == 0, 'stale': not (agent_ok and heard and moved),         # ticks_pause
            'agent_ok': agent_ok, 'console_heard': heard, 'busy': (s1.get('busy') or {}).get('cmd'),
            'capture': p1.get('capture'), 'rec_on': p1.get('rec_on'), 'play_on': p1.get('play_on'),
            'rx_age_s': s1.get('rx_age_s'), 'pong_age_s': s1.get('pong_age_s')}


def _snap(wait=6.0, deadline=None):
    """status.json until two pongs newer than the call (ASSUMPTIONS pong_rate): agent alive (the file changes)?
    presents / ticks moving between those two pongs? (an older pong could predate a press or poke)"""
    s0 = s = status(); seen = [s0]; alive = False; end = time.time() + wait * TS + SNAP_IO_S
    if DEADLINE: end = min(end, DEADLINE)
    if deadline is not None: end = min(end, deadline)
    while time.time() < end and len(seen) < 3:
        nap(0.3); s = status(); alive = alive or s != s0
        if (s.get('pong') or {}).get('presents') != (seen[-1].get('pong') or {}).get('presents'): seen.append(s)
    return _view(seen[-2], seen[-1], alive) if len(seen) > 1 else _view(s0, s, alive)


def _live_snap():
    """Shared preflight: tolerate stale PC-agent status for <=20 s, before sending the request.
    A silent console or frozen Presents with a live agent never enters the retry loop.
    _snap is the passive health check: no extra ping/peek traffic during recovery.
    """
    v = _snap()
    if v['stale'] and v['console_heard'] and not v['agent_ok']:
        event = {'kind': 'agent-unavailable', 'time': iso(time.time()), 'phase': AGENT_PHASE, 'last_command': LAST_COMMAND,
                 'checks': [dict(v)], 'outcome': 'waiting'}
        AGENT_RETRIES.append(event)
        log('hw', 'agent_retry', {}, event)
        end = time.time() + 20.0 * TS
        if DEADLINE: end = min(end, DEADLINE)
        delay = 1.0
        try:
            while time.time() < end:
                need()                                 # honor latch, lease and the enclosing call budget
                time.sleep(min(delay * TS, max(0.0, end - time.time())))
                if time.time() >= end: break
                v = _snap(1.0, deadline=end)
                event['checks'].append(dict(v))
                log('hw', 'agent_retry_check', {}, v)
                if not v['console_heard'] or not v['stale'] or v['agent_ok']: break
                delay = min(delay * 2, 4.0)
        except BaseException as error:
            event.update(outcome='interrupted', error='%s: %s' % (type(error).__name__, error))
            log('hw', 'agent_retry_done', {}, event)
            raise
        event['outcome'] = 'recovered' if not v['stale'] else 'console-unheard' if not v['console_heard'] else 'exhausted'
        log('hw', 'agent_retry_done', {}, event)
        if v['stale'] and v['console_heard'] and not v['agent_ok']:
            raise AgentUnavailable('console not answering after agent backoff (%s)' % v, dict(v), LAST_COMMAND)
    if v['stale']:
        # Preserve the existing health / CONSOLE DOWN handling; never retry silence.
        if not v['console_heard']:
            h = health()
            if h['health'] == 'hung':
                set_latch('hung: game thread stuck (eping answers, presents frozen); only a reset clears it', health=h)
        raise HwError('console not answering (%s)' % v)
    return v


PEEK_MIN = 0x10000                                # below it: the null page, no game memory (#81)


def _peek(addr, n):
    """n bytes of console memory, in pieces of <= 1024. #81: an address below PEEK_MIN is NotSent (nothing goes out); a piece the
    agent answers with fewer bytes than asked (it answers ok with an empty hex for an unreadable address, e.g. 0) raises at once:
    the loop used to ask for the same piece forever (job 079-camoon, a peek of 0, 12 min). Each piece is at most 1 + 2 retries."""
    if addr < PEEK_MIN:
        raise NotSent('not sent: peek %#x is below %#x (the null page, no game memory): a null or small pointer was read as an address' % (addr, PEEK_MIN))
    out = b''
    while len(out) < n:
        k = min(1024, n - len(out)); a = addr + len(out)
        d = bytes.fromhex(agent('peek', 10, retries=2, addr=hex(a), len=k)['hex'])
        if len(d) != k: raise HwError('peek %#x len %d: the agent returned %d bytes (unreadable address?); not asked again' % (a, k, len(d)))
        out += d
    return out


def _u8(a): return _peek(a, 1)[0]
def _u16(a): return struct.unpack('<H', _peek(a, 2))[0]
def _u32(a): return struct.unpack('<I', _peek(a, 4))[0]


def _speed_addr():
    gt = _u32(GAME_TIME)
    if not gt: raise HwError('no game time globals (not in a game)')
    return gt + 0x18


def _speed(): return struct.unpack('<f', _peek(_speed_addr(), 4))[0]


def state(detail=True):
    """normalized console view. screen: game (a level loaded; with detail: game_speed, local players, cutscene,
    input disabled) / menu (the ui map: title OR main menu, which neither the pong nor a known byte tells apart:
    ASSUMPTIONS title_load) / offline. Console down (latched): one probe per PROBE_EVERY s across all agents."""
    return _probe(lambda: _state(detail))


def _players():
    """(local player count, input disabled) from players_globals [0x2FAD20] (the retail RE notes 2d); (None, None) if none"""
    pg = _u32(PLAYERS_G)
    if not pg: return None, None
    b = _peek(pg + 0x24, 6)
    return struct.unpack_from('<H', b)[0], bool(b[5])


def _game_detail(v):
    v['game_speed'] = _speed()
    v['local_players'], v['input_disabled'] = _players()                          # ASSUMPTIONS players
    c = _u32(CINE); v['cutscene'] = bool(_u8(c + 9)) if c else None              # the retail RE notes 2e #6


def _state(detail=True):
    need(); v = _snap()
    if v['screen'] == 'menu': v['ui'] = 'title or main menu'
    if not v['stale'] and not v['busy'] and v['screen'] == 'game':
        try:
            if detail: _game_detail(v)
            else: v['game_speed'] = _speed()
        except HwError as e: v['detail_error'] = str(e)[:120]
    if detail and not v['stale'] and not v['busy']:
        try: pk = pads(); v['pads'] = {'kinds': pk['kinds'], 'mask': pk['mask'], 'exclusive': pk['exclusive']}      # task 023
        except HwError as e: v['pads_error'] = str(e)[:120]
    log('hw', 'state', {}, v); return v


def _resolve(a):
    if isinstance(a, int): return a, None
    a = str(a)
    if a[:1].isdigit(): return int(a, 0), None
    if a in SYMS: return SYMS[a], a
    tag = (status().get('pong') or {}).get('build') or ''
    if not tag: raise HwError('symbol %s: no pong build tag' % a)
    for ext in ('.map', '.syms'):
        p = os.path.join(data_dir(), 'builds', tag + ext)
        if not os.path.exists(p): continue
        t = _symtab(p); hit = min((t[k] for k in (a, 'OCC_' + a) if k in t), default=None)
        if hit: return hit[1], a
    raise HwError('symbol %s not in builds/%s.map/.syms' % (a, tag))


_SYMTAB = {}
def _symtab(p):
    """#71: a build's .map / .syms parsed once (per file + mtime): name -> (first line, address); was a full read per symbol"""
    k = (p, os.path.getmtime(p))
    if k not in _SYMTAB:
        t = {}
        with open(p, errors='replace') as f: lines = f.read().splitlines()
        for i, l in enumerate(lines):
            w = l.split()
            try:
                if len(w) == 3 and w[1] == 'equ': t.setdefault(w[0], (i, int(w[2], 16)))
                elif len(w) >= 2: t.setdefault(w[-1], (i, int(w[0], 16)))
            except ValueError: pass
        _SYMTAB.clear(); _SYMTAB[k] = t
    return _SYMTAB[k]


def peek(addr, n=4):
    need(); a, sym = _resolve(addr); d = _peek(a, int(n))
    out = {'addr': hex(a), 'sym': sym, 'hex': d.hex()}; log('hw', 'peek', {'addr': addr, 'len': n}, out); return out


def guarded(a, n): return a <= GUARD[1] and a + n > GUARD[0]       # both ends inclusive


def in_code(a, n): return any(a < hi and a + n > lo for lo, hi in CODE_RANGES)


def _code_refusal(what, a, n):
    if a >= CODE_MAX:                              # DOLBY: read-only data above .data, outside the code poke's range too
        return HwError('%s %#x+%d lies in a read-only section of the game image (DOLBY, XBE flags 0x6, CR0.WP set): a plain poke would fault the console; '
                       'the code poke (--code) covers only 0x10000..%#x' % (what, a, n, CODE_MAX))
    return HwError('%s %#x+%d lies in the game CODE or read-only data (XBE section flags without writable, CR0.WP set): a plain poke would fault the console (HW 11-23 at 0x71D00). Use `poke ADDR HEX --code` '
                   '(the agent\'s code poke: write protect cleared, interrupts off, read back; telem / study / ptagent builds that answer the K packet)' % (what, a, n))


def poke_many(writes, checks=()):
    """Sweep transaction: validate ALL writes, batch old bytes + baseline checks, then W/reply per write.
    Returns old bytes by address (including baseline checks). Caller verifies once AFTER settling with _peek_many(batch=True).
    Writes are never retried; same guarded-address rule and old/new audit log as poke()."""
    need(); enc = []
    for sym, hx in writes:
        a, name = _resolve(sym); d = bytes.fromhex(hx)
        if not d: raise HwError('poke_many: no bytes')
        if guarded(a, len(d)) and not ALLOW_GUARDED: raise HwError('poke_many overlaps guarded pointers: %s' % sym)
        if in_code(a, len(d)): raise _code_refusal('poke_many', a, len(d))
        enc.append((a, name, d))
    old = _peek_many([(a, len(d)) for a, _, d in enc] + list(checks), batch=True)
    for a, name, d in enc:
        for i in range(0, len(d), 51):
            rb = bytes.fromhex(agent('poke', 10, addr=hex(a + i), hex=d[i:i + 51].hex())['readback'])
            if rb != d[i:i + 51]: raise HwError('poke_many: bad write acknowledgement at %x' % (a + i))
        log('hw', 'poke', {'addr': name or hex(a), 'hex': d.hex()}, {'old': old[a].hex(), 'new': d.hex(), 'batch': True})
    return old


def poke(addr, hx, verify=True, allow_guarded=None, code=False, resend=False):
    """write hex at addr|sym (51-byte pieces). Refuses 0x2E40C0..0x2E4300 unless allowed. Always reads the old
    bytes first; verify: also check the agent's read-back. A poke into the game's read-only CODE (CODE_RANGES) is refused here
    (it would fault the console) unless code=True (`--code`), which sends the agent's code poke (cpoke: write protect cleared, interrupts
    off); code=True is accepted anywhere in the image below .data (0x10000..CODE_MAX: the D3D section's code too), refused outside it.
    #266: a piece whose reply is lost ("no reply", UDP) is not re-sent blindly: after <= 5 s the target is peeked (read-only, retried): the intended bytes =
    applied (success, logged); the old bytes = sent once more and verified; else, or on a second loss, the error. Only a plain data poke: not code, not guarded,
    verify on, and only when the caller opts in with resend=True (default False, fail closed: a command poke the game consumes or resets would read back as the old
    value and run twice). Opted in: the PLAYER_COUNT and DEATHLESS data pokes of to_game / scene_prepare (_reset_split, _set_split, set_deathless)."""
    need(); a, sym = _resolve(addr); data = bytes.fromhex(hx)
    if not data: raise HwError('poke: no bytes')
    if guarded(a, len(data)) and not (ALLOW_GUARDED if allow_guarded is None else allow_guarded):
        raise HwError('poke %s+%d overlaps the guarded 0x%X..0x%X (pointers; HW crash 10-24): --allow-guarded to force'
                      % (hex(a), len(data), GUARD[0], GUARD[1]))
    if code:
        if not (0x10000 <= a and a + len(data) <= CODE_MAX): raise HwError('poke --code %#x+%d: outside the image 0x10000..%#x (the code poke is for game code only)' % (a, len(data), CODE_MAX))
    elif in_code(a, len(data)): raise _code_refusal('poke', a, len(data))
    old = _peek(a, len(data)).hex(); rb = b''
    can_recover = resend and verify and not code and not guarded(a, len(data))
    for i in range(0, len(data), 51):
        try: rb += bytes.fromhex(agent('cpoke' if code else 'poke', 10, addr=hex(a + i), hex=data[i:i + 51].hex())['readback'])
        except NoReply as e:
            if not can_recover: raise
            rb += _poke_lost(a + i, data[i:i + 51], bytes.fromhex(old)[i:i + 51], e)
    out = {'addr': hex(a), 'sym': sym, 'old': old, 'new': data.hex(), 'readback': rb.hex(), 'code': bool(code)}
    log('hw', 'cpoke' if code else 'poke', {'addr': addr, 'hex': hx}, out)
    if verify and rb[:len(data)] != data: raise HwError('poke %s: read back %s, wanted %s' % (hex(a), rb.hex(), data.hex()))
    return out


def _poke_lost(a, piece, was, err):
    """#266: the reply of a plain data poke was lost. Wait <= 5 s, peek the target: intended bytes -> applied; old bytes -> one more send, whose reply
    must come; anything else (the game changed it, or it is not what we wrote) -> the original error. Returns the bytes read back."""
    nap(5); cur = _peek(a, len(piece))
    if cur == piece:
        log('hw', 'poke_lost', {'addr': hex(a), 'hex': piece.hex()}, 'poke reply lost, verified by peek'); return cur
    if cur != was: raise err
    log('hw', 'poke_lost', {'addr': hex(a), 'hex': piece.hex()}, 'poke reply lost, not applied (old bytes): sent once more')
    return bytes.fromhex(agent('poke', 10, addr=hex(a), hex=piece.hex())['readback'])


_VPAD = []                                         # [highest presents seen, time of the last sync, mask held, exclusive held]


def _port(p):
    try: p = int(p)
    except (TypeError, ValueError): raise HwError('port %r: 0..3' % (p,))
    if not 0 <= p <= 3: raise HwError('port %d: 0..3 (XAPI / Halo numbers; port 0 = the console\'s front socket 1)' % p)
    return p


def _portmask(v, what='ports'):
    """'0,3' / '0 3' / [0, 3] / 3 / '' -> bit mask 0..15"""
    if v is None or v == '': return 0
    items = v if isinstance(v, (list, tuple)) else re.split(r'[,\s+]+', str(v).strip()) if isinstance(v, str) else [v]
    m = 0
    for x in items:
        if str(x) == '': continue
        try: m |= 1 << _port(x)
        except HwError: raise HwError('%s=%s: port numbers 0..3 separated by commas' % (what, v))
    return m


def _ports_of(m): return [p for p in range(4) if m >> p & 1]


def _vp_base():
    """address of telem_vp (telem / study / ptagent builds only; release and playtest have no virtual pads)"""
    try: return _resolve(VP_SYM)[0]
    except HwError as e: raise HwError('%s (virtual pads need a telem or pta build)' % e)


def _vp_write(a, data, was=None):
    """one agent poke (<= 51 bytes, so one 'W' packet = one atomic write on the game thread) + the read-back check.
    Presses are 20-byte mailbox writes: the read-back may show the count already used (n <= sent), never other bytes.
    #275 (268-b2: a press lost its reply while a level loaded): `was` = the idle slot (n = 0) read just before; a lost reply is settled by one peek of the slot:
    n > 0 with the pad bytes sent = applied (the game is using it, only our write can have set that); the pad bytes still the old ones = not applied, sent once more;
    a count of 0 with pad bytes equal to the old ones cannot tell a used-up press from a lost one: the error stands (a second press would be a double input)."""
    try: r = bytes.fromhex(agent('poke', 10, addr=hex(a), hex=data.hex())['readback'])[:len(data)]
    except NoReply:
        if was is None or len(data) != 20 or len(was) != 20 or struct.unpack('<H', was[:2])[0]: raise
        nap(5); cur = _peek(a, 20); n = struct.unpack('<H', cur[:2])[0]
        if cur[2:] == data[2:] and 0 < n <= struct.unpack('<H', data[:2])[0]:
            log('hw', 'poke_lost', {'addr': hex(a), 'hex': data.hex()}, 'press reply lost, verified by peek (in use)'); r = cur
        elif cur[2:] == was[2:] and n == 0 and data[2:] != was[2:]:
            log('hw', 'poke_lost', {'addr': hex(a), 'hex': data.hex()}, 'press reply lost, not applied: sent once more')
            r = bytes.fromhex(agent('poke', 10, addr=hex(a), hex=data.hex())['readback'])[:len(data)]
        elif cur[2:] == data[2:] and n == 0 and data[2:] != was[2:]:
            log('hw', 'poke_lost', {'addr': hex(a), 'hex': data.hex()}, 'press reply lost, verified by peek (already used up)'); r = cur
        else: raise
    ok = r == data or (len(data) == 20 and r[2:] == data[2:] and struct.unpack('<H', r[:2])[0] <= struct.unpack('<H', data[:2])[0])
    if not ok: raise HwError('poke %s: read back %s, wanted %s' % (hex(a), r.hex(), data.hex()))
    return r


def _vpad(port=0):
    """port can take a press: its mask bit is set (a real pad there still wins; ASSUMPTIONS vpad). Sent once, again after
    a reboot / relaunch (presents went down: the mask is gone) and at least every 60 s. Never clears a bit that is set."""
    port = _port(port); bit = 1 << port
    pr = ((status().get('pong') or {}).get('presents') or 0)
    if _VPAD and pr >= _VPAD[0] and time.time() - _VPAD[1] < 60 * TS and _VPAD[2] & bit: _VPAD[0] = pr; return
    base = _vp_base(); held = (_VPAD[2], _VPAD[3]) if _VPAD else (0, 0)
    cur = bytes(2) if _VPAD and pr < _VPAD[0] else _peek(base, 2)          # (a relaunch zeroed it)
    want = (cur[0] | held[0] | bit, cur[1] | held[1])
    if bytes(want) != cur: _vp_write(base, bytes(want))
    _VPAD[:] = [pr, time.time(), want[0], want[1]]


def _hold_wait(sec):
    """a console-time wait inside a call: the lease is re-checked and the budget enforced (keep)"""
    end = time.time() + sec * TS
    while True:
        keep(); left = end - time.time()
        if left <= 0: return
        time.sleep(min(left, 5.0 * TS if TS < 1 else 5.0))


def press(buttons='', frames=6, release=6, lx=0, ly=0, rx=0, ry=0, port=0, wait=True):
    """hold buttons / sticks on a port for `frames` controller reads, then `release` frames of nothing. The input is
    a 20-byte mailbox write to telem_vp.inj[port] ({n, gamepad}); the console lays it over the port's pad (a fake
    pad: neutral under it; a real pad: its own state returns when n is used up). Needs a telem / pta build.
    wait=False (task 027, hwcap bursts): return once the mailbox write is read back; the console keeps pressing for `frames` while the caller
    arms / triggers a burst (the next press on this port waits for this one to be used up)."""
    need(); port = _port(port)
    names = [b.strip().upper() for b in str(buttons or '').replace('+', ',').split(',') if b.strip()]
    bad = [b for b in names if b not in BUTTONS]
    if bad: raise HwError('unknown button(s) %s (have %s)' % (bad, ' '.join(BUTTONS)))
    for v in (lx, ly, rx, ry):
        if not -32768 <= int(v) <= 32767: raise HwError('stick value %s outside -32768..32767' % v)
    if not 1 <= int(frames) <= 3000: raise HwError('frames 1..3000')
    frames, release = int(frames), int(release)
    secs = (frames + release) / 30.0 + 0.2
    if DEADLINE and time.time() + secs * TS + 4 * MAILBOX_S > DEADLINE:
        raise NotSent('not sent: a %d-frame press may take %.1f s, %.1f s left in this call (--budget)' % (frames, secs * TS + 4 * MAILBOX_S, DEADLINE - time.time()))
    need(secs + 10)
    _vpad(port)
    dig = 0; ana = bytearray(8)
    for b in names:
        if b in ('UP', 'DOWN', 'LEFT', 'RIGHT', 'START', 'BACK', 'L3', 'R3'): dig |= 1 << ('UP DOWN LEFT RIGHT START BACK L3 R3'.split().index(b))
        else: ana[('A B X Y BLACK WHITE LT RT'.split()).index(b)] = 255
    pad = struct.pack('<H8s4h', dig, bytes(ana), int(lx), int(ly), int(rx), int(ry))
    slot = _vp_base() + 4 + 20 * port; end = time.time() + 30 * TS          # a still-running press on this port is not overwritten
    was = _peek(slot, 20)
    while struct.unpack('<H', was[:2])[0] and time.time() < end: keep(); time.sleep(0.25 * TS); was = _peek(slot, 20)
    wr = _vp_write(slot, struct.pack('<H', frames) + pad, was)
    if wait: _hold_wait(secs)
    out = {'pressed': names, 'frames': frames, 'port': port, 'readback_n': struct.unpack('<H', wr[:2])[0]}
    log('hw', 'press', {'buttons': names, 'frames': frames, 'port': port, 'lx': lx, 'ly': ly, 'rx': rx, 'ry': ry, 'wait': wait}, out); return out


def move(lx, ly, ticks, port=0): return press('', ticks, 6, lx=lx, ly=ly, port=port)
def look(rx, ry, ticks, port=0): return press('', ticks, 6, rx=rx, ry=ry, port=port)
def buttons(names, frames=6, port=0): return press(names, frames, port=port)


def pads():
    """who is on each port (task 023): handle [0x276A4C + 4p] = real (an XAPI pointer) / virtual (0x7AD00001 + p) / none,
    the mask / exclusive bits, Halo's "was connected" byte 0x2E4674[p] and the press count left in the mailbox"""
    need(); base = _vp_base()
    h = _peek(HANDLES, 16); vp = _peek(base, VP_SIZE); wc = _peek(WAS_CONN, 4)
    out = []
    for p in range(4):
        hv = struct.unpack_from('<I', h, 4 * p)[0]
        kind = 'none' if hv == 0 else 'virtual' if hv == FAKE_H + p else 'wrong_fake' if FAKE_H <= hv < FAKE_H + 4 else 'real'
        out.append({'port': p, 'kind': kind, 'handle': hex(hv), 'mask': bool(vp[0] >> p & 1), 'exclusive': bool(vp[1] >> p & 1),
                    'was_connected': wc[p], 'press_n': struct.unpack_from('<H', vp, 4 + 20 * p)[0]})
    res = {'ports': out, 'kinds': [o['kind'] for o in out], 'mask': vp[0], 'exclusive': vp[1], 'virtual': [o['port'] for o in out if o['kind'] == 'virtual']}
    log('hw', 'pads', {}, res); return res


def vpad(ports='', exclusive=''):
    """virtual pads on `ports` (e.g. '0,3'): an empty port gets a fake pad, a real pad in it keeps working (and wins the
    frame it is plugged in); exclusive= (a subset) also ignores the real pad of that port. `off` clears every port.
    Replaces the old takeover of port 0 (ASSUMPTIONS vpad)."""
    need()
    if str(ports).strip().lower() in ('off', 'none'): return vpad_off()
    mask = _portmask(ports); excl = _portmask(exclusive, 'exclusive')
    if not mask: raise HwError('vpad: ports=0,3 (port numbers 0..3) or `vpad off`')
    if excl & ~mask: raise HwError('exclusive=%s: not in ports=%s' % (_ports_of(excl), _ports_of(mask)))
    base = _vp_base(); _vp_write(base, bytes([mask, excl]))
    pr = ((status().get('pong') or {}).get('presents') or 0); _VPAD[:] = [pr, time.time(), mask, excl]
    out = {'ports': _ports_of(mask), 'exclusive': _ports_of(excl)}; log('hw', 'vpad', {'ports': ports, 'exclusive': exclusive}, out); return out


def _seat_ports(n):
    """the ports of the n local players: the join list entry of seat i (-1 or unreadable: port i)"""
    try: jl = struct.unpack('<4h', _peek(JOIN_LIST, 8))
    except (HwError, struct.error): jl = (-1,) * 4
    return [jl[i] if 0 <= jl[i] <= 3 else i for i in range(min(int(n or 0), 4))]


def vpad_off():
    """mask, exclusive and every press in flight cleared (all ports). Warns when a split-screen game is running and a
    virtual port exists: Halo sees that pad unplugged (the 'reconnect controller' pause). Hand-back order: quit to the
    main menu first (`lease release` does), then vpad off. ASSUMPTIONS vpad"""
    need(); base = _vp_base(); pk = pads(); warn = None
    try: n, _ = _players()
    except HwError: n = None
    if n and n >= 1 and set(_seat_ports(n)) & set(pk['virtual']):
        warn = ('%d local players and virtual pad(s) on port(s) %s: switching them off shows the reconnect-controller pause; '
                'quit to the main menu first' % (n, pk['virtual']))
    _vp_write(base, bytes(2))
    for off in (4, 55): _vp_write(base + off, bytes(51 if off == 4 else VP_SIZE - 55))      # every mailbox slot: n = 0
    del _VPAD[:]
    out = {'mask': 0, 'exclusive': 0, 'was': {'mask': pk['mask'], 'exclusive': pk['exclusive'], 'virtual': pk['virtual']}}
    if warn: out['warning'] = warn
    log('hw', 'vpad_off', {}, out); return out


def _clean_view():
    """what a clean hand-back checks: the screen / map (status), the local player count word [[0x2FAD20]+0x24] (None: no player table, e.g. before
    the first game) and the PC path's request count (s16 0x207700, read by the NEXT load: a count above 1 makes the ui map come up split)"""
    v = _snap()
    try: n, _ = _players()
    except HwError: n = None
    req = struct.unpack('<h', _peek(PLAYER_COUNT, 2))[0]
    return {'screen': v['screen'], 'map': v['map'], 'players': n, 'request_count': req}


def _is_clean(c): return c['screen'] == 'menu' and c['map'] == 'ui' and c['players'] in (None, 1) and c['request_count'] <= 1


DRAWN_MIN_PCT = 50                                # #157: GPU EST % (busy estimate / frame period, the overlay's line) at or above this = the menu is drawn (owner: black 25 %, drawn 82 %)
DRAWN_WAIT_S = 8                                  # #157: the most the drawn check waits (one view takes ~2.4 s; a relaunch brings the title up in a few s)
DRAWN_READS, DRAWN_GAP_S = 6, 0.4                 # #157: busy-estimate reads per view (their mean is judged: one frame is noisy), console s between them


def _drawn_view():
    """#157: the overlay's GPU EST over ~2 s from two console globals, peeks only, no console code: gov_gpu_busy_last (gov.c: GPU busy us of the last
    sampled frame, set by gov_gpu_busy every presented frame, also on the ui map: 49_gpu_markers.asm gpu_frame) read DRAWN_READS times, and gov_gi_seq
    (gov.c: +1 per gov_gpu_busy = per presented frame) before / after: frames, period_us = elapsed / frames, est_pct = mean busy / period. A hung console
    shows no frames; a black menu presents frames but its busy estimate is a fraction of the period. None when the build has no such symbol (cannot
    be told). gph_avg is NOT usable: the phase window is only filled in a level (HW 157-h1 / d2: 0 on a real menu)."""
    try: ab, aq = _resolve('gov_gpu_busy_last')[0], _resolve('gov_gi_seq')[0]
    except HwError as e:
        if 'not in builds' in str(e) or 'no pong build tag' in str(e): return None
        raise
    t0 = time.time(); q0 = _u32(aq); busy = []
    for i in range(DRAWN_READS):
        busy.append(_u32(ab))
        if i < DRAWN_READS - 1: nap(DRAWN_GAP_S)
    q1 = _u32(aq); dt = max(time.time() - t0, 1e-3) / TS
    fr = (q1 - q0) & 0xFFFFFFFF
    if fr > 1 << 31: fr = 0                                   # the counter went back (a relaunch inside the view)
    mean = sum(busy) / len(busy); per = dt * 1e6 / fr if fr else None
    return {'frames': fr, 'busy_us': round(mean), 'period_us': round(per) if per else None, 'est_pct': round(100.0 * mean / per, 1) if per else 0.0, 'busy_reads': busy}


def _is_drawn(d): return d['frames'] > 0 and d['est_pct'] >= DRAWN_MIN_PCT


def _wait_drawn(secs=DRAWN_WAIT_S):
    """#157: view until one passes (the mean of 6 busy reads over ~2 s: a stale first read cannot carry it) or the window ends. {'drawn': True / False,
    frames, busy_us, period_us, est_pct, 'reads': views}; {'drawn': None, 'note'} on a build that cannot tell (the check does not fail it). Ends at the job deadline (_end)."""
    w = _Win(_end(secs)); n = 0
    while True:
        d = _drawn_view(); n += 1
        if d is None: return {'drawn': None, 'note': 'this build has no gov_gpu_busy_last / gov_gi_seq: the drawn check cannot run'}
        if _is_drawn(d) or not w.open(): return dict(d, drawn=_is_drawn(d), reads=n)


DEPLOY_READY_S = 20          # #531: the most the post-deploy readiness wait takes (console s): it replaces the `sleep 12` / `sleep 15` a job plan put after ensure_build


READY_VIEW_S = 2.4           # #531: real s one drawn view takes (6 reads 0.4 s apart + the peeks): the readiness wait ends after the view that was running when its window closed


def deploy_ready_s():
    """#531: the most real s the post-deploy readiness wait of ensure_build takes: its window plus the view that ends it (the step deadline and the fit price count it)"""
    return DEPLOY_READY_S * TS + READY_VIEW_S


def _pong_names(tag):
    """#531: True when the console's last pong is fresh and names build `tag` (or the sidecar tag the image reports, #328): the NEW image is up and answering. Local read of status.json, sends nothing."""
    st = status(); p = st.get('pong') or {}; age = st.get('pong_age_s')
    return bool(p.get('build')) and p['build'] in (tag, _sidecar_tag(tag)) and age is not None and age < 6


def _promote_pending(tag):
    """#597: the agent's own status says the #584 deferred promote of build `tag` is pending or running (status.promote.pending.tag, or busy cmd deferred_promote): the agent is busy with its own upload, which is not a sign the console is down"""
    try: st = status()
    except HwError: return False
    pend = (st.get('promote') or {}).get('pending') or {}
    return bool((isinstance(pend, dict) and pend.get('tag') and pend['tag'] in (tag, _sidecar_tag(tag))) or 'deferred_promote' in str((st.get('busy') or {}).get('cmd') or ''))


def _wait_deploy_ready(out, tag):
    """#531 (#487 S6): after a deploy the console is rebooting onto the new build. First wait (passive, inside the window) for a fresh pong that names the NEW build tag: until then the
    symbols cannot be resolved (no tag) or would be the old build's (a stale tag). Then the cheap readiness signal that already exists (peeks only, no screenshot): the game thread answers
    (_settle, first telemetry command), gov_gi_seq ticks per presented frame and the mean GPU busy estimate is a drawn picture (_wait_drawn, #157). Returns as soon as one view passes, so a
    console that is up in 5 s costs about one view (~2.4 s), not a fixed sleep. Never fails the deploy: out['ready'] holds the view (drawn True / False / None = cannot tell) and the seconds
    waited; stderr gets a WARN unless drawn. A console that never answers is NotSent from _settle, which (one wait per marker) already removed its marker: only the note is kept."""
    if DRY is not None: return
    t0 = time.time(); end = _end(DEPLOY_READY_S); win = _Win(end); settled = False
    cut = bool(DEADLINE) and t0 + DEPLOY_READY_S * TS > DEADLINE         # #568: the call's deadline shortens the window: a reading inside it proves nothing about a settled console
    try:
        while not _pong_names(tag):
            if not win.open(): raise HwError('no fresh pong naming build %s in %.0f s: the new image is not up (or has no telemetry)' % (tag, DEPLOY_READY_S))
            nap(1.0)
        promo = False
        while _promote_pending(tag):                                     # #597 F5: the agent's own dev.xbe upload (#584) answers every peek `busy`: wait for it inside this window (no price change), then look at the picture
            promo = True
            if not win.open(): break
            nap(1.0)
        if promo and _promote_pending(tag): w = {'drawn': None, 'note': 'the agent was still running the deferred promote of %s when the %d s window ended: the fresh pong names the build, so it is alive, but its picture was not looked at (#597)' % (tag, DEPLOY_READY_S), 'promote': True}
        else:
            w = _wait_drawn(max(0.0, (end - time.time()) / TS))
        settled = not cut and w.get('drawn') is False                   # #568: a fresh pong named the build and the whole window ran, undrawn: it settled (a retry would see the same); drawn None / deadline cut / no pong: not settled
    except NotSent as e:
        w = {'drawn': None, 'note': 'no live reply: %s' % str(e)[:160]}
        if 'deferred_promote' in str(e) and _pong_names(tag): w = {'drawn': None, 'note': 'the agent is running the deferred promote of %s (#597)' % tag, 'promote': True}   # (the #584 promote uploads dev.xbe for ~40 s: its own work, not a console that is not up)
    except HwError as e: w = {'drawn': None, 'note': 'readiness wait failed: %s' % str(e)[:160]}
    out['ready'] = dict(w, waited_s=round(time.time() - t0, 1), settled=settled)
    if w.get('drawn') is not True and not w.get('promote'): print('hw.py: WARN deploy of %s: console not seen drawn and ticking (drawn=%s%s); the next command may find it still booting' % (tag, w.get('drawn'), ', ' + str(w['note']) if w.get('note') else ''), file=sys.stderr)


DRAWN_RECHECK_NAP_S = 3.0       # #253: the console s the drawn re-read waits after a low reading (the attract video / a fade is a transition, not a black menu)
DRAWN_RECHECK_S = 20.0          # #253: console s one re-read may take: the nap, one view (~2.4 s) and one screenshot + fetch (~12 s) with slack; release_room counts it per reboot
PICTURE_LIT_LEVEL, PICTURE_MIN_LIT = 12, 0.02   # #253: a screenshot pixel is lit at max(r, g, b) >= 12; a picture is >= 2 % lit pixels (a black screen is 0 everywhere)


def picture_fraction(path):
    """#253: the share of lit pixels (max channel >= PICTURE_LIT_LEVEL) in the screenshot at `path` (PNG or BMP, ~4000 samples). ValueError / OSError: unreadable."""
    import pngio
    w, h, rgb = pngio.read_rgb(path)
    step = max(1, (w * h) // 4000); n = k = 0
    for p in range(0, w * h, step):
        o = p * 3; n += 1; k += max(rgb[o], rgb[o + 1], rgb[o + 2]) >= PICTURE_LIT_LEVEL
    return k / float(n or 1)


def screen_picture_view():
    """#253: is anything on the screen? A screenshot (about 12 s) and picture_fraction. {'picture': True / False, 'lit': share, 'shot': local png}; 'picture': None and
    a note when no readable picture came back (cannot tell). The GPU-busy estimate alone cannot tell a black menu from the attract video or a fade."""
    try:
        r = screenshot(False)
        loc = (get(r['file'], overwrite=True) or {}).get('local') if r.get('file') else None
    except HwError as e: return {'picture': None, 'note': 'screenshot failed: %s' % str(e)[:120]}
    if not loc: return {'picture': None, 'note': 'no screenshot came back'}
    try: f = picture_fraction(loc)
    except (OSError, ValueError, IndexError, ImportError) as e: return {'picture': None, 'shot': loc, 'note': 'unreadable screenshot: %s' % str(e)[:100]}
    return {'picture': f >= PICTURE_MIN_LIT, 'lit': round(f, 3), 'shot': loc}


def _recheck_drawn(d):
    """#253 (the owner 12-01: the menu was fine, the 11.5 % reading was the attract video): a low GPU estimate is not "black" by itself. After DRAWN_RECHECK_NAP_S
    read it once more, then take a screenshot: lit pixels = drawn (the reading was a transition). Only a black screenshot keeps drawn False (the caller may
    relaunch); no readable screenshot = drawn None (cannot tell: no relaunch, no CLEAN_FAILED on that reading alone). The first reading stays in 'first_est_pct'."""
    nap(DRAWN_RECHECK_NAP_S); d2 = _drawn_view()
    if d2 is None: return d
    out = dict(d2, reads=d.get('reads', 1) + 1, first_est_pct=d.get('est_pct'))
    if _is_drawn(d2): return dict(out, drawn=True, recheck='gpu')
    pv = screen_picture_view(); out['picture'] = pv
    if pv['picture'] is True: return dict(out, drawn=True, recheck='screenshot')
    if pv['picture'] is None: return dict(out, drawn=None, recheck='unreadable', note='GPU EST low and no readable screenshot: cannot tell, not relaunched on that reading alone')
    return dict(out, drawn=False)


WIDGET_RULE_MIN = 0.5      # #225: share of the menu footer rule row (blue line above the =BACK / =SELECT bar, y 600..625 at 1280x720, x 170..1110) that must be blue
WIDGET_RULE_X = (170, 1110)


def _footer_rule(w, h, rgb):
    sx, sy = w / 1280.0, h / 720.0
    x0, x1 = int(WIDGET_RULE_X[0] * sx), int(WIDGET_RULE_X[1] * sx); step = max(1, (x1 - x0) // 470)
    best = 0.0
    for y in range(int(600 * sy), max(int(625 * sy), int(600 * sy) + 1)):
        n = k = 0
        for x in range(x0, x1, step):
            o = (y * w + x) * 3; r, b = rgb[o], rgb[o + 2]
            n += 1; k += b > 110 and b > r + 50
        best = max(best, k / float(n or 1))
    return best


def widget_fraction(path):
    """#225: the share of the menu panel's footer rule that is blue in the screenshot at `path` (PNG or BMP, any size: the 1280x720 coordinates are
    scaled). Measured 12-01: 1.0 on the profile list and the level carousel (shot1546..1548), 0.0 on the bare menu background that load_map ui leaves
    (shot1533 / 1539 / 1543: the globals say menu, the GPU is busy, no widget), on the attract video and in a level. ValueError / OSError: unreadable."""
    import pngio
    w, h, rgb = pngio.read_rgb(path)
    return _footer_rule(w, h, rgb)


MAIN_MENU_MIN = 1.0       # #428: main_menu_fraction must pass every check (the 5 checks below)
MAIN_ITEM_ROWS = ((372, 414), (428, 468), (480, 520), (532, 574))   # y bands (1280x720) of CAMPAIGN / MULTIPLAYER / SETTINGS / GAME DEMOS, text x 490..800
MAIN_ITEM_X = (490, 800)
MAIN_LOGO_BOX = (240, 1050, 180, 300)                                # the HALO logo band


def _main_menu(w, h, rgb):
    sx, sy = w / 1280.0, h / 720.0

    def share(x0, x1, y0, y1, f):
        n = k = 0
        for y in range(int(y0 * sy), max(int(y1 * sy), int(y0 * sy) + 1), 2):
            for x in range(int(x0 * sx), max(int(x1 * sx), int(x0 * sx) + 1), 2):
                o = (y * w + x) * 3; n += 1; k += f(rgb[o], rgb[o + 1], rgb[o + 2])
        return k / float(n or 1)
    blue = lambda r, g, b: b > 100 and b > r + 60 and b > g + 30                  # the menu item blue (about 30 80 130)
    lit = lambda r, g, b: blue(r, g, b) or (r > 200 and g > 200 and b > 200)      # ... or the white highlighted item
    rows = [(share(MAIN_ITEM_X[0], MAIN_ITEM_X[1], a, b, lit), share(MAIN_ITEM_X[0], MAIN_ITEM_X[1], a, b, blue)) for a, b in MAIN_ITEM_ROWS]
    logo = share(*(MAIN_LOGO_BOX + (lambda r, g, b: b > 150 and r > 120 and g > 130,)))
    blue_ok = sum(0.08 <= bl <= 0.6 for _, bl in rows)                            # the three un-highlighted items: some blue text, not a blue sky
    checks = min(blue_ok, 3) + (1 if all(l >= 0.08 for l, _ in rows) else 0) + (1 if 0.05 <= logo <= 0.30 else 0)
    return checks / 5.0


MENU_FOCUS_MIN = 0.08      # #568: white share of the focused item's row (the other rows are blue text)


def _main_focus(w, h, rgb):
    """#568: which of the four main-menu items (0 CAMPAIGN, 1 MULTIPLAYER, 2 SETTINGS, 3 GAME DEMOS) holds the focus: the white highlighted row (the same item rows _main_menu reads).
    The one row with the most white (r, g, b > 200), at least MENU_FOCUS_MIN and twice the next; None when no row stands out (not the main menu, or cannot tell: never a guess)."""
    sx, sy = w / 1280.0, h / 720.0
    sh = []
    for a, b in MAIN_ITEM_ROWS:
        n = k = 0
        for y in range(int(a * sy), max(int(b * sy), int(a * sy) + 1), 2):
            for x in range(int(MAIN_ITEM_X[0] * sx), max(int(MAIN_ITEM_X[1] * sx), int(MAIN_ITEM_X[0] * sx) + 1), 2):
                o = (y * w + x) * 3; n += 1; k += rgb[o] > 200 and rgb[o + 1] > 200 and rgb[o + 2] > 200
        sh.append(k / float(n or 1))
    best = max(range(len(sh)), key=lambda i: sh[i]); rest = max(v for i, v in enumerate(sh) if i != best)
    return best if sh[best] >= MENU_FOCUS_MIN and sh[best] >= 2 * rest else None


def main_menu_fraction(path):
    """#428: how much of the drawn MAIN MENU is in the screenshot at `path`: 5 checks, each 0.2: three of the four centred item rows (CAMPAIGN .. GAME DEMOS,
    y 372..574, x 490..800 at 1280x720) hold menu-blue text (8 to 60 % of the row), every row is lit (blue or the white highlight, at least 8 %), and the HALO
    logo band is 5 to 30 % bright white-blue. 1.0 = drawn. The main menu has NO footer rule, so widget_fraction reads 0.0 there. Measured on 346 shots (shot1449..1806):
    the 63 shots passing are all main menus; nearest misses: a level 1658 (rows lit 6 %), the Load Level page 1801 (last row 1 %), a level with a
    green glow 1458 (no blue rows), blue sky 1699 (rows 61 / 87 %), white snow 1647 / Microsoft logo 1739 (logo or rows too bright). ValueError / OSError: unreadable."""
    import pngio
    w, h, rgb = pngio.read_rgb(path)
    return _main_menu(w, h, rgb)


def menu_widget_view():
    """#225: is the menu widget (profile list / carousel / main menu panel) drawn? A screenshot (about 12 s) and widget_fraction. {'widget': True / False,
    'rule': share, 'shot': local png}; 'widget': None and a note when no readable picture came back (cannot tell). The GPU-busy check (#157) alone
    cannot tell: a bare background and the attract video both keep the GPU busy. #428: also 'root' (the main menu, main_menu_fraction, the same picture) and
    'drawn' (a sub-page footer rule OR the main menu): the main menu has no footer rule."""
    try:
        r = screenshot(False)
        loc = (get(r['file'], overwrite=True) or {}).get('local') if r.get('file') else None        # (a shot number can repeat after a reboot: the older local copy is replaced)
    except HwError as e: return {'widget': None, 'drawn': None, 'root': None, 'note': 'screenshot failed: %s' % str(e)[:120]}
    if not loc: return {'widget': None, 'drawn': None, 'root': None, 'note': 'no screenshot came back'}
    try:
        import pngio
        w, h, rgb = pngio.read_rgb(loc); f = _footer_rule(w, h, rgb); m = _main_menu(w, h, rgb)
    except (OSError, ValueError, IndexError, ImportError) as e: return {'widget': None, 'drawn': None, 'root': None, 'shot': loc, 'note': 'unreadable screenshot: %s' % str(e)[:100]}
    wid, root = f >= WIDGET_RULE_MIN, m >= MAIN_MENU_MIN
    return {'widget': wid, 'rule': round(f, 2), 'root': root, 'main': round(m, 2), 'drawn': wid or root, 'shot': loc, 'focus': _main_focus(w, h, rgb) if root else None}   # #568: focus = the highlighted main-menu item (root only)


def _cold_reboot(out, key, why):
    """D-proc-102 (owner 12-01: "reboot the console after every test, that's easier and will always be correct"): relaunch dev.xbe (kexec to the clean
    title) and wait for a clean menu view (at most 15 s past the relaunch, bounded by the job deadline). Failure: out['RELAUNCH_FAILED']. Returns the
    last clean view."""
    out[key] = None
    try:
        out[key] = relaunch(); w = _Win(_end(15)); c = _clean_view()
        while w.open():
            c = _clean_view()
            if _is_clean(c): break
            nap(1.0)
    except HwError as e:
        out['RELAUNCH_FAILED'] = '%s: %s' % (why, str(e)[:200])
        try: c = _clean_view()
        except HwError as e2: c = {'screen': 'unknown', 'map': None, 'players': None, 'request_count': 0, 'note': 'no view: %s' % str(e2)[:100]}   # (not clean: the caller says so)
    return c


def _vpad_handback():
    """lease release (task 023, D-proc-97 / #145, D-proc-102 / #225): EVERY release cold reboots the console (`relaunch`: kexec of dev.xbe to the clean
    title: ui map, ONE local player, nothing split, virtual pads and pokes gone), whatever state the lease left: clean menu, busy pads, a level, a split
    screen. No decision, no pause-menu quit, no widget check (rounds 1-2 of #225 tried them; the owner chose the rule that is always correct).
    out['exit'] = 'cold_reboot'. Then the #157 drawn check (a black screen after the relaunch is relaunched once more), vpad off when the pads were used,
    and a peek check (map, local players, request count, pads) logged in the result: `verified`. Failure: CLEAN_FAILED (RELAUNCH_FAILED when the console
    did not come back; LEAVE_GAME_FAILED when it is not on the clean menu). Quiet and `skipped` when the console is not heard or runs a build without
    virtual pads (its watchdog clears the pads 120 s after the PC goes quiet). Every wait ends at the job deadline (_end). A second call reboots again."""
    if DRY is not None: return {'skipped': 'dry run'}
    try:
        sj = P('status.json')
        try: read_json(sj, 0.4)                               # (a rewrite shows no file for a moment on the PC mount)
        except (OSError, ValueError): return {'skipped': 'no live agent status'}
        try:
            if time.time() - os.path.getmtime(sj) > 30: return {'skipped': 'agent status.json is stale'}
        except OSError: pass
        v = _snap()
        if not v['agent_ok'] or v['screen'] == 'offline': return {'skipped': 'console not heard: its watchdog clears the virtual pads after 120 s'}
        pk = pads()
    except HwError as e: return {'skipped': str(e)[:160]}
    out = {}
    try:
        busy = bool(pk['mask'] or pk['exclusive'] or pk['virtual'] or any(o['press_n'] for o in pk['ports']))
        out['exit'] = 'cold_reboot'
        c = _clean_view()
        if c['request_count'] > 1 or (c['players'] or 0) > 1: out['split_globals'] = _reset_split()    # the same pre-reset as _unsplit_menu: the request globals back to one player BEFORE the reboot
        c = _cold_reboot(out, 'relaunch', 'the release reboot')
        if 'RELAUNCH_FAILED' in out or not _is_clean(c): out['LEAVE_GAME_FAILED'] = 'the console is not on the clean menu after the release reboot: %s' % c
        d = _wait_drawn() if _is_clean(c) else None
        if d is not None and d['drawn'] is False: d = _recheck_drawn(d)          # #253: a low GPU estimate is re-read and screenshotted before it counts as black
        if d is not None and d['drawn'] is False:
            # #157: the globals say menu but nothing is drawn (the owner's black screen). One more relaunch of dev.xbe to the title, then the check again.
            out['black_screen'] = d
            c = _cold_reboot(out, 'relaunch_drawn', 'the black-screen relaunch')
            d = _wait_drawn() if _is_clean(c) else dict(d, note='not clean after the relaunch')
            if d['drawn'] is False and _is_clean(c): d = _recheck_drawn(d)
        if d is not None: out['drawn'] = d
        if busy:
            try: out['off'] = vpad_off()                      # always, whatever happened above
            except HwError as e: out['VPAD_OFF_FAILED'] = str(e)[:160]
        c = _clean_view(); pk = pads()
        pads_off = not (pk['mask'] or pk['exclusive'] or pk['virtual'])
        out['verified'] = dict(c, pads_off=pads_off); out['clean'] = _is_clean(c) and pads_off and (d is None or d['drawn'] is not False)
        if not out['clean']: out['CLEAN_FAILED'] = ('the console is not clean after the lease: %s (want screen menu, map ui, 1 local player, request count <= 1, virtual pads off, '
                                                    'the menu drawn: GPU EST >= %d %%) drawn: %s' % (out['verified'], DRAWN_MIN_PCT, d))
    except HwError as e: out['CLEAN_FAILED'] = 'clean hand-back stopped: %s' % str(e)[:200]
    return out


def _reset_split():
    """the PC fast path's request globals back to a one-player start (count 1, join list {0, -1, -1, -1}); ASSUMPTIONS split_pc_path"""
    poke(PLAYER_COUNT, struct.pack('<h', 1).hex(), resend=True); poke(JOIN_LIST, struct.pack('<4h', 0, -1, -1, -1).hex(), allow_guarded=True)   # (the list lies inside the guarded range)
    return {'count': 1, 'join_list': [0, -1, -1, -1]}


def _set_split(players, ports):
    """request globals read once at game start (0xBC0D0): local player count and the join list; ASSUMPTIONS split_pc_path"""
    lst = list(ports) + [-1] * (4 - len(ports))
    poke(PLAYER_COUNT, struct.pack('<h', players).hex(), resend=True); poke(JOIN_LIST, struct.pack('<4h', *lst).hex(), allow_guarded=True)
    return {'count': players, 'join_list': lst}


def _in_game():
    v = _live_snap()
    if v['screen'] != 'game': raise HwError('not in game (screen %s)' % v['screen'])
    return v


def _start_toggle(want):
    """--start-pause only: START opens / closes the pause menu, pressed only after a state test says it must"""
    for i in range(3):
        v = _in_game()
        if (v['paused'] if want else v['ticks_advancing']): return {'paused': want, 'presses': i, 'via': 'start'}
        press('START', 4, 4); nap(1.0)                                            # ASSUMPTIONS start_menu
    v = _in_game()
    if (v['paused'] if want else v['ticks_advancing']): return {'paused': want, 'presses': 3, 'via': 'start'}
    raise HwError('START x3 did not %s the game' % ('pause' if want else 'resume'))


def pause(menu=None):
    """game_speed 0 (no menu over the scene), verified by the ticks stopping. menu / --start-pause: the START menu"""
    need()
    if START_PAUSE if menu is None else menu: out = _start_toggle(True)
    else:
        v = _in_game(); sp = _speed()
        if sp == 0 and (v['paused'] or _ticks_follow(True)): out = {'paused': True, 'changed': False, 'via': 'game_speed'}
        else:
            if sp != 1.0: raise HwError('game_speed is %g, not 1.0: not pausing (resume writes 1.0, so it could not restore it)' % sp)
            if not v['ticks_advancing']: raise HwError('ticks not advancing at game_speed %g (pause menu? cutscene?): not pausing' % sp)
            _set_speed(0.0, 1.0, 'paused')
            out = {'paused': True, 'changed': True, 'via': 'game_speed', 'old_speed': sp}
    log('hw', 'pause', {}, out); return out


SPEED_VERIFY_S, FLAT_S = 6.0, 0.5               # pause / resume verify window; ticks flat this long = paused


def _ticks_follow(flat, budget=None):
    """after a game_speed write: True once the pong ticks are flat for FLAT_S (presents moving) when flat, or
    advancing when not. HW (task 003): after a core_load the ticks ran on ~60 ticks (~2 s) at speed 0 while the
    game-time accumulator drained, so this watches the pongs for up to SPEED_VERIFY_S instead of one snapshot."""
    end = time.time() + (SPEED_VERIFY_S if budget is None else budget) * TS + SNAP_IO_S
    hard = end + MAILBOX_S                             # a slow mount: keep reading until MIN_PONGS pongs were seen
    if DEADLINE: end, hard = min(end, DEADLINE), min(hard, DEADLINE)
    seen = []                                          # (time first seen, presents, ticks), one per new pong
    while True:
        p = status().get('pong') or {}; k = (p.get('presents'), p.get('ticks'))
        if not seen or k != seen[-1][1:]: seen.append((time.time(),) + k)
        if len(seen) >= 2:
            if flat:
                same = [e for e in seen if e[2] == seen[-1][2]]
                if same[0][1] != seen[-1][1] and seen[-1][0] - same[0][0] >= FLAT_S * TS: return True
            elif seen[-1][1] != seen[-2][1] and (seen[-1][2] or 0) > (seen[-2][2] or 0): return True
        if time.time() >= hard or (time.time() >= end and len(seen) >= MIN_PONGS): return False
        nap(0.1)


def _set_speed(new, old, expect):
    """write game_speed, verify by the ticks (flat for FLAT_S / advancing, within SPEED_VERIFY_S); on a failed verify
    write the old value back"""
    a = _speed_addr(); undo = lambda: poke(a, struct.pack('<f', old).hex())
    _room(4 * cmd_s() + SPEED_VERIFY_S * TS + SNAP_IO_S + MAILBOX_S, 'game_speed %g' % new)   # write, verify, write-back
    try:
        poke(a, struct.pack('<f', new).hex())                                     # ASSUMPTIONS game_speed
        ok = _ticks_follow(expect == 'paused')
    except BaseException as e: _after_write(e, 'game_speed %g' % new, undo)
    if not ok:
        undo()
        raise HwError('game_speed %g written but the ticks did not follow in %g s (%s false): %g written back' % (new, SPEED_VERIFY_S, expect, old))


def resume(menu=None):
    """game_speed back to 1.0, verified by the ticks. Ticks flat at speed 1 = a pause menu: --start-pause only"""
    need()
    if START_PAUSE if menu is None else menu: out = _start_toggle(False)
    else:
        v = _in_game(); sp = _speed()
        if sp != 0:
            if not v['ticks_advancing']: raise HwError('ticks flat at game_speed %g: a pause menu? (resume --start-pause)' % sp)
            out = {'paused': False, 'changed': False, 'via': 'game_speed'}
        else:
            _set_speed(1.0, 0.0, 'ticks_advancing')
            out = {'paused': False, 'changed': True, 'via': 'game_speed'}
    log('hw', 'resume', {}, out); return out


def _difficulty():
    gg = _u32(GAME_GLOBALS)
    return struct.unpack('<H', _peek(gg + 0xE, 2))[0] if gg else None       # ASSUMPTIONS difficulty


def _wait_map(want, end):
    w = _Win(end)
    while w.open():
        keep(); st = status(); v = _view(st, st, True)                            # #328: one status() read per poll
        if v['console_heard'] and v['map'] == want: return True
        nap(1.0)
    return False


def wait_map(timeout=60.0):
    """#328: wait (bounded, `timeout` console s, never past the call's deadline) until the console's pong names a map other than the ui menu and it is heard,
    e.g. after a redeploy: scene-load + sleep 3 still showed the profile menu (job 330-a). Passive: reads status.json, sends nothing. HwError on timeout."""
    if not isinstance(timeout, (int, float)) or isinstance(timeout, bool) or not 0 < timeout <= 600: raise NotSent('not sent: wait-map timeout %r is not in (0, 600] s' % (timeout,))
    need(); t0 = time.time(); w = _Win(_end(timeout)); v = None
    while w.open():
        keep(); st = status(); v = _view(st, st, True)                            # #328: one status() read per poll
        if v['console_heard'] and v['screen'] == 'game': out = {'map': v['map'], 'waited_s': round(time.time() - t0, 1), 'build': v['build']}; log('hw', 'wait_map', {'timeout': timeout}, out); return out
        nap(1.0)
    raise HwError('wait-map: after %.0f s the console still reports %s (screen %s), not a map' % (time.time() - t0, (v or {}).get('map') or 'no map', (v or {}).get('screen')))


LINK_WAIT_S = 45                                   # #480: console s to_game waits for the telemetry link (a pong that names a map) before it sends, and once more after a load_map the agent refused for lack of one


def _wait_link(end, max_s=LINK_WAIT_S):
    """#480: wait (passive, bounded by `max_s` console s and `end`) until the console is heard AND its pong names a map. Right after a fresh deploy the console is up before the telemetry
    link is: a load_map then fails in the agent with 'last pong map None' (job 409-r2c, after ensure_build + sleep 20). True when the link is up."""
    w = _Win(min(end, _end(max_s)))
    while True:
        keep(); st = status(); v = _view(st, st, True)
        if v['console_heard'] and v['map']: return True
        if not w.open(): return False
        nap(1.0)


def _wait_ticking(end):
    w = _Win(end)
    while w.open():
        keep(); v = _snap()
        if v['ticks_advancing'] or v['paused']: return v
    return None


def to_game(m, difficulty='easy', fresh=False, timeout=None, players=1, ports='', via='auto', allow_unverified=False, load_after=None):
    """from any state (title, menu, another map, paused) into map m at difficulty, unpaused, ticks advancing, `players`
    local players (default 1). players > 1 (task 023, via=pc: the PC fast path): the player count and join list globals are
    written before the load (ports= the seat ports, default 0..N-1; ASSUMPTIONS split_pc_path, unverified: HW checklist
    item 5; refused unless allow_unverified=true while it is unverified); the seats without a real pad need `vpad ports=...` first.
    via (task 164: default auto everywhere, the library too): auto = highlight (#579, below) from the ui map / title for a
    one-player campaign level, a PC load_map inside a level (no attract timer there) or for anything the menus cannot reach
    (noted: from the ui map that load may be bounced by the attract timer); menu = always the menus (leaves a level first);
    pc = always a PC load_map (explicit opt-in; from the ui map the attract timer stays armed: task 044 / BUG-046 suspicion).
    highlight (#579, owner D-proc-135: a load through the main menu disarms the menu attract timer, a load_map sent from the ui map leaves it armed):
    START, A, A, A, A (Campaign, profile, whatever level and difficulty are highlighted: no carousel or difficulty walk, no menu picture unless a
    step fails), wait until the console has left the ui map (load_after: `drawn` = the first level is drawn and ticking, the default, HIGHLIGHT_LOAD_AFTER;
    `early` = as soon as it names a map, a hook until hardware proves it), then the PC load_map of map / difficulty, verified as via=pc is; nothing
    is sent when the highlighted level is already the wanted map and difficulty. A failed step falls back to the full via=menu walk.
    fresh: reload even when already there. Bounded: 3 attempts, timeout (s; default 150, 300 via the menus) and the call
    budget; in job mode (JOB) the step carries its own deadline (_step_deadline).
    START is pressed at most once: when a load_map was not taken while the console sat on the ui map (the title:
    ASSUMPTIONS title_load), or for a pause menu with --start-pause."""
    need(); t0 = tl0 = time.time()
    if via not in ('pc', 'menu', 'auto', 'highlight'): raise HwError('via=%s: pc (PC load_map), menu (the real menus, task 044), highlight (5 presses, then a PC load_map, #579) or auto (highlight from the ui map, pc inside a level)' % via)
    if load_after in (None, 'default'): load_after = HIGHLIGHT_LOAD_AFTER
    if load_after not in LOAD_POLICIES: raise HwError('load_after=%s: %s' % (load_after, ' or '.join(LOAD_POLICIES)))
    try: players = int(players)
    except ValueError: raise HwError('players 1..4')
    if not 1 <= players <= 4: raise HwError('players 1..4')
    seats = [_port(x) for x in re.split(r'[,\s]+', str(ports).strip()) if x != ''] if str(ports).strip() else list(range(players))
    if len(seats) != players or len(set(seats)) != players: raise HwError('ports=%s: %d distinct ports 0..3 for players=%d' % (ports, players, players))
    if players > 1 and not allow_unverified and ASSUMPTIONS['split_pc_path']['status'] != 'verified':
        raise HwError('players=%d: ASSUMPTIONS split_pc_path is unverified (HW checklist item 5); pass allow_unverified=true to write the globals anyway' % players)
    want = short(m); dv = DIFFS.index(str(difficulty).lower()) if str(difficulty).lower() in DIFFS else int(difficulty)
    if not 0 <= dv <= 3: raise HwError('difficulty %s' % difficulty)
    notes = []; sent = []; started = []           # sent: a load was requested by this call; started: START pressed
    def done(loaded, attempt):
        out = dict(map=want, difficulty=DIFFS[dv], loaded=loaded or bool(sent), attempts=attempt, seconds=round(time.time() - t0, 1), via=via, notes=notes)
        if players != 1: out.update(players=players, ports=seats)
        if via in ('pc', 'highlight'): _menu_last_set(want)                                             # the carousel opens on the last level played, any load (HW 11-11)
        if loaded or sent: _load_wall_note('to_game', want, 'menu' if via == 'highlight' and any(n.startswith('highlight failed') for n in notes) else via, out['seconds'])   # #480: the price of the next fit check; #597: every finished load (a fallback to the full walk is a `menu` row)
        log('hw', 'to_game', {'map': m, 'difficulty': difficulty, 'players': players, 'via': via}, out); return out
    if not _wait_link(_end(LINK_WAIT_S)): raise HwError('to_game %s: no telemetry link (a pong with a map) after %d s: not sent (a fresh deploy may still be booting; wait or health first)' % (m, LINK_WAIT_S))
    if via == 'auto':
        scr = _snap()['screen']
        if players == 1 and want in LEVELS and scr == 'menu': via = 'highlight'           # the menus only from the ui map / title (#579: 5 presses, then the PC load)
        else:
            via = 'pc'
            if scr == 'menu': notes.append('auto: %s is not reachable through the one-player campaign menus: PC load_map from the ui map '
                                           '(the attract timer may bounce it back to the menu)' % (want if players == 1 else '%d players' % players))
    if timeout is None: timeout = default_timeout_s(via)                                                      # #597: highlight is bound by its own plan
    dn = _step_deadline(to_game_step_s(timeout, via) - (time.time() - tl0), 'to_game')                       # (the whole to_game is bounded by timeout; via menu + the relaunches menu_room counts, #225 B3)
    if dn: notes.append(dn)
    end = _end(timeout)
    if via == 'highlight':
        if players != 1: raise HwError('via=highlight: one local player only (players=%d: use via=pc)' % players)
        with _Sent('to_game %s via highlight' % m, lambda: bool(sent) or any(n.startswith('left the level') for n in notes)): return _to_game_highlight(m, want, dv, difficulty, fresh, end, notes, sent, done, load_after)
    if via == 'menu':
        if players != 1: raise HwError('via=menu: one local player only (players=%d: use via=pc)' % players)
        with _Sent('to_game %s via menu' % m, lambda: bool(sent) or any(n.startswith('left the level') for n in notes)): return _to_game_menu(m, want, dv, difficulty, fresh, end, notes, sent, done)
    with _Sent('to_game %s' % m, lambda: bool(sent) or bool(started) or any('resumed' in n for n in notes)): return _to_game_loop(m, want, dv, difficulty, fresh, end, notes, sent, started, done, players, seats)


LEVELS = ['a10', 'a30', 'a50', 'b30', 'b40', 'c10', 'c20', 'c40', 'd20', 'd40']   # the campaign carousel, left to right (does not wrap: owner 11-30, #156)
MENU_DIFF_START = 1          # the difficulty list opens on the profile's saved difficulty (normal = 1); the list wraps
MENU_NAP = dict(START=2.0, A=2.5, B=1.5, LEFT=1.0, RIGHT=1.0, UP=0.5, DOWN=0.5)
HIGHLIGHT_PRESSES = ('START', 'A', 'A', 'A', 'A')   # #579: title -> main menu, Campaign, the first profile, the highlighted level, the highlighted difficulty
LOAD_EARLY = 'early'     # policy (a): send the PC load_map as soon as the console names a map (the first level is still loading). UNPROVEN on hardware: a measure job passes load_after=early
LOAD_DRAWN = 'drawn'     # policy (b): send it once the first level is up and its ticks advance
LOAD_POLICIES = (LOAD_DRAWN, LOAD_EARLY)
HIGHLIGHT_LOAD_AFTER = LOAD_DRAWN   # the earliest safe point: (b) until hardware proves (a); change this one name to flip the default
HIGHLIGHT_PC_S = 45.0    # console s the PC load_map and its verification take after the first level is up


def highlight_plan():
    """pure (#579): the 5 presses [(button, nap_s)] of via=highlight: no carousel walk, no difficulty walk"""
    return [(b, MENU_NAP[b]) for b in HIGHLIGHT_PRESSES]


def highlight_ready(policy, v):
    """pure (#579): is the earliest safe point of `policy` reached in the view `v`? early: the console has left the ui map (it names a game map); drawn: and the level ticks"""
    if v['screen'] != 'game': return False
    return True if policy == LOAD_EARLY else bool(v['ticks_advancing'])


def menu_plan(want, dv, start_diff=MENU_DIFF_START, last=None):
    """pure: the button sequence [(button, nap_s)] from the title / attract video / main menu to map `want` at difficulty dv
    (task 044 recipe, HW 2026-11-08; #156, owner 11-30): START (title / attract -> main menu; harmless on the main menu), A = Campaign,
    A = the first profile, the level carousel does NOT wrap and opens on a level we cannot know: LEFT len(LEVELS) times (stops at the
    first level, whatever it opened on), then RIGHT LEVELS.index(want) times, A, the difficulty list opens on the profile difficulty
    (UP / DOWN, wraps), A.
    #531 (#487 S6): `last` = the level the carousel is known to open on (_menu_last, only when the record is trusted): walk the difference only, RIGHT / LEFT
    (index(want) - index(last)) times, nothing when it is the same level. last=None (unknown, or not in LEVELS): the full walk."""
    if want not in LEVELS: raise HwError('via=menu: %s is not a campaign level (%s)' % (want, ' '.join(LEVELS)))
    seq = [('START', None), ('A', None), ('A', None)]
    if last in LEVELS:
        d = LEVELS.index(want) - LEVELS.index(last)
        seq += [('RIGHT' if d > 0 else 'LEFT', None)] * abs(d)
    else: seq += [('LEFT', None)] * len(LEVELS) + [('RIGHT', None)] * LEVELS.index(want)
    seq.append(('A', None))
    k = (dv - start_diff) % 4
    seq += [('DOWN', None)] * k if k <= 2 else [('UP', None)]
    seq.append(('A', None))
    return [(b, MENU_NAP[b]) for b, _ in seq]


MENU_PRESS_K = 0.7           # one virtual press costs ~0.7 x MAILBOX_S real s (3.5 s in production; OPERATIONS task 044: ~3 s)
MENU_LOAD_S = 75.0           # #225: the wait for the level after the last press (_wait_game(_end(75))); it was 30 here, so 216-h10 (--budget 200) passed the up-front check and ran dry after START was sent
MENU_GATE_S = 47.0          # #225 / #253: the widget gate after START: up to three looks (screenshot + fetch ~12 s each on HW, 14 with slack), the retry nap and the second START's nap
TO_MENU_S = 30.0            # console s of to_menu after its presses (~10 s on HW) + slack


RELEASE_REBOOTS = 2          # #225 (D-proc-102 + #157): one release = the cold reboot + at most ONE black-screen relaunch (_vpad_handback)
MENU_RELAUNCHES = 1 + RELEASE_REBOOTS   # the real worst case of a menu pass: _unsplit_menu's relaunch (a split menu) + the release's two


def relaunch_s():
    """real s one relaunch may take: its command + its wait bound (what relaunch() itself refuses up front with _room): 125 s at TS 1, MAILBOX_S 5"""
    return cmd_s(30) + RELAUNCH_S * TS


def release_room():
    """#225: real s the worst case of one `_vpad_handback` (the lease release, also the bridge's `release_job`) may take: its peeks / pokes before the reboot
    (snap, pads, clean view, the split reset), RELEASE_REBOOTS x (relaunch + the 15 s clean-view wait + the drawn check and its views), the tail (vpad off,
    clean view, pads). The bridge's CLEAN_S minus its 10 s soft margin must cover it, or the second relaunch is refused (B2, round 3 of #225)."""
    pk = cmd_s(2)                                                       # one peek / poke
    return 5 * pk + RELEASE_REBOOTS * (relaunch_s() + 15 * TS + (DRAWN_WAIT_S + 3) * TS + DRAWN_RECHECK_S * TS + 2 * pk) + 6 * pk


def to_game_step_s(timeout, via):
    """real s of the job-mode step deadline of to_game: the call's own bound (timeout console s + 20 mailbox round trips); via menu also the MENU_RELAUNCHES
    relaunches menu_room counts (#225 B3), + the wait for the telemetry link (#480: LINK_WAIT_S, which to_game spends before its step deadline starts, so the deadline is this minus the wait already spent), else the step's own _room refuses the step it just sized (c40 at TS 1: 594 s needed, 400 without the allowance, 775 with).
    #597: via highlight is its own plan (highlight_room: 5 presses + MENU_LOAD_S + the PC load, one relaunch for a split menu), not the full menu walk with its three relaunches"""
    base = timeout * TS + 20 * MAILBOX_S + LINK_WAIT_S * TS
    if via == 'highlight': return max(base + relaunch_s(), highlight_room() + LINK_WAIT_S * TS)
    return base + (MENU_RELAUNCHES * relaunch_s() + menu_gate_allow() if via == 'menu' else 0)


def default_timeout_s(via):
    """#597: the console-s bound of one to_game when the caller gives none: the real menu walk 300, a highlight its own plan (highlight_timeout_s), else 150"""
    return 300 if via == 'menu' else highlight_timeout_s() if via == 'highlight' else 150


LOAD_LAST_N, LOAD_MIN_N, LOAD_PCT, LOAD_FLOOR_S = 30, 3, 0.9, 60.0              # #480: the last 30 finished loads of the map (via the menus), at least 3, nearest-rank p90, never priced below 60 s


def load_wall_s(kind, m, worst):
    """#480 / #597: (s, why) one `to_game` / `scene` (scene-load = scene-prepare) of map `m` is priced at: the p90 of the last LOAD_LAST_N finished loads via the menus (via `menu` or `highlight`) of that map
    (agent/load_wall.tsv in AG, written by to_game / scene_prepare: iso, kind, map, via, wall s; unreadable bytes replaced, nan / inf / non-positive rows skipped), floored at LOAD_FLOOR_S and never above `worst`
    (the step deadline); fewer than LOAD_MIN_N samples, no map or no file: `worst`. The step deadline stays the run-time cap (_step_deadline), so a slower load is stopped by it, never by the estimate"""
    rows = []
    try:
        with open(os.path.join(AG, 'load_wall.tsv'), errors='replace') as f:                 # (the writer's own path: _load_wall_note)
            for ln in f:
                p = ln.rstrip('\n').split('\t')
                if len(p) >= 5 and p[1] == kind and p[2] == m and p[3] in ('menu', 'highlight'):
                    try: v = float(p[4])
                    except ValueError: continue
                    if math.isfinite(v) and v > 0: rows.append(v)
    except (OSError, TypeError): pass
    rows = rows[-LOAD_LAST_N:]
    if not m or len(rows) < LOAD_MIN_N: return worst, 'worst case %.0f s (%d %s loads of %s on record, %d needed)' % (worst, len(rows), kind, m or '?', LOAD_MIN_N)
    w = sorted(rows); p = w[min(len(w) - 1, int(math.ceil(LOAD_PCT * len(w))) - 1)]
    return min(worst, max(LOAD_FLOOR_S, p)), 'p90 %.0f s of the last %d %s loads of %s (median %.0f s, max %.0f s), floor %.0f s, worst case %.0f s' % (p, len(w), kind, m, w[len(w) // 2], w[-1], LOAD_FLOOR_S, worst)


def to_game_price_s(m, via):
    """#597: (s, why) THE price of one to_game of map `m` (None: unknown) via menu / highlight / pc: the fit check (img319_job.load_price) and the run-time up-front check (_room in
    _to_game_highlight / _to_game_menu) both call this, so a job the fit passes is never refused at run time by its own price. menu / highlight: the measured p90 of the map's loads
    (load_wall_s), the step deadline of the default timeout when there is no data; pc: that step deadline (no PC-load rows are priced)"""
    worst = highlight_room() if via == 'highlight' else to_game_step_s(100 if via == 'menu' else 150, via)       # (menu: the 100 console s the fit has always priced a walk at, #417; highlight: its own room, which is below its step deadline by the link wait the call already spent)
    if via in ('menu', 'highlight'): return load_wall_s('to_game', short(m) if m else None, worst)
    return worst, 'step deadline %.0f s (via %s)' % (worst, via)


def menu_gate_allow():
    """#253: what the widget gate's second START and third look add to a menu pass (menu_room counts them; the step deadline must cover them at any scale)"""
    return MENU_PRESS_K * MAILBOX_S + (MENU_GATE_S - 14.0) * TS


def menu_room(plan, leave=False):
    """real s to_game via=menu needs from its first press to the level load starting: every press + its nap, then 30 s
    (leave: + to_menu's START / UP / A and its wait). _room refuses the sequence up front when it does not fit (task 164:
    trap163 ran out of budget half-way through the presses and the outcome was unknown). The pass can end with up to MENU_RELAUNCHES = 3 relaunches
    (each relaunch_s(): its command + RELAUNCH_S): _unsplit_menu's, then the release's cold reboot and its #157 black-screen retry (D-proc-102). All
    three are counted so a budget that cannot also pay for the worst case is refused before the first press."""
    k = len(plan) + 1 + (3 if leave else 0)                               # (+ 1: the gate's second START, #253)
    return k * MENU_PRESS_K * MAILBOX_S + 4 * MAILBOX_S + MENU_RELAUNCHES * relaunch_s() + (sum(t for _, t in plan) + MENU_LOAD_S + MENU_GATE_S + (TO_MENU_S + MENU_NAP['START'] + MENU_NAP['UP'] + MENU_NAP['A'] if leave else 0)) * TS


def highlight_timeout_s():
    """#597: console s of the highlight's own plan: the 5 presses' naps, the widget gate, the wait for the level (MENU_LOAD_S) and the PC load with its checks (the bound of to_game's `timeout` for via=highlight)"""
    return sum(t for _, t in highlight_plan()) + MENU_GATE_S + MENU_LOAD_S + HIGHLIGHT_PC_S


def highlight_room():
    """real s via=highlight needs from its first press to the verified load (#579, #597): the 5 presses, the mailbox round trips, ONE relaunch (_unsplit_menu), the plan's console time
    (highlight_timeout_s) and the PC load_map command. Not the full menu walk's three relaunches: a failed highlight falls back to _to_game_menu, which checks its own room"""
    return (len(highlight_plan()) + 1) * MENU_PRESS_K * MAILBOX_S + 4 * MAILBOX_S + relaunch_s() + highlight_timeout_s() * TS + cmd_s(25)


def _menu_rec():
    try: return read_json(P('hw_menu_last.json'), 0.5)
    except (OSError, ValueError): return {}


_KEEP_DIFF = object()
def _menu_last_set(m, dv=_KEEP_DIFF):
    """remember where the menu lists will open. The level carousel opens on the last level PLAYED, any load (a PC load_map
    too); the difficulty list opens on the last difficulty CHOSEN IN THE MENUS: a PC load_map does not change it (HW log
    11-11..11-17, task 164: every fix-up at heroic / easy was followed by a list opening on normal). So dv is only given
    with the difficulty a menu start actually produced; any other call keeps the recorded one."""
    if DRY is not None: return                             # (a dry run writes nothing)
    rec = _menu_rec()
    try:
        with open(P('hw_menu_last.json'), 'w') as f:
            json.dump({'last': m, 'diff': rec.get('diff') if dv is _KEEP_DIFF else dv, 'ts': time.time()}, f)
    except OSError: pass


def _menu_last_forget():
    """#531: the carousel start is unknown again (the console rebooted): drop the recorded level, keep the difficulty the menus chose"""
    rec = _menu_rec()
    if rec.get('last') is None: return
    try:
        with open(P('hw_menu_last.json'), 'w') as f: json.dump({'last': None, 'diff': rec.get('diff'), 'ts': time.time()}, f)
    except OSError: pass


def to_menu(timeout=40):
    """in a level -> the main menu: START (pause menu), UP (wraps from RESUME to SAVE AND QUIT), A (no confirm). Not in a level: no-op."""
    need(); end = _end(timeout); v = _snap()
    if v['screen'] != 'game': return dict(screen=v['screen'], left=False)
    if v['paused']:
        try: resume()                                    # a speed pause; an open pause menu does not resume (ticks stay flat): handled below
        except HwError: pass
        v = _snap()
    _vpad()
    for k in range(3):                                   # START until the pause menu is up (the game ticks stop); START is ignored in intros
        if v['paused']: break
        press('START', 6, 6); nap(MENU_NAP['START']); v = _snap()
    for b in ('UP', 'A'): press(b, 6, 6); nap(MENU_NAP[b])
    w = _Win(end)
    while w.open():
        v = _snap()
        if v['screen'] == 'menu': nap(1.5); out = dict(screen='menu', left=True); log('hw', 'to_menu', {}, out); return out
        nap(1.0)
    shot = None
    try: shot = screenshot(True).get('fetched', {}).get('local')
    except HwError: pass
    raise HwError('to_menu: still %s after START / UP / A (screenshot %s)' % (v['screen'], shot))


# #425: menu_ready / menu_path. Presses into the attract demo or an undrawn menu waste console time (413-e, 413-h), so a menu check first brings the menu up and PROVES it.
# The proof is the footer-rule screenshot reading (menu_widget_view, #225, checked on hardware: the one reading that told a drawn menu from the bare background and the
# attract video). No widget / menu global tells the drawn menu from the bare background: g_ui_inject_status stays 1 once the injection ran (412 logs: 1 in every state),
# and the widget slot table at WIDGET_SLOTS (widget_render_all's DAT_002e4000 list) is only reported in the result, never judged (no hardware reading of it yet).
MENU_READY_PRESSES = ('START', 'START', 'B')    # tried in order, one look after each, until the widget is drawn
WIDGET_SLOTS = 0x2E4000
MENU_LOOK_S = 22.0                              # one look = screenshot + get: p95 of the console log gaps (median 14 s)
MENU_ROOT_B = 4                                # a menu found drawn may be a sub-page (the footer rule shows there too): B x4 reaches the main menu from MOD OPTIONS page N (profile list <- edit profile <- MOD OPTIONS <- page), then one look
_PRESS_S = lambda b: MAILBOX_S * MENU_PRESS_K + MENU_NAP[b]
MENU_READY_S = TO_MENU_S + (1 + len(MENU_READY_PRESSES)) * MENU_LOOK_S + sum(_PRESS_S(b) for b in MENU_READY_PRESSES) + MENU_ROOT_B * _PRESS_S('B') + MENU_LOOK_S + 2 * MAILBOX_S   # the fit check (#428: the worst path, to_menu + three START / B tries, PLUS the root guard that now runs on every route)
# NAME -> stages; a stage = (presses, label); the widget is looked at once after each stage. Root = the main menu. Read from the 411 / 412 job logs (412-a, 412-c):
# DOWN DOWN A = profile list, A = Edit Profile, DOWN x4 A = MOD OPTIONS (root page), DOWN x (N-1) A = page N (1 RESOLUTION, 2 AA, 3 FPS, 4 ADVANCED, ui_opts.c mod_pages).
_PATH_PROFILE = [(('DOWN', 'DOWN', 'A'), 'profile list'), (('A',), 'edit profile')]
_PATH_MOD = _PATH_PROFILE + [(('DOWN', 'DOWN', 'DOWN', 'DOWN', 'A'), 'MOD OPTIONS')]
MENU_PATHS = {'profile': _PATH_PROFILE, 'mod_options': _PATH_MOD}
for _n in (1, 2, 3, 4, 5): MENU_PATHS['page%d' % _n] = _PATH_MOD + [(('DOWN',) * (_n - 1) + ('A',), 'page %d' % _n)]     # #568: page 5 = DYNAMIC RESOLUTION (ui_opts.c mod_pages[5], the 5th root link)
MENU_PATHS['resolution'] = MENU_PATHS['page1']
MENU_FOCUS_UPS = 3                                  # #568: the main menu has four items: UP x focus (at most 3) reaches CAMPAIGN, wrapping or not
MENU_FOCUS_TRIES = 2                                # #568: reset rounds (UP presses + a look) before the path gives up


def menu_path_s(name):
    """#425: console s menu_path NAME may need (the fit check): each press MAILBOX_S x MENU_PRESS_K + its nap, one look per stage, plus a menu_ready.
    #568: plus the focus reset (UP x MENU_FOCUS_UPS and one look, MENU_FOCUS_TRIES times at worst)"""
    st = MENU_PATHS.get(name)
    if st is None: return MENU_READY_S
    reset = MENU_FOCUS_TRIES * (MENU_FOCUS_UPS * _PRESS_S('UP') + MENU_LOOK_S)
    return MENU_READY_S + reset + sum(sum(MAILBOX_S * MENU_PRESS_K + MENU_NAP[b] * TS for b in pr) + MENU_LOOK_S for pr, _ in st)


def _widget_slots():
    """the first widget slots (DAT_002e4000 list), for the result only; None when unreadable"""
    try: return _peek(WIDGET_SLOTS, 16).hex()
    except (HwError, OSError, KeyError): return None


def _need_widget(wv, what, key='widget'):
    """True drawn, False not; an unreadable picture (None) cannot prove it: a failed check (the job must not go on blind). key: 'widget' = the sub-page footer rule
    (menu_path stages), 'drawn' = footer rule or main menu, 'root' = the main menu (#428)"""
    if wv[key] is None: raise HwError('%s: cannot verify the menu widget (%s)' % (what, wv.get('note')))
    return wv[key]


def menu_ready():
    """#425: from any state (attract demo, bare background after to_menu / a deploy, a level) to a DRAWN main menu, verified: the globals say screen=menu AND the
    main-menu reading (menu_widget_view 'root', #428: the main menu has no footer rule) after the root guard. In a level: to_menu (the pause menu's quit draws it). Not drawn: START, START, B (one look after each:
    the demo's first START can be eaten by its transition, #253). Still not: HwError with the screenshot (the job stops, nothing after it presses blind)."""
    need(); notes = []; _step_deadline(MENU_READY_S, 'menu_ready'); v = _live_snap(); _vpad()      # #568: its own job-mode deadline (the worst case, as the fit prices it), not the 150 s call budget
    if v['screen'] == 'game':
        try: to_menu(); notes.append('left the level via the pause menu')
        except HwError as e: notes.append('to_menu failed (%s): START' % str(e)[:80]); press('START', 6, 6); nap(MENU_NAP['START'])
        v = _snap()
    wv = {}; sent = []; guarded = False
    for i in range(len(MENU_READY_PRESSES) + 1):
        if v['screen'] == 'menu':
            wv = menu_widget_view()
            if _need_widget(wv, 'menu_ready', 'drawn'): break
        else: wv = {}
        if i == len(MENU_READY_PRESSES): break
        b = MENU_READY_PRESSES[i]; press(b, 6, 6); nap(MENU_NAP[b]); sent.append(b); v = _snap()
    if v['screen'] == 'menu' and wv.get('drawn'):                    # #428: drawn by ANY route (found, after START / B, after to_menu): a START may have opened a sub-page (the footer rule shows there too): the root guard, once, ends on the MAIN MENU reading (main_menu_fraction: drawn, no footer rule)
        for _ in range(MENU_ROOT_B): press('B', 6, 6); nap(MENU_NAP['B']); sent.append('B')
        wv = menu_widget_view(); guarded = True; notes.append('root guard: B x%d to the main menu' % MENU_ROOT_B)
        if _need_widget(wv, 'menu_ready (after B)', 'root'): v = _snap()
        else: wv = dict(wv, drawn=False)
    if not (v['screen'] == 'menu' and wv.get('drawn') and (guarded and wv.get('root'))):
        raise HwError('menu_ready: no drawn menu (screen %s, widget %s, rule %s, main menu %s, screenshot %s) after %s: the menu is the attract video or a bare background; relaunch (cold reboot) and retry %s'
                      % (v['screen'], wv.get('widget'), wv.get('rule'), wv.get('main'), wv.get('shot'), ' '.join(sent) or 'no presses', notes))
    out = dict(screen='menu', widget=True, root=True, rule=wv.get('rule'), main=wv.get('main'), shot=wv.get('shot'), focus=wv.get('focus'), presses=sent, slots=_widget_slots(), notes=notes)   # (#568: focus = the highlighted item of that look)
    log('hw', 'menu_ready', {}, out); return out


def _menu_focus_reset(r):
    """#568: the main menu remembers its focus (job 515-e: SETTINGS after menu_ready, so DOWN DOWN A opened GAME DEMOS). The root walk assumes CAMPAIGN. From the focus the last look read (menu_ready's
    root look, r['focus']): UP x focus, then a look that must read CAMPAIGN (0); at most MENU_FOCUS_TRIES rounds. A focus no look can read (None) is an HwError, never a guess. Returns {'from', 'ups', 'looks'}."""
    f = r.get('focus'); first = f; ups = looks = 0
    for _ in range(MENU_FOCUS_TRIES + 1):
        if f == 0: return {'from': first, 'ups': ups, 'looks': looks}
        if f is None: raise HwError('menu_path: cannot read which main-menu item has the focus (highlight not found, screenshot %s): not walking from an assumed CAMPAIGN' % r.get('shot'))
        if looks >= MENU_FOCUS_TRIES: break
        for _ in range(min(f, MENU_FOCUS_UPS)): press('UP', 6, 6); nap(MENU_NAP['UP']); ups += 1
        wv = menu_widget_view(); looks += 1
        if _need_widget(wv, 'menu_path (focus reset)', 'root') is False: raise HwError('menu_path: the main menu is gone after the focus reset (rule %s, screenshot %s)' % (wv.get('rule'), wv.get('shot')))
        f = wv.get('focus'); r = dict(r, shot=wv.get('shot'))
    raise HwError('menu_path: the focus is %s, not CAMPAIGN, after %d UP presses and %d looks (screenshot %s)' % (f, ups, looks, r.get('shot')))


def menu_path(name):
    """#425: menu_ready, then walk MENU_PATHS[name] from the main menu, looking at the widget after each stage (menu_widget_view); a stage whose look shows no widget
    fails the job (HwError names the stage and the screenshot): what a press did is judged by the screenshots the job takes, this only proves the menu still answers."""
    st = MENU_PATHS.get(name)
    if st is None: raise HwError('menu_path %s: one of %s' % (name, ' '.join(sorted(MENU_PATHS))))
    need(); _step_deadline(menu_path_s(name), 'menu_path')                          # #568: its own job-mode deadline (the fit's worst case), as ensure_build has
    r = menu_ready(); seen = []; r['focus_reset'] = _menu_focus_reset(r)
    for presses, label in st:
        for b in presses: press(b, 6, 6); nap(MENU_NAP[b])
        wv = menu_widget_view(); seen.append(dict(stage=label, widget=wv['widget'], rule=wv.get('rule'), shot=wv.get('shot')))
        if not _need_widget(wv, 'menu_path %s at %s' % (name, label)):
            raise HwError('menu_path %s: no menu widget after %s (rule share %s, screenshot %s): the press went to a bare background; stages so far %s' % (name, label, wv.get('rule'), wv.get('shot'), seen))
    out = dict(path=name, stages=seen, ready=r); log('hw', 'menu_path', {'name': name}, out); return out


def _opt_rows():
    """#568: the mod options table of src/ui_opts.c (UI_OPT rows, in order): [(set symbol, list id, ini key)], and the AA ini value -> spinner position table (aa_i2p); read from the source next to this tool"""
    return _opt_parse(_opt_source()[0])


def _opt_source():
    """#568 round 2: (text of src/ui_opts.c, how). The row table and aa_i2p must be the DEPLOYED build's: its sidecar (builds/<pong tag>.json) records the git `commit` and `dirty`; a clean build whose commit
    this checkout has gives `git show <commit>:src/ui_opts.c` (how = 'build', the build's own source). Anything else (no pong tag, no sidecar, dirty, commit unknown here) falls back to the checkout's file
    (how = 'checkout: <why>'): its row order and aa_i2p may differ from the build's."""
    import subprocess
    path = os.path.join(MOD, 'src', 'ui_opts.c'); why = 'no build tag'
    try:
        tag = (status().get('pong') or {}).get('build') or ''
        if tag:
            with open(os.path.join(data_dir(), 'builds', tag + '.json'), encoding='utf-8') as f: meta = json.load(f)
            c = str(meta.get('commit') or '')
            if meta.get('dirty') is not False or not re.fullmatch(r'[0-9a-f]{7,40}', c): why = 'build %s is dirty or records no commit' % tag
            else:
                r = subprocess.run(['git', '-C', MOD, 'show', '%s:src/ui_opts.c' % c], capture_output=True, timeout=20, creationflags=DS.win_flags())
                if r.returncode == 0: return r.stdout.decode('utf-8', 'replace'), 'build'
                why = 'commit %s of build %s is not in this checkout' % (c[:8], tag)
        else: why = 'no pong build tag'
    except (OSError, ValueError, HwError, AttributeError, subprocess.SubprocessError) as e: why = 'no readable sidecar (%s)' % str(e)[:60]
    with open(path, encoding='utf-8', errors='replace') as f: return f.read(), 'checkout: ' + why


def _opt_parse(text):
    rows = []
    for m in re.finditer(r'UI_OPT\(\s*\w+\s*,\s*(\d+)\s*,\s*(set_\w+)\s*,\s*\w+\s*,\s*"(\w+)"\s*\)', text): rows.append((m.group(2), int(m.group(1)), m.group(3)))
    m = re.search(r'aa_i2p\[\d+\][^{]*\{([^}]*)\}', text)
    return rows, ([int(x) for x in m.group(1).split(',') if x.strip()] if m else [])


def menu_value(row):
    """#568: read-back of a mod-options row: the setting byte the row writes (peek of its set_* symbol through the build's map, as `peek set_dyn_menu`), so a menu walk can confirm a spinner moved.
    ROW = the ini key (msaa_menu, dynres_menu), the symbol (set_dyn_menu) or its name without set_ (dyn_menu), or the row's index in the table. The AA rows (list 2) also give `position`,
    the spinner's display position (aa_i2p). The setting is saved when A leaves the page (ui_opts_save), so read it after the page is left. No agent change: one peek.
    Every set_* setting is read as ONE byte (u8, see src/ui_opts.c). Source of the table (_opt_source): the deployed build's own ui_opts.c (its sidecar's commit, clean) = `source: build`; when the build
    cannot be matched to a source (dirty, no sidecar, commit not here) the checkout's file is used and the result says `source: checkout: <why>`: then a numeric row INDEX is refused (the order may differ), the ini key /
    symbol still work (the symbol resolves through the build's map: an unknown one fails there) and the AA spinner position is given as `position_from_checkout`, not `position`."""
    need(); text, how = _opt_source(); rows, i2p = _opt_parse(text); key = str(row).strip(); built = how == 'build'
    if key.isdigit() and not built: raise NotSent('not sent: menu_value %s: a row index needs the build\'s own table, and %s: use the ini key or the symbol' % (key, how))
    hit = [i for i, (sym, _, ini) in enumerate(rows) if key in (ini, sym, sym[4:])] or ([int(key)] if key.isdigit() and int(key) < len(rows) else [])
    if not hit: raise NotSent('not sent: menu_value %s: not a row; one of %s' % (key, ' '.join(r[2] for r in rows)))
    sym, lst, ini = rows[hit[0]]; v = _peek(_resolve(sym)[0], 1)[0]
    out = {'row': ini, 'sym': sym, 'index': hit[0] if built else None, 'value': v, 'source': how}
    if lst == 2 and v < len(i2p): out['position' if built else 'position_from_checkout'] = i2p[v]
    log('hw', 'menu_value', {'row': key}, out); return out


def _unsplit_menu(notes):
    """HW 139 (#145): a ui map whose live local-player word [[0x2FAD20]+0x24] is above 1 renders split and the menu plan's presses go wrong (3 attempts, no
    level). A poke of 1 does not hold (the game rewrites it): reset the request globals, relaunch once (kexec to the title), check again. True when it relaunched."""
    n, _ = _players()
    if n is None or n <= 1: return False
    _reset_split(); r = relaunch(); notes.append('the menu was split (%d local players): request globals reset, relaunched to the title (%s s)' % (n, r.get('seconds')))
    n, _ = _players()
    if n is not None and n > 1: raise HwError('the menu is still split (%d local players) after a relaunch' % n)
    return True


MENU_GATE_RETRY_S = 3.0


def _menu_widget_gate(notes):
    """#225: after the first menu press (START) the menu widget must be on screen: footer rule OR main menu (menu_widget_view 'drawn', #428). Not there: one more look after MENU_GATE_RETRY_S
    (it may be animating in), #253: then START ONCE MORE (harmless on the main menu; the first one can be eaten by the attract video's transition,
    249-p2 / p3 / p5) and a third look, then HwError with the screenshot: the plan's other presses would go nowhere (216-h7..h9: 3 x 2.5 min of them, on a
    bare menu background). A view that cannot tell (None) lets the plan go on."""
    wv = menu_widget_view()
    if wv['drawn'] is False:
        nap(MENU_GATE_RETRY_S); wv = menu_widget_view()
    if wv['drawn'] is False:
        notes.append('menu widget not up after START (%s): START once more' % wv)
        press('START', 6, 6); nap(MENU_NAP['START']); wv = menu_widget_view()
    notes.append('menu widget after START: %s' % wv)
    if wv['drawn'] is False:
        raise HwError('to_game via menu: no menu widget on screen after START (rule share %s, screenshot %s): the menu is a bare background or the attract video; '
                      'START was pressed twice; cold reboot the console (relaunch) first, or use via=pc for a load-only measure. %s' % (wv.get('rule'), wv.get('shot'), notes))


def _to_game_menu(m, want, dv, difficulty, fresh, end, notes, sent, done):
    """task 044: from the ui map drive the real menus (menu_plan); never load_map from the menu (the attract timer bounce).
    Inside a level it first leaves with to_menu. Wrong level / difficulty afterwards (the carousel start is only a guess:
    carousel is walked LEFT to the first level, then RIGHT to `want`, #156): fixed by a PC load_map INSIDE the level, which has no attract timer."""
    for attempt in range(1, 4):
        keep(); v = _live_snap()
        if v['screen'] == 'game' and v['map'] == want and not fresh and _difficulty() == dv: return done(False, attempt)
        if attempt == 1:                                         # task 164: refuse BEFORE the first press when the whole sequence cannot fit
            sd = _menu_rec().get('diff')
            pl = menu_plan(want, dv, MENU_DIFF_START if sd is None else sd)
            if sent:                                             # #597 F1: the fall-back of a highlight that already passed its own room (presses sent): never refused half-way through the menus; the walk gets its own step deadline and bound
                dn = _step_deadline(to_game_step_s(300, 'menu'), 'to_game'); end = max(end, _end(300))
                if dn: notes.append('highlight fall-back: ' + dn)
            else:
                _room(to_game_price_s(m, 'menu')[0], 'to_game %s via menu (%d presses%s + the load start)'      # #597: the fit check's own price
                      % (m, len(pl), ' + leaving the level' if v['screen'] == 'game' else ''))
        _vpad()
        if v['screen'] == 'game':
            _menu_last_set(v['map'])                             # the carousel opens on the level last played (the difficulty list: unchanged)
            to_menu(); notes.append('left the level via the pause menu')
        if _snap()['screen'] != 'menu': raise HwError('via=menu: console screen is not the menu')
        if _unsplit_menu(notes): _vpad()                         # (the relaunch cleared the virtual pads)
        rec = _menu_rec(); sd = rec.get('diff')
        plan = menu_plan(want, dv, MENU_DIFF_START if sd is None else sd, rec.get('last') if attempt == 1 else None); sent.append(attempt)   # #531: the difference from the known level (first attempt only: a failed one leaves the carousel anywhere)
        notes.append('menu plan (diff=%s): %s' % (sd, ' '.join(b for b, _ in plan)))
        if attempt > 1:
            for b in ('B', 'B', 'B'): press(b, 6, 6); nap(MENU_NAP['B'])          # a half-way menu from the failed attempt
        for i, (b, t) in enumerate(plan):
            press(b, 6, 6); nap(t)
            if i == 0: _menu_widget_gate(notes)                      # #225: stage 1 (START) must bring the menu widget up, else stop now (about 30 s), not after 3 full attempts
        if not _wait_game(min(end, _end(75))):
            shot = None
            try: shot = screenshot(True).get('fetched', {}).get('local')
            except HwError: pass
            notes.append('attempt %d: no level after the menu sequence (screenshot %s)' % (attempt, shot))
            raise HwError('to_game %s via menu failed on attempt %d of 3: the menu sequence loaded no level, and such a sequence is not repeated (#225): %s' % (m, attempt, notes))
        v = _wait_ticking(min(end, _end(30)))
        if not v: notes.append('ticks not advancing after the load'); continue
        if v['paused']: resume(); notes.append('came up paused: resumed')
        _menu_last_set(v['map'], _difficulty())
        n, _ = _players()
        if n is not None and n != 1: notes.append('%d local players: reload' % n); fresh = True; continue
        if v['map'] != want or _difficulty() != dv:
            notes.append('menu gave %s / difficulty %s: PC load_map inside the level' % (v['map'], _difficulty()))
            agent('load_map', 25, map=m, difficulty=DIFFS[dv], timeout=15)
            if not _wait_map(want, min(end, _end(60))): continue
            if not _wait_ticking(min(end, _end(30))): continue
            _menu_last_set(want)                                 # the difficulty list still opens on what the MENU chose
        return done(True, attempt)
    raise HwError('to_game %s via menu failed after 3 attempts: %s' % (m, notes))


def _wait_highlight_ready(policy, end):
    """the view at the earliest safe point of `policy` (highlight_ready), or None at `end`"""
    w = _Win(end)
    while w.open():
        v = _snap()
        if highlight_ready(policy, v): return v
        nap(1.5)
    return None


def _to_game_highlight(m, want, dv, difficulty, fresh, end, notes, sent, done, policy=HIGHLIGHT_LOAD_AFTER):
    """#579 (owner D-proc-135): a level load through the main menu disarms the menu attract timer. Prove the drawn menu (as via=menu), press START, A, A, A, A
    (whatever level and difficulty are highlighted), wait for the earliest safe point of `policy`, then the PC load_map of `want` / `dv` verified by _to_game_loop
    (map, difficulty, ticks, unpaused); a highlighted level that is already right sends nothing. A failed step with the console still on the ui map: B x 3 and the full
    via=menu walk (_to_game_menu). Not on the ui map to begin with (a level, already there): _to_game_menu as well."""
    keep(); v = _live_snap()
    if v['screen'] != 'menu':
        notes.append('highlight: console is not on the ui map: the full menu walk'); return _to_game_menu(m, want, dv, difficulty, fresh, end, notes, sent, done)
    plan = highlight_plan()
    _room(to_game_price_s(m, 'highlight')[0], 'to_game %s via highlight (%d presses + the PC load)' % (m, len(plan)))      # #597: the fit check's own price
    _vpad()
    if _unsplit_menu(notes): _vpad()                              # (the relaunch cleared the virtual pads)
    sent.append(1); notes.append('highlight plan: %s, then load_map after %s' % (' '.join(b for b, _ in plan), policy)); v = None
    try:
        for i, (b, t) in enumerate(plan):
            press(b, 6, 6); nap(t)
            if i == 0: _menu_widget_gate(notes)                   # #225: the menu widget must be up after START
        v = _wait_highlight_ready(policy, min(end, _end(MENU_LOAD_S)))
        if v is None: raise HwError('no level left the ui map in %d s after the %d presses' % (MENU_LOAD_S, len(plan)))
    except (NotSent, Unknown, Pending): raise
    except HwError as e:
        try: last = _snap()                                       # the last look before the B presses (a level may have come up while we failed)
        except HwError: raise e                                   # an unreadable console must not mask the original error, nor get blind B presses
        if last['screen'] == 'game': notes.append('highlight: %s; a level is up, the PC load follows' % str(e)[:100]); v = None
        else:
            notes.append('highlight failed (%s): the full menu walk' % str(e)[:140])
            for b in ('B', 'B', 'B'): press(b, 6, 6); nap(MENU_NAP['B'])          # a half-way menu from the failed presses
            return _to_game_menu(m, want, dv, difficulty, fresh, end, notes, sent, done)
        if last.get('map') in LEVELS: _menu_last_set(last['map'])
    if v and v.get('map') in LEVELS:                              # the carousel opens on the level last played; the difficulty list on what the menu chose (read only once the level ticks: policy drawn)
        if policy == LOAD_DRAWN: _menu_last_set(v['map'], _difficulty())
        else: _menu_last_set(v['map'])
    notes.append('highlight: %s up (%s): PC load of %s' % (policy, (v or {}).get('map'), want))
    return _to_game_loop(m, want, dv, difficulty, fresh, end, notes, sent, [], done)


def _wait_game(end):
    w = _Win(end)
    while w.open():
        v = _snap()
        if v['screen'] == 'game': return True
        nap(1.5)
    return False


def _to_game_loop(m, want, dv, difficulty, fresh, end, notes, sent, started, done, players=1, seats=(0,)):
    stale = []                                      # a one-player start came up split: the request globals are stale (task 023)
    linkwait = []                                   # #480: the one resend after waiting for the telemetry link
    for attempt in range(1, 4):
        keep(); v = _live_snap()
        _vpad()
        if v['screen'] == 'game' and v['paused']:
            resume(); notes.append('resumed')                                    # speed pause; a menu needs --start-pause
            v = _snap()
        if v['screen'] == 'game' and v['map'] == want and not fresh:
            if _difficulty() == dv: return done(False, attempt)
            notes.append('difficulty differs: reload')
        if players != 1: _set_split(players, seats); notes.append('players=%d on ports %s (request globals set)' % (players, list(seats)))
        elif stale: _reset_split(); notes.append('player count / join list reset to one player')
        sent.append(attempt)
        try:
            agent('load_map', 25, map=m, difficulty=DIFFS[dv], timeout=15); ok = True     # ASSUMPTIONS menu_load
        except (NotSent, Unknown): raise
        except HwError as e:
            ok = False; notes.append(str(e)[:120])
            if 'pong map None' in str(e) and not linkwait and _wait_link(end):  # #480: the agent sent its L packet and then saw no pong with a map (409-r2c): the load may be IN PROGRESS, so not a refusal
                linkwait.append(1)
                if _wait_map(want, min(end, _end(LINK_WAIT_S))): ok = True; notes.append('telemetry link came up: the load had landed, load_map not sent again')
                else:
                    v = _snap()                                                 # still not in `want`: resend only when the console is not mid-load (the menu, or a level that is running)
                    if v['map'] != want and (v['screen'] == 'menu' or v['ticks_advancing']):
                        notes.append('telemetry link came up, %s not loaded: load_map sent again' % want)
                        try: agent('load_map', 25, map=m, difficulty=DIFFS[dv], timeout=15); ok = True
                        except (NotSent, Unknown): raise
                        except HwError as e2: notes.append(str(e2)[:120])
        if not ok: ok = _wait_map(want, min(end, _end(10)))                    # a slow load: give it 10 s more
        if not ok:
            v = _snap()
            if v['screen'] == 'menu' and not started:                          # ASSUMPTIONS title_load
                notes.append('load not taken on the ui map (title screen?): START'); started.append(1); press('START', 4, 4)
            ok = _wait_map(want, min(end, _end(60)))
        if not ok: notes.append('attempt %d: %s not loaded' % (attempt, want)); continue
        v = _wait_ticking(min(end, _end(30)))
        if not v: notes.append('ticks not advancing after the load'); continue
        if v['paused']: resume(); notes.append('came up paused: resumed')
        n, _ = _players()                                                       # ASSUMPTIONS players
        if n is not None and n != players:
            notes.append('%d local players (split screen): reload' % n if players == 1 else '%d local players, wanted %d: reload' % (n, players)); fresh = True
            if players == 1: stale.append(1)
            continue
        return done(True, attempt)
    log('hw', 'to_game', {'map': m, 'difficulty': difficulty}, {'error': notes})
    raise HwError('to_game %s failed after 3 attempts: %s' % (m, notes))


def _cmd_of(cid):
    for p in (P('inbox', cid + '.json'), P('done', cid + '.cmd.json')):
        try: return read_json(p, 0.5)
        except (OSError, ValueError): pass
    return {}


def _deploys():
    """deploy_net commands queued, running or logged as sent without a result: [(id, xbe)]"""
    ids = [f[:-5] for f in (os.listdir(P('inbox')) if os.path.isdir(P('inbox')) else []) if '_deploy_net_' in f and f.endswith('.json')]
    try: b = (status().get('busy') or {}).get('cmd') or ''
    except HwError: b = ''
    if '_deploy_net_' in b and not os.path.exists(P('done', b + '.result.json')): ids.append(b)
    ids += [e['id'] for e in inflight() if e['cmd'] == 'deploy_net']
    out = []
    for i in dict.fromkeys(ids): out.append((i, _cmd_of(i).get('xbe')))
    return out


def _wait_deploy_end(cid, xbe, what):
    """#529 (review MED-2): a deploy_net `cid` of `xbe` is in flight (typically the one a job left at the 300 s step cap): wait until it ends (its result, ok or not: the next command
    starts from whatever state it left), bounded by the job-mode step cap, the call's deadline and the lease, then return. Pending (`<what> again attaches`) when it is still running at that bound"""
    end = time.time() + DEPLOY_WAIT * TS + MAILBOX_S
    if JOB: end = min(end, time.time() + DEPLOY_STEP_CAP_S * TS)
    if DEADLINE: end = min(end, DEADLINE)
    n, cur = _top()
    if cur and cur.get('expires'): end = min(end, cur['expires'] - 5)
    try: r = wait_result(cid, end)
    except _Timeout: raise Pending('the agent is still deploying %s (%s); %s waited for it: run %s again to wait on it' % (xbe, cid, what, what))
    del _VPAD[:]                                                       # the deploy rebooted the console
    _settle_mark('deploy of %s' % xbe)
    return r


def _last_deploy(xbe, within=900):
    """the newest finished deploy_net of xbe in the last `within` s (by the log): (id, result) or None"""
    for e in reversed(log_tail(only='"kind": "send"')):
        if e.get('kind') == 'send' and e.get('cmd') == 'deploy_net' and (e.get('args') or {}).get('xbe') == xbe and time.time() - e.get('ts', 0) < within:
            p = P('done', e['id'] + '.result.json')
            if os.path.exists(p):
                try: return e['id'], read_json(p)
                except (OSError, ValueError): return None
    return None


def reset_build():
    """Last completed HDD promotion recorded by xbox_agent; a pong only identifies the running image.
    deploy_net launches test.xbe before its hold/upload of dev.xbe. A failed or timed-out deployment can
    therefore leave a new build running with the old reset default. Missing/torn records mean unknown.
    """
    try:
        with open(P('deployed.txt')) as f: lines = f.read().splitlines(keepends=True)
        line = lines[-1]
        if not line.endswith('\n'): return None
        stamp, xbe = line.strip().split()
        if not xbe.endswith('.xbe'): return None
        return os.path.splitext(xbe.replace('\\', '/').rsplit('/', 1)[-1])[0]
    except (OSError, ValueError, IndexError): return None


PROMOTE_NOTES = []                                  # #584: what the agent reported about a deferred promote (promote_notes of any result), until ensure_build / a job takes it
def _promote_notes(cmd, r):
    """#584: the agent drains its promote notes into the next command's result. Log them, print them (a job log shows a refusal: the build is NOT dev.xbe), keep them for take_promote_notes"""
    n = r.get('promote_notes') if isinstance(r, dict) else None
    if not n: return
    PROMOTE_NOTES.extend(n); log('hw', 'promote_notes', {'after': cmd}, {'notes': n})
    for x in n: print('hw.py: PROMOTE %s (reported on the result of %s)' % (x, cmd), file=sys.stderr)
def take_promote_notes():
    n = list(PROMOTE_NOTES); del PROMOTE_NOTES[:]; return n
def pending_promote():
    """#584: the tag whose promote to dev.xbe is pending (the agent's status.promote.pending), else None. The build runs; dev.xbe is not it yet and the agent promotes it
    after the hold or before any relaunch, so for 'is it deployed' a pending tag counts."""
    try: return ((status().get('promote') or {}).get('pending') or {}).get('tag')
    except (HwError, AttributeError): return None
def default_or_pending():
    """#584: reset_build(), or the pending tag when a promote is pending (the build that will be dev.xbe before anything relaunches)"""
    return pending_promote() or reset_build()


def _boot_record(why):
    """#72: after a failed deploy, read D:\\h720boot.flg (the console boot guard's record, src/dev/hang.c) and log it. A string for the
    error: what the guard says was attempted / known bad, or why it could not be read (a looping console does not answer)."""
    rel = 'mod/telemetry/console/h720boot_%s.flg' % time.strftime('%Y%m%d_%H%M%S')
    try:
        rel, here = _local(rel); agent('get', 30, name=DS.BOOT_FLG, local=rel, limit=25)       # limit: a silent console must not keep the agent in download() for its default 600 s
        with open(here, 'rb') as f: rec = DS.parse_boot_flg(f.read())
        rec['file'] = here
    except (HwError, OSError) as e: rec = {'unreadable': '%s: %s' % (type(e).__name__, str(e)[:200])}
    try: log('hw', 'boot_record', {'after': why}, rec)
    except (HwError, OSError): pass
    return json.dumps(rec, sort_keys=True)


def known_bad_refusal(tag, *also):
    """#319: the reason a deploy of `tag` would be a no-op for dev.xbe (the boot guard's known-bad record names dev.xbe|tag), else None. Reads h720boot.flg on D:
    (one small get); a console that does not answer or a torn record is no refusal (the deploy itself finds out). #328: the guard keys on the BUILD_TAG the image
    reports, which differs from the file name (-os / -o2 suffix): `also` are more tags to check against the same record (the build's sidecar tag)."""
    try:
        rel, here = _local('mod/telemetry/console/h720boot_%s.flg' % time.strftime('%Y%m%d_%H%M%S')); agent('get', 30, name=DS.BOOT_FLG, local=rel, limit=25)
        with open(here, 'rb') as f: rec = DS.parse_boot_flg(f.read())
    except (HwError, OSError): return None
    for t in (tag,) + tuple(x for x in also if isinstance(x, str) and x and x != tag):
        bad = DS.known_bad_problem(rec, t)
        if bad: return bad
    return None


def good_build():
    """what D:\\good.xbe (the boot guard's fallback) is: {tag (None = unknown), crc32, why}. Reads the file back (3 MB, ~20 s)."""
    need(); r = agent('good_tag', 150); log('hw', 'good_build', {}, r); return r


def set_good(tag):
    """install builds/<tag>.xbe as D:\\good.xbe (the repair after a deploy was refused for its fallback; verified upload, then a rename)"""
    need()
    if tag in BANNED_DEFAULTS: raise NotSent('not sent: %s is banned as a fallback' % tag)
    if not os.path.isfile(os.path.join(data_dir(), 'builds', tag + '.xbe')) or not os.path.isfile(os.path.join(data_dir(), 'builds', tag + '.json')):
        raise NotSent('not sent: builds/%s.xbe and builds/%s.json must both exist' % (tag, tag))
    note = _step_deadline(cmd_s(150) + 10, 'set_good')              # #328: ~155 s of console time: its own job-mode deadline (still within the job's soft end), the default 150 s call budget cannot hold it
    if DRY is None:
        for cid, x in _deploys(): _wait_deploy_end(cid, x, 'set_good ' + tag)         # #529: the agent runs one command at a time: a deploy left in flight (step cap) is waited out first
    r = agent('set_good', 150, xbe='mod/builds/%s.xbe' % tag); log('hw', 'set_good', {'tag': tag}, r)
    return dict(r, deadline_note=note) if note and isinstance(r, dict) else r


def deploy_fault(tag, fault='tail'):
    """#86 hardware arm, jobs only (HW_JOB=1): leave a DAMAGED copy of builds/<tag>.xbe on the console as D:\\fault_test.xbe (never dev / test /
    good) and show that the upload check refuses it (DS.Unsafe) with no launch. fault = tail (same size, last byte flipped) | short (7,168 B short)."""
    if not JOB: raise NotSent('not sent: deploy_fault is a fault hook: only from a hw-bridge job (HW_JOB=1)')
    need()
    if fault not in ('tail', 'short'): raise NotSent('not sent: fault = tail | short')
    if tag in BANNED_DEFAULTS: raise NotSent('not sent: %s is banned' % tag)
    if not os.path.isfile(os.path.join(data_dir(), 'builds', tag + '.xbe')) or not os.path.isfile(os.path.join(data_dir(), 'builds', tag + '.json')):
        raise NotSent('not sent: builds/%s.xbe and builds/%s.json must both exist' % (tag, tag))
    note = _step_deadline(cmd_s(150) + 10, 'deploy_fault')      # #111: ~155 s of console time: its own job-mode deadline, the default 150 s call budget cannot hold it
    r = agent('deploy_fault', 150, xbe='mod/builds/%s.xbe' % tag, fault=fault); log('hw', 'deploy_fault', {'tag': tag, 'fault': fault}, r)
    return dict(r, deadline_note=note) if note and isinstance(r, dict) else r


RM_KEEP_FILES = ('default.xbe', 'dev.xbe', 'good.xbe', 'test.xbe', 'halo_hd.ini', 'h720boot.flg', 'crash.log', 'default.tbn', 'fanart.jpg', 'icon.png')   # #507/#517: = xbox_agent.RM_KEEP_FILES and the console's tl_rm (a host test keeps the PC lists equal)
RM_KEEP_DIRS = ('maps', 'bink', 'xdemos', '_resources')
RM_BASE_S = 30                                  # console s of an rm with no file: the two listings, the reply waits, margin
RM_FILE_S = 45                                  # per removed file: the 'G' download of up to a 3.5 MB file at a pessimistic ~100 KB/s (35 s) + the delete and its reply (no per-file time was measured yet: a job log line corrects this)


def rm_job_wait(files=0):
    """console s the agent may need for an rm of `files` files: the sum of its own bounds"""
    return RM_BASE_S + RM_FILE_S * files


def rm_job_s(files=0):
    """real s one rm needs (the job price table uses it)"""
    return cmd_s(rm_job_wait(files)) + 10


def rm_refusal(name):
    """#507/#517: why D:\\<name> may not be removed (None = may be): a bare file name, none of the kept files or game folders (the agent and the console check the same again)"""
    if not isinstance(name, str) or not name.strip(): return 'empty name'
    if any(c in name for c in '/\\:*?"<>|') or name.startswith('.') or '..' in name or len(name) > 45 or not name.isascii() or name[-1] in '. ': return '%r: a bare file name in the game folder only (no trailing dot or space)' % name
    low = name.lower().rstrip('. ')
    if low.startswith('default'): return '%s starts with "default" (owner 12-07: anything with default stays)' % name
    if low in RM_KEEP_FILES: return '%s is a kept file (boot chain / config / the game\'s own)' % name
    if low in RM_KEEP_DIRS: return '%s is a game folder' % name
    return None


def rm(names):
    """#517, jobs only (HW_JOB=1): remove files from the console's game folder over the telemetry link, no reboot. Every name is checked here BEFORE anything is sent (rm_refusal); the agent archives
    each file into archive/console-1207/ first (the 'G' download, its size = the listed size), deletes only then (the console's 'D' command, which keeps the boot files itself) and lists the folder again."""
    if not JOB: raise NotSent('not sent: rm deletes console files: only from a hw-bridge job (HW_JOB=1)')
    lst = [x for x in (names.split(',') if isinstance(names, str) else list(names)) if x]
    if not lst or len(lst) > 60: raise NotSent('not sent: rm NAME[,NAME...]: 1..60 file names')   # (the time cap below is the real limit)
    for n in lst:
        why = rm_refusal(n)
        if why: raise NotSent('not sent: rm refuses %s' % why)
    if rm_job_wait(len(lst)) > JOB_BUDGET_MAX: raise NotSent('not sent: rm of %d files may need %d s, over the %g s job cap: split the list' % (len(lst), rm_job_wait(len(lst)), JOB_BUDGET_MAX))
    need(); note = _step_deadline(rm_job_s(len(lst)), 'rm')
    a = {'names': lst}
    r = agent('rm', rm_job_wait(len(lst)), **a); log('hw', 'rm', a, r)
    return dict(r, deadline_note=note) if note and isinstance(r, dict) else r


def deploy_boots(steps):
    """#311: the ('boots', {...}) step of a deploy_net result (xbox_agent.boot_summary: boots, back_after_s, flaps, seen, warn), or None (an older agent,
    or a deploy that stopped before it)"""
    for x in steps or []:
        if isinstance(x, (list, tuple)) and len(x) == 2 and x[0] == 'boots' and isinstance(x[1], dict): return x[1]
    return None


def _sidecar_tag(tag):
    """#328: the `tag` of builds/<tag>.json (the BUILD_TAG the image reports), or None when there is no readable sidecar"""
    try:
        with open(os.path.join(data_dir(), 'builds', tag + '.json')) as f: t = json.load(f).get('tag')
    except (OSError, ValueError, AttributeError): return None
    return t if isinstance(t, str) and t else None


READY_FILE = 'deploy_ready.txt'
READY_KEEP = 200                                                   # #568: lines kept in it


def _ready_seen(cid):
    """#567: True when the #531 readiness wait of deploy `cid` ended drawn (its id is a line of agent/deploy_ready.txt). The marker of a deploy whose readiness is unconfirmed: a deploy that ended in the gap
    between a Pending cut and the re-call (nobody attached to it), or one sent by another tool, has no line, so the next ensure_build of that build waits for the console once (cheap when it is up)"""
    try:
        with open(P(READY_FILE), encoding='utf-8') as f: return cid in f.read().split()
    except (OSError, ValueError): return False                     # (#568: a corrupt file, e.g. bytes that do not decode, reads as "not seen")


def _ready_mark(cid):
    """#567: record that deploy `cid` had its readiness wait (best effort: a failed write only means one more cheap readiness wait later). #568: the file keeps its last READY_KEEP lines (it was append-only)"""
    try:
        try:
            with open(P(READY_FILE), encoding='utf-8') as f: lines = f.read().split()
        except (OSError, ValueError): lines = []
        lines = (lines + [cid])[-READY_KEEP:]
        tmp = P(READY_FILE) + '.tmp'
        with open(tmp, 'w', encoding='utf-8', newline='\n') as f: f.write(''.join(x + '\n' for x in lines))
        os.replace(tmp, P(READY_FILE))
    except OSError: pass


BUILD_EXTS = ('.xbe', '.map', '.syms', '.nm', '.json')
STAGE_QUIET_S = 10.0                                               # #567: a worktree .xbe touched less than this long ago may still be linking
STAGE_SKEW_S = 5.0                                                 # #567: the .xbe and the newest sidecar of one build are written within this many s of each other


def worktree_root():
    """#567: the wt/ folder of worktrees next to (or above) this checkout (HW_WT_DIR overrides), or None"""
    env = os.environ.get('HW_WT_DIR')
    if env: return env if os.path.isdir(env) else None
    for base in (os.path.dirname(MOD), os.path.dirname(os.path.dirname(MOD))):
        d = os.path.join(base, 'wt')
        if os.path.isdir(d): return d
    return None


def stage_worktree_build(tag):
    """#567: ensure_build NAME when <data dir>/builds has no NAME.xbe: look for wt/*/builds/NAME.xbe. Exactly one match: its NAME.xbe and every sidecar are copied into the data dir's builds/
    (the agent maps mod/ onto the checkout, so the file must be there; an existing file is never overwritten) and a one-line note (the worktree, size, age) is returned. Two or more matches
    (the same name in two worktrees) is a NotSent naming them: never guess which one. No match: None (the caller's own "required build files not found" error follows)."""
    dst = os.path.join(data_dir(), 'builds')
    if os.path.isfile(os.path.join(dst, tag + '.xbe')) or not re.fullmatch(r'[A-Za-z0-9_.-]+', tag): return None
    wt = worktree_root()
    hits = sorted(glob.glob(os.path.join(wt, '*', 'builds', tag + '.xbe'))) if wt else []
    if not hits: return None
    if len(hits) > 1: raise NotSent('not sent: build %s is in %d worktrees (%s): ambiguous, copy the right one into builds/ by hand' % (tag, len(hits), ', '.join('wt/' + os.path.relpath(h, wt).split(os.sep)[0] for h in hits)))
    src = os.path.dirname(hits[0]); gone = [e for e in BUILD_EXTS if not os.path.isfile(os.path.join(src, tag + e))]
    if gone: raise NotSent('not sent: worktree build %s lacks %s: build it completely first' % (hits[0], ', '.join(tag + e for e in gone)))
    st = os.stat(hits[0]); now = time.time()
    if now - st.st_mtime < STAGE_QUIET_S: raise NotSent('not sent: worktree build %s was written %.0f s ago (under %.0f s): it may still be linking, try again in a moment' % (hits[0], max(0.0, now - st.st_mtime), STAGE_QUIET_S))
    newest = max(os.stat(os.path.join(src, tag + e)).st_mtime for e in BUILD_EXTS[1:])
    if abs(newest - st.st_mtime) > STAGE_SKEW_S: raise NotSent('not sent: worktree build %s: the .xbe and its newest sidecar differ by %.0f s (over %.0f s): mixed builds, rebuild it' % (hits[0], abs(newest - st.st_mtime), STAGE_SKEW_S))
    try: os.makedirs(dst, exist_ok=True)
    except OSError as e: raise HwError('ensure_build: cannot create %s: %s' % (dst, e))
    for e in BUILD_EXTS[1:] + BUILD_EXTS[:1]:                          # the .xbe last: it is the "this build exists" marker
        tmp = os.path.join(dst, '%s%s.stage%d' % (tag, e, os.getpid()))   # pid-unique: two jobs staging at once never share a temp file
        try: shutil.copy2(os.path.join(src, tag + e), tmp); os.replace(tmp, os.path.join(dst, tag + e))
        except OSError as x: raise HwError('ensure_build: staging %s from %s failed: %s' % (tag + e, src, x))
        finally:
            try: os.remove(tmp)
            except OSError: pass
    return 'staged %s from worktree %s (%d bytes, built %s)' % (tag, os.path.relpath(src, wt).split(os.sep)[0], st.st_size, iso(st.st_mtime))


def ensure_build(tag, retry=False, require_deployed=False, allow_dirty=False, boot_strict=False):
    """deploy_net builds/<tag>.xbe only if the console reports another build. The one resumable command: a deploy
    already queued / running is attached to (never a second one); a recent failed deploy of tag needs retry=True (not for the standing default build, #460: a restore
    is never blocked by the failure it repairs; the earlier error is printed).
    After a deploy the console sits on the title (to_game handles it). require_deployed also promotes a
    running test/RAM image when the recorded HDD reset build differs (or is unknown). #311: the result carries `boots` and
    `back_after_s` (the agent's BOOT lines in agent.log say which build answered when); more than 2 boots or a return after 30 s prints a WARN line,
    and boot_strict (--boot-strict) makes the deploy fail before the promote."""
    need(); xbe = 'mod/builds/%s.xbe' % tag; attached = None          # the agent maps mod/ onto the checkout
    if tag in BANNED_DEFAULTS: raise NotSent('not sent: %s is banned (%s): never deployed' % (tag, ', '.join(sorted(BANNED_DEFAULTS))))
    dflt = budget_config()[1]                                          # a malformed docs/console_budget.tsv is a NotSent: it must not skip the default-build check
    if dflt and tag == dflt:                                         # #72: "restore default" = a fresh build of main or the installed dev.xbe, never a dated file
        bad = DS.default_build_problem(tag, os.path.join(data_dir(), 'builds'), MOD, reset_build())
        if bad: raise NotSent('not sent: restoring the default build refused: %s' % bad)
    n, cur = _top(); want = DEPLOY_WAIT * TS + MAILBOX_S + MARGIN
    if cur and cur.get('ttl', TTL) < want:
        raise NotSent('not sent: a deploy can take %d s but the lease ttl is %d s: lease renew ttl=%d first' % (want, cur['ttl'], max(600, want + 60)))
    _step_deadline(DEPLOY_WAIT * TS + 2 * MAILBOX_S + MARGIN + deploy_ready_s(), 'ensure_build')      # #275: a job waits out the deploy (its own deadline, not the 150 s call budget), within the job's soft end
    for cid, x in _deploys():
        if x != xbe: _wait_deploy_end(cid, x, 'ensure_build ' + tag); continue         # #529: a deploy of another build (one cut at the step cap is still in flight): wait for it, then go on with this one
        end = time.time() + DEPLOY_WAIT * TS + MAILBOX_S
        if JOB: end = min(end, time.time() + DEPLOY_STEP_CAP_S * TS)       # #529: an attach waits at most one step cap, then Pending again
        if DEADLINE: end = min(end, DEADLINE)
        n, cur = _top()
        if cur and cur.get('expires'): end = min(end, cur['expires'] - 5)
        t_send = _send_ts(cid)                                         # #468: the wall counts from the FIRST send, not from this attach
        try: r = wait_result(cid, end)
        except _Timeout:
            if t_send: _deploy_wall_note(tag, time.time() - t_send, 'pending', cid)
            raise Pending('deploy %s still running; run ensure_build %s again to attach' % (cid, tag))
        del _VPAD[:]
        if t_send and r.get('ok'): _deploy_wall_note(tag, time.time() - t_send, 'ok', cid)
        if not r.get('ok'): raise _restore_after_failed_deploy(tag, HwError('deploy %s failed: %s; boot record: %s' % (cid, r.get('error'), _boot_record('deploy %s' % cid))))
        _settle_mark('deploy of %s' % tag)
        log('hw', 'ensure_build', {'tag': tag}, {'attached': cid}); attached = cid
    v = _snap()
    notes = take_promote_notes(); refused = any(('NOT promoted %s:' % tag) in x for x in notes)     # #584: an earlier command's result told that this build's promote was refused
    default = reset_build() if refused else default_or_pending()       # #584: a pending promote counts as deployed (the agent settles it before any relaunch), a refused one does not (read again at use time)
    side =_sidecar_tag(tag)                                          # #328: the running image reports its BUILD_TAG (the sidecar's tag: t261mrpta-os for the file t261mrpta), not the file name
    if v['build'] and v['build'] in tuple(x for x in (tag, side) if x) and (not require_deployed or default == tag):
        last = None if attached else _last_deploy(xbe)       # a deploy that finished before this call looked
        out = {'build': tag, 'deployed': default == tag, 'reset_build': default, 'attached': attached, 'recent_deploy': last[0] if last and last[1].get('ok') else None}
        rcid = attached or (last[0] if last and last[1].get('ok') and not _ready_seen(last[0]) else None)    # #567: a deploy that ended in the gap between a cut and the re-call (nobody attached) has its readiness unconfirmed too
        if rcid:
            _wait_deploy_ready(out, tag)                                   # #531: the deploy this call waited out (or found just finished)
            rd = out.get('ready') or {}
            if rd.get('drawn') is True or rd.get('settled'): _ready_mark(rcid)      # #568: marked when seen drawn, or when the wait ran its full window with a fresh pong and settled undrawn; a deadline cut, no pong or an unreadable view stays unmarked (#567: the next call waits again; the window is DEPLOY_READY_S, 20 console s)
        if notes: out['promote_notes'] = notes
        log('hw', 'ensure_build', {'tag': tag}, out); return out
    last = _last_deploy(xbe)
    if last and not last[1].get('ok') and not retry and dflt and tag == dflt:                # #460: a failed deploy of the standing default build never blocks restoring it
        print('hw.py: the last deploy of %s (%s) failed: %s; restoring the default build anyway' % (tag, last[0], str(last[1].get('error'))[:200]), file=sys.stderr)
    elif last and not last[1].get('ok') and not retry:
        raise HwError('the last deploy of %s (%s) failed: %s; retry=true to deploy again' % (tag, last[0], str(last[1].get('error'))[:200]))
    staged = stage_worktree_build(tag)                                 # #567: no such build in the checkout: the one wt/*/builds/<tag>.* is copied in (the agent reads mod/builds); an ambiguous match is a NotSent
    if staged: print('hw.py: %s' % staged, file=sys.stderr)
    missing = ['builds/%s%s' % (tag, ext) for ext in ('.xbe', '.map', '.syms', '.nm', '.json')
               if not os.path.isfile(os.path.join(data_dir(), 'builds', tag + ext))]
    if missing: raise HwError('ensure_build: required build files not found: %s; copy the .xbe and ALL sidecars before deploying' % ', '.join(missing))
    try:
        with open(os.path.join(data_dir(), 'builds', tag + '.json')) as f: meta = json.load(f)
        fl = meta.get('flags', {})
    except (OSError, ValueError): meta, fl = {}, None
    if meta.get('dirty') and not allow_dirty:             # #253: a build of a dirty tree (build.py --dirty, build_all --scratch) is a throw-away: never to the console
        raise HwError('ensure_build: builds/%s.json says the tree was dirty (build.py --dirty / build_all --scratch): a scratch build is never deployed' % tag)
    if fl is not None and not (fl.get('telem') or fl.get('agent')):    # 11-14: b85b was built as release -> no net agent -> looked like a hard lock
        raise HwError('builds/%s is a %s build: no network agent (needs --telem or --playtest --agent); not deploying' % (tag, fl.get('flavour')))
    bad = known_bad_refusal(tag, meta.get('tag'))                                # #319: a tag the boot guard struck out boots good.xbe from dev.xbe at once; #328: it keys on the sidecar's tag (the image's BUILD_TAG)
    if bad: raise NotSent('not sent: %s: %s' % (tag, bad))
    def deploy():
        try: return agent('deploy_net', DEPLOY_WAIT, resumable=True, xbe=xbe, defer_promote=True, **({'strict': True} if boot_strict else {}))     # #584: returns on the first answer; the agent promotes after the hold / before a relaunch
        except (Pending, NotSent): raise                                         # still running / never sent: no failed boot to read
        except HwError as e:                                                     # #72: why did it fail? the console's own boot record
            if e.args and not _fallback_refusal(e): e.args = ('%s; boot record: %s' % (e.args[0], _boot_record('deploy %s' % tag)),) + e.args[1:]
            raise
    t_dep = time.time()                                                          # #468: the wall of this deploy goes to agent/deploy_wall.tsv (the fit check prices a deploy from it)
    try:
        try: r = deploy()
        except NotSent: raise
        except Pending as e:                                          # #468: a deploy cut at the soft end is a sample too (its elapsed time is a lower bound)
            m = re.search(r'deploy_net (\S+) still running', str(e)); _deploy_wall_note(tag, time.time() - t_dep, 'pending', m.group(1) if m else '')
            raise
        except HwError as e:
            if not _fallback_refusal(e): raise _restore_after_failed_deploy(tag, e)
            fb = _fallback_for(tag)                                  # #275: good.xbe holds this very build (another author's deploy moved the console on): a different known-good
            _step_deadline(cmd_s(150) + DEPLOY_WAIT * TS + 2 * MAILBOX_S + MARGIN, 'ensure_build fallback')     # build becomes the fallback, then the deploy goes ahead (nothing was uploaded)
            log('hw', 'ensure_build', {'tag': tag}, {'good_was': tag, 'set_good': fb})
            t_dep = time.time(); set_good(fb); r = deploy()
        _settle_mark('deploy of %s' % tag)
    finally: del _VPAD[:]                                                       # the reboot clears vpad
    pend = r.get('promote') == 'pending'                                          # #584: the deploy's own answer (status.json may lag a second)
    default = tag if pend else reset_build()
    out = {'build': tag, 'deployed': default == tag, 'reset_build': default, 'was': v['build'], 'steps': r.get('steps')}
    if pend: out['promote'] = 'pending'
    _deploy_wall_note(tag, time.time() - t_dep, 'ok')                               # #468: every finished deploy, from its first send (promoted or not: the upload took this long)
    bt = deploy_boots(r.get('steps'))
    if bt:
        out['boots'] = bt.get('boots'); out['back_after_s'] = bt.get('back_after_s')
        if bt.get('warn'): print('hw.py: WARN boot loop: %s (deploy of %s; the BOOT lines in agent.log name each boot)' % (bt['warn'], tag), file=sys.stderr)
    _wait_deploy_ready(out, tag)                                                  # #531: a live, ticking, drawn console before the call returns (no `sleep 12` in the plan)
    notes = take_promote_notes()                                                  # #584: the notes that came back with this call's results (the deploy's own, the readiness reads)
    if notes:
        out['promote_notes'] = notes
        if any(('NOT promoted %s:' % tag) in x for x in notes): default = reset_build(); out['deployed'] = default == tag; out['reset_build'] = default
    log('hw', 'ensure_build', {'tag': tag}, out)
    if require_deployed and default != tag:
        raise HwError('ensure_build: HDD reset build is %r, not %s; deployment not confirmed (deployed.txt)' % (default, tag))
    return out


def _send_ts(cid):
    """#468: the time the deploy command `cid` was first sent (its 'send' line in hw_log.jsonl), or None when the log no longer holds it"""
    for e in reversed(log_tail(only='"kind": "send"')):
        if e.get('id') == cid and e.get('kind') == 'send': return e.get('ts')
    return None


def _deploy_wall_note(tag, wall, outcome='ok', cid=''):
    """#468: one line `iso<TAB>tag<TAB>bytes<TAB>wall_s<TAB>outcome<TAB>cid` in agent/deploy_wall.tsv (img319_job.deploy_wall_s reads the last ones). outcome `ok`: the deploy finished, wall
    counted from its first send (an attach to a deploy already running uses that send's time). `pending`: still running when this call stopped waiting (soft end, deadline): wall is
    a lower bound, and it counts as a sample at that value unless the same cid later finishes (then only the ok line counts). Never fails the deploy"""
    try:
        size = os.path.getsize(os.path.join(data_dir(), 'builds', tag + '.xbe'))
        with open(os.path.join(AG, 'deploy_wall.tsv'), 'a', newline='') as f: f.write('%s\t%s\t%d\t%.1f\t%s\t%s\n' % (time.strftime('%Y-%m-%dT%H:%M:%S'), tag, size, wall, outcome, cid))
    except OSError: pass


def _load_wall_note(kind, m, via, wall):
    """#480: one line `iso<TAB>kind<TAB>map<TAB>via<TAB>wall_s` in agent/load_wall.tsv for a level load that FINISHED (kind `to_game`: the whole call; `scene`: the whole scene-prepare, load + core-load;
    via `menu` = the real menus from the ui map, `highlight` = 5 presses + a PC load_map (#579), `pc` = a PC load_map). img319_job.load_wall_s (menu and highlight rows) prices the fit check from the last ones. Never fails the call"""
    if DRY is not None: return
    for _ in range(3):                                                                      # #597: a locked file (OneDrive) must not lose the row (the 579-b a10 load of 314 s never reached the file)
        try:
            with open(os.path.join(AG, 'load_wall.tsv'), 'a', newline='') as f: f.write('%s\t%s\t%s\t%s\t%.1f\n' % (time.strftime('%Y-%m-%dT%H:%M:%S'), kind, short(m), via, wall))
            return
        except OSError: time.sleep(0.2)
    print('load_wall.tsv: row not written (%s %s %s %.1f s)' % (kind, m, via, wall), file=sys.stderr)


RESTORING = [False]
def _interrupted_deploy(e):
    """#494: the failure text of a deploy that was cut (agent restart: AgentRestarted) or refused after its upload (xbox_agent DS.Unsafe: 'not launching', 'never verified'): the console may run, or be
    about to run, something that was never verified"""
    t = str(e); return 'AgentRestarted' in t or 'not launching' in t or 'never verified' in t


def _restore_after_failed_deploy(tag, err):
    """#494 done-when 2: an interrupted / unverified deploy is a FAILED deploy, and the console goes back to the known good build (the standing default, ensure_build's own #460 path, retry=True so the
    earlier failure does not block it) instead of staying on whatever booted. Returns the error to raise, with the outcome appended. Never recurses; a failed restore is named, not hidden."""
    dflt = budget_config()[1]
    if RESTORING[0] or not dflt or tag == dflt or not _interrupted_deploy(err): return err
    RESTORING[0] = True
    try:
        try:
            r = ensure_build(dflt, retry=True); note = 'restored the known good build %s (%s)' % (dflt, 'already running' if not r.get('steps') else 'deployed')
        except (HwError, NotSent, Pending) as e2: note = 'RESTORE of %s FAILED: %s' % (dflt, str(e2)[:300])
    finally: RESTORING[0] = False
    log('hw', 'restore_after_failed_deploy', {'tag': tag, 'default': dflt}, {'note': note})
    return err.__class__('%s; %s' % (err.args[0] if err.args else err, note), *err.args[1:])


def _fallback_refusal(e):
    """#275: the agent's refusal of a deploy whose build is what D:\\good.xbe already holds (deploy_safety.fallback_problem): nothing was uploaded"""
    return 'the boot guard would have no different fallback' in str(e)


def _fallback_for(tag):
    """#275: the build to install as good.xbe so a deploy of `tag` can go ahead: ONLY the standing default build (docs/console_budget.tsv; #460: when `tag` IS the default, HK_SET_GOOD), a fresh build of main,
    #72), and only when it passes deploy_safety.default_build_problem, is not `tag`, is not banned and has builds/<t>.xbe + .json of a net agent and a clean
    tree. Anything else (no default, the default is `tag`, a failed check) is the error and nothing is sent: the build the console happens to run is not known good."""
    t = budget_config()[1]; why = None; std = True
    if t and t == tag and tag != HK_SET_GOOD: t, std = HK_SET_GOOD, False      # #460: restoring the default while good.xbe holds it: the standing restore fallback (HK_SET_GOOD) takes its place, so the default is never its own fallback
    if not t: why = 'there is no standing default build in docs/console_budget.tsv'
    elif t == tag: why = 'the standing default build is %s itself' % tag
    elif t in BANNED_DEFAULTS: why = '%s is banned' % t
    else:
        jp = os.path.join(data_dir(), 'builds', t + '.json')
        try:
            with open(jp) as f: meta = json.load(f)
        except (OSError, ValueError): meta = None
        fl = (meta or {}).get('flags', {})
        if meta is None or not os.path.isfile(os.path.join(data_dir(), 'builds', t + '.xbe')): why = 'builds/%s.xbe + .json are missing or unreadable' % t
        elif meta.get('dirty') or not (fl.get('telem') or fl.get('agent')): why = 'builds/%s is a dirty tree or has no net agent' % t
        elif std:
            bad = DS.default_build_problem(t, os.path.join(data_dir(), 'builds'), MOD, reset_build())
            if bad: why = 'the default build %s fails its check: %s' % (t, bad)
    if why: raise HwError('ensure_build: D:\\good.xbe holds %s and the fallback cannot be replaced: %s; nothing was sent: set_good a known-good build' % (tag, why))
    return t


RELAUNCH_S = 90.0           # the console wait of one relaunch (its timeout: the bound, the title is normally up in far less); a release reboots once per pass (D-proc-102), menu_room counts it


def relaunch(name='dev.xbe', timeout=RELAUNCH_S):
    """task 164: relaunch D:\\NAME through the console's kexec ('X', agent launch_net: the quick-reboot path a BUG-040 KBC
    crash relaunch also takes). The game comes back on the title (the ui map: attract timer armed, vpad / pokes gone).
    Done when the console answers again with fewer presents than before (a new session) on the ui map."""
    need(); t0 = time.time(); p0 = _snap().get('presents') or 0
    _room(cmd_s(30) + timeout * TS, 'relaunch %s (+ the wait for the title)' % name)
    with _Sent('relaunch %s' % name):
        try: r = agent('launch_net', 30, name=name)
        finally: del _VPAD[:]                                                   # the relaunch clears vpad
        end = _end(timeout)
        while time.time() < end:
            keep(); v = _snap(3.0)
            if v['console_heard'] and v['presents'] is not None and v['presents'] < p0 and v['screen'] == 'menu':
                out = {'relaunched': name, 'went_silent': r.get('console_went_silent'), 'map': v['map'], 'build': v['build'],
                       'seconds': round(time.time() - t0, 1)}
                _settle_mark('relaunch'); log('hw', 'relaunch', {'name': name}, out); return out
            nap(2.0)
    raise HwError('relaunch %s: the console did not come back on the title within %g s (state, health; owner may need to look)' % (name, timeout))


def _sym_u32(name):
    """a u32 of the console by symbol (the build's map / syms); None when the build has no such symbol (an older build)"""
    try: return _u32(_resolve(name)[0])
    except HwError as e:
        if 'not in builds' in str(e) or 'no pong build tag' in str(e): return None
        raise


SHOT_ERR = {1: 'disk full (no room for the shot even after deleting the oldest shots; 64 MiB floor)', 2: 'folder at its limit (entries / shot_max) and nothing deletable',
            3: 'could not create / rename the file', 4: 'a write failed (disk full during the write); the .tmp was deleted'}


SHOT_PRUNE_EVERY, SHOT_PRUNE_KEEP = 20, 20      # #530: after a fetched shot whose number is a multiple of 20 the console folder is pruned to the newest 20 (one poke + poll, no listing; ~1 per 20 shots)


def _shot_prune(keep):
    """#530: queue a prune: poke ss_prune_keep and return at once (the console deletes the oldest screenshots down to `keep`, a few per Present, src/shotfs.c ss_poll;
    no wait, so a paused game costs nothing). True = queued; False = the mailbox is still pending from the last prune (not poked again; one read)"""
    a0, _ = _resolve('ss_prune_keep')
    if _u32(a0) != 0xFFFFFFFF: return False
    with _Sent('shot prune'):
        poke(a0, struct.pack('<I', int(keep)).hex(), verify=False)
    return True


def screenshot(fetch=False):
    """BACK+BLACK screenshot -> D:\\screenshots\\shotNNNN.bmp (3.7 MB). Task 033a: the file is named from the console's g_shot_last
    (g_shot_count tells it was written); a refused shot reports ss_err (disk full / folder limit / create / write failed). A build
    without those symbols: the old listing before / after (best effort: a listing holds ~40 names). fetch: get it into mod/screenshots/"""
    need(); c0 = _sym_u32('g_shot_count')
    if c0 is not None:
        pair = None                                                 # #530: g_shot_count / g_shot_last adjacent (+0 / +4): one 8-byte peek per poll; else two reads
        try:
            ac, al = _resolve('g_shot_count')[0], _resolve('g_shot_last')[0]
            if al == ac + 4: pair = ac
        except HwError: pass
        out = agent('screenshot', 15); end = _end(14); c = c0; n = None
        while time.time() < end:
            nap(0.5)
            if pair: c, n = struct.unpack('<2I', _peek(pair, 8))
            else: c = _sym_u32('g_shot_count')
            if c != c0: break
        if c != c0:
            if not pair: n = _sym_u32('g_shot_last')
            if n is None: raise HwError('screenshot: this build has no g_shot_last (pre-033a build)')
            out['file'] = 'screenshots\\shot%04d.bmp' % n; out['shot'] = n
            if fetch:
                out['fetched'] = get(out['file'])                   # #530: no folder listing (get takes the size from the BMP header after the transfer)
                if n % SHOT_PRUNE_EVERY == 0:                       # fetched: the console copy is spare; bounded folder at ~1 poke per 20 shots
                    try: out['prune_queued'] = _shot_prune(SHOT_PRUNE_KEEP)
                    except HwError as e: out['prune_error'] = str(e)[:160]
        else:
            e = _sym_u32('ss_err'); out['file'] = None
            out['note'] = 'no shot written: ' + (SHOT_ERR.get(e) or 'no new shot seen in 14 s (the combo was not taken: a failure line shows for 2 s, a key capture, or the game thread is busy)')
            out['ss_err'] = e
        log('hw', 'screenshot', {'fetch': fetch}, out); return out
    before = {e[0].lower() for e in _ls('screenshots', missing_ok=True)}
    out = agent('screenshot', 15); new = []; end = _end(10); last = None
    while time.time() < end:                                    # the game writes the BMP over the next frames
        nap(1.0); ents = _ls('screenshots', missing_ok=True)
        new = sorted(e for e in ents if e[0].lower() not in before and e[2] == 'f' and e[0].lower().endswith('.bmp'))
        if new and int(new[-1][1]) > 0 and new[-1] == last: break                # size steady over two listings
        last = new[-1] if new else None
    out['file'] = 'screenshots\\' + new[-1][0] if new else None
    if not new: out['note'] = 'no new .bmp seen in the listing (it holds only ~40 names): ls screenshots'
    if fetch and new: out['fetched'] = get(out['file'])
    log('hw', 'screenshot', {'fetch': fetch}, out); return out


def shots(op, keep=None):
    """task 033a (telem / pta builds): `shots status` = the console's screenshot folder bookkeeping; `shots prune keep=N` = the console
    deletes the oldest screenshots (and their occ dumps) down to N, a few per Present, then reports; no agent change (a poke mailbox)"""
    need()
    def st():
        d = {k: _sym_u32(k) for k in ('g_shot_count', 'g_shot_last', 'g_shot_next', 'ss_err', 'ss_del', 'ss_nent0', 'ss_scans', 'ss_shot_max', 'ss_prune_done')}
        if d['g_shot_count'] is None: raise HwError('this build has no screenshot bookkeeping (task 033a)')
        return d
    if op == 'status': out = st(); log('hw', 'shots', {'op': op}, out); return out
    if op != 'prune': raise HwError('shots status | shots prune keep=N')
    if keep is None or not re.fullmatch(r'\d{1,4}', str(keep)): raise HwError('shots prune keep=N (0..9999 shots to keep)')
    a0, _ = _resolve('ss_prune_keep'); s0 = st()
    with _Sent('shots prune'):
        poke(a0, struct.pack('<I', int(keep)).hex(), verify=False)
        end = _end(30)
        while time.time() < end:
            nap(0.5)
            if _u32(a0) == 0xFFFFFFFF: break
        else: raise HwError('shots prune: the console did not finish in 30 s (telem build? game thread running?)')
    s1 = st(); out = dict(s1, pruned=s1['ss_del'] - s0['ss_del'], keep=int(keep))
    log('hw', 'shots', {'op': 'prune', 'keep': keep}, out); return out


# ------------------------------------------------------------------------------------------------ player / core
def _f3(b, o): return [round(x, 6) for x in struct.unpack_from('<3f', b, o)]
OBJ_TYPES = {0: 'biped', 1: 'vehicle', 2: 'weapon', 3: 'equipment', 4: 'garbage', 5: 'projectile', 6: 'scenery'}


def _datum(table_ptr, h, size, what, t=None):
    """data array element of handle h (the retail RE notes 2d: header +0x20 s16 max, +0x34 data; datum +0 u16 salt): addr
    (t: the table address when already read)"""
    t = _u32(table_ptr) if t is None else t
    if not t: raise HwError('%s: no table at [0x%X] (not in a game)' % (what, table_ptr))
    hd = _peek(t + 0x20, 0x18); mx = struct.unpack_from('<h', hd, 0)[0]; data = struct.unpack_from('<I', hd, 0x14)[0]
    if not 0 <= (h & 0xFFFF) < mx: raise HwError('%s handle 0x%08X: index outside 0..%d' % (what, h, mx))
    return data + (h & 0xFFFF) * size


def _object(u, what='unit'):
    """object handle -> (object data address, type) with the salt check (object header table, 0xC per entry)"""
    e = _peek(_datum(OBJECTS, u, 0xC, what), 12)
    if struct.unpack_from('<H', e)[0] != u >> 16:
        raise HwError('%s 0x%08X: salt 0x%04X in the object table (stale handle: a load / respawn?)' % (what, u, struct.unpack_from('<H', e)[0]))
    return struct.unpack_from('<I', e, 8)[0], e[3]


def _player(cam=True):
    """local player 0 through the the retail RE notes 2d chain, salts checked: about 12 peeks (pause first for a still frame)"""
    pg, _, pa = struct.unpack('<3I', _peek(PLAYERS_G, 12))                 # players_globals, teams, players
    if not pg: raise HwError('no players globals [0x2FAD20] (not in a game)')
    b = _peek(pg, 0x2A); h = struct.unpack_from('<I', b, 4)[0]
    out = {'map': None, 'local_players': struct.unpack_from('<H', b, 0x24)[0], 'input_disabled': bool(b[0x29]),
           'chain': {'players_globals': hex(pg), 'player_handle': '0x%08X' % h}}
    if h == 0xFFFFFFFF: out['note'] = 'no local player 0 (handle -1)'; return out
    pl = _datum(PLAYERS, h, 0xD4, 'player', pa); d = _peek(pl, 0x38)
    salt, u = struct.unpack_from('<H', d)[0], struct.unpack_from('<I', d, 0x34)[0]
    out['chain'].update(player=hex(pl), salt_ok=salt == h >> 16, unit_handle='0x%08X' % u)
    if salt != h >> 16: raise HwError('player 0x%08X: salt 0x%04X at 0x%X (stale: a load?)' % (h, salt, pl))
    if u == 0xFFFFFFFF: out['note'] = 'player has no unit (dead / respawning)'; return out
    o, typ = _object(u); ob = _peek(o, 0x2A4)
    out['chain'].update(object=hex(o), object_type=OBJ_TYPES.get(typ, typ))
    vel = _f3(ob, 0x18); par = struct.unpack_from('<I', ob, 0xCC)[0]
    out.update(pos=_f3(ob, 0xC), vel=vel, speed=round(sum(x * x for x in vel) ** 0.5, 6), forward=_f3(ob, 0x24),
               up=_f3(ob, 0x30), aim=_f3(ob, 0x1EC), health=round(struct.unpack_from('<f', ob, 0x90)[0], 6),
               shield=round(struct.unpack_from('<f', ob, 0x94)[0], 6), dead=bool(ob[0xB6] & 4),
               seat=struct.unpack_from('<h', ob, 0x2A0)[0], parent=None)
    if par != 0xFFFFFFFF:                                                  # in a vehicle (object links +0xCC)
        po, pt = _object(par, 'parent')
        out['parent'] = {'handle': '0x%08X' % par, 'type': OBJ_TYPES.get(pt, pt), 'pos': _f3(_peek(po + 0xC, 12), 0)}
    c = _u32(PCONTROL)
    if c: out['yaw'], out['pitch'] = [round(x, 6) for x in struct.unpack('<2f', _peek(c + 0x1C, 8))]
    out['bsp'] = _u16(BSP)
    if cam: out['camera'] = _f3(_peek(CAMERA, 12), 0)
    return out


def player():
    """one call: chain (salt-checked), position, velocity (units / tick), forward, aim vector + yaw / pitch, health,
    shield, BSP, vehicle (parent), camera. The reads span a few ticks unless the game is paused."""
    need(); v = _in_game(); out = _player(); out['map'] = v['map']; out['ticks'] = v['ticks']
    log('hw', 'player', {}, out); return out


def slot_path(): return P('hw_core_slot.json')


def core_slot():
    """what hw.py last saved into the console's single core slot (None if unknown)"""
    try: return read_json(slot_path(), 0.5)
    except (OSError, ValueError): return None


def _core_request(addr, what, timeout=10):
    """poke a core request byte to 1 (in game only) and wait until the main loop consumes it (back to 0). Not
    consumed in time: written back to 0 (cancelled, so it cannot fire later) and an error"""
    if _u8(addr): raise HwError('%s: request byte 0x%X is already 1 (pending): not poking' % (what, addr))
    _room(timeout * TS + 5 * cmd_s(), what)            # poke (+ its read) + wait + last read + write-back (+ read)
    t0 = time.time(); undo = lambda: poke(addr, '00', verify=False)
    try:
        poke(addr, '01', verify=False); end = _end(timeout)
        while True:
            nap(0.5)
            if not _u8(addr): return round(time.time() - t0, 2)
            if time.time() > end: break
    except BaseException as e: _after_write(e, what, undo)
    r = undo()
    raise HwError('%s: byte 0x%X not consumed in %d s (paused in a menu? loading?): written back to 0 (old %s)' % (what, addr, timeout, r['old']))


def core_save():
    """save the game state into the console's ONE core slot d:\\core\\core.bin (overwrites anyone's scene): in game
    only; waits for the request byte to clear, checks the file (size) and records map / build / position in
    ../agent/hw_core_slot.json. Archive it on the PC with `get core\\core.bin`."""
    need(); v = _in_game()
    try: p = _player(cam=False)
    except HwError as e: p = {'error': str(e)[:120]}
    sec = _core_request(CORE_SAVE, 'core_save')
    with _Sent('core_save (consumed)'):
        ents = {e[0].lower(): e for e in _ls('core', missing_ok=True)}
        size = int(ents['core.bin'][1]) if 'core.bin' in ents else None
        dif = _difficulty()
    out = {'saved': size == CORE_SIZE, 'seconds': sec, 'file': 'd:\\' + CORE_FILE, 'size': size, 'map': v['map'], 'build': v['build'],
           'difficulty': dif, 'pos': p.get('pos'), 'yaw': p.get('yaw'), 'pitch': p.get('pitch'), 'owner': OWNER, 't': iso(time.time())}
    if size != CORE_SIZE: raise HwError('core_save consumed but d:\\core\\core.bin is %s, not 0x%X B (D: not writable?)' % (size, CORE_SIZE))
    try:
        if DRY is None:
            with open(slot_path(), 'w') as f: json.dump(out, f, indent=1)
    except OSError as e: out['note'] = 'slot record not written: %s' % e
    log('hw', 'core_save', {}, out); return out


def core_load(expect=None, tol=0.01):
    """load d:\\core\\core.bin (in game; a core of another map is skipped by the game), then read the player back:
    position before / after, and the distance to expect (x,y,z; default the slot record's position for this map).
    expect given and missed by more than tol: an error."""
    need(); v = _in_game(); slot = core_slot() or {}; notes = []
    if slot.get('map') and slot['map'] != v['map']:
        notes.append('the slot record says %s was saved last (in %s): the game skips a core of another map' % (slot['map'], slot.get('t')))
    if expect is not None:
        ex = [float(x) for x in str(expect).split(',')] if not isinstance(expect, (list, tuple)) else list(expect)
        if len(ex) != 3: raise HwError('expect=X,Y,Z')
    else: ex = slot.get('pos') if slot.get('map') == v['map'] else None
    before = _player(cam=False); sec = _core_request(CORE_LOAD, 'core_load')
    with _Sent('core_load (consumed)'): after = _player(cam=False)
    dist = lambda a, b: round(sum((x - y) ** 2 for x, y in zip(a, b)) ** 0.5, 6) if a and b else None
    out = {'loaded': True, 'seconds': sec, 'map': v['map'], 'before': {k: before.get(k) for k in ('pos', 'yaw', 'pitch')},
           'after': {k: after.get(k) for k in ('pos', 'yaw', 'pitch', 'health', 'shield')}, 'moved': dist(before.get('pos'), after.get('pos')),
           'expect': ex, 'error_to_expect': dist(ex, after.get('pos')), 'slot': slot or None, 'notes': notes}
    log('hw', 'core_load', {'expect': expect, 'tol': tol}, out)
    if expect is not None and (out['error_to_expect'] is None or out['error_to_expect'] > float(tol)):
        raise HwError('core_load done, but the player is at %s: %s from the expected %s (tol %g; before %s)'
                      % (after.get('pos'), out['error_to_expect'], ex, float(tol), before.get('pos')))
    return out


# ------------------------------------------------------------------------------------------------ console files
def proj():
    """the PC folder the agent resolves local= paths against (Halo720Project, the parent of agent/), as the VM sees it"""
    return os.path.dirname(os.path.abspath(AG))


def modrel():
    """this checkout relative to proj() ('mod', 'HaloCeHD', ...): a local= path written as mod/... means this checkout.
    Computed per call (tests and HW_AGENT_DIR move proj()); 'mod' when the checkout is not inside proj()."""
    try: r = os.path.relpath(data_dir(), proj()).replace('\\', '/')       # #111: data_dir(), not MOD: a ref job's worktree is deleted after the job, so mod/... means the mirror
    except ValueError: r = '..'                                        # another drive
    if r == '.' or r.startswith('../') or r == '..' or os.path.isabs(r):
        global _MODREL_WARNED
        if not _MODREL_WARNED:
            _MODREL_WARNED = True; sys.stderr.write("hw: checkout outside the project; assuming the agent's folder is mod/\n")
        return 'mod'
    return r
_MODREL_WARNED = False


def _cname(name):
    """console path: relative to D:\\ (the game folder) or an absolute NT path; '/' -> '\\'"""
    n = str(name).replace('/', '\\')
    if n[:3].lower() == 'd:\\': n = n[3:]
    if not n.strip('\\') or '..' in n.split('\\'): raise HwError('console path %r' % name)
    return n


def _ls(path='', missing_ok=False):
    try: r = agent('dir', 30, retries=2, path=path, all=True)
    except HwError as e:
        if isinstance(e, (NotSent, Unknown, ConsoleDown, Pending)): raise           # (task 014: a budget stop is not "no such folder")
        if missing_ok and 'no reply' not in str(e): return []
        raise
    st = int(str(r.get('status') or 0), 0)
    if st & 0x80000000 and st != 0x80000006:                     # NTSTATUS error (0x80000006: no more files = fine)
        if missing_ok: return []
        raise HwError('ls %s: status 0x%08X (no such folder?)' % (path, st))
    return [e for e in r.get('entries') or [] if len(e) == 3]


def ls_digest(ents):
    """#253: (count, sha1) of a listing: the sorted `name TAB size TAB f|d` lines. Two listings of one folder compare by this, whatever order the console sent"""
    return len(ents), hashlib.sha1('\n'.join(sorted('\t'.join(map(str, e)) for e in ents)).encode('latin-1', 'replace')).hexdigest()


def ls(path='', strict=False):
    """listing of D:\\<path> (or an absolute NT path): [name, size, f|d]. #517: the console pages ('Z' with a skip count), so the whole folder comes back; 'count' + 'sha1' (ls_digest) compare two folders.
    `complete` is always true now (`maybe_truncated` stays false for the old readers; `strict` is accepted and does nothing)."""
    need(); p = _cname(path) if path else ''; ents = _ls(p); cnt, sha = ls_digest(ents)
    out = {'path': 'D:\\' + p if not p.startswith('\\') else p, 'entries': ents, 'count': cnt, 'sha1': sha, 'maybe_truncated': False, 'complete': True}
    log('hw', 'ls', {'path': path}, out)
    return out


def _local(rel):
    """local= of the agent (relative to proj(), forward slashes) and its path here"""
    rel = str(rel).replace('\\', '/')
    if os.path.isabs(rel) or rel.startswith('/') or any(p == '..' or ':' in p for p in rel.split('/')): raise HwError('local=%s: a path relative to %s (e.g. mod/telemetry/x.bin)' % (rel, proj()))
    if rel == 'mod' or rel.startswith('mod/'): rel = modrel() + rel[3:]     # mod/ = this checkout, whatever its folder name
    else: rel = modrel() + '/' + (rel if rel.lower() == 'telemetry' or rel.lower().startswith('telemetry/') else 'telemetry/' + rel)    # #462: any other relative path is under this checkout's telemetry/ (gitignored), never the project root or a dirty checkout
    here = os.path.join(proj(), *rel.split('/'))
    if not os.path.realpath(here).startswith(os.path.realpath(proj()) + os.sep):    # also a symlink out of proj()
        raise HwError('local=%s: resolves outside %s' % (rel, proj()))
    return rel, here


def get(name, local=None, overwrite=False):
    """console file -> PC (agent `get`: 1 KB 'G' reads, any size). Default local: mod/screenshots/<file> for
    screenshots, else mod/telemetry/console/<file> (both git-ignored). core\\core.bin also writes <local>.json
    (the slot record + build). crash.log / debug.log also archive all CRC-valid slots, newest first,
    as telemetry/crash_<time>.txt / debug_<time>.txt. Wait = 15 s + size / GET_KBS (a shot: no listing, its size is checked against its own BMP header; other files: size from a listing first)."""
    need(); n = _cname(name); base = n.split('\\')[-1]
    if local is None: local = ('mod/screenshots/' if n.lower().startswith('screenshots\\') else 'mod/telemetry/console/') + base
    rel, here = _local(local)
    is_shot = n.lower().startswith('screenshots\\') and base.lower().endswith('.bmp')          # task #60: stored as PNG beside the name
    png_here = os.path.splitext(here)[0] + '.png'
    if (os.path.exists(here) or (is_shot and os.path.exists(png_here))) and not overwrite: raise HwError('%s exists: overwrite=true or another local=' % here)
    size = None
    if not n.startswith('\\') and not is_shot:        # #530: a shot is not listed first: its size is checked against its own BMP header below
        parent = n.rsplit('\\', 1)[0] if '\\' in n else ''
        ents = _ls(parent, missing_ok=True); hit = [e for e in ents if e[0].lower() == base.lower()]
        if hit: size = int(hit[0][1])
        elif ents and sum(len(e[0]) + len(e[1]) + 4 for e in ents) < 900:
            raise HwError('%s not on the console (ls %s: %s)' % (n, parent or '.', [e[0] for e in ents][:20]))
    wait = 15 + (size if size is not None else 4 << 20) / 1024.0 / GET_KBS
    r = agent('get', wait, io_s=(size if size is not None else 4 << 20) / 1048576.0 * MOUNT_S_PER_MB, name=n, local=rel, limit=wait * TS)   # #402: the agent stops reading before this call gives up (else it keeps downloading for its default 600 s and the next command meets 'agent busy')
    if size is not None and r.get('bytes') != size: raise HwError('get %s: %s bytes, the listing said %d' % (n, r.get('bytes'), size))
    if is_shot and DRY is None and size is None and os.path.isfile(here):      # #530: the console writes 'BM' + u32 size at +2 (54 + w*h*4): the file must be exactly that long
        with open(here, 'rb') as f: hd = f.read(6)
        want = struct.unpack_from('<I', hd, 2)[0] if len(hd) == 6 and hd[:2] == b'BM' else None
        if want is None or r.get('bytes') != want or os.path.getsize(here) != want:
            have = os.path.getsize(here)
            try: os.remove(here)
            except OSError: pass
            raise HwError('get %s: %s bytes transferred, %d on disk, the BMP header says %s (short transfer: nothing kept)' % (n, r.get('bytes'), have, want))
    out = {'name': n, 'local': here, 'bytes': r.get('bytes'), 'seconds': r.get('seconds'),
           'kb_s': round(r.get('bytes', 0) / 1024.0 / max(r.get('seconds') or 0.01, 0.01))}
    if is_shot and DRY is None and os.path.isfile(here):             # lossless PNG, stdlib; an unreadable BMP stays as it is. 'bytes' stays the transfer size
        import pngio
        out['local'], png_bytes = pngio.shot_to_png(here)
        if png_bytes: out['png_bytes'] = png_bytes
    if n.lower() == CORE_FILE and DRY is None:
        meta = {'file': 'd:\\' + CORE_FILE, 'fetched': iso(time.time()), 'by': OWNER, 'build_now': (status().get('pong') or {}).get('build'),
                'slot_record': core_slot(), 'note': 'single console slot: valid for the slot record only if nobody saved since'}
        try:
            with open(here + '.json', 'w') as f: json.dump(meta, f, indent=1)
            out['meta'] = here + '.json'
        except OSError as e: out['meta_error'] = str(e)
    if base.lower() in ('crash.log', 'debug.log') and DRY is None:
        from crashlog import save_reports
        with open(here, 'rb') as f:
            out['reports'] = save_reports(f.read(), os.path.join(data_dir(), 'telemetry'))
    log('hw', 'get', {'name': name, 'local': rel}, out); return out


def put(local, name, overwrite=False):
    """PC file -> D:\\<name> (agent `upload`: CRC-checked, any size). name: [A-Za-z0-9_.-]{1,47}, no folder (so not
    d:\\core\\core.bin: the console's upload accepts no '\\'); .xbe refused (ensure_build deploys). Refuses
    to replace a listed file unless overwrite. Wait = 15 s + size / PUT_KBS.
    #417: halo_hd.ini (and only that .ini: the game reads it at a fixed size with a crc, src/fsx.c fx_ini_load, so a stray ini is refused) may be put back,
    e.g. the file a test changed: the console's current one is first fetched to mod/telemetry/console/halo_hd.ini.bak_<time> (reported as `backup`),
    and the put is refused when that copy cannot be made."""
    need()
    if not NAME_OK.fullmatch(str(name)): raise HwError('put: name %r: [A-Za-z0-9_.-]{1,47}, no folders (the console\'s rule)' % name)
    low = str(name).lower()
    if low.endswith('.xbe') or (low.endswith('.ini') and low != INI_NAME): raise HwError('put: %s: .xbe / .ini are deploy files (ensure_build); only %s may be put (backup first, #417)' % (name, INI_NAME))
    here = os.path.abspath(local); root = proj()
    if os.path.commonpath([here, root]) != root: raise HwError('put: %s is outside %s (the agent reads only from there)' % (here, root))
    if not os.path.isfile(here): raise HwError('put: no file %s' % here)
    size = os.path.getsize(here); rel = os.path.relpath(here, root).replace(os.sep, '/')
    if low == INI_NAME and size != INI_SIZE: raise HwError('put: %s must be exactly %d B (FX_INI_SIZE, src/fsx.c: fx_ini_load resets the settings to defaults on another size); %s is %d B' % (name, INI_SIZE, here, size))
    if not overwrite and any(e[0].lower() == str(name).lower() for e in _ls('', missing_ok=True)):
        raise HwError('put: D:\\%s exists on the console: overwrite=true' % name)
    backup = None
    if low == INI_NAME and any(e[0].lower() == low for e in _ls('', missing_ok=True)):         # #417: the console's ini is kept before it is replaced
        backup = 'mod/telemetry/console/%s.bak_%s' % (INI_NAME, time.strftime('%Y%m%d_%H%M%S'))
        try: get(name, local=backup)
        except HwError as e: raise HwError('put: %s not replaced: its backup could not be fetched first (%s)' % (name, str(e)[:160]))
        if not os.path.isfile(_local(backup)[1]) or os.path.getsize(_local(backup)[1]) == 0: raise HwError('put: %s not replaced: its backup %s is empty or missing' % (name, backup))
    r = agent('upload', 15 + size / 1024.0 / PUT_KBS, io_s=size / 1048576.0 * MOUNT_S_PER_MB, local=rel, name=name)
    out = {'name': 'D:\\' + name, 'local': here, 'bytes': r.get('bytes'), 'crc32': r.get('crc32'), 'seconds': r.get('seconds'), 'kb_s': r.get('kb_s')}
    if backup: out['backup'] = backup
    log('hw', 'put', {'local': rel, 'name': name}, out); return out


# ------------------------------------------------------------------------------------------------ scenes (task 014)
# A scene = a core.bin kept as D:\scene_<name>.bin (the D: root, so put / get / ls reach it). The console op "F" copies
# between it and the single core slot (temp file + exact size + rename: the slot is the old file or the new one).
SCENE_STATUS = {1: 'bad request (mode / name)', 2: 'console busy (a core request byte is pending)',
                3: 'source not found / unreadable', 4: 'source is not exactly 0x%X B' % CORE_SIZE,
                5: 'cannot create the temp file', 6: 'read / write / flush error', 7: 'rename failed', 8: 'console out of memory'}


def _scene_name(name):
    if not SCENE_OK.fullmatch(str(name)): raise HwError('scene name %r: [A-Za-z0-9_-]{1,32}' % (name,))
    return str(name)


def scene_file(name): return 'scene_%s.bin' % _scene_name(name)


def scenes_path(): return P('hw_scenes.json')


def _scenes():
    """what hw.py's scene-save recorded per scene (map, build, difficulty, position): {name: record}"""
    try: d = read_json(scenes_path(), 0.5)
    except (OSError, ValueError): return {}
    return d if isinstance(d, dict) else {}


def _scenes_set(name, rec):
    if DRY is not None: return
    d = _scenes()
    if rec is None: d.pop(name, None)
    else: d[name] = rec
    try:
        with open(scenes_path(), 'w') as f: json.dump(d, f, indent=1)
    except OSError as e: print('hw.py: scene record not written: %s' % e, file=sys.stderr)


def _slot_put(rec):
    """what the core slot holds now, as far as hw.py knows (core-load takes its default expectation from it)"""
    if DRY is not None: return
    try:
        with open(slot_path(), 'w') as f: json.dump(rec, f, indent=1)
    except OSError as e: print('hw.py: slot record not written: %s' % e, file=sys.stderr)


def _root_ls():
    ents = _ls('', missing_ok=True)
    return ents, sum(len(e[0]) + len(e[1]) + 4 for e in ents) > 900


def _scene_size(ents, name):
    hit = [e for e in ents if e[0].lower() == scene_file(name).lower()]
    return int(hit[0][1]) if hit else None


def _scene_copy(op, name):
    """the console copy (agent scene_copy), sent ONCE. Returns the reply (status 0); a refusal is an HwError that says what
    changed; no reply is Unknown (the copy is atomic: the slot / scene is the old file or the new one)"""
    t0 = time.time(); r = agent('scene_copy', COPY_WAIT, op=op, name=name)
    if not r.get('reply'):
        raise Unknown('scene_copy %s %s: sent, the console did not answer in time: outcome unknown (the copy is atomic: the %s is '
                      'either the old file or the complete new one). Check `scene-ls` and `ls core`, then re-run if needed'
                      % (op, name, 'core slot' if op == 'load' else 'scene file'))
    st, via = int(r.get('status', -1)), int(r.get('via') or 0)
    r['seconds'] = round(time.time() - t0, 2)
    if st:
        what = SCENE_STATUS.get(st, 'status %d' % st)
        if st == 7 and via:
            what += ': the old destination was deleted and the temp file kept (%s); ' % ('d:\\core\\core.tmp' if op == 'load' else 'D:\\scene_%s.tmp' % name) + \
                    'it holds the complete data: rename it by hand or re-run'
        else: what += ': nothing was changed'
        raise HwError('scene_copy %s %s refused by the console: %s (value 0x%X)' % (op, name, what, int(r.get('value') or 0) & 0xFFFFFFFF))
    return r


def scene_ls():
    """the scenes on the console (D:\\scene_*.bin: size, valid = exactly 0x345000 B), leftover temp files, the PC-side records"""
    need(); ents, trunc = _root_ls(); rec = _scenes(); sc = []
    for e in ents:
        m = re.fullmatch(r'scene_([A-Za-z0-9_-]{1,32})\.bin', e[0], re.I)
        if m: sc.append({'name': m.group(1), 'file': 'D:\\' + e[0], 'size': int(e[1]), 'valid': int(e[1]) == CORE_SIZE, 'record': rec.get(m.group(1))})
    left = [e[0] for e in ents if re.fullmatch(r'scene_.*\.tmp', e[0], re.I)] + ['core\\' + e[0] for e in _ls('core', missing_ok=True) if e[0].lower() == 'core.tmp']
    out = {'scenes': sc, 'leftover_temp': left, 'maybe_truncated': trunc, 'records_without_file': sorted(set(rec) - {x['name'] for x in sc})}
    log('hw', 'scene_ls', {}, out); return out


def scene_put(name, local=None, overwrite=False):
    """PC file -> D:\\scene_<name>.bin (the existing put: CRC-checked). local= is relative to the agent's root like get
    (default mod/telemetry/scenes/<name>.bin); the file must be exactly 0x345000 B. Not atomic: a failed upload leaves a short
    file that scene-load refuses. A PC-side record of that scene name (from scene-save) is dropped: the content changed."""
    need(); n = _scene_name(name); rel, here = _local(local or '%s/%s.bin' % (SCENE_LOCAL, n))
    if not os.path.isfile(here): raise HwError('scene-put: no file %s' % here)
    size = os.path.getsize(here)
    if size != CORE_SIZE: raise HwError('scene-put: %s is %d B; a scene (a core.bin) is exactly %d (0x%X)' % (here, size, CORE_SIZE, CORE_SIZE))
    try: r = put(here, scene_file(n), overwrite)
    except Unknown: _scenes_set(n, None); raise
    except HwError as e:
        if str(e).startswith('upload:'): _scenes_set(n, None)
        raise
    _scenes_set(n, None); r['scene'] = n; log('hw', 'scene_put', {'name': n, 'local': rel}, r); return r


def scene_get(name, local=None, overwrite=False):
    """archive a scene to the PC (get; default mod/telemetry/scenes/<name>.bin) + <local>.json with the scene-save record, if any.
    Its own call: 3.3 MB needs ~85 s at the planning rate."""
    need(); n = _scene_name(name); local = local or '%s/%s.bin' % (SCENE_LOCAL, n)
    r = get(scene_file(n), local, overwrite); rec = _scenes().get(n); r['scene'] = n; r['valid'] = r.get('bytes') == CORE_SIZE
    if DRY is None:
        try:
            with open(r['local'] + '.json', 'w') as f:
                json.dump({'scene': n, 'record': rec, 'fetched': iso(time.time()), 'by': OWNER, 'bytes': r.get('bytes')}, f, indent=1)
            r['meta'] = r['local'] + '.json'
        except OSError as e: r['meta_error'] = str(e)
    log('hw', 'scene_get', {'name': n, 'local': local}, r); return r


def deathless_path(): return P('hw_deathless.json')


def set_deathless(on=True):
    """task 164: DEATHLESS (u8) = 01 / back to the value it had before the first set. The first set records the old byte in
    agent/hw_deathless.json (owner, session, map); lease release puts it back (_deathless_handback), so the setting does not
    outlive the job that wanted it. A relaunch / deploy clears the console's copy anyway (the release write is then a no-op)."""
    need()
    try: rec = read_json(deathless_path(), 0.3)
    except (OSError, ValueError): rec = {}
    if on:
        was = rec.get('was') if rec.get('on') else '%02x' % _u8(DEATHLESS)
        p = poke(DEATHLESS, '01', resend=True)
        try:
            with open(deathless_path(), 'w') as f: json.dump({'on': True, 'was': was, 'owner': OWNER, 'sid': sid(TOKEN), 't': iso(time.time())}, f)
        except OSError: pass
        return {'on': True, 'was': was, 'old': p['old']}
    was = rec.get('was') or '00'
    poke(DEATHLESS, was, resend=True)
    try:
        with open(deathless_path(), 'w') as f: json.dump({'on': False, 'restored': was, 'by': OWNER, 't': iso(time.time())}, f)
    except OSError: pass
    return {'on': False, 'restored': was}


def _deathless_handback():
    """lease release / takeover: a deathless flag set by scene-load goes back to its old value. Quiet when nothing was
    set or the console is not heard (a relaunch cleared it; the record stays for the next release)."""
    if DRY is not None: return None
    try: rec = read_json(deathless_path(), 0.3)
    except (OSError, ValueError): return None
    if not rec.get('on'): return None
    try:
        v = _snap()
        if not v['agent_ok'] or v['screen'] == 'offline': return {'skipped': 'console not heard'}
        if v.get('screen') == 'game':                                   # owner 11-17 11:23: a released job left a live battle and the
            return {'kept': 'in a level (%s): deathless stays on until a relaunch / the menu' % v.get('map')}   # player died in a loop
        return set_deathless(False)
    except HwError as e: return {'error': str(e)[:160]}


LOAD_SETTLE_S = 6                                  # #480: real s after a level load before the core-load: `to_game ;; wait-map ;; sleep 6` is the working recipe (job 409-hwD died without the 6 s)


ZOOM_BUTTON, ZOOM_PRESS_MAX = 'R3', 6          # #558: the in-game zoom press (Halo CE default pad: right stick click; read back after every press, so a remapped pad is reported, not assumed)


def _weapon_state(local=0):
    """#558: the held weapon and its zoom level of local player `local`, read only (about 6 peeks). The RE ledger chains: unit handle = dword at [PCONTROL] + 0x10 + 0x40 * local,
    zoom = s16 at +0x24 of that entry (-1 = not zoomed), unit object +0x2A2 = held slot (s16, -1 none), +0x2A8 + 4 * slot = weapon object handle, weapon object dword +0 = the weapon's tag id.
    Returns {'weapon': tag id or None, 'slot': s16, 'zoom': s16} (weapon None when no unit or empty hand; slot / zoom None when there is no unit)."""
    c = _u32(PCONTROL)
    if not c: raise HwError('weapon state: no player control globals [0x%X] (not in a game)' % PCONTROL)
    e = _peek(c + 0x10 + 0x40 * int(local), 0x28); u, zoom = struct.unpack_from('<I', e)[0], struct.unpack_from('<h', e, 0x24)[0]
    if u == 0xFFFFFFFF: return {'weapon': None, 'slot': None, 'zoom': None}
    o, _ = _object(u); ub = _peek(o + 0x2A2, 0x2A8 + 16 - 0x2A2); slot = struct.unpack_from('<h', ub)[0]
    if not 0 <= slot < 4: return {'weapon': None, 'slot': slot, 'zoom': zoom}
    wh = struct.unpack_from('<I', ub, 6 + 4 * slot)[0]
    if wh == 0xFFFFFFFF: return {'weapon': None, 'slot': slot, 'zoom': zoom}
    wo, _ = _object(wh, 'weapon')
    return {'weapon': _u32(wo), 'slot': slot, 'zoom': zoom}


def _restore_zoom(want, now):
    """#558: step the zoom from `now` to `want` with the in-game zoom button (one press, then read back; the level cycles -1, 0 .. count-1, -1; a held-zoom weapon or a
    remapped pad leaves it unchanged = stop and report). Returns {'zoom': level read last, 'presses': n, 'ok': bool, 'state': the last weapon state}"""
    n = 0
    while now['zoom'] != want and n < ZOOM_PRESS_MAX:
        press(ZOOM_BUTTON, 3, 6); n += 1; before = now['zoom']; now = _weapon_state()
        if now['zoom'] == before: break
    return {'zoom': now['zoom'], 'presses': n, 'ok': now['zoom'] == want, 'state': now}


def scene_prepare(name, sc=None, paused_load=False, current_state=None, via='auto', deathless=True):
    """Prepare a job's saved scene from any screen/map, retrying one confirmed core-load failure.
    Prefer agent/hw_scenes.json's map/difficulty/pose; sc supplies legacy sweep defaults.
    Return actual map/core load count as well as the load result (for relaunch budgets).
    Unknown outcomes and setup/file errors must propagate without a retry.
    task 164: to_game via=auto (the real menus from the ui map / title: no attract timer left armed), the player deathless
    (scene_load; restored on lease release), and each step (to_game, scene-load) carries its own deadline in job mode."""
    name = _scene_name(name); sc = sc or {}; rec = _scenes().get(name) or {}
    m = rec.get('map') or sc.get('map'); d = rec.get('difficulty', sc.get('difficulty'))
    if not m: raise HwError('scene %s: no map in agent/hw_scenes.json nor in the scenes file' % name)
    if d is None: raise HwError('scene %s: no difficulty in agent/hw_scenes.json nor in the scenes file (load each scene at ITS difficulty)' % name)
    dname = DIFFS[d] if isinstance(d, int) and 0 <= d < 4 else (d or 'normal')
    st = current_state if current_state is not None else state(False)
    loads = 0; t0 = time.time(); fromscr = st.get('screen')
    if st.get('screen') != 'game' or st.get('map') != m:
        to_game(m, dname, via=via); loads += 1; time.sleep(LOAD_SETTLE_S)
    for attempt in range(2):
        if paused_load: pause()
        loads += 1
        try:
            r = scene_load(name, expect=sc.get('expect') or rec.get('pos'), tol=sc.get('tol', 0.05), deathless=deathless)
            if loads > 1 or fromscr != 'game': _load_wall_note('scene', m, 'menu' if fromscr == 'menu' else 'pc', time.time() - t0)   # #480
            return {'map': m, 'difficulty': dname, 'load': r, 'loads': loads}
        except CoreLoadFailed:
            if attempt: raise
            # The map can still match after a broken core-load; force a real reload (inside the level: a PC load_map).
            to_game(m, dname, fresh=True, via=via); loads += 1; time.sleep(3)


LEVEL_WAIT_S = 90                                  # #328: scene-load waits this long (console s) for a level that is still loading


def scene_load(name, expect=None, tol=0.01, deathless=True):
    """copy D:\\scene_<name>.bin into the core slot (console op: temp + size + rename), then core-load it (in game only).
    deathless (task 164, default): the player takes no damage after the load (DEATHLESS = 01; the previous value is
    restored on lease release), so no job can forget it. In job mode the step carries its own deadline.
    expect defaults to the position scene-save recorded for the scene; a record of another map refuses (nothing sent): the
    game would skip the core silently. A saved mid-motion pose may differ by < 2 units:
    warn and re-record that pose, while rejecting larger offsets and wrong maps."""
    need(); n = _scene_name(name); fn = scene_file(n); notes = []
    room = cmd_s(COPY_WAIT) + 10 * TS + (8 if deathless else 5) * cmd_s()            # the copy + core-load (+ deathless) after the checks
    dn = _step_deadline(room + 6 * cmd_s() + LEVEL_WAIT_S * TS, 'scene-load')         # + the checks before it (state, request bytes, listing) + the wait for the level
    if dn: notes.append(dn)
    st = status()
    if _view(st, st, True)['screen'] != 'game':                                       # #328: right after to_game the level is still loading: the copy got no answer in 30 s; wait for it (passive)
        try: w = wait_map(LEVEL_WAIT_S)
        except HwError as e: raise HwError('scene-load: not in game: %s' % e) from e
        notes.append('waited %.1f s for the level (%s)' % (w['waited_s'], w['map']))
    v = _in_game(); rec = _scenes().get(n)
    if rec and rec.get('map') and rec['map'] != v['map']:
        raise HwError('scene-load: %s was saved in %s but the game is in %s: the game skips a core of another map silently; to_game %s first'
                      % (n, rec['map'], v['map'], rec['map']))
    if expect is None and rec and rec.get('pos') and rec.get('map') == v['map']:
        expect = rec['pos']; notes.append('expect = the position scene-save recorded for %s' % n)
    if _u8(CORE_SAVE) or _u8(CORE_LOAD): raise HwError('scene-load: a core request byte is pending (0x%X / 0x%X): not sending' % (CORE_SAVE, CORE_LOAD))
    ents, trunc = _root_ls(); size = _scene_size(ents, n)
    if size is None and not trunc: raise HwError('scene-load: D:\\%s is not on the console (scene-put %s first)' % (fn, n))
    if size is not None and size != CORE_SIZE: raise HwError('scene-load: D:\\%s is %d B, not 0x%X: refusing (a failed upload?)' % (fn, size, CORE_SIZE))
    _room(room, 'scene-load (the copy + the core-load after it%s)' % (' + deathless' if deathless else ''))
    dl = set_deathless(True) if deathless else None       # owner 11-17 10:49: BEFORE the load, so a failed load never leaves the player unprotected (release restores it)
    try: cp = _scene_copy('load', n)
    except Unknown:
        _slot_put({'state': 'unknown', 'note': 'scene-load %s: the copy outcome is unknown' % n, 'owner': OWNER, 't': iso(time.time())}); raise
    except HwError as e:
        if 'old destination was deleted' in str(e): _slot_put({'state': 'unknown', 'note': 'scene-load %s: slot file deleted, temp kept' % n, 'owner': OWNER, 't': iso(time.time())})
        raise
    _slot_put({'scene': n, 'map': None, 'pos': None, 'owner': OWNER, 't': iso(time.time()), 'note': 'the slot holds scene %s (position not verified)' % n})
    with _Sent('scene-load (scene %s copied into the core slot, core_load not done)' % n):
        try:
            # Keep core_load's public strict tolerance unchanged. Scene records are
            # sampled before core-save completes, so allow only bounded pose drift.
            L = core_load(expect, 2.0)
            after_map = _in_game()['map']
            if after_map != v['map']:
                raise HwError('scene-load: wrong map after core-load: %s, expected %s' % (after_map, v['map']))
            offset = L.get('error_to_expect')
            if expect is not None and (offset is None or not 0 <= offset < 2.0):
                raise HwError('scene-load: position offset %s must be < 2 units' % offset)
        except (NotSent, Unknown, ConsoleDown, Pending): raise
        except HwError as e: raise CoreLoadFailed('scene %s IS in the core slot (copy ok), but core-load failed: %s' % (n, e)) from e
    verified = expect is not None
    if verified and offset > float(tol):
        a = L['after']
        warning = 'scene %s: saved pose differs by %.6g units (tol %g); accepting and re-recording loaded pose %s' % (n, offset, float(tol), a.get('pos'))
        notes.append(warning); print('hw.py: WARNING: ' + warning, file=sys.stderr)
        _scenes_set(n, dict(rec or {}, map=after_map, build=v['build'],
                           **{k: a.get(k) for k in ('pos', 'yaw', 'pitch')}))
    if verified:
        a = L['after']; _slot_put({'scene': n, 'map': v['map'], 'build': v['build'], 'pos': a.get('pos'), 'yaw': a.get('yaw'), 'pitch': a.get('pitch'),
                                   'owner': OWNER, 't': iso(time.time()), 'note': 'the slot holds scene %s (position verified)' % n})
    if rec and rec.get('paused') is not None:                                      # #531: report (never fail) when the loaded game is not in the state the scene was saved in
        try:
            now = bool(_snap().get('paused'))
            if now != rec['paused']: notes.append('scene %s was saved %s but the game is %s after the load' % (n, 'paused' if rec['paused'] else 'running', 'paused' if now else 'running'))
        except HwError as e: notes.append('paused state not checked: %s' % str(e)[:80])
    w = None
    if rec and rec.get('zoom') is not None:                                        # #558: the held weapon and its zoom (an older scene has no keys: not checked)
        try:
            now = _weapon_state(); same = (rec.get('weapon'), rec.get('slot')) == (now['weapon'], now['slot'])
            w = {'saved': {k: rec.get(k) for k in ('weapon', 'slot', 'zoom')}, 'now': now, 'match': same and now['zoom'] == rec['zoom']}
            if not same: notes.append('scene %s: weapon saved id %s slot %s, now id %s slot %s (not restored: no safe weapon switch)' % (n, rec.get('weapon'), rec.get('slot'), now['weapon'], now['slot']))
            elif now['zoom'] != rec['zoom']:
                notes.append('scene %s: zoom saved %s, now %s' % (n, rec['zoom'], now['zoom']))
                if bool(_snap().get('paused')): notes.append('zoom not restored: the game is paused (the zoom press needs running ticks)')
                else:
                    z = _restore_zoom(rec['zoom'], now); w['now'] = z.pop('state'); w['zoom_restore'] = z; w['match'] = z['ok']
                    notes.append('zoom restored to %s with %d press(es)' % (rec['zoom'], z['presses']) if z['ok'] else
                                 'zoom NOT restored: level %s after %d press(es) of %s (wanted %s)' % (z['zoom'], z['presses'], ZOOM_BUTTON, rec['zoom']))
        except HwError as e: w = {'error': str(e)[:120]}; notes.append('weapon / zoom not checked: %s' % str(e)[:80])
    out = dict(L, scene=n, file='D:\\' + fn, copy={'seconds': cp['seconds'], 'bytes': cp.get('value'), 'via': cp.get('via')}, verified=verified)
    if deathless: out['deathless'] = set_deathless(True)   # again after the load: the core may carry the old byte
    if w is not None: out['weapon'] = w
    out['notes'] = list(out.get('notes') or []) + notes
    log('hw', 'scene_load', {'name': n, 'expect': expect}, out); return out


def scene_save(name, overwrite=False, from_slot=False):
    """core-save, then the console op copies the slot to D:\\scene_<name>.bin (temp + size + rename), then a listing check
    (in game only). An existing scene is refused unless overwrite=true. Records map / build / difficulty / position in
    ../agent/hw_scenes.json. Archive it with scene-get (its own call).
    from_slot=true: no core-save, copy the slot as it is (two calls: `core-save`, then this; the whole sequence needs more than
    --budget max 160 s on a slow console). Its record is the slot record (hw_core_slot.json)."""
    need(); n = _scene_name(name); fn = scene_file(n); v = _in_game()
    ents, trunc = _root_ls(); size = _scene_size(ents, n)
    if not overwrite and (size is not None or trunc):
        raise HwError('scene-save: D:\\%s %s: overwrite=true to replace it (atomically)' % (fn, 'exists (%d B)' % size if size is not None else 'cannot be ruled out (the D:\\ listing is truncated)'))
    if _u8(CORE_SAVE) or _u8(CORE_LOAD): raise HwError('scene-save: a core request byte is pending (0x%X / 0x%X): not sending' % (CORE_SAVE, CORE_LOAD))
    if from_slot:
        _room(cmd_s(COPY_WAIT) + 3 * cmd_s(), 'scene-save from_slot (the copy + the check)'); c = core_slot() or {}
    else:
        try: _room(cmd_s(10) * 4 + 10 * TS + 5 * cmd_s() + cmd_s(COPY_WAIT) + cmd_s(), 'scene-save (core-save + the copy + the check)')
        except NotSent as e: raise NotSent('%s; split it: `core-save`, then `scene-save %s from_slot=true` (separate calls)' % (e, n)) from e
        c = core_save()                                                       # (its own checks and slot record)
    with _Sent('scene-save (%s; the copy was not confirmed)' % ('copy of the slot' if from_slot else 'core slot saved')):
        try: cp = _scene_copy('save', n)
        except (NotSent, Unknown, ConsoleDown, Pending): raise
        except HwError as e: raise HwError('core-save ok (the core slot holds the new scene), but the copy to D:\\%s failed: %s' % (fn, e)) from e
        ents2, trunc2 = _root_ls(); size2 = _scene_size(ents2, n)
        if size2 != CORE_SIZE and not (size2 is None and trunc2):
            raise HwError('scene-save: the console reported the copy done, but D:\\%s is %s in the listing (want 0x%X B)' % (fn, 'missing' if size2 is None else '%d B' % size2, CORE_SIZE))
    rec = {k: c.get(k) for k in ('map', 'build', 'difficulty', 'pos', 'yaw', 'pitch')}; rec.update(owner=OWNER, t=iso(time.time()))
    rec['paused'] = bool(v.get('paused'))                                  # #531 (#487 S6): the game state the scene was saved in (the pong ticks flat = game_speed 0, _snap; not read from the console again)
    try: ws = _weapon_state(); rec.update(weapon=ws['weapon'], slot=ws['slot'], zoom=ws['zoom'])   # #558: the held weapon (tag id) + slot + zoom level of the live game (also for from_slot)
    except HwError as e: rec['weapon_note'] = str(e)[:80]
    _scenes_set(n, rec)
    out = {'scene': n, 'file': 'D:\\' + fn, 'size': size2, 'replaced': size is not None, 'copy': {'seconds': cp['seconds'], 'bytes': cp.get('value'), 'via': cp.get('via')}, 'record': rec}
    log('hw', 'scene_save', {'name': n, 'overwrite': overwrite}, out); return out


# ------------------------------------------------------------------------------------------------ frame burst (task 024)
# Console side: src/dev/burst.c (telem / study / pta builds). burst_cfg = 8 x u32 {k, x, y, w, h, stride, src, cmd} (x / y
# 0xFFFFFFFF = centred); burst_st = 16 x u32 (BURST_ST below). Files: D:\burst\NNNN\hII.raw (hook: post-AA, pre-HUD),
# fII.raw (final: post-HUD front buffer), burst.json; raw = w * h * 4 bytes, B G R A, top row first.
BURST_ST = ('state', 'err', 'errv', 'seq', 'dir', 'n', 'files', 'bytes', 'skips', 'span_n', 'span_sum_us', 'span_max_us',
            'span_final_n', 'span_final_sum_us', 'cpu_sum_us', 'frames')
BURST_STATES = ('idle', 'armed', 'capturing', 'fence', 'writing', 'done', 'error', 'removing')
BURST_ERRS = {0: None, 1: 'bad config', 2: 'no memory (errv = blocks got)', 3: 'arm timeout (not triggered in 3600 Presents: freed)',
              4: 'capture timeout (no frame in 300 Presents; written if any were taken)', 5: 'folder create failed (errv NTSTATUS)',
              6: 'file write failed (errv NTSTATUS)', 7: 'command refused in this state (errv = state)',
              8: 'fence timeout (the GPU did not reach the last copy in 60 Presents: written anyway, flagged in the JSON)'}
BURST_SRC = {'hook': 1, 'final': 2, 'both': 3, 'hook+g0': 5, 'both+g0': 7, 'final+g0': 6, 'g0': 5}   # task 149: final+g0 also supports resolved MSAA; bit 4 = G0, the camera + occ_zb per frame (gNN.raw); 'g0' = hook+g0 (never g0 alone); telem / study only
BURST_KMAX, BURST_MAXB, BURST_LOCAL = 32, 0xC00000, 'mod/telemetry/burst'
BURST_G0_BLK = (160 + 256 * 144 * 2 + 0xFFF) & ~0xFFF                   # one G0 block: 40 u32 header + occ_zb (burst.c BU_G0_BLK)
CENTRE = 0xFFFFFFFF


def _crop(crop):
    """'WxH' (centred) or 'WxH+X+Y' -> (w, h, x, y)"""
    m = re.fullmatch(r'(\d+)x(\d+)(?:\+(\d+)\+(\d+))?', str(crop))
    if not m: raise HwError('crop=%s: WxH (centred) or WxH+X+Y, e.g. 512x288 or 640x360+320+180' % crop)
    w, h = int(m.group(1)), int(m.group(2))
    return w, h, int(m.group(3)) if m.group(3) else CENTRE, int(m.group(4)) if m.group(4) else CENTRE


def burst_check(k, crop, stride, src):
    """the console's ARM rules (burst.c bu_arm), checked before anything is sent -> (k, w, h, x, y, stride, src bits, bytes)"""
    k, stride = int(k), int(stride); w, h, x, y = _crop(crop)
    if src not in BURST_SRC: raise HwError('src=%s: %s' % (src, ' | '.join(BURST_SRC)))
    s = BURST_SRC[src]; ns = (s & 1) + (s >> 1 & 1); b1 = (w * h * 4 + 0xFFF) & ~0xFFF; nb2 = BURST_G0_BLK * k if s & 4 else 0
    if not 1 <= k <= BURST_KMAX: raise HwError('k=%d: 1..%d' % (k, BURST_KMAX))
    if w % 16 or not 16 <= w <= 1920 or not 8 <= h <= 1088: raise HwError('crop %dx%d: w 16..1920 and a multiple of 16, h 8..1088' % (w, h))
    if not 1 <= stride <= 30: raise HwError('stride=%d: 1..30' % stride)
    if b1 * k * ns + nb2 > BURST_MAXB:
        raise HwError('ring %.1f MB (k %d x %dx%d x %d source%s%s) > the 12 MB cap: lower k or the crop' % ((b1 * k * ns + nb2) / 1048576.0, k, w, h, ns, 's' if ns > 1 else '', ' + %d G0 blocks' % k if nb2 else ''))
    return k, w, h, x, y, stride, s, b1 * k * ns + nb2


def _burst_st():
    a, _ = _resolve('burst_st'); v = struct.unpack('<16I', _peek(a, 64)); d = dict(zip(BURST_ST, v))
    d['state_name'] = BURST_STATES[d['state']] if d['state'] < len(BURST_STATES) else '?%d' % d['state']
    d['error'] = BURST_ERRS.get(d['err'], '?%d' % d['err']); d['dir_name'] = 'burst\\%04d' % d['dir']
    if d['span_n']: d['span_mean_us'] = round(d['span_sum_us'] / d['span_n'], 1)
    if d['span_final_n']: d['span_final_mean_us'] = round(d['span_final_sum_us'] / d['span_final_n'], 1)
    return d


def _burst_wait(want, sec, what):
    end = _end(sec); st = _burst_st()
    while st['state_name'] not in want and time.time() < end: nap(0.5); st = _burst_st()
    if st['state_name'] not in want:
        raise HwError('%s: state %s after %d s (wanted %s): burst status / burst cancel' % (what, st['state_name'], sec, '|'.join(want)))
    return st


def _burst_cmd_idle(a, sec, what):
    """wait until the command word (burst_cfg + 28) reads back 0: the console took the last command (the state is stale before)"""
    end = _end(sec)
    while _u32(a + 28) != 0:
        if time.time() >= end: raise HwError('%s: the console did not take the previous burst command in %d s (game paused / not presenting?)' % (what, sec))
        nap(0.3)


def burst_status():
    """the console's burst state, last error / warning, last folder, span meter (GPU us per copy), skips"""
    need(); out = _burst_st(); log('hw', 'burst', {'op': 'status'}, out); return out


def burst_arm(k=16, crop='512x288', stride=1, src='hook'):
    """validate, then ONE poke of burst_cfg (config + cmd 1 = ARM); the console allocates the ring (K blocks per source)
    on the next Present. Refused while a burst captures / waits / writes."""
    need(); k, w, h, x, y, stride, s, nb = burst_check(k, crop, stride, src)
    st = _burst_st()
    if st['state_name'] in ('capturing', 'fence', 'writing'): raise HwError('burst arm: the console is %s (burst cancel first)' % st['state_name'])
    a, _ = _resolve('burst_cfg')
    with _Sent('burst arm'):
        _burst_cmd_idle(a, 10, 'burst arm')                  # a command still pending would be overwritten by this poke
        poke(a, struct.pack('<8I', k, x, y, w, h, stride, s, 1).hex(), verify=False)
        _burst_cmd_idle(a, 10, 'burst arm')                  # the console takes ARM and answers in the same Present: only now is the state this arm's
        st = _burst_st()
        if st['state_name'] not in ('armed', 'error'): raise HwError('burst arm: state %s after the command was taken: burst status / burst cancel' % st['state_name'])
    out = dict(st, ring_mb=round(nb / 1048576.0, 2), k=k, crop=[w, h, None if x == CENTRE else x, None if y == CENTRE else y], stride=stride, src=src)
    log('hw', 'burst', {'op': 'arm', 'k': k, 'crop': crop, 'stride': stride, 'src': src}, out)
    if st['state_name'] != 'armed': raise HwError('burst arm refused by the console: %s (errv %d)' % (st['error'], st['errv']))
    return out


def burst_trigger(wait=True):
    """cmd 2 = TRIGGER (armed only): K frames from the next one, then the fence wait and one file per Present into
    D:\\burst\\NNNN. wait: until done / error (K frames + ~2K + 3 Presents of writing)."""
    need(); st = _burst_st()
    if st['state_name'] != 'armed': raise HwError('burst trigger: the console is %s, not armed (burst arm first)' % st['state_name'])
    a, _ = _resolve('burst_cfg')
    with _Sent('burst trigger'):
        poke(a + 28, struct.pack('<I', 2).hex(), verify=False)
        st = _burst_wait(('done', 'error'), 60, 'burst trigger') if wait else _burst_st()
    log('hw', 'burst', {'op': 'trigger', 'wait': wait}, st)
    if st['state_name'] == 'error': raise HwError('burst failed: %s (errv %d)' % (st['error'], st['errv']))
    return st


def burst_cancel():
    """cmd 3 = CANCEL: frees the ring, back to idle (files already written stay)"""
    need(); a, _ = _resolve('burst_cfg')
    with _Sent('burst cancel'):
        poke(a + 28, struct.pack('<I', 3).hex(), verify=False); st = _burst_wait(('idle',), 10, 'burst cancel')
    log('hw', 'burst', {'op': 'cancel'}, st); return st


def burst_fetch(n=None, local=None, overwrite=False):
    """get D:\\burst\\NNNN\\* (default: the console's last burst) into mod/telemetry/burst/NNNN/. Resumable: files already
    there with the listed size are skipped; when the call's budget runs out the rest is listed in `remaining` (run it
    again). burst.json first."""
    need()
    if n is None:                                            # the most recent burst: the highest folder (burst_st dir is 0 after a restart)
        st = _burst_st(); nums = sorted(int(e[0]) for e in _ls('burst', missing_ok=True) if e[2] == 'd' and re.fullmatch(r'\d{4}', e[0]))
        if st['seq']: nums.append(st['dir'])                  # (a long listing is cut off at ~1000 B of names: the console's own last folder counts too)
        n = max(nums) if nums else st['dir']
        if not nums and not st['seq']: raise HwError('burst fetch: no burst folders on D:\\burst (burst arm + trigger first)')
    d = 'burst\\%04d' % int(n); base = (local or '%s/%04d' % (BURST_LOCAL, int(n))).rstrip('/')
    ents = sorted((e for e in _ls(d) if e[2] == 'f'), key=lambda e: (e[0].lower() != 'burst.json', e[0].lower()))
    if not ents: raise HwError('burst fetch: %s is empty or missing (ls burst)' % d)
    if ents[0][0].lower() != 'burst.json': ents.insert(0, ('burst.json', None, 'f'))      # (a cut listing may lack even this)
    got, skipped, left = [], [], []
    i = 0
    while i < len(ents):
        nm, size, _ = ents[i]; i += 1
        rel, here = _local('%s/%s' % (base, nm))
        if os.path.exists(here) and (size is None and os.path.getsize(here) > 0 or size is not None and os.path.getsize(here) == int(size)) and not overwrite: skipped.append(nm)
        else:
            try: got.append(get('%s\\%s' % (d, nm), rel, True)['name'])
            except NotSent: left = [e[0] for e in ents[i - 1:] if e[0] not in skipped]; break
        if nm.lower() == 'burst.json':           # the console's dir listing is cut off at ~1000 B: add the files burst.json names that the listing lacks
            try: fr = json.load(open(here)).get('frames') or []
            except (OSError, ValueError): fr = []
            have = {e[0].lower() for e in ents}
            for f in fr:
                for key in ('hook', 'final', 'g0'):
                    if f.get(key) and f[key].lower() not in have: ents.append((f[key], None, 'f')); have.add(f[key].lower())
    out = {'dir': 'D:\\' + d, 'local': _local(base)[1], 'fetched': got, 'skipped': skipped, 'remaining': left, 'complete': not left}
    log('hw', 'burst', {'op': 'fetch', 'n': n}, out); return out


def burst_rm(n):
    """cmd 4 = RM: the console deletes D:\\burst\\NNNN (hNN, fNN, burst.json, the folder) after you fetched it; idle / done / error only"""
    need()
    if n is None or not re.fullmatch(r'\d{1,4}', str(n)): raise HwError('burst rm n=NNNN (a folder number 0..9999; ls burst)')
    n = int(n); a, _ = _resolve('burst_cfg'); st = _burst_st()
    if st['state_name'] not in ('idle', 'done', 'error'): raise HwError('burst rm: the console is %s (burst cancel first)' % st['state_name'])
    with _Sent('burst rm'):
        _burst_cmd_idle(a, 10, 'burst rm')
        poke(a + 4, struct.pack('<I', n).hex(), verify=False)      # BC_X = the folder, then the command word
        poke(a + 28, struct.pack('<I', 4).hex(), verify=False)
        _burst_cmd_idle(a, 10, 'burst rm'); st = _burst_wait(('idle', 'error'), 30, 'burst rm')
    left = [e[0] for e in _ls('burst\\%04d' % n, missing_ok=True)]
    out = dict(st, removed=n, left=left)
    log('hw', 'burst', {'op': 'rm', 'n': n}, out)
    if st['state_name'] == 'error' or left: raise HwError('burst rm %04d: %s' % (n, 'error %s (errv %d)' % (st['error'], st['errv']) if st['state_name'] == 'error' else 'still there: ' + ', '.join(left)))
    return out


def burst(op, k='16', crop='512x288', stride='1', src='hook', n=None, local=None, wait='true'):
    if op == 'arm': return burst_arm(k, crop, stride, src)
    if op == 'trigger': return burst_trigger(_b(wait))
    if op == 'status': return burst_status()
    if op == 'cancel': return burst_cancel()
    if op == 'fetch': return burst_fetch(n, local)
    if op == 'rm': return burst_rm(n)
    raise HwError('burst arm [k=16] [crop=512x288[+X+Y]] [stride=1] [src=hook|final|both|hook+g0|both+g0] | trigger [wait=true] | status | cancel | fetch [n=NNNN] [local=] | rm n=NNNN')


def _ar_u32s(sym, n):
    a, _ = _resolve(sym); return struct.unpack('<%dI' % n, _peek(a, 4 * n))


# ------------------------------------------------------------------------------------------------ range-cache A/B (BUG-029)
# Console side: src/occ_level.c, TELEM only (telem / study / pta builds). u32 pokes: occ_cls_off (1 = no range / chunk classification: cls = 0,
# chb = 0, the per-triangle test stays), occ_rk_mode (3 = BSP surface identity, default; 0 = fingerprint, 1 = perf79, 2 = whole-list compare); counters
# rk_look / rk_hit / rk_false / rk_fallback (cumulative; a hit is false when its whole index list + stride + vcount differ from the entry's). Both pokes are
# read every frame; mode-tagged entries prevent cross-mode hits. `occ reset` zeroes only the counters.
OCC_KEY = {'sid': 3, 'fp': 0, 'old': 1, 'full': 2}
OCC_CTR = ('rk_look', 'rk_hit', 'rk_false', 'rk_fallback')


def occ_status():
    need()
    out = {'cls_off': _ar_u32s('occ_cls_off', 1)[0], 'key': _ar_u32s('occ_rk_mode', 1)[0]}
    out['key_name'] = next((k for k, v in OCC_KEY.items() if v == out['key']), 'unknown')
    out.update(dict(zip(OCC_CTR, (_ar_u32s(c, 1)[0] for c in OCC_CTR))))
    log('hw', 'occ', {'op': 'status'}, out); return out


def occ(op, v=None):
    if op == 'status':
        if v is not None: raise HwError('occ status takes no argument')
        return occ_status()
    if op == 'reset':
        if v is not None: raise HwError('occ reset takes no argument')
        need()
        with _Sent('occ reset'):
            for c in OCC_CTR: poke(_resolve(c)[0], struct.pack('<I', 0).hex())
        log('hw', 'occ', {'op': 'reset'}, {}); return {'reset': list(OCC_CTR)}
    if op == 'cls':
        if v not in ('on', 'off'): raise HwError('occ cls on|off (off = no range / chunk classification, the A/B)')
        need(); val = 1 if v == 'off' else 0
        with _Sent('occ cls ' + v):
            poke(_resolve('occ_cls_off')[0], struct.pack('<I', val).hex())
        log('hw', 'occ', {'op': 'cls', 'v': v}, {}); return {'cls_off': val}
    if op == 'key':
        if v not in OCC_KEY: raise HwError('occ key %s' % '|'.join(OCC_KEY))
        need()
        with _Sent('occ key ' + v):
            poke(_resolve('occ_rk_mode')[0], struct.pack('<I', OCC_KEY[v]).hex())
        log('hw', 'occ', {'op': 'key', 'v': v}, {}); return {'key': OCC_KEY[v], 'key_name': v}
    raise HwError('occ status|cls on|off|key sid|fp|old|full|reset')



# ------------------------------------------------------------------------------------------------ SEAM stage 1 (task 031)
# Console side: src/seam.c (every flavour; the pokes, probe, sweep, spans and CPU times are telem-only). g_seam_on is a byte (the AA menu sets it; `seam on` / `off` poke the telem override g_seam_force 1 / 2 as well); the pokes
# seam_* one u32 each (floats as their bits). Results: seam_st (SM_ST, the C enum SM_* in order), seam_bst (SM_BST, SB_*), seam_sp[5][4]
# spans {n, sum, min, max} us (ids 0 lines, 3 state, 4 chain), seam_cpu {frames, hook sum, gather sum, select sum, hook max, n, gather max,
# select max, rest max} us (task 042),
# seam_fv (vchk xy / z, a, b, rows c0..c3), and the block at seam_res (probe records, sweep). the retired test_hw (#379) checks SM_ST / SM_BST
# against the enums of src/seam.c.
SM_ST = ('runs', 'sk_window', 'sk_split', 'sk_msaa', 'sk_menu', 'sk_busy', 'sk_bind', 'sk_depth', 'sk_nomem', 'sk_vs', 'sk_nosnap', 'sk_mat',
         'sk_wait', 'sk_empty', 'row', 'w', 'h', 'draws', 'lines', 'lines_sum', 'lines_max', 'capped', 'sil', 'c0', 'c1', 'c2', 'c3', 'c4', 'c5',
         'cand', 'cand_over', 'near', 'bad_idx', 'probe', 'probe_n', 'probe_cand', 'sweep', 'vs_ok', 'vs_reset', 'vs_bad', 'd3dvs_bad', 'pusherr',
         'linewidth', 'edgeaa', 'reuse', 'frames', 'sk_leak', 'cskip', 'c6', 'c7',
         'clip', 'cldraw', 'clwait', 'clover')         # task 061: near-camera clipping (BSP clipped / drawn incl. rigid / ring waits / over caps)
SM_BST = ('verts', 'edges', 'faces', 'tris', 'need', 'full', 'bad_v', 'degen', 'native', 'H', 'vote', 'nvote', 'sets', 'retired', 'freed',
          'fence_to', 'bytes', 'pages', 'built', 'luts', 'fence_arm_fail',
          # task 042 P1: the precompute (complete set, bulk builds and refusals, timing, counts) and the arena / scratch bytes
          'cpl', 'pre', 'prefail', 'prewhy', 'preus', 'premax', 'pretri', 'raw', 'flatd', 'matk', 'matx', 'brk', 'miss', 'hflip',
          'arused', 'arpeak', 'arbud', 'scrpeak',
          # task 042 P2a: load hook, hkwhy = prewhy or 8 old slot busy / 9 leak stop / 10 disabled / 11 empty key
          'hk', 'hkbuild', 'hksame', 'hkfail', 'hkwhy', 'hkus', 'hkmax',
          # task 042 P2b: cache miss reasons, streamed I/O, migration / failsafe, D7 sweep
          'chit', 'cmiss', 'cmissing', 'cstale', 'ckey', 'cio', 'csum', 'coff', 'cbusy', 'cbud', 'cmem', 'chead',
          'crbytes', 'crus', 'cverify', 'cdel', 'cwipe', 'cv3', 'cwok', 'cwfail', 'cwbytes', 'cwus',
          'swfr', 'swus', 'swmax', 'swdone',
          'ardec')                                     # task 061: how the arena budget was decided (1 stock 64 MB, 2 the 128 MB console; 0 poke / not yet)
SM_SPANS = {0: 'lines', 1: 'rigid', 2: 'hyb', 3: 'state', 4: 'chain'}   # task 102: 2 = the S-HYB draws alone (poke seam_hysp 1; not with the P2 probe)
SM_RST = ('rec', 'cap', 'skin', 'moved', 'alpha', 'bad', 'test', 'draw', 'us', 'usmax', 'frames', 'used', 'peak', 'hit', 'miss', 'build', 'edges', 'ncap', 'write', 'wfail', 'verify', 'cull',
          # task 061: build scratch / arena refusals, backoff, near-camera clipping, transparent records + merged duplicates, alpha-safe edges
          'scr', 'arf', 'retry', 'near', 'clip', 'trec', 'tdup', 'abuild', 'akeep', 'adrop', 'anr', 'amis',
          # task 062: rigid nodes selected, vertex projections computed (memo misses), draw calls, LV-R constant rows uploaded
          'nodes', 'proj', 'draws', 'const', 'lodn', 'lods',   # lodn nodes drawn without creases, lods edges skipped by the length LOD
          # task 063: the table pool (used / peak above = resident table bytes): pool = block + record bytes, pcap = the table cap, LRU evictions
          # (evun = not saved: rebuilt when seen), compactions + bytes moved, pfull = refused after eviction, rbld = rebuilds of evicted parts
          'pool', 'pcap', 'evict', 'evun', 'cmpt', 'cmb', 'pfull', 'rbld', 'big',   # big = tables refused: over 16384 faces
          # task 063 streaming: tables read from the .smm / table builds started (no disk copy) / bytes / us total / us longest table / failed (rebuilt) / deferred
          'shit', 'smiss', 'sbytes', 'sus', 'smax', 'sfail', 'swait',
          # task 064: records shed by the model CPU budget (seam set mbud), frames in which it shed, tables built / streamed by the best-first queue
          'shed', 'shedf', 'bq',
          'tchit', 'tcrec', 'tcskip', 'ussel', 'usdraw', 'tcsmall', 'tccool', 'tcin', 'tcfull', 'batl', 'batf', 'kept', 'offs',
          # task 067 (telem only): asynchronous .smm reads issued / completed / in flight now / most at once, the longest table stream (first issue to
          # resident) in frames / us, the longest single NtReadFile issue call (us), the most us of stream + build + write work in one frame, the
          # writer's steps / longest step (us) / steps it waited (no slack, reads in flight), builds refused by the frame budget, builds over a
          # whole frame's budget admitted alone (pause / level start / slack), the longest build (us), frames the .smm load was deferred and why
          # (1 Halo's precache, 2 the BSP writer, 4 fx_corrupt, 8 reads in flight)
          'aiss', 'adone', 'ainfl', 'ainmax', 'alatf', 'alatus', 'aius', 'fus', 'wch', 'wusmax', 'wwait', 'bwait', 'bover', 'busmax', 'ldef', 'lwhy',
          # task 067 item 0 (telem only): why a table build started (new part / evicted unsaved / .smm entry did not match the geometry / another base
          # map / stream failed), how it ended (kept but empty / no table), lookups (part record created / .smm entry bound)
          'bnew', 'bevun', 'bhash', 'bamap', 'bsf', 'bempty', 'bfail', 'pnew', 'pbind',
          # task 066 (telem only): the .smm writer's max us per kind of step (begin = directory scan + free space + open / write / flush / header), its steps
          # in gameplay frames (0 unless the poke wmode is 1) and their max us
          'wusb', 'wusw', 'wusf', 'wush', 'wplay', 'wplayus',
          # 066 item 0: builds admitted by age (a part that waited 30 frames, first person 4: no part starves); telem: the longest wait of a part for its
          # build (frames), parts that waited in the last frame
          'baged', 'bwmax', 'bwnow',
          # task 072 (rigid clusters): clusters tested against the eye, found all front / all back, dropped by the frustum; edges of full passes never
          # touched, face distances not computed
          'hcl', 'hfront', 'hback', 'hout', 'hskip', 'hface',
          # task 102: records drawn without data (no lines), first-appearance builds admitted over the frame budget
          'ndrec', 'bnewp')                  # task 064: rigid nodes selected from a cached test list, lists recorded, edges those nodes did not walk
# task 059: the skinned / first-person block (seam_model.c SK_*, in order; the retired test_hw (#379) checks it against the enum) and its CPU us
SM_KST = ('rec', 'fp', 'big', 'build', 'edges', 'nbat', 'bad', 'parts', 'nodes', 'batch', 'bskip', 'test', 'draw', 'const', 'cull',
          'fprig', 'fpskin', 'fpbad', 'exact', 'us', 'usmax', 'frames', 'scr', 'near',   # task 061: + scratch refused, guard-dropped lines
          'proj', 'exactt', 'draws', 'lodn', 'lods',                   # task 062: skinned projections computed, exact facing tests run, draw calls
          'facex', 'ussel', 'usdraw',                                                     # task 064: exact face facings computed (one determinant per face per part and frame)
          'lodi', 'lod3', 'lod3r')                     # task 151c: interior edges skipped by the S-CPU skinned silhouette-only range cut, skinned parts / rigid nodes at L3
SM_SRC = {'bsp': 1, 'rigid': 2, 'skin': 4, 'fp': 8, 'models': 14, 'bsp+rigid': 3, 'all': 15, 'none': 0}   # task 059: bit 2 skinned, bit 3 first person
SM_LVS_SLOTS = (39, 57)                                # task 059: LV-S writes hw 39..57 (R-C free set; LV-R / BSP 40..48)
# task 078 r1: the GEAA BUDGET's telem pokes (src/seam.c / seam_model.c; 0 = the default): sbp floor size priority (40 = 64 px), sbw contrast weight (2),
# sbd distance weight (1), sbe eligibility threshold pen + distance class (6), sbn near floor log2 distance^2 (4 = 4 units), sbb BSP base key (24; 255 = BSP
# never), sbi interior gap (4), sbh object hold frames (15), sbr restore hold frames (20), sbt late % (105), sbq work % (92), sbu restore % (80);
# task 078c: sbm memory trigger = the rebuild share the frame waits for, % of the target (10; >= 100 off), sbk pool cap % (1..99 = ARTIFICIAL
# MEMORY PRESSURE: the SEAM table pool shrinks to that % of its cap), sbgs lever band per governor step (4), sbgu / sbgr lever ramp frames per +2 / -1
# (2 / 2); governor side (gov.c, every flavour): sbgl late % for a GEAA step (105), sbgo 1 = GEAA first in the lever order, sbgx lever steps (6, max 7)
SM_HYPOKES = ('hyb', 'hyf', 'hyv', 'hysp', 'mcoff', 'hyk')   # task 114e: hyk 1 = skinned parts never take S-HYB (telem A / B).   # task 114c: mcoff 1 = node blocks converted from the matrices, never copied from Halo's upload (every flavour). task 100 S-HYB (seam_hyb.c; by symbol, not in the SM_POKES block): hyb 0 auto / 1 S-CPU / 2 S-HYB (every flavour), hyf the F1 mask
# (telem: bit k = node size class k, 0x100 all, 0x200 none, 0 = the default 0xE0), hyv GPU us per 10k S-HYB vertices (telem; 0 = 750)
SM_HYC = ('conv', 'conv_fail', 'conv_wait', 'nodes_f2', 'nodes_f1', 'nodes', 'edges', 'draws', 'vb_bytes', 'hdr_bytes', 'switches', 'path', 'pending', 'frames',
          'evict', 'fence_defer', 'wc_compact_skip', 'left', 'tables_freed', 'cpu_path_us', 'hyb_path_us', 'kc_ns_edge', 'kn_ns_node', 'gain_us',
          'conv_refused', 'ws_tables_kb', 'ws_hyb_kb',
          'k_conv', 'k_refused', 'k_records', 'k_edges', 'k_left', 'restored_rows')   # task 114e: skinned S-HYB (seam_hyb.h SH_K*, SH_RROWS)   # task 102: refused up front (no fit without evicting / the margin), the working set (telem, every 64 frames)
SM_RBK = ('rec', 'build', 'stream', 'conv', 'evict', 'compact', 'write', 'sweep', 'draw', 'rigid_sel', 'rigid_draw', 'skinned', 'ctr', 'other')   # task 102: seam_rbk (seam_model.c RK_*): the hook's rest by cause
SM_HMAX = ('version', 'frame', 'hook', 'gather', 'select', 'rest') + SM_RBK  # task 134: seam_hmax v1, one max-hook frame since reset
SM_WAIT = ('version', 'frames', 'wait_sum', 'compute_max', 'last_hook', 'last_wait', 'peak_wait', 'compute_peak_hook', 'compute_peak_wait') + \
          tuple(p + k for p in ('last_', 'peak_') for k in ('gather', 'select') + SM_RBK)  # task 185, us; peak follows seam_hmax
SM_CULLER = ('version', 'frames', 'hooks', 'cpu_sum', 'wait_sum', 'hook_cpu_sum', 'hook_wait_sum', 'last_cpu', 'last_wait',
             'last_hook_cpu', 'last_hook_wait', 'compute_max', 'last_compute', 'peak_hook_cpu', 'peak_hook_wait')
SM_SKT_FIELDS = ('cpu_records', 'hyb_records', 'cpu_us', 'hyb_us', 'cpu_record_max_us', 'hyb_record_max_us')
SM_SKT = ('version', 'frames', 'path_age', 'path') + tuple('last_' + k for k in SM_SKT_FIELDS) + tuple('sum_' + k for k in SM_SKT_FIELDS[:4]) + \
         ('cpu_record_max_us', 'hyb_record_max_us', 'steady_frames') + tuple('steady_' + k for k in SM_SKT_FIELDS[:4]) + tuple('peak_' + k for k in SM_SKT_FIELDS)


def seam_skin_timing_decode(v):
    """114k: whole skinned record CPU time by path, including setup and driver waits; peak matches seam_hmax."""
    if len(v) != len(SM_SKT) or v[0] != 1:
        return {'error': 'unsupported seam_skt layout'}
    d = dict(zip(SM_SKT, v))
    mean = lambda prefix, n: {k: round(d[prefix + k] / n, 2) if n else None for k in SM_SKT_FIELDS[:4]}
    return {'frames': d['frames'], 'path_age_frames': d['path_age'], 'path': 'hybrid' if d['path'] else 'cpu',
            'last_frame': {k: d['last_' + k] for k in SM_SKT_FIELDS}, 'mean': mean('sum_', d['frames']),
            'steady_frames': d['steady_frames'], 'steady_mean': mean('steady_', d['steady_frames']),
            'record_max_us': {p: d[p + '_record_max_us'] for p in ('cpu', 'hyb')},
            'max_hook_frame': {k: d['peak_' + k] for k in SM_SKT_FIELDS}}


def seam_hook_max_decode(v):
    """Same-frame attribution; unlike seam_rbk maxima these buckets can be compared directly."""
    if not v or not v[0]: return None  # reset, no completed hook yet
    if v[0] != 1 or len(v) != len(SM_HMAX):
        return {'error': 'unsupported seam_hmax layout', 'version': v[0]}
    d = dict(zip(SM_HMAX, v))
    buckets = {k: d[k] for k in ('gather', 'select') + SM_RBK}
    return {'frame_since_reset': d['frame'], 'hook_us': d['hook'], 'gather_us': d['gather'], 'select_us': d['select'],
            'rest_us': d['rest'], 'buckets_us': buckets, 'largest_bucket': max(buckets, key=buckets.get),
            'accounting_excess_us': max(0, sum(buckets.values()) - d['hook'])}
SM_SBPOKES = ('sbp', 'sbw', 'sbd', 'sbe', 'sbn', 'sbb', 'sbi', 'sbh', 'sbr', 'sbt', 'sbq', 'sbu', 'sbm', 'sbk', 'sbgs', 'sbgu', 'sbgr', 'sbgl', 'sbgo', 'sbgx')
SM_POKES = ('src', 'sigma', 'kov', 'cap', 'dbg', 'cmd', 'flags', 'np', 'lmin', 'px', 'py', 'kb', 'ko', 'bud', 'bus', 'reuse', 'pre', 'arkb', 'swus', 'k3', 'k3th', 'loda', 'lodb', 'lodl', 'pkb', 'mbud', 'tca', 'tcoff', 'mbat', 'pmc', 'pmc1', 'tcfd', 'nopf', 'wmode', 'hoff', 'ctr', 'ctrh', 'ctrf', 'ctrd', 'ctrl', 'ctrp', 'sbud') + SM_SBPOKES + ('lodd', 'lodcv')   # task 078c: the GEAA BUDGET (sbud: 0 = the governor's lever, ADAPTIVE QUALITY only; 1..999999 = the standalone controller at this target us (tuning); >= 1000000 = off; the rest: SM_SBPOKES)   # task 063: pkb = the model table pool cap, KB (0 = from the arena); task 064: mbud = the model CPU budget, us per frame (0 = unlimited); tca = the rigid test-list margin (fraction of the distance, 0 = 1/12); tcoff 1 = that cache off   # task 068: ctr = slot 35 (after 072's hoff, slot 34)
# task 068: the frame-contrast service (src/seam_ctr.c seam_cst, enum SC_*; telem). ctr poke: bit 0 contrast weighting off (A / B), bit 1 the service
# off, bit 2 the luma target drawn 8 x bottom left (debug), bits 8..11 the maximum penalty in priority steps (0 = 8),
# bit 6 always read whole in the landing frame (round 9), bit 7 no smoothing (tests), bits 24..26 grid mode (0 CHEAP colour-aware, 2 MEDIUM,
# 4 QUALITY4, 5 HIER (default in every flavour), 6 COLOUR full grid; 1 QUALITY); bits 16..17 unused since round 9 (CHEAP = 4 distinct taps)
SM_CST = ('iss', 'rd', 'late', 'to', 'armf', 'rus', 'rusmax', 'latf', 'gn', 'gus', 'gmax', 'qn', 'qcy', 'rec', 'pen', 'psum', 'flip', 'new', 'evc', 'gov',
          'nodata', 'afail', 'busmax', 'mode', 'offs', 'frz', 'turnmax', 'turnsum', 'turnn', 'hiss', 'hobj', 'hrus', 'full', 'cpyus', 'cpysum', 'cpyn', 'rch', 'krec0', 'krec1', 'kpen0', 'kpen1', 'kmag0', 'kmag1') + tuple('h%d' % i for i in range(8)) + ('ihit', 'ievc', 'ithr')   # task 133: per-object instance lookups
# task 078 r1: the GEAA BUDGET's counters (seam_model.c seam_sbs, SBS_* order)
SM_SBS = ('lv', 'lvmax', 'tgt', 'fr', 'wk', 'ef', 'es', 'ec', 'eg', 'frames', 'latef', 'memf', 'floor', 'up', 'uplate', 'upmem', 'dn', 'back', 'shedf',
          'why', 'whyup', 'elig', 'eligsum', 'flrec', 'flrecsum', 'oshed', 'oshedsum', 'oint', 'ointsum', 'belig', 'beligsum', 'bint', 'bintsum',
          'bsil', 'bsilsum', 'obj', 'och', 'noinst', 'mhot', 'cyf', 'cyo', 'cyb', 'cyfmax', 'kmin',
          'rb', 'rba', 'rbe', 'rbsum', 'rbmax', 'evf', 'evsum', 'memok', 'mode', 'glv', 'gt', 'gsteps', 'boff', 'bcpu')   # task 078c
SM_SBWHY = ((1, 'below_target'), (2, 'memory'), (4, 'floor'), (8, 'bsp_stage'), (16, 'gpu_bound'), (32, 'lever_mode'), (64, 'bsp_after_objects'))
SM_SBMODE = {0: 'off', 1: 'lever (not allowed: ADAPTIVE QUALITY off)', 17: 'lever', 2: 'standalone'}
SM_CGRID = ('cheap', 'quality', 'medium', 'qspread_removed', 'quality4', 'hier_refine', 'colour', 'compare')   # task 068: seam_ctr bits 24..26 (+ the compare frame); r8: 5 = HIER's refine passes
SM_FLOATS = ('sigma', 'kov', 'px', 'py', 'kb', 'ko', 'k3', 'k3th', 'loda', 'lodb', 'lodl', 'tca', 'lodd')   # task 062: the screen-size LOD (px); 151c: lodd = L3 (px)
SM_CMD = {'rebuild': 1, 'probe': 2, 'sweep': 4, 'reset': 8, 'reload': 32, 'vbprobe': 128}   # task 064: vbprobe = time CPU reads of a model VB vs the table pool (status: vbprobe);   # P2b: reload retires, then re-enters the cache-first load hook
# task 066 item 1: the spike explainer (seam_model.c seam_hst, telem only): 4 histograms x 7 buckets, the worst frame (SW_* words, in order), a ring of
# the last 8 frames >= the threshold, the worst frame's deltas of seam_rst / seam_kst
SM_HBUCKETS = ('<1ms', '1-2', '2-4', '4-8', '8-16', '16-32', '>=32ms')
SM_HW = ('frame', 'us', 'rigid_us', 'skin_us', 'record_us', 'build_queue_us', 'list_growth_us', 'rigid_select_us', 'rigid_draw_us', 'skin_setup_us', 'skin_select_us',
         'skin_draw_us', 'build_stream_write_us', 'seg_us', 'seg_kind', 'seg_edges', 'seg_px', 'segs', 'records', 'step', 'push_wraps', 'push_bytes', 'skin_px_max',
         'skin_px_sum', 'gov_slack_us')
SM_HSEG = {0: None, 1: 'rigid_select', 2: 'rigid_draw', 3: 'skin_select', 4: 'skin_draw', 5: 'skin_setup', 6: 'build_queue', 7: 'list_growth'}
SM_HDR = ('rec', 'cull', 'nodes', 'test', 'kept', 'offs', 'draw', 'draws', 'const', 'proj', 'tchit', 'tcrec', 'tcskip', 'build', 'smiss', 'shit', 'aiss', 'adone', 'evict',
          'cmpt', 'moved', 'bad', 'shed', 'wch', 'bwait', 'bover')        # the worst frame's rigid deltas shown (counters, not gauges / maxima)
SM_HDK = ('rec', 'parts', 'nodes', 'batch', 'cull', 'test', 'exact', 'exactt', 'proj', 'facex', 'draw', 'draws', 'const', 'build', 'lodn')


def seam_spike(h=None):
    """decode seam_hst (None when the build has none: release / playtest)"""
    nr, nk = len(SM_RST), len(SM_KST)
    if h is None:
        try: h = _ar_u32s('seam_hst', 128 + nr + nk)
        except HwError: return None
    hist = lambda o: dict(zip(SM_HBUCKETS, h[o:o + 7]))
    w = dict(zip(SM_HW, h[32:32 + len(SM_HW)])); kind = w['seg_kind']
    parts = ('record_us', 'build_queue_us', 'list_growth_us', 'rigid_select_us', 'rigid_draw_us', 'skin_setup_us', 'skin_select_us', 'skin_draw_us')
    worst = None
    if w['us']:
        worst = {k: w[k] for k in ('frame', 'us', 'rigid_us', 'skin_us') + parts}
        worst['other_us'] = max(0, w['us'] - sum(w[k] for k in parts))
        worst.update(build_stream_write_us=w['build_stream_write_us'], records=w['records'], gov_step=w['step'] & 255, srcmask=w['step'] >> 8, gov_slack_us=w['gov_slack_us'],
                     longest_section={'us': w['seg_us'], 'kind': SM_HSEG.get(kind & 255, kind & 255), 'push_wrapped': kind >> 8 & 1, 'edges': w['seg_edges'], 'px': w['seg_px']},
                     sections=w['segs'], push_wraps=w['push_wraps'], push_kb=round(w['push_bytes'] / 1024, 1), skin_px_max=w['skin_px_max'], skin_px_sum=w['skin_px_sum'])
        dr = dict(zip(SM_RST, h[128:128 + nr])); dk = dict(zip(SM_KST, h[128 + nr:128 + nr + nk]))
        worst['rigid'] = {k: dr[k] for k in SM_HDR}; worst['skin'] = {k: dk[k] for k in SM_HDK}
    ring = []
    for i in range(min(h[30], 8)):
        q = h[64 + 8 * ((h[30] - 1 - i) & 7):][:8]
        ring.append({'frame': q[0], 'rigid_us': q[1], 'skin_us': q[2], 'seg_us': q[3], 'seg_kind': SM_HSEG.get(q[4] & 255, q[4] & 255), 'push_wrapped': q[4] >> 8 & 1,
                     'seg_edges': q[4] >> 16, 'select_us': q[5], 'draw_us': q[6], 'record_queue_growth_us': q[7]})
    return {'frames': h[28], 'spikes': h[29], 'threshold_us': h[31], 'hist': {'rigid': hist(0), 'skin': hist(7), 'models': hist(14), 'hook': hist(21)},
            'worst': worst, 'recent': ring}


SM_PROBE_STATE = {0: 'idle', 1: 'pending', 2: 'done', 3: 'timeout'}
SM_PATCH = 0x183FB5                                    # task 028b's telem patch (gone since task 031): must read 75 14 (stock)


def _f2u(v): return struct.unpack('<I', struct.pack('<f', float(v)))[0]
def _u2f(v): return struct.unpack('<f', struct.pack('<I', v))[0]
def _s32(v): return struct.unpack('<i', struct.pack('<I', v))[0]


def seam_budget_decode(v, tsc_mhz=733):
    """task 078 r1: seam_sbs -> the GEAA BUDGET block of `seam status` (judged on the whole frame vs the target; us at the console's TSC rate for
    the logic's own cycles)"""
    c = dict(zip(SM_SBS, v)); n = c['frames']; per = lambda a: round(a / n, 2) if n else None
    why = lambda w: [k for b, k in SM_SBWHY if w & b]
    return {'level': c['lv'], 'level_max': c['lvmax'], 'target_us': c['tgt'],
            'frame_us': {'last': c['fr'], 'fast_avg': c['ef']}, 'work_us': {'last': c['wk'], 'slow_avg': c['es'], 'cpu_fast': c['ec'], 'gpu_fast': c['eg']},
            'why_now': why(c['why']), 'why_last_raise': why(c['whyup']),
            'frames': n, 'frames_below_target': c['latef'], 'frames_memory': c['memf'], 'floor_hits': c['floor'], 'frames_shedding': c['shedf'],
            'raises': c['up'], 'raises_below_target': c['uplate'], 'raises_memory': c['upmem'], 'restores': c['dn'], 'restore_backoff': c['back'],
            'next_drop_last_frame': c['kmin'] - 1000 if c['kmin'] != 0xFFFFFFFF else None,
            'eligible_last_frame': {'objects': c['elig'], 'floor_objects': c['flrec'], 'bsp_lines': c['belig']},
            'eligible_per_frame': {'objects': per(c['eligsum']), 'floor_objects': per(c['flrecsum']), 'bsp_lines': per(c['beligsum'])},
            'shed_last_frame': {'object': c['oshed'], 'object_interior': c['oint'], 'bsp_interior': c['bint'], 'bsp_silhouette': c['bsil']},
            'shed_per_frame': {'object': per(c['oshedsum']), 'object_interior': per(c['ointsum']), 'bsp_interior': per(c['bintsum']), 'bsp_silhouette': per(c['bsilsum'])},
            'memory': {'hot_evictions': c['mhot'], 'evictions_last_frame': c['evf'], 'evictions_per_frame': per(c['evsum']),
                       'rebuild_us_last_frame': c['rb'], 'rebuild_attributable_us_last_frame': c['rba'], 'rebuild_attributable_us_avg': c['rbe'],
                       'rebuild_attributable_us_per_frame': per(c['rbsum']), 'rebuild_attributable_us_max': c['rbmax'],
                       'frames_pressure_no_cost': c['memok']},                       # task 078c (rebuild = tables the pool evicted, built / streamed again)
            'mode': SM_SBMODE.get(c['mode'], c['mode']),
            'lever': {'governor_level': c['glv'], 'band_target': c['gt'], 'governor_steps': c['gsteps']},
            'bsp_join': {'offset': c['boff'], 'cpu_bound_joins': c['bcpu']},
            'objects': {'evaluated': c['obj'], 'state_changes': c['och'], 'changes_per_object_s': round(c['och'] * 30.0 / c['obj'], 3) if c['obj'] else None,
                        'without_instance': c['noinst']},
            'logic_cost_us': {'sb_frame_per_frame': round(c['cyf'] / n / tsc_mhz, 2) if n else None, 'sb_frame_max': round(c['cyfmax'] / tsc_mhz, 2),
                              'sb_obj_per_frame': round(c['cyo'] / n / tsc_mhz, 2) if n else None, 'sb_obj_per_object': round(c['cyo'] / c['obj'] / tsc_mhz, 3) if c['obj'] else None,
                              'bsp_classes_per_frame': round(c['cyb'] / n / tsc_mhz, 2) if n else None}}


def seam_contrast_mode(ctr=5 << 24):
    """Selected mode (distinct from HIER's CHEAP coarse grid / hier_refine GPU meter)."""
    g = (ctr >> 24) & 7
    g = (0 if g > 6 or g == 3 else g) if g else ((ctr >> 3) & 1)
    return 'OFF' if ctr & 1 else ('hier' if g == 5 else SM_CGRID[g])


def seam_contrast_decode(v, ctr=5 << 24):
    """task 068: seam_cst -> the contrast block of `seam status` (per window since `seam cmd mode=reset`)"""
    c = dict(zip(SM_CST, v)); mean = lambda a, n: round(a / n, 1) if n else None
    return {'mode': seam_contrast_mode(ctr), 'weighting': 'off' if ctr & 3 else 'on', 'service': 'off' if ctr & 2 else 'on', 'debug_view': 1 if ctr & 4 else 0,
            'pmax': (ctr >> 8 & 15) or 8,
            'issued': c['iss'], 'reads': c['rd'], 'skipped_report_out': c['late'], 'abandoned': c['to'], 'arm_fail': c['armf'], 'alloc_fail': c['afail'],
            'latency_frames_max': c['latf'],
            'gpu_us': {'n': c['gn'], 'mean': mean(c['gus'], c['gn']), 'max': c['gmax']},
            'cpu_read_us': {'mean_per_read': mean(c['rus'], c['rd']), 'max_copy_frame': c['rusmax'], 'max_build_frame': c['busmax']},   # (a read = 4 frames of row copies, then the grid build on a 5th)
            'cpu_query_us': {'n': c['qn'], 'mean': round(c['qcy'] / 16.0 / c['qn'], 2) if c['qn'] else None, 'sum': c['qcy'] >> 4},   # (qcy: 1/16 us)
            'records_weighted': c['rec'], 'records_penalised': c['pen'], 'pen_mean': mean(c['psum'], c['rec']), 'pen_changes': c['flip'],
            'new_instances': c['new'], 'evictions_by_contrast': c['evc'], 'gov_cuts_raised': c['gov'], 'queries_no_grid': c['nodata'],
            'grid': ('80x45' if c['mode'] else ('40x21 (HIER coarse)' if seam_contrast_mode(ctr) == 'hier' else 'cheap 40x21')) if c['rd'] else None,
            # round 7: queries made with the grid's own frame; no reading when off screen / behind in that frame, or during a fast turn
            'hier': {'refine_issues': c['hiss'], 'objects_refined': c['hobj'], 'read_us_max': c['hrus']},   # round 8
            # round 9: reads done whole in their landing frame (slack allowed it) vs spread; the WC copy alone (us per frame that copied)
            # round 10: noise vs rule - readings that moved >= 4 units vs penalty changes; per kind the drawn records / penalised / drawn magenta
            'reading_changes': c['rch'], 'rule': {'rise_hold': 'seam set ctrh (0 = 30)', 'fall_hold': 'ctrf (0 = 8)', 'deadband16': 'ctrd (0 = 32)', 'rise_lockout': 'ctrl (0 = 30)', 'peak_decay': 'ctrp (0 = 2)'},
            'per_kind': {'rigid': {'drawn': c['krec0'], 'penalised': c['kpen0'], 'magenta': c['kmag0']},
                         'skinned': {'drawn': c['krec1'], 'penalised': c['kpen1'], 'magenta': c['kmag1']}},
            'reads_full': c['full'], 'copy_us': {'max': c['cpyus'], 'mean': mean(c['cpysum'], c['cpyn'])},
            'query_offscreen_in_grid_frame': c['offs'], 'frozen_fast_turn': c['frz'],
            'turn_deg_per_frame': {'max': c['turnmax'] / 100.0, 'mean': round(c['turnsum'] / 100.0 / c['turnn'], 2) if c['turnn'] else None},
            'histogram': [c['h%d' % i] for i in range(8)],
            # task 133: instances keyed per object (part + node array): lookups that hit, misses (new_instances) that replaced a used entry,
            # of them entries used the frame before (thrash: a live object lost its contrast state; 0 expected after warm-up)
            'instances': {'hits': c.get('ihit'), 'evictions': c.get('ievc'), 'thrash': c.get('ithr'),
                          'miss_pct': round(100.0 * c['new'] / (c['new'] + c['ihit']), 2) if c.get('ihit') is not None and c['new'] + c['ihit'] else None}}


def seam_ctrdump_both(wait=6.0):
    """task 068 round 5: CHEAP and QUALITY read from the SAME frame (seam_ccmpq = 1): the next frame's weighted records' rects are kept,
    that frame is downsampled in both modes behind one report, both grids are read when it is back and every rect is queried in each.
    Per record: part, unweighted priority, c and the weight w (0..255) per mode; the penalty a fresh instance would get (8 x (1 - w))"""
    need()
    a, _ = _resolve('seam_ccmpq')
    with _Sent('seam ctrdump both'):
        poke(a, struct.pack('<I', 1).hex())
    t0 = time.time(); d = None
    while time.time() - t0 < wait:
        d = _ar_u32s('seam_ccmp', 2 + 3 * 48)
        if (d[1] >> 16 & 255) == 4: break
        time.sleep(0.25)
    st = d[1] >> 16 & 255
    if st != 4: raise HwError('seam ctrdump both: not done (state %d; 1 waits for the running read, 2 capture, 3 drawn)' % st)
    ramp = lambda c: 0 if c <= 4 else 255 if c >= 40 else (c - 4) * 255 // 36
    n = min(d[1] & 255, 48); recs = []
    for i in range(n):
        p, pri, c = d[2 + 3 * i:5 + 3 * i]; cc, cq = c & 255, c >> 8 & 255
        recs.append({'part': '0x%08x' % p, 'pri': pri, 'c_cheap': cc, 'c_quality': cq, 'w_cheap': ramp(cc), 'w_quality': ramp(cq),
                     'pen_cheap': (8 * (255 - ramp(cc)) + 127) // 255, 'pen_quality': (8 * (255 - ramp(cq)) + 127) // 255})
    out = {'frame': d[0], 'active': 'quality' if d[1] >> 24 & 1 else 'cheap', 'n': n, 'records': sorted(recs, key=lambda x: -x['pri'])}
    log('hw', 'seam', {'op': 'ctrdump both'}, {'n': n}); return out


def seam_ctrdump():
    """task 068 round 4: this frame's weighted model records (seam_cdump): part address, contrast c 0..255, weight w 0..255, penalty, the
    unweighted priority; the grid mode. Pause / stand still and toggle `seam set ctr` bit 3 (8) to compare CHEAP vs QUALITY"""
    need()
    d = _ar_u32s('seam_cdump', 2 + 2 * 48); n = min(d[1] >> 8, 48)
    recs = [{'part': '0x%08x' % d[2 + 2 * i], 'c': d[3 + 2 * i] & 255, 'w': d[3 + 2 * i] >> 8 & 255, 'pen': d[3 + 2 * i] >> 16 & 255,
             'pri': d[3 + 2 * i] >> 24} for i in range(n)]
    out = {'frame': d[0], 'mode': seam_contrast_mode((d[1] & 255) << 24), 'n': n, 'records': sorted(recs, key=lambda x: -x['pri'])}
    log('hw', 'seam', {'op': 'ctrdump'}, out); return out


def seam_status():
    """on, pokes, counters, build, spans {n, sum, min, max, mean} us, CPU us per hooked frame, vchk / depth-affine floats, Halo's rows,
    the mirror summary and the 0x183FB5 bytes (plan 5.6 item 1)"""
    need()
    pk = {n: _ar_u32s('seam_' + n, 1)[0] for n in SM_POKES}
    for n in SM_FLOATS: pk[n] = round(_u2f(pk[n]), 6)
    on = _peek(_resolve('g_seam_on')[0], 1)[0]
    st = dict(zip(SM_ST, _ar_u32s('seam_st', len(SM_ST)))); bst = dict(zip(SM_BST, _ar_u32s('seam_bst', len(SM_BST))))
    rigid = dict(zip(SM_RST, _ar_u32s('seam_rst', len(SM_RST))))
    rigid['cpu_mean_us'] = round(rigid['us'] / rigid['frames'], 1) if rigid['frames'] else None
    # task 063: the model table pool at a glance (KB): resident tables / their peak / the pool's blocks + records / the table cap
    pool = {'used_kb': rigid['used'] >> 10, 'peak_kb': rigid['peak'] >> 10, 'pool_kb': rigid['pool'] >> 10, 'cap_kb': rigid['pcap'] >> 10,
            'evict': rigid['evict'], 'evict_unsaved': rigid['evun'], 'refused': rigid['pfull'], 'rebuilt': rigid['rbld'],
            'stream': {'hit': rigid['shit'], 'miss': rigid['smiss'], 'kb': rigid['sbytes'] >> 10, 'us_mean': round(rigid['sus'] / rigid['shit'], 1) if rigid['shit'] else None,
                       'us_max': rigid['smax'], 'fail': rigid['sfail'], 'wait': rigid['swait'],
                       # task 067: us_mean / us_max are now the CPU time of a stream call (issue, or the frame's completions), not the disk wait
                       'issued': rigid['aiss'], 'done': rigid['adone'], 'inflight': rigid['ainfl'], 'inflight_max': rigid['ainmax'],
                       'latency_frames_max': rigid['alatf'], 'latency_us_max': rigid['alatus'], 'issue_us_max': rigid['aius']},
            'smm': {'load_hit': rigid['hit'], 'load_miss': rigid['miss'], 'write': rigid['write'], 'wfail': rigid['wfail'], 'verify': rigid['verify'],
                    'load_deferred_frames': rigid['ldef'], 'load_deferred_why': rigid['lwhy'],
                    'writer_steps': rigid['wch'], 'writer_step_us_max': rigid['wusmax'], 'writer_waits': rigid['wwait'],
                    # task 066: no step in a gameplay frame (play_steps 0 unless wmode 1); max us per kind of step
                    'writer_play_steps': rigid['wplay'], 'writer_play_us_max': rigid['wplayus'],
                    'writer_us_max': {'begin': rigid['wusb'], 'write': rigid['wusw'], 'flush': rigid['wusf'], 'header': rigid['wush']}},
            # task 067: the frame budget (1000 us of builds + streams + writer steps, no exemption)
            'budget': {'frame_us_max': rigid['fus'], 'build_us_max': rigid['busmax'], 'build_wait': rigid['bwait'], 'build_over': rigid['bover'],
                       'build_aged': rigid['baged'], 'build_new_first': rigid['bnewp'], 'wait_frames_max': rigid['bwmax'], 'waiting_now': rigid['bwnow'],
                       'records_without_data': rigid['ndrec']},
            # task 067 item 0: table builds (rigid + skinned) by cause and result; kept = built - failed
            'builds': {'new': rigid['bnew'], 'evicted_unsaved': rigid['bevun'], 'geometry_mismatch': rigid['bhash'], 'base_map': rigid['bamap'], 'stream_failed': rigid['bsf'],
                       'kept_empty': rigid['bempty'], 'failed': rigid['bfail'], 'parts_new': rigid['pnew'], 'parts_bound': rigid['pbind'], 'moved': rigid['moved']}}
    try:
        pool['budget']['skipped_records_frame'] = _ar_u32s('seam_skip', 1)[0]
    except HwError: pass
    try:   # task 059: skinned + first person; const = LV-S constant rows uploaded (slots hw 39..57)
        skin = dict(zip(SM_KST, _ar_u32s('seam_kst', len(SM_KST))))
        skin['cpu_mean_us'] = round(skin['us'] / skin['frames'], 1) if skin['frames'] else None
        skin['slots'] = list(SM_LVS_SLOTS)
    except HwError: skin = None
    try:   # task 064: the read probe (seam cmd mode=vbprobe): cycles per read, first / second pass, Halo's model VB vs the SEAM table pool
        vp = _ar_u32s('seam_vbp', 8)
        vbprobe = {'n': vp[0], 'frame': vp[7], 'vb': '0x%08x' % vp[5], 'table': '0x%08x' % vp[6],
                   'vb_cyc_per_read': [round(vp[1] / vp[0], 1), round(vp[2] / vp[0], 1)], 'table_cyc_per_read': [round(vp[3] / vp[0], 1), round(vp[4] / vp[0], 1)]} if vp[0] else None
    except HwError: vbprobe = None
    try:   # task 064: P6 counters (seam set mode=pmc v=1): per frame, PMC0 = L2 lines in, PMC1 = its event (default 0x60 BUS_REQ_OUTSTANDING; pmc1 pokes another)
        pm = _ar_u32s('seam_pmv', 16); q = lambda i: pm[i] | pm[i + 1] << 32; fr = q(0)
        pmc = {'frames': fr, 'pmc1_event': '0x%04x' % pm[14] if pm[14] else 'boot (0x0060)',
               'frame': {'l2_lines': round(q(2) / fr, 1), 'pmc1': round(q(4) / fr, 1)}, 'rigid_sel': {'l2_lines': round(q(6) / fr, 1), 'pmc1': round(q(8) / fr, 1)},
               'skin_sel': {'l2_lines': round(q(10) / fr, 1), 'pmc1': round(q(12) / fr, 1)}} if fr else None
    except HwError: pmc = None
    for k in ('H', 'vote'): bst[k] = _s32(bst[k])
    try:   # task 102: the hook's rest by cause (us mean / max per frame; other = rest minus the causes: state save / restore, the BSP set, stats)
        rb = _ar_u32s('seam_rbk', 1 + 2 * len(SM_RBK))
        rest = {'frames': rb[0], **{k: {'mean': round(rb[1 + 2 * i] / rb[0], 1) if rb[0] else None, 'max': rb[2 + 2 * i]} for i, k in enumerate(SM_RBK)}}
    except HwError: rest = None
    try: hook_max_frame = seam_hook_max_decode(_ar_u32s('seam_hmax', len(SM_HMAX)))
    except HwError: hook_max_frame = None
    try: skin_timing = seam_skin_timing_decode(_ar_u32s('seam_skt', len(SM_SKT)))
    except HwError: skin_timing = None
    try: hook_wait = dict(zip(SM_WAIT, _ar_u32s('seam_wait', len(SM_WAIT))))
    except HwError: hook_wait = None
    try: culler_timing = dict(zip(SM_CULLER, _ar_u32s('seam_culler', len(SM_CULLER))))
    except HwError: culler_timing = None
    sp = _ar_u32s('seam_sp', 20); cpu = _ar_u32s('seam_cpu', 9); fv = [_u2f(x) for x in _ar_u32s('seam_fv', 20)]
    spans = {}
    for k, nm in SM_SPANS.items():
        n, sm_, mn, mx = sp[4 * k:4 * k + 4]
        if n: spans[nm] = {'n': n, 'sum': sm_, 'min': mn, 'max': mx, 'mean': round(sm_ / n, 1)}
    mean = lambda a, n: round(a / n, 1) if n else None
    # task 072: hierarchical rejection (rigid clusters) at a glance. candidates = edges of the selected nodes' full passes (tested + under the length
    # LOD + never touched); rejected_pct = never touched / candidates; list frames (tchit) are not in it (they walk their list: tcskip)
    hc = rigid['test'] + rigid['lods'] + rigid['hskip']
    hier = {'off': pk['hoff'], 'clusters': rigid['hcl'], 'all_front': rigid['hfront'], 'all_back': rigid['hback'], 'frustum': rigid['hout'],
            'uniform_pct': round(100.0 * (rigid['hfront'] + rigid['hback']) / rigid['hcl'], 1) if rigid['hcl'] else None,
            'edges_touched': rigid['test'], 'edges_never_touched': rigid['hskip'], 'rejected_pct': round(100.0 * rigid['hskip'] / hc, 1) if hc else None,
            'faces_not_computed': rigid['hface'], 'select_us_per_frame': round(rigid['ussel'] / rigid['frames'], 1) if rigid['frames'] else None}
    out = dict(pk, on=on, st=st, build=bst, rigid=rigid, pool=pool, hier=hier, skin=skin, skin_timing=skin_timing, hook_wait=hook_wait, culler_timing=culler_timing, vbprobe=vbprobe, pmc=pmc, spans=spans, spike=seam_spike(), hook_max_frame=hook_max_frame,
               probe_state=SM_PROBE_STATE.get(st['probe'], st['probe']), sweep_state=SM_PROBE_STATE.get(st['sweep'], st['sweep']),
               cpu_us={'frames': cpu[0], 'hook_mean': mean(cpu[1], cpu[0]), 'gather_mean': mean(cpu[2], cpu[5]), 'select_mean': mean(cpu[3], cpu[5]),
                       'hook_max': cpu[4], 'n': cpu[5], 'gather_max': cpu[6], 'select_max': cpu[7], 'rest_max': cpu[8]}, rest=rest,
               vchk={'xy': fv[0], 'z': fv[1], 'a': fv[2], 'b': fv[3]}, rows=[[round(x, 7) for x in fv[4 + 4 * i:8 + 4 * i]] for i in range(4)],
               linewidth=round(_u2f(st['linewidth']), 4), lines_mean=round(st['lines_sum'] / st['runs'], 1) if st['runs'] else None)
    try:   # task 078 r1: the GEAA BUDGET (replaces task 056's SEAM ADAPTIVE block): level, frame vs target, why, eligible / shed per class, floor hits, cost
        try: mhz = _ar_u32s('gov_tsc_us', 1)[0] or 733
        except HwError: mhz = 733
        out['budget'] = seam_budget_decode(_ar_u32s('seam_sbs', len(SM_SBS)), mhz)
        out['budget']['pokes'] = {n: pk.get(n) for n in ('sbud',) + SM_SBPOKES}
        try:                                                          # task 078c: the governor's side (gov.c, every flavour)
            g = {n: _ar_u32s(n, 1)[0] for n in ('gov_sb_left', 'gov_sb_steps', 'gov_seam_hyw', 'gov_seam_hyf', 'gov_seam_path')}
            out['budget']['governor'] = {'left': g['gov_sb_left'], 'steps': g['gov_sb_steps'],
                                         'hybrid': {'want_now': g['gov_seam_hyw'], 'frames_would_use': g['gov_seam_hyf'], 'path': 'hybrid' if g['gov_seam_path'] else 'cpu'}}
        except HwError: pass
    except HwError: out['budget'] = None
    try:   # task 100: S-HYB
        hp = {}
        for n in SM_HYPOKES:
            try: hp[n] = _ar_u32s('seam_' + n, 1)[0]
            except HwError: pass
        out['hybrid'] = seam_hyb_decode(_ar_u32s('seam_hyc', len(SM_HYC)), hp)
    except HwError: out['hybrid'] = None
    try: out['contrast'] = seam_contrast_decode(_ar_u32s('seam_cst', len(SM_CST)), pk.get('ctr', 5 << 24))
    except HwError: out['contrast'] = None
    try:   # task 068 round 6: per grid mode (GPU per downsample / pass frame; penalty changes per weighted object per second at 30 fps)
        gm = _ar_u32s('seam_cgm', 24); fm = _ar_u32s('seam_cfm', 16); pm = {}
        for i, nm in enumerate(SM_CGRID):
            n, su, mx = gm[3 * i:3 * i + 3]; fl, rec = fm[2 * i:2 * i + 2]
            if n or rec: pm[nm] = {'gpu_us': {'n': n, 'mean': round(su / n, 1) if n else None, 'max': mx}, 'pen_changes': fl, 'records': rec,
                                   'changes_per_object_s': round(fl * 30.0 / rec, 3) if rec else None}
        out['contrast']['per_mode'] = pm
    except (HwError, TypeError, IndexError): pass
    try: out['patch_183fb5'] = _peek(SM_PATCH, 2).hex()
    except HwError: out['patch_183fb5'] = None
    try:
        vs = vsm_status(); out['vsm'] = {k: vs[k] for k in ('calls', 'win_nonzero', 'win_eq_shadow', 'shadow_live')}
    except HwError: out['vsm'] = None
    log('hw', 'seam', {'op': 'status'}, out); return out


# ------------------------------------------------------------------------------------------------ task 106a frame attribution
# Console side: src/pf.c (buckets, us per frame; means / maxima of the governor's last 0.5 s window), src/gov.c (GPU idle split, the lever
# registry lr_tab + its measured-gain slots lr_gain). Coarse buckets in every flavour, the fine ones in telem builds (pf_nsite 23).
PF_Q_TICK = 4                                    # src/pf_q.h: the id of the TICK quantity in every flavour (the ids of the frame block follow in the legacy bucket order)
PF_Q_FRAME_CPU, PF_Q_FRAME_WALL, PF_Q_GPU_WAITED = 1, 2, 3   # the three frame rows before TICK (pf.c PFI_*)
FA_COARSE = ('tick', 'ai', 'obj', 'fx_frame', 'geaa')
FA_FINE = ('fpu_ctl', 'obj_flags', 'timers', 'players_before', 'effects_tick', 'player_control', 'first_person', 'game_engine', 'scripts_hs',
           'object_list', 'players_after', 'player_msgs', 'obj_type_update', 'sound', 'net_game', 'net_frame', 'director', 'observer')
FA_DERIVED = ('cull', 'interp', 'gov', 'light_clip', 'rest')
FA_DERIVED_TEL = ('seam_records', 'dev', 'tick_other')
# where each bucket sits (parent = the bucket it is inside of; None = a top-level part of the frame CPU; 'excluded' = not in cpu_us)
FA_PARENT = {'ai': 'tick', 'obj': 'tick', 'fpu_ctl': 'tick', 'obj_flags': 'tick', 'timers': 'tick', 'players_before': 'tick', 'effects_tick': 'tick',
             'player_control': 'tick', 'first_person': 'tick', 'game_engine': 'tick', 'scripts_hs': 'tick', 'object_list': 'tick', 'players_after': 'tick',
             'player_msgs': 'tick', 'tick_other': 'tick', 'obj_type_update': 'obj', 'light_clip': 'rest', 'seam_records': 'geaa', 'dev': 'excluded'}   # (#341: GEAA = the hook + the record path: seam_records is INSIDE geaa, not rest)
FA_GROUP = {'ai': 'AI', 'obj': 'objects (physics / collision / node matrices)', 'obj_type_update': 'objects (physics / collision)', 'fx_frame': 'effects / particles',
            'effects_tick': 'effects / particles', 'sound': 'sound', 'scripts_hs': 'scripts (hs)', 'net_game': 'networking', 'net_frame': 'networking',
            'players_before': 'players (incl. network client queues)', 'players_after': 'players', 'player_control': 'players', 'first_person': 'players',
            'player_msgs': 'players', 'game_engine': 'game engine', 'geaa': 'mod: GEAA', 'cull': 'mod: culler', 'interp': 'mod: interpolation',
            'gov': 'mod: governor', 'tick_other': 'game tick (other)', 'light_clip': 'mod: light clip', 'dev': 'dev: telemetry / diagnostics', 'rest': 'render + other'}
LR_NAMES = ('light_clip', 'light_radius', 'decal_lod', 'resolution', 'object_detail', 'geaa_budget', 'interpolation', 'particles', 'tick_detail',
            'ai_detail', 'geaa_path_shyb', 'culler_path')
LR_VIS = ('none', 'lod', 'visible')
GM_NAMES = ('WB', 'SKY', 'PREP', 'OBJ', 'BSP1', 'FLR', 'LGT', 'DC1', 'SHD', 'DC2', 'SPL', 'P1', 'P2', 'P3', 'P4', 'TRS', 'P6', 'FXP', 'TR1', 'WAT',
            'TR2', 'FOG', 'POST', 'SCOPEA', 'SCOPEB', 'PRESENT')


def pf_qid(dev):
    """quantity name -> id of src/pf_q.h for a release / playtest (dev False) or a dev flavour (telem, ptagent, study: dev True; the study-only rows are not counted).
    Ids are dense per flavour: the rows at or below the tier, counted from 1 in list order.
    STUDY rows are not counted (the study-only rows sit AFTER the LIVE marker today, so no GPU / page row has an id that depends on them). A STUDY row added BEFORE the LIVE marker
    would shift every id above it in the study flavour only: then count it here (dev=True with the study flag) as tests/pf_ids.py level() does."""
    ids, n = {}, 0
    for m in re.finditer(r'^\s*X\((\w+),\s*(\w+),', open(os.path.join(os.path.dirname(os.path.abspath(__file__)), '..', 'src', 'pf_q.h')).read(), re.M):
        if m.group(2) in ('REL', 'PLAY') or (dev and m.group(2) == 'DEV'):
            n += 1; ids[m.group(1)] = n
    return ids


def fa_names(nsite):
    return list(FA_COARSE) + (list(FA_FINE) if nsite > len(FA_COARSE) else []) + list(FA_DERIVED) + (list(FA_DERIVED_TEL) if nsite > len(FA_COARSE) else [])


def fa_decode(rd):
    """rd(sym, n) -> n u32s. The frame attribution as JSON: buckets (mean / max / last us, share of the frame CPU, parent, group), the
    groups the owner asked for, the GPU phases + idle split, the SEAM split (telem), the lever registry with its measured gains"""
    nsite, nbk = rd('pf_nsite', 1)[0], rd('pf_nbk', 1)[0]
    names = fa_names(nsite)
    if len(names) != nbk: raise HwError('fa layout: %d buckets, this tool knows %d (update tools/hw.py FA_*)' % (nbk, len(names)))
    pq = lambda sym, n: rd(sym, PF_Q_TICK + n)[PF_Q_TICK:]          # the quantity arrays from the id of TICK, the legacy bucket order
    mean, mx, last = pq('pf_mean', nbk), pq('pf_max', nbk), pq('pf_us', nbk)
    pm = rd('pf_mean', PF_Q_TICK)
    n, fr, cpu, gw, win = rd('pf_n', 1)[0], pm[PF_Q_FRAME_WALL], pm[PF_Q_FRAME_CPU], pm[PF_Q_GPU_WAITED], rd('pf_win', 1)[0]
    pct = lambda v: round(100.0 * v / cpu, 1) if cpu else None
    bk = {nm: {'mean_us': mean[i], 'max_us': mx[i], 'last_us': last[i], 'pct_cpu': pct(mean[i]), 'in': FA_PARENT.get(nm), 'group': FA_GROUP.get(nm)}
          for i, nm in enumerate(names)}
    top = sum(v['mean_us'] for k, v in bk.items() if v['in'] is None and k != 'rest')
    groups = {}
    for k, v in bk.items():                           # owner's groups: leaf buckets only (a parent is not added on top of its children)
        if v['group'] is None or k in ('obj',) and 'obj_type_update' in bk: continue
        if k == 'tick': continue
        groups[v['group']] = groups.get(v['group'], 0) + v['mean_us']
    if 'tick_other' not in bk: groups['game tick (other)'] = max(0, bk['tick']['mean_us'] - bk['ai']['mean_us'] - bk['obj']['mean_us'])
    if 'obj_type_update' in bk: groups['objects (node matrices / attachments / rest)'] = max(0, bk['obj']['mean_us'] - bk['obj_type_update']['mean_us'])
    gq = pf_qid(nsite > len(FA_COARSE))                        # the idle split and the busy estimate are rows of the registry (S5b #350): sample means in pf_mean / pf_max
    gi_mean, gi_max = rd('pf_mean', gq['GPU_STARVE'] + 3)[gq['GPU_STARVE']:], rd('pf_max', gq['GPU_STARVE'] + 3)[gq['GPU_STARVE']:]
    gi_n, gi_wk, gi_busy = rd('pf_gi_n', 1)[0], rd('pf_gi_wk', 1)[0], rd('pf_mean', gq['GPU_BUSY'] + 1)[gq['GPU_BUSY']]
    try: ph = rd('gph_avg', 25)
    except HwError: ph = None
    out = {'window': {'frames': n, 'frame_us': fr, 'cpu_us': cpu, 'gpu_wait_us': gw, 'windows_closed': win,
                      'check_sum_us': top + bk['rest']['mean_us'], 'note': 'top-level buckets + rest = cpu_us (per frame, exact; means may differ by rounding)'},
           'buckets': bk, 'groups_us': dict(sorted(groups.items(), key=lambda x: -x[1])),
           'gpu': {'phases_us': dict(zip(GM_NAMES, ph)) if ph else None, 'busy_us': gi_busy, 'samples': gi_n,
                   'idle_us': {'starve': {'mean': gi_mean[0], 'max': gi_max[0]}, 'pace': {'mean': gi_mean[1], 'max': gi_max[1]},
                               'flip': {'mean': gi_mean[2], 'max': gi_max[2]}},
                   'worst_starve_marker': 'LM' if gi_wk == 255 else GM_NAMES[gi_wk] if gi_wk < len(GM_NAMES) else gi_wk,
                   'not_split': 'readback stalls vs CPU still building (both STARVE: the worst marker names the phase); mode-switch / capture waits'}}
    ov = {}                                           # S5b (#350): the overlay's own cost (pf rows OVL_CPU / OVL_GPU in release, OVL_FMT in dev); zeros when the overlay is off
    for nm in ('OVL_CPU', 'OVL_FMT'):
        if nm in gq: ov[nm.lower() + '_us'] = {'mean': rd('pf_mean', gq[nm] + 1)[gq[nm]], 'max': rd('pf_max', gq[nm] + 1)[gq[nm]], 'last': rd('pf_us', gq[nm] + 1)[gq[nm]]}
    ov['ovl_gpu_us'] = {'mean': rd('pf_mean', gq['OVL_GPU'] + 1)[gq['OVL_GPU']]}   # (S5c: the governor-window mean per read-back sample, pf_wsamples; the period sums pf_ps / pf_pn are the OLD page's and nobody clears them under the new one)
    out['overlay'] = ov
    try:                                              # telem: the GEAA hook's own split (cumulative since `seam cmd stats clear`)
        c = rd('seam_cpu', 9); rb = rd('seam_rbk', 1 + 2 * len(SM_RBK)); m_ = lambda a, b: round(a / b, 1) if b else None
        out['geaa'] = {'hook_mean_us': m_(c[1], c[0]), 'gather_mean_us': m_(c[2], c[5]), 'select_mean_us': m_(c[3], c[5]), 'hook_max_us': c[4],
                       'rest_mean_us': {k: m_(rb[1 + 2 * i], rb[0]) for i, k in enumerate(SM_RBK)}, 'frames': c[0], 'contrast_mean_us': m_(rb[1 + 2 * SM_RBK.index('ctr')], rb[0])}
    except HwError: out['geaa'] = None
    try:                                              # dev (#327): Q_PFOVH = the meters' own cost per frame (stamps x the cost of one stamp); its id follows the legacy buckets
        out['meter_overhead'] = {'q': 'PFOVH', 'mean_us': pq('pf_mean', nbk + 1)[nbk], 'max_us': pq('pf_max', nbk + 1)[nbk], 'last_us': pq('pf_us', nbk + 1)[nbk],
                                 'stamps_last_frame': rd('pf_stamps_last', 1)[0], 'stamps_obj_rect0_last_frame': rd('pf_stamps_rect_last', 1)[0], 'cycles_per_stamp': rd('pf_stamp_cy', 1)[0]}
    except HwError: out['meter_overhead'] = None
    nl = rd('lr_ntab', 1)[0]; raw = b''.join(struct.pack('<I', x) for x in rd('lr_tab', 3 * nl)); graw = b''.join(struct.pack('<I', x) for x in rd('lr_gain', 4 * nl))
    try: walk = {b & 15 for b in b''.join(struct.pack('<I', x) for x in rd('lr_ord', 3))[:12] if (b & 15) < nl}   # task 106e: levers the governor may step
    except HwError: walk = None
    lv = []
    for i in range(nl):
        # q_: the lever's quantity id (src/pf_q.h, #327; 0 = none); the ids from TICK on are the legacy bucket order
        fam, idx, cost, adds, vis, q_, ph_ = struct.unpack_from('<6B2xI', raw, 12 * i); g = struct.unpack_from('<6h2H', graw, 16 * i)
        ct = lambda m: [x for b2, x in ((1, 'cpu'), (2, 'gpu'), (4, 'memory')) if m & b2]
        lv.append({'lever': LR_NAMES[i] if i < len(LR_NAMES) else i, 'family': ('gov', 'lossy_cpu', 'path')[fam] if fam < 3 else fam, 'slot': idx,
                   'saves': ct(cost), 'adds': ct(adds), 'visual': LR_VIS[vis] if vis < 3 else vis,
                   'buckets': [names[q_ - PF_Q_TICK]] if PF_Q_TICK <= q_ < PF_Q_TICK + nbk else [],
                   'gpu_phases': [GM_NAMES[k] for k in range(25) if ph_ >> k & 1] if ph_ != 0x1FFFFFF else ['all'],
                   'in_walk': None if walk is None else i in walk,
                   'measured': {'samples': g[6], 'last': {'cpu_us': g[0], 'gpu_us': g[1], 'buckets_us': g[2]}, 'ema': {'cpu_us': g[3], 'gpu_us': g[4], 'buckets_us': g[5]}}})
    out['levers'] = lv
    ip = bk['interp']                                 # task 106e (owner 11-16): what interpolation costs, per frame - the governor never sheds it
    out['interpolation'] = {'mean_us': ip['mean_us'], 'max_us': ip['max_us'], 'last_us': ip['last_us'], 'pct_cpu': ip['pct_cpu'],
                            'governor': 'never shed (owner 11-16)' if walk is not None and LR_NAMES.index('interpolation') not in walk else 'in the lever walk',
                            'note': 'ip_tick + ip_begin + ip_end (gov_cyc_ip -> pf.c PQ_IP), window mean / max of the governor window'}
    out['governor'] = gov_why_decode(rd, names)
    return out


# task 106b: why the governor did each step (src/gov.c: the measured-gain judge gov_jg_*, the reachability gov_reach* / gov_unr, the lever order
# table lr_ord the owner ranks, telem: the why ring gov_whyr). States: tools/telem_parse.py STATE.
GOV_STATE = {0: 'idle', 1: 'kept', 2: 'reverted', 3: 'shed', 4: 'over/nothing left', 5: 'restore', 6: 'chain', 7: 'cpu back (gpu-bound)',
             8: 'visible back (cpu-bound)', 9: 'res down', 10: 'res up', 11: 'res up undone', 12: 'cpu shed + res down', 13: 'lossy cpu shed',
             14: 'lossy cpu back', 15: 'lossy cpu undone', 16: 'lossy back held (no room)', 17: 'path switch pending (no shed)', 18: 'geaa re-verify',
             19: 'out of reach: give back', 20: 'out of reach: settled'}
GOV_VERDICT = ('no gain (reverted)', 'gain (kept)', 'no own measure (frame rule)')


def gov_why_decode(rd, names=None):
    """the governor's last judged step, reachability, lever order and (telem) the why ring; None on a build without them (pre-106b)"""
    try:
        jg = {k: rd('gov_jg_' + k, 1)[0] for k in ('lever', 'own', 'band', 'gain', 'vd', 'lim', 'nz')}
        reach = {k: rd(k, 1)[0] for k in ('gov_reach', 'gov_reach_c', 'gov_reach_g', 'gov_unr', 'gov_unr_n', 'gov_last_state', 'gov_last_lr')}
        ordb = b''.join(struct.pack('<I', x) for x in rd('lr_ord', 3))[:12]
    except HwError: return None
    lname = lambda i: LR_NAMES[i] if i < len(LR_NAMES) else None
    sg = lambda v: v - (1 << 32) if v & 0x80000000 else v
    out = {'state': GOV_STATE.get(reach['gov_last_state'], reach['gov_last_state']), 'last_lever': lname(reach['gov_last_lr']),
           'out_of_reach': bool(reach['gov_unr']), 'out_of_reach_switches': reach['gov_unr_n'],
           'best_reachable_us': reach['gov_reach'] or None, 'best_reachable_cpu_us': reach['gov_reach_c'] or None, 'best_reachable_gpu_us': reach['gov_reach_g'] or None,
           'reach_note': 'best reachable limit = max(CPU - CPU levers left, GPU - GPU levers left), measured gains else priors; None = not judged',
           'last_judged': {'lever': lname(jg['lever']), 'own_baseline_us': jg['own'], 'band_us': jg['band'], 'gain_per_step_us': sg(jg['gain']),
                           'verdict': GOV_VERDICT[jg['vd']] if jg['vd'] < 3 else jg['vd'], 'limit_before_us': jg['lim'], 'frame_noise_us': jg['nz']},
           'order': [{'rank': b >> 4, 'lever': lname(b & 15)} for b in sorted(ordb, key=lambda b: (b >> 4, list(ordb).index(b))) if (b & 15) < len(LR_NAMES)]}   # (106e: 0xFF = unused row)
    try:
        n = rd('gov_whyn', 1)[0]; raw = b''.join(struct.pack('<I', x) for x in rd('gov_whyr', 128))
    except HwError: n = None
    if n is not None:
        recs = []
        for k in range(max(0, n - 32), n):
            st, lv, fl, seq, own, band, gain, reach_, lim, tgt = struct.unpack_from('<4B2Hh3H', raw, 16 * (k % 32))
            recs.append({'window': seq, 'state': GOV_STATE.get(st, st), 'lever': lname(lv), 'bound': ('cpu', 'gpu')[(fl & 3) - 1] if fl & 3 in (1, 2) else None,
                         'out_of_reach': bool(fl & 4), 'verdict': GOV_VERDICT[fl >> 4] if fl >> 4 < 3 else fl >> 4, 'own_baseline_us': own, 'band_us': band,
                         'gain_per_step_us': gain, 'best_reachable_us': reach_ or None, 'limit_us': lim, 'target_us': tgt})
        out['why'] = recs
    return out


# task 147b: culler v2 stage V0 (src/dev/cv0.c, TELEM builds: telem / study / ptagent). cv0_st layout = the APPEND-ONLY C enum (cv0_layout_check;
# the deleted emu_t0d compared). Pokes: cv0_on bits 1 = cost split (exclusive scopes of every culler entry point), 2 = GPU position at E + the
# four fences per frame; cv0_reset 1 = fresh window at the next frame end; cv0_hold 1 = freeze (cv0_held 1 once frozen) for a consistent read.
CV0 = {'N': 1048, 'TL': 984, 'TLN': 1016, 'CAT': 1, 'RAST': 25, 'CBSP': 26, 'CSCN': 27, 'CHIZ': 28, 'CENV': 29, 'MTR': 30, 'TOT_HIST': 31, 'RS_HIST': 71, 'TOT_MAX': 91,
       'WIN': 92, 'RTRIS': 93, 'PTRIS': 94, 'POS': 96, 'LAT': 216, 'LND': 376, 'STALL': 536, 'TAIL': 576, 'BEH': 616, 'PC': 744, 'GEN': 808,
       'SLK': 824}
CV0_CATS = ('out', 'frame', 'restore', 'walk', 'bsp', 'scn', 'hiz', 'screc', 'early', 'ranges', 'envd', 'sub', 'chk', 'obj', 'part', 'decal',
            'ptl', 'fx', 'light', 'shadow', 'sky', 'hybrid', 'spare22', 'spare23')
CV0_PC = ('e', 'res', 'never', 'preflip', 'idle', 'lsum', 'lndsum', 'slk_n', 'slk_sum', 'rdy', 'rdy_nd', 'tailsum', 'tail_n', 'stallsum', 'order', 'lmax')
CV0_GEN = ('armed', 'busy', 'noe', 'refused', 'nopos', 'gcal', 'k', 'pm', 'cls', 'norec', 'frames', 'spare')
CV0_CLASS = ('cpu_bound', 'gpu_bound', 'balanced', 'no_estimate')
CV0_GROUPS = {'raster': ('bsp', 'scn'), 'walk': ('walk',), 'level_cull': ('early', 'ranges', 'envd', 'sub', 'chk'),
              'tests': ('obj', 'part', 'decal', 'ptl', 'fx', 'light', 'shadow'), 'other': ('frame', 'restore', 'hiz', 'screc', 'sky')}
CV0_D11 = 25.0                                     # design D11: raster share of the culler cost, % (HYBRID removes only the raster)


def cv0_tl_names():
    return ['GM_%s' % n for n in GM_NAMES] + ['before Present', 'after Present (frame)', 'E (render_windows)', 'BSP1 list known (occ_frame)',
                                             'first cull_ranges', 'spare']


def cv0_pos_names():
    return ['idle (GET == PUT)', 'before N (still N-1)'] + ['N:%s' % n for n in GM_NAMES] + ['N:Present (flip + FLIP_STALL)', 'N+1 before E']


def _hq(h, binw, q):
    """quantile of a histogram (bin centre; the last bin is open: its lower edge)"""
    n = sum(h)
    if not n: return None
    t, c = q * n, 0
    for i, v in enumerate(h):
        c += v
        if c >= t: return binw * i + (binw / 2.0 if i < len(h) - 1 else 0)
    return None


def cv0_decode(rd):
    """rd(sym, n) -> n u32s. The V0 measurements of one window: the culler cost split (native us / frame) with the D11 verdict, the GPU
    position at E, the E fence latency today and with D-STALL (estimated), readiness at the first cull_ranges, per load class"""
    st = list(rd('cv0_st', CV0['N']))
    f = st[0]
    m = lambda v: round(v / 16.0 / f, 1) if f else None
    cats = {n: m(st[CV0['CAT'] + i]) for i, n in enumerate(CV0_CATS) if i and not n.startswith('spare')}
    tot = round(sum(v for v in cats.values() if v), 1) if f else None
    groups = {g: round(sum(cats[c] or 0 for c in cs), 1) for g, cs in CV0_GROUPS.items()} if f else {}
    share = round(100.0 * groups['raster'] / tot, 1) if f and tot else None
    th = st[CV0['TOT_HIST']:CV0['TOT_HIST'] + 40]; rs = st[CV0['RS_HIST']:CV0['RS_HIST'] + 20]
    if share is None: d11 = 'no frames with a culler window (cv0_on bit 1 off, culler off or not in game)'
    elif share > CV0_D11: d11 = 'raster > 25 %% of the culler cost (%.1f %%): HYBRID (V1..V4) worth pursuing' % share
    else: d11 = 'raster <= 25 %% of the culler cost (%.1f %%): shift effort to the CPU-optimisation track (a) before V1' % share
    split = {'frames': f, 'categories_us': cats, 'groups_us': groups, 'total_us': tot, 'raster_share_pct': share, 'd11': d11,
             'raster_inner_us': m(st[CV0['RAST']]), 'bsp_setup_us': round((cats.get('bsp') or 0) - (m(st[CV0['RAST']]) or 0), 1) if f else None,
             'meter_us': m(st[CV0['MTR']]), 'meter_parts_us': {k: m(st[CV0[k.upper()]]) for k in ('cbsp', 'cscn', 'chiz', 'cenv')},
             'meter_coverage_pct': round(100.0 * m(st[CV0['MTR']]) / tot, 1) if f and tot else None,
             'total_p50_us': _hq(th, 250, 0.5), 'total_p90_us': _hq(th, 250, 0.9), 'total_max_us': st[CV0['TOT_MAX']],
             'raster_share_p10_pct': _hq(rs, 5, 0.1), 'raster_share_p50_pct': _hq(rs, 5, 0.5), 'raster_share_p90_pct': _hq(rs, 5, 0.9),
             'windows_per_frame': round(st[CV0['WIN']] / f, 2) if f else None, 'occluder_tris_per_frame': round(st[CV0['RTRIS']] / f) if f else None,
             'level_tris_tested_per_frame': round(st[CV0['PTRIS']] / f) if f else None,
             'note': 'native TSC us (mod code runs at native speed even at g_slow_pm 1910: stock ~x1.87, design F5); exclusive per entry point; '
                     'raster = bsp (vproj + raster of BSP occluders) + scn (scenery raster) = what HYBRID removes; clr_fix / asm glue not scoped'}
    pn = cv0_pos_names(); npc = len(CV0_PC)
    gpu = {}
    for c, cn in enumerate(CV0_CLASS):
        pc = dict(zip(CV0_PC, st[CV0['PC'] + c * npc:CV0['PC'] + (c + 1) * npc]))
        pos = st[CV0['POS'] + c * 30:CV0['POS'] + (c + 1) * 30]
        lat = st[CV0['LAT'] + c * 40:CV0['LAT'] + (c + 1) * 40]; lnd = st[CV0['LND'] + c * 40:CV0['LND'] + (c + 1) * 40]
        slk = st[CV0['SLK'] + c * 40:CV0['SLK'] + (c + 1) * 40]; beh = st[CV0['BEH'] + c * 32:CV0['BEH'] + (c + 1) * 32]
        if not pc['e'] and not sum(pos): continue
        r_, sn = pc['res'], pc['slk_n']
        npos = sum(pos)
        gpu[cn] = {'e_points': pc['e'], 'resolved': r_, 'never_landed': pc['never'],
                   'idle_at_e_pct': round(100.0 * pc['idle'] / pc['e'], 1) if pc['e'] else None,
                   'gpu_before_flip_at_e_pct': round(100.0 * pc['preflip'] / r_, 1) if r_ else None,
                   'latency_us': {'mean': round(pc['lsum'] / r_) if r_ else None, 'p50': _hq(lat, 1000, .5), 'p90': _hq(lat, 1000, .9), 'max': pc['lmax']},
                   'latency_dstall_est_us': {'mean': round(pc['lndsum'] / r_) if r_ else None, 'p50': _hq(lnd, 1000, .5), 'p90': _hq(lnd, 1000, .9)},
                   'slack_e_to_cull_ranges_us': {'n': sn, 'mean': round(pc['slk_sum'] / sn) if sn else None, 'p10': _hq(slk, 1000, .1)},
                   'ready_at_cull_ranges_pct': round(100.0 * pc['rdy'] / sn, 1) if sn else None,
                   'ready_at_cull_ranges_dstall_pct': round(100.0 * pc['rdy_nd'] / sn, 1) if sn else None,
                   'tail_after_gm_post_us': round(pc['tailsum'] / pc['tail_n']) if pc['tail_n'] else None,
                   'flip_stall_us': round(pc['stallsum'] / r_) if r_ else None, 'order_faults': pc['order'],
                   'position_pct': {pn[i]: round(100.0 * v / npos, 1) for i, v in enumerate(pos) if v} if npos else {},
                   'before_gm_post_pct': round(100.0 * sum(pos[1:2 + 22]) / npos, 1) if npos else None,
                   'hist_latency_1ms': lat, 'hist_latency_dstall_1ms': lnd, 'hist_slack_1ms': slk, 'hist_backlog_16kb': beh, 'hist_position': pos}
    gen = dict(zip(CV0_GEN, st[CV0['GEN']:CV0['GEN'] + len(CV0_GEN)]))
    tln = st[CV0['TLN']:CV0['TLN'] + 32]
    tl = {cv0_tl_names()[i]: round(st[CV0['TL'] + i] / float(n)) for i, n in enumerate(tln) if n and i < 31}
    return {'split': split, 'gpu_at_e': gpu, 'hist_flip_stall_500us': st[CV0['STALL']:CV0['STALL'] + 40],
            'hist_tail_250us': st[CV0['TAIL']:CV0['TAIL'] + 40], 'general': gen,
            'timeline_us': dict(sorted(tl.items(), key=lambda x: x[1])), 'timeline_note': 'owner 147c D8: mean wall us since the previous frame\'s after-Present point (at g_slow_pm 1910 = the stock simulation incl. burns at the markers); first occurrence per frame, window 0',
            'note_gpu': 'E = CALL render_windows @0xBCCC9; latency = fence at E (today: behind N\'s FLIP_STALL); dstall_est = max(0, stamp right '
                        'before N\'s Present - E submit) = the latency with the stall moved behind the E pass (D2, estimated: not switched); slack and '
                        'readiness use the wall time E -> first occ_cull_ranges (at g_slow_pm 1910 that wall time is the stock simulation)'}


def cv0(op, v=None):
    """cv0 status | on v=BITS | reset | hold | release"""
    need()
    syms = {k: _resolve(k)[0] for k in ('cv0_on', 'cv0_reset', 'cv0_hold', 'cv0_held')}
    pk = lambda k, x: poke(syms[k], struct.pack('<I', x).hex())
    if op == 'on':
        if v is None: raise HwError('cv0 on v=BITS (1 split, 2 GPU at E, 3 both, 0 off)')
        with _Sent('cv0 on'): pk('cv0_on', int(v, 0))
        return {'cv0_on': int(v, 0)}
    if v is not None: raise HwError('cv0 %s takes no v=' % op)
    if op == 'reset':
        with _Sent('cv0 reset'): pk('cv0_reset', 1)
        return {'reset': True}
    if op == 'hold':
        with _Sent('cv0 hold'): pk('cv0_hold', 1)
        return {'hold': True}
    if op == 'release':
        with _Sent('cv0 release'): pk('cv0_hold', 0); pk('cv0_reset', 1)
        return {'hold': False, 'reset': True}
    if op == 'status':
        out = cv0_decode(_ar_u32s); out['cv0_on'] = _ar_u32s('cv0_on', 1)[0]; out['held'] = _ar_u32s('cv0_held', 1)[0]
        log('hw', 'cv0', {'op': op}, {'split': out['split'], 'general': out['general']}); return out
    raise HwError('cv0 status | on v=BITS | reset | hold | release')


HYB_ST = (('frames', 1), ('elig', 1), ('not_elig', 8), ('path_cpu', 1), ('path_hyb', 1), ('path_verify', 1), ('pt_head', 1), ('pt_slot', 1),
          ('pt_both', 1), ('slot_armed', 1), ('slot_passed', 1), ('slot_lost', 1), ('slot_nobody', 1), ('slot_stale', 1), ('subfail', 1),
          ('ready', 1), ('late', 1), ('ready_later', 1), ('cam_mismatch', 1), ('used', 1), ('dstall', 1), ('lockouts', 1), ('switches', 1),
          ('submit_us_sum', 1), ('readback_us_sum', 1), ('readback_n', 1), ('lat_us_sum', 1), ('lat_n', 1), ('lat_hist_1ms', 20),
          ('est_cpu_us', 1), ('est_hyb_us', 1), ('tris', 1), ('ranges', 1), ('stale_texels', 1), ('stale_frames', 1), ('v_frames', 1),
          ('v_texels', 1), ('v_unsafe', 1), ('v_unsafe_tiles', 1), ('v_max_dq', 1), ('v_farther', 1), ('v_agree', 1), ('fill_us_sum', 1),
          ('body_dwords', 1))   # src/dev/occ_hyb.c hyb_st (APPEND ONLY), 70 u32
HYB_NE = ('no_culler_window', 'snapshot_stale', 'not_one_3d_window', 'msaa', 'ib_or_map_changed', 'gocc_active', 'no_memory', 'vs_or_camera')
HYB_CODE = ((1, 'head'), (2, 'slot'), (4, 'ready'), (8, 'late'), (0x10, 'lost_race'), (0x20, 'used'), (0x40, 'verify'), (0x80, 'eligible'))
def hyb_decode(rd):
    n = sum(c for _, c in HYB_ST); st = rd('hyb_st', n); out = {}; i = 0
    for name, c in HYB_ST:
        out[name] = list(st[i:i + c]) if c > 1 else st[i]; i += c
    out['not_elig'] = dict(zip(HYB_NE, out['not_elig']))
    rdy = out['ready'] + out['late']
    out['fence_ready_rate'] = round(out['ready'] / float(rdy), 3) if rdy else None
    out['readback_us_mean'] = round(out['readback_us_sum'] / float(out['readback_n']), 1) if out['readback_n'] else None
    out['lat_us_mean'] = round(out['lat_us_sum'] / float(out['lat_n']), 1) if out['lat_n'] else None
    nf = out['path_hyb'] + out['path_verify']
    out['submit_us_mean'] = round(out['submit_us_sum'] / float(nf), 1) if nf else None
    ring = rd('hyb_ring', 16); ri = rd('hyb_ri', 1)[0]
    b = b''.join(struct.pack('<I', x) for x in ring); last = [b[(ri - 1 - k) & 63] for k in range(64)]
    out['last_frames'] = ['+'.join(nm for bit, nm in HYB_CODE if c & bit) or ('cpu' if c == 0 else hex(c)) for c in last[:32]]
    out['note'] = ('per frame (newest first): insertion point head / slot, ready at the deadline (occ_depth) or late (CPU raster fallback), '
                   'lost_race = slot patched while GET reached it (head pass too); verify: v_unsafe must stay 0 (GPU nearer than the CPU raster)')
    return out


def hyb(op, v=None):
    """hyb status | on v=0..3 | fl v=BITS | reset"""
    need()
    pk = lambda k, x: poke(_resolve(k)[0], struct.pack('<I', x).hex())
    if op in ('on', 'fl'):
        if v is None: raise HwError('hyb %s v=N' % op)
        with _Sent('hyb ' + op): pk('hyb_on' if op == 'on' else 'hyb_fl', int(v, 0))
        return {'hyb_' + op: int(v, 0)}
    if v is not None: raise HwError('hyb %s takes no v=' % op)
    if op == 'reset':
        with _Sent('hyb reset'): poke(_resolve('hyb_st')[0], '00' * (4 * sum(c for _, c in HYB_ST)))
        return {'reset': True}
    if op == 'status':
        out = hyb_decode(_ar_u32s); out['hyb_on'] = _ar_u32s('hyb_on', 1)[0]; out['hyb_fl'] = _ar_u32s('hyb_fl', 1)[0]
        log('hw', 'hyb', {'op': op}, {k: out[k] for k in ('path_hyb', 'ready', 'late', 'pt_head', 'pt_slot', 'slot_lost', 'v_unsafe')}); return out
    raise HwError('hyb status | on v=0..3 | fl v=BITS | reset')



# task 163a (BUG-046): the camera-cluster trap, src/dev/trap163.c (telem / study builds; default off). `trap arm` = t163_on 1: snapshot
# at CALL 0x531B0 @0x5D9A8, compare + guard (cluster -> -1) at CALL 0x539C0 @0x5D4AB, the six stock writers logged, loads inside
# render_windows caught. Captures also go to D:\debug.log (hw.py get debug.log). `trap force` = a test: the next v windows see
# cluster t163_force_cl (11) -> one capture, clamped, the frame renders. `trap loadui` = the call the lease release made before D-proc-102
# (agent load_map ui, the suspected BUG-046 trigger); _vpad_handback now cold reboots instead and no longer makes it.
T163_ST = ('windows', 'snapshots', 'captures', 'oor', 'bsp_changed', 'cluster_changed', 'mirror_windows', 'clamped', 'no_snapshot',
           'writer_logs', 'loads', 'loads_in_render', 'debug_log_reports', 'debug_log_skipped', 'armed_renders', 'forced')   # APPEND ONLY
T163_CAP = ('magic', 'kind', 'presents', 'frame', 'ticks', 'window', 'caller', 'in_render', 'snap_valid', 'snap_presents', 'snap_frame',
            'snap_bsp_before', 'snap_bsp', 'snap_cluster', 'snap_count', 'bsp', 'cluster', 'count', 'clamped', 'unlogged', 'cl_site',
            'cl_value', 'cl_frame', 'cl_presents', 'bsp_site', 'bsp_value', 'bsp_frame', 'bsp_presents', 'wring_i', 'lring_i', 'renders',
            'fr_current')                                                                # + 16 stack dwords (trap163.c t163_capture)
T163_KIND = ((1, 'OOR'), (2, 'BSP_CHANGED'), (4, 'CLUSTER_CHANGED'), (8, 'BSP_UNREADABLE'), (0x10, 'LOAD_IN_RENDER'))
T163_SITE = {1: '0x531E1 (-1)', 2: '0x53210 (leaf cluster)', 3: '0x5DB5F (mirror)', 4: '0x5DB7F (mirror restore)',
             5: '0x58D87 (bsp switch)', 6: '0x58492 (scenario unload)', 7: 'forced (t163_force)'}
T163_CALLER = {0x5DB7A: 'mirror window', 0x5DBAC: 'main window', 0: 'load hook'}
def _s32(x): return x - (1 << 32) if x & 0x80000000 else x
def trap_decode(rd):
    st = dict(zip(T163_ST, rd('t163_st', len(T163_ST)))); ci = rd('t163_ci', 1)[0]; caps = []
    ring = rd('t163_cap', 8 * 48)
    for n in range(max(0, ci - 8), ci):
        c = ring[(n & 7) * 48:(n & 7) * 48 + 48]; d = dict(zip(T163_CAP, c[:32]))
        d['n'] = n; d['kinds'] = [nm for b, nm in T163_KIND if c[1] & b]; d['caller'] = T163_CALLER.get(c[6], hex(c[6]))
        for k in ('cluster', 'snap_cluster', 'cl_value'): d[k] = _s32(d[k])
        for k in ('bsp', 'snap_bsp', 'snap_bsp_before', 'bsp_value', 'magic', 'kind'): d[k] = hex(d[k])
        d['cl_site'] = T163_SITE.get(c[20], 'none'); d['bsp_site'] = T163_SITE.get(c[24], 'none')
        notes = []
        if c[19] & 1: notes.append('the cluster value is not the newest logged writer\'s: an alias / DMA / other-thread write')
        if c[19] & 2: notes.append('the BSP pointer is not the newest logged writer\'s: an alias / DMA / other-thread write')
        if c[1] & 0x10: notes.append('a map load / BSP switch ran inside render_windows (task 163 hypothesis 2)')
        if c[18]: notes.append('clamped to -1: the window rendered every cluster (stock camera-outside path)')
        d['notes'] = notes; d['stack'] = [hex(x) for x in c[32:48]]
        caps.append(d)
    wl = rd('t163_wlast', 32)
    writers = {T163_SITE[i]: {'value': _s32(wl[4 * i]) if i not in (5, 6) else hex(wl[4 * i]), 'frame': wl[4 * i + 1],
                              'presents': wl[4 * i + 2], 'n': wl[4 * i + 3]} for i in range(1, 8) if wl[4 * i + 3]}
    lr = rd('t163_lring', 48); li = rd('t163_li', 1)[0]
    loads = [{'reason': 'map load' if e[0] & 0xFF == 1 else 'bsp switch', 'in_render': e[0] >> 8, 'presents': e[1], 'frame': e[2],
              'bsp': hex(e[3]), 'cluster': _s32(e[4])} for e in (lr[6 * ((li + k) & 7):6 * ((li + k) & 7) + 6] for k in range(8)) if e[0]]
    return {'st': st, 'captures_total': ci, 'captures_lost': max(0, ci - 8), 'captures': caps, 'writers_last': writers, 'loads': loads}


T163_FORCE_OOR = 0x7FFF                                                         # task 164: a cluster no BSP has (b30: 56; the old default 11 is valid)
def trap(op, v=None, cl=None):
    """trap status | arm | off | force [v=WINDOWS] [cl=CLUSTER] | reset | logmax v=N | loadui
    force: t163_force_cl = cl first (default T163_FORCE_OOR: always OUT OF RANGE, so the capture is OOR + clamped; the build's
    default 11 is a valid cluster on b30 and only gave CLUSTER_CHANGED, task 164)"""
    need()
    pk = lambda k, x: poke(_resolve(k)[0], struct.pack('<I', x).hex())
    if op == 'arm':
        with _Sent('trap arm'): pk('t163_on', 1)
        return {'t163_on': 1}
    if op == 'off':
        with _Sent('trap off'): pk('t163_on', 0)
        return {'t163_on': 0}
    if op == 'force':
        n = int(v, 0) if v is not None else 1
        if not 1 <= n <= 16: raise HwError('trap force v=1..16 (windows)')
        if not _ar_u32s('t163_on', 1)[0]: raise HwError('trap force: arm it first (trap arm)')
        c = T163_FORCE_OOR if cl is None else int(cl, 0)
        if not 0 <= c <= 0x7FFFFFFF: raise HwError('trap force cl=0..0x7FFFFFFF')
        pk('t163_force_cl', c)                                               # (harmless alone: read only while t163_force > 0)
        with _Sent('trap force'): pk('t163_force', n)
        return {'t163_force': n, 't163_force_cl': c}
    if op == 'logmax':
        if v is None: raise HwError('trap logmax v=N')
        with _Sent('trap logmax'): pk('t163_logmax', int(v, 0))
        return {'t163_logmax': int(v, 0)}
    if v is not None: raise HwError('trap %s takes no v=' % op)
    if cl is not None: raise HwError('trap %s takes no cl= (force only)' % op)
    if op == 'reset':
        with _Sent('trap reset'):
            poke(_resolve('t163_st')[0], '00' * (4 * len(T163_ST)))
            pk('t163_ci', 0); pk('t163_logged', 0)
        return {'reset': True}
    if op == 'loadui':
        if DRY is not None: return {'dry_run': 'load_map ui not sent'}
        agent('load_map', 25, map='ui', timeout=15); ok = _wait_map('ui', _end(40))
        out = {'load_map': 'ui', 'reached_ui': ok}; log('hw', 'trap', {'op': op}, out); return out
    if op == 'status':
        out = trap_decode(_ar_u32s); out['t163_on'] = _ar_u32s('t163_on', 1)[0]; out['in_render'] = _ar_u32s('t163_inr', 1)[0]
        log('hw', 'trap', {'op': op}, {'st': out['st'], 'captures_total': out['captures_total']}); return out
    raise HwError('trap status | arm | off | force [v=WINDOWS] [cl=CLUSTER] | reset | logmax v=N | loadui')


def frame(op):
    if op != 'attribution': raise HwError('frame attribution')
    need(); out = batched_u32s(fa_decode); log('hw', 'frame', {'op': op}, out); return out


def batched_u32s(decode, rounds=6):
    """#71: decode(rd) with rd(sym, n) -> n u32s served from one peek_many per round (was one mailbox peek per rd: ~40 for the
    frame attribution). A round's misses read as zeros and are fetched together; sizes read in one round (pf_nbk, lr_ntab) size the
    next. A symbol the build lacks raises HwError inside rd as _ar_u32s did. Done when a round asks for nothing new."""
    cache = {}
    for _ in range(rounds):
        miss = set()
        def rd(sym, n):
            if not n: return ()
            v = cache.get((sym, n))
            if isinstance(v, HwError): raise v
            if v is None: miss.add((sym, n)); return (0,) * n
            return v
        try: out = decode(rd)
        except Exception:
            if not miss: raise
        if not miss: return out
        want = {}
        for k in miss:
            try: a = _resolve(k[0])[0]; want[a] = max(want.get(a, 0), 4 * k[1]); cache[k] = a
            except HwError as e: cache[k] = e
        got = _peek_many(list(want.items()), batch=True) if want else {}
        for k in miss:
            if not isinstance(cache[k], HwError): cache[k] = struct.unpack('<%dI' % k[1], got[cache[k]][:4 * k[1]])
    raise HwError('batched read: still asking for new reads after %d rounds' % rounds)


# task 071 (d): the GPU cost of the SEAM pass per line source, by A / B on the live scene. Spans exist for the whole pass ('chain'), its state
# setup, the BSP lines and all model lines; rigid / skinned / first-person draws are interleaved (one sorted record list), so a source's
# cost is the chain span with every source minus the chain span with that source off (src mask; never all model bits off: that would free
# the tables). Hold the view (pause, or stand still): each step is measured for `v` seconds (default 3) after a counter reset.
SM_GPU_STEPS = (('all', 15), ('bsp', 14), ('rigid', 13), ('skinned', 11), ('first_person', 7))


def seam_gpu_decode(rows):
    """rows: {step: (chain n, chain sum us, chain min us, BSP lines drawn, rigid model lines drawn, skinned + fp lines drawn, frames)}"""
    mean = lambda r: r[1] / r[0] if r[0] else None
    per = lambda a, f: round(a / f, 1) if f else None
    base = rows.get('all'); out = {'all': None, 'sources': {}}
    if not base or not base[0]: return out
    bm = mean(base); f = base[6]
    out['all'] = {'gpu_us_mean': round(bm, 1), 'gpu_us_min': base[2], 'spans': base[0], 'bsp_lines_per_frame': per(base[3], f),
                  'rigid_lines_per_frame': per(base[4], f), 'skin_fp_lines_per_frame': per(base[5], f)}
    for name, _ in SM_GPU_STEPS[1:]:
        r = rows.get(name)
        if not r or not r[0]: out['sources'][name] = None; continue
        n = {'bsp': per(base[3], f), 'rigid': per(base[4], f), 'skinned': None, 'first_person': None}[name]   # (skinned / fp share one edge counter)
        d = bm - mean(r)
        out['sources'][name] = {'gpu_us': round(d, 1), 'gpu_us_min_based': base[2] - r[2], 'lines_per_frame': n,
                                'gpu_us_per_1k_lines': round(d * 1000 / n, 1) if n else None, 'share': round(d / bm, 3) if bm else None}
    return out


def seam_gpu(v=None):
    need(); secs = float(v) if v is not None else 3.0
    if not 0.5 <= secs <= 30: raise HwError('seam gpu [v=SECONDS 0.5..30]')
    src0 = _ar_u32s('seam_src', 1)[0]; rows = {}
    try:
        for name, mask in SM_GPU_STEPS:
            seam_set('src', mask & src0 if name != 'all' else src0); time.sleep(0.5)
            seam_set('cmd', _ar_u32s('seam_cmd', 1)[0] | SM_CMD['reset']); time.sleep(secs)
            st = seam_status(); ch = st['spans'].get('chain') or {'n': 0, 'sum': 0, 'min': 0}
            rows[name] = (ch['n'], ch['sum'], ch['min'], st['st']['lines_sum'], st['rigid']['draw'], st['skin']['draw'] if st.get('skin') else 0, st['st']['runs'])
    finally:
        seam_set('src', src0)
    out = seam_gpu_decode(rows); out['seconds_per_step'] = secs; out['src'] = src0; log('hw', 'seam', {'op': 'gpu', 'v': secs}, out); return out


def seam_hyb_decode(c, pk=None):
    """task 100: seam_hyc (SH_* of seam_hyb.h) -> the hybrid block of `seam status`"""
    d = dict(zip(SM_HYC, c)); [d.setdefault(k, None) for k in SM_HYC]
    gain = d['gain_us'] - (1 << 32) if d['gain_us'] >= 1 << 31 else d['gain_us']
    return {'path': 'hybrid' if d['path'] else 'cpu', 'pending': d['pending'], 'switches': d['switches'], 'frames_with_hybrid': d['frames'],
            'convert': {'built': d['conv'], 'failed': d['conv_fail'], 'refused_up_front': d['conv_refused'], 'waited_budget': d['conv_wait'], 'cpu_tables_freed': d['tables_freed'], 'left_last_frame': d['left']},
            'nodes': {'f2': d['nodes_f2'], 'f1': d['nodes_f1']}, 'drawn': {'nodes': d['nodes'], 'edges': d['edges'], 'draws': d['draws']},
            'memory': {'vb_kb': round(d['vb_bytes'] / 1024.0, 1), 'hdr_kb': round(d['hdr_bytes'] / 1024.0, 1), 'evicted': d['evict'], 'fence_defer': d['fence_defer'],
                       'wc_compact_skip': d['wc_compact_skip'],
                       'working_set_kb': {'tables': d['ws_tables_kb'], 'hyb': d['ws_hyb_kb'], 'both': (d['ws_tables_kb'] or 0) + (d['ws_hyb_kb'] or 0)}},
            'skinned': {'built': d['k_conv'], 'refused_format': d['k_refused'], 'records_drawn': d['k_records'], 'edges': d['k_edges'],
                        'left_cpu_last_frame': d['k_left'], 'hw60_rows_restored': d['restored_rows']},
            'model': {'cpu_path_us': d['cpu_path_us'], 'hyb_path_us': d['hyb_path_us'], 'cpu_us_per_kedge': d['kc_ns_edge'], 'hyb_us_per_knode': d['kn_ns_node'], 'gain_us': gain},
            'pokes': pk}


def seam_set(name, v):
    need()
    if name in SM_HYPOKES:                                            # task 100: by symbol
        try: u = int(str(v), 0)
        except ValueError: raise HwError('seam %s: not a number: %s' % (name, v))
        a, _ = _resolve('seam_' + name)
        with _Sent('seam ' + name):
            poke(a, struct.pack('<I', u).hex())
        log('hw', 'seam', {'op': name, 'v': u}, {}); return {name: u}
    if name not in SM_POKES: raise HwError('seam: unknown poke %s (%s)' % (name, ', '.join(SM_POKES)))
    if name == 'src': v = str(SM_SRC[str(v).lower()]) if str(v).lower() in SM_SRC else v
    try: u = _f2u(v) if name in SM_FLOATS else int(str(v), 0)
    except ValueError: raise HwError('seam %s: not a number: %s' % (name, v))
    if not 0 <= u <= (15 if name == 'src' else 0xFFFFFFFF): raise HwError('seam %s: out of range' % name)
    a, _ = _resolve('seam_' + name)
    with _Sent('seam ' + name):
        poke(a, struct.pack('<I', u).hex())
    log('hw', 'seam', {'op': name, 'v': v}, {}); return {name: v if name in SM_FLOATS else u}


def seam_onoff(on):
    need(); a, _ = _resolve('g_seam_on'); f, _ = _resolve('g_seam_force')
    with _Sent('seam on' if on else 'seam off'):
        poke(f, '01' if on else '02')        # task 041: the override (res_compute rewrites g_seam_on from the AA menu; 0 = follow the menu)
        poke(a, '01' if on else '00')
    log('hw', 'seam', {'op': 'on' if on else 'off'}, {}); return {'on': 1 if on else 0}


def seam_fetch(what, local=None):
    """the results block: probe records {A, B, I, L, O, cls, len, x0, y0, x1, y1, w, edge} x probe_n, or the sweep {counts, k}. Writes JSON
    to `local` (default mod/telemetry/seam/<what>_<time>.json); the record layout is task 028's (seam_eval.py s4 / s4phys / s4kb / s5)"""
    need()
    st = dict(zip(SM_ST, _ar_u32s('seam_st', len(SM_ST)))); res = _ar_u32s('seam_res', 1)[0]
    if not res: raise HwError('seam fetch: no results block yet (SEAM never ran on this boot)')
    if what == 'probe':
        n = st['probe_n']
        if SM_PROBE_STATE.get(st['probe']) not in ('done', 'timeout'): raise HwError('seam fetch probe: probe state %s (wait a few frames)' % SM_PROBE_STATE.get(st['probe'], st['probe']))
        raw = _peek(res, 48 * n) if n else b''
        recs = []
        for j in range(n):
            w_ = struct.unpack_from('<12I', raw, 48 * j)
            recs.append(dict(A=w_[0], B=w_[1], I=w_[2], L=w_[3], O=w_[4], cls=w_[5] & 3, len=w_[5] >> 8, x0=_u2f(w_[6]), y0=_u2f(w_[7]),
                             x1=_u2f(w_[8]), y1=_u2f(w_[9]), w=_u2f(w_[10]), edge=w_[11]))
        out = dict(kind='probe', state=SM_PROBE_STATE.get(st['probe']), records=recs)
    elif what == 'sweep':
        if SM_PROBE_STATE.get(st['sweep']) not in ('done', 'timeout'): raise HwError('seam fetch sweep: sweep state %s' % SM_PROBE_STATE.get(st['sweep'], st['sweep']))
        w_ = struct.unpack('<16I', _peek(res + 0x2600, 64))
        out = dict(kind='sweep', state=SM_PROBE_STATE.get(st['sweep']), all=w_[0], counts=list(w_[1:7]), k=[round(_u2f(x), 4) for x in w_[9:15]])
    else: raise HwError('seam fetch mode=probe|sweep')
    out['status'] = {k: st[k] for k in ('runs', 'lines', 'sil', 'probe_n', 'probe_cand')}
    path = local or os.path.join(data_dir(), 'telemetry', 'seam', '%s_%s.json' % (what, time.strftime('%Y%m%d-%H%M%S')))
    os.makedirs(os.path.dirname(os.path.abspath(path)), exist_ok=True)
    with open(path, 'w') as f: json.dump(out, f, indent=1)
    log('hw', 'seam', {'op': 'fetch', 'what': what}, {'local': path}); return {'local': path, 'n': len(out.get('records', out.get('counts', [])))}


SLOG_WHY = {1: 'alpha/non-opaque shader', 2: 'big >64 nodes', 3: 'bad part/VB', 4: 'part cap', 5: 'node cap', 6: 'no table / build failed',
            7: 'kind off', 8: 'alpha map not sampleable'}   # task 061: 8 = an alpha-tested model part whose base map has no sampler / no pixels yet
SLOG_STYPE = {3: 'environment', 4: 'model', 5: 'transp_generic', 6: 'transp_chicago', 7: 'chicago_ext', 8: 'glass', 9: 'meter', 10: 'plasma',
              11: 'water'}
SLOG_OTYPE = {0: 'biped', 1: 'vehicle', 2: 'weapon', 3: 'equipment', 4: 'garbage', 5: 'projectile', 6: 'scenery', 7: 'machine', 8: 'control',
              9: 'light_fixture', 10: 'placeholder', 11: 'sound_scenery', 31: '?', 255: '-'}
SLOG_FMT = {0: 'A8', 1: 'Y8', 2: 'AY8', 3: 'A8Y8', 6: 'R5G6B5', 8: 'A1R5G5B5', 9: 'A4R4G4B4', 10: 'X8R8G8B8', 11: 'A8R8G8B8', 14: 'DXT1',
            15: 'DXT3', 16: 'DXT5', 17: 'P8'}       # task 061 RE (the retail RE notes "Bitmaps"): Halo's format -> D3D table 0x1E0648


def _peek_many(reqs, span=1024, batch=False):
    """task 061: many small reads in few agent calls: (addr, n) requests merged into windows of <= span bytes; {addr: bytes}"""
    out, grp, windows = {}, [], []
    def flush():
        if not grp: return
        lo = grp[0][0]; hi = max(a + n for a, n in grp)
        windows.append((lo, hi - lo, list(grp)))
        grp.clear()
    for a, n in sorted(set((a, n) for a, n in reqs if a)):
        if grp and max(a + n, max(q + m for q, m in grp)) - grp[0][0] > span: flush()
        grp.append((a, n))
    flush()
    # PC agent-28 batches mailbox overhead; each M still waits for its reply.
    # Default retains the old API for agents predating task 108.
    if batch:
        reads = [(a + off, min(1024, n - off)) for a, n, _ in windows for off in range(0, n, 1024)]
        got = {}
        for i in range(0, len(reads), 128):
            chunk = reads[i:i + 128]
            r = agent('peek_many', 10 + 3 * len(chunk), retries=2,
                      reads=[{'addr': hex(a), 'len': n} for a, n in chunk])
            if len(r['reads']) != len(chunk): raise HwError('peek_many: missing reply')
            for (a, n), q in zip(chunk, r['reads']):
                d = bytes.fromhex(q['hex'])
                if int(q['addr'], 0) != a or len(d) != n: raise HwError('peek_many: wrong address / short reply')
                got[a] = d
        for lo, n, group in windows:
            d = b''.join(got[lo + off] for off in range(0, n, 1024))
            for a, k in group: out[a] = d[a - lo:a - lo + k]
    else:
        for lo, n, group in windows:
            d = _peek(lo, n)
            for a, k in group: out[a] = d[a - lo:a - lo + k]
    return out


def seam_slog(clear=False):
    """task 061: SEAM's skip log (telem; was ): the last 64 DISTINCT model parts skipped (or recorded without a table),
    reason, shader type / flags, object type, the base map's tag name / format / size, resolved with batched peeks (one read of the log,
    then merged windows for the tag entries, names, bitmap headers and elements). clear: seam_cmd bit 64 -> seam_frame empties the log"""
    need()
    if clear:
        cur = _ar_u32s('seam_cmd', 1)[0] if DRY is None else 0
        seam_set('cmd', cur | 64); log('hw', 'seam', {'op': 'slog', 'clear': 1}, {}); return {'cleared': 1}
    raw = _peek(_resolve('seam_slog')[0], 64 * 16); n = _ar_u32s('seam_slog_n', 1)[0]
    tags = struct.unpack('<I', _peek(0x39CE24, 4))[0]
    ents = [struct.unpack_from('<4I', raw, 16 * i) for i in range(64)]
    ents = [e for e in ents if e[3]]
    bms = sorted(set(e[2] for e in ents if e[2] != 0xFFFFFFFF)) if tags else []
    te = _peek_many([(tags + (b & 0xFFFF) * 0x20, 0x20) for b in bms])
    info = {b: {'name': '?', 'fmt': None} for b in bms}
    nm_req, data_req = [], []
    for b in bms:
        e = te.get(tags + (b & 0xFFFF) * 0x20)
        if not e: continue
        nm, data = struct.unpack_from('<2I', e, 0x10); info[b].update(nmp=nm, data=data)
        nm_req.append((nm, 64)); data_req.append((data + 0x60, 8))
    names = _peek_many(nm_req); hd = _peek_many(data_req)
    el_req = []
    for b, d in info.items():
        if d.get('nmp') in names: d['name'] = names[d['nmp']].split(b'\0')[0].decode('ascii', 'replace')
        h = hd.get(d.get('data', 0) + 0x60)
        if h:
            cnt, el = struct.unpack('<2I', h)
            if cnt and el: d['el'] = el; el_req.append((el, 0x30))
    els = _peek_many(el_req)
    for d in info.values():
        e = els.get(d.get('el'))
        if e:
            w_, h_, _dp, ty, fmt, fl = struct.unpack_from('<6H', e, 4)
            d.update(fmt=SLOG_FMT.get(fmt, fmt), w=w_, h=h_, flags=fl, cached=1 if fl & 0x80 else 0, resident=1 if (struct.unpack_from('<I', e, 0x24)[0] != 0xFFFFFFFF or not fl & 0x80) else 0)
        d.pop('nmp', None); d.pop('data', None); d.pop('el', None)
    rows = []
    for e0, sh, bm, part in ents:
        r_ = dict(why=SLOG_WHY.get(e0 & 255, e0 & 255), shader=SLOG_STYPE.get((e0 >> 8) & 255, (e0 >> 8) & 255), flags='0x%02x' % ((e0 >> 16) & 255),
                  obj=SLOG_OTYPE.get(e0 >> 24, e0 >> 24), part=hex(part), shader_addr=hex(sh))
        if bm != 0xFFFFFFFF: r_['map'] = dict(info.get(bm, {}), id=hex(bm))
        rows.append(r_)
    rows.sort(key=lambda q: (q['why'], q.get('map', {}).get('name', ''), q['part']))
    out = {'n': n, 'entries': len(rows), 'rows': rows}
    log('hw', 'seam', {'op': 'slog'}, {'n': n, 'entries': len(rows)}); return out


# task 066 item 3: the P2 probe (src/seam_p2.c, telem only): the S-HYB / S-GPU candidates' vertex cost on the NV2A, the edge-VB memory, the submit CPU.
# seam_p2r = [state, edges, draws, variants, VB bytes, frames per variant, grid, spans missed] + per variant [stride, instructions, GPU n / sum / min / max us,
# CPU sum / max us]. CPU tables today: ~17.7 B per edge (tasks/064).
SM_P2 = ('empty', 'ref_lvr_float3', 'f2_own_s16_np3', 'f1_ab_s16_np3', 'f0_ab_float', 'f1_natural')
SM_P2_STATE = {0: 'idle', 1: 'running', 2: 'done', 3: 'failed (no memory / no shader)'}
SM_P2_CPU_B_PER_EDGE = 17.7


def seam_p2_decode(r):
    n, nd, nv, k = r[1], r[2], r[3], r[5]
    out = {'state': SM_P2_STATE.get(r[0], r[0]), 'edges': n, 'edge_vertices': 2 * n, 'draws_per_frame': nd, 'frames_per_variant': k, 'vb_kb': round(r[4] / 1024, 1),
           'spans_missed': r[7], 'cpu_table_b_per_edge': SM_P2_CPU_B_PER_EDGE, 'variants': {}}
    base = None
    for i in range(min(nv, len(SM_P2))):
        st, ins, gn, gs, gmin, gmax, cs, cmax = r[8 + 8 * i:16 + 8 * i]
        gm = gs / gn if gn else None
        if i == 0: base = gm
        d = {'b_per_vertex': st, 'b_per_edge': 2 * st, 'vs_instructions': ins, 'gpu_span_us': {'n': gn, 'mean': round(gm, 1) if gn else None, 'min': gmin, 'max': gmax},
             'cpu_us': {'mean': round(cs / k, 1) if k else None, 'max': cmax, 'per_draw': round(cs / k / nd, 2) if k and nd else None}}
        if i and st:
            d['vs_memory_x_cpu_tables'] = round(2 * st / SM_P2_CPU_B_PER_EDGE, 2)
            if gn and base is not None and n:   # the figure the gate asks for: GPU us per 10000 edge vertices, the empty span's cost taken off (mean and min)
                d['gpu_us_per_10k_edge_vertices'] = round((gm - base) * 10000 / (2 * n), 1)
                d['gpu_us_per_10k_edge_vertices_min'] = round((gmin - r[8 + 4]) * 10000 / (2 * n), 1)
        out['variants'][SM_P2[i]] = d
    return out


def seam_p2(v=None, x=None, wait=60):
    """run the P2 probe (v = edges, default 10000, 64..20000; x = draws per frame, default 64) and return its numbers; the SEAM hook must be running
    (in game, seam on). `seam p2 mode=read` only reads the last result."""
    need()
    n = int(v, 0) if v is not None else 10000; nd = int(x, 0) if x is not None else 64
    if not 64 <= n <= 20000 or not 1 <= nd <= 1024: raise HwError('seam p2 [v=EDGES 64..20000] [x=DRAWS 1..1024]')
    if _ar_u32s('seam_p2r', 1)[0] == 1: raise HwError('seam p2: a probe is running')
    poke(_resolve('seam_p2d')[0], struct.pack('<I', nd).hex()); poke(_resolve('seam_p2')[0], struct.pack('<I', n).hex())
    t0 = time.time(); r = None
    while time.time() - t0 < wait:
        time.sleep(1.0); r = _ar_u32s('seam_p2r', 8 + 8 * len(SM_P2))
        if r[0] in (2, 3) and _ar_u32s('seam_p2', 1)[0] == 0: break
    else: raise HwError('seam p2: not finished after %d s (state %s): is the SEAM hook running? (in game, `seam on`, no menu)' % (wait, r and r[0]))
    out = seam_p2_decode(r); log('hw', 'seam', {'op': 'p2', 'v': n, 'x': nd}, out); return out


def seam(op, mode=None, v=None, x=None, y=None, local=None):
    if op == 'status': return seam_status()
    if op == 'gpu': return seam_gpu(v)
    if op == 'p2': return seam_p2_decode(_ar_u32s('seam_p2r', 8 + 8 * len(SM_P2))) if mode == 'read' else seam_p2(v, x)
    if op == 'ctrdump': return seam_ctrdump_both() if mode == 'both' else seam_ctrdump()   # task 068 round 4 / 5 (`seam ctrdump both`)
    if op == 'slog':
        if mode not in (None, 'clear'): raise HwError('seam slog [clear]')
        return seam_slog(mode == 'clear')
    if op in ('on', 'off'): return seam_onoff(op == 'on')
    if op == 'cmd':
        if mode not in SM_CMD: raise HwError('seam cmd mode=%s' % '|'.join(SM_CMD))
        cur = _ar_u32s('seam_cmd', 1)[0] if DRY is None else 0
        return seam_set('cmd', cur | SM_CMD[mode])
    if op == 'set':
        if (mode not in SM_POKES and mode not in SM_HYPOKES) or mode in ('cmd', 'px', 'py') or v is None: raise HwError('seam set mode=src|sigma|kov|cap|dbg|np|lmin|kb|ko|bud|bus|reuse|flags|k3|k3th|...|sbud|sb* v=X')
        return seam_set(mode, v)
    if op == 'phase':
        if x is None or y is None: raise HwError('seam phase x=PX y=PY')
        return dict(seam_set('px', x), **seam_set('py', y))
    if op == 'fetch': return seam_fetch(mode, local)
    raise HwError('seam on | off | cmd mode= | set mode= v= | phase x= y= | status | slog [clear] | fetch mode= [local=] | p2 [v=EDGES] [x=DRAWS] [mode=read] | gpu [v=SECONDS]')


# ------------------------------------------------------------------------------------------------ hw 0..7 mirror (task 030)
# Console side: vsm_hook (40_gpu_timing.asm, every flavour) + g_vsm / g_vsm_win / g_vsm_inf (src/gpu_ctx.c). The D3D shadow 0x1904C0 is
# zero in every flavour since task 031 (no 0x183FB5 patch any more: PUREDEVICE); win_eq_shadow / last_eq_shadow are then informational.
VSM_SHADOW = 0x1904C0


def vsm_status():
    """g_vsm (the last 0x7E2F0 upload = the GPU's hw 0..7), g_vsm_win (window 0's last (-1, -1) upload, not the mirror pass), the last
    call's z0 / z1 / mirror / window and the call count, and the shadow hw 0..7 compared bit for bit (equal only where the shadow is live)"""
    need()
    v = _ar_u32s('g_vsm', 32); win = _ar_u32s('g_vsm_win', 32); inf = _ar_u32s('g_vsm_inf', 4)
    sh = struct.unpack('<32I', _peek(VSM_SHADOW, 128))
    rows = lambda w_: [[round(_u2f(x), 7) for x in w_[4 * i:4 * i + 4]] for i in range(8)]
    out = dict(rows=rows(v), win_rows=rows(win), win_hex=['%08x' % x for x in win[:16]], z0=round(_u2f(inf[0]), 7), z1=round(_u2f(inf[1]), 7),
               mirror=inf[2] & 0xFFFF, window=inf[2] >> 16, calls=inf[3], shadow_live=any(sh), last_eq_shadow=tuple(v) == sh,
               win_eq_shadow=tuple(win) == sh, win_nonzero=any(win))
    log('hw', 'vsm', {}, out); return out


# ------------------------------------------------------------------------------------------------ hold + sample
HOLD_NAME = 'hwhold.inp'


def _hold_rec(lx, ly, rx, ry, ticks):
    """an input recording (telem.c HREC: 64-byte header + 24-byte samples {u32 tick, u16 sub, XINPUT_GAMEPAD}) that
    holds the sticks for `ticks` game ticks; playback ends after the last sample (the pad goes neutral)"""
    hdr = struct.pack('<6I32s2I', 0x43455248, 1, ticks, 24, 0, 0, b'hw.py hold', 0, 0)
    pad = struct.pack('<H8s4h', 0, bytes(8), lx, ly, rx, ry)
    return hdr + b''.join(struct.pack('<IH', k, 0) + pad for k in range(ticks))


def move_sample(lx, ly, ticks, n):
    """move with the stick held for `ticks` game ticks while reading the player n times (position / velocity /
    game tick). The agent runs one command at a time and `press` blocks, so the hold is an uploaded recording
    (D:\\hwhold.inp, overwritten each call) started with `play`, which returns at once (ASSUMPTIONS hold_play)."""
    need(); ticks, n = int(ticks), int(n)
    for x in (lx, ly):
        if not -32768 <= int(x) <= 32767: raise HwError('stick value %s outside -32768..32767' % x)
    if not 1 <= ticks <= 3000 or not 1 <= n <= 100: raise HwError('move --sample: ticks 1..3000, N 1..100')
    v = _in_game()
    if v['paused']: raise HwError('paused: playback follows game ticks (resume first)')
    p = status().get('pong') or {}
    if p.get('play_on') or p.get('rec_on'): raise HwError('a playback / recording is running on the console')
    if DEADLINE and time.time() + (ticks / 30.0 + 25) * TS + 4 * MAILBOX_S > DEADLINE:
        raise NotSent('not sent: a %d-tick hold + upload does not fit this call\'s budget' % ticks)
    _vpad(); p0 = _player(cam=False)
    o = int(p0['chain']['object'], 16) if p0.get('chain', {}).get('object') else None
    if o is None: raise HwError('no player object to sample: %s' % p0.get('note'))
    gt = _u32(GAME_TIME)
    rel, here = _local('mod/telemetry/' + HOLD_NAME); rec = _hold_rec(int(lx), int(ly), 0, 0, ticks)
    if DRY is not None: DRY.staged = rec                                      # (dry run: nothing written here)
    else:
        os.makedirs(os.path.dirname(here), exist_ok=True)
        with open(here, 'wb') as f: f.write(rec)
    agent('upload', 20, local=rel, name=HOLD_NAME)
    t0 = time.time(); r = agent('play', 10, file=HOLD_NAME) or status().get('pong') or {}     # (its own pong may be lost)
    if not r.get('play_on') and not r.get('play_n'):
        raise HwError('playback did not start (if it did, it ends by itself after %d ticks): %s' % (ticks, {k: r.get(k) for k in ('play_on', 'play_n', 'play_idx')}))
    samples = []; hold_s = ticks / 30.0 * TS; end = t0 + hold_s + 3 * TS; note = None
    try: _move_samples(samples, n, end, t0, hold_s, gt, o)
    except NotSent as e: note = 'sampling stopped at the budget (the playback ends by itself): %s' % str(e)[:120]
    except (Unknown, ConsoleDown): raise
    except HwError as e: raise Unknown('move --sample: the playback runs (it ends by itself after %d ticks) but reading failed: %s' % (ticks, e))
    try:
        while time.time() < min(end + 5 * TS, _end(30)) and (status().get('pong') or {}).get('play_on'): nap(0.3)
        nap(0.3); p1 = _player(cam=False)
    except NotSent as e: p1 = {}; note = note or 'no end read (budget): %s' % str(e)[:120]
    d = [b - a for a, b in zip(p0['pos'], p1['pos'])] if p1.get('pos') else None
    out = {'lx': int(lx), 'ly': int(ly), 'ticks': ticks, 'samples': samples, 'start': {'pos': p0['pos'], 'yaw': p0.get('yaw')},
           'end': {'pos': p1.get('pos'), 'vel': p1.get('vel'), 'yaw': p1.get('yaw')}, 'note': note,
           'displacement': round(sum(x * x for x in d) ** 0.5, 6) if d else None,
           'per_tick': round(sum(x * x for x in d) ** 0.5 / ticks, 6) if d else None}
    log('hw', 'move_sample', {'lx': lx, 'ly': ly, 'ticks': ticks, 'n': n}, out); return out


def _move_samples(samples, n, end, t0, hold_s, gt, o):
    while len(samples) < n and time.time() < end:
        b = _peek(gt + 0xC, 4); ob = _peek(o + 0xC, 24); vel = _f3(ob, 12)
        samples.append({'t': round(time.time() - t0, 2), 'tick': struct.unpack('<I', b)[0], 'pos': _f3(ob, 0), 'vel': vel,
                        'speed': round(sum(x * x for x in vel) ** 0.5, 6)})
        gap = hold_s / n - (time.time() - t0 - samples[-1]['t'])
        if gap > 0: time.sleep(gap)


def capture(seconds):
    """capture N s of telemetry in pieces of <= CAPTURE_PIECE s (one file each). The whole capture must fit the call
    budget: each piece needs (s + 30) x TS + MAILBOX_S, so at the default 150 s budget one call holds <= 110 s."""
    need(); left = float(seconds); files = []
    if left <= 0: raise HwError('capture: seconds > 0')
    pieces = int(-(-left // CAPTURE_PIECE))
    if DEADLINE and time.time() + (left + 30 * pieces) * TS + MAILBOX_S * pieces > DEADLINE:
        raise NotSent('not sent: capture %d s does not fit this call\'s budget (%d s left; at most ~%d s per call): split it'
                      % (left, DEADLINE - time.time(), (DEADLINE - time.time() - MAILBOX_S) / TS - 30))
    while left > 0:
        s = min(CAPTURE_PIECE, left); files.append(agent('capture', s + 30, seconds=s)); left -= s
    out = {'captures': files}; log('hw', 'capture', {'seconds': seconds}, out); return out


TW_NAMES = {0: 'outside telem (Halo / D3D / another hook)', 1: 'telem_net_tick start', 2: 'tl_poll (between PC datagrams)', 3: '(was aa_r1_frame, task 041)',
            4: 'seam_frame', 5: 'burst_frame', 6: 'take_screenshot', 7: 'telem ring flush (file)', 8: 'settings apply (res_request_for_map)',
            9: 'map load (map_name)', 0xDEAD: 'deliberate hang (cmd 18)'}


def where_hung():
    """BUG-025: where a hung game thread is (telem builds since BUG-025: telem.c breadcrumbs, read with epeek from XNet's DPC):
    the telem step (TW_*; 0x100 | kind = handling that PC datagram), the Present it was set in, and the last 8 PC datagrams the game
    thread handled (oldest first). Best effort: {'error': ...} on an older build or no emergency reply."""
    try:
        rd = lambda sym, n: bytes.fromhex(agent('epeek', 10, addr=hex(_resolve(sym)[0]), len=n, timeout=2)['hex'])
        w, wp = struct.unpack('<I', rd('telem_where', 4))[0], struct.unpack('<I', rd('telem_where_p', 4))[0]
        ri = struct.unpack('<I', rd('telem_rxlog_i', 4))[0]; raw = rd('telem_rxlog', 128); rx = []
        for k in range(8):
            pr, kd, pl = struct.unpack_from('<2I8s', raw, 16 * ((ri + k) & 7))
            if kd: rx.append({'presents': pr, 'kind': chr(kd & 0xFF), 'sub': kd >> 8 & 0xFF, 'len': kd >> 16, 'payload': pl.hex()})
        name = 'PC datagram %r' % chr(w & 0xFF) if w & 0xFF00 == 0x100 else TW_NAMES.get(w, 'unknown')
        return {'where': w, 'what': name, 'presents_then': wp, 'rx': rx}
    except Exception as e: return {'error': '%s: %s' % (type(e).__name__, str(e)[:160])}


def hang_test(confirm=False, dispatch=False):
    """BUG-025 experiment: a deliberate game-thread hang (telem cmd 18 'HANG': the next Present spins, interrupts on, DPCs run, so
    eping answers with frozen presents). dispatch=true (#184, 'HNG2'): the spin runs at IRQL 2 (DISPATCH_LEVEL), so no DPC runs: only the
    clock-interrupt watchdog can reset it (report irql=02). Needs the lease and confirm=true; the console then needs a relaunch / reset (hw.py latches)."""
    need()
    if not confirm: raise HwError('hang-test hangs the console on purpose (BUG-025 experiment): confirm=true')
    with _Sent('hang-test'): r = agent('ccmd', 10, n=18, val=0x32474E48 if dispatch else 0x474E4148)
    log('hw', 'hang-test', {'dispatch': bool(dispatch)}, r)
    return {'sent': True, 'note': 'game thread hangs at the next Present%s; health -> hung (where 0xDEAD)' % (' at IRQL 2 (the watchdog resets it from the clock interrupt)' if dispatch else '')}


def guard(on=None):
    """BUG-025: the PC agent's unattended GUARD (xbox_agent.py guard_loop: console quiet > 25 s and eping shows frozen presents ->
    'E' 'X' = a quick reboot run from XNet's DPC). on=false keeps a hung console hung for `health` / epeek; on=true restores the
    default. No argument: its state and last events. Agent-local (nothing is sent to the console); the agent's default comes back
    when it restarts."""
    need()
    r = agent('guard', 10) if on is None else agent('guard', 10, on=bool(on))
    log('hw', 'guard', {'on': on}, r); return r


NONET_GRACE = float(os.environ.get('HW_NONET_GRACE', '180'))   # s of repeated pings before a silent console is latched down (PM 11-18)
NONET_MIN, NONET_RESERVE = 60.0, 25.0              # console s: the shortest grace a capped call may latch after; real s kept free before the call's deadline

def health():
    """alive (pong) / hung (emergency channel answers, presents stuck) / agent-down / agent-busy; silent (no pong, no
    eping: hard lock, off, no network) sets the console-down latch and raises ConsoleDown. Latched: rate-limited probe."""
    return _probe(_health)


def _health():
    need(); v = _snap(3.0)
    if not v['agent_ok']: out = {'health': 'agent-down', 'note': 'status.json not updating: xbox_agent.py not running (agent/stop.flag?)'}
    else:
        try:
            p = agent('ping', 10, timeout=3) or {}
            out = {'health': 'alive', 'pong': {k: p.get(k) for k in ('map', 'build', 'presents', 'ticks')}}
        except NotSent as e: out = {'health': 'agent-busy', 'note': str(e)[:300]}
        except Unknown: raise
        except HwError as e:
            try:
                e1 = agent('eping', 10, timeout=2); nap(3); e2 = agent('eping', 10, timeout=2)       # ASSUMPTIONS hung
                out = {'health': 'alive' if e2['presents'] != e1['presents'] else 'hung', 'ping': str(e)[:100], 'eping': [e1, e2]}
                if out['health'] == 'alive': out['note'] = 'presents move but no pong: the link is the problem'
                else: out['where'] = where_hung()
            except (NotSent, Unknown): raise
            except HwError as e2:
                # PM 11-18: two false 'hard lock' latches in one day (06:10, 10:26), both while the console was still booting a
                # freshly launched xbe: one silent ping + eping is not proof. Keep probing for NONET_GRACE s before latching.
                # 194c: the grace must end inside this call (shell / bridge cap 160 s), or a dead console is never latched:
                # stop NONET_RESERVE s before the deadline (a last nap + ping + the latch write); too little budget for a
                # NONET_MIN grace -> not sent (never latch on a shorter proof)
                t0 = time.time(); back = None; stop = t0 + NONET_GRACE * TS
                if DEADLINE and DRY is None:
                    stop = min(stop, DEADLINE - NONET_RESERVE)
                    if stop - t0 < NONET_MIN * TS:
                        raise NotSent('not sent: health on a silent console needs %d s of pings before it may latch, %.0f s left in this call (--budget; retry in a fresh call)'
                                      % (NONET_MIN + NONET_RESERVE / TS, (DEADLINE - t0) / TS))
                while DRY is None and time.time() < stop:
                    nap(10)
                    try: back = agent('ping', 10, timeout=3) or {}; break
                    except (NotSent, Unknown): raise
                    except HwError: pass
                if back is not None:
                    out = {'health': 'alive', 'pong': {k: back.get(k) for k in ('map', 'build', 'presents', 'ticks')},
                           'note': 'silent for %d s, then answered (booting / link gap): not latched' % ((time.time() - t0) / TS)}
                    log('hw', 'health', {}, out); return out
                log('hw', 'health', {}, {'health': 'no-network'})
                set_latch('no-network: no pong and no emergency reply (hard lock, powered off or no network)', ping=str(e)[:200], eping=str(e2)[:200])
    log('hw', 'health', {}, out); return out


def recover(allow_reset=False):
    """best effort back to a known state (menu, or in game unpaused). hung / no network: report and stop
    (ereset only with allow_reset: cold boot to the dashboard, dev.xbe then needs a relaunch by the owner)"""
    h = health()                                    # one pass, no retry loops; silent console -> latched in health
    if h['health'] == 'hung':
        if not allow_reset: set_latch('hung: game thread stuck (eping answers, presents frozen); only a reset clears it', health=h)
        try: r = agent('ereset', 15)
        finally: del _VPAD[:]
        log('hw', 'recover', {'allow_reset': True}, r)
        set_latch('ereset sent: cold boot to the dashboard, dev.xbe needs a relaunch by the owner', health=h, ereset=r)
    if h['health'] != 'alive': raise HwError('cannot recover: %s' % h)
    acts = []; v = state(False)
    if v['play_on']: agent('play', 10, on=False); acts.append('playback off')
    if v['capture']: agent('capture', 10, on=False); acts.append('capture off')
    if v['screen'] == 'game' and v['paused']: resume(); acts.append('resumed')
    # (the ui map is left as it is: title or menu cannot be told apart; to_game handles both)
    out = {'health': 'alive', 'actions': acts, 'state': state(False)}; log('hw', 'recover', {}, out); return out


# ------------------------------------------------------------------------------------------------ run (measure tools)
class _RunError(HwError):
    def __init__(s, res, msg): HwError.__init__(s, msg); s.result = res             # .result['output']: the whole output


def run_stop_s():
    """s before the call deadline at which `run` sends SIGINT: room for two cleanup commands of the tool (a restore
    poke with its read: 2 x (10 s x TS + MAILBOX_S) = 30 s in production) + 2 s; the tool gets the rest"""
    return 2 * cmd_s() + 2.0


def run_tool(argv, expect=None):
    """run a measurement script (tools/... or tests/...) under the lease: logged start / end, the lease renewed to
    cover the call, and the script's own console commands (prof_run.agent) go through hw.agent with this owner +
    token (lease check, hw_log send / result lines, read retries; HW_RUN in its environment). The script gets what
    is left of the call budget minus run_stop_s() (32 s in production: two restore commands fit after the SIGINT);
    then SIGINT to its process group (its finally blocks run), then kill. expect (s): refuse
    up front if the script's expected duration does not fit (chunk it: e.g. ocs_ab windows ~12.5 s on HW, so
    `8 4` (16 windows, ~200 s) does not fit one call: run `4 4` twice)."""
    import signal, subprocess
    need()
    if not argv: raise HwError('run -- tools/measure/<tool>.py ARGS')
    path = os.path.abspath(argv[0] if os.path.isabs(argv[0]) else os.path.join(MOD, argv[0]))
    if not path.endswith('.py') or not os.path.isfile(path) or not any(
            os.path.commonpath([path, os.path.join(MOD, d)]) == os.path.join(MOD, d) for d in ('tools', 'tests')):
        raise HwError('run: %s is not a .py under tools/ or tests/' % argv[0])
    stop = run_stop_s(); left = (DEADLINE - time.time() if DEADLINE else BUDGET) - stop
    if expect is not None and float(expect) > left:
        raise NotSent('not run: %s expects %g s, this call has %d s for it (--budget max 160): split it into chunks' % (argv[0], float(expect), left))
    if left < 2 * cmd_s(): raise NotSent('not run: %d s left in this call (the tool would not get two commands in)' % left)
    need(left / TS)                                   # the lease covers the whole run (renewed now if needed)
    q = queue()
    if q: raise NotSent('not run: the agent is busy %s' % q)
    rid = uuid.uuid4().hex[:8]; t0 = time.time()
    log('run', 'start', {'argv': argv, 'expect': expect, 'run': rid}, '', must=True)
    env = dict(os.environ, HW_RUN=rid, HW_OWNER=OWNER or '', HW_TOKEN=TOKEN or '', HW_AGENT_DIR=AG, HW_LEASE=lease_path(),
               HW_DEADLINE='%.3f' % (DEADLINE or time.time() + BUDGET), HW_TIME_SCALE=str(TS),
               HW_MAILBOX_S=str(MAILBOX_S))
    p = subprocess.Popen([sys.executable, path] + list(argv[1:]), cwd=MOD, env=env, stdout=subprocess.PIPE,
                         stderr=subprocess.STDOUT, text=True, start_new_session=True, creationflags=DS.win_flags())     # its own process group
    stopped = False
    def sig(n):
        try:
            if os.name == 'nt': p.terminate()
            else: os.killpg(p.pid, n)
        except OSError: pass
    def kill():
        if os.name == 'nt': p.kill()
        else: sig(signal.SIGKILL)
    try: out, _ = p.communicate(timeout=left)
    except subprocess.TimeoutExpired:
        stopped = True; sig(signal.SIGINT)
        try: out, _ = p.communicate(timeout=max(1.0, stop - 1.0))
        except subprocess.TimeoutExpired: kill(); out, _ = p.communicate()
    except BaseException:
        sig(signal.SIGINT)
        try: p.communicate(timeout=max(1.0, stop - 1.0))
        except subprocess.TimeoutExpired: kill(); p.wait()
        raise
    res = {'tool': argv[0], 'args': argv[1:], 'exit': p.returncode, 'seconds': round(time.time() - t0, 1),
           'stopped_at_budget': stopped, 'run': rid, 'output': (out or '')[-20000:]}
    log('run', 'end', {'argv': argv, 'run': rid}, {k: v for k, v in res.items() if k != 'output'}, tail=(out or '')[-1000:])
    rec = latched()                                    # the tool's commands may have latched the console down
    if rec: raise ConsoleDown(_down_msg(rec) + ' (during run %s; output tail: %s)' % (argv[0], res['output'][-500:]))
    if stopped: raise _RunError(res, 'run %s: stopped at the call budget after %s s (SIGINT; check `inflight` / state; chunk it). Output tail: %s' % (argv[0], res['seconds'], res['output'][-1500:]))
    if p.returncode: raise _RunError(res, 'run %s: exit %s. Output tail: %s' % (argv[0], p.returncode, res['output'][-1500:]))
    return res


def run_agent(args):
    """prof_run.agent inside `hw.py run`: an agent_cmd.py-style argument list -> hw.agent as the run's holder"""
    global OWNER, TOKEN, AG, LEASE, DEADLINE
    OWNER, TOKEN = os.environ.get('HW_OWNER'), os.environ.get('HW_TOKEN')
    AG = os.environ.get('HW_AGENT_DIR') or AG; LEASE = os.environ.get('HW_LEASE') or LEASE
    DEADLINE = min(float(os.environ['HW_DEADLINE']), JOB_SOFT or 1e18) if os.environ.get('HW_DEADLINE') else DEADLINE
    def val(v):
        if v in ('true', 'false'): return v == 'true'
        for f in (lambda x: int(x, 0), float):
            try: return f(v)
            except ValueError: pass
        return v
    cmd, kv, wait, i = args[0], {}, None, 1
    while i < len(args):
        if args[i] == '--timeout': wait = float(args[i + 1]); i += 2; continue
        k, _, v = args[i].partition('=')                                     # (agent_cmd.py's rule: these stay strings)
        kv[k] = v if k in ('hex', 'name', 'local', 'xbe', 'map', 'file', 'tag', 'out') else val(v); i += 1
    if wait is None:
        wait = (10 if cmd in ('peek', 'poke', 'ping', 'vpad', 'slow') else float(kv['seconds']) + 30 if cmd == 'capture' and 'seconds' in kv
                else float(kv.get('timeout', 50)) + 10)
    return agent(cmd, wait, retries=2 if cmd in READ_ONLY else 0, **kv)


# ------------------------------------------------------------------------------------------------ Sim
def sim_core_bytes(map_, pl):
    """a Sim core.bin: 0x345000 B holding the map and the player state (so a put / get round trip of a scene stays faithful)"""
    h = b'SIMCORE' + json.dumps({'map': map_, 'pl': pl}).encode() + b'\n'
    return h + bytes(CORE_SIZE - len(h))


def _sim_core_parse(d):
    if d[:7] != b'SIMCORE': return None
    try: j = json.loads(d[7:d.index(b'\n', 7)]); return (j['map'], j['pl'])
    except (ValueError, KeyError): return None


class Sim:
    """the console + agent as ASSUMPTIONS says they behave (for --dry-run and the retired test_hw (#379)). Times are logical
    seconds (x TS real). screen: title / menu / loading / game / hung / dead. paused: False / 'speed' / 'menu'.
    split: local player counts of the next loads (e.g. [4] = the next load comes up 4-player). In game the the retail RE notes 2d
    player chain is in memory (spawn of b30 from W3); sticks move it (0.079 units / tick at full forward)."""
    GT, SPEED = 0x80400000, 0x80400018
    PG, PA, PD, OT, OD, OBJ, VEH, PCB, CIN = 0x80500000, 0x80501000, 0x80502000, 0x80503000, 0x80504000, 0x80600000, 0x80601000, 0x80505000, 0x80506000
    H, U, V = 0xEC700000, 0xE5F50386, 0xE5F60387
    VP = 0x3F1000                                   # telem_vp in the Sim
    BCFG, BST = 0x3F2000, 0x3F2100                  # task 024: burst_cfg / burst_st in the Sim
    SM = 0x3F7000                                   # task 031: seam_* / g_seam_on (the Sim's layout; the retired test_hw (#379) also scatters them)
    SS = 0x3F9000                                   # task 033a: g_shot_count +0, g_shot_last +4, ss_err +8, ss_prune_keep +0xC, ss_prune_done +0x10, ss_del +0x14, g_shot_next +0x18
    GP = 0x3FC000                                   # #157: gov_gpu_busy_last +0, gov_gi_seq +4 (gov.c)
    TW = 0x3F8000                                # BUG-025: telem_where +0, telem_where_p +4, telem_rxlog_i +8, telem_rxlog +0x10

    def __init__(s, screen='menu', map='ui', build='v2.15-telem96', paused=False, load_s=8.0, split=(), diff=0):
        s.t = s.seen = time.time(); s.last = 0; s.screen, s.map, s.build = screen, map, build
        s.menu, s.speed = paused == 'menu', 0.0 if paused in (True, 'speed') else 1.0
        s.presents = s.ticks = 1000.0; s.req = 0; s.req_map = None; s.split = list(split); s.diff_new = s.diff = diff
        s.load_s, s.load_to, s.load_end, s.mem, s.log = load_s, None, 0, {}, []
        SYMS['telem_vp'] = s.VP                        # (the Sim's own symbol table: hw._resolve)
        SYMS['burst_cfg'], SYMS['burst_st'] = s.BCFG, s.BST
        for i, n in enumerate(SM_POKES): SYMS['seam_' + n] = s.SM + 4 * i         # task 031: seam_* (pokes +0, st +0x100, bst +0x200, sp +0x280, ...)
        for n, o in (('st', 0x100), ('bst', 0x200), ('sp', 0x280), ('cpu', 0x2D0), ('fv', 0x2F0), ('res', 0x340)): SYMS['seam_' + n] = s.SM + o
        SYMS['g_seam_on'] = s.SM + 0x344
        SYMS['g_seam_force'] = s.SM + 0x345
        for n, o in (('occ_cls_off', 0x400), ('occ_rk_mode', 0x404), ('rk_look', 0x408), ('rk_hit', 0x40C), ('rk_false', 0x410), ('rk_fallback', 0x414)): SYMS[n] = s.SM + o   # BUG-029
        for n, o in (('where', 0), ('where_p', 4), ('rxlog_i', 8), ('rxlog', 0x10)): SYMS['telem_' + n] = s.TW + o
        for n, o in (('g_shot_count', 0), ('g_shot_last', 4), ('ss_err', 8), ('ss_prune_keep', 0xC), ('ss_prune_done', 0x10), ('ss_del', 0x14), ('g_shot_next', 0x18)): SYMS[n] = s.SS + o
        SYMS['gov_gpu_busy_last'], SYMS['gov_gi_seq'] = s.GP, s.GP + 4; s.black = s.black_sticky = False; s._gp = None   # #157: black (tests): the menu presents frames but draws little, black_sticky: a relaunch does not help
        s.w(s.SS + 0xC, b'\xff' * 4); s.shot_refuse = 0               # shot_refuse (tests): the console refuses the next shots with this ss_err
        s.bst = [0] * 16; s.burst_cfg = None; s.burst_fail = 0; s.burst_lag = 0; s.burst_pend = 0   # task 024; burst_fail: tests, the console's error code on the next ARM
        s.vp, s.vp_t, s.real_pads, s.presses = bytearray(VP_SIZE), [0.0] * 4, set(), []   # task 023: telem_vp, real pads plugged in (ports), mailbox writes seen
        s.pong, s.pong_t, s.lock = None, -9, threading.RLock()
        s.release, s.deploy_gate, s.speed_ignored = threading.Event(), None, False   # speed_ignored: tests, a failed pause
        s.noreply = s.noreply_poke = s.noreply_lost = 0                 # tests: the next n peeks / pokes get the agent's "no reply" (noreply_poke: written, reply lost; noreply_lost: neither)
        s.link_until = None; s.link_drop = None; s.link_drop_on = None                         # #439 tests: the link is down until this console s (every command is lost); link_drop = (kind, s): the next command starts a drop of s console s, kind 'timeout' (no result) or 'noreply'
        s.unreadable = set()                           # tests (#81): a peek starting here is answered ok with an empty hex, as the console agent does for address 0
        s.files = {}; s.proj = None; s.play = None; s.core_stuck = False; s.players = 1; s.in_vehicle = False
        s.shot_no = 0; s.drain = 0.0; s.drain_until = 0.0  # drain: s the ticks run on after a game_speed write (HW 003)
        # task 164: the ui map's menus (task 044 recipe), the pause menu, the attract timer
        s.mstate = None; s.mfocus = 0; s.car = 'b30'; s.car_start = None; s.mdiff = 1; s.mpos = s.dpos = 0; s.pm_sel = 0   # carousel opens on car, the difficulty list on mdiff
        s.attract_s = None; s.attract_at = None; s.bounces = 0                     # attract_s (tests): a PC load from the ui map bounces back after it
        s.widget = screen == 'menu'; s.load_widget = False                         # #225: the menu widget layer is drawn. HW 12-01: a load_map ui (the old lease release) leaves the bare background (False): the globals say menu, nothing answers the buttons; the game's own quit (pause menu) and a START on the title draw it
        if screen == 'game': s.spawn()
        s.update()

    def now(s):
        """console s since the start. #107: a host stall (no call for more than STALL_S real s, TS < 1) is not console time: the attract timer, loads and
        the tick counter do not jump over it (the sim is polled every few ms, so a gap that long is the VM, not the test)"""
        t = time.time()
        if TS < 1 and t - s.seen > STALL_S: s.t += t - s.seen
        s.seen = t
        return (t - s.t) / TS

    def update(s):
        with s.lock: s._update()

    def _update(s):
        n = s.now(); dt = max(0.0, n - s.last); s.last = n                          # #73: a wall clock step back (WSL time sync) must not run ticks / presents negative ('I' format error in a peek)
        if s.screen not in ('hung', 'dead'): s.presents += 60 * dt
        t0 = s.ticks
        running = s.speed > 0 or s.speed_ignored or n < s.drain_until                 # drain: ticks run on at speed 0
        if s.screen in ('title', 'menu') or (s.screen == 'game' and not s.menu and running): s.ticks += 30 * dt * max(s.speed, 1)
        if s.screen == 'game': s.game_tick(s.ticks - t0)
        if s.screen == 'game' and s.attract_at is not None and n >= s.attract_at:      # task 044: the attract video takes the game back to the menu
            s.attract_at = None; s.bounces += 1; s.load('ui', widget=True)         # (the title after the video answers a button; only a load_map ui leaves the bare background)
        if s.screen == 'loading' and n >= s.load_end:
            s.map = s.load_to; s.screen = 'menu' if s.map == 'ui' else 'game'; s.menu = False; s.speed = 1.0; s.ticks = 0; s.mstate = None
            if s.map == 'ui': s.widget = s.load_widget
            s.load_widget = False
            if s.map in LEVELS: s.car = s.map                                       # the carousel opens on the last level played (any load)
            cnt = struct.unpack('<h', bytes(s.mem.get(PLAYER_COUNT + i, 0) for i in range(2)))[0]     # the PC path's request global (stale until rewritten)
            s.diff = s.diff_new; s.players = s.split.pop(0) if s.split else cnt if cnt > 0 else 1; s.play = None
            if s.map == 'ui' and getattr(s, 'sticky_split', 0): s.players = s.sticky_split        # tests, HW 139: the live player word stays up on the ui map until a relaunch
            if s.screen == 'game': s.spawn()
            else: s.unspawn()
        if s.screen not in ('hung', 'dead') and n - s.pong_t >= 2: s.pong, s.pong_t = s.pong_now(), n
        s.w(s.GP, struct.pack('<II', 8000 if s.black or getattr(s, 'gpu_low', False) else 27000, int(s.presents / 2) & 0xFFFFFFFF))   # #157: busy 8 ms black (25 % of the 33.3 ms period) / 27 ms drawn (82 %); gov_gi_seq +30 / s

    # -- the player (the retail RE notes 2d layout) --
    def w(s, a, b):
        for i, x in enumerate(b): s.mem[a + i] = x

    def spawn(s):
        s.pl = dict(pos=[-61.4443, 38.9186, 0.7921], vel=[0.0, 0.0, 0.0], yaw=5.3339, pitch=-0.0684, health=1.0, shield=1.0)
        s.w(PLAYERS_G, struct.pack('<III', s.PG, 0, s.PA)); s.w(s.PG + 4, struct.pack('<I', s.H))
        s.w(s.PG + 0x24, struct.pack('<H', s.players)); s.w(s.PG + 0x29, b'\0')
        s.w(s.PA + 0x20, struct.pack('<hH', 16, 0xD4)); s.w(s.PA + 0x34, struct.pack('<I', s.PD))
        s.w(s.PD, struct.pack('<H', s.H >> 16)); s.w(s.PD + 0x34, struct.pack('<I', s.U))
        s.w(OBJECTS, struct.pack('<I', s.OT)); s.w(s.OT + 0x20, struct.pack('<hH', 2048, 0xC)); s.w(s.OT + 0x34, struct.pack('<I', s.OD))
        s.w(s.OD + (s.U & 0xFFFF) * 0xC, struct.pack('<HBBII', s.U >> 16, 0, 0, 0, s.OBJ))
        s.w(s.OD + (s.V & 0xFFFF) * 0xC, struct.pack('<HBBII', s.V >> 16, 0, 1, 0, s.VEH)); s.w(s.VEH + 0xC, struct.pack('<3f', 1.0, 2.0, 3.0))
        s.w(PCONTROL, struct.pack('<I', s.PCB)); s.w(CINE, struct.pack('<I', s.CIN)); s.w(s.CIN + 9, b'\0'); s.w(BSP, b'\0\0')
        s.sync()

    def unspawn(s):
        for a in (PLAYERS_G, PLAYERS, OBJECTS, PCONTROL, CINE): s.w(a, bytes(4))
        if s.players > 1: s.w(PLAYERS_G, struct.pack('<I', s.PG)); s.w(s.PG + 0x24, struct.pack('<H', s.players)); s.w(s.PG + 0x29, b'\0')   # a ui map loaded with a stale count comes up split (HW 139-a)

    def sync(s):
        p = s.pl; f = [math.cos(p['yaw']) * math.cos(p['pitch']), math.sin(p['yaw']) * math.cos(p['pitch']), math.sin(p['pitch'])]
        o = s.OBJ
        s.w(o + 0xC, struct.pack('<3f', *p['pos'])); s.w(o + 0x18, struct.pack('<3f', *p['vel']))
        s.w(o + 0x24, struct.pack('<3f', f[0], f[1], 0.0)); s.w(o + 0x30, struct.pack('<3f', 0, 0, 1))
        s.w(o + 0x90, struct.pack('<2f', p['health'], p['shield'])); s.w(o + 0xB6, b'\0')
        s.w(o + 0xCC, struct.pack('<I', s.V if s.in_vehicle else 0xFFFFFFFF)); s.w(o + 0x1EC, struct.pack('<3f', *f))
        s.w(o + 0x2A0, struct.pack('<h', 0 if s.in_vehicle else -1))
        s.w(s.PCB + 0x1C, struct.pack('<2f', p['yaw'], p['pitch']))
        s.w(CAMERA, struct.pack('<3f', p['pos'][0], p['pos'][1], p['pos'][2] + 0.62))

    def walk(s, lx, ly, ticks):
        k = 0.079 / 32767.0; y = s.pl['yaw']
        v = [k * (ly * math.cos(y) + lx * math.sin(y)), k * (ly * math.sin(y) - lx * math.cos(y)), 0.0]
        s.pl['pos'] = [a + b * ticks for a, b in zip(s.pl['pos'], v)]
        return v

    def game_tick(s, dticks):
        """playback holds the recorded stick by game tick; the core request bytes are consumed next frame"""
        if s.play is not None:
            rel = s.ticks - s.play['start']; k = min(rel, s.play['n']) - max(0.0, rel - dticks)
            if k > 0: s.pl['vel'] = s.walk(s.play['lx'], s.play['ly'], k)
            if rel >= s.play['n']: s.play = None; s.pl['vel'] = [0.0, 0.0, 0.0]
        if not s.core_stuck:
            if s.mem.get(CORE_SAVE):
                s.core = (s.map, json.loads(json.dumps(s.pl))); s.files['core\\core.bin'] = sim_core_bytes(*s.core); s.mem[CORE_SAVE] = 0
            if s.mem.get(CORE_LOAD):
                if getattr(s, 'core', None) and s.core[0] == s.map: s.pl = json.loads(json.dumps(s.core[1]))
                s.mem[CORE_LOAD] = 0
        s.sync()

    def pong_now(s):
        p = {'map': s.map, 'map_type': 2 if s.map == 'ui' else 0, 'build': s.build, 'presents': int(s.presents),
             'ticks': int(s.ticks), 'capture': False, 'rec_on': False, 'play_on': s.play is not None,
             'play_n': s.play['n'] if s.play else 0}
        if getattr(s, 'boot', None) is not None: p['boot'] = s.boot          # tests: the console's boot id (ping field, task 198)
        return p

    def status(s):
        s.update(); n = s.now(); silent = s.screen in ('hung', 'dead')
        down = s.link_until is not None and n < s.link_until
        return {'agent': 'sim', 'time': round(n, 2), 'in_game': not silent or n - s.pong_t < 5, 'console_heard_from': None if down or silent else '192.168.0.2',
                'rx_age_s': 99.0 if down else round(n - s.pong_t, 1), 'pong': s.pong, 'pong_age_s': round(n - s.pong_t, 1), 'busy': {'cmd': None}}

    def load(s, m, widget=False):
        s.load_to = short(m); s.screen = 'loading'; s.load_end = s.now() + s.load_s; s.load_widget = widget

    def cmd(s, c):
        s.update(); s.log.append(dict(c, _t=time.time())); k = c['cmd']
        if s.link_drop and s.link_until is None and k in (s.link_drop_on or (k,)): s.link_until = s.now() + s.link_drop[1]       # #439: a drop starts under this command
        if s.link_until is not None and s.now() < s.link_until:                              # ... and every command inside it is lost
            if k == 'get': return {'ok': False, 'error': 'RuntimeError: download %s incomplete (701 of 900 chunks in 129 s, 5000 replies, no new chunk for 20 s)' % c.get('name')}
            if s.link_drop and s.link_drop[0] == 'noreply': return {'ok': False, 'error': 'RuntimeError: no reply'}
            return {'ok': False, 'timeout': True, 'error': 'no result'}
        try:
            with s.lock: fn = getattr(s, 'c_' + k)
            return {'ok': True, 'result': fn(c)}
        except Exception as e: return {'ok': False, 'error': '%s: %s' % (type(e).__name__, e)}

    def alive(s):
        if s.screen in ('hung', 'dead'): raise RuntimeError('no pong')

    def handles(s):
        """Halo's four XInput handles as the console settles them: fake where masked and (exclusive or no real pad)"""
        out = []
        for p in range(4):
            m, x, r = s.vp[0] >> p & 1, s.vp[1] >> p & 1, p in s.real_pads
            out.append(FAKE_H + p if m and (x or not r) else 0x80001230 + p if r else 0)
        return out

    def vp_now(s):
        v = bytearray(s.vp)
        for p in range(4):                          # a press uses up one read per frame (30 / s)
            n = struct.unpack_from('<H', v, 4 + 20 * p)[0]; struct.pack_into('<H', v, 4 + 20 * p, max(0, n - int((s.now() - s.vp_t[p]) * 30)))
        return bytes(v)

    def vp_write(s, off, d):
        s.vp[off:off + len(d)] = d
        for p in range(4):
            if off <= 4 + 20 * p < off + len(d): s.vp_t[p] = s.now()
        if len(d) == 20 and off >= 4 and (off - 4) % 20 == 0: s.pressed(( off - 4) // 20, d)

    def pressed(s, port, d):
        n = struct.unpack('<H', d[:2])[0]; btn, ana, lx, ly, rx, ry = struct.unpack('<H8s4h', d[2:])
        s.presses.append(dict(port=port, n=n, buttons=btn, lx=lx, ly=ly, rx=rx, ry=ry))
        if not n or not s.handles()[port] or port != 0: return                    # a port without a pad hears nothing; the Sim has one player
        A, B = ana[0] > 0, ana[1] > 0
        if btn & 0x10:
            if s.screen == 'title':
                s.screen = 'menu'; s.widget = True
                if s.req_map: s.load(s.req_map); s.req_map = None
            elif s.screen == 'game': s.menu = not s.menu; s.pm_sel = 0
            elif s.screen == 'menu' and not s.widget and getattr(s, 'start_eat', None) is not None:      # tests (#253): the first start_eat STARTs are eaten by a transition, the next draws the widget
                if s.start_eat > 0: s.start_eat -= 1
                else: s.widget = True
                if s.widget and getattr(s, 'start_opens', False): s.mstate = 'profile'      # #428: on hardware the START that draws the menu can pick Campaign: a sub-page is open
        elif s.screen == 'menu' and s.widget:                                      # task 044: main -> profile -> carousel -> difficulty (a bare menu background hears nothing, #225)
            st = s.mstate or 'main'
            if A:
                if st == 'main': s.mstate = 'demos' if s.mfocus in (1, 3) else 'profile'      # #568: CAMPAIGN (0) and SETTINGS (2) reach the profile list; the main menu remembers its focus (mfocus)
                elif st == 'profile': s.mstate = 'carousel'; s.mpos = LEVELS.index(s.car_start or LEVELS[(LEVELS.index(s.car) + 3) % len(LEVELS)])   # #156: the opening level is not knowable: default = NOT the last played, tests may pin it (car_start)
                elif st == 'carousel': s.mstate = 'diff'; s.dpos = s.mdiff
                elif not getattr(s, 'menu_dead_end', False): s.mdiff = s.diff_new = s.dpos; s.attract_at = None; s.load(LEVELS[s.mpos])   # a menu start: no attract timer (tests, #225: menu_dead_end = the last A starts nothing)
            elif B: s.mstate = {'diff': 'carousel', 'carousel': 'profile', 'profile': None}.get(st)
            elif st == 'main' and btn & 3 and not getattr(s, 'focus_stuck', False): s.mfocus = (s.mfocus + (1 if btn & 2 else -1)) % 4   # #568: UP / DOWN move the main-menu focus (wraps); tests: focus_stuck = presses lost
            elif st == 'carousel' and btn & 0xC: s.mpos = min(len(LEVELS) - 1, max(0, s.mpos + (1 if btn & 8 else -1)))   # #156: the carousel does not wrap
            elif st == 'diff' and btn & 3: s.dpos = (s.dpos + (1 if btn & 2 else -1)) % 4
        elif s.screen == 'game' and s.menu:                                        # the pause menu: RESUME / SAVE AND QUIT (UP wraps)
            if btn & 3: s.pm_sel = 1 - s.pm_sel
            elif A:
                s.menu = False
                if s.pm_sel and not getattr(s, 'quit_refused', False): s.attract_at = None; s.load('ui', widget=not getattr(s, 'quit_bare', False))   # the game's own quit draws the menu (tests, #225: quit_bare = it does not)
        if s.screen == 'game':
            with s.lock:
                s.walk(lx, ly, n); s.pl['yaw'] = (s.pl['yaw'] - 0.0179 * rx / 32767.0 * n) % (2 * math.pi)
                s.sync()

    def special(s):
        hs = s.handles()
        d = {REQ: bytes([s.req]), 0x8030000E: struct.pack('<H', s.diff), HANDLES: struct.pack('<4I', *hs), WAS_CONN: bytes(1 if h else 0 for h in hs), s.VP: s.vp_now(),
             s.BST: struct.pack('<16I', *s.bst)}
        if s.screen == 'game':
            d.update({GAME_GLOBALS: struct.pack('<I', 0x80300000), GAME_TIME: struct.pack('<I', s.GT), s.SPEED: struct.pack('<f', s.speed),
                      s.GT + 0xC: struct.pack('<I', int(s.ticks))})
        return d

    def c_ping(s, c): s.alive(); return s.pong_now()

    def c_hold(s, c):                              # tests: a command that runs until s.release is set
        if not s.release.wait(60): raise RuntimeError('hold: never released')
        return {'held': True}
    def c_vpad(s, c): s.vp[0:2] = bytes([1 if c.get('on', True) else 0, 0]); return {'sent': True}     # PC cmd 13: val 1 = port 0

    def c_load_map(s, c):
        s.alive()
        if getattr(s, 'load_refused', False): raise RuntimeError('load_map not taken (tests: load_refused)')
        s.diff_new = DIFFS.index(c['difficulty']) if 'difficulty' in c else s.diff_new
        s.req = 1                                  # main_map_change sets it; nothing in a PC load clears it (W3)
        from_ui = s.screen in ('title', 'menu')
        if s.screen == 'title': s.req_map = c['map']                       # not taken on the title (title_load)
        else: s.load(c['map'])
        s.attract_at = s.now() + s.load_s + s.attract_s if from_ui and s.attract_s and short(c['map']) != 'ui' else None   # task 044: armed from the ui map only
        end = s.now() + c.get('timeout', 90)
        while s.now() < end:
            time.sleep(TS); s.update()
            if s.screen != 'loading' and s.map == short(c['map']): return {'map': s.map, 'seconds': 1}
        raise RuntimeError('map %s not reported loaded (last pong map %s)' % (c['map'], s.map))

    def c_peek(s, c):
        s.alive(); a = int(str(c['addr']), 0); n = int(c.get('len', 4)); sp = s.special()
        if s.burst_pend:
            s.burst_pend -= 1
            if not s.burst_pend: s.burst_cmd()
        if s.noreply: s.noreply -= 1; raise RuntimeError('no reply')
        if a < PEEK_MIN or a in s.unreadable: return {'addr': hex(a), 'hex': ''}
        d = (sp[a] + bytes(n))[:n] if a in sp else s.vp_now()[a - s.VP:a - s.VP + n] if s.VP <= a and a + n <= s.VP + VP_SIZE else bytes(s.mem.get(a + i, 0) for i in range(n))
        if a == s.GP and getattr(s, 'stale_first', False):         # tests (#157): the first read of the busy estimate is a stale drawn value, the screen is black from then on
            s.stale_first = False; s.black = True; s.w(s.GP, struct.pack('<I', 8000))
        return {'addr': hex(a), 'hex': d.hex()}

    def c_peek_many(s, c):
        return {'reads': [s.c_peek(q) for q in c['reads']]}

    def c_cpoke(s, c):                             # src/dev/telem.c tl_codepoke (K packet): the write goes through, statuses as the console's
        s.alive(); a = int(str(c['addr']), 0); d = bytes.fromhex(str(c['hex']))
        if not d or len(d) > 51: raise RuntimeError('code poke %#x refused by the console: status 3 bad length (1..51 bytes)' % a)
        if a < 0x10000 or a + len(d) > CODE_MAX: raise RuntimeError('code poke %#x refused by the console: status 1 outside the image range' % a)
        s.w(a, d); return {'addr': hex(a), 'readback': d.hex()}

    def c_poke(s, c):
        s.alive(); a = int(str(c['addr']), 0); d = bytes.fromhex(str(c['hex']))
        if in_code(a, len(d)): return {'addr': hex(a), 'readback': ''}      # the console's 'W' refuses read-only code (empty reply, nothing written)
        if s.noreply_lost: s.noreply_lost -= 1; raise RuntimeError('no reply')      # (not written, request lost)
        if s.noreply_poke:                                                                         # (written, reply lost)
            s.noreply_poke -= 1; s.vp_write(a - s.VP, d) if s.VP <= a and a + len(d) <= s.VP + VP_SIZE else s.w(a, d); raise RuntimeError('no reply')
        if a == s.SPEED and s.screen == 'game':
            s.update(); s.speed = struct.unpack('<f', d[:4])[0]; s.drain_until = s.now() + s.drain   # (tests: accumulator drain)
        elif s.VP <= a and a + len(d) <= s.VP + VP_SIZE: s.vp_write(a - s.VP, d)
        elif a == s.SS + 0xC and struct.unpack('<I', d[:4])[0] != 0xFFFFFFFF:                      # task 033a: shots prune keep=N (the console deletes the oldest)
            keep = struct.unpack('<I', d[:4])[0]; nm = sorted(k for k in s.files if k.startswith('screenshots\\shot'))
            for k in nm[:max(0, len(nm) - keep)]: del s.files[k]; s.w(s.SS + 0x14, struct.pack('<I', int.from_bytes(bytes(s.mem.get(s.SS + 0x14 + i, 0) for i in range(4)), 'little') + 1))
            s.w(s.SS + 0x10, struct.pack('<I', 1 + int.from_bytes(bytes(s.mem.get(s.SS + 0x10 + i, 0) for i in range(4)), 'little')))
        elif s.BCFG <= a < s.BCFG + 32:
            s.w(a, d)
            if s.burst_lag and a + len(d) > s.BCFG + 28: s.burst_pend = s.burst_lag          # tests: the console takes the command after N more peeks
            else: s.burst_cmd()
        else: s.w(a, d)
        return {'addr': hex(a), 'readback': d.hex()}

    def burst_cmd(s):
        """task 024: src/dev/burst.c as seen from the PC, taken at once (a Present): ARM checks + 'allocates', TRIGGER writes the files"""
        cfg = list(struct.unpack('<8I', bytes(s.mem.get(s.BCFG + i, 0) for i in range(32)))); c = cfg[7]
        if not c: return
        s.w(s.BCFG + 28, bytes(4)); st = s.bst
        if c == 3: st[0], st[7] = 0, 0; return
        if c == 4 and st[0] in (0, 5, 6):                                  # RM burst_cfg[1] = the folder
            for k in [k for k in s.files if k.startswith('burst\\%04d\\' % cfg[1])]: del s.files[k]
            st[0] = 0; st[1] = st[2] = 0; return
        if c == 1 and st[0] not in (2, 3, 4):
            k, x, y, w, h, stride, src = cfg[:7]; b1 = (w * h * 4 + 0xFFF) & ~0xFFF; ns = (src & 1) + (src >> 1 & 1); nb2 = BURST_G0_BLK * k if src & 4 else 0
            ok = 1 <= k <= BURST_KMAX and w % 16 == 0 and 16 <= w <= 1920 and 8 <= h <= 1088 and 1 <= stride <= 30 and src in (1, 2, 3, 5, 6, 7) and b1 * k * ns + nb2 <= BURST_MAXB
            st[1] = st[2] = 0
            if not ok or s.burst_fail: st[0], st[1], st[7] = 6, s.burst_fail or 1, 0; s.burst_fail = 0; return
            st[0], st[7] = 1, b1 * k * ns + nb2; s.burst_cfg = cfg; return
        if c == 2 and st[0] == 1:
            k, x, y, w, h, stride, src = s.burst_cfg[:7]; nd = st[4] + 1 if st[3] else 0; d = 'burst\\%04d\\' % nd
            frames = []
            for i in range(k):
                for b, ch in ((1, 'h'), (2, 'f')):
                    if src & b: s.files[d + '%s%02d.raw' % (ch, i)] = bytes([i & 0xFF, b]) * (w * h * 2)
                fr_ = {'i': i, 'present': int(s.presents) + i * stride, 'tick': int(s.ticks) + i * stride, 'yaw': 5.0, 'pitch': 0.0}
                if src & 1: fr_['hook'] = 'h%02d.raw' % i
                if src & 2: fr_['final'] = 'f%02d.raw' % i
                if src & 4: s.files[d + 'g%02d.raw' % i] = bytes([i & 0xFF, 4]) * ((160 + 256 * 144 * 2) // 2); fr_['g0'] = 'g%02d.raw' % i
                frames.append(fr_)
            s.files[d + 'burst.json'] = json.dumps({'burst': nd, 'build': s.build, 'k': k, 'n': k, 'src': src, 'w': w, 'h': h, 'stride': stride, 'frames': frames}).encode()
            st[0], st[3], st[4], st[5], st[6], st[7], st[9], st[10], st[11] = 5, st[3] + 1, nd, k, k * ((src & 1) + (src >> 1 & 1) + (src >> 2 & 1)) + 1, 0, k, 300 * k, 320
            return
        st[1], st[2] = 7, st[0]

    def c_eping(s, c):
        if s.screen == 'dead': raise RuntimeError('no emergency reply')
        return {'presents': int(s.presents), 'ticks': int(s.ticks), 'halo_frame': 0, 'map': s.map}

    def c_ereset(s, c): s.screen = 'dead'; s.vp = bytearray(VP_SIZE); return {'went_silent': True}

    def c_epeek(s, c):                              # BUG-025: XNet's DPC answers while the game thread is hung
        if s.screen == 'dead': raise RuntimeError('no emergency reply')
        a, n = int(str(c['addr']), 0), int(c.get('len', 4))
        return {'addr': hex(a), 'hex': bytes(s.mem.get(a + i, 0) for i in range(n)).hex()}

    def c_guard(s, c):                              # (agent-local in xbox_agent.py: no console traffic)
        if 'on' in c: s.guard_on = bool(c['on'])
        return {'guard': getattr(s, 'guard_on', True), 'state': 'ok', 'events': []}

    def c_ccmd(s, c):
        s.alive()
        if int(str(c['n']), 0) == 18 and int(str(c.get('val', 0)), 0) == 0x474E4148:      # BUG-025 deliberate hang
            s.screen = 'hung'; s.w(s.TW, struct.pack('<2I', 0xDEAD, int(s.presents)))
        return {'sent': True}

    def shot_bmp(s):
        """a real 320x180 24-bit BMP (the 1280x720 screen at a quarter): dark, plus the blue footer rule (y 150..157, x 42..277) while the menu widget is drawn (#225)"""
        w, h = 320, 180; rows = []
        for y in range(h - 1, -1, -1):                                              # bottom-up
            if s.black: rows.append(bytes(3 * w)); continue                         # #253: the black screen (tests) is black in the picture too
            sub = s.widget and s.screen == 'menu' and (s.mstate or 'main') != 'main'          # #428: a sub-page has the footer rule, the main menu (the root) has NOT
            root = s.widget and s.screen == 'menu' and not sub
            blue = sub and 150 <= y < 158
            row = bytes((20, 12, 10)) * w
            if blue: row = bytes((20, 12, 10)) * 42 + bytes((200, 120, 30)) * 236 + bytes((20, 12, 10)) * 42
            elif root and 50 <= y < 58: row = bytes((20, 12, 10)) * 70 + bytes((240, 235, 230)) * 120 + bytes((20, 12, 10)) * 130      # the HALO logo band (BGR)
            elif root and any(a <= y < a + 3 for a in (95, 108, 121, 134)):                 # the four item rows: the first white (highlighted), the others blue (BGR 130 80 30)
                c = bytes((240, 240, 240)) if y // 13 - 7 == s.mfocus else bytes((130, 80, 30))      # (#568: the focused item is the white one; rows start at y 95 / 108 / 121 / 134)
                row = bytes((20, 12, 10)) * 140 + c * 40 + bytes((20, 12, 10)) * 140
            rows.append(row)
        px = b''.join(rows)
        return b'BM' + struct.pack('<IHHI', 54 + len(px), 0, 0, 54) + struct.pack('<IiiHHIIiiII', 40, w, h, 1, 24, 0, len(px), 2835, 2835, 0, 0) + px

    def c_screenshot(s, c):
        s.alive()
        if s.shot_refuse: s.w(s.SS + 8, struct.pack('<I', s.shot_refuse)); return {'sent': True}          # a refused shot: ss_err, nothing written
        s.shot_no += 1; s.files['screenshots\\shot%04d.bmp' % s.shot_no] = s.shot_bmp()
        s.w(s.SS, struct.pack('<I', s.shot_no)); s.w(s.SS + 4, struct.pack('<I', s.shot_no)); s.w(s.SS + 0x18, struct.pack('<I', s.shot_no + 1)); return {'sent': True}

    def c_capture(s, c): s.alive(); time.sleep(float(c.get('seconds', 0)) * TS); return {'file': 'telem_sim.bin', 'seconds': c.get('seconds')}

    def c_play(s, c):
        if c.get('on', True) is False: s.play = None; return s.pong_now()
        d = s.files.get(str(c.get('file', '')).lower())
        if d and d[:4] == b'HREC' and s.screen == 'game':
            n = struct.unpack_from('<I', d, 8)[0]; lx, ly = struct.unpack_from('<2h', d, 64 + 6 + 10)
            s.play = {'start': s.ticks, 'n': n, 'lx': lx, 'ly': ly}
        time.sleep(0.5 * TS); return s.pong_now()

    def c_dir(s, c):
        s.alive(); p = str(c.get('path', '')).lower().strip('\\'); out = {}
        for k, v in s.files.items():                   # (the console's tl_dir stops at ~1000 B of reply: the same cut here)
            if sum(len(e[0]) + len(e[1]) + 4 for e in out.values()) >= 1000: break
            if '\\' in k and k.rsplit('\\', 1)[0] == p: out[k.rsplit('\\', 1)[1]] = [k.rsplit('\\', 1)[1], str(len(v)), 'f']
            elif '\\' not in k and not p: out[k] = [k, str(len(v)), 'f']
            elif not p: d = k.split('\\')[0]; out[d] = [d, '0', 'd']
            elif p and k.startswith(p + '\\'): d = k[len(p) + 1:].split('\\')[0]; out[d] = [d, '0', 'd']
        if p and not out: return {'status': '0xc0000034', 'entries': []}
        return {'status': '0x80000006', 'entries': list(out.values())}

    def c_get(s, c):
        s.alive(); d = s.files.get(str(c['name']).lower())
        if d is None: raise RuntimeError('console cannot read %s (status 0xc0000034)' % c['name'])
        local = os.path.join(s.proj, *c['local'].split('/')) if s.proj else None
        if local:
            os.makedirs(os.path.dirname(local), exist_ok=True)
            with open(local, 'wb') as f: f.write(d)
        time.sleep(len(d) / 200e3 * TS); return {'name': c['name'], 'local': local, 'bytes': len(d), 'seconds': 0.5}

    def c_upload(s, c):
        s.alive()
        if not NAME_OK.fullmatch(c['name']): raise RuntimeError('upload open failed: status 7 value 0x0')
        d = getattr(s, 'staged', b'')                 # (dry run: the bytes hw.py would have written)
        if s.proj:
            with open(os.path.join(s.proj, *c['local'].split('/')), 'rb') as f: d = f.read()
        s.files[c['name'].lower()] = d
        return {'name': c['name'], 'bytes': len(d), 'crc32': hex(zlib.crc32(d)), 'seconds': 0.2, 'kb_s': 100}

    def c_scene_copy(s, c):
        """task 014: the console op. Test knobs: scene_status (answer with it, change nothing), scene_lie (answer ok, change nothing), scene_via, scene_noreply
        ('applied': do it, then no reply / 'lost': neither)"""
        s.alive(); op, key = c['op'], 'scene_%s.bin' % c['name'].lower(); st, val = 0, CORE_SIZE
        if getattr(s, 'scene_noreply', None) == 'lost': return {'reply': False, 'op': op, 'name': c['name']}
        if s.mem.get(CORE_SAVE) or s.mem.get(CORE_LOAD): st, val = 2, 0
        elif getattr(s, 'scene_status', 0): st, val = s.scene_status, 0xC0000001
        elif getattr(s, 'scene_lie', False): pass                  # tests: says ok, wrote nothing
        else:
            d = s.files.get(key if op == 'load' else 'core\\core.bin')
            if d is None: st, val = 3, 0xC0000034
            elif len(d) != CORE_SIZE: st, val = 4, len(d)
            elif op == 'load': s.files['core\\core.bin'] = d; s.core = _sim_core_parse(d) or ('?', s.pl)
            else: s.files[key] = d
        time.sleep(0.3 * TS)
        if getattr(s, 'scene_noreply', None) == 'applied': return {'reply': False, 'op': op, 'name': c['name']}
        return {'reply': True, 'op': op, 'name': c['name'], 'mode': 'L' if op == 'load' else 'S', 'status': st, 'value': val, 'via': getattr(s, 'scene_via', 0)}

    def c_launch_net(s, c):                       # task 164: kexec relaunch (the KBC crash relaunch path): back on the title
        s.alive(); time.sleep(3 * TS)
        if getattr(s, 'relaunch_refused', False): raise RuntimeError('launch_net not taken (tests: relaunch_refused)')
        s.screen, s.map, s.menu, s.speed, s.presents, s.ticks, s.vp = 'title', 'ui', False, 1.0, 0, 0, bytearray(VP_SIZE)
        s.mem.pop(DEATHLESS, None); s.attract_at = None; s.mstate = None; s.relaunches = getattr(s, 'relaunches', 0) + 1
        s.black = s.black_sticky; s.sticky_split = 0; s.players = 1; s.unspawn(); return {'console_went_silent': True}

    def c_deploy_net(s, c):
        s.alive()
        if getattr(s, 'good_guard', False) and getattr(s, 'good', None) == os.path.splitext(os.path.basename(c['xbe']))[0]:       # #275: the agent's fallback check (deploy_safety.fallback_problem)
            raise RuntimeError('Unsafe: deploy of %s refused, nothing uploaded: good.xbe holds %s, the build being deployed: the boot guard would have no different fallback; '
                               'run set_good with another known-good build' % (s.good, s.good))
        time.sleep(30 * TS)
        if s.deploy_gate is not None and not s.deploy_gate.wait(60): raise RuntimeError('deploy gate never opened')
        s.build = os.path.splitext(os.path.basename(c['xbe']))[0]
        s.screen, s.map, s.menu, s.speed, s.presents, s.ticks, s.vp = 'title', 'ui', False, 1.0, 0, 0, bytearray(VP_SIZE)
        bt = getattr(s, 'deploy_boots', None)                    # #311: what the agent's boots step would say (a test sets it)
        if bt and bt.get('warn') and c.get('strict'): raise RuntimeError('boot loop: %s; NOT promoted, dev.xbe unchanged' % bt['warn'])
        s.unspawn(); return {'steps': ['sim deploy'] + ([('boots', bt)] if bt else [])}

    def c_good_tag(s, c): s.alive(); return {'tag': getattr(s, 'good', None), 'crc32': None, 'why': None if getattr(s, 'good', None) else 'sim: not set'}

    def c_set_good(s, c): s.alive(); s.good = os.path.splitext(os.path.basename(c['xbe']))[0]; return {'good.xbe': s.good}


def sim_from(assume):
    """dry-run console: --assume, else the live status.json (read only), else the title screen"""
    if assume:
        kind, _, m = assume.partition(':')
        if kind in ('game', 'paused', 'menupaused'): return Sim('game', m or 'a10', paused={'game': False, 'paused': 'speed', 'menupaused': 'menu'}[kind])
        if kind in ('title', 'menu', 'hung'): return Sim(kind)
        if kind == 'offline': return Sim('dead')
        raise HwError('--assume %s: title|menu|game:MAP|paused:MAP|menupaused:MAP|hung|offline' % assume)
    try:
        p = read_json(P('status.json')).get('pong') or {}
        m = short(p.get('map')) or 'ui'
        return Sim('menu' if m == 'ui' else 'game', m, p.get('build') or 'v2.15-telem96')
    except (OSError, ValueError): return Sim('title')


# ------------------------------------------------------------------------------------------------ CLI
R = object()                                       # a required argument
SUBS = {                                           # subcommand -> [(argument, default)] (positional order = k=v names)
    'state': [], 'inflight': [], 'assumptions': [], 'pause': [], 'resume': [], 'screenshot': [('fetch', 'false')], 'health': [],
    'recover': [], 'player': [], 'core-save': [], 'core-load': [('expect', None), ('tol', '0.01')], 'ls': [('path', ''), ('strict', 'false')],
    'scene-ls': [], 'scene-put': [('name', R), ('local', None), ('overwrite', 'false')], 'scene-save': [('name', R), ('overwrite', 'false'), ('from_slot', 'false')],
    'scene-load': [('name', R), ('expect', None), ('tol', '0.01'), ('deathless', 'true')], 'scene-get': [('name', R), ('local', None), ('overwrite', 'false')],
    'scene-prepare': [('name', R), ('expect', None), ('tol', '0.01'), ('via', 'auto'), ('deathless', 'true')], 'deathless': [('on', 'true')],
    'relaunch': [('name', 'dev.xbe'), ('timeout', '90')], 'wait-map': [('timeout', '60')],
    'get': [('name', R), ('local', None), ('overwrite', 'false')], 'pull-crashes': [('local', 'mod/telemetry/console/crashes')], 'run': [], 'put': [('local', R), ('name', R), ('overwrite', 'false')],
    'ensure_build': [('tag', R), ('retry', 'false')],
    'good_build': [], 'set_good': [('tag', R)], 'deploy_fault': [('tag', R), ('fault', 'tail')],
    'rm': [('names', R)],
    'to_game': [('map', R), ('difficulty', 'easy'), ('fresh', 'false'), ('players', '1'), ('ports', ''), ('via', 'auto'), ('allow_unverified', 'false'), ('load_after', 'default')], 'to_menu': [], 'menu_ready': [], 'menu_path': [('name', R)], 'menu_value': [('row', R)],
    'move': [('lx', R), ('ly', R), ('ticks', R), ('port', '0')], 'look': [('rx', R), ('ry', R), ('ticks', R), ('port', '0')],
    'buttons': [('names', R), ('frames', '6'), ('port', '0')], 'vpad': [('ports', R), ('exclusive', '')], 'pads': [], 'peek': [('addr', R), ('len', '4')], 'poke': [('addr', R), ('hex', R)],
    'capture': [('seconds', R)], 'log': [('n', '20'), ('job', None), ('limit', '500')],
    'burst': [('op', R), ('k', '16'), ('crop', '512x288'), ('stride', '1'), ('src', 'hook'), ('n', None), ('local', None), ('wait', 'true')],
    'shots': [('op', R), ('keep', None)],
    'seam': [('op', R), ('mode', None), ('v', None), ('x', None), ('y', None), ('local', None)],
    'occ': [('op', R), ('v', None)],
    'frame': [('op', R)],
    'cv0': [('op', R), ('v', None)],
    'hyb': [('op', R), ('v', None)],
    'trap': [('op', R), ('v', None), ('cl', None)],
    'vsm': [], 'hang-test': [('confirm', 'false'), ('dispatch', 'false')], 'guard': [('on', None)],
    'lease': [('op', 'status'), ('task', ''), ('ttl', None)], 'console-up': [], 'release_stale': [], 'release_job': [], 'release_orphan': [('holder', R)],
}
VALUE_FLAGS = ('--owner', '--token', '--budget', '--assume', '--agent-dir', '--lease', '--note', '--sample', '--expect')
FLAG_SUBS = {'--force': ('lease',), '--allow-reset': ('recover',), '--allow-guarded': ('poke',), '--no-verify': ('poke',), '--code': ('poke',),
             '--start-pause': ('pause', 'resume', 'to_game', 'recover'), '--dry-run': None, '--require-deployed': ('ensure_build',), '--boot-strict': ('ensure_build',), '--confirm-owner-reset': ('console-up',), '--self-recovered': ('console-up',)}


def parse(argv):
    """strict: unknown flags, misplaced flags, extra or unknown arguments are errors (nothing is sent)"""
    flags, rest, i = {}, [], 0
    while i < len(argv):
        a = argv[i]
        if a in VALUE_FLAGS:
            if i + 1 >= len(argv): raise HwError('%s needs a value' % a)
            flags[a] = argv[i + 1]; i += 2; continue
        if a in FLAG_SUBS: flags[a] = True
        elif a.startswith('-') and not re.fullmatch(r'-\d+', a): raise HwError('unknown flag %s' % a)
        else: rest.append(a)
        i += 1
    if not rest: raise HwError('no subcommand (python3 tools/hw.py for the usage)')
    sub = rest[0]
    if sub not in SUBS: raise HwError('unknown subcommand %r (have %s)' % (sub, ', '.join(SUBS)))
    for f in flags:
        if FLAG_SUBS.get(f) and sub not in FLAG_SUBS[f]: raise HwError('%s does not apply to %s' % (f, sub))
    if '--assume' in flags and '--dry-run' not in flags: raise HwError('--assume only with --dry-run')
    if '--note' in flags and sub != 'console-up': raise HwError('--note does not apply to %s' % sub)
    if '--sample' in flags and sub != 'move': raise HwError('--sample does not apply to %s' % sub)
    if '--expect' in flags and sub != 'run': raise HwError('--expect does not apply to %s' % sub)
    spec = SUBS[sub]; names = [n for n, _ in spec]; args = {}; pos = []
    for w in rest[1:]:
        k, eq, v = w.partition('=')
        if w == '' or (eq and v == ''):                # #253: PowerShell / wsl drop or pass an empty string without a word, and a default (a telem build) then stands in for it
            raise HwError('%s: an empty argument %s: say what you mean (omit it for the default)' % (sub, repr(w)))
        if eq and re.fullmatch(r'[a-z_]+', k):
            if k not in names: raise HwError('%s: unknown argument %s= (have %s)' % (sub, k, ', '.join(names) or 'none'))
            args[k] = v
        else: pos.append(w)
    if len(pos) > len(spec): raise HwError('%s: too many arguments %s' % (sub, pos[len(spec):]))
    for (n, d), v in zip(spec, pos):
        if n in args: raise HwError('%s: %s given twice' % (sub, n))
        args[n] = v
    for n, d in spec:
        if n not in args:
            if d is R: raise HwError('%s: missing %s' % (sub, n))
            args[n] = d
    return sub, args, flags


def _b(v):
    v = str(v).lower()
    if v not in ('1', '0', 'true', 'false', 'yes', 'no', 'on', 'off'): raise HwError('not a boolean: %s' % v)
    return v in ('1', 'true', 'yes', 'on')


def _exit5(r):
    """D-proc-97: a release that left the console unclean exits 5 (the CLI's result carries CLEAN_FAILED)"""
    if isinstance(r, dict) and isinstance(r.get('vpad'), dict) and r['vpad'].get('CLEAN_FAILED'): r['exit_code'] = 5
    return r


def run(sub, a, flags):
    if sub == 'lease':
        op = a['op']
        if DRY is not None and op != 'status': return {'dry_run': 'lease %s not done' % op, 'status': lease_status()}
        if op == 'acquire': return acquire(OWNER, a['task'], a['ttl'] if a['ttl'] is not None else TTL, flags.get('--force', False))
        if a['task'] or (a['ttl'] is not None and op != 'renew'): raise HwError('lease %s takes no task= / ttl=' % op)
        if op == 'renew': return renew(OWNER, TOKEN, a['ttl'])
        if op == 'release': return _exit5(release(OWNER, TOKEN))
        if op == 'status': return lease_status()
        raise HwError('lease acquire|renew|release|status')
    if sub == 'assumptions': return ASSUMPTIONS
    if sub == 'release_stale':
        if DRY is not None: return {'dry_run': 'release_stale not done', 'status': lease_status()}
        return _exit5(release_stale())
    if sub == 'release_job':
        if DRY is not None: return {'dry_run': 'release_job not done', 'status': lease_status()}
        return _exit5(release_job())
    if sub == 'release_orphan':
        if DRY is not None: return {'dry_run': 'release_orphan not done', 'status': lease_status()}
        return _exit5(release_orphan(a['holder']))
    if sub == 'console-up': return console_up(OWNER, flags.get('--note'), flags.get('--confirm-owner-reset', False), flags.get('--self-recovered', False))
    if sub == 'inflight': return {'queue': queue(), 'inflight': inflight()}
    if sub == 'log': return job_log(a['job'], int(a['limit'])) if a.get('job') else log_tail()[-int(a['n']):]     # #278: `log job=ID`: that job's slice, utc beside the local t
    if sub == 'state': return state()
    if sub == 'good_build': return good_build()
    if sub == 'set_good': return set_good(a['tag'])
    if sub == 'deploy_fault': return deploy_fault(a['tag'], a['fault'])
    if sub == 'rm': return rm(a['names'])
    if sub == 'ensure_build': return ensure_build(a['tag'], _b(a['retry']), flags.get('--require-deployed', False), boot_strict=flags.get('--boot-strict', False))
    if sub == 'to_menu': return to_menu()
    if sub == 'menu_ready': return menu_ready()
    if sub == 'menu_path': return menu_path(a['name'])
    if sub == 'menu_value': return menu_value(a['row'])
    if sub == 'to_game': return to_game(a['map'], a['difficulty'], _b(a['fresh']), players=a['players'], ports=a['ports'], via=a['via'], allow_unverified=_b(a['allow_unverified']), load_after=a['load_after'])
    if sub == 'vpad': return vpad(a['ports'], a['exclusive'])
    if sub == 'pads': return pads()
    if sub == 'pause': return pause()
    if sub == 'resume': return resume()
    if sub == 'move':
        if '--sample' in flags:
            if _port(a['port']) != 0: raise HwError('move --sample drives port 0 only (the recording playback)')
            return move_sample(int(a['lx']), int(a['ly']), int(a['ticks']), int(flags['--sample']))
        return move(int(a['lx']), int(a['ly']), int(a['ticks']), a['port'])
    if sub == 'look': return look(int(a['rx']), int(a['ry']), int(a['ticks']), a['port'])
    if sub == 'buttons': return buttons(a['names'], int(a['frames']), a['port'])
    if sub == 'peek': return peek(a['addr'], int(a['len'], 0))
    if sub == 'poke': return poke(a['addr'], a['hex'], not flags.get('--no-verify'), code=bool(flags.get('--code')))
    if sub == 'screenshot': return screenshot(_b(a['fetch']))
    if sub == 'shots': return shots(a['op'], a['keep'])
    if sub == 'run':
        if DRY is not None: return {'dry_run': 'run %s not started' % flags.get('--', [])}
        return run_tool(flags.get('--', []), flags.get('--expect'))
    if sub == 'player': return player()
    if sub == 'core-save': return core_save()
    if sub == 'core-load': return core_load(a['expect'], float(a['tol']))
    if sub == 'ls': return ls(a['path'], _b(a['strict']))
    if sub == 'get': return get(a['name'], a['local'], _b(a['overwrite']))
    if sub == 'pull-crashes': return {'reports': pull_crash_reports(a['local'])}
    if sub == 'put': return put(a['local'], a['name'], _b(a['overwrite']))
    if sub == 'scene-ls': return scene_ls()
    if sub == 'scene-put': return scene_put(a['name'], a['local'], _b(a['overwrite']))
    if sub == 'scene-get': return scene_get(a['name'], a['local'], _b(a['overwrite']))
    if sub == 'scene-save': return scene_save(a['name'], _b(a['overwrite']), _b(a['from_slot']))
    if sub == 'scene-load': return scene_load(a['name'], a['expect'], float(a['tol']), _b(a['deathless']))
    if sub == 'scene-prepare': return scene_prepare(a['name'], {'expect': a['expect'], 'tol': float(a['tol'])}, via=a['via'], deathless=_b(a['deathless']))
    if sub == 'deathless': return set_deathless(_b(a['on']))
    if sub == 'relaunch': return relaunch(a['name'], float(a['timeout']))
    if sub == 'wait-map': return wait_map(float(a['timeout']))
    if sub == 'capture': return capture(a['seconds'])
    if sub == 'burst': return burst(a['op'], a['k'], a['crop'], a['stride'], a['src'], a['n'], a['local'], a['wait'])
    if sub == 'seam': return seam(a['op'], a['mode'], a['v'], a['x'], a['y'], a['local'])
    if sub == 'occ': return occ(a['op'], a['v'])
    if sub == 'frame': return frame(a['op'])
    if sub == 'cv0': return cv0(a['op'], a['v'])
    if sub == 'hyb': return hyb(a['op'], a['v'])
    if sub == 'trap': return trap(a['op'], a['v'], a['cl'])
    if sub == 'vsm': return vsm_status()
    if sub == 'hang-test': return hang_test(_b(a['confirm']), _b(a['dispatch']))
    if sub == 'guard': return guard(None if a['on'] is None else _b(a['on']))
    if sub == 'health': return health()
    if sub == 'recover': return recover(flags.get('--allow-reset', False))


def main(argv=None):
    global OWNER, TOKEN, DRY, DEADLINE, ALLOW_GUARDED, START_PAUSE, TS, AG, LEASE, BUDGET, JOB
    argv = list(sys.argv[1:] if argv is None else argv)
    JOB = JOB or os.environ.get('HW_JOB') == '1'
    if not argv: sys.exit(__doc__)
    tool = None
    if '--' in argv: i = argv.index('--'); argv, tool = argv[:i], argv[i + 1:]       # run -- <tool> <args...>
    try:
        sub, a, flags = parse(argv)
        if (tool is not None) != (sub == 'run'): raise HwError('`--` + a tool only with run: run -- tools/measure/hw_cmds_job.py ARGS')
        if tool is not None: flags['--'] = tool
        BUDGET = float(flags.get('--budget', BUDGET))
        cap = JOB_BUDGET_MAX if JOB else 160
        if not 0 < BUDGET <= cap: raise HwError('--budget %g: 0 < budget <= %g (%s)' % (BUDGET, cap, 'job mode, HW_JOB=1' if JOB else
                                                 'one ~170 s shell call; a hw-bridge job runner sets HW_JOB=1: up to %g s and long steps carry their own deadline' % JOB_BUDGET_MAX))
    except (HwError, ValueError) as e:
        print(json.dumps({'ok': False, 'sent': False, 'error': '%s: %s' % (type(e).__name__, e)}, indent=1)); return 1
    OWNER = flags.get('--owner') or OWNER; TOKEN = flags.get('--token') or TOKEN
    AG = flags.get('--agent-dir') or AG; LEASE = flags.get('--lease') or LEASE
    ALLOW_GUARDED = flags.get('--allow-guarded', False); START_PAUSE = flags.get('--start-pause', False)
    DEADLINE = min(time.time() + BUDGET, JOB_SOFT or 1e18)
    try:
        if flags.get('--dry-run'):
            if 'HW_TIME_SCALE' not in os.environ: TS = 0.01
            DRY = sim_from(flags.get('--assume'))
        elif sub not in OUTSIDE_OK: need_job(sub)         # #110 S2: refused before anything else (the mailbox write checks again)
        out = {'ok': True, 'result': run(sub, a, flags)}
    except ConsoleDown as e: out = {'ok': False, 'console_down': True, 'error': str(e)}
    except Pending as e: out = {'ok': False, 'pending': True, 'sent': True, 'error': str(e)}
    except Unknown as e: out = {'ok': False, 'sent': True, 'outcome': 'unknown', 'error': str(e)}
    except NotSent as e: out = {'ok': False, 'sent': False, 'error': str(e)}
    except (HwError, OSError, ValueError, IndexError, TypeError) as e:
        out = {'ok': False, 'error': '%s: %s' % (type(e).__name__, e)}
    if DRY is not None: out['dry_run_calls'] = CALLS
    if not out['ok']: log('cli', sub, argv, out)       # successes are logged by the primitives themselves
    print(json.dumps(out, indent=1, default=str))
    if out['ok'] and isinstance(out.get('result'), dict) and out['result'].get('exit_code'): return out['result']['exit_code']   # 194b: console-up --self-recovered after a crash = 4
    return 0 if out['ok'] else 3 if out.get('console_down') else 1


if __name__ == '__main__': sys.exit(main())
