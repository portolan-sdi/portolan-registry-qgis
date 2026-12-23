---
source_sha256: 0383962d1d81bcb5aa04a7234482e512b2bd69b03475b4addce6ca5308d81a09
---

<!-- vale off -->

# Desarrollo

El complemento tiene dos conjuntos de pruebas.

- `tests/core` cubre la lógica de STAC, del registro, de PMTiles, de GeoParquet y de descarga en `portolan_registry_qgis/core`. Ese paquete no importa ni QGIS ni GDAL. El conjunto se ejecuta en el entorno de uv.
- `tests/in_qgis` necesita PyQGIS. Crea un catálogo pequeño con GDAL y DuckDB y lo sirve en la interfaz de bucle local. Después, las pruebas ejercitan el código de red, las capas, las descargas y la ventana.

```bash
uv sync
uv run pytest
```

`scripts/qgis-tests.sh` ejecuta el conjunto de QGIS en la imagen Docker de QGIS que usa la CI. Necesita Docker y ningún QGIS local:

```bash
scripts/qgis-tests.sh
scripts/qgis-tests.sh --qgis 4.2
scripts/qgis-tests.sh --cov
scripts/qgis-tests.sh -k test_search -x
```

El script usa QGIS 3.44 por defecto. `--qgis` acepta `3.34`, `3.44` o `4.2`. `--cov` añade el umbral de cobertura que aplica la CI. El script pasa los demás argumentos a pytest. Lee el digest de la imagen y los paquetes de prueba de `.github/workflows/qgis.yml`, y monta el repositorio en solo lectura. El contenedor recibe 4 CPU y 8 GB de memoria. Defina `QGIS_TEST_CPUS` y `QGIS_TEST_MEMORY` para cambiar los límites.

Añada `-m network` para ejecutar las comprobaciones en vivo contra el registro y dos catálogos publicados.

Si el Python de su sistema tiene PyQGIS, un entorno virtual sobre ese Python también ejecuta el conjunto. Compruebe primero que `/usr/bin/python3 -c "import qgis.core"` funciona:

```bash
uv venv --python /usr/bin/python3 --system-site-packages .venv-qgis
VIRTUAL_ENV=.venv-qgis uv pip install pytest pytest-timeout duckdb babel pytest-cov
QT_QPA_PLATFORM=offscreen .venv-qgis/bin/python -m pytest tests/in_qgis
```

En cada pull request, la CI ejecuta `tests/in_qgis` en las imágenes Docker oficiales de QGIS 3.34 y 4.2. La ejecución nocturna y una ejecución manual del flujo de trabajo QGIS añaden QGIS 3.44. QGIS 3.34 es la versión más antigua que admite el complemento, y 4.2 cubre Qt6.

Para medir el tiempo de renderizado de PMTiles con un archivo remoto, ejecute la prueba de rendimiento con el mismo Python. La opción `--baseline` restaura el transporte de teselas de la versión 0.1.1 para comparar. La opción `--service` toma las teselas de un servicio de teselas, como `https://tiles.portolan-sdi.org`, cuando este sirve el archivo. `--start` fija la esquina suroeste de la primera pantalla, como longitud y latitud. El script imprime los segundos de la preparación y luego el tiempo de cada pantalla.

```bash
QT_QPA_PLATFORM=offscreen .venv-qgis/bin/python \
  scripts/bench_tiles.py
QT_QPA_PLATFORM=offscreen .venv-qgis/bin/python \
  scripts/bench_tiles.py --baseline
```

## Barridos del registro

Las pruebas usan catálogos que crea el complemento. Los scripts de barrido, en cambio, ejecutan el complemento contra cada catálogo del registro en vivo e informan de cada comprobación que falla.

- `scripts/sweep_registry.py` ejecuta la ruta de lectura del núcleo con uv. Para cada colección, prueba los archivos que hay detrás de **Ver en el mapa** y **Cargar datos completos**, y planifica la lectura del GeoParquet con DuckDB. También lee los estilos, la miniatura y las rutas de descarga.
- `scripts/sweep_qgis.py` añade los destinos de cada colección como capas de QGIS con sus estilos y luego renderiza cada capa. Informa de las capas no válidas, los renderizados en blanco y las advertencias de estilo. Antes de renderizar una capa PMTiles, lee en el directorio del archivo el tamaño de cada tesela que QGIS descarga. Si esas teselas suman más de 100 MiB, informa del tamaño y omite el renderizado.

```bash
uv run python scripts/sweep_registry.py --out sweep
QT_QPA_PLATFORM=offscreen .venv-qgis/bin/python \
  scripts/sweep_qgis.py --out sweep-qgis
```

Cada script escribe `sweep.md` y `sweep.json` en su carpeta de salida. Use `--only` con identificadores de catálogo para barrer unos pocos catálogos. El flujo de trabajo Registry sweep ejecuta los dos scripts cada lunes y sube los informes. Un fallo ahí no bloquea una fusión.

## Controles de calidad

Los hooks de prek ejecutan estas comprobaciones, y la CI las vuelve a ejecutar en cada pull request. Un cambio debe superar cada una.

Instale los hooks de Git una vez después de clonar el repositorio. El comando instala los hooks pre-commit, commit-msg y pre-push:

```bash
uv run prek install
```

| Control | Umbral |
| --- | --- |
| Ruff | Todas las reglas de Ruff. Las reglas en vista previa se aplican solo por su nombre. Cada excepción de `pyproject.toml` indica su motivo. Complejidad de McCabe de 10 o menos. |
| mypy | Modo estricto en el paquete, en `scripts` y en `tests`. En `tests`, una función puede omitir sus anotaciones de tipo. |
| vulture | Ningún nombre sin usar con una confianza del 60 % o más. |
| jscpd | Ninguna copia de 50 tokens y 5 líneas o más. |
| Hypothesis | Cada prueba de propiedades de `tests/property` pasa. |
| Docstrings | 5 líneas o menos. Ningún historial de cambios en un docstring o un comentario. |
| import-linter | El núcleo no importa código de QGIS, Qt ni GDAL, ni ninguna de las capas de QGIS. `qgis_io` no importa nada de `gui`. |
| Cobertura, conjunto de uv | El 99 % del núcleo. |
| Cobertura, conjunto de QGIS | El 87 % de `plugin.py`, `gui` y `qgis_io`. |
| diff-cover | El 90 % de las líneas modificadas. Solo en la CI. |

Ejecute los controles uno a uno:

```bash
uv run ruff check .
uv run mypy
uv run vulture
uv run prek run jscpd --all-files
uv run python scripts/docstring_check.py
uv run lint-imports
uv run pytest -n 4 --cov=portolan_registry_qgis
```

El conjunto de QGIS toma su configuración de cobertura de `tests/in_qgis/coverage.ini`:

```bash
scripts/qgis-tests.sh --cov
```

mypy, vulture, deptry e import-linter solo se ejecutan en la etapa pre-push. Antes de hacer push, ejecute todos los hooks de las dos etapas:

```bash
uv run prek run --all-files
uv run prek run --all-files --stage pre-push
```

### Pruebas de propiedades

Las pruebas de `tests/property` usan Hypothesis. Cada prueba enuncia una propiedad, y Hypothesis la comprueba con hasta 20 entradas generadas. El conjunto de uv las ejecuta. Para ejecutarlas solas:

```bash
uv run pytest tests/property
```

`tests/property/conftest.py` define dos perfiles:

- `default` genera entradas nuevas en cada ejecución.
- `ci` genera las mismas entradas en cada ejecución. Un fallo en la CI se repite en su equipo.

La variable de entorno `HYPOTHESIS_PROFILE` elige un perfil. Sin ella, las pruebas usan `ci` cuando el entorno define `CI`, y `default` en los demás casos. Para repetir las entradas de la CI en su equipo:

```bash
HYPOTHESIS_PROFILE=ci uv run pytest tests/property
```

## Traducciones

El complemento y este sitio están en inglés, español y francés. El inglés es el idioma de origen, y un cambio en un texto en inglés necesita las traducciones al español y al francés en la misma pull request. prek y la CI ejecutan `scripts/i18n.py check`, que falla hasta que los dos idiomas estén al día.

El complemento traduce su texto con gettext. Envuelva cada cadena que lee una persona en `_()` de `portolan_registry_qgis.core.i18n`, y use `count()` para un texto con un número:

```python
from portolan_registry_qgis.core.i18n import _, count

label.setText(_("Zoom to"))
status.setText(_("Could not open {url}").format(url=url))
row.setText(count("{n} file", "{n} files", total))
```

Como el complemento elige el idioma después de que Python importa sus módulos, una constante de módulo almacena su texto en inglés dentro de `N_()`, y el código que la muestra llama a `_()`. Los marcadores de posición tienen nombre, lo que permite que una traducción los reordene. Babel copia un comentario que empieza por `# Translators:`, en la línea anterior a una llamada, al catálogo junto al mensaje.

Cuando cambie un texto en inglés, regenere los catálogos y traduzca las entradas nuevas:

```bash
uv run python scripts/i18n.py update
uv run python scripts/i18n.py check
```

`update` extrae el inglés a `portolan_registry_qgis/locale/messages.pot` y lo combina con el `messages.po` de cada idioma. Una cadena nueva llega sin traducción. Una cadena modificada llega marcada como `#, fuzzy`, con su traducción anterior. Escriba la traducción, quite la marca `fuzzy` y luego ejecute `update` de nuevo. Esa ejecución compila `messages.mo` y escribe las líneas `description[es]` y `about[es]` de `metadata.txt`, que muestra el administrador de complementos de QGIS.

Cada página de `docs/` tiene una traducción en `docs-i18n/<lang>/` con la misma ruta. Su front matter registra el SHA-256 de la página en inglés en `source_sha256`. Cuando la página en inglés cambia, `check` muestra el hash nuevo. Traduzca el cambio y luego defina el hash nuevo. Los títulos de navegación y la descripción del sitio vienen de los catálogos, con el contexto `docs`.

Construya los tres sitios con:

```bash
uv sync --group docs
uv run python scripts/i18n.py build-docs
```

El complemento usa el idioma de la interfaz de QGIS, de **Configuración > Opciones > General**. Para añadir un idioma, añada su código a `LANGUAGES` en `core/i18n.py` y sus separadores de dígitos a `_GROUP` y `_DECIMAL`. Después añádalo a `extra.alternate` en `mkdocs.yml`, ejecute `update` y traduzca todos los mensajes y páginas.

## Publicación

1. Liste los cambios bajo `## Unreleased` en `CHANGELOG.md`, como una lista plana sin subtítulos. qgis-plugin-ci copia la lista en el registro de cambios que muestra el administrador de complementos de QGIS, y se detiene en el siguiente encabezado.
2. Ejecute `uv run cz bump`. Actualiza `pyproject.toml` y `metadata.txt`, mueve las notas bajo un encabezado `## <version> - <date>` y luego etiqueta el commit. El bump se detiene cuando las notas de Unreleased están vacías.
3. Envíe el commit y la etiqueta, y luego publique una versión de GitHub a partir de la etiqueta.
4. `.github/workflows/release.yml` empaqueta el complemento con `qgis-plugin-ci`, adjunta el zip a la versión y lo sube al repositorio oficial de complementos de QGIS.
