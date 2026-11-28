"""Export-Dialog: Format, Qualitaet, Groesse, Farbraum."""
from __future__ import annotations

from PySide6.QtWidgets import (
    QCheckBox,
    QComboBox,
    QFormLayout,
    QHBoxLayout,
    QLabel,
    QDialog,
    QDialogButtonBox,
    QSpinBox,
    QLineEdit,
)
from ...core import icc
from ...files import naming
from ...files.export import resize_zoom


class ExportDialog(QDialog):
    """Format, Qualitaet und Groesse (Resize) fuer den Export."""
    MODES = [("Originalgröße", None), ("Lange Kante (px)", "long"), ("Kurze Kante (px)", "short"),
             ("Breite (px)", "width"), ("Höhe (px)", "height"), ("Prozent", "percent"), ("In Rahmen B × H (px)", "fit")]

    def __init__(self, parent, qs, size):
        super().__init__(parent)
        self.setWindowTitle("Exportieren")
        self.size_px = size
        form = QFormLayout(self)
        self.fmt = QComboBox()
        self.fmt.addItems(["JPEG", "PNG", "TIFF"])
        self.quality = QSpinBox()
        self.quality.setRange(1, 100)
        self.mode = QComboBox()
        self.mode.addItems([m[0] for m in self.MODES])
        self.v1, self.v2 = QSpinBox(), QSpinBox()
        for sp in (self.v1, self.v2):
            sp.setRange(1, 100000)
        self.noup = QCheckBox("Nicht vergrößern")
        self.info = QLabel("")
        self.info.setStyleSheet("color:palette(mid)")
        row = QHBoxLayout()
        row.addWidget(self.v1)
        row.addWidget(QLabel("×"))
        row.addWidget(self.v2)
        self.preset = QComboBox()
        self.preset.addItems(["– eigene Einstellung –"] + [p[0] for p in self.PRESETS])
        self.preset.activated.connect(self._apply_preset)
        self.cs = QComboBox()
        self.cs.addItems(icc.SPACES)
        self.tpl = QLineEdit()
        self.tpl.setToolTip("Platzhalter: {name} {sim} {n} {date}")
        self.overwrite = QCheckBox("Vorhandene Dateien überschreiben")
        form.addRow("Export-Preset", self.preset)
        form.addRow("Format", self.fmt)
        form.addRow("JPEG-Qualität", self.quality)
        form.addRow("Größe", self.mode)
        form.addRow("Wert", row)
        form.addRow(self.noup)
        form.addRow("Farbraum", self.cs)
        form.addRow("Dateiname", self.tpl)
        form.addRow(self.overwrite)
        form.addRow(self.info)
        bb = QDialogButtonBox(QDialogButtonBox.Ok | QDialogButtonBox.Cancel)
        bb.accepted.connect(self.accept)
        bb.rejected.connect(self.reject)
        form.addRow(bb)
        try:
            self.fmt.setCurrentText(qs.value("exp_fmt", "JPEG"))
            self.quality.setValue(int(qs.value("exp_q", 95)))
            self.mode.setCurrentIndex(int(qs.value("exp_mode", 0)))
            self.v1.setValue(int(qs.value("exp_v1", 2048)))
            self.v2.setValue(int(qs.value("exp_v2", 2048)))
            self.noup.setChecked(str(qs.value("exp_noup", "true")).lower() == "true")
            self.cs.setCurrentText(qs.value("exp_cs", "sRGB"))
            self.tpl.setText(qs.value("exp_tpl", naming.DEFAULT))
            self.overwrite.setChecked(str(qs.value("exp_ow", "false")).lower() == "true")
        except (ValueError, TypeError, OSError):   # korrupte/fehlende QSettings -> sinnvolle Defaults
            self.quality.setValue(95)
            self.noup.setChecked(True)
        self._qs = qs
        for w in (self.mode, self.v1, self.v2, self.noup):
            (w.currentIndexChanged if isinstance(w, QComboBox) else w.valueChanged if isinstance(w, QSpinBox)
             else w.toggled).connect(self._update)
        self.fmt.currentTextChanged.connect(lambda t: self.quality.setEnabled(t == "JPEG"))
        self.quality.setEnabled(self.fmt.currentText() == "JPEG")
        self._update()

    # Name, Format, Qualitaet, Groesse-Modus, Wert1, Wert2, Farbraum
    PRESETS = [("Web (2048 px, JPEG 85)", "JPEG", 85, 1, 2048, 2048, "sRGB"),
               ("Instagram 4:5 (1080 × 1350)", "JPEG", 90, 6, 1080, 1350, "sRGB"),
               ("Druck (Original, TIFF, Adobe RGB)", "TIFF", 95, 0, 2048, 2048, "Adobe RGB (1998)"),
               ("Archiv (Original, JPEG 98, Display P3)", "JPEG", 98, 0, 2048, 2048, "Display P3")]

    def _apply_preset(self, i):
        if i <= 0:
            return
        _n, fmt, q, mode, v1, v2, cs = self.PRESETS[i - 1]
        self.fmt.setCurrentText(fmt)
        self.quality.setValue(q)
        self.mode.setCurrentIndex(mode)
        self.v1.setValue(v1)
        self.v2.setValue(v2)
        self.cs.setCurrentText(cs)

    def options(self):
        kind = self.MODES[self.mode.currentIndex()][1]
        resize = None if kind is None else (("fit", self.v1.value(), self.v2.value()) if kind == "fit"
                                            else (kind, self.v1.value()))
        return dict(fmt={"JPEG": "jpg", "PNG": "png", "TIFF": "tif"}[self.fmt.currentText()],
                    quality=self.quality.value(), resize=resize, no_upscale=self.noup.isChecked(),
                    colorspace=self.cs.currentText(), template=self.tpl.text(), overwrite=self.overwrite.isChecked())

    def _update(self, *_):
        kind = self.MODES[self.mode.currentIndex()][1]
        self.v1.setEnabled(kind is not None)
        self.v2.setVisible(kind == "fit")
        ow, oh = self.size_px
        if ow:
            z = resize_zoom(ow, oh, self.options()["resize"])
            if self.noup.isChecked() and z > 1:
                z = 1.0
            self.info.setText(f"Aktuelles Bild: {ow} × {oh} px  →  {max(1, round(ow * z))} × {max(1, round(oh * z))} px")

    def accept(self):
        try:
            self._qs.setValue("exp_fmt", self.fmt.currentText())
            self._qs.setValue("exp_q", self.quality.value())
            self._qs.setValue("exp_mode", self.mode.currentIndex())
            self._qs.setValue("exp_v1", self.v1.value())
            self._qs.setValue("exp_v2", self.v2.value())
            self._qs.setValue("exp_noup", self.noup.isChecked())
            self._qs.setValue("exp_cs", self.cs.currentText())
            self._qs.setValue("exp_tpl", self.tpl.text())
            self._qs.setValue("exp_ow", self.overwrite.isChecked())
        except OSError:   # QSettings-Backend nicht schreibbar -> Einstellungen werden diesmal nicht gemerkt
            pass
        super().accept()
