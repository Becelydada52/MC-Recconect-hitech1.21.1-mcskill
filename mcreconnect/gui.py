from __future__ import annotations

import ctypes as C
from ctypes import wintypes as W
from collections import deque
import json
import os
from pathlib import Path
from queue import Empty, SimpleQueue
import re
import sys
import threading
import time

from PySide6 import QtCore as Q, QtGui as G, QtWidgets as T

from . import core, engine, windows as win
from .vision import GROUPS, Vision

ROOT = Path(os.environ.get("LOCALAPPDATA",Path.home()/".local"/"share"))/"MC Reconnect"
DEFAULT_LOG=Path.home()/"McSkill"/"clients"/"HiTech1211"/"logs"/"latest.log"
LABELS={"disconnect_title":"Статичный заголовок экрана отключения (не текст причины)",
        "disconnect_back":"Кнопка возврата к списку серверов, вместе с надписью",
        "network_title":"Заголовок «ВЫБОР СЕТИ»",
        "selected":"«Россия №1» вместе с её зелёной галочкой",
        "play":"Левая часть синей кнопки с «ИГРАТЬ», без меняющегося числа"}
AUTO_LABEL="Авто (ModernFix)"
THEME="""
QWidget{background:#121824;color:#eef3ff;font-size:14px;font-family:'Segoe UI',sans-serif}
QLabel#hero{font-size:30px;font-weight:700;color:#f5f8ff}
QLabel#hint{color:#a5b4ce}
QFrame#card,QPlainTextEdit,QLineEdit,QComboBox{background:#1b2435;border:1px solid #2a3952;border-radius:10px;padding:8px}
QFrame#card QLabel{background:transparent}
QPushButton{background:#25354e;border:1px solid #385178;border-radius:9px;padding:9px 13px}
QPushButton:hover{background:#30486a}
QPushButton:disabled{color:#73829a;background:#202a3a}
QPushButton#primary{background:#2667d8;border:1px solid #4f87ed;font-weight:700}
QPushButton#primary:hover{background:#3778ec}
QPushButton#primary:disabled{background:#263f68;color:#8495b5}
QTabBar::tab{background:#192233;padding:10px 20px;margin:2px;border-radius:7px}
QTabBar::tab:selected{background:#294975;color:white}
QTabWidget::pane{border:1px solid #26354d;border-radius:9px}
QCheckBox{spacing:8px;padding:4px}
QMessageBox,QDialog{background:#121824}
"""

def read_settings():
    try:
        d=json.loads((ROOT/"settings.json").read_text(encoding="utf-8"))
        return d if isinstance(d,dict) else {}
    except (OSError,ValueError):
        return {}

def duration(seconds):
    m,s=divmod(max(0,int(seconds)),60); h,m=divmod(m,60)
    return f"{h:02}:{m:02}:{s:02}"

class Canvas(T.QWidget):
    chosen=Q.Signal(object)
    def __init__(self,img):
        super().__init__()
        self.img=img
        self.setMinimumSize(450,290)
        self.setCursor(Q.Qt.CursorShape.CrossCursor)
        self.origin=self.current=None
        self.saved=[]
    def target(self):
        scale=min(self.width()/self.img.width(),self.height()/self.img.height())
        w,h=self.img.width()*scale,self.img.height()*scale
        return Q.QRectF((self.width()-w)/2,(self.height()-h)/2,w,h)
    def paintEvent(self,_):
        p=G.QPainter(self)
        p.fillRect(self.rect(),G.QColor("#080d15"))
        p.drawImage(self.target(),self.img)
        p.setPen(G.QPen(G.QColor("#51a6ff"),2))
        d=self.target()
        for x,y,w,h in self.saved:
            p.drawRect(Q.QRectF(d.x()+x*d.width()/self.img.width(),d.y()+y*d.height()/self.img.height(),
                                w*d.width()/self.img.width(),h*d.height()/self.img.height()))
        if self.origin is not None and self.current is not None:
            p.drawRect(Q.QRectF(self.origin,self.current).normalized())
    def mousePressEvent(self,e):
        if e.button()==Q.Qt.MouseButton.LeftButton and self.target().contains(e.position()):
            self.origin=self.current=e.position()
    def mouseMoveEvent(self,e):
        if self.origin is not None:
            self.current=e.position()
            self.update()
    def mouseReleaseEvent(self,e):
        if self.origin is None:
            return
        d=self.target(); r=Q.QRectF(self.origin,e.position()).normalized().intersected(d)
        self.origin=self.current=None
        x=round((r.left()-d.left())*self.img.width()/d.width())
        y=round((r.top()-d.top())*self.img.height()/d.height())
        w=round(r.width()*self.img.width()/d.width()); h=round(r.height()*self.img.height()/d.height())
        if min(w,h)>=12:
            self.chosen.emit((x,y,w,h))
        self.update()

class Selection(T.QDialog):
    def __init__(self,parent,frame,group,vision):
        super().__init__(parent)
        self.setWindowTitle("Калибровка • MC Reconnect")
        self.resize(820,570)
        self.frame,self.group,self.vision=frame,group,vision
        self.rects={}
        rgb=frame[:,:,::-1].copy()
        h,w=rgb.shape[:2]
        image=G.QImage(rgb.data,w,h,w*3,G.QImage.Format.Format_RGB888).copy()
        self.label=T.QLabel()
        self.canvas=Canvas(image)
        self.canvas.chosen.connect(self.pick)
        b=T.QDialogButtonBox(T.QDialogButtonBox.StandardButton.Save|T.QDialogButtonBox.StandardButton.Cancel)
        self.save=b.button(T.QDialogButtonBox.StandardButton.Save); self.save.setText("Сохранить")
        b.button(T.QDialogButtonBox.StandardButton.Cancel).setText("Отмена")
        b.accepted.connect(self.commit); b.rejected.connect(self.reject)
        reset=T.QPushButton("Начать разметку заново"); reset.clicked.connect(self.reset)
        layout=T.QVBoxLayout(self)
        for widget in (self.label,self.canvas,reset,b):layout.addWidget(widget)
        self.refresh()
    def refresh(self):
        keys=GROUPS[self.group]; n=len(self.rects)
        self.label.setText(f"{n+1}/{len(keys)}: {LABELS[keys[n]]}" if n<len(keys) else "Все области размечены. Сохрани этот экран.")
        self.save.setEnabled(n==len(keys))
        self.canvas.saved=list(self.rects.values()); self.canvas.update()
    def reset(self):
        self.rects.clear(); self.refresh()
    def pick(self,rect):
        keys=GROUPS[self.group]
        if len(self.rects)<len(keys):
            self.rects[keys[len(self.rects)]]=rect; self.refresh()
    def commit(self):
        try:
            self.vision.save_group(self.frame,self.group,self.rects)
        except (ValueError,OSError) as exc:
            T.QMessageBox.warning(self,"Не сохранено",str(exc)); return
        self.accept()

class HotkeyFilter(Q.QAbstractNativeEventFilter):
    def __init__(self,window):
        super().__init__()
        self.window=window
    def nativeEventFilter(self,event_type,message):
        if self.window.key_ok:
            msg=W.MSG.from_address(int(message))
            if msg.message==0x0312 and msg.wParam==self.window.key_id:
                self.window.stop()
                return True,0
        return False,0

class Window(T.QMainWindow):
    def __init__(self,smoke=False):
        super().__init__()
        self.smoke=smoke
        self.setWindowTitle("MC Reconnect")
        self.setMinimumSize(680,565)
        self.resize(755,630)
        self.vision=Vision(ROOT/"calibration.npz",Path(__file__).with_name("hitech-calibration.npz"))
        self.settings=read_settings()
        self.queue=SimpleQueue(); self.worker=None; self.stop_flag=threading.Event()
        self.calibrating=False; self.quitting=False; self.last_status=None
        self.tray=T.QSystemTrayIcon(self)
        pix=G.QPixmap(48,48); pix.fill(G.QColor("#2667d8")); p=G.QPainter(pix); p.setPen(G.QColor("white"))
        p.setFont(G.QFont("Segoe UI",22,600)); p.drawText(pix.rect(),Q.Qt.AlignmentFlag.AlignCenter,"R"); p.end()
        icon=G.QIcon(pix); self.setWindowIcon(icon); self.tray.setIcon(icon); self.tray.setToolTip("MC Reconnect")
        menu=T.QMenu(self); menu.addAction("Открыть",self.open_window); menu.addAction("Аварийная остановка",self.stop)
        menu.addAction("Выйти",self.quit); self.tray.setContextMenu(menu)
        self.tray.activated.connect(lambda reason: self.open_window() if reason==T.QSystemTrayIcon.ActivationReason.Trigger else None)
        outer=T.QWidget(); layout=T.QVBoxLayout(outer); layout.setContentsMargins(20,14,20,20)
        a=T.QLabel("MC Reconnect"); a.setObjectName("hero"); layout.addWidget(a)
        a=T.QLabel("McSkill  /  HiTech  /  S5     ·     0.1.5"); a.setObjectName("hint"); layout.addWidget(a)
        self.tabs=T.QTabWidget(); layout.addWidget(self.tabs)
        self.setCentralWidget(outer)
        self.dashboard()
        self.options()
        self.journal=T.QPlainTextEdit(); self.journal.setReadOnly(True); self.journal.setMaximumBlockCount(400)
        self.tabs.addTab(self.journal,"Журнал")
        self.timer=Q.QTimer(self); self.timer.timeout.connect(self.tick); self.timer.start(250)
        self.key_id=0x5C51
        self.key_ok=False
        self.hotkey_filter=None
        if not smoke and os.name=="nt":
            self.hotkey_filter=HotkeyFilter(self)
            T.QApplication.instance().installNativeEventFilter(self.hotkey_filter)
            self.register_key()
        if self.tray_cb.isChecked() and T.QSystemTrayIcon.isSystemTrayAvailable() and not smoke:
            self.tray.show()
        self.refresh_ready()
        self.log("Программа готова. Файлы клиента не изменяются.")

    def dashboard(self):
        panel=T.QWidget(); l=T.QVBoxLayout(panel); l.setContentsMargins(12,12,12,12)
        self.s={}; grid=T.QGridLayout()
        for i,(k,title) in enumerate([("game","Minecraft"),("phase","Подключение"),("mode","Режим"),("uptime","Время работы"),
                                    ("disruptions","Отключения"),("restored","Переподключения"),("downtime","Общий простой"),
                                    ("countdown","Следующее действие")]):
            card=T.QFrame(); card.setObjectName("card"); box=T.QVBoxLayout(card)
            a=T.QLabel(title); a.setObjectName("hint"); box.addWidget(a)
            a=T.QLabel("—"); a.setStyleSheet("font-size:17px;font-weight:600"); a.setWordWrap(True); box.addWidget(a)
            self.s[k]=a; grid.addWidget(card,i//2,i%2)
        l.addLayout(grid)
        self.ready_label=T.QLabel(); self.ready_label.setWordWrap(True); l.addWidget(self.ready_label)
        self.confirm=T.QCheckBox("Подтверждаю: последний игровой сервер S5, сеть Россия №1")
        self.confirm.toggled.connect(self.refresh_ready); l.addWidget(self.confirm)
        row=T.QHBoxLayout(); self.start_button=T.QPushButton("Запустить"); self.start_button.setObjectName("primary")
        self.start_button.clicked.connect(self.toggle)
        stop=T.QPushButton("Аварийная остановка"); stop.clicked.connect(self.stop)
        row.addWidget(self.start_button); row.addWidget(stop); l.addLayout(row)
        l.addStretch(); self.tabs.addTab(panel,"Главная")

    def options(self):
        self.opt=T.QWidget(); l=T.QVBoxLayout(self.opt); l.setContentsMargins(12,12,12,12)
        f=T.QFormLayout(); l.addLayout(f)
        self.path=T.QLineEdit(str(self.settings.get("path",DEFAULT_LOG))); pathrow=T.QHBoxLayout(); pathrow.addWidget(self.path)
        browse=T.QPushButton("Выбрать"); browse.clicked.connect(self.browse); pathrow.addWidget(browse)
        auto=T.QPushButton("Найти"); auto.clicked.connect(self.autopath); pathrow.addWidget(auto); f.addRow("Журнал клиента",pathrow)
        self.restart_delay=T.QSpinBox()
        self.restart_delay.setRange(1,3600)
        delay=self.settings.get("restart_delay",180)
        self.restart_delay.setValue(delay if type(delay) is int and 1<=delay<=3600 else 180)
        self.restart_delay.setSuffix(" с")
        f.addRow("После закрытия S5",self.restart_delay)
        intervals=str(self.settings.get("intervals","30"))
        if self.settings.get("retry_policy_version") != 2:
            intervals=core.migrate_intervals(intervals,has_restart_delay="restart_delay" in self.settings)
        self.intervals=T.QLineEdit(intervals)
        self.intervals.setToolTip("Первое число — ожидание при обычном обрыве. Остальные — паузы после неудач, в том числе при рестарте. Последняя пауза повторяется.")
        f.addRow("Обрыв и повторы, с",self.intervals)
        self.key=T.QComboBox(); self.key.addItems([f"F{i}" for i in range(2,12)])
        self.key.setCurrentText(str(self.settings.get("key","F8"))); f.addRow("Аварийная клавиша",self.key)
        self.marker=T.QLineEdit(str(self.settings.get("marker") or AUTO_LABEL)); self.marker.textChanged.connect(self.refresh_ready)
        markerrow=T.QHBoxLayout(); markerrow.addWidget(self.marker); select=T.QPushButton("Из журнала")
        select.clicked.connect(self.select_marker); markerrow.addWidget(select)
        auto_marker=T.QPushButton("Авто"); auto_marker.clicked.connect(lambda:self.marker.setText(AUTO_LABEL))
        markerrow.addWidget(auto_marker); f.addRow("Строка входа",markerrow)
        self.night=T.QCheckBox("Ночной режим — развернуть HiTech при отключении"); self.night.setChecked(self.settings.get("night",False) is True)
        self.tray_cb=T.QCheckBox("Сворачивать в системный трей"); self.tray_cb.setChecked(self.settings.get("tray",True) is True)
        l.addWidget(self.night); l.addWidget(self.tray_cb)
        self.night.toggled.connect(self.refresh_ready)
        l.addWidget(T.QLabel("Калибровка: после кнопки у тебя 5 секунд, чтобы открыть нужный экран игры."))
        for title,group in [("Снять экран отключения","disconnect"),("Снять меню выбора сети","network")]:
            button=T.QPushButton(title); button.clicked.connect(lambda _checked=False,g=group:self.calibrate(g)); l.addWidget(button)
        row=T.QHBoxLayout()
        for title,fn in [("Сохранить настройки",self.save),("Симуляция без действий в игре",self.simulate)]:
            b=T.QPushButton(title); b.clicked.connect(fn); row.addWidget(b)
        l.addLayout(row); l.addStretch(); self.tabs.addTab(self.opt,"Настройки")

    def refresh_ready(self,*_):
        if not hasattr(self,"marker"):
            return
        missing=[]
        if not self.vision.ready: missing.append("два шаблона экранов")
        if self.marker.text().strip()!=AUTO_LABEL and not core.marker_key(self.marker.text().strip()): missing.append("строка загрузки мира")
        if not self.confirm.isChecked(): missing.append("подтверждение S5")
        if self.worker is None:
            self.start_button.setEnabled(not missing)
            self.ready_label.setText(
                "Сначала войди на S5 через Россию №1 и отметь подтверждение ниже."
                if missing==["подтверждение S5"] else
                "Для запуска нужны " + ", ".join(missing) + "." if missing else
                "Нажми «Запустить». Для свёрнутой игры включи ночной режим в настройках."
                if not self.night.isChecked() else "Нажми «Запустить». Оставь Windows разблокированной.")
        self.s["mode"].setText("Ночной" if self.night.isChecked() else "Обычный")

    def log(self,line):
        row=time.strftime("%Y-%m-%d %H:%M:%S")+"  "+line
        self.journal.appendPlainText(row)
        if self.smoke:
            return
        try:
            # Only app status messages, never game log lines or screenshots.
            ROOT.mkdir(parents=True,exist_ok=True)
            out=ROOT/"events.log"
            if out.exists() and out.stat().st_size>=262144:
                out.replace(ROOT/"events.previous.log")
            with out.open("a",encoding="utf-8") as dst:
                dst.write(row+"\n")
        except OSError:
            pass

    def browse(self):
        p,_=T.QFileDialog.getOpenFileName(self,"Выбери latest.log",str(DEFAULT_LOG.parent),"Журнал (*.log);;Все файлы (*)")
        if p:self.path.setText(p)

    def autopath(self):
        roots=[Path.home()/"McSkill"/"clients",Path(os.environ.get("APPDATA",Path.home()))/"McSkill"/"clients"]
        options=set()
        for root in roots:
            try: options.update(p.resolve() for p in root.glob("HiTech*/logs/latest.log") if p.is_file())
            except OSError: pass
        if DEFAULT_LOG.is_file(): self.path.setText(str(DEFAULT_LOG)); return
        if len(options)==1: self.path.setText(str(next(iter(options)))); return
        if options:
            p,ok=T.QInputDialog.getItem(self,"Клиент HiTech","Клиент",sorted(map(str,options)),editable=False)
            if ok:self.path.setText(p)
        else:
            T.QMessageBox.information(self,"Клиент не найден","Открой игру или выбери latest.log вручную.")

    def select_marker(self):
        try:
            with Path(self.path.text()).open("rb") as f:
                n=f.seek(0,2); f.seek(max(0,n-256000)); data=f.read(256000)
        except OSError as exc:
            T.QMessageBox.warning(self,"Журнал недоступен",str(exc)); return
        recent=deque(maxlen=150)
        for line in data.decode("utf-8","replace").splitlines():
            if core.marker_key(line): recent.append(line)
        if not recent:
            T.QMessageBox.information(self,"Нет подходящих строк","Укажи вручную полную строку, которая появляется только после загрузки мира."); return
        p,ok=T.QInputDialog.getItem(self,"Строка загрузки мира","Выбери только запись, подтверждённую на двух ручных входах:",list(reversed(recent)),editable=False)
        if ok:self.marker.setText(p)

    def validate(self):
        delays=tuple(int(x) for x in re.split(r"[,;\s]+",self.intervals.text().strip()) if x)
        if not delays or len(delays)>12 or any(not 1<=s<=3600 for s in delays):
            raise ValueError("Укажи от 1 до 12 интервалов, каждый от 1 до 3600 секунд.")
        if not self.path.text().strip(): raise ValueError("Нужен путь к latest.log.")
        p=Path(os.path.expandvars(self.path.text().strip())).expanduser()
        marker=self.marker.text().strip()
        if marker==AUTO_LABEL: marker=core.AUTO_MARKER
        if marker and not core.marker_key(marker):
            raise ValueError("Нужна полная строка с [поток/уровень] [источник]: сообщение; не запись о начале подключения.")
        return engine.Config(p,delays,self.night.isChecked(),marker,confirmed_s5=self.confirm.isChecked(),restart_delay=self.restart_delay.value())

    def save(self):
        try:
            self.validate()
            d=dict(path=self.path.text(),intervals=self.intervals.text(),marker=self.marker.text(),
                   restart_delay=self.restart_delay.value(),retry_policy_version=2,
                   night=self.night.isChecked(),tray=self.tray_cb.isChecked(),key=self.key.currentText())
            ROOT.mkdir(parents=True,exist_ok=True)
            t=ROOT/"settings.tmp"; t.write_text(json.dumps(d,ensure_ascii=False,indent=2),encoding="utf-8")
            t.replace(ROOT/"settings.json")
            if T.QSystemTrayIcon.isSystemTrayAvailable(): self.tray.setVisible(self.tray_cb.isChecked())
            self.register_key()
            self.log("Настройки сохранены.")
        except (OSError,ValueError) as exc:
            T.QMessageBox.warning(self,"Проверь настройки",str(exc)); return False
        return True

    def toggle(self):
        if self.worker and self.worker.is_alive():
            self.stop(); return
        if os.name!="nt":
            T.QMessageBox.information(self,"Только Windows","Реальные действия работают только в Windows. Здесь доступна симуляция."); return
        if not self.confirm.isChecked() or not self.vision.ready:
            self.refresh_ready()
            return
        if not self.save():return
        cfg=self.validate()
        if not cfg.marker or not cfg.path.is_file():
            self.ready_label.setText("Проверь путь к latest.log и строку входа в настройках.")
            return
        if not win.find_game():
            self.ready_label.setText("Открой одно окно HiTech, войди на S5 и повтори запуск.")
            return
        self.stop_flag=threading.Event()
        self.worker=threading.Thread(target=engine.run_worker,args=(cfg,win,self.vision,self.queue,self.stop_flag),name="MC monitor",daemon=True)
        self.opt.setEnabled(False); self.confirm.setEnabled(False); self.start_button.setText("Остановить")
        mode="ночной" if cfg.night else "обычный"
        self.log(f"Мониторинг запущен. Режим {mode}. S5 подтверждён. Рестарт {cfg.restart_delay} с, обрыв {cfg.delays[0]} с, повторы {cfg.delays[1:] or cfg.delays} с.")
        self.worker.start()

    def stop(self):
        if self.worker and self.worker.is_alive() and not self.stop_flag.is_set():
            self.stop_flag.set(); self.log("Запрошена остановка.")
        if self.calibrating:
            self.calibrating=False; self.open_window()

    def register_key(self):
        if os.name!="nt":return
        if self.key_ok:win.user.UnregisterHotKey(None,self.key_id)
        code=0x6F+int(self.key.currentText()[1:])
        self.key_ok=bool(win.user.RegisterHotKey(None,self.key_id,0x4000,code))
        if not self.key_ok: self.log("Горячая клавиша занята. Выбери другую или используй кнопку остановки.")

    def tick(self):
        if self.key_ok:
            msg=W.MSG()
            if win.user.PeekMessageW(C.byref(msg),None,0x0312,0x0312,1) and msg.wParam==self.key_id:self.stop()
        if not self.worker and not self.smoke:
            now=time.monotonic()
            if not self.last_status or now-self.last_status>2:
                self.last_status=now
                self.s["game"].setText("Окно найдено" if win.find_game() else "Не найдено")
        while True:
            try: kind,arg=self.queue.get_nowait()
            except Empty:break
            if kind=="log":self.log(arg)
            elif kind=="stopped":
                self.worker=None; self.opt.setEnabled(True); self.confirm.setEnabled(True)
                self.start_button.setText("Запустить"); self.log("Мониторинг остановлен.")
                self.s["phase"].setText("Остановлено"); self.s["countdown"].setText("—")
                self.confirm.setChecked(False)
                self.refresh_ready()
            elif kind=="state":
                self.s["game"].setText("Окно найдено" if arg["game"] else "Не найдено")
                blocked=not arg["armed"] or arg["phase"]=="blocked"
                self.start_button.setText("Остановить и настроить" if blocked else "Остановить")
                if blocked:
                    status="Автовход отключён. Останови мониторинг, войди на S5, подтверди сеть и запусти снова."
                elif not arg["log"]:
                    status="Журнал недоступен. Проверь путь к latest.log и права чтения."
                elif arg["phase"]=="monitor":
                    status=("Автовход включён. Можно свернуть HiTech. Windows должна оставаться разблокированной."
                            if self.night.isChecked() else
                            "Автовход включён. Вернись в HiTech. Для свёрнутой игры нужен ночной режим.")
                else:
                    status=arg["detail"] or engine.PHASES[arg["phase"]]
                self.ready_label.setText(status)
                self.s["phase"].setText(engine.PHASES[arg["phase"]] if arg["log"] else "Журнал недоступен")
                for k in ("uptime","downtime"):self.s[k].setText(duration(arg[k]))
                for k in ("disruptions","restored"):self.s[k].setText(str(arg[k]))
                self.s["countdown"].setText(f'{arg["countdown"]} с' if arg["countdown"] else "—")

    def calibrate(self,group):
        if os.name!="nt" or self.worker or self.calibrating:
            return
        self.calibrating=True
        self.log("Через 5 секунд захвачу только активное окно HiTech.")
        self.showMinimized()
        Q.QTimer.singleShot(5000,lambda:self.snapshot(group))

    def snapshot(self,group):
        if not self.calibrating:return
        self.calibrating=False
        try:
            game=win.find_game()
            if not game:raise win.Guarded("Окно HiTech не найдено или их несколько.")
            frame,_=win.capture(game)
        except Exception as exc:
            self.open_window(); T.QMessageBox.warning(self,"Не удалось снять экран",str(exc)); return
        self.open_window()
        if Selection(self,frame,group,self.vision).exec():
            self.log("Разметка сохранена."); self.refresh_ready()

    def simulate(self):
        from .simulation import scenarios
        rows=scenarios()
        for title,ok in rows: self.log(f"Симуляция: {'OK' if ok else 'ОШИБКА'} · {title}")
        self.tabs.setCurrentWidget(self.journal)
        T.QMessageBox.information(self,"Симуляция",f"Пройдено: {sum(ok for _,ok in rows)} из {len(rows)}. Реальных кликов и сетевых запросов не было.")

    def open_window(self):
        self.showNormal(); self.raise_(); self.activateWindow()

    def quit(self):
        self.quitting=True
        self.stop()
        if self.key_ok:
            win.user.UnregisterHotKey(None,self.key_id); self.key_ok=False
        if self.hotkey_filter is not None:
            T.QApplication.instance().removeNativeEventFilter(self.hotkey_filter)
            self.hotkey_filter=None
        self.tray.hide()
        if self.worker and self.worker.is_alive():
            self.worker.join(timeout=3)
        T.QApplication.instance().quit()

    def closeEvent(self,event):
        if not self.quitting and self.tray_cb.isChecked() and self.tray.isVisible():
            self.hide(); event.ignore()
        else:
            self.quit(); event.accept()

def main():
    win.set_dpi()
    smoke="--smoke" in sys.argv
    app=T.QApplication([sys.argv[0]])
    app.setApplicationName("MC Reconnect")
    app.setStyle("Fusion"); app.setStyleSheet(THEME)
    mutex=win.single_instance() if os.name=="nt" else None
    if os.name=="nt" and not mutex:
        T.QMessageBox.information(None,"MC Reconnect","Программа уже запущена. Посмотри в системном трее.")
        return 2
    try:
        w=Window(smoke=smoke); w.show()
        if smoke: Q.QTimer.singleShot(300,w.quit)
        return app.exec()
    finally:
        if mutex:win.kernel.CloseHandle(mutex)
