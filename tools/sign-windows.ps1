<#
.SYNOPSIS
    用调用方提供的工作用代码签名证书（.pfx）给 Windows 产物加 Authenticode 签名。

.DESCRIPTION
    只给持有证书私钥的人/流程使用：证书由调用方以 -PfxPath 传入（CI 里是 GitHub
    Secrets 的 Base64 在 runner 上解码出的临时文件），口令来自 -PfxPassword 或环境
    变量 CUBBY_SIGN_PFX_PASSWORD。脚本不会生成证书、不会把证书装进任何受信任证书库，
    也不把证书或私钥写进仓库；签完（或失败）后从当前用户的"个人"证书库删除本次
    临时导入的证书。

    这是自签名证书的签名流程：签名只在信任该证书的机器上被视为有效。脚本只验证
    "签名者指纹等于传入证书的指纹"，不要求 runner 信任它。

    调用方式（.github/actions/windows-sign/action.yml 会调用）：
        tools/sign-windows.ps1 -Path dist\Cubby\Cubby.exe -PfxPath $env:RUNNER_TEMP\sign.pfx
#>
param(
    [Parameter(Mandatory = $true, Position = 0)]
    [string[]]$Path,
    [Parameter(Mandatory = $true)]
    [string]$PfxPath,
    [string]$PfxPassword = $env:CUBBY_SIGN_PFX_PASSWORD
)

Set-StrictMode -Version Latest
$ErrorActionPreference = 'Stop'

function Find-SignTool {
    $cmd = Get-Command signtool.exe -ErrorAction SilentlyContinue
    if ($cmd) { return $cmd.Source }
    $kits = Join-Path ${env:ProgramFiles(x86)} 'Windows Kits\10\bin'
    if (Test-Path -LiteralPath $kits) {
        $candidates = @(Get-ChildItem -LiteralPath $kits -Directory -ErrorAction SilentlyContinue |
            Sort-Object Name -Descending |
            ForEach-Object { Join-Path $_.FullName 'x64\signtool.exe' } |
            Where-Object { Test-Path -LiteralPath $_ })
        if ($candidates.Count -gt 0) { return $candidates[0] }
    }
    throw '找不到 signtool.exe：需要 Windows SDK 的签名工具（Windows Kits\10\bin\<版本>\x64\signtool.exe）。'
}

if (-not (Test-Path -LiteralPath $PfxPath -PathType Leaf)) {
    throw "签名证书文件不存在：$PfxPath"
}
if ([string]::IsNullOrEmpty($PfxPassword)) {
    throw '缺少 PFX 口令：用 -PfxPassword 或环境变量 CUBBY_SIGN_PFX_PASSWORD 传入。'
}
foreach ($item in $Path) {
    if (-not (Test-Path -LiteralPath $item -PathType Leaf)) {
        throw "待签名的文件不存在：$item"
    }
}

$signtool = Find-SignTool
$securePassword = ConvertTo-SecureString -String $PfxPassword -AsPlainText -Force
$imported = Import-PfxCertificate -FilePath $PfxPath -CertStoreLocation 'Cert:\CurrentUser\My' -Password $securePassword
$cert = @($imported | Where-Object { $_.HasPrivateKey }) | Select-Object -First 1
if ($null -eq $cert) {
    throw '导入的 PFX 里没有带私钥的证书。'
}
$codeSigningOid = '1.3.6.1.5.5.7.3.3'
$isCodeSigning = @($cert.EnhancedKeyUsageList | Where-Object { $_.ObjectId -eq $codeSigningOid }).Count -gt 0
if (-not $isCodeSigning) {
    Remove-Item -LiteralPath "Cert:\CurrentUser\My\$($cert.Thumbprint)" -Force -ErrorAction SilentlyContinue
    throw "PFX 里的证书没有代码签名用途（EKU $codeSigningOid）：$($cert.Subject)"
}

try {
    Write-Host "  [sign] 证书: $($cert.Subject)  指纹: $($cert.Thumbprint)  有效期至: $($cert.NotAfter)"
    foreach ($item in $Path) {
        & $signtool sign /sha1 $cert.Thumbprint /fd SHA256 /v $item
        if ($LASTEXITCODE -ne 0) {
            throw "signtool 签名失败（退出码 $LASTEXITCODE）：$item"
        }
        $signature = Get-AuthenticodeSignature -LiteralPath $item
        if ($null -eq $signature.SignerCertificate -or $signature.SignerCertificate.Thumbprint -ne $cert.Thumbprint) {
            throw "签名校验失败：$item 的签名者不是刚导入的证书（状态 $($signature.Status)）"
        }
        # runner 上没有把这张自签名证书装进受信任根，Status 可能是 NotTrusted/UnknownError；
        # 这里只要求"签名者是传入的证书"，不把 Windows 信任状态当作签名失败。
        Write-Host "  [sign] $([System.IO.Path]::GetFileName($item)): 签名者已匹配  状态=$($signature.Status)"
    }
}
finally {
    Remove-Item -LiteralPath "Cert:\CurrentUser\My\$($cert.Thumbprint)" -Force -ErrorAction SilentlyContinue
}
