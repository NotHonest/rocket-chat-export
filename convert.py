#!/usr/bin/env python3
"""
Rocket.Chat JSON → HTML конвертер (ФИНАЛЬНАЯ ВЕРСИЯ)
✓ Поддержка реплаев/потоков
✓ Красивые ссылки с текстом
✓ Локальные картинки с file:// путями
✓ Полная обработка всех типов markdown
✓ Все типы данных обработаны
✓ ORDERED_LIST и LIST_ITEM работают
"""

import json
import os
import re
import sys
import unicodedata
from datetime import datetime
from pathlib import Path
from typing import Optional, Dict, List, Tuple, Set
from urllib.parse import unquote, urlparse

def load_export(json_file):
    print(f"Загрузка {json_file}...", end="", flush=True)
    with open(json_file, 'r', encoding='utf-8') as f:
        data = json.load(f)
    print(" OK")
    return data

def format_timestamp(ts):
    try:
        dt = datetime.fromisoformat(ts.replace('Z', '+00:00'))
        return dt.strftime('%d.%m.%Y %H:%M:%S')
    except Exception:
        return ts

def format_timestamp_short(ts):
    """Короткий формат для отображения периодов (без секунд)"""
    try:
        dt = datetime.fromisoformat(ts.replace('Z', '+00:00'))
        return dt.strftime('%d.%m.%Y %H:%M')
    except Exception:
        return ts

def escape_html(text):
    if not isinstance(text, str):
        text = str(text) if text is not None else ""
    return (text
            .replace('&', '&amp;')
            .replace('<', '&lt;')
            .replace('>', '&gt;')
            .replace('"', '&quot;')
            .replace("'", '&#39;'))

def _detect_file_type(file_path_str: str, output_dir: Optional[Path] = None) -> Optional[str]:
    """Detect real file type by magic bytes. Returns 'image', 'video', or None."""
    try:
        # Resolve relative to output dir
        p = Path(file_path_str)
        if not p.is_absolute() and output_dir:
            p = Path(output_dir) / p
        if not p.exists():
            return None
        with open(p, 'rb') as f:
            header = f.read(12)
        if len(header) < 4:
            return None
        # MP4/MOV: 'ftyp' at offset 4
        if header[4:8] == b'ftyp':
            return 'video'
        # AVI
        if header[:4] == b'RIFF' and header[8:12] == b'AVI ':
            return 'video'
        # WebM/MKV (EBML)
        if header[:4] == b'\x1a\x45\xdf\xa3':
            return 'video'
        # JPEG
        if header[:2] == b'\xff\xd8':
            return 'image'
        # PNG
        if header[:4] == b'\x89PNG':
            return 'image'
        # GIF
        if header[:4] == b'GIF8':
            return 'image'
        # WebP
        if header[:4] == b'RIFF' and header[8:12] == b'WEBP':
            return 'image'
    except Exception:
        pass
    return None


def sanitize_filename(name: str) -> str:
    """Replace characters that are illegal or problematic in filenames across OS."""
    # : is especially problematic on macOS (HFS+/APFS converts to /)
    return re.sub(r'[:<>"|?*\\]', '_', name)


def _format_plain_text(text: str) -> str:
    """Format plain text msg: handle ```code blocks``` and `inline code`, then escape."""
    if not text:
        return ""
    # Split by ``` for code blocks
    parts = text.split('```')
    result = []
    for i, part in enumerate(parts):
        if i % 2 == 1:
            # Inside a code block
            code = part.lstrip('\n')
            result.append(f'<pre class="code-block"><code>{escape_html(code)}</code></pre>')
        else:
            # Handle `inline code`
            inline_parts = part.split('`')
            for j, ip in enumerate(inline_parts):
                if j % 2 == 1:
                    result.append(f'<code class="inline-code">{escape_html(ip)}</code>')
                else:
                    result.append(escape_html(ip))
    return ''.join(result)


def normalize_filename(value):
    if not value or not isinstance(value, str):
        return None
    cleaned = value.strip()
    if not cleaned:
        return None
    cleaned = cleaned.split('?')[0].split('#')[0]
    if '/' in cleaned:
        cleaned = cleaned.split('/')[-1]
    cleaned = unquote(cleaned)
    if not cleaned:
        return None
    return sanitize_filename(cleaned)

def resolve_local_file_url(candidate_names, files_dir, file_lookup=None, file_id=None, output_dir=None):
    def _make_relative(path):
        """Вернуть путь относительно output_dir (HTML-файла)."""
        resolved = path.resolve()
        effective_dir = output_dir
        if effective_dir:
            try:
                return str(resolved.relative_to(effective_dir)).replace("\\", "/")
            except ValueError:
                return str(os.path.relpath(resolved, effective_dir)).replace("\\", "/")
        return str(resolved).replace("\\", "/")

    if file_lookup and file_id:
        path = file_lookup.get(file_id)
        if path and path.exists():
            return _make_relative(path)
    if not files_dir:
        return None
    base = Path(files_dir)
    if not base.exists():
        return None
    for name in candidate_names:
        normalized = normalize_filename(name)
        if not normalized:
            continue
        variants = {normalized}
        # Also try original name without sanitization (for old exports)
        raw = name.strip().split('?')[0].split('#')[0]
        if '/' in raw:
            raw = raw.split('/')[-1]
        raw = unquote(raw)
        if raw and raw != normalized:
            variants.add(raw)
        lower_name = normalized.lower()
        if lower_name.startswith('thumb-'):
            variants.add(normalized[6:])
        if lower_name.startswith('thumb_'):
            variants.add(normalized[6:])
        for variant in variants:
            candidate = base / variant
            if candidate.exists():
                return _make_relative(candidate)
        # Fallback: search recursively for the file by name (handles macOS colon→subdir issue)
        for variant in variants:
            found = list(base.rglob(variant))
            if found:
                return _make_relative(found[0])
        # Fallback: file may have been saved with corrected extension (e.g. .jpg→.mp4)
        for variant in variants:
            stem = Path(variant).stem
            if stem:
                matches = list(base.glob(f"{stem}.*"))
                if matches:
                    return _make_relative(matches[0])
    return None


def parse_file_id_from_url(value: str) -> Optional[str]:
    if not value or not isinstance(value, str):
        return None
    parsed = urlparse(value)
    path = parsed.path if parsed.scheme else value
    if not path:
        return None
    parts = path.strip('/').split('/')
    if len(parts) >= 3 and parts[0] == 'file-upload':
        return parts[1]
    return None

def get_local_file_size(local_url):
    if not local_url or not local_url.startswith('file://'):
        return None
    try:
        parsed = urlparse(local_url)
        path = Path(unquote(parsed.path))
        if path.exists():
            return path.stat().st_size
    except OSError:
        return None
    return None

def format_file_size(size_bytes):
    if size_bytes in (None, '', 0):
        return "—"
    try:
        size = int(float(size_bytes))
    except (TypeError, ValueError):
        return "—"
    if size >= 1024 * 1024:
        return f"{size / (1024 * 1024):.1f} MB"
    if size >= 1024:
        return f"{size / 1024:.1f} KB"
    return f"{size} B"

EMOJI_SHORTCODE_MAP = {
    # Жесты и руки
    "handshake": "🤝",
    "thumbsup": "👍",
    "thumbs_up": "👍",
    "+1": "👍",
    "thumbsdown": "👎",
    "thumbs_down": "👎",
    "-1": "👎",
    "ok_hand": "👌",
    "wave": "👋",
    "clap": "👏",
    "raised_hands": "🙌",
    "pray": "🙏",
    "muscle": "💪",
    "point_up": "☝️",
    "point_up_2": "☝️",
    "point_down": "👇",
    "point_left": "👈",
    "point_right": "👉",
    "v": "✌️",
    "fist": "✊",
    
    # Лица - положительные
    "smile": "😄",
    "smiley": "😃",
    "grinning": "😀",
    "grin": "😁",
    "laughing": "😆",
    "satisfied": "😆",
    "joy": "😂",
    "sweat_smile": "😅",
    "blush": "😊",
    "innocent": "😇",
    "slight_smile": "🙂",
    "slightly_smiling_face": "🙂",
    "upside_down_face": "🙃",
    "wink": "😉",
    "relieved": "😌",
    "relieved_face": "😌",
    "smiling_face_with_3_hearts": "🥰",
    "smiling_face_with_three_hearts": "🥰",
    "heart_eyes": "😍",
    "kissing_heart": "😘",
    "kissing": "😗",
    "kissing_smiling_eyes": "😙",
    "kissing_closed_eyes": "😚",
    "yum": "😋",
    "stuck_out_tongue": "😛",
    "stuck_out_tongue_winking_eye": "😜",
    "stuck_out_tongue_closed_eyes": "😝",
    "sunglasses": "😎",
    "star_struck": "🤩",
    
    # Лица - нейтральные и негативные
    "neutral_face": "😐",
    "expressionless": "😑",
    "no_mouth": "😶",
    "smirk": "😏",
    "unamused": "😒",
    "disappointed": "😞",
    "pensive": "😔",
    "worried": "😟",
    "confused": "😕",
    "slightly_frowning_face": "🙁",
    "frowning_face": "☹️",
    "persevere": "😣",
    "confounded": "😖",
    "tired_face": "😫",
    "weary": "😩",
    "cry": "😢",
    "sob": "😭",
    "triumph": "😤",
    "angry": "😠",
    "rage": "😡",
    "open_mouth": "😮",
    "astonished": "😲",
    "flushed": "😳",
    "scream": "😱",
    "fearful": "😨",
    "cold_sweat": "😰",
    "hushed": "😯",
    "frowning": "😦",
    "anguished": "😧",
    "dizzy_face": "😵",
    "mask": "😷",
    "sleeping": "😴",
    "zzz": "💤",
    "sweat": "😓",
    
    # Животные
    "dog": "🐶",
    "cat": "🐱",
    "mouse": "🐭",
    "cow": "🐮",
    "pig": "🐷",
    "monkey": "🐵",
    "see_no_evil": "🙈",
    "hear_no_evil": "🙉",
    "speak_no_evil": "🙊",
    
    # Еда
    "coffee": "☕️",
    "tea": "🍵",
    "beer": "🍺",
    "beers": "🍻",
    "wine_glass": "🍷",
    "cocktail": "🍸",
    "cake": "🎂",
    "pizza": "🍕",
    "hamburger": "🍔",
    
    # Объекты и символы
    "rocket": "🚀",
    "fire": "🔥",
    "tada": "🎉",
    "sparkles": "✨",
    "boom": "💥",
    "white_check_mark": "✅",
    "heavy_check_mark": "✔️",
    "x": "❌",
    "warning": "⚠️",
    "information_source": "ℹ️",
    "bulb": "💡",
    "star": "⭐️",
    "heart": "❤️",
    "red_heart": "❤️",
    "hearts": "❤️",
    "broken_heart": "💔",
    "kiss": "💋",
    "eyes": "👀",
    "santa": "🎅",
    "santa_claus": "🎅",
    "gift": "🎁",
    "phone": "☎️",
    "telephone": "☎️",
    "moneybag": "💰",
    "money_bag": "💰",
    "poop": "💩",
    "hankey": "💩",
    "shit": "💩",
    "thinking": "🤔",
    "thinking_face": "🤔",
}

EMOJI_ALIAS_MAP: Dict[str, str] = {}

CUSTOM_EMOJI_LOOKUP: Dict[str, str] = {}
emoji_lib = None  # lazy-loaded third-party helper


def normalize_shortcode(short_code: str) -> str:
    if not short_code:
        return ""
    return short_code.strip(": ").lower()


def _load_emoji_alias_map() -> Dict[str, str]:
    global emoji_lib, EMOJI_ALIAS_MAP
    if EMOJI_ALIAS_MAP:
        return EMOJI_ALIAS_MAP

    if emoji_lib is False:
        return {}

    if emoji_lib is None:
        try:
            import emoji as _emoji  # type: ignore
            emoji_lib = _emoji
        except Exception:
            emoji_lib = False
            return {}

    alias_sources = []
    for attr in ("EMOJI_ALIAS_UNICODE_ENGLISH", "EMOJI_ALIAS_UNICODE"):
        alias_dict = getattr(emoji_lib, attr, None)
        if isinstance(alias_dict, dict):
            alias_sources.append(alias_dict)

    alias_map: Dict[str, str] = {}
    for source in alias_sources:
        for key, value in source.items():
            if not isinstance(value, str):
                continue
            normalized_key = key.strip(': ').lower()
            alias_map[normalized_key] = value
            normalized_key = normalized_key.replace('-', '_')
            alias_map.setdefault(normalized_key, value)
    EMOJI_ALIAS_MAP = alias_map
    return alias_map


def shortcode_to_unicode(short_code: str) -> Optional[str]:
    normalized = normalize_shortcode(short_code)
    if not normalized:
        return None

    if normalized in EMOJI_SHORTCODE_MAP:
        return EMOJI_SHORTCODE_MAP[normalized]

    candidate = normalized.replace('-', ' ').replace('_', ' ').upper()
    try:
        return unicodedata.lookup(candidate)
    except KeyError:
        pass

    if not candidate.endswith(" SIGN"):
        try:
            return unicodedata.lookup(f"{candidate} SIGN")
        except KeyError:
            pass

    alias_map = _load_emoji_alias_map()
    if alias_map:
        variants = {
            normalized,
            normalized.replace('-', '_'),
            normalized.replace('_', '-'),
        }
        for variant in variants:
            result = alias_map.get(variant)
            if result:
                return result

    return None


def render_emoji_html(short_code: Optional[str], unicode_symbol: Optional[str] = None, is_big: bool = False) -> str:
    normalized = normalize_shortcode(short_code or "")

    if unicode_symbol:
        css_class = "emoji-icon"
        if is_big:
            css_class += " emoji-icon-big"
        return f'<span class="{css_class}">{escape_html(unicode_symbol)}</span>'

    custom_path = CUSTOM_EMOJI_LOOKUP.get(normalized)
    if custom_path:
        css_class = "emoji-image"
        if is_big:
            css_class += " emoji-image-big"
        alt_text = normalized or short_code or "emoji"
        return f'<img src="{escape_html(custom_path)}" alt=":{escape_html(alt_text)}:" class="{css_class}">'

    unicode_symbol = shortcode_to_unicode(short_code)
    display = unicode_symbol or f":{normalized}:"
    css_class = "emoji-icon"
    if is_big:
        css_class += " emoji-icon-big"
    return f'<span class="{css_class}">{escape_html(display)}</span>'


def set_custom_emoji_lookup(lookup: Dict[str, str]):
    CUSTOM_EMOJI_LOOKUP.clear()
    CUSTOM_EMOJI_LOOKUP.update({normalize_shortcode(k): v for k, v in lookup.items() if k and v})


def normalize_search_text(*parts: str) -> str:
    combined = ' '.join(part for part in parts if part)
    combined = combined.replace('\n', ' ')
    combined = combined.lower().replace('ё', 'е')
    return ' '.join(combined.split())


def format_user_reference(display_name: Optional[str], username: Optional[str]) -> Tuple[str, str]:
    """Вернуть html и плейн-версию ссылки на пользователя"""
    username_clean = (username or '').lstrip('@')
    safe_name = escape_html(display_name or username_clean or "System")
    plain_name = display_name or username_clean or "System"

    if username_clean:
        safe_username = escape_html(username_clean)
        html = f'{safe_name} <span class="system-username">@{safe_username}</span>'
        plain = f"{plain_name} @{username_clean}"
    else:
        html = safe_name
        plain = plain_name
    return html, plain


def render_system_message(msg: Dict, user_lookup: Dict[str, str]) -> Optional[Dict[str, str]]:
    """Сформировать текст системного сообщения"""
    msg_type = msg.get('t')
    if not msg_type:
        return None

    user_info = msg.get('u') or {}
    actor_username = user_info.get('username')
    actor_name = user_info.get('name') or user_lookup.get(actor_username) or actor_username
    actor_html, actor_plain = format_user_reference(actor_name, actor_username)

    def target_from_username(username: Optional[str]) -> Tuple[str, str]:
        if not username:
            return "", ""
        display = user_lookup.get(username) or username
        return format_user_reference(display, username)

    target_username = msg.get('msg')
    target_html, target_plain = target_from_username(target_username)

    def result(html_text: str, plain_text: str) -> Dict[str, str]:
        return {"html": html_text, "plain": plain_text}

    if msg_type == 'uj':
        return result(f"{actor_html} joined the channel", f"{actor_plain} joined the channel")
    if msg_type == 'ul':
        return result(f"{actor_html} left the channel", f"{actor_plain} left the channel")
    if msg_type == 'au':
        if target_html:
            return result(f"{actor_html} added {target_html} to the channel",
                          f"{actor_plain} added {target_plain} to the channel")
        return result(f"{actor_html} added a user to the channel", f"{actor_plain} added a user to the channel")
    if msg_type == 'ru':
        if target_html:
            return result(f"{actor_html} removed {target_html} from the channel",
                          f"{actor_plain} removed {target_plain} from the channel")
        return result(f"{actor_html} removed a user from the channel", f"{actor_plain} removed a user from the channel")
    if msg_type == 'user-muted':
        if target_html:
            return result(f"{actor_html} muted {target_html}", f"{actor_plain} muted {target_plain}")
        return result(f"{actor_html} muted a user", f"{actor_plain} muted a user")
    if msg_type == 'user-unmuted':
        if target_html:
            return result(f"{actor_html} unmuted {target_html}", f"{actor_plain} unmuted {target_plain}")
        return result(f"{actor_html} unmuted a user", f"{actor_plain} unmuted a user")
    if msg_type == 'r':
        new_name = msg.get('msg', '')
        safe = escape_html(new_name)
        return result(f"{actor_html} changed room name to <strong>{safe}</strong>",
                      f"{actor_plain} changed room name to {new_name}")

    room_change_map = {
        'room_changed_topic': "changed the topic to",
        'room_changed_description': "changed the description to",
        'room_changed_announcement': "changed the announcement to",
        'room_changed_privacy': "changed room privacy to",
        'room_changed_type': "changed room type to",
    }
    if msg_type in room_change_map:
        value = escape_html(msg.get('msg', ''))
        action = room_change_map[msg_type]
        return result(f"{actor_html} {action} <strong>{value}</strong>",
                      f"{actor_plain} {action} {msg.get('msg', '')}")
    if msg_type == 'room_changed_avatar':
        return result(f"{actor_html} updated the room avatar", f"{actor_plain} updated the room avatar")

    raw_message = msg.get('msg')
    if isinstance(raw_message, str) and raw_message.strip():
        safe_raw = escape_html(raw_message)
        return result(f"{actor_html}: {safe_raw}", f"{actor_plain}: {raw_message}")

    safe_type = escape_html(msg_type)
    return result(f"{actor_html} performed system action ({safe_type})",
                  f"{actor_plain} performed system action ({msg_type})")


def parse_md_item_plain(item, is_big_emoji: bool = False) -> str:
    if not item:
        return ""
    if isinstance(item, str):
        return item
    if isinstance(item, list):
        return ''.join(parse_md_item_plain(i, is_big_emoji) for i in item)
    if not isinstance(item, dict):
        return str(item)

    item_type = item.get('type')

    if item_type == 'PLAIN_TEXT':
        value = item.get('value', '')
        if isinstance(value, list):
            return ' '.join(str(v) for v in value)
        return str(value)

    if item_type == 'MENTION_USER':
        value_obj = item.get('value') or {}
        if isinstance(value_obj, dict):
            mention_text = value_obj.get('value', '')
        else:
            mention_text = value_obj if isinstance(value_obj, str) else ''
        if isinstance(mention_text, list):
            mention_text = ' '.join(str(v) for v in mention_text)
        return f"@{mention_text}"

    if item_type == 'MENTION_CHANNEL':
        value_obj = item.get('value') or {}
        if isinstance(value_obj, dict):
            mention_text = value_obj.get('value', '')
        else:
            mention_text = value_obj if isinstance(value_obj, str) else ''
        if isinstance(mention_text, list):
            mention_text = ' '.join(str(v) for v in mention_text)
        return f"#{mention_text}"

    if item_type == 'LINK':
        value_obj = item.get('value') or {}
        label = value_obj.get('label') if isinstance(value_obj, dict) else None
        if isinstance(label, dict):
            label_text = parse_md_item_plain(label)
        elif isinstance(label, list):
            label_text = ''.join(parse_md_item_plain(l) for l in label)
        elif isinstance(label, str):
            label_text = label
        else:
            label_text = ''
        if not label_text:
            src = value_obj.get('src') if isinstance(value_obj, dict) else None
            if isinstance(src, dict):
                label_text = parse_md_item_plain(src)
            elif isinstance(src, list):
                label_text = ''.join(parse_md_item_plain(s) for s in src)
            elif isinstance(src, str):
                label_text = src
        return label_text

    if item_type == 'EMOJI':
        value_obj = item.get('value') or {}
        short_code = item.get('shortCode') or (value_obj.get('value', '') if isinstance(value_obj, dict) else '')
        unicode_symbol = item.get('unicode')
        if not unicode_symbol and isinstance(value_obj, dict):
            unicode_symbol = value_obj.get('unicode')
        if unicode_symbol:
            return unicode_symbol
        unicode_symbol = shortcode_to_unicode(short_code)
        if unicode_symbol:
            return unicode_symbol
        normalized = normalize_shortcode(short_code)
        return f":{normalized}:" if normalized else ""

    if item_type == 'LIST_ITEM':
        return ''.join(parse_md_item_plain(val) for val in item.get('value', []))

    if item_type == 'BIG_EMOJI':
        return ''.join(parse_md_item_plain(val, is_big_emoji=True) for val in item.get('value', []))

    if item_type == 'LINE_BREAK':
        return ' '

    values = item.get('value')
    if isinstance(values, list):
        return ''.join(parse_md_item_plain(v) for v in values)
    if isinstance(values, str):
        return values
    return ""


def parse_markdown_to_plain(md_array) -> str:
    if not md_array or not isinstance(md_array, list):
        return ""
    parts = []
    for block in md_array:
        if not isinstance(block, dict):
            continue
        block_type = block.get('type')
        if block_type == 'LINE_BREAK':
            parts.append(' ')
            continue
        values = block.get('value', [])
        if not isinstance(values, list):
            values = [values]
        parts.append(''.join(parse_md_item_plain(val, is_big_emoji=(block_type == 'BIG_EMOJI')) for val in values))
    return ' '.join(part for part in parts if part)


def extract_plain_text_from_message(msg: Dict) -> str:
    if not msg:
        return ""
    parts = []
    raw_msg = msg.get('msg')
    if raw_msg:
        parts.append(raw_msg)
    md = msg.get('md')
    if md and isinstance(md, list):
        parts.append(parse_markdown_to_plain(md))
    return ' '.join(parts)


def attachments_plain_text(attachments: Optional[list]) -> str:
    if not attachments:
        return ""
    names = []
    for att in attachments:
        if not isinstance(att, dict):
            continue
        for key in ('title', 'name', 'description'):
            value = att.get(key)
            if value:
                names.append(str(value))
                break
    return ' '.join(names)

def collect_message_attachments(msg):
    collected = []
    seen_keys = set()
    seen_ids = set()

    def add_attachment(att):
        if not isinstance(att, dict):
            return

        att = dict(att)

        file_id = att.get('file_id') or att.get('_id')
        if not file_id:
            for field in ('title_link', 'image_url', 'url'):
                file_id = parse_file_id_from_url(att.get(field))
                if file_id:
                    break

        if file_id and file_id in seen_ids:
            return

        def push_token(token: Optional[str]):
            if not token or not isinstance(token, str):
                return
            lower = token.lower().strip()
            if not lower:
                return
            tokens.add(lower)
            if lower.startswith('thumb-'):
                tokens.add(lower[6:])
            if lower.startswith('thumb_'):
                tokens.add(lower[6:])

        key_candidates = [
            att.get('title_link'),
            att.get('image_url'),
            att.get('url'),
            att.get('title'),
            att.get('name')
        ]
        tokens = set()
        for candidate in key_candidates:
            if isinstance(candidate, str) and candidate:
                push_token(candidate)
                normalized = normalize_filename(candidate)
                if normalized:
                    push_token(normalized)
        if tokens and any(token in seen_keys for token in tokens):
            return

        if file_id:
            seen_ids.add(file_id)
            att['file_id'] = file_id

        seen_keys.update(tokens)
        collected.append(att)

    def walk(items):
        if not items:
            return
        for item in items:
            if not isinstance(item, dict):
                continue
            nested = item.get('attachments')
            att_copy = dict(item)
            if nested:
                att_copy.pop('attachments', None)
            if any(att_copy.get(field) for field in ('title_link', 'image_url', 'url', 'image_preview', 'audio_url', 'video_url')):
                add_attachment(att_copy)
            if nested:
                walk(nested)

    walk(msg.get('attachments'))

    def convert_file_entry(file_entry):
        if not isinstance(file_entry, dict):
            return
        url = file_entry.get('url')
        file_id = file_entry.get('_id')
        file_name = file_entry.get('name')
        if not url and file_id and file_name:
            url = f"/file-upload/{file_id}/{file_name}"
        entry = {
            'title': file_name,
            'name': file_name,
            'type': file_entry.get('type', 'file'),
            'size': file_entry.get('size'),
            'url': url,
            'file_id': file_id
        }
        entry_type = entry.get('type')
        if isinstance(entry_type, str) and entry_type.startswith('image/'):
            entry['image_url'] = url
            entry['image_type'] = entry_type
        add_attachment(entry)

    for f in msg.get('files', []) or []:
        convert_file_entry(f)

    file_field = msg.get('file')
    if isinstance(file_field, dict):
        convert_file_entry(file_field)

    return collected


def describe_message_link(url: Optional[str]) -> str:
    if not url or not isinstance(url, str):
        return "Сообщение"
    parsed = urlparse(url)
    path = parsed.path or url
    if "/channel/" in path:
        channel = path.split("/channel/")[1].split("/")[0]
        return f"Сообщение в #{channel}"
    if "/group/" in path:
        group = path.split("/group/")[1].split("/")[0]
        return f"Сообщение в группе {group}"
    if "/direct/" in path:
        return "Личное сообщение"
    return "Сообщение"


def render_quote_cards(raw_attachments, files_dir=None, base_url=None, file_lookup=None, output_dir=None):
    cards_html: List[str] = []
    used_file_ids: Set[str] = set()
    used_names: Set[str] = set()
    quote_links: Set[str] = set()

    for att in raw_attachments or []:
        if not isinstance(att, dict) or not att.get('message_link'):
            continue
        quote_links.add(att.get('message_link'))
        card_html, ids, names = render_single_quote_card(att, files_dir, base_url, file_lookup, output_dir=output_dir)
        if card_html:
            cards_html.append(card_html)
            used_file_ids.update(ids)
            used_names.update(names)
    return ''.join(cards_html), used_file_ids, used_names, quote_links


def render_single_quote_card(att, files_dir=None, base_url=None, file_lookup=None, output_dir=None) -> Tuple[str, Set[str], Set[str]]:
    used_file_ids: Set[str] = set()
    used_names: Set[str] = set()

    author = att.get('author_name') or "Неизвестно"
    ts = att.get('ts')
    formatted_time = format_timestamp(ts) if ts else ""
    source_label = describe_message_link(att.get('message_link'))

    body_parts: List[str] = []
    if att.get('text'):
        body_parts.append(f"<p>{escape_html(att.get('text'))}</p>")

    media_html_parts: List[str] = []
    nested_attachments = att.get('attachments') or []
    for item in nested_attachments:
        if not isinstance(item, dict):
            continue
        if item.get('text'):
            body_parts.append(f"<p>{escape_html(item['text'])}</p>")
        if item.get('descriptionMd'):
            body_parts.append(parse_markdown_to_html(item['descriptionMd']))
        elif item.get('description'):
            body_parts.append(f"<p>{escape_html(item['description'])}</p>")

        has_media = any(item.get(field) for field in ('image_url', 'title_link', 'url', 'image_preview', 'audio_url', 'video_url'))
        has_media = has_media or item.get('file_id') or item.get('_id')
        if has_media:
            media_html_parts.append(
                create_attachment_html(item, files_dir, base_url=base_url, file_lookup=file_lookup, is_reply=True, output_dir=output_dir)
            )
            identifier = item.get('file_id') or item.get('_id')
            if identifier:
                used_file_ids.add(identifier)
            for field in ('title', 'name', 'image_url', 'title_link', 'url'):
                normalized = normalize_filename(item.get(field))
                if normalized:
                    used_names.add(normalized.lower())

    body_html = ''.join(body_parts) or '<p>(без текста)</p>'
    media_html = ''.join(media_html_parts)

    quote_html = f'''
<div class="quote-card">
  <div class="quote-card-header">
    <div class="quote-card-author">{escape_html(author)}</div>
    <div class="quote-card-meta">{escape_html(source_label)}{(" • " + escape_html(formatted_time)) if formatted_time else ""}</div>
  </div>
  <div class="quote-card-body">{body_html}</div>
'''
    if media_html:
        quote_html += f'  <div class="quote-card-attachments">{media_html}</div>\n'
    quote_html += '</div>\n'
    return quote_html, used_file_ids, used_names


def extract_link_url(link_item) -> Optional[str]:
    if not isinstance(link_item, dict) or link_item.get('type') != 'LINK':
        return None
    value_obj = link_item.get('value') or {}
    src_obj = value_obj.get('src')
    if isinstance(src_obj, dict):
        inner = src_obj.get('value')
        if isinstance(inner, list):
            return ''.join(str(v) for v in inner)
        return inner
    if isinstance(src_obj, list):
        return ''.join(str(v) for v in src_obj)
    if isinstance(src_obj, str):
        return src_obj
    return None


def is_quote_link_item(item, quote_links: Set[str]) -> bool:
    link_url = extract_link_url(item)
    if link_url and link_url in quote_links:
        return True
    if not isinstance(item, dict):
        return False
    if item.get('type') == 'PLAIN_TEXT':
        value = item.get('value')
        if isinstance(value, str):
            normalized = value.strip()
            if normalized in quote_links:
                return True
            # Markdown shortcut [ ](url) left as text
            for link in quote_links:
                if normalized == f"[ ]({link})":
                    return True
    return False


def filter_quote_links_from_markdown(md_array, quote_links: Set[str]):
    if not md_array or not isinstance(md_array, list) or not quote_links:
        return md_array
    filtered_blocks = []
    for block in md_array:
        if not isinstance(block, dict) or block.get('type') != 'PARAGRAPH':
            filtered_blocks.append(block)
            continue
        values = block.get('value', [])
        new_values = []
        for item in values:
            if is_quote_link_item(item, quote_links):
                continue
            new_values.append(item)
        if not new_values:
            continue
        new_block = dict(block)
        new_block['value'] = new_values
        filtered_blocks.append(new_block)
    return filtered_blocks


def strip_quote_links_from_text(text: Optional[str], quote_links: Set[str]) -> Optional[str]:
    if not text or not quote_links:
        return text
    cleaned = text
    for link in quote_links:
        if not link:
            continue
        cleaned = cleaned.replace(f"[ ]({link})", "")
        cleaned = cleaned.replace(link, "")
    return cleaned.strip()


def build_custom_emoji_lookup(custom_map: Optional[Dict[str, str]], base_dir_path: Optional[Path], files_base: Optional[Path], output_dir: Optional[Path] = None) -> Dict[str, str]:
    if not custom_map:
        return {}
    lookup: Dict[str, str] = {}
    for short_code, rel_path in custom_map.items():
        normalized = normalize_shortcode(short_code)
        if not (normalized and rel_path):
            continue
        candidates: List[Path] = []
        if base_dir_path:
            candidates.append(base_dir_path / rel_path)
        if files_base:
            candidates.append(files_base.parent / rel_path)
        for candidate in candidates:
            try:
                if candidate.exists():
                    if output_dir:
                        try:
                            lookup[normalized] = str(candidate.resolve().relative_to(output_dir)).replace("\\", "/")
                        except ValueError:
                            lookup[normalized] = str(os.path.relpath(candidate.resolve(), output_dir)).replace("\\", "/")
                    else:
                        lookup[normalized] = str(candidate.resolve()).replace("\\", "/")
                    break
            except OSError:
                continue
    return lookup


def create_reply_html(msg, files_dir=None, base_url=None, file_lookup=None, get_avatar_url=None, output_dir=None):
    """Создать HTML для реплая"""
    user_info = msg.get('u') or {}
    username = user_info.get('username', 'Unknown')
    full_name = user_info.get('name', username)
    text = escape_html(msg.get('msg', ''))
    ts = msg.get('ts', '')
    formatted_time = format_timestamp(ts)
    avatar_letter = username[0].upper() if username else '?'

    attachments = collect_message_attachments(msg)
    plain_text = normalize_search_text(
        full_name,
        username,
        extract_plain_text_from_message(msg),
        attachments_plain_text(attachments)
    )

    avatar_url = get_avatar_url(username) if get_avatar_url else None
    if avatar_url:
        avatar_html = f'<img src="{escape_html(avatar_url)}" alt="{escape_html(username)}">'
    else:
        avatar_html = avatar_letter

    html = f'<div class="reply" data-search-text="{escape_html(plain_text)}"><div class="reply-header">'
    html += f'<span class="reply-avatar">{avatar_html}</span>'
    html += f'<span class="reply-user">{escape_html(full_name)}</span>'
    html += f'<span class="reply-time">{formatted_time}</span>'
    html += '</div>'

    md = msg.get('md')
    if md and isinstance(md, list):
        html += '<div class="reply-text">'
        html += parse_markdown_to_html(md)
        html += '</div>'
    else:
        html += f'<div class="reply-text">{text}</div>'

    if attachments:
        html += '<div class="reply-attachments">'
        for att in attachments:
            html += create_attachment_html(
                att,
                files_dir,
                base_url=base_url,
                file_lookup=file_lookup,
                is_reply=True,
                output_dir=output_dir
            )
        html += '</div>'

    html += '</div>'
    return html

def parse_md_item(item, is_big_emoji=False):
    """Парсить один элемент markdown - ИСПРАВЛЕНО ДЛЯ ССЫЛОК"""
    if not item:
        return ""
    
    if isinstance(item, str):
        return escape_html(item)
    
    if isinstance(item, list):
        return ''.join(parse_md_item(i, is_big_emoji=is_big_emoji) for i in item)
    
    if not isinstance(item, dict):
        return escape_html(str(item))
    
    item_type = item.get('type')
    
    if item_type == 'PLAIN_TEXT':
        value = item.get('value', '')
        if isinstance(value, list):
            return escape_html(' '.join(str(v) for v in value))
        return escape_html(str(value))
    
    elif item_type == 'MENTION_USER':
        value_obj = item.get('value') or {}
        if isinstance(value_obj, dict):
            mention_text = value_obj.get('value', '')
        else:
            mention_text = value_obj if isinstance(value_obj, str) else ''
        if isinstance(mention_text, list):
            mention_text = ' '.join(str(v) for v in mention_text)
        return f'<span style="background: #667eea; color: white; padding: 2px 6px; border-radius: 3px; font-weight: 500;">@{escape_html(mention_text)}</span>'
    
    elif item_type == 'MENTION_CHANNEL':
        value_obj = item.get('value') or {}
        if isinstance(value_obj, dict):
            mention_text = value_obj.get('value', '')
        else:
            mention_text = value_obj if isinstance(value_obj, str) else ''
        if isinstance(mention_text, list):
            mention_text = ' '.join(str(v) for v in mention_text)
        return f'<span style="background: #764ba2; color: white; padding: 2px 6px; border-radius: 3px; font-weight: 500;">#{escape_html(mention_text)}</span>'
    
    elif item_type == 'LINK':
        # Получить URL
        value_obj = item.get('value') or {}
        src_obj = value_obj.get('src') if isinstance(value_obj, dict) else None
        if isinstance(src_obj, dict):
            src = src_obj.get('value', '#')
        else:
            src = str(src_obj) if src_obj else '#'
        
        if isinstance(src, list):
            src = ''.join(str(v) for v in src)
        
        # Получить текст ссылки - ИСПРАВЛЕНО!
        # label может быть:
        # 1. Список объектов
        # 2. Один объект
        # 3. Строка
        label_array = value_obj.get('label') if isinstance(value_obj, dict) else []
        label_text = ""
        
        if isinstance(label_array, str):
            label_text = escape_html(label_array)
        elif isinstance(label_array, dict):
            # Один объект - парсить его
            label_text = parse_md_item(label_array)
        elif isinstance(label_array, list):
            for label_item in label_array:
                label_text += parse_md_item(label_item)
        
        # Если текст пуст, использовать URL
        if not label_text or label_text.strip() == '':
            label_text = escape_html(src[:50]) if len(src) > 50 else escape_html(src)

        # Защита от javascript: и data: XSS
        src_lower = src.strip().lower()
        if src_lower.startswith(('javascript:', 'data:', 'vbscript:')):
            return f'<span style="color: #667eea;">{label_text}</span>'

        return f'<a href="{escape_html(src)}" target="_blank" style="color: #667eea; text-decoration: underline; font-weight: 500; cursor: pointer;">{label_text}</a>'
    
    elif item_type == 'EMOJI':
        value_obj = item.get('value') or {}
        short_code = item.get('shortCode') or (value_obj.get('value', '') if isinstance(value_obj, dict) else '')
        unicode_symbol = item.get('unicode')
        if not unicode_symbol and isinstance(value_obj, dict):
            unicode_symbol = value_obj.get('unicode')
        return render_emoji_html(short_code, unicode_symbol=unicode_symbol, is_big=is_big_emoji)
    
    elif item_type == 'INLINE_CODE':
        value = item.get('value', '')
        if isinstance(value, dict):
            value = value.get('value', '')
        if isinstance(value, list):
            value = ''.join(str(v) for v in value)
        return f'<code class="inline-code">{escape_html(str(value))}</code>'

    elif item_type == 'BOLD':
        inner = ''.join(parse_md_item(v) for v in item.get('value', []))
        return f'<strong>{inner}</strong>'

    elif item_type == 'ITALIC':
        inner = ''.join(parse_md_item(v) for v in item.get('value', []))
        return f'<em>{inner}</em>'

    elif item_type == 'STRIKE':
        inner = ''.join(parse_md_item(v) for v in item.get('value', []))
        return f'<s>{inner}</s>'

    elif item_type == 'LIST_ITEM':
        # LIST_ITEM содержит value - список элементов
        result = ""
        for val in item.get('value', []):
            result += parse_md_item(val)
        return result

    else:
        return ""

def _get_plain_text(block):
    """Extract plain text from a PARAGRAPH block if it only contains PLAIN_TEXT."""
    if not isinstance(block, dict) or block.get('type') != 'PARAGRAPH':
        return None
    values = block.get('value', [])
    if len(values) == 1 and isinstance(values[0], dict) and values[0].get('type') == 'PLAIN_TEXT':
        return str(values[0].get('value', ''))
    return None


def _merge_code_fences(md_array):
    """Pre-process md array: merge consecutive PARAGRAPHs with ``` fences into CODE blocks."""
    result = []
    i = 0
    while i < len(md_array):
        block = md_array[i]
        text = _get_plain_text(block)
        if text is not None and '```' in text:
            # Check if this block starts a code fence
            before, _, after = text.partition('```')
            code_lines = []
            if before.strip():
                result.append({'type': 'PARAGRAPH', 'value': [{'type': 'PLAIN_TEXT', 'value': before}]})
            if '```' in after:
                # Opening and closing ``` in same block
                code_content, _, trailing = after.partition('```')
                code_lines.append(code_content)
                result.append({'type': 'CODE', 'value': [{'type': 'CODE_LINE', 'value': {'type': 'PLAIN_TEXT', 'value': l}} for l in '\n'.join(code_lines).split('\n')]})
                if trailing.strip():
                    result.append({'type': 'PARAGRAPH', 'value': [{'type': 'PLAIN_TEXT', 'value': trailing}]})
                i += 1
            else:
                # Opening ``` — collect lines until closing ```
                code_lines.append(after)
                i += 1
                closed = False
                while i < len(md_array):
                    next_text = _get_plain_text(md_array[i])
                    if next_text is None:
                        # Non-text block — keep collecting
                        code_lines.append('')
                        i += 1
                        continue
                    if '```' in next_text:
                        code_part, _, trailing = next_text.partition('```')
                        code_lines.append(code_part)
                        result.append({'type': 'CODE', 'value': [{'type': 'CODE_LINE', 'value': {'type': 'PLAIN_TEXT', 'value': l}} for l in '\n'.join(code_lines).split('\n')]})
                        if trailing.strip():
                            result.append({'type': 'PARAGRAPH', 'value': [{'type': 'PLAIN_TEXT', 'value': trailing}]})
                        i += 1
                        closed = True
                        break
                    else:
                        code_lines.append(next_text)
                        i += 1
                if not closed:
                    # No closing ``` found — render as normal text
                    result.append({'type': 'CODE', 'value': [{'type': 'CODE_LINE', 'value': {'type': 'PLAIN_TEXT', 'value': l}} for l in '\n'.join(code_lines).split('\n')]})
        else:
            result.append(block)
            i += 1
    return result


def parse_markdown_to_html(md_array):
    """Конвертировать markdown структуру в HTML"""
    if not md_array or not isinstance(md_array, list):
        return ""

    md_array = _merge_code_fences(md_array)

    html = ""

    for block in md_array:
        if not isinstance(block, dict):
            continue
            
        block_type = block.get('type')
        
        if block_type == 'PARAGRAPH':
            html += '<p>'
            for item in block.get('value', []):
                html += parse_md_item(item)
            html += '</p>'
        
        elif block_type == 'LINE_BREAK':
            html += '<br>'
        
        elif block_type == 'QUOTE':
            html += '<blockquote style="border-left: 3px solid #667eea; padding-left: 12px; margin: 10px 0; color: #666;">'
            for item in block.get('value', []):
                html += parse_md_item(item)
            html += '</blockquote>'
        
        elif block_type in ['LIST', 'UNORDERED_LIST']:
            html += '<ul>'
            for item in block.get('value', []):
                html += '<li>' + parse_md_item(item) + '</li>'
            html += '</ul>'
        
        elif block_type == 'ORDERED_LIST':
            html += '<ol>'
            for item in block.get('value', []):
                html += '<li>' + parse_md_item(item) + '</li>'
            html += '</ol>'
        
        elif block_type == 'BIG_EMOJI':
            html += '<div class="big-emoji">'
            for item in block.get('value', []):
                html += parse_md_item(item, is_big_emoji=True)
            html += '</div>'
        
        elif block_type == 'CODE':
            code_value = block.get('value', '')
            lang = (block.get('language') or '').strip()
            if isinstance(code_value, list):
                # Each item is a CODE_LINE with nested PLAIN_TEXT
                lines = []
                for line_item in code_value:
                    if isinstance(line_item, dict) and line_item.get('type') == 'CODE_LINE':
                        lv = line_item.get('value', '')
                        if isinstance(lv, dict) and lv.get('type') == 'PLAIN_TEXT':
                            lines.append(escape_html(str(lv.get('value', ''))))
                        elif isinstance(lv, str):
                            lines.append(escape_html(lv))
                        else:
                            lines.append(escape_html(str(lv)))
                    elif isinstance(line_item, str):
                        lines.append(escape_html(line_item))
                code_text = '\n'.join(lines)
            else:
                code_text = escape_html(str(code_value))
            lang_attr = f' data-language="{escape_html(lang)}"' if lang else ''
            html += f'<pre class="code-block"{lang_attr}><code>{code_text}</code></pre>'
    
    return html

def create_attachment_html(att, files_dir=None, base_url=None, file_lookup=None, is_reply=False, output_dir=None):
    """Создать HTML для вложения с поддержкой локальных файлов и изображений"""
    if not isinstance(att, dict):
        return ""
    
    att_title = att.get('title') or att.get('name') or att.get('description') or 'Вложение'
    att_title_html = escape_html(att_title)
    
    candidate_names = [att.get('title'), att.get('name')]
    for field in ('image_url', 'title_link', 'url'):
        value = att.get(field)
        if isinstance(value, str):
            candidate_names.append(value)
    
    referenced_url = next((att.get(field) for field in ('image_url', 'title_link', 'url') if att.get(field)), None)
    file_id = parse_file_id_from_url(referenced_url)
    local_url = resolve_local_file_url(candidate_names, files_dir, file_lookup=file_lookup, file_id=file_id, output_dir=output_dir)
    remote_url = None
    if referenced_url:
        if isinstance(referenced_url, str) and referenced_url.startswith('//') and base_url:
            remote_url = f"https:{referenced_url}"
        elif isinstance(referenced_url, str) and referenced_url.startswith('/') and base_url:
            remote_url = f"{base_url.rstrip('/')}{referenced_url}"
        else:
            remote_url = referenced_url
    file_url = local_url or remote_url or ""
    
    if isinstance(file_url, str) and file_url.startswith('//'):
        file_url = f"https:{file_url}"
    
    local_size = get_local_file_size(local_url)
    size_source = att.get('image_size') or att.get('size') or att.get('fileSize') or local_size
    size_str = format_file_size(size_source)
    
    mime_type = att.get('image_type') or att.get('type') or ''
    is_image = False
    if isinstance(mime_type, str) and (mime_type.lower().startswith('image') or mime_type.lower() == 'image'):
        is_image = True
    if att.get('image_url') or att.get('image_preview'):
        is_image = True
    if not is_image and isinstance(file_url, str):
        lower_url = file_url.lower()
        if lower_url.endswith(('.png', '.jpg', '.jpeg', '.gif', '.webp', '.bmp', '.svg')):
            is_image = True
    
    css_class = "reply-attachment" if is_reply else "attachment"

    # Description text that accompanies the file (e.g. "Вот так" + video)
    desc = att.get('description', '')
    desc_html = ''
    if desc and desc != att_title:
        desc_html = f'<p class="attachment-description">{escape_html(desc)}</p>'

    # Check actual file type by magic bytes — extension may be wrong (e.g. MP4 saved as .jpg)
    is_video = False
    if local_url:
        local_ext = Path(local_url).suffix.lower()
        video_exts = {'.mp4', '.mov', '.avi', '.webm', '.mkv', '.m4v', '.ogv'}
        image_exts = {'.png', '.jpg', '.jpeg', '.gif', '.webp', '.bmp', '.svg'}
        if local_ext in video_exts:
            is_image = False
            is_video = True
        elif local_ext in image_exts:
            is_image = True
        # Detect mismatched extension by reading file magic bytes
        if is_image and not is_video:
            real_type = _detect_file_type(local_url, output_dir=output_dir)
            if real_type == 'video':
                is_image = False
                is_video = True

    if is_video and local_url:
        safe_url = escape_html(local_url)
        return (
            f'<div class="{css_class} image-attachment">'
            f'{desc_html}'
            f'<video src="{safe_url}" controls style="max-width: 100%; max-height: 300px; border-radius: 4px;"></video>'
            f'<p class="attachment-title">{att_title_html}</p>'
            '</div>'
        )

    if is_image and local_url:
        safe_url = escape_html(local_url)
        return (
            f'<div class="{css_class} image-attachment">'
            f'{desc_html}'
            f'<a href="{safe_url}" target="_blank"><img src="{safe_url}" alt="{att_title_html}" class="attachment-image" style="max-width: 100%; border-radius: 4px;"></a>'
            f'<p class="attachment-title">{att_title_html}</p>'
            '</div>'
        )
    
    link_html = att_title_html
    if local_url:
        link_html = f'<a href="{escape_html(local_url)}" target="_blank" class="file-link">{att_title_html}</a>'
    
    meta_parts = []
    if isinstance(mime_type, str) and mime_type and mime_type.lower() not in ('file', 'attachment'):
        meta_parts.append(mime_type.split('/')[-1] if '/' in mime_type else mime_type)
    if size_str != "—":
        meta_parts.append(size_str)
    meta_html = f'<div class="file-meta">{" • ".join(meta_parts)}</div>' if meta_parts else ''
    
    if is_image and not local_url:
        return f'{desc_html}<div class="{css_class} file-attachment missing"><div>⚠️</div><div><div class="file-name">{att_title_html}</div><div class="file-meta">Файл недоступен локально</div></div></div>'

    return f'{desc_html}<div class="{css_class} file-attachment"><div>📄</div><div><div class="file-name">{link_html}</div>{meta_html}</div></div>'

def fix_file_urls_in_html(html_file_path):
    """Исправляет file:// ссылки на веб-пути в существующем HTML файле"""
    try:
        with open(html_file_path, 'r', encoding='utf-8') as f:
            content = f.read()

        # Заменяем file:// URI на веб-пути
        original_content = content
        import re
        content = re.sub(r'file://[^"]*/exports/([^"]*)', r'/exports/\1', content)

        if content != original_content:
            with open(html_file_path, 'w', encoding='utf-8') as f:
                f.write(content)
            print(f"  ✓ Исправлены пути в {html_file_path}")
            return True
        else:
            print(f"  ℹ Пути в {html_file_path} уже корректны")
            return False
    except Exception as e:
        print(f"  ⚠ Ошибка исправления {html_file_path}: {e}")
        return False


def create_html(data, output_file='export_viewer.html', files_dir=None, base_dir=None):
    """Создать HTML файл"""
    room = data.get('room', {})
    meta = data.get('meta', {})
    base_url = meta.get('base_url')
    messages = data.get('messages', [])
    files_info = data.get('files', [])
    
    messages.sort(key=lambda m: m.get('ts', ''))
    thread_map = {}
    for msg in messages:
        tmid = msg.get('tmid')
        if tmid:
            thread_map.setdefault(tmid, []).append(msg)
    for replies in thread_map.values():
        replies.sort(key=lambda m: m.get('ts', ''))
    main_messages = [m for m in messages if not m.get('tmid')]

    user_display_lookup: Dict[str, str] = {}
    for msg in messages:
        user = msg.get('u') or {}
        username = user.get('username')
        full_name = user.get('name')
        if username:
            if full_name:
                user_display_lookup[username] = full_name
            elif username not in user_display_lookup:
                user_display_lookup[username] = username
    
    file_lookup = {}
    files_base = Path(files_dir) if files_dir else None
    # Build index of all actual files on disk for fuzzy matching
    _disk_files = {}
    if files_base and files_base.exists():
        for f in files_base.rglob('*'):
            if f.is_file():
                _disk_files[f.name.lower()] = f
                # Also index by sanitized name
                san = sanitize_filename(f.name).lower()
                if san not in _disk_files:
                    _disk_files[san] = f
    if files_base and files_base.exists():
        for file_entry in files_info:
            file_id = file_entry.get('_id')
            file_name = file_entry.get('name')
            if not (file_id and file_name):
                continue
            # Try sanitized name first (new exports), then original name
            for name_variant in [sanitize_filename(file_name), file_name]:
                candidate = files_base / name_variant
                if candidate.exists():
                    file_lookup[file_id] = candidate
                    break
            else:
                # Fallback: fuzzy match against actual files on disk
                san_lower = sanitize_filename(file_name).lower()
                orig_lower = file_name.lower()
                for key in [san_lower, orig_lower]:
                    if key in _disk_files:
                        file_lookup[file_id] = _disk_files[key]
                        break
    
    room_name = room.get('name', 'Unknown')
    total_messages = len(main_messages)
    avatar_map = meta.get('avatars', {}) or {}
    base_dir_path = Path(base_dir) if base_dir else (files_base.parent if files_base else None)
    output_dir = Path(output_file).resolve().parent
    custom_emoji_lookup = build_custom_emoji_lookup(meta.get('custom_emojis'), base_dir_path, files_base, output_dir)
    set_custom_emoji_lookup(custom_emoji_lookup)

    def resolve_avatar(username: Optional[str]) -> Optional[str]:
        if not username:
            return None
        rel_path = avatar_map.get(username)
        if rel_path:
            rel_path_obj = Path(rel_path)
            candidate_paths: List[Path] = []
            if rel_path_obj.is_absolute():
                candidate_paths.append(rel_path_obj)
            else:
                if base_dir_path:
                    current = base_dir_path
                    depth = 0
                    visited = set()
                    while current and current not in visited and depth < 4:
                        candidate_paths.append(current / rel_path_obj)
                        visited.add(current)
                        parent = current.parent
                        if parent == current:
                            break
                        current = parent
                        depth += 1
                if files_base:
                    candidate_paths.append(files_base / rel_path_obj)
                    parent = files_base.parent
                    if parent:
                        candidate_paths.append(parent / rel_path_obj)
            for candidate in candidate_paths:
                if candidate and candidate.exists():
                    try:
                        return str(candidate.resolve().relative_to(output_dir)).replace("\\", "/")
                    except ValueError:
                        return str(os.path.relpath(candidate.resolve(), output_dir)).replace("\\", "/")
        if base_url:
            return f"{base_url}/avatar/{username}"
        return None
    
    if messages:
        first_date = format_timestamp_short(messages[0].get('ts', ''))
        last_date = format_timestamp_short(messages[-1].get('ts', ''))
        date_range = first_date + ' → ' + last_date
    else:
        date_range = "N/A"
    
    # HTML НАЧАЛО
    html_content = '''<!DOCTYPE html>
<html lang="ru">
<head>
    <meta charset="UTF-8">
    <meta name="viewport" content="width=device-width, initial-scale=1.0">
    <title>Rocket.Chat Export</title>
    <style>
        * { margin: 0; padding: 0; box-sizing: border-box; }
        body { font-family: Slack-Lato, -apple-system, BlinkMacSystemFont, "Segoe UI", sans-serif; background: #1a1d21; color: #d1d2d3; line-height: 1.46668; }
        .container { max-width: 100%; margin: 0; background: #1a1d21; height: 100vh; display: flex; flex-direction: column; }
        header { background: #1a1d21; color: #d1d2d3; padding: 16px 24px; border-bottom: 1px solid #2c2d30; display: flex; align-items: center; justify-content: space-between; }
        header h1 { font-size: 14px; font-weight: 600; margin: 0; color: #ababad; }
        .date-picker { background: #2c2d30; color: #d1d2d3; border: 1px solid #3f3f46; border-radius: 6px; padding: 4px 8px; font-size: 13px; cursor: pointer; font-family: inherit; }
        .date-picker::-webkit-calendar-picker-indicator { filter: invert(0.7); cursor: pointer; }
        .messages { padding: 20px 24px 40px; overflow-y: auto; flex: 1; }
        .message { margin-bottom: 8px; padding: 8px 20px; border-left: none; border-radius: 0; background: transparent; transition: background 0.1s; }
        .message:hover { background: #2c2d30; }
        .message-system { background: transparent; border: none; }
        .message-system:hover { background: #2c2d30; }
        .message-header { display: flex; align-items: flex-start; gap: 8px; margin-bottom: 4px; }
        .message-avatar { width: 36px; height: 36px; border-radius: 4px; background: #3f3f46; color: #ffffff; display: flex; align-items: center; justify-content: center; font-weight: 600; font-size: 16px; flex-shrink: 0; }
        .message-avatar img, .reply-avatar img { width: 100%; height: 100%; border-radius: 4px; object-fit: cover; display: block; }
        .message-user-info { flex: 1; display: flex; align-items: baseline; gap: 8px; }
        .message-username { font-weight: 900; color: #ffffff; font-size: 15px; line-height: 1.38; }
        .message-time { font-size: 12px; color: #ababad; font-weight: 400; }
        .message-text { font-size: 15px; line-height: 1.46668; color: #d1d2d3; margin-left: 44px; margin-bottom: 4px; word-wrap: break-word; }
        .message-text a { color: #1d9bd1; text-decoration: none; font-weight: 400; }
        .message-text a:hover { text-decoration: underline; }
        .message-text p { margin-bottom: 6px; }
        .message-text ol, .message-text ul { margin-left: 20px; margin-bottom: 8px; }
        .message-text blockquote { border-left: 4px solid #565856; padding-left: 12px; margin: 8px 0; color: #ababad; }
        .message-text code, .inline-code { background: #2c2d30; padding: 2px 6px; border-radius: 3px; font-family: Monaco, Menlo, Consolas, "Courier New", monospace; font-size: 12px; border: 1px solid #3f3f46; color: #e8912d; }
        .message-text pre, .code-block { background: #1e1f22; padding: 12px 16px; border-radius: 6px; overflow-x: auto; margin: 8px 0; border: 1px solid #3f3f46; color: #d1d2d3; font-family: Monaco, Menlo, Consolas, "Courier New", monospace; font-size: 13px; line-height: 1.5; white-space: pre; }
        .code-block code, .message-text pre code { background: none; border: none; padding: 0; color: inherit; font-size: inherit; }
        .attachments { margin-top: 8px; margin-left: 44px; }
        .attachment { margin-bottom: 8px; }
        .image-attachment img { max-width: 360px; height: auto; max-height: 300px; border-radius: 4px; cursor: pointer; border: 1px solid #3f3f46; }
        .attachment-title { font-size: 11px; color: #ababad; margin-top: 4px; }
        .attachment-description { margin: 0 0 6px 0; font-size: 14px; color: #d1d2d3; }
        .file-attachment { display: flex; align-items: flex-start; gap: 10px; padding: 12px; background: #2c2d30; border-radius: 8px; border: 1px solid #3f3f46; max-width: 600px; }
        .file-name { font-weight: 600; font-size: 13px; color: #ffffff; word-wrap: break-word; overflow-wrap: break-word; }
        .file-link { color: #1d9bd1; text-decoration: none; font-weight: 600; word-wrap: break-word; overflow-wrap: break-word; }
        .file-link:hover { text-decoration: underline; }
        .file-meta { font-size: 12px; color: #ababad; margin-top: 2px; }
        .emoji-icon { display: inline-block; font-size: 1.1em; line-height: 1; vertical-align: middle; }
        .emoji-icon-big { font-size: 1em; }
        .emoji-image { width: 1.3em; height: 1.3em; vertical-align: middle; display: inline-block; margin: 0 1px; }
        .emoji-image-big { width: 2.2em; height: 2.2em; }
        .big-emoji { font-size: 2.2em; line-height: 1.2; margin: 4px 0; }
        .big-emoji .emoji-icon { font-size: inherit; }
        .missing { border-color: #e8912d; background: #3d2817; }
        .system-message-text { color: #ababad; font-size: 13px; font-style: italic; margin-left: 44px; }
        .system-message-text strong { color: #d1d2d3; font-weight: 600; }
        .system-username { color: #1d9bd1; font-weight: 600; }
        .replies-section { margin-top: 8px; margin-left: 44px; }
        .toggle-replies { padding: 6px 12px 6px 8px; background: transparent; color: #1d9bd1; border: 1px solid #3f3f46; border-radius: 4px; cursor: pointer; font-size: 13px; font-weight: 600; display: inline-flex; align-items: center; gap: 4px; transition: background 0.15s; }
        .toggle-replies:hover { background: #2c2d30; }
        .toggle-replies::before { content: "💬"; font-size: 14px; }
        .replies { margin-top: 12px; padding-left: 20px; border-left: 2px solid #3f3f46; }
        .reply { margin-bottom: 12px; padding: 8px 12px; background: transparent; border-radius: 0; border-left: none; }
        .reply:hover { background: #2c2d30; border-radius: 4px; }
        .reply-header { display: flex; align-items: center; gap: 8px; margin-bottom: 4px; font-size: 13px; }
        .reply-avatar { width: 24px; height: 24px; border-radius: 3px; background: #3f3f46; color: #ffffff; display: flex; align-items: center; justify-content: center; font-weight: 600; font-size: 12px; }
        .reply-user { font-weight: 900; color: #ffffff; }
        .reply-time { color: #ababad; font-size: 12px; }
        .reply-text { font-size: 13px; line-height: 1.46668; color: #d1d2d3; word-wrap: break-word; }
        .reply-text a { color: #1d9bd1; text-decoration: none; }
        .reply-text a:hover { text-decoration: underline; }
        .reply-text ol, .reply-text ul { margin-left: 16px; margin-top: 4px; }
        .reply-attachments { margin-top: 8px; }
        .reply-attachment img { max-width: 100%; max-height: 200px; border-radius: 4px; border: 1px solid #3f3f46; }
        .quote-cards { margin-left: 44px; margin-bottom: 8px; }
        .quote-card { border-left: 4px solid #565856; background: #2c2d30; padding: 12px; border-radius: 4px; margin-bottom: 8px; max-width: 600px; }
        .quote-card-header { display: flex; justify-content: space-between; font-size: 12px; color: #ababad; margin-bottom: 6px; }
        .quote-card-author { font-weight: 700; color: #ffffff; }
        .quote-card-meta { font-style: normal; }
        .quote-card-body { font-size: 13px; color: #d1d2d3; line-height: 1.46668; }
        .quote-card-body p { margin-bottom: 4px; }
        .quote-card-attachments { margin-top: 8px; padding-top: 8px; border-top: 1px solid #3f3f46; }
        .scroll-to-bottom { position: fixed; bottom: 24px; right: 24px; width: 48px; height: 48px; background: #1d9bd1; color: #ffffff; border: none; border-radius: 50%; cursor: pointer; font-size: 24px; display: flex; align-items: center; justify-content: center; box-shadow: 0 4px 12px rgba(0, 0, 0, 0.4); transition: all 0.2s; z-index: 1000; }
        .scroll-to-bottom:hover { background: #1a8bbf; transform: scale(1.05); box-shadow: 0 6px 16px rgba(0, 0, 0, 0.5); }
        .scroll-to-bottom:active { transform: scale(0.95); }
        .gallery-btn { background: #2c2d30; color: #ababad; border: 1px solid #3f3f46; border-radius: 6px; padding: 4px 10px; font-size: 13px; cursor: pointer; font-family: inherit; display: inline-flex; align-items: center; gap: 4px; margin-left: 8px; transition: all 0.2s; }
        .gallery-btn:hover { background: #3f3f46; color: #fff; }
        /* Gallery overlay */
        .gallery-overlay { display: none; position: fixed; inset: 0; background: rgba(0,0,0,0.92); z-index: 2000; flex-direction: column; }
        .gallery-overlay.visible { display: flex; }
        .gallery-header { padding: 16px 24px; display: flex; align-items: center; justify-content: space-between; border-bottom: 1px solid #3f3f46; flex-shrink: 0; }
        .gallery-title { font-size: 18px; font-weight: 600; color: #fff; }
        .gallery-close { background: none; border: 1px solid #565856; color: #ababad; border-radius: 6px; padding: 6px 14px; cursor: pointer; font-size: 14px; transition: all 0.2s; }
        .gallery-close:hover { background: #3f3f46; color: #fff; }
        .gallery-tabs { display: flex; gap: 0; padding: 0 24px; border-bottom: 1px solid #3f3f46; flex-shrink: 0; }
        .gallery-tab { padding: 10px 20px; font-size: 14px; font-weight: 600; color: #ababad; cursor: pointer; border-bottom: 2px solid transparent; transition: all 0.2s; background: none; border-top: none; border-left: none; border-right: none; }
        .gallery-tab:hover { color: #fff; }
        .gallery-tab.active { color: #1d9bd1; border-bottom-color: #1d9bd1; }
        .gallery-tab .tab-count { font-weight: 400; font-size: 12px; color: #565856; margin-left: 4px; }
        .gallery-grid { flex: 1; overflow-y: auto; padding: 16px; display: grid; grid-template-columns: repeat(auto-fill, minmax(180px, 1fr)); gap: 8px; align-content: start; }
        .gallery-grid.list-view { display: flex; flex-direction: column; gap: 4px; }
        .gallery-grid::-webkit-scrollbar { width: 8px; }
        .gallery-grid::-webkit-scrollbar-thumb { background: #3f3f46; border-radius: 4px; }
        .gallery-item { position: relative; aspect-ratio: 1; overflow: hidden; border-radius: 6px; cursor: pointer; background: #2c2d30; border: 1px solid #3f3f46; transition: border-color 0.2s; }
        .gallery-item:hover { border-color: #1d9bd1; }
        .gallery-item img, .gallery-item video { width: 100%; height: 100%; object-fit: cover; display: block; }
        .gallery-item .gallery-badge { position: absolute; bottom: 4px; right: 4px; background: rgba(0,0,0,0.7); color: #fff; font-size: 10px; padding: 2px 6px; border-radius: 4px; }
        /* List items for links and files */
        .gallery-list-item { display: flex; align-items: center; gap: 12px; padding: 10px 14px; background: #2c2d30; border: 1px solid #3f3f46; border-radius: 8px; cursor: pointer; transition: all 0.2s; text-decoration: none; color: inherit; }
        .gallery-list-item:hover { border-color: #1d9bd1; background: #333; }
        .gallery-list-icon { width: 40px; height: 40px; border-radius: 6px; background: #3f3f46; display: flex; align-items: center; justify-content: center; font-size: 18px; flex-shrink: 0; }
        .gallery-list-info { flex: 1; min-width: 0; }
        .gallery-list-title { font-size: 14px; font-weight: 600; color: #fff; white-space: nowrap; overflow: hidden; text-overflow: ellipsis; }
        .gallery-list-meta { font-size: 12px; color: #ababad; margin-top: 2px; white-space: nowrap; overflow: hidden; text-overflow: ellipsis; }
        .gallery-list-size { font-size: 12px; color: #565856; flex-shrink: 0; }
        /* Gallery lightbox */
        .gallery-lightbox { display: none; position: fixed; inset: 0; background: rgba(0,0,0,0.95); z-index: 2100; align-items: center; justify-content: center; flex-direction: column; }
        .gallery-lightbox.visible { display: flex; }
        .gallery-lightbox-close { position: absolute; top: 16px; right: 16px; background: none; border: none; color: #fff; font-size: 28px; cursor: pointer; z-index: 2; }
        .gallery-lightbox-nav { position: absolute; top: 50%; transform: translateY(-50%); background: rgba(255,255,255,0.1); border: none; color: #fff; font-size: 32px; cursor: pointer; padding: 8px 14px; border-radius: 8px; z-index: 2; }
        .gallery-lightbox-nav:hover { background: rgba(255,255,255,0.2); }
        .gallery-lightbox-nav.prev { left: 16px; }
        .gallery-lightbox-nav.next { right: 16px; }
        .gallery-lightbox-content { max-width: 90vw; max-height: 85vh; object-fit: contain; border-radius: 4px; }
        .gallery-lightbox-info { color: #ababad; font-size: 13px; margin-top: 8px; text-align: center; }
        @media print {
            body, .container { background: #fff !important; color: #000 !important; height: auto !important; overflow: visible !important; }
            .container { display: block !important; }
            .messages { overflow: visible !important; height: auto !important; flex: none !important; padding: 10px !important; }
            header { background: #fff !important; color: #000 !important; border-bottom: 1px solid #ccc !important; }
            header h1 { color: #333 !important; }
            .date-picker { display: none !important; }
            .message { page-break-inside: avoid; background: transparent !important; }
            .message:hover { background: transparent !important; }
            .message-username { color: #000 !important; }
            .message-time { color: #666 !important; }
            .message-text, .message-text p { color: #000 !important; }
            .message-text a { color: #1a73e8 !important; }
            .message-text code, .inline-code { background: #f0f0f0 !important; color: #333 !important; border-color: #ccc !important; }
            .message-text pre, .code-block { background: #f0f0f0 !important; color: #333 !important; border-color: #ccc !important; }
            .code-block code, .message-text pre code { background: none !important; border: none !important; color: inherit !important; }
            .message-text blockquote { color: #555 !important; border-left-color: #ccc !important; }
            .message-avatar { background: #ddd !important; color: #000 !important; }
            .reply-user { color: #000 !important; }
            .reply-time { color: #666 !important; }
            .reply-text, .reply-text p { color: #333 !important; }
            .replies { border-left-color: #ccc !important; }
            .reply:hover { background: transparent !important; }
            .quote-card { background: #f5f5f5 !important; border-left-color: #ccc !important; }
            .quote-card-author { color: #000 !important; }
            .quote-card-body, .quote-card-body p { color: #333 !important; }
            .file-attachment { background: #f5f5f5 !important; border-color: #ccc !important; }
            .file-name { color: #000 !important; }
            .system-message-text { color: #555 !important; }
            .system-message-text strong { color: #000 !important; }
            .scroll-to-bottom { display: none !important; }
            .gallery-btn { display: none !important; }
            .gallery-overlay, .gallery-lightbox { display: none !important; }
            .image-attachment img { max-width: 300px !important; border-color: #ccc !important; }
        }
    </style>
</head>
<body>
    <div class="container">
        <header>
            <h1>''' + str(total_messages) + ''' сообщений • ''' + date_range + '''</h1>
            <div style="display:flex;align-items:center;gap:4px;">
                <input type="date" id="datePicker" class="date-picker" title="Перейти к дате">
                <button class="gallery-btn" id="galleryBtn" title="Media gallery">&#128444; Media</button>
            </div>
        </header>
        <div class="messages" id="messages">
'''
    
    # ДОБАВИТЬ СООБЩЕНИЯ
    for msg in main_messages:
        try:
            user_info = msg.get('u') or {}
            username = user_info.get('username', 'Unknown')
            full_name = user_info.get('name', username)
            raw_msg = msg.get('msg', '')
            text = escape_html(raw_msg)
            ts = msg.get('ts', '')
            formatted_time = format_timestamp(ts)
            avatar_letter = username[0].upper() if username else '?'
            avatar_url = resolve_avatar(username)
            if avatar_url:
                avatar_content = f'<img src="{escape_html(avatar_url)}" alt="{escape_html(username)}">'
            else:
                avatar_content = avatar_letter
            quote_cards_html, quote_file_ids, quote_name_tokens, quote_links = render_quote_cards(
                msg.get('attachments'),
                files_dir,
                base_url=base_url,
                file_lookup=file_lookup,
                output_dir=output_dir
            )
            attachments = collect_message_attachments(msg)
            system_info = render_system_message(msg, user_display_lookup)
            search_base_text = normalize_search_text(
                full_name,
                username,
                system_info['plain'] if system_info else extract_plain_text_from_message(msg),
                attachments_plain_text(attachments)
            )
            message_classes = ["message"]
            if system_info:
                message_classes.append("message-system")
            html_content += f'        <div class="{" ".join(message_classes)}" data-search-base="{escape_html(search_base_text)}" data-ts="{escape_html(ts)}">\n            <div class="message-header">\n                <div class="message-avatar">{avatar_content}</div>\n                <div class="message-user-info">\n                    <div class="message-username">{escape_html(full_name)}</div>\n                    <div class="message-time">{formatted_time}</div>\n                </div>\n            </div>\n'
            
            if quote_cards_html:
                html_content += '            <div class="quote-cards">\n'
                html_content += quote_cards_html
                html_content += '            </div>\n'

            # Markdown или обычный текст
            md = msg.get('md')
            md_render = md
            if quote_links and md_render and isinstance(md_render, list):
                md_render = filter_quote_links_from_markdown(md_render, quote_links)

            if system_info:
                html_content += f'            <div class="message-text system-message-text">{system_info["html"]}</div>\n'
            elif md_render and isinstance(md_render, list):
                html_content += '            <div class="message-text">\n'
                html_content += parse_markdown_to_html(md_render)
                html_content += '            </div>\n'
            else:
                text_source = raw_msg
                if quote_links:
                    text_source = strip_quote_links_from_text(raw_msg, quote_links) or ""
                text_to_render = _format_plain_text(text_source)
                html_content += f'            <div class="message-text">{text_to_render}</div>\n'

            if attachments and (quote_file_ids or quote_name_tokens):
                filtered = []
                for att in attachments:
                    file_id = att.get('file_id')
                    normalized_tokens = []
                    for field in ('title', 'name', 'image_url', 'title_link', 'url'):
                        normalized = normalize_filename(att.get(field))
                        if normalized:
                            normalized_tokens.append(normalized.lower())
                    if (file_id and file_id in quote_file_ids) or any(token in quote_name_tokens for token in normalized_tokens):
                        continue
                    filtered.append(att)
                attachments = filtered

            # ВЛОЖЕНИЯ
            if attachments:
                html_content += '            <div class="attachments">\n'
                for att in attachments:
                    html_content += create_attachment_html(att, files_dir, base_url=base_url, file_lookup=file_lookup, output_dir=output_dir)
                    html_content += '\n'
                html_content += '            </div>\n'

            replies = thread_map.get(msg.get('_id'), [])
            if replies:
                replies_count = len(replies)
                html_content += f'            <div class="replies-section">\n                <button class="toggle-replies" onclick="toggleReplies(this, {replies_count})">Show replies ({replies_count})</button>\n                <div class="replies" style="display: none;">\n'
                for reply_msg in replies:
                    html_content += create_reply_html(
                        reply_msg,
                        files_dir,
                        base_url=base_url,
                        file_lookup=file_lookup,
                        get_avatar_url=resolve_avatar,
                        output_dir=output_dir
                    )
                    html_content += '\n'
                html_content += '                </div>\n            </div>\n'

            html_content += '        </div>\n'
        
        except Exception as e:
            print(f"⚠ Warning processing message: {e}")
            continue
    
    # HTML КОНЕЦ
    html_content += '''        </div>
    </div>
    <!-- Gallery overlay -->
    <div class="gallery-overlay" id="galleryOverlay">
        <div class="gallery-header">
            <div class="gallery-title" id="galleryTitle">Media</div>
            <button class="gallery-close" id="galleryClose">Close</button>
        </div>
        <div class="gallery-tabs">
            <button class="gallery-tab active" data-tab="media">&#128444; Media <span class="tab-count" id="tabCountMedia"></span></button>
            <button class="gallery-tab" data-tab="links">&#128279; Links <span class="tab-count" id="tabCountLinks"></span></button>
            <button class="gallery-tab" data-tab="files">&#128196; Files <span class="tab-count" id="tabCountFiles"></span></button>
        </div>
        <div class="gallery-grid" id="galleryGrid"></div>
    </div>
    <div class="gallery-lightbox" id="galleryLightbox">
        <button class="gallery-lightbox-close" id="lbClose">&times;</button>
        <button class="gallery-lightbox-nav prev" id="lbPrev">&#8249;</button>
        <button class="gallery-lightbox-nav next" id="lbNext">&#8250;</button>
        <img id="lbImage" class="gallery-lightbox-content" style="display:none;">
        <video id="lbVideo" class="gallery-lightbox-content" controls style="display:none;"></video>
        <div class="gallery-lightbox-info" id="lbInfo"></div>
    </div>
    <button class="scroll-to-bottom" onclick="scrollToBottom()" title="Перейти к последнему сообщению">⬇</button>
    <script>
        // Функция для прокрутки к последнему сообщению
        function scrollToBottom() {
            const messages = document.querySelector('.messages');
            if (messages) {
                messages.scrollTo({
                    top: messages.scrollHeight,
                    behavior: 'smooth'
                });
            }
        }

        // Date picker — jump to date
        (function() {
            const picker = document.getElementById('datePicker');
            if (!picker) return;
            const allMessages = Array.from(document.querySelectorAll('.message[data-ts]'));
            if (!allMessages.length) return;
            // Set min/max from actual messages
            var dates = allMessages.map(function(el) { return el.dataset.ts.slice(0, 10); });
            picker.min = dates[0];
            picker.max = dates[dates.length - 1];
            picker.addEventListener('change', function() {
                var target = picker.value; // YYYY-MM-DD
                if (!target) return;
                // Find first message on or after this date
                for (var i = 0; i < allMessages.length; i++) {
                    var msgDate = allMessages[i].dataset.ts.slice(0, 10);
                    if (msgDate >= target) {
                        allMessages[i].scrollIntoView({ behavior: 'smooth', block: 'start' });
                        allMessages[i].style.transition = 'background 0.3s';
                        allMessages[i].style.background = 'rgba(131, 89, 255, 0.2)';
                        setTimeout(function() { allMessages[i].style.background = ''; }, 2000);
                        break;
                    }
                }
            });
        })();
        
        // Функция для переключения видимости ответов
        function toggleReplies(button, count) {
            const repliesDiv = button.nextElementSibling;
            const isHidden = repliesDiv.style.display === 'none';
            repliesDiv.style.display = isHidden ? 'block' : 'none';
            button.textContent = isHidden ? 'Hide replies (' + count + ')' : 'Show replies (' + count + ')';
        }
        
        (function() {
            // Инициализация кнопок для раскрытия/скрытия тредов (на случай, если onclick не используется)
            document.querySelectorAll('.toggle-replies').forEach(button => {
                const repliesDiv = button.nextElementSibling;
                if (repliesDiv && repliesDiv.classList.contains('replies')) {
                    // Проверяем, что у кнопки нет onclick (для обратной совместимости)
                    if (!button.onclick) {
                        button.addEventListener('click', () => {
                            const count = repliesDiv.querySelectorAll('.reply').length;
                            toggleReplies(button, count);
                        });
                    }
                }
            });

            // Поиск внутри чата через postMessage от родительского окна
            const messageElements = Array.from(document.querySelectorAll('.message'));
            const normalize = (text) => (text || '').toLowerCase().replace(/ё/g, 'е').trim();
            const escapeHtml = (text) => text.replace(/</g, '&lt;').replace(/>/g, '&gt;');
            
            window.addEventListener('message', (event) => {
                if (event.data.type === 'search') {
                    var rawQuery = (event.data.query || '').trim();

                    if (!rawQuery) {
                        messageElements.forEach(function(el) {
                            el.style.display = '';
                            el.style.background = '';
                        });
                        window.parent.postMessage({ type: 'searchResults', results: [] }, '*');
                        return;
                    }

                    // Parse search operators
                    var fromUser = null;
                    var afterDate = null;
                    var beforeDate = null;
                    var useRegex = false;
                    var regexObj = null;
                    var textQuery = rawQuery;

                    // Extract from:username
                    textQuery = textQuery.replace(/from:([\\w.]+)/gi, function(m, u) { fromUser = u.toLowerCase(); return ''; });
                    // Extract after:YYYY-MM-DD
                    textQuery = textQuery.replace(/after:(\\d{4}-\\d{2}-\\d{2})/gi, function(m, d) { afterDate = d; return ''; });
                    // Extract before:YYYY-MM-DD
                    textQuery = textQuery.replace(/before:(\\d{4}-\\d{2}-\\d{2})/gi, function(m, d) { beforeDate = d; return ''; });
                    textQuery = textQuery.trim();

                    // Check for regex pattern /pattern/flags
                    var rxMatch = textQuery.match(/^\\/(.+)\\/([gimsuy]*)$/);
                    if (rxMatch) {
                        try {
                            regexObj = new RegExp(rxMatch[1], rxMatch[2] || 'i');
                            useRegex = true;
                            textQuery = '';
                        } catch(e) { /* invalid regex, treat as text */ }
                    }

                    // Build text tokens for normal search
                    var tokens = [];
                    if (textQuery) {
                        tokens = normalize(textQuery).split(/\\s+/).filter(function(t) { return t.length > 0; });
                    }

                    // Need at least one filter
                    if (!tokens.length && !fromUser && !afterDate && !beforeDate && !useRegex) {
                        window.parent.postMessage({ type: 'searchResults', results: [], query: rawQuery }, '*');
                        return;
                    }

                    var results = [];
                    messageElements.forEach(function(el, index) {
                        // Filter by author
                        if (fromUser) {
                            var userEl = el.querySelector('.message-username');
                            var searchBase = (el.dataset.searchBase || '').toLowerCase();
                            var userText = userEl ? userEl.textContent.toLowerCase() : '';
                            if (userText.indexOf(fromUser) === -1 && searchBase.indexOf(fromUser) === -1) {
                                el.style.display = 'none';
                                return;
                            }
                        }

                        // Filter by date
                        var ts = el.dataset.ts || '';
                        var msgDate = ts.slice(0, 10);
                        if (afterDate && msgDate < afterDate) { el.style.display = 'none'; return; }
                        if (beforeDate && msgDate > beforeDate) { el.style.display = 'none'; return; }

                        // Filter by text (regex or tokens)
                        var text = normalize(el.textContent);
                        if (useRegex && regexObj) {
                            if (!regexObj.test(el.textContent)) { el.style.display = 'none'; return; }
                        } else if (tokens.length) {
                            var allMatch = tokens.every(function(t) { return text.indexOf(t) !== -1; });
                            if (!allMatch) { el.style.display = 'none'; return; }
                        }

                        // Match — collect result
                        var messageText = el.querySelector('.message-text');
                        var usernameEl = el.querySelector('.message-username');
                        var timeEl = el.querySelector('.message-time');

                        if (messageText || fromUser || afterDate || beforeDate) {
                            var snippet = messageText ? messageText.textContent.trim() : '[system]';
                            if (snippet.length > 150) {
                                var firstToken = tokens.length ? tokens[0] : '';
                                var firstIdx = firstToken ? normalize(snippet).indexOf(firstToken) : 0;
                                if (firstIdx === -1) firstIdx = 0;
                                var start = Math.max(0, firstIdx - 50);
                                var end = Math.min(snippet.length, firstIdx + (firstToken.length || 0) + 100);
                                snippet = (start > 0 ? '...' : '') + snippet.substring(start, end) + (end < snippet.length ? '...' : '');
                            }
                            results.push({
                                index: index,
                                username: usernameEl ? usernameEl.textContent : 'Unknown',
                                time: timeEl ? timeEl.textContent : '',
                                snippet: escapeHtml(snippet)
                            });
                        }
                        el.style.display = '';
                    });

                    window.parent.postMessage({ type: 'searchResults', results: results, query: rawQuery }, '*');
                }
                
                if (event.data.type === 'scrollToMessage') {
                    // Прокрутить к конкретному сообщению
                    const index = event.data.index;
                    if (messageElements[index]) {
                        messageElements[index].scrollIntoView({ behavior: 'smooth', block: 'center' });
                        // Кратковременная подсветка
                        messageElements[index].style.background = '#3f3f46';
                        setTimeout(() => {
                            messageElements[index].style.background = '';
                        }, 1500);
                    }
                }
            });
        })();

        // Исправление путей для локального открытия
        (function() {
            // Проверяем, открыта ли страница локально (file://)
            if (window.location.protocol === 'file:') {
                // Предполагаем структуру: exports_root/chats/room_name/file.html
                // Нужно подняться на 2 уровня вверх, чтобы попасть в exports_root

                // Находим все элементы с src или href, которые начинаются с /exports/
                const elements = document.querySelectorAll('[src^="/exports/"], [href^="/exports/"]');
                elements.forEach(function(element) {
                    const attr = element.hasAttribute('src') ? 'src' : 'href';
                    const currentValue = element.getAttribute(attr);
                    if (currentValue && currentValue.startsWith('/exports/')) {
                        // Заменяем /exports/ на ../../ (поднимаемся на 2 уровня вверх)
                        var newPath = currentValue.replace('/exports/', '../../');
                        element.setAttribute(attr, newPath);
                    }
                });

                // Также исправляем CSS background-image
                const styleElements = document.querySelectorAll('[style*="/exports/"]');
                styleElements.forEach(function(element) {
                    var style = element.getAttribute('style');
                    if (style && style.indexOf('/exports/') !== -1) {
                        style = style.split('/exports/').join('../../');
                        element.setAttribute('style', style);
                    }
                });
            }
        })();

        // ===== Media Gallery (Telegram-style: Media / Links / Files tabs) =====
        (function() {
            var galleryBtn = document.getElementById('galleryBtn');
            var overlay = document.getElementById('galleryOverlay');
            var grid = document.getElementById('galleryGrid');
            var closeBtn = document.getElementById('galleryClose');
            var lightbox = document.getElementById('galleryLightbox');
            var lbImage = document.getElementById('lbImage');
            var lbVideo = document.getElementById('lbVideo');
            var lbInfo = document.getElementById('lbInfo');
            var lbClose = document.getElementById('lbClose');
            var lbPrev = document.getElementById('lbPrev');
            var lbNext = document.getElementById('lbNext');
            var tabs = document.querySelectorAll('.gallery-tab');

            var mediaItems = [];
            var linkItems = [];
            var fileItems = [];
            var currentTab = 'media';
            var currentLbIndex = -1;
            var collected = false;

            var escHtml = function(s) { return s.replace(/&/g,'&amp;').replace(/</g,'&lt;').replace(/>/g,'&gt;').replace(/"/g,'&quot;'); };

            function collectAll() {
                if (collected) return;
                collected = true;
                mediaItems = []; linkItems = []; fileItems = [];
                var msgs = document.querySelectorAll('.message');
                msgs.forEach(function(msg) {
                    var userEl = msg.querySelector('.message-username');
                    var timeEl = msg.querySelector('.message-time');
                    var username = userEl ? userEl.textContent : '';
                    var time = timeEl ? timeEl.textContent : '';

                    // Media: images and videos
                    msg.querySelectorAll('.image-attachment img, .attachment img, .reply-attachment img').forEach(function(img) {
                        var src = img.src || img.getAttribute('src');
                        if (src) mediaItems.push({ type: 'image', src: src, username: username, time: time });
                    });
                    msg.querySelectorAll('.image-attachment video, .attachment video, video[src]').forEach(function(vid) {
                        var src = vid.src || vid.getAttribute('src');
                        if (src) mediaItems.push({ type: 'video', src: src, username: username, time: time });
                    });

                    // Links: from message text
                    msg.querySelectorAll('.message-text a, .reply-text a').forEach(function(a) {
                        var href = a.href || a.getAttribute('href') || '';
                        if (!href || href.startsWith('#') || href.startsWith('javascript')) return;
                        var text = a.textContent.trim();
                        // Skip file attachment links already counted
                        if (a.closest('.file-attachment') || a.closest('.image-attachment')) return;
                        linkItems.push({ url: href, text: text || href, username: username, time: time });
                    });

                    // Files: from file-attachment blocks
                    msg.querySelectorAll('.file-attachment').forEach(function(fa) {
                        var link = fa.querySelector('.file-link');
                        var nameEl = fa.querySelector('.file-name');
                        var metaEl = fa.querySelector('.file-meta');
                        var href = link ? (link.href || link.getAttribute('href')) : '';
                        var name = nameEl ? nameEl.textContent.trim() : 'File';
                        var meta = metaEl ? metaEl.textContent.trim() : '';
                        fileItems.push({ url: href, name: name, meta: meta, username: username, time: time });
                    });
                });

                // Update tab counts
                document.getElementById('tabCountMedia').textContent = mediaItems.length;
                document.getElementById('tabCountLinks').textContent = linkItems.length;
                document.getElementById('tabCountFiles').textContent = fileItems.length;
            }

            function renderTab(tab) {
                currentTab = tab;
                tabs.forEach(function(t) { t.classList.toggle('active', t.dataset.tab === tab); });

                if (tab === 'media') {
                    grid.className = 'gallery-grid';
                    if (!mediaItems.length) {
                        grid.innerHTML = '<div style="grid-column:1/-1;text-align:center;color:#ababad;padding:40px;">No media files</div>';
                        return;
                    }
                    var html = '';
                    mediaItems.forEach(function(item, i) {
                        if (item.type === 'video') {
                            html += '<div class="gallery-item" data-idx="' + i + '">' +
                                '<video src="' + escHtml(item.src) + '" muted preload="metadata"></video>' +
                                '<span class="gallery-badge">&#9654; video</span></div>';
                        } else {
                            html += '<div class="gallery-item" data-idx="' + i + '">' +
                                '<img src="' + escHtml(item.src) + '" loading="lazy">' +
                                '</div>';
                        }
                    });
                    grid.innerHTML = html;
                    grid.querySelectorAll('.gallery-item').forEach(function(el) {
                        el.addEventListener('click', function() { openLightbox(parseInt(el.dataset.idx)); });
                    });

                } else if (tab === 'links') {
                    grid.className = 'gallery-grid list-view';
                    if (!linkItems.length) {
                        grid.innerHTML = '<div style="text-align:center;color:#ababad;padding:40px;">No links found</div>';
                        return;
                    }
                    var html = '';
                    linkItems.forEach(function(item) {
                        var domain = '';
                        try { domain = new URL(item.url).hostname; } catch(e) {}
                        html += '<a class="gallery-list-item" href="' + escHtml(item.url) + '" target="_blank" rel="noopener">' +
                            '<div class="gallery-list-icon">&#128279;</div>' +
                            '<div class="gallery-list-info">' +
                            '<div class="gallery-list-title">' + escHtml(item.text) + '</div>' +
                            '<div class="gallery-list-meta">' + escHtml(domain) + ' &bull; ' + escHtml(item.username) + ' &bull; ' + escHtml(item.time) + '</div>' +
                            '</div></a>';
                    });
                    grid.innerHTML = html;

                } else if (tab === 'files') {
                    grid.className = 'gallery-grid list-view';
                    if (!fileItems.length) {
                        grid.innerHTML = '<div style="text-align:center;color:#ababad;padding:40px;">No files found</div>';
                        return;
                    }
                    var html = '';
                    fileItems.forEach(function(item) {
                        var ext = '';
                        var dotIdx = item.name.lastIndexOf('.');
                        if (dotIdx > 0) ext = item.name.substring(dotIdx + 1).toUpperCase();
                        var icon = '&#128196;';
                        if (['PDF'].indexOf(ext) !== -1) icon = '&#128213;';
                        else if (['ZIP','RAR','7Z','GZ','TAR'].indexOf(ext) !== -1) icon = '&#128230;';
                        else if (['DOC','DOCX','ODT','TXT','RTF'].indexOf(ext) !== -1) icon = '&#128196;';
                        else if (['XLS','XLSX','CSV'].indexOf(ext) !== -1) icon = '&#128202;';
                        var link = item.url ? '<a class="gallery-list-item" href="' + escHtml(item.url) + '" target="_blank" rel="noopener">' : '<div class="gallery-list-item">';
                        var closeTag = item.url ? '</a>' : '</div>';
                        html += link +
                            '<div class="gallery-list-icon">' + icon + '</div>' +
                            '<div class="gallery-list-info">' +
                            '<div class="gallery-list-title">' + escHtml(item.name) + '</div>' +
                            '<div class="gallery-list-meta">' + escHtml(item.username) + ' &bull; ' + escHtml(item.time) + '</div>' +
                            '</div>' +
                            '<div class="gallery-list-size">' + escHtml(item.meta) + '</div>' +
                            closeTag;
                    });
                    grid.innerHTML = html;
                }
            }

            function openLightbox(idx) {
                if (idx < 0 || idx >= mediaItems.length) return;
                currentLbIndex = idx;
                var item = mediaItems[idx];
                lbImage.style.display = 'none';
                lbVideo.style.display = 'none';
                lbVideo.pause();
                if (item.type === 'video') {
                    lbVideo.src = item.src;
                    lbVideo.style.display = 'block';
                } else {
                    lbImage.src = item.src;
                    lbImage.style.display = 'block';
                }
                lbInfo.textContent = (idx + 1) + ' / ' + mediaItems.length + '  —  ' + item.username + '  ' + item.time;
                lightbox.classList.add('visible');
            }

            function closeLightbox() {
                lightbox.classList.remove('visible');
                lbVideo.pause();
                lbVideo.src = '';
            }

            galleryBtn.addEventListener('click', function() {
                collectAll();
                renderTab('media');
                overlay.classList.add('visible');
            });
            tabs.forEach(function(tab) {
                tab.addEventListener('click', function() { renderTab(tab.dataset.tab); });
            });
            closeBtn.addEventListener('click', function() { overlay.classList.remove('visible'); });
            overlay.addEventListener('click', function(e) { if (e.target === overlay) overlay.classList.remove('visible'); });
            lbClose.addEventListener('click', closeLightbox);
            lbPrev.addEventListener('click', function() { openLightbox(currentLbIndex - 1); });
            lbNext.addEventListener('click', function() { openLightbox(currentLbIndex + 1); });
            lightbox.addEventListener('click', function(e) { if (e.target === lightbox) closeLightbox(); });
            document.addEventListener('keydown', function(e) {
                if (lightbox.classList.contains('visible')) {
                    if (e.key === 'Escape') closeLightbox();
                    else if (e.key === 'ArrowLeft') openLightbox(currentLbIndex - 1);
                    else if (e.key === 'ArrowRight') openLightbox(currentLbIndex + 1);
                } else if (overlay.classList.contains('visible') && e.key === 'Escape') {
                    overlay.classList.remove('visible');
                }
            });
        })();

        // ===== Virtual scroll for large chats =====
        (function() {
            var THRESHOLD = 200; // Only virtualize if more than 200 messages
            var BUFFER = 30; // Render this many messages above/below viewport
            var messagesContainer = document.getElementById('messages');
            var allMessages = Array.from(messagesContainer.querySelectorAll('.message'));
            if (allMessages.length <= THRESHOLD) return; // Small chat, no need

            // Measure average message height
            var sampleCount = Math.min(50, allMessages.length);
            var totalSampleHeight = 0;
            for (var i = 0; i < sampleCount; i++) {
                totalSampleHeight += allMessages[i].offsetHeight + 8; // 8px margin
            }
            var avgHeight = totalSampleHeight / sampleCount;

            // Create sentinel spacers
            var topSpacer = document.createElement('div');
            topSpacer.id = 'vScrollTop';
            topSpacer.style.height = '0px';
            var bottomSpacer = document.createElement('div');
            bottomSpacer.id = 'vScrollBottom';
            bottomSpacer.style.height = '0px';
            messagesContainer.insertBefore(topSpacer, messagesContainer.firstChild);
            messagesContainer.appendChild(bottomSpacer);

            var visibleStart = 0;
            var visibleEnd = Math.min(allMessages.length, BUFFER * 2);
            var isSearchActive = false;

            function hideAll() {
                for (var i = 0; i < allMessages.length; i++) {
                    allMessages[i].style.display = 'none';
                }
            }

            function showRange(start, end) {
                start = Math.max(0, start);
                end = Math.min(allMessages.length, end);
                // Hide previously visible messages outside new range
                for (var i = visibleStart; i < visibleEnd; i++) {
                    if (i < start || i >= end) {
                        allMessages[i].style.display = 'none';
                    }
                }
                // Show new range
                for (var i = start; i < end; i++) {
                    if (allMessages[i].style.display === 'none') {
                        allMessages[i].style.display = '';
                    }
                }
                // Update spacers
                topSpacer.style.height = (start * avgHeight) + 'px';
                bottomSpacer.style.height = ((allMessages.length - end) * avgHeight) + 'px';
                visibleStart = start;
                visibleEnd = end;
            }

            function updateVisibleRange() {
                if (isSearchActive) return;
                var scrollTop = messagesContainer.scrollTop;
                var viewportHeight = messagesContainer.clientHeight;
                // Estimate which message index is at top of viewport
                var estimatedTop = Math.floor(scrollTop / avgHeight);
                var estimatedBottom = Math.ceil((scrollTop + viewportHeight) / avgHeight);
                var newStart = Math.max(0, estimatedTop - BUFFER);
                var newEnd = Math.min(allMessages.length, estimatedBottom + BUFFER);
                // Only update if changed significantly
                if (Math.abs(newStart - visibleStart) > 10 || Math.abs(newEnd - visibleEnd) > 10) {
                    showRange(newStart, newEnd);
                }
            }

            // Initial: show first batch, hide rest
            hideAll();
            showRange(0, BUFFER * 2);

            var scrollTimeout;
            messagesContainer.addEventListener('scroll', function() {
                if (scrollTimeout) cancelAnimationFrame(scrollTimeout);
                scrollTimeout = requestAnimationFrame(updateVisibleRange);
            });

            // Override scrollToBottom for virtualization
            window.scrollToBottom = function() {
                showRange(Math.max(0, allMessages.length - BUFFER * 2), allMessages.length);
                requestAnimationFrame(function() {
                    messagesContainer.scrollTop = messagesContainer.scrollHeight;
                });
            };

            // Listen for search: when search is active, disable virtualization
            window.addEventListener('message', function(event) {
                if (event.data && event.data.type === 'search') {
                    var q = (event.data.query || '').trim();
                    if (q) {
                        // Search is active — show all, disable virtualization
                        isSearchActive = true;
                        topSpacer.style.height = '0px';
                        bottomSpacer.style.height = '0px';
                        // The search handler already sets display on each message
                    } else {
                        // Search cleared — re-enable virtualization
                        isSearchActive = false;
                        hideAll();
                        // Show around current scroll position
                        updateVisibleRange();
                    }
                }
                // scrollToMessage — ensure target is visible
                if (event.data && event.data.type === 'scrollToMessage') {
                    var idx = event.data.index;
                    if (idx >= 0 && idx < allMessages.length) {
                        var newStart = Math.max(0, idx - BUFFER);
                        var newEnd = Math.min(allMessages.length, idx + BUFFER);
                        isSearchActive = false;
                        showRange(newStart, newEnd);
                    }
                }
            });

            // Date picker integration — override scroll behavior
            var picker = document.getElementById('datePicker');
            if (picker) {
                picker.addEventListener('change', function() {
                    var target = picker.value;
                    if (!target) return;
                    for (var i = 0; i < allMessages.length; i++) {
                        var msgDate = (allMessages[i].dataset.ts || '').slice(0, 10);
                        if (msgDate >= target) {
                            var newStart = Math.max(0, i - BUFFER);
                            var newEnd = Math.min(allMessages.length, i + BUFFER);
                            showRange(newStart, newEnd);
                            requestAnimationFrame(function() {
                                allMessages[i].scrollIntoView({ behavior: 'smooth', block: 'start' });
                                allMessages[i].style.transition = 'background 0.3s';
                                allMessages[i].style.background = 'rgba(131, 89, 255, 0.2)';
                                setTimeout(function() { allMessages[i].style.background = ''; }, 2000);
                            });
                            break;
                        }
                    }
                });
            }
        })();
    </script>
</body>
</html>
'''

    with open(output_file, 'w', encoding='utf-8') as f:
        f.write(html_content)
    
    print(f"✓ OK: {output_file}")
    return output_file

def main():
    if len(sys.argv) < 2:
        print("Usage: python3 convert.py <export.json> [output.html] [-d files_dir] [-b base_url]")
        print("Examples:")
        print("  python3 convert.py export_room_20250101.json")
        print("  python3 convert.py export_room_20250101.json viewer.html")
        print("  python3 convert.py export_room_20250101.json -d ./custom_dir")
        print("  python3 convert.py export_room_20250101.json -b https://your-server.rocket.chat")
        print("По умолчанию HTML и папка файлов берутся из имени JSON.")
        sys.exit(1)
    
    json_file = sys.argv[1]
    json_path = Path(json_file)
    json_dir = json_path.parent if str(json_path.parent) != '' else Path('.')
    base_name = json_path.stem
    default_output_path = json_dir / f"{base_name}.html"
    default_files_dir = json_dir / base_name
    
    output_file = str(default_output_path)
    files_dir = str(default_files_dir)
    files_dir_overridden = False
    base_url_override = None
    
    # Парсинг аргументов
    i = 2
    while i < len(sys.argv):
        if sys.argv[i] in ['-d', '--files-dir']:
            if i + 1 < len(sys.argv):
                files_dir = sys.argv[i + 1]
                files_dir_overridden = True
                i += 2
            else:
                i += 1
        elif sys.argv[i] in ['-b', '--base-url']:
            if i + 1 < len(sys.argv):
                base_url_override = sys.argv[i + 1]
                i += 2
            else:
                i += 1
        elif not sys.argv[i].startswith('-'):
            if not (i > 0 and sys.argv[i-1] in ['-d', '--files-dir']):
                output_file = sys.argv[i]
            i += 1
        else:
            i += 1
    
    if not Path(json_file).exists():
        print(f"✗ File not found: {json_file}")
        sys.exit(1)
    
    data = load_export(json_file)
    if base_url_override:
        data.setdefault('meta', {})
        data['meta']['base_url'] = base_url_override.rstrip('/')
    print(f"📊 Room: {data.get('room', {}).get('name', 'Unknown')}")
    print(f"💬 Messages: {len(data.get('messages', []))}")
    
    if files_dir:
        files_dir_path = Path(files_dir)
        if files_dir_path.exists():
            print(f"📁 Files dir: {files_dir_path}")
        else:
            if files_dir_overridden:
                print(f"⚠ Warning: Files dir not found: {files_dir_path}")
                files_dir = None
            else:
                print(f"ℹ️ Папка с вложениями не найдена (ожидалась: {files_dir_path}). Будут использованы только ссылки из JSON.")
    
    print()
    base_dir_for_html = str(Path(files_dir).parent) if files_dir else str(json_dir)
    create_html(data, output_file, files_dir, base_dir_for_html)
    print(f"\n✨ Open {output_file} in browser\n")

def create_markdown(data: Dict, output_file: str, files_dir: Optional[str] = None):
    """Convert export JSON data to a Markdown file."""
    room = data.get('room', {})
    messages = data.get('messages', [])
    room_name = room.get('name', 'Unknown')
    room_type = room.get('type_name', room.get('type', ''))
    stats = data.get('statistics', {})
    date_range = stats.get('date_range', {})

    # Separate main messages from thread replies
    main_messages = [m for m in messages if not m.get('tmid')]
    thread_map: Dict[str, List[Dict]] = {}
    for m in messages:
        tmid = m.get('tmid')
        if tmid:
            thread_map.setdefault(tmid, []).append(m)

    output_dir = Path(output_file).resolve().parent

    def _ts(ts_val) -> str:
        return format_timestamp(ts_val) if ts_val else ''

    def _msg_text(msg: Dict) -> str:
        """Extract plain text from a message."""
        text = msg.get('msg', '')
        # System messages
        t = msg.get('t')
        if t:
            user = msg.get('u', {}).get('username', '?')
            if t == 'uj':
                return f'*{user} joined the channel*'
            elif t == 'ul':
                return f'*{user} left the channel*'
            elif t == 'au':
                return f'*{user} added {msg.get("msg", "")}*'
            elif t == 'ru':
                return f'*{user} removed {msg.get("msg", "")}*'
            elif t == 'room_changed_topic':
                return f'*{user} changed topic to: {text}*'
            elif t == 'room_changed_description':
                return f'*{user} changed description to: {text}*'
            elif t == 'room_changed_announcement':
                return f'*{user} changed announcement to: {text}*'
            elif t == 'r':
                return f'*{user} renamed the room to: {text}*'
            elif t:
                return f'*System: {t}* {text}'.strip()
        return text

    def _format_attachments(attachments, indent='') -> str:
        if not attachments:
            return ''
        lines = []
        for att in attachments:
            if not isinstance(att, dict):
                continue
            title = att.get('title') or att.get('name') or att.get('description', '')
            att_text = att.get('text', '')
            url = att.get('image_url') or att.get('title_link') or att.get('url', '')

            # Try to resolve local file
            local_path = None
            if files_dir and title:
                candidate = Path(files_dir) / sanitize_filename(title)
                if candidate.exists():
                    try:
                        local_path = str(candidate.resolve().relative_to(output_dir))
                    except ValueError:
                        local_path = str(candidate)

            if local_path:
                mime = att.get('image_type') or att.get('type') or ''
                if mime.startswith('image') or title.lower().endswith(('.png', '.jpg', '.jpeg', '.gif', '.webp')):
                    lines.append(f'{indent}![{title}]({local_path})')
                else:
                    lines.append(f'{indent}[{title}]({local_path})')
            elif url:
                lines.append(f'{indent}[{title or url}]({url})')
            elif title:
                lines.append(f'{indent}*Attachment: {title}*')
            if att_text:
                lines.append(f'{indent}> {att_text}')
        return '\n'.join(lines)

    # Build markdown
    lines = []
    lines.append(f'# {room_name}')
    lines.append('')
    if room_type:
        lines.append(f'**Type:** {room_type}  ')
    if date_range.get('earliest') and date_range.get('latest'):
        lines.append(f'**Period:** {date_range["earliest"][:10]} — {date_range["latest"][:10]}  ')
    lines.append(f'**Messages:** {len(messages)}  ')
    if stats.get('total_files'):
        lines.append(f'**Files:** {stats["total_files"]}  ')
    lines.append('')
    lines.append('---')
    lines.append('')

    current_date = None

    for msg in main_messages:
        ts = msg.get('ts', '')
        msg_date = ts[:10] if ts else None
        if msg_date and msg_date != current_date:
            current_date = msg_date
            lines.append(f'## {current_date}')
            lines.append('')

        user = msg.get('u', {})
        username = user.get('username', '?')
        display_name = user.get('name', username)
        time_str = _ts(ts)
        time_short = time_str.split(' ')[-1] if ' ' in time_str else time_str

        text = _msg_text(msg)
        attachments_md = _format_attachments(msg.get('attachments'))

        # Message line
        lines.append(f'**{display_name}** ({username}) — {time_short}')
        if text:
            lines.append(text)
        if attachments_md:
            lines.append(attachments_md)

        # Thread replies
        replies = thread_map.get(msg.get('_id'), [])
        if replies:
            lines.append('')
            for reply in replies:
                r_user = reply.get('u', {})
                r_name = r_user.get('name', r_user.get('username', '?'))
                r_time = _ts(reply.get('ts', ''))
                r_time_short = r_time.split(' ')[-1] if ' ' in r_time else r_time
                r_text = _msg_text(reply)
                r_atts = _format_attachments(reply.get('attachments'), indent='> ')
                lines.append(f'> **{r_name}** — {r_time_short}')
                if r_text:
                    lines.append(f'> {r_text}')
                if r_atts:
                    lines.append(r_atts)

        lines.append('')

    with open(output_file, 'w', encoding='utf-8') as f:
        f.write('\n'.join(lines))


def create_pdf(html_path: str, pdf_path: str):
    """Convert an existing HTML export file to PDF using WeasyPrint.
    Requires weasyprint to be installed (pip install weasyprint)."""
    try:
        from weasyprint import HTML
    except ImportError:
        raise ImportError("WeasyPrint is not installed. Install it with: pip install weasyprint")

    html_file = Path(html_path)
    if not html_file.exists():
        raise FileNotFoundError(f"HTML file not found: {html_path}")

    HTML(filename=str(html_file), base_url=str(html_file.parent)).write_pdf(pdf_path)


if __name__ == "__main__":
    main()
