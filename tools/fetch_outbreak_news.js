/* Harvest official epidemic press releases across Africa into the committed mirror
   data/outbreak_news.csv (auto sources only). Manual/curated ministry entries live
   separately in data/outbreak_news_manual.csv and are NOT touched here.

   Sources (official only — never aggregators/news):
     - WHO Disease Outbreak News (DON) JSON API, filtered to African countries /
       the WHO African Region. Title format is "<disease> - <country>".
     - Africa CDC "Disease Outbreak" RSS (africacdc.org/disease-outbreak/feed/).

   No value is invented: we store only what the source published (title, date, URL)
   plus a disease/country tag derived by keyword match from the title. Items with no
   usable date or URL are dropped.

   Usage:  node tools/fetch_outbreak_news.js
   Network goes through curl (proxy-preconfigured), as in fetch_facilities.js. */
const fs = require('fs');
const path = require('path');
const { execSync } = require('child_process');

const OUT = path.join(__dirname, '..', 'data', 'outbreak_news.csv');
const WHO_TOP = 100; // recent DON items to scan before the African filter (WHO API caps $top at 100)

const AFRICA = [
  'Algeria', 'Angola', 'Benin', 'Botswana', 'Burkina Faso', 'Burundi', 'Cabo Verde', 'Cape Verde',
  'Cameroon', 'Central African Republic', 'Chad', 'Comoros', 'Congo', 'Democratic Republic of the Congo',
  "Côte d'Ivoire", "Cote d'Ivoire", 'Ivory Coast', 'Djibouti', 'Egypt', 'Equatorial Guinea', 'Eritrea',
  'Eswatini', 'Swaziland', 'Ethiopia', 'Gabon', 'Gambia', 'Ghana', 'Guinea-Bissau', 'Guinea', 'Kenya',
  'Lesotho', 'Liberia', 'Libya', 'Madagascar', 'Malawi', 'Mali', 'Mauritania', 'Mauritius', 'Morocco',
  'Mozambique', 'Namibia', 'Niger', 'Nigeria', 'Rwanda', 'Sao Tome and Principe', 'Senegal', 'Seychelles',
  'Sierra Leone', 'Somalia', 'South Africa', 'South Sudan', 'Sudan', 'United Republic of Tanzania',
  'Tanzania', 'Togo', 'Tunisia', 'Uganda', 'Zambia', 'Zimbabwe',
];
const AFRICA_REGION = ['African Region', 'WHO African Region', 'Africa'];

const DISEASES = [
  ['Ebola', /ebola/i], ['Marburg', /marburg/i], ['Mpox', /mpox|monkeypox/i], ['Cholera', /cholera/i],
  ['Measles', /measles/i], ['Yellow fever', /yellow fever/i], ['Lassa fever', /lassa/i],
  ['Poliovirus', /polio/i], ['MERS', /mers|middle east respiratory/i], ['Influenza A(H5N1)', /h5n1|avian influenza|influenza a/i],
  ['Dengue', /dengue/i], ['Chikungunya', /chikungunya/i], ['Rift Valley fever', /rift valley/i],
  ['Meningitis', /meningit/i], ['Diphtheria', /diphtheria/i], ['Anthrax', /anthrax/i], ['Plague', /plague/i],
  ['COVID-19', /covid|sars-cov-2/i], ['Sudan virus disease', /sudan virus/i], ['Hepatitis', /hepatitis/i],
  ['Malaria', /malaria/i], ['Typhoid', /typhoid/i], ['Nipah', /nipah/i], ['Rabies', /rabies/i],
];

function diseaseOf(title) {
  for (const [name, re] of DISEASES) if (re.test(title)) return name;
  // fall back to the short lead of the title; anything long/ambiguous chips as "Other"
  const m = title.split(/\s[-–]\s|[-–]\s/)[0].trim();
  return m && m.length <= 32 && !m.includes(',') ? m : 'Other';
}
// This tracker is Ebola-only: keep just Ebola disease press releases (maintainer decision).
const isEbola = (title) => /ebola/i.test(title);
function countriesOf(title) {
  const hit = AFRICA.filter((c) => title.includes(c));
  // drop a shorter name wholly contained in a longer matched one (Congo vs DR Congo; Guinea vs Guinea-Bissau)
  const kept = hit.filter((c) => !hit.some((o) => o !== c && o.includes(c)));
  if (kept.length) return [...new Set(kept)].join(', ');
  if (AFRICA_REGION.some((r) => title.includes(r))) return 'WHO African Region';
  return '';
}

function curlJson(url) { return JSON.parse(execSync(`curl -sS --max-time 40 -A "drc-ebola-tracker-build/1.0" "${url}"`, { maxBuffer: 64 * 1024 * 1024 }).toString()); }
function curlText(url) { return execSync(`curl -sS --max-time 40 -A "Mozilla/5.0 drc-ebola-tracker-build/1.0" "${url}"`, { maxBuffer: 64 * 1024 * 1024 }).toString(); }

function whoDon() {
  const url = 'https://www.who.int/api/news/diseaseoutbreaknews?sf_provider=dynamicProvider372&sf_culture=en'
    + '&%24orderby=PublicationDateAndTime%20desc&%24select=Title,ItemDefaultUrl,PublicationDateAndTime'
    + `&%24format=json&%24top=${WHO_TOP}`;
  const rows = [];
  for (const it of (curlJson(url).value || [])) {
    const title = (it.Title || '').replace(/\s+/g, ' ').trim();
    const date = (it.PublicationDateAndTime || '').slice(0, 10);
    const slug = (it.ItemDefaultUrl || '').replace(/^\//, '');
    if (!title || !date || !slug) continue;
    const country = countriesOf(title);
    if (!country) continue; // not an African item
    if (!isEbola(title)) continue; // Ebola-only feed
    rows.push({ date, country, disease: diseaseOf(title), authority: 'WHO',
      source_type: 'who-don', title, url: `https://www.who.int/emergencies/disease-outbreak-news/item/${slug}` });
  }
  return rows;
}

function africaCdc() {
  const xml = curlText('https://africacdc.org/disease-outbreak/feed/');
  const rows = [];
  for (const m of xml.matchAll(/<item>([\s\S]*?)<\/item>/g)) {
    const it = m[1];
    const pick = (tag) => { const r = it.match(new RegExp(`<${tag}>([\\s\\S]*?)</${tag}>`)); return r ? r[1].replace(/<!\[CDATA\[|\]\]>/g, '').trim() : ''; };
    const title = pick('title').replace(/&#8211;|&#8217;|&amp;/g, (s) => ({ '&#8211;': '–', '&#8217;': '’', '&amp;': '&' }[s])).replace(/\s+/g, ' ').trim();
    const link = pick('link');
    const pub = pick('pubDate');
    if (!title || !link || !pub) continue;
    if (!isEbola(title)) continue; // Ebola-only feed
    const date = new Date(pub).toISOString().slice(0, 10);
    rows.push({ date, country: countriesOf(title) || 'Africa', disease: diseaseOf(title),
      authority: 'Africa CDC', source_type: 'africa-cdc', title, url: link });
  }
  return rows;
}

const esc = (v) => { v = String(v == null ? '' : v); return /[",\n]/.test(v) ? `"${v.replace(/"/g, '""')}"` : v; };

function main() {
  let rows = [];
  for (const [name, fn] of [['WHO DON', whoDon], ['Africa CDC', africaCdc]]) {
    try { const r = fn(); console.log(`${name}: ${r.length} African items`); rows.push(...r); }
    catch (e) { console.error(`${name} FAILED: ${e.message} (keeping the other sources)`); }
  }
  // dedupe by url, newest first
  const byUrl = new Map();
  for (const r of rows) if (!byUrl.has(r.url)) byUrl.set(r.url, r);
  rows = [...byUrl.values()].sort((a, b) => b.date.localeCompare(a.date));
  const header = 'date,country,disease,authority,source_type,title,url';
  const body = rows.map((r) => [r.date, r.country, r.disease, r.authority, r.source_type, r.title, r.url].map(esc).join(','));
  fs.writeFileSync(OUT, header + '\n' + body.join('\n') + '\n');
  console.log(`wrote ${path.relative(path.join(__dirname, '..'), OUT)} with ${rows.length} rows (${rows[0] ? rows[0].date : '-'} … ${rows[rows.length - 1] ? rows[rows.length - 1].date : '-'})`);
}
main();
