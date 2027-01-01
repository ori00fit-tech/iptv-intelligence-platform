"""A1 — multi-format Smart STB inventory: offline, masked, read-only, no storage.

These tests prove the parser never emits a raw MAC (in results, notes or error
messages), handles broken files without crashing, counts duplicates and
near-expiry, and that a request through the API stores nothing.
"""
import json
import logging
from datetime import datetime

import pytest

from app.parsers.inventory import (DEFAULT_NEAR_DAYS, detect_format, mask_mac,
                                    parse_inventory, parse_inventory_text)

NOW = datetime(2026, 12, 31)
MAC1 = "00:1A:79:AA:AA:01"
MAC2 = "00:1A:79:BB:BB:02"
RAW_HALVES = ("AA:AA:01", "BB:BB:02")            # the hidden device-unique halves


def _no_raw_mac(obj) -> bool:
    blob = json.dumps(obj)
    return all(h not in blob for h in RAW_HALVES)


TXT = f"""PORTAL : http://portal.test/c
IP : 45.10.10.10
MAC : {MAC1}
Expired on : January 20, 2027, 1:37 am

PORTAL : http://portal.test/c
MAC : {MAC2}
Expired on : November 20, 2020, 11:11 pm
"""

CSV = f"""mac,portal,ip,expiry
{MAC1},http://portal.test/c,45.10.10.10,2027-01-20
{MAC2},http://portal.test/c,45.10.10.10,2020-11-20
"""

JSON_DOC = json.dumps({"records": [
    {"stb_mac": MAC1, "portal": "http://portal.test/c", "ip": "45.10.10.10", "expires": "2027-01-20"},
    {"mac": MAC2, "url": "http://portal.test/c", "expiration": "2020-11-20"},
]})


@pytest.mark.parametrize("name,data,fmt", [("t.txt", TXT, "txt"), ("c.csv", CSV, "csv"),
                                           ("j.json", JSON_DOC, "json")])
def test_formats_agree_and_mask(name, data, fmt):
    assert detect_format(data, name) == fmt
    assert detect_format(data) == fmt                       # content sniffing alone
    inv = parse_inventory(data, now=NOW, filename=name)
    assert inv["format"] == fmt
    assert inv["total_records"] == 2
    assert inv["single_portal"] is True
    assert inv["active"] == 1 and inv["expired"] == 1       # 2027 vs 2020
    assert _no_raw_mac(inv)
    assert inv["records"][0]["mac_masked"] == "00:1A:**:**:**:01"


def test_near_expiry_and_duplicates():
    data = f"""mac,portal,expiry
{MAC1},http://p.test/c,2027-01-10
{MAC1},http://p.test/c,2027-01-10
{MAC2},http://p.test/c,2028-01-01
AA:BB:CC:DD:EE:FF,http://p.test/c,not-a-date
"""
    inv = parse_inventory(data, now=NOW)
    assert inv["total_records"] == 4
    assert inv["near_expiry"] == 2 and inv["near_expiry_days"] == DEFAULT_NEAR_DAYS   # the two Jan-10 rows
    assert inv["duplicate_macs"] == 1                       # MAC1 appears twice
    assert inv["duplicate_records"] == 1                    # same (portal, MAC1) twice
    assert inv["expiry_unknown"] == 1                       # "not-a-date"
    assert _no_raw_mac(inv)


@pytest.mark.parametrize("data,name", [
    ("{ this is not valid json ]", "x.json"),
    ('{"records": "' + MAC1 + '"}', "x.json"),              # wrong shape, contains a raw MAC
    (MAC1 + "\x00\x01 broken", "x.csv"),
    ("", "x.txt"),
])
def test_broken_files_never_crash_or_leak(data, name):
    inv = parse_inventory(data, now=NOW, filename=name)
    assert isinstance(inv, dict) and "total_records" in inv
    assert _no_raw_mac(inv)                                 # not in records nor in any error note


def test_txt_dump_with_comma_is_not_mistaken_for_csv():
    # Real dumps start with "PORTAL : http://..." — a URL that may hold a comma.
    data = f"PORTAL : http://host/c?a=1,2\nMAC : {MAC1}\nExpired on : January 20, 2027\n"
    assert detect_format(data) == "txt"
    inv = parse_inventory(data, now=NOW)
    assert inv["format"] == "txt" and inv["total_records"] == 1     # not silently zero


def test_known_token_beside_a_url_is_not_csv():
    # "portal" is a known token and there is a comma, but the line holds a URL,
    # so it is a dump line, not a CSV header.
    data = f"portal,http://host/c?x=1,2\nMAC : {MAC1}\nExpired on : January 20, 2027\n"
    assert detect_format(data) == "txt"
    assert parse_inventory(data, now=NOW)["total_records"] == 1


def test_real_csv_header_is_still_detected():
    assert detect_format(f"mac,portal,ip,expiry\n{MAC1},http://p/c,1.2.3.4,2027-01-20") == "csv"
    assert detect_format(f'"mac","expiry"\n{MAC1},2027-01-20') == "csv"
    # A comma line whose tokens are not known field names is not CSV.
    assert detect_format(f"name,notes\nfoo,bar\n{MAC1}") == "txt"


def test_top_level_json_array_is_detected():
    data = json.dumps([{"mac": MAC1, "portal": "http://p.test/c", "expiry": "2027-01-20"},
                       {"mac": MAC2, "portal": "http://p.test/c", "expiry": "2020-11-20"}])
    assert data.lstrip()[0] == "["
    assert detect_format(data) == "json"                   # not mistaken for txt/csv
    inv = parse_inventory(data, now=NOW)
    assert inv["format"] == "json" and inv["total_records"] == 2


def test_invalid_mac_rows_are_skipped_not_fatal():
    data = f"""mac,portal,expiry
{MAC1},http://p.test/c,2027-06-01
not-a-real-mac,http://p.test/c,2027-06-01
"""
    inv = parse_inventory(data, now=NOW)
    assert inv["total_records"] == 1                       # the bad row dropped, not a crash
    assert inv["invalid_rows"] == 1
    assert "error" not in inv and _no_raw_mac(inv)


def test_csv_error_during_iteration_is_handled():
    # A field larger than csv's limit raises csv.Error (not ValueError) while
    # iterating rows; the broad guard must turn it into a safe summary.
    import csv as _csv
    data = "mac,portal\n" + "a" * (_csv.field_size_limit() + 1000) + ",http://p.test/c\n"
    inv = parse_inventory(data, now=NOW, filename="subs.csv")
    assert isinstance(inv, dict) and inv["total_records"] == 0
    assert inv.get("error") and _no_raw_mac(inv)


def test_error_note_has_no_file_content():
    inv = parse_inventory('[{"mac": "' + MAC1 + '", }]', now=NOW, filename="broken.json")
    assert inv.get("error") and _no_raw_mac(inv)


def test_txt_helper_still_works():
    inv = parse_inventory_text(TXT, now=NOW)
    assert inv["total_records"] == 2 and inv["format"] == "txt"


def test_pure_function_returns_same_result_twice():
    a = parse_inventory(JSON_DOC, now=NOW, filename="j.json")
    b = parse_inventory(JSON_DOC, now=NOW, filename="j.json")
    assert a == b                                           # no hidden state between calls


# ---- API: masked, read-only, and nothing is stored ------------------------

def test_api_inventory_stores_nothing(client, caplog):
    from app.main import cfg, db
    caplog.set_level(logging.DEBUG, logger="iptv_intelligence")

    before_sources = len(db.list_sources())
    before_runs = sum(r[0] for r in db.connection.execute("SELECT COUNT(*) FROM runs"))

    for fmt, body in (("csv", CSV), ("json", JSON_DOC), ("txt", TXT)):
        r = client.post("/api/inventory", data={"text": body})
        assert r.status_code == 200, r.text
        assert r.json()["total_records"] == 2
        for half in RAW_HALVES:
            assert half not in r.text                       # masked in the API response

    # No source or run was created by an inventory call.
    assert len(db.list_sources()) == before_sources
    after_runs = sum(r[0] for r in db.connection.execute("SELECT COUNT(*) FROM runs"))
    assert after_runs == before_runs

    # The raw MAC is in no file on disk and in no log line.
    folder = cfg.db_path.parent
    for f in folder.rglob("*"):
        if f.is_file():
            blob = f.read_bytes()
            for half in RAW_HALVES:
                assert half.encode() not in blob, f
    for half in RAW_HALVES:
        assert half not in caplog.text


def test_api_inventory_detects_uploaded_filename(client):
    r = client.post("/api/inventory", files={"file": ("subs.csv", CSV, "text/csv")})
    assert r.status_code == 200 and r.json()["format"] == "csv"
    assert r.json()["total_records"] == 2


def test_mask_mac_unchanged():
    assert mask_mac(MAC1) == "00:1A:**:**:**:01"
    assert mask_mac("bad") == "**:**:**:**:**:**"


# --- Smart Parser: country + timezone, records kept separate (synthetic data) ---

NOW_2027 = datetime(2027, 1, 1)

# Two separate records, line-oriented with emoji prefixes, as a real dump looks.
# MAC addresses are synthetic test values — never real subscription data.
SMART_SAMPLE = (
    "\U0001F30D Portal : http://france-server.example:8080/c/\n"
    "\U0001F4E1 IP : 203.0.113.10\n"
    "\U0001F511 MAC : 00:1A:79:AA:AA:01\n"
    "\U0001F1EB\U0001F1F7 Country : France\n"
    "\U0001F552 Timezone : Europe/Paris\n"
    "\u23F3 Expired on : June 11, 2027, 1:37 am\n"
    "\n"
    "\U0001F30D Portal : http://paris-server.example:8080/c/\n"
    "\U0001F4E1 IP : 203.0.113.20\n"
    "\U0001F511 MAC : 00:1A:79:BB:BB:02\n"
    "\U0001F1EB\U0001F1F7 Country : France\n"
    "\U0001F552 Timezone : Europe/Paris\n"
    "\u23F3 Expired on : November 20, 2026, 8:00 pm\n"
)


def test_smart_parser_two_separate_records():
    res = parse_inventory(SMART_SAMPLE, now=NOW_2027)
    assert res["total_records"] == 2
    assert res["distinct_portals"] == 2 and res["single_portal"] is False
    assert res["active"] == 1 and res["expired"] == 1          # 2027 future, 2026 expired
    assert _no_raw_mac(res)                                    # masking preserved


def test_smart_parser_extracts_country_and_timezone():
    res = parse_inventory(SMART_SAMPLE, now=NOW_2027)
    for r in res["records"]:
        assert r["country"] == "France"
        assert r["timezone"] == "Europe/Paris"
        assert r["portal"] and r["server_ip"]                 # portal + IP still extracted
    assert res["countries"] == ["France"]
    assert res["timezones"] == ["Europe/Paris"]


def test_smart_parser_duplicate_mac_detected():
    dup = SMART_SAMPLE.replace("00:1A:79:BB:BB:02", "00:1A:79:AA:AA:01")
    res = parse_inventory(dup, now=NOW_2027)
    assert res["total_records"] == 2 and res["duplicate_macs"] == 1


def test_smart_parser_country_timezone_from_json_and_csv():
    rows = [{"mac": "00:1A:79:AA:AA:01", "portal": "http://a.example",
             "country": "France", "timezone": "Europe/Paris", "expiry": "2027-06-11"}]
    res = parse_inventory(json.dumps(rows), now=NOW_2027)
    assert res["records"][0]["country"] == "France"
    assert res["records"][0]["timezone"] == "Europe/Paris"
    csv_text = ("mac,portal,country,tz,expiry\n"
                "00:1A:79:AA:AA:01,http://a.example,France,Europe/Paris,2027-06-11\n")
    res = parse_inventory(csv_text, now=NOW_2027)
    assert res["records"][0]["country"] == "France"
    assert res["records"][0]["timezone"] == "Europe/Paris"


def test_smart_parser_country_needs_its_label():
    """A country name inside a portal path is not mistaken for the record field."""
    sample = ("Portal : http://france.example/c/\nMAC : 00:1A:79:AA:AA:01\n")
    res = parse_inventory(sample, now=NOW_2027)
    assert res["records"][0]["country"] is None
