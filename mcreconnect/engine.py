"""Orchestrate one read-only monitor and safely gated click sequence."""
from __future__ import annotations

import socket
import re
from datetime import datetime
import threading
import time
from pathlib import Path
from queue import SimpleQueue
from dataclasses import dataclass

from . import core

HOST = "proxy1.mcskill.ru"
PORT = 46700

PHASES={"monitor":"Наблюдение","wait":"Ожидание попытки","menu":"Проверка меню выбора сети",
        "join":"Ожидание загрузки мира","blocked":"Автодействия остановлены"}

class WaitForGuard(RuntimeError):
    pass

@dataclass(frozen=True)
class Config:
    path: Path
    delays: tuple[int,...]
    night: bool
    marker: str
    idle: float = 6.
    confirmed_s5: bool = True
    restart_delay: int = 180

    def __post_init__(self):
        if not 1 <= self.restart_delay <= 3600:
            raise ValueError("Пауза при рестарте должна быть от 1 до 3600 секунд.")

class NetworkProbe:
    _inflight=threading.Lock()
    def __init__(self):
        self.result = None
        self.done = threading.Event()
    def start(self):
        if not self._inflight.acquire(blocking=False):
            self.result=False
            self.done.set()
            return
        def check():
            try:
                with socket.create_connection((HOST, PORT), timeout=2.0):
                    self.result=True
            except OSError:
                self.result=False
            finally:
                self._inflight.release()
                self.done.set()
        threading.Thread(target=check,daemon=True,name="MC TCP probe").start()

class Engine:
    """Drive short steps. All input is conditional on a fresh same-window capture."""
    def __init__(self,cfg,system,vision,notify,stop,now):
        self.cfg,self.sys,self.vision,self.notify,self.stop=cfg,system,vision,notify,stop
        self.p=core.Policy(cfg.delays,started=now)
        self.game=None
        self.original=None
        self.restore_during=0.
        self.lastmsg=None
        self.probe=None
        self.probe_start=0.
        self.was_present=False
        self.gate_deadline=0.
        self.next_visual=0.
        self.menu_from_back=False
        self.armed=cfg.confirmed_s5
        self.paused_at=None
        self.join_detector=None
        self.retry_from_join=False
        self.restart_seen=False

    def msg(self,text):
        if text!=self.lastmsg:
            self.notify(text)
            self.lastmsg=text

    def log_event(self,line):
        if self.cfg.marker!=core.AUTO_MARKER:
            return core.classify(line,self.cfg.marker)
        event=core.classify(line)
        if self.p.phase!="join" or event in {core.Event.STOP,core.Event.TECHNICAL}:
            self.join_detector=None
            return event
        if self.join_detector is None:
            self.join_detector=core.ModernFixJoin()
        if self.join_detector.feed(line):
            self.join_detector=None
            return core.Event.JOINED
        return event

    def consume_line(self,line,now):
        event=self.log_event(line)
        if event is not None:
            restart=event is core.Event.TECHNICAL and core.server_closed(line)
            self.event(event,now,server_closed=restart)
        return event

    def event(self,event,now,*,server_closed=False):
        ph=self.p.phase
        if event is core.Event.ROUTE and ph=="join":
            return
        if event in {core.Event.STOP,core.Event.ROUTE}:
            self.armed=False
            if ph in {"wait","menu","join"}:
                self.abort("Ручное подключение или неподдерживаемая причина. Для автоматики заново подтверди S5 и перезапусти мониторинг.",now)
            else:
                self.p.phase="blocked"
                self.msg("Автовход отключён после ручного подключения или неподдерживаемой причины. Для автоматики перезапусти мониторинг.")
            return
        if event is core.Event.TECHNICAL and not self.armed:
            return
        self.p.event(event,now)
        if event is core.Event.JOINED and ph=="join":
            self.msg("Загрузка мира подтверждена настроенной строкой журнала.")
            self.restore_during=now+90
            self.menu_from_back=False
        if event is core.Event.JOINED and ph in {"wait","menu"}:
            self.msg("Вход подтверждён без автоматического подключения.")
            self.restore_during=now+90
            self.menu_from_back=False
        if event is core.Event.TECHNICAL and ph in {"monitor","blocked"}:
            self.retry_from_join=False
            self.restart_seen=False
            if not server_closed:
                self.msg(f"Техническое отключение. Проверка экрана через {self.cfg.delays[0]} с.")
            self.gate_deadline=0.
            self.probe=None
        # A transport error may precede the S5 shutdown reason in the same poll.
        # Apply the long wait only once and never push back an ongoing retry.
        if (server_closed and not self.restart_seen and self.p.phase=="wait"
                and not self.p.confirmed and not self.retry_from_join and not self.p.index):
            self.restart_seen=True
            self.p.deadline=now+self.cfg.restart_delay
            self.msg(f"S5 закрыт на перезапуск. Первая попытка через {self.cfg.restart_delay} с.")
        if event is core.Event.TECHNICAL and ph=="join":
            self.retry_from_join=True
            self.gate_deadline=0.
            self.msg(f"Сервер пока недоступен. Повтор через {int(self.p.deadline-now)} с.")
            self.restore_during=now+90
            self.menu_from_back=False
            self.probe=None

    def abort(self,text,now):
        self.armed=False
        self.msg(text)
        self.p.finish(now,"blocked")
        self.join_detector=None
        self.restore_during=now+90
        self.menu_from_back=False
        self.probe=None
        self.paused_at=None

    def _retry(self,now,text):
        self.msg(text)
        self.p.retry(now)
        self.restore_during=now+90
        self.probe=None

    def _restore(self,now):
        if self.original is None or not self.restore_during:
            return
        if now>=self.restore_during:
            self.original=None
            self.restore_during=0.
            self.msg("Автовосстановление окна пропущено: Windows не дала безопасно изменить состояние.")
            return
        try:
            if self.sys.restore(self.original,self.cfg.idle):
                self.original=None
                self.restore_during=0.
        except (OSError,RuntimeError):
            pass

    def finish(self,now):
        # Stopping never sends input or steals focus. Minimize only when safe.
        if self.original is not None:
            try:
                if not self.sys.restore(self.original,self.cfg.idle):
                    self.msg("После остановки оставил окно как есть: не было безопасно менять фокус.")
            except Exception:
                pass

    def tick(self,now,game):
        if game and self.game and self.game!=game:
            self.armed=False
            self.original=None
            self.abort("Окно HiTech сменилось. Подтверди S5 заново.",now)
        self.game=game
        if self.stop():
            return
        if not game:
            if self.was_present:
                self.armed=False
                self.abort("Minecraft закрыт или найдено несколько подходящих окон. Действия отменены.",now)
            self.was_present=False
            self.original=None
            return
        self.was_present=True
        if self.original is not None and self.original.game!=game:
            self.original=None
            if self.p.pending:
                self.abort("Окно игры сменилось. Текущая попытка отменена.",now)
        self._restore(now)
        if not self.p.pending:
            return
        if not self.cfg.confirmed_s5 or not core.marker_key(self.cfg.marker) or not self.vision.ready:
            self.abort("Только наблюдение: сначала нужна калибровка обоих экранов, строка загрузки мира и подтверждение S5.",now)
            return
        if self.p.phase=="join":
            if now>=self.p.deadline:
                self.abort("Нет подтверждения загрузки мира. Новую попытку без технической ошибки не запускаю.",now)
            return
        if self.p.phase=="wait" and now<self.p.deadline:
            return
        ready=getattr(self.sys,"ready_for_ui",None)
        if ready is not None and not ready(self.cfg.idle):
            if self.paused_at is None:self.paused_at=now
            self.msg("Пауза: Windows заблокирована или пользователь активен.")
            return
        if self.paused_at is not None:
            paused=now-self.paused_at
            if self.p.phase=="menu": self.p.deadline+=paused
            if self.gate_deadline: self.gate_deadline+=paused
            self.paused_at=None
        if self.p.phase=="menu" and now>=self.p.deadline:
            self.abort("Не подтверждены меню и Россия №1. Ничего больше не нажимаю.",now)
            return
        if now<self.next_visual:
            return
        self.next_visual=now+.8
        if self.p.phase=="wait" and self.menu_from_back:
            self.p.phase="menu"
            self.p.deadline=now+25
        if self.p.phase=="wait" and self.probe is not None:
            if not self.probe.done.is_set() and now-self.probe_start<5:
                return
            if not self.probe.result:
                self._retry(now,"TCP до прокси недоступен. Повторю проверку по таймеру.")
                return
        try:
            if self.original is None:
                self.original=self.sys.prepare(game,self.cfg.night,self.cfg.idle)
            frame,rect=self.sys.capture(game)
        except self.sys.Guarded as e:
            self.msg(str(e))
            return
        if self.p.phase=="wait":
            hits=self.vision.screen(frame,"disconnect")
            # Some failed joins return straight to the network menu. This path
            # requires a confirmed failed automatic join and all three anchors.
            if not hits and self.retry_from_join and self.vision.screen(frame,"network"):
                self.p.phase="menu"
                self.p.deadline=now+25
                self.menu_from_back=True
                self.gate_deadline=0.
                self.retry_from_join=False
                self.msg("Снова открыто меню России №1. Проверяю доступность прокси.")
                return
            if not hits:
                if not self.gate_deadline:
                    self.gate_deadline=now+12
                if now>=self.gate_deadline:
                    self.abort("Экран отключения не распознан. Ничего не нажимаю.",now)
                return
            self.p.confirm()
            self.gate_deadline=0.
            if self.probe is None:
                self.probe=NetworkProbe()
                self.probe_start=now
                self.probe.start()
                return
            if self.sys.click(game,rect,hits["disconnect_back"].point,self.cfg.idle,self.stop):
                self.p.phase="menu"
                self.p.deadline=now+25
                self.menu_from_back=True
                self.probe=None
                self.msg("Нажал возврат к выбору сети. Ищу подтверждение России №1.")
            else:
                self.msg("Нажатие отменено. Проверь фокус HiTech и доступ к вводу.")
            return
        hits=self.vision.screen(frame,"network")
        if not hits:
            return
        if self.probe is None:
            self.probe=NetworkProbe()
            self.probe_start=now
            self.probe.start()
            return
        if not self.probe.done.is_set() and now-self.probe_start<5:
            return
        if not self.probe.result:
            self._retry(now,"Прокси стал недоступен. Следующая проверка по таймеру.")
            return
        if self.sys.click(game,rect,hits["play"].point,self.cfg.idle,self.stop):
            self.p.phase="join"
            self.retry_from_join=False
            self.join_detector=None
            self.p.deadline=now+105
            self.menu_from_back=False
            self.probe=None
            self.msg("Нажал «Играть». Жду подтверждения загрузки мира.")
        else:
            self.msg("Нажатие отменено. Проверь фокус HiTech и доступ к вводу.")

def log_batch(e, tail, lines, game, now, wall, started):
    """Continue an idle monitor across the daily rollover, never replay a log."""
    if tail.reset:
        e.join_detector=None
        same_window=game is not None and game==e.game and e.was_present
        midnight=wall.replace(hour=0,minute=0,second=0,microsecond=0)
        daily=(started<midnight and 0 <= (wall-midnight).total_seconds() <= 180
               and tail.path.name.casefold()=="latest.log")
        if not (daily and same_window and e.armed and e.p.phase=="monitor"):
            e.armed=False
            e.abort("Журнал заменён или очищен. Проверь S5 и перезапусти мониторинг.",now)
            # Ignore all bytes in the replacement, even for a multi-MB file.
            tail.prime()
            return
        e.msg("Смена суток. Журнал обновлён, слежение за тем же окном HiTech продолжается.")
        if tail.offset >= tail.LIMIT:
            # This is not a normal small first batch from the new log.
            tail.prime()
            e.armed=False
            e.abort("Слишком большой новый журнал. Проверь S5 и перезапусти мониторинг.",now)
            return
        # A partial line at the boundary may belong to a previous session.
        if tail.carry:
            tail.dropping=True
        # Keep stop/route protections. Act on a disconnect from the first
        # batch only if it has a fresh local timestamp for this new day.
        def recent(line):
            stamp=line.partition("]")[0][1:]
            month=("янв","фев","мар","апр","ма","июн","июл","авг","сен","окт","ноя","дек")[wall.month-1]
            stamp=stamp.replace("T"," ")
            date,_,clock=stamp.partition(" ")
            if date!=wall.date().isoformat() and not re.fullmatch(
                    rf"0?{wall.day}{month}[а-яё]{{0,2}}\.?{wall.year}",date,re.I):
                return False
            try:
                hh,mm,ss=map(int,clock[:8].split(":"))
                event_time=wall.replace(hour=hh,minute=mm,second=ss,microsecond=0)
            except ValueError:
                return False
            return -1 <= (wall-event_time).total_seconds() <= 5
        lines=[s for s in lines if core.classify(s) is not core.Event.TECHNICAL or recent(s)]
    if not game:
        return
    for line in lines:
        if e.consume_line(line,now) is core.Event.STOP:
            break


def run_worker(cfg,system,vision,queue: SimpleQueue,stop: threading.Event):
    def notify(s):
        queue.put(("log",s))
    def make(now):
        return Engine(cfg,system,vision,notify,stop.is_set,now)
    e=make(time.monotonic())
    started=datetime.now()
    tail=core.Tail(cfg.path)
    last_game=None
    next_scan=0.
    try:
        while not stop.is_set():
            now=time.monotonic()
            if now>=next_scan:
                last_game=system.find_game()
                next_scan=now+1.25
            lines=tail.poll()
            wall=datetime.now()
            if tail.reset:
                last_game=system.find_game()
            log_batch(e,tail,lines,last_game,now,wall,started)
            if tail.reset:
                started=wall
            e.tick(now,last_game)
            queue.put(("state",dict(e.p.snapshot(now),game=bool(last_game),log=tail.available,armed=e.armed,detail=e.lastmsg)))
            stop.wait(.42)
    except Exception as exc:
        notify(f"Безопасная остановка из-за ошибки {type(exc).__name__}. Проверь окно и доступ к журналу.")
    finally:
        e.finish(time.monotonic())
        queue.put(("stopped",None))
