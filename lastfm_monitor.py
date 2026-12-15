"""Compare selected LASTFM_NEW records with the current Last.fm global charts."""
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from chart_sampling import ranked_rows
from datetime import datetime, timezone
from hashlib import sha256
import json
import os
import re
from pathlib import Path
from urllib.parse import unquote_plus, urlsplit

import requests

from validate_charts import fact, norm

REFERENCE = 'https://www.last.fm/charts'
API = 'https://ws.audioscrobbler.com/2.0/'
METHODS = {'Top Artists': 'chart.gettopartists', 'Top Tracks': 'chart.gettoptracks'}
ARTISTS_URL = REFERENCE + '/top-artists'
TRACKS_URL = REFERENCE + '/trending-tracks'
EDITION_NOTE = 'Results compare the displayed global listing. Region is unverified. Week mirrors the database crawl start.'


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
    db = dict(raw, this_week=raw.get('rank'), sample=raw.get('sample') or ('one row' if chart == 'Top Tracks' else 'latest'))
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
    snapshot_day = str(raw.get('week') or '')[:10]
    captured = page.get('fetched_at')
    capture_day = datetime.fromisoformat(captured).date().isoformat() if captured else ''
    historical = (bool(re.fullmatch(r'\d{4}-\d{2}-\d{2}', snapshot_day))
                  and bool(capture_day) and snapshot_day != capture_day)
    uri_fields = ('artist_sk', 'song_sk') if chart == 'Top Tracks' else ('artist_sk',)
    for field in ('chart', *names, *uri_fields, 'rank', 'region', 'week'):
        cell = entry.get('this_week' if field == 'rank' else field, {})
        published = cell.get('value')
        stored = raw.get(field)
        current = 'unavailable'
        if field == 'chart' and page.get('publisher_url') == TRACKS_URL and entry:
            published = 'Trending Tracks'
            current = 'matched' if stored == 'Top Tracks' else 'different'
            detail = 'The database calls the Last.fm Trending Tracks listing Top Tracks.'
        elif field == 'region':
            detail = 'The crawler assigns this DB region to global chart records.'
        elif field == 'week':
            published = stored if norm(stored) else None
            current = 'matched' if published is not None else 'unavailable'
            detail = ('Crawl start copied from the database for display. Last.fm does not publish this timestamp.'
                      if published is not None else 'Database crawl start unavailable.')
        elif field == 'song_title' and published and not norm(stored):
            detail = 'No title returned by the database lookup. The website title is shown independently.'
        elif field == 'rank' and historical:
            detail = f'Stored snapshot {snapshot_day} differs from the capture date. Current rank shown for context only.'
        elif norm(stored) and norm(published):
            if field in uri_fields and (not uri_parts(stored) or not uri_parts(published)):
                detail = 'Invalid Last.fm identifier.'
            else:
                agree = uri_parts(stored) == uri_parts(published) if field in uri_fields else norm(stored) == norm(published)
                current = 'matched' if agree else 'different'
                detail = f'Global listing at capture: {current}.'
        else:
            detail = page.get('error') or 'No comparable publisher or database value.'
        fields[field] = {'db': stored, 'website': published, 'status': {'matched': 'correct', 'different': 'incorrect'}.get(current, 'unverified'),
                         'current_comparison': current, 'evidence': cell.get('evidence', ''),
                         'note': detail}
    fields['week']['comparison_basis'] = 'database_crawl_start'
    source = {k: v for k, v in page.items() if k != 'entries'}
    return {'database': db, 'fields': fields, 'source': source, 'edition_status': 'unknown',
            'matching_note': page.get('error') or f'{basis} in the captured global listing. {EDITION_NOTE}'}


def monitor(connection, directory, day, *, api_key=None, selection='__all__', sample='top'):
    from dashboard.screen_connection import lastfm_sql

    directory = Path(directory)
    directory.mkdir(parents=True, exist_ok=True)
    credential = os.environ.get('LASTFM_API_KEY') if api_key is None else api_key
    charts, samples, pages, queries = [], [], {}, []
    selected = list(METHODS) if selection == '__all__' else [selection]
    batches = {}
    # The monitoring window is shared. Only the independent publisher reads run concurrently.
    for chart in selected:
        query = lastfm_sql(chart, day)
        queries.append(query)
        raw = connection.execute_read(query)
        batches[chart] = (len(raw), ranked_rows(raw, sample, 'rank'))

    def capture(chart):
        if batches[chart][1] and (chart == 'Top Tracks' or not credential):
            saved = recent_capture(directory.parent, day, chart)
            if saved is not None:
                return saved
        return fetch_chart(chart, credential)

    with ThreadPoolExecutor(max_workers=len(selected)) as pool:
        captures = {chart: pool.submit(capture, chart) for chart in selected}
    for chart, (count, rows) in batches.items():
        method = METHODS[chart]
        records = []
        item = {'chart': chart, 'count': count, 'records': records}
        try:
            page = captures[chart].result()
            artifact = Path('evidence') / (sha256(method.encode()).hexdigest()[:16] + '.json')
            (directory / artifact).parent.mkdir(exist_ok=True)
            (directory / artifact).write_text(json.dumps(page, ensure_ascii=False), encoding='utf-8')
            page['evidence_file'] = str(artifact)
            combined = pages.setdefault(page['publisher_url'], {
                'entries': [], 'publisher_url': page['publisher_url'], 'backend': page.get('backend', 'Last.fm API')})
            combined['entries'].extend(page['entries'])
        except ValueError as exc:
            reason = str(exc)
            if not credential:
                label = 'Trending tracks' if chart == 'Top Tracks' else 'Top artists'
                reason += f'. Import the complete {label} table under Compare a Last.fm website capture.'
            if rows:
                item['error'] = reason
            page = {'entries': [], 'error': reason, 'publisher_url': REFERENCE, 'method': method}
        item['publisher_capture'] = {k: v for k, v in page.items() if k != 'entries'}
        if rows:
            records.extend(compare_row(chart, row, page) for row in rows)
            samples.extend(record['database'] for record in records)
        summarize_chart(item)
        charts.append(item)
    (directory / 'database_samples.json').write_text(json.dumps(samples, ensure_ascii=False, indent=2), encoding='utf-8')
    return {'charts': charts, 'publisher_pages': pages,
            'sample_mode': sample, 'chart_selection': selection, 'sql': '\n'.join(queries), 'freshness_scope': EDITION_NOTE}

def summarize_chart(item):
    records = item['records']
    counts = Counter(cell['current_comparison'] for record in records for cell in record['fields'].values())
    item['current_field_counts'] = dict(counts)
    if not records:
        state = 'No database rows for this date'
    elif item.get('error'):
        state = 'Publisher verification unavailable'
    elif counts['different']:
        state = 'Differences against the captured global listing'
    elif any(r['fields']['rank']['current_comparison'] == 'unavailable' for r in records):
        state = 'Partial coverage · some identities or ranks unavailable'
    else:
        state = 'Compared with the captured global listing'
    item['state'] = state


def artist_capture(text):
    """Read only the displayed period, ranks, names and public profile paths."""
    if not isinstance(text, str) or len(text) > 15000:
        raise ValueError('Expected a bounded Top Artists capture')
    lines = text.strip().splitlines()
    if len(lines) != 101 or not re.fullmatch(r'Top artists, [0-9]{1,2} [A-Za-z]{3} [–-] [0-9]{1,2} [A-Za-z]{3}', lines[0], re.I):
        raise ValueError('Expected the English Top artists heading and all 100 ranked artists')
    entries, seen = [], set()
    for rank, line in enumerate(lines[1:], 1):
        parts = line.split(chr(9))
        if len(parts) != 3 or parts[0] != str(rank):
            raise ValueError('Expected consecutive artist ranks from 1 through 100')
        _, name, path = parts
        key = path.removeprefix('/music/')
        identity = uri_parts(key)
        if (not name.strip() or not path.startswith('/music/') or len(identity) != 1
                or not identity[0] or identity in seen or any(c in key for c in '/?#')
                or len(name) > 200 or len(key) > 600):
            raise ValueError('Invalid or duplicate artist at position ' + str(rank))
        seen.add(identity)
        evidence = f'{lines[0]} · #{rank} · {name} · {path}'
        entries.append({k: fact(v, evidence) for k, v in {
            'chart': 'Top Artists', 'this_week': rank, 'artist_title': name,
            'artist_sk': key, 'url': 'https://www.last.fm' + path}.items()})
    return {'publisher_url': ARTISTS_URL, 'scope': 'global', 'backend': 'Last.fm website · browser import',
            'period': lines[0].split(', ', 1)[1], 'entries': entries,
            'fetched_at': datetime.now(timezone.utc).isoformat()}


def track_capture(text):
    """Parse only the ranked public fields from the English Trending Tracks chart."""
    if not isinstance(text, str) or len(text) > 60000:
        raise ValueError('Expected a bounded Trending Tracks capture')
    lines = text.strip().splitlines()
    if len(lines) != 51 or not re.fullmatch(r'Trending tracks, [0-9]{1,2} [A-Za-z]{3} [–-] [0-9]{1,2} [A-Za-z]{3}', lines[0], re.I):
        raise ValueError('Expected the English Trending tracks heading and all 50 tracks')
    entries, seen = [], set()
    for rank, line in enumerate(lines[1:], 1):
        parts = line.split(chr(9))
        if len(parts) != 4 or parts[0] != str(rank):
            raise ValueError('Expected consecutive track ranks from 1 through 50')
        _, artist, title, path = parts
        key = path.removeprefix('/music/')
        identity = uri_parts(key)
        if (not artist.strip() or not title.strip() or not path.startswith('/music/')
                or len(identity) != 3 or not all(identity) or identity in seen
                or len(key.split('/')) != 3 or any(c in key for c in '?#\\')
                or any(ord(c) < 32 for c in artist + title + key)
                or any(part in ('.', '..') for part in key.split('/'))
                or len(artist) > 200 or len(title) > 500 or len(key) > 2000):
            raise ValueError('Invalid or duplicate track at position ' + str(rank))
        seen.add(identity)
        evidence = f'{lines[0]} · #{rank} · {artist} · {title} · {path}'
        entries.append({k: fact(v, evidence) for k, v in {
            'chart': 'Top Tracks', 'this_week': rank, 'artist_title': artist,
            'song_title': title, 'artist_sk': key.split('/')[0], 'song_sk': key,
            'url': 'https://www.last.fm' + path}.items()})
    return {'publisher_url': TRACKS_URL, 'scope': 'global', 'backend': 'Last.fm website · browser import',
            'period': lines[0].split(', ', 1)[1], 'entries': entries,
            'fetched_at': datetime.now(timezone.utc).isoformat()}


def recheck_artists(report, text, directory):
    return recheck_chart(report, text, directory, 'Top Artists')


def recheck_chart(report, text, directory, name):
    if report.get('origin') != 'LASTFM_NEW':
        raise ValueError('Select a Last.fm database report')
    chart = next((c for c in report['charts'] if c['chart'] == name), None)
    if not chart or not chart['records']:
        raise ValueError(f'No {name} samples in this report')
    page = {'Top Artists': artist_capture, 'Top Tracks': track_capture}[name](text)
    url = page['publisher_url']
    page['database_day'] = report['date']
    evidence = directory / 'evidence'
    evidence.mkdir(parents=True, exist_ok=True)
    filename = sha256(url.encode()).hexdigest()[:16] + '.json'
    (evidence / filename).write_text(json.dumps(page, ensure_ascii=False), encoding='utf-8')
    page['evidence_file'] = 'evidence/' + filename
    chart.pop('error', None)
    chart['publisher_capture'] = {k: v for k, v in page.items() if k != 'entries'}
    chart['records'] = [compare_row(name, r['database'], page) for r in chart['records']]
    summarize_chart(chart)
    pages = report['publisher_pages']
    if REFERENCE in pages:
        original = pages[REFERENCE]
        original['entries'] = [e for e in original.get('entries', []) if e.get('chart', {}).get('value') != name]
        original.pop('error', None)
    pages[url] = page
    report['freshness_scope'] = EDITION_NOTE
    report['recheck'] = {'database_snapshot': report.get('recheck', {}).get('database_snapshot', report['started_at']), 'browser_import': True}
    return report

def recent_artist_capture(root, day):
    return recent_capture(root, day, 'Top Artists')


def recent_capture(root, day, chart):
    """Only reuse a direct browser import for the same DB day, for up to one hour."""
    tracks = chart == 'Top Tracks'
    url = TRACKS_URL if tracks else ARTISTS_URL
    filename = sha256(url.encode()).hexdigest()[:16] + '.json'
    for path in sorted(root.glob('*_lastfm_*/evidence/' + filename), reverse=True)[:5]:
        if path.is_symlink() or path.resolve().parents[2] != root.resolve():
            continue
        try:
            if path.stat().st_size > 1024 * 1024:
                continue
            data = json.loads(path.read_text(encoding='utf-8'))
            if data.get('database_day') != day or data.get('publisher_url') != url:
                continue
            captured = datetime.fromisoformat(data['fetched_at'])
            if not 0 <= (datetime.now(timezone.utc) - captured).total_seconds() < 3600:
                continue
            lines = [('Trending tracks, ' if tracks else 'Top artists, ') + data['period']]
            for row in data['entries']:
                values = [row['this_week']['value'], row['artist_title']['value']]
                if tracks:
                    values.append(row['song_title']['value'])
                values.append('/music/' + row['song_sk' if tracks else 'artist_sk']['value'])
                lines.append(chr(9).join(values))
            page = (track_capture if tracks else artist_capture)(chr(10).join(lines))
            page.update(fetched_at=captured.isoformat(), backend='Last.fm website · saved browser capture')
            return page
        except (OSError, ValueError, TypeError, AttributeError, KeyError, IndexError):
            continue
    return None
