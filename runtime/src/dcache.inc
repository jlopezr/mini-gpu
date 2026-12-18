; ============================================================
; dcache.inc - coherencia de la D-cache de la CPU con quien escribe memoria
; detras de ella (la GPU, el ROP, el DMA)
;
; La D-cache de la CPU (dcache.v) es de escritura inmediata, y la GPU, el ROP y el
; DMA escriben la SDRAM por otro camino, sin pasar por ella. Si la CPU ya habia
; leido esas lineas, las relee de la cache y ve el dato viejo. Solo se invalidan
; al parar la CPU o con ROPWAIT INV (isa.md §7.5).
;
;   dcache_inv     la CPU va a LEER memoria que otro ha escrito: tira las lineas.
;   dcache_flush   otro va a LEER memoria que la CPU ha escrito: que ya este en
;                  la SDRAM.
;
; Llamada: JAL R31, dcache_inv   /   JAL R31, dcache_flush
; Son rutinas hoja: no tocan ningun registro salvo R31.
;
; ---- hoy ------------------------------------------------------------------
;
;   dcache_inv     = ROPWAIT INV. Es una instruccion de la capacidad `rop`: en una
;                  CPU sin ROP da ERROR_INVALID_OPCODE. Pensado para CPUs con
;                  D-cache, que hoy son las que tienen ROP (44, 45, 47). Una CPU
;                  sin D-cache no la necesita y no debe llamarla.
;   dcache_flush   = nada. La cache es de escritura inmediata, asi que no guarda
;                  lineas sucias. Lo que puede quedar sin volcar es el buffer de
;                  combinacion de escrituras (wb_dirty), y cualquier acceso MMIO
;                  lo vacia y espera a la SDRAM antes de seguir (cpu_dmem_adapter.v,
;                  ST_DRAIN): lanzar la GPU con gpu_run ya lo hace.
;
; ---- despues -------------------------------------------------------------
;
; Cuando exista una instruccion de barrera de datos (FENCE.D o equivalente, ver
; 46.mini-shell/TODO.md), solo cambia el cuerpo de estas dos rutinas; los
; programas que las llaman no.
; ============================================================

    .once
    .text

    .globl dcache_inv
dcache_inv:
    ROPWAIT INV
    JR R31

    .globl dcache_flush
dcache_flush:
    JR R31
