import random
from datetime import datetime, timedelta, timezone

import pytest
import requests

import elegir
import para_escuchar as pe
from test_para_escuchar import AHORA, Dav, con, dav, disco, estados, pasar  # noqa: F401  (fixtures)


@pytest.fixture
def web(dav, con, monkeypatch, tmp_path):  # noqa: F811
    """Tres sugerencias en el calendario (una, canción suelta) y dos pendientes de la lista, uno con temas en Mix."""
    con.executemany("INSERT INTO library_albums (id, artist, album, year, genre, song_count, tracks_heard, plays, synced_at) "
                    "VALUES (?,?,?,2020,?,10,?,0,'x')", [
                        ("corto", "Burial", "Untrue", "Dubstep", 0), ("largo", "Nils Frahm", "Day", "Ambient", 0),
                        ("tema", "Kelela", "Raven", "Soul", 0), ("pend", "Jens Lekman", "Other People", "Pop", 0),
                        ("en-mix", "Yello", "Point", "Pop", 0), ("oido", "Broadcast", "Haha Sound", "Pop", 9)])
    con.executemany("INSERT INTO tasks VALUES (?,'h',?,?,'','',?,'2026-07-27','','x')", [
        ("t1", "Jens Lekman", "Other People", "NEEDS-ACTION"), ("t2", "Yello", "Point", "NEEDS-ACTION"),
        ("t3", "Broadcast", "Haha Sound", "NEEDS-ACTION"), ("t4", "No", "Descargado", "NEEDS-ACTION")])
    con.commit()
    monkeypatch.setattr(elegir.mix, "load_index", lambda: {"yello": {"point": 1}})
    monkeypatch.setattr(pe, "cargar_taxonomia", lambda: {})
    monkeypatch.setattr(pe, "calendario_existe", lambda: True)
    monkeypatch.setattr(elegir.navidrome_client, "fetch_albums", lambda: [
        {"id": "corto", "duration": 1800}, {"id": "largo", "duration": 4800}, {"id": "pend", "duration": 2700}])
    elegir.limpiar_cache()
    dav.corto = dav.poner(disco(id="corto"), "sello")
    dav.largo = dav.poner(disco("Nils Frahm", "Day", id="largo"), "dieta")
    dav.tema = dav.poner(disco("Kelela", "Raven", id="tema"), "raro", cancion="Contact")
    import server
    yield server.app.test_client()
    elegir.limpiar_cache()


def tarea(dav, uid):  # noqa: F811
    return pe.leer_calendario()[uid]["todo"]


def ids(r):
    return {o["id"] for o in r.get_json()["opciones"]}


def test_propone_sugerencias_y_pendientes_que_sirven(web, dav):  # noqa: F811
    d = web.get("/api/elegir").get_json()
    assert d["total"] == 4 and len(d["opciones"]) == 3
    assert d["modos"] == {"sello": 1, "dieta": 1, "raro": 1, "lista": 1}   # ni el de Mix, ni el oído, ni el que no está
    lista = web.get("/api/elegir?modo=lista").get_json()["opciones"][0]
    assert (lista["id"], lista["minutos"], lista["motivo"]) == (
        "lista:pend", 45, "Está en tu lista de pendientes desde el 27/07/2026.")


def test_filtros_de_tiempo_y_estilo(web, dav):  # noqa: F811
    assert ids(web.get("/api/elegir?minutos=30")) == {dav.corto, dav.tema}   # una canción cabe siempre
    assert ids(web.get("/api/elegir?minutos=40")) == {dav.corto, dav.tema, "lista:pend"}   # 45 min: dentro del margen
    r = web.get("/api/elegir?estilo=ambient")
    assert ids(r) == {dav.largo}
    assert dict(r.get_json()["estilos"])["pop"] == 1   # el recuento de estilos no se filtra a sí mismo
    assert web.get("/api/elegir?minutos=x").status_code == 400


def test_otras_no_repite_mientras_queden(web, dav):  # noqa: F811
    assert ids(web.get(f"/api/elegir?fuera={dav.corto}")) == {dav.largo, dav.tema, "lista:pend"}
    assert len(ids(web.get(f"/api/elegir?fuera={dav.corto},{dav.largo}"))) == 3   # ya no llega: vuelve a barajar


def test_variadas_reparte_modos_y_artistas():
    ops = [{"id": i, "modo": m, "artista": a} for i, (m, a) in enumerate(
        [("hilo", "A"), ("hilo", "B"), ("hilo", "C"), ("sello", "A"), ("dieta", "D")])]
    for semilla in range(20):
        out = elegir.variadas(ops, 3, random.Random(semilla))
        assert len({o["artista"] for o in out}) == 3 and len({o["modo"] for o in out}) >= 2
    assert elegir.variadas(ops, 1, usados=["hilo", "sello"])[0]["modo"] == "dieta"
    assert len(elegir.variadas(ops, 9)) == 5


def test_programar_y_quitar(web, dav):  # noqa: F811
    assert web.post("/api/elegir/programar", json={"id": dav.corto, "cuando": "2099-01-02"}).status_code == 200
    assert "DUE;VALUE=DATE:20990102" in dav.ics[dav.corto]
    d = web.get("/api/elegir").get_json()
    assert [(o["id"], o["programada"]) for o in d["programadas"]] == [(dav.corto, "2099-01-02")] and d["total"] == 3
    web.post("/api/elegir/programar", json={"id": dav.corto, "cuando": "2099-01-02T23:30:00+01:00"})
    assert "DUE:20990102T223000Z" in dav.ics[dav.corto]
    assert pe.programada(tarea(dav, dav.corto)) == "2099-01-02T22:30:00"
    web.post("/api/elegir/programar", json={"id": dav.corto, "cuando": None})
    assert "DUE" not in tarea(dav, dav.corto) and int(tarea(dav, dav.corto)["SEQUENCE"]) == 3


@pytest.mark.parametrize("cuerpo", [{"id": "x"}, {"id": "x", "cuando": "mañana"}, {"id": "x", "cuando": 5}, [],
                                    {"id": "x", "cuando": "2099-01-02T10:00:00"}])
def test_programar_fecha_mala(web, cuerpo):
    assert web.post("/api/elegir/programar", json=cuerpo).status_code == 400


def test_un_pendiente_entra_en_el_calendario_y_el_script_lo_adopta(web, dav, con):  # noqa: F811
    assert web.post("/api/elegir/programar", json={"id": "lista:pend", "cuando": "2099-01-02"}).status_code == 200
    uid = next(u for u in dav.ics if u not in (dav.corto, dav.largo, dav.tema))
    assert str(tarea(dav, uid)["SUMMARY"]) == "📌 Jens Lekman - Other People"
    d = web.get("/api/elegir").get_json()
    assert "lista" not in d["modos"] and d["programadas"][0]["id"] == uid
    assert web.post("/api/elegir/programar", json={"id": "lista:pend", "cuando": "2099-01-03"}).status_code == 404
    assert pasar(con) == {"abierta": 4}
    assert estados(con)[uid] == "abierta"


def test_estados(web, dav, con):  # noqa: F811
    for uid, accion, estado in ((dav.corto, "empezar", "IN-PROCESS"), (dav.largo, "hecha", "COMPLETED"),
                                (dav.tema, "descartar", "CANCELLED")):
        assert web.post("/api/elegir/estado", json={"id": uid, "accion": accion}).status_code == 200
        assert str(tarea(dav, uid)["STATUS"]) == estado
    assert "COMPLETED" in tarea(dav, dav.largo)
    d = web.get("/api/elegir").get_json()
    assert [o["id"] for o in d["sonando"]] == [dav.corto] and ids(web.get("/api/elegir")) == {"lista:pend"}
    assert pasar(con) == {"abierta": 1, "hecha": 1, "descartada": 1}
    assert web.post("/api/elegir/estado", json={"id": dav.corto, "accion": "borrar"}).status_code == 400
    assert web.post("/api/elegir/estado", json={"id": "nada", "accion": "hecha"}).status_code == 404


def test_descartar_un_pendiente_no_vuelve(web, dav, con):  # noqa: F811
    web.post("/api/elegir/estado", json={"id": "lista:pend", "accion": "descartar"})
    pasar(con)
    for uid in [u for u in dav.ics if "Jens" in dav.ics[u]]:
        del dav.ics[uid]   # el script borra las cerradas al mes: la DB lo recuerda
    assert ids(web.get("/api/elegir?modo=lista")) == set()


def test_repartir(web, dav):  # noqa: F811
    r = web.post("/api/elegir/repartir", json={"dias": ["2099-01-01", "2099-01-02", "2099-01-03", "2099-01-04"]}).get_json()
    assert (r["puestos"], r["faltan"]) == (3, 1)   # la canción suelta no vale como disco del día
    d = web.get("/api/elegir").get_json()
    assert [o["programada"] for o in d["programadas"]] == ["2099-01-01", "2099-01-02", "2099-01-03"]
    assert ids(web.get("/api/elegir")) == {dav.tema}
    for malo in ({"dias": []}, {"dias": ["x"]}, {}, {"dias": [f"2099-01-{n:02}" for n in range(1, 20)]}):
        assert web.post("/api/elegir/repartir", json=malo).status_code == 400


def test_si_la_tarea_cambia_entretanto_se_relee(web, dav, monkeypatch):  # noqa: F811
    veces, dav_de_verdad = [], pe._dav

    def choca(metodo, url, **kw):
        veces.append(metodo)
        if len(veces) == 1:
            r = requests.Response()
            r.status_code = 412
            raise requests.HTTPError("http://usuario:clave@r", response=r)
        return dav_de_verdad(metodo, url, **kw)

    monkeypatch.setattr(pe, "_dav", choca)
    assert web.post("/api/elegir/programar", json={"id": dav.corto, "cuando": "2099-01-02"}).status_code == 200
    assert len(veces) == 2


def test_radicale_caido_no_enseña_la_url(web, monkeypatch):
    def caido(cal):
        raise requests.ConnectionError("http://usuario:clave@r")
    monkeypatch.setattr(pe.rc, "fetch_calendar_items", caido)
    r = web.get("/api/elegir")
    assert r.status_code == 502 and "clave" not in r.get_data(as_text=True)


def test_caratula(web, monkeypatch):
    monkeypatch.setattr(elegir.navidrome_client, "cover", lambda i: (b"jpg", "image/jpeg"))
    r = web.get("/api/elegir/caratula/corto")
    assert (r.data, r.mimetype) == (b"jpg", "image/jpeg")
    assert web.get("/api/elegir/caratula/a%20b").status_code == 404


def test_pagina(web):
    assert "¿Qué escucho?" in web.get("/elegir").get_data(as_text=True)
    assert 'href="/elegir"' in web.get("/").get_data(as_text=True)


# ── El calendario, con discos programados ───────────────────────────────

def programar(dav, uid, cuando):  # noqa: F811
    it = pe.leer_calendario()[uid]
    elegir.poner_dia(cuando)(it["todo"])
    dav.ics[uid] = it["cal"].to_ical().decode()


def test_programada_no_caduca_hasta_pasar_su_dia(dav, con):  # noqa: F811
    uid = dav.poner(disco(), hace=30)
    programar(dav, uid, (AHORA + timedelta(days=3)).date())
    assert pasar(con) == {"abierta": 1}
    assert pasar(con, ahora=AHORA + timedelta(days=16)) == {"abierta": 1}
    assert pasar(con, ahora=AHORA + timedelta(days=20)) == {"retirada": 1}


def test_programada_deja_su_hueco_pero_sigue_vetada(dav, con):  # noqa: F811
    uno, _ = dav.poner(disco()), dav.poner(disco("Actress", "Ghettoville"))
    programar(dav, uno, AHORA + timedelta(days=1))
    pasar(con)
    modos, artistas, vetadas = pe.historial(con, AHORA)
    assert modos == {"hilo": 1} and "burial" in artistas and ("burial", "untrue") in vetadas


def test_la_columna_nueva_entra_en_una_db_vieja(patched_db):
    c = patched_db.get_conn()
    c.execute("ALTER TABLE sugerencias DROP COLUMN programada")
    c.commit()
    c.close()
    assert "programada" in {r["name"] for r in patched_db.get_conn().execute("PRAGMA table_info(sugerencias)")}
