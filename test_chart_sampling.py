from tempfile import TemporaryDirectory
from threading import Barrier
import unittest
from unittest.mock import Mock, patch

import billboard_monitor
import lastfm_monitor
import top40_monitor
from chart_sampling import ranked_rows
from dashboard import server
from dashboard.screen_connection import validate_read_query


class RankSamplingTests(unittest.TestCase):
    day = '2026-12-14'

    def setUp(self):
        self.rows = [{'this_week': str(i), 'rank': str(i)} for i in range(12, 0, -1)]
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.directory = tmp.name
        self.db = Mock()

    def test_numeric_order_and_overlap(self):
        for mode, expected in [('top', [1, 2, 3, 4, 5]), ('bottom', [8, 9, 10, 11, 12]),
                               ('edges', [1, 2, 3, 4, 5, 8, 9, 10, 11, 12]), ('all', list(range(1, 13)))]:
            self.assertEqual([int(r['rank']) for r in ranked_rows(self.rows, mode)], expected)
        self.assertEqual(len(ranked_rows(self.rows[:7], 'edges')), 7)
        self.assertEqual(len(ranked_rows([{}], 'all')), 1)
        with self.assertRaises(ValueError):
            ranked_rows([{}] * 1001, 'all')

    def test_concurrent_captures_and_serial_chart_queries(self):
        gate = Barrier(2, timeout=3)

        def capture(chart, key):
            gate.wait()
            return {'publisher_url': lastfm_monitor.REFERENCE, 'entries': []}

        self.db.execute_read.return_value = self.rows
        with patch.object(lastfm_monitor, 'fetch_chart', side_effect=capture):
            report = lastfm_monitor.monitor(self.db, self.directory, self.day, sample='edges')
        self.assertEqual([len(c['records']) for c in report['charts']], [10, 10])
        self.assertEqual([c['count'] for c in report['charts']], [12, 12])
        for call in self.db.execute_read.call_args_list:
            self.assertIn('MAX(h.week)', validate_read_query(call.args[0]))

    def test_single_lastfm_chart(self):
        self.db.execute_read.return_value = self.rows
        with patch.object(lastfm_monitor, 'fetch_chart', side_effect=ValueError('offline')) as fetch:
            report = lastfm_monitor.monitor(self.db, self.directory, self.day, selection='Top Tracks',
                                            api_key='', sample='bottom')
        fetch.assert_called_once_with('Top Tracks', '')
        self.db.execute_read.assert_called_once()
        chart, = report['charts']
        self.assertEqual([r['database']['rank'] for r in chart['records']], ['8','9','10','11','12'])

    def test_singles_all_fetch_once(self):
        self.db.execute_read.return_value = self.rows
        with patch.object(top40_monitor.validator, 'fetch_page', side_effect=ValueError('offline')) as fetch:
            report = top40_monitor.monitor(self.db, self.directory, self.day, sample='all')
        fetch.assert_called_once()
        validate_read_query(report['sql'])
        self.assertEqual(len(report['charts'][0]['records']), 12)

    def test_billboard_rank(self):
        rows = [dict(r, date=self.day, reference_url='https://www.billboard.com/charts/hot-100/') for r in self.rows]
        self.db.execute_read.side_effect = [[{'chart_name':'Hot 100'}], rows]
        with patch.object(billboard_monitor, 'fetch_publisher', side_effect=ValueError('offline')):
            report = billboard_monitor.monitor(self.db, self.directory, sample='top')
        self.assertEqual([r['database']['this_week'] for r in report['charts'][0]['records']], list('12345'))

    def test_query_and_options_allowlist(self):
        item, = server.selection(self.day, 'Spain', 'edges')
        for mode, order in zip(server.sample_modes('edges'), ['ASC','DESC']):
            sql = server.query_spec(item, self.day, mode)[2]
            self.assertIn('CAST(this_week AS UNSIGNED) ' + order, validate_read_query(sql))
            with self.assertRaises(ValueError):
                validate_read_query(sql.replace('LIMIT 5', 'LIMIT 50'))
        for kind, body in [('lastfm', {'chart':'invalid'}), ('singles', {'chart':'Top Artists'}),
                           ('billboard', {'sample':'bad'}), ('lastfm', {'sql':'arbitrary'})]:
            with self.assertRaises(ValueError):
                server.monitor_options(kind, body)
