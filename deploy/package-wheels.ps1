# package-wheels.ps1 —— 打包 Linux x86_64 的 wheel（方案 §14.7.1）
#
# 在**你自己的电脑上**跑（Windows / pwsh），产出 bundle/wheels/。
# 服务器上装依赖这一步从此**一个字节都不用从网上下**。
#
# 用法：
#   .\package-wheels.ps1                    # 自动探测服务器 Python 版本（默认 3.10）
#   .\package-wheels.ps1 -PyVer 3.11        # 服务器上是 3.11
#   .\package-wheels.ps1 -PyVer 3.10 -Out ..\bundle\wheels
#
# ⚠️ 决策 13：Python 版本**不预设**——先 ssh user@server 'python3 -V'，
#    再把版本填进来。本地是什么环境，服务器就装什么环境。
#
# 两条实测踩出来的硬规矩，任何一条错了，服务器上 pip install --no-index 都会当场失败：
#   1. **不能加 --no-deps**。它的字面意思是"不要传递依赖"——离线包里没有依赖，
#      装的时候 pip 又找不到索引，直接报 No matching distribution found。
#      实测：不加 --no-deps 拿到 34 个 wheel（16.62 MB，服务器实需）；
#      加了 --no-deps 只拿到 10 个（5.97 MB）——缺 24 个必装依赖。
#   2. **跨平台下载时，环境标记（environment marker）是按"你当前这台机器"求值的，
#      不是按目标平台**。实测：-r requirements.txt 里写 uvicorn[standard]，在 Windows 上跑，
#      httptools / uvloop / websockets / pyyaml（带 sys_platform != "win32" 标记）
#      **一个都不会被下载**，而且 pip **不报错、不提示**——你以为打包成功了，
#      到服务器才发现少东西。
#      解法：用 -r 拿到真正的传递依赖闭包，**同时把那 4 个"只在 Linux 上才装"的
#      可选件显式点名**。

[CmdletBinding()]
param(
    # 服务器上的 Python 版本（3.10 / 3.11 / 3.12 ...）。决策 13：部署前查一次。
    [string]$PyVer = "3.10",
    # 输出目录
    [string]$Out = ".\wheels",
    # 平台（x86_64 是绝大多数 VPS 的默认）
    [string]$Platform = "x86_64",
    # 目标机器（本地 Windows 上打 Linux 的包）
    [string]$HostTag = "manylinux2014"
)

$ErrorActionPreference = "Stop"
$ProgressPreference = "SilentlyContinue"

$Here = Split-Path -Parent $MyInvocation.MyCommand.Path
$Repo = Split-Path -Parent $Here

# cp310 / cp311 / cp312 —— 和 --python-version 是**一对**，改一个必须改另一个
# （忘了改 --abi 是最常见的坑：pip 会照旧下 cp310 的 wheel，服务器上装不上）
$parts = $PyVer.Split(".")
if ($parts.Count -lt 2) { throw "PyVer 格式不对：$PyVer（要 3.10 这样的两段）" }
$Abi = "cp$($parts[0])$($parts[1])"

$ReqFile = Join-Path $Repo "requirements.txt"
if (-not (Test-Path $ReqFile)) { throw "找不到 requirements.txt：$ReqFile" }

Write-Host ""
Write-Host "=== 打包 Linux $Platform wheel（Python $PyVer / $Abi）===" -ForegroundColor Cyan

if (Test-Path $Out) { Remove-Item $Out -Recurse -Force }
New-Item -ItemType Directory -Path $Out -Force | Out-Null
$Out = (Resolve-Path $Out).Path

# ---------------------------------------------------------------------------
# 第 1 步：应用依赖闭包 + 4 个只在 Linux 上才装的可选件
#
# ⚠️ 绝不能加 --no-deps（见文件头规矩 1）
# ⚠️ 那 4 个包名是**点名**用的——正常解析时它们会被 sys_platform 标记挡掉
# ---------------------------------------------------------------------------
$platformArgs = @()
foreach ($many in @("manylinux2014", "manylinux_2_17", "manylinux_2_28")) {
    $platformArgs += @("--platform", "${many}_$Platform")
}
$platformArgs += @("--platform", "any")

Write-Host "[1/2] 下载依赖闭包 + Linux-only 可选件（uvloop httptools websockets pyyaml）" -ForegroundColor Yellow
& python -m pip download `
    --only-binary=:all: `
    --python-version $PyVer `
    --implementation cp `
    --abi $Abi --abi abi3 --abi none `
    @platformArgs `
    -d $Out `
    -r $ReqFile `
    uvloop httptools websockets pyyaml
if ($LASTEXITCODE -ne 0) { throw "pip download 失败（$LASTEXITCODE）" }

# ---------------------------------------------------------------------------
# 第 2 步：pip 的 wheel（引导 venv 用，§14.7.2 路 A）
#
# 这一处用 --no-deps 是**对的**：pip 本身确实零依赖，而我们只要 pip 那一个 wheel。
# 这里的 --no-deps 是"只要这一个"，不是"不要依赖链"。
# ---------------------------------------------------------------------------
Write-Host "[2/2] 下载 pip 的 wheel（引导 venv 用）" -ForegroundColor Yellow
& python -m pip download `
    --no-deps `
    --only-binary=:all: `
    --python-version $PyVer `
    --implementation cp `
    --abi $Abi --abi abi3 --abi none `
    --platform any `
    -d $Out `
    pip
if ($LASTEXITCODE -ne 0) { throw "pip download pip 失败（$LASTEXITCODE）" }

# ---------------------------------------------------------------------------
# 校验（§14.7.1 的实测数字：3.10 → 35 个 wheel / 18.48 MB / 零 sdist）
# ---------------------------------------------------------------------------
$all = Get-ChildItem $Out -File
$wheels = $all | Where-Object { $_.Extension -eq ".whl" }
$sdists  = $all | Where-Object { $_.Extension -ne ".whl" }
$win     = $wheels | Where-Object { $_.Name -match "win_amd64|win32|mingw" }
$pipWhl  = $wheels | Where-Object { $_.Name -match "^pip-" }
$abiMiss = $wheels | Where-Object { $_.Name -match "cp3\d+" -and $_.Name -notmatch $Abi }
$mb = [math]::Round((($wheels | Measure-Object Length -Sum).Sum) / 1MB, 2)

Write-Host ""
Write-Host "=== 打包结果 ===" -ForegroundColor Cyan
Write-Host "  wheel 总数      : $($wheels.Count)   （3.10 实测 35）"
Write-Host "  总体积          : $mb MB            （3.10 实测 18.48）"
Write-Host "  sdist 数        : $($sdists.Count)   （必须是 0 —— 有 sdist 服务器上要 gcc 编译，离线装不上）"
Write-Host "  Windows wheel 数 : $($win.Count)   （必须是 0）"
Write-Host "  含 pip 的 wheel  : $($pipWhl.Count)   （必须 ≥1 —— 引导 venv 靠它）"
Write-Host "  cp 版本不匹配数 : $($abiMiss.Count)   （必须 0 —— $Abi）"

$bad = $false
if ($sdists.Count -gt 0) {
    Write-Host "!! 有 sdist：" -ForegroundColor Red
    $sdists | ForEach-Object { Write-Host "     $($_.Name)" }
    $bad = $true
}
if ($win.Count -gt 0) {
    Write-Host "!! 混进了 Windows wheel：" -ForegroundColor Red
    $win | ForEach-Object { Write-Host "     $($_.Name)" }
    $bad = $true
}
if ($pipWhl.Count -lt 1) {
    Write-Host "!! 没有 pip 的 wheel —— 服务器上引导不出 venv" -ForegroundColor Red
    $bad = $true
}
if ($abiMiss.Count -gt 0) {
    Write-Host "!! cp 版本和 $Abi 对不上：" -ForegroundColor Red
    $abiMiss | ForEach-Object { Write-Host "     $($_.Name)" }
    $bad = $true
}

if ($bad) {
    Write-Host ""
    Write-Host "⚠️ 上面这几条任意一条成立，服务器上 pip install --no-index 就会当场失败。" -ForegroundColor Red
    Write-Host "   回头检查 --python-version / --abi 是不是配对写了（决策 13）。" -ForegroundColor Red
    exit 1
}

Write-Host ""
Write-Host "✅ 打包完成：$Out" -ForegroundColor Green
Write-Host ""
Write-Host "下一步：把 wheels/ 连同 requirements.txt、config.ini、app/、static/、"
Write-Host "deploy.sh、idea.service、idea.conf 一起放进 bundle/ 目录，拷到服务器跑："
Write-Host "    sudo ./deploy.sh            # 只安装"
Write-Host "    sudo ./deploy.sh --harden   # 安装 + 加固"
