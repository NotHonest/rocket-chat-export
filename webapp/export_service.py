import json
import logging
import threading
import time
import uuid
import zipfile
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime
from pathlib import Path
from typing import Dict, List, Optional

import requests
import export as exporter

# Logging configuration
logging.basicConfig(
    level=logging.INFO,
    format='%(asctime)s - %(name)s - %(levelname)s - %(message)s'
)
logger = logging.getLogger(__name__)


# Storage for skipped rooms info per job
_skipped_rooms = {}


def _safe_room_id(room: Dict) -> Optional[str]:
    """Get room identifier regardless of its type"""
    return room.get("_id") or room.get("rid") or room.get("name")


_STATS_CACHE_TTL = 60  # seconds


class ExportService:
    """Manages Rocket.Chat web export"""

    def __init__(self):
        self._jobs: Dict[str, Dict] = {}
        self._lock = threading.Lock()
        self._client_lock = threading.Lock()
        self._executor = ThreadPoolExecutor(max_workers=1)
        self._skip_signals: Dict[str, threading.Event] = {}  # job_id -> skip_event
        self._cancel_signals: Dict[str, threading.Event] = {}  # job_id -> cancel_event
        self._stats_cache: Optional[Dict] = None
        self._stats_cache_time: float = 0

    def list_rooms(self, credentials: Dict[str, str]) -> List[Dict]:
        logger.info(f"Requesting room list for user {credentials.get('user_id', 'unknown')[:8]}...")

        try:
            # Validate credentials
            if not credentials.get("base_url"):
                raise ValueError("Rocket.Chat URL is not specified")
            if not credentials.get("user_id"):
                raise ValueError("User ID is not specified")
            if not credentials.get("auth_token"):
                raise ValueError("Auth Token is not specified")

            with self._client_lock:
                exporter.configure_tokens(
                    credentials["base_url"],
                    credentials["user_id"],
                    credentials["auth_token"]
                )
                rooms = exporter.get_subscriptions() or []

            if not rooms:
                logger.warning("Received empty room list")
                raise ValueError("Failed to retrieve room list. Please check your credentials.")

            # Fetch room stats in bulk (msgs count etc.)
            try:
                rooms_stats = exporter.get_rooms_stats()
            except Exception as e:
                logger.warning(f"Failed to fetch room stats: {e}")
                rooms_stats = {}

            simplified = []
            for room in rooms:
                room_id = _safe_room_id(room)
                if not room_id:
                    continue
                rid = room.get("rid") or room.get("_id")
                room_stat = rooms_stats.get(rid, {})
                simplified.append({
                    "id": room_id,
                    "name": room.get("fname") or room.get("name") or room_id,
                    "type": exporter.ROOM_TYPE_NAMES.get(room.get("t"), room.get("t", "?")),
                    "t": room.get("t"),
                    "updated_at": room.get("_updatedAt"),
                    "unread": room.get("unread", 0),
                    "msgs": room_stat.get("msgs", 0),
                    "usersCount": room_stat.get("usersCount", 0),
                    "raw": room
                })

            logger.info(f"Found {len(simplified)} rooms for export")
            return simplified

        except requests.exceptions.RequestException as e:
            logger.error(f"Connection error to Rocket.Chat: {str(e)}")
            raise ValueError(f"Connection error to Rocket.Chat: {str(e)}")
        except Exception as e:
            logger.error(f"Error retrieving room list: {str(e)}")
            if "Invalid token" in str(e) or "unauthorized" in str(e).lower():
                raise ValueError("Invalid credentials. Please check your User ID and Auth Token.")
            elif "timeout" in str(e).lower():
                raise ValueError("Rocket.Chat server response timed out.")
            else:
                raise ValueError(f"Error retrieving room list: {str(e)}")

    def skip_current_room(self, job_id: str) -> bool:
        """Skip the current room in the export"""
        with self._lock:
            if job_id in self._skip_signals:
                self._skip_signals[job_id].set()
                return True
        return False

    def start_job(self, credentials: Dict[str, str], room_ids: List[str],
                  date_from: Optional[str] = None, date_to: Optional[str] = None) -> Dict:
        if not room_ids:
            raise ValueError("No rooms selected for export.")

        self._cleanup_old_jobs()
        job_id = str(uuid.uuid4())
        logger.info(f"Creating export job {job_id} for {len(room_ids)} rooms")

        skip_event = threading.Event()
        cancel_event = threading.Event()
        job_state = {
            "id": job_id,
            "status": "queued",
            "message": "Waiting for export to start...",
            "rooms": [],
            "skipped_rooms": [],
            "download_path": None,
            "started_at": datetime.utcnow().isoformat() + "Z",
            "current_room": None,
            "can_skip": False
        }

        with self._lock:
            self._jobs[job_id] = job_state
            self._skip_signals[job_id] = skip_event
            self._cancel_signals[job_id] = cancel_event

        self._executor.submit(self._run_job, job_id, credentials, room_ids, skip_event, cancel_event,
                              date_from=date_from, date_to=date_to)
        logger.info(f"Job {job_id} submitted to execution queue")
        return job_state

    def get_job(self, job_id: str) -> Optional[Dict]:
        with self._lock:
            job = self._jobs.get(job_id)
            if job:
                job_copy = dict(job)
                return job_copy
            return None

    def _cleanup_old_jobs(self):
        """Remove finished jobs older than 1 hour to prevent memory leak"""
        now = datetime.utcnow()
        with self._lock:
            to_remove = []
            for jid, job in self._jobs.items():
                if job.get("status") in ("completed", "failed", "cancelled"):
                    finished = job.get("finished_at")
                    if finished:
                        try:
                            dt = datetime.fromisoformat(finished.replace("Z", "+00:00")).replace(tzinfo=None)
                            if (now - dt).total_seconds() > 3600:
                                to_remove.append(jid)
                        except Exception:
                            pass
            for jid in to_remove:
                self._jobs.pop(jid, None)
                self._skip_signals.pop(jid, None)
                self._cancel_signals.pop(jid, None)

    def _is_cancelled(self, job_id: str, cancel_event: threading.Event) -> bool:
        """Check if the job has been cancelled"""
        return cancel_event.is_set()

    def _run_job(self, job_id: str, credentials: Dict[str, str], room_ids: List[str],
                 skip_event: threading.Event, cancel_event: threading.Event,
                 date_from: Optional[str] = None, date_to: Optional[str] = None):
        try:
            self._update_job(job_id, status="running", message="Loading room list...")

            with self._client_lock:
                exporter.configure_tokens(
                    credentials["base_url"],
                    credentials["user_id"],
                    credentials["auth_token"]
                )
                rooms = exporter.get_subscriptions() or []

            rooms_map = {_safe_room_id(room): room for room in rooms}
            selected_rooms = [rooms_map[rid] for rid in room_ids if rid in rooms_map]

            if not selected_rooms:
                raise RuntimeError("Selected rooms not found or not accessible.")

            export_dirs = []
            room_results = []
            completed_rooms = 0

            # Initialize overall progress
            progress = {
                "current": 0,
                "total": len(selected_rooms),
                "current_room": None,
                "percentage": 0
            }

            for idx, room in enumerate(selected_rooms, 1):
                if self._is_cancelled(job_id, cancel_event):
                    self._update_job(
                        job_id, status="cancelled",
                        message=f"Export cancelled after {completed_rooms} of {len(selected_rooms)} rooms.",
                        finished_at=datetime.utcnow().isoformat() + "Z"
                    )
                    return

                room_name = room.get("name") or room.get("fname") or room.get("_id")

                # Update current room in progress
                progress["current_room"] = room_name
                progress["status_detail"] = f"Preparing export of room '{room_name}'..."

                # Update status
                self._update_job(
                    job_id,
                    message=f"Exporting room '{room_name}'",
                    rooms=room_results,
                    progress=progress
                )

                # Detailed message about current room
                detailed_progress = progress.copy()
                detailed_progress["current_room"] = room_name
                detailed_progress["status_detail"] = "Loading messages..."
                self._update_job(
                    job_id,
                    progress=detailed_progress
                )

                # Set current room and skip availability
                self._update_job(
                    job_id,
                    current_room={"id": room.get("_id") or room.get("rid"), "name": room_name},
                    can_skip=True
                )

                def update_status_callback(status_detail):
                    if cancel_event.is_set():
                        raise Exception("JOB_CANCELLED")
                    # Skip signal is checked inside _export_room via skip_event directly

                    detailed_progress = progress.copy()
                    detailed_progress["current_room"] = room_name
                    detailed_progress["status_detail"] = status_detail
                    self._update_job(job_id, progress=detailed_progress)

                try:
                    result = self._export_room(room, update_status_callback, job_id, skip_event,
                                               date_from=date_from, date_to=date_to)
                except Exception as e:
                    if str(e) == "JOB_CANCELLED":
                        self._update_job(
                            job_id, status="cancelled",
                            message=f"Export cancelled during processing of '{room_name}'.",
                            finished_at=datetime.utcnow().isoformat() + "Z"
                        )
                        return
                    else:
                        # Actual export error
                        logger.error(f"Error exporting room {room_name}: {e}")
                        with self._lock:
                            if job_id in self._jobs:
                                self._jobs[job_id]["skipped_rooms"].append({
                                    "id": room.get("_id") or room.get("rid"),
                                    "name": room_name,
                                    "skipped_at": datetime.now().isoformat(),
                                    "error": str(e)
                                })
                        continue

                # Room was skipped — data saved as partial inside _export_room
                if result.get("partial"):
                    skip_event.clear()  # Reset for next room

                    room_id = room.get("_id") or room.get("rid")
                    with self._lock:
                        if job_id in self._jobs:
                            self._jobs[job_id]["skipped_rooms"].append({
                                "id": room_id,
                                "name": room_name,
                                "skipped_at": datetime.now().isoformat(),
                                "messages_saved": result.get("messages", 0)
                            })

                    # Save to persistent skipped rooms list
                    try:
                        exporter.save_skipped_room(room_id, room_name, credentials)
                    except Exception as save_e:
                        logger.warning(f"Failed to save skipped room {room_name}: {save_e}")

                    self._update_job(
                        job_id,
                        message=f"Room '{room_name}' skipped ({result.get('messages', 0)} messages saved). Continuing...",
                        progress={
                            "status_detail": f"Room '{room_name}' skipped — {result.get('messages', 0)} messages saved"
                        }
                    )
                    # Still count as processed for progress
                    export_dirs.append(result["run_dir"])
                    room_results.append({
                        "room": room_name,
                        "messages": result.get("messages", 0),
                        "files": result.get("files", 0),
                        "html": str(result.get("html_path")),
                        "partial": True
                    })
                    completed_rooms += 1
                    progress["current"] = completed_rooms
                    progress["percentage"] = int(completed_rooms / len(selected_rooms) * 100)
                    continue
                export_dirs.append(result["run_dir"])
                room_results.append({
                    "room": room_name,
                    "messages": result.get("messages", 0),
                    "files": result.get("files", 0),
                    "html": str(result.get("html_path"))
                })

                # Increment completed rooms counter
                completed_rooms += 1
                progress["current"] = completed_rooms
                progress["percentage"] = int(completed_rooms / len(selected_rooms) * 100)
                progress["status_detail"] = f"Room '{room_name}' exported ({result.get('messages', 0)} messages, {result.get('files', 0)} files)"

                # Reset skip availability for the next room
                self._update_job(job_id, can_skip=False)
                self._update_job(
                    job_id,
                    message=f"Exported {completed_rooms} of {len(selected_rooms)} rooms",
                    progress=progress
                )

            exporter.build_exports_index()

            self._invalidate_stats_cache()
            self._update_job(
                job_id,
                status="completed",
                message="Export completed.",
                rooms=room_results,
                finished_at=datetime.utcnow().isoformat() + "Z"
            )
        except Exception as exc:
            self._update_job(
                job_id,
                status="failed",
                message=str(exc),
                finished_at=datetime.utcnow().isoformat() + "Z"
            )

    def _export_room(self, room: Dict, status_callback=None, job_id: str = None, skip_event=None,
                     date_from: Optional[str] = None, date_to: Optional[str] = None) -> Dict:
        import re as _re

        room_name = room.get("name") or room.get("fname") or room.get("_id") or "room"
        room_id = room.get("rid") or room.get("_id")
        room_type = room.get("t", "c")
        room_type_name = exporter.ROOM_TYPE_NAMES.get(room_type, room_type)
        room_fname = room.get("fname")
        room_username = room.get("u", {}).get("username") if isinstance(room.get("u"), dict) else None
        room_usernames = room.get("usernames")

        was_skipped = False

        def is_skipped():
            return skip_event and skip_event.is_set()

        # === Canonical folder: one per room ===
        exporter.EXPORTS_DIR.mkdir(exist_ok=True)
        exporter.EXPORTS_CHATS_DIR.mkdir(parents=True, exist_ok=True)

        safe_room_name = _re.sub(r'[/<>:"|?*\\]', '_', room_name)
        base_name = f"export_{safe_room_name}"
        run_dir = exporter.EXPORTS_CHATS_DIR / base_name
        run_dir.mkdir(parents=True, exist_ok=True)
        attachments_dir = run_dir / "files"
        json_path = run_dir / f"{base_name}.json"
        html_path = run_dir / f"{base_name}.html"

        # Load existing export data for merge (skip when date filter is active)
        prev_messages_by_id = {}
        prev_files_by_id = {}
        prev_data = None
        since_timestamp = None
        has_date_filter = bool(date_from or date_to)

        if json_path.exists() and not has_date_filter:
            try:
                with json_path.open("r", encoding="utf-8") as f:
                    prev_data = json.load(f)
                for m in prev_data.get("messages", []):
                    mid = m.get("_id")
                    if mid:
                        prev_messages_by_id[mid] = m
                for fi in prev_data.get("files", []):
                    fid = fi.get("_id")
                    if fid:
                        prev_files_by_id[fid] = fi
                prev_range = prev_data.get("statistics", {}).get("date_range", {})
                prev_latest = prev_range.get("latest")
                if prev_latest and prev_messages_by_id:
                    since_timestamp = prev_latest
                    logger.info(f"Incremental export for '{room_name}' from {prev_latest}")
            except Exception as e:
                logger.warning(f"Could not read previous export for '{room_name}': {e}")

        # === Fetch messages ===
        if status_callback:
            status_callback(f"Loading messages from room '{room_name}'...")

        if since_timestamp:
            messages = exporter.get_incremental_messages(room_id, room_type, room_name, since_timestamp, status_callback,
                                                        oldest=date_from, latest_limit=date_to)
        else:
            messages = exporter.get_all_messages(room_id, room_type, room_name, status_callback,
                                                 oldest=date_from, latest_limit=date_to)

        if is_skipped():
            was_skipped = True
            logger.info(f"Room '{room_name}' skipped after {len(messages)} messages")

        # Threads
        if not was_skipped:
            if status_callback:
                status_callback(f"Loading thread replies for '{room_name}'...")
            messages = exporter.enrich_messages_with_threads(messages, room_name)
            if is_skipped():
                was_skipped = True

        # Files
        files = []
        if not was_skipped:
            if status_callback:
                status_callback(f"Retrieving file list from room '{room_name}'...")
            files = exporter.get_all_files(room_id, room_type, room_name)
            existing_file_ids = {f.get('_id') for f in files if f.get('_id')}
            external_files = exporter.collect_external_attachments(messages, existing_file_ids)
            if external_files:
                files.extend(external_files)
            if is_skipped():
                was_skipped = True

        # === Merge with previous data ===
        if prev_messages_by_id:
            new_count = 0
            for m in messages:
                mid = m.get("_id")
                if mid and mid not in prev_messages_by_id:
                    prev_messages_by_id[mid] = m
                    new_count += 1
                elif mid:
                    prev_messages_by_id[mid] = m
            messages = sorted(prev_messages_by_id.values(), key=lambda m: m.get('ts', ''))
            logger.info(f"Merged '{room_name}': {len(messages)} total (+{new_count} new)")

        if prev_files_by_id:
            for fi in files:
                fid = fi.get("_id")
                if fid:
                    prev_files_by_id[fid] = fi
            files = list(prev_files_by_id.values())

        # === Build export data ===
        export_data = {
            "export_date": datetime.now().isoformat(),
            "room": {
                "name": room_name,
                "fname": room_fname,
                "username": room_username or room_name,
                "usernames": room_usernames,
                "id": room_id,
                "type": room_type,
                "type_name": room_type_name
            },
            "meta": {
                "base_url": str(exporter.BASE_URL),
                **({"date_filter": {"from": date_from, "to": date_to}} if has_date_filter else {})
            },
            "statistics": {
                "total_messages": len(messages),
                "total_files": len(files),
                "date_range": {
                    "earliest": messages[0]['ts'] if messages else None,
                    "latest": messages[-1]['ts'] if messages else None
                }
            },
            "messages": messages,
            "files": files
        }

        if was_skipped:
            export_data["partial"] = True

        # Preserve previous meta
        if prev_data:
            old_meta = prev_data.get("meta", {})
            for key in ("avatars", "custom_emojis"):
                if key in old_meta and key not in export_data["meta"]:
                    export_data["meta"][key] = old_meta[key]

        # === Save JSON (no callback — fast step, don't risk JOB_CANCELLED here) ===
        with json_path.open("w", encoding="utf-8") as f:
            json.dump(export_data, f, ensure_ascii=False, indent=2)

        # === Download files, avatars, emojis ===
        if not was_skipped:
            if files:
                if status_callback:
                    status_callback(f"Downloading {len(files)} files from room '{room_name}'...")
                def _file_progress(done, total):
                    if status_callback:
                        pct = int(done / total * 100) if total > 0 else 0
                        status_callback(f"Downloading files: {done}/{total} ({pct}%) from '{room_name}'")
                exporter.download_files(files, room_name, attachments_dir, progress_callback=_file_progress)
                if is_skipped():
                    was_skipped = True
                    export_data["partial"] = True

        if not was_skipped:
            usernames = {
                msg.get('u', {}).get('username')
                for msg in messages
                if msg.get('u', {}).get('username')
            }
            if status_callback and usernames:
                status_callback(f"Downloading avatars for {len(usernames)} users...")
            avatar_map = exporter.download_avatars(usernames)
            export_data.setdefault('meta', {})['avatars'] = avatar_map

            if status_callback:
                status_callback(f"Downloading custom emoji...")
            custom_emoji_map = exporter.download_custom_emojis(run_dir)
            export_data.setdefault('meta', {})['custom_emojis'] = custom_emoji_map

        # Re-save JSON with updated meta or partial flag
        with json_path.open("w", encoding="utf-8") as f:
            json.dump(export_data, f, ensure_ascii=False, indent=2)

        # === Generate HTML (always, even for partial; no callback to avoid JOB_CANCELLED) ===
        exporter.auto_generate_html(
            export_data,
            str(html_path),
            str(attachments_dir) if files else None,
            base_dir=str(run_dir)
        )

        # === Generate Markdown ===
        md_path = run_dir / f"{base_name}.md"
        try:
            import convert as converter
            converter.create_markdown(
                export_data,
                str(md_path),
                files_dir=str(attachments_dir) if files else None
            )
        except Exception as e:
            logger.warning(f"Markdown generation failed for {room_name}: {e}")

        # === Generate PDF (optional, requires weasyprint) ===
        pdf_path = run_dir / f"{base_name}.pdf"
        try:
            import convert as converter
            converter.create_pdf(str(html_path), str(pdf_path))
        except ImportError:
            pass  # WeasyPrint not installed, skip silently
        except Exception as e:
            logger.warning(f"PDF generation failed for {room_name}: {e}")

        return {
            "run_dir": run_dir,
            "json_path": json_path,
            "html_path": html_path,
            "messages": len(messages),
            "files": len(files),
            "partial": was_skipped
        }


    def _update_job(self, job_id: str, **kwargs):
        # Add timestamp to all updates
        kwargs["updated_at"] = datetime.utcnow().isoformat() + "Z"
        
        with self._lock:
            if job_id not in self._jobs:
                return
            self._jobs[job_id].update(kwargs)
            
            # If progress is updated, save history for visualization
            if "progress" in kwargs:
                progress_history = self._jobs[job_id].get("progress_history", [])
                progress_entry = {
                    "timestamp": kwargs["updated_at"],
                    "progress": dict(kwargs["progress"]),
                    "message": self._jobs[job_id].get("message", "")
                }
                progress_history.append(progress_entry)
                
                # Limit history to 50 entries to save memory
                if len(progress_history) > 50:
                    progress_history = progress_history[-50:]
                    
                self._jobs[job_id]["progress_history"] = progress_history

    def _invalidate_stats_cache(self):
        self._stats_cache = None

    def delete_export(self, dir_name: str) -> bool:
        """Delete an export directory by name"""
        import shutil
        # Safety: reject path traversal attempts
        if not dir_name.startswith("export_") or "/" in dir_name or "\\" in dir_name or ".." in dir_name:
            return False
        target = exporter.EXPORTS_CHATS_DIR / dir_name
        # Verify resolved path is within EXPORTS_CHATS_DIR
        try:
            target.resolve().relative_to(exporter.EXPORTS_CHATS_DIR.resolve())
        except ValueError:
            return False
        if not target.exists() or not target.is_dir():
            return False
        try:
            shutil.rmtree(target)
            self._invalidate_stats_cache()
            try:
                exporter.build_exports_index()
            except Exception:
                pass
            return True
        except Exception as e:
            logger.error(f"Failed to delete export {dir_name}: {e}")
            return False

    def get_export_stats(self) -> Dict:
        """Get statistics for all exports (with caching)"""
        now = time.monotonic()
        if self._stats_cache and (now - self._stats_cache_time) < _STATS_CACHE_TTL:
            return self._stats_cache
        try:
            exports_dir = exporter.EXPORTS_CHATS_DIR
            if not exports_dir.exists():
                return {"total_exports": 0, "total_messages": 0, "total_files": 0, "room_types": {}, "recent_exports": []}

            total_exports = 0
            total_messages = 0
            total_files = 0
            room_types: Dict[str, int] = {}
            recent_exports = []

            for export_dir in exports_dir.iterdir():
                if not export_dir.is_dir() or not export_dir.name.startswith("export_"):
                    continue

                json_files = list(export_dir.glob("*.json"))
                if not json_files:
                    continue

                total_exports += 1

                try:
                    with json_files[0].open("r", encoding="utf-8") as f:
                        data = json.load(f)

                    room = data.get("room", {}) or {}
                    stats = data.get("statistics", {}) or {}

                    # Fallbacks if statistics don't contain totals
                    messages_count = stats.get("total_messages")
                    files_count = stats.get("total_files")
                    if messages_count is None:
                        messages_count = len(data.get("messages", []))
                    if files_count is None:
                        files_count = len(data.get("files", []))

                    total_messages += messages_count
                    total_files += files_count

                    # Room type with fallback
                    room_type = room.get("type_name")
                    if not room_type:
                        t = room.get("t") or room.get("type")
                        room_type = {"d": "Direct Messages", "c": "Public Channels", "p": "Private Groups"}.get(t, "Unknown")
                    room_types[room_type] = room_types.get(room_type, 0) + 1

                    # Export date with fallback to mtime
                    export_date = data.get("export_date")
                    if not export_date:
                        try:
                            export_date = json_files[0].stat().st_mtime
                            export_date = datetime.utcfromtimestamp(export_date).isoformat() + "Z"
                        except Exception:
                            export_date = None

                    recent_exports.append({
                        "name": room.get("name", "Unknown"),
                        "date": export_date,
                        "messages": messages_count,
                        "files": files_count
                    })

                except Exception as e:
                    logger.warning(f"Error reading export {export_dir}: {e}")
                    continue

            # Sort by date (None at the end)
            recent_exports = [r for r in recent_exports if r.get("date")] + [r for r in recent_exports if not r.get("date")]
            recent_exports.sort(key=lambda x: x.get("date", ""), reverse=True)
            recent_exports = recent_exports[:10]  # Last 10

            result = {
                "total_exports": total_exports,
                "total_messages": total_messages,
                "total_files": total_files,
                "room_types": room_types,
                "recent_exports": recent_exports,
                "generated_at": datetime.utcnow().isoformat() + "Z"
            }
            self._stats_cache = result
            self._stats_cache_time = now
            return result

        except Exception as e:
            logger.error(f"Error retrieving statistics: {e}")
            return {"error": str(e)}

    def cancel_job(self, job_id: str) -> bool:
        """Cancel an export job (signals the worker thread to stop)"""
        with self._lock:
            if job_id in self._jobs:
                job = self._jobs[job_id]
                if job.get("status") in ["queued", "running"]:
                    # Set cancel signal — worker thread will check it
                    if job_id in self._cancel_signals:
                        self._cancel_signals[job_id].set()
                    job["cancelled_at"] = datetime.now().isoformat()
                    logger.info(f"Job {job_id}: cancel signal sent")
                    return True
        return False



export_service = ExportService()

