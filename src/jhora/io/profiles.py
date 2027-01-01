"""Birth profiles — named people with their birth data.

A profile is a row in the existing ``charts`` table (so charts saved
earlier via File → Save to Database appear as profiles too), plus the
form fields needed to restore it exactly: sex, the timezone text as typed,
and the lunar-node mode.

Storage conventions match ``save_chart_to_db`` / JHD: ``tz_offset`` is
east-positive hours (India = +5.5) and ``longitude`` is stored west-positive
(the negated east-positive form value). ``Profile`` itself always uses the
form's conventions: east-positive longitude and the timezone string.
"""

from dataclasses import dataclass
from datetime import datetime
from typing import List, Optional

from jhora.core.database import get_db


@dataclass
class Profile:
    name: str
    year: int
    month: int
    day: int
    hour: int = 0
    minute: int = 0
    second: int = 0
    tz: str = ""  # as typed: "+0530", "-05:00", "Asia/Kolkata", ...
    latitude: float = 0.0
    longitude: float = 0.0  # east-positive, as in the form
    city: str = ""
    sex: str = ""  # "Male" | "Female" | ""
    ayanamsa: str = "lahiri"
    nodes: str = "mean"
    id: Optional[int] = None

    @property
    def time_hours(self) -> float:
        return self.hour + self.minute / 60.0 + self.second / 3600.0


def format_tz_offset(east_hours: float) -> str:
    """East-positive hours → unambiguous '+HHMM' / '-HHMM' (e.g. '-0500').

    Signed decimals like '-5.0' are read as JHD west-positive by the
    timezone parser, so legacy rows are restored in HHMM form instead.
    """
    sign = "+" if east_hours >= 0 else "-"
    total = int(round(abs(east_hours) * 60))
    return f"{sign}{total // 60:02d}{total % 60:02d}"


def _east_offset(tz: str, p: Profile) -> float:
    from jhora.charts.chart import ChartBuilder
    # _parse_tz is west-positive; the date resolves historical DST.
    ref = datetime(p.year, p.month, p.day, p.hour, p.minute)
    return -ChartBuilder._parse_tz(tz, ref)


def _from_row(row) -> Profile:
    keys = row.keys()
    total = int(round(float(row["time_hours"]) * 3600))
    total = min(max(total, 0), 24 * 3600 - 1)
    tz = (row["tz"] if "tz" in keys else "") or \
        format_tz_offset(float(row["tz_offset"]))
    return Profile(
        id=row["id"],
        name=row["name"],
        year=row["year"], month=row["month"], day=row["day"],
        hour=total // 3600, minute=(total % 3600) // 60, second=total % 60,
        tz=tz,
        latitude=float(row["latitude"]),
        longitude=-float(row["longitude"]),
        city=row["city"] or "",
        sex=(row["sex"] if "sex" in keys else "") or "",
        ayanamsa=row["ayanamsa"] or "lahiri",
        nodes=(row["nodes"] if "nodes" in keys else "") or "mean",
    )


def list_profiles() -> List[Profile]:
    """All profiles, alphabetical by name (case-insensitive)."""
    rows = get_db().execute(
        "SELECT * FROM charts ORDER BY name COLLATE NOCASE, id").fetchall()
    return [_from_row(r) for r in rows]


def get_profile(profile_id: int) -> Optional[Profile]:
    row = get_db().execute("SELECT * FROM charts WHERE id = ?",
                           (profile_id,)).fetchone()
    return _from_row(row) if row else None


def find_profile(name: str) -> Optional[Profile]:
    """The profile with this name (case-insensitive; newest if duplicated)."""
    name = (name or "").strip()
    if not name:
        return None
    row = get_db().execute(
        "SELECT * FROM charts WHERE name = ? COLLATE NOCASE "
        "ORDER BY id DESC LIMIT 1", (name,)).fetchone()
    return _from_row(row) if row else None


def save_profile(p: Profile) -> int:
    """Insert (``p.id`` None) or update the profile; returns its id."""
    name = (p.name or "").strip()
    if not name:
        raise ValueError("A profile needs a name.")
    values = dict(
        name=name, day=p.day, month=p.month, year=p.year,
        time_hours=p.time_hours, tz_offset=_east_offset(p.tz, p),
        latitude=p.latitude, longitude=-p.longitude,
        ayanamsa=p.ayanamsa or "lahiri", city=p.city or "",
        sex=p.sex or "", tz=p.tz or "", nodes=p.nodes or "mean",
    )
    db = get_db()
    if p.id is None:
        cols = ", ".join(values)
        marks = ", ".join("?" for _ in values)
        cur = db.execute(f"INSERT INTO charts ({cols}) VALUES ({marks})",
                         tuple(values.values()))
        profile_id = int(cur.lastrowid or 0)
    else:
        profile_id = int(p.id)
        sets = ", ".join(f"{k} = ?" for k in values)
        cur = db.execute(f"UPDATE charts SET {sets} WHERE id = ?",
                         (*values.values(), profile_id))
        if cur.rowcount == 0:
            raise KeyError(f"Profile {profile_id} no longer exists.")
        # Stored planet positions belong to the old birth data.
        db.execute("DELETE FROM chart_planets WHERE chart_id = ?",
                   (profile_id,))
    db.commit()
    p.id, p.name = profile_id, name
    return profile_id


def delete_profile(profile_id: int) -> None:
    db = get_db()
    db.execute("DELETE FROM chart_planets WHERE chart_id = ?", (profile_id,))
    db.execute("DELETE FROM charts WHERE id = ?", (profile_id,))
    db.commit()
