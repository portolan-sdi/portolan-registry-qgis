# Changelog

## Unreleased

## 0.5.0 - 2026-12-24

- **Check a download for updates…** in **Web > Portolan Registry** compares a download folder with its catalog. It lists the changed, new, missing, and removed files, and **Update** downloads only the ones that differ. The check reads the catalog and a record that each download now saves, not the contents of your files.
- **Refresh from source** in the menu of a GeoParquet layer copies its features again and keeps the style of the layer.
- A project keeps the edits that you make to a GeoParquet layer. Before, the layer dropped them when the project opened. The edits stay on your computer, and the plugin warns you when a project opens without them.
- **Add as one layer** works on a sub-catalog of a collection. In GLC_FCS30D, select **Land cover 2022** to add all the tiles of that year in the area of interest. Before, only the innermost catalogs, which hold 10° of longitude each, had the action. The Processing tool **Load collection** takes the URL of such a sub-catalog too.
- **Add as one layer** and **Files** find the items of a collection faster. The plugin downloads a small stac-geoparquet mirror once for each session. In GLC_FCS30D, a second search takes less than 0.1 seconds.
- The registry opens as a panel that docks beside the map. Float it, and it becomes a window. A wide panel shows the collections and the open dataset side by side, and a narrow one shows one of them at a time.
- One button adds a dataset to the map. Its menu lists the other actions, such as **Load full data** and **Download…**, and says what each one does. When you choose an area, the button reads **Load data in area**.
- A dataset opens on an **Overview** page. **Columns** and **Files** are pages of their own, and the area and the dates sit next to the button. The line under the title names the organizations that made the data and the day of the last update.
- **Choose rows and columns…** opens the filter, the columns, and the SQL in a window of their own. **All** and **None** set every column at once.
- **Publishers**, **Favorites**, and **Recent** are three lists that you switch between. When a search of the map view finds nothing, **Search everywhere** drops that filter.
- **Zoom to this dataset**, **Copy citation**, **Open in Portolan browser**, and the reports of a problem or a bug moved to the **⋯** menu.
- **Map extent** is now **Map view**, **All files** is **Files**, **Add selected** is **Add to map**, and **Item dates** is **Dates**.
- The QGIS **Browser** panel has a **Portolan** entry with the publishers and their catalogs. Double-click a dataset, or drag it onto the map, to add it as **View on map** does.
- The Processing toolbox has a **Portolan** group. **Load collection** returns a collection as a layer, limited to an area of interest, for models and scripts. **Download collection** saves a collection to a folder. Both work without the Portolan Registry window.
- Each layer that the plugin adds has its title, description, license, publisher, and collection URL in **Layer Properties > Metadata**. The copyright decoration and print layouts show the publisher and the license. The publisher is the organization that made the data, not the host of the mirror.
- **Copy citation** copies the publisher, year, title, and URL of a dataset, or the citation that the publisher wrote.
- Each layer records the files it reads, with the item ID, checksum, size, and update time of each file, in the custom properties `portolan/collection_url` and `portolan/source_files`.
- The search box finds catalogs by license again. The registry export changed the form of its license list, and the plugin read no license from it.
- **Files** lists the items of a collection in an area. Choose an area, and a checkbox such as **Only files in the map view** turns on. The line next to it counts the files in the area and all files, such as **37 of 19,336**.
- Each item row shows the item's date, title, and ground sample distance, newest first. DuckDB reads them from the stac-geoparquet mirror in one query, so OpenAerialMap lists the items of all its year catalogs. Without a mirror, the plugin reads up to 5,000 item documents.
- **Add as one layer** follows a stac-geoparquet index of items that an item holds. The Sentinel-2 quarterly cloudless mosaics now add their imagery, not the footprints of the tiles. One DuckDB query reads the rows of all the indexes.
- **Add as one layer** reads the `visual` COG of an item first. Else it stacks the red, green, and blue COGs from `eo:common_name` into one true-color layer. **Copy as GDAL command** builds one VRT for each band and stacks them with `-separate`.
- A mosaic warps the files in a less common CRS to the most common CRS, so tiles across two UTM zones join one layer. The VRT keeps overviews, so a wide view reads small tiles.
- **View on map** and **Load full data** leave out a stac-geoparquet index of items. Before, NAIP loaded its index of overview files as the data.
- In a collection of items, a row in **Files** adds the item's `overview` COG when the item's data is an index of items. Each Sentinel-2 quarter now adds its browse mosaic, not the GeoParquet index of its tiles.
- The plugin marks an item's GeoParquet file as an index when the collection's `partition:glob` names the file and the collection's `table:columns` describe an index. **Add as one layer** then reads no file to learn its kind.
- An `s3://` href or `partition:glob` takes its HTTPS address from the catalog's `storage:schemes`. Before, the Source Cooperative glob of the Sentinel-2 mosaics resolved to an Amazon S3 host that answers 404.
- PMTiles layers read their tiles from the Portolan tile service at `https://tiles.portolan-sdi.org` when it serves the archive. QGIS then reads no archive header or directory. Other archives read through the loopback server, as before. Set `PortolanRegistry/tile_service_url` to another service, or to an empty value to turn the service off.
- **Add as one layer** uses less memory for a large stac-geoparquet mirror. For the 623,475 items of the Fields of the World `fr_2017` benchmark, the peak fell from 4.7 GB to 1.8 GB.
- A background read no longer waits forever when QGIS drops its task from the queue. Before, on rare occasions, the window kept loading and showed no error.
- **Load full data** for the map view works when the map shows the whole world, as in an empty project. Before, it could stop with "Could not transform bounding box to target CRS", or leave out features near 180 degrees.
- A search for the files of a collection says that no file lies in the chosen area. Before, it said "Could not list the files" and gave no reason.
- The map moves to a new layer that is only a speck on it, such as the data of one town on a map of the world. Before, the map moved only to a layer outside it.

## 0.4.0 - 2026-12-07

- The search box finds collections in every registered catalog. A collection matches on its title, ID, keywords, description, or catalog title, and the search ignores case and accents. Select a result to open its catalog with the tree expanded down to the collection. The search reads the registry's `collections.parquet` index with DuckDB. Without DuckDB or the index, the box filters the publishers, and a note says why.
- **Dates…** next to **In map extent** keeps the collections from a range of years. **Keep undated data** decides about collections that give no dates.
- **Item dates** in a collection of items keeps only the items from a range of years. The item list, **Add as one layer**, and **Download** use the range.
- The star next to a collection name adds it to **Favorites**. **Recent** lists the last 10 collections you opened. Both lists show above the publishers, and QGIS keeps them between sessions.
- **Columns** in the details lists the name, type, and description of each column from `table:columns`.
- **View on map** adds a collection's `overview` COG when the collection has no PMTiles and no data COG of its own. Copernicus DEM, GLC-FCS30D, and Global Surface Water show their whole-world preview in one click. **All files** lists the overview too.
- When the items of a collection give full detail, **View on map** picks by zoom. Zoomed out, it adds the preview, named **(preview)**. Zoomed in, it adds the item files on screen as one layer, named **(full detail)**. A zoom past a preview layer's pixels offers **Show full detail here** in the message bar.
- The default registry URL is `https://registry.portolan-sdi.org/v0.1/catalogs.json`. A saved `PortolanRegistry/registry_url` still applies.
- **Add as one layer** works for a catalog or collection with a stac-geoparquet mirror of its items, at any depth. The mirror is a `collection-mirror` asset or a `rel: items` link to a Parquet file. A collection of year catalogs, such as GLC-FCS30D, now adds as one layer.
- When the same tiles repeat at many dates, **Add as one layer** and **Copy as GDAL command** keep the latest date in **Item dates**. The message bar names the date. Set **Item dates** to add another year.
- The DuckDB install command for the Flatpak QGIS runs `ensurepip` before `pip`. The Flathub build of QGIS 4.4 does not include pip, so the old command failed with `No module named pip`. The install page gives the `QGIS4` profile folder for QGIS 4.
- **Load full data** loads the GeoParquet file with geometry when a collection also holds Parquet tables, as the Argentine census does. When one `table:columns` list covers several files, the plugin reads the metadata of each file first, and the button waits until it knows. The badges in **All files** say which file is a table.
- The publisher list leaves out the catalogs that the registry removed, and the publisher count leaves them out too. A catalog that its publisher deprecated shows a **Deprecated** label. Its tooltip gives the date, the reason, and the catalog that replaces it.

## 0.3.1 - 2026-10-20

- QGIS does not freeze when a background read ends while the window updates. A thumbnail, a catalog document, or a PMTiles tile read could stop QGIS at random before.

## 0.3.0 - 2026-10-20

- **Add to map** has a **SQL** tab for GeoParquet. Filter the rows with a QGIS expression, select the columns, preview the first 100 rows, and copy the DuckDB query as a script. **Write my own SQL** replaces the choice with your own `SELECT`. Loads, downloads, and saved projects keep the choice, and a project asks before it runs SQL that its author wrote.
- **Copy as GDAL command**, in the arrow menu next to **View on map**, **Load full data**, and **Add as one layer**, copies the `gdal_translate`, `ogr2ogr`, or mosaic commands that do the same outside QGIS.
- **Zoom to Layer** on a PMTiles layer frames the data instead of the whole world. The layer properties show the extent of the archive.
- The plugin shows its window, messages, and plugin manager description in Spanish and French when QGIS runs in either language. Numbers and file sizes use that language's separators.
- The documentation site is available in Spanish at `/es/` and in French at `/fr/`, with a language menu in the header.
- **Load full data** reads partitioned GeoParquet that a `partition:glob` or `glob` asset names. DuckDB reads an `s3://` or `gs://` glob directly. For a glob that only HTTPS serves, the plugin loads the GeoParquet file of each item in the area of interest. **Download** lists and saves the partition files.
- A partitioned Source Cooperative product loads from the bucket prefix that the Source Cooperative API gives, such as `tge-labs/ftw-global-data/` for `ftw/global-data`.
- When an `s3://` glob names a bucket that Amazon S3 does not have, the message says so and says that the catalog gives no other endpoint.
- A clipped GeoParquet load counts and copies the features faster. A load of 17 files takes about 33 seconds instead of 584.
- GeoParquet loads, COG mosaics, and downloads show the percentage done and the time left.
- **Add as one layer** also adds a collection of GeoParquet items. Item rows show any data file.
- A style that gives a `pmtiles://` tiles template loads, and the plugin matches a style to its archive by file name.
- Relative links resolve against the final URL after a redirect.
- **Load full data** finds the geometry of a GeoParquet file without geo metadata in a WKB column named `shape` or `geog`, the same names that the STAC table columns use.
- A PMTiles style or sprite on an S3 website endpoint loads over HTTPS, as the catalog itself does.
- **Cancel** stops the search for the files of a mosaic, the build of the mosaic, and the listing of the files to download. Before, it stopped only a download. The progress bar shows while the mosaic builds.
- **Report a problem ↗** under **Details** opens the registry's dataset problem form on GitHub, filled with the catalog ID, the dataset URL, the date, and the plugin and QGIS versions. The button shows only for a catalog that has an ID in the registry.
- **Report a bug** in **Web > Portolan Registry** and in the window header opens the plugin's problem form on GitHub, with the plugin, QGIS, Qt, Python, GDAL, and DuckDB versions and the operating system filled in.

## 0.2.0 - 2026-10-11

- The plugin is no longer marked experimental, so the QGIS plugin manager lists it without the experimental option.
- The registry opens in a window instead of a side panel. You can pan the map while it is open. It keeps its size, its divider, and the open state of its sections between sessions.
- The details pane shows the dataset's name with **Zoom to** and **Open in Portolan browser ↗** next to it. The browser shows every file and all the metadata that the plugin leaves out.
- The details show in four sections that you can close: **About**, **Add to map**, **All files**, and **Details**. **All files** starts closed.
- **About** shows the thumbnail, or a map of the extent when there is no thumbnail.
- **Details** is one list: publisher, license, size, documentation, source, and a link to the browser. Each link shows once. A license value of `other` shows as **Custom terms**.
- The status filter and the STAC type, ID, and extent coordinates are gone from the window.
- **Add to map** starts with the area of interest: everything, the map extent, a drawn polygon, or the polygons of a layer.
- **View on map** adds the PMTiles, else a COG. **Load full data** adds the GeoParquet, else the FlatGeobuf, GeoJSON, or CSV. Each tooltip names the format first.
- **Load full data** copies only the GeoParquet features that intersect the area of interest. A feature that crosses the edge of the area stays whole. A saved project copies the same area again.
- A collection of COG items shows as one **N files** row in the tree. **Add as one layer** adds the COGs in the area of interest as one layer, clipped to the area. A saved project builds the layer again.
- **Download** saves everything in the area of interest. It leaves out items outside the area, and it saves each GeoParquet file as a GeoPackage of the features in the area.
- **All files** lists only the files QGIS can open, each one once. It leaves out styles, thumbnails, upstream `source` files, earlier `archive` extracts, and item indexes. **Add selected** and **Download selected** act on the selected files, whole.
- A check mark shows on each file that a layer in the project already reads.
- CSV files open over HTTP, as points when the header names longitude and latitude columns in degrees.
- A Parquet file with no geometry column shows as **Parquet** and loads as a table with **Load table**.
- When a new layer lands outside the map, the map moves to it.
- Right-click a publisher to open its catalog in the browser. The QGIS setting `PortolanRegistry/browser_url` points the links at a browser mirror.
- A click that must wait for a running task says so. An error after a task ends goes to the QGIS message log.
- COGs open when the GDAL setting `CPL_VSIL_CURL_ALLOWED_EXTENSIONS` is set. A file that the setting blocks gets a message that names the setting.
- A COG that failed to open once opens on the next try. COG reads retry HTTP 429, 500, 502, 503, and 504. When GDAL cannot read a file, the message gives the reason, such as an HTTP status.
- COG, GeoJSON, and FlatGeobuf files open with no directory listing and no side-car probes. GDAL ignores external side-car files such as `.ovr` and `.aux.xml`.
- GeoParquet loads through a GeoPackage that DuckDB writes. A million polygons from a local file load in 2 seconds instead of 19, QGIS stays responsive, and memory use drops from 1.9 GB to 380 MB.
- A GeoParquet load has no feature limit. Above 1,000,000 features, the window asks first.
- GeoParquet files with date or timestamp columns load their features, and an attribute named `geom` loads. A feature whose geometry type does not fit the layer keeps its attributes, and the window reports the count.
- A saved project copies its GeoParquet layers again when it opens. On QGIS 3.34, such a layer shows as unavailable until the copy ends.
- PMTiles layers carry each of the collection's MapLibre styles as a named QGIS style. Switch styles from the layer's **Styles** menu. A PMTiles layer opens the archive you selected.
- Styles that name their archive as a relative path, such as `../tiles.pmtiles`, apply to the tiles. So do styles whose vector source has no `url`.
- PMTiles layers draw faster when you pan, and QGIS keeps their tiles in its disk cache. A server that sends `Cache-Control: no-store` keeps its tiles out of the cache.
- On QGIS 3.34 and 3.36, a PMTiles archive behind a redirect reads only the bytes it needs, and a server that ignores HTTP range requests is refused.
- Downloads list eight catalog documents and fetch three files at the same time. A cancelled listing asks nothing. A file whose local path an earlier file already uses, such as `Data.tif` and `data.tif`, is reported as a failure.

## 0.1.1 - 2026-10-09

- Each GitHub release has a plugin ZIP that installs in QGIS.
- The QGIS plugin manager shows the changes in each release.

## 0.1.0 - 2026-10-07

- A layer that fails to open shows GDAL's reason. A missing codec, such as LERC in the QGIS Flatpak, names the codec and what to do.
- Registry panel with text, status, and map-extent filters. Each catalog shows a map of its extent and its logo.
- Catalog page with the catalog tree, collection icons, thumbnails, details, and an asset list with format badges.
- Pages of 25 catalogs and 50 tree entries.
- PMTiles vector tile layers styled with the collection's MapLibre style.
- GeoParquet layers through DuckDB, limited to the map extent by default.
- COG, GeoJSON, and FlatGeobuf layers over HTTP.
- Downloads that keep the catalog layout and verify `file:checksum`.
