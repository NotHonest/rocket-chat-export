import os
import logging
import tempfile
import zipfile
from datetime import datetime
from pathlib import Path
from typing import List

from fastapi import FastAPI, HTTPException, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, HTMLResponse
from fastapi.staticfiles import StaticFiles
from starlette.background import BackgroundTask
from fastapi.templating import Jinja2Templates
from pydantic import BaseModel, Field, field_validator

from .export_service import export_service
from .export_service import exporter  # модуль export.py, импортированный в export_service

# Настройка логирования
logging.basicConfig(level=logging.INFO)
logger = logging.getLogger(__name__)


# Настройки
BASE_DIR = Path(__file__).resolve().parent
_TOKENS_FILE = BASE_DIR.parent / '.tokens'


def _read_tokens() -> dict:
    """Прочитать credentials из файла .tokens"""
    tokens = {}
    if _TOKENS_FILE.exists():
        try:
            with open(_TOKENS_FILE, 'r', encoding='utf-8') as f:
                for line in f:
                    if '=' in line:
                        key, value = line.strip().split('=', 1)
                        tokens[key.lower()] = value
        except Exception:
            pass
    return tokens


# FastAPI приложение
app = FastAPI(title="Rocket.Chat Exporter", version="2.0.0")
templates = Jinja2Templates(directory=str(BASE_DIR / "templates"))
templates.env.autoescape = True
templates.env.cache = None  # disable template cache to avoid unhashable dict error

app.add_middleware(
    CORSMiddleware,
    allow_origins=["http://localhost:8000", "http://127.0.0.1:8000"],
    allow_methods=["*"],
    allow_headers=["*"],
)

# Монтируем статические файлы экспорта
# В Docker: /app/exports, локально: ./exports рядом с проектом
exports_path = Path("/app/exports") if Path("/app/exports").exists() else BASE_DIR.parent / "exports"
exports_path.mkdir(parents=True, exist_ok=True)
app.mount("/exports", StaticFiles(directory=str(exports_path)), name="exports")


def _normalize_url(url: str) -> str:
    """Добавляет https:// если протокол не указан, убирает trailing slash"""
    url = url.strip().rstrip("/")
    if url and not url.startswith(("http://", "https://")):
        url = "https://" + url
    return url


class Credentials(BaseModel):
    base_url: str = Field(..., description="URL сервера Rocket.Chat")
    user_id: str = Field(..., description="User ID Rocket.Chat")
    auth_token: str = Field(..., description="Auth Token Rocket.Chat")

    @field_validator("base_url")
    @classmethod
    def normalize_base_url(cls, v: str) -> str:
        return _normalize_url(v)


class RoomsRequest(Credentials):
    pass


class ExportRequest(Credentials):
    room_ids: List[str]


class ResumeSkippedRequest(Credentials):
    room_ids: List[str]


@app.get("/", response_class=HTMLResponse)
async def index(request: Request):
    return templates.TemplateResponse(request, "index.html", context={
        "tokens": _read_tokens()
    })


@app.get("/api/load-tokens")
async def load_tokens():
    """Загрузка токенов из файла .tokens"""
    tokens = _read_tokens()
    auth_token = tokens.get('auth_token', '')
    # Маскируем токен — показываем только первые/последние 4 символа
    if len(auth_token) > 12:
        masked_token = auth_token[:4] + '*' * (len(auth_token) - 8) + auth_token[-4:]
    else:
        masked_token = '*' * len(auth_token) if auth_token else ''
    return {
        "base_url": tokens.get('base_url', ''),
        "user_id": tokens.get('user_id', ''),
        "auth_token": auth_token,
        "auth_token_masked": masked_token,
        "has_tokens": bool(auth_token)
    }


@app.post("/api/rooms")
async def api_rooms(payload: RoomsRequest):
    creds = payload.model_dump()
    if not creds.get('base_url') or not creds.get('user_id') or not creds.get('auth_token'):
        tokens = _read_tokens()
        creds['base_url'] = creds.get('base_url') or _normalize_url(tokens.get('base_url', ''))
        creds['user_id'] = creds.get('user_id') or tokens.get('user_id', '')
        creds['auth_token'] = creds.get('auth_token') or tokens.get('auth_token', '')

    if not creds.get('base_url') or not creds.get('user_id') or not creds.get('auth_token'):
        raise HTTPException(status_code=400, detail="Не указаны учетные данные Rocket.Chat")

    rooms = export_service.list_rooms(creds)
    if not rooms:
        raise HTTPException(status_code=404, detail="Комнаты не найдены или доступ запрещён.")

    # Группируем комнаты по типам
    grouped_rooms = {
        'personal': [],
        'public': [],
        'private': [],
        'alerts': []
    }

    regular_rooms = []

    for room in rooms:
        room_type = room.get('t', 'unknown')
        if room_type == 'd':
            display_type = 'Личный чат'
        elif room_type == 'c':
            display_type = 'Публичный канал'
        elif room_type == 'p':
            display_type = 'Приватная группа'
        else:
            display_type = f'Тип: {room_type}'

        room['type'] = display_type
        room['raw_type'] = room_type
        room['has_alert'] = 'alert' in room.get('name', '').lower()

        if room.get('has_alert', False):
            grouped_rooms['alerts'].append(room)
        else:
            if room_type == 'd':
                grouped_rooms['personal'].append(room)
            elif room_type == 'c':
                grouped_rooms['public'].append(room)
            elif room_type == 'p':
                grouped_rooms['private'].append(room)
            else:
                regular_rooms.append(room)

    ordered_rooms = []
    ordered_rooms.extend(grouped_rooms['personal'])
    ordered_rooms.extend(grouped_rooms['public'])
    ordered_rooms.extend(grouped_rooms['private'])
    ordered_rooms.extend(regular_rooms)
    ordered_rooms.extend(grouped_rooms['alerts'])

    return {
        "rooms": ordered_rooms,
        "count": len(ordered_rooms),
        "groups": {
            "personal": len(grouped_rooms['personal']),
            "public": len(grouped_rooms['public']),
            "private": len(grouped_rooms['private']),
            "alerts": len(grouped_rooms['alerts'])
        }
    }


@app.post("/api/export")
async def api_export(payload: ExportRequest):
    try:
        job = export_service.start_job(payload.model_dump(), payload.room_ids)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))
    return {"job_id": job["id"], "status": job["status"], "message": job["message"]}


@app.get("/api/jobs/{job_id}")
async def api_job(job_id: str):
    job = export_service.get_job(job_id)
    if not job:
        raise HTTPException(status_code=404, detail="Задача не найдена.")
    return job


@app.post("/api/jobs/{job_id}/skip")
async def skip_current_room(job_id: str):
    """Пропустить текущую комнату в экспорте"""
    try:
        result = export_service.skip_current_room(job_id)
        if not result:
            raise HTTPException(status_code=404, detail="Задача не найдена или комната не может быть пропущена")
        return {"message": "Комната пропущена. Переход к следующей..."}
    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e))


@app.get("/api/jobs/{job_id}/download")
async def api_download(job_id: str):
    job = export_service.get_job(job_id)
    if not job:
        raise HTTPException(status_code=404, detail="Задача не найдена.")
    download_path = job.get("download_path")
    if not download_path:
        raise HTTPException(status_code=400, detail="Архив ещё не готов.")
    path_obj = Path(download_path)
    if not path_obj.exists():
        raise HTTPException(status_code=404, detail="Файл не найден.")
    return FileResponse(
        path_obj,
        filename=path_obj.name,
        media_type="application/zip"
    )


@app.get("/api/downloads/exports")
async def api_download_exports():
    """Скачать архив со всеми экспортированными данными"""
    exports_dir = Path("/app/exports") if Path("/app/exports").exists() else BASE_DIR.parent / "exports"

    if not exports_dir.exists() or not any(exports_dir.iterdir()):
        raise HTTPException(status_code=404, detail="Нет экспортированных данных.")

    with tempfile.NamedTemporaryFile(suffix='.zip', delete=False) as tmp_file:
        archive_path = tmp_file.name

    try:
        with zipfile.ZipFile(archive_path, "w", compression=zipfile.ZIP_DEFLATED) as bundle:
            for file_path in exports_dir.rglob("*"):
                if file_path.is_file():
                    arcname = file_path.relative_to(exports_dir.parent)
                    bundle.write(file_path, arcname)

        return FileResponse(
            path=archive_path,
            filename="rocketchat_exports.zip",
            media_type="application/zip",
            background=BackgroundTask(os.unlink, archive_path)
        )
    except Exception as e:
        try:
            os.unlink(archive_path)
        except OSError:
            pass
        raise HTTPException(status_code=500, detail=f"Ошибка создания архива: {str(e)}")


@app.get("/api/health")
async def health_check():
    """Проверка здоровья сервиса"""
    return {
        "status": "healthy",
        "timestamp": datetime.utcnow().isoformat(),
        "version": "2.0.0"
    }


@app.delete("/api/exports/{dir_name}")
async def delete_export(dir_name: str):
    """Delete an export directory"""
    success = export_service.delete_export(dir_name)
    if not success:
        raise HTTPException(status_code=404, detail="Export not found or cannot be deleted")
    return {"message": "Export deleted"}


@app.delete("/api/jobs/{job_id}")
async def cancel_job(job_id: str):
    """Отменить задачу экспорта"""
    try:
        success = export_service.cancel_job(job_id)
        if success:
            return {"message": "Задача отменена"}
        else:
            raise HTTPException(status_code=404, detail="Задача не найдена")
    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e))


@app.get("/api/skipped")
async def get_skipped_rooms():
    """Получить список пропущенных комнат"""
    try:
        skipped_rooms = exporter.get_skipped_rooms()
        return {"skipped_rooms": skipped_rooms}
    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e))


@app.post("/api/resume-skipped")
async def resume_skipped_rooms(payload: ResumeSkippedRequest):
    """Возобновить экспорт пропущенных комнат"""
    try:
        skipped_rooms = exporter.get_skipped_rooms()
        selected_skipped = [room for room in skipped_rooms if room["id"] in payload.room_ids]

        if not selected_skipped:
            raise HTTPException(status_code=400, detail="Не найдено пропущенных комнат с указанными ID")

        room_credentials = {
            "base_url": payload.base_url,
            "user_id": payload.user_id,
            "auth_token": payload.auth_token,
        }
        room_ids = [room["id"] for room in selected_skipped]

        job = export_service.start_job(room_credentials, room_ids)

        for room in selected_skipped:
            exporter.remove_skipped_room(room["id"])

        return {
            "job_id": job["id"],
            "message": f"Возобновлен экспорт {len(selected_skipped)} пропущенных комнат",
            "rooms": [room["name"] for room in selected_skipped]
        }
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))
    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e))
