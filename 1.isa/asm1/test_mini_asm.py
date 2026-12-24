"""Pruebas del ensamblador: directivas de datos y etiquetas como inmediato.

El resto del ensamblador se prueba de hecho en cada caso de `t.tests`, que
ensambla programas reales. Lo que se fija aqui es lo que ese camino NO ejercita:
las directivas `.word` y `.string`, y la aritmetica de etiquetas alrededor de
ellas, que es donde un error deja todas las etiquetas posteriores mal sin que
nada se queje.
"""

from __future__ import annotations

import tempfile
import unittest
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from mini_asm import (AsmError, assemble, assemble_bytes, default_output, first_pass,
                      format_listing, strip_comment, write_binary)


class DefaultOutputTest(unittest.TestCase):
    def test_default_goes_to_build_next_to_source(self):
        self.assertEqual(default_output(Path("caso/band.asm")),
                         Path("caso/_build/band.bin"))

    def test_write_binary_creates_missing_folder(self):
        with tempfile.TemporaryDirectory() as tmp:
            destino = Path(tmp, "_build", "p.bin")
            write_binary(b"\x01\x02\x03\x04", destino)
            self.assertEqual(destino.read_bytes(), b"\x01\x02\x03\x04")


class StripCommentTest(unittest.TestCase):

    def test_comentario_normal(self):
        self.assertEqual(strip_comment("ADD R1, R2, R3  ; suma"), "ADD R1, R2, R3")
        self.assertEqual(strip_comment("NOP # nada"), "NOP")

    def test_dentro_de_comillas_no_es_comentario(self):
        """Desde que existe `.string`, un `;` puede ser parte del mensaje."""
        self.assertEqual(strip_comment('.string "a ; b"'), '.string "a ; b"')
        self.assertEqual(strip_comment('.string "x # y"  ; de verdad'),
                         '.string "x # y"')

    def test_comillas_escapadas(self):
        self.assertEqual(strip_comment('.string "di \\"hola\\"" ; ya'),
                         '.string "di \\"hola\\""')


class WordDirectiveTest(unittest.TestCase):

    def test_valores_sueltos(self):
        self.assertEqual(assemble(".word 1, 2, 0x10"), [1, 2, 16])

    def test_negativos_en_complemento_a_dos(self):
        self.assertEqual(assemble(".word -1"), [0xFFFFFFFF])

    def test_acepta_etiquetas(self):
        """Es lo que permite escribir una tabla de direcciones."""
        fuente = "\n".join([
            "    BRA fin",
            "destino:",
            "    NOP",
            "fin:",
            "    .word destino, 0",
        ])
        palabras = assemble(fuente)
        self.assertEqual(palabras[-2], 4)   # `destino` esta en 0x04
        self.assertEqual(palabras[-1], 0)

    def test_fuera_de_rango(self):
        with self.assertRaises(AsmError):
            assemble(".word 0x1_0000_0000")

    def test_sin_operandos(self):
        with self.assertRaises(AsmError):
            assemble(".word")


class StringDirectiveTest(unittest.TestCase):

    def test_termina_en_nul_y_se_rellena(self):
        # "ok" son dos bytes, mas el NUL son tres, y se rellena hasta cuatro.
        self.assertEqual(assemble('.string "ok"'), [0x00006B6F])

    def test_ocupa_un_numero_entero_de_palabras(self):
        # Cuatro caracteres mas el NUL son cinco: dos palabras.
        self.assertEqual(len(assemble('.string "abcd"')), 2)

    def test_escapes(self):
        self.assertEqual(assemble('.string "\\n"'), [0x0000000A])
        self.assertEqual(assemble('.string "\\\\"'), [0x0000005C])

    def test_escape_desconocido(self):
        with self.assertRaises(AsmError):
            assemble('.string "\\q"')

    def test_sin_comillas(self):
        with self.assertRaises(AsmError):
            assemble('.string hola')


class LabelArithmeticTest(unittest.TestCase):

    def test_una_directiva_desplaza_las_etiquetas_siguientes(self):
        """El fallo que esto evita: contar 4 bytes por linea pase lo que pase.

        `tabla` ocupa tres palabras, asi que `despues` cae en 0x10 y no en 0x08.
        """
        fuente = "\n".join([
            "    NOP",
            "tabla:",
            "    .word 1, 2, 3",
            "despues:",
            "    NOP",
        ])
        _, labels, _, _ = first_pass(fuente)
        self.assertEqual(labels["tabla"], 4)
        self.assertEqual(labels["despues"], 16)

    def test_una_cadena_tambien(self):
        fuente = "\n".join([
            "mensaje:",
            '    .string "hola"',   # 4 + NUL = 5 -> 2 palabras
            "despues:",
            "    NOP",
        ])
        _, labels, _, _ = first_pass(fuente)
        self.assertEqual(labels["despues"], 8)

    def test_movi_con_etiqueta_carga_su_direccion(self):
        fuente = "\n".join([
            "    MOVI R1, mensaje",
            "    HALT",
            "mensaje:",
            '    .string "hi"',
        ])
        palabras = assemble(fuente)
        # MOVI R1, imm16 -> el inmediato es 0x08, la direccion de `mensaje`.
        self.assertEqual(palabras[0] & 0xFFFF, 8)

    def test_una_etiqueta_demasiado_lejos_para_movi(self):
        """Mas alla de 32 KiB hay que usar MOVHI + ORI, y se dice."""
        fuente = ["    MOVI R1, lejos"] + ["    NOP"] * 9000 + ["lejos:", "    NOP"]
        with self.assertRaises(AsmError) as error:
            assemble("\n".join(fuente))
        self.assertIn("MOVI", str(error.exception))


class LoadAddressTest(unittest.TestCase):

    def test_la_carga_la_direccion_completa(self):
        palabras = assemble("LA R3, datos\nHALT\ndatos:\n.word 0x12345678\n")
        self.assertEqual(len(palabras), 4)
        self.assertEqual(palabras[0] & 0xFFFF, 0)
        self.assertEqual(palabras[1] & 0xFFFF, 12)

    def test_la_admite_aritmetica_de_etiquetas(self):
        palabras = assemble("LA R1, tabla+4\nHALT\ntabla:\n.word 1, 2\n")
        self.assertEqual(palabras[1] & 0xFFFF, 16)

    def test_li_con_literal_corto_es_una_palabra(self):
        for texto, imm in (("0", 0), ("100", 100), ("-1", 0xFFFF), ("-32768", 0x8000),
                           ("32767", 0x7FFF), ("0x7FFF", 0x7FFF), ("3+4", 7)):
            with self.subTest(literal=texto):
                palabras = assemble(f"LI R2, {texto}\n")
                self.assertEqual(palabras, assemble(f"MOVI R2, {texto}\n"))
                self.assertEqual(palabras[0] & 0xFFFF, imm)

    def test_li_con_literal_largo_sigue_siendo_dos_palabras(self):
        for texto in ("32768", "-32769", "0x12345678", "0xFFFFFFFF"):
            with self.subTest(literal=texto):
                self.assertEqual(len(assemble(f"LI R2, {texto}\n")), 2)

    def test_li_simbolico_cercano_es_una_palabra(self):
        """Una etiqueta que cabe en 16 bits no necesita MOVHI + ORI."""
        palabras = assemble("LI R1, datos\nHALT\ndatos:\n.word 1\n")
        self.assertEqual(len(palabras), 3)
        self.assertEqual(palabras[0], assemble("MOVI R1, 8\n")[0])
        # Lo mismo con un `.equ`, y con aritmetica de etiquetas.
        self.assertEqual(assemble(".equ N, 5\nLI R1, N\n"), assemble("MOVI R1, 5\n"))
        self.assertEqual(len(assemble("LI R1, datos+4\nHALT\ndatos:\n.word 1, 2\n")), 4)

    def test_andi_ori_xori_admiten_equ_y_aritmetica_como_el_resto(self):
        """El grupo sin signo solo aceptaba literales; MOVI, ADDI y LOAD no."""
        for op in ("ANDI", "ORI", "XORI"):
            with self.subTest(op=op):
                self.assertEqual(assemble(f".equ M, 0x80\n{op} R1, R2, M\n"),
                                 assemble(f"{op} R1, R2, 0x80\n"))
                self.assertEqual(assemble(f".equ M, 0x80\n{op} R1, R2, M+8\n"),
                                 assemble(f"{op} R1, R2, 0x88\n"))
        # Una etiqueta es su direccion, y el rango sigue siendo el sin signo de 16 bits.
        self.assertEqual(assemble("ORI R1, R0, datos\nHALT\ndatos:\n.word 1\n")[0],
                         assemble("ORI R1, R0, 8\n")[0])
        self.assertEqual(assemble(".equ M, 0xFFFF\nANDI R1, R2, M\n"),
                         assemble("ANDI R1, R2, 65535\n"))
        for fuente in (".equ M, 0x10000\nANDI R1, R2, M\n", ".equ M, -1\nORI R1, R2, M\n"):
            with self.subTest(fuente=fuente), self.assertRaises(AsmError):
                assemble(fuente)

    def test_la_sigue_siempre_en_dos_palabras(self):
        self.assertEqual(len(assemble("LA R1, 5\n")), 2)
        self.assertEqual(len(assemble("LA R1, datos\nHALT\ndatos:\n.word 1\n")), 4)

    def test_li_simbolico_entre_32_y_64_kib_usa_ori_desde_r0(self):
        # `datos` cae en 4 + 39996 = 40000: no cabe en un MOVI, si en un ORI.
        fuente = "LI R1, datos\n.space 39996\ndatos:\n.word 1\n"
        palabras = assemble(fuente)
        self.assertEqual(palabras[0], assemble("ORI R1, R0, 40000\n")[0])
        self.assertEqual(len(palabras), 1 + 39996 // 4 + 1)

    def test_li_simbolico_pasado_de_64_kib_sigue_en_dos_palabras(self):
        palabras = assemble("LI R1, datos\n.space 70000\ndatos:\n.word 1\n")
        self.assertEqual(palabras[0] >> 26, assemble("MOVHI R1, 0\n")[0] >> 26)
        self.assertEqual(palabras[1] >> 26, assemble("ORI R1, R1, 0\n")[0] >> 26)

    def test_relajacion_en_el_limite_de_64_kib(self):
        """Con el LI de una palabra, `x` cae en 4 + N. En 65535 todavia cabe y
        el LI se queda en 4 bytes; un byte mas (65536) no cabe, el LI pasa a 8
        y `x` sube a 65540, que sigue sin caber."""
        cabe = assemble("LI R1, x\n.space 65531\nx:\n.word 1\n")
        self.assertEqual(cabe[0], assemble("ORI R1, R0, 65535\n")[0])
        no_cabe = assemble("LI R1, x\n.space 65532\nx:\n.word 1\n")
        self.assertEqual(no_cabe[0] >> 26, assemble("MOVHI R1, 0\n")[0] >> 26)
        # La mitad baja cargada es la direccion real, con el LI ya de 8 bytes.
        self.assertEqual(no_cabe[1] & 0xFFFF, 65540 & 0xFFFF)

    def test_li_no_resuelto_sigue_siendo_error_en_la_pasada_2(self):
        with self.assertRaises(AsmError):
            assemble("LI R1, no_existe\n")

    def test_varios_li_se_relajan_a_la_vez_y_las_etiquetas_cuadran(self):
        fuente = "\n".join(["LI R1, a", "LI R2, b", "LI R3, 0x12345678",
                            "a:", "NOP", "b:", "HALT"])
        palabras = assemble(fuente)
        # 1 + 1 + 2 palabras antes de `a` (16), `b` en 20.
        self.assertEqual(palabras[0] & 0xFFFF, 16)
        self.assertEqual(palabras[1] & 0xFFFF, 20)

    def test_li_corto_no_desplaza_mal_las_etiquetas(self):
        palabras = assemble("LI R1, 5\nLI R2, 0x12345678\nfin:\nLA R3, fin\n")
        # 1 + 2 palabras antes de `fin`: su direccion es 12.
        self.assertEqual(palabras[3 + 1] & 0xFFFF, 12)

    def test_la_exige_dos_operandos(self):
        with self.assertRaises(AsmError) as error:
            assemble("LA R1\n")
        self.assertIn("LA requiere", str(error.exception))


class IncbinTest(unittest.TestCase):

    def test_inserta_binario_sin_reinterpretarlo(self):
        with tempfile.TemporaryDirectory() as tmp:
            Path(tmp, "datos.bin").write_bytes(b"\x01\x02\x03\x04\x05")
            source = '.byte 0xAA\ndatos:\n.incbin "datos.bin"\nfin:\n'
            image = assemble_bytes(source, Path(tmp), "prog.asm")
            _, labels, _, _ = first_pass(source, Path(tmp), "prog.asm")
        self.assertEqual(image, b"\xAA\x01\x02\x03\x04\x05\x00\x00")
        self.assertEqual(labels["datos"], 1)
        self.assertEqual(labels["fin"], 6)

    def test_inserta_hex_como_palabras_little_endian(self):
        with tempfile.TemporaryDirectory() as tmp:
            Path(tmp, "datos.hex").write_text(
                "12345678\n0000000A\n", encoding="ascii")
            image = assemble_bytes('.incbin "datos.hex"\n', Path(tmp), "prog.asm")
        self.assertEqual(image, b"\x78\x56\x34\x12\x0A\x00\x00\x00")

    def test_resuelve_desde_la_carpeta_del_include(self):
        with tempfile.TemporaryDirectory() as tmp:
            sub = Path(tmp, "sub")
            sub.mkdir()
            Path(sub, "datos.bin").write_bytes(b"ABCD")
            Path(sub, "tabla.inc").write_text(
                '.incbin "datos.bin"\n', encoding="utf-8")
            image = assemble_bytes(
                '.include "sub/tabla.inc"\n', Path(tmp), "prog.asm")
        self.assertEqual(image, b"ABCD")

    def test_rechaza_extension_desconocida(self):
        with tempfile.TemporaryDirectory() as tmp:
            Path(tmp, "datos.txt").write_text("00", encoding="ascii")
            with self.assertRaises(AsmError) as error:
                assemble('.incbin "datos.txt"\n', Path(tmp), "prog.asm")
        self.assertIn("solo admite", str(error.exception))

    def test_fichero_ausente_informa_la_ruta(self):
        with tempfile.TemporaryDirectory() as tmp:
            with self.assertRaises(AsmError) as error:
                assemble('.incbin "ausente.bin"\n', Path(tmp), "prog.asm")
        self.assertIn("ausente.bin", str(error.exception))


class ShiftInmediatoTest(unittest.TestCase):
    """SHLI, SHRI y SARI: formato vigente de isa.md §3.

    No hay opcodes nuevos. Son SHL, SHR y SAR con el bit 10 del campo `extra`
    puesto y la cantidad en el campo Rb. El ensamblador es el unico sitio donde
    ese detalle se puede comprobar sin ejecutar nada, y es facil equivocarse de
    bit, asi que aqui se fijan los encodings enteros.
    """

    def test_encoding_completo(self):
        palabras = assemble("SHLI R1, R2, 5")
        # opcode 0x07, Rd=1, Ra=2, Rb=5, extra=0x400
        esperado = (0x07 << 26) | (1 << 21) | (2 << 16) | (5 << 11) | 0x400
        self.assertEqual(palabras[0], esperado)

    def test_los_tres_reusan_el_opcode_de_su_version_con_registro(self):
        inmediatas = assemble("SHLI R1, R2, 3\nSHRI R1, R2, 3\nSARI R1, R2, 3")
        registros = assemble("SHL R1, R2, R3\nSHR R1, R2, R3\nSAR R1, R2, R3")
        for inmediata, registro in zip(inmediatas, registros):
            # Mismo opcode y mismos campos; lo unico que cambia es el bit 10.
            self.assertEqual(inmediata >> 26, registro >> 26)
            self.assertEqual(inmediata ^ registro, 0x400)

    def test_los_bordes_de_la_cantidad(self):
        self.assertEqual(assemble("SHLI R1, R2, 0")[0] & 0xF800, 0)
        self.assertEqual((assemble("SHLI R1, R2, 31")[0] >> 11) & 0x1F, 31)

    def test_cantidad_fuera_de_rango(self):
        """32 no cabe en cinco bits y truncarla en silencio seria peor."""
        for cantidad in ("32", "-1", "100"):
            with self.assertRaises(AsmError) as error:
                assemble(f"SHLI R1, R2, {cantidad}")
            self.assertIn("0..31", str(error.exception))

    def test_extra_a_cero_salvo_el_bit_del_modo(self):
        for texto in ("SHLI R1, R2, 5", "SHRI R1, R2, 5", "SARI R1, R2, 5"):
            self.assertEqual(assemble(texto)[0] & 0x3FF, 0)

    def test_la_forma_con_registro_no_pone_el_bit(self):
        self.assertEqual(assemble("SHL R1, R2, R3")[0] & 0x7FF, 0)


class AluExtendidaTest(unittest.TestCase):
    """MULHI, DIVU, REM y REMU: las cuatro reservadas de 1.isa/isa.md §3."""

    def test_opcodes(self):
        esperados = {"MULHI": 0x0B, "DIVU": 0x0D, "REM": 0x0E, "REMU": 0x0F}
        for mnemonico, opcode in esperados.items():
            palabra = assemble(f"{mnemonico} R1, R2, R3")[0]
            self.assertEqual(palabra >> 26, opcode, mnemonico)
            # R-Type con `extra` a cero, que es lo que exige el decodificador.
            self.assertEqual(palabra & 0x7FF, 0, mnemonico)
            self.assertEqual((palabra >> 21) & 0x1F, 1)
            self.assertEqual((palabra >> 16) & 0x1F, 2)
            self.assertEqual((palabra >> 11) & 0x1F, 3)

    def test_exigen_tres_operandos(self):
        with self.assertRaises(AsmError):
            assemble("MULHI R1, R2")


class CompareTest(unittest.TestCase):
    """SLT y SLTU: comparaciones materializadas, capability `compare`."""

    def test_opcodes(self):
        esperados = {"SLT": 0x26, "SLTU": 0x27}
        for mnemonico, opcode in esperados.items():
            palabra = assemble(f"{mnemonico} R1, R2, R3")[0]
            self.assertEqual(palabra >> 26, opcode, mnemonico)
            # R-Type con `extra` a cero, igual que ADD.
            self.assertEqual(palabra & 0x7FF, 0, mnemonico)
            self.assertEqual((palabra >> 21) & 0x1F, 1)
            self.assertEqual((palabra >> 16) & 0x1F, 2)
            self.assertEqual((palabra >> 11) & 0x1F, 3)

    def test_exigen_tres_operandos(self):
        with self.assertRaises(AsmError):
            assemble("SLT R1, R2")


class EtiquetaLocalTest(unittest.TestCase):
    """Etiquetas `@x`, locales a la ultima global.

    Existen por los `.include`: sin ellas `drawline.inc` se apropiaba de nueve
    nombres globales, ocho de los cuales son saltos internos.
    """

    def test_el_mismo_nombre_en_dos_ambitos(self):
        """Lo que justifica la funcion: dos rutinas con su propio `@loop`."""
        palabras = assemble(
            "uno:\n"
            "@loop:\n"
            "    ADD R1, R2, R3\n"
            "    BNE R1, R0, @loop\n"
            "dos:\n"
            "@loop:\n"
            "    SUB R1, R2, R3\n"
            "    BNE R1, R0, @loop\n"
        )
        self.assertEqual(len(palabras), 4)
        # Cada BNE salta a SU @loop, no al del otro ambito. El offset es
        # relativo a PC+4 y va en palabras, asi que volver a la instruccion
        # de arriba son -2, no -1.
        for indice in (1, 3):
            self.assertEqual(palabras[indice] & 0xFFFF, 0xFFFE)

    def test_sin_etiqueta_global_antes(self):
        with self.assertRaises(AsmError) as caja:
            assemble("@x:\n    HALT\n")
        self.assertIn("sin ninguna etiqueta global", str(caja.exception))

    def test_local_no_definida_se_explica_con_su_nombre(self):
        """El nombre interno es `a@no_existe`, que no lo escribio nadie."""
        with self.assertRaises(AsmError) as caja:
            assemble("a:\n    BRA @no_existe\n")
        mensaje = str(caja.exception)
        self.assertIn("etiqueta no definida", mensaje)
        self.assertIn("@no_existe", mensaje)
        self.assertIn("local de a", mensaje)

    def test_una_local_no_abre_ambito(self):
        """Si `@a` abriera ambito, `@b` perteneceria a `@a` y no a `g`."""
        palabras = assemble(
            "g:\n@a:\n    NOP\n@b:\n    NOP\n    BRA @a\n"
        )
        self.assertEqual(len(palabras), 3)
        self.assertEqual(palabras[2] & 0xFFFF, 0xFFFD)   # tres atras

    def test_arroba_dentro_de_una_cadena_no_es_etiqueta(self):
        palabras = assemble('g:\n    .string "a@b"\n')
        self.assertEqual(len(palabras), 1)               # 4 bytes: a @ b NUL

    def test_no_choca_con_una_global_del_mismo_nombre(self):
        palabras = assemble(
            "loop:\n    NOP\n"
            "g:\n@loop:\n    NOP\n    BRA @loop\n    BRA loop\n"
        )
        self.assertEqual(len(palabras), 4)
        self.assertEqual(palabras[2] & 0xFFFF, 0xFFFE)   # @loop, la de arriba
        self.assertEqual(palabras[3] & 0xFFFF, 0xFFFC)   # loop global, cuatro


class EtiquetaDelCompiladorTest(unittest.TestCase):
    """Las `L.n` de lcc son privadas del fichero: cada compilacion las numera desde 1."""

    def escribir(self, carpeta, nombre, texto):
        ruta = Path(carpeta) / nombre
        ruta.write_text(texto, encoding="utf-8")
        return ruta

    def test_dos_ficheros_con_la_misma_L_se_pueden_incluir(self):
        trozo = "{f}:\n    BRA L.2\n    NOP\nL.2:\n    HALT\n"
        with tempfile.TemporaryDirectory() as tmp:
            self.escribir(tmp, "a.s", trozo.format(f="fa"))
            self.escribir(tmp, "b.s", trozo.format(f="fb"))
            programa = '.include "a.s"\n.include "b.s"\n'
            palabras = assemble(programa, Path(tmp), "prog.asm")
        self.assertEqual(len(palabras), 6)
        # cada BRA salta a SU L.2 (dos palabras mas alla), no a la del otro fichero
        self.assertEqual(palabras[0] & 0x03FFFFFF, 1)
        self.assertEqual(palabras[3] & 0x03FFFFFF, 1)

    def test_el_fuente_principal_conserva_sus_nombres(self):
        with tempfile.TemporaryDirectory() as tmp:
            self.escribir(tmp, "a.s", "fa:\n    BRA L.2\nL.2:\n    HALT\n")
            programa = 'BRA L.2\nL.2:\n    NOP\n.include "a.s"\n'
            lineas, etiquetas, _, _ = first_pass(programa, Path(tmp), "prog.asm")
        self.assertIn("L.2", etiquetas)
        self.assertIn("L.1.2", etiquetas)

    def test_los_datos_de_lcc_las_comparten_las_funciones_del_fichero(self):
        """Un literal `L.5` en `.data` lo usan dos funciones del MISMO fichero."""
        trozo = ("f:\n    LI R1, L.5\n    JR R31\n"
                 "g:\n    LI R1, L.5\n    JR R31\n"
                 ".data\nL.5:\n    .word 7\n")
        with tempfile.TemporaryDirectory() as tmp:
            self.escribir(tmp, "a.s", trozo)
            palabras = assemble('HALT\n.include "a.s"\n', Path(tmp), "prog.asm")
        self.assertGreater(len(palabras), 0)

    def test_dentro_de_una_cadena_no_se_toca(self):
        with tempfile.TemporaryDirectory() as tmp:
            self.escribir(tmp, "a.s", 'f:\n    .string "ver L.2 aqui"\n')
            image = assemble_bytes('HALT\n.include "a.s"\n', Path(tmp), "prog.asm")
        self.assertIn(b"ver L.2 aqui", image)


class IncludeTest(unittest.TestCase):
    """`.include`, que existe porque `drawline` estaba copiado en tres sitios.

    Sin espacios de nombres, lo que hay que vigilar no es que la inclusion
    funcione --eso es pegar texto-- sino que los fallos se expliquen: quien
    define un label dos veces, que fichero falta, y donde esta el ciclo.
    """

    def escribir(self, carpeta, nombre, texto):
        ruta = Path(carpeta) / nombre
        ruta.write_text(texto, encoding="utf-8")
        return ruta

    def test_incluye_desde_la_carpeta_del_fuente(self):
        with tempfile.TemporaryDirectory() as tmp:
            self.escribir(tmp, "trozo.inc", "sumar:\n    ADD R1, R2, R3\n    RET\n")
            programa = 'JAL R31, sumar\nHALT\n.include "trozo.inc"\n'
            palabras = assemble(programa, Path(tmp), "prog.asm")
        # JAL, HALT, ADD, RET
        self.assertEqual(len(palabras), 4)

    def test_carpeta_de_busqueda_adicional(self):
        """El `-I`: el fichero no esta junto al fuente sino en la biblioteca."""
        with tempfile.TemporaryDirectory() as fuente, \
                tempfile.TemporaryDirectory() as lib:
            self.escribir(lib, "trozo.inc", "    NOP\n")
            palabras = assemble('HALT\n.include "trozo.inc"\n',
                                Path(fuente), "prog.asm", (Path(lib),))
        self.assertEqual(len(palabras), 2)

    def test_la_carpeta_del_fuente_gana_al_include_dir(self):
        """Un trozo local con el mismo nombre tiene que ganar al compartido.

        Si no, cambiar la biblioteca romperia programas ajenos en silencio.
        """
        with tempfile.TemporaryDirectory() as fuente, \
                tempfile.TemporaryDirectory() as lib:
            self.escribir(fuente, "trozo.inc", "    NOP\n    NOP\n")
            self.escribir(lib, "trozo.inc", "    NOP\n")
            palabras = assemble('.include "trozo.inc"\n',
                                Path(fuente), "prog.asm", (Path(lib),))
        self.assertEqual(len(palabras), 2)

    def test_include_anidado_resuelve_desde_su_propia_carpeta(self):
        with tempfile.TemporaryDirectory() as tmp:
            sub = Path(tmp) / "sub"
            sub.mkdir()
            self.escribir(sub, "hoja.inc", "    NOP\n")
            self.escribir(sub, "rama.inc", '    NOP\n.include "hoja.inc"\n')
            palabras = assemble('.include "sub/rama.inc"\n', Path(tmp), "prog.asm")
        self.assertEqual(len(palabras), 2)

    def test_label_duplicado_dice_los_dos_sitios(self):
        with tempfile.TemporaryDirectory() as tmp:
            self.escribir(tmp, "trozo.inc", "sumar:\n    RET\n")
            with self.assertRaises(AsmError) as caja:
                assemble('sumar:\n    RET\n.include "trozo.inc"\n',
                         Path(tmp), "prog.asm")
        mensaje = str(caja.exception)
        self.assertIn("sumar", mensaje)
        self.assertIn("trozo.inc", mensaje)      # donde se choca
        self.assertIn("prog.asm", mensaje)       # donde estaba ya definido

    def test_ciclo_detectado(self):
        with tempfile.TemporaryDirectory() as tmp:
            self.escribir(tmp, "a.inc", '.include "b.inc"\n')
            self.escribir(tmp, "b.inc", '.include "a.inc"\n')
            with self.assertRaises(AsmError) as caja:
                assemble('.include "a.inc"\n', Path(tmp), "prog.asm")
        self.assertIn("circular", str(caja.exception))

    def test_fichero_que_falta_dice_donde_se_ha_mirado(self):
        with tempfile.TemporaryDirectory() as fuente, \
                tempfile.TemporaryDirectory() as lib:
            with self.assertRaises(AsmError) as caja:
                assemble('.include "no_existe.inc"\n',
                         Path(fuente), "prog.asm", (Path(lib),))
        mensaje = str(caja.exception)
        self.assertIn("no_existe.inc", mensaje)
        self.assertIn(lib, mensaje)

    def test_sin_carpeta_base_el_error_lo_explica(self):
        """Los simuladores ensamblan cadenas sueltas: ahi no hay desde donde."""
        with self.assertRaises(AsmError) as caja:
            assemble('.include "trozo.inc"\n')
        self.assertIn("relativa", str(caja.exception))

    def test_ruta_sin_comillas(self):
        with self.assertRaises(AsmError):
            assemble(".include trozo.inc\n", Path("."), "prog.asm")

    def test_once_evita_la_segunda_inclusion(self):
        with tempfile.TemporaryDirectory() as tmp:
            self.escribir(tmp, "trozo.inc", "    .once\nsumar:\n    RET\n")
            palabras = assemble(
                'HALT\n.include "trozo.inc"\n.include "trozo.inc"\n',
                Path(tmp), "prog.asm")
        self.assertEqual(len(palabras), 2)      # HALT + RET, no RET dos veces

    def test_sin_once_la_segunda_inclusion_choca(self):
        """El contraste del anterior: `.once` es opt-in, no el comportamiento.

        Incluir dos veces a proposito es legitimo --una tabla que se quiere
        emitir dos veces-- asi que `.include` no deduplica por su cuenta.
        """
        with tempfile.TemporaryDirectory() as tmp:
            self.escribir(tmp, "trozo.inc", "sumar:\n    RET\n")
            with self.assertRaises(AsmError) as caja:
                assemble('.include "trozo.inc"\n.include "trozo.inc"\n',
                         Path(tmp), "prog.asm")
        self.assertIn("duplicado", str(caja.exception))

    def test_once_en_diamante(self):
        """El caso que motiva `.once`: A y B piden C, y el programa pide los dos.

        Es la forma que tiene drawline.inc de arrastrar putpixel.inc sin
        chocar con el programa que tambien lo incluye.
        """
        with tempfile.TemporaryDirectory() as tmp:
            self.escribir(tmp, "c.inc", "    .once\nhoja:\n    RET\n")
            self.escribir(tmp, "a.inc", '.include "c.inc"\na:\n    RET\n')
            self.escribir(tmp, "b.inc", '.include "c.inc"\nb:\n    RET\n')
            palabras = assemble('HALT\n.include "a.inc"\n.include "b.inc"\n',
                                Path(tmp), "prog.asm")
        # HALT + hoja + a + b: la hoja una sola vez
        self.assertEqual(len(palabras), 4)

    def test_once_en_el_principal_no_hace_nada(self):
        """Un .asm puede querer ensamblarse suelto Y ser incluido por otro, asi
        que marcarlo no puede impedir lo primero."""
        palabras = assemble("    .once\n    HALT\n")
        self.assertEqual(len(palabras), 1)

    def test_las_secciones_del_incluido_cuentan(self):
        """Un .inc que mete datos en .rodata no descoloca el .text de quien lo
        incluye: las secciones se reordenan al final, como siempre."""
        with tempfile.TemporaryDirectory() as tmp:
            self.escribir(tmp, "tabla.inc",
                          "    .rodata\ntabla:\n    .word 1, 2\n    .text\n")
            palabras = assemble(
                'MOVI R1, tabla\nHALT\n.include "tabla.inc"\n',
                Path(tmp), "prog.asm")
        # dos instrucciones y dos palabras de datos, y la tabla detras del texto
        self.assertEqual(len(palabras), 4)
        self.assertEqual(palabras[0] & 0xFFFF, 8)


class ConditionalTest(unittest.TestCase):
    """`.ifdef`/`.ifndef`/`.else`/`.endif`, con los simbolos de `-D`.

    Se comprueba lo que cada rama emite (el numero de palabras) y, sobre todo,
    que los errores digan donde esta la directiva mal puesta.
    """

    PROGRAMA = (".ifdef BOARD\n    NOP\n    NOP\n.else\n    NOP\n.endif\n    HALT\n")

    def palabras(self, texto, *defines):
        return len(assemble(texto, defines=frozenset(defines)))

    def test_ifdef_con_y_sin_simbolo(self):
        self.assertEqual(self.palabras(self.PROGRAMA, "BOARD"), 3)
        self.assertEqual(self.palabras(self.PROGRAMA), 2)

    def test_ifndef_es_el_contrario(self):
        texto = ".ifndef BOARD\n    NOP\n.endif\n    HALT\n"
        self.assertEqual(self.palabras(texto), 2)
        self.assertEqual(self.palabras(texto, "BOARD"), 1)

    def test_sin_else(self):
        texto = ".ifdef BOARD\n    NOP\n.endif\n    HALT\n"
        self.assertEqual(self.palabras(texto, "BOARD"), 2)
        self.assertEqual(self.palabras(texto), 1)

    def test_anidados(self):
        texto = (".ifdef A\n    NOP\n.ifdef B\n    NOP\n    NOP\n.else\n    NOP\n    NOP\n    NOP\n"
                 ".endif\n.else\n.ifdef B\n    NOP\n    NOP\n    NOP\n    NOP\n.endif\n.endif\n    HALT\n")
        self.assertEqual(self.palabras(texto, "A", "B"), 4)
        self.assertEqual(self.palabras(texto, "A"), 5)
        self.assertEqual(self.palabras(texto, "B"), 5)
        self.assertEqual(self.palabras(texto), 1)

    def test_rama_descartada_no_se_ensambla(self):
        """Ni una instruccion invalida ni una etiqueta repetida en la rama muerta."""
        texto = (".ifdef BOARD\n    INVENTADA R1\nx:\nx:\n.endif\n    HALT\n")
        self.assertEqual(self.palabras(texto), 1)

    def test_etiquetas_distintas_por_rama(self):
        """El caso de gpu_runtime: la misma etiqueta definida en las dos ramas."""
        texto = ("f:\n.ifdef BOARD\n    NOP\n    BRA f\n.else\n    HALT\n    BRA f\n.endif\n")
        self.assertEqual(self.palabras(texto, "BOARD"), 2)
        self.assertEqual(self.palabras(texto), 2)

    def test_rama_descartada_no_lee_sus_include(self):
        with tempfile.TemporaryDirectory() as tmp:
            texto = ".ifdef BOARD\n.include \"no_existe.inc\"\n.endif\n    HALT\n"
            palabras = assemble(texto, Path(tmp), "prog.asm")
        self.assertEqual(len(palabras), 1)

    def test_include_dentro_de_una_rama_activa(self):
        with tempfile.TemporaryDirectory() as tmp:
            (Path(tmp) / "trozo.inc").write_text("    NOP\n    NOP\n", encoding="utf-8")
            texto = ".ifdef BOARD\n.include \"trozo.inc\"\n.endif\n    HALT\n"
            self.assertEqual(len(assemble(texto, Path(tmp), "prog.asm",
                                          defines=frozenset({"BOARD"}))), 3)
            self.assertEqual(len(assemble(texto, Path(tmp), "prog.asm")), 1)

    def test_el_incluido_ve_los_mismos_simbolos(self):
        with tempfile.TemporaryDirectory() as tmp:
            (Path(tmp) / "trozo.inc").write_text(
                ".ifdef BOARD\n    NOP\n.else\n    NOP\n    NOP\n.endif\n", encoding="utf-8")
            texto = '.include "trozo.inc"\n    HALT\n'
            self.assertEqual(len(assemble(texto, Path(tmp), "prog.asm",
                                          defines=frozenset({"BOARD"}))), 2)
            self.assertEqual(len(assemble(texto, Path(tmp), "prog.asm")), 3)

    def test_las_lineas_conservan_su_numero_original(self):
        """Un error tras una rama descartada cita la linea real del fuente."""
        texto = ".ifdef BOARD\n    NOP\n.endif\n    INVENTADA R1\n"
        with self.assertRaisesRegex(AsmError, "línea 4"):
            assemble(texto)

    def test_once_en_rama_descartada_no_marca_el_fichero(self):
        with tempfile.TemporaryDirectory() as tmp:
            (Path(tmp) / "trozo.inc").write_text(
                ".ifdef BOARD\n    .once\n.endif\n    NOP\n", encoding="utf-8")
            texto = '.include "trozo.inc"\n.include "trozo.inc"\n'
            self.assertEqual(len(assemble(texto, Path(tmp), "prog.asm")), 2)
            self.assertEqual(len(assemble(texto, Path(tmp), "prog.asm",
                                          defines=frozenset({"BOARD"}))), 1)

    def test_endif_sin_ifdef(self):
        with self.assertRaisesRegex(AsmError, "línea 1: .endif sin .ifdef"):
            assemble(".endif\n")

    def test_else_sin_ifdef(self):
        with self.assertRaisesRegex(AsmError, "línea 1: .else sin .ifdef"):
            assemble(".else\n")

    def test_else_repetido(self):
        with self.assertRaisesRegex(AsmError, "línea 4: .else repetido"):
            assemble(".ifdef A\n.else\n    NOP\n.else\n.endif\n")

    def test_ifdef_sin_endif_cita_donde_se_abrio(self):
        with self.assertRaisesRegex(AsmError, "línea 2: .ifdef sin .endif"):
            assemble("    NOP\n.ifdef A\n    NOP\n")

    def test_ifdef_sin_endif_dentro_de_un_include(self):
        """Cada .ifdef se cierra en el fichero que lo abre."""
        with tempfile.TemporaryDirectory() as tmp:
            (Path(tmp) / "trozo.inc").write_text(".ifdef A\n    NOP\n", encoding="utf-8")
            with self.assertRaisesRegex(AsmError, r"trozo\.inc:1: .ifdef sin .endif"):
                assemble('.include "trozo.inc"\n.endif\n', Path(tmp), "prog.asm")

    def test_ifdef_sin_nombre_o_con_nombre_invalido(self):
        with self.assertRaisesRegex(AsmError, "línea 1: nombre de simbolo invalido"):
            assemble(".ifdef\n.endif\n")
        with self.assertRaisesRegex(AsmError, "línea 1: nombre de simbolo invalido"):
            assemble(".ifdef 1A\n.endif\n")

    def test_endif_y_else_no_admiten_operandos(self):
        with self.assertRaisesRegex(AsmError, "línea 2: .endif no admite operandos"):
            assemble(".ifdef A\n.endif A\n")

    def test_comentario_tras_la_directiva(self):
        texto = ".ifdef BOARD   ; solo en la placa\n    NOP\n.endif   # fin\n    HALT\n"
        self.assertEqual(self.palabras(texto, "BOARD"), 2)

    def test_directivas_en_minuscula_o_mayuscula(self):
        texto = ".IFDEF BOARD\n    NOP\n.ELSE\n    HALT\n.ENDIF\n"
        self.assertEqual(self.palabras(texto, "BOARD"), 1)

    def test_el_nombre_distingue_mayusculas(self):
        texto = ".ifdef board\n    NOP\n.endif\n    HALT\n"
        self.assertEqual(self.palabras(texto, "BOARD"), 1)

    def test_define_en_el_fuente(self):
        texto = ".define BOARD\n.ifdef BOARD\n    NOP\n.endif\n    HALT\n"
        self.assertEqual(self.palabras(texto), 2)

    def test_define_lo_ve_lo_que_se_incluye_despues(self):
        with tempfile.TemporaryDirectory() as tmp:
            (Path(tmp) / "trozo.inc").write_text(
                ".ifdef BOARD\n    NOP\n.else\n    NOP\n    NOP\n.endif\n", encoding="utf-8")
            con = '.define BOARD\n.include "trozo.inc"\n    HALT\n'
            sin = '.include "trozo.inc"\n    HALT\n'
            self.assertEqual(len(assemble(con, Path(tmp), "prog.asm")), 2)
            self.assertEqual(len(assemble(sin, Path(tmp), "prog.asm")), 3)

    def test_define_no_afecta_a_lo_anterior(self):
        texto = ".ifdef BOARD\n    NOP\n.endif\n.define BOARD\n    HALT\n"
        self.assertEqual(self.palabras(texto), 1)

    def test_define_en_rama_descartada_no_define(self):
        texto = ".ifdef A\n.define BOARD\n.endif\n.ifdef BOARD\n    NOP\n.endif\n    HALT\n"
        self.assertEqual(self.palabras(texto), 1)

    def test_define_repetido_o_ya_dado_por_linea_de_ordenes_es_inocuo(self):
        texto = ".define BOARD\n.define BOARD\n.ifdef BOARD\n    NOP\n.endif\n"
        self.assertEqual(self.palabras(texto, "BOARD"), 1)

    def test_define_sin_nombre_o_con_nombre_invalido(self):
        with self.assertRaisesRegex(AsmError, "línea 1: .define requiere un nombre"):
            assemble(".define\n")
        with self.assertRaisesRegex(AsmError, "línea 1: nombre de simbolo invalido"):
            assemble(".define 1A\n")

    def test_listado_y_assemble_bytes_aceptan_defines(self):
        listado = format_listing(self.PROGRAMA, defines=frozenset({"BOARD"}))
        self.assertEqual(listado.count("NOP"), 2)
        self.assertEqual(len(assemble_bytes(self.PROGRAMA, defines=frozenset({"BOARD"}))), 12)


class EquTest(unittest.TestCase):
    """`.equ` es la pieza sobre la que se apoya el generador de constantes de
    MMIO v2 (`1.isa/mmio.md` §20): sin ella un `.inc` generado no puede dar
    nombre a una direccion, y los programas siguen llevando el numero cableado.

    Lo que se fija aqui es sobre todo lo que NO debe hacer. Una constante que
    se resuelve a un valor equivocado no rompe el ensamblado: rompe el programa
    en la placa, tres capas mas abajo.
    """

    def test_da_nombre_a_un_valor(self):
        palabras = assemble(".equ BASE, 0x80200000\n.word BASE\n")
        self.assertEqual(palabras, [0x80200000])

    def test_sirve_de_inmediato_de_32_bits(self):
        """`LI` es el vehiculo: `MOVHI` no resuelve simbolos, y una base de
        MMIO no cabe en un imm16."""
        palabras = assemble(".equ BASE, 0x80200000\nLI R2, BASE\n")
        self.assertEqual(len(palabras), 2)
        self.assertEqual(palabras[0] & 0xFFFF, 0x8020)
        self.assertEqual(palabras[1] & 0xFFFF, 0x0000)

    def test_aritmetica_de_offsets(self):
        """Es como se expresa un registro: base mas offset, sin repetir la
        base en cada `.equ`."""
        palabras = assemble(
            ".equ BASE, 0x80200000\n"
            ".equ CTRL, BASE+0x00\n"
            ".equ FB_FRONT, BASE+0x04\n"
            ".word CTRL, FB_FRONT\n")
        self.assertEqual(palabras, [0x80200000, 0x80200004])

    def test_set_es_lo_mismo(self):
        self.assertEqual(assemble(".set N, 7\n.word N\n"), [7])

    def test_no_ocupa_espacio(self):
        """Una `.equ` entre dos instrucciones no puede desplazar una etiqueta.
        Si lo hiciera, todo salto posterior iria a parar a otro sitio."""
        palabras = assemble(
            "inicio:\n.equ N, 1\n.equ M, 2\nBRA inicio\n")
        self.assertEqual(len(palabras), 1)

    def test_llega_por_include(self):
        """El caso real: las constantes vienen de un `.inc` generado."""
        with tempfile.TemporaryDirectory() as tmp:
            Path(tmp, "mmio.inc").write_text(
                ".equ VIDEO_BASE, 0x80200000\n", encoding="utf-8")
            palabras = assemble(
                '.include "mmio.inc"\n.word VIDEO_BASE\n',
                Path(tmp), "prog.asm")
        self.assertEqual(palabras, [0x80200000])

    # ---- controles negativos -------------------------------------------
    #
    # Cada uno rompe a proposito una premisa del apartado anterior y exige que
    # falle POR SU MOTIVO, no por un error cualquiera.

    def test_nombre_no_definido_no_se_inventa(self):
        """El fallo que importa: si un nombre mal escrito valiera cero, un
        `LI R2, VIDEO_BSAE` apuntaria a la direccion 0 --que es RAM valida-- y
        el programa escribiria en memoria en vez de en el registro."""
        with self.assertRaises(AsmError) as ctx:
            assemble(".equ BASE, 0x80200000\n.word BSAE\n")
        self.assertIn("BSAE", str(ctx.exception))
        self.assertIn("no definida", str(ctx.exception))

    def test_referencia_hacia_delante_es_error(self):
        """Limitacion deliberada, no un descuido: en la pasada 1 el valor se
        resuelve ya. Que falle a gritos es lo que impide que resuelva a algo
        equivocado en silencio."""
        with self.assertRaises(AsmError) as ctx:
            assemble(".equ A, B+1\n.equ B, 4\n")
        self.assertIn("no resoluble", str(ctx.exception))

    def test_no_puede_referirse_a_una_etiqueta(self):
        with self.assertRaises(AsmError) as ctx:
            assemble("sitio:\nHALT\n.equ A, sitio\n")
        self.assertIn("no resoluble", str(ctx.exception))

    def test_constante_duplicada(self):
        """Dos `.inc` generados incluidos por error dan dos definiciones. Si
        ganara la ultima, el programa usaria un mapa y el RTL otro."""
        with self.assertRaises(AsmError) as ctx:
            assemble(".equ A, 1\n.equ A, 2\n")
        self.assertIn("duplicada", str(ctx.exception))

    def test_choca_con_una_etiqueta(self):
        with self.assertRaises(AsmError) as ctx:
            assemble(".equ sitio, 1\nsitio:\nHALT\n")
        self.assertIn("ya es una constante", str(ctx.exception))

    def test_una_etiqueta_choca_con_la_constante(self):
        with self.assertRaises(AsmError) as ctx:
            assemble("sitio:\nHALT\n.equ sitio, 1\n")
        self.assertIn("ya es una etiqueta", str(ctx.exception))

    def test_exige_dos_operandos(self):
        with self.assertRaises(AsmError) as ctx:
            assemble(".equ A\n")
        self.assertIn("requiere", str(ctx.exception))

    def test_nombre_invalido(self):
        with self.assertRaises(AsmError) as ctx:
            assemble(".equ 3A, 1\n")
        self.assertIn("invalido", str(ctx.exception))


class CommSizeFromEquTest(unittest.TestCase):
    """`.comm` acepta como tamano y alineacion un entero o una `.equ` ya
    definida: asi la pila de crt0.s sale de un solo `CRT_STACK_SIZE`."""

    BODY = "start:\n    HALT\n.bss\n.comm a, {size}\n.comm b, 4, {align}\n"

    def labels(self, source: str) -> dict[str, int]:
        return first_pass(source)[1]

    def test_size_and_alignment_from_equates_match_literals(self):
        literal = self.labels(self.BODY.format(size=12, align=8))
        with_equ = self.labels(".equ STACK, 12\n.equ ALIGN8, 8\n"
                               + self.BODY.format(size="STACK", align="ALIGN8"))
        self.assertEqual((with_equ["a"], with_equ["b"]), (literal["a"], literal["b"]))
        # Con otra alineacion `b` cae en otro sitio: la constante se usa de verdad.
        other = self.labels(".equ STACK, 12\n.equ ALIGN32, 32\n"
                            + self.BODY.format(size="STACK", align="ALIGN32"))
        self.assertNotEqual(other["b"], with_equ["b"])

    def test_size_can_be_an_expression_of_equates(self):
        literal = self.labels(self.BODY.format(size=12, align=4))
        with_equ = self.labels(".equ BASE, 8\n" + self.BODY.format(size="BASE+4", align=4))
        self.assertEqual(with_equ["b"], literal["b"])

    def test_unknown_constant_is_an_error(self):
        with self.assertRaisesRegex(AsmError, "no resoluble"):
            self.labels(".bss\n.comm a, NOPE\n")

    def test_equate_defined_after_the_comm_is_an_error(self):
        with self.assertRaisesRegex(AsmError, "no resoluble"):
            self.labels(".bss\n.comm a, LATER\n.equ LATER, 4\n")


class CallRelaxationTest(unittest.TestCase):
    """`JAL` se alarga a `LI` + `JALR` solo si su destino no cabe en el
    desplazamiento (16 bits con signo, en palabras: +-128 KiB)."""

    FAR = 200000

    def test_una_llamada_cercana_sigue_midiendo_una_palabra(self):
        near = "start:\n    JAL R31, f\n    HALT\n.space 1000\nf:\n    RET\n"
        self.assertEqual(len(assemble_bytes(near)), 4 + 4 + 1000 + 4)

    def test_una_llamada_lejana_es_igual_que_li_mas_jalr_a_mano(self):
        auto = f"start:\n    JAL R31, f\n    HALT\n.space {self.FAR}\nf:\n    RET\n"
        manual = (f"start:\n    LI R15, f\n    JALR R31, R15, 0\n    HALT\n"
                  f".space {self.FAR}\nf:\n    RET\n")
        self.assertEqual(assemble_bytes(auto), assemble_bytes(manual))

    def test_hacia_atras_con_destino_bajo_el_li_cabe_en_una_palabra(self):
        # `start` vale 0: el LI mide una palabra y la llamada, 8 bytes en total.
        auto = (f"start:\n    HALT\n.space {self.FAR}\nf:\n    JAL R31, start\n    RET\n")
        manual = (f"start:\n    HALT\n.space {self.FAR}\nf:\n    LI R15, start\n"
                  f"    JALR R31, R15, 0\n    RET\n")
        self.assertEqual(assemble_bytes(auto), assemble_bytes(manual))

    def test_con_enlace_r15_el_temporal_es_r14(self):
        auto = f"start:\n    JAL R15, f\n    HALT\n.space {self.FAR}\nf:\n    RET\n"
        manual = (f"start:\n    LI R14, f\n    JALR R15, R14, 0\n    HALT\n"
                  f".space {self.FAR}\nf:\n    RET\n")
        self.assertEqual(assemble_bytes(auto), assemble_bytes(manual))

    def test_las_etiquetas_se_desplazan_lo_que_crece_la_llamada(self):
        auto = f"start:\n    JAL R31, f\nafter:\n    HALT\n.space {self.FAR}\nf:\n    RET\n"
        labels = first_pass(auto)[1]
        self.assertEqual(labels["after"] - labels["start"], 12)     # LI de dos palabras + JALR

    def test_alargar_una_llamada_puede_sacar_a_otra_de_alcance(self):
        # `jal2` cabe justo (32767 palabras) mientras `jal1`, que esta dentro de su
        # recorrido, mide 4 bytes. Al alargarse `jal1` a 12 bytes, `jal2` deja de caber.
        gap = 131064
        auto = (f"jal2:\n    JAL R31, f2\njal1:\n    JAL R31, f1\n.space {gap}\nf2:\n"
                f"    RET\n.space {self.FAR}\nf1:\n    RET\n")
        manual = (f"    LI R15, f2\n    JALR R31, R15, 0\n    LI R15, f1\n    JALR R31, R15, 0\n"
                  f".space {gap}\nf2:\n    RET\n.space {self.FAR}\nf1:\n    RET\n")
        self.assertEqual(assemble_bytes(auto), assemble_bytes(manual))

    def test_un_destino_sin_definir_sigue_dando_el_error_de_siempre(self):
        with self.assertRaisesRegex(AsmError, "etiqueta no definida"):
            assemble_bytes("start:\n    JAL R31, nowhere\n")


class ListingTest(unittest.TestCase):
    """El listado existe para contestar «que hay en el PC que reporta la
    placa», asi que lo que se fija es la correspondencia PC -> fuente."""

    def test_cada_pc_lleva_su_palabra_y_su_fuente(self):
        fuente = "\n".join([
            "start:",
            "    NOP",
            "    NOP",
        ])
        listing = format_listing(fuente)
        self.assertIn("00000000            start:", listing)
        self.assertIn("00000000  00000000  NOP", listing)
        self.assertIn("00000004  00000000  NOP", listing)

    def test_el_pc_avanza_con_las_pseudo_de_dos_palabras(self):
        # LI con un valor que no cabe en imm16 ocupa dos palabras: si el
        # listado usara el numero de linea en vez del PC, la etiqueta
        # siguiente saldria en 0x04.
        fuente = "\n".join([
            "    LI R1, 0x12345678",
            "destino:",
            "    NOP",
        ])
        listing = format_listing(fuente)
        self.assertIn("00000008            destino:", listing)
        self.assertIn("  00000008  destino", listing)

    def test_las_constantes_equ_no_salen_como_etiquetas(self):
        # Son nombres sin posicion: anotarlas pondria un `BASE:` en el PC 0 de
        # cualquier programa que incluya un .inc de constantes.
        fuente = "\n".join([
            ".equ BASE, 0",
            "start:",
            "    NOP",
        ])
        listing = format_listing(fuente)
        self.assertIn("start", listing)
        self.assertNotIn("BASE", listing)

    def test_una_constante_en_minusculas_tampoco(self):
        # Control del caso anterior: el filtro mira `equates`, no si el nombre
        # va en mayusculas.
        fuente = "\n".join([
            ".equ base, 0",
            "start:",
            "    NOP",
        ])
        self.assertNotIn("base", format_listing(fuente))

    def test_secciones_y_simbolos_dan_tamano_y_seccion(self):
        # `tabla` es el `.comm`: reserva 8 bytes en .bss, no se confunde con
        # `.space`, que reservaria otros 8 detras. `a` y `b` miden hasta la
        # siguiente etiqueta de su seccion; el ultimo, hasta el final de ella.
        fuente = "\n".join([
            "a:",
            "    NOP",
            "    NOP",
            "b:",
            "    NOP",
            ".data",
            "dato:",
            ".word 1",
            ".bss",
            ".comm tabla,8",
        ])
        listing = format_listing(fuente)
        self.assertIn("Secciones:", listing)
        self.assertIn("  00000000  0000000c  .text", listing)
        self.assertIn("  00000000  00000008  .text    a", listing)
        self.assertIn("  00000008  00000004  .text    b", listing)
        self.assertIn("  0000000c  00000004  .data    dato", listing)
        self.assertIn("  00000010  00000008  .bss     tabla", listing)

    def test_el_listado_antiguo_es_prefijo_del_nuevo(self):
        # Quien consulta un PC lee hasta `Etiquetas:`; los bloques nuevos van
        # detras y no mueven nada de lo anterior.
        listing = format_listing("start:\n    NOP\n")
        self.assertLess(listing.index("Etiquetas:"), listing.index("Secciones:"))
        self.assertLess(listing.index("Secciones:"), listing.index("Simbolos:"))


class GetIdFamilyTest(unittest.TestCase):
    """GETTID, GETLANE, GETWARP, GETLWARP y GETARG: un opcode, un campo `type`."""

    OPCODE = 0x30

    @staticmethod
    def word(rd: int, type_: int) -> int:
        return 0x30 << 26 | rd << 21 | type_ << 16

    def test_cada_mnemonico_lleva_su_type_en_el_campo_y(self):
        for mnemonico, tipo in (("GETTID", 0), ("GETLANE", 1), ("GETWARP", 2),
                                ("GETLWARP", 3), ("GETARG", 4)):
            with self.subTest(mnemonico):
                self.assertEqual(assemble(f"{mnemonico} R7"), [self.word(7, tipo)])

    def test_gettid_conserva_su_encoding_de_siempre(self):
        """`type = 0` es el GETTID de antes: los binarios existentes no cambian.

        0xC0200000 es el `GETTID R1` que escriben a mano los bancos de prueba del
        RTL (`gpu_regions_tb.v`)."""
        self.assertEqual(assemble("GETTID R1"), [0xC0200000])

    def test_mayusculas_y_minusculas(self):
        self.assertEqual(assemble("getlane r2"), assemble("GETLANE R2"))

    def test_destino_r0_se_codifica_igual(self):
        # Escribir R0 se descarta al ejecutar; el ensamblador no lo prohíbe.
        self.assertEqual(assemble("GETARG R0"), [self.word(0, 4)])

    def test_operandos_incorrectos(self):
        for fuente in ("GETLANE", "GETARG R1, R2", "GETLWARP 5"):
            with self.subTest(fuente), self.assertRaises(AsmError):
                assemble(fuente)

    def test_getwid_ya_no_existe(self):
        """Se renombró a GETLWARP: un solo nombre, sin alias."""
        with self.assertRaises(AsmError):
            assemble("GETWID R1")

    def test_ocupan_una_palabra_y_no_mueven_etiquetas(self):
        fuente = "GETTID R1\nGETARG R2\nfin: HALT"
        self.assertEqual(first_pass(fuente)[1]["fin"], 8)


class FamiliaSistemaTest(unittest.TestCase):
    """La familia 0x3E (excepciones-interrupciones.md, Apendice A): BREAK, ERET y
    las instrucciones CSR. Las palabras son las del banco de RTL
    (48.fpga-cpu-exceptions/cpu_exception_tb.v) y las que da asm2."""

    def test_encodings(self):
        self.assertEqual(assemble("""
            TRAP
            BREAK
            ERET
            CSRW TVEC, R1
            CSRR R8, CAUSE
            CSRRW R3, SCRATCH, R4
            CSRR R14, BADADDR
        """), [0xF8000000, 0xF8001000, 0xF8002000, 0xF8014003,
               0xF9003002, 0xF8645006, 0xF9C03004])

    def test_nombre_y_numero_coinciden(self):
        self.assertEqual(assemble("CSRR R5, 1"), assemble("CSRR R5, EPC"))
        self.assertEqual(assemble("CSRR R5, epc"), assemble("CSRR R5, EPC"))
        self.assertEqual(assemble("CSRW 0x123, R1"), [0xF8014123])

    def test_errores(self):
        for linea in ("CSRR R1", "CSRR R1, EPC, R2", "CSRW R1, EPC", "CSRRW R1, EPC",
                      "CSRR R1, 0x1000", "ERET R1", "BREAK 1"):
            with self.assertRaises(AsmError, msg=linea):
                assemble(linea)

if __name__ == "__main__":
    unittest.main()
