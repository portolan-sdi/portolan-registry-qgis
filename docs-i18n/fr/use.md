---
source_sha256: e03cf7dd9046d4e3dfb2586b1cfb90f8efac914b501518f867d4ea055175f474
---

<!-- vale off -->

# Utilisation

Ouvrez le panneau depuis **Internet > Portolan Registry** ou le bouton de la barre d'outils. Il s'ancre à droite de la carte. Faites glisser sa barre de titre pour l'ancrer ailleurs ou pour le laisser flotter comme une fenêtre. Double-cliquez sur la barre de titre du panneau flottant pour l'ancrer à nouveau. QGIS garde sa place d'une session à l'autre.

Un panneau large montre les collections d'un éditeur à côté du jeu de données ouvert. Un panneau étroit montre une seule des deux parties à la fois, et le bouton en haut à gauche revient en arrière.

Le menu **⋯**, en haut à droite, contient les actions moins fréquentes. **Actualiser le registre** relit le registre.

## Trouver une collection

Tapez dans la zone de recherche, en haut du panneau, pour chercher dans les collections de tous les catalogues enregistrés. Une collection correspond quand chaque mot que vous tapez apparaît dans son titre, son ID, ses mots-clés ou sa description, ou dans le titre de son catalogue. La recherche ignore la casse et les accents, donc `historicos` trouve **Edificios históricos**. Une correspondance dans le titre vient en premier, puis dans un mot-clé, dans le titre du catalogue et dans la description.

Chaque résultat a une petite carte de son emprise. Sous son titre, une deuxième ligne nomme l'organisation qui a produit les données. Un panneau large montre aussi ses années et sa licence. Sélectionnez un résultat pour ouvrir son catalogue avec l'arbre déplié jusqu'à la collection. **Dans la vue de la carte** garde les collections qui recoupent la carte. Quand rien n'y correspond, **Chercher partout** retire ce filtre. Videz la zone pour revoir les éditeurs.

La recherche lit `collections.parquet`, l'index des catalogues que publie le registre. L'extension lit avec DuckDB les colonnes de l'index dont la recherche a besoin, une fois par session, puis cherche sur votre ordinateur. Sans l'index, la zone filtre les éditeurs par nom ou licence :

| Cas | La zone |
|---|---|
| DuckDB n'est pas installé | Filtre les éditeurs. Une note sous la zone renvoie aux étapes d'installation. |
| L'index ne peut pas être lu | Filtre les éditeurs. Une note donne la raison et un lien **Réessayer**. |
| Le registre ne lie aucun index | Filtre les éditeurs. |

### Filtrer par date

**Dates**, à côté de **Dans la vue de la carte**, ouvre un choix d'années. Définissez la première année, la dernière ou les deux. La recherche garde chaque collection dont l'emprise temporelle recoupe les années. Elle garde aussi une collection sans dates, sauf si vous décochez **Inclure les données sans date**. Le bouton affiche alors la plage, comme **Dates : 2020–**, et **Effacer** la retire. Une plage d'années avec une zone vide liste toutes les collections de ces années.

Les mêmes années s'appliquent dans une collection d'items, et dans une collection dont le miroir stac-geoparquet liste les items. Le bouton **Dates**, en bas du panneau, les affiche et les change aussi. **Fichiers**, **Ajouter en une seule couche** et **Télécharger…** gardent seulement les items dont le `datetime`, ou le `start_datetime` et le `end_datetime`, recoupe la plage.

### Favoris et collections récentes

L'étoile à côté du nom d'une collection l'ajoute aux **Favoris**. Sélectionnez de nouveau l'étoile pour la retirer. **Récentes** liste les 10 dernières collections que vous avez ouvertes. Avec une zone de recherche vide, les boutons au-dessus de la liste passent de **Éditeurs** à **Favoris** et à **Récentes**. Sélectionnez une collection pour l'ouvrir dans son arbre. Faites un clic droit sur une collection de l'une ou l'autre liste pour la retirer. QGIS garde les deux listes d'une session à l'autre.

## Trouver un éditeur

Avec une zone de recherche vide, le panneau liste les éditeurs du registre. Chaque ligne affiche une petite carte avec l'emprise du catalogue et les organisations qui ont produit les données. Un panneau large montre aussi le nombre de collections et la taille. Un catalogue dont l'emprise couvre la plus grande partie du monde colore les terres au lieu de dessiner un rectangle. Cochez **Dans la vue de la carte** pour garder les catalogues qui recoupent la carte.

La liste omet les catalogues que le registre a retirés. Une étiquette **Obsolète** marque un catalogue que son éditeur a retiré du service. Survolez la ligne pour voir quand et pourquoi. Quand le registre indique un successeur, l'info-bulle affiche aussi son titre.

La liste ajoute des éditeurs pendant que vous la faites défiler. Faites un clic droit sur un éditeur et sélectionnez **Ouvrir dans le navigateur Portolan** pour voir son catalogue dans le [navigateur Portolan](https://browser.portolan-sdi.org/).

Sélectionnez un éditeur pour ouvrir son catalogue. L'en-tête affiche le catalogue et son logo, et l'arborescence en dessous liste ses collections. L'arborescence liste 50 entrées à la fois, avec une ligne **Afficher 50 de plus** pour le reste. Quand le titre d'une entrée commence par le titre de son parent, l'arborescence affiche seulement le reste. **Éditeurs**, en haut à gauche, revient à la liste.

Une collection dont les enfants sont tous des items, comme un ensemble de tuiles d'images, affiche une seule ligne comme **240 fichiers** au lieu d'une ligne par item. Sélectionnez la collection ou cette ligne, puis utilisez **Ajouter en une seule couche**. **Fichiers** liste le fichier de données de chaque item, comme un COG ou un fichier GeoParquet, 50 à la fois, avec une ligne **Afficher plus**. Sélectionnez-en un pour ajouter ou télécharger ce seul fichier.

Certaines collections rangent leurs items dans des sous-catalogues, comme un catalogue par année. L'arborescence affiche ces sous-catalogues. Quand la collection a un miroir stac-geoparquet de ses items, sélectionnez la collection et utilisez **Ajouter en une seule couche** pour ajouter d'un coup les items de tous les sous-catalogues. **Fichiers** liste alors aussi les items de tous les sous-catalogues. Pour ajouter un seul sous-catalogue, comme toutes les tuiles d'une année, sélectionnez-le et utilisez **Ajouter en une seule couche**.

### Lister les items d'une zone

Chaque ligne de **Fichiers** peut afficher le titre et la date de son item, et la distance d'échantillonnage au sol quand le catalogue la donne, comme dans **2024-05-12, 5 cm**. Les lignes ont cette forme quand un filtre s'applique, ou quand un miroir stac-geoparquet liste les items. Les items les plus récents viennent en premier.

Pour lister seulement les items d'une zone, choisissez une zone en bas du panneau. La case en haut de **Fichiers**, comme **Seulement les fichiers dans la vue de la carte**, s'active alors. La ligne à côté donne le nombre de fichiers de la zone et le nombre total de fichiers, comme dans **37 sur 19 336**. Décochez la case pour lister de nouveau tous les items. **Tout** désactive le filtre. Quand la zone est la vue de la carte, un déplacement de la carte liste de nouveau les items. Sans zone, la case choisit la vue de la carte. La liste garde aussi seulement les items de **Dates**.

Avec un miroir stac-geoparquet, DuckDB trouve les items en une seule requête, et la liste affiche les 10 000 plus récents. Sans le miroir, ou sans DuckDB, l'extension lit jusqu'à 5 000 documents d'items, en descendant dans les sous-catalogues. La recherche commence quand **Fichiers** est ouvert.

## Voir les détails

Un jeu de données affiche son titre, les organisations qui l'ont produit et le jour de sa dernière mise à jour. Jusqu'à trois pages s'affichent en dessous :

- **Aperçu** affiche la vignette, ou une carte de l'emprise quand il n'y a pas de vignette, et les premières lignes de la description. **Plus** affiche le reste. La liste en dessous donne la licence, la taille, le nombre de styles de carte, la source et le guide. La licence, la source et le guide renvoient aux pages de l'éditeur. **Source** est la page d'où viennent les données, comme le portail de données ouvertes d'une ville. Une valeur de licence `other` s'affiche comme **Conditions particulières**, et un lien que le catalogue répète s'affiche une seule fois.
- **Colonnes** liste le nom, le type et la description de chaque colonne que l'éditeur enregistre dans `table:columns`, avant tout chargement de données.
- **Fichiers** liste les fichiers que QGIS peut ouvrir, avec le format et la taille de chacun. **✓ Sur la carte** marque un fichier qu'une couche du projet lit déjà.

Le menu **⋯** agit sur le jeu de données ouvert. **Zoomer sur ce jeu de données** déplace la carte vers son emprise. **Ouvrir dans le navigateur Portolan ↗** l'ouvre dans le [navigateur Portolan](https://browser.portolan-sdi.org/), qui affiche chaque fichier et toutes les métadonnées STAC que l'extension laisse de côté.

Sélectionnez l'en-tête du catalogue pour revoir les détails du catalogue lui-même.

## Ajouter des données à la carte

Le bouton en bas à droite ajoute les données à la carte. Il montre l'action qui convient le mieux au jeu de données. La flèche à côté liste toutes les actions, avec une ligne qui dit ce que fait chacune.

**Voir sur la carte** ajoute les PMTiles, ou un COG quand il n'y a pas de PMTiles. Quand une collection n'a pas de COG de données propre, comme une collection de tuiles d'image, il ajoute le COG qui a le rôle `overview`. Ce fichier est un aperçu. Il montre tout le jeu de données à basse résolution. Utilisez **Voir sur la carte** pour regarder les données, car il ne lit que les tuiles à l'écran et dessine avec le style de l'éditeur. **Charger toutes les données** ajoute le GeoParquet, sinon le FlatGeobuf, le GeoJSON ou le CSV. Utilisez-le pour l'analyse, car il donne chaque entité avec tous ses attributs. Quand les `table:columns` de la collection ne nomment aucune colonne de géométrie, la ligne du fichier indique **Parquet** au lieu de **GeoParquet**, et l'action devient **Charger la table**. Placez le pointeur sur une action pour voir le format qu'elle ajoute et le fichier.

Quand vous choisissez une zone, le bouton devient **Charger les données de la zone** et ne charge que ces données. **Voir sur la carte** reste dans le menu et montre tout le jeu de données.

Quand les items de la collection donnent les données complètes, **Voir sur la carte** choisit entre l'aperçu et le détail complet selon le zoom. Carte éloignée, il ajoute l'aperçu, nommé d'après la collection avec **(aperçu)** à la fin. Carte agrandie, l'aperçu paraît flou. Le bouton ajoute alors les fichiers des items à l'écran en une seule couche, comme **Ajouter en une seule couche**. Cette couche se termine par **(détail complet)**, après l'année qu'elle garde d'une pile de dates. L'aperçu est trop grossier quand un de ses pixels couvre plus de 2 pixels de l'écran. L'extension lit la taille du pixel dans le `proj:transform` de la ressource de l'aperçu, avec son SCR dans `proj:code`, `proj:epsg` ou `proj:wkt2`. Sans eux, il lit le fichier. Loin de la collection, **Voir sur la carte** ajoute l'aperçu, et la carte se déplace vers lui. **Voir sur la carte** ajoute aussi le détail complet quand les dates de l'aperçu sont hors des années de **Dates**. Quand vous agrandissez une couche d'aperçu au-delà de ses pixels, la barre de messages propose **Afficher le détail complet ici**. L'offre apparaît une fois à chaque agrandissement.

Certaines collections stockent plus d'un fichier Parquet, comme une table de chiffres du recensement et un fichier GeoParquet des secteurs de recensement. Quand la collection donne une seule liste `table:columns` pour ces fichiers, le catalogue ne dit pas quel fichier contient la géométrie. L'extension lit alors les métadonnées de chaque fichier, jusqu'à 8 fichiers. Pendant cette lecture, **Charger toutes les données** est désactivé et son info-bulle indique **Recherche du fichier qui contient la géométrie…**. **Charger toutes les données** prend ensuite un fichier GeoParquet avant une table, et les lignes de **Fichiers** montrent quel fichier est lequel.

Pour ajouter un autre fichier, ouvrez **Fichiers**, sélectionnez une ou plusieurs lignes, puis sélectionnez **Ajouter à la carte**. Un double-clic sur une ligne l'ajoute aussi. **Ajouter à la carte** ajoute chaque fichier en entier, quelle que soit la zone. **Fichiers** liste chaque fichier une seule fois, et laisse de côté les styles, les vignettes, les fichiers `source` amont, les extraits `archive` antérieurs et chaque index stac-geoparquet d'items, comme une ressource `collection-mirror`. Dans une collection d'items, chaque ligne ajoute le fichier de données de son item. Quand ce fichier est un index d'items, la ligne ajoute à la place le COG `overview` de l'item. Chaque trimestre des mosaïques trimestrielles sans nuages de Sentinel-2 ajoute ainsi sa mosaïque d'aperçu.

| Fichier | Couche |
|---|---|
| Lien ou ressource PMTiles | Couche de tuiles vectorielles, avec les styles MapLibre de la collection |
| GeoParquet | Couche vecteur issue d'un GeoPackage qu'écrit DuckDB |
| Parquet sans géométrie | Table sans géométrie, issue d'un GeoPackage qu'écrit DuckDB |
| COG | Couche raster, lue par HTTP |
| GeoJSON, FlatGeobuf | Couche vecteur, lue par HTTP |
| CSV | Couche de points quand l'en-tête nomme des colonnes de longitude et de latitude, sinon une table, lue par HTTP |

Une couche PMTiles reçoit chaque style MapLibre de la collection qui dessine son archive, chacun comme un style QGIS nommé. Le style par défaut de la collection est le style actif. Pour changer de style, faites un clic droit sur la couche, puis sélectionnez-en un sous **Styles**. **Style par défaut de QGIS** dessine les tuiles sans style de catalogue. Un projet enregistre chaque style avec la couche.

Dans un style, `sources.<id>.url` référence l'archive. L'extension accepte un chemin relatif au fichier de style, comme `../tiles.pmtiles`. Le préfixe `pmtiles://` est facultatif. Une source avec un modèle `tiles` comme `pmtiles://https://host/tiles.pmtiles/{z}/{x}/{y}` référence aussi l'archive. Une source vecteur sans `url` lit l'archive de la collection quand la collection n'en a qu'une. Quand un style référence l'archive à une autre URL, l'extension reconnaît l'archive par son nom de fichier.

Un CSV s'ouvre en points en EPSG:4326 quand sa première ligne a une colonne de longitude (`lon`, `lng`, `longitude` ou `x`) et une colonne de latitude (`lat`, `latitude` ou `y`). Les noms ne tiennent pas compte de la casse.

## Choisir la zone d'intérêt

Le bouton **Zone**, en bas du panneau, limite les données que lit un chargement ou un téléchargement. Il s'affiche quand le jeu de données a du GeoParquet ou des nœuds enfants.

| Choix | Zone |
|---|---|
| Tout | Le jeu de données entier |
| Vue de la carte | Le rectangle que la carte affiche quand le chargement ou le téléchargement commence |
| Dessiner sur la carte | Un polygone que vous tracez par clics sur la carte |
| Depuis une couche | Les polygones d'une couche du projet, ou uniquement ses entités sélectionnées |

Pour dessiner une zone, sélectionnez **Dessiner sur la carte**, puis cliquez sur la carte pour ajouter chaque sommet. Faites un clic droit ou un double-clic pour terminer le polygone après trois sommets ou plus. Retour arrière supprime le dernier sommet, et Échap annule. La zone reste sur la carte jusqu'à ce que vous choisissiez une autre zone ou fermiez le panneau. **Redessiner** la remplace.

Quand la zone n'est pas complète, le panneau en indique la raison au-dessus du bouton et désactive les actions qui en ont besoin. **Voir sur la carte** ne lit que les tuiles à l'écran, donc il n'utilise pas la zone.

## Charger du GeoParquet

DuckDB copie les entités GeoParquet dans un GeoPackage du dossier de profil QGIS, et la couche lit ce fichier. Avec une vue de la carte ou une zone, DuckDB ne copie que les entités qui l'intersectent. DuckDB copie en entier une entité qui traverse le bord de la zone. Quand un fichier a une colonne GeoParquet `bbox`, DuckDB utilise ses statistiques pour ignorer les groupes de lignes hors de la zone. Un polygone dessiné ou issu d'une couche teste ensuite chaque entité par rapport au polygone lui-même, pas à son rectangle englobant.

La barre en bas du panneau montre la part du décompte et de la copie que DuckDB a faite, et le temps restant. DuckDB indique sa progression par étapes, donc la barre peut rester à 0 % pendant que DuckDB lit les métadonnées du fichier. **Annuler** arrête la lecture ou la copie.

Les chargements n'ont pas de limite d'entités. Pour une estimation de plus de 1 000 000 d'entités, l'extension demande d'abord, car la copie prend du temps et de l'espace disque. L'estimation compte les entités du rectangle englobant de la zone, donc la copie peut en contenir moins. Pour arrêter une lecture ou une copie, sélectionnez **Annuler** dans le gestionnaire de tâches de QGIS.

Une couche stocke un seul type de géométrie. Quand une entité a un autre type, elle conserve ses attributs mais n'a pas de géométrie, et l'extension indique combien d'entités sont concernées. Un fichier Parquet sans colonne de géométrie se charge comme une table avec toutes ses lignes, quelle que soit la zone.

L'extension supprime un GeoPackage quand vous retirez la dernière couche qui le lit, sauf si vous avez modifié ses entités. Un projet enregistré conserve chaque couche GeoParquet comme un lien vers son fichier source et sa zone. À l'ouverture du projet, l'extension copie à nouveau les entités.

Une couche que vous avez modifiée s'ouvre avec vos modifications. Elles restent dans le dossier de profil QGIS de votre ordinateur, et l'extension le signale quand vous enregistrez le projet. Sur un autre ordinateur, la couche affiche son fichier source, et l'extension vous avertit. Pour partager les modifications, exportez la couche.

Quand le fichier source change, faites un clic droit sur la couche et sélectionnez **Actualiser depuis la source**. L'extension copie à nouveau les entités, et la couche garde son style, son filtre et sa place dans le projet. Si la couche a des modifications, l'extension demande avant de les abandonner.

## Choisir les lignes et les colonnes

Pour un jeu de données avec du GeoParquet, sélectionnez **Choisir les lignes et les colonnes…** dans le menu du bouton principal. Une fenêtre s'ouvre. Sa page **Choisir** définit ce que garde un chargement GeoParquet, et sa page **SQL** affiche la requête DuckDB qui correspond au choix. **Aperçu des lignes** et **Copier le SQL** fonctionnent sur les deux pages.

| Contrôle | Usage |
|---|---|
| Fichier | Le fichier GeoParquet à interroger, quand le jeu de données en a plusieurs |
| Lignes | Une expression QGIS, comme `"type" = 'school'`. Sélectionnez **ε** pour la construire à partir des colonnes du fichier |
| Colonnes | Une case à cocher par colonne. **Toutes** et **Aucune** changent toutes les cases. La géométrie se charge toujours |
| Aperçu des lignes | Les 100 premières lignes correspondantes, dans un tableau, sans nouvelle couche |
| Copier le SQL | Un script pour la ligne de commande DuckDB qui écrit le même GeoPackage |

Le filtre peut utiliser des comparaisons, `IN`, `LIKE`, `ILIKE`, `IS NULL`, `AND`, `OR` et `NOT`. L'extension passe chaque valeur à DuckDB comme paramètre, jamais comme texte SQL. La requête se met à jour pendant la saisie et ne lit que la zone d'intérêt. Le script copié installe les extensions DuckDB et crée le secret S3 dont a besoin un bucket qui a un point dans son nom.

Un choix s'applique tout de suite. Une ligne au-dessus du bouton principal indique alors ce que garde le prochain chargement, par exemple **Charge 2 colonnes sur 14, uniquement les lignes où "cod_estado" = 'MT'.**, et le bouton devient **Charger les données**. **Télécharger…** écrit le fichier choisi comme un GeoPackage avec les mêmes lignes et colonnes. Sélectionnez **Effacer** au bout de cette ligne pour charger de nouveau toutes les lignes et colonnes.

Pour écrire la requête vous-même, ouvrez la page **SQL**, cochez **Écrire mon propre SQL**, puis modifiez le `SELECT`. Il doit renvoyer la géométrie dans une colonne qui porte le nom de géométrie du fichier. L'extension accepte une seule instruction `SELECT` et refuse tout autre texte avant que DuckDB l'exécute. Votre SQL remplace les lignes, les colonnes et la zone d'intérêt.

Un projet enregistré garde le filtre, les colonnes et votre SQL. Le SQL d'un projet peut lire des fichiers de votre ordinateur et les envoyer à un autre serveur. À l'ouverture du projet, l'extension affiche ce SQL en entier et demande avant de l'exécuter. **Garder la couche vide** n'exécute rien.

## Répéter un chargement hors de QGIS

Le menu du bouton principal contient **Copier comme commande GDAL** quand le jeu de données s'ajoute comme un COG, comme un fichier FlatGeobuf, GeoJSON ou CSV, ou comme une seule couche de plusieurs items. La commande fait le même travail hors de QGIS avec `gdal_translate`, `ogr2ogr`, ou `gdalbuildvrt` et `gdalwarp`. Pour une mosaïque, l'extension trouve d'abord les COG de la zone d'intérêt, comme **Ajouter en une seule couche**, avec la même date la plus récente d'une pile. Les commandes écrivent la zone dans `clip.geojson` pour la découpe.

## Charger du GeoParquet partitionné

Un grand jeu de données peut se diviser en de nombreux fichiers GeoParquet, que le catalogue décrit avec un seul motif glob comme `s3://bucket/data/country=*/*.parquet`. L'extension lit le glob dans le `partition:glob` de la collection, ou dans une ressource de données dont le href contient `*`. DuckDB lit ensuite tous les fichiers comme une seule table, et ajoute les clés de partition, comme `country`, en colonnes.

HTTPS ne peut pas lister les fichiers d'un dossier, donc DuckDB a besoin du glob sous forme d'URL `s3://` ou `gs://`. L'extension convertit les adresses HTTPS d'Amazon S3 et de Google Cloud Storage vers ces formes. Un glob ou un href `s3://` sur un autre point d'accès S3, comme Source Cooperative, prend son adresse HTTPS dans les `storage:schemes` du catalogue. Pour un glob sur un autre serveur HTTPS, **Charger toutes les données** lit à la place le fichier GeoParquet de chaque item de la zone. L'extension trouve les items dans le `collection-mirror` de la collection quand elle en a un. Sinon, elle lit les documents des items, 32 à la fois. Quand le catalogue ne donne ni glob de bucket ni items, **Charger toutes les données** est désactivé, et son info-bulle en indique la raison.

Les couches PMTiles lisent leurs tuiles depuis le service de tuiles de Portolan à `https://tiles.portolan-sdi.org` quand il sert l'archive. Le service donne chaque archive du registre sous forme de tuiles vectorielles simples, donc QGIS ne lit ni l'en-tête ni le répertoire de l'archive. Quand le service ne sert pas l'archive, la couche lit par un serveur local que l'extension exécute sur `127.0.0.1`. Les styles du catalogue dessinent les deux sortes de couche. Un projet enregistré les reconnecte à sa réouverture.

## Ajouter les fichiers de plusieurs items en une seule couche

Une collection dont les enfants sont tous des items a **Ajouter en une seule couche**. L'action s'affiche aussi pour un catalogue ou une collection avec un miroir stac-geoparquet de ses items, à n'importe quelle profondeur en dessous, et pour chaque sous-catalogue d'une collection. Le miroir est une ressource `collection-mirror`, ou un lien `rel: items` vers un fichier Parquet. L'extension trouve les items qui intersectent la zone d'intérêt et se trouvent dans les années de **Dates**. De chaque item, elle lit d'abord le COG avec le rôle `visual`. Sinon, elle empile les COG dont les bandes ont le `eo:common_name` red, green et blue, en une image en couleurs vraies. Sinon, elle lit le premier COG, puis le fichier GeoParquet. DuckDB copie les items GeoParquet dans un seul GeoPackage, comme le fait **Charger toutes les données**. Pour les items COG, l'extension construit un VRT GDAL. Avec une vue de la carte ou une zone, le VRT découpe la mosaïque selon celle-ci. La couche n'affiche alors que les pixels à l'intérieur. Le découpage conserve le SCR et les pixels des COG. QGIS ajoute le VRT comme une seule couche raster et ne lit que les tuiles à l'écran.

Pendant que GDAL ouvre les COG, la barre montre la part des fichiers ouverts et le temps restant.

Quand la collection a un miroir stac-geoparquet, DuckDB y lit les emprises et les dates des items en une seule requête. L'extension télécharge un miroir de 16 Mo au plus, utilise la copie pour toutes les recherches de la session et la supprime à la fermeture de QGIS. Le miroir liste les fichiers et ne contient aucune image. Pour un sous-catalogue, l'extension lit les catalogues qu'il contient pour trouver les liens vers ses items, puis prend ces items dans le miroir de la collection. Un item peut contenir un index stac-geoparquet d'autres items, comme un index pour chaque trimestre d'une année. Cet index a les colonnes `assets` et `links`. L'extension lit les colonnes dans le fichier, ou dans les `table:columns` de la collection quand son `partition:glob` nomme le fichier. L'extension lit les lignes de tous ces index en une seule requête DuckDB, et leurs items entrent dans la mosaïque. **Voir sur la carte** et **Charger toutes les données** laissent de côté un index, car ses lignes ne sont pas les données. Sans lui, ou sans DuckDB, l'extension lit chaque document d'item, y compris dans les sous-catalogues. Au-delà de 500 fichiers, l'extension demande d'abord, car GDAL ouvre chaque fichier pour construire le VRT.

Certaines collections stockent un ensemble de tuiles à plusieurs dates, comme une carte du monde par année. Une couche ne peut afficher qu'une date à chaque endroit. Quand l'empreinte d'un item revient à des dates différentes, **Ajouter en une seule couche** garde la date la plus récente de cette empreinte dans la plage de **Dates**. Quand la moitié des empreintes ou plus se répètent, la barre de messages indique cette date et le nombre de dates. Pour ajouter une autre année, mettez cette année dans les deux champs de **Dates**. Les tuiles qui couvrent chacune leur propre zone, à des dates différentes, restent toutes dans la mosaïque.

Les tuiles d'une collection peuvent utiliser des SCR différents, comme deux zones UTM. GDAL laisse hors d'un VRT un fichier dans un autre SCR. L'extension reprojette les fichiers d'un SCR moins courant vers le SCR le plus courant, pour qu'ils restent dans la mosaïque. Le VRT garde les aperçus, donc QGIS lit de petites tuiles d'aperçu pour une vue large.

Le VRT va dans le même dossier temporaire que les GeoPackages, et l'extension le supprime avec la dernière couche qui le lit. Un projet enregistré conserve les URL des COG et le découpage, et l'extension reconstruit le VRT à l'ouverture du projet.

## Créditer les données

Chaque couche ajoutée par l'extension porte son crédit dans **Propriétés de la couche > Métadonnées** : le titre, la description, la licence, l'éditeur et les liens vers la collection et la licence. L'éditeur est l'organisation qui a produit les données, car la plupart des catalogues enregistrés sont des miroirs hébergés par une autre organisation. L'extension utilise le texte de crédit du champ `attribution` de la collection lorsqu'il existe. Sinon, elle utilise les `providers` ayant le rôle `licensor`, puis `producer`. Lorsque la licence n'a pas de nom standard, le crédit donne le lien vers ses conditions.

La décoration **Étiquette de copyright**, sous **Vue > Décorations**, et les mises en page lisent ce crédit. Dans une étiquette de mise en page, `[% array_to_string(map_credits('Map 1')) %]` affiche le crédit de chaque couche de **Map 1**. Dans la décoration, `[% array_to_string(array_distinct(array_filter(array_foreach(@map_layers, to_string(layer_property(@element, 'attribution'))), @element <> ''))) %]` montre le crédit de chaque couche de l'extension.

**Copier la citation**, dans le menu **⋯**, copie l'éditeur, l'année, le titre et l'URL du jeu de données sous forme de texte. Lorsque la collection donne sa propre citation dans `sci:citation`, l'action copie ce texte. Lorsque la collection ne donne pas sa date de publication dans `published`, la citation n'a pas d'année.

Chaque couche enregistre aussi les fichiers qu'elle lit, dans deux propriétés personnalisées. Un script peut s'en servir pour savoir quelle version d'un jeu de données une carte affiche.

| Propriété personnalisée | Valeur |
|---|---|
| `portolan/collection_url` | L'URL de la collection |
| `portolan/source_files` | Une liste JSON avec un objet par fichier : `href`, l'identifiant de l'item dans `item`, `checksum`, `size` et `updated`. Un objet omet ce que le catalogue ne donne pas. Avec des tuiles d'image, la liste contient aussi un fichier que QGIS n'a pas pu ouvrir, et le journal donne son nom |

## Télécharger

**Télécharger…**, dans le menu du bouton principal, enregistre le nœud choisi et tout ce qui se trouve en dessous dans la zone d'intérêt, après avoir affiché le nombre de fichiers et la taille connue. Il laisse de côté chaque item dont l'emprise se trouve hors de la zone, et chaque item hors des **Dates** d'une collection d'items. Il indique combien il en a laissé de côté. Avec une vue de la carte ou une zone, il enregistre chaque fichier GeoParquet en GeoPackage qui ne contient que les entités de la zone. Le GeoPackage prend le nom du fichier avec une extension `.gpkg`.

**Télécharger…**, à côté d'une sélection dans **Fichiers**, enregistre en entier les fichiers que vous avez sélectionnés, quelle que soit la zone.

Une ressource GeoParquet partitionnée se télécharge sous la forme de chaque fichier que son glob désigne, que DuckDB liste d'abord. Avec une vue de la carte ou une zone, elle se télécharge en un seul GeoPackage, nommé d'après le dossier qui contient les partitions.

La barre compte les octets téléchargés quand le catalogue donne la taille de chaque fichier, et sinon les fichiers. Elle montre le temps restant.

L'extension enregistre chaque fichier dans le dossier que vous choisissez, au même chemin relatif que dans le catalogue, donc la copie s'ouvre comme un catalogue STAC local. Après chaque téléchargement, l'extension vérifie le fichier avec sa `file:checksum` quand le catalogue en donne une. Une seconde exécution ignore les fichiers déjà complets, donc elle reprend un téléchargement interrompu.

### Mettre à jour un téléchargement

Pour voir ce qui a changé depuis un téléchargement, sélectionnez **Internet > Portolan Registry > Rechercher les mises à jour d'un téléchargement…** et choisissez le dossier. L'extension compare son relevé du téléchargement avec le catalogue. Elle relit le catalogue, mais elle ne lit pas le contenu de vos fichiers.

La fenêtre liste chaque fichier qui diffère, avec la raison :

| Raison | Ce que cela signifie | Ce que fait **Mettre à jour** |
|---|---|---|
| Modifié dans le catalogue | La somme de contrôle, la taille ou la date de mise à jour est différente | Télécharge à nouveau le fichier |
| Nouveau dans le catalogue | Le catalogue a ajouté le fichier après votre téléchargement | Télécharge le fichier |
| Absent du dossier | Vous avez déplacé ou supprimé le fichier | Télécharge à nouveau le fichier |
| Non vérifié | Le catalogue ne donne ni somme de contrôle ni date de mise à jour, ou l'extension n'a pas trouvé le fichier dans le catalogue | Rien |
| N'est plus dans le catalogue | Le catalogue a retiré le fichier | Rien. Votre copie est conservée. |

**Mettre à jour** ne télécharge que ces fichiers. Un fichier n'est remplacé que lorsque le nouveau est complet, donc un téléchargement en échec laisse votre copie telle quelle. Si vous avez modifié un fichier sur votre ordinateur, l'extension demande avant de le remplacer.

Le relevé est le fichier `.portolan-download.json` du dossier. Un dossier créé par une version antérieure de l'extension n'en a pas. Téléchargez-y à nouveau les données pour en créer un.

## Utiliser le panneau Explorateur

Le panneau **Explorateur** de QGIS a une entrée **Portolan**. Elle liste les éditeurs du registre. Ouvrez un éditeur pour voir son catalogue sous forme d'arborescence. Lorsque tous les enfants d'une collection sont des items, une seule entrée, telle que **240 fichiers**, les représente tous. Double-cliquez dessus pour ajouter les fichiers visibles à l'écran en une seule couche. L'infobulle d'une entrée donne son URL, que demandent les outils de traitement.

Double-cliquez sur un jeu de données, ou faites-le glisser sur la carte, pour l'ajouter comme le fait **Voir sur la carte**. Un jeu de données sans PMTiles ni COG ajoute ses données complètes pour la zone visible à l'écran, ou les fichiers de ses items. Lorsque la carte ne montre aucune partie du jeu de données, il se charge en entier. La carte se déplace vers un jeu de données qu'elle ne montre pas, ou qui n'y est qu'un point. Un chargement de plus de 1 000 000 d'entités demande d'abord confirmation. La barre d'état de QGIS montre la progression. Les dates, la zone d'intérêt et le SQL du panneau Portolan Registry ne s'appliquent pas ici.

## Utiliser les outils de traitement

Le groupe **Portolan** de la boîte à outils de traitements contient deux outils. Les deux fonctionnent dans les modèles, dans les traitements par lot, dans les scripts Python et dans `qgis_process`, et il n'est pas nécessaire d'ouvrir le panneau Portolan Registry. **URL de la collection** est l'adresse du fichier `collection.json`.

**Charger une collection** (`portolan:loadcollection`) renvoie une collection en une seule couche. **Zone d'intérêt** limite le GeoParquet et les fichiers de tuiles d'image. QGIS lit les autres formats en entier. Lorsqu'une collection a plusieurs dates des mêmes tuiles, la couche garde la plus récente. Lorsqu'une collection a plusieurs fichiers d'un même format, par exemple un par État, l'outil charge le premier, et le journal donne son nom. Dans un modèle, désactivez **Ajouter la couche au projet** pour garder la couche pour l'étape suivante seulement. `qgis_process` supprime ses couches à la fin, donc utilisez-y cet outil dans un modèle qui enregistre un fichier.

| Format | Numéro | Résultat |
|---|---|---|
| Automatique | 0 | Les données complètes, sinon les tuiles vectorielles ou le raster |
| Tuiles vectorielles (PMTiles) | 1 | Une couche de tuiles vectorielles avec les styles de l'éditeur |
| Raster (COG) | 2 | Une couche raster. Les images de plusieurs items forment une mosaïque |
| GeoParquet | 3 | Une couche vectorielle copiée par DuckDB |
| FlatGeobuf, GeoJSON, CSV | 4, 5, 6 | Une couche vectorielle, lue par HTTP |

```python
layer = processing.run(
    "portolan:loadcollection",
    {
        "COLLECTION": "https://example.org/roads/collection.json",
        "EXTENT": "11.2,11.4,44.4,44.6 [EPSG:4326]",
    },
)["OUTPUT"]
```

**Télécharger une collection** (`portolan:downloadcollection`) enregistre dans **Dossier** une collection et tout ce qu'elle contient, comme **Télécharger…** dans le panneau. Ses sorties comptent les fichiers téléchargés, ignorés et en échec. Le journal donne la raison de chaque échec.

## Signaler un problème

**Signaler un problème avec ces données ↗**, dans le menu **⋯**, ouvre le formulaire de problème sur un jeu de données du registre sur GitHub. Le formulaire arrive avec l'ID du catalogue, le document STAC et sa page dans le navigateur, la date du jour et les versions de l'extension et de QGIS. Choisissez le type de problème, puis dites ce qui ne va pas, comment vous l'avez trouvé et pourquoi c'est important. Le registre écrit alors à la personne qui a enregistré le catalogue. L'extension n'envoie rien elle-même. L'action s'affiche seulement pour un catalogue qui a un ID dans le registre.

**Signaler un bogue de l'extension**, dans **Internet > Portolan Registry** et dans le menu **⋯**, ouvre le formulaire de problème de l'extension sur GitHub. Ses champs couvrent ce qui n'a pas fonctionné, les étapes dans QGIS et pourquoi c'est important. Le champ **Version** arrive avec les versions de l'extension, de QGIS, de Qt, de Python, de GDAL et de DuckDB, et le système d'exploitation. Il vous faut un compte GitHub pour envoyer l'un ou l'autre formulaire.

## Utiliser un autre registre ou navigateur

L'extension lit le registre Portolan à `https://registry.portolan-sdi.org/v0.1/catalogs.json` et renvoie au navigateur à `https://browser.portolan-sdi.org/`. Pour diriger l'extension vers un miroir, ouvrez **Préférences > Options > Avancé**. Définissez `PortolanRegistry/registry_url` pour le registre, `PortolanRegistry/browser_url` pour le navigateur ou `PortolanRegistry/tile_service_url` pour le service de tuiles, puis redémarrez QGIS. Un `PortolanRegistry/tile_service_url` vide désactive le service de tuiles, et chaque couche PMTiles lit par le serveur local.

La recherche de collections nécessite un lien dans le document du registre avec `rel: "data"` et `type: "application/vnd.apache.parquet"`. Le lien pointe vers un index des catalogues dans la structure de la [spécification Portolan en incubation](https://github.com/portolan-sdi/portolan-spec/blob/main/specs/incubating/stac-geoparquet.md). Un miroir sans ce lien fonctionne, et sa zone de recherche filtre les éditeurs.
