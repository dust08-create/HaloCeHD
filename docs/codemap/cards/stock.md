# stock

Describe the exact retail layouts and addresses the migrated code needs (`stock_ptr_t`). Expose calling conventions through narrow accessors (`stk_*`); Keep unsafe integer-to-pointer operations at the retail boundary.

State: default-on in release. verification not recorded.
Release cave: <span title="0 bytes">0 B</span> (includes alignment).

## Routines

- `stk_dev` — stk_dev: finds stock current graphics device when a helper needs live D3D state (src/stock/stock.h:83)
- `stk_ptr` — stk_ptr: wraps an stock location in a distinct type so GPU helpers can distinguish it from an ordinary number (src/stock/stock.h:14)
- `stk_off` — stk_off: finds a field within stock data for a helper that needs to read it (src/stock/stock.h:15)
- `stk_rd32` — stk_rd32 performs a volatile 32-bit read through stock_ptr_t for HAL/shadow clients (src/stock/stock.h:80)
- `stk_shadow` — stk_shadow: copies one stock shadow description for size and projection calculations (src/stock/stock.h:95)
- `stk_dev_scis` — stk_dev_scis reads live D3D8 scissor rectangles for scis_count/scis_query (src/stock/stock.h:85)
- `stk_dev_vp` — stk_dev_vp reads live D3D8 viewport origin/size for scis_vp_rect and rt_bind (src/stock/stock.h:87)
- `stk_frame` — stk_frame: reads stock current frame counter when a helper needs to identify a frame (src/stock/stock.h:84)
- `stk_rd16` — stk_rd16 performs a volatile 16-bit read through stock_ptr_t for HAL/shadow clients (src/stock/stock.h:81)
- `stk_bsp_ib` — stk_bsp_ib: finds the world’s triangle-index storage when a shadow receiver needs its geometry checked (src/stock/stock.h:108)
- `stk_cam` — stk_cam: copies the current camera, view corners and screen bounds needed for projection calculations (src/stock/stock.h:96)
- `stk_d3d_set_rt` — stk_d3d_set_rt calls stock D3D_SetRenderTarget 0x1812C0 with the requested colour/depth surfaces (src/stock/stock.h:91)
- `stk_d3d_set_scissors` — stk_d3d_set_scissors calls stock D3D_SetScissors 0x181D50 (src/stock/stock.h:89)
- `stk_d3d_set_vp` — stk_d3d_set_vp calls stock D3D_SetViewport 0x1817F0 for the current render target (src/stock/stock.h:93)
- `stk_rdf` — stk_rdf: reads a value directly from stock current data when a graphics helper requests it (src/stock/stock.h:82)
- `stk_slot_base` — stk_slot_base: reads where a world draw list begins so receiver triangle data can be located (src/stock/stock.h:109)
- `stk_vtype_stride` — stk_vtype_stride: reads the spacing between vertices of a given layout when receiver triangles are inspected (src/stock/stock.h:110)
- `stk_dev` — stk_dev: finds stock current graphics device when a helper needs live D3D state (src/stock/stock.h:85)
- `stk_ptr` — stk_ptr: wraps an stock location in a distinct type so GPU helpers can distinguish it from an ordinary number (src/stock/stock.h:14)
- `stk_off` — stk_off: finds a field within stock data for a helper that needs to read it (src/stock/stock.h:15)
- `stk_rd32` — stk_rd32 performs a volatile 32-bit read through stock_ptr_t for HAL/shadow clients (src/stock/stock.h:82)
- `stk_shadow` — stk_shadow: copies one stock shadow description for size and projection calculations (src/stock/stock.h:97)
- `stk_dev_scis` — stk_dev_scis reads live D3D8 scissor rectangles for scis_count/scis_query (src/stock/stock.h:87)
- `stk_dev_vp` — stk_dev_vp reads live D3D8 viewport origin/size for scis_vp_rect and rt_bind (src/stock/stock.h:89)
- `stk_frame` — stk_frame: reads stock current frame counter when a helper needs to identify a frame (src/stock/stock.h:86)
- `stk_rd16` — stk_rd16 performs a volatile 16-bit read through stock_ptr_t for HAL/shadow clients (src/stock/stock.h:83)
- `stk_bsp_ib` — stk_bsp_ib: finds the world’s triangle-index storage when a shadow receiver needs its geometry checked (src/stock/stock.h:110)
- `stk_cam` — stk_cam: copies the current camera, view corners and screen bounds needed for projection calculations (src/stock/stock.h:98)
- `stk_d3d_set_rt` — stk_d3d_set_rt calls stock D3D_SetRenderTarget 0x1812C0 with the requested colour/depth surfaces (src/stock/stock.h:93)
- `stk_d3d_set_scissors` — stk_d3d_set_scissors calls stock D3D_SetScissors 0x181D50 (src/stock/stock.h:91)
- `stk_d3d_set_vp` — stk_d3d_set_vp calls stock D3D_SetViewport 0x1817F0 for the current render target (src/stock/stock.h:95)
- `stk_rdf` — stk_rdf: reads a value directly from stock current data when a graphics helper requests it (src/stock/stock.h:84)
- `stk_slot_base` — stk_slot_base: reads where a world draw list begins so receiver triangle data can be located (src/stock/stock.h:111)
- `stk_vtype_stride` — stk_vtype_stride: reads the spacing between vertices of a given layout when receiver triangles are inspected (src/stock/stock.h:112)

## Hooks

| Stock site / function | Our entry | Stock work at this boundary |
|---|---|---|
| none in patch table | — | — |

## Neighbours

Calls: no observed cross-module calls.
Called by: hal (22), shadows (14).

## Buffers and lifetime

No indexed buffers.

## Knobs (source defaults)

No explicit knobs derived.

## Rules and check status

- Keep retail addresses, layouts and unsafe pointer conversions at the stock boundary with relied-upon sizes and offsets asserted. [no check yet]

## Mechanical flags

- 1 rules with no check

## Technique

```text
  Shared helpers; no independent pipeline.
```

Facts are conservative static candidates; unknown means unresolved.
