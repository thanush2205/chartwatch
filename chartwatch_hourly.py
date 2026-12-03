"""Run both local Chartwatch validations. Send only high-priority findings through MSG91."""
import argparse
import fcntl
import json
import os
from pathlib import Path
import re
import sys
import time
from datetime import datetime

import requests

from validate_charts import BASE, IST
import chartwatch_digest as digest

LOCAL = os.environ.get('CHARTWATCH_LOCAL_URL', 'http://127.0.0.1:8765')
MSG91 = 'https://control.msg91.com/api/v5/whatsapp/whatsapp-outbound-message/bulk/'
CORE_FIELD_NAMES = {'song_title': 'title', 'album_title': 'title', 'artist_title': 'artist', 'this_week': 'rank',
                    'program_title': 'title', 'program_rank': 'rank'}


def run(session, endpoint, body):
    response = session.post(LOCAL + endpoint, json=body, timeout=15)
    response.raise_for_status()
    job = response.json()['job_id']
    deadline = time.monotonic() + 26 * 60
    while time.monotonic() < deadline:
        response = session.get(LOCAL + '/api/jobs/' + job, timeout=15)
        response.raise_for_status()
        state = response.json()
        if state['state'] == 'complete':
            token = state['report_id']
            response = session.get(LOCAL + '/api/reports/' + token, timeout=20)
            response.raise_for_status()
            return token, response.json()
        if state['state'] == 'error':
            raise RuntimeError(state['error'])
        time.sleep(10)
    raise RuntimeError('Local validation is still running after 26 minutes')


def high_priority(database, report):
    items = {}
    for chart in report['charts']:
        name = ' '.join(chart['chart'].split())[:100]
        for record in chart.get('records', []):
            if record.get('edition_status') != 'matched':
                continue
            fields = sorted({CORE_FIELD_NAMES[k] for k, v in record['fields'].items()
                             if k in CORE_FIELD_NAMES and v['status'] == 'incorrect'})
            field_keys = sorted(k for k, v in record['fields'].items()
                                if k in CORE_FIELD_NAMES and v['status'] == 'incorrect')
            if fields:
                edition = record['database'].get('date', '')
                key = '|'.join((database, name, str(edition), ','.join(field_keys)))
                items[key] = (database, name, edition, ', '.join(fields) + ' mismatch')
        ranks_by_edition = {}
        for issue in chart.get('confirmed_missing', []):
            edition = str(issue['edition'])
            ranks_by_edition.setdefault(edition, set()).add(issue['rank'])
        for edition, ranks in ranks_by_edition.items():
            key = f'{database}|{name}|{edition}|missing'
            label = 'rank' if len(ranks) == 1 else 'ranks'
            items[key] = (database, name, edition, f'{len(ranks)} {label} missing from DB')
    return items


def msg91_config():
    keys = ('MSG91_AUTH_KEY', 'MSG91_SENDER', 'MSG91_RECIPIENT', 'MSG91_TEMPLATE', 'MSG91_LANGUAGE',
            'CHARTWATCH_DETAILS_BASE_URL')
    if not all(os.environ.get(key) for key in keys):
        return None
    key, sender, recipient, template, language, details_url = (os.environ[k].strip() for k in keys)
    if not key or not all(re.fullmatch(r'[1-9][0-9]{7,14}', n) for n in (sender, recipient)):
        raise ValueError('MSG91 requires country-code sender and recipient numbers')
    if not re.fullmatch(r'[a-z0-9_]{1,128}', template) or not re.fullmatch(r'[a-z]{2,3}(?:_[A-Z]{2})?', language):
        raise ValueError('MSG91 template or language format is invalid')
    if template != 'chartwatch_six_hour_status_v2':
        raise ValueError('Set MSG91_TEMPLATE to the approved four-database template')
    if not re.fullmatch(r'https://[A-Za-z0-9.-]+(?::[0-9]+)?/hourly/', details_url):
        raise ValueError('Configure the approved HTTPS hourly detail URL')
    return key, sender, recipient, template, language


def group_config():
    names = ('MSG91_AUTH_KEY', 'MSG91_SENDER', 'MSG91_GROUP_ID', 'CHARTWATCH_DETAILS_BASE_URL')
    key, sender, group, base = (os.environ.get(name, '').strip() for name in names)
    if not all((key, sender, group, base)):
        return None
    if not re.fullmatch(r'[1-9][0-9]{7,14}', sender) or any(c.isspace() for c in group):
        raise ValueError('Invalid WhatsApp group configuration')
    if not re.fullmatch(r'https://[A-Za-z0-9.-]+(?::[0-9]+)?/hourly/', base):
        raise ValueError('Invalid HTTPS report address')
    return key, sender, group, base


def send_group(config, preview, run_id):
    key, sender, group, base = config
    if not re.fullmatch(digest.RUN_ID_PATTERN, run_id):
        raise ValueError('Invalid run ID')
    response = requests.post('https://api.msg91.com/api/v5/whatsapp/whatsapp-outbound-message/',
                             headers={'authkey': key}, allow_redirects=False, timeout=20,
                             json={'integrated_number': sender, 'recipient_number': group,
                                   'recipient_type': 'group', 'content_type': 'text',
                                   'text': f'{preview}\nView more details: {base}{run_id}/'})
    response.raise_for_status()
    result = response.json()
    data = result.get('data') if isinstance(result, dict) else None
    if response.status_code != 200 or not isinstance(data, dict) or result.get('status') != 'success' or not data.get('message_uuid'):
        raise RuntimeError('MSG91 did not confirm group acceptance')
    return str(data['message_uuid'])


def send_summary(config, components):
    key, sender, recipient, template, language = config
    payload = {'integrated_number': sender, 'content_type': 'template', 'payload': {
        'type': 'template', 'messaging_product': 'whatsapp', 'template': {
            'name': template, 'language': {'code': language, 'policy': 'deterministic'},
            'to_and_components': [{'to': [recipient], 'components': components}]}}}
    response = requests.post(MSG91, headers={'authkey': key, 'Accept': 'application/json'},
                             json=payload, timeout=20, allow_redirects=False)
    if response.status_code != 200:
        raise RuntimeError(f'MSG91 returned HTTP {response.status_code}')
    result = response.json()
    if not isinstance(result, dict) or result.get('status') != 'success' or not result.get('request_id'):
        raise RuntimeError('MSG91 did not confirm acceptance')
    return str(result['request_id'])


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--send', action='store_true', help='Enable delivery with configured MSG91 credentials')
    args = parser.parse_args()
    directory = BASE / 'reports' / 'hourly'
    directory.mkdir(mode=0o700, parents=True, exist_ok=True)
    with (directory / 'run.lock').open('a') as lock, requests.Session() as session:
        session.trust_env = False
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            print('A Chartwatch hourly run is active')
            return 0
        started = datetime.now(IST)
        day = started.date().isoformat()
        results = {}
        reports = {}
        current = {}
        for name, endpoint, payload in (
            ('INTERNATIONAL_CHARTS', '/api/runs', {'date': day, 'chart': '__all__', 'sample': 'both'}),
            ('BILLBOARDRT', '/api/billboard-runs', {}),
            ('TOP40CHARTS', '/api/usa-singles', {'date': day}),
            ('LASTFM', '/api/lastfm-runs', {'date': day}),
        ):
            try:
                token, report = run(session, endpoint, payload)
                if not report['charts']:
                    raise RuntimeError('No chart inventory was returned')
                current.update(high_priority(name, report))
                reports[name] = report
                results[name] = {'report_id': token, 'charts': len(report['charts'])}
            except (requests.RequestException, RuntimeError, ValueError, KeyError) as exc:
                results[name] = {'error': str(exc)}
        group_mode = 'MSG91_GROUP_ID' in os.environ
        state = directory / ('group-sent.json' if group_mode else 'sent.json')
        previous = set(json.loads(state.read_text())) if state.exists() else set()
        new = sorted(current.keys() - previous)
        status = 'no new high-priority findings' if not new else 'preview'
        request_id = None
        run_id = started.strftime('%Y-%m-%d_%H%M%S')
        summaries = digest.summarize(reports, current.values())
        preview = digest.preview(day, summaries)
        details = directory / (run_id + '.html')
        draft = details.with_suffix('.tmp')
        draft.write_text(digest.render_details(day, summaries, results), encoding='utf-8')
        draft.replace(details)
        queue = os.environ.get('CHARTWATCH_TEAM_QUEUE')
        if queue:
            target = Path(queue) / 'latest.json'
            temp = target.with_suffix('.tmp')
            slots = digest.components(day, summaries, run_id)
            temp.write_text(json.dumps({'run': run_id, 'body': [
                slots[f'body_{n}']['value']
                for n in range(1, 6)]}))
            temp.chmod(0o640)
            temp.replace(target)
            status = 'queued for team sender'
        if args.send and not queue:
            try:
                config = group_config() if group_mode else msg91_config()
                if config is None:
                    status = 'MSG91 configuration missing'
                elif new:
                    request_id = (send_group(config, preview, run_id) if group_mode else
                                  send_summary(config, digest.components(day, summaries, run_id)))
                    previous.update(new)
                    temporary = state.with_suffix('.tmp')
                    temporary.write_text(json.dumps(sorted(previous)))
                    temporary.replace(state)
                    status = 'accepted by MSG91'
            except (requests.RequestException, ValueError, RuntimeError):
                status = 'MSG91 delivery could not be confirmed'
        output = {'started_at': started.isoformat(), 'finished_at': datetime.now(IST).isoformat(),
                  'databases': results, 'high_priority': list(current.values()), 'message_preview': preview, 'details_path': '/hourly/' + run_id + '/', 'delivery': status, 'msg91_request_id': request_id}
        (directory / (started.strftime('%Y-%m-%d_%H%M%S') + '.json')).write_text(json.dumps(output, indent=2))
        print(json.dumps(output))
        return int(any('error' in result for result in results.values()) or
                   status in ('MSG91 configuration missing', 'MSG91 delivery could not be confirmed'))


if __name__ == '__main__':
    sys.exit(main())
