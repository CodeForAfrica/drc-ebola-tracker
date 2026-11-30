import { useEffect, useState } from 'react';
import { AlertTriangle, Moon, Sun } from 'lucide-react';
import { LATEST, dateShort, dateLong, EWS_UPDATES } from '@/lib/data';
import { L, useLang, type Lang } from '@/lib/i18n';
import { Microbe } from '@/components/Brand';

export const ROUTES = [
  ['map', 'Map'],
  ['briefing', 'Briefing'],
  ['trends', 'Trends'],
  ['countries', 'Countries'],
  ['facilities', 'Facilities'],
  ['early-warning', 'Early warning'],
  ['methods', 'Data & methods'],
] as const;
export type Route = (typeof ROUTES)[number][0];

const NAV: Record<Route, [string, string]> = {
  map: ['Map', 'Carte'],
  briefing: ['Briefing', 'Récit'],
  trends: ['Trends', 'Tendances'],
  countries: ['Countries', 'Pays'],
  facilities: ['Health facilities', 'Établissements de santé'],
  'early-warning': ['Early warning', 'Alerte précoce'],
  methods: ['Data & methods', 'Données et méthodes'],
};

/* Early-warning nav badge: counts genuinely-unseen updates — zones escalated to
   alert/critical since the previous SitRep, and press releases on the latest date.
   Per-category "seen" dates in localStorage clear the badge once the page is opened
   and only bring it back when the SitRep or a press release is actually newer. */
function useEwsBadge(route: Route) {
  const U = EWS_UPDATES;
  const read = (k: string) => { try { return localStorage.getItem(k); } catch { return null; } };
  const [seen, setSeen] = useState(() => ({ ews: read('ews-seen-asof'), news: read('ews-seen-news') }));
  useEffect(() => {
    if (route !== 'early-warning') return;
    try { localStorage.setItem('ews-seen-asof', U.ewsAsof); if (U.newsAsof) localStorage.setItem('ews-seen-news', U.newsAsof); } catch { /* storage may be blocked */ }
    setSeen({ ews: U.ewsAsof, news: U.newsAsof });
  }, [route, U.ewsAsof, U.newsAsof]);
  const escal = seen.ews !== U.ewsAsof ? U.escalated.length : 0;
  const press = U.newsAsof && seen.news !== U.newsAsof ? U.newReleaseCount : 0;
  return { count: escal + press, escal, press };
}

export function TopNav({ route, go }: { route: Route; go: (r: Route) => void }) {
  const [theme, setTheme] = useState(() => document.documentElement.dataset.theme || 'light');
  const { lang, setLang } = useLang();
  const badge = useEwsBadge(route);
  useEffect(() => {
    document.documentElement.dataset.theme = theme;
    try { localStorage.setItem('theme', theme); } catch { /* storage may be blocked */ }
  }, [theme]);
  return (
    <header className="sticky z-[1000] border-b border-rule bg-paper/95 backdrop-blur" style={{ top: 'env(safe-area-inset-top, 0px)' }}>
      <div className="gutter flex h-14 items-center gap-3">
        {/* The brand reloads the app to the map from a clean slate (full refresh). */}
        <button onClick={() => { try { location.hash = 'map'; } catch { /* viewer may refuse */ } location.reload(); }} aria-label={L('Reload the dashboard', 'Recharger le tableau de bord')} title={L('Reload the dashboard', 'Recharger le tableau de bord')} className="flex flex-none items-center gap-2.5 text-left">
          <span className="grid h-9 w-9 flex-none place-items-center rounded-lg bg-accent-soft text-accent"><Microbe className="h-6 w-6" /></span>
          <span className="flex flex-col leading-none">
            <span className="text-[10px] font-extrabold uppercase tracking-[.16em] text-accent">Code for Africa</span>
            <span className="mt-1 text-[15px] font-bold tracking-tight text-ink">{L('Epidemic Intelligence', 'Veille épidémique')}<span className="font-normal text-ink-3"> · Bundibugyo 2026</span></span>
            <span className="mt-0.5 hidden text-[10px] text-ink-3 sm:block">{L('Dashboard last updated', 'Tableau de bord mis à jour le')} {dateLong(LATEST.d)}</span>
          </span>
        </button>
        <nav aria-label={L('Sections', 'Sections')} className="no-scrollbar ml-1 flex [mask-image:linear-gradient(90deg,#000_85%,transparent)] md:[mask-image:none] min-w-0 flex-1 items-center gap-0.5 overflow-x-auto md:ml-4">
          {ROUTES.map(([id]) => (
            <button key={id} type="button" onClick={() => go(id)} aria-current={route === id ? 'page' : undefined}
              title={id === 'early-warning' && badge.count ? L(`${badge.count} new early-warning update(s)`, `${badge.count} nouveauté(s) d’alerte précoce`) : undefined}
              className="relative whitespace-nowrap px-2.5 py-4 text-[13px] font-medium text-ink-2 transition-colors hover:text-ink aria-[current=page]:text-ink after:absolute after:inset-x-2.5 after:bottom-0 after:h-[3px] after:rounded-none after:bg-accent after:opacity-0 aria-[current=page]:after:opacity-100">
              {L(NAV[id][0], NAV[id][1])}
              {id === 'early-warning' && badge.count > 0 && (
                <span aria-label={L(`${badge.count} new`, `${badge.count} nouveau(x)`)} className="absolute right-0 top-2 grid h-[15px] min-w-[15px] place-items-center rounded-full bg-ew-critical px-1 text-[9px] font-bold leading-none text-white ring-2 ring-paper">{badge.count}</span>
              )}
            </button>
          ))}
        </nav>
        <span className="hidden items-center gap-1.5 whitespace-nowrap rounded-full border border-warn/40 bg-warn/10 px-2.5 py-1 text-[11px] text-ink-2 xl:inline-flex" title={L('Verify against WHO before publishing', 'Vérifier auprès de l’OMS avant publication')}>
          <AlertTriangle className="h-3.5 w-3.5 text-warn" aria-hidden />SitRep N°{LATEST.s} · {dateShort(LATEST.d)} · {L('verify against WHO', 'vérifier auprès de l’OMS')}
        </span>
        <div className="hidden overflow-hidden rounded-full border border-rule text-xs font-semibold md:flex" role="group" aria-label={L('Language', 'Langue')}>
          {(['en', 'fr'] as Lang[]).map((l) => (
            <button key={l} type="button" onClick={() => setLang(l)} aria-pressed={lang === l}
              className={`px-2.5 py-1.5 uppercase transition-colors ${lang === l ? 'bg-accent text-white' : 'text-ink-2 hover:text-ink'}`}>{l}</button>
          ))}
        </div>
        <button className="grid h-8 w-8 flex-none place-items-center rounded-full text-ink-2 hover:bg-paper-3" aria-label={theme === 'dark' ? L('Use light theme', 'Passer au thème clair') : L('Use dark theme', 'Passer au thème sombre')} onClick={() => setTheme(theme === 'dark' ? 'light' : 'dark')}>
          {theme === 'dark' ? <Sun className="h-4 w-4" /> : <Moon className="h-4 w-4" />}
        </button>
      </div>
    </header>
  );
}
