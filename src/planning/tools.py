"""Kartenwerkzeuge der Objektplanung."""

import math

from qgis.core import (
    Qgis,
    QgsCoordinateTransform,
    QgsCsException,
    QgsFeature,
    QgsFeatureRequest,
    QgsGeometry,
    QgsPointXY,
    QgsProject,
    QgsRectangle,
)
from qgis.gui import QgsMapTool, QgsRubberBand, QgsVertexMarker
from qgis.PyQt.QtCore import QPoint, QPointF, QRect, QSize, Qt, QTimer
from qgis.PyQt.QtGui import QColor, QCursor, QIcon, QPainter, QPixmap, QPolygonF
from qgis.PyQt.QtWidgets import QMenu, QToolTip

from ..layer.feature_ops import default_origin
from ..logging_utils import get_logger
from ..tools.selection_frame import rotate_cursor
from ..util.coordinates import WGS84, to_mgrs
from .catalog import fmt_m
from .dimension_handles import DimensionHandles
from .geometry import MetricFrame, circle_polygon, split_line
from .label_handles import LabelHandles
from .layers import (
    DIMENSION_ADJUST_FIELD,
    FOOTPRINT_ROLES,
    NOTE_ROLES,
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
)
from .selection_overlay import HANDLE_PX, SelectionOverlay

logger = get_logger(__name__)

_OK_FILL = QColor(76, 175, 80, 90)
_OK_LINE = QColor(27, 94, 32)
_BAD_FILL = QColor(229, 57, 53, 90)
_BAD_LINE = QColor(183, 28, 28)
_HINT_LINE = QColor(66, 66, 66, 160)
_GUIDE_LINE = QColor(233, 30, 99)
# Fangradius für Verteiler / Leitungsenden, Auswahl und Hilfslinien (Pixel)
_SNAP_PX = 12
_ALIGN_PX = 8
# Tooltip-Zusatz, wenn ein Eckpunkt auf einem gesetzten Punkt einrastet
_SNAP_HINT = "\nRastet am Punkt ein · Strg: frei setzen"
_ROTATE_STEP_DEG = 15
_FINE_ROTATE_STEP_DEG = 5
# Mausweg, ab dem ein Klick auf ein Objekt als Ziehen gilt (Pixel)
_DRAG_THRESHOLD_PX = 3
# Greifbereich der Eckpunkte und Drehzone außerhalb der Ecken (Pixel, wie bei den taktischen Zeichen)
_HANDLE_GRAB_PX = HANDLE_PX / 2.0 + 3.0
_ROTATE_ZONE_PX = 22.0
# Pfeiltasten verschieben die Auswahl um so viele Meter (mit Shift: groß)
_NUDGE_M = 0.5
_NUDGE_BIG_M = 5.0
_NUDGE_KEYS = {
    Qt.Key.Key_Left: (-1, 0),
    Qt.Key.Key_Right: (1, 0),
    Qt.Key.Key_Up: (0, 1),
    Qt.Key.Key_Down: (0, -1),
}
# Rundungstoleranz bei Abstandsprüfungen (Meter)
_EPS_M = 0.01
# Trefferreihenfolge: Punkte und Linien zuerst, sonst wären sie auf Zelten nicht greifbar.
# Gebiete zuletzt und nur am Umriss, damit man in ihnen weiter auswählen und Rahmen aufziehen kann.
_PICK_ORDER = (
    ROLE_TEXTS,
    ROLE_POINTS,
    ROLE_GENERATORS,
    ROLE_DISTRIBUTORS,
    ROLE_LIGHTS,
    ROLE_ARROWS,
    ROLE_CABLES,
    ROLE_VEHICLES,
    ROLE_TENTS,
    ROLE_ZONES,
)


def _utmref_at(canvas, point: QgsPointXY) -> str:
    """UTMREF eines Punkts im Canvas-CRS; außerhalb des UTM-Bereichs leer."""
    transform = QgsCoordinateTransform(canvas.mapSettings().destinationCrs(), WGS84, QgsProject.instance())
    try:
        wgs = transform.transform(point)
        return to_mgrs(wgs.y(), wgs.x())
    except (QgsCsException, ValueError):
        return ""


def _meters(value: float) -> str:
    return f"{fmt_m(round(value / 1000, 2))} km" if value >= 1000 else f"{fmt_m(round(value, 1))} m"


def _square_meters(value: float) -> str:
    return f"{fmt_m(round(value / 10000, 2))} ha" if value >= 10000 else f"{fmt_m(round(value))} m²"


def _polygon_type():
    return Qgis.GeometryType.Polygon


def _line_type():
    return Qgis.GeometryType.Line


def _rb_icon(new: str, old: str):
    """Rubber-band-Icontyp: ab QGIS 4.4 Qgis.RubberBandIconType (neue Namen), davor QgsRubberBand.IconType.ICON_*."""
    enum = getattr(Qgis, "RubberBandIconType", None)
    if enum is not None:
        return getattr(enum, new)
    return getattr(QgsRubberBand.IconType, old)


def _band(canvas, geom_type, fill=None, line=None, width=2, dashed=False) -> QgsRubberBand:
    band = QgsRubberBand(canvas, geom_type)
    if fill is not None:
        band.setFillColor(fill)
    if line is not None:
        band.setStrokeColor(line)
    band.setWidth(width)
    if dashed:
        band.setLineStyle(Qt.PenStyle.DashLine)
    return band


def _collect(geoms: list[QgsGeometry]) -> QgsGeometry:
    geoms = [g for g in geoms if g is not None and not g.isEmpty()]
    if not geoms:
        return QgsGeometry()
    return geoms[0] if len(geoms) == 1 else QgsGeometry.collectGeometry(geoms)


def _boundary(geom: QgsGeometry) -> QgsGeometry:
    """Umriss einer Fläche als Linien."""
    polys = geom.asMultiPolygon() if geom.isMultipart() else [geom.asPolygon()]
    return QgsGeometry.fromMultiPolylineXY([ring for poly in polys for ring in poly])


class _PlanningTool(QgsMapTool):
    """Gemeinsame Basis: Rubberbands aufräumen, Tooltip, Esc führt zurück zur Auswahl."""

    def __init__(self, canvas, controller):
        super().__init__(canvas)
        self.canvas = canvas
        self.controller = controller
        self._bands: list[QgsRubberBand] = []
        self._point_marker: QgsVertexMarker | None = None
        self.setCursor(QCursor(Qt.CursorShape.CrossCursor))

    def _new_band(self, *args, **kwargs) -> QgsRubberBand:
        band = _band(self.canvas, *args, **kwargs)
        self._bands.append(band)
        return band

    def _dispose_bands(self):
        for band in self._bands:
            try:
                self.canvas.scene().removeItem(band)
            except RuntimeError:
                pass
        self._bands = []

    def _tooltip(self, event, text: str):
        self._tooltip_at(event.pos(), text)

    def _tooltip_at(self, pos: QPoint, text: str):
        QToolTip.showText(self.canvas.mapToGlobal(pos), text, self.canvas)

    def _pixel_tolerance(self) -> float:
        return _SNAP_PX * self.canvas.mapUnitsPerPixel()

    def _shape_snapped(self, event) -> tuple[QgsPointXY, bool]:
        """Canvas-Koordinate des Cursors – liegt ein gesetzter Punkt im Fangradius, rastet sie dort ein (Strg: frei)."""
        point = QgsPointXY(event.mapPoint())
        target = None
        if not event.modifiers() & Qt.KeyboardModifier.ControlModifier:
            target = self.controller.shape_snap_target(point, self._pixel_tolerance())
        self._show_point_snap(target)
        return (target, True) if target is not None else (point, False)

    def _show_point_snap(self, point: QgsPointXY | None):
        if point is None:
            if self._point_marker is not None:
                self._point_marker.hide()
            return
        if self._point_marker is None:
            self._point_marker = QgsVertexMarker(self.canvas)
            self._point_marker.setIconType(QgsVertexMarker.IconType.ICON_CIRCLE)
            self._point_marker.setColor(QColor(13, 153, 255))
            self._point_marker.setIconSize(16)
            self._point_marker.setPenWidth(2)
        self._point_marker.setCenter(point)
        self._point_marker.show()

    def _pixels_in_m(self, frame: MetricFrame, map_point: QgsPointXY, pixels: float) -> float:
        """Wie viele Meter ``pixels`` Bildschirmpixel an ``map_point`` entsprechen."""
        canvas_frame = MetricFrame(self.canvas.mapSettings().destinationCrs(), map_point)
        offset = QgsPointXY(map_point.x() + pixels * self.canvas.mapUnitsPerPixel(), map_point.y())
        a, b = canvas_frame.point_to_m(map_point), canvas_frame.point_to_m(offset)
        return math.hypot(b.x() - a.x(), b.y() - a.y())

    def deactivate(self):
        self._dispose_bands()
        if self._point_marker is not None:
            try:
                self.canvas.scene().removeItem(self._point_marker)
            except RuntimeError:
                pass
            self._point_marker = None
        QToolTip.hideText()
        super().deactivate()
        self.controller.on_tool_deactivated(self)

    def keyPressEvent(self, event):
        if event.key() == Qt.Key.Key_Escape:
            self.cancel()
            event.accept()
            return
        event.ignore()

    def cancel(self):
        self.controller.back_to_select()


# ----------------------------------------------------------------------
# Zelt / Fahrzeug platzieren (einzeln oder als Raster)
# ----------------------------------------------------------------------


class FootprintTool(_PlanningTool):
    """Zelt oder Fahrzeug (``role``) maßstabsgetreu platzieren, ggf. als Raster.

    Vorschau folgt der Maus (grün = passt, rot = Mindestabstand unterschritten,
    gesetzt wird trotzdem). R / Shift+R dreht um ±15°, Strg+Mausrad um ±5°,
    Rechtsklick um 90°. Hilfslinien richten an Nachbarn aus, Strg gedrückt
    halten schaltet das Einrasten ab. Bei Fahrzeugen markiert eine dicke
    Kante die Front.
    """

    def __init__(self, canvas, controller, role: str):
        super().__init__(canvas, controller)
        self.role = role
        self._body = self._new_band(_polygon_type(), _OK_FILL, _OK_LINE, 2)
        self._guy = self._new_band(_polygon_type(), QColor(0, 0, 0, 0), _HINT_LINE, 1, dashed=True)
        self._front = self._new_band(_line_type(), None, _OK_LINE, 5)
        self._guides = self._new_band(_line_type(), None, _GUIDE_LINE, 1, dashed=True)
        self._last_map_point: QgsPointXY | None = None
        # Nur die Pixelposition merken, nie das Event selbst: Qt löscht das
        # C++-Objekt nach dem Handler, späterer Zugriff stürzt QGIS ab.
        self._last_pos: QPoint | None = None
        self._no_align = False
        self._snapped_center: QgsPointXY | None = None  # Layer-CRS

    def activate(self):
        super().activate()
        self._body.show()
        self._guy.show()

    def canvasMoveEvent(self, event):
        self._last_map_point = QgsPointXY(event.mapPoint())
        self._last_pos = QPoint(event.pos())
        self._no_align = bool(event.modifiers() & Qt.KeyboardModifier.ControlModifier)
        self._update_preview()

    def _update_preview(self):
        layer = self.controller.layers.layer(self.role)
        if layer is None or self._last_map_point is None:
            return
        obj = self.controller.current_footprint(self.role)
        rotation = self.controller.rotation
        center = self.toLayerCoordinates(layer, self._last_map_point)
        frame = MetricFrame(layer.crs(), center)
        center_m = frame.point_to_m(center)
        bodies = self.controller.grid_bodies_m(self.role, center_m)

        guides = []
        if not self._no_align:
            tol = self._pixels_in_m(frame, self._last_map_point, _ALIGN_PX)
            snap = self.controller.align(_collect(bodies), frame, rotation, self.controller.gaps[self.role], tol)
            if snap and (snap.dx or snap.dy):
                center_m = QgsPointXY(center_m.x() + snap.dx, center_m.y() + snap.dy)
                bodies = self.controller.grid_bodies_m(self.role, center_m)
            if snap:
                guides = snap.guides
        self._snapped_center = frame.point_from_m(center_m)

        conflict = next(
            (c for c in (self.controller.footprint_conflict(self.role, b, frame) for b in bodies) if c), None
        )

        self._body.setFillColor(_BAD_FILL if conflict else _OK_FILL)
        self._body.setStrokeColor(_BAD_LINE if conflict else _OK_LINE)
        self._body.setToGeometry(frame.geom_from_m(_collect(bodies)), layer)
        if obj.abspannung > 0:
            self._guy.setToGeometry(frame.geom_from_m(_collect([b.buffer(obj.abspannung, 2) for b in bodies])), layer)
        else:
            self._guy.reset(_polygon_type())
        if self.role == ROLE_VEHICLES:
            fronts = []
            for b in bodies:
                ring = b.asPolygon()[0]
                fronts.append(QgsGeometry.fromPolylineXY([ring[1], ring[2]]))
            self._front.setStrokeColor(_BAD_LINE if conflict else _OK_LINE)
            self._front.setToGeometry(frame.geom_from_m(_collect(fronts)), layer)
        if guides:
            self._guides.setToGeometry(frame.geom_from_m(_collect(guides)), layer)
        else:
            self._guides.reset(_line_type())

        if self._last_pos is not None:
            text = f"{obj.label()} · {fmt_m(rotation)}°"
            if self.controller.grid_rows * self.controller.grid_cols > 1:
                text += f" · Raster {self.controller.grid_rows} × {self.controller.grid_cols}"
            if conflict:
                gap = fmt_m(self.controller.gaps[self.role])
                text += f"\n⚠ Mindestabstand {gap} m unterschritten ({conflict})"
            self._tooltip_at(self._last_pos, text)

    def canvasReleaseEvent(self, event):
        if event.button() == Qt.MouseButton.RightButton:
            self.controller.set_rotation(self.controller.rotation + 90)
            self._update_preview()
            return
        if event.button() != Qt.MouseButton.LeftButton:
            return
        layer = self.controller.layers.layer(self.role)
        if layer is None:
            return
        if self._snapped_center is None:
            self._last_map_point = QgsPointXY(event.mapPoint())
            self._update_preview()
        self.controller.place_footprint(self.role, self._snapped_center)
        self._update_preview()

    def wheelEvent(self, event):
        if event.modifiers() & Qt.KeyboardModifier.ControlModifier:
            step = _FINE_ROTATE_STEP_DEG if event.angleDelta().y() > 0 else -_FINE_ROTATE_STEP_DEG
            self.controller.set_rotation(self.controller.rotation + step)
            self._update_preview()
            event.accept()
            return
        event.ignore()

    def keyPressEvent(self, event):
        if event.key() == Qt.Key.Key_R:
            shift = bool(event.modifiers() & Qt.KeyboardModifier.ShiftModifier)
            self.controller.set_rotation(self.controller.rotation + (-_ROTATE_STEP_DEG if shift else _ROTATE_STEP_DEG))
            self._update_preview()
            event.accept()
            return
        super().keyPressEvent(event)


# ----------------------------------------------------------------------
# Punkt-Objekte: Verteiler, Stromerzeuger, Beleuchtung
# ----------------------------------------------------------------------


class PointTool(_PlanningTool):
    """Verteiler, Stromerzeuger oder Leuchte per Klick setzen.

    Bei Leuchten zeigt ein Kreis den ausgeleuchteten Bereich.
    """

    def __init__(self, canvas, controller, role: str):
        super().__init__(canvas, controller)
        self.role = role
        self._reach = self._new_band(_polygon_type(), QColor(255, 235, 59, 50), QColor(249, 168, 37), 1, dashed=True)

    def canvasMoveEvent(self, event):
        obj = self.controller.current_point_type(self.role)
        layer = self.controller.layers.layer(self.role)
        if obj is None or layer is None:
            return
        text = f"{obj.name} setzen"
        if self.role == ROLE_LIGHTS:
            point = self.toLayerCoordinates(layer, event.mapPoint())
            frame = MetricFrame(layer.crs(), point)
            self._reach.setToGeometry(frame.geom_from_m(circle_polygon(frame.point_to_m(point), obj.radius)), layer)
            text += f" · {fmt_m(obj.leistung_w)} W · Radius {fmt_m(obj.radius)} m"
        elif self.role == ROLE_GENERATORS:
            text += f" · {fmt_m(obj.leistung_kva)} kVA"
        self._tooltip(event, text)

    def canvasReleaseEvent(self, event):
        if event.button() != Qt.MouseButton.LeftButton:
            return
        layer = self.controller.layers.layer(self.role)
        if layer is not None:
            self.controller.place_point(self.role, self.toLayerCoordinates(layer, event.mapPoint()))


class NoteTool(_PlanningTool):
    """Punkt oder Text per Klick setzen.

    Wie beim taktischen Zeichen führt der Klick zurück zur Auswahl: Das neue Objekt ist
    ausgewählt, Beschreibung bzw. Text stehen in den Details zum Schreiben bereit.
    Shift+Klick setzt es und bleibt im Werkzeug für weitere, Esc oder Rechtsklick brechen ab.
    """

    def __init__(self, canvas, controller, role: str):
        super().__init__(canvas, controller)
        self.role = role

    def canvasMoveEvent(self, event):
        obj = self.controller.current_point_type(self.role)
        if obj is not None:
            what = "Text" if self.role == ROLE_TEXTS else "Punkt"
            self._tooltip(event, f"{obj.name}: Klick setzt den {what} · Shift+Klick: mehrere")

    def canvasReleaseEvent(self, event):
        if event.button() == Qt.MouseButton.RightButton:
            self.cancel()
            return
        if event.button() != Qt.MouseButton.LeftButton:
            return
        layer = self.controller.layers.layer(self.role)
        if layer is not None:
            keep = bool(event.modifiers() & Qt.KeyboardModifier.ShiftModifier)
            self.controller.place_note(self.role, self.toLayerCoordinates(layer, event.mapPoint()), keep_tool=keep)


# ----------------------------------------------------------------------
# Taktisches Zeichen setzen (Hotbar-Favoriten, Tasten 1–9)
# ----------------------------------------------------------------------

_MARKER_CURSOR_PX = 44
_DIGIT_KEYS = (
    Qt.Key.Key_1,
    Qt.Key.Key_2,
    Qt.Key.Key_3,
    Qt.Key.Key_4,
    Qt.Key.Key_5,
    Qt.Key.Key_6,
    Qt.Key.Key_7,
    Qt.Key.Key_8,
    Qt.Key.Key_9,
)


def digit_slot(event) -> int | None:
    """Tasten 1–9 (auch Ziffernblock, ohne Strg/Alt) → Platz 0–8 der Zeichen in der Hotbar."""
    if event.modifiers() & (Qt.KeyboardModifier.ControlModifier | Qt.KeyboardModifier.AltModifier):
        return None
    key = event.key()
    return _DIGIT_KEYS.index(key) if key in _DIGIT_KEYS else None


def _marker_cursor(svg_path: str) -> QCursor:
    """Das Zeichen selbst als Mauszeiger; der Hotspot liegt dort, wo das Zeichen am Punkt hängt."""
    size = _MARKER_CURSOR_PX
    icon = QIcon(svg_path)
    drawn = icon.actualSize(QSize(size, size))
    pixmap = QPixmap(size, size)
    pixmap.fill(Qt.GlobalColor.transparent)
    painter = QPainter(pixmap)
    painter.setOpacity(0.85)
    icon.paint(painter, QRect(0, 0, size, size))
    painter.end()
    _origin_x, origin_y = default_origin(svg_path)
    top = (size - drawn.height()) // 2
    hot_y = top if origin_y == 0 else size // 2
    return QCursor(pixmap, size // 2, hot_y)


class MarkerTool(_PlanningTool):
    """Taktisches Zeichen per Klick setzen (Hotbar-Favorit oder Taste 1–9).

    Das Zeichen hängt als Vorschau am Mauszeiger. Ein Klick setzt es und führt
    zurück zur Auswahl – das neue Zeichen ist dann ausgewählt und verschiebbar.
    Shift+Klick setzt es und bleibt im Werkzeug für weitere. Tasten 1–9 wechseln
    das Zeichen, Esc oder Rechtsklick brechen ab.
    """

    def __init__(self, canvas, controller, svg_path: str, label: str):
        super().__init__(canvas, controller)
        self.svg_path = svg_path
        self.label = label
        self.setCursor(_marker_cursor(svg_path))

    def canvasMoveEvent(self, event):
        # Unter das Zeichen am Mauszeiger, damit der Tooltip es nicht verdeckt
        self._tooltip_at(
            QPoint(event.pos()) + QPoint(0, _MARKER_CURSOR_PX // 2), f"{self.label} · Shift+Klick: mehrere"
        )

    def canvasReleaseEvent(self, event):
        if event.button() == Qt.MouseButton.RightButton:
            self.cancel()
            return
        if event.button() != Qt.MouseButton.LeftButton:
            return
        keep = bool(event.modifiers() & Qt.KeyboardModifier.ShiftModifier)
        self.controller.place_marker(self.svg_path, QgsPointXY(event.mapPoint()), keep_tool=keep)

    def keyPressEvent(self, event):
        slot = digit_slot(event)
        if slot is not None:
            self.controller.activate_marker_slot(slot)
            event.accept()
            return
        super().keyPressEvent(event)


# ----------------------------------------------------------------------
# Leitungsroller verlegen
# ----------------------------------------------------------------------


class CableTool(_PlanningTool):
    """Leitung verlegen, beliebig lang: die Strecke wird in Leitungsroller aufgeteilt.

    Klick setzt Stützpunkte (fängt Stromerzeuger, Verteiler, Leuchten und
    Leitungsenden). Ist eine Trommel leer, geht es automatisch mit der
    nächsten weiter – Kupplungspunkte (◆) zeigen, wo eine Trommel endet.
    Rechtsklick / Enter / Doppelklick schließt ab, Rücktaste entfernt den
    letzten Punkt. Der gestrichelte Kreis zeigt, wie weit die letzte
    Trommel noch reicht.
    """

    def __init__(self, canvas, controller):
        super().__init__(canvas, controller)
        self._line = self._new_band(_line_type(), None, QColor(239, 108, 0), 3)
        self._reach = self._new_band(_polygon_type(), QColor(0, 0, 0, 0), _HINT_LINE, 1, dashed=True)
        self._couplings = self._new_band(Qgis.GeometryType.Point, QColor(255, 255, 255), QColor(33, 33, 33), 2)
        self._couplings.setIcon(_rb_icon("DiamondFilled", "ICON_FULL_DIAMOND"))
        self._couplings.setIconSize(11)
        self._snap_marker = QgsVertexMarker(canvas)
        self._snap_marker.setIconType(QgsVertexMarker.IconType.ICON_CIRCLE)
        self._snap_marker.setColor(QColor(13, 153, 255))
        self._snap_marker.setIconSize(14)
        self._snap_marker.setPenWidth(2)
        self._snap_marker.hide()
        self._points: list[QgsPointXY] = []  # Layer-CRS
        self._frame: MetricFrame | None = None
        self._skip_release = False

    def activate(self):
        super().activate()
        reel = self.controller.current_reel()
        if reel:
            self._line.setStrokeColor(QColor(reel.farbe))

    def deactivate(self):
        try:
            self.canvas.scene().removeItem(self._snap_marker)
        except RuntimeError:
            pass
        self._points = []
        super().deactivate()

    def _layer(self):
        return self.controller.layers.cables

    def _snapped(self, map_point) -> tuple[QgsPointXY, bool]:
        """Layer-Koordinate des Cursors, ggf. auf Stromerzeuger/Verteiler/Leitungsende gefangen."""
        layer = self._layer()
        point = self.toLayerCoordinates(layer, map_point)
        target = self.controller.snap_target(map_point, self._pixel_tolerance(), layer.crs())
        if target is not None:
            self._snap_marker.setCenter(self.toMapCoordinates(layer, target))
            self._snap_marker.show()
            return target, True
        self._snap_marker.hide()
        return point, False

    def _length_m(self, points: list[QgsPointXY]) -> float:
        return _chunk_length([self._frame.point_to_m(p) for p in points])

    def canvasMoveEvent(self, event):
        layer = self._layer()
        reel = self.controller.current_reel()
        if layer is None or reel is None:
            return
        cursor, _ = self._snapped(event.mapPoint())
        if not self._points:
            self._tooltip(event, f"{reel.name}: Startpunkt setzen (Stromerzeuger und Verteiler werden gefangen)")
            return

        route = self._points + [cursor]
        route_m = [self._frame.point_to_m(p) for p in route]
        total = _chunk_length(route_m)
        count = reel_count(total, reel.laenge)
        rest = count * reel.laenge - total

        self._line.setToGeometry(QgsGeometry.fromPolylineXY(route), layer)
        self._couplings.reset(Qgis.GeometryType.Point)
        for chunk in split_line(route_m, reel.laenge)[1:]:
            self._couplings.addPoint(self.toMapCoordinates(layer, self._frame.point_from_m(chunk[0])))
        self._reach.setToGeometry(self._frame.geom_from_m(circle_polygon(route_m[-1], rest)), layer)

        text = f"{fmt_m(round(total, 1))} m · {count} × {reel.name}"
        text += f"\nRest auf der letzten Trommel: {fmt_m(round(rest, 1))} m"
        self._tooltip(event, text)

    def canvasReleaseEvent(self, event):
        layer = self._layer()
        reel = self.controller.current_reel()
        if layer is None or reel is None:
            return
        if self._skip_release:
            # Release nach einem Doppelklick, der die Leitung bereits abgeschlossen hat
            self._skip_release = False
            return
        if event.button() == Qt.MouseButton.RightButton:
            self._finish()
            return
        if event.button() != Qt.MouseButton.LeftButton:
            return

        point, _ = self._snapped(event.mapPoint())
        if not self._points:
            self._frame = MetricFrame(layer.crs(), point)
            self._points = [point]
            return
        if self._length_m([self._points[-1], point]) <= _EPS_M:
            return
        self._points.append(point)

    def canvasDoubleClickEvent(self, event):
        self._finish()
        self._skip_release = True

    def keyPressEvent(self, event):
        if event.key() in (Qt.Key.Key_Return, Qt.Key.Key_Enter):
            self._finish()
            event.accept()
            return
        if event.key() == Qt.Key.Key_Backspace and self._points:
            self._points.pop()
            if not self._points:
                self._reset()
            event.accept()
            return
        if event.key() == Qt.Key.Key_Escape and self._points:
            self._reset()
            event.accept()
            return
        super().keyPressEvent(event)

    def _finish(self):
        reel = self.controller.current_reel()
        if len(self._points) >= 2 and reel is not None:
            route_m = [self._frame.point_to_m(p) for p in self._points]
            pieces = [
                ([self._frame.point_from_m(p) for p in chunk], _chunk_length(chunk))
                for chunk in split_line(route_m, reel.laenge)
            ]
            self.controller.place_cables(pieces)
        self._reset()

    def _reset(self):
        self._points = []
        self._frame = None
        for band, typ in (
            (self._line, _line_type()),
            (self._reach, _polygon_type()),
            (self._couplings, Qgis.GeometryType.Point),
        ):
            band.reset(typ)
        self._snap_marker.hide()


def reel_count(total_m: float, reel_m: float) -> int:
    """So viele Trommeln braucht eine Strecke von ``total_m`` Metern (mindestens eine)."""
    return max(1, math.ceil((total_m - _EPS_M) / reel_m))


def _chunk_length(points_m: list[QgsPointXY]) -> float:
    return sum(math.hypot(b.x() - a.x(), b.y() - a.y()) for a, b in zip(points_m, points_m[1:]))


# ----------------------------------------------------------------------
# Frei zeichnen: Gebiete, Pfeile, Fläche für die Kapazitätsprüfung
# ----------------------------------------------------------------------


class _DrawTool(_PlanningTool):
    """Fläche (oder Linienzug) zeichnen: Klick setzt Punkte.

    Rechtsklick / Enter / Doppelklick schließt ab, Rücktaste entfernt den
    letzten Punkt, Esc verwirft die angefangene Form.
    """

    polygon = True
    hint = ""

    def __init__(self, canvas, controller, color: QColor):
        super().__init__(canvas, controller)
        fill = QColor(color)
        fill.setAlpha(50)
        self._band = self._new_band(_polygon_type(), fill, color, 2 if self.polygon else 3)
        self._points: list[QgsPointXY] = []  # Canvas-CRS
        self._skip_release = False

    def deactivate(self):
        self._points = []
        super().deactivate()

    def _commit(self, geom: QgsGeometry):
        raise NotImplementedError

    def _geometry(self, extra: QgsPointXY | None = None) -> QgsGeometry:
        pts = self._points + ([extra] if extra is not None else [])
        if not self.polygon or len(pts) < 3:
            return QgsGeometry.fromPolylineXY(pts)
        return QgsGeometry.fromPolygonXY([pts + [pts[0]]])

    def canvasMoveEvent(self, event):
        cursor, snapped = self._shape_snapped(event)
        if not self._points:
            self._tooltip(event, self.hint + (_SNAP_HINT if snapped else ""))
            return
        geom = self._geometry(cursor)
        self._band.setToGeometry(geom, None)
        self._tooltip(event, self._measure_text(cursor) + (_SNAP_HINT if snapped else ""))

    def _measure_text(self, cursor: QgsPointXY) -> str:
        """Segment bis zum Mauszeiger, dazu Gesamtlänge (Linie) bzw. Umfang und Fläche – in echten Metern."""
        crs = self.canvas.mapSettings().destinationCrs()
        frame = MetricFrame(crs, self._points[0])
        pts = [frame.point_to_m(p) for p in self._points + [cursor]]
        segments = [math.hypot(b.x() - a.x(), b.y() - a.y()) for a, b in zip(pts, pts[1:])]
        lines = [f"Segment: {_meters(segments[-1])}"]
        if not self.polygon:
            if len(segments) > 1:
                lines.append(f"Gesamt: {_meters(sum(segments))}")
        elif len(pts) >= 3:
            closing = math.hypot(pts[0].x() - pts[-1].x(), pts[0].y() - pts[-1].y())
            lines.append(f"Umfang: {_meters(sum(segments) + closing)}")
            area = QgsGeometry.fromPolygonXY([pts + [pts[0]]]).area()
            lines.append(f"Fläche: {_square_meters(area)}")
        return "\n".join(lines)

    def canvasReleaseEvent(self, event):
        if self._skip_release:
            self._skip_release = False
            return
        if event.button() == Qt.MouseButton.RightButton:
            self._finish()
            return
        if event.button() == Qt.MouseButton.LeftButton:
            self._points.append(self._shape_snapped(event)[0])

    def canvasDoubleClickEvent(self, event):
        self._finish()
        self._skip_release = True

    def keyPressEvent(self, event):
        if event.key() in (Qt.Key.Key_Return, Qt.Key.Key_Enter):
            self._finish()
            event.accept()
            return
        if event.key() == Qt.Key.Key_Backspace and self._points:
            self._points.pop()
            self._band.setToGeometry(self._geometry(), None)
            event.accept()
            return
        if event.key() == Qt.Key.Key_Escape and self._points:
            self._points = []
            self._band.reset(_polygon_type())
            self._show_point_snap(None)
            event.accept()
            return
        super().keyPressEvent(event)

    def _finish(self):
        # Doppelklick erzeugt zuvor schon einen Release → doppelte Punkte entfernen
        pts = []
        for p in self._points:
            if not pts or p.distance(pts[-1]) > self.canvas.mapUnitsPerPixel():
                pts.append(p)
        self._points = []
        self._band.reset(_polygon_type())
        self._show_point_snap(None)
        if len(pts) < (3 if self.polygon else 2):
            return
        if self.polygon:
            geom = QgsGeometry.fromPolygonXY([pts + [pts[0]]]).makeValid()
        else:
            geom = QgsGeometry.fromPolylineXY(pts)
        self._commit(geom)


class AreaTool(_DrawTool):
    """Fläche zeichnen und prüfen, wie viele Zelte bzw. Fahrzeuge hineinpassen."""

    hint = "Fläche zeichnen: Eckpunkte anklicken, Rechtsklick schließt ab"

    def __init__(self, canvas, controller):
        super().__init__(canvas, controller, QColor(13, 153, 255))

    def _commit(self, geom: QgsGeometry):
        self.controller.evaluate_area(geom, self.canvas.mapSettings().destinationCrs())


class ZoneTool(_DrawTool):
    """Gebiet (z.B. Einsatzabschnitt, Gefahrenbereich) als Fläche zeichnen; der Typ bestimmt die Farbe."""

    def __init__(self, canvas, controller):
        obj = controller.current_point_type(ROLE_ZONES)
        super().__init__(canvas, controller, QColor(obj.farbe))
        if not obj.gefuellt:
            # Typ ohne Füllung: schon beim Zeichnen nur der Rand
            self._band.setFillColor(QColor(0, 0, 0, 0))
        self.hint = f"{obj.name}: Eckpunkte anklicken · Rechtsklick / Doppelklick schließt ab"

    def _commit(self, geom: QgsGeometry):
        self.controller.place_shape(ROLE_ZONES, geom, self.canvas.mapSettings().destinationCrs())


class ArrowTool(_DrawTool):
    """Linie bzw. Pfeil zeichnen: Start anklicken, beliebig viele Knickpunkte, eine Spitze sitzt am letzten Punkt."""

    polygon = False

    def __init__(self, canvas, controller):
        obj = controller.current_point_type(ROLE_ARROWS)
        super().__init__(canvas, controller, QColor(obj.farbe))
        end = "setzt die Spitze" if controller.arrow_heads else "beendet die Linie"
        self.hint = f"{obj.name}: Start anklicken, dann Verlauf · Rechtsklick / Doppelklick {end}"

    def _commit(self, geom: QgsGeometry):
        self.controller.place_shape(ROLE_ARROWS, geom, self.canvas.mapSettings().destinationCrs())


# ----------------------------------------------------------------------
# Punkte eines Gebiets / Pfeils bearbeiten
# ----------------------------------------------------------------------


class VertexTool(_PlanningTool):
    """In ein Gebiet oder einen Pfeil „hineingehen“ und die Form an ihren Punkten bearbeiten.

    Eckpunkte (□) ziehen verschiebt sie, die kleinen Punkte (○) auf den
    Kantenmitten ziehen fügt dort einen neuen Eckpunkt ein – so wird ein
    Gebiet ergänzt. Rechtsklick auf einen Eckpunkt oder Entf löscht ihn.
    Jede Änderung wird sofort gespeichert. Klick daneben, Enter oder Esc
    führt zurück zur Auswahl.
    """

    def __init__(self, canvas, controller, role: str, fid: int):
        super().__init__(canvas, controller)
        self.role = role
        self.fid = fid
        self.polygon = role == ROLE_ZONES
        self._min_points = 3 if self.polygon else 2
        blue = QColor(13, 153, 255)
        white = QColor(255, 255, 255)
        self._shape = self._new_band(_polygon_type() if self.polygon else _line_type(), QColor(13, 153, 255, 35), blue)
        self._mids = self._new_band(Qgis.GeometryType.Point, white, blue, 2)
        self._mids.setIcon(_rb_icon("Circle", "ICON_CIRCLE"))
        self._mids.setIconSize(8)
        self._corners = self._new_band(Qgis.GeometryType.Point, white, blue, 2)
        self._corners.setIcon(_rb_icon("BoxFilled", "ICON_FULL_BOX"))
        self._corners.setIconSize(10)
        self._current = self._new_band(Qgis.GeometryType.Point, blue, blue, 2)
        self._current.setIcon(_rb_icon("BoxFilled", "ICON_FULL_BOX"))
        self._current.setIconSize(12)
        self._points: list[QgsPointXY] = []  # Canvas-CRS, Fläche ohne den schließenden Punkt
        self._active: int | None = None  # zuletzt angefasster Eckpunkt (Entf löscht ihn)
        self._drag: int | None = None
        self._moved = False
        # Beschriftung verschieben, skalieren, drehen – auch während der Punktbearbeitung; ebenso die Maße
        self.labels: LabelHandles | None = None
        self.dims: DimensionHandles | None = None
        # Punktzahl beim Laden: ändert sie sich, sind die Segmente neu nummeriert
        self._loaded_count = 0

    # -- Lebenszyklus --------------------------------------------------------

    def activate(self):
        super().activate()
        self.setCursor(QCursor(Qt.CursorShape.ArrowCursor))
        self.labels = LabelHandles(self.canvas, self.controller)
        self.dims = DimensionHandles(self.canvas, self.controller)
        self.controller.layers.changed.connect(self._reload)
        self.canvas.mapCanvasRefreshed.connect(self._refresh_handles)
        self._reload()

    def deactivate(self):
        for signal, slot in (
            (self.controller.layers.changed, self._reload),
            (self.canvas.mapCanvasRefreshed, self._refresh_handles),
        ):
            try:
                signal.disconnect(slot)
            except (TypeError, RuntimeError):
                pass
        for handles in (self.labels, self.dims):
            if handles is not None:
                handles.dispose()
        self.labels = self.dims = None
        super().deactivate()

    def _refresh_handles(self):
        for handles in (self.labels, self.dims):
            if handles is not None:
                handles.refresh()

    def _layer(self):
        return self.controller.layers.layer(self.role)

    def _reload(self):
        """Punkte aus dem Layer lesen (auch nach Rückgängig); ist die Form weg, zurück zur Auswahl."""
        if self._drag is not None:
            return
        layer = self._layer()
        feat = layer.getFeature(self.fid) if layer is not None else None
        if feat is None or not feat.isValid() or not feat.hasGeometry():
            self._points = []
            self._redraw()
            self.controller.back_to_select()
            return
        geom = QgsGeometry(feat.geometry())
        geom.transform(
            QgsCoordinateTransform(layer.crs(), self.canvas.mapSettings().destinationCrs(), QgsProject.instance())
        )
        if self.polygon:
            polys = geom.asMultiPolygon() if geom.isMultipart() else [geom.asPolygon()]
            ring = polys[0][0] if polys and polys[0] else []
            self._points = [QgsPointXY(p) for p in ring[:-1]]
        else:
            parts = geom.asMultiPolyline() if geom.isMultipart() else [geom.asPolyline()]
            self._points = [QgsPointXY(p) for p in (parts[0] if parts else [])]
        if self._active is not None and self._active >= len(self._points):
            self._active = None
        self._loaded_count = len(self._points)
        self._redraw()
        self._refresh_handles()

    # -- Darstellung ---------------------------------------------------------

    def _geometry(self) -> QgsGeometry:
        if self.polygon and len(self._points) >= 3:
            return QgsGeometry.fromPolygonXY([self._points + [self._points[0]]])
        return QgsGeometry.fromPolylineXY(self._points)

    def _edges(self) -> list[tuple[int, QgsPointXY]]:
        """Kantenmitten mit dem Index, an dem ein dort eingefügter Punkt landet."""
        pts = self._points
        pairs = list(zip(pts, pts[1:]))
        if self.polygon and len(pts) >= 3:
            pairs.append((pts[-1], pts[0]))
        return [(i + 1, QgsPointXY((a.x() + b.x()) / 2.0, (a.y() + b.y()) / 2.0)) for i, (a, b) in enumerate(pairs)]

    def _redraw(self):
        self._shape.setToGeometry(self._geometry(), None)
        for band in (self._mids, self._corners, self._current):
            band.reset(Qgis.GeometryType.Point)
        # Beim Ziehen stören die Kantenmitten nur
        if self._drag is None:
            for _index, mid in self._edges():
                self._mids.addPoint(mid)
        for i, p in enumerate(self._points):
            (self._current if i == self._active else self._corners).addPoint(p)

    # -- Treffer -------------------------------------------------------------

    def _px(self, point: QgsPointXY) -> QPointF:
        p = self.canvas.getCoordinateTransform().transform(point)
        return QPointF(p.x(), p.y())

    def _nearest(self, pos: QPoint, points: list[QgsPointXY]) -> int | None:
        best, best_d = None, _SNAP_PX
        for i, p in enumerate(points):
            px = self._px(p)
            d = math.hypot(px.x() - pos.x(), px.y() - pos.y())
            if d <= best_d:
                best, best_d = i, d
        return best

    def _hit(self, pos: QPoint) -> tuple[str, int] | None:
        """``("corner", Index)`` oder ``("mid", Einfüge-Index)``."""
        corner = self._nearest(pos, self._points)
        if corner is not None:
            return "corner", corner
        edges = self._edges()
        mid = self._nearest(pos, [m for _i, m in edges])
        if mid is not None:
            return "mid", edges[mid][0]
        return None

    # -- Bearbeiten ----------------------------------------------------------

    def _commit(self):
        layer = self._layer()
        if layer is None or len(self._points) < self._min_points:
            return
        geom = self._geometry()
        geom.transform(
            QgsCoordinateTransform(self.canvas.mapSettings().destinationCrs(), layer.crs(), QgsProject.instance())
        )
        # Punkt eingefügt oder gelöscht: die Segmente sind neu nummeriert, angepasste Maße passen nicht mehr
        attrs = None
        if len(self._points) != self._loaded_count and layer.fields().indexFromName(DIMENSION_ADJUST_FIELD) >= 0:
            attrs = {self.fid: {DIMENSION_ADJUST_FIELD: None}}
        self._loaded_count = len(self._points)
        self.controller.layers.change_features(self.role, {self.fid: geom}, attrs)

    def _remove(self, index: int):
        if len(self._points) <= self._min_points:
            kind = "Ein Gebiet braucht mindestens drei" if self.polygon else "Eine Linie braucht mindestens zwei"
            self._tooltip_at(self.canvas.mapFromGlobal(QCursor.pos()), f"{kind} Punkte")
            return
        del self._points[index]
        self._active = None
        self._commit()
        self._redraw()

    def canvasPressEvent(self, event):
        if event.button() != Qt.MouseButton.LeftButton:
            return
        hit = self._hit(QPoint(event.pos()))
        if hit is None:
            if self.dims is not None and self.dims.press(event):
                return
            if self.labels is not None and self.labels.press(event):
                return
            # Kein Punkt getroffen: das Auswahlwerkzeug übernimmt den Klick – anderes Objekt
            # wählen, abwählen oder im Gebiet ziehen, um es als Ganzes zu verschieben
            self._hand_over(event)
            return
        kind, index = hit
        if kind == "mid":
            self._points.insert(index, QgsPointXY(event.mapPoint()))
        self._drag = self._active = index
        # Ein eingefügter Punkt zählt auch ohne Mausweg als Änderung
        self._moved = kind == "mid"
        self._redraw()

    def canvasMoveEvent(self, event):
        if self.dims is not None and self.dims.move(event):
            return
        if self.labels is not None and self.labels.move(event):
            return
        if self._drag is not None:
            point, snapped = self._shape_snapped(event)
            self._points[self._drag] = point
            self._moved = True
            self.setCursor(QCursor(Qt.CursorShape.ClosedHandCursor))
            self._redraw()
            # Wohin der Punkt gerade fällt, als UTMREF
            self._tooltip(event, _utmref_at(self.canvas, point) + (_SNAP_HINT if snapped else ""))
            return
        hit = self._hit(QPoint(event.pos()))
        dim_hit = self.dims.hit(QPointF(event.pos())) if hit is None and self.dims is not None else None
        label_hit = self.labels.hit(QPointF(event.pos())) if hit is None and self.labels is not None else None
        if dim_hit is not None:
            self.setCursor(self.dims.cursor_for(dim_hit[1]))
            QToolTip.hideText()
        elif label_hit is not None:
            self.setCursor(self.labels.cursor_for(label_hit))
            QToolTip.hideText()
        elif hit is None:
            self.setCursor(QCursor(Qt.CursorShape.ArrowCursor))
            QToolTip.hideText()
        elif hit[0] == "corner":
            self.setCursor(QCursor(Qt.CursorShape.SizeAllCursor))
            self._tooltip(event, "Ziehen verschiebt · Rechtsklick / Entf löscht den Punkt")
        else:
            self.setCursor(QCursor(Qt.CursorShape.CrossCursor))
            self._tooltip(event, "Ziehen fügt hier einen Punkt ein")

    def canvasReleaseEvent(self, event):
        if event.button() == Qt.MouseButton.LeftButton:
            if self.dims is not None and self.dims.release(event):
                return
            if self.labels is not None and self.labels.release(event):
                return
        if event.button() == Qt.MouseButton.RightButton:
            hit = self._hit(QPoint(event.pos()))
            if hit is not None and hit[0] == "corner":
                self._remove(hit[1])
            else:
                # Daneben: das Rechtsklick-Menü der Auswahl (Duplizieren, Löschen …)
                self._hand_over(event, release=True)
            return
        if event.button() != Qt.MouseButton.LeftButton:
            return
        if self._drag is not None:
            self._drag = None
            self._show_point_snap(None)
            self.setCursor(QCursor(Qt.CursorShape.ArrowCursor))
            if self._moved:
                self._commit()
            self._redraw()

    def canvasDoubleClickEvent(self, event):
        # Doppelklick auf die Beschriftung: ihren Text in den Details bearbeiten
        if self.controller.label_at(QgsPointXY(event.mapPoint())) is not None:
            self.controller.focus_label()

    def _hand_over(self, event, release: bool = False):
        """Zurück zum Auswahlwerkzeug und ihm das Mausereignis weiterreichen."""
        self.controller.back_to_select()
        tool = self.canvas.mapTool()
        if tool is self or tool is None:
            return
        if release:
            tool.canvasReleaseEvent(event)
        else:
            tool.canvasPressEvent(event)

    def cancel(self):
        """Esc / Enter beendet die Bearbeitung und wählt ab – ausgewählt sind Gebiet und Linie immer in Bearbeitung."""
        self.controller.back_to_select()
        self.controller.clear_selection()

    def keyPressEvent(self, event):
        key = event.key()
        ctrl = bool(event.modifiers() & Qt.KeyboardModifier.ControlModifier)
        if key == Qt.Key.Key_Escape and self.dims is not None and self.dims.clear_active():
            event.accept()
            return
        if key in (Qt.Key.Key_Delete, Qt.Key.Key_Backspace):
            # Ausgewähltes Maß: nur dieses ausblenden
            if self.dims is not None and self.dims.hide_active():
                event.accept()
                return
            if self._drag is None:
                # Ohne angefassten Punkt löscht Entf das ganze Gebiet bzw. den Pfeil
                if self._active is not None:
                    self._remove(self._active)
                else:
                    self.controller.delete_selection()
            event.accept()
            return
        if key == Qt.Key.Key_D and not ctrl and self._drag is None:
            self.controller.duplicate_selection()
            event.accept()
            return
        if key in _NUDGE_KEYS and not ctrl and self._drag is None:
            # Wie im Auswahlwerkzeug: Pfeiltasten verschieben das ganze Gebiet bzw. die Linie
            step = _NUDGE_BIG_M if event.modifiers() & Qt.KeyboardModifier.ShiftModifier else _NUDGE_M
            dx, dy = _NUDGE_KEYS[key]
            self.controller.nudge_selection(dx * step, dy * step)
            event.accept()
            return
        if key in (Qt.Key.Key_Return, Qt.Key.Key_Enter):
            self.cancel()
            event.accept()
            return
        super().keyPressEvent(event)


# ----------------------------------------------------------------------
# Auswählen und bearbeiten wie in Figma
# ----------------------------------------------------------------------


class SelectTool(_PlanningTool):
    """Objekte auswählen und bearbeiten, wie die taktischen Zeichen (Figma-Stil).

    Klick wählt aus, Shift+Klick ergänzt/entfernt, Ziehen auf freier Fläche
    zieht einen Auswahlrahmen auf. Die Auswahl bekommt einen blauen Rahmen
    mit Eckpunkten: Ziehen im Rahmen verschiebt (Hilfslinien richten aus,
    Strg schaltet das ab, Alt+Ziehen zieht eine Kopie heraus), Ziehen an
    oder knapp außerhalb einer Ecke dreht (Shift rastet in 15°-Schritten).
    Pfeiltasten schieben um 0,5 m (Shift: 5 m), Entf löscht, R dreht,
    D dupliziert, Enter / Doppelklick bearbeitet die Bezeichnung,
    Rechtsklick öffnet ein Kontextmenü, Esc hebt die Auswahl auf.
    Ein Rechtsklick auf freie Fläche öffnet den Zeichen-Picker: Das gewählte
    taktische Zeichen landet genau an dieser Stelle. Tasten 1–9 nehmen das
    n-te Zeichen der Hotbar in die Hand (``MarkerTool``).

    Derselbe Cursor bedient auch die taktischen Zeichen: Ein Klick auf ein
    einzelnes Zeichen reicht die Geste an das MoveTool weiter (Rahmen mit
    Eckpunkten zum Skalieren und Drehen). In einer Mehrfachauswahl –
    Auswahlrahmen oder Shift+Klick – laufen Zeichen unter ``ROLE_MARKERS``
    mit und lassen sich gemeinsam mit den Objekten verschieben und löschen.
    """

    def __init__(self, canvas, controller):
        super().__init__(canvas, controller)
        self.setCursor(QCursor(Qt.CursorShape.ArrowCursor))
        self.overlay: SelectionOverlay | None = None
        self.labels: LabelHandles | None = None
        self.dims: DimensionHandles | None = None
        self._gesture: str | None = None  # move | rotate | marquee | label | dimension
        self._started = False
        self._alt = False
        self._press_pos: QPoint | None = None
        self._press_map: QgsPointXY | None = None
        self._frame: MetricFrame | None = None  # metrisches System der laufenden Geste
        self._items: list[tuple[str, int, QgsGeometry]] = []  # Auswahl, metrisch
        self._frame_m: list[QgsPointXY] = []  # Rahmenecken, metrisch
        self._pivot_m: QgsPointXY | None = None
        self._pivot_px: QPointF | None = None
        self._base_rotation: float | None = None
        self._result: dict[str, dict[int, QgsGeometry]] = {}
        self._rotation_delta = 0.0
        # MoveTool, an das die laufende Geste auf einem taktischen Zeichen weitergereicht wird
        self._marker_gesture = None

    # -- Lebenszyklus --------------------------------------------------------

    def activate(self):
        super().activate()
        self.overlay = SelectionOverlay(self.canvas)
        self.labels = LabelHandles(self.canvas, self.controller)
        self.dims = DimensionHandles(self.canvas, self.controller)
        self.controller.layers.selection_changed.connect(self._refresh_overlay)
        self.controller.layers.changed.connect(self._refresh_overlay)
        self.canvas.extentsChanged.connect(self._on_extent_changed)
        self.canvas.mapCanvasRefreshed.connect(self._on_canvas_refreshed)
        self._refresh_overlay()

    def deactivate(self):
        for signal, slot in (
            (self.controller.layers.selection_changed, self._refresh_overlay),
            (self.controller.layers.changed, self._refresh_overlay),
            (self.canvas.extentsChanged, self._on_extent_changed),
            (self.canvas.mapCanvasRefreshed, self._on_canvas_refreshed),
        ):
            try:
                signal.disconnect(slot)
            except (TypeError, RuntimeError):
                pass
        self._marker_gesture = None
        self.controller.release_markers()
        if self.overlay is not None:
            self.overlay.dispose()
            self.overlay = None
        for handles in (self.labels, self.dims):
            if handles is not None:
                handles.dispose()
        self.labels = self.dims = None
        super().deactivate()

    def _refresh_overlay(self):
        if self.overlay is None or (self._started and self._gesture in ("move", "rotate")):
            return
        geoms, frame, badge = self.controller.selection_overlay()
        self.overlay.selected = geoms
        self.overlay.frame = frame
        self.overlay.badge = badge
        # Mit Zeichen in der Auswahl wird nur verschoben – ohne Eckpunkte kein Drehen.
        # Ein einzelnes Gebiet bzw. eine Linie wird über seine Punkte bearbeitet, nicht gedreht.
        # Punkte und Texte drehen nicht – ihr Rahmen ist der Umriss von Punkt und Beschriftung
        ids = self.controller.selection_ids()
        single_shape = self.controller.editable_shape() is not None
        notes_only = bool(ids) and all(role in NOTE_ROLES for role in ids)
        self.overlay.show_handles = ROLE_MARKERS not in ids and not single_shape and not notes_only
        self.overlay.ghosts = []
        self.overlay.guides = []
        if self.dims is not None:
            self.dims.refresh()
        if self.labels is not None:
            self.labels.refresh()
            # Ein einzelner Text: sein Rahmen ist der der Beschriftung (mit Anfassern, mitgedreht)
            if list(ids) == [ROLE_TEXTS] and self.controller.label_target() is not None:
                self.overlay.selected = []
                self.overlay.frame = None
        self.overlay.refresh()

    def _on_extent_changed(self):
        # Zeichen mit fester Bildschirmgröße: ihr Umriss in Karteneinheiten ändert sich beim Zoomen
        if self.controller.marker_sel:
            self._refresh_overlay()

    def _on_canvas_refreshed(self):
        # Rahmen von Texten und Punkten folgt ihrer Beschriftung – deren Lage steht erst nach dem Zeichnen fest
        if any(role in NOTE_ROLES for role in self.controller.selection_ids()):
            self._refresh_overlay()
        else:
            for handles in (self.labels, self.dims):
                if handles is not None:
                    handles.refresh()

    # -- Taktische Zeichen ----------------------------------------------------

    def _markers(self):
        """MoveTool der taktischen Zeichen (None, wenn die Toolbox aus ist); sein Cursor gilt hier mit."""
        tool = self.controller.marker_tool()
        if tool is not None and tool.cursor_proxy != self._proxy_cursor:
            tool.cursor_proxy = self._proxy_cursor
        return tool

    def _proxy_cursor(self, cursor):
        try:
            self.setCursor(QCursor(cursor))
        except RuntimeError:
            pass

    def _delegate_press(self, tool, event):
        """Geste auf einem einzelnen Zeichen: Verschieben, Skalieren und Drehen übernimmt das MoveTool."""
        self._gesture = "marker"
        self._marker_gesture = tool
        if self.overlay.hovers:
            self.overlay.hovers = []
            self.overlay.refresh()
        tool.canvasPressEvent(event)
        self.controller.marker_clicked()

    # -- Treffer -------------------------------------------------------------

    def _find(self, map_point: QgsPointXY):
        markers = self._markers()
        if markers is not None:
            feat = markers.marker_at(map_point)
            if feat is not None:
                return ROLE_MARKERS, feat
        # Texte (und Beschreibungen der Punkte) greift man an ihrer Beschriftung, nicht nur am Ankerpunkt
        hit = self.controller.label_at(map_point)
        if hit is not None:
            return hit
        tol = self._pixel_tolerance()
        rect = QgsRectangle(map_point.x() - tol, map_point.y() - tol, map_point.x() + tol, map_point.y() + tol)
        for role in _PICK_ORDER:
            layer = self.controller.layers.layer(role)
            if layer is None:
                continue
            layer_rect = self.toLayerCoordinates(layer, rect)
            layer_tol = max(layer_rect.width(), layer_rect.height()) / 2.0
            probe = QgsGeometry.fromPointXY(self.toLayerCoordinates(layer, map_point))
            best, best_d = None, None
            for feat in layer.getFeatures(QgsFeatureRequest().setFilterRect(layer_rect)):
                geom = feat.geometry()
                if role in FOOTPRINT_ROLES:
                    if not geom.contains(probe):
                        continue
                    d = 0.0
                else:
                    # Der Rechteckfilter prüft nur die Bounding-Box – schräge Linien genau nachmessen
                    d = (_boundary(geom) if role == ROLE_ZONES else geom).distance(probe)
                    if d > layer_tol:
                        continue
                if best_d is None or d < best_d:
                    best, best_d = feat, d
            if best is not None:
                return role, best
        return None

    def _in_rect(self, rect: QgsRectangle) -> list[tuple[str, QgsFeature]]:
        hits = []
        self._markers()
        for role in (ROLE_MARKERS, *_PICK_ORDER):
            layer = self.controller.layer(role)
            if layer is None:
                continue
            layer_rect = self.toLayerCoordinates(layer, rect)
            layer_box = QgsGeometry.fromRect(layer_rect)
            for feat in layer.getFeatures(QgsFeatureRequest().setFilterRect(layer_rect)):
                geom = feat.geometry()
                # Ein Gebiet zählt erst, wenn der Rahmen seinen Umriss erfasst – nicht schon, wenn er darin liegt
                if (_boundary(geom) if role == ROLE_ZONES else geom).intersects(layer_box):
                    hits.append((role, feat))
        return hits

    def _display_geom(self, role: str, feat: QgsFeature) -> QgsGeometry:
        """Umriss für Hover/Erfassen im Canvas-CRS (bei Zeichen der Rahmen ihres Symbols)."""
        if role == ROLE_MARKERS:
            return self.controller.marker_outline(feat)
        if role in NOTE_ROLES:
            return self.controller.note_outline(role, feat)
        return self._to_canvas(role, feat.geometry())

    def _frame_hit(self, pos: QPointF) -> str | None:
        """``rotate`` an/knapp außerhalb einer Ecke, ``move`` im Rahmen, sonst None."""
        corners = self.overlay.frame_px() if self.overlay else None
        if not corners:
            return None
        handles = self.overlay.frame_has_handles()
        if handles:
            for c in corners:
                if max(abs(pos.x() - c.x()), abs(pos.y() - c.y())) <= _HANDLE_GRAB_PX:
                    return "rotate"
        if QPolygonF(corners).containsPoint(pos, Qt.FillRule.OddEvenFill):
            return "move"
        if handles:
            for c in corners:
                if math.dist((pos.x(), pos.y()), (c.x(), c.y())) <= _ROTATE_ZONE_PX:
                    return "rotate"
        return None

    def _to_canvas(self, role: str, geom: QgsGeometry) -> QgsGeometry:
        layer = self.controller.layers.layer(role)
        g = QgsGeometry(geom)
        g.transform(
            QgsCoordinateTransform(layer.crs(), self.canvas.mapSettings().destinationCrs(), QgsProject.instance())
        )
        return g

    # -- Gesten --------------------------------------------------------------

    def _prepare(self):
        """Auswahl und Rahmen für Verschieben/Drehen metrisch vormerken."""
        canvas_crs = self.canvas.mapSettings().destinationCrs()
        self._frame = MetricFrame(canvas_crs, self._press_map)
        self._items = []
        selected = self.controller.selection()
        for role, feat in selected:
            if feat.hasGeometry():
                layer = self.controller.layer(role)
                self._items.append((role, feat.id(), self._frame.geom_to_m_from(feat.geometry(), layer.crs())))
        # Einzelnes oder gleich gedrehte Zelte/Fahrzeuge: Shift rastet absolut, Ausrichten nach deren Drehung
        self._base_rotation = self.controller.common_rotation(selected)
        _geoms, corners, _badge = self.controller.selection_overlay()
        self._frame_m = [self._frame.point_to_m(c) for c in corners] if corners else []
        if self._frame_m:
            cx = sum(p.x() for p in self._frame_m) / len(self._frame_m)
            cy = sum(p.y() for p in self._frame_m) / len(self._frame_m)
            self._pivot_m = QgsPointXY(cx, cy)
            self._pivot_px = self.overlay.to_px(self._frame.point_from_m(self._pivot_m))
        self._result = {}
        self._rotation_delta = 0.0

    def canvasPressEvent(self, event):
        if event.button() != Qt.MouseButton.LeftButton or self.overlay is None:
            return
        self._press_pos = QPoint(event.pos())
        self._press_map = QgsPointXY(event.mapPoint())
        self._started = False
        mods = event.modifiers()
        shift = bool(mods & Qt.KeyboardModifier.ShiftModifier)
        self._alt = bool(mods & Qt.KeyboardModifier.AltModifier)

        # Rahmen des einzeln ausgewählten Zeichens: Verschieben, Skalieren, Drehen
        markers = self._markers()
        if markers is not None and not shift and markers.frame_hit(QPointF(event.pos())) is not None:
            self._delegate_press(markers, event)
            return
        # Maße des einzeln ausgewählten Objekts: Auswählen, Verschieben, Skalieren
        if not shift and self.dims is not None and self.dims.press(event):
            self._gesture = "dimension"
            return
        # Beschriftung des einzeln ausgewählten Objekts: Verschieben, Skalieren, Drehen
        if not shift and self.labels is not None and self.labels.press(event):
            self._gesture = "label"
            return

        frame_hit = None if shift else self._frame_hit(QPointF(event.pos()))
        if frame_hit == "rotate":
            self._gesture = "rotate"
            self._prepare()
            return
        hit = self._find(self._press_map)
        if hit is None:
            self._gesture = "move" if frame_hit == "move" else "marquee"
            if self._gesture == "move":
                self._prepare()
            return
        role, feat = hit
        if shift:
            self.controller.select([(role, feat.id())], "toggle")
            self._gesture = None
            return
        selected = feat.id() in self.controller.selection_ids().get(role, set())
        if role == ROLE_MARKERS and not selected:
            # Einzelnes Zeichen: die bisherige Auswahl geht, das MoveTool wählt aus und zieht
            self.controller.clear_selection(keep_single_marker=True)
            self._delegate_press(markers, event)
            return
        if not selected:
            self.controller.select([(role, feat.id())])
        self._gesture = "move"
        self._prepare()

    def _past_threshold(self, pos: QPoint) -> bool:
        if self._press_pos is None:
            return False
        return max(abs(pos.x() - self._press_pos.x()), abs(pos.y() - self._press_pos.y())) >= _DRAG_THRESHOLD_PX

    def canvasMoveEvent(self, event):
        if self.overlay is None:
            return
        if self._gesture == "marker":
            tool = self._marker_gesture
            moving = getattr(tool, "moving_feature", None)
            if self._alt and moving is not None and self._past_threshold(QPoint(event.pos())):
                # Alt+Ziehen: eine Kopie bleibt an der alten Stelle liegen, das Zeichen wird weggezogen
                self._alt = False
                self.controller.plugin.duplicate_markers([moving.id()])
            tool.canvasMoveEvent(event)
            return
        if self._gesture == "label":
            self.labels.move(event)
            return
        if self._gesture == "dimension":
            self.dims.move(event)
            return
        pos = QPoint(event.pos())
        map_point = QgsPointXY(event.mapPoint())
        mods = event.modifiers()
        if self._gesture and (self._started or self._past_threshold(pos)):
            if not self._started:
                self._started = True
                self.overlay.hovers = []
                if self._gesture == "move" and self._alt:
                    # Alt+Ziehen: Kopie liegt deckungsgleich, gezogen wird die Kopie
                    self.controller.duplicate_selection(offset=False)
                    self._prepare()
            if self._gesture == "move":
                self.setCursor(QCursor(Qt.CursorShape.ClosedHandCursor))
                self._update_move(map_point, bool(mods & Qt.KeyboardModifier.ControlModifier))
            elif self._gesture == "rotate":
                self._update_rotate(QPointF(pos), bool(mods & Qt.KeyboardModifier.ShiftModifier))
            else:
                # Wie in Figma: schon beim Aufziehen markieren, was der Rahmen erfasst
                self.overlay.frame = None  # Badge hängt solange am Auswahlrechteck
                self.overlay.marquee = (self._press_map, map_point)
                hits = self._in_rect(QgsRectangle(self._press_map, map_point))
                self.overlay.hovers = [self._display_geom(role, feat) for role, feat in hits]
                self.overlay.badge = f"{len(hits)} erfasst" if hits else ""
                self.overlay.refresh()
            return
        if event.buttons() != Qt.MouseButton.NoButton:
            return

        # Hover über dem Rahmen des einzeln ausgewählten Zeichens: dessen Cursor (Skalieren, Drehen, Greifen)
        markers = self._markers()
        marker_hit = markers.frame_hit(QPointF(pos)) if markers is not None else None
        if marker_hit is not None:
            self.setCursor(QCursor(markers.cursor_for(marker_hit)))
            if self.overlay.hovers:
                self.overlay.hovers = []
                self.overlay.refresh()
            return

        dim_hit = self.dims.hit(QPointF(pos)) if self.dims is not None else None
        label_hit = self.labels.hit(QPointF(pos)) if self.labels is not None and dim_hit is None else None
        if dim_hit is not None or label_hit is not None:
            if dim_hit is not None:
                self.setCursor(self.dims.cursor_for(dim_hit[1]))
            else:
                self.setCursor(self.labels.cursor_for(label_hit))
            if self.overlay.hovers:
                self.overlay.hovers = []
                self.overlay.refresh()
            return

        # Hover: Rahmen-Ecke → Drehen-Cursor, Objekt → dünner blauer Umriss
        frame_hit = self._frame_hit(QPointF(pos))
        hit = self._find(map_point)
        hover = None
        if hit is not None:
            role, feat = hit
            if feat.id() not in self.controller.selection_ids().get(role, set()):
                hover = self._display_geom(role, feat)
        if frame_hit == "rotate":
            self.setCursor(rotate_cursor())
        elif hit is not None and hit[0] == ROLE_MARKERS:
            self.setCursor(QCursor(Qt.CursorShape.PointingHandCursor))
        elif hit is not None or frame_hit == "move":
            self.setCursor(QCursor(Qt.CursorShape.SizeAllCursor if frame_hit == "move" else Qt.CursorShape.ArrowCursor))
        else:
            self.setCursor(QCursor(Qt.CursorShape.ArrowCursor))
        if hover is not None or self.overlay.hovers:
            self.overlay.hovers = [hover] if hover is not None else []
            self.overlay.refresh()

    def _show_ghosts(self, geoms_m: list[tuple[str, int, QgsGeometry]], frame_m: list[QgsPointXY], badge: str):
        frame = self._frame
        self._result = {}
        ghosts = []
        for role, fid, g in geoms_m:
            layer = self.controller.layer(role)
            self._result.setdefault(role, {})[fid] = frame.geom_from_m(g, layer.crs())
            ghosts.append(frame.geom_from_m(g))
        self.overlay.ghosts = ghosts
        self.overlay.frame = [frame.point_from_m(p) for p in frame_m] or None
        self.overlay.badge = badge
        self.overlay.refresh()

    def _update_move(self, map_point: QgsPointXY, no_align: bool):
        frame = self._frame
        a, b = frame.point_to_m(self._press_map), frame.point_to_m(map_point)
        dx, dy = b.x() - a.x(), b.y() - a.y()
        exclude = self.controller.selection_ids()

        footprints = [(r, g) for r, _fid, g in self._items if r in FOOTPRINT_ROLES]
        guides = []
        if footprints and not no_align:
            moved = []
            for _r, g in footprints:
                g = QgsGeometry(g)
                g.translate(dx, dy)
                moved.append(g)
            rotation = self._base_rotation or 0.0
            gap = max(self.controller.gaps.get(r, 0.0) for r, _g in footprints)
            tol = self._pixels_in_m(frame, map_point, _ALIGN_PX)
            snap = self.controller.align(_collect(moved), frame, rotation, gap, tol, exclude=exclude)
            if snap:
                dx, dy = dx + snap.dx, dy + snap.dy
                guides = snap.guides

        moved_items = []
        for role, fid, g in self._items:
            g = QgsGeometry(g)
            g.translate(dx, dy)
            moved_items.append((role, fid, g))
        frame_m = [QgsPointXY(p.x() + dx, p.y() + dy) for p in self._frame_m]

        badge = f"{fmt_m(round(math.hypot(dx, dy), 1))} m verschoben"
        if footprints:
            moved_fp = _collect([g for r, _f, g in moved_items if r in FOOTPRINT_ROLES])
            near = self.controller.nearest_gap(moved_fp, frame, exclude)
            if near is not None:
                gap = max(self.controller.gaps.get(r, 0.0) for r, _g in footprints)
                warn = "⚠ " if near[0] < gap - _EPS_M else ""
                badge = f"{warn}Abstand {fmt_m(round(near[0], 1))} m zu {near[1]}"
        self.overlay.guides = [frame.geom_from_m(g) for g in guides]
        self._show_ghosts(moved_items, frame_m, badge)

    def _update_rotate(self, pos: QPointF, snap: bool):
        pivot = self._pivot_px
        if pivot is None:
            return

        def angle(p: QPointF) -> float:
            return math.degrees(math.atan2(p.y() - pivot.y(), p.x() - pivot.x()))

        press = QPointF(self._press_pos)
        # Bildschirm-y zeigt nach unten → positive Winkel drehen im Uhrzeigersinn (wie QgsGeometry.rotate)
        delta = (angle(pos) - angle(press) + 180.0) % 360.0 - 180.0
        if snap:
            base = self._base_rotation or 0.0
            delta = round((base + delta) / _ROTATE_STEP_DEG) * _ROTATE_STEP_DEG - base
        self._rotation_delta = delta

        rotated = []
        for role, fid, g in self._items:
            g = QgsGeometry(g)
            g.rotate(delta, self._pivot_m)
            rotated.append((role, fid, g))
        frame_m = []
        for p in self._frame_m:
            pg = QgsGeometry.fromPointXY(p)
            pg.rotate(delta, self._pivot_m)
            frame_m.append(pg.asPoint())
        if self._base_rotation is not None:
            badge = f"{fmt_m(round((self._base_rotation + delta) % 360.0))}°"
        else:
            badge = f"{'+' if delta >= 0 else ''}{fmt_m(round(delta))}°"
        self._show_ghosts(rotated, frame_m, badge)

    def canvasReleaseEvent(self, event):
        if self._gesture in ("label", "dimension"):
            if event.button() == Qt.MouseButton.LeftButton:
                (self.labels if self._gesture == "label" else self.dims).release(event)
                self._end_gesture()
            return
        if self._gesture == "marker":
            if event.button() == Qt.MouseButton.LeftButton:
                tool, self._marker_gesture, self._gesture = self._marker_gesture, None, None
                tool.canvasReleaseEvent(event)
            return
        if event.button() == Qt.MouseButton.RightButton:
            self._context_menu(QPoint(event.pos()), QgsPointXY(event.mapPoint()))
            QTimer.singleShot(0, self.controller.edit_single_zone)
            return
        if event.button() != Qt.MouseButton.LeftButton:
            return
        # Nach dem Loslassen: ein einzeln ausgewähltes Gebiet geht (wieder) in die Punktbearbeitung
        QTimer.singleShot(0, self.controller.edit_single_zone)
        gesture, started = self._gesture, self._started
        if started and gesture == "move" and self._result:
            self.controller.transform_selection(self._result)
        elif started and gesture == "rotate" and self._result and abs(self._rotation_delta) > 1e-6:
            self.controller.transform_selection(self._result, self._rotation_delta)
        elif gesture == "marquee":
            shift = bool(event.modifiers() & Qt.KeyboardModifier.ShiftModifier)
            if started:
                hits = self._in_rect(QgsRectangle(self._press_map, QgsPointXY(event.mapPoint())))
                self.controller.select([(role, feat.id()) for role, feat in hits], "add" if shift else "replace")
            elif not shift:
                self.controller.clear_selection()
        self._end_gesture()

    def canvasDoubleClickEvent(self, event):
        # Doppelklick auf eine Beschriftung: deren Text bearbeiten (auch bei Gebieten und Linien)
        label = self.controller.label_at(QgsPointXY(event.mapPoint()))
        if label is not None:
            self._end_gesture()
            if label[1].id() not in self.controller.selection_ids().get(label[0], set()):
                self.controller.select([(label[0], label[1].id())])
            self.controller.focus_label()
            return
        hit = self._find(QgsPointXY(event.mapPoint()))
        if hit is None:
            return
        if hit[0] in (ROLE_ZONES, ROLE_ARROWS):
            # Wie in Figma: Doppelklick geht in die Form hinein, ihre Punkte werden bearbeitbar
            self._end_gesture()
            self.controller.edit_vertices(hit[0], hit[1].id())
        # Zeichen haben ihre eigene Beschriftung in den Details
        elif hit[0] != ROLE_MARKERS:
            self.controller.focus_label()

    def _end_gesture(self):
        self._gesture = None
        self._started = False
        self._press_pos = None
        self._items = []
        self._result = {}
        self._rotation_delta = 0.0
        if self.overlay is not None:
            self.overlay.marquee = None
            self.overlay.hovers = []
        self.setCursor(QCursor(Qt.CursorShape.ArrowCursor))
        self._refresh_overlay()

    def _context_menu(self, pos: QPoint, map_point: QgsPointXY):
        """Rechtsklick: auf freier Fläche gleich der Zeichen-Picker, auf einem Objekt dessen Menü."""
        global_pos = self.canvas.mapToGlobal(pos)
        hit = self._find(map_point)
        if hit is None and self._frame_hit(QPointF(pos)) != "move":
            self.controller.add_marker_at(map_point, global_pos)
            return
        if hit is not None and hit[1].id() not in self.controller.selection_ids().get(hit[0], set()):
            self.controller.select([(hit[0], hit[1].id())])
        menu = QMenu(self.canvas)
        # Auch auf einem Objekt (z. B. im Zelt) lässt sich hier ein Zeichen setzen
        add_marker = menu.addAction("Taktisches Zeichen hier hinzufügen …")
        if self.controller.selection_ids():
            menu.addSeparator()
            if self.controller.editable_shape() is not None:
                menu.addAction("Punkte bearbeiten\tDoppelklick", self.controller.edit_vertices)
            menu.addAction("Bezeichnung bearbeiten …\tEnter", self.controller.focus_label)
            if self.controller.selection_labels_placed():
                menu.addAction("Beschriftung zurücksetzen", self.controller.reset_selection_label_placement)
            if self.controller.selection_dimensions_adjusted():
                menu.addAction(
                    "Maße zurücksetzen (Lage, Größe, ausgeblendete)",
                    self.controller.reset_selection_dimension_adjustments,
                )
            # Texte bestehen nur aus ihrer Beschriftung – ausblenden ergäbe nichts Sichtbares mehr
            if set(self.controller.selection_ids()) != {ROLE_TEXTS}:
                labels_shown = all(self.controller.selection_labels_visible())
                menu.addAction(
                    "Beschriftung ausblenden" if labels_shown else "Beschriftung einblenden",
                    self.controller.toggle_selection_labels,
                )
            signs = self.controller.selection_signs_visible()
            if signs:
                menu.addAction(
                    "Taktisches Zeichen ausblenden" if all(signs) else "Taktisches Zeichen einblenden",
                    self.controller.toggle_selection_signs,
                )
            menu.addAction("Duplizieren\tD", self.controller.duplicate_selection)
            if self.controller.planning_selection():
                menu.addAction("Als KMZ exportieren (Drohne) …", self.controller.export_selection_kmz)
            menu.addAction("Drehen 90°", lambda: self.controller.rotate_selection(90))
            menu.addAction("Drehen 15°\tR", lambda: self.controller.rotate_selection(15))
            menu.addSeparator()
            menu.addAction("Löschen\tEntf", self.controller.delete_selection)
        elif self.controller.single_marker() is not None:
            # Einzelnes Zeichen: Drehen und Bezeichnung stehen in den Marker-Details
            menu.addSeparator()
            menu.addAction("Duplizieren\tD", self.controller.duplicate_selection)
            menu.addSeparator()
            menu.addAction("Löschen\tEntf", self.controller.delete_selection)
        if menu.exec(global_pos) is add_marker:
            self.controller.add_marker_at(map_point, global_pos)

    # -- Tastatur -----------------------------------------------------------

    def keyPressEvent(self, event):
        key = event.key()
        ctrl = bool(event.modifiers() & Qt.KeyboardModifier.ControlModifier)
        shift = bool(event.modifiers() & Qt.KeyboardModifier.ShiftModifier)
        has_selection = bool(self.controller.selection_ids())
        single_marker = self.controller.single_marker() is not None
        if key in _NUDGE_KEYS and has_selection and not ctrl:
            step = _NUDGE_BIG_M if shift else _NUDGE_M
            dx, dy = _NUDGE_KEYS[key]
            self.controller.nudge_selection(dx * step, dy * step)
        elif self._gesture == "marker":
            # Mitten im Ziehen eines Zeichens nichts verändern
            pass
        elif digit_slot(event) is not None and not self._gesture:
            # Taste n: n-tes Zeichen der Hotbar setzen (Favoriten, sonst zuletzt verwendet)
            self.controller.activate_marker_slot(digit_slot(event))
        elif key in (Qt.Key.Key_Delete, Qt.Key.Key_Backspace) and self.dims is not None and self.dims.hide_active():
            # Ausgewähltes Maß: nur dieses ausblenden (ein laufendes Ziehen endet damit)
            if self._gesture == "dimension":
                self._end_gesture()
        elif key in (Qt.Key.Key_Delete, Qt.Key.Key_Backspace) and (has_selection or single_marker):
            self.controller.delete_selection()
        elif key == Qt.Key.Key_R and not ctrl and has_selection:
            self.controller.rotate_selection(-_ROTATE_STEP_DEG if shift else _ROTATE_STEP_DEG)
        elif key == Qt.Key.Key_D and not ctrl and (has_selection or single_marker):
            self.controller.duplicate_selection()
        elif key in (Qt.Key.Key_Return, Qt.Key.Key_Enter) and has_selection:
            self.controller.focus_label()
        elif key == Qt.Key.Key_Escape and self._gesture in ("label", "dimension"):
            # Mitten im Ziehen einer Beschriftung bzw. eines Maßes: abbrechen, die Auswahl bleibt
            (self.labels if self._gesture == "label" else self.dims).cancel()
            self._end_gesture()
        elif key == Qt.Key.Key_Escape and self.dims is not None and self.dims.clear_active():
            pass
        elif key == Qt.Key.Key_Escape:
            if self._gesture:
                self._end_gesture()
            elif has_selection or single_marker:
                self.controller.clear_selection()
        else:
            # Pfeiltasten ohne Auswahl → QGIS verschiebt die Karte
            event.ignore()
            return
        event.accept()
