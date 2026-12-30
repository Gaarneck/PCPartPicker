"""Tests that do not need a database."""

import json

import pytest

from pcdb import parsers
from pcdb.categories import (BY_LABEL, cpu_chip, form_factors, gpu_chip, motherboard_memory_type,
                             psu_form_factor)
from pcdb.dataset import load_dataset


def cpu(product_id="1", **changes):
    return {
        "price": 100.0,
        "url": f"https://www.x-kom.pl/p/{product_id}-procesor.html",
        "title": f"CPU {product_id}",
        "info": {"gniazdo procesora:": "Socket AM5"},
        "specifications": {"gniazdo procesora (socket)": "socket am5", "kod x-kom": product_id},
        **changes,
    }


def load(tmp_path, records, file="cpu_result.json"):
    (tmp_path / file).write_text(json.dumps(records), encoding="utf-8")
    return load_dataset(tmp_path)


@pytest.mark.parametrize("parse, value, expected", [
    (parsers.number("mm"), "101,6 mm", {"x": 101.6}),
    (parsers.number("gb"), "32 gb (2x16 gb)", {"x": 32}),
    (parsers.number("w"), "750 w", {"x": 750}),
    (parsers.grouped_integer, "1 500 000 godz.", {"x": 1500000}),
    (parsers.grouped_integer, "90,000 iops", {"x": 90000}),
    (parsers.grouped_integer, "40000 h", {"x": 40000}),
    (parsers.weight, "5,3 kg", {"x": 5300}),
    (parsers.weight, "650 g", {"x": 650}),
    (parsers.yes_no, "tak", {"x": True}),
    (parsers.items, "AM4, AM5, AM4", {"x": ["AM4", "AM5"]}),
    (parsers.items, '3 x 2,5", 1 x 3,5"', {"x": ['3 x 2,5"', '1 x 3,5"']}),
    (parsers.text, "czarno - czerwony", {"x": "black - red"}),
    (parsers.text, "Something else", {"x": "Something else"}),
    (parsers.warranty, "24 miesiace (gwarancja producenta)",
     {"warranty_months": 24, "warranty_provider": "manufacturer"}),
    (parsers.warranty, "dozytownia (gwarancja sprzedawcy)",
     {"warranty_lifetime": True, "warranty_provider": "seller"}),
])
def test_parsers(parse, value, expected):
    assert parse("x", value) == expected


def test_clock_reads_base_and_boost():
    assert parsers.clock("ghz")("base_clock_ghz", "4.2 ghz (5.3 ghz w trybie turbo)") == {
        "base_clock_ghz": 4.2, "boost_clock_ghz": 5.3}


@pytest.mark.parametrize("value", ["600 - 2000 mm", "+4 pionowo", "8, +3 pionowo"])
def test_number_rejects_text_it_cannot_represent(value):
    with pytest.raises(ValueError):
        parsers.number("mm")("x", value)


def test_compatibility_names():
    assert form_factors(["mATX", "m-ATX", "ITX", "SSI CEB"]) == ["Micro-ATX", "Mini-ITX", "SSI CEB"]
    assert psu_form_factor({"standard": "SFX, ATX 3.1"}) == ["SFX"]
    assert psu_form_factor({"standard": "ATX 3.1"}) == ["ATX"]
    assert motherboard_memory_type({"socket": "Socket AM5"}) == ["DDR5"]
    assert motherboard_memory_type({"socket": "Socket 1700"}) == []
    assert motherboard_memory_type({"supported_memory": ["ddr5-5600 mhz", "ddr5-5200 mhz"]}) == ["DDR5"]


def test_variants_share_one_chip():
    assert cpu_chip({"name": "AMD Ryzen 5 8400F Tray"}) == cpu_chip({"name": "AMD Ryzen 5 8400F"})
    assert gpu_chip({"chipset": "Radeon™ RX 9070 XT"}) == ["Radeon RX 9070 XT"]


def test_new_scraper_format(tmp_path):
    record = cpu(rating={"score": 4.5, "count": 12}, specifications={
        "kod x-kom": ["1"], "obslugiwany chipset": ["x870", "b850"],
        "liczba watkow": ["12 watkow"], "chlodzenie w zestawie": ["nie"]})
    dataset = load(tmp_path, [record])
    properties = dataset.components["CPU"][0]["properties"]
    assert properties["supported_chipsets"] == ["x870", "b850"]
    assert (properties["thread_count"], properties["cooler_included"]) == (12, False)
    assert (properties["user_rating"], properties["review_count"]) == (4.5, 12)
    assert not any("old scraper" in warning for warning in dataset.warnings)


def test_product_without_reviews_has_no_rating(tmp_path):
    dataset = load(tmp_path, [cpu(rating={"score": None, "count": 0})])
    assert "user_rating" not in dataset.components["CPU"][0]["properties"]


def test_info_wins_over_truncated_specifications(tmp_path):
    record = cpu(info={"kompatybilnosc:": "AM4, AM5"},
                 specifications={"kompatybilnosc": "am4", "kod x-kom": "1"})
    dataset = load(tmp_path, [record], "air_cooler_result.json")
    assert dataset.components["AirCooler"][0]["links"]["SUPPORTS_SOCKET", "Socket"] == ["AM4", "AM5"]
    assert not any("old scraper" in warning for warning in dataset.warnings)

    del record["info"]["kompatybilnosc:"]
    dataset = load(tmp_path, [record], "air_cooler_result.json")
    assert any("old scraper" in warning for warning in dataset.warnings)


def test_identical_duplicate_is_skipped_with_a_warning(tmp_path):
    tracked = cpu(url=cpu()["url"] + "?cid=ad")
    dataset = load(tmp_path, [cpu(), tracked])
    assert not dataset.errors
    assert len(dataset.components["CPU"]) == 1
    assert any("skipped 1 duplicate" in warning for warning in dataset.warnings)


def test_conflicting_duplicate_is_an_error(tmp_path):
    dataset = load(tmp_path, [cpu(), cpu(price=200.0)])
    assert "appears twice with different data" in dataset.errors[0]


def test_same_product_in_two_files_is_an_error(tmp_path):
    load(tmp_path, [cpu()])
    dataset = load(tmp_path, [cpu()], "gpu_result.json")
    assert "is also in cpu_result.json" in dataset.errors[0]


@pytest.mark.parametrize("changes", [
    {"price": None}, {"price": 0}, {"price": "99"}, {"title": ""}, {"info": None},
    {"url": "javascript:alert(1)"}, {"specifications": {"kod x-kom": "2"}},
    {"rating": {"score": 9, "count": 3}},
])
def test_broken_record_is_an_error(tmp_path, changes):
    assert load(tmp_path, [cpu(**changes)]).errors


def test_empty_or_invalid_file_is_an_error(tmp_path):
    assert load(tmp_path, []).errors
    (tmp_path / "cpu_result.json").write_text("[{")
    assert load_dataset(tmp_path).errors


def test_unknown_field_is_kept(tmp_path):
    record = cpu()
    record["info"]["nowe pole:"] = "abc"
    dataset = load(tmp_path, [record])
    assert dataset.components["CPU"][0]["properties"]["nowe_pole"] == "abc"
    assert any("unknown field 'nowe pole'" in warning for warning in dataset.warnings)


def test_repository_dataset_is_valid():
    dataset = load_dataset()
    assert not dataset.errors
    assert dataset.components.keys() == BY_LABEL.keys()
    assert not any("unknown field" in warning for warning in dataset.warnings)


def test_both_scores_are_loaded_and_measured_ones_beat_estimates(tmp_path):
    files = {}
    for name, rows in {
        "blender": [{"chip": "A", "score": 100, "benchmarks": 5}],
        "blender_estimate": [{"chip": "A", "score": 1, "reason": "x"}],
        "gaming": [{"chip": "B", "score": 80, "device": "B"}],
        "gaming_estimate": [{"chip": "A", "score": 70, "reason": "like B"}],
    }.items():
        files[name] = tmp_path / f"{name}.txt"
        files[name].write_text(json.dumps(rows), encoding="utf-8")
    (tmp_path / "cpu_result.json").write_text(json.dumps([cpu()]), encoding="utf-8")
    scores = load_dataset(tmp_path, *files.values()).chip_scores
    assert (scores["A"]["blender_score"], scores["A"]["blender_score_estimated"]) == (100, False)
    assert (scores["A"]["gaming_score"], scores["A"]["gaming_score_estimated"]) == (70, True)
    assert scores["B"]["gaming_score"] == 80 and "blender_score" not in scores["B"]
