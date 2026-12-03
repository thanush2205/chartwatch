"""Send the current six-hour report to the configured team list, privately."""
from datetime import datetime
import json
import os
from pathlib import Path
import re
import time
from zoneinfo import ZoneInfo

import requests
from vpn_alert import authkey, URL

QUEUE = Path('/var/spool/chartwatch-team/latest.json')
STATE = Path('/var/lib/chartwatch-vpn-alert/team-attempt.json')
BASE = 'https://chartwatch.example.org/hourly/'
IST = ZoneInfo('Asia/Kolkata')


def recipients(raw):
    numbers = [n.strip().removeprefix('+') for n in raw.split(',') if n.strip()]
    if any(not re.fullmatch(r'[1-9][0-9]{7,14}', n) for n in numbers):
        raise ValueError('Invalid team recipient')
    return list(dict.fromkeys(numbers))


def slot(timestamp):
    return timestamp.strftime('%Y-%m-%d') + f'-{timestamp.hour // 6}'


def payload(numbers, report, button_pattern=None):
    run = report['run']
    if not re.fullmatch(r'\d{4}-\d{2}-\d{2}_\d{6}', run):
        raise ValueError('Invalid report ID')
    body = report['body']
    if not isinstance(body, list) or len(body) not in (4, 5) or any(
            not isinstance(v, str) or not 0 < len(v) <= 180 or not v.isprintable() for v in body):
        raise ValueError('Invalid report values')
    components = {f'body_{i}': {'type': 'text', 'value': v} for i, v in enumerate(body, 1)}
    template = 'chartwatch_six_hour_status'
    button = BASE + run + '/'
    if len(body) == 5:
        template += '_v2'
        if button_pattern == BASE + '{{1}}/':
            button = run
        elif button_pattern == BASE + '{{1}}':
            button = run + '/'
        elif button_pattern != 'https://m.9m.io/{{1}}':
            raise ValueError('Unrecognized MSG91 report button')
    components['button_1'] = {'type': 'text', 'subtype': 'url', 'value': button}
    return {'integrated_number': os.environ['MSG91_SENDER'], 'content_type': 'template',
            'payload': {'messaging_product': 'whatsapp', 'type': 'template', 'template': {
                'name': template, 'language': {'code': 'en', 'policy': 'deterministic'},
                'to_and_components': [{'to': numbers, 'components': components}]}}}


def save(record):
    temp = STATE.with_suffix('.tmp')
    temp.write_text(json.dumps(record))
    temp.replace(STATE)


def check_delivery(record, numbers):
    if record.get('status') != 'accepted' or time.time() < record.get('next_check', 0):
        return
    record['next_check'] = int(time.time()) + 300
    save(record)
    with requests.Session() as client:
        client.trust_env = False
        response = client.get('https://control.msg91.com/api/v5/report/logs/wa',
                              headers={'authkey': authkey()},
                              params={'requestId': record['request_id'], 'startDate': record['run'][:10],
                                      'endDate': str(datetime.now(IST).date())},
                              allow_redirects=False, timeout=20)
        response.raise_for_status()
    states = {}
    for row in response.json().get('data') or []:
        number = str(row.get('customerNumber', '')).lstrip('+')
        if row.get('requestId') == record['request_id'] and number in numbers:
            states[number] = str(row.get('status', '')).lower()
    record['delivery'] = states
    if len(states) == record['count']:
        values = set(states.values())
        if values <= {'delivered', 'read'}:
            record['status'] = 'delivered'
        elif values <= {'delivered', 'read', 'undelivered', 'failed', 'rejected'}:
            record['status'] = 'delivery failure'
    save(record)


def main():
    numbers = recipients(os.environ.get('CHARTWATCH_TEAM_NUMBERS', ''))
    if not numbers or not QUEUE.exists():
        return
    report = json.loads(QUEUE.read_text())
    period = slot(datetime.strptime(report['run'], '%Y-%m-%d_%H%M%S'))
    if period != slot(datetime.now(IST)):
        return
    previous = json.loads(STATE.read_text()) if STATE.exists() else {}
    if previous.get('slot') == period:
        check_delivery(previous, numbers)
        return
    key = authkey()
    if not key:
        raise SystemExit('MSG91 runtime credential missing')
    pattern = None
    if len(report['body']) == 5:
        template = 'chartwatch_six_hour_status_v2'
        response = requests.get('https://control.msg91.com/api/v5/whatsapp/get-template-client/' + os.environ['MSG91_SENDER'],
                                params={'template_name': template}, headers={'authkey': key},
                                allow_redirects=False, timeout=15)
        response.raise_for_status()
        for row in response.json().get('data') or []:
            if row.get('name') != template:
                continue
            for lang in row.get('languages', []):
                if (lang.get('language') == 'en' and lang.get('status', '').lower() == 'approved'
                        and not lang.get('is_disabled')
                        and set(lang.get('variables', [])) == {'body_1','body_2','body_3','body_4','body_5','button_1'}):
                    for part in lang.get('code', []):
                        for btn in part.get('buttons', []):
                            if btn.get('type') == 'URL':
                                pattern = btn.get('url')
        if pattern is None:
            print('Waiting for the approved five-field MSG91 template')
            return
    data = payload(numbers, report, pattern)
    record = {'slot': period, 'run': report['run'], 'count': len(numbers), 'status': 'attempting'}
    save(record)  # A crash or uncertain POST must not duplicate a paid bulk send.
    with requests.Session() as client:
        client.trust_env = False
        r = client.post(URL, json=data, headers={'authkey': key}, timeout=25, allow_redirects=False)
    result = r.json()
    if r.status_code != 200 or result.get('status') != 'success' or not result.get('request_id'):
        save(dict(record, status='rejected', http=r.status_code))
        raise SystemExit('MSG91 did not accept team digest')
    save(dict(record, status='accepted', request_id=result['request_id']))


if __name__ == '__main__':
    main()
