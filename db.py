import os
import sqlite3

DB_PATH = os.environ.get("DB_PATH", "/app/discos_pendientes.db")
MUSICA_LOCAL_DB = os.environ.get("MUSICA_LOCAL_DB", "/musica_local.sqlite")
LASTFM_DB = os.environ.get("LASTFM_DB", "/data/lastfm_stats.db")
TRASVASE_DB = os.environ.get("TRASVASE_DB", "/trasvase.db")

SCHEMA = """
CREATE TABLE IF NOT EXISTS tasks (
    uid            TEXT PRIMARY KEY,
    href           TEXT NOT NULL,
    artist         TEXT NOT NULL,
    album          TEXT NOT NULL,
    artist_norm    TEXT NOT NULL,
    album_norm     TEXT NOT NULL,
    status         TEXT NOT NULL,
    dtstart        TEXT,
    summary_raw    TEXT NOT NULL,
    synced_at      TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_tasks_status ON tasks(status);
CREATE INDEX IF NOT EXISTS idx_tasks_artist_norm ON tasks(artist_norm);

CREATE TABLE IF NOT EXISTS pending_status (
    uid               TEXT PRIMARY KEY REFERENCES tasks(uid),
    airsonic_found    INTEGER NOT NULL DEFAULT 0,
    airsonic_date     TEXT,
    qbittorrent_found INTEGER NOT NULL DEFAULT 0,
    qbittorrent_date  TEXT,
    downloaded        INTEGER NOT NULL DEFAULT 0,
    checked_at        TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_pending_status_downloaded ON pending_status(downloaded);

CREATE TABLE IF NOT EXISTS release_marks (
    uid                TEXT PRIMARY KEY,
    artist             TEXT NOT NULL,
    album              TEXT NOT NULL,
    downloaded         INTEGER NOT NULL DEFAULT 0,
    checked_at         TEXT NOT NULL,
    radicale_marked_at TEXT
);
CREATE INDEX IF NOT EXISTS idx_release_marks_marked ON release_marks(radicale_marked_at);

CREATE TABLE IF NOT EXISTS enrichment (
    artist_norm    TEXT NOT NULL,
    album_norm     TEXT NOT NULL,
    source         TEXT NOT NULL,
    lastfm_json    TEXT,
    wikipedia_json TEXT,
    mb_json        TEXT,
    cover_url      TEXT,
    genre          TEXT,
    label          TEXT,
    fetched_at     TEXT NOT NULL,
    PRIMARY KEY (artist_norm, album_norm)
);

-- Caché de "primera escucha" por álbum, cruzado contra los scrobbles de
-- Last.fm (lastfm_stats.db, ver listens.py/sync.sync_album_first_listens).
-- Recalculado por completo en cada sync (cruce local SQLite->SQLite, sin
-- red -- no hace falta staleness aquí, a diferencia de pending_status).
CREATE TABLE IF NOT EXISTS album_first_listen (
    artist_norm TEXT NOT NULL,
    album_norm  TEXT NOT NULL,
    first_ts    INTEGER,
    synced_at   TEXT NOT NULL,
    PRIMARY KEY (artist_norm, album_norm)
);

-- Primera escucha por ARTISTA (no por álbum concreto) -- fallback para
-- cuando album_first_listen.first_ts es NULL porque ningún scrobble
-- tiene el tag de álbum exacto (ver listens.compute_artist_first_listens
-- y CLAUDE.md -- falso negativo real y frecuente, ~42% de los álbumes
-- en producción, no un caso raro).
CREATE TABLE IF NOT EXISTS artist_first_listen (
    artist_norm TEXT PRIMARY KEY,
    first_ts    INTEGER,
    synced_at   TEXT NOT NULL
);

-- Biblioteca de Navidrome del usuario NAVIDROME_USER cruzada con los
-- scrobbles (pestañas Sin escuchas / Escuchados). Se reemplaza entera en
-- cada sync (ver sync.sync_library). match_kind NULL = no escuchado.
CREATE TABLE IF NOT EXISTS library_albums (
    id           TEXT PRIMARY KEY,
    artist       TEXT NOT NULL,
    album        TEXT NOT NULL,
    year         INTEGER,
    genre        TEXT,
    created      TEXT,
    song_count   INTEGER NOT NULL DEFAULT 0,
    tracks_heard INTEGER NOT NULL DEFAULT 0,
    match_kind   TEXT,
    first_ts     INTEGER,
    last_ts      INTEGER,
    plays        INTEGER NOT NULL DEFAULT 0,
    synced_at    TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_library_albums_match ON library_albums(match_kind);

-- Discos de la carpeta de qBittorrent (trasvase, colección 2) cruzados con
-- los scrobbles igual que library_albums; las pistas salen de los nombres
-- de fichero que da la API de qBittorrent (ver sync.sync_torrents).
CREATE TABLE IF NOT EXISTS torrent_albums (
    id           INTEGER PRIMARY KEY,  -- albums.id de trasvase
    artist       TEXT NOT NULL,
    album        TEXT NOT NULL,
    year         INTEGER,
    genre        TEXT,
    path         TEXT NOT NULL,
    added        TEXT,                 -- added_on del torrent, ISO UTC
    song_count   INTEGER NOT NULL DEFAULT 0,
    tracks_heard INTEGER NOT NULL DEFAULT 0,
    match_kind   TEXT,
    first_ts     INTEGER,
    last_ts      INTEGER,
    plays        INTEGER NOT NULL DEFAULT 0,
    synced_at    TEXT NOT NULL
);

-- Calendario «Para escuchar» (para_escuchar.py): memoria de lo sugerido, para
-- no repetir. estado: abierta | hecha (a mano) | escuchada (scrobbles) |
-- descartada (borrada o cancelada) | retirada (caducó) | mix (entró en Mix).
CREATE TABLE IF NOT EXISTS sugerencias (
    uid          TEXT PRIMARY KEY,
    artista_key  TEXT NOT NULL,
    album_key    TEXT NOT NULL,
    modo         TEXT NOT NULL,
    artista      TEXT NOT NULL,
    album        TEXT NOT NULL,
    cancion      TEXT,
    navidrome_id TEXT,
    song_count   INTEGER NOT NULL DEFAULT 0,
    creada       TEXT NOT NULL,
    estado       TEXT NOT NULL,
    cerrada      TEXT,
    programada   TEXT
);
-- Canciones parecidas (AudioMuse a través de Navidrome, ~5 s por consulta).
CREATE TABLE IF NOT EXISTS parecidas (
    song_id    TEXT PRIMARY KEY,
    datos      TEXT NOT NULL,
    fetched_at TEXT NOT NULL
);
"""


def init_db(path: str = DB_PATH) -> None:
    conn = sqlite3.connect(path)
    conn.executescript(SCHEMA)
    # Columna de una versión anterior de radicale_writer.py (marcado en
    # pending_status, ligado a la lista de pendientes) -- superada por la
    # tabla release_marks de arriba (marca sobre TODO el calendario de
    # lanzamientos, no solo lo que llegó a ser tarea VTODO). DROP COLUMN
    # falla en SQLite < 3.35 -- inofensivo dejarla huérfana en ese caso.
    try:
        conn.execute("ALTER TABLE pending_status DROP COLUMN radicale_marked_at")
    except sqlite3.OperationalError:
        pass
    try:  # sugerencias creada antes de poder programarlas
        conn.execute("ALTER TABLE sugerencias ADD COLUMN programada TEXT")
    except sqlite3.OperationalError:
        pass
    conn.commit()
    conn.close()


def get_conn() -> sqlite3.Connection:
    # DB_PATH explícito (no el default de init_db, fijado en tiempo de
    # definición) -- así un cambio de DB_PATH en caliente (tests) se
    # respeta también aquí.
    init_db(DB_PATH)
    conn = sqlite3.connect(DB_PATH)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    return conn


def get_musica_local_conn() -> sqlite3.Connection:
    # immutable=1 -- musica_local.sqlite se monta :ro en Docker; mode=ro
    # solo no basta en un bind-mount de solo lectura (mismo problema ya
    # encontrado y documentado en services/lastfm_explorer/db.py y
    # services/yt_playlists/db.py).
    conn = sqlite3.connect(f"file:{MUSICA_LOCAL_DB}?mode=ro&immutable=1", uri=True)
    conn.row_factory = sqlite3.Row
    return conn


def get_lastfm_conn() -> sqlite3.Connection:
    # Mismo volumen "lastfm_data" :ro que ya usa discos_olvidados/db.py --
    # immutable=1 por el mismo motivo de bind-mount de solo lectura.
    conn = sqlite3.connect(f"file:{LASTFM_DB}?mode=ro&immutable=1", uri=True)
    conn.row_factory = sqlite3.Row
    return conn


def get_trasvase_conn() -> sqlite3.Connection:
    # music.db de services/trasvase -- albums.collection=2 es la carpeta
    # de backup de qBittorrent/Lidarr, ya escaneada a diario por ese
    # servicio (ver staleness._load_qbittorrent_index).
    conn = sqlite3.connect(f"file:{TRASVASE_DB}?mode=ro&immutable=1", uri=True)
    conn.row_factory = sqlite3.Row
    return conn
