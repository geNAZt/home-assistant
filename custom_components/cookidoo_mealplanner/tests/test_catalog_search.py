"""Unit tests for full-catalog Cookidoo search (Algolia + /search fallback)."""

from __future__ import annotations

import json
import types
import unittest

from tests import load_catalog_search_module

const, catalog_search = load_catalog_search_module()


class _FakeResponse:
    def __init__(self, status: int, payload: object, content_type: str = "application/json") -> None:
        self.status = status
        self._payload = payload
        self.headers = {"Content-Type": content_type}

    async def __aenter__(self) -> _FakeResponse:
        return self

    async def __aexit__(self, *args: object) -> None:
        return None

    async def json(self, content_type: str | None = None) -> object:
        return self._payload

    async def text(self) -> str:
        if isinstance(self._payload, str):
            return self._payload
        return json.dumps(self._payload)


class _FakeSession:
    def __init__(self, handler) -> None:
        self._handler = handler
        self.calls: list[tuple[str, str]] = []

    def get(self, url: str, **kwargs: object) -> _FakeResponse:
        self.calls.append(("GET", url))
        return self._handler("GET", url, kwargs)

    def post(self, url: str, **kwargs: object) -> _FakeResponse:
        self.calls.append(("POST", url))
        return self._handler("POST", url, kwargs)


def _make_fake_cookidoo() -> object:
    return types.SimpleNamespace(
        localization=types.SimpleNamespace(
            url="https://cookidoo.de/foundation/de-DE",
            country_code="de",
            language="de-DE",
        ),
        auth_data=types.SimpleNamespace(access_token="fake_oauth_token"),
    )


class TestCatalogSearch(unittest.IsolatedAsyncioTestCase):
    """Test suite for catalog_search.py."""

    def test_build_algolia_filter_string_strict_and_relaxed(self) -> None:
        strict_expr = catalog_search.build_algolia_filter_string(
            main_courses_only=True,
            max_total_time_min=45,
            min_rating=4.3,
            tm_version="TM7",
            strict=True,
        )
        self.assertIn("VrkNavCategory-RPF-003", strict_expr)
        self.assertIn("totalTime <= 2700", strict_expr)
        self.assertIn("rating >= 4.3", strict_expr)
        self.assertIn("(tmversion:TM7 OR tmversion:TM6)", strict_expr)

        relaxed_expr = catalog_search.build_algolia_filter_string(
            categories=["vegetarisch"],
            max_total_time_min=30,
            min_rating=4.5,
            tm_version="TM7",
            strict=False,
        )
        self.assertEqual(
            relaxed_expr,
            "categories.id:VrkNavCategory-RPF-006 AND totalTime <= 1800",
        )

    def test_normalize_catalog_hit_and_html_fallback(self) -> None:
        hit = catalog_search.normalize_catalog_hit(
            {
                "objectID": "r123456",
                "title": "Cremiges Thai-Curry",
                "rating": 4.74,
                "numberOfRatings": 420,
                "activeTime": 1200,
                "totalTime": 2100,
                "image": "//{assethost}/image/upload/{transformation}/curry.jpg",
                "categories": [{"id": "VrkNavCategory-RPF-004", "title": "Fleisch"}],
            }
        )
        assert hit is not None
        self.assertEqual(hit["recipe_id"], "r123456")
        self.assertEqual(hit["rating"], 4.74)
        self.assertEqual(hit["rating_count"], 420)
        self.assertEqual(hit["active_time_min"], 20)
        self.assertEqual(hit["total_time_min"], 35)
        self.assertEqual(
            hit["image_url"],
            "https://assets.tmecosys.com/image/upload/t_web_rdp_recipe_584x480_1_5x/curry.jpg",
        )
        self.assertEqual(
            hit["thumbnail_url"],
            "https://assets.tmecosys.com/image/upload/t_web_shared_recipe_221x240/curry.jpg",
        )
        self.assertTrue(hit["cookidoo_url"].endswith("/recipes/recipe/de-DE/r123456"))

        html = """
        <core-tile data-recipe-id="r999">
          <img src="https://example.com/pasta.jpg" />
          <p class="core-tile__description-text">Schnelle Zitronen-Pasta</p>
          <span>4,8 ★</span>
        </core-tile>
        """
        parsed = catalog_search.parse_html_search_fallback(html)
        self.assertEqual(len(parsed), 1)
        self.assertEqual(parsed[0]["recipe_id"], "r999")
        self.assertEqual(parsed[0]["title"], "Schnelle Zitronen-Pasta")
        self.assertEqual(parsed[0]["rating"], 4.8)

    def test_build_sampling_queries_mixes_tags_and_categories(self) -> None:
        specs = catalog_search.build_sampling_queries(
            const.DEFAULT_TASTE_PROFILE,
            llm_queries=["Thai Curry Kokos", "Gnocchi Tomaten"],
            count=7,
        )
        self.assertEqual(len(specs), 7)
        queries = [s["query"] for s in specs]
        self.assertIn("Thai Curry Kokos", queries)
        self.assertIn("Gnocchi Tomaten", queries)
        self.assertTrue(any(s["categories"] is not None for s in specs))

    def test_build_sampling_queries_respects_max_page(self) -> None:
        seen_pages: list[int] = []
        for _ in range(15):
            specs = catalog_search.build_sampling_queries(
                const.DEFAULT_TASTE_PROFILE,
                count=7,
                max_page=10,
            )
            self.assertEqual(len(specs), 7)
            for s in specs:
                self.assertGreaterEqual(s["page"], 0)
                self.assertLessEqual(s["page"], 10)
                seen_pages.append(s["page"])
        self.assertTrue(any(p > 4 for p in seen_pages))

    def test_crawl_slices_and_profile_driven_sampling(self) -> None:
        slices = catalog_search.get_catalog_crawl_slices()
        self.assertGreater(len(slices), 400)
        labels = [s["label"] for s in slices]
        self.assertIn("Gesamtkatalog", labels)
        self.assertTrue(any(s["categories"] == [const.ALL_COOKIDOO_CATEGORIES["vegetarisch"]] for s in slices))
        self.assertTrue(
            any(
                s["categories"] == [const.ALL_COOKIDOO_CATEGORIES["vegetarisch"]] and s["query"] == "a"
                for s in slices
            )
        )

        # When preferred_categories are configured, sampling targets those categories
        cat_profile = {
            **const.DEFAULT_TASTE_PROFILE,
            "preferred_categories": ["vegetarisch"],
            "main_courses_only": False,
        }
        specs = catalog_search.build_sampling_queries(cat_profile, count=5, max_page=2)
        self.assertTrue(
            any(
                s["categories"] == [const.ALL_COOKIDOO_CATEGORIES["vegetarisch"]]
                for s in specs
            )
        )

    async def test_algolia_primary_and_400_relaxed_retry(self) -> None:
        post_count = 0

        def _handler(method: str, url: str, kwargs: dict) -> _FakeResponse:
            nonlocal post_count
            if "subscription/token" in url:
                return _FakeResponse(
                    200,
                    {"apiKey": "algolia_key_123", "validUntil": 9999999999.0},
                )
            if "algolia.net" in url:
                post_count += 1
                if post_count == 1:
                    return _FakeResponse(400, {"message": "invalid facet"})
                return _FakeResponse(
                    200,
                    {
                        "results": [
                            {
                                "hits": [
                                    {
                                        "id": "r_good",
                                        "title": "Lachs-Curry",
                                        "rating": 4.7,
                                        "numberOfRatings": 312,
                                        "activeTime": 900,
                                        "totalTime": 1800,
                                    },
                                    {
                                        "id": "r_low",
                                        "title": "Fade Suppe",
                                        "rating": 3.5,
                                        "numberOfRatings": 40,
                                        "activeTime": 600,
                                        "totalTime": 1200,
                                    },
                                ],
                                "nbHits": 2,
                                "nbPages": 1,
                                "page": 0,
                            }
                        ]
                    },
                )
            return _FakeResponse(404, {})

        session = _FakeSession(_handler)
        client = catalog_search.CookidooCatalogSearchClient(_make_fake_cookidoo(), session)
        res = await client.async_search_catalog(
            query="Curry", min_rating=4.3, max_active_time=25
        )
        self.assertEqual(post_count, 2)
        self.assertEqual(res["backend"], "algolia")
        self.assertEqual([h["recipe_id"] for h in res["hits"]], ["r_good"])

    async def test_fallback_to_cookidoo_json_search_when_algolia_unavailable(self) -> None:
        def _handler(method: str, url: str, kwargs: dict) -> _FakeResponse:
            if "subscription/token" in url:
                return _FakeResponse(503, {"error": "unavailable"})
            if "/search/de-DE" in url and "Accept" in (kwargs.get("headers") or {}) and kwargs["headers"]["Accept"] == "text/html":
                return _FakeResponse(200, "<html>no algolia key here</html>", "text/html")
            if "/search/de-DE" in url:
                return _FakeResponse(
                    200,
                    {
                        "data": [
                            {
                                "id": "r_fb1",
                                "title": "Ofengemüse mit Feta",
                                "rating": 4.6,
                                "numberOfRatings": 185,
                                "totalTime": 2400,
                            }
                        ],
                        "totalHits": 1,
                        "totalPages": 1,
                    },
                )
            return _FakeResponse(404, {})

        session = _FakeSession(_handler)
        client = catalog_search.CookidooCatalogSearchClient(_make_fake_cookidoo(), session)
        res = await client.async_search_catalog(query="Ofengemüse", min_rating=4.3)
        self.assertEqual(res["backend"], "cookidoo_json")
        self.assertEqual(len(res["hits"]), 1)
        self.assertEqual(res["hits"][0]["recipe_id"], "r_fb1")


if __name__ == "__main__":
    unittest.main()
