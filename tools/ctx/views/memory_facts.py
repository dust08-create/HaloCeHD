"""Source-proven lifetime refinements; request rows are not physical occupancy."""
import re


def refine(index, rows, records, items):
    root=index['root']
    def evidence(file, needle):
        lines=(root/file).read_text().splitlines()
        return dict(file=file,line=next(i for i,s in enumerate(lines,1) if needle in s),text=needle)
    def apply(row,life,note,ref):
        row.update(lifetime=life,lifetime_evidence=note,lifetime_source=ref)
    for row in rows:
        if not row['allocated']: continue
        source=records[row['allocated'][0]['symbol']]['title']; name=row['name']; file=row['file']
        if file=='src/asm/51_fb_pool.asm' and source=='fb_pool_init':
            row.update(excluded=True,accounting='same reservation as framebuffer pool backing (excluded from totals)')
        # A boolean allocator-helper result is not another storage allocation.
        if re.search(r'\b(?:dch_alloc|tkd_alloc|sem_aalloc) result in ',name):
            row.update(accounting='helper result (excluded from totals)',excluded=True)
        # These are slices of se_pool blocks; count backing requests separately.
        if file=='src/seam.c':
            line=index['files'][file]['text'].splitlines()[row['line']-1]
            if 'se_palloc(' in line and source!='se_palloc':
                row.update(accounting='pool suballocation (excluded from totals)',excluded=True)
                life='per operation' if source in ('se_bulk','se_bedge') and ('se_sp' in line or source=='se_bedge') else 'per map'
                apply(row,life,'se_pool suballocation; se_bdone frees builder scratch; se_free retires resident sets',evidence(file,'SE_NI void se_bdone'))
            elif source in ('se_create','se_mkvb','se_cload'):
                apply(row,'per map','current set retained until key changes and retirement fence permits se_free',evidence(file,'SE_NI void se_free'))
            elif source in ('se_cring','se_lutok'):
                apply(row,'persistent (lazy)','guarded first-use allocation retained across frames',evidence(file,'SE_NI void se_cring' if source=='se_cring' else 'SE_NI u32 se_lutok'))
        if file=='src/asm/45_occ_glue.asm' and source=='occ_collect' and row['line']<185:
            apply(row,'persistent (lazy)','null-guarded window-first-use pool; no normal free in this source',evidence(file,'cmp     dword [OCC_occ_zb], 0'))
            if row['line']==161: row['name']='occ_pcache (part bounds cache)'
            if 'occ_rec' in name: row.update(condition='set_pstats != 0 (optional recorder)',optional=True)
        if file=='src/occ_scenery.c' and source in ('dch_alloc','dch_slot'):
            apply(row,'persistent (lazy)','dch_t null guard; shared decal cache retained',evidence(file,'if (dch_t) return 1'))
        if (file=='src/tick.c' and source in ('tkd_alloc','nmx_pre','tkd_pre','tkd_vclass')) or (file=='src/interp.c' and name=='ip_seen'):
            apply(row,'persistent (lazy)','null-guarded object cache retained across ticks',evidence(file,'if (!nmx_t)' if source=='nmx_pre' else 'if (tkd_st) return 1' if file.endswith('tick.c') else 'if (ip_seen_on && !ip_seen)'))
        if file=='src/asm/31_present_pacing.asm' and source=='ip_render_wrap':
            apply(row,'persistent (lazy)','interpolation pools allocated once behind ip_prev null guard',evidence(file,'OCC_ip_prev'))
        if file=='src/shotfs.c' and source=='ss_pool_get':
            apply(row,'persistent (lazy)','ss_pool null guard; filename bitmaps survive reports',evidence(file,'if (ss_pool) return'))
        if file=='src/seam_model_cache.c' and name=='sem_abuf':
            apply(row,'per map','asynchronous cache staging retained until reads finish; sem_reset frees it',evidence('src/seam_model.c','if (sem_abuf && !sem_abusy())'))
        if file=='src/seam_model.c' and name=='sem_heads':
            apply(row,'per map','model record-pool slice freed by sem_reset',evidence(file,'se_pfree(&sem_dpool); sem_heads = 0'))
            row.update(excluded=True,accounting='record-pool suballocation (excluded from totals)')
        if file=='src/seam_ctr.c' and name in ('sc_cb','sc_hva'):
            apply(row,'persistent (lazy)','null-guarded contrast/readback backing retained',evidence(file,'if (!sc_cb)' if name=='sc_cb' else 'if (!sc_hva)'))
        if file=='src/seam_ctr.c' and name=='sc_va':
            apply(row,'per mode change','contrast target replaced when sc_m differs; old backing freed',evidence(file,'if (sc_va && sc_m == m)'))
        if file=='src/gpu_arena.c' and source in ('ar_switch','ar_give'):
            apply(row,'per mode change','arena replacement at GPU-idle mode boundary; ar_give restores retail resources',evidence(file,'u8 arena_on'))
            row['condition']='arena_on != 0 for arena backing; ar_give restores stock when leaving arena'
        if file=='src/asm/51_fb_pool.asm' and source=='fb_pool_alloc':
            apply(row,'per mode change','kernel fallback only when boot pool absent/exhausted; otherwise suballocate reserved pool',evidence(file,'fb_pool_alloc:'))
            row['condition']='fallback; ordinary calls alias boot framebuffer pool'
        if file=='src/asm/60_debug_tools.asm' and name=='g_shot_buf':
            apply(row,'persistent (lazy)','capture staging buffer allocated behind g_shot_buf null guard',evidence(file,'[g_shot_buf], 0'))
    # FR_KCALL uses ESI for its boot size, outside bounded argument recovery.
    file='src/asm/51_fb_pool.asm'
    if file not in index['files'] or not index['by_name'].get('fb_pool_init'): return
    ref=evidence(file,'push    esi'); key='allocation:fb-pool-reservation'
    site=dict(symbol='function:'+file+':fb_pool_init',file=file,line=ref['line'],badges=['release','playtest','dev:telem','dev:study','dev:ptagent'])
    rows.append(dict(id=key,name='framebuffer pool reservation (colour / depth / resolve)',module='memory',file=file,line=ref['line'],
                     size='FB_POOL_HUGE = 0x2A80000 (release; mem64 may override in dev)',bytes=0x2A80000,
                     lifetime='allocated at boot',lifetime_evidence='fb_pool_init reserves once before game/D3D init',
                     lifetime_source=evidence(file,'%define FB_POOL_HUGE'),allocated=[site],freed=[],readers=0,writers=0,
                     badges=site['badges'],accounting='pool backing; child framebuffer allocations alias it',condition='reservation succeeds; otherwise kernel per-mode fallback'))
    records[key]=dict(id=key,kind='allocation',title=rows[-1]['name'],module='memory',parent=site['symbol'],file=file,line=ref['line'],end=ref['line'],children=[],callers=[],callees=[],badges=site['badges'],
                      owner_text='Boot reservation backing all framebuffer, depth and resolve suballocations.',agent_text='FB_POOL_HUGE; kernel fallback on allocation failure; FLIGHTREC mem64 may reduce the reservation.')
