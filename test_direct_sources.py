import json
from pathlib import Path
import unittest
import tempfile
from unittest.mock import Mock, patch
from bs4 import BeautifulSoup
import direct_sources as d
import source_fetcher as sf
import validate_charts as v

FIXTURES = Path(__file__).parent / 'tests/fixtures/sources'
INDEX = json.loads((FIXTURES / 'index.json').read_text())
BY_NAME = {r['chart']: r for r in INDEX}


class DirectParserTests(unittest.TestCase):
    def test_nz_cross_month_issue(self):
        src = BY_NAME['New Zealand']
        soup = BeautifulSoup((FIXTURES / src['file']).read_text(), 'html.parser')
        import re
        label = soup.find(string=re.compile(r'\d[–-]\d'))
        self.assertIsNotNone(label)
        label.replace_with('27 November–03 December 2026')
        self.assertEqual(d.parse_nz(soup, src['url'])[0]['date']['value'], '2026-11-27')

    def test_swedish_debut_must_agree_with_displayed_week(self):
        markup = ('<h1 class="charts-pager__title">Veckolista Album, vecka 48</h1>'
                  '<li data-liid="54" data-dspp="48" data-dspy="2026">'
                  '<p class="stat-bottom__left">Första placering: Vecka 48, 27 november 2026</p></li>')
        for year, expected in [('2026', True), ('2025', False)]:
            soup = BeautifulSoup(markup.replace('2026</p>', year + '</p>'), 'html.parser')
            self.assertEqual('date' in d.parse_sweden(soup, 'https://example.org')[0], expected)

    def test_all_37_charts_are_registered(self):
        registry = json.loads((Path(__file__).parent / 'sources.json').read_text())
        self.assertEqual(set(registry), set(v.CHARTS))
        for chart, url in registry.items():
            from urllib.parse import urlsplit
            host = urlsplit(url).hostname.removeprefix('www.')
            self.assertTrue(host in d.PARSERS or host in ('kworb.net', 'elportaldemusica.es'), chart)

    def test_all_accessible_live_source_fixtures(self):
        for source in INDEX:
            with self.subTest(chart=source['chart']):
                markup = (FIXTURES / source['file']).read_text()
                if source['chart'] == 'Germany':
                    with self.assertRaisesRegex(ValueError, 'blocked'):
                        sf.parse(markup, source['effective_url'], v.parse_spain, v.parse_kworb)
                    continue
                rows = sf.parse(markup, source['effective_url'], v.parse_spain, v.parse_kworb)
                self.assertGreaterEqual(len(rows), 10)
                self.assertEqual(int(rows[0]['this_week']['value']), 1)
                self.assertTrue(all('album_title' in r and 'artist_title' in r for r in rows))
                self.assertEqual(rows[0]['chart']['value'], source['chart'])

    def test_no_cross_category_italy_rows(self):
        source = BY_NAME['Italy']
        rows = d.parse((FIXTURES / source['file']).read_text(), source['url'])
        self.assertEqual(len(rows), 100)
        self.assertEqual(rows[0]['album_title']['value'], 'ZARATHUSTRA STYLE')
        self.assertEqual([(r['position_trend']['value'], r['last_week']['value']) for r in rows[:3]],
                         [('up', 'NEW'), ('down', '1'), ('up', '45')])
        self.assertNotIn('NEW', rows[0]['position_trend']['evidence'])

    def test_denmark_icon_font_numbers_are_not_statistics(self):
        source = BY_NAME['Denmark']
        rows = d.parse((FIXTURES / source['file']).read_text(), source['url'])
        self.assertEqual(len(rows), 40)
        self.assertEqual(rows[0]['weeks_on_chart']['value'], '1')
        self.assertEqual(rows[1]['last_week']['value'], '1')
        self.assertEqual(rows[34]['position_trend']['value'], '↑')
        self.assertEqual(rows[34]['last_week']['value'], '')
        for stored, filename, symbol in [('opadlisten', 'opadlisten', '↑'),
                                         ('nedadliste', 'nedadlisten', '↓'),
                                         ('uaendret.p', 'uaendret', '-')]:
            cells = [r['position_trend'] for r in rows if f'pil_{filename}.png' in r['position_trend']['evidence']]
            self.assertTrue(cells)
            self.assertTrue(all(c['value'] == symbol for c in cells))
            self.assertTrue(v.compare('position_trend', stored, symbol, chart='Denmark'))
            self.assertFalse(v.compare('position_trend', stored, symbol, chart='Italy'))
        self.assertFalse(v.compare('position_trend', 'opadlisten', '↓', chart='Denmark'))

    def test_explicit_chart_dates_only(self):
        self.assertEqual(d.date_value('week42 09-10-2026 15-10-2026'), '2026-10-15')
        self.assertEqual(d.date_value('16–22 October 2026'), '2026-10-22')
        self.assertEqual(d.date_value('16. Oktober 2026'), '2026-10-16')
        self.assertEqual(d.date_value('2026年10月26日付'), '2026-10-26')
        self.assertIsNone(d.date_value('Week 42/2026'))

    def test_aria_compilation_category_must_match(self):
        source = BY_NAME['Australia']
        with self.assertRaisesRegex(ValueError, 'category'):
            d.parse((FIXTURES / source['file']).read_text(), 'https://www.aria.com.au/charts/compilation-albums-chart')

    def test_new_entry_does_not_fabricate_previous_week_rank(self):
        source = BY_NAME['Australia']
        rows = d.parse((FIXTURES / source['file']).read_text(), source['url'])
        self.assertEqual(rows[1]['position_trend']['value'], 'new')
        self.assertEqual(rows[1]['last_week']['value'],'')
        self.assertIn('No previous-week rank',rows[1]['last_week']['note'])

    def test_finland_top_charts_collapsed_stats_and_week_date(self):
        path=Path(__file__).parent/'tests/fixtures/repair/finland.html'
        rows=d.parse(path.read_text(),'https://www.top-charts.com/albums/all-genres/finland/total')
        first=rows[0]
        self.assertEqual(first['album_title']['value'],'you seem pretty sad for a girl so in love')
        self.assertEqual(first['artist_title']['value'],'Olivia Rodrigo')
        self.assertEqual(first['last_week']['value'],'1')
        self.assertEqual(first['weeks_on_chart']['value'],'25')
        self.assertEqual(first['date']['value'],'2026-10-25')
        self.assertNotIn('loading.gif',rows[1]['cover_img']['value'])
        self.assertEqual(rows[-1]['this_week']['value'],'94')

    def test_usa_singles_uses_only_top_40_of_us_songs(self):
        url = 'https://www.top-charts.com/songs/all-genres/united-states/total'
        html = '<h1>United States Top 100 Songs</h1>'
        for rank in (1, 40, 41):
            html += (f'<div class="song-card" id="r{rank}">'
                     f'<div class="info-detail-artist-numbers">{rank}</div>'
                     '<div class="song-text"><span itemprop="name">Song</span></div>'
                     '<div class="artist-text"><span itemprop="name">Singer</span></div></div>')
        rows = d.parse(html, url)
        self.assertEqual([r['this_week']['value'] for r in rows], ['1', '40'])
        self.assertEqual(rows[0]['chart']['value'], 'USA Singles Top 40')
        with self.assertRaises(ValueError):
            d.parse(html.replace('United States', 'Canada'), url)

    def test_uk_issue_date_ignores_unrelated_today_picker_and_new_badge(self):
        path=Path(__file__).parent/'tests/fixtures/repair/uk.html'
        rows=d.parse(path.read_text(),'https://www.officialcharts.com/charts/official-compilations-chart/')
        self.assertEqual(rows[0]['date']['value'],'2026-11-06')
        self.assertEqual(rows[0]['album_title']['value'],'NOW YEARBOOK 1994')
        self.assertEqual(rows[0]['position_trend']['value'],'new')

    def test_nz_issue_date_uses_chart_range_start(self):
        path=Path(__file__).parent/'tests/fixtures/repair/nz.html'
        rows=d.parse(path.read_text(),'https://aotearoamusiccharts.co.nz/charts/albums')
        self.assertEqual(rows[0]['date']['value'],'2026-11-06')

    def test_germany_rendered_table_extracts_full_stats_and_all_ranks(self):
        path=Path(__file__).parent/'tests/fixtures/repair/germany-rendered.html'
        rows=d.parse(path.read_text(),'https://www.offiziellecharts.de/charts/album')
        self.assertEqual(len(rows),100)
        self.assertEqual(rows[0]['album_title']['value'],'POV')
        self.assertEqual(rows[0]['artist_title']['value'],'Nico Santos')
        self.assertEqual(rows[0]['date']['value'],'2026-11-06')
        self.assertEqual(rows[0]['peak_position']['value'],'1')
        self.assertEqual(rows[0]['weeks_on_chart']['value'],'1')
        self.assertEqual(rows[0]['last_week']['value'],'')
        self.assertEqual(rows[-1]['this_week']['value'],'100')

    def test_partial_http_chart_triggers_browser_and_retains_better_evidence(self):
        def entry(rank):return {'this_week':v.fact(rank,rank),'album_title':v.fact('A'+rank,'title'),'artist_title':v.fact('Artist','artist')}
        response=Mock(content=b'<html>HTTP partial</html>',url='https://example.com/chart',status_code=200)
        session=Mock();session.get.return_value=response
        session_context=Mock();session_context.__enter__=Mock(return_value=session);session_context.__exit__=Mock(return_value=False)
        targets=[{'this_week':'1'},{'this_week':'2'}]
        with tempfile.TemporaryDirectory() as temporary, patch.object(sf.requests,'Session',return_value=session_context), \
             patch.object(sf,'augment',side_effect=lambda markup,*args:markup), \
             patch.object(sf,'parse',side_effect=[[entry('1')],[entry('1'),entry('2')]]), \
             patch.object(sf,'browser_page',return_value=('<html>Browser complete</html>',response.url)) as browser:
            result=sf.fetch(response.url,targets,Path(temporary),None,None)
            self.assertEqual(result['backend'],'python-browser')
            self.assertEqual(len(result['entries']),2)
            browser.assert_called_once()

    def test_oricon_challenge_is_saved_and_stops_fetch(self):
        response = Mock(content=b'<html>Just a moment</html>',
                        url='https://www.oricon.co.jp/rank/ja/w/', status_code=403,
                        headers={'cf-mitigated': 'challenge', 'cf-ray': 'a669d794eb565808-LAS'})
        with tempfile.TemporaryDirectory() as directory, \
                patch.object(sf.requests.Session, 'get', return_value=response) as get, \
                patch.object(sf, 'browser_page') as browser, patch.object(sf, 'parse') as parse:
            with self.assertRaisesRegex(RuntimeError, r'Cloudflare challenge \(HTTP 403, Ray ID a669d794eb565808-LAS\)'):
                sf.fetch(response.url, [], Path(directory), None, None)
            capture = json.loads(next(Path(directory).glob('*.json')).read_text())
            self.assertEqual((capture['status'], capture['cf_ray']), (403, 'a669d794eb565808-LAS'))
            get.assert_called_once()
            browser.assert_not_called()
            parse.assert_not_called()

    def test_source_unavailable_is_reported_unverified_never_incorrect(self):
        """A blocked source (Cloudflare challenge, etc.) is unverified, never a chart mismatch."""
        db = {'chart': 'Japan', 'date': '2026-12-07',
              'reference_url': 'https://www.oricon.co.jp/rank/ja/w/2026-12-07/',
              'this_week': '1', 'last_week': '', 'album_title': 'SUIATSU', 'artist_title': 'Stray Kids',
              'cover_img': 'https://example.org/cover.jpg', 'position_trend': 'new', 'peak_position': '1',
              'weeks_on_chart': '1'}
        result = v.validate_record(db, None, 'Source unavailable')
        self.assertNotIn('edition_status', result)
        statuses = [cell['status'] for cell in result['fields'].values()]
        self.assertEqual(set(statuses), {'unverified'})
        self.assertEqual(statuses.count('incorrect'), 0)
        for cell in result['fields'].values():
            self.assertIn('Source unavailable', cell['note'])

    def test_complete_publisher_page_supports_correct_and_incorrect(self):
        fact = v.fact
        base_db = {'chart': 'Japan', 'date': '2026-12-07',
                   'reference_url': 'https://www.oricon.co.jp/rank/ja/w/2026-12-07/',
                   'this_week': '1', 'last_week': '', 'album_title': 'SUIATSU', 'artist_title': 'Stray Kids',
                   'cover_img': 'https://example.org/cover.jpg', 'position_trend': 'new', 'peak_position': '1',
                   'weeks_on_chart': '1'}
        entry = {'this_week': fact('1', 'rank'), 'album_title': fact('SUIATSU', 'title'),
                 'artist_title': fact('Stray Kids', 'artist'), 'date': fact('2026-12-07', 'date'),
                 'position_trend': fact('new', 'badge'), 'peak_position': fact('1', 'stat')}
        page = {'entries': [entry], 'evidence_file': 'evidence/fixture.json', 'backend': 'fixture',
                'fetched_at': 'now'}
        result = v.validate_record(base_db, page)
        self.assertEqual(result['edition_status'], 'matched')
        self.assertEqual(result['fields']['this_week']['status'], 'correct')
        result_wrong = v.validate_record(dict(base_db, artist_title='Different Artist'), page)
        self.assertEqual(result_wrong['fields']['artist_title']['status'], 'incorrect')

    def test_germany_browser_response_does_not_wait_for_stalled_consent_script(self):
        markup=(Path(__file__).parent/'tests/fixtures/repair/germany-rendered.html').read_text()
        page=Mock();response=Mock(status=200,url='https://www.offiziellecharts.de/charts/album')
        response.text.return_value=markup;page.goto.return_value=response
        browser=Mock();browser.new_context.return_value.new_page.return_value=page
        engine=Mock();engine.chromium.launch.return_value=browser
        manager=Mock();manager.__enter__=Mock(return_value=engine);manager.__exit__=Mock(return_value=False)
        with patch('playwright.sync_api.sync_playwright',return_value=manager):
            html,url=sf.browser_page(response.url,[])
        self.assertIn('chart-table',html)
        self.assertEqual(url,response.url)
        page.locator.assert_not_called()
        browser.close.assert_called_once()


if __name__ == '__main__':
    unittest.main()
