from app.services import omdb


class _FakeResponse:
    def __init__(self, payload):
        self._payload = payload

    def raise_for_status(self):
        return None

    def json(self):
        return self._payload


def _install(monkeypatch, payloads):
    """Stubs omdb's httpx.Client; payloads are returned in call order."""
    calls = []

    class FakeClient:
        def __init__(self, timeout=None):
            pass

        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

        def get(self, url, params):
            calls.append(params)
            return _FakeResponse(payloads[min(len(calls) - 1, len(payloads) - 1)])

    monkeypatch.setattr(omdb.httpx, "Client", FakeClient)
    return calls


SEARCH_OK = {
    "Response": "True",
    "Search": [{"imdbID": "tt0139239", "Title": "Go", "Year": "1999", "Poster": "N/A"}],
}
TOO_MANY = {"Response": "False", "Error": "Too many results."}
TITLE_OK = {"Response": "True", "Title": "Go", "Year": "1999", "imdbID": "tt0139239", "Poster": "N/A"}


def test_search_returns_list_results(monkeypatch):
    calls = _install(monkeypatch, [SEARCH_OK])

    results = omdb.search("the matrix 1999")

    params = calls[0]
    assert params["s"] == "the matrix"
    assert params["y"] == "1999"
    assert params["type"] == "movie"
    assert results == [
        {"imdb_id": "tt0139239", "title": "Go", "year": "1999", "poster_url": None}
    ]


def test_search_without_year_omits_y_param(monkeypatch):
    calls = _install(monkeypatch, [SEARCH_OK])

    omdb.search("the matrix")

    assert "y" not in calls[0]


def test_search_falls_back_to_exact_title_when_too_many_results(monkeypatch):
    calls = _install(monkeypatch, [TOO_MANY, TITLE_OK])

    results = omdb.search("go (1999)")

    assert calls[0]["s"] == "go" and calls[0]["y"] == "1999"
    assert calls[1]["t"] == "go" and calls[1]["y"] == "1999"
    assert results == [
        {"imdb_id": "tt0139239", "title": "Go", "year": "1999", "poster_url": None}
    ]


def test_search_returns_empty_when_both_lookups_fail(monkeypatch):
    _install(monkeypatch, [TOO_MANY, {"Response": "False", "Error": "Movie not found!"}])

    assert omdb.search("zzqq no such movie") == []
