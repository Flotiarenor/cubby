#Requires -Version 5.1

<#
.SYNOPSIS
    Cubby 虚拟环境统一入口 / pip 管理台
.DESCRIPTION
    -Install 模式（非交互）:
        ensure venv 存在 -> 校验 Python 版本 -> 升级 pip -> 从 requirements.txt 安装运行时依赖。
        加 -Dev 时再装 requirements-dev.txt（ruff / pyright / pyinstaller）。
        供 deploy.ps1 / build-release.ps1 调用。幂等，可重复执行。

    默认模式（交互）:
        直接以本仓库 venv 打开 pip 管理控制台（增库/删库/导出等）。
.PARAMETER Install
    非交互安装依赖。
.PARAMETER Dev
    连同 requirements-dev.txt 一起安装（开发 / 打包需要）。
.PARAMETER ProjectRoot
    项目根目录（固定本仓库，可由调用方显式传入）。
#>

param(
    [switch]$Install,
    [switch]$Dev,
    [string]$ProjectRoot = $PSScriptRoot
)

$ColorSuccess = "Green"
$ColorWarning = "Yellow"
$ColorError = "Red"
$ColorInfo = "Cyan"
$ColorMenu = "White"

# requirements.txt 的 pythonnet 声明 Requires-Python >=3.11,<3.16，而 pyproject.toml
# 的 requires-python 与 pyrightconfig.json 写 >=3.12,<3.16（3.11 已停止支持；Linux 发布
# 用 3.12.16，本地/Windows/CI 用 3.15.3）。版本不合时在装依赖之前
# 直接给出可读的提示，不要让 pip 在解析 pythonnet 时抛一句"找不到发行版"。
$MinPython = [version]'3.12'
$MaxPythonExclusive = [version]'3.16'

$venvDir = Join-Path $ProjectRoot "venv"
$activatePath = Join-Path $venvDir "Scripts\Activate.ps1"
$venvPy = Join-Path $venvDir "Scripts\python.exe"

function Get-PythonVersion {
    param([string]$Exe)
    if (-not (Test-Path $Exe)) { return $null }
    $out = & $Exe -c "import sys; print('%d.%d' % sys.version_info[:2])" 2>$null
    if ($LASTEXITCODE -ne 0 -or -not $out) { return $null }
    $text = ($out | Select-Object -Last 1).Trim()
    if ($text -notmatch '^\d+\.\d+$') { return $null }
    return [version]$text
}

function Assert-PythonVersion {
    param([string]$Exe)
    $version = Get-PythonVersion -Exe $Exe
    if (-not $version) {
        throw "无法读取 Python 版本: $Exe"
    }
    if ($version -lt $MinPython -or $version -ge $MaxPythonExclusive) {
        $max = "$($MaxPythonExclusive.Major).$($MaxPythonExclusive.Minor - 1)"
        throw "需要 Python $MinPython 至 $max，当前 $version（$Exe）。该区间由 requirements.txt 的 pythonnet 与 pyproject.toml 共同决定。"
    }
    Write-Host "Python 版本: $version" -ForegroundColor $ColorInfo
}

function Get-DefaultPython {
    if (Get-Command py -ErrorAction SilentlyContinue) {
        $out = & py -3 -c "import sys; print(sys.executable)" 2>$null
        if ($LASTEXITCODE -eq 0 -and $out) {
            $path = ($out | Select-Object -Last 1).Trim()
            if (Test-Path $path) { return $path }
        }
    }
    if (Get-Command python -ErrorAction SilentlyContinue) {
        return (Get-Command python).Source
    }
    return $null
}

function Get-VenvPython {
    $cfgPath = Join-Path $venvDir "pyvenv.cfg"
    if (Test-Path $cfgPath) {
        foreach ($line in Get-Content $cfgPath) {
            if ($line -match 'executable\s*=\s*(.+\.exe)') {
                $path = $matches[1].Trim()
                if (Test-Path $path) { return $path }
            }
        }
    }
    return Get-DefaultPython
}

function Ensure-Venv {
    if (Test-Path $activatePath) {
        Write-Host "使用现有虚拟环境: $venvDir" -ForegroundColor $ColorInfo
        Assert-PythonVersion $venvPy
        return
    }

    $pythonExecutable = Get-VenvPython
    if (-not $pythonExecutable) {
        throw "未找到可用的 Python（py 启动器或 python 命令均不可用）"
    }

    Assert-PythonVersion $pythonExecutable
    Write-Host "正在使用 '$pythonExecutable' 创建虚拟环境..." -ForegroundColor $ColorInfo
    & $pythonExecutable -m venv $venvDir
    if ($LASTEXITCODE -ne 0 -or -not (Test-Path $activatePath)) {
        throw "虚拟环境创建失败，请检查 Python 版本是否有效。"
    }
    Assert-PythonVersion $venvPy
    Write-Host "虚拟环境创建成功: $venvDir" -ForegroundColor $ColorSuccess
}

# ======================== -Install 非交互模式 ========================

if ($Install) {
    $reqFile = Join-Path $ProjectRoot "requirements.txt"
    if (-not (Test-Path $reqFile)) {
        Write-Host "[错误] 未找到依赖文件: $reqFile" -ForegroundColor $ColorError
        exit 1
    }
    $reqDevFile = Join-Path $ProjectRoot "requirements-dev.txt"
    if ($Dev -and -not (Test-Path $reqDevFile)) {
        Write-Host "[错误] 未找到开发依赖文件: $reqDevFile" -ForegroundColor $ColorError
        exit 1
    }

    try {
        Ensure-Venv

        Write-Host "正在升级 pip..." -ForegroundColor $ColorInfo
        & $venvPy -m pip install --upgrade pip -q
        if ($LASTEXITCODE -ne 0) { throw "pip 升级失败" }

        Write-Host "正在安装运行时依赖: $reqFile" -ForegroundColor $ColorInfo
        & $venvPy -m pip install -r $reqFile -q
        if ($LASTEXITCODE -ne 0) { throw "依赖安装失败，请检查 '$reqFile'" }

        if ($Dev) {
            Write-Host "正在安装开发依赖: $reqDevFile" -ForegroundColor $ColorInfo
            & $venvPy -m pip install -r $reqDevFile -q
            if ($LASTEXITCODE -ne 0) { throw "依赖安装失败，请检查 '$reqDevFile'" }
        }
    }
    catch {
        Write-Host "[错误] $_" -ForegroundColor $ColorError
        exit 1
    }

    Write-Host "环境就绪: $venvDir" -ForegroundColor $ColorSuccess
    exit 0
}

# ======================== 交互式 pip 管理台 ========================

try {
    Ensure-Venv
}
catch {
    Write-Host "[错误] $_" -ForegroundColor $ColorError
    exit 1
}

if (-not (Test-Path $venvPy)) {
    Write-Host "[错误] 虚拟环境不完整，缺少解释器: $venvPy" -ForegroundColor $ColorError
    exit 1
}

try {
    . $activatePath
    Write-Host "虚拟环境已激活: $venvDir" -ForegroundColor $ColorSuccess
}
catch {
    Write-Host "激活虚拟环境失败: $_" -ForegroundColor $ColorError
    exit 1
}

if (Get-Command Set-PSReadLineOption -ErrorAction SilentlyContinue) {
    Set-PSReadLineOption -HistoryNoDuplicates
    Set-PSReadLineKeyHandler -Key Tab -Function Complete
}

function Invoke-PipCommand {
    param(
        [Parameter(Mandatory=$true)]
        [string[]]$PipArgs
    )
    Write-Host "执行: python -m pip $PipArgs" -ForegroundColor $ColorInfo
    & $venvPy -m pip @PipArgs
    if ($LASTEXITCODE -ne 0) {
        Write-Host "操作失败，退出代码: $LASTEXITCODE" -ForegroundColor $ColorError
    } else {
        Write-Host "操作完成。" -ForegroundColor $ColorSuccess
    }
}

function Show-Menu {
    Clear-Host
    Write-Host "`n========================================" -ForegroundColor $ColorMenu
    Write-Host "        虚拟环境库管理控制台        " -ForegroundColor $ColorMenu
    Write-Host "  环境: $venvDir" -ForegroundColor $ColorInfo
    Write-Host "========================================" -ForegroundColor $ColorMenu
    Write-Host "1. 添加库" -ForegroundColor Green
    Write-Host "2. 替换/升级库" -ForegroundColor Blue
    Write-Host "3. 移除库" -ForegroundColor Red
    Write-Host "4. 自定义安装(完整命令)" -ForegroundColor Yellow
    Write-Host "5. 查看已安装库(list)" -ForegroundColor Cyan
    Write-Host "6. 导出依赖列表" -ForegroundColor Magenta
    Write-Host "7. 退出菜单" -ForegroundColor Gray
    Write-Host "========================================" -ForegroundColor $ColorMenu
}

function Show-InstalledPackages {
    Write-Host "`n已安装的库及其版本:" -ForegroundColor $ColorInfo
    Write-Host "----------------------------------------"
    $packages = & $venvPy -m pip list --format=freeze
    if (-not $packages) {
        Write-Host "未找到已安装的库" -ForegroundColor $ColorWarning
        return
    }
    foreach ($package in $packages) {
        if ($package -match "^\s*$") { continue }
        $parts = $package -split '==', 2
        if ($parts.Count -ge 2) {
            $name = $parts[0].PadRight(25)
            Write-Host "$name $($parts[1])" -ForegroundColor Green
        }
        else {
            Write-Host "$package" -ForegroundColor Green
        }
    }
    Write-Host "----------------------------------------"
}

$parentDir = Split-Path $venvDir -Parent

while ($true) {
    Show-Menu
    $choice = Read-Host "请选择操作(输入序号)"

    switch ($choice) {
        "1" {
            $inputLibraries = Read-Host "请输入要添加的库名称，多个库之间以空格分隔(例如: numpy scipy)"
            $libraries = $inputLibraries -split '\s+' | Where-Object { $_ -ne '' }
            if ($libraries) {
                Invoke-PipCommand -PipArgs (@("install") + $libraries)
            }
        }
        "2" {
            $inputLibraries = Read-Host "请输入要替换/升级的库名称，多个库之间以空格分隔"
            $libraries = $inputLibraries -split '\s+' | Where-Object { $_ -ne '' }
            if ($libraries) {
                Invoke-PipCommand -PipArgs (@("install", "--upgrade") + $libraries)
            }
        }
        "3" {
            $inputLibraries = Read-Host "请输入要移除的库名称，多个库之间以空格分隔"
            $libraries = $inputLibraries -split '\s+' | Where-Object { $_ -ne '' }
            if ($libraries) {
                Invoke-PipCommand -PipArgs (@("uninstall", "-y") + $libraries)
            }
        }
        "4" {
            Write-Host "`n选择自定义安装方式:" -ForegroundColor $ColorInfo
            Write-Host "a. 输入完整 pip 安装命令" -ForegroundColor Yellow
            Write-Host "b. 使用 requirements.txt 文件安装" -ForegroundColor Cyan
            $customInstallOption = Read-Host "请输入选项"

            switch ($customInstallOption) {
                "a" {
                    Write-Host "`n示例命令:" -ForegroundColor $ColorInfo
                    Write-Host "torch torchvision torchaudio --index-url https://download.pytorch.org/whl/cu118"
                    Write-Host ""
                    $full_command = Read-Host "请输入完整的pip安装参数 (不需要输入 pip install)"
                    if (-not [string]::IsNullOrWhiteSpace($full_command)) {
                        $splitArgs = $full_command.Split(" ")
                        Invoke-PipCommand -PipArgs (@("install") + $splitArgs)
                    }
                }
                "b" {
                    $defaultReqPath = Join-Path $parentDir "requirements.txt"
                    $reqPath = Read-Host "请输入 requirements.txt 的路径（默认为 $defaultReqPath）"
                    if ([string]::IsNullOrWhiteSpace($reqPath)) { $reqPath = $defaultReqPath }

                    if (Test-Path $reqPath) {
                        Invoke-PipCommand -PipArgs (@("install", "-r", $reqPath))
                    }
                    else {
                        Write-Host "未找到指定的 requirements.txt 文件: $reqPath" -ForegroundColor $ColorError
                    }
                }
                default {
                    Write-Host "无效选项。" -ForegroundColor $ColorError
                }
            }
        }
        "5" {
            Show-InstalledPackages
        }
        "6" {
            # 只导出到 lock 文件：requirements.txt 是手写的运行时声明，
            # 被 pip freeze 覆盖会导致"打包装过什么、项目就依赖什么"。
            $exportPath = Join-Path $parentDir "requirements.lock.txt"
            Write-Host "正在导出依赖快照到 $exportPath ..." -ForegroundColor $ColorInfo
            & $venvPy -m pip freeze | Out-File -FilePath $exportPath -Encoding UTF8
            if ($LASTEXITCODE -eq 0) {
                Write-Host "依赖快照已导出至 $exportPath" -ForegroundColor $ColorSuccess
            }
            else {
                Write-Host "导出失败" -ForegroundColor $ColorError
            }
        }
        "7" {
            Write-Host "`n退出虚拟环境管理，感谢使用 >_<" -ForegroundColor $ColorSuccess
            Write-Host "========================================" -ForegroundColor $ColorMenu
            return
        }
        default {
            Write-Host "无效的选择，请重试。" -ForegroundColor $ColorError
            Start-Sleep -Seconds 1
        }
    }

    Write-Host "`n按回车键返回菜单..."
    do {
        $key = [System.Console]::ReadKey($true)
    } until ($key.Key -eq 'Enter')
}
