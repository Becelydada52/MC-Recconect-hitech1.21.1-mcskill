"""Model scenarios use real state machine, fake Windows, fake network and virtual clock."""
from dataclasses import dataclass
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Event
from unittest.mock import patch

from . import core, engine

TECH = '[16:00:00] [Render thread/INFO] [mcskill/client]: Client disconnected with reason: Вы были кикнуты с сервера s5: Сервер закрыт'
MARKER = '[16:01:00] [Render thread/INFO] [simulation/world]: [SIMULATION] world initialized'
RESET = '[16:00:00] [Netty Client IO #4/ERROR] [simulation/network]: Connection reset'
AUTH = '[16:00:05] [Render thread/ERROR] [simulation/session]: Failed to authenticate'
MANUAL = '[16:00:00] [Render thread/INFO] [mcskill/client]: Client disconnected with reason: Disconnected'
ROUTE = '[16:01:00] [Render thread/INFO] [minecraft/client]: Connecting to proxy1.mcskill.ru, 46700'

class MockGuard(RuntimeError): pass

@dataclass(frozen=True)
class MockOriginal:
    game: str
    minimized: bool

class MockSystem:
    Guarded=MockGuard
    def __init__(self):
        self.clicks=[]
        self.screen="disconnect"
        self.mini=False
        self.ok=True
        self.width=900
        self.lock=False
    def prepare(self,game,night,idle):
        if self.lock: raise MockGuard("Экран заблокирован")
        original=MockOriginal(game,self.mini)
        if self.mini:
            if not night: raise MockGuard("Окно свёрнуто")
            self.mini=False
        return original
    def restore(self,original,idle):
        if self.lock:return False
        self.mini=original.minimized
        return True
    def capture(self,game):
        if self.lock:raise MockGuard("Экран заблокирован")
        return self.screen,(0,0,self.width,600)
    def click(self,game,rect,point,idle,stop):
        if self.lock or stop(): return False
        self.clicks.append((self.screen,rect,point))
        self.screen="network" if self.screen=="disconnect" else "joining"
        return True

@dataclass(frozen=True)
class Spot:
    point: tuple[int,int]

class MockVision:
    ready=True
    def screen(self,frame,group):
        if frame!=group:return None
        return {"disconnect_back":Spot((10,20))} if frame=="disconnect" else {"play":Spot((20,30))}

def scenario(case):
    sys=MockSystem()
    stop=Event()
    messages=[]
    class MockProbe:
        def __init__(self):
            self.result=sys.ok
            self.done=Event()
        def start(self):
            self.done.set()
    with patch.object(engine,"NetworkProbe",MockProbe):
        e=engine.Engine(engine.Config(Path("unused"),(15,30,60,120),True,MARKER),sys,MockVision(),messages.append,stop.is_set,0)
        def feed(line,t=0):e.event(core.classify(line,MARKER),t)
        def tick(*times,game="HiTech"):
            for t in times:e.tick(t,game)
        if case in {"restart","s5_retry","direct_menu","stop_on_retry"}:
            e=engine.Engine(engine.Config(Path("unused"),(15,30),True,MARKER),sys,MockVision(),messages.append,stop.is_set,0)
            busy=TECH.replace(core.S5_CLOSED, core.S5_BUSY)
            e.consume_line(TECH,0)
            e.consume_line(TECH,1)
            tick(15,179)
            assert not sys.clicks and e.p.deadline==180
            tick(180,181,187,188)
            assert e.p.phase=="join" and not e.p.restored
            e.consume_line(ROUTE,189)
            assert not e.p.restored
            now=190
            if case=="stop_on_retry":
                e.consume_line(busy,now)
                e.consume_line(MANUAL,now+1)
                tick(now+31,now+40)
                assert not e.armed and e.p.phase=="blocked" and len(sys.clicks)==2
                return True
            direct=case=="direct_menu"
            attempts=0 if case=="restart" else 3
            for i in range(attempts):
                before=len(sys.clicks)
                sys.screen="network" if direct else "disconnect"
                e.consume_line(busy,now)
                assert e.p.deadline==now+30 and e.armed
                tick(now+29)
                assert len(sys.clicks)==before
                tick(now+30,now+31,now+37,now+38)
                assert e.p.phase=="join" and len(sys.clicks)==before+(1 if direct else 2)
                e.consume_line(ROUTE,now+39)
                now+=40
            e.consume_line(MARKER,now)
            tick(now)
            assert e.p.restored==1 and e.p.disruptions==1 and e.p.phase=="monitor"
        elif case in {"ordinary_30", "unknown_reason_repeat", "policy_stops", "ignore_pinger", "restart_race", "blocked_recheck"}:
            e=engine.Engine(engine.Config(Path("unused"),(30,),True,MARKER),sys,MockVision(),messages.append,stop.is_set,0)
            unknown=TECH.replace(core.S5_CLOSED,"Вы были кикнуты с сервера s5: Соединение завершилось с ошибкой X42")
            if case=="ordinary_30":
                assert core.Policy().delays==(30,)
                assert core.migrate_intervals("15, 30",has_restart_delay=True)=="30"
                assert core.migrate_intervals("15;30;60;120",has_restart_delay=False)=="30"
                assert core.migrate_intervals("25, 45",has_restart_delay=True)=="25, 45"
                e.consume_line(RESET,0)
                tick(29)
                assert not sys.clicks and e.p.deadline==30
                tick(30,31,32,33)
                assert e.p.phase=="join" and len(sys.clicks)==2
            elif case=="unknown_reason_repeat":
                assert e.consume_line(unknown,0) is core.Event.TECHNICAL
                now=0
                for attempt in range(12):
                    before=len(sys.clicks)
                    assert e.p.deadline==now+30 and e.armed
                    tick(now+29)
                    assert len(sys.clicks)==before
                    tick(now+30,now+31,now+32,now+33)
                    assert len(sys.clicks)==before+2 and e.p.phase=="join"
                    now+=34
                    if attempt<11:
                        sys.screen="disconnect"
                        assert e.consume_line(unknown,now) is core.Event.TECHNICAL
                e.consume_line(MARKER,now)
                assert e.p.phase=="monitor" and e.p.restored==1 and e.p.disruptions==1
            elif case=="policy_stops":
                for reason in ("You are banned!", "Вас забанили.", "Доступ запрещён", "Invalid session (Try restarting your game)", "Not whitelisted", "Kicked for inactivity", "Кик за бездействие", "Disconnected", "Отменено"):
                    test=unknown.replace("Соединение завершилось с ошибкой X42",reason)
                    assert core.classify(test) is core.Event.STOP,reason
                e.consume_line(unknown,0)
                e.consume_line(unknown.replace("Соединение завершилось с ошибкой X42","Недействительная сессия"),1)
                tick(35)
                assert not sys.clicks and not e.armed and e.p.phase=="blocked"
            elif case=="ignore_pinger":
                pinger=unknown.replace("mcskill/client","net.minecraft.client.multiplayer.ServerStatusPinger")
                spoof=unknown.replace("mcskill/client","some.mod")
                for line in (pinger,spoof,RESET.replace("simulation/network","net.minecraft.client.multiplayer.ServerStatusPinger")):
                    assert e.consume_line(line,0) is None
                tick(30,67)
                assert not sys.clicks and e.p.phase=="monitor"
            elif case=="restart_race":
                e.consume_line(RESET,0)
                e.consume_line(TECH,1)
                e.consume_line(TECH,2)
                tick(30,180)
                assert not sys.clicks and e.p.deadline==181
                tick(181,182,183,184)
                assert e.p.phase=="join"
                sys.screen="disconnect"
                e.consume_line(TECH,185)
                assert e.p.deadline==215
            else:
                sys.screen="network"
                e.consume_line(unknown,0)
                tick(30,43)
                assert not sys.clicks and e.p.phase=="blocked"
        elif case=="internet":
            sys.ok=False; feed(RESET); tick(15,16)
            assert not sys.clicks and e.p.deadline==46
            sys.ok=True; tick(46,47,54,55)
            assert e.p.phase=="join"
        elif case=="backoff":
            feed(TECH); tick(15,16,22,23)
            for t,next_t in ((24,54),(62,122),(130,250),(258,378),(386,506)):
                assert e.p.phase=="join"
                sys.screen="disconnect"; feed(TECH,t)
                assert e.p.deadline==next_t
                tick(next_t,next_t+1,next_t+7,next_t+8)
        elif case=="manual":
            feed(MANUAL); feed(TECH,1); tick(18,19,20)
            assert not sys.clicks and not e.armed
        elif case=="mini":
            sys.mini=True; feed(TECH); tick(15,16,22,23)
            assert not sys.mini and e.p.phase=="join"
            feed(MARKER,34); tick(35)
            assert sys.mini
        elif case=="resize":
            feed(TECH); tick(15)
            sys.width=1400; tick(16,22,23)
            assert all(c[1][2]==1400 for c in sys.clicks)
        elif case=="unknown":
            sys.screen="unrecognized"; feed(TECH); tick(15,28)
            assert e.p.phase=="blocked" and not sys.clicks
        elif case=="auth":
            feed(TECH); tick(15,16,22,23)
            feed(AUTH,24); sys.screen="disconnect"; tick(200,201)
            assert e.p.phase=="blocked" and len(sys.clicks)==2 and not e.p.restored
        elif case=="locked":
            sys.lock=True; feed(TECH); tick(15,20,50)
            assert not sys.clicks
            sys.lock=False; tick(51,52,59,60)
            assert sys.clicks
        elif case=="missing_join":
            feed(TECH); tick(15,16,22,23,129)
            assert e.p.phase=="blocked" and not e.p.restored
        elif case=="panic":
            feed(TECH); tick(15); stop.set(); tick(16)
            assert not sys.clicks
        elif case=="wrong_row":
            feed(TECH); tick(15,16); sys.screen="wrong_row"
            tick(22,42)
            assert len(sys.clicks)==1 and e.p.phase=="blocked"
        elif case=="tail":
            with TemporaryDirectory() as d:
                p=Path(d)/"latest.log"; p.write_text(TECH+"\n",encoding="utf-8")
                tail=core.Tail(p); assert not tail.poll()
                with p.open("a",encoding="utf-8") as file:file.write(AUTH+"\n")
                assert tail.poll()==[AUTH]
                p.rename(p.with_suffix(".old"))
                p.write_text(RESET+"\n",encoding="utf-8")
                assert tail.poll()==[RESET] and tail.reset
                p.write_text(MANUAL+"\n",encoding="utf-8")
                assert tail.poll()==[MANUAL] and tail.reset
        else: raise ValueError(case)
    return True

CASES={
    "ordinary_30":"Обычный обрыв: первая попытка через 30 секунд",
    "unknown_reason_repeat":"Неизвестный текст ошибки: 12 попыток и подтверждённый вход",
    "policy_stops":"Бан, белый список, ручной выход и сессия не повторяются",
    "ignore_pinger":"Проверка списка серверов и неизвестный источник игнорируются",
    "restart_race":"Первая пауза рестарта сохраняется, повтор через 30 секунд",
    "blocked_recheck":"Меню без подтверждённого экрана обрыва не нажимается",
    "restart":"Рестарт S5 и ожидание 180 секунд",
    "s5_retry":"Три отказа S5 и повторы каждые 30 секунд",
    "direct_menu":"Повтор при возврате в меню России №1",
    "stop_on_retry":"Ручной выход во время ожидания повтора",
    "internet":"Временно нет доступа к прокси",
    "backoff":"Пользовательские интервалы 15/30/60/120/120","manual":"Ручной выход",
    "mini":"Свёрнутое окно и повторное сворачивание","resize":"Новые границы после изменения размера",
    "unknown":"Неизвестный экран","tail":"Пересоздание и очистка latest.log","auth":"Ошибка авторизации",
    "locked":"Блокировка рабочего стола","missing_join":"Нет подтверждения загрузки",
    "panic":"Аварийная остановка до клика","wrong_row":"Другая или неподтверждённая сеть",
}

def scenarios():
    rows=[]
    for case,title in CASES.items():
        try:rows.append((title,scenario(case)))
        except Exception as exc:rows.append((f"{title}: {type(exc).__name__} {exc}",False))
    return rows

if __name__=="__main__":
    results=scenarios()
    for title,ok in results:print("OK" if ok else "FAIL",title)
    raise SystemExit(0 if all(ok for _,ok in results) else 1)
