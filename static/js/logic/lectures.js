// Pure helpers for "Toplu": several recordings pasted together or read from a .md / .txt list.

import { formatClock } from '../format.js';
import { urlsFromText } from './downloads.js';

export const LIST_FILE = /\.(md|markdown|txt)$/i;
export const LIST_FILE_LIMIT = 1_000_000;

/** Two or more links in one paste belong to the batch tab, not to the single link field. */
export function looksLikeList(text) {
  return urlsFromText(text, 2).length > 1;
}

/** Rows the user starts with: everything except repeats and what the library already has. */
export function initialSelection(items) {
  return new Set((items || []).flatMap((item, index) => (item.same_as || item.existing ? [] : [index])));
}

/** Short state text of a row. */
export function rowNote(item) {
  if (item.same_as) return `${item.same_as}. bağlantıyla aynı kayıt`;
  if (item.existing) return item.existing.active ? 'Zaten sırada' : 'Zaten yazıya dökülmüş';
  return [item.date, item.duration ? formatClock(item.duration) : ''].filter(Boolean).join(' · ') || 'Adını yazabilirsin';
}

/** "16 bağlantı · 15 seçili · 1 tekrar" */
export function listSummary(items, selected) {
  const repeats = items.filter(item => item.same_as).length;
  const known = items.filter(item => !item.same_as && item.existing).length;
  return [`${items.length} bağlantı`, `${selected.size} seçili`, repeats ? `${repeats} tekrar` : '',
    known ? `${known} zaten var` : ''].filter(Boolean).join(' · ');
}

/** Body of POST /api/jobs/batch. A ticked row that is already in the library means "again". */
export function batchBody(items, selected, titles, { options, folder = '', format = 'txt' }) {
  const chosen = items.map((item, index) => ({ item, index })).filter(({ index }) => selected.has(index));
  return {
    items: chosen.map(({ item, index }) => ({ url: item.url, title: String(titles[index] ?? item.title ?? '').trim().slice(0, 250) })),
    options, folder, format, repeat: chosen.some(({ item }) => Boolean(item.existing)),
  };
}
