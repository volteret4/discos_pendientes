import random
import sqlite3
from datetime import datetime, timedelta, timezone

import pytest
from icalendar import Calendar

import para_escuchar as pe

AHORA = datetime(2026, 12, 22, 12, 0, tzinfo=timezone.utc)


def disco(artista="Burial", album="Untrue", **kw):
    d = {"clave": (pe.listen_key(artista), pe.clave_album(album)), "artista": artista, "album": album, "year": 2007,
         "id": "nav1", "path": None, "song_count": 10, "oidas": 0, "plays": 0, "vueltas": 0.0, "generos": {"dubstep"},
         "generos_artista": {"dubstep"}, "mix": 0, "sello": "Hyperdub", "tarea": None}
    return {**d, **kw}


def cand(d, nota=1.0, **kw):
    return {"disco": d, "nota": nota, "motivo": "porque sí", **kw}


# ── Claves ──────────────────────────────────────────────────────────────

@pytest.mark.parametrize("album, base", [
    ("Cowboy (Remastered Deluxe Edition)", "cowboy"), ("Cowboy", "cowboy"), ("Cowboy: 20th Anniversary Edition", "cowboy"),
    ("Mood Programs - Extended Play", "mood programs"), ("( )", "( )"),
    ("(What's the Story) Morning Glory?", "what s the story morning glory"), ("Saturdays = Youth", "saturdays youth"),
    ("Saturdays=Youth", "saturdays youth"), ("風のオアシス", "風のオアシス")])
def test_clave_album_ignora_la_edicion(album, base):
    assert pe.clave_album(album) == base


def test_claves_artista_separa_colaboraciones():
    assert pe.claves_artista("Grand River & Abul Mogard") == ["grand river & abul mogard", "grand river", "abul mogard"]


# ── Qué puede salir ─────────────────────────────────────────────────────

def test_nada_de_mix_ni_oido_dos_veces():
    assert pe.apto(disco())
    assert pe.apto(disco(vueltas=1.0))
    assert not pe.apto(disco(mix=1))
    assert not pe.apto(disco(vueltas=2.0))


def test_sin_oir_pesa_mas_que_a_medias_y_que_oido():
    assert pe.peso(disco()) > pe.peso(disco(vueltas=0.3)) > pe.peso(disco(vueltas=1.0))
    assert pe.peso(disco(id=None)) < pe.peso(disco())


# ── Sellos ──────────────────────────────────────────────────────────────

@pytest.fixture
def sellos(monkeypatch):
    monkeypatch.setenv("SUGGEST_LABELS", "Sacred Bones;Virgin Especial")
    local = sqlite3.connect(":memory:")
    local.executescript("""
        CREATE TABLE artists (id INTEGER, name TEXT);
        CREATE TABLE albums (artist_id INTEGER, name TEXT, label TEXT);
        CREATE TABLE label_catalog (label_id INTEGER, artista TEXT, titulo TEXT);
        CREATE TABLE labels (id INTEGER, name TEXT, parent_label TEXT, discogs_parent TEXT);
        INSERT INTO artists VALUES (1, 'Boris');
        INSERT INTO albums VALUES (1, 'W', 'Sacred Bones Records');
        INSERT INTO labels VALUES (1, 'Harvest Moon', NULL, 'EMI Group Ltd.'), (2, 'Tresor', NULL, 'Tresor Records GmbH');
        INSERT INTO label_catalog VALUES (2, 'Drexciya', 'Neptune''s Lair');
    """)
    return pe.Sellos(local, None)


def test_sello_de_la_etiqueta_o_del_catalogo(sellos):
    assert sellos.de[("boris", "w")] == "Sacred Bones Records"
    assert sellos.de[("drexciya", "neptune s lair")] == "Tresor"


@pytest.mark.parametrize("sello, vale", [
    ("Tresor Records", True), ("Sacred Bones Records", True), ("Sony Music", False), ("Virgin Music France", False),
    ("Harvest Moon", False), ("[no label]", False), ("Not On Label (Burial Self-released)", False),
    ("Epicentro", True), ("Virgin Especial", True)])
def test_solo_independientes_salvo_los_puestos_a_mano(sellos, sello, vale):
    assert sellos.sirve(pe.clave_sello(sello)) is vale


def test_afinidad_de_sello(sellos):
    sellos.aprender([disco(sello="Hyperdub", plays=50), disco(sello="Sony Music", plays=500), disco(sello="Poco", plays=2)],
                    {"Warp Records": 12})
    assert set(sellos.afinidad) == {"hyperdub", "warp", "sacred bones", "virgin especial"}
    out = pe.modo_sello([disco(sello="Warp"), disco(sello="Sony Music")], sellos)
    assert [s["motivo"] for s in out] == ["Sale en Warp, uno de tus sellos."]


# ── Discos de casa ──────────────────────────────────────────────────────

def test_cargar_discos_junta_ediciones_y_respeta_lo_marcado(con, monkeypatch):
    con.executemany("INSERT INTO library_albums (id, artist, album, song_count, tracks_heard, plays, synced_at) VALUES (?,?,?,?,?,?,'x')",
                    [("n1", "Burial", "Untrue", 10, 0, 0), ("n2", "Kelela", "Cut 4 Me", 10, 0, 0), ("n3", "Yello", "Point", 10, 0, 0)])
    con.execute("INSERT INTO torrent_albums (id, artist, album, path, song_count, tracks_heard, plays, synced_at) "
                "VALUES (1, 'Burial', 'Untrue (Deluxe)', 'p', 10, 10, 30, 'x')")
    monkeypatch.setattr(pe.rc, "fetch_pending_tasks", lambda: [
        {"artist": "Kelela", "album": "Cut 4 Me", "status": "COMPLETED"},
        {"artist": "Kelela", "album": "Cut 4 Me", "status": "NEEDS-ACTION"}])
    contador = pe.mix.MixCounter({"yello": {"point": 1}})
    out = {d["artista"]: d for d in pe.cargar_discos(con, pe.Sellos(None, None), {}, {}, contador, pe.leer_tareas(con))}
    assert len(out) == 3
    assert out["Burial"]["vueltas"] == 3 and not pe.apto(out["Burial"])   # la Deluxe ya está más que oída
    assert out["Kelela"]["vueltas"] == 1 and pe.apto(out["Kelela"])
    assert not pe.apto(out["Yello"])                                      # en Mix


# ── Hilo y raro ─────────────────────────────────────────────────────────

RECIENTES = [{"artista": "Andy Stott", "cancion": "Blocked", "ts": 1797000000, "w": 1.0}]
GENEROS = {"Andy Stott": {"techno"}, "Tame Impala": {"psychedelic rock"}}


def parecidas(*canciones):
    return [{"semilla": {**RECIENTES[0], "peso": 1.0}, "canciones": [
        {"artist": a, "album": b, "title": t, "id": t, "albumId": b} for a, b, t in canciones]}]


def test_hilo_mismo_artista_afin_y_sonido():
    discos = [disco("Andy Stott", "Luxury Problems"), disco("Actress", "Xoul"), disco("Yan Cook", "Arrival"),
              disco("Rosalía", "Lux", generos={"flamenco"})]
    out = pe.modo_hilo(discos, RECIENTES, parecidas(("Yan Cook", "Arrival", "Drag Me")),
                       {"andy stott": {"actress"}}, lambda a: GENEROS.get(a, set()))
    motivos = {s["disco"]["artista"]: s["motivo"] for s in out}
    assert motivos["Andy Stott"].startswith("Más de Andy Stott")
    assert motivos["Actress"].startswith("Artista afín a Andy Stott")
    assert motivos["Yan Cook"].startswith("Suena parecido a «Blocked» de Andy Stott")
    assert "Rosalía" not in motivos


def fam(generos):
    return pe.familias(generos, {})


def test_raro_exige_cambiar_de_familia():
    discos = [disco("Los Planetas", "Pop", id="a", generos={"indie rock"}, generos_artista={"rock"}),
              disco("Regis", "Penetration", id="b", generos={"house"}, generos_artista={"techno"}),
              disco("Tame Impala", "Deadbeat", id="c", generos={"techno", "pop"}, generos_artista={"psychedelic rock"})]
    p = parecidas(("Los Planetas", "Pop", "David y Claudia"), ("Regis", "Penetration", "Slave"))
    out = {s["disco"]["artista"]: s for s in pe.modo_raro(
        discos, RECIENTES, p, fam, lambda a: GENEROS.get(a, set()), set(), set())}
    assert set(out) == {"Los Planetas", "Tame Impala"}
    assert out["Los Planetas"]["cancion"] == "David y Claudia"
    assert "suele ir por psychedelic rock, pero este disco tira a techno" in out["Tame Impala"]["motivo"]


def test_raro_no_sugiere_canciones_oidas_ni_de_mix():
    discos = [disco("Los Planetas", "Pop", generos={"indie rock"}, generos_artista={"rock"})]
    p = parecidas(("Los Planetas", "Pop", "David y Claudia"))
    tema = {("los planetas", "david y claudia")}
    for oidas, en_mix in ((tema, set()), (set(), tema)):
        assert pe.modo_raro(discos, RECIENTES, p, fam, lambda a: GENEROS.get(a, set()), oidas, en_mix) == []


# ── Dieta ───────────────────────────────────────────────────────────────

GUSTO = {"nils frahm": (5.0, 149, 1), "andy stott": (5.0, 90, 0), "regis": (5.0, 60, 0), "burial": (5.0, 80, 2)}


def dieta(*discos, recientes=RECIENTES):
    return pe.modo_dieta(list(discos), GUSTO, recientes, lambda g: pe.estilos(g, {}), lambda a: GENEROS.get(a, set()), 2026)


def nuevo(artista="Nils Frahm", album="Day", **kw):
    return disco(artista, album, **{"year": 2026, "generos": {"ambient"}, "generos_artista": {"ambient"}, **kw})


def test_dieta_reciente_de_un_favorito_y_de_otro_estilo():
    out = dieta(nuevo())
    assert len(out) == 1 and out[0]["grupo"] == "ambient"
    assert out[0]["motivo"].startswith("De 2026. Nils Frahm es de tus favoritos (149 escuchas y 1 tema en Mix).")
    assert "Para variar: ambient; estos días ha sonado sobre todo" in out[0]["motivo"]


@pytest.mark.parametrize("d", [
    nuevo(year=2024), nuevo(year=None), nuevo(year=2027),                  # ni antiguo, ni sin año, ni futuro
    nuevo(album="Felt (2026 Remaster)"), nuevo(album="Felt - 15th Anniversary Edition"),
    nuevo("Desconocido"),                                                  # no es favorito
    nuevo("Regis", generos={"techno"}),                                    # más de lo mismo
    nuevo(generos=set(), generos_artista=set()),                           # no se sabe qué es
    nuevo("Andy Stott"),                                                   # ya está sonando estos días
    nuevo(vueltas=1.0)])                                                   # ya oído
def test_dieta_descarta(d):
    assert dieta(d) == []


def test_dieta_vale_el_anio_pasado_y_el_estilo_del_artista():
    assert dieta(nuevo(year="2025-03-01", generos=set()))


def test_dieta_sin_escuchas_recientes_no_se_inventa_el_contraste():
    out = dieta(nuevo(), recientes=[])
    assert out and "Para variar" not in out[0]["motivo"]


def test_dieta_puntua_mas_lo_que_menos_ha_sonado():
    recientes = [{"artista": "T", "cancion": "x", "ts": 1, "w": 9.0}, {"artista": "A", "cancion": "y", "ts": 1, "w": 1.0}]
    out = pe.modo_dieta([nuevo(), nuevo("Burial", generos={"jazz"})], GUSTO, recientes, lambda g: pe.estilos(g, {}),
                        lambda a: {"T": {"techno"}, "A": {"ambient"}}[a], 2026)
    nota = {s["grupo"]: s["nota"] for s in out}
    assert nota["jazz"] > nota["ambient"] > 0


@pytest.mark.parametrize("generos, mapa, sale", [
    ({"dub techno"}, {}, {"techno", "músicas del mundo"}), ({"trip hop"}, {}, {"downtempo"}),
    ({"spiritual jazz"}, {"spiritual jazz": "Rock"}, {"jazz"}), ({"cosas raras"}, {}, set())])
def test_estilos(generos, mapa, sale):
    assert pe.estilos(generos, mapa) == sale


# ── Elegir ──────────────────────────────────────────────────────────────

def test_elegir_no_repite_artista_sello_ni_vetadas():
    lista = [cand(disco("A", str(i)), sello="x") for i in range(3)] + [cand(disco("B", "1"), sello="x"),
             cand(disco("C", "1"), sello="y"), cand(disco("D", "1"), sello="z")]
    out = pe.elegir(lista, 5, set(), {("d", "1")}, set(), random.Random(1))
    assert len(out) == 2 and {c["sello"] for c in out} == {"x", "y"}


def test_elegir_descarta_las_que_no_pasan_la_ultima_comprobacion():
    lista = [cand(disco(a, "x")) for a in "ABC"]
    out = pe.elegir(lista, 3, set(), set(), set(), random.Random(1), lambda c: c["disco"]["artista"] != "B")
    assert {c["disco"]["artista"] for c in out} == {"A", "C"}


def test_clave_tema_sin_version():
    assert pe.clave_tema("Archangel (Original Mix)") == pe.clave_tema("Archangel [2020 Remaster]") == "archangel"
    assert pe.clave_tema("[untitled]") == "[untitled]"


def test_elegir_maximo_dos_por_grupo():
    lista = [cand(disco(f"A{i}", "x"), grupo="g") for i in range(6)]
    assert len(pe.elegir(lista, 5, set(), set(), set(), random.Random(1))) == 2


# ── Calendario y revisión ───────────────────────────────────────────────

class Dav:
    """Radicale de mentira: guarda los ICS por uid."""

    def __init__(self, monkeypatch):
        self.ics, self.hechas = {}, []
        monkeypatch.setattr(pe.rc, "RADICALE_URL", "http://r/pollo")
        monkeypatch.setattr(pe.rc, "fetch_calendar_items", lambda cal: [
            {"href": f"/pollo/x/{u}.ics", "ical_text": t, "etag": '"1"'} for u, t in self.ics.items()])
        monkeypatch.setattr(pe, "_dav", self.dav)

    def dav(self, metodo, url, data=None, headers=None, **kw):
        uid = url.rsplit("/", 1)[1].removesuffix(".ics")
        self.hechas.append((metodo, uid))
        if metodo == "PUT":
            self.ics[uid] = data.decode()
        elif metodo == "DELETE":
            del self.ics[uid]

    def poner(self, d, modo="hilo", hace=1, **kw):
        uid, ics, _ = pe.nueva_tarea(cand(d, **kw), modo, AHORA - timedelta(days=hace))
        self.ics[uid] = ics.decode()
        return uid


@pytest.fixture
def dav(monkeypatch):
    return Dav(monkeypatch)


@pytest.fixture
def con(patched_db):
    c = patched_db.get_conn()
    yield c
    c.close()


def pasar(con, no_aptas=(), oida=lambda s: False, ahora=AHORA, **kw):
    return dict(pe.revisar(con, pe.leer_calendario(), set(no_aptas), oida, ahora, **kw))


def estados(con):
    return {r["uid"]: r["estado"] for r in con.execute("SELECT uid, estado FROM sugerencias")}


def test_tarea_ida_y_vuelta(dav):
    d = disco("Sigur Rós", "Ágætis, byrjun; x", tarea="COMPLETED")
    uid = dav.poner(d, "raro", cancion="Starálfur")
    # Radicale reescribe el ICS y escapa las comas de las propiedades X-: no debe haber nada que escapar
    prop = dav.ics[uid].replace("\r\n ", "").split("X-PARA-ESCUCHAR:")[1].split("\r\n")[0]
    assert not set(prop) & set(',;\\"')
    it = pe.leer_calendario()[uid]
    assert it["datos"]["artista"] == "Sigur Rós" and it["datos"]["album"] == "Ágætis, byrjun; x"
    assert it["datos"]["tarea_hecha"] is True
    assert str(it["todo"]["SUMMARY"]) == "🎲 Sigur Rós - «Starálfur»"
    assert "Disco: Sigur Rós - Ágætis, byrjun; x" in str(it["todo"]["DESCRIPTION"])


def test_tareas_ajenas_no_se_tocan(dav):
    dav.ics["mia"] = "BEGIN:VCALENDAR\r\nBEGIN:VTODO\r\nUID:mia\r\nSUMMARY:algo mío\r\nEND:VTODO\r\nEND:VCALENDAR\r\n"
    assert pe.leer_calendario() == {}


def test_db_nueva_se_rellena_con_el_calendario(dav, con):
    uid = dav.poner(disco())
    assert pasar(con) == {"abierta": 1}
    assert estados(con) == {uid: "abierta"}
    modos, artistas, vetadas = pe.historial(con, AHORA)
    assert modos == {"hilo": 1} and artistas == {"burial"} and ("burial", "untrue") in vetadas


def test_completada_a_mano(dav, con):
    uid = dav.poner(disco())
    pasar(con)
    dav.ics[uid] = dav.ics[uid].replace("STATUS:NEEDS-ACTION", "STATUS:COMPLETED")
    assert pasar(con) == {"hecha": 1}
    assert ("burial", "untrue") in pe.historial(con, AHORA + timedelta(days=900))[2]
    # Se queda un mes en el calendario y luego se borra
    pasar(con, ahora=AHORA + timedelta(days=10))
    assert uid in dav.ics
    pasar(con, ahora=AHORA + timedelta(days=40))
    assert uid not in dav.ics


def test_escuchada_se_marca_completada(dav, con):
    uid = dav.poner(disco())
    assert pasar(con, oida=lambda s: True) == {"escuchada": 1}
    todo = Calendar.from_ical(dav.ics[uid]).walk("VTODO")[0]
    assert str(todo["STATUS"]) == "COMPLETED" and int(todo["PERCENT-COMPLETE"]) == 100
    assert pasar(con, oida=lambda s: True) == {}


def test_borrada_queda_descartada_para_siempre(dav, con):
    dav.poner(disco())
    uid = dav.poner(disco("Kelela", "Cut 4 Me"))
    pasar(con)
    del dav.ics[uid]
    assert pasar(con) == {"descartada": 1, "abierta": 1}
    assert ("kelela", "cut 4 me") in pe.historial(con, AHORA + timedelta(days=900))[2]


def test_calendario_recreado_no_descarta(dav, con):
    dav.poner(disco())
    pasar(con)
    dav.ics.clear()
    assert pasar(con) == {"retirada": 1}


def test_entra_en_mix_se_quita(dav, con):
    dav.poner(disco())
    assert pasar(con, no_aptas={("burial", "untrue")}) == {"mix": 1}
    assert dav.ics == {}


def test_caduca_y_vuelve_tras_el_descanso(dav, con):
    dav.poner(disco(), hace=pe.ROTATE_DAYS + 1)
    empezada = dav.poner(disco("Kelela", "Cut 4 Me"), hace=pe.ROTATE_DAYS + 1)
    dav.ics[empezada] = dav.ics[empezada].replace("PERCENT-COMPLETE:0", "PERCENT-COMPLETE:40")
    assert pasar(con) == {"retirada": 1, "abierta": 1}
    assert list(dav.ics) == [empezada]
    assert ("burial", "untrue") in pe.historial(con, AHORA)[2]
    assert ("burial", "untrue") not in pe.historial(con, AHORA + timedelta(days=pe.COOLDOWN_DAYS + 1))[2]


def test_dry_run_no_escribe(dav, con):
    dav.poner(disco())
    antes = dict(dav.ics)
    assert pasar(con, oida=lambda s: True, dry_run=True) == {"escuchada": 1}
    assert dav.ics == antes and estados(con) == {} and dav.hechas == []


# ── ¿Escuchada? ─────────────────────────────────────────────────────────

@pytest.fixture
def lastfm():
    c = sqlite3.connect(":memory:")
    c.executescript("""CREATE TABLE artists (artist_id INTEGER, name TEXT);
                       CREATE TABLE albums (album_id INTEGER, artist_id INTEGER, name TEXT);
                       CREATE TABLE scrobbles (artist_id INTEGER, album_id INTEGER, track TEXT, ts INTEGER);
                       INSERT INTO artists VALUES (1, 'Burial'); INSERT INTO albums VALUES (1, 1, 'Untrue');""")
    return c


def sugerida(**kw):
    return {"artista": "Burial", "artista_key": "burial", "album": "Untrue", "album_key": "untrue", "cancion": None,
            "navidrome_id": "nav1", "song_count": 4, "creada": AHORA.strftime(pe._FMT), **kw}


def test_escuchada_por_scrobbles_solo_desde_que_se_sugirio(lastfm):
    ts = int(AHORA.timestamp())
    lastfm.executemany("INSERT INTO scrobbles VALUES (1,1,?,?)", [("Archangel", ts - 50), ("Near Dark", ts - 40), ("Etched", ts + 5)])
    assert not pe.escuchada(sugerida(), lastfm)
    lastfm.execute("INSERT INTO scrobbles VALUES (1,1,'Raver',?)", (ts + 9,))
    assert pe.escuchada(sugerida(), lastfm)


def test_escuchada_por_navidrome_y_por_cancion(lastfm):
    pistas = [{"title": "Archangel", "played": "2026-12-22T13:00:00.123456Z"}, {"title": "Raver", "played": "2026-01-01T00:00:00Z"}]
    assert not pe.escuchada(sugerida(), lastfm, lambda _: pistas)
    assert pe.escuchada(sugerida(cancion="Archangel"), lastfm, lambda _: pistas)
    assert not pe.escuchada(sugerida(cancion="Raver"), lastfm, lambda _: pistas)


def test_sin_mix_no_sugiere_nada(monkeypatch, patched_db):
    monkeypatch.setattr(pe.mix, "MIXXX_DB", "/no/existe.db")
    with pytest.raises(SystemExit, match="Mix"):
        pe.ejecutar()
