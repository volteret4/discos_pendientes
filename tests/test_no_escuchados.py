"""Listas mensuales de no escuchados por supergénero y su avance."""
import no_escuchados as ne

TAXONOMIA = [
    {"name": "Techno", "aliases": ["techno"], "subs": [{"name": "Acid Techno", "aliases": ["acid"]}]},
    {"name": "Rock", "aliases": [], "subs": [{"name": "Post-Punk", "aliases": ["postpunk"]}]},
    {"name": "Pop", "aliases": [], "subs": []},
]
MAPA = ne.mapa_supergeneros(TAXONOMIA)


def test_supergenero_por_nombre_alias_y_subgenero():
    assert ne.supergenero(["Acid"], MAPA) == "Techno"
    assert ne.supergenero(["post punk"], MAPA) == "Rock"
    assert ne.supergenero(["Post-Punk", "Pop", "Pop"], MAPA) == "Pop"


def test_supergenero_empate_gana_el_primero_y_texto_dentro():
    assert ne.supergenero(["Pop", "Techno"], MAPA) == "Pop"
    assert ne.supergenero(["Pop Rock"], MAPA) in {"Pop", "Rock"}
    assert ne.supergenero(["Jazz"], MAPA) == ne.OTROS
    assert ne.supergenero([], MAPA) == ne.OTROS


def test_listas_del_mes_solo_navidrome_y_ese_mes():
    discos = [
        {"id": "a", "artist": "B", "album": "x", "added": "2026-11-02T00:00:00Z", "genres": ["Acid"]},
        {"id": "b", "artist": "A", "album": "y", "added": "2026-11-01T00:00:00Z", "genres": ["Acid"]},
        {"id": None, "artist": "C", "album": "z", "added": "2026-11-03", "genres": ["Pop"]},  # solo qBittorrent
        {"id": "d", "artist": "D", "album": "w", "added": "2026-10-30", "genres": ["Pop"]},
        {"id": "e", "artist": "E", "album": "v", "added": None, "genres": []},
    ]
    canciones = {"a": [{"id": "a1", "path": "B/x/01.flac"}], "b": [{"id": "b1", "path": "A/y/01.flac"}]}
    listas = ne.listas_del_mes("2026-11", discos, lambda d, rutas: (ne.supergenero(d["genres"], MAPA), "etiquetas"),
                               canciones=canciones.__getitem__)
    assert list(listas) == ["2026-11 Techno"]
    assert listas["2026-11 Techno"] == [(discos[1], ["b1"]), (discos[0], ["a1"])]  # por fecha de alta


class _GenerosFalso(ne.Generos):
    def __init__(self):
        self.mapa = MAPA
        self.padres = {1: "Techno", 2: "Rock", 3: "Pop"}
        self.items = {ne.clave_carpeta("/mnt/NFS/moode/moode/A/Artista/(1999) Disco (Sello)"): {"id": 7, "genres": []},
                      ne.clave_carpeta("/mnt/NFS/moode/moode/G/Guardado/Disco"): {"id": 8, "genres": [{"id": 2, "name": "Rock"}]}}

    def _get(self, ruta):
        assert ruta == "/api/item/7"
        return {"proposals": [{"genre": {"id": 3}, "score": 1, "sources": ["lastfm"]},
                              {"genre": {"id": 1}, "score": 1, "sources": ["lastfm", "discogs"]}]}


def test_generos_orden_guardado_etiquetas_propuestas():
    g = _GenerosFalso()
    assert g.supergenero({"genres": ["Pop"]}, ["/music/G/Guardado/Disco/01.flac"]) == ("Rock", "generos")
    assert g.supergenero({"genres": ["Pop"]}, ["/music/A/Artista/(1999) Disco (Sello)/01.flac"]) == ("Pop", "etiquetas")
    assert g.supergenero({"genres": ["Electronic"]},
                         ["/music/a/ARTISTA/(1999) Disco (Sello)/Disc 1/01.flac"]) == ("Techno", "propuestas")
    assert g.supergenero({"genres": ["Electronic"]}, ["/music/O/Otro/Sitio/01.flac"]) == (ne.OTROS, "-")


def test_avance_playlist():
    indice = {"tracks": {("artista", "uno"): (1, 1, 1)}, "albums": {("otro", "disco b"): (1, 1, 1)}}
    canciones = [
        {"id": "1", "albumId": "A", "album": "Disco A", "artist": "Artista", "title": "Uno", "duration": 100},
        {"id": "2", "albumId": "A", "album": "Disco A", "artist": "Artista", "title": "Dos", "duration": 100},
        {"id": "3", "albumId": "B", "album": "Disco B", "artist": "Otro", "title": "Tres", "duration": 50},
        {"id": "4", "albumId": "C", "album": "Disco C", "artist": "Nadie", "title": "Cuatro", "duration": 50},
    ]
    assert ne.avance_playlist(canciones, indice) == {
        "discos": 3, "discos_escuchados": 2, "canciones": 4, "canciones_escuchadas": 2, "duracion": 300,
        "primera_sin_escuchar": 1}
