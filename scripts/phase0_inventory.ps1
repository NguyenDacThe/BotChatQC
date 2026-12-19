param(
    [ValidateRange(1, 65535)][int]$Port = 8088,
    [string]$OutputPath = 'artifacts/local/phase0/inventory.json'
)

$ErrorActionPreference = 'Stop'
$env:WSL_UTF8 = '1'

function Invoke-InventoryCheck {
    param([string]$Command, [string[]]$Arguments)
    $previousPreference = $ErrorActionPreference
    try {
        $ErrorActionPreference = 'Continue'
        $lines = @(& $Command @Arguments 2>&1 | ForEach-Object { "$_" })
        return @{ exit_code = $LASTEXITCODE; lines = $lines }
    } finally {
        $ErrorActionPreference = $previousPreference
    }
}

$os = Get-CimInstance Win32_OperatingSystem
$machine = Get-CimInstance Win32_ComputerSystem
$dockerDisks = @(Get-ChildItem -LiteralPath 'E:\DockerDesktopWSL' -Recurse -File -Filter '*.vhdx' -ErrorAction SilentlyContinue |
    Select-Object FullName,Length)
$listeners = @(Get-NetTCPConnection -State Listen | Select-Object LocalAddress,LocalPort,OwningProcess)
$gpu = if (Get-Command nvidia-smi -ErrorAction SilentlyContinue) {
    Invoke-InventoryCheck nvidia-smi @('--query-gpu=name,memory.total','--format=csv,noheader')
}
$python = Join-Path $PSScriptRoot '..\.venv\Scripts\python.exe'
if (-not (Test-Path -LiteralPath $python)) { $python = 'python' }

$report = [ordered]@{
    collected_at_utc = [DateTime]::UtcNow.ToString('o')
    windows = $os | Select-Object Caption,Version,BuildNumber,FreePhysicalMemory
    physical_ram_bytes = $machine.TotalPhysicalMemory
    cpu = @(Get-CimInstance Win32_Processor |
        Select-Object Name,NumberOfCores,NumberOfLogicalProcessors,Architecture)
    gpu = $gpu
    disks = @(Get-PSDrive -PSProvider FileSystem | Select-Object Name,Used,Free)
    docker_disks = $dockerDisks
    wsl = Invoke-InventoryCheck wsl @('--list','--verbose')
    docker_version = Invoke-InventoryCheck docker @('version')
    compose_version = Invoke-InventoryCheck docker @('compose','version')
    docker_resources = Invoke-InventoryCheck docker @(
        'info','--format','{{.OSType}} {{.Architecture}} {{.NCPU}} {{.MemTotal}} {{.DockerRootDir}}'
    )
    docker_sysctl = Invoke-InventoryCheck wsl @('-d','docker-desktop','--exec','cat','/proc/sys/vm/max_map_count')
    docker_containers = Invoke-InventoryCheck docker @('ps','-a','--format','{{.ID}}|{{.Names}}|{{.State}}')
    docker_networks = Invoke-InventoryCheck docker @('network','ls','--format','{{.ID}}|{{.Name}}|{{.Driver}}')
    docker_volumes = Invoke-InventoryCheck docker @('volume','ls','--format','{{.Name}}|{{.Driver}}')
    python = Invoke-InventoryCheck $python @('--version')
    git = Invoke-InventoryCheck git @('--version')
    upstream_tag = Invoke-InventoryCheck git @('ls-remote','--exit-code','--tags',
        'https://github.com/infiniflow/ragflow.git','refs/tags/v1.1.0')
    registry = Invoke-InventoryCheck curl.exe @('-sS','--max-time','15','-o','NUL','-w','%{http_code}',
        'https://registry-1.docker.io/v2/')
    listeners = $listeners
    selected_port = $Port
    selected_port_free = $listeners.LocalPort -notcontains $Port
}

$report | ConvertTo-Json -Depth 7 | Set-Content -LiteralPath $OutputPath -Encoding UTF8
Write-Output "Saved environment inventory to $OutputPath"
if ($report.docker_resources.exit_code -ne 0 -or $report.wsl.exit_code -ne 0 -or
    $report.docker_sysctl.exit_code -ne 0 -or $report.upstream_tag.exit_code -ne 0 -or
    $report.registry.exit_code -ne 0 -or -not $report.selected_port_free) { exit 2 }
