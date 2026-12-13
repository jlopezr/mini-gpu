; Invalida la D-cache: lo llama vfs_pc.c despues de que el PC escriba en SDRAM.
; Solo se ejecuta si el PC ha aceptado una transferencia directa, cosa que solo
; pasa con un monitor que accede a memoria con la CPU en marcha (45), que tiene
; ROP. En cualquier otra CPU la rutina se ensambla pero no se llama.
    .globl vfs_dcache_invalidate
vfs_dcache_invalidate:
    ROPWAIT INV
    JR R31
