[CmdletBinding()]
param(
    [switch]$OpenBrowser,
    [switch]$NoWeb,
    [ValidateRange(1, 65535)][int]$Port = 19090,
    [double]$Interval = 2,
    [string]$Database,
    [string]$Config
)

$ErrorActionPreference = 'Stop'
$python = Get-Command python.exe -CommandType Application -ErrorAction Stop | Select-Object -First 1
$arguments = @(
    (Join-Path $PSScriptRoot 'recorder.py'),
    '--port', [string]$Port,
    '--interval', $Interval.ToString([Globalization.CultureInfo]::InvariantCulture)
)
if ($Database) { $arguments += @('--db', $Database) }
if ($Config) { $arguments += @('--config', $Config) }
if ($NoWeb) { $arguments += '--no-web' }
if ($OpenBrowser -and -not $NoWeb) { $arguments += '--open-browser' }
& $python.Source @arguments
exit $LASTEXITCODE
