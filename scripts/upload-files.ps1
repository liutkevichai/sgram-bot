<#
upload-files.ps1 — отправить папку files/ (PDF и catalog.toml) с компьютера на сервер целиком.

Запуск (PowerShell, из папки проекта):
    powershell -ExecutionPolicy Bypass -File scripts\upload-files.ps1

Что делает по шагам:
  1. Проверяет каталог на компьютере (если есть .venv): ошибки в catalog.toml, ненайденные PDF.
     Если есть ошибки — ничего не отправляет.
  2. Копирует files/ на сервер во временную папку files.new (старые файлы пока работают).
  3. Меняет папки местами: files -> files.bak (прошлая версия), files.new -> files.
     Итог: на сервере ровно то, что на компьютере; удалённые у вас файлы исчезают и там.
  4. Перезапускает бота и ждёт в логе строку «запущен». Если бот не запустился —
     возвращает прошлую версию папки и снова запускает бота.

Адрес сервера берётся из строки DEPLOY_SERVER=пользователь@IP в .env на компьютере
или из параметра:  ... upload-files.ps1 -Server root@1.2.3.4
#>

param(
    # Куда подключаться по SSH, например root@1.2.3.4. Пусто — берётся DEPLOY_SERVER из .env.
    [string]$Server = ""
)

# Любая ошибка PowerShell останавливает скрипт, а не идёт дальше вслепую.
$ErrorActionPreference = "Stop"
# Сервер отвечает в UTF-8: без этого русские буквы из его вывода превратятся в «кракозябры».
[Console]::OutputEncoding = [Text.Encoding]::UTF8

# Папка проекта на сервере.
$RemoteDir = "~/sgram-bot"

function Write-Step($text) { Write-Host ""; Write-Host "==> $text" -ForegroundColor White }
function Write-Ok($text) { Write-Host "✔ $text" -ForegroundColor Green }
function Stop-WithError($text) { Write-Host "✘ $text" -ForegroundColor Red; exit 1 }

# Скрипт может быть запущен из любой папки: переходим в папку проекта (на уровень выше scripts\).
$Project = Split-Path -Parent $PSScriptRoot
Set-Location $Project

# ---------------------------------------------------------------------------------------------
# Адрес сервера
# ---------------------------------------------------------------------------------------------

if (-not $Server -and (Test-Path .env)) {
    $line = Get-Content .env -Encoding UTF8 | Where-Object { $_ -match '^DEPLOY_SERVER=' } | Select-Object -First 1
    if ($line) { $Server = ($line -split '=', 2)[1].Trim() }
}
if (-not $Server) {
    Stop-WithError "Не указан сервер. Допишите в .env строку DEPLOY_SERVER=root@IP-сервера или запустите с -Server root@IP-сервера"
}

# ---------------------------------------------------------------------------------------------
# 1. Проверка папки и каталога на компьютере
# ---------------------------------------------------------------------------------------------

Write-Step "Проверяю files\ на компьютере"

if (-not (Test-Path files\catalog.toml)) { Stop-WithError "Нет файла files\catalog.toml" }
$all = Get-ChildItem files -Recurse -File
$sizeMb = [math]::Round(($all | Measure-Object Length -Sum).Sum / 1MB)
Write-Ok "Файлов: $($all.Count), всего $sizeMb МБ"

# Каталог проверяется тем же кодом, что и в боте: так ошибка найдётся до отправки, а не на сервере.
$python = Join-Path $Project ".venv\Scripts\python.exe"
if (Test-Path $python) {
    $check = @'
import logging
import sys
from pathlib import Path

from bot.services.catalog import CatalogError, load_catalog

errors = []


class Collect(logging.Handler):
    def emit(self, record):
        errors.append(record)


logging.basicConfig(level=logging.WARNING, format="  %(message)s")
logging.getLogger().addHandler(Collect(logging.ERROR))
try:
    catalog = load_catalog(Path("files"))
except CatalogError as e:
    print(f"  {e}")
    sys.exit(1)
print(f"  гайдов — {len(catalog.guides)}, инструкций — {len(catalog.instructions)}")
sys.exit(1 if errors else 0)
'@
    # Проверка пишется во временный файл (без BOM) и запускается из папки проекта.
    $tmp = Join-Path $env:TEMP "sgram-check-catalog.py"
    [IO.File]::WriteAllText($tmp, $check, (New-Object Text.UTF8Encoding $false))
    $env:PYTHONPATH = $Project
    $env:PYTHONIOENCODING = "utf-8"
    & $python $tmp
    $code = $LASTEXITCODE
    Remove-Item $tmp
    if ($code -ne 0) { Stop-WithError "В каталоге есть ошибки (см. выше). Исправьте files\catalog.toml или файлы и запустите снова" }
    Write-Ok "Каталог в порядке"
} else {
    Write-Host "⚠ Нет .venv — каталог проверит сам бот после перезапуска" -ForegroundColor Yellow
}

# ---------------------------------------------------------------------------------------------
# 2. Копирование на сервер во временную папку
# ---------------------------------------------------------------------------------------------

Write-Step "Копирую files\ на сервер $Server (около $sizeMb МБ, это может занять несколько минут)"

ssh $Server "rm -rf $RemoteDir/files.new"
if ($LASTEXITCODE -ne 0) { Stop-WithError "Не удалось подключиться к серверу $Server" }

# -r — папка целиком; -p — сохранить дату изменения файлов. По размеру и дате бот понимает,
# что PDF не менялся, и не загружает его в Telegram заново.
scp -r -p .\files "${Server}:$RemoteDir/files.new"
if ($LASTEXITCODE -ne 0) { Stop-WithError "Копирование прервалось. На сервере ничего не изменилось — запустите скрипт снова" }
Write-Ok "Файлы скопированы"

# ---------------------------------------------------------------------------------------------
# 3–4. Замена папки и перезапуск бота (выполняется на сервере)
# ---------------------------------------------------------------------------------------------

Write-Step "Заменяю папку files на сервере и перезапускаю бота"

$remote = @'
set -euo pipefail
cd REMOTE_DIR
[[ -f files.new/catalog.toml ]] || { echo "✘ На сервер не попал catalog.toml"; exit 1; }

# Прошлая версия остаётся в files.bak до следующей отправки.
rm -rf files.bak
mv files files.bak
mv files.new files

wait_start() {
    local since=$1
    docker compose restart >/dev/null
    for ((i = 0; i < 60; i++)); do
        [[ -n "$(docker compose ps -q --status running)" ]] || return 1
        logs=$(docker compose logs --since "$since" 2>&1 || true)
        [[ "$logs" == *"запущен (long polling)"* ]] && return 0
        sleep 1
    done
    return 1
}

since=$(date -u +%Y-%m-%dT%H:%M:%SZ)
if wait_start "$since"; then
    echo "Последние строки лога:"
    docker compose logs --since "$since" --tail 15
    exit 0
fi

echo "Лог:"
docker compose logs --since "$since" --tail 30
echo "Бот не запустился с новыми файлами — возвращаю прошлую версию папки"
rm -rf files.failed
mv files files.failed
mv files.bak files
since=$(date -u +%Y-%m-%dT%H:%M:%SZ)
if wait_start "$since"; then
    echo "Бот запущен с прошлыми файлами. Новые сохранены на сервере в files.failed"
else
    echo "Бот не запустился и с прошлыми файлами: docker compose logs --tail 100"
fi
exit 2
'@
$remote = $remote.Replace("REMOTE_DIR", $RemoteDir) -replace "`r", ""
# Команды передаются в base64: так PowerShell не портит кавычки, переводы строк и русские буквы.
$b64 = [Convert]::ToBase64String([Text.Encoding]::UTF8.GetBytes($remote))
ssh $Server "echo $b64 | base64 -d | bash"
$code = $LASTEXITCODE

Write-Host ""
if ($code -eq 0) {
    Write-Ok "Готово: files на сервере совпадает с компьютером, бот работает"
    Write-Host "Проверьте в Telegram, что новые гайды/инструкции открываются."
} elseif ($code -eq 2) {
    Stop-WithError "Бот не запустился с новыми файлами, на сервере возвращена прошлая версия (см. лог выше)"
} else {
    Stop-WithError "Ошибка на сервере (см. выше)"
}
