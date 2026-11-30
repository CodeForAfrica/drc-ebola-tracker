/* Reduce the committed outbreak-news mirrors into site/src/data/outbreak_news.json
   for the Early-warning page's "Epidemic press releases across Africa" panel.
   Merges the auto feed (data/outbreak_news.csv — WHO DON + Africa CDC, by
   tools/fetch_outbreak_news.js) with curated ministry entries
   (data/outbreak_news_manual.csv). No value is edited; items are only deduped,
   sorted newest-first and capped. Every item links to its official source.

   Usage: node scripts/outbreak_news.cjs ../data/outbreak_news.csv ../data/outbreak_news_manual.csv src/data/outbreak_news.json */
const fs = require('fs');
const [, , autoPath, manualPath, out] = process.argv;
const LIMIT = 80;

/* minimal RFC-4180 CSV parser (handles quoted fields with commas/newlines) */
function parseCsv(text) {
  const rows = [];
  let row = [], cell = '', q = false;
  for (let i = 0; i < text.length; i++) {
    const c = text[i];
    if (q) {
      if (c === '"') { if (text[i + 1] === '"') { cell += '"'; i++; } else q = false; }
      else cell += c;
    } else if (c === '"') q = true;
    else if (c === ',') { row.push(cell); cell = ''; }
    else if (c === '\n') { row.push(cell); rows.push(row); row = []; cell = ''; }
    else if (c !== '\r') cell += c;
  }
  if (cell !== '' || row.length) { row.push(cell); rows.push(row); }
  return rows;
}
function readRows(p) {
  if (!p || !fs.existsSync(p)) return [];
  const rows = parseCsv(fs.readFileSync(p, 'utf8').trim());
  const head = rows.shift();
  return rows.filter((r) => r.length >= head.length && r.some((x) => x)).map((r) => Object.fromEntries(head.map((h, i) => [h, (r[i] || '').trim()])));
}

const all = [...readRows(autoPath), ...readRows(manualPath)].filter((r) => r.date && r.url && r.title);
const byUrl = new Map();
for (const r of all) if (!byUrl.has(r.url)) byUrl.set(r.url, r); // first wins; manual is read last, so auto takes precedence on a shared URL
const items = [...byUrl.values()].sort((a, b) => b.date.localeCompare(a.date)).slice(0, LIMIT);

const latest = items[0] ? items[0].date : null;
const result = {
  asof: latest,
  latestCount: items.filter((r) => r.date === latest).length, // releases on the most recent date (for the nav badge)
  count: items.length,
  diseases: [...new Set(items.map((r) => r.disease))].sort(),
  sources: [...new Set(items.map((r) => r.source_type))],
  items,
};
fs.writeFileSync(out, JSON.stringify(result));
console.log(`outbreak news: ${items.length} items (${result.asof} … ${items[items.length - 1] ? items[items.length - 1].date : '-'}); sources ${result.sources.join(', ')}`);
