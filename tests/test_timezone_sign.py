"""Western-hemisphere timezones filled into the form keep their sign.

``ChartBuilder._parse_tz`` reads a signed decimal ('+5.0' or '-5.0') as
UTC+5 either way (JHD west-positive convention), so the GUI used to turn
every offset it filled in (city search, Now, Browse Charts) into UTC+, and
muhurta took abs() of the parsed offset. .jhd import is deliberately not
covered: shipped JHD samples are west-positive while the app's own JHD
export is east-positive, which needs its own decision. ``ChartBuilder.format_tz`` writes '+HHMM'/'-HHMM' instead.
"""

import os
import sys
import time
from datetime import datetime

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import pytest

from jhora.charts.chart import ChartBuilder


def _east(tz_text, ref=None):
    """What the engine will use: east-positive hours."""
    return -ChartBuilder._parse_tz(tz_text, ref)


# ── format_tz ────────────────────────────────────────────────────────────

@pytest.mark.parametrize("east, text", [
    (5.5, "+0530"), (-5.0, "-0500"), (-7.0, "-0700"), (0.0, "+0000"),
    (5.75, "+0545"), (-3.5, "-0330"), (-9.5, "-0930"), (14.0, "+1400"),
    (12.75, "+1245"), (-0.0, "+0000"),
])
def test_format_tz(east, text):
    assert ChartBuilder.format_tz(east) == text


@pytest.mark.parametrize("east", [
    5.5, -5.0, -7.0, -10.0, -3.5, 5.75, 0.0, 9.0, -12.0, 14.0,
    # local mean time offsets with fractional minutes (e.g. old .jhd charts)
    -4.392667, 5.53, 4.6544, -0.0833, 5.99999,
])
def test_format_tz_round_trips_through_parser(east):
    assert _east(ChartBuilder.format_tz(east)) == pytest.approx(east,
                                                                abs=1e-3)


def test_signed_decimal_is_ambiguous():
    """Documents why the GUI must not write '+/-N.N' (parser unchanged)."""
    assert _east("+5.0") == _east("-5.0") == 5.0


# ── GUI fillers ─────────────────────────────────────────────────────────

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


@pytest.mark.parametrize("name, tz_offset", [
    ("Portland", -7.0), ("New York", -4.0), ("Chennai", 5.5),
    ("St. John's", -2.5), ("Kathmandu", 5.75), ("London", 0.0),
])
def test_city_selection_keeps_sign(window, name, tz_offset):
    from PyQt6.QtCore import Qt
    from PyQt6.QtWidgets import QListWidgetItem
    from jhora.io.atlas import AtlasCity
    item = QListWidgetItem(name)
    item.setData(Qt.ItemDataRole.UserRole,
                 AtlasCity(name, 45.0, -122.0, tz_offset, country="XX"))
    window._on_city_selected(item)
    assert _east(window.tz_input.text()) == pytest.approx(tz_offset)


def test_city_selection_builds_correct_chart(window):
    """Portland (UTC-7 in summer): the chart's UTC must be local + 7h."""
    from PyQt6.QtCore import QDate, QTime, Qt
    from PyQt6.QtWidgets import QListWidgetItem
    from jhora.io.atlas import AtlasCity
    item = QListWidgetItem("Portland")
    item.setData(Qt.ItemDataRole.UserRole,
                 AtlasCity("Portland", 45.5234, -122.6762, -7.0, "US"))
    window._on_city_selected(item)
    window.date_input.setDate(QDate(1990, 7, 1))
    window.time_input.setTime(QTime(12, 0, 0))
    window._on_calculate()
    cd = window.chart_data
    # ChartData.timezone is what was typed; the engine's offset from it:
    assert _east(cd.timezone, cd.birth_date) == pytest.approx(-7.0)


@pytest.mark.parametrize("stored, expected", [(-5.0, -5.0), (5.5, 5.5),
                                              (-8.0, -8.0)])
def test_browse_charts_restore_keeps_sign(window, stored, expected):
    window._fill_form_from_saved_chart(dict(
        name="x", year=2000, month=1, day=1, time_hours=10.0,
        tz_offset=stored, latitude=40.0, longitude=74.0, city="X"))
    assert _east(window.tz_input.text()) == pytest.approx(expected)


def test_saved_chart_round_trips(window):
    """File → Save to Database, then Browse → Load, keeps the offset."""
    from PyQt6.QtCore import QDate, QTime
    from jhora.io.jhd_parser import list_charts, load_chart_from_db
    window.date_input.setDate(QDate(1990, 1, 15))
    window.time_input.setTime(QTime(8, 30, 0))
    window.tz_input.setText("-0500")
    window.lat_input.setText("40.7128")
    window.lon_input.setText("-74.0060")
    window._on_file_save()
    data = load_chart_from_db(list_charts()[0]["id"])
    window.tz_input.setText("")
    window._fill_form_from_saved_chart(data)
    assert window.tz_input.text() == "-0500"
    assert window.lon_input.text() == "-74.0060"


@pytest.mark.skipif(not hasattr(time, "tzset"), reason="POSIX only")
@pytest.mark.parametrize("zone", ["America/New_York", "Asia/Kolkata",
                                  "America/St_Johns", "UTC"])
def test_now_button_uses_system_offset(window, monkeypatch, zone):
    monkeypatch.setenv("TZ", zone)
    time.tzset()
    try:
        window._fill_now()
        off = datetime.now().astimezone().utcoffset().total_seconds() / 3600
        assert _east(window.tz_input.text()) == pytest.approx(off)
    finally:
        monkeypatch.undo()
        time.tzset()


@pytest.mark.parametrize("tz_text, expected", [("-0500", -5.0),
                                               ("+0530", 5.5),
                                               ("America/Chicago", -5.0)])
def test_muhurta_tab_keeps_western_sign(window, tz_text, expected):
    from PyQt6.QtCore import QDate, QTime
    window.muhurta_date.setDate(QDate(2026, 7, 1))
    window.muhurta_time.setTime(QTime(9, 0))
    window.muhurta_tz.setText(tz_text)
    window.muhurta_lat.setText("40.0")
    window.muhurta_lon.setText("-88.0")
    _dt, tz_offset, _lat, _lon = window._get_muhurta_inputs()
    assert tz_offset == pytest.approx(expected)  # CDT on 1 July for Chicago


def test_muhurta_cli_keeps_western_sign():
    """CLI muhurta at 88°W, UTC-5: Wednesday's Rahu Kalam falls near local
    midday. Reading -0500 as UTC+5 (the old abs() bug) shifts it ~10h."""
    import re
    import jhora.cli.main as cli
    from typer.testing import CliRunner
    result = CliRunner().invoke(cli.app, [
        "muhurta", "--tz", "-0500", "2026-07-01", "09:00", "40.0", "--",
        "-88.0"])
    assert result.exit_code == 0, result.output
    m = re.search(r"Rahu Kalam: ([\d.]+)h-([\d.]+)h", result.output)
    assert m, result.output
    start, end = float(m.group(1)), float(m.group(2))
    assert 11.0 < start < 14.0 and 12.5 < end < 16.0
