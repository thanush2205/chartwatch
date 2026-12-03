"""Build the four-database Chartwatch WhatsApp digest and local detail page."""
from html import escape
import re

DATABASES = (
    ('BILLBOARDRT', 'Billboard'),
    ('TOP40CHARTS', 'Top40Charts'),
    ('LASTFM', 'Last.fm'),
    ('INTERNATIONAL_CHARTS', 'International Charts'),
)
RUN_ID_PATTERN = r'\d{4}-\d{2}-\d{2}_\d{6}'
BUTTON_LABEL = 'View more details'


def summarize(reports, findings):
    failed = {}
    for database, chart, *_ in findings:
        failed.setdefault(database, set()).add(chart)
    result = {}
    for database, label in DATABASES:
        report = reports.get(database)
        if report is None:
            result[database] = dict(label=label, total=None, failed=None, charts=[])
            continue
        charts = []
        for chart in report['charts']:
            name = chart['chart']
            is_failed = ' '.join(name.split())[:100] in failed.get(database, set())
            sample_records = chart.get('records', [])
            if database == 'TOP40CHARTS' and sample_records:
                row = sample_records[0]
                core = ('song_title', 'artist_title', 'this_week')
                if (row.get('edition_status') == 'matched' and
                        all(row['fields'].get(k, {}).get('status') == 'correct' for k in core) and
                        chart['state'] != 'MISMATCHES FOUND'):
                    chart = dict(chart, state='Title, artist and rank matched')
            charts.append(dict(name=name, status=chart['state'], samples=len(chart.get('records', [])),
                               failed=is_failed))
        result[database] = dict(label=label, total=len(charts),
                                failed=sum(chart['failed'] for chart in charts), charts=charts)
    return result


def active_counts(summary):
    if summary['total'] is None:
        return 'verification unavailable'
    return f"{summary['total']} charts, {summary['failed']} failed"


def singles_status(summary):
    if not summary['charts']:
        return 'verification unavailable'
    chart = summary['charts'][0]
    if not chart['samples']:
        return 'no records for selected date'
    if chart['failed']:
        return 'high-priority mismatch'
    return chart['status'].lower() + ' (1 sampled row)'


def lastfm_status(summary):
    if not summary['charts']:
        return 'verification unavailable'
    labels = []
    for chart in summary['charts']:
        status = chart['status']
        if not chart['samples']:
            value = 'no rows'
        elif status.startswith(('CURRENT GLOBAL LISTING COMPARED', 'CURRENT COUNTRY LISTING COMPARED')):
            value = 'current listing compared'
        elif status.startswith(('CURRENT GLOBAL LISTING DIFFERS', 'CURRENT COUNTRY LISTING DIFFERS')):
            value = 'current listing differs'
        else:
            value = 'verification unavailable'
        labels.append(chart['name'] + ': ' + value)
    return ', '.join(labels)


def components(day, summaries, run_id):
    if not re.fullmatch(RUN_ID_PATTERN, run_id):
        raise ValueError('Invalid digest run ID')
    values = [str(day), active_counts(summaries['BILLBOARDRT']),
              singles_status(summaries['TOP40CHARTS']), lastfm_status(summaries['LASTFM']), active_counts(summaries['INTERNATIONAL_CHARTS'])]
    slots = {f'body_{i}': {'type': 'text', 'value': value} for i, value in enumerate(values, 1)}
    slots['button_1'] = {'subtype': 'url', 'type': 'text', 'value': run_id}
    return slots


def preview(day, summaries):
    return '\n'.join([f'TiVo chart check for {day}',
                      'Billboard: ' + active_counts(summaries['BILLBOARDRT']),
                      'Top40Charts: ' + singles_status(summaries['TOP40CHARTS']), 'Last.fm: ' + lastfm_status(summaries['LASTFM']),
                      'International Charts: ' + active_counts(summaries['INTERNATIONAL_CHARTS']),
                      'Open the report for chart details.'])


def render_details(day, summaries, results):
    blocks = []
    for key, label in DATABASES:
        row = summaries[key]
        content = '<p>Monitoring is inactive for this database.</p>'
        if row['total'] is not None:
            content = f"<p>{row['total']} charts · {row['failed']} high-priority failures</p>"
            token = results.get(key, {}).get('report_id', '')
            if re.fullmatch(r'[a-f0-9]{20}', token):
                content += f'<p><a href="/?report={token}">Open validation report</a></p>'
            content += '<table><thead><tr><th>Chart</th><th>Status</th><th>Samples</th></tr></thead><tbody>'
            for chart in sorted(row['charts'], key=lambda item: (not item['failed'], item['name'].casefold())):
                status = 'High priority' if chart['failed'] else chart['status']
                content += f"<tr><td>{escape(chart['name'])}</td><td>{escape(status)}</td><td>{chart['samples']}</td></tr>"
            content += '</tbody></table>'
        elif results.get(key, {}).get('error'):
            content = '<p>This run could not verify the database. See the local hourly log.</p>'
        blocks.append(f'<details name="database"><summary>{escape(label)}</summary>{content}</details>')
    return (f'<!doctype html><html lang="en"><meta charset="utf-8"><meta name="viewport" '
            f'content="width=device-width,initial-scale=1"><title>TiVo Chartwatch · {escape(str(day))}</title>'
            '<style>body{font:16px system-ui;background:#f8fafc;color:#172033;max-width:52rem;margin:2rem auto;'
            'padding:0 1rem}details{background:white;border:1px solid #dbe2ea;border-radius:.5rem;'
            'margin:.8rem 0;padding:.8rem}summary{cursor:pointer;font-weight:650;padding:.4rem}table{width:100%;'
            'border-collapse:collapse}td,th{text-align:left;padding:.5rem;border-bottom:1px solid #dbe2ea}'
            'a{color:#184c98}</style>'
            f'<h1>TiVo Chartwatch</h1><p>{escape(str(day))} · Select a database to see its chart status.</p>'
            '<p>Failures count charts with confirmed high-priority findings. A full check may still be incomplete.</p>'
            + ''.join(blocks) + '</html>')
