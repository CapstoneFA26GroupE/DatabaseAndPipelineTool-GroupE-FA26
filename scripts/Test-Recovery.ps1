<#
.SYNOPSIS
  Break MiLa services on purpose and check that the pipeline recovers (CS4273_S4_Ticket 6).

.DESCRIPTION
  Run from the project folder while MiLa is running and NO jobs or downloads are active:
      powershell -NoProfile -ExecutionPolicy Bypass -File .\scripts\Test-Recovery.ps1

  Each scenario stops or breaks one service, checks how MiLa reacts, restores it,
  and checks that MiLa recovers WITHOUT a manual restart of anything else.
  Results are printed and saved to recovery-results.csv.

  Scenarios: backend down, database down, CVAT down, MinIO (storage) down,
  invalid route ID. Takes about 5-10 minutes (CVAT is slow to restart).

  Add -DownloadTest for a 6th scenario: a download interrupted by the download worker
  restarting. It presses Retry on a failed route (needs one on the dashboard), waits until it
  is downloading, restarts open_pilot_download_worker, and checks the download resumes by
  itself instead of failing. Adds about 2-5 minutes.
#>
param(
    [string]$Api = 'http://127.0.0.1:8000',  # 127.0.0.1: Windows PowerShell can fail on 'localhost' when curl works
    [int]$RecoveryTimeoutSeconds = 180,
    [string]$OutFile = 'recovery-results.csv',
    [switch]$DownloadTest
)
$ErrorActionPreference = 'Stop'
$results = New-Object System.Collections.Generic.List[object]
$total = if ($DownloadTest) { 6 } else { 5 }

function Invoke-Docker {
    param([string[]]$Arguments)
    $old = $ErrorActionPreference; $ErrorActionPreference = 'Continue'
    try { & docker @Arguments 2>&1 | Out-Null; return $LASTEXITCODE } finally { $ErrorActionPreference = $old }
}

function Get-Api {
    # Returns @{ Status = <int, 0 if no answer>; Code = <MiLa error code or ''>; Body = <object> }
    param([string]$Path, [string]$Method = 'GET', [string]$Body, [int]$TimeoutSec = 30)
    try {
        $params = @{ Uri = "$Api$Path"; Method = $Method; TimeoutSec = $TimeoutSec; UseBasicParsing = $true }
        if ($Body) { $params.Body = $Body; $params.ContentType = 'application/json' }
        $r = Invoke-WebRequest @params
        return @{ Status = [int]$r.StatusCode; Code = ''; Body = ($r.Content | ConvertFrom-Json -ErrorAction SilentlyContinue) }
    } catch {
        $resp = $_.Exception.Response
        if ($null -eq $resp) { return @{ Status = 0; Code = 'NO_ANSWER'; Body = $null } }
        $status = [int]$resp.StatusCode
        $code = ''
        try {
            $text = if ($_.ErrorDetails.Message) { $_.ErrorDetails.Message } else { '' }
            $code = ($text | ConvertFrom-Json).code
        } catch { }
        return @{ Status = $status; Code = $code; Body = $null }
    }
}

function Wait-Until {
    param([scriptblock]$Condition, [int]$Timeout = $RecoveryTimeoutSeconds)
    $timer = [Diagnostics.Stopwatch]::StartNew()
    while ($timer.Elapsed.TotalSeconds -lt $Timeout) {
        if (& $Condition) { return [math]::Round($timer.Elapsed.TotalSeconds) }
        Start-Sleep -Seconds 3
    }
    return $null
}

function Add-Result {
    param([string]$Scenario, [string]$WhileBroken, [string]$Recovery, [bool]$Pass, [string]$Notes = '')
    $results.Add([pscustomobject]@{ Scenario = $Scenario; WhileBroken = $WhileBroken; Recovery = $Recovery; Pass = $(if ($Pass) { 'PASS' } else { 'FAIL' }); Notes = $Notes })
    $color = if ($Pass) { 'Green' } else { 'Red' }
    Write-Host ("  -> {0}: {1}; {2}" -f $(if ($Pass) { 'PASS' } else { 'FAIL' }), $WhileBroken, $Recovery) -ForegroundColor $color
}

$Workers = @('open_pilot_download_worker', 'open_pilot_upload_worker', 'dataset_export_worker',
             'intersection_worker', 'cvat_worker', 'cvat_import_export_worker')

function Get-StoppedWorkers {
    # Workers whose container is not running (crashed and not restarted)
    $running = @(& docker compose ps --status running --services 2>$null)
    return @($Workers | Where-Object { $running -notcontains $_ })
}

function Test-Healthy { (Get-Api '/routes/' -TimeoutSec 10).Status -eq 200 }

# ── Preflight ────────────────────────────────────────────────────────────────
Write-Host 'Checking MiLa is running...'
if (-not (Test-Healthy)) { throw "MiLa's backend is not answering at $Api. Start MiLa first." }
$alreadyStopped = @(Get-StoppedWorkers)
if ($alreadyStopped.Count -gt 0) {
    Write-Host "Starting workers that were not running: $($alreadyStopped -join ', ')" -ForegroundColor Yellow
    Invoke-Docker (@('compose', 'up', '-d', '--no-build') + $alreadyStopped) | Out-Null
    Start-Sleep -Seconds 10
}
$health = Get-Api '/cvat/health'
if ($health.Status -eq 200 -and $health.Body.active) { throw 'A job run or CVAT import is in progress. Wait for it to finish, then run this again.' }

# ── 1. Backend down ──────────────────────────────────────────────────────────
Write-Host "`n[1/$total] Backend stops"
Invoke-Docker @('compose', 'stop', 'backend') | Out-Null
$broken = Get-Api '/routes/' -TimeoutSec 10
Invoke-Docker @('compose', 'start', 'backend') | Out-Null
$secs = Wait-Until { Test-Healthy }
Add-Result 'Backend down' "no answer (status $($broken.Status)); dashboard shows the reconnect banner" `
    $(if ($null -ne $secs) { "answering again ${secs}s after start" } else { 'did not come back' }) ($broken.Status -eq 0 -and $null -ne $secs) `
    'Dashboard reconnects and refreshes by itself (S2 Ticket 8).'

# ── 2. Database down ─────────────────────────────────────────────────────────
Write-Host "`n[2/$total] Database (postgres) stops"
Invoke-Docker @('compose', 'stop', 'postgres') | Out-Null
$broken = Get-Api '/routes/' -TimeoutSec 90
Invoke-Docker @('compose', 'start', 'postgres') | Out-Null
$secs = Wait-Until { Test-Healthy }
# The workers lose their database connection too: check every one of them is running again
$workersBack = Wait-Until { @(Get-StoppedWorkers).Count -eq 0 }
$stopped = (@(Get-StoppedWorkers) -join ', ')
$recovery = $(if ($null -ne $secs) { "backend answering ${secs}s after database start, no backend restart; " } else { 'backend did not recover; ' })
$recovery += $(if ($null -ne $workersBack) { 'all workers running' } else { "workers still stopped: $stopped" })
Add-Result 'Database down' "status $($broken.Status) $($broken.Code)" $recovery `
    ($broken.Status -eq 503 -and $broken.Code -eq 'DATABASE_UNAVAILABLE' -and $null -ne $secs -and $null -ne $workersBack) `
    'Expected 503 DATABASE_UNAVAILABLE, and workers that crash while the database is down restart by themselves.'

# ── 3. CVAT down ─────────────────────────────────────────────────────────────
Write-Host "`n[3/$total] CVAT server stops"
Invoke-Docker @('stop', 'cvat_server') | Out-Null
$broken = Get-Api '/cvat/health'
$reachableWhileDown = if ($broken.Body) { $broken.Body.reachable } else { $null }
Invoke-Docker @('start', 'cvat_server') | Out-Null
$secs = Wait-Until { $h = Get-Api '/cvat/health'; $h.Status -eq 200 -and $h.Body.reachable } -Timeout ([math]::Max($RecoveryTimeoutSeconds, 300))
Add-Result 'CVAT down' "health check says reachable=$reachableWhileDown" `
    $(if ($null -ne $secs) { "CVAT reachable ${secs}s after start" } else { 'CVAT did not come back' }) `
    ($reachableWhileDown -eq $false -and $null -ne $secs) 'Dashboard indicator would restart CVAT by itself after ~45s if it stayed down.'

# ── 4. MinIO (image storage) down ────────────────────────────────────────────
Write-Host "`n[4/$total] MinIO (image storage) stops"
$routes = (Get-Api '/routes/').Body
$thumb = $null
$ready = @($routes | Where-Object { $_.status -eq 'uploaded' }) | Select-Object -First 1
if ($ready) {
    # Use a route whose images are in storage (a failed route has none, so it always answers 404)
    $rid = [uri]::EscapeDataString($ready.route_id)
    $thumb = "/segments/$rid/0/thumbnail"
}
Invoke-Docker @('compose', 'stop', 'minio') | Out-Null
$broken = if ($thumb) { Get-Api $thumb -TimeoutSec 60 } else { @{ Status = -1; Code = 'no routes to test' } }
$apiStillUp = Test-Healthy
Invoke-Docker @('compose', 'start', 'minio') | Out-Null
$secs = if ($thumb) { Wait-Until { (Get-Api $thumb -TimeoutSec 15).Status -eq 200 } } else { $null }
Add-Result 'MinIO down' "image request status $($broken.Status) $($broken.Code); rest of API up=$apiStillUp" `
    $(if ($null -ne $secs) { "images load again ${secs}s after start" } else { 'images did not come back (or no route to test)' }) `
    ($broken.Status -eq 503 -and $broken.Code -eq 'STORAGE_UNAVAILABLE' -and $apiStillUp -and $null -ne $secs) 'Expected 503 STORAGE_UNAVAILABLE for images; everything else keeps working.'

# ── 5. Invalid route ID ──────────────────────────────────────────────────────
Write-Host "`n[5/$total] Importing an invalid route ID"
$bad = Get-Api '/routes/' -Method 'POST' -Body '{"route_id": "not-a-real-route"}'
Add-Result 'Invalid route ID' "status $($bad.Status) $($bad.Code)" 'nothing to recover' `
    ($bad.Status -eq 400 -and $bad.Code -eq 'INVALID_ROUTE_ID') 'Expected 400 INVALID_ROUTE_ID with an example of a valid ID (was a 500 crash).'

# ── 6. Interrupted download (optional) ───────────────────────────────────────
if ($DownloadTest) {
    Write-Host "`n[6/$total] Download worker restarts in the middle of a download"
    $failedRoute = @((Get-Api '/routes/').Body | Where-Object { $_.status -eq 'failed' }) | Select-Object -First 1
    if (-not $failedRoute) {
        Add-Result 'Interrupted download' 'no failed route to retry' 'not tested' $false 'Needs a failed route on the dashboard.'
    } else {
        $rid = [uri]::EscapeDataString($failedRoute.route_id)
        $retry = Get-Api "/routes/$rid/retry" -Method 'POST'
        Write-Host "  Pressed Retry on $($failedRoute.route_id) (status $($retry.Status)); waiting for it to download..."
        $started = Wait-Until { (Get-Api "/routes/$rid").Body.status -eq 'downloading' }
        if ($null -eq $started) {
            Add-Result 'Interrupted download' "Retry status $($retry.Status); route never started downloading" 'not tested' $false 'Check the download worker logs.'
        } else {
            Start-Sleep -Seconds 20   # let it get into the middle of a segment
            $restartedAt = (Get-Date).ToUniversalTime().AddSeconds(-2).ToString('yyyy-MM-ddTHH:mm:ssZ')
            Invoke-Docker @('compose', 'restart', 'open_pilot_download_worker') | Out-Null
            # The restarted worker logs this when it puts the interrupted route back in the queue
            $resumed = Wait-Until {
                $log = (& docker compose logs open_pilot_download_worker --since $restartedAt 2>&1) -join "`n"
                $log -match [regex]::Escape("Resuming interrupted download: route=$($failedRoute.route_id)")
            }
            $statusNow = (Get-Api "/routes/$rid").Body.status
            Add-Result 'Interrupted download' "worker restarted mid-download; route status now '$statusNow'" `
                $(if ($null -ne $resumed) { "resumed by itself $($resumed)s after restart, no manual retry" } else { 'did not resume' }) `
                ($null -ne $resumed -and $statusNow -ne 'failed') 'Resumed once automatically, keeping finished segments (was: route failed, delete and import again).'
        }
    }
}

# ── Summary ──────────────────────────────────────────────────────────────────
Write-Host "`nResults"
$results | Format-Table -AutoSize -Wrap | Out-String -Width 200 | Write-Host
$results | Export-Csv -Path $OutFile -NoTypeInformation
$failed = @($results | Where-Object { $_.Pass -eq 'FAIL' }).Count
Write-Host "Saved to $OutFile. $($results.Count - $failed) passed, $failed failed."
if ($failed -gt 0) { exit 1 }
