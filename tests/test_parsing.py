from app.parsing import detect_decimal_comma, gstin_check_char, gstin_valid, parse_amount, parse_date, tax_id_kind


def test_amounts():
    assert parse_amount("1,23,456.50") == 123456.50
    assert parse_amount("$1,234.50") == 1234.50
    assert parse_amount("1.234,50", decimal_comma=True) == 1234.50
    assert parse_amount("(12.00)") == -12.0
    assert parse_amount("9%") is None
    assert parse_amount("PO-7781") is None


def test_decimal_comma_detection():
    assert detect_decimal_comma("Subtotal 1.234,56 €\nVAT 234,57 €")
    assert not detect_decimal_comma("Subtotal 1,234.56\nTax 22.10")


def test_dates():
    assert parse_date("03/11/2026") == ("2026-11-03", True)
    assert parse_date("03/11/2026", month_first=True) == ("2026-03-11", True)
    assert parse_date("25/11/2026") == ("2026-11-25", False)
    assert parse_date("5th Nov. 2026")[0] == "2026-11-05"
    assert parse_date("Nov 12, 2026")[0] == "2026-11-12"
    assert parse_date("20.11.26")[0] == "2026-11-20"
    assert parse_date("2026-11-07")[0] == "2026-11-07"
    assert parse_date("28 November 2026")[0] == "2026-11-28"
    assert parse_date("31/02/2026")[0] is None
    assert parse_date("no date here")[0] is None


def test_gstin():
    first = "36ABCDE1234F1Z"
    good = first + gstin_check_char(first)
    assert gstin_valid(good)
    bad = first + ("0" if good[-1] != "0" else "1")
    assert not gstin_valid(bad)
    assert tax_id_kind(good) == ("GSTIN", True)
    assert tax_id_kind("GB 123 4567 89") == ("VAT", True)
    assert tax_id_kind("DE123456789") == ("VAT", True)
    assert tax_id_kind("84-1234567") == ("EIN", True)
    assert tax_id_kind("hello")[0] == "unknown"
