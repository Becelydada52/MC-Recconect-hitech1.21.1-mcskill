"""Windows-only actions. The game process is not modified or injected."""
from __future__ import annotations
import ctypes as C
from ctypes import wintypes as W
from pathlib import PureWindowsPath
import os
from dataclasses import dataclass

import mss
import numpy as np

class Guarded(RuntimeError):
    pass

if os.name == 'nt':
    import win32gui as gui
    import win32process as process
    import win32con as con
    from ctypes import WinDLL
    user=WinDLL("user32",use_last_error=True)
    kernel=WinDLL("kernel32",use_last_error=True)
    user.OpenInputDesktop.argtypes=(W.DWORD,W.BOOL,W.DWORD)
    user.OpenInputDesktop.restype=W.HANDLE
    user.CloseDesktop.argtypes=(W.HANDLE,)
    user.GetUserObjectInformationW.argtypes=(W.HANDLE,C.c_int,C.c_void_p,W.DWORD,C.POINTER(W.DWORD))
    kernel.OpenProcess.argtypes=(W.DWORD,W.BOOL,W.DWORD)
    kernel.OpenProcess.restype=W.HANDLE
    kernel.CloseHandle.argtypes=(W.HANDLE,)
    kernel.CreateMutexW.argtypes=(C.c_void_p,W.BOOL,W.LPCWSTR)
    kernel.CreateMutexW.restype=W.HANDLE
    kernel.QueryFullProcessImageNameW.argtypes=(W.HANDLE,W.DWORD,W.LPWSTR,C.POINTER(W.DWORD))
    kernel.GetTickCount.restype=W.DWORD

    class Last(C.Structure):
        _fields_=[("size",W.UINT),("tick",W.DWORD)]
    class Mouse(C.Structure):
        _fields_=[("dx",W.LONG),("dy",W.LONG),("data",W.DWORD),("flags",W.DWORD),("time",W.DWORD),("extra",C.c_size_t)]
    class Payload(C.Union):
        _fields_=[("mouse",Mouse)]
    class Input(C.Structure):
        _fields_=[("kind",W.DWORD),("payload",Payload)]
    user.SendInput.argtypes=(W.UINT,C.POINTER(Input),C.c_int)
    user.SendInput.restype=W.UINT
    user.GetAsyncKeyState.argtypes=(C.c_int,)
    user.GetAsyncKeyState.restype=C.c_short

def set_dpi():
    if os.name=='nt':
        try:
            user.SetProcessDpiAwarenessContext(C.c_void_p(-4))
        except AttributeError:
            user.SetProcessDPIAware()

def single_instance():
    if os.name!='nt':
        return None
    h=kernel.CreateMutexW(None,False,"Local\\McReconnect_HiTech_v1")
    if not h:
        raise OSError(C.get_last_error(),"Не удалось создать блокировку экземпляра")
    if C.get_last_error()==183:
        kernel.CloseHandle(h)
        return None
    return h

def is_unlocked():
    if os.name!='nt':
        return False
    h=user.OpenInputDesktop(0,False,0x0001)
    if not h:
        return False
    try:
        name=C.create_unicode_buffer(256)
        need=W.DWORD()
        return bool(user.GetUserObjectInformationW(h,2,C.byref(name),C.sizeof(name),C.byref(need))) and name.value.casefold()=="default"
    finally:
        user.CloseDesktop(h)

def idle_seconds():
    info=Last(C.sizeof(Last),0)
    if not user.GetLastInputInfo(C.byref(info)):
        return 0
    return ((kernel.GetTickCount()-info.tick)&0xffffffff)/1000

def ready_for_ui(idle_min):
    return is_unlocked() and idle_seconds()>=idle_min

def _java(pid):
    h=kernel.OpenProcess(0x1000,False,pid)
    if not h:
        return False
    try:
        buf=C.create_unicode_buffer(2048); n=W.DWORD(len(buf))
        if not kernel.QueryFullProcessImageNameW(h,0,buf,C.byref(n)):
            return False
        return PureWindowsPath(buf.value).name.casefold()=="java.exe"
    finally:
        kernel.CloseHandle(h)

@dataclass(frozen=True)
class Game:
    hwnd: int
    pid: int

@dataclass(frozen=True)
class Original:
    game: Game
    placement: tuple

def _candidate(hwnd):
    if not gui.IsWindowVisible(hwnd):
        return None
    if gui.GetWindowText(hwnd).strip().casefold()!="hitech":
        return None
    if gui.GetClassName(hwnd).casefold() not in {"glfw30","glfw"}:
        return None
    _,pid=process.GetWindowThreadProcessId(hwnd)
    return Game(hwnd,pid) if _java(pid) else None

def find_game():
    if os.name!='nt':
        return None
    out=[]
    def visit(hwnd,_):
        try:
            candidate=_candidate(hwnd)
            if candidate:
                out.append(candidate)
        except Exception:
            pass
        return True
    gui.EnumWindows(visit,None)
    return out[0] if len(out)==1 else None

def _same(game):
    try:
        return _candidate(game.hwnd)==game
    except Exception:
        return False

def minimized(game):
    return bool(gui.IsIconic(game.hwnd))

def foreground(game):
    return is_unlocked() and _same(game) and gui.GetForegroundWindow()==game.hwnd

def prepare(game,night,idle_min):
    if not _same(game) or not is_unlocked():
        raise Guarded("Экран заблокирован или окно HiTech недоступно")
    if idle_seconds()<idle_min:
        raise Guarded("Пауза: есть активность пользователя")
    original=Original(game,gui.GetWindowPlacement(game.hwnd))
    if minimized(game):
        if not night:
            raise Guarded("Игра свёрнута. Разверни её или включи ночной режим")
        gui.ShowWindow(game.hwnd,con.SW_RESTORE)
    if (night and _same(game) and is_unlocked() and idle_seconds()>=idle_min
            and gui.GetForegroundWindow()!=game.hwnd):
        try:
            gui.SetForegroundWindow(game.hwnd)
        except Exception:
            pass   # Windows can refuse activation; never circumvent that.
    return original

def restore(original,idle_min):
    game=original.game
    if not is_unlocked() or not _same(game) or idle_seconds()<idle_min:
        return False
    if original.placement[1] in (2,6,7,11):
        if gui.IsIconic(game.hwnd):
            return True
        if gui.GetForegroundWindow()!=game.hwnd:
            return False
        gui.ShowWindow(game.hwnd,con.SW_MINIMIZE)
    # No normal window geometry is changed by this app.
    return True

def _rect(game):
    _,_,w,h=gui.GetClientRect(game.hwnd)
    x,y=gui.ClientToScreen(game.hwnd,(0,0))
    if min(w,h)<160 or max(w,h)>8000:
        raise Guarded("Размер окна не подходит для захвата")
    return x,y,w,h

def _point_in_game(game,x,y):
    h=gui.WindowFromPoint((int(x),int(y)))
    return h and gui.GetAncestor(h,2)==game.hwnd

def capture(game):
    if not foreground(game) or minimized(game):
        raise Guarded("Windows не передала фокус HiTech. Открой окно игры и не трогай мышь 6 секунд.")
    x,y,w,h=_rect(game)
    probes=((x+3,y+3),(x+w-4,y+3),(x+3,y+h-4),(x+w-4,y+h-4),(x+w//2,y+h//2))
    if not all(_point_in_game(game,*p) for p in probes):
        raise Guarded("Окно игры перекрыто или частично вне экрана")
    with mss.mss() as s:
        image=np.asarray(s.grab(dict(left=x,top=y,width=w,height=h)))[:,:,:3].copy()
    if not foreground(game) or _rect(game)!=(x,y,w,h):
        raise Guarded("Окно изменилось во время захвата")
    return image,(x,y,w,h)

def click(game,rect,point,idle_min,stopping):
    x,y,w,h=rect
    px,py=point
    sx,sy=x+px,y+py
    if not (0<=px<w and 0<=py<h):
        return False
    if not foreground(game) or _rect(game)!=rect or not _point_in_game(game,sx,sy):
        return False
    if idle_seconds()<idle_min or stopping():
        return False
    if any(user.GetAsyncKeyState(k)&0x8000 for k in (1,2,4,0x10,0x11,0x12)):
        return False
    vx,vy,vw,vh=(user.GetSystemMetrics(k) for k in (76,77,78,79))
    if not(vw>0 and vh>0 and vx<=sx<vx+vw and vy<=sy<vy+vh):
        return False
    ax=((sx-vx)*65536+32768)//vw
    ay=((sy-vy)*65536+32768)//vh
    moves=(Input*3)()
    for i,flags in enumerate((0x8000|0x4000|1,2,4)):
        moves[i].payload.mouse=Mouse(ax if i==0 else 0,ay if i==0 else 0,0,flags,0,0)
    # Re-check everything once more immediately before the single atomic batch.
    if stopping() or not foreground(game) or _rect(game)!=rect or not _point_in_game(game,sx,sy) or idle_seconds()<idle_min:
        return False
    return user.SendInput(3,moves,C.sizeof(Input))==3
