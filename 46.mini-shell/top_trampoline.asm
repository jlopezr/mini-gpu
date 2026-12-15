; Trampolin de la direccion 0 para el mini-shell residente en el ultimo MB de la RAM.
; La CPU arranca siempre en PC=0 y el monitor no puede cambiarlo, asi que aqui solo se salta.
; Si un programa cargado en 0 lo pisa, basta volver a escribir estas tres palabras.
; (LI con una constante grande ocupa dos palabras; JR, una.)
_start: LI R1, 0x01F00000
        JR R1
