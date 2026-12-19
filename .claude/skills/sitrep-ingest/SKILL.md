---
name: sitrep-ingest
description: Fetch new INSP Ebola SitRep PDFs from insp.cd, extract the national summary and health-zone tables, and write the two timestamped CSVs into data/. Use when asked to update, ingest, or check for new sitreps.
---

# INSP SitRep ingestion

Step-by-step procedure for an AI agent to fetch the daily INSP situation report on the
2026 Bundibugyo ebolavirus outbreak in DRC and turn it into two CSVs.

This is plain Markdown — any agent can follow it, not just Claude Code.

## Non-negotiable rules

1. **Never invent, estimate, or interpolate a figure.** Every number written to a CSV must be
   printed in the PDF or computed from PDF figures by an arithmetic rule stated here. If a value
   is absent, leave the cell empty.
2. **Stop on a failed validation gate** (step 9). Do not write partial or "best effort" CSVs, and
   do not "fix" a number so the totals balance. Report what failed and which page it came from.
   The one exception is the **single-cell rule** in step 9: a table-vs-narrative disagreement on a
   field that feeds exactly one CSV cell leaves that cell empty instead of stopping the run.
3. **One PDF in, two CSVs out.** Never merge figures from two different sitreps into one row.
4. Figures are French-formatted: `48,0%` is 48.0 percent; `5 584` (narrow/non-breaking space)
   is 5584. Normalise before parsing.
5. **Use the committed scripts in `tools/`, and never patch them in an unattended run** (see below).

## The committed scripts (use them; do not rebuild them)

Every run uses the scripts in `tools/`. They are the parser and build helpers this skill describes; an
unattended run cannot rebuild them, and must not try.

| Script | What it does |
|---|---|
| `tools/sitrep_ingest.py` | Steps 3–10 for one PDF: identity, banner, Tableaux 1–3, narrative cross-checks, every hard gate, the single-cell rule, the ND share rule, both CSVs. Dry run by default; `--write` writes only when every gate passes. |
| `tools/sitrep_build.py` | Dashboard data from the committed CSVs: `append N … --nd nd.json` (dry run prints the discrepancy list; `--write` adds the rows and mirrors), `check N …` (rebuilds a committed report's artefacts and diffs them). |
| `tools/v1_zone.py` | Maps a newly reported zone from the INRB-UMIE archived v1 shapefile (polygon to 5 dp, v1 Population, DMS centroid), after checking that the file reproduces Wapinda exactly. |
| `tools/test_sitrep_ingest.py` | Regression test: the file-name reader over every file-name form in step 3; then re-parses every committed report from N°126 (plus the not-ingested N°150 and N°169) and checks the CSVs are byte-identical to `data/`, that each maintainer-decision report fails exactly the gates its decision names, that nothing crashes or is written in a dry run, and that `sitrep_build.py check` finds no difference from N°131. PDFs are fetched at test time; none is committed. |

```bash
UV_HTTP_TIMEOUT=180 uv run --with pdfplumber --python 3.12 python -I tools/sitrep_ingest.py <pdf> data --title-number <N from the post title>          # dry run
UV_HTTP_TIMEOUT=180 uv run --with pdfplumber --python 3.12 python -I tools/sitrep_ingest.py <pdf> data --title-number <N> --write
uv run --with pdfplumber --python 3.12 python -I tools/test_sitrep_ingest.py            # before and after any parser change
```

Ingest reports in order (each one's known zones and the ND share rule read the earlier reports in `data/`).
`--title-number` (the post title's number) is required: gate 6 compares it with the PDF header.

**The parser never crashes on a PDF's content.** A value later gates depend on that cannot be read (a header,
a date, a table anchor, the banner labels, a Total row, the earlier reports it needs) is a FAIL at a named gate,
and the run stops there; any other parser error is reported as a FAIL naming its line, never as a traceback.
Either way nothing is written and the exit status is 1. The 1 Nov 2026 run crashed on N°169's file name before
this was added.

**Not covered by the test, by maintainer decision (2 Nov 2026):** N°116–125 stay as written by the N°116–130
backfill, not parser output (one-decimal CFRs where the PDF prints two, older layouts that stop the parser),
and are not re-ingested. `sitrep_build.py check` compares `zones_timeseries_full.csv` rows and `zones_sitrepN.csv`
mirrors only from N°146: rows written before the 8 Oct 2026 geometry update have no population or per-100k for
the zones then unmapped, and stay as written.
`--today` is only for re-parsing past reports (gate 5). `--accept-t3-row-anomaly` is a per-run maintainer
decision (step 6) and is off by default; it never appears in a scripted, scheduled or looped run.

**When a new layout breaks the parser:**
- **Unattended run** (scheduled, routine, no maintainer in the session): stop and report. Name the report, the
  gate or exception, the page and the printed text that broke it, and write nothing for that report or any later
  one. Never patch the parser, the gates or the figures, and never pass an accept flag.
- **Attended session** (a maintainer is directing the work): fix `tools/sitrep_ingest.py`, document the layout
  case in this skill, add the report to `CASES` in `tools/test_sitrep_ingest.py` (with the gates it is expected to
  fail, if a maintainer decision covers it), and run the test: every case must still pass before the fix is
  committed. A report a maintainer accepts despite a failed gate is a `CASES` entry with its `fails`, never a
  new default.

## Outputs

Both files go in `data/`, named with the **publication date** taken from the PDF header:

| File | Grain | Naming |
|---|---|---|
| `summary_sitrep<NNN>_<YYYY-MM-DD>.csv` | one row — national snapshot | `summary_sitrep101_2026-08-24.csv` |
| `zones_sitrep<NNN>_<YYYY-MM-DD>.csv` | one row per health zone | `zones_sitrep101_2026-08-24.csv` |

### Schema — summary CSV

```
sitrep_number,report_date,publication_date,provinces,zones,confirmed_deaths,
fatality_rate_pct,patients_in_isolation,recovered_patients,suspects_today,
contact_tracing_pct,source_pdf
```

### Schema — zones CSV

```
sitrep_number,report_date,publication_date,status,zone,province,
confirmed_cases,confirmed_deaths,population_2024,zone_cfr_pct,cases_per_100k
```

All dates are ISO `YYYY-MM-DD`. Percentages are numbers, not strings (`48.0`, not `48,0%`).

---

## Step 1 — Discover sitreps

**Use the WordPress REST API, not the HTML listing page.** `https://insp.cd/category/sitrep/`
returns **403** to non-browser clients; the REST API returns 200 from plain `curl`/`urllib`
with no headers or auth.

```
https://insp.cd/wp-json/wp/v2/posts?categories=308&per_page=25&page=1&_fields=id,date,modified,slug,title,content
https://insp.cd/wp-json/wp/v2/posts?categories=219&per_page=25&page=1&_fields=id,date,modified,slug,title,content
https://insp.cd/wp-json/wp/v2/posts?categories=307&per_page=25&page=1&_fields=id,date,modified,slug,title,content
```

- Category `308` is `sitrep`. Re-resolve it if it ever 404s:
  `https://insp.cd/wp-json/wp/v2/categories?search=sitrep`
- **Query categories `219` (Actualités) and `307` (Activité COUSP) as well, and merge all three by
  sitrep number.** Don't rely on `308` catching everything. N°156 and N°158 were filed under `307` and
  `308` only, N°157 under `219` and `308`. INSP sometimes
  posts a sitrep under `219` only. N°115 (7 Sept 2026, `SitRep_MVEBDB_115_06_09_2026.pdf`) never
  reached `308`, so every `308`-only run treated it as unpublished until 12 Oct 2026. N°146 first went
  up on 9 Oct under `219` only (post 25689) and was re-posted to `308` on 11 Oct as `…-1.pdf`; the
  two PDFs are byte-identical. `219` also carries news, so keep only posts whose title matches
  `SitRep`.
- Results are newest-first. `page=1` is enough for a daily run; paginate only for a backfill.
  Requesting a page past the end returns HTTP 400 — treat that as "end of list", not an error.
- Sitreps are published irregularly: several can appear on one day, and some numbers are never
  posted. Drive off what exists, never off "yesterday's number + 1". To confirm a number is missing
  rather than overlooked, check categories `308` and `219`, search all categories
  (`/wp-json/wp/v2/posts?search=142`), and list the PDFs **uploaded** around the expected date
  (`/wp-json/wp/v2/media?after=2026-10-02T00:00:00&before=2026-10-12T23:59:59&per_page=100`).
  Search the media library by date, not only by name: early filenames vary
  (`SitRep_MVE_RDC_20260701_OK.pdf`, `…_N_63_…`, `…_NA°046_…`), and a file can be uploaded with
  no post at all.
- Full sweep of N°1–149 on 12 Oct 2026 (both categories, search, media by upload date):
  - **No post and no file anywhere:** N°3, 29, 43, 45, 75, 76, 142.
  - **N°48 has a post** in `308` (3 July, `SitRep_MVE_RDC_20260701_OK.pdf`); it was recorded as
    missing only because its filename carries a date, not a number.
  - **N°63 exists only as a media file** with no post (`SitRep_MVE_RDC_N_63_16-07-2026_Final.pdf`,
    uploaded 17 July). `data/national_timeseries.csv` has it as `missing`, citing a filename
    without `_Final` that returns 404.
  - **N°115 is posted under `219` only** (see above). Not yet ingested.
  - N°6, N°131 and N°146 each have two posts of the same PDF.
  N°142: nothing found as of 12 Oct 2026. The
  cumulative jump from N°141 to N°143 (+161) is larger than N°143's own new cases (59); the
  difference belongs to the unpublished day. Never interpolate it.
- INSP sometimes posts the same report twice: N°131 has two posts (`…_22_09_2026.pdf` and
  `…_22_09_2026-1.pdf`), and the PDFs are byte-identical. Compare the PDFs before treating a second
  post as a correction. A real correction shows up as a changed `modified` date on the post (add
  `modified` to `_fields`), different PDF bytes, or a `…-1.pdf` upload.
- **A `-N` suffix on its own is not a re-upload.** N°144's post embeds `…_05_10_2026-2.pdf`, and
  the post was edited the day after it went up, yet the media library
  (`/wp-json/wp/v2/media?search=SitRep_MVEBDB_144`) holds a single file uploaded with the post,
  and the base, `-1` and `-3` names return 404. WordPress adds the suffix when a filename is already
  taken. Before treating a suffixed file or an edited post as a correction, check the media library
  for more than one upload and compare the PDF bytes. Status and number parsing handle the suffix
  as is.

Skip any post whose sitrep number already has both CSVs in `data/`, **except** a report ingested
with a cell left empty under the single-cell rule (step 9; see *Open items* at the end). Re-check
those on every run, and if a corrected upload has appeared, re-ingest that report.

## Step 2 — Resolve the PDF URL

The PDF is not linked with an `<a href>`. It is embedded by the `pdfemb` plugin as a
base64url-encoded JSON blob inside the iframe `src` in `content.rendered`:

```python
m = re.search(r'pdfemb-data=([A-Za-z0-9_-]+)', post['content']['rendered'])
s = m.group(1) + '=' * (-len(m.group(1)) % 4)          # restore padding
pdf_url = json.loads(base64.urlsafe_b64decode(s))['url']
```

Fallback if that pattern is gone: `re.search(r'href="([^"]+\.pdf)"', html)`.
If neither matches, stop and report the post URL — do not guess a `wp-content/uploads` path.

## Step 3 — Derive the four identity fields

| Field | Source | Notes |
|---|---|---|
| `sitrep_number` | post **title** | `SitRep N°101/MVEBDB/23/08/2026` → `101`. Strip leading zeros (`N°0100` → `100`). Allow a space before the slash (`SitRep N°143 /MVE-BDBV/…`, in both the title and the PDF header). Cross-check against the PDF header line (gate 6); if they disagree, stop and report. **The filename is never the source of the number or the date**: read them from the filename only to flag a mismatch, and if it has none readable, flag that and carry on (`tools/sitrep_ingest.filename_info`). |
| `report_date` | **PDF** page 1: `Date de rapportage : 23 août 2026` | Map French month names. The label changed in N°137: `Date de rapportage :` through N°136, `Date du rapport :` from N°137. Match either one: `Date (?:de rapportage\|du rapport)\s*:`. The first of the month is printed as an ordinal, `1er octobre 2026` (N°139): accept `\d+(?:er)?`. The header line's date (`SitRep N°141/MVE-BDBV/01/10/2026`) can disagree with this line (N°141 reports 2 Oct). Take `report_date` from `Date du rapport`, check it against the filename, and flag the mismatch. **Exception (N°150):** when `Date du rapport` disagrees with *both* the filename and the report's other printings (header line, table titles `au 11 octobre 2026`, narrative `En terme du 11 octobre`) *and* would collide with an adjacent sitrep's `report_date`, take the date the rest of the document supports and record the substitution in the run report and commit message. N°150 prints `Date du rapport : 12 octobre 2026` while its filename, header, both table titles and narrative say 11 Oct, and N°151 is 12 Oct: its `report_date` is 2026-10-11. In N°141 the filename backed `Date du rapport`, so the rule there stays as above. |
| `publication_date` | **PDF** page 1: `Date de publication : 24 août 2026` | The day and month can run together (`Date de publication : 20octobre 2026`, N°158): insert a space after the day digits before reading the month, but never split an ordinal (`1er octobre` must stay whole; an over-eager first fix broke N°139). **Not the WordPress post date** — they routinely differ (N°101 was published 24 Aug per the PDF but posted 25 Aug). Use the WP `date` only if the PDF line is missing, and note the substitution. |
| `status` | **PDF filename** | See below. |

### Deriving `status` from the filename

The filename's case varies: N°159 is `SITREP_MVEBDB_159_20_10_2026.pdf` (upper-case `SITREP`), every
earlier report `SitRep_…`. Match the filename case-insensitively wherever it is parsed (sitrep number,
date, status), and look PDFs up by the exact name the post embeds.

**The filename's number can be wrong (N°162).** N°162's post embeds `SITREP_MVEBDB_163_23_10_2026.pdf`; its
title and PDF header both say N°162, and the real N°163 is `SitRep_MVEBDB_163_24_10_2026.pdf`. Gate 6 compares
the post title with the PDF header, never the filename, so take the number from those two and flag the filename.
Keep the raw filename in `source_pdf`.

`provisional` if the filename stem contains a draft marker; otherwise `final`;
`unknown` if the filename carries no signal at all.

```python
stem = os.path.splitext(os.path.basename(pdf_url))[0]
if re.search(r'(?<![a-z])d[ar]a?ft', stem, re.I):   status = "provisional"
elif re.search(r'(?<![a-z])(final|vf|fv|ok+)(?![a-z])', stem, re.I): status = "final"
elif re.search(r'sitrep', stem, re.I):              status = "final"
else:                                               status = "unknown"
```

Real filenames the rule must survive (all observed on insp.cd):

| Filename | status | why |
|---|---|---|
| `SitRep_MVEBDB_101_23_08_2026.pdf` | final | no draft marker |
| `Draft_SitRep_MVE_RDC_N°055_08_07_2026.pdf` | provisional | `Draft_` |
| `Draft2_SitRep_MVE_RDC_N°054_07_07_2026.pdf` | provisional | `Draft2_` |
| `Draft-1-SitRep_MVE_RDC_N°040_23_06_2026.pdf` | provisional | `Draft-1-` |
| `Daft-SitRep_MVE_RDC_N18_01_06_2026_JO_PA-Final-1.pdf` | provisional | INSP typo for "Draft" — the `d[ar]a?ft` pattern catches it |
| `Draft-Final-SitRep_MVE_RDC_N°037_20_06_2026.pdf` | provisional | a *draft of* the final; draft marker wins |
| `SitRep_MVE_RDC_N_64_17-07-2026_OKK.pdf` | final | no draft marker |
| `Final-SitRep_MVE_RDC_N°044_27_06_2026.pdf` | final | explicit |
| `100.pdf`, `99.pdf`, `97-1.pdf`, `85.pdf` | **unknown** | INSP sometimes uploads a bare number — nothing to infer from |
| `final_draft_SitRep_MVEBDB_168_29_10_2026.pdf` | provisional | `final_draft`: draft marker wins (as `Draft-Final-`) |
| `final_draft_SitRep_MVE_RDC_N_169_30-10-2026.pdf` | provisional | as N°168; `N_169` and dashes in the date (N°170 too) |

The filename's number and date (for the mismatch flag only) are read from a `<number>[_-]DD[_-]MM[_-]YYYY` run
anywhere in the stem, whatever precedes the number (`_101_`, `N°055_`, `N18_`, `N_64_`, `N_169_`); a bare stem
(`100`, `97-1`) gives a number and no date; `SitRep_MVE_RDC_20260701_OK` gives a date and no number. The test
covers every name in this table plus N°063, N°080, N°081, N°144, N°159, N°162 and N°166's.

Always keep the raw filename in `source_pdf` so status can be re-derived later.
Never write `final` for a bare-number filename just because it looks like the others.

Validated against all 95 sitrep posts on insp.cd as of N°101: **56 final, 29 provisional, 10 unknown** (the 10 are the bare-number uploads `83`–`85`, `91`, `94`–`97`, `99`, `100`, all from August 2026). Re-run the classifier over the full list if you change the pattern.

## Step 4 — Download the PDF

Fetch `pdf_url` to a scratch directory. `curl` with no special headers is sufficient; from Python send a
`User-Agent` header (insp.cd answers 403 to urllib's default agent; `tools/sitrep_build.fetch_pdf` does).
Verify the response is a PDF (magic bytes `%PDF`) and non-trivial in size (> 100 KB; the reports
run ~700 KB / 10 pages). Keep the original filename.

## Step 5 — Extract text

```bash
uv run --with pdfplumber --python 3.12 python -c "
import pdfplumber,sys
p=pdfplumber.open(sys.argv[1])
print('\n'.join(pg.extract_text() or '' for pg in p.pages))" <file.pdf>
```

`UV_HTTP_TIMEOUT=180` on the first run — the pdfplumber dependency download can exceed the
30 s default. Do **not** use `pg.extract_tables()`; these tables are drawn without ruling lines
and `extract_text()` line parsing is more reliable.

## Step 6 — Parse the national summary

The page-1 KPI banner has interleaved glyphs and extracts garbled — e.g.
`5 584 C 2 O N 6 F 8 IR 0 M ÉS 48,0% 846 1 215 83 (D , u 4 Jou r % )`.
The banner holds six cells, left to right: cumulative cases, cumulative deaths, CFR, patients in
isolation/CTE, cumulative recovered, contact-tracing rate.

**Read the banner by glyph size, not from the extracted text line** (from N°141). *(N°141–205; replaced from N°206 by the label-position reader below, which reads these reports identically.)* In N°141 a
"new health zone" callout box is overprinted on the banner, and the text line becomes unreadable
(`8 C A 4 S 42 ▪ No u v e C l O l 4 e D N z É F …`). The banner's numbers are set in large bold
type (13.9–16.1 pt) and every other glyph in that band is smaller. So: find the first label line
by its word `SUIVI` (the second label line, `CAS DÉCÈS LETALITE …`, is overprinted too); take the
page-1 characters ≥ 12 pt lying 14–52 pt below it; sort them by x; and start a new cell at every
horizontal gap > 15 pt. This yields exactly six cells, e.g. `['8442', '4080', '48,3%', '846',
'2213', '73,1%']`. It reproduces the committed values of N°131–138 exactly. Gate: six cells, four
integers and two `nn,n%`, and cells 1–2 must equal Tableau 2's Total row. The positional reading
below is only a fallback, and **it no longer works while the callout is overprinted**: from N°143
the `LETALITE` label line is garbled too, so nothing usable follows it in the extracted text
(N°143–145). Use the glyph-size reader; if it fails its gate, stop rather than fall back.

**A blank or mis-spaced banner cell (N°164, N°166).** Read each cell under its own label column, never by
position alone, and keep the spacing inside a cell. N°164 prints no isolation figure at all: no glyph lies
under `ISOLEMENT/CTE`, so gap-splitting finds five cells and a positional reader would shift recovered into
isolation. When fewer than six cells are found, place each one under the nearest label word (`CAS`, `DÉCÈS`,
`LETALITE`, `ISOLEMENT/CTE`, `GUÉRIS`, `CONTACTS`) and mark the column with no glyphs as blank. Inside a cell,
keep a gap > 2 pt as a space: thousands spaces are 3–4.5 pt (`2 708`). N°166 prints isolation as `9 36` (a
3.4 pt gap after the 9); a reader that drops the space turns it into 936. An integer cell must read
`\d{1,3}( \d{3})*` or `\d+`. A blank or malformed cell fails the gate and stops the run; never fill it from the
narrative or anywhere else. Maintainer decisions (30 Oct 2026): N°164's `patients_in_isolation` is empty; N°166's
is empty because its narrative never prints 936 (it gives Ituri 359, Nord-Kivu 523, Tshopo 22 and Haut-Uélé 32
hospitalised, which add to 936, but a sum is not a printing). Both are under *Open items*. From N°164 the banner
also extracts as clean text (`10060 4887 48,6% 2 684 81,6 %`), but read it by glyphs as before.

**Every banner figure is matched to its own label by position (standing rule from N°206, 9 Dec 2026).** N°206
prints each banner label as a stack of short lines at its own height, with no common label line: `CUMUL DES CAS`
(one line); `CUMUL DES DÉCÈS` / `CONFIRMÉS`; `LETALITE` alone and lower; `PATIENTS EN` / `ISOLEMENT/CTE`;
`CUMUL DES` / `GUÉRIS`; `TAUX DE SUIVI DES` / `CONTACTS` / `(Du Jour)`. The glyphs are upright (pdfplumber
`upright` true, not rotated), 6 pt, and the figures are 11 pt, each at its own height under its stack (tops 281–306).
Text extraction interleaves the stacked lines, so `SUIVI` never comes out as a word and the SUIVI-line reader above
found no banner (N°207 the same). `banner_cells()` in `tools/sitrep_ingest.py` no longer uses the SUIVI line or a
fixed size:
- **Label glyphs:** page-1 glyphs no larger than `LETALITE` (+0.6 pt), in `LETALITE`'s colour, no digits, within
  40 pt above to 60 pt below it. The colour excludes the white callout of N°141–147, which is set in the label font
  and size. Label words on one line with gaps ≤ 10 pt form a phrase; phrases chained vertically (gap ≤ 10 pt) with
  overlapping x form a label stack. Each anchor (`CAS`, `DÉCÈS`, `LETALITE`, `ISOLEMENT/CTE`, `GUÉRIS`, `CONTACTS`,
  matched in the phrase's text with word breaks removed, so `ISOL` + `EMENT/CTE` and letter-spaced `P A T I E N T S`
  still read) must sit in exactly one phrase, and no two anchors may share a stack.
- **Figure glyphs:** digits, `,` and `%` at least 2 pt larger than `LETALITE`, from the highest anchor word down to
  25 pt below the lowest label. Callout digits (7–8 pt) and N°202–203's stray `(1197)` (7 pt) are smaller; the `24`
  of the "dernières 24 heures" heading lies lower. Glyphs on one line within 15 pt form one figure, and a gap > 2 pt
  inside it is kept as a space (`9 36`, N°166).
- **Matching:** a figure belongs to the label whose stack overlaps it in x, whose anchor word is not below it, and
  whose stack ends at most 25 pt above it. Every figure must match exactly one label and every label at most one
  figure, or the run stops (`banner figures each matched to exactly one label by position (…reason…)`). Isolation and
  recovered are never assigned by order. A label with no figure is a blank cell (N°164 isolation), which fails the
  well-formed gate as before.
- **Gates unchanged:** six well-formed cells; cases and deaths equal Tableau 2's (and Tableau 1's) Total; the printed
  CFR equals Tableau 2's Total CFR and the computed CFR; the contact-tracing rate must agree with the narrative and
  key messages.

N°217 prints the CFR label `LÉTALITÉ` (accented): label and anchor matching ignores É/È/Ê accents (formatting only).
It re-reads every committed report from N°126 to N°205, and held N°150, cell for cell as the SUIVI-line reader did,
which the regression test confirms. N°206's contact-tracing rate is still on the banner (`75,0%` under `TAUX DE SUIVI
DES CONTACTS (Du Jour)`), so contact tracing is still read from the banner.

**The overprinted callout is stale and is never data.** The "Nouvelle zone de santé touchée :
Alimbongo (Nord-Kivu), avec 4 cas confirmés dont 2 décès" box from N°141 is still printed on the
banner in N°143, 144 and 145, unchanged. In N°145 Alimbongo's Tableau 2 row is **5 cases / 3
deaths**, not the box's 4 / 2. Never read figures from this box, and never treat it as a new-zone
announcement for gate 8. Only the report's own narrative and Tableau 2 count, and Tableau 2 is
authoritative for zone figures. A zone already in the previous report needs no announcement anyway.

| CSV field | Where | N°101 value |
|---|---|---|
| `provinces` | page 1, "*N* Provinces touchées" | 6 |
| `zones` | page 1, "*N* Zones de santé touchées sur 151" | 57 |
| `confirmed_deaths` | banner, 2nd number | 2680 |
| `fatality_rate_pct` | banner, `LETALITE` | 48.0 |
| `patients_in_isolation` | banner, `PATIENTS EN ISOLEMENT/CTE` | 846 |
| `recovered_patients` | banner, `CUMUL DES GUÉRIS` | 1215 |
| `suspects_today` | alerts table (§"Situation des alertes notifiées"), Total row: *Alertes vérifiées et validées (cas suspect)* **vivants + décédés** | 165 + 112 = 277 |
| `contact_tracing_pct` | banner `TAUX DE SUIVI DES CONTACTS (Du Jour)` | 83.4 |

Cross-check `suspects_today` against the narrative in §2.1.1 (§1.1.3 in older reports), which
restates it. If the alerts table and the narrative disagree, apply the **single-cell rule** in
step 9: leave `suspects_today` empty. Never pick one of the two figures.

The narrative wording varies. Match a number, then an optional `(x,x %)`, an optional `alertes`,
an optional `ont été`, then `validées comme`. **Do not require the word "alertes"**:

| Report | Text |
|---|---|
| N°101 | `277 (20,7%) ont été validées comme cas suspects` |
| older | `Toutes les 408 alertes validées comme cas suspects`, `413 (26,3%) alertes ont été validées` |
| N°132 | `353 alertes ont été validées comme cas suspects` |
| N°136 | `Parmi les alertes vérifiées, 283 (15,9 %) ont été validées comme cas suspects` |
| N°137 | `dont 420 (16,5 %) ont été validées comme cas suspects` |
| N°138 | `Les 334 (16,9 %) alertes validées comme cas suspects ont tous été investiguées` |
| N°150 | `dont 334 (13,3 %)` + page number `4` + page break + `validées comme cas suspects`: allow a lone page number (`\d{1,2}`) between the figure and `validées`, only immediately before `validées`, or the page number is read as the figure |
| N°151 | `dont 522 (16,8 %) validées comme cas suspects` |
| N°153 | `dont\n612(15,3 %) validées comme cas suspects`: no space before the parenthesis; allow `\s*` between the figure and `(` |

**Total-row numbers above `Total Général` (N°159).** The nine Total numbers can be printed on their own
line *before* the label, with no `Total` prefix (`3 648 147 3 856 517 146 2 918 1 656 293` then
`Total Général`). Treat a numbers-only line directly followed by `Total Général` as the Total row.
`tools/sitrep_ingest.py` handles this layout (N°159–167 all use it).

**Known printing error, N°159's Tableau 3 Total row (maintainer decision, 2 Nov 2026).** It prints received total
**3 856**; its own received cells (3 648 + 147) and the province rows both give **3 795**. Every other column
equals the province sums, so suspects (517 + 146 = **663**) is unaffected, confirmed by the province rows and the
narrative. Not every column matched, as this skill used to say: the received total did not. N°159's committed
CSVs stay as they are (accepted by hand in PR #59). `--accept-t3-row-anomaly` is not widened to cover a typo in
the received cells, so a re-parse of N°159 stops at the Tableau 3 gate, and the regression test expects that
stop.

**`NA` cells in a province row (N°159) are not ND.** Nord-Ubangi printed `227 0 227 17 0 NA NA 17 3`:
received, validated, investigated and transferred are printed; only the two *invalidated* cells are
`NA`. The narrative explains it ("213 alertes ne disposent pas de classification définitive… dont 210 au
Nord-Ubangi et 3 au Sud-Ubangi") and counts Nord-Ubangi among the provinces "ayant transmis leurs
données". So `NA` here means *classification not yet final*, not *not reported*: the row contributes its
printed cells to the Total (received 3 648 and validated 517 include it), the `NA` cells contribute
nothing (invalidated 2 918 is the other provinces' sum), and the province gets **no** `nd.sus`
(maintainer decision, 22 Oct 2026). A row whose cells are all `ND` (or `ND` with one `NA`/`0`, below) is
the not-reported case. Split such a row on its printed cells only; never fill an `NA`.
`tools/sitrep_ingest.py` reads a nine-cell row with `NA` (and no `ND`) as printed, counting each `NA` as
contributing nothing to the column sums, and flags it.

**A tenth column from N°169: "Nombre de suspects non investigués".** Tableau 3's header gains a column between
*investigués* and *transférés au CT/CTE*, so province and Total rows have ten cells
(`Ituri 1 180 52 1 232 92 52 1 088 0 142 2 76`). Detect it from the header (`non investigu`), read rows and the
Total as ten cells with the extra check *investigated + not investigated = validated (alive + dead)* (it holds on
every row of N°169 and N°170, which keeps the split of thousands-spaced numbers unique), then drop the new cell so
everything downstream reads the classic nine. An ND row then has ten `ND` cells. Validated suspects (cells 4 + 5)
are unchanged in meaning.

**The Total numbers above `Total` with `Général` on the next line (N°169, N°170).** The N°159 layout, but the
label is split over two lines (`3 658 144 3 802 … 212` / `Total` / `Général`). Treat a numbers-only line followed
by `Total Général`, or by `Total` and then `Général`, as the Total row.

**A page number inside the Total block (N°157).** When a page break falls right after the Total row,
the page number (`4`) sits on its own line before `Figure 1` and is read as a tenth Total-row token,
so no split matches. Skip a lone 1–2-digit line inside the Total block.

**Splitting the Total row into its nine columns.** The Total row is sometimes on the same line as
`Total` and sometimes on the next. Its numbers use thousands spaces (`1 155 174 …` is 1155 then 174),
so split it with the checks "received vivants + décédés = total" and "investigated ≤ validated",
not on spaces:

- A token longer than 3 digits is a whole number printed without a thousands space (Ituri's `1119`
  in N°131). Only join tokens when the first has 1–3 digits and each following token has exactly 3.
- Several splits can pass those checks. `… 1 496 0 283 115` reads as `1496, 0, 283, 115` or as
  `1, 496, 0, 283115`. Pick the split that equals the column sums of the province rows, which
  normally gives exactly one. Validated suspects (columns 4 + 5) are usually the same in every split;
  check that rather than assume it.

**A province row that is short or internally inconsistent.** Seen so far: N°136 (Nord-Kivu, a
blank cell), N°140 (Tshopo prints all nine cells but `91 2 92`, so received ≠ alive + dead) and
N°143 (Sud Ubangi, `36 0 36 0 0 36 0 0`, one of the last three cells blank). With the opt-in flag
described below, `suspects_today` counts as determined only if: (a) some Total-row reading has
investigated ≤ validated, and (b) its validated pair, minus the sums of the consistent province
rows, equals the validated cells the anomalous row **actually prints**. Those are cells 4–5 of a
9-cell row, or cells 3–4 or 4–5 of an 8-cell row (blank before or after them). (c) That gives
exactly one value, and (d) it equals the narrative. Without the flag every such row is a stop:
earlier code silently passed N°143 because the Total row implied the blank was 0, which this
rule forbids. N°140 (514) and N°143 (256) were accepted by maintainer decision on 6 Oct 2026.

**A province row with a blank cell (first seen in N°136).** The Nord-Kivu row printed 8 of its 9 cells
(`761 761 77 21 630 0 98 46`). The received-deceased cell was blank, and the row was also
inconsistent elsewhere: invalidated-alive was 630 against the 634 the Total row implies.

- Never fill a blank cell, and never "correct" a row. A short row fails the province-sum check above.
- `suspects_today` is still determined if validated suspects (vivants + décédés) is the same in
  every possible Total-row split *and* equals the narrative.
- Accepting the report in that case is a **per-run maintainer decision**. It is never a default,
  and the parser must not make it by itself. `tools/sitrep_ingest.py` exposes the decision as an opt-in flag
  (`--accept-t3-row-anomaly`, first used for N°136). That flag must default to off, must be passed by
  hand for the one report a maintainer approved, and must **never** appear in a scripted,
  scheduled or looped invocation. Record the row and the reasoning in the commit message, as was
  done for N°136.
- A row of zeros (short or full) is decided by the narrative's list of transmitting provinces (transmission
  rule, 1 Dec 2026, below): ND when the province is left out, 0 when it is listed.
- **Blank cells, N°199 (per-run maintainer decision, 1 Dec 2026):** `Ituri 1 506 1506 149 1 357 0 149 68` prints
  seven cells for nine columns. Under `--accept-t3-row-anomaly` the parser now also tries the row with one or two
  blank columns: the printed cells, read with their thousands groups, must fit **exactly one** placement in which
  every printed cell equals the Total row minus the other rows in its column, and each blank cell must follow from
  the row's own printed cells (alive + dead = total; when the Total row shows every alert verified, validated +
  invalidated = total). N°199: columns 2 and 5 (deceased alerts, validated deceased) are 0 (1 506 − 1 506; 1 506 −
  149 − 1 357 − 0), and suspects 342 = Total row (290 + 52) = province rows (193 + 149) = narrative. Nothing is
  written for the row itself; only `suspects_today`. The old blank-cell reader (one raw token per cell) could not
  read this row: `1 506` is one cell.
- Any other short-row case is a stop.

**A province that did not report (ND).** Tableau 3 prints `ND` in the cells of a province that
sent no alert data: all nine cells (`Ituri ND ND ND ND ND ND ND ND ND`; N°119–121, 147–149), or
`ND` with `NA` or `0` in one cell (`Sud Ubangi ND ND NA ND ND ND ND ND NA`, N°123;
`ND ND 0 ND …`, N°128; `ND ND NA ND …`, N°114 and N°129–130). Older layouts mark it in the
suspects and contact-tracing tables instead (`Haut-Uélé ND ND ND`, N°061–065). Rows seen so far:
Sud-Kivu (N°062, 064, 114, 119), Sud-Ubangi (N°119–121, 123, 128–130, 147–149), Haut-Uélé
(N°062, 129) and Ituri (N°147, 149); contact tracing ND for Haut-Uélé (N°061–065), Sud-Ubangi
(N°148) and Ituri + Sud-Ubangi (N°149). Leave the row out of the province sums and report which
provinces were ND. Never read `ND` as 0. Report it as a flag in the run summary: the dashboard
marks every figure whose SitRep records a province as ND (`D.nat2[].nd`,
`data/not_reported_provinces.csv`), so a later dashboard update needs the list. The Total row and the narrative then cover the reporting provinces only
(N°149: "l'Ituri et le Sud-Ubangi n'ont pas transmis de données actualisées (ND)"), so the
printed suspects figure is not comparable with other days.

**The ND share rule (standing rule from 30 Oct 2026; apply it without a flag or a maintainer decision).**
For each province Tableau 3 records as ND, go back report by report. **Look-back (standing rule, maintainer
decision 3 Dec 2026; replaces the earlier "rows summed against the Total" denominator):** the **denominator** is the
earlier report's **committed `suspects_today`** in `data/`; the **numerator** is the ND province's own validated
suspects (vivants + décédés) in that report's Tableau 3, which must **read cleanly on its own row without any accept
flag** (a unique consistent reading; a row with `NA` cells, like Nord-Ubangi in N°159, counts: read its printed
validated cells; an all-zero row follows the transmission rule). If that report's `suspects_today` is empty, or the
province's row is ND or does not read cleanly, look back to the most recent earlier report where both hold. **Never
re-apply an earlier run's accept flag.** Take the numerator as a share of the denominator and add the shares of all
ND provinces. (First needed for N°200: Sud-Ubangi ND, and N°199's Tableau 3 reconciles with its Total only under the
blank-cell reading accepted for N°199 alone; its committed 342 and Sud-Ubangi's own clean row, 2, give 0.58 %.
Re-checked on every report with an ND province, N°128–198: no kept/empty decision changes. The shares change only
where the old denominator came from a report whose `suspects_today` is empty: N°164–174 now reach N°159 for
Nord-Ubangi (17 of 663 = 2.56 %, was 5 of N°163's 424 = 1.18 %) and N°164 N°162 for Ituri (258 of 549, was 183 of
N°163's 424), so N°164 is 49.56 % (was 44.34 %), still empty; N°176–177 reach N°159 too, 2.56 % (was 4 of N°175's
559 = 0.72 %), still kept.) **Under 5 %: keep
`suspects_today`. 5 % or more: leave it empty.** Report each province's figure, report number and share
in the run summary and the commit message. The dashboard's `sus` marker goes on every report with an ND
province, whichever way the rule goes. If an earlier report's Tableau 3 cannot be read, stop: that is
for a person. The earlier PDFs are found by the `source_pdf` name in each `data/summary_sitrep*.csv`
(media-library search by filename); from Python send a `User-Agent` header, since insp.cd answers 403 to
urllib's default agent.

Precedents: N°147 (270) and N°149 (310) left `suspects_today` empty because Ituri, the largest source of
alerts, was ND; N°148 kept 473 because only Sud-Ubangi (2 suspects in N°146) was ND (maintainer decisions,
before the rule). The rule was first applied by maintainer decision to N°160–163 (26 Oct 2026):
N°160–162 (Sud-Ubangi 0 + Nord-Ubangi 17, both N°159, of 663 = 2.6 %) kept 481, 451 and 549; N°163
(Bas-Uélé 24 + Tshopo 6 of N°162's 549 = 5.46 %, plus Sud-Ubangi 0 of N°159's 663) left 424 empty. As a
standing rule: N°164 (Ituri 183 + Nord-Ubangi 5 of N°163's 424 = 44.34 %) left 249 empty; N°165
(Nord-Ubangi 5 of N°163's 424 = 1.18 %) kept 581; N°166 (Sud-Ubangi 1 of N°165's 581 = 0.17 % + Nord-Ubangi
1.18 % = 1.35 %) kept 632; N°167 (Nord-Ubangi 1.18 %) kept 611. `tools/sitrep_ingest.py` applies the rule
itself and reproduces every committed report from N°126 on, including N°147–149 (decided before the rule) and
N°163, byte for byte. The former `--suspects-empty-nd` flag is retired.

**Investigated-columns rule (standing rule from N°176, maintainer decision 11 Nov 2026; applied without a flag).**
`suspects_today` is the **validated** count: validated alive + validated deceased in Tableau 3's Total row, used
when it equals the narrative's validated figure (`… ont été validées comme cas suspects`; otherwise the single-cell
rule applies). Columns counting **investigated** or **uninvestigated** suspects (`Nombre de suspects investigués`,
`… non investigués`, the "Total suspects" column when it counts investigated suspects) feed no CSV field: a mismatch
in them is recorded in the run summary, never a stop. `tools/sitrep_ingest.py` first reads the table with every check;
only if that fails does it re-read the rows without the two checks on those columns (investigated ≤ validated; ten
columns: investigated + not investigated = validated). Every other row check (alive + dead = received; validated +
invalidated ≤ received) and the match against the Total row stay, and the province rows must then give exactly one
validated (alive, dead) pair. It logs `FLAG Tableau 3 investigated columns do not reconcile` with the rows, and the
number of alerts neither validated nor invalidated when the Total shows some. This is not a general accept flag:
nothing outside those two columns is relaxed. First cases:
- **N°176** (6 Nov): only 3 855 of 4 176 alerts were verified (`3 855 ont été vérifiées (92,3 %)`), so 321 are
  neither validated nor invalidated and the province rows no longer satisfy received = validated + invalidated; with
  the ten-column check they do not split. The "suspects non investigués" column sums to 262 while the narrative says
  "Sur les 506 cas suspects validés, 506 ont été investigués (100 %)". `suspects_today` 506 = 347 + 159 = narrative
  506. Its **Bas-Uélé** row (`111 3 114 8 3 108 0 11 0 11`) also classifies 119 alerts against 114 received, a check
  outside the investigated columns: accepted for N°176 only with `--accept-t3-row-anomaly` (maintainer decision,
  11 Nov 2026). With the flag, a row that is inconsistent beyond the investigated columns must read exactly one way,
  the column sums including it must equal a reading of the Total row, and the validated pair must be unique and equal
  the narrative.
- **N°177** (7 Nov): Tableau 3 is back to **nine columns** (the "non investigués" column is gone; accepted), and a
  bare `Total` header line ("Total alertes") sits above the first province row, so the parser starts the province rows
  at the first province name. Its suspects column prints 461 (Ituri 179), which is the narrative's "461 cas suspects
  investigués"; validated suspects are 294 + 163 = 457 (Ituri 106 + 69 = 175) = the narrative's 457. `suspects_today`
  457, no flag. Its `A ventiler` row prints cases `0` (not `NA`) from N°177 on; stored as printed.

**Tableau 3 province names wrap around their number line (N°180).** Four rows print the name in two halves on
the lines above and below the numbers: `Haut-` / `81 4 85 19 4 62 0 23 9` / `Uélé`, `Nord-` / `2 085 65 …` / `Kivu`,
`Nord` / `36 0 36 …` / `Ubangi`, `Sud` / `30 0 30 …` / `Ubangi`. Join the three lines into one row (a hyphenated first
half joins directly, otherwise with a space), only when the two halves form a Tableau 3 province name, and before
finding the first province row (the ND-share reader does the same). Formatting only: the same nine columns and header
as N°177–179. Read this way N°180 passes every Tableau 3 check without the investigated-columns fallback.
Two more forms of the wrap: **N°181** wraps a province's `ND` line (`Haut-` / `ND ND ND ND ND ND ND ND ND` /
`Uélé`), so the middle line may also be all `ND`/`NA` cells (without this the province was skipped instead of recorded
as ND); **N°183** puts the first half on the number line and the second half alone below (`Haut- 82 1 83 13 1 69 0
14 6` / `Uélé`). Both are joined under the same condition (the halves must form a Tableau 3 province name).
**N°203** prints each whole province name alone on its line with its numbers on the line above or below
(`Haut-Uélé` / `51 3 54 13 3 38 0 16 11`, `Bas Uélé` / `136 3 139 …`; N°204 the same). A line that is exactly a
Tableau 3 province name is joined with the number line (digits, `ND`, `NA`) beside it. The side is decided once per
table from the first lone name (numbers below it and not above: below for every row; above it and not below: above);
a lone name with no number line on that side is left alone, and the rows then fail the gates. In every form the name
is matched against the known province list only; the gates are unchanged (the province rows must still split into
the Total row and agree with the narrative, and every row with data must be a province the narrative lists as
transmitting), so a name joined to the wrong numbers still stops the run. The ND-share reader joins rows the same
way, and the column-count check accepts a lone name as the first province row.

**Tableau 3 columns are mapped from the header text, not by position (standing rule, maintainer decision 18 Dec
2026).** `t3_ncols()` in `tools/sitrep_ingest.py` names the columns from the header (the lines between `Tableau 3` and
the first province row) and the number of `Décédé(s)` sub-columns in it; `T3_COLS` lists the names:
- **classic, to N°206:** no `Report`, three `Décéd` sub-columns: Reçues V/D, Total, validées V/D, invalidées V/D,
  investigués, transférés (9 cells); with `non investigués` (N°169–176) 10 cells.
- **report, from N°207:** `Report`, `Reçues`, `Total alertes`, `validées`, `invalidées`, `investigu`, `transférés` in the
  header and five `Décéd` sub-columns: Report V/D, Reçues V/D, Total alertes V/D, validées V/D, invalidées V/D,
  investigués, transférés (12 cells; one extraction breaks a `Vivant`, so only the `Décéd` count is used).
- **anything else** fails `Tableau 3 header names a known column set (9, 10 or 12 cells)` and stops the run.

The **Report columns** are alerts carried over from earlier days. Like the investigated columns (N°176 rule) they feed
no CSV field: the strict reading requires Report + Reçues = Total alertes for alive and for deceased, and the
investigated-columns fallback drops that check too, so they are recorded and never stop a run. A twelve-cell row is
read downstream as the nine classic cells with the Total alertes columns in the alerts places (`[tot_v, tot_d, tot_v +
tot_d, val_v, val_d, inv_v, inv_d, investigués, transférés]`; the third is their sum, used only by the row checks).
The parser logs, for the Total row, Report V + D, Reçues V + D and Total alertes V + D against the narrative's
"N alertes ont été notifiées": in N°207 the narrative's 4 400 = Total alertes 4 262 (vivantes) + 138 (décédées) =
Report 324 + Reçues 4 076, so the "4 262 vs 4 400" difference is only the deceased column. N°208–213 match the same way.
`suspects_today` is the validated count (validées V + D in the Total row) when it equals the narrative's validated
figure; otherwise it is left empty (single-cell rule), with the standing limit of one single-cell disagreement per
report.

**Change commentary is not a printing of the day's rate (standing rule, maintainer decision 19 Dec 2026).** A
sentence that describes a change between two rates, "de X % à Y %" (N°208's "Défi majeur": "dont le taux a haussé de
81,6 % à 82,2 %"), is not a printing of the day's contact-tracing rate. The key-messages reader skips a match whose
"à Y %" directly follows "de X %"; the banner, the narrative sentence and Tableau 4's Total still have to agree. N°208:
contact tracing 81,6 % (banner = narrative = Tableau 4 30 215 / 24 647); `suspects_today` empty (Tableau 3 validated
482 + 172 = 654, narrative 566).

**Tableau 3 Total label split or on the numbers line (formatting only).** N°206 prints `Total Géné- 4 098 151 4 249
219 142 3 879 9 361 150` with `ral` alone on the next line; from N°207 `Total Général <numbers>` sits on one line.
`t3_total_above()` rewrites both as `Total <numbers>` (the hyphen-split form only when the next line is exactly `ral`).
No number is added, dropped or moved; the Total row must still be a unique split equal to the province rows.

**End of Tableau 3 mid-line (N°213).** The `Tableau 4. Situation du suivi des contacts` caption follows the alerts
narrative on the same line, so Tableau 3 also ends at a line containing `Tableau 4. Situation du suivi` (main reader and
ND-share reader). From N°214 no `Tableau 4` caption is extracted at all: the alerts narrative runs straight into Tableau 4's
column header, so Tableau 3 also ends at a line starting `Province Contacts sous suivi`. N°214's Tableau 3 header also
splits `transféré` / `s` across lines, so the header check looks for the stem `transfér`; and its narrative prints
`4 724alertes` (no space), which the alerts-count record reads. Formatting only; no gate changed.

**Restatement check (standing rule, maintainer decision 19 Dec 2026).** After every report, compare each zone with
the previous report's zone CSV and with its own Tableau 2 "situation du jour (24 h)" cells (new cases; total deaths).
**Stop** at a report where any zone goes down, the "A ventiler" row changes, or an **Ituri or Tshopo** zone's change
differs from its printed 24 h cells (the provinces under the harmonisation INSP announced from N°206), and report the
size of the change by province and zone and whether the next report keeps or reverses it. **Other small gaps** between
a zone's cumulative change and its printed day are accepted as printed and recorded (N°213: Wapinda, Nord-Ubangi,
6 / 1 → 7 / 2 with 24 h cells `0`; as Yakoma at N°167). Zone names that are also province names (`Tshopo`) and wrapped
names (`Makiso-` / `Kisangani`) are matched to their own zone row, not the subtotal.

**Transmission rule for Tableau 3 (standing rule, maintainer decision 1 Dec 2026; replaces the 16 Nov rule).** A
province the narrative leaves out of its list of provinces "ayant transmis leurs données" is **not reported** for
Tableau 3, whatever its row prints (zeros, short or blank): it is ND (`nd.sus`, excluded from the Total, and the
standing 5 % ND share rule decides whether `suspects_today` is kept). A Tableau 3 row reads as **0** only when the
narrative lists that province as having transmitted; a short all-zero row of a listed province is then accepted only
when the Total row equals the other rows in **every** column (N°193 `Nord Ubangi 0 0 0 0 0`). `t3_transmitted()` in
`tools/sitrep_ingest.py` reads the list in its forms: `(Bas-Uélé, Nord-Ubangi, … et Tshopo)` (N°168 on), `: Nord-Kivu,
Ituri, … et Tshopo.` (N°154–156), `Sud et Nord Ubangi` (= both, N°178–183) and `Bas- Uélé`; a name that is not a
province is a stop. The parser stops too on a zero row when the narrative only counts its provinces (no named list;
N°138, pinned in the regression test), and on a row **with data** for a province the list leaves out (a judgement
call, never decided here). The ND share reader applies the same rule to the earlier reports it reads (its look-back
uses each report's committed `suspects_today` and the province's own clean row; see the ND share rule). Logged as `FLAG Tableau 3 <province> …: not in the narrative's list of transmitting provinces
-> ND (transmission rule)`.

*History, the 16 Nov 2026 rule (superseded):* N°182 printed `Haut-Uélé 0 0 0` and N°184 `Nord Ubangi 0 0 0 0`, short
all-zero rows for provinces the narrative's list left out; they were read as 0, not ND, with no `†` marker, when the
Total row equalled the other rows in every column. It applied to N°182, 184–187, 189, 190 (Haut-Uélé, N°184
Nord-Ubangi), 193 (Nord-Ubangi, listed, so unchanged) and 198 (Nord-Kivu). Corrected on 1 Dec 2026 under the new rule:
`nd.sus` added to N°182, 184–187, 189, 190 and 198; shares Haut-Uélé 23 of N°180's 563 = 4.09 % (N°182), 16 of
N°184's 394 = 4.06 % (N°185–187), 23 of N°188's 527 = 4.36 % (N°189, 190), Nord-Ubangi 0 of N°183's 612 (N°184): all
kept; Nord-Kivu 282 of N°197's 529 = 53.31 % (N°198): `suspects_today` 263 → empty.

**Single-cell rule on Tableau 3's validated cells (maintainer decision, N°181, 16 Nov 2026).** When the province rows
(read under the investigated-columns rule) equal the Total row in every column except validated alive / deceased, the
rows and the Total disagree on the one CSV cell those columns feed: `suspects_today` is left empty, as for a
table-vs-narrative disagreement (N°138, N°162), and the disagreement counts toward the "at most one single-cell
disagreement" gate. Both readings must be unique and every other column must match; anything else is a stop. N°181: rows
365 + 159 = 524, Total row 365 + 160 = 525, narrative 525 (4 413 verified = 525 + 3 888).

**An inconsistent Total row (first seen in N°147).** The province rows were consistent, but the
Total row printed invalidated-alive as 1 452 against a province sum of 1 450 (its own cells add up
to 1 724 against 1 722 received), and the narrative repeated 1 452. The same opt-in flag accepts
this case **only** when the value that feeds the CSV (validated suspects, vivants + décédés) is
confirmed independently by all three of: every reading of the Total row, the sum of the province
rows, and the narrative. Disagreement in cells that feed no CSV field is tolerated; any
disagreement on the validated cells, or with the narrative, still stops the run (as N°138 showed,
the narrative can disagree with the table). N°147 (270) was accepted by maintainer decision on
12 Oct 2026. Report the closest Total-row reading against the province sum, so the reviewer sees
which column differs.

**Contact tracing.** Also cross-check `contact_tracing_pct` against the narrative. Both forms occur:
`soit une proportion de suivi de 82,0%` and `La proportion de suivi au décours du 27 septembre
2026 était de 75,9 %` (N°135, N°136); from N°151 `soit un taux de suivi de 77,6 %` (match
`(?:proportion|taux) de suivi`). The key-messages box restates the rate too (`Le taux de suivi des contacts
recule à 88,1 % (31 923/36 218)`, N°162; `progresse, passant de 79,7 % la veille à 84,8 %`, N°160): its two
columns interleave in the extracted text, so take the first `à nn,n %` within 160 characters after `suivi des
contacts`. Every printing must agree with the banner. The single-cell rule applies to this field too
(N°162: banner and §2.1.1 88,4 %, key messages 88,1 % -> empty). A province missing
from contact tracing is written in prose, not as `ND`: `Aucune donnée n'a été transmise par le
Sud-Ubangi` (N°151), `l'Ituri et le Sud-Ubangi n'ont pas transmis de données actualisées (ND)` (N°149).
Both count as ND for the dashboard's `nd.ct`. The same holds for alerts: `Le Sud-Kivu n'a pas
transmis ses données` (N°152, no Tableau 3 row) counts as ND for `nd.sus`. Only an explicit record
counts: a province merely missing from the narrative's list of provinces "ayant transmis leurs
données" is not marked (maintainer decision, 19 Oct 2026), unless it has a Tableau 3 row: then the transmission rule
above applies (1 Dec 2026). A province on its **first day as
affected** is expected to be missing from the transmission lists (Nord-Ubangi in N°155) and is
not marked either; the dashboard's `mm_cov_nd` mentions it instead.

**Contact tracing, Tableau 4 `ND` (N°176, N°177).** Tableau 4 (contacts by province) printing a province as
`ND ND ND` is an explicit record: the province goes in `nd.ct` (no `ctn`), as Sud-Ubangi in N°148/149. N°176 and
N°177 print `Sud-Ubangi ND ND ND`; their narratives only count ("cinq provinces ayant rapporté des contacts à
suivre"), so the named-list rule below does not apply and no other province is marked. A `0 0 NA` row (no
contacts under follow-up) is not ND. N°179's Tableau 4 appears to swap the Nord-Ubangi and Bas-Uélé labels against
N°178 (`Nord Ubangi 267 263 98,5%`, `Bas Uélé 0 0 NA`); it feeds no field and was not acted on.

**Tableau 3 ends at "Figure 1" or "Tableau 4" (N°187).** Up to N°186 the figures followed Tableau 3, so the table ended at
`Figure 1`. From N°187 the figures sit above Tableau 3, which runs straight into the alerts paragraph ("En date du 17 novembre
2026, 4 258 alertes …") and then Tableau 4. The parser (and the ND-share reader of earlier reports) ends Tableau 3 at the
first `Figure 1` or `Tableau 4` after it, and reads the Total block as number lines plus the `Total` / `Général` words only,
stopping at the first other text (so the paragraph's figures never join the Total row). Formatting only; same nine columns.

**Contact-tracing sentence reworded (N°187).** The narrative sentence moved below Tableau 4 and now reads "Le taux de suivi
des contacts s’établit à 82,6 % dans les cinq provinces …" instead of "… soit un taux de suivi de 85,1 % …". The parser reads
both forms; the gate is unchanged (banner = narrative = key messages). N°187 82,6 % and N°188 79,2 % also equal their Tableau 4
Totals (27 278 / 33 019, 25 756 / 32 524).

**No contact-tracing sentence at all (maintainer decision, N°186, 18 Nov 2026).** When the narrative has no
contact-tracing sentence (no `proportion/taux de suivi de|au décours …` anywhere and no key-messages restatement), the
banner's `contact_tracing_pct` is kept and logged as `not cross-checked: no narrative sentence`. A sentence that is
present but unreadable or different still goes to the gate / single-cell rule. N°186: banner 81,6 % (= its Tableau 4
Total, 29 015 / 35 570); Tableau 4's `Sud Ubangi ND ND NA` still marks `nd.ct` (maintainer decision).

**Contact tracing: a named list counts as explicit (maintainer decision, 21 Oct 2026).** When the
contact-tracing narrative *names* the provinces that transmitted, and that list is complete (its
per-province contacts add up to the narrative's own totals), the affected provinces not on it go in
`nd.ct`, with `ctn` set to the number of provinces in INSP's list (the dashboard words the note from it: "Contact tracing on 17 Oct covers the six provinces INSP lists as transmitting; Sud-Kivu and Nord-Ubangi are not among them"). N°156 names six (Sud-Ubangi, Bas-Uélé, Haut-Uélé, Tshopo, Nord-Kivu, Ituri; 35 162 contacts
and 28 144 seen, exactly the totals), so Sud-Kivu and Nord-Ubangi are marked. A narrative that only
*counts* (`sept provinces ayant transmis`, N°157), or names fewer provinces than its count (N°158
names six of "sept"; Ituri is left out of the breakdown though its contacts are in the total), is
not a list: leave `nd.ct` empty. N°157's "(Tableau 4)" points at the PoE/PoC table, not at contact
tracing.

Layout drift seen in N°116–131: the zone count on page 1 can share a line with the narrative column
(`62 Zones de santé des décès du jour à 35.`), so match it at line start. **From N°200 the sidebar labels
are split across lines**, with lines of the narrative column between them (`8 Provinces` / `et le Haut-Uélé (2 cas)…` /
`touchées`; `69 Zones de` / `Depuis le début…` / `santé touchées`). **From N°202 the label also shares its line with
narrative text** (`69 Zones de au test de contrôle à la MVE.` / `santé touchées`). Every page-1 figure read through its
label goes through `p1_count(lines, label)` in `tools/sitrep_ingest.py`, on **page 1 only**: it finds a number followed
by the label's first word anywhere on a line (not after a digit, comma or point), then looks for the remaining label
words, in order, among the words after it on that line and on the next four lines (other words are skipped as the
narrative column), and takes the number attached to the label. It reads the one-line form (`8 Provinces touchées`) and
the N°116–131 form (`62 Zones de santé des décès du jour à 35.`) the same way; a lower-case narrative mention
(`69 zones de santé sur 178`) does not match the capitalised label. The
provinces and zones are the only page-1 figures read through their labels; the six banner figures are read by glyph
position under their label row, so a split label does not affect them. Gates unchanged: the page-1 province and zone
counts must still equal Tableau 1 and Tableau 2. The contact-tracing
figure is garbled more than one way (`78 (D , u 3 Jou r % )`, `8 ( 9 Du , J 3 ou % r)`): take all
digits after the recovered figure and put the decimal point before the last one.

## Step 7 — Parse the zone table

Section *"Cas et décès confirmés par province et zone de santé"* (pages 2–3). Each province has a
bold subtotal row followed by its zones in alphabetical order. Per zone line, take the first three
numeric fields only: `Cas (n)`, `Décès (n)`, `Létalité`. Ignore the four 24 h columns — they are
not in the output schema, and their column alignment shifts between reports.

Line-parsing rules:

- **Start at the first `Ituri <digit>` line after `Tableau 2`; never match the column-header text.** The
  header extracts differently from report to report: N°164–166 garble it (`Zone de santé Cas (n) Décès (n)
  Létalité Nouv. Ca s communautaires …`) and N°167 splits `Zone de` / `santé` over two lines, so a parser
  that looks for a fixed header line, or reads the header's words as a zone name, trips on all four. The
  same holds for Tableau 3 (start at its first province row).
- Zone names wrap across lines (`Boma\nMangbetu`, `Makiso-\nKisangani`). Join a line that has no
  numbers with the following line before parsing.
- **A wrapped name can straddle its own numbers line**, and its second half then lands just before
  the next zone's row (N°117–123, N°140):

  ```
  Boma
  41 17 41,5% 2 0 0 0      <- Boma Mangbetu's figures
  Mangbetu                 <- second half of the name above
  Dungu 1 1 100,0% 0       <- the next zone's row
  ```

  Joining "a line with no numbers to the following line" pairs `Boma` with the numbers, then
  prefixes `Mangbetu` to the next row. The result is zones `Boma` and `Mangbetu Dungu` (N°140) or
  `Mangbetu Gombari` (N°117–123). **Every sum still balances, so gates 1–3 do not catch it.** Rule:
  when a numbers-free fragment follows a zone row whose name is not a known zone, and
  `<that name> <fragment>` is a known zone, append the fragment to that row instead of the next
  one. The N°116–130 backfill missed this. N°117–123 were committed as `Boma` / `Mangbetu
  Gombari` and corrected on 6 Oct 2026, after a re-parse showed the figures were on the right
  rows and only the names were wrong.
- "Known zones" means the zone names in the **most recent earlier report's** zones CSV (in `data/`,
  or written earlier in the same run). Never use the union of all files: a bad name in any one
  file would then count as "known".
- The `A ventiler` row has also been printed with `AN` for `NA` (`A ventiler AN 493 NA 0`, N°140)
  and with `NA!` for the CFR cell (`A ventiler NA 493 NA! 0`, N°148). From N°191 the cell is the spreadsheet's
  `#DIV/0!` (`A ventiler 0 493 #DIV/0! 0`; cases `0` from N°177, so the CFR divides by zero): read it as `NA`, on
  the A ventiler row only (cases `NA` or `0`). Normalise them in that row only; a `#DIV/0!` anywhere else stays a
  leftover and fails the gate.
  Unnormalised, the row is dropped, the 493 deaths go missing and Ituri's zone sum fails.
- A `Létalité` cell occasionally wraps onto the next line (seen in N°100 for `Gethy`). If a zone
  line yields fewer than three numbers, pull the remainder from the next line.
- Ituri has an `A ventiler` row: deaths recorded in CTEs but **not yet assigned to a zone**
  (250 in N°101). Keep it as its own row so deaths reconcile — `confirmed_cases`,
  `population_2024`, `zone_cfr_pct` and `cases_per_100k` are all empty for it.
- The row is also printed `A ventiler *`, `A ventiler*` or `À ventiler*`. Normalise all of them
  to `A ventiler`, or the row fails to match and its text runs into the next row.
- `Létalité` can have two decimals (`100,00%`, from N°119), and is occasionally not printed at all
  (Buta in N°116: `Buta 1 1 1 0`). Leave `zone_cfr_pct` empty when it is missing. Never compute it.
- Province names in the PDF use accents (`Haut-Uélé`, `Bas Uélé`, `Sud Ubangi`). Normalise to the CSV forms
  `Haut-Uele`, `Bas-Uele`, `Nord-Kivu`, `Sud-Kivu`, `Ituri`, `Tshopo`, `Sud-Ubangi`, `Nord-Ubangi`.
  A new province must be added to the parser's province list for Tableaux 1, 2 and 3 (`Nord Ubangi`,
  N°155), or its Tableau 2 subtotal row is read as a zone and every province gate fails. From N°157
  Nord-Ubangi also has its own Tableau 3 row (`Nord Ubangi 6 1 7 6 1 0 0 7 4`).
- There is a health zone called `Tshopo` inside Tshopo province. Treat a province name as a subtotal
  only the first time it appears.
- Fail the run if any zone name contains a digit or `%`, or text is left over at the end of the table.
  That is the sign of a row that did not match and ran into its neighbour.
- Keep zone names exactly as the PDF spells them (`Gethy`, not the older `Gety`).

## Step 8 — Enrich and compute

- `zone_cfr_pct`: use the **printed** `Létalité`, comma → dot. Do not recompute it.
- `population_2024`: look up the zone in `data/zones_sitrep051.csv`, the repo's only denominator
  source (36 zones). Alias `Gethy` → `Gety`. **Leave empty for every zone not in that file** —
  21 of the 57 affected zones, chiefly in Haut-Uélé, Tshopo and Bas-Uélé.
- `cases_per_100k`: `round(confirmed_cases / population_2024 * 100000, 1)`; empty when the
  population is empty.

## Step 9 — Validate (hard gates)

Do not write any file until all of these pass:

1. Zone rows summed per province equal the province subtotal, for **cases and deaths**, in every
   province that Tableau 1 lists (count the `A ventiler` deaths toward Ituri). Validate against the
   provinces the PDF actually lists, never a fixed count: there were six from N°093 and seven from
   N°128 (Sud-Ubangi), and eight from N°155 (Nord-Ubangi; the national zone denominator moved from
   /167 to /178). Tableau 1 and Tableau 2 must list the same provinces, and their number must
   equal "*N* Provinces touchées" on page 1. From N°140 the numbers of Tableau 1's Total row are
   printed on the line **above** the word `Total` (`76 8 376 4 042 48,3%` then `Total 63/167 (37,7 %)`).
   Join a numbers-only line to the `Total n/m` line directly below it, and only that line. From
   N°151 the new-cases figure stays on the `Total` line (`9 144 4 410 48,2%` then
   `Total 79 65/167 (38,9%)`): accept `Total (\d+ )?n/m` and put that figure first when joining.
   From N°160 the **whole** Total row, zone cell included, is on the line above a bare `Total`
   (`71 9 765 4 727 48,4% 63/167 (37,7 %)` then `Total`), and N°163 splits the denominator
   (`66/17 8(37,1%)` for 66/178): join that line to `Total` and close the split before parsing.
   **Tableau 1 prints `n/m(p%)` with no space before the parenthesis** in some rows (`1/11(9,1%)` for
   Nord-Ubangi from N°161, `2/11(18,2%)` in N°167, `66/178(37,1%)` in N°166's Total): match `(\d+)/(\d+)`
   and never require a space before `(`, as for the N°153 suspects narrative (`612(15,3 %)`).
   **Table spacing is normalised in every table the parser reads (from N°197):** N°197's Tableau 1 prints
   `Haut-Uélé 3 576 244 42,4 % 8/13 (61,5 %)`, a space before `%`, so the province regex missed the row and four
   gates failed (province lists, Haut-Uélé's Tableau 1 check and zones, the national zone count). INSP keeps varying
   this spacing, so `table_norm()` in `tools/sitrep_ingest.py` now rewrites every line from `Tableau 1` to the end of
   Tableau 3 (and each earlier report's Tableau 3 read for the ND share rule) before any table regex runs: no space
   before `%`, none just inside `(` and `)`, one space outside them, and none around the `/` of a zone count
   (`42,4 %` → `42,4%`, `( 61,5 % )` → `(61,5%)`, `8/13(61,5%)` → `8/13 (61,5%)`, `8 / 13` → `8/13`).
   `tools/sitrep_build.py`'s own Tableau 1 reader applies the same function. Spacing only: no digit is added,
   dropped or moved, and every sum and reconciliation gate is unchanged. Tableau 4 is not parsed (contact tracing
   comes from the banner, the narrative and the key messages), and the narrative keeps its own `\s*%` regexes.
   **A footnote marker can follow a province's deaths in Tableau 1 (N°169):** `Ituri 34 7380 3 769 * 51,1% 28/36
   (77,8 %)`. Allow an optional `*` before the CFR, read the row as printed, and flag the marker; the footnote itself
   is printed under Tableau 2 (`* Un exercice d'harmonisation des données non ventilées a été réalisé le 29 octobre
   2026…`). N°170 still prints that footnote under Tableau 2 (as "non invantilées") with no marker in Tableau 1.
   **A footnote marker can also follow a zone's deaths in Tableau 2 (N°185):** `Lubunga 1 2** 200,0% 0 0 2 2`, with
   `**En cours d’harmonisation` printed under Tableau 2 (after its Total row, next to the `*` footnote of the A ventiler
   row). Read the row as printed with the marker removed, keep the marker against the zone, and read every `*`-led line
   under Tableau 2 as a footnote; a gate requires each zone marker's footnote to be printed. The `A ventiler` row's own
   leading `*` is unchanged.
   **More deaths than cases in a zone (standing rule, maintainer decision 18 Nov 2026).** A zone row may print more
   deaths than cases only when INSP footnotes that zone as "en cours d'harmonisation", and only while the footnote is
   printed; the parser gates every other zone at deaths ≤ cases. Every other gate still applies: the zone rows must sum to
   the province subtotal, Tableau 1 and the banner. Figures are stored exactly as printed (N°185 Lubunga 1 / 2, printed
   CFR 200,0 %). On the dashboard the zone gets a note (`CFG.zoneNotes`, EN/FR, set for the live release only) and no
   fatality rate is shown for any zone whose deaths exceed its cases.
   **From N°176 the zone cell sits alone on the line above `Total <numbers>`:** N°176 prints `67/178 (37,6%)`,
   then `Total 10879 5302 48,7%`, then the new-cases figure `76` on a bare line below; N°177 prints `67/178 (37,6 %)`
   then `Total 41 10 920 5 323 48,7%` (new cases on the line). Join the zone-cell line, the `Total` line and (only
   when the zone cell is above) a bare-number line directly below into one row, new cases first. Formatting only:
   the same five columns. A gate added with this layout checks that a printed Total new-cases figure equals the
   sum of the provinces' Tableau 2 new cases (N°176: 76; N°177: 41); it passes on every committed report.
2. All provinces summed equal the `Total` row, and that total equals the page-1 banner cumulative
   cases and deaths.
3. Zone row count (excluding `A ventiler`) equals the "*N* Zones de santé touchées" figure on page 1
   and the sum of the per-province `Zones de santé touchées` column.
   **One-off, N°160–162 only (maintainer decision, Eric, 26 Oct 2026; not a parser flag, not a default):**
   Tableau 1's zone column was misprinted. Nord-Kivu printed 16/34 in N°160 and N°161 (Tableau 2 lists 17;
   N°160's narrative says 17/34; N°159 printed 17), Bas-Uélé 3/11 in N°162 (Tableau 2 lists Buta, Viadana,
   Dakwa and Ganga; N°163 prints 4/11), and the Total row printed a stale `63/167 (37,7 %)` in all three
   (page 1: 66 sur 178). Gate 3 was passed on page-1 banner (66) = Tableau 2 zone rows; the Total line's
   cases, deaths and CFR still passed gates 1, 2 and 4, and no Tableau 1 zone figure went into any file.
   Any future misprint is a stop for a person to decide again.
4. `round(confirmed_deaths / confirmed_cases * 100, 1)` equals the printed national CFR ±0.1.
5. `report_date` < `publication_date`, and both are within 14 days of today.
6. `sitrep_number` from the title equals the one in the PDF header.
7. Every non-empty numeric cell parses as a number; no cell contains a stray `%`, `,` or space.
8. **Every zone name is known or announced** (from N°140). Each zone in Tableau 2 must appear in the
   most recent earlier report's zones CSV, or be announced as new in this report
   (`Nouvelle zone de santé touchée : Alimbongo (Nord-Kivu)`, N°141; `Avec l'ajout de la zone de
   santé de Dakwa au Bas Uélé, 65 zones de santé …`, N°147, in the page-1 narrative; `une nouvelle
   province a été touchée, notamment celle Nord Ubangi à travers la zone de santé de (ZS de Wapinda)`
   and `qui devient la huitième province touchée par l'épidémie avec la ZS de Wapinda`, N°155; `Une
   nouvelle zone de santé (Kibirizi, Nord-Kivu) a été touchée`, N°192, zone and province in brackets,
   read only in that form). Match
   those sentences only: a bare `(ZS de X)` also appears in ordinary narrative (`(ZS de Likati, Dakwa
   et Ganga)`, N°153) and would let unrelated names through. Older reports announce new
   zones in other words ("une nouvelle province a été touchée … à travers la zone de santé de
   Bulu", N°119), so an unmatched announcement is a stop for a person to check, never a reason to
   add the name automatically. This is the only gate that catches the wrapped-name error above.
   Report every newly announced zone, since a zone without geometry stays off the map.
   **Unannounced new zone, N°167 (maintainer decision, 30 Oct 2026; not a default):** Yakoma (Nord-Ubangi,
   3 cases / 0 deaths) is in Tableau 2 although the narrative says "Aucune nouvelle zone de santé n'a été
   touchée au cours des dernières 24 heures". It was accepted because it is in no Tableau 2 of N°164–166 and
   gates 1–4 pass on 67 zones: page 1 "67 Zones de santé touchées sur 178", 67 Tableau 2 rows, Tableau 1
   Nord-Ubangi 2/11 and Total 67/178, Nord-Ubangi subtotal 6 / 1. Its 3 cases are not in any day's new
   cases: N°167's cumulative rises by 81 (10 193 → 10 274) while it reports 78 new (Nord-Ubangi 0). The
   next unannounced zone is again a stop for a person.
   **Watsa, N°181 (maintainer decision, 16 Nov 2026; not a default):** Haut-Uélé, `Watsa 2 2 100,0% 2 2 0 2`. N°181
   says only "Une nouvelle zone de santé a été touchée au cours des dernières 24 heures" without naming it. It is in no
   earlier Tableau 2 (N°150's held PDF included), and gates 1–4 pass on 68 zones: page 1 "68 zones de santé sur 178",
   68 Tableau 2 rows, Tableau 1 Haut-Uélé 8/13 and Total 68/178, Haut-Uélé subtotal 504 / 218; its 2 cases are in the
   day's new cases (+83 = 83). N°181's CSVs were written from the parser's output with only this gate failing (as
   N°167). Mapped with `tools/v1_zone.py CD5309ZS02 --write` (v1 population 168 381, centroid 2.72203, 29.72089 inside
   the polygon, no overlap; borders Damas, Dungu, Gombari); no `D.trends` series, no Flowminder rows.

Report the reconciliation table (computed vs printed, per province) in the run summary even when
everything passes — it is the evidence that the extraction is correct.

### The single-cell rule (from N°138)

Some fields are printed twice in the PDF, once in a table or the banner and once in the narrative:
`suspects_today` (alerts table vs narrative) and `contact_tracing_pct` (banner vs narrative). Each
of these feeds exactly one CSV cell. When the two printings disagree on **one** such field and
**every other gate passes**:

- leave that cell **empty**, and write and ingest the report;
- say in the run report, the commit message and the PR description what each printing gave and
  why the cell is empty;
- list the report under *Open items* below, and re-check insp.cd for a corrected upload on later
  runs. If one appears, re-ingest the report and fill the cell.

The empty cell means the source disagrees with itself. It does not mean the value is zero, and
it must not be filled with either figure.

The stop rule still applies in full to any disagreement that touches **cases, deaths, zone
counts or the national totals** (gates 1–4), to a field that can't be parsed on one side, and to
disagreements on more than one such field in the same report. Hold the report in those cases.

Precedent: in N°138 the alerts table gives 277 + 70 = **347** validated suspects, and the table is
internally consistent (347 + 1624 invalidated = 1971 verified; all 347 investigated). The
narrative says **"Les 334 (16,9 %)"**, and 334 is the figure that matches 16.9 % of 1971.
`suspects_today` is empty in `summary_sitrep138_2026-09-30.csv`. Under the earlier stop rule this
report would have been held; the maintainer chose to ingest it.

## Step 10 — Write the CSVs

Write both files to `data/` with the step-0 names. UTF-8, `\n` line endings, no BOM,
header row exactly as specified. Sort the zones CSV by `confirmed_cases` descending, then zone
name ascending, with `A ventiler` last.

If a file with that name already exists, compare: identical → no-op; different → the sitrep was
re-published (INSP does re-upload corrected PDFs). Overwrite, and say so, noting which figures moved.
A corrected upload that resolves a single-cell disagreement is the usual case. Re-ingest, fill
the cell, and remove the report from *Open items*.

## Step 11 — Report

State: sitrep number, report and publication dates, status and the filename it came from, row
counts, the province reconciliation, how many zones lack a population denominator, and the two
output paths. Flag anything the PDF said but the schema cannot hold (e.g. N°100 carried a footnote
that one case was added by data reconciliation and is excluded from the day's new confirmations).
Also list every cell left empty under the single-cell rule, every row anomaly accepted by
maintainer decision, and the result of re-checking the reports under *Open items*.

## Not in scope

Ingestion stops at the CSVs. It does **not** touch `config.drc-bvd-2026.js`, `index.html` or the
map — updating the dashboard is a separate, explicitly requested step (`tools/sitrep_build.py append`, plus
hand edits to the release labels and Methods prose it lists; map a new zone first with `tools/v1_zone.py`), and per `CLAUDE.md` the
embedded figures and `data/` must then be changed together. When that step runs, the dashboard's
national and province figures must equal this PDF exactly (banner and Tableau 1). List every
discrepancy and its fix before changing anything, and never redistribute `A ventiler` deaths into zones.

## Open items

Re-check these on every run (see step 1):

| Report | Issue | Action when a corrected upload appears |
|---|---|---|
| N°154 (15 Oct 2026) | Under the transmission rule (1 Dec 2026) the parser stops: the alerts narrative names five transmitting provinces (Nord-Kivu, Ituri, Bas-Uélé, Haut-Uélé, Tshopo) but Tableau 3's Sud-Ubangi row has data (`98 0 98 1 0 97 0 1 0`), and the narrative's 3 779 alerts include it (184 + 247 + 1 523 + 1 586 + 98 + 141). CSVs unchanged (suspects 545 = Tableau 3 = narrative); no `nd.sus` added. Pinned in the regression test. | Maintainer to decide whether a data row for an unlisted province counts (as here, where the narrative's own total includes it) or is ND. |
| N°138 (29 Sept 2026) | `suspects_today` left empty: the alerts table gives 347, the narrative 334. Checked 1, 6, 8, 12, 14, 19, 21, 26 and 30 Oct 2026: post unmodified, PDF byte-identical, no `-1.pdf` or `-2.pdf`. Under the transmission rule (1 Dec 2026) its full-width `Haut-Uélé 0 0 0 0 0 0 0 0 0` row stops the parser: the narrative only counts its provinces, so the row is neither 0 nor ND by rule. CSVs unchanged (suspects already empty); no `nd.sus` added. Pinned in the regression test. Maintainer to decide whether Haut-Uélé is ND for N°138. | Re-ingest N°138, fill `suspects_today`, remove this row. |
| N°164 (25 Oct 2026) | `patients_in_isolation` left empty: the page-1 banner prints no isolation figure (no glyph under `ISOLEMENT/CTE`). Not filled from the narrative or anywhere else (maintainer decision, 30 Oct 2026). | Re-ingest N°164 if a corrected upload prints it, fill the cell, remove this row. |
| N°166 (27 Oct 2026) | `patients_in_isolation` left empty: the banner prints `9 36`, and the narrative never prints 936 (its per-province hospitalised figures, Ituri 359 + Nord-Kivu 523 + Tshopo 22 + Haut-Uélé 32, add to 936, but a sum is not a printing; maintainer decision, 30 Oct 2026). | Re-ingest N°166 if a corrected upload prints a well-formed figure, fill the cell, remove this row. |
| N°162 (23 Oct 2026) | `contact_tracing_pct` left empty (single-cell rule): the banner and §2.1.1 print 88,4 % (32 023/36 218 seen), the Messages Clés box prints 88,1 % (31 923/36 218). N°163 cites 88,4 % for the day before. Post 25768, file `SITREP_MVEBDB_163_23_10_2026.pdf` (filename number wrong, see step 3). Checked 30 Oct 2026: post and media unmodified, PDF byte-identical, no `-1.pdf`. | Re-ingest N°162, fill `contact_tracing_pct`, remove this row. |
| N°142 (≈3 Oct 2026) | Not published. Checked 6, 8, 12, 14, 19, 21, 26 and 30 Oct 2026: not in category `308` or `219`, no search hit in any category, no PDF uploaded 2–12 Oct other than N°139–149 and weekly tables, likely filenames (`_142_02/03_10_2026.pdf`, `-1`) 404. | If it appears, ingest it and remove this row; until then it is a gap, never interpolated. |
| N°150 (11 Oct 2026) | **Held, nothing written** (maintainer decision, 14 Oct 2026). Cases disagree: the page-1 banner (9 065) and Tableau 1's Haut-Uélé row (`4 382 162 42,6%`) are one below Tableau 2's Total (9 066), its Haut-Uélé subtotal (383), the zone rows and the narrative (`la RDC cumule 9066`). No single zone carries it: every Haut-Uélé zone's cumulative change equals its own new-case column (Pawa +2, Rungu +1, Wamba +1; 379 + 4 = 383). Tableau 1's row contradicts itself (379 + 4 new ≠ 382; its CFR 42,6% is 162/380). Deaths (4 381) agree everywhere. Checked 19, 21, 26 and 30 Oct 2026: post and media unmodified (14 Oct), PDF byte-identical through 26 Oct, no `-1.pdf` or `-2.pdf`. When ingested, `report_date` is 2026-10-11 (step 3 exception). The dashboard carries a break row for it. | Re-check for a corrected upload (`modified`, PDF bytes, `-1.pdf`); ingest only when the banner and Tableau 1 agree with Tableau 2, then replace the break row and remove this row. |
| Earlier reports, `nd.ct` (found 21 Oct 2026) | Under the named-list rule (step 6), earlier sitreps whose contact-tracing narrative names a complete list of transmitting provinces without Sud-Kivu (or another affected province) could carry `nd.ct` for the missing ones. Not backfilled in the N°156–158 PR. | A separate pass: re-read each committed report's contact-tracing paragraph, check the named list is complete (its per-province contacts sum to the totals), add `nd.ct` with `ctn`, and mirror it in `data/not_reported_provinces.csv`. |
| N°115 (6 Sept 2026) | Published under category `219` only (post 25533, `SitRep_MVEBDB_115_06_09_2026.pdf`); found 12 Oct 2026. Not yet ingested: the dashboard still has a break row there. Its parse needs known zones from `zones_sitrep114.csv`, which has no date suffix. | Ingest it as a follow-up, replace the break row, remove this row. |
| N°169 (30 Oct 2026) | **In `data/` as printed, left out of the dashboard series** (maintainer decision, 2 Nov 2026; option B, like N°150): no row in `D.nat2`, `D.national` or `data/national_timeseries.csv`, one break row in the per-zone series between N°168 and N°170, Methods `mm_cov_held169`; the regression test treats it as an expected dashboard exclusion. N°169 applied an Ituri data-harmonisation exercise (29 Oct; cases moved between zones, the 493 "A ventiler" deaths assigned to named zones): Ituri 3 769 deaths (= 3 436 at N°168 + 314 harmonised + 19 that day; the narrative's "passe de 3436 à 3750" is the harmonised total before that day's 19), national 5 372 / CFR 51.6%. N°170 returned to the earlier basis without explanation (A ventiler 493 again; Ituri 3 483 = 3 436 + 19 + 28; national 5 103 = 5 026 + 32 + 45; every Ituri zone = its N°168 figure plus the two days' increments) and still prints the harmonisation footnote. | Re-check every new report's basis (A ventiler row, Ituri deaths against the previous report plus the day's deaths). **If INSP re-applies the harmonisation**, the series needs a restatement break at that point (like N°069), and N°169's place in it is reconsidered: a maintainer decision, never applied by an unattended run. |
| N°172 (≈2 Nov 2026) | **Not published as of 8 Dec 2026** (re-checked 7, 9, 11, 12, 16, 18, 20, 22, 23, 25, 26, 27, 28 and 30 Nov, 1 Dec (twice), 3 Dec and 8 Dec: categories 219/307/308, post and media search, likely filenames incl. `SitRep_MVE_RDC_N172_02-11-2026_vf.pdf`) (maintainer decision, 5 Nov 2026: treated like N°142 for now). Checked 5 Nov 2026: not in category `308`, `219` or `307` (308/219 go N°171 → N°173), no post or media search hit for `172`, `N_172` or `SitRep_MVE_RDC_N_172`, no PDF uploaded since 1 Nov other than N°170, 171 and 173, likely filenames (`SitRep_MVE_RDC_N_172_02-11-2026.pdf`, `final_draft_…`) 404. No row in `D.nat2`, `D.national` or `data/national_timeseries.csv`; one break row in the per-zone series between N°171 and N°173 (`tools/sitrep_build.py append 173 --break-before 173`). Its figures are never filled in or derived from N°171 and N°173 (N°173's narrative quotes the previous day's contact tracing, 84,4 %; not used), and no one-day change is shown across the gap. | **Re-check on every run.** If it appears, ingest it with `tools/sitrep_ingest.py --title-number 172`, add its row between N°171 and N°173, replace the break row with its per-zone reading, mirror its `nd` in `data/not_reported_provinces.csv`, and remove this row. |
| N°175 (5 Nov 2026) | `suspects_today` left empty (single-cell rule): Tableau 3 gives 559 (390 + 169), the narrative regex read `4` (a page number sits between `(14,4 %)` and `ont été validées`, as N°150's layout); the narrative itself says 559. Needs a person to decide whether it is a parser miss; not patched in an unattended run. | Re-ingest N°175 after a maintainer fix or corrected upload and fill the cell. |
| N°176 (6 Nov 2026) | **Ingested with `--accept-t3-row-anomaly`** (maintainer decision, 11 Nov 2026): Bas-Uélé's Tableau 3 row classifies 119 alerts against 114 received; `suspects_today` 506 (347 + 159 = narrative). 321 of 4 176 alerts not yet verified; the "suspects non investigués" column (262) contradicts the narrative's 100 % investigated (investigated-columns rule). | If a corrected upload appears, re-ingest it without the flag and compare. |
| N°177 (7 Nov 2026) | Ingested under the investigated-columns rule: suspects column 461 (the narrative's "461 cas suspects investigués") against 457 validated; `suspects_today` 457. The highlights keep an editor's note ("423 (À l'équipe : Q2) nouveaux échantillons") in a file named `…_final_corrige.pdf`; no stored field. | If a corrected upload appears, re-ingest and compare. |
| N°193 (23 Nov 2026) | `patients_in_isolation` is 1161 as printed on the banner (`1161`), down from 2124 in N°192 (−963 in a day); the narrative gives per-province hospitalised figures only (Nord-Kivu 579, Ituri 347, …), no national total to cross-check. Stored as printed, as N°179's 651. | If a corrected upload appears, re-ingest and compare. N°194 (24 Nov) prints 1092 on its banner, N°195 (25 Nov) 1248, N°196 (26 Nov) 1183. |
| N°179 (9 Nov 2026) | `patients_in_isolation` is 651 as printed on the banner, down from 966 in N°178 (−315 in a day); no narrative total to cross-check. Stored as printed. N°180 prints 981 again. | If a corrected upload appears, re-ingest and compare. |
| N°181 (11 Nov 2026) | **Ingested** (maintainer decisions, 16 Nov 2026): Watsa accepted and mapped (new-zone note above). `suspects_today` **empty** under the single-cell rule: Tableau 3's province rows give validated 365 + 159 = **524**, its Total row 365 + 160 = **525** and the narrative 525; every other column agrees. Sud-Ubangi `12 0 12 0 0 11 0 1 0` (0 validated, 1 investigated) is an investigated-column mismatch only. Haut-Uélé ND (wrapped `ND` line; ND share 4.09 %). Banner isolation 1 676 (981 in N°180). | If a corrected upload appears, re-ingest and compare; fill `suspects_today` only if rows and Total agree. |
| N°182 (12 Nov 2026) | Ingested. Haut-Uélé's short `0 0 0` Tableau 3 row read as 0 (standing rule above; Total = Σ other rows in every column); suspects 349. | — |
| N°183 (13 Nov 2026) | Ingested (N°183 wrap layout); suspects 612. | — |
| N°184 (14 Nov 2026) | Ingested. Nord-Ubangi's short `0 0 0 0` Tableau 3 row read as 0 (standing rule); suspects 394. | — |
| N°185 (15 Nov 2026) | Ingested. Lubunga (Tshopo) prints `1 2** 200,0% 0 0 2 2` with the footnote "**En cours d’harmonisation": 2 deaths for 1 case, accepted under the harmonisation rule and stored as printed; the 2 deaths are in the day's figures (Lubunga's 24 h cells `0 0 2 2`, narrative: "1 confirmé transféré de Lubunga décédé 5 minutes après son arrivée"). | Watch each release: the dashboard note goes with the footnote. |
| N°186 (16 Nov 2026) | **Ingested** (maintainer decisions, 18 Nov 2026). Contact tracing 81,6 % from the banner, not cross-checked: no narrative sentence (equal to Tableau 4's Total); `nd.ct` Sud-Ubangi (Tableau 4 ND). Lubunga prints `1 0 0,0% 0` without the footnote: a **correction** (as Adja at N°151). The 2 deaths moved to no other zone: every other zone's rise totals the day's 39 printed deaths, so Tshopo goes 35 → 33 and national deaths rise 37 (5 593 → 5 630). No negative daily figure is shown (the dashboard stores no daily deltas). The dashboard's Lubunga note is removed with the footnote. | If the footnote returns, restore the note. |
| N°187 (17 Nov 2026) / N°188 (18 Nov 2026) | Ingested (layouts above; no flag). N°187's Tableau 3 prints `Haut-Uélé 0 0 0 0` (read as 0); `nd.ct` Sud-Ubangi (Tableau 4 `ND ND NA`). N°188: no ND. N°187's isolation 1 743 equals N°186's, as printed. | — |
| N°189 (19 Nov 2026) / N°190 (20 Nov 2026) | Ingested unattended. Their Tableau 3 `Haut-Uélé 0 0 0 0` rows were read as 0 under the 16 Nov rule; corrected 1 Dec 2026 under the transmission rule: `nd.sus` Haut-Uélé (share 4.36 %, suspects 518 / 573 kept). N°190 `nd.ct` Sud-Ubangi. Isolation as printed (2 079, 2 036). | — |
| N°198 (28 Nov 2026) | Its Tableau 3 `Nord-Kivu 0 0 0 0` row was read as 0 under the 16 Nov rule (suspects 263, other provinces only). **Corrected 1 Dec 2026** (maintainer decision, transmission rule): Nord-Kivu is left out of the narrative's six transmitting provinces, so `nd.sus` Nord-Kivu; share 282 of N°197's 529 = 53.31 % ≥ 5 %, so `suspects_today` is empty. `nd.ct` Sud-Ubangi. | If a corrected upload appears, re-ingest and compare. |
| N°208 (8 Dec 2026) | **Ingested** (19 Dec 2026) under the change-commentary rule: contact tracing 81,6 %; `suspects_today` empty (Tableau 3 validated 654 vs narrative 566, single-cell rule). The narrative says 5 856 of 5 944 alerts were verified (98,5 %) while Tableau 3's validated + invalidated cells cover all 5 944. | If a corrected upload appears, re-ingest and compare. |
| N°213 (13 Dec 2026) | **Ingested** (19 Dec 2026). Wapinda (Nord-Ubangi) 6 / 1 → 7 / 2 with 24 h cells `0`: national +68 / +37 against the printed 67 / 36; accepted as printed (maintainer decision), as Yakoma at N°167. | — |
| N°214–216 (14–16 Dec 2026) | **Ingested.** Contact tracing 74,4 % three days running (N°214 21 460 / 28 842; N°215 23 713 / 31 873; N°216 23 009 / 30 910, each Tableau 4 Total and narrative), and isolation 1 135 on both N°215 and N°216 banners; each as printed. | — |
| N°203 (3 Dec 2026) / N°204 (4 Dec 2026) | **Ingested** (7 Dec 2026), no flag, after the Tableau 3 lone-name reader above (each province name on its own line above its numbers). Suspects 449 and 567 = Total row = narrative. N°203's banner prints the same small `(1197)` under its isolation cell (`1117`) as N°202; read as a stale label (N°204 has none). | — |
| N°202 (2 Dec 2026) | **Ingested** (7 Dec 2026), no flag. The banner prints a small `(1197)` under the isolation cell's `1194` (N°203 prints the same `(1197)` under its own `1117`; 1197 is N°200's banner isolation), read as a stale label; `patients_in_isolation` = 1194, the cell's figure, by glyph position. | If a corrected upload or INSP note says otherwise, re-ingest and compare. |
| N°200 (30 Nov 2026) / N°201 (1 Dec 2026) | **Ingested** (3 Dec 2026), after the maintainer's look-back decision (ND share rule above): N°200's Sud-Ubangi `0 0 0 0` is left out of the six transmitting provinces, so ND; share 2 of N°199's committed 342 = 0.58 %, suspects 557 kept. N°201 lists all seven. Page 1 read with the split-label reader. | — |
| N°199 (29 Nov 2026) | **Ingested with `--accept-t3-row-anomaly`** (maintainer decision, 1 Dec 2026, this report only). Tableau 3 prints `Ituri 1 506 1506 149 1 357 0 149 68`: two blank cells (deceased alerts and validated deceased, both 0 from the row's own sums); the printed cells fit one reading, and suspects 342 = Total row (290 + 52) = province rows (193 + 149) = narrative. Pinned in the regression test. Post 26278, `SitRep_N199_29-11-2026_corrige_VF.pdf`, single media upload. | If a corrected upload appears, re-ingest without the flag and compare. |
| N°063 (16 July 2026) | Uploaded as a media file with no post (`SitRep_MVE_RDC_N_63_16-07-2026_Final.pdf`); found 12 Oct 2026. `data/national_timeseries.csv` lists it as `missing` with a 404 filename. | Maintainer decision whether to ingest. Report only so far. |
