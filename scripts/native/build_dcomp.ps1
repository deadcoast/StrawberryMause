param([string]$OutputDirectory = '.artifacts/native/dcomp')
$ErrorActionPreference = 'Stop'
$root = (Resolve-Path (Join-Path $PSScriptRoot '../..')).Path
$vswhere = 'C:\Program Files (x86)\Microsoft Visual Studio\Installer\vswhere.exe'
$installation = & $vswhere -latest -products '*' -requires Microsoft.VisualStudio.Component.VC.Tools.x86.x64 -property installationPath
if (-not $installation) { throw 'Installed MSVC x64 toolchain required; no installation attempted.' }
$compilerVersion = (Get-Content (Join-Path $installation 'VC/Auxiliary/Build/Microsoft.VCToolsVersion.default.txt')).Trim()
$sdkRoot = 'C:\Program Files (x86)\Windows Kits\10'
$sdkVersion = '10.0.26100.0'
$compilerRoot = Join-Path $installation "VC/Tools/MSVC/$compilerVersion"
$compiler = Join-Path $compilerRoot 'bin/Hostx64/x64/cl.exe'
$output = [IO.Path]::GetFullPath((Join-Path $root $OutputDirectory))
if (-not $output.StartsWith(($root + [IO.Path]::DirectorySeparatorChar), [StringComparison]::OrdinalIgnoreCase)) { throw 'Output must remain inside repository.' }
New-Item -ItemType Directory -Path $output -Force | Out-Null
$source = Join-Path $PSScriptRoot 'dcomp_overlay.cpp'
$arguments = @('/nologo', '/std:c++17', '/EHsc', '/O2', '/W4', '/LD', '/MT', '/DUNICODE', '/D_UNICODE',
    "/I$compilerRoot/include", "/I$sdkRoot/Include/$sdkVersion/ucrt", "/I$sdkRoot/Include/$sdkVersion/shared", "/I$sdkRoot/Include/$sdkVersion/um", "/I$sdkRoot/Include/$sdkVersion/winrt",
    $source, "/Fo$output/dcomp_overlay.obj", "/Fe$output/dcomp_overlay.dll", '/link',
    "/LIBPATH:$compilerRoot/lib/x64", "/LIBPATH:$sdkRoot/Lib/$sdkVersion/ucrt/x64", "/LIBPATH:$sdkRoot/Lib/$sdkVersion/um/x64",
    'd3d11.lib', 'dxgi.lib', 'd2d1.lib', 'dcomp.lib', 'user32.lib', 'ole32.lib')
$log = & $compiler @arguments 2>&1
$status = $LASTEXITCODE
$log | Set-Content -LiteralPath (Join-Path $output 'build.log') -Encoding utf8
$report = [ordered]@{ compiler = $compiler; compiler_version = $compilerVersion; sdk = $sdkVersion; arguments = $arguments; exit_code = $status; source_sha256 = (Get-FileHash -LiteralPath $source -Algorithm SHA256).Hash.ToLower(); runtime = 'Static MSVC CRT /MT; Windows system graphics DLLs; architecture x64' }
if ($status -eq 0) { $report.dll_sha256 = (Get-FileHash -LiteralPath (Join-Path $output 'dcomp_overlay.dll') -Algorithm SHA256).Hash.ToLower() }
$report | ConvertTo-Json -Depth 5 | Set-Content -LiteralPath (Join-Path $output 'build.json') -Encoding utf8
$log
if ($status -ne 0) { throw "Compiler failed with code $status; evidence retained." }
