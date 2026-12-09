"""FixLoop desktop app: pick a project, press Run, watch it live, decide.

The fix itself runs in a separate process (the same fixloop command line,
driven by the app), so the window never freezes, output streams line by line,
and Stop can always end it.
"""

from __future__ import annotations

import html
import json
import os
import re
import shutil
import sys
import time
import zipfile
from pathlib import Path

from PySide6.QtCore import QProcess, QProcessEnvironment, QSettings, Qt, QUrl
from PySide6.QtGui import QAction, QColor, QDesktopServices, QFont, QIcon, QTextCursor
from PySide6.QtWidgets import (
    QApplication, QCheckBox, QComboBox, QDialog, QDialogButtonBox, QFileDialog, QFormLayout,
    QFrame, QGridLayout, QGroupBox, QHBoxLayout, QHeaderView, QInputDialog, QLabel, QLineEdit,
    QMainWindow, QMessageBox, QPlainTextEdit, QPushButton, QSplitter, QTableWidget,
    QTableWidgetItem, QTabWidget, QTextBrowser, QVBoxLayout, QWidget,
)

from . import keys

APP_NAME = "FixLoop"
FROZEN = getattr(sys, "frozen", False)
HERE = Path(sys.executable).parent if FROZEN else Path(__file__).resolve().parents[2]

STAGES = ["Find", "Fix", "Verify", "Approve"]
VERDICT_STYLE = {
    "ready_for_review": ("#1b7f3b", "READY FOR REVIEW", "Every check passed. Read the changes, then accept or reject."),
    "needs_attention": ("#b26a00", "NEEDS ATTENTION", "Every check passed, with caveats to read before accepting."),
    "blocked": ("#b3261e", "BLOCKED", "A check failed. Accepting needs a reason (override)."),
    "escalated": ("#5f6368", "ESCALATED TO A PERSON", "Nothing could be fixed and proven. The report explains why."),
    "baseline_red": ("#5f6368", "BASELINE FAILING", "The project's own tests fail before any change; nothing can be proven."),
    "nothing_to_do": ("#1b7f3b", "NOTHING TO FIX", "No vulnerable pinned dependencies were found."),
}
PROVIDERS = [("Automatic (best available)", ""), ("Groq, then Gemini if busy", "groq,gemini"),
             ("Groq only", "groq"), ("Gemini only", "gemini"), ("Anthropic (Claude)", "anthropic")]


def cli_command() -> tuple[str, list[str]]:
    """How to start the fixloop command line from the app."""
    if FROZEN:
        return sys.executable, ["--cli"]
    return sys.executable, ["-m", "fixloop"]


class KeysDialog(QDialog):
    """Save API keys without typing environment commands. Existing values are never shown."""
    def __init__(self, parent=None):
        super().__init__(parent)
        self.setWindowTitle("AI keys")
        self.setMinimumWidth(520)
        lay = QVBoxLayout(self)
        lay.addWidget(QLabel("Keys are saved in your Windows user settings, on this computer only.\n"
                             "Leave a field empty to keep the saved key. They are needed only for\n"
                             "the optional AI step that writes code fixes."))
        form = QFormLayout()
        self.fields: dict[str, tuple[QLineEdit, QCheckBox]] = {}
        for name, label in keys.KEYS:
            row = QHBoxLayout()
            edit = QLineEdit()
            edit.setEchoMode(QLineEdit.Password)
            edit.setPlaceholderText("saved - type to replace" if keys.is_set(name) else "not set")
            remove = QCheckBox("remove")
            remove.setEnabled(keys.is_set(name))
            row.addWidget(edit)
            row.addWidget(remove)
            form.addRow(f"{label}:", row)
            self.fields[name] = (edit, remove)
        lay.addLayout(form)
        links = QLabel('Get keys: <a href="https://console.groq.com/keys">Groq</a> · '
                       '<a href="https://aistudio.google.com/app/apikey">Gemini</a> · '
                       '<a href="https://console.anthropic.com/settings/keys">Anthropic</a>')
        links.setOpenExternalLinks(True)
        lay.addWidget(links)
        bb = QDialogButtonBox(QDialogButtonBox.Save | QDialogButtonBox.Cancel)
        bb.accepted.connect(self.save)
        bb.rejected.connect(self.reject)
        lay.addWidget(bb)

    def save(self):
        try:
            for name, (edit, remove) in self.fields.items():
                if remove.isChecked():
                    keys.save(name, None)
                elif edit.text().strip():
                    keys.save(name, edit.text())
        except OSError as exc:
            QMessageBox.warning(self, "Could not save", str(exc))
            return
        self.accept()


class MainWindow(QMainWindow):
    def __init__(self):
        super().__init__()
        self.settings = QSettings(APP_NAME, APP_NAME)
        self.proc: QProcess | None = None
        self.mode = ""              # "run" | "scan" | "decide"
        self.run_dir: Path | None = None
        self.started = 0.0
        self.setWindowTitle(f"{APP_NAME} - find, fix and prove security fixes")
        self.resize(1280, 820)
        self.setAcceptDrops(True)
        self._build()
        self._check_tools()

    # ------------------------------------------------------------------ UI
    def _build(self):
        mb = self.menuBar()
        m = mb.addMenu("&Settings")
        a = QAction("AI keys...", self)
        a.triggered.connect(lambda: KeysDialog(self).exec() and self._check_tools())
        m.addAction(a)
        h = mb.addMenu("&Help")
        a = QAction("How it works", self)
        a.triggered.connect(self._help)
        h.addAction(a)
        if FROZEN and os.name == "nt":
            a = QAction("Add desktop shortcut", self)
            a.triggered.connect(self._shortcut)
            h.addAction(a)

        root = QWidget()
        outer = QVBoxLayout(root)
        outer.addWidget(self._stage_bar())
        split = QSplitter(Qt.Horizontal)
        split.addWidget(self._left_panel())
        split.addWidget(self._right_panel())
        split.setStretchFactor(1, 1)
        split.setSizes([400, 880])
        outer.addWidget(split, 1)
        self.setCentralWidget(root)
        self.status = self.statusBar()

    def _stage_bar(self):
        bar = QFrame()
        lay = QHBoxLayout(bar)
        lay.setContentsMargins(4, 4, 4, 4)
        self.stage_labels = {}
        for i, s in enumerate(STAGES):
            lab = QLabel(f"{i + 1}. {s}")
            lab.setAlignment(Qt.AlignCenter)
            lab.setMinimumHeight(34)
            self.stage_labels[s] = lab
            lay.addWidget(lab, 1)
            if i < len(STAGES) - 1:
                arrow = QLabel("→")
                arrow.setAlignment(Qt.AlignCenter)
                lay.addWidget(arrow)
        self._set_stage(None)
        return bar

    def _set_stage(self, active: str | None, done_upto: int | None = None, failed: bool = False):
        idx = STAGES.index(active) if active in STAGES else -1
        for i, s in enumerate(STAGES):
            if active is None and done_upto is None:
                bg, fg = "#eceff1", "#455a64"
            elif done_upto is not None and i <= done_upto:
                bg, fg = ("#fdecea", "#b3261e") if failed and i == done_upto else ("#e6f4ea", "#1b7f3b")
            elif i < idx:
                bg, fg = "#e6f4ea", "#1b7f3b"
            elif i == idx:
                bg, fg = "#e8f0fe", "#1a56db"
            else:
                bg, fg = "#eceff1", "#90a4ae"
            self.stage_labels[s].setStyleSheet(
                f"background:{bg};color:{fg};border-radius:6px;font-weight:600;padding:4px;")

    def _left_panel(self):
        w = QWidget()
        lay = QVBoxLayout(w)

        g1 = QGroupBox("1. Project to check")
        f1 = QGridLayout(g1)
        self.project = QLineEdit(self.settings.value("project", ""))
        self.project.setPlaceholderText("Choose a folder, a .zip, or drag one onto this window")
        b1 = QPushButton("Folder...")
        b1.clicked.connect(self._pick_folder)
        b2 = QPushButton(".zip...")
        b2.clicked.connect(self._pick_zip)
        f1.addWidget(self.project, 0, 0, 1, 2)
        f1.addWidget(b1, 1, 0)
        f1.addWidget(b2, 1, 1)
        lay.addWidget(g1)

        g2 = QGroupBox("2. Options")
        f2 = QFormLayout(g2)
        self.only = QLineEdit(self.settings.value("only", ""))
        self.only.setPlaceholderText("all vulnerable packages (or e.g. werkzeug, flask)")
        f2.addRow("Only fix:", self.only)
        self.python = QComboBox()
        self.python.addItems(["Automatic", "3.13", "3.12", "3.11", "3.10", "3.9"])
        self.python.setCurrentText(self.settings.value("python", "Automatic"))
        f2.addRow("Python version:", self.python)
        self.reqs = QLineEdit(self.settings.value("reqs", ""))
        self.reqs.setPlaceholderText("automatic (or e.g. requirements/dev.txt)")
        f2.addRow("Requirement files:", self.reqs)
        self.use_ai = QCheckBox("Let AI write code fixes when needed")
        self.use_ai.setChecked(self.settings.value("use_ai", "true") == "true")
        f2.addRow(self.use_ai)
        self.provider = QComboBox()
        for label, _ in PROVIDERS:
            self.provider.addItem(label)
        self.provider.setCurrentIndex(int(self.settings.value("provider", 1)))
        f2.addRow("AI provider:", self.provider)
        self.use_ai.toggled.connect(self.provider.setEnabled)
        self.provider.setEnabled(self.use_ai.isChecked())
        out_row = QHBoxLayout()
        self.outdir = QLineEdit(self.settings.value("outdir", str(Path.home() / "FixLoop runs")))
        b3 = QPushButton("...")
        b3.setFixedWidth(32)
        b3.clicked.connect(self._pick_outdir)
        out_row.addWidget(self.outdir)
        out_row.addWidget(b3)
        f2.addRow("Save results in:", out_row)
        lay.addWidget(g2)

        g3 = QGroupBox("3. Who is deciding")
        f3 = QFormLayout(g3)
        self.user = QLineEdit(self.settings.value("user", os.environ.get("USERNAME", "")))
        f3.addRow("Your name:", self.user)
        lay.addWidget(g3)

        self.run_btn = QPushButton("▶  Find and fix")
        self.run_btn.setMinimumHeight(44)
        self.run_btn.setStyleSheet("font-size:15px;font-weight:600;")
        self.run_btn.clicked.connect(self.start_run)
        self.scan_btn = QPushButton("Quick scan (find only, no changes)")
        self.scan_btn.clicked.connect(self.start_scan)
        self.stop_btn = QPushButton("■  Stop")
        self.stop_btn.setEnabled(False)
        self.stop_btn.clicked.connect(self.stop)
        lay.addWidget(self.run_btn)
        lay.addWidget(self.scan_btn)
        lay.addWidget(self.stop_btn)
        lay.addStretch(1)
        self.tools_label = QLabel()
        self.tools_label.setWordWrap(True)
        lay.addWidget(self.tools_label)
        return w

    def _right_panel(self):
        self.tabs = QTabWidget()
        # live console
        self.console = QPlainTextEdit()
        self.console.setReadOnly(True)
        self.console.setFont(QFont("Consolas", 10))
        self.console.setStyleSheet("background:#0f1419;color:#d6deeb;")
        self.console.setMaximumBlockCount(20000)
        self.tabs.addTab(self.console, "Live console")
        # results
        res = QWidget()
        rl = QVBoxLayout(res)
        self.banner = QLabel("Run a project to see results here.")
        self.banner.setWordWrap(True)
        self.banner.setMinimumHeight(64)
        self.banner.setStyleSheet("font-size:15px;padding:10px;border-radius:6px;background:#eceff1;")
        rl.addWidget(self.banner)
        self.summary = QTableWidget(0, 4)
        self.summary.setHorizontalHeaderLabels(["Package", "From", "To", "Result"])
        self.summary.horizontalHeader().setSectionResizeMode(QHeaderView.Stretch)
        self.summary.setEditTriggers(QTableWidget.NoEditTriggers)
        rl.addWidget(QLabel("<b>Packages</b>"))
        rl.addWidget(self.summary, 2)
        self.gates = QTableWidget(0, 3)
        self.gates.setHorizontalHeaderLabels(["Check", "Result", "Detail"])
        self.gates.horizontalHeader().setSectionResizeMode(2, QHeaderView.Stretch)
        self.gates.setEditTriggers(QTableWidget.NoEditTriggers)
        rl.addWidget(QLabel("<b>Proof checks</b>"))
        rl.addWidget(self.gates, 3)
        btns = QHBoxLayout()
        self.accept_btn = QPushButton("✔  Accept the fix")
        self.accept_btn.setStyleSheet("font-weight:600;")
        self.accept_btn.clicked.connect(lambda: self.decide("accept"))
        self.reject_btn = QPushButton("✖  Reject")
        self.reject_btn.clicked.connect(lambda: self.decide("reject"))
        self.export_btn = QPushButton("Save fixed copy...")
        self.export_btn.clicked.connect(self.export_fixed)
        self.open_btn = QPushButton("Open results folder")
        self.open_btn.clicked.connect(lambda: self.run_dir and QDesktopServices.openUrl(QUrl.fromLocalFile(str(self.run_dir))))
        for b in (self.accept_btn, self.reject_btn, self.export_btn, self.open_btn):
            b.setEnabled(False)
            btns.addWidget(b)
        rl.addLayout(btns)
        self.tabs.addTab(res, "Results")
        # report and diff
        self.report = QTextBrowser()
        self.report.setOpenExternalLinks(True)
        self.tabs.addTab(self.report, "Full report")
        self.diff = QTextBrowser()
        self.diff.setFont(QFont("Consolas", 10))
        self.tabs.addTab(self.diff, "Changes")
        return self.tabs

    # ------------------------------------------------------------ inputs
    def _pick_folder(self):
        d = QFileDialog.getExistingDirectory(self, "Choose the project folder", self.project.text() or str(Path.home()))
        if d:
            self.project.setText(d)

    def _pick_zip(self):
        f, _ = QFileDialog.getOpenFileName(self, "Choose a zipped project", str(Path.home()), "Zip files (*.zip)")
        if f:
            self.project.setText(f)

    def _pick_outdir(self):
        d = QFileDialog.getExistingDirectory(self, "Where to save results", self.outdir.text())
        if d:
            self.outdir.setText(d)

    def dragEnterEvent(self, e):
        if e.mimeData().hasUrls():
            e.acceptProposedAction()

    def dropEvent(self, e):
        urls = e.mimeData().urls()
        if urls:
            self.project.setText(urls[0].toLocalFile())

    def _resolve_project(self) -> Path | None:
        """A folder as is; a .zip is unpacked into the results folder first."""
        p = Path(self.project.text().strip().strip('"'))
        if not p.exists():
            QMessageBox.warning(self, APP_NAME, "Choose a project folder or .zip first.")
            return None
        if p.is_dir():
            return p
        if p.suffix.lower() != ".zip":
            QMessageBox.warning(self, APP_NAME, "That is not a folder or a .zip file.")
            return None
        dest = Path(self.outdir.text()) / "_uploads" / f"{p.stem}-{time.strftime('%Y%m%d-%H%M%S')}"
        dest.mkdir(parents=True, exist_ok=True)
        with zipfile.ZipFile(p) as z:
            for member in z.namelist():
                target = (dest / member).resolve()
                if dest.resolve() not in target.parents and target != dest.resolve():
                    QMessageBox.warning(self, APP_NAME, f"Unsafe path in zip, not extracted: {member}")
                    return None
            z.extractall(dest)
        inner = [c for c in dest.iterdir()]
        project = inner[0] if len(inner) == 1 and inner[0].is_dir() else dest   # zip with one top folder
        self._log(f"unpacked {p.name} into {project}", "#7fdbca")
        return project

    def _save_settings(self):
        for k, v in (("project", self.project.text()), ("only", self.only.text()), ("python", self.python.currentText()),
                     ("reqs", self.reqs.text()), ("use_ai", "true" if self.use_ai.isChecked() else "false"),
                     ("provider", self.provider.currentIndex()), ("outdir", self.outdir.text()), ("user", self.user.text())):
            self.settings.setValue(k, v)

    # -------------------------------------------------------------- runs
    def _env(self) -> QProcessEnvironment:
        env = QProcessEnvironment.systemEnvironment()
        env.insert("PYTHONUNBUFFERED", "1")
        env.insert("PYTHONIOENCODING", "utf-8")
        for base in (Path(getattr(sys, "_MEIPASS", HERE)), HERE):
            if (base / "uv.exe").exists():
                env.insert("FIXLOOP_UV", str(base / "uv.exe"))
                break
        spec = PROVIDERS[self.provider.currentIndex()][1]
        if spec:
            env.insert("FIXLOOP_PROVIDER", spec)
        return env

    def _start(self, mode: str, args: list[str]):
        if self.proc and self.proc.state() != QProcess.NotRunning:
            return
        self.mode = mode
        exe, base = cli_command()
        self.proc = QProcess(self)
        self.proc.setProcessEnvironment(self._env())
        self.proc.setProcessChannelMode(QProcess.MergedChannels)
        self.proc.readyReadStandardOutput.connect(self._read)
        self.proc.finished.connect(self._finished)
        self.proc.errorOccurred.connect(lambda e: self._log(f"could not start fixloop: {e}", "#ff6b6b"))
        self._busy(True)
        self.started = time.monotonic()
        self.proc.start(exe, base + args)

    def start_run(self):
        project = self._resolve_project()
        if not project:
            return
        if not self.user.text().strip():
            QMessageBox.information(self, APP_NAME, "Enter your name (step 3); it is recorded with your decision.")
            return
        self._save_settings()
        self._reset_results()
        stamp = time.strftime("%Y%m%d-%H%M%S")
        self.run_dir = Path(self.outdir.text()) / f"{project.name}-{stamp}"
        args = ["run", str(project), "--workdir", str(self.run_dir)]
        if self.only.text().strip():
            args += ["--only", self.only.text().strip()]
        if self.python.currentText() != "Automatic":
            args += ["--python", self.python.currentText()]
        if self.reqs.text().strip():
            args += ["--requirements", self.reqs.text().strip()]
        if not self.use_ai.isChecked():
            args.append("--no-llm")
        self.console.clear()
        self._log(f"project: {project}", "#7fdbca")
        self._log(f"results: {self.run_dir}", "#7fdbca")
        self._set_stage("Find")
        self.tabs.setCurrentIndex(0)
        self._start("run", args)

    def start_scan(self):
        project = self._resolve_project()
        if not project:
            return
        self._save_settings()
        self._reset_results()
        self.console.clear()
        self._log(f"quick scan of {project} (nothing is changed)", "#7fdbca")
        self._set_stage("Find")
        self.scan_buf = ""
        self._start("scan", ["scan", str(project), "--json"])

    def stop(self):
        if self.proc and self.proc.state() != QProcess.NotRunning:
            self._log("stopping...", "#ffcb6b")
            self.proc.kill()

    def _busy(self, on: bool):
        self.run_btn.setEnabled(not on)
        self.scan_btn.setEnabled(not on)
        self.stop_btn.setEnabled(on)
        self.status.showMessage("working..." if on else "ready")

    # ------------------------------------------------------- live output
    def _read(self):
        data = bytes(self.proc.readAllStandardOutput()).decode("utf-8", errors="replace")
        if self.mode == "scan":
            self.scan_buf += data
        for line in data.splitlines():
            if self._noise(line):
                continue
            self._log(line, self._color(line))
            self._track_stage(line)

    @staticmethod
    def _noise(line: str) -> bool:
        # uv's harmless interpreter-discovery warnings on some Windows setups
        return bool(re.match(r"\s*(warning: Failed to inspect Python|cause:|\[stderr\]|Traceback \(most recent call last\):\s*$|"
                             r"File \"<string>\"|import sys; sys\.path|\^+$)", line))

    @staticmethod
    def _color(line: str) -> str:
        if line.startswith(("find:",)):
            return "#82aaff"
        if line.startswith(("fix:", "resolve:")):
            return "#c792ea"
        if line.startswith("verify"):
            return "#7fdbca"
        if line.startswith("triage:"):
            return "#ffcb6b"
        if line.startswith(("salvage:", "isolate:")):
            return "#f78c6c"
        if line.startswith("verdict:") or re.match(r"^(ready_for_review|needs_attention|nothing_to_do)", line):
            return "#addb67"
        if re.match(r"^(blocked|escalated|baseline_red)|error|failed", line, re.I):
            return "#ff6b6b"
        return "#d6deeb"

    def _track_stage(self, line: str):
        if line.startswith("find:"):
            self._set_stage("Find")
        elif line.startswith(("fix:", "resolve:", "triage:", "salvage:", "isolate:")):
            self._set_stage("Fix")
        elif line.startswith("verify"):
            self._set_stage("Verify")
        elif line.startswith("verdict:"):
            self._set_stage("Approve")

    def _log(self, text: str, color: str = "#d6deeb"):
        self.console.appendHtml(f'<span style="color:{color}">{html.escape(text)}</span>')
        self.console.moveCursor(QTextCursor.End)

    def _finished(self, code: int, _status):
        secs = time.monotonic() - self.started
        self._busy(False)
        self._log(f"--- finished in {secs:.0f}s (exit code {code}) ---", "#7fdbca")
        if self.mode == "run":
            self.load_results()
        elif self.mode == "scan":
            self._show_scan()
        elif self.mode == "decide":
            self.load_results()
            self.accept_btn.setEnabled(False)
            self.reject_btn.setEnabled(False)

    # ------------------------------------------------------------ results
    def _reset_results(self):
        self.summary.setRowCount(0)
        self.gates.setRowCount(0)
        self.report.clear()
        self.diff.clear()
        self.banner.setText("Working...")
        self.banner.setStyleSheet("font-size:15px;padding:10px;border-radius:6px;background:#e8f0fe;")
        for b in (self.accept_btn, self.reject_btn, self.export_btn, self.open_btn):
            b.setEnabled(False)

    def _row(self, table: QTableWidget, values: list[str], color: str | None = None):
        r = table.rowCount()
        table.insertRow(r)
        for c, v in enumerate(values):
            item = QTableWidgetItem(v)
            if color and c == len(values) - 1 or (color and table is self.gates and c == 1):
                item.setForeground(QColor(color))
            table.setItem(r, c, item)

    def load_results(self):
        if not self.run_dir or not (self.run_dir / "evidence.json").exists():
            self.banner.setText("The run did not finish. See the live console for what happened.")
            self.banner.setStyleSheet("font-size:15px;padding:10px;border-radius:6px;background:#fdecea;color:#b3261e;")
            self._set_stage("Find", done_upto=0, failed=True)
            return
        ev = json.loads((self.run_dir / "evidence.json").read_text(encoding="utf-8"))
        v = ev["verdict"]
        color, title, hint = VERDICT_STYLE.get(v, ("#5f6368", v.upper(), ""))
        reasons = "".join(f"<br>• {html.escape(r)}" for r in ev.get("reasons", [])[:6])
        self.banner.setText(f'<span style="font-size:18px;font-weight:700;color:{color}">{title}</span><br>{hint}{reasons}')
        self.banner.setStyleSheet(f"font-size:13px;padding:10px;border-radius:6px;background:#fafafa;border:2px solid {color};")
        for f in ev.get("fixed", []):
            self._row(self.summary, [f["package"], f["from"], f["to"], "fixed and verified"], "#1b7f3b")
        for c in ev.get("coupgrades", []):
            self._row(self.summary, [c["package"], c["from"], c["to"], "moved along (needed)"], "#1a56db")
        for e in ev.get("escalated", []):
            self._row(self.summary, [e["package"], e["version"], "-", "needs a person: " + e["reason"][:120]], "#b3261e")
        for g in ev.get("gates", []):
            res = "pass" if g["passed"] else ("FAIL" if g["blocking"] else "caveat")
            col = "#1b7f3b" if g["passed"] else ("#b3261e" if g["blocking"] else "#b26a00")
            self._row(self.gates, [g["name"], res, g["detail"]], col)
        rep = self.run_dir / "REPORT.md"
        if rep.exists():
            self.report.setMarkdown(rep.read_text(encoding="utf-8"))
        patch = self.run_dir / "fix.patch"
        self.diff.setHtml(self._diff_html(patch.read_bytes().decode("utf-8", "replace") if patch.exists() else ""))
        decided = any(json.loads(l).get("stage") == "decision"
                      for l in (self.run_dir / "audit.jsonl").read_text(encoding="utf-8").splitlines() if l.strip())
        has_change = bool(ev.get("fixed"))
        self.accept_btn.setEnabled(has_change and not decided)
        self.reject_btn.setEnabled(has_change and not decided)
        self.export_btn.setEnabled(has_change)
        self.open_btn.setEnabled(True)
        bad = v in ("blocked", "escalated", "baseline_red")
        self._set_stage("Approve", done_upto=3 if not bad else 2, failed=bad)
        self.tabs.setCurrentIndex(1)

    @staticmethod
    def _diff_html(diff: str) -> str:
        if not diff.strip():
            return "<p>No changes were kept.</p>"
        out = []
        for line in diff.splitlines():
            esc = html.escape(line)
            if line.startswith("+") and not line.startswith("+++"):
                out.append(f'<span style="background:#e6f4ea;color:#1b5e20">{esc}</span>')
            elif line.startswith("-") and not line.startswith("---"):
                out.append(f'<span style="background:#fdecea;color:#b71c1c">{esc}</span>')
            elif line.startswith(("diff --git", "@@")):
                out.append(f'<span style="color:#1a56db;font-weight:600">{esc}</span>')
            else:
                out.append(esc)
        return "<pre style='font-family:Consolas'>" + "\n".join(out) + "</pre>"

    def _show_scan(self):
        txt = self.scan_buf
        start = txt.find("[")
        try:
            rows = json.loads(txt[start: txt.rfind("]") + 1]) if start >= 0 else []
        except json.JSONDecodeError:
            rows = None
        if rows is None:
            self.banner.setText("Scan output could not be read; see the live console.")
            return
        self._set_stage("Find", done_upto=0)
        if not rows:
            self.banner.setText('<span style="font-size:18px;font-weight:700;color:#1b7f3b">NO KNOWN VULNERABILITIES</span>'
                                "<br>No pinned dependency has a published advisory.")
        else:
            self.banner.setText(f'<span style="font-size:18px;font-weight:700;color:#b26a00">{len(rows)} VULNERABLE PACKAGE(S)</span>'
                                "<br>Press <b>Find and fix</b> to fix and prove them.")
        for r in rows:
            self._row(self.summary, [r["package"], r["version"], r["target"] or "no safe version",
                                     f"{r['severity']} · {len(r['advisories'])} advisories"],
                      "#b3261e" if r["severity"] in ("CRITICAL", "HIGH") else "#b26a00")
        self.tabs.setCurrentIndex(1)

    # ------------------------------------------------------------ decide
    def decide(self, decision: str):
        if not self.run_dir:
            return
        user = self.user.text().strip()
        if not user:
            QMessageBox.information(self, APP_NAME, "Enter your name first (step 3).")
            return
        ev = json.loads((self.run_dir / "evidence.json").read_text(encoding="utf-8"))
        prompt = "Why are you accepting this fix?" if decision == "accept" else "Why are you rejecting it?"
        if decision == "accept" and ev["verdict"] == "blocked":
            prompt = "This fix FAILED a check. Explain why you accept it anyway (recorded in the audit log):"
        reason, ok = QInputDialog.getText(self, "Your decision", prompt)
        if not ok:
            return
        if decision == "accept" and ev["verdict"] == "blocked" and not reason.strip():
            QMessageBox.warning(self, APP_NAME, "A blocked fix can only be accepted with a reason.")
            return
        args = ["decide", str(self.run_dir), decision, "--by", user, "--reason", reason]
        if decision == "accept" and ev["verdict"] == "blocked":
            args.append("--override")
        self.tabs.setCurrentIndex(0)
        self._log(f"recording decision: {decision} by {user}", "#7fdbca")
        self._start("decide", args)

    def export_fixed(self):
        """For projects that are not git repositories: save a fixed copy."""
        if not self.run_dir:
            return
        d = QFileDialog.getExistingDirectory(self, "Save the fixed project into (an empty folder)")
        if not d:
            return
        dest = Path(d) / f"{self.run_dir.name}-fixed"
        shutil.copytree(self.run_dir / "repo", dest, ignore=shutil.ignore_patterns(".git"))
        self._log(f"fixed copy saved to {dest}", "#addb67")
        QDesktopServices.openUrl(QUrl.fromLocalFile(str(dest)))

    # ------------------------------------------------------------- misc
    def _check_tools(self):
        msgs = []
        if not shutil.which("git"):
            msgs.append('<span style="color:#b3261e">Git is not installed. Install it from git-scm.com, then restart FixLoop.</span>')
        ai = [label for name, label in keys.KEYS if keys.is_set(name)]
        msgs.append(f"AI keys: {', '.join(ai) if ai else 'none (Settings → AI keys; optional)'}")
        self.tools_label.setText("<br>".join(msgs))

    def _help(self):
        QMessageBox.information(self, "How FixLoop works",
            "1. Find - checks every pinned dependency against the OSV vulnerability database.\n"
            "2. Fix - upgrades to the smallest safe version; repairs code the upgrade breaks\n"
            "   (known fixes, moving other packages along, optional AI edits).\n"
            "3. Verify - installs everything fresh, runs your tests before and after, re-scans,\n"
            "   and checks the change for risky edits.\n"
            "4. Approve - you read the result and accept or reject. Nothing in your project\n"
            "   changes until you accept; accepting creates a git branch (your files stay as they are).")

    def _shortcut(self):
        """Create FixLoop.lnk on the desktop (Windows Script Host, no extra libraries)."""
        import subprocess
        desktop = Path(os.environ.get("USERPROFILE", str(Path.home()))) / "Desktop" / "FixLoop.lnk"
        ps = (f"$s=(New-Object -ComObject WScript.Shell).CreateShortcut('{desktop}');"
              f"$s.TargetPath='{sys.executable}';$s.WorkingDirectory='{HERE}';$s.Save()")
        r = subprocess.run(["powershell", "-NoProfile", "-Command", ps], capture_output=True, text=True,
                           creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        if r.returncode == 0:
            QMessageBox.information(self, APP_NAME, f"Shortcut created: {desktop}")
        else:
            QMessageBox.warning(self, APP_NAME, "Could not create the shortcut:\n" + r.stderr[-400:])

    def closeEvent(self, e):
        self._save_settings()
        if self.proc and self.proc.state() != QProcess.NotRunning:
            if QMessageBox.question(self, APP_NAME, "A run is in progress. Stop it and quit?") != QMessageBox.Yes:
                e.ignore()
                return
            self.proc.kill()
        e.accept()


def main() -> int:
    app = QApplication(sys.argv)
    app.setApplicationName(APP_NAME)
    app.setStyle("Fusion")
    icon = HERE / "fixloop.ico"
    if icon.exists():
        app.setWindowIcon(QIcon(str(icon)))
    w = MainWindow()
    w.show()
    return app.exec()


if __name__ == "__main__":
    sys.exit(main())
