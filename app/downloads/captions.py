"""Transcripts from the source's own captions (YouTube subtitles / auto captions).

Much faster than speech recognition: the caption track is a few kilobytes. The track
is chosen as: manual subtitles in the video's language → Turkish → English → any manual
track → automatic captions in the original language → Turkish → English. It is written
as ``.srt`` (timed) and ``.txt`` (plain transcript, one paragraph per ~minute).
"""
from __future__ import annotations

from dataclasses import asdict, dataclass
import html
import json
import re
import threading
import time
from typing import Any, Callable

import httpx

from .. import network
from .cooldown import Cooldown, Rhythm
from .segmented import DownloadFailed, make_client

PREFERRED = ('tr', 'en')
FORMAT_ORDER = ('json3', 'vtt', 'srv3', 'srv1', 'ttml')
MAX_TRACK_BYTES = 20 * 1024 * 1024
TRACK_LIFE = 3 * 3600.0    # signed caption addresses live longer than this
DROP_RETRIES = (1.0, 4.0)      # seconds before asking again after a dropped connection
# After a 429 nobody asks for this long; it grows while the refusals go on (see cooldown.py).
cooldown = Cooldown('captions', (60.0, 180.0, 600.0, 1200.0, 1800.0))
rhythm = Rhythm('captions', shortest=1.5, longest=20.0)     # seconds between two caption requests

_slot = threading.Lock()
_next_at = 0.0


class CaptionsLimited(Exception):
    """The caption server asked us to slow down (HTTP 429); the track does exist."""

    def __init__(self, message: str = 'Altyazı sunucusu geçici olarak sınırladı.', track: 'Track | None' = None):
        super().__init__(message)
        self.track = track


@dataclass
class Track:
    language: str
    url: str
    ext: str
    automatic: bool
    name: str = ''


@dataclass
class Cue:
    start: float
    end: float
    text: str


def _base(code: str) -> str:
    return code.split('-')[0].lower()


def _pick_format(entries: list[dict]) -> tuple[str, str] | None:
    usable = [e for e in entries or [] if isinstance(e, dict) and str(e.get('url') or '').startswith('http')]
    for wanted in FORMAT_ORDER:
        for entry in usable:
            if entry.get('ext') == wanted:
                return entry['url'], wanted
    return None


def choose_track(info: dict, preferred: tuple[str, ...] = PREFERRED) -> Track | None:
    """Best caption track for a transcript, or ``None`` when the source has none."""
    original = str(info.get('language') or '').lower()
    manual = {k: v for k, v in (info.get('subtitles') or {}).items() if k != 'live_chat'}
    automatic = info.get('automatic_captions') or {}

    def find(tracks: dict, code: str, auto: bool) -> Track | None:
        if not code:
            return None
        names = [name for name in tracks if name.lower() == code] + \
                [name for name in tracks if _base(name) == _base(code) and name.lower() != code]
        for name in names:
            picked = _pick_format(tracks[name])
            if picked:
                return Track(name, picked[0], picked[1], auto, str((tracks[name][0] or {}).get('name') or ''))
        return None

    for code in (original, *preferred):
        track = find(manual, code, False)
        if track:
            return track
    for name in manual:
        track = find(manual, name.lower(), False)
        if track:
            return track
    # YouTube marks the spoken-language ASR track "<lang>-orig"; the others are machine translations.
    origin = next((name for name in automatic if name.endswith('-orig')), '')
    # Machine translations (``tlang``) are made on request: worse text and limited much sooner.
    spoken = {name: entries for name, entries in automatic.items()
              if not any('tlang=' in str((entry or {}).get('url') or '') for entry in entries or [])}
    if spoken:
        automatic = spoken
        preferred = (*preferred, *(name.lower() for name in spoken))
    for code in (origin.lower(), original, *preferred):
        track = find(automatic, code, True)
        if track:
            return track
    return None


def _pause(seconds: float, check_stop: Callable[[], None]) -> None:
    ready = time.monotonic() + seconds
    while (left := ready - time.monotonic()) > 0:
        check_stop()
        time.sleep(min(0.2, left))


def fetch(track: Track, timeout: float = 20.0, check_stop: Callable[[], None] = lambda: None) -> str:
    """Download the caption text through the automatic network route.

    ``check_stop`` raises when the user paused or cancelled: waiting for a turn can take a minute.
    """
    global _next_at
    while not _slot.acquire(timeout=0.2):
        check_stop()
    try:
        check_stop()
        # Whoever waited for the slot while another request was refused does not ask again.
        if cooldown.left() > 0:
            raise CaptionsLimited(track=track)
        _pause(_next_at - time.monotonic(), check_stop)
        try:
            text = _fetch_patiently(track, timeout, check_stop)
        except CaptionsLimited:
            cooldown.refused()
            rhythm.refused()
            raise CaptionsLimited(track=track) from None
        finally:
            _next_at = time.monotonic() + rhythm.gap
        cooldown.answered()
        rhythm.answered()
        return text
    finally:
        _slot.release()


def _fetch_patiently(track: Track, timeout: float, check_stop: Callable[[], None]) -> str:
    """A connection that breaks once is nothing to report; only a line that stays down is."""
    for pause in DROP_RETRIES:
        try:
            return _fetch(track, timeout)
        except DownloadFailed as exc:
            if not exc.network:
                raise
            _pause(pause, check_stop)
    return _fetch(track, timeout)


def _fetch(track: Track, timeout: float) -> str:
    route, proxy = network.route_for(track.url)
    try:
        with make_client(track.url, 1, timeout, proxy=proxy) as client:
            response = client.get(track.url, follow_redirects=True)
            if response.status_code == 429 or response.status_code >= 500:
                raise CaptionsLimited()
            response.raise_for_status()
            if len(response.content) > MAX_TRACK_BYTES:
                raise ValueError('Altyazı dosyası çok büyük.')
            return response.text
    except httpx.TransportError as exc:
        network.report_failure(route)
        raise DownloadFailed(f'Altyazı alınırken bağlantı koptu ({type(exc).__name__}).', permanent=False,
                             network=True) from exc


def _clean(text: str) -> str:
    # srv1/srv3 escape twice (&amp;#39;); tags such as <c>/<font> are dropped.
    text = html.unescape(html.unescape(re.sub(r'<[^>]+>', '', text)))
    return re.sub(r'\s+', ' ', text).strip()


def parse_json3(text: str) -> list[Cue]:
    data = json.loads(text)
    cues: list[Cue] = []
    for event in data.get('events') or []:
        segs = event.get('segs')
        if not segs or event.get('aAppend'):
            continue
        words = _clean(''.join(str(seg.get('utf8') or '') for seg in segs))
        if not words:
            continue
        start = float(event.get('tStartMs') or 0) / 1000
        end = start + float(event.get('dDurationMs') or 0) / 1000
        cues.append(Cue(start, max(end, start + 0.2), words))
    return _tidy(cues)


TIMESTAMP = re.compile(r'(?:(\d+):)?(\d{1,2}):(\d{2})[.,](\d{1,3})')


def _seconds(match: re.Match) -> float:
    hours, minutes, seconds, fraction = match.groups()
    return int(hours or 0) * 3600 + int(minutes) * 60 + int(seconds) + int(fraction.ljust(3, '0')) / 1000


def parse_vtt(text: str) -> list[Cue]:
    cues: list[Cue] = []
    for block in re.split(r'\r?\n\r?\n', text):
        lines = [line for line in block.splitlines() if line.strip()]
        for index, line in enumerate(lines):
            if '-->' in line:
                stamps = TIMESTAMP.findall(line)
                parts = list(TIMESTAMP.finditer(line))
                if len(parts) < 2:
                    break
                words = _clean(' '.join(lines[index + 1:]))
                if words:
                    cues.append(Cue(_seconds(parts[0]), _seconds(parts[1]), words))
                del stamps
                break
    return _tidy(cues)


def parse_xml(text: str) -> list[Cue]:
    """srv1/srv3/ttml: ``<text start dur>`` or ``<p t d>`` / ``<p begin end>`` elements."""
    cues: list[Cue] = []
    for match in re.finditer(r'<(text|p)\b([^>]*)>(.*?)</\1>', text, re.S):
        attrs = dict(re.findall(r'(\w+)="([^"]*)"', match.group(2)))
        words = _clean(match.group(3).replace('<br />', ' '))
        if not words:
            continue
        try:
            if 'start' in attrs:
                start = float(attrs['start'])
                end = start + float(attrs.get('dur') or 0)
            elif 't' in attrs:
                start = int(attrs['t']) / 1000
                end = start + int(attrs.get('d') or 0) / 1000
            else:
                begin = TIMESTAMP.search(attrs.get('begin', ''))
                finish = TIMESTAMP.search(attrs.get('end', ''))
                start = _seconds(begin) if begin else 0.0
                end = _seconds(finish) if finish else start
        except ValueError:
            continue
        cues.append(Cue(start, max(end, start + 0.2), words))
    return _tidy(cues)


def _tidy(cues: list[Cue]) -> list[Cue]:
    """Sort, drop rolling duplicates (auto captions repeat the previous line) and overlaps."""
    cues.sort(key=lambda cue: cue.start)
    result: list[Cue] = []
    for cue in cues:
        if result and cue.text == result[-1].text:
            result[-1].end = max(result[-1].end, cue.end)
            continue
        if result and result[-1].end > cue.start:
            result[-1].end = cue.start
        result.append(cue)
    return [cue for cue in result if cue.end > cue.start]


def parse(text: str, ext: str) -> list[Cue]:
    if ext == 'json3':
        return parse_json3(text)
    if ext == 'vtt':
        return parse_vtt(text)
    return parse_xml(text)


def _stamp(seconds: float) -> str:
    millis = int(round(seconds * 1000))
    hours, rest = divmod(millis, 3_600_000)
    minutes, rest = divmod(rest, 60_000)
    secs, millis = divmod(rest, 1000)
    return f'{hours:02d}:{minutes:02d}:{secs:02d},{millis:03d}'


def to_srt(cues: list[Cue]) -> str:
    return '\n'.join(f'{index}\n{_stamp(cue.start)} --> {_stamp(cue.end)}\n{cue.text}\n'
                     for index, cue in enumerate(cues, 1))


def to_text(cues: list[Cue], title: str = '', paragraph_seconds: float = 60.0) -> str:
    """Plain transcript; a new paragraph about every minute (or after a long pause)."""
    paragraphs: list[str] = []
    current: list[str] = []
    started = None
    last_end = 0.0
    for cue in cues:
        if current and (cue.start - (started or 0) >= paragraph_seconds or cue.start - last_end > 4):
            paragraphs.append(' '.join(current))
            current, started = [], None
        if started is None:
            started = cue.start
        current.append(cue.text)
        last_end = cue.end
    if current:
        paragraphs.append(' '.join(current))
    header = f'{title}\n\n' if title else ''
    return header + '\n\n'.join(paragraphs) + '\n'


def saved_track(track: Track, title: str) -> dict[str, Any]:
    """What is needed to fetch the track later without reading the video page again."""
    return {**asdict(track), 'title': title, 'at': time.time()}


def usable_track(data: dict | None) -> Track | None:
    """A track saved by :func:`saved_track` whose signed address is still good."""
    if not isinstance(data, dict) or time.time() - float(data.get('at') or 0) > TRACK_LIFE:
        return None
    try:
        return Track(data['language'], data['url'], data['ext'], bool(data['automatic']), data.get('name') or '')
    except KeyError:
        return None


def transcript_files(info: dict, title: str = '', track: Track | None = None,
                     check_stop: Callable[[], None] = lambda: None) -> dict[str, Any] | None:
    """``{"srt", "txt", "language", "automatic"}`` for the best track, or ``None``."""
    track = track or choose_track(info)
    if track is None:
        return None
    cues = parse(fetch(track, check_stop=check_stop), track.ext)
    if not cues:
        return None
    return {'srt': to_srt(cues), 'txt': to_text(cues, title), 'language': track.language,
            'automatic': track.automatic}
