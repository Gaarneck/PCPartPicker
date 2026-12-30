"""Tests of the scraper. They use small made-up pages and never open a website."""

import json

import pytest

from pcdb.dataset import load_dataset
from scraper import blender, gaming, xkom


def product(product_id="7", **changes):
    return {
        "id": product_id, "price": 249, "availabilityStatus": "Available",
        "webUrl": f"/p/{product_id}-procesor.html?cid=ad", "fullName": "AMD\u00a0Test 7",
        "ratingFivePoints": 4.5, "ratingCount": 12,
        "featureSummaryStructured": [
            {"shortName": "Gniazdo procesora", "valueGroups": [{"shortName": "Socket AM5"}]}],
        "features": [
            {"key": "Obsługiwany chipset", "values": [{"name": "X870"}, {"name": "B850"}]}],
        **changes,
    }


def page(products, listed, pages=1, total=None):
    state = {
        "products": {item["id"]: item for item in products},
        "productsLists": {"listingContainer": [{"type": "Base", "id": i} for i in listed]},
        "listing": {"totalProductsCount": str(total or len(listed)),
                    "paginationState": {"totalPages": pages}},
    }
    return ("<script>window.__INITIAL_STATE__ = window.__INITIAL_STATE__ || {}; "
            f"window.__INITIAL_STATE__['app'] = {json.dumps(state)};\n window.x = 1;</script>")


@pytest.fixture
def website(monkeypatch, tmp_path):
    """Serve pages from a dict: listing page number or product id -> html."""
    pages = {}
    requested = []

    def download(url, params=None):
        key = params["page"] if params else url.split("/p/")[1].split("-")[0]
        requested.append(key)
        return type("Response", (), {"text": pages[key]})

    monkeypatch.setattr(xkom, "download", download)
    monkeypatch.setattr(xkom, "CACHE_DIR", tmp_path / "cache")
    return pages, requested


def test_scraped_file_can_be_imported(website, tmp_path):
    pages, _ = website
    sold_out = product("8", availabilityStatus="Unavailable")
    recommended = product("9")
    pages[1] = page([product(), sold_out, recommended], listed=["7", "8"])
    pages["7"] = page([product()], listed=[])
    xkom.scrape("cpu", tmp_path, quick=False, refresh=False)

    dataset = load_dataset(tmp_path)
    assert not dataset.errors
    [component] = dataset.components["CPU"]
    properties = component["properties"]
    assert properties["url"] == "https://www.x-kom.pl/p/7-procesor.html"
    assert properties["supported_chipsets"] == ["x870", "b850"]
    assert properties["user_rating"] == 4.5
    assert properties["name"] == "AMD Test 7"
    assert component["links"]["HAS_SOCKET", "Socket"] == ["AM5"]


def test_product_pages_are_cached_and_can_be_refreshed(website, tmp_path):
    pages, requested = website
    pages[1] = page([product()], listed=["7"])
    pages["7"] = page([product()], listed=[])
    for refresh, expected in ((False, 1), (False, 1), (True, 2)):
        xkom.scrape("cpu", tmp_path, quick=False, refresh=refresh)
        assert requested.count("7") == expected


def test_quick_only_refreshes_saved_products(website, tmp_path):
    pages, requested = website
    pages[1] = page([product()], listed=["7"])
    pages["7"] = page([product()], listed=[])
    xkom.scrape("cpu", tmp_path, quick=False, refresh=False)
    requested.clear()
    pages[1] = page([product(price=199), product("10")], listed=["7", "10"])
    xkom.scrape("cpu", tmp_path, quick=True, refresh=False)
    [record] = json.loads((tmp_path / "cpu_result.json").read_text())
    assert record["price"] == 199
    assert record["specifications"]["obslugiwany chipset"] == ["x870", "b850"]
    assert requested == [1]


def test_repeated_page_does_not_duplicate_products(website, tmp_path):
    pages, _ = website
    pages[1] = page([product()], listed=["7"], pages=2, total=2)
    pages[2] = pages[1]
    assert list(xkom.list_products("cpu")) == ["7"]


@pytest.mark.parametrize("html", [
    "<html>new design</html>",
    page([product()], listed=["7"], total=500),
    page([], listed=["7"]),
])
def test_changed_website_does_not_overwrite_the_file(website, tmp_path, html):
    pages, _ = website
    pages[1] = html
    path = tmp_path / "cpu_result.json"
    path.write_text("old")
    with pytest.raises(xkom.PageChanged):
        xkom.scrape("cpu", tmp_path, quick=False, refresh=False)
    assert path.read_text() == "old"


def test_chip_matching_is_exact():
    rows = [
        ["AMD Ryzen 7 9800X3D 8-Core Processor", 330.04, 2000],
        ["NVIDIA GeForce RTX 5070 Laptop GPU", 3000, 50],
        ["NVIDIA GeForce RTX 5070 Ti", 7600, 900],
        ["Intel(R) Core(TM) i5-14500 CPU @ 2.60GHz", 240, 5],
        ["Intel Core i5-14500", 245, 72],
        ["NVIDIA RTX A2000", 1900, 134],
    ]
    scores, missing = blender.match_scores(
        {"AMD Ryzen 7 9800X3D", "GeForce RTX 5070", "Intel Core i5-14500", "Quadro RTX A2000"}, rows)
    assert {row["chip"]: row["score"] for row in scores} == {
        "AMD Ryzen 7 9800X3D": 330.0, "Intel Core i5-14500": 245, "Quadro RTX A2000": 1900}
    assert missing == ["GeForce RTX 5070"]


def test_gaming_scores_need_the_same_chip():
    rows = [{"name": "NVIDIA RTX 5070", "gaming_score": 82},
            {"name": "NVIDIA RTX 5070 Ti", "gaming_score": 87},
            {"name": "AMD RX 9070 XT", "gaming_score": 84},
            {"name": "NVIDIA RTX 3050", "gaming_score": 38},
            {"name": "NVIDIA RTX 3050 6GB", "gaming_score": 33},
            {"name": "Ryzen 5 7400F", "gaming_score": 80}]
    scores, missing = gaming.match_scores(
        {"GeForce RTX 5070", "Radeon RX 9070 XT", "Radeon RX 9070", "GeForce RTX 3050",
         "AMD Ryzen 5 7400"}, rows)
    assert {row["chip"]: row["score"] for row in scores} == {
        "GeForce RTX 5070": 82, "Radeon RX 9070 XT": 84, "GeForce RTX 3050": 33}
    assert missing == ["AMD Ryzen 5 7400", "Radeon RX 9070"]
