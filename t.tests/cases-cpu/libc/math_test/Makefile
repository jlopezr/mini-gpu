BASE ?= $(shell git rev-parse --show-toplevel)
PROGRAM := math_test
# Es una prueba de libc de CPU: no enlazar la pila ni el lanzador GPU comunes.
GPU_RUNTIME :=
# La libm no va en la lista comun: se pide donde se usa.
LIBC := "$(BASE)/runtime/src/string.c" "$(BASE)/runtime/src/stdlib.c" "$(BASE)/runtime/src/stdio.c" \
        "$(BASE)/runtime/src/math.c" "$(BASE)/runtime/src/strto.c" "$(BASE)/runtime/src/errno.c"
include $(BASE)/tools/c-program.mk

.PHONY: case
case: $(IMAGE)
