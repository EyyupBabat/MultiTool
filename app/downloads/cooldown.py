"""Shared waiting after "too many requests": grows with every refusal and survives a restart.

One :class:`Cooldown` per kind of request (caption tracks, video pages). While it runs nobody
asks; afterwards one request tries first (``trying``) and its success ends the waiting for all.
Asking again and again only makes a site wait longer, so nothing here retries on its own.
"""
from __future__ import annotations

import json
import logging
import os
from pathlib import Path
import threading
import time
from typing import Callable


class Cooldown:
    def __init__(self, name: str, steps: tuple[float, ...], clock: Callable[[], float] = time.time):
        self.name = name
        self.steps = steps
        self.clock = clock
        self.lock = threading.Lock()
        self.path: Path | None = None
        self.until = 0.0
        self.streak = 0

    def remember_in(self, folder: Path | None) -> None:
        """Keep the state in ``folder`` and take over what an earlier run left there."""
        with self.lock:
            self.path = folder / f'cooldown-{self.name}.json' if folder else None
            self.until, self.streak = 0.0, 0
            if self.path is None:
                return
            try:
                data = json.loads(self.path.read_text(encoding='utf-8'))
                until, streak = float(data['until']), int(data['streak'])
                # A clock set back must not lock anything for days; old refusals say nothing today.
                if self.clock() - until < 6 * 3600 and 0 < streak < 100:
                    self.until = min(until, self.clock() + max(self.steps))
                    self.streak = streak
            except FileNotFoundError:
                pass
            except (OSError, ValueError, TypeError, KeyError):
                logging.warning('Bekleme durumu okunamadı: %s', self.name)

    def _save(self) -> None:
        if self.path is None:
            return
        try:
            temp = self.path.with_suffix('.tmp')
            temp.write_text(json.dumps({'until': self.until, 'streak': self.streak}), encoding='utf-8')
            os.replace(temp, self.path)
        except OSError:
            logging.debug('Bekleme durumu yazılamadı', exc_info=True)

    def left(self) -> float:
        """Seconds until the next request is welcome (0 = now)."""
        return max(0.0, self.until - self.clock())

    @property
    def active(self) -> bool:
        """The last answer was a refusal: wait, then one at a time."""
        return self.streak > 0

    def refused(self) -> float:
        """Note a refusal (answers already on their way count once); returns the pause."""
        with self.lock:
            now = self.clock()
            if self.until <= now:
                self.until = now + self.steps[min(self.streak, len(self.steps) - 1)]
                self.streak += 1
                self._save()
            return self.until - now

    def answered(self) -> None:
        """A request was answered: no more waiting."""
        if not self.streak:
            return
        with self.lock:
            self.until, self.streak = 0.0, 0
            self._save()

    def try_now(self) -> None:
        """End the pause but stay careful: one request first."""
        with self.lock:
            self.until = 0.0
            self._save()


class Rhythm:
    """Seconds between two requests: twice as long after a refusal, slowly shorter while all is well.

    Without it a long list would run into the same limit again after every pause.
    """
    CLEAN = 12          # answers in a row before the gap shrinks a little

    def __init__(self, name: str, shortest: float, longest: float, clock: Callable[[], float] = time.time):
        self.name = name
        self.shortest = shortest
        self.longest = longest
        self.clock = clock
        self.path: Path | None = None
        self.gap = shortest
        self.clean = 0

    def remember_in(self, folder: Path | None) -> None:
        self.path = folder / f'rhythm-{self.name}.json' if folder else None
        self.gap, self.clean = self.shortest, 0
        if self.path is None:
            return
        try:
            data = json.loads(self.path.read_text(encoding='utf-8'))
            if 0 <= self.clock() - float(data['at']) < 24 * 3600:
                self.gap = min(self.longest, max(self.shortest, float(data['gap'])))
        except FileNotFoundError:
            pass
        except (OSError, ValueError, TypeError, KeyError):
            logging.warning('İstek aralığı okunamadı: %s', self.name)

    def _set(self, gap: float) -> None:
        self.clean = 0
        gap = min(self.longest, max(self.shortest, gap))
        if gap == self.gap:
            return
        self.gap = gap
        if self.path is None:
            return
        try:
            temp = self.path.with_suffix('.tmp')
            temp.write_text(json.dumps({'gap': gap, 'at': self.clock()}), encoding='utf-8')
            os.replace(temp, self.path)
        except OSError:
            logging.debug('İstek aralığı yazılamadı', exc_info=True)

    def refused(self) -> None:
        self._set(self.gap * 2)

    def answered(self) -> None:
        self.clean += 1
        if self.clean >= self.CLEAN:
            self._set(self.gap * 0.85)
