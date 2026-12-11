"""Dialog zum Auswählen und Öffnen von Druckvorlagen (.qpt), mitgelieferten wie eigenen."""

import os
import re

from qgis.core import Qgis, QgsGeometry, QgsProject, QgsReferencedPointXY, QgsSettings
from qgis.gui import QgsRubberBand
from qgis.PyQt.QtCore import Qt, QTimer
from qgis.PyQt.QtGui import QColor
from qgis.PyQt.QtWidgets import (
    QCheckBox,
    QComboBox,
    QCompleter,
    QDialog,
    QDialogButtonBox,
    QFileDialog,
    QFormLayout,
    QFrame,
    QGroupBox,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QListWidget,
    QListWidgetItem,
    QMessageBox,
    QPushButton,
    QScrollArea,
    QTreeWidget,
    QTreeWidgetItem,
    QVBoxLayout,
    QWidget,
)
from qgis.utils import iface

from ..layout.legend import in_legend, legend_candidates, set_in_legend
from ..layout.print_template import (
    EINHEIT_ZEICHEN,
    EMPFOHLENE_MASSSTAEBE,
    GITTER_NAMEN,
    KARTENTITEL_VORSCHLAEGE,
    MASSSTAB_VORSCHLAEGE,
    PrintArea,
    PrintInfo,
    TemplateEntry,
    TemplateInfo,
    add_user_template,
    bundeslogo_items,
    is_logo_confirmed,
    list_templates,
    load_print_template,
    ortsverband_names,
    print_area,
    set_logo_confirmed,
    template_info,
    user_template_path,
)
from .print_area_tool import PrintAreaTool
from .theme import muted_style

_LAST_DIR_KEY = "THWToolbox/print/template_import_dir"
# Zuletzt gewählter Maßstab: automatisch, die Empfehlung des Papierformats oder ein fester Wert
_SCALE_KEY = "THWToolbox/print/massstab"
# Beim Öffnen gewählt, solange keine andere Vorlage verlangt ist
_DEFAULT_TEMPLATE = "THW_A4_QUER.qpt"
_SCALE_AUTO = 0
_SCALE_RECOMMENDED = -1
# Rahmen des Druckausschnitts im Kartenfenster, solange der Dialog offen ist
_FRAME_COLOR = QColor(220, 0, 0)
_FRAME_FILL = QColor(220, 0, 0, 25)


class TemplateDialog(QDialog):
    """Listet mitgelieferte und eigene Vorlagen und öffnet die gewählte im Designer.

    Ortsverband, Einheit, Bearbeiter und Gitter werden in den Benutzereinstellungen
    gemerkt, Kartentitel und Einsatz im Projekt, die Legenden-Auswahl an den Layern.
    """

    def __init__(self, plugin_dir: str, parent=None):
        super().__init__(parent)
        self._plugin_dir = plugin_dir
        self._assets_dir = os.path.join(plugin_dir, "templates", "assets")
        self.setWindowTitle("THW Toolbox – Druckvorlagen")
        self.resize(820, 680)

        layout = QVBoxLayout(self)
        layout.setContentsMargins(12, 12, 12, 12)
        layout.setSpacing(8)

        hint = QLabel(
            "Wählen Sie eine Druckvorlage und öffnen Sie sie im QGIS Layout-Designer. "
            "Die Vorlage wird als neues Layout im Projekt angelegt."
        )
        hint.setWordWrap(True)
        hint.setStyleSheet(muted_style())
        layout.addWidget(hint)

        info = PrintInfo.load()
        self._template_info = TemplateInfo()
        self._canvas = iface.mapCanvas()
        self._frame = QgsRubberBand(self._canvas, Qgis.GeometryType.Polygon)
        self._frame.setStrokeColor(_FRAME_COLOR)
        self._frame.setFillColor(_FRAME_FILL)
        self._frame.setWidth(2)
        # Auf der Karte gewählte Mitte des Ausschnitts (sonst die des Kartenfensters) und laufende Auswahl
        self._center: QgsReferencedPointXY | None = None
        self._pick_tool: PrintAreaTool | None = None
        self._pick_scale: int | None = None
        self._previous_tool = None
        self._pick_message = None
        left = QVBoxLayout()
        left.addWidget(self._build_template_box(), 3)
        left.addWidget(self._build_legend_box(info), 2)
        columns = QHBoxLayout()
        columns.addLayout(left, 1)
        right = QVBoxLayout()
        right.addWidget(self._build_info_box(info))
        right.addWidget(self._build_scale_box())
        right.addStretch(1)
        columns.addLayout(right, 1)
        # In einer Scrollfläche: Ist das Fenster zu niedrig (kleiner Bildschirm, große Schrift), wird gescrollt,
        # statt die Abschnitte zusammenzuquetschen – sonst lägen die Knöpfe über der Vorlagenliste
        content = QWidget()
        content.setLayout(columns)
        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QFrame.Shape.NoFrame)
        scroll.setWidget(content)
        layout.addWidget(scroll, 1)

        btn_row = QHBoxLayout()
        self._open_btn = QPushButton("Im Designer öffnen")
        self._open_btn.setDefault(True)
        self._open_btn.clicked.connect(self._open_selected)
        btn_row.addStretch(1)
        btn_row.addWidget(self._open_btn)
        layout.addLayout(btn_row)

        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Close)
        buttons.rejected.connect(self.reject)
        layout.addWidget(buttons)

        self._populate()

    def _build_template_box(self) -> QGroupBox:
        box = QGroupBox("Vorlage")
        vbox = QVBoxLayout(box)

        self._tree = QTreeWidget()
        self._tree.setHeaderHidden(True)
        self._tree.setRootIsDecorated(False)
        self._tree.setMinimumHeight(240)  # alle mitgelieferten Vorlagen ohne Scrollen
        self._tree.itemDoubleClicked.connect(lambda *_: self._open_selected())
        self._tree.currentItemChanged.connect(lambda *_: self._on_template_changed())
        vbox.addWidget(self._tree, 1)

        row = QHBoxLayout()
        add_btn = QPushButton("Eigene hinzufügen …")
        add_btn.setToolTip(
            "Eigene Layoutvorlagen (.qpt) aufnehmen. Die Angaben aus diesem Dialog stehen darin als "
            "Layout-Variablen bereit, z. B. [% @thw_kartentitel %], [% @thw_ov %], [% @thw_bearbeiter %]."
        )
        add_btn.clicked.connect(self._add_own_templates)
        self._remove_btn = QPushButton("Entfernen")
        self._remove_btn.setToolTip("Gewählte eigene Vorlage entfernen")
        self._remove_btn.clicked.connect(self._remove_own_template)
        row.addWidget(add_btn)
        row.addWidget(self._remove_btn)
        row.addStretch(1)
        vbox.addLayout(row)
        return box

    def _build_legend_box(self, info: PrintInfo) -> QGroupBox:
        self._legend_box = QGroupBox("Zeichenerklärung aufräumen")
        self._legend_box.setCheckable(True)
        self._legend_box.setChecked(info.tidy_legend)
        self._legend_box.setToolTip(
            "Aus: Die Legende der Vorlage bleibt, wie sie ist, und folgt dem Layerbaum des Projekts."
        )
        vbox = QVBoxLayout(self._legend_box)

        hint = QLabel(
            "Angehakte Layer erscheinen in der Legende, jedes Zeichen einmal und gleich groß. "
            "Hintergrundkarten stehen unter „Quellen“. Später im Designer: Button „Legende aktualisieren“ "
            "(Pfeil daneben: einstellen, was in der Legende steht)."
        )
        hint.setWordWrap(True)
        hint.setStyleSheet(muted_style())
        vbox.addWidget(hint)

        self._legend_list = QListWidget()
        for layer in legend_candidates():
            item = QListWidgetItem(layer.name())
            item.setData(Qt.ItemDataRole.UserRole, layer.id())
            item.setFlags(item.flags() | Qt.ItemFlag.ItemIsUserCheckable)
            item.setCheckState(Qt.CheckState.Checked if in_legend(layer) else Qt.CheckState.Unchecked)
            self._legend_list.addItem(item)
        vbox.addWidget(self._legend_list, 1)
        return self._legend_box

    def _build_info_box(self, info: PrintInfo) -> QGroupBox:
        box = QGroupBox("Angaben im Kartenrand")
        form = QFormLayout(box)

        self._ov_edit = QLineEdit(info.ortsverband)
        self._ov_edit.setPlaceholderText("Name eingeben, z. B. Aachen")
        completer = QCompleter(ortsverband_names(self._plugin_dir), self._ov_edit)
        completer.setCaseSensitivity(Qt.CaseSensitivity.CaseInsensitive)
        completer.setFilterMode(Qt.MatchFlag.MatchContains)
        self._ov_edit.setCompleter(completer)
        form.addRow("Ortsverband:", self._ov_edit)

        self._einheit_edit = QLineEdit(info.einheit)
        form.addRow("Einheit:", self._einheit_edit)

        self._einheit_kurz_edit = QLineEdit(info.einheit_kurz)
        self._einheit_kurz_edit.setToolTip("Kurzform für den Bildnachweis, z. B. „TrUL“")
        form.addRow("Einheit (Kürzel):", self._einheit_kurz_edit)

        self._zeichen_combo = QComboBox()
        for key, (name, _) in EINHEIT_ZEICHEN.items():
            self._zeichen_combo.addItem(name, key)
        self._zeichen_combo.setCurrentIndex(self._zeichen_combo.findData(info.einheit_zeichen))
        self._zeichen_combo.setToolTip(
            "Taktisches Zeichen oben rechts in den Vorlagen der THW Toolbox: zeigt, von welcher Einheit die Karte "
            "stammt. Die Vorlagen der THW-Leitung haben keinen Platz dafür."
        )
        form.addRow("Taktisches Zeichen:", self._zeichen_combo)

        self._bearbeiter_edit = QLineEdit(info.bearbeiter)
        form.addRow("Bearbeiter:", self._bearbeiter_edit)

        self._kartentitel_combo = QComboBox()
        self._kartentitel_combo.setEditable(True)
        self._kartentitel_combo.addItems(KARTENTITEL_VORSCHLAEGE)
        self._kartentitel_combo.setCurrentText(info.kartentitel)
        self._kartentitel_combo.setToolTip("Sagt, was die Karte zeigt. Wird im Projekt gespeichert")
        form.addRow("Kartentitel:", self._kartentitel_combo)

        self._einsatz_edit = QLineEdit(info.einsatz)
        self._einsatz_edit.setToolTip("Wird im Projekt gespeichert")
        form.addRow("Einsatz:", self._einsatz_edit)

        self._einsatzort_edit = QLineEdit(info.einsatzort)
        self._einsatzort_edit.setToolTip("Steht mit dem Einsatz unter dem Kartentitel. Wird im Projekt gespeichert")
        form.addRow("Einsatzort:", self._einsatzort_edit)

        self._blatt_edit = QLineEdit(info.blatt)
        self._blatt_edit.setPlaceholderText("nur bei mehreren Blättern, z. B. 2/4")
        form.addRow("Blatt:", self._blatt_edit)

        self._gitter_combo = QComboBox()
        for key, name in GITTER_NAMEN.items():
            self._gitter_combo.addItem(name, key)
        self._gitter_combo.setCurrentIndex(self._gitter_combo.findData(info.gitter))
        self._gitter_combo.setToolTip(
            "Gitter mit Randbeschriftung in den Vorlagen der THW Toolbox: UTMREF-Meldegitter oder "
            "geografische Koordinaten. Welches Gitter die Karte trägt, steht in der Seitenleiste."
        )
        form.addRow("Gitter:", self._gitter_combo)

        return box

    def _build_scale_box(self) -> QGroupBox:
        box = QGroupBox("Maßstab der Hauptkarte")
        vbox = QVBoxLayout(box)

        self._scale_combo = QComboBox()
        self._scale_combo.setEditable(True)
        self._scale_combo.setInsertPolicy(QComboBox.InsertPolicy.NoInsert)
        self._scale_combo.setToolTip(
            "Automatisch: Vorlagen der THW Toolbox übernehmen den Ausschnitt des Kartenfensters, alle übrigen "
            "behalten den Maßstab der Vorlage.\nEmpfohlen je Papierformat (wie die Vorlagen der THW-Leitung, "
            "gleicher Ausschnitt auf jedem Format): "
            + ", ".join(f"{paper} {_format_scale(s)}" for paper, s in EMPFOHLENE_MASSSTAEBE.items())
            + ".\nEigene Werte eintippen, z. B. 1:12500."
        )
        self._scale_combo.currentTextChanged.connect(lambda *_: self._on_scale_changed())
        vbox.addWidget(self._scale_combo)

        self._scale_hint = QLabel()
        self._scale_hint.setWordWrap(True)
        self._scale_hint.setStyleSheet("color: gray;")
        vbox.addWidget(self._scale_hint)

        self._pick_btn = QPushButton("Ausschnitt auf Karte anpassen")
        self._pick_btn.setToolTip(
            "Dialog ausblenden und den roten Rahmen mit der Maus verschieben.\n"
            "Linksklick übernimmt, Rechtsklick bricht ab. Mausrad zoomt."
        )
        self._pick_btn.clicked.connect(self._start_pick)
        vbox.addWidget(self._pick_btn)
        return box

    def _current_info(self) -> PrintInfo:
        return PrintInfo(
            ortsverband=self._ov_edit.text().strip(),
            einheit=self._einheit_edit.text().strip(),
            einheit_kurz=self._einheit_kurz_edit.text().strip(),
            einheit_zeichen=self._zeichen_combo.currentData(),
            bearbeiter=self._bearbeiter_edit.text().strip(),
            einsatz=self._einsatz_edit.text().strip(),
            kartentitel=self._kartentitel_combo.currentText().strip(),
            einsatzort=self._einsatzort_edit.text().strip(),
            blatt=self._blatt_edit.text().strip(),
            gitter=self._gitter_combo.currentData(),
            tidy_legend=self._legend_box.isChecked(),
        )

    def _populate(self, select_path: str | None = None) -> None:
        """Vorlagen nach Gruppen auflisten; gewählt wird `select_path`, sonst THW A4 quer bzw. die erste Vorlage."""
        self._tree.clear()
        groups: dict[str, QTreeWidgetItem] = {}
        selected = None
        for entry in list_templates(self._plugin_dir):
            group = groups.get(entry.group)
            if group is None:
                group = groups[entry.group] = QTreeWidgetItem(self._tree, [entry.group])
                group.setFlags(Qt.ItemFlag.ItemIsEnabled)
                font = group.font(0)
                font.setBold(True)
                group.setFont(0, font)
            item = QTreeWidgetItem(group, [entry.name])
            item.setData(0, Qt.ItemDataRole.UserRole, entry)
            item.setToolTip(0, entry.path)
            wanted = entry.path == select_path if select_path else os.path.basename(entry.path) == _DEFAULT_TEMPLATE
            if selected is None or wanted:
                selected = item
        self._tree.expandAll()

        if selected is None:
            empty = QTreeWidgetItem(self._tree, ["Keine Vorlagen (.qpt) gefunden."])
            empty.setFlags(Qt.ItemFlag.NoItemFlags)
        else:
            self._tree.setCurrentItem(selected)
        self._update_buttons()

    def _current_entry(self) -> TemplateEntry | None:
        item = self._tree.currentItem()
        return item.data(0, Qt.ItemDataRole.UserRole) if item else None

    def _update_buttons(self) -> None:
        entry = self._current_entry()
        self._open_btn.setEnabled(entry is not None and self._selected_scale() is not None)
        self._pick_btn.setEnabled(entry is not None and self._selected_scale() is not None)
        self._remove_btn.setEnabled(entry is not None and entry.is_own)

    def _on_template_changed(self) -> None:
        """Maßstabsauswahl an die Vorlage anpassen; wer die Empfehlung gewählt hat, bekommt die des neuen Formats."""
        if self._scale_combo.count():
            choice, text = self._scale_choice(), self._scale_combo.currentText()
        else:
            choice, text = QgsSettings().value(_SCALE_KEY, _SCALE_AUTO, type=int), ""
        entry = self._current_entry()
        self._template_info = template_info(entry.path) if entry else TemplateInfo()
        self._zeichen_combo.setEnabled(self._template_info.unit_sign)
        self._fill_scale_combo(choice, text)
        self._on_scale_changed()

    def _fill_scale_combo(self, choice: int | None, text: str) -> None:
        """`choice` wie in `_scale_choice`; bei `None` (ungültige Eingabe) bleibt `text` stehen."""
        recommended = self._template_info.recommended_scale
        combo = self._scale_combo
        combo.blockSignals(True)
        combo.clear()
        auto = print_area(self._template_info, self._canvas, None, self._center)
        combo.addItem(f"Automatisch ({_format_scale(round(auto.scale))})" if auto else "Automatisch", _SCALE_AUTO)
        for scale in MASSSTAB_VORSCHLAEGE:
            label = _format_scale(scale)
            if scale == recommended:
                label += f" – empfohlen für {self._template_info.paper}"
            combo.addItem(label, scale)

        if choice == _SCALE_RECOMMENDED:
            choice = recommended or _SCALE_AUTO
        index = combo.findData(choice) if choice is not None else -1
        if index >= 0:
            combo.setCurrentIndex(index)
        else:
            combo.setEditText(_format_scale(choice) if choice is not None else text)
        combo.blockSignals(False)

    def _selected_scale(self) -> int | None:
        """Gewählter Maßstab, `_SCALE_AUTO` für automatisch, `None` bei ungültiger Eingabe."""
        text = self._scale_combo.currentText()
        index = self._scale_combo.findText(text)
        if index >= 0:
            return self._scale_combo.itemData(index)
        return _parse_scale(text)

    def _scale_choice(self) -> int | None:
        """Wie `_selected_scale`, die Empfehlung des Papierformats aber als `_SCALE_RECOMMENDED`."""
        scale = self._selected_scale()
        if scale and scale == self._template_info.recommended_scale:
            return _SCALE_RECOMMENDED
        return scale

    def _on_scale_changed(self) -> None:
        info = self._template_info
        scale = self._selected_scale()
        area = None
        if scale is not None and self._current_entry():
            area = print_area(info, self._canvas, scale or None, self._center)
        where = "um die auf der Karte gewählte Mitte" if self._center else "zentriert auf die Mitte des Kartenfensters"
        shows = ""
        if area is not None and info.map_size_mm:
            width, height = (_format_distance(mm * area.scale / 1000) for mm in info.map_size_mm)
            shows = f"{_format_scale(round(area.scale))}, die Hauptkarte zeigt {width} × {height}"
        if scale is None:
            hint = "Maßstab als Zahl angeben, z. B. 1:12500."
        elif scale == _SCALE_AUTO and info.canvas_extent:
            hint = "Übernimmt den Ausschnitt des Kartenfensters, aufgerundet auf einen gängigen Maßstab"
            hint += f" ({where})" if self._center else ""
            hint += f": {shows}." if shows else "."
        elif scale == _SCALE_AUTO:
            hint = f"Maßstab der Vorlage: {shows}" if shows else "Behält den Maßstab der Vorlage"
            hint += f", {where}."
        elif shows:
            hint = f"{shows}, {where}."
        elif info.map_size_mm:
            width, height = (_format_distance(mm * scale / 1000) for mm in info.map_size_mm)
            hint = f"Die Hauptkarte zeigt {width} × {height}, {where}."
        else:
            hint = f"{where[0].upper()}{where[1:]}."
        if area is not None:
            hint += " Im Kartenfenster rot umrandet."
        self._scale_hint.setText(hint)
        self._show_frame(area)
        self._update_buttons()

    def _show_frame(self, area: PrintArea | None) -> None:
        """Druckausschnitt im Kartenfenster umranden; außerhalb von UTM leicht verzogen, wie er wirklich liegt."""
        if self._frame is None:
            return
        self._frame.reset(Qgis.GeometryType.Polygon)
        if area is None:
            return
        try:
            self._frame.setToGeometry(QgsGeometry.fromRect(area.extent).densifyByCount(20), area.crs)
        except Exception:  # QgsCsException: Ausschnitt nicht ins KBS des Kartenfensters umrechenbar
            self._frame.reset(Qgis.GeometryType.Polygon)

    def _start_pick(self) -> None:
        """Dialog ausblenden, Rahmen mit der Maus verschieben lassen (siehe `PrintAreaTool`)."""
        info, scale = self._template_info, self._selected_scale()
        if scale is None or self._current_entry() is None:
            return
        area = print_area(info, self._canvas, scale or None, self._center)
        if area is None:
            QMessageBox.information(
                self, "Ausschnitt anpassen", "Für diese Vorlage lässt sich der Ausschnitt nicht auf der Karte zeigen."
            )
            return
        # „Automatisch“ hinge beim Toolbox-Gitter vom Zoom ab – der Rahmen behält beim Verschieben seine Größe
        self._pick_scale = round(area.scale) if scale == _SCALE_AUTO and info.canvas_extent else None
        fixed = self._pick_scale or scale or None
        self._pick_tool = PrintAreaTool(
            self._canvas, self._frame, lambda center: print_area(info, self._canvas, fixed, center)
        )
        self._pick_tool.accepted.connect(self._on_pick_accepted)
        self._pick_tool.canceled.connect(self._end_pick)
        self._previous_tool = self._canvas.mapTool()

        self.hide()
        self._canvas.setMapTool(self._pick_tool)
        bar = iface.messageBar()
        self._pick_message = bar.createMessage(
            "Druckausschnitt", "Rahmen mit der Maus verschieben – Linksklick übernimmt, Rechtsklick bricht ab."
        )
        bar.pushItem(self._pick_message)

    def _on_pick_accepted(self, center: QgsReferencedPointXY) -> None:
        self._center = center
        if self._pick_scale:
            index = self._scale_combo.findData(self._pick_scale)
            if index >= 0:
                self._scale_combo.setCurrentIndex(index)
            else:
                self._scale_combo.setEditText(_format_scale(self._pick_scale))
        self._end_pick()

    def _end_pick(self) -> None:
        """Auswahl beenden (übernommen oder abgebrochen): Werkzeug zurück, Dialog wieder zeigen."""
        if self._pick_tool is None:
            return
        tool, self._pick_tool = self._pick_tool, None
        if self._canvas.mapTool() is tool:
            self._canvas.unsetMapTool(tool)
        if self._canvas.mapTool() is None and self._previous_tool is not None:
            self._canvas.setMapTool(self._previous_tool)
        self._previous_tool = None
        tool.deleteLater()
        if self._pick_message is not None:
            try:
                iface.messageBar().popWidget(self._pick_message)
            except RuntimeError:  # schon vom Nutzer geschlossen
                pass
            self._pick_message = None
        if self._frame is None:  # Dialog inzwischen geschlossen (Plugin entladen)
            return
        self.show()
        self.raise_()
        self.activateWindow()
        self._on_template_changed()

    def done(self, result: int) -> None:
        """Rahmen im Kartenfenster beim Schließen entfernen, auf welchem Weg auch immer."""
        if self._pick_tool is not None:
            self._pick_tool.canceled.disconnect(self._end_pick)
            frame, self._frame = self._frame, None
            self._end_pick()
            self._frame = frame
        if self._frame is not None:
            self._canvas.scene().removeItem(self._frame)
            self._frame = None
        super().done(result)

    def _add_own_templates(self) -> None:
        settings = QgsSettings()
        start = settings.value(_LAST_DIR_KEY, os.path.expanduser("~"))
        paths, _ = QFileDialog.getOpenFileNames(
            self, "Eigene Druckvorlagen hinzufügen", start, "QGIS-Layoutvorlagen (*.qpt)"
        )
        if not paths:
            return
        settings.setValue(_LAST_DIR_KEY, os.path.dirname(paths[0]))

        added = None
        for path in paths:
            target = user_template_path(path)
            if os.path.exists(target) and os.path.abspath(target) != os.path.abspath(path):
                answer = QMessageBox.question(
                    self,
                    "Vorlage ersetzen?",
                    f"Es gibt bereits eine eigene Vorlage „{os.path.basename(target)}“. Ersetzen?",
                )
                if answer != QMessageBox.StandardButton.Yes:
                    continue
            try:
                added = add_user_template(path)
            except OSError as e:
                QMessageBox.critical(self, "Fehler", f"Vorlage konnte nicht übernommen werden:\n{e}")
        self._populate(added)

    def _remove_own_template(self) -> None:
        entry = self._current_entry()
        if entry is None or not entry.is_own:
            return
        answer = QMessageBox.question(
            self,
            "Vorlage entfernen?",
            f"Die eigene Vorlage „{entry.name}“ wird aus der Toolbox entfernt. "
            "Bereits im Projekt angelegte Layouts bleiben erhalten.",
        )
        if answer != QMessageBox.StandardButton.Yes:
            return
        try:
            os.remove(entry.path)
        except OSError as e:
            QMessageBox.critical(self, "Fehler", f"Vorlage konnte nicht entfernt werden:\n{e}")
        self._populate()

    def _save_legend_choice(self) -> None:
        project = QgsProject.instance()
        for row in range(self._legend_list.count()):
            item = self._legend_list.item(row)
            layer = project.mapLayer(item.data(Qt.ItemDataRole.UserRole))
            if layer is not None:
                set_in_legend(layer, item.checkState() == Qt.CheckState.Checked)

    def _open_selected(self) -> None:
        entry = self._current_entry()
        if entry is None:
            return

        info = self._current_info()
        if not info.ortsverband:
            QMessageBox.warning(self, "Ortsverband fehlt", "Bitte den Ortsverband angeben.")
            self._ov_edit.setFocus()
            return
        scale = self._selected_scale()
        if scale is None:
            QMessageBox.warning(self, "Maßstab ungültig", "Bitte den Maßstab als Zahl angeben, z. B. 1:12500.")
            self._scale_combo.setFocus()
            return
        info.save()
        QgsSettings().setValue(_SCALE_KEY, self._scale_choice())
        if info.tidy_legend:
            self._save_legend_choice()

        try:
            layout = load_print_template(
                entry.path, info, self._assets_dir, iface.mapCanvas(), scale or None, self._center
            )
        except ValueError as e:
            QMessageBox.critical(self, "Fehler", str(e))
            return

        if not self._confirm_logo(layout):
            return

        layout.setName(self._unique_layout_name(entry.layout_name))
        QgsProject.instance().layoutManager().addLayout(layout)
        self.accept()
        # Erst nach dem Schließen öffnen: sonst holt der schließende Dialog das Hauptfenster vor den Designer
        QTimer.singleShot(0, lambda: _show_designer(layout))

    def _confirm_logo(self, layout) -> bool:
        """Berechtigung für das Bundeslogo abfragen. `False`, wenn die Vorlage nicht geöffnet werden soll."""
        logos = bundeslogo_items(layout)
        if not logos or is_logo_confirmed():
            return True

        box = QMessageBox(self)
        box.setIcon(QMessageBox.Icon.Question)
        box.setWindowTitle("Bundeslogo verwenden?")
        box.setText(
            "Diese Vorlage trägt das Logo „Bundesanstalt Technisches Hilfswerk“ mit Bundesadler.\n\n"
            "Es darf nur für dienstliche Zwecke des THW verwendet werden. "
            "Sind Sie berechtigt, die Karte mit diesem Logo zu erstellen und weiterzugeben?"
        )
        with_logo = box.addButton("Ja, mit Logo öffnen", QMessageBox.ButtonRole.AcceptRole)
        without_logo = box.addButton("Ohne Logo öffnen", QMessageBox.ButtonRole.DestructiveRole)
        box.addButton(QMessageBox.StandardButton.Cancel)
        remember = QCheckBox("Berechtigung merken und nicht mehr fragen")
        box.setCheckBox(remember)
        box.exec()

        clicked = box.clickedButton()
        if clicked is with_logo:
            if remember.isChecked():
                set_logo_confirmed(True)
            return True
        if clicked is without_logo:
            for logo in logos:
                logo.setVisibility(False)
            return True
        return False

    @staticmethod
    def _unique_layout_name(base: str) -> str:
        manager = QgsProject.instance().layoutManager()
        existing = {lay.name() for lay in manager.layouts()}
        if base not in existing:
            return base
        i = 2
        while f"{base} ({i})" in existing:
            i += 1
        return f"{base} ({i})"


def _format_scale(scale: int) -> str:
    """`10000` → `"1:10 000"`."""
    return "1:" + f"{scale:,}".replace(",", " ")


def _parse_scale(text: str) -> int | None:
    """Maßstabszahl aus `"1:12 500"`, `"1 : 12.500"` oder `"12500"`; `None`, wenn keine."""
    match = re.fullmatch(r"(?:1:)?(\d+)", re.sub(r"[\s.']", "", text))
    value = int(match.group(1)) if match else 0
    return value if value > 0 else None


def _format_distance(meters: float) -> str:
    """Strecke in der Natur: `2340` → `"2,3 km"`, `850` → `"850 m"`."""
    if meters >= 1000:
        return f"{meters / 1000:.1f} km".replace(".", ",")
    return f"{round(meters, -1):.0f} m"


def _show_designer(layout) -> None:
    designer = iface.openLayoutDesigner(layout)
    if designer is not None:
        window = designer.window()
        window.raise_()
        window.activateWindow()
