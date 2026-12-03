import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import Mock, patch

from billboard_monitor import edition_url, monitor, parse_publisher, populate_history
from dashboard.screen_connection import BILLBOARD_ROWS_SQL, BILLBOARD_SUMMARY_SQL, validate_read_query


class BillboardPublisherTests(unittest.TestCase):
    reference = 'https://www.billboard.com/charts/digital-song-sales/'
    issue = '2026-11-21'
    markup = '''
        <h1>Digital Song Sales</h1><h2>Week of November 21, 2026</h2>
        <ul class="o-chart-results-list-row"><li>4</li><li>
        <ul><li class="o-chart-results-list__item"><h3 id="title-of-a-story">Test Song</h3>
        <span class="c-label">Test Artist</span></li><li><div><span class="c-span">PEAK</span>
        <ul><li>2</li></ul></div></li></ul></li></ul>'''

    def test_validated_edition_and_explicit_rank(self):
        result, = parse_publisher(self.markup, self.reference, 'Digital Song Sales', self.issue)
        self.assertEqual(result['this_week']['value'], '4')
        self.assertEqual(result['album_title']['value'], 'Test Song')
        self.assertEqual(result['artist_title']['value'], 'Test Artist')
        self.assertEqual(result['peak_position']['value'], '2')
        self.assertEqual(result['date']['value'], self.issue)

    def test_movement_badge_does_not_hide_rank(self):
        markup = self.markup.replace('<li>4</li>', '<li><span class="c-label">4</span>'
                                     '<span class="c-label">RE-ENTRY</span></li>')
        result, = parse_publisher(markup, self.reference, 'Digital Song Sales', self.issue)
        self.assertEqual(result['this_week']['value'], '4')

    def test_artist_ranking_uses_heading_as_artist(self):
        markup = self.markup.replace('Digital Song Sales', 'Emerging Artists').replace(
            '<span class="c-label">Test Artist</span>', '')
        result, = parse_publisher(markup, 'https://www.billboard.com/charts/emerging-artists/',
                                  'Emerging Artists', self.issue)
        self.assertNotIn('album_title', result)
        self.assertEqual(result['artist_title']['value'], 'Test Song')

    def test_missing_stat_never_takes_the_next_labels_value(self):
        markup = self.markup.replace('<span class="c-span">PEAK', '<span class="c-span">LW</span><span class="c-span">PEAK')
        result, = parse_publisher(markup, self.reference, 'Digital Song Sales', self.issue)
        self.assertNotIn('last_week', result)
        self.assertEqual(result['peak_position']['value'], '2')

    def test_archive_history_labels_and_explicit_dash(self):
        for rank in ('1', '-'):
            markup = self.markup.replace('<span class="c-span">PEAK', f'<span class="c-span">LW</span>'
                f'<ul><li><span class="c-label">{rank}</span></li></ul>'
                '<span class="c-span">WEEKS ON CHART</span><ul><li>23</li></ul><span class="c-span">PEAK')
            result, = parse_publisher(markup, self.reference, 'Digital Song Sales', self.issue)
            self.assertEqual(result['last_week']['value'], rank)
            self.assertEqual(result['weeks_on_chart']['value'], '23')

    def test_auxiliary_history_is_validated_and_zero_is_retained(self):
        for raw in (None, '', '[1]', '{', '{"LastWeekRank":true,"WeeksOnCharts":-4}'):
            db = dict(no_of_weeks='0', aux_info=raw)
            notes, conflict = populate_history(db)
            self.assertFalse(conflict)
            self.assertIn('last_week', notes)
            self.assertNotIn('last_week', db)
            self.assertEqual(db['weeks_on_chart'], '0')
        db = dict(no_of_weeks='0', aux_info='{"LastWeekRank":"-","WeeksOnCharts":2}')
        notes, conflict = populate_history(db)
        self.assertFalse(conflict)
        self.assertEqual((db['last_week'], db['weeks_on_chart'], db['no_of_weeks']), ('-', '2', '0'))
        self.assertIn('aux_info.WeeksOnCharts', notes['weeks_on_chart'])

    def test_conflicting_positive_counts_cannot_pass(self):
        connection = Mock()
        connection.execute_read.side_effect = [[dict(chart_name='Digital Song Sales')], [
            dict(chart='Digital Song Sales', date=self.issue, this_week='4', no_of_weeks='2',
                 aux_info='{"LastWeekRank":1,"WeeksOnCharts":3}', reference_url=self.reference)]]
        markup = self.markup.replace('>PEAK<', '>WEEKS ON CHART<')
        entries = parse_publisher(markup, self.reference, 'Digital Song Sales', self.issue)
        with TemporaryDirectory() as directory, patch('billboard_monitor.fetch_publisher', return_value={
                'entries': entries, 'evidence_file': 'sample', 'backend': 'test', 'fetched_at': self.issue}):
            chart, = monitor(connection, Path(directory))['charts']
        record, = chart['records']
        self.assertEqual(record['database']['last_week'], '1')
        cell = record['fields']['weeks_on_chart']
        self.assertEqual((cell['db'], cell['status']), ('2', 'unverified'))
        self.assertIn('no_of_weeks=2, aux_info.WeeksOnCharts=3', cell['note'])

    def test_rollover_and_chart_identity(self):
        for chart, day in [('Other', self.issue), ('Digital Song Sales', '2026-11-14')]:
            with self.subTest(chart=chart, day=day), self.assertRaises(ValueError):
                parse_publisher(self.markup, self.reference, chart, day)

    def test_reference_must_be_an_observed_billboard_chart_path(self):
        for url in ['https://www.billboard.com.evil.example/charts/hot-100/',
                    self.reference + '?redirect=', 'http://localhost/charts/hot-100/',
                    'https://www.billboard.com/charts/../']:
            with self.subTest(url=url), self.assertRaises(ValueError):
                edition_url(url, self.issue)

    def test_summary_and_data_queries_are_narrowly_allowlisted(self):
        query = BILLBOARD_ROWS_SQL.format(chart='Hot R&B/Hip-Hop Songs'.encode().hex())
        self.assertEqual(validate_read_query(query), query)
        self.assertEqual(validate_read_query(BILLBOARD_SUMMARY_SQL), BILLBOARD_SUMMARY_SQL)
        for altered in (query + '; SELECT 1', query.replace('0x48', '0x4g'),
                        query.replace('LIMIT 1001', 'LIMIT 9999'),
                        query.replace('BILLBOARDRT.Crew', 'mysql.user')):
            with self.subTest(query=altered), self.assertRaises(ValueError):
                validate_read_query(altered)

    def test_absent_identity_stays_unverified_and_partial_sample_overlap_is_deduplicated(self):
        connection = Mock()
        connection.execute_read.side_effect = [
            [dict(chart_name='Digital Song Sales', total_titles='1', latest_run='2026-11-26')],
            [dict(chart='Digital Song Sales', date=self.issue, this_week='4', album_title=None,
                  artist_title='Test Artist', reference_url=self.reference, modified_at='2026-11-26')],
        ]
        entries = parse_publisher(self.markup, self.reference, 'Digital Song Sales', self.issue)
        with TemporaryDirectory() as directory, patch('billboard_monitor.fetch_publisher', return_value={
                'entries': entries, 'evidence_file': 'sample', 'backend': 'test', 'fetched_at': '2026-11-26'}):
            chart, = monitor(connection, Path(directory))['charts']
        record, = chart['records']
        self.assertEqual(record['fields']['album_title']['status'], 'unverified')
        self.assertEqual(record['database']['sample'], 'first/last')
        self.assertEqual(chart['confirmed_missing'], [])

    def test_ranks_at_another_reference_in_same_edition_are_present(self):
        other = 'https://www.billboard.com/charts/second-reference/'
        connection = Mock()
        db_rows = [dict(chart='Digital Song Sales', date=self.issue, this_week=str(rank), album_title='Test Song',
                        artist_title='Test Artist', reference_url=url, modified_at='2026-11-26')
                   for rank, url in [(1, self.reference), (2, other)]]
        connection.execute_read.side_effect = [[dict(chart_name='Digital Song Sales')], db_rows]
        entries = [dict(this_week={'value': str(rank)}, album_title={'value': 'Test Song'}) for rank in (1, 2, 3)]
        with TemporaryDirectory() as directory, patch('billboard_monitor.fetch_publisher', return_value={
                'entries': entries, 'complete_captured_listing': True,
                'evidence_file': 'sample', 'backend': 'test', 'fetched_at': '2026-11-26'}):
            report = monitor(connection, Path(directory))
        self.assertEqual(set(report['publisher_pages']), {self.reference, other})
        self.assertEqual([r['rank'] for r in report['charts'][0]['confirmed_missing']], [3])
