"""Isolated unit & Flask route tests using a temporary SQLite database.

Run: python tests/test_unit.py
"""
import os
import re
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import app as flask_app
from analyzer import analysis, db, viewmodel
from analyzer.pdf_report import build_par_pdf


def _seed_sample_db(con):
    # 10 days of OR sales: 2026-10-01 .. 2026-10-10 (baseline) + 2026-10-11 .. 2026-10-17 (target week)
    for day in range(1, 18):
        dt = f"2026-10-{day:02d}"
        items = [
            {'cat': '39-Rice Meals', 'code': '39000001', 'barcode': '4800000000001', 'name': 'Hot Meal Star', 'qty': 10.0, 'amt': 690.0},
            {'cat': '43-Fresh Foods', 'code': '43000002', 'barcode': '4800000000002', 'name': 'Fresh Siopao', 'qty': 6.0, 'amt': 252.0},
            {'cat': 'EX-Expenses', 'code': 'EX000001', 'barcode': '', 'name': 'Free Sticker', 'qty': 5.0, 'amt': 0.0},
        ]
        # Stockout item: sold every day in baseline (days 1..10) and only days 11..12 in target week, 0 on days 13..17
        if day <= 12:
            items.append({'cat': '43-Fresh Foods', 'code': '43000003', 'barcode': '4800000000003', 'name': 'Stockout Sandwich', 'qty': 4.0, 'amt': 200.0})
        db.save_or(con, {'date': dt, 'store': '6216-Main', 'items': items, 'warnings': []}, source=f'or_{dt}.pdf')

    # Completed BM slip on 2026-10-15:
    # - 43000002: 20 BM units vs 42 sold in target week (plus 60 sold in baseline) -> check waste rate
    # - 99000099: Uncategorized BM item (never sold in OR, 0 sales -> PAUSE)
    db.save_bm(con, {
        'doc_id': 'BM_OK_1', 'slip_id': '1', 'date': '2026-10-15', 'status': 'COMPLETED', 'store': '6216-Main',
        'items': [
            {'code': '43000002', 'name': 'Fresh Siopao', 'qty': 25.0, 'unit_cost': 28.0, 'unit_retail': 42.0, 'total_cost': 700.0, 'total_retail': 1050.0},
            {'code': '99000099', 'name': 'Mystery Mystery Item', 'qty': 2.0, 'unit_cost': 15.0, 'unit_retail': 25.0, 'total_cost': 30.0, 'total_retail': 50.0},
        ],
        'total': [730.0, 1100.0], 'warnings': [],
    }, source='bm1.pdf')

    # Draft/pending BM slip (should be ignored in BM totals, flagged in notes)
    db.save_bm(con, {
        'doc_id': 'BM_DRAFT_2', 'slip_id': '2', 'date': '2026-10-16', 'status': 'OPEN', 'store': '6216-Main',
        'items': [
            {'code': '39000001', 'name': 'Hot Meal Star', 'qty': 50.0, 'unit_cost': 40.0, 'unit_retail': 69.0, 'total_cost': 2000.0, 'total_retail': 3450.0},
        ],
        'total': [2000.0, 3450.0], 'warnings': [],
    }, source='bm2.pdf')


class UnitTests(unittest.TestCase):
    def setUp(self):
        self.td = tempfile.TemporaryDirectory()
        self.db_path = os.path.join(self.td.name, 'test.db')
        self.con = db.connect(self.db_path)
        _seed_sample_db(self.con)

    def tearDown(self):
        self.con.close()
        self.td.cleanup()

    def test_allocate_daily_pars_conserves_total(self):
        weights = [1, 1, 1, 2, 3, 2, 1]
        for total in (0, 1, 7, 13, 100):
            pars = analysis.allocate_daily_pars(total, weights)
            self.assertEqual(len(pars), 7)
            self.assertEqual(sum(pars), total)
            self.assertTrue(all(x >= 0 for x in pars))

    def test_analysis_actions_margin_stockout_and_overrides(self):
        A = analysis.analyze(self.con, '2026-10-11', '2026-10-17')
        by_code = {r['code']: r for r in A['rows']}

        # EX000001 excluded
        self.assertNotIn('EX000001', by_code)

        # Hot Meal Star: perishable, 0% waste (OPEN slip ignored), D=70 -> INCREASE
        star = by_code['39000001']
        self.assertEqual(star['action'], 'INCREASE')
        self.assertEqual(star['barcode'], '4800000000001')
        self.assertEqual(star['order'], 77)  # ceil(70 * 1.1)
        self.assertEqual(sum(star['daily_pars']), 77)

        # Fresh Siopao: has BM slip with unit_cost=28, unit_retail=42 -> 33.3% margin
        siop = by_code['43000002']
        self.assertAlmostEqual(siop['margin_pct'], (42.0 - 28.0) / 42.0, places=4)
        self.assertEqual(siop['action'], 'TRIM')  # 25 / (42 + 42 + 25) ~ 22.9%

        # Stockout Sandwich: sold 10/10 baseline days, only 2/7 target days -> 5 trailing zero days
        sand = by_code['43000003']
        self.assertTrue(sand['stockout_risk'])
        self.assertEqual(sand['trailing_zero'], 5)

        # Mystery item starts Uncategorized and PAUSE
        myst = by_code['99000099']
        self.assertEqual(myst['group'], 'Uncategorized')
        self.assertEqual(myst['action'], 'PAUSE')

        # Override category + on_hand + pack_size
        db.upsert_product_meta(self.con, '99000099', cat_override='Fresh Food')
        db.upsert_product_meta(self.con, '39000001', on_hand=15, pack_size=10)
        A2 = analysis.analyze(self.con, '2026-10-11', '2026-10-17')
        by_code2 = {r['code']: r for r in A2['rows']}
        self.assertEqual(by_code2['99000099']['group'], 'Fresh Food')
        # raw=77, on_hand=15 -> rem=62, pack=10 -> net_order=70
        self.assertEqual(by_code2['39000001']['net_order'], 70)
        self.assertEqual(sum(by_code2['39000001']['daily_pars']), 70)

        # Daily Par PDF builds cleanly
        pdf = build_par_pdf(A2)
        self.assertTrue(pdf.startswith(b'%PDF'))

    def test_heatmap_averages_and_missing_sales(self):
        sales, bm = viewmodel.weekday_heatmap([
            ('Older', {'2026-10-05': {'sales': 60, 'bmc': 10}}),
            ('Recent', {'2026-10-12': {'sales': 100, 'bmc': 20},
                        '2026-10-19': {'sales': 60, 'bmc': 10},
                        '2026-10-20': {'sales': None, 'bmc': 25},
                        '2026-10-21': {'sales': 0, 'bmc': 0}}),
        ])
        self.assertEqual(sales['table'][1][1][0][0], '80')
        self.assertEqual(sales['table'][2][1][0][:2], ('+20', 'good'))
        self.assertEqual(bm['table'][2][1][0][:2], ('+5', 'bad'))
        self.assertEqual(sales['table'][1][1][1][0], '-')
        self.assertEqual(sales['table'][1][1][2][0], '0')

    def test_compare_weeks(self):
        data = analysis.compare_weeks(self.con, scope=['Fresh Food'], store='6216-Main')
        comparison = viewmodel.weekly_comparison(data)
        self.assertEqual(data['previous']['start'], '2026-10-04')
        self.assertEqual(comparison['rows'][0][1:], ['3,164.00', '2,164.00', '-1,000.00', '-31.61%'])
        self.assertEqual(comparison['rows'][2][1:], ['0.00', '700.00', '+700.00', 'N/A'])
        self.assertEqual(comparison['rows'][-1][3], '+48.52 pp')
        sections = {s['title']: s for s in comparison['sections']}
        bm = sections['Bad merchandise by product (BM)']
        self.assertEqual(bm['rows'][0][2:], ['0.00', '25.00', '+25.00', '0.00', '700.00', '+700.00'])
        self.assertEqual(bm['tones'][0], {4: 'bad', 7: 'bad'})
        self.assertEqual(comparison['summary'], 'Oct 4 to 10, 2026 had higher total sales by PHP 1,000.00.')
        self.assertIn('Period A: Oct 4 to 10', comparison['coverage'])
        self.assertIn('Period B: Oct 11 to 17', comparison['coverage'])
        sales = sections['Sales decreases by product (PHP, top 10)']
        self.assertEqual(sales['rows'][0][0], 'Stockout Sandwich')
        self.assertEqual(sales['tones'][0][4], 'bad')
        self.assertEqual(sections['Categories (PHP)']['rows'][0][3], '-1,000.00')
        self.assertEqual(sections['BM cost increases by product (PHP, top 10)']['rows'][0][-1], '+700.00')
        self.assertEqual(sections['Suggested orders after Oct 17, 2026']['rows'][0][:2], ['Fresh Siopao', 'TRIM'])
        self.assertEqual(len(sections['Day-by-day comparison (PHP)']['rows']), 7)
        self.assertEqual(analysis.compare_weeks(self.con)['current']['totals']['bmc'], 730)

    def test_weekday_matching_and_reverse_changes(self):
        data = analysis.compare_weeks(self.con, start='2026-10-03', end='2026-10-09',
                                      previous_start='2026-10-11', previous_end='2026-10-17')
        comparison = viewmodel.weekly_comparison(data)
        sections = {s['title']: s for s in comparison['sections']}
        daily = sections['Day-by-day comparison (PHP)']['rows']
        self.assertEqual(daily[6][:2], ['Sat 10/17/26', 'Sat 10/03/26'])
        self.assertEqual(daily[0][:2], ['Sun 10/11/26', 'Sun 10/04/26'])
        self.assertEqual(sections['Sales increases by product (PHP, top 10)']['tones'][0][4], 'good')
        self.assertEqual(sections['BM cost decreases by product (PHP, top 10)']['tones'][0][4], 'good')
        self.assertNotIn(7, sections['Day-by-day comparison (PHP)']['tones'][0])

    def test_equal_sales_headline(self):
        data = analysis.compare_weeks(self.con, start='2026-10-16', end='2026-10-16')
        self.assertEqual(viewmodel.weekly_comparison(data)['summary'], 'Both periods had equal total sales.')

    def test_custom_comparison(self):
        data = analysis.compare_weeks(self.con, start='2026-10-13', end='2026-10-15',
                                      previous_start='2026-10-01', previous_end='2026-10-02')
        comparison = viewmodel.weekly_comparison(data)
        self.assertEqual(comparison['rows'][0][1:4], ['2,284.00', '2,826.00', '+542.00'])
        sections = {s['title']: s for s in comparison['sections']}
        self.assertEqual(comparison['rows'][0][4], '+23.73%')
        self.assertEqual(len(sections['Day-by-day comparison (PHP)']['rows']), 4)
        self.assertEqual(sections['Sales decreases by product (PHP per day, top 10)']['rows'][0][-1], '-200.00')
        self.assertEqual(comparison['rows'][-2][1:4], ['1,142.00', '942.00', '-200.00'])
        with self.assertRaises(analysis.NoData):
            analysis.compare_weeks(self.con, previous_start='2026-10-12', previous_end='2026-10-01')
        with self.assertRaises(analysis.NoData):
            analysis.compare_weeks(self.con, start='2026-10-12', end='2026-10-01')

    def test_comparison_missing_days(self):
        for end, days in [('2026-10-10', 3), ('2026-10-07', 0)]:
            data = analysis.compare_weeks(self.con, end)
            self.assertEqual(data['previous']['days'], days)
            report = analysis.analyze(self.con, data['current']['start'], end)
            self.assertFalse(report['comparable'])
            comparison = viewmodel.weekly_comparison(data)
            self.assertIn('Incomplete', comparison['summary'])
            self.assertFalse(any('by product' in s['title'] for s in comparison['sections']))
            self.assertTrue(all(row[3:] == ['N/A', 'N/A'] for row in comparison['rows']))

    def test_product_detail_and_trends(self):
        D = analysis.product_detail(self.con, '43000002', end='2026-10-17', days=30)
        self.assertEqual(D['tot_units'], 102.0)
        self.assertEqual(D['tot_bmu'], 25.0)
        self.assertIsNotNone(D['econ'])

        T = analysis.weekly_trends(self.con, end='2026-10-17', weeks=4)
        self.assertGreaterEqual(len(T['buckets']), 3)
        self.assertEqual(T['buckets'][-1]['end'], '2026-10-17')


class RouteTests(unittest.TestCase):
    def setUp(self):
        self.td = tempfile.TemporaryDirectory()
        self.db_path = os.path.join(self.td.name, 'routes.db')
        self.orig_db_path = db.DB_PATH
        db.DB_PATH = self.db_path
        con = db.connect(self.db_path)
        _seed_sample_db(con)
        db.ensure_user(con, 'tester', 'secret123')
        con.close()
        flask_app.app.config['TESTING'] = True
        self.client = flask_app.app.test_client()

    def tearDown(self):
        db.DB_PATH = self.orig_db_path
        self.td.cleanup()

    def _get_csrf(self, html):
        m = re.search(r'name="csrf_token"\s+value="([^"]+)"', html)
        return m.group(1) if m else ''

    def test_auth_csrf_and_endpoints(self):
        # Redirects when logged out
        r = self.client.get('/')
        self.assertEqual(r.status_code, 302)

        # Login page exposes CSRF token
        r = self.client.get('/login')
        self.assertEqual(r.status_code, 200)
        csrf = self._get_csrf(r.get_data(as_text=True))
        self.assertTrue(csrf)

        # POST without CSRF fails 400
        r = self.client.post('/login', data={'username': 'tester', 'password': 'secret123'})
        self.assertEqual(r.status_code, 400)

        # Valid login succeeds
        r = self.client.post('/login', data={'username': 'tester', 'password': 'secret123', 'csrf_token': csrf}, follow_redirects=True)
        self.assertEqual(r.status_code, 200)

        for path in ('/report', '/api/report-rows', '/trends', '/history', '/settings', '/product/39000001', '/report-par.pdf', '/order-list.csv', '/report.csv'):
            resp = self.client.get(path)
            self.assertEqual(resp.status_code, 200, path)

        home = self.client.get('/').get_data(as_text=True)
        self.assertIn('action="/compare" id="compare-dates"', home)
        self.assertIn('name="previous_start" value="2026-10-04"', home)
        for path in ('/', '/report', '/trends'):
            html = self.client.get(path).get_data(as_text=True)
            self.assertRegex(html, r'href="/compare(?:\?[^"]*)?"[^>]*>Compare weeks</a>')
        query = '?end=2026-10-17&cat=Fresh+Food&store=6216-Main'
        page = self.client.get('/compare' + query)
        self.assertIn(b'-31.61%', page.data)
        self.assertIn(b'formaction="/compare.pdf"', page.data)
        custom = '?start=2026-10-13&end=2026-10-15&previous_start=2026-10-01&previous_end=2026-10-02'
        custom_page = self.client.get('/compare' + custom)
        self.assertIn(b'3/3 OR days', custom_page.data)
        self.assertIn(b'2/2 OR days', custom_page.data)
        self.assertIn(b'Sales per day', custom_page.data)
        self.assertIn(b'<h2>Oct 13 to 15, 2026 had higher total sales by PHP 542.00.', custom_page.data)
        self.assertNotIn(b'in B was', custom_page.data)
        for label in (b'Oct 1 to 2, 2026', b'Oct 13 to 15, 2026'):
            for metric in (b'Sales', b'BM cost'):
                self.assertGreaterEqual(custom_page.data.count(metric + b'<br>' + label), 2)
        self.assertNotIn(b'Sales A</th>', custom_page.data)
        custom_pdf = self.client.get('/compare.pdf' + custom)
        self.assertIn('2026-10-13_to_2026-10-15_vs_2026-10-01_to_2026-10-02',
                      custom_pdf.headers['Content-Disposition'])
        pdf = self.client.get('/compare.pdf' + query)
        self.assertEqual(pdf.mimetype, 'application/pdf')
        self.assertIn('attachment', pdf.headers['Content-Disposition'])
        import io
        import pdfplumber
        with pdfplumber.open(io.BytesIO(pdf.data)) as document:
            content = ' '.join(page.extract_text() for page in document.pages)
            self.assertIn('Bad merchandise by product', content)
            self.assertIn('Oct 4\u201310', content)
            self.assertIn('Oct 11\u201317', content)
            self.assertIn('3,164.00 2,164.00 -1,000.00', content)
            self.assertIn('-31.61%', content)
            self.assertIn('Stockout Sandwich', content)
            for title in ('Categories (PHP)', 'Day-by-day comparison', 'Suggested orders', 'BM cost increases'):
                self.assertIn(title, content)
                self.assertIn(title.encode(), page.data)

        with pdfplumber.open(io.BytesIO(custom_pdf.data)) as document:
            content = document.pages[0].extract_text()
            self.assertIn('Oct 13 to 15, 2026', content)
            self.assertIn('Oct 1 to 2, 2026', content)
            self.assertIn('-200.00', content)
            self.assertIn('Oct 13 to 15, 2026 had higher total sales by PHP 542.00.', ' '.join(content.split()))

        rows_json = self.client.get('/api/report-rows').get_json()
        self.assertTrue(rows_json['ok'])
        self.assertIn('sell_units', rows_json)
        self.assertIn('orders', rows_json)

        # Inline product meta API updates net_order
        resp = self.client.post(
            '/api/product-meta',
            json={'code': '39000001', 'on_hand': 7, 'pack_size': 5, 'raw_order': 77},
            headers={'X-CSRF-Token': csrf},
        )
        self.assertEqual(resp.status_code, 200)
        data = resp.get_json()
        self.assertTrue(data['ok'])
        self.assertEqual(data['net_order'], 70)

        # Settings save & password change
        resp = self.client.post('/settings', data={
            'csrf_token': csrf, 'baseline_days': '31', 'weekday_days': '45', 'regular_days': '6',
            'cut_rate': '25', 'cut_factor': '0.70', 'trim_rate': '10', 'trim_factor': '0.85',
            'increase_rate': '3', 'increase_min_demand': '5', 'increase_factor': '1.10',
            'perishable_pick': ['39', '43'], 'watch_folder': '',
        }, follow_redirects=True)
        self.assertEqual(resp.status_code, 200)

        # Store settings add & set_default
        resp = self.client.post('/settings/stores', data={
            'csrf_token': csrf, 'action': 'add', 'name': '6218-Branch2', 'alias': 'Branch 2',
        }, follow_redirects=True)
        self.assertEqual(resp.status_code, 200)
        self.assertIn('Branch 2', resp.get_data(as_text=True))

        # SKU rule override save & clear
        resp = self.client.post('/settings/override', data={
            'csrf_token': csrf, 'code': '39000001', 'action_override': 'HOLD', 'pack_size': '6', 'min_par': '12',
        }, follow_redirects=True)
        self.assertEqual(resp.status_code, 200)
        self.assertIn('Always Hold', resp.get_data(as_text=True))

        resp = self.client.post('/history/delete-bm', data={'csrf_token': csrf, 'doc_id': 'BM_DRAFT_2'}, follow_redirects=True)
        self.assertEqual(resp.status_code, 200)
        self.assertIn('Deleted BM slip BM_DRAFT_2', resp.get_data(as_text=True))


if __name__ == '__main__':
    unittest.main(verbosity=2)
