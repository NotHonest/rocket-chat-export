@echo off
chcp 65001 >nul 2>&1
setlocal enabledelayedexpansion

:: ============================================================================
::  Rocket.Chat Exporter — Мастер установки и запуска (Windows)
:: ============================================================================

set "SCRIPT_DIR=%~dp0"
set "SCRIPT_DIR=%SCRIPT_DIR:~0,-1%"
set "EXPORTS_DIR=%SCRIPT_DIR%\exports"
set "VENV_DIR=%SCRIPT_DIR%\venv"
set "REQUIREMENTS_FILE=%SCRIPT_DIR%\requirements.txt"
set "ERRORS=0"

cls
echo.
echo   Rocket.Chat Exporter v2.0
echo   Экспорт сообщений, файлов и истории чатов из Rocket.Chat
echo.
echo   Этот скрипт поможет:
echo     - Проверить, что все зависимости установлены
echo     - Подготовить окружение для запуска
echo     - Запустить веб-интерфейс для экспорта
echo.
echo   После запуска вы откроете http://localhost:8000 в браузере,
echo   введёте токены Rocket.Chat и выберете чаты для экспорта.

:: ════════════════════════════════════════════════════════════════════════════
:: ШАГ 1: Выбор способа запуска
:: ════════════════════════════════════════════════════════════════════════════
echo.
echo   ===========================================================
echo    Шаг 1 из 4 -- Способ запуска
echo   ===========================================================
echo.
echo   Как запустить приложение?
echo.
echo     1) Docker (рекомендуется)
echo        Всё работает в контейнере. Вам нужен только Docker Desktop.
echo        Ничего не устанавливается в систему, легко удалить.
echo.
echo     2) Локально через Python
echo        Нужен Python 3.11+ и pip. Создаётся виртуальное окружение
echo        (venv) в папке проекта.
echo.

set /p "LAUNCH_MODE=  Ваш выбор [1/2]: "
if "%LAUNCH_MODE%"=="" set "LAUNCH_MODE=1"

if "%LAUNCH_MODE%"=="1" goto :check_docker
if "%LAUNCH_MODE%"=="2" goto :check_python
echo   [!!] Неизвестный вариант. Введите 1 или 2.
exit /b 1

:: ════════════════════════════════════════════════════════════════════════════
:: ШАГ 2: Проверка зависимостей
:: ════════════════════════════════════════════════════════════════════════════
:check_docker
echo.
echo   ===========================================================
echo    Шаг 2 из 4 -- Проверка зависимостей
echo   ===========================================================
echo.

echo   ...   Ищу Docker...
where docker >nul 2>&1
if errorlevel 1 (
    echo   [!!]  Docker не установлен!
    set /a ERRORS+=1
    echo.
    echo   Что нужно сделать:
    echo     -^> Скачайте и установите Docker Desktop:
    echo        https://docs.docker.com/desktop/install/windows-install/
    echo     -^> После установки перезагрузите компьютер
    echo     -^> Запустите Docker Desktop и дождитесь полной загрузки
    echo.
    echo   После исправления запустите: setup.bat
    exit /b 1
)
for /f "tokens=*" %%v in ('docker --version 2^>nul') do set "DOCKER_VER=%%v"
echo   [OK]  Docker установлен: %DOCKER_VER%

echo   ...   Проверяю, запущен ли Docker...
docker info >nul 2>&1
if errorlevel 1 (
    echo   [!!]  Docker установлен, но не запущен!
    set /a ERRORS+=1
    echo.
    echo   Что нужно сделать:
    echo     -^> Откройте Docker Desktop из меню Пуск
    echo     -^> Дождитесь, пока иконка Docker в трее перестанет анимироваться
    echo     -^> Это может занять 1-2 минуты
    echo.
    echo   После запуска Docker выполните: setup.bat
    exit /b 1
)
echo   [OK]  Docker запущен и работает

echo   ...   Ищу docker compose...
docker compose version >nul 2>&1
if errorlevel 1 (
    echo   [--]  docker compose не найден (не критично, запустим через docker run)
) else (
    echo   [OK]  docker compose найден
)

echo.
echo   [OK]  Все зависимости в порядке!
goto :prepare_docker

:check_python
echo.
echo   ===========================================================
echo    Шаг 2 из 4 -- Проверка зависимостей
echo   ===========================================================
echo.

echo   ...   Ищу Python 3.11+...
set "PYTHON_CMD="

:: Пробуем python
where python >nul 2>&1
if not errorlevel 1 (
    for /f "tokens=2 delims= " %%v in ('python --version 2^>^&1') do set "PY_FULL_VER=%%v"
    for /f "tokens=1,2 delims=." %%a in ("!PY_FULL_VER!") do (
        if %%a GEQ 3 if %%b GEQ 11 (
            set "PYTHON_CMD=python"
            echo   [OK]  Python найден: Python !PY_FULL_VER!
        )
    )
)

:: Пробуем python3 если python не подошёл
if "!PYTHON_CMD!"=="" (
    where python3 >nul 2>&1
    if not errorlevel 1 (
        for /f "tokens=2 delims= " %%v in ('python3 --version 2^>^&1') do set "PY_FULL_VER=%%v"
        for /f "tokens=1,2 delims=." %%a in ("!PY_FULL_VER!") do (
            if %%a GEQ 3 if %%b GEQ 11 (
                set "PYTHON_CMD=python3"
                echo   [OK]  Python найден: Python !PY_FULL_VER!
            )
        )
    )
)

:: Пробуем py launcher (Windows-специфичный)
if "!PYTHON_CMD!"=="" (
    where py >nul 2>&1
    if not errorlevel 1 (
        for /f "tokens=2 delims= " %%v in ('py --version 2^>^&1') do set "PY_FULL_VER=%%v"
        for /f "tokens=1,2 delims=." %%a in ("!PY_FULL_VER!") do (
            if %%a GEQ 3 if %%b GEQ 11 (
                set "PYTHON_CMD=py"
                echo   [OK]  Python найден: Python !PY_FULL_VER!
            )
        )
    )
)

if "!PYTHON_CMD!"=="" (
    echo   [!!]  Python 3.11+ не найден!
    echo.
    echo   Что нужно сделать:
    echo     -^> Скачайте Python 3.11+: https://www.python.org/downloads/
    echo     -^> При установке ОБЯЗАТЕЛЬНО поставьте галочку "Add Python to PATH"
    echo     -^> После установки ЗАКРОЙТЕ и ОТКРОЙТЕ терминал заново
    echo.
    echo   После установки запустите: setup.bat
    exit /b 1
)

echo   ...   Ищу pip...
!PYTHON_CMD! -m pip --version >nul 2>&1
if errorlevel 1 (
    echo   [--]  pip не найден -- будет создан вместе с виртуальным окружением
) else (
    echo   [OK]  pip найден
)

echo.
echo   [OK]  Все зависимости в порядке!
goto :prepare_python

:: ════════════════════════════════════════════════════════════════════════════
:: ШАГ 3: Подготовка окружения
:: ════════════════════════════════════════════════════════════════════════════
:prepare_docker
echo.
echo   ===========================================================
echo    Шаг 3 из 4 -- Подготовка окружения
echo   ===========================================================
echo.

if not exist "%EXPORTS_DIR%" mkdir "%EXPORTS_DIR%"
echo   [OK]  Папка exports\ готова

echo   ...   Собираю Docker-образ (при первом запуске ~1-2 мин)...
echo.
docker build -t rocketchat-exporter "%SCRIPT_DIR%"
if errorlevel 1 (
    echo.
    echo   [!!]  Ошибка сборки. Проверьте вывод выше.
    exit /b 1
)
echo.
echo   [OK]  Docker-образ собран!
goto :launch_docker

:prepare_python
echo.
echo   ===========================================================
echo    Шаг 3 из 4 -- Подготовка окружения
echo   ===========================================================
echo.

if not exist "%EXPORTS_DIR%" mkdir "%EXPORTS_DIR%"
echo   [OK]  Папка exports\ готова

if not exist "%VENV_DIR%" (
    echo   ...   Создаю виртуальное окружение (venv)...
    !PYTHON_CMD! -m venv "%VENV_DIR%"
    echo   [OK]  Виртуальное окружение создано
) else (
    echo   [OK]  Виртуальное окружение уже есть
)

echo   ...   Устанавливаю Python-пакеты...
call "%VENV_DIR%\Scripts\activate.bat"
pip install --quiet --upgrade pip
pip install --quiet -r "%REQUIREMENTS_FILE%"
echo   [OK]  Все пакеты установлены
goto :launch_python

:: ════════════════════════════════════════════════════════════════════════════
:: ШАГ 4: Запуск
:: ════════════════════════════════════════════════════════════════════════════
:launch_docker
echo.
echo   ===========================================================
echo    Шаг 4 из 4 -- Запуск
echo   ===========================================================
echo.
echo   Всё готово!
echo.
echo   Что произойдёт дальше:
echo     1. Запустится веб-сервер на порту 8000
echo     2. Откройте в браузере: http://localhost:8000
echo     3. В веб-интерфейсе введите URL сервера, User ID и Auth Token
echo     4. Выберите чаты и нажмите "Экспорт"
echo.
echo   Где взять токены: в Rocket.Chat нажмите на аватар -^> Мой аккаунт
echo   -^> Персональные токены доступа -^> Добавить
echo.
echo   Для остановки сервера нажмите Ctrl+C
echo.

set /p "CONFIRM=  Запустить? [Y/n]: "
if /i "%CONFIRM%"=="n" (
    echo.
    echo   [--]  Запуск отменён. Команда для ручного запуска:
    echo.
    echo     docker run -p 8000:8000 -v "%cd%\exports:/app/exports" rocketchat-exporter
    echo.
    exit /b 0
)

echo.
echo   -----------------------------------------------------------
echo.

:: Остановить предыдущий контейнер если запущен
docker ps -q --filter "name=rocketchat-exporter" 2>nul | findstr . >nul 2>&1
if not errorlevel 1 (
    echo   ...   Останавливаю предыдущий контейнер...
    docker stop rocketchat-exporter >nul 2>&1
    docker rm rocketchat-exporter >nul 2>&1
)

docker run --name rocketchat-exporter --rm -p 8000:8000 -v "%EXPORTS_DIR%:/app/exports" rocketchat-exporter
goto :eof

:launch_python
echo.
echo   ===========================================================
echo    Шаг 4 из 4 -- Запуск
echo   ===========================================================
echo.
echo   Всё готово!
echo.
echo   Что произойдёт дальше:
echo     1. Запустится веб-сервер на порту 8000
echo     2. Откройте в браузере: http://localhost:8000
echo     3. В веб-интерфейсе введите URL сервера, User ID и Auth Token
echo     4. Выберите чаты и нажмите "Экспорт"
echo.
echo   Где взять токены: в Rocket.Chat нажмите на аватар -^> Мой аккаунт
echo   -^> Персональные токены доступа -^> Добавить
echo.
echo   Для остановки сервера нажмите Ctrl+C
echo.

set /p "CONFIRM=  Запустить? [Y/n]: "
if /i "%CONFIRM%"=="n" (
    echo.
    echo   [--]  Запуск отменён. Команды для ручного запуска:
    echo.
    echo     venv\Scripts\activate.bat
    echo     uvicorn webapp.main:app --reload
    echo.
    exit /b 0
)

echo.
echo   -----------------------------------------------------------
echo.

cd /d "%SCRIPT_DIR%"
call "%VENV_DIR%\Scripts\uvicorn.exe" webapp.main:app --reload --host 127.0.0.1 --port 8000
