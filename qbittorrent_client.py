"""Comprobar si un album ya esta descargado en qBittorrent. Adaptado de
services/dieta_sonora/estadisticas/albums_log/qbittorrent_checker.py::search_qbittorrent.

QB_HOST=localhost en el .env apunta al host real desde un script no
contenedorizado -- dentro de un contenedor Docker hay que sobreescribirlo a
host.docker.internal (mismo patron que los bloques dieta-sonora/
dieta-sonora-stats en docker-compose.yml, con extra_hosts)."""
import os
import posixpath
from datetime import date, datetime, timezone

from qbittorrentapi import Client

from normalize import normalize

QB_HOST = os.environ.get("QB_HOST", "localhost")
QB_PORT = os.environ.get("QB_PORT", "8080")
QB_USER = os.environ.get("QB_USER", "admin")
QB_PASS = os.environ.get("QB_PASS", "adminadmin")


def get_torrents() -> list:
    qbt = Client(host=QB_HOST, port=QB_PORT, username=QB_USER, password=QB_PASS)
    qbt.auth_log_in()
    return qbt.torrents_info()


def search_qbittorrent(torrents: list, artist: str, album: str) -> date | None:
    """Busca el album en la lista de torrents y devuelve la fecha en que
    fue añadido a qBittorrent (added_on) mas antigua, o None si no esta."""
    artist_n = normalize(artist)
    album_n = normalize(album)
    best: date | None = None

    for t in torrents:
        t_name = normalize(t.name)
        if artist_n not in t_name or album_n not in t_name:
            continue
        try:
            added = datetime.fromtimestamp(t.added_on, tz=timezone.utc).date()
        except Exception:
            added = date.today()
        if best is None or added < best:
            best = added

    return best


# Carpeta de descargas tal como la ve qBittorrent: la misma que trasvase
# escanea como colección 2 (TRASVASE_COLLECTION_2_PATH), con otro nombre.
QB_DOWNLOADS_PATH = os.environ.get("QB_DOWNLOADS_PATH", "/downloads")


def _rel(path: str) -> str:
    return posixpath.relpath(posixpath.normpath(path), QB_DOWNLOADS_PATH)


def torrent_file_index() -> dict:
    """{"added": {carpeta: added_on}, "files": {carpeta: [fichero, ...]}}.

    Rutas relativas a QB_DOWNLOADS_PATH. "files" tiene cada fichero bajo
    todas sus carpetas antecesoras, para sacar en una consulta los de un
    disco aunque tenga subcarpetas CD1/CD2 o el torrent sea una
    discografía con un disco por carpeta. ~4 ms por torrent."""
    qbt = Client(host=QB_HOST, port=QB_PORT, username=QB_USER, password=QB_PASS)
    qbt.auth_log_in()
    added, files = {}, {}
    for t in qbt.torrents_info():
        root = _rel(t.content_path)
        if root.startswith(".."):
            continue  # fuera de la carpeta que escanea trasvase
        added[root] = min(added.get(root, t.added_on), t.added_on)
        for f in qbt.torrents_files(torrent_hash=t.hash):
            rel = _rel(posixpath.join(t.save_path, f.name))
            parent = posixpath.dirname(rel)
            files.setdefault(rel, []).append(rel)  # torrent de un solo fichero
            while parent:
                files.setdefault(parent, []).append(rel)
                parent = posixpath.dirname(parent)
    return {"added": added, "files": files}


def added_for(index: dict, rel_dir: str) -> int | None:
    """added_on del torrent que contiene rel_dir (o es rel_dir)."""
    path = rel_dir
    while path:
        if path in index["added"]:
            return index["added"][path]
        path = posixpath.dirname(path)
    return None
