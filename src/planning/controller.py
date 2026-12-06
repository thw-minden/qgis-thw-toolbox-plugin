"""Steuerung der Objektplanung: verbindet Dock, Hotbar, Kartenwerkzeuge und Layer."""

import json
import math

from qgis.core import (
    Qgis,
    QgsCoordinateReferenceSystem,
    QgsCoordinateTransform,
    QgsFeature,
    QgsFeatureRequest,
    QgsGeometry,
    QgsPointXY,
    QgsProject,
    QgsRectangle,
    QgsSettings,
    QgsVectorLayer,
)
from qgis.PyQt.QtCore import QObject, Qt, QTimer, pyqtSignal
from qgis.PyQt.QtWidgets import QApplication

from ..layer.labeling import label_size_pt
from ..logging_utils import get_logger
from ..ui.symbol_picker import Symbol, symbol_catalog, symbol_prefs
from ..util.coordinates import WGS84
from .capacity_dialog import CapacityDialog
from .catalog import FootprintType, fmt_m, load_catalog
from .dimension_handles import read_adjustments
from .dock import PlanningDock
from .drop_filter import PlanningDropFilter
from .export import export_mbtiles, export_selection_kmz
from .geometry import MetricFrame, align_snap, grid_centers, rotated_frame, tent_polygon
from .hotbar import PlanningHotbar
from .label_frame import LabelFrame
from .layers import (
    ALL_ROLES,
    DIMENSION_ADJUST_FIELD,
    FOOTPRINT_ROLES,
    LABEL_ANGLE_FIELD,
    LABEL_DX_FIELD,
    LABEL_DY_FIELD,
    LABEL_EDIT_ROLES,
    LABEL_FIELD,
    LABEL_SIZE_FIELD,
    MEASURE_FIELD,
    MEASURE_ROLES,
    NOTE_ROLES,
    OBJECT_STYLE_ROLES,
    POINT_ROLES,
    ROLE_ARROWS,
    ROLE_CABLES,
    ROLE_DISTRIBUTORS,
    ROLE_GENERATORS,
    ROLE_LIGHTS,
    ROLE_MARKERS,
    ROLE_POINTS,
    ROLE_TENTS,
    ROLE_TEXTS,
    ROLE_VEHICLES,
    ROLE_ZONES,
    SIGN_FIELD,
    SIGN_ROLES,
    TEXT_SIZE_DEFAULT_PT,
    PlanningLayers,
    label_size,
    label_visible,
    sign_visible,
)
from .object_style import ARROWS_BOTH, ARROWS_END, ARROWS_START, ObjectStyle, arrow_mode, object_style_of
from .tools import (
    AreaTool,
    ArrowTool,
    CableTool,
    FootprintTool,
    MarkerTool,
    NoteTool,
    PointTool,
    SelectTool,
    VertexTool,
    ZoneTool,
)
from .zone_style import STYLE_FIELD, ZoneStyle, zone_style_of

logger = get_logger(__name__)

_SETTINGS_PREFIX = "thw_toolbox/objektplanung/"
# Mindestabstand: Zelte (Wege, Abspannung) bzw. Fahrzeuge (Türen, Spiegel)
_DEFAULT_GAPS_M = {ROLE_TENTS: 2.0, ROLE_VEHICLES: 1.0}
_GAP_SETTING_KEYS = {ROLE_TENTS: "abstand", ROLE_VEHICLES: "abstand_fahrzeuge"}
_MSG_TITLE = "Objektplanung"
# Nur Nachbarn in diesem Umkreis kommen als Ausrichtungsziel in Frage (Meter)
_ALIGN_SEARCH_M = 60.0
# Leitungsenden und Punkte, die näher beieinander liegen, gelten als verbunden (Meter)
_CONNECT_TOL_M = 0.5
# Grober Leistungsfaktor: so viel kW liefert ein Stromerzeuger je kVA
_POWER_FACTOR = 0.8
_MAX_GRID = 20
# Zelte/Fahrzeuge, deren Drehung weniger als das abweicht, bekommen einen gemeinsam gedrehten Rahmen (Grad)
_SAME_ROTATION_DEG = 0.5

TOOL_SELECT = "select"
TOOL_TENT = "tent"
TOOL_VEHICLE = "vehicle"
TOOL_AREA = "area"
TOOL_CABLE = "cable"
TOOL_DISTRIBUTOR = "distributor"
TOOL_GENERATOR = "generator"
TOOL_LIGHT = "light"
TOOL_ZONE = "zone"
TOOL_ARROW = "arrow"
TOOL_POINT = "point"
TOOL_TEXT = "text"
TOOL_EDIT = "edit"
TOOL_MARKER = "marker"
# Taktische Zeichen in der Hotbar bzw. auf den Tasten 1–9
MAX_MARKER_SLOTS = 9

POINT_TOOL_ROLES = {TOOL_DISTRIBUTOR: ROLE_DISTRIBUTORS, TOOL_GENERATOR: ROLE_GENERATORS, TOOL_LIGHT: ROLE_LIGHTS}
# Punkte und Texte: per Klick gesetzt, danach gleich beschriftet
NOTE_TOOL_ROLES = {TOOL_POINT: ROLE_POINTS, TOOL_TEXT: ROLE_TEXTS}
# Werkzeuge, deren Typ über ``point_ids`` gewählt wird (Punkt-Objekte, Gebiete, Pfeile, Punkte, Texte)
TYPE_TOOL_ROLES = {**POINT_TOOL_ROLES, TOOL_ZONE: ROLE_ZONES, TOOL_ARROW: ROLE_ARROWS, **NOTE_TOOL_ROLES}
# Umriss eines Punkts bzw. eines Texts ohne gezeichnete Beschriftung (Pixel)
_NOTE_OUTLINE_PX = 6


def _float_or_none(value) -> float | None:
    """Zahl aus einem Attribut; NULL (None bzw. QVariant-NULL unter QGIS 3) ergibt None."""
    if value is None or (hasattr(value, "isNull") and value.isNull()):
        return None
    try:
        return float(value)
    except (TypeError, ValueError):
        return None


class PlanningController(QObject):
    # Typ-Auswahl, Drehung oder Raster wurden geändert → Dock und Hotbar abgleichen
    state_changed = pyqtSignal()
    # Objektplanungs-Dock geöffnet bzw. geschlossen (nicht: als Tab in den Hintergrund gelegt)
    dock_open_changed = pyqtSignal(bool)

    def __init__(self, iface, plugin_dir: str, plugin=None):
        super().__init__()
        self.iface = iface
        self.canvas = iface.mapCanvas()
        self.plugin_dir = plugin_dir
        # THWToolboxPlugin: darüber greift die Auswahl auf die taktischen Zeichen zu
        self.plugin = plugin
        self._toolbox_active = False
        # Taktische Zeichen in einer Mehrfach-/gemischten Auswahl (ein einzelnes Zeichen führt das MoveTool)
        self.marker_sel: set[int] = set()
        # Nächste Auswahl ohne Tabwechsel zu den Details (nach dem Ablegen aus einem Dock)
        self.quiet_selection = False
        self.catalog = load_catalog(plugin_dir)
        self.catalog.zelte.append(FootprintType("eigen", "Eigenes Zelt", 5.0, 5.0, 1.0))
        self.catalog.fahrzeuge.append(
            FootprintType("eigen", "Eigenes Fahrzeug", 6.0, 2.5, 0.0, "THW_Fahrzeuge/Kraftfahrzeug.svg")
        )
        self.layers = PlanningLayers(plugin_dir, self.catalog)
        self.layers.canvas = self.canvas
        self.dock: PlanningDock | None = None
        self.hotbar: PlanningHotbar | None = None
        self._tools: dict[str, object] = {}
        self._capacity_dialog: CapacityDialog | None = None

        settings = QgsSettings()
        self.gaps = {
            role: float(settings.value(_SETTINGS_PREFIX + key, _DEFAULT_GAPS_M[role]))
            for role, key in _GAP_SETTING_KEYS.items()
        }
        self.guy_inside_area = settings.value(_SETTINGS_PREFIX + "abspannung_in_flaeche", True, type=bool)
        self.align_enabled = settings.value(_SETTINGS_PREFIX + "ausrichten", True, type=bool)
        self.hotbar_enabled = settings.value(_SETTINGS_PREFIX + "hotbar", True, type=bool)
        # Neue Linien mit Pfeilspitze am Ende bzw. am Anfang (umschaltbar im ▾ der Hotbar bzw. im Dock)
        self.arrow_heads = settings.value(_SETTINGS_PREFIX + "pfeilspitze", True, type=bool)
        self.arrow_start = settings.value(_SETTINGS_PREFIX + "pfeilspitze_anfang", False, type=bool)
        self._canvas_active = False
        self.rotation = 0.0
        # SVG des Zeichens, das das Werkzeug „Zeichen setzen“ gerade in der Hand hat
        self.marker_path: str | None = None
        self.grid_rows = 1
        self.grid_cols = 1
        # Aus welcher Dock-Gruppe die Flächenprüfung gestartet wurde (Zelte/Fahrzeuge)
        self.area_role = ROLE_TENTS
        self.selected_ids = {role: types[0].id for role, types in self._types_by_role().items() if types}
        self.reel_id = self.catalog.leitungsroller[0].id if self.catalog.leitungsroller else None
        self.point_ids = {
            role: (types[0].id if types else None)
            for role, types in (
                (ROLE_DISTRIBUTORS, self.catalog.verteiler),
                (ROLE_GENERATORS, self.catalog.stromerzeuger),
                (ROLE_LIGHTS, self.catalog.beleuchtung),
                (ROLE_ZONES, self.catalog.gebiete),
                (ROLE_ARROWS, self.catalog.pfeile),
                (ROLE_POINTS, self.catalog.punkte),
                (ROLE_TEXTS, self.catalog.texte),
            )
        }

        self._drop_filter = PlanningDropFilter(self.canvas, self.drop_object)
        self.canvas.viewport().installEventFilter(self._drop_filter)
        self.canvas.mapToolSet.connect(self._on_map_tool_set)
        QgsProject.instance().writeProject.connect(self.layers.on_project_write)
        self.layers.selection_changed.connect(self._on_selection_changed)
        # Rückgängig gilt nur innerhalb eines Projekts; das Dock zeigt nach dem Wechsel das neue Projekt
        QgsProject.instance().cleared.connect(self._on_project_switched)
        QgsProject.instance().readProject.connect(self._on_project_switched)
        QgsProject.instance().layersWillBeRemoved.connect(self._on_layers_will_be_removed)

    # ------------------------------------------------------------------
    # Export für Drohnen
    # ------------------------------------------------------------------

    def export_selection_kmz(self) -> bool:
        """Ausgewählte Objekte als KMZ – mit eigener Bezeichnung und Gestaltung."""
        return export_selection_kmz(self, self.iface.mainWindow())

    def export_mbtiles(self) -> bool:
        """Ganze Objektplanung samt taktischen Zeichen als MBTiles."""
        return export_mbtiles(self, self.iface.mainWindow())

    # ------------------------------------------------------------------
    # Rückgängig / Wiederherstellen
    # ------------------------------------------------------------------

    def _on_project_switched(self, *_args):
        """Projekt geschlossen bzw. geöffnet: Rückgängig beginnt neu, Bilanz und Objektliste zeigen das neue Projekt.

        Die Layer der Objektplanung hat beim Öffnen schon das Plugin übernommen (``_on_project_read``).
        """
        self.layers.history.clear()
        if self.dock is not None:
            self.dock.refresh_summary()

    def _on_layers_will_be_removed(self, layer_ids):
        """Ein Objektplanungs-Layer verschwindet: seine Feature-IDs gelten nicht mehr, Rückgängig beginnt neu.

        Ein neu angelegter Layer zählt wieder ab 1 – alte Schritte träfen sonst fremde Objekte.
        """
        if {lyr.id() for lyr in self.layers.all_layers()} & set(layer_ids):
            self.layers.history.clear()

    def undo(self) -> bool:
        return self._step_history(undo=True)

    def redo(self) -> bool:
        return self._step_history(undo=False)

    def _step_history(self, undo: bool) -> bool:
        history = self.layers.history
        # Eine laufende Punktbearbeitung bzw. Geste zeigt sonst einen veralteten Stand
        if self.active_tool_kind()[0] not in (TOOL_SELECT, None):
            self.back_to_select()
        done = history.undo() if undo else history.redo()
        undo_left, redo_left = history.counts()
        if done:
            text = "Rückgängig gemacht" if undo else "Wiederhergestellt"
            hint = f"{text} – noch {undo_left} rückgängig, {redo_left} wiederherstellbar"
        else:
            hint = "Nichts rückgängig zu machen" if undo else "Nichts wiederherzustellen"
        self.iface.statusBarIface().showMessage(f"Objektplanung: {hint}", 3000)
        return done

    def _on_selection_changed(self):
        if self.plugin is not None:
            self.plugin.schedule_details_update()
        # Erst nach der Auswahl umschalten: das Signal kommt mitten aus select() bzw. einer Mausgeste
        QTimer.singleShot(0, self.edit_single_zone)

    def edit_single_zone(self):
        """Ein einzeln ausgewähltes Gebiet bzw. eine Linie geht direkt in die Punktbearbeitung (wie ein Pfad in Figma).

        Drehen und Skalieren gibt es dafür nicht, verschieben lässt es sich weiterhin
        durch Ziehen im Gebiet bzw. an der Linie. Während einer Mausgeste wartet das bis zum Loslassen.
        """
        kind = self.active_tool_kind()[0]
        if kind not in (TOOL_SELECT, TOOL_EDIT) or QApplication.mouseButtons() != Qt.MouseButton.NoButton:
            return
        shape = self.editable_shape()
        if kind == TOOL_EDIT:
            tool = self._tools.get(TOOL_EDIT)
            if tool is not None and shape == (tool.role, tool.fid):
                return
            # Die Auswahl hat gewechselt (Details-Liste, Duplizieren …): Punktbearbeitung des alten Objekts beenden
            self.back_to_select()
        if shape is not None:
            self.edit_vertices(*shape)

    def unload(self):
        # Vorschau-Intervall der Karte nicht zurückgehalten lassen
        self.layers.release_preview()
        for signal, slot in (
            (QgsProject.instance().cleared, self._on_project_switched),
            (QgsProject.instance().readProject, self._on_project_switched),
            (QgsProject.instance().layersWillBeRemoved, self._on_layers_will_be_removed),
        ):
            try:
                signal.disconnect(slot)
            except (TypeError, RuntimeError):
                pass
        if self.dock:
            try:
                self.dock.visibilityChanged.disconnect(self._on_dock_visibility)
            except (TypeError, RuntimeError):
                pass
        for tool in self._tools.values():
            if self.canvas.mapTool() is tool:
                self.canvas.unsetMapTool(tool)
        self._tools = {}
        try:
            self.canvas.viewport().removeEventFilter(self._drop_filter)
        except RuntimeError:
            pass
        try:
            self.canvas.mapToolSet.disconnect(self._on_map_tool_set)
        except (TypeError, RuntimeError):
            pass
        try:
            QgsProject.instance().writeProject.disconnect(self.layers.on_project_write)
        except (TypeError, RuntimeError):
            pass
        self._close_capacity_dialog()
        if self.hotbar:
            self.hotbar.dispose()
            self.hotbar = None
        if self.dock:
            self.iface.removeDockWidget(self.dock)
            self.dock.deleteLater()
            self.dock = None

    # ------------------------------------------------------------------
    # Dock und Hotbar
    # ------------------------------------------------------------------

    def toggle_dock(self, visible: bool):
        if visible and self.dock is None:
            self.dock = PlanningDock(self, self.iface.mainWindow())
            self.iface.addDockWidget(Qt.DockWidgetArea.RightDockWidgetArea, self.dock)
            self.layers.changed.connect(self.dock.refresh_summary)
            self.dock.visibilityChanged.connect(self._on_dock_visibility)
        if self.dock is None:
            return
        self.dock.setVisible(visible)
        # Knopf in der Werkzeugleiste mitnehmen – visibilityChanged kommt nicht in jedem Fall (Qt 5)
        self.dock_open_changed.emit(self.dock_open())
        if visible:
            self.dock.raise_()
            self.adopt_project_layers()
            self.dock.refresh_summary()
        self._update_canvas_ui(ensure_tool=visible)

    def adopt_project_layers(self):
        """Vorhandene Objektplanung im Projekt übernehmen (frühere Versionen umstellen), ohne neue Layer anzulegen."""
        self.layers._adopt_project_layers()

    def dock_open(self) -> bool:
        # isHidden statt isVisible: ein Dock, das als Tab im Hintergrund liegt, ist weiterhin offen
        return self.dock is not None and not self.dock.isHidden()

    def _on_dock_visibility(self, _visible: bool):
        self.dock_open_changed.emit(self.dock_open())
        self._update_canvas_ui()

    def set_toolbox_active(self, active: bool):
        """Taktische Zeichen ein/aus: Hotbar und Auswahlwerkzeug gelten für Zeichen und Objektplanung."""
        self._toolbox_active = bool(active)
        if not active:
            self.clear_marker_selection()
        self._update_canvas_ui(ensure_tool=active)

    def _update_canvas_ui(self, ensure_tool: bool = False):
        """Hotbar und Details zeigen, solange Toolbox oder Objektplanung offen sind.

        ``ensure_tool``: beim Öffnen die Auswahl (Cursor) aktivieren, falls gerade
        ein fremdes QGIS-Werkzeug aktiv ist. Beim bloßen Tab-Wechsel der Docks nicht.
        """
        wanted = self._toolbox_active or self.dock_open()
        was_active, self._canvas_active = self._canvas_active, wanted
        # Nur beim Öffnen bzw. Schließen: ein vom Nutzer geschlossenes Details-Dock bleibt beim Tabwechsel zu
        if wanted != was_active and self.plugin is not None:
            self.plugin.set_details_open(wanted)
        if not wanted:
            if self.hotbar and not self.hotbar.isHidden():
                self.hotbar.setVisible(False)
            if was_active:
                self.deactivate_tool()
            return
        if not was_active:
            ensure_tool = True
        # Die Hotbar lässt sich in den Einstellungen abschalten – der Cursor wählt trotzdem beides aus
        if not self.hotbar_enabled:
            if self.hotbar and not self.hotbar.isHidden():
                self.hotbar.setVisible(False)
        else:
            if self.hotbar is None:
                self.hotbar = PlanningHotbar(self, self.plugin_dir, self.canvas)
                self.layers.selection_changed.connect(self.hotbar.refresh_selection)
            if self.hotbar.isHidden():
                self.hotbar.setVisible(True)
                self.hotbar.refresh_selection()
        if ensure_tool and self.active_tool_kind()[0] is None:
            self.activate_tool(TOOL_SELECT)

    def set_hotbar_enabled(self, enabled: bool):
        """Hotbar auf der Karte ein-/ausschalten (Einstellungen); die Werkzeuge bleiben im Dock erreichbar."""
        self.hotbar_enabled = bool(enabled)
        QgsSettings().setValue(_SETTINGS_PREFIX + "hotbar", self.hotbar_enabled)
        self._update_canvas_ui()

    def _sync_ui(self):
        if self.dock:
            self.dock.sync_tool_buttons()
        if self.hotbar:
            self.hotbar.sync_tool_buttons()

    def focus_label(self):
        """Doppelklick auf ein Objekt: Bezeichnung in den Details bearbeiten."""
        if self.plugin is not None:
            self.plugin.focus_details_label()

    # ------------------------------------------------------------------
    # Taktische Zeichen (Marker-Layer der Toolbox)
    # ------------------------------------------------------------------

    def marker_tool(self):
        """MoveTool der taktischen Zeichen, solange die Toolbox aktiv und ihr Layer da ist (sonst None)."""
        if not self._toolbox_active or self.plugin is None:
            return None
        tool = self.plugin.move_tool
        if tool is None or not tool._layer_is_usable():
            return None
        return tool

    def layer(self, role: str):
        """Layer einer Rolle – auch der Marker-Layer unter ``ROLE_MARKERS``."""
        if role == ROLE_MARKERS:
            tool = self.marker_tool()
            return tool.layer if tool is not None else None
        return self.layers.layer(role)

    def single_marker(self) -> int | None:
        """Feature-ID des einzeln ausgewählten Zeichens (Rahmen mit Eckpunkten vom MoveTool)."""
        tool = self.marker_tool()
        return tool.selected_fid if tool is not None else None

    def marker_outline(self, feature) -> QgsGeometry:
        tool = self.marker_tool()
        return tool.outline(feature) if tool is not None else QgsGeometry()

    def add_marker_at(self, map_point: QgsPointXY, global_pos):
        """Rechtsklick auf die Karte: taktisches Zeichen im Picker wählen und an der Klickstelle setzen."""
        if self.plugin is None:
            return
        # Erst nach dem Rechtsklick öffnen – Windows liefert danach noch das Kontextmenü-Ereignis
        plugin = self.plugin
        QTimer.singleShot(0, lambda: plugin.pick_marker_at(map_point, global_pos))

    def marker_slots(self) -> tuple[list[Symbol], bool]:
        """Zeichen für Hotbar und Tasten 1–9 und ob es Favoriten sind.

        Die Favoriten in ihrer gemerkten Reihenfolge (fest auf den Tasten); ohne
        Favoriten springen die zuletzt verwendeten Zeichen ein.
        """
        prefs = symbol_prefs(self.plugin_dir)
        favorites = prefs.favorites()
        if favorites:
            return favorites[:MAX_MARKER_SLOTS], True
        return prefs.recent()[:MAX_MARKER_SLOTS], False

    def activate_marker_slot(self, index: int) -> bool:
        """Taste ``index + 1``: das Zeichen von diesem Platz der Hotbar in die Hand nehmen."""
        symbols, _favorites = self.marker_slots()
        if not 0 <= index < len(symbols):
            self._message(
                f"Auf Taste {index + 1} liegt noch kein Zeichen – Favoriten mit dem Stern im Zeichen-Picker merken."
            )
            return False
        return self.activate_tool(TOOL_MARKER, symbols[index].path)

    def place_marker(self, svg_path: str, map_point: QgsPointXY, keep_tool: bool = False) -> bool:
        """Zeichen an ``map_point`` (Karten-CRS) setzen; ohne ``keep_tool`` danach zurück zur Auswahl."""
        if self.plugin is None or not self.plugin.place_marker(svg_path, map_point, select=not keep_tool):
            return False
        symbol_prefs(self.plugin_dir).add_recent(svg_path)
        return True

    def marker_clicked(self):
        """Ein Zeichen wurde angeklickt: rechts kommen seine Details nach vorn."""
        self.layers.selection_changed.emit()

    def _drop_single_marker(self):
        tool = self.marker_tool()
        if tool is not None and tool.selected_fid is not None:
            tool.clear_selection()
            self.plugin.show_marker_placeholder()

    def release_markers(self):
        """Das Auswahlwerkzeug wird verlassen: Zeichen abwählen, ihr Cursor gilt nicht mehr."""
        self._drop_single_marker()
        self.clear_marker_selection()
        tool = getattr(self.plugin, "move_tool", None)
        if tool is not None:
            tool.cursor_proxy = None

    def clear_marker_selection(self):
        """Auswahl der Zeichen verwerfen (z.B. weil der Marker-Layer ausgetauscht wurde)."""
        if self.marker_sel:
            self.marker_sel = set()
            self.layers.selection_changed.emit()

    def _set_marker_selection(self, fids: set[int]):
        """Ein einzelnes Zeichen (ohne weitere Objekte) bekommt den Rahmen des MoveTools, sonst Mehrfachauswahl."""
        tool = self.marker_tool()
        if tool is None:
            self.marker_sel = set()
            return
        others = any(layer.selectedFeatureCount() for layer in self.layers.all_layers())
        if len(fids) == 1 and not others:
            fid = next(iter(fids))
            self.marker_sel = set()
            if tool.selected_fid != fid:
                tool.select_feature(fid)
            self.plugin.show_marker(fid)
        else:
            self._drop_single_marker()
            self.marker_sel = set(fids)
        self.layers.selection_changed.emit()

    # ------------------------------------------------------------------
    # Auswahl / Einstellungen
    # ------------------------------------------------------------------

    def _types_by_role(self) -> dict[str, list[FootprintType]]:
        return {ROLE_TENTS: self.catalog.zelte, ROLE_VEHICLES: self.catalog.fahrzeuge}

    def footprint_types(self, role: str) -> list[FootprintType]:
        return self._types_by_role()[role]

    def current_footprint(self, role: str) -> FootprintType:
        types = self.footprint_types(role)
        return next((t for t in types if t.id == self.selected_ids.get(role)), types[0])

    def select_footprint(self, role: str, type_id: str):
        self.selected_ids[role] = type_id
        self.state_changed.emit()

    def current_reel(self):
        return self.catalog.reel(self.reel_id) if self.reel_id else None

    def point_types(self, role: str) -> list:
        return {
            ROLE_DISTRIBUTORS: self.catalog.verteiler,
            ROLE_GENERATORS: self.catalog.stromerzeuger,
            ROLE_LIGHTS: self.catalog.beleuchtung,
            ROLE_ZONES: self.catalog.gebiete,
            ROLE_ARROWS: self.catalog.pfeile,
            ROLE_POINTS: self.catalog.punkte,
            ROLE_TEXTS: self.catalog.texte,
        }[role]

    def current_point_type(self, role: str):
        types = self.point_types(role)
        return next((t for t in types if t.id == self.point_ids.get(role)), types[0] if types else None)

    def select_point_type(self, role: str, type_id: str):
        self.point_ids[role] = type_id
        self.state_changed.emit()

    def set_rotation(self, value: float):
        self.rotation = float(value) % 360.0
        self.state_changed.emit()

    def set_grid(self, rows: int, cols: int):
        self.grid_rows = max(1, min(_MAX_GRID, int(rows)))
        self.grid_cols = max(1, min(_MAX_GRID, int(cols)))
        self.state_changed.emit()

    def set_gap(self, role: str, value: float):
        self.gaps[role] = max(0.0, float(value))
        QgsSettings().setValue(_SETTINGS_PREFIX + _GAP_SETTING_KEYS[role], self.gaps[role])

    def set_guy_inside_area(self, value: bool):
        self.guy_inside_area = bool(value)
        QgsSettings().setValue(_SETTINGS_PREFIX + "abspannung_in_flaeche", self.guy_inside_area)

    def set_arrow_heads(self, value: bool):
        """Neue Linien mit oder ohne Pfeilspitze am Ende zeichnen."""
        self.arrow_heads = bool(value)
        QgsSettings().setValue(_SETTINGS_PREFIX + "pfeilspitze", self.arrow_heads)
        self.state_changed.emit()

    def set_arrow_start(self, value: bool):
        """Neue Linien mit oder ohne Pfeilspitze am Anfang zeichnen."""
        self.arrow_start = bool(value)
        QgsSettings().setValue(_SETTINGS_PREFIX + "pfeilspitze_anfang", self.arrow_start)
        self.state_changed.emit()

    def set_align_enabled(self, value: bool):
        self.align_enabled = bool(value)
        QgsSettings().setValue(_SETTINGS_PREFIX + "ausrichten", self.align_enabled)
        self.state_changed.emit()

    # ------------------------------------------------------------------
    # Werkzeuge
    # ------------------------------------------------------------------

    def activate_tool(self, kind: str, type_id: str | None = None) -> bool:
        # Auswählen und Zeichen setzen brauchen keine Objektplanungs-Layer – nichts im Projekt anlegen
        if kind == TOOL_SELECT:
            self.layers._adopt_project_layers()
        elif kind == TOOL_MARKER:
            if not type_id:
                return False
            self.marker_path = type_id
        elif not self._ensure_layers():
            self._sync_ui()
            return False
        if kind == TOOL_CABLE and type_id:
            self.reel_id = type_id
        elif kind in TYPE_TOOL_ROLES and type_id:
            self.point_ids[TYPE_TOOL_ROLES[kind]] = type_id
        elif kind == TOOL_AREA and type_id:
            self.area_role = type_id
        elif kind in (TOOL_TENT, TOOL_VEHICLE) and type_id:
            self.selected_ids[ROLE_TENTS if kind == TOOL_TENT else ROLE_VEHICLES] = type_id

        if kind == TOOL_SELECT:
            tool = SelectTool(self.canvas, self)
        elif kind == TOOL_TENT:
            tool = FootprintTool(self.canvas, self, ROLE_TENTS)
        elif kind == TOOL_VEHICLE:
            tool = FootprintTool(self.canvas, self, ROLE_VEHICLES)
        elif kind == TOOL_AREA:
            tool = AreaTool(self.canvas, self)
        elif kind == TOOL_CABLE:
            tool = CableTool(self.canvas, self)
        elif kind == TOOL_ZONE:
            tool = ZoneTool(self.canvas, self)
        elif kind == TOOL_ARROW:
            tool = ArrowTool(self.canvas, self)
        elif kind in NOTE_TOOL_ROLES:
            tool = NoteTool(self.canvas, self, NOTE_TOOL_ROLES[kind])
        elif kind == TOOL_MARKER:
            symbol = symbol_catalog(self.plugin_dir).by_path(type_id)
            tool = MarkerTool(self.canvas, self, type_id, symbol.name if symbol else type_id)
        else:
            tool = PointTool(self.canvas, self, POINT_TOOL_ROLES[kind])
        # Neues Objekt pro Aktivierung: die Rubberbands werden beim Deaktivieren entsorgt
        self._tools[kind] = tool
        self.canvas.setMapTool(tool)
        self.state_changed.emit()
        return True

    def editable_shape(self) -> tuple[str, int] | None:
        """Das einzeln ausgewählte Gebiet bzw. der einzeln ausgewählte Pfeil – nur deren Punkte sind bearbeitbar."""
        selected = self.selection()
        if len(selected) == 1 and selected[0][0] in (ROLE_ZONES, ROLE_ARROWS):
            return selected[0][0], selected[0][1].id()
        return None

    def edit_vertices(self, role: str | None = None, fid: int | None = None) -> bool:
        """In ein Gebiet / einen Pfeil „hineingehen“: Punkte verschieben, einfügen, löschen."""
        if role is None:
            shape = self.editable_shape()
            if shape is None:
                return False
            role, fid = shape
        if role not in (ROLE_ZONES, ROLE_ARROWS) or self.layers.layer(role) is None:
            return False
        self.select([(role, fid)])
        tool = VertexTool(self.canvas, self, role, fid)
        self._tools[TOOL_EDIT] = tool
        self.canvas.setMapTool(tool)
        self.state_changed.emit()
        return True

    def deactivate_tool(self):
        tool = self.canvas.mapTool()
        if tool is not None and tool in self._tools.values():
            self.canvas.unsetMapTool(tool)

    def back_to_select(self):
        """Nach dem Platzieren (Esc / Werkzeug abwählen) zurück zum Auswahlwerkzeug, wie in Figma."""
        if self.active_tool_kind()[0] == TOOL_SELECT:
            self._sync_ui()
            return
        self.activate_tool(TOOL_SELECT)

    def active_tool_kind(self) -> tuple[str | None, str | None]:
        current = self.canvas.mapTool()
        for kind, tool in self._tools.items():
            if tool is current:
                if kind == TOOL_CABLE:
                    return kind, self.reel_id
                if kind in TYPE_TOOL_ROLES:
                    return kind, self.point_ids.get(TYPE_TOOL_ROLES[kind])
                if kind == TOOL_AREA:
                    return kind, self.area_role
                if kind == TOOL_MARKER:
                    return kind, self.marker_path
                return kind, None
        return None, None

    def _on_map_tool_set(self, new_tool, old_tool=None):
        self._sync_ui()

    def on_tool_deactivated(self, tool):
        self._sync_ui()

    def _ensure_layers(self) -> bool:
        crs = self.canvas.mapSettings().destinationCrs()
        if not crs.isValid():
            self._message("Bitte zuerst eine Karte mit gültigem Koordinatensystem laden.", Qgis.MessageLevel.Warning)
            return False
        if not self.layers.ensure(crs):
            self._message("Objektplanungs-Layer konnten nicht angelegt werden (siehe Log).", Qgis.MessageLevel.Critical)
            return False
        if self.dock:
            self.dock.refresh_summary()
        return True

    # ------------------------------------------------------------------
    # Zelte und Fahrzeuge
    # ------------------------------------------------------------------

    def footprint_conflict(
        self, role: str, body_m: QgsGeometry, frame: MetricFrame, exclude: dict | None = None
    ) -> str | None:
        """Name des ersten Zeltes/Fahrzeugs näher als der Mindestabstand von ``role`` (sonst None).

        ``exclude``: ``{role: set(fids)}``, die nicht zählen (z.B. gerade verschobene Objekte).
        """
        gap = self.gaps[role]
        for other_role in FOOTPRINT_ROLES:
            layer = self.layers.layer(other_role)
            if layer is None:
                continue
            skip = (exclude or {}).get(other_role, set())
            search = frame.geom_from_m(body_m.buffer(gap + 1.0, 2), layer.crs()).boundingBox()
            for feat in layer.getFeatures(QgsFeatureRequest().setFilterRect(search)):
                if feat.id() in skip:
                    continue
                other = frame.geom_to_m_from(feat.geometry(), layer.crs())
                if other.distance(body_m) < gap - 0.01:
                    return feat.attribute("bezeichnung") or feat.attribute("typ")
        return None

    def grid_bodies_m(self, role: str, center_m: QgsPointXY) -> list[QgsGeometry]:
        """Grundflächen des aktuellen Rasters (Reihen × Spalten) um ``center_m``."""
        obj = self.current_footprint(role)
        centers = grid_centers(
            center_m, self.grid_rows, self.grid_cols, obj.laenge, obj.breite, self.gaps[role], self.rotation
        )
        return [tent_polygon(c, obj.laenge, obj.breite, self.rotation) for c in centers]

    def place_footprint(self, role: str, center: QgsPointXY, single: bool = False) -> bool:
        """Zelt/Fahrzeug bzw. Raster setzen (``single``: nur eines). Zu geringer Abstand wird nur gemeldet."""
        layer = self.layers.layer(role)
        if layer is None:
            return False
        obj = self.current_footprint(role)
        frame = MetricFrame(layer.crs(), center)
        center_m = frame.point_to_m(center)
        rows, cols = (1, 1) if single else (self.grid_rows, self.grid_cols)
        centers = grid_centers(center_m, rows, cols, obj.laenge, obj.breite, self.gaps[role], self.rotation)
        conflict = next(
            (
                c
                for c in (
                    self.footprint_conflict(role, tent_polygon(p, obj.laenge, obj.breite, self.rotation), frame)
                    for p in centers
                )
                if c
            ),
            None,
        )
        ok = self.add_footprints(role, obj, centers, self.rotation, frame)
        if ok and rows * cols > 1:
            # Das Raster gilt für einen Klick – danach wird wieder einzeln gesetzt
            self.set_grid(1, 1)
        if ok and conflict:
            self._message(
                f"Achtung: Mindestabstand {fmt_m(self.gaps[role])} m zu „{conflict}“ unterschritten.",
                Qgis.MessageLevel.Warning,
            )
        return ok

    def add_footprints(
        self, role: str, obj: FootprintType, centers_m: list[QgsPointXY], rotation: float, frame: MetricFrame
    ) -> bool:
        layer = self.layers.layer(role)
        if layer is None:
            return False
        features = []
        for c in centers_m:
            feat = self.layers.new_feature(role)
            feat.setGeometry(frame.geom_from_m(tent_polygon(c, obj.laenge, obj.breite, rotation), layer.crs()))
            feat.setAttribute("typ_id", obj.id)
            feat.setAttribute("typ", obj.name)
            feat.setAttribute("bezeichnung", "")
            feat.setAttribute("laenge", obj.laenge)
            feat.setAttribute("breite", obj.breite)
            feat.setAttribute("abspannung", obj.abspannung)
            feat.setAttribute("rotation", round(rotation, 2))
            if role == ROLE_VEHICLES and feat.fields().indexFromName(SIGN_FIELD) >= 0:
                # Neue Fahrzeuge zeigen nur ihre Grundfläche; das Zeichen lässt sich in den Details einschalten
                feat.setAttribute(SIGN_FIELD, False)
            features.append(feat)
        return self.layers.add_features(role, features)

    def existing_bodies_m(self, frame: MetricFrame, within_m: QgsGeometry | None = None) -> list[QgsGeometry]:
        """Grundflächen aller platzierten Zelte und Fahrzeuge (metrisch) als Hindernisse."""
        return [g for _role, _fid, g in self._footprints_m(frame, within_m)]

    def _footprints_m(self, frame: MetricFrame, within_m: QgsGeometry | None = None, exclude: dict | None = None):
        result = []
        for role in FOOTPRINT_ROLES:
            layer = self.layers.layer(role)
            if layer is None:
                continue
            skip = (exclude or {}).get(role, set())
            request = QgsFeatureRequest()
            if within_m is not None:
                request.setFilterRect(frame.geom_from_m(within_m, layer.crs()).boundingBox())
            for f in layer.getFeatures(request):
                if f.hasGeometry() and f.id() not in skip:
                    result.append((role, f.id(), frame.geom_to_m_from(f.geometry(), layer.crs())))
        return result

    def align(self, moving_m: QgsGeometry, frame: MetricFrame, rotation: float, gap: float, tol_m: float, exclude=None):
        """Hilfslinien: ``moving_m`` an benachbarten Zelten/Fahrzeugen ausrichten (siehe ``align_snap``)."""
        if not self.align_enabled or moving_m is None or moving_m.isEmpty():
            return None
        search = moving_m.buffer(_ALIGN_SEARCH_M, 2)
        others = [g for _r, _f, g in self._footprints_m(frame, search, exclude)]
        return align_snap(moving_m, others, rotation, gap, tol_m)

    # ------------------------------------------------------------------
    # Auswahl (QGIS-Auswahl in den Objektplanungs-Layern)
    # ------------------------------------------------------------------

    def planning_selection(self) -> list[tuple[str, QgsFeature]]:
        """Ausgewählte Objekte der Objektplanung (ohne taktische Zeichen)."""
        result = []
        for role in ALL_ROLES:
            layer = self.layers.layer(role)
            if layer is not None:
                result.extend((role, f) for f in layer.selectedFeatures())
        return result

    def selection(self) -> list[tuple[str, QgsFeature]]:
        """Gesamte Auswahl; Zeichen einer Mehrfachauswahl stehen unter ``ROLE_MARKERS``."""
        result = self.planning_selection()
        layer = self.layer(ROLE_MARKERS)
        if layer is not None and self.marker_sel:
            feats = [f for f in layer.getFeatures(QgsFeatureRequest().setFilterFids(list(self.marker_sel)))]
            # Inzwischen gelöschte Zeichen fallen aus der Auswahl
            self.marker_sel = {f.id() for f in feats}
            result.extend((ROLE_MARKERS, f) for f in feats if f.hasGeometry())
        return result

    def selection_ids(self) -> dict[str, set[int]]:
        result = {}
        for role in ALL_ROLES:
            layer = self.layers.layer(role)
            if layer is not None and layer.selectedFeatureCount():
                result[role] = set(layer.selectedFeatureIds())
        if self.marker_sel and self.layer(ROLE_MARKERS) is not None:
            result[ROLE_MARKERS] = set(self.marker_sel)
        return result

    def clear_selection(self, keep_single_marker: bool = False):
        for layer in self.layers.all_layers():
            layer.removeSelection()
        if not keep_single_marker:
            self._drop_single_marker()
        self.clear_marker_selection()

    def select(self, hits: list[tuple[str, int]], mode: str = "replace"):
        """``mode``: replace, add oder toggle."""
        by_role: dict[str, set[int]] = {}
        for role, fid in hits:
            by_role.setdefault(role, set()).add(fid)

        markers = set(self.marker_sel)
        single = self.single_marker()
        if single is not None and mode != "replace":
            # Das einzeln ausgewählte Zeichen geht in die Mehrfachauswahl über
            markers.add(single)
        hit_markers = by_role.get(ROLE_MARKERS, set())
        if mode == "replace":
            markers = hit_markers
        elif mode == "add":
            markers |= hit_markers
        else:
            markers ^= hit_markers

        for role in ALL_ROLES:
            layer = self.layers.layer(role)
            if layer is None:
                continue
            ids = by_role.get(role, set())
            if mode == "replace":
                layer.selectByIds(list(ids))
            elif mode == "add" and ids:
                layer.selectByIds(list(ids), Qgis.SelectBehavior.AddToSelection)
            elif mode == "toggle" and ids:
                current = set(layer.selectedFeatureIds())
                layer.selectByIds(list(current.symmetric_difference(ids)))
        self._set_marker_selection(markers)

    def delete_selection(self) -> int:
        count = 0
        single = self.single_marker()
        if single is not None:
            self.marker_tool().clear_selection()
            self.plugin.delete_feature(single)
            self.plugin.show_marker_placeholder()
            count += 1
        for role, fids in self.selection_ids().items():
            if role == ROLE_MARKERS:
                self.marker_sel = set()
                self.plugin.delete_markers(list(fids))
                self.layers.selection_changed.emit()
                count += len(fids)
            elif self.layers.delete_features(role, list(fids)):
                count += len(fids)
        return count

    def transform_selection(self, geometries: dict[str, dict[int, QgsGeometry]], rotation_delta: float = 0.0):
        """Neue Geometrien (Layer-CRS) schreiben; Zelte/Fahrzeuge bekommen ``rotation`` += Delta."""
        for role, geoms in geometries.items():
            if role == ROLE_MARKERS:
                self.plugin.move_markers(geoms)
                self.layers.notify_changed()
                continue
            attrs = None
            if rotation_delta and role in FOOTPRINT_ROLES:
                layer = self.layers.layer(role)
                attrs = {}
                for fid in geoms:
                    old = float(layer.getFeature(fid).attribute("rotation") or 0)
                    attrs[fid] = {"rotation": round((old + rotation_delta) % 360.0, 2)}
            self.layers.change_features(role, geoms, attrs)

    def move_selection(self, geometries: dict[str, dict[int, QgsGeometry]]):
        self.transform_selection(geometries)

    def nudge_selection(self, dx_m: float, dy_m: float):
        """Auswahl um ``dx_m``/``dy_m`` Meter (Ost/Nord) verschieben."""
        result = {}
        for role, f in self.selection():
            if not f.hasGeometry():
                continue
            layer = self.layer(role)
            frame = MetricFrame(layer.crs(), f.geometry().centroid().asPoint())
            g = frame.geom_to_m(f.geometry())
            g.translate(dx_m, dy_m)
            result.setdefault(role, {})[f.id()] = frame.geom_from_m(g)
        self.transform_selection(result)

    def nearest_gap(self, moving_m: QgsGeometry, frame: MetricFrame, exclude=None) -> tuple[float, str] | None:
        """Kleinster Abstand (m) von ``moving_m`` zu einem Zelt/Fahrzeug in der Nähe und dessen Name."""
        if moving_m is None or moving_m.isEmpty():
            return None
        best = None
        search = moving_m.buffer(_ALIGN_SEARCH_M, 2)
        for role, fid, geom in self._footprints_m(frame, search, exclude):
            d = geom.distance(moving_m)
            if best is None or d < best[0]:
                feat = self.layers.layer(role).getFeature(fid)
                best = (d, feat.attribute("bezeichnung") or feat.attribute("typ") or "")
        return best

    def selection_overlay(self) -> tuple[list[QgsGeometry], list[QgsPointXY] | None, str]:
        """Auswahl für das Overlay: Geometrien und Rahmen (Canvas-CRS) plus Badge-Text."""
        selected = self.selection()
        canvas_crs = self.canvas.mapSettings().destinationCrs()
        project = QgsProject.instance()
        geoms = []
        for role, f in selected:
            if not f.hasGeometry():
                continue
            if role == ROLE_MARKERS:
                # Umriss des gezeichneten Symbols statt des bloßen Punkts
                geoms.append(self.marker_outline(f))
                continue
            if role in NOTE_ROLES:
                geoms.append(self.note_outline(role, f))
                continue
            g = QgsGeometry(f.geometry())
            g.transform(QgsCoordinateTransform(self.layers.layer(role).crs(), canvas_crs, project))
            geoms.append(g)
        if not geoms:
            return [], None, ""
        if len(selected) == 1 and selected[0][0] in FOOTPRINT_ROLES:
            # Einzelnes Zelt/Fahrzeug: Rahmen dreht mit dem Objekt (wie in Figma)
            f = selected[0][1]
            ring = geoms[0].asPolygon()[0] if not geoms[0].isMultipart() else geoms[0].asMultiPolygon()[0][0]
            corners = [QgsPointXY(p) for p in ring[:4]]
            # Ecke 4/1 = links (hinten), so liegt der Rahmen „aufrecht“ wie das Objekt
            corners = [corners[3], corners[2], corners[1], corners[0]]
            badge = (
                f"{fmt_m(float(f.attribute('laenge') or 0))} × {fmt_m(float(f.attribute('breite') or 0))} m"
                f" · {fmt_m(round(float(f.attribute('rotation') or 0)))}°"
            )
            return geoms, corners, badge
        rotation = self.common_rotation(selected)
        if rotation is not None:
            # Gleich gedrehte Zelte/Fahrzeuge: Rahmen dreht mit (wie in Figma)
            corners = rotated_frame(geoms, canvas_crs, rotation)
        else:
            box = QgsRectangle(geoms[0].boundingBox())
            for g in geoms[1:]:
                box.combineExtentWith(g.boundingBox())
            corners = [
                QgsPointXY(box.xMinimum(), box.yMaximum()),
                QgsPointXY(box.xMaximum(), box.yMaximum()),
                QgsPointXY(box.xMaximum(), box.yMinimum()),
                QgsPointXY(box.xMinimum(), box.yMinimum()),
            ]
        if len(selected) == 1 and selected[0][0] != ROLE_MARKERS:
            role, f = selected[0]
            # Mehrzeilige Texte: nur die erste Zeile
            badge = ((f.attribute("bezeichnung") or "").strip().splitlines() or [f.attribute("typ") or ""])[0]
        else:
            badge = f"{len(selected)} Objekte"
        return geoms, corners, badge

    def common_rotation(self, selected=None) -> float | None:
        """Gemeinsame Drehung, wenn die Auswahl nur aus gleich gedrehten Zelten/Fahrzeugen besteht.

        Rechtecke, die um Vielfache von 90° versetzt liegen, zählen als gleich gedreht –
        ihre Kanten zeigen in dieselben Richtungen. Sonst None.
        """
        selected = self.selection() if selected is None else selected
        if not selected or any(role not in FOOTPRINT_ROLES for role, _f in selected):
            return None
        rotations = [float(f.attribute("rotation") or 0) for _role, f in selected]
        for rotation in rotations[1:]:
            diff = (rotation - rotations[0]) % 90.0
            if min(diff, 90.0 - diff) > _SAME_ROTATION_DEG:
                return None
        return rotations[0]

    def rotate_selection(self, step: float):
        """Zelte und Fahrzeuge der Auswahl jeweils um die eigene Mitte drehen."""
        for role in FOOTPRINT_ROLES:
            layer = self.layers.layer(role)
            if layer is None or not layer.selectedFeatureCount():
                continue
            geoms, attrs = {}, {}
            for f in layer.selectedFeatures():
                if not f.hasGeometry():
                    continue
                center = f.geometry().centroid().asPoint()
                frame = MetricFrame(layer.crs(), center)
                g = frame.geom_to_m(f.geometry())
                g.rotate(step, frame.point_to_m(center))
                geoms[f.id()] = frame.geom_from_m(g)
                attrs[f.id()] = {"rotation": round((float(f.attribute("rotation") or 0) + step) % 360.0, 2)}
            self.layers.change_features(role, geoms, attrs)

    def set_selection_label(self, text: str):
        for role, fids in self.selection_ids().items():
            if role != ROLE_MARKERS:
                self.layers.change_features(role, {}, {fid: {"bezeichnung": text} for fid in fids})

    def selection_labels_visible(self) -> list[bool]:
        """Je Objekt bzw. Zeichen der Auswahl: wird seine Beschriftung auf der Karte gezeigt?"""
        # Texte zählen nicht mit: sie sind ihre Beschriftung und bleiben immer sichtbar
        return [label_visible(role, f) for role, f in self.selection() if role != ROLE_TEXTS]

    def set_selection_labels_visible(self, visible: bool):
        """Beschriftung der Auswahl ein- oder ausblenden – auch die Zeichen einer Mehrfachauswahl, nie die Texte."""
        for role, fids in self.selection_ids().items():
            if role == ROLE_TEXTS:
                continue
            if role == ROLE_MARKERS:
                for fid in fids:
                    self.plugin.toggle_label_visibility(fid, visible)
                # Zeichen liegen nicht in den Objektplanungs-Layern: die Details eigens auffrischen
                self.layers.notify_changed()
            else:
                self.layers.change_features(role, {}, {fid: {LABEL_FIELD: visible} for fid in fids})

    def toggle_selection_labels(self):
        """Rechtsklick-Menü: sind alle Beschriftungen an, aus – sonst alle an."""
        self.set_selection_labels_visible(not all(self.selection_labels_visible()))

    def selection_label_sizes(self) -> list[float]:
        """Je Objekt bzw. Zeichen der Auswahl: Schriftgröße seiner Beschriftung in pt."""
        return [
            label_size_pt(f, self.plugin.settings) if role == ROLE_MARKERS else label_size(f)
            for role, f in self.selection()
        ]

    def set_selection_label_size(self, size_pt: float):
        """Schriftgröße der Beschriftung für die ganze Auswahl setzen – Objekte wie Zeichen."""
        for role, fids in self.selection_ids().items():
            if role == ROLE_MARKERS:
                for fid in fids:
                    self.plugin.set_label_size(fid, size_pt)
                self.layers.notify_changed()
            else:
                self.layers.change_features(role, {}, {fid: {LABEL_SIZE_FIELD: size_pt} for fid in fids})

    def type_color(self, role: str, feature) -> str:
        """Farbe des Typs (Katalog) – Grundlage der Darstellung ohne eigene Gestaltung."""
        shape_type = self._shape_type(role, feature)
        return shape_type.farbe if shape_type is not None else "#1565c0"

    def _shape_type(self, role: str, feature):
        """Typ eines Gebiets, einer Linie, eines Punkts oder Texts – bei Gebieten auch die früherer Versionen."""
        type_id = feature.attribute("typ_id")
        types = self.catalog.zone_types() if role == ROLE_ZONES else self.point_types(role)
        return next((t for t in types if t.id == type_id), types[0] if types else None)

    def zone_type_color(self, feature) -> str:
        return self.type_color(ROLE_ZONES, feature)

    def _zone_style(self, feature) -> ZoneStyle:
        """Gestaltung eines Gebiets; ohne eigene Angabe nach Typ (Farbe, gefüllt oder nicht)."""
        shape_type = self._shape_type(ROLE_ZONES, feature)
        filled = shape_type.gefuellt if shape_type is not None else True
        return zone_style_of(feature, self.zone_type_color(feature), filled)

    def selection_zone_styles(self) -> list[ZoneStyle]:
        """Gestaltung je ausgewähltem Gebiet (ohne eigene Angabe: nach Typ)."""
        return [self._zone_style(f) for role, f in self.selection() if role == ROLE_ZONES]

    def update_selection_zone_styles(self, changes: dict):
        """Geänderte Angaben (Muster, Farbe, Rand …) auf alle ausgewählten Gebiete anwenden.

        Jedes Gebiet behält dabei seine übrigen Einstellungen, z. B. die eigene Farbe.
        """
        attrs = {
            f.id(): {STYLE_FIELD: self._zone_style(f).updated(**changes).to_json()}
            for role, f in self.selection()
            if role == ROLE_ZONES
        }
        if attrs:
            self.layers.change_features(ROLE_ZONES, {}, attrs)

    def reset_selection_zone_styles(self):
        """Eigene Gestaltung der ausgewählten Gebiete entfernen – wieder Darstellung nach Typ."""
        fids = self.selection_ids().get(ROLE_ZONES, set())
        if fids:
            self.layers.change_features(ROLE_ZONES, {}, {fid: {STYLE_FIELD: None} for fid in fids})

    def selection_style_role(self) -> str | None:
        """Pfeile, Punkte oder Texte: die Rolle, wenn die Auswahl nur aus Objekten dieser einen Rolle besteht."""
        roles = {role for role, _f in self.selection()}
        if len(roles) == 1:
            role = next(iter(roles))
            if role in OBJECT_STYLE_ROLES:
                return role
        return None

    def selection_object_styles(self) -> list[ObjectStyle]:
        """Gestaltung je ausgewähltem Pfeil, Punkt bzw. Text (ohne eigene Angabe: nach Typ)."""
        return [
            object_style_of(f, self.type_color(role, f)) for role, f in self.selection() if role in OBJECT_STYLE_ROLES
        ]

    def update_selection_object_styles(self, changes: dict):
        """Geänderte Angaben (Farbe, Linienbreite, Spitzen …) auf die ausgewählten Pfeile, Punkte und Texte anwenden.

        Jedes Objekt behält dabei seine übrigen Einstellungen, z. B. die eigene Farbe.
        """
        attrs: dict[str, dict] = {}
        for role, f in self.selection():
            if role in OBJECT_STYLE_ROLES:
                style = object_style_of(f, self.type_color(role, f)).updated(**changes)
                attrs.setdefault(role, {})[f.id()] = {STYLE_FIELD: style.to_json()}
        for role, values in attrs.items():
            self.layers.change_features(role, {}, values)

    def reset_selection_object_styles(self):
        """Eigene Gestaltung der ausgewählten Pfeile, Punkte und Texte entfernen – wieder Darstellung nach Typ."""
        for role, fids in self.selection_ids().items():
            if role in OBJECT_STYLE_ROLES:
                self.layers.change_features(role, {}, {fid: {STYLE_FIELD: None} for fid in fids})

    def selection_arrows(self, at_end: bool) -> list[bool]:
        """Je ausgewählter Linie: hat sie eine Pfeilspitze am Ende (``at_end``) bzw. am Anfang?"""
        modes = (ARROWS_END, ARROWS_BOTH) if at_end else (ARROWS_START, ARROWS_BOTH)
        return [
            object_style_of(f, self.type_color(role, f)).arrows in modes
            for role, f in self.selection()
            if role == ROLE_ARROWS
        ]

    def set_selection_arrows(self, at_end: bool, on: bool):
        """Pfeilspitze am Ende bzw. am Anfang der ausgewählten Linien schalten; die am anderen Ende bleibt."""
        attrs = {}
        for role, f in self.selection():
            if role != ROLE_ARROWS:
                continue
            style = object_style_of(f, self.type_color(role, f))
            start = style.arrows in (ARROWS_START, ARROWS_BOTH)
            end = style.arrows in (ARROWS_END, ARROWS_BOTH)
            if at_end:
                end = on
            else:
                start = on
            attrs[f.id()] = {STYLE_FIELD: style.updated(arrows=arrow_mode(start, end)).to_json()}
        if attrs:
            self.layers.change_features(ROLE_ARROWS, {}, attrs)

    def selection_circle_styles(self) -> list[ZoneStyle]:
        """Gestaltung des Radius-Kreises je ausgewähltem Punkt (ohne eigene: in der Farbe des Punkts)."""
        return [
            object_style_of(f, self.type_color(role, f)).circle_style()
            for role, f in self.selection()
            if role == ROLE_POINTS
        ]

    def update_selection_circle_styles(self, changes: dict):
        """Muster, Füllung und Rand des Radius-Kreises der ausgewählten Punkte ändern."""
        attrs = {}
        for role, f in self.selection():
            if role == ROLE_POINTS:
                style = object_style_of(f, self.type_color(role, f))
                circle = style.circle_style().updated(**changes)
                attrs[f.id()] = {STYLE_FIELD: style.updated(circle=circle).to_json()}
        if attrs:
            self.layers.change_features(ROLE_POINTS, {}, attrs)

    def reset_selection_circle_styles(self):
        """Eigene Gestaltung des Radius-Kreises entfernen – er folgt wieder der Farbe des Punkts."""
        attrs = {}
        for role, f in self.selection():
            if role == ROLE_POINTS:
                style = object_style_of(f, self.type_color(role, f))
                attrs[f.id()] = {STYLE_FIELD: style.updated(circle=None).to_json()}
        if attrs:
            self.layers.change_features(ROLE_POINTS, {}, attrs)

    def selection_dimensions(self) -> list[bool]:
        """Je ausgewähltem Punkt, Linie bzw. Gebiet: stehen seine Maße auf der Karte?"""
        return [
            bool(_float_or_none(f.attribute(MEASURE_FIELD)))
            for role, f in self.selection()
            if role in MEASURE_ROLES and f.fields().indexFromName(MEASURE_FIELD) >= 0
        ]

    def set_selection_dimensions(self, shown: bool):
        """Maße (Radius bzw. Segmentlängen) der Auswahl auf der Karte ein- oder ausblenden."""
        for role, fids in self.selection_ids().items():
            if role in MEASURE_ROLES:
                self.layers.change_features(role, {}, {fid: {MEASURE_FIELD: bool(shown)} for fid in fids})
                self.layers.refresh_dimensions(role)

    def dimension_target(self) -> tuple[str, QgsFeature] | None:
        """Das einzeln ausgewählte Objekt, dessen Maße auf der Karte stehen (Punkt nur mit Radius)."""
        selected = self.selection()
        if len(selected) != 1:
            return None
        role, feature = selected[0]
        if role not in MEASURE_ROLES or not _float_or_none(feature.attribute(MEASURE_FIELD)):
            return None
        if role == ROLE_POINTS and not (_float_or_none(feature.attribute("radius")) or 0) > 0:
            return None
        return role, feature

    def set_dimension_adjustment(self, role: str, fid: int, key: str, adjust: dict):
        """Anpassung eines einzelnen Maßes (Versatz, Größe, ausgeblendet) speichern."""
        layer = self.layers.layer(role)
        feature = layer.getFeature(fid) if layer is not None else None
        if feature is None or not feature.isValid():
            return
        adjustments = read_adjustments(feature)
        adjustments[key] = adjust
        self.layers.change_features(role, {}, {fid: {DIMENSION_ADJUST_FIELD: json.dumps(adjustments)}})

    def selection_dimensions_adjusted(self) -> bool:
        """Hat ein ausgewähltes Objekt von Hand verschobene, skalierte oder ausgeblendete Maße?"""
        return any(read_adjustments(f) for role, f in self.selection() if role in MEASURE_ROLES)

    def reset_selection_dimension_adjustments(self):
        """Alle Maße der Auswahl wieder an ihren gewohnten Platz, in Normalgröße und sichtbar."""
        for role, fids in self.selection_ids().items():
            if role in MEASURE_ROLES:
                self.layers.change_features(role, {}, {fid: {DIMENSION_ADJUST_FIELD: None} for fid in fids})

    def set_vertices(self, role: str, fid: int, points_wgs: list[QgsPointXY]) -> bool:
        """Punkte eines Texts, Punkts, einer Linie bzw. eines Gebiets aus Koordinaten (WGS 84) neu setzen."""
        layer = self.layers.layer(role)
        if layer is None or not points_wgs:
            return False
        transform = QgsCoordinateTransform(WGS84, layer.crs(), QgsProject.instance())
        points = [transform.transform(p) for p in points_wgs]
        old = layer.getFeature(fid)
        old_geom = old.geometry() if old.isValid() and old.hasGeometry() else QgsGeometry()
        multi = not old_geom.isEmpty() and old_geom.isMultipart()
        # Die Tabelle zeigt den Außenring bzw. die Linie des ersten Teils (``vertex_points``): nur der wird
        # ersetzt, Löcher und weitere Teile – etwa mit den Werkzeugen von QGIS gezeichnet – bleiben
        if role in NOTE_ROLES:
            geom = QgsGeometry.fromPointXY(points[0])
        elif role == ROLE_ZONES:
            if len(points) < 3:
                return False
            polygons = (
                (old_geom.asMultiPolygon() if multi else [old_geom.asPolygon()]) if not old_geom.isEmpty() else []
            )
            first = [points + [points[0]]] + (list(polygons[0][1:]) if polygons and polygons[0] else [])
            polygons = [first] + list(polygons[1:])
            geom = QgsGeometry.fromMultiPolygonXY(polygons) if multi else QgsGeometry.fromPolygonXY(first)
        else:
            if len(points) < 2:
                return False
            parts = (old_geom.asMultiPolyline() if multi else [old_geom.asPolyline()]) if not old_geom.isEmpty() else []
            parts = [points] + list(parts[1:])
            geom = QgsGeometry.fromMultiPolylineXY(parts) if multi else QgsGeometry.fromPolylineXY(points)
        # Andere Punktzahl: die Segmente sind neu nummeriert, angepasste Maße passen nicht mehr
        attrs = None
        if role in MEASURE_ROLES and old.isValid() and old.hasGeometry():
            if old.geometry().constGet().nCoordinates() != geom.constGet().nCoordinates():
                attrs = {fid: {DIMENSION_ADJUST_FIELD: None}}
        return self.layers.change_features(role, {fid: geom}, attrs)

    def selection_radii(self) -> list[float]:
        """Radius-Kreis je ausgewähltem Punkt (Meter, 0 = keiner)."""
        return [float(f.attribute("radius") or 0) for role, f in self.selection() if role == ROLE_POINTS]

    def set_selection_radius(self, radius_m: float):
        fids = self.selection_ids().get(ROLE_POINTS, set())
        if fids:
            value = max(0.0, float(radius_m))
            self.layers.change_features(ROLE_POINTS, {}, {fid: {"radius": value} for fid in fids})

    def selection_signs_visible(self) -> list[bool]:
        """Je Fahrzeug, Stromerzeuger bzw. Leuchte der Auswahl: zeigt es sein taktisches Zeichen?"""
        return [sign_visible(f) for role, f in self.selection() if role in SIGN_ROLES]

    def set_selection_signs_visible(self, visible: bool):
        """Taktisches Zeichen der ausgewählten Fahrzeuge, Stromerzeuger und Leuchten ein- oder ausblenden."""
        for role, fids in self.selection_ids().items():
            if role in SIGN_ROLES:
                self.layers.change_features(role, {}, {fid: {SIGN_FIELD: visible} for fid in fids})

    def toggle_selection_signs(self):
        """Rechtsklick-Menü: sind alle Zeichen an, aus – sonst alle an."""
        self.set_selection_signs_visible(not all(self.selection_signs_visible()))

    def duplicate_selection(self, offset: bool = True) -> int:
        """Auswahl kopieren, um ihre Breite + Mindestabstand versetzt; die Kopien werden ausgewählt.

        ``offset=False`` legt die Kopien deckungsgleich ab (Alt+Ziehen zieht sie dann weg).
        Taktische Zeichen werden mitkopiert – auch das einzeln ausgewählte.
        """
        selected = self.selection()
        single = self.single_marker()
        marker_layer = self.layer(ROLE_MARKERS)
        if single is not None and marker_layer is not None and not self.marker_sel:
            feat = marker_layer.getFeature(single)
            if feat.isValid() and feat.hasGeometry():
                selected.append((ROLE_MARKERS, feat))
        if not selected:
            return 0
        canvas_crs = self.canvas.mapSettings().destinationCrs()
        project = QgsProject.instance()
        bbox = None
        for role, f in selected:
            if role == ROLE_MARKERS:
                # Zeichen sind Punkte – für den Versatz zählt der Rahmen ihres Symbols
                g = self.marker_outline(f)
            elif role in NOTE_ROLES:
                # Ebenso Punkte und Texte: es zählt die Beschriftung
                g = self.note_outline(role, f)
            else:
                g = QgsGeometry(f.geometry())
                g.transform(QgsCoordinateTransform(self.layers.layer(role).crs(), canvas_crs, project))
            if bbox is None:
                bbox = QgsRectangle(g.boundingBox())
            else:
                bbox.combineExtentWith(g.boundingBox())
        frame = MetricFrame(canvas_crs, bbox.center())
        width_m = frame.geom_to_m(QgsGeometry.fromRect(bbox)).boundingBox().width()
        gap = max(self.gaps.get(role, 0.0) for role, _f in selected)
        shift_m = width_m + max(gap, 1.0) if offset else 0.0

        new_by_role: dict[str, list[QgsFeature]] = {}
        marker_geoms = {}
        for role, f in selected:
            layer = self.layer(role)
            g = frame.geom_to_m_from(f.geometry(), layer.crs())
            g.translate(shift_m, 0.0)
            if role == ROLE_MARKERS:
                marker_geoms[f.id()] = frame.geom_from_m(g, layer.crs())
                continue
            copy = QgsFeature(f)
            copy.setId(-1)
            copy.setGeometry(frame.geom_from_m(g, layer.crs()))
            # Primärschlüssel des GeoPackages nicht mitkopieren
            fid_idx = layer.fields().indexOf("fid")
            if fid_idx >= 0:
                copy.setAttribute(fid_idx, None)
            new_by_role.setdefault(role, []).append(copy)

        hits = []
        for role, feats in new_by_role.items():
            layer = self.layers.layer(role)
            before = set(layer.allFeatureIds())
            self.layers.add_features(role, feats)
            hits.extend((role, fid) for fid in set(layer.allFeatureIds()) - before)
        if marker_geoms:
            self._drop_single_marker()
            hits.extend((ROLE_MARKERS, fid) for fid in self.plugin.duplicate_markers(list(marker_geoms), marker_geoms))
        self.select(hits)
        return len(hits)

    # ------------------------------------------------------------------
    # Flächen-Kapazität
    # ------------------------------------------------------------------

    def area_m2(self, geom: QgsGeometry, crs: QgsCoordinateReferenceSystem) -> float:
        if geom is None or geom.isEmpty():
            return 0.0
        frame = MetricFrame(crs, geom.centroid().asPoint())
        return frame.geom_to_m(geom).area()

    def evaluate_area(self, geom: QgsGeometry, crs: QgsCoordinateReferenceSystem):
        if not self._ensure_layers():
            return
        self._close_capacity_dialog()
        self._capacity_dialog = CapacityDialog(self, geom, crs, self.area_role, self.iface.mainWindow())
        self._capacity_dialog.show()

    def _close_capacity_dialog(self):
        if self._capacity_dialog is not None:
            try:
                self._capacity_dialog.close()
            except RuntimeError:
                pass  # schon durch WA_DeleteOnClose gelöscht
            self._capacity_dialog = None

    def evaluate_selected_area(self, role: str = ROLE_TENTS):
        self.area_role = role
        layer = self.iface.activeLayer()
        if (
            not isinstance(layer, QgsVectorLayer)
            or layer.geometryType() != Qgis.GeometryType.Polygon
            or layer.selectedFeatureCount() == 0
        ):
            self._message(
                "Bitte im Layerbaum einen Flächen-Layer aktivieren und darin eine oder mehrere Flächen auswählen.",
                Qgis.MessageLevel.Info,
            )
            return
        geom = QgsGeometry.unaryUnion([f.geometry() for f in layer.selectedFeatures() if f.hasGeometry()])
        self.evaluate_area(geom, layer.crs())

    # ------------------------------------------------------------------
    # Strom und Beleuchtung
    # ------------------------------------------------------------------

    def place_cable(self, points: list[QgsPointXY], length_m: float) -> bool:
        return self.place_cables([(points, length_m)])

    def place_cables(self, pieces: list[tuple[list[QgsPointXY], float]]) -> bool:
        """Eine Strecke aus mehreren Leitungsrollern: je Stück ``(Punkte im Layer-CRS, Länge m)`` ein Feature."""
        reel = self.current_reel()
        if reel is None or not pieces:
            return False
        features = []
        for points, length_m in pieces:
            feat = self.layers.new_feature(ROLE_CABLES)
            feat.setGeometry(QgsGeometry.fromPolylineXY(points))
            feat.setAttribute("typ_id", reel.id)
            feat.setAttribute("typ", reel.name)
            feat.setAttribute("bezeichnung", "")
            feat.setAttribute("max_laenge", reel.laenge)
            feat.setAttribute("laenge", round(length_m, 1))
            features.append(feat)
        return self.layers.add_features(ROLE_CABLES, features)

    def place_point(self, role: str, point: QgsPointXY) -> bool:
        obj = self.current_point_type(role)
        if obj is None:
            return False
        feat = self.layers.new_feature(role)
        feat.setGeometry(QgsGeometry.fromPointXY(point))
        feat.setAttribute("typ_id", obj.id)
        feat.setAttribute("typ", obj.name)
        feat.setAttribute("bezeichnung", "")
        if role == ROLE_GENERATORS:
            feat.setAttribute("leistung_kva", obj.leistung_kva)
        elif role == ROLE_LIGHTS:
            feat.setAttribute("leistung_w", obj.leistung_w)
            feat.setAttribute("radius", obj.radius)
        return self.layers.add_features(role, [feat])

    # ------------------------------------------------------------------
    # Punkte und Texte
    # ------------------------------------------------------------------

    def place_note(self, role: str, point: QgsPointXY, keep_tool: bool = False) -> bool:
        """Punkt bzw. Text an ``point`` (Layer-CRS) setzen; ohne ``keep_tool`` wird er ausgewählt und beschriftet."""
        layer = self.layers.layer(role)
        obj = self.current_point_type(role)
        if layer is None or obj is None:
            return False
        feat = self.layers.new_feature(role)
        feat.setGeometry(QgsGeometry.fromPointXY(point))
        feat.setAttribute("typ_id", obj.id)
        feat.setAttribute("typ", obj.name)
        if role == ROLE_TEXTS:
            # Ein Text ohne Inhalt wäre unsichtbar – der Platzhalter ist in den Details gleich markiert
            feat.setAttribute("bezeichnung", "Text")
            feat.setAttribute(LABEL_SIZE_FIELD, TEXT_SIZE_DEFAULT_PT)
        else:
            feat.setAttribute("bezeichnung", "")
            feat.setAttribute("radius", 0.0)
        before = set(layer.allFeatureIds())
        if not self.layers.add_features(role, [feat]):
            return False
        if keep_tool:
            return True
        self.back_to_select()
        self.select([(role, fid) for fid in set(layer.allFeatureIds()) - before])
        # Erst nach dem Umschalten der Details: dort steht dann der neue Punkt bzw. Text
        QTimer.singleShot(0, self.focus_label)
        return True

    def _note_labels(self, positions, roles_wanted=NOTE_ROLES) -> list[tuple[str, int, QgsGeometry]]:
        """Beschriftungen der Rollen ``roles_wanted`` als (Rolle, Feature-ID, Umriss im Canvas-CRS)."""
        roles = {}
        for role in roles_wanted:
            layer = self.layers.layer(role)
            if layer is not None:
                roles[layer.id()] = role
        result = []
        for pos in positions:
            role = roles.get(pos.layerID)
            if role is None or pos.isUnplaced:
                continue
            geom = pos.labelGeometry if hasattr(pos, "labelGeometry") else QgsGeometry()
            if geom is None or geom.isEmpty():
                geom = QgsGeometry.fromRect(pos.labelRect)
            result.append((role, pos.featureId, QgsGeometry(geom)))
        return result

    def label_at(self, map_point: QgsPointXY) -> tuple[str, QgsFeature] | None:
        """Text, Punkt, Linie oder Gebiet, dessen Beschriftung unter ``map_point`` (Canvas-CRS) liegt."""
        results = self.canvas.labelingResults()
        if results is None:
            return None
        for role, fid, _geom in self._note_labels(results.labelsAtPosition(map_point), LABEL_EDIT_ROLES):
            feat = self.layers.layer(role).getFeature(fid)
            if feat.isValid():
                return role, feat
        return None

    def note_outline(self, role: str, feature) -> QgsGeometry:
        """Umriss eines Punkts bzw. Texts im Canvas-CRS: Punkt samt gezeichneter Beschriftung.

        Ohne gezeichnete Beschriftung (noch nicht gerendert, ausgeblendet) ein kleines Quadrat um den Punkt.
        """
        canvas_crs = self.canvas.mapSettings().destinationCrs()
        point = QgsGeometry(feature.geometry())
        point.transform(QgsCoordinateTransform(self.layers.layer(role).crs(), canvas_crs, QgsProject.instance()))
        center = point.asPoint()
        half = _NOTE_OUTLINE_PX * self.canvas.mapUnitsPerPixel()
        box = QgsRectangle(center.x() - half, center.y() - half, center.x() + half, center.y() + half)
        results = self.canvas.labelingResults()
        if results is not None:
            for hit_role, fid, geom in self._note_labels(results.labelsWithinRect(self.canvas.extent())):
                if hit_role == role and fid == feature.id():
                    label_box = geom.boundingBox()
                    # Ein Text ist seine Beschriftung; ein Punkt umfasst Punkt und Beschreibung
                    if role == ROLE_TEXTS:
                        return QgsGeometry.fromRect(label_box)
                    box.combineExtentWith(label_box)
                    break
        return QgsGeometry.fromRect(box)

    # ------------------------------------------------------------------
    # Beschriftung frei platzieren (Texte, Punkte, Linien, Gebiete)
    # ------------------------------------------------------------------

    def label_target(self) -> tuple[str, QgsFeature] | None:
        """Das einzeln ausgewählte Objekt, dessen Beschriftung sich verschieben, skalieren und drehen lässt."""
        selected = self.selection()
        if len(selected) != 1:
            return None
        role, feature = selected[0]
        if role not in LABEL_EDIT_ROLES or not (feature.attribute("bezeichnung") or "").strip():
            return None
        if role != ROLE_TEXTS and not label_visible(role, feature):
            return None
        return role, feature

    def label_frame(self, role: str, feature) -> LabelFrame | None:
        """Gezeichnete Beschriftung als gedrehter Rahmen im Canvas-CRS; None, wenn sie nicht zu sehen ist."""
        results = self.canvas.labelingResults()
        if results is None:
            return None
        for hit_role, fid, geom in self._note_labels(results.labelsWithinRect(self.canvas.extent()), (role,)):
            if hit_role != role or fid != feature.id():
                continue
            angle = _float_or_none(feature.attribute(LABEL_ANGLE_FIELD))
            return LabelFrame.from_geometry(geom, angle, label_size(feature))
        return None

    def label_anchor(self, role: str, feature) -> QgsPointXY:
        """Ankerpunkt der Beschriftung im Layer-CRS – wie ``layers.label_anchor_expr``."""
        geom = feature.geometry()
        if role == ROLE_ZONES:
            return geom.centroid().asPoint()
        if role == ROLE_ARROWS:
            return geom.interpolate(geom.length() / 2.0).asPoint()
        return geom.asPoint()

    def set_label_placement(self, role: str, fid: int, center: QgsPointXY, angle: float, size_pt: float):
        """Beschriftung mit ihrer Mitte an ``center`` (Canvas-CRS) legen, gedreht um ``angle`` Grad im Uhrzeigersinn.

        Gespeichert wird der Versatz zum Ankerpunkt – verschiebt man das Objekt, wandert die Beschriftung mit.
        Ein Text ist seine Beschriftung: er selbst wird verschoben.
        """
        layer = self.layers.layer(role)
        feature = layer.getFeature(fid) if layer is not None else None
        if feature is None or not feature.isValid() or not feature.hasGeometry():
            return
        point = QgsCoordinateTransform(
            self.canvas.mapSettings().destinationCrs(), layer.crs(), QgsProject.instance()
        ).transform(center)
        angle = (angle + 180.0) % 360.0 - 180.0
        attrs = {
            LABEL_ANGLE_FIELD: round(angle, 1) if abs(angle) >= 0.05 else None,
            LABEL_SIZE_FIELD: round(size_pt, 1),
        }
        if role == ROLE_TEXTS:
            self.layers.change_features(role, {fid: QgsGeometry.fromPointXY(point)}, {fid: attrs})
            return
        anchor = self.label_anchor(role, feature)
        attrs[LABEL_DX_FIELD] = point.x() - anchor.x()
        attrs[LABEL_DY_FIELD] = point.y() - anchor.y()
        self.layers.change_features(role, {}, {fid: attrs})

    def annotation_objects(self) -> list[tuple[str, list[tuple[str, int, str]]]]:
        """Texte, Punkte, Linien und Gebiete fürs Dock: je Art (Titel, [(Rolle, Feature-ID, Name)]), ohne leere."""
        result = []
        kinds = ((ROLE_TEXTS, "Texte"), (ROLE_POINTS, "Punkte"), (ROLE_ARROWS, "Linien"), (ROLE_ZONES, "Gebiete"))
        for role, title in kinds:
            layer = self.layers.layer(role)
            if layer is None:
                continue
            entries = []
            for f in layer.getFeatures():
                # Mehrzeilige Texte: die erste Zeile; ohne Bezeichnung der Typ
                lines = (f.attribute("bezeichnung") or "").strip().splitlines()
                entries.append((role, f.id(), lines[0] if lines else (f.attribute("typ") or title)))
            if entries:
                result.append((title, sorted(entries, key=lambda e: e[2].lower())))
        return result

    def select_and_show(self, role: str, fid: int):
        """Objekt auswählen und die Karte darauf mitten (Maßstab bleibt)."""
        layer = self.layers.layer(role)
        feature = layer.getFeature(fid) if layer is not None else None
        if feature is None or not feature.isValid() or not feature.hasGeometry():
            return
        self.back_to_select()
        self.select([(role, fid)])
        center = QgsGeometry(feature.geometry())
        center.transform(
            QgsCoordinateTransform(layer.crs(), self.canvas.mapSettings().destinationCrs(), QgsProject.instance())
        )
        self.canvas.setCenter(center.centroid().asPoint())
        self.canvas.refresh()

    def selection_labels_placed(self) -> bool:
        """Hat ein ausgewähltes Objekt eine von Hand verschobene oder gedrehte Beschriftung?"""
        fields = (LABEL_DX_FIELD, LABEL_DY_FIELD, LABEL_ANGLE_FIELD)
        return any(
            _float_or_none(f.attribute(name)) is not None
            for role, f in self.selection()
            if role in LABEL_EDIT_ROLES
            for name in fields
            if f.fields().indexFromName(name) >= 0
        )

    def reset_selection_label_placement(self):
        """Beschriftung der Auswahl wieder an ihren gewohnten Platz, ungedreht."""
        cleared = {LABEL_DX_FIELD: None, LABEL_DY_FIELD: None, LABEL_ANGLE_FIELD: None}
        for role, fids in self.selection_ids().items():
            if role in LABEL_EDIT_ROLES:
                self.layers.change_features(role, {}, {fid: dict(cleared) for fid in fids})

    # ------------------------------------------------------------------
    # Gebiete und Pfeile
    # ------------------------------------------------------------------

    def place_shape(self, role: str, geom: QgsGeometry, crs: QgsCoordinateReferenceSystem) -> bool:
        """Gezeichnetes Gebiet (Polygon) bzw. gezeichneten Pfeil (Linie) im aktuellen Typ ablegen."""
        layer = self.layers.layer(role)
        obj = self.current_point_type(role)
        if layer is None or obj is None or geom is None or geom.isEmpty():
            return False
        geom = QgsGeometry(geom)
        geom.transform(QgsCoordinateTransform(crs, layer.crs(), QgsProject.instance()))
        if geom.isMultipart():
            # Sich selbst kreuzende Umrisse zerfallen beim Reparieren – das größte Teil zählt
            parts = geom.asGeometryCollection()
            if parts:
                geom = max(parts, key=lambda g: g.area() if role == ROLE_ZONES else g.length())
        feat = self.layers.new_feature(role)
        feat.setGeometry(geom)
        feat.setAttribute("typ_id", obj.id)
        feat.setAttribute("typ", obj.name)
        feat.setAttribute("bezeichnung", "")
        arrows = arrow_mode(self.arrow_start, self.arrow_heads)
        if role == ROLE_ARROWS and arrows != ARROWS_END:
            # Spitze am Ende ist die Darstellung nach Typ – nur Abweichungen brauchen eine eigene Gestaltung
            feat.setAttribute(STYLE_FIELD, ObjectStyle.default(obj.farbe).updated(arrows=arrows).to_json())
        return self.layers.add_features(role, [feat])

    # ------------------------------------------------------------------
    # Drag & Drop aus dem Dock
    # ------------------------------------------------------------------

    def drop_object(self, kind: str, type_id: str | None, map_point: QgsPointXY) -> bool:
        """Aus dem Dock auf die Karte gezogenes Objekt an ``map_point`` (Karten-CRS) setzen und auswählen."""
        if kind in (TOOL_TENT, TOOL_VEHICLE):
            role = ROLE_TENTS if kind == TOOL_TENT else ROLE_VEHICLES
        elif kind in POINT_TOOL_ROLES:
            role = POINT_TOOL_ROLES[kind]
        else:
            return False
        if not self._ensure_layers():
            return False
        layer = self.layers.layer(role)
        point = self.canvas.mapSettings().mapToLayerCoordinates(layer, map_point)
        before = set(layer.allFeatureIds())
        if role in FOOTPRINT_ROLES:
            if type_id:
                self.selected_ids[role] = type_id
            ok = self.place_footprint(role, point, single=True)
        else:
            if type_id:
                self.point_ids[role] = type_id
            ok = self.place_point(role, point)
        # Wie beim Ablegen eines taktischen Zeichens: das neue Objekt ist direkt greifbar,
        # die Objektplanung bleibt vorn, damit gleich das nächste gezogen werden kann
        self.back_to_select()
        self.quiet_selection = True
        self.select([(role, fid) for fid in set(layer.allFeatureIds()) - before])
        self.state_changed.emit()
        return ok

    def snap_target(self, map_point: QgsPointXY, tolerance: float, target_crs) -> QgsPointXY | None:
        """Nächster Stromerzeuger, Verteiler, Leuchte bzw. nächstes Leitungsende im Fangradius (in ``target_crs``)."""
        return self._nearest_point((*POINT_ROLES, ROLE_CABLES), map_point, tolerance, target_crs)

    def shape_snap_target(self, map_point: QgsPointXY, tolerance: float) -> QgsPointXY | None:
        """Nächster gesetzter Punkt im Fangradius (Canvas-CRS): Eckpunkte von Gebieten und Linien rasten dort ein."""
        return self._nearest_point((ROLE_POINTS,), map_point, tolerance, self.canvas.mapSettings().destinationCrs())

    def _nearest_point(self, roles, map_point: QgsPointXY, tolerance: float, target_crs) -> QgsPointXY | None:
        """Nächster Punkt der ``roles`` im Fangradius um ``map_point`` (Canvas-CRS), umgerechnet nach ``target_crs``."""
        canvas_crs = self.canvas.mapSettings().destinationCrs()
        project = QgsProject.instance()
        best, best_d = None, tolerance
        for role in roles:
            layer = self.layers.layer(role)
            if layer is None:
                continue
            to_canvas = QgsCoordinateTransform(layer.crs(), canvas_crs, project)
            for pt in _connection_points(layer, role):
                d = to_canvas.transform(pt).distance(map_point)
                if d <= best_d:
                    best, best_d = (pt, layer.crs()), d
        if best is None:
            return None
        pt, crs = best
        return QgsPointXY(QgsCoordinateTransform(crs, target_crs, project).transform(pt))

    def power_networks(self) -> tuple[list[dict], int]:
        """Welche Leuchten hängen (über Leitungen und Verteiler) an welchem Stromerzeuger?

        Liefert ``([{name, kva, last_w, leuchten}], nicht_angeschlossene_leuchten)``.
        Stromerzeuger im selben Netz werden zusammengefasst.
        """
        nodes = []  # (role, feature, metrischer Punkt)
        cables = []  # Liste von Endpunkt-Paaren
        frame = None
        for role in (*POINT_ROLES, ROLE_CABLES):
            layer = self.layers.layer(role)
            if layer is None:
                continue
            for f in layer.getFeatures():
                if not f.hasGeometry() or f.geometry().isEmpty():
                    continue
                pts = _connection_points_of(f.geometry(), role)
                if not pts:
                    continue
                if frame is None:
                    frame = MetricFrame(layer.crs(), pts[0])
                pts_m = [frame.geom_to_m_from(QgsGeometry.fromPointXY(p), layer.crs()).asPoint() for p in pts]
                if role == ROLE_CABLES:
                    cables.append(pts_m)
                else:
                    nodes.append((role, f, pts_m[0]))

        # Union-Find über Punkt-Objekte und Leitungsenden
        parent = list(range(len(nodes) + 2 * len(cables)))

        def find(i):
            while parent[i] != i:
                parent[i] = parent[parent[i]]
                i = parent[i]
            return i

        def union(a, b):
            ra, rb = find(a), find(b)
            if ra != rb:
                parent[ra] = rb

        points = [n[2] for n in nodes]
        for a, b in cables:
            points.extend([a, b])
        for c in range(len(cables)):
            union(len(nodes) + 2 * c, len(nodes) + 2 * c + 1)
        for i in range(len(points)):
            for j in range(i + 1, len(points)):
                if math.hypot(points[i].x() - points[j].x(), points[i].y() - points[j].y()) <= _CONNECT_TOL_M:
                    union(i, j)

        nets: dict[int, dict] = {}
        for i, (role, f, _p) in enumerate(nodes):
            if role == ROLE_GENERATORS:
                net = nets.setdefault(find(i), {"name": [], "kva": 0.0, "last_w": 0.0, "leuchten": 0})
                net["name"].append(f.attribute("bezeichnung") or f.attribute("typ") or "?")
                net["kva"] += float(f.attribute("leistung_kva") or 0)
        unconnected = 0
        for i, (role, f, _p) in enumerate(nodes):
            if role != ROLE_LIGHTS:
                continue
            net = nets.get(find(i))
            if net is None:
                unconnected += 1
                continue
            net["leuchten"] += 1
            net["last_w"] += float(f.attribute("leistung_w") or 0)
        result = []
        for net in nets.values():
            net["name"] = " + ".join(net["name"])
            net["auslastung"] = net["last_w"] / 1000.0 / (net["kva"] * _POWER_FACTOR) if net["kva"] > 0 else 0.0
            result.append(net)
        return sorted(result, key=lambda n: n["name"]), unconnected

    # ------------------------------------------------------------------
    # Bilanz
    # ------------------------------------------------------------------

    def summary(self) -> dict:
        """Zählt Zelte, Fahrzeuge, Leitungen, Verteiler, Stromerzeuger und Leuchten je Typ."""
        result = {
            "zelte": {},
            "fahrzeuge": {},
            "leitungen": {},
            "verteiler": {},
            "stromerzeuger": {},
            "beleuchtung": {},
        }
        for key, layer in (("zelte", self.layers.tents), ("fahrzeuge", self.layers.vehicles)):
            if layer is None:
                continue
            for f in layer.getFeatures():
                entry = result[key].setdefault(f.attribute("typ") or "?", {"anzahl": 0, "flaeche": 0.0})
                entry["anzahl"] += 1
                entry["flaeche"] += float(f.attribute("laenge") or 0) * float(f.attribute("breite") or 0)
        if self.layers.cables:
            for f in self.layers.cables.getFeatures():
                entry = result["leitungen"].setdefault(f.attribute("typ") or "?", {"anzahl": 0, "laenge": 0.0})
                entry["anzahl"] += 1
                entry["laenge"] += float(f.attribute("laenge") or 0)
        for key, role, value_field in (
            ("verteiler", ROLE_DISTRIBUTORS, None),
            ("stromerzeuger", ROLE_GENERATORS, "leistung_kva"),
            ("beleuchtung", ROLE_LIGHTS, "leistung_w"),
        ):
            layer = self.layers.layer(role)
            if layer is None:
                continue
            for f in layer.getFeatures():
                entry = result[key].setdefault(f.attribute("typ") or "?", {"anzahl": 0, "leistung": 0.0})
                entry["anzahl"] += 1
                if value_field:
                    entry["leistung"] += float(f.attribute(value_field) or 0)
        result["netze"], result["nicht_angeschlossen"] = self.power_networks()
        return result

    def _message(self, text: str, level=Qgis.MessageLevel.Info):
        self.iface.messageBar().pushMessage(_MSG_TITLE, text, level, 6)


def _connection_points_of(geom: QgsGeometry, role: str) -> list[QgsPointXY]:
    if role == ROLE_CABLES:
        line = geom.asMultiPolyline()[0] if geom.isMultipart() else geom.asPolyline()
        return [line[0], line[-1]] if line else []
    if geom.isMultipart():
        return list(geom.asMultiPoint())
    return [geom.asPoint()]


def _connection_points(layer, role: str) -> list[QgsPointXY]:
    result = []
    for feat in layer.getFeatures():
        geom = feat.geometry()
        if not geom.isEmpty():
            result.extend(_connection_points_of(geom, role))
    return result
