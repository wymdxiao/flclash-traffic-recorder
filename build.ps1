[CmdletBinding()]
param()

$ErrorActionPreference = 'Stop'
$name = 'FlClashTrafficRecorder'
$exe = "$name.exe"
$payload = @('recorder.py', 'collector.py', 'flclash_config.py', 'storage.py',
             'web_server.py', 'dashboard.html', 'report.py', 'README.md')
$launcher = Join-Path $PSScriptRoot 'launcher'
$dist = Join-Path $PSScriptRoot 'dist'
$portable = Join-Path $dist $name
$zip = Join-Path $dist "$name-win64.zip"
$token = [Guid]::NewGuid().ToString('N')
$stage = Join-Path $dist ".build-$token"
$package = Join-Path $stage $name
$previous = Join-Path $dist "$name-backup-$token"
$csc = 'C:\Windows\Microsoft.NET\Framework64\v4.0.30319\csc.exe'
$python = 'C:\Program Files\Python313\python.exe'
if (-not (Test-Path -LiteralPath $python -PathType Leaf)) {
    $python = (Get-Command python.exe -CommandType Application | Select-Object -First 1).Source
}

function Assert-ChildPath([string]$Path, [string]$Parent) {
    $base = (Resolve-Path -LiteralPath $Parent).ProviderPath.TrimEnd('\') + '\'
    $resolved = [IO.Path]::GetFullPath($Path)
    if (-not $resolved.StartsWith($base, [StringComparison]::OrdinalIgnoreCase)) {
        throw "Unexpected output path: $resolved"
    }
    if ((Test-Path -LiteralPath $Path) -and
        ((Get-Item -LiteralPath $Path -Force).Attributes -band [IO.FileAttributes]::ReparsePoint)) {
        throw "Build output cannot be a reparse point: $resolved"
    }
}

Assert-ChildPath $dist $PSScriptRoot
[void][IO.Directory]::CreateDirectory($dist)
Assert-ChildPath $stage $dist
Assert-ChildPath $portable $dist
Assert-ChildPath $previous $dist
Assert-ChildPath $zip $dist
Assert-ChildPath (Join-Path $PSScriptRoot $exe) $PSScriptRoot
[void][IO.Directory]::CreateDirectory($package)
try {
    & $python -B (Join-Path $launcher 'make_icon.py')
    if ($LASTEXITCODE -ne 0) { throw 'Icon generation failed.' }
    $binary = Join-Path $package $exe
    $icon = Join-Path $launcher 'app.ico'
    $sources = @('TrayLauncher.cs', 'RecorderProcess.cs', 'LauncherFiles.cs') |
        ForEach-Object { Join-Path $launcher $_ }
    & $csc /nologo /target:winexe /platform:x64 /optimize+ /debug- /codepage:65001 "/win32icon:$icon" "/out:$binary" /r:System.Windows.Forms.dll /r:System.Drawing.dll /r:System.Net.Http.dll /r:System.Runtime.Serialization.dll /r:Microsoft.CSharp.dll @sources
    if ($LASTEXITCODE -ne 0) { throw 'Launcher compilation failed.' }
    foreach ($file in $payload) {
        Copy-Item -LiteralPath (Join-Path $PSScriptRoot $file) -Destination $package
    }
    Add-Type -AssemblyName System.IO.Compression.FileSystem
    $stagedZip = Join-Path $stage "$name-win64.zip"
    [IO.Compression.ZipFile]::CreateFromDirectory($package, $stagedZip,
        [IO.Compression.CompressionLevel]::Optimal, $true)

    Copy-Item -LiteralPath $binary -Destination (Join-Path $PSScriptRoot $exe) -Force
    if (Test-Path -LiteralPath $portable) {
        # Preserve user data and settings when rebuilding a used portable copy.
        Move-Item -LiteralPath $portable -Destination $previous
    }
    try {
        Assert-ChildPath $package $stage
        Move-Item -LiteralPath $package -Destination $portable
    } catch {
        if (Test-Path -LiteralPath $previous) {
            Move-Item -LiteralPath $previous -Destination $portable
        }
        throw
    }
    Copy-Item -LiteralPath $stagedZip -Destination $zip -Force
    if (Test-Path -LiteralPath $previous) {
        $allowed = @($exe) + $payload
        $old = @(Get-ChildItem -LiteralPath $previous -Force)
        $extras = @($old | Where-Object {
            $_.PSIsContainer -or ($_.Attributes -band [IO.FileAttributes]::ReparsePoint) -or $_.Name -notin $allowed
        })
        if ($extras.Count) {
            Write-Host "Previous portable copy (including user data): $previous"
        } else {
            foreach ($file in $old) { Remove-Item -LiteralPath $file.FullName -Force }
            [IO.Directory]::Delete($previous)
        }
    }
    Write-Host "Launcher: $(Join-Path $PSScriptRoot $exe)"
    Write-Host "Portable: $portable"
    Write-Host "Archive:  $zip"
} finally {
    Assert-ChildPath $stage $dist
    Remove-Item -LiteralPath $stage -Recurse -Force
}
