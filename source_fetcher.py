"""Direct HTTP fetching, public-site pagination, and normal browser fallback."""
from datetime import datetime
import hashlib
import json
import os
import re
import shutil
from urllib.parse import urljoin, urlsplit
from zoneinfo import ZoneInfo

from bs4 import BeautifulSoup
import requests
import direct_sources

AGENT = 'Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36'


def decode(response):
    # Honor HTML charset declarations (notably Oricon's Shift-JIS).
    return str(BeautifulSoup(response.content, 'html.parser'))


def augment(markup, url, targets, session):
    soup = BeautifulSoup(markup, 'html.parser')
    host = (urlsplit(url).hostname or '').removeprefix('www.')
    ranks = {int(r['this_week']) for r in targets if str(r.get('this_week', '')).isdigit()}
    if host == 'irma.ie':
        container = soup.select_one('#chart-cards[data-chart-id]')
        if container:
            total = int(container.get('data-total', '0'))
            existing = {int(n.get_text(strip=True)) for n in container.select('.chart-card__num')}
            # Fetch missing blocks using the same endpoint the page's Show More uses.
            offsets = {((r - 1) // 10) * 10 for r in (ranks or {1, 2, total - 1, total})
                       if r > 0 and r not in existing and r <= total}
            for offset in sorted(offsets):
                response = session.get(urljoin(url, '/wp-admin/admin-ajax.php'), params={
                    'action': 'irma_chart_rows', 'chart': container['data-chart-id'], 'offset': offset}, timeout=35)
                response.raise_for_status()
                body = response.json()
                if body.get('success') is not True or not body.get('data', {}).get('html'):
                    raise ValueError('IRMA public pagination returned no chart rows')
                fragment = BeautifulSoup(body['data']['html'], 'html.parser')
                for row in fragment.select('.chart-card'):
                    number = row.select_one('.chart-card__num')
                    if number and int(number.get_text(strip=True)) not in existing:
                        existing.add(int(number.get_text(strip=True)))
                        container.append(row)
    if host == 'sverigetopplistan.se':
        items = soup.select('li[data-liid="54"]')
        desired = ranks or {1, 2, len(items) - 1, len(items)}
        for rank, item in enumerate(items, 1):
            if rank not in desired:
                continue
            response = session.post(urljoin(url, '/wp-admin/admin-ajax.php'), data={
                'action': 'preload_item', 'liid': item['data-liid'], 'sart': item['data-sart'],
                'dspp': item['data-dspp'], 'dspy': item['data-dspy'], 'search': ''}, timeout=35)
            response.raise_for_status()
            stats = item.select_one('.stat-wrap-inner')
            if stats:
                stats.append(BeautifulSoup(response.text, 'html.parser'))
    return str(soup)


def browser_page(url, targets):
    from playwright.sync_api import sync_playwright
    with sync_playwright() as engine:
        configured = os.getenv("MUSIC_CHROMIUM_PATH")
        try:
            browser = engine.chromium.launch(headless=True, executable_path=configured or None)
        except Exception as exc:
            installed = shutil.which('google-chrome') or shutil.which('chromium')
            if configured or not installed or "Executable doesn't exist" not in str(exc):
                raise
            browser = engine.chromium.launch(headless=True, executable_path=installed)
        try:
            context = browser.new_context(locale='en-GB', timezone_id='Asia/Kolkata', user_agent=AGENT)
            page = context.new_page()
            # Chart markup can be ready while unrelated third-party scripts
            # prevent DOMContentLoaded. Wait for chart rows themselves.
            response = page.goto(url, wait_until='commit', timeout=45000)
            if response and response.status >= 400:
                raise RuntimeError(f'Browser source HTTP {response.status}')
            if response and 'offiziellecharts.de' in (urlsplit(url).hostname or ''):
                # Germany serves the chart in the main document, but a
                # synchronous consent script can stall DOM construction.
                # Read the successful browser response rather than waiting
                # for unrelated scripts; this does not bypass access checks.
                markup = response.text()
                if BeautifulSoup(markup, 'html.parser').select_one('.chart-table tr.drill-down-link'):
                    return markup, response.url
            # Wait for genuine chart markup; do not bypass anti-bot challenges.
            selector = ('.chart-card,.chart-item-content,.box-rank-entry,.chart-entry,'
                        '.chart-item,table.charts,.c-chart-item,.list-view .item,#simpletable,'
                        'li.charts-list__item,#ChartTable,.chart-row,table.table-list,#linien,.rang,.song-card[id],.chart-table tr.drill-down-link')
            page.locator(selector).first.wait_for(state='attached', timeout=45000)
            if 'irma.ie' in urlsplit(url).netloc:
                largest = max([int(r['this_week']) for r in targets
                    if str(r.get('this_week', '')).isdigit()] or [100])
                for _ in range(12):
                    values = page.locator('.chart-card__num').all_text_contents()
                    if values and max(int(v) for v in values) >= largest:
                        break
                    button = page.locator('[data-chart-more-btn]')
                    if not button.count() or not button.is_visible():
                        break
                    before = page.locator('.chart-card').count()
                    button.click(timeout=10000)
                    page.wait_for_function('(n) => document.querySelectorAll(".chart-card").length > n',
                                           arg=before, timeout=20000)
            return page.content(), page.url
        finally:
            browser.close()


def parse(markup, url, spain, kworb):
    host = (urlsplit(url).hostname or '').removeprefix('www.')
    if host == 'elportaldemusica.es':
        return spain(markup, url)
    if host == 'kworb.net':
        return kworb(markup, url)
    return direct_sources.parse(markup, url)


def target_coverage(entries, targets):
    """Count requested records present, rather than accepting any nonempty table."""
    from validate_charts import select_entry
    return sum(select_entry(target, entries)[0] is not None for target in targets)


def fetch(url, targets, evidence_dir, spain, kworb):
    if urlsplit(url).scheme not in ('http', 'https'):
        raise ValueError('Reference URL must use HTTP(S)')
    name = hashlib.sha256(url.encode()).hexdigest()[:16] + '.json'
    snapshot = {'requested_url': url, 'fetched_at': datetime.now(ZoneInfo('Asia/Kolkata')).isoformat(),
                'backend': 'direct-http', 'html': '', 'errors': []}
    entries = None
    challenge = False
    with requests.Session() as session:
        session.headers.update({'User-Agent': AGENT})
        try:
            response = session.get(url, timeout=45)
            snapshot.update(html=decode(response), effective_url=response.url, status=response.status_code)
            if ((urlsplit(url).hostname or '').removeprefix('www.') == 'oricon.co.jp'
                    and response.headers.get('cf-mitigated', '').strip().lower() == 'challenge'):
                challenge = True
                ray_id = response.headers.get('cf-ray', '').strip()
                snapshot['cf_ray'] = ray_id or None
                reference = f', Ray ID {ray_id}' if re.fullmatch(r'[0-9A-Fa-f]{8,32}(?:-[A-Z]{3})?', ray_id) else ''
                raise ValueError(f'Oricon returned a Cloudflare challenge (HTTP {response.status_code}{reference})')
            response.raise_for_status()
            if 'Please wait while your request is being verified' in snapshot['html'] and 'One moment, please...' in snapshot['html']:
                challenge = True
                raise ValueError('Publisher returned a request-verification page without chart data')
            try:
                snapshot['html'] = augment(snapshot['html'], response.url, targets, session)
            except Exception as exc:
                snapshot['errors'].append('Additional public statistics/pagination unavailable: ' + str(exc))
            entries = parse(snapshot['html'], response.url, spain, kworb)
        except Exception as exc:
            snapshot['errors'].append(type(exc).__name__ + ': ' + str(exc))
        incomplete = entries and targets and target_coverage(entries, targets) < len(targets)
        if not challenge and snapshot.get('status') not in (401, 403, 429) and (not entries or incomplete) and os.getenv('MUSIC_BROWSER_FALLBACK', '1') != '0':
            if incomplete:
                snapshot['errors'].append('HTTP chart omitted requested entries; checking browser-rendered chart')
            try:
                markup, effective_url = browser_page(url, targets)
                browser_entries = parse(markup, effective_url, spain, kworb)
                if not entries or target_coverage(browser_entries, targets) >= target_coverage(entries, targets):
                    snapshot.update(html=markup, effective_url=effective_url, backend='python-browser')
                    entries = browser_entries
                else:
                    snapshot['errors'].append('Browser returned fewer requested entries; retained HTTP evidence')
            except Exception as exc:
                snapshot['errors'].append(type(exc).__name__ + ': ' + str(exc))
    # Save failures as well as successes, so access errors are reviewable.
    evidence_dir.mkdir(parents=True, exist_ok=True)
    (evidence_dir / name).write_text(json.dumps(snapshot, ensure_ascii=False, indent=2), encoding='utf-8')
    if not entries:
        raise RuntimeError('Source unavailable/layout not parsed: ' + '; '.join(snapshot['errors'])[:1400])
    return {'entries': entries, 'evidence_file': 'evidence/' + name,
            'backend': snapshot['backend'], 'fetched_at': snapshot['fetched_at']}
