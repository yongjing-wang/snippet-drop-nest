# package-bundle.ps1 —— 组装离线部署包（方案 §14.1）
#
# 把散在仓库里的东西收成 bundle/ 一个目录，拷到服务器解压就能跑 deploy.sh。
#
# 用法：
#   .\package-bundle.ps1                        # 用默认的 wheels/（先跑 package-wheels.ps1）
#   .\package-bundle.ps1 -Wheels D:\wheels      # 指定别的 wheel 目录
#
# bundle/ 长这样：
#   bundle/
#   ├── deploy.sh            # 一键部署（§14.4.1）
#   ├── requirements.txt     # 4 个直接依赖（§14.2）
#   ├── config.ini           # 唯一配置（决策 11）——部署时拷到 /srv/idea/app/
#   ├── idea.service         # systemd unit（§14.3）
#   ├── idea.conf            # nginx 配置（§13）
#   ├── wheels/              # 35 个 Linux wheel（34 应用 + 1 个 pip，§14.7.1）
#   ├── app/                 # 后端代码
#   └── static/              # 前端页面 + vendored JS
#
# ⚠️ bundle/ 里**有明文密码**（config.ini）——别打进 git，也别放云盘公开目录。

[CmdletBinding()]
param(
    [string]$Wheels = "",
    [string]$Out = "..\bundle"
)

$ErrorActionPreference = "Stop"
$ProgressPreference = "SilentlyContinue"

$Here = Split-Path -Parent $MyInvocation.MyCommand.Path
$Repo = Split-Path -Parent $Here

if ([string]::IsNullOrWhiteSpace($Wheels)) {
    $Wheels = Join-Path $Here "wheels"
}
if (-not (Test-Path $Wheels)) {
    throw "找不到 wheels 目录：$Wheels`n先跑：.\package-wheels.ps1"
}

$Out = Join-Path $Here $Out
$Out = [System.IO.Path]::GetFullPath($Out)

Write-Host ""
Write-Host "=== 组装 bundle ===" -ForegroundColor Cyan
Write-Host "  源目录 : $Repo"
Write-Host "  wheels : $Wheels"
Write-Host "  输出   : $Out"

if (Test-Path $Out) { Remove-Item $Out -Recurse -Force }
New-Item -ItemType Directory -Path $Out -Force | Out-Null

# ---------------------------------------------------------------------------
# 1. 代码和页面
# ---------------------------------------------------------------------------
Write-Host "[1/4] app/ 和 static/" -ForegroundColor Yellow
foreach ($d in @("app", "static")) {
    $dst = Join-Path $Out $d
    New-Item -ItemType Directory -Path $dst -Force | Out-Null
    # 排除 __pycache__：拷过去的 .pyc 是打包机的 Python 版本编的，留着会有陈旧字节码
    robocopy (Join-Path $Repo $d) $dst /E /XD __pycache__ /NFL /NDL /NJH /NJS /NP | Out-Null
    if ($LASTEXITCODE -ge 8) { throw "robocopy $d 失败（$LASTEXITCODE）" }
}

# ---------------------------------------------------------------------------
# 2. 部署脚本 + 配置文件 + 依赖清单
# ---------------------------------------------------------------------------
Write-Host "[2/4] deploy.sh / idea.service / idea.conf / requirements.txt / config.ini" -ForegroundColor Yellow
Copy-Item (Join-Path $Here "deploy.sh")      (Join-Path $Out "deploy.sh")      -Force
Copy-Item (Join-Path $Here "idea.service")   (Join-Path $Out "idea.service")   -Force
Copy-Item (Join-Path $Here "idea.conf")      (Join-Path $Out "idea.conf")      -Force
Copy-Item (Join-Path $Repo "requirements.txt") (Join-Path $Out "requirements.txt") -Force
Copy-Item (Join-Path $Repo "app\config.ini") (Join-Path $Out "config.ini")     -Force

# ---------------------------------------------------------------------------
# 3. wheels
# ---------------------------------------------------------------------------
Write-Host "[3/4] wheels/" -ForegroundColor Yellow
$wDst = Join-Path $Out "wheels"
New-Item -ItemType Directory -Path $wDst -Force | Out-Null
robocopy $Wheels $wDst /E /NFL /NDL /NJH /NJS /NP | Out-Null
if ($LASTEXITCODE -ge 8) { throw "robocopy wheels 失败（$LASTEXITCODE）" }

# ---------------------------------------------------------------------------
# 4. 体检
# ---------------------------------------------------------------------------
Write-Host "[4/4] 体检" -ForegroundColor Yellow
$problems = @()

# ⚠️ PowerShell 的变量名**大小写不敏感**：$Wheels（参数）和 $wheels（数组）是同一个变量。
#    这里若是再用 $wheels = ... 覆盖，后面 $wheels.Count 就变成 1（FileInfo 没有 Count）。
#    因此数组用独立名字 $whlFiles，.Count 一律用 @(...) 包一层。
$whlFiles = @(Get-ChildItem $wDst -Filter *.whl -File)
if ($whlFiles.Count -lt 30) {
    $problems += "wheels/ 只有 $($whlFiles.Count) 个 .whl —— §14.7.1 实测是 34~35 个"
}
$win = @($whlFiles | Where-Object { $_.Name -match "win_amd64|win32|mingw" })
if ($win.Count -gt 0) {
    $problems += "混进了 $($win.Count) 个 Windows wheel（服务器上装不上）"
}
$sdist = @(Get-ChildItem $wDst -File | Where-Object { $_.Extension -ne ".whl" })
if ($sdist.Count -gt 0) {
    $problems += "有 $($sdist.Count) 个非 wheel 文件（sdist 需要 gcc 编译）"
}
$pipWhl = @($whlFiles | Where-Object { $_.Name -match "^pip-" })
if ($pipWhl.Count -lt 1) {
    $problems += "没有 pip 的 wheel —— 服务器上引导不出 venv"
}
foreach ($need in @("deploy.sh", "requirements.txt", "config.ini", "idea.service", "idea.conf")) {
    if (-not (Test-Path (Join-Path $Out $need))) { $problems += "缺 $need" }
}
foreach ($need in @("app\main.py", "app\routes.py", "app\config.ini", "app\tagwords.txt",
                    "static\index.html", "static\app.js", "static\marked.min.js",
                    "static\purify.min.js", "static\vendor.txt")) {
    if (-not (Test-Path (Join-Path $Out $need))) { $problems += "缺 $need" }
}

# 页面骨架不能有 CDN 外链（§14.7.5 最后一条）。
#
# ⚠️ 匹配要**只认双引号紧跟在 src=/href= 后面**的 http(s)://：
#    index.html 里 favicon 是个 data: URI，内含 xmlns='http://www.w3.org/2000/svg'，
#    单引号 + data: 前缀——不是外链。用宽松的 'https?://' 会误判。
$ext = @()
foreach ($f in @("static\index.html", "static\app.js", "static\app.css")) {
    $p = Join-Path $Out $f
    if (-not (Test-Path $p)) { continue }
    $txt = Get-Content $p -Raw
    $m = [regex]::Matches($txt, '(?:src|href)\s*=\s*"https?://[^"]+"')
    foreach ($x in $m) { $ext += "$f -> $($x.Value)" }
}
if ($ext.Count -gt 0) {
    $problems += "页面里有外链（离线会挂）：$($ext -join ', ')"
}

$mb = [math]::Round((($whlFiles | Measure-Object Length -Sum).Sum) / 1MB, 2)
$total = [math]::Round(((Get-ChildItem $Out -Recurse -File | Measure-Object Length -Sum).Sum) / 1MB, 2)

Write-Host ""
Write-Host "=== bundle 就绪 ===" -ForegroundColor Cyan
Write-Host "  wheel 数   : $($whlFiles.Count)"
Write-Host "  wheels 体积: $mb MB"
Write-Host "  bundle 体积: $total MB"
Write-Host "  位置       : $Out"

if ($problems.Count -gt 0) {
    Write-Host ""
    Write-Host "!! 有问题：" -ForegroundColor Red
    $problems | ForEach-Object { Write-Host "   - $_" -ForegroundColor Red }
    exit 1
}

Write-Host ""
Write-Host "✅ 体检通过" -ForegroundColor Green
Write-Host ""
Write-Host "下一步（拷到服务器）："
Write-Host "  1. scp -r $Out user@server:/tmp/idea-bundle"
Write-Host "  2. ssh user@server 'cd /tmp/idea-bundle && tar xzf ... '   # 或者直接 scp 目录"
Write-Host "  3. 在服务器上：sudo ./deploy.sh            # 只安装"
Write-Host "  4. 确认网站能起来后：sudo ./deploy.sh --harden"
Write-Host ""
Write-Host "⚠️ bundle 里有明文密码（config.ini）——传完记得清掉 /tmp 里的副本。"
