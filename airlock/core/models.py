"""Strict Pydantic v2 data models, 12h AM/PM formatters, and `.lnk` shortcut resolution for Airlock."""

from __future__ import annotations

from datetime import datetime
import ntpath
from pathlib import Path
import posixpath
import re
import struct
from enum import Enum
from typing import Literal, Optional

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from airlock.core.domain_matcher import normalize_pattern

_TIME_HHMM_RE = re.compile(r"^(?:[01]\d|2[0-3]):[0-5]\d$")
_HEX_COLOR_RE = re.compile(r"^#[0-9a-fA-F]{6}$")
_APP_NAME_RE = re.compile(r"^[a-z0-9][a-z0-9._+\- ()]{0,120}\.exe$")
_EXE_TOKEN_RE = re.compile(r"([A-Za-z0-9][A-Za-z0-9._+\- ()]{0,118}\.exe)", re.IGNORECASE)
_PROCESS_START_RE = re.compile(
    r"--processStart\s+(?:\"([^\"]+\.exe)\"|'([^']+\.exe)'|([^\s\"']+\.exe))",
    re.IGNORECASE,
)

ALLOWED_WALLPAPER_THEMES = {
    "earth_space",
    "custom_image",
    "midnight_slate",
    "deep_obsidian",
    "nordic_indigo",
    "emerald_focus",
}

ALLOWED_WALLPAPER_POSITIONS = {
    "right_panel",
    "top_right",
}

_LNK_HEADER_MAGIC = b"\x4c\x00\x00\x00"
_LNK_CLSID = bytes.fromhex("0114020000000000c000000000000046")
_SKIP_UPDATER_EXES = {"update.exe", "squirrel.exe", "cmd.exe", "powershell.exe", "conhost.exe"}


def format_hhmm_12h(hhmm: str) -> str:
    """Convert a 24-hour `'HH:MM'` string into human-friendly 12-hour `'h:mm AM/PM'` format.

    Examples:
        '00:00' -> '12:00 AM'
        '06:00' -> '6:00 AM'
        '12:00' -> '12:00 PM'
        '13:05' -> '1:05 PM'
        '21:30' -> '9:30 PM'
    """
    cleaned = (hhmm or "").strip()
    if cleaned == "24:00":
        return "12:00 AM"
    if ":" not in cleaned:
        return cleaned
    parts = cleaned.split(":", 1)
    try:
        hour24 = int(parts[0]) % 24
        minute = int(parts[1][:2])
    except ValueError:
        return cleaned
    ampm = "AM" if hour24 < 12 else "PM"
    hour12 = hour24 % 12 or 12
    return f"{hour12}:{minute:02d} {ampm}"


def format_dt_12h(dt: datetime, *, reference_dt: Optional[datetime] = None) -> str:
    """Format a datetime in relatable 12-hour AM/PM format (adding weekday/date if on another day)."""
    time_part = format_hhmm_12h(f"{dt.hour:02d}:{dt.minute:02d}")
    if reference_dt is not None and dt.date() != reference_dt.date():
        day_abbr = dt.strftime("%a, %b")
        return f"{day_abbr} {dt.day} at {time_part}"
    return time_part


def _read_cstring_ansi(buf: bytes, offset: int) -> str:
    if offset <= 0 or offset >= len(buf):
        return ""
    end = buf.find(b"\x00", offset)
    raw = buf[offset:] if end == -1 else buf[offset:end]
    return raw.decode("cp1252", errors="ignore").strip()


def _read_cstring_utf16le(buf: bytes, offset: int) -> str:
    if offset <= 0 or offset + 1 >= len(buf):
        return ""
    pos = offset
    chars: list[bytes] = []
    while pos + 1 < len(buf):
        pair = buf[pos : pos + 2]
        if pair == b"\x00\x00":
            break
        chars.append(pair)
        pos += 2
    return b"".join(chars).decode("utf-16le", errors="ignore").strip()


def _clean_strict_exe_basename(candidate: str) -> str:
    if not candidate:
        return ""
    cleaned = candidate.strip().strip('"').strip("'")
    base = ntpath.basename(cleaned)
    base = posixpath.basename(base).strip().lower()
    if not base.endswith(".exe"):
        return ""
    if any(ch in base for ch in ("/", "\\", ":", "*", "?", '"', "<", ">", "|")) or any(
        ord(ch) < 32 for ch in base
    ):
        return ""
    return base if _APP_NAME_RE.match(base) else ""


def resolve_lnk_bytes(data: bytes, fallback_filename: str = "") -> str:
    """Resolve a Windows Shell Link (`.lnk` `[MS-SHLLINK]`) binary buffer to its target `.exe` name.

    Handles standard `LinkInfo` local/Unicode base paths, Squirrel/Electron launcher
    arguments (`Update.exe --processStart Discord.exe`), `StringData` relative paths,
    and Shell Item IDList / raw UTF-16LE & ANSI path extraction.
    """
    if not isinstance(data, (bytes, bytearray)) or len(data) < 76:
        return ""
    buf = bytes(data)
    if buf[:4] != _LNK_HEADER_MAGIC or buf[4:20] != _LNK_CLSID:
        return ""

    link_flags = struct.unpack_from("<I", buf, 0x14)[0]
    has_id_list = bool(link_flags & 0x00000001)
    has_link_info = bool(link_flags & 0x00000002)
    has_name = bool(link_flags & 0x00000004)
    has_rel_path = bool(link_flags & 0x00000008)
    has_working_dir = bool(link_flags & 0x00000010)
    has_arguments = bool(link_flags & 0x00000020)
    is_unicode = bool(link_flags & 0x00000080)

    cursor = 76
    idlist_bytes = b""
    if has_id_list and cursor + 2 <= len(buf):
        idlist_size = struct.unpack_from("<H", buf, cursor)[0]
        cursor += 2
        idlist_bytes = buf[cursor : min(len(buf), cursor + idlist_size)]
        cursor += idlist_size

    primary_exe = ""
    if has_link_info and cursor + 28 <= len(buf):
        li_start = cursor
        li_size, li_hdr_size, li_flags = struct.unpack_from("<III", buf, li_start)
        if li_size >= 28 and li_start + li_size <= len(buf):
            li_buf = buf[li_start : li_start + li_size]
            if li_flags & 0x00000001:  # VolumeIDAndLocalBasePath
                local_base_off = struct.unpack_from("<I", li_buf, 16)[0]
                common_suffix_off = struct.unpack_from("<I", li_buf, 24)[0]
                full_path = ""
                if li_hdr_size >= 0x24 and len(li_buf) >= 36:
                    u_base_off, u_suffix_off = struct.unpack_from("<II", li_buf, 28)
                    u_base = _read_cstring_utf16le(li_buf, u_base_off)
                    u_suffix = _read_cstring_utf16le(li_buf, u_suffix_off)
                    if u_base:
                        full_path = f"{u_base}\\{u_suffix}" if u_suffix else u_base
                if not full_path:
                    a_base = _read_cstring_ansi(li_buf, local_base_off)
                    a_suffix = _read_cstring_ansi(li_buf, common_suffix_off)
                    if a_base:
                        full_path = f"{a_base}\\{a_suffix}" if a_suffix else a_base
                primary_exe = _clean_strict_exe_basename(full_path)
        if li_size > 0:
            cursor = li_start + li_size

    # Parse StringData sections (Name, RelativePath, WorkingDir, Arguments)
    def _read_counted_string(pos: int) -> tuple[str, int]:
        if pos + 2 > len(buf):
            return "", len(buf)
        char_count = struct.unpack_from("<H", buf, pos)[0]
        pos += 2
        byte_len = char_count * 2 if is_unicode else char_count
        chunk = buf[pos : min(len(buf), pos + byte_len)]
        pos += byte_len
        txt = (
            chunk.decode("utf-16le", errors="ignore")
            if is_unicode
            else chunk.decode("cp1252", errors="ignore")
        )
        return txt.strip(), pos

    rel_path_str = ""
    args_str = ""
    if has_name:
        _, cursor = _read_counted_string(cursor)
    if has_rel_path:
        rel_path_str, cursor = _read_counted_string(cursor)
    if has_working_dir:
        _, cursor = _read_counted_string(cursor)
    if has_arguments:
        args_str, cursor = _read_counted_string(cursor)

    # Handle Squirrel/Discord/Slack shortcuts (`Update.exe --processStart Discord.exe`)
    if args_str:
        m = _PROCESS_START_RE.search(args_str)
        if m:
            arg_exe = _clean_strict_exe_basename(m.group(1) or m.group(2) or m.group(3) or "")
            if arg_exe:
                return arg_exe
        if primary_exe in _SKIP_UPDATER_EXES:
            for m_tok in _EXE_TOKEN_RE.finditer(args_str):
                cand = _clean_strict_exe_basename(m_tok.group(1))
                if cand and cand not in _SKIP_UPDATER_EXES:
                    return cand

    if primary_exe and primary_exe not in _SKIP_UPDATER_EXES:
        return primary_exe

    if rel_path_str:
        rel_exe = _clean_strict_exe_basename(rel_path_str)
        if rel_exe and rel_exe not in _SKIP_UPDATER_EXES:
            return rel_exe

    # Scan IDList and remaining buffer (UTF-16LE and ASCII) for `.exe` filenames
    for region in (idlist_bytes, buf[76:]):
        if not region:
            continue
        for decoded in (
            region.decode("utf-16le", errors="ignore"),
            region.decode("latin-1", errors="ignore"),
        ):
            matches = [
                _clean_strict_exe_basename(m.group(1))
                for m in _EXE_TOKEN_RE.finditer(decoded)
            ]
            valid = [m for m in matches if m and m not in _SKIP_UPDATER_EXES]
            if valid:
                return valid[-1]
            if matches and matches[-1]:
                primary_exe = primary_exe or matches[-1]

    if primary_exe:
        return primary_exe

    # Last-resort fallback: derive clean executable stem from shortcut filename if safe
    if fallback_filename and fallback_filename.lower().endswith(".lnk"):
        stem = Path(fallback_filename).stem.strip()
        cand = _clean_strict_exe_basename(f"{stem}.exe")
        if cand:
            return cand
    return ""


def resolve_lnk_file(path: Path | str) -> str:
    """Read a `.lnk` file on disk and resolve its target lowercase `<name>.exe`."""
    p = Path(path)
    if not p.exists() or not p.is_file():
        return ""
    try:
        raw = p.read_bytes()
    except OSError:
        return ""
    return resolve_lnk_bytes(raw, fallback_filename=p.name)


def normalize_app_name(raw: str) -> str:
    """Normalize a Windows executable name, `.exe` path, or existing `.lnk` shortcut to `<name>.exe`."""
    if not isinstance(raw, str):
        return ""
    cleaned = raw.strip().strip('"').strip("'")
    if not cleaned:
        return ""

    if cleaned.lower().endswith(".lnk"):
        resolved = resolve_lnk_file(cleaned)
        if resolved:
            return resolved
        return ""

    base = ntpath.basename(cleaned)
    base = posixpath.basename(base).strip().lower()
    if not base or base in (".", ".."):
        return ""

    if any(ch in base for ch in ("/", "\\", ":", "*", "?", '"', "<", ">", "|")) or any(
        ord(ch) < 32 for ch in base
    ):
        return ""

    if not base.endswith(".exe"):
        if "." in base and base.rsplit(".", 1)[1] in ("bat", "cmd", "ps1", "msi", "lnk", "url"):
            return ""
        if not base.endswith(".exe"):
            base = f"{base}.exe"

    if not _APP_NAME_RE.match(base):
        return ""
    return base


class ListMode(str, Enum):
    BLOCKLIST = "blocklist"
    WHITELIST = "whitelist"


class TargetType(str, Enum):
    WEBSITE = "website"
    APP = "app"


def normalize_list_items(items: list[str], target_type: TargetType) -> list[str]:
    """Normalize, validate, and deduplicate list items according to `target_type`."""
    seen: set[str] = set()
    normalized: list[str] = []
    for raw in items:
        if not isinstance(raw, str):
            raise ValueError("List items must be strings.")
        stripped = raw.strip()
        if not stripped:
            continue
        if target_type == TargetType.WEBSITE:
            val = normalize_pattern(stripped)
            if not val:
                raise ValueError(f"Invalid website domain pattern: {raw!r}")
        else:
            val = normalize_app_name(stripped)
            if not val:
                raise ValueError(f"Invalid Windows executable name: {raw!r}")
        if val not in seen:
            seen.add(val)
            normalized.append(val)
    return normalized


class RuleListCreate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    name: str = Field(..., min_length=1, max_length=100)
    mode: ListMode
    target_type: TargetType
    items: list[str] = Field(default_factory=list)

    @field_validator("name")
    @classmethod
    def _clean_name(cls, v: str) -> str:
        cleaned = v.strip()
        if not cleaned:
            raise ValueError("List name cannot be blank.")
        return cleaned

    @model_validator(mode="after")
    def _validate_items(self) -> "RuleListCreate":
        self.items = normalize_list_items(self.items, self.target_type)
        return self


class RuleListUpdate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    name: Optional[str] = Field(default=None, min_length=1, max_length=100)
    mode: Optional[ListMode] = None
    target_type: Optional[TargetType] = None
    items: Optional[list[str]] = None

    @field_validator("name")
    @classmethod
    def _clean_name(cls, v: Optional[str]) -> Optional[str]:
        if v is None:
            return None
        cleaned = v.strip()
        if not cleaned:
            raise ValueError("List name cannot be blank.")
        return cleaned


class RuleList(BaseModel):
    id: int
    name: str
    mode: ListMode
    target_type: TargetType
    items: list[str]
    created_at: str
    updated_at: str


class ScheduleCreate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    task_name: str = Field(..., min_length=1, max_length=120)
    days_of_week: list[int] = Field(default_factory=list)
    day_of_week: Optional[int] = Field(default=None, ge=0, le=6)
    start_time: str
    end_time: str
    is_break: bool = False
    list_id: Optional[int] = None
    list_ids: list[int] = Field(default_factory=list)
    color: str = "#3b82f6"
    enabled: bool = True

    @field_validator("task_name")
    @classmethod
    def _clean_task_name(cls, v: str) -> str:
        cleaned = v.strip()
        if not cleaned:
            raise ValueError("Task name cannot be blank.")
        return cleaned

    @field_validator("start_time", "end_time")
    @classmethod
    def _validate_hhmm(cls, v: str) -> str:
        cleaned = v.strip()
        if not _TIME_HHMM_RE.match(cleaned):
            raise ValueError(f"Time must be in 24-hour HH:MM format, got {v!r}")
        return cleaned

    @field_validator("color")
    @classmethod
    def _validate_color(cls, v: str) -> str:
        cleaned = v.strip().lower()
        if not _HEX_COLOR_RE.match(cleaned):
            raise ValueError(f"Color must be a 6-digit hex color like '#3b82f6', got {v!r}")
        return cleaned

    @model_validator(mode="after")
    def _normalize_schedule(self) -> "ScheduleCreate":
        merged_days = list(self.days_of_week)
        if self.day_of_week is not None:
            merged_days.append(self.day_of_week)
        if not merged_days:
            raise ValueError("At least one day_of_week (0=Monday .. 6=Sunday) is required.")
        for d in merged_days:
            if not isinstance(d, int) or not (0 <= d <= 6):
                raise ValueError(f"Invalid day_of_week {d!r}; must be 0 (Mon) through 6 (Sun).")
        self.days_of_week = sorted(set(merged_days))
        self.day_of_week = self.days_of_week[0]

        if self.start_time == self.end_time:
            raise ValueError("start_time and end_time cannot be identical.")

        if self.is_break:
            self.list_ids = []
            self.list_id = None
            if self.color == "#3b82f6":
                self.color = "#10b981"
        else:
            merged_lists: list[int] = []
            if self.list_id is not None:
                merged_lists.append(self.list_id)
            for lid in self.list_ids:
                if lid not in merged_lists:
                    merged_lists.append(lid)
            if not merged_lists:
                raise ValueError("Non-break schedule requires at least one list_id / list_ids.")
            for lid in merged_lists:
                if lid <= 0:
                    raise ValueError("list_id must be a positive integer.")
            self.list_ids = merged_lists
            self.list_id = merged_lists[0]

        return self


class ScheduleUpdate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    task_name: Optional[str] = Field(default=None, min_length=1, max_length=120)
    days_of_week: Optional[list[int]] = None
    day_of_week: Optional[int] = Field(default=None, ge=0, le=6)
    start_time: Optional[str] = None
    end_time: Optional[str] = None
    is_break: Optional[bool] = None
    list_id: Optional[int] = None
    list_ids: Optional[list[int]] = None
    color: Optional[str] = None
    enabled: Optional[bool] = None

    @field_validator("task_name")
    @classmethod
    def _clean_task_name(cls, v: Optional[str]) -> Optional[str]:
        if v is None:
            return None
        cleaned = v.strip()
        if not cleaned:
            raise ValueError("Task name cannot be blank.")
        return cleaned

    @field_validator("start_time", "end_time")
    @classmethod
    def _validate_hhmm(cls, v: Optional[str]) -> Optional[str]:
        if v is None:
            return None
        cleaned = v.strip()
        if not _TIME_HHMM_RE.match(cleaned):
            raise ValueError(f"Time must be in 24-hour HH:MM format, got {v!r}")
        return cleaned

    @field_validator("color")
    @classmethod
    def _validate_color(cls, v: Optional[str]) -> Optional[str]:
        if v is None:
            return None
        cleaned = v.strip().lower()
        if not _HEX_COLOR_RE.match(cleaned):
            raise ValueError(f"Color must be a 6-digit hex color like '#3b82f6', got {v!r}")
        return cleaned


class Schedule(BaseModel):
    id: int
    task_name: str
    days_of_week: list[int]
    start_time: str
    end_time: str
    is_break: bool
    list_id: Optional[int]
    list_ids: list[int]
    color: str = "#3b82f6"
    enabled: bool
    created_at: str


class QuickBlockCreate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    task_name: str = Field(default="Quick Focus Block", min_length=1, max_length=120)
    duration_minutes: Optional[float] = Field(default=None, gt=0)
    duration_seconds: Optional[int] = Field(default=None, gt=0)
    list_id: Optional[int] = None
    list_ids: list[int] = Field(default_factory=list)

    @field_validator("task_name")
    @classmethod
    def _clean_task(cls, v: str) -> str:
        cleaned = v.strip()
        if not cleaned:
            raise ValueError("task_name cannot be blank.")
        return cleaned

    @model_validator(mode="after")
    def _normalize_quick_block(self) -> "QuickBlockCreate":
        if self.duration_seconds is None and self.duration_minutes is None:
            raise ValueError("Provide either duration_minutes or duration_seconds.")
        if self.duration_seconds is None and self.duration_minutes is not None:
            self.duration_seconds = max(1, int(round(self.duration_minutes * 60)))

        assert self.duration_seconds is not None
        max_seconds = 30 * 24 * 3600
        if not (1 <= self.duration_seconds <= max_seconds):
            raise ValueError(f"duration_seconds must be between 1 and {max_seconds}.")

        merged_lists: list[int] = []
        if self.list_id is not None:
            merged_lists.append(self.list_id)
        for lid in self.list_ids:
            if lid not in merged_lists:
                merged_lists.append(lid)
        if not merged_lists:
            raise ValueError("Quick block requires at least one list_id / list_ids.")
        for lid in merged_lists:
            if lid <= 0:
                raise ValueError("list_id must be a positive integer.")
        self.list_ids = merged_lists
        self.list_id = merged_lists[0]
        return self


class QuickBlockExtend(BaseModel):
    model_config = ConfigDict(extra="forbid")

    extra_minutes: Optional[float] = Field(default=None, gt=0)
    extra_seconds: Optional[int] = Field(default=None, gt=0)

    @model_validator(mode="after")
    def _normalize_extension(self) -> "QuickBlockExtend":
        if self.extra_seconds is None and self.extra_minutes is None:
            raise ValueError("Provide either extra_minutes or extra_seconds.")
        if self.extra_seconds is None and self.extra_minutes is not None:
            self.extra_seconds = max(1, int(round(self.extra_minutes * 60)))
        assert self.extra_seconds is not None
        if self.extra_seconds <= 0 or self.extra_seconds > 30 * 24 * 3600:
            raise ValueError("Extension must be between 1 second and 30 days.")
        return self


class QuickBlock(BaseModel):
    id: int
    task_name: str
    list_id: Optional[int]
    list_ids: list[int]
    duration_seconds: int
    started_at_utc: str
    ends_at_utc: str
    elapsed_seconds: float
    remaining_seconds: float = 0.0
    active: bool


class AppSettings(BaseModel):
    strict_mode: bool = True
    autostart_enabled: bool = False
    wallpaper_enabled: bool = True
    wallpaper_theme: str = "custom_image"
    wallpaper_custom_image: Optional[str] = None
    wallpaper_glass_opacity: float = 0.78
    wallpaper_panel_position: Literal["right_panel", "top_right"] = "right_panel"
    alerts_enabled: bool = True


class AppSettingsUpdate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    strict_mode: Optional[bool] = None
    autostart_enabled: Optional[bool] = None
    wallpaper_enabled: Optional[bool] = None
    wallpaper_theme: Optional[str] = None
    wallpaper_custom_image: Optional[str] = None
    wallpaper_glass_opacity: Optional[float] = Field(default=None, ge=0.25, le=0.98)
    wallpaper_panel_position: Optional[Literal["right_panel", "top_right"]] = None
    alerts_enabled: Optional[bool] = None

    @field_validator("wallpaper_theme")
    @classmethod
    def _check_theme(cls, v: Optional[str]) -> Optional[str]:
        if v is None:
            return None
        cleaned = v.strip().lower()
        if cleaned not in ALLOWED_WALLPAPER_THEMES:
            raise ValueError(
                f"wallpaper_theme must be one of {sorted(ALLOWED_WALLPAPER_THEMES)}"
            )
        return cleaned


class NotificationTestRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    kind: Literal["focus", "break"] = "focus"


class BlockedEntry(BaseModel):
    timestamp_utc: str
    target_type: TargetType
    target: str
    reason: str
    active_task: str


class RunningAppInfo(BaseModel):
    name: str
    exe_path: str
    pids: list[int]
    is_protected: bool


class ActiveRuleSummary(BaseModel):
    source_type: Literal["schedule", "quick_block"]
    source_id: int
    task_name: str
    list_id: int
    list_name: str
    mode: ListMode
    target_type: TargetType
    item_count: int
    remaining_seconds: Optional[float] = None


class LiveStatus(BaseModel):
    strict_mode: bool = True
    dev_mode: bool = False
    is_locked: bool
    locked_until_local: Optional[str] = None
    blocking_active: bool
    web_blocking_active: bool
    app_blocking_active: bool
    proxy_enabled: bool
    proxy_address: str
    current_tasks: list[str]
    active_break: Optional[str] = None
    remaining_seconds: Optional[float] = None
    active_rules: list[ActiveRuleSummary]
    active_quick_blocks: list[QuickBlock]
    active_schedule_ids: list[int]
    wallpaper_enabled: bool = True
    autostart_enabled: bool = False
    alerts_enabled: bool = True
