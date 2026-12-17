"""Read and summarize Horizon's existing nightly receipts without starting work."""

from __future__ import annotations

import json
import re
import subprocess
import threading
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

HEALTH = Path('/srv/fidia-horizon/data/health/horizon_health.json')
EOD_DIR = Path('/srv/fidia-horizon/data/audit/eod')
PARIS = ZoneInfo('Europe/Paris')
OTHER_JOBS = (
    ('fidia-horizon-bonds-catalog.service', 'Catalogue obligataire', (0, 1, 2, 3, 4), 19, 15),
    ('fidia-horizon-fred-catchup.service', 'Rattrapage des données économiques', (0, 1, 2, 3, 4), 22, 35),
    ('fidia-horizon-forward-pe.service', 'Valorisation des actions', (0, 1, 2, 3, 4), 22, 40),
    ('fidia-horizon-index-pit.service', 'Indices', (0, 1, 2, 3, 4, 5, 6), 22, 45),
    ('fidia-horizon-qvm-daily.service', 'Suivi quotidien des titres vifs', (1, 2, 3, 4, 5), 1, 25),
)
_CACHE_LOCK = threading.Lock()
_CACHE = {'at': 0.0, 'value': None}
STEPS = {
    'fetch_bars': 'Cours de marché',
    'load_bars': 'Base de cours',
    'fetch_dividends': 'Dividendes',
    'load_tr': 'Performances avec dividendes',
    'macro': 'Taux, devises et macroéconomie',
    'equity_gps': 'Equity GPS',
    'ibes_check_new': 'Résultats et perspectives',
    'derived': 'Indicateurs calculés',
    'nav': 'Valeurs liquidatives CLT',
    'signals': 'Signaux de marché',
    'momentum': 'Tendances',
    'momentum_retention': 'Historique des tendances',
    'backtests': 'Historique des stratégies',
    'committee': 'Préparation de l’allocation',
    'referentiel': 'Référentiel des données',
    'rag': 'Documentation',
}


def _read(path: Path, limit: int = 1024 * 1024):
    if path.is_symlink() or not path.is_file() or path.stat().st_size > limit:
        raise ValueError('Reçu absent ou trop volumineux')
    data = json.loads(path.read_text(encoding='utf-8'))
    if not isinstance(data, dict):
        raise ValueError('Reçu illisible')
    return data


def _time(value):
    try:
        parsed = datetime.fromisoformat(value)
        return parsed.astimezone(timezone.utc) if parsed.tzinfo else None
    except (TypeError, ValueError):
        return None


def _date(value):
    try:
        return datetime.fromisoformat(value).date().isoformat()
    except (TypeError, ValueError):
        return None


def _last_expected_day(now_paris):
    # Horizon runs Tuesday–Saturday at 00:25 Paris. Allow until 02:00 for completion.
    candidate = now_paris.date()
    if now_paris.hour < 2:
        candidate -= timedelta(days=1)
    while candidate.weekday() not in (1, 2, 3, 4, 5):
        candidate -= timedelta(days=1)
    return candidate


def _expected_job_day(now_paris, weekdays, hour, minute):
    candidate = now_paris.date()
    cutoff = hour * 60 + minute + 60  # A running service has one hour to finish.
    if now_paris.hour * 60 + now_paris.minute < cutoff:
        candidate -= timedelta(days=1)
    while candidate.weekday() not in weekdays:
        candidate -= timedelta(days=1)
    return candidate


def _systemd_time(raw):
    match = re.search(r'(\d{4}-\d{2}-\d{2}) (\d{2}:\d{2}:\d{2}) UTC', raw or '')
    return datetime.fromisoformat(match.group(1) + 'T' + match.group(2) + '+00:00') if match else None


def _service_results():
    """One cached, read-only systemd query; no journal, unit change or service start."""
    with _CACHE_LOCK:
        if _CACHE['value'] is not None and time.monotonic() - _CACHE['at'] < 60:
            return _CACHE['value']
        command = ['systemctl', 'show', *(job[0] for job in OTHER_JOBS),
                   '--property=Id,Result,ActiveState,ExecMainStatus,ExecMainStartTimestamp,ExecMainExitTimestamp',
                   '--no-pager']
        try:
            output = subprocess.run(command, capture_output=True, text=True, timeout=5, check=True).stdout
            data = {}
            for block in output.strip().split('\n\n'):
                fields = dict(line.split('=', 1) for line in block.splitlines() if '=' in line)
                if fields.get('Id') in {job[0] for job in OTHER_JOBS}:
                    data[fields['Id']] = fields
            if len(data) != len(OTHER_JOBS):
                raise ValueError('Réponse incomplète')
        except (OSError, ValueError, subprocess.SubprocessError):
            data = None
        _CACHE.update(at=time.monotonic(), value=data)
        return data


def _other_jobs(now_paris, service_reader):
    raw = service_reader()
    out = []
    for service, label, weekdays, hour, minute in OTHER_JOBS:
        fields = raw.get(service) if isinstance(raw, dict) else None
        finished = _systemd_time(fields.get('ExecMainExitTimestamp')) if fields else None
        started = _systemd_time(fields.get('ExecMainStartTimestamp')) if fields else None
        expected = _expected_job_day(now_paris, weekdays, hour, minute)
        if fields is None:
            state = 'unavailable'
        elif fields.get('ActiveState') in ('active', 'activating') and started and started.astimezone(PARIS).date() >= expected:
            state = 'running'
        elif fields.get('Result') not in ('success', '') or fields.get('ExecMainStatus') not in ('0', ''):
            state = 'failed'
        elif not finished or finished.astimezone(PARIS).date() < expected:
            state = 'late'
        else:
            state = 'ok'
        out.append({'name': label, 'state': state, 'finished_at': finished.isoformat() if finished else None})
    return out


def summarize(now=None, health_path=HEALTH, eod_dir=EOD_DIR, service_reader=_service_results):
    now = now or datetime.now(timezone.utc)
    now_paris = now.astimezone(PARIS)
    result = {
        'ok': True,
        'state': 'unavailable',
        'label': 'État indisponible',
        'summary': 'Le bilan nocturne de Fidia Horizon ne peut pas être lu.',
        'checked_at': now.isoformat(),
        'finished_at': None,
        'market_date': None,
        'nav_date': None,
        'steps': [],
        'issues': [],
        'clt_inventory': None,
        'details_available': False,
        'other_jobs': [],
        'url': '/tv/',
    }
    try:
        h = _read(Path(health_path), 256 * 1024)
        started = _time(h.get('run_started_at'))
        finished = _time(h.get('run_finished_at'))
        status = h.get('status')
        if status not in ('OK', 'DEGRADED', 'FAILED') or not started or not finished or finished < started:
            return result
        result['finished_at'] = finished.isoformat()
        result['status_source'] = status
        venues = ((h.get('db') or {}).get('venues') or {})
        dates = [_date(v.get('last')) for v in venues.values() if isinstance(v, dict)]
        dates = [d for d in dates if d]
        result['market_date'] = min(dates) if dates else None
        result['market_latest_date'] = max(dates) if dates else None
        result['markets_count'] = (h.get('db') or {}).get('instruments_at_venue_last')
        result['markets_total'] = (h.get('db') or {}).get('instruments')
        result['nav_date'] = _date((h.get('nav') or {}).get('last_date'))
        result['nav_count'] = (h.get('nav') or {}).get('computed')
        result['nav_total'] = (h.get('nav') or {}).get('portfolios')
        result['signals_ok'] = ((h.get('signals') or {}).get('counts') or {}).get('OK')
        result['signals_unavailable'] = len((h.get('signals') or {}).get('not_served') or [])
        inventory = h.get('clt_inventory') or {}
        if inventory:
            result['clt_inventory'] = {
                'state': inventory.get('state'),
                'photo': _date(inventory.get('photo')),
                'expected_min': _date(inventory.get('expected_min')),
            }
        for issue in (h.get('issues') or [])[:8]:
            if isinstance(issue, dict):
                result['issues'].append({'area': STEPS.get(issue.get('step'), 'Traitement nocturne'),
                                         'code': str(issue.get('code') or 'À examiner')[:60]})
        if h.get('error') and not result['issues']:
            result['issues'].append({'area': 'Traitement nocturne', 'code': 'SERVICE_EN_ECHEC'})

        # A report is accepted only when its start timestamp matches the health receipt.
        report_name = 'eod_' + started.strftime('%Y%m%dT%H%M%SZ') + '.json'
        try:
            eod = _read(Path(eod_dir) / report_name)
            if _time(eod.get('started_at')) == started:
                result['details_available'] = True
                for step in (eod.get('steps') or []):
                    key = step.get('step') if isinstance(step, dict) else None
                    if key in STEPS:
                        result['steps'].append({'name': STEPS[key],
                                                'state': 'ok' if step.get('rc') == 0 else 'failed'})
        except (OSError, ValueError, UnicodeError, json.JSONDecodeError):
            pass

        expected = _last_expected_day(now_paris)
        completed_day = finished.astimezone(PARIS).date()
        if status == 'FAILED':
            result.update(state='failed', label='Échec', summary='Le passage nocturne a échoué. Les anciennes données restent consultables.')
        elif completed_day < expected:
            result.update(state='late', label='Mise à jour attendue',
                          summary='Le dernier passage nocturne attendu n’a pas encore de bilan confirmé.')
        elif status == 'DEGRADED' or any(s['state'] == 'failed' for s in result['steps']):
            result.update(state='attention', label='À examiner', summary='Le passage nocturne s’est terminé avec des points à vérifier.')
        else:
            result.update(state='ok', label='Passage réussi', summary='Le passage nocturne s’est terminé sans anomalie signalée. Chaque source conserve sa propre date.')
        result['other_jobs'] = _other_jobs(now_paris, service_reader) if service_reader else []
        unfinished = [j for j in result['other_jobs'] if j['state'] not in ('ok',)]
        if unfinished and result['state'] == 'ok':
            result.update(state='attention', label='À examiner',
                          summary='Le passage principal a réussi, mais d’autres mises à jour demandent une vérification.')
        for job in unfinished:
            result['issues'].append({'area': job['name'], 'code': {
                'failed': 'Échec', 'late': 'Passage attendu', 'running': 'En cours',
                'unavailable': 'État indisponible'}[job['state']]})
        if result['clt_inventory'] and result['clt_inventory']['state'] not in ('ok',):
            result['clt_inventory']['separate_warning'] = True
        return result
    except (OSError, ValueError, UnicodeError, json.JSONDecodeError):
        return result
