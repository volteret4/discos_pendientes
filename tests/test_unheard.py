"""Pestaña Nunca escuchados: discos de Navidrome y de qBittorrent sin una
sola pista con scrobble."""
import sqlite3
from types import SimpleNamespace

import pytest

import listens
import mix
import navidrome_client
import qbittorrent_client
import server
import sync


@pytest.mark.parametrize("filename, titles, artist", [
    ("Disco/01 - Canción.flac", ["Canción"], None),
    ("Disco/CD2/1-03. Otra cosa.mp3", ["Otra cosa"], None),
    ("Disco/A1 Cara A.flac", ["Cara A"], None),
    ("Disco/07_1979.flac", ["1979"], None),
    ("Disco/1979.flac", ["1979"], None),
    ("VA/05 - Artista - Tema.flac", ["Artista - Tema", "Tema"], "Artista"),
])
def test_titles_from_filename(filename, titles, artist):
    assert listens.titles_from_filename(filename) == (titles, artist)


def test_torrent_album_songs_skips_non_audio():
    songs = listens.torrent_album_songs({"name": "D", "artist": "A"}, ["D/01 x.flac", "D/cover.jpg", "D/log.LOG"])
    assert [s["title"] for s in songs] == ["x"]


class _FakeQbt:
    def __init__(self, *a, **k):
        pass

    def auth_log_in(self):
        pass

    def torrents_info(self):
        return [
            SimpleNamespace(hash="h1", content_path="/downloads/Nuevo [FLAC]", save_path="/downloads", added_on=2000),
            SimpleNamespace(hash="h2", content_path="/downloads/Discografía", save_path="/downloads", added_on=1000),
            SimpleNamespace(hash="h3", content_path="/otra/cosa", save_path="/otra", added_on=1),
        ]

    def torrents_files(self, torrent_hash):
        files = {
            "h1": ["Nuevo [FLAC]/01 - Primera.flac", "Nuevo [FLAC]/02 - Segunda.flac", "Nuevo [FLAC]/cover.jpg"],
            "h2": ["Discografía/Oído/01 - y.flac", "Discografía/Pistas/01 - x.flac", "Discografía/Pistas/02 - nueva.flac"],
            "h3": ["cosa/a.flac"],
        }[torrent_hash]
        return [SimpleNamespace(name=f) for f in files]


def test_torrent_file_index(monkeypatch):
    monkeypatch.setattr(qbittorrent_client, "Client", _FakeQbt)
    index = qbittorrent_client.torrent_file_index()
    assert index["added"] == {"Nuevo [FLAC]": 2000, "Discografía": 1000}
    assert len(index["files"]["Nuevo [FLAC]"]) == 3
    assert index["files"]["Discografía/Pistas"] == ["Discografía/Pistas/01 - x.flac", "Discografía/Pistas/02 - nueva.flac"]
    assert qbittorrent_client.added_for(index, "Discografía/Pistas") == 1000
    assert qbittorrent_client.added_for(index, "No está") is None


@pytest.fixture
def unheard_db(patched_db, monkeypatch, tmp_path):
    """Scrobbles: 'Oído - Viejo' (pista x) y 'Oído - Reciente' (pista y).

    Navidrome: a1 Viejo (oído), a3 Virgen (nunca), a4 Compartido (nunca,
    también en qBittorrent), a5 Suelta (una pista suelta oída).
    qBittorrent: Nuevo (nunca), Compartido, Oído (tag de álbum oído) y
    Pistas (sin tag, pero su pista "x" de Oído sí suena)."""
    path = tmp_path / "lastfm_unheard.db"
    conn = sqlite3.connect(path)
    conn.executescript(
        """
        CREATE TABLE artists (artist_id INTEGER PRIMARY KEY, name TEXT);
        CREATE TABLE albums (album_id INTEGER PRIMARY KEY, artist_id INTEGER, name TEXT);
        CREATE TABLE scrobbles (artist_id INTEGER, album_id INTEGER, track TEXT, ts INTEGER);
        INSERT INTO artists VALUES (1, 'Oído');
        INSERT INTO albums VALUES (10, 1, 'Viejo');
        INSERT INTO albums VALUES (11, 1, 'Reciente');
        INSERT INTO scrobbles VALUES (1, 10, 'x', 1000);
        INSERT INTO scrobbles VALUES (1, 11, 'y', 2000);
        """
    )
    conn.commit()
    conn.close()

    def lastfm():
        c = sqlite3.connect(path)
        c.row_factory = sqlite3.Row
        return c

    tpath = tmp_path / "trasvase_unheard.db"
    conn = sqlite3.connect(tpath)
    conn.executescript(
        """
        CREATE TABLE artists (id INTEGER PRIMARY KEY, name TEXT);
        CREATE TABLE albums (id INTEGER PRIMARY KEY, artist_id INTEGER, title TEXT, year INTEGER, genre TEXT,
                             path TEXT, collection INTEGER);
        INSERT INTO artists VALUES (1, 'Nadie'), (2, 'Oído');
        INSERT INTO albums VALUES (100, 1, 'Nuevo', 2024, NULL, '/mnt/music/coleccion2/Nuevo [FLAC]', 2);
        INSERT INTO albums VALUES (101, 1, 'Compartido', NULL, NULL, '/mnt/music/coleccion2/Compartido', 2);
        INSERT INTO albums VALUES (102, 2, 'Reciente', NULL, NULL, '/mnt/music/coleccion2/Discografía/Oído', 2);
        INSERT INTO albums VALUES (103, 2, 'Pistas', NULL, NULL, '/mnt/music/coleccion2/Discografía/Pistas', 2);
        INSERT INTO albums VALUES (200, 1, 'Colección 1', NULL, NULL, '/mnt/music/coleccion1/x', 1);
        """
    )
    conn.commit()
    conn.close()

    def trasvase():
        c = sqlite3.connect(tpath)
        c.row_factory = sqlite3.Row
        return c

    monkeypatch.setattr(sync, "get_lastfm_conn", lastfm)
    monkeypatch.setattr(sync, "get_trasvase_conn", trasvase)
    monkeypatch.setattr(qbittorrent_client, "Client", _FakeQbt)
    monkeypatch.setattr(navidrome_client, "fetch_albums", lambda: [
        {"id": "a1", "name": "Viejo", "artist": "Oído", "year": 1990, "songCount": 1, "created": "2020-01-01T00:00:00Z"},
        {"id": "a3", "name": "Virgen", "artist": "Nadie", "year": 2001, "songCount": 1, "created": "2022-01-01T00:00:00Z"},
        {"id": "a4", "name": "Compartido", "artist": "Nadie", "year": 2010, "songCount": 1, "created": "2023-01-01T00:00:00Z"},
        {"id": "a5", "name": "Suelta", "artist": "Oído", "songCount": 3, "created": "2024-06-01T00:00:00Z"},
    ])
    monkeypatch.setattr(navidrome_client, "fetch_songs", lambda: [
        {"id": "s1", "albumId": "a5", "title": "y", "album": "Suelta", "artist": "Oído"},
        {"id": "s2", "albumId": "a5", "title": "z1", "album": "Suelta", "artist": "Oído"},
        {"id": "s3", "albumId": "a5", "title": "z2", "album": "Suelta", "artist": "Oído"},
    ])
    mpath = tmp_path / "mixxx_library.db"
    conn = sqlite3.connect(mpath)
    conn.executescript(
        """
        CREATE TABLE songs (id INTEGER PRIMARY KEY, title TEXT, artist TEXT, album TEXT);
        INSERT INTO songs VALUES (1, 't1', 'Nadie', 'Nuevo (Deluxe)'), (2, 't2', 'Nadie', 'Nuevo (Deluxe)');
        INSERT INTO songs VALUES (3, 't3', 'Otro', 'Virgen');
        """
    )
    conn.commit()
    conn.close()
    monkeypatch.setattr(mix, "MIXXX_DB", str(mpath))
    monkeypatch.setattr(server, "_unheard_cache", {"key": None, "items": None})
    sync.sync_library()
    sync.sync_torrents()
    return patched_db


def test_sync_torrents(unheard_db):
    conn = unheard_db.get_conn()
    rows = {r["album"]: dict(r) for r in conn.execute("SELECT * FROM torrent_albums")}
    conn.close()
    assert set(rows) == {"Nuevo", "Compartido", "Reciente", "Pistas"}  # sin la colección 1
    assert rows["Nuevo"]["added"] == "1970-01-01T00:33:20Z"
    assert rows["Nuevo"]["song_count"] == 2
    assert rows["Reciente"]["match_kind"] == "album"
    assert rows["Pistas"]["tracks_heard"] == 1
    assert rows["Compartido"]["added"] is None  # no está en qBittorrent


@pytest.fixture
def client(unheard_db):
    server.app.config["TESTING"] = True
    with server.app.test_client() as c:
        yield c


def _albums(client, **params):
    return [i["album"] for i in client.get("/api/unheard", query_string=params).get_json()["items"]]


def test_unheard_excludes_any_heard_track(client):
    # Suelta (1/3 pistas) sí sale en Sin escuchas, pero no aquí.
    assert sorted(_albums(client)) == ["Compartido", "Nuevo", "Virgen"]


def test_unheard_sources(client):
    assert sorted(_albums(client, source="navidrome")) == ["Compartido", "Virgen"]
    assert sorted(_albums(client, source="qbittorrent")) == ["Compartido", "Nuevo"]
    assert _albums(client, source="only_qbittorrent") == ["Nuevo"]
    assert _albums(client, source="only_navidrome") == ["Virgen"]
    item = client.get("/api/unheard", query_string={"album": "compartido"}).get_json()["items"][0]
    assert (item["id"], item["sources"], item["year"]) == ("a4", ["navidrome", "qbittorrent"], 2010)


def test_unheard_sort_by_date(client):
    assert _albums(client, sort="added", dir="desc") == ["Compartido", "Virgen", "Nuevo"]
    assert _albums(client, sort="added", dir="asc") == ["Nuevo", "Virgen", "Compartido"]
    assert _albums(client, sort="year", dir="asc") == ["Virgen", "Compartido", "Nuevo"]


def test_unheard_filters(client):
    assert _albums(client, year_from="2005") == ["Compartido", "Nuevo"]
    assert _albums(client, artist="zzz") == []
    assert _albums(client, sort="nope; DROP", dir="desc") == ["Compartido", "Virgen", "Nuevo"]


def test_failed_torrent_sync_keeps_previous_data(unheard_db, monkeypatch):
    monkeypatch.setattr(sync, "get_trasvase_conn", lambda: (_ for _ in ()).throw(sqlite3.OperationalError("sin montar")))
    sync._sync_torrents_safe()
    conn = unheard_db.get_conn()
    assert conn.execute("SELECT COUNT(*) FROM torrent_albums").fetchone()[0] == 4
    conn.close()


def test_unheard_mix_filter(client):
    # "Nuevo" casa con "Nuevo (Deluxe)" por subcadena, como el icono M;
    # "Virgen" está en Mix pero de otro artista.
    assert _albums(client, mix="yes") == ["Nuevo"]
    assert sorted(_albums(client, mix="no")) == ["Compartido", "Virgen"]
    assert _albums(client, mix="no", source="only_navidrome") == ["Virgen"]
    item = client.get("/api/unheard", query_string={"mix": "yes"}).get_json()["items"][0]
    assert item["mix"] == 2
    assert _albums(client, sort="mix", dir="desc")[0] == "Nuevo"


def test_unheard_without_mix_db(client, monkeypatch, tmp_path):
    monkeypatch.setattr(mix, "MIXXX_DB", str(tmp_path / "no_existe.db"))
    items = client.get("/api/unheard").get_json()["items"]
    assert {i["mix"] for i in items} == {None}
    assert _albums(client, mix="yes") == []


def test_mix_counter_matches_ya_lo_tengo_rules():
    counter = mix.MixCounter({"the beatles": {"abbey road remastered": 3}, "be": {"abbey road": 1}})
    assert counter.count("Beatles", "Abbey Road") == 3  # "be" no: menos de 3 letras
    assert counter.count("Beatles", "Help") == 0
