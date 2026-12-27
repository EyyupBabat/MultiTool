// Yeni view: file (drag & drop, 4 GB, allowed extensions) or URL → transcription job.
// Options are preloaded from settings.transcribe and every change is PUT back (debounced),
// so the browser extension always uses the last selected settings.

import { post, upload } from '../api.js';
import { byId, fillSelect, h, setHidden, setText } from '../dom.js';
import { toast, toastError } from '../components/toast.js';
import { pickFolder } from '../components/folder-picker.js';
import { promptDialog } from '../components/dialogs.js';
import { formatBytes } from '../format.js';
import { normalizeUrl } from '../logic/downloads.js';
import { LIST_FILE, LIST_FILE_LIMIT, batchBody, initialSelection, listSummary, looksLikeList, rowNote } from '../logic/lectures.js';
import { LANGUAGES, MODELS, PROFILES, transcribePayload } from '../logic/settings.js';
import { on, state, updateSettings } from '../state.js';
import { jobCreated } from './transcripts.js';

export const ALLOWED_EXTENSIONS = new Set(['mp4', 'mkv', 'webm', 'mov', 'avi', 'm4v', 'mp3', 'wav', 'm4a', 'flac', 'ogg',
  'opus', 'aac', 'wma', 'mpeg', 'mpg', 'mpga', 'm4b', 'aiff', 'aif', '3gp', 'ts']);
export const MAX_UPLOAD = 4 * 1024 ** 3;

/** Pure: returns an error message or '' when the file is acceptable. */
export function validateFile(file) {
  if (!file) return 'Bir dosya seç.';
  const ext = /\.([^.]+)$/.exec(file.name || '')?.[1]?.toLowerCase();
  if (!ext || !ALLOWED_EXTENSIONS.has(ext)) return 'Desteklenen bir video veya ses dosyası seç.';
  if (!file.size) return 'Dosya boş.';
  if (file.size > MAX_UPLOAD) return 'Dosya 4 GB sınırını aşıyor.';
  return '';
}

const SOURCES = ['file', 'url', 'list'];
const local = { source: 'file', file: null, busy: false, items: [], selected: new Set(), titles: [], folder: '', finding: false };
let navigateTo = () => {};
const el = id => byId(id);

function currentValues() {
  return {
    model: el('new-model-grid').querySelector('input:checked')?.value || state.settings.transcribe.model,
    language: el('new-language').value,
    transcription_profile: el('new-profile').value,
    hotwords: el('new-hotwords').value,
  };
}

function persist() {
  updateSettings(transcribePayload(currentValues()), { silent: true });
  setText(el('new-save-state'), 'Kaydediliyor…');
}

function renderModelNote() {
  const model = MODELS.find(m => m.id === currentValues().model);
  setText(el('new-model-note'), model
    ? `${model.label}: ${model.note} İlk kullanımda bir kez ${model.size} model indirilir; bu, kaydının boyutu değildir.`
    : '');
}

function buildModelGrid() {
  el('new-model-grid').replaceChildren(...MODELS.map(model => h('label', { class: 'model-option', title: `${model.label} · ${model.id} · ${model.size}` },
    h('input', { type: 'radio', name: 'new-model', value: model.id }),
    h('span', { class: 'model-name', text: model.label }),
    h('span', { class: 'model-size', text: model.size }))));
}

/** Reflect state.settings.transcribe in the form (without triggering saves). */
function syncFromSettings() {
  const t = state.settings.transcribe;
  const radio = el('new-model-grid').querySelector(`input[value="${CSS.escape(t.model)}"]`);
  if (radio) radio.checked = true;
  el('new-language').value = t.language;
  el('new-profile').value = t.transcription_profile;
  if (document.activeElement !== el('new-hotwords')) el('new-hotwords').value = t.hotwords || '';
  renderModelNote();
}

function chooseSource(source, focus = false) {
  local.source = source;
  for (const key of SOURCES) {
    const tab = el(`tab-${key}`);
    const on = key === source;
    tab.classList.toggle('active', on);
    tab.setAttribute('aria-selected', String(on));
    tab.tabIndex = on ? 0 : -1;
    setHidden(el(`panel-${key}`), !on);
  }
  if (focus) (source === 'url' ? el('source-url') : source === 'list' && !local.items.length ? el('lecture-text') : el(`tab-${source}`)).focus();
  updateStart();
}

function chooseFile(file) {
  if (!file) return;
  const error = validateFile(file);
  if (error) {
    toast(error, { type: 'error' });
    return;
  }
  local.file = file;
  setText(el('file-name'), file.name);
  setText(el('file-meta'), `${formatBytes(file.size)} · yazıya dönüştürmeye hazır`);
  el('dropzone').classList.add('has-file');
  setHidden(el('clear-file'), false);
  chooseSource('file');
}

function updateStart() {
  if (local.busy) return;
  const health = state.health;
  const engineMissing = health && (health.engine_ready === false || health.ffmpeg === false);
  const list = local.source === 'list';
  const count = local.selected.size;
  const ready = list ? count > 0 && (!el('lecture-save').checked || Boolean(local.folder))
    : local.source === 'file' ? Boolean(local.file) : Boolean(el('source-url').value.trim());
  el('start-button').disabled = !state.online || engineMissing || !ready;
  setText(el('start-label'), list && count ? `${count} kaydı yazıya dönüştür` : 'Yazıya dönüştür');
  setText(el('start-note'), !state.online ? 'Yerel uygulamaya bağlanılamıyor.'
    : engineMissing ? 'Konuşma motoru kurulu değil. Proje klasöründe kurulum betiğini çalıştır.'
      : !ready && list ? (!local.items.length ? 'Önce bağlantıları bul.' : !count ? 'En az bir kayıt seç.' : 'Kaydedilecek klasörü seç.')
        : !ready ? (local.source === 'file' ? 'Önce bir dosya seç.' : 'Önce bir bağlantı yapıştır.')
        : 'İşlem arka planda sürer; pencereyi kapatsan da devam eder.');
}

// ───────────────────────── toplu ─────────────────────────

function renderList() {
  const found = local.items.length > 0;
  setHidden(el('lecture-input'), found);
  setHidden(el('lecture-result'), !found);
  el('lecture-list').replaceChildren(...local.items.map((item, index) => {
    const box = h('input', { type: 'checkbox', checked: local.selected.has(index), disabled: Boolean(item.same_as), 'aria-label': `${index + 1}. kaydı seç` });
    box.addEventListener('change', () => {
      if (box.checked) local.selected.add(index); else local.selected.delete(index);
      summarize();
    });
    const name = h('input', { type: 'text', value: local.titles[index], maxlength: 250, disabled: Boolean(item.same_as),
      placeholder: 'Ad (boşsa sitedeki ad)', 'aria-label': `${index + 1}. kaydın adı` });
    name.addEventListener('input', () => { local.titles[index] = name.value; });
    return h('li', { class: item.same_as || item.existing ? 'lecture dim' : 'lecture', title: item.url }, box,
      h('div', { class: 'lecture-text' }, name, h('span', { class: 'hint', text: rowNote(item) })));
  }));
  summarize();
}

function summarize() {
  setText(el('lecture-summary'), listSummary(local.items, local.selected));
  updateStart();
}

async function findLinks(text = el('lecture-text').value) {
  if (local.finding) return;
  if (!text.trim()) { toast('Önce bağlantıları yapıştır ya da bir dosya aç.', { type: 'error' }); return; }
  local.finding = true;
  el('lecture-find').disabled = true;
  setText(el('lecture-find').querySelector('span'), 'Kayıtlara bakılıyor…');
  try {
    const { items } = await post('/api/jobs/batch/preview', { text });
    if (!items.length) { toast('Bu metinde http(s) bağlantısı yok.', { type: 'error' }); return; }
    local.items = items;
    local.selected = initialSelection(items);
    local.titles = items.map(item => item.title);
    renderList();
  } catch (error) {
    toastError(error);
  } finally {
    local.finding = false;
    el('lecture-find').disabled = false;
    setText(el('lecture-find').querySelector('span'), 'Bağlantıları bul');
  }
}

async function openList(file) {
  if (!file) return;
  if (!LIST_FILE.test(file.name) || file.size > LIST_FILE_LIMIT) {
    toast('En çok 1 MB’lık bir .md ya da .txt dosyası seç.', { type: 'error' });
    return;
  }
  const text = await file.text();
  chooseSource('list');
  el('lecture-text').value = text;
  await findLinks(text);
}

async function chooseTarget() {
  try {
    let picked = await pickFolder(local.folder, 'Transkriptler nereye kaydedilsin?');
    if (picked === undefined) picked = await promptDialog({ title: 'Transkriptler nereye kaydedilsin?', label: 'Klasör yolu', value: local.folder, confirmLabel: 'Seç', maxLength: 4096 });
    if (picked) local.folder = picked;
  } catch (error) { toastError(error); }
  setText(el('lecture-path'), local.folder);
  updateStart();
}

async function startList(options) {
  local.busy = true;
  el('start-button').disabled = true;
  setText(el('start-label'), 'Ekleniyor…');
  try {
    const save = el('lecture-save').checked;
    const result = await post('/api/jobs/batch', batchBody(local.items, local.selected, local.titles,
      { options, folder: save ? local.folder : '', format: el('lecture-format').value }));
    local.items = [];
    local.selected = new Set();
    el('lecture-text').value = '';
    renderList();
    for (const job of result.created.slice(0, 1)) await jobCreated(job);
    toast(`${result.created.length} kayıt sıraya alındı${save ? '; bitenler klasöre kaydedilecek' : ''}.`, { type: 'success' });
    navigateTo({ view: 'transcripts', job: result.created[0]?.id || null });
  } catch (error) {
    toastError(error);
  } finally {
    local.busy = false;
    updateStart();
  }
}

async function start() {
  if (local.busy) return;
  const options = { action: 'transcribe', ...transcribePayload(currentValues()).transcribe };
  if (local.source === 'list') { await startList(options); return; }
  let url = null;
  if (local.source === 'file') {
    const error = validateFile(local.file);
    if (error) { toast(error, { type: 'error' }); el('dropzone').focus(); return; }
  } else {
    url = normalizeUrl(el('source-url').value);
    if (!url) { toast('Geçerli bir http veya https bağlantısı gir.', { type: 'error' }); el('source-url').focus(); return; }
  }
  local.busy = true;
  el('start-button').disabled = true;
  setText(el('start-label'), local.source === 'file' ? 'Dosya aktarılıyor…' : 'Ekleniyor…');
  setHidden(el('upload-progress'), local.source !== 'file');
  try {
    let job;
    if (local.source === 'file') {
      const form = new FormData();
      form.append('file', local.file);
      form.append('options', JSON.stringify(options));
      job = await upload('/api/jobs/file', form, fraction => {
        const percent = Math.round(fraction * 100);
        el('upload-bar').value = percent;
        setText(el('upload-percent'), `%${percent}`);
      });
    } else {
      job = await post('/api/jobs/url', { url, options });
    }
    resetSource();
    await jobCreated(job);
    toast('Kayıt sıraya alındı. Uygulama çalıştığı sürece işlem devam eder.', { type: 'success' });
    if (job?.id) navigateTo({ view: 'transcripts', job: job.id });
  } catch (error) {
    toastError(error);
  } finally {
    local.busy = false;
    setHidden(el('upload-progress'), true);
    el('upload-bar').value = 0;
    setText(el('upload-percent'), '%0');
    updateStart();
  }
}

function resetSource() {
  local.file = null;
  el('file-input').value = '';
  el('source-url').value = '';
  setText(el('file-name'), 'Video veya ses dosyasını buraya bırak');
  setText(el('file-meta'), 'ya da seçmek için tıkla');
  el('dropzone').classList.remove('has-file');
  setHidden(el('clear-file'), true);
}

export function initNewView({ navigate }) {
  navigateTo = navigate;
  buildModelGrid();
  fillSelect(el('new-language'), LANGUAGES);
  fillSelect(el('new-profile'), PROFILES);
  syncFromSettings();

  el('new-model-grid').addEventListener('change', () => { renderModelNote(); persist(); });
  el('new-language').addEventListener('change', persist);
  el('new-profile').addEventListener('change', persist);
  el('new-hotwords').addEventListener('input', persist);
  on('settings', syncFromSettings);
  on('settings-saved', () => setText(el('new-save-state'), 'Kaydedildi'));
  on('settings-error', () => setText(el('new-save-state'), 'Kaydedilemedi'));
  on('health', updateStart);

  el('tab-file').addEventListener('click', () => chooseSource('file'));
  el('tab-url').addEventListener('click', () => chooseSource('url', true));
  el('tab-list').addEventListener('click', () => chooseSource('list', true));
  for (const key of SOURCES) {
    el(`tab-${key}`).addEventListener('keydown', event => {
      if (event.key === 'ArrowLeft' || event.key === 'ArrowRight') {
        event.preventDefault();
        const step = event.key === 'ArrowRight' ? 1 : SOURCES.length - 1;
        const next = SOURCES[(SOURCES.indexOf(key) + step) % SOURCES.length];
        chooseSource(next);
        el(`tab-${next}`).focus();
      }
    });
  }

  const drop = el('dropzone');
  el('file-input').addEventListener('change', event => chooseFile(event.target.files[0]));
  drop.addEventListener('click', () => el('file-input').click());
  drop.addEventListener('keydown', event => {
    if (event.key === 'Enter' || event.key === ' ') { event.preventDefault(); el('file-input').click(); }
  });
  el('clear-file').addEventListener('click', () => el('file-input').click());
  for (const name of ['dragenter', 'dragover']) {
    el('view-new').addEventListener(name, event => { event.preventDefault(); drop.classList.add('drag-over'); });
  }
  el('view-new').addEventListener('dragleave', event => {
    if (!el('view-new').contains(event.relatedTarget)) drop.classList.remove('drag-over');
  });
  el('view-new').addEventListener('drop', event => {
    event.preventDefault();
    drop.classList.remove('drag-over');
    const files = event.dataTransfer?.files;
    if (!files?.length) return;
    if (LIST_FILE.test(files[0].name)) { openList(files[0]); return; }
    if (files.length > 1) toast('İlk dosya seçildi. Diğer kayıtları ayrıca ekleyebilirsin.');
    chooseFile(files[0]);
  });
  // Never let a stray drop navigate the app window away.
  window.addEventListener('dragover', event => event.preventDefault());
  window.addEventListener('drop', event => event.preventDefault());

  el('source-url').addEventListener('paste', event => {
    const text = event.clipboardData?.getData('text/plain') || '';
    if (!looksLikeList(text)) return;
    event.preventDefault();
    chooseSource('list');
    el('lecture-text').value = text;
    findLinks(text);
  });
  el('lecture-find').addEventListener('click', () => findLinks());
  el('lecture-open').addEventListener('click', () => el('lecture-file').click());
  el('lecture-file').addEventListener('change', event => { openList(event.target.files[0]); event.target.value = ''; });
  el('lecture-back').addEventListener('click', () => { local.items = []; local.selected = new Set(); renderList(); el('lecture-text').focus(); });
  el('lecture-save').addEventListener('change', () => {
    setHidden(el('lecture-target'), !el('lecture-save').checked);
    if (el('lecture-save').checked && !local.folder) chooseTarget(); else updateStart();
  });
  el('lecture-folder').addEventListener('click', chooseTarget);

  el('source-url').addEventListener('input', updateStart);
  el('source-url').addEventListener('keydown', event => { if (event.key === 'Enter') start(); });
  el('start-button').addEventListener('click', start);
  window.addEventListener('beforeunload', event => {
    if (local.busy) { event.preventDefault(); event.returnValue = ''; }
  });
  updateStart();
}

export function showNewView() {
  syncFromSettings();
  updateStart();
}
