#!/usr/bin/env bash
# ============================================================================
#  Rocket.Chat Exporter — Мастер установки и запуска
# ============================================================================

set -euo pipefail

# ─── Цвета ───────────────────────────────────────────────────────────────────
RED=$'\033[0;31m'
GREEN=$'\033[0;32m'
YELLOW=$'\033[1;33m'
BLUE=$'\033[0;34m'
CYAN=$'\033[0;36m'
BOLD=$'\033[1m'
DIM=$'\033[2m'
NC=$'\033[0m'

# ─── Переменные ─────────────────────────────────────────────────────────────
SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
EXPORTS_DIR="$SCRIPT_DIR/exports"
REQUIREMENTS_FILE="$SCRIPT_DIR/requirements.txt"

# ─── Вспомогательные функции ────────────────────────────────────────────────
ok()      { printf "  ${GREEN}[OK]${NC}  %s\n" "$*"; }
fail()    { printf "  ${RED}[!!]${NC}  %s\n" "$*"; }
warn()    { printf "  ${YELLOW}[!!]${NC}  %s\n" "$*"; }
info()    { printf "  ${BLUE}[--]${NC}  %s\n" "$*"; }
step()    { printf "  ${DIM}...${NC}   %s\n" "$*"; }

header() {
    echo ""
    echo "  ${CYAN}===========================================================${NC}"
    printf "  ${BOLD} %s${NC}\n" "$*"
    echo "  ${CYAN}===========================================================${NC}"
    echo ""
}

ask_yes_no() {
    local prompt="$1"
    local default="${2:-y}"
    local yn
    if [[ "$default" == "y" ]]; then
        printf "  ${BOLD}%s [Y/n]:${NC} " "$prompt"
        read -r yn
        yn="${yn:-y}"
    else
        printf "  ${BOLD}%s [y/N]:${NC} " "$prompt"
        read -r yn
        yn="${yn:-n}"
    fi
    [[ "$yn" =~ ^[Yy] ]]
}

# ─── Приветствие ─────────────────────────────────────────────────────────────
clear
echo ""
echo "  ${BOLD}Rocket.Chat Exporter${NC} ${DIM}v2.0${NC}"
echo "  ${DIM}Экспорт сообщений, файлов и истории чатов из Rocket.Chat${NC}"
echo ""
echo "  ${DIM}Этот скрипт поможет:${NC}"
echo "    - Проверить, что все зависимости установлены"
echo "    - Подготовить окружение для запуска"
echo "    - Запустить веб-интерфейс для экспорта"
echo ""
echo "  ${DIM}После запуска вы откроете${NC} ${BOLD}http://localhost:8000${NC} ${DIM}в браузере,${NC}"
echo "  ${DIM}введёте токены Rocket.Chat и выберете чаты для экспорта.${NC}"

# ════════════════════════════════════════════════════════════════════════════
# ШАГ 1: Выбор способа запуска
# ════════════════════════════════════════════════════════════════════════════
header "Шаг 1 из 4 -- Способ запуска"

echo "  Как запустить приложение?"
echo ""
echo "    ${BOLD}1)${NC} Docker ${DIM}(рекомендуется)${NC}"
echo "       Всё работает в контейнере. Вам нужен только Docker Desktop."
echo "       Ничего не устанавливается в систему, легко удалить."
echo ""
echo "    ${BOLD}2)${NC} Локально через Python"
echo "       Нужен Python 3.11+ и pip. Создаётся виртуальное окружение"
echo "       (venv) в папке проекта."
echo ""

printf "  ${BOLD}Ваш выбор [1/2]:${NC} "
read -r LAUNCH_MODE
LAUNCH_MODE="${LAUNCH_MODE:-1}"

if [[ "$LAUNCH_MODE" != "1" && "$LAUNCH_MODE" != "2" ]]; then
    fail "Неизвестный вариант. Введите 1 или 2."
    exit 1
fi

# ════════════════════════════════════════════════════════════════════════════
# ШАГ 2: Проверка зависимостей
# ════════════════════════════════════════════════════════════════════════════
header "Шаг 2 из 4 -- Проверка зависимостей"

ERRORS=0
ERROR_HINTS=()

if [[ "$LAUNCH_MODE" == "1" ]]; then
    # ── Docker ──
    step "Ищу Docker..."
    if command -v docker &>/dev/null; then
        DOCKER_VERSION=$(docker --version 2>/dev/null | head -1)
        ok "Docker установлен: $DOCKER_VERSION"
    else
        fail "Docker не установлен!"
        ERRORS=$((ERRORS + 1))
        ERROR_HINTS+=("Установите Docker Desktop: https://docs.docker.com/desktop/install/")
    fi

    step "Проверяю, запущен ли Docker..."
    if docker info &>/dev/null 2>&1; then
        ok "Docker запущен и работает"
    else
        fail "Docker установлен, но не запущен!"
        ERRORS=$((ERRORS + 1))
        ERROR_HINTS+=("Откройте Docker Desktop и дождитесь пока он полностью загрузится")
    fi

    step "Ищу docker compose..."
    if docker compose version &>/dev/null 2>&1; then
        ok "docker compose найден (плагин)"
    elif command -v docker-compose &>/dev/null; then
        ok "docker-compose найден"
    else
        warn "docker compose не найден (не критично, запустим через docker run)"
    fi

else
    # ── Python ──
    step "Ищу Python 3.11+..."
    PYTHON_CMD=""
    for cmd in python3 python; do
        if command -v "$cmd" &>/dev/null; then
            PY_VERSION=$("$cmd" --version 2>&1 | grep -oE '[0-9]+\.[0-9]+')
            PY_MAJOR=$(echo "$PY_VERSION" | cut -d. -f1)
            PY_MINOR=$(echo "$PY_VERSION" | cut -d. -f2)
            if [[ "$PY_MAJOR" -ge 3 && "$PY_MINOR" -ge 11 ]]; then
                PYTHON_CMD="$cmd"
                ok "Python найден: $($cmd --version 2>&1)"
                break
            fi
        fi
    done
    if [[ -z "$PYTHON_CMD" ]]; then
        fail "Python 3.11+ не найден!"
        ERRORS=$((ERRORS + 1))
        if [[ "$(uname)" == "Darwin" ]]; then
            ERROR_HINTS+=("Установите Python: brew install python@3.11")
        else
            ERROR_HINTS+=("Установите Python 3.11+: https://www.python.org/downloads/")
        fi
    fi

    step "Ищу pip..."
    if [[ -n "${PYTHON_CMD:-}" ]] && $PYTHON_CMD -m pip --version &>/dev/null; then
        ok "pip найден"
    else
        warn "pip не найден -- будет создан вместе с виртуальным окружением"
    fi
fi

if [[ "$ERRORS" -gt 0 ]]; then
    echo ""
    echo "  ${RED}${BOLD}Что нужно сделать:${NC}"
    for hint in "${ERROR_HINTS[@]}"; do
        echo "    ${BOLD}->${NC} $hint"
    done
    echo ""
    echo "  После исправления запустите: ${BOLD}./setup.sh${NC}"
    exit 1
fi

echo ""
ok "Все зависимости в порядке!"

# ════════════════════════════════════════════════════════════════════════════
# ШАГ 3: Подготовка окружения
# ════════════════════════════════════════════════════════════════════════════
header "Шаг 3 из 4 -- Подготовка окружения"

mkdir -p "$EXPORTS_DIR"
ok "Папка exports/ готова"

if [[ "$LAUNCH_MODE" == "1" ]]; then
    step "Собираю Docker-образ (при первом запуске ~1-2 мин)..."
    echo ""
    if docker build -t rocketchat-exporter "$SCRIPT_DIR" 2>&1 | tail -5; then
        echo ""
        ok "Docker-образ собран!"
    else
        fail "Ошибка сборки. Проверьте вывод выше."
        exit 1
    fi

else
    VENV_DIR="$SCRIPT_DIR/venv"

    if [[ ! -d "$VENV_DIR" ]]; then
        step "Создаю виртуальное окружение (venv)..."
        $PYTHON_CMD -m venv "$VENV_DIR"
        ok "Виртуальное окружение создано"
    else
        ok "Виртуальное окружение уже есть"
    fi

    # shellcheck disable=SC1091
    source "$VENV_DIR/bin/activate"

    step "Устанавливаю Python-пакеты..."
    pip install --quiet --upgrade pip
    pip install --quiet -r "$REQUIREMENTS_FILE"
    ok "Все пакеты установлены"
fi

# ════════════════════════════════════════════════════════════════════════════
# ШАГ 4: Запуск
# ════════════════════════════════════════════════════════════════════════════
header "Шаг 4 из 4 -- Запуск"

echo "  ${GREEN}${BOLD}Всё готово!${NC}"
echo ""
echo "  ${BOLD}Что произойдёт дальше:${NC}"
echo "    1. Запустится веб-сервер на порту 8000"
echo "    2. Откройте в браузере: ${BOLD}${CYAN}http://localhost:8000${NC}"
echo "    3. В веб-интерфейсе введите URL сервера, User ID и Auth Token"
echo "    4. Выберите чаты и нажмите \"Экспорт\""
echo ""
echo "  ${DIM}Где взять токены: в Rocket.Chat нажмите на аватар -> Мой аккаунт${NC}"
echo "  ${DIM}-> Персональные токены доступа -> Добавить${NC}"
echo ""
echo "  ${DIM}Для остановки сервера нажмите${NC} ${BOLD}Ctrl+C${NC}"
echo ""

if ! ask_yes_no "Запустить?" "y"; then
    echo ""
    info "Запуск отменён. Команды для ручного запуска:"
    if [[ "$LAUNCH_MODE" == "1" ]]; then
        echo ""
        echo "    docker run -p 8000:8000 -v \"\$(pwd)/exports:/app/exports\" rocketchat-exporter"
    else
        echo ""
        echo "    source venv/bin/activate"
        echo "    uvicorn webapp.main:app --reload"
    fi
    echo ""
    exit 0
fi

echo ""
echo "  ${DIM}-----------------------------------------------------------${NC}"
echo ""

if [[ "$LAUNCH_MODE" == "1" ]]; then
    if docker ps -q --filter "name=rocketchat-exporter" 2>/dev/null | grep -q .; then
        step "Останавливаю предыдущий контейнер..."
        docker stop rocketchat-exporter &>/dev/null || true
        docker rm rocketchat-exporter &>/dev/null || true
    fi

    exec docker run \
        --name rocketchat-exporter \
        --rm \
        -p 8000:8000 \
        -v "$EXPORTS_DIR:/app/exports" \
        rocketchat-exporter
else
    cd "$SCRIPT_DIR"
    exec uvicorn webapp.main:app --reload --host 127.0.0.1 --port 8000
fi
