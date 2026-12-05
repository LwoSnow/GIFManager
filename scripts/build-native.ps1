# Build the native Rust image pipeline on Windows.
#
# Usage:
#   .\scripts\build-native.ps1              # release build
#   .\scripts\build-native.ps1 -Debug       # debug build
#   .\scripts\build-native.ps1 -Install     # also copy into resources\
#
# WHY IT IS OPTIONAL: `gifmanager.frontend.qt.images` loads this library through
# `ctypes` and returns None when it is absent, so GIF playback and thumbnails fall
# back to the bundled C decoder / QImage. Building it only enables the faster path.
#
# 在 Windows 上构建原生 Rust 图像管线。
#
# 用法：
#   .\scripts\build-native.ps1              # release 构建
#   .\scripts\build-native.ps1 -Debug       # debug 构建
#   .\scripts\build-native.ps1 -Install     # 同时复制进 resources\
#
# 为什么是可选的：`gifmanager.frontend.qt.images` 经 `ctypes` 加载本库，缺失时返回
# None，GIF 播放与缩略图回退到随包的 C 解码器 / QImage。构建它只是启用更快的路径。
param(
    [switch]$Debug,
    [switch]$Install,
    [string]$Target = ""
)

$ErrorActionPreference = "Stop"

$scriptDir = Split-Path -Parent $MyInvocation.MyCommand.Path
$root = Split-Path -Parent $scriptDir
$crate = Join-Path $root "native"
$resources = Join-Path $root "resources"

if (-not (Get-Command cargo -ErrorAction SilentlyContinue)) {
    Write-Error "cargo was not found on PATH. Install Rust from https://rustup.rs . The application runs without this library; building it only enables the faster image path."
    exit 1
}

$profile = if ($Debug) { "debug" } else { "release" }
$arguments = @("build")
if (-not $Debug) { $arguments += "--release" }
if ($Target -ne "") { $arguments += @("--target", $Target) }

Write-Host "native pipeline build / 原生管线构建"
Write-Host "  crate   : $crate"
Write-Host "  profile : $profile"
cargo --version

Push-Location $crate
try {
    & cargo @arguments
    if ($LASTEXITCODE -ne 0) { throw "cargo build failed with $LASTEXITCODE" }
} finally {
    Pop-Location
}

$outputDir = if ($Target -ne "") {
    Join-Path $crate "target\$Target\$profile"
} else {
    Join-Path $crate "target\$profile"
}

$artifact = $null
foreach ($name in @("gifmanager_native.dll", "libgifmanager_native.so",
                    "libgifmanager_native.dylib")) {
    $candidate = Join-Path $outputDir $name
    if (Test-Path $candidate) {
        $artifact = $candidate
        break
    }
}
if ($null -eq $artifact) {
    Write-Error "no library found in $outputDir"
    exit 1
}

$size = (Get-Item $artifact).Length
Write-Host ""
Write-Host "built / 已构建: $artifact ($size bytes)"

if ($Install) {
    New-Item -ItemType Directory -Force -Path $resources | Out-Null
    Copy-Item -Force $artifact $resources
    Write-Host "installed / 已安装到: $resources\$(Split-Path -Leaf $artifact)"
} else {
    Write-Host ""
    Write-Host "The development build is picked up automatically from" `
        "native/target/$profile/ - no copy step needed."
}

Write-Host ""
Write-Host "verify / 验证:"
Write-Host "  python -c `"from gifmanager.frontend.qt import images; print(images.describe())`""
Write-Host "  python tests/smoke_native.py"
