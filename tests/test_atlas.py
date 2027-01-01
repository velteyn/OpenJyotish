import json

from jhora.io.atlas import AtlasReader, StaticAtlasReader, open_default_atlas


def test_static_atlas_reader_loads_sample_cities(tmp_path):
    data_dir = tmp_path / "data"
    data_dir.mkdir()
    sample_path = data_dir / "jhd_samples.json"
    sample_path.write_text(json.dumps([
        {
            "city": "Delhi",
            "latitude": 28.4,
            "longitude": -77.13,
            "tz_offset": -5.3,
        },
        {
            "city": "Unknown",
            "latitude": 0.0,
            "longitude": 0.0,
            "tz_offset": 0.0,
        },
        {
            "city": "Delhi",
            "latitude": 28.4,
            "longitude": -77.13,
            "tz_offset": -5.3,
        },
    ]), encoding="utf-8")

    atlas = StaticAtlasReader.from_jhd_samples(sample_path)

    results = atlas.search("del")
    assert len(results) == 1
    assert results[0].name == "Delhi"


def test_open_default_atlas_falls_back_to_sample_data(tmp_path):
    data_dir = tmp_path / "data"
    data_dir.mkdir()
    sample_path = data_dir / "jhd_samples.json"
    sample_path.write_text(json.dumps([
        {
            "city": "Pondicherry",
            "latitude": 9.5,
            "longitude": -78.15,
            "tz_offset": -5.3,
        },
    ]), encoding="utf-8")

    atlas = open_default_atlas(tmp_path)

    assert isinstance(atlas, StaticAtlasReader)
    assert atlas.search("pondi")[0].name == "Pondicherry"
    assert not isinstance(atlas, AtlasReader)


# --- State / country in search results ------------------------------------

import sqlite3
import shutil
from pathlib import Path

from jhora.io.atlas import AtlasCity

REPO = Path(__file__).resolve().parents[1]


def test_display_name_includes_state_and_country():
    city = AtlasCity("Springfield", 39.8, -89.6, -5.0, country="US",
                     state="Illinois", country_name="United States")
    assert city.region == "Illinois, United States"
    assert city.display_name == "Springfield, Illinois, United States"


def test_display_name_falls_back_to_country_code():
    city = AtlasCity("Delhi", 28.6, 77.2, 5.5, country="IN")
    assert city.display_name == "Delhi, IN"
    assert AtlasCity("X", 0, 0, 0).display_name == "X"


def test_search_returns_state_and_country():
    from jhora.core.database import get_db
    from tests.conftest import seed_cities
    conn = get_db()
    seed_cities(conn)
    conn.execute("INSERT INTO cities_fts(cities_fts) VALUES('rebuild')")
    conn.commit()
    results = AtlasReader().search("Springfield", max_results=20)
    regions = {c.region for c in results}
    assert "Illinois, United States" in regions
    assert "Missouri, United States" in regions
    hyd = {c.region for c in AtlasReader().search("Hyderabad")}
    assert {"Telangana, India", "Sindh, Pakistan"} <= hyd


def test_seed_has_regions_and_schema_v3():
    con = sqlite3.connect(f"file:{REPO / 'data' / 'jhora.seed.db'}?mode=ro",
                          uri=True)
    try:
        assert con.execute("SELECT version FROM schema_version"
                           ).fetchone()[0] == 3
        missing = con.execute("SELECT COUNT(*) FROM cities "
                              "WHERE country_name = ''").fetchone()[0]
        assert missing == 0
        row = con.execute("SELECT admin1, country_name FROM cities "
                          "WHERE name = 'Chennai'").fetchone()
        assert row == ("Tamil Nadu", "India")
    finally:
        con.close()


def _v2_db(path: Path):
    """An existing pre-v3 working copy: cities without region columns."""
    con = sqlite3.connect(path)
    con.executescript("""
        CREATE TABLE schema_version (version INTEGER);
        INSERT INTO schema_version VALUES (2);
        CREATE TABLE cities (id INTEGER PRIMARY KEY, name TEXT NOT NULL,
            ascii_name TEXT NOT NULL, country TEXT NOT NULL,
            latitude REAL NOT NULL, longitude REAL NOT NULL,
            tz_offset REAL NOT NULL);
        CREATE TABLE knowledge_texts (id INTEGER PRIMARY KEY,
            source_name TEXT, content TEXT, char_count INTEGER,
            content_hash TEXT);
    """)
    seed = sqlite3.connect(REPO / "data" / "jhora.seed.db")
    rows = seed.execute("SELECT id, name, ascii_name, country, latitude, "
                        "longitude, tz_offset FROM cities "
                        "WHERE name IN ('Chennai', 'Portland')").fetchall()
    seed.close()
    con.executemany("INSERT INTO cities VALUES (?,?,?,?,?,?,?)", rows)
    con.commit()
    con.close()


def test_migration_backfills_regions_from_seed(tmp_path):
    from jhora.core import database as db
    _v2_db(tmp_path / "jhora.db")
    shutil.copy(REPO / "data" / "jhora.seed.db", tmp_path / "jhora.seed.db")
    db.set_db_path(tmp_path / "jhora.db")
    conn = db.get_db()
    assert conn.execute("SELECT version FROM schema_version"
                        ).fetchone()[0] == 3
    got = dict(conn.execute(
        "SELECT admin1, country_name FROM cities WHERE name = 'Chennai'"
    ).fetchall())
    assert got == {"Tamil Nadu": "India"}
    oregon = conn.execute("SELECT COUNT(*) FROM cities WHERE name = "
                          "'Portland' AND admin1 = 'Oregon'").fetchone()[0]
    assert oregon == 1


def test_migration_without_seed_adds_empty_columns(tmp_path):
    from jhora.core import database as db
    _v2_db(tmp_path / "jhora.db")
    db.set_db_path(tmp_path / "jhora.db")
    conn = db.get_db()
    row = conn.execute("SELECT admin1, country_name FROM cities "
                       "WHERE name = 'Chennai'").fetchone()
    assert tuple(row) == ("", "")
    city = AtlasReader._city(conn.execute(
        "SELECT * FROM cities WHERE name = 'Chennai'").fetchone())
    assert city.display_name == "Chennai, IN"


def test_build_atlas_region_names(tmp_path):
    import importlib.util
    spec = importlib.util.spec_from_file_location(
        "build_atlas", REPO / "build_atlas.py")
    ba = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(ba)
    (tmp_path / "admin1.txt").write_text(
        "US.IL\tIllinois\tIllinois\t4896861\n", encoding="utf-8")
    (tmp_path / "country.txt").write_text(
        "#ISO\tISO3\tISO-Numeric\tfips\tCountry\n"
        "US\tUSA\t840\tUS\tUnited States\n", encoding="utf-8")
    admin1 = ba.load_admin1(tmp_path / "admin1.txt")
    countries = ba.load_countries(tmp_path / "country.txt")
    row = [""] * 19
    row[8], row[10] = "US", "IL"
    assert ba.region_names(row, admin1, countries) == (
        "Illinois", "United States")
    row[10] = ""
    assert ba.region_names(row, admin1, countries) == ("", "United States")
