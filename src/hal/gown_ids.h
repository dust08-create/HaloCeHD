/* gpu_own region / state-class ids added by (included by src/gpu_own.c and hal/gown.h: one definition) */
#ifndef H720_HAL_GOWN_IDS_H
#define H720_HAL_GOWN_IDS_H
#define GOR_SCIS 25u                    /* hal/scis: every mod scissor write (shadows; lights / sky after their routing, D6) */
#define GO_SCIS  0x400u                 /* state class: the D3D scissor (re-arms nothing: D3D's own setter keeps its shadow right) */
#endif
