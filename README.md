# discos_pendientes

Web para gestionar los discos pendientes de escuchar/comprar: muestra las
tareas del calendario "discos pendientes" de Radicale, comprueba si cada
álbum ya está descargado (Airsonic / qBittorrent) para poder filtrar por
ese estado, y enriquece cada álbum con info de Last.fm, Wikipedia y de la
biblioteca propia (`musica_local.sqlite`, la base de music-fuzzy). También
permite buscar/navegar la colección propia por género, sello, año y
artista. Parte de [tumtumpa](https://github.com/volteret4/tumtumpa-web).

**[Instalación](#instalación)** · **[Uso](#uso)** · [Documentación](https://volteret4.github.io/docs/proyectos/discos_pendientes/)

## Cómo funciona

- **Pendientes**: lee el calendario de tareas de Radicale (`VTODO`,
  `SUMMARY` en formato "Artista - Álbum") por HTTP crudo (`REPORT`), sin
  el paquete `caldav`. Por cada pendiente, comprueba si ya está en
  Airsonic (`search3`) o en qBittorrent (nombre de torrent), y cachea el
  resultado en una DB propia — no se repite en cada carga de página.
- **Enriquecimiento**: `musica_local.sqlite` primero (instantáneo, sin
  red) — si el álbum aún no está en la biblioteca propia (lo normal para
  un pendiente), Last.fm + Wikipedia + MusicBrainz en vivo, cacheado.
- **Catálogo**: búsqueda/filtro por género, sello, año y artista sobre la
  tabla `albums` de `musica_local.sqlite` (la colección que ya se posee).
- **Marcado en Radicale al descargar**: `sync_release_calendar()` recorre
  **todo** el calendario de lanzamientos ("discos", `RELEASE_CALENDAR_NAME`)
  — no solo los álbumes que llegaron a ser tarea VTODO en la lista de
  pendientes — y a cada `VEVENT` ya descargado (Airsonic/qBittorrent) le
  cambia el icono (💿/📀/🎵 → 💾) y añade la fecha de descarga a su
  `DESCRIPTION`. Un álbum puede descargarse sin haber pasado nunca por la
  lista de pendientes (ej. comprado directamente al salir) y aun así se
  marca. No toca `STATUS` de ningún `VTODO` en `CALENDAR_TASKS`
  (colisionaría con el uso que ya hace `dieta_sonora` de
  `STATUS=COMPLETED` en ese calendario para marcar "escuchado"). Ver
  `CLAUDE.md` para la tabla de los tres calendarios de Radicale
  involucrados (fácil confundirlos por nombre parecido).

- **Nunca escuchados**: discos de Navidrome y de la carpeta de qBittorrent
  sin **ni una sola pista** en los scrobbles (Last.fm + ListenBrainz,
  `lastfm_stats.db`). Filtro por fuente (Navidrome, qBittorrent, solo uno de
  los dos) y orden por fecha de alta (en qBittorrent, la de añadido del
  torrent). Los discos de qBittorrent salen de `music.db` de trasvase
  (colección 2) y sus pistas, de los nombres de fichero que da la API.
  Filtro «Mix» (con / sin temas en la carpeta Mix, según `library.db` de
  mixxx_info, el mismo criterio que el icono M de ya_lo_tengo).
  Filtro de géneros con recuento (se pueden elegir varios: vale cualquiera);
  los discos sin género usan los del artista (MusicBrainz, de
  `lastfm_stats.db`), marcados con «~». Las playlists nuevas que se crean
  desde esta pestaña van a la carpeta «No escuchados» de Navidrome
  (`UNHEARD_PLAYLIST_FOLDER`; necesita el fork con carpetas de playlists), y
  «Seleccionar todos los del filtro» marca de golpe los que están en Navidrome.

- **Playlists mensuales de no escuchados** (`no_escuchados.py`): el día 1, los discos de Nunca escuchados
  que están en Navidrome y se dieron de alta el mes anterior van a `No escuchados/AAAA-MM/AAAA-MM
  Supergénero`, como las de «Mensuales» (que llevan todo lo descargado, escuchado o no). El supergénero sale
  del servicio generos: lo guardado para la carpeta del disco, si no sus etiquetas con la taxonomía, si no
  las propuestas de generos, y si no «Otros». Repetir un mes solo añade lo que falte. A mano:
  `docker compose exec discos-pendientes python3 no_escuchados.py --mes AAAA-MM [--dry-run]`.
  `GET /api/no-escuchados/avance` da por mes y playlist cuántos discos y canciones tienen ya scrobble y la
  primera canción sin escuchar (lo usa el menú de música de la máquina de juegos).

- **Calendario «Para escuchar»** (`para_escuchar.py`, cada hora): un calendario de tareas en Radicale con 25
  sugerencias de discos que ya están en casa, 5 por modo: ❤️ artista favorito, 🏷️ sello favorito (solo
  independientes), 🌊 sigue el hilo (parecido a lo de estos días: artista, afines, géneros y sonido con AudioMuse),
  🥗 dieta variada (discos de este año o el pasado, sin oír, de artistas favoritos y de estilos que casi no han sonado
  estos días) y 🎲 detallito raro (una canción que suena cerca de lo que escuchas pero viene de otro mundo, o un disco en el
  que alguien se sale de lo suyo). Cada tarea explica por qué. Nunca sale nada con temas en Mix ni oído dos veces.
  Se completa sola al escuchar la mitad del disco (o la canción); si la completas a mano, tampoco vuelve; si la
  borras o la cancelas, queda descartada; y si pasa 14 días sin tocarla, deja sitio a otra. Probar sin escribir
  nada: `docker compose exec discos-pendientes python3 para_escuchar.py --dry-run --top 20`.

- **Elegir** (`/elegir`): tres propuestas de sitios distintos para decidir el próximo disco. Se filtran por el tiempo que
  tienes, el estilo que apetece y de dónde salen: el calendario «Para escuchar» o la lista de pendientes (solo lo que
  está en Navidrome, sin oír y sin temas en Mix). Cada una se puede abrir en Navidrome, programar para un día (con
  hora o sin ella), marcar como oída o descartar. «Repartir la semana» pone un disco en cada día libre de los
  próximos siete. Lo programado es la fecha de vencimiento de la tarea en Radicale, así que se ve y se cambia
  también desde cualquier app de tareas, y se completa solo al escuchar medio disco.

## Variables de entorno

```bash
RADICALE_URL=https://radicale.example.org/pollo/
RADICALE_USERNAME=...
RADICALE_PW=...
RADICALE_CALENDAR=            # vacío si los calendarios cuelgan directo de RADICALE_URL
CALENDAR_TASKS=...            # UID del calendario de VTODOs "discos pendientes"
RELEASE_CALENDAR_NAME=...     # UID del calendario de VEVENTs de lanzamientos (el mismo que dieta_sonora
                               # conoce como CALENDAR_NAME -- nombre distinto aquí a propósito, ver CLAUDE.md)
AIRSONIC_URL=...
AIRSONIC_USER=...
AIRSONIC_PASS=...
AIRSONIC_API_VERSION=1.15.0
# Pestañas Sin escuchas / Escuchados y playlists: usuario de escucha de Navidrome.
# NAVIDROME_URL es opcional (por defecto AIRSONIC_URL).
NAVIDROME_USER=music
NAVIDROME_PASS=...
QB_HOST=host.docker.internal  # NO localhost dentro de un contenedor
QB_PORT=8080
QB_USER=...
QB_PASS=...
QB_DOWNLOADS_PATH=/downloads  # carpeta de descargas tal como la ve qBittorrent
TRASVASE_DB=/trasvase.db      # music.db de trasvase (colección 2 = carpeta de qBittorrent)
TRASVASE_COLLECTION_2=/mnt/music/coleccion2  # esa misma carpeta en las rutas de music.db
MIXXX_DB=/mixxx/library.db  # library.db de mixxx_info (filtro «Mix»; opcional)
UNHEARD_PLAYLIST_FOLDER=No escuchados  # carpeta de playlists de Nunca escuchados
GENEROS_URL=http://host.docker.internal:8785  # servicio generos (supergéneros de las playlists mensuales)
SUGGEST_LABELS=Sello A;Sello B       # «Para escuchar»: sellos con prioridad (además de los que se deducen), con «;»
SUGGEST_LABELS_NO=            # sellos que no se sugieren nunca
SUGGEST_ARTISTS=Artista A;Artista B   # artistas con prioridad
SUGGEST_PER_MODE=5            # sugerencias abiertas por modo
SUGGEST_RECENT_YEARS=1        # «Dieta variada»: años hacia atrás además del actual
SUGGEST_ROTATE_DAYS=14        # días sin tocar una antes de cambiarla
SUGGEST_COOLDOWN_DAYS=60      # días hasta que una cambiada puede volver
SUGGEST_CALENDAR=para_escuchar        # se crea solo
NAVIDROME_WEB_URL=            # URL de Navidrome para el enlace de cada tarea (por defecto, NAVIDROME_URL)
LASTFM_API_KEY=...
DB_PATH=/app/discos_pendientes.db
MUSICA_LOCAL_DB=/musica_local.sqlite
PORT=5000
```

## Uso

La web tiene la lista de pendientes, el catálogo de tu colección, los discos nunca escuchados y **Elegir** (`/elegir`), que propone tres discos para ahora. Los datos se actualizan solos cada noche.

Sin Docker, desde la terminal:

```bash
pip install -r requirements.txt
python3 sync.py --all      # backfill completo (tareas + descargas + enriquecimiento + calendario de lanzamientos)
python3 sync.py            # incremental (job diario en producción, incluye sync_release_calendar)
python3 sync.py --release-calendar --dry-run  # cuenta cuántos VEVENT del calendario "discos" se marcarían
python3 sync.py --release-calendar            # fuerza una pasada completa del calendario "discos" (backfill histórico)
python3 server.py          # web en 0.0.0.0:5000
```

## Tests

```bash
pip install -r requirements.txt pytest
pytest tests/ -v
```

Fixtures: XML de CalDAV sintético (VTODOs con emoji, sin `DTSTART`, ya
`COMPLETED`), Airsonic/qBittorrent mockeados, `musica_local.sqlite`
sintética con el directorio en solo lectura (reproduce el bind-mount
`:ro` real de Docker).

## Instalación

```bash
git clone https://github.com/volteret4/discos_pendientes.git && cd discos_pendientes && cp .env.example .env
```

Rellena `.env` (credenciales y carpetas de tu equipo) y arranca:

```bash
docker compose up -d --build
```

Se abre en <http://localhost:8773>.

Los datos que genera (bases, cachés) se quedan en esta misma carpeta, fuera de git.

## Actualizaciones automáticas

El `docker-compose.yml` trae su propia [Ofelia](https://github.com/mcuadros/ofelia), que lanza dentro del contenedor los mismos trabajos y a las mismas horas que en tumtumpa (formato con segundos: `seg min hora día mes día-semana`, hora de `TZ`, por defecto Europe/Madrid):

| Trabajo | Cuándo | Qué lanza |
|---|---|---|
| `discos-pendientes-daily` | `0 40 0 * * *` | `python3 sync.py` |
| `discos-pendientes-no-escuchados` | `0 0 7 1 * *` | `python3 no_escuchados.py` (playlists del mes anterior) |

Para cambiar una hora, edita su etiqueta `ofelia.job-exec.<trabajo>.schedule` en `docker-compose.yml` y vuelve a hacer `docker compose up -d`. Para lanzarlo a mano: `docker compose exec <servicio> <orden>`. Para no tener actualizaciones automáticas: `docker compose stop ofelia`.

Esta Ofelia solo ve los contenedores de este repo (etiqueta `tumtumpa.ofelia`), así que puedes tener varios módulos instalados por separado sin que se pisen. Necesita el socket de Docker en solo lectura.
