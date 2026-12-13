import os

from qgis.core import (
    Qgis,
    QgsCoordinateTransform,
    QgsExpressionContextUtils,
    QgsProject,
    QgsVectorLayer,
)
from qgis.gui import QgsVertexMarker
from qgis.PyQt.QtCore import QCoreApplication, Qt, QTimer
from qgis.PyQt.QtGui import QColor, QIcon, QKeySequence
from qgis.PyQt.QtWidgets import (
    QAction,
    QDialog,
    QDialogButtonBox,
    QDockWidget,
    QFileDialog,
    QLabel,
    QListWidget,
    QListWidgetItem,
    QMessageBox,
    QProgressDialog,
    QPushButton,
    QVBoxLayout,
)

from .export.dji_kml_export import DjiKmlExporter
from .export.dji_mbtiles_export import DjiMbtilesExporter
from .export.dji_mbtiles_export import _ZoomDialog as _MbtilesZoomDialog
from .export.portable_export import PortableExporter
from .layer.canvas_fit import zoom_if_tiny
from .layer.feature_ops import FeatureOperations
from .layer.labeling import apply_labeling
from .layer.layer_manager import LAYER_DISPLAY_NAME, LayerManager
from .layer.marker_history import MarkerHistory
from .layer.renderer import apply_renderer, has_file_svg_paths
from .layout.legend import add_legend_action, refresh_legends
from .layout.tile_export import add_designer_action
from .logging_utils import get_logger
from .paths import plugin_root
from .planning.controller import PlanningController
from .planning.details import SelectionDetails
from .planning.expressions import MGRS_RESOLUTION_VARIABLE
from .planning.layers import ROLE_MARKERS, project_has_planning
from .settings import THWToolboxSettings
from .tools import style_library
from .tools.canvas_drop_filter import CanvasDropFilter
from .tools.identify_tool import IdentifyTool
from .tools.layer_functions import move_dienststellen_next_to_project, update_layer_tree_sources
from .tools.move_tool import MoveTool
from .tools.own_position import OwnPositionLocator
from .tools.undo_shortcuts import UndoShortcutFilter
from .ui.config_dialog import ConfigDialog
from .ui.feature_dock import FeatureDock
from .ui.marker_table_dialog import MarkerTableDialog
from .ui.nominatim_search_dialog import NominatimSearchDialog
from .ui.photo_target_dialog import PhotoTargetDialog
from .ui.position_dialog import PositionDialog
from .ui.setup_common import SETUP_MODE_WIZARD, get_setup_mode
from .ui.setup_dialog import SetupDialog
from .ui.setup_dialog_classic import ClassicSetupDialog
from .ui.svg_dock import SvgDock
from .ui.symbol_picker import SymbolPickerPopup, symbol_catalog
from .ui.template_dialog import TemplateDialog
from .util.coordinates import WGS84
from .util.temp_files import cleanup_temp_files

logger = get_logger(__name__)


def _is_front_tab(dock) -> bool:
    """Dock offen und nicht als Tab hinter einem anderen (Qt schiebt verdeckte Tabs aus dem Sichtbereich)."""
    return not dock.isHidden() and not dock.visibleRegion().isEmpty()


class THWToolboxPlugin:
    def __init__(self, iface):
        self.iface = iface
        self.canvas = iface.mapCanvas()
        self.plugin_dir = plugin_root()
        self.layer = None
        self.layer_manager = None
        self.feature_ops = None
        self.drop_filter = None
        self.ident_tool = None
        self.move_tool = None
        self.action = None
        self.dock = None
        self.marker_table = None
        self.photo_target = None
        self.own_position = None
        # True während QGIS das Projekt leert (Projekt schließen / anderes laden).
        # In dem Fall sollen wir die Layer-Entfernung still hinnehmen statt den
        # Nutzer mit der Deaktivierungs-Warnung zu konfrontieren.
        self._project_clearing = False
        # Toolbox war beim Projektwechsel an: im nächsten Projekt mit Zeichen wieder einschalten
        self._reactivate_on_read = False
        self.planning = None
        # Taktische Zeichen in der Rückgängig-Historie (angelegt mit dem Marker-Layer)
        self._marker_history = None
        # Details zur Auswahl (Zeichen, Objekte, Mehrfachauswahl) – für Toolbox und Objektplanung gemeinsam
        self.details = None
        self._details_timer = None
        self._template_dialog = None  # Druckvorlagen-Dialog, solange er offen ist
        # Tab, der vor dem automatischen Aufdecken der Details vorn lag – kommt beim Abwählen zurück
        self._details_front_before = None
        # Zuletzt vorn liegender Tab von Symbolpalette bzw. Objektplanung – Ersatz, wenn nichts gemerkt ist
        self._last_work_dock = None
        # Docks, die schon einmal als Tab eingereiht wurden – danach bleiben sie, wo der Nutzer sie hinzieht
        self._tabified_docks = set()

        self.settings = THWToolboxSettings()

    def _check_map_available(self):
        """Prüft, ob eine Karte vorhanden ist (CRS gesetzt und Layer im Projekt)."""
        try:
            # Prüfe, ob ein gültiges CRS gesetzt ist
            crs = self.canvas.mapSettings().destinationCrs()
            if not crs.isValid():
                return False

            # Prüfe, ob es Layer im Projekt gibt (außer dem THW Toolbox Marker Layer)
            project_layers = QgsProject.instance().mapLayers().values()
            # Zähle Layer, die nicht unser eigener Marker-Layer sind
            other_layers = [lyr for lyr in project_layers if lyr.name() != "THW Toolbox Marker"]

            # Wenn keine anderen Layer vorhanden sind, ist wahrscheinlich keine Karte geladen
            if len(other_layers) == 0:
                return False

            return True
        except Exception as e:
            logger.warning("Fehler bei _check_map_available: %s", e)
            return False

    def _show_error_alert(self, title, message, details=None):
        """Zeigt einen Fehler-Alert mit optionalen Details."""
        msg_box = QMessageBox(self.iface.mainWindow())
        msg_box.setIcon(QMessageBox.Icon.Critical)
        msg_box.setWindowTitle(title)
        msg_box.setText(message)

        if details:
            msg_box.setDetailedText(details)

        msg_box.exec()

        # Zusätzlich auch in der Message Bar anzeigen
        try:  # QGIS4 Variant
            self.iface.messageBar().pushMessage(
                title,
                message,
                level=Qgis.MessageLevel.Critical,  # Critical level
            )
        except Exception:
            # QGIS3 Variant
            self.iface.messageBar().pushMessage(
                title,
                message,
                level=3,  # Critical level
            )

    def initGui(self):
        icon = QIcon(os.path.join(self.plugin_dir, "icons", "icon.svg"))
        self.action = QAction(icon, "THW Toolbox", self.iface.mainWindow())
        self.action.setCheckable(True)  # Macht das Symbol zu einem Toggle-Button
        self.action.triggered.connect(self.toggle_plugin)
        self.iface.addToolBarIcon(self.action)
        self.iface.addPluginToMenu("THW Toolbox", self.action)

        # Objektplanung: Zelte, Flächen-Kapazität, Stromverteilung – direkt neben der Toolbox,
        # die beiden Knöpfe schalten zwischen taktischen Zeichen und Objektplanung um
        planning_icon = QIcon(os.path.join(self.plugin_dir, "icons", "objektplanung.svg"))
        self.planning_action = QAction(planning_icon, "Objektplanung", self.iface.mainWindow())
        self.planning_action.setCheckable(True)
        self.planning_action.triggered.connect(self._toggle_planning)
        self.iface.addToolBarIcon(self.planning_action)
        self.iface.addPluginToMenu("THW Toolbox", self.planning_action)

        # Setup-Aktion (Projekt-Setup + Basiskarten)
        setup_icon = QIcon(os.path.join(self.plugin_dir, "icons", "setup.svg"))
        self.setup_action = QAction(setup_icon, "Toolbox Setup", self.iface.mainWindow())
        self.setup_action.triggered.connect(self._open_setup_dialog)
        self.iface.addToolBarIcon(self.setup_action)
        self.iface.addPluginToMenu("THW Toolbox", self.setup_action)

        # Settings-Aktion in Toolbar neben dem Toolbox-Icon
        settings_icon = QIcon(os.path.join(self.plugin_dir, "icons", "settings.svg"))
        self.settings_action = QAction(settings_icon, "Toolbox Einstellungen", self.iface.mainWindow())
        self.settings_action.triggered.connect(self._open_config_dialog)
        self.iface.addToolBarIcon(self.settings_action)
        self.iface.addPluginToMenu("THW Toolbox", self.settings_action)

        # Druckvorlagen
        template_icon = QIcon(os.path.join(self.plugin_dir, "icons", "template.svg"))
        self.template_action = QAction(template_icon, "Druckvorlagen", self.iface.mainWindow())
        self.template_action.triggered.connect(self._open_template_dialog)
        self.iface.addToolBarIcon(self.template_action)
        self.iface.addPluginToMenu("THW Toolbox", self.template_action)

        # A4-Blatt-Export und „Legende aktualisieren“ im Layout-Designer
        self._designer_actions = []
        self.iface.layoutDesignerOpened.connect(self._add_designer_action)
        for designer in self.iface.openLayoutDesigners():
            self._add_designer_action(designer)

        # Adress-Suche (Nominatim)
        search_icon = QIcon(os.path.join(self.plugin_dir, "icons", "search.svg"))
        self.search_action = QAction(search_icon, "Adresse suchen", self.iface.mainWindow())
        self.search_action.setShortcut(QKeySequence("Alt+S"))
        self.search_action.setShortcutContext(Qt.ShortcutContext.ApplicationShortcut)
        self.search_action.triggered.connect(self._open_search_dialog)
        self.iface.addToolBarIcon(self.search_action)
        self.iface.addPluginToMenu("THW Toolbox", self.search_action)

        # Eigener Standort: GPS-Empfänger aus QGIS oder Standortdienst des Systems
        position_icon = QIcon(os.path.join(self.plugin_dir, "icons", "own_position.svg"))
        self.own_position_action = QAction(position_icon, "Eigenen Standort anzeigen", self.iface.mainWindow())
        # Umschalter: erster Klick zeigt den Standort und zoomt hin, der nächste entfernt ihn wieder
        self.own_position_action.setCheckable(True)
        self.own_position_action.setToolTip(
            "Auf den eigenen Standort zoomen – erneut klicken entfernt den Standort wieder"
        )
        self.own_position_action.triggered.connect(self._toggle_own_position)
        self.iface.addToolBarIcon(self.own_position_action)
        self.iface.addPluginToMenu("THW Toolbox", self.own_position_action)

        # Marker-Tabelle: mehrere Zeichen per Koordinate anlegen/bearbeiten
        table_icon = QIcon(os.path.join(self.plugin_dir, "icons", "marker_table.svg"))
        self.marker_table_action = QAction(table_icon, "Marker-Tabelle", self.iface.mainWindow())
        self.marker_table_action.triggered.connect(self._open_marker_table)
        self.iface.addToolBarIcon(self.marker_table_action)
        self.iface.addPluginToMenu("THW Toolbox", self.marker_table_action)

        # Zeichen aus Drohnenfoto: Zielkoordinate aus Foto-Metadaten + Klick ins Bild
        photo_icon = QIcon(os.path.join(self.plugin_dir, "icons", "photo_target.svg"))
        self.photo_target_action = QAction(photo_icon, "Zeichen aus Drohnenfoto", self.iface.mainWindow())
        self.photo_target_action.triggered.connect(self._open_photo_target)
        self.iface.addToolBarIcon(self.photo_target_action)
        self.iface.addPluginToMenu("THW Toolbox", self.photo_target_action)

        # Export-Aktion hinzufügen
        self.export_action = QAction("Portables Paket exportieren", self.iface.mainWindow())
        self.export_action.triggered.connect(self._export_portable_package)
        self.iface.addPluginToMenu("THW Toolbox", self.export_action)

        # Drohnen-Export: Flugrouten (KMZ/KML) und Ebenenlayer (MBTiles)
        self.dji_export_action = QAction("Flugrouten für Drohne exportieren (KMZ)", self.iface.mainWindow())
        self.dji_export_action.triggered.connect(self._export_selected_layer_as_dji)
        self.iface.addPluginToMenu("THW Toolbox", self.dji_export_action)

        self.dji_mbtiles_action = QAction("Ebenenlayer für Drohne exportieren (MBTiles)", self.iface.mainWindow())
        self.dji_mbtiles_action.triggered.connect(self._export_selected_layer_as_mbtiles)
        self.iface.addPluginToMenu("THW Toolbox", self.dji_mbtiles_action)

        # Verbinde Projekt-Events für automatisches Speichern
        QgsProject.instance().writeProject.connect(self._on_project_save)
        # Projekte älterer Versionen beim Öffnen auf eingebettete Zeichen umstellen
        QgsProject.instance().readProject.connect(self._on_project_read)
        self._read_mgrs_resolution(QgsProject.instance())
        # Reagiere auf Layer-Entfernung, damit wir das Plugin sauber deaktivieren,
        # wenn der Marker-Layer aus dem Projekt gelöscht wird.
        QgsProject.instance().layersWillBeRemoved.connect(self._on_layers_will_be_removed)
        # Projekt-Clear (Schließen / anderes Projekt laden) erkennen, damit die
        # Layer-Entfernung in diesem Fall keinen Warnhinweis auslöst.
        try:
            QgsProject.instance().aboutToBeCleared.connect(self._on_project_about_to_be_cleared)
        except AttributeError:
            pass
        QgsProject.instance().cleared.connect(self._on_project_cleared)

        # Strg+Z / Strg+Y: Objektplanung rückgängig machen bzw. wiederherstellen – mit Fokus auf der Karte
        # und solange kein Vektorlayer bearbeitet wird (dann gilt das Rückgängig von QGIS). Der Filter sitzt
        # nur an der Karte; an der ganzen Anwendung brachte er QGIS beim Start zum Absturz.
        self._undo_filter = UndoShortcutFilter(
            is_available=self._planning_undo_available,
            on_undo=lambda: self.planning.undo() if self.planning else None,
            on_redo=lambda: self.planning.redo() if self.planning else None,
            parent=self.canvas,
        )
        # Den Fokus kann die Karte selbst oder ihr Viewport haben
        self.canvas.installEventFilter(self._undo_filter)
        self.canvas.viewport().installEventFilter(self._undo_filter)

        # Default-Style-Cache nachfüllen (QGIS-4 lädt nicht zuverlässig alle
        # DB-Einträge in mSymbols beim Start). Deferred via QTimer, damit der
        # Plugin-Init nicht blockiert.
        QTimer.singleShot(0, self._rehydrate_style_cache)

    def _rehydrate_style_cache(self):
        try:
            count = style_library.rehydrate_cache(self.plugin_dir)
            if count:
                logger.info("THW Toolbox: %d Stile in den Cache nachgeladen", count)
        except Exception:
            logger.exception("Stil-Rehydrate fehlgeschlagen")

    def unload(self):
        if self._template_dialog is not None:
            self._template_dialog.done(0)  # entfernt auch Rahmen und Kartenwerkzeug des Druckausschnitts

        # Plugin deaktivieren falls aktiv
        if self.action and self.action.isChecked():
            self.deactivate()

        if getattr(self, "_undo_filter", None) is not None:
            self.canvas.removeEventFilter(self._undo_filter)
            self.canvas.viewport().removeEventFilter(self._undo_filter)
            self._undo_filter.deleteLater()
            self._undo_filter = None

        if self._details_timer is not None:
            self._details_timer.stop()
        if self.details:
            self.details.dispose()
            self.iface.removeDockWidget(self.details)
            self.details.deleteLater()
            self.details = None

        # Hängt am Marker-Layer und an der Karte – nach dem Entladen schriebe es sonst weiter mit
        if self._marker_history is not None:
            self._marker_history.detach()
            self._marker_history.deleteLater()
            self._marker_history = None

        # Vor den Aktionen: das Schließen des Objektplanungs-Docks meldet sich sonst an eine entfernte Aktion
        if self.planning:
            self.planning.unload()
            self.planning = None

        if self.dock:
            self.iface.removeDockWidget(self.dock)
        if self.drop_filter:
            self.canvas.viewport().removeEventFilter(self.drop_filter)
        if self.ident_tool:
            self.canvas.unsetMapTool(self.ident_tool)
        if self.move_tool:
            self.canvas.unsetMapTool(self.move_tool)
            self.move_tool.dispose()
        if self.action:
            self.iface.removeToolBarIcon(self.action)
            self.iface.removePluginMenu("THW Toolbox", self.action)
        if self.setup_action:
            self.iface.removeToolBarIcon(self.setup_action)
            self.iface.removePluginMenu("THW Toolbox", self.setup_action)
        if self.settings_action:
            self.iface.removeToolBarIcon(self.settings_action)
            self.iface.removePluginMenu("THW Toolbox", self.settings_action)
        if self.search_action:
            self.iface.removeToolBarIcon(self.search_action)
            self.iface.removePluginMenu("THW Toolbox", self.search_action)
        if getattr(self, "marker_table_action", None):
            self.iface.removeToolBarIcon(self.marker_table_action)
            self.iface.removePluginMenu("THW Toolbox", self.marker_table_action)
            self.marker_table_action = None
        if self.marker_table:
            self.marker_table.close()
            self.marker_table.deleteLater()
            self.marker_table = None
        if self.own_position:
            self.own_position.dispose()
            self.own_position.deleteLater()
            self.own_position = None
        if getattr(self, "own_position_action", None):
            self.iface.removeToolBarIcon(self.own_position_action)
            self.iface.removePluginMenu("THW Toolbox", self.own_position_action)
            self.own_position_action = None
        if getattr(self, "photo_target_action", None):
            self.iface.removeToolBarIcon(self.photo_target_action)
            self.iface.removePluginMenu("THW Toolbox", self.photo_target_action)
            self.photo_target_action = None
        if self.photo_target:
            self.photo_target.close()
            self.photo_target.deleteLater()
            self.photo_target = None
        if self.template_action:
            self.iface.removeToolBarIcon(self.template_action)
            self.iface.removePluginMenu("THW Toolbox", self.template_action)
        if getattr(self, "_designer_actions", None) is not None:
            self.iface.layoutDesignerOpened.disconnect(self._add_designer_action)
            for action in self._designer_actions:
                try:
                    action.deleteLater()
                except RuntimeError:  # Designer bereits geschlossen
                    pass
            self._designer_actions = None
        if self.export_action:
            self.iface.removePluginMenu("THW Toolbox", self.export_action)
        if getattr(self, "planning_action", None):
            self.iface.removeToolBarIcon(self.planning_action)
            self.iface.removePluginMenu("THW Toolbox", self.planning_action)
            self.planning_action = None

        if getattr(self, "dji_export_action", None):
            self.iface.removePluginMenu("THW Toolbox", self.dji_export_action)
            self.dji_export_action = None
        if getattr(self, "dji_mbtiles_action", None):
            self.iface.removePluginMenu("THW Toolbox", self.dji_mbtiles_action)
            self.dji_mbtiles_action = None

        # Trenne Projekt-Events
        QgsProject.instance().writeProject.disconnect(self._on_project_save)
        try:
            QgsProject.instance().readProject.disconnect(self._on_project_read)
        except (TypeError, RuntimeError):
            pass
        try:
            QgsProject.instance().layersWillBeRemoved.disconnect(self._on_layers_will_be_removed)
        except (TypeError, RuntimeError):
            pass
        try:
            QgsProject.instance().aboutToBeCleared.disconnect(self._on_project_about_to_be_cleared)
        except (AttributeError, TypeError, RuntimeError):
            pass
        try:
            QgsProject.instance().cleared.disconnect(self._on_project_cleared)
        except (TypeError, RuntimeError):
            pass

        # Räume temporäre Dateien auf
        cleanup_temp_files(self.plugin_dir)

    def activate(self):
        logger.debug("Plugin wird aktiviert")

        # Bereinige alte temporäre Dateien beim Start
        cleanup_temp_files(self.plugin_dir)

        if self.layer_manager is None:
            self.layer_manager = LayerManager(
                self.canvas,
                self.plugin_dir,
                self.settings,
                self._show_error_alert,
                self._check_map_available,
            )
        self.layer = self.layer_manager.init_layer()
        self._hook_marker_history()
        if self.feature_ops is None:
            self.feature_ops = FeatureOperations(
                layer_provider=lambda: self.layer,
                settings=self.settings,
                plugin_dir=self.plugin_dir,
                canvas=self.canvas,
                error_alert=self._show_error_alert,
                on_renderer_dirty=self._update_renderer,
                on_labeling_dirty=self._on_labeling_dirty,
            )
        if self.layer:
            self._init_renderer(self.layer)
        logger.debug("Layer initialisiert: %s", self.layer)

        # Prüfe erneut, ob der Layer erfolgreich initialisiert wurde
        if not self.layer:
            # Layer konnte nicht initialisiert werden (z.B. wegen fehlender Karte)
            if self.action:
                self.action.setChecked(False)
            return

        self._init_dock()
        # Drag & Drop
        if not self.drop_filter:
            logger.debug("Erstelle CanvasDropFilter")
            df = CanvasDropFilter(self.canvas, self._place_feature)
            self.drop_filter = df
            self.canvas.viewport().installEventFilter(df)
            self.canvas.setAcceptDrops(True)
            logger.debug("CanvasDropFilter installiert")
        # IdentifyTool (die Details öffnet set_toolbox_active unten)
        if not self.ident_tool:
            self.ident_tool = IdentifyTool(self.canvas, self)
        # MoveTool — wird nicht selbst zum Kartenwerkzeug: Das gemeinsame
        # Auswahlwerkzeug (Hotbar, planning.tools.SelectTool) reicht Klicks auf
        # taktische Zeichen hierher weiter, damit Zeichen und Objektplanung
        # denselben Cursor teilen.
        if not self.move_tool:
            self.move_tool = MoveTool(self.canvas, self)
        # Bestehende Tools können noch auf einen entfernten Layer zeigen
        # (z. B. nach Projektwechsel) — auf den aktuellen Layer umhängen.
        self._update_tool_references()
        self._planning_controller().set_toolbox_active(True)
        self._arrange_docks(front=self.dock)

        # Load the configuration settings
        self.settings.load_settings(QgsProject.instance())

        # Plugin-Symbol als aktiv markieren
        if self.action:
            self.action.setChecked(True)

    def toggle_plugin(self):
        """Schaltet das Plugin ein/aus basierend auf dem aktuellen Zustand des Symbols."""
        self._reactivate_on_read = False
        if self.action.isChecked():
            self.activate()
            # Umschalten: Toolbox ein, Objektplanung zu (erst danach, sonst verschwände die Hotbar kurz)
            if self.action.isChecked() and self.planning is not None and self.planning.dock_open():
                self.planning.toggle_dock(False)
        else:
            self.deactivate()

    def deactivate(self):
        """Deaktiviert das Plugin und setzt das Symbol zurück."""
        logger.debug("Plugin wird deaktiviert")

        # Auswahl der Zeichen aufheben; Hotbar und Auswahlwerkzeug bleiben nur,
        # wenn die Objektplanung noch offen ist
        if self.move_tool:
            try:
                self.move_tool.clear_selection()
            except RuntimeError:
                pass
        if self.planning:
            self.planning.set_toolbox_active(False)
        # Ein eben noch gewähltes Zeichen verschwindet aus den Details (bleiben offen, wenn die Objektplanung offen ist)
        self.schedule_details_update()

        # Dock verstecken (die Details schließt set_toolbox_active, wenn die Objektplanung zu ist)
        if self.dock:
            self.dock.hide()

        if self.marker_table:
            self.marker_table.hide()

        if self.photo_target:
            self.photo_target.hide()

        # Plugin-Symbol als inaktiv markieren
        if self.action:
            self.action.setChecked(False)

    def _on_project_about_to_be_cleared(self):
        self._project_clearing = True

    def _on_project_cleared(self):
        self._project_clearing = False
        # Gemerkte Zeichengröße gilt nur im Projekt (Karteneinheiten hängen vom CRS ab)
        if self.feature_ops:
            self.feature_ops.forget_last_size()

    def _on_layers_will_be_removed(self, layer_ids):
        """Wenn der Marker-Layer aus dem Projekt entfernt wird, Plugin sauber deaktivieren."""
        if not self.layer:
            return
        try:
            our_id = self.layer.id()
        except RuntimeError:
            # Layer-C++-Objekt ist bereits weg — trotzdem aufräumen
            our_id = None

        if our_id is None or our_id in layer_ids:
            # Referenzen löschen, bevor die Tools weiter darauf zugreifen
            self.layer = None
            if self.layer_manager:
                self.layer_manager.layer = None
            if self.ident_tool:
                self.ident_tool.layer = None
            if self.move_tool:
                self.move_tool.clear_selection()
                self.move_tool.layer = None
            if self.planning:
                self.planning.clear_marker_selection()

            # Geplanter Layer-Tausch (Speichern, CRS-Migration): der neue Layer kommt
            # gleich über on_layer_replaced — Plugin aktiv lassen.
            if self.layer_manager and self.layer_manager.replacing:
                logger.debug("Marker-Layer wird ausgetauscht, Plugin bleibt aktiv")
                return

            logger.debug("Marker-Layer wird entfernt, deaktiviere Plugin")
            # Aktion kann auch unchecked sein, wenn nur ein anderes Kartenwerkzeug gewählt wurde
            was_active = (self.action is not None and self.action.isChecked()) or (
                self.dock is not None and not self.dock.isHidden()
            )
            if was_active:
                self.deactivate()
                # Beim Projekt-Schließen/-Wechsel werden alle Layer entfernt —
                # das ist erwartet, also keinen Warndialog zeigen. Die Toolbox
                # (und mit ihr die Hotbar) kommt im nächsten Projekt wieder.
                if self._project_clearing:
                    self._reactivate_on_read = True
                else:
                    self._show_error_alert(
                        "THW Toolbox deaktiviert",
                        "Der Marker-Layer „THW Toolbox Marker“ wurde aus dem Projekt entfernt.",
                        "Das Plugin benötigt diesen Layer, um Symbole zu verwalten, und wurde deshalb deaktiviert.\n\n"
                        "So reaktivieren Sie die Toolbox:\n"
                        "1. Klicken Sie erneut auf das THW-Toolbox-Symbol in der Werkzeugleiste.\n"
                        "2. Der Marker-Layer wird automatisch neu angelegt oder geladen.",
                    )

    def _init_dock(self):
        if self.dock:
            # Dock existiert bereits, zeige es an
            self.dock.show()
            self.dock.raise_()
            return

        # Der Zeichen-Picker lädt Icons erst beim Anzeigen – kein Ladedialog nötig
        self.dock = QDockWidget("THW Toolbox", self.iface.mainWindow())
        self.dock.setAllowedAreas(Qt.DockWidgetArea.RightDockWidgetArea)
        self.svg_dock_widget = SvgDock(
            self.plugin_dir,
            self._place_at_map_center,
            self._open_config_dialog,
            layer_provider=lambda: self.layer,
            navigate_callback=self._navigate_to_feature,
        )
        self.dock.setWidget(self.svg_dock_widget)
        self.iface.addDockWidget(Qt.DockWidgetArea.RightDockWidgetArea, self.dock)

    def _navigate_to_feature(self, fid):
        """Zentriert die Karte auf das Feature — ohne Auswahl oder Drag-Modus."""
        if not self.layer:
            return
        feat = self.layer.getFeature(fid)
        if not feat or not feat.isValid() or not feat.geometry():
            return
        point = feat.geometry().asPoint()
        layer_crs = self.layer.crs()
        canvas_crs = self.canvas.mapSettings().destinationCrs()
        if layer_crs.isValid() and canvas_crs.isValid() and layer_crs != canvas_crs:
            transform = QgsCoordinateTransform(layer_crs, canvas_crs, QgsProject.instance())
            try:
                point = transform.transform(point)
            except Exception:
                logger.exception("Konnte Feature-Koordinaten nicht transformieren")
                return
        self.canvas.setCenter(point)
        self.canvas.refresh()
        if self.move_tool:
            self.move_tool.moving_feature = None
            self.move_tool.set_move_mode(False)
        self.canvas.setCursor(Qt.CursorShape.ArrowCursor)

    def _init_renderer(self, layer):
        """Wendet Renderer + Labeling auf den Layer an."""
        if not layer:
            return
        apply_renderer(layer, self.plugin_dir)
        apply_labeling(layer, self.settings)

    def _setup_labeling(self, layer):
        """Wendet Labeling auf den Layer an."""
        apply_labeling(layer, self.settings)

    def _update_renderer(self):
        """Aktualisiert den Renderer mit allen Features."""
        logger.debug("_update_renderer aufgerufen")
        if not self.layer:
            logger.debug("self.layer ist None, beende _update_renderer")
            return

        logger.debug("Rufe _init_renderer auf")
        self._init_renderer(self.layer)

        # Labeling auch aktualisieren
        self._setup_labeling(self.layer)

        # Auswahlrahmen an geänderte Größe/Rotation/Ankerpunkt anpassen
        if self.move_tool:
            self.move_tool.refresh_selection()

    def _read_mgrs_resolution(self, project):
        """UTMREF-Genauigkeit des Projekts übernehmen – auch ohne aktive Toolbox (Details, Suche, Tabellen)."""
        value, ok = project.readNumEntry(self.settings.PLUGIN_NAME, "mgrs_resolution_dm", 0)
        if ok and value in self.settings.MGRS_RESOLUTIONS_DM:
            self.settings.mgrs_resolution_dm = value
        else:
            self.settings.mgrs_resolution_dm = self.settings.MGRS_RESOLUTION_DM_DEFAULT

    def _apply_mgrs_resolution(self, project):
        """Genauigkeit als Projektvariable: ``$POS`` auf der Karte liest sie – auch auf Rechnern ohne Plugin."""
        QgsExpressionContextUtils.setProjectVariable(project, MGRS_RESOLUTION_VARIABLE, self.settings.mgrs_resolution_m)
        self.iface.mapCanvas().refreshAllLayers()
        self.schedule_details_update()

    def _on_project_read(self, _doc=None):
        """Projekt geöffnet: Zeichen älterer Projekte in das Symbol einbetten (einmalige Migration).

        Frühere Versionen ließen die Symbole auf Temp-Dateien des Plugins zeigen (ab dem 51.
        Zeichen gelöscht, QGIS zeigte sein Fragezeichen). Zeigt noch eine Kategorie auf eine
        Datei, werden Renderer und Beschriftung neu aufgebaut, die Legenden der Layouts
        aufgefrischt und das Projekt als geändert markiert; nach dem Speichern ist es
        eigenständig. Läuft auch, wenn die Toolbox gerade nicht aktiv ist.
        """
        self._read_mgrs_resolution(QgsProject.instance())
        # Objektplanung gleich übernehmen (frühere Versionen umstellen): Darstellung, Legende und Objektliste
        # stimmen dann schon, bevor jemand die Objektplanung öffnet
        if project_has_planning(QgsProject.instance()):
            try:
                self._planning_controller().adopt_project_layers()
            except Exception:
                logger.exception("Objektplanung konnte beim Projektöffnen nicht übernommen werden")
        if self._reactivate_on_read:
            self._reactivate_on_read = False
            # Erst nach dem Laden: dann kennt die Karte das Koordinatensystem des Projekts
            QTimer.singleShot(0, self._reactivate_after_switch)
        try:
            project = QgsProject.instance()
            layers = [layer for layer in project.mapLayersByName(LAYER_DISPLAY_NAME) if has_file_svg_paths(layer)]
            if not layers:
                return
            self.settings.load_settings(project)
            for layer in layers:
                logger.info("THW Toolbox: Zeichen von „%s“ werden in das Projekt eingebettet", layer.name())
                apply_renderer(layer, self.plugin_dir)
                apply_labeling(layer, self.settings)
            for layout in project.layoutManager().printLayouts():
                refresh_legends(layout)
            # QGIS setzt das Projekt direkt nach dem Lesen auf „unverändert“ zurück, also erst danach markieren
            QTimer.singleShot(0, lambda: project.setDirty(True))
        except Exception:
            logger.exception("Einbetten der Zeichen beim Projektöffnen fehlgeschlagen")

    def _reactivate_after_switch(self):
        """Toolbox war vor dem Projektwechsel an: im neuen Projekt wieder einschalten, samt Hotbar.

        Nur, wenn das Projekt schon Zeichen hat – sonst legte bloßes Öffnen einen Marker-Layer an.
        """
        if self.action is None or self.action.isChecked():
            return
        if QgsProject.instance().mapLayersByName(LAYER_DISPLAY_NAME) and self._check_map_available():
            self.activate()

    def _on_project_save(self, doc=None):
        """Projekt wird geschrieben: GeoPackages neben die Projektdatei ziehen, Settings speichern.

        ``doc`` ist das Projekt-XML aus dem Signal ``writeProject``. Die Dienststellen ziehen auch bei
        inaktiver Toolbox um – ihr Layer liegt unabhängig von ihr im Projekt. Das Marker-GeoPackage
        verschiebt der LayerManager, den es nur bei aktiver Toolbox gibt.
        """
        move_dienststellen_next_to_project(doc)
        if not self.layer or not self.layer_manager:
            return
        self.settings.save_settings(QgsProject.instance())
        new_layer = self.layer_manager.on_project_save()
        update_layer_tree_sources(doc, QgsProject.instance(), [new_layer or self.layer])
        if new_layer:
            self.on_layer_replaced(new_layer)

    def on_layer_replaced(self, new_layer):
        """Adopt a freshly-swapped marker layer (post-save, post-reprojection)."""
        if not new_layer or new_layer is self.layer:
            return
        self.layer = new_layer
        # Feature-IDs des alten Layers gelten nicht mehr: Rückgängig beginnt hier neu
        self._hook_marker_history()
        if self.planning:
            self.planning.layers.history.clear()
        self._update_tool_references()
        self._init_renderer(new_layer)
        if self.marker_table and self.marker_table.isVisible():
            self.marker_table.refresh()

    def _update_tool_references(self):
        """Aktualisiert alle Tool-Referenzen auf den aktuellen Layer."""
        if hasattr(self, "ident_tool") and self.ident_tool:
            self.ident_tool.layer = self.layer
        if hasattr(self, "move_tool") and self.move_tool:
            # Feature-IDs gelten im neuen Layer nicht mehr
            self.move_tool.clear_selection()
            self.move_tool.layer = self.layer
        if self.planning:
            self.planning.clear_marker_selection()

    def _place_feature(self, svg_path, point, select=True):
        """SVG-Drop-Callback: Feature platzieren und im Dock auswählen; gibt das neue Feature zurück.

        ``select=False`` (Shift+Klick im Werkzeug „Zeichen setzen“): nur setzen, das
        aktive Kartenwerkzeug bleibt, damit gleich das nächste Zeichen folgen kann.
        Das Zeichen wird höchstens halb so breit wie die Karte; ist es kaum zu sehen,
        zoomt die Karte darauf (nicht bei ``select=False``, da soll die Karte stehen bleiben).
        """
        if not self._check_map_available():
            self._show_error_alert(
                "Keine Karte vorhanden",
                "Bitte ziehen Sie zuerst eine Karte in das Projekt ein.",
                "Das Plugin benötigt eine Karte mit einem Koordinatensystem (CRS), um Symbole platzieren zu können.\n\n"
                "So fügen Sie eine Karte hinzu:\n"
                "1. Gehen Sie zu 'Browser' im QGIS-Fenster\n"
                "2. Ziehen Sie eine Karte (z.B. OpenStreetMap) in das Projekt\n"
                "3. Versuchen Sie erneut, ein Symbol zu platzieren",
            )
            return None
        if not self.feature_ops:
            return None

        # Drop-Punkt liegt im Karten-CRS, der Layer kann ein anderes haben
        map_point = point
        if self.layer:
            point = self.canvas.mapSettings().mapToLayerCoordinates(self.layer, point)
        new_feature = self.feature_ops.place_feature(svg_path, point, fit_canvas=True)
        if not new_feature:
            return None
        if self._marker_history is not None:
            self._marker_history.record_added([new_feature.id()])

        if hasattr(self, "svg_dock_widget"):
            self.svg_dock_widget.refresh_marker_list()
        if not select:
            return new_feature

        size = float(new_feature.attribute("size") or 0)
        zoom_if_tiny(self.canvas, size, bool(new_feature.attribute("scale_with_map")), map_point)

        # Nach dem Ablegen soll das Zeichen direkt greifbar sein, auch wenn
        # zwischendurch ein anderes Kartenwerkzeug (z.B. Zelt platzieren) aktiv war.
        if self.planning:
            self.planning.back_to_select()
            self.planning.clear_selection()
            # Die Symbolpalette bleibt vorn, damit gleich das nächste Zeichen gezogen werden kann
            self.planning.quiet_selection = True

        # Feature in den Details anzeigen + Move-Modus aktivieren
        if self.details is not None:
            self.details.show_feature(new_feature, self)
        if self.move_tool:
            self.move_tool.set_move_mode(True)
            self.move_tool.select_feature(new_feature.id())
        self.schedule_details_update()
        return new_feature

    def _place_at_map_center(self, svg_path):
        """Doppelklick in der Symbolpalette: Zeichen in die Kartenmitte setzen – danach gleich verschiebbar."""
        self._place_feature(svg_path, self.canvas.extent().center())

    def pick_marker_at(self, map_point, global_pos):
        """Rechtsklick auf die Karte: Zeichen im Picker wählen, es landet an ``map_point`` (Karten-CRS).

        Ein Kreuz markiert die Stelle, solange der Picker offen ist. Ist die Toolbox noch aus
        (nur die Objektplanung offen), wird sie erst nach der Auswahl eingeschaltet.
        """
        target = QgsVertexMarker(self.canvas)
        target.setCenter(map_point)
        target.setIconType(QgsVertexMarker.IconType.ICON_CROSS)
        target.setIconSize(16)
        target.setPenWidth(2)
        target.setColor(QColor("#0d99ff"))
        try:
            svg_path = SymbolPickerPopup.pick(symbol_catalog(self.plugin_dir), global_pos, self.canvas)
        finally:
            self.canvas.scene().removeItem(target)
        if svg_path:
            self.place_marker(svg_path, map_point)

    def place_marker(self, svg_path, map_point, select=True) -> bool:
        """Zeichen an ``map_point`` (Karten-CRS) setzen – Rechtsklick-Picker, Hotbar, Tasten 1–9.

        Ist die Toolbox noch aus (nur die Objektplanung offen), wird sie dafür eingeschaltet.
        ``select``: danach zurück zur Auswahl mit dem neuen Zeichen, sonst bleibt das Werkzeug.
        """
        if not self.layer or not (self.action and self.action.isChecked()):
            self.activate()
        if not self.layer:
            return False
        return self._place_feature(svg_path, map_point, select=select) is not None

    # ------------------------------------------------------------------
    # Public callbacks (called from FeatureDock with legacy method names)
    # ------------------------------------------------------------------

    def delete_feature(self, fid):
        if not self.feature_ops or not self.feature_ops.delete(fid):
            return
        # Marker-Liste und Layer-Panel nach Delete refreshen
        if hasattr(self, "svg_dock_widget"):
            self.svg_dock_widget.refresh_marker_list()
        if hasattr(self.iface, "layerTreeView") and self.layer:
            self.iface.layerTreeView().refreshLayerSymbology(self.layer.id())
        self.canvas.refresh()
        self.canvas.update()

    def resize_feature(self, fid, size):
        self.feature_ops and self.feature_ops.resize(fid, size)

    def toggle_scale(self, fid, scales_with_map):
        """Gibt die auf die neue Einheit umgerechnete Größe zurück (oder None)."""
        if not self.feature_ops:
            return None
        return self.feature_ops.set_scales_with_map(fid, scales_with_map)

    def set_background(self, fid, background):
        """Hintergrund eines Zeichens setzen (``layer.background.Background``)."""
        self.feature_ops and self.feature_ops.set_background(fid, background)

    def rotate_feature(self, fid, degrees):
        self.feature_ops and self.feature_ops.rotate(fid, degrees)

    def update_feature_label(self, fid, text):
        self.feature_ops and self.feature_ops.set_label(fid, text)

    def toggle_label_visibility(self, fid, value):
        self.feature_ops and self.feature_ops.toggle_label(fid, value)

    def set_label_size(self, fid, size_pt):
        """Schriftgröße der Beschriftung eines Zeichens in pt."""
        self.feature_ops and self.feature_ops.set_label_size(fid, size_pt)

    def set_scale_limits(self, fid, max_scale, min_scale):
        """Maßstäbe, bis zu denen ein mit der Karte skaliertes Zeichen wächst bzw. schrumpft (None = immer)."""
        self.feature_ops and self.feature_ops.set_scale_limits(fid, max_scale, min_scale)

    def update_origin(self, fid, origin_x, origin_y):
        self.feature_ops and self.feature_ops.update_origin(fid, origin_x, origin_y)

    def move_feature_to(self, fid, point, crs, center=True):
        """Setzt den Marker mit seinem Ankerpunkt auf `point` (in `crs`), optional mit Karte dorthin.

        Gibt das aktualisierte Feature zurück, oder None bei Fehler.
        """
        if not self.feature_ops or not self.layer:
            return None
        project = QgsProject.instance()
        try:
            layer_point = QgsCoordinateTransform(crs, self.layer.crs(), project).transform(point)
            map_crs = self.canvas.mapSettings().destinationCrs()
            map_point = QgsCoordinateTransform(crs, map_crs, project).transform(point)
        except Exception:
            logger.exception("Konnte Koordinate nicht in das Layer-/Karten-CRS umrechnen")
            return None
        if not self.feature_ops.move(fid, layer_point):
            return None
        if center:
            self.canvas.setCenter(map_point)
        self.canvas.refresh()
        self.refresh_marker_views([fid])
        return self.layer.getFeature(fid)

    def open_position_dialog(self, fid):
        """Popup nach Klick auf die Koordinaten in den Details: Position als „Breite Länge“ oder UTMREF."""
        if not self.layer:
            return
        feat = self.layer.getFeature(fid)
        if not feat.isValid() or not feat.hasGeometry():
            return
        try:
            transform = QgsCoordinateTransform(self.layer.crs(), WGS84, QgsProject.instance())
            current = transform.transform(feat.geometry().asPoint())
        except Exception:
            logger.exception("Konnte Marker-Position nicht nach WGS84 umrechnen")
            current = None

        point = PositionDialog.ask(self.iface.mainWindow(), current)
        if point is None:
            return
        if self.move_feature_to(fid, point, WGS84) is None:
            self._show_error_alert("Position setzen", "Die Koordinate konnte nicht übernommen werden.")

    def create_marker(self, svg_path, point, crs, label=None, show_label=False):
        """Legt einen Marker mit Ankerpunkt auf `point` (in `crs`) an, z. B. aus der Marker-Tabelle.

        Anders als beim Drag & Drop bleibt die Karte stehen und es startet kein Verschiebe-Modus.
        """
        if not self.feature_ops or not self.layer:
            return None
        try:
            layer_point = QgsCoordinateTransform(crs, self.layer.crs(), QgsProject.instance()).transform(point)
        except Exception:
            logger.exception("Konnte Koordinate nicht in das Layer-CRS umrechnen")
            return None
        feature = self.feature_ops.place_feature(svg_path, layer_point)
        if not feature:
            return None
        if label:
            self.feature_ops.set_label(feature.id(), label)
        if show_label:
            self.feature_ops.toggle_label(feature.id(), True)
        self.refresh_marker_views([feature.id()])
        return self.layer.getFeature(feature.id())

    def change_marker_symbol(self, fid, svg_path) -> bool:
        if not self.feature_ops or not self.feature_ops.change_symbol(fid, svg_path):
            return False
        self.refresh_marker_views([fid])
        return True

    def delete_markers(self, fids):
        """Löscht mehrere Marker (ohne wie delete_feature den ganzen Symbolbaum neu zu laden)."""
        if not self.feature_ops:
            return
        for fid in fids:
            self.feature_ops.delete(fid)
        self.refresh_marker_views(fids)
        self.canvas.refresh()

    def duplicate_markers(self, fids, geometries=None):
        """Kopiert Marker (optional an neue Positionen, ``{fid: QgsGeometry}`` im Layer-CRS); gibt die neuen IDs zurück."""
        if not self.feature_ops:
            return []
        new_fids = self.feature_ops.duplicate(fids, geometries)
        if new_fids and self._marker_history is not None:
            self._marker_history.record_added(new_fids)
        if new_fids:
            if hasattr(self, "svg_dock_widget"):
                self.svg_dock_widget.refresh_marker_list()
            self.canvas.refresh()
        return new_fids

    def move_markers(self, geometries):
        """Mehrere Marker verschieben (``{fid: QgsGeometry}`` im Layer-CRS), z.B. aus einer gemischten Auswahl."""
        layer = self.layer
        if not layer or not geometries:
            return
        if layer.isEditable():
            for fid, geom in geometries.items():
                layer.changeGeometry(fid, geom)
        else:
            if self._marker_history is not None:
                self._marker_history.record_moved(geometries)
            layer.dataProvider().changeGeometryValues(geometries)
            layer.updateExtents()
        layer.triggerRepaint()
        self.refresh_marker_views(list(geometries))

    # ------------------------------------------------------------------
    # Details zur Auswahl
    # ------------------------------------------------------------------

    def details_dock(self) -> FeatureDock:
        """Details-Dock, beim ersten Aufruf angelegt (versteckt; ``set_details_open`` zeigt es)."""
        if self.details is None:
            self.details = FeatureDock(self.iface.mainWindow())
            self.details.set_objects_page(SelectionDetails(self._planning_controller()))
            self.iface.addDockWidget(Qt.DockWidgetArea.RightDockWidgetArea, self.details)
            self.details.hide()
        return self.details

    def set_details_open(self, is_open: bool):
        """Die Details gehören zum Auswahlwerkzeug: offen, solange Toolbox oder Objektplanung offen sind."""
        if is_open:
            self.details_dock().show()
            self._arrange_docks()
            self.schedule_details_update()
        elif self.details is not None:
            self._details_front_before = None
            self.details.hide()

    def schedule_details_update(self):
        """Details nach einer Auswahl aktualisieren – gesammelt, denn jeder Layer meldet seine Auswahl einzeln."""
        if self._details_timer is None:
            self._details_timer = QTimer()
            self._details_timer.setSingleShot(True)
            self._details_timer.setInterval(0)
            self._details_timer.timeout.connect(self._update_details)
        self._details_timer.start()

    def _update_details(self):
        """Passende Seite zeigen; bei einer Auswahl füllen die Details die rechte Seitenleiste."""
        details, controller = self.details, self.planning
        if details is None or controller is None:
            return
        # Nach dem Ablegen aus Symbolpalette oder Objektplanung bleibt deren Tab vorn
        quiet, controller.quiet_selection = controller.quiet_selection, False
        single = controller.single_marker()
        if controller.selection_ids():
            details.show_objects()
        elif single is not None:
            if not details.showing_marker(single):
                feat = self.layer.getFeature(single) if self.layer else None
                if feat is None or not feat.isValid():
                    details.show_placeholder()
                    return
                details.show_feature(feat, self)
        else:
            # Gerade abgewählt (die Details zeigten noch etwas): Symbolpalette bzw. Objektplanung kommt zurück
            deselected = not details.showing_placeholder()
            details.show_placeholder()
            self._restore_front_dock(fallback=deselected)
            return
        if not quiet:
            self._reveal_details()

    def _reveal_details(self):
        details = self.details
        if details.isHidden():
            details.show()
            self._arrange_docks()
        if self._details_front_before is None and not _is_front_tab(details):
            tabs = self.iface.mainWindow().tabifiedDockWidgets(details)
            self._details_front_before = next((dock for dock in tabs if _is_front_tab(dock)), None)
        details.raise_()

    def _restore_front_dock(self, fallback: bool = False):
        """Nach dem Abwählen den Tab zurückholen, den die Details verdeckt haben.

        ``fallback``: Lagen die Details schon vorn (nichts gemerkt), kommt der zuletzt
        benutzte Tab von Symbolpalette bzw. Objektplanung nach vorn.
        """
        before, self._details_front_before = self._details_front_before, None
        if self.details is None or not _is_front_tab(self.details):
            return
        candidates = [before]
        if fallback:
            candidates += [self._last_work_dock, self.dock, self.planning.dock if self.planning else None]
        tabs = self.iface.mainWindow().tabifiedDockWidgets(self.details)
        for dock in candidates:
            try:
                if dock is not None and dock in tabs and not dock.isHidden():
                    dock.raise_()
                    return
            except RuntimeError:
                # Dock wurde inzwischen gelöscht (z. B. Plugin neu geladen)
                continue

    def _on_work_dock_visible(self, dock, visible: bool):
        if visible:
            self._last_work_dock = dock

    def focus_details_label(self):
        """Doppelklick / Enter auf ein Objekt: Bezeichnung in den Details bearbeiten."""
        self._update_details()
        if self.details is not None and self.details.objects_page is not None:
            self.details.objects_page.focus_label()

    def show_marker(self, fid):
        """Marker in den Details anzeigen (Auswahl über das gemeinsame Auswahlwerkzeug)."""
        details = self.details
        feat = self.layer.getFeature(fid) if self.layer else None
        if details is not None and feat is not None and feat.isValid():
            details.show_feature(feat, self)
        self.schedule_details_update()

    def show_marker_placeholder(self):
        """Das einzelne Zeichen ist abgewählt oder gelöscht."""
        self.schedule_details_update()

    def refresh_marker_views(self, fids):
        """Symbolpalette („Auf der Karte“) und Details nach Änderungen an `fids` aktualisieren."""
        if hasattr(self, "svg_dock_widget"):
            self.svg_dock_widget.refresh_marker_list()
        dock = self.details
        # Nur eingreifen, wenn die Details gerade genau einen dieser Marker zeigen
        if dock is None or not dock.showing_marker() or dock.feat.id() not in fids:
            return
        feat = self.layer.getFeature(dock.feat.id()) if self.layer else None
        if feat is not None and feat.isValid():
            dock.show_feature(feat, self)
        else:
            dock.show_placeholder()

    def _open_marker_table(self):
        if not self.layer:
            self.activate()
        if not self.layer:
            self._show_error_alert(
                "Marker-Tabelle",
                "Keine Karte vorhanden.",
                "Bitte zuerst eine Karte in das Projekt laden, dann die Marker-Tabelle öffnen.",
            )
            return
        if self.marker_table is None:
            self.marker_table = MarkerTableDialog(self, self._navigate_to_feature, self.iface.mainWindow())
        self.marker_table.show()
        self.marker_table.raise_()
        self.marker_table.activateWindow()

    def _open_photo_target(self):
        if not self.layer:
            self.activate()
        if not self.layer:
            self._show_error_alert(
                "Zeichen aus Drohnenfoto",
                "Keine Karte vorhanden.",
                "Bitte zuerst eine Karte in das Projekt laden, dann das Drohnenfoto öffnen.",
            )
            return
        if self.photo_target is None:
            self.photo_target = PhotoTargetDialog(self, self.iface.mainWindow())
        self.photo_target.show()
        self.photo_target.raise_()
        self.photo_target.activateWindow()

    def _on_labeling_dirty(self):
        """FeatureOperations callback after a label-affecting attribute change."""
        if not self.layer:
            return
        apply_labeling(self.layer, self.settings)
        self.layer.triggerRepaint()
        if hasattr(self.iface, "layerTreeView"):
            self.iface.layerTreeView().refreshLayerSymbology(self.layer.id())
        self.canvas.refresh()

    def _open_search_dialog(self):
        NominatimSearchDialog(self.canvas, self.iface.mainWindow()).exec()

    def _toggle_own_position(self, checked: bool):
        """Standort-Button: gedrückt → Standort suchen und anzeigen, erneut geklickt → wieder entfernen."""
        if self.own_position is None:
            self.own_position = OwnPositionLocator(self.iface, self.iface.mainWindow())
            self.own_position.active_changed.connect(self._on_own_position_active)
        if checked:
            self.own_position.locate()
        else:
            self.own_position.hide()
        # Schlägt die Suche sofort fehl, springt der Button gleich wieder heraus
        self._on_own_position_active(self.own_position.active)

    def _on_own_position_active(self, active: bool):
        if getattr(self, "own_position_action", None):
            self.own_position_action.setChecked(active)

    def _add_designer_action(self, designer):
        self._designer_actions.append(add_designer_action(designer))
        self._designer_actions.append(add_legend_action(designer))

    def _open_template_dialog(self):
        # open() statt exec(): modal, aber ohne eigene Ereignisschleife – der Dialog blendet sich zum Anpassen
        # des Ausschnitts auf der Karte aus, was exec() beenden würde
        if self._template_dialog is not None:
            if self._template_dialog.isVisible():
                self._template_dialog.raise_()
                self._template_dialog.activateWindow()
            return
        dialog = TemplateDialog(self.plugin_dir, self.iface.mainWindow())
        dialog.finished.connect(self._on_template_dialog_finished)
        self._template_dialog = dialog
        dialog.open()

    def _on_template_dialog_finished(self, _result: int):
        if self._template_dialog is not None:
            self._template_dialog.deleteLater()
            self._template_dialog = None

    def _hook_marker_history(self):
        """Taktische Zeichen in die Rückgängig-Historie der Objektplanung aufnehmen."""
        if self.layer is None:
            return
        if self._marker_history is None:
            self._marker_history = MarkerHistory(
                self._planning_controller().layers.history, ROLE_MARKERS, self._after_marker_undo, parent=self.canvas
            )
        self._marker_history.attach(self.layer)

    def _after_marker_undo(self, fids):
        """Nach Rückgängig/Wiederherstellen bei Zeichen: Symbole (eins je Zeichen), Auswahl, Ansichten auffrischen."""
        self._update_renderer()
        if self.move_tool:
            # Hebt die Auswahl auf, wenn das Zeichen dabei verschwunden ist
            self.move_tool.refresh_selection()
        self.refresh_marker_views(fids)
        if self.planning:
            self.planning.layers.notify_changed()
        self.canvas.refresh()

    def _planning_undo_available(self) -> bool:
        """Objektplanung vorhanden und kein Vektorlayer im QGIS-Bearbeitungsmodus."""
        if self.planning is None:
            return False
        return not any(
            isinstance(layer, QgsVectorLayer) and layer.isEditable()
            for layer in QgsProject.instance().mapLayers().values()
        )

    def _planning_controller(self) -> PlanningController:
        """Steuerung von Hotbar und Auswahlwerkzeug – für taktische Zeichen und Objektplanung gemeinsam."""
        if self.planning is None:
            self.planning = PlanningController(self.iface, self.plugin_dir, self)
            # Schließen über das X des Docks soll den Toolbar-Button mitnehmen
            self.planning.dock_open_changed.connect(self._on_planning_dock_open_changed)
        return self.planning

    def _on_planning_dock_open_changed(self, is_open: bool):
        if getattr(self, "planning_action", None):
            self.planning_action.setChecked(is_open)

    def _toggle_planning(self, checked: bool):
        controller = self._planning_controller()
        controller.toggle_dock(checked)
        if checked:
            self._arrange_docks(front=controller.dock)
            # Umschalten: Objektplanung ein, Toolbox aus – Hotbar und Auswahl bleiben für die Objektplanung
            if self.action is not None and self.action.isChecked():
                self._reactivate_on_read = False
                self.deactivate()

    def _arrange_docks(self, front=None):
        """Symbolpalette, Details und Objektplanung als Tabs übereinanderlegen, ``front`` liegt vorn.

        Jedes Dock wird nur einmal eingereiht. Eine Auswahl auf der Karte holt
        dann die Details nach vorn, das Abwählen den vorigen Tab zurück.
        """
        planning_dock = self.planning.dock if self.planning else None
        docks = [
            dock
            for dock in (self.dock, self.details, planning_dock)
            if dock is not None and not dock.isHidden() and not dock.isFloating()
        ]
        for dock in docks:
            if dock in self._tabified_docks:
                continue
            # Neue Tabs kommen ans Ende der Gruppe – die Reihenfolge oben ergibt die Tab-Reihenfolge
            anchor = next((d for d in docks if d in self._tabified_docks), None)
            if anchor is not None:
                self.iface.mainWindow().tabifyDockWidget(anchor, dock)
            self._tabified_docks.add(dock)
            if dock is not self.details:
                # Sichtbar werden heißt hier: Tab liegt vorn
                dock.visibilityChanged.connect(lambda visible, d=dock: self._on_work_dock_visible(d, visible))
        if front is not None and not front.isHidden():
            front.raise_()

    def _open_setup_dialog(self, mode: str | None = None):
        """Öffnet den Setup-Dialog im gewählten Modus (Standard: Einstellung aus QgsSettings, Assistent).

        Beide Dialoge können einen Wechsel in den jeweils anderen Modus anfordern (``switch_to``).
        """
        mode = mode or get_setup_mode()
        parent = self.iface.mainWindow()
        if mode == SETUP_MODE_WIZARD:
            dialog = SetupDialog(self, parent)
            dialog.run()
        else:
            dialog = ClassicSetupDialog(self, parent)
            dialog.exec()
        if dialog.switch_to and dialog.switch_to != mode:
            self._open_setup_dialog(dialog.switch_to)

    def _open_config_dialog(self):
        def new_icon_defaults():
            s = self.settings
            return s.new_icon_scaling_with_map, s.new_icon_fixed_size, s.new_icon_size

        before = new_icon_defaults()
        if ConfigDialog(self.settings, self.iface.mainWindow(), self._planning_controller()).exec_and_apply():
            # Geänderte Standardgröße soll sofort gelten, nicht die zuletzt verstellte
            if self.feature_ops and new_icon_defaults() != before:
                self.feature_ops.forget_last_size()
            self.settings.save_settings(QgsProject.instance())
            self._apply_mgrs_resolution(QgsProject.instance())
            if self.layer:
                self._init_renderer(self.layer)

    def _pick_vector_layers(self, title: str) -> list[QgsVectorLayer] | None:
        """Open a checkbox-list dialog for selecting one or more vector layers.

        Defaults to the active layer being pre-checked, if any.
        Returns None on cancel, or the list of chosen layers (possibly empty
        means cancel — we treat empty selection as cancel).
        """
        project = QgsProject.instance()
        vector_layers = [
            lyr for lyr in project.mapLayers().values() if isinstance(lyr, QgsVectorLayer) and lyr.isValid()
        ]
        if not vector_layers:
            self._show_error_alert(
                title,
                "Keine Vektorlayer im Projekt",
                "Fügen Sie zuerst einen Vektorlayer hinzu und rufen Sie den Menüpunkt erneut auf.",
            )
            return None

        active = self.iface.activeLayer()
        active_id = active.id() if isinstance(active, QgsVectorLayer) else None
        return _LayerPickDialog.pick(self.iface.mainWindow(), title, vector_layers, active_id)

    def _export_selected_layer_as_dji(self):
        layers = self._pick_vector_layers("Flugrouten-Export (Drohne)")
        if not layers:
            return

        if len(layers) == 1:
            target_paths = [self._ask_single_save_path(layers[0], "kmz", "KMZ für Drohne (*.kmz);;KML (*.kml)")]
            if not target_paths[0]:
                return
        else:
            folder = self._ask_output_folder("Ordner für KMZ-Dateien wählen")
            if not folder:
                return
            target_paths = [os.path.join(folder, _safe_filename(lyr.name()) + ".kmz") for lyr in layers]

        self._run_batch_export(
            title="Flugrouten-Export (Drohne)",
            layers=layers,
            target_paths=target_paths,
            run=lambda lyr, path, _on_fb, _chk: DjiKmlExporter(
                on_success=lambda _p: None,
                on_error=lambda *a: None,
            ).export(lyr, path),
        )

    def _export_selected_layer_as_mbtiles(self):
        layers = self._pick_vector_layers("Ebenenlayer-Export (Drohne)")
        if not layers:
            return

        zoom = _MbtilesZoomDialog.ask(self.iface.mainWindow())
        if zoom is None:
            return
        zoom_min, zoom_max = zoom

        if len(layers) == 1:
            target_paths = [self._ask_single_save_path(layers[0], "mbtiles", "MBTiles (*.mbtiles)")]
            if not target_paths[0]:
                return
        else:
            folder = self._ask_output_folder("Ordner für MBTiles wählen")
            if not folder:
                return
            target_paths = [os.path.join(folder, _safe_filename(lyr.name()) + ".mbtiles") for lyr in layers]

        self._run_batch_export(
            title="Ebenenlayer-Export (Drohne)",
            layers=layers,
            target_paths=target_paths,
            run=lambda lyr, path, on_fb, chk: DjiMbtilesExporter(
                on_success=lambda _p: None,
                on_error=lambda *a: None,
                on_feedback=on_fb,
                on_cancel_check=chk,
            ).export(lyr, path, zoom_min, zoom_max),
        )

    def _ask_single_save_path(self, layer: QgsVectorLayer, ext: str, file_filter: str) -> str | None:
        initial_dir = os.path.join(os.path.expanduser("~"), "Desktop")
        if not os.path.isdir(initial_dir):
            initial_dir = os.path.expanduser("~")
        initial_path = os.path.join(initial_dir, _safe_filename(layer.name()) + "." + ext)
        path, _ = QFileDialog.getSaveFileName(self.iface.mainWindow(), "Datei speichern", initial_path, file_filter)
        if not path:
            return None
        lower = path.lower()
        if ext == "kmz" and not (lower.endswith(".kmz") or lower.endswith(".kml")):
            path += ".kmz"
        elif ext == "mbtiles" and not lower.endswith(".mbtiles"):
            path += ".mbtiles"
        return path

    def _ask_output_folder(self, title: str) -> str | None:
        initial = os.path.join(os.path.expanduser("~"), "Desktop")
        if not os.path.isdir(initial):
            initial = os.path.expanduser("~")
        folder = QFileDialog.getExistingDirectory(self.iface.mainWindow(), title, initial)
        return folder or None

    def _run_batch_export(self, title, layers, target_paths, run):
        """Loop over layers with a progress dialog; collect failures, show summary at end.

        The progress bar has `total * 100` steps so within-layer feedback
        (e.g. per zoom level from the MBTiles algorithm) can move it
        smoothly. Callers pass a `run(layer, path, on_feedback, cancel_check)`
        where `on_feedback(percent, text)` is optional and fires from inside
        the algorithm's feedback loop.
        """
        total = len(layers)
        progress = QProgressDialog("Export wird vorbereitet …", "Abbrechen", 0, total * 100, self.iface.mainWindow())
        progress.setWindowTitle(title)
        progress.setWindowModality(Qt.WindowModality.WindowModal)
        progress.setMinimumDuration(0)
        progress.setValue(0)
        QCoreApplication.processEvents()

        successes: list[str] = []
        failures: list[tuple[str, str]] = []

        for i, (lyr, path) in enumerate(zip(layers, target_paths)):
            if progress.wasCanceled():
                break
            base_label = f"„{lyr.name()}“ ({i + 1}/{total})"
            progress.setLabelText(f"Exportiere {base_label} …")
            progress.setValue(i * 100)
            QCoreApplication.processEvents()

            def on_feedback(pct: int, text: str, _i=i, _label=base_label):
                # Clamp and combine layer-step + sub-step for a continuous bar.
                pct = max(0, min(100, pct))
                progress.setValue(_i * 100 + pct)
                if text:
                    progress.setLabelText(f"Exportiere {_label} — {text}")
                QCoreApplication.processEvents()

            def check_cancel():
                QCoreApplication.processEvents()
                return progress.wasCanceled()

            try:
                ok = run(lyr, path, on_feedback, check_cancel)
                if ok:
                    successes.append(path)
                else:
                    failures.append((lyr.name(), "Export meldete Fehler (siehe Log)"))
            except Exception as e:
                logger.exception("Export fehlgeschlagen für Layer %s", lyr.name())
                failures.append((lyr.name(), str(e)))
            progress.setValue((i + 1) * 100)
            QCoreApplication.processEvents()

        progress.close()

        if successes and not failures:
            self.iface.messageBar().pushMessage(
                "Fertig",
                f"{len(successes)} von {total} Layern exportiert.",
                Qgis.MessageLevel.Success,
            )
        elif successes and failures:
            detail = "\n".join(f"• {name}: {err}" for name, err in failures)
            self._show_error_alert(
                title,
                f"{len(successes)} von {total} Layern erfolgreich, {len(failures)} fehlgeschlagen",
                detail,
            )
        elif failures:
            detail = "\n".join(f"• {name}: {err}" for name, err in failures)
            self._show_error_alert(title, "Keiner der Layer konnte exportiert werden", detail)
        else:
            self.iface.messageBar().pushMessage(title, "Abgebrochen.", Qgis.MessageLevel.Warning)

    def _export_portable_package(self):
        """Menüpunkt-Handler: Dialog öffnen und Export durchführen."""
        PortableExporter(
            self.plugin_dir,
            get_layer=lambda: self.layer,
            on_success=lambda zip_path: self.iface.messageBar().pushMessage(
                "Erfolg", f"Portables Paket wurde erstellt: {zip_path}", Qgis.MessageLevel.Info
            ),
            on_error=self._show_error_alert,
        ).prompt_and_export(self.iface.mainWindow())


def _safe_filename(name: str) -> str:
    keep = "-_. "
    cleaned = "".join(c if c.isalnum() or c in keep else "_" for c in name).strip()
    return cleaned or "layer"


class _LayerPickDialog(QDialog):
    """Checkbox list of vector layers. Returns chosen layers on accept."""

    def __init__(self, parent, title: str, layers: list[QgsVectorLayer], active_id: str | None):
        super().__init__(parent)
        self.setWindowTitle(title)
        self._layers = layers

        layout = QVBoxLayout(self)
        layout.addWidget(QLabel("Layer zum Exportieren wählen (Mehrfachauswahl möglich):"))

        self._list = QListWidget(self)
        for lyr in layers:
            item = QListWidgetItem(lyr.name())
            item.setFlags(item.flags() | Qt.ItemFlag.ItemIsUserCheckable)
            item.setCheckState(Qt.CheckState.Checked if lyr.id() == active_id else Qt.CheckState.Unchecked)
            self._list.addItem(item)
        layout.addWidget(self._list)

        # Quick selection helpers — saves clicking when the user wants all/none.
        btn_row = QVBoxLayout()
        select_all = QPushButton("Alle auswählen", self)
        select_all.clicked.connect(self._select_all)
        select_none = QPushButton("Keine auswählen", self)
        select_none.clicked.connect(self._select_none)
        btn_row.addWidget(select_all)
        btn_row.addWidget(select_none)
        layout.addLayout(btn_row)

        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel)
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)
        layout.addWidget(buttons)

        self.resize(380, 420)

    def _select_all(self):
        for i in range(self._list.count()):
            self._list.item(i).setCheckState(Qt.CheckState.Checked)

    def _select_none(self):
        for i in range(self._list.count()):
            self._list.item(i).setCheckState(Qt.CheckState.Unchecked)

    def chosen(self) -> list[QgsVectorLayer]:
        result = []
        for i, lyr in enumerate(self._layers):
            if self._list.item(i).checkState() == Qt.CheckState.Checked:
                result.append(lyr)
        return result

    @classmethod
    def pick(
        cls,
        parent,
        title: str,
        layers: list[QgsVectorLayer],
        active_id: str | None,
    ) -> list[QgsVectorLayer] | None:
        dlg = cls(parent, title, layers, active_id)
        if dlg.exec() != QDialog.DialogCode.Accepted:
            return None
        chosen = dlg.chosen()
        return chosen or None
