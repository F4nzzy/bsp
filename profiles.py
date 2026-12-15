"""Company profiles, saved in a small SQLite database (profiles.db). SQLite comes with Python: nothing to install."""
import sqlite3
from contextlib import closing
from pathlib import Path

DB = Path(__file__).parent / "profiles.db"
FIELDS = ["name", "siren", "sector", "country", "employees", "website", "software",  # name is the key
          "description", "locations", "summary"]  # extended profile: what it does, where it is, a short summary (profile agent)


def connect():
    db = sqlite3.connect(DB)
    db.row_factory = sqlite3.Row
    db.execute("CREATE TABLE IF NOT EXISTS profiles (name TEXT PRIMARY KEY)")
    have = {row[1] for row in db.execute("PRAGMA table_info(profiles)")}
    for f in FIELDS:  # add columns for fields added later, so an old database keeps working
        if f not in have:
            db.execute(f"ALTER TABLE profiles ADD COLUMN {f} TEXT DEFAULT ''")
    return db


def all_profiles():
    with closing(connect()) as db:
        return [dict(row) for row in db.execute("SELECT * FROM profiles ORDER BY name")]


def get(name=""):  # one profile by name; without a name, the first one (None if there is none)
    with closing(connect()) as db:
        row = (db.execute("SELECT * FROM profiles WHERE name = ?", (name,)) if name
               else db.execute("SELECT * FROM profiles ORDER BY name")).fetchone()
    return dict(row) if row else None


def save(profile):  # add or update (by name)
    p = {f: str(profile.get(f) or "").strip() for f in FIELDS}
    if not p["name"]:
        raise ValueError("A profile needs a company name")
    with closing(connect()) as db, db:
        db.execute(f"INSERT OR REPLACE INTO profiles ({', '.join(FIELDS)}) VALUES ({', '.join('?' * len(FIELDS))})",
                   [p[f] for f in FIELDS])
    return p


def delete(name):
    with closing(connect()) as db, db:
        db.execute("DELETE FROM profiles WHERE name = ?", (name,))
