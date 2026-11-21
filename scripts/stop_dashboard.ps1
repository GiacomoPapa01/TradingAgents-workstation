# Chiude la dashboard gia' in esecuzione sulla porta indicata (default 8765), cosi'
# avvia_dashboard.bat parte sempre con il codice aggiornato e non si ritrova una
# vecchia istanza che risponde al posto della nuova.
# Uso: stop_dashboard.ps1 [--port N] (gli stessi argomenti di main.py).
param([Parameter(ValueFromRemainingArguments = $true)] $Rest)

$port = 8765
for ($i = 0; $i -lt $Rest.Count; $i++) {
    if ($Rest[$i] -eq '--port' -and ($i + 1) -lt $Rest.Count) { $port = [int]$Rest[$i + 1] }
    elseif ($Rest[$i] -match '^--port=(\d+)$') { $port = [int]$Matches[1] }
}
if ($port -eq 0) { exit 0 }   # --port 0: porta libera scelta dal sistema, nulla da chiudere

$owners = Get-NetTCPConnection -LocalPort $port -State Listen -ErrorAction SilentlyContinue |
    Select-Object -ExpandProperty OwningProcess -Unique
foreach ($procId in $owners) {
    $proc = Get-Process -Id $procId -ErrorAction SilentlyContinue
    if (-not $proc) { continue }
    if ($proc.ProcessName -notmatch '^python') {
        Write-Host "La porta $port e' occupata da '$($proc.ProcessName)' (PID $procId): non e' Python, non lo chiudo."
        continue
    }
    # Il launcher del venv e' il processo padre del server vero: va chiuso anche lui.
    $parentId = (Get-CimInstance Win32_Process -Filter "ProcessId = $procId").ParentProcessId
    $parent = if ($parentId) { Get-Process -Id $parentId -ErrorAction SilentlyContinue } else { $null }
    Write-Host "Chiudo la dashboard precedente sulla porta $port (PID $procId)..."
    Stop-Process -Id $procId -Force -ErrorAction SilentlyContinue
    if ($parent -and $parent.ProcessName -match '^python') { Stop-Process -Id $parentId -Force -ErrorAction SilentlyContinue }
}
# Attende che la porta si liberi (al massimo ~5 secondi).
for ($t = 0; $t -lt 25; $t++) {
    if (-not (Get-NetTCPConnection -LocalPort $port -State Listen -ErrorAction SilentlyContinue)) { break }
    Start-Sleep -Milliseconds 200
}
