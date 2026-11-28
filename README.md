# FujiSim

Sony-RAW (ARW, A7 III) → Fujifilm-Looks mit den **Einstellungen der Fuji-Kamera** (Rezepte 1:1 übertragbar).

## Unterstützte Dateien
RAW (Sony ARW, Fuji RAF, DNG, CR2/CR3, NEF, ORF, RW2, PEF …) und normale Bilder (JPEG, PNG, TIFF, WebP, BMP; HEIC nur mit `uv add pillow-heif`).
Normale Bilder werden als sRGB gelesen (eingebettete Profile wie AdobeRGB/Display P3 werden umgerechnet), die Gamma-Kurve entfernt und dann
wie RAW-Daten behandelt. Sie haben aber schon eine Tonkurve und einen festen Weißabgleich: Film-Looks werden dadurch kontrastreicher/dunkler als bei RAW
(Belichtung ggf. anheben), und ausgebrannte Lichter lassen sich nicht zurückholen.

## Start
```bash
cd ~/Downloads/fujisim && uv sync
uv run fujisim                 # GUI (Dateien/Ordner per Drag & Drop)
```

Liegt das Projekt in einem iCloud-Ordner (z. B. Schreibtisch/Dokumente), versteckt macOS Dateien in `.venv` und legt Kopien an;
Python und Qt ignorieren sie dann. Abhilfe: die Umgebung außerhalb von iCloud ablegen, z. B. in `~/.zshrc`:
`export UV_PROJECT_ENVIRONMENT=$HOME/.venvs/fujisim`.

## Wie die Looks entstehen
- **Offizielle Fuji-LUTs** (`luts/*.cube`, F-Log2C → Rec.709): Provia, Velvia, Astia, Classic Chrome,
  Pro Neg. Std, Classic Neg., Eterna, Eterna Bleach Bypass, Reala Ace, Acros.
  Pipeline: Sony-RAW (ProPhoto, linear) → F-Gamut C → F-Log2 (Formel & Primärfarben aus dem
  Fujifilm-Datenblatt, 18 % Grau = Code 400) → LUT.
- **Näherungen** (kein LUT vorhanden): Neutral, Pro Neg. Hi, Nostalgic Neg., Monochrome.
- Anderer LUT-Ordner: Kopfleiste „LUT-Ordner…“ oder `FUJISIM_LUT_DIR`. Geparste LUTs liegen als Binär-Cache in `~/Library/Caches/fujisim/luts` (das Text-Parsen passiert nur einmal je Datei).
  Die LUTs gehören Fujifilm – nicht weitergeben.

## Kamera-Einstellungen
Film Simulation, Dynamic Range (DR100/200/400), Highlight/Shadow Tone (−2…+4, 0,5er-Schritte),
Color, Sharpness, Noise Reduction (−4…+4), Clarity (−5…+5), Grain Effect (Off/Weak/Strong + Small/Large),
Color Chrome Effect, Color Chrome FX Blue, White Balance (Auto/Daylight/Shade/Fluorescent/Incandescent/Kelvin)
mit WB Shift R/B (−9…+9), Acros-Filter, Monochromatic Color (WC/MG), Belichtungskorrektur.

**Rezept einfügen…** liest Text im Format von fujixweekly u. ä. („Highlight: +1“, „Grain Effect: Strong, Small“,
„White Balance: Auto, +2 Red & -5 Blue“ …). **Rezept kopieren** gibt die aktuellen Werte im selben Format aus.
Zusätze (nicht in der Kamera): Halation, Bloom, Vignette, Kontrast, Intensität, eigene LUT.

## Geometrie & Grundlagen
- **Zuschneiden** (Knopf oder Taste `R`): Rahmen an Ecken/Kanten ziehen, in der Mitte verschieben; Enter/Doppelklick = fertig.
  Seitenverhältnisse: Original, Frei, 1:1, 4:5, 3:2, 16:9 … (⇄ tauscht Hoch/Quer). Der Rahmen bleibt immer im Bild.
- **Gerade ausrichten** (Regler −45…+45°), **90° drehen**, **Spiegeln** horizontal/vertikal, „Zuschnitt & Drehung zurücksetzen“.
  Geometrie gilt pro Bild: sie wird weder von Presets noch von „Apply to all“ noch von „Zurücksetzen“ überschrieben.
- **Grundlagen**: Sättigung, Dynamik (Vibrance), Weiß, Schwarz.
- **Export-Dialog**: JPEG/PNG/TIFF, Qualität, Größe: Original, lange/kurze Kante, Breite, Höhe, Prozent oder „In Rahmen B × H“,
  optional „Nicht vergrößern“. Zuschnitt und Drehung werden mit exportiert.

## Graphen & Color Grading
- **Histogramm** (oben im Panel): RGB + Helligkeit des angezeigten Bildes; Dreiecke oben links/rechts warnen bei abgeschnittenen Tiefen/Lichtern.
- **Color Grading**: Farbräder für Schatten, Mitten, Lichter und Global (Farbton = Winkel, Sättigung = Abstand, Doppelklick = zurück)
  mit je einem Luminanz-Regler; **Überblendung** und **Balance** steuern Breite und Lage der Zonen.
- **Tonkurve**: Punktkurve für RGB sowie Rot/Grün/Blau einzeln. Klick = Punkt setzen, ziehen = verschieben, Rechtsklick/Doppelklick = löschen.
  Das Luma-Histogramm liegt hinter der Kurve.
- Räder und Kurven gehören zum Look: sie werden in Presets gespeichert (Zuschnitt/Drehung nicht).

## Presets
In der linken Leiste: Preset wählen (wendet es auf das aktuelle Bild an, Belichtung bleibt), **Speichern als…**
(fragt bei vorhandenem Namen nach, ob überschrieben wird), **Überschreiben** (ersetzt das gewählte Preset
durch die aktuellen Werte), **Löschen**. Presets liegen als JSON in `presets/` (`FUJISIM_PRESET_DIR` ändert den Ort).
Beim ersten Start werden 12 Rezepte von fujixweekly.com angelegt (Quelle/Hinweise stehen als Tooltip):
Fujicolor 100 Industrial, Kodak Gold Max 400 (Expired), Pushed Analog, Appalachian Negative, Kodak Vision3 250D v2,
1971 Kodak, Nostalgic Americana, California Summer, Reala Ace (X-T5), Kodak Pro 400, Provia Positive, CineStill 800T.
Gelöschte Start-Presets kommen nicht zurück; `uv run python -m fujisim.presets --reset` legt sie neu an.
CLI: `--preset "Kodak Pro 400"`.

**Apply to all** überträgt alle Einstellungen auf alle geladenen Bilder
(Checkbox: Belichtung & Weißabgleich pro Bild behalten).

## Batch
```bash
uv run python -m fujisim.cli ordner/ -o out/ --recipe rezept.txt
uv run python -m fujisim.cli foto.ARW --sim "Classic Chrome" --preset preset.json
```

## Kalibrierung gegen echte Fuji-Dateien (Details: `calibration/RESULTS.md`)
- **Kamera-Belichtung (fest):** Die Fuji-Engine skaliert RAW → Szene mit einer Konstanten statt pro Bild (gemessen
  an 13 X-T2-RAFs: +1,12 EV, Streuung 0,04). Dieselbe Logik gilt für Sony (+1,04 EV). Die App nutzt jetzt diese feste
  Skalierung inkl. ISO-Regel (erweiterter ISO = eine Blende weniger) statt einer Bild-Auto-Belichtung.
  Helle Szenen bleiben hell, dunkle dunkel – wie bei der Kamera. Abweichung zum Sony-JPEG: 25,9 → 8,2 (von 255).
- **Classic Chrome:** Die offiziellen Video-LUTs weichen vom Foto-Rendering ab. Eine aus 10 Bildern gelernte Korrektur
  senkt den Farbfehler auf unbekannten Bildern von dE 7,2 auf 5,6.
- **Effekte gemessen** an fujixweekly-Vergleichsbildern (gleiche Szene Off/Weak/Strong): Grain, Color Chrome Effect,
  FX Blue. Meine ersten Schätzwerte waren 3–4× zu stark (Grain) bzw. 2× (Color Chrome); jetzt stimmen sie mit den
  Messungen überein (`calibration/RESULTS.md`).
- **Noch nicht kalibriert** (keine Referenzbilder): Clarity, Highlight/Shadow Tone, DR200/400, Color, WB-Shift,
  Sharpness/NR und alle Looks außer Classic Chrome/Provia. Diese sind bewusst mild eingestellt.

## Was exakt ist und was Näherung
- **Exakt:** Look-Kurven/Farben der Simulationen (offizielle LUTs), F-Log2/F-Gamut-C-Mathematik.
- **Näherung:** Die Wirkung der Zahlenwerte (Highlight/Shadow Tone, Color, Clarity, Sharpness, NR, Grain,
  Color Chrome, DR200/400, WB-Presets in Kelvin, WB Shift) – Fuji veröffentlicht diese Kurven nicht.
  Skalen und Namen sind identisch, die Stärke ist nach Augenmaß abgestimmt (siehe `core/pipeline.py`).
- Sony-Sensor ≠ Fuji-Sensor, Belichtung wird per Auto-Belichtung geschätzt: Feintuning per Belichtungskorrektur.

## Performance / Speicher (Kernsystem)
- **Genau ein Bild im Speicher** (`ImageSession`): beim Wechsel wird das vorige freigegeben. Der Filmstreifen
  nutzt nur die eingebetteten JPEG-Vorschauen der RAWs.
- **Ausschnitts-Rendering:** gerendert wird nur der sichtbare Bereich in Bildschirmauflösung. Je nach Zoom wird
  die passende Pyramidenstufe (1/1, 1/2, 1/4 …) gelesen: Fit = schnell, 100 % und mehr = echte Pixel.
  Mausrad = Zoom, Ziehen = Verschieben, Doppelklick oder `1` = 100 %, `0` = Fit.
- Beim Laden ist das Bild sofort (halbe Auflösung) bearbeitbar. Danach kommt in ~0,5 s ein schnelles Vollbild (bilineares Demosaicing),
  damit Zoomen sofort geht; die echte Entwicklung (3–15 s) läuft in einem **eigenen Unterprozess mit niedriger Priorität** und halber Kernzahl
  und blockiert weder Oberfläche noch Rendering. Das Ergebnis liegt im Platten-Cache (`~/Library/Caches/fujisim/raw`, max. 8 GB, ältestes
  fliegt zuerst raus; `FUJISIM_NO_CACHE=1` schaltet ihn ab): erneutes Öffnen und Export sind sofort da, und das nächste/vorherige Bild wird
  im Leerlauf vorentwickelt.
- Bei starkem Zoom (> 2×) wird der Kontextrand für Unschärfe-Effekte auf den Wert von 2× begrenzt (gemessen: ≤ 1 Stufe Abweichung),
  sonst würden bei 8× ~80 MP für 1 MP Sichtbares gerechnet.
- Während des Ziehens an Reglern/Zoom wird in reduzierter Qualität gerendert, danach in voller.
- Pixelarbeit läuft in parallelen numba-Kernen; Export arbeitet kachelweise (geringer Speicherbedarf).

## Oberfläche
Aufbau (Layout und Stil angelehnt an greycard.org, ohne dessen Funktionen): Kopfleiste · links Bibliothek-Filter, Presets und Aktionen ·
in der Mitte das Bild · rechts Histogramm und Reiter **Look**, **Entwickeln**, **Effekte**, **Geometrie**, **Lokal**, **Retusche** ·
unten der Filmstreifen. Die Reiter werden erst beim ersten Öffnen aufgebaut (kurze Startzeit).
- **Rückgängig/Wiederholen** (Strg/Cmd+Z, +Shift): pro Bild, Reglerziehen zählt als ein Schritt.
- **Zahlen eintippen:** Die Zahl neben jedem Regler anklicken, Wert tippen, Enter = übernehmen, Esc = verwerfen (Werte außerhalb des Bereichs werden begrenzt; Komma oder Punkt).
- **Halation/Bloom:** Der Regler (0–100) deckt den gespeicherten Bereich 0–0,05 ab – früher 1 entspricht jetzt 20. Gespeicherte Werte und Presets bleiben unverändert.
- **Vorher ansehen:** `V` gedrückt halten zeigt das Bild vor allen Bearbeitungen (Neutral-Look; Belichtung, Weißabgleich und
  Zuschnitt/Drehung bleiben, damit der Ausschnitt nicht springt). Loslassen = zurück. Derselbe Effekt: Knopf „Vorher“ links.
- **Ohne Effekte:** `E` gedrückt halten schaltet alle Effekte des Reiters „Effekte“ ab (Filmkorn, Halation, Bloom, Vignette, Altes Objektiv); Look, Farbe und Licht bleiben. Loslassen = zurück. `V` hat Vorrang, wenn beide gehalten werden.
- **↑/↓** schalten das zuletzt benutzte Auswahlmenü durch (←/→ wechseln das Bild).
- **Licht**: Lichter-/Schatten-Regler (lokal, Maske aus unscharfer Helligkeit). **HSL-Mixer** (8 Farbbänder: Farbton/Sättigung/Luminanz).
- **Weißabgleich**: Pipette (`W`, Größe wählbar), **Auto** (Grau-Welt), Modus „Custom“.
- **Rauschen**: Farbrauschen (wavelet-basiert, wie darktable „astrophoto denoise“), Helligkeitsrauschen, Hot-Pixel. Export misst das Rauschen global (nicht je Kachel).
- **Objektiv (manuell)**: Vignettierung, Verzeichnung, Farbsäume. (Keine Lensfun-Datenbank eingebunden.)
- **Altes Objektiv** (Reiter Effekte): simuliert Fehler alter Linsen – **Randunschärfe** (zum Rand und in die Ecken zunehmend, Mitte bleibt scharf), **Swirl** (Drehunschärfe des Hintergrunds um die Bildmitte, wie bei Helios-Objektiven) und eine **leichte Vignette**. Wirkt im linearen Licht, relativ zur Bildgröße (Vorschau, Zoom und Export sehen gleich aus).
- **Lokal**: Verlaufs-, Radial-, Ellipsen- und Pinselmasken (**Duplizieren** kopiert die gewählte Maske leicht versetzt) mit Belichtung/Temperatur/Tint/Sättigung. **Retusche**: Stempel (Heilen/Klonen, `S`).
  Masken und Stempel gelten pro Bild (nicht in Presets / „Apply to all“).
- **Filmstreifen**: Sterne (Strg/Cmd+0…5, 0 = löschen), Pick `P`, Ablehnen `X`, Entf = in `_TRASH`, Filter. Mehrfachauswahl + „Auf Auswahl“, Kopieren/Einfügen (Strg/Cmd+Shift+C/V).
- **Sidecar** `<Bild>.fujisim.json`: Bearbeitung und Bewertung wandern mit dem Bild.
- **Ansicht**: Vorher/Nachher-Teilung (`\`), Clipping-Warnung (`J`), 100 %-Lupe (`1`), Hell/Dunkel, Tastenkürzel (`F1`).
- **Export**: Warteschlange (mehrere Aufträge nacheinander, Abbrechen), Dateiname-Vorlage (`{name} {sim} {n} {date}`), Export-Presets, Farbraum sRGB / Display P3 / Adobe RGB mit eingebettetem ICC-Profil.

## Projektstruktur
```
fujisim/
  core/    Bildverarbeitung ohne Qt: settings, color (Matrizen, Luma), looks (parametrische Filme), luts (.cube + Cache),
           kernels (numba), pipeline (process_region), session (Pyramide, Ausschnitt-Rendering), raw_io, icc,
           stages/ (tone-Kurven in pipeline; local: Masken/HSL/Objektiv, denoise, effects, grading, geometry)
  files/   Dateiformate ohne Qt: presets, recipe, naming, export (kachelweise), store (Sidecar + QSettings), default_presets
  ui/      Oberfläche: window (Zusammensetzung + Kürzel), document (Undo, Übertragen, Vorher), editor (Bearbeitungslogik),
           renderer (Laden/Rendern), library (Dateien, Filter, Papierkorb, Sitzung), exporting, panels (Reiter), theme,
           widgets/ (Bildansicht, Histogramm, Kurve, Farbrad, Filmstreifen, Abschnitt, Export-Dialog)
  cli.py   Batch-Export
tests/     test_core, test_document, test_golden (Farb-Pipeline gegen gespeicherte Referenzbilder, ±1 LSB)
```
- **Startzeit:** scipy und numba werden erst beim ersten Rendern geladen (numba-Kernel wärmen im Hintergrund vor); Fuji-LUTs werden nur
  geparst, wenn ein Look sie braucht – die Verfügbarkeit prüft nur, ob die Datei existiert.
- **Regression:** `tests/make_golden.py` erzeugt die Referenzen (nur bewusst ausführen, wenn sich Farben absichtlich ändern).
- Tests: `uv run python -m pytest tests -q`
