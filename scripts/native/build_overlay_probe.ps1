param([switch]$HiddenWindows)
$ErrorActionPreference = 'Stop'
$root = (Resolve-Path (Join-Path $PSScriptRoot '../..')).Path
$vswhere = 'C:\Program Files (x86)\Microsoft Visual Studio\Installer\vswhere.exe'
$installation = & $vswhere -latest -products '*' -requires Microsoft.VisualStudio.Component.VC.Tools.x86.x64 -property installationPath
$version = (Get-Content (Join-Path $installation 'VC/Auxiliary/Build/Microsoft.VCToolsVersion.default.txt')).Trim()
$toolchain = Join-Path $installation "VC/Tools/MSVC/$version"
$compiler = Join-Path $toolchain 'bin/Hostx64/x64/cl.exe'
$sdk = 'C:\Program Files (x86)\Windows Kits\10'
$sdkVersion = '10.0.26100.0'
$output = Join-Path $root '.artifacts/native/overlay'
New-Item -ItemType Directory -Path $output -Force | Out-Null
$source = Join-Path $root 'src/maus/native/windows/overlay.cpp'
$accessibility = Join-Path $root 'src/maus/native/windows/accessibility.cpp'
$probe = Join-Path $root 'tests/native/overlay_probe.cpp'
$arguments = @('/nologo', '/std:c++17', '/EHsc', '/W4', '/WX', '/MD', '/utf-8', '/DUNICODE', '/D_UNICODE',
    "/I$toolchain/include", "/I$sdk/Include/$sdkVersion/ucrt", "/I$sdk/Include/$sdkVersion/um", "/I$sdk/Include/$sdkVersion/shared",
    $source, $accessibility, $probe, "/Fo$output/", "/Fe$output/overlay_probe.exe", '/link',
    "/LIBPATH:$toolchain/lib/x64", "/LIBPATH:$sdk/Lib/$sdkVersion/ucrt/x64", "/LIBPATH:$sdk/Lib/$sdkVersion/um/x64",
    'user32.lib', 'gdi32.lib', 'gdiplus.lib', 'ole32.lib', 'oleaut32.lib', 'oleacc.lib', 'uiautomationcore.lib', 'uuid.lib')
$log = & $compiler @arguments 2>&1
$compiled = $LASTEXITCODE
$log | Set-Content -LiteralPath (Join-Path $output 'compile.log') -Encoding utf8
$log
if ($compiled -ne 0) { throw 'Overlay probe compilation failed.' }
$probeArgs = @()
if ($HiddenWindows) { $probeArgs += '--hidden-windows' }
$result = & (Join-Path $output 'overlay_probe.exe') @probeArgs 2>&1
$status = $LASTEXITCODE
$result
$hashes = [ordered]@{}
foreach ($path in @($source, $accessibility, $probe, $PSCommandPath, (Join-Path $root 'src/maus/native/windows/accessibility.h'), (Join-Path $root 'src/maus/native/windows/overlay.h'), (Join-Path $root 'src/maus/native/windows/host_api.h'), (Join-Path $root 'src/maus/native/windows/abi.h'))) {
    $hashes[[IO.Path]::GetRelativePath($root, $path).Replace('\', '/')] = (Get-FileHash -LiteralPath $path -Algorithm SHA256).Hash.ToLower()
}
$proofName = if ($HiddenWindows) { 'proof-hidden.json' } else { 'proof.json' }
[ordered]@{ compiler = $compiler; exit_code = $status; compile_exit_code = $compiled; no_hwnd = !$HiddenWindows; visible_windows = $false; input_injected = $false; output = "$result"; source_sha256 = $hashes } | ConvertTo-Json -Depth 5 | Set-Content -LiteralPath (Join-Path $output $proofName) -Encoding utf8
if ($status -ne 0) { throw 'Overlay mechanical/pixel probe failed; evidence preserved.' }
