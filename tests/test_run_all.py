"""ygg.run_all with an empty data dir. No network: urlopen is replaced by a guard that fails the test."""

import ssl
import sys
import urllib.error
import urllib.request

import pytest

from ygg import build, events, fetch, run_all
from ygg.store import Graph

SECRET = "SUPER-SECRET-KEY-VALUE-123"


def _no_network(*a, **k):
    raise AssertionError("network used in a test that must not touch the network")


@pytest.fixture
def env(tmp_path, monkeypatch):
    data = tmp_path / "data"
    monkeypatch.setattr(build, "DATA", data)
    monkeypatch.setattr(fetch, "RAW", data / "raw")
    monkeypatch.setattr(build, "RAW", data / "raw")
    monkeypatch.setenv("YGG_DB", str(data / "bengaluru.db"))
    monkeypatch.setenv("CUDA_VISIBLE_DEVICES", "")  # restored at teardown; run_all sets it
    monkeypatch.delenv("DATAGOVIN_API_KEY", raising=False)
    monkeypatch.delenv("DATAGOVIN_API_KEY_B64", raising=False)
    monkeypatch.setattr(urllib.request, "urlopen", _no_network)
    return data


def _ssl_url_error():
    return urllib.error.URLError(ssl.SSLError("CERTIFICATE_VERIFY_FAILED"))


def test_empty_dir_blocks_fetch_and_skips_rest_with_reasons(env, monkeypatch, capsys):
    monkeypatch.setattr(fetch, "fetch", _no_network)  # --skip-fetch must not call it
    code = run_all.run(["--skip-fetch"])
    out = capsys.readouterr().out

    assert code == 1  # fetch is blocked: wards file needs a manual download
    assert "[gba_wards_2025]" in out and "missing" in out
    assert "needs manual download" in out
    assert "DATAGOVIN_API_KEY: not set" in out

    assert run_all.stage_build("bengaluru").status == "skipped"
    assert "not in data/raw" in run_all.stage_build("bengaluru").detail
    assert run_all.stage_events("bengaluru").detail == "no graph yet (build did not run)"
    assert run_all.stage_gnn("bengaluru", None).detail == "no graph yet (build did not run)"


def test_errors_are_classified_and_key_value_never_printed(env, monkeypatch, capsys):
    monkeypatch.setenv("DATAGOVIN_API_KEY", SECRET)
    calls = []

    def fake_fetch(ds):
        calls.append(ds.id)
        if ds.id == "gba_wards_2025":
            raise urllib.error.HTTPError("https://data.opencity.in/x", 403, "Forbidden", None, None)
        raise _ssl_url_error()

    monkeypatch.setattr(fetch, "fetch", fake_fetch)
    code = run_all.run([])
    out = capsys.readouterr().out

    assert code == 1
    assert "HTTP 403" in out
    assert "TLS error" in out
    assert "needs manual download" in out
    assert SECRET not in out
    assert "DATAGOVIN_API_KEY: set" in out


def test_missing_key_is_reported_without_calling_datagovin(env, monkeypatch, capsys):
    calls = []
    monkeypatch.setattr(fetch, "fetch", lambda ds: calls.append(ds.id) or [])
    run_all.run([])
    out = capsys.readouterr().out

    assert "cpcb_aqi" not in calls  # datagovin dataset is never attempted without the key
    assert "missing DATAGOVIN_API_KEY" in out


def test_status_counts_only_real_files(env):
    d = env / "raw" / "gba_wards_2025"
    d.mkdir(parents=True)
    (d / "source.source.json").write_text("{}")  # provenance only: still missing
    assert run_all.data_files("gba_wards_2025") == []
    (d / "wards.kml").write_text("<kml/>")
    assert [p.name for p in run_all.data_files("gba_wards_2025")] == ["wards.kml"]


def test_build_and_events_skip_with_reason_when_events_fail(env, monkeypatch):
    (env / "raw" / "gba_wards_2025").mkdir(parents=True)
    (env / "raw" / "gba_wards_2025" / "wards.kml").write_text("<kml/>")

    def fake_build(db, only=None):
        g = Graph(db)
        g.add_node("ward:1", "ward", "W1", None, {}, "gba_wards_2025")
        g.commit()
        g.close()
        return {"gba_wards_2025": "1 wards"}

    def gdelt_down(*a, **k):
        raise urllib.error.URLError("gdelt unreachable")

    monkeypatch.setattr(build, "build", fake_build)
    monkeypatch.setattr(events, "run", gdelt_down)

    assert run_all.stage_build("bengaluru").status == "done"
    ev = run_all.stage_events("bengaluru")
    assert ev.status == "skipped"
    assert "news collection failed" in ev.detail
    gnn = run_all.stage_gnn("bengaluru", None)
    assert gnn.status == "skipped" and "no event nodes" in gnn.detail


def test_build_failure_is_blocked(env, monkeypatch):
    (env / "raw" / "gba_wards_2025").mkdir(parents=True)
    (env / "raw" / "gba_wards_2025" / "wards.kml").write_text("<kml/>")

    def boom(db, only=None):
        raise RuntimeError("corrupt kml")

    monkeypatch.setattr(build, "build", boom)
    st = run_all.stage_build("bengaluru")
    assert st.status == "blocked" and "corrupt kml" in st.detail


def test_gnn_skipped_without_torch(env, monkeypatch):
    env.mkdir(parents=True, exist_ok=True)
    g = Graph(str(env / "bengaluru.db"))
    g.add_node("ward:1", "ward", "W1", None, {}, "gba_wards_2025")
    g.add_node("event:waterlogging:1:2025-12-05", "event", "x", None,
               {"date": "2025-12-05", "event_type": "waterlogging"}, "news_events")
    g.commit()
    g.close()
    monkeypatch.setitem(sys.modules, "torch", None)  # makes `import torch` raise ImportError
    monkeypatch.delitem(sys.modules, "ygg.gnn", raising=False)
    st = run_all.stage_gnn("bengaluru", None)
    assert st.status == "skipped" and "PyTorch not available" in st.detail


def test_default_cutoff_is_three_months_before_latest_event():
    assert run_all.default_cutoff("2025-12-05") == "2025-09"
    assert run_all.default_cutoff("2026-02-01") == "2025-11"
    assert run_all.default_cutoff("2026-01-31") == "2025-10"


def test_bad_cutoff_is_rejected(env, capsys):
    with pytest.raises(SystemExit):
        run_all.run(["--cutoff", "2025-13"])


def test_unknown_city_returns_2(env, capsys):
    assert run_all.run(["--city", "atlantis", "--skip-fetch"]) == 2


def test_b64_key_decoded(monkeypatch):
    import base64
    from ygg import fetch
    monkeypatch.delenv("DATAGOVIN_API_KEY", raising=False)
    monkeypatch.delenv("DATAGOVIN_API_KEY_B64", raising=False)
    monkeypatch.setenv("DATAGOVIN_API_KEY_B64", base64.b64encode(b"dummy-key").decode())
    assert fetch.get_datagovin_key() == "dummy-key"
