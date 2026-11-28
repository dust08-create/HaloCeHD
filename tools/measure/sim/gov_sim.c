/* gov_sim.c - run src/gov.c natively against a frame trace (tools/measure/sim/gov_sim.py drives it).
 * The asm glue (allow mask, resolution steps, culler meter) is modelled here; the GPU / CPU response to the
 * levers is a simple model (pixel-bound GPU share) - see gov_sim.py. gov12 M0 (task 021): the culler is never shed any more
 * (GL_OCC reserved, allow bit 0 never set): its whole CPU cost is always paid and its meter always reads the full cost;
 * the occ_gpu_per_cpu argument and the "occ" output (mean culler level, now always 0) are kept for the script's interface. */
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <math.h>
typedef unsigned int u32; typedef int s32; typedef unsigned char u8; typedef unsigned short u16;
#include "../../../src/gov.c"

int main(int argc, char **argv)
{
    /* args: policy fps30(1) F_true occ_gpu_per_cpu cpu_scale res_on minH aq */
    int policy = atoi(argv[1]), res_on = atoi(argv[6]), minH = atoi(argv[7]), aq = atoi(argv[8]);
    double F = atof(argv[3]), occ_g = atof(argv[4]), cs = atof(argv[5]);
    double target = atoi(argv[2]) ? 33333.0 : 16667.0, per = 16683.0;
    double cpu0, gpu0, met;
    long n = 0, at = 0, late = 0; double sum_fr = 0, sum_h = 0, sum_occ = 0, sum_gpu = 0, sum_cpu = 0;
    u32 changes = 0, lastH = 720, H = 720;
    gov_policy = (u32)policy; gov_reset();
    if (argc > 9) gov_res_aim = (u32)atoi(argv[9]);
    if (argc > 10) gov_hist_head = (u32)atoi(argv[10]);
    while (scanf("%lf %lf %lf", &cpu0, &gpu0, &met) == 3) {
        double p, cpu, gpu, fr, sav; u32 lv;
        gov_allow = 2u | (aq ? 20u : 0u) | (res_on ? 32u : 0u);   /* (gov12 M0: no bit 0 - the culler is not a lever) */
        gov_res_maxH = 720; gov_res_steps = res_on ? (720u - (u32)minH) / 36u : 0u;
        H = res_on ? 720u - gov_lv[GL_RES] * 36u : 720u;
        if (H != lastH) changes++; lastH = H;
        p = (H / 720.0) * (H / 720.0);
        lv = gov_lv[GL_OCC];                                    /* reserved: always 0 */
        sav = met * cs * lv / 4.0;                              /* (= 0: the culler always runs) */
        cpu = cpu0 * cs - sav;
        gpu = gpu0 * (1.0 - F + F * p) + sav * occ_g;          /* (the culled objects drawn instead) */
        gpu *= 1.0 - 0.04 * gov_lv[GL_RAD] / 4.0 - 0.02 * gov_lv[GL_DEC] / 4.0;
        gov_hy_us = H < 720u ? (u32)(5000.0 + 6000.0 * p) : 0u;      /* gov8g: the upscale (HW 10-23) */
        gpu += gov_hy_us;
        fr = (cpu > gpu ? cpu : gpu); fr = ceil(fr / per) * per; if (fr < target) fr = target;
        gov_meter[0] = (u32)(met * cs * (4 - lv) / 4.0); gov_meter[1] = 0;
        {   /* BUG-018: the CPU waits on the GPU (BlockOnTime) for what the GPU runs past the CPU / the target - the
             * governor's resolution needs that evidence; at the cap the rest is limiter slack */
            double c_t = cpu > target ? cpu : target, gw = gpu > c_t ? fr - c_t : 0.0;
            gov_frame((u32)fr, (u32)cpu, (u32)gw, (u32)gpu, (u32)target, 1);
        }
        n++; sum_fr += fr; sum_h += H; sum_occ += lv; sum_gpu += gpu; sum_cpu += cpu;
        if (fr <= target + 100) at++; else late++;
    }
    printf("{\"frames\": %ld, \"at_target\": %.4f, \"fps\": %.2f, \"mean_h\": %.1f, \"occ\": %.2f, \"cpu\": %.1f, \"gpu\": %.1f, \"res_changes\": %u, \"F\": %.3f}\n",
           n, (double)at / n, n / (sum_fr / 1e6), sum_h / n, sum_occ / n, sum_cpu / n / 1e3, sum_gpu / n / 1e3, changes, gr_F);
    return 0;
}
