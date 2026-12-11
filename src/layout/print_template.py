"""Laden von Druckvorlagen (.qpt) mit Ortsverband-/Einsatzdaten, Gitter und aufgeräumter Legende.

Mitgeliefert werden im Ordner `templates/` die THW-Vorlagen
(`THW_*`, unverändert, damit neue Versionen einfach ersetzt werden können) und
die der Toolbox (`Toolbox_*`, erzeugt mit `scripts/build_print_templates.py`).
Eigene Vorlagen liegen im QGIS-Profil. Alle Anpassungen passieren erst nach dem
Laden am fertigen Layout:

- Platzhalter in Textfeldern (z. B. "Ortsverband XXXXXX") werden durch
  Layout-Variablen (`@thw_ov`, ...) ersetzt. Die Werte lassen sich danach in den
  Layout-Eigenschaften unter "Variablen" ändern.
- Relative Bildpfade (`./GRAFIKEN/LAYOUT/...`) werden neben der Vorlage bzw. in
  `templates/assets/` gesucht, falls das Projekt die Grafiken nicht mitbringt;
  gefundene SVGs landen eingebettet (`base64:`) im Layout, damit sich das Projekt
  auch ohne den Plugin-Ordner öffnen lässt.
- Trägt die Karte `Hauptkarte` die Gitter `UTMREF` / `LONLAT`, wird das gewählte
  eingeschaltet; die Karte übernimmt den aktuellen Ausschnitt in dessen UTM-Zone.
- Ein im Dialog gewählter Maßstab der Hauptkarte (Empfehlung je Papierformat in
  `EMPFOHLENE_MASSSTAEBE`) ersetzt den aus Ausschnitt bzw. Vorlage.
- Übersichtskarten zeigen nur die Hintergrundkarte.
- Das taktische Zeichen der Einheit (`Taktisches Zeichen Einheit`) wird nach Wahl ausgetauscht oder ausgeblendet.
- Die Legende wird auf das Nötige reduziert (siehe `legend.py`).
"""

import base64
import functools
import json
import math
import os
import re
import shutil
from dataclasses import dataclass

from qgis.core import (
    Qgis,
    QgsApplication,
    QgsCoordinateReferenceSystem,
    QgsCoordinateTransform,
    QgsExpressionContextUtils,
    QgsLayoutItem,
    QgsLayoutItemLabel,
    QgsLayoutItemLegend,
    QgsLayoutItemMap,
    QgsLayoutItemPicture,
    QgsLayoutItemScaleBar,
    QgsLayoutObject,
    QgsLayoutPoint,
    QgsLayoutSize,
    QgsPointXY,
    QgsPrintLayout,
    QgsProject,
    QgsProperty,
    QgsReadWriteContext,
    QgsRectangle,
    QgsReferencedPointXY,
    QgsSettings,
    QgsUnitTypes,
    QgsVectorLayer,
)
from qgis.PyQt.QtXml import QDomDocument, QDomElement

from ..logging_utils import get_logger
from ..paths import profile_dir
from ..tools.layer_setup import GROUP_NAME_BASEMAPS
from ..util.svg_minify import minify_svg
from .legend import apply_legend

logger = get_logger(__name__)

_SETTINGS_PREFIX = "THWToolbox/print/"
_PROJECT_SCOPE = "THWToolbox"
_PROJECT_EINSATZ_KEY = "print_einsatz"
_PROJECT_KARTENTITEL_KEY = "print_kartentitel"
_PROJECT_EINSATZORT_KEY = "print_einsatzort"

# Gängige Kartentitel: der Titel sagt, was die Karte zeigt
KARTENTITEL_VORSCHLAEGE = (
    "Lagekarte",
    "Übersichtskarte",
    "Einsatzabschnitte",
    "Anfahrt und Bereitstellungsraum",
    "Schadensgebiet",
    "Luftbild",
)

# Gitter der Toolbox-Vorlagen; der Schlüssel ist der Name des Gitters an der Hauptkarte
GITTER_UTMREF = "UTMREF"
GITTER_LONLAT = "LONLAT"
GITTER_NAMEN = {GITTER_UTMREF: "UTMREF", GITTER_LONLAT: "Lon/Lat (Dezimalgrad)"}

# Gruppen im Druckvorlagen-Dialog; mitgelieferte Vorlagen ordnet ihr Dateipräfix zu
GROUP_TOOLBOX = "THW Toolbox"
GROUP_THW = "THW-Vorlagen"
GROUP_OWN = "Eigene Vorlagen"
_BUNDLED_GROUPS = {"Toolbox": GROUP_TOOLBOX, "THW": GROUP_THW}
_GROUP_ORDER = (GROUP_TOOLBOX, GROUP_THW, GROUP_OWN)
_NAME_PARTS = {"QUER": "quer", "HOCH": "hoch"}

# Element-IDs aus den Vorlagen
_VSNFD_ID = "VS-NfD"
_MAIN_MAP_ID = "Hauptkarte"
_BUNDESLOGO_ID = "Logo Bundesadler"
_UNIT_SIGN_ID = "Taktisches Zeichen Einheit"

# Eingebettete Bilder (base64:) – QGIS erkennt das Format dann nicht am Dateinamen, es muss mitgegeben werden
_EMBEDDED_PREFIX = "base64:"
_PICTURE_SVG = Qgis.PictureFormat.SVG

# Taktisches Zeichen der Einheit oben rechts in den Toolbox-Vorlagen: Schlüssel → (Anzeigename, Datei in
# `templates/assets/`). Die Dateien sind knapp auf das Zeichen zugeschnitten; es erhält die Höhe des Platzes
# in der Vorlage und wächst rechtsbündig in die Breite
EINHEIT_ZEICHEN_KEINS = ""
EINHEIT_ZEICHEN_TRUPP_UL = "trupp_ul"
EINHEIT_ZEICHEN = {
    EINHEIT_ZEICHEN_KEINS: ("Keins", None),
    EINHEIT_ZEICHEN_TRUPP_UL: ("Unbemannte Luftfahrtsysteme", "Taktisches_Zeichen-UnbemannteLuftfahrsysteme.svg"),
    "zugtrupp": ("Zugtrupp", "Taktisches_Zeichen-Zugtrupp.svg"),
}

# Kilometergitter der THW-Vorlagen: beschriftet jede Linie (100 m: nur die Ziffer, volle km: die km-Zahl).
# Feste 100 m wären bei kleinem Maßstab eine Zahl je Millimeter – die Maschenweite folgt daher dem Maßstab
# (100 m bis 1 : 25 000, 1 km ab 1 : 50 000 bis 1 : 150 000, darüber 10 km); als Ausdruck, damit sie
# auch später passt, wenn der Maßstab im Layout geändert wird
_THW_KM_GRID = "1km"
_THW_KM_GRID_INTERVAL_EXPR = "if(@map_scale <= 37500, 100, if(@map_scale <= 150000, 1000, 10000))"

# Beschriftung des Kilometergitters: volle km zweistellig, 100-m-Zwischenlinien nur mit ihrer Ziffer. Die
# 100-km-Stellen (früher hochgestellt, „⁴97“) entfallen: Sie stehen schon im MGRS-Planquadrat (z. B. „MV“) und
# machten die Beschriftung bei kleinem Maßstab (jede Linie ein voller km) so breit, dass sie ineinander und
# über den Kartenrand lief
_THW_KM_GRID_ANNOTATION_EXPR = """\
-- volle Kilometer: zweistellige km-Zahl (die 100-km-Stelle steht im MGRS-Planquadrat)
-- 100-m-Zwischenlinien: nur die 100-m-Ziffer
with_variable('v', to_int(round(@grid_number)),
with_variable('h', to_int(floor(@v/100)%10),
  if(@h = 0,
     lpad(to_string(to_int(floor(@v/1000)%100)), 2, '0'),
     to_string(@h)
  )
))"""

# MGRS-Planquadrate („MV“) der THW-Vorlagen: Zwei Gitter beschriften je eine Linie dies- und jenseits jeder
# 100-km-Linie mit dem Planquadrat, in dem sie liegt. Fest 500 m daneben lagen die Beschriftungen bei
# 1 : 500 000 nur 1 mm von der Linie und liefen ineinander („MNA“). Der Abstand d folgt daher dem Maßstab:
# mindestens _MGRS_LABEL_EM Schrifthöhen auf dem Papier, gerundet auf einen Teiler von 50 km, damit die Linien
# im Abstand 2·d (versetzt um d) genau d vor und hinter jeder 100-km-Linie liegen
_MGRS_LABEL_GRIDS = ("MGRS top left labels", "MGRS bottom right labels")
_MGRS_LABEL_EM = 1.5
_MGRS_LABEL_OLD_CONDITION = "abs((@grid_number%100000)-500)<1 or abs((@grid_number%100000)-99500)<1"

_STANDARD_SCALES = (500, 1000, 2500, 5000, 10000, 25000, 50000, 100000, 200000, 250000, 500000, 1000000)

# Empfohlener Maßstab der Hauptkarte je Papierformat. Wie in den Vorlagen der THW-Leitung zeigt jedes
# Format etwa denselben Ausschnitt (rund 3,3 × 2,6 km), größeres Papier also mehr Einzelheiten.
EMPFOHLENE_MASSSTAEBE = {"A4": 15000, "A3": 10000, "A2": 7500, "A1": 5000, "A0": 3500}
# Zur Auswahl im Druckvorlagen-Dialog, zusätzlich zu den empfohlenen
MASSSTAB_VORSCHLAEGE = tuple(
    sorted({1000, 2500, 5000, 10000, 25000, 50000, 100000, 200000, 250000, 500000, *EMPFOHLENE_MASSSTAEBE.values()})
)

# (Muster, Ersetzung) für Textfelder der Vorlage
_LABEL_REPLACEMENTS = (
    (re.compile(r"Ortsverband\s+X+"), "Ortsverband [%@thw_ov%]"),
    (re.compile(r"Trupp\s+unbemannte\s+Luftfahrtsysteme\s+\(Tr\s*UL\)"), "[%@thw_einheit%]"),
    (re.compile(r"TrUL\s+X+"), "[%@thw_einheit_kurz%] [%@thw_ov%]"),
    (re.compile(re.escape("[%@project_title%]")), "[%@thw_einsatz%]"),
    (re.compile(re.escape("[%@project_author%]")), "[%@thw_bearbeiter%]"),
)


@dataclass
class PrintInfo:
    ortsverband: str = ""
    einheit: str = "Trupp unbemannte Luftfahrtsysteme (Tr UL)"
    einheit_kurz: str = "TrUL"
    einheit_zeichen: str = EINHEIT_ZEICHEN_TRUPP_UL  # Schlüssel aus `EINHEIT_ZEICHEN`
    bearbeiter: str = ""
    einsatz: str = ""
    kartentitel: str = KARTENTITEL_VORSCHLAEGE[0]
    einsatzort: str = ""
    blatt: str = ""
    gitter: str = GITTER_UTMREF
    tidy_legend: bool = True

    @classmethod
    def load(cls, einsatz_from_title: bool = True) -> "PrintInfo":
        """OV/Einheit/Bearbeiter aus den Benutzereinstellungen, Einsatz aus dem Projekt.

        Ohne gespeicherten Einsatz wird der Projekttitel vorgeschlagen, außer bei
        ``einsatz_from_title=False`` (Setup-Assistent: Einsatz bleibt dann leer).
        Bearbeiter fällt auf den Autor des Projekts bzw. den Namen des Benutzers zurück.
        """
        s = QgsSettings()
        d = cls()
        project = QgsProject.instance()

        einsatz, ok = project.readEntry(_PROJECT_SCOPE, _PROJECT_EINSATZ_KEY, "")
        if (not ok or not einsatz) and einsatz_from_title:
            einsatz = project.title() or project.baseName()
        kartentitel, _ = project.readEntry(_PROJECT_SCOPE, _PROJECT_KARTENTITEL_KEY, d.kartentitel)
        einsatzort, _ = project.readEntry(_PROJECT_SCOPE, _PROJECT_EINSATZORT_KEY, "")
        gitter = s.value(_SETTINGS_PREFIX + "gitter", d.gitter)
        # Früher nur ein Häkchen für das Zeichen des Trupps UL
        zeichen_default = d.einheit_zeichen if s.value(_SETTINGS_PREFIX + "einheit_zeichen", True, type=bool) else ""
        zeichen = s.value(_SETTINGS_PREFIX + "einheit_zeichen_art", zeichen_default)

        return cls(
            ortsverband=s.value(_SETTINGS_PREFIX + "ortsverband", d.ortsverband),
            einheit=s.value(_SETTINGS_PREFIX + "einheit", d.einheit),
            einheit_kurz=s.value(_SETTINGS_PREFIX + "einheit_kurz", d.einheit_kurz),
            einheit_zeichen=zeichen if zeichen in EINHEIT_ZEICHEN else d.einheit_zeichen,
            bearbeiter=s.value(_SETTINGS_PREFIX + "bearbeiter", "")
            or project.metadata().author()
            or QgsApplication.userFullName(),
            einsatz=einsatz,
            kartentitel=kartentitel,
            einsatzort=einsatzort,
            gitter=gitter if gitter in GITTER_NAMEN else d.gitter,
            tidy_legend=s.value(_SETTINGS_PREFIX + "tidy_legend", d.tidy_legend, type=bool),
        )

    def save(self) -> None:
        s = QgsSettings()
        s.setValue(_SETTINGS_PREFIX + "ortsverband", self.ortsverband)
        s.setValue(_SETTINGS_PREFIX + "einheit", self.einheit)
        s.setValue(_SETTINGS_PREFIX + "einheit_kurz", self.einheit_kurz)
        s.setValue(_SETTINGS_PREFIX + "einheit_zeichen_art", self.einheit_zeichen)
        s.setValue(_SETTINGS_PREFIX + "bearbeiter", self.bearbeiter)
        s.setValue(_SETTINGS_PREFIX + "gitter", self.gitter)
        s.setValue(_SETTINGS_PREFIX + "tidy_legend", self.tidy_legend)
        project = QgsProject.instance()
        project.writeEntry(_PROJECT_SCOPE, _PROJECT_EINSATZ_KEY, self.einsatz)
        project.writeEntry(_PROJECT_SCOPE, _PROJECT_KARTENTITEL_KEY, self.kartentitel)
        project.writeEntry(_PROJECT_SCOPE, _PROJECT_EINSATZORT_KEY, self.einsatzort)


def ortsverband_names(plugin_dir: str) -> list[str]:
    """OV-Namen ohne Präfix ("Aachen", ...) aus `data/ovs.json`, für die Autovervollständigung."""
    path = os.path.join(plugin_dir, "data", "ovs.json")
    try:
        with open(path, "r", encoding="utf-8") as f:
            features = json.load(f).get("features", [])
    except (OSError, ValueError) as e:
        logger.warning("Ortsverbände konnten nicht geladen werden: %s", e)
        return []

    prefix = "Ortsverband "
    names = {
        title[len(prefix) :].strip()
        for feat in features
        if (title := (feat.get("properties") or {}).get("title") or "").startswith(prefix)
    }
    return sorted(names, key=str.casefold)


@dataclass
class TemplateEntry:
    group: str
    name: str
    path: str

    @property
    def is_own(self) -> bool:
        return self.group == GROUP_OWN

    @property
    def layout_name(self) -> str:
        return self.name if self.is_own else f"{self.group} {self.name}"


def user_templates_dir() -> str:
    """Ordner der eigenen Vorlagen im QGIS-Profil, damit sie Plugin-Updates überstehen."""
    return os.path.join(profile_dir(), "druckvorlagen")


def user_template_path(source: str) -> str:
    """Wohin `add_user_template` die Datei `source` kopiert."""
    return os.path.join(user_templates_dir(), os.path.basename(source))


def add_user_template(source: str) -> str:
    """Kopiert `source` zu den eigenen Vorlagen und gibt den neuen Pfad zurück. Wirft `OSError`."""
    target = user_template_path(source)
    os.makedirs(os.path.dirname(target), exist_ok=True)
    if os.path.abspath(source) != os.path.abspath(target):
        shutil.copyfile(source, target)
    return target


def list_templates(plugin_dir: str) -> list[TemplateEntry]:
    """Mitgelieferte und eigene Vorlagen, nach Gruppe und Papierformat (A4 zuerst) sortiert."""
    entries = []
    for path in _qpt_files(os.path.join(plugin_dir, "templates")):
        stem = os.path.splitext(os.path.basename(path))[0]
        prefix, _, rest = stem.partition("_")
        if prefix in _BUNDLED_GROUPS and rest:
            entries.append(TemplateEntry(_BUNDLED_GROUPS[prefix], _display_name(rest), path))
        else:
            entries.append(TemplateEntry(GROUP_TOOLBOX, _display_name(stem), path))
    for path in _qpt_files(user_templates_dir()):
        entries.append(TemplateEntry(GROUP_OWN, os.path.splitext(os.path.basename(path))[0], path))

    def sort_key(entry: TemplateEntry):
        # Varianten ("Modern A4 quer") nach den Standardvorlagen, darin jeweils A4 zuerst
        paper = re.search(r"\bA(\d)\b", entry.name)
        variant = entry.name[: paper.start()] if paper else entry.name
        return (
            _GROUP_ORDER.index(entry.group),
            variant.casefold(),
            -int(paper.group(1)) if paper else 1,
            entry.name.casefold(),
        )

    return sorted(entries, key=sort_key)


def _qpt_files(folder: str) -> list[str]:
    if not os.path.isdir(folder):
        return []
    return [os.path.join(folder, f) for f in os.listdir(folder) if f.lower().endswith(".qpt")]


def _display_name(stem: str) -> str:
    """Dateiname ohne Präfix als Anzeigename: "A3_QUER_2xA4" wird zu "A3 quer (2 × A4)"."""
    parts = []
    for part in stem.split("_"):
        tiles = re.fullmatch(r"(\d+)x(A\d)", part)
        parts.append(f"({tiles.group(1)} × {tiles.group(2)})" if tiles else _NAME_PARTS.get(part, part))
    return " ".join(parts)


@dataclass(frozen=True)
class TemplateInfo:
    """Eckdaten einer Vorlage für den Druckvorlagen-Dialog, ohne sie als Layout zu laden."""

    paper: str | None = None  # ISO-Format der ersten Seite, z. B. "A3"
    map_size_mm: tuple[float, float] | None = None  # Breite, Höhe der Hauptkarte
    canvas_extent: bool = False  # Hauptkarte trägt Toolbox-Gitter und übernimmt den Kartenausschnitt
    unit_sign: bool = False  # Platz für das taktische Zeichen der Einheit (`Taktisches Zeichen Einheit`)
    map_crs: str = ""  # KBS der Hauptkarte laut Vorlage (authid), leer: das des Projekts
    map_extent_width: float | None = None  # Breite ihres Ausschnitts in Karteneinheiten, ergibt den Maßstab

    @property
    def recommended_scale(self) -> int | None:
        return EMPFOHLENE_MASSSTAEBE.get(self.paper)


@dataclass(frozen=True)
class PrintArea:
    """Was die Hauptkarte zeigen wird: Ausschnitt `extent` im KBS `crs` und Maßstab `scale`."""

    extent: QgsRectangle
    crs: QgsCoordinateReferenceSystem
    scale: float


_LAYOUT_ITEM_PAGE = "65638"
_LAYOUT_ITEM_MAP = "65639"
_UNIT_TO_MM = {"mm": 1.0, "cm": 10.0, "m": 1000.0, "in": 25.4, "pt": 25.4 / 72}


def template_info(path: str) -> TemplateInfo:
    """Papierformat und Größe der Hauptkarte aus der Vorlage `path`; unbekanntes bleibt `None`."""
    try:
        return _template_info(path, os.path.getmtime(path))
    except OSError:
        return TemplateInfo()


@functools.lru_cache(maxsize=32)
def _template_info(path: str, _mtime: float) -> TemplateInfo:
    try:
        root = _xml_root(path)
    except (OSError, ValueError) as e:
        logger.warning("Vorlage %s konnte nicht gelesen werden: %s", path, e)
        return TemplateInfo()

    page = next((p for pc in _elements(root, "PageCollection") for p in _elements(pc, "LayoutItem")), None)
    page_size = _size_mm(page.attribute("size")) if page is not None else None
    items = _elements(root, "LayoutItem")
    main_map = next(
        (i for i in items if i.attribute("type") == _LAYOUT_ITEM_MAP and i.attribute("id") == _MAIN_MAP_ID),
        None,
    )
    unit_sign = any(i.attribute("id") == _UNIT_SIGN_ID for i in items)
    if main_map is None:
        return TemplateInfo(paper=_paper_format(page_size), unit_sign=unit_sign)
    # Nur die eigenen Kindelemente der Karte – Gitter und Übersichtsrahmen haben eigene KBS
    extent = main_map.firstChildElement("Extent")
    try:
        extent_width = float(extent.attribute("xmax")) - float(extent.attribute("xmin"))
    except ValueError:
        extent_width = None
    authid = main_map.firstChildElement("crs").firstChildElement("spatialrefsys").firstChildElement("authid")
    return TemplateInfo(
        paper=_paper_format(page_size),
        map_size_mm=_size_mm(main_map.attribute("size")),
        canvas_extent=any(g.attribute("name") in GITTER_NAMEN for g in _elements(main_map, "ComposerMapGrid")),
        unit_sign=unit_sign,
        map_crs=authid.text().strip(),
        map_extent_width=extent_width if extent_width and extent_width > 0 else None,
    )


def print_area(
    info: TemplateInfo, canvas, scale: int | None = None, center: QgsReferencedPointXY | None = None
) -> PrintArea | None:
    """Ausschnitt der Hauptkarte, wie `load_print_template` ihn mit `canvas`, `scale` und `center` setzen wird.

    Für die Vorschau im Druckvorlagen-Dialog, ohne die Vorlage zu laden. `None`, wenn er sich nicht
    bestimmen lässt (Vorlage ohne Hauptkarte, Karte in Grad, Ausschnitt außerhalb des KBS).
    """
    if not info.map_size_mm or min(info.map_size_mm) <= 0:
        return None
    width_mm, height_mm = info.map_size_mm
    if info.canvas_extent:
        planned = _canvas_area(canvas, width_mm, height_mm, scale, center)
        if planned is None:
            return None
        crs, center, scale = planned
    else:
        crs = QgsCoordinateReferenceSystem(info.map_crs) if info.map_crs else QgsProject.instance().crs()
        if not crs.isValid() or crs.isGeographic():
            return None
        center = _center_in(crs, canvas, center)
        if center is None:
            return None
        if not scale:
            if info.map_extent_width is None:
                return None
            scale = info.map_extent_width * _meters_per_unit(crs) * 1000 / width_mm
    return PrintArea(_rect_around(center, width_mm, height_mm, scale, _meters_per_unit(crs)), crs, scale)


def _meters_per_unit(crs: QgsCoordinateReferenceSystem) -> float:
    return QgsUnitTypes.fromUnitToUnitFactor(crs.mapUnits(), Qgis.DistanceUnit.Meters) or 1.0


def _rect_around(center, width_mm: float, height_mm: float, scale: float, meters_per_unit: float) -> QgsRectangle:
    """Rechteck um `center`, das bei `scale` eine Karte von `width_mm` × `height_mm` füllt."""
    half_w = width_mm * scale / 1000 / meters_per_unit / 2
    half_h = height_mm * scale / 1000 / meters_per_unit / 2
    return QgsRectangle(center.x() - half_w, center.y() - half_h, center.x() + half_w, center.y() + half_h)


def _center_in(crs: QgsCoordinateReferenceSystem, canvas, center: QgsReferencedPointXY | None) -> QgsPointXY | None:
    """`center` (sonst die Mitte des Kartenfensters) im KBS `crs`; `None`, wenn nicht umrechenbar."""
    if center is None:
        center = QgsReferencedPointXY(canvas.extent().center(), canvas.mapSettings().destinationCrs())
    try:
        return QgsCoordinateTransform(center.crs(), crs, QgsProject.instance()).transform(QgsPointXY(center))
    except Exception:  # QgsCsException außerhalb des Gültigkeitsbereichs
        return None


def _canvas_area(canvas, width_mm: float, height_mm: float, scale: int | None, center=None):
    """Vorlagen mit Toolbox-Gitter: (UTM-KBS, Mitte, Maßstab) für den Ausschnitt des Kartenfensters.

    Ohne `scale` wird der Ausschnitt ganz gezeigt und der Maßstab auf einen gängigen aufgerundet, damit die
    Maschenweite des Gitters passt. Mit `center` (auf der Karte gewählt) liegt die Mitte dort, in deren
    UTM-Zone. `None`, wenn sich der Ausschnitt nicht nach UTM umrechnen lässt.
    """
    canvas_crs = canvas.mapSettings().destinationCrs()
    try:
        if center is not None:
            utm = _utm_crs(QgsRectangle(QgsPointXY(center), QgsPointXY(center)), center.crs())
        else:
            utm = _utm_crs(canvas.extent(), canvas_crs)
        extent = QgsCoordinateTransform(canvas_crs, utm, QgsProject.instance()).transformBoundingBox(canvas.extent())
    except Exception as e:  # QgsCsException bei Ausschnitten außerhalb des Gültigkeitsbereichs
        logger.debug("Kartenausschnitt nicht nach UTM umrechenbar: %s", e)
        return None
    if extent.isEmpty():
        return None
    if not scale:
        # Wie QgsLayoutItemMap.zoomToExtent: ganz zeigen, die knappere Seite gibt den Maßstab vor
        width_m = max(extent.width(), extent.height() * width_mm / height_mm)
        fitted = width_m * 1000 / width_mm
        scale = next((s for s in _STANDARD_SCALES if s >= fitted), fitted)
    point = QgsPointXY(extent.center()) if center is None else _center_in(utm, canvas, center)
    if point is None:
        return None
    return utm, point, scale


def _xml_root(path: str) -> QDomElement:
    """Wurzelelement der XML-Datei `path`. Wirft `OSError`, bzw. `ValueError` bei ungültigem XML.

    QDomDocument statt ElementTree, das Bandit (B314) als unsicher meldet – plugins.qgis.org blockiert sonst die Version.
    """
    with open(path, "rb") as f:
        content = f.read()
    doc = QDomDocument()
    doc.setContent(content)  # Rückgabewert unterscheidet sich zwischen PyQt5 und PyQt6
    root = doc.documentElement()
    if root.isNull():
        raise ValueError("keine gültige XML-Datei")
    return root


def _elements(parent: QDomElement, tag: str) -> list[QDomElement]:
    """Alle Nachfahren von `parent` mit dem Namen `tag`, in Dokumentreihenfolge."""
    nodes = parent.elementsByTagName(tag)
    return [nodes.at(i).toElement() for i in range(nodes.count())]


def _size_mm(size: str | None) -> tuple[float, float] | None:
    """`"220.5,173,mm"` → `(220.5, 173.0)`."""
    try:
        w, h, unit = (size or "").split(",")
        return float(w) * _UNIT_TO_MM[unit], float(h) * _UNIT_TO_MM[unit]
    except (ValueError, KeyError):
        return None


def _paper_format(size_mm: tuple[float, float] | None) -> str | None:
    """Nächstes ISO-A-Format nach der langen Seite (A0 = 1189 mm, je Stufe / √2), z. B. 400 × 297 mm → A3."""
    if not size_mm or max(size_mm) <= 0:
        return None
    n = math.log(1189 / max(size_mm), math.sqrt(2))
    return f"A{round(n)}" if 0 <= round(n) <= 10 and abs(n - round(n)) < 0.25 else None


def load_print_template(
    path: str,
    info: PrintInfo,
    assets_dir: str,
    canvas=None,
    scale: int | None = None,
    center: QgsReferencedPointXY | None = None,
) -> QgsPrintLayout:
    """Lädt `path` als neues Layout und wendet `info` an. Wirft `ValueError` bei Fehlern.

    Mit `canvas` übernehmen Vorlagen mit UTMREF-/LONLAT-Gitter dessen Kartenausschnitt,
    alle übrigen (z. B. THW-Leitung) werden auf dessen Mitte zentriert.
    Mit `scale` erhält die Hauptkarte diesen Maßstab (um ihre Mitte), statt ihn aus dem
    Kartenausschnitt bzw. der Vorlage zu übernehmen. Mit `center` (auf der Karte gewählt) liegt
    die Mitte dort statt in der Mitte des Kartenfensters.
    """
    try:
        with open(path, "r", encoding="utf-8") as f:
            content = f.read()
    except OSError as e:
        raise ValueError(f"Vorlage konnte nicht gelesen werden:\n{e}") from e

    doc = QDomDocument()
    if not doc.setContent(content):
        raise ValueError("Vorlage ist keine gültige XML-Datei.")

    project = QgsProject.instance()
    layout = QgsPrintLayout(project)
    ok, _ = layout.loadFromTemplate(doc, QgsReadWriteContext())
    if not ok:
        raise ValueError("Vorlage konnte nicht geladen werden.")

    _apply_variables(layout, info)
    _remove_vsnfd(layout)
    _fix_picture_paths(layout, [os.path.dirname(path), assets_dir])
    _apply_unit_sign(layout, info.einheit_zeichen, assets_dir)
    _apply_grid(layout, info.gitter)
    if canvas is not None:
        _apply_canvas_view(layout, canvas, scale, center)
    elif scale:
        _apply_scale(layout, scale)
    _apply_thw_grid_interval(layout)
    _apply_mgrs_label_offset(layout)
    _fix_scalebar_units(layout)
    _fix_scalebar_switch(layout)
    _apply_overview_layers(layout)
    if info.tidy_legend:
        for legend in _items_of_type(layout, QgsLayoutItemLegend):
            apply_legend(legend)

    layout.refresh()
    return layout


def _items_of_type(layout: QgsPrintLayout, cls):
    return [item for item in layout.items() if isinstance(item, cls)]


def bundeslogo_items(layout: QgsPrintLayout) -> list:
    """Bildelemente mit dem Bundeslogo (Bundesadler), dessen Verwendung eine Berechtigung voraussetzt."""
    return [p for p in _items_of_type(layout, QgsLayoutItemPicture) if p.id() == _BUNDESLOGO_ID]


def is_logo_confirmed() -> bool:
    return QgsSettings().value(_SETTINGS_PREFIX + "logo_confirmed", False, type=bool)


def set_logo_confirmed(confirmed: bool) -> None:
    QgsSettings().setValue(_SETTINGS_PREFIX + "logo_confirmed", confirmed)


def _apply_variables(layout: QgsPrintLayout, info: PrintInfo) -> None:
    variables = {
        "thw_ov": info.ortsverband,
        "thw_einheit": info.einheit,
        "thw_einheit_kurz": info.einheit_kurz,
        "thw_bearbeiter": info.bearbeiter,
        "thw_einsatz": info.einsatz,
        "thw_kartentitel": info.kartentitel,
        "thw_einsatzort": info.einsatzort,
        "thw_blatt": info.blatt,
        "thw_gitter": info.gitter,
    }
    for name, value in variables.items():
        QgsExpressionContextUtils.setLayoutVariable(layout, name, value)

    for label in _items_of_type(layout, QgsLayoutItemLabel):
        text = label.text()
        new_text = text
        for pattern, replacement in _LABEL_REPLACEMENTS:
            new_text = pattern.sub(replacement, new_text)
        if new_text != text:
            label.setText(new_text)


def _remove_vsnfd(layout: QgsPrintLayout) -> None:
    """Die ausgeblendete VS-NfD-Kennzeichnung der THW-Vorlagen entfernen.

    Eingestufte Inhalte dürfen mit QGIS nicht verarbeitet werden, die Kennzeichnung
    soll sich deshalb auch im Designer nicht einschalten lassen.
    """
    for item in layout.items():
        if isinstance(item, QgsLayoutItem) and item.id() == _VSNFD_ID:
            layout.removeLayoutItem(item)


def _apply_unit_sign(layout: QgsPrintLayout, zeichen: str, assets_dir: str) -> None:
    """Taktisches Zeichen der Einheit im Kartenkopf austauschen oder ausblenden.

    Das Zeichen behält Höhe und rechte Kante des Platzes in der Vorlage, die Breite folgt seinen Proportionen.
    """
    filename = EINHEIT_ZEICHEN.get(zeichen, (None, None))[1]
    for picture in _items_of_type(layout, QgsLayoutItemPicture):
        if picture.id() != _UNIT_SIGN_ID:
            continue
        picture.setVisibility(filename is not None)
        if not filename:
            continue
        sign_path = os.path.join(assets_dir, filename)
        # Eingebettet wie die übrigen Bilder der Vorlage – das Projekt braucht den Plugin-Ordner nicht
        _embed_svg(picture, sign_path)
        aspect = _svg_aspect(sign_path)
        size, pos = picture.sizeWithUnits(), picture.positionWithUnits()
        if not aspect or size.height() <= 0 or abs(size.width() / size.height() - aspect) < 0.01:
            continue
        width = size.height() * aspect
        picture.attemptMove(QgsLayoutPoint(pos.x() + size.width() - width, pos.y(), pos.units()))
        picture.attemptResize(QgsLayoutSize(width, size.height(), size.units()))


def _svg_aspect(path: str) -> float | None:
    """Breite / Höhe der SVG-Datei `path` nach ihrer viewBox, `None` wenn sie sich nicht lesen lässt."""
    try:
        view_box = _xml_root(path).attribute("viewBox", "")
        _, _, w, h = (float(v) for v in view_box.replace(",", " ").split())
    except (OSError, ValueError) as e:
        logger.warning("Taktisches Zeichen %s ohne lesbare viewBox: %s", path, e)
        return None
    return w / h if h > 0 else None


def _template_grids(map_item: QgsLayoutItemMap) -> dict:
    """Die Gitter der Toolbox-Vorlagen an `map_item`, nach Namen."""
    return {g.name(): g for g in map_item.grids().asList() if g.name() in GITTER_NAMEN}


def _apply_grid(layout: QgsPrintLayout, gitter: str) -> None:
    """Das gewählte Gitter einschalten, das andere aus. Vorlagen ohne dieses Gitter bleiben unberührt."""
    for map_item in _items_of_type(layout, QgsLayoutItemMap):
        grids = _template_grids(map_item)
        if gitter not in grids:
            continue
        for name, grid in grids.items():
            grid.setEnabled(name == gitter)


def _utm_crs(extent, crs) -> QgsCoordinateReferenceSystem:
    """ETRS89/UTM-Zone der Ausschnittsmitte, außerhalb Europas WGS 84/UTM."""
    wgs84 = QgsCoordinateReferenceSystem("EPSG:4326")
    center = QgsCoordinateTransform(crs, wgs84, QgsProject.instance()).transform(extent.center())
    zone = min(60, max(1, math.floor((center.x() + 180) / 6) + 1))
    if 28 <= zone <= 38 and center.y() >= 0:
        return QgsCoordinateReferenceSystem(f"EPSG:{25800 + zone}")
    return QgsCoordinateReferenceSystem(f"EPSG:{(32600 if center.y() >= 0 else 32700) + zone}")


def _apply_canvas_view(layout: QgsPrintLayout, canvas, scale: int | None = None, center=None) -> None:
    """Kartenausschnitt des Hauptfensters in die Hauptkarte übernehmen, in dessen UTM-Zone.

    Die Karte ist auch mit Lon/Lat-Gitter UTM-projiziert, damit der Maßstab stimmt.
    Vorlagen ohne Toolbox-Gitter (THW-Leitung, eigene) behalten KBS und – ohne `scale` – den
    Maßstab und werden nur auf die Mitte des Hauptfensters zentriert. Die Vorschau im Dialog
    (`print_area`) rechnet genauso.
    """
    maps = _items_of_type(layout, QgsLayoutItemMap)
    main_map = next((m for m in maps if m.id() == _MAIN_MAP_ID), None)
    grids = _template_grids(main_map) if main_map is not None else {}
    if not grids:
        _center_maps(maps, canvas, center)
        if scale:
            _apply_scale(layout, scale)
        return

    width_mm, height_mm = main_map.rect().width(), main_map.rect().height()
    planned = _canvas_area(canvas, width_mm, height_mm, scale, center) if width_mm > 0 and height_mm > 0 else None
    if planned is None:
        logger.warning("Kartenausschnitt konnte nicht übernommen werden")
        return
    utm, center, scale = planned

    for map_item in maps:
        map_item.setCrs(utm)
    if GITTER_UTMREF in grids:
        grids[GITTER_UTMREF].setCrs(utm)

    main_map.zoomToExtent(_rect_around(center, width_mm, height_mm, scale, _meters_per_unit(utm)))
    main_map.setScale(scale)


def _center_maps(maps: list, canvas, center: QgsReferencedPointXY | None = None) -> None:
    """Alle Karten (auch die Übersichten, deren Rahmen die Hauptkarte zeigt) auf `center` bzw. die
    Mitte des Hauptfensters schieben, jede in ihrem eigenen KBS und Maßstab."""
    for map_item in maps:
        c = _center_in(map_item.crs(), canvas, center)
        if c is None:
            logger.warning("Karte %s konnte nicht zentriert werden", map_item.id())
            continue
        extent = map_item.extent()
        half_w, half_h = extent.width() / 2, extent.height() / 2
        map_item.setExtent(QgsRectangle(c.x() - half_w, c.y() - half_h, c.x() + half_w, c.y() + half_h))

    # Die Markierung in den Übersichten (Übersichtsrahmen) folgt der Hauptkarte, solange sie mit ihr
    # verknüpft ist. Ging die Verknüpfung beim Laden verloren, bliebe sie an der alten Stelle stehen.
    main_map = next((m for m in maps if m.id() == _MAIN_MAP_ID), None)
    if main_map is None:
        return
    for map_item in maps:
        if map_item is main_map:
            continue
        for overview in map_item.overviews().asList():
            if overview.linkedMap() is None:
                logger.debug("Übersichtsrahmen in %s neu mit der Hauptkarte verknüpft", map_item.id())
                overview.setLinkedMap(main_map)
        map_item.invalidateCache()


def _apply_scale(layout: QgsPrintLayout, scale: int) -> None:
    """Maßstab der Hauptkarte setzen; die Mitte bleibt. Übersichten der THW-Leitung folgen per Ausdruck."""
    main_map = next((m for m in _items_of_type(layout, QgsLayoutItemMap) if m.id() == _MAIN_MAP_ID), None)
    if main_map is None:
        logger.warning("Vorlage ohne Hauptkarte: Maßstab 1:%s nicht gesetzt", scale)
        return
    main_map.setScale(scale)


def _apply_thw_grid_interval(layout: QgsPrintLayout) -> None:
    """Maschenweite und Beschriftung des Kilometergitters der THW-Vorlagen nach dem Maßstab der Hauptkarte."""
    main_map = next((m for m in _items_of_type(layout, QgsLayoutItemMap) if m.id() == _MAIN_MAP_ID), None)
    if main_map is None:
        return
    for grid in main_map.grids().asList():
        if grid.name() != _THW_KM_GRID:
            continue
        for prop in (
            QgsLayoutObject.DataDefinedProperty.MapGridIntervalX,
            QgsLayoutObject.DataDefinedProperty.MapGridIntervalY,
        ):
            grid.dataDefinedProperties().setProperty(prop, QgsProperty.fromExpression(_THW_KM_GRID_INTERVAL_EXPR))
        grid.setAnnotationExpression(_THW_KM_GRID_ANNOTATION_EXPR)
    # Die Karte wertet beim Aktualisieren auch die Ausdrücke ihrer Gitter aus
    main_map.refresh()


def _mgrs_label_distance_expr(min_mm: float) -> str:
    """Abstand d der Planquadrat-Beschriftung von der 100-km-Linie in Metern, mindestens `min_mm` auf dem Papier."""
    return (
        f"with_variable('_m', {min_mm:.3f} * @map_scale / 1000, coalesce(array_first(array_filter("
        "array(500, 1000, 2500, 5000, 10000, 25000), @element >= @_m)), 50000))"
    )


def _apply_mgrs_label_offset(layout: QgsPrintLayout) -> None:
    """Beschriftung der MGRS-Planquadrate mit maßstabsabhängigem Abstand zur 100-km-Linie (siehe oben)."""
    main_map = next((m for m in _items_of_type(layout, QgsLayoutItemMap) if m.id() == _MAIN_MAP_ID), None)
    if main_map is None:
        return
    for grid in main_map.grids().asList():
        if grid.name() not in _MGRS_LABEL_GRIDS:
            continue
        # Das Gitter unten/rechts stand in den Vorlagen fest auf EPSG:25832: In Zone 33 lagen seine Linien dann
        # in Zone-32-Koordinaten, die der Ausdruck als Zone 33 las („GD“ statt „UU“). Ohne KBS folgt es der Karte
        if grid.crs().isValid():
            logger.debug("MGRS-Gitter %s: KBS %s entfernt", grid.name(), grid.crs().authid())
            grid.setCrs(QgsCoordinateReferenceSystem())
        expression = grid.annotationExpression()
        if _MGRS_LABEL_OLD_CONDITION not in expression:
            continue
        text_format = grid.annotationTextFormat()
        size_mm = text_format.size()
        if text_format.sizeUnit() == Qgis.RenderUnit.Points:
            size_mm *= 25.4 / 72
        elif text_format.sizeUnit() != Qgis.RenderUnit.Millimeters:
            size_mm = 4.2  # 12 pt
        d = _mgrs_label_distance_expr(_MGRS_LABEL_EM * size_mm)
        props = grid.dataDefinedProperties()
        for interval, offset in (
            (QgsLayoutObject.DataDefinedProperty.MapGridIntervalX, QgsLayoutObject.DataDefinedProperty.MapGridOffsetX),
            (QgsLayoutObject.DataDefinedProperty.MapGridIntervalY, QgsLayoutObject.DataDefinedProperty.MapGridOffsetY),
        ):
            props.setProperty(interval, QgsProperty.fromExpression(f"2 * {d}"))
            props.setProperty(offset, QgsProperty.fromExpression(d))
        condition = f"abs((@grid_number%100000)-({d}))<1 or abs((@grid_number%100000)-(100000-({d})))<1"
        grid.setAnnotationExpression(expression.replace(_MGRS_LABEL_OLD_CONDITION, condition))
    main_map.refresh()


def _fix_scalebar_units(layout: QgsPrintLayout) -> None:
    """Maßstabsleisten in echten Einheiten (m, km) mit „Karteneinheiten je Einheit“ ≠ 1 berichtigen.

    QGIS rechnet die gemessene Breite schon in die Einheit um und teilt die Beschriftung dann noch einmal
    durch diesen Faktor: Die Vorlagen der THW-Leitung (km, Faktor 1000) beschrifteten 4 km als „0,004 km“.
    Der Faktor gehört nur zu Leisten in Karteneinheiten.
    """
    for bar in _items_of_type(layout, QgsLayoutItemScaleBar):
        if bar.units() != Qgis.DistanceUnit.Unknown and bar.mapUnitsPerScaleBarUnit() != 1:
            logger.debug("Maßstabsleiste %s: Faktor %s → 1", bar.id(), bar.mapUnitsPerScaleBarUnit())
            bar.setMapUnitsPerScaleBarUnit(1)
            bar.update()


# Die Vorlagen der THW-Leitung schalten zwischen Leiste in m und km um, indem sie die nicht gebrauchte per Ausdruck
# auf y = 1000 mm schieben: auf A0 (841 mm hoch) knapp unter das Blatt, wo sie im Layout-Editor zu sehen ist
_SCALEBAR_PARK_EXPR = re.compile(r"\s*if\((?P<hidden>.*),\s*1000\s*,\s*[\d.]+\s*\)\s*", re.S)


def _fix_scalebar_switch(layout: QgsPrintLayout) -> None:
    """Nicht gebrauchte Maßstabsleiste an ihrem Platz ausblenden (durchsichtig, kein Export) statt sie wegzuschieben."""
    for bar in _items_of_type(layout, QgsLayoutItemScaleBar):
        props = bar.dataDefinedProperties()
        position_y = props.property(QgsLayoutObject.DataDefinedProperty.PositionY)
        if not position_y.isActive() or position_y.propertyType() != Qgis.PropertyType.Expression:
            continue
        match = _SCALEBAR_PARK_EXPR.fullmatch(position_y.expressionString())
        if match is None:
            continue
        hidden = match["hidden"]
        logger.debug("Maßstabsleiste %s: ausgeblendet statt verschoben, wenn %s", bar.id(), hidden)
        props.setProperty(QgsLayoutObject.DataDefinedProperty.PositionY, QgsProperty())
        opacity = QgsProperty.fromExpression(f"if({hidden}, 0, 100)")
        props.setProperty(QgsLayoutObject.DataDefinedProperty.Opacity, opacity)
        props.setProperty(QgsLayoutObject.DataDefinedProperty.ExcludeFromExports, QgsProperty.fromExpression(hidden))
        bar.refreshDataDefinedProperty(QgsLayoutObject.DataDefinedProperty.AllProperties)


def _basemap_layers() -> list:
    """Eingeschaltete Hintergrundkarten: die der Gruppe aus dem Setup, sonst alle Raster- und Kachellayer.

    Vektorlayer zählen nie dazu, auch nicht in der Gruppe: Dort landet z. B. der Layer der
    taktischen Zeichen, wenn er angelegt wird, während die Gruppe im Layerbaum gewählt ist.
    """
    root = QgsProject.instance().layerTreeRoot()
    group = root.findGroup(GROUP_NAME_BASEMAPS)
    candidates = [n for n in root.findLayers() if n.isVisible() and not isinstance(n.layer(), QgsVectorLayer)]
    in_group = [n for n in candidates if group is not None and group.findLayer(n.layerId()) is not None]
    return [n.layer() for n in (in_group or candidates) if n.layer() is not None]


def _apply_overview_layers(layout: QgsPrintLayout) -> None:
    """Übersichtskarten nur mit Hintergrundkarte: Zeichen und Beschriftungen wären dort unlesbar groß."""
    basemaps = _basemap_layers()
    if not basemaps:
        return
    for map_item in _items_of_type(layout, QgsLayoutItemMap):
        if map_item.id() != _MAIN_MAP_ID and map_item.overviews().size() > 0:
            map_item.setLayers(basemaps)
            map_item.setKeepLayerSet(True)


def _fix_picture_paths(layout: QgsPrintLayout, search_dirs: list[str]) -> None:
    """Bilder der Vorlage finden und SVGs einbetten, damit das Projekt ohne Plugin-Ordner auskommt.

    Fehlende Bilder (relativ zum Projekt gedacht) werden in `search_dirs` gesucht, zuerst mit Unterordner.
    Gefundene SVGs landen als ``base64:`` im Bildelement – rendert in QGIS 3.44 und 4.2 wie die Datei und
    übersteht Speichern/Laden des Projekts. Andere Formate behalten ihren Pfad.
    """
    for picture in _items_of_type(layout, QgsLayoutItemPicture):
        current = picture.picturePath()
        if not current or current.startswith(_EMBEDDED_PREFIX):
            continue
        found = current if os.path.isfile(current) else _find_picture(current, search_dirs)
        if not found:
            logger.warning("Bild der Druckvorlage nicht gefunden: %s", current)
        elif found.lower().endswith(".svg"):
            _embed_svg(picture, found)
        elif found != current:
            picture.setPicturePath(found)


def _find_picture(current: str, search_dirs: list[str]) -> str | None:
    relative = current.replace("\\", "/")
    names = [os.path.basename(relative)] if os.path.isabs(relative) else [relative, os.path.basename(relative)]
    return next(
        (p for name in names for folder in search_dirs if os.path.isfile(p := os.path.join(folder, name))), None
    )


def _embed_svg(picture: QgsLayoutItemPicture, path: str) -> None:
    try:
        with open(path, encoding="utf-8") as f:
            text = f.read()
    except (OSError, UnicodeDecodeError) as e:
        logger.warning("Bild der Druckvorlage %s nicht einbettbar, Pfad bleibt: %s", path, e)
        picture.setPicturePath(path)
        return
    data = base64.b64encode(minify_svg(text).encode("utf-8")).decode("ascii")
    picture.setPicturePath(_EMBEDDED_PREFIX + data, _PICTURE_SVG)
