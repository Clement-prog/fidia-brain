// Banc navigateur de la console unique (Chromium headless, API entièrement simulée : aucun serveur ni agent réel).
// Usage : node tests/ui_console_kiss.cjs /chemin/index.html  → une ligne JSON {results, errors} sur stdout.
'use strict';
const fs = require('fs');
const PW = process.env.BRAIN_PLAYWRIGHT || '/opt/fidia-playwright/node_modules/playwright-core';

const NOW = 1797780000;
const H = (o) => Object.assign({
  vps: { rw_horizon: true, root_ro: false, reboot_required: false, services_down: [] },
  db: { reachable: true, last_bar_date: '2026-12-18', horizon_health_status: 'OK', horizon_finished_at: null,
        issues_count: 0, quarantines_open: 0 },
  badge: 'OK', reasons: [], active_job: null, active_jobs: [], last_job: null, work: 'idle',
  protected_window: false, now: NOW, checked_at: NOW,
}, o);
const consoleJob = { source: 'console', target_dir: '/srv/projects/demo', agent: 'claude', started_at: NOW - 75, elapsed_s: 75, pid: 42 };
const runnerJob = { source: 'runner', target_dir: '/srv/projects/oral-trainer', agent: 'codex', started_at: NOW - 600, elapsed_s: 600, pid: 7 };

const SCENARIOS = {
  idle: { health: H({}), running: false },
  console_running: { health: H({ active_job: consoleJob, active_jobs: [consoleJob], work: 'running' }), running: true },
  runner_only: { health: H({ active_job: runnerJob, active_jobs: [runnerJob], work: 'running' }), running: false },
  error: { health: H({ work: 'error', last_job: { source: 'console', exit_code: 1, finished_at: NOW - 60 } }), running: false },
  protected_idle: { health: H({ protected_window: true }), running: false },
  warn: { health: H({ badge: 'WARN', reasons: ['redémarrage système en attente'] }), running: false },
  crit_db_down: { health: H({ badge: 'CRIT', reasons: ['base Horizon injoignable'],
                              db: { reachable: false, last_bar_date: null } }), running: false },
};

(async () => {
  let chromium;
  try { ({ chromium } = require(PW)); } catch (e) { console.log(JSON.stringify({ skip: 'playwright absent : ' + e.message })); return; }
  const html = fs.readFileSync(process.argv[2], 'utf8');
  const browser = await chromium.launch();
  const results = {}, errors = [];
  for (const [name, sc] of Object.entries(SCENARIOS)) {
    for (const width of (name === 'idle' ? [1440, 390] : [1440])) {
      const ctx = await browser.newContext({ viewport: { width, height: width > 500 ? 900 : 844 } });
      const page = await ctx.newPage();
      const posts = [];
      page.on('dialog', (dlg) => dlg.accept());
      page.on('pageerror', (e) => errors.push(name + ': ' + e.message));
      await page.addInitScript((now) => { Date.now = () => now * 1000; }, NOW);   // horloge figée
      await page.route('**/*', (route) => {
        const u = new URL(route.request().url());
        const json = (o) => route.fulfill({ contentType: 'application/json', body: JSON.stringify(o) });
        if (u.pathname === '/brain/') return route.fulfill({ contentType: 'text/html', body: html });
        if (u.pathname.endsWith('/api/folders')) return json({ ok: true, agents: [{ id: 'claude', label: 'Claude', model: null }, { id: 'gemini-helium', label: 'Gemini Helium', model: 'gemini-helium-high' }], sacred: sc.health.protected_window,
          folders: [{ path: 'auto', label: 'Auto', status: 'auto', description: 'Routage', rw: true, url: null },
            { path: '/srv/fidia-horizon', label: 'Fidia Horizon', status: 'prod', description: 'Plateforme', url: 'https://fidia.cloud/tv/', rw: true, has_state: true },
            { path: '/srv/ro', label: 'Ro', status: 'archive', description: 'D'.repeat(160), url: null, rw: false, has_state: false }] });
        if (u.pathname.endsWith('/api/run')) {
          const b = JSON.parse(route.request().postData()); posts.push(b.confirm_protected || null);
          return json(b.confirm_protected ? { ok: true, id: 1 } : { ok: false, confirm: true, error: 'Créneau protégé' });
        }
        if (u.pathname.endsWith('/api/state')) return json({ ok: true, exists: true, text: '# STATE', mtime: NOW });
        if (u.pathname.endsWith('/api/health')) return json(sc.health);
        if (u.pathname.endsWith('/api/output')) return json({ id: sc.running ? 1 : 0, next: 0, reset: false, running: sc.running, chunks: [],
          meta: sc.running ? { agent: 'claude', folder: '/srv/projects/demo', started: NOW - 75, ended: null, code: null, stopped: false } : {} });
        return route.fulfill({ status: 404, body: '' });
      });
      await page.goto('http://brain.test/brain/');
      await page.waitForFunction(() => !document.getElementById('work-text').textContent.includes('…')
                                    && !document.getElementById('health').textContent.includes('…'));
      await page.waitForTimeout(150);
      results[name + '@' + width] = await page.evaluate(() => {
        const dot = document.querySelector('#work .dot'), cs = getComputedStyle(dot);
        const $ = (id) => document.getElementById(id);
        return {
          work: $('work-text').textContent, workClass: $('work').className,
          dotVisible: cs.display !== 'none', dotAnimation: cs.animationName, dotColor: cs.backgroundColor,
          health: $('health').firstChild.textContent, healthClass: $('health').className, healthTitle: $('health').title,
          stopDisabled: $('stop').disabled, stopText: $('stop').textContent, runDisabled: $('run').disabled, runTitle: $('run').title,
          groups: [...document.querySelectorAll('#folder optgroup')].map((g) => g.label), firstOption: $('folder').options[0].value,
          agents: [...$('agent').options].map((o) => o.text),
          badgeRW: $('rw').textContent,
          overflowX: document.documentElement.scrollWidth > window.innerWidth + 1,
          overflowY: document.documentElement.scrollHeight > window.innerHeight + 1,
          tabs: document.querySelectorAll('[role="tab"]').length,
        };
      });
      const r = results[name + '@' + width];
      const link = (path) => page.evaluate((p) => {
        const s = document.getElementById('folder'), a = document.getElementById('open');
        s.value = p; s.onchange();
        return { href: a.getAttribute('href'), disabled: a.getAttribute('aria-disabled'), target: a.target, rel: a.rel,
                 desc: document.getElementById('desc').textContent,
                 overflowX: document.documentElement.scrollWidth > window.innerWidth + 1 };
      }, path);
      r.auto = await link('auto'); r.horizon = await link('/srv/fidia-horizon');
      r.overflowX = r.overflowX || (await link('/srv/ro')).overflowX;      // longue description : coupée, pas de débordement
      if (process.env.BRAIN_SHOT && (name === 'idle')) { await link('/srv/fidia-horizon'); await page.screenshot({ path: process.env.BRAIN_SHOT + '-' + width + '.png' }); }
      if (name === 'protected_idle') {
        await page.fill('#prompt', 'test'); await page.click('#run'); await page.waitForTimeout(300);
      }
      r.posts = posts;
      await ctx.close();
    }
  }
  await browser.close();
  console.log(JSON.stringify({ results, errors }));
})().catch((e) => { console.log(JSON.stringify({ fatal: String(e && e.stack || e) })); });
