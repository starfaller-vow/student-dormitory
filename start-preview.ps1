param([ValidateRange(1024, 65535)][int] $Port = 8000)
$ErrorActionPreference = 'Stop'
Push-Location $PSScriptRoot
$previousDb = $env:DORM_DB
try {
    $python = Join-Path $PSScriptRoot '.venv\Scripts\python.exe'
    if (-not (Test-Path -LiteralPath $python)) {
        throw '请先创建项目虚拟环境，并安装 requirements.txt。'
    }
    $env:DORM_DB = 'sqlite'
    & $python manage.py migrate --noinput
    if ($LASTEXITCODE -ne 0) { throw '预览数据库迁移失败。' }
    & $python manage.py seed_demo
    if ($LASTEXITCODE -ne 0) { throw '演示数据初始化失败。' }
    & $python manage.py runserver "127.0.0.1:$Port" --noreload
} finally {
    $env:DORM_DB = $previousDb
    Pop-Location
}

