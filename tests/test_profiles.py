"""Birth profiles: storage (jhora.io.profiles) and the GUI controls.

Profiles are rows of the existing charts table; every test runs on the
throwaway per-test database from conftest.
"""

import os
import sqlite3
import sys

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import pytest

from jhora.charts.chart import ChartBuilder
from jhora.io import profiles as ps
from jhora.io.profiles import Profile


def _ravi(**kw):
    base = dict(name="Ravi", year=1970, month=4, day=4, hour=17, minute=48,
                second=20, tz="+0530", latitude=13.0827, longitude=80.2707,
                city="Chennai", sex="Male", ayanamsa="lahiri", nodes="mean")
    base.update(kw)
    return Profile(**base)


# ── Storage ────────────────────────────────────────────────────────────

class TestStorage:
    def test_round_trip_keeps_every_form_field(self):
        pid = ps.save_profile(_ravi(sex="Female", nodes="true",
                                    ayanamsa="raman"))
        got = ps.get_profile(pid)
        assert got == _ravi(id=pid, sex="Female", nodes="true",
                            ayanamsa="raman")

    def test_storage_uses_chart_table_conventions(self):
        """tz_offset east-positive, longitude west-positive (JHD style)."""
        from jhora.core.database import get_db
        pid = ps.save_profile(_ravi(name="Portland", tz="-0700",
                                    latitude=45.52, longitude=-122.68))
        row = get_db().execute("SELECT * FROM charts WHERE id = ?",
                               (pid,)).fetchone()
        assert row["tz_offset"] == pytest.approx(-7.0)
        assert row["longitude"] == pytest.approx(122.68)
        assert ps.get_profile(pid).longitude == pytest.approx(-122.68)

    def test_iana_tz_kept_verbatim_and_dst_resolved(self):
        from jhora.core.database import get_db
        pid = ps.save_profile(_ravi(name="NY", tz="America/New_York",
                                    month=7, latitude=40.71,
                                    longitude=-74.0))
        assert ps.get_profile(pid).tz == "America/New_York"
        off = get_db().execute("SELECT tz_offset FROM charts WHERE id = ?",
                               (pid,)).fetchone()[0]
        assert off == pytest.approx(-4.0)  # EDT on the birth date

    def test_update_in_place(self):
        p = _ravi()
        pid = ps.save_profile(p)
        p.hour, p.city = 6, "Madras"
        assert ps.save_profile(p) == pid
        assert ps.get_profile(pid).hour == 6
        assert len(ps.list_profiles()) == 1

    def test_update_of_deleted_profile_raises(self):
        p = _ravi()
        ps.save_profile(p)
        ps.delete_profile(p.id)
        with pytest.raises(KeyError):
            ps.save_profile(p)

    def test_name_required(self):
        with pytest.raises(ValueError):
            ps.save_profile(_ravi(name="  "))

    def test_find_is_case_insensitive(self):
        pid = ps.save_profile(_ravi())
        assert ps.find_profile("  ravi ").id == pid
        assert ps.find_profile("Someone") is None
        assert ps.find_profile("") is None

    def test_list_sorted_by_name(self):
        for n in ("zoe", "Amit", "meera"):
            ps.save_profile(_ravi(name=n))
        assert [p.name for p in ps.list_profiles()] == ["Amit", "meera",
                                                        "zoe"]

    def test_delete(self):
        from jhora.core.database import get_db
        pid = ps.save_profile(_ravi())
        get_db().execute("INSERT INTO chart_planets (chart_id, graha, "
                         "longitude) VALUES (?, 0, 1.0)", (pid,))
        ps.delete_profile(pid)
        assert ps.get_profile(pid) is None
        assert get_db().execute("SELECT COUNT(*) FROM chart_planets"
                                ).fetchone()[0] == 0


class TestLegacyCharts:
    """Charts saved before profiles (File → Save to Database)."""

    def _legacy(self, tz_offset, longitude):
        from jhora.io.jhd_parser import save_chart_to_db
        return save_chart_to_db(
            name="Old chart", day=1, month=1, year=1990,
            time_hours=10.5 + 7 / 3600, tz_offset=tz_offset,
            latitude=40.0, longitude=longitude, city="Somewhere")

    @pytest.mark.parametrize("east, text", [(5.5, "+0530"), (-5.0, "-0500"),
                                            (0.0, "+0000"),
                                            (5.75, "+0545"),
                                            (-3.5, "-0330")])
    def test_tz_rebuilt_unambiguously(self, east, text):
        assert ps.format_tz_offset(east) == text
        # What the form shows must parse back to the same UTC offset.
        assert -ChartBuilder._parse_tz(text) == pytest.approx(east)

    def test_legacy_row_loads_as_profile(self):
        pid = self._legacy(tz_offset=-5.0, longitude=74.0)
        p = ps.get_profile(pid)
        assert p.tz == "-0500"
        assert p.longitude == pytest.approx(-74.0)
        assert (p.hour, p.minute, p.second) == (10, 30, 7)
        assert p.sex == "" and p.nodes == "mean"


def test_columns_added_to_existing_charts_table(tmp_path):
    """An older DB (charts without profile columns) gains them on open."""
    from jhora.core import database as db
    path = tmp_path / "old.db"
    con = sqlite3.connect(path)
    con.executescript("""
        CREATE TABLE schema_version (version INTEGER);
        INSERT INTO schema_version VALUES (2);
        CREATE TABLE charts (id INTEGER PRIMARY KEY AUTOINCREMENT,
            name TEXT NOT NULL, notes TEXT DEFAULT '',
            created_at TEXT NOT NULL DEFAULT (datetime('now')),
            day INTEGER NOT NULL, month INTEGER NOT NULL,
            year INTEGER NOT NULL, time_hours REAL NOT NULL,
            tz_offset REAL NOT NULL, latitude REAL NOT NULL,
            longitude REAL NOT NULL, ayanamsa TEXT DEFAULT 'lahiri',
            city TEXT DEFAULT '', country TEXT DEFAULT '');
        INSERT INTO charts (name, day, month, year, time_hours, tz_offset,
                            latitude, longitude)
        VALUES ('Kept', 1, 2, 1980, 12.0, 1.0, 45.0, -11.0);
    """)
    con.commit()
    con.close()
    db.set_db_path(path)
    cols = {r[1] for r in db.get_db().execute("PRAGMA table_info(charts)")}
    assert {"sex", "tz", "nodes"} <= cols
    assert [p.name for p in ps.list_profiles()] == ["Kept"]


# ── GUI ─────────────────────────────────────────────────────────────────

@pytest.fixture
def window():
    from PyQt6.QtWidgets import QApplication
    app = QApplication.instance() or QApplication(sys.argv)
    from jhora.ui.main_window import MainWindow
    w = MainWindow()
    yield w
    w.close()
    w.deleteLater()
    app.processEvents()


@pytest.fixture
def auto_yes(monkeypatch):
    from PyQt6.QtWidgets import QMessageBox
    asked = []

    def _yes(*a, **k):
        asked.append(a[2] if len(a) > 2 else "")
        return QMessageBox.StandardButton.Yes
    monkeypatch.setattr(QMessageBox, "question", _yes)
    return asked


def _fill(w, name="Ravi"):
    from PyQt6.QtCore import QDate, QTime
    w.name_input.setText(name)
    w.date_input.setDate(QDate(1970, 4, 4))
    w.time_input.setTime(QTime(17, 48, 20))
    w.tz_input.setText("+0530")
    w.lat_input.setText("13.0827")
    w.lon_input.setText("80.2707")
    w.city_input.blockSignals(True)
    w.city_input.setText("Chennai")
    w.city_input.blockSignals(False)
    w.sex_female.setChecked(True)


def _names(w):
    return [w.profile_list.item(i).text()
            for i in range(w.profile_list.count())]


class TestGui:
    def test_starts_empty(self, window):
        assert window.profile_list.count() == 0
        assert not window.profile_empty.isHidden()
        assert window.profile_delete_btn.isHidden()

    def test_save_adds_to_sidebar_and_shows_delete(self, window):
        _fill(window)
        window.profile_save_btn.click()
        assert _names(window) == ["Ravi"]
        assert window.profile_empty.isHidden()
        assert not window.profile_delete_btn.isHidden()
        assert window.profile_list.currentItem().text() == "Ravi"

    def test_delete_button_tracks_name(self, window):
        _fill(window)
        window.profile_save_btn.click()
        window.name_input.setText("Someone new")
        assert window.profile_delete_btn.isHidden()
        window.name_input.setText("ravi")
        assert not window.profile_delete_btn.isHidden()

    def test_resave_same_name_updates(self, window, auto_yes):
        from PyQt6.QtCore import QTime
        _fill(window)
        window.profile_save_btn.click()
        window.time_input.setTime(QTime(6, 0, 0))
        window.profile_save_btn.click()
        assert _names(window) == ["Ravi"]
        assert auto_yes == []  # updating the loaded profile: no prompt
        assert ps.find_profile("Ravi").hour == 6

    def test_new_name_creates_second_profile(self, window):
        _fill(window)
        window.profile_save_btn.click()
        window.name_input.setText("Asha")
        window.profile_save_btn.click()
        assert _names(window) == ["Asha", "Ravi"]

    def test_overwriting_other_profile_asks(self, window, auto_yes):
        _fill(window, "Ravi")
        window.profile_save_btn.click()
        _fill(window, "Asha")
        window.profile_save_btn.click()
        window.name_input.setText("Ravi")  # current profile is Asha
        window.profile_save_btn.click()
        assert len(auto_yes) == 1
        assert _names(window) == ["Asha", "Ravi"]

    def test_click_loads_and_calculates(self, window):
        _fill(window, "Ravi")
        window.profile_save_btn.click()
        window._set_example_data()
        window.name_input.clear()
        window.chart_data = None
        window._on_profile_selected(window.profile_list.item(0))
        assert window.name_input.text() == "Ravi"
        assert window.time_input.time().second() == 20
        assert window.tz_input.text() == "+0530"
        assert window.lon_input.text() == "80.2707"
        assert window.sex_female.isChecked()
        assert window.city_input.text() == "Chennai"
        assert window.city_results.isHidden()
        assert window.chart_data is not None
        assert "Ravi" in window.windowTitle()
        assert window.profile_list.currentItem().text() == "Ravi"

    def test_loading_profile_keeps_current_page(self, window):
        _fill(window, "Ravi")
        window.profile_save_btn.click()
        window.nav_list.setCurrentRow(4)  # Dasas
        window._on_profile_selected(window.profile_list.item(0))
        assert window.nav_list.currentRow() == 4
        assert window.chart_data is not None

    def test_calculate_button_still_lands_on_chart(self, window):
        _fill(window)
        window.nav_list.setCurrentRow(0)
        window.calc_btn.click()
        assert window.nav_list.currentRow() == 2

    def test_delete_removes_from_sidebar(self, window, auto_yes):
        _fill(window)
        window.profile_save_btn.click()
        window.profile_delete_btn.click()
        assert len(auto_yes) == 1
        assert window.profile_list.count() == 0
        assert window.profile_delete_btn.isHidden()
        assert ps.find_profile("Ravi") is None

    def test_save_without_name_prompts(self, window, monkeypatch):
        from PyQt6.QtWidgets import QInputDialog
        monkeypatch.setattr(QInputDialog, "getText",
                            lambda *a, **k: ("Prompted", True))
        _fill(window, "")
        window.profile_save_btn.click()
        assert window.name_input.text() == "Prompted"
        assert _names(window) == ["Prompted"]

    def test_missing_fields_warn_instead_of_saving(self, window,
                                                   monkeypatch):
        from PyQt6.QtWidgets import QMessageBox
        warned = []
        monkeypatch.setattr(QMessageBox, "warning",
                            lambda *a, **k: warned.append(a))
        _fill(window)
        window.lat_input.clear()
        window.profile_save_btn.click()
        assert warned and window.profile_list.count() == 0

    def test_nav_fits_without_scrolling(self, window):
        window.resize(1200, 800)
        window.show()
        assert window.nav_list.verticalScrollBar().maximum() == 0
