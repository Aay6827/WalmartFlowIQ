from copilot_service import grounding as g


def test_identifiers_and_dates_are_not_counted_as_numbers():
    text = "ITEM-001 at DC-BLR with model hgbq-2026-11-27-n116550-815be51f-cqr on 2026-11-28 p10-p90"
    assert g.numbers_in(text) == []
    assert g.dates_in(text) >= {"2026-11-28"}


def test_numbers_are_extracted_with_decimals_and_separators():
    assert g.numbers_in("units 1,250 and 63.2 a day, 9 days") == ["1,250", "63.2", "9"]


def test_rounded_and_percent_values_are_grounded():
    src = {"a": 57.3, "conf": 0.9604, "big": 1250}
    assert g.ungrounded("about 57 units, 57.3 exactly, 96% sure, 1,250 total", src) == []


def test_fabricated_number_is_caught():
    assert g.ungrounded("stock is 999 units", {"available": 112}) == ["999"]


def test_rounding_must_match_the_digits_shown():
    assert g.ungrounded("about 58 units", {"v": 57.3}) == ["58"]


def test_fabricated_date_is_caught():
    assert g.ungrounded("arrives 2026-12-25", {"promise_date": "2026-11-30"}) == ["2026-12-25"]


def test_numbers_from_the_question_and_args_are_allowed():
    assert g.ungrounded("560001 and 10 units", "to 560001", {"quantity": 10}) == []


def test_numbers_inside_text_values_are_allowed():
    assert g.ungrounded("position 612 above 420", {"reason": "position 612 above 420"}) == []
