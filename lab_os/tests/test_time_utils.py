from utils.time_utils import parse_elapsed_sec, format_elapsed_str

def test_parse_elapsed_sec_formats():
    assert parse_elapsed_sec("1 m 30 s") == 90.0
    assert parse_elapsed_sec("45 s") == 45.0
    assert parse_elapsed_sec("2 m") == 120.0

def test_parse_elapsed_sec_plain_number():
    assert parse_elapsed_sec("90") == 90.0
    assert parse_elapsed_sec(90) == 90.0

def test_parse_elapsed_sec_empty_and_none():
    assert parse_elapsed_sec("") == 0.0
    assert parse_elapsed_sec(None) == 0.0

def test_format_elapsed_str_basic():
    assert format_elapsed_str(90) == "1 m 30 s"
    assert format_elapsed_str(60) == "1 m"
    assert format_elapsed_str(45) == "45 s"
    assert format_elapsed_str(0) == "0 s"

def test_format_elapsed_str_zero_with_integer_minute_interval():
    assert format_elapsed_str(0, interval=60) == "0 m"

def test_format_elapsed_str_negative_clamps_to_zero():
    assert format_elapsed_str(-10) == "0 s"
