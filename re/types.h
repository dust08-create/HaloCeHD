/* Retail NTSC 1.0 only. Unknown bytes are opaque, not inferred fields.
 * Each RE_TYPE marker is: name<TAB>trust<TAB>evidence. One declaration per marker.
 * Addresses use 32-bit integers to preserve Xbox layouts on every host.
 * H/M/L in RE.md describes confidence, independently of trust. M/L fields stay opaque.
 */
// RE_TYPE H720Vector3	reviewed	RE.md section 2d: object/camera vectors
 typedef struct H720Vector3 { float x; float y; float z; } H720Vector3;
// RE_TYPE H720DataArray	reviewed	RE.md section 2d: data arrays (0x8B910 / 0xA91F0 / 0xA9330)
typedef struct H720DataArray {
    char name[32];
    short max_count;                         /* 0x20 */
    short element_size;                      /* 0x22 */
    unsigned char unknown_24[4];
    unsigned int signature;                  /* 0x28: d@t@ */
    unsigned char unknown_2c[2];
    short high_water_index;                  /* 0x2e */
    unsigned char unknown_30[4];
    unsigned int data;                       /* 0x34: Xbox pointer */
} H720DataArray;
// RE_TYPE H720Player	reviewed	RE.md section 2d: player datum, task 002
 typedef struct H720Player {
    unsigned short salt;                     /* 0 */
    short local_index;                       /* 2: -1 remote */
    unsigned char unknown_04[0x30];
    unsigned int unit_handle;                /* 0x34 */
    unsigned char unknown_38[0x9c];
} H720Player;
// RE_TYPE H720PlayerGlobals	reviewed	RE.md section 2d: players_globals (0xF5093..0xF50BB)
typedef struct H720PlayerGlobals {
    unsigned char unknown_00[4];
    unsigned int local_player_handles[4];    /* 4 */
    unsigned char unknown_14[0x10];
    short local_player_count;                /* 0x24 */
    unsigned char unknown_26[3];
    unsigned char input_disabled;            /* 0x29 */
    unsigned char unknown_2a[0x86];
} H720PlayerGlobals;
// RE_TYPE H720ObjectHeader	reviewed	RE.md section 2d: object header, 0x8B923..0x8B967
 typedef struct H720ObjectHeader {
    unsigned short salt;
    unsigned char unknown_02;
    unsigned char type;                      /* 3 */
    unsigned char unknown_04[4];
    unsigned int object_data;                /* 8 */
} H720ObjectHeader;
// RE_TYPE H720Object	reviewed	RE.md section 2d: H object fields; links/relative position HW 10-25, BUG-027
 typedef struct H720Object {
    unsigned int definition_tag_handle;
    unsigned char unknown_04[8];
    H720Vector3 position;                    /* 0x0c: parent-relative if parent != -1 (HW 10-25) */
    unsigned char unknown_18[0x0c];          /* M velocity omitted */
    H720Vector3 forward;                     /* 0x24 */
    H720Vector3 up;                          /* 0x30 */
    unsigned char unknown_3c[0x14];
    H720Vector3 world_center;                /* 0x50 (HW 10-25) */
    float radius;                            /* 0x5c */
    unsigned char unknown_60[0x30];
    float health;                            /* 0x90 */
    float shield;                            /* 0x94 */
    unsigned char unknown_98[0x1e];
    unsigned char death_flags;               /* 0xb6: bit 2 dead */
    unsigned char unknown_b7[0x0d];
    unsigned int next_handle;                /* 0xc4 (HW verified in RE.md) */
    unsigned int child_handle;               /* 0xc8 */
    unsigned int parent_handle;              /* 0xcc */
} H720Object;
// RE_TYPE H720UnitCamo	provisional	issue #51: cheat_active_camouflage_body 0x109A80 (capstone 0x109AB7..0x109AD5); task 210d off path (clears the same bits); prefix view of a unit object, other fields opaque
typedef struct H720UnitCamo {
    unsigned char unknown_000[0x1b4];
    unsigned int flags;                      /* 0x1b4: 0x10 active camo (cheat), 0x20 set by a cheat call while 0x10 is set */
    unsigned char unknown_1b8[0x174];
    float camo_amount;                       /* 0x32c: 1.0 = full (the cheat), 0 = none */
} H720UnitCamo;
// RE_TYPE H720ObserverCamera	reviewed	RE.md section 2d: debug_camera_save 0x11F7B0, stride 0x29c
 typedef struct H720ObserverCamera {
    H720Vector3 position;
    unsigned char unknown_0c[0x14];           /* +0x10 location is L; omitted */
    H720Vector3 forward;                     /* 0x20 */
    H720Vector3 up;                          /* 0x2c */
    float fov;                               /* 0x38 */
    unsigned char unknown_3c[0x260];
} H720ObserverCamera;
// RE_TYPE H720PlayerControlSlot	reviewed	RE.md section 2d: player_control, 0xF9190
 typedef struct H720PlayerControlSlot {
    unsigned char unknown_00[0x0c];
    float yaw;                               /* slot+0x0c; global+0x1c */
    float pitch;                             /* slot+0x10; global+0x20 */
    unsigned char unknown_14[0x2c];
} H720PlayerControlSlot;
// RE_TYPE H720PlayerControl	reviewed	RE.md section 2d: player_control allocation 0x110, slots +0x10+i*0x40
 typedef struct H720PlayerControl {
    unsigned char unknown_00[0x10];
    H720PlayerControlSlot slots[4];
} H720PlayerControl;
// RE_TYPE H720RasterizerCamera	reviewed	RE.md section 2e Q2 step 5: rasterizer camera at 0x2FC6C8
 typedef struct H720RasterizerCamera {
    H720Vector3 position;
    H720Vector3 forward;
    H720Vector3 up;
    unsigned char mirrored_opaque[4];        /* 0x24: width not documented */
    float vertical_fov;                      /* 0x28 */
    short viewport_rect[4];                  /* 0x2c */
    short window_rect[4];                    /* 0x34 */
    float near_plane;                        /* 0x3c */
    float far_plane;                         /* 0x40 */
    float mirror_plane[4];                   /* 0x44 */
} H720RasterizerCamera;
// RE_TYPE H720D3DDevice	reviewed	RE.md sections 2e Q1, 2f VS constants, R-B6 MakeSpace, 2g and Task 053
 typedef struct H720D3DDevice {
    unsigned int put;                        /* 0 */
    unsigned int threshold;                  /* 4 */
    unsigned int dirty;                      /* 8 */
    unsigned int flags;                      /* 0xc: PUREDEVICE bit 0x10 (HW 11-01) */
    unsigned int ring_base;                  /* 0x10 */
    unsigned int ring_limit;                 /* 0x14 */
    unsigned char unknown_18[0x3d0];
    unsigned int wrap_distance;              /* 0x3e8 */
    unsigned char unknown_3ec[0x20];
    unsigned int render_target;              /* 0x40c */
    unsigned int depth_stencil;              /* 0x410 */
    unsigned int pixel_shader;               /* 0x414 */
    unsigned char unknown_418[8];
    unsigned int texture_modes;              /* 0x420 */
    unsigned char unknown_424[0x40];
    unsigned char embedded_pixel_shader[8];  /* 0x464; extent opaque */
    unsigned int pixel_shader_definition;    /* 0x46c */
    unsigned int vertex_shader_object;       /* 0x470 */
    unsigned int vertex_shader;              /* 0x474 */
    unsigned char unknown_478[0x14];
    unsigned int report_pages[16];           /* 0x48c */
    unsigned char unknown_4cc[0x30];
    unsigned int texcoord_mask;              /* 0x4fc */
    float aa_scale_x;                         /* 0x500 */
    float aa_scale_y;                         /* 0x504 */
    float line_width;                         /* 0x508 */
    unsigned char unknown_50c[0x5f4];
    unsigned char viewport_opaque[0x1c0];     /* 0xb00; extent is padding to next known field */
    float vertex_constant_shadow[192][4];    /* 0xcc0: stale under PUREDEVICE */
    unsigned int vertex_program_shadow[136][4]; /* 0x18c0 */
    unsigned int shader_constant_mode;       /* 0x2140 */
    unsigned char unknown_2144[0x0c];
    unsigned char back_buffer_opaque[0x18];  /* 0x2150; padding to front 0 */
    unsigned char front_0_opaque[0x18];      /* 0x2168; padding to front 1 */
    unsigned char front_1_opaque[0x18];      /* 0x2180 */
    unsigned char unknown_2198[4];
    unsigned char depth_header_opaque[0x168]; /* 0x219c; padding to user regs */
    unsigned int nv_user_regs;               /* 0x2304 */
    unsigned int miniport;                   /* 0x2308 */
} H720D3DDevice;
// RE_TYPE H720Compare	reviewed	RE.md section 2g: NV2A comparison encodings
 typedef enum H720Compare {
    H720_CMP_EQUAL = 0x202, H720_CMP_LEQUAL = 0x203,
    H720_CMP_GREATER = 0x204, H720_CMP_ALWAYS = 0x207
} H720Compare;
// RE_TYPE H720StencilOp	reviewed	RE.md section 2g: NV2A stencil encodings
 typedef enum H720StencilOp { H720_STENCIL_KEEP = 0x1e00, H720_STENCIL_REPLACE = 0x1e01 } H720StencilOp;
// RE_TYPE H720PartTagPrefix	provisional	RE.md:1042-1062 (section 2j); task 124: offsets read in particles_render 0x5A1F1..0x5A35B (+0x40 +0x44 +0x68 +0x74 +0x78 +0x90 +0xA8 +0xAC); field NAMES from the community part-tag definition (not checked against a tag), +0x8C fade start size unused by stock
typedef struct H720PartTagPrefix {
    unsigned char unknown_00[0x40];
    float fade_in_time;                      /* 0x40: fade = age / this */
    float fade_out_time;                     /* 0x44: fade x= remaining / this */
    unsigned char unknown_48[0x20];
    float minimum_size_px;                   /* 0x68: a smaller projected diameter is ENLARGED to this */
    unsigned char unknown_6c[0x08];
    float radius_from;                       /* 0x74: radius animation, lerp by age / lifespan */
    float radius_to;                         /* 0x78 */
    unsigned char unknown_7c[0x10];
    float fade_start_size_px;                /* 0x8c: not read by particles_render */
    float fade_end_size_px;                  /* 0x90: skipped at or below this projected diameter */
    unsigned char unknown_94[0x14];
    float unknown_a8;                        /* 0xa8: x 2 r -> the sprite size */
    unsigned short sequence;                 /* 0xac: arg 2 of 0x59550 */
} H720PartTagPrefix;
// RE_TYPE H720Particle	reviewed	RE.md:1042-1062 (section 2j); task 124: particles_render 0x59D80 (export decomp + capstone): the 0x70-byte 'particle' datum fields it reads; meanings M
typedef struct H720Particle {
    unsigned short salt;                     /* 0x00 */
    unsigned short flags;                    /* 0x02: 0x08 / 0x02 -> sprite flags, 0x10 / 0x20 window filters, 0x40 first-person (node matrix of local player +0x0F) */
    unsigned int tag;                        /* 0x04: part tag datum */
    unsigned int parent_object;              /* 0x08: -1 = world */
    short node;                              /* 0x0c */
    unsigned char unknown_0e;
    unsigned char local_player;              /* 0x0f */
    unsigned int last_drawn_frame;           /* 0x10: = [0x2FEB80] after a draw */
    float age;                               /* 0x14 */
    float lifespan;                          /* 0x18 */
    unsigned char unknown_1c[0x10];
    short sort_key;                          /* 0x2c */
    unsigned char unknown_2e[2];
    float position[3];                       /* 0x30: world, or node-local when parented */
    unsigned char unknown_3c[0x18];
    float rotation;                          /* 0x54: arg 5 of 0x59550 */
    unsigned char unknown_58[4];
    float scale;                             /* 0x5c: x the animated radius */
    float colour[4];                         /* 0x60: arg 7 of 0x59550 (pointer) */
} H720Particle;
