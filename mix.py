"""¿Tiene el disco temas en la carpeta Mix? Mismo criterio que los iconos
de ya_lo_tengo (services/ya_lo_tengo/app.py: _mix + owned): temas de
library.db de mixxx_info agrupados por artista y álbum, cruzados con
norm() y coincidencia por subcadena. Copiado a propósito para que el
filtro diga lo mismo que el icono "M" de cada fila."""
import os
import re
import sqlite3
import unicodedata

MIXXX_DB = os.environ.get("MIXXX_DB", "/mixxx/library.db")


def norm(s):
    """Minúsculas, sin acentos ni puntuación, espacios simples."""
    s = unicodedata.normalize("NFD", s or "")
    s = "".join(c for c in s if unicodedata.category(c) != "Mn").lower()
    s = re.sub(r"[^\w]+", " ", s.replace("&", " and "))
    return re.sub(r"\s+", " ", s).strip()


def artist_match(a, b):
    return a == b or (len(a) >= 3 and len(b) >= 3 and (a in b or b in a))


def album_match(a, b):
    return a == b or (len(a) >= 4 and a in b) or (len(b) >= 4 and b in a)


def mtime():
    """Para invalidar cachés; None si no está montada."""
    try:
        return os.path.getmtime(MIXXX_DB)
    except OSError:
        return None


def load_index():
    """{artista: {álbum: nº de temas}} de Mix, o None si no hay library.db."""
    if not os.path.exists(MIXXX_DB):
        return None
    con = sqlite3.connect(f"file:{MIXXX_DB}?mode=ro&immutable=1", uri=True)
    try:
        index = {}
        for artist, album, n in con.execute(
                "SELECT artist, album, COUNT(*) FROM songs WHERE artist IS NOT NULL GROUP BY artist, album"):
            if album:
                albums = index.setdefault(norm(artist), {})
                albums[norm(album)] = albums.get(norm(album), 0) + n
        return index
    finally:
        con.close()


class MixCounter:
    """Cuenta temas en Mix por (artista, álbum), recordando qué artistas de
    Mix casan con cada artista para no recorrerlos todos en cada disco."""

    def __init__(self, index):
        self.index = index
        self._artists = {}

    def count(self, artist, album):
        na, nb = norm(artist), norm(album)
        if not na or not nb:
            return 0
        if na not in self._artists:
            self._artists[na] = [fa for fa in self.index if artist_match(na, fa)]
        return sum(n for fa in self._artists[na] for fb, n in self.index[fa].items() if album_match(nb, fb))
