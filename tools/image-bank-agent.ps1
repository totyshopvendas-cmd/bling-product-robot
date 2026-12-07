param(
    [string]$ApiBase = "https://bling-product-robot-production-c69bac49.up.railway.app",
    [string]$Target = "D:\Meu Drive\Jonh\BANCO DE IMAGENS BLING",
    [int]$IntervalSeconds = 30
)

$ErrorActionPreference = "Stop"
$ApiBase = $ApiBase.TrimEnd('/')
$stateDir = Join-Path $env:LOCALAPPDATA "TotyShop\ImageBankAgent"
$stateFile = Join-Path $stateDir "downloaded.json"
New-Item -ItemType Directory -Force -Path $stateDir, $Target | Out-Null

if (Test-Path $stateFile) {
    $downloaded = Get-Content $stateFile -Raw | ConvertFrom-Json
    if ($null -eq $downloaded) { $downloaded = [pscustomobject]@{} }
} else {
    $downloaded = [pscustomobject]@{}
}

$session = New-Object Microsoft.PowerShell.Commands.WebRequestSession
$login = Read-Host "Senha do painel TotyShop (não é a senha do Bling)" -AsSecureString
$plain = [Runtime.InteropServices.Marshal]::PtrToStringBSTR(
    [Runtime.InteropServices.Marshal]::SecureStringToBSTR($login)
)
try {
    Invoke-RestMethod -Method Post -Uri "$ApiBase/api/auth/login" -WebSession $session `
        -ContentType "application/json" -Body (@{ password = $plain } | ConvertTo-Json) | Out-Null
} finally {
    $plain = $null
}

Write-Host "Agente ativo. Banco: $Target" -ForegroundColor Green
while ($true) {
    try {
        $status = Invoke-RestMethod -Uri "$ApiBase/api/bling/image-maintenance/status" -WebSession $session
        foreach ($item in @($status.recent)) {
            if ($item.status -ne "done" -or [string]::IsNullOrWhiteSpace($item.file_name)) { continue }
            $key = [string]$item.file_name
            if ($downloaded.PSObject.Properties.Name -contains $key) { continue }

            $zip = Join-Path $env:TEMP $key
            Invoke-WebRequest -Uri "$ApiBase/api/bling/image-maintenance/download/$([uri]::EscapeDataString($key))" `
                -WebSession $session -OutFile $zip
            $tmp = Join-Path $env:TEMP ("totyshop-image-" + [guid]::NewGuid().ToString())
            Expand-Archive -LiteralPath $zip -DestinationPath $tmp -Force
            $root = Join-Path $tmp "BANCO_DE_IMAGENS_BLING"
            if (Test-Path $root) {
                Copy-Item -Path (Join-Path $root "*") -Destination $Target -Recurse -Force
            }
            Remove-Item $tmp, $zip -Recurse -Force -ErrorAction SilentlyContinue
            $downloaded | Add-Member -NotePropertyName $key -NotePropertyValue ([datetime]::UtcNow.ToString("o")) -Force
            $downloaded | ConvertTo-Json | Set-Content $stateFile -Encoding UTF8
            Write-Host ("Arquivado: " + $item.sku + " -> " + $Target) -ForegroundColor Cyan
        }
    } catch {
        Write-Warning $_.Exception.Message
    }
    Start-Sleep -Seconds $IntervalSeconds
}
