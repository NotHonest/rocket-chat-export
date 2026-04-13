# Rocket.Chat Exporter

Экспорт сообщений, файлов и истории чатов из Rocket.Chat через веб-интерфейс.

## Быстрый старт

Запустите скрипт установки:

```bash
# macOS / Linux
chmod +x setup.sh
./setup.sh

# Windows (PowerShell или cmd)
setup.bat
```

Скрипт проверит зависимости, подготовит окружение и запустит приложение.
После запуска откройте **http://localhost:8000** в браузере.

## Запуск вручную

### Docker (рекомендуется)

```bash
docker build -t rocketchat-exporter .
docker run -p 8000:8000 -v "$(pwd)/exports:/app/exports" rocketchat-exporter
```

Или через docker-compose:

```bash
docker-compose up
```

### Локально (Python 3.11+)

```bash
python3 -m venv venv
source venv/bin/activate
pip install -r requirements.txt
uvicorn webapp.main:app --reload
```

Откройте **http://localhost:8000**.

## Как пользоваться

### 1. Получите токены Rocket.Chat

1. Откройте Rocket.Chat в браузере
2. Нажмите на свой аватар (левый верхний угол)
3. **Мой аккаунт** -> **Персональные токены доступа**
4. Введите имя токена (любое) -> нажмите **Добавить**
5. Скопируйте **User ID** и **Token** (показываются только один раз!)

> **Важно:** токен даёт доступ ко всей вашей переписке. Не передавайте его третьим лицам.

### 2. Введите данные в веб-интерфейсе

В браузере на http://localhost:8000 заполните три поля:
- **Адрес Rocket.Chat** — можно с `https://` или без (например, `your-server.rocket.chat`)
- **User ID** — из шага выше
- **Auth Token** — из шага выше

### 3. Выберите чаты и экспортируйте

1. Нажмите **Сканировать комнаты**
2. Комнаты сгруппированы по типам: личные, публичные, приватные
3. Выберите нужные чаты чекбоксами
4. Нажмите **Экспортировать выбранные**
5. Дождитесь завершения и скачайте архив

Если комната слишком большая — нажмите **Пропустить**. Её можно докачать позже через раздел пропущенных комнат.

### Автозагрузка токенов (опционально)

Чтобы не вводить токены каждый раз, создайте файл `.tokens` в корне проекта:

```
BASE_URL=https://your-server.rocket.chat
USER_ID=ваш_user_id
AUTH_TOKEN=ваш_auth_token
```

Поля в веб-интерфейсе заполнятся автоматически.

## CLI-режим

Экспорт можно запустить без веб-интерфейса:

```bash
# Создайте .tokens (см. выше)
python3 export.py
```

## Структура экспорта

```
exports/
  chats/
    export_room_timestamp/
      export_room_timestamp.json   # Данные в JSON
      export_room_timestamp.html   # HTML-просмотрщик
      files/                       # Вложения и файлы
      avatars/                     # Аватары пользователей
      emoji/                       # Кастомные эмодзи
  index.html                       # Поиск по экспортам
```

## API

| Метод | Endpoint | Описание |
|-------|----------|----------|
| `GET` | `/api/health` | Проверка работоспособности |
| `GET` | `/api/load-tokens` | Загрузка токенов из .tokens |
| `POST` | `/api/rooms` | Список комнат |
| `POST` | `/api/export` | Запуск экспорта |
| `GET` | `/api/jobs/{id}` | Статус задачи |
| `POST` | `/api/jobs/{id}/skip` | Пропустить текущую комнату |
| `DELETE` | `/api/jobs/{id}` | Отменить задачу |
| `GET` | `/api/jobs/{id}/download` | Скачать архив |
| `GET` | `/api/skipped` | Пропущенные комнаты |
| `POST` | `/api/resume-skipped` | Докачать пропущенные |
| `GET` | `/api/downloads/exports` | Скачать все экспорты одним zip |
| `DELETE` | `/api/exports/{name}` | Удалить экспорт |

## Структура проекта

```
webapp/
  main.py              # FastAPI-приложение, роуты и API
  export_service.py    # Сервис управления задачами экспорта
  templates/
    index.html         # Веб-интерфейс
export.py              # Ядро экспорта (работа с API Rocket.Chat)
convert.py             # Конвертация сообщений в HTML
setup.sh               # Скрипт установки и запуска
Dockerfile             # Docker-образ
docker-compose.yml     # Запуск через compose
requirements.txt       # Python-зависимости
```

## Требования

- **Docker** ([скачать](https://docs.docker.com/desktop/)) (рекомендуется) или **Python 3.11+** ([скачать](https://www.python.org/downloads/))
- Rocket.Chat с включённым API
- Персональный токен доступа (Personal Access Token)
