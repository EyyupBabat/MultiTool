// Transcript library rows (pure): what tells the records of one series apart comes first.

const SEPARATOR = ' - ';

/** Series names shared by at least two titles ("Ders - Hafta 01 - Konu" → "Ders"). */
export function seriesOf(titles) {
  const seen = new Map();
  for (const title of titles) {
    const at = title.indexOf(SEPARATOR);
    if (at > 0 && title.slice(at + SEPARATOR.length).trim()) seen.set(title.slice(0, at), (seen.get(title.slice(0, at)) || 0) + 1);
  }
  return new Set([...seen].filter(([, count]) => count > 1).map(([name]) => name));
}

/** "Ders - Hafta 01 - Konu" → { name: "Hafta 01 - Konu", series: "Ders" }; other titles stay whole. */
export function splitTitle(title, series) {
  const at = title.indexOf(SEPARATOR);
  const head = at > 0 ? title.slice(0, at) : '';
  return series.has(head) ? { name: title.slice(at + SEPARATOR.length).trim(), series: head } : { name: title, series: '' };
}
