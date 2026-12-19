"""INSP SitRep ingest: one PDF in, two CSVs out (summary + zones), per .agents/skills/sitrep-ingest/SKILL.md.

    uv run --with pdfplumber --python 3.12 python -I tools/sitrep_ingest.py <pdf> <out_dir> [options]

Prints every gate (PASS / FAIL / FLAG) and the province reconciliation. Writes the CSVs to <out_dir> only with
--write and only when every hard gate passes. A failed gate writes nothing and exits 1: an unattended run stops and
reports; it never patches the parser or the figures.

Options
  --write                       write the CSVs (default: dry run)
  --title-number N              the post title's sitrep number (required: gate 6 compares it with the PDF header;
                                the filename's number is only read to flag a mismatch)
  --today YYYY-MM-DD            "today" for gate 5 (default: the real date; set it only to re-parse past reports)
  --pdf-cache DIR               where earlier reports' PDFs are kept for the ND share rule (default: <pdf dir>/prior)
  --accept-t3-row-anomaly       per-run maintainer decision for one approved report (skill, step 6). Off by default;
                                never pass it in a scripted, scheduled or looped run.
"""
import csv, datetime as dt, glob, io, itertools, os, re, sys, traceback
import pdfplumber

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


class Stop(Exception):
    """A gate that later gates depend on failed (its FAIL is already recorded): the run stops there."""


def table_norm(l):
    """Normalise spacing in a table line (N°197): '42,4 %' -> '42,4%', '( 61,5 % )' -> '(61,5%)', '8/13(61,5%)' ->
    '8/13 (61,5%)', '8 / 13' -> '8/13'. Spacing only: the digits and their order are unchanged."""
    l = re.sub(r'(\d)\s+%', r'\1%', l)                 # space(s) before '%'
    l = re.sub(r'\(\s+', '(', l); l = re.sub(r'\s+\)', ')', l)   # inside parentheses
    l = re.sub(r'(?<=\S)\(', ' (', l); l = re.sub(r'\)(?=[^\s.,;:])', ') ', l)   # one space around them
    l = re.sub(r'(\d)\s*/\s*(\d)', r'\1/\2', l)        # around the '/' of a zone count
    return re.sub(r'  +', ' ', l)


T3_PROV_KEYS = {'hautuele': 'Haut-Uele', 'basuele': 'Bas-Uele', 'ituri': 'Ituri', 'nordkivu': 'Nord-Kivu', 'sudkivu': 'Sud-Kivu',
                'sudubangi': 'Sud-Ubangi', 'nordubangi': 'Nord-Ubangi', 'tshopo': 'Tshopo'}


def t3_transmitted(flat):
    """The provinces the alerts narrative names as 'ayant transmis leurs données', as province codes; None when it
    names none (it only counts them, as up to N°167). Forms: '(Bas-Uélé, Nord-Ubangi, … et Tshopo)' (N°168+),
    ': Nord-Kivu, Ituri, … et Tshopo.' (N°154-156), 'Sud et Nord Ubangi' (N°178-183), 'Bas- Uélé' (N°169, 198).
    Raises ValueError on a name that is not a province, so an unreadable list is a stop, never a guess."""
    m = re.search(r"ayant transmis (?:leurs|ses) données\s*\(([^)]*)\)", flat) or \
        re.search(r"ayant transmis (?:leurs|ses) données\s*:\s*([^.;]*?)\s*[.;]", flat)
    if not m: return None
    txt = re.sub(r'\b(Sud|Nord)\s+et\s+(Sud|Nord)[ -]Ubangi\b', r'\1-Ubangi, \2-Ubangi', m.group(1))
    out = set()
    for part in re.split(r',|\bet\b', txt):
        k = re.sub(r'[^a-z]', '', part.lower().replace('é', 'e').replace('è', 'e'))
        if not k: continue
        if k not in T3_PROV_KEYS: raise ValueError(f'transmitting-provinces list: {part.strip()!r} is not a province ({m.group(1)!r})')
        out.add(T3_PROV_KEYS[k])
    return out


def p1_count(lines, label, window=4):
    """A page-1 sidebar figure 'N <label>' (e.g. '8 Provinces touchées', '69 Zones de santé'). INSP keeps moving these
    labels: split across lines with narrative lines between them (N°200: '8 Provinces' … 'touchées'), or sharing a
    line with the narrative column (N°202: '69 Zones de au test de contrôle à la MVE.' then 'santé touchées'). The
    number is the one immediately before the label's first word (anywhere on a line; the label is capitalised as the
    sidebar prints it, so the narrative's lower-case '69 zones de santé sur 178' does not match). The remaining label
    words must then follow in order, anywhere in the rest of that line and the next `window` lines, other text allowed
    in between. Returns the first such number on page 1, or None. The caller's gates (page-1 counts = Tableaux 1 and 2)
    still stop a misread."""
    words = label.split()
    first = re.compile(r'(?<![\w,.])(\d+)\s+' + re.escape(words[0]) + r'\b')
    for i, l in enumerate(lines):
        for m in first.finditer(l):
            rest = l[m.end():].split() + [w for l2 in lines[i + 1:i + 1 + window] for w in l2.split()]
            k, j = 1, 0
            while k < len(words) and j < len(rest):
                if rest[j] == words[k]: k += 1
                j += 1
            if k == len(words): return int(m.group(1))
    return None


def file_status(name):
    """provisional / final / unknown from the PDF file name (skill, step 3). A draft marker wins."""
    stem = os.path.splitext(os.path.basename(name))[0]
    if re.search(r'(?<![a-z])d[ar]a?ft', stem, re.I): return 'provisional'
    if re.search(r'(?<![a-z])(final|vf|fv|ok+)(?![a-z])', stem, re.I): return 'final'
    if re.search(r'sitrep', stem, re.I): return 'final'
    return 'unknown'


def filename_info(name):
    """{status, number, date} read from a PDF file name. number and date are None when the name has none; they are
    only ever compared with the PDF to flag a mismatch, never used as the sitrep's identity. Forms seen on insp.cd:
    SitRep_MVEBDB_101_23_08_2026, Draft_SitRep_MVE_RDC_N°055_08_07_2026, Daft-SitRep_MVE_RDC_N18_01_06_2026_JO_PA-Final-1,
    SitRep_MVE_RDC_N_64_17-07-2026_OKK, final_draft_SitRep_MVE_RDC_N_169_30-10-2026, SitRep_MVE_RDC_20260701_OK (date
    only), 100 / 97-1 (bare number), …_NA°046_…."""
    stem = os.path.splitext(os.path.basename(name))[0]
    number = date = None
    m = re.search(r'(?<!\d)0*(\d{1,3})[_-](\d{1,2})[_-](\d{1,2})[_-](\d{4})(?!\d)', stem)
    if m:
        number = int(m.group(1))
        try: date = dt.date(int(m.group(4)), int(m.group(3)), int(m.group(2)))
        except ValueError: date = None
    else:
        m = re.fullmatch(r'0*(\d{1,3})(?:-\d+)?', stem)                       # '100', '97-1'
        if m: number = int(m.group(1))
        m = re.search(r'(?<!\d)(20\d\d)(\d\d)(\d\d)(?!\d)', stem)              # 'SitRep_MVE_RDC_20260701_OK'
        if m:
            try: date = dt.date(int(m.group(1)), int(m.group(2)), int(m.group(3)))
            except ValueError: date = None
    return dict(status=file_status(name), number=number, date=date)


def ingest(pdf, outdir, write=False, title_no=None, today=None, pdf_cache=None, accept_t3_row_anomaly=False, log=print):
    """Parse one SitRep PDF. Returns {fails, outs (file name -> CSV text), written, sitrep, summary}. Never raises on
    the PDF's content: a value a later gate depends on that cannot be read is a FAIL at a named gate and stops the run
    (outs empty); any other parser error is also returned as a FAIL, with its line, rather than a traceback."""
    state = dict(fails=[], sitrep=None)
    try:
        return _ingest(pdf, outdir, write, title_no, today, pdf_cache, accept_t3_row_anomaly, log, state)
    except Stop:
        pass
    except Exception as e:                                   # never a traceback: a named FAIL, and the run stops
        where = traceback.extract_tb(e.__traceback__)[-1]
        msg = f'parser error (no gate covers it; fix the parser in an attended session): {type(e).__name__}: {e} at {os.path.basename(where.filename)}:{where.lineno}'
        log('FAIL ' + msg); state['fails'].append(msg)
    log(f"\n*** run stopped at a failed gate ({len(state['fails'])} failed) — nothing written")
    return dict(fails=state['fails'], outs={}, written=[], sitrep=state['sitrep'], summary=None)


def _ingest(pdf, outdir, write, title_no, today, pdf_cache, accept_t3_row_anomaly, log, state):
    TODAY = today or dt.date.today()
    fails = state['fails']
    def gate(ok, msg):
        log(('PASS ' if ok else 'FAIL ') + msg)
        if not ok: fails.append(msg)
    def need(x, msg):
        """A value later gates depend on: PASS, or FAIL and stop the run."""
        ok = x is not None and x is not False
        gate(ok, msg)
        if not ok: raise Stop
        return x
    def find(pat, s, msg, flags=0): return need(re.search(pat, s, flags), msg)
    def first(it, msg): return need(next(it, None), msg)

    text = '\n'.join(pg.extract_text() or '' for pg in pdfplumber.open(pdf).pages)
    text = text.replace('\xa0', ' ').replace('\u202f', ' ')   # no-break and narrow no-break spaces in figures
    L = [l.strip() for l in text.split('\n')]
    # Table spacing (N°197, '42,4 %'; INSP keeps varying it): in every table the parser reads (Tableau 1 to the end of
    # Tableau 3) the spacing around '%', parentheses and the '/' of zone counts is normalised before any table regex runs.
    # Formatting only: no digit is added, dropped or moved, and every gate reads the same values as before.
    tb1 = next((i for i, l in enumerate(L) if l.startswith('Tableau 1')), None)
    tb3 = next((i for i, l in enumerate(L) if l.startswith('Tableau 3')), None)
    tbe = next((i for i in range(tb3, len(L)) if L[i].startswith(('Figure 1', 'Tableau 4'))), len(L)) if tb3 is not None else None
    if tb1 is not None and tbe is not None:
        L[tb1:tbe] = [table_norm(l) for l in L[tb1:tbe]]

    MONTHS = dict(janvier=1, février=2, mars=3, avril=4, mai=5, juin=6, juillet=7, août=8,
                  septembre=9, octobre=10, novembre=11, décembre=12)
    def fdate(s):
        s = re.sub(r'^(\d+)(?=(?!er\s)[^\d\s])', r'\1 ', s)   # '20octobre 2026' (N°158); never splits '1er octobre'
        try:
            d, m, y = s.split(); return dt.date(int(y), MONTHS[m.lower()], int(d.removesuffix('er')))   # '1er octobre' (N°139)
        except (ValueError, KeyError):
            return None
    def num(s): return int(s.replace(' ', ''))
    def pct(s): return float(s.replace('%', '').replace(',', '.').strip())

    # identity
    fname = os.path.basename(pdf)
    info = filename_info(fname)
    status = info['status']
    hm = find(r'SitRep N°0*(\d+)\s*/\S*?/(\d\d)/(\d\d)/(\d{4})', text,   # 'N°143 /MVE' has a space
              'PDF header line "SitRep N°…/…/DD/MM/YYYY" found')
    hdr = hm.group(1)
    sitrep = int(hdr); state['sitrep'] = sitrep
    # Gate 6: the post title against the PDF header. The filename is never the sitrep's identity (N°162's says 163).
    need(title_no is not None or None, "post title's sitrep number given for gate 6 (--title-number)")
    gate(int(title_no) == sitrep, f'sitrep number header {hdr} == post title {title_no}')
    if info['number'] is None: log(f'FLAG filename has no readable sitrep number ({fname})')
    elif info['number'] != sitrep: log(f"FLAG filename carries N°{info['number']}, title and header say N°{sitrep}")
    m_rd = find(r'Date (?:de rapportage|du rapport)\s*:\s*(\d+(?:er)? ?\S+ \d{4})', text, 'report date line ("Date du rapport :") found')
    m_pd = find(r'Date de publication\s*:\s*(\d+(?:er)? ?\S+ \d{4})', text, 'publication date line ("Date de publication :") found')
    rd = need(fdate(m_rd.group(1)), f'report date {m_rd.group(1)!r} reads as a date')
    pd = need(fdate(m_pd.group(1)), f'publication date {m_pd.group(1)!r} reads as a date')
    try: hd = dt.date(int(hm.group(4)), int(hm.group(3)), int(hm.group(2)))
    except ValueError: hd = None
    if hd != rd: log(f'FLAG header line date {hd} != Date du rapport {rd} (report_date taken from Date du rapport)')
    if info['date'] is None: log(f'FLAG filename has no readable date ({fname})')
    elif info['date'] not in (rd, hd): log(f"FLAG filename date {info['date']} != report date {rd}")
    gate(rd < pd and (TODAY - rd).days <= 14 and (TODAY - pd).days <= 14,
         f'report_date {rd} < publication_date {pd}, both within 14 days of {TODAY}')

    # page-1 sidebar counts; a label may be split across lines, interleaved with the narrative column (N°200). The
    # gates below still require them to equal Tableau 1 and Tableau 2.
    p1 = (pdfplumber.open(pdf).pages[0].extract_text() or '').replace('\xa0', ' ').replace('\u202f', ' ').split('\n')   # page 1 only
    provinces = need(p1_count(p1, 'Provinces touchées'), 'page 1 "N Provinces touchées" found')
    zones_p1 = need(p1_count(p1, 'Zones de santé'), 'page 1 "N Zones de santé touchées" found')

    # banner: six KPI cells, each figure matched to its own label by position (rebuilt 9 Dec 2026 for N°206, whose labels
    # are stacked lines with no common label line; never by order). Label glyphs: the size of 'LETALITE' or smaller, in
    # its colour (N°141-147 overprint a white callout in the label font), no digits. A label is a stack of label phrases
    # (one line, word gaps <= 10 pt) chained vertically (gap <= 10 pt) with overlapping x, holding exactly one anchor
    # word; a stack may hold only one anchor. Figures: digit, ',' and '%' glyphs at least 2 pt larger than the label,
    # from the highest anchor word down to 25 pt below the lowest label (callout digits and the stray '(1197)' of
    # N°202-203 are smaller; the '24' of 'dernières 24 heures' is lower). Glyphs on one line within 15 pt form one
    # figure; a gap > 2 pt inside it is kept as a space ('9 36', N°166). A figure belongs to the label whose stack
    # overlaps it in x, whose anchor word is not below it, and whose stack ends at most 25 pt above it: every figure
    # must have exactly one such label and every label at most one figure, else the run stops. A label with no figure
    # is a blank cell (N°164 isolation). Re-reads N°126-205 cell for cell like the SUIVI-line reader it replaces.
    BANNER = ['cases', 'deaths', 'CFR', 'isolation', 'recovered', 'contact tracing']
    BANNER_ANCHOR = ['CAS', 'DÉCÈS', 'LETALITE', 'ISOLEMENT/CTE', 'GUÉRIS', 'CONTACTS']   # one anchor word per label
    def banner_cells(path):
        """(six cells, None) with None for a blank cell, or (None, reason) when a label or figure is not matched."""
        ANCHORS = BANNER_ANCHOR
        pg = pdfplumber.open(path).pages[0]
        ws = pg.extract_words(extra_attrs=['size'])
        ua = lambda t: t.translate(str.maketrans('ÉÈÊ', 'EEE'))   # N°217 prints 'LÉTALITÉ' (accents vary; formatting only)
        lets = [w for w in ws if ua(w['text']) == 'LETALITE']
        if len(lets) != 1: return None, f'LETALITE / LÉTALITÉ label found {len(lets)} times on page 1'
        lsz, ltop = lets[0]['size'], lets[0]['top']
        lo, hi = ltop - 40, ltop + 60
        lcol = {str(c.get('non_stroking_color')) for c in pg.chars
                if lets[0]['x0'] - 0.5 <= c['x0'] and c['x1'] <= lets[0]['x1'] + 0.5 and abs(c['top'] - ltop) < 1}
        if len(lcol) != 1: return None, f'LETALITE glyphs in {len(lcol)} colours'
        lcol = lcol.pop()
        small = pg.filter(lambda o: o.get('object_type') != 'char' or (o['size'] <= lsz + 0.6 and not o['text'].isdigit()
                                                                        and str(o.get('non_stroking_color')) == lcol))
        lw = sorted((w for w in small.extract_words() if lo < w['top'] < hi), key=lambda w: (w['top'], w['x0']))
        # phrases: words on one line (tops within 1 pt) with x gaps <= 10 pt
        phrases = []
        for w in lw:
            for p in phrases:
                if abs(p['top'] - w['top']) < 1 and (w['x0'] - p['x1'] <= 10 and p['x0'] - w['x1'] <= 10):
                    p['x0'] = min(p['x0'], w['x0']); p['x1'] = max(p['x1'], w['x1'])
                    p['bottom'] = max(p['bottom'], w['bottom']); p['words'].append(w); break
            else:
                phrases.append(dict(x0=w['x0'], x1=w['x1'], top=w['top'], bottom=w['bottom'], words=[w]))
        for p in phrases:
            p['words'].sort(key=lambda w: w['x0']); p['text'] = ''.join(w['text'] for w in p['words'])
        # stacks: phrases chained vertically (gap <= 10 pt) with overlapping x
        par = list(range(len(phrases)))
        def root(i):
            while par[i] != i: i = par[i]
            return i
        for i in range(len(phrases)):
            for j in range(i + 1, len(phrases)):
                a, b = phrases[i], phrases[j]
                xo = min(a['x1'], b['x1']) - max(a['x0'], b['x0'])
                vg = max(a['top'], b['top']) - min(a['bottom'], b['bottom'])
                if xo > 0 and vg <= 10: par[root(i)] = root(j)
        stacks = {}
        for i, p in enumerate(phrases): stacks.setdefault(root(i), []).append(p)
        labels, used = [], set()
        for k in ANCHORS:
            hold = [(sid, p) for sid, s in stacks.items() for p in s if ua(k) in ua(p['text'])]
            if len(hold) != 1: return None, f'banner label {k!r} found in {len(hold)} label phrases'
            sid, ap = hold[0]
            if sid in used: return None, f'banner label {k!r} shares its label stack with another label'
            used.add(sid); s = stacks[sid]
            labels.append(dict(name=k, x0=min(p['x0'] for p in s), x1=max(p['x1'] for p in s),
                               bottom=max(p['bottom'] for p in s), atop=ap['top']))
        # figures: digit glyphs at least 2 pt larger than the label
        fmin = lsz + 2
        flo, fhi = min(L['atop'] for L in labels), max(L['bottom'] for L in labels) + 25
        fc = sorted((c for c in pg.chars if c['size'] >= fmin and flo <= c['top'] <= fhi and re.fullmatch(r'[\d,%]', c['text'])),
                    key=lambda c: c['x0'])
        toks = []
        for c in fc:
            t = next((t for t in toks if abs(t[-1]['top'] - c['top']) <= 3 and c['x0'] - t[-1]['x1'] <= 15), None)
            (t.append(c) if t is not None else toks.append([c]))
        out = [None] * 6
        for t in toks:
            x0, x1, top = t[0]['x0'], max(c['x1'] for c in t), min(c['top'] for c in t)
            s, prev = '', None
            for c in t:
                if prev is not None and c['x0'] - prev > 2: s += ' '
                s += c['text']; prev = c['x1']
            s = re.sub(r' %$', '%', s)
            cand = [i for i, L in enumerate(labels)
                    if min(x1, L['x1']) - max(x0, L['x0']) > 0 and top >= L['atop'] and top - L['bottom'] <= 25]
            if len(cand) != 1: return None, f'banner figure {s!r} matches {len(cand)} labels {[labels[i]["name"] for i in cand]}'
            if out[cand[0]] is not None: return None, f'banner label {labels[cand[0]]["name"]} has two figures ({out[cand[0]]!r}, {s!r})'
            out[cand[0]] = s
        return out, None
    bc, why = banner_cells(pdf)
    bc = need(bc, 'banner figures each matched to exactly one label by position' + (f' ({why})' if why else ''))
    INT = r'\d{1,3}(?: \d{3})*|\d+'          # '2 708' (thousands space) or '10141'; never '9 36'
    gate(len(bc) == 6, f'banner has six KPI cells {bc}')
    bc = (bc + [None] * 6)[:6]
    for k, (name, v) in enumerate(zip(BANNER, bc)):
        ok = v is not None and re.fullmatch(r'\d+,\d%' if k in (2, 5) else INT, v) is not None
        gate(ok, f'banner {name} cell is printed and well-formed ({v!r})')
    def bint(v): return int(v.replace(' ', '')) if v is not None and re.fullmatch(INT, v) else None
    b_cases, b_deaths, isolation, recovered = bint(bc[0]), bint(bc[1]), bint(bc[3]), bint(bc[4])
    cfr_nat = pct(bc[2]) if bc[2] and re.fullmatch(r'\d+,\d%', bc[2]) else None
    contact = pct(bc[5]) if bc[5] and re.fullmatch(r'\d+,\d%', bc[5]) else None

    # Tableau 2 (zone table)
    PROV = {'Ituri': 'Ituri', 'Nord-Kivu': 'Nord-Kivu', 'Haut-Uélé': 'Haut-Uele', 'Tshopo': 'Tshopo',
            'Sud-Kivu': 'Sud-Kivu', 'Bas Uélé': 'Bas-Uele', 'Bas-Uélé': 'Bas-Uele',
            'Sud Ubangi': 'Sud-Ubangi', 'Sud-Ubangi': 'Sud-Ubangi',
            'Nord Ubangi': 'Nord-Ubangi', 'Nord-Ubangi': 'Nord-Ubangi'}   # eighth province from N°155
    t2 = first((i for i, l in enumerate(L) if l.startswith('Tableau 2')), 'Tableau 2 found')
    t3 = first((i for i, l in enumerate(L) if l.startswith('Tableau 3')), 'Tableau 3 found')
    start = first((i for i in range(t2, t3) if re.match(r'Ituri \d', L[i])), 'Tableau 2 first row ("Ituri <digit>") found')
    ROW = re.compile(r'^(.+?)\s+(\d+(?: \d{3})*|NA)\s+(\d+(?: \d{3})*)\s+(\d+,\d+ ?%|NA)?(?:\s+(.*))?$')
    # Known zones = the most recent EARLIER report's zone CSV (data/ or this run's output dir). Not the union of all
    # files: N°117-123 in data/ carry a mis-parsed "Boma" / "Mangbetu Gombari" and must not count as known names.
    prior = {}
    for kf in glob.glob(f'{REPO}/data/zones_sitrep*_????-??-??.csv') + glob.glob(f'{outdir}/zones_sitrep*_????-??-??.csv') \
            + glob.glob(f'{os.path.dirname(pdf)}/zones_sitrep*_????-??-??.csv'):
        k = int(re.search(r'zones_sitrep(\d+)_', kf).group(1))
        if k < sitrep: prior[k] = kf
    KNOWN_FROM = prior[max(need(prior or None, f'an earlier report\'s zones CSV in data/ (known zone names for N°{sitrep})'))]
    KNOWN = {r['zone'] for r in csv.DictReader(open(KNOWN_FROM, encoding='utf8'))}
    log(f'known zone names from {os.path.basename(KNOWN_FROM)} ({len(KNOWN)})')
    ANNOUNCED = set(re.findall(r'[Nn]ouvelle zone de santé touchée\s*:\s*([A-ZÀ-Ý][\w\'-]+(?: [A-ZÀ-Ý][\w\'-]+)*)', re.sub(r'\s+', ' ', text)))
    # N°147: announced in the page-1 narrative instead of the callout ("Avec l'ajout de la zone de santé de Dakwa au Bas Uélé")
    ANNOUNCED |= set(re.findall(r"[Aa]vec l['’]ajout de la zone de santé de ([A-ZÀ-Ý][\w'-]+(?: [A-ZÀ-Ý][\w'-]+)*)", re.sub(r'\s+', ' ', text)))
    # N°155: new province announced with its zone: 'à travers la zone de santé de (ZS de Wapinda)', 'avec la ZS de Wapinda'
    ANNOUNCED |= set(re.findall(r"(?:nouvelle province a été touchée[^.]{0,80}?\(ZS de|province touchée par l['’]épidémie avec la ZS de) ([A-ZÀ-Ý][\w'-]+(?: [A-ZÀ-Ý][\w'-]+)*)", re.sub(r'\s+', ' ', text)))
    # N°192: 'Une nouvelle zone de santé (Kibirizi, Nord-Kivu) a été touchée' (zone and province in brackets)
    ANNOUNCED |= set(re.findall(r"[Nn]ouvelle zone de santé \(([A-ZÀ-Ý][\w'-]+(?: [A-ZÀ-Ý][\w'-]+)*), [^)]{2,30}\) a été touchée", re.sub(r'\s+', ' ', text)))
    subtot, zones, total, pending, leftovers = {}, [], None, '', []
    cur = None
    i = start
    zmarks, footnotes = {}, {}   # zone -> footnote marker on its row; marker -> footnote text under Tableau 2
    while i < t3:
        l = L[i]; i += 1
        if not l or l.startswith('*') or l.startswith('NA :'): continue
        if re.fullmatch(r'[\d ]+', l):               # page numbers / wrapped 24h cells
            continue
        if not re.search(r'\d', l):                  # name fragment
            if pending:                              # e.g. "Makiso-" "Kisangani" around the numbers line
                pending += ('' if pending.endswith('-') else ' ') + l; continue
            if zones and zones[-1]['zone'].endswith('-'):
                zones[-1]['zone'] += l; continue
            if zones and f"{zones[-1]['zone']} {l}" in KNOWN and zones[-1]['zone'] not in KNOWN:
                zones[-1]['zone'] += ' ' + l; continue   # "Boma" / numbers / "Mangbetu" (N°140)
            pending = l; continue
        line = (pending + ' ' + l) if pending else l
        pending = ''
        line = re.sub(r'^[AÀ] ventiler\s*\*?\s*', 'A ventiler ', line)
        line = re.sub(r'^A ventiler AN ', 'A ventiler NA ', line)   # 'AN' typo for 'NA' (N°140)
        line = re.sub(r'^(A ventiler NA \d+) NA! ', r'\1 NA ', line)   # 'NA!' for the CFR cell (N°148)
        # N°191: the spreadsheet's '#DIV/0!' in the CFR cell (cases 0, deaths 493) is that cell's NA. A ventiler row only;
        # the deaths are still read and must reconcile with Ituri's subtotal like any zone's.
        line = re.sub(r'^(A ventiler (?:NA|0) \d+) #DIV/0!(?= |$)', r'\1 NA', line)
        # N°185: a footnote marker after a zone's deaths ('Lubunga 1 2** 200,0% 0 0 2 2', footnote '**En cours
        # d'harmonisation'), as after Ituri's deaths in N°169's Tableau 1. Read the row as printed, keep the marker.
        mk = re.match(r'^(.+?\s+(?:\d+(?: \d{3})*|NA)\s+\d+(?: \d{3})*)\s*(\*+)(\s+.*)?$', line)
        zmark = None
        if mk and not line.startswith('A ventiler'):
            line, zmark = mk.group(1) + (mk.group(3) or ''), mk.group(2)
        mm = ROW.match(line)
        if not mm: leftovers.append(line); continue
        name, c, d, cf, rest = mm.groups()
        if cf is None and rest and re.match(r'\d+,\d+ ?%', rest or ''): pass
        if name == 'Total':
            total = (num(c), num(d), pct(cf)); break
        if name in PROV and PROV[name] not in subtot:
            cur = PROV[name]
            new24 = int(rest.split()[0]) if rest else None
            subtot[cur] = dict(cases=num(c), deaths=num(d), new=new24); continue
        if re.search(r'[\d%]', name): leftovers.append(line); continue
        zones.append(dict(zone=name.replace('Boma\nMangbetu', 'Boma Mangbetu'), province=cur,
                          cases=None if c == 'NA' else num(c), deaths=num(d),
                          cfr=None if cf in (None, 'NA') else pct(cf)))
        if zmark: zmarks[zones[-1]['zone']] = zmark
    if pending: leftovers.append(pending)
    for l in L[start:t3]:   # footnotes are printed under Tableau 2, after its Total row
        mf = re.match(r'^(\*+)\s*(\S.*)$', l or '')
        if mf: footnotes.setdefault(mf.group(1), mf.group(2))
    need(total, 'Total row found in Tableau 2')
    gate(not leftovers, f'no unmatched/leftover text in zone table {leftovers}')
    gate(all(not re.search(r'[\d%]', z['zone']) for z in zones), 'no zone name contains digit or %')
    for z, mk_ in zmarks.items():
        log(f'FLAG Tableau 2 {z} row carries footnote marker {mk_}: {footnotes.get(mk_)!r}')
    gate(all(mk_ in footnotes for mk_ in zmarks.values()), f'every zone footnote marker has its footnote printed {zmarks}')
    # Standing rule (maintainer decision, N°185, 18 Nov 2026): a zone may print more deaths than cases only while INSP
    # footnotes that zone as "en cours d'harmonisation"; every other gate still applies (zone sums, subtotal, Tableau 1).
    harm = lambda z: bool(re.search(r"en cours d.harmonisation", footnotes.get(zmarks.get(z), '') or '', re.I))
    over = [(z['zone'], z['cases'], z['deaths']) for z in zones
            if z['zone'] != 'A ventiler' and z['cases'] is not None and z['deaths'] > z['cases']]
    gate(all(harm(z) for z, _, _ in over), f'zone deaths <= cases, except a zone footnoted "en cours d\'harmonisation" ({over})')
    for z, c_, d_ in over:
        if harm(z): log(f'FLAG {z} prints {d_} deaths for {c_} cases, footnoted "{footnotes[zmarks[z]]}" (taken as printed)')
    unknown = sorted(z['zone'] for z in zones if z['zone'] not in KNOWN | ANNOUNCED | {'A ventiler'})
    gate(not unknown, f'every zone name is already known or announced as new in this report (unknown: {unknown}; announced: {sorted(ANNOUNCED)})')
    for z in sorted(ANNOUNCED): log(f'FLAG new affected zone announced: {z}' + ('' if z in KNOWN else ' (not in any earlier zone CSV)'))

    # Tableau 1 (province table)
    t1 = first((i for i, l in enumerate(L) if l.startswith('Tableau 1')), 'Tableau 1 found')
    t1rows = {}
    t1lines = L[t1:t2]
    for k in range(len(t1lines) - 1):      # from N°140 the Total numbers sit on the line above 'Total 63/167 (...)'
        mt = re.fullmatch(r'Total (?:(\d+) )?(\d+/\d+.*)', t1lines[k + 1])
        if re.fullmatch(r'[\d ]+ \d+,\d+%', t1lines[k]) and mt:
            # N°151: the new-cases figure stays on the Total line ('9 144 4 410 48,2%' then 'Total 79 65/167 (...)')
            t1lines[k + 1] = 'Total ' + (mt.group(1) + ' ' if mt.group(1) else '') + t1lines[k] + ' ' + mt.group(2); t1lines[k] = ''
        # N°160-163: the whole Total row, zone cell included, sits on the line above a bare 'Total'
        # ('71 9 765 4 727 48,4% 63/167 (37,7 %)' then 'Total'); N°163 also splits the denominator ('66/17 8(37,1%)')
        if t1lines[k + 1] == 'Total' and re.fullmatch(r'[\d ]+ \d+,\d+% \d+/\d+.*', t1lines[k]):
            t1lines[k + 1] = 'Total ' + re.sub(r'(\d+)/(\d+) (\d+)(?=\s*\()', r'\1/\2\3', t1lines[k]); t1lines[k] = ''
        # N°176-177: the zone cell alone on the line above 'Total <numbers> <cfr>%' ('67/178 (37,6%)' then
        # 'Total 41 10 920 5 323 48,7%'); N°176 also drops the new-cases figure to a bare line below ('Total 10879 5302 48,7%'
        # then '76'). Checked below: a printed new-cases figure must equal the provinces' Tableau 2 new cases.
        mz = re.fullmatch(r'Total ([\d ]+ \d+,\d+ ?%)', t1lines[k + 1])
        if mz and re.fullmatch(r'\d+/\d+ ?\(\d+,\d+ ?%\)', t1lines[k]):
            below = t1lines[k + 2] if k + 2 < len(t1lines) and re.fullmatch(r'\d+', t1lines[k + 2]) else None
            t1lines[k + 1] = 'Total ' + (below + ' ' if below else '') + mz.group(1) + ' ' + t1lines[k]; t1lines[k] = ''
            if below: t1lines[k + 2] = ''
    for l in t1lines:
        # a footnote marker can follow the deaths (N°169 'Ituri 34 7380 3 769 * 51,1% 28/36 (77,8 %)')
        mm = re.match(r'^(Ituri|Nord-Kivu|Haut-Uélé|Tshopo|Sud-Kivu|Bas[ -]Uélé|Sud[ -]Ubangi|Nord[ -]Ubangi|Total)\s+([\d ]+?)\s+(?:\*\s*)?(\d+,\d+)%\s+(\d+)/(\d+)', l)
        if mm and re.search(r'\d\s*\*\s*\d+,\d+%', l): log(f'FLAG Tableau 1 {mm.group(1)} row carries a footnote marker: {l}')
        if mm:
            t1rows[PROV.get(mm.group(1), 'Total')] = dict(digits=mm.group(2).replace(' ', ''), cfr=pct(mm.group(3)),
                                                          zt=int(mm.group(4)), zof=int(mm.group(5)))

    log('\nProvince reconciliation (zone rows vs Tableau 2 subtotal vs Tableau 1):')
    log(f"{'province':12}{'zones':>6}{'T1 zt':>6}{'Σcases':>8}{'sub':>7}{'Σdeaths':>8}{'sub':>7}  T1-digits")
    gate(set(subtot) == set(k for k in t1rows if k != 'Total'),
         f'Tableau 1 and Tableau 2 list the same provinces ({len(subtot)}: {", ".join(subtot)})')
    gate(len(subtot) == provinces, f'provinces in tables {len(subtot)} == page-1 "{provinces} Provinces touchées"')
    for p, s in subtot.items():
        zs = [z for z in zones if z['province'] == p]
        named = [z for z in zs if z['zone'] != 'A ventiler']
        sc = sum(z['cases'] or 0 for z in zs); sd = sum(z['deaths'] for z in zs)
        r = t1rows.get(p, {})
        t1ok = r.get('digits') == f"{s['new']}{s['cases']}{s['deaths']}"
        log(f"{p:12}{len(named):>6}{r.get('zt','?'):>6}{sc:>8}{s['cases']:>7}{sd:>8}{s['deaths']:>7}  {'ok' if t1ok else 'MISMATCH'}")
        gate(sc == s['cases'] and sd == s['deaths'], f'{p}: zone sums == subtotal (cases, deaths)')
        gate(t1ok, f'{p}: Tableau 1 (new,cases,deaths) == Tableau 2 subtotal')
        gate(len(named) == r.get('zt'), f'{p}: zone rows {len(named)} == Tableau 1 zones touchées {r.get("zt")}')
    tc, td, tcf = total
    gate(sum(s['cases'] for s in subtot.values()) == tc and sum(s['deaths'] for s in subtot.values()) == td,
         f'provinces sum == Total row ({tc}/{td})')
    gate((b_cases, b_deaths) == (tc, td), f'banner cases/deaths {b_cases}/{b_deaths} == Total {tc}/{td}')
    need(t1rows.get('Total'), 'Tableau 1 Total row found')
    gate(t1rows['Total']['digits'].endswith(f'{tc}{td}'), 'Tableau 1 Total == Tableau 2 Total')
    news = [s['new'] for s in subtot.values()]
    tdig = t1rows['Total']['digits']
    if None not in news and tdig.endswith(f'{tc}{td}'):   # a cases/deaths mismatch is already the gate above
        gate(tdig[:len(tdig) - len(f'{tc}{td}')] in ('', str(sum(news))),
             f'Tableau 1 Total new cases (if printed) == Σ provinces\' new cases {sum(news)}')
    nz = len([z for z in zones if z['zone'] != 'A ventiler'])
    gate(nz == zones_p1 == sum(r['zt'] for k, r in t1rows.items() if k != 'Total') == t1rows['Total']['zt'],
         f'zone rows {nz} == page-1 zones {zones_p1} == Σ province zones touchées')
    gate(cfr_nat is not None and tc > 0 and abs(round(td / tc * 100, 1) - cfr_nat) <= 0.1, f'computed CFR {round(td/tc*100,1) if tc else None} vs printed {cfr_nat}')
    gate(cfr_nat == tcf, f'banner CFR {cfr_nat} == Tableau 2 Total CFR {tcf}')

    # Tableau 3 suspects
    # Tableau 3 ends at the first 'Figure 1' or 'Tableau 4' after it (N°187: the figures moved above Tableau 3, which now runs
    # straight into the alerts paragraph and Tableau 4)
    # N°213: the 'Tableau 4. Situation du suivi des contacts' caption follows the alerts narrative on the same line
    # N°214-217: no 'Tableau 4' caption is extracted; Tableau 4 starts at its column header 'Province Contacts sous suivi …'
    T3_END = lambda l: (l.startswith('Figure 1') or l.startswith('Tableau 4') or l.startswith('Province Contacts sous suivi')
                        or re.search(r'\bTableau 4\. Situation du suivi', l) is not None)
    t3end = first((i for i in range(t3, len(L)) if T3_END(L[i])), 'end of Tableau 3 ("Figure 1" or "Tableau 4") found')
    prow, tot_tokens, in_total, nd_provs, zero_rows, t3_data = [], [], False, [], [], []
    T3L = L[t3:t3end]
    # Tableau 3 columns are mapped from the header text, not by position (standing rule, maintainer decision 18 Dec 2026).
    # Header group words and the number of 'Décédé(s)' sub-columns name the columns:
    #   classic (to N°206): Alertes reçues V/D, Total, validées V/D, invalidées V/D, investigués, [non investigués,
    #     N°169-176], transférés  -> 9 or 10 cells, three 'Décéd' sub-columns, no 'Report'
    #   report (N°207+): Report V/D, Alertes reçues V/D, Total alertes V/D, validées V/D, invalidées V/D, investigués,
    #     transférés  -> 12 cells, five 'Décéd' sub-columns, 'Report' and 'Total alertes' in the header
    # Any other header is unknown and stops the run (gate below). The Report columns are alerts carried over from earlier
    # days; like the investigated columns they feed no CSV field (N°176 rule): recorded, never a stop.
    T3_COLS = {
        9: ['rec_v', 'rec_d', 'total', 'val_v', 'val_d', 'inv_v', 'inv_d', 'investigated', 'transferred'],
        10: ['rec_v', 'rec_d', 'total', 'val_v', 'val_d', 'inv_v', 'inv_d', 'investigated', 'not_investigated', 'transferred'],
        12: ['rep_v', 'rep_d', 'rec_v', 'rec_d', 'tot_v', 'tot_d', 'val_v', 'val_d', 'inv_v', 'inv_d', 'investigated', 'transferred'],
    }
    def t3_header(lines):
        return ' '.join(lines[:next((i for i, l in enumerate(lines) if re.match(r'^(Haut-Uélé|Ituri|Bas[ -]Uélé|Nord-Kivu)(?:\s|$)', l)), len(lines))])
    def t3_ncols(lines):
        """The number of cells per row, from the header text: 9, 10 (N°169-176, 'non investigués') or 12 (N°207+, Report
        columns); None for a header that names no known column set."""
        head = t3_header(lines)
        dec = len(re.findall(r'Décéd', head))
        report = re.search(r'\bReport\b', head) is not None
        if report:
            ok = dec == 5 and all(re.search(w, head) for w in (r'Reçues', r'Total\s+alertes', r'\bvalidées', r'\binvalidées', r'investigu', r'transfér'))   # N°214 splits 'transféré' / 's' across header lines
            return 12 if ok and not re.search(r'\bnon\s+investigu', head) else None
        if dec != 3: return None
        return 10 if re.search(r'\bnon\s+investigu', head) else 9
    T3_PROVS = ('Haut-Uélé', 'Bas-Uélé', 'Bas Uélé', 'Ituri', 'Nord-Kivu', 'Sud-Kivu', 'Sud Ubangi', 'Sud-Ubangi',
                'Nord Ubangi', 'Nord-Ubangi', 'Tshopo')
    def t3_join_wrapped(lines):
        """N°180: a province name wraps around its number line ('Haut-' / '81 4 85 …' / 'Uélé', 'Nord' / '36 0 …' /
        'Ubangi'; N°181 also 'Haut-' / 'ND ND …' / 'Uélé' for a province that did not report). Join the three lines into
        one row, only when the two halves form a Tableau 3 province name."""
        for k in range(len(lines) - 2):
            a, nums, b = lines[k], lines[k + 1], lines[k + 2]
            if not re.fullmatch(r'(?:\d+|ND|NA)(?: (?:\d+|ND|NA))*', nums) or re.search(r'\d|\bND\b|\bNA\b', a + b): continue
            name = a + b if a.endswith('-') else f'{a} {b}'
            if name in T3_PROVS:
                lines[k], lines[k + 1], lines[k + 2] = f'{name} {nums}', '', ''
        # N°183: the first half shares the number line, the second half is alone below ('Haut- 82 1 83 …' / 'Uélé')
        for k in range(len(lines) - 1):
            m = re.fullmatch(r'(\S+)\s+((?:\d+|ND|NA)(?: (?:\d+|ND|NA))*)', lines[k])
            b = lines[k + 1]
            if not m or not b or re.search(r'\d|\bND\b|\bNA\b|\s', b): continue
            a = m.group(1)
            name = a + b if a.endswith('-') else f'{a} {b}'
            if name in T3_PROVS:
                lines[k], lines[k + 1] = f'{name} {m.group(2)}', ''
        # N°203: each province name alone on its line, its numbers on the line above or below it ('Haut-Uélé' /
        # '51 3 54 13 3 38 0 16 11'). The side is decided once for the whole table from the first lone name: numbers
        # below it and none above -> below for every row; numbers above it and none below -> above. A lone name whose
        # numbers are not on that side is left alone (the row is not read and the gates stop the run).
        NUMS = r'(?:\d+|ND|NA)(?: (?:\d+|ND|NA))*'
        isnum = lambda k: 0 <= k < len(lines) and bool(re.fullmatch(NUMS, lines[k]))
        lone = [k for k, l in enumerate(lines) if l in T3_PROVS]
        if not lone: return
        k0 = lone[0]
        side = +1 if isnum(k0 + 1) and not isnum(k0 - 1) else -1 if isnum(k0 - 1) and not isnum(k0 + 1) else 0
        if not side: return
        for k in lone:
            j = k + side
            if isnum(j) and lines[k] in T3_PROVS:
                lines[k], lines[j] = f'{lines[k]} {lines[j]}', ''
    def t3_first_row(lines):
        return next((i for i, l in enumerate(lines) if re.match(r'^(Haut-Uélé|Ituri|Bas[ -]Uélé|Nord-Kivu|Sud[ -]Kivu|Sud[ -]Ubangi|Nord[ -]Ubangi|Tshopo)\s', l)), 0)
    NCOL = need(t3_ncols(T3L), 'Tableau 3 header names a known column set (9, 10 or 12 cells)')
    if NCOL == 10: log('FLAG Tableau 3 has ten columns ("Nombre de suspects non investigués", from N°169)')
    if NCOL == 12: log('FLAG Tableau 3 has twelve columns: Report V/D (alerts carried over), Reçues V/D, Total alertes V/D, validées, invalidées, investigués, transférés (N°207+)')
    def t3_total_above(lines):
        """The Total numbers on their own line directly above 'Total Général' (N°159+), or above 'Total' with
        'Général' on the next line (N°169+): rewrite them as one 'Total <numbers>' line. Also, on one line with the
        numbers: 'Total Général <numbers>' (N°207+) and the hyphen-split label 'Total Géné- <numbers>' / 'ral' (N°206):
        rewritten as 'Total <numbers>'. Formatting only: no number is added, dropped or moved."""
        for k in range(len(lines)):
            m = re.fullmatch(r'Total Géné-\s+([\d ]+)', lines[k])
            if m and k + 1 < len(lines) and lines[k + 1] == 'ral':
                lines[k], lines[k + 1] = 'Total ' + m.group(1), ''; continue
            m = re.fullmatch(r'Total Général\s+([\d ]+)', lines[k])
            if m: lines[k] = 'Total ' + m.group(1)
        for k in range(len(lines) - 1):
            if re.fullmatch(r'[\d ]+', lines[k]) and (lines[k + 1] == 'Total Général'
                                                    or (lines[k + 1] == 'Total' and k + 2 < len(lines) and lines[k + 2] == 'Général')):
                if lines[k + 1] == 'Total': lines[k + 2] = ''
                lines[k], lines[k + 1] = 'Total ' + lines[k], ''
    t3_total_above(T3L)
    t3_join_wrapped(T3L)
    T3L = T3L[t3_first_row(T3L):]   # N°177: a bare 'Total' header line ('Total alertes') sits above the first province row
    for l in T3L:
        if re.match(r'^Total(\s+\d|$)', l): in_total = True
        if in_total and l.startswith('Figure'): break
        # N°187: prose follows the Total block before Tableau 4; the block is only number lines and 'Total' / 'Général'
        if in_total and re.search(r'[A-Za-zÀ-ÿ]', re.sub(r'\b(?:Total|Général)\b', '', l)): break
        if in_total:
            if re.fullmatch(r'\d{1,2}', l): continue   # page number between the Total row and 'Figure 1' (N°157)
            tot_tokens += re.findall(r'\d+', l); continue
        mm = re.match(r'^(Haut-Uélé|Bas-Uélé|Bas Uélé|Ituri|Nord-Kivu|Sud-Kivu|Sud Ubangi|Sud-Ubangi|Nord Ubangi|Nord-Ubangi|Tshopo)\s+(.*)$', l)
        tk = mm.group(2).split() if mm else []
        if mm and len(tk) == NCOL and tk.count('ND') >= NCOL - 2 and set(tk) <= {'ND', 'NA', '0'}:   # province did not report
            nd_provs.append(mm.group(1)); continue   # all ND (N°119-121, 147+), or ND with NA/0 in one cell (N°123, 128-130)
        if mm and len(tk) == NCOL and 'NA' in tk and 'ND' not in tk and all(re.fullmatch(r'\d+|NA', x) for x in tk):
            # N°159 Nord-Ubangi '227 0 227 17 0 NA NA 17 3': classification pending, not ND. The printed cells count;
            # an NA cell contributes nothing to the Total (maintainer decision, 22 Oct 2026). Never filled.
            log(f'FLAG Tableau 3 {mm.group(1)} prints NA cells (not ND): {mm.group(2)}'); prow.append(' '.join('0' if x == 'NA' else x for x in tk)); t3_data.append(mm.group(1)); continue
        if mm and 0 < len(tk) <= NCOL and set(tk) == {'0'}:
            # An all-zero row, short ('Haut-Uélé 0 0 0', N°182) or full: decided after the loop by the narrative's list of
            # provinces 'ayant transmis leurs données' (rule of 1 Dec 2026, below).
            zero_rows.append((mm.group(1), mm.group(2))); continue
        if mm: prow.append(mm.group(2)); t3_data.append(mm.group(1))
    # Transmission rule (maintainer decision, 1 Dec 2026; replaces the short all-zero rule of 16 Nov 2026). A province the
    # narrative leaves out of its list of provinces "ayant transmis leurs données" is not reported for Tableau 3,
    # whatever its row prints (zeros, short or blank): it is ND (nd.sus, excluded from the Total, ND share rule below). A
    # Tableau 3 row reads as 0 only when the narrative lists that province as having transmitted; a short all-zero row is
    # then accepted only when the Total row equals the other rows in every column (checked below). History: under the
    # 16 Nov rule N°182, 184-187, 189, 190 and 198 read such rows as 0 without nd.sus; they were corrected on 1 Dec 2026.
    try:
        transmitted = t3_transmitted(re.sub(r'\s+', ' ', text))
    except ValueError as e:
        transmitted = None; gate(False, str(e))
    if transmitted is not None:
        log(f'Tableau 3 narrative: provinces ayant transmis leurs données {sorted(transmitted)}')
        odd = [p for p in t3_data if PROV[p] not in transmitted]
        gate(not odd, f'every Tableau 3 row with data is a province the narrative lists as transmitting (not listed: {odd})')
    zero_short = []
    for name, cells in zero_rows:
        if transmitted is None:
            gate(False, f'all-zero Tableau 3 row {name} {cells!r}: the narrative names no transmitting provinces to decide it by')
        elif PROV[name] in transmitted:
            if len(cells.split()) == NCOL: prow.append(cells)            # full row of zeros, listed: an ordinary row
            else: zero_short.append(f'{name} {cells}')
        else:
            nd_provs.append(name)
            log(f'FLAG Tableau 3 {name} {cells!r}: not in the narrative\'s list of transmitting provinces -> ND (transmission rule)')
    def splits(toks, k):
        if k == 0: return [[]] if not toks else []
        out = []
        for n in range(1, len(toks) + 1):
            grp = toks[:n]
            if n > 1 and (len(grp[0]) > 3 or any(len(g) != 3 for g in grp[1:])): break
            for rest in splits(toks[n:], k - 1): out.append([int(''.join(grp))] + rest)
        return out
    def okcore(s): return s[0] + s[1] == s[2] and s[3] + s[4] + s[5] + s[6] <= s[2]
    def okrow(s): return okcore(s) and s[7] <= s[3] + s[4]
    def splitn(toks, ncol=None, inv=True):
        """Every reading of a row as its table's cells, returned as the nine classic cells. A ten-column row (N°169+)
        must have investigated + not investigated = validated (alive + dead); the 'non investigués' cell is then
        dropped, so everything downstream reads nine cells. inv=False skips that investigated-columns check (the
        investigated-columns rule below); the cell is still dropped."""
        ncol = ncol or NCOL
        out = []
        for c in splits(toks, ncol):
            if ncol == 12:
                # N°207+: named by the header (T3_COLS[12]). Read as the nine classic cells with the totals (report +
                # received) in the alerts places: [tot_v, tot_d, tot_v + tot_d, val_v, val_d, inv_v, inv_d,
                # investigated, transferred]; the third is their sum, used only by the row checks. The Report and
                # Reçues cells feed no CSV field: the strict reading requires report + received = total for each of
                # alive and deceased; inv=False (investigated-columns rule) drops that check too.
                d = dict(zip(T3_COLS[12], c))
                if inv and (d['rep_v'] + d['rec_v'] != d['tot_v'] or d['rep_d'] + d['rec_d'] != d['tot_d']): continue
                out.append([d['tot_v'], d['tot_d'], d['tot_v'] + d['tot_d'], d['val_v'], d['val_d'], d['inv_v'], d['inv_d'],
                            d['investigated'], d['transferred']]); continue
            if ncol == 10:
                if inv and c[7] + c[8] != c[3] + c[4]: continue
                c = c[:8] + c[9:]
            out.append(c)
        return out
    provcols, anomalies = [], []
    for r in prow:
        c = [s for s in splitn(r.split()) if okrow(s)]
        if not c:   # short or internally inconsistent row. Never fill or correct it.
            anomalies.append(r); continue
        provcols.append(c)
    cands = [s for s in splitn(tot_tokens) if okrow(s)]
    flat = re.sub(r'\s+', ' ', text)
    mn = re.search(r'(\d{1,3}(?: \d{3})*)\s*(?:\([\d,]+ ?%\)\s+)?(?:\d{1,2}\s+(?=validées))?(?:alertes\s+)?(?:ont été\s+)?validées\s+comme', flat)   # N°150: page number between the figure and 'validées'
    narr = num(mn.group(1)) if mn else None
    matches = set()
    if not anomalies:
        for combo in itertools.product(*provcols):
            cs = [sum(c[j] for c in combo) for j in range(9)]
            if cs in cands: matches.add(tuple(cs))
    colsum = list(list(matches)[0]) if len(matches) == 1 else None
    inv_rule_accept = inv_used = False
    t3_soft = None
    if colsum is None and prow:
        # Investigated-columns rule (standing rule from N°176, maintainer decision 11 Nov 2026). suspects_today is the
        # validated count (validated alive + validated deceased in the Total row), used when it equals the narrative's
        # validated figure. Columns counting investigated or uninvestigated suspects feed no CSV field: when the strict
        # reading fails, re-read the rows without the two checks on those columns (investigated <= validated; ten
        # columns: investigated + not investigated = validated). Every other row check and the match against the Total
        # row stay; the province rows must then give exactly one validated (alive, dead) pair. Mismatches are recorded,
        # never a stop. Not a general accept flag: nothing else is relaxed.
        rcols, ranom = [], []
        for r in prow:
            c = [s for s in splitn(r.split(), inv=False) if okcore(s)]
            (rcols.append(c) if c else ranom.append(r))
        rcands = [s for s in splitn(tot_tokens, inv=False) if okcore(s)]
        rmatch = set()
        if ranom and accept_t3_row_anomaly:
            # Per-run maintainer decision (never a default; N°176, 11 Nov 2026): a row that is also inconsistent outside
            # the investigated columns (N°176 Bas-Uélé: validated + invalidated 119 > received 114). Each such row must
            # read exactly one way; with it, the column sums must equal a reading of the Total row, give exactly one
            # validated pair, and that pair must equal the narrative (checked below).
            fixed = [splitn(r.split(), inv=False) for r in ranom]
            if all(len(x) == 1 for x in fixed):
                rcols = rcols + fixed; ranom_acc, ranom = ranom, []
                log(f'ANOMALY (accepted by --accept-t3-row-anomaly): rows {ranom_acc} read one way each and are kept as printed')
                inv_rule_accept = True
        if not ranom:
            for combo in itertools.product(*rcols):
                cs = [sum(c[j] for c in combo) for j in range(9)]
                if cs in rcands: rmatch.add(tuple(cs))
        vpairs = {(m[3], m[4]) for m in rmatch}
        if len(vpairs) == 1:
            inv_used = True
            colsum = list(next(iter(rmatch))) if len(rmatch) == 1 else [None, None, None, *next(iter(vpairs)), None, None, None, None]
            bad = [r for r in prow if not [s for s in splitn(r.split()) if okrow(s)]]
            log(f'FLAG Tableau 3 investigated columns do not reconcile (investigated-columns rule, no CSV field): rows {bad}; '
                f'Total row {" ".join(tot_tokens)}; validated suspects {colsum[3]} + {colsum[4]} = {colsum[3] + colsum[4]} '
                f'({len(rmatch)} Total-row reading(s) agree)')
            if colsum[0] is not None and colsum[3] + colsum[4] + colsum[5] + colsum[6] < colsum[2]:
                log(f'FLAG Tableau 3: {colsum[2] - (colsum[3] + colsum[4] + colsum[5] + colsum[6])} of {colsum[2]} alerts are '
                    'neither validated nor invalidated (not yet verified)')
            gate(True, f'Tableau 3 validated suspects {colsum[3]}/{colsum[4]} unique under the investigated-columns rule '
                       f'({len(prow)} rows; investigated / not-investigated cells not reconciled)')
            if inv_rule_accept:
                gate(narr == colsum[3] + colsum[4], f'accepted row anomaly: validated suspects {colsum[3] + colsum[4]} == narrative {narr}')
        elif not ranom and not inv_rule_accept and not accept_t3_row_anomaly:
            # Single-cell rule on the validated cells (maintainer decision, N°181, 16 Nov 2026): the rows (read under the
            # investigated-columns rule) equal the Total row in every column except validated alive / deceased. Then the
            # rows and the Total disagree on the one CSV cell those columns feed: suspects_today is left empty, as for a
            # table-vs-narrative disagreement (N°138, N°162). Both readings must be unique; every other column must match.
            pairs = set()
            for combo in itertools.product(*rcols):
                cs = [sum(c[j] for c in combo) for j in range(9)]
                for t in rcands:
                    if all(cs[j] == t[j] for j in range(9) if j not in (3, 4)):
                        pairs.add(((cs[3], cs[4]), (t[3], t[4])))
            if len({p for p, _ in pairs}) == 1 and len({q for _, q in pairs}) == 1:
                (rva, rvd), (tva, tvd) = next(iter(pairs))
                inv_used = True
                colsum = [None, None, None, tva, tvd, None, None, None, None]
                t3_soft = ('suspects_today', f'Tableau 3 province rows give {rva} + {rvd} = {rva + rvd}, its Total row '
                                             f'{tva} + {tvd} = {tva + tvd} (narrative {narr}); every other column agrees')
                gate(True, f'Tableau 3 rows = Total row in every column but validated ({rva}/{rvd} vs {tva}/{tvd}; single-cell rule)')
        elif inv_rule_accept:
            # not resolved this way (N°140 Tshopo): hand back to the earlier accept branches unchanged
            log(f'  (investigated-columns reading with the accepted rows gives validated {sorted(vpairs)}; using the row-anomaly checks below)')
            inv_rule_accept = False
    if not inv_used:
        gate(colsum is not None, f'Tableau 3 Total {colsum}: unique {NCOL}-column split = Σ province rows ({len(prow)} rows, {len(anomalies)} short/inconsistent: {anomalies})')
    if anomalies and accept_t3_row_anomaly and not inv_rule_accept:
        # Per-run maintainer decision (never a default). Validated suspects must still be determined uniquely:
        # Total-row readings (investigated <= validated) whose validated columns equal the sums over the province
        # rows that read as nine cells; exactly one resulting value, which must then also equal the narrative.
        # consistent rows: their checked 9-cell splits; the one anomalous row: its own printed validated cells
        pvs = {(sum(c[3] for c in combo), sum(c[4] for c in combo)) for combo in itertools.product(*provcols)}
        def anomaly_validated(r):
            t = [int(x) for x in r.split()]
            if len(t) == NCOL: return [t[3:5]]               # all cells printed, inconsistent elsewhere (N°140 Tshopo)
            if len(t) == NCOL - 1: return [t[2:4], t[3:5]]   # one blank: before col 4 -> cells 3-4, after col 5 -> cells 4-5
            return []
        av = anomaly_validated(anomalies[0]) if len(anomalies) == 1 else []
        pv = sorted(pvs)
        rel = [t for t in splitn(tot_tokens) if t[7] <= t[3] + t[4]
               and any([t[3] - a, t[4] - b] in av for a, b in pvs)]
        vals = sorted({t[3] + t[4] for t in rel})
        log(f'ANOMALY (accepted by --accept-t3-row-anomaly): rows {anomalies}; province validated sums {pv}; '
              f'{len(rel)} Total-row reading(s) agree, validated suspects {vals}')
        fails.remove(next(f for f in fails if f.startswith('Tableau 3 Total')))
        if not vals and len(anomalies) == 1 and NCOL == 9:
            # N°199 (per-run maintainer decision, 1 Dec 2026; never a default): 'Ituri 1 506 1506 149 1 357 0 149 68' prints
            # seven cells for nine columns (thousands groups intact). A reading places the printed cells, in order, into
            # the columns left after removing one or two blank ones, so that every printed cell equals the Total row
            # minus the other rows in that column. Each blank cell must also follow from the row's own printed cells
            # (alive + dead = total; when the Total row shows every alert verified, validated + invalidated = total), so
            # the province rows confirm it independently of the Total. Exactly one reading is accepted; nothing is
            # written for the row itself (only suspects_today, which the Total row and the narrative must also give).
            toks = anomalies[0].split()
            tots = [t for t in splitn(tot_tokens) if okrow(t)]
            found = set()
            for T in tots:
                allver = T[3] + T[4] + T[5] + T[6] == T[2]
                for combo in itertools.product(*provcols):
                    tg = [T[j] - sum(c[j] for c in combo) for j in range(9)]
                    if not okrow(tg) or tg[0] + tg[1] != tg[2]: continue
                    for m in (8, 7):
                        for grp in splits(toks, m):
                            for miss in itertools.combinations(range(9), 9 - m):
                                pos = [j for j in range(9) if j not in miss]
                                if any(grp[i] != tg[p] for i, p in enumerate(pos)): continue
                                def own(j):   # the blank cell from the row's own printed cells
                                    if j in (0, 1, 2) and not ({0, 1, 2} - {j}) & set(miss):
                                        return tg[2] - tg[1 - j] if j < 2 else tg[0] + tg[1]
                                    if j in (3, 4, 5, 6) and allver and 2 not in miss and not ({3, 4, 5, 6} - {j}) & set(miss):
                                        return tg[2] - sum(tg[k] for k in (3, 4, 5, 6) if k != j)
                                    return None
                                if all(own(j) == tg[j] for j in miss):
                                    found.add((tuple(tg), miss, tuple(T)))
            log(f'ANOMALY (--accept-t3-row-anomaly, blank cells): row {anomalies[0]!r}; readings '
                f'{[(list(r), [j + 1 for j in mi]) for r, mi, _ in sorted(found)]}')
            gate(len(found) == 1, f'accepted anomaly: the row\'s printed cells fit exactly one reading ({len(found)})')
            if len(found) == 1:
                rw, mi, T = next(iter(found))
                pvv = {sum(c[3] + c[4] for c in combo) + rw[3] + rw[4] for combo in itertools.product(*provcols)}
                log(f'  blank column(s) {[j + 1 for j in mi]} = {[rw[j] for j in mi]} from the row\'s own cells; '
                    f'province rows validated {sorted(pvv)}, Total row {T[3]} + {T[4]} = {T[3] + T[4]}, narrative {narr}')
                gate(pvv == {T[3] + T[4]} and narr == T[3] + T[4],
                     'accepted anomaly: validated suspects confirmed by the Total row, the province rows and the narrative')
                vals = [T[3] + T[4]]; rel = [list(T)]
        gate(len(vals) == 1, f'accepted anomaly: validated suspects unique {vals}')
        colsum = rel[0] if len(vals) == 1 else None
    if colsum is None and not anomalies and accept_t3_row_anomaly and not inv_rule_accept:
        # Total-row anomaly (N°147: invalidated-alive 1452 vs Σ province rows 1450). Per-run maintainer decision.
        # Passes ONLY if the CSV-feeding value (validated suspects = vivants + décédés) is confirmed independently by
        # (a) every reading of the Total row, (b) the province rows' sum and (c) the narrative. Cells that feed no CSV
        # field may disagree; any disagreement on the validated cells still stops the run.
        pvs = {(sum(c[3] for c in combo), sum(c[4] for c in combo)) for combo in itertools.product(*provcols)}
        trs = [t for t in splitn(tot_tokens) if t[0] + t[1] == t[2] and t[7] <= t[3] + t[4]]
        tvs = {(t[3], t[4]) for t in trs}
        log(f'ANOMALY (Total row; --accept-t3-row-anomaly): province validated {sorted(pvs)}; Total-row validated {sorted(tvs)}; narrative {narr}')
        ok = len(pvs) == 1 and tvs == pvs and narr == sum(next(iter(pvs)))
        gate(ok, 'accepted Total-row anomaly: validated suspects confirmed by Total row, province sum and narrative independently')
        if ok:
            fails.remove(next(f for f in fails if f.startswith('Tableau 3 Total')))
            sums = [[sum(c[j] for c in combo) for j in range(9)] for combo in itertools.product(*provcols)]   # informational only
            best, psum = min(((t, ps) for t in trs for ps in sums), key=lambda x: sum(x[0][j] != x[1][j] for j in range(9)))
            diff = [j + 1 for j in range(9) if best[j] != psum[j]]
            log(f'  closest Total-row reading {best} vs Σ province rows {psum}: differs in column(s) {diff} (no CSV field)')
            a, b = next(iter(pvs)); colsum = [None, None, None, a, b, None, None, None, None]
    elif anomalies and accept_t3_row_anomaly and colsum is not None and not inv_rule_accept:
        gate(narr == colsum[3] + colsum[4], f'accepted row anomaly: validated suspects {colsum[3] + colsum[4]} == narrative {narr}')
    if zero_short:
        full = colsum is not None and colsum[0] is not None and t3_soft is None
        gate(full, f'short all-zero Tableau 3 row(s) {zero_short} of listed provinces read as 0: Total row = Σ other province rows in every column')
        if full: log(f'FLAG Tableau 3 short all-zero row(s) of provinces the narrative lists as transmitting read as 0 (Total row = Σ other rows in every column): {zero_short}')
    suspects = colsum[3] + colsum[4] if colsum else None
    if NCOL == 12:
        # Report columns (alerts carried over) and the alerts total: recorded against the narrative, never a stop (no CSV
        # field; standing rule from N°207, maintainer decision 18 Dec 2026).
        tr = [dict(zip(T3_COLS[12], c)) for c in splits(tot_tokens, 12)]
        tr = [d for d in tr if d['rep_v'] + d['rec_v'] == d['tot_v'] and d['rep_d'] + d['rec_d'] == d['tot_d']
              and d['val_v'] + d['val_d'] + d['inv_v'] + d['inv_d'] <= d['tot_v'] + d['tot_d']] or tr
        # only the Report / Reçues / Total alertes cells are recorded here: readings that agree on them are one reading
        tr = list({tuple(d[k] for k in ('rep_v', 'rep_d', 'rec_v', 'rec_d', 'tot_v', 'tot_d')): d for d in tr}.values())
        ma = re.search(r'(\d{1,3}(?: \d{3})*|\d+)\s*alertes ont été notifiées', flat)   # N°214: '4 724alertes'
        n_alerts = num(ma.group(1)) if ma else None
        if len(tr) == 1:
            d = tr[0]; tot, rec, repn = d['tot_v'] + d['tot_d'], d['rec_v'] + d['rec_d'], d['rep_v'] + d['rep_d']
            how = ('= Total alertes V + D (report + received)' if n_alerts == tot else '= received only (Reçues V + D)' if n_alerts == rec
                   else f'matches neither (Total alertes {tot}, Reçues {rec})')
            log(f'FLAG Tableau 3 Report columns (alerts carried over, no CSV field): Total row Report {d["rep_v"]} + {d["rep_d"]} = {repn}; '
                f'Reçues {d["rec_v"]} + {d["rec_d"]} = {rec}; Total alertes {d["tot_v"]} + {d["tot_d"]} = {tot}; '
                f'narrative {n_alerts} alertes notifiées {how}')
        else:
            log(f'FLAG Tableau 3 Report columns: Total row {" ".join(tot_tokens)} has {len(tr)} readings; narrative {n_alerts} alertes notifiées (recorded only)')
    if nd_provs: log(f'FLAG Tableau 3 provinces not reporting (all cells ND, excluded from the Total): {nd_provs}')
    # Single-cell rule (maintainer decision, N°138): a table-vs-narrative disagreement on a field that feeds
    # exactly one CSV cell (suspects_today, contact_tracing_pct) blanks that cell instead of holding the report,
    # provided both sides were parsed and it is the only such disagreement. All other gates stay hard.
    soft = [t3_soft] if t3_soft else []
    if t3_soft: pass
    elif suspects is not None and narr is not None and narr != suspects:
        soft.append(('suspects_today', f'Tableau 3 gives {suspects}, narrative gives {narr}'))
    else:
        gate(narr == suspects, f'suspects Tableau 3 {suspects} == narrative {narr}')
    mc = re.search(r'(?:proportion|taux) de suivi (?:de|au décours du [^,]*? était de) (\d+,\d)\s*%', flat)   # 'taux de suivi' from N°151
    if not mc:   # N°187: below Tableau 4, 'Le taux de suivi des contacts s’établit à 82,6 % dans les cinq provinces …'
        mc = re.search(r"[Tt]aux de suivi des contacts s['’]établit à (\d+,\d)\s*%", flat)
    narr_ct = pct(mc.group(1)) if mc else None
    # The key-messages box restates it ('Le taux de suivi des contacts recule à 88,1 % (31 923/36 218)', N°162; 'progresse,
    # passant de 79,7 % la veille à 84,8 %', N°160). Its two columns interleave, so take the first 'à nn,n %' within 160
    # characters after 'suivi des contacts'. Every printing must agree with the banner.
    # Commentary that describes a change between two rates ('dont le taux a haussé de 81,6 % à 82,2 %', N°208 'Défi
    # majeur') is not a printing of the day's rate (maintainer decision, 19 Dec 2026): a match whose 'à Y %' directly
    # follows 'de X %' is skipped.
    km_ct = [pct(m.group(1)) for m in re.finditer(r'suivi des contacts\b.{0,160}?\bà (\d+,\d) ?%', flat)
             if not re.search(r'\bde \d+(?:,\d+)? ?% à $', flat[max(0, m.start(1) - 40):m.start(1)])]
    others = sorted({v for v in km_ct if v != contact})
    # Maintainer decision (N°186, 18 Nov 2026): a report whose narrative has no contact-tracing sentence at all (no
    # 'proportion/taux de suivi de|au décours …' anywhere, no key-messages restatement) keeps the banner figure, flagged
    # as not cross-checked. A sentence that is present but unreadable or different is still the gate / single-cell rule.
    ct_silent = (narr_ct is None and not km_ct
                 and not re.search(r"(?:proportion|taux) de suivi (?:de|au décours)|taux de suivi des contacts s['’]établit", flat))
    if narr_ct is not None and (narr_ct != contact or others):
        soft.append(('contact_tracing_pct', f'banner gives {contact}, narrative gives {narr_ct}' + (f', key messages give {others}' if others else '')))
    elif ct_silent and contact is not None:
        log(f'FLAG contact_tracing_pct {contact} from the banner, not cross-checked: no narrative sentence')
        gate(True, f'contact tracing banner {contact} (no narrative sentence to check against)')
    else:
        gate(narr_ct == contact, f'contact tracing banner {contact} == narrative {narr_ct}' + (f' == key messages {sorted(set(km_ct))}' if km_ct else ''))
    gate(len(soft) <= 1, f'at most one single-cell table/narrative disagreement ({len(soft)}: {soft})')
    for field, why in soft:
        log(f'FLAG {field} left EMPTY: {why} (single-cell rule)')
        if field == 'suspects_today': suspects = None
        if field == 'contact_tracing_pct': contact = None
    # ND share rule (standing rule from 26 Oct 2026; applied without a flag). For each province Tableau 3 records as ND,
    # take its validated suspects (vivants + décédés) in the last earlier report where it has a printed row, as a share of
    # that report's national validated suspects (its Tableau 3 province rows summed, checked against its Total row); add
    # the shares. Under 5 %: keep suspects_today. 5 % or more: leave it empty. The dashboard's sus marker goes on every
    # report with an ND province either way.
    T3NAMES = r'Haut-Uélé|Bas-Uélé|Bas Uélé|Ituri|Nord-Kivu|Sud-Kivu|Sud Ubangi|Sud-Ubangi|Nord Ubangi|Nord-Ubangi|Tshopo'
    def t3_validated(path):
        """{province: validated suspects read cleanly from its own Tableau 3 row, or None} for one earlier report.
        None: ND, an all-zero row the transmission rule makes ND (or cannot decide: no named list), or a row with no
        unique consistent reading. No accept flag is ever applied here (standing rule, 3 Dec 2026)."""
        tx = '\n'.join(pg.extract_text() or '' for pg in pdfplumber.open(path).pages).replace('\u202f', ' ').replace('\xa0', ' ')
        LL = [l.strip() for l in tx.split('\n')]
        a = next(i for i, l in enumerate(LL) if l.startswith('Tableau 3'))
        b = next(i for i in range(a, len(LL)) if T3_END(LL[i]))
        TL = [table_norm(l) for l in LL[a:b]]   # same table spacing as the report being read
        trans = t3_transmitted(re.sub(r'\s+', ' ', tx))
        nc = t3_ncols(TL)
        if nc is None: return {}   # unknown header: no clean row, look further back
        t3_total_above(TL)
        t3_join_wrapped(TL)
        TL = TL[t3_first_row(TL):]
        out, tot = {}, []
        for k, l in enumerate(TL):
            if re.match(r'^Total(\s+\d|$)', l):
                blk = []
                for x in TL[k:]:   # the Total block: number lines and 'Total' / 'Général' only (N°187: prose follows it)
                    if blk and re.search(r'[A-Za-zÀ-ÿ]', re.sub(r'\b(?:Total|Général)\b', '', x)): break
                    if not re.fullmatch(r'\d{1,2}', x): blk.append(x)
                tot = re.findall(r'\d+', ' '.join(blk)); break
            mm = re.match(rf'^({T3NAMES})\s+(.*)$', l)
            if not mm: continue
            pv, tk = PROV[mm.group(1)], mm.group(2).split()
            if len(tk) == nc and tk.count('ND') >= nc - 2 and set(tk) <= {'ND', 'NA', '0'}: out[pv] = None; continue
            if 0 < len(tk) <= nc and set(tk) == {'0'}:   # all-zero row: the transmission rule, as for the report read
                out[pv] = None if trans is None else (0 if pv in trans else None); continue
            if nc in (9, 10) and len(tk) == nc and 'NA' in tk and all(re.fullmatch(r'\d+|NA', x) for x in tk) and tk[3].isdigit() and tk[4].isdigit():
                out[pv] = int(tk[3]) + int(tk[4]); continue      # every cell printed, NA = classification pending (N°159)
            vals = {c[3] + c[4] for c in splitn(tk, nc) if okrow(c)} if all(x.isdigit() for x in tk) else set()
            if not vals and all(x.isdigit() for x in tk):   # investigated-columns rule
                vals = {c[3] + c[4] for c in splitn(tk, nc, inv=False) if okcore(c)}
            out[pv] = vals.pop() if len(vals) == 1 else None   # no unique consistent reading: not clean, look further back
        return out
    def prior_pdf(name):
        """The earlier report's PDF by its source_pdf name: next to this PDF, in ./prior/, or fetched from insp.cd."""
        d = pdf_cache or os.path.join(os.path.dirname(os.path.abspath(pdf)), 'prior'); os.makedirs(d, exist_ok=True)
        for q in (os.path.join(os.path.dirname(os.path.abspath(pdf)), name), os.path.join(d, name)):
            if os.path.exists(q): return q
        import json as _j, urllib.request as _u
        sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
        from sitrep_build import http_get as get   # User-Agent (403 to urllib's default agent) and retries
        hits = _j.loads(get('https://insp.cd/wp-json/wp/v2/media?per_page=20&_fields=source_url&search=' + os.path.splitext(name)[0], 60))
        url = next(h['source_url'] for h in hits if os.path.basename(h['source_url']) == name)
        body = get(url, 120); assert body[:4] == b'%PDF', url
        q = os.path.join(d, name); open(q, 'wb').write(body); return q
    nd_share = []
    if nd_provs:
        earlier = {}
        for f in glob.glob(f'{REPO}/data/summary_sitrep*_????-??-??.csv') + glob.glob(f'{outdir}/summary_sitrep*_????-??-??.csv') \
                + glob.glob(f'{os.path.dirname(pdf)}/summary_sitrep*_????-??-??.csv'):
            k = int(re.search(r'summary_sitrep(\d+)_', f).group(1))
            if k < sitrep: earlier[k] = next(csv.DictReader(open(f, encoding='utf8')))
        # Standing rule (maintainer decision, 3 Dec 2026): the denominator is the earlier report's committed
        # suspects_today; the numerator is the ND province's own validated suspects in that report's Tableau 3, read
        # cleanly on its own row with no accept flag. If that report's suspects_today is empty, or the province's row is
        # ND or does not read cleanly, look back to the most recent earlier report where both hold. An earlier run's
        # accept flag is never re-applied.
        todo, share, cache = {PROV[x] for x in nd_provs}, 0.0, {}
        for k in sorted(earlier, reverse=True)[:30]:
            if not todo: break
            den = earlier[k]['suspects_today']
            if not den: continue
            try:
                if k not in cache: cache[k] = t3_validated(prior_pdf(earlier[k]['source_pdf']))
            except (ValueError, StopIteration, OSError) as e:
                gate(False, f'ND share rule: cannot read Tableau 3 of N°{k} ({e})'); todo = set(); break
            rows, nat = cache[k], int(den)
            for pv in sorted(todo):
                if rows.get(pv) is not None:
                    nd_share.append((pv, k, rows[pv], nat)); share += rows[pv] / nat; todo.discard(pv)
        gate(not todo, f'ND share rule: last report with a Tableau 3 row found for every ND province (missing {sorted(todo)})')
        for pv, k, v, nat in nd_share: log(f'  ND share: {pv} {v} of N°{k}\'s {nat} (its committed suspects_today) = {v / nat * 100:.2f} %')
        log(f'FLAG ND share rule: combined {share * 100:.2f} % -> ' + ('suspects_today KEPT' if share < 0.05 else 'suspects_today left EMPTY'))
        if share >= 0.05: suspects = None

    # enrich
    pop = {}
    with open(f'{REPO}/data/zones_sitrep051.csv') as f:
        for r in csv.DictReader(f): pop[r['zone']] = int(r['population_2024'])
    ALIAS = {'Gethy': 'Gety'}
    rows = []
    for z in zones:
        P = None if z['zone'] == 'A ventiler' else pop.get(ALIAS.get(z['zone'], z['zone']))
        rows.append([sitrep, rd, pd, status, z['zone'], z['province'],
                     '' if z['cases'] is None else z['cases'], z['deaths'], P or '',
                     '' if z['cfr'] is None else f"{z['cfr']:.1f}" if round(z['cfr'], 1) == z['cfr'] else z['cfr'],
                     '' if not P else round(z['cases'] / P * 100000, 1)])
    rows.sort(key=lambda r: (r[4] == 'A ventiler', -(r[6] if r[6] != '' else 0), r[4]))
    nopop = sum(1 for r in rows if r[4] != 'A ventiler' and r[8] == '')
    bad = [c for r in rows for c in r[6:] if c != '' and not re.fullmatch(r'-?\d+(\.\d+)?', str(c))]
    gate(not bad, f'all numeric cells parse cleanly {bad}')

    summ = [sitrep, rd, pd, provinces, zones_p1, td, '' if cfr_nat is None else f'{cfr_nat:.1f}', '' if isolation is None else isolation, recovered, '' if suspects is None else suspects,
            '' if contact is None else f'{contact:.1f}', fname]
    log('\nsummary:', summ)
    log(f'zone rows: {nz} + A ventiler = {len(rows)}; zones without population: {nopop}')
    log(f'national cases {tc}; isolation {isolation}; recovered {recovered}')

    def dump(header, rs):
        b = io.StringIO(); w = csv.writer(b, lineterminator='\n'); w.writerow(header); w.writerows(rs); return b.getvalue()
    S_H = 'sitrep_number,report_date,publication_date,provinces,zones,confirmed_deaths,fatality_rate_pct,patients_in_isolation,recovered_patients,suspects_today,contact_tracing_pct,source_pdf'.split(',')
    Z_H = 'sitrep_number,report_date,publication_date,status,zone,province,confirmed_cases,confirmed_deaths,population_2024,zone_cfr_pct,cases_per_100k'.split(',')
    outs = {f'summary_sitrep{sitrep}_{pd}.csv': dump(S_H, [summ]), f'zones_sitrep{sitrep}_{pd}.csv': dump(Z_H, rows)}
    if fails:
        log(f'\n*** {len(fails)} GATE(S) FAILED — nothing written')
        return dict(fails=fails, outs=outs, written=[], sitrep=sitrep, summary=summ)
    written = []
    for n, c in outs.items():
        p = os.path.join(outdir, n)
        if os.path.exists(p):
            same = open(p, encoding='utf8').read() == c
            log(('identical, no-op: ' if same else 'DIFFERS from existing (re-published?): ') + p)
            if same: continue
        if write:
            open(p, 'w', encoding='utf8', newline='').write(c); written.append(p); log('wrote', p)
        else:
            log('dry run, not written:', n)
    return dict(fails=fails, outs=outs, written=written, sitrep=sitrep, summary=summ)


def main(argv):
    args, opts, i = [], {}, 0
    while i < len(argv):
        a = argv[i]
        if a in ('--title-number', '--today', '--pdf-cache'): opts[a] = argv[i + 1]; i += 2; continue
        if a.startswith('--'): opts[a] = True; i += 1; continue
        args.append(a); i += 1
    unknown = set(opts) - {'--write', '--title-number', '--today', '--pdf-cache', '--accept-t3-row-anomaly'}
    if len(args) != 2 or unknown:
        sys.exit(__doc__ + (f'\nunknown option(s): {sorted(unknown)}' if unknown else ''))
    r = ingest(args[0], args[1], write='--write' in opts, title_no=opts.get('--title-number'),
               today=dt.date.fromisoformat(opts['--today']) if '--today' in opts else None,
               pdf_cache=opts.get('--pdf-cache'), accept_t3_row_anomaly='--accept-t3-row-anomaly' in opts)
    return 1 if r['fails'] else 0


if __name__ == '__main__':
    sys.exit(main(sys.argv[1:]))
