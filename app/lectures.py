"""Several recordings at once: links from pasted text or a ``.md`` list, duplicates, real lecture names.

University portals name every recording "webcams". BigBlueButton publishes a small
``metadata.xml`` next to the recording with the course, the topic and the date; that is enough
for a name a person recognises. Nothing else in it (teacher's e-mail, callback addresses) is kept.
"""
from __future__ import annotations

from datetime import datetime
import re
from urllib.parse import parse_qs, urlsplit, urlunsplit
import xml.etree.ElementTree as ET

from .sources import normalize_source

MAX_LINKS = 200
METADATA_LIMIT = 256 * 1024
_LINK = re.compile(r'https?://[^\s<>"\'`\]|]+', re.I)
_MARKDOWN = re.compile(r'\[([^\]\n]{1,250})\]\(\s*(https?://[^\s)]+)[^)\n]*\)', re.I)


def source_key(url: str) -> str:
    """The same recording always has the same key, however its link was copied."""
    try:
        source = normalize_source(url)
    except ValueError:
        return ''
    parts = urlsplit(source['url'])
    host = (parts.hostname or '').lower().removeprefix('www.')
    query = parse_qs(parts.query)
    if source['kind'] == 'bigbluebutton':
        return f"bbb:{query['meetingId'][0]}"
    if host in {'youtube.com', 'm.youtube.com', 'music.youtube.com'} and query.get('v'):
        return f"yt:{query['v'][0]}"
    if host == 'youtu.be' and parts.path.strip('/'):
        return f"yt:{parts.path.strip('/').split('/')[0]}"
    return urlunsplit((parts.scheme, host + (f':{parts.port}' if parts.port else ''), parts.path, parts.query, ''))


def _label(text: str) -> str:
    """Name written in front of a link ("3. Hafta: https://…"), without list marks."""
    text = re.sub(r'^[\s>*+\-•#|]+|[\s:=\-–—|>*(\[]+$', '', text)
    text = re.sub(r'[*_`]{1,3}', '', text).strip()
    return text[:200] if re.search(r'[^\W\d_]{2}', text) else ''


def links_from_text(text: str, limit: int = MAX_LINKS) -> list[dict]:
    """``[{url, key, label}]`` in reading order; every link is kept once per appearance."""
    found: list[dict] = []
    for line in (text or '').splitlines():
        spans = [(m.start(), m.end(), m.group(2), m.group(1)) for m in _MARKDOWN.finditer(line)]
        taken = [(start, end) for start, end, _url, _name in spans]
        for match in _LINK.finditer(line):
            if any(start <= match.start() < end for start, end in taken):
                continue
            url = match.group().rstrip('.,;:!?*')
            while url.endswith(')') and url.count(')') > url.count('('):
                url = url[:-1]
            spans.append((match.start(), match.end(), url, ''))
        position = 0
        for start, end, url, name in sorted(spans):
            label = _label('' if _LINK.match(name) else name) or _label(line[position:start])
            position = end
            key = source_key(url)
            if key:
                found.append({'url': url, 'key': key, 'label': label})
                if len(found) >= limit:
                    return found
    return found


_SMALL_WORDS = frozenset({'ve', 'ile', 'veya', 'da', 'de', 'dair'})


def _title_case(text: str) -> str:
    """``KITAPLARA_IMAN`` and ``kitaplara iman`` → ``Kitaplara İman``. Mixed-case names stay as written."""
    words = re.sub(r'[_\s]+', ' ', text).strip(' -.,')
    if not words or words not in (words.upper(), words.lower()):
        return words
    # Names typed without Turkish letters use "I" for both i and ı; i is far more frequent.
    if re.search('[ÇĞİÖŞÜ]', words):
        words = words.replace('İ', 'i').replace('I', 'ı')
    lowered = words.lower()

    def capital(match: re.Match) -> str:
        word = match.group()
        if match.start() and word in _SMALL_WORDS:
            return word
        return ('İ' if word[0] == 'i' else word[0].upper()) + word[1:]
    return re.sub(r'[^\W_]+', capital, lowered)


def compose_title(course: str, topic: str, date: str) -> str:
    return ' - '.join(part for part in (course, topic, date) if part) if course or topic else ''


def unify_courses(details: list[dict]) -> None:
    """Older recordings lack the proper course name: take it from the others in the same list."""
    proper = {_plain(item['course']): item['course'] for item in details if item.get('official')}
    for item in details:
        better = proper.get(_plain(item.get('course', '')))
        if better and not item.get('official'):
            item.update(course=better, title=compose_title(better, item['topic'], item['date']))


def _plain(text: str) -> str:
    return re.sub(r'[^a-z0-9]+', '', text.translate(str.maketrans('çğıİöşüÇĞÖŞÜ', 'cgiiosucgosu')).lower())


def describe_metadata(raw: bytes | str) -> dict:
    """``{title, date, duration}`` from a BigBlueButton ``metadata.xml``; missing parts are empty."""
    data = raw.encode('utf-8') if isinstance(raw, str) else raw
    if len(data) > METADATA_LIMIT or b'<!DOCTYPE' in data[:4096].upper() or b'<!ENTITY' in data.upper():
        return {}
    try:
        root = ET.fromstring(data)
    except ET.ParseError:
        return {}

    def text(path: str) -> str:
        return ' '.join((root.findtext(path) or '').split())[:200]

    official = _title_case(text('meta/name'))
    meeting = text('meta/meetingName') or text('meta/bbb-recording-name')
    if not meeting and root.find('meeting') is not None:
        meeting = (root.find('meeting').get('name') or '')[:200]
    # "COURSE_(TOPIC)" is typed by hand: the closing bracket is often missing or followed by dots.
    head, _bracket, rest = meeting.partition('(')
    topic = _title_case(rest.rstrip('). _') + ')' * rest.rstrip('). _').count('('))
    course = official or _title_case(head)
    if official and _plain(head) not in {'', _plain(official)}:
        topic = ' '.join(part for part in (_title_case(head), topic) if part)
    date, duration = '', 0
    try:
        start = int(text('start_time'))
        date = datetime.fromtimestamp(start / 1000).strftime('%d.%m.%Y')
        duration = max(0, (int(text('end_time')) - start) // 1000)
    except (ValueError, OverflowError, OSError):
        pass
    try:
        duration = int(text('playback/duration')) // 1000 or duration
    except ValueError:
        pass
    return {'title': compose_title(course, topic, date), 'course': course, 'topic': topic, 'official': bool(official),
            'date': date, 'duration': duration}


def fetch_metadata(url: str, timeout: float = 8.0) -> dict:
    """Name, date and length of a BigBlueButton recording; ``{}`` when unknown or unreachable."""
    import httpx
    from . import network

    try:
        source = normalize_source(url)
        if source['kind'] != 'bigbluebutton':
            return {}
        address = source['candidates'][0].rsplit('/video/', 1)[0] + '/metadata.xml'
        _route, proxy = network.route_for(address)
        with httpx.Client(proxy=proxy, timeout=timeout, follow_redirects=True, trust_env=False) as client, \
                client.stream('GET', address) as response:
            if response.status_code != 200:
                return {}
            data = b''
            for chunk in response.iter_bytes():
                data += chunk
                if len(data) > METADATA_LIMIT:
                    return {}
        return describe_metadata(data)
    except (httpx.HTTPError, ValueError, OSError):
        return {}
