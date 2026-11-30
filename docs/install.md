# Install

## From the plugin manager

1. In QGIS, open **Plugins > Manage and Install Plugins…**.
2. Search for **Portolan Registry** and select it.
3. Select **Install Plugin**.

## From a release

Download the zip from the [releases page](https://github.com/portolan-sdi/portolan-registry-qgis/releases). In QGIS, open **Plugins > Manage and Install Plugins > Install from ZIP** and pick the file.

## From a clone

Link the package folder into your QGIS profile, then enable **Portolan Registry** in the plugin manager.

```bash
git clone https://github.com/portolan-sdi/portolan-registry-qgis
PLUGINS=~/.local/share/QGIS/QGIS3/profiles/default/python/plugins
ln -s "$PWD/portolan-registry-qgis/portolan_registry_qgis" \
  "$PLUGINS/portolan_registry_qgis"
```

QGIS 4 uses `QGIS4` in place of `QGIS3` in this path. A Flatpak QGIS 4 keeps its profile under `~/.var/app/org.qgis.qgis/data/QGIS/QGIS4/profiles/default/python/plugins`.

## DuckDB for GeoParquet

QGIS does not include DuckDB. The plugin works without it, and asks for it the first time you add a GeoParquet asset.

Install it with the Python that QGIS uses, then restart QGIS. On Linux with a system QGIS:

```bash
python3 -m pip install --user 'duckdb>=1.5.0'
```

With the Flatpak QGIS, the Python inside the sandbox is read-only, and some builds do not include pip. Add pip to your user folder with `ensurepip`, then install DuckDB there. On a build that already has pip, `ensurepip` does nothing.

```bash
flatpak run --command=python3 org.qgis.qgis \
  -m ensurepip --user
flatpak run --command=python3 org.qgis.qgis \
  -m pip install --user 'duckdb>=1.5.0'
```

On Windows and macOS, run this in the QGIS Python console:

```python
import subprocess, sys

subprocess.check_call([sys.executable, "-m", "pip", "install", "duckdb>=1.5.0"])
```

DuckDB downloads its `httpfs` and `spatial` extensions on first use.

## Raster codecs

GDAL in the Flatpak build of QGIS lacks the LERC codec. COGs compressed with `LERC`, `LERC_DEFLATE`, or `LERC_ZSTD`, such as the GHSL population grids, fail to open there, and the plugin reports the missing codec. To check a file, run `gdalinfo` with a GDAL that has LERC and read `COMPRESSION` under the image structure metadata. Open such files in a QGIS from your Linux distribution, conda-forge, or the QGIS installers.
