# Fills this folder (the one you serve as /pc) with the programs that can run on the 45.
# Needs the MSVC environment of 32 bits (see 46.mini-shell\Makefile.msvc), like mini-cc.
#   .\pc\sync.ps1
$ErrorActionPreference = 'Stop'
$root = Split-Path $PSScriptRoot -Parent
$cc = Join-Path $root 'tools\mini-cc.ps1'
$out = Join-Path $PSScriptRoot 'demos'
New-Item -ItemType Directory -Force $out | Out-Null
foreach ($src in Get-ChildItem (Join-Path $root '46.mini-shell\apps') -Filter *.c) {
    $name = $src.BaseName.ToUpper() + '.APP'
    & $cc $src.FullName -o (Join-Path $out $name)
    if ($LASTEXITCODE) { exit $LASTEXITCODE }
}

# mini-basic is a project of its own (31.mini-basic), not a single file of apps\: a unity build.
$basic = Join-Path $root '31.mini-basic\mb_unity_mini.c'
$apps = Join-Path $PSScriptRoot 'apps'
New-Item -ItemType Directory -Force $apps | Out-Null
& $cc $basic -o (Join-Path $apps 'BASIC.APP')
if ($LASTEXITCODE) { exit $LASTEXITCODE }

# Axel F: the MOD player of 41.MODPlay, with the song inside. Any key stops it and goes back to the shell.
$mod = Join-Path $root '41.MODPlay'
$tmp = Join-Path ([IO.Path]::GetTempPath()) 'axelf-build'
New-Item -ItemType Directory -Force $tmp | Out-Null
Copy-Item (Join-Path $mod 'axel.mod') (Join-Path $tmp 'axel.bin') -Force
& $cc (Join-Path $mod 'miniplayer.c') (Join-Path $mod 'modplay.c') (Join-Path $root 'runtime\src\string.c') `
    -I $mod -D MOD_SAMPLE_RATE=48000 --data "mod=$(Join-Path $tmp 'axel.bin')" --output-dir $tmp
if ($LASTEXITCODE) { exit $LASTEXITCODE }
Copy-Item (Join-Path $tmp 'miniplayer.bin') (Join-Path $out 'AXELF.APP') -Force
