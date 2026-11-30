---
source_sha256: fbef736d578dc5a8ad29740dc88b635c031663d15d999a62b60c9480a5c754a1
---

<!-- vale off -->

# Installation

## Depuis le gestionnaire d'extensions

1. Dans QGIS, ouvrez **Extensions > Installer/Gérer les extensions**.
2. Recherchez **Portolan Registry** et sélectionnez l'extension.
3. Sélectionnez **Installer l'extension**.

## Depuis une version publiée

Téléchargez le zip depuis la [page des versions](https://github.com/portolan-sdi/portolan-registry-qgis/releases). Dans QGIS, ouvrez **Extensions > Installer/Gérer les extensions > Installer depuis un ZIP** et choisissez le fichier.

## Depuis un clone

Liez le dossier du paquet dans votre profil QGIS, puis activez **Portolan Registry** dans le gestionnaire d'extensions.

```bash
git clone https://github.com/portolan-sdi/portolan-registry-qgis
PLUGINS=~/.local/share/QGIS/QGIS3/profiles/default/python/plugins
ln -s "$PWD/portolan-registry-qgis/portolan_registry_qgis" \
  "$PLUGINS/portolan_registry_qgis"
```

QGIS 4 utilise `QGIS4` à la place de `QGIS3` dans ce chemin. Un QGIS 4 en Flatpak garde son profil sous `~/.var/app/org.qgis.qgis/data/QGIS/QGIS4/profiles/default/python/plugins`.

## DuckDB pour le GeoParquet

QGIS n'inclut pas DuckDB. L'extension fonctionne sans, et le demande la première fois que vous ajoutez une ressource GeoParquet.

Installez-le avec le Python qu'utilise QGIS, puis redémarrez QGIS. Sous Linux avec un QGIS du système :

```bash
python3 -m pip install --user 'duckdb>=1.5.0'
```

Avec le QGIS en Flatpak, le Python du bac à sable est en lecture seule, et certaines versions n'incluent pas pip. Ajoutez pip à votre dossier utilisateur avec `ensurepip`, puis installez-y DuckDB. Sur une version qui a déjà pip, `ensurepip` ne fait rien.

```bash
flatpak run --command=python3 org.qgis.qgis \
  -m ensurepip --user
flatpak run --command=python3 org.qgis.qgis \
  -m pip install --user 'duckdb>=1.5.0'
```

Sous Windows et macOS, exécutez ceci dans la console Python de QGIS :

```python
import subprocess, sys

subprocess.check_call([sys.executable, "-m", "pip", "install", "duckdb>=1.5.0"])
```

DuckDB télécharge ses extensions `httpfs` et `spatial` à la première utilisation.

## Codecs raster

Le GDAL de la version Flatpak de QGIS n'a pas le codec LERC. Les COG compressés en `LERC`, `LERC_DEFLATE` ou `LERC_ZSTD`, comme les grilles de population GHSL, ne s'y ouvrent pas, et l'extension signale le codec manquant. Pour vérifier un fichier, exécutez `gdalinfo` avec un GDAL qui a LERC et lisez `COMPRESSION` dans les métadonnées de structure de l'image. Ouvrez ces fichiers dans un QGIS de votre distribution Linux, de conda-forge ou des installateurs QGIS.
