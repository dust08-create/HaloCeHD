/* disk_model.h - #258 (D-proc-101, D-arch-68/69): the virtual hard drive of the slow-disk simulation, a PURE function of its inputs: no kernel
 * call, no global, no division (the console build has no 64-bit divide). #included by disk_sim.c (dev builds) and by the host test
 * the retired test_disk_model (#379), which feeds it request sequences and reads the due times back. Needs u32 from the includer.
 *
 * One drive clock shared by reads AND writes (D-arch-68): a request that arrives at `now` (QPC ticks, 3,375,000 Hz) is serviced after the
 * drive is free,
 *     svc  = (sequential ? 0 : seek(distance) + rot) + bytes / rate
 *     done = max(now, busy) + svc ; busy = done ; head = offset + bytes.
 * Sequential = the byte offset is exactly where the previous request (read or write) ended, on the whole disk (the caller adds the partition
 * start). Seek is linear in the distance from the track-to-track time to full stroke (D-arch-69: informed typical figures for a 5400 rpm
 * IDE drive on UDMA 2, not a measured drive): 2 ms .. 28 ms over a stroke of 2^33 bytes (the 8 GB stock disk), so a uniform random seek
 * averages 2 + 26/3 = 10.7 ms (XDK table: average 10 ms, full stroke 30 ms). Rotation: the average, 30000 / 5400 = 5.556 ms, for every
 * non-sequential request. Rate 12 MB/s (XDK minimum sustained; UDMA 2 = 33 MB/s never binds): 3,375,000 / 12,000,000 = 0.28125 ticks per
 * byte = 18432 / 65536 exactly.
 * The real drive's own service time is NOT subtracted: a request is forwarded to it at `done` and its real time follows, so the stock drive is
 * slower than the model by the owner drive's time (slice 3 measures how much). */
#ifndef H720_DISK_MODEL_H
#define H720_DISK_MODEL_H
typedef unsigned long long dm_u64;
#define DM_HZ 3375000u
#define DM_US(us) ((u32)(((u32)(us) * 27u) >> 3))   /* microseconds -> ticks of DM_HZ (3.375 per us = 27 / 8; exact for multiples of 8 us) */

struct dm_cfg {
    u32 seek_min;       /* track-to-track seek, ticks */
    u32 seek_span;      /* full stroke minus track-to-track, ticks */
    u32 stroke_shift;   /* the stroke is 1 << shift bytes (a longer distance counts as a full stroke) */
    u32 rot;            /* rotational latency of a non-sequential request, ticks */
    u32 xfer_q16;       /* transfer: ticks per byte * 65536 */
    u32 floor;          /* the timer floor: due within this of now = forward at once (2 ms: the console timer's minimum wait) */
    u32 early;          /* a sleep is armed this much short of the due time, because a timer fires 0 .. 1 clock tick late */
};
struct dm_st { dm_u64 busy, head; u32 have; };

static void dm_stock(struct dm_cfg *c)
{
    c->seek_min = DM_US(2000u); c->seek_span = DM_US(26000u); c->stroke_shift = 33u; c->rot = DM_US(5556u);
    c->xfer_q16 = 18432u; c->floor = DM_US(2000u); c->early = DM_US(1000u);
}
static u32 dm_seek(const struct dm_cfg *c, dm_u64 from, dm_u64 to)
{
    dm_u64 d = to > from ? to - from : from - to, full = (dm_u64)1 << c->stroke_shift;
    if (d > full) d = full;
    return c->seek_min + (u32)((d * c->seek_span) >> c->stroke_shift);
}
static u32 dm_xfer(const struct dm_cfg *c, u32 len) { return (u32)(((dm_u64)len * c->xfer_q16) >> 16); }
/* the service time of a request at the current head position; state unchanged */
static u32 dm_svc(const struct dm_cfg *c, const struct dm_st *s, dm_u64 off, u32 len)
{
    u32 x = dm_xfer(c, len);
    if (s->have && off == s->head) return x;
    return x + dm_seek(c, s->have ? s->head : 0, off) + c->rot;
}
/* one request: its due (completion) time; the drive clock and head move on. */
static dm_u64 dm_request(const struct dm_cfg *c, struct dm_st *s, dm_u64 now, dm_u64 off, u32 len)
{
    dm_u64 start = now > s->busy ? now : s->busy, due = start + dm_svc(c, s, off, len);
    s->busy = due; s->head = off + len; s->have = 1;
    return due;
}
/* the forwarder's decision for a request due at `due`, seen at `now`: 0 = forward now (due within the floor or past: the error, early by
 * under `floor`, is NOT carried: the next due time comes from the drive clock `busy`, which holds the exact figure, so it cannot add up),
 * else the ticks to sleep (the timer is armed a little short; the forwarder then looks again). */
static u32 dm_sleep(const struct dm_cfg *c, dm_u64 due, dm_u64 now)
{
    dm_u64 r;
    if (due <= now + c->floor) return 0;
    r = due - now - c->early;
    return r > 0xFFFFFFFFu ? 0xFFFFFFFFu : (u32)r;
}
/* #283 (#274 review low): is a bench run (dkb_*) still measuring the mode it started in? gen0 / mode0 are the mode-request counter and the live hook mode at its start,
 * gen / mode the same now. A request (even for the same mode: it clears the statistics and the drive clock), a failure or the watchdog taking the hook out changes one of
 * them; the run is then no longer one mode's figures and ends as aborted. */
static inline u32 dkb_stale(u32 gen0, u32 gen, u32 mode0, u32 mode) { return gen != gen0 || mode != mode0; }
#endif
