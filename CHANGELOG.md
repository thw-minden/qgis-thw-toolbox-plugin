# Changelog

## [2.3.1]

### Hinzugefügt
- **Einrasten an Punkten**: Beim Zeichnen von Linien und Gebieten sowie beim Ziehen ihrer Eckpunkte rastet der Eckpunkt an einem gesetzten Punkt ein (Kreis-Markierung); mit gedrückter Strg-Taste frei setzen
- **Einsatzort im Setup-Assistenten** wird bei OpenStreetMap gesucht: Die Karte zeigt nach dem Setup diesen Ort statt ganz Deutschland, und die UTM-Zone des Orts wird mit der gewählten verglichen (bei Abweichung Warnung mit „Zone übernehmen“); mehrere Treffer zur Auswahl. Ohne Internet bricht die Suche nach 4 s ab und das Setup läuft normal durch

- **Linienart für Linien und Pfeile**: In der Gestaltung lässt sich die Linie wie der Rand eines Gebiets durchgezogen, gestrichelt oder gepunktet darstellen (auch in Legende und Vorschau); ältere Linien bleiben durchgezogen

### Geändert
- **Druckvorlagen-Dialog**: „Automatisch“ nennt den Maßstab; der Druckausschnitt ist im Kartenfenster rot umrandet und lässt sich mit „Ausschnitt auf Karte anpassen“ verschieben
- **THW-Druckvorlagen**: Vorauswahl „THW A4 quer“, Maßstäbe bis 1 : 500 000, Bildmitte auch als UTMREF, Übersichtskarten 100- und 15-fach
- **Ebenen-Ansicht**: Die Gruppe „Objektplanung“ und ihre Layer werden eingeklappt angelegt

### Behoben
- **THW-Druckvorlagen**: km-Maßstabsleiste um Faktor 1000 falsch, auf A0 doppelt; km-Gitter folgt dem Maßstab, ohne 100-km-Ziffern; MGRS-Planquadrate unten/rechts außerhalb Zone 32 falsch; sie und die Gradzahlen überdecken den Rand nicht mehr; Legende: Zeichen der THW-Dienststellen nicht mehr riesig
- **Beschriftung von Linien und Gebieten im Druck**: Sie fehlte in Druckvorlagen im Maßstab 1 : 50 000 (bisher nur bis zu diesem Maßstab gezeigt); jetzt wie bei Punkten in jedem Maßstab. Bestehende Projekte werden beim Öffnen umgestellt, eigene Maßstabsgrenzen bleiben
- **QGIS 4.4**: Klick auf eine Linie oder ein Gebiet brach mit `AttributeError: … ICON_FULL_BOX` ab (Icon-Enum der Rubberbands nach `Qgis.RubberBandIconType` verschoben); veraltete Enum-Namen durch aktuelle ersetzt
- **Gestaltung in den Details**: Knopf und Popup sind bei niedriger DPI bzw. kleiner Schrift groß genug; der Menüpfeil überdeckt den Text nicht mehr, das Popup schneidet nach dem Wechsel zwischen Linie, Punkt und Text nichts mehr ab

## [2.3.0]

### Hinzugefügt
- **Setup-Assistent**: Die letzte Seite fragt die Angaben für die Druckvorlagen ab (Einsatz, Einsatzort, Ortsverband, Einheit, Kürzel, Bearbeiter) und teilt sie mit dem Druckvorlagen-Dialog
- **Maßstab der Hauptkarte wählbar** im Druckvorlagen-Dialog: automatisch, Empfehlung je Papierformat oder eigener Wert
- **Zeichen der Einheit** oben rechts in den Toolbox-Vorlagen wählbar: Unbemannte Luftfahrtsysteme, Zugtrupp oder keins
- **Texte und Punkte** in der Hotbar (Reihenfolge: Text, Punkt, Linie, Gebiet); Punkte optional mit Radius-Kreis
- **Gestaltung je Linie, Punkt und Text** in den Details: Farbe, Deckkraft, Linienbreite; Radius-Kreis wie ein Gebiet
- **Linien** mit Pfeilspitze am Anfang und/oder Ende, Punkte bearbeiten wie bei Gebieten
- **Hotbar-Icons** zeigen den gewählten Typ (erzeugt mit `scripts/build_planning_icons.py`)
- **Beschriftungen frei platzieren**: Beschriftung eines ausgewählten Texts, Punkts, einer Linie oder eines Gebiets verschieben, an den Ecken skalieren und daneben drehen (Shift: 15°); Rechtsklick „Beschriftung zurücksetzen“
- **Objektliste im Dock**: alle Texte, Punkte, Linien und Gebiete; Klick wählt aus und zeigt das Objekt
- **Messen**: beim Zeichnen Segmentlänge, Gesamtlänge bzw. Umfang und Fläche; je Objekt „Maße auf der Karte“ (Kantenlängen, Radius); Kreisfläche und -umfang in den Details
- **Maße einzeln anpassen**: Maß anklicken, verschieben und an den Ecken skalieren; Entf blendet es aus; Rechtsklick „Maße zurücksetzen“
- **Koordinaten**: Tabelle in den Details (UTMREF bzw. Breite/Länge eintippen, Punkte einfügen/löschen, kopieren); `$POS` in Texten und Punktbeschreibungen wird zur UTMREF; UTMREF am Mauszeiger beim Ziehen eines Punkts
- **Rückgängig / Wiederherstellen** in der Objektplanung mit Strg+Z bzw. Strg+Y (Strg+Umschalt+Z): Setzen, Zeichnen, Verschieben, Löschen, Punkte, Beschriftungen, Maße, Gestaltung, Koordinaten – auch taktische Zeichen (Setzen, Verschieben, Drehen, Größe, Beschriftung, Löschen, Duplizieren); bis zu 100 Schritte je Projekt. Wirkt mit Fokus auf der Karte und solange kein Layer im QGIS-Bearbeitungsmodus ist
- **Export für Drohnen** aus der Objektplanung: Auswahl als KMZ mit Bezeichnung und tatsächlicher Farbe (Gebiete mit Füllung bzw. nur Umriss) – im Rechtsklick-Menü, in den Details und im Dock; die ganze Objektplanung samt Beschriftungen, Maßen und taktischen Zeichen als eine MBTiles-Ebene
- **UTMREF-Genauigkeit** je Projekt in den Einstellungen: 10 m, 1 m oder 0,1 m – für Details, Tabellen und `$POS`; die Eingabe von Koordinaten nimmt jede Genauigkeit an (auch mit Nachkommastellen)
- **Adress-Suche** springt bei UTMREF bzw. Breite/Länge direkt zur Koordinate und markiert sie mit Fadenkreuz und pulsierendem Ring
- **Zelt PRZ 33** (aufblasbar, 6,02 × 5,60 m) im Katalog der Objektplanung

### Geändert
- **Toolbox und Objektplanung** liegen in der Werkzeugleiste nebeneinander und schalten zwischeneinander um; Hotbar und Auswahl bleiben dabei
- Nach einem Projektwechsel bleibt die Toolbox samt Hotbar eingeschaltet, wenn das neue Projekt taktische Zeichen hat; die Objektplanung früherer Versionen wird schon beim Öffnen umgestellt (Legende und Objektliste stimmen sofort)
- **Zelte auf der Karte** mit Kurznamen beschriftet (z. B. „SG30“, „PRZ33“, Feld `kurz` im Katalog); bestehende Zelt-Layer werden beim Öffnen umgestellt
- **Nordpfeil** aller Druckvorlagen kontrastreicher, mit „N“ an der Spitze
- Vorlagen der THW-Leitung und eigene Vorlagen öffnen auf der Mitte des Kartenfensters; der rote Rahmen der Übersichtskarten liegt über der Hintergrundkarte
- MBTiles-Zoomstufen-Dialog breit genug für Titel und Hinweis
- Gebietstypen: rot, gelb, blau – gefüllt oder ohne Füllung; Pfeiltypen heißen jetzt „Linie …“
- Gebiete ohne Bezeichnung tragen keine Beschriftung mehr – außer den früheren Typen (Einsatzabschnitt, Gefahrenbereich, Bereitstellungsraum, Absperrbereich): sie zeigen weiter ihren Typ, auch in der Zeichenerklärung
- **Legende der Objektplanung**: Punkte, Linien und Gebiete stehen mit ihrem Namen in der Zeichenerklärung, wenn er nicht auf der Karte steht (Beschriftung aus) – mit einem Symbol wie auf der Karte; Typnamen wie „Punkt rot“ entfallen
- Schriftgröße in den Details kompakter

### Entfernt
- Toolbar-Aktion „MGRS-Gitter temporär hinzufügen“ samt Gitter-Layer; UTMREF-Gitter gibt es weiterhin in den Druckvorlagen

## [2.2.2]

### Behoben
- **Portables Paket ohne Fahrzeuge und Dienststellen**: Der Export „Portables Paket“ nahm den Ordner `data/` nicht mit. Ein daraus installiertes Plugin hatte keinen Objektplanungs-Katalog (keine Zelte, Fahrzeuge wie GKW und MTW, Stromerzeuger, Leuchten), keine THW-Dienststellen und keine OV-Vorschläge im Druckvorlagen-Dialog

## [2.2.1]

2.2.0 wurde hochgeladen, vom Sicherheitsscan von plugins.qgis.org aber blockiert und nie freigegeben; 2.2.1 enthält alles Folgende.

> **Vor dem Update auf diese Version:** Das Update löscht noch den alten Plugin-Ordner samt `tmp/`. Deshalb vorher, mit der alten Version: offene Projekte speichern und Projekte mit Objektplanung einmal öffnen und **zweimal** speichern. Die alte Version trägt den Pfad `<projekt>_objektplanung.gpkg` erst beim zweiten Speichern in die Projektdatei ein; bis dahin zeigt sie auf das GeoPackage im `tmp/`-Ordner des Plugins.

### Hinzugefügt
- **Druckvorlagen der Toolbox A4/A3 quer** (`Toolbox_*.qpt`, im Dialog unter „THW Toolbox“; Schrift BundesSans), reduziert auf das Nötige und schwarz auf weiß ohne Flächenfüllungen: Titelleiste mit Bundeslogo, Kartentitel samt Einsatz/Ort und rechts dem taktischen Zeichen des Trupps UL (im Dialog abschaltbar); in der Karte Nordpfeil oben rechts und Maßstab unten links wie in den THW-Vorlagen, beide auf durchscheinendem Grund; alle übrigen Angaben in der Seitenleiste (Zeichenerklärung, eine Übersicht, Stand, Gitter, Herausgeber, Quellen)
  - **Gitter wählbar**: UTMREF (Maschenweite 10 m / 100 m / 1 km / 10 km je nach Maßstab) oder Lon/Lat in Dezimalgrad, jeweils mit Randbeschriftung; die Seitenleiste nennt das Gitter, den Linienabstand und die Koordinate der Kartenmitte als Lesebeispiel (`@thw_gitter`)
  - Kartenausschnitt und UTM-Zone werden beim Öffnen aus dem Kartenfenster übernommen, der Maßstab auf einen gängigen Wert aufgerundet
  - Neue Felder „Kartentitel“ (mit Vorschlägen) und „Einsatzort“ im Druckvorlagen-Dialog (`@thw_kartentitel`, `@thw_einsatzort`), im Projekt gespeichert; „Blatt“ (`@thw_blatt`) erscheint nur, wenn angegeben
  - Abfrage der Berechtigung für das Bundeslogo beim Öffnen (merkbar; alternativ „Ohne Logo öffnen“)
  - Erzeugt mit `scripts/build_print_templates.py`
- **Moderne Druckvorlagen A4/A3 quer** (`Toolbox_Modern_*.qpt`, im Dialog unter „THW Toolbox“ als „Modern …“) mit Kartenrand nach THW-Kartenkunde: oben Bundeslogo, Maßstab, Kartentitel mit Einsatz/Ort, Blattnummer; seitlich Zeichenerklärung, CAUTION-Hinweis, zwei Übersichten (150× / 25×) und maßstäblicher Planzeiger; unten Maßstabsbalken, Meridiankonvergenz, Herausgeber/Stand, Grenzen/Quellen; auch als A3 aus zwei A4-Blättern. Erzeugt mit `scripts/build_modern_print_templates.py`
- **Eigene Druckvorlagen**: „Eigene hinzufügen …“ im Druckvorlagen-Dialog übernimmt beliebige `.qpt`-Dateien in das QGIS-Profil (`thw_toolbox/druckvorlagen`, übersteht Plugin-Updates), „Entfernen“ löscht sie wieder; die Angaben aus dem Dialog stehen darin als Layout-Variablen bereit. Die Vorlagen sind nach „THW Toolbox“, „THW-Vorlagen“ und „Eigene Vorlagen“ gruppiert
- **Zeichenerklärung nach Wahl**: Die Legende zeigt nur, was auf die Grundkarte gezeichnet wurde (taktische Zeichen, Objektplanung, eigene Vektorlayer im Kartenausschnitt) – ohne Hintergrundkarten, Gitter-Layer, leere Gruppen und Gruppenüberschriften; Zeichennamen ohne Unterstriche. Einzelne Layer lassen sich im Dialog an- und abhaken (am Layer im Projekt gespeichert); „Legende aktualisieren“ im Designer baut sie nach Änderungen neu auf
  - **Button „Legende aktualisieren“** in einer eigenen Toolbar „THW Toolbox“ im Layout-Designer (weiterhin auch unter „Layout → Legende aktualisieren (THW Toolbox)“). Der Pfeil daneben öffnet ein Menü zum Einstellen: Layer an- und abhaken (wie im Druckvorlagen-Dialog), „Nur Inhalte des Kartenausschnitts“, „Überschriften“ (taktische Zeichen, Fahrzeuge, Gebiete … unter eigener Überschrift, am Layout gespeichert) und „Weitere Einstellungen …“ für die Legenden-Eigenschaften von QGIS; jede Änderung baut die Legende gleich neu auf
- Übersichtskarten der Druckvorlagen zeigen nur noch die Hintergrundkarte, nicht mehr Zeichen und deren Beschriftungen. Aus der Gruppe „Hintergrundkarten“ zählen dafür nur Raster- und Kachelkarten, Vektorlayer wie die taktischen Zeichen nicht
- **A3 aus zwei A4-Blättern**: Im Layout-Designer exportiert „Layout → Als A4-Blätter exportieren (PDF) …“ jedes Layout maßstabstreu als mehrseitiges A4-PDF zum Zusammenkleben (5 mm Druckrand, 10 mm Überlappung, Schnittlinie auf den Folgeblättern). Die Vorlage `Toolbox_A3_QUER_2xA4` (400 × 297 mm) passt genau auf zwei A4-Blätter hoch
- **THW-Drucklayouts A0–A4 quer** (THW-Standardvorlagen) in `templates/` inkl. Logo und Nordpfeil
- Druckvorlagen-Dialog fragt Ortsverband, Einheit, Bearbeiter und Einsatz ab; OV/Einheit/Bearbeiter werden in den Benutzereinstellungen, der Einsatz im Projekt gemerkt
- Keine Einstufung VS-NfD: eingestufte Inhalte dürfen mit QGIS nicht verarbeitet werden. Die Toolbox-Vorlagen tragen keine Kennzeichnung, die ausgeblendete VS-NfD-Kennzeichnung der THW-Vorlagen wird beim Laden entfernt
- Autovervollständigung für den Ortsverband aus `data/ovs.json` (670 OVs, Teilwortsuche)
- Platzhalter der Vorlagen werden zu Layout-Variablen (`@thw_ov`, `@thw_einheit`, `@thw_einheit_kurz`, `@thw_bearbeiter`, `@thw_einsatz`), nachträglich in den Layout-Eigenschaften änderbar
- **Objektplanung** (Dock + schwebende Hotbar unten auf der Karte, Paket `planning/`; Standardwerkzeug ist die Auswahl, Esc führt nach dem Platzieren dorthin zurück):
  - Zelte maßstabsgetreu platzieren (SG 300, SG 500, SG 20/30/50, Faltpavillons, eigenes Maß) inkl. gestrichelter Abspannung, Drehen per R / Strg+Mausrad / Rechtsklick; Mindestabstand wird geprüft und nur als Warnung gemeldet
  - **Fahrzeuge** maßstabsgetreu platzieren (GKW, MTW Sprinter, MTW T5/T6, MzKW, MzGW, FüKW, MLW, LKW-K, LKW Ladekran, WLF, Radlader, PKW, Anhänger u.a. – auch Anhänger Wechselbrücke 15 t) in Draufsicht mit Fahrerhaus bzw. Deichsel, dem passenden **THW-Fahrzeugzeichen** in der Mitte und eigenem Mindestabstand
  - **Raster**: Zelte/Fahrzeuge als Reihen × Spalten im Mindestabstand auf einen Klick setzen; das Raster gilt für einen Klick, danach wird wieder einzeln gesetzt
  - **Hilfslinien**: beim Platzieren und Verschieben an Kanten und Mitten benachbarter Zelte/Fahrzeuge (auch im Mindestabstand) einrasten; Strg hält das Einrasten an
  - **Bearbeiten im Figma-Stil** wie bei den taktischen Zeichen: blauer Rahmen mit Eckpunkten und Maß-Badge (bei mehreren gleich gedrehten Zelten/Fahrzeugen dreht der Rahmen mit), Hover-Umriss, Klick / Shift+Klick / Auswahlrahmen, Ziehen verschiebt (Badge zeigt den Abstand zum Nachbarn), an den Ecken ziehen dreht (Shift: 15°), Alt+Ziehen kopiert, Pfeiltasten schieben 0,5 m (Shift: 5 m), Entf löscht, R dreht, D dupliziert, Doppelklick / Enter bearbeitet die Bezeichnung, Rechtsklick-Menü
  - **Ein Cursor für alles**: Die Hotbar und das Auswahlwerkzeug gelten für taktische Zeichen und Objektplanung gemeinsam (sichtbar, sobald Toolbox oder Objektplanung offen ist). Ein Klick auf ein Zeichen wählt das Zeichen (Rahmen zum Skalieren/Drehen wie bisher), ein Klick auf ein Objekt das Objekt; rechts kommen dann die Details nach vorn. Auswahlrahmen und Shift+Klick erfassen Zeichen und Objekte gemischt – gemeinsam verschieben und löschen. Karte verschieben: mittlere Maustaste oder Leertaste
  - **Details zur Auswahl**: Der Tab „Details“ (ersetzt „Marker Details“; THW Toolbox, Details und Objektplanung liegen als Tabs übereinander) füllt bei jeder Auswahl die rechte Seitenleiste, beim Abwählen (Klick auf die freie Karte) kehrt der vorige Tab zurück – lagen die Details schon vorn, der zuletzt benutzte Tab von Symbolpalette bzw. Objektplanung. Ein Zeichen zeigt seine Einstellungen in Abschnitten (Position, Beschriftung, Darstellung, Maßstab); ein Objekt Typ, Bezeichnung, Maße bzw. Länge, Leistung oder Fläche, Position in UTMREF und Breite/Länge und bei Zelten/Fahrzeugen die Drehung, ein Gebiet die Koordinaten aller Eckpunkte („Eckpunkte kopieren“ legt sie tabellarisch in die Zwischenablage); mehrere eine Liste nach Typ mit Summen (Fläche, Länge, Leistung), ein Klick auf einen Eintrag wählt nur dieses Objekt. Bezeichnung für alle, Duplizieren, Drehen und Löschen stehen dort statt im Objektplanungs-Dock. Nach dem Ablegen aus Symbolpalette oder Objektplanung bleibt deren Tab vorn
  - **Drag & Drop**: Zelte, Fahrzeuge, Verteiler, Stromerzeuger und Leuchten lassen sich aus dem Dock direkt auf die Karte ziehen
  - **Gebiete** (Einsatzabschnitt, Gefahrenbereich, Bereitstellungsraum, Absperrbereich) und **Pfeile** (rot, blau, schwarz, grün) frei zeichnen, beschriften, verschieben und duplizieren, Pfeile auch drehen; Typen/Farben in `data/objektplanung.json`. **Punkte bearbeiten**: Ein ausgewähltes Gebiet ist direkt in der Punktbearbeitung (ohne Dreh- und Skaliergriffe, Ziehen im Gebiet verschiebt es, Klick daneben wählt dort aus, Esc beendet); Pfeile per Doppelklick, Hotbar oder Rechtsklick-Menü. Eckpunkte ziehen, auf den Kantenmitten neue Punkte herausziehen, Rechtsklick / Entf löscht einen Punkt
  - **Gebiete gestalten**: „Gestaltung“ in den Details öffnet ein Popup mit Muster (voll, Schraffur ╱ / ╲, Kreuzschraffur, waagerecht, Gitter, Punkte, ohne Füllung), Füllfarbe, Deckkraft, Randfarbe (auch ohne Rand), Randbreite und Linie (durchgezogen, gestrichelt, gepunktet); eigene Farben über „…“, „Wie Typ“ stellt die Darstellung nach Typ wieder her. Gilt auch für mehrere Gebiete auf einmal, dabei ändert sich nur die gewählte Angabe (neues Feld `gestaltung`, wird in bestehenden Projekten ergänzt; leer = nach Typ)
  - **Taktische Zeichen duplizieren**: Alt+Ziehen und D kopieren jetzt auch Zeichen (einzeln und in gemischter Auswahl); Zeichen lassen sich an den Ecken bis Größe 1 verkleinern (bisher 10)
  - **Hotbar abschaltbar**: Einstellungen → „Hotbar auf der Karte anzeigen“; die Werkzeuge bleiben im Dock erreichbar
  - **Beschriftung je Objekt schaltbar**: „Beschriftung auf der Karte“ in den Details bzw. „Beschriftung aus-/einblenden“ im Rechtsklick-Menü, auch für mehrere Objekte und Zeichen auf einmal (neues Feld `beschriftung`, wird in bestehenden Projekten ergänzt; leer = an)
  - **Taktisches Zeichen je Objekt schaltbar**: Fahrzeuge, Stromerzeuger und Leuchten mit oder ohne Zeichen – Checkbox „Taktisches Zeichen“ in den Details bzw. Eintrag im Rechtsklick-Menü, auch für mehrere auf einmal. Ohne Zeichen bleibt vom Fahrzeug die Grundfläche, von Stromerzeuger und Leuchte ein kleiner Punkt (neues Feld `zeichen`, wird in bestehenden Projekten ergänzt; leer = an). Neue Fahrzeuge kommen ohne Zeichen auf die Karte
  - **Schriftgröße je Objekt**: Feld „Schriftgröße“ (pt, Liste oder eintippen) in den Details, auch für mehrere Objekte und Zeichen auf einmal; bei unterschiedlichen Größen bleibt es leer (neues Feld `schriftgroesse`, leer = 8 pt)
  - Die Flächen-Kapazität (wie viele Zelte/Fahrzeuge passen in eine Fläche) ist vorerst nicht mehr über die Oberfläche erreichbar
  - **Stromversorgung**: Stromerzeuger (SEA 5/8/13 kVA, NEA 50/200 kVA) mit taktischem Zeichen, Leitungsroller 25 m / 50 m (fängt Stromerzeuger, Verteiler, Leuchten und Leitungsenden), Verteiler 16 A; lange Strecken werden automatisch in mehrere Trommeln aufgeteilt, Kupplungspunkte und Rest der letzten Trommel werden angezeigt
  - **Beleuchtung**: Flutlicht, LED-Strahler, Leuchtballone, Lichtmast mit taktischem Zeichen und ausgeleuchtetem Radius auf der Karte
  - Bilanz (Zelte/Zeltfläche, Fahrzeuge, Leitungslänge, Verteiler, Stromerzeuger, Beleuchtung) inkl. **Last je Stromerzeuger** über verbundene Leitungen und Hinweis auf nicht angeschlossene Leuchten
  - Speicherung in `<projekt>_objektplanung.gpkg` neben der Projektdatei; Katalog mit Maßen und Leistungen in `data/objektplanung.json`
- **Marker-Tabelle: Import aus CSV/Excel** (`.csv`, `.tsv`, `.xlsx`, `.ods`) mit Spalten-Zuordnung für Position (UTMREF, „Breite Länge“ oder getrennte Spalten), Beschriftung und Zeichen, Standard-Zeichen und Vorschau; unvollständige Zeilen bleiben als Entwurf in der Tabelle; „Vorlage speichern …“ legt eine Beispieltabelle zum Ausfüllen an
- **Auf eigenen Standort zoomen** (Toolbar-Button neben der Adresssuche): zeigt die eigene Position als blauen Punkt mit Genauigkeitskreis und zoomt dorthin; der Punkt läuft danach mit. Quelle ist ein in QGIS verbundener GPS-Empfänger (Ansicht → Bedienfelder → GPS-Informationen), sonst der Standortdienst des Systems (unter Windows WLAN-/IP-Ortung bzw. eingebautes GPS). Die Meldung nennt die Position in UTMREF samt Genauigkeit (mit „Kopieren“); bei verweigertem Zugriff führt „Einstellungen öffnen“ zu den Windows-Standorteinstellungen. Der Button rastet ein, solange der Standort angezeigt wird; ein erneuter Klick entfernt ihn wieder (bzw. bricht die Suche ab)
- **Einheitlicher Zeichen-Picker** für Symbolpalette, Auswahldialog (Marker-Tabelle, Import, Drohnenfoto) und Karte (`ui/symbol_picker.py`):
  - Reiter **Alle** (Standard), **Favoriten** und **Zuletzt verwendet**; die Kategorie grenzt in jedem Reiter ein, wer eine Kategorie wählt, landet unter „Alle“
  - **Kategorien wie in der bisherigen Symbolpalette** als Baum: Allgemein (u. a. Schadenskonten und Schadensstellen je gelb/rot/weiß), THW und Weitere Einheiten (Bundeswehr, Feuerwehr, Rettungswesen …, jeweils mit Einheiten, Fahrzeugen usw.); ein Klick auf einen Zweig zeigt alles darunter, neu geöffnet steht er auf „Alle Kategorien“. Im Popup auf der Karte und im Auswahldialog steht der Baum links neben dem Raster (Breite ziehbar, wird gespeichert), in der schmalen Symbolpalette klappt er aus dem Kategorie-Feld auf
  - **Favoriten**: Stern oben rechts an jedem Zeichen, Strg+D oder Rechtsklick auf ein Zeichen, für ein gesetztes Zeichen auch „Zu Favoriten hinzufügen“ unter der Vorschau in den Details; gelten in allen Projekten (QGIS-Benutzereinstellungen) und sofort in allen offenen Pickern
  - **Zuletzt verwendet**: gesetzte, gezogene und gewählte Zeichen, das neueste zuerst (max. 24); **Zuletzt gesucht** als Chips unter dem Suchfeld
  - **Bessere Suche**: immer in allen Kategorien (wie in der früheren Symbolpalette; ist das Suchfeld wieder leer, gilt die vorige Kategorie wieder), über Name, Kategorie und Organisation, beste Treffer zuerst (Name gleich → beginnt mit → Wortanfang), Favoriten bei Gleichstand vorn; Umlaute auch als ae/oe/ue (`fuehrungstrupp`)
  - **Rechtsklick auf die Karte** (Auswahlwerkzeug): auf freier Fläche öffnet sich der Picker am Mauszeiger, ein Klick setzt das Zeichen genau an die markierte Stelle; auf einem Objekt steht „Taktisches Zeichen hier hinzufügen …“ im Kontextmenü. Ist die Toolbox noch aus, wird sie dabei eingeschaltet
  - Symbolpalette: Doppelklick bzw. Enter setzt das Zeichen in die Kartenmitte; Ziehen auf die Karte wie bisher
- **Zeichen-Favoriten in der Hotbar**: Gleich nach der Auswahl liegen die Favoriten aus dem Zeichen-Picker (ohne Favoriten die zuletzt verwendeten Zeichen) als Kacheln mit Tasten-Badge 1–9, dahinter „Alle Zeichen …“ (Picker über der Hotbar)
  - Klick oder **Taste 1–9** nimmt das Zeichen in die Hand: Es hängt als Vorschau am Mauszeiger, ein Klick auf die Karte setzt es und führt zurück zur Auswahl (neues Zeichen ausgewählt), **Shift+Klick** setzt weitere; Esc oder Rechtsklick bricht ab, eine andere Ziffer wechselt das Zeichen
  - Kacheln lassen sich auch direkt auf die Karte ziehen; ist die Karte zu schmal, fallen hintere Kacheln weg, ihre Tasten gelten weiter
  - Ist die Toolbox noch aus (nur die Objektplanung offen), schaltet das Setzen sie ein

### Verbessert
- **QGIS 4 / Qt6**: Enums durchgehend mit Enum-Namen (`Qgis.LabelPlacement.Line`, `QgsLayoutItemMapGrid.BorderSide.Left` …), `QtPositioning` passend zur Qt-Version ohne festen PyQt5-/PyQt6-Import; geprüft in QGIS 3.44 und 4.2
- **Zeichen-Auswahl** (Icon-Picker): Namen werden vollständig und mehrzeilig angezeigt statt abgekürzt, das Raster füllt die ganze Breite, das gewählte Zeichen steht mit Kategorie unter dem Raster, Pfeiltasten im Suchfeld bewegen die Auswahl
- Symbolpalette ohne Ladedialog: Der Zeichen-Picker lädt Icons erst beim Anzeigen; der Reiter „Verwendet“ heißt jetzt „Auf der Karte“ (nicht zu verwechseln mit „Zuletzt verwendet“)
- Rechtsklick auf ein einzelnes taktisches Zeichen zeigt ein Kontextmenü (Duplizieren, Löschen)
- Zeichen-Raster: Bei manchen Fensterbreiten fiel die letzte Spalte weg
- Zeichen-Picker: größere Icons, Name zentriert in bis zu zwei Zeilen darunter; Zeichen lassen sich wieder aus dem Picker auf die Karte ziehen
- Marker-Tabelle hat ein eigenes Toolbar-Icon im Stil der übrigen
- **Einheitliche Legende**: jedes taktische Zeichen erscheint einmal, ungedreht und in fester Größe (max. Symbolgröße der Vorlage), unabhängig von Größe/Drehung auf der Karte (`layout/legend.py`)
- **Taktische Zeichen fehlten in der Legende**, wenn das Projekt nach dem Öffnen einer Druckvorlage zum ersten Mal (oder unter neuem Namen) gespeichert wurde: Beim Verschieben der GeoPackage neben die Projektdatei wurde der Zeichen-Layer durch einen neuen ersetzt – mit neuer Layer-ID, auf die die Legende nicht mehr zeigte, und in der gerade gewählten Gruppe des Layerbaums (z. B. „Hintergrundkarten“). Jetzt wird nur die Datenquelle umgestellt; Layer-ID, Platz im Layerbaum und Verweise aus Drucklayouts bleiben. Bereits betroffene Layouts: einmal „Legende aktualisieren“
- Der Layout-Designer öffnet sich aus dem Druckvorlagen-Dialog im Vordergrund statt hinter dem QGIS-Hauptfenster
- Hinweistexte in Docks und Dialogen sind auch im dunklen QGIS-Theme lesbar (Farbe richtet sich nach dem Theme statt fester Grautöne)
- **Hintergrund taktischer Zeichen im Popup**: statt der Checkbox „Weißer Hintergrund“ eine Schaltfläche mit Vorschau; im Popup Form (Kreis, Quadrat, abgerundet, Raute), Farbe (Vorgaben oder eigene), Deckkraft, Rand und Größe. Eckige Hintergründe drehen mit, bei Ankerpunkt am Rand sitzt der Hintergrund mittig hinter dem Zeichen. Gespeichert im neuen Feld `background`; vorhandene weiße Hintergründe bleiben erhalten
- **Schriftgröße des Labels je Zeichen**: in den Marker-Details (pt); ohne eigene Angabe gilt weiter die Größe aus den Einstellungen (neues Feld `label_size`)
- **Mitskalieren begrenzen**: bei „Mit Karte skalieren“ legen „Wächst bis“ und „Schrumpft bis“ Maßstäbe fest, über die hinaus das Zeichen beim Zoomen nicht mehr größer bzw. kleiner wird – mit Knopf für den aktuellen Maßstab; leer = unbegrenzt. Hintergrund und Klickfläche passen sich mit an (neue Felder `max_scale`, `min_scale`)
- **Setup in der richtigen Reihenfolge**: erst Hintergrundkarte (OSM), dann Koordinatensystem, dann auf Deutschland zoomen – im Assistenten (Seiten und Ausführung) wie im klassischen Setup. Karten hinzufügen ändert das Projekt-Koordinatensystem nicht mehr (in einem leeren Projekt hat OSM bisher die gewählte UTM-Zone durch EPSG:3857 ersetzt)
- **Neue Zeichen passen ins Kartenfenster**: Reingezogene bzw. gesetzte taktische Zeichen werden höchstens halb so breit wie das Kartenfenster (in einem sehr kleinen Fenster bis 30 mm), statt bei starkem Zoom die ganze Karte zu füllen. Ist ein mit der Karte skaliertes Zeichen kaum zu sehen (unter 3 mm), zoomt die Karte darauf, bis es etwa ein Zehntel der Fensterbreite einnimmt (`layer/canvas_fit.py`)
- **Projekte öffnen auch ohne das Plugin**: Objektplanung, THW-Dienststellen und Druckvorlagen hängen nicht mehr am Plugin-Ordner (die GeoPackages der taktischen Zeichen und der Objektplanung lagen schon neben der Projektdatei)
  - **Objektplanung**: Die taktischen Zeichen von Fahrzeugen, Stromerzeugern und Leuchten stecken eingebettet (`base64:`-Pfad, ohne die von Qt ignorierte Schrift) im Symbol statt als Pfad in den Plugin-Ordner. Layer älterer Projekte werden beim Übernehmen einmal umgestellt, die Beschriftung bleibt
  - **THW Dienststellen**: Die Daten aus `data/ovs.json` landen beim Hinzufügen als `<projekt>_dienststellen.gpkg` neben der Projektdatei (bei noch ungespeichertem Projekt zunächst im tmp-Ordner des QGIS-Profils; beim Speichern des Projekts zieht das GeoPackage neben die Projektdatei, auch bei „Speichern unter“), die Zeichen der Dienststellen eingebettet im Renderer
  - **Druckvorlagen**: Bundeslogo, THW-Logo, Nordpfeil, Planzeiger und Einheitenzeichen werden beim Laden einer Vorlage als SVG ins Layout eingebettet (rendert in QGIS 3.44 und 4.2 wie die Datei). Vorhandene Layouts älterer Projekte bleiben unverändert; wer sie unabhängig haben will, lädt die Vorlage neu
  - Das **MGRS-Gitter** („temporär hinzufügen“) bleibt bewusst ein Speicher-Layer, den QGIS nicht mit dem Projekt speichert; für den Druck haben die Toolbox-Vorlagen ein eigenes UTMREF-Gitter

### Behoben
- **Sicherheitsscan (Bandit B112)**: Die Zeichensuche fängt beim Umrechnen der Koordinaten nur noch `QgsCsException` statt jeder Exception ab
- **Ungespeicherte Projekte überstehen Plugin-Updates**: Marker, Objektplanung und Dienststellen eines noch nicht gespeicherten Projekts liegen im QGIS-Profil (`thw_toolbox/tmp`) statt im Plugin-Ordner, den QGIS bei jedem Update löscht. Dateien im alten `tmp/` des Plugin-Ordners bleiben unangetastet, damit gespeicherte Projekte, die noch darauf verweisen, weiter öffnen
- **Objektplanung nach dem ersten Speichern**: Die Projektdatei (`.qgz`) zeigte weiter auf das GeoPackage im tmp-Ordner statt auf `<projekt>_objektplanung.gpkg`, weil das zweite Speichern nach dem Umzug nicht in der Datei ankam. Die Objektplanung zieht jetzt wie Marker und Dienststellen schon beim Schreiben des Projekts um; das GeoPackage im tmp-Ordner wird danach gelöscht
- **„Speichern unter“ lässt die Marker des alten Projekts stehen**: Der Umzug konnte bisher das Marker-GeoPackage neben dem alten Projekt löschen; gelöscht wird nur noch die Datei aus dem tmp-Ordner
- **Fragezeichen statt Zeichen ab dem 51. taktischen Zeichen**: Der Renderer schrieb jedes Zeichen als Datei in einen Temp-Ordner des Plugins, der auf 50 Dateien gedeckelt war; die ältesten wurden noch während des Aufbaus gelöscht, und QGIS zeichnete sein Fragezeichen. Die Zeichen stecken jetzt eingebettet (`base64:`-Pfad) im Symbol und damit im Projekt: Projekte rendern auch ohne das Plugin, Temp-Dateien werden nicht mehr geschrieben, und die eingebettete Schrift der Katalog-SVGs (von Qt ohnehin ignoriert) bleibt weg; `svg_content` und damit das GeoPackage werden rund zwanzigmal kleiner. Bestehende Projekte werden beim Öffnen umgestellt (auch bei inaktiver Toolbox, Legenden der Layouts eingeschlossen) und sind nach dem Speichern eigenständig; leere `svg_content`-Felder älterer Zeichen werden aus dem Katalog nachgefüllt

### Entfernt
- Rückfallcode für QGIS vor 3.26/3.30 (Label-Platzierung, Bildformat, Geometrietyp); Mindestversion ist 3.44
- Drucklayout `templates/Einsatz.qpt`

## [2.1.1]

### Verbessert

- Stille `except Exception: pass`-Blöcke durch `logger.debug(...)` ersetzt (Bandit B110): Cleanup-Fehler hinterlassen jetzt nachvollziehbare Spuren im QGIS-Log, ohne den Hauptablauf zu unterbrechen
- Bandit-Annotationen (`# nosec B404/B603/B607`) für die „Reveal in File Manager"-Aufrufe in `export/portable_export.py` (OS-Standard-Befehle `explorer`/`open`/`xdg-open`, kein User-Input)

## [2.1.0]

### Hinzugefügt
- **Drohnen-Export - Ebenenlayer (MBTiles)** über `DjiMbtilesExporter` für Vektor-Layer mit konfigurierbarem Zoom-Bereich
- **MGRS-Gitter** als temporärer Memory-Linelayer in der UTM-Zone der Karte (`layout/mgrs_grid.py`)
- **UTM-Gitter** für Drucklayouts mit einstellbaren Intervallen (`layout/utm_grid.py`)
- **Symbolbibliothek-Import** (`tools/style_library.py`): mitgelieferte THW-SVGs werden in die QGIS-Standard-Stilbibliothek importiert (filter- und entfernbar)
- Neues SVG-Asset für Unbemannte Luftfahrtsysteme (UAS)
- Neues `layout`-Paket als Container für Gitter- und Stilfunktionen

## [2.0.4]

### Hinzugefügt
- **UTM-Gitter** zur Druckkarte hinzufügen (Menüpunkt; automatische Erkennung des passenden UTM-Streifens und Intervalls)
- **MGRS-Gitter** als temporären Layer (Toolbar-Icon + Menüpunkt; eigenes `mgrs.svg`-Icon)
- **Drohnen-Export - Flugrouten (KMZ/KML)** über `DjiKmlExporter` mit Layer-Auswahldialog
- **Drohnen-Export - Ebenenlayer (MBTiles)** über `DjiMbtilesExporter` mit konfigurierbarem Zoom-Bereich
- **Mehrfach-Layer-Export** mit Fortschrittsanzeige, Abbrechen-Funktion und Sammel-Fehlerbericht
- **Symbolbibliothek-Verwaltung** im Setup-Dialog: THW-Taktische Zeichen als QGIS-Stile importieren/entfernen (`tools/style_library.py`)
- Neues Symbol-Asset für Unbemannte Luftfahrtsysteme (UAS)

### Verbessert
- **Portable Export**: überarbeitete Installationsanleitung und robusteres Kopieren der Ressourcen
- Logging-Level beim Portable Export auf `ERROR` reduziert (weniger Rauschen)
- **Qt6 / QGIS-4-Kompatibilität** für Feldtypen: bevorzugt `QMetaType.Type`, fällt sauber auf `QVariant.Type` zurück (verhindert stilles Verschwinden des `Bool`-Feldes beim Schema-Aufbau)
- Migration auf `QgsVectorFileWriter.writeAsVectorFormatV2` → `V3`
- Klarere, sichtbare Fehlermeldungen bei Layer-Schema-Erweiterung sowie bei Memory- und GeoPackage-Layer-Erstellung (statt stillem Drop einzelner Felder)
- Menüeinträge gekürzt: „THW Toolbox Setup/Einstellungen“ → „Toolbox Setup/Einstellungen“

### Behoben
- Stille `addAttribute`-Fehler beim Schema-Update werden jetzt erkannt und gemeldet
- Layer-Erstellung schlägt mit klarer Meldung fehl, wenn erwartete Felder im neuen Memory- oder GeoPackage-Layer fehlen
- Korrigierte Bandit-Annotation (`# nosec B310`) für den Nominatim-Request

## [2.0.1]

### Hinzugefügt
- Nominatim-Suchdialog für Adress- und Ortssuche inklusive passender Icons
- `SetupDialog` für Projekt-Status-Prüfung und Installation von Basemaps
- `TemplateDialog` zur Auswahl und Öffnung mitgelieferter Drucklayout-Vorlagen
- Neues Drucklayout `templates/Einsatz.qpt` inkl. Logo-Asset
- `OriginPointWidget` zur Auswahl von Transformations-Ankerpunkten (in `FeatureDock` integriert)
- Neue Navigationsleiste und Marker-Liste im SVG-Dock für bessere Übersicht

### Verbessert
- Projekt-Struktur grundlegend reorganisiert (`__init__.py`-Dateien, Entfernung unbenutzter Module wie Dock, DragMapTool, LayerManager, DropEventFilter, SelectionTool)
- Maximale Icon-Größe in `ConfigDialog` und `FeatureDock` erhöht
- Rotations-Slider im `FeatureDock` für feinere Kontrolle überarbeitet (kleinere Tick-Intervalle)
- Qt6-Kompatibilität und Mindest-QGIS-Version auf 3.44 angehoben
- SVG-Dateien der Schadenskonten (gelb/rot/weiß) bereinigt - redundante Pfade entfernt
- Code-Struktur und Lesbarkeit durch mehrere Refactorings verbessert (inkl. Ruff-Lint/Format)

### Behoben
- `IdentifyTool` und `MoveTool` prüfen nun die Layer-Gültigkeit, um Laufzeitfehler bei ungültigem Layer zu vermeiden
- Label-Offset-Berechnung für präzisere Positionierung korrigiert

## [2.0]

### Hinzugefügt
- Einstellungs-Dialog für Plugin-Konfiguration
- Konfigurierbare Standardwerte für Icon-Erstellung (Größe, Kartenskalierung)
- Label-Einstellungen (Schriftgröße, Buffer-Größe, Labels ein-/ausschalten)

### Verbessert
- Refactoring der Settings-Verwaltung mit zentraler `PluginSettings`-Klasse
- Einheitenumrechnung für Label-Darstellung (Millimeter statt Punkte)

### Behoben
- Korrektur der Einheitenumrechnung (UM zu MM)
- Fix für Dialog-Ergebnisprüfung (`== Accepted` statt `is not Rejected`)
- Numerische Werte werden konsistent als Integer gespeichert

## [1.3]

### Verbessert
- Stabilität der Drag & Drop-Funktionalität
- Korrekturen bei der Größenanpassung von Symbolen
- Korrekturen bei der Symbol-Bearbeitung

## [1.2]

### Hinzugefügt
- Erweiterte Symbol-Bibliothek mit über 1000 taktischen Zeichen
- Unterstützung für weitere Organisationen (Zoll, Wasserrettung)
- Verbesserte Dokumentation mit Preview-GIF
- Detaillierte README mit Schnellstart-Anleitung

### Verbessert
- Performance-Optimierungen für große Symbol-Sammlungen
- Benutzerfreundlichkeit der Symbol-Suche
- Stabilität der Drag & Drop-Funktionalität
- Feature-Identifizierung und -Bearbeitung

### Behoben
- Fehlerbehebungen bei der Symbol-Platzierung
- Verbesserte Kompatibilität mit verschiedenen QGIS-Versionen
- Korrekturen bei der Größenanpassung von Symbolen

## [1.1]

### Hinzugefügt
- Export-Funktion für portable Pakete
- Erweiterte Labeling-Funktionalität
- Mehrsprachige Symbol-Suche (Deutsch/Englisch)
- Feature-Dock für detaillierte Symbol-Bearbeitung

### Verbessert
- Intelligente Größenanpassung basierend auf Zoom-Faktor
- Optimierte SVG-Caching-Mechanismen
- Verbesserte Projekt-Integration

## [1.0]

### Hinzugefügt
- Grundlegende Drag & Drop-Funktionalität für Symbole
- Symbol-Dock mit Kategorien-Navigation
- Automatische Layer-Erstellung (GeoPackage)
- Feature-Identifizierung durch Klick
- Symbol-Verschiebung per Drag & Drop
- Dynamische Größenanpassung mit Schieberegler
- Labeling-System für Symbol-Beschriftungen
- Umfangreiche Symbol-Bibliothek für:
  - THW (Technisches Hilfswerk)
  - Bundeswehr
  - Feuerwehr
  - Polizei
  - Rettungswesen
  - Katastrophenschutz
- Automatisches Speichern von Änderungen
- Projekt-Integration mit automatischer Dateiverwaltung
- SVG-Embedding für maximale Portabilität

### Technische Details
- GeoPackage-basierte Datenspeicherung
- Punkt-Feature-Geometrie
- Automatische CRS-Anpassung
- Performance-Optimierungen (Throttling, Caching, Lazy Loading)

## [0.1] - 2024-01-XX

### Hinzugefügt
- Erste Veröffentlichung des Plugins
- Grundlegende Drag & Drop-Funktionalität
- Feature-Identifizierung und -Bearbeitung
- Umfangreiche Symbol-Bibliothek
- Export-Funktionen für portable Pakete

