"""Regression test for tools/sitrep_ingest.py and tools/sitrep_build.py.

    uv run --with pdfplumber --python 3.12 python -I tools/test_sitrep_ingest.py [--pdf-dir DIR] [N ...]

First checks the file-name reader (status, number, date) over every file-name form the skill lists. Then re-parses
committed SitReps and checks that the CSVs the parser produces are byte-identical to the committed ones in
data/, and that every report a maintainer decision covers fails exactly the gates that decision names (and still
produces the committed CSVs). Then rebuilds the dashboard artefacts of N°131 onward (reports on the dashboard) and compares them with the
committed config and data/ mirrors (tools/sitrep_build.py check).

PDFs are fetched from insp.cd at test time by the committed source_pdf name and cached in --pdf-dir (default:
$SITREP_PDF_DIR or <tmp>/sitrep_pdfs). No PDF is committed. Exit status 0 only if everything matches.

When a new layout breaks the parser, the attended session that fixes it adds that report to CASES below.
"""
import csv, datetime as dt, glob, os, re, sys, tempfile

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import sitrep_ingest as si
import sitrep_build as sb

REPO = si.REPO
ACCEPT_T3 = 'accept-t3-row-anomaly'

# Each committed report from N°126 is re-parsed. N°116–125 are not: they came from the N°116–130 backfill, written to
# other conventions (CFR rounded to one decimal, older Tableau 3 and narrative layouts) and are not parser output.
# Entries below name the layout cases and maintainer decisions a report exercises; reports not listed must pass every
# gate with no flag.
CASES = {
    127: dict(case='new zone Dungu announced only in older wording: gate 8 stops (step 9)',
              fails=["every zone name is already known or announced as new in this report (unknown: ['Dungu']; announced: [])"]),
    128: dict(case='Sud-Ubangi ND with a 0 cell (ND share rule)'),
    131: dict(case="health zone 'Tshopo' inside Tshopo province; duplicate post"),
    136: dict(case='Tableau 3 row with a blank cell (Nord-Kivu)', flags=[ACCEPT_T3]),
    138: dict(case='single-cell rule: suspects_today empty (table 347, narrative 334). Full-width all-zero Haut-Uélé row and no named list of transmitting provinces: under the transmission rule (1 Dec 2026) the parser stops; committed CSVs '
                   'unchanged (suspects already empty), open item in the skill',
              fails=["all-zero Tableau 3 row Haut-Uélé '0 0 0 0 0 0 0 0 0': the narrative names no transmitting provinces to decide it by"]),
    139: dict(case="'1er octobre' report date"),
    140: dict(case="Tableau 1 Total numbers above 'Total'; Tshopo row received != alive + dead; 'A ventiler AN'; "
                   "Boma / Mangbetu wrapped name", flags=[ACCEPT_T3]),
    141: dict(case='new-zone callout overprinted on the banner (glyph-size reader)'),
    143: dict(case="'N°143 /MVE' header space; short Sud-Ubangi Tableau 3 row", flags=[ACCEPT_T3]),
    144: dict(case="'-2' WordPress filename suffix"),
    147: dict(case='inconsistent Tableau 3 Total row (non-CSV column); Dakwa announced; Ituri ND (ND share rule)',
              flags=[ACCEPT_T3]),
    148: dict(case="'NA!' CFR cell in the A ventiler row; Sud-Ubangi ND kept (ND share rule)"),
    149: dict(case='Ituri + Sud-Ubangi ND, suspects empty (ND share rule)'),
    150: dict(case='held: banner and Tableau 1 one case below Tableau 2 (never ingested)', held=True,
              fails=['Haut-Uele: Tableau 1 (new,cases,deaths) == Tableau 2 subtotal',
                     'banner cases/deaths 9065/4381 == Total 9066/4381', 'Tableau 1 Total == Tableau 2 Total']),
    151: dict(case="new-cases figure on the 'Total n/m' line"),
    153: dict(case="'612(15,3 %)' suspects narrative"),
    154: dict(case="narrative names five transmitting provinces without Sud-Ubangi, whose Tableau 3 row has data "
                   "('98 0 98 1 0 97 0 1 0', inside the narrative's 3 779 alerts): under the transmission rule (1 Dec 2026) a data "
                   "row for an unlisted province is a stop; committed CSVs unchanged (suspects 545), open item in the skill",
              fails=["every Tableau 3 row with data is a province the narrative lists as transmitting (not listed: ['Sud Ubangi'])"]),
    155: dict(case='eighth province Nord Ubangi; Wapinda announced with the province'),
    157: dict(case='page number inside the Tableau 3 Total block'),
    158: dict(case="'20octobre 2026' publication date"),
    159: dict(case="Tableau 3 Total above 'Total Général'; NA cells in the Nord-Ubangi row. Its Total row prints received "
                   "3 856 against the rows' 3 795, so the parser stops; the committed summary (663) was accepted by hand",
              compare=['zones'],
              fails=['Tableau 3 Total None: unique 9-column split = Σ province rows (7 rows, 0 short/inconsistent: [])',
                     'suspects Tableau 3 None == narrative 663']),
    160: dict(case="Tableau 1 Total row on the line above a bare 'Total'; gate 3 one-off (Nord-Kivu 16/34, Total 63/167)",
              fails=['Nord-Kivu: zone rows 17 == Tableau 1 zones touchées 16',
                     'zone rows 66 == page-1 zones 66 == Σ province zones touchées']),
    161: dict(case="gate 3 one-off (Nord-Kivu 16/34, Total 63/167); '1/11(9,1%)'",
              fails=['Nord-Kivu: zone rows 17 == Tableau 1 zones touchées 16',
                     'zone rows 66 == page-1 zones 66 == Σ province zones touchées']),
    162: dict(case='filename carries 163; gate 3 one-off (Bas-Uélé 3/11); contact tracing empty (key messages 88.1)',
              title=162,
              fails=['Bas-Uele: zone rows 4 == Tableau 1 zones touchées 3',
                     'zone rows 66 == page-1 zones 66 == Σ province zones touchées']),
    163: dict(case="split denominator '66/17 8(37,1%)'; ND share 5.46 % -> suspects empty"),
    164: dict(case='banner isolation cell blank; Tableau 2 header garbled; Ituri ND',
              fails=['banner isolation cell is printed and well-formed (None)']),
    165: dict(case='Tableau 2 header garbled; Nord-Ubangi ND kept'),
    166: dict(case="banner isolation printed '9 36'; '66/178(37,1%)'",
              fails=["banner isolation cell is printed and well-formed ('9 36')"]),
    167: dict(case="Yakoma unannounced (maintainer decision); 'Zone de / santé' header split; '2/11(18,2%)'",
              fails=["every zone name is already known or announced as new in this report (unknown: ['Yakoma']; announced: [])"]),
}
CASES[169] = dict(case="Tableau 1 Ituri '3 769 *' footnote marker; Tableau 3 tenth column (suspects non investigués); "
                      "Tableau 3 Total above 'Total' / 'Général'; Ituri data harmonisation (restatement), no A ventiler row. "
                      "The 1 Nov run crashed on its file name ('N_169', dashes in the date)")
CASES[170] = dict(case="Tableau 3 tenth column; A ventiler row back (493): N°169's harmonisation is not carried forward")
# N°176 / N°177: Tableau 1 Total with the zone cell alone above 'Total <numbers>' (N°176 also puts the new-cases figure
# on a bare line below). Tableau 3 under the investigated-columns rule (standing rule from N°176, maintainer decision
# 11 Nov 2026): suspects_today is the validated count; investigated / not-investigated cells feed no CSV field.
CASES[176] = dict(case="Tableau 1 zone cell above 'Total 10879 5302 48,7%', new cases '76' below; investigated-columns "
                       "rule (321 of 4 176 alerts not yet verified, 'non investigués' 262 vs narrative 100 %); Bas-Uélé "
                       "row validated + invalidated 119 > received 114 (accepted, maintainer decision 11 Nov 2026)",
                  flags=[ACCEPT_T3])
CASES[177] = dict(case="Tableau 1 zone cell above 'Total 41 10 920 5 323 48,7%'; nine-column Tableau 3 under a bare "
                       "'Total' header line; investigated-columns rule (investigated 461 vs validated 457)")
CASES[180] = dict(case="Tableau 3 province names wrap around their number lines ('Haut-' / numbers / 'Uélé', 'Nord' / numbers / 'Ubangi')")
CASES[181] = dict(case="Watsa new but not named as new (maintainer decision, 16 Nov 2026); Haut-Uélé ND row wrapped around "
                       "its name; single-cell rule on Tableau 3's validated cells (rows 365 + 159 = 524, Total and narrative "
                       "525): suspects empty; Sud-Ubangi '12 0 12 0 0 11 0 1 0' (investigated-columns rule)",
                  fails=["every zone name is already known or announced as new in this report (unknown: ['Watsa']; announced: [])"])
CASES[182] = dict(case="transmission rule: Haut-Uélé '0 0 0' left out of the narrative's list -> ND, share 23 of N°180's 563 (4.09 %, N°181 ND and not reconciled, skipped) -> suspects kept (read as 0 under the 16 Nov rule; corrected 1 Dec 2026)")
CASES[183] = dict(case="Tableau 3 name halves with the first half on the number line ('Haut- 82 1 83 …' / 'Uélé')")
CASES[184] = dict(case="transmission rule: Nord-Ubangi '0 0 0 0' not listed -> ND, share 0 of N°183's 612 -> suspects kept (corrected 1 Dec 2026)")
CASES[185] = dict(case="Tableau 2 zone footnote marker 'Lubunga 1 2** 200,0% 0 0 2 2' ('**En cours d’harmonisation'): "
                       "deaths > cases accepted while footnoted (standing rule, 18 Nov 2026); Haut-Uélé '0 0 0 0' not listed -> ND, share 16 of N°184's 394 (4.06 %) -> suspects kept")
CASES[186] = dict(case="no contact-tracing sentence in the narrative: banner 81.6 kept, not cross-checked (maintainer decision, 18 Nov 2026); Lubunga 2 -> 0 deaths without the footnote, a correction (Tshopo 35 -> 33); Haut-Uélé '0 0 0 0' not listed -> ND (4.06 %)")
CASES[187] = dict(case="Tableau 3 runs straight into the alerts paragraph and Tableau 4 (figures moved above it); contact "
                       "tracing reworded below Tableau 4 ('Le taux de suivi des contacts s’établit à 82,6 %'); Haut-Uélé '0 0 0 0' not listed -> ND (4.06 %)")
CASES[188] = dict(case="Tableau 3 ends at 'Tableau 4'; 'taux de suivi des contacts s’établit à 79,2 %'")
CASES[189] = dict(case="transmission rule: Haut-Uélé '0 0 0 0' not listed -> ND, share 23 of N°188's 527 (4.36 %) -> suspects kept")
CASES[190] = dict(case="transmission rule: Haut-Uélé '0 0 0 0' not listed -> ND (4.36 %) -> suspects kept")
CASES[191] = dict(case="Tableau 2 'A ventiler 0 493 #DIV/0! 0': the '#DIV/0!' CFR cell read as NA on the A ventiler row only; "
                       "its 493 deaths reconcile with Ituri's subtotal (3804)")
CASES[192] = dict(case="new zone announced as 'Une nouvelle zone de santé (Kibirizi, Nord-Kivu) a été touchée' "
                       "(zone and province in brackets); Kibirizi 1 / 1, Nord-Kivu 18/34, page 1 69 sur 178")
CASES[193] = dict(case="short all-zero Tableau 3 row 'Nord Ubangi 0 0 0 0 0' of a province the narrative lists as transmitting: read as 0 (Total = Σ other rows in every column); isolation 1161 as printed (2124 in N°192)")
CASES[198] = dict(case="transmission rule: Nord-Kivu '0 0 0 0' not listed -> ND, share 282 of N°197's 529 (53.31 %) -> suspects_today empty (263 under the 16 Nov rule; corrected 1 Dec 2026)")
CASES[199] = dict(case="Tableau 3 'Ituri 1 506 1506 149 1 357 0 149 68': two blank cells (deceased alerts, validated deceased); the printed cells fit one reading, blanks 0 from the row's own sums; suspects 342 = Total row = province rows = narrative. --accept-t3-row-anomaly for N°199 only (maintainer decision, 1 Dec 2026)", flags=[ACCEPT_T3])
CASES[197] = dict(case="Tableau 1 'Haut-Uélé 3 576 244 42,4 % 8/13 (61,5 %)': space before '%' (table spacing normalised in "
                       "every table: '%', parentheses, the '/' of zone counts); 'corrigee' file name")
CASES[200] = dict(case="page-1 sidebar labels split across lines ('8 Provinces' … 'touchées', '69 Zones de' … 'santé touchées'); "
                       "Sud-Ubangi '0 0 0 0' not listed -> ND; ND share look-back (3 Dec 2026): 2 of N°199's committed 342 = 0.58 % "
                       "-> suspects 557 kept (N°199's own accept flag never re-applied)")
CASES[201] = dict(case="page-1 labels split across lines; 'PEC_corrigee' file name; Tableau 4 prints Bas-Uélé and Sud-Ubangi ND")
CASES[202] = dict(case="page-1 zone label shares its line with narrative text ('69 Zones de au test de contrôle à la MVE.' / "
                       "'santé touchées'): label words found in order on page 1; 'corrige_sources-1' file name; stray '(1197)' "
                       "under the banner isolation cell (1194 read); Tableau 4 prints Bas-Uélé and Sud-Ubangi ND")
CASES[203] = dict(case="Tableau 3 prints each province name on its own line above its number line ('Haut-Uélé' / "
                       "'51 3 54 13 3 38 0 16 11'): name and numbers joined (side decided once per table from the first "
                       "lone name); suspects 449 = Total row = narrative; stray '(1197)' under the banner isolation cell (1117 read)")
CASES[204] = dict(case="Tableau 3 province names on their own line above their numbers, as N°203; Tableau 4 prints Bas-Uélé and Sud-Ubangi ND")
CASES[206] = dict(case="banner labels printed as stacked lines (label-position reader: 12840 / 6384 / 49,7% / 970 / 3612 / "
                       "75,0%); Tableau 3 Total label split 'Total Géné-' / 'ral' read as one Total row (formatting only, maintainer "
                       "decision 18 Dec 2026); validated 219 + 142 = narrative 361")
CASES[207] = dict(case="Tableau 3 columns mapped from the header text: 12 cells, two leading Report columns (alerts carried over, no "
                       "CSV field) and Total alertes V/D; 'Total Général <numbers>' on one line; narrative 4400 alerts = Total "
                       "alertes 4262 + 138 = Report 324 + Reçues 4076 (recorded); validated 366 + 133 = narrative 499")
CASES[208] = dict(case="'Défi majeur' change commentary 'de 81,6 % à 82,2 %' is not a printing of the day's rate (maintainer "
                       "decision 19 Dec 2026): contact tracing 81,6 (banner = narrative = Tableau 4); suspects_today empty "
                       "(Tableau 3 validated 482 + 172 = 654 vs narrative 566, single-cell rule)")
CASES[213] = dict(case="Tableau 3 ends at a mid-line 'Tableau 4. Situation du suivi' caption; Wapinda (Nord-Ubangi) 6 / 1 -> 7 / 2 "
                       "with 24 h cells 0, accepted as printed (maintainer decision 19 Dec 2026, as Yakoma at N°167)")
CASES[214] = dict(case="no 'Tableau 4' caption extracted: Tableau 3 ends at 'Province Contacts sous suivi'; header splits "
                       "'transféré' / 's'; narrative '4 724alertes'")
CASES[217] = dict(case="banner CFR label printed 'LÉTALITÉ' (accents ignored when matching labels); duplicate upload '-1' identical")
FIRST = 126
# Committed reports deliberately left out of the dashboard series (maintainer decisions): no D.nat2 / D.national /
# national_timeseries.csv row, one break row in the per-zone series.
DASHBOARD_EXCLUDED = {169: 'Ituri harmonisation not carried forward by N°170 (maintainer decision, 2 Nov 2026)'}
HELD_PDF = {150: 'SitRep_MVEBDB_150_11_10_2026.pdf'}
HELD_DATES = {150: '2026-10-14'}

# File names: the skill's step-3 table, other forms seen on insp.cd, and N°168 / N°169 (status, number, date).
D_ = lambda s: dt.date.fromisoformat(s)
FILENAMES = [
    ('SitRep_MVEBDB_101_23_08_2026.pdf', 'final', 101, D_('2026-08-23')),
    ('Draft_SitRep_MVE_RDC_N°055_08_07_2026.pdf', 'provisional', 55, D_('2026-07-08')),
    ('Draft2_SitRep_MVE_RDC_N°054_07_07_2026.pdf', 'provisional', 54, D_('2026-07-07')),
    ('Draft-1-SitRep_MVE_RDC_N°040_23_06_2026.pdf', 'provisional', 40, D_('2026-06-23')),
    ('Daft-SitRep_MVE_RDC_N18_01_06_2026_JO_PA-Final-1.pdf', 'provisional', 18, D_('2026-06-01')),
    ('Draft-Final-SitRep_MVE_RDC_N°037_20_06_2026.pdf', 'provisional', 37, D_('2026-06-20')),
    ('SitRep_MVE_RDC_N_64_17-07-2026_OKK.pdf', 'final', 64, D_('2026-07-17')),
    ('Final-SitRep_MVE_RDC_N°044_27_06_2026.pdf', 'final', 44, D_('2026-06-27')),
    ('100.pdf', 'unknown', 100, None), ('99.pdf', 'unknown', 99, None), ('97-1.pdf', 'unknown', 97, None),
    ('85.pdf', 'unknown', 85, None),
    ('SitRep_MVE_RDC_20260701_OK.pdf', 'final', None, D_('2026-07-01')),
    ('SitRep_MVE_RDC_N_63_16-07-2026_Final.pdf', 'final', 63, D_('2026-07-16')),
    ('SitRep_MVE_RDC_N_081_03_08_2026_VF.pdf', 'final', 81, D_('2026-08-03')),
    ('SitRep_MVE_RDC_N_080_02-08-2026.pdf', 'final', 80, D_('2026-08-02')),
    ('SitRep_MVEBDB_144_05_10_2026-2.pdf', 'final', 144, D_('2026-10-05')),
    ('SITREP_MVEBDB_159_20_10_2026.pdf', 'final', 159, D_('2026-10-20')),
    ('SITREP_MVEBDB_163_23_10_2026.pdf', 'final', 163, D_('2026-10-23')),     # N°162's file: the name says 163
    ('SitRep_MVEBDB_166_27_10_2026_VF.pdf', 'final', 166, D_('2026-10-27')),
    ('final_draft_SitRep_MVEBDB_168_29_10_2026.pdf', 'provisional', 168, D_('2026-10-29')),
    ('final_draft_SitRep_MVE_RDC_N_169_30-10-2026.pdf', 'provisional', 169, D_('2026-10-30')),
    ('final_draft_SitRep_MVE_RDC_N_170_31-10-2026.pdf', 'provisional', 170, D_('2026-10-31')),
    ('SitRep_MVE_RDC_N176_06-11-2026_vf.pdf', 'final', 176, D_('2026-11-06')),
    ('SitRep_MVE_RDC_N177_07-11-2026_final_corrige.pdf', 'final', 177, D_('2026-11-07')),
    ('SitRep_MVE_RDC_N178_08-11-2026_corrige.pdf', 'final', 178, D_('2026-11-08')),
    ('SitRep_N179_09-11-2026_corrige.pdf', 'final', 179, D_('2026-11-09')),
    ('SitRep_N180_10-11-2026_corrige-1.pdf', 'final', 180, D_('2026-11-10')),
    ('SitRep_N181_11-11-2026_corrige_2.pdf', 'final', 181, D_('2026-11-11')),
    ('SitRep_N182_12-11-2026_corrige.pdf', 'final', 182, D_('2026-11-12')),
    ('SitRep_N183_13-11-2026_corrige-VF.pdf', 'final', 183, D_('2026-11-13')),
    ('SitRep_N184_14-11-2026_VF.pdf', 'final', 184, D_('2026-11-14')),
    ('SitRep_N185_15-11-2026_VF-2.pdf', 'final', 185, D_('2026-11-15')),
    ('SitRep_N186_16-11-2026_VF-1.pdf', 'final', 186, D_('2026-11-16')),
    ('SitRep_N187_17-11-2026_corrige_VF.pdf', 'final', 187, D_('2026-11-17')),
    ('SitRep_N188_18-11-2026_corrige_VF.pdf', 'final', 188, D_('2026-11-18')),
    ('SitRep_N189_19-11-2026_corrige_VF.pdf', 'final', 189, D_('2026-11-19')),
    ('SitRep_N190_20-11-2026_corrige_VF-1.pdf', 'final', 190, D_('2026-11-20')),
    ('SitRep_N191_21-11-2026_corrige_VF-1-1.pdf', 'final', 191, D_('2026-11-21')),
    ('SitRep_N192_22-11-2026_corrige_VF.pdf', 'final', 192, D_('2026-11-22')),
    ('SitRep_N193_23-11-2026_corrige_VF.pdf', 'final', 193, D_('2026-11-23')),
    ('SitRep_N194_24-11-2026_corrige_VF.pdf', 'final', 194, D_('2026-11-24')),
    ('SitRep_N195_25-11-2026_corrige_VF.pdf', 'final', 195, D_('2026-11-25')),
    ('SitRep_N196_26-11-2026_corrige_VF.pdf', 'final', 196, D_('2026-11-26')),
    ('SitRep_N197_27-11-2026_corrigee_VF.pdf', 'final', 197, D_('2026-11-27')),
    ('SitRep_N198_28-11-2026_corrige_VF-2.pdf', 'final', 198, D_('2026-11-28')),
    ('SitRep_N199_29-11-2026_corrige_VF.pdf', 'final', 199, D_('2026-11-29')),
    ('SitRep_N200_30-11-2026_corrige_VF.pdf', 'final', 200, D_('2026-11-30')),
    ('SitRep_N201_01-12-2026_PEC_corrigee_VF.pdf', 'final', 201, D_('2026-12-01')),
    ('SitRep_N202_02-12-2026_corrige_sources-1.pdf', 'final', 202, D_('2026-12-02')),
    ('SitRep_N203_03-12-2026_corrige.pdf', 'final', 203, D_('2026-12-03')),
    ('SitRep_N204_04-12-2026_corrige_VF.pdf', 'final', 204, D_('2026-12-04')),
    ('SitRep_N205_05-12-2026_corrige_VF.pdf', 'final', 205, D_('2026-12-05')),
    ('SitRep_N206_06-12-2026_VF-1.pdf', 'final', 206, D_('2026-12-06')),
    ('SitRep_N207_07-12-2026_VF.pdf', 'final', 207, D_('2026-12-07')),
    ('SitRep_MVEBDB_208_08_12_2026-1-1.pdf', 'final', 208, D_('2026-12-08')),
    ('SitRep_N209_09-12-2026_VF.pdf', 'final', 209, D_('2026-12-09')),
    ('SitRep_N209_09-12-2026_VF-1.pdf', 'final', 209, D_('2026-12-09')),
    ('SitRep_N210_10-12-2026_VF.pdf', 'final', 210, D_('2026-12-10')),
    ('SitRep_N211_11-12-2026_corrige_VF.pdf', 'final', 211, D_('2026-12-11')),
    ('SitRep_N212_12-12-2026_VF.pdf', 'final', 212, D_('2026-12-12')),
    ('SitRep_N213_13-12-2026_VF.pdf', 'final', 213, D_('2026-12-13')),
    ('SitRep_N214_14-12-2026_VF.pdf', 'final', 214, D_('2026-12-14')),
    ('SitRep_N215_15-12-2026_VF.pdf', 'final', 215, D_('2026-12-15')),
    ('SitRep_N216_16-12-2026_VF.pdf', 'final', 216, D_('2026-12-16')),
    ('SitRep_N217_17-12-2026.pdf', 'final', 217, D_('2026-12-17')),
    ('SitRep_N217_17-12-2026-1.pdf', 'final', 217, D_('2026-12-17')),
]


def test_filenames():
    bad = []
    for name, status, number, date in FILENAMES:
        got = si.filename_info(name)
        if (got['status'], got['number'], got['date']) != (status, number, date):
            bad.append(f"{name}: got {got['status']}, {got['number']}, {got['date']}; expected {status}, {number}, {date}")
    print(f"{'PASS' if not bad else 'FAIL'}  file-name reader: {len(FILENAMES) - len(bad)}/{len(FILENAMES)} names")
    for b in bad: print('        ' + b)
    return bad


def committed():
    out = {}
    for f in glob.glob(f'{REPO}/data/summary_sitrep*_????-??-??.csv'):
        n = int(re.search(r'summary_sitrep(\d+)_', f).group(1))
        if n >= FIRST: out[n] = next(csv.DictReader(open(f, encoding='utf8')))
    return out


def run_ingest(n, summ, pdf_dir, tmp):
    c = CASES.get(n, {})
    name = summ['source_pdf'] if summ else HELD_PDF[n]
    pub = summ['publication_date'] if summ else HELD_DATES[n]
    pdf = sb.fetch_pdf(name, pdf_dir)
    logs = []
    r = si.ingest(pdf, tmp, write=False, title_no=c.get('title', n), pdf_cache=pdf_dir,
                  today=dt.date.fromisoformat(pub) + dt.timedelta(days=1),
                  accept_t3_row_anomaly=ACCEPT_T3 in c.get('flags', []), log=lambda *a: logs.append(' '.join(map(str, a))))
    problems = []
    if sorted(r['fails']) != sorted(c.get('fails', [])):
        problems.append(f"gates failed {r['fails']}, expected {c.get('fails', [])}")
    if any(f.startswith('parser error') for f in r['fails']): problems.append('the parser crashed instead of failing a gate')
    if r['written']: problems.append(f"wrote files in a dry run: {r['written']}")
    if not c.get('held'):
        for fname, text in r['outs'].items():
            kind = fname.split('_')[0]
            if kind not in c.get('compare', ['summary', 'zones']): continue
            path = f'{REPO}/data/{fname}'
            if not os.path.exists(path): problems.append(f'{fname}: no committed file'); continue
            ref = open(path, encoding='utf8', newline='').read()
            if ref != text:
                diff = [(a, b) for a, b in zip(ref.splitlines(), text.splitlines()) if a != b][:2]
                problems.append(f'{fname} differs ({len(ref.splitlines())} vs {len(text.splitlines())} lines): {diff}')
    return problems, logs


def main(argv):
    pdf_dir = os.environ.get('SITREP_PDF_DIR') or os.path.join(tempfile.gettempdir(), 'sitrep_pdfs')
    if '--pdf-dir' in argv:
        i = argv.index('--pdf-dir'); pdf_dir = argv[i + 1]; del argv[i:i + 2]
    only = {int(a) for a in argv}
    reports = committed()
    ns = sorted(set(reports) | set(HELD_PDF))
    if only: ns = [n for n in ns if n in only]
    tmp = tempfile.mkdtemp(prefix='sitrep_test_')
    failed = []
    name_bad = test_filenames()
    print()
    print(f'Re-parsing {len(ns)} report(s); PDFs in {pdf_dir}\n')
    for n in ns:
        c = CASES.get(n, {})
        try:
            problems, logs = run_ingest(n, reports.get(n), pdf_dir, tmp)
        except Exception as e:                       # a crash is a failure, never a skip
            problems, logs = [f'{type(e).__name__}: {e}'], []
        what = ('not ingested, stops at the expected gates' if c.get('held') else
                'expected stop, CSVs match' if c.get('fails') else 'all gates pass, CSVs byte-identical')
        print(f"{'PASS' if not problems else 'FAIL'}  N°{n:<4} {what}" + (f"  [{c['case']}]" if c.get('case') else ''))
        for p in problems: print('        ' + p)
        if problems: failed.append(n)
    _, _, D = sb.load_config()
    on_dashboard = {int(r['s']) for r in D['nat2']}
    live = int(D['nat2'][-1]['s'])
    bad = []
    print('\nDashboard exclusions:')
    for n in sorted(reports):
        if n < FIRST or n > live: continue          # backfill era; ingested but not yet on the dashboard
        if n in DASHBOARD_EXCLUDED:
            ok = n not in on_dashboard and n not in {int(r[0]) for r in D['national']}
            print(f"{'PASS' if ok else 'FAIL'}  N°{n:<4} in data/ but left out of the dashboard series  [{DASHBOARD_EXCLUDED[n]}]")
            if not ok: bad.append(f'N°{n} is on the dashboard but should be excluded')
        elif n not in on_dashboard:
            print(f'FAIL  N°{n:<4} in data/ but missing from the dashboard series'); bad.append(f'N°{n} missing from the dashboard')
    bns = [n for n in ns if n >= 131 and n in reports and n in on_dashboard]
    print(f'\nDashboard artefacts (sitrep_build.py check, {len(bns)} report(s)):')
    bad += sb.check(bns, pdf_dir) if bns else []
    print(f"\nfile names {len(FILENAMES) - len(name_bad)}/{len(FILENAMES)}; {len(ns) - len(failed)}/{len(ns)} ingest case(s) pass"
          + (f'; FAILED: {failed}' if failed else '') + f"; {len(bad)} dashboard artefact difference(s)" + (f': {bad}' if bad else ''))
    return 1 if failed or bad or name_bad else 0


if __name__ == '__main__':
    sys.exit(main(sys.argv[1:]))
