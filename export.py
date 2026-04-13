#!/usr/bin/env python3
"""
Rocket.Chat интерактивный экспорт одной комнаты - ИСПРАВЛЕННАЯ версия
Исправлены проблемы с загрузкой файлов
"""

import requests
import json
import re
import time
from datetime import datetime
from typing import List, Dict, Optional, Tuple, Set
import sys
import os
from pathlib import Path
from concurrent.futures import ThreadPoolExecutor, as_completed
import mimetypes
import shutil
from html import escape as html_escape
from urllib.parse import urlparse, unquote


def sanitize_filename(name: str) -> str:
    """Replace characters that are illegal or problematic in filenames across OS."""
    return re.sub(r'[/<>:"|?*\\]', '_', name)


def normalize_shortcode(short_code: Optional[str]) -> str:
    if not short_code:
        return ""
    return short_code.strip(": ").lower()


def normalize_filename(value: Optional[str]) -> Optional[str]:
    if not value or not isinstance(value, str):
        return None
    cleaned = value.strip()
    if not cleaned:
        return None
    cleaned = cleaned.split('?')[0].split('#')[0]
    if '/' in cleaned:
        cleaned = cleaned.rsplit('/', 1)[1]
    cleaned = unquote(cleaned)
    return cleaned or None


def parse_file_id_from_url(value: Optional[str]) -> Optional[str]:
    if not value or not isinstance(value, str):
        return None
    parsed = urlparse(value)
    path = parsed.path if parsed.scheme else value
    if not path:
        return None
    parts = path.strip('/').split('/')
    if len(parts) >= 2 and parts[0] == 'file-upload':
        return parts[1]
    return None


def build_absolute_url(url: Optional[str]) -> Optional[str]:
    if not url or not isinstance(url, str):
        return None
    if url.startswith('http://') or url.startswith('https://'):
        return url
    if url.startswith('//'):
        return f"https:{url}"
    if url.startswith('/'):
        return f"{BASE_URL.rstrip('/')}{url}"
    return url


def collect_external_attachments(messages: List[Dict], existing_ids: Set[str]) -> List[Dict]:
    """Собрать вложения из ссылок на другие комнаты, чтобы скачать их локально"""
    extra_files: List[Dict] = []
    seen_urls: Set[str] = set()

    def register_file(att: Dict, url_value: Optional[str]):
        full_url = build_absolute_url(url_value)
        if not full_url:
            return
        key = full_url.lower()
        file_id = att.get('file_id') or parse_file_id_from_url(full_url)
        if file_id and file_id in existing_ids:
            return
        if not file_id and key in seen_urls:
            return

        filename = att.get('title') or att.get('name') or normalize_filename(full_url) or f"attachment_{len(extra_files)+1}"
        mime_type = att.get('image_type') or att.get('type')
        size = att.get('image_size') or att.get('size') or att.get('fileSize')

        entry = {
            "_id": file_id or f"att-{len(existing_ids) + len(extra_files) + 1}",
            "name": filename,
            "type": mime_type,
            "size": size,
            "url": full_url
        }
        extra_files.append(entry)

        if file_id:
            existing_ids.add(file_id)
        else:
            seen_urls.add(key)

    def walk_attachment(att: Dict):
        if not isinstance(att, dict):
            return
        att_copy = dict(att)
        target_url = None
        for field in ('image_url', 'title_link', 'audio_url', 'video_url', 'url'):
            value = att_copy.get(field)
            if isinstance(value, str) and value:
                target_url = value
                break
        if att_copy.get('file_id'):
            file_id = att_copy['file_id']
            if file_id not in existing_ids and not target_url:
                target_url = f"/file-upload/{file_id}/{att_copy.get('name') or att_copy.get('title') or file_id}"
        if target_url:
            register_file(att_copy, target_url)
        nested = att_copy.get('attachments')
        if nested:
            for child in nested:
                walk_attachment(child)

    for msg in messages:
        attachments = msg.get('attachments') or []
        for att in attachments:
            walk_attachment(att)
        files_info = msg.get('files') or []
        for file_entry in files_info:
            if not isinstance(file_entry, dict):
                continue
            url = file_entry.get('url')
            if not url and file_entry.get('_id'):
                url = f"/file-upload/{file_entry['_id']}/{file_entry.get('name') or file_entry['_id']}"
            mock_att = {
                'title': file_entry.get('name'),
                'name': file_entry.get('name'),
                'type': file_entry.get('type'),
                'size': file_entry.get('size'),
                'file_id': file_entry.get('_id')
            }
            register_file(mock_att, url)

    return extra_files


def fetch_custom_emoji_list() -> List[Dict]:
    all_emojis: List[Dict] = []
    offset = 0
    count = 100
    use_pagination = True

    while True:
        try:
            response = requests.get(
                f"{BASE_URL}/api/v1/emoji-custom.list",
                headers=HEADERS,
                params={"offset": offset, "count": count} if use_pagination else None,
                timeout=10
            )
            check_rate_limit(response)
            if response.status_code != 200:
                if response.status_code == 400 and use_pagination:
                    use_pagination = False
                    offset = 0
                    continue
                snippet = ''
                try:
                    snippet = response.text[:200]
                except Exception:
                    pass
                print(f"  ⚠ Не удалось получить список эмодзи: {response.status_code} {snippet}")
                break
            data = response.json()
            batch: List[Dict] = []
            if isinstance(data.get('emoji'), list):
                batch = data.get('emoji')
            elif isinstance(data.get('emojis'), list):
                batch = data.get('emojis')
            elif isinstance(data.get('emojis'), dict):
                emojis_block = data.get('emojis')
                if isinstance(emojis_block.get('update'), list):
                    batch = emojis_block.get('update')
                elif isinstance(emojis_block.get('list'), list):
                    batch = emojis_block.get('list')
            elif isinstance(data.get('items'), list):
                batch = data.get('items')

            if not isinstance(batch, list):
                print('  ⚠ Ответ сервера по эмодзи имеет неожиданный формат')
                break
            all_emojis.extend(batch)
            if not use_pagination or len(batch) < count:
                break
            offset += len(batch)
        except requests.RequestException as exc:
            print(f"  ⚠ Ошибка при получении эмодзи: {exc}")
            break

    return all_emojis


def download_custom_emojis(run_dir: Path) -> Dict[str, str]:
    """Ensure emoji cache is up to date and return relative paths for current export.
    Uses manifest.json for fast dedup instead of filesystem scanning."""
    emoji_dir = EXPORTS_EMOJI_DIR
    emoji_dir.mkdir(parents=True, exist_ok=True)

    manifest_path = emoji_dir / "manifest.json"
    manifest = _load_manifest(manifest_path)

    all_emojis = fetch_custom_emoji_list()

    if not all_emojis:
        print('  ℹ Кастомные эмодзи не найдены или недоступны')
        return {}

    def emoji_filename(emoji_item: Dict) -> str:
        name_value = emoji_item.get('name') or emoji_item.get('_id') or 'emoji'
        normalized_name = normalize_shortcode(name_value) or name_value
        extension_value = emoji_item.get('extension') or 'png'
        return f"{normalized_name}.{extension_value}"

    # Download only missing emoji (manifest-based dedup)
    base = BASE_URL.rstrip('/')
    newly_downloaded = 0

    for emoji in all_emojis:
        name = emoji.get('name')
        if not name:
            continue
        filename = emoji_filename(emoji)

        # Check manifest first (fast path)
        if name in manifest and (emoji_dir / manifest[name]).exists():
            continue

        filepath = emoji_dir / filename

        download_urls: List[str] = []
        normalized_name = normalize_shortcode(name) or name
        download_urls.append(f"{base}/emoji-custom/{normalized_name}.{emoji.get('extension') or 'png'}")

        emoji_id = emoji.get('_id')
        if emoji_id and emoji_id != normalized_name:
            download_urls.append(f"{base}/emoji-custom/{emoji_id}.{emoji.get('extension') or 'png'}")

        url_field = emoji.get('url') or emoji.get('image')
        if url_field:
            download_urls.append(build_absolute_url(url_field))

        downloaded = False
        for candidate_url in download_urls:
            if not candidate_url:
                continue
            try:
                resp = requests.get(candidate_url, headers=HEADERS, timeout=15)
                if resp.status_code == 200 and resp.content:
                    with open(filepath, 'wb') as fh:
                        fh.write(resp.content)
                    manifest[name] = filename
                    downloaded = True
                    newly_downloaded += 1
                    break
            except requests.RequestException:
                continue

        if not downloaded:
            print(f"  ⚠ Эмодзи {name}: не удалось скачать")

    if newly_downloaded:
        _save_manifest(manifest_path, manifest)
        print(f"  ✓ Downloaded {newly_downloaded} new emoji (total: {len(manifest)})")
    else:
        print(f"  ℹ Emoji cache up to date ({len(manifest)} entries)")

    try:
        rel_base = os.path.relpath(emoji_dir, run_dir)
    except ValueError:
        rel_base = str(emoji_dir)
    emoji_map: Dict[str, str] = {}

    for emoji in all_emojis:
        name = emoji.get('name')
        if not name:
            continue
        normalized_name = normalize_shortcode(name)
        filename = emoji_filename(emoji)
        relative_path = str(Path(rel_base) / filename)
        emoji_map[normalized_name or name] = relative_path
        aliases = emoji.get('aliases') or []
        if isinstance(aliases, list):
            for alias in aliases:
                alias_norm = normalize_shortcode(alias)
                if alias_norm:
                    emoji_map[alias_norm] = relative_path

    return emoji_map



# Пути конфигурации
BASE_DIR = Path(__file__).resolve().parent
TOKENS_FILE = BASE_DIR / ".tokens"
EXPORTS_DIR = BASE_DIR / "exports"
EXPORTS_CHATS_DIR = EXPORTS_DIR / "chats"
EXPORTS_AVATARS_DIR = EXPORTS_DIR / "avatars"
EXPORTS_EMOJI_DIR = EXPORTS_DIR / "emoji"
SKIPPED_ROOMS_FILE = EXPORTS_DIR / ".skipped_rooms.json"


def load_tokens() -> Dict[str, str]:
    if not TOKENS_FILE.exists():
        raise RuntimeError(f"Не найден файл {TOKENS_FILE}. Создайте его с ключами BASE_URL, USER_ID и AUTH_TOKEN.")
    tokens: Dict[str, str] = {}
    with TOKENS_FILE.open("r", encoding="utf-8") as fh:
        for line in fh:
            stripped = line.strip()
            if not stripped or stripped.startswith("#"):
                continue
            if "=" not in stripped:
                continue
            key, value = stripped.split("=", 1)
            tokens[key.strip()] = value.strip()
    return tokens


def load_skipped_rooms() -> List[Dict]:
    """Загрузить список пропущенных комнат"""
    if not SKIPPED_ROOMS_FILE.exists():
        return []
    try:
        with SKIPPED_ROOMS_FILE.open("r", encoding="utf-8") as f:
            return json.load(f)
    except Exception:
        return []


def save_skipped_room(room_id: str, room_name: str, credentials: Dict):
    """Сохранить информацию о пропущенной комнате для последующего экспорта"""
    skipped_rooms = load_skipped_rooms()

    # Проверяем, не добавлена ли уже эта комната
    if any(room["id"] == room_id for room in skipped_rooms):
        return

    skipped_room = {
        "id": room_id,
        "name": room_name,
        "skipped_at": datetime.now().isoformat(),
        "base_url": credentials.get("base_url"),
        "user_id": credentials.get("user_id"),
    }

    skipped_rooms.append(skipped_room)

    SKIPPED_ROOMS_FILE.parent.mkdir(parents=True, exist_ok=True)
    with SKIPPED_ROOMS_FILE.open("w", encoding="utf-8") as f:
        json.dump(skipped_rooms, f, ensure_ascii=False, indent=2)


def get_skipped_rooms() -> List[Dict]:
    """Получить список пропущенных комнат"""
    return load_skipped_rooms()


def remove_skipped_room(room_id: str):
    """Удалить комнату из списка пропущенных"""
    skipped_rooms = load_skipped_rooms()
    skipped_rooms = [room for room in skipped_rooms if room["id"] != room_id]

    with SKIPPED_ROOMS_FILE.open("w", encoding="utf-8") as f:
        json.dump(skipped_rooms, f, ensure_ascii=False, indent=2)


# Параметры
DEFAULT_COUNT = 100
MAX_RETRIES = 3
RETRY_DELAY = 1
MAX_DOWNLOAD_WORKERS = 4
DOWNLOAD_RETRY_DELAY = 1
AVATAR_TIMEOUT = 10
INDEX_FILE = EXPORTS_DIR / "index.html"

# Потокобезопасное хранилище учётных данных.
# Каждый поток получает собственную копию BASE_URL / HEADERS,
# что предотвращает гонку между веб-хендлерами и фоновым экспортом.
import threading as _threading
_creds = _threading.local()


def _get_base_url() -> str:
    return getattr(_creds, "base_url", "")

def _get_headers() -> Dict[str, str]:
    return getattr(_creds, "headers", {})

# Обратная совместимость: свойства-обёртки для кода, читающего глобалы напрямую.
class _CredProxy:
    """Прозрачный прокси, который читает из threading.local."""
    def __init__(self, attr: str, default=""):
        self._attr = attr
        self._default = default
    def _val(self):
        return getattr(_creds, self._attr, self._default)
    def __str__(self):
        return str(self._val())
    def __repr__(self):
        return repr(self._val())
    def __format__(self, fmt):
        return format(self._val(), fmt)
    def __bool__(self):
        return bool(self._val())
    def __eq__(self, other):
        return str(self) == other
    def __hash__(self):
        return hash(str(self))
    def __add__(self, other):
        return str(self) + other
    def __radd__(self, other):
        return other + str(self)
    def rstrip(self, chars=None):
        return str(self).rstrip(chars)
    def lstrip(self, chars=None):
        return str(self).lstrip(chars)
    def startswith(self, prefix, *a):
        return str(self).startswith(prefix, *a)

BASE_URL = _CredProxy("base_url")
USER_ID = _CredProxy("user_id")
AUTH_TOKEN = _CredProxy("auth_token")

class _HeadersProxy(dict):
    """dict-подобный прокси, делегирующий в threading.local."""
    def __getitem__(self, key):
        return _get_headers()[key]
    def __contains__(self, key):
        return key in _get_headers()
    def __iter__(self):
        return iter(_get_headers())
    def __len__(self):
        return len(_get_headers())
    def items(self):
        return _get_headers().items()
    def keys(self):
        return _get_headers().keys()
    def values(self):
        return _get_headers().values()
    def get(self, key, default=None):
        return _get_headers().get(key, default)

HEADERS = _HeadersProxy()


def configure_tokens(base_url: str, user_id: str, auth_token: str):
    """Настроить учетные данные для API Rocket.Chat (потокобезопасно)."""
    if not (base_url and user_id and auth_token):
        raise RuntimeError("BASE_URL, USER_ID и AUTH_TOKEN должны быть заданы.")

    normalized_base = base_url.rstrip('/')
    if not normalized_base.startswith("http"):
        normalized_base = f"https://{normalized_base.lstrip('/')}"

    _creds.base_url = normalized_base
    _creds.user_id = user_id
    _creds.auth_token = auth_token
    _creds.headers = {
        "X-Auth-Token": auth_token,
        "X-User-Id": user_id,
        "Content-Type": "application/json"
    }


def _load_tokens_from_env() -> Optional[Dict[str, str]]:
    """Попытаться прочитать токены из переменных окружения"""
    env_base = os.getenv("RC_BASE_URL")
    env_user = os.getenv("RC_USER_ID")
    env_token = os.getenv("RC_AUTH_TOKEN")
    if env_base and env_user and env_token:
        return {
            "BASE_URL": env_base,
            "USER_ID": env_user,
            "AUTH_TOKEN": env_token
        }
    return None


def ensure_tokens_loaded():
    """Гарантировать наличие учетных данных (для CLI-режима)"""
    if BASE_URL and USER_ID and AUTH_TOKEN:
        return

    tokens = _load_tokens_from_env()
    if not tokens and TOKENS_FILE.exists():
        tokens = load_tokens()

    if not tokens:
        raise RuntimeError(
            "Учетные данные не найдены. Укажите RC_BASE_URL/RC_USER_ID/RC_AUTH_TOKEN "
            "или создайте файл .tokens с BASE_URL, USER_ID и AUTH_TOKEN."
        )

    configure_tokens(
        tokens.get("BASE_URL", "https://your-server.rocket.chat"),
        tokens.get("USER_ID"),
        tokens.get("AUTH_TOKEN")
    )

# Типы комнат
ROOM_TYPE_NAMES = {
    'c': 'Public Channel',
    'p': 'Private Group',
    'd': 'Direct Messages'
}


def print_header(text: str):
    """Красивый заголовок"""
    print(f"\n{'='*70}")
    print(f"  {text}")
    print(f"{'='*70}\n")


def print_section(text: str):
    """Заголовок секции"""
    print(f"\n{'─'*70}")
    print(f"  {text}")
    print(f"{'─'*70}\n")


def check_rate_limit(response, room_name=""):
    """Проверить заголовки rate limit"""
    limit = response.headers.get('x-ratelimit-limit', 'unknown')
    remaining = response.headers.get('x-ratelimit-remaining', 'unknown')
    reset = response.headers.get('x-ratelimit-reset', 'unknown')

    if remaining != 'unknown' and limit != 'unknown':
        try:
            remaining_int = int(remaining)
            limit_int = int(limit)
        except (ValueError, TypeError):
            return
        percentage = (remaining_int / limit_int) * 100 if limit_int > 0 else 0

        # Показать только если <30%
        if remaining_int < limit_int * 0.3:
            print(f"  ⚠ Rate Limit: {remaining_int}/{limit_int} запросов ({percentage:.0f}%)")

        # Если <10% - сделать паузу
        if remaining_int < limit_int * 0.1 and reset != 'unknown':
            wait_time = max(1, (int(reset) - int(time.time() * 1000)) // 1000)
            print(f"  ⏳ Близко к лимиту! Ожидание {wait_time} сек...")
            time.sleep(wait_time + 1)


def get_subscriptions() -> List[Dict]:
    """Получить список всех комнат пользователя"""
    try:
        print("  Загрузка списка комнат...", end="", flush=True)
        response = requests.get(
            f"{BASE_URL}/api/v1/subscriptions.get",
            headers=HEADERS,
            timeout=10
        )
        check_rate_limit(response)

        if response.status_code == 200:
            rooms = response.json().get('update', [])
            print(f" ✓ ({len(rooms)} комнат)")
            return rooms
        else:
            print(f" ✗ Ошибка {response.status_code}")
            return []
    except requests.RequestException as e:
        print(f" ✗ Ошибка: {e}")
        return []


def get_rooms_stats() -> Dict[str, Dict]:
    """Fetch message/file counts for all joined rooms in bulk.
    Returns dict mapping room_id -> {msgs: int, usersCount: int}"""
    stats = {}
    endpoints = [
        ('/api/v1/channels.list.joined', 'channels'),
        ('/api/v1/groups.list', 'groups'),
        ('/api/v1/im.list', 'ims'),
    ]
    for endpoint, key in endpoints:
        offset = 0
        while True:
            try:
                response = requests.get(
                    f"{BASE_URL}{endpoint}",
                    headers=HEADERS,
                    params={"count": 100, "offset": offset},
                    timeout=10
                )
                check_rate_limit(response)
                if response.status_code != 200:
                    break
                data = response.json()
                rooms = data.get(key, [])
                for room in rooms:
                    rid = room.get('_id')
                    if rid:
                        stats[rid] = {
                            'msgs': room.get('msgs', 0),
                            'usersCount': room.get('usersCount', 0),
                        }
                if len(rooms) < 100:
                    break
                offset += len(rooms)
                time.sleep(0.1)
            except requests.RequestException:
                break
    return stats


def get_existing_exports() -> Dict[str, Dict]:
    """Получить информацию о существующих экспортах"""
    existing = {}
    
    if not EXPORTS_CHATS_DIR.exists():
        return existing
    
    for export_dir in EXPORTS_CHATS_DIR.iterdir():
        if not export_dir.is_dir() or not export_dir.name.startswith("export_"):
            continue
        
        json_files = list(export_dir.glob("*.json"))
        if not json_files:
            continue
        
        try:
            with json_files[0].open("r", encoding="utf-8") as f:
                data = json.load(f)
            
            room = data.get("room", {})
            room_name = room.get("name") or room.get("username")
            
            if room_name:
                export_date = data.get("export_date")
                try:
                    dt = datetime.fromisoformat(export_date.replace("Z", "+00:00")) if export_date else None
                    date_str = dt.strftime("%d.%m.%Y %H:%M") if dt else ""
                except Exception:
                    date_str = ""

                existing[room_name] = {
                    "path": export_dir,
                    "date": date_str,
                    "messages": data.get("statistics", {}).get("total_messages", 0)
                }
        except Exception:
            continue
    
    return existing


def display_rooms_list(rooms: List[Dict]) -> Tuple[Dict[int, Dict], List[Dict]]:
    """Показать список комнат и вернуть мапу + поисковый индекс"""
    room_map: Dict[int, Dict] = {}
    search_entries: List[Dict] = []
    existing_exports = get_existing_exports()

    sorted_rooms = sorted(
        rooms,
        key=lambda room: (
            ROOM_TYPE_NAMES.get(room.get('t'), room.get('t', '?')),
            room.get('name', '')
        )
    )

    current_type = None
    idx = 0

    print()
    print(" " * 2 + f"{'#':<4} {'Комната':<30} {'Тип':<20} {'Статус'}")
    print("  " + "-" * 100)

    for room in sorted_rooms:
        room_type = ROOM_TYPE_NAMES.get(room.get('t'), room.get('t', '?'))
        if room_type != current_type:
            current_type = room_type
            print(f"\n  == {current_type} ==")

        idx += 1
        room_name = room.get('name', 'Unknown')
        display_name = room_name if len(room_name) <= 30 else room_name[:27] + "…"
        
        # Проверить существование экспорта
        status = ""
        if room_name in existing_exports:
            exp = existing_exports[room_name]
            status = f"✓ {exp['date']} ({exp['messages']} сообщ.)"
        
        print(f"  {idx:<4} {display_name:<30} {room_type:<20} {status}")
        room_map[idx] = room

        search_values = [
            room.get('name', ''),
            room.get('fname', ''),
            room.get('u', {}).get('username', ''),
        ]
        usernames = room.get('usernames')
        if isinstance(usernames, list):
            search_values.extend(usernames)

        search_entries.append({
            "idx": idx,
            "room": room,
            "type": room_type,
            "display": display_name,
            "search": " ".join(str(v).lower() for v in search_values if v)
        })

    print()
    return room_map, search_entries


def get_room_selection(room_map: Dict[int, Dict], search_entries: List[Dict]) -> Optional[List[Dict]]:
    """Получить выбор пользователя по номеру или поисковому запросу
    
    Поддерживает:
    - Одиночные номера: 5
    - Диапазоны: 1-7
    - Поиск по тексту: ковр
    - Комбинации через запятую: 1-7, ковр, lopat, 19, 77
    
    Возвращает список комнат
    """
    prompt = (
        f"\n  Выберите комнату(ы) (1-{len(room_map)}) или 'q' для выхода.\n"
        "  Примеры:\n"
        "    • Одна комната: 5\n"
        "    • Несколько: 1, 3, 5\n"
        "    • Диапазон: 1-7\n"
        "    • Поиск: ковр, lopat\n"
        "    • Комбинация: 1-7, ковр, 19, 77, безгубов\n"
        "  Ввод: "
    )
    while True:
        try:
            choice = input(prompt).strip()

            if choice.lower() == 'q':
                print("\n  Отмена.")
                return None

            # Разбить ввод по запятой
            parts = [p.strip() for p in choice.split(',')]
            selected_rooms = []
            seen_ids = set()

            for part in parts:
                # Проверка на диапазон (например: 1-7)
                if '-' in part and part.replace('-', '').replace(' ', '').isdigit():
                    range_parts = part.split('-')
                    if len(range_parts) == 2:
                        try:
                            start = int(range_parts[0].strip())
                            end = int(range_parts[1].strip())
                            if start > end:
                                start, end = end, start
                            for num in range(start, end + 1):
                                if 1 <= num <= len(room_map):
                                    room = room_map[num]
                                    room_id = room.get('_id')
                                    if room_id not in seen_ids:
                                        selected_rooms.append(room)
                                        seen_ids.add(room_id)
                        except ValueError:
                            print(f"  ✗ Некорректный диапазон: {part}")
                            continue

                # Проверка на число
                elif part.isdigit():
                    choice_int = int(part)
                    if 1 <= choice_int <= len(room_map):
                        room = room_map[choice_int]
                        room_id = room.get('_id')
                        if room_id not in seen_ids:
                            selected_rooms.append(room)
                            seen_ids.add(room_id)
                    else:
                        print(f"  ✗ Номер {choice_int} вне диапазона (1-{len(room_map)})")

                # Текстовый поиск
                else:
                    query = part.lower()
                    matches = [
                        entry for entry in search_entries
                        if query in entry['search']
                    ]

                    if not matches:
                        print(f"  ✗ Ничего не найдено для '{part}'")
                        continue

                    if len(matches) == 1:
                        room = matches[0]['room']
                        room_id = room.get('_id')
                        if room_id not in seen_ids:
                            selected_rooms.append(room)
                            seen_ids.add(room_id)
                    else:
                        print(f"  ℹ Найдено {len(matches)} совпадений для '{part}':")
                        for entry in matches[:10]:
                            print(f"    {entry['idx']:<4} {entry['display']} ({entry['type']})")
                        if len(matches) > 10:
                            print("    ...")
                        # Добавить все совпадения
                        for match in matches:
                            room = match['room']
                            room_id = room.get('_id')
                            if room_id not in seen_ids:
                                selected_rooms.append(room)
                                seen_ids.add(room_id)

            if selected_rooms:
                # Показать что выбрано
                print(f"\n  ✓ Выбрано комнат: {len(selected_rooms)}")
                for i, room in enumerate(selected_rooms[:10], 1):
                    name = room.get('name') or room.get('fname') or room.get('_id', 'Unknown')
                    room_type = room.get('type_name', room.get('t', '?'))
                    print(f"    {i}. {name} ({room_type})")
                if len(selected_rooms) > 10:
                    print(f"    ... и еще {len(selected_rooms) - 10}")
                
                confirm = input("\n  Продолжить? (y/n): ").strip().lower()
                if confirm == 'y':
                    return selected_rooms
                else:
                    print("  Отменено. Попробуйте снова.")
                    continue
            else:
                print("  ✗ Не выбрано ни одной комнаты. Попробуйте снова.")

        except ValueError as e:
            print(f"  ✗ Ошибка ввода: {e}")


def get_incremental_messages(room_id: str, room_type: str, room_name: str, since_timestamp: Optional[str] = None, status_callback=None,
                             oldest: Optional[str] = None, latest_limit: Optional[str] = None) -> List[Dict]:
    """Получить сообщения начиная с указанного времени (инкрементальный экспорт)

    Args:
        room_id: ID комнаты
        room_type: Тип комнаты (c, p, d)
        room_name: Название комнаты
        since_timestamp: ISO timestamp, начиная с которого получать сообщения

    Returns:
        List[Dict]: Список сообщений
    """
    endpoint_map = {
        'c': '/api/v1/channels.history',
        'p': '/api/v1/groups.history',
        'd': '/api/v1/im.history'
    }
    endpoint = endpoint_map.get(room_type, '/api/v1/channels.history')

    all_messages = []
    offset = 0
    batch_num = 0

    # Если указано время, конвертируем в формат Rocket.Chat
    latest_param = None
    if since_timestamp:
        try:
            # Конвертируем ISO timestamp в формат Rocket.Chat (ISO string)
            dt = datetime.fromisoformat(since_timestamp.replace('Z', '+00:00'))
            latest_param = dt.isoformat().replace('+00:00', '.000Z')
            print(f"  ℹ Инкрементальный экспорт с {latest_param}")
        except Exception as e:
            print(f"  ⚠ Ошибка парсинга timestamp {since_timestamp}: {e}")

    while True:
        batch_num += 1
        retries = 0

        while retries < MAX_RETRIES:
            try:
                params = {
                    "roomId": room_id,
                    "count": DEFAULT_COUNT,
                    "offset": offset,
                }

                # Date range filters
                if oldest:
                    params["oldest"] = f"{oldest}T00:00:00.000Z"
                if latest_limit:
                    params["latest"] = f"{latest_limit}T23:59:59.999Z"

                # Для инкрементального экспорта используем latest вместо offset
                if latest_param and offset == 0:
                    params = {
                        "roomId": room_id,
                        "count": DEFAULT_COUNT,
                        "latest": latest_param,
                        "sort": '{"ts": -1}'  # Новые сообщения первыми
                    }
                    if oldest:
                        params["oldest"] = f"{oldest}T00:00:00.000Z"

                response = requests.get(
                    f"{BASE_URL}{endpoint}",
                    headers=HEADERS,
                    params=params,
                    timeout=10
                )

                check_rate_limit(response, room_name)

                if response.status_code == 200:
                    data = response.json()
                    messages = data.get('messages', [])

                    if not messages:
                        if all_messages:
                            print(f"  ✓ Получено {len(all_messages)} новых сообщений")
                            all_messages.sort(key=lambda m: m.get('ts', ''))
                        else:
                            print(f"  ℹ Новых сообщений нет")
                        return all_messages

                    all_messages.extend(messages)
                    total = len(all_messages)

                    # Обновляем статус для веб-интерфейса
                    if status_callback:
                        try:
                            if latest_param and offset == 0:
                                first_msg_date = messages[-1].get('ts', 'unknown')[:10] if messages else 'unknown'
                                last_msg_date = messages[0].get('ts', 'unknown')[:10] if messages else 'unknown'
                                status_callback(f"Загрузка сообщений: партия {batch_num}, {len(messages)} шт (всего: {total}, даты: {first_msg_date} ... {last_msg_date})")
                            else:
                                status_callback(f"Загрузка сообщений: партия {batch_num}, {len(messages)} шт (всего: {total})")
                        except Exception as cb_exc:
                            if "JOB_CANCELLED" in str(cb_exc):
                                raise  # Propagate cancellation
                            if "ROOM_SKIPPED" in str(cb_exc):
                                # Return partial data collected so far
                                all_messages.sort(key=lambda m: m.get('ts', ''))
                                return all_messages
                            raise

                    if latest_param and offset == 0:
                        # Для инкрементального режима показываем диапазон
                        first_msg_date = messages[-1].get('ts', 'unknown')[:10] if messages else 'unknown'
                        last_msg_date = messages[0].get('ts', 'unknown')[:10] if messages else 'unknown'
                        print(f"  → Партия {batch_num}: {len(messages)} сообщений (всего: {total}, даты: {first_msg_date} ... {last_msg_date})")
                    else:
                        print(f"  → Партия {batch_num}: {len(messages)} сообщений (всего: {total})", end="\r")

                    offset += len(messages)

                    # Для инкрементального режима получаем все новые сообщения
                    if len(messages) < DEFAULT_COUNT and latest_param:
                        print(f"  ✓ Получено {len(all_messages)} новых сообщений (завершено)     ")
                        all_messages.sort(key=lambda m: m.get('ts', ''))
                        return all_messages

                    time.sleep(0.2)
                    break

                elif response.status_code == 429:
                    reset_time = int(response.headers.get('x-ratelimit-reset', 0))
                    if reset_time > 0:
                        wait_time = max(1, (reset_time - int(time.time() * 1000)) // 1000)
                    else:
                        wait_time = min(30, 2 ** retries)  # exponential backoff fallback
                    print(f"\n  ⏳ Rate limited! Ожидание {wait_time} сек...")
                    time.sleep(wait_time + 1)
                    # Не увеличиваем retries — rate limit не ошибка
                    continue
                else:
                    print(f"\n  ✗ Ошибка {response.status_code}")
                    return all_messages

            except requests.RequestException as e:
                retries += 1
                if retries < MAX_RETRIES:
                    print(f"\n  ⚠ Ошибка соединения. Попытка {retries}/{MAX_RETRIES}...")
                    time.sleep(RETRY_DELAY * retries)
                else:
                    print(f"\n  ✗ Не удалось подключиться после {MAX_RETRIES} попыток")
                    return all_messages


def get_all_messages(room_id: str, room_type: str, room_name: str, status_callback=None,
                     oldest: Optional[str] = None, latest_limit: Optional[str] = None) -> List[Dict]:
    """Получить ВСЕ сообщения - правильная версия

    Использует offset пагинацию вместо временной,
    которая более надежна для получения всех сообщений.
    """
    return get_incremental_messages(room_id, room_type, room_name, None, status_callback,
                                    oldest=oldest, latest_limit=latest_limit)


def get_thread_messages(parent_id: str, room_name: str) -> List[Dict]:
    """Загрузить сообщения конкретного треда"""
    thread_messages = []
    offset = 0

    while True:
        params = {
            "tmid": parent_id,
            "count": DEFAULT_COUNT,
            "offset": offset,
            "sort": '{"ts": 1}'
        }

        try:
            response = requests.get(
                f"{BASE_URL}/api/v1/chat.getThreadMessages",
                headers=HEADERS,
                params=params,
                timeout=10
            )
            check_rate_limit(response, room_name)

            if response.status_code != 200:
                print(f"\n  ⚠ Не удалось загрузить тред {parent_id}: {response.status_code}")
                return thread_messages

            data = response.json()
            messages = data.get('messages', [])

            if not messages:
                return thread_messages

            thread_messages.extend(messages)

            if len(messages) < DEFAULT_COUNT:
                return thread_messages

            offset += len(messages)
            time.sleep(0.1)

        except requests.RequestException as e:
            print(f"\n  ⚠ Ошибка при загрузке треда {parent_id}: {e}")
            return thread_messages


def enrich_messages_with_threads(messages: List[Dict], room_name: str) -> List[Dict]:
    """Дозагрузить сообщения из тредов, если их нет в основном списке"""
    thread_parents = [
        msg for msg in messages
        if msg.get('_id') and (msg.get('tcount') or (msg.get('replies') and len(msg.get('replies')) > 0))
    ]

    if not thread_parents:
        print("  ℹ Треды не обнаружены")
        return messages

    print(f"  Найдено {len(thread_parents)} сообщений с тредами. Загружаем ответы...")

    existing_ids = {msg.get('_id') for msg in messages if msg.get('_id')}
    total_new = 0

    for idx, parent in enumerate(thread_parents, 1):
        parent_id = parent.get('_id')
        if not parent_id:
            continue

        thread_msgs = get_thread_messages(parent_id, room_name)
        if not thread_msgs:
            continue

        new_in_thread = 0
        for t_msg in thread_msgs:
            msg_id = t_msg.get('_id')
            if not msg_id or msg_id in existing_ids:
                continue

            if not t_msg.get('tmid'):
                t_msg['tmid'] = parent_id

            messages.append(t_msg)
            existing_ids.add(msg_id)
            total_new += 1
            new_in_thread += 1

        if new_in_thread:
            print(f"    • Тред {idx}/{len(thread_parents)}: +{new_in_thread} сообщений")

    if total_new:
        messages.sort(key=lambda m: m.get('ts', ''))
        print(f"  ✓ Дозагружено {total_new} сообщений из тредов")
    else:
        print("  ℹ Все треды уже были в основном списке")

    return messages

def get_all_files(room_id: str, room_type: str, room_name: str) -> List[Dict]:
    """Получить ВСЕ файлы используя пагинацию"""

    endpoint_map = {
        'c': '/api/v1/channels.files',
        'p': '/api/v1/groups.files',
        'd': '/api/v1/im.files'
    }
    endpoint = endpoint_map.get(room_type, '/api/v1/channels.files')

    all_files = []
    offset = 0
    batch_num = 0

    while True:
        batch_num += 1
        try:
            response = requests.get(
                f"{BASE_URL}{endpoint}",
                headers=HEADERS,
                params={
                    "roomId": room_id,
                    "count": DEFAULT_COUNT,
                    "offset": offset
                },
                timeout=10
            )

            check_rate_limit(response, room_name)

            if response.status_code == 200:
                data = response.json()
                files = data.get('files', [])

                if not files:
                    if all_files:
                        print(f"  ✓ Получено {len(all_files)} файлов")
                    else:
                        print(f"  ℹ Файлов не найдено")
                    return all_files

                all_files.extend(files)
                total = len(all_files)
                print(f"  → Партия {batch_num}: {len(files)} файлов (всего: {total})", end="\r")

                offset += DEFAULT_COUNT

                if len(files) < DEFAULT_COUNT:
                    print(f"  ✓ Получено {len(all_files)} файлов (завершено)     ")
                    return all_files

                time.sleep(0.1)

            elif response.status_code == 429:
                reset_time = int(response.headers.get('x-ratelimit-reset', 0))
                if reset_time > 0:
                    wait_time = max(1, (reset_time - int(time.time() * 1000)) // 1000)
                else:
                    wait_time = 5
                print(f"\n  ⏳ Rate limited! Ожидание {wait_time} сек...")
                time.sleep(wait_time + 1)
                # Не увеличиваем offset — повторяем тот же запрос
                continue
            else:
                print(f"\n  ⚠ Ошибка {response.status_code}")
                return all_files

        except requests.RequestException as e:
            print(f"\n  ⚠ Ошибка соединения: {e}")
            return all_files


def _build_file_url(file_info: Dict, filename: str, base_url: str = None) -> str:
    file_url = file_info.get('url', '')
    file_id = file_info.get('_id', '')
    _base = base_url or str(BASE_URL)

    if file_url.startswith('http'):
        return file_url
    if file_url.startswith('/'):
        return f"{_base}{file_url}"
    return f"{_base}/file-upload/{file_id}/{filename}"


def _download_file_task(idx: int, file_info: Dict, files_dir: Path,
                        headers: Dict, base_url: str) -> Tuple[int, bool, str]:
    filename = sanitize_filename(file_info.get('name', f'file_{idx}'))
    file_url = file_info.get('url', '')

    if not file_url:
        return idx, False, f"  ⚠ {idx}: {filename} - нет URL"

    # Проверяем, не скачан ли файл ранее
    existing_path = files_dir / filename
    if existing_path.exists() and existing_path.stat().st_size > 0:
        file_size = existing_path.stat().st_size / 1024
        return idx, True, f"  ✓ {idx}: {filename[:50]} ({file_size:.1f} KB) [кеш]"

    full_url = _build_file_url(file_info, filename, base_url)

    retries = 0
    last_error = f"  ⚠ {idx}: {filename} - превышено число попыток"
    while retries < MAX_RETRIES:
        try:
            response = requests.get(
                full_url,
                headers=headers,
                timeout=30,
                verify=True,
                stream=True
            )

            if response.status_code == 200:
                # Fix extension if Content-Type doesn't match
                content_type = response.headers.get('content-type', '').split(';')[0].strip()
                if content_type:
                    current_ext = os.path.splitext(filename)[1].lower()
                    expected_ext = mimetypes.guess_extension(content_type, strict=False)
                    # Map common content-type mismatches
                    if expected_ext == '.jpe':
                        expected_ext = '.jpg'
                    if expected_ext and current_ext and expected_ext != current_ext:
                        # Check if it's a genuine mismatch (e.g. video served as .jpg)
                        guessed_type = mimetypes.guess_type(filename)[0] or ''
                        if guessed_type.split('/')[0] != content_type.split('/')[0]:
                            filename = os.path.splitext(filename)[0] + expected_ext
                file_path = files_dir / filename
                file_size = 0
                with open(file_path, 'wb') as f:
                    for chunk in response.iter_content(chunk_size=8192):
                        f.write(chunk)
                        file_size += len(chunk)
                file_size_kb = file_size / 1024
                return idx, True, f"  ✓ {idx}: {filename[:50]} ({file_size_kb:.1f} KB)"

            if response.status_code == 404:
                return idx, False, f"  ⚠ {idx}: {filename} - не найден (404)"
            if response.status_code == 403:
                return idx, False, f"  ⚠ {idx}: {filename} - доступ запрещен (403)"
            if response.status_code == 429:
                wait_time = max(1, retries + 1)
                time.sleep(wait_time)
                # Rate limit — не считаем как retry
                continue
            return idx, False, f"  ⚠ {idx}: {filename} - ошибка {response.status_code}"

        except requests.exceptions.SSLError:
            return idx, False, f"  ⚠ {idx}: {filename} - SSL ошибка"
        except Exception as e:
            retries += 1
            time.sleep(DOWNLOAD_RETRY_DELAY * retries)
            last_error = f"  ⚠ {idx}: {filename} - {str(e)[:60]}"
    return idx, False, last_error


def _load_manifest(manifest_path: Path) -> Dict[str, str]:
    """Load a manifest JSON file mapping names to filenames"""
    if manifest_path.exists():
        try:
            with manifest_path.open("r", encoding="utf-8") as f:
                return json.load(f)
        except Exception:
            pass
    return {}


def _save_manifest(manifest_path: Path, manifest: Dict[str, str]):
    """Save a manifest JSON file"""
    with manifest_path.open("w", encoding="utf-8") as f:
        json.dump(manifest, f, ensure_ascii=False, indent=2)


def download_avatars(usernames: Set[str], avatars_dir: Path = EXPORTS_AVATARS_DIR) -> Dict[str, str]:
    """Download user avatars with manifest-based dedup"""
    if not usernames:
        return {}

    avatars_dir.mkdir(parents=True, exist_ok=True)
    manifest_path = avatars_dir / "manifest.json"
    manifest = _load_manifest(manifest_path)
    avatar_map: Dict[str, str] = {}
    newly_downloaded = 0

    for username in sorted(usernames):
        if not username:
            continue

        # Check manifest first (fast path)
        if username in manifest:
            cached_file = avatars_dir / manifest[username]
            if cached_file.exists():
                avatar_map[username] = f"avatars/{manifest[username]}"
                continue

        url = f"{BASE_URL}/avatar/{username}"
        try:
            response = requests.get(
                url,
                headers=HEADERS,
                timeout=AVATAR_TIMEOUT,
                verify=True
            )

            if response.status_code != 200 or not response.content:
                print(f"  ⚠ Аватар {username}: ошибка {response.status_code}")
                continue

            content_type = response.headers.get('content-type', 'image/png').split(';')[0]
            ext = mimetypes.guess_extension(content_type) or '.png'
            filename = f"{username}{ext}"
            file_path = avatars_dir / filename
            with open(file_path, 'wb') as f:
                f.write(response.content)

            manifest[username] = filename
            avatar_map[username] = f"avatars/{filename}"
            newly_downloaded += 1

        except requests.exceptions.RequestException as e:
            print(f"  ⚠ Аватар {username}: {str(e)[:60]}")
            continue

    if newly_downloaded:
        _save_manifest(manifest_path, manifest)
        print(f"  ✓ Downloaded {newly_downloaded} new avatars (total: {len(manifest)})")
    else:
        print(f"  ℹ Avatar cache up to date ({len(manifest)} entries)")

    return avatar_map


def download_files(files: List[Dict], room_name: str, files_dir: Path, progress_callback=None):
    """Download files from a room to the specified directory"""
    if not files:
        return

    files_dir.mkdir(parents=True, exist_ok=True)

    print(f"\n  Downloading {len(files)} files to {files_dir}/\n")

    frozen_headers = dict(HEADERS)
    frozen_base_url = str(BASE_URL)

    results = []
    completed_count = 0
    total = len(files)
    max_workers = min(MAX_DOWNLOAD_WORKERS, total)

    with ThreadPoolExecutor(max_workers=max_workers) as executor:
        futures = {
            executor.submit(_download_file_task, idx, file_info, files_dir,
                            frozen_headers, frozen_base_url): idx
            for idx, file_info in enumerate(files, 1)
        }
        for future in as_completed(futures):
            results.append(future.result())
            completed_count += 1
            if progress_callback:
                progress_callback(completed_count, total)

    results.sort(key=lambda item: item[0])

    downloaded = sum(1 for _, ok, _ in results if ok)
    failed = len(results) - downloaded

    for _, _, line in results:
        print(line)

    print(f"\n  Result: {downloaded} downloaded, {failed} errors")


def auto_generate_html(export_data: Dict, html_file: str, attachments_dir: Optional[str], base_dir: Optional[str] = None) -> bool:
    """Сгенерировать HTML, используя convert.py"""
    try:
        import convert as converter
    except Exception as e:
        print(f"  ⚠ Автоконвертация недоступна (convert.py не найден или содержит ошибки): {e}")
        return False

    if not hasattr(converter, "create_html"):
        print("  ⚠ В convert.py отсутствует функция create_html. Пропускаю автоконвертацию.")
        return False

    files_dir = attachments_dir if attachments_dir and os.path.exists(attachments_dir) else None
    base_dir = base_dir if base_dir and os.path.exists(base_dir) else None

    try:
        converter.create_html(export_data, html_file, files_dir, base_dir)
        return True
    except Exception as e:
        print(f"  ⚠ Ошибка при генерации HTML: {e}")
        return False


def fix_existing_html_files():
    """Исправляет file:// ссылки в существующих HTML файлах"""
    from convert import fix_file_urls_in_html

    print_header("Rocket.Chat Исправление HTML файлов")

    if not EXPORTS_CHATS_DIR.exists():
        print("  ℹ Папка экспорта не найдена")
        return

    fixed_count = 0
    total_count = 0

    for export_dir in EXPORTS_CHATS_DIR.iterdir():
        if not export_dir.is_dir():
            continue

        html_files = list(export_dir.glob("*.html"))
        for html_file in html_files:
            total_count += 1
            if fix_file_urls_in_html(str(html_file)):
                fixed_count += 1

    print(f"  ✓ Исправлено {fixed_count} из {total_count} HTML файлов")


def main():
    """Главная функция"""
    ensure_tokens_loaded()
    print_header("Rocket.Chat Экспорт одной комнаты")

    # Шаг 1: Получить список комнат
    print_section("ШАГ 1: ЗАГРУЗКА СПИСКА КОМНАТ")
    rooms = get_subscriptions()

    if not rooms:
        print("  ✗ Ошибка: не удалось загрузить комнаты")
        sys.exit(1)

    # Шаг 2: Показать список и получить выбор
    print_section("ШАГ 2: ВЫБОР КОМНАТЫ")
    room_map, search_entries = display_rooms_list(rooms)
    selected_rooms = get_room_selection(room_map, search_entries)

    if not selected_rooms:
        sys.exit(0)

    # Экспортировать каждую выбранную комнату
    total_rooms = len(selected_rooms)
    for room_idx, selected_room in enumerate(selected_rooms, 1):
        if total_rooms > 1:
            print(f"\n{'='*80}")
            print(f"  ЭКСПОРТ {room_idx} ИЗ {total_rooms}")
            print(f"{'='*80}\n")

        room_name = selected_room.get('name')
        room_id = selected_room.get('rid')
        room_type = selected_room.get('t')
        room_type_name = ROOM_TYPE_NAMES.get(room_type, room_type)
        room_fname = selected_room.get('fname')
        room_username = selected_room.get('u', {}).get('username') if isinstance(selected_room.get('u'), dict) else None
        room_usernames = selected_room.get('usernames')

        print(f"\n  ✓ Выбрана: {room_name} ({room_type_name})")

        EXPORTS_DIR.mkdir(exist_ok=True)
        EXPORTS_CHATS_DIR.mkdir(parents=True, exist_ok=True)

        # === Canonical folder: one per room, merge on re-export ===
        safe_room_name = re.sub(r'[/<>:"|?*\\]', '_', room_name)
        base_name = f"export_{safe_room_name}"
        run_dir = EXPORTS_CHATS_DIR / base_name
        run_dir.mkdir(parents=True, exist_ok=True)
        attachments_dir = run_dir / "files"
        json_path = run_dir / f"{base_name}.json"
        html_path = run_dir / f"{base_name}.html"

        # Load existing export data for merge (if any)
        prev_data = None
        prev_messages_by_id = {}
        prev_files_by_id = {}
        since_timestamp = None

        if json_path.exists():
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
                prev_stats = prev_data.get("statistics", {})
                prev_range = prev_stats.get("date_range", {})
                prev_latest = prev_range.get("latest")
                prev_partial = prev_data.get("partial", False)

                print(f"  ℹ Найден существующий экспорт: {len(prev_messages_by_id)} сообщений, {len(prev_files_by_id)} файлов")
                if prev_partial:
                    print(f"  ℹ Предыдущий экспорт был неполным (partial)")

                # Ask user: merge or overwrite?
                if prev_messages_by_id:
                    action = input("  Докачать новые данные (d) или перезаписать с нуля (o)? [d/o]: ").strip().lower()
                    if action == 'o':
                        print("  → Перезаписываем с нуля")
                        prev_data = None
                        prev_messages_by_id = {}
                        prev_files_by_id = {}
                    else:
                        print("  → Докачиваем новые данные")
                        if prev_latest:
                            since_timestamp = prev_latest
                            print(f"  ℹ Будут загружены сообщения новее {prev_latest}")
            except Exception as e:
                print(f"  ⚠ Не удалось прочитать предыдущий экспорт: {e}")

        # Also find and merge any old timestamped exports of this room
        for old_dir in EXPORTS_CHATS_DIR.iterdir():
            if not old_dir.is_dir() or old_dir == run_dir:
                continue
            if not old_dir.name.startswith(f"export_{safe_room_name}_2"):
                continue
            old_jsons = list(old_dir.glob("*.json"))
            if not old_jsons:
                continue
            try:
                with old_jsons[0].open("r", encoding="utf-8") as f:
                    old_data = json.load(f)
                old_room = old_data.get("room", {}).get("name")
                if old_room != room_name:
                    continue
                merged_from_old = 0
                for m in old_data.get("messages", []):
                    mid = m.get("_id")
                    if mid and mid not in prev_messages_by_id:
                        prev_messages_by_id[mid] = m
                        merged_from_old += 1
                for fi in old_data.get("files", []):
                    fid = fi.get("_id")
                    if fid and fid not in prev_files_by_id:
                        prev_files_by_id[fid] = fi
                # Move attachment files from old dir into canonical dir
                old_files_dir = old_dir / "files"
                if old_files_dir.exists():
                    attachments_dir.mkdir(parents=True, exist_ok=True)
                    for fpath in old_files_dir.iterdir():
                        if fpath.is_file():
                            dest = attachments_dir / fpath.name
                            if not dest.exists():
                                shutil.move(str(fpath), str(dest))
                # Remove old timestamped directory
                shutil.rmtree(old_dir)
                if merged_from_old:
                    print(f"  ✓ Объединён старый экспорт {old_dir.name}: +{merged_from_old} сообщений")
                else:
                    print(f"  ✓ Удалён дублирующий экспорт {old_dir.name}")
            except Exception:
                continue

        # === Fetch messages (with skip support) ===
        step = 3
        was_skipped = False
        messages = []
        files = []

        try:
            print_section(f"ШАГ {step}: ЭКСПОРТ СООБЩЕНИЙ")
            if since_timestamp:
                print(f"  ℹ Инкрементальная загрузка (с {since_timestamp[:19]})")
                messages = get_incremental_messages(room_id, room_type, room_name, since_timestamp)
            else:
                messages = get_all_messages(room_id, room_type, room_name)

            step += 1
            print_section(f"ШАГ {step}: ДОЗАГРУЗКА ТРЕДОВ")
            messages = enrich_messages_with_threads(messages, room_name)

            step += 1
            print_section(f"ШАГ {step}: ПОЛУЧЕНИЕ СПИСКА ФАЙЛОВ")
            files = get_all_files(room_id, room_type, room_name)
            existing_file_ids = {f.get('_id') for f in files if f.get('_id')}
            external_files = collect_external_attachments(messages, existing_file_ids)
            if external_files:
                print(f"  ✓ Найдено {len(external_files)} дополнительных вложений из цитат/ссылок")
                files.extend(external_files)

        except KeyboardInterrupt:
            was_skipped = True
            print(f"\n\n  ⚡ Экспорт прерван пользователем (Skip)")
            print(f"  ℹ Сохраняем то, что успели загрузить: {len(messages)} сообщений")

        # === Merge with previous data ===
        if prev_messages_by_id:
            new_count = 0
            for m in messages:
                mid = m.get("_id")
                if mid and mid not in prev_messages_by_id:
                    prev_messages_by_id[mid] = m
                    new_count += 1
                elif mid:
                    prev_messages_by_id[mid] = m  # update existing
            messages = sorted(prev_messages_by_id.values(), key=lambda m: m.get('ts', ''))
            print(f"  ✓ Объединено: {len(messages)} сообщений всего (+{new_count} новых)")

        if prev_files_by_id:
            for fi in files:
                fid = fi.get("_id")
                if fid:
                    prev_files_by_id[fid] = fi
            files = list(prev_files_by_id.values())

        # === Save JSON ===
        step += 1
        print_section(f"ШАГ {step}: СОХРАНЕНИЕ ДАННЫХ")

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
                "base_url": str(BASE_URL)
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

        # Preserve previous meta fields if present
        if prev_data:
            old_meta = prev_data.get("meta", {})
            for key in ("avatars", "custom_emojis"):
                if key in old_meta and key not in export_data["meta"]:
                    export_data["meta"][key] = old_meta[key]

        try:
            with json_path.open("w", encoding="utf-8") as f:
                json.dump(export_data, f, ensure_ascii=False, indent=2)
            print(f"  ✓ JSON сохранен: {json_path}")
        except Exception as e:
            print(f"  ✗ Ошибка при сохранении: {e}")
            print(f"  ⚠ Пропускаем эту комнату и продолжаем...")
            continue

        # === Download files (with skip support) ===
        step += 1
        try:
            if files and not was_skipped:
                print_section(f"ШАГ {step}: ЗАГРУЗКА ФАЙЛОВ")
                download_files(files, room_name, attachments_dir)
                step += 1

            # Аватары
            if not was_skipped:
                print_section(f"ШАГ {step}: ЗАГРУЗКА АВАТАРОВ")
                usernames = {
                    msg.get('u', {}).get('username')
                    for msg in messages
                    if msg.get('u', {}).get('username')
                }
                avatar_map = download_avatars(usernames)
                export_data.setdefault('meta', {})['avatars'] = avatar_map
                step += 1

                print_section(f"ШАГ {step}: ЗАГРУЗКА КАСТОМНЫХ ЭМОДЗИ")
                custom_emoji_map = download_custom_emojis(run_dir)
                export_data.setdefault('meta', {})['custom_emojis'] = custom_emoji_map
                step += 1
        except KeyboardInterrupt:
            was_skipped = True
            export_data["partial"] = True
            print(f"\n\n  ⚡ Загрузка файлов прервана пользователем")

        # Re-save JSON with updated meta (avatars, emojis) or partial flag
        try:
            with json_path.open("w", encoding="utf-8") as f:
                json.dump(export_data, f, ensure_ascii=False, indent=2)
        except Exception:
            pass

        # === Generate HTML ===
        print_section(f"ШАГ {step}: КОНВЕРТАЦИЯ В HTML")
        html_generated = auto_generate_html(
            export_data,
            str(html_path),
            str(attachments_dir) if files else None,
            base_dir=str(run_dir)
        )
        if html_generated:
            print(f"  ✓ HTML saved: {html_path}")
        else:
            print("  ⚠ Failed to generate HTML automatically. Use convert.py manually if needed.")

        # === Generate Markdown ===
        md_path = run_dir / f"{dir_name}.md"
        try:
            import convert as converter
            converter.create_markdown(export_data, str(md_path),
                                      files_dir=str(attachments_dir) if files else None)
            print(f"  ✓ Markdown saved: {md_path}")
        except Exception as e:
            print(f"  ⚠ Markdown generation failed: {e}")

        # === Generate PDF (optional) ===
        pdf_path = run_dir / f"{dir_name}.pdf"
        try:
            import convert as converter
            converter.create_pdf(str(html_path), str(pdf_path))
            print(f"  ✓ PDF saved: {pdf_path}")
        except ImportError:
            print("  ℹ PDF generation skipped (WeasyPrint not installed)")
        except Exception as e:
            print(f"  ⚠ PDF generation failed: {e}")

        # Финальный отчет
        if was_skipped:
            print_header("ЭКСПОРТ СОХРАНЕН (НЕПОЛНЫЙ)")
            print(f"  ⚠ Экспорт прерван — данные неполные.")
            print(f"  ℹ Запустите экспорт этой комнаты повторно, чтобы докачать.")
        else:
            print_header("ЭКСПОРТ ЗАВЕРШЕН!")

        print(f"  Комната:        {room_name}")
        print(f"  Тип:            {room_type_name}")
        print(f"  Сообщений:      {len(messages)}")
        print(f"  Файлов:         {len(files)}")
        print(f"  JSON файл:      {json_path}")
        print(f"  HTML файл:      {html_path if html_generated else 'не создан'}")
        if files:
            print(f"  Папка файлов:   {attachments_dir}/")

        if messages:
            print(f"  Дата первого:   {messages[-1]['ts']}")
            print(f"  Дата последнего: {messages[0]['ts']}")

            print()

    # Обновить индекс после всех экспортов
    print_section("ОБНОВЛЕНИЕ ИНДЕКСА")
    build_exports_index()
    print(f"  ✓ Индекс обновлён: {INDEX_FILE}")


def build_exports_index():
    EXPORTS_DIR.mkdir(exist_ok=True)
    EXPORTS_CHATS_DIR.mkdir(parents=True, exist_ok=True)
    entries = []

    # Перенос старых экспортов из корня exports/ в exports/chats/
    for legacy_dir in EXPORTS_DIR.iterdir():
        if not legacy_dir.is_dir():
            continue
        if legacy_dir.name in {"chats"}:
            continue
        if not legacy_dir.name.startswith("export_"):
            continue
        target = EXPORTS_CHATS_DIR / legacy_dir.name
        if target.exists():
            continue
        try:
            shutil.move(str(legacy_dir), str(target))
        except Exception as move_error:
            print(f"  ⚠ Не удалось переместить {legacy_dir} -> {target}: {move_error}")

    latest_exports = {}
    all_avatars = {}  # username -> avatar_url (собираем из всех экспортов)

    for export_dir in sorted(EXPORTS_CHATS_DIR.iterdir(), key=os.path.getmtime, reverse=True):
        if not export_dir.is_dir():
            continue
        json_files = list(export_dir.glob("*.json"))
        html_files = list(export_dir.glob("*.html"))
        if not json_files or not html_files:
            continue

        json_path = json_files[0]
        html_path = html_files[0]

        try:
            with json_path.open("r", encoding="utf-8") as f:
                data = json.load(f)
        except Exception:
            continue

        room = data.get("room", {})
        stats = data.get("statistics", {})
        export_date = data.get("export_date")
        meta = data.get("meta", {})
        avatars = meta.get("avatars", {})
        for uname, url in avatars.items():
            if uname not in all_avatars:
                all_avatars[uname] = url
        try:
            dt = datetime.fromisoformat(export_date.replace("Z", "+00:00")) if export_date else None
            date_display = dt.strftime("%d.%m.%Y %H:%M") if dt else export_date
        except Exception:
            date_display = export_date

        room_key = room.get("name") or room.get("id") or export_dir.name
        search_fields = [
            room.get("name"),
            room.get("fname"),
            room.get("username"),
            room.get("u", {}).get("username") if isinstance(room.get("u"), dict) else None,
        ]
        usernames = room.get("usernames")
        if isinstance(usernames, list):
            search_fields.extend(usernames)
        search_text = " ".join(str(v).lower() for v in search_fields if v)
        
        # Собрать текст сообщений для глобального поиска (ограничено для экономии памяти)
        messages = data.get("messages", [])
        message_texts = []
        # Индексируем последние 200 сообщений — достаточно для поиска, не перегружает память
        indexed_messages = messages[-200:] if len(messages) > 200 else messages
        for msg in indexed_messages:
            msg_text = msg.get("msg", "")
            if msg_text:
                message_texts.append(msg_text.lower()[:200])  # обрезаем длинные сообщения
            u = msg.get("u") or {}
            uname = u.get("username", "")
            fname = u.get("name", "")
            if uname:
                message_texts.append(uname.lower())
            if fname:
                message_texts.append(fname.lower())
        messages_content = " ".join(message_texts)
        # Освобождаем память — messages больше не нужен для записи в entries
        del messages

        # Последнее сообщение для превью в сайдбаре
        last_msg_preview = ""
        if messages:
            for msg in reversed(messages):
                txt = msg.get("msg", "").strip()
                if txt:
                    last_msg_preview = txt[:80]
                    break

        is_partial = data.get("partial", False)

        if room_key in latest_exports:
            continue
        latest_exports[room_key] = {
            "title": room.get("name", "Unknown"),
            "type": room.get("type_name", room.get("type")),
            "type_code": room.get("type"),
            "fname": room.get("fname"),
            "username": room.get("name") or room.get("u", {}).get("username"),
            "messages": stats.get("total_messages"),
            "files": stats.get("total_files"),
            "date": date_display or "N/A",
            "html_path": f"chats/{export_dir.name}/{html_path.name}",
            "search": search_text or (room.get("name", "").lower()),
            "messages_content": messages_content,
            "export_dir": export_dir.name,
            "last_msg_preview": last_msg_preview,
            "partial": is_partial,
        }

    entries = list(latest_exports.values())

    # Собрать всех пользователей из всех экспортов
    all_users = {}  # username -> {name, username}
    for export_dir in EXPORTS_CHATS_DIR.iterdir():
        if not export_dir.is_dir():
            continue
        for jf in export_dir.glob("*.json"):
            try:
                with jf.open("r", encoding="utf-8") as f:
                    d = json.load(f)
                for msg in d.get("messages", []):
                    u = msg.get("u") or {}
                    uname = u.get("username", "")
                    fname = u.get("name", "")
                    if uname and uname not in all_users:
                        all_users[uname] = {"username": uname, "name": fname}
            except Exception:
                continue

    # Генерируем HTML элементов сайдбара
    sidebar_html = ""
    # Данные для глобального поиска (вместо data-messages в HTML-атрибутах)
    search_data = []

    if entries:
        for entry in entries:
            data_path = html_escape(entry["html_path"])
            search_value = html_escape(entry.get("search") or entry.get("title", "").lower())
            messages = entry.get("messages")
            files_cnt = entry.get("files")
            type_label = entry.get("type") or "—"
            date_label = entry.get("date") or "N/A"
            type_code = entry.get("type_code")
            is_direct = type_code == "d"

            avatar_url = None
            if is_direct and entry.get("username"):
                avatar_url = all_avatars.get(entry["username"])

            icon = "#"
            if type_code == "p":
                icon = "🔒"
            elif is_direct:
                icon = "@"
            display_title = entry.get("title") or "Чат"
            subtitle_text = type_label
            if is_direct:
                display_title = entry.get("fname") or entry.get("title") or "Личные сообщения"
                username = entry.get("username") or ""
                subtitle_text = username if username else "Личные сообщения"
            meta_text = f"{type_label or '—'} • {messages if messages is not None else 0} сообщений • {files_cnt if files_cnt is not None else 0} файлов • экспорт {date_label}"

            if avatar_url:
                icon_html = f'<img src="{html_escape(avatar_url)}" alt="avatar" class="item-avatar">'
            else:
                icon_html = f'<span class="item-icon-symbol">{html_escape(icon)}</span>'

            msg_count = messages if messages is not None else 0
            preview_text = html_escape(entry.get("last_msg_preview", ""))
            export_dir_name = html_escape(entry.get("export_dir", ""))

            partial_badge = '<span class="partial-badge" title="Экспорт неполный — можно докачать">⚠ неполный</span>' if entry.get("partial") else ''
            sidebar_html += f'''        <div class="export-item{' direct' if is_direct else ''}{' partial' if entry.get("partial") else ''}" data-path="{data_path}" data-search="{search_value}" data-title="{html_escape(display_title)}" data-meta="{html_escape(meta_text)}" data-icon="{html_escape(icon)}" data-messages="{msg_count}" data-exportdir="{export_dir_name}">
          <div class="item-icon">
            {icon_html}
          </div>
          <div class="item-text">
            <div class="item-title">{html_escape(display_title)}{partial_badge}</div>
            <div class="item-subtitle">{html_escape(subtitle_text or "")}</div>
            {f'<div class="item-preview">{preview_text}</div>' if preview_text else ''}
          </div>
          <button class="item-delete" title="Delete export">&#10005;</button>
        </div>
'''
            search_data.append({
                "title": display_title,
                "path": entry["html_path"],
                "icon": icon,
                "meta": meta_text,
                "content": entry.get("messages_content", "")
            })
    else:
        sidebar_html = '        <div class="export-item">Пока нет экспортов</div>\n'

    # Загружаем HTML-шаблон
    template_path = Path(__file__).parent / "templates" / "exports_index.html"
    template = template_path.read_text(encoding="utf-8")

    # JSON для глобального поиска
    # Экранируем </script> и <!-- чтобы не сломать HTML-парсер
    def safe_json_for_html(data):
        raw = json.dumps(data, ensure_ascii=False)
        return raw.replace("</", "<\\/").replace("<!--", "<\\!--")

    search_data_tag = f'<script id="chatSearchData" type="application/json">{safe_json_for_html(search_data)}</script>'
    # JSON со списком пользователей для автокомплита
    users_list = sorted(all_users.values(), key=lambda u: u["username"])
    users_data_tag = f'<script id="usersData" type="application/json">{safe_json_for_html(users_list)}</script>'

    html = template.replace("<!-- SIDEBAR_ITEMS -->", sidebar_html + search_data_tag + users_data_tag)

    INDEX_FILE.write_text(html, encoding="utf-8")




if __name__ == "__main__":
    main()
