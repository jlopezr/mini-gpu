; El mismo caso en escritura: tampoco se descarta en silencio.
.include "mmio.inc"

    LI    R1, 0x80900000
    STORE R2, R1, 0
    HALT
