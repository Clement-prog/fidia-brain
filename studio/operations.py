"""Bounded Studio operations. Reuse the existing append-only GPS intake; no shell."""
import datetime as dt
import hashlib
import importlib.util
import io
import json
import re
import time
import threading
import urllib.request
import urllib.parse
import zipfile
from zoneinfo import ZoneInfo
from attachments import Store, zip_plan

PARSER = '/srv/fidia-horizon/src/equity_gps_parser.py'
MAX_BYTES = 20_000_000
IMPORT_LOCK = threading.BoundedSemaphore(1)


class Operations:
    def __init__(self, host):
        self.host = host

    def candidate(self, user, request):
        if not re.search(r'equity[\s._-]*gps|\bgps\b', str(request.get('message', '')), re.I):
            return None
        if request.get('project') != 'fidia-horizon':
            return None
        ws = self.host.clean_workspace(request.get('workspace') or {})
        store = Store(self.host.STATE, user)
        files = []
        for aid in ws['attachments']:
            meta = store.get(aid)
            for entry in meta['files']:
                if entry['path'].lower().endswith('.xlsx'):
                    files.append((store, aid, entry))
        if len(files) != 1:
            raise self.host.Problem(400, 'Joignez un seul classeur Equity GPS et cochez-le dans les documents de cette demande.')
        store, aid, entry = files[0]
        path, entry = store.file(aid, entry['path'])
        if path.stat().st_size > MAX_BYTES:
            raise self.host.Problem(413, 'Ce classeur dépasse la taille acceptée de 20 Mo.')
        raw = path.read_bytes()
        sha = hashlib.sha256(raw).hexdigest()
        if sha != entry['sha256']:
            raise self.host.Problem(409, 'Le fichier a changé depuis son ajout. Joignez à nouveau la version à utiliser.')
        try:
            with zipfile.ZipFile(io.BytesIO(raw)) as archive:
                zip_plan(archive)
                for info in archive.infolist():
                    if info.filename.endswith(('.xml', '.rels')):
                        if info.file_size > 32_000_000:
                            raise ValueError('XML_SIZE')
                        content = archive.read(info).upper()
                        if b'<!DOCTYPE' in content or b'<!ENTITY' in content:
                            raise ValueError('XML_ENTITIES')
                del content
            spec = importlib.util.spec_from_file_location('studio_gps_parser', PARSER)
            parser = importlib.util.module_from_spec(spec)
            spec.loader.exec_module(parser)
            parsed = parser.parse(raw, dt.datetime.now(ZoneInfo('Europe/Paris')).date().isoformat())
        except Exception:
            raise self.host.Problem(400, 'Ce fichier ne correspond pas à un classeur Equity GPS complet et daté reconnu. Aucun dépôt dans Horizon n’a été effectué.') from None
        return {'raw': raw, 'sha256': sha, 'date': parsed['date'], 'name': path.name}

    def latest(self):
        with urllib.request.urlopen('http://127.0.0.1:9150/api/equity_gps', timeout=15) as response:
            data = json.loads(response.read(5_000_000))
        return data.get('workbook') or {}

    def execute(self, user, request):
        if request.get('intent') not in ('production', 'maintain'):
            return None
        if not IMPORT_LOCK.acquire(False):
            raise self.host.Problem(409, 'Un dépôt est déjà en cours. Attendez son résultat avant une nouvelle mise à jour.')
        try:
            return self._execute(user, request)
        finally:
            IMPORT_LOCK.release()

    def _execute(self, user, request):
        candidate = self.candidate(user, request)
        if candidate is None:
            return None
        left = self.host.outside_reserved()
        if left < 600:
            raise self.host.Problem(409, 'La mise à jour attendra la fin des traitements nocturnes. Votre classeur reste dans vos documents.')
        try:
            prior = self.latest()
        except (OSError, ValueError):
            raise self.host.Problem(503, 'Horizon ne permet pas de vérifier le classeur actuel. Le dépôt est conservé dans Brain ; la mise à jour n’a pas été lancée.') from None
        sha, date = candidate['sha256'], candidate['date']
        if prior.get('workbook_sha256') == sha:
            return {'status': 'done', 'text': f'Ce classeur est déjà intégré dans Horizon, au {date}. Aucun doublon ajouté.', 'link': '/tv/egps.html', 'link_label': 'Voir Equity GPS dans Horizon'}
        if prior.get('as_of') and date < str(prior['as_of']):
            raise self.host.Problem(409, f'Ce classeur date du {date}, avant celui déjà utilisé ({prior["as_of"]}). Horizon conserve la version la plus récente.')
        name = 'Equity_GPS_' + date + '_' + sha[:12] + '.xlsx'
        req = urllib.request.Request('http://127.0.0.1:9144/brain/api/upload', data=candidate['raw'], headers={
            'Content-Type': 'application/octet-stream', 'X-Upload-Mode': 'chat',
            'X-Filename': urllib.parse.quote(name), 'X-Sha256': sha})
        try:
            with urllib.request.urlopen(req, timeout=45) as response:
                receipt = json.loads(response.read(100_000))
            if not receipt.get('ok') or receipt.get('sha256') != sha or receipt.get('mode') != 'egps':
                raise ValueError()
        except (OSError, ValueError):
            # Never auto-resubmit an uncertain mutation.
            return {'status': 'attention', 'text': 'La réception du classeur n’est pas confirmée. Votre original est conservé. Vérifiez le suivi avant tout nouvel envoi.', 'link': '/tv/egps.html', 'link_label': 'Voir Equity GPS dans Horizon'}
        # Native importer runs after 20 seconds; published API may retain a 300s cache.
        deadline = time.monotonic() + min(360, left - 120)
        while time.monotonic() < deadline:
            time.sleep(10)
            try:
                current = self.latest()
            except (OSError, ValueError):
                continue
            if current.get('workbook_sha256') == sha:
                return {'status': 'done', 'text': f'Le classeur Equity GPS du {date} est intégré dans Horizon. Les observations précédentes sont conservées.', 'link': '/tv/egps.html', 'link_label': 'Voir Equity GPS dans Horizon'}
        return {'status': 'attention', 'text': f'Classeur du {date} transmis à Horizon. Son intégration n’est pas encore confirmée ; ne le redéposez pas. Le suivi existant conserve le résultat.', 'link': '/tv/egps.html', 'link_label': 'Voir Equity GPS dans Horizon'}
