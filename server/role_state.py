import sqlite3
from datetime import UTC, datetime
from typing import Annotated, Literal
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from pydantic import BaseModel, StringConstraints, field_validator, model_validator

DEFAULT_MOOD = "calm"
MOOD_SECONDS = 2 * 60 * 60
MOOD_TONE = {"calm": "平静", "happy": "愉快", "quiet": "安静", "tired": "疲倦"}
DEFAULT_REST = (23 * 60, 7 * 60)
Mood = Literal["calm", "happy", "quiet", "tired"]
ClockText = Annotated[str, StringConstraints(pattern=r"^(?:[01][0-9]|2[0-3]):[0-5][0-9]$")]


class RoleSettings(BaseModel):
    mood: Mood
    timezone: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=100)]
    rest_start: ClockText | None
    rest_end: ClockText | None

    @field_validator("timezone")
    @classmethod
    def valid_timezone(cls, value: str) -> str:
        try:
            ZoneInfo(value)
        except (ZoneInfoNotFoundError, ValueError) as exc:
            raise ValueError("请输入有效的 IANA 时区，例如 Asia/Shanghai") from exc
        return value

    @model_validator(mode="after")
    def valid_rest_interval(self):
        if (self.rest_start is None) != (self.rest_end is None):
            raise ValueError("休息开始与结束时间须一同填写或留空")
        if self.rest_start is not None and self.rest_start == self.rest_end:
            raise ValueError("休息开始与结束时间须不同")
        return self


def minute_value(value: str) -> int:
    hours, minutes = value.split(":")
    return int(hours) * 60 + int(minutes)


def clock_text(value: int | None) -> str | None:
    return None if value is None else f"{value // 60:02d}:{value % 60:02d}"


def local_datetime(timezone: str, moment: datetime) -> datetime:
    return moment.astimezone(ZoneInfo(timezone))


def in_rest_hours(now: int, start: int | None, end: int | None) -> bool:
    if start is None or end is None:
        return False
    if start < end:
        return start <= now < end
    return start <= now or now < end


def utc_now() -> datetime:
    return datetime.now(UTC)


def read_role_state(conn: sqlite3.Connection, user_id: int, *, moment: datetime | None = None) -> dict:
    row = conn.execute(
        """SELECT u.timezone, r.mood, r.mood_until, r.rest_start, r.rest_end, r.revision
           FROM users u LEFT JOIN role_state r ON r.user_id = u.id WHERE u.id = ?""",
        (user_id,),
    ).fetchone()
    start, end = (row["rest_start"], row["rest_end"]) if row["revision"] is not None else DEFAULT_REST
    observed = moment if moment is not None else utc_now()
    local = local_datetime(row["timezone"], observed)
    until = row["mood_until"]
    active = until is not None and observed.timestamp() < until
    return {
        "mood": row["mood"] if active else DEFAULT_MOOD,
        "mood_until": until if active else None,
        "timezone": row["timezone"],
        "rest_start": clock_text(start),
        "rest_end": clock_text(end),
        "resting": in_rest_hours(local.hour * 60 + local.minute, start, end),
        "local_date": local.date().isoformat(),
        "local_time": local.strftime("%H:%M"),
        "revision": row["revision"] or 0,
        "observed_at": int(observed.timestamp() * 1000),
    }


def dialogue_state(conn: sqlite3.Connection, conversation_id: int, *, moment: datetime | None = None) -> str:
    user = conn.execute("SELECT user_id FROM conversations WHERE id=?", (conversation_id,)).fetchone()
    if user is None:
        return ""
    state = read_role_state(conn, user[0], moment=moment)
    return (f"\n\n当地时间 {state['local_date']} {state['local_time']}（{state['timezone']}），"
            f"{'休息中' if state['resting'] else '活动中'}。语气{MOOD_TONE[state['mood']]}，照常完整回答。")


def save_role_state(conn: sqlite3.Connection, user_id: int, settings: RoleSettings, *, moment: datetime | None = None) -> None:
    start = minute_value(settings.rest_start) if settings.rest_start is not None else None
    end = minute_value(settings.rest_end) if settings.rest_end is not None else None
    until = int((moment or utc_now()).timestamp()) + MOOD_SECONDS if settings.mood != DEFAULT_MOOD else None
    conn.execute(
        """INSERT INTO role_state(user_id, mood, rest_start, rest_end, revision, mood_until) VALUES (?, ?, ?, ?, 1, ?)
           ON CONFLICT(user_id) DO UPDATE SET mood = excluded.mood, rest_start = excluded.rest_start,
               rest_end = excluded.rest_end, revision = role_state.revision + 1, mood_until=excluded.mood_until""",
        (user_id, settings.mood, start, end, until),
    )
    conn.execute("UPDATE users SET timezone = ? WHERE id = ?", (settings.timezone, user_id))
