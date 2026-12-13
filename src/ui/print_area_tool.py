"""Kartenwerkzeug zum Verschieben des Druckausschnitts (Rahmen aus dem Druckvorlagen-Dialog).

Der Rahmen folgt der Maus; Linksklick übernimmt die Mitte, Rechtsklick bricht ab.
Verschieben und Zoomen der Karte (Mausrad, mittlere Taste, Leertaste) bleiben möglich.
"""

from collections.abc import Callable

from qgis.core import Qgis, QgsGeometry, QgsReferencedPointXY
from qgis.gui import QgsMapTool, QgsRubberBand
from qgis.PyQt.QtCore import Qt, QTimer, pyqtSignal

from ..layout.print_template import PrintArea


class PrintAreaTool(QgsMapTool):
    """Verschiebt `frame` mit der Maus; `area_at(mitte)` liefert den Ausschnitt um eine Mitte."""

    accepted = pyqtSignal(QgsReferencedPointXY)
    canceled = pyqtSignal()

    def __init__(self, canvas, frame: QgsRubberBand, area_at: Callable[[QgsReferencedPointXY], PrintArea | None]):
        super().__init__(canvas)
        self._frame = frame
        self._area_at = area_at
        self._finished = False
        self.setCursor(Qt.CursorShape.CrossCursor)

    def _center(self, event) -> QgsReferencedPointXY:
        crs = self.canvas().mapSettings().destinationCrs()
        return QgsReferencedPointXY(self.toMapCoordinates(event.pos()), crs)

    def canvasMoveEvent(self, event):
        area = self._area_at(self._center(event))
        if area is None:
            return
        try:
            self._frame.setToGeometry(QgsGeometry.fromRect(area.extent).densifyByCount(20), area.crs)
        except Exception:  # QgsCsException: Ausschnitt nicht ins KBS des Kartenfensters umrechenbar
            self._frame.reset(Qgis.GeometryType.Polygon)

    def canvasPressEvent(self, event):
        if event.button() == Qt.MouseButton.LeftButton:
            center = self._center(event)
            if self._area_at(center) is not None:
                self._finish()
                self.accepted.emit(center)
        elif event.button() == Qt.MouseButton.RightButton:
            self._cancel()

    def deactivate(self):
        # Anderes Werkzeug gewählt: wie Abbrechen – erst nach dem Wechsel, nicht mitten in setMapTool
        super().deactivate()
        if not self._finished:
            QTimer.singleShot(0, self._cancel)

    def _cancel(self):
        if not self._finished:
            self._finish()
            self.canceled.emit()

    def _finish(self):
        self._finished = True
        if self.canvas().mapTool() is self:
            self.canvas().unsetMapTool(self)
