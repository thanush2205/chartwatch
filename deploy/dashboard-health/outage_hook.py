"""Private Unix-socket webhook for observed ChartWatch outages."""
import http.server
import json
import os
from pathlib import Path
import socket
import socketserver
import threading
import time

import requests
from team_digest import recipients
from vpn_alert import authkey, URL

SOCKET = '/run/chartwatch-outage/events.sock'
STATE = Path('/var/lib/chartwatch-dashboard-health/event-state.json')
NAME = 'chartwatch_dashboard_down'
EVENTS = {'service-down', 'http-5xx', 'http-ok'}
TEAM = set(recipients(os.environ.get('CHARTWATCH_OUTAGE_ALLOWLIST', '')))


def save(data):
    tmp = STATE.with_suffix('.tmp')
    tmp.write_text(json.dumps(data))
    tmp.replace(STATE)


def transition(state, event, now):
    if event == 'http-ok':
        if state.get('open') and now - state['last_failure'] >= 60:
            return {'open': False, 'closed_at': now}
        return state
    if not state.get('open'):
        return {'open': True, 'opened_at': now, 'last_failure': now, 'event': event}
    return dict(state, last_failure=now, event=event)


def dispatch(state, now):
    numbers = set(recipients(os.environ['CHARTWATCH_TEAM_NUMBERS']))
    if not numbers or numbers != TEAM:
        raise RuntimeError('Unexpected outage recipients')
    key = authkey()
    if not key:
        raise RuntimeError('Missing runtime credential')
    with requests.Session() as client:
        client.trust_env = False
        headers = {'authkey': key}
        r = client.get('https://control.msg91.com/api/v5/whatsapp/get-template-client/' + os.environ['MSG91_SENDER'],
                       headers=headers, params={'template_name': NAME}, timeout=15, allow_redirects=False)
        r.raise_for_status()
        approved = any(l.get('language') == 'en' and l.get('status','').lower() == 'approved'
                       for row in r.json().get('data') or [] if row.get('name') == NAME
                       for l in row.get('languages', []))
        if not approved:
            state['delivery'] = 'waiting for approval'
            return
        template = {'name': NAME, 'language': {'code':'en','policy':'deterministic'},
                    'to_and_components':[{'to': sorted(numbers), 'components': {}}]}
        state['delivery'] = 'send outcome unknown'
        save(state)
        r = client.post(URL, headers=headers, json={'integrated_number':os.environ['MSG91_SENDER'],
                        'content_type':'template','payload':{'messaging_product':'whatsapp',
                        'type':'template','template':template}}, timeout=20, allow_redirects=False)
        if 400 <= r.status_code < 500:
            state['delivery'] = f'provider rejected HTTP {r.status_code}'
        elif r.status_code == 200:
            result = r.json()
            if result.get('status') == 'success' and result.get('request_id'):
                state.update(delivery='accepted', receipt=result['request_id'])


class Receiver(http.server.BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def do_POST(self):
        event = self.path.removeprefix('/events/')
        if self.path != '/events/' + event or event not in EVENTS:
            self.send_error(404)
            return
        with self.server.lock:
            previous = self.server.state
            current = transition(previous, event, int(time.time()))
            if previous != current:
                save(current)
                self.server.state = current
            self.server.lock.notify()
        self.send_response(204)
        self.end_headers()


def deliveries(server):
    with server.lock:
        while True:
            state = server.state
            if not state.get('open') or state.get('delivery') in ('accepted','send outcome unknown'):
                server.lock.wait()
                continue
            delay = state.get('retry_after', 0) - time.time()
            if delay > 0:
                server.lock.wait(timeout=delay)
                continue
            state['retry_after'] = int(time.time()) + 900
            save(state)
            try:
                dispatch(state, int(time.time()))
            except (requests.RequestException, RuntimeError, ValueError) as exc:
                print(type(exc).__name__, flush=True)
            save(state)


def main():
    Path(SOCKET).unlink(missing_ok=True)
    with socketserver.UnixStreamServer(SOCKET, Receiver) as server:
        os.chmod(SOCKET, 0o660)
        server.lock = threading.Condition()
        server.state = json.loads(STATE.read_text()) if STATE.exists() else {}
        threading.Thread(target=deliveries, args=(server,), daemon=True).start()
        server.serve_forever()


if __name__ == '__main__':
    main()
