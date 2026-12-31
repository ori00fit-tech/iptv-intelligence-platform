"""Classification enrichment and transparency (A4.3). The primary keyword and
group-title behavior must not change; extra keywords only shrink International."""
import pytest

from app.categorize import classify, explain
from app.models import Channel


def ch(name, group=None, country=None, language=None):
    return Channel(name=name, url="http://x/1", group_title=group,
                   country=country, language=language)


# ---------- non-regression: existing behavior is unchanged ----------

@pytest.mark.parametrize("name,group,expected", [
    ("beIN Sports 1", None, "Football"),          # primary keyword wins
    ("ESPN HD", None, "Sports"),
    ("MBC Max", None, "Movies"),
    ("Al Jazeera", None, "News"),
    ("Anything", "Documentaries", "Documentaries"),   # group title kept
    ("Random VIP 4K", "Premium Pack", "Premium Pack"),  # group title, not reclassified
    ("Totally Unknown", None, "International"),         # no signal -> default
])
def test_primary_and_group_behavior_unchanged(name, group, expected):
    assert classify(ch(name, group)).category == expected


# ---------- enrichment: extra keywords only help the International bucket ----------

@pytest.mark.parametrize("name,expected", [
    ("SSC 1", "Sports"),
    ("OSN 2", "Movies"),                  # "osn" extra; no primary keyword in the name
    ("Boomerang", "Kids"),
    ("Dubai TV", "Entertainment"),
])
def test_extra_keywords_catch_what_would_be_international(name, expected):
    assert classify(ch(name)).category == expected       # had no group title


def test_extra_never_overrides_a_group_title():
    # "ssc" would be Sports by extra, but a real group title takes priority.
    assert classify(ch("SSC 1", group="My Bundle")).category == "My Bundle"


# ---------- transparency: explain() reports why, and changes nothing ----------

def test_explain_reports_keyword_match():
    c = ch("beIN Sports 1")
    e = explain(c)
    assert e["category"] == "Football" and e["confidence"] == "keyword"
    assert "bein sport" in e["reason"]
    assert c.category == "Uncategorized"      # explain did not mutate the channel


def test_explain_reports_group_and_extra_and_default():
    assert explain(ch("x", group="Kurdish TV"))["confidence"] == "group"
    assert explain(ch("Boomerang"))["confidence"] == "extra"
    d = explain(ch("Totally Unknown"))
    assert d["category"] == "International" and d["confidence"] == "default"


def test_explain_country_and_language():
    e = explain(ch("2M Maroc"))
    assert e["country"] == "MA" and e["language"] in ("Arabic", "Moroccan")
    assert e["country_reason"] is not None
    # explicit metadata is reported without a guessed reason
    e2 = explain(ch("Some Channel", country="FR"))
    assert e2["country"] == "FR" and e2["country_reason"] is None


def test_classify_keeps_explicit_country_and_language():
    c = classify(ch("2M Maroc", country="FR", language="French"))
    assert c.country == "FR" and c.language == "French"   # keyword guesses never overwrite these
