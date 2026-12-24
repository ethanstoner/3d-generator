# Stop all 3d-generator services (Ollama, ComfyUI, local backend).

$ErrorActionPreference = "Continue"

function Stop-OnPort([int]$port, [string]$label) {
    $tcp = Get-NetTCPConnection -State Listen -LocalPort $port -ErrorAction SilentlyContinue
    if (-not $tcp) { Write-Host "  $label (port $port): not running"; return }
    $ids = $tcp | Select-Object -ExpandProperty OwningProcess -Unique
    # Collect the children first: they outlive the process that owns the port.
    # The backend runs under --reload, where the child is the actual server, and
    # Ollama's model runners are children too.
    $children = foreach ($procId in $ids) { Get-CimInstance Win32_Process -Filter "ParentProcessId = $procId" }
    foreach ($procId in $ids) {
        try {
            $name = (Get-Process -Id $procId -ErrorAction Stop).ProcessName
            Stop-Process -Id $procId -Force -ErrorAction Stop
            Write-Host "  $label (port $port): killed $name pid $procId"
        } catch {
            & cmd /c "taskkill /F /PID $procId" | Out-Null
            Write-Host "  $label (port $port): force-killed pid $procId"
        }
    }
    foreach ($child in $children) {
        Stop-Process -Id $child.ProcessId -Force -ErrorAction SilentlyContinue
        Write-Host "    and its child $($child.Name) pid $($child.ProcessId)"
    }
}

Write-Host "stopping 3d-generator services..." -ForegroundColor Cyan
Stop-OnPort 8080  "Backend"
Stop-OnPort 8188  "ComfyUI"
Stop-OnPort 11435 "Ollama"
Write-Host "done." -ForegroundColor Green
