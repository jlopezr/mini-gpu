# Pone el mini-shell en el ultimo MB de la RAM (0x01F00000) y lo arranca, en el prototipo 45:
#   1. escribe en 0 el trampolin (top_trampoline.asm), sin arrancar,
#   2. escribe el shell (_build\ms_mini.bin, ensamblado con --base 0x01F00000) en esa direccion,
#   3. arranca la CPU, que entra por el trampolin.
# Uso: .\run_top.ps1 [-Port COM3] [-Program _build\ms_mini.bin]
param([string]$Port = 'COM3', [string]$Program = (Join-Path $PSScriptRoot '_build\ms_mini.bin'))
$ErrorActionPreference = 'Stop'
$root = Split-Path $PSScriptRoot -Parent
$python = Join-Path $root '.venv\Scripts\python.exe'
$tramp = Join-Path $PSScriptRoot '_build\top_trampoline.bin'
New-Item -ItemType Directory -Force (Split-Path $tramp) | Out-Null
& $python (Join-Path $root '1.isa\asm2\mini-asm.py') (Join-Path $PSScriptRoot 'top_trampoline.asm') -o $tramp
if ($LASTEXITCODE) { exit $LASTEXITCODE }
& (Join-Path $root 'tools\board-load.ps1') -p 45 --port $Port --program $tramp --no-run
if ($LASTEXITCODE) { exit $LASTEXITCODE }
& $python (Join-Path $root '45.fpga-cpu-sd\monitor.py') --port $Port write-block 0x01F00000 $Program
if ($LASTEXITCODE) { exit $LASTEXITCODE }
& $python (Join-Path $root '45.fpga-cpu-sd\monitor.py') --port $Port run
exit $LASTEXITCODE
