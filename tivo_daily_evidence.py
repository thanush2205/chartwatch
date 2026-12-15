"""Read per-day creation counts and phase-scoped quality from ChartWatch."""
import json
import re
from datetime import date, datetime, time as wall_time
from time import monotonic, sleep
from urllib.error import URLError
from urllib.parse import urlsplit
from urllib.request import HTTPRedirectHandler, ProxyHandler, Request, build_opener
from zoneinfo import ZoneInfo


IST = ZoneInfo('Asia/Kolkata')
WINDOWS = {'morning': (wall_time(9, 15), wall_time(16)), 'afternoon': (wall_time(16), None)}
DATABASES = ('INTERNATIONAL_CHARTS', 'BillboardRT', 'top40charts', 'lastfm')
ROUTES = {
    'INTERNATIONAL_CHARTS': ('INTERNATIONAL_CHARTS', '/api/runs', {'chart': '__all__', 'sample': 'both'}),
    'BillboardRT': ('BILLBOARDRT', '/api/billboard-runs', {}),
    'top40charts': ('TOP40CHARTSDB', '/api/usa-singles', {}),
    'lastfm': ('LASTFM_NEW', '/api/lastfm-runs', {}),
}
REPORT_ID = re.compile(r'[a-f0-9]{20}')
JOB_ID = re.compile(r'[a-z0-9_-]{1,100}')
MAX_RESPONSE = 24 * 1024 * 1024
FAILURES = (URLError, OSError, RuntimeError, ValueError, TypeError, KeyError)


def validate_day(day):
    if not isinstance(day, str) or not re.fullmatch(r'[0-9]{4}-[0-9]{2}-[0-9]{2}', day):
        raise ValueError('Expected YYYY-MM-DD')
    return date.fromisoformat(day)


def in_phase(stamp, day, phase, now):
    try:
        instant = datetime.fromisoformat(stamp)
    except (TypeError, ValueError):
        return False
    if instant.tzinfo is None:
        return False
    instant = instant.astimezone(IST)
    lower, upper = WINDOWS[phase]
    return (instant.date() == validate_day(day) and instant <= now
            and instant.time() >= lower and (upper is None or instant.time() < upper))


def creation_domain(database, rows, *, names):
    """Map the aggregate to the configured or 30-day observed roster."""
    if database not in DATABASES or (names is None and database not in {'BillboardRT', 'top40charts'}):
        raise ValueError('Unrecognized roster')
    found = {}
    for row in rows:
        name = row['chart_name']
        if not isinstance(name, str) or not name.strip() or name.strip() in found:
            raise ValueError('Invalid or duplicate chart name')
        count = row['records_created']
        if type(count) is not int and not (isinstance(count, str) and re.fullmatch(r'[0-9]+', count)):
            raise ValueError('Invalid aggregate count')
        if int(count) < 0:
            raise ValueError('Invalid aggregate count')
        found[name.strip()] = int(count)
    if names is None:
        additions = {'USA Singles Top 40'} if database == 'top40charts' else set()
        names = sorted(set(found).union(additions), key=str.casefold)
    elif (len(names) != len(set(names)) or
          (database != 'INTERNATIONAL_CHARTS' and set(found) - set(names))):
        raise ValueError('Known roster does not match aggregate')
    return {'charts': {name: found.get(name, 0) for name in names}, 'unavailable': not bool(names)}


class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


class Dashboard:
    def __init__(self, origin):
        url = urlsplit(origin)
        if (url.scheme != 'http' or url.hostname not in {'127.0.0.1', '::1', 'localhost'}
                or url.username is not None or url.password is not None
                or url.path not in ('', '/') or url.query or url.fragment):
            raise ValueError('ChartWatch must be an HTTP loopback origin')
        self.origin = origin.rstrip('/')
        self.http = build_opener(ProxyHandler({}), NoRedirect())

    def request(self, path, payload=None):
        data = json.dumps(payload).encode() if payload is not None else None
        request = Request(self.origin + path, data=data, headers={'Content-Type': 'application/json'})
        with self.http.open(request, timeout=20) as response:
            body = response.read(MAX_RESPONSE + 1)
        if len(body) > MAX_RESPONSE:
            raise RuntimeError('ChartWatch response exceeded its bound')
        return json.loads(body)

    def job(self, route, payload, deadline):
        if monotonic() >= deadline:
            raise RuntimeError('ChartWatch check timed out')
        job_id = self.request(route, payload)['job_id']
        if not JOB_ID.fullmatch(job_id):
            raise ValueError('Invalid dashboard job ID')
        while monotonic() < deadline:
            job = self.request('/api/jobs/' + job_id)
            if job['state'] == 'complete':
                return job
            if job['state'] != 'running':
                raise RuntimeError('ChartWatch could not complete this job')
            sleep(min(5, max(0, deadline - monotonic())))
        raise RuntimeError('ChartWatch check timed out')

    def report(self, report_id):
        if not isinstance(report_id, str) or not REPORT_ID.fullmatch(report_id):
            raise ValueError('Invalid report identifier')
        return self.request('/api/reports/' + report_id)


def _creation_summary(client, day):
    return client.job('/api/tivo-creation-summary', {'date': day}, monotonic() + 190)['summary']


def checked_report(report, physical_database, day, phase, now):
    if (report.get('date') != day or report.get('execution', {}).get('database') != physical_database
            or not in_phase(report.get('started_at'), day, phase, now)
            or not in_phase(report.get('finished_at'), day, phase, now)):
        return False
    charts = report.get('charts')
    if not isinstance(charts, list) or not charts or any(not isinstance(chart, dict) for chart in charts):
        return False
    names = {chart.get('chart') for chart in charts}
    if physical_database == 'INTERNATIONAL_CHARTS':
        return report.get('sample_mode') == 'both' and len(names) > 1 and len(names) == len(charts)
    if physical_database == 'TOP40CHARTSDB':
        return names == {'USA Singles Top 40'} and len(charts) == 1
    if physical_database == 'LASTFM_NEW':
        return names == {'Top Artists', 'Top Tracks'} and len(charts) == 2
    return len(names) == len(charts)


def _validation_reports(client, day, phase, clock, refresh_validation):
    by_database = {}
    try:
        saved = client.request('/api/history')
    except FAILURES:
        saved = []
    if not isinstance(saved, list):
        saved = []
    for db, (physical_db, route, params) in ROUTES.items():
        candidates = [row for row in saved if isinstance(row, dict) and
                      row.get('origin') == ('dashboard' if db == 'INTERNATIONAL_CHARTS' else physical_db)
                      and row.get('date') == day and in_phase(row.get('started_at'), day, phase, clock())]
        for candidate in candidates:
            try:
                report = client.report(candidate['id'])
                if checked_report(report, physical_db, day, phase, clock()):
                    by_database[db] = report
                    break
            except FAILURES:
                continue
    if refresh_validation:
        deadline = monotonic() + 26 * 60
        for db, (physical_db, route, params) in ROUTES.items():
            if db in by_database:
                continue
            try:
                body = dict(params) if db == 'BillboardRT' else dict(params, date=day)
                job = client.job(route, body, deadline)
                report = client.report(job['report_id'])
                if checked_report(report, physical_db, day, phase, clock()):
                    by_database[db] = report
            except FAILURES:
                continue
    return by_database


def quality(chart):
    if not isinstance(chart, dict):
        return [], True
    issues = []
    if chart.get('confirmed_missing'):
        issues.append('publisher ranks missing from the stored edition')
    records = chart.get('records', [])
    compared = bool(records)
    if chart.get('error') or chart.get('rank_coverage_errors'):
        compared = False
    for row in records:
        if row.get('edition_status') != 'matched':
            compared = False
            continue
        fields = row.get('fields', {})
        title = 'song_title' if 'song_title' in fields else 'album_title'
        required = {title, 'artist_title', 'this_week'}
        states = {key: fields.get(key, {}).get('status') for key in required}
        if 'incorrect' in states.values():
            issues.append('title, artist, or rank differs from the matching edition')
        if any(state not in {'correct', 'incorrect'} for state in states.values()):
            compared = False
    return sorted(set(issues)), not compared


def collect(day, phase, *, base_url, now=None, refresh_validation=False):
    """Collect exact new-row counts; absent source evidence cannot become a pass."""
    validate_day(day)
    if phase not in WINDOWS:
        raise ValueError('Expected morning or afternoon phase')
    clock = (lambda: now) if now is not None else (lambda: datetime.now(IST))
    client = Dashboard(base_url)
    fallback = {db: {'charts': {}, 'unavailable': True} for db in DATABASES}
    try:
        summary = _creation_summary(client, day)
        if summary['date'] != day or not in_phase(summary['fetched_at'], day, phase, clock()):
            return fallback
    except FAILURES:
        return fallback
    reports = _validation_reports(client, day, phase, clock, refresh_validation)
    for db in DATABASES:
        try:
            counts = summary['databases'][db]
            if counts['unavailable'] or not counts['charts']:
                continue
            checks = {}
            for chart in reports.get(db, {}).get('charts', []):
                name = chart['chart'].strip()
                checks[name] = chart if name not in checks else None
            evidence = {}
            for name, count in counts['charts'].items():
                if not isinstance(name, str) or type(count) is not int or count < 0:
                    raise ValueError('Invalid ChartWatch aggregate response')
                issues, unverified = quality(checks.get(name))
                evidence[name] = {'records': count, 'issues': issues, 'unverified': unverified if count else False}
            fallback[db] = {'charts': evidence, 'unavailable': False}
        except FAILURES:
            continue
    return fallback
