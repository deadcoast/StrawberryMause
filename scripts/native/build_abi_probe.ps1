# Compile-only checks. No executable/DLL is linked or loaded.
$ErrorActionPreference = 'Stop'
$root = (Resolve-Path (Join-Path $PSScriptRoot '../..')).Path
$vswhere = 'C:\Program Files (x86)\Microsoft Visual Studio\Installer\vswhere.exe'
$installation = & $vswhere -latest -products '*' -requires Microsoft.VisualStudio.Component.VC.Tools.x86.x64 -property installationPath
if (-not $installation) { throw 'Existing MSVC x64 toolchain required.' }
$version = (Get-Content (Join-Path $installation 'VC/Auxiliary/Build/Microsoft.VCToolsVersion.default.txt')).Trim()
$compilerRoot = Join-Path $installation "VC/Tools/MSVC/$version"
$compiler = Join-Path $compilerRoot 'bin/Hostx64/x64/cl.exe'
$sdk = 'C:\Program Files (x86)\Windows Kits\10'
$sdkVersion = '10.0.26100.0'
$output = Join-Path $root '.artifacts/native/abi'
New-Item -ItemType Directory -Path $output -Force | Out-Null
$source = Join-Path $PSScriptRoot 'abi_layout_probe.cpp'
$expectations = Join-Path $output 'ctypes-layout.inc'
& python (Join-Path $PSScriptRoot 'abi_layout_probe.py') --assertions $expectations --output (Join-Path $root '.PACER/evidence/windows-abi-layout.json')
if ($LASTEXITCODE -ne 0) { throw 'ctypes layout generation failed.' }
$results = @()
foreach ($language in @('cpp', 'c')) {
    $mode = if ($language -eq 'cpp') { @('/TP', '/std:c++17') } else { @('/TC', '/std:c11') }
    $arguments = @('/nologo', '/c', '/W4', '/WX', "/I$compilerRoot/include", "/I$sdk/Include/$sdkVersion/ucrt", $source, "/Fo$output/abi-$language.obj") + $mode
    $log = & $compiler @arguments 2>&1
    $status = $LASTEXITCODE
    $log | Set-Content -LiteralPath (Join-Path $output "compile-$language.log") -Encoding utf8
    $results += [ordered]@{ language = $language; arguments = $arguments; exit_code = $status }
    $log
}
$hashes = [ordered]@{}
foreach ($path in @($source, (Join-Path $root 'src/maus/native/windows/abi.h'), $PSCommandPath, $expectations, (Join-Path $PSScriptRoot 'abi_layout_probe.py'))) {
    $hashes[[IO.Path]::GetRelativePath($root, $path).Replace('\', '/')] = (Get-FileHash -LiteralPath $path -Algorithm SHA256).Hash.ToLower()
}
[ordered]@{ compiler = $compiler; compiler_version = $version; sdk = $sdkVersion; compile_only = $true; results = $results; source_sha256 = $hashes } | ConvertTo-Json -Depth 8 | Set-Content -LiteralPath (Join-Path $output 'build.json') -Encoding utf8
if ($results | Where-Object { $_.exit_code -ne 0 }) { throw 'ABI compile check failed; logs preserved.' }
