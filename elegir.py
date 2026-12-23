"""«Elegir»: decidir el próximo disco y programarlo por días. Página /elegir y su API.

No tiene datos propios: propone lo que hay abierto en el calendario «Para escuchar» (lo llena para_escuchar.py) y los
discos de la lista de pendientes que ya están en Navidrome. Programar es poner DUE a la tarea del calendario; un disco
de la lista entra en él al programarlo, empezarlo o cerrarlo. Detalle en CLAUDE.md.
"""
import random
import re
import threading
import time
from collections import Counter
from datetime import date, datetime, timedelta, timezone

import requests
from flask import Blueprint, Response, jsonify, render_template, request

import mix
import navidrome_client
import para_escuchar as pe
from db import get_conn, get_lastfm_conn, get_musica_local_conn
from listens import LISTENED_TRACK_RATIO, listen_key

bp = Blueprint("elegir", __name__)

N_OPCIONES = 3
MARGEN_MIN = 5          # un disco de 48 min vale para un rato de 45
MAX_DIAS = 14           # tope de «Repartir»
DIAS_ATRAS = 7          # lo programado que ya pasó se enseña estos días
_ID = re.compile(r"^[A-Za-z0-9_-]{1,64}$")


# ── Cachés de proceso (el calendario se lee siempre en directo) ─────────

_cache, _cerrojo = {}, threading.RLock()


def _recordar(clave, segundos, calcular):
    """Lo vacío solo se recuerda un minuto: suele ser un servicio que no contestó."""
    with _cerrojo:
        hasta, valor = _cache.get(clave, (0, None))
        if time.monotonic() >= hasta:
            valor = calcular()
            _cache[clave] = (time.monotonic() + (segundos if valor else 60), valor)
        return valor


def _minutos_por_disco() -> dict:
    try:
        return {a["id"]: round(a["duration"] / 60) for a in navidrome_client.fetch_albums() if a.get("duration")}
    except navidrome_client.NavidromeError as e:
        print(f"elegir: sin duraciones ({e})")
        return {}


def _biblioteca() -> dict:
    """{id de Navidrome: fila de library_albums, con «generos»: etiqueta y musica_local; si no hay, los del artista}."""
    con, lastfm, local = get_conn(), get_lastfm_conn(), get_musica_local_conn()
    try:
        del_artista = {}
        for artista, genero in pe._filas(lastfm, """SELECT ar.name, g.name FROM artist_genres ag
                                                    JOIN artists ar ON ar.artist_id = ag.artist_id
                                                    JOIN genres g ON g.genre_id = ag.genre_id"""):
            del_artista.setdefault(listen_key(artista), set()).add(genero.casefold())
        del_disco = {}
        for artista, album, *textos in pe._filas(local, """SELECT a.name, al.name, al.lastfm_tags, al.discogs_styles,
                                                                  al.mb_genres
                                                           FROM albums al JOIN artists a ON a.id = al.artist_id"""):
            del_disco.setdefault((listen_key(artista), pe.clave_album(album)), set()).update(pe.partir_generos(*textos))
        out = {}
        for r in con.execute("SELECT * FROM library_albums"):
            clave = listen_key(r["artist"]), pe.clave_album(r["album"])
            generos = pe.partir_generos(r["genre"]) | del_disco.get(clave, set()) or set().union(
                *(del_artista.get(k, set()) for k in pe.claves_artista(r["artist"])))
            out[r["id"]] = {**dict(r), "generos": generos}
        return out
    finally:
        con.close()
        lastfm.close()
        local.close()


def _pendientes() -> list[dict]:
    """Discos de la lista de pendientes que ya están en Navidrome, sin oír y sin temas en Mix."""
    indice = mix.load_index()
    if not indice:  # sin Mix no se sabe qué sobra: mejor solo las sugerencias
        return []
    contador = mix.MixCounter(indice)
    por_clave = {(listen_key(a["artist"]), pe.clave_album(a["album"])): a for a in biblioteca().values()}
    con = get_conn()
    try:
        filas = con.execute("SELECT artist, album, status, dtstart FROM tasks").fetchall()
    finally:
        con.close()
    def clave_de(t):
        return listen_key(t["artist"]), pe.clave_album(t["album"])
    hechas = {clave_de(t) for t in filas if t["status"] == "COMPLETED"}
    out = {}
    for t in filas:
        clave = clave_de(t)
        a = por_clave.get(clave)
        if t["status"] not in ("NEEDS-ACTION", "IN-PROCESS") or clave in hechas or not a or not a["song_count"]:
            continue
        if a["tracks_heard"] >= a["song_count"] * LISTENED_TRACK_RATIO or contador.count(a["artist"], a["album"]):
            continue
        out[clave] = {"clave": clave, "disco": a, "desde": t["dtstart"]}
    return list(out.values())


def biblioteca():
    return _recordar("biblioteca", 900, _biblioteca)


def limpiar_cache():
    with _cerrojo:
        _cache.clear()


# ── Qué se puede proponer ───────────────────────────────────────────────

def _opcion(id_, modo, artista, album, navidrome_id, motivo, estado="NEEDS-ACTION", cancion=None, para=None, clave=None):
    a = biblioteca().get(navidrome_id) or {}
    generos = a.get("generos", set())
    icono, titulo = pe.MODOS.get(modo, ("🎵", modo))
    return {
        "id": id_, "modo": modo, "icono": icono, "modo_titulo": titulo, "artista": artista, "album": album,
        "cancion": cancion, "motivo": motivo, "estado": estado, "programada": para, "navidrome_id": navidrome_id,
        "url": pe.url_album(navidrome_id), "minutos": duraciones().get(navidrome_id), "anio": a.get("year"),
        "generos": sorted(generos)[:4], "estilos": sorted(pe.estilos(generos, taxonomia())), "clave": clave,
    }


def duraciones():
    return _recordar("duraciones", 3600, _minutos_por_disco)


def taxonomia():
    return _recordar("taxonomia", 86400, pe.cargar_taxonomia)


def pendientes():
    return _recordar("pendientes", 900, _pendientes)


def _del_calendario(items: dict) -> list[dict]:
    out = []
    for uid, it in items.items():
        t, d = it["todo"], it["datos"]
        out.append(_opcion(uid, d["modo"], d["artista"], d["album"], d.get("navidrome_id"),
                           str(t.get("DESCRIPTION", "")).split("\n")[0], str(t.get("STATUS", "NEEDS-ACTION")),
                           d.get("cancion"), pe.programada(t), (d["artista_key"], d["album_key"])))
    return out


def _de_la_lista(en_calendario: set) -> list[dict]:
    con = get_conn()
    try:
        cerradas = {(r["artista_key"], r["album_key"]) for r in con.execute(
            "SELECT artista_key, album_key FROM sugerencias WHERE estado NOT IN ('abierta', 'retirada') AND cancion IS NULL")}
    finally:
        con.close()
    out = []
    for p in pendientes():
        if p["clave"] in en_calendario or p["clave"] in cerradas:
            continue
        a = p["disco"]
        desde = f" desde el {date.fromisoformat(p['desde'][:10]):%d/%m/%Y}" if p["desde"] else ""
        out.append(_opcion(f"lista:{a['id']}", "lista", a["artist"], a["album"], a["id"],
                           f"Está en tu lista de pendientes{desde}.", clave=p["clave"]))
    return out


def leer() -> tuple[list[dict], list[dict]]:
    """(todo lo del calendario, lo elegible: sugerencias abiertas sin día y discos de la lista)."""
    cal = _del_calendario(pe.leer_calendario() if pe.calendario_existe() else {})
    libres = [o for o in cal if o["estado"] == "NEEDS-ACTION" and not o["programada"]]
    return cal, libres + _de_la_lista({o["clave"] for o in cal})


# ── Elegir ──────────────────────────────────────────────────────────────

def cabe(o: dict, minutos: int | None) -> bool:
    if not minutos:
        return True
    if o["cancion"]:
        return True
    return o["minutos"] is not None and o["minutos"] <= minutos + MARGEN_MIN


def filtrar(opciones, minutos=None, estilo=None, modo=None) -> list[dict]:
    return [o for o in opciones if cabe(o, minutos) and (not estilo or estilo in o["estilos"])
            and (not modo or o["modo"] == modo)]


def variadas(opciones: list[dict], n: int, rng=random, usados=()) -> list[dict]:
    """n opciones de modos y artistas lo más distintos posible: cada vez, una al azar del modo menos usado."""
    quedan, modos, artistas, out = list(opciones), Counter(usados), set(), []
    while quedan and len(out) < n:
        nuevas = [o for o in quedan if o["artista"] not in artistas] or quedan
        menos = min(modos[o["modo"]] for o in nuevas)
        modo = rng.choice(sorted({o["modo"] for o in nuevas if modos[o["modo"]] == menos}))
        o = rng.choice([x for x in nuevas if x["modo"] == modo])
        quedan.remove(o)
        modos[modo] += 1
        artistas.add(o["artista"])
        out.append(o)
    return out


# ── Escribir ────────────────────────────────────────────────────────────

class NoEsta(Exception):
    pass


def _cuando(valor) -> date | datetime | None:
    """«AAAA-MM-DD» (todo el día) o fecha y hora con zona, que se guarda en UTC. ValueError si no vale."""
    if valor is None:
        return None
    if not isinstance(valor, str):
        raise ValueError("fecha no válida")
    if re.fullmatch(r"\d{4}-\d\d-\d\d", valor):
        return date.fromisoformat(valor)
    v = datetime.fromisoformat(valor)
    if not v.tzinfo:
        raise ValueError("falta la zona horaria")
    return v.astimezone(timezone.utc).replace(microsecond=0)


def _cambiar(id_: str, cambio) -> None:
    """Aplica cambio(todo) a una tarea del calendario; si alguien la toca entretanto, la relee y repite."""
    ahora = datetime.now(timezone.utc).replace(microsecond=0)
    for intento in range(2):
        item = pe.leer_calendario().get(id_)
        if not item:
            raise NoEsta("Esa sugerencia ya no está en el calendario")
        cambio(item["todo"])
        try:
            return pe.guardar_tarea(item, ahora)
        except requests.HTTPError as e:
            if intento or e.response is None or e.response.status_code != 412:
                raise


def _crear(id_: str, cambio) -> None:
    """Mete en el calendario un disco de la lista, ya con el cambio hecho. para_escuchar.py lo adopta en su pasada."""
    album_id = id_.removeprefix("lista:")
    p = next((p for p in pendientes() if p["disco"]["id"] == album_id), None)
    if not p:
        raise NoEsta("Ese disco ya no está entre los pendientes")
    if any((i["datos"]["artista_key"], i["datos"]["album_key"]) == p["clave"] for i in pe.leer_calendario().values()):
        raise NoEsta("Ese disco ya está en el calendario")
    a = p["disco"]
    disco = {"clave": p["clave"], "artista": a["artist"], "album": a["album"], "year": a["year"], "id": a["id"],
             "path": None, "song_count": a["song_count"], "oidas": a["tracks_heard"], "vueltas": 0.0,
             "generos": a["generos"], "generos_artista": set(), "sello": "", "tarea": "NEEDS-ACTION"}
    desde = f" desde el {date.fromisoformat(p['desde'][:10]):%d/%m/%Y}" if p["desde"] else ""
    ahora = datetime.now(timezone.utc).replace(microsecond=0)
    uid, ics, _ = pe.nueva_tarea({"disco": disco, "motivo": f"Está en tu lista de pendientes{desde}."}, "lista", ahora)
    cal = pe.Calendar.from_ical(ics)
    cambio(next(iter(cal.walk("VTODO"))))
    pe._dav("PUT", pe._url() + f"{uid}.ics", data=cal.to_ical(),
            headers={"Content-Type": "text/calendar; charset=utf-8", "If-None-Match": "*"})


def aplicar(id_: str, cambio) -> None:
    if id_.startswith("lista:"):
        if not pe.calendario_existe():
            pe.crear_calendario()
        _crear(id_, cambio)
    else:
        _cambiar(id_, cambio)


def poner_dia(cuando):
    def cambio(todo):
        todo.pop("DUE", None)
        if cuando is not None:
            todo.add("due", cuando)
    return cambio


def poner_estado(estado):
    def cambio(todo):
        pe._poner(todo, "status", estado)
        if estado == "COMPLETED":
            pe._poner(todo, "percent-complete", 100)
            pe._poner(todo, "completed", datetime.now(timezone.utc).replace(microsecond=0))
    return cambio


# ── Rutas ───────────────────────────────────────────────────────────────

ESTADOS = {"empezar": "IN-PROCESS", "dejar": "NEEDS-ACTION", "hecha": "COMPLETED", "descartar": "CANCELLED"}


@bp.errorhandler(requests.RequestException)
def _sin_radicale(e):
    print(f"elegir: {type(e).__name__}")  # el texto de la excepción lleva la URL
    return jsonify({"error": "Radicale no responde o la tarea acaba de cambiar; prueba otra vez"}), 502


@bp.errorhandler(NoEsta)
def _no_esta(e):
    return jsonify({"error": str(e)}), 404


def _publica(o):
    return {k: v for k, v in o.items() if k != "clave"}


@bp.route("/elegir")
def pagina():
    return render_template("elegir.html", modos=pe.MODOS)


@bp.route("/api/elegir")
def api_elegir():
    """?minutos= &estilo= &modo= y &fuera= (ids separados por comas que se acaban de enseñar)."""
    try:
        minutos = int(request.args.get("minutos") or 0)
    except ValueError:
        return jsonify({"error": "minutos no válidos"}), 400
    estilo, modo = request.args.get("estilo"), request.args.get("modo")
    fuera = set(request.args.get("fuera", "").split(","))
    cal, libres = leer()
    valen = filtrar(libres, minutos, estilo, modo)
    sin_ver = [o for o in valen if o["id"] not in fuera]
    # Cada recuento, con el resto de filtros puestos y sin el suyo.
    estilos = Counter(e for o in filtrar(libres, minutos, None, modo) for e in o["estilos"])
    modos = Counter(o["modo"] for o in filtrar(libres, minutos, estilo, None))
    desde = (datetime.now(timezone.utc) - timedelta(days=DIAS_ATRAS)).strftime("%Y-%m-%d")
    return jsonify({
        "opciones": [_publica(o) for o in variadas(sin_ver if len(sin_ver) >= min(N_OPCIONES, len(valen)) else valen, N_OPCIONES)],
        "total": len(valen),
        "estilos": estilos.most_common(),
        "modos": dict(modos),
        "sonando": [_publica(o) for o in cal if o["estado"] == "IN-PROCESS"],
        "programadas": [_publica(o) for o in sorted((o for o in cal if o["programada"]), key=lambda o: o["programada"])
                        if o["estado"] != "CANCELLED" and o["programada"] >= desde],
    })


@bp.route("/api/elegir/programar", methods=["POST"])
def api_programar():
    """{id, cuando}: «AAAA-MM-DD», fecha y hora con zona, o null para quitarle el día."""
    d = request.get_json()
    try:
        cuando = _cuando(d["cuando"])
        id_ = str(d["id"])
    except (KeyError, TypeError, ValueError):
        return jsonify({"error": "Falta el disco o la fecha no vale"}), 400
    aplicar(id_, poner_dia(cuando))
    return jsonify({"ok": True})


@bp.route("/api/elegir/estado", methods=["POST"])
def api_estado():
    d = request.get_json()
    if not isinstance(d, dict) or d.get("accion") not in ESTADOS or not d.get("id"):
        return jsonify({"error": "Acción no válida"}), 400
    aplicar(str(d["id"]), poner_estado(ESTADOS[d["accion"]]))
    return jsonify({"ok": True})


@bp.route("/api/elegir/repartir", methods=["POST"])
def api_repartir():
    """{dias: [AAAA-MM-DD…], minutos, estilo, modo}: un disco para cada día (los días libres los sabe la página)."""
    d = request.get_json()
    try:
        dias = sorted({date.fromisoformat(x) for x in d["dias"]})
        minutos = int(d.get("minutos") or 0)
    except (KeyError, TypeError, ValueError, AttributeError):
        return jsonify({"error": "Días no válidos"}), 400
    if not 0 < len(dias) <= MAX_DIAS:
        return jsonify({"error": f"Entre 1 y {MAX_DIAS} días"}), 400
    cal, libres = leer()
    # Canciones sueltas y discos que hay que ir a buscar a qBittorrent no valen como disco del día.
    valen = [o for o in filtrar(libres, minutos, d.get("estilo"), d.get("modo")) if not o["cancion"] and o["navidrome_id"]]
    usados = [o["modo"] for o in cal if o["programada"] and o["estado"] == "NEEDS-ACTION"]
    puestos = 0
    for dia, o in zip(dias, variadas(valen, len(dias), usados=usados)):
        aplicar(o["id"], poner_dia(dia))
        puestos += 1
    return jsonify({"ok": True, "puestos": puestos, "faltan": len(dias) - puestos})


@bp.route("/api/elegir/caratula/<album_id>")
def api_caratula(album_id):
    if not _ID.match(album_id):
        return "", 404
    try:
        imagen, tipo = navidrome_client.cover(album_id)
    except navidrome_client.NavidromeError:
        return "", 404
    return Response(imagen, mimetype=tipo, headers={"Cache-Control": "private, max-age=604800"})
