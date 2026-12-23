---
source_sha256: 0383962d1d81bcb5aa04a7234482e512b2bd69b03475b4addce6ca5308d81a09
---

<!-- vale off -->

# Développement

L'extension a deux suites de tests.

- `tests/core` couvre la logique STAC, registre, PMTiles, GeoParquet et téléchargement de `portolan_registry_qgis/core`. Ce paquet n'importe ni QGIS ni GDAL. La suite s'exécute dans l'environnement uv.
- `tests/in_qgis` nécessite PyQGIS. Elle construit un petit catalogue avec GDAL et DuckDB et le sert en boucle locale. Les tests exercent ensuite le code réseau, les couches, les téléchargements et la fenêtre.

```bash
uv sync
uv run pytest
```

`scripts/qgis-tests.sh` exécute la suite QGIS dans l'image Docker de QGIS que la CI utilise. Il lui faut Docker et aucun QGIS local :

```bash
scripts/qgis-tests.sh
scripts/qgis-tests.sh --qgis 4.2
scripts/qgis-tests.sh --cov
scripts/qgis-tests.sh -k test_search -x
```

Le script utilise QGIS 3.44 par défaut. `--qgis` accepte `3.34`, `3.44` ou `4.2`. `--cov` ajoute le seuil de couverture que la CI applique. Le script transmet les autres arguments à pytest. Il lit le digest de l'image et les paquets de test dans `.github/workflows/qgis.yml`, et monte le dépôt en lecture seule. Le conteneur reçoit 4 CPU et 8 Go de mémoire. Définissez `QGIS_TEST_CPUS` et `QGIS_TEST_MEMORY` pour changer les limites.

Ajoutez `-m network` pour exécuter les vérifications en direct sur le registre et deux catalogues publiés.

Si le Python de votre système a PyQGIS, un environnement virtuel sur ce Python exécute aussi la suite. Vérifiez d'abord que `/usr/bin/python3 -c "import qgis.core"` réussit :

```bash
uv venv --python /usr/bin/python3 --system-site-packages .venv-qgis
VIRTUAL_ENV=.venv-qgis uv pip install pytest pytest-timeout duckdb babel pytest-cov
QT_QPA_PLATFORM=offscreen .venv-qgis/bin/python -m pytest tests/in_qgis
```

À chaque pull request, la CI exécute `tests/in_qgis` dans les images Docker officielles de QGIS 3.34 et 4.2. L'exécution nocturne et une exécution manuelle du workflow QGIS ajoutent QGIS 3.44. QGIS 3.34 est la plus ancienne version que l'extension prend en charge, et 4.2 couvre Qt6.

Pour mesurer le temps de rendu PMTiles sur une archive distante, exécutez le banc d'essai avec le même Python. L'option `--baseline` rétablit le transport de tuiles de la version 0.1.1 pour comparaison. L'option `--service` prend les tuiles d'un service de tuiles, comme `https://tiles.portolan-sdi.org`, quand il sert l'archive. `--start` fixe le coin sud-ouest du premier écran, en longitude et latitude. Le script affiche les secondes de la préparation, puis le temps de chaque écran.

```bash
QT_QPA_PLATFORM=offscreen .venv-qgis/bin/python \
  scripts/bench_tiles.py
QT_QPA_PLATFORM=offscreen .venv-qgis/bin/python \
  scripts/bench_tiles.py --baseline
```

## Balayages du registre

Les tests utilisent des catalogues que l'extension construit. Les scripts de balayage, eux, exécutent l'extension sur chaque catalogue du registre en direct, et signalent chaque vérification qui échoue.

- `scripts/sweep_registry.py` exécute le chemin de lecture du cœur sous uv. Pour chaque collection, il sonde les fichiers derrière **Voir sur la carte** et **Charger toutes les données**, et planifie la lecture du GeoParquet avec DuckDB. Il lit aussi les styles, la vignette et les chemins de téléchargement.
- `scripts/sweep_qgis.py` ajoute les cibles de chaque collection en couches QGIS avec leurs styles, puis effectue le rendu de chaque couche. Il signale les couches non valides, les rendus vides et les avertissements de style. Avant le rendu d'une couche PMTiles, il lit dans le répertoire de l'archive la taille de chaque tuile que QGIS télécharge. Si ces tuiles dépassent 100 Mio au total, il signale leur taille et ignore le rendu.

```bash
uv run python scripts/sweep_registry.py --out sweep
QT_QPA_PLATFORM=offscreen .venv-qgis/bin/python \
  scripts/sweep_qgis.py --out sweep-qgis
```

Chaque script écrit `sweep.md` et `sweep.json` dans son dossier de sortie. Utilisez `--only` avec des identifiants de catalogue pour balayer quelques catalogues. Le workflow Registry sweep exécute les deux scripts chaque lundi et téléverse les rapports. Un échec à cet endroit ne bloque pas une fusion.

## Contrôles de qualité

Les hooks de prek exécutent ces vérifications, et la CI les exécute de nouveau sur chaque pull request. Une modification doit réussir chacune d'elles.

Installez les hooks Git une fois après avoir cloné le dépôt. La commande installe les hooks pre-commit, commit-msg et pre-push :

```bash
uv run prek install
```

| Contrôle | Seuil |
| --- | --- |
| Ruff | Toutes les règles de Ruff. Les règles en préversion s'appliquent seulement par leur nom. Chaque exception de `pyproject.toml` indique sa raison. Complexité de McCabe de 10 ou moins. |
| mypy | Mode strict sur le paquet, sur `scripts` et sur `tests`. Dans `tests`, une fonction peut omettre ses annotations de type. |
| vulture | Aucun nom inutilisé avec une confiance de 60 % ou plus. |
| jscpd | Aucune copie de 50 jetons et 5 lignes ou plus. |
| Hypothesis | Chaque test de propriétés de `tests/property` réussit. |
| Docstrings | 5 lignes ou moins. Aucun historique des changements dans une docstring ou un commentaire. |
| import-linter | Le cœur n'importe aucun code de QGIS, de Qt ni de GDAL, ni aucune des couches QGIS. `qgis_io` n'importe rien de `gui`. |
| Couverture, suite uv | 99 % du cœur. |
| Couverture, suite QGIS | 87 % de `plugin.py`, `gui` et `qgis_io`. |
| diff-cover | 90 % des lignes modifiées. Dans la CI seulement. |

Exécutez les contrôles un par un :

```bash
uv run ruff check .
uv run mypy
uv run vulture
uv run prek run jscpd --all-files
uv run python scripts/docstring_check.py
uv run lint-imports
uv run pytest -n 4 --cov=portolan_registry_qgis
```

La suite QGIS lit sa configuration de couverture dans `tests/in_qgis/coverage.ini` :

```bash
scripts/qgis-tests.sh --cov
```

mypy, vulture, deptry et import-linter ne s'exécutent qu'à l'étape pre-push. Avant un push, exécutez tous les hooks des deux étapes :

```bash
uv run prek run --all-files
uv run prek run --all-files --stage pre-push
```

### Tests de propriétés

Les tests de `tests/property` utilisent Hypothesis. Chaque test énonce une propriété, et Hypothesis la vérifie sur 20 entrées générées au plus. La suite uv les exécute. Pour les exécuter seuls :

```bash
uv run pytest tests/property
```

`tests/property/conftest.py` définit deux profils :

- `default` génère de nouvelles entrées à chaque exécution.
- `ci` génère les mêmes entrées à chaque exécution. Un échec dans la CI se reproduit sur votre machine.

La variable d'environnement `HYPOTHESIS_PROFILE` choisit un profil. Sans elle, les tests utilisent `ci` quand l'environnement définit `CI`, et `default` sinon. Pour reproduire les entrées de la CI sur votre machine :

```bash
HYPOTHESIS_PROFILE=ci uv run pytest tests/property
```

## Traductions

L'extension et ce site sont en anglais, en espagnol et en français. L'anglais est la langue source, et une modification d'un texte anglais nécessite les traductions espagnole et française dans la même pull request. prek et la CI exécutent `scripts/i18n.py check`, qui échoue tant que les deux langues ne sont pas à jour.

L'extension traduit son texte avec gettext. Entourez chaque chaîne qu'une personne lit avec `_()` de `portolan_registry_qgis.core.i18n`, et utilisez `count()` pour un texte avec un nombre :

```python
from portolan_registry_qgis.core.i18n import _, count

label.setText(_("Zoom to"))
status.setText(_("Could not open {url}").format(url=url))
row.setText(count("{n} file", "{n} files", total))
```

Comme l'extension choisit la langue après que Python a importé ses modules, une constante de module stocke son texte anglais dans `N_()`, et le code qui l'affiche appelle `_()`. Les champs de substitution portent des noms, ce qui permet à une traduction de les réordonner. Babel copie un commentaire qui commence par `# Translators:`, sur la ligne qui précède un appel, dans le catalogue à côté du message.

Quand un texte anglais change, régénérez les catalogues et traduisez les nouvelles entrées :

```bash
uv run python scripts/i18n.py update
uv run python scripts/i18n.py check
```

`update` extrait l'anglais dans `portolan_registry_qgis/locale/messages.pot` et le fusionne dans le `messages.po` de chaque langue. Une nouvelle chaîne arrive sans traduction. Une chaîne modifiée arrive marquée `#, fuzzy` avec son ancienne traduction. Écrivez la traduction, retirez le marqueur `fuzzy`, puis exécutez à nouveau `update`. Cette exécution compile `messages.mo` et écrit les lignes `description[es]` et `about[es]` de `metadata.txt`, que le gestionnaire d'extensions de QGIS affiche.

Chaque page de `docs/` a une traduction dans `docs-i18n/<lang>/` au même chemin. Son front matter enregistre le SHA-256 de la page anglaise dans `source_sha256`. Quand la page anglaise change, `check` affiche le nouveau hash. Traduisez la modification, puis définissez le nouveau hash. Les titres de navigation et la description du site viennent des catalogues, avec le contexte `docs`.

Construisez les trois sites avec :

```bash
uv sync --group docs
uv run python scripts/i18n.py build-docs
```

L'extension utilise la langue de l'interface de QGIS, définie dans **Préférences > Options > Général**. Pour ajouter une langue, ajoutez son code à `LANGUAGES` dans `core/i18n.py` et ses séparateurs de chiffres à `_GROUP` et `_DECIMAL`. Ajoutez-la ensuite à `extra.alternate` dans `mkdocs.yml`, exécutez `update`, et traduisez chaque message et chaque page.

## Publication

1. Listez les modifications sous `## Unreleased` dans `CHANGELOG.md`, en liste simple sans sous-titres. qgis-plugin-ci copie la liste dans le journal des modifications qu'affiche le gestionnaire d'extensions de QGIS, et s'arrête au titre suivant.
2. Exécutez `uv run cz bump`. La commande met à jour `pyproject.toml` et `metadata.txt`, déplace les notes sous un titre `## <version> - <date>`, puis étiquette le commit. Le bump s'arrête quand les notes Unreleased sont vides.
3. Poussez le commit et l'étiquette, puis publiez une release GitHub depuis l'étiquette.
4. `.github/workflows/release.yml` empaquette l'extension avec `qgis-plugin-ci`, joint le zip à la release et le téléverse dans le dépôt officiel des extensions QGIS.
