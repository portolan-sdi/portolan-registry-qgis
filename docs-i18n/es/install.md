---
source_sha256: fbef736d578dc5a8ad29740dc88b635c031663d15d999a62b60c9480a5c754a1
---

<!-- vale off -->

# Instalación

## Desde el administrador de complementos

1. En QGIS, abra **Complementos > Administrar e instalar complementos…**.
2. Busque **Portolan Registry** y selecciónelo.
3. Seleccione **Instalar complemento**.

## Desde una versión publicada

Descargue el zip de la [página de versiones](https://github.com/portolan-sdi/portolan-registry-qgis/releases). En QGIS, abra **Complementos > Administrar e instalar complementos > Instalar a partir de ZIP** y seleccione el archivo.

## Desde un clon

Enlace la carpeta del paquete en su perfil de QGIS y luego active **Portolan Registry** en el administrador de complementos.

```bash
git clone https://github.com/portolan-sdi/portolan-registry-qgis
PLUGINS=~/.local/share/QGIS/QGIS3/profiles/default/python/plugins
ln -s "$PWD/portolan-registry-qgis/portolan_registry_qgis" \
  "$PLUGINS/portolan_registry_qgis"
```

QGIS 4 usa `QGIS4` en lugar de `QGIS3` en esta ruta. Un QGIS 4 de Flatpak guarda su perfil en `~/.var/app/org.qgis.qgis/data/QGIS/QGIS4/profiles/default/python/plugins`.

## DuckDB para GeoParquet

QGIS no incluye DuckDB. El complemento funciona sin él, y lo pide la primera vez que usted añade un recurso GeoParquet.

Instálelo con el Python que usa QGIS y luego reinicie QGIS. En Linux con un QGIS del sistema:

```bash
python3 -m pip install --user 'duckdb>=1.5.0'
```

Con el QGIS de Flatpak, el Python del entorno aislado es de solo lectura, y algunas compilaciones no incluyen pip. Añada pip a su carpeta de usuario con `ensurepip` y luego instale DuckDB ahí. En una compilación que ya tiene pip, `ensurepip` no hace nada.

```bash
flatpak run --command=python3 org.qgis.qgis \
  -m ensurepip --user
flatpak run --command=python3 org.qgis.qgis \
  -m pip install --user 'duckdb>=1.5.0'
```

En Windows y macOS, ejecute esto en la consola de Python de QGIS:

```python
import subprocess, sys

subprocess.check_call([sys.executable, "-m", "pip", "install", "duckdb>=1.5.0"])
```

DuckDB descarga sus extensiones `httpfs` y `spatial` la primera vez que las usa.

## Códecs ráster

El GDAL de la compilación Flatpak de QGIS no tiene el códec LERC. Los COG comprimidos con `LERC`, `LERC_DEFLATE` o `LERC_ZSTD`, como las cuadrículas de población de GHSL, no se abren ahí, y el complemento informa del códec que falta. Para comprobar un archivo, ejecute `gdalinfo` con un GDAL que tenga LERC y lea `COMPRESSION` en los metadatos de estructura de la imagen. Abra esos archivos en un QGIS de su distribución de Linux, de conda-forge o de los instaladores de QGIS.
