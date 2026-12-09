/* no resident bytes or instructions outside --telem. Included after the basic types. */
#ifdef FLIGHTREC
void fr_enter(u32 id);
void fr_exit(u32 id);
void fr_frame(void);
void fr_load(u32 reason);
void fr_timer_start(void);
void fr_timer_stop(void);
#ifdef GUARD
void fr_assert(u32 id, u32 addr, u32 value);
void fr_guard_step(void);
#endif
void *__attribute__((stdcall)) fr_pool_alloc(u32 n);
u32 __attribute__((stdcall)) fr_contig_alloc(u32 n, u32 lo, u32 hi, u32 align, u32 prot);
void __attribute__((stdcall)) fr_pool_free(u32 va);
void __attribute__((stdcall)) fr_contig_free(u32 va);
/* (mem64.c) */
u32 m64_is_dev(void);
void m64_account(u32 dev, s32 bytes, u32 pool);
void m64_failed(u32 dev);
void m64_frame(void);
void m64_sample(u32 probe);
void m64_kbc(u32 phys);
void m64_kbc_done(u32 ok);
u32 m64_total_pages(u32 real);
extern u32 m64_on;
#define M64_TOTAL(x) m64_total_pages(x)
static void fr_scope_end(u32 *id) { fr_exit(*id); }
#define FR_SCOPE(name) u32 fr_scope_id __attribute__((cleanup(fr_scope_end))) = (u32)(name); fr_enter(fr_scope_id)
#else
#define FR_SCOPE(name)
#define M64_TOTAL(x) (x)
#endif
#if defined(TELEM) || defined(PLAYTEST)
/* (dv_mem.c, memory module) every dev / playtest allocation goes through these; dv_mem = their live bytes, dv_img = the dev image's extra bytes */
extern u32 dv_mem, dv_img;
u32 dv_pool_sz(u32 n);
void *__attribute__((stdcall)) dv_pool_alloc(u32 n);
u32 __attribute__((stdcall)) dv_contig_alloc(u32 n, u32 lo, u32 hi, u32 align, u32 prot);
void __attribute__((stdcall)) dv_contig_free(u32 va, u32 n);
u32 __attribute__((stdcall)) dv_page_alloc(u32 phys);
u32 __attribute__((stdcall)) dv_fixed_alloc(u32 n, u32 phys);
#endif
