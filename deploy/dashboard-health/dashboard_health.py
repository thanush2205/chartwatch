"""Read-only public ChartWatch check and debounced WhatsApp incident notifications."""
import json
import os
from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo

import requests
from team_digest import recipients
from vpn_alert import URL, authkey

SITE = 'https://chartwatch.example.org'
TEMPLATE = 'chartwatch_dashboard_availability'
STATE = Path('/var/lib/chartwatch-dashboard-health/status.json')
IST = ZoneInfo('Asia/Kolkata')


def probe(client, login):
    endpoint = '/'
    try:
        with client.get(SITE + '/', allow_redirects=False, timeout=(5, 10), stream=True) as response:
            if response.status_code != 401:
                return f'Login protection returned HTTP {response.status_code}'
        for endpoint, marker in [('/', 'Chart validation'), ('/app.js', None),
                                 ('/styles.css', None), ('/api/config', None)]:
            with client.get(SITE + endpoint, auth=login, allow_redirects=False,
                            timeout=(5, 10), stream=True) as response:
                if response.status_code != 200:
                    return f'{endpoint} returned HTTP {response.status_code}'
                kind = response.headers.get('Content-Type', '').lower()
                data = bytearray()
                for block in response.iter_content(8192):
                    data.extend(block)
                    if len(data) > 1024 * 1024:
                        return f'Unexpected response size at {endpoint}'
                if not data.strip():
                    return f'Empty response at {endpoint}'
                if marker and ('text/html' not in kind or marker.encode() not in data):
                    return 'Dashboard page content check failed'
                if endpoint == '/app.js' and 'javascript' not in kind:
                    return 'Dashboard script content check failed'
                if endpoint == '/styles.css' and 'text/css' not in kind:
                    return 'Dashboard stylesheet content check failed'
                if endpoint == '/api/config':
                    config = json.loads(data)
                    if not isinstance(config, dict) or config.get('database_mode') != 'read-only':
                        return 'Dashboard API content check failed'
    except requests.exceptions.SSLError:
        return 'TLS certificate or handshake failure'
    except requests.Timeout:
        return f'Request timed out at {endpoint}'
    except requests.RequestException:
        return f'Network or DNS failure at {endpoint}'
    except (UnicodeError, ValueError):
        return 'Dashboard API returned invalid JSON'
    return ''


def observe(state, reason, now):
    result = 'Unavailable' if reason else 'Available'
    count = state.get('count', 0) + 1 if state.get('observed') == result else 1
    state.update(observed=result, count=count, checked=now, reason=reason)
    if count >= 2 and state.get('stable', 'Available') != result:
        state.update(stable=result, changed=now)
        state.pop('attempt', None)


def save(state):
    temp = STATE.with_suffix('.tmp')
    temp.write_text(json.dumps(state))
    temp.replace(STATE)


def notify(client, state, numbers, now):
    target = state.get('stable', 'Available')
    if target == state.get('announced', 'Available') or target != state['observed']:
        return
    attempt = state.get('attempt', {})
    if attempt.get('uncertain') or now < attempt.get('retry_after', 0):
        return
    key = authkey()
    if not key:
        state['delivery'] = 'MSG91 key unavailable'
        save(state)
        return
    # Poll approval at most every 15 minutes during a real incident.
    state['attempt'] = {'retry_after': now + 900}
    save(state)
    headers = {'authkey': key}
    r = client.get('https://control.msg91.com/api/v5/whatsapp/get-template-client/' + os.environ['MSG91_SENDER'],
                   headers=headers, params={'template_name': TEMPLATE}, timeout=15, allow_redirects=False)
    r.raise_for_status()
    approved = any(lang.get('language') == 'en' and lang.get('status','').lower() == 'approved'
                   for row in r.json().get('data') or [] if row.get('name') == TEMPLATE
                   for lang in row.get('languages', []))
    if not approved:
        state['delivery'] = 'waiting for template approval'
        save(state)
        return
    values = [target, datetime.fromtimestamp(state['changed'], IST).strftime('%d %b %Y %H:%M'),
              state['reason'] or 'Dashboard and API checks passed']
    components = {f'body_{i}': {'type':'text', 'value':v} for i,v in enumerate(values,1)}
    template = {'name': TEMPLATE, 'language': {'code':'en','policy':'deterministic'},
                'to_and_components':[{'to': numbers, 'components': components}]}
    state.update(attempt={'uncertain':True}, delivery='send outcome unconfirmed')
    save(state)
    r = client.post(URL, headers=headers, json={'integrated_number':os.environ['MSG91_SENDER'],
                    'content_type':'template','payload':{'messaging_product':'whatsapp',
                    'type':'template','template':template}}, allow_redirects=False, timeout=20)
    if 400 <= r.status_code < 500:
        state.update(attempt={'retry_after':now+900}, delivery=f'MSG91 HTTP {r.status_code}')
    elif r.status_code == 200:
        receipt = r.json()
        if receipt.get('status') == 'success' and receipt.get('request_id'):
            state.update(announced=target, receipt=receipt['request_id'], delivery='accepted')
    save(state)


def main():
    now = int(datetime.now().timestamp())
    state = json.loads(STATE.read_text()) if STATE.exists() else {}
    with requests.Session() as client:
        client.trust_env = False
        reason = probe(client,(os.environ['DASHBOARD_USER'],os.environ['DASHBOARD_PASSWORD']))
        observe(state,reason,now)
        save(state)
        numbers = recipients(os.environ['CHARTWATCH_TEAM_NUMBERS'])
        if numbers:
            notify(client,state,numbers,now)


if __name__ == '__main__':
    main()
