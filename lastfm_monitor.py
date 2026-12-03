"""Compare selected LASTFM_NEW records with the current Last.fm global charts."""
from collections import Counter
from datetime import datetime, timezone
from hashlib import sha256
import json
import os
from pathlib import Path
from urllib.parse import unquote_plus, urlsplit

import requests

from validate_charts import fact, norm

REFERENCE = 'https://www.last.fm/charts'
API = 'https://ws.audioscrobbler.com/2.0/'
METHODS = {'Top Artists': 'chart.gettopartists', 'Top Tracks': 'chart.gettoptracks'}
EDITION_NOTE = 'Last.fm supplies a current listing. The stored edition cannot be verified from it.'


def uri_parts(value, publisher=False):
    """Decode path components separately so escaped slashes remain part of names."""
    if not isinstance(value, str) or not value:
        return ()
    if publisher:
        try:
            parsed = urlsplit(value)
            if (parsed.scheme not in ('http', 'https') or parsed.hostname not in ('last.fm', 'www.last.fm')
                    or not parsed.path.startswith('/music/')):
                return ()
            value = parsed.path[len('/music/'):]
        except ValueError:
            return ()
    parts = value.rstrip('/').split('/')
    if not (len(parts) == 1 or len(parts) == 3 and parts[1] == '_'):
        return ()
    return tuple(norm(unquote_plus(part)) for part in parts)


def fetch_chart(chart, api_key):
    method = METHODS[chart]
    if not api_key:
        raise ValueError('Last.fm API key unavailable')
    params = {'method': method, 'api_key': api_key, 'format': 'json', 'limit': 100, 'page': 1}
    try:
        with requests.get(API, params=params, timeout=(4, 12), stream=True,
                          allow_redirects=False) as response:
            if response.status_code != 200:
                raise ValueError(f'Last.fm returned HTTP {response.status_code}')
            body = bytearray()
            for chunk in response.iter_content(65536):
                body.extend(chunk)
                if len(body) > 2 * 1024 * 1024:
                    raise ValueError('Last.fm response exceeded the size limit')
    except requests.RequestException:
        # HTTP library exceptions can contain the request URL and credential.
        raise ValueError('Last.fm API connection unavailable') from None
    try:
        data = json.loads(body)
    except (UnicodeError, ValueError, RecursionError):
        raise ValueError('Last.fm returned unreadable JSON') from None
    if not isinstance(data, dict) or 'error' in data:
        raise ValueError('Last.fm API returned an error')
    kind = 'artist' if chart == 'Top Artists' else 'track'
    group = data.get(kind + 's')
    rows = group.get(kind) if isinstance(group, dict) else None
    if not isinstance(rows, list) or not 1 <= len(rows) <= 100:
        raise ValueError('Last.fm returned an unexpected chart listing')
    attrs = group.get('@attr', {})
    if not isinstance(attrs, dict) or str(attrs.get('page', 1)) != '1':
        raise ValueError('Last.fm returned an unexpected chart page')
    if attrs.get('country'):
        raise ValueError('Last.fm returned a regional chart for a global request')
    entries = []
    for rank, row in enumerate(rows, 1):
        if not isinstance(row, dict):
            raise ValueError('Last.fm returned a malformed chart row')
        entry = {'chart': fact(chart, method),
                 'this_week': fact(rank, f'{method}, page 1, position {rank}')}
        artist = row if kind == 'artist' else row.get('artist')
        values = {'artist_title': artist.get('name') if isinstance(artist, dict) else None,
                  'playcount': row.get('playcount'), 'listeners': row.get('listeners'),
                  'mbid': row.get('mbid'), 'url': row.get('url')}
        url = row.get('url')
        if uri_parts(url, publisher=True):
            raw_path = urlsplit(url).path[len('/music/'):].rstrip('/')
            values['artist_sk'] = raw_path.split('/')[0]
            if kind == 'track':
                values['song_sk'] = raw_path
        if kind == 'track':
            values['song_title'] = row.get('name')
        for field, value in values.items():
            if isinstance(value, (str, int)) and str(value).strip():
                if api_key in str(value):
                    raise ValueError('Last.fm returned credential-bearing data')
                entry[field] = fact(value, f'{method}, page 1, position {rank}, {field}')
        entries.append(entry)
    return {'entries': entries, 'scope': 'global', 'method': method, 'backend': 'Last.fm API',
            'publisher_url': REFERENCE, 'fetched_at': datetime.now(timezone.utc).isoformat()}


def compare_row(chart, raw, page):
    db = dict(raw, this_week=raw.get('rank'), sample='one row' if chart == 'Top Tracks' else 'latest')
    entries = page['entries']
    names = ('artist_title', 'song_title') if chart == 'Top Tracks' else ('artist_title',)
    identity = [e for e in entries if all(norm(raw.get(k)) and
                norm(raw[k]) == norm(e.get(k, {}).get('value')) for k in names)]
    key = 'song_sk' if chart == 'Top Tracks' else 'artist_sk'
    stored_uri = uri_parts(raw.get(key))
    uri_matches = [e for e in entries if stored_uri and
                   uri_parts(e.get(key, {}).get('value')) == stored_uri]
    if len(uri_matches) == 1:
        entry = uri_matches[0]
        basis = 'Found by Last.fm link'
    elif not uri_matches and len(identity) == 1:
        entry = identity[0]
        basis = 'Found by artist and track name' if len(names) == 2 else 'Found by artist name'
    else:
        entry = {}
        basis = 'No unique match'
    fields = {}
    uri_fields = ('artist_sk', 'song_sk') if chart == 'Top Tracks' else ('artist_sk',)
    for field in ('chart', *names, *uri_fields, 'rank', 'region', 'week'):
        cell = entry.get('this_week' if field == 'rank' else field, {})
        published = cell.get('value')
        stored = raw.get(field)
        current = 'unavailable'
        if field == 'region':
            detail = 'The crawler assigns this DB region to global chart records.'
        elif field == 'week':
            detail = 'Last.fm does not supply an edition date.'
        elif norm(stored) and norm(published):
            agree = uri_parts(stored) == uri_parts(published) if field in uri_fields else norm(stored) == norm(published)
            current = 'matched' if agree else 'different'
            detail = f'Current global listing: {current}.'
        else:
            detail = page.get('error') or 'No comparable publisher or database value.'
        fields[field] = {'db': stored, 'website': published, 'status': 'unverified',
                         'current_comparison': current, 'evidence': cell.get('evidence', ''),
                         'note': detail}
    source = {k: v for k, v in page.items() if k != 'entries'}
    return {'database': db, 'fields': fields, 'source': source, 'edition_status': 'unknown',
            'matching_note': page.get('error') or f'{basis} in the current global listing. {EDITION_NOTE}'}


def monitor(connection, directory, day, *, api_key=None):
    from dashboard.screen_connection import lastfm_sql

    directory = Path(directory)
    directory.mkdir(parents=True, exist_ok=True)
    credential = os.environ.get('LASTFM_API_KEY') if api_key is None else api_key
    charts, samples, captures, errors, queries = [], [], [], [], []
    for chart, method in METHODS.items():
        query = lastfm_sql(chart, day)
        queries.append(query)
        rows = connection.execute_read(query)
        records = []
        state = 'NO RECORDS FOR VALIDATION DATE'
        item = {'chart': chart, 'count': len(rows), 'records': records}
        try:
            page = fetch_chart(chart, credential)
            artifact = Path('evidence') / (sha256(method.encode()).hexdigest()[:16] + '.json')
            (directory / artifact).parent.mkdir(exist_ok=True)
            (directory / artifact).write_text(json.dumps(page, ensure_ascii=False), encoding='utf-8')
            page['evidence_file'] = str(artifact)
            captures.extend(page['entries'])
        except ValueError as exc:
            item['error'] = str(exc)
            errors.append(f'{chart}: {exc}')
            page = {'entries': [], 'error': str(exc), 'publisher_url': REFERENCE, 'method': method}
        item['publisher_capture'] = {k: v for k, v in page.items() if k != 'entries'}
        if rows:
            records.extend(compare_row(chart, row, page) for row in rows)
            samples.extend(record['database'] for record in records)
            counts = Counter(cell['current_comparison'] for record in records for cell in record['fields'].values())
            item['current_field_counts'] = dict(counts)
            if 'error' in page:
                state = 'PUBLISHER VERIFICATION UNAVAILABLE'
            elif counts['different']:
                state = 'CURRENT GLOBAL LISTING DIFFERS · STORED EDITION UNVERIFIED'
            elif not counts['matched']:
                state = 'NO COMPARABLE PUBLISHER ROW · STORED EDITION UNVERIFIED'
            else:
                state = 'CURRENT GLOBAL LISTING COMPARED · STORED EDITION UNVERIFIED'
        item['state'] = state
        charts.append(item)
    (directory / 'database_samples.json').write_text(json.dumps(samples, ensure_ascii=False, indent=2), encoding='utf-8')
    combined = {'entries': captures, 'publisher_url': REFERENCE, 'backend': 'Last.fm API'}
    if errors:
        combined['error'] = ' / '.join(errors)
    return {'charts': charts, 'publisher_pages': {REFERENCE: combined},
            'sample_mode': 'latest', 'sql': '\n'.join(queries), 'freshness_scope': EDITION_NOTE}
