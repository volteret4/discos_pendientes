# discos_pendientes

## Arquitectura

- `radicale_client.py` — lectura de VTODOs de Radicale por HTTP crudo
  (`REPORT` + XML), sin el paquete `caldav`. Mismo patrón que
  `services/dieta_sonora/estadisticas/albums_log/{airsonic,qbittorrent}_checker.py`.
- `radicale_writer.py` — **v2 sí escribe en Radicale**, pero solo
  `SUMMARY`/`DESCRIPTION` de `VEVENT` en `RELEASE_CALENDAR_NAME` (el
  calendario **"discos"**, hermano de `CALENDAR_TASKS` -- el mismo
  calendario que `dieta_sonora` conoce como `CALENDAR_NAME`; se usa un
  nombre de variable distinto aquí porque el `.env` raíz del monorepo ya
  reutiliza el nombre "CALENDAR_NAME" para un calendario *diferente*
  -- **"Discos descargados"**, ver más abajo -- en otras secciones,
  colisión preexistente que causó que el primer despliegue resolviera al
  calendario equivocado hasta renombrar la variable), nunca `STATUS` de
  ningún `VTODO` (ver más abajo por qué). `mark_downloaded(artist, album,
  download_date, events=None)` busca el `VEVENT` del lanzamiento por
  `(artist_norm, album_norm)` y le cambia el icono (💿/📀/🎵 → 💾) + añade
  `💾 Descargado: YYYY-MM-DD` a su `DESCRIPTION`. `events` opcional para
  reutilizar un `fetch_release_events()` ya hecho en vez de repetir el
  `REPORT` completo del calendario por cada llamada (ver
  `sync_release_calendar()` más abajo). PUT idempotente por `href` (sin
  `If-Match`/ETag — mismo patrón simple que
  `services/bot_conciertos/apis/radicale.py::push_ics_event()`).
  **Cuidado con la URL**: `RADICALE_URL` ya incluye el path base (ej.
  ".../pollo") y el `href` que devuelve el `REPORT` es ya una ruta
  absoluta que también empieza por ese mismo path -- concatenarlos tal
  cual duplica el prefijo (bug real visto en producción: 403). Se usa
  solo el origin (scheme+host) de `RADICALE_URL` + `href`.
- `airsonic_client.py` / `qbittorrent_client.py` — comprobación "¿ya
  descargado?", adaptados de los mismos checker scripts de arriba.
  `QB_HOST=host.docker.internal` (con `extra_hosts` en docker-compose) es
  obligatorio dentro de un contenedor — `QB_HOST=localhost` del `.env`
  apunta al propio contenedor, no al host donde corre qBittorrent.
- `enrich.py` — `musica_local.sqlite` (biblioteca propia) primero, si el
  álbum no está ahí (lo normal para un pendiente), Last.fm + Wikipedia +
  MusicBrainz en vivo. Adaptado de `services/yt_playlists/enrich_info.py`
  (ahí resolvían canción→álbum; aquí ya se conoce el álbum directamente
  desde el `SUMMARY` del VTODO, así que es más simple). Solo se cachea en
  la tabla `enrichment` el camino "live" — el camino "local_db" es
  instantáneo y se recalcula siempre.
- `staleness.py` — copiado de `services/discos_olvidados` (retirado; su
  web se fusionó aquí). Cruza `musica_local.sqlite` con `lastfm_stats.db`
  (última escucha por álbum/artista) y con `music.db` de `trasvase`
  (`collection=2` = backup de qBittorrent), en caché de proceso
  (`POST /api/catalog/staleness/refresh` lo recalcula). Alimenta las
  columnas "Sin escuchar"/"qBittorrent" del Catálogo y la pestaña
  Artistas. Filtrar u ordenar por esas columnas pasa el catálogo a modo
  en memoria (no se puede en SQL: viven en otras BDs).
- `db.py` — `discos_pendientes.db` propia (`tasks`/`pending_status`/
  `release_marks`/`enrichment`) + conexión de solo lectura a
  `musica_local.sqlite` con `immutable=1` en la URI (mismo problema de
  bind-mount `:ro` ya documentado en `lastfm_explorer`/`yt_playlists`).
- `sync.py` — `sync_tasks()` (barato, solo CalDAV), `sync_downloaded_status()`
  (caro, Airsonic+qBittorrent en vivo), `sync_enrichment()` y
  `sync_release_calendar()` se sincronizan por separado — patrón
  "backfill completo + incremental" ya usado en
  `lastfm_explorer`/`yt_playlists`.
- `server.py` — Flask, una plantilla HTML con dos pestañas (Pendientes /
  Catálogo) y panel lateral flotante compartido, mismo patrón visual que
  el resto de servicios del monorepo.
- `navidrome_client.py` — Subsonic de Navidrome con `NAVIDROME_USER`:
  biblioteca y playlists (ver "Pestañas Sin escuchas / Escuchados").
- `listens.py` — cruza `musica_local.sqlite` con los scrobbles de
  Last.fm (`lastfm_stats.db`, esquema `artists`/`albums`/`scrobbles` ya
  documentado en `services/discos_olvidados/staleness.py`) para sacar,
  por álbum, su primera escucha (`compute_album_first_listens`,
  `MIN(ts)`) y, por artista, su serie mensual de escuchas desde la
  primera (`artist_timeline`, usada por el gráfico de la pestaña
  Catálogo).

## "Primera escucha" y gráfico de escuchas (pestaña Catálogo)

La columna "Primera escucha" y el gráfico lineal al pulsar el nombre de
la banda viven en dos sitios distintos a propósito:

- **Columna "Primera escucha" (por álbum)**: se cachea en la tabla
  propia `album_first_listen` (`artist_norm`/`album_norm` → `first_ts`),
  recalculada entera en cada `sync.py` (`sync_album_first_listens()`,
  sin staleness -- es un cruce SQLite→SQLite sin red, barato). Se cachea
  porque `/api/catalog/search` ya lee de `musica_local.sqlite` (otra
  conexión sqlite distinta) y cruzar ahí mismo con `lastfm_stats.db` fila
  a fila en cada búsqueda sería lento; `_fetch_first_listens()` en
  `server.py` hace el merge en Python para la página actual (no hay
  `JOIN` SQL posible entre dos ficheros sqlite distintos sin `ATTACH`).
  **Por eso esta columna no es ordenable** (`sort=`) -- vive en una base
  de datos distinta a la que ordena el resto de columnas del catálogo.

### Falso negativo real y frecuente (~42% de los álbumes) → fallback a nivel de artista

El match de esta columna exige que algún scrobble tenga el **tag de
álbum exacto** (`lastfm_stats.db` `albums.name`, normalizado) igual al
nombre del álbum en `musica_local.sqlite`. En producción eso falla para
el ~42% de los álbumes -- no por casos raros, sino por motivo muy
corriente: reediciones/ediciones especiales con nombre distinto al tag
real con el que se scrobbleó en su día, "..." vs "…" (visto en Sigur
Rós: `Takk...` y `Takk…` son dos álbumes *distintos* dentro de
`lastfm_stats.db`), recopilatorios, etc. Sin más, esos álbumes salían
como "nunca escuchados" en la tabla aunque la banda sí tuviera scrobbles
-- bug real reportado por el usuario con Sigur Rós (`ÁTTA`/`Ágætis
byrjun`/`Valtari` sí machean por tag exacto, pero `Kveikur`, `22° Lunar
Halo`, `( ) 20th Anniversary Edition`, `Odin's Raven Magic` y `Sigur Rós
Presents Liminal Sleep` no, pese a que el artista tiene 61 scrobbles).

A propósito **no se intenta arreglar con fuzzy matching** (mismo motivo
ya documentado en `services/discos_olvidados/CLAUDE.md`: si hay muchos
falsos positivos mejor revisarlo con el usuario antes de complicar el
matching). En su lugar, `artist_first_listen` (tabla propia,
`sync_artist_first_listens()`/`listens.compute_artist_first_listens()`)
cachea la primera escucha **del artista en general** (cualquier
scrobble, sin exigir álbum), y la UI la usa como fallback visualmente
distinto: cuando no hay match exacto de álbum pero sí hay dato de
artista, la celda muestra `~ fecha` en gris con un tooltip explicando
que es aproximado (`renderFirstListened()` en `server.py`) -- así se
distingue "nunca escuchado (de verdad)" de "escuchado, pero no bajo
este tag de álbum exacto", en vez de dejarlo todo en blanco por igual.
- **Gráfico de escuchas (por banda, `/api/catalog/artist_listens`)**: se
  calcula en vivo contra `lastfm_stats.db` en cada clic (acción poco
  frecuente, una sola query agregada por mes) -- no se cachea. Pulsar el
  nombre del artista en la tabla del catálogo abre este gráfico en el
  panel lateral en vez de filtrar por ese artista (ese filtro rápido
  sigue existiendo para Sello/Género).

Requiere montar el volumen `lastfm_data:ro` (el mismo que ya usan
`discos_olvidados`/`lastfm_explorer`) con `LASTFM_DB=/data/lastfm_stats.db`
-- ver `docker-compose.yml` del monorepo (`tumtumpa`), servicio
`discos-pendientes`.

## Pestañas Sin escuchas / Escuchados y playlists (Navidrome)

Biblioteca de **`NAVIDROME_USER`** cruzada con todos los scrobbles
(`lastfm_stats.db` ya une Last.fm y ListenBrainz). `sync.sync_library()` la
vuelca entera en `library_albums` (cron diario o botón "Actualizar desde
Navidrome"); si Navidrome falla se conservan los datos anteriores.

**Por qué un usuario propio y no `AIRSONIC_USER`**: en producción ese es
`admin`, que ve también la biblioteca `mixxx` (5.869 álbumes frente a los
4.185 de `music`, que solo tiene `music` y `temp`), y además una playlist
pertenece a quien la crea.

**Cuándo un álbum cuenta como escuchado** (`listens.match_album`):

- `match_kind='album'`: scrobbles con su tag de álbum, mirando también el
  artista de cada canción (en un "Various Artists" el scrobble va a nombre
  del artista de la pista).
- `match_kind='tracks'`: sin tag, pero al menos `LISTENED_TRACK_RATIO` (50%)
  de sus pistas tienen scrobbles. Recupera reediciones ("Bad Moon Rising",
  11/12) sin dar por oído un disco por una pista suelta ("MCMXC a.D.", 1/7,
  que se queda en Sin escuchas con "1 / 7" en Pistas sueltas). La UI lo marca
  con "~" porque una pista pudo sonar desde otro disco.

Sigue siendo igualdad exacta tras `listen_key()`, no fuzzy matching (ver el
falso negativo del ~42% más arriba). Un álbum sin ninguna coincidencia aún
puede ser falso negativo si el título de la pista difiere.

**Playlists**: añade álbumes enteros en orden, sin repetir canciones ya
presentes, así que reintentar es seguro. Solo se ofrecen las playlists del
propio usuario, porque Subsonic no deja modificar las ajenas.

`navidrome_client.py` va siempre por POST con token+salt: las credenciales no
aparecen en URLs y los errores no arrastran la petición.

## Pestaña Nunca escuchados (Navidrome + qBittorrent)

Más estricta que Sin escuchas: un disco sale solo si no tiene scrobbles con
su tag ni **una sola** pista escuchada (`match_kind IS NULL AND
tracks_heard = 0`). `server._unheard_albums()` junta `library_albums` y
`torrent_albums` por `listen_key(artista, álbum)` y descarta el grupo si
cualquiera de sus copias tiene escuchas; la fecha es la más antigua de las
dos y el `id` (para playlists) el de Navidrome. Los discos que solo están en
qBittorrent no se pueden seleccionar.

`sync.sync_torrents()` llena `torrent_albums`:

- Discos: `music.db` de trasvase, `collection = 2` (artista/álbum de las
  etiquetas, mejor que el nombre del torrent). Su `path` se pasa a relativo
  con `TRASVASE_COLLECTION_2`.
- Fecha y pistas: API de qBittorrent (`qbittorrent_client.torrent_file_index`,
  ~17 s para ~6.100 torrents). Rutas relativas a `QB_DOWNLOADS_PATH`; la
  fecha es la del torrent cuya carpeta contiene la del disco (vale para
  discografías con un disco por subcarpeta).
- Títulos: del nombre de fichero sin número de pista
  (`listens.titles_from_filename`); con " - " se prueba también
  "Artista - Título" (recopilatorios).
- ~140 carpetas no están en ningún torrent (borrados de qBittorrent): sin
  fecha ni pistas, solo se cruzan por el tag del álbum.

Filtro y columna «En Mix»: `mix.py` copia `norm`/`artist_match`/
`album_match` de `services/ya_lo_tengo/app.py` y cuenta temas de
`library.db` de mixxx_info (`MIXXX_DB`) igual que su icono M, para que
filtro e icono digan lo mismo; si se cambia el criterio allí, cambiarlo
aquí. Es por subcadena (más laxo que `listen_key`): "Kick iii" casa con
"Kick iiii". Sin `library.db` montada, `mix` es `None` ("?" en la UI) y el
filtro «Con temas en Mix» no devuelve nada. El resultado de
`_unheard_albums()` se cachea en memoria hasta que cambie un sync o el
mtime de `library.db` (el cruce tarda ~0,7 s).

**Géneros** (`server._add_genres`): el texto del disco (Navidrome: su
`genre`; qBittorrent: el de trasvase) se parte por `; , / |` y se unifica
sin distinguir mayúsculas, con la grafía más frecuente. Sin género, hasta 3
del artista en `lastfm_stats.db` (`artist_genres`, MusicBrainz) con
`genre_from_artist`. El filtro es por cualquiera de los elegidos;
`genre_counts` se calcula con el resto de filtros pero sin el de géneros.

**Playlists en carpeta**: el Navidrome de producción es un fork con
carpetas de playlists por usuario (`getPlaylistFolders`,
`createPlaylistFolder`, `updatePlaylist` con `folderId`, las mismas que
`~/Scripts/Musica/playlists/navidrome/sync_mix_playlists.py` de pepecono).
Desde Nunca escuchados la barra pide `?folder=unheard` (solo lista las
playlists de esa carpeta) y manda `"folder": "unheard"`: la nueva se archiva
en `UNHEARD_PLAYLIST_FOLDER`, creándola si falta. Si el servidor no tiene
carpetas la playlist se crea igual y se avisa. Los discos solo de
qBittorrent no tienen id de Navidrome y no se pueden seleccionar;
`?ids_only=1` de `/api/unheard` da los ids de todo el filtro (máximo
`MAX_ALBUMS_PER_ADD` = 500 por envío).

Un título de pista igual a otra canción ya escuchada del mismo artista
cuenta como escuchada aunque sea de otro disco: el error va hacia no
mostrar el disco, no hacia mostrar uno oído.

## Playlists mensuales de no escuchados (no_escuchados.py)

- Mes = fecha de alta del grupo de Nunca escuchados (`added`, la más antigua entre Navidrome y qBittorrent);
  solo los que tienen id de Navidrome. 2026-10 tiene ~855 discos porque la biblioteca se volvió a dar de
  alta ese mes.
- Supergénero con generos (`GENEROS_URL`; el contenedor no está en su red, se llega por el host). El cruce
  disco ↔ carpeta de generos es **por ruta real**: el reproductor «discos_pendientes [python-requests]» del
  usuario `music` tiene «Informar ruta real» activado en Navidrome (Reproductores). Sin eso el API de
  Subsonic da una ruta inventada con las etiquetas (`Artista/Disco/pista`) y no casa con nada. Si se borra
  ese reproductor en Navidrome, hay que volver a activarlo. Las propuestas de generos van en vivo (~3 s por
  disco), por eso el trabajo es mensual y no en `sync.py`.
- Repetir un mes solo añade canciones que falten; nunca quita las escuchadas (el avance las necesita).
- El avance (`/api/no-escuchados/avance`) se cachea 10 min en memoria (`AVANCE_TTL`).

## Calendario «Para escuchar» (para_escuchar.py)

- **Calendario propio** (`SUGGEST_CALENDAR`): lo crea el script y es el único en el que este servicio escribe VTODO
  y su `STATUS`. Solo toca tareas con la propiedad `X-PARA-ESCUCHAR` (JSON en base64 con las claves del disco); las que se
  añadan a mano se ignoran. Completar aquí no completa la tarea de discos_pendientes (ver el apartado siguiente).
- **El calendario manda, la tabla `sugerencias` recuerda.** Con la DB nueva se rellena desde el calendario. Si
  falta una tarea que estaba abierta es que se borró (`descartada`, para siempre), salvo que no quede ninguna:
  entonces se ha recreado el calendario y pasan a `retirada`.
- **Aptos** (`apto`): sin temas en Mix (`mix.MixCounter`, el criterio del icono M) y menos de `MAX_VUELTAS` (1,5)
  escuchas por pista. Las ediciones de un disco se juntan con `clave_album`; manda la más oída. Sin `library.db`
  de Mix el script para con código 1. Las elegidas se comprueban además pista a pista (`comprobada`): un tema puede
  estar en Mix con otro álbum, y los `playCount` de Navidrome van al día (lastfm_stats.db, con un día de retraso).
  De los discos que solo están en qBittorrent no se saben los títulos: ahí solo vale el cruce por disco.
- **Sellos** (`Sellos`): etiqueta del disco → trasvase → `label_catalog` de Discogs; ~55 % de los no oídos tienen
  sello. La afinidad sale de los temas en Mix y las escuchas. Fuera las multinacionales: `MULTIS` o una matriz que
  lo sea (`parent_label`/`discogs_parent`); `SUGGEST_LABELS` se salta ese filtro.
- **Parecido sonoro**: `getSimilarSongs` de Navidrome, que en producción responde AudioMuse (no hacen falta sus
  credenciales). ~5 s por semilla, 12 semillas, en caché 30 días (`parecidas`). Solo se pide si faltan
  sugerencias de «hilo» o «raro».
- **Raro** exige cambiar de familia (`familias`: electrónica / rock y pop / soul, jazz y hip hop / mundo), con la
  taxonomía de generos; si no responde, por las palabras del género.
- **Dieta** (`modo_dieta`): disco de este año o el pasado (`SUGGEST_RECENT_YEARS`) de un artista favorito que no esté
  sonando estos días, con todos sus estilos por debajo de `MAX_CUOTA` (20 %) de las escuchas recientes. Los estilos
  (`_ESTILOS`) son más finos que las familias de «raro»: ambient tras techno ya es variar. El año es el de la etiqueta:
  las reediciones solo se descartan si el título lo dice. Sin género conocido, no sale.
- **Variedad** (`elegir`): al azar entre las 40 mejores, con peso nota². Un artista solo sale una vez en todo el
  calendario; un sello, una vez en su modo; y en «raro» y «dieta», dos como mucho por la misma escucha o estilo.

## Página «Elegir» (elegir.py, templates/elegir.html)

- **Sin datos propios**: lee el calendario «Para escuchar» en directo en cada petición y escribe en él con `If-Match`
  (si choca, relee y repite una vez). La tabla `sugerencias` la sigue poniendo al día solo `para_escuchar.py`.
- **Programar = `DUE`** (sin `DTSTART`): fecha sola, o con hora en UTC. El contenedor no sabe la zona horaria, así que
  «hoy», los días libres y las horas los calcula el navegador.
- **Lo programado no ocupa hueco** del cupo por modo (`historial`), para que siempre haya donde escoger, y no caduca
  hasta `ROTATE_DAYS` después de su día (`revisar`). Vale igual si la fecha se pone desde una app de tareas.
- **Modo `lista`** (📌): un disco de discos_pendientes solo entra en el calendario cuando se programa, empieza o cierra
  desde aquí (`_crear`). No está en `ORDEN`: el script no lo rellena. La tarea original no se toca.
- **Escuchar** pone `IN-PROCESS`: no caduca y sale en «Empezados» hasta que se oiga medio disco.
- **Cachés de proceso** (`_recordar`): duraciones de Navidrome 1 h, biblioteca y pendientes 15 min, taxonomía 24 h.
  Lo que sale vacío solo se recuerda un minuto.
- Las canciones sueltas de «raro» pasan cualquier filtro de tiempo, pero «Repartir» no las usa.

## Por qué nunca se toca STATUS de VTODO

`services/dieta_sonora/estadisticas/albums_log/cal_to_estadisticas.py` ya
usa `VTODO STATUS=COMPLETED` en `CALENDAR_TASKS` para marcar "escuchado"
(vía scrobbles de Last.fm). Si este servicio también escribiera
`STATUS=COMPLETED` para "ya descargado" pisaría esa semántica ya
establecida. Lo único que se escribe en Radicale es `SUMMARY`/
`DESCRIPTION` del `VEVENT` de lanzamiento en el calendario "discos"
(`RELEASE_CALENDAR_NAME`), nunca el `VTODO` de `CALENDAR_TASKS`.

## El icono de "descargado" (radicale_writer.py)

No es un campo especial de iCal (no hay `CATEGORIES`/`COLOR` en uso en
estos datos) — es un emoji literal al principio del `SUMMARY` del
`VEVENT`, ej. `SUMMARY:💿 Cypress Hill - Dios Bendiga`. Ese convenio
(💿 Album / 📀 EP / 🎵 Single, visto en
`services/bot_conciertos/handlers/artist_handlers.py`) ya existía en los
datos de producción antes de esta feature — el script original que creó
esos VEVENT con icono no está en ningún repo conocido (no hace falta
encontrarlo). `radicale_writer._replace_icon()` reutiliza
`radicale_client._strip_emojis()` para quitar cualquier icono existente
y anteponer `💾`, así que funciona igual haya o no un icono previo.

## sync_release_calendar(): por qué no basta con la lista de pendientes

Primer diseño (equivocado): marcar el icono solo cuando un álbum de la
lista de "discos_pendientes" (`tasks`/`pending_status`, `CALENDAR_TASKS`)
pasaba a estar descargado. **Un álbum puede descargarse sin haber pasado
nunca por esa lista** — ej. Bonobo/FKJ, comprados directamente al salir,
nunca llegaron a ser tarea VTODO — así que ese diseño se quedaba corto:
la mayoría de descargas reales del calendario "discos" no se marcaban.

`sync_release_calendar()` corrige esto recorriendo directamente **todo**
el calendario "discos" (vía `radicale_writer.fetch_release_events()`,
669 VEVENT en producción) y comprobando cada uno contra Airsonic/
qBittorrent, sin pasar por `tasks`/`pending_status` en absoluto. Tiene su
propia tabla, `release_marks` (indexada por UID de VEVENT, no por
artista/álbum), para no repetir el chequeo de Airsonic contra el mismo
VEVENT en cada sync una vez confirmado que sigue sin descargar
(`stale_only=True`, mismo patrón de 24h que `sync_downloaded_status()`)
o una vez ya marcado (`radicale_marked_at IS NOT NULL` → se salta sin
comprobar nada).

**Solo ~126 de 669 lanzamientos del calendario están descargados** en
producción a fecha de esta feature — la mayoría son lanzamientos futuros
o que aún no se han comprado. Normal, no es un fallo.

**Eficiencia**: `fetch_release_events()` (un `REPORT` completo del
calendario) se hace **una vez** por ejecución de `sync_release_calendar()`
y se reutiliza para los cientos de comprobaciones — pasarlo por `events=`
a `mark_downloaded()` evita repetir el `REPORT` por cada álbum candidato
(bug de rendimiento real: la primera versión sin este cache tardaba
~10 minutos en comprobar 348 candidatos; con el cache, ~1.5s).

`sync.py --release-calendar [--dry-run]` fuerza una pasada completa
(`stale_only=False`) a mano — usar `--dry-run` primero para ver cuántos
se marcarían sin escribir nada. El cron diario ya incluye
`sync_release_calendar(stale_only=True)` en la pasada incremental
normal, así que no hace falta correrlo a mano salvo la primera vez
(backfill histórico) o para forzar un recheck completo.

## Los tres calendarios de Radicale relevantes

Bajo el mismo `RADICALE_URL`, tres calendarios **hermanos** (no uno
anidado en el otro) que es fácil confundir por nombre parecido:

| Variable                | Displayname en Radicale | UID                                   | Uso aquí |
|--------------------------|--------------------------|-----------------------------------------|----------|
| `RELEASE_CALENDAR_NAME`  | **discos**               | `<uid de tu calendario>` | VEVENT de lanzamientos — el que lleva el icono 💿/📀/🎵→💾. El mismo que `dieta_sonora` conoce como `CALENDAR_NAME`. |
| `CALENDAR_TASKS`         | discos_pendientes        | `<uid de tu calendario>` | VTODO de la lista de pendientes — el que sí se usa para `tasks`/`pending_status`. |
| *(no usado aquí)*        | Discos descargados       | `<uid de tu calendario>` | Calendario **distinto**, usado por otra parte de `dieta_sonora` — **no** confundir con "discos". Es la fuente de la colisión de nombre de variable "CALENDAR_NAME" en el `.env` raíz (ver arriba). |

Si en el futuro algo deja de funcionar y "el icono no cambia" o "cambia
en el calendario equivocado", lo primero es verificar con un `PROPFIND`
a `RADICALE_URL/` (displayname de cada UID) qué calendario es cuál —
los tres tienen nombres fácilmente confundibles entre sí.
