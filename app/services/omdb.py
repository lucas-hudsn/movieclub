import re

import httpx

from app.config import get_settings


def _parse_year(query: str) -> tuple[str, str | None]:
    m = re.match(r"^(.*?)\s*\(?(\d{4})\)?\s*$", query)
    if m:
        return m.group(1).strip(), m.group(2)
    return query, None


class OMDBError(Exception):
    pass


def _params(**extra) -> dict:
    settings = get_settings()
    if not settings.omdb_api_key:
        raise OMDBError("OMDB_API_KEY is not configured")
    return {"apikey": settings.omdb_api_key, **extra}


def _search_payload(client: httpx.Client, params: dict) -> dict:
    resp = client.get("https://www.omdbapi.com/", params=params)
    resp.raise_for_status()
    return resp.json()


def search(query: str) -> list[dict]:
    """Returns a list of {imdb_id, title, year, poster_url}."""
    title, year = _parse_year(query)
    year_param = {"y": year} if year else {}

    with httpx.Client(timeout=10) as client:
        data = _search_payload(client, _params(s=title, type="movie", **year_param))
        if data.get("Response") == "False":
            # short titles like "go" exceed OMDB's s= result ceiling ("Too
            # many results"), so retry as an exact-title lookup
            data = _search_payload(client, _params(t=title, type="movie", **year_param))

    if data.get("Response") == "False":
        return []

    # s= returns a list under "Search"; a t= hit is the movie object itself
    items = data.get("Search") or [data]
    return [
        {
            "imdb_id": item["imdbID"],
            "title": item.get("Title", ""),
            "year": item.get("Year", ""),
            "poster_url": None if item.get("Poster") == "N/A" else item.get("Poster"),
        }
        for item in items
    ]


def get_by_imdb_id(imdb_id: str) -> dict:
    """Returns {imdb_id, title, year, poster_url, plot} or raises OMDBError."""
    with httpx.Client(timeout=10) as client:
        resp = client.get("https://www.omdbapi.com/", params=_params(i=imdb_id))
        resp.raise_for_status()
        data = resp.json()

    if data.get("Response") == "False":
        raise OMDBError(data.get("Error", "Movie not found"))

    return {
        "imdb_id": data["imdbID"],
        "title": data.get("Title", ""),
        "year": data.get("Year", ""),
        "poster_url": None if data.get("Poster") == "N/A" else data.get("Poster"),
        "plot": None if data.get("Plot") == "N/A" else data.get("Plot"),
    }