"""Tests for Channel Intelligence stats and playlist comparison (offline)."""
from app.analysis.intelligence import channel_intelligence, compare_playlists


def _ch(name, **kw):
    base = {"name": name, "category": "Uncategorized", "country": None,
            "language": None, "tvg_id": None, "logo": None, "group_title": None, "id": None}
    base.update(kw)
    return base


def test_intelligence_totals_and_distribution():
    chans = [_ch("BBC One", category="News", logo="a.png", tvg_id="bbc1"),
             _ch("BBC Two", category="News", group_title="UK"),
             _ch("Sport HD", category="Sports")]
    out = channel_intelligence(chans)
    assert out["total"] == 3
    assert out["categories"]["News"] == 2 and out["categories"]["Sports"] == 1


def test_intelligence_duplicates():
    chans = [_ch("BBC One", id=1), _ch("bbc one", id=2), _ch("BBC  One", id=3),
             _ch("Sport", id=4)]
    out = channel_intelligence(chans)
    # "BBC One" normalizes to one name with 3 copies -> 2 duplicate (extra) channels.
    assert out["duplicate_groups"] == 1
    assert out["duplicate_channels"] == 2
    assert out["top_duplicates"][0]["count"] == 3


def test_intelligence_missing_logo_and_metadata():
    chans = [_ch("A", logo="a.png", tvg_id="a"),
             _ch("B"),                                   # no logo, no metadata
             _ch("C", group_title="Movies")]            # no logo, has metadata
    out = channel_intelligence(chans)
    assert out["without_logo"] == 2
    assert out["without_metadata"] == 1                 # only B


def test_compare_new_removed_changed():
    a = [_ch("BBC One", id=1, logo="old.png", category="News"),
         _ch("Gone", id=2)]
    b = [_ch("BBC One", id=10, logo="new.png", category="News"),
         _ch("Fresh", id=11)]
    out = compare_playlists(a, b)
    assert out["new"] == ["Fresh"]
    assert out["removed"] == ["Gone"]
    assert len(out["changed"]) == 1
    assert out["changed"][0]["changes"]["logo"] == {"from": "old.png", "to": "new.png"}


def test_compare_availability_changes():
    a = [_ch("BBC One", id=1), _ch("Sport", id=2)]
    b = [_ch("BBC One", id=1), _ch("Sport", id=2)]
    out = compare_playlists(a, b,
                            avail_a={1: "AVAILABLE", 2: "AVAILABLE"},
                            avail_b={1: "AVAILABLE", 2: "UNAVAILABLE"})
    assert out["availability_changes"] == [
        {"name": "Sport", "from": "AVAILABLE", "to": "UNAVAILABLE"}]


def test_compare_no_availability_maps_is_empty():
    a = [_ch("X", id=1)]
    out = compare_playlists(a, a)
    assert out["availability_changes"] == []


# --- endpoints ---

def _import(client, name, lines):
    text = "#EXTM3U\n" + "\n".join(lines) + "\n"
    r = client.post("/api/sources/import", data={"label": name, "playlist_text": text})
    assert r.status_code == 200, r.text
    return r.json()["source_id"]


def test_intelligence_endpoint(client):
    sid = _import(client, "S1", [
        '#EXTINF:-1 tvg-logo="a.png" group-title="News",BBC One', "http://h/1",
        '#EXTINF:-1,BBC One', "http://h/2",           # duplicate name
        '#EXTINF:-1,Bare', "http://h/3"])             # no logo/metadata
    d = client.get(f"/api/sources/{sid}/intelligence").json()
    assert d["total"] == 3 and d["duplicate_channels"] == 1
    assert d["without_logo"] == 2
    assert d["source"]["label"] == "S1" and d["source"]["imported_at"]


def test_compare_endpoint(client):
    a = _import(client, "A", ['#EXTINF:-1,Keep', "http://h/1", '#EXTINF:-1,Gone', "http://h/2"])
    b = _import(client, "B", ['#EXTINF:-1,Keep', "http://h/1", '#EXTINF:-1,New', "http://h/9"])
    d = client.post("/api/compare/playlists", json={"a": a, "b": b}).json()
    assert d["new"] == ["New"] and d["removed"] == ["Gone"]


def test_compare_endpoint_missing_source(client):
    a = _import(client, "A2", ['#EXTINF:-1,X', "http://h/1"])
    r = client.post("/api/compare/playlists", json={"a": a, "b": "nope"})
    assert r.status_code == 404
