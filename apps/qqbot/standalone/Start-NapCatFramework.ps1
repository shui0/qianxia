$ErrorActionPreference = 'Stop'
$root = $PSScriptRoot
$framework = Join-Path $root 'napcat\framework-v4.18.42'
$qq = Join-Path $root 'napcat\headful-qq-official-49738\QQ.exe'
$launcher = Join-Path $framework 'napimain.exe'
$inject = Join-Path $framework 'napiloader.dll'
$main = Join-Path $framework 'nativeLoader.cjs'
foreach ($file in @($qq, $launcher, $inject, $main)) {
    if (-not (Test-Path -LiteralPath $file -PathType Leaf)) { throw "Framework file missing: $file" }
}
$running = Get-CimInstance Win32_Process -Filter "Name='QQ.exe'" |
    Where-Object ExecutablePath -eq $qq
if ($running) {
    $listeners = @(Get-NetTCPConnection -State Listen -LocalPort 6099 -ErrorAction SilentlyContinue)
    if ($listeners | Where-Object OwningProcess -in @($running.ProcessId)) { return }
    $oldest = ($running | Sort-Object CreationDate | Select-Object -First 1).CreationDate
    if (((Get-Date) - $oldest).TotalSeconds -lt 60) { return }
    # QQ's self-relaunch can leave a working QQ window without the injected bridge.
    # Only restart the dedicated copy; never touch the user's normal QQ installation.
    $running | ForEach-Object { Stop-Process -Id $_.ProcessId -Force -ErrorAction SilentlyContinue }
}
New-Item -ItemType Directory -Path (Join-Path $root 'logs') -Force | Out-Null
$previousMain = $env:NAPCAT_MAIN_PATH
try {
    $env:NAPCAT_MAIN_PATH = $main.Replace('\', '/')
    Start-Process -FilePath $launcher -ArgumentList @("`"$qq`"", "`"$inject`"", "`"$($env:NAPCAT_MAIN_PATH)`"") `
        -WorkingDirectory $framework -WindowStyle Hidden `
        -RedirectStandardOutput (Join-Path $root 'logs\framework-launch.stdout.log') `
        -RedirectStandardError (Join-Path $root 'logs\framework-launch.stderr.log') | Out-Null
} finally {
    $env:NAPCAT_MAIN_PATH = $previousMain
}
