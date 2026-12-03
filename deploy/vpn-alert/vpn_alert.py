"""Watch the VM's VPN route and gateway-issued lifetime, without controlling the VPN."""
import argparse
import ctypes
import getpass
import json
import os
from pathlib import Path
import re
import subprocess
import time
from datetime import datetime, timezone

import requests

LOG = Path('/opt/paloaltonetworks/globalprotect/PanGPS.log')
STATE = Path('/var/lib/chartwatch-vpn-alert/state.json')
URL = 'https://control.msg91.com/api/v5/whatsapp/whatsapp-outbound-message/bulk/'
KEY_NAME = b'chartwatch-vpn-msg91'
SESSION_KEYRING = -3


def authkey(provision=False):
    keys = ctypes.CDLL('libkeyutils.so.1', use_errno=True)
    ring = keys.keyctl_get_persistent(-1, SESSION_KEYRING)
    if ring < 0:
        raise OSError(ctypes.get_errno(), 'Unable to access alert account keyring')
    if provision:
        secret = getpass.getpass('MSG91 Authkey (hidden): ').strip().encode()
        if not secret:
            raise SystemExit('Empty key')
        result = keys.add_key(b'user', KEY_NAME, secret, len(secret), ring)
        if result < 0:
            raise OSError(ctypes.get_errno(), 'Unable to provision kernel key')
        return
    key = keys.keyctl_search(ring, b'user', KEY_NAME, 0)
    if key < 0:
        return None
    buf = ctypes.create_string_buffer(4096)
    size = keys.keyctl_read(key, buf, len(buf))
    if not 0 < size <= len(buf):
        raise RuntimeError('Unable to read MSG91 runtime credential')
    return buf.raw[:size].decode()


def gateway_expiry(lines):
    timestamp = None
    expiry = None
    for line in lines:
        stamp = re.match(r'^P\s*\d+-T\S+\s+(\d\d/\d\d/\d{4} \d\d:\d\d:\d\d)', line)
        if stamp:
            timestamp = stamp[1]
        ttl = re.search(r'<lifetime>(\d+)</lifetime>', line)
        if ttl and timestamp:
            issued = datetime.strptime(timestamp, '%m/%d/%Y %H:%M:%S').replace(tzinfo=timezone.utc)
            expiry = int(issued.timestamp()) + int(ttl[1])
    return expiry


def connected():
    route = subprocess.run(['/usr/sbin/ip', '-j', '-4', 'route', 'get', os.environ['MUSIC_SSH_HOST']],
                           capture_output=True, text=True)
    if route.returncode:
        if any(text in route.stderr.lower() for text in ('unreachable', 'network is down')):
            return False
        raise RuntimeError('Unable to inspect route')
    routes = json.loads(route.stdout)
    if not routes or routes[0].get('dev') != 'gpd0':
        return False
    link = json.loads(subprocess.check_output(['/usr/sbin/ip', '-j', 'addr', 'show', 'dev', 'gpd0']))
    return any('UP' in item['flags'] and any(a['family'] == 'inet' for a in item['addr_info'])
               for item in link)


def observe(state, online, expiry, now):
    if expiry is not None:
        state['expires'] = expiry
    if not online:
        state.setdefault('down_since', now)
        return 'disconnect-' + str(state['down_since'])
    state.pop('down_since', None)
    expiry = state.get('expires')
    if expiry and expiry - 3600 <= now < expiry:
        return 'expiry-' + str(expiry)
    return None


def send(key):
    template = {'name': 'chartwatch_vpn_signin_required', 'language': {'code': 'en', 'policy': 'deterministic'},
                'to_and_components': [{'to': [os.environ['CHARTWATCH_VPN_ADMIN_NUMBER']], 'components': {}}]}
    data = {'integrated_number': os.environ['MSG91_SENDER'], 'content_type': 'template',
            'payload': {'messaging_product': 'whatsapp', 'type': 'template', 'template': template}}
    with requests.Session() as client:
        client.trust_env = False
        response = client.post(URL, json=data, headers={'authkey': key}, allow_redirects=False, timeout=20)
    if response.status_code != 200:
        raise RuntimeError(f'MSG91 HTTP {response.status_code}')
    result = response.json()
    if result.get('status') != 'success' or not result.get('request_id'):
        raise RuntimeError('MSG91 acceptance unconfirmed')
    return str(result['request_id'])


def save(state):
    temp = STATE.with_suffix('.tmp')
    temp.write_text(json.dumps(state))
    temp.replace(STATE)


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('--provision-key', action='store_true')
    args = parser.parse_args()
    if args.provision_key:
        authkey(True)
        return
    state = json.loads(STATE.read_text()) if STATE.exists() else {}
    now = int(time.time())
    expiry = None
    try:
        with LOG.open(errors='replace') as log:
            expiry = gateway_expiry(log)
    except FileNotFoundError:
        pass  # Keep the last observed gateway expiry across log rotation.
    online = connected()
    event = observe(state, online, expiry, now)
    # A recovered tunnel no longer requires operator sign-in.
    state.pop('pending_disconnect', None)
    key = authkey()
    state.update(checked=now, online=online, key_available=bool(key))
    save(state)
    if not event or event in state.get('accepted', {}):
        return
    if key is None:
        raise SystemExit(f'{event}: MSG91 runtime credential missing')
    if state.get('retry_event') == event and now < state.get('retry_after', 0):
        return
    state.update(retry_event=event, retry_after=now + 300)
    save(state)
    try:
        receipt = send(key)
    except requests.RequestException as exc:
        raise SystemExit(f'{event}: MSG91 transport error ({type(exc).__name__})') from None
    accepted = state.setdefault('accepted', {})
    accepted[event] = receipt
    state['accepted'] = dict(list(accepted.items())[-64:])
    save(state)
    print(f'{event}: accepted by MSG91')


if __name__ == '__main__':
    main()
