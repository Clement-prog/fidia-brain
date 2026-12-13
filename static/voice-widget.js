/* Fidia — module vocal partagé (Fidia Brain, Oral Trainer) · brain-voice-diag-1.0 · 12/12/2026
 *
 * Aucune dépendance. À inclure avec un chemin RELATIF (fonctionne en accès direct comme derrière /brain/, /oral/) :
 *   <script src="static/voice-widget.js"></script>
 *
 * API (window.FidiaVoice) :
 *   FidiaVoice.supported            → {dictation: bool, speech: bool}
 *   FidiaVoice.dictate(textarea, button, opts)
 *        🎙️ Parler : dictée directe dans la zone de saisie (clic pour démarrer / arrêter, arrêt auto après un silence).
 *   FidiaVoice.speak(text, opts)    → Promise : lecture vocale française d'un texte nettoyé (Markdown, emojis, code)
 *        par POST <base>/api/voice/speak ; repli sur un nettoyage local si le serveur ne répond pas.
 *   FidiaVoice.stop()               → ⏹️ Interrompre : coupe la lecture et l'écoute en cours.
 *   new FidiaVoice.Conversation({onUserText: async (texte) => 'réponse', onState: (etat, detail) => {}})
 *        🎧 Discussion vocale continue : écoute → silence détecté → envoi → réponse lue → nouvelle écoute.
 *        .start() / .stop()
 * Options communes : lang ('fr-FR'), silenceMs (1600), rate (1.0), apiBase (déduit de l'adresse du script).
 */
(function () {
  'use strict';
  var script = document.currentScript;
  var scriptSrc = script ? script.src : '';
  // Base de l'application : l'adresse du script sans « static/voice-widget.js » (préfixe /brain/, /oral/ ou racine).
  var APP_BASE = scriptSrc ? scriptSrc.replace(/static\/voice-widget\.js(\?.*)?$/, '') : (location.origin + '/');
  var SR = window.SpeechRecognition || window.webkitSpeechRecognition || null;
  var synth = window.speechSynthesis || null;
  var DEFAULTS = {lang: 'fr-FR', silenceMs: 1600, rate: 1.0, apiBase: APP_BASE + 'api/'};
  var active = {rec: null, speaking: false, conv: null};

  function opt(o) { var r = {}, k; for (k in DEFAULTS) r[k] = DEFAULTS[k]; for (k in (o || {})) r[k] = o[k]; return r; }

  /* Nettoyage local (repli) : même esprit que voice_service.clean_for_speech. */
  function localClean(t) {
    return String(t || '')
      .replace(/```[\s\S]*?(```|$)/g, ' (bloc de code non lu) ')
      .replace(/`([^`\n]{1,80})`/g, '$1')
      .replace(/!?\[([^\]]*)\]\([^)]*\)/g, '$1')
      .replace(/https?:\/\/\S+/g, ' (lien) ')
      .replace(/<\/?[a-zA-Z][^>]*>/g, ' ')
      .replace(/^\s{0,3}#{1,6}\s*/gm, '')
      .replace(/^\s*(?:[-*+•]|\d+[.)])\s+(.*)$/gm, '$1.')
      .replace(/(\*\*|__|\*|_|~~)(\S.*?\S|\S)\1/g, '$2')
      .replace(/[\u{1F000}-\u{1FAFF}\u{2600}-\u{27BF}\u{2B00}-\u{2BFF}\u{FE0F}\u{200D}]/gu, '')
      .replace(/[#*_~|<>{}\[\]\\]/g, ' ')
      .replace(/\s*\n\s*\n\s*/g, '. ').replace(/\s*\n\s*/g, ' ')
      .replace(/\s+([,.;:!?])/g, '$1').replace(/([.!?])(\s*[.!?])+/g, '$1')
      .replace(/\s{2,}/g, ' ').trim();
  }
  function localChunks(t) {
    var out = [];
    (t.match(/[^.!?…]+[.!?…]*/g) || []).forEach(function (s) {
      s = s.trim();
      while (s.length > 220) { var c = s.lastIndexOf(' ', 220); c = c > 70 ? c : 220; out.push(s.slice(0, c)); s = s.slice(c).trim(); }
      if (s) out.push(s);
    });
    return out;
  }
  function frVoice(lang) {
    if (!synth) return null;
    var vs = synth.getVoices() || [];
    return vs.filter(function (v) { return v.lang === lang; })[0]
      || vs.filter(function (v) { return (v.lang || '').toLowerCase().indexOf('fr') === 0; })[0] || null;
  }

  function stopSpeaking() { if (synth) synth.cancel(); active.speaking = false; }
  function stopListening() {
    // stop() (et non abort()) : l'écoute se termine proprement et la promesse en attente est résolue.
    if (active.rec) { var r = active.rec; active.rec = null; try { r.stop(); } catch (e) {} }
  }
  function stop() {
    stopSpeaking(); stopListening();
    if (active.conv) { var c = active.conv; active.conv = null; c._stopped(); }
  }

  function prepare(text, o) {
    return fetch(o.apiBase + 'voice/speak', {method: 'POST', headers: {'Content-Type': 'application/json'},
      body: JSON.stringify({text: text, rate: o.rate})})
      .then(function (r) { return r.json(); })
      .then(function (d) { if (!d.ok) throw new Error(d.error || 'erreur'); return d; })
      .catch(function () { var t = localClean(text); return {text: t, chunks: localChunks(t), lang: o.lang, rate: o.rate}; });
  }

  function speak(text, o) {
    o = opt(o);
    if (!synth) return Promise.reject(new Error('Lecture vocale indisponible sur ce navigateur.'));
    stopSpeaking();
    return prepare(text, o).then(function (d) {
      return new Promise(function (resolve) {
        var parts = (d.chunks && d.chunks.length) ? d.chunks : [d.text];
        var i = 0, voice = frVoice(d.lang || o.lang);
        active.speaking = true;
        (function next() {
          if (!active.speaking || i >= parts.length) { active.speaking = false; resolve(); return; }
          var u = new SpeechSynthesisUtterance(parts[i++]);
          u.lang = d.lang || o.lang; u.rate = d.rate || o.rate; if (voice) u.voice = voice;
          u.onend = next; u.onerror = next;
          synth.speak(u);
        })();
      });
    });
  }

  /* Une écoute : renvoie une promesse du texte final, après un silence de silenceMs. onInterim(texte) en direct. */
  function listenOnce(o, onInterim) {
    return new Promise(function (resolve, reject) {
      if (!SR) { reject(new Error('Dictée vocale indisponible sur ce navigateur (essayez Chrome, Edge ou Safari).')); return; }
      stopListening();
      var rec = new SR(), finalText = '', timer = null, done = false;
      rec.lang = o.lang; rec.continuous = true; rec.interimResults = true;
      function finish() { if (done) return; done = true; clearTimeout(timer); try { rec.stop(); } catch (e) {} }
      function arm() { clearTimeout(timer); timer = setTimeout(finish, o.silenceMs); }
      rec.onresult = function (ev) {
        var interim = '';
        for (var k = ev.resultIndex; k < ev.results.length; k++) {
          if (ev.results[k].isFinal) finalText += ev.results[k][0].transcript + ' ';
          else interim += ev.results[k][0].transcript;
        }
        if (onInterim) onInterim((finalText + interim).trim());
        arm();
      };
      rec.onerror = function (ev) {
        if (ev.error === 'no-speech' || ev.error === 'aborted') return;
        done = true; clearTimeout(timer);
        reject(new Error(ev.error === 'not-allowed' ? 'Micro refusé : autorisez le micro pour ce site.' : 'Écoute interrompue (' + ev.error + ').'));
      };
      rec.onend = function () { if (active.rec === rec) active.rec = null; clearTimeout(timer); done = true; resolve(finalText.trim()); };
      active.rec = rec;
      try { rec.start(); arm(); } catch (e) { reject(e); }
    });
  }

  /* 🎙️ Parler : dictée directe dans une zone de saisie. */
  function dictate(field, button, o) {
    o = opt(o);
    if (!button || !field) return;
    if (!SR) { button.disabled = true; button.title = 'Dictée vocale indisponible sur ce navigateur (essayez Chrome, Edge ou Safari).'; return; }
    var label = button.textContent, on = false;
    button.setAttribute('aria-pressed', 'false');
    button.addEventListener('click', function () {
      if (on) { stopListening(); return; }
      var before = field.value ? field.value.replace(/\s*$/, ' ') : '';
      on = true; button.setAttribute('aria-pressed', 'true'); button.textContent = '⏺️ J’écoute… (clic = stop)';
      listenOnce(o, function (t) { field.value = before + t; field.dispatchEvent(new Event('input', {bubbles: true})); })
        .then(function (t) { if (t) field.value = before + t; field.dispatchEvent(new Event('input', {bubbles: true})); if (o.onDone) o.onDone(field.value); })
        .catch(function (e) { if (o.onError) o.onError(e); else alert(e.message); })
        .then(function () { on = false; button.setAttribute('aria-pressed', 'false'); button.textContent = label; field.focus(); });
    });
  }

  /* 🎧 Discussion vocale continue. */
  function Conversation(cfg) {
    this.o = opt(cfg);
    this.onUserText = cfg.onUserText;
    this.onState = cfg.onState || function () {};
    this.running = false;
  }
  Conversation.prototype.start = function () {
    if (!SR || !synth) { this.onState('erreur', 'Discussion vocale indisponible sur ce navigateur (essayez Chrome, Edge ou Safari).'); return; }
    if (active.conv && active.conv !== this) active.conv.stop();
    active.conv = this; this.running = true; this._loop();
  };
  Conversation.prototype.stop = function () { if (active.conv === this) stop(); else this._stopped(); };
  Conversation.prototype._stopped = function () { this.running = false; this.onState('arret', ''); };
  Conversation.prototype._loop = function () {
    var self = this;
    if (!self.running) return;
    self.onState('ecoute', '');
    listenOnce(self.o, function (t) { self.onState('ecoute', t); })
      .then(function (text) {
        if (!self.running) return null;
        if (!text) { setTimeout(function () { self._loop(); }, 300); return null; }
        self.onState('envoi', text);
        return Promise.resolve(self.onUserText(text)).then(function (reply) {
          if (!self.running) return;
          self.onState('lecture', reply || '');
          return reply ? speak(reply, self.o) : null;
        }).then(function () { if (self.running) self._loop(); });
      })
      .catch(function (e) { self.running = false; if (active.conv === self) active.conv = null; self.onState('erreur', e.message || String(e)); });
  };

  window.FidiaVoice = {
    supported: {dictation: !!SR, speech: !!synth},
    appBase: APP_BASE,
    clean: localClean,
    dictate: dictate,
    speak: speak,
    stop: stop,
    listenOnce: function (o, cb) { return listenOnce(opt(o), cb); },
    Conversation: Conversation
  };
  if (synth && synth.getVoices) synth.getVoices();   // précharge la liste des voix (Chrome)
})();
