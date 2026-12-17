import unittest
from datetime import date, timedelta

from ipo_monitor.forward import observe, scorecard
from ipo_monitor.market import measure, Bar
from test_market import FILING, NOW, DAYS, tape


class ForwardCheck(unittest.TestCase):
    def setUp(self):
        self.row = dict(measure(tape(),DAYS,FILING.filed), screenable=True,
                        key=FILING.key, ticker="DEMO", cik=FILING.cik)
        self.book = {}
        observe(self.book,[self.row],"2026-12-16",NOW)
        self.obs = next(iter(self.book.values()))

    def test_record_before_open_and_freeze_cohort(self):
        self.assertEqual("pending",self.obs["outcome"])
        self.assertEqual("up + top quarter",self.obs["cohort"])
        observe(self.book,[dict(self.row,up_top=False)],"2026-12-16",NOW+timedelta(hours=8))
        self.assertEqual("up + top quarter",self.obs["cohort"])
        self.assertEqual(1,len(self.book))
        self.assertNotIn("gross_pct",self.obs)

    def test_next_session_even_if_halted(self):
        row = dict(self.row,screenable=False,status="HOLD",open_close_pct=-44.2)
        observe(self.book,[row],"2026-12-17",NOW+timedelta(days=1))
        self.assertEqual("observed",self.obs["outcome"])
        self.assertIn("-44.20%",scorecard(self.book))
        observe(self.book,[dict(row,open_close_pct=90)],"2026-12-17",NOW+timedelta(days=1))
        self.assertEqual(-44.2,self.obs["gross_pct"])

    def test_never_skip_a_day_to_fill_an_outcome(self):
        observe(self.book,[self.row],"2026-12-18",NOW+timedelta(days=4))
        self.assertEqual("missing",self.obs["outcome"])
        self.assertNotIn("gross_pct",self.obs)

    def test_wrong_security_is_missing(self):
        observe(self.book,[dict(self.row,ticker="OTHER")],"2026-12-17",NOW+timedelta(days=1))
        self.assertEqual("missing",self.obs["outcome"])

    def test_no_return_imputed_when_there_is_no_data(self):
        observe(self.book,[],"2026-12-17",NOW+timedelta(days=1))
        self.assertEqual("missing",self.obs["outcome"])
        self.assertNotIn("gross_pct",self.obs)

    def test_late_never_enters_benchmark(self):
        book = {}
        observe(book,[self.row],"2026-12-16",NOW.replace(hour=14,minute=30))
        observe(book,[self.row],"2026-12-17",NOW+timedelta(days=1))
        self.assertEqual("late",next(iter(book.values()))["outcome"])

    def test_exact_boundary(self):
        bars = tape()
        for price, expected in [(4.5,True),(4.499999,False)]:
            bars[DAYS[-1]]=Bar(DAYS[-1],4,5,3,price,300)
            snap=measure(bars,DAYS,FILING.filed)
            self.assertEqual(expected,snap["up_top"])
            self.assertAlmostEqual(12.5,snap["open_close_pct"],places=3)

    def test_short_session_then_holiday(self):
        book = {}
        observe(book,[self.row],"2026-12-24",NOW.replace(day=26))
        self.assertEqual("2026-12-28",next(iter(book.values()))["target"])
