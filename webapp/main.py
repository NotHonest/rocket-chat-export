import os
import logging
import tempfile
import zipfile
from datetime import datetime
from pathlib import Path
from typing import List, Optional

import asyncio
import json as json_module

from fastapi import FastAPI, HTTPException, Request, WebSocket, WebSocketDisconnect
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse
from fastapi.staticfiles import StaticFiles
from starlette.background import BackgroundTask
from fastapi.templating import Jinja2Templates
from pydantic import BaseModel, Field, field_validator

from .export_service import export_service
from .export_service import exporter

logging.basicConfig(level=logging.INFO)
logger = logging.getLogger(__name__)
BASE_DIR = Path(__file__).resolve().parent
_TOKENS_FILE = BASE_DIR.parent / '.tokens'


def _read_tokens() -> dict:
    """Read credentials from .tokens file"""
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

exports_path = Path("/app/exports") if Path("/app/exports").exists() else BASE_DIR.parent / "exports"
exports_path.mkdir(parents=True, exist_ok=True)
app.mount("/exports", StaticFiles(directory=str(exports_path)), name="exports")

# i18n JSON files
I18N_DIR = BASE_DIR / "i18n"

@app.get("/i18n/{lang}.json")
async def get_i18n(lang: str):
    """Serve translation files"""
    if lang not in ("en", "ru"):
        raise HTTPException(status_code=404, detail="Language not found")
    path = I18N_DIR / f"{lang}.json"
    if not path.exists():
        raise HTTPException(status_code=404, detail="Translation file not found")
    import json
    with open(path, "r", encoding="utf-8") as f:
        return JSONResponse(content=json.load(f))


def _normalize_url(url: str) -> str:
    """Add https:// if no protocol specified, remove trailing slash"""
    url = url.strip().rstrip("/")
    if url and not url.startswith(("http://", "https://")):
        url = "https://" + url
    return url


class Credentials(BaseModel):
    base_url: str = Field(..., description="Rocket.Chat server URL")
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
    date_from: Optional[str] = Field(None, description="Start date filter (ISO format, e.g. 2024-01-01)")
    date_to: Optional[str] = Field(None, description="End date filter (ISO format, e.g. 2024-12-31)")


class ResumeSkippedRequest(Credentials):
    room_ids: List[str]


@app.get("/", response_class=HTMLResponse)
async def index(request: Request):
    return templates.TemplateResponse(request, "index.html", context={
        "tokens": _read_tokens()
    })


@app.get("/api/load-tokens")
async def load_tokens():
    """Load tokens from .tokens file"""
    tokens = _read_tokens()
    auth_token = tokens.get('auth_token', '')
    # Mask token — show only first/last 4 chars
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
        raise HTTPException(status_code=400, detail="Rocket.Chat credentials not provided")

    rooms = export_service.list_rooms(creds)
    if not rooms:
        raise HTTPException(status_code=404, detail="No rooms found or access denied.")

    # Group rooms by type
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
            display_type = 'Direct Message'
        elif room_type == 'c':
            display_type = 'Public Channel'
        elif room_type == 'p':
            display_type = 'Private Group'
        else:
            display_type = f'Type: {room_type}'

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
        job = export_service.start_job(
            payload.model_dump(),
            payload.room_ids,
            date_from=payload.date_from,
            date_to=payload.date_to
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))
    return {"job_id": job["id"], "status": job["status"], "message": job["message"]}


@app.get("/api/jobs/{job_id}")
async def api_job(job_id: str):
    job = export_service.get_job(job_id)
    if not job:
        raise HTTPException(status_code=404, detail="Job not found.")
    return job


@app.post("/api/jobs/{job_id}/skip")
async def skip_current_room(job_id: str):
    """Skip the current room in export"""
    try:
        result = export_service.skip_current_room(job_id)
        if not result:
            raise HTTPException(status_code=404, detail="Job not found or room cannot be skipped")
        return {"message": "Room skipped. Moving to next..."}
    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e))


@app.get("/api/jobs/{job_id}/download")
async def api_download(job_id: str):
    job = export_service.get_job(job_id)
    if not job:
        raise HTTPException(status_code=404, detail="Job not found.")
    download_path = job.get("download_path")
    if not download_path:
        raise HTTPException(status_code=400, detail="Archive not ready yet.")
    path_obj = Path(download_path)
    if not path_obj.exists():
        raise HTTPException(status_code=404, detail="File not found.")
    return FileResponse(
        path_obj,
        filename=path_obj.name,
        media_type="application/zip"
    )


@app.get("/api/downloads/exports")
async def api_download_exports():
    """Download archive with all exported data"""
    exports_dir = Path("/app/exports") if Path("/app/exports").exists() else BASE_DIR.parent / "exports"

    if not exports_dir.exists() or not any(exports_dir.iterdir()):
        raise HTTPException(status_code=404, detail="No exported data found.")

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
        raise HTTPException(status_code=500, detail=f"Archive creation error: {str(e)}")


@app.get("/api/health")
async def health_check():
    """Health check"""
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
    """Cancel export job"""
    try:
        success = export_service.cancel_job(job_id)
        if success:
            return {"message": "Job cancelled"}
        else:
            raise HTTPException(status_code=404, detail="Job not found")
    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e))


@app.get("/api/skipped")
async def get_skipped_rooms():
    """Get list of skipped rooms"""
    try:
        skipped_rooms = exporter.get_skipped_rooms()
        return {"skipped_rooms": skipped_rooms}
    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e))


@app.post("/api/resume-skipped")
async def resume_skipped_rooms(payload: ResumeSkippedRequest):
    """Resume export of skipped rooms"""
    try:
        skipped_rooms = exporter.get_skipped_rooms()
        selected_skipped = [room for room in skipped_rooms if room["id"] in payload.room_ids]

        if not selected_skipped:
            raise HTTPException(status_code=400, detail="No skipped rooms found with the specified IDs")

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
            "message": f"Resumed export of {len(selected_skipped)} skipped rooms",
            "rooms": [room["name"] for room in selected_skipped]
        }
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))
    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e))


@app.websocket("/ws/jobs/{job_id}")
async def ws_job_progress(websocket: WebSocket, job_id: str):
    """WebSocket endpoint for real-time job progress updates"""
    await websocket.accept()
    last_updated_at = None
    try:
        while True:
            job = export_service.get_job(job_id)
            if not job:
                await websocket.send_json({"error": "Job not found"})
                break

            # Only send if there's a new update
            current_updated_at = job.get("updated_at")
            if current_updated_at != last_updated_at:
                last_updated_at = current_updated_at
                # Remove heavy fields to keep WS messages light
                ws_job = {k: v for k, v in job.items() if k not in ("progress_history",)}
                await websocket.send_json(ws_job)

            if job.get("status") in ("completed", "failed", "cancelled"):
                break

            await asyncio.sleep(0.5)
    except WebSocketDisconnect:
        pass
    except Exception:
        pass
