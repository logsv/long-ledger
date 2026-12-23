"""fetch-docs and import-doc-facts, with a made-up company and no network."""

import io
import json
import sys
import tempfile
import unittest
import urllib.error
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "src"))

from isa.config import Config  # noqa: E402
from isa.importers import documents as D  # noqa: E402

CFG = Config.load(Path(__file__).resolve().parent.parent / "config").thresholds["documents"]
URL = "https://www.demopump.example/ar.pdf"
FILLER = "Our people and our purpose. " * 20
PNL = ("Consolidated Statement of Profit and Loss\nRevenue from operations  12,345.60  11,000.10\n"
       "Finance costs  45.20  40.10\nTotal expenses  9,000  8,500\nProfit before tax  1,500.5  1,400\n"
       + "Other line  1.1  2.2  3.3\n" * 10)
STANDALONE = PNL.replace("Consolidated", "Standalone")
SPEC = {"id": "AR-FY2026", "url": URL, "published_at": "2026-07-01"}


class Resp(io.BytesIO):
    pass


def opener(routes):
    calls = []

    def open_(req, timeout=None):
        calls.append(req.full_url)
        r = routes.get(req.full_url, 404)
        if isinstance(r, int):
            raise urllib.error.HTTPError(req.full_url, r, "x", {}, None)
        return Resp(r)
    open_.calls = calls
    return open_


class UrlRules(unittest.TestCase):
    def ok(self, url, site="demopump.example", hosts=()):
        return D.check_url(url, site, hosts, {"denied.example"})

    def test_allowed(self):
        self.ok(URL)
        self.ok("https://files.cdn.example/a.pdf", hosts=("files.cdn.example",))

    def test_refused(self):
        for url in ("http://www.demopump.example/a.pdf", "https://elsewhere.example/a.pdf", "https://10.0.0.1/a.pdf",
                    "https://x.denied.example/a.pdf", "https://u:p@www.demopump.example/a", "file:///etc/hosts"):
            with self.assertRaises(D.DocumentError, msg=url):
                self.ok(url)
        with self.assertRaises(D.DocumentError):  # naming a denied host does not unlock it
            self.ok("https://denied.example/a.pdf", hosts=("denied.example",))

    def test_redirect_is_checked(self):
        h = D._CheckedRedirects(self.ok)
        with self.assertRaises(D.DocumentError):
            h.redirect_request(D._request(URL), None, 302, "x", {}, "https://denied.example/a.pdf")


class PageChoice(unittest.TestCase):
    def test_keeps_statement_drops_filler_prefers_consolidated(self):
        one = {k: 1 for k in CFG["pages_per_kind"]}
        got = D.select_pages([FILLER, STANDALONE, FILLER, PNL, FILLER], one, 24)
        self.assertIn(4, got)
        self.assertNotIn(1, got)
        self.assertNotIn(2, got)

    def test_never_more_than_max(self):
        self.assertLessEqual(len(D.select_pages([PNL] * 50, CFG["pages_per_kind"], 2)), 2)


class FetchAndImport(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.base = Path(tmp.name)
        p = mock.patch.object(D, "pdf_pages", return_value=[FILLER, PNL])
        p.start()
        self.addCleanup(p.stop)

    def fetch(self, routes, spec=SPEC, cfg=CFG):
        o = opener(routes)
        return D.fetch_documents("DEMOPUMP", [spec], "demopump.example", self.base, cfg, opener=o, denied=set()), o.calls

    def rows(self, *rows):
        self.fetch({URL: b"%PDF-1.7 x"})
        keys = ("metric", "period_end", "value", "doc", "page", "note")
        return D.import_rows("DEMOPUMP", [dict(zip(keys, r)) for r in rows], self.base)

    def test_pack_has_only_the_statement(self):
        out, _ = self.fetch({URL: b"%PDF-1.7 x"})
        pack = Path(out["pack"]).read_text()
        self.assertIn("=== AR-FY2026 p.2 [", pack)
        self.assertNotIn("our purpose", pack)
        _, calls = self.fetch({})
        self.assertEqual(calls, [])  # already downloaded

    def test_refusals(self):
        robots = "https://www.demopump.example/robots.txt"
        for routes in ({URL: 403}, {URL: b"<html>"}, {robots: b"User-agent: *\nDisallow: /", URL: b"%PDF-"},
                       {robots: 403, URL: b"%PDF-"}):
            out, calls = self.fetch(routes)
            self.assertEqual(len(out["failed"]), 1, routes)
            self.assertLessEqual(calls.count(URL), 1)
        out, _ = self.fetch({URL: b"%PDF-" + b"x" * 100}, cfg={**CFG, "max_mb": 0})
        self.assertIn("larger", out["failed"][0]["reason"])
        out, _ = self.fetch({}, spec={**SPEC, "id": "../x"})
        self.assertIn("bad document id", out["failed"][0]["reason"])

    def test_printed_number_and_unit_conversion_pass(self):
        good, bad = self.rows(("revenue", "2026-03-31", "12345.60", "AR-FY2026", "2", "consolidated"),
                              ("revenue", "2025-03-31", "110.001", "AR-FY2026", "2", "lakh /100"),
                              ("ebit", "2026-03-31", "1545.7", "AR-FY2026", "2", "calc: 1500.5 + 45.20"),
                              ("auditor_qualified", "2026-03-31", "0", "AR-FY2026", "1", ""))
        self.assertEqual((len(good), bad), (4, []))
        self.assertEqual(good[0]["source"], "DEMOPUMP-AR-FY2026")
        self.assertEqual(good[0]["published_at"], "2026-07-01")
        self.assertTrue(good[0]["source_ref"].startswith(URL + " p.2"))

    def test_made_up_numbers_are_refused(self):
        good, bad = self.rows(("revenue", "2026-03-31", "12999", "AR-FY2026", "2", ""),
                              ("revenue", "2026-03-31", "12345.60", "AR-FY2026", "1", "wrong page"),
                              ("ebit", "2026-03-31", "1600", "AR-FY2026", "2", "calc: 1500.5 + 99.5"),
                              ("ebit", "2026-03-31", "1600", "AR-FY2026", "2", "calc:"),
                              ("revenue", "2026-03-31", "12345.60", "OTHER", "2", ""),
                              ("nonsense", "2026-03-31", "1", "AR-FY2026", "2", ""))
        self.assertEqual((good, len(bad)), ([], 6))


class Cli(unittest.TestCase):
    def test_reimport_keeps_confirmed_rows(self):
        from isa import cli
        from isa.storage.db import connect
        with tempfile.TemporaryDirectory() as tmp, mock.patch.object(D, "pdf_pages", return_value=[FILLER, PNL]), \
                mock.patch.object(cli, "_documents_dir", return_value=Path(tmp) / "docs"):
            D.fetch_documents("DEMOPUMP", [SPEC], "demopump.example", Path(tmp) / "docs", CFG,
                              opener=opener({URL: b"%PDF-"}), denied=set())
            conn = connect(Path(tmp) / "ledger")
            self.addCleanup(conn.close)

            def run(value):
                f = Path(tmp) / "rows.csv"
                f.write_text(f"metric,period_end,value,doc,page,note\nrevenue,2026-03-31,{value},AR-FY2026,2,\n")
                return cli.cmd_import_doc_facts(conn, None, mock.Mock(symbol="DEMOPUMP", file=str(f)))
            self.assertEqual(run("12345.6")["stored_pending"], 1)
            conn.execute("UPDATE fundamental_fact SET confirmed = 1")
            self.assertEqual(run("12345.6")["already_confirmed"], 1)
            self.assertIn("differs", run("11000.1")["refused"][0]["reason"])
            self.assertEqual(conn.execute("SELECT confirmed FROM fundamental_fact").fetchone()[0], 1)


if __name__ == "__main__":
    unittest.main()
