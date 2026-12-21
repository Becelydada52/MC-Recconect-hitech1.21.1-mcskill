"""Calibrated visual anchors; absent or ambiguous matches never yield clicks."""
from __future__ import annotations
from dataclasses import dataclass
from pathlib import Path
import math
import os

import cv2 as cv
import numpy as np

KEYS = ("disconnect_title", "disconnect_back", "network_title", "selected", "play")
GROUPS = {"disconnect": KEYS[:2], "network": KEYS[2:]}
MIN_SCORE = {"selected": .88, "network_title": .84, "play": .85, "disconnect_title": .83, "disconnect_back": .85}

@dataclass(frozen=True)
class Hit:
    score: float
    x: int
    y: int
    w: int
    h: int
    @property
    def point(self):
        return self.x+self.w//2, self.y+self.h//2

class Vision:
    def __init__(self, path: Path, fallback: Path | None = None):
        self.path = Path(path)
        self.fallback = Path(fallback) if fallback is not None else None
        self.samples = {}
        self.reload()

    def reload(self):
        self.samples.clear()
        source = self.path if self.path.exists() else self.fallback
        if source is None or not source.is_file():
            return
        try:
            with np.load(source, allow_pickle=False) as data:
                for key in KEYS:
                    if key not in data or key+"_meta" not in data:
                        continue
                    tile, meta = data[key], data[key+"_meta"]
                    if (tile.ndim == 3 and tile.shape[2] == 3 and tile.dtype == np.uint8 and
                        min(tile.shape[:2]) >= 12 and len(meta)==4 and
                        np.all(np.isfinite(meta)) and np.all(meta[2:] > 0) and
                        np.all((meta[:2] >= 0) & (meta[:2] <= 1))):
                        self.samples[key] = (tile, meta)
        except (OSError, ValueError, TypeError):
            self.samples.clear()

    @property
    def ready(self):
        return set(self.samples) == set(KEYS)

    def save_group(self, frame, group, rects):
        if tuple(rects) != GROUPS[group]:
            raise ValueError("Разметь все поля выбранного экрана")
        h,w = frame.shape[:2]
        new = dict(self.samples)
        for key,(x,y,tw,th) in rects.items():
            if min(tw,th) < 12 or x<0 or y<0 or x+tw>w or y+th>h or tw>min(900,w*.8) or th>min(350,h*.6):
                raise ValueError("Слишком маленькая или большая область калибровки")
            tile = frame[y:y+th,x:x+tw,:3].copy()
            if np.std(cv.cvtColor(tile,cv.COLOR_BGR2GRAY)) < 8:
                raise ValueError("Шаблон почти однотонный: включи контрастный текст или значок")
            if key == "selected":
                hsv=cv.cvtColor(tile,cv.COLOR_BGR2HSV)
                g = cv.inRange(hsv,(31,70,55),(93,255,255))
                if cv.countNonZero(g) < 10:
                    raise ValueError("Выдели строку «Россия №1» вместе с зелёной галочкой")
            new[key] = (tile,np.array([(x+tw/2)/w,(y+th/2)/h,w,h],dtype=np.float64))
        payload={}
        for key,(tile,meta) in new.items():
            payload[key]=tile
            payload[key+"_meta"]=meta
        self.path.parent.mkdir(parents=True,exist_ok=True)
        temp=self.path.with_name(self.path.name+".tmp")
        with temp.open("wb") as file:
            np.savez_compressed(file,**payload)
        os.replace(temp,self.path)
        self.samples=new

    def find(self, frame, key):
        if key not in self.samples or frame.ndim != 3 or frame.shape[2] < 3:
            return None
        tile, (cx,cy,sw,sh)=self.samples[key]
        h,w=frame.shape[:2]
        # Minecraft centers most controls but UI scale can change discretely.
        # Search around calibrated normalized center without restricting to one pixel size.
        shrink=min(1.,1280/max(w,h))
        pad_x=max(48,round(w*.15)); pad_y=max(36,round(h*.15))
        x0=max(0,round(cx*w)-pad_x); y0=max(0,round(cy*h)-pad_y)
        x1=min(w,round(cx*w)+pad_x); y1=min(h,round(cy*h)+pad_y)
        roi=frame[y0:y1,x0:x1,:3]
        if min(roi.shape[:2])<12:
            return None
        if shrink<1:
            roi=cv.resize(roi,None,fx=shrink,fy=shrink,interpolation=cv.INTER_AREA)
        candidates=[]
        ratios={1., w/sw, h/sh, min(w/sw,h/sh), .5, 2/3, .75, .85, 1.15, 1.25, 4/3, 1.5, 2.}
        rh,rw=roi.shape[:2]
        for ratio in sorted(ratios):
            if not math.isfinite(ratio) or not .42 <= ratio <= 2.6:
                continue
            tw=max(8,round(tile.shape[1]*ratio*shrink)); th=max(8,round(tile.shape[0]*ratio*shrink))
            if tw>=rw or th>=rh:
                continue
            templ=cv.resize(tile,(tw,th),interpolation=cv.INTER_AREA if ratio*shrink<1 else cv.INTER_LINEAR)
            res=cv.matchTemplate(roi,templ,cv.TM_CCOEFF_NORMED)
            for _ in range(2):
                _,score,_,(x,y)=cv.minMaxLoc(res)
                if score<MIN_SCORE[key]-.04:
                    break
                candidates.append(Hit(score,x0+round(x/shrink),y0+round(y/shrink),round(tw/shrink),round(th/shrink)))
                res[max(0,y-th//2):y+th//2+1,max(0,x-tw//2):x+tw//2+1]=-1
        if not candidates:
            return None
        candidates.sort(key=lambda hit:hit.score,reverse=True)
        best=candidates[0]
        if best.score<MIN_SCORE[key]:
            return None
        for other in candidates[1:]:
            dx=abs(best.point[0]-other.point[0]); dy=abs(best.point[1]-other.point[1])
            if (dx>best.w*.45 or dy>best.h*.45) and other.score>=best.score-.035:
                return None
        return best

    def _disconnect_button_is_anchored(self, frame, hit):
        # The reason/title may change. The calibrated label must match strongly
        # and stay near its original position; never click raw coordinates.
        _, (cx, cy, _, _) = self.samples["disconnect_back"]
        h, w = frame.shape[:2]
        x, y = hit.point
        return (hit.score >= .875 and abs(x - cx*w) <= max(12, .035*w)
                and abs(y - cy*h) <= max(14, .065*h))

    def screen(self, frame, group):
        if group == "disconnect":
            button = self.find(frame, "disconnect_back")
            if button is None:
                return None
            title = self.find(frame, "disconnect_title")
            if title is not None:
                return {"disconnect_title": title, "disconnect_back": button}
            if self._disconnect_button_is_anchored(frame, button):
                return {"disconnect_back": button}
            return None
        hits = {}
        for key in GROUPS[group]:
            hit = self.find(frame,key)
            if hit is None:
                return None
            hits[key]=hit
        if group=="network":
            # Row color is corroboration against deselection, not a way to choose a row.
            hit=hits["selected"]
            patch=frame[hit.y:hit.y+hit.h,hit.x:hit.x+hit.w,:3]
            if cv.countNonZero(cv.inRange(cv.cvtColor(patch,cv.COLOR_BGR2HSV),(31,70,55),(93,255,255))) < 10:
                return None
        return hits
