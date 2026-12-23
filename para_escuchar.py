"""Calendario «Para escuchar»: unas pocas sugerencias de discos que ya están en casa, en varios modos a la vez.

    python3 para_escuchar.py             # revisa lo escuchado y rellena los huecos (Ofelia, cada hora)
    python3 para_escuchar.py --dry-run   # enseña qué sugeriría, sin escribir en Radicale ni en la DB

Modos (SUGGEST_PER_MODE sugerencias abiertas de cada uno):
  favorito  discos sin oír de los artistas con más escuchas y más temas en Mix
  sello     discos de los sellos favoritos; solo independientes
  hilo      lo parecido a lo escuchado estos días: mismo artista, artistas afines, géneros y sonido (AudioMuse)
  dieta     discos recientes sin oír de artistas favoritos, de estilos que casi no han sonado estos días
  raro      una canción que pega con lo de estos días pero viene de otro género, o un disco en el que un
            artista se sale de lo suyo hacia lo que estás escuchando

Nunca sale nada con temas en la carpeta Mix ni un disco oído dos o más veces. Detalle en CLAUDE.md.
"""
import argparse
import base64
import hashlib
import json
import math
import os
import random
import re
import sqlite3
import time
from collections import Counter, defaultdict
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
from urllib.parse import urlsplit

import requests
from icalendar import Calendar, Todo

import mix
import navidrome_client
import radicale_client as rc
from db import get_conn, get_lastfm_conn, get_musica_local_conn, get_trasvase_conn
from listens import LISTENED_TRACK_RATIO, listen_key
from no_escuchados import GENEROS_URL, _clave, mapa_supergeneros

CALENDAR = os.environ.get("SUGGEST_CALENDAR", "para_escuchar")
CALENDAR_LABEL = os.environ.get("SUGGEST_CALENDAR_LABEL", "Para escuchar")
PER_MODE = int(os.environ.get("SUGGEST_PER_MODE", "5"))
ROTATE_DAYS = int(os.environ.get("SUGGEST_ROTATE_DAYS", "14"))      # sin tocar tanto tiempo: deja sitio a otra
COOLDOWN_DAYS = int(os.environ.get("SUGGEST_COOLDOWN_DAYS", "60"))  # una retirada no vuelve antes
KEEP_DONE_DAYS = 30        # las completadas se borran del calendario después (la DB las recuerda)
MAX_VUELTAS = 1.5          # escuchas / pistas: a partir de aquí el disco cuenta como oído dos veces
MOOD_DAYS, MOOD_MIN_SCROBBLES, MOOD_MAX_DAYS = 14, 60, 60
RECENT_YEARS = int(os.environ.get("SUGGEST_RECENT_YEARS", "1"))    # «dieta»: años hacia atrás además del actual
MAX_CUOTA = 0.2            # «dieta»: un estilo con más parte que esta de lo de estos días ya no es variar
SEEDS, SIMILAR_COUNT, SIMILAR_TTL_DAYS = 12, 60, 30

MODOS = {"favorito": ("❤️", "Artista favorito"), "sello": ("🏷️", "Sello favorito"),
         "hilo": ("🌊", "Sigue el hilo"), "dieta": ("🥗", "Dieta variada"), "raro": ("🎲", "Detallito raro"),
         "lista": ("📌", "De tu lista")}  # «lista» no se rellena sola: son los que eliges en la web (elegir.py)
ORDEN = ("raro", "dieta", "sello", "hilo", "favorito")  # primero los modos con menos candidatos

PROP = "X-PARA-ESCUCHAR"
_FMT = "%Y-%m-%dT%H:%M:%S"


def _lista_env(nombre: str) -> list[str]:
    return [x.strip() for x in os.environ.get(nombre, "").split(";") if x.strip()]


# ── Claves ──────────────────────────────────────────────────────────────

_EDICION = re.compile(
    r"\s*[\(\[\{].*$"
    r"|\s+-\s+(?:extended play|ep|single)$"
    r"|\s*[-:,]?\s*(?:\d+(?:th|st|nd|rd) anniversary|super deluxe|deluxe|expanded|remaster(?:ed)?)\b.*$", re.I)
_VARIOS = {"various artists", "various", "va", "varios artistas", "varios"}
_JUNTOS = re.compile(r"\s+(?:feat\.?|ft\.?|featuring|with|vs\.?|x|×|&|and|y)\s+|\s*[,;•/]\s*", re.I)


def clave_album(album: str) -> str:
    """Sin puntuación ni la coletilla de la edición: si ya oíste el disco, su «Deluxe» tampoco se sugiere."""
    return mix.norm(_EDICION.sub("", album or "")) or mix.norm(album) or listen_key(album)


def clave_tema(titulo: str) -> str:
    """Título sin «(Original Mix)», «[2011 Remaster]»… para cruzarlo con Mix."""
    return listen_key(re.sub(r"(?<=\S)\s*[\(\[].*$", "", titulo or ""))


def claves_artista(artista: str) -> list[str]:
    """El nombre entero y cada uno de los que lo forman («A & B», «A feat. B»)."""
    return list(dict.fromkeys(k for k in [listen_key(artista), *map(listen_key, _JUNTOS.split(artista or ""))] if k))


def _mejor(tabla: dict, artista: str, defecto=0):
    return max((tabla[k] for k in claves_artista(artista) if k in tabla), default=defecto)


# ── Sellos ──────────────────────────────────────────────────────────────

MULTIS = ("sony", "columbia", "epic", "rca", "arista", "jive", "cbs", "legacy", "ariola", "bmg", "warner", "wea",
          "atlantic", "elektra", "reprise", "parlophone", "rhino", "sire", "asylum", "nonesuch", "emi", "capitol",
          "virgin", "harvest", "universal", "umg", "ume", "umc", "island", "polydor", "mercury", "interscope",
          "geffen", "a and m", "def jam", "motown", "verve", "decca", "philips", "fontana", "vertigo", "mca",
          "deutsche grammophon", "republic", "blue note", "impulse", "hispavox", "london records", "dgc", "maverick",
          "american recordings", "astralwerks", "concord", "ministry of sound", "chrysalis")
_SIN_SELLO = re.compile(r"^(?:no label|not on label|self released|selfreleased|autoedicion|none|unknown|white label)")
_COLA_SELLO = re.compile(r"\s+(?:records?|recordings?|recs?|discos|label|ltd|limited|gmbh|inc|llc|co)$")


def clave_sello(sello: str) -> str:
    s = mix.norm(re.sub(r"\s+(?:distributed|distribuido) (?:by|por) .*$", "", sello or "", flags=re.I))
    if _SIN_SELLO.match(s):
        return ""
    while _COLA_SELLO.search(s):
        s = _COLA_SELLO.sub("", s)
    return s


def partir_sellos(texto: str) -> list[str]:
    return [s for s in re.split(r"\s*[;,/|]\s*", texto or "") if s.strip()]


class Sellos:
    """Sello de cada disco y cuánto gusta cada sello. Una multinacional (MULTIS, o un sello cuya matriz lo es)
    no puntúa nunca, salvo que esté escrita a mano en SUGGEST_LABELS."""

    def __init__(self, local, trasvase, vetados=()):
        self.de = {}
        self.favoritos = {clave_sello(s) for s in _lista_env("SUGGEST_LABELS")}
        self.vetados = {clave_sello(s) for s in _lista_env("SUGGEST_LABELS_NO")} | set(vetados)
        self.matriz = {}
        self.afinidad = {}
        # De más a menos fiable: etiqueta del disco propio, la de la carpeta de torrents y los catálogos de Discogs.
        for con, sql in (
            (local, "SELECT a.name, al.name, al.label FROM albums al JOIN artists a ON a.id = al.artist_id"),
            (trasvase, "SELECT a.name, al.title, al.label FROM albums al JOIN artists a ON a.id = al.artist_id"),
            (local, "SELECT c.artista, c.titulo, l.name FROM label_catalog c JOIN labels l ON l.id = c.label_id"),
        ):
            for artista, album, sello in _filas(con, sql):
                if artista and album and sello and sello.strip():
                    self.de.setdefault((listen_key(artista), clave_album(album)), sello.strip())
        for nombre, padre, discogs in _filas(local, "SELECT name, parent_label, discogs_parent FROM labels"):
            if padre or discogs:
                self.matriz.setdefault(clave_sello(nombre), clave_sello(padre or discogs))

    def es_multi(self, clave: str) -> bool:
        for _ in range(4):
            if any(clave == m or clave.startswith(m + " ") for m in MULTIS):
                return True
            siguiente = self.matriz.get(clave)
            if not siguiente or siguiente == clave:
                return False
            clave = siguiente
        return False

    def sirve(self, clave: str) -> bool:
        if not clave or clave in self.vetados:
            return False
        if clave in self.favoritos:
            return True
        return not self.es_multi(clave)

    def aprender(self, discos: list[dict], en_mix: dict) -> None:
        """Afinidad = temas en Mix (lo que más dice) + escuchas de los discos de ese sello."""
        escuchas = Counter()
        for d in discos:
            for s in partir_sellos(d["sello"]):
                escuchas[clave_sello(s)] += d["plays"]
        temas = Counter()
        for sello, n in en_mix.items():
            for s in partir_sellos(sello):
                temas[clave_sello(s)] += n
        for k in set(escuchas) | set(temas) | self.favoritos:
            if self.sirve(k) and (k in self.favoritos or temas[k] >= 3 or escuchas[k] >= 40):
                self.afinidad[k] = 1.5 * math.log1p(temas[k]) + math.log1p(escuchas[k]) + (4 if k in self.favoritos else 0)


def _filas(con, sql, params=()):
    """Filas de una consulta; vacío si a esa base le falta la tabla o la columna."""
    try:
        return [tuple(r) for r in con.execute(sql, params)] if con is not None else []
    except sqlite3.Error as e:
        print(f"  aviso: {e}")
        return []


# ── Datos: discos de casa, gustos y lo de estos días ────────────────────

_GENERICOS = {"electronic", "electronica", "rock", "pop", "alternative", "indie", "experimental", "dance",
              "instrumental", "other", "misc", "music", "unknown", "female vocalists", "male vocalists", "seen live"}


def partir_generos(*textos) -> set:
    out = set()
    for t in textos:
        out |= {g.strip().casefold() for g in re.split(r"[;,/|]", t or "") if g.strip()}
    return out


# Familias de los supergéneros de generos: «raro» es saltar de una a otra, no ir de house a techno.
_FAMILIAS = {
    "electrónica": ("ambient", "breakbeat", "dance", "electro", "electronic", "electronica", "experimental", "house",
                    "idm", "techno", "avant-garde", "downtempo", "dubstep", "drum and bass", "ebm", "trance", "industrial"),
    "rock y pop": ("rock", "pop", "metal", "punk", "folk", "indie", "shoegaze", "new wave", "post-punk", "country"),
    "soul, jazz y hip hop": ("soul", "funk", "disco", "jazz", "hip hop", "blues", "r&b", "rap", "gospel"),
    "músicas del mundo": ("world", "africa", "african", "latin", "flamenco", "reggae", "dub", "cumbia"),
}


def familias(generos, taxonomia: dict) -> set:
    """Familias de unos géneros: por su supergénero o, si no está en la taxonomía, por las palabras del nombre."""
    out = set()
    for g in generos:
        nombre = (taxonomia.get(_clave(g)) or g).casefold()
        for fam, claves in _FAMILIAS.items():
            if any(re.search(rf"(?<!\w){re.escape(c)}(?!\w)", nombre) for c in claves):
                out.add(fam)
    return out


# Más fino que las familias: para «dieta», pasar de techno a ambient ya es variar.
_ESTILOS = {
    "ambient": ("ambient", "drone", "new age", "neoclassical", "modern classical", "contemporary classical"),
    "experimental": ("experimental", "avant-garde", "noise", "musique concrete"),
    "techno": ("techno", "electro", "ebm", "industrial", "trance", "hardcore techno", "gabber"),
    "house": ("house", "disco", "dance", "balearic", "uk garage"),
    "breaks y bajos": ("breakbeat", "idm", "dubstep", "drum and bass", "drum n bass", "jungle", "bass", "footwork"),
    "downtempo": ("downtempo", "trip hop", "trip-hop", "chillout", "chillwave"),
    "rock": ("rock", "indie", "shoegaze", "grunge", "psychedelic"),
    "punk y new wave": ("punk", "post-punk", "new wave", "coldwave", "darkwave", "dark wave", "goth", "gothic"),
    "metal": ("metal", "doom", "sludge"),
    "pop": ("pop", "synthpop", "electropop"),
    "folk": ("folk", "country", "americana", "singer-songwriter"),
    "jazz": ("jazz", "bossa nova", "fusion"),
    "soul y funk": ("soul", "funk", "r&b", "rnb", "gospel", "blues"),
    "hip hop": ("hip hop", "hip-hop", "rap", "trap", "grime"),
    "músicas del mundo": ("world", "africa", "african", "afrobeat", "latin", "flamenco", "reggae", "dub", "cumbia", "salsa"),
}


def estilos(generos, taxonomia: dict) -> set:
    """Estilos de unos géneros. Manda el nombre del género; su supergénero solo si el nombre no dice nada."""
    def de(nombre):
        return {e for e, claves in _ESTILOS.items()
                if any(re.search(rf"(?<!\w){re.escape(c)}(?!\w)", nombre) for c in claves)}
    return set().union(*(de(g.casefold()) or de((taxonomia.get(_clave(g)) or "").casefold()) for g in generos))


def en_mix_por_sello() -> dict:
    if not os.path.exists(mix.MIXXX_DB):
        return {}
    con = sqlite3.connect(f"file:{mix.MIXXX_DB}?mode=ro&immutable=1", uri=True)
    try:
        return dict(_filas(con, "SELECT label, COUNT(*) FROM songs WHERE label != '' GROUP BY label"))
    finally:
        con.close()


def leer_tareas(con) -> dict:
    """{disco: STATUS} del calendario discos_pendientes, en directo; si Radicale falla, lo del último sync.
    COMPLETED gana cuando un disco tiene varias tareas."""
    try:
        filas = rc.fetch_pending_tasks()
    except (requests.RequestException, ValueError) as e:
        print(f"  aviso: tareas del último sync ({type(e).__name__})")
        filas = con.execute("SELECT artist, album, status FROM tasks").fetchall()
    out = {}
    for t in filas:
        k = (listen_key(t["artist"]), clave_album(t["album"]))
        if out.get(k) != "COMPLETED":
            out[k] = t["status"]
    return out


def cargar_discos(con, sellos, generos_disco: dict, generos_artista: dict, contador, estados: dict) -> list[dict]:
    """Todos los discos de casa (Navidrome y torrents) juntados por artista + álbum sin edición."""
    grupos = {}
    for origen, sql in (
        ("navidrome", "SELECT id, artist, album, year, genre, song_count, tracks_heard, plays, NULL AS path FROM library_albums"),
        ("qbittorrent", "SELECT id, artist, album, year, genre, song_count, tracks_heard, plays, path FROM torrent_albums"),
    ):
        for r in con.execute(sql):
            clave = (listen_key(r["artist"]), clave_album(r["album"]))
            d = grupos.setdefault(clave, {
                "clave": clave, "artista": r["artist"], "album": r["album"], "year": r["year"], "id": None,
                "path": None, "song_count": 0, "oidas": 0, "plays": 0, "vueltas": 0.0, "generos": set(), "mix": 0,
            })
            n = r["song_count"] or 0
            # La edición que más se ha oído manda: haberla oído dos veces descarta todas.
            d["vueltas"] = max(d["vueltas"], (r["plays"] or 0) / n if n else 0)
            d["plays"] = max(d["plays"], r["plays"] or 0)
            d["oidas"] = max(d["oidas"], r["tracks_heard"] or 0)
            d["generos"] |= partir_generos(r["genre"])
            d["year"] = d["year"] or r["year"]
            d["mix"] = max(d["mix"], contador.count(r["artist"], r["album"]))
            if origen == "navidrome" and d["id"] is None:
                d.update(id=r["id"], song_count=n, album=r["album"], artista=r["artist"])
            elif d["id"] is None:
                d["song_count"] = max(d["song_count"], n)
                d["path"] = d["path"] or r["path"]
    for clave, d in grupos.items():
        d["generos"] |= generos_disco.get(clave, set())
        d["generos_artista"] = set().union(*(generos_artista.get(k, set()) for k in claves_artista(d["artista"])))
        d["sello"] = sellos.de.get(clave, "")
        d["tarea"] = estados.get(clave)
        if d["tarea"] == "COMPLETED":  # marcado como oído en discos_pendientes, aunque no haya scrobbles
            d["vueltas"] = max(d["vueltas"], 1.0)
    return list(grupos.values())


def apto(d: dict) -> bool:
    return d["mix"] == 0 and d["vueltas"] < MAX_VUELTAS and d["song_count"] > 0


def peso(d: dict) -> float:
    """Cuánto queda por descubrir en el disco: sin oír > a medias > oído una vez."""
    w = 1.0 if d["vueltas"] == 0 else 0.6 if d["vueltas"] < 0.5 else 0.3
    if not d["id"]:
        w *= 0.6   # solo en qBittorrent: hay que ir a buscarlo
    if d["song_count"] < 4:
        w *= 0.6
    if d["tarea"] in ("NEEDS-ACTION", "IN-PROCESS"):
        w *= 1.25  # ya estaba en tu lista de pendientes
    return w


def lo_reciente(lastfm) -> list[dict]:
    """Escuchas de los últimos MOOD_DAYS días (más atrás si hay pocas), con más peso las más nuevas."""
    filas = _filas(lastfm, """SELECT ar.name, s.track, s.ts FROM scrobbles s JOIN artists ar ON ar.artist_id = s.artist_id
                              WHERE s.ts > ? ORDER BY s.ts DESC""", (time.time() - MOOD_MAX_DAYS * 86400,))
    if not filas:
        return []
    ultimo = filas[0][2]
    return [{"artista": a, "cancion": t, "ts": ts, "w": 0.5 ** ((ultimo - ts) / 86400 / 7)}
            for i, (a, t, ts) in enumerate(filas) if i < MOOD_MIN_SCROBBLES or ts > ultimo - MOOD_DAYS * 86400]


def semillas(recientes: list[dict]) -> list[dict]:
    """La canción más reciente de cada uno de los SEEDS artistas que más pesan estos días."""
    pesos, cancion = Counter(), {}
    for r in recientes:
        k = listen_key(r["artista"])
        pesos[k] += r["w"]
        cancion.setdefault(k, r)
    return [{**cancion[k], "peso": math.sqrt(w)} for k, w in pesos.most_common(SEEDS)]


def buscar_parecidas(con, semillas_: list[dict], guardar=True) -> list[dict]:
    """[{semilla, canciones}] con AudioMuse vía Navidrome (getSimilarSongs). Sin AudioMuse, Navidrome responde con
    lo que tenga (Last.fm) o nada, y el modo «hilo» sigue con artistas y géneros."""
    def cancion_de(s):
        hallado = navidrome_client._call("search3", query=f"{s['artista']} {s['cancion']}", songCount=10, albumCount=0,
                                         artistCount=0).get("searchResult3", {}).get("song", [])
        quiero = set(claves_artista(s["artista"]))
        return next((x for x in hallado if listen_key(x.get("title")) == listen_key(s["cancion"])
                     and quiero & set(claves_artista(x.get("artist")))), None)

    limite = (datetime.now(timezone.utc) - timedelta(days=SIMILAR_TTL_DAYS)).strftime(_FMT)
    cache = {r["song_id"]: json.loads(r["datos"])
             for r in con.execute("SELECT song_id, datos FROM parecidas WHERE fetched_at > ?", (limite,))}

    def una(s):
        try:
            song = cancion_de(s)
            if not song:
                return None
            nuevas = song["id"] not in cache
            lista = cache.get(song["id"]) if not nuevas else [
                {k: x.get(k) for k in ("id", "title", "artist", "album", "albumId")}
                for x in navidrome_client._call("getSimilarSongs", id=song["id"], count=SIMILAR_COUNT)
                .get("similarSongs", {}).get("song", [])]
            return {"semilla": s, "id": song["id"], "canciones": lista, "nuevas": nuevas}
        except navidrome_client.NavidromeError as e:
            print(f"  aviso: parecidas a {s['artista']} - {s['cancion']}: {e}")
            return None

    with ThreadPoolExecutor(max_workers=3) as pool:
        out = [r for r in pool.map(una, semillas_) if r]
    if guardar:
        ahora = datetime.now(timezone.utc).strftime(_FMT)
        con.executemany("INSERT OR REPLACE INTO parecidas VALUES (?,?,?)",
                        [(r["id"], json.dumps(r["canciones"]), ahora) for r in out if r["nuevas"] and r["canciones"]])
        con.commit()
    return out


def cargar_taxonomia() -> dict:
    """{género: supergénero} del servicio generos; {} si no responde (familias() mira entonces el nombre)."""
    try:
        return mapa_supergeneros(requests.get(f"{GENEROS_URL}/api/taxonomia", timeout=20).json())
    except (requests.RequestException, ValueError, KeyError, TypeError) as e:
        print(f"  aviso: sin taxonomía de generos ({type(e).__name__})")
        return {}


# ── Los modos: cada uno devuelve [{disco, nota, motivo, cancion?}] ───

def modo_favorito(discos, gusto_artista):
    out = []
    for d in discos:
        g = _mejor(gusto_artista, d["artista"], None)
        if g and listen_key(d["artista"]) not in _VARIOS:
            nota, escuchas, temas = g
            partes = [f"{n} {uno if n == 1 else varios}" for n, uno, varios in
                      ((escuchas, "escucha", "escuchas"), (temas, "tema en Mix", "temas en Mix")) if n]
            detalle = " y ".join(partes) or "en tu lista de favoritos"
            out.append({"disco": d, "nota": nota * peso(d), "motivo": f"{d['artista']} es de tus favoritos ({detalle})."})
    return out


_REEDICION = re.compile(r"\b(?:remaster\w*|anniversary|aniversario|reissue|reedici[oó]n)\b", re.I)


def modo_dieta(discos, gusto_artista, recientes, estilos_de, generos_de, este_anio):
    """Lo nuevo de los favoritos que equilibra lo de estos días: cuanto menos ha sonado su estilo, más nota."""
    total, cuota, sonando = 0, Counter(), set()
    for r in recientes:
        sonando |= set(claves_artista(r["artista"]))
        suyos = estilos_de(generos_de(r["artista"]))
        total += r["w"] if suyos else 0
        for e in suyos:
            cuota[e] += r["w"]
    cuota = Counter({e: w / total for e, w in cuota.items()})
    dominan = " y ".join(e for e, _ in cuota.most_common(2))
    nuevos = [d for d in discos if str(d["year"] or "")[:4].isdigit() and not _REEDICION.search(d["album"])
              and este_anio - RECENT_YEARS <= int(str(d["year"])[:4]) <= este_anio and d["vueltas"] < 0.5
              and not sonando & set(claves_artista(d["artista"]))]
    out = []
    for c in modo_favorito(nuevos, gusto_artista):
        d = c["disco"]
        suyos = estilos_de(d["generos"]) or estilos_de(d["generos_artista"])
        parte = max((cuota[e] for e in suyos), default=1)
        if parte > MAX_CUOTA:  # o no se sabe de qué estilo es
            continue
        grupo = min(suyos, key=lambda e: (cuota[e], e))
        variar = f" Para variar: {', '.join(sorted(suyos))}; estos días ha sonado sobre todo {dominan}." if dominan else ""
        out.append({**c, "grupo": grupo, "nota": c["nota"] * (1 - parte / MAX_CUOTA / 2),
                    "motivo": f"De {str(d['year'])[:4]}. {c['motivo']}{variar}"})
    return out


def modo_sello(discos, sellos):
    out = []
    for d in discos:
        ks = [(sellos.afinidad[clave_sello(s)], s) for s in partir_sellos(d["sello"]) if clave_sello(s) in sellos.afinidad]
        if ks:
            nota, sello = max(ks)
            out.append({"disco": d, "nota": nota * peso(d), "sello": clave_sello(sello),
                        "motivo": f"Sale en {sello}, uno de tus sellos."})
    return out


def _dia(ts) -> str:
    return datetime.fromtimestamp(ts).strftime("%d/%m")


def modo_hilo(discos, recientes, parecidas, afines, generos_de):
    """Suma de cuatro pistas entre 0 y 1; el motivo que se cuenta es la que más ha pesado."""
    if not recientes:
        return []
    artista, ultima = Counter(), {}
    for r in recientes:
        for k in claves_artista(r["artista"]):
            artista[k] += r["w"]
            ultima.setdefault(k, r)
    tope = max(artista.values())
    afin = {}
    for k, w in artista.items():
        for otro in afines.get(k, ()):
            if w > afin.get(otro, (0, ""))[0]:
                afin[otro] = (w, ultima[k]["artista"])
    suena, porque = Counter(), {}
    for p in parecidas:
        for i, c in enumerate(p["canciones"]):
            k = (listen_key(c["artist"]), clave_album(c["album"]))
            v = p["semilla"]["peso"] * (1 - i / SIMILAR_COUNT)
            suena[k] += v
            if v > porque.get(k, (0, None))[0]:
                porque[k] = (v, p["semilla"])
    tope_suena = max(suena.values(), default=1)
    perfil = Counter()
    for r in recientes:
        for g in generos_de(r["artista"]) - _GENERICOS:
            perfil[g] += r["w"]
    comunes = dict(perfil.most_common(12))
    out = []
    for d in discos:
        pistas = []
        w = _mejor(artista, d["artista"])
        if w:
            r = next(ultima[k] for k in claves_artista(d["artista"]) if artista.get(k) == w)
            pistas.append((math.sqrt(w / tope), f"Más de {r['artista']}, que escuchaste el {_dia(r['ts'])}."))
        w, de = max((afin[k] for k in claves_artista(d["artista"]) if k in afin), default=(0, ""))
        if w:
            pistas.append((0.7 * math.sqrt(w / tope), f"Artista afín a {de}, que has escuchado estos días."))
        if d["clave"] in suena:
            s = porque[d["clave"]][1]
            pistas.append((math.sqrt(suena[d["clave"]] / tope_suena),
                           f"Suena parecido a «{s['cancion']}» de {s['artista']}, que escuchaste el {_dia(s['ts'])}."))
        en_comun = [g for g in comunes if g in d["generos"]]
        if en_comun:
            pistas.append((0.3 * min(1, sum(comunes[g] for g in en_comun) / (max(comunes.values()) * 2)),
                           f"Sigue el {', '.join(en_comun[:2])} de estos días."))
        if pistas:
            out.append({"disco": d, "nota": sum(p[0] for p in pistas) * peso(d), "motivo": max(pistas)[1]})
    return out


def modo_raro(discos, recientes, parecidas, familias_de, generos_de, canciones_oidas, canciones_mix):
    """a) Canciones que AudioMuse ve cerca de lo de estos días pero cuyo disco y artista son de otra familia.
    b) Discos con un género de estos días que no es el del artista (el disco «techno» de un grupo de rock)."""
    por_clave = {d["clave"]: d for d in discos}
    mejores = {}

    def anotar(s):
        k = s["disco"]["clave"]
        if k not in mejores or s["nota"] > mejores[k]["nota"]:
            mejores[k] = s

    for p in parecidas:
        s = p["semilla"]
        de_semilla = generos_de(s["artista"])
        for i, c in enumerate(p["canciones"]):
            d = por_clave.get((listen_key(c["artist"]), clave_album(c["album"])))
            tk = (listen_key(c["artist"]), listen_key(c["title"]))
            if not d or not d["id"] or tk in canciones_oidas or (tk[0], clave_tema(c["title"])) in canciones_mix:
                continue
            suyos = d["generos"] | d["generos_artista"]
            de_aqui, de_alli = familias_de(de_semilla), familias_de(suyos)
            if not de_aqui or not de_alli or de_aqui & de_alli:
                continue
            con_familia = [g for g in sorted(suyos, key=lambda g: (g in _GENERICOS, g not in d["generos"], g))
                           if familias_de({g})]
            estilo = ", ".join(con_familia[:2])
            anotar({"disco": d, "cancion": c["title"], "grupo": listen_key(s["artista"]), "nota": s["peso"] * (1 - i / SIMILAR_COUNT) * peso(d),
                    "motivo": f"Suena cerca de «{s['cancion']}» de {s['artista']}, pero viene de otro sitio: {estilo}."})

    perfil = Counter()
    for r in recientes:
        for g in generos_de(r["artista"]) - _GENERICOS:
            perfil[g] += r["w"]
    tope = max(perfil.values(), default=1)
    de_estos_dias = [(g, w, familias_de({g})) for g, w in perfil.most_common(8)]
    for d in discos:
        propios = d["generos_artista"]
        if not propios or listen_key(d["artista"]) in _VARIOS:
            continue
        suyas = familias_de(propios)
        for g, w, fam in de_estos_dias:
            if g in d["generos"] and fam and suyas and not fam & suyas:
                habitual = ", ".join(sorted(propios - _GENERICOS)[:2]) or ", ".join(sorted(propios)[:2])
                anotar({"disco": d, "grupo": g, "nota": 1.2 * w / tope * peso(d),
                        "motivo": f"{d['artista']} suele ir por {habitual}, pero este disco tira a {g}, "
                                  "que es lo que escuchas estos días."})
                break
    return list(mejores.values())


# ── Elegir ──────────────────────────────────────────────────────────────

def elegir(candidatas: list[dict], n: int, artistas_usados: set, claves_vetadas: set, sellos_usados: set, rng,
           vale=lambda c: True) -> list[dict]:
    """Al azar entre las 40 mejores, con más papeletas cuanta más nota: variedad sin perder el criterio.
    Un artista no sale dos veces en todo el calendario, ni un sello dos veces en el modo de sellos, y en «raro»
    y «dieta» como mucho dos vienen de la misma escucha o estilo. vale(c) es la última comprobación, solo de las que salen."""
    libres = sorted((c for c in candidatas if c["disco"]["clave"] not in claves_vetadas and c["nota"] > 0),
                    key=lambda c: -c["nota"])
    vistas, grupos, elegidas = Counter(), Counter(), []
    bolsa = []
    for c in libres:  # como mucho 2 discos por artista o sello en la bolsa (10 por grupo), o uno solo la llenaría
        quien = c.get("sello") or c["disco"]["clave"][0]
        vistas[quien] += 1
        grupo = c.get("grupo")
        grupos[grupo] += 1
        if vistas[quien] <= 2 and (grupo is None or grupos[grupo] <= 10):
            bolsa.append(c)
        if len(bolsa) == 40:
            break
    grupos.clear()
    while bolsa and len(elegidas) < n:
        c = rng.choices(bolsa, weights=[x["nota"] ** 2 for x in bolsa])[0]
        bolsa.remove(c)
        artistas = set(claves_artista(c["disco"]["artista"])) - _VARIOS
        if artistas & artistas_usados or c.get("sello") in sellos_usados or (
                c.get("grupo") and grupos[c["grupo"]] >= 2) or not vale(c):
            continue
        grupos[c.get("grupo")] += 1
        elegidas.append(c)
        artistas_usados |= artistas
        claves_vetadas.add(c["disco"]["clave"])
        if c.get("sello"):
            sellos_usados.add(c["sello"])
    return elegidas


# ── Calendario ──────────────────────────────────────────────────────────

def _url(href: str | None = None) -> str:
    if href:  # absoluto desde la raíz del servidor (ver radicale_writer.mark_downloaded)
        o = urlsplit(rc.RADICALE_URL)
        return f"{o.scheme}://{o.netloc}{href}"
    return f"{rc.RADICALE_URL}{rc.RADICALE_BASE}/{CALENDAR}/"


def _dav(metodo, url, **kw):
    r = requests.request(metodo, url, auth=(rc.RADICALE_USER, rc.RADICALE_PW), timeout=60, **kw)
    if r.status_code != 404:
        r.raise_for_status()
    return r


def calendario_existe() -> bool:
    return _dav("PROPFIND", _url(), headers={"Depth": "0"}).status_code != 404


def crear_calendario() -> None:
    _dav("MKCALENDAR", _url(), headers={"Content-Type": "application/xml; charset=utf-8"}, data=(
        '<?xml version="1.0" encoding="UTF-8"?><C:mkcalendar xmlns:D="DAV:" xmlns:C="urn:ietf:params:xml:ns:caldav" '
        'xmlns:I="http://apple.com/ns/ical/"><D:set><D:prop>'
        f"<D:displayname>{CALENDAR_LABEL}</D:displayname><I:calendar-color>#8e44adff</I:calendar-color>"
        '<C:supported-calendar-component-set><C:comp name="VTODO"/></C:supported-calendar-component-set>'
        "</D:prop></D:set></C:mkcalendar>").encode())


# En base64: Radicale reescribe las propiedades X- escapando las comas e icalendar no las desescapa al leer.
def _codificar(datos: dict) -> str:
    return base64.urlsafe_b64encode(json.dumps(datos, ensure_ascii=False).encode()).decode()


def _descodificar(texto: str) -> dict:
    return json.loads(base64.urlsafe_b64decode(texto))


def leer_calendario() -> dict:
    """{uid: {href, etag, cal, todo, datos}} de las tareas creadas aquí; las que añadas tú a mano no se tocan."""
    out = {}
    for item in rc.fetch_calendar_items(CALENDAR):
        cal = Calendar.from_ical(item["ical_text"])
        for todo in cal.walk("VTODO"):
            if PROP in todo:
                out[str(todo["UID"])] = {"href": item["href"], "etag": item.get("etag"), "cal": cal, "todo": todo,
                                         "datos": _descodificar(str(todo[PROP]))}
    return out


def _poner(todo, nombre, valor):
    todo.pop(nombre, None)
    todo.add(nombre, valor)


def url_album(album_id: str | None) -> str | None:
    base = (os.environ.get("NAVIDROME_WEB_URL") or os.environ.get("NAVIDROME_URL")
            or os.environ.get("AIRSONIC_URL") or "").rstrip("/")
    return f"{base}/app/#/album/{album_id}/show" if album_id and base else None


def programada(todo) -> str | None:
    """Para cuándo está programada (su DUE): «AAAA-MM-DD», o con hora en UTC. Vale también si la fecha la pones
    desde la app de tareas."""
    if "DUE" not in todo:
        return None
    v = todo["DUE"].dt
    if isinstance(v, datetime):
        return (v.astimezone(timezone.utc) if v.tzinfo else v).strftime(_FMT)
    return v.isoformat()


def nueva_tarea(s: dict, modo: str, ahora: datetime) -> tuple[str, bytes, dict]:
    d, (icono, titulo) = s["disco"], MODOS[modo]
    uid = "para-escuchar-" + hashlib.sha1(f"{d['clave']}{ahora:{_FMT}}".encode()).hexdigest()[:20]
    datos = {"artista_key": d["clave"][0], "album_key": d["clave"][1], "modo": modo, "artista": d["artista"],
             "album": d["album"], "cancion": s.get("cancion"), "navidrome_id": d["id"],
             "song_count": d["song_count"], "creada": ahora.strftime(_FMT)}
    if d["tarea"] == "COMPLETED":  # ya constaba como oído: que eso no la cierre nada más nacer
        datos["tarea_hecha"] = True
    ficha = " · ".join(x for x in (str(d["year"] or ""), ", ".join(sorted(d["generos"] or d["generos_artista"])[:3]),
                                   d["sello"], f"{d['song_count']} pistas") if x)
    oido = ("Sin escuchar." if d["vueltas"] == 0 and not d["oidas"] else
            f"Has oído {d['oidas']} de {d['song_count']} pistas." if d["oidas"] else "Ya marcado como oído una vez.")
    lineas = [s["motivo"], f"Disco: {d['artista']} - {d['album']}" if s.get("cancion") else "", ficha, oido,
              "" if d["id"] else f"Solo en qBittorrent: {d['path']}"]
    cal, todo = Calendar(), Todo()
    cal.add("prodid", "-//discos_pendientes//para_escuchar//ES")
    cal.add("version", "2.0")
    todo.add("uid", uid)
    for campo in ("dtstamp", "created", "last-modified"):
        todo.add(campo, ahora)
    todo.add("summary", f"{icono} {d['artista']} - " + (f"«{s['cancion']}»" if s.get("cancion") else d["album"]))
    todo.add("description", "\n".join(x for x in lineas if x))
    todo.add("categories", [titulo])
    todo.add("status", "NEEDS-ACTION")
    todo.add("percent-complete", 0)
    if url_album(d["id"]):
        todo.add("url", url_album(d["id"]))
    todo.add(PROP, _codificar(datos))
    cal.add_component(todo)
    return uid, cal.to_ical(), datos


def completar(item: dict, ahora: datetime) -> None:
    _poner(item["todo"], "completed", ahora)
    _poner(item["todo"], "status", "COMPLETED")
    _poner(item["todo"], "percent-complete", 100)
    guardar_tarea(item, ahora)


def guardar_tarea(item: dict, ahora: datetime) -> None:
    """Sube la tarea ya cambiada; 412 si alguien la tocó desde que se leyó."""
    t = item["todo"]
    for campo in ("last-modified", "dtstamp"):
        _poner(t, campo, ahora)
    _poner(t, "sequence", int(t.get("SEQUENCE", 0)) + 1)
    _dav("PUT", _url(item["href"]), data=item["cal"].to_ical(),
         headers={"Content-Type": "text/calendar; charset=utf-8", **({"If-Match": item["etag"]} if item["etag"] else {})})


def borrar(item: dict) -> None:
    _dav("DELETE", _url(item["href"]), headers={"If-Match": item["etag"]} if item["etag"] else {})


# ── Revisar lo abierto ──────────────────────────────────────────────────

def escuchada(s, lastfm, canciones_navidrome=None) -> bool:
    """¿Se ha escuchado desde que se sugirió? La canción, o al menos la mitad del disco. Mira los scrobbles
    (lastfm_stats.db, una vez al día) y la última reproducción de cada pista en Navidrome (al momento)."""
    desde = datetime.strptime(s["creada"], _FMT).replace(tzinfo=timezone.utc).timestamp()
    quiero = set(claves_artista(s["artista"]))
    oidas = set()
    for artista, album, pista in _filas(lastfm, """
            SELECT ar.name, al.name, s.track FROM scrobbles s JOIN artists ar ON ar.artist_id = s.artist_id
            LEFT JOIN albums al ON al.album_id = s.album_id WHERE s.ts > ?""", (desde,)):
        if s["cancion"]:
            if quiero & set(claves_artista(artista)):
                oidas.add(listen_key(pista))
        elif album and clave_album(album) == s["album_key"] and (
                quiero & set(claves_artista(artista)) or s["artista_key"] in _VARIOS):
            oidas.add(listen_key(pista))
    if s["navidrome_id"] and canciones_navidrome:
        try:
            oidas |= {listen_key(c.get("title")) for c in canciones_navidrome(s["navidrome_id"])
                      if (c.get("played") or "")[:19] > s["creada"]}
        except navidrome_client.NavidromeError as e:
            print(f"  aviso: {e}")
    if s["cancion"]:
        return listen_key(s["cancion"]) in oidas
    return len(oidas) >= max(1, math.ceil((s["song_count"] or 1) * LISTENED_TRACK_RATIO))


def _guardar(con, uid, datos, estado, cerrada=None, para=None):
    con.execute("""INSERT OR REPLACE INTO sugerencias (uid, artista_key, album_key, modo, artista, album, cancion,
                   navidrome_id, song_count, creada, estado, cerrada, programada)
                   VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)""",
                (uid, datos["artista_key"], datos["album_key"], datos["modo"], datos["artista"], datos["album"],
                 datos.get("cancion"), datos.get("navidrome_id"), datos.get("song_count") or 0, datos["creada"],
                 estado, cerrada, para))
    con.commit()


def revisar(con, items: dict, no_aptas: set, oida, ahora: datetime, dry_run=False) -> Counter:
    """Pone al día las sugerencias: hechas a mano, escuchadas, borradas, caducadas o que ya están en Mix.
    El calendario manda: si la DB es nueva, se rellena con lo que hay en él."""
    hoy, cuenta = ahora.strftime(_FMT), Counter()

    def antes_de(dias):
        return (ahora - timedelta(days=dias)).strftime(_FMT)

    def cerrar(uid, datos, estado, accion=None):
        cuenta[estado] += 1
        print(f"  {estado}: {datos['artista']} - {datos.get('cancion') or datos['album']}")
        if not dry_run:
            if accion:
                accion()
            _guardar(con, uid, datos, estado, hoy)

    abiertas = {r["uid"]: dict(r) for r in con.execute("SELECT * FROM sugerencias WHERE estado = 'abierta'")}
    faltan = [u for u in abiertas if u not in items]
    # Calendario vacío de golpe = se ha recreado, no es que las hayas descartado todas.
    for uid in faltan:
        cerrar(uid, abiertas[uid], "descartada" if items else "retirada")
    cerradas = {r["uid"]: r["cerrada"] for r in con.execute("SELECT uid, cerrada FROM sugerencias WHERE estado != 'abierta'")}
    for uid, it in items.items():
        t, datos = it["todo"], it["datos"]
        estado = str(t.get("STATUS", "NEEDS-ACTION"))
        if uid in cerradas and estado in ("COMPLETED", "CANCELLED"):
            if (cerradas[uid] or hoy) < antes_de(KEEP_DONE_DAYS) and not dry_run:
                borrar(it)
            continue
        if estado == "COMPLETED":
            cerrar(uid, datos, "hecha")
        elif estado == "CANCELLED":
            cerrar(uid, datos, "descartada")
        elif oida(datos):
            cerrar(uid, datos, "escuchada", lambda it=it: completar(it, ahora))
        elif (datos["artista_key"], datos["album_key"]) in no_aptas:
            cerrar(uid, datos, "mix", lambda it=it: borrar(it))
        elif max(datos["creada"], programada(t) or "") < antes_de(ROTATE_DAYS) and estado != "IN-PROCESS" and not int(t.get("PERCENT-COMPLETE", 0)):
            cerrar(uid, datos, "retirada", lambda it=it: borrar(it))
        else:
            cuenta["abierta"] += 1
            if not dry_run:
                _guardar(con, uid, datos, "abierta", para=programada(t))
    return cuenta


def historial(con, ahora: datetime) -> tuple[Counter, set, set]:
    """(abiertas por modo, artistas abiertos, discos que no pueden volver a salir por ahora)."""
    limite = (ahora - timedelta(days=COOLDOWN_DAYS)).strftime(_FMT)
    modos, artistas, vetadas = Counter(), set(), set()
    for r in con.execute("SELECT * FROM sugerencias"):
        if r["estado"] == "abierta":
            if not r["programada"]:  # la que ya tiene día deja su hueco a otra: siempre hay donde escoger
                modos[r["modo"]] += 1
            artistas |= set(claves_artista(r["artista"])) - _VARIOS
        # Una canción ya oída no veta el disco para siempre: si gustó, el disco puede salir más adelante.
        temporal = r["estado"] == "retirada" or (r["cancion"] and r["estado"] in ("hecha", "escuchada"))
        if not temporal or (r["cerrada"] or "") > limite:
            vetadas.add((r["artista_key"], r["album_key"]))
    return modos, artistas, vetadas


# ── Todo junto ──────────────────────────────────────────────────────────

def cargar_gustos(lastfm, indice_mix) -> dict:
    """{artista: (nota, escuchas, temas en Mix)} de los que pasan el corte."""
    temas = {}
    for artista, albumes in indice_mix.items():
        temas[artista] = sum(albumes.values())
    escuchas = Counter()
    for artista, n in _filas(lastfm, """SELECT ar.name, COUNT(*) FROM scrobbles s
                                        JOIN artists ar ON ar.artist_id = s.artist_id GROUP BY s.artist_id"""):
        escuchas[listen_key(artista)] += n
    puestos = {listen_key(a) for a in _lista_env("SUGGEST_ARTISTS")}
    out = {}
    for k in set(escuchas) | puestos:
        n, m = escuchas[k], temas.get(mix.norm(k), 0)
        if k not in _VARIOS and (k in puestos or n >= 40 or m >= 4):
            out[k] = (math.log1p(n) + 1.5 * math.log1p(m) + (4 if k in puestos else 0), n, m)
    return out


def ejecutar(dry_run=False, rng=random, top=0) -> dict:
    ahora = datetime.now(timezone.utc).replace(microsecond=0)
    indice_mix = mix.load_index()
    if not indice_mix:
        raise SystemExit("❌ Sin library.db de Mix no se puede saber qué está en Mix: no se sugiere nada")
    con, lastfm = get_conn(), get_lastfm_conn()
    local, trasvase = get_musica_local_conn(), get_trasvase_conn()

    generos_disco, afines = defaultdict(set), {}
    for artista, album, *textos in _filas(local, """SELECT a.name, al.name, al.lastfm_tags, al.discogs_styles, al.mb_genres
                                                    FROM albums al JOIN artists a ON a.id = al.artist_id"""):
        generos_disco[(listen_key(artista), clave_album(album))] |= partir_generos(*textos)
    for artista, lista in _filas(local, "SELECT name, similar_artists FROM artists WHERE similar_artists != ''"):
        afines[listen_key(artista)] = {listen_key(x) for x in lista.split(",")}
    generos_artista = defaultdict(set)
    for artista, genero in _filas(lastfm, """SELECT ar.name, g.name FROM artist_genres ag
                                             JOIN artists ar ON ar.artist_id = ag.artist_id
                                             JOIN genres g ON g.genre_id = ag.genre_id"""):
        generos_artista[listen_key(artista)].add(genero.casefold())

    sellos = Sellos(local, trasvase)
    discos = cargar_discos(con, sellos, generos_disco, generos_artista, mix.MixCounter(indice_mix), leer_tareas(con))
    if not discos:
        raise SystemExit("❌ library_albums y torrent_albums están vacías: falta sync.py")
    aptos = [d for d in discos if apto(d)]
    print(f"{len(discos)} discos en casa, {len(aptos)} aptos (fuera de Mix y sin oír dos veces)")

    existe = calendario_existe()
    items = leer_calendario() if existe else {}
    en_mix = {d["clave"] for d in discos if d["mix"]}
    hechas = {d["clave"] for d in discos if d["tarea"] == "COMPLETED"}

    def canciones(album_id):
        return navidrome_client._call("getAlbum", id=album_id).get("album", {}).get("song", [])

    def oida(s):
        clave = (s["artista_key"], s["album_key"])
        ya_antes = s.get("tarea_hecha")  # ya estaba marcado como oído al sugerirlo
        return (clave in hechas and not s.get("cancion") and not ya_antes) or escuchada(s, lastfm, canciones)

    cuenta = revisar(con, items, en_mix, oida, ahora, dry_run)
    modos, artistas, vetadas = historial(con, ahora)
    faltan = {m: PER_MODE - modos[m] for m in ORDEN if modos[m] < PER_MODE}
    resumen = {"cerradas": {k: v for k, v in cuenta.items() if k != "abierta"}, "nuevas": 0}
    if not faltan:
        print("Sin huecos.")
        return resumen

    recientes = lo_reciente(lastfm)
    parecidas = buscar_parecidas(con, semillas(recientes), guardar=not dry_run) if {"hilo", "raro"} & set(faltan) else []
    mapa = cargar_taxonomia() if {"raro", "dieta"} & set(faltan) else {}

    def familias_de(generos):
        return familias(generos, mapa)

    def generos_de(artista):
        return set().union(*(generos_artista.get(k, set()) for k in claves_artista(artista)))

    mixxx = sqlite3.connect(f"file:{mix.MIXXX_DB}?mode=ro&immutable=1", uri=True)
    temas_mix = {(k, clave_tema(t)) for a, t in _filas(mixxx, "SELECT artist, title FROM songs") for k in claves_artista(a)}
    mixxx.close()

    def comprobada(c):
        """Mix y escuchas pista a pista, en directo de Navidrome (los scrobbles llegan con un día de retraso). El cruce por disco no ve un tema que está en Mix con otro álbum (single, recopilatorio): pista a pista."""
        if not c["disco"]["id"]:
            return True  # de qBittorrent no se saben los títulos
        try:
            pistas = canciones(c["disco"]["id"])
        except navidrome_client.NavidromeError as e:
            print(f"  aviso: {e}")
            return False
        malas = [p["title"] for p in pistas
                 if any((k, clave_tema(p["title"])) in temas_mix for k in claves_artista(p.get("artist")))]
        if malas:
            print(f"   (fuera: {c['disco']['artista']} - {c['disco']['album']}, «{malas[0]}» está en Mix)")
        oidas = sum(1 for p in pistas if p.get("playCount"))
        recien = not c.get("cancion") and c["disco"]["vueltas"] == 0 and oidas >= len(pistas) * LISTENED_TRACK_RATIO
        repetido = sum(p.get("playCount") or 0 for p in pistas) >= len(pistas) * MAX_VUELTAS
        return bool(pistas) and not (malas or recien or repetido)

    def candidatas(modo):
        if modo == "favorito":
            return modo_favorito(aptos, cargar_gustos(lastfm, indice_mix))
        if modo == "dieta":
            return modo_dieta(aptos, cargar_gustos(lastfm, indice_mix), recientes, lambda g: estilos(g, mapa), generos_de,
                              ahora.year)
        if modo == "sello":
            sellos.aprender(discos, en_mix_por_sello())
            return modo_sello(aptos, sellos)
        if modo == "hilo":
            return modo_hilo(aptos, recientes, parecidas, afines, generos_de)
        oidas = {(listen_key(a), listen_key(t)) for a, t in _filas(
            lastfm, "SELECT DISTINCT ar.name, s.track FROM scrobbles s JOIN artists ar ON ar.artist_id = s.artist_id")}
        return modo_raro(aptos, recientes, parecidas, familias_de, generos_de, oidas, temas_mix)

    if not existe and not dry_run:
        crear_calendario()
    sellos_usados = {clave_sello(x) for r in con.execute(
        "SELECT artista_key, album_key FROM sugerencias WHERE estado = 'abierta' AND modo = 'sello'")
        for x in partir_sellos(sellos.de.get((r[0], r[1]), ""))}
    for modo, n in faltan.items():
        lista = candidatas(modo)
        for s in sorted(lista, key=lambda c: -c["nota"])[:top]:
            print(f"     · {s['nota']:.2f} {s['disco']['artista']} - {s.get('cancion') or s['disco']['album']}: {s['motivo']}")
        elegidas = elegir(lista, n, artistas, vetadas, sellos_usados, rng, comprobada)
        print(f"{MODOS[modo][0]} {MODOS[modo][1]}: {len(lista)} candidatos")
        for s in elegidas:
            d = s["disco"]
            print(f"   {d['artista']} - {s.get('cancion') or d['album']}  ({s['nota']:.1f})  {s['motivo']}")
            if dry_run:
                continue
            uid, ics, datos = nueva_tarea(s, modo, ahora)
            _dav("PUT", _url() + f"{uid}.ics", data=ics,
                 headers={"Content-Type": "text/calendar; charset=utf-8", "If-None-Match": "*"})
            _guardar(con, uid, datos, "abierta")
            resumen["nuevas"] += 1
    con.close()
    print(f"Hecho: {resumen['nuevas']} nuevas, cerradas {resumen['cerradas'] or 'ninguna'}")
    return resumen


if __name__ == "__main__":
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--dry-run", action="store_true", help="solo enseña qué haría")
    ap.add_argument("--top", type=int, default=0, metavar="N", help="enseña también los N mejores de cada modo")
    args = ap.parse_args()
    ejecutar(args.dry_run, top=args.top)
