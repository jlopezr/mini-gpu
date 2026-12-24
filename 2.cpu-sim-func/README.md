# Simulador funcional de MiniCPU

Implementación Python de MiniISA utilizada como referencia de comportamiento.
Modela PC, 32 registros y memoria unificada byte-addressed, pero no las
latencias internas de la CPU FPGA.

**Va por delante del RTL, a propósito.** Implementa la ISA entera, incluidas
todas las extensiones posteriores a la v0.1:

| Extensión | RTL que la tiene |
|---|---|
| `LOADB`…`STOREH`, accesos de 8 y 16 bits | [`../19.fpga-cpu-hdmi-ls`](../19.fpga-cpu-hdmi-ls) |
| `JAL`, `JALR`, `JR` | 19 |
| Puerto serie en `0x80000200` | 19 |
| `MULHI`, `DIVU`, `REM`, `REMU` | [`../21.fpga-cpu-hdmi-alu`](../21.fpga-cpu-hdmi-alu) |
| `SHLI`, `SHRI`, `SARI` | 21 |
| `R0` cableado a cero | 21 |
| `BREAK`, `ERET`, `CSRR`, `CSRW`, `CSRRW`, excepciones precisas, interrupción, timer y controlador de interrupciones | [`../48.fpga-cpu-exceptions`](../48.fpga-cpu-exceptions) |

Lo último de la lista se describe en
[`isa.md`](../1.isa/isa.md#sistema-excepciones-y-csr-capability-exceptions) y en
[`mmio.md`](../1.isa/mmio.md) §10 y §11. En el simulador:

- Los CSR y las excepciones son parte de la CPU; con `STATUS.EE = 0` (reset) todo se
  comporta como antes. `CPU.irq` es la línea de interrupción.
- El timer y el controlador (`tools/sim_irq.py`) son **opcionales**, como la microSD:
  se pasan al constructor (`CPU(timer=TimerDevice(), intc=InterruptController())`) y
  solo entonces existen `0x80300000` y `0x80400000`. No hay todavía opciones de la
  línea de órdenes para activarlos.
- El timer cuenta **instrucciones retiradas**, no ciclos, y solo mientras la CPU corre.
- De las fuentes de nivel del controlador, el simulador conecta `SERIAL_RX` e `INPUT`;
  `AUDIO_LOW` queda a cero porque no modela audio.
- Pruebas: `test_minicpu_exceptions.py` y `test_sim_irq.py`.

Aquí es donde se prueba primero una instrucción nueva; por eso el backend
declara las ocho capacidades y los casos de
[`../t.tests/cases-cpu/extensions`](../t.tests/cases-cpu/extensions) corren aquí
sin placa.

**`R0` está cableado a cero** desde que lo está la 21, y es el único cambio de
esa lista que no es aditivo: un programa escrito para la v0.1 que use `R0` como
registro general se comporta distinto aquí, sin parar con error. Las escrituras
pasan todas por `CPU.set_register`, que es el único sitio del simulador que
escribe el banco, igual que en el RTL la condición vive dentro de
`register_file.v`.

**Lo que NO modela, deliberadamente**, es el camino rápido de `MULHI`/`REM` de
la 21: es invisible para la arquitectura —solo cambia ciclos— y el simulador no
tiene ciclos. Por eso `--backend both` sigue valiendo: `t.tests` ya excluye
`cycles` de la comparación diferencial.

Ejecutar sus pruebas:

```powershell
python -m unittest test_minicpu_sim.py
```

Consultar las opciones del simulador:

```powershell
python minicpu_sim.py --help
```

`raw_to_iter.py` convierte un framebuffer de palabras de 32 bits en el formato
`.iter` usado por los modelos de Mandelbrot. Para las pruebas compartidas entre
simulador y FPGA se recomienda usar [`../t.tests`](../t.tests).
