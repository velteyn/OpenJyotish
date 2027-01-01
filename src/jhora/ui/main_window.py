import time
from datetime import datetime
from pathlib import Path
from typing import Optional

from PyQt6.QtCore import QDate, Qt, QThread, QTime, QTimer, pyqtSignal
from PyQt6.QtGui import QTextOption
from PyQt6.QtGui import QAction, QBrush, QColor, QFont
from PyQt6.QtWidgets import (QApplication, QButtonGroup, QCheckBox, QComboBox, QDateEdit, QDialog,
                             QDoubleSpinBox, QFileDialog, QFormLayout, QFrame, QGridLayout, QGroupBox, QHBoxLayout,
                             QHeaderView, QInputDialog, QLabel, QLineEdit,
                             QListWidget, QListWidgetItem, QMainWindow, QMessageBox,
                             QPushButton, QRadioButton, QScrollArea, QSizePolicy,
                             QSlider, QSpinBox, QSplitter,
                             QStackedWidget, QTableWidget, QTableWidgetItem,
                             QTabWidget, QTextEdit,
                             QTimeEdit, QVBoxLayout, QWidget)

from jhora.ai.engine import PROVIDERS, AiConfig, AiEngine
from jhora.ui.richtext import apply_output_font, md_document
from jhora.calc.ashtakavarga import (_OCCUPANT_GRAHAS, all_bhinna_ashtakavarga,
                                     kakshya_bindu_table, sarva_ashtakavarga,
                                     sodhya_pinda)
from jhora.calc.bhava_bala import BhavaBalaComputer
from jhora.calc.shadbala import ShadbalaComputer
from jhora.calc.vimsopaka import VimsopakaComputer, VimsopakaScheme
from jhora.charts.chart import ChartBuilder, ChartData, house_rasi_index
from jhora.charts.varga import (VargaChartComputer, VargaChartData,
                                get_variants_for_level)
from jhora.core.database import get_db, set_db_path
from jhora.ephemeris.swe import SweEngine
from jhora.io.atlas import (AtlasCity, AtlasReader, StaticAtlasReader,
                            open_default_atlas)
from jhora.io import profiles as profile_store
from jhora.io.jhd_parser import (JhdData, JhdFormat, delete_chart,
                                 export_chart_to_jhd, import_jhd_to_db,
                                 list_charts, load_chart_from_db, parse_jhd,
                                 save_chart_to_db, save_jhd)
from jhora.types.graha import Graha
from jhora.types.rasi import Rasi
from jhora.types.varga import VargaLevel, VargaVariant
from jhora.ui.chart_widget import ChartStyle, ChartWidget
from jhora.ui.dasa_timeline_widget import DasaTimelineWidget
from jhora.ui.wheel_widget import WheelWidget
from jhora.ui import theme

# Legacy aliases — older code below references these names.
BG = theme.BG
BG2 = theme.BG_PANEL
ACCENT = theme.GOLD
BORDER = theme.BORDER
TEXT = theme.TEXT
DIM = theme.DIM

STYLE = theme.STYLESHEET

# Shown live while a reasoning model deliberates (its thinking is intentionally
# hidden), so the user knows the app is working and is not frozen.
_THINKING_LINE = "\n\n*⏳ Thinking…*"


def _janma_ghatis(birth_hours: float, sunrise_hours: float) -> float:
    """Janma ghatis from true birth time (1 ghati = 24 min from sunrise)."""
    return (birth_hours - sunrise_hours + 24) % 24 / 0.4


class MainWindow(QMainWindow):
    def __init__(self):
        super().__init__()
        self.chart_data: Optional[ChartData] = None
        self.current_file: Optional[str] = None
        self.builder = ChartBuilder()
        # Streaming buffers for the Markdown-rendered LLM output windows.
        # AI Chat shows a transcript: _ai_transcript holds display blocks
        # ({"role": "user"/"assistant"/"divider"/"notice", "content": ...}),
        # _ai_stream the in-flight tail text, _ai_history the model messages.
        self._ai_transcript: list = []
        self._ai_stream = ""
        self._ai_pending_user = ""
        self._ai_thread_id = None
        self._ai_thread_title = ""
        self._ai_thread_rows: dict = {}
        self._ai_last_render = 0.0
        self._ai_thinking = False
        self._ai_history: list = []  # threaded conversation history for AI Chat
        # Guru transcript mirrors the chat model: _teach_transcript holds
        # display blocks (assistant blocks may carry a "sources" list),
        # _teach_stream the in-flight tail, _teach_history the model messages.
        self._teach_transcript: list = []
        self._teach_stream = ""
        self._teach_pending_user = ""
        self._teach_thread_id = None
        self._teach_thread_title = ""
        self._teach_thread_rows: dict = {}
        self._teach_last_render = 0.0
        self._teach_thinking = False
        self._teach_history: list = []  # threaded conversation history for Teacher
        self._init_ui()
        self._create_menu_bar()

    def _init_ui(self):
        self.setWindowTitle("OpenJyotish — Vedic Astrology")
        self.setMinimumSize(1100, 760)
        self.setStyleSheet(STYLE)

        central = QWidget()
        self.setCentralWidget(central)
        main_layout = QHBoxLayout(central)
        main_layout.setSpacing(10)
        main_layout.setContentsMargins(10, 10, 10, 10)

        # --- Birth Data page (form column + confirmation chart) ---
        birth_page = QWidget()
        birth_cols = QHBoxLayout(birth_page)
        birth_cols.setSpacing(10)
        birth_cols.setContentsMargins(8, 8, 8, 8)
        form_col = QWidget()
        form_col.setFixedWidth(600)
        left_layout = QVBoxLayout(form_col)
        left_layout.setSpacing(10)
        left_layout.setContentsMargins(0, 0, 0, 0)

        # Input group
        input_group = QGroupBox("Birth Data")
        form = QFormLayout(input_group)
        form.setSpacing(6)
        form.setLabelAlignment(Qt.AlignmentFlag.AlignRight)

        self.date_input = QDateEdit()
        self.date_input.setCalendarPopup(True)
        self.date_input.setDisplayFormat("yyyy-MM-dd")
        self.date_input.setDate(QDate(1970, 4, 4))
        self.date_input.setToolTip("Click to open calendar")

        self.time_input = QTimeEdit()
        self.time_input.setDisplayFormat("HH:mm:ss")
        self.time_input.setTime(QTime(17, 48, 20))
        self.time_input.setToolTip("Local birth time")

        self.sex_group = QButtonGroup(self)
        self.sex_male = QRadioButton("Male")
        self.sex_female = QRadioButton("Female")
        self.sex_group.addButton(self.sex_male, 0)
        self.sex_group.addButton(self.sex_female, 1)
        self.sex_male.setChecked(True)
        sex_row = QHBoxLayout()
        sex_row.setSpacing(12)
        sex_row.addWidget(self.sex_male)
        sex_row.addWidget(self.sex_female)
        sex_row.addStretch()

        self._atlas: Optional[AtlasReader | StaticAtlasReader] = None
        self._city_search_timer = QTimer()
        self._city_search_timer.setSingleShot(True)
        self._city_search_timer.setInterval(300)
        self._city_search_timer.timeout.connect(self._on_city_search)

        self.city_input = QLineEdit()
        self.city_input.setPlaceholderText("Search city...")
        self.city_input.textChanged.connect(self._on_city_text_changed)
        self.city_input.returnPressed.connect(self._on_city_search)

        self.city_search_btn = QPushButton("Find")
        self.city_search_btn.setFixedWidth(80)
        self.city_search_btn.setToolTip("Search city")
        self.city_search_btn.clicked.connect(self._on_city_search)

        city_row = QHBoxLayout()
        city_row.setSpacing(4)
        city_row.addWidget(self.city_input, 1)
        city_row.addWidget(self.city_search_btn)

        self.tz_input = QLineEdit()
        self.tz_input.setPlaceholderText("e.g. +0100")
        self.tz_input.setToolTip("Offset from UTC: +0100, +0530, -0500, -2.0")
        self.tz_input.setMaximumWidth(80)

        self.lat_input = QLineEdit()
        self.lat_input.setPlaceholderText("45.41")
        self.lat_input.setMaximumWidth(90)
        self.lon_input = QLineEdit()
        self.lon_input.setPlaceholderText("11.88")
        self.lon_input.setMaximumWidth(90)

        # TZ row: input + Now button
        tz_row = QHBoxLayout()
        tz_row.setSpacing(6)
        self.tz_detect_btn = QPushButton("🕐 Now")
        self.tz_detect_btn.setFixedWidth(80)
        self.tz_detect_btn.clicked.connect(self._fill_now)
        self.tz_detect_btn.setToolTip("Fill date/time from system clock")
        tz_row.addWidget(self.tz_input)
        tz_row.addWidget(self.tz_detect_btn)
        tz_row.addStretch()

        # Lat/Lon row on one line
        latlon_row = QHBoxLayout()
        latlon_row.setSpacing(6)
        latlon_row.addWidget(QLabel("Lat:"))
        latlon_row.addWidget(self.lat_input)
        latlon_row.addWidget(QLabel("Lon:"))
        latlon_row.addWidget(self.lon_input)
        self.geo_detect_btn = QPushButton("Locate")
        self.geo_detect_btn.setFixedWidth(80)
        self.geo_detect_btn.clicked.connect(self._detect_location)
        self.geo_detect_btn.setToolTip("Detect location from IP")
        latlon_row.addWidget(self.geo_detect_btn)
        latlon_row.addStretch()

        for w in (self.date_input, self.time_input, self.city_input):
            w.setMaximumWidth(200)

        # Profile row: person's name + save/delete (profiles list lives in
        # the sidebar; see _build_profiles_panel).
        self._current_profile_id: Optional[int] = None
        self.name_input = QLineEdit()
        self.name_input.setPlaceholderText("Person's name")
        self.name_input.setMaximumWidth(200)
        self.name_input.textChanged.connect(self._update_profile_buttons)
        self.profile_save_btn = QPushButton("Save Profile")
        self.profile_save_btn.setFixedWidth(130)
        self.profile_save_btn.setToolTip(
            "Save this birth data as a profile (updates the profile with "
            "the same name)")
        self.profile_save_btn.clicked.connect(self._on_profile_save)
        self.profile_delete_btn = QPushButton("Delete")
        self.profile_delete_btn.setFixedWidth(80)
        self.profile_delete_btn.setToolTip("Delete the saved profile with this name")
        self.profile_delete_btn.clicked.connect(self._on_profile_delete)
        self.profile_delete_btn.setVisible(False)
        name_row = QHBoxLayout()
        name_row.setSpacing(6)
        name_row.addWidget(self.name_input)
        name_row.addWidget(self.profile_save_btn)
        name_row.addWidget(self.profile_delete_btn)
        name_row.addStretch()

        form.addRow("Name:", name_row)
        form.addRow("Date:", self.date_input)
        form.addRow("Time:", self.time_input)
        form.addRow("Sex:", sex_row)
        form.addRow("City:", city_row)
        form.addRow("TZ:", tz_row)
        form.addRow(latlon_row)

        # Controls rows (two short rows always fit the form column)
        ctrl1 = QHBoxLayout()
        ctrl1.setSpacing(8)
        self.style_combo = QComboBox()
        self.style_combo.addItems(["South Indian", "North Indian", "East Indian"])
        self.style_combo.currentTextChanged.connect(self._on_style_changed)
        self.ayanamsa_combo = QComboBox()
        self.ayanamsa_combo.addItems(["lahiri", "raman", "krishnamurti", "sss"])
        self.ayanamsa_combo.setToolTip("Ayanamsa (calculation setting)")
        self.nodes_combo = QComboBox()
        self.nodes_combo.addItems(["mean", "true"])
        self.nodes_combo.setToolTip("Lunar nodes: mean (default) or true (calculation setting)")
        ctrl1.addWidget(self.style_combo)
        ctrl1.addWidget(self.ayanamsa_combo)
        ctrl1.addWidget(self.nodes_combo)
        ctrl1.addStretch()
        form.addRow(ctrl1)

        ctrl2 = QHBoxLayout()
        ctrl2.setSpacing(8)
        self.navamsa_toggle = QPushButton("Navamsa")
        self.navamsa_toggle.setCheckable(True)
        self.navamsa_toggle.toggled.connect(self._on_navamsa_toggle)

        self.packed_toggle = QPushButton("Packed")
        self.packed_toggle.setCheckable(True)
        self.packed_toggle.setToolTip("Packed chart mode: tighter cells, no markers")
        self.packed_toggle.toggled.connect(self._on_packed_toggle)

        self.calc_btn = QPushButton("Calculate")
        self.calc_btn.setObjectName("primary")
        self.calc_btn.setFixedWidth(110)
        self.calc_btn.clicked.connect(self._on_calculate)

        ctrl2.addWidget(self.navamsa_toggle)
        ctrl2.addWidget(self.packed_toggle)
        ctrl2.addStretch()
        ctrl2.addWidget(self.calc_btn)
        form.addRow(ctrl2)

        left_layout.addWidget(input_group)

        self.city_results = QListWidget()
        self.city_results.setHidden(True)
        self.city_results.setMaximumHeight(200)
        self.city_results.itemClicked.connect(self._on_city_selected)
        self.city_results.setStyleSheet(f"""
            QListWidget {{ background-color: {BG2}; color: #ffffff;
                          border: 1px solid {BORDER}; border-radius: 4px; }}
            QListWidget::item {{ padding: 6px 8px; }}
            QListWidget::item:selected {{ background-color: {BORDER}; }}
            QListWidget::item:hover {{ background-color: #2a3350; }}
        """)
        left_layout.addWidget(self.city_results)

        # Chart
        self.chart_widget = ChartWidget()
        birth_cols.addWidget(form_col)
        birth_cols.addWidget(self.chart_widget, stretch=1)

        # --- Right panel: stacked pages driven by sidebar nav ---
        right_panel = QWidget()
        right_layout = QVBoxLayout(right_panel)
        right_layout.setContentsMargins(0, 0, 0, 0)
        right_layout.setSpacing(0)

        self.page_stack = QStackedWidget()

        # Planet tab
        self.planet_table = QTableWidget()

        # House tab — house cusps left, chalit panel right
        self.house_widget = QWidget()
        house_outer = QVBoxLayout(self.house_widget)
        house_outer.setContentsMargins(0, 0, 0, 0)
        house_scroll = QScrollArea()
        house_scroll.setWidgetResizable(True)
        house_scroll.setFrameShape(QFrame.Shape.NoFrame)
        house_scroll.viewport().setStyleSheet(f"background-color: {BG};")
        house_body = QWidget()
        hl = QHBoxLayout(house_body)
        hl.setContentsMargins(4, 4, 4, 4)
        hl.setSpacing(8)

        house_col = QVBoxLayout()
        house_col.addWidget(QLabel("Houses (bhava cusps):"))
        self.house_table = QTableWidget()
        house_col.addWidget(self.house_table, stretch=1)
        hl.addLayout(house_col, stretch=3)

        chalit_col = QVBoxLayout()
        chalit_top = QHBoxLayout()
        self.chalit_label = QLabel("Chalit (Bhava) Shifts — cusp-based house positions")
        self.chalit_label.setStyleSheet("font-weight: bold; color: #d4af37;")
        chalit_top.addWidget(self.chalit_label)
        chalit_top.addStretch()
        chalit_top.addWidget(QLabel("Varga:"))
        self.chalit_varga_combo = QComboBox()
        for _vl in VargaLevel:
            self.chalit_varga_combo.addItem(_vl.name.replace("D_", "D-"), _vl)
        self.chalit_varga_combo.setCurrentIndex(
            list(VargaLevel).index(VargaLevel.D_1))
        self.chalit_varga_combo.currentIndexChanged.connect(
            lambda _i: self._update_house_table()
            if self.chart_data else None)
        chalit_top.addWidget(self.chalit_varga_combo)
        chalit_top.addWidget(QLabel("Bhava:"))
        self.chalit_method_combo = QComboBox()
        self.chalit_method_combo.addItems(["default", "sripati"])
        self.chalit_method_combo.setToolTip(
            "default: Placidus D-1, equal-house vargas; sripati: Sripati spans (D-1)")
        self.chalit_method_combo.currentIndexChanged.connect(
            lambda _i: self._update_house_table()
            if self.chart_data else None)
        chalit_top.addWidget(self.chalit_method_combo)
        chalit_col.addLayout(chalit_top)
        self.chalit_table = QTableWidget()
        chalit_col.addWidget(self.chalit_table, stretch=1)
        hl.addLayout(chalit_col, stretch=4)

        house_scroll.setWidget(house_body)
        house_outer.addWidget(house_scroll)

        # Dasa tab (scrollable: options + tree + timeline + tables)
        self.dasa_widget = QWidget()
        dl_outer = QVBoxLayout(self.dasa_widget)
        dl_outer.setContentsMargins(0, 0, 0, 0)
        dasa_scroll = QScrollArea()
        dasa_scroll.setWidgetResizable(True)
        dasa_scroll.setFrameShape(QFrame.Shape.NoFrame)
        dasa_scroll.viewport().setStyleSheet(f"background-color: {BG};")
        dasa_inner = QWidget()
        dl = QVBoxLayout(dasa_inner)
        dl.setContentsMargins(8, 8, 8, 8)
        dl.setSpacing(8)
        self.dasa_system_combo = QComboBox()
        self.dasa_system_combo.addItems([
            "Vimsottari", "Ashtottari", "Yogini", "Sudasa",
            "Chara", "Narayana", "Lagnamsaka", "Padanaathaamsa", "Rasi-Bhukta Vimsottari", "Kalachakra", "Brahma",
            "Karaka", "Shoola", "Trikona", "Varnada",
            "Sthira", "Navamsa", "Yogardha", "Niryana-Shoola",
            "Lagna-Kendradi", "Kaala", "Chakra", "Mandooka", "Buddhi-Gati",
            "Drig", "Sudarshana", "Tithi-Ashtottari", "Tithi-Yogini", "Karana-Chaturaaseeti",
            "Yoga-Vimsottari", "Naisargika",
        ])
        self.dasa_system_combo.currentTextChanged.connect(self._update_dasa_text)
        dl.addWidget(self.dasa_system_combo)

        # Nakshatra-dasa option row (seed, sesham, year definition).
        opt = QHBoxLayout()
        opt.setSpacing(8)
        self.dasa_seed_combo = QComboBox()
        self.dasa_seed_combo.addItems([
            "Moon", "Lagna", "Sun", "Kshema Tara", "Utpanna Tara", "Adhana Tara",
        ])
        self.dasa_seed_combo.currentTextChanged.connect(self._update_dasa_text)
        self.dasa_sesham_combo = QComboBox()
        self.dasa_sesham_combo.addItems(["Moon (reduce first MD)", "Full (120yr cycle)"])
        self.dasa_sesham_combo.currentTextChanged.connect(self._update_dasa_text)
        self.dasa_year_combo = QComboBox()
        self.dasa_year_combo.addItems(["Solar", "Savana", "Tithi"])
        self.dasa_year_combo.currentTextChanged.connect(self._update_dasa_text)
        opt.addWidget(QLabel("Seed:"))
        opt.addWidget(self.dasa_seed_combo, 1)
        opt.addWidget(QLabel("Sesham:"))
        opt.addWidget(self.dasa_sesham_combo, 1)
        opt.addWidget(QLabel("Year:"))
        opt.addWidget(self.dasa_year_combo, 1)
        dl.addLayout(opt)

        # Shoola seed-house row (self/Pitri/Dara/Putra); ignored otherwise.
        shl = QHBoxLayout()
        shl.setSpacing(8)
        self.dasa_house_combo = QComboBox()
        self.dasa_house_combo.addItems([
            "Self (1)", "Putra (5)", "Dara (7)", "Pitri (9)",
        ])
        self.dasa_house_combo.currentTextChanged.connect(self._update_dasa_text)
        shl.addWidget(QLabel("Shoola house:"))
        shl.addWidget(self.dasa_house_combo, 1)
        dl.addLayout(shl)

        self.dasa_chara_exalt = QCheckBox(
            "Chara dasa: exaltation exception (adjust a sign's years when its "
            "lord is exalted/debilitated)")
        self.dasa_chara_exalt.toggled.connect(self._update_dasa_text)
        dl.addWidget(self.dasa_chara_exalt)

        # Moola / Tara options: anchor references, Tara definition, direction
        # reckoning and sesham. Other dasa systems ignore these.
        mt = QGroupBox("Moola / Tara options")
        mtl = QFormLayout(mt)
        refs = QHBoxLayout()
        self.dasa_moola_lagna = QCheckBox("Lagna")
        self.dasa_moola_sun = QCheckBox("Sun")
        self.dasa_moola_moon = QCheckBox("Moon")
        for cb in (self.dasa_moola_lagna, self.dasa_moola_sun,
                   self.dasa_moola_moon):
            cb.setChecked(True)
            cb.toggled.connect(self._update_dasa_text)
            refs.addWidget(cb)
        refs.addStretch(1)
        mtl.addRow("Anchor references:", refs)
        self.dasa_tara_definition = QComboBox()
        self.dasa_tara_definition.addItems(
            ["Parasara's definition", "Pt Sanjay Rath's teaching"])
        self.dasa_tara_definition.currentTextChanged.connect(
            self._update_dasa_text)
        mtl.addRow("Tara definition:", self.dasa_tara_definition)
        self.dasa_tara_dir_star = QCheckBox(
            "Use nakshatra (savya/apasavya) to reckon direction, "
            "instead of sign (odd/even)")
        self.dasa_tara_dir_star.toggled.connect(self._update_dasa_text)
        mtl.addRow("", self.dasa_tara_dir_star)
        self.dasa_tara_sesham = QComboBox()
        self.dasa_tara_sesham.addItems([
            "From Moon like Vimsottari",
            "No dasa sesham",
            "From Moon, reverse for apasavya nakshatras",
        ])
        self.dasa_tara_sesham.currentTextChanged.connect(self._update_dasa_text)
        mtl.addRow("Tara sesham:", self.dasa_tara_sesham)
        dl.addWidget(mt)

        self.dasa_text = QTextEdit()
        self.dasa_text.setReadOnly(True)
        apply_output_font(self.dasa_text)
        self.dasa_text.setMinimumHeight(220)
        dl.addWidget(self.dasa_text, stretch=3)

        self.dasa_timeline = DasaTimelineWidget()
        dl.addWidget(self.dasa_timeline)

        dl.addWidget(QLabel("Dasa chart — the running branch (MD → AD → PD):"))
        self.dasa_chart_table = QTableWidget()
        self.dasa_chart_table.setAlternatingRowColors(True)
        self.dasa_chart_table.cellDoubleClicked.connect(
            self._on_dasa_chart_activated)
        chart_row = QHBoxLayout()
        chart_row.setSpacing(8)
        chart_row.addWidget(self.dasa_chart_table, stretch=1)
        entry_col = QVBoxLayout()
        entry_col.addWidget(QLabel("Entry chart — double-click the left table:"))
        self.dasa_entry_summary = QLabel("")
        self.dasa_entry_summary.setWordWrap(True)
        self.dasa_entry_summary.setStyleSheet(
            f"color: {ACCENT}; font-weight: bold;")
        entry_col.addWidget(self.dasa_entry_summary)
        self.dasa_entry_table = QTableWidget()
        self.dasa_entry_table.setAlternatingRowColors(True)
        entry_col.addWidget(self.dasa_entry_table, stretch=1)
        chart_row.addLayout(entry_col, stretch=1)
        dl.addLayout(chart_row)
        dl_outer.addWidget(dasa_scroll)
        dasa_scroll.setWidget(dasa_inner)

        # Varga tab
        self.varga_widget = QWidget()
        vg = QVBoxLayout(self.varga_widget)
        vg.setContentsMargins(8, 8, 8, 8)
        vg.setSpacing(8)

        vc = QHBoxLayout()
        vc.setSpacing(8)
        self.varga_level_combo = QComboBox()
        for vl in VargaLevel:
            self.varga_level_combo.addItem(f"{vl.short_name} — {vl.full_name}", vl)
        self.varga_level_combo.setCurrentIndex(8)
        self.varga_level_combo.currentIndexChanged.connect(self._on_varga_level_changed)
        self.varga_variant_combo = QComboBox()
        self.varga_show_btn = QPushButton("Refresh")
        self.varga_show_btn.clicked.connect(self._on_varga_show)

        vc.addWidget(QLabel("Level:"))
        vc.addWidget(self.varga_level_combo, 1)
        vc.addWidget(QLabel("Variant:"))
        vc.addWidget(self.varga_variant_combo, 1)
        vc.addWidget(self.varga_show_btn)
        vg.addLayout(vc)

        self.varga_table = QTableWidget()
        vg.addWidget(self.varga_table, 1)

        # ── Pages (order must match the sidebar nav) ──
        # 0. Birth Data
        self.page_stack.addWidget(birth_page)

        # 1. Dashboard
        self.page_stack.addWidget(self._build_dashboard_tab())

        # 2. Chart & Varga
        chart_sub = QTabWidget()
        chart_sub.addTab(self._build_consolidated_tab(), "Chart View")
        chart_sub.addTab(self._build_compare_tab(), "Compare")
        chart_sub.addTab(self.planet_table, "Planets")
        chart_sub.addTab(self.house_widget, "Houses && Chalit")
        chart_sub.addTab(self.varga_widget, "Varga Charts")
        chart_sub.addTab(self._build_yoga_tab(), "Yogas")
        self.page_stack.addWidget(chart_sub)

        # 3. Strengths
        str_sub = QTabWidget()
        str_sub.addTab(self._build_shadbala_tab(), "Shadbala")
        str_sub.addTab(self._build_arudha_tab(), "Arudha && Karaka")
        str_sub.addTab(self._build_ashtakavarga_tab(), "Ashtakavarga")
        self.page_stack.addWidget(str_sub)

        # 4. Dasas
        dasa_sub = QTabWidget()
        dasa_sub.addTab(self.dasa_widget, "Dasa Periods")
        self.page_stack.addWidget(dasa_sub)

        # 5. Transits & Tajaka
        trans_sub = QTabWidget()
        trans_sub.addTab(self._build_transit_tab(), "Transits")
        trans_sub.addTab(self._build_tajaka_tab(), "Tajaka && TP")
        trans_sub.addTab(self._build_mundane_tab(), "Mundane")
        trans_sub.addTab(self._build_chakra_tab(), "Chakras")
        self.page_stack.addWidget(trans_sub)

        # 6. Special Topics
        spec_sub = QTabWidget()
        spec_sub.addTab(self._build_kuta_tab(), "Matchmaking")
        spec_sub.addTab(self._build_prasna_tab(), "Prasna")
        spec_sub.addTab(self._build_muhurta_tab(), "Muhurta")
        spec_sub.addTab(self._build_calendar_tab(), "Calendar")
        spec_sub.addTab(self._build_kp_tab(), "KP")
        spec_sub.addTab(self._build_remedies_tab(), "Remedies")
        spec_sub.addTab(self._build_points_tab(), "Points && Maitri")
        self.page_stack.addWidget(spec_sub)

        # 7. AI & Knowledge
        ai_sub = QTabWidget()
        ai_sub.addTab(self._build_ai_chat_tab(), "AI Chat")
        ai_sub.addTab(self._build_ai_teacher_tab(), "AI Teacher")
        ai_sub.addTab(self._build_knowledge_tab(), "Knowledge")
        ai_sub.addTab(self._build_interpreter_tab(), "Reading")
        ai_sub.addTab(self._build_ai_settings_tab(), "Settings")
        self.page_stack.addWidget(ai_sub)

        # 8. Tools
        tool_sub = QTabWidget()
        tool_sub.addTab(self._build_ephemeris_tab(), "Ephemeris")
        self.page_stack.addWidget(tool_sub)

        # 9. Wheel
        self.page_stack.addWidget(self._build_wheel_page())

        right_layout.addWidget(self.page_stack)

        # --- Sidebar navigation rail ---
        sidebar = self._build_sidebar()

        main_layout.addWidget(sidebar)
        main_layout.addWidget(right_panel, stretch=1)

        self.statusBar().showMessage("Ready — enter birth data and press Calculate")

        self._on_varga_level_changed(0)
        self._set_example_data()

    def _build_sidebar(self) -> QFrame:
        """Left navigation rail — branding + icon nav driving page_stack."""
        rail = QFrame()
        rail.setObjectName("sidebar")
        rail.setFixedWidth(196)
        lay = QVBoxLayout(rail)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(0)

        brand = QLabel("☸ OpenJyotish")
        brand.setObjectName("brand")
        lay.addWidget(brand)
        sub = QLabel("Vedic Astrology Toolkit")
        sub.setObjectName("brandSub")
        lay.addWidget(sub)

        self.nav_list = QListWidget()
        self.nav_list.setObjectName("nav")
        self.nav_list.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        for icon, label in [
            ("✎", "Birth Data"),
            ("◉", "Dashboard"),
            ("▦", "Chart & Varga"),
            ("▲", "Strengths"),
            ("☾", "Dasas"),
            ("⇄", "Transits"),
            ("♥", "Special"),
            ("✦", "AI & Learn"),
            ("⚙", "Tools"),
            ("☉", "Wheel"),
        ]:
            item = QListWidgetItem(f"{icon}  {label}")
            self.nav_list.addItem(item)
        self.nav_list.currentRowChanged.connect(self.page_stack.setCurrentIndex)
        self.nav_list.setCurrentRow(0)
        # Fit the nav to its items so the profiles list gets the rest.
        self.nav_list.setVerticalScrollBarPolicy(
            Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.nav_list.setSizeAdjustPolicy(
            QListWidget.SizeAdjustPolicy.AdjustToContents)
        self.nav_list.setSizePolicy(QSizePolicy.Policy.Preferred,
                                    QSizePolicy.Policy.Fixed)
        lay.addWidget(self.nav_list)

        lay.addWidget(self._build_profiles_panel(), 1)

        try:
            from jhora import __version__ as _ver
        except Exception:
            _ver = ""
        ver = QLabel(f"v{_ver}")
        ver.setObjectName("versionLbl")
        lay.addWidget(ver)
        return rail

    # --- Birth profiles ---

    def _build_profiles_panel(self) -> QWidget:
        """Sidebar list of saved people; a click loads and calculates."""
        panel = QWidget()
        lay = QVBoxLayout(panel)
        lay.setContentsMargins(0, 8, 0, 0)
        lay.setSpacing(2)
        header = QLabel("PROFILES")
        header.setObjectName("sectionLbl")
        lay.addWidget(header)
        self.profile_list = QListWidget()
        self.profile_list.setObjectName("profiles")
        self.profile_list.setToolTip(
            "Saved people — click to load their birth data and calculate")
        self.profile_list.itemClicked.connect(self._on_profile_selected)
        self.profile_list.itemActivated.connect(self._on_profile_selected)
        lay.addWidget(self.profile_list, 1)
        self.profile_empty = QLabel(
            "No profiles yet.\nEnter birth data and\nclick Save Profile.")
        self.profile_empty.setObjectName("profileEmpty")
        lay.addWidget(self.profile_empty)
        self._refresh_profiles()
        return panel

    def _refresh_profiles(self):
        """Reload the sidebar list, keeping the current profile selected."""
        if not hasattr(self, "profile_list"):
            return
        try:
            people = profile_store.list_profiles()
        except Exception as e:
            people = []
            self.statusBar().showMessage(f"Could not load profiles: {e}")
        self.profile_list.blockSignals(True)
        self.profile_list.clear()
        for p in people:
            item = QListWidgetItem(p.name)
            item.setData(Qt.ItemDataRole.UserRole, p.id)
            place = f" · {p.city}" if p.city else ""
            item.setToolTip(f"{p.year:04d}-{p.month:02d}-{p.day:02d} "
                            f"{p.hour:02d}:{p.minute:02d}{place}")
            self.profile_list.addItem(item)
            if p.id == self._current_profile_id:
                self.profile_list.setCurrentItem(item)
        if self._current_profile_id is None:
            self.profile_list.clearSelection()
            self.profile_list.setCurrentRow(-1)
        self.profile_list.blockSignals(False)
        self.profile_empty.setVisible(not people)
        self.profile_list.setVisible(bool(people))
        self._update_profile_buttons()

    def _update_profile_buttons(self, *_):
        """Delete appears only when the Name matches a saved profile."""
        if not hasattr(self, "profile_delete_btn"):
            return
        try:
            saved = profile_store.find_profile(self.name_input.text())
        except Exception:
            saved = None
        self.profile_delete_btn.setVisible(saved is not None)

    def _profile_from_form(self) -> "profile_store.Profile":
        qd = self.date_input.date()
        qt = self.time_input.time()
        tz = self.tz_input.text().strip()
        lat_s = self.lat_input.text().strip()
        lon_s = self.lon_input.text().strip()
        if not tz or not lat_s or not lon_s:
            raise ValueError("Fill in TZ, Lat and Lon before saving.")
        return profile_store.Profile(
            name=self.name_input.text().strip(),
            year=qd.year(), month=qd.month(), day=qd.day(),
            hour=qt.hour(), minute=qt.minute(), second=qt.second(),
            tz=tz, latitude=float(lat_s), longitude=float(lon_s),
            city=self.city_input.text().strip(),
            sex="Male" if self.sex_male.isChecked() else "Female",
            ayanamsa=self.ayanamsa_combo.currentText().lower(),
            nodes=self.nodes_combo.currentText(),
        )

    def _fill_form_from_profile(self, p: "profile_store.Profile"):
        self.name_input.setText(p.name)
        self.date_input.setDate(QDate(p.year, p.month, p.day))
        self.time_input.setTime(QTime(p.hour, p.minute, p.second))
        if p.sex == "Female":
            self.sex_female.setChecked(True)
        elif p.sex == "Male":
            self.sex_male.setChecked(True)
        self.city_input.blockSignals(True)  # no city search popup
        self.city_input.setText(p.city)
        self.city_input.blockSignals(False)
        self.city_results.setHidden(True)
        self.tz_input.setText(p.tz)
        self.lat_input.setText(f"{p.latitude:.4f}")
        self.lon_input.setText(f"{p.longitude:.4f}")
        for combo, value in ((self.ayanamsa_combo, p.ayanamsa),
                             (self.nodes_combo, p.nodes)):
            idx = combo.findText(value or "", Qt.MatchFlag.MatchFixedString)
            if idx >= 0:
                combo.setCurrentIndex(idx)
        self.setWindowTitle(f"OpenJyotish — {p.name}")

    def _on_profile_selected(self, item: QListWidgetItem):
        profile_id = item.data(Qt.ItemDataRole.UserRole)
        p = profile_store.get_profile(int(profile_id))
        if p is None:
            self._refresh_profiles()
            return
        self._current_profile_id = p.id
        self.profile_list.setCurrentItem(item)
        self._fill_form_from_profile(p)
        self._on_calculate(land_on_chart=False)  # stay on the current page
        self.statusBar().showMessage(f"Loaded profile: {p.name}")

    def _on_profile_save(self):
        name = self.name_input.text().strip()
        if not name:
            name, ok = QInputDialog.getText(
                self, "Save Profile", "Person's name:",
                text=self.city_input.text().strip())
            name = name.strip()
            if not ok or not name:
                return
            self.name_input.setText(name)
        try:
            p = self._profile_from_form()
        except ValueError as e:
            QMessageBox.warning(self, "Save Profile", str(e))
            return
        existing = profile_store.find_profile(name)
        if existing is not None and existing.id != self._current_profile_id:
            reply = QMessageBox.question(
                self, "Save Profile",
                f"A profile named '{existing.name}' already exists.\n"
                f"Replace its birth data?",
                QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No)
            if reply != QMessageBox.StandardButton.Yes:
                return
        p.id = existing.id if existing is not None else None
        try:
            profile_id = profile_store.save_profile(p)
        except Exception as e:
            QMessageBox.warning(self, "Save Profile", f"Could not save:\n{e}")
            return
        self._current_profile_id = profile_id
        self._refresh_profiles()
        self.setWindowTitle(f"OpenJyotish — {p.name}")
        verb = "Updated" if existing is not None else "Saved"
        self.statusBar().showMessage(f"{verb} profile: {p.name}")

    def _on_profile_delete(self):
        existing = profile_store.find_profile(self.name_input.text())
        if existing is None:
            self._update_profile_buttons()
            return
        reply = QMessageBox.question(
            self, "Delete Profile", f"Delete the profile '{existing.name}'?",
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No)
        if reply != QMessageBox.StandardButton.Yes:
            return
        profile_store.delete_profile(int(existing.id))
        if self._current_profile_id == existing.id:
            self._current_profile_id = None
        self._refresh_profiles()
        self.statusBar().showMessage(f"Deleted profile: {existing.name}")

    def _create_menu_bar(self):
        menubar = self.menuBar()
        file_menu = menubar.addMenu("&File")

        open_act = QAction("&Import .jhd...", self)
        open_act.setShortcut("Ctrl+O")
        open_act.triggered.connect(self._on_file_open)
        file_menu.addAction(open_act)

        save_act = QAction("&Save to Database", self)
        save_act.setShortcut("Ctrl+S")
        save_act.triggered.connect(self._on_file_save)
        file_menu.addAction(save_act)

        export_act = QAction("&Export .jhd...", self)
        export_act.setShortcut("Ctrl+Shift+S")
        export_act.triggered.connect(self._on_file_export)
        file_menu.addAction(export_act)

        file_menu.addSeparator()

        browse_act = QAction("&Browse Charts...", self)
        browse_act.setShortcut("Ctrl+B")
        browse_act.triggered.connect(self._on_chart_browse)
        file_menu.addAction(browse_act)

        file_menu.addSeparator()

        export_report_act = QAction("&Export Report (HTML)...", self)
        export_report_act.triggered.connect(self._on_export_report)
        file_menu.addAction(export_report_act)

        export_trad_act = QAction("Export Traditional Report (&PNG)...", self)
        export_trad_act.triggered.connect(self._on_export_traditional_report)
        file_menu.addAction(export_trad_act)

        file_menu.addSeparator()

        exit_act = QAction("E&xit", self)
        exit_act.setShortcut("Ctrl+Q")
        exit_act.triggered.connect(self.close)
        file_menu.addAction(exit_act)

    def _on_file_open(self):
        path, _ = QFileDialog.getOpenFileName(
            self, "Import Chart", "", "Chart Data (*.jhd);;All Files (*)"
        )
        if not path:
            return
        try:
            data = parse_jhd(path)
            self._fill_form_from_jhd(data, path)
        except Exception as e:
            QMessageBox.warning(self, "Open Error", f"Could not open file:\n{e}")

    def _fill_form_from_jhd(self, data: JhdData, filepath: str = ""):
        self.date_input.setDate(QDate(data.year, data.month, data.day))
        h = int(data.time_hours)
        m = int((data.time_hours - h) * 60)
        s = int(round(((data.time_hours - h) * 60 - m) * 60))
        self.time_input.setTime(QTime(h, m, s))
        tz_sign = "+" if data.tz_offset >= 0 else "-"
        self.tz_input.setText(f"{tz_sign}{abs(data.tz_offset):.1f}")
        self.lat_input.setText(f"{data.latitude:.4f}")
        self.lon_input.setText(f"{-data.longitude:.4f}")
        if data.city:
            self.city_input.setText(data.city)
        if data.name:
            self.name_input.setText(data.name)
        self.current_file = filepath
        self.setWindowTitle(f"OpenJyotish — {data.name}")
        if filepath:
            self.statusBar().showMessage(f"Opened: {filepath}")

    def _on_file_save(self):
        """Save chart to database."""
        try:
            qd = self.date_input.date()
            qt = self.time_input.time()
            tz_str = self.tz_input.text().strip()
            lat = float(self.lat_input.text().strip())
            lon = float(self.lon_input.text().strip())
            city = self.city_input.text().strip()
            hour = qt.hour() + qt.minute() / 60.0 + qt.second() / 3600.0
            # DB/JHD convention is east-positive; _parse_tz is west-positive.
            # The form date resolves historical DST for IANA zone names.
            tz_offset = -ChartBuilder._parse_tz(
                tz_str, datetime(qd.year(), qd.month(), qd.day()))
            name = f"{city or 'Unknown'} {qd.day():02d}/{qd.month():02d}/{qd.year()}"
            chart_id = save_chart_to_db(
                name=name, day=qd.day(), month=qd.month(), year=qd.year(),
                time_hours=hour, tz_offset=tz_offset,
                latitude=lat, longitude=-lon,
                city=city,
            )
            self.setWindowTitle(f"OpenJyotish — {name}")
            self.statusBar().showMessage(f"Saved to database (ID: {chart_id})")
            self._refresh_profiles()
        except Exception as e:
            QMessageBox.warning(self, "Save Error", f"Could not save:\n{e}")

    def _on_export_report(self):
        if not self.chart_data:
            QMessageBox.warning(self, "Export", "Compute a chart first using the main form.")
            return
        path, _ = QFileDialog.getSaveFileName(
            self, "Export Chart Report", "chart_report.html",
            "HTML Files (*.html);;All Files (*)",
        )
        if not path:
            return
        try:
            from jhora.export.report import generate_chart_report
            generate_chart_report(self.chart_data, path)
            self.statusBar().showMessage(f"Report saved: {path}")
        except Exception as e:
            QMessageBox.warning(self, "Export Error", str(e))

    def _on_export_traditional_report(self):
        if not self.chart_data:
            QMessageBox.warning(self, "Export", "Compute a chart first using the main form.")
            return
        path, _ = QFileDialog.getSaveFileName(
            self, "Export Traditional Report", "traditional_report.png",
            "PNG Images (*.png);;JPG Images (*.jpg);;All Files (*)",
        )
        if not path:
            return
        try:
            from jhora.export.traditional import generate_traditional_report
            name, ok = QInputDialog.getText(self, "Name", "Native's name (optional):")
            if not ok:
                name = ""
            place = self.city_input.text().strip()
            generate_traditional_report(self.chart_data, path, name=name, place=place)
            self.statusBar().showMessage(f"Traditional report saved: {path}")
        except Exception as e:
            QMessageBox.warning(self, "Export Error", str(e))

    def _on_file_export(self):
        """Export current chart data to .jhd file."""
        path, _ = QFileDialog.getSaveFileName(
            self, "Export Chart", "", "Chart Data (*.jhd);;All Files (*)"
        )
        if not path:
            return
        if not path.endswith(".jhd"):
            path += ".jhd"
        try:
            qd = self.date_input.date()
            qt = self.time_input.time()
            tz_str = self.tz_input.text().strip()
            lat = float(self.lat_input.text().strip())
            lon = float(self.lon_input.text().strip())
            city = self.city_input.text().strip()
            hour = qt.hour() + qt.minute() / 60.0 + qt.second() / 3600.0
            # JHD convention is east-positive; _parse_tz is west-positive.
            # The form date resolves historical DST for IANA zone names.
            tz_offset = -ChartBuilder._parse_tz(
                tz_str, datetime(qd.year(), qd.month(), qd.day()))
            data = JhdData(
                filename=path.split("/")[-1],
                format=JhdFormat.BIRTH_CITY,
                day=qd.day(), month=qd.month(), year=qd.year(),
                time_hours=hour, tz_offset=tz_offset,
                longitude=-lon, latitude=lat,
                city=city, country="",
            )
            save_jhd(path, data)
            self.statusBar().showMessage(f"Exported: {path}")
        except Exception as e:
            QMessageBox.warning(self, "Export Error", f"Could not export:\n{e}")

    def _detect_location(self):
        """Detect latitude/longitude from IP address via geolocation API."""
        import json
        import urllib.request
        try:
            self.statusBar().showMessage("Detecting location...")
            req = urllib.request.Request(
                "http://ip-api.com/json/",
                headers={"User-Agent": "jhora/1.0"},
            )
            with urllib.request.urlopen(req, timeout=5) as resp:
                data = json.loads(resp.read().decode())
            if data.get("status") != "success":
                QMessageBox.warning(self, "Geo Error", data.get("message", "Unknown error"))
                self.statusBar().showMessage("Location detection failed")
                return
            lat = data["lat"]
            lon = data["lon"]
            self.lat_input.setText(f"{lat:.4f}")
            self.lon_input.setText(f"{lon:.4f}")
            self.statusBar().showMessage(
                f"Detected: {data.get('city', '')}, {data.get('country', '')}  "
                f"({lat:.4f}, {lon:.4f})"
            )
        except Exception as e:
            QMessageBox.warning(self, "Geo Error", f"Could not detect location:\n{e}")
            self.statusBar().showMessage("Location detection failed")

    def _fill_now(self):
        """Fill date/time from system clock, auto-detect timezone offset."""
        now = datetime.now()
        self.date_input.setDate(QDate(now.year, now.month, now.day))
        self.time_input.setTime(QTime(now.hour, now.minute, now.second))
        # Auto-detect UTC offset from system
        import time
        is_dst = time.localtime().tm_isdst
        utc_offset = -time.timezone / 3600  # time.timezone is seconds west of UTC
        if is_dst > 0:
            utc_offset += 1  # DST adds an hour eastward
        # Format as signed decimal: UTC+X → -X.0
        sign = "+" if utc_offset < 0 else "-"
        self.tz_input.setText(f"{sign}{abs(utc_offset):.1f}")
        self.statusBar().showMessage(
            f"Filled: {now.strftime('%Y-%m-%d %H:%M:%S')} local, "
            f"TZ = {sign}{abs(utc_offset):.1f} (UTC{'−' if utc_offset > 0 else '+'}{abs(utc_offset):.1f})"
        )

    def _init_atlas(self) -> Optional[AtlasReader | StaticAtlasReader]:
        if self._atlas is not None:
            return self._atlas
        try:
            self._atlas = open_default_atlas()
            if isinstance(self._atlas, StaticAtlasReader):
                self.statusBar().showMessage(
                    "City atlas not found; using sample data fallback."
                )
            return self._atlas
        except Exception as e:
            self.statusBar().showMessage(f"Could not load atlas: {e}")
            return None

    def _on_city_text_changed(self, text: str):
        self._city_search_timer.start()

    def _on_city_search(self):
        text = self.city_input.text().strip()
        if len(text) < 2:
            self.city_results.setHidden(True)
            self.statusBar().showMessage("Enter at least 2 letters to search for a city.")
            return
        atlas = self._init_atlas()
        if atlas is None:
            return
        results = atlas.search(text, max_results=15)
        self.city_results.clear()
        if results:
            for city in results:
                ns = "N" if city.latitude >= 0 else "S"
                ew = "E" if city.longitude >= 0 else "W"
                item_text = (
                    f"{city.name}  —  "
                    f"{abs(city.latitude):.2f}°{ns}  "
                    f"{abs(city.longitude):.2f}°{ew}  "
                    f"TZ={city.tz_offset:+.1f}h"
                )
                item = QListWidgetItem(item_text)
                item.setData(Qt.ItemDataRole.UserRole, city)
                self.city_results.addItem(item)
            self.city_results.setHidden(False)
            self.statusBar().showMessage(f"Found {len(results)} city match(es) for '{text}'.")
        else:
            self.city_results.setHidden(True)
            self.statusBar().showMessage(f"No city matches found for '{text}'.")

    def _on_city_selected(self, item: QListWidgetItem):
        city: AtlasCity = item.data(Qt.ItemDataRole.UserRole)
        self.lat_input.setText(f"{city.latitude:.4f}")
        self.lon_input.setText(f"{city.longitude:.4f}")
        jhora_tz = -city.tz_offset
        sign = "+" if jhora_tz >= 0 else "-"
        self.tz_input.setText(f"{sign}{abs(jhora_tz):.1f}")
        self.city_input.blockSignals(True)
        self.city_input.setText(city.name)
        self.city_input.blockSignals(False)
        self.city_results.setHidden(True)
        self.statusBar().showMessage(
            f"Selected: {city.name}  ({abs(city.latitude):.2f}°{'N' if city.latitude >= 0 else 'S'}, "
            f"{abs(city.longitude):.2f}°{'E' if city.longitude >= 0 else 'W'})  "
            f"TZ={city.tz_offset:+.1f}h"
        )

    def _set_example_data(self):
        self.date_input.setDate(QDate(1970, 4, 4))
        self.time_input.setTime(QTime(17, 48, 20))
        self.tz_input.setText("+0530")
        self.lat_input.setText("13.08")
        self.lon_input.setText("80.27")

    # --- Slots ---

    def _on_style_changed(self, text: str):
        m = {"South Indian": ChartStyle.SOUTH_INDIAN,
             "North Indian": ChartStyle.NORTH_INDIAN,
             "East Indian": ChartStyle.EAST_INDIAN}
        style = m.get(text, ChartStyle.SOUTH_INDIAN)
        self.chart_widget.set_chart_style(style)
        self.cmp_chart_a.set_chart_style(style)
        self.cmp_chart_b.set_chart_style(style)

    def _on_navamsa_toggle(self, checked: bool):
        self.chart_widget.set_navamsa_overlay(checked)
        if checked and self.chart_data and not self.chart_widget.navamsa_data:
            comp = VargaChartComputer()
            vcd = comp.compute(self.chart_data, VargaLevel.D_9, VargaVariant.DEFAULT)
            self.chart_widget.set_navamsa_data(dict(vcd.positions))

    def _on_packed_toggle(self, checked: bool):
        for w in (self.chart_widget, self.cons_chart, self.cons_navamsa,
                  self.cmp_chart_a, self.cmp_chart_b):
            w.set_compact(checked)

    def _on_calculate(self, *_signal_args, land_on_chart: bool = True):
        """Build the chart from the form. ``land_on_chart`` switches to the
        Chart page afterwards (keyword-only: clicked(bool) passes a
        positional arg); profile switching keeps the current page."""
        try:
            self._maybe_offer_ephemeris()
            qd = self.date_input.date()
            qt = self.time_input.time()
            tz = self.tz_input.text().strip()
            lat_str = self.lat_input.text().strip()
            lon_str = self.lon_input.text().strip()
            ayanamsa = self.ayanamsa_combo.currentText().lower()

            if not tz or not lat_str or not lon_str:
                QMessageBox.warning(self, "Missing Fields", "Please fill in all birth data fields.")
                return

            lat = float(lat_str)
            lon = float(lon_str)
            year, month, day = qd.year(), qd.month(), qd.day()
            hour = qt.hour() + qt.minute() / 60.0 + qt.second() / 3600.0

            self.statusBar().showMessage("Calculating...")
            sex_val = "Male" if self.sex_male.isChecked() else "Female"
            self.chart_data = self.builder.build(
                year=year, month=month, day=day,
                hour=hour, lat=lat, lon=lon,
                tz=tz, ayanamsa=ayanamsa,
                nodes=self.nodes_combo.currentText(),
                sex=sex_val,
            )
            self.chart_widget.set_chart_data(self.chart_data)
            self.cmp_chart_a.set_chart_data(self.chart_data)
            self.cmp_a_label.setText(f"A — {self._main_birth_label()}")
            self._update_planet_table()
            self._update_house_table()
            self._update_dasa_text()
            self._populate_yoga_table(self.chart_data)
            self._populate_shadbala_table(self.chart_data)
            self._populate_arudha_table(self.chart_data)
            self._populate_ashtakavarga_table(self.chart_data)
            self._populate_kp_table(self.chart_data)
            self._populate_transit_table(self.chart_data)
            self._populate_tithi_pravesha(self.chart_data)
            self._populate_progressions(self.chart_data)
            self.dasa_timeline.set_chart(self.chart_data)
            self._populate_consolidated(self.chart_data)
            self._update_cons_navamsa(self.chart_data)
            self._populate_dashboard(self.chart_data)
            self._populate_points_tab(self.chart_data)
            self._populate_chakra_tab(self.chart_data)
            self._populate_wheel_page(self.chart_data)
            self._sync_calendar_place()
            # A new chart means a new thread scope: the open threads (already
            # persisted) belong to the previous chart.
            self._reset_ai_thread_view()
            self._reset_teach_thread_view()

            if self.navamsa_toggle.isChecked():
                self._on_navamsa_toggle(True)

            self._on_varga_show()
            self.statusBar().showMessage("Done")
            # Birth data lives on its own page now: land on the chart.
            if land_on_chart:
                self.nav_list.setCurrentRow(2)
        except Exception as e:
            import traceback
            detail = traceback.format_exc()
            QMessageBox.warning(self, "Error", f"Calculation failed:\n{e}\n\nLocation:\n{detail[-300:]}")
            self.statusBar().showMessage("Error")

    # --- Table builders ---

    def _fill_table(self, table: QTableWidget, headers: list, rows: list):
        table.setColumnCount(len(headers))
        table.setRowCount(len(rows))
        table.setHorizontalHeaderLabels(headers)
        white = QBrush(QColor("#ffffff"))
        bg = QBrush(QColor("#151a28"))
        bg_alt = QBrush(QColor("#1a2744"))
        for r, row in enumerate(rows):
            for c, val in enumerate(row):
                item = QTableWidgetItem(val)
                item.setFlags(item.flags() & ~Qt.ItemFlag.ItemIsEditable)
                item.setForeground(white)
                item.setBackground(bg_alt if r % 2 else bg)
                table.setItem(r, c, item)
        table.horizontalHeader().setSectionResizeMode(QHeaderView.ResizeMode.ResizeToContents)
        table.resizeColumnsToContents()
        table.verticalHeader().setVisible(False)

    @staticmethod
    def _dignity_short(d: str) -> str:
        return {"exalted": "Ex", "debilitated": "Db", "moolatrikona": "MT",
                "own": "Own", "neutral": "Neu", "node": "Nd", "lagna": "Lg"}.get(d, d)

    def _update_planet_table(self):
        if not self.chart_data:
            return
        from jhora.calc.combustion import combust_planets
        cd = self.chart_data
        _comb = combust_planets(
            {g: p.longitude for g, p in cd.planets.items()},
            cd.planet(Graha.SUN).longitude,
            {g: p.is_retrograde for g, p in cd.planets.items()})
        from jhora.calc.gandanta import gandanta_planets, gandanta_zone
        _gand = gandanta_planets(
            {g: p.longitude for g, p in cd.planets.items()})
        _lagna_gnd = "G" if gandanta_zone(cd.ascendant) else ""
        from jhora.calc.avastha import avasthas as _avasthas
        _avs = _avasthas({g: p.longitude for g, p in cd.planets.items()})
        headers = ["Planet", "Longitude", "Rasi", "Deg", "Nakshatra", "Pada", "Dignity", "Asta", "Gnd", "Avastha"]
        rows = []
        for g in Graha:
            if g in self.chart_data.planets:
                p = self.chart_data.planets[g]
                rows.append([g.full_name, f"{p.longitude:.2f}", p.rasi_name,
                             f"{p.degrees_in_rasi:.2f}", p.nakshatra_name,
                             str(p.nakshatra_pada), self._dignity_short(p.dignity),
                             "C" if g in _comb else "", "G" if g in _gand else "",
                             _avs.get(g, "")])
        rows.append(["Lagna", f"{self.chart_data.ascendant:.2f}",
                     self.chart_data.lagna.rasi_name,
                     f"{self.chart_data.lagna.degrees_in_rasi:.2f}",
                     self.chart_data.lagna.nakshatra_name,
                     str(self.chart_data.lagna.nakshatra_pada), "Lg", "", _lagna_gnd, ""])
        self._fill_table(self.planet_table, headers, rows)
        self.planet_table.setColumnWidth(6, 50)

    def _update_house_table(self):
        if not self.chart_data:
            return
        headers = ["House", "Rasi", "Lord", "Cusp Longitude"]
        rows = []
        for i, cusp in enumerate(self.chart_data.house_cusps):
            r = Rasi.from_longitude(cusp)
            rows.append([str(i + 1), r.full_name, r.lord, f"{cusp:.2f}"])
        self._fill_table(self.house_table, headers, rows)
        self._pin_table_width(self.house_table)

        # Chalit / Bhava table
        from jhora.calc.chalit import ChalitComputer
        cc = ChalitComputer(self.chart_data)
        varga_level = (self.chalit_varga_combo.currentData()
                       if hasattr(self, "chalit_varga_combo") else None)
        method = (self.chalit_method_combo.currentText()
                  if hasattr(self, "chalit_method_combo") else "default")
        chalit = cc.compute(varga_level or VargaLevel.D_1, method=method)
        ch_headers = ["Planet", "Sign", "Sign H", "Cusp H", "Shift"]
        self.chalit_table.setColumnCount(len(ch_headers))
        self.chalit_table.setHorizontalHeaderLabels(ch_headers)
        self.chalit_table.setRowCount(len(chalit.entries))
        for i, e in enumerate(chalit.entries):
            for j, val in enumerate([e.graha.full_name, e.sign,
                                     str(e.sign_house), str(e.cusp_house),
                                     "← MOVED" if e.moved else ""]):
                item = QTableWidgetItem(val)
                item.setFlags(item.flags() & ~Qt.ItemFlag.ItemIsEditable)
                if e.moved:
                    item.setForeground(QColor("#ff6666"))
                self.chalit_table.setItem(i, j, item)
        self.chalit_table.resizeColumnsToContents()
        self._pin_table_width(self.chalit_table)
        moved = len(chalit.moved_planets)
        level_name = (varga_level.name.replace("D_", "D-")
                      if varga_level else "D-1")
        self.chalit_label.setText(
            f"Chalit (Bhava) {level_name} — {moved} planet(s) shifted houses "
            f"vs whole-sign")

    def _update_dasa_text(self):
        if not self.chart_data:
            return
        try:
            system = self.dasa_system_combo.currentText()
            chart_dict = self._dasa_chart_dict(self.chart_data)

            engine = self._get_dasa_engine(system, self._dasa_options())

            periods = engine.compute(self.chart_data.julian_day, chart_dict, self._dasa_options())
            se = SweEngine()
            lines = [f"{system} Dasa Periods", "─" * 48, ""]
            for md in periods:
                lines.extend(self._render_period_tree(md, se, 0))
            from jhora.calc.dasa_sandhi import sandhi_periods
            from jhora.types.dasa import PeriodLevel as _PL
            _ypd = {"solar": 365.2425, "savana": 360.0,
                    "tithi": 354.367}.get(
                        self._dasa_options().year_definition, 365.2425)
            _sandhi = sandhi_periods(
                [p for p in periods if p.level == _PL.MAHADASA], _ypd)
            if _sandhi:
                lines += ["", "Sandhi junctions (10% rule)", "─" * 48]
                for s in _sandhi:
                    f = lambda jd: "{:04d}/{:02d}/{:02d}".format(
                        *se.revjul(jd)[:3])
                    lines.append(
                        f"{s['outgoing']} → {s['incoming']}: "
                        f"{f(s['start_jd'])} – {f(s['end_jd'])} "
                        f"(junction {f(s['junction_jd'])})")
            from jhora.calc.dasa_sandhi import chidra_periods
            _chidra = chidra_periods(
                [p for p in periods if p.level == _PL.MAHADASA])
            if _chidra:
                lines += ["", "Chidra (final bhukti)", "─" * 48]
                for c in _chidra:
                    f = lambda jd: "{:04d}/{:02d}/{:02d}".format(
                        *se.revjul(jd)[:3])
                    lines.append(
                        f"{c['md_lord']}/{c['chidra_lord']}: "
                        f"{f(c['start_jd'])} – {f(c['end_jd'])}")
            self.dasa_text.setText("\n".join(lines))
            self._fill_dasa_chart(periods, se)
        except Exception as e:
            self.dasa_text.setText(f"Dasa computation error:\n{e}")

    def _fill_dasa_chart(self, periods, se):
        """Populate the dasa-chart table with the running branch."""
        from datetime import datetime

        import swisseph as swe

        from jhora.calc.dasa_chart import dasa_chart_rows

        now = datetime.now()
        now_jd = swe.julday(now.year, now.month, now.day,
                            now.hour + now.minute / 60.0)
        chart_rows = dasa_chart_rows(periods, now_jd)
        self._dasa_chart_paths = [r.path for r in chart_rows]
        rows = []
        for r in chart_rows:
            y1, m1, d1, _ = se.revjul(r.start_jd)
            y2, m2, d2, _ = se.revjul(r.end_jd)
            rows.append([
                "  " * r.depth + r.lord,
                f"{int(y1)}/{int(m1):02d}/{int(d1):02d}",
                f"{int(y2)}/{int(m2):02d}/{int(d2):02d}",
                r.level,
                "◀" if r.active else "",
            ])
        self._fill_table(
            self.dasa_chart_table,
            ["Lord", "Start", "End", "Level", ""], rows)
        shown = sum(self.dasa_chart_table.rowHeight(r)
                    for r in range(self.dasa_chart_table.rowCount()))
        self.dasa_chart_table.setMinimumHeight(min(
            self.dasa_chart_table.horizontalHeader().height() + shown + 8,
            500))

    def _show_entry(self, path, period, natal, entry) -> None:
        """Entry-chart summary + planet table (natal → entry motion)."""
        import swisseph as swe

        from jhora.types.rasi import Rasi
        y, m, d, h = swe.revjul(period.start_jd)
        self.dasa_entry_summary.setText(
            f"Entry: {'/'.join(path)} opens "
            f"{int(y):04d}-{int(m):02d}-{int(d):02d} {h:05.2f} UT\n"
            f"Entry lagna: "
            f"{Rasi.from_longitude(entry.ascendant).short_name} "
            f"{entry.ascendant:.2f}° (natal "
            f"{Rasi.from_longitude(natal.ascendant).short_name} "
            f"{natal.ascendant:.2f}°) · Entry Moon: "
            f"{Rasi.from_longitude(entry.planet(Graha.MOON).longitude).short_name} "
            f"(natal "
            f"{Rasi.from_longitude(natal.planet(Graha.MOON).longitude).short_name})")
        rows = []
        for g in (Graha.SUN, Graha.MOON, Graha.MARS, Graha.MERCURY,
                  Graha.JUPITER, Graha.VENUS, Graha.SATURN):
            nlon = natal.planet(g).longitude
            elon = entry.planet(g).longitude
            rows.append([
                g.short_name,
                f"{Rasi.from_longitude(nlon).short_name} {nlon % 30:.1f}°",
                f"{Rasi.from_longitude(elon).short_name} {elon % 30:.1f}°",
                f"{(elon - nlon) % 360.0:.1f}°",
            ])
        self._fill_table(self.dasa_entry_table,
                         ["Planet", "Natal", "Entry", "Moved"], rows)
        self._fit_table_height(self.dasa_entry_table)

    def _on_dasa_chart_activated(self, row: int, _col: int) -> None:
        """Show the entry chart for a double-clicked dasa-chart row."""
        if not self.chart_data:
            return
        try:
            paths = getattr(self, "_dasa_chart_paths", [])
            if not (0 <= row < len(paths)) or not paths[row]:
                return
            from jhora.calc.dasa_entry import dasa_entry
            system = self.dasa_system_combo.currentText()
            opts = self._dasa_options()
            engine = self._get_dasa_engine(system, opts)
            period, entry = dasa_entry(
                self.chart_data, list(paths[row]),
                engine=engine, opts=opts)
            self._show_entry(list(paths[row]), period,
                             self.chart_data, entry)
        except Exception as e:
            self.dasa_entry_summary.setText(f"Entry chart error:\n{e}")
            self._fill_table(self.dasa_entry_table,
                             ["Planet", "Natal", "Entry", "Moved"], [])

    def _dasa_options(self):
        """Build DasaOptions from the dasa tab dropdowns (for nakshatra dasas)."""
        from jhora.dasas.base import DasaOptions
        seed_map = {
            "Moon": "moon", "Lagna": "lagna", "Sun": "sun",
            "Kshema Tara": "kshema", "Utpanna Tara": "utpanna", "Adhana Tara": "adhana",
        }
        sesham = "moon" if self.dasa_sesham_combo.currentText().startswith("Moon") else "full"
        year = self.dasa_year_combo.currentText().lower()
        house = int(self.dasa_house_combo.currentText().split("(")[1].rstrip(")"))
        return DasaOptions(
            start_variation=seed_map[self.dasa_seed_combo.currentText()],
            sesham_method=sesham,
            year_definition=year,
            seed_house=house,
            moola_use_lagna=self.dasa_moola_lagna.isChecked(),
            moola_use_sun=self.dasa_moola_sun.isChecked(),
            moola_use_moon=self.dasa_moola_moon.isChecked(),
            tara_definition=(
                "rath" if self.dasa_tara_definition.currentText().startswith("Pt")
                else "parasara"),
            tara_use_sesham=not self.dasa_tara_sesham.currentText().startswith("No"),
            tara_sesham_rev_apasavya=self.dasa_tara_sesham.currentText().startswith(
                "From Moon, reverse"),
            tara_direction_from_star=self.dasa_tara_dir_star.isChecked(),
            chara_exaltation_exception=self.dasa_chara_exalt.isChecked(),
        )

    @staticmethod
    def _render_period_tree(period: "DasaPeriod", se, depth: int) -> list:
        indent = "  " * depth
        y1, m1, d1, _ = se.revjul(period.start_jd)
        y2, m2, d2, _ = se.revjul(period.end_jd)
        level_labels = ["", "MD", "AD", "PD", "SD", "D"]
        label = level_labels[depth] if depth < len(level_labels) else ""
        line = (
            f"{indent}{period.lord_name:16s} {label:3s} "
            f"{int(y1)}/{int(m1):02d}/{int(d1):02d} → "
            f"{int(y2)}/{int(m2):02d}/{int(d2):02d}  "
            f"({period.duration_years:.2f})")
        result = [line]
        if period.sub_periods:
            for sp in period.sub_periods:
                result.extend(MainWindow._render_period_tree(sp, se, depth + 1))
        return result

    @staticmethod
    def _dasa_chart_dict(chart_data) -> dict:
        """Chart dict for dasa engines (true Hora Lagna when known)."""
        chart_dict = {
            "planets": {g: {"longitude": p.longitude, "speed": p.speed}
                        for g, p in chart_data.planets.items()},
            "lagna_lon": chart_data.ascendant,
            # Birth place/time for time-of-day dasas (Kaala, Chakra).
            "lat": chart_data.latitude,
            "lon": chart_data.longitude,
            "tz": chart_data.timezone,
        }
        if chart_data.hora_lagna is not None:
            # True Hora Lagna for Varnada dasa (Sun-sign fallback
            # when absent).
            chart_dict["hora_lagna_lon"] = chart_data.hora_lagna.longitude
        return chart_dict

    def _get_dasa_engine(self, system: str, options=None):
        if system == "Vimsottari":
            from jhora.dasas.vimsottari import VimsottariDasa
            return VimsottariDasa(options)
        elif system == "Ashtottari":
            from jhora.dasas.ashtottari import AshtottariDasa
            return AshtottariDasa(options)
        elif system == "Yogini":
            from jhora.dasas.yogini import YoginiDasa
            return YoginiDasa(options)
        elif system == "Sudasa":
            from jhora.dasas.sudasa import Sudasa
            return Sudasa()
        elif system == "Chara":
            from jhora.dasas.chara import CharaDasa
            return CharaDasa()
        elif system == "Narayana":
            from jhora.dasas.narayana import NarayanaDasa
            return NarayanaDasa()
        elif system == "Lagnamsaka":
            from jhora.dasas.narayana_variants import LagnamsakaDasa
            return LagnamsakaDasa()
        elif system == "Padanaathaamsa":
            from jhora.dasas.narayana_variants import PadanaathaamsaDasa
            return PadanaathaamsaDasa()
        elif system == "Rasi-Bhukta Vimsottari":
            from jhora.dasas.rasi_bhukta import RasiBhuktaVimsottariDasa
            return RasiBhuktaVimsottariDasa()
        elif system == "Kalachakra":
            from jhora.dasas.kalachakra import KalachakraDasa
            return KalachakraDasa()
        elif system == "Brahma":
            from jhora.dasas.brahma import BrahmaDasa
            return BrahmaDasa()
        elif system == "Karaka":
            from jhora.dasas.karaka_dasa import KarakaDasa
            return KarakaDasa(options)
        elif system == "Shoola":
            from jhora.dasas.shoola import ShoolaDasa
            return ShoolaDasa(options)
        elif system == "Trikona":
            from jhora.dasas.trikona import TrikonaDasa
            return TrikonaDasa(options)
        elif system == "Varnada":
            from jhora.dasas.varnada import VarnadaDasa
            return VarnadaDasa(options)
        elif system == "Sthira":
            from jhora.dasas.sthira import SthiraDasa
            return SthiraDasa(options)
        elif system == "Navamsa":
            from jhora.dasas.navamsa import NavamsaDasa
            return NavamsaDasa(options)
        elif system == "Yogardha":
            from jhora.dasas.yogardha import YogardhaDasa
            return YogardhaDasa(options)
        elif system == "Niryana-Shoola":
            from jhora.dasas.niryana_shoola import NiryanaShoolaDasa
            return NiryanaShoolaDasa(options)
        elif system == "Lagna-Kendradi":
            from jhora.dasas.kendradi import LagnaKendradiDasa
            return LagnaKendradiDasa(options)
        elif system == "Kaala":
            from jhora.dasas.kaala import KaalaDasa
            return KaalaDasa(options)
        elif system == "Chakra":
            from jhora.dasas.chakra import ChakraDasa
            return ChakraDasa(options)
        elif system == "Mandooka":
            from jhora.dasas.mandooka import MandookaDasa
            return MandookaDasa(options)
        elif system == "Buddhi-Gati":
            from jhora.dasas.buddhi_gati import BuddhiGatiDasa
            return BuddhiGatiDasa(options)
        elif system == "Drig":
            from jhora.dasas.drig import DrigDasa
            return DrigDasa(options)
        elif system == "Sudarshana":
            from jhora.dasas.sudarshana import SudarshanaDasa
            return SudarshanaDasa(options)
        elif system == "Tithi-Ashtottari":
            from jhora.dasas.pravesha import TithiAshtottariDasa
            return TithiAshtottariDasa(options)
        elif system == "Tithi-Yogini":
            from jhora.dasas.pravesha import TithiYoginiDasa
            return TithiYoginiDasa(options)
        elif system == "Karana-Chaturaaseeti":
            from jhora.dasas.pravesha import KaranaChaturaaseetiDasa
            return KaranaChaturaaseetiDasa(options)
        elif system == "Yoga-Vimsottari":
            from jhora.dasas.pravesha import YogaVimsottariDasa
            return YogaVimsottariDasa(options)
        elif system == "Naisargika":
            from jhora.dasas.naisargika import NaisargikaDasa
            return NaisargikaDasa(options)
        elif system == "Moola":
            from jhora.dasas.moola import MoolaDasa
            return MoolaDasa(options)
        elif system == "Tara":
            from jhora.dasas.moola import MoolaDasa
            if options is not None:
                options.tara_variant = True
            return MoolaDasa(options)
        from jhora.dasas.vimsottari import VimsottariDasa
        return VimsottariDasa(options)

    # --- Varga ---

    def _on_varga_level_changed(self, index: int):
        vl = self.varga_level_combo.currentData()
        variants = get_variants_for_level(vl)
        self.varga_variant_combo.clear()
        for v in variants:
            self.varga_variant_combo.addItem(v.name, v)

    def _on_varga_show(self):
        if not self.chart_data:
            return
        try:
            vl = self.varga_level_combo.currentData()
            var = self.varga_variant_combo.currentData()
            comp = VargaChartComputer()
            vcd = comp.compute(self.chart_data, vl, var)
            self._update_varga_table(vcd)
        except Exception as e:
            QMessageBox.warning(self, "Varga Error", str(e))

    def _update_varga_table(self, vcd: VargaChartData):
        from jhora.calc.vargottama import compute_vargottama

        try:
            vtt = compute_vargottama(self.chart_data)
        except Exception:
            vtt = None
        headers = ["Planet", "Rasi", "Degrees", "Lord", "Longitude",
                   "Vargottama"]
        rows = []
        for g in Graha:
            if g in vcd.positions:
                p = vcd.positions[g]
                mark = ""
                if vtt is not None:
                    try:
                        if vtt.is_vargottama(g, vcd.varga_level):
                            mark = "✓"
                    except Exception:
                        pass
                rows.append([g.full_name, p.rasi.full_name,
                             f"{p.degrees_in_rasi:.2f}", p.rasi.lord,
                             f"{p.longitude:.2f}", mark])
        rows.append(["Lagna", vcd.lagna_position.rasi.full_name,
                     f"{vcd.lagna_position.degrees_in_rasi:.2f}",
                     vcd.lagna_position.rasi.lord,
                     f"{vcd.lagna_position.longitude:.2f}", ""])
        self._fill_table(self.varga_table, headers, rows)

    # --- Yogas ---

    def _build_yoga_tab(self) -> QWidget:
        w = QWidget()
        layout = QVBoxLayout(w)
        layout.setContentsMargins(8, 8, 8, 8)
        self.yoga_table = QTableWidget()
        headers = ["Yoga", "Category", "Planets", "Strength", "Description"]
        self.yoga_table.setColumnCount(len(headers))
        self.yoga_table.setHorizontalHeaderLabels(headers)
        self.yoga_table.horizontalHeader().setSectionResizeMode(QHeaderView.ResizeMode.ResizeToContents)
        self.yoga_table.setAlternatingRowColors(True)
        layout.addWidget(self.yoga_table)
        return w

    def _populate_yoga_table(self, cd: ChartData):
        from jhora.calc.yogas import detect_all
        yogas = detect_all(cd)
        self.yoga_table.setRowCount(len(yogas))
        white = QBrush(QColor("#ffffff"))
        bg = QBrush(QColor("#151a28"))
        bg_alt = QBrush(QColor("#1a2744"))
        for i, y in enumerate(yogas):
            names = ", ".join(p.full_name for p in y.planets) if y.planets else ""
            for col, val in enumerate([y.name, y.category, names, y.strength, y.description]):
                item = QTableWidgetItem(val)
                item.setForeground(white)
                item.setBackground(bg_alt if i % 2 else bg)
                self.yoga_table.setItem(i, col, item)
        self.yoga_table.resizeColumnsToContents()

    # --- Shadbala ---

    def _build_shadbala_tab(self) -> QWidget:
        w = QWidget()
        layout = QVBoxLayout(w)
        layout.setContentsMargins(8, 8, 8, 8)

        lbl_gr = QLabel("Shadbala — Planetary Strengths (rupa / virupa)")
        lbl_gr.setStyleSheet("font-weight: bold; color: #d4af37;")
        layout.addWidget(lbl_gr)

        self.shadbala_table = QTableWidget()
        headers = ["Planet", "Sthana (R)", "Dig (R)", "Kala (R)", "Chesta (R)",
                   "Naisargika (R)", "Drik (R)", "Total (R)", "Total (V)", "Rel Str"]
        self.shadbala_table.setColumnCount(len(headers))
        self.shadbala_table.setHorizontalHeaderLabels(headers)
        self.shadbala_table.horizontalHeader().setSectionResizeMode(QHeaderView.ResizeMode.ResizeToContents)
        self.shadbala_table.setAlternatingRowColors(True)
        layout.addWidget(self.shadbala_table)

        lbl_bh = QLabel("Bhava Bala — House Strengths (virupas)")
        lbl_bh.setStyleSheet("font-weight: bold; color: #d4af37; margin-top: 8px;")
        layout.addWidget(lbl_bh)

        self.bhava_bala_table = QTableWidget()
        bh_headers = ["House", "Sign", "Lord", "Sthana", "Drishti", "Dig",
                      "Adhipati", "Drig", "Total"]
        self.bhava_bala_table.setColumnCount(len(bh_headers))
        self.bhava_bala_table.setHorizontalHeaderLabels(bh_headers)
        self.bhava_bala_table.horizontalHeader().setSectionResizeMode(QHeaderView.ResizeMode.ResizeToContents)
        self.bhava_bala_table.setAlternatingRowColors(True)
        layout.addWidget(self.bhava_bala_table)

        lbl_vi = QLabel("Vimsopaka Bala — Varga-weighted Strength (Shadvarga)")
        lbl_vi.setStyleSheet("font-weight: bold; color: #d4af37; margin-top: 8px;")
        layout.addWidget(lbl_vi)

        self.vimsopaka_table = QTableWidget()
        vi_headers = ["Planet", "Total (/20)", "%", "D1", "D2", "D3", "D7", "D9"]
        self.vimsopaka_table.setColumnCount(len(vi_headers))
        self.vimsopaka_table.setHorizontalHeaderLabels(vi_headers)
        self.vimsopaka_table.horizontalHeader().setSectionResizeMode(QHeaderView.ResizeMode.ResizeToContents)
        self.vimsopaka_table.setAlternatingRowColors(True)
        layout.addWidget(self.vimsopaka_table)

        self.kuja_dosha_label = QLabel("")
        self.kuja_dosha_label.setStyleSheet("font-size:13px; padding:4px;")
        layout.addWidget(self.kuja_dosha_label)
        layout.addStretch()
        return w

    def _populate_shadbala_table(self, cd: ChartData):
        try:
            comp = ShadbalaComputer(cd)
            results = comp.compute()
        except Exception:
            self.shadbala_table.setRowCount(0)
            return

        planets_order = [Graha.SUN, Graha.MOON, Graha.MARS, Graha.MERCURY,
                         Graha.JUPITER, Graha.VENUS, Graha.SATURN]
        rows_data = []
        max_total = 0.0
        for g in planets_order:
            if g not in results:
                continue
            r = results[g]
            max_total = max(max_total, r.total_virupa)
            rows_data.append(r)

        self.shadbala_table.setRowCount(len(rows_data))
        for i, r in enumerate(rows_data):
            rel_pct = (r.total_virupa / max_total * 100) if max_total > 0 else 0
            row = [
                r.graha.full_name,
                f"{r.sthana_total / 60:.2f}",
                f"{r.dig_total / 60:.2f}",
                f"{r.kala_total / 60:.2f}",
                f"{r.chesta_total / 60:.2f}",
                f"{r.naisargika.rupa:.2f}",
                f"{r.drik.rupa:.2f}",
                f"{r.total_rupa:.2f}",
                f"{r.total_virupa:.1f}",
                f"{rel_pct:.1f}%",
            ]
            for c, val in enumerate(row):
                item = QTableWidgetItem(val)
                item.setFlags(item.flags() & ~Qt.ItemFlag.ItemIsEditable)
                self.shadbala_table.setItem(i, c, item)
        self.shadbala_table.resizeColumnsToContents()

        # Bhava Bala
        from jhora.calc.bhava_bala import BhavaBalaComputer
        from jhora.types.rasi import Rasi
        bb = BhavaBalaComputer(cd)
        report = bb.compute_all()
        self.bhava_bala_table.setRowCount(12)
        for h in range(1, 13):
            r = report.results[h]
            rasi_idx = (int(cd.ascendant / 30) + h - 1) % 12
            lord_str = Rasi(rasi_idx).lord
            row = [str(h), Rasi(rasi_idx).short_name, lord_str,
                   f"{r.sthana:.1f}", f"{r.drishti:.1f}", f"{r.dig:.1f}",
                   f"{r.adhipati:.1f}", f"{r.drig:+.1f}", f"{r.total:.1f}"]
            for c, val in enumerate(row):
                item = QTableWidgetItem(val)
                item.setFlags(item.flags() & ~Qt.ItemFlag.ItemIsEditable)
                self.bhava_bala_table.setItem(h - 1, c, item)
        self.bhava_bala_table.resizeColumnsToContents()

        # Vimsopaka Bala
        from jhora.calc.vimsopaka import VimsopakaComputer, VimsopakaScheme
        vc = VimsopakaComputer(cd)
        import_r = sorted(vc.compute_all(VimsopakaScheme.SHADVARGA), key=lambda r: r.total, reverse=True)
        self.vimsopaka_table.setRowCount(len(import_r))
        varga_order = [VimsopakaScheme.SHADVARGA]
        for i, r in enumerate(import_r):
            row = [r.graha.full_name, f"{r.total:.1f}/20", f"{r.percentage:.0f}%"]
            for c in r.components:
                row.append(f"{c.score:.1f}")
            for j, val in enumerate(row):
                item = QTableWidgetItem(val)
                item.setFlags(item.flags() & ~Qt.ItemFlag.ItemIsEditable)
                self.vimsopaka_table.setItem(i, j, item)
        self.vimsopaka_table.resizeColumnsToContents()

        # Kuja Dosha
        try:
            from jhora.calc.kuja_dosha import compute_kuja_dosha
            kd = compute_kuja_dosha(cd)
            if kd.has_dosha:
                parts = []
                if kd.from_lagna:
                    parts.append(f"Lagna(H{kd.mars_from_lagna_house})")
                if kd.from_moon:
                    parts.append(f"Moon(H{kd.mars_from_moon_house})")
                if kd.from_venus:
                    parts.append(f"Venus(H{kd.mars_from_venus_house})")
                extra = []
                if kd.mars_own_sign:
                    extra.append("own sign")
                if kd.lagna_cancels:
                    extra.append(f"{kd.lagna_name} lagna weakens")
                ex = f" [{', '.join(extra)}]" if extra else ""
                self.kuja_dosha_label.setText(
                    f"[Kuja Dosha] PRESENT — Mars in {kd.mars_sign} from {', '.join(parts)}{ex}"
                )
                self.kuja_dosha_label.setStyleSheet("font-size:13px; padding:4px; color:#ff6b6b; font-weight:bold;")
            else:
                reasons = [m for m in kd.messages if m != "No Kuja Dosha"]
                reason = f" ({'; '.join(reasons)})" if reasons else ""
                self.kuja_dosha_label.setText(f"[Kuja Dosha] No Kuja Dosha{reason}")
                self.kuja_dosha_label.setStyleSheet("font-size:13px; padding:4px; color:#66bb6a; font-weight:bold;")
        except Exception:
            self.kuja_dosha_label.setText("")
            self.kuja_dosha_label.setStyleSheet("")

    # --- Ashtakavarga ---

    def _build_ashtakavarga_tab(self) -> QWidget:
        w = QWidget()
        outer = QVBoxLayout(w)
        outer.setContentsMargins(0, 0, 0, 0)

        ctrl = QHBoxLayout()
        ctrl.setContentsMargins(8, 8, 8, 0)
        ctrl.setSpacing(8)
        ctrl.addWidget(QLabel("Tradition:"))
        self.ak_tradition_combo = QComboBox()
        self.ak_tradition_combo.addItems(["Parasara", "Varahamihira"])
        self.ak_tradition_combo.currentTextChanged.connect(self._on_ak_tradition_changed)
        ctrl.addWidget(self.ak_tradition_combo)
        ctrl.addStretch()
        outer.addLayout(ctrl)

        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QFrame.Shape.NoFrame)
        scroll.viewport().setStyleSheet(f"background-color: {BG};")
        body = QWidget()
        layout = QHBoxLayout(body)
        layout.setContentsMargins(8, 8, 8, 8)
        layout.setSpacing(8)

        # Side-by-side vertical panels (same as Arudha tab): each
        # table gets full height instead of stacked and starved.
        bav_col = QVBoxLayout()
        bav_col.addWidget(QLabel("Bhinna Ashtakavarga"))
        self.ak_bav_table = QTableWidget()
        self.ak_bav_table.setAlternatingRowColors(True)
        bav_col.addWidget(self.ak_bav_table, stretch=1)
        layout.addLayout(bav_col, stretch=5)

        sp_col = QVBoxLayout()
        self.ak_sp_label = QLabel()
        self.ak_sp_label.setStyleSheet(f"color: {ACCENT}; font-weight: bold; padding: 4px;")
        sp_col.addWidget(self.ak_sp_label)
        self.ak_sp_table = QTableWidget()
        self.ak_sp_table.setAlternatingRowColors(True)
        sp_col.addWidget(self.ak_sp_table, stretch=1)
        layout.addLayout(sp_col, stretch=2)

        kak_col = QVBoxLayout()
        kakshya_ctrl = QHBoxLayout()
        kakshya_ctrl.setSpacing(8)
        kakshya_ctrl.addWidget(QLabel("Kakshya planet:"))
        self.ak_kakshya_combo = QComboBox()
        for g in _OCCUPANT_GRAHAS:
            self.ak_kakshya_combo.addItem(g.full_name, g)
        self.ak_kakshya_combo.currentIndexChanged.connect(self._on_ak_kakshya_changed)
        kakshya_ctrl.addWidget(self.ak_kakshya_combo)
        kakshya_ctrl.addStretch()
        kak_col.addLayout(kakshya_ctrl)
        self.ak_kakshya_table = QTableWidget()
        self.ak_kakshya_table.setAlternatingRowColors(True)
        kak_col.addWidget(self.ak_kakshya_table, stretch=1)
        layout.addLayout(kak_col, stretch=5)

        scroll.setWidget(body)
        outer.addWidget(scroll, stretch=1)
        return w

    def _build_arudha_tab(self):
        w = QWidget()
        outer = QVBoxLayout(w)
        outer.setContentsMargins(0, 0, 0, 0)
        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QFrame.Shape.NoFrame)
        scroll.viewport().setStyleSheet(f"background-color: {BG};")
        body = QWidget()
        layout = QHBoxLayout(body)
        layout.setContentsMargins(8, 8, 8, 8)
        layout.setSpacing(8)

        # Side-by-side vertical panels: each table gets full tab height
        # instead of the four stacked tables starving each other.
        for label, attr, stretch in [
            ("Bhava Arudhas (Pada of each house):",
             "arudha_bhava_table", 3),
            ("Graha Arudhas (Pada of each planet):",
             "arudha_graha_table", 2),
            ("Chara Karakas (8 significators by longitude):",
             "karaka_table", 4),
            ("Sahamas (sensitive points):", "sahama_table", 4),
        ]:
            col = QVBoxLayout()
            col.addWidget(QLabel(label))
            table = QTableWidget()
            table.setAlternatingRowColors(True)
            setattr(self, attr, table)
            col.addWidget(table, stretch=1)
            layout.addLayout(col, stretch=stretch)
        scroll.setWidget(body)
        outer.addWidget(scroll)
        return w

    @staticmethod
    def _pin_table_width(table):
        """Minimum width fitting all columns: the outer area scrolls
        horizontally on narrow windows instead of squeezing content."""
        table.resizeColumnsToContents()
        width = sum(table.columnWidth(c)
                    for c in range(table.columnCount()))
        width += table.verticalScrollBar().sizeHint().width() + 8
        table.setMinimumWidth(width)

    def _build_calendar_tab(self):
        import datetime as _dt
        w = QWidget()
        layout = QVBoxLayout(w)
        layout.setContentsMargins(8, 8, 8, 8)
        layout.setSpacing(8)

        nav = QHBoxLayout()
        self.cal_prev_btn = QPushButton("◀")
        self.cal_prev_btn.setMaximumWidth(40)
        self.cal_prev_btn.clicked.connect(lambda: self._shift_calendar(-1))
        nav.addWidget(self.cal_prev_btn)
        self.cal_month_combo = QComboBox()
        self.cal_month_combo.addItems(
            ["January", "February", "March", "April", "May", "June",
             "July", "August", "September", "October", "November",
             "December"])
        self.cal_month_combo.currentIndexChanged.connect(
            self._refresh_calendar)
        nav.addWidget(self.cal_month_combo)
        self.cal_year_spin = QSpinBox()
        self.cal_year_spin.setRange(1900, 2100)
        self.cal_year_spin.valueChanged.connect(self._refresh_calendar)
        nav.addWidget(self.cal_year_spin)
        self.cal_next_btn = QPushButton("▶")
        self.cal_next_btn.setMaximumWidth(40)
        self.cal_next_btn.clicked.connect(lambda: self._shift_calendar(1))
        nav.addWidget(self.cal_next_btn)
        self.cal_adjuncts_check = QCheckBox("Durmuhurta/Varjya")
        self.cal_adjuncts_check.setToolTip(
            "Show in the selected day's detail (computed on click)")
        self.cal_adjuncts_check.toggled.connect(self._refresh_calendar)
        nav.addWidget(self.cal_adjuncts_check)
        nav.addStretch()
        nav.addWidget(QLabel("Lat"))
        self.cal_lat = QLineEdit()
        self.cal_lat.setMaximumWidth(70)
        self.cal_lat.editingFinished.connect(self._refresh_calendar)
        nav.addWidget(self.cal_lat)
        nav.addWidget(QLabel("Lon"))
        self.cal_lon = QLineEdit()
        self.cal_lon.setMaximumWidth(70)
        self.cal_lon.editingFinished.connect(self._refresh_calendar)
        nav.addWidget(self.cal_lon)
        nav.addWidget(QLabel("TZ"))
        self.cal_tz = QLineEdit()
        self.cal_tz.setMaximumWidth(70)
        self.cal_tz.editingFinished.connect(self._refresh_calendar)
        nav.addWidget(self.cal_tz)
        layout.addLayout(nav)

        self.cal_grid = QTableWidget(6, 7)
        self.cal_grid.setHorizontalHeaderLabels(
            ["Sun", "Mon", "Tue", "Wed", "Thu", "Fri", "Sat"])
        self.cal_grid.verticalHeader().setVisible(False)
        self.cal_grid.setAlternatingRowColors(False)
        self.cal_grid.setEditTriggers(
            QTableWidget.EditTrigger.NoEditTriggers)
        self.cal_grid.cellClicked.connect(self._on_calendar_cell)
        layout.addWidget(self.cal_grid, stretch=1)

        detail_label = QLabel("Day detail (click a day)")
        detail_label.setStyleSheet(f"color: {ACCENT}; font-weight: bold;")
        layout.addWidget(detail_label)
        self.cal_detail = QTextEdit()
        self.cal_detail.setReadOnly(True)
        self.cal_detail.setMaximumHeight(130)
        layout.addWidget(self.cal_detail)

        today = _dt.date.today()
        self.cal_lat.setText(self.lat_input.text() or "28.61")
        self.cal_lon.setText(self.lon_input.text() or "77.21")
        self.cal_tz.setText(self.tz_input.text() or "+0530")
        self.cal_cells = {}
        self.cal_month_combo.blockSignals(True)
        self.cal_month_combo.setCurrentIndex(today.month - 1)
        self.cal_month_combo.blockSignals(False)
        self.cal_year_spin.blockSignals(True)
        self.cal_year_spin.setValue(today.year)
        self.cal_year_spin.blockSignals(False)
        self._refresh_calendar()
        return w

    def _shift_calendar(self, delta: int):
        m = self.cal_month_combo.currentIndex() + delta
        y = self.cal_year_spin.value()
        if m < 0:
            m, y = 11, y - 1
        elif m > 11:
            m, y = 0, y + 1
        self.cal_month_combo.blockSignals(True)
        self.cal_month_combo.setCurrentIndex(m)
        self.cal_month_combo.blockSignals(False)
        self.cal_year_spin.blockSignals(True)
        self.cal_year_spin.setValue(y)
        self.cal_year_spin.blockSignals(False)
        self._refresh_calendar()

    def _sync_calendar_place(self):
        if self.lat_input.text():
            self.cal_lat.setText(self.lat_input.text())
        if self.lon_input.text():
            self.cal_lon.setText(self.lon_input.text())
        if self.tz_input.text():
            self.cal_tz.setText(self.tz_input.text())
        self._refresh_calendar()

    def _refresh_calendar(self, *args):
        import calendar as _cal
        import datetime as _dt
        from jhora.calc.monthly_panchanga import monthly_panchanga
        year = self.cal_year_spin.value()
        month = self.cal_month_combo.currentIndex() + 1
        try:
            lat = float(self.cal_lat.text())
            lon = float(self.cal_lon.text())
            tz_offset = -ChartBuilder._parse_tz(
                self.cal_tz.text(), _dt.datetime(year, month, 1))
        except (ValueError, TypeError):
            return
        try:
            days = monthly_panchanga(
                year, month, lat, lon, tz_offset, with_adjuncts=False)
        except Exception:
            return
        self.cal_days = {d.date: d for d in days}
        self.cal_cells = {}
        # Geometry for lazy per-day adjuncts (grid itself stays cheap).
        self._cal_geo = (lat, lon, tz_offset)
        first_mon0, _ndays = _cal.monthrange(year, month)
        col0 = (first_mon0 + 1) % 7  # Sun-first columns
        today = _dt.date.today()
        white = QBrush(QColor("#ffffff"))
        base_bg = QBrush(QColor("#151a28"))
        today_bg = QBrush(QColor(ACCENT))
        black = QBrush(QColor("#000000"))
        for r in range(6):
            for c in range(7):
                dayn = r * 7 + c - col0 + 1
                if 1 <= dayn <= len(days):
                    d = days[dayn - 1]
                    item = QTableWidgetItem(
                        f"{dayn}\n{d.tithi[:12]}\n{d.nakshatra[:10]}")
                    item.setTextAlignment(Qt.AlignmentFlag.AlignCenter)
                    item.setToolTip(
                        f"{d.date} ({d.weekday}) — {d.paksha} {d.tithi}, "
                        f"{d.nakshatra}")
                    is_today = (today.year == year and today.month == month
                                and today.day == dayn)
                    item.setForeground(black if is_today else white)
                    item.setBackground(today_bg if is_today else base_bg)
                    self.cal_grid.setItem(r, c, item)
                    self.cal_cells[(r, c)] = d
                else:
                    item = QTableWidgetItem("")
                    item.setFlags(item.flags()
                                  & ~Qt.ItemFlag.ItemIsEnabled)
                    self.cal_grid.setItem(r, c, item)
        self.cal_grid.resizeColumnsToContents()
        # Re-render the selected day (adjunct toggle needs no recompute).
        if getattr(self, "_cal_sel", None) in self.cal_cells:
            self._on_calendar_cell(*self._cal_sel)

    def _on_calendar_cell(self, row: int, col: int):
        import datetime as _dt
        d = self.cal_cells.get((row, col))
        if d is None:
            return
        self._cal_sel = (row, col)
        lines = [f"{d.date} ({d.weekday}) — {d.paksha} {d.tithi}",
                 f"Nakshatra {d.nakshatra} | Yoga {d.yoga} | "
                 f"Karana {d.karana} | Moon in {d.moon_sign}",
                 f"Sunrise {d.sunrise} Sunset {d.sunset}",
                 f"Rahu {d.rahu_kalam} | Gulika {d.gulika_kalam} | "
                 f"Yama {d.yama_gandam}"]
        if self.cal_adjuncts_check.isChecked():
            # Adjuncts computed lazily for the selected day only: the
            # full-month adjunct sweep costs seconds, this costs ~0.15s.
            try:
                from jhora.calc.muhurta import (_datetime_to_jd,
                                                compute_adjuncts)
                lat, lon, tz_offset = self._cal_geo
                y, m, day = (int(v) for v in d.date.split("-"))
                dt = _dt.datetime(y, m, day)
                adj = compute_adjuncts(dt, lat, lon, tz_offset, None)
                base = _datetime_to_jd(dt, tz_offset)

                def _win(w):
                    sh = (w.start - base) * 24.0 % 24.0
                    eh = (w.end - base) * 24.0 % 24.0
                    return (f"{int(sh):02d}:{int((sh % 1) * 60):02d}-"
                            f"{int(eh):02d}:{int((eh % 1) * 60):02d}")
                varjya = ", ".join(_win(x) for x in adj.varjya) or "—"
                dur = ", ".join(_win(x) for x in adj.durmuhurta) or "—"
                lines.append(f"Varjya {varjya} | Durmuhurta {dur}")
            except Exception:
                pass
        self.cal_detail.setPlainText("\n".join(lines))

    def _build_kp_tab(self):
        w = QWidget()
        layout = QVBoxLayout(w)
        layout.setContentsMargins(8, 8, 8, 8)
        layout.setSpacing(8)

        layout.addWidget(QLabel("House Cusps (Placidus) — sign / star / sub / sub-sub lord:"))
        self.kp_cusp_table = QTableWidget()
        self.kp_cusp_table.setAlternatingRowColors(True)
        layout.addWidget(self.kp_cusp_table, stretch=3)

        layout.addWidget(QLabel("Planets — bhava placement and KP lords:"))
        self.kp_planet_table = QTableWidget()
        self.kp_planet_table.setAlternatingRowColors(True)
        layout.addWidget(self.kp_planet_table, stretch=3)

        layout.addWidget(QLabel("Significators (strongest role first):"))
        self.kp_sig_table = QTableWidget()
        self.kp_sig_table.setAlternatingRowColors(True)
        layout.addWidget(self.kp_sig_table, stretch=3)

        layout.addWidget(QLabel("Vimsottari Dasa — KP view (bhava and sub lord of each dasa lord):"))
        self.kp_dasa_table = QTableWidget()
        self.kp_dasa_table.setAlternatingRowColors(True)
        layout.addWidget(self.kp_dasa_table, stretch=3)

        layout.addWidget(QLabel("Ruling Planets:"))
        self.kp_rp_table = QTableWidget()
        self.kp_rp_table.setAlternatingRowColors(True)
        layout.addWidget(self.kp_rp_table, stretch=2)

        return w

    def _populate_kp_table(self, cd: ChartData):
        from jhora.calc.kp import KPComputer

        kpc = KPComputer(cd).compute()

        headers = ["House", "Cusp", "Sign", "Sign Lord", "Star Lord",
                   "Sub Lord", "Sub-Sub"]
        rows = [
            [str(c.house), f"{c.longitude:.2f}°", c.sign.short_name,
             c.chain.sign_lord.short_name, c.chain.star_lord.short_name,
             c.chain.sub_lord.short_name, c.chain.sub_sub_lord.short_name]
            for c in kpc.cusps
        ]
        self._fill_table(self.kp_cusp_table, headers, rows)

        headers = ["Planet", "Sign", "House", "Star Lord", "Sub Lord", "Sub-Sub"]
        rows = [
            [p.graha.full_name, p.sign.short_name, str(p.house),
             p.chain.star_lord.short_name, p.chain.sub_lord.short_name,
             p.chain.sub_sub_lord.short_name]
            for p in kpc.planets
        ]
        self._fill_table(self.kp_planet_table, headers, rows)

        from jhora.calc.kp import (
            kp_dasa_lords, significator_houses, significators)

        headers = ["Bhava", "Planets"]
        self._fill_table(
            self.kp_sig_table, headers,
            [[str(h), ", ".join(f"{s.graha.short_name} ({s.role_string})"
                                for s in sigs) or "—"]
             for h, sigs in significators(cd).items()])

        inv = significator_houses(cd)

        headers = ["Lord", "Start", "End", "Years", "Bhava",
                   "Sign-Star-Sub-SubSub", "Signifies"]
        rows = []
        for r in kp_dasa_lords(cd):
            y1, m1, d1, _ = SweEngine().revjul(r.start_jd)
            y2, m2, d2, _ = SweEngine().revjul(r.end_jd)
            rows.append([
                r.graha.full_name,
                f"{int(y1)}/{int(m1):02d}/{int(d1):02d}",
                f"{int(y2)}/{int(m2):02d}/{int(d2):02d}",
                f"{r.duration_years:.2f}", str(r.house), r.chain.string,
                ",".join(str(h) for h in inv.get(r.graha, [])) or "—",
            ])
        self._fill_table(self.kp_dasa_table, headers, rows)

        self._fill_table(self.kp_rp_table, ["Planet", "Role"],
                         [[r.graha.full_name, r.role_string]
                          for r in kpc.ruling_planets])

    def _populate_arudha_table(self, cd: ChartData):
        from jhora.calc.arudha import (
            all_bhava_arudhas, all_graha_arudhas, bhava_pada_name,
            graha_pada_name)
        from jhora.calc.karaka import compute_chara_karakas
        from jhora.calc.sahama import compute_sahamas
        planets = {g: {"longitude": p.longitude, "speed": p.speed}
                   for g, p in cd.planets.items()}

        bhava = all_bhava_arudhas(cd.ascendant, planets)
        headers = ["House", "Pada (classical name)", "Sign"]
        rows = []
        for n in range(1, 13):
            alias = ""
            if n == 7:
                alias = "  (Darapada)"
            elif n == 12:
                alias = "  (Upapada)"
            elif n == 1:
                alias = "  (AL)"
            rows.append([str(n),
                         f"A{n} — {bhava_pada_name(n)}{alias}",
                         bhava[n].full_name])
        self._fill_table(self.arudha_bhava_table, headers, rows)
        self._pin_table_width(self.arudha_bhava_table)

        graha_arus = all_graha_arudhas(planets)
        headers = ["Planet", "Graha pada", "Sign"]
        rows = []
        for g in Graha:
            if g in graha_arus:
                rows.append([g.full_name, graha_pada_name(g),
                             graha_arus[g].full_name])
        self._fill_table(self.arudha_graha_table, headers, rows)
        self._pin_table_width(self.arudha_graha_table)

        karakas = compute_chara_karakas(planets)
        headers = ["Rank", "Karaka", "Planet", "Longitude", "Meaning"]
        rows = []
        for k in karakas:
            rows.append([
                str(k.rank), f"{k.short_name} ({k.full_name})",
                k.graha.full_name, f"{k.longitude:.2f}°", k.meaning,
            ])
        self._fill_table(self.karaka_table, headers, rows)
        self._pin_table_width(self.karaka_table)

        from jhora.calc.sahama import is_day_birth
        sahamas = compute_sahamas(cd.ascendant, planets, day=is_day_birth(cd))
        headers = ["Sahama", "Meaning", "Longitude", "Sign", "House"]
        rows = []
        for sah in sahamas:
            sign = Rasi(int(sah.longitude / 30))
            house = int(sah.longitude / 30) - int(cd.ascendant / 30) + 1
            if house <= 0:
                house += 12
            rows.append([
                sah.name, sah.meaning,
                f"{sah.longitude:.2f}°",
                sign.full_name,
                str(house),
            ])
        self._fill_table(self.sahama_table, headers, rows)
        self._pin_table_width(self.sahama_table)

    def _on_ak_kakshya_changed(self, index: int):
        if self.chart_data:
            self._populate_ashtakavarga_table(self.chart_data)

    def _on_ak_tradition_changed(self, text: str):
        if self.chart_data:
            self._populate_ashtakavarga_table(self.chart_data)

    def _populate_ashtakavarga_table(self, cd: ChartData):
        parasara = self.ak_tradition_combo.currentText() == "Parasara"
        bavs = all_bhinna_ashtakavarga(cd, parasara_venus=parasara, parasara_moon=parasara)
        sav = sarva_ashtakavarga(cd, parasara_venus=parasara, parasara_moon=parasara)
        sp = sodhya_pinda(cd, parasara_venus=parasara, parasara_moon=parasara)

        # BAV table
        headers = ["House", "Rasi"] + [g.short_name for g in _OCCUPANT_GRAHAS] + ["SAV"]
        rows = []
        for h in range(12):
            rasi = Rasi(h)
            vals = [str(bavs[g][h]) for g in _OCCUPANT_GRAHAS]
            rows.append([rasi.short_name, rasi.full_name] + vals + [str(sav[h])])
        self._fill_table(self.ak_bav_table, headers, rows)
        self._pin_table_width(self.ak_bav_table)

        # Sodhya Pinda label
        tradition = self.ak_tradition_combo.currentText()
        self.ak_sp_label.setText(f"Sodhya Pinda ({tradition})")

        sp_headers = ["Planet", "Sodhya Pinda"]
        sp_rows = [[g.full_name, str(sp[g])] for g in _OCCUPANT_GRAHAS]
        self._fill_table(self.ak_sp_table, sp_headers, sp_rows)
        self._pin_table_width(self.ak_sp_table)

        # Kakshya table for selected planet
        subject = self.ak_kakshya_combo.currentData()
        kt = kakshya_bindu_table(subject, cd, parasara_venus=parasara, parasara_moon=parasara)
        kt_headers = ["House"] + ["Su", "Mo", "Ma", "Me", "Ju", "Ve", "Sa", "La"] + ["Total"]
        kt_rows = []
        for h in range(12):
            vals = [str(kt[h][k]) for k in range(8)]
            kt_rows.append([Rasi(h).short_name] + vals + [str(sum(kt[h]))])
        self._fill_table(self.ak_kakshya_table, kt_headers, kt_rows)
        self._pin_table_width(self.ak_kakshya_table)

    # --- Transit tab ---

    @staticmethod
    def _fit_table_height(table, cap=420):
        """Minimum height fitting all rows (capped for very long tables)."""
        shown = sum(table.rowHeight(r) for r in range(table.rowCount()))
        table.setMinimumHeight(min(
            table.horizontalHeader().height() + shown + 8, cap))

    def _build_tajaka_tab(self):
        w = QWidget()
        outer = QVBoxLayout(w)
        outer.setContentsMargins(0, 0, 0, 0)
        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QFrame.Shape.NoFrame)
        scroll.viewport().setStyleSheet(f"background-color: {BG};")
        inner = QWidget()
        layout = QVBoxLayout(inner)
        layout.setContentsMargins(8, 8, 8, 8)
        layout.setSpacing(8)

        top = QHBoxLayout()
        top.addWidget(QLabel("Year:"))
        self.taj_year_combo = QComboBox()
        self.taj_year_combo.setEditable(True)
        self.taj_year_combo.setCurrentText("2001")
        top.addWidget(self.taj_year_combo)
        top.addWidget(QLabel("Level:"))
        self.taj_level_combo = QComboBox()
        for _key in ["annual", "monthly", "2.5-day", "5-hr", "25-min", "2-min"]:
            self.taj_level_combo.addItem(_key, _key)
        top.addWidget(self.taj_level_combo)
        top.addWidget(QLabel("Index:"))
        self.taj_index_spin = QSpinBox()
        self.taj_index_spin.setRange(1, 12)
        top.addWidget(self.taj_index_spin)
        self.taj_find_btn = QPushButton("Find Tajaka Chart")
        self.taj_find_btn.clicked.connect(self._on_tajaka_find)
        top.addWidget(self.taj_find_btn)
        top.addStretch()
        layout.addLayout(top)

        self.taj_info = QLabel("")
        self.taj_info.setStyleSheet(f"color: {ACCENT}; font-weight: bold;")
        layout.addWidget(self.taj_info)

        self.taj_chart_table = QTableWidget()
        self.taj_chart_table.setAlternatingRowColors(True)
        layout.addWidget(self.taj_chart_table, stretch=1)

        self.taj_harsha_table = QTableWidget()
        self.taj_harsha_table.setAlternatingRowColors(True)
        layout.addWidget(self.taj_harsha_table)

        self.taj_patyayini_table = QTableWidget()
        self.taj_patyayini_table.setAlternatingRowColors(True)
        layout.addWidget(self.taj_patyayini_table, stretch=1)

        self.taj_mudda_table = QTableWidget()
        self.taj_mudda_table.setAlternatingRowColors(True)
        layout.addWidget(self.taj_mudda_table, stretch=1)

        layout.addWidget(QLabel("Tajaka Yogas"))
        self.taj_yoga_table = QTableWidget()
        self.taj_yoga_table.setAlternatingRowColors(True)
        layout.addWidget(self.taj_yoga_table, stretch=1)

        # Tithi Pravesha section
        self.tp_label = QLabel("Tithi Pravesha — Annual Tithi-Solar Return")
        self.tp_label.setStyleSheet(f"color: {ACCENT}; font-weight: bold; margin-top: 8px;")
        layout.addWidget(self.tp_label)

        self.tp_table = QTableWidget()
        self.tp_table.setAlternatingRowColors(True)
        layout.addWidget(self.tp_table)

        # Progressions section
        self.prog_label = QLabel("Secondary Progressions (1 day = 1 year)")
        self.prog_label.setStyleSheet(f"color: {ACCENT}; font-weight: bold; margin-top: 8px;")
        layout.addWidget(self.prog_label)

        self.prog_table = QTableWidget()
        self.prog_table.setAlternatingRowColors(True)
        layout.addWidget(self.prog_table)

        outer.addWidget(scroll)
        scroll.setWidget(inner)
        return w

    def _populate_tithi_pravesha(self, cd: ChartData):
        from jhora.calc.tithi_pravesha import TithiPraveshaCalculator
        from jhora.types.rasi import Rasi
        tp = TithiPraveshaCalculator(cd)
        now_year = datetime.now().year
        entries = tp.compute_range(now_year - 1, now_year + 1)

        headers = ["Year", "Date (UT)", "Lagna", "Sun", "Moon", "Tithi Angle"]
        self.tp_table.setColumnCount(len(headers))
        self.tp_table.setHorizontalHeaderLabels(headers)
        self.tp_table.setRowCount(len(entries))
        self.tp_table.horizontalHeader().setSectionResizeMode(QHeaderView.ResizeMode.ResizeToContents)
        for i, e in enumerate(entries):
            if e.chart is None:
                continue
            lagna = Rasi.from_longitude(e.chart.ascendant).short_name
            sun_r = Rasi.from_longitude(e.chart.planet(Graha.SUN).longitude).short_name
            moon_r = Rasi.from_longitude(e.chart.planet(Graha.MOON).longitude).short_name
            m = e.chart.planet(Graha.MOON).longitude
            s = e.chart.planet(Graha.SUN).longitude
            a = (m - s) % 360
            row = [str(e.year), e.event_date, lagna, sun_r, moon_r, f"{a:.2f}°"]
            for j, val in enumerate(row):
                item = QTableWidgetItem(val)
                item.setFlags(item.flags() & ~Qt.ItemFlag.ItemIsEditable)
                self.tp_table.setItem(i, j, item)
        self.tp_table.resizeColumnsToContents()
        self._fit_table_height(self.tp_table)

    def _populate_progressions(self, cd: ChartData):
        from jhora.calc.progressions import ProgressionCalculator
        from jhora.types.rasi import Rasi
        pc = ProgressionCalculator(cd)
        age = (datetime.now() - cd.birth_date).total_seconds() / (365.25 * 86400)
        sec = pc.secondary(target_age=age)

        headers = ["Planet", "Natal Sign", "Progressed Sign", "Change"]
        self.prog_table.setColumnCount(len(headers))
        self.prog_table.setHorizontalHeaderLabels(headers)
        self.prog_table.setRowCount(9)
        self.prog_table.horizontalHeader().setSectionResizeMode(QHeaderView.ResizeMode.ResizeToContents)
        for i, g in enumerate([Graha.SUN, Graha.MOON, Graha.MARS, Graha.MERCURY,
                               Graha.JUPITER, Graha.VENUS, Graha.SATURN,
                               Graha.RAHU, Graha.KETU]):
            np = cd.planet(g)
            nr = Rasi.from_longitude(np.longitude).short_name
            if sec.chart:
                pp = sec.chart.planet(g)
                pr = Rasi.from_longitude(pp.longitude).short_name
                moved = "✓" if nr != pr else ""
            else:
                pr, moved = "?", ""
            for j, val in enumerate([g.full_name, f"{nr} {np.longitude:.1f}°",
                                     f"{pr} {pp.longitude:.1f}°" if sec.chart else "",
                                     moved]):
                item = QTableWidgetItem(val)
                item.setFlags(item.flags() & ~Qt.ItemFlag.ItemIsEditable)
                self.prog_table.setItem(i, j, item)
        self.prog_table.resizeColumnsToContents()
        self._fit_table_height(self.prog_table)

    def _on_tajaka_find(self):
        if not self.chart_data:
            return
        from jhora.calc.tajaka import (TajakaLevel, build_tajaka_level_chart,
                                       compute_harsha_bala,
                                       compute_mudda_dasa,
                                       compute_patyayini_dasa)
        try:
            target_year = int(self.taj_year_combo.currentText().strip())
        except ValueError:
            return

        level_map = {
            "annual": TajakaLevel.ANNUAL, "monthly": TajakaLevel.MONTHLY,
            "2.5-day": TajakaLevel.TWO_AND_HALF_DAY,
            "5-hr": TajakaLevel.FIVE_HOUR,
            "25-min": TajakaLevel.TWENTY_FIVE_MIN,
            "2-min": TajakaLevel.TWO_MIN,
        }
        level = level_map.get(self.taj_level_combo.currentData(), TajakaLevel.ANNUAL)
        index = max(1, min(self.taj_index_spin.value(), level.periods_per_year))

        cb = ChartBuilder(self.builder.swe)
        try:
            taj = build_tajaka_level_chart(self.builder.swe, cb, self.chart_data,
                                           target_year, level, index)
        except ValueError:
            return
        chart = taj.chart

        y, m, d, h = self.builder.swe.revjul(taj.varsha_pravesh_jd)
        my, mm, md, mh = self.builder.swe.revjul(taj.moment_jd)
        muntha_name = ["Ar", "Ta", "Ge", "Cn", "Le", "Vi",
                        "Li", "Sc", "Sg", "Cp", "Aq", "Pi"][taj.muntha_sign]
        self.taj_info.setText(
            f"Anchor (varsha pravesh): {int(y)}-{int(m):02d}-{int(d):02d} {h:.2f}h UT  |  "
            f"{level.label} #{taj.index}: {int(my)}-{int(mm):02d}-{int(md):02d} {mh:.2f}h UT  |  "
            f"Year {taj.year_index}  |  Muntha: {muntha_name} ({taj.muntha_sign})"
        )

        headers = ["Graha", "Longitude", "Sign", "Nakshatra", "Pada"]
        rows = []
        for g in [Graha.SUN, Graha.MOON, Graha.MARS, Graha.MERCURY,
                   Graha.JUPITER, Graha.VENUS, Graha.SATURN, Graha.RAHU, Graha.KETU]:
            p = chart.planets[g]
            rows.append([
                g.short_name, f"{p.longitude:.2f}°",
                p.rasi_name, p.nakshatra_name, str(p.nakshatra_pada),
            ])
        self._fill_table(self.taj_chart_table, headers, rows)

        hb = compute_harsha_bala(chart, taj.varsha_pravesh_jd)
        hb_headers = ["Planet", "Score"]
        hb_rows = []
        for g in [Graha.SUN, Graha.MOON, Graha.MARS, Graha.MERCURY,
                   Graha.JUPITER, Graha.VENUS, Graha.SATURN]:
            hb_rows.append([g.short_name, str(hb.get(g, 0))])
        self._fill_table(self.taj_harsha_table, hb_headers, hb_rows)

        periods = compute_patyayini_dasa(chart.planets, chart.ascendant, taj.varsha_pravesh_jd)
        pd_headers = ["Lord", "Days", "Start JD", "End JD"]
        pd_rows = []
        for p in periods:
            pd_rows.append([
                p.lord_name, f"{p.duration_years * 365:.2f}",
                f"{p.start_jd:.4f}", f"{p.end_jd:.4f}",
            ])
        self._fill_table(self.taj_patyayini_table, pd_headers, pd_rows)

        md = compute_mudda_dasa(
            self.chart_data.moon.longitude, taj.year_index - 1, taj.varsha_pravesh_jd,
        )
        md_headers = ["Lord", "Days", "Start JD", "End JD"]
        md_rows = []
        for p in md:
            md_rows.append([
                p.lord_name, f"{p.duration_years * 365:.2f}",
                f"{p.start_jd:.4f}", f"{p.end_jd:.4f}",
            ])
        self._fill_table(self.taj_mudda_table, md_headers, md_rows)

        from jhora.calc.tajaka_yoga import tajaka_yogas
        yogas = tajaka_yogas(chart)
        yg_headers = ["Yoga", "Planets", "Detail"]
        yg_rows = []
        for r in yogas.ithasalas:
            flags = []
            if r.manahoo_by:
                flags.append(f"Manahoo by {r.manahoo_by.full_name}")
            if r.radda:
                flags.append("Radda")
            if r.kamboola:
                flags.append("Kamboola")
            yg_rows.append([f"Ithasala ({r.itype})",
                            f"{r.g1.short_name}–{r.g2.short_name}",
                            "; ".join(flags)])
        for a, b in yogas.eesarphas:
            yg_rows.append(["Eesarpha", f"{a.short_name}–{b.short_name}", ""])
        for a, b, m in yogas.naktas:
            yg_rows.append(["Nakta",
                            f"{a.short_name}–{b.short_name} via {m.short_name}",
                            ""])
        for a, b, m in yogas.yamayas:
            yg_rows.append(["Yamaya",
                            f"{a.short_name}–{b.short_name} via {m.short_name}",
                            ""])
        if yogas.ishkavala:
            yg_rows.append(["Ishkavala", "all", "kendras + panapharas"])
        if yogas.induvara:
            yg_rows.append(["Induvara", "all", "apoklimas only"])
        for ll, x in yogas.khallasaras:
            yg_rows.append(["Khallasara",
                            f"{ll.short_name} blocks {x.short_name}", ""])
        self._fill_table(self.taj_yoga_table, yg_headers, yg_rows)
        for _t in (self.taj_chart_table, self.taj_harsha_table,
                   self.taj_patyayini_table, self.taj_mudda_table,
                   self.taj_yoga_table):
            self._fit_table_height(_t)

    # --- Kuta / Matchmaking tab ---

    def _build_kuta_tab(self):
        w = QWidget()
        layout = QVBoxLayout(w)
        layout.setContentsMargins(8, 8, 8, 8)
        layout.setSpacing(8)

        # Girl inputs
        girl_group = QGroupBox("Girl (or use current chart)")
        gg = QHBoxLayout(girl_group)
        gg.addWidget(QLabel("Date:"))
        self.kuta_girl_date = QDateEdit()
        self.kuta_girl_date.setCalendarPopup(True)
        self.kuta_girl_date.setDate(QDate(2000, 1, 1))
        gg.addWidget(self.kuta_girl_date)
        gg.addWidget(QLabel("Time:"))
        self.kuta_girl_time = QTimeEdit()
        self.kuta_girl_time.setTime(QTime(12, 0))
        gg.addWidget(self.kuta_girl_time)
        gg.addWidget(QLabel("TZ:"))
        self.kuta_girl_tz = QLineEdit("+0530")
        self.kuta_girl_tz.setMaximumWidth(80)
        gg.addWidget(self.kuta_girl_tz)
        gg.addWidget(QLabel("Lat:"))
        self.kuta_girl_lat = QLineEdit("13.08")
        self.kuta_girl_lat.setMaximumWidth(80)
        gg.addWidget(self.kuta_girl_lat)
        gg.addWidget(QLabel("Lon:"))
        self.kuta_girl_lon = QLineEdit("80.27")
        self.kuta_girl_lon.setMaximumWidth(80)
        gg.addWidget(self.kuta_girl_lon)
        layout.addWidget(girl_group)

        # Boy inputs
        boy_group = QGroupBox("Boy")
        bg = QHBoxLayout(boy_group)
        bg.addWidget(QLabel("Date:"))
        self.kuta_boy_date = QDateEdit()
        self.kuta_boy_date.setCalendarPopup(True)
        self.kuta_boy_date.setDate(QDate(2000, 1, 1))
        bg.addWidget(self.kuta_boy_date)
        bg.addWidget(QLabel("Time:"))
        self.kuta_boy_time = QTimeEdit()
        self.kuta_boy_time.setTime(QTime(12, 0))
        bg.addWidget(self.kuta_boy_time)
        bg.addWidget(QLabel("TZ:"))
        self.kuta_boy_tz = QLineEdit("+0530")
        self.kuta_boy_tz.setMaximumWidth(80)
        bg.addWidget(self.kuta_boy_tz)
        bg.addWidget(QLabel("Lat:"))
        self.kuta_boy_lat = QLineEdit("13.08")
        self.kuta_boy_lat.setMaximumWidth(80)
        bg.addWidget(self.kuta_boy_lat)
        bg.addWidget(QLabel("Lon:"))
        self.kuta_boy_lon = QLineEdit("80.27")
        self.kuta_boy_lon.setMaximumWidth(80)
        bg.addWidget(self.kuta_boy_lon)
        layout.addWidget(boy_group)

        # Scoring system toggle
        system_row = QHBoxLayout()
        system_row.addWidget(QLabel("Scoring system:"))
        self.kuta_system_combo = QComboBox()
        self.kuta_system_combo.addItems(["10 Porutham (19 pts)", "Ashta Koota (36 pts)"])
        system_row.addWidget(self.kuta_system_combo)
        system_row.addStretch()
        layout.addLayout(system_row)

        match_row = QHBoxLayout()
        self.kuta_match_btn = QPushButton("Compute Match")
        self.kuta_match_btn.clicked.connect(self._on_kuta_match)
        match_row.addWidget(self.kuta_match_btn)
        self.kuta_score_label = QLabel("")
        self.kuta_score_label.setStyleSheet(f"color: {ACCENT}; font-weight: bold; font-size: 14px;")
        match_row.addWidget(self.kuta_score_label)
        match_row.addStretch()
        layout.addLayout(match_row)

        self.kuta_table = QTableWidget()
        self.kuta_table.setAlternatingRowColors(True)
        layout.addWidget(self.kuta_table, stretch=1)

        self.kuta_detail = QTextEdit()
        self.kuta_detail.setReadOnly(True)
        self.kuta_detail.setMaximumHeight(160)
        apply_output_font(self.kuta_detail)
        layout.addWidget(self.kuta_detail)

        return w

    def _build_prasna_tab(self):
        from jhora.calc.prasna import PrasnaMode

        w = QWidget()
        layout = QVBoxLayout(w)
        layout.setContentsMargins(8, 8, 8, 8)
        layout.setSpacing(8)

        # Mode + number row
        input_row = QHBoxLayout()
        input_row.addWidget(QLabel("Mode:"))
        self.prasna_mode_combo = QComboBox()
        for pm in PrasnaMode:
            self.prasna_mode_combo.addItem(f"{pm.label} (1-{pm.max_number})", pm)
        self.prasna_mode_combo.currentIndexChanged.connect(self._on_prasna_mode_changed)
        input_row.addWidget(self.prasna_mode_combo)

        input_row.addWidget(QLabel("Number:"))
        self.prasna_number_input = QLineEdit()
        self.prasna_number_input.setPlaceholderText("1-108")
        self.prasna_number_input.setMaximumWidth(100)
        input_row.addWidget(self.prasna_number_input)

        self.prasna_calc_btn = QPushButton("Compute")
        self.prasna_calc_btn.clicked.connect(self._on_prasna_compute)
        input_row.addWidget(self.prasna_calc_btn)

        self.prasna_table_btn = QPushButton("Show All")
        self.prasna_table_btn.clicked.connect(self._on_prasna_show_all)
        input_row.addWidget(self.prasna_table_btn)

        input_row.addStretch()
        layout.addLayout(input_row)

        # Result label
        self.prasna_result_label = QLabel("")
        self.prasna_result_label.setWordWrap(True)
        self.prasna_result_label.setStyleSheet(
            f"color: {ACCENT}; font-weight: bold; font-size: 14px;"
            f" padding: 8px; background-color: {BG2}; border-radius: 4px;"
        )
        layout.addWidget(self.prasna_result_label)

        # Detail text
        self.prasna_detail = QTextEdit()
        self.prasna_detail.setReadOnly(True)
        self.prasna_detail.setMaximumHeight(150)
        apply_output_font(self.prasna_detail)
        layout.addWidget(self.prasna_detail)

        # All positions table
        self.prasna_table = QTableWidget()
        self.prasna_table.setAlternatingRowColors(True)
        layout.addWidget(self.prasna_table, stretch=1)

        return w

    def _on_prasna_mode_changed(self, index: int):
        pm = self.prasna_mode_combo.currentData()
        self.prasna_number_input.setPlaceholderText(f"1-{pm.max_number}")

    def _on_prasna_compute(self):
        from jhora.calc.prasna import PrasnaMode, compute_prasna

        pm = self.prasna_mode_combo.currentData()
        try:
            n = int(self.prasna_number_input.text().strip())
        except (ValueError, AttributeError):
            QMessageBox.warning(self, "Input Error", f"Enter a number between 1 and {pm.max_number}")
            return

        try:
            r = compute_prasna(n, pm)
        except ValueError as e:
            QMessageBox.warning(self, "Input Error", str(e))
            return

        lines = [
            f"Prasna Lagna: {r.prasna_lagna:.4f}°",
            f"Rasi: {r.rasi.short_name} ({r.rasi.full_name})",
            f"Nakshatra: {r.nakshatra.name.replace('_', ' ').title()} — Pada {r.nakshatra_pada}",
        ]
        if r.navamsa_rasi:
            lines.append(f"Navamsa Rasi: {r.navamsa_rasi.short_name} ({r.navamsa_rasi.full_name})")
        if r.sub_lord:
            lines.append(f"Sub Lord: {r.sub_lord.name.title()}")
        lines.append(f"")
        lines.append(r.description)

        self.prasna_result_label.setText(
            f"Prasna Lagna: {r.prasna_lagna:.4f}° — {r.rasi.short_name} — "
            f"{r.nakshatra.name.replace('_', ' ').title()}"
        )
        self.prasna_detail.setText("\n".join(lines))

        # Clear table
        self.prasna_table.setRowCount(0)

    def _on_prasna_show_all(self):
        from jhora.calc.prasna import PrasnaMode, all_prasna_results

        pm = self.prasna_mode_combo.currentData()
        results = all_prasna_results(pm)

        headers = ["#", "PL (°)", "Rasi", "Deg"]
        if pm == PrasnaMode.MODE_108:
            headers.append("Navamsa")
        elif pm == PrasnaMode.MODE_249:
            headers.append("Nakshatra")
            headers.append("Sub")
        elif pm == PrasnaMode.NADI:
            headers.append("Nadyamsa")

        self.prasna_table.setColumnCount(len(headers))
        self.prasna_table.setHorizontalHeaderLabels(headers)
        self.prasna_table.setRowCount(len(results))

        for i, r in enumerate(results):
            self.prasna_table.setItem(i, 0, QTableWidgetItem(str(r.number)))
            self.prasna_table.setItem(i, 1, QTableWidgetItem(f"{r.prasna_lagna:.4f}"))
            self.prasna_table.setItem(i, 2, QTableWidgetItem(r.rasi.short_name))
            self.prasna_table.setItem(i, 3, QTableWidgetItem(f"{r.degrees_in_rasi:.2f}"))
            col = 4
            if pm == PrasnaMode.MODE_108:
                self.prasna_table.setItem(i, col, QTableWidgetItem(
                    r.navamsa_rasi.short_name if r.navamsa_rasi else ""
                ))
            elif pm == PrasnaMode.MODE_249:
                self.prasna_table.setItem(i, col, QTableWidgetItem(
                    r.nakshatra.name.replace("_", " ").title()
                ))
                self.prasna_table.setItem(i, col + 1, QTableWidgetItem(
                    r.sub_lord.name.title() if r.sub_lord else ""
                ))
            elif pm == PrasnaMode.NADI:
                self.prasna_table.setItem(i, col, QTableWidgetItem(str(i + 1)))

        self.prasna_table.resizeColumnsToContents()
        self.statusBar().showMessage(f"Showing all {len(results)} positions for {pm.label}")

    def _build_muhurta_tab(self):
        from jhora.calc.muhurta import MuhurtaTask

        w = QWidget()
        layout = QVBoxLayout(w)
        layout.setContentsMargins(8, 8, 8, 8)
        layout.setSpacing(8)

        # Input form
        form = QFormLayout()
        form.setSpacing(6)

        self.muhurta_task_combo = QComboBox()
        for t in MuhurtaTask:
            self.muhurta_task_combo.addItem(t.label, t)
        form.addRow("Task:", self.muhurta_task_combo)

        self.muhurta_date = QDateEdit()
        self.muhurta_date.setCalendarPopup(True)
        self.muhurta_date.setDate(self.date_input.date())
        form.addRow("Date:", self.muhurta_date)

        self.muhurta_time = QTimeEdit()
        self.muhurta_time.setDisplayFormat("HH:mm")
        self.muhurta_time.setTime(self.time_input.time())
        form.addRow("Time:", self.muhurta_time)

        self.muhurta_tz = QLineEdit()
        self.muhurta_tz.setPlaceholderText("-2.0 or +0530")
        self.muhurta_tz.setText(self.tz_input.text() or "-2.0")
        form.addRow("TZ:", self.muhurta_tz)

        self.muhurta_lat = QLineEdit()
        self.muhurta_lat.setPlaceholderText("13.08")
        self.muhurta_lat.setText(self.lat_input.text() or "13.08")
        form.addRow("Lat:", self.muhurta_lat)

        self.muhurta_lon = QLineEdit()
        self.muhurta_lon.setPlaceholderText("80.27")
        self.muhurta_lon.setText(self.lon_input.text() or "80.27")
        form.addRow("Lon:", self.muhurta_lon)

        layout.addLayout(form)

        # Buttons row
        btn_row = QHBoxLayout()
        self.muhurta_eval_btn = QPushButton("Evaluate")
        self.muhurta_eval_btn.clicked.connect(self._on_muhurta_evaluate)
        btn_row.addWidget(self.muhurta_eval_btn)

        self.muhurta_find_btn = QPushButton("Find Auspicious Times")
        self.muhurta_find_btn.clicked.connect(self._on_muhurta_find)
        btn_row.addWidget(self.muhurta_find_btn)

        self.muhurta_choghadiya_btn = QPushButton("Choghadiya")
        self.muhurta_choghadiya_btn.clicked.connect(self._on_muhurta_choghadiya)
        btn_row.addWidget(self.muhurta_choghadiya_btn)

        self.muhurta_hora_btn = QPushButton("Hora")
        self.muhurta_hora_btn.clicked.connect(self._on_muhurta_hora)
        btn_row.addWidget(self.muhurta_hora_btn)

        self.muhurta_adjuncts_btn = QPushButton("Adjuncts")
        self.muhurta_adjuncts_btn.clicked.connect(self._on_muhurta_adjuncts)
        btn_row.addWidget(self.muhurta_adjuncts_btn)

        self.muhurta_best_spin = QComboBox()
        self.muhurta_best_spin.addItems(["5", "10", "20", "All"])
        self.muhurta_best_spin.setCurrentIndex(0)
        btn_row.addWidget(QLabel("Show Top:"))
        btn_row.addWidget(self.muhurta_best_spin)
        btn_row.addStretch()
        layout.addLayout(btn_row)

        # Result label
        self.muhurta_result = QLabel("")
        self.muhurta_result.setWordWrap(True)
        self.muhurta_result.setStyleSheet(
            f"color: {ACCENT}; font-weight: bold; font-size: 14px;"
            f" padding: 8px; background-color: {BG2}; border-radius: 4px;"
        )
        layout.addWidget(self.muhurta_result)

        # Detail text
        self.muhurta_detail = QTextEdit()
        self.muhurta_detail.setReadOnly(True)
        self.muhurta_detail.setMaximumHeight(160)
        apply_output_font(self.muhurta_detail)
        layout.addWidget(self.muhurta_detail)

        # Results table
        self.muhurta_table = QTableWidget()
        self.muhurta_table.setAlternatingRowColors(True)
        layout.addWidget(self.muhurta_table, stretch=1)

        return w

    def _get_muhurta_inputs(self):
        from datetime import datetime

        from jhora.charts.chart import ChartBuilder

        qd = self.muhurta_date.date()
        qt = self.muhurta_time.time()
        dt = datetime(qd.year(), qd.month(), qd.day(),
                      qt.hour(), qt.minute(), 0)
        raw_tz = ChartBuilder._parse_tz(self.muhurta_tz.text().strip(), dt)
        tz_offset = -raw_tz if raw_tz < 0 else raw_tz
        lat = float(self.muhurta_lat.text().strip())
        lon = float(self.muhurta_lon.text().strip())
        return dt, tz_offset, lat, lon

    def _on_muhurta_evaluate(self):
        from jhora.calc.muhurta import MuhurtaTask, evaluate_time

        try:
            dt, tz_offset, lat, lon = self._get_muhurta_inputs()
        except (ValueError, AttributeError) as e:
            QMessageBox.warning(self, "Input Error", f"Invalid input: {e}")
            return

        task = self.muhurta_task_combo.currentData()
        r = evaluate_time(dt, lat, lon, tz_offset, task)

        status = "AUSPICIOUS" if r.is_good else "INAUSPICIOUS"
        color = "#00ff88" if r.is_good else "#ff6666"
        self.muhurta_result.setText(
            f'<span style="color:{color}">[{status}]</span> '
            f'Score: <b>{r.score:.2f}</b> / 1.00 — {task.label}'
        )

        self.muhurta_table.setRowCount(0)

        lines = []
        p = r.panchanga
        t_s = "✓" if r.tithi_ok else "✗"
        v_s = "✓" if r.weekday_ok else "✗"
        n_s = "✓" if r.nakshatra_ok else "✗"
        l_s = "✓" if r.lagna_ok else "✗"

        lines.append(f"Tithi: {p.tithi.name} {t_s}  |  Vara: {p.weekday_name} {v_s}")
        lines.append(f"Nakshatra: {p.nakshatra.name.replace('_', ' ').title()} {n_s}")
        lines.append(f"Yoga: index {p.yoga_index}  |  Karana: index {p.karana_index}")
        lines.append(f"Lagna: {r.lagna_rasi.short_name} {l_s}")

        if r.in_abhijit:
            lines.append("★ Abhijit Muhurta! (48-min window around noon)")

        for ip in r.inauspicious_periods:
            s_utc = ((ip.start + 0.5) - int(ip.start + 0.5)) * 24
            e_utc = ((ip.end + 0.5) - int(ip.end + 0.5)) * 24
            s_loc = (s_utc + tz_offset) % 24
            e_loc = (e_utc + tz_offset) % 24
            lines.append(f"{ip.kind}: {s_loc:.1f}h-{e_loc:.1f}h")

        if r.score_detail and r.score_detail != "All good":
            lines.append(f"\nIssues: {r.score_detail}")

        self.muhurta_detail.setText("\n".join(lines))

    def _on_muhurta_find(self):
        from jhora.calc.muhurta import MuhurtaTask, find_muhurta

        try:
            dt, tz_offset, lat, lon = self._get_muhurta_inputs()
        except (ValueError, AttributeError) as e:
            QMessageBox.warning(self, "Input Error", f"Invalid input: {e}")
            return

        task = self.muhurta_task_combo.currentData()
        results = find_muhurta(dt, lat, lon, tz_offset, task, step_minutes=10)

        top_text = self.muhurta_best_spin.currentText()
        if top_text == "All":
            results = results
        else:
            results = results[:int(top_text)]

        headers = ["Time", "Score", "Tithi", "Vara", "Nakshatra", "Lagna", "Abhijit"]
        self.muhurta_table.setColumnCount(len(headers))
        self.muhurta_table.setHorizontalHeaderLabels(headers)
        self.muhurta_table.setRowCount(len(results))

        for i, r in enumerate(results):
            time_str = r.datetime.strftime("%H:%M")
            score_str = f"{r.score:.2f}"
            ti = f"{'✓' if r.tithi_ok else '✗'} {r.panchanga.tithi.name}"
            vr = f"{'✓' if r.weekday_ok else '✗'} {r.panchanga.weekday_name}"
            nk = f"{'✓' if r.nakshatra_ok else '✗'} {r.panchanga.nakshatra.name.replace('_', ' ').title()}"
            lg = f"{'✓' if r.lagna_ok else '✗'} {r.lagna_rasi.short_name}"
            ab = "★" if r.in_abhijit else ""

            self.muhurta_table.setItem(i, 0, QTableWidgetItem(time_str))
            self.muhurta_table.setItem(i, 1, QTableWidgetItem(score_str))
            self.muhurta_table.setItem(i, 2, QTableWidgetItem(ti))
            self.muhurta_table.setItem(i, 3, QTableWidgetItem(vr))
            self.muhurta_table.setItem(i, 4, QTableWidgetItem(nk))
            self.muhurta_table.setItem(i, 5, QTableWidgetItem(lg))
            self.muhurta_table.setItem(i, 6, QTableWidgetItem(ab))

        self.muhurta_table.resizeColumnsToContents()

        self.muhurta_result.setText(
            f"Found <b>{len(results)}</b> times  |  "
            f"Best score: <b>{results[0].score:.2f}</b> — "
            f"{self.muhurta_date.date().toString('yyyy-MM-dd')}"
        )

    def _on_muhurta_choghadiya(self):
        from datetime import datetime

        from jhora.calc.choghadiya import choghadiya_day

        try:
            dt, tz_offset, lat, lon = self._get_muhurta_inputs()
        except (ValueError, AttributeError) as e:
            QMessageBox.warning(self, "Input Error", f"Invalid input: {e}")
            return

        cd = choghadiya_day(dt, lat, lon, tz_offset)

        headers = ["#", "Type", "Slot", "Rating", "Lord", "Start", "End"]
        self.muhurta_table.setColumnCount(len(headers))
        self.muhurta_table.setHorizontalHeaderLabels(headers)
        self.muhurta_table.setRowCount(16)

        now = datetime.now()
        is_today = dt.date() == now.date()
        current = cd.current_slot(now) if is_today else None

        color_map = {"Good": "#00ff88", "Bad": "#ff6666", "Neutral": "#ffcc00"}

        for idx, slot in enumerate(cd.day_slots + cd.night_slots):
            row = idx
            is_current = current is not None and slot is current
            slot_label = f"▶ {slot.name}" if is_current else slot.name
            color = color_map.get(slot.rating, "#ffffff")
            items = [
                QTableWidgetItem(str(row + 1)),
                QTableWidgetItem("Night" if slot.is_night else "Day"),
                QTableWidgetItem(slot_label),
                QTableWidgetItem(slot.rating),
                QTableWidgetItem(slot.lord.name),
                QTableWidgetItem(slot.start.strftime("%H:%M")),
                QTableWidgetItem(slot.end.strftime("%H:%M")),
            ]
            if is_current:
                for item in items:
                    item.setForeground(QColor("#000000"))
                    item.setBackground(QColor(color))
            else:
                for item in items:
                    item.setForeground(QColor(color))
            for col, item in enumerate(items):
                self.muhurta_table.setItem(row, col, item)

        self.muhurta_table.resizeColumnsToContents()

        self.muhurta_result.setText(
            f"Choghadiya — {cd.date.strftime('%A %d %B %Y')}  "
            f"({lat:.2f}°, {lon:.2f}°)  |  "
            f"Day slot ≈ {cd.day_slots[0].duration_minutes:.0f} min, "
            f"Night slot ≈ {cd.night_slots[0].duration_minutes:.0f} min"
        )
        if current:
            remaining = (current.end - now).total_seconds() / 60.0
            self.muhurta_detail.setText(
                f"Current: {current.name} ({current.rating}) — "
                f"{remaining:.0f} min remaining (ends {current.end.strftime('%H:%M')})"
            )
        else:
            self.muhurta_detail.setText(
                "Day slots are sunrise→sunset; night slots sunset→next sunrise. "
                "Green = Good, Yellow = Neutral, Red = Bad."
            )

    def _on_muhurta_hora(self):
        from datetime import datetime

        from jhora.calc.hora import current_hora, hora_slots, WEEKDAY_LORD

        try:
            dt, tz_offset, lat, lon = self._get_muhurta_inputs()
        except (ValueError, AttributeError) as e:
            QMessageBox.warning(self, "Input Error", f"Invalid input: {e}")
            return

        slots = hora_slots(dt, lat, lon, tz_offset)
        now = datetime.now()
        is_today = dt.date() == now.date()
        current = current_hora(now, lat, lon, tz_offset) if is_today else None

        headers = ["#", "Part", "Lord", "Start", "End"]
        self.muhurta_table.setColumnCount(len(headers))
        self.muhurta_table.setHorizontalHeaderLabels(headers)
        self.muhurta_table.setRowCount(len(slots))

        for row, slot in enumerate(slots):
            is_current = current is not None and slot is current
            lord_label = f"▶ {slot.lord_name}" if is_current else slot.lord_name
            items = [
                QTableWidgetItem(str(slot.index + 1)),
                QTableWidgetItem(slot.part),
                QTableWidgetItem(lord_label),
                QTableWidgetItem(slot.start.strftime("%H:%M")),
                QTableWidgetItem(slot.end.strftime("%H:%M")),
            ]
            if is_current:
                for item in items:
                    item.setForeground(QColor("#000000"))
                    item.setBackground(QColor("#ffcc00"))
            for col, item in enumerate(items):
                self.muhurta_table.setItem(row, col, item)

        self.muhurta_table.resizeColumnsToContents()

        wd = (dt.weekday() + 1) % 7
        self.muhurta_result.setText(
            f"Hora — {dt.strftime('%A %d %B %Y')}  ({lat:.2f}°, {lon:.2f}°)  |  "
            f"day lord {WEEKDAY_LORD[wd].full_name}")
        if current:
            remaining = (current.end - now).total_seconds() / 60.0
            self.muhurta_detail.setText(
                f"Current: {current.lord_name} hora ({current.part}) — "
                f"{remaining:.0f} min remaining (ends {current.end.strftime('%H:%M')})"
            )
        else:
            self.muhurta_detail.setText(
                "24 planetary hours: 12 day (sunrise→sunset) + 12 night "
                "(sunset→next sunrise), in Chaldean order from the weekday lord."
            )

    def _on_muhurta_adjuncts(self):
        from jhora.calc.muhurta import (
            Tara, compute_adjuncts, _datetime_to_jd, _sunrise_sunset,
        )
        from jhora.types.nakshatra import Nakshatra

        try:
            dt, tz_offset, lat, lon = self._get_muhurta_inputs()
        except (ValueError, AttributeError) as e:
            QMessageBox.warning(self, "Input Error", f"Invalid input: {e}")
            return

        janma = None
        janma_source = "no saved birth chart"
        chart = getattr(self, "chart_data", None)
        if chart is not None:
            try:
                janma, _pada = Nakshatra.from_longitude(chart.moon.longitude)
                janma_source = "saved birth chart Moon"
            except Exception:
                janma = None

        info = compute_adjuncts(dt, lat, lon, tz_offset, janma)
        base_jd = _datetime_to_jd(dt.replace(hour=0, minute=0, second=0, microsecond=0),
                                  tz_offset)
        sunrise, sunset = _sunrise_sunset(dt, lat, lon, tz_offset)

        def _hhmm(jd_value: float) -> str:
            total = int(round((((jd_value - base_jd) * 24.0) % 24.0) * 60.0)) % (24 * 60)
            return f"{total // 60:02d}:{total % 60:02d}"

        headers = ["Item", "Start", "End", "Detail"]
        rows = [
            ("Sunrise", _hhmm(sunrise), "", ""),
            ("Sunset", _hhmm(sunset), "", ""),
        ]
        for index, label in enumerate(("DurMuhurta1", "DurMuhurta2")):
            if index < len(info.durmuhurta):
                win = info.durmuhurta[index]
                rows.append((label, _hhmm(win.start), _hhmm(win.end), "avoid"))
            else:
                rows.append((label, "—", "—", ""))
        for index, label in enumerate(("Varjya1", "Varjya2")):
            if index < len(info.varjya):
                win = info.varjya[index]
                rows.append((label, _hhmm(win.start), _hhmm(win.end), "avoid"))
            else:
                rows.append((label, "—", "—", ""))
        for number, seg in enumerate(info.panchaka, start=1):
            rows.append((f"Panchaka {number}", _hhmm(seg.start), _hhmm(seg.end), seg.kind))

        self.muhurta_table.setColumnCount(len(headers))
        self.muhurta_table.setHorizontalHeaderLabels(headers)
        self.muhurta_table.setRowCount(len(rows))
        for row, (item, start, end, detail) in enumerate(rows):
            self.muhurta_table.setItem(row, 0, QTableWidgetItem(item))
            self.muhurta_table.setItem(row, 1, QTableWidgetItem(start))
            self.muhurta_table.setItem(row, 2, QTableWidgetItem(end))
            self.muhurta_table.setItem(row, 3, QTableWidgetItem(detail))
        self.muhurta_table.resizeColumnsToContents()

        if info.tara_bala is None:
            tara_line = "Tara Bala: unavailable (no Janma nakshatra)"
        elif info.tara_bala is Tara.JANMA:
            tara_line = f"Tara Bala: {info.tara_bala.value} (neutral)"
        elif info.tara_auspicious:
            tara_line = f"Tara Bala: {info.tara_bala.value} (auspicious)"
        else:
            tara_line = f"Tara Bala: {info.tara_bala.value} (inauspicious)"
        self.muhurta_detail.setText(
            f"Daily adjuncts — {dt.strftime('%Y-%m-%d')} ({lat:.2f}°, {lon:.2f}°)\n"
            f"Chandra Bala: {info.chandra_bala.value}\n"
            f"{tara_line}\n"
            f"Janma source: {janma_source}"
        )
        self.muhurta_result.setText(
            f"Muhurta adjuncts — {dt.strftime('%A %d %B %Y')}  "
            f"({lat:.2f}°, {lon:.2f}°)"
        )

    def _build_knowledge_tab(self):
        w = QWidget()
        layout = QVBoxLayout(w)
        layout.setContentsMargins(8, 8, 8, 8)
        layout.setSpacing(8)

        # Search row
        row = QHBoxLayout()
        self.kb_query = QLineEdit()
        self.kb_query.setPlaceholderText("Search Vedic astrology texts...")
        row.addWidget(self.kb_query, 1)

        self.kb_search_btn = QPushButton("Search")
        self.kb_search_btn.clicked.connect(self._on_kb_search)
        row.addWidget(self.kb_search_btn)

        self.kb_import_btn = QPushButton("Import books…")
        self.kb_import_btn.setToolTip(
            "Copy your own .txt textbooks into the personal library")
        self.kb_import_btn.clicked.connect(self._on_kb_import)
        row.addWidget(self.kb_import_btn)

        self.kb_max_spin = QComboBox()
        self.kb_max_spin.addItems(["5", "10", "20"])
        self.kb_max_spin.setCurrentIndex(0)
        row.addWidget(QLabel("Results:"))
        row.addWidget(self.kb_max_spin)
        layout.addLayout(row)

        # Sources info
        self.kb_source_label = QLabel("")
        self.kb_source_label.setStyleSheet(f"color: {DIM}; font-size: 11px;")
        layout.addWidget(self.kb_source_label)

        # Results list
        self.kb_results = QTextEdit()
        self.kb_results.setReadOnly(True)
        apply_output_font(self.kb_results)
        layout.addWidget(self.kb_results, stretch=1)

        return w

    def _on_kb_search(self):
        from jhora.interpreter.knowledge_base import KnowledgeBase

        query = self.kb_query.text().strip()
        if not query:
            return

        kb = KnowledgeBase()
        max_r = int(self.kb_max_spin.currentText())
        results = kb.search(query, max_results=max_r)

        self.kb_source_label.setText(
            f"Loaded {kb.loaded} sources  |  "
            f"Found {len(results)} matches for \"{query}\""
        )

        if not results:
            self.kb_results.setText("No results found.")
            return

        lines = []
        for i, r in enumerate(results, 1):
            lines.append(f"[{i}] {r['source']}  (score: {r['score']:.2f})")
            lines.append(f"    {r['excerpt'][:400]}")
            lines.append("")
        self.kb_results.setText("\n".join(lines))

    def _on_kb_import(self):
        from PyQt6.QtWidgets import QFileDialog
        from jhora.interpreter.knowledge_base import KnowledgeBase
        paths, _ = QFileDialog.getOpenFileNames(
            self, "Import textbook files", "", "Text files (*.txt)")
        if not paths:
            return
        res = KnowledgeBase().import_files(paths)
        QMessageBox.information(
            self, "Import books",
            f"Added {len(res['added'])}, skipped {len(res['skipped'])}.\n"
            f"Rebuild the Vector DB (AI tab) to make them searchable "
            f"by meaning.")
        self.kb_source_label.setText(
            f"Loaded {KnowledgeBase().loaded} sources")

    def _build_interpreter_tab(self):
        w = QWidget()
        layout = QVBoxLayout(w)
        layout.setContentsMargins(8, 8, 8, 8)
        layout.setSpacing(8)

        row = QHBoxLayout()
        self.int_style_combo = QComboBox()
        self.int_style_combo.addItems(["concise", "detailed"])
        row.addWidget(QLabel("Style:"))
        row.addWidget(self.int_style_combo)

        self.int_generate_btn = QPushButton("Generate Reading")
        self.int_generate_btn.clicked.connect(self._on_interpreter_generate)
        row.addWidget(self.int_generate_btn)
        row.addStretch()
        layout.addLayout(row)

        self.int_output = QTextEdit()
        self.int_output.setReadOnly(True)
        apply_output_font(self.int_output)
        layout.addWidget(self.int_output, stretch=1)

        return w

    def _on_interpreter_generate(self):
        from jhora.interpreter.engine import ChartInterpreter

        cd = self._get_chart_data()
        if cd is None:
            return

        style = self.int_style_combo.currentText()
        interpreter = ChartInterpreter()
        text = interpreter.interpret_text(cd, style=style)
        self.int_output.setText(text)

    def _build_points_tab(self):
        w = QWidget()
        layout = QVBoxLayout(w)
        layout.setContentsMargins(8, 8, 8, 8)
        layout.setSpacing(8)

        subs = QTabWidget()
        subs.addTab(self._points_page([
            ("Upagrahas", "pts_upagraha_table", 0),
        ]), "Upagrahas")
        subs.addTab(self._points_page([
            ("Sphutas (Prasna Marga auspicious points)", "pts_sphuta_table",
             0),
        ]), "Sphutas")
        subs.addTab(self._points_page([
            ("Special Points", "pts_special_table", 0),
        ]), "Special")
        subs.addTab(self._points_page([
            ("Panchadha Maitri (row → column)", "pts_maitri_table", 0),
        ]), "Maitri")
        subs.addTab(self._points_page([
            ("Marana Karaka Sthana (planets in death-houses)",
             "pts_marana_table", 120, 8),
            ("Vaiseshikamsa Ranks", "pts_vaiseshika_table", 150, 7),
            ("Planetary Wars (Graha Yuddha)", "pts_yuddha_table", 110, 7),
            ("Argala (Planetary Intervention)", "pts_argala_table", 180,
             9),
        ], horizontal=True), "Learning")
        subs.addTab(self._points_page([
            ("Birth Omens", "pts_omens_table", 110),
            ("Avakahada (Birth Identity)", "pts_avakahada_table", 170),
            ("Drishti (Parashara Aspects)", "pts_drishti_table", 170),
        ], horizontal=True), "Omens")
        layout.addWidget(subs, stretch=1)
        return w

    def _points_page(self, sections, horizontal=False):
        """One Points sub-tab: scrollable stack of (label, table) sections.

        Tables are created here and kept as same-named attributes so the
        populate path is untouched. Horizontal mode lays the sections
        side by side instead of stacked.
        """
        page = QWidget()
        outer = QVBoxLayout(page)
        outer.setContentsMargins(0, 0, 0, 0)
        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QFrame.Shape.NoFrame)
        scroll.viewport().setStyleSheet(f"background-color: {BG};")
        body = QWidget()
        if horizontal:
            layout = QHBoxLayout(body)
            for spec in sections:
                label, attr = spec[0], spec[1]
                stretch = spec[3] if len(spec) > 3 else 1
                col = QVBoxLayout()
                col.addWidget(QLabel(label))
                table = QTableWidget()
                table.setAlternatingRowColors(True)
                setattr(self, attr, table)
                col.addWidget(table, stretch=1)
                layout.addLayout(col, stretch=stretch)
        else:
            layout = QVBoxLayout(body)
            for spec in sections:
                label, attr, cap = spec[0], spec[1], spec[2]
                layout.addWidget(QLabel(label))
                table = QTableWidget()
                table.setAlternatingRowColors(True)
                if cap:
                    table.setMaximumHeight(cap)
                setattr(self, attr, table)
                layout.addWidget(table, stretch=1)
            layout.addStretch(1)
        layout.setContentsMargins(4, 4, 4, 4)
        layout.setSpacing(8)
        scroll.setWidget(body)
        outer.addWidget(scroll)
        return page

    def _populate_points_tab(self, cd: ChartData):
        import datetime as _dt

        from jhora.calc.maitri import GRAHAS as _MG, maitri_table
        from jhora.calc.special_points import (
            baadhaka_lord, baadhaka_sthana, drekkana_22,
            khara_navamsa_64, planets_in_mrityu_bhaga,
            planets_in_pushkara_bhaga, planets_in_pushkara_navamsa)
        from jhora.calc.sphuta import compute_sphutas, compute_yogi
        from jhora.calc.upagraha import (compute_solar_upagrahas,
                                         compute_temporal_upagrahas)

        # Upagrahas: solar always, temporal when sunrise resolves.
        upa_rows = [[u.name, f"{u.longitude:.2f}°", u.rasi, u.source]
                    for u in compute_solar_upagrahas(
                        cd.planet(Graha.SUN).longitude)]
        try:
            from jhora.calc.muhurta import _sunrise_sunset
            day = cd.birth_date.replace(hour=0, minute=0, second=0,
                                        microsecond=0)
            tz_offset = -ChartBuilder._parse_tz(cd.timezone, cd.birth_date)
            sr, ss = _sunrise_sunset(day, cd.latitude, cd.longitude,
                                     tz_offset)
            upa_rows += [[u.name, f"{u.longitude:.2f}°", u.rasi, u.source]
                         for u in compute_temporal_upagrahas(cd, sr, ss)]
        except Exception:
            pass
        self._fill_table(self.pts_upagraha_table,
                         ["Upagraha", "Longitude", "Rasi", "Source"],
                         upa_rows)

        # Sphutas need Gulika; fall back to solar-only points without it.
        lon = lambda g: cd.planet(g).longitude  # noqa: E731
        gulika = next((float(u[1].rstrip("°")) for u in upa_rows
                       if u[0] == "Gulika"), None)
        sph = compute_sphutas(
            lagna=cd.ascendant, sun=lon(Graha.SUN), moon=lon(Graha.MOON),
            mars=lon(Graha.MARS), jupiter=lon(Graha.JUPITER),
            venus=lon(Graha.VENUS), rahu=lon(Graha.RAHU),
            gulika=gulika if gulika is not None else 0.0)
        sph_rows = [[name, f"{val:.2f}°",
                     Rasi.from_longitude(val).short_name]
                    for name, val in sph.items()]
        yg = compute_yogi(lon(Graha.MOON), lon(Graha.SUN))
        sph_rows.append(["Yogi", yg["Yogi"], ""])
        self._fill_table(self.pts_sphuta_table,
                         ["Sphuta", "Longitude", "Rasi"], sph_rows)

        # Special points.
        lagna_rasi = int(cd.ascendant // 30) % 12
        badha = baadhaka_sthana(lagna_rasi)
        lons = {g: cd.planet(g).longitude for g in _MG}
        moon_lon = lon(Graha.MOON)
        sp_rows = [
            ["Baadhaka sthana", Rasi(badha).short_name,
             f"lord {baadhaka_lord(lagna_rasi).full_name}"],
            ["Pushkara navamsa", "—",
             ", ".join(g.full_name
                       for g in planets_in_pushkara_navamsa(lons)) or "none"],
            ["Pushkara bhaga", "—",
             ", ".join(g.full_name
                       for g in planets_in_pushkara_bhaga(lons)) or "none"],
            ["64th navamsa (Khara)",
             Rasi(khara_navamsa_64(moon_lon)).short_name, "from Moon"],
            ["22nd drekkana",
             Rasi(drekkana_22(moon_lon)).short_name, "from Moon"],
        ]
        try:
            mandi = next(float(u[1].rstrip("°")) for u in upa_rows
                         if u[0] == "Mandi")
        except StopIteration:
            import math as _math
            mandi = _math.nan
        bodies = [lon(g) for g in
                  (Graha.SUN, Graha.MOON, Graha.MARS, Graha.MERCURY,
                   Graha.JUPITER, Graha.VENUS, Graha.SATURN, Graha.RAHU,
                   Graha.KETU)] + [mandi, cd.ascendant]
        names = ["Sun", "Moon", "Mars", "Mercury", "Jupiter", "Venus",
                 "Saturn", "Rahu", "Ketu", "Mandi", "Lagna"]
        sp_rows.append(["Mrityu bhaga", "—",
                        ", ".join(names[i] for i in
                                  planets_in_mrityu_bhaga(bodies)) or "none"])
        self._fill_table(self.pts_special_table,
                         ["Point", "Sign", "Detail"], sp_rows)

        # Maitri matrix.
        rasis = {g: cd.planet(g).rasi.value for g in _MG}
        names_m = maitri_table(rasis)
        m_headers = [""] + [g.short_name for g in _MG]
        m_rows = [[a.short_name] +
                  [names_m[(a, b)] for b in _MG] for a in _MG]
        self._fill_table(self.pts_maitri_table, m_headers, m_rows)

        # Learning: marana + vaiseshikamsa ranks.
        from jhora.calc.learning import (marana_karaka_sthana,
                                         vaiseshikamsas)
        mk_rows = [[m["graha"], str(m["house"]), m["sign"],
                    f"{m['longitude']:.2f}°"]
                   for m in marana_karaka_sthana(cd)]
        self._fill_table(self.pts_marana_table,
                         ["Planet", "House", "Sign", "Lon"],
                         mk_rows or [["—", "none in marana", "", ""]])
        va_rows = [[v["graha"], f"{v['score']:.1f}", v["rank"]]
                   for v in vaiseshikamsas(cd)]
        self._fill_table(self.pts_vaiseshika_table,
                         ["Planet", "Score", "Rank"], va_rows)

        # Planetary wars.
        from jhora.calc.yuddha import planetary_wars
        yw_rows = [[f"{w['pair'][0].full_name}–{w['pair'][1].full_name}",
                    f"{w['separation']:.2f}°", w["winner"].full_name]
                   for w in planetary_wars(
                       {g: cd.planet(g).longitude for g in Graha
                        if g in cd.planets},
                       {g: cd.planet(g).latitude for g in Graha
                        if g in cd.planets})]
        self._fill_table(self.pts_yuddha_table,
                         ["Pair", "Separation", "Winner"],
                         yw_rows or [["—", "no wars", ""]])

        # Argala on the bhavas.
        from jhora.calc.argala import argala_all
        _lagna_si = int(cd.ascendant // 30) % 12
        ar_rows = [[str(a["house"]), str(a["argala_house"]),
                    ",".join(g.short_name for g in a["planets"]),
                    a["grade"] if a["effective"] else "blocked"]
                   for a in argala_all(
                       {g: (int(cd.planet(g).longitude // 30) - _lagna_si) % 12 + 1
                        for g in Graha if g in cd.planets})]
        self._fill_table(self.pts_argala_table,
                         ["House", "Via", "Planets", "Status"], ar_rows)

        # Birth omens.
        from jhora.calc.omens import birth_omens
        _om = birth_omens(cd.planet(Graha.MOON).longitude, cd.ascendant,
                          cd.planet(Graha.SUN).longitude)
        om_rows = [
            ["Moon nakshatra",
             _om["moon_nakshatra"]
             + (" (ganda-moola)" if _om["moon_ganda_moola"] else "")],
            ["Lagna nakshatra",
             _om["lagna_nakshatra"]
             + (" (ganda-moola)" if _om["lagna_ganda_moola"] else "")],
            ["Karana", _om["karana"]
             + (" (Vishti/Bhadra)" if _om["vishti"] else "")],
        ]
        self._fill_table(self.pts_omens_table, ["Omen", "Detail"], om_rows)

        # Avakahada birth identity.
        from jhora.calc.avakahada import avakahada as _avakahada
        _av = _avakahada(cd.planet(Graha.MOON).longitude)
        self._fill_table(
            self.pts_avakahada_table, ["Attribute", "Value"],
            [[k.replace("_", " ").title(), _av[k]]
             for k in ("rasi", "nakshatra", "pada", "nama_syllable",
                       "gana", "yoni", "nadi")])

        # Parashara drishti.
        from jhora.calc.drishti import ALL_GRAHAS, houses_aspected
        _lagna_si = int(cd.ascendant // 30) % 12
        self._fill_table(
            self.pts_drishti_table, ["Planet", "In", "Aspects"],
            [[g.full_name, Rasi(int(cd.planet(g).longitude // 30) % 12).short_name,
              ", ".join(str(h) for h in houses_aspected(
                  g, int(cd.planet(g).longitude // 30) % 12, _lagna_si))]
             for g in ALL_GRAHAS if g in cd.planets])

    def _build_remedies_tab(self):
        w = QWidget()
        layout = QVBoxLayout(w)
        layout.setContentsMargins(8, 8, 8, 8)
        layout.setSpacing(8)

        row = QHBoxLayout()
        row.addWidget(QLabel("As of:"))
        self.remedy_when = QDateEdit()
        self.remedy_when.setCalendarPopup(True)
        self.remedy_when.setDate(QDate.currentDate())
        row.addWidget(self.remedy_when)
        self.remedy_btn = QPushButton("Compute Remedies")
        self.remedy_btn.clicked.connect(self._on_remedies_compute)
        row.addWidget(self.remedy_btn)
        row.addStretch()
        layout.addLayout(row)

        partner_group = QGroupBox("Marriage remedies (optional partner)")
        pg = QHBoxLayout(partner_group)
        self.remedy_partner_check = QCheckBox("Include")
        pg.addWidget(self.remedy_partner_check)
        pg.addWidget(QLabel("Date:"))
        self.remedy_partner_date = QDateEdit()
        self.remedy_partner_date.setCalendarPopup(True)
        self.remedy_partner_date.setDate(QDate(2000, 1, 1))
        pg.addWidget(self.remedy_partner_date)
        pg.addWidget(QLabel("Time:"))
        self.remedy_partner_time = QTimeEdit()
        self.remedy_partner_time.setTime(QTime(12, 0))
        pg.addWidget(self.remedy_partner_time)
        pg.addWidget(QLabel("TZ:"))
        self.remedy_partner_tz = QLineEdit("+0530")
        self.remedy_partner_tz.setMaximumWidth(70)
        pg.addWidget(self.remedy_partner_tz)
        pg.addWidget(QLabel("Lat:"))
        self.remedy_partner_lat = QLineEdit("13.08")
        self.remedy_partner_lat.setMaximumWidth(70)
        pg.addWidget(self.remedy_partner_lat)
        pg.addWidget(QLabel("Lon:"))
        self.remedy_partner_lon = QLineEdit("80.27")
        self.remedy_partner_lon.setMaximumWidth(70)
        pg.addWidget(self.remedy_partner_lon)
        layout.addWidget(partner_group)

        self.remedy_deity = QLabel("")
        self.remedy_deity.setStyleSheet(f"color: {ACCENT}; font-weight: bold;")
        layout.addWidget(self.remedy_deity)

        self.remedy_table = QTableWidget()
        self.remedy_table.setAlternatingRowColors(True)
        layout.addWidget(self.remedy_table, stretch=1)
        return w

    def _on_remedies_compute(self):
        from jhora.calc.remedies import compute_marriage_remedies, compute_remedies
        cd = self._get_chart_data()
        if cd is None:
            return
        when = datetime(self.remedy_when.date().year(),
                        self.remedy_when.date().month(),
                        self.remedy_when.date().day())
        report = compute_remedies(cd, when=when)
        items = list(report.items)
        if self.remedy_partner_check.isChecked():
            try:
                builder = ChartBuilder()
                qd = self.remedy_partner_date.date()
                qt = self.remedy_partner_time.time()
                partner = builder.build(
                    year=qd.year(), month=qd.month(), day=qd.day(),
                    hour=qt.hour() + qt.minute() / 60.0,
                    lat=float(self.remedy_partner_lat.text().strip()),
                    lon=float(self.remedy_partner_lon.text().strip()),
                    tz=self.remedy_partner_tz.text().strip(),
                    ayanamsa=self.ayanamsa_combo.currentText().lower(),
                )
                items += compute_marriage_remedies(cd, partner)
            except Exception as e:
                QMessageBox.warning(self, "Partner Error",
                                    f"Cannot compute partner chart: {e}")
                return
        self.remedy_deity.setText(
            f"Ishta Devata: {report.ishta_devata.title}   |   "
            f"Palana Devata: {report.palana_devata.title}")
        headers = ["Category", "Remedy", "Detail", "Source"]
        self.remedy_table.setColumnCount(len(headers))
        self.remedy_table.setHorizontalHeaderLabels(headers)
        self.remedy_table.setRowCount(len(items))
        for r, it in enumerate(items):
            for c, val in enumerate([it.category, it.title, it.detail,
                                     it.source]):
                self.remedy_table.setItem(r, c, QTableWidgetItem(val))
        self.remedy_table.resizeColumnsToContents()

    def _get_chart_data(self) -> Optional[ChartData]:
        try:
            builder = ChartBuilder()
            qd = self.date_input.date()
            qt = self.time_input.time()
            hour = qt.hour() + qt.minute() / 60.0
            ay = self.ayanamsa_combo.currentText().lower()
            tz_raw = self.tz_input.text().strip()
            lat = float(self.lat_input.text().strip())
            lon = float(self.lon_input.text().strip())
            sex_val = "Male" if self.sex_male.isChecked() else "Female"
            cd = builder.build(
                year=qd.year(), month=qd.month(), day=qd.day(),
                hour=hour, lat=lat, lon=lon, tz=tz_raw, ayanamsa=ay,
                sex=sex_val,
            )
            return cd
        except Exception as e:
            QMessageBox.warning(self, "Chart Error", f"Cannot compute chart: {e}")
            return None

    def _on_kuta_match(self):
        from jhora.calc.kuta import ScoringSystem, compute_kuta
        qd_g = self.kuta_girl_date.date()
        qt_g = self.kuta_girl_time.time()
        qd_b = self.kuta_boy_date.date()
        qt_b = self.kuta_boy_time.time()
        tz_g = self.kuta_girl_tz.text().strip()
        tz_b = self.kuta_boy_tz.text().strip()
        lat_g = float(self.kuta_girl_lat.text().strip())
        lon_g = float(self.kuta_girl_lon.text().strip())
        lat_b = float(self.kuta_boy_lat.text().strip())
        lon_b = float(self.kuta_boy_lon.text().strip())
        ayanamsa = self.ayanamsa_combo.currentText().lower()

        is_ashta_koota = self.kuta_system_combo.currentIndex() == 1
        system = ScoringSystem.ASHTA_KOOTA if is_ashta_koota else ScoringSystem.PORUTHAM

        builder = ChartBuilder()
        builder.swe.set_sidereal_mode(ayanamsa)
        g_chart = builder.build(
            year=qd_g.year(), month=qd_g.month(), day=qd_g.day(),
            hour=qt_g.hour() + qt_g.minute() / 60.0 + qt_g.second() / 3600.0,
            lat=lat_g, lon=lon_g, tz=tz_g, ayanamsa=ayanamsa,
        )
        b_chart = builder.build(
            year=qd_b.year(), month=qd_b.month(), day=qd_b.day(),
            hour=qt_b.hour() + qt_b.minute() / 60.0 + qt_b.second() / 3600.0,
            lat=lat_b, lon=lon_b, tz=tz_b, ayanamsa=ayanamsa,
        )

        result = compute_kuta(
            g_chart.planet(Graha.MOON).longitude,
            b_chart.planet(Graha.MOON).longitude,
            system=system,
        )

        score_text = (
            f"Total: {result.total_score:.0f}/{result.max_score:.0f} "
            f"({result.percentage:.0f}%)  |  "
            f"Girl: {result.girl_nakshatra.name} "
            f"({result.girl_rasi.short_name})  →  "
            f"Boy: {result.boy_nakshatra.name} "
            f"({result.boy_rasi.short_name})"
        )
        if is_ashta_koota:
            score_text += f"  |  Level: {result.gunanka_level}"
        self.kuta_score_label.setText(score_text)

        factor_label = "Factor" if is_ashta_koota else "Porutham"
        headers = [factor_label, "Score", "Status"]
        rows = []
        for p in result.poruthams:
            status = "Good" if p.is_good else "Not Good"
            rows.append([p.name, p.fraction, status])
        self._fill_table(self.kuta_table, headers, rows)

        detail_lines = []
        for p in result.poruthams:
            icon = "✓" if p.is_good else "✗"
            detail_lines.append(f"{icon} {p.name} ({p.fraction}): {p.description}")
        self.kuta_detail.setText("\n".join(detail_lines))

    def _build_transit_tab(self):
        w = QWidget()
        layout = QVBoxLayout(w)
        layout.setContentsMargins(8, 8, 8, 8)
        layout.setSpacing(8)

        info = QHBoxLayout()
        self.tr_timestamp = QLabel("Transit: —")
        self.tr_timestamp.setStyleSheet(f"color: {ACCENT}; font-weight: bold;")
        info.addWidget(self.tr_timestamp)
        info.addStretch()
        layout.addLayout(info)

        self.tr_table = QTableWidget()
        self.tr_table.setAlternatingRowColors(True)
        layout.addWidget(self.tr_table, stretch=1)

        sav_label = QLabel("SAV by Rasi")
        sav_label.setStyleSheet(f"color: {ACCENT}; font-weight: bold;")
        layout.addWidget(sav_label)
        self.tr_sav_table = QTableWidget()
        self.tr_sav_table.setAlternatingRowColors(True)
        self.tr_sav_table.setMaximumHeight(60)
        layout.addWidget(self.tr_sav_table)

        sade_label = QLabel("Sade Sati Timeline")
        sade_label.setStyleSheet(f"color: {ACCENT}; font-weight: bold;")
        layout.addWidget(sade_label)
        self.tr_sade_table = QTableWidget()
        self.tr_sade_table.setAlternatingRowColors(True)
        self.tr_sade_table.setMaximumHeight(150)
        layout.addWidget(self.tr_sade_table, stretch=1)
        return w

    def _populate_transit_table(self, cd: ChartData):
        from datetime import date as _date

        from jhora.calc.gochara import compute_transits, sade_sati_timeline

        result = compute_transits(cd)

        self.tr_timestamp.setText(f"Transit: {result.timestamp.strftime('%Y-%m-%d %H:%M UTC')}")

        headers = ["Planet", "In", "Deg", "Ret", "H(Lg)", "H(Mo)", "BAV", "SAV", "Fav"]
        rows = []
        for e in result.entries:
            ret = "R" if e.is_retrograde else ""
            fav = "✓" if e.is_favorable else "✗"
            rows.append([
                e.graha.short_name, e.transit_rasi_name,
                f"{e.transit_degrees:.1f}", ret,
                str(e.house_from_lagna), str(e.house_from_moon),
                str(e.bav_score), str(e.sav_score), fav,
            ])
        self._fill_table(self.tr_table, headers, rows)

        sav_headers = [Rasi(r).short_name for r in range(12)]
        sav_row = [str(result.sav[r]) for r in range(12)]
        self._fill_table(self.tr_sav_table, sav_headers, [sav_row])

        moon_rasi = int(cd.planet(Graha.MOON).longitude / 30)
        phases = sade_sati_timeline(
            moon_rasi, getattr(cd, "ayanamsa_name", "lahiri"))
        today = _date.today()
        sade_headers = ["Kind", "Phase", "Saturn in", "Start", "End", "Now"]
        sade_rows = []
        for p in phases:
            now_mark = "← now" if p.start <= today <= p.end else ""
            start_s = f"~{p.start}" if not p.start_exact else str(p.start)
            end_s = f"~{p.end}" if not p.end_exact else str(p.end)
            sade_rows.append([p.kind, p.phase, Rasi(p.sign).short_name,
                              start_s, end_s, now_mark])
        self._fill_table(self.tr_sade_table, sade_headers, sade_rows)

    def _build_chakra_tab(self):
        from jhora.calc.chakras import nakshatra_names
        self._chakra_cd = None
        w = QWidget()
        layout = QVBoxLayout(w)
        layout.setContentsMargins(8, 8, 8, 8)
        layout.setSpacing(8)

        controls = QHBoxLayout()
        ref_label = QLabel("Reference (Janma) nakshatra")
        ref_label.setStyleSheet(f"color: {ACCENT}; font-weight: bold;")
        controls.addWidget(ref_label)
        self.ch_ref_combo = QComboBox()
        self.ch_ref_combo.addItems(nakshatra_names())
        self.ch_ref_combo.currentIndexChanged.connect(self._render_chakra_grid)
        controls.addWidget(self.ch_ref_combo)
        self.ch_transit_check = QCheckBox("Overlay current transits")
        self.ch_transit_check.setChecked(True)
        self.ch_transit_check.toggled.connect(self._render_chakra_grid)
        controls.addWidget(self.ch_transit_check)
        controls.addStretch()
        layout.addLayout(controls)

        body = QHBoxLayout()
        self.ch_grid = QTableWidget(9, 9)
        self.ch_grid.horizontalHeader().setVisible(False)
        self.ch_grid.verticalHeader().setVisible(False)
        self.ch_grid.horizontalHeader().setSectionResizeMode(
            QHeaderView.ResizeMode.Fixed)
        self.ch_grid.verticalHeader().setSectionResizeMode(
            QHeaderView.ResizeMode.Fixed)
        for i in range(9):
            self.ch_grid.setColumnWidth(i, 80)
            self.ch_grid.setRowHeight(i, 54)
        body.addWidget(self.ch_grid, stretch=2)

        side = QVBoxLayout()
        vedha_label = QLabel("Vedha (obstruction) of the reference")
        vedha_label.setStyleSheet(f"color: {ACCENT}; font-weight: bold;")
        side.addWidget(vedha_label)
        self.ch_vedha_table = QTableWidget()
        self.ch_vedha_table.setAlternatingRowColors(True)
        side.addWidget(self.ch_vedha_table, stretch=1)
        kota_label = QLabel("Kota Chakra")
        kota_label.setStyleSheet(f"color: {ACCENT}; font-weight: bold;")
        side.addWidget(kota_label)
        self.ch_kota_text = QTextEdit()
        self.ch_kota_text.setReadOnly(True)
        self.ch_kota_text.setMaximumHeight(120)
        side.addWidget(self.ch_kota_text)
        body.addLayout(side, stretch=1)
        layout.addLayout(body, stretch=1)
        return w

    def _populate_chakra_tab(self, cd: ChartData):
        from jhora.types.nakshatra import Nakshatra
        self._chakra_cd = cd
        janma, _ = Nakshatra.from_longitude(cd.planet(Graha.MOON).longitude)
        self.ch_ref_combo.blockSignals(True)
        self.ch_ref_combo.setCurrentIndex(int(janma))
        self.ch_ref_combo.blockSignals(False)
        self._render_chakra_grid()

    def _render_chakra_grid(self, *args):
        cd = getattr(self, "_chakra_cd", None)
        if cd is None:
            return
        from jhora.calc.chakras import (grid_indices, kota_chakra,
                                        nakshatra_names, sarvatobhadra_vedha)
        from jhora.types.nakshatra import Nakshatra
        ref = self.ch_ref_combo.currentIndex()
        vedha = sarvatobhadra_vedha(ref)
        vedha_dir = {v["nakshatra"]: v["direction"] for v in vedha}
        transit_map = {}
        if self.ch_transit_check.isChecked():
            try:
                from jhora.calc.gochara import compute_transits
                for e in compute_transits(cd).entries:
                    lon = (e.transit_rasi * 30 + e.transit_degrees) % 360
                    nak, _ = Nakshatra.from_longitude(lon)
                    transit_map.setdefault(int(nak), []).append(
                        e.graha.short_name)
            except Exception:
                pass
        names = nakshatra_names()
        base_bg = QBrush(QColor("#151a28"))
        vedha_bg = QBrush(QColor("#3d3413"))
        ref_bg = QBrush(QColor(ACCENT))
        white = QBrush(QColor("#ffffff"))
        black = QBrush(QColor("#000000"))
        for r, row in enumerate(grid_indices()):
            for c, idx in enumerate(row):
                text = names[idx][:4]
                tip = names[idx]
                if idx in transit_map:
                    text += "\n" + ",".join(transit_map[idx])
                    tip += " — transit: " + ", ".join(transit_map[idx])
                if idx in vedha_dir:
                    tip += f" — vedha {vedha_dir[idx]}"
                item = QTableWidgetItem(text)
                item.setFlags(item.flags() & ~Qt.ItemFlag.ItemIsEditable)
                item.setTextAlignment(Qt.AlignmentFlag.AlignCenter)
                item.setFont(QFont("sans-serif", 11, QFont.Weight.Bold))
                item.setToolTip(tip)
                if idx == ref:
                    item.setForeground(black)
                    item.setBackground(ref_bg)
                elif idx in vedha_dir:
                    item.setForeground(white)
                    item.setBackground(vedha_bg)
                else:
                    item.setForeground(white)
                    item.setBackground(base_bg)
                self.ch_grid.setItem(r, c, item)
        self._fill_table(self.ch_vedha_table, ["Nakshatra", "Direction"],
                         [[names[v["nakshatra"]], v["direction"]]
                          for v in vedha])
        self.ch_kota_text.setPlainText(kota_chakra(ref))

    # --- AI Chat ---

    def _build_ai_chat_tab(self):
        w = QWidget()
        layout = QVBoxLayout(w)
        layout.setContentsMargins(8, 8, 8, 8)
        layout.setSpacing(6)

        # Row 1: action buttons + style/topic
        row1 = QHBoxLayout()
        self.ai_interpret_btn = QPushButton("Interpret")
        self.ai_interpret_btn.clicked.connect(lambda: self._on_ai_action("interpret"))
        row1.addWidget(self.ai_interpret_btn)

        self.ai_remedy_btn = QPushButton("Remedies")
        self.ai_remedy_btn.clicked.connect(lambda: self._on_ai_action("remedies"))
        row1.addWidget(self.ai_remedy_btn)

        self.ai_newchat_btn = QPushButton("New chat")
        self.ai_newchat_btn.clicked.connect(self._on_ai_newchat)
        row1.addWidget(self.ai_newchat_btn)

        self.ai_thread_combo = QComboBox()
        self.ai_thread_combo.setMinimumWidth(150)
        self.ai_thread_combo.currentIndexChanged.connect(
            self._on_ai_thread_selected)
        row1.addWidget(self.ai_thread_combo)

        self.ai_delete_btn = QPushButton("Delete")
        self.ai_delete_btn.setFixedWidth(70)
        self.ai_delete_btn.clicked.connect(self._on_ai_delete_thread)
        row1.addWidget(self.ai_delete_btn)

        self.ai_style = QComboBox()
        self.ai_style.addItems(["concise", "detailed", "professional"])
        self.ai_style.setCurrentText("detailed")
        self.ai_style.setFixedWidth(110)
        row1.addWidget(QLabel("Style:"))
        row1.addWidget(self.ai_style)

        self.ai_topic = QComboBox()
        self.ai_topic.addItems(["general", "relationship", "career", "health",
                                "spirituality", "children", "finance"])
        self.ai_topic.setCurrentText("general")
        self.ai_topic.setMinimumWidth(110)
        row1.addWidget(QLabel("Topic:"))
        row1.addWidget(self.ai_topic)
        row1.addStretch()
        layout.addLayout(row1)

        # Row 2: free-form ask — lives BELOW the transcript so follow-ups
        # read naturally after the guru's answer (Enter = send).
        row2 = QHBoxLayout()
        self.ai_ask_input = QLineEdit()
        self.ai_ask_input.setPlaceholderText("Ask a follow-up...")
        self.ai_ask_input.returnPressed.connect(self._on_ai_ask)
        row2.addWidget(self.ai_ask_input, 1)

        self.ai_ask_btn = QPushButton("Ask")
        self.ai_ask_btn.setFixedWidth(70)
        self.ai_ask_btn.clicked.connect(self._on_ai_ask)
        row2.addWidget(self.ai_ask_btn)

        self.ai_context_label = QLabel("Context: —")
        self.ai_context_label.setStyleSheet("color:#888;font-size:11px;")
        self.ai_context_label.setToolTip(
            "Estimated prompt tokens vs the ~70% compaction trip wire.")
        row2.addWidget(self.ai_context_label)

        # Output area (transcript) sits above the input.
        self.ai_output = QTextEdit()
        self.ai_output.setReadOnly(True)
        layout.addWidget(self.ai_output)
        layout.addLayout(row2)

        self._ai_worker: Optional[_AiWorker] = None
        self._ai_engine: Optional[AiEngine] = None
        self._refresh_ai_threads()
        return w

    def _get_ai_engine(self) -> AiEngine:
        provider = self.ai_provider.currentText()
        base_url = (self.ai_base_url.text().strip()
                    if hasattr(self, "ai_base_url") else "")
        config = AiConfig(
            provider=provider,
            model=self.ai_model.currentText().strip(),
            base_url=base_url or PROVIDERS.get(provider, {}).get("base_url", ""),
            preferred_model=self.ai_preferred.text().strip() if hasattr(self, "ai_preferred") else "",
            ensure_context=self.ai_ctx.value() if hasattr(self, "ai_ctx") else 8192,
            temperature=self.ai_temp.value() if hasattr(self, "ai_temp") else 0.2,
        )
        return AiEngine(config)

    def _on_ai_provider_changed(self, provider: str):
        preset = PROVIDERS.get(provider, {})
        self._refresh_ai_model_items(select=preset.get("default_model", ""))
        if hasattr(self, "ai_base_url"):
            self.ai_base_url.setText(preset.get("base_url", ""))
        self._ai_history.clear()
        self._ai_transcript.clear()
        self._ai_stream = ""
        self._ai_thread_id = None
        self._ai_thread_title = ""
        if hasattr(self, "ai_output"):
            self._render_ai_output()
        if hasattr(self, "ai_context_label"):
            self.ai_context_label.setText("Context: —")
        if hasattr(self, "ai_thread_combo"):
            self._refresh_ai_threads()
        self._teach_history.clear()
        self._teach_transcript.clear()
        self._teach_stream = ""
        self._teach_thread_id = None
        self._teach_thread_title = ""
        if hasattr(self, "teach_output"):
            self._render_teach_output()
        if hasattr(self, "teach_context_label"):
            self.teach_context_label.setText("Context: —")
        if hasattr(self, "teach_thread_combo"):
            self._refresh_teach_threads()

    def _on_ai_health_check(self):
        self.ai_check_btn.setEnabled(False)
        self.ai_status.setText("Checking...")
        engine = self._get_ai_engine()
        result = engine.health_check()
        if result["ok"]:
            self._provider_ok = True
            # Refresh the Model combo from the live server catalogue:
            # safe "loaded" fallback first, then what is really there.
            # The previous selection survives when still present; selecting
            # an entry applies it (widgets are the live config).
            try:
                detail = engine.catalog_detail()
            except Exception:
                detail = []
            previous = self.ai_model.currentText().strip()
            self.ai_model.blockSignals(True)
            self.ai_model.clear()
            self.ai_model.addItem("loaded")
            for m in detail:
                if m["id"] and m["id"] != "loaded":
                    self.ai_model.addItem(m["id"])
            items = [self.ai_model.itemText(i)
                     for i in range(self.ai_model.count())]
            if previous in items:
                self.ai_model.setCurrentText(previous)
            elif result.get("model") in items:
                self.ai_model.setCurrentText(result["model"])
            else:
                self.ai_model.setCurrentText("loaded")
            self.ai_model.blockSignals(False)

            status = f"OK — {len(result['models'])} models"
            live = [m for m in detail if m["loaded"]]
            if live:
                status += " · loaded: " + ", ".join(
                    f"{m['id'][:26]}"
                    + (f" ({m['ctx']} ctx)" if m["ctx"] else "")
                    for m in live[:3])
            elif result.get("model"):
                status += f" · {result['model'][:26]}"
            self.ai_status.setText(status)
            self.ai_status.setToolTip(result.get("message", ""))
            self.ai_status.setWordWrap(True)

            if result.get("status") == "no_model":
                self.ai_status.setText(f"Model needed: {result['message'][:70]}")
        else:
            self.ai_status.setText(f"Error: {result['error'][:60]}")
            self._provider_ok = False
        self.ai_check_btn.setEnabled(True)
        self._on_ai_vdb_status()

    # --- AI Settings (Vector DB only — reads provider from AI Chat) ---

    def _build_ai_settings_tab(self):
        w = QWidget()
        layout = QVBoxLayout(w)
        layout.setContentsMargins(16, 16, 16, 16)
        layout.setSpacing(12)

        # Provider config row
        cfg = QHBoxLayout()
        cfg.addWidget(QLabel("Provider:"))
        self.ai_provider = QComboBox()
        self.ai_provider.addItems(list(PROVIDERS.keys()))
        self.ai_provider.setCurrentText("ollama")
        self.ai_provider.currentTextChanged.connect(self._on_ai_provider_changed)
        cfg.addWidget(self.ai_provider)

        cfg.addWidget(QLabel("Model:"))
        self.ai_model = QComboBox()
        self.ai_model.setEditable(True)
        self.ai_model.setToolTip(
            "Supported slate + safe fallback. 'loaded' follows whatever "
            "model is resident (safest). The slate entries resolve on the "
            "server, auto-loading when missing. Free text still accepted "
            "but not guaranteed.")
        self.ai_model.setFixedWidth(260)
        self._refresh_ai_model_items(select="llama3.2")
        cfg.addWidget(self.ai_model)

        cfg.addWidget(QLabel("URL:"))
        self.ai_base_url = QLineEdit("http://localhost:11434/v1")
        self.ai_base_url.setFixedWidth(220)
        self.ai_base_url.setToolTip(
            "API base URL, preset per provider — edit for remote servers "
            "(e.g. Unsloth on another host/port).")
        cfg.addWidget(self.ai_base_url)

        self.ai_check_btn = QPushButton("Check Provider")
        self.ai_check_btn.setFixedWidth(140)
        self.ai_check_btn.clicked.connect(self._on_ai_health_check)
        cfg.addWidget(self.ai_check_btn)

        self.ai_status = QLabel("")
        self.ai_status.setStyleSheet("color: #888888;")
        self.ai_status.setWordWrap(True)
        self.ai_status.setMinimumHeight(44)
        self.ai_status.setSizePolicy(
            QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Minimum)
        self.ai_status.setTextInteractionFlags(
            Qt.TextInteractionFlag.TextSelectableByMouse)
        cfg.addStretch()
        layout.addLayout(cfg)
        status_row = QHBoxLayout()
        status_row.addWidget(self.ai_status)
        layout.addLayout(status_row)

        # Preferred-model row (LM Studio auto-setup; empty = accept loaded)
        pref = QHBoxLayout()
        pref.addWidget(QLabel("Prefer:"))
        self.ai_preferred = QLineEdit("")
        self.ai_preferred.setPlaceholderText("ministral-3-14b or qwen/qwen3.5-9b")
        self.ai_preferred.setToolTip(
            "Supported slate only — other models are not guaranteed:\n"
            "• ministral-3-14b — quality pick (slow on small GPUs)\n"
            "• qwen/qwen3.5-9b — speed/VRAM pick (clean instruct release)\n"
            "Empty = use whatever suitable model is already loaded.")
        self.ai_preferred.setFixedWidth(220)
        pref.addWidget(self.ai_preferred)
        pref.addWidget(QLabel("Ctx:"))
        self.ai_ctx = QSpinBox()
        self.ai_ctx.setRange(1024, 131072)
        self.ai_ctx.setSingleStep(1024)
        self.ai_ctx.setValue(8192)
        self.ai_ctx.setToolTip(
            "Context requested when the app loads the preferred model "
            "(halved automatically if the server refuses — VRAM-safe). "
            "Keep modest on small GPUs.")
        pref.addWidget(self.ai_ctx)
        pref.addWidget(QLabel("Temp:"))
        self.ai_temp = QDoubleSpinBox()
        self.ai_temp.setRange(0.0, 2.0)
        self.ai_temp.setSingleStep(0.1)
        self.ai_temp.setValue(0.2)
        self.ai_temp.setToolTip(
            "Sampling temperature for every AI request (0.2 factual). "
            "Applies no matter who loaded the model — temperature travels "
            "with each request, not with the load.")
        pref.addWidget(self.ai_temp)
        pref.addStretch()
        layout.addLayout(pref)

        group = QGroupBox("Vector Database")
        group.setStyleSheet("QGroupBox{color:#d4af37;font-weight:bold;}")
        gl = QVBoxLayout(group)

        self.ai_vdb_status = QLabel("Status: unknown")
        gl.addWidget(self.ai_vdb_status)

        row = QHBoxLayout()
        self.ai_vdb_build = QPushButton("Build Vector DB")
        self.ai_vdb_build.clicked.connect(self._on_ai_vdb_build)
        row.addWidget(self.ai_vdb_build)

        self.ai_vdb_rebuild = QPushButton("Rebuild")
        self.ai_vdb_rebuild.clicked.connect(self._on_ai_vdb_rebuild)
        row.addWidget(self.ai_vdb_rebuild)
        row.addStretch()
        gl.addLayout(row)

        self.ai_vdb_progress = QTextEdit()
        self.ai_vdb_progress.setReadOnly(True)
        self.ai_vdb_progress.setMaximumHeight(300)
        gl.addWidget(self.ai_vdb_progress)
        layout.addWidget(group)
        layout.addStretch()

        self._on_ai_vdb_status()
        return w

    def _on_ai_vdb_build(self):
        self.ai_vdb_progress.clear()
        self.ai_vdb_build.setEnabled(False)
        self.ai_vdb_rebuild.setEnabled(False)

        provider = self.ai_provider.currentText() if hasattr(self, 'ai_provider') else "ollama"
        from jhora.ai.embeddings import embedding_model_status
        status = embedding_model_status(provider=provider)
        if not status["ok"]:
            self.ai_vdb_progress.setPlainText(
                f"Provider: {provider}\n{status['message']}\n")
            QMessageBox.warning(
                self, "Embedding Model Missing",
                f"{status['message']}\n\n{status['howto']}")
            self.ai_vdb_build.setEnabled(True)
            self.ai_vdb_rebuild.setEnabled(True)
            return

        self.ai_vdb_progress.setPlainText(
            f"Provider: {provider}\nEmbedding model: {status['model']}\n"
            f"Starting...\n")

        self._vdb_worker = _VdbWorker(provider)
        self._vdb_worker.progress.connect(lambda t: self.ai_vdb_progress.append(t))
        self._vdb_worker.done.connect(self._on_vdb_done)
        self._vdb_worker.error.connect(self._show_vdb_error)
        self._vdb_worker.start()

    def _show_vdb_error(self, msg: str):
        QMessageBox.critical(self, "Vector DB Error", msg)

    def _on_ai_vdb_rebuild(self):
        from jhora.core.database import get_db
        db = get_db()
        db.execute("DELETE FROM textbook_chunks")
        db.commit()
        self._on_ai_vdb_build()

    def _on_vdb_done(self, ok: bool):
        self.ai_vdb_build.setEnabled(True)
        self.ai_vdb_rebuild.setEnabled(True)
        self._on_ai_vdb_status()

    def _on_ai_vdb_status(self):
        try:
            from jhora.core.database import get_db
            db = get_db()
            db.execute("CREATE TABLE IF NOT EXISTS textbook_chunks (id INTEGER PRIMARY KEY AUTOINCREMENT, source_name TEXT, chunk_index INTEGER, content TEXT, embedding BLOB)")
            db.commit()
            total = db.execute("SELECT COUNT(*) FROM textbook_chunks").fetchone()[0]
            emb = db.execute("SELECT COUNT(*) FROM textbook_chunks WHERE embedding IS NOT NULL").fetchone()[0]
            
            provider_ok = getattr(self, '_provider_ok', False)
            
            if emb > 0:
                self.ai_vdb_status.setText(f"Built: {total} chunks, {emb} with embeddings — READY")
                self.ai_vdb_status.setStyleSheet("color:#66bb6a;")
                self.ai_vdb_build.setEnabled(False)
                self.ai_vdb_rebuild.setEnabled(provider_ok)
            else:
                if not provider_ok:
                    self.ai_vdb_status.setText("Not built. Please select and check Provider first.")
                    self.ai_vdb_status.setStyleSheet("color:#ff6666;")
                else:
                    self.ai_vdb_status.setText("Not built. Ready to Build Vector DB.")
                    self.ai_vdb_status.setStyleSheet("color:#d4af37;")
                self.ai_vdb_build.setEnabled(provider_ok)
                self.ai_vdb_rebuild.setEnabled(provider_ok)
        except Exception as e:
            self.ai_vdb_status.setText(f"Error: {e}")
            if hasattr(self, 'ai_vdb_build'):
                self.ai_vdb_build.setEnabled(False)
            if hasattr(self, 'ai_vdb_rebuild'):
                self.ai_vdb_rebuild.setEnabled(False)

    def _on_ai_action(self, mode: str):
        cd = self.chart_data
        if cd is None:
            self._ai_transcript.append(
                {"role": "notice",
                 "content": "[Compute a chart first using the main form]"})
            self._render_ai_output()
            return
        style = self.ai_style.currentText()
        topic = self.ai_topic.currentText()
        if mode == "interpret":
            label = f"[Interpret — {style} · {topic}]"
        else:
            label = "[Remedies]"
        self._ai_pending_user = label
        self._ai_transcript.append({"role": "user", "content": label})
        self._ai_stream = ""
        self._ai_thinking = True
        self._render_ai_output()
        self._update_ai_meter()
        self._set_ai_buttons_enabled(False)

        engine = self._get_ai_engine()
        if mode == "interpret":
            self._ai_worker = _AiWorker(engine, "interpret", cd, style=style, topic=topic)
        elif mode == "remedies":
            self._ai_worker = _AiWorker(engine, "remedies", cd)

        self._ai_worker.token.connect(self._on_ai_token)
        self._ai_worker.done.connect(self._on_ai_done)
        self._ai_worker.error.connect(self._on_ai_error)
        self._ai_worker.start()

    def _on_ai_ask(self):
        q = self.ai_ask_input.text().strip()
        if not q:
            return
        cd = self.chart_data
        if cd is None:
            self._ai_transcript.append(
                {"role": "notice",
                 "content": "[Compute a chart first using the main form]"})
            self._render_ai_output()
            return
        self._ai_pending_user = q
        self._ai_transcript.append({"role": "user", "content": q})
        self.ai_ask_input.clear()
        self._ai_stream = ""
        self._ai_thinking = True
        self._render_ai_output()
        self._update_ai_meter()
        self._set_ai_buttons_enabled(False)

        engine = self._get_ai_engine()
        self._ai_worker = _AiWorker(engine, "ask", cd, question=q,
                                    history=list(self._ai_history))
        self._ai_worker.token.connect(self._on_ai_token)
        self._ai_worker.done.connect(self._on_ai_done)
        self._ai_worker.error.connect(self._on_ai_error)
        self._ai_worker.start()

    def _insert_ai_divider(self, content: str):
        """Insert a divider above the current turn (never twice in a row)."""
        blocks = self._ai_transcript
        if blocks and blocks[-1].get("role") == "divider":
            return
        pos = len(blocks)
        if blocks and blocks[-1].get("role") == "user":
            pos -= 1
        blocks.insert(pos, {"role": "divider", "content": content})

    def _update_ai_meter(self):
        """Refresh the context meter from the engine's budget estimator."""
        cd = self.chart_data
        if cd is None:
            self.ai_context_label.setText("Context: —")
            return
        try:
            used, threshold = self._get_ai_engine().context_usage(
                cd, self._ai_history)
        except Exception:
            self.ai_context_label.setText("Context: —")
            return
        pct = int(100 * used / threshold) if threshold else 0
        self.ai_context_label.setText(
            f"Context: {used}/{threshold} ({pct}%)")

    def _reset_ai_thread_view(self):
        """Clear the visible thread and model state (the current thread is
        already persisted by the done-hook, so shelving is never lossy)."""
        self._ai_history = []
        self._ai_transcript = []
        self._ai_stream = ""
        self._ai_thinking = False
        self._ai_pending_user = ""
        self._ai_thread_id = None
        self._ai_thread_title = ""
        self._ai_thread_rows = {}
        self._render_ai_output()
        # No thread is open: reset the meter without building an anchor
        # (anchor construction costs a full analysis build + KB search).
        self.ai_context_label.setText("Context: —")
        self._refresh_ai_threads()

    def _persist_ai_thread(self):
        """Upsert the current thread after each successful turn."""
        cd = self.chart_data
        if cd is None:
            return
        if not any(b.get("role") == "assistant"
                   for b in self._ai_transcript):
            return
        from jhora.ai import chat_history as ch
        if self._ai_thread_id is None:
            self._ai_thread_title = ch.thread_title(self._ai_history)
        self._ai_thread_id = ch.save_thread(
            ch.chart_fingerprint(cd), self._ai_thread_title,
            {"history": list(self._ai_history),
             "transcript": [dict(b) for b in self._ai_transcript]},
            thread_id=self._ai_thread_id)
        self._refresh_ai_threads()

    def _refresh_ai_threads(self):
        """Rebuild the picker for the current chart (no-op state if none)."""
        combo = self.ai_thread_combo
        combo.blockSignals(True)
        try:
            combo.clear()
            self._ai_thread_rows = {}
            cd = self.chart_data
            if cd is None:
                combo.addItem("No history (compute a chart first)", None)
                return
            from jhora.ai import chat_history as ch
            threads = ch.list_threads(ch.chart_fingerprint(cd))
            if not threads:
                combo.addItem("No saved threads", None)
                return
            for t in threads:
                self._ai_thread_rows[t["id"]] = t["title"]
                label = t["title"]
                if len(label) > 32:
                    label = label[:32] + "..."
                combo.addItem(f"{label} — {t['updated_at'][:16]}", t["id"])
            if self._ai_thread_id is not None:
                combo.setCurrentIndex(combo.findData(self._ai_thread_id))
            elif combo.count() and combo.itemData(0) is not None:
                combo.setCurrentIndex(-1)  # threads exist, none open
        finally:
            combo.blockSignals(False)

    def _on_ai_newchat(self):
        self._reset_ai_thread_view()

    def _on_ai_thread_selected(self, index: int):
        tid = self.ai_thread_combo.itemData(index)
        if tid is None or tid == self._ai_thread_id:
            return
        from jhora.ai import chat_history as ch
        payload = ch.load_thread(tid)
        if not payload.get("history") and not payload.get("transcript"):
            self._refresh_ai_threads()
            return
        self._ai_history = list(payload.get("history", []))
        self._ai_transcript = [dict(b) for b in payload.get("transcript", [])]
        self._ai_stream = ""
        self._ai_thinking = False
        self._ai_thread_id = tid
        self._ai_thread_title = self._ai_thread_rows.get(tid, "")
        self._render_ai_output()
        self._update_ai_meter()

    def _on_ai_delete_thread(self):
        tid = self.ai_thread_combo.currentData()
        if tid is None:
            return
        from jhora.ai import chat_history as ch
        ch.delete_thread(tid)
        if tid == self._ai_thread_id:
            self._reset_ai_thread_view()
        else:
            self._refresh_ai_threads()

    def _render_ai_output(self):
        """Repaint the AI transcript from display blocks + in-flight tail.

        Follows the tail only when the view is already there, so re-reading
        scrolled-up content is never yanked down by incoming tokens.
        """
        parts = []
        for block in self._ai_transcript:
            role = block.get("role")
            content = block.get("content", "")
            if role == "user":
                parts.append("**You:** " + content)
            elif role == "divider":
                parts.append("--- *" + content + "* ---")
            elif role == "notice":
                parts.append("*" + content + "*")
            else:
                parts.append(content)
        if self._ai_stream:
            parts.append(self._ai_stream)
        body = "\n\n".join(p for p in parts if p)
        if self._ai_thinking:
            body += _THINKING_LINE
        bar = self.ai_output.verticalScrollBar()
        at_bottom = bar.value() >= bar.maximum() - 5
        self.ai_output.setHtml(md_document(body))
        if at_bottom:
            bar.setValue(bar.maximum())

    def _on_ai_token(self, text: str):
        if self._ai_thinking:
            self._ai_thinking = False
        self._ai_stream += text
        now = time.monotonic()
        if now - self._ai_last_render >= 0.3:
            self._render_ai_output()
            self._ai_last_render = now

    def _append_verification(self, transcript: list, answer: str,
                               cd, passages=None):
        """Mechanical fact-check of an answer against computed chart data.

        Appends a ✓/⚠ notice; never alters the answer. Failures are silent
        (verification must never break a conversation).
        """
        try:
            from jhora.ai.verify import verify_answer, format_report
            report = format_report(
                verify_answer(answer, cd, passages or []))
            if report:
                transcript.append({"role": "notice", "content": report})
        except Exception:
            pass

    def _on_ai_done(self):
        self._ai_thinking = False
        w = self._ai_worker
        mode = getattr(w, "mode", "ask")
        final = ""
        if mode == "ask" and hasattr(w, "result_history"):
            # Canonical model history wins over the streamed tail text.
            self._ai_history = w.result_history
            if getattr(w, "result_reset", False):
                self._insert_ai_divider(
                    "Context compacted — fresh conversation")
            if w.result_history:
                tail = w.result_history[-1].get("content", "")
                if tail:
                    final = tail
                    self._ai_transcript.append(
                        {"role": "assistant", "content": tail})
        else:
            # One-shot actions have no model history round-trip; the worker's
            # exact return text is the transcript entry, recorded into the
            # thread so follow-ups see the exchange.
            text = getattr(w, "result_text", "") or self._ai_stream
            if text:
                final = text
                self._ai_transcript.append(
                    {"role": "assistant", "content": text})
                self._ai_history.append(
                    {"role": "user", "content": self._ai_pending_user})
                self._ai_history.append(
                    {"role": "assistant", "content": text})
        if final and self.chart_data is not None:
            self._append_verification(self._ai_transcript, final,
                                      self.chart_data)
        self._ai_stream = ""
        self._render_ai_output()
        self._persist_ai_thread()
        self._update_ai_meter()
        self._set_ai_buttons_enabled(True)

    def _on_ai_error(self, msg: str):
        self._ai_thinking = False
        self._ai_transcript.append({"role": "notice", "content": f"[Error: {msg}]"})
        self._ai_stream = ""
        self._render_ai_output()
        self._set_ai_buttons_enabled(True)

    def _set_ai_buttons_enabled(self, enabled: bool):
        for btn in [self.ai_interpret_btn, self.ai_remedy_btn, self.ai_ask_btn,
                    self.ai_newchat_btn, self.ai_delete_btn]:
            btn.setEnabled(enabled)
        self.ai_ask_input.setEnabled(enabled)
        self.ai_thread_combo.setEnabled(enabled)

    # --- AI Teacher Tab ---

    def _build_ai_teacher_tab(self):
        w = QWidget()
        layout = QVBoxLayout(w)
        layout.setContentsMargins(8, 8, 8, 8)
        layout.setSpacing(6)

        # Status — reads provider from Settings tab
        self.teach_status = QLabel("Configure provider in AI Settings tab")
        self.teach_status.setStyleSheet("color:#888;font-size:12px;padding:4px;")
        layout.addWidget(self.teach_status)

        # Transcript sits above the input so follow-ups read after answers.
        self.teach_output = QTextEdit()
        self.teach_output.setReadOnly(True)
        layout.addWidget(self.teach_output)

        # Ask row: single follow-up input + send.
        ask_row = QHBoxLayout()
        self.teach_input = QLineEdit()
        self.teach_input.setPlaceholderText("Ask a follow-up...")
        self.teach_input.returnPressed.connect(self._on_teach_ask)
        ask_row.addWidget(self.teach_input, 1)

        self.teach_btn = QPushButton("Ask Guru")
        self.teach_btn.clicked.connect(self._on_teach_ask)
        ask_row.addWidget(self.teach_btn)
        layout.addLayout(ask_row)

        # Thread row: lessons, picker, presets, meter.
        thread_row = QHBoxLayout()
        self.teach_newchat_btn = QPushButton("New lesson")
        self.teach_newchat_btn.clicked.connect(self._on_teach_newlesson)
        thread_row.addWidget(self.teach_newchat_btn)

        self.teach_thread_combo = QComboBox()
        self.teach_thread_combo.setMinimumWidth(150)
        self.teach_thread_combo.currentIndexChanged.connect(
            self._on_teach_thread_selected)
        thread_row.addWidget(self.teach_thread_combo)

        self.teach_delete_btn = QPushButton("Delete")
        self.teach_delete_btn.setFixedWidth(70)
        self.teach_delete_btn.clicked.connect(self._on_teach_delete_thread)
        thread_row.addWidget(self.teach_delete_btn)

        self.teach_topic = QComboBox()
        self.teach_topic.addItems([
            "Ask anything...", "Explain my lagna", "What is the 7th house?",
            "How do I read dasa periods?", "What are yogas?",
            "How does transit work?", "What is Shadbala?",
            "Explain Vimsopaka Bala", "How to predict career?",
            "How to predict relationships?", "What is Tithi Pravesha?",
            "How to use the Chalit chart?", "What is mundane astrology?",
        ])
        self.teach_topic.currentTextChanged.connect(self._on_teach_topic)
        thread_row.addWidget(self.teach_topic)

        self.teach_context_label = QLabel("Context: —")
        self.teach_context_label.setStyleSheet("color:#888;font-size:11px;")
        self.teach_context_label.setToolTip(
            "Estimated prompt tokens vs the ~70% compaction trip wire.")
        thread_row.addWidget(self.teach_context_label)
        thread_row.addStretch()
        layout.addLayout(thread_row)

        self._build_teacher_btn = QPushButton("Build Textbook Index")
        self._build_teacher_btn.clicked.connect(self._on_build_teacher_index)
        self._build_teacher_btn.setToolTip(
            "Chunk all textbooks and generate embedding vectors (requires Ollama + nomic-embed-text)"
        )
        layout.addWidget(self._build_teacher_btn)
        self._refresh_teach_threads()
        return w

    def _refresh_ai_model_items(self, select: str = ""):
        """Rebuild the Model combo: safe 'loaded' fallback first, then the
        supported slate. Partial keys resolve server-side (see engine)."""
        from jhora.ai.engine import SUPPORTED_MODELS
        self.ai_model.blockSignals(True)
        self.ai_model.clear()
        self.ai_model.addItem("loaded")
        for preset in SUPPORTED_MODELS:
            if preset["match"] not in ("loaded",):
                self.ai_model.addItem(preset["match"])
        if select:
            self.ai_model.setCurrentText(select)
        self.ai_model.blockSignals(False)




    def _on_build_teacher_index(self):
        from jhora.ai.embeddings import EmbeddingStore
        self._teach_transcript.append(
            {"role": "notice", "content": "[Building textbook index...]"})
        self._render_teach_output()
        self._build_teacher_btn.setEnabled(False)
        try:
            store = EmbeddingStore()
            count = store.build()
            self._teach_transcript.append(
                {"role": "notice",
                 "content": f"[✓ Index built: {count} chunks]"})
            self._render_teach_output()
        except Exception as e:
            self._teach_transcript.append(
                {"role": "notice", "content": f"[✗ Error: {e}]"})
            self._render_teach_output()
        self._build_teacher_btn.setEnabled(True)

    def _on_teach_topic(self, text: str):
        if text != "Ask anything...":
            self.teach_input.setText(text)

    def _on_teach_ask(self):
        question = self.teach_input.text().strip()
        if not question:
            return
        self._teach_pending_user = question
        self._teach_transcript.append({"role": "user", "content": question})
        self.teach_input.clear()
        self._teach_stream = ""
        self._teach_thinking = True
        self._render_teach_output()
        self._update_teach_meter()
        self._set_teach_buttons_enabled(False)

        provider = self.ai_provider.currentText() if hasattr(self, 'ai_provider') else "ollama"
        model = self.ai_model.currentText().strip() if hasattr(self, 'ai_model') else ""
        if hasattr(self, 'ai_base_url') and self.ai_base_url.text().strip():
            base_url = self.ai_base_url.text().strip()
        else:
            base_url = {"ollama": "http://localhost:11434/v1",
                        "lmstudio": "http://localhost:1234/v1",
                        "unsloth": "http://localhost:8000/v1"}.get(provider,
                                                                   "http://localhost:11434/v1")
        chart = self.chart_data if hasattr(self, "chart_data") else None

        self._teacher_worker = _TeacherWorker(
            question, chart, provider, base_url, model,
            history=list(self._teach_history),
            preferred_model=self.ai_preferred.text().strip() if hasattr(self, "ai_preferred") else "",
            ensure_context=self.ai_ctx.value() if hasattr(self, "ai_ctx") else 8192,
            temperature=self.ai_temp.value() if hasattr(self, "ai_temp") else 0.2)
        self._teacher_worker.token.connect(self._on_teach_token)
        self._teacher_worker.done.connect(self._on_teach_done)
        self._teacher_worker.start()

    def _on_teach_done(self):
        self._teach_thinking = False
        w = self._teacher_worker
        if hasattr(w, "result_history"):
            # Canonical model history wins over the streamed tail text.
            self._teach_history = w.result_history
            if getattr(w, "result_reset", False):
                self._insert_teach_divider(
                    "Context compacted — fresh conversation")
            if w.result_history:
                tail = w.result_history[-1].get("content", "")
                if tail:
                    block = {"role": "assistant", "content": tail}
                    sources = getattr(w, "result_sources", [])
                    if sources:
                        block["sources"] = sources
                    self._teach_transcript.append(block)
                    if self.chart_data is not None:
                        passages = [
                            s.get("excerpt", "") for s in sources
                            if isinstance(s, dict) and s.get("excerpt")]
                        self._append_verification(
                            self._teach_transcript, tail,
                            self.chart_data, passages)
        self._teach_stream = ""
        self._render_teach_output()
        self._persist_teach_thread()
        self._update_teach_meter()
        self._set_teach_buttons_enabled(True)

    def _set_teach_buttons_enabled(self, enabled: bool):
        self.teach_btn.setEnabled(enabled)
        self.teach_newchat_btn.setEnabled(enabled)
        self.teach_delete_btn.setEnabled(enabled)
        self.teach_input.setEnabled(enabled)
        self.teach_thread_combo.setEnabled(enabled)

    def _insert_teach_divider(self, content: str):
        """Insert a divider above the current turn (never twice in a row)."""
        blocks = self._teach_transcript
        if blocks and blocks[-1].get("role") == "divider":
            return
        pos = len(blocks)
        if blocks and blocks[-1].get("role") == "user":
            pos -= 1
        blocks.insert(pos, {"role": "divider", "content": content})

    def _teach_sources_block(self, sources) -> str:
        lines = []
        for s in sources or []:
            excerpt = str(s.get("excerpt", ""))[:160].replace("\n", " ")
            lines.append(f"- *[{s.get('source', 'textbook')}]*: {excerpt}")
        return "\n".join(lines)

    def _update_teach_meter(self):
        """Refresh the context meter from the teacher's budget estimator."""
        from jhora.ai.teacher import AiTeacher
        chart = self.chart_data if hasattr(self, "chart_data") else None
        try:
            provider = self.ai_provider.currentText() \
                if hasattr(self, "ai_provider") else "ollama"
            teacher = AiTeacher(provider=provider)
            used, threshold = teacher.context_usage(chart,
                                                    self._teach_history)
        except Exception:
            self.teach_context_label.setText("Context: —")
            return
        pct = int(100 * used / threshold) if threshold else 0
        self.teach_context_label.setText(
            f"Context: {used}/{threshold} ({pct}%)")

    def _reset_teach_thread_view(self):
        """Clear the visible lesson and model state (the current lesson is
        already persisted by the done-hook, so shelving is never lossy)."""
        self._teach_history = []
        self._teach_transcript = []
        self._teach_stream = ""
        self._teach_thinking = False
        self._teach_pending_user = ""
        self._teach_thread_id = None
        self._teach_thread_title = ""
        self._teach_thread_rows = {}
        self._render_teach_output()
        # No lesson is open: reset the meter without building an anchor.
        self.teach_context_label.setText("Context: —")
        self._refresh_teach_threads()

    def _persist_teach_thread(self):
        """Upsert the current lesson after each successful turn."""
        from jhora.ai import guru_history as gh
        chart = self.chart_data if hasattr(self, "chart_data") else None
        if not any(b.get("role") == "assistant"
                   for b in self._teach_transcript):
            return
        fp = gh.chart_fingerprint(chart)
        if self._teach_thread_id is None:
            self._teach_thread_title = gh.thread_title(self._teach_history)
        self._teach_thread_id = gh.save_thread(
            fp, self._teach_thread_title,
            {"history": list(self._teach_history),
             "transcript": [dict(b) for b in self._teach_transcript]},
            thread_id=self._teach_thread_id)
        self._refresh_teach_threads()

    def _refresh_teach_threads(self):
        """Rebuild the picker: chart lessons plus General study group."""
        from jhora.ai import guru_history as gh
        combo = self.teach_thread_combo
        combo.blockSignals(True)
        try:
            combo.clear()
            self._teach_thread_rows = {}
            chart = self.chart_data if hasattr(self, "chart_data") else None
            groups = []
            if chart is not None:
                groups.append((gh.chart_fingerprint(chart), False))
            groups.append((gh.GENERAL_SCOPE, True))
            for fp, general in groups:
                for t in gh.list_threads(fp):
                    self._teach_thread_rows[t["id"]] = t["title"]
                    label = t["title"]
                    if len(label) > 32:
                        label = label[:32] + "..."
                    if general:
                        label = f"[Study] {label}"
                    combo.addItem(
                        f"{label} — {t['updated_at'][:16]}", t["id"])
            if not combo.count():
                if chart is None:
                    combo.addItem("No history (compute a chart first)", None)
                else:
                    combo.addItem("No saved lessons", None)
            elif self._teach_thread_id is not None:
                combo.setCurrentIndex(
                    combo.findData(self._teach_thread_id))
            elif combo.itemData(0) is not None:
                combo.setCurrentIndex(-1)  # lessons exist, none open
        finally:
            combo.blockSignals(False)

    def _on_teach_newlesson(self):
        self._reset_teach_thread_view()

    def _on_teach_thread_selected(self, index: int):
        tid = self.teach_thread_combo.itemData(index)
        if tid is None or tid == self._teach_thread_id:
            return
        from jhora.ai import guru_history as gh
        payload = gh.load_thread(tid)
        if not payload.get("history") and not payload.get("transcript"):
            self._refresh_teach_threads()
            return
        self._teach_history = list(payload.get("history", []))
        self._teach_transcript = [dict(b) for b in payload.get("transcript", [])]
        self._teach_stream = ""
        self._teach_thinking = False
        self._teach_thread_id = tid
        self._teach_thread_title = self._teach_thread_rows.get(tid, "")
        self._render_teach_output()
        self._update_teach_meter()

    def _on_teach_delete_thread(self):
        tid = self.teach_thread_combo.currentData()
        if tid is None:
            return
        from jhora.ai import guru_history as gh
        gh.delete_thread(tid)
        if tid == self._teach_thread_id:
            self._reset_teach_thread_view()
        else:
            self._refresh_teach_threads()

    def _render_teach_output(self):
        """Repaint the lesson transcript from display blocks + in-flight tail.

        Follows the tail only when the view is already there, so re-reading
        scrolled-up content is never yanked down by incoming tokens.
        """
        parts = []
        for block in self._teach_transcript:
            role = block.get("role")
            content = block.get("content", "")
            if role == "user":
                parts.append("**You:** " + content)
            elif role == "divider":
                parts.append("--- *" + content + "* ---")
            elif role == "notice":
                parts.append("*" + content + "*")
            else:
                parts.append(content)
                sources = self._teach_sources_block(block.get("sources"))
                if sources:
                    parts.append("*Sources:*\n" + sources)
        if self._teach_stream:
            parts.append(self._teach_stream)
        body = "\n\n".join(p for p in parts if p)
        if self._teach_thinking:
            body += _THINKING_LINE
        bar = self.teach_output.verticalScrollBar()
        at_bottom = bar.value() >= bar.maximum() - 5
        self.teach_output.setHtml(md_document(body))
        if at_bottom:
            bar.setValue(bar.maximum())

    def _on_teach_token(self, text: str):
        if self._teach_thinking:
            self._teach_thinking = False
        self._teach_stream += text
        now = time.monotonic()
        if now - self._teach_last_render >= 0.3:
            self._render_teach_output()
            self._teach_last_render = now

    # --- Chart Browser ---

    def _on_chart_browse(self):
        charts = list_charts()
        if not charts:
            QMessageBox.information(self, "Browse Charts", "No saved charts found.\n\nUse File → Save to Database to save charts.")
            return

        dialog = QDialog(self)
        dialog.setWindowTitle("Browse Saved Charts")
        dialog.resize(700, 400)
        dialog.setStyleSheet(self.styleSheet())
        layout = QVBoxLayout(dialog)

        table = QTableWidget()
        table.setColumnCount(5)
        table.setHorizontalHeaderLabels(["Name", "Date", "City", "Country", "ID"])
        table.setRowCount(len(charts))
        table.setSelectionBehavior(QTableWidget.SelectionBehavior.SelectRows)
        table.setSelectionMode(QTableWidget.SelectionMode.SingleSelection)
        table.setEditTriggers(QTableWidget.EditTrigger.NoEditTriggers)
        table.horizontalHeader().setSectionResizeMode(QHeaderView.ResizeMode.ResizeToContents)
        table.setAlternatingRowColors(True)
        for i, ch in enumerate(charts):
            dt = f"{ch.get('day','')}/{ch.get('month','')}/{ch.get('year','')}"
            for j, val in enumerate([ch.get("name", ""), dt,
                                     ch.get("city", ""), ch.get("country", ""),
                                     str(ch.get("id", ""))]):
                table.setItem(i, j, QTableWidgetItem(str(val)))
        layout.addWidget(table)

        btn_row = QHBoxLayout()
        load_btn = QPushButton("Load")
        delete_btn = QPushButton("Delete")
        close_btn = QPushButton("Close")
        btn_row.addWidget(load_btn)
        btn_row.addWidget(delete_btn)
        btn_row.addStretch()
        btn_row.addWidget(close_btn)
        layout.addLayout(btn_row)

        def _load():
            row = table.currentRow()
            if row < 0:
                return
            chart_id = int(table.item(row, 4).text())
            data = load_chart_from_db(chart_id)
            if data:
                self.date_input.setDate(QDate(data["year"], data["month"], data["day"]))
                th = data["time_hours"]
                self.time_input.setTime(QTime(int(th), int((th % 1) * 60), 0))
                tz_sign = "+" if data["tz_offset"] >= 0 else "-"
                self.tz_input.setText(f"{tz_sign}{abs(data['tz_offset']):.1f}")
                self.lat_input.setText(f"{data['latitude']:.4f}")
                self.lon_input.setText(f"{-data['longitude']:.4f}")
                if data.get("city"):
                    self.city_input.setText(data["city"])
                self.name_input.setText(data["name"])
                self._current_profile_id = chart_id
                self._refresh_profiles()
                self.setWindowTitle(f"OpenJyotish — {data['name']}")
                dialog.accept()

        def _delete():
            row = table.currentRow()
            if row < 0:
                return
            chart_id = int(table.item(row, 4).text())
            name = table.item(row, 0).text()
            reply = QMessageBox.question(dialog, "Delete Chart",
                                        f"Delete '{name}'?",
                                        QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No)
            if reply == QMessageBox.StandardButton.Yes:
                delete_chart(chart_id)
                table.removeRow(row)
                if self._current_profile_id == chart_id:
                    self._current_profile_id = None
                self._refresh_profiles()

        load_btn.clicked.connect(_load)
        delete_btn.clicked.connect(_delete)
        close_btn.clicked.connect(dialog.reject)
        table.doubleClicked.connect(lambda *_: _load())
        dialog.exec()

    # --- Mundane Tab ---

    def _build_mundane_tab(self):
        w = QWidget()
        layout = QVBoxLayout(w)
        layout.setContentsMargins(8, 8, 8, 8)
        layout.setSpacing(6)

        # Controls
        ctrl = QHBoxLayout()
        ctrl.addWidget(QLabel("Year:"))
        self.mun_year = QLineEdit(str(datetime.now().year))
        self.mun_year.setFixedWidth(60)
        ctrl.addWidget(self.mun_year)
        ctrl.addWidget(QLabel("Lat:"))
        self.mun_lat = QLineEdit("28.61")
        self.mun_lat.setFixedWidth(70)
        ctrl.addWidget(self.mun_lat)
        ctrl.addWidget(QLabel("Lon:"))
        self.mun_lon = QLineEdit("77.21")
        self.mun_lon.setFixedWidth(70)
        ctrl.addWidget(QLabel("TZ:"))
        self.mun_tz = QLineEdit("+0530")
        self.mun_tz.setFixedWidth(60)

        self.mun_compute_btn = QPushButton("Compute")
        self.mun_compute_btn.clicked.connect(self._on_mundane_compute)
        ctrl.addWidget(self.mun_compute_btn)
        ctrl.addStretch()
        layout.addLayout(ctrl)

        # Ingress table
        self.mun_ingress_label = QLabel("")
        self.mun_ingress_label.setStyleSheet("font-weight: bold; color: #d4af37;")
        layout.addWidget(self.mun_ingress_label)

        self.mun_ingress_table = QTableWidget()
        self.mun_ingress_table.setColumnCount(4)
        self.mun_ingress_table.setHorizontalHeaderLabels(["Sign", "Date/Time (UT)", "Lagna", "Planets"])
        self.mun_ingress_table.horizontalHeader().setSectionResizeMode(QHeaderView.ResizeMode.ResizeToContents)
        self.mun_ingress_table.setAlternatingRowColors(True)
        layout.addWidget(self.mun_ingress_table)

        # Eclipses
        self.mun_eclipse_label = QLabel("")
        self.mun_eclipse_label.setStyleSheet("font-weight: bold; color: #d4af37; margin-top: 8px;")
        layout.addWidget(self.mun_eclipse_label)
        self.mun_eclipse_table = QTableWidget()
        self.mun_eclipse_table.setColumnCount(2)
        self.mun_eclipse_table.setHorizontalHeaderLabels(["Event", "Date/Time (UT)"])
        self.mun_eclipse_table.horizontalHeader().setSectionResizeMode(QHeaderView.ResizeMode.ResizeToContents)
        self.mun_eclipse_table.setAlternatingRowColors(True)
        layout.addWidget(self.mun_eclipse_table)

        # Asta-Udaya
        self.mun_asta_label = QLabel("")
        self.mun_asta_label.setStyleSheet("font-weight: bold; color: #d4af37; margin-top: 8px;")
        layout.addWidget(self.mun_asta_label)
        self.mun_asta_table = QTableWidget()
        self.mun_asta_table.setColumnCount(3)
        self.mun_asta_table.setHorizontalHeaderLabels(["Planet", "Asta (combust from)", "Udaya (rises)"])
        self.mun_asta_table.horizontalHeader().setSectionResizeMode(QHeaderView.ResizeMode.ResizeToContents)
        self.mun_asta_table.setAlternatingRowColors(True)
        layout.addWidget(self.mun_asta_table)

        return w

    def _on_mundane_compute(self):
        from jhora.calc.mundane import MundaneCalculator
        from jhora.types.graha import Graha
        from jhora.types.rasi import Rasi

        try:
            year = int(self.mun_year.text())
            lat = float(self.mun_lat.text())
            lon = float(self.mun_lon.text())
            tz = self.mun_tz.text()
        except ValueError:
            return

        mc = MundaneCalculator(lat=lat, lon=lon, tz=tz)

        # Ingress table
        self.mun_ingress_label.setText(f"Solar Ingresses {year}")
        ingresses = mc.solar_ingresses(year)
        self.mun_ingress_table.setRowCount(len(ingresses))
        for i, e in enumerate(ingresses):
            row = [e.sign, e.datetime_utc, "", ""]
            if e.chart is None:
                e.chart = mc._chart(e.julian_day)
            ch = e.chart
            if ch:
                lagna = Rasi.from_longitude(ch.ascendant).short_name
                planets = ", ".join(
                    f"{Rasi.from_longitude(ch.planet(g).longitude).short_name}"
                    for g in [Graha.SUN, Graha.MOON, Graha.MARS]
                )
                row[2] = lagna
                row[3] = planets
            for j, val in enumerate(row):
                item = QTableWidgetItem(val)
                item.setFlags(item.flags() & ~Qt.ItemFlag.ItemIsEditable)
                self.mun_ingress_table.setItem(i, j, item)
        self.mun_ingress_table.resizeColumnsToContents()

        # Eclipse table
        eclipses = mc.eclipses()
        self.mun_eclipse_label.setText(f"Upcoming Eclipses ({len(eclipses)})")
        self.mun_eclipse_table.setRowCount(len(eclipses))
        for i, e in enumerate(eclipses):
            for j, val in enumerate([e.name, e.datetime_utc]):
                item = QTableWidgetItem(val)
                item.setFlags(item.flags() & ~Qt.ItemFlag.ItemIsEditable)
                self.mun_eclipse_table.setItem(i, j, item)
        self.mun_eclipse_table.resizeColumnsToContents()

        # Asta-Udaya table (location-independent)
        from jhora.calc.asta_udaya import asta_periods
        periods = asta_periods(year)
        self.mun_asta_label.setText(f"Asta-Udaya {year} (±1 day)")
        self.mun_asta_table.setRowCount(len(periods))
        for i, r in enumerate(periods):
            for j, val in enumerate([
                    r["planet"].full_name, str(r["asta"]),
                    str(r["udaya"]) if r["udaya"] else "—"]):
                item = QTableWidgetItem(val)
                item.setFlags(item.flags() & ~Qt.ItemFlag.ItemIsEditable)
                self.mun_asta_table.setItem(i, j, item)
        self.mun_asta_table.resizeColumnsToContents()

    # --- Ephemeris Tab ---

    def _build_wheel_page(self):
        w = QWidget()
        layout = QHBoxLayout(w)
        layout.setContentsMargins(8, 8, 8, 8)
        layout.setSpacing(8)

        split = QSplitter(Qt.Orientation.Horizontal)
        self.wheel_widget = WheelWidget()
        split.addWidget(self.wheel_widget)

        panel = QFrame()
        panel.setMinimumWidth(200)
        panel.setMaximumWidth(240)
        form = QVBoxLayout(panel)
        form.setSpacing(6)
        zoom_label = QLabel("Zoom")
        zoom_label.setStyleSheet(f"color: {ACCENT}; font-weight: bold;")
        form.addWidget(zoom_label)
        zoom_row = QHBoxLayout()
        self.wheel_zoom_slider = QSlider(Qt.Orientation.Horizontal)
        self.wheel_zoom_slider.setRange(50, 200)
        self.wheel_zoom_slider.setValue(100)
        self.wheel_zoom_slider.valueChanged.connect(self._on_wheel_zoom)
        zoom_row.addWidget(self.wheel_zoom_slider)
        self.wheel_zoom_value = QLabel("100%")
        self.wheel_zoom_value.setMinimumWidth(40)
        zoom_row.addWidget(self.wheel_zoom_value)
        form.addLayout(zoom_row)

        layers_label = QLabel("Layers")
        layers_label.setStyleSheet(f"color: {ACCENT}; font-weight: bold;")
        form.addWidget(layers_label)
        self.wheel_drishti_check = QCheckBox("Drishti lines")
        self.wheel_drishti_check.setChecked(True)
        self.wheel_drishti_check.toggled.connect(self._on_wheel_toggles)
        form.addWidget(self.wheel_drishti_check)
        self.wheel_nodes_check = QCheckBox("Nodes")
        self.wheel_nodes_check.setChecked(True)
        self.wheel_nodes_check.toggled.connect(self._on_wheel_toggles)
        form.addWidget(self.wheel_nodes_check)
        self.wheel_transits_check = QCheckBox("Transits")
        self.wheel_transits_check.setChecked(True)
        self.wheel_transits_check.toggled.connect(self._on_wheel_toggles)
        form.addWidget(self.wheel_transits_check)
        self.wheel_signs_check = QCheckBox("Sign colors")
        self.wheel_signs_check.setChecked(True)
        self.wheel_signs_check.toggled.connect(self._on_wheel_toggles)
        form.addWidget(self.wheel_signs_check)

        date_label = QLabel("Transit date")
        date_label.setStyleSheet(f"color: {ACCENT}; font-weight: bold;")
        form.addWidget(date_label)
        self.wheel_transit_date = QDateEdit()
        self.wheel_transit_date.setCalendarPopup(True)
        self.wheel_transit_date.setDate(QDate.currentDate())
        self.wheel_transit_date.dateChanged.connect(
            self._on_wheel_transit_date)
        form.addWidget(self.wheel_transit_date)
        self.wheel_now_btn = QPushButton("Now")
        self.wheel_now_btn.clicked.connect(self._on_wheel_now)
        form.addWidget(self.wheel_now_btn)
        form.addStretch()
        split.addWidget(panel)
        split.setStretchFactor(0, 1)
        split.setStretchFactor(1, 0)
        layout.addWidget(split)
        return w

    def _on_wheel_zoom(self, value: int):
        self.wheel_widget.settings.symbol_scale = value / 100.0
        self.wheel_zoom_value.setText(f"{value}%")
        self.wheel_widget.update()

    def _on_wheel_toggles(self):
        self.wheel_widget.settings.show_drishti = (
            self.wheel_drishti_check.isChecked())
        self.wheel_widget.settings.show_nodes = (
            self.wheel_nodes_check.isChecked())
        self.wheel_widget.settings.show_transits = (
            self.wheel_transits_check.isChecked())
        self.wheel_widget.settings.show_sign_colors = (
            self.wheel_signs_check.isChecked())
        self.wheel_widget.update()

    def _on_wheel_now(self):
        import datetime as _dt
        self.wheel_transit_date.blockSignals(True)
        self.wheel_transit_date.setDate(QDate.currentDate())
        self.wheel_transit_date.blockSignals(False)
        if self.chart_data is not None:
            self._populate_wheel_page(self.chart_data)

    def _on_wheel_transit_date(self):
        if self.chart_data is not None:
            self._populate_wheel_page(self.chart_data)

    def _populate_wheel_page(self, cd: ChartData):
        self.wheel_widget.set_chart_data(cd)
        try:
            from jhora.calc.gochara import compute_transits
            from jhora.ephemeris.swe import SweEngine
            qd = self.wheel_transit_date.date()
            today = QDate.currentDate()
            if qd == today:
                result = compute_transits(cd)
            else:
                se = SweEngine()
                jd = se.julday(qd.year(), qd.month(), qd.day(), 12.0)
                result = compute_transits(cd, transit_jd=jd)
            self.wheel_widget.set_transit_data({
                e.graha: (e.transit_rasi * 30 + e.transit_degrees) % 360.0
                for e in result.entries})
        except Exception:
            self.wheel_widget.set_transit_data({})

    def _build_ephemeris_tab(self):
        w = QWidget()
        layout = QVBoxLayout(w)
        layout.setContentsMargins(8, 8, 8, 8)
        layout.setSpacing(6)

        ctrl = QHBoxLayout()
        ctrl.addWidget(QLabel("Start:"))
        self.eph_start = QDateEdit(QDate.currentDate().addDays(-15))
        self.eph_start.setCalendarPopup(True)
        ctrl.addWidget(self.eph_start)
        ctrl.addWidget(QLabel("End:"))
        self.eph_end = QDateEdit(QDate.currentDate().addDays(15))
        self.eph_end.setCalendarPopup(True)
        ctrl.addWidget(self.eph_end)
        ctrl.addWidget(QLabel("Step:"))
        self.eph_step = QComboBox()
        self.eph_step.addItems(["1", "7", "14", "30"])
        self.eph_step.setCurrentText("7")
        ctrl.addWidget(self.eph_step)

        self.eph_go = QPushButton("Generate")
        self.eph_go.clicked.connect(self._on_ephemeris_generate)
        ctrl.addWidget(self.eph_go)
        from jhora.paths import ephe_available
        self.eph_data_status = QLabel(
            "Swiss files: found" if ephe_available() else "Swiss files: missing")
        self.eph_data_status.setStyleSheet("color: #888888;")
        ctrl.addWidget(self.eph_data_status)
        self.eph_dl_btn = QPushButton("Download Swiss files")
        self.eph_dl_btn.setToolTip("Fetch 1.8 MB precision ephemeris once")
        self.eph_dl_btn.clicked.connect(self._on_ephemeris_download)
        ctrl.addWidget(self.eph_dl_btn)
        ctrl.addStretch()
        layout.addLayout(ctrl)

        self.eph_table = QTableWidget()
        self.eph_table.setAlternatingRowColors(True)
        layout.addWidget(self.eph_table)
        return w

    def _on_ephemeris_download(self):
        from jhora.paths import download_ephemeris, ephe_available
        from PyQt6.QtWidgets import QApplication
        self.eph_data_status.setText("Swiss files: downloading…")
        QApplication.setOverrideCursor(Qt.CursorShape.WaitCursor)
        try:
            ok, msg = download_ephemeris()
        finally:
            QApplication.restoreOverrideCursor()
        self.eph_data_status.setText(
            "Swiss files: found" if ephe_available() else "Swiss files: missing")
        if ok:
            QMessageBox.information(self, "Ephemeris", msg)
        else:
            QMessageBox.warning(self, "Ephemeris", msg)

    def _maybe_offer_ephemeris(self) -> None:
        """One-time offer to fetch precision ephemeris (never nags)."""
        from jhora.paths import ephe_available, download_ephemeris
        from jhora.core.database import get_preference, set_preference
        if ephe_available() is not None:
            return
        if get_preference("ephe_offered") == "1":
            return
        set_preference("ephe_offered", "1")
        ans = QMessageBox.question(
            self, "Ephemeris data",
            "Swiss precision files (1.8 MB) are missing — calculations "
            "fall back to built-in tables. Download now for full accuracy?",
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No)
        if ans != QMessageBox.StandardButton.Yes:
            return
        ok, msg = download_ephemeris()
        if ok:
            QMessageBox.information(self, "Ephemeris", msg)
        else:
            QMessageBox.warning(self, "Ephemeris", msg)

    def _on_ephemeris_generate(self):
        from jhora.calc.ephemeris import generate_ephemeris
        from jhora.types.graha import Graha
        start = self.eph_start.date().toPyDate()
        end = self.eph_end.date().toPyDate()
        step = int(self.eph_step.currentText())
        entries = generate_ephemeris(
            datetime(start.year, start.month, start.day),
            datetime(end.year, end.month, end.day), step,
        )

        grahas = [Graha.SUN, Graha.MOON, Graha.MARS, Graha.MERCURY,
                  Graha.JUPITER, Graha.VENUS, Graha.SATURN,
                  Graha.RAHU, Graha.KETU]
        headers = ["Date"] + [g.short_name for g in grahas]
        self.eph_table.setColumnCount(len(headers))
        self.eph_table.setHorizontalHeaderLabels(headers)
        self.eph_table.setRowCount(len(entries))
        for i, e in enumerate(entries):
            self.eph_table.setItem(i, 0, QTableWidgetItem(e.date.strftime("%Y-%m-%d")))
            for j, g in enumerate(grahas):
                p = e.planets.get(g, {})
                item = QTableWidgetItem(f"{p.get('sign', '?')} {p.get('longitude', 0):.0f}°")
                item.setFlags(item.flags() & ~Qt.ItemFlag.ItemIsEditable)
                if p.get("retrograde"):
                    item.setForeground(QColor("#ff6666"))
                self.eph_table.setItem(i, j + 1, item)
        self.eph_table.resizeColumnsToContents()

    # --- Smart Dashboard — everything at a glance ---

    def _build_dashboard_tab(self):
        w = QWidget()
        grid = QHBoxLayout(w)
        grid.setContentsMargins(8, 8, 8, 8)
        grid.setSpacing(8)

        # Left column: Now + Strengths
        left = QVBoxLayout()
        left.setSpacing(6)

        self.dash_now = QTextEdit()
        self.dash_now.setReadOnly(True)
        self.dash_now.setMaximumHeight(300)
        self.dash_now.setWordWrapMode(QTextOption.WrapMode.WrapAtWordBoundaryOrAnywhere)
        left.addWidget(QLabel("RIGHT NOW"))
        left.addWidget(self.dash_now)

        self.dash_strengths = QTextEdit()
        self.dash_strengths.setReadOnly(True)
        self.dash_strengths.setWordWrapMode(QTextOption.WrapMode.WrapAtWordBoundaryOrAnywhere)
        left.addWidget(QLabel("STRENGTHS"))
        left.addWidget(self.dash_strengths)

        grid.addLayout(left, stretch=2)

        # Right column: Upcoming + Key Dates
        right = QVBoxLayout()
        right.setSpacing(6)

        self.dash_upcoming = QTextEdit()
        self.dash_upcoming.setReadOnly(True)
        self.dash_upcoming.setMaximumHeight(340)
        self.dash_upcoming.setWordWrapMode(QTextOption.WrapMode.WrapAtWordBoundaryOrAnywhere)
        right.addWidget(QLabel("UPCOMING"))
        right.addWidget(self.dash_upcoming)

        self.dash_keydates = QTextEdit()
        self.dash_keydates.setReadOnly(True)
        self.dash_keydates.setWordWrapMode(QTextOption.WrapMode.WrapAtWordBoundaryOrAnywhere)
        right.addWidget(QLabel("KEY DATES"))
        right.addWidget(self.dash_keydates)

        grid.addLayout(right, stretch=2)
        return w

    def _populate_dashboard(self, cd: ChartData):
        from datetime import datetime, timedelta

        from jhora.calc.bhava_bala import BhavaBalaComputer
        from jhora.calc.dasa_timeline import (current_period, next_mahadasa,
                                              upcoming_sub_periods)
        from jhora.calc.gochara import compute_transits
        from jhora.calc.shadbala import ShadbalaComputer
        from jhora.dasas.vimsottari import VimsottariDasa
        from jhora.ephemeris.swe import SweEngine
        from jhora.types.nakshatra import Nakshatra

        def _to_html(lines):
            import re
            text = "\n".join(lines) if isinstance(lines, list) else lines
            
            colors = {
                "red": "#ff6b6b", "green": "#00aa5a", "yellow": "#f1c40f",
                "blue": "#3498db", "magenta": "#9b59b6", "cyan": "#00ced1",
                "white": "#ffffff", "black": "#000000", "dim": "#888888"
            }
            
            # Close all tags with </span>
            text = re.sub(r'\[/.*?\]', '</span>', text)
            
            # Open tags with corresponding styles
            def replacer(match):
                parts = match.group(1).lower().split()
                style = ""
                for p in parts:
                    if p in ["bold", "b"]: style += "font-weight: bold; "
                    elif p in ["italic", "i"]: style += "font-style: italic; "
                    elif p in ["underline", "u"]: style += "text-decoration: underline; "
                    elif p in colors: style += f"color: {colors[p]}; "
                    elif p.startswith("#"): style += f"color: {p}; "
                if style:
                    return f"<span style='{style.strip()}'>"
                return match.group(0) # Not a valid rich tag, leave alone
                
            text = re.sub(r'\[([^/\[\]]+)\]', replacer, text)
            return f"<div style='font-family: Consolas, monospace; font-size: 15px; white-space: pre-wrap; word-break: break-word;'>{text}</div>"

        from jhora.calc.muhurta import _tithi, _RAHU_PERIOD_INDEX
        now = datetime.now()
        # ── RIGHT NOW ──
        moon = cd.planet(Graha.MOON).longitude
        sun = cd.planet(Graha.SUN).longitude
        tithi_name = _tithi(sun, moon).name
        nak, pada = Nakshatra.from_longitude(moon)
        wd = (now.weekday() + 1) % 7  # Sun=0 .. Sat=6
        rahu_block = _RAHU_PERIOD_INDEX[wd]
        rahu_start = 6 + rahu_block * 1.5
        rahu_end = rahu_start + 1.5

        # Dasa
        try:
            dasa = VimsottariDasa()
            cd_dict = {"planets": {g.value: {"longitude": p.longitude}
                                   for g, p in cd.planets.items()},
                      "lagna_lon": cd.ascendant}
            periods = dasa.compute(cd.julian_day, cd_dict)
            current_md = current_period(periods, now)
            current_ad = (current_period(current_md.sub_periods or [], now)
                          if current_md else None)
        except Exception:
            current_md = current_ad = None

        now_lines = [
            f"[bold yellow]Today: {now.strftime('%B %d, %Y')} | {['Sun','Mon','Tue','Wed','Thu','Fri','Sat'][wd]}[/bold yellow]",
            f"Tithi: {tithi_name} | Nakshatra: {nak.name.replace('_',' ').title()} | Moon: {Rasi.from_longitude(moon).short_name}",
            f"Rahu Kalam: {int(rahu_start):02d}:{int((rahu_start%1)*60):02d} – {int(rahu_end):02d}:{int((rahu_end%1)*60):02d}",
            "",
        ]
        try:
            from jhora.calc.muhurta import (_karana, _yoga, _YOGA_NAMES,
                                            sunrise_sunset_hours)
            from jhora.charts.chart import ChartBuilder as _CB
            _tz = -_CB._parse_tz(cd.timezone, cd.birth_date)
            _sr, _ss = sunrise_sunset_hours(now, cd.latitude,
                                            cd.longitude, _tz)
            now_lines.append(
                f"Yoga {_YOGA_NAMES[_yoga(sun, moon)]} | "
                f"Karana {_karana(sun, moon)[1]} | "
                f"Sunrise {int(_sr):02d}:{int((_sr % 1) * 60):02d} "
                f"Sunset {int(_ss):02d}:{int((_ss % 1) * 60):02d}")
        except Exception:
            pass
        if current_md:
            time_left = current_md.end_date - now
            months_left = time_left.days / 30
            now_lines.append(f"[bold]Current Dasa: {current_md.lord_name} Mahadasha[/bold] — {months_left:.0f} months remaining")
            if current_ad:
                ad_left = current_ad.end_date - now
                now_lines.append(f"  └ {current_ad.lord_name} Antardasha — {ad_left.days} days remaining")
        self.dash_now.setHtml(_to_html(now_lines))

        # ── STRENGTHS ──
        try:
            sb = ShadbalaComputer(cd)
            gr = [(g.full_name, sb.compute_one(g).total_virupa) for g in
                  [Graha.SUN,Graha.MOON,Graha.MARS,Graha.MERCURY,
                   Graha.JUPITER,Graha.VENUS,Graha.SATURN]]
            gr.sort(key=lambda x:x[1], reverse=True)
            bb = BhavaBalaComputer(cd)
            bb_r = bb.compute_all()
            bh = [(h, bb_r.results[h].total) for h in range(1,13)]
            bh.sort(key=lambda x:x[1], reverse=True)

            str_lines = ["[bold]Planet Strengths:[/bold]"]
            for name, val in gr:
                bar = "█" * int(val / 30) + "░" * (18 - int(val / 30))
                str_lines.append(f"  {name:<8} {bar} {val:.0f}")
            str_lines.append("")
            str_lines.append("[bold]House Strengths:[/bold]")
            for h, val in bh[:5]:
                ri = house_rasi_index(cd.ascendant, h)
                bar = "█" * int(val / 12) + "░" * (18 - int(val / 12))
                str_lines.append(f"  H{h} {Rasi(ri).short_name} {bar} {val:.0f}")
            from jhora.calc.combustion import combust_planets
            from jhora.calc.gandanta import gandanta_zone
            from jhora.calc.learning import marana_karaka_sthana
            _mk = [m["graha"] for m in marana_karaka_sthana(cd)]
            _all_lons = {g: cd.planet(g).longitude for g in Graha
                         if g in cd.planets}
            _cb = [g.full_name for g in combust_planets(
                _all_lons, sun,
                {g: cd.planets[g].is_retrograde for g in _all_lons})]
            _gd = (["Moon"] if gandanta_zone(moon) else []) + (
                ["Lagna"] if gandanta_zone(cd.ascendant) else [])
            _watch = "; ".join([s for s in [
                ("marana " + ",".join(_mk)) if _mk else "",
                ("combust " + ",".join(_cb)) if _cb else "",
                ("gandanta " + ",".join(_gd)) if _gd else ""] if s])
            str_lines.append("")
            str_lines.append(f"[bold]Watchouts:[/bold] {_watch or 'none'}")
            self.dash_strengths.setHtml(_to_html(str_lines))
        except Exception:
            self.dash_strengths.setText("")

        # ── UPCOMING ──
        up_lines = []
        if current_md:
            up_lines.append("[bold]Upcoming Antardasas:[/bold]")
            for sp in upcoming_sub_periods(current_md, now):
                days_to = (sp.start_date - now).days
                up_lines.append(f"  {sp.lord_name}: {sp.start_date.strftime('%b %d, %Y')} ({days_to}d)")
            up_lines.append("")
            next_md = next_mahadasa(periods, current_md)
            if next_md:
                up_lines.append(f"[bold]Next Mahadasha: {next_md.lord_name}[/bold] — {next_md.start_date.strftime('%b %Y')}")
        try:
            from jhora.calc.dasa_sandhi import sandhi_periods
            from jhora.types.dasa import PeriodLevel as _PL
            _eng = SweEngine()
            _now_jd = _eng.julday(now.year, now.month, now.day,
                                  now.hour + now.minute / 60.0)
            for _s in sandhi_periods(
                    [p for p in periods if p.level == _PL.MAHADASA]):
                if _s["end_jd"] > _now_jd:
                    _e = _eng.revjul(_s["end_jd"])
                    up_lines.append(
                        f"Next Sandhi: {_s['outgoing']}→{_s['incoming']} "
                        f"ends {int(_e[0])}/{int(_e[1]):02d}/{int(_e[2]):02d}")
                    break
        except Exception:
            pass
        up_lines.append("")
        up_lines.append("[bold]Major Transits (next 6 months):[/bold]")
        try:
            eng = SweEngine()
            for m in range(1, 7):
                jd = eng.julday(now.year, now.month + m if now.month + m <= 12 else now.month + m - 12,
                              1 if now.month + m <= 12 else now.year + 1,
                              now.day, 12.0)
                try:
                    tr = compute_transits(cd, jd)
                    notable = []
                    for e in tr.entries:
                        if hasattr(e, 'is_favorable') and e.is_favorable and e.sav_score >= 30:
                            notable.append(e.graha.short_name)
                    if notable:
                        up_lines.append(f"  {now.year}-{((now.month+m-1)%12)+1:02d}: {', '.join(notable)} favorable")
                except Exception:
                    pass
        except Exception:
            pass
        self.dash_upcoming.setHtml(_to_html(up_lines) if up_lines else "Dasa data unavailable")

        # ── KEY DATES ──
        # Sade Sati and retrograde status are TRANSIT facts (current sky vs
        # natal Moon), never natal positions.
        kd_lines = ["[bold]Sade Sati Check:[/bold]"]
        try:
            from jhora.calc.gochara import (current_phase,
                                            next_sade_sati_start,
                                            sade_sati_timeline)
            moon_rasi = int(cd.planet(Graha.MOON).longitude / 30)
            phases = sade_sati_timeline(
                moon_rasi, getattr(cd, "ayanamsa_name", "lahiri"))
            cur = current_phase(
                [p for p in phases if p.kind == "Sade Sati"])
            if cur is not None:
                kd_lines.append(
                    f"  🟡 IN Sade Sati ({cur.phase}, "
                    f"{cur.start} → {cur.end})")
            else:
                nxt = next_sade_sati_start(phases)
                if nxt is not None:
                    kd_lines.append(
                        f"  Sade Sati starts {nxt} (12th from Moon)")
                else:
                    kd_lines.append(
                        "  Sade Sati outside the computed window")
        except Exception:
            kd_lines.append("  Transit data unavailable")

        kd_lines.append("")
        kd_lines.append("[bold]Retrograde Watch (transit):[/bold]")
        try:
            tr_now = compute_transits(cd)
            retro = [e.graha.short_name for e in tr_now.entries
                     if e.graha in (Graha.MERCURY, Graha.VENUS, Graha.MARS,
                                    Graha.JUPITER, Graha.SATURN)
                     and e.is_retrograde]
            if retro:
                for name in retro:
                    kd_lines.append(f"  {name} is currently RETROGRADE")
            else:
                kd_lines.append("  No major planet retrograde right now")
        except Exception:
            kd_lines.append("  Transit data unavailable")
        kd_lines.append("")
        kd_lines.append("[bold]Auspicious Days (this month):[/bold]")
        kd_lines.append("  Every Monday, Thursday, Friday")
        kd_lines.append("  Ekadasi tithi days (check panchanga)")
        try:
            from jhora.calc.mundane import MundaneCalculator
            _se3 = SweEngine()
            _ejd = _se3.julday(now.year, now.month, now.day,
                               now.hour + now.minute / 60.0)
            _ings = [e for e in
                     MundaneCalculator().solar_ingresses(now.year)
                     + MundaneCalculator().solar_ingresses(now.year + 1)
                     if e.julian_day > _ejd]
            if _ings:
                _g = _se3.revjul(_ings[0].julian_day)
                kd_lines.append(
                    f"Next ingress: Sun → {_ings[0].sign} "
                    f"{int(_g[0])}/{int(_g[1]):02d}/{int(_g[2]):02d}")
        except Exception:
            pass

        self.dash_keydates.setHtml(_to_html(kd_lines))

    # --- Compare View (two charts side by side) ---

    def _build_compare_tab(self):
        w = QWidget()
        layout = QVBoxLayout(w)
        layout.setContentsMargins(8, 8, 8, 8)
        layout.setSpacing(8)

        form = QHBoxLayout()
        form.addWidget(QLabel("B date"))
        self.cmp_date = QDateEdit()
        self.cmp_date.setCalendarPopup(True)
        self.cmp_date.setDate(self.date_input.date())
        form.addWidget(self.cmp_date)
        form.addWidget(QLabel("Time"))
        self.cmp_time = QTimeEdit()
        self.cmp_time.setDisplayFormat("HH:mm")
        form.addWidget(self.cmp_time)
        form.addWidget(QLabel("TZ"))
        self.cmp_tz = QLineEdit()
        self.cmp_tz.setMaximumWidth(70)
        form.addWidget(self.cmp_tz)
        form.addWidget(QLabel("Lat"))
        self.cmp_lat = QLineEdit()
        self.cmp_lat.setMaximumWidth(70)
        form.addWidget(self.cmp_lat)
        form.addWidget(QLabel("Lon"))
        self.cmp_lon = QLineEdit()
        self.cmp_lon.setMaximumWidth(70)
        form.addWidget(self.cmp_lon)
        self.cmp_copy_btn = QPushButton("Copy from A")
        self.cmp_copy_btn.clicked.connect(self._on_compare_copy_a)
        form.addWidget(self.cmp_copy_btn)
        self.cmp_go_btn = QPushButton("Compare")
        self.cmp_go_btn.setObjectName("primary")
        self.cmp_go_btn.clicked.connect(self._on_compare)
        form.addWidget(self.cmp_go_btn)
        form.addStretch()
        layout.addLayout(form)

        split = QSplitter(Qt.Orientation.Horizontal)
        left = QWidget()
        left_layout = QVBoxLayout(left)
        left_layout.setContentsMargins(0, 0, 0, 0)
        self.cmp_a_label = QLabel("A — press Calculate")
        self.cmp_a_label.setStyleSheet(
            f"color: {ACCENT}; font-weight: bold;")
        left_layout.addWidget(self.cmp_a_label)
        self.cmp_chart_a = ChartWidget()
        self.cmp_chart_a.setMinimumSize(300, 300)
        left_layout.addWidget(self.cmp_chart_a, stretch=1)
        split.addWidget(left)
        right = QWidget()
        right_layout = QVBoxLayout(right)
        right_layout.setContentsMargins(0, 0, 0, 0)
        self.cmp_b_label = QLabel("B — enter data and press Compare")
        self.cmp_b_label.setStyleSheet(
            f"color: {ACCENT}; font-weight: bold;")
        right_layout.addWidget(self.cmp_b_label)
        self.cmp_chart_b = ChartWidget()
        self.cmp_chart_b.setMinimumSize(300, 300)
        right_layout.addWidget(self.cmp_chart_b, stretch=1)
        split.addWidget(right)
        split.setSizes([400, 400])
        layout.addWidget(split, stretch=1)
        return w

    def _main_birth_label(self) -> str:
        qd = self.date_input.date()
        qt = self.time_input.time()
        return (f"{qd.year():04d}-{qd.month():02d}-{qd.day():02d} "
                f"{qt.hour():02d}:{qt.minute():02d} "
                f"{self.tz_input.text().strip()} "
                f"{self.lat_input.text().strip()} "
                f"{self.lon_input.text().strip()}")

    def _on_compare_copy_a(self):
        self.cmp_date.setDate(self.date_input.date())
        self.cmp_time.setTime(self.time_input.time())
        self.cmp_tz.setText(self.tz_input.text())
        self.cmp_lat.setText(self.lat_input.text())
        self.cmp_lon.setText(self.lon_input.text())

    def _on_compare(self):
        if not self.chart_data:
            QMessageBox.warning(self, "Missing Chart",
                                "Calculate chart A first.")
            return
        tz = self.cmp_tz.text().strip()
        lat_s = self.cmp_lat.text().strip()
        lon_s = self.cmp_lon.text().strip()
        if not tz or not lat_s or not lon_s:
            QMessageBox.warning(self, "Missing Fields",
                                "Fill B date/time/tz/lat/lon or Copy from A.")
            return
        try:
            lat, lon = float(lat_s), float(lon_s)
        except ValueError:
            QMessageBox.warning(self, "Bad Coordinates",
                                "B lat/lon must be numbers.")
            return
        qd = self.cmp_date.date()
        qt = self.cmp_time.time()
        hour = qt.hour() + qt.minute() / 60.0 + qt.second() / 3600.0
        sex_val = "Male" if self.sex_male.isChecked() else "Female"
        try:
            cd_b = self.builder.build(
                year=qd.year(), month=qd.month(), day=qd.day(),
                hour=hour, lat=lat, lon=lon, tz=tz,
                ayanamsa=self.ayanamsa_combo.currentText().lower(),
                nodes=self.nodes_combo.currentText(), sex=sex_val)
        except Exception as exc:
            QMessageBox.warning(self, "Compare Failed", str(exc))
            return
        self.cmp_chart_a.set_chart_data(self.chart_data)
        self.cmp_a_label.setText(f"A — {self._main_birth_label()}")
        self.cmp_chart_b.set_chart_data(cd_b)
        self.cmp_b_label.setText(
            f"B — {qd.year():04d}-{qd.month():02d}-{qd.day():02d} "
            f"{qt.hour():02d}:{qt.minute():02d} {tz} {lat_s} {lon_s}")

    # --- Consolidated View (three-column layout) ---

    def _build_consolidated_tab(self):
        w = QWidget()
        splitter = QSplitter(Qt.Orientation.Horizontal)
        splitter.addWidget(self._build_consolidated_charts())

        # Right side: two tabs so planet table and Ashtakavarga don't compete for width
        self.cons_right_tabs = QTabWidget()
        self.cons_right_tabs.addTab(self._build_consolidated_center(), "Planets && Data")
        self.cons_right_tabs.addTab(self._build_consolidated_ashtakavarga(), "Ashtakavarga")
        splitter.addWidget(self.cons_right_tabs)

        splitter.setSizes([290, 750])
        splitter.setCollapsible(0, False)
        splitter.setCollapsible(1, False)
        layout = QVBoxLayout(w)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.addWidget(splitter)
        return w

    def _build_consolidated_charts(self):
        w = QWidget()
        layout = QVBoxLayout(w)
        layout.setContentsMargins(4, 4, 4, 4)
        layout.setSpacing(4)

        self.cons_chart = ChartWidget()
        self.cons_chart.setMinimumSize(250, 250)
        layout.addWidget(self.cons_chart, stretch=1)

        self.cons_navamsa = ChartWidget()
        self.cons_navamsa.setMinimumSize(250, 250)
        layout.addWidget(self.cons_navamsa, stretch=1)

        style_row = QHBoxLayout()
        style_row.setSpacing(8)
        self.cons_style_combo = QComboBox()
        self.cons_style_combo.addItems(
            ["South Indian", "North Indian", "East Indian"])
        self.cons_style_combo.currentTextChanged.connect(
            self._on_cons_style_changed)
        self.cons_two_styles = QCheckBox("Two styles")
        self.cons_two_styles.setToolTip(
            "Render D-1 and D-9 in different chart styles")
        self.cons_two_styles.toggled.connect(
            self._on_cons_two_styles_toggled)
        self.cons_navamsa_style_combo = QComboBox()
        self.cons_navamsa_style_combo.addItems(
            ["South Indian", "North Indian", "East Indian"])
        self.cons_navamsa_style_combo.setEnabled(False)
        self.cons_navamsa_style_combo.currentTextChanged.connect(
            self._on_cons_navamsa_style_changed)
        style_row.addWidget(QLabel("D-1:"))
        style_row.addWidget(self.cons_style_combo, 1)
        style_row.addWidget(self.cons_two_styles)
        style_row.addWidget(QLabel("D-9:"))
        style_row.addWidget(self.cons_navamsa_style_combo, 1)
        layout.addLayout(style_row)
        return w

    def _cons_style(self, text: str):
        return {"South Indian": ChartStyle.SOUTH_INDIAN,
                "North Indian": ChartStyle.NORTH_INDIAN,
                "East Indian": ChartStyle.EAST_INDIAN}.get(
                    text, ChartStyle.SOUTH_INDIAN)

    def _on_cons_style_changed(self, text: str):
        self.cons_chart.set_chart_style(self._cons_style(text))
        if not self.cons_two_styles.isChecked():
            self.cons_navamsa.set_chart_style(self._cons_style(text))

    def _on_cons_two_styles_toggled(self, checked: bool):
        self.cons_navamsa_style_combo.setEnabled(checked)
        if checked:
            self.cons_navamsa.set_chart_style(
                self._cons_style(self.cons_navamsa_style_combo.currentText()))
        else:
            self.cons_navamsa.set_chart_style(
                self._cons_style(self.cons_style_combo.currentText()))

    def _on_cons_navamsa_style_changed(self, text: str):
        if self.cons_two_styles.isChecked():
            self.cons_navamsa.set_chart_style(self._cons_style(text))

    def _build_consolidated_center(self):
        w = QWidget()
        layout = QVBoxLayout(w)
        layout.setContentsMargins(4, 4, 4, 4)
        layout.setSpacing(4)

        # Planet table — DMS format with all bodies
        self.cons_planet_table = QTableWidget()
        self.cons_planet_table.setAlternatingRowColors(True)
        self.cons_planet_table.setMinimumWidth(280)
        layout.addWidget(self.cons_planet_table, stretch=2)

        # ── User's Special Lagna controls ──
        usl_group = QGroupBox("User's Special Lagna")
        usl_row = QHBoxLayout()
        usl_group.setLayout(usl_row)

        usl_row.addWidget(QLabel("Planet:"))
        self.usl_planet_combo = QComboBox()
        self.usl_planet_combo.addItems(["Su", "Mo", "Ma", "Me", "Ju", "Ve", "Sa", "Ra", "Ke"])
        self.usl_planet_combo.setCurrentText("Ju")
        usl_row.addWidget(self.usl_planet_combo)

        usl_row.addWidget(QLabel("Factor:"))
        self.usl_factor_spin = QDoubleSpinBox()
        self.usl_factor_spin.setRange(0.1, 100.0)
        self.usl_factor_spin.setDecimals(1)
        self.usl_factor_spin.setSingleStep(0.5)
        self.usl_factor_spin.setValue(1.0)
        usl_row.addWidget(self.usl_factor_spin)

        self.usl_reverse_cb = QCheckBox("Reverse")
        usl_row.addWidget(self.usl_reverse_cb)

        self.usl_apply_btn = QPushButton("Apply")
        self.usl_apply_btn.clicked.connect(self._apply_usl)
        usl_row.addWidget(self.usl_apply_btn)

        usl_row.addStretch(1)
        layout.addWidget(usl_group)

        # Natal data panel
        self.cons_natal_panel = QTextEdit()
        self.cons_natal_panel.setReadOnly(True)
        self.cons_natal_panel.setMaximumHeight(300)
        layout.addWidget(self.cons_natal_panel, stretch=1)
        return w

    def _build_consolidated_ashtakavarga(self):
        w = QWidget()
        outer = QVBoxLayout(w)
        outer.setContentsMargins(6, 6, 6, 6)
        outer.setSpacing(6)

        # ── SAV section ──
        self.cons_sav_label = QLabel("SAV — Samudaya Ashtakavarga")
        self.cons_sav_label.setStyleSheet(
            "font-weight: bold; color: #90CAF9; font-size: 12px;")
        outer.addWidget(self.cons_sav_label)

        # 4×3 grid; each cell will show "SignName\nScore" with a heatmap background
        self.cons_sav = QTableWidget()
        self.cons_sav.setColumnCount(3)
        self.cons_sav.setRowCount(4)
        self.cons_sav.horizontalHeader().setVisible(False)
        self.cons_sav.verticalHeader().setVisible(False)
        self.cons_sav.horizontalHeader().setSectionResizeMode(
            QHeaderView.ResizeMode.Stretch)
        self.cons_sav.verticalHeader().setSectionResizeMode(
            QHeaderView.ResizeMode.Stretch)
        self.cons_sav.setMinimumHeight(130)
        self.cons_sav.setMaximumHeight(180)
        outer.addWidget(self.cons_sav)

        # ── BAV section ──
        bav_section_label = QLabel("BAV — Bhinna Ashtakavarga (per planet)")
        bav_section_label.setStyleSheet(
            "font-weight: bold; color: #90CAF9; font-size: 12px;")
        outer.addWidget(bav_section_label)

        bav_scroll = QScrollArea()
        bav_scroll.setWidgetResizable(True)
        bav_scroll.setFrameShape(QFrame.Shape.NoFrame)
        bav_scroll.viewport().setStyleSheet(f"background-color: {BG};")
        bav_scroll.setHorizontalScrollBarPolicy(
            Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        bav_inner = QWidget()
        self.cons_bav_grid = QGridLayout(bav_inner)
        self.cons_bav_grid.setContentsMargins(0, 0, 0, 0)
        self.cons_bav_grid.setSpacing(6)
        bav_scroll.setWidget(bav_inner)
        outer.addWidget(bav_scroll, stretch=1)
        return w



    def _populate_consolidated(self, cd: ChartData):
        self.cons_chart.set_chart_data(cd)
        self._populate_cons_planet_table(cd)
        self._populate_cons_natal_panel(cd)
        self._populate_cons_ashtakavarga(cd)

    def _apply_usl(self):
        """Recompute the User's Special Lagna from the controls and redraw the table."""
        from jhora.calc.special_lagnas import (
            _PLANET_ABBREV, user_special_lagna, UserSpecialLagnaConfig,
        )
        if not getattr(self, "chart_data", None):
            return
        rev_map = {v.lower(): g for g, v in _PLANET_ABBREV.items()}
        graha = rev_map.get(self.usl_planet_combo.currentText().lower())
        if graha is None:
            return
        factor = float(self.usl_factor_spin.value())
        reverse = self.usl_reverse_cb.isChecked()
        config = UserSpecialLagnaConfig(graha, factor, reverse)
        lon = user_special_lagna(self.chart_data, graha, factor, reverse)
        if lon is not None:
            self._usl_config = config
            self._usl_lon = lon
        else:
            self._usl_config = None
            self._usl_lon = None
        self._populate_cons_planet_table(self.chart_data)

    def _populate_cons_planet_table(self, cd: ChartData):
        from jhora.calc.karaka import compute_chara_karakas
        from jhora.charts.varga import VargaChartComputer
        from jhora.types.nakshatra import Nakshatra
        from jhora.types.varga import VargaLevel

        # Chara karakas for suffixes
        planets_dict = {g: {"longitude": p.longitude} for g, p in cd.planets.items()}
        cks = compute_chara_karakas(planets_dict)
        karaka_map = {}
        for ck in cks:
            karaka_map[ck.graha] = ck.short_name

        # Navamsa positions
        try:
            vcc = VargaChartComputer()
            d9 = vcc.compute(cd, VargaLevel.D_9)
            navamsa_map = {g: Rasi.from_longitude(d9.positions[g].longitude).short_name
                          for g in d9.positions}
        except Exception:
            navamsa_map = {}

        bodies = []
        # Lagna
        lr = Rasi.from_longitude(cd.ascendant)
        n_l, p_l = Nakshatra.from_longitude(cd.ascendant)
        deg = int(cd.ascendant)
        min_p = (cd.ascendant - deg) * 60
        min_v = int(min_p)
        sec = int((min_p - min_v) * 60)
        dms = f"{deg}°{min_v:02d}'{sec:02d}\""
        nav_lagna = navamsa_map.get(0, Rasi.from_longitude(cd.ascendant % 30 * 9 % 360).short_name)
        bodies.append(("Lagna", dms, n_l.name.replace("_"," ").title(), p_l,
                       lr.short_name, nav_lagna, "", ""))

        planets_order = [Graha.SUN, Graha.MOON, Graha.MARS, Graha.MERCURY,
                        Graha.JUPITER, Graha.VENUS, Graha.SATURN, Graha.RAHU, Graha.KETU]
        for g in planets_order:
            p = cd.planet(g)
            r = Rasi.from_longitude(p.longitude)
            n, pada = Nakshatra.from_longitude(p.longitude)
            deg = int(p.longitude)
            min_p = (p.longitude - deg) * 60
            min_v = int(min_p)
            sec = int((min_p - min_v) * 60)
            dms = f"{deg}°{min_v:02d}'{sec:02d}\""
            suffix = f" - {karaka_map.get(g, '')}" if g in karaka_map else ""
            name = f"{g.full_name} (R)" if p.is_retrograde else g.full_name
            nav = navamsa_map.get(g, "?")
            bodies.append((name + suffix, dms, n.name.replace("_"," ").title(),
                           pada, r.short_name, nav, "", p.is_retrograde))

        # Built-in lagnas (Bhava, Hora, Ghati, Sree)
        for lagna_name, lagna_data in [
            ("Bhava Lagna", cd.bhava_lagna),
            ("Hora Lagna", cd.hora_lagna),
            ("Ghati Lagna", cd.ghati_lagna),
            ("Sree Lagna", cd.sree_lagna),
        ]:
            if lagna_data:
                lr = Rasi.from_longitude(lagna_data.longitude)
                n, pada = Nakshatra.from_longitude(lagna_data.longitude)
                deg = int(lagna_data.longitude)
                min_p = (lagna_data.longitude - deg) * 60
                min_v = int(min_p)
                sec = int((min_p - min_v) * 60)
                dms_f = f"{deg}°{min_v:02d}'{sec:02d}\""
            bodies.append((lagna_name, dms_f, n.name.replace("_"," ").title(),
                           pada, lr.short_name, "", "", ""))

        # Classic special lagnas not already shown above (Bhrigu Bindu, Indu,
        # Varnada, Pranapada, Vighati, Upapada). Bhava/Hora/Ghati/Sree are
        # handled via cd.*_lagna above, so skip them here.
        from jhora.calc.special_lagnas import compute_special_lagnas
        builtin = {"Bhava Lagna", "Hora Lagna", "Ghati Lagna", "Sree Lagna"}
        for sl in compute_special_lagnas(cd):
            if sl.name in builtin:
                continue
            lr_s = Rasi.from_longitude(sl.longitude)
            n_s, pada_s = Nakshatra.from_longitude(sl.longitude)
            deg_s = int(sl.longitude)
            min_ps = (sl.longitude - deg_s) * 60
            min_vs = int(min_ps)
            sec_s = int((min_ps - min_vs) * 60)
            dms_s = f"{deg_s}°{min_vs:02d}'{sec_s:02d}\""
            bodies.append((sl.name, dms_s, n_s.name.replace("_"," ").title(),
                           pada_s, lr_s.short_name, "", "", ""))

        # User's Special Lagna (optional — added via the Apply button)
        if getattr(self, "_usl_lon", None) is not None and getattr(self, "_usl_config", None) is not None:
            from jhora.calc.special_lagnas import user_special_lagna_name
            usl_lon = self._usl_lon
            usl_name = user_special_lagna_name(self._usl_config)
            lr_u = Rasi.from_longitude(usl_lon)
            n_u, pada_u = Nakshatra.from_longitude(usl_lon)
            deg_u = int(usl_lon)
            min_pu = (usl_lon - deg_u) * 60
            min_vu = int(min_pu)
            sec_u = int((min_pu - min_vu) * 60)
            dms_u = f"{deg_u}°{min_vu:02d}'{sec_u:02d}\""
            bodies.append((usl_name, dms_u, n_u.name.replace("_"," ").title(),
                           pada_u, lr_u.short_name, "", "", ""))

        # Maandi + Gulika
        from jhora.calc.upagraha import compute_solar_upagrahas
        sun_lon = cd.planet(Graha.SUN).longitude

        headers = ["Body", "DMS", "Nakshatra", "Pada", "Rasi", "Nav", "Ld", "M"]
        self.cons_planet_table.setColumnCount(len(headers))
        self.cons_planet_table.setHorizontalHeaderLabels(headers)
        self.cons_planet_table.setRowCount(len(bodies))
        for i, (name, dms_val, nak, pada, rasi, nav, lord, retro) in enumerate(bodies):
            row_data = [name, dms_val, nak, str(pada) if pada else "",
                       rasi, nav, lord, "R" if retro else ""]
            for j, val in enumerate(row_data):
                item = QTableWidgetItem(str(val) if val else "")
                item.setFlags(item.flags() & ~Qt.ItemFlag.ItemIsEditable)
                if "Lagna" in name and not any(x in name for x in ["Hora","Ghati","Bhava"]):
                    item.setForeground(QColor("#e5534b"))
                if isinstance(retro, bool) and retro:
                    item.setForeground(QColor("#e5534b"))
                self.cons_planet_table.setItem(i, j, item)
        self.cons_planet_table.resizeColumnsToContents()

    def _populate_cons_natal_panel(self, cd: ChartData):
        from jhora.types.nakshatra import Nakshatra

        moon = cd.planet(Graha.MOON).longitude
        sun = cd.planet(Graha.SUN).longitude
        tithi_angle = (moon - sun) % 360
        tithi_idx = int(tithi_angle / 12)
        tithi_pct = (1 - (tithi_angle % 12) / 12) * 100
        tithi_names = ["Pratipat","Dwitiya","Tritiya","Chaturthi","Panchami",
                       "Shashthi","Saptami","Ashtami","Navami","Dasami",
                       "Ekadasi","Dwadasi","Trayodasi","Chaturdasi",
                       "Amavasya/Purnima"]
        phase = "Sukla" if tithi_idx < 15 else "Krishna"
        tithi_name = tithi_names[tithi_idx % 15]
        if tithi_idx == 14:
            tithi_name = "Amavasya"
        elif tithi_idx == 29:
            tithi_name = "Purnima"

        # Tithi lord (weekday mapping: Sun=Pratipat...)
        tithi_lords = ["Su","Mo","Ma","Me","Ju","Ve","Sa"]
        tithi_lord = tithi_lords[tithi_idx % 7]

        nak, pada = Nakshatra.from_longitude(moon)
        nak_name = nak.name.replace("_", " ").title()
        nak_pct = (1 - (moon % (360.0/27)) / (360.0/27)) * 100
        # Nakshatra lord from Vimsottari mapping
        nak_lords = ["Ke","Ve","Su","Mo","Ma","Ra","Ju","Sa","Me"]
        nak_lord = nak_lords[nak.value % 9]

        # Yoga: (Sun+Moon)/13°20' → 27 yogas
        yoga_idx = int(((sun + moon) % 360) / (360.0 / 27)) % 27
        yoga_names = ["Vishkambha","Preeti","Aayushman","Saubhagya","Shobhana",
                      "Atiganda","Sukarma","Dhriti","Shoola","Ganda","Vriddhi",
                      "Dhruva","Vyaghaata","Harshana","Vajra","Siddhi",
                      "Vyatipaata","Variyaana","Parigha","Shiva","Siddha",
                      "Saadhya","Shubha","Shukla","Brahma","Indra","Vaidhriti"]
        yoga_name = yoga_names[yoga_idx]
        yoga_lords = ["Su","Mo","Ma","Me","Ju","Ve","Sa"]
        yoga_lord = yoga_lords[yoga_idx % 7]

        # Karana: single canonical computation from elongation.
        from jhora.calc.muhurta import _karana as _canonical_karana
        karana_idx, karana_name = _canonical_karana(sun, moon)
        karana_lords = ["Su","Mo","Ma","Me","Ju","Ve","Sa"]
        karana_lord = karana_lords[karana_idx % 7]

        # Sunrise/sunset via the single precise source (the raw swe call this
        # replaced was rejected by pyswisseph and always showed "N/A").
        try:
            from jhora.calc.muhurta import sunrise_sunset_hours
            tz_east = -ChartBuilder._parse_tz(cd.timezone, cd.birth_date)
            sr_h, ss_h = sunrise_sunset_hours(cd.birth_date, cd.latitude,
                                              cd.longitude, tz_east)
            sunrise = f"{int(sr_h):02d}:{int((sr_h%1)*60):02d}:{int(((sr_h%1)*60%1)*60):02d}"
            sunset = f"{int(ss_h):02d}:{int((ss_h%1)*60):02d}:{int(((ss_h%1)*60%1)*60):02d}"
        except Exception:
            sunrise = "N/A"
            sunset = "N/A"

        # Janma ghatis (1 ghati = 24 min from sunrise)
        birth_h = cd.time_of_day_hours
        try:
            jg = _janma_ghatis(birth_h, sr_h)
        except Exception:
            jg = 0

        # Ayanamsa
        aya_deg = int(cd.ayanamsa_value)
        aya_min = int((cd.ayanamsa_value - aya_deg) * 60)
        aya_sec = int(((cd.ayanamsa_value - aya_deg) * 60 - aya_min) * 60)

        wdays = ["Sunday","Monday","Tuesday","Wednesday","Thursday","Friday","Saturday"]
        wd = wdays[cd.birth_date.weekday()]

        # True birth time (birth_date is date-only by design).
        _bt = int(round(birth_h * 3600)) % 86400
        lines = [
            f"Date:         {cd.birth_date.strftime('%B %d, %Y')}",
            f"Time:         {_bt//3600:02d}:{(_bt%3600)//60:02d}:{_bt%60:02d}",
            f"Time Zone:    {cd.timezone} (West of GMT)" if cd.timezone.startswith("-") else f"Time Zone:    {cd.timezone} (East of GMT)",
            f"Place:        {cd.latitude:.4f}°, {cd.longitude:.4f}°",
            f"",
            f"Tithi:        {phase} {tithi_name} ({tithi_lord}) ({tithi_pct:.1f}% left)",
            f"Vedic Day:    {wd}",
            f"Nakshatra:    {nak_name} ({nak_lord}) ({nak_pct:.1f}% left)",
            f"Yoga:         {yoga_name} ({yoga_lord})",
            f"Karana:       {karana_name} ({karana_lord})",
            f"",
            f"Sunrise:      {sunrise}",
            f"Sunset:       {sunset}",
            f"Janma Ghatis: {jg:.3f}",
            f"Ayanamsa:     {aya_deg}-{aya_min:02d}-{aya_sec:02d} ({cd.ayanamsa_name})",
        ]
        self.cons_natal_panel.setText("\n".join(lines))

    def _populate_cons_ashtakavarga(self, cd: ChartData):
        from jhora.calc.ashtakavarga import (all_bhinna_ashtakavarga,
                                             sarva_ashtakavarga)
        sav = sarva_ashtakavarga(cd)

        # ── Rasi abbreviations (house 0=Ar … 11=Pi) ──
        _RASI = ["Ar", "Ta", "Ge", "Cn", "Le", "Vi",
                 "Li", "Sc", "Sg", "Cp", "Aq", "Pi"]

        # ── SAV: 4×3 grid, each cell = "SignName\nScore", heatmap background ──
        # Score ranges for SAV (0–56): ≥30 strong, 25–29 moderate, 20–24 weak, <20 very weak
        def _sav_bg(score: int) -> QColor:
            if score >= 30:
                return QColor("#1B5E20")   # deep green — strong
            if score >= 25:
                return QColor("#2E7D32")   # medium green — moderate
            if score >= 20:
                return QColor("#BF360C")   # burnt orange — weak
            return QColor("#7B0000")       # deep red — very weak

        for h in range(12):
            r, c = h // 3, h % 3
            score = sav[h]
            item = QTableWidgetItem(f"{_RASI[h]}\n{score}")
            item.setTextAlignment(Qt.AlignmentFlag.AlignCenter)
            item.setFlags(item.flags() & ~Qt.ItemFlag.ItemIsEditable)
            item.setBackground(_sav_bg(score))
            item.setForeground(QColor("#E8E8E8"))   # near-white, not yellow
            self.cons_sav.setItem(r, c, item)
        # Ensure rows are tall enough for two-line cells
        for r in range(4):
            self.cons_sav.setRowHeight(r, 36)

        # ── BAV: clear old widgets ──
        while self.cons_bav_grid.count():
            child = self.cons_bav_grid.takeAt(0)
            if child.widget():
                child.widget().deleteLater()

        from jhora.types.graha import Graha
        bavs = all_bhinna_ashtakavarga(cd)
        planets = [Graha.SUN, Graha.MOON, Graha.MARS, Graha.MERCURY,
                   Graha.JUPITER, Graha.VENUS, Graha.SATURN]

        # BAV score ranges (0–8 per house)
        def _bav_bg(score: int) -> QColor:
            if score >= 5:
                return QColor("#1B5E20")   # green — benefic
            if score == 4:
                return QColor("#33691E")   # lime-dark — slightly benefic
            if score == 3:
                return QColor("#37474F")   # blue-gray — neutral
            if score == 2:
                return QColor("#BF360C")   # burnt orange — weak
            return QColor("#7B0000")       # deep red — very weak

        for i, g in enumerate(planets):
            if g not in bavs:
                continue
            bav = bavs[g]
            grid_row, grid_col = divmod(i, 2)

            # Planet name header (soft cyan — clearly distinct from yellow/white)
            label = QLabel(g.short_name)
            label.setStyleSheet(
                "font-weight: bold; color: #80DEEA; font-size: 11px; padding: 1px 0;")
            self.cons_bav_grid.addWidget(label, grid_row * 2, grid_col)

            # 4×3 table; each cell = "SignAbbr score" with heatmap background
            table = QTableWidget()
            table.setColumnCount(3)
            table.setRowCount(4)
            table.setMaximumHeight(84)
            table.verticalHeader().setVisible(False)
            table.horizontalHeader().setVisible(False)
            table.horizontalHeader().setSectionResizeMode(
                QHeaderView.ResizeMode.Stretch)
            table.verticalHeader().setDefaultSectionSize(18)

            for h in range(12):
                tr, tc = h // 3, h % 3
                score = bav[h]
                item = QTableWidgetItem(f"{_RASI[h]} {score}")
                item.setTextAlignment(Qt.AlignmentFlag.AlignCenter)
                item.setFlags(item.flags() & ~Qt.ItemFlag.ItemIsEditable)
                item.setBackground(_bav_bg(score))
                item.setForeground(QColor("#E0E0E0"))   # light gray — not yellow/white
                table.setItem(tr, tc, item)
            self.cons_bav_grid.addWidget(table, grid_row * 2 + 1, grid_col)

    # ── Navamsa overlay for consolidated charts ──

    def _update_cons_navamsa(self, cd: ChartData):
        from jhora.charts.varga import VargaChartComputer
        from jhora.types.varga import VargaLevel
        comp = VargaChartComputer()
        vcd = comp.compute(cd, VargaLevel.D_9)
        self.cons_navamsa.set_chart_data(cd)
        self.cons_navamsa.set_navamsa_data(vcd.positions)
        self.cons_navamsa.set_navamsa_overlay(True)


class _TeacherWorker(QThread):
    token = pyqtSignal(str)
    done = pyqtSignal()

    def __init__(self, question, chart, provider, base_url, model,
                 history=None, max_context_tokens=4096,
                 preferred_model="", ensure_context=8192,
                 temperature=0.2):
        super().__init__()
        self.question = question
        self.chart = chart
        self.provider = provider
        self.base_url = base_url
        self.model = model
        self.history = history or []
        self.max_context_tokens = max_context_tokens
        self.preferred_model = preferred_model
        self.ensure_context = ensure_context
        self.temperature = temperature
        self.result_history: list = []
        self.result_reset: bool = False
        self.result_sources: list = []

    def run(self):
        try:
            from jhora.ai.engine import AiEngine, AiConfig
            resolver = AiEngine(AiConfig(provider=self.provider,
                                         base_url=self.base_url, model=self.model,
                                         preferred_model=self.preferred_model,
                                         ensure_context=self.ensure_context))
            block = resolver._ensure_chat_model(self.token.emit)
            if block:
                self.done.emit()
                return
            from jhora.ai.teacher import AiTeacher
            teacher = AiTeacher(resolver.config.provider,
                                resolver.config.base_url, resolver.config.model,
                                max_context_tokens=self.max_context_tokens,
                                temperature=self.temperature)
            ans, hist, reset = teacher.chat(
                self.question, chart=self.chart,
                history=self.history, on_token=self.token.emit,
                notify=self.token.emit)
            self.result_history = hist
            self.result_reset = reset
            self.result_sources = list(getattr(teacher, "last_sources", []))
            self.done.emit()
        except Exception as e:
            self.token.emit(str(e))
            self.done.emit()


class _VdbWorker(QThread):
    progress = pyqtSignal(str)
    done = pyqtSignal(bool)
    error = pyqtSignal(str)

    def __init__(self, provider: str):
        super().__init__()
        self.provider = provider

    def run(self):
        import gc
        import time
        try:
            from jhora.ai.embeddings import EmbeddingStore
            self.progress.emit(f"Connecting to {self.provider}...")
            store = EmbeddingStore(provider=self.provider)
            self.progress.emit(f"Server: {store.provider} at {store.base_url}")
            self.progress.emit(f"Model: {store._detect_embedding_model()}")
            self.progress.emit("Starting (batch=5, 1s throttle, 4 books in parallel)...")
            self.progress.emit("")

            def _cb(name, done_chunks, total_chunks):
                self.progress.emit(f"  {name[:40]:<40} {done_chunks}/{total_chunks}")
                gc.collect()

            t0 = time.time()
            count = store.build(batch_size=5, throttle_ms=1000,
                                progress_cb=_cb, jobs=4)
            elapsed = time.time() - t0

            self.progress.emit("")
            self.progress.emit(f"DONE: {count} chunks in {elapsed:.0f}s")
            gc.collect()
            self.done.emit(True)
        except Exception as e:
            self.progress.emit(f"ERROR: {e}")
            self.error.emit(str(e))
            self.done.emit(False)


class _AiWorker(QThread):
    token = pyqtSignal(str)
    done = pyqtSignal()
    error = pyqtSignal(str)
    def __init__(self, engine: AiEngine, mode: str, chart: ChartData,
                 style: str = "", question: str = "", topic: str = "general",
                 history: list = None):
        super().__init__()
        self.engine = engine
        self.mode = mode
        self.chart = chart
        self.style = style
        self.question = question
        self.topic = topic
        self.history = history or []
        self.result_history: list = []
        self.result_reset: bool = False
        self.result_text: str = ""

    def run(self):
        try:
            if self.mode == "interpret":
                self.result_text = self.engine.interpret(
                    self.chart, self.style, self.topic,
                    on_token=self.token.emit, notify=self.token.emit)
            elif self.mode == "remedies":
                self.result_text = self.engine.remedies(
                    self.chart, on_token=self.token.emit,
                    notify=self.token.emit)
            elif self.mode == "ask":
                ans, hist, reset = self.engine.chat(
                    self.chart, self.question,
                    history=self.history, on_token=self.token.emit,
                    notify=self.token.emit)
                self.result_history = hist
                self.result_reset = reset
            self.done.emit()
        except Exception as e:
            self.error.emit(str(e))
