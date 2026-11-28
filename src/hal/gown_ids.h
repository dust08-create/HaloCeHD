/* gpu_own region / state-class ids added by (included by src/gpu_own.c and hal/gown.h: one definition) */
#ifndef H720_HAL_GOWN_IDS_H
#define H720_HAL_GOWN_IDS_H
#define GOR_SCIS 25u                    /* hal/scis: every mod scissor write (shadows; lights / sky after their routing, D6) */
#define GOR_SHB  26u                    /* task 215 (src/shd_batch.c): S3 shadow batch: atlas bind, slot viewports / clears, window rebind */
#define GO_SCIS  0x400u                 /* state class: the D3D scissor (re-arms nothing: D3D's own setter keeps its shadow right) */
#endif
