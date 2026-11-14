import json
import unittest

from realtime.report import summarize


class ReportTests(unittest.TestCase):
    def test_ground_and_seam_distributions_do_not_pool_point_quantiles(self):
        items = [dict(id=str(i), seq=i, status="pair_aligned", ground_alt_enu=13 + i,
                      ground_src="sfm_seam", agl_m=126 - i,
                      seam=dict(median_m=i, p90_m=i * 2, max_m=i * 3, n=100),
                      timing_ms=dict(warp=10 * i), lag_s=i / 2) for i in (1, 2, 3)]
        items.append(dict(id="waiting", seq=0, status="waiting_scale"))
        report = summarize(dict(session="s", items=items),
                           dict(ground_model=dict(value=13.1, src="sfm_seam", samples=[12, 13, 14])))
        self.assertEqual(report["counts"], {"pair_aligned": 3, "waiting_scale": 1})
        self.assertEqual(report["pair_aligned_fraction"], .75)
        self.assertEqual(report["seam"]["median_m"]["median"], 2)
        self.assertAlmostEqual(report["seam"]["median_m"]["p90"], 2.8)
        self.assertEqual(report["seam"]["p90_m"]["max"], 6)
        self.assertEqual(report["seam"]["max_m"]["max"], 9)
        self.assertEqual(report["pair_aligned_seam"]["max_m"]["n"], 3)
        self.assertEqual(report["ground"]["alt_enu_m"], 13.1)
        self.assertEqual(report["ground"]["sample_count"], 3)
        self.assertAlmostEqual(report["ground"]["spread_m"], 1.4826)
        self.assertEqual(report["metrics"]["warp_ms"]["median"], 20)
        self.assertEqual(report["metrics"]["lag_s"]["max"], 1.5)
        json.dumps(report, allow_nan=False)

    def test_empty_and_unavailable_values_are_valid_json(self):
        report = summarize(dict(items=[dict(status="waiting_scale", seam=dict(median_m=float("inf")),
                                           timing_ms=dict(warp=None), lag_s=None)]))
        self.assertEqual(report["seam"]["median_m"]["n"], 0)
        self.assertIsNone(report["seam"]["max_m"]["max"])
        self.assertIsNone(report["ground"]["alt_enu_m"])
        self.assertEqual(summarize({})["pair_aligned_fraction"], 0)
        json.dumps(report, allow_nan=False)

    def test_ba_acceptance_final_status_and_diagnostics_have_distinct_denominators(self):
        items = [dict(id="first", status="ba_window", ba=dict(ok=False, reason="too_few_cameras"),
                      timing_ms=dict(ba=5)),
                 dict(id="second", status="ba_window", ba=dict(ok=True, gps_shift_m=4.5),
                      timing_ms=dict(ba=250), seam=dict(median_m=.4, p90_m=.8)),
                 dict(id="third", status="prior_backlog")]
        report = summarize(dict(items=items), dict(ground_model=dict(value=13., src="ba_chain", n_pairs=5)))
        self.assertAlmostEqual(report["ba_window_fraction"], 2 / 3)
        self.assertAlmostEqual(report["prior_backlog_fraction"], 1 / 3)
        self.assertEqual(report["ba"]["attempted"], 2)
        self.assertEqual(report["ba"]["accepted"], 1)
        self.assertEqual(report["ba"]["acceptance_rate"], .5)
        self.assertEqual(report["ba"]["rejection_reasons"], {"too_few_cameras": 1})
        self.assertEqual(report["ba"]["gps_shift_m"]["median"], 4.5)
        self.assertEqual(report["ba"]["solves_over_200ms"], 1)
        self.assertEqual(report["ba"]["gps_shifts_over_3m"], 1)
        self.assertEqual(report["metrics"]["ba_ms"]["median"], 127.5)
        self.assertEqual(report["ba_window_seam"]["median_m"]["n"], 1)
        self.assertEqual(report["ground"]["n_pairs"], 5)
        json.dumps(report, allow_nan=False)
