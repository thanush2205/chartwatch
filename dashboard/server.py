#!/usr/bin/env python3
"""Loopback-only dashboard. SELECT queries run in a dedicated chartmonitor monitoring window."""
from __future__ import annotations

import argparse
import atexit
import csv
from collections import Counter, defaultdict
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import date, datetime
import hashlib
import io
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import os
from pathlib import Path
import re
import shlex
import sys
import threading
import tempfile
import uuid
import zipfile
from urllib.parse import parse_qs, urlsplit
from zoneinfo import ZoneInfo

HERE = Path(__file__).resolve().parent
PROJECT = HERE.parent
sys.path.insert(0, str(PROJECT))
import validate_charts as validator
from chart_sampling import RANK_MODES
from chartwatch_digest import RUN_ID_PATTERN
from dashboard.screen_connection import (
    INTERNATIONAL_EDITION_RANKS_SQL, ScreenConnection, ScreenSession, tivo_creation_sql,
)
from tivo_daily_evidence import DATABASES as TIVO_DATABASES, creation_domain, validate_day

IST = ZoneInfo('Asia/Kolkata')
RUNS = HERE / 'runs'
REPORT_ROOTS = [RUNS, PROJECT / 'reports']
JOBS = {}
LOCK = threading.RLock()
ACTIVE = None
PORT = 8765
LASTFM_API_KEY = None
MONITOR_ROUTES = {
    '/api/billboard-runs': ('billboard', 'BILLBOARDRT'),
    '/api/usa-singles': ('singles', 'TOP40CHARTSDB'),
    '/api/lastfm-runs': ('lastfm', 'LASTFM_NEW'),
}
SCREEN_SESSION = ScreenSession()
atexit.register(SCREEN_SESSION.close)


def read_catalog():
    data = json.loads((HERE / 'chart_queries.json').read_text())
    return validate_catalog(data)


def validate_catalog(data):
    names = set()
    for item in data['charts']:
        parsed = parse_template(item['query'])
        if parsed['chart'].strip() != item['name'] or item['name'] in names:
            raise ValueError('Chart/query mismatch or duplicate in imported sheet')
        if not re.fullmatch(r'[A-Za-z0-9 _-]+', parsed['chart']):
            raise ValueError('Unsupported chart literal in sheet row ' + str(item['sheet_row']))
        names.add(item['name'])
    if not names:
        raise ValueError('The sheet contains no valid chart queries; the previous list was kept')
    return data


def catalog_from_rows(previous, rows):
    charts = []
    for number, row in enumerate(rows[1:], 2):
        name = row[0].strip() if row else ''
        query = row[2].strip() if len(row) > 2 else ''
        # Normalize padding in the sheet's example date before strict validation.
        # The monitored date is supplied separately when the SELECT is built.
        query = re.sub(r"(\bmodified_at\s+LIKE\s+'\d{4}-\d{2}-\d{2}) +%'", r"\g<1>%'", query, count=1, flags=re.I)
        if not name and not query:
            continue
        if not name or not query:
            raise ValueError('Sheet row ' + str(number) + ' needs a chart in column A and a query in column C')
        try:
            literal = parse_template(query)['chart']
        except ValueError as exc:
            raise ValueError('Invalid SELECT query in sheet row ' + str(number)) from exc
        charts.append({'name': name, 'database_name': literal, 'query': query, 'sheet_row': number})
    return validate_catalog({**previous, 'charts': charts, 'range': 'A1:C10000',
        'imported_on': datetime.now(IST).date().isoformat(), 'refreshed_at': datetime.now(IST).isoformat()})


def refresh_catalog():
    import requests
    previous = read_catalog()
    # The standalone dashboard cannot invoke desktop connectors. Read Google's
    # public CSV export directly; do not alter sharing or write to the sheet.
    sheet_id = previous['spreadsheet_id']
    if not re.fullmatch(r'[A-Za-z0-9_-]+', sheet_id):
        raise ValueError('Invalid spreadsheet identifier')
    try:
        response = requests.get('https://docs.google.com/spreadsheets/d/' + sheet_id + '/export',
            params={'format': 'csv', 'gid': '2114995602', 'range': 'A1:C10000'}, timeout=30)
        response.raise_for_status()
        if 'text/csv' not in response.headers.get('Content-Type', '') or len(response.content) > 5_000_000:
            raise ValueError('The sheet did not return a supported CSV export')
        rows = list(csv.reader(io.StringIO(response.content.decode('utf-8-sig'))))
        if len(rows) >= 10000:
            raise ValueError('The sheet reached the 10,000-row refresh limit')
        data = catalog_from_rows(previous, rows)
    except (requests.RequestException, UnicodeError) as exc:
        raise ValueError('Could not read Google Sheet. Check access and network; the previous list was kept.') from exc
    temporary = None
    try:
        with tempfile.NamedTemporaryFile(mode='w', encoding='utf-8', dir=HERE, suffix='.tmp', delete=False) as handle:
            temporary = Path(handle.name)
            json.dump(data, handle, ensure_ascii=False, indent=2)
            handle.write('\n')
        os.replace(temporary, HERE / 'chart_queries.json')
    finally:
        if temporary and temporary.exists():
            temporary.unlink()
    return data


def parse_template(query):
    # Accept only the exact bounded read pattern imported from column C.
    # Sheet contents and client input can never introduce arbitrary SQL.
    pattern = (r"\s*SELECT\s+\*\s+FROM\s+charts\s+WHERE\s+modified_at\s+LIKE\s+"
               r"'(?P<date>\d{4}-\d{2}-\d{2})%'\s+AND\s+chart\s*=\s*'(?P<chart>[^'\\]*)'"
               r"\s+ORDER\s+BY\s+modified_at\s+(?P<direction>ASC|DESC)\s+LIMIT\s+(?P<limit>2)"
               r"\s*(?:\\G)?\s*;?\s*")
    match = re.fullmatch(pattern, query, flags=re.I)
    if not match:
        raise ValueError('Only the imported SELECT * FROM charts / date / chart / LIMIT 2 pattern is allowed')
    return match.groupdict()


def selection(day, chart, sample):
    date.fromisoformat(day)
    if not re.fullmatch(r'\d{4}-\d{2}-\d{2}', day):
        raise ValueError('Choose an ISO calendar date')
    if sample not in ('first', 'last', 'both', *RANK_MODES):
        raise ValueError('Unknown record selection')
    catalog = read_catalog()
    chosen = catalog['charts'] if chart == '__all__' else [c for c in catalog['charts'] if c['name'] == chart]
    if not chosen:
        raise ValueError('Choose a chart from the imported Google Sheet')
    return chosen


def sample_modes(sample):
    return {'both': ['first', 'last'], 'edges': ['top', 'bottom']}.get(sample, [sample])


def query_spec(item, day, sample):
    parsed = parse_template(item['query'])
    direction = 'DESC' if sample in ('last', 'bottom') else 'ASC'
    columns = (('CAST(this_week AS UNSIGNED)', 'modified_at', 'date', 'album_title')
               if sample in ('top', 'bottom') else ('modified_at', 'this_week', 'date', 'album_title'))
    order = ('modified_at ASC' if sample == 'all' else
             ', '.join(column + ' ' + direction for column in columns))
    limit = '' if sample == 'all' else ' LIMIT 5'
    # Preserve the chart literal from column C, including Spain's trailing space.
    sql = 'SELECT * FROM charts WHERE modified_at LIKE %s AND chart = %s ORDER BY ' + order + limit
    params = (day + '%', parsed['chart'])
    display = ("SELECT *\nFROM charts\nWHERE modified_at LIKE '" + day + "%'\n"
               "  AND chart = '" + parsed['chart'] + "'\nORDER BY " + order + limit + ';')
    return sql, params, display


def open_screen(on_event=None):
    return SCREEN_SESSION.acquire(on_event=on_event)


def clean_record(row):
    return {key: value.isoformat(sep=' ') if isinstance(value, datetime)
            else value.isoformat() if isinstance(value, date)
            else value.hex() if isinstance(value, bytes) else value for key, value in row.items()}


def note(job_id, message, **update):
    with LOCK:
        job = JOBS[job_id]
        job.update(update)
        job['events'].append({'time': datetime.now(IST).strftime('%H:%M:%S'), 'message': message})


def publisher_pages(pages, errors):
    captures = {url: {key: page[key] for key in ('entries', 'backend', 'fetched_at', 'evidence_file')}
                for url, page in pages.items()}
    captures.update({url: {'entries': [], 'error': error} for url, error in errors.items()})
    return captures


def creation_summary_sql(day):
    date.fromisoformat(day)
    if not re.fullmatch(r'\d{4}-\d{2}-\d{2}', day):
        raise ValueError('Choose an ISO calendar date')
    return ("SELECT TRIM(chart) AS chart_name, COUNT(*) AS records_created, MIN(created_at) AS first_created, "
            "MAX(created_at) AS last_created FROM charts WHERE created_at LIKE '" + day
            + "%' GROUP BY TRIM(chart) ORDER BY chart_name ASC")


def build_creation_summary(day, rows, catalog):
    found = {}
    for row in rows:
        name = str(row.get('chart_name') or '').strip()
        count = int(row['records_created'])
        if count < 1 or name in found:
            raise ValueError('Unexpected creation summary returned by the database')
        found[name] = {'chart': name, 'records_created': count,
                       'first_created': row.get('first_created'), 'last_created': row.get('last_created')}
    names = {item['name'] for item in catalog['charts']}
    charts = [found.get(item['name'], {'chart': item['name'], 'records_created': 0,
              'first_created': None, 'last_created': None}) for item in catalog['charts']]
    present = sum(item['records_created'] > 0 for item in charts)
    return {'date': day, 'field': 'created_at', 'fetched_at': datetime.now(IST).isoformat(),
            'charts': charts, 'total_charts': len(charts), 'charts_with_new_records': present,
            'charts_without_new_records': len(charts) - present,
            'total_new_records': sum(item['records_created'] for item in charts),
            'other_charts': [item for name, item in found.items() if name not in names],
            'query': creation_summary_sql(day)}


def run_creation_summary(job_id, day):
    global ACTIVE
    try:
        note(job_id, 'Using the shared music server connection…', stage='screen', progress=10)
        catalog = read_catalog()
        connection = open_screen(on_event=lambda message: note(job_id, message, stage='screen'))
        note(job_id, 'Counting records by chart using created_at…', stage='database', progress=40)
        rows = connection.execute_read(creation_summary_sql(day))
        summary = build_creation_summary(day, rows, catalog)
        note(job_id, 'Creation summary ready. SELECT only; no website requests.', state='complete',
             stage='complete', progress=100, summary=summary)
    except Exception as exc:
        error = validator.redact(str(exc))
        note(job_id, 'Creation summary could not finish: ' + error, state='error', stage='error', error=error)
    finally:
        with LOCK:
            ACTIVE = None


def run_tivo_creation_summary(job_id, day):
    global ACTIVE
    try:
        rosters = {
            'INTERNATIONAL_CHARTS': [item['name'] for item in read_catalog()['charts']],
            'top40charts': None,
            'lastfm': ['Top Artists', 'Top Tracks'],
            'BillboardRT': None,
        }
        connection = open_screen(on_event=lambda message: note(job_id, message, stage='screen'))
        evidence = {}
        for db in TIVO_DATABASES:
            try:
                rows = connection.execute_read(tivo_creation_sql(db, day))
                if len(rows) >= 501:
                    raise ValueError('Creation roster exceeded its bound')
                evidence[db] = creation_domain(db, rows, names=rosters[db])
            except (OSError, RuntimeError, ValueError, TypeError, KeyError):
                evidence[db] = {'charts': {}, 'unavailable': True}
        summary = {'date': day, 'fetched_at': datetime.now(IST).isoformat(), 'databases': evidence,
                   'rolling_roster': 'BillboardRT and top40charts use the 30-day creation window ending on the selected date; '
                                     'top40charts always includes USA Singles Top 40'}
        note(job_id, 'TiVo creation summary ready.', state='complete', stage='complete',
             progress=100, summary=summary)
    except Exception:
        note(job_id, 'TiVo creation summary unavailable.', state='error', stage='error',
             error='Could not read the configured creation rosters')
    finally:
        with LOCK:
            ACTIVE = None


def international_missing(connection, database_chart, results, pages):
    """Find publisher ranks absent from a bounded complete DB edition read."""
    candidates = defaultdict(set)
    for result in results:
        if result.get('edition_status') != 'matched':
            continue
        row = result['database']
        edition, url = row['date'], row['reference_url']
        if not re.fullmatch(r'\d{4}-\d{2}-\d{2}', str(edition)):
            continue
        candidates[edition].add(url)
    missing, problems = [], []
    for edition, urls in candidates.items():
        published = set()
        for url in urls:
            for entry in pages[url]['entries']:
                rank = str(entry.get('this_week', {}).get('value', ''))
                if (rank.isdecimal() and int(rank) > 0
                        and entry.get('date', {}).get('value') == edition
                        and validator.compare('chart', database_chart, entry.get('chart', {}).get('value'))):
                    published.add(int(rank))
        if not published:
            continue
        sql = INTERNATIONAL_EDITION_RANKS_SQL.format(chart=database_chart.encode().hex(), edition=edition)
        try:
            rows = connection.execute_read(sql)
        except RuntimeError as exc:
            problems.append(validator.redact(str(exc)))
            break
        if not rows or len(rows) >= 1001:
            problems.append('Could not establish the complete stored rank set for ' + edition)
            continue
        stored = {int(r['this_week']) for r in rows if str(r.get('this_week', '')).isdecimal()}
        missing.extend({'edition': edition, 'rank': rank} for rank in sorted(published - stored))
    return missing, problems


def run_job(job_id, chosen, day, sample):
    global ACTIVE
    directory = RUNS / job_id
    directory.mkdir(parents=True)
    (directory / 'evidence').mkdir()
    report = {'date': day, 'timezone': 'Asia/Kolkata', 'started_at': datetime.now(IST).isoformat(),
              'charts': [], 'origin': 'dashboard', 'sample_mode': sample,
              'execution': {'mode': 'screen', 'screen': 'chartmonitor', 'database': 'INTERNATIONAL_CHARTS'},
              'query_source': {'sheet': 'Sheet1', 'columns': 'A / C', 'url': read_catalog()['spreadsheet_url']}}
    connection = None
    records, counts = [], {}
    try:
        note(job_id, 'Using the shared music server connection…', stage='screen', progress=5)
        connection = open_screen(on_event=lambda message: note(job_id, message, stage='screen'))
        for index, item in enumerate(chosen):
            seen = {}
            modes = sample_modes(sample)
            parsed = parse_template(item['query'])
            count_sql = ("SELECT COUNT(*) AS total FROM charts WHERE modified_at LIKE '" + day
                         + "%' AND chart = '" + parsed['chart'] + "'")
            count_rows = connection.execute_read(count_sql)
            if len(count_rows) != 1 or 'total' not in count_rows[0]:
                raise RuntimeError('The monitoring window did not return an identifiable chart count')
            counts[item['name']] = int(count_rows[0]['total'])
            for mode in modes:
                _, _, display = query_spec(item, day, mode)
                fetched = connection.execute_read(display)
                if mode == 'all' and len(fetched) != counts[item['name']]:
                    raise RuntimeError('All-record read returned ' + str(len(fetched)) + ' rows, but the count was '
                                       + str(counts[item['name']]) + '. Data may have changed during the read; run validation again.')
                if mode in ('last', 'bottom'):
                    fetched.reverse()
                occurrences = Counter()
                for raw in fetched:
                    row = clean_record(raw)
                    if len(modes) == 1:
                        records.append(dict(row, sample=mode))
                        continue
                    # Match only overlap across the two reads, retaining duplicate DB rows.
                    identity = tuple(sorted(row.items()))
                    occurrences[identity] += 1
                    key = (identity, occurrences[identity])
                    if key in seen:
                        if seen[key]['sample'] != mode:
                            seen[key]['sample'] = sample
                        continue
                    row['sample'] = mode
                    seen[key] = row
                    records.append(row)
            note(job_id, item['name'] + ': read from the chartmonitor monitoring window (' + str(counts[item['name']]) + ' daily rows)',
                 stage='database', progress=8 + round(32 * (index + 1) / len(chosen)))
        (directory / 'database_samples.json').write_text(json.dumps(records, ensure_ascii=False, default=str, indent=2))
        by_url = defaultdict(list)
        for row in records:
            by_url[row.get('reference_url') or ''].append(row)
        pages, errors = {}, {}
        note(job_id, 'Reading ' + str(len(by_url)) + ' reference website(s)…', stage='website', progress=42)
        with ThreadPoolExecutor(max_workers=4) as pool:
            futures = {pool.submit(validator.fetch_page, url, target, directory / 'evidence'): url
                       for url, target in by_url.items()}
            for index, future in enumerate(as_completed(futures)):
                url = futures[future]
                try:
                    pages[url] = future.result()
                    message = 'Website checked: ' + (urlsplit(url).hostname or 'reference')
                except Exception as exc:
                    errors[url] = validator.redact(str(exc))
                    message = 'Website unavailable: ' + (urlsplit(url).hostname or 'empty reference URL')
                note(job_id, message, progress=45 + round(45 * (index + 1) / max(1, len(by_url))))
        report['publisher_pages'] = publisher_pages(pages, errors)
        for item in chosen:
            selected = [r for r in records if str(r.get('chart', '')).strip() == item['name']]
            results = [validator.validate_record(r, pages.get(r.get('reference_url')), errors.get(r.get('reference_url'), 'Source unavailable')) for r in selected]
            statuses = [f['status'] for r in results for f in r['fields'].values()]
            missing, problems = international_missing(connection, parse_template(item['query'])['chart'], results, pages)
            state = ('NO RECORDS FOR VALIDATION DATE' if not selected else 'MISMATCHES FOUND' if missing or 'incorrect' in statuses
                     else 'INCOMPLETE VERIFICATION' if problems or 'unverified' in statuses else 'ALL FIELDS MATCH')
            report['charts'].append({'chart': item['name'], 'count': counts[item['name']], 'state': state, 'records': results,
                                     'confirmed_missing': missing, 'rank_coverage_errors': problems})
        report['finished_at'] = datetime.now(IST).isoformat()
        validator.write_report(report, directory)
        note(job_id, 'Validation complete. Local report saved.', state='complete', stage='complete', progress=100,
             report=report, report_id=report_token(directory / 'report.json'))
    except Exception as exc:
        error = validator.redact(str(exc))
        note(job_id, 'Validation could not finish: ' + error, state='error', stage='error', error=error)
    finally:
        with LOCK:
            ACTIVE = None


def monitor_options(kind, body):
    allowed = {'sample'}
    if kind in ('singles', 'lastfm'):
        allowed.add('date')
    if kind == 'lastfm':
        allowed.add('chart')
    if not isinstance(body, dict) or set(body) - allowed:
        raise ValueError('Unexpected monitoring option')
    sample = body.get('sample', 'top' if kind == 'lastfm' else 'edges')
    chart = body.get('chart', '__all__')
    if sample not in RANK_MODES or chart not in ('__all__', 'Top Artists', 'Top Tracks'):
        raise ValueError('Invalid chart or row selection')
    day = body.get('date', datetime.now(IST).date().isoformat())
    if not isinstance(day, str) or date.fromisoformat(day).isoformat() != day:
        raise ValueError('Use a valid date in YYYY-MM-DD format')
    return day, chart, sample


def run_monitor_job(job_id, day, database, chart, sample):
    global ACTIVE
    directory = RUNS / job_id
    try:
        directory.mkdir(parents=True)
        note(job_id, 'Reading ' + database + ' through the monitoring window…', stage='database', progress=5)
        connection = open_screen(on_event=lambda message: note(job_id, message, stage='screen'))
        report = {'date': day, 'timezone': 'Asia/Kolkata', 'started_at': datetime.now(IST).isoformat(),
                  'origin': database, 'execution': {'database': database, 'screen': 'chartmonitor'}}
        if database == 'TOP40CHARTSDB':
            from top40_monitor import monitor as monitor_singles
            report.update(monitor_singles(connection, directory, day, sample=sample))
        elif database == 'LASTFM_NEW':
            from lastfm_monitor import monitor as monitor_lastfm
            report.update(monitor_lastfm(connection, directory, day, api_key=LASTFM_API_KEY, selection=chart, sample=sample))
        else:
            from billboard_monitor import monitor
            report.update(monitor(connection, directory, sample=sample))
        report['finished_at'] = datetime.now(IST).isoformat()
        validator.write_report(report, directory)
        note(job_id, database + ' report saved.', state='complete', stage='complete', progress=100,
             report_id=report_token(directory / 'report.json'))
    except Exception as exc:
        error = validator.redact(str(exc))
        if database == 'LASTFM_NEW':
            key = LASTFM_API_KEY or os.environ.get('LASTFM_API_KEY')
            if key:
                error = error.replace(key, '[REDACTED]')
        note(job_id, error, state='error', stage='error', error=error)
    finally:
        with LOCK:
            ACTIVE = None


def report_token(path):
    return hashlib.sha256(str(path.resolve()).encode()).hexdigest()[:20]


def report_archive(filename):
    """Package only saved report artifacts; never include project configuration."""
    root = filename.parent
    files = [root / name for name in ('report.html', 'report.json', 'database_samples.json', 'comparison_changes.json')]
    files += [p for p in (root / 'evidence').glob('*.json') if re.fullmatch(r'[a-f0-9]{16}\.json', p.name)]
    output = io.BytesIO()
    with zipfile.ZipFile(output, 'w', compression=zipfile.ZIP_DEFLATED) as archive:
        for path in files:
            if path.is_file() and not path.is_symlink():
                archive.write(path, path.relative_to(root).as_posix())
        archive.writestr('READ_ME.txt', 'Extract this ZIP, then open report.html in your browser.\n'
            'report.json contains the comparison data. evidence/ contains captured website HTML inside JSON files.\n'
            'The report can be read without VPN or a running dashboard. External website/image links need internet.\n'
            'These files are a saved snapshot; opening them does not run database queries.\n')
    return output.getvalue()


def report_index():
    found = {}
    for root in REPORT_ROOTS:
        if root.exists():
            for path in root.glob('*/report.json'):
                found[report_token(path)] = path
    return found


def save_artist_recheck(token, text, chart='Top Artists'):
    from lastfm_monitor import recheck_chart
    source = report_index().get(token)
    if not source or source.is_symlink() or source.parent.resolve().parent != RUNS.resolve():
        raise ValueError('Choose a local Last.fm database report')
    report = json.loads(source.read_text(encoding='utf-8'))
    if report.get('origin') != 'LASTFM_NEW' or (report.get('recheck') and not report['recheck'].get('browser_import')):
        raise ValueError('Choose an original Last.fm database run')
    now = datetime.now(IST)
    target = RUNS / (now.strftime('%Y-%m-%d_%H%M%S') + '_lastfm_' + uuid.uuid4().hex[:8])
    with tempfile.TemporaryDirectory(dir=RUNS) as temp:
        directory = Path(temp) / 'capture'
        recheck_chart(report, text, directory, chart)
        report['started_at'] = now.isoformat()
        report['finished_at'] = datetime.now(IST).isoformat()
        report['recheck']['report_id'] = token
        samples = [r['database'] for c in report['charts'] for r in c['records']]
        (directory / 'database_samples.json').write_text(json.dumps(samples, ensure_ascii=False), encoding='utf-8')
        for item in (source.parent / 'evidence').glob('*.json'):
            if re.fullmatch(r'[a-f0-9]{16}\.json', item.name) and not item.is_symlink():
                copy = directory / 'evidence' / item.name
                if not copy.exists():
                    copy.write_bytes(item.read_bytes())
        validator.write_report(report, directory)
        directory.rename(target)
    return report_token(target / 'report.json')


def summarize_report(token, path):
    report = json.loads(path.read_text())
    charts = report.get('charts', [])
    counts = Counter(f['status'] for c in charts for r in c['records'] for f in r['fields'].values())
    return {'id': token, 'date': report.get('date'), 'started_at': report.get('started_at'),
            'chart_count': len(charts), 'chart': charts[0]['chart'] if len(charts) == 1 else 'All charts',
            'records': sum(len(c['records']) for c in charts), 'counts': counts,
            'origin': report.get('origin', 'saved report')}


class Handler(BaseHTTPRequestHandler):
    def log_message(self, fmt, *args):
        # Request paths contain only dates/chart IDs; no credentials are accepted over HTTP.
        print(self.log_date_time_string(), fmt % args, flush=True)

    def respond(self, body, status=200, content_type='application/json; charset=utf-8', download_name=None):
        if isinstance(body, (dict, list)):
            body = json.dumps(body, ensure_ascii=False, default=str).encode()
        elif isinstance(body, str):
            body = body.encode()
        self.send_response(status)
        self.send_header('Content-Type', content_type)
        if download_name:
            self.send_header('Content-Disposition', 'attachment; filename="' + download_name + '"')
        self.send_header('Cache-Control', 'no-store')
        self.send_header('X-Content-Type-Options', 'nosniff')
        self.send_header('X-Frame-Options', 'DENY')
        self.send_header('Referrer-Policy', 'no-referrer')
        self.send_header('Content-Length', str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def trusted_request(self):
        host = self.headers.get('Host', '')
        if host not in ('127.0.0.1:' + str(PORT), 'localhost:' + str(PORT)):
            return False
        origin = self.headers.get('Origin')
        return not origin or origin in ('http://127.0.0.1:' + str(PORT), 'http://localhost:' + str(PORT))

    def do_GET(self):
        if not self.trusted_request():
            return self.respond({'error': 'Local requests only'}, 403)
        parsed = urlsplit(self.path)
        path = parsed.path
        query = parse_qs(parsed.query)
        try:
            if path in ('/', '/app.js', '/styles.css'):
                filename = {'/': 'index.html', '/app.js': 'app.js', '/styles.css': 'styles.css'}[path]
                kind = {'/': 'text/html', '/app.js': 'text/javascript', '/styles.css': 'text/css'}[path]
                return self.respond((HERE / 'static' / filename).read_bytes(), content_type=kind + '; charset=utf-8')
            hourly = re.fullmatch(r'/hourly/(' + RUN_ID_PATTERN + r')/?', path)
            if hourly:
                saved = PROJECT / 'reports' / 'hourly' / (hourly.group(1) + '.html')
                if not saved.is_file() or saved.is_symlink():
                    return self.respond({'error': 'Hourly report not found'}, 404)
                return self.respond(saved.read_bytes(), content_type='text/html; charset=utf-8')
            if path == '/api/config':
                data = read_catalog()
                return self.respond({**data, 'today': datetime.now(IST).date().isoformat(),
                    'fields': validator.FIELDS, 'timezone': 'Asia/Kolkata', 'database_mode': 'read-only',
                    'lastfm_tracks_import': True, 'rank_selection': True, 'lastfm_import': True, 'active_job': ACTIVE, 'execution_mode': 'screen', 'screen_name': 'chartmonitor', 'screen_window': 'dedicated monitor'})
            if path == '/api/preview':
                day = query.get('date', [''])[0]
                sample = query.get('sample', ['first'])[0]
                chosen = selection(day, query.get('chart', [''])[0], sample)
                previews = [{'chart': item['name'], 'sample': mode, 'sql': query_spec(item, day, mode)[2]}
                            for item in chosen for mode in (sample_modes(sample))]
                return self.respond({'queries': previews})
            if path == '/api/history':
                items = []
                for token, filename in report_index().items():
                    try:
                        items.append(summarize_report(token, filename))
                    except (ValueError, KeyError, OSError):
                        continue
                return self.respond(sorted(items, key=lambda x: x.get('started_at') or x['date'], reverse=True)[:60])
            if path.startswith('/api/jobs/'):
                with LOCK:
                    job = JOBS.get(path.rsplit('/', 1)[-1])
                    if job is None:
                        return self.respond({'error': 'Run not found'}, 404)
                    return self.respond(job)
            evidence_match = re.fullmatch(r'/report/([a-f0-9]{20})/evidence/([a-f0-9]{16}\.json)', path)
            if evidence_match:
                filename = report_index().get(evidence_match.group(1))
                if not filename:
                    return self.respond({'error': 'Report not found'}, 404)
                evidence = filename.parent / 'evidence' / evidence_match.group(2)
                if not evidence.is_file():
                    return self.respond({'error': 'Source snapshot not found'}, 404)
                return self.respond(evidence.read_bytes())
            download_match = re.fullmatch(r'/api/reports/([a-f0-9]{20})/download', path)
            if download_match:
                token = download_match.group(1)
                filename = report_index().get(token)
                if not filename or not filename.with_suffix('.html').is_file():
                    return self.respond({'error': 'Saved report not found'}, 404)
                return self.respond(report_archive(filename), content_type='application/zip',
                                    download_name='chart-validation-' + token + '.zip')
            report_match = re.fullmatch(r'/report/([a-f0-9]{20})/?', path)
            if path.startswith('/api/reports/') or report_match:
                token = report_match.group(1) if report_match else path.rsplit('/', 1)[-1]
                filename = report_index().get(token)
                if not filename:
                    return self.respond({'error': 'Report not found'}, 404)
                if report_match:
                    body = filename.with_suffix('.html').read_text()
                    body = body.replace('<html lang="en">', '<html lang="en"><base href="/report/' + token + '/">', 1)
                    body = body.replace('<h1>', '<p><a href="/api/reports/' + token + '/download" download>⬇ Save to local (ZIP)</a></p><h1>', 1)
                    return self.respond(body, content_type='text/html; charset=utf-8')
                return self.respond(json.loads(filename.read_text()))
            return self.respond({'error': 'Not found'}, 404)
        except (ValueError, KeyError, TypeError) as exc:
            return self.respond({'error': str(exc)}, 400)
        except Exception as exc:
            return self.respond({'error': validator.redact(str(exc))}, 500)

    def do_POST(self):
        global ACTIVE
        if not self.trusted_request():
            return self.respond({'error': 'Local requests only'}, 403)
        if self.path not in ('/api/runs', '/api/charts/refresh', '/api/crawl-summary', '/api/tivo-creation-summary', '/api/lastfm-artists', '/api/lastfm-tracks', *MONITOR_ROUTES):
            return self.respond({'error': 'Not found'}, 404)
        if not self.headers.get('Content-Type', '').startswith('application/json'):
            return self.respond({'error': 'JSON is required'}, 415)
        try:
            length = int(self.headers.get('Content-Length', '0'))
            if length < 2 or length > (100000 if self.path == '/api/lastfm-tracks' else 16000):
                raise ValueError('Invalid request size')
            body = json.loads(self.rfile.read(length))
            if self.path in ('/api/lastfm-artists', '/api/lastfm-tracks'):
                chart = 'Top Tracks' if self.path.endswith('-tracks') else 'Top Artists'
                if not isinstance(body, dict) or set(body) != {'report_id', 'text'}:
                    raise ValueError('Expected a report and chart capture')
                return self.respond({'report_id': save_artist_recheck(body['report_id'], body['text'], chart)})
            if self.path in MONITOR_ROUTES:
                kind, database = MONITOR_ROUTES[self.path]
                day, chart, sample = monitor_options(kind, body)
                with LOCK:
                    if ACTIVE:
                        return self.respond({'error': 'A validation is already running', 'job_id': ACTIVE}, 409)
                    job_id = datetime.now(IST).strftime('%Y-%m-%d_%H%M%S') + f'_{kind}_' + uuid.uuid4().hex[:8]
                    JOBS[job_id] = {'id': job_id, 'state': 'running', 'stage': 'queued', 'progress': 0,
                                    'kind': kind, 'date': day, 'chart': chart, 'sample': sample, 'events': []}
                    ACTIVE = job_id
                threading.Thread(target=run_monitor_job, args=(job_id, day, database, chart, sample), daemon=True).start()
                return self.respond({'job_id': job_id}, 202)
            if self.path == '/api/tivo-creation-summary':
                if not isinstance(body, dict) or set(body) != {'date'}:
                    raise ValueError('Only a validation date is accepted')
                day = body['date']
                if validate_day(day) != datetime.now(IST).date():
                    raise ValueError('The daily TiVo workflow checks today in India')
                with LOCK:
                    if ACTIVE:
                        return self.respond({'error': 'Wait for the current database task to finish'}, 409)
                    job_id = datetime.now(IST).strftime('%Y-%m-%d_%H%M%S') + '_tivo_' + uuid.uuid4().hex[:8]
                    JOBS[job_id] = {'id': job_id, 'kind': 'tivo-creation-summary', 'state': 'running',
                                    'stage': 'queued', 'progress': 0, 'date': day, 'events': []}
                    ACTIVE = job_id
                threading.Thread(target=run_tivo_creation_summary, args=(job_id, day), daemon=True).start()
                return self.respond({'job_id': job_id}, 202)
            if self.path == '/api/crawl-summary':
                day = body['date']
                creation_summary_sql(day)
                with LOCK:
                    if ACTIVE:
                        return self.respond({'error': 'Wait for the current database task to finish', 'job_id': ACTIVE}, 409)
                    job_id = datetime.now(IST).strftime('%Y-%m-%d_%H%M%S') + '_created_' + uuid.uuid4().hex[:8]
                    JOBS[job_id] = {'id': job_id, 'kind': 'crawl-summary', 'state': 'running', 'stage': 'queued',
                                    'progress': 0, 'date': day, 'events': []}
                    ACTIVE = job_id
                threading.Thread(target=run_creation_summary, args=(job_id, day), daemon=True).start()
                return self.respond({'job_id': job_id}, 202)
            if self.path == '/api/charts/refresh':
                with LOCK:
                    if ACTIVE:
                        return self.respond({'error': 'Wait for the current validation to finish before refreshing charts'}, 409)
                    return self.respond(refresh_catalog())
            day, chart, sample = body['date'], body['chart'], body.get('sample', 'first')
            chosen = selection(day, chart, sample)
            with LOCK:
                if ACTIVE:
                    return self.respond({'error': 'A validation is already running', 'job_id': ACTIVE}, 409)
                job_id = datetime.now(IST).strftime('%Y-%m-%d_%H%M%S') + '_' + uuid.uuid4().hex[:8]
                JOBS[job_id] = {'id': job_id, 'state': 'running', 'stage': 'queued', 'progress': 0,
                                'date': day, 'chart': chart, 'sample': sample, 'events': []}
                ACTIVE = job_id
            threading.Thread(target=run_job, args=(job_id, chosen, day, sample), daemon=True).start()
            return self.respond({'job_id': job_id}, 202)
        except (ValueError, KeyError, TypeError) as exc:
            return self.respond({'error': str(exc)}, 400)


def main():
    global PORT, LASTFM_API_KEY
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--port', type=int, default=8765)
    parser.add_argument('--prompt-credentials', action='store_true', help='Enable live reads with credentials entered at the local terminal')
    args = parser.parse_args()
    PORT = args.port
    if args.prompt_credentials:
        if not sys.stdin.isatty():
            parser.error('--prompt-credentials needs an interactive terminal')
        from getpass import getpass
        ssh_password = getpass('Music server SSH/sudo password: ')
        db_password = getpass('Read-only monitoring DB login password: ')
        if not ssh_password or not db_password:
            parser.error('Both credentials are required for live checks')
        if not os.environ.get('LASTFM_API_KEY'):
            LASTFM_API_KEY = getpass('Last.fm API key (optional, Enter to skip): ').strip() or None
        SCREEN_SESSION.factory = lambda on_event: ScreenConnection(on_event, ssh_password, db_password)
    catalog = read_catalog()
    print('Chart validation dashboard: http://127.0.0.1:' + str(PORT), flush=True)
    print(str(len(catalog['charts'])) + ' Google Sheet query templates loaded. Database access: READ ONLY.', flush=True)
    http = ThreadingHTTPServer(('127.0.0.1', PORT), Handler)
    try:
        http.serve_forever()
    finally:
        http.server_close()
        SCREEN_SESSION.close()


if __name__ == '__main__':
    main()
