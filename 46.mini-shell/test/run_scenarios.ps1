# Corre los guiones de test\console_script.c sobre test\sd y compara la pantalla con
# test\expected_N.txt. Con -Update escribe esos ficheros en vez de comparar.
#
#   run_scenarios.ps1 _build\ms_script.exe [-Update]
param(
    [Parameter(Mandatory = $true)][string] $Exe,
    [switch] $Update
)

$ErrorActionPreference = 'Stop'
$here = Split-Path -Parent $MyInvocation.MyCommand.Path
$env:MS_SD_ROOT = Join-Path $here 'sd'
$failed = 0

foreach ($n in 1..6) {
    $env:MS_SCENARIO = "$n"
    $screen = (& $Exe) -join "`n"
    $file = Join-Path $here "expected_$n.txt"
    if ($Update) {
        [System.IO.File]::WriteAllText($file, $screen + "`n")
        Write-Host "escrito $file"
        continue
    }
    $expected = [System.IO.File]::ReadAllText($file).TrimEnd("`n")
    if ($screen -ceq $expected) {
        Write-Host "scenario $n ok"
    } else {
        Write-Host "scenario $n DIFIERE de $file"
        $failed++
    }
}
exit $failed
