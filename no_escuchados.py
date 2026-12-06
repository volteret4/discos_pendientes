"""Playlists mensuales de discos sin escuchar, por supergénero, y cuánto llevas de cada una.

Crear (Ofelia, día 1 de cada mes, el mes anterior):
    python3 no_escuchados.py [--mes AAAA-MM ...] [--dry-run]

Para cada mes, los discos de la pestaña Nunca escuchados (sin una sola pista con scrobble) que están en
Navidrome y cuya fecha de alta (la más antigua entre Navidrome y qBittorrent) cae en ese mes, repartidos por
supergénero en playlists «AAAA-MM Supergénero» dentro de la carpeta «No escuchados/AAAA-MM» (como las de
«Mensuales», que hace ~/Scripts/Musica/playlists/navidrome/listas_temp_mes.py en pepecono con todo lo
descargado). El supergénero sale del servicio generos, en este orden:
  1. el género guardado en la web de generos para la carpeta del disco;
  2. los géneros del disco (etiquetas) con la taxonomía de generos (nombres y alias);
  3. las propuestas de generos para esa carpeta (etiquetas, Last.fm, Discogs, MusicBrainz), por puntuación,
     como listas_temp_mes; hace falta para etiquetas genéricas como «Electronic»;
  4. «Otros».
Repetir un mes solo añade los discos que falten: nunca quita los ya escuchados, que es lo que mide el avance.

Avance (`GET /api/no-escuchados/avance`, lo usa el menú de música de la máquina de juegos):
    python3 no_escuchados.py --avance
meses de la carpeta, más reciente primero, y por playlist cuántos discos y canciones tienen ya algún scrobble
(lastfm_stats.db, sin llamar a ninguna API), y la posición de la primera canción sin escuchar (None si ya
está todo). Un disco cuenta como empezado con una sola canción escuchada.
"""
import argparse
import datetime as dt
import json
import os
import re
import sys
import threading
import time
from collections import Counter, defaultdict

import requests

import navidrome_client
from db import get_lastfm_conn
from listens import _artist_keys, listen_key, load_listen_index

FOLDER = os.environ.get("UNHEARD_PLAYLIST_FOLDER", "No escuchados")
GENEROS_URL = os.environ.get("GENEROS_URL", "http://host.docker.internal:8785").rstrip("/")
OTROS = "Otros"
MES = re.compile(r"^\d{4}-\d{2}$")
AVANCE_TTL = 600  # s: cargar el índice de scrobbles tarda; el menú no necesita el último minuto


def _clave(texto: str) -> str:
    return re.sub(r"[\W_]+", "", (texto or "").casefold())


def mapa_supergeneros(taxonomia: list[dict]) -> dict:
    """{clave de nombre o alias: supergénero} de /api/taxonomia de generos."""
    mapa = {}
    for sup in taxonomia:
        for g in [sup, *sup.get("subs", [])]:
            for nombre in [g["name"], *(g.get("aliases") or [])]:
                mapa.setdefault(_clave(nombre), sup["name"])
    return mapa


def supergenero(generos: list[str], mapa: dict) -> str:
    """El supergénero con más géneros del disco; empate: el del primer género. Si ninguno casa entero,
    se busca el nombre de un supergénero dentro del texto («Pop Rock» → Pop o Rock), como listas_temp_mes."""
    votos = Counter(mapa[_clave(g)] for g in generos if _clave(g) in mapa)
    if not votos:
        for g in generos:
            for sup in dict.fromkeys(mapa.values()):
                if re.search(rf"\b{re.escape(sup.casefold())}\b", g.casefold()):
                    votos[sup] += 1
    return votos.most_common(1)[0][0] if votos else OTROS


def discos_del_mes(mes: str, discos: list[dict]) -> list[dict]:
    """Los discos sin escuchar de Navidrome dados de alta ese mes, por fecha de alta."""
    del_mes = [d for d in discos if d.get("id") and (d.get("added") or "")[:7] == mes]
    return sorted(del_mes, key=lambda d: (d["added"], d["artist"].casefold(), d["album"].casefold()))


def clave_carpeta(ruta: str) -> str:
    """«Inicial/Artista/(Año) Disco (Sello)» de una ruta, sin distinguir mayúsculas. Cruza las carpetas de
    generos (/mnt/NFS/moode/moode/…) con las rutas reales del API de Navidrome (/music/…): el reproductor
    discos_pendientes tiene «Informar ruta real» activado en Navidrome (sin eso el API da una ruta inventada
    con las etiquetas, Artista/Disco/pista, que no casa con nada)."""
    return "/".join([p for p in ruta.casefold().split("/") if p][-3:])


class Generos:
    """Clasificación de un disco con el servicio generos (ver el docstring del módulo)."""

    def __init__(self, url: str = GENEROS_URL):
        self.url = url
        taxonomia = self._get("/api/taxonomia")
        self.mapa = mapa_supergeneros(taxonomia)
        self.padres = {}
        for sup in taxonomia:
            for g in [sup, *sup.get("subs", [])]:
                self.padres[g["id"]] = sup["name"]
        self.items = {}
        offset = 0
        while True:
            r = self._get(f"/api/items?kind=album&limit=500&offset={offset}")
            for it in r["items"]:
                self.items.setdefault(clave_carpeta(it["path"]), it)
            offset += 500
            if offset >= r["total"]:
                break

    def _get(self, ruta: str):
        return requests.get(self.url + ruta, timeout=120).json()

    def item(self, rutas_canciones: list[str]):
        """El item de generos de la carpeta del disco, o de la de encima («Disc 1», «CD 2»…)."""
        for ruta in rutas_canciones:
            carpeta = ruta.rsplit("/", 1)[0]
            for c in (carpeta, carpeta.rsplit("/", 1)[0]):
                if clave_carpeta(c) in self.items:
                    return self.items[clave_carpeta(c)]
        return None

    def supergenero(self, disco: dict, rutas_canciones: list[str]) -> tuple[str, str]:
        """(supergénero, de dónde sale)."""
        it = self.item(rutas_canciones)
        if it and it.get("genres"):
            g = it["genres"][0]
            return self.padres.get(g["id"], g["name"]), "generos"
        sup = supergenero(disco.get("genres") or [], self.mapa)
        if sup != OTROS:
            return sup, "etiquetas"
        if it:
            puntos = defaultdict(float)
            for p in self._get(f"/api/item/{it['id']}").get("proposals", []):
                g = p.get("genre")
                if g:
                    puntos[self.padres.get(g.get("id")) or g.get("name") or OTROS] += p.get("score", 0) * len(p.get("sources", [])) + 0.01
            if puntos:
                return max(puntos.items(), key=lambda kv: kv[1])[0], "propuestas"
        return OTROS, "-"


def _canciones(album_id: str) -> list[dict]:
    return navidrome_client._call("getAlbum", id=album_id).get("album", {}).get("song", [])


def listas_del_mes(mes: str, discos: list[dict], clasificar, canciones=_canciones) -> dict:
    """{nombre de playlist: [(disco, ids de canciones)]}; clasificar(disco, rutas) → (supergénero, origen)."""
    listas = defaultdict(list)
    for d in discos_del_mes(mes, discos):
        try:
            songs = canciones(d["id"])
        except navidrome_client.NavidromeError as e:  # borrado de Navidrome desde el último sync
            print(f"  [sin leer] {d['artist']} - {d['album']}: {e}")
            continue
        sup, origen = clasificar(d, [s.get("path") or "" for s in songs])
        listas[f"{mes} {sup}"].append((d, [s["id"] for s in songs]))
        print(f"  {sup:<12} {origen:<10} {d['artist']} - {d['album']}")
    return dict(listas)


def crear_mes(mes: str, dry_run: bool = False) -> dict:
    import server  # aquí: server carga Flask y la caché de Nunca escuchados

    listas = listas_del_mes(mes, server._unheard_albums(), Generos().supergenero)
    resumen = {"mes": mes, "creadas": 0, "ampliadas": 0, "iguales": 0, "discos": 0}
    if not listas:
        print(f"{mes}: ningún disco sin escuchar dado de alta ese mes")
        return resumen
    for nombre, discos in sorted(listas.items()):
        print(f"{nombre}: {len(discos)} discos")
        resumen["discos"] += len(discos)
    if dry_run:
        return resumen

    carpeta = navidrome_client.playlist_folder_id(f"{FOLDER}/{mes}")
    existentes = {p["name"]: p for p in navidrome_client.editable_playlists() if p["folder_id"] == carpeta}
    for nombre, discos in sorted(listas.items()):
        ids = list(dict.fromkeys(s for _, canciones in discos for s in canciones))
        if nombre in existentes:
            ya = set(navidrome_client.playlist_info(existentes[nombre]["id"])["song_ids"])
            nuevas = [s for s in ids if s not in ya]
            if nuevas:
                navidrome_client.add_to_playlist(existentes[nombre]["id"], nuevas)
                resumen["ampliadas"] += 1
                print(f"  [ampliada] {nombre}: +{len(nuevas)} canciones")
            else:
                resumen["iguales"] += 1
        elif ids:
            pid = navidrome_client.create_playlist(nombre, ids)
            navidrome_client.move_playlist_to_folder(pid, carpeta)
            resumen["creadas"] += 1
            print(f"  [creada] {nombre}: {len(ids)} canciones")
    return resumen


# ── Avance ────────────────────────────────────────────────────────────────

def avance_playlist(canciones: list[dict], indice: dict) -> dict:
    """Discos y canciones de la playlist con algún scrobble (igualdad tras listen_key, como Nunca escuchados)."""
    discos = {}
    escuchadas = 0
    primera = None  # posición de la primera canción sin escuchar: el menú empieza por ahí
    for n, s in enumerate(canciones):
        artistas = _artist_keys(s)
        oida = any((a, listen_key(s.get("title"))) in indice["tracks"] for a in artistas)
        oida = oida or any((a, listen_key(s.get("album"))) in indice["albums"] for a in artistas)
        escuchadas += oida
        if not oida and primera is None:
            primera = n
        clave = s.get("albumId") or (s.get("album"), s.get("artist"))
        discos[clave] = discos.get(clave, False) or oida
    return {"discos": len(discos), "discos_escuchados": sum(discos.values()),
            "canciones": len(canciones), "canciones_escuchadas": escuchadas,
            "duracion": sum(s.get("duration") or 0 for s in canciones),
            "primera_sin_escuchar": primera}


def _calcular_avance() -> dict:
    carpetas = navidrome_client._call("getPlaylistFolders").get("playlistFolders", {}).get("folder", [])
    raiz = next((f["id"] for f in carpetas if f["name"] == FOLDER and not f.get("parentId")), None)
    meses = {f["id"]: f["name"] for f in carpetas if raiz and f.get("parentId") == raiz and MES.match(f["name"])}
    por_mes = defaultdict(list)
    if meses:
        conn = get_lastfm_conn()
        try:
            indice = load_listen_index(conn)
        finally:
            conn.close()
        for p in navidrome_client.editable_playlists():
            if p["folder_id"] in meses:
                pl = navidrome_client._call("getPlaylist", id=p["id"]).get("playlist", {})
                por_mes[meses[p["folder_id"]]].append(
                    {"id": p["id"], "nombre": p["name"], **avance_playlist(pl.get("entry", []), indice)})
    return {"carpeta": FOLDER, "calculado": dt.datetime.now(dt.timezone.utc).isoformat(timespec="seconds"),
            "meses": [{"mes": m, "playlists": sorted(por_mes[m], key=lambda p: p["nombre"].casefold())}
                      for m in sorted(por_mes, reverse=True)]}


_avance = {"t": 0.0, "datos": None}
_avance_lock = threading.Lock()


def avance(refrescar: bool = False) -> dict:
    with _avance_lock:
        if refrescar or _avance["datos"] is None or time.time() - _avance["t"] > AVANCE_TTL:
            _avance.update(datos=_calcular_avance(), t=time.time())
        return _avance["datos"]


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--mes", action="append", help="AAAA-MM (se puede repetir); sin él, el mes anterior")
    ap.add_argument("--dry-run", action="store_true", help="enseña las listas sin tocar Navidrome")
    ap.add_argument("--avance", action="store_true", help="imprime el avance en JSON y sale")
    a = ap.parse_args()
    if a.avance:
        print(json.dumps(avance(), ensure_ascii=False, indent=1))
        return 0
    meses = a.mes or [(dt.date.today().replace(day=1) - dt.timedelta(days=1)).strftime("%Y-%m")]
    for mes in meses:
        if not MES.match(mes):
            sys.exit(f"Mes no válido: {mes} (AAAA-MM)")
        print(crear_mes(mes, a.dry_run))
    return 0


if __name__ == "__main__":
    sys.exit(main())
