"""Transcript → text formats, and saving them into a folder the user chose."""
from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from .downloads.files import sanitize_filename, unique_path

FORMATS = ('txt', 'md', 'srt', 'vtt', 'json')
PARAGRAPH_SECONDS = 60


def timestamp(seconds: float, sep: str = ',') -> str:
    milliseconds = max(0, round(float(seconds) * 1000))
    hours, milliseconds = divmod(milliseconds, 3600000)
    minutes, milliseconds = divmod(milliseconds, 60000)
    secs, milliseconds = divmod(milliseconds, 1000)
    return f'{hours:02}:{minutes:02}:{secs:02}{sep}{milliseconds:03}'


def _markdown(job: dict[str, Any]) -> str:
    """Readable notes: about one paragraph a minute, each with the time to listen again."""
    paragraphs: list[tuple[float, list[str]]] = []
    for segment in job['segments']:
        ended = paragraphs and paragraphs[-1][1][-1].endswith(('.', '?', '!', '…'))
        if not paragraphs or (segment['start'] - paragraphs[-1][0] >= PARAGRAPH_SECONDS and
                              (ended or segment['start'] - paragraphs[-1][0] >= 2 * PARAGRAPH_SECONDS)):
            paragraphs.append((segment['start'], []))
        paragraphs[-1][1].append(segment['text'])
    body = '\n\n'.join(f"**{timestamp(start).split(',')[0].removeprefix('00:')}** {' '.join(texts)}"
                       for start, texts in paragraphs)
    return f"# {job['title']}\n\n{body}\n"


def render(job: dict[str, Any], format: str) -> str:
    """``job`` must already be free of private fields (see ``store.public_job``)."""
    if format == 'json':
        return json.dumps(job, ensure_ascii=False, indent=2)
    if format == 'txt':
        return '\n'.join(s['text'] for s in job['segments']) + '\n'
    if format == 'md':
        return _markdown(job)
    sep = '.' if format == 'vtt' else ','
    output = 'WEBVTT\n\n' if format == 'vtt' else ''
    for index, segment in enumerate(job['segments'], 1):
        output += (f"{index}\n{timestamp(segment['start'], sep)} --> {timestamp(segment['end'], sep)}\n"
                   f"{segment['text']}\n\n")
    return output


def save(job: dict[str, Any], folder: Path, format: str) -> Path:
    """Write ``<title>.<format>`` into ``folder``. The same text is not written twice and
    a different file with that name is never overwritten."""
    folder.mkdir(parents=True, exist_ok=True)
    name = sanitize_filename(f"{job['title']}.{format}")
    data = render(job, format).encode('utf-8')
    same = folder / name
    if same.is_file() and same.stat().st_size == len(data) and same.read_bytes() == data:
        return same
    while True:
        path = unique_path(folder, name)
        try:
            with path.open('xb') as out:
                out.write(data)
            return path
        except FileExistsError:
            continue
