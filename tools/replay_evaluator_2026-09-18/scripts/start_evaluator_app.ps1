param([switch]$NoBrowser, [int]$Port = 18765)
$ErrorActionPreference = 'Stop'
$projectDirectory = Split-Path -Parent $PSScriptRoot
$address = "http://127.0.0.1:$Port"
function Get-EvaluatorHealth {
    try {
        $request = [System.Net.HttpWebRequest]::Create("$address/api/health")
        $request.Proxy = $null
        $request.Timeout = 1000
        $response = $request.GetResponse()
        $reader = New-Object System.IO.StreamReader($response.GetResponseStream())
        try { return ($reader.ReadToEnd() | ConvertFrom-Json) }
        finally { $reader.Dispose(); $response.Dispose() }
    } catch { return $null }
}
$health = Get-EvaluatorHealth
if ($health.app -ne 'regional-backup-evaluator') {
    $pythonRuntime = Join-Path $projectDirectory '.venv\Scripts\python.exe'
    if (-not (Test-Path -LiteralPath $pythonRuntime)) { $pythonRuntime = Join-Path $env:USERPROFILE '.cache\codex-runtimes\codex-primary-runtime\dependencies\python\python.exe' }
    if (-not (Test-Path -LiteralPath $pythonRuntime)) { $pythonRuntime = (Get-Command python -ErrorAction Stop).Source }
    $logDirectory = Join-Path $projectDirectory 'reports\evaluator_app\tmp'
    New-Item -ItemType Directory -Force -Path $logDirectory | Out-Null
    $scriptPath = Join-Path $PSScriptRoot 'evaluator_app.py'
    $stamp = Get-Date -Format 'yyyyMMdd_HHmmss'
    Start-Process -FilePath $pythonRuntime -ArgumentList @(('"' + $scriptPath + '"'), '--port', "$Port") -WorkingDirectory $projectDirectory -WindowStyle Hidden -RedirectStandardOutput (Join-Path $logDirectory "$stamp.stdout.log") -RedirectStandardError (Join-Path $logDirectory "$stamp.stderr.log") | Out-Null
    for ($attempt = 0; $attempt -lt 40; $attempt++) {
        Start-Sleep -Milliseconds 250
        $health = Get-EvaluatorHealth
        if ($health.app -eq 'regional-backup-evaluator') { break }
    }
    if ($health.app -ne 'regional-backup-evaluator') { throw "Unable to start evaluator. Check logs: $logDirectory" }
}
if ($health.version -ne '2026-09-18-prb-meeting-v1') { throw 'An older evaluator is running on this port. Close it first or select another port with -Port.' }
if (-not $NoBrowser) { Start-Process -FilePath $address }
