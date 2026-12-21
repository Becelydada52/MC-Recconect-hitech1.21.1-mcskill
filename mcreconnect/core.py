"""Log parsing and reconnect policy, with no GUI or OS dependencies."""
from __future__ import annotations

import os
import re
from dataclasses import dataclass
from enum import Enum
from pathlib import Path

class Event(Enum):
    TECHNICAL = "technical"
    STOP = "stop"
    JOINED = "joined"
    ROUTE = "route"

# NeoForge uses the Java locale for the month, e.g. [19дек.2026 22:43:30.584].
_RU_MONTH = r"(?:янв|февр?|мар(?:та)?|апр|ма[йя]|июн[ья]?|июл[ья]?|авг|сент?|окт|нояб?|дек)\.?"
HEADER = re.compile(
    rf"^\[(?:[0-9]{{4}}-[0-9]{{2}}-[0-9]{{2}}[ T]|(?:0?[1-9]|[12][0-9]|3[01]){_RU_MONTH}[0-9]{{4}} )?"
    r"(?:[01][0-9]|2[0-3]):[0-5][0-9]:[0-5][0-9](?:[.,][0-9]+)?\]"
    r"[ \t]*\[([^/\]\r\n]+)/(TRACE|DEBUG|INFO|WARN|ERROR|FATAL)\]"
    r"(?:[ \t]*\[([^\]\r\n]*)\])?[ \t]*:[ \t]*([^\r\n]*)$", re.I)
REASON = "Client disconnected with reason:"
S5_CLOSED = "Вы были кикнуты с сервера s5: Сервер закрыт"
S5_BUSY = "Не удалось подключить вас к серверу s5. Пожалуйста, попробуйте снова через некоторое время."
S5_REASONS = (
    S5_CLOSED,
    "Вы были кикнуты с сервера s5: На сервере произошла внутренняя ошибка подключения.",
    S5_BUSY,
)
NET = re.compile(r"(?:Internal Exception:[ \t]*)?(?:io\.netty\.[\w.$]+:\s*|java\.[\w.$]+:\s*)*"
                 r"(?:Connection reset(?: by peer)?|Connection timed out|"
                 r"Connection refused|Network is unreachable|Timed out|Read timed out|End of stream|Broken pipe|EOFException)"
                 r"(?:\s*(?::\s*/?[\w.\[\]:%-]+|/\S+))?[.!]?", re.I)
UNSAFE_LOGGER = re.compile(r"chat|tellraw|whisper", re.I)
AUTH = re.compile(r"^(?:Failed to (?:log in|authenticate|verify username)|Invalid session)(?:\b|:)", re.I)
# User exits and permanent/account/access failures must not turn into retries,
# including when the client wraps the reason in a proxy kick prefix.
MANUAL_REASON = re.compile(
    r"(?:disconnect(?:ed|ing)?|quit(?: game)?|left(?: the (?:game|server))?|"
    r"connection closed by (?:the )?client|client disconnected|"
    r"отменено|отмена|cancel(?:led|ed)?|отключено|отключение|отключился|отключение клиентом|вы отключились|вы вышли|выход из (?:игры|сервера))",
    re.I,
)
NO_RETRY_REASON = re.compile(
    r"\b(?:ban(?:ned|ishment)?|blacklist(?:ed)?|not whitelisted|white[ -]?list(?:ed)?|"
    r"access denied|not authori[sz]ed|permission denied|kicked by (?:an? )?(?:admin(?:istrator)?|moderator)|"
    r"failed to (?:log in|authenticate|verify username)|invalid session|expired session|"
    r"(?:session|token) (?:expired|invalid)|unauthenticated|online[ -]mode|"
    r"(?:authentication|authorization|login|log[ -]?in) (?:failed|required|error)|"
    r"captcha|afk|inactivity|idling|duplicate login|already (?:connected|logged in)|"
    r"incompatible (?:client|server|version)|outdated (?:client|server)|"
    r"mod(?:s| list)? mismatch|missing (?:required )?mods|version mismatch)\b"
    r"|\b(?:бан[аеуы]?|забан[а-яё]*|заблокирован[а-яё]*|блокировк[а-яё]*|"
    r"бел[а-яё]+ спис[а-яё]+|вайтлист[а-яё]*|доступ (?:запрещ[её]н|ограничен)|"
    r"нет (?:прав|доступа)|кикнут[а-яё]* (?:администратором|модератором)|"
    r"авторизаци[а-яё]*|аутентификаци[а-яё]*|не удалось (?:войти|проверить имя)|"
    r"вход не выполнен|(?:войдите|перезайдите) в аккаунт|"
    r"(?:недействительн[а-яё]*|просроченн[а-яё]*|истекш[а-яё]*) сесси[а-яё]*|"
    r"(?:срок (?:действия )?сессии|сесси[а-яё]*) ист[её]к[а-яё]*|"
    r"капч[а-яё]*|афк|бездействи[а-яё]*|несовместим[а-яё]* верси[а-яё]*|"
    r"устарел[а-яё]* клиент|отсутствуют моды|вы уже (?:подключены|вошли))\b",
    re.I,
)
_PROXY_KICK_PREFIX = re.compile(r"^(?:Вы были кикнуты с сервера s5|Kicked from (?:server )?s5)\s*:\s*", re.I)
CHAT = re.compile(r"^(?:\[(?:CHAT|SYSTEM)\]|<[^>]+>)", re.I)


# A sentinel distinct from any literal log line. Only the stateful detector can
# produce the corresponding signal. The UI may still validate it via marker_key.
AUTO_MARKER = "auto:modernfix"
_CONNECT_SCREEN = "net.minecraft.client.gui.screens.ConnectScreen"
_PACKET_LISTENER = "net.minecraft.client.multiplayer.ClientCommonPacketListenerImpl"
_CLIENT_LOGGERS = {_PACKET_LISTENER, "mcskill/client", "minecraft/client"}
_NETWORK_LOGGERS = _CLIENT_LOGGERS | {
    "net.minecraft.network.Connection", _CONNECT_SCREEN, "simulation/network",
}
_NETWORK_THREAD = re.compile(r"(?:Render thread|Netty (?:Client|Epoll) IO #[0-9]+)")
_ROUTE = re.compile(r"^(?:Connecting to|Подключение к)\s+\S", re.I)
_TARGET = re.compile(r"Connecting to proxy1\.mcskill\.ru(?:, |:)46700")
_MODERNFIX = ("Render thread", "WARN", "ModernFix/")
_SECONDS = r"[0-9]+(?:[.,][0-9]+)? seconds"
_IN_GAME = re.compile(r"Time from main menu to in-game was " + _SECONDS)
_WORLD_OPEN = re.compile(r"Total time to load game and open world was " + _SECONDS)
_TIME = re.compile(r"([0-9]{2}):([0-9]{2}):([0-9]{2}(?:[.,][0-9]+)?)\]")


def _pinger(logger: str) -> bool:
    return logger.rstrip("/").rsplit(".", 1)[-1] == "ServerStatusPinger"


def parse_record(line: str):
    line = line.rstrip("\r\n")
    m = HEADER.fullmatch(line)
    if not m:
        return None
    thread, level, logger, body = m.groups()
    if CHAT.match(body) or (logger and UNSAFE_LOGGER.search(logger)):
        return None
    return thread, level, logger or "", body

def classify(line: str, marker: str = "") -> Event | None:
    """Classify one record. AUTO_MARKER also needs ModernFixJoin.feed()."""
    record = parse_record(line)
    if record is None:
        # Preserve the bare one-line diagnostic used by some custom clients.
        if not line.startswith(REASON) or any(c in line.rstrip("\r\n") for c in "\r\n"):
            return None
        thread, level, logger, body = "", "INFO", "", line.strip()
    else:
        thread, level, logger, body = record
    source = logger.removesuffix("/")
    if _pinger(source):
        return None
    if body.startswith(REASON):
        if record and (thread != "Render thread" or source not in _CLIENT_LOGGERS
                       or level not in {"INFO", "WARN", "ERROR"}):
            return None
        reason = body[len(REASON):].strip()
        if reason.rstrip(".").casefold() in {r.rstrip(".").casefold() for r in S5_REASONS} or NET.fullmatch(reason):
            return Event.TECHNICAL
        # A nonempty terminal reason from the trusted client is different
        # from a server-list ping, arbitrary log error, or bare text. Unknown
        # text still requires the live calibrated return button before input.
        policy_reason = _PROXY_KICK_PREFIX.sub("", reason).strip(" .!\t")
        if (not record or not policy_reason or MANUAL_REASON.fullmatch(policy_reason)
                or NO_RETRY_REASON.search(reason)):
            return Event.STOP
        return Event.TECHNICAL
    if level in {"WARN", "ERROR", "FATAL", "INFO"} and AUTH.match(body):
        return Event.STOP
    if (level in {"WARN", "ERROR"} and source in _NETWORK_LOGGERS
            and _NETWORK_THREAD.fullmatch(thread) and NET.fullmatch(body)):
        return Event.TECHNICAL
    if _ROUTE.match(body):
        if (thread == "Render thread" and level == "INFO"
                and source in {_CONNECT_SCREEN, "minecraft/client", "mcskill/client"}):
            return Event.ROUTE
        return None
    if marker and marker != AUTO_MARKER and (thread, logger, body) == marker_key(marker):
        return Event.JOINED
    return None


def server_closed(line: str) -> bool:
    """Distinguish the S5 restart only after the normal trust checks."""
    if classify(line) is not Event.TECHNICAL:
        return False
    record = parse_record(line)
    body = record[3] if record else line
    return (body.startswith(REASON) and
            body[len(REASON):].strip().rstrip(".").casefold() == S5_CLOSED.casefold())


def marker_key(line: str):
    if line == AUTO_MARKER:
        return _MODERNFIX[0], _MODERNFIX[2], AUTO_MARKER
    record = parse_record(line)
    if record is None:
        return None
    thread, _, logger, body = record
    if (not logger or _pinger(logger) or len(body) < 8 or NET.fullmatch(body)
            or _IN_GAME.fullmatch(body) or _WORLD_OPEN.fullmatch(body)
            or re.search(
                r"connect(?:ing|ed)|handshake|disconnect|logging in|login|authenticat|loading|joining|log in|подключ|загрузк|вход",
                body, re.I
            )):
        return None
    return thread, logger, body


def _seconds(line: str) -> float:
    # Caller has already validated the entire header. Use log time, so delayed
    # reads and replaying multiple records in one poll give the same result.
    h, m, s = _TIME.search(line).groups()
    return int(h) * 3600 + int(m) * 60 + float(s.replace(",", "."))


class ModernFixJoin:
    """One detector per join attempt. Feed every line, including ConnectScreen.

    A true result confirms a world opened on the expected multiplayer route.
    Only the engine knows whether this was its own attempt. It must gate the
    detector on phase == 'join' and reset it on cancellation or log rotation.
    """

    def __init__(self):
        self.reset()

    def reset(self) -> None:
        self._route: float | None = None
        self._first: float | None = None

    def feed(self, line: str) -> bool:
        record = parse_record(line)
        if self._first is not None:
            # The two ModernFix messages must be adjacent and nearly simultaneous.
            first = self._first
            self.reset()
            if record and record[:3] == _MODERNFIX and _WORLD_OPEN.fullmatch(record[3]):
                return (_seconds(line) - first) % 86400 <= 1
            # An intervening line invalidates the pair but may itself start a route.
        if record is None:
            if line.startswith(REASON):
                self.reset()
            return False

        thread, level, logger, body = record
        if _ROUTE.match(body):
            self.reset()
            if ((thread, level, logger) == ("Render thread", "INFO", _CONNECT_SCREEN + "/")
                    and _TARGET.fullmatch(body)):
                self._route = _seconds(line)
            return False
        if self._route is None:
            return False

        if (body.startswith(REASON) or AUTH.match(body)
                or (logger.removesuffix("/") in _NETWORK_LOGGERS and NET.fullmatch(body))
                or "IntegratedServer" in logger
                or body.startswith(("Starting integrated", "Preparing start region",
                                    "World map session finalized.", "Failed to connect",
                                    "Disconnected", "Lost connection"))):
            self.reset()
            return False

        if record[:3] == _MODERNFIX and _IN_GAME.fullmatch(body):
            now = _seconds(line)
            # Match the engine's 105-second join window, including midnight.
            if (now - self._route) % 86400 <= 105:
                self._first = now
            else:
                self.reset()
        elif _WORLD_OPEN.fullmatch(body):
            self.reset()
        return False


class Tail:
    """Track inode, byte position and recent bytes to detect overwrites/truncation."""
    LIMIT = 1024 * 1024
    def __init__(self, path: Path):
        self.path = Path(path)
        self.identity = None
        self.offset = 0
        self.carry = b""
        self.anchor = b""
        self.dropping = False
        self.reset = False
        self.available = False
        self._initial = True
        self.prime()

    def prime(self):
        try:
            with self.path.open("rb") as f:
                s = os.fstat(f.fileno())
                n = s.st_size
                f.seek(max(0, n - 128))
                self.anchor = f.read(min(128, n))
                self.offset = n
                self.dropping = bool(n and not self.anchor.endswith(b"\n"))
                self.identity = (s.st_dev, s.st_ino)
                self.available = True
                self._initial = False
        except OSError:
            self.identity = None

    def poll(self):
        self.reset = False
        try:
            with self.path.open("rb") as f:
                s = os.fstat(f.fileno())
                ident = (s.st_dev, s.st_ino)
                fresh = self.identity != ident or s.st_size < self.offset
                if not fresh and self.anchor:
                    f.seek(self.offset - len(self.anchor))
                    fresh = f.read(len(self.anchor)) != self.anchor
                if fresh:
                    self.reset = self.identity is not None
                    self.identity = ident
                    self.offset = 0
                    self.carry = self.anchor = b""
                    self.dropping = False
                    # If inaccessible at Start, do not replay arbitrary existing history.
                    if self._initial:
                        self.offset = s.st_size
                        f.seek(max(0, self.offset - 128))
                        self.anchor = f.read(min(128,self.offset))
                        self.dropping = bool(self.offset and not self.anchor.endswith(b"\n"))
                f.seek(self.offset)
                data = f.read(self.LIMIT)
                self.offset += len(data)
                self.anchor = (self.anchor + data)[-128:]
                self.available = True
                self._initial = False
        except OSError:
            self.available = False
            return []
        parts = (self.carry + data).split(b"\n")
        self.carry = parts.pop()
        if self.dropping and parts:
            parts.pop(0)
            self.dropping = False
        if len(self.carry) > self.LIMIT:
            self.carry = b""
            self.dropping = True
        return [b.decode("utf-8", "replace").rstrip("\r") for b in parts]

def migrate_intervals(value, *, has_restart_delay: bool) -> str:
    """Replace only the shipped legacy presets; preserve custom backoff."""
    text = str(value)
    values = tuple(part for part in re.split(r"[,;\s]+", text.strip()) if part)
    if values == ("15", "30") or (not has_restart_delay and values == ("15", "30", "60", "120")):
        return "30"
    return text


@dataclass
class Policy:
    delays: tuple[int, ...] = (30,)
    phase: str = "monitor"
    deadline: float = 0.
    started: float = 0.
    disruptions: int = 0
    restored: int = 0
    downtime: float = 0.
    since: float | None = None
    index: int = 0
    confirmed: bool = False
    paid_attempt: bool = False

    def __post_init__(self):
        if not self.delays or any(not 1 <= x <= 3600 for x in self.delays):
            raise ValueError("Интервалы должны быть от 1 до 3600 секунд")

    @property
    def pending(self):
        return self.phase in {"wait", "menu", "join"}

    def event(self, event: Event | None, now: float):
        if event is Event.STOP:
            if self.pending:
                self.finish(now, "blocked")
            return
        if event is Event.TECHNICAL:
            if self.phase in {"monitor", "blocked"}:
                self.since = now
                self.index = 0
                self.phase = "wait"
                self.deadline = now + self.delays[0]
                self.confirmed = False
                self.paid_attempt = False
            elif self.phase == "join":
                self.retry(now)
            return
        if event is Event.JOINED:
            if self.phase == "join":
                self.restored += 1
                self.finish(now, "monitor")
            elif self.pending:  # manual intervention, not an automatic success
                self.finish(now, "monitor")

    def confirm(self):
        if not self.confirmed:
            self.disruptions += 1
            self.confirmed = True

    def retry(self, now: float):
        self.index = min(self.index + 1, len(self.delays) - 1)
        self.phase = "wait"
        self.deadline = now + self.delays[self.index]

    def finish(self, now: float, phase="monitor"):
        if self.since is not None and self.confirmed:
            self.downtime += max(0., now - self.since)
        self.since = None
        self.confirmed = False
        self.paid_attempt = False
        self.deadline = 0.
        self.phase = phase

    def snapshot(self, now):
        return dict(phase=self.phase, countdown=max(0, int(self.deadline-now+0.999)) if self.pending else 0,
                    uptime=now-self.started, disruptions=self.disruptions, restored=self.restored,
                    downtime=self.downtime+((now-self.since) if self.since is not None and self.confirmed else 0))
