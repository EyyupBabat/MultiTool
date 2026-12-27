"""Transcription job endpoints: ``/api/jobs*``, ``/api/transcribe``, ``/api/media/inspect``."""
from __future__ import annotations

import asyncio
import mimetypes
from pathlib import Path
import shutil
import threading
from typing import Any
from urllib.parse import quote, urlparse

from fastapi import APIRouter, File, Form, HTTPException, Request, UploadFile
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import FileResponse, Response
from pydantic import BaseModel, ConfigDict, Field

from .. import desktop, lectures, transcript_export
from ..settings import SettingsError, SettingsStore, checked_folder
from ..store import ACTIVE, JobNotFound, Store, public_job

router = APIRouter()

ALLOWED_EXT = {'.mp4', '.mkv', '.webm', '.mov', '.avi', '.m4v', '.mp3', '.wav', '.m4a', '.flac', '.ogg', '.opus',
               '.aac', '.wma', '.mpeg', '.mpg', '.mpga', '.m4b', '.aiff', '.aif', '.3gp', '.ts'}
MAX_UPLOAD = 4 * 1024**3
TRANSCRIBE_KEYS = ('model', 'language', 'transcription_profile', 'hotwords')


def validate_http_url(value: str) -> str:
    url = value.strip()
    try:
        parsed = urlparse(url)
        valid = parsed.scheme in {'http', 'https'} and parsed.hostname and not parsed.username and not parsed.password
        _ = parsed.port
    except ValueError:
        valid = False
    if not valid or any(ord(char) < 32 for char in url):
        raise HTTPException(422, 'Geçerli bir http veya https bağlantısı gir.')
    return url


class Options(BaseModel):
    model_config = ConfigDict(extra='forbid')
    model: str = 'small'
    language: str = 'tr'
    hotwords: str = Field(default='', max_length=2000)
    browser: str = 'none'
    browser_profile: str = Field(default='', max_length=1000)
    action: str = 'transcribe'
    download_kind: str = 'audio'
    source_page: str = Field(default='', max_length=8192)
    audio_format: str = 'auto'
    video_height: int = Field(default=0, ge=0, le=8640, strict=True)
    video_format: str = 'auto'
    format_id: str = Field(default='', max_length=120)
    connections: int = Field(default=4, ge=1, le=8, strict=True)
    transcription_profile: str = 'lecture'

    def checked(self, defaults: dict[str, Any] | None = None) -> dict[str, Any]:
        """Validated options; transcription fields not sent by the client come from settings."""
        values = self.model_dump()
        for key in TRANSCRIBE_KEYS:
            if defaults and key not in self.model_fields_set and key in defaults:
                values[key] = defaults[key]
        if values['model'] not in {'tiny', 'small', 'medium', 'large-v3', 'turbo'}:
            raise HTTPException(422, 'Geçersiz model seçimi.')
        if values['language'] not in {'tr', 'en', 'auto'}:
            raise HTTPException(422, 'Geçersiz dil seçimi.')
        if values['browser'] not in {'none', 'brave', 'brave-origin', 'chrome', 'firefox', 'chromium', 'edge',
                                     'opera', 'vivaldi'}:
            raise HTTPException(422, 'Geçersiz tarayıcı seçimi.')
        if values['action'] not in {'transcribe', 'download', 'both', 'inspect'} or \
                values['download_kind'] not in {'audio', 'video'}:
            raise HTTPException(422, 'Geçersiz indirme seçimi.')
        from ..engine import validate_options
        try:
            validate_options(values)
        except ValueError as exc:
            raise HTTPException(422, str(exc))
        if values['source_page']:
            validate_http_url(values['source_page'])
        return values


class URLJob(BaseModel):
    url: str = Field(max_length=8192)
    options: Options = Field(default_factory=Options)


class BatchText(BaseModel):
    text: str = Field(max_length=1_000_000)


class BatchItem(BaseModel):
    url: str = Field(max_length=8192)
    title: str = Field(default='', max_length=250)


class BatchJobs(BaseModel):
    items: list[BatchItem] = Field(min_length=1, max_length=lectures.MAX_LINKS)
    options: Options = Field(default_factory=Options)
    folder: str = Field(default='', max_length=4096)
    format: str = 'txt'
    repeat: bool = False        # transcribe again what is already in the library


class ExportJobs(BaseModel):
    ids: list[str] = Field(min_length=1, max_length=5000)
    folder: str = Field(min_length=1, max_length=4096)
    format: str = 'txt'


class EditJob(BaseModel):
    title: str | None = Field(default=None, min_length=1, max_length=250)
    segments: list[dict] | None = None


class BrowserHeaders(BaseModel):
    model_config = ConfigDict(extra='ignore')
    cookie: str = Field(default='', max_length=32768)
    user_agent: str = Field(default='', max_length=1024)
    referer: str = Field(default='', max_length=8192)

    def cleaned(self) -> dict[str, str]:
        values = self.model_dump()
        for value in values.values():
            if any(char in value for char in '\r\n\x00'):
                raise HTTPException(422, 'Geçersiz başlık değeri.')
        if values['referer']:
            validate_http_url(values['referer'])
        return {key: value for key, value in values.items() if value}


class TranscribeRequest(BaseModel):
    model_config = ConfigDict(extra='ignore')
    url: str = Field(max_length=8192)
    page_url: str = Field(default='', max_length=8192)
    title: str = Field(default='', max_length=250)
    open_app: bool = False
    headers: BrowserHeaders = Field(default_factory=BrowserHeaders)


def jobs_store(request: Request) -> Store:
    return request.app.state.store


def settings_store(request: Request) -> SettingsStore:
    return request.app.state.settings


def get_or_404(store: Store, id: str) -> dict[str, Any]:
    try:
        return store.get(id)
    except JobNotFound:
        raise HTTPException(404, 'Kayıt bulunamadı.') from None


def open_window_async(job: str | None = None, view: str | None = None) -> None:
    threading.Thread(target=desktop.open_app_window, kwargs={'job': job, 'view': view}, daemon=True).start()


def enqueue_url(request: Request, url: str, options: dict[str, Any], title: str = '',
                headers: dict[str, str] | None = None, **fields: Any) -> dict[str, Any]:
    url = validate_http_url(url)
    store = jobs_store(request)
    inspecting = options['action'] == 'inspect'
    extra: dict[str, Any] = {'url': url, 'hidden': inspecting, 'source_key': lectures.source_key(url), **fields}
    if headers:
        extra['headers'] = headers
    job = store.create(title.strip() or urlparse(url).hostname or 'Bağlantı', 'url', options, **extra)
    (store.inspect_queue if inspecting else store.queue).put(job['id'])
    return public_job(job)


@router.get('/api/jobs')
async def list_jobs(request: Request):
    store = jobs_store(request)
    with store.lock:
        ordered = sorted(store.jobs.values(), key=lambda j: j['created_at'], reverse=True)
        return [{k: v for k, v in public_job(job).items() if k not in {'segments', 'text'}}
                for job in ordered if not job.get('hidden')]


@router.get('/api/jobs/{id}')
async def get_job(id: str, request: Request):
    return public_job(get_or_404(jobs_store(request), id))


@router.post('/api/jobs/file', status_code=201)
async def upload_job(request: Request, file: UploadFile = File(...), options: str = Form('{}')):
    try:
        parsed = Options.model_validate_json(options)
    except ValueError:
        raise HTTPException(422, 'Geçersiz işlem seçenekleri.') from None
    opts = parsed.checked(settings_store(request).section('transcribe'))
    if opts['action'] != 'transcribe':
        raise HTTPException(422, 'İndirme seçenekleri bağlantılar için kullanılabilir.')
    name = Path((file.filename or 'Kayit').replace('\\', '/')).name
    suffix = Path(name).suffix.lower()
    if suffix not in ALLOWED_EXT:
        raise HTTPException(415, 'Desteklenen bir video veya ses dosyası seç.')
    store = jobs_store(request)
    job = store.create(Path(name).stem[:250] or 'Yeni kayıt', 'file', opts)
    path = store.directory(job['id']) / ('source' + suffix)
    size = 0
    try:
        with path.open('wb') as out:
            while chunk := await file.read(1024 * 1024):
                size += len(chunk)
                if size > MAX_UPLOAD:
                    raise HTTPException(413, 'Dosya 4 GB sınırını aşıyor.')
                out.write(chunk)
        if not size:
            raise HTTPException(422, 'Dosya boş.')
        store.update(job['id'], source_path=str(path), size=size)
        store.queue.put(job['id'])
        return public_job(store.get(job['id']))
    except BaseException:
        store.discard(job['id'])
        raise
    finally:
        await file.close()


@router.post('/api/jobs/url', status_code=201)
async def url_job(body: URLJob, request: Request):
    options = body.options.checked(settings_store(request).section('transcribe'))
    return enqueue_url(request, body.url, options)


def known_sources(store: Store) -> dict[str, dict[str, Any]]:
    """Recordings already transcribed or waiting, by ``lectures.source_key``."""
    known: dict[str, dict[str, Any]] = {}
    with store.lock:
        jobs = [(j.get('source_key'), j.get('url'), j['id'], j['title'], j['status'], bool(j.get('segments')))
                for j in store.jobs.values() if not j.get('hidden') and j.get('url')]
    for key, url, id, title, status, spoken in jobs:
        if status in ACTIVE or (status == 'completed' and spoken):
            known[key or lectures.source_key(url)] = {'id': id, 'title': title, 'active': status in ACTIVE}
    known.pop('', None)
    return known


def export_folder(folder: str) -> str:
    try:
        return checked_folder(folder)
    except SettingsError as exc:
        raise HTTPException(422, str(exc)) from None


def export_format(value: str) -> str:
    if value not in transcript_export.FORMATS:
        raise HTTPException(422, 'Desteklenmeyen dışa aktarma biçimi.')
    return value


@router.post('/api/jobs/batch/preview')
async def preview_batch(body: BatchText, request: Request):
    """Links in pasted text or a ``.md`` / ``.txt`` list, with lecture names and duplicates."""
    links = lectures.links_from_text(body.text)
    known = known_sources(jobs_store(request))
    first: dict[str, int] = {}
    for index, link in enumerate(links):
        first.setdefault(link['key'], index)
    limit = asyncio.Semaphore(6)

    async def describe(url: str) -> dict[str, Any]:
        async with limit:
            return await run_in_threadpool(lectures.fetch_metadata, url)

    keys = list(first)
    details = dict(zip(keys, await asyncio.gather(*(describe(links[first[key]]['url']) for key in keys))))
    lectures.unify_courses(list(details.values()))
    items = []
    for index, link in enumerate(links):
        meta = details[link['key']]
        old = known.get(link['key'])
        items.append({'url': link['url'], 'title': link['label'] or meta.get('title', ''),
                      'date': meta.get('date', ''), 'duration': meta.get('duration', 0),
                      'same_as': first[link['key']] + 1 if first[link['key']] != index else None,
                      'existing': old})
    return {'items': items, 'limit': lectures.MAX_LINKS}


@router.post('/api/jobs/batch', status_code=201)
async def batch_jobs(body: BatchJobs, request: Request):
    """Queue several recordings in the given order; each one is saved to ``folder`` when it is done."""
    options = body.options.checked(settings_store(request).section('transcribe'))
    if options['action'] != 'transcribe':
        raise HTTPException(422, 'Toplu ekleme yalnızca yazıya dökmek içindir.')
    target = {'folder': export_folder(body.folder), 'format': export_format(body.format)} if body.folder.strip() else None
    urls = [validate_http_url(item.url) for item in body.items]      # all or nothing
    known = {} if body.repeat else known_sources(jobs_store(request))
    seen: set[str] = set()
    created, skipped = [], []
    for item, url in zip(body.items, urls):
        key = lectures.source_key(url) or url
        if key in seen or key in known:
            skipped.append({'url': url, 'existing': known.get(key)})
            continue
        seen.add(key)
        title = item.title.strip()
        fields: dict[str, Any] = {'title_locked': bool(title)}
        if target:
            fields['export'] = dict(target)
        created.append(enqueue_url(request, url, options, title, **fields))
    return {'created': created, 'skipped': skipped}


@router.post('/api/jobs/export')
def export_jobs(body: ExportJobs, request: Request):
    """Save many transcripts into one folder, named after the recordings."""
    folder, format = export_folder(body.folder), export_format(body.format)
    store = jobs_store(request)
    saved, skipped = [], 0
    for id in dict.fromkeys(body.ids):
        try:
            job = store.get(id)
        except JobNotFound:
            skipped += 1
            continue
        if job['status'] in ACTIVE or not job.get('segments'):
            skipped += 1
            continue
        try:
            saved.append(transcript_export.save(public_job(job), Path(folder), format).name)
        except OSError as exc:
            raise HTTPException(500, f'Klasöre yazılamadı ({exc.strerror or exc}). {len(saved)} dosya kaydedildi.') from None
    return {'saved': saved, 'skipped': skipped, 'folder': folder}


@router.post('/api/media/inspect', status_code=201)
async def inspect_media(body: URLJob, request: Request):
    """Legacy queued catalog lookup (kept for compatibility; prefer /api/media/probe)."""
    body.options.action = 'inspect'
    return enqueue_url(request, body.url, body.options.checked(settings_store(request).section('transcribe')))


@router.post('/api/transcribe', status_code=201)
async def transcribe(body: TranscribeRequest, request: Request):
    """Extension entry point: transcribe with the last settings chosen in the app."""
    settings = settings_store(request).section('transcribe')
    options: dict[str, Any] = {key: settings[key] for key in TRANSCRIBE_KEYS}
    if body.page_url:
        options['source_page'] = validate_http_url(body.page_url)
    checked = Options(**options).checked()
    job = enqueue_url(request, body.url, checked, body.title, body.headers.cleaned())
    if body.open_app:
        open_window_async(job=job['id'])
    return {'job': job, 'settings_used': {key: checked[key] for key in TRANSCRIBE_KEYS}}


@router.get('/api/jobs/{id}/download')
async def download_source(id: str, request: Request):
    store = jobs_store(request)
    job = get_or_404(store, id)
    filename = job.get('source_filename', '')
    if not job.get('media_download_available') or not filename or Path(filename).name != filename:
        raise HTTPException(404, 'İndirilebilir kaynak dosyası hazır değil.')
    directory = store.directory(id).resolve()
    path = (directory / filename).resolve()
    if path.parent != directory or not path.is_file():
        raise HTTPException(404, 'Kaynak dosyası bulunamadı.')
    return FileResponse(path, media_type=mimetypes.guess_type(path.name)[0] or 'application/octet-stream',
                        filename=job['title'] + path.suffix)


@router.post('/api/jobs/{id}/cancel')
async def cancel_job(id: str, request: Request):
    store = jobs_store(request)
    job = get_or_404(store, id)
    if job['status'] in ACTIVE:
        store.events[id].set()
        if job['status'] == 'queued':
            store.update(id, status='cancelled', message='İşlem iptal edildi.')
        else:
            store.update(id, message='İptal ediliyor…')
    return public_job(store.get(id))


@router.post('/api/jobs/{id}/retry')
async def retry_job(id: str, request: Request):
    store = jobs_store(request)
    with store.lock:
        job = get_or_404(store, id)
        if job['status'] not in {'failed', 'cancelled'}:
            raise HTTPException(409, 'Yalnızca hata veren veya iptal edilmiş işler yeniden denenebilir.')
        directory = store.directory(id).resolve()
        candidates = [Path(job[key]) for key in ('source_path', 'resume_source_path') if job.get(key)]
        if job.get('source_filename'):
            candidates.append(directory / job['source_filename'])
        candidates.extend(sorted(directory.glob('source.*')))
        candidates.append(directory / 'audio.wav')
        source = next((p for p in candidates if p.resolve().parent == directory and p.is_file()), None)
        if source is None and job['source_type'] != 'url':
            raise HTTPException(404, 'Kaynak ses/video dosyası bulunamadı. Dosyayı yeniden ekle.')
        if source is None and not job.get('url'):
            raise HTTPException(404, 'Kaynak dosya ve bağlantı bulunamadı.')
        store.events[id] = threading.Event()
        store.update(id, status='queued', progress=0, message='Kayıt ve model önbelleği kullanılarak yeniden deneniyor.',
                     error=None, download=None, segments=[], text='', resume_source_path=str(source) if source else '')
        store.queue.put(id)
    return public_job(store.get(id))


@router.delete('/api/jobs/{id}')
async def delete_job(id: str, request: Request):
    store = jobs_store(request)
    with store.lock:
        job = get_or_404(store, id)
        if job['status'] in ACTIVE:
            raise HTTPException(409, 'Silmeden önce işlemi iptal et ve durmasını bekle.')
        shutil.rmtree(store.directory(id), ignore_errors=True)
        del store.jobs[id]
        store.events.pop(id, None)
    return {'deleted': True}


@router.patch('/api/jobs/{id}')
async def edit_job(id: str, body: EditJob, request: Request):
    store = jobs_store(request)
    job = get_or_404(store, id)
    fields: dict[str, Any] = {}
    if body.title is not None:
        if not body.title.strip():
            raise HTTPException(422, 'Başlık boş olamaz.')
        fields.update(title=body.title.strip(), title_locked=True)
    if body.segments is not None:
        if job['status'] in ACTIVE:
            raise HTTPException(409, 'Düzenlemek için işlemin bitmesini bekle.')
        if len(body.segments) != len(job['segments']):
            raise HTTPException(422, 'Bölüm sayısı değiştirilemez.')
        edited = []
        for original, incoming in zip(job['segments'], body.segments):
            if not isinstance(incoming.get('text'), str) or len(incoming['text']) > 20000:
                raise HTTPException(422, 'Geçersiz bölüm metni.')
            edited.append({**original, 'text': incoming['text'].strip()})
        fields.update(segments=edited, text='\n'.join(x['text'] for x in edited))
    store.update(id, **fields)
    return public_job(store.get(id))


@router.get('/api/jobs/{id}/media')
async def job_media(id: str, request: Request):
    store = jobs_store(request)
    job = get_or_404(store, id)
    path = store.directory(id) / 'audio.wav'
    if not path.exists() or job['status'] in {'queued', 'downloading', 'preparing'}:
        raise HTTPException(404, 'Ses henüz hazır değil.')
    return FileResponse(path, media_type='audio/wav')


@router.get('/api/jobs/{id}/export')
async def export_job(id: str, request: Request, format: str = 'txt'):
    job = get_or_404(jobs_store(request), id)
    if format not in transcript_export.FORMATS:
        raise HTTPException(422, 'Desteklenmeyen dışa aktarma biçimi.')
    if job['status'] in ACTIVE or not job['segments']:
        raise HTTPException(409, 'Dışa aktarılacak transkript henüz hazır değil.')
    output = transcript_export.render(public_job(job), format)
    filename = quote(job['title'], safe='') + '.' + format
    return Response(output, media_type='application/json' if format == 'json' else 'text/plain',
                    headers={'Content-Disposition': f"attachment; filename*=UTF-8''{filename}"})
