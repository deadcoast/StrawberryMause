param(
    [Parameter(Mandatory = $true)][long]$TargetHandle,
    [Parameter(Mandatory = $true)][int]$TargetProcess,
    [Parameter(Mandatory = $true)][string]$WindowNonce
)

$ErrorActionPreference = 'Stop'
[Console]::OutputEncoding = [System.Text.UTF8Encoding]::new($false)
Add-Type -AssemblyName UIAutomationClient
Add-Type -AssemblyName UIAutomationTypes
# Inspect only the explicitly supplied parent window. Never enumerate the desktop.
$probeProcess = Get-CimInstance Win32_Process -Filter "ProcessId = $PID"
if ($probeProcess.ParentProcessId -ne $TargetProcess) {
    throw 'Accessibility probe must be a child of its target process.'
}
$target = [System.Windows.Automation.AutomationElement]::FromHandle([IntPtr]$TargetHandle)
if ($null -eq $target -or $target.Current.ProcessId -ne $TargetProcess -or
    -not $target.Current.Name.Contains($WindowNonce)) {
    throw 'Explicit parent window identity did not match.'
}
$elements = $target.FindAll(
    [System.Windows.Automation.TreeScope]::Descendants,
    [System.Windows.Automation.Condition]::TrueCondition
)
$records = @(
    foreach ($element in $elements) {
        $state = $element.Current
        if ($state.ProcessId -ne $TargetProcess) {
            throw 'Unexpected process in the owned window accessibility tree.'
        }
        $valuePattern = $null
        $rangePattern = $null
        $hasValue = $element.TryGetCurrentPattern(
            [System.Windows.Automation.ValuePattern]::Pattern, [ref]$valuePattern)
        $hasRange = $element.TryGetCurrentPattern(
            [System.Windows.Automation.RangeValuePattern]::Pattern, [ref]$rangePattern)
        [ordered]@{
            name = $state.Name
            control_type = $state.ControlType.ProgrammaticName
            enabled = $state.IsEnabled
            keyboard_focusable = $state.IsKeyboardFocusable
            focused = $state.HasKeyboardFocus
            offscreen = $state.IsOffscreen
            help = $state.HelpText
            patterns = @($element.GetSupportedPatterns() | ForEach-Object { $_.ProgrammaticName })
            value_readonly = $(if ($hasValue) { $valuePattern.Current.IsReadOnly } else { $null })
            range_readonly = $(if ($hasRange) { $rangePattern.Current.IsReadOnly } else { $null })
        }
    }
)
[ordered]@{
    target_pid = $TargetProcess
    target_hwnd = $TargetHandle
    target_name = $target.Current.Name
    nodes = $records
    scope = 'Read-only descendants of exact parent PID/HWND/nonce window'
} | ConvertTo-Json -Depth 6 -Compress
