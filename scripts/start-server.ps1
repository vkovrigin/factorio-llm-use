param(
    [Parameter(Mandatory = $true)][string]$FactorioExe,
    [string]$Save = '',
    [string]$SourceMods = (Join-Path $env:APPDATA 'Factorio\mods'),
    [int]$GamePort = 34199,
    [int]$RconPort = 27075,
    [switch]$Resume
)
$ErrorActionPreference = 'Stop'
$projectRoot = Split-Path -Parent $PSScriptRoot
$runtimeRoot = Join-Path $projectRoot '.runtime'
$dataRoot = Join-Path $runtimeRoot 'data'
$modRoot = Join-Path $runtimeRoot 'mods'
$pidFile = Join-Path $runtimeRoot 'server.pid'
if (Test-Path -LiteralPath $pidFile) {
    $previousServerId = [int](Get-Content -LiteralPath $pidFile)
    if (Get-Process -Id $previousServerId -ErrorAction SilentlyContinue) {
        throw 'The previous server process still exists. Stop it explicitly before starting another.'
    }
}
$exePath = (Resolve-Path -LiteralPath $FactorioExe).Path
if (-not $Resume -and -not $Save) { throw 'Provide -Save for a new session or -Resume for an existing one.' }
$gameData = Join-Path (Split-Path -Parent (Split-Path -Parent (Split-Path -Parent $exePath))) 'data'
$savesRoot = Join-Path $dataRoot 'saves'
$modListPath = Join-Path $modRoot 'mod-list.json'
$sessionSave = Join-Path $runtimeRoot 'session.zip'
$lastSessionSave = if (Test-Path -LiteralPath $savesRoot) {
    Get-ChildItem -LiteralPath $savesRoot -Filter '*.zip' -File | Sort-Object LastWriteTime -Descending | Select-Object -First 1
}
if ($Resume) {
    if ($lastSessionSave) { $sessionSave = $lastSessionSave.FullName }
    if (-not (Test-Path -LiteralPath $sessionSave -PathType Leaf) -or -not (Test-Path -LiteralPath $modListPath -PathType Leaf)) {
        throw 'No complete session exists to resume.'
    }
} else {
    if ($lastSessionSave -or (Test-Path -LiteralPath $sessionSave)) {
        throw 'A session save already exists. Use -Resume; the session will not be overwritten.'
    }
    $savePath = (Resolve-Path -LiteralPath $Save).Path
    $sourceModPath = (Resolve-Path -LiteralPath $SourceMods).Path
    $sourceModPrefix = $sourceModPath.TrimEnd('\', '/') + '\'
    $runtimePrefix = $runtimeRoot.TrimEnd('\', '/') + '\'
    if ($runtimePrefix.StartsWith($sourceModPrefix, [StringComparison]::OrdinalIgnoreCase) -or
        $sourceModPrefix.StartsWith($runtimePrefix, [StringComparison]::OrdinalIgnoreCase)) {
        throw 'The source mods and runtime directories must not overlap.'
    }
    if (Test-Path -LiteralPath $modRoot) {
        throw 'A mod snapshot already exists. Preserve it before starting a new session.'
    }
    $python = Join-Path $projectRoot '.venv\Scripts\python.exe'
    if (-not (Test-Path -LiteralPath $python)) { throw 'Run uv sync first.' }
    & $python (Join-Path $PSScriptRoot 'package_mod.py') | Out-Null
    if ($LASTEXITCODE -ne 0) { throw 'Packaging the Factorio mod failed.' }
    New-Item -ItemType Directory -Path $runtimeRoot, $dataRoot, $modRoot, $savesRoot -Force | Out-Null
    Get-ChildItem -LiteralPath $sourceModPath -Force | ForEach-Object {
        Copy-Item -LiteralPath $_.FullName -Destination $modRoot -Recurse
    }
    Copy-Item -LiteralPath (Join-Path $projectRoot 'dist\factorio_llm_use_0.1.3.zip') -Destination $modRoot
    $modList = if (Test-Path -LiteralPath $modListPath -PathType Leaf) {
        Get-Content -LiteralPath $modListPath -Raw | ConvertFrom-Json
    } else { @{mods = @(@{name='base';enabled=$true})} }
    $modList.mods = @($modList.mods | Where-Object { $_.name -ne 'factorio_llm_use' }) + @(@{name='factorio_llm_use';enabled=$true})
    $modList | ConvertTo-Json -Depth 10 | Set-Content -LiteralPath $modListPath -Encoding utf8
    Copy-Item -LiteralPath $savePath -Destination $sessionSave
}
$passwordFile = Join-Path $runtimeRoot 'rcon-password.txt'
if (-not (Test-Path -LiteralPath $passwordFile)) {
    [Guid]::NewGuid().ToString('N') | Set-Content -LiteralPath $passwordFile -NoNewline
}
$rconPassword = (Get-Content -LiteralPath $passwordFile -Raw).Trim()
$configFile = Join-Path $runtimeRoot 'config.ini'
"[path]`nread-data=$($gameData.Replace('\','/'))`nwrite-data=$($dataRoot.Replace('\','/'))`n" | Set-Content -LiteralPath $configFile -Encoding utf8
$settingsFile = Join-Path $runtimeRoot 'server-settings.json'
@{name='Factorio LLM Use';description='Local AI engineer session';visibility=@{public=$false;lan=$false};require_user_verification=$false;auto_pause=$false;autosave_interval=5} | ConvertTo-Json | Set-Content -LiteralPath $settingsFile -Encoding utf8
$serverArgs = @('--config',('"{0}"' -f $configFile),'--mod-directory',('"{0}"' -f $modRoot),'--start-server',('"{0}"' -f $sessionSave),'--server-settings',('"{0}"' -f $settingsFile),'--bind','127.0.0.1','--port',[string]$GamePort,'--rcon-bind',"127.0.0.1:$RconPort",'--rcon-password',$rconPassword)
$server = Start-Process -FilePath $exePath -ArgumentList $serverArgs -WorkingDirectory $runtimeRoot -WindowStyle Hidden -RedirectStandardOutput (Join-Path $runtimeRoot 'server.log') -RedirectStandardError (Join-Path $runtimeRoot 'server.stderr.log') -PassThru
$server.Id | Set-Content -LiteralPath $pidFile
Write-Output "Server started as PID $($server.Id), game 127.0.0.1:$GamePort, RCON 127.0.0.1:$RconPort."
Write-Output "Session data and autosaves: $dataRoot"
