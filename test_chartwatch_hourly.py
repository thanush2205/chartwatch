import unittest
from unittest.mock import Mock, patch

import chartwatch_hourly as hourly
import chartwatch_digest as digest


class HourlyAlertsTests(unittest.TestCase):
    def test_unverified_and_metadata_differences_do_not_alert(self):
        database = {'date': '2026-11-21'}
        mismatch = {'status': 'incorrect'}
        rows = [
            {'edition_status': 'unknown', 'database': database, 'fields': {'album_title': mismatch}},
            {'edition_status': 'matched', 'database': database, 'fields': {'position_trend': mismatch}},
        ]
        report = {'charts': [{'chart': 'Example', 'records': rows}]}
        self.assertEqual(hourly.high_priority('BILLBOARDRT', report), {})
        rows[0]['edition_status'] = 'matched'
        self.assertEqual(len(hourly.high_priority('BILLBOARDRT', report)), 1)

    def test_four_database_template_and_escaped_detail(self):
        name = '<img src=x>'
        reports = {'BILLBOARDRT': {'charts': [
            {'chart': name, 'state': 'MISMATCHES FOUND'},
        ]}}
        findings = [('BILLBOARDRT', name, '2026-11-28', 'rank mismatch')] * 2
        result = digest.summarize(reports, findings)
        self.assertEqual(digest.preview('2026-11-28', result).splitlines(), [
            'TiVo chart check for 2026-11-28', 'Billboard: 1 charts, 1 failed', 'Top40Charts: verification unavailable',
            'Last.fm: verification unavailable', 'International Charts: verification unavailable', 'Open the report for chart details.'])
        slots = digest.components('2026-11-28', result, '2026-11-28_100000')
        self.assertEqual(set(slots), {'body_1', 'body_2', 'body_3', 'body_4', 'body_5', 'button_1'})
        self.assertEqual(slots['body_3']['value'], 'verification unavailable')
        self.assertEqual(slots['button_1']['value'], '2026-11-28_100000')
        with self.assertRaises(ValueError):
            digest.components('2026-11-28', result, '../private')
        html = digest.render_details('2026-11-28', result, {})
        self.assertEqual(html.count('<details '), 4)
        self.assertIn('&lt;img src=x&gt;', html)
        self.assertNotIn(name, html)

    def test_uses_fixed_endpoint_and_requires_provider_acceptance(self):
        config = ('fake', '911111111111', '912222222222', 'test_alert', 'en')
        response = Mock(status_code=200)
        response.json.return_value = {'status': 'success', 'request_id': 'test'}
        with patch.object(hourly.requests, 'post', return_value=response) as post:
            hourly.send_summary(config, {'body_1': {'type': 'text', 'value': '2026-11-28'}})
            self.assertEqual(post.call_args.args, (hourly.MSG91,))
            self.assertFalse(post.call_args.kwargs['allow_redirects'])
            response.json.return_value = {'status': 'error'}
            with self.assertRaisesRegex(RuntimeError, 'acceptance'):
                hourly.send_summary(config, {'body_1': {'type': 'text', 'value': '2026-11-28'}})
