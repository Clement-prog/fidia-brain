// Banc navigateur du chat flottant (Chromium headless, API simulée : aucun serveur ni agent réel).
// Usage : node tests/ui_chat_overlay.cjs /chemin/index.html → une ligne JSON sur stdout.
'use strict';
const fs = require('fs');
const PW = process.env.BRAIN_PLAYWRIGHT || '/opt/fidia-playwright/node_modules/playwright-core';
(async () => {
  let chromium;
  try { ({ chromium } = require(PW)); } catch (e) { console.log(JSON.stringify({ skip: e.message })); return; }
  const html = fs.readFileSync(process.argv[2], 'utf8');
  const browser = await chromium.launch();
  const out = { errors: [], calls: [], dialogs: 0 };
  const SID = 'a'.repeat(32);
  const page = await (await browser.newContext({ viewport: { width: 390, height: 844 } })).newPage();
  page.on('pageerror', e => out.errors.push(e.message));
  page.on('dialog', d => { out.dialogs++; d.accept(); });
  let answered = false, phase = 'chat';
  out.mission_calls = [];
  await page.route('**/*', route => {
    const req = route.request(), p = new URL(req.url()).pathname, h = req.headers();
    const json = o => route.fulfill({ contentType: 'application/json', body: JSON.stringify(o) });
    if (p === '/brain/') return route.fulfill({ contentType: 'text/html', body: html });
    if (p.endsWith('/api/folders')) return json({ ok: true, agents: [], folders: [], sacred: true });
    if (p.endsWith('/api/health')) return json({ vps: { services_down: [] }, db: {}, badge: 'OK', reasons: [], active_jobs: [], work: 'idle', protected_window: true, now: 1 });
    if (p.endsWith('/api/output')) return json({ id: 0, next: 0, chunks: [], meta: {} });
    if (p.endsWith('/chat/output')) return json(answered ? { id: 1, next: 1, running: false, chunks: [{ s: 'out', t: 'REPONSE' }], meta: { ended: 1, code: 0 } } : { id: 0, next: 0, chunks: [], meta: {} });
    if (p.endsWith('/chat/files')) return json({ ok: true, manifest: { files: [] } });
    if (req.method() === 'POST') {
      const body = req.postData() || '', name = p.split('/').pop();
      const ok = h['x-confirm-protected'] === '1' || body.includes('"confirm_protected":true');
      if (phase === 'mission') {
        out.mission_calls.push({ name, header: h['x-fidia-brain'] || null, sid: body.includes(SID), body: name === 'run' ? body : '' });
        if (name === 'upload' && !ok) return json({ ok: false, confirm: true, error: 'Créneau protégé' });
        if (name === 'run') return json({ ok: true, id: 1 });
        return json({ ok: true, session_id: SID, added: [{ nom: 'egps.xlsx' }], errors: [], manifest: { count: 1, files: [{ nom: 'egps.xlsx', statut: 'lu', info: 'classeur Excel' }] } });
      }
      out.calls.push({ name, header: h['x-fidia-brain'] || null, ok, sid: body.includes(SID), files: (body.match(/filename=/g) || []).length });
      if ((name === 'upload' || name === 'send') && !ok) return json({ ok: false, confirm: true, error: 'Créneau protégé' });
      if (name === 'send') answered = true;
      return json({ ok: true, session_id: SID, id: 1, added: [{ nom: 'f' }], errors: [], manifest: { count: 1, files: [{ nom: 'f', statut: 'lu' }] } });
    }
    return route.fulfill({ status: 404, body: '' });
  });
  await page.goto('http://brain.test/brain/');
  out.closed = await page.isHidden('#chat-overlay');
  await page.click('#chat-open');
  out.voice = await page.textContent('#chat-voice-toggle');
  await page.fill('#chat-input', 'bonjour'); await page.click('#chat-send');
  await page.waitForFunction(() => document.getElementById('chat-log').textContent.includes('REPONSE'));
  out.stored = await page.evaluate(() => localStorage.getItem('brain.chat_sid')) === SID;
  const f = n => ({ name: n, mimeType: 'text/plain', buffer: Buffer.from('x') });
  await page.setInputFiles('#chat-file-input', [f('a.txt'), f('b.txt'), f('c.txt')]);
  await page.waitForFunction(() => document.getElementById('chat-log').textContent.includes('importé(s)'));
  out.overflowX = await page.evaluate(() => document.documentElement.scrollWidth > window.innerWidth + 1);
  await page.click('#chat-to-mission');
  out.mission = await page.inputValue('#prompt');
  await page.click('#chat-open'); await page.click('#chat-reset');
  await page.waitForFunction(() => document.getElementById('chat-status').textContent.includes('réinitialisée'));
  // Message envoyé pendant qu'un sondage de repos est encore en vol : une seule boucle doit rester active.
  out.late = await page.evaluate(async () => {
    clearTimeout(chat.pollTimer); chat.poll++;
    const real = window.fetch, parts = ['Bonjour', ' Clement'];
    let sent = false;
    const reply = (o, ms) => new Promise(ok => setTimeout(() => ok({ json: async () => o }), ms));
    window.fetch = path => {
      if (path.includes('chat/send')) { sent = true; return reply({ ok: true, id: 9, session_id: 'b'.repeat(32) }, 20); }
      if (!path.includes('chat/output')) return real(path);
      if (!sent) return reply({ id: 0, next: 0, running: false, chunks: [], meta: {} }, 300);
      const since = +path.split('since=')[1];
      return reply({ id: 9, next: 2, running: since < 2, chunks: parts.slice(since).map(t => ({ s: 'out', t })), meta: {} }, 100);
    };
    pollChat();
    document.getElementById('chat-input').value = 'x'; document.getElementById('chat-send').click();
    await new Promise(r => setTimeout(r, 2500));
    window.fetch = real;
    return chat.lastBotText;
  });
  // Bloc Mission : Joindre (tout format), pastilles partagées avec Carbon, session transmise au lancement.
  phase = 'mission'; out.dialogsChat = out.dialogs;
  await page.evaluate(() => setChatOpen(false));                // Mission reste accessible, chat fermé
  page.setDefaultTimeout(8000);
  out.missionAccept = await page.getAttribute('#mission-file-input', 'accept');
  out.chatAccept = await page.getAttribute('#chat-file-input', 'accept');
  await page.setInputFiles('#mission-file-input', [{ name: 'egps.xlsx', mimeType: 'application/octet-stream', buffer: Buffer.from('PK') }]);
  await page.waitForFunction(() => document.getElementById('mission-files').textContent.includes('egps.xlsx'));
  out.missionPills = await page.textContent('#mission-files');
  out.chatPills = await page.textContent('#chat-files');
  await page.fill('#prompt', 'Analyse le classeur'); await page.click('#run');
  await page.waitForFunction(() => document.getElementById('status').textContent.length > 0);
  await page.waitForTimeout(300);
  const box = async (w, h) => { await page.setViewportSize({ width: w, height: h }); await page.waitForTimeout(150);
    return page.evaluate(() => ({ x: document.documentElement.scrollWidth > innerWidth + 1, y: document.documentElement.scrollHeight > innerHeight + 1 })); };
  out.overflowMission = [await box(390, 844), await box(1440, 900)];
  await browser.close();
  console.log(JSON.stringify(out));
})().catch(e => { console.log(JSON.stringify({ fatal: String(e && e.stack || e) })); });
