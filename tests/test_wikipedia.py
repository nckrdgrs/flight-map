"""Tests for globalmap/wikipedia.py."""
import pathlib
import sys
import tempfile
import unittest

ROOT = pathlib.Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "globalmap"))
import app  # noqa: E402
import wikipedia  # noqa: E402


class MenuAndWikipediaTests(unittest.TestCase):

    def test_wikipedia_parse_queries_and_cache(self):
        payload = {"query": {"pages": [
            {"index": 2, "title": "Evil",
             "thumbnail": {"source": "https://evil.example/x.jpg"}},
            {"index": 1, "title": "Boeing 737",
             "description": "American narrow-body airliner",
             "categories": [{"title": "Category:Boeing aircraft"},
                            {"title": "Category:Jet airliners"}],
             "pageimage": "737.jpg",
             "thumbnail": {"source":
                           "https://upload.wikimedia.org/thumb/737.jpg"},
             "fullurl": "https://en.wikipedia.org/wiki/Boeing_737"}]}}
        result = wikipedia.parse_wikipedia_image(payload, "q")
        self.assertEqual(result["title"], "Boeing 737")
        self.assertIn("upload.wikimedia.org", result["image"])
        self.assertIn("File:737.jpg", result["file"])
        queries = wikipedia.wikipedia_queries(
            registration="N123", type_name="Boeing 737-800",
            type_code="B738", operator="Acme Air")
        self.assertIn('"N123" aircraft', queries[0])
        self.assertTrue(any("Boeing 737-800" in q for q in queries))
        with tempfile.TemporaryDirectory() as td:
            calls = []
            def fetch(q):
                calls.append(q)
                return result if "737-800" in q else None
            got = wikipedia.wikipedia_image(
                type_name="Boeing 737-800", type_code="B738",
                fetcher=fetch, cache_dir=td, now=1000)
            self.assertEqual(got["title"], "Boeing 737")
            self.assertFalse(got["cached"])
            again = wikipedia.wikipedia_image(
                type_name="Boeing 737-800", type_code="B738",
                fetcher=lambda q: self.fail("cache miss"),
                cache_dir=td, now=2000)
            self.assertTrue(again["cached"])
            # Negative cache.
            self.assertIsNone(wikipedia.wikipedia_image(
                type_code="ZZZZ", fetcher=lambda q: None,
                cache_dir=td, now=3000))
            self.assertIsNone(wikipedia.wikipedia_image(
                type_code="ZZZZ",
                fetcher=lambda q: self.fail("negative cache miss"),
                cache_dir=td, now=4000))
            # Fetch failure degrades, not cached as negative.
            def boom(q):
                raise OSError("down")
            self.assertIsNone(wikipedia.wikipedia_image(
                type_code="YYYY", fetcher=boom, cache_dir=td, now=5000))

    def _wiki_page(self, index, title, **kw):
        page = {"index": index, "title": title,
                "pageimage": kw.pop("pageimage", "Plane.jpg"),
                "thumbnail": {"source":
                              "https://upload.wikimedia.org/x.jpg"},
                "fullurl": "https://en.wikipedia.org/wiki/"
                           + title.replace(" ", "_")}
        page.update(kw)
        return page

    def test_wikipedia_aircraft_validation(self):
        def parse(*pages):
            return wikipedia.parse_wikipedia_image(
                {"query": {"pages": list(pages)}}, "q")
        # Airline / airport / person / company / disambiguation /
        # list pages are rejected even with a thumbnail.
        self.assertIsNone(parse(self._wiki_page(
            1, "Acme Air", description="American airline",
            categories=[{"title": "Category:Airlines of the United States"}],
            extract="Acme Air is an American airline that operates "
                    "Boeing aircraft.")))
        self.assertIsNone(parse(self._wiki_page(
            1, "Acme Airport", description="Airport in Ohio",
            categories=[{"title": "Category:Airports in Ohio"}],
            extract="Acme Airport is an airport serving aircraft.")))
        self.assertIsNone(parse(self._wiki_page(
            1, "Jane Pilot", description="American aviator",
            categories=[{"title": "Category:American aviators"},
                        {"title": "Category:Aircraft designers"}],
            extract="Jane Pilot was an American aviator.")))
        self.assertIsNone(parse(self._wiki_page(
            1, "Boeing", description="American aircraft manufacturer",
            categories=[{"title":
                         "Category:Aircraft manufacturers of the United States"}],
            extract="Boeing is an American aerospace manufacturer.")))
        self.assertIsNone(parse(self._wiki_page(
            1, "737 (disambiguation)",
            pageprops={"disambiguation": ""},
            categories=[{"title": "Category:Boeing aircraft"}])))
        self.assertIsNone(parse(self._wiki_page(
            1, "List of Boeing aircraft",
            categories=[{"title": "Category:Boeing aircraft"}])))
        self.assertIsNone(parse(self._wiki_page(
            1, "USS Example", description="Aircraft carrier",
            categories=[{"title": "Category:Aircraft carriers"}],
            extract="USS Example is an aircraft carrier.")))
        # Aircraft type / helicopter / UAV / specific airframe pass.
        for title, kw in [
                ("Boeing 737", {"categories":
                                [{"title": "Category:Boeing aircraft"}]}),
                ("Bell 407", {"description": "American helicopter"}),
                ("MQ-9 Reaper", {"categories": [{"title":
                    "Category:Unmanned aerial vehicles of the United States"}]}),
                ("N12345", {"categories":
                            [{"title": "Category:Individual aircraft"}]}),
                ("Cessna 172", {"extract":
                    "The Cessna 172 is an American four-seat, single-engine, "
                    "high-wing, fixed-wing aircraft."})]:
            got = parse(self._wiki_page(1, title, **kw))
            self.assertIsNotNone(got, title)
            self.assertEqual(got["title"], title)
        # Logo/map/svg images rejected even on an aircraft page.
        for img in ("Boeing_logo.svg", "Route_map.png", "Flag.png"):
            self.assertIsNone(parse(self._wiki_page(
                1, "Boeing 737", pageimage=img,
                description="American narrow-body airliner")), img)
        # Top hit fails validation -> next candidate is used.
        got = parse(
            self._wiki_page(1, "Acme Air",
                            description="American airline"),
            self._wiki_page(2, "Boeing 737",
                            description="American narrow-body airliner"))
        self.assertEqual(got["title"], "Boeing 737")
        # All candidates rejected -> None (negative-cached upstream).
        self.assertIsNone(parse(
            self._wiki_page(1, "Acme Air",
                            description="American airline"),
            self._wiki_page(2, "Acme Airport",
                            description="Airport in Ohio")))

    def test_wikipedia_cache_version_invalidates_old(self):
        with tempfile.TemporaryDirectory() as td:
            result = {"image": "https://upload.wikimedia.org/x.jpg",
                      "title": "Wrong Page", "article": "https://x",
                      "file": None, "query": "q", "credit": "Wikipedia"}
            # Seed a pre-validation (v1) cache entry under the old key.
            import hashlib, json as _json, os as _os
            queries = wikipedia.wikipedia_queries(type_code="B738")
            old_key = hashlib.sha256(
                "\n".join(q.lower() for q in queries)
                .encode("utf-8")).hexdigest()[:32]
            with open(_os.path.join(td, old_key + ".json"), "w") as fh:
                _json.dump({"fetched_at": 1000, "queries": queries,
                            "result": result}, fh)
            calls = []
            got = wikipedia.wikipedia_image(
                type_code="B738",
                fetcher=lambda q: calls.append(q) or None,
                cache_dir=td, now=2000)
            self.assertIsNone(got)          # old positive not served
            self.assertTrue(calls)          # refetched instead


class Audit20261216Tests(unittest.TestCase):
    """Regressions from the 2026-12-16 post-ship audit."""

    def test_wikipedia_article_scheme_and_cache_revalidation(self):
        payload = {"query": {"pages": [{
            "index": 1, "title": "Boeing 737",
            "description": "American airliner",
            "thumbnail": {"source": "https://upload.wikimedia.org/x.jpg"},
            "fullurl": "javascript://en.wikipedia.org/%0aalert(1)"}]}}
        result = wikipedia.parse_wikipedia_image(payload, "q")
        self.assertTrue(result["article"].startswith(
            "https://en.wikipedia.org/wiki/"))
        with tempfile.TemporaryDirectory() as td:
            good = {"image": "https://upload.wikimedia.org/x.jpg",
                    "title": "T",
                    "article": "https://en.wikipedia.org/wiki/T"}
            wikipedia.wikipedia_image(type_code="B738",
                                fetcher=lambda q: good,
                                cache_dir=td, now=1000)
            cache_file = next(pathlib.Path(td).glob("*.json"))
            import json
            meta = json.loads(cache_file.read_text())
            meta["result"] = {"image": "javascript:alert(1)",
                              "title": "x",
                              "article": "javascript:alert(2)"}
            cache_file.write_text(json.dumps(meta))
            self.assertIsNone(wikipedia.wikipedia_image(
                type_code="B738", fetcher=lambda q: None,
                cache_dir=td, now=2000))

    def test_wikipedia_first_query_failure_tries_rest(self):
        calls = []
        def flaky(q):
            calls.append(q)
            if len(calls) == 1:
                raise OSError("429")
            return {"image": "https://upload.wikimedia.org/x.jpg",
                    "title": "T"}
        got = wikipedia.wikipedia_image(registration="N1",
                                  type_name="Boeing 737",
                                  fetcher=flaky, cache_dir="",
                                  now=1000)
        self.assertEqual(got["title"], "T")
        self.assertEqual(len(calls), 2)


if __name__ == "__main__":
    unittest.main()
