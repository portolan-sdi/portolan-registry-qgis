# Use

Open the panel from **Web > Portolan Registry** or the toolbar button. It docks at the right of the map. Drag its title bar to dock it elsewhere or to float it as a window. Double-click the title bar of the floating panel to dock it again. QGIS keeps its place from one session to the next.

A wide panel shows the collections of a publisher beside the open dataset. A narrow panel shows one of them at a time, and the button at its top left goes back.

The **⋯** menu at the top right holds the actions that you need less often. **Refresh the registry** reads the registry again.

## Find a collection

Type in the search box at the top of the panel to search the collections of every registered catalog. A collection matches when each word you type appears in its title, ID, keywords, or description, or in the title of its catalog. The search ignores case and accents, so `historicos` finds **Edificios históricos**. A title match comes first, then a keyword, the catalog title, and the description.

Each result has a small map of its extent. Under its title, a second line names the organization that made the data. A wide panel also shows its years and its license. Select a result to open its catalog with the tree expanded down to the collection. **In map view** keeps the collections that overlap the map. When nothing there matches, **Search everywhere** drops that filter. Clear the box to see the publishers again.

The search reads `collections.parquet`, the catalog index that the registry publishes. The plugin reads the columns of the index that the search needs with DuckDB, once per session, and then searches on your computer. Without the index, the box filters the publishers by name or license:

| Case | The box |
|---|---|
| DuckDB is not installed | Filters the publishers. A note under the box links to the install steps. |
| The index cannot be read | Filters the publishers. A note gives the reason and a **Retry** link. |
| The registry links no index | Filters the publishers. |

### Filter by date

**Dates** next to **In map view** opens a choice of years. Set the first year, the last year, or both. The search keeps each collection whose temporal extent overlaps the years. It also keeps a collection with no dates, unless you clear **Include data without dates**. The button then shows the range, such as **Dates: 2020–**, and **Clear** removes it. A range of years with an empty box lists every collection from those years.

The same years apply inside a collection of items, and inside a collection whose stac-geoparquet mirror lists its items. The **Dates** button at the bottom of the panel shows them, and changes them too. **Files**, **Add as one layer**, and **Download…** keep only the items whose `datetime`, or `start_datetime` and `end_datetime`, overlap the range.

### Favorites and recent collections

The star next to the name of a collection adds it to **Favorites**. Select the star again to remove it. **Recent** lists the last 10 collections you opened. With an empty search box, the buttons above the list switch between **Publishers**, **Favorites**, and **Recent**. Select a collection to open it in its tree. Right-click a collection in either list to remove it. QGIS keeps both lists from one session to the next.

## Find a publisher

With an empty search box, the panel lists the registry's publishers. Each row shows a small map with the catalog's extent and the organizations that made the data. A wide panel also shows the collection count and the size. A catalog whose extent covers most of the world tints the land instead of drawing a box. Select **In map view** to keep the catalogs that overlap the map.

The list leaves out the catalogs that the registry removed. A **Deprecated** label marks a catalog that its publisher retired. Hold the pointer over the row to see when and why. When the registry records a successor, the tooltip shows its title too.

The list adds more publishers as you scroll. Right-click a publisher and select **Open in Portolan browser** to see its catalog in the [Portolan browser](https://browser.portolan-sdi.org/).

Select a publisher to open its catalog. The header shows the catalog and its logo, and the tree below lists its collections. The tree lists 50 entries at a time, with a **Show 50 more** row for the rest. When the title of an entry starts with the title of its parent, the tree shows only the rest. **Publishers** at the top left goes back to the list.

A collection whose children are all items, such as a set of image tiles, shows one row such as **240 files** instead of one row per item. Select the collection or that row, then use **Add as one layer**. **Files** lists the data file of each item, such as a COG or a GeoParquet file, 50 at a time, with a **Show more** row. Select one to add or download that file alone.

Some collections keep their items in sub-catalogs, such as one catalog for each year. The tree shows those sub-catalogs. When the collection has a stac-geoparquet mirror of its items, select the collection and use **Add as one layer** to add the items of every sub-catalog at once. **Files** then lists the items of every sub-catalog too. To add one sub-catalog, such as all the tiles of one year, select it and use **Add as one layer**.

### List the items in an area

Each row in **Files** can show the title and the date of its item, and the ground sample distance when the catalog gives one, as in **2024-05-12, 5 cm**. The rows look like this when a filter applies, or when a stac-geoparquet mirror lists the items. The newest items come first.

To list only the items in an area, choose an area at the bottom of the panel. The checkbox at the top of **Files**, such as **Only files in the map view**, then turns on. The line next to it gives the number of files in the area and the number of all files, as in **37 of 19,336**. Turn off the checkbox to list every item again. **Everything** turns the filter off. When the area is the map view, a move of the map lists the items again. Without an area, the checkbox chooses the map view. The list also keeps only the items in **Dates**.

With a stac-geoparquet mirror, DuckDB finds the items in one query, and the list shows the newest 10,000. Without the mirror, or without DuckDB, the plugin reads up to 5,000 item documents, down through the sub-catalogs. The search starts when **Files** is open.

## See the details

A dataset shows its title, the organizations that made it, and the day of its last update. Up to three pages show below:

- **Overview** shows the thumbnail, or a map of the extent when there is no thumbnail, and the first lines of the description. **More** shows the rest. The list under it gives the license, the size, the number of map styles, the source, and the guide. The license, the source, and the guide link to the publisher's pages. **Source** is the page the data came from, such as a city's open data portal. A license value of `other` shows as **Custom terms**, and a link that the catalog repeats shows once.
- **Columns** lists the name, type, and description of each column that the publisher records in `table:columns`, before you load any data.
- **Files** lists the files QGIS can open, with the format and the size of each. **✓ On map** marks a file that a layer in the project already reads.

The **⋯** menu acts on the open dataset. **Zoom to this dataset** moves the map to its extent. **Open in Portolan browser ↗** opens it in the [Portolan browser](https://browser.portolan-sdi.org/), which shows every file and all the STAC metadata that the plugin leaves out.

Select the catalog header to see the catalog's own details again.

## Add data to the map

The button at the bottom right adds the data to the map. It shows the action that fits the dataset best. The arrow next to it lists every action, with a line that says what each one does.

**View on map** adds the PMTiles, or a COG when there are no PMTiles. When a collection has no data COG of its own, such as a collection of image tiles, it adds the COG with the `overview` role. That file is a preview. It shows the whole dataset at low resolution. Use **View on map** to look at the data, because it reads only the tiles on screen and draws with the publisher's style. **Load full data** adds the GeoParquet, else the FlatGeobuf, GeoJSON, or CSV. Use it for analysis, because it gives every feature with its full attributes. When the collection's `table:columns` name no geometry column, the file row says **Parquet** instead of **GeoParquet**, and the action reads **Load table**. Hold the pointer over an action to see the format it adds and the file.

When you choose an area, the button reads **Load data in area** and loads only that data. **View on map** stays in the menu, and shows the whole dataset.

When the items of the collection give the full data, **View on map** picks the preview or full detail by zoom. Zoomed out, it adds the preview, named after the collection with **(preview)** at the end. Zoomed in, the preview looks blurry. The button then adds the item files on screen as one layer, as **Add as one layer** does. That layer ends in **(full detail)**, after the year it keeps from a stack of dates. The preview is too coarse when one of its pixels covers more than 2 pixels of the screen. The plugin reads the pixel size from the `proj:transform` of the preview asset, with its CRS from `proj:code`, `proj:epsg`, or `proj:wkt2`. Without them, it reads the file. Away from the collection, **View on map** adds the preview, and the map moves to it. **View on map** also adds full detail when the dates of the preview fall outside the years in **Dates**. When you zoom into a preview layer past its pixels, the message bar offers **Show full detail here**. The offer shows once each time you zoom in.

Some collections store more than one Parquet file, such as a table of census figures and a GeoParquet file of the census tracts. When the collection gives one `table:columns` list for these files, the catalog does not say which file has the geometry. The plugin then reads the metadata of each file, up to 8 files. While it reads, **Load full data** is off and its tooltip says **Checking which file holds the geometry…**. **Load full data** then takes a GeoParquet file before a table, and the rows in **Files** show which file is which.

To add a different file, open **Files**, select one or more rows, then select **Add to map**. A double-click on a row adds it too. **Add to map** adds each file whole, whatever the area. **Files** lists each file once, and leaves out styles, thumbnails, upstream `source` files, earlier `archive` extracts, and each stac-geoparquet index of items, such as a `collection-mirror` asset. In a collection of items, each row adds the data file of its item. When that file is an index of items, the row adds the item's `overview` COG instead. Each quarter of the Sentinel-2 quarterly cloudless mosaics adds its browse mosaic this way.

| File | Layer |
|---|---|
| PMTiles link or asset | Vector tile layer, with the collection's MapLibre styles |
| GeoParquet | Vector layer from a GeoPackage that DuckDB writes |
| Parquet with no geometry | Table with no geometry, from a GeoPackage that DuckDB writes |
| COG | Raster layer, read over HTTP |
| GeoJSON, FlatGeobuf | Vector layer, read over HTTP |
| CSV | Point layer when the header names longitude and latitude columns, else a table, read over HTTP |

A PMTiles layer gets every MapLibre style in the collection that draws its archive, each as a named QGIS style. The collection's default style is current. To switch styles, right-click the layer, then select one under **Styles**. **QGIS default style** draws the tiles without a catalog style. A project saves every style with the layer.

In a style, `sources.<id>.url` references the archive. The plugin accepts a path relative to the style file, such as `../tiles.pmtiles`. The `pmtiles://` prefix is optional. A source with a `tiles` template such as `pmtiles://https://host/tiles.pmtiles/{z}/{x}/{y}` references the archive too. A vector source with no `url` reads the collection's archive when the collection has only one. When a style references the archive at another URL, the plugin matches the archive by its file name.

A CSV opens as points in EPSG:4326 when its first line has a longitude column (`lon`, `lng`, `longitude`, or `x`) and a latitude column (`lat`, `latitude`, or `y`). The names ignore case.

## Choose the area of interest

The **Area** button at the bottom of the panel limits the data that a load or a download reads. It shows when the dataset has GeoParquet or child nodes.

| Choice | Area |
|---|---|
| Everything | The whole dataset |
| Map view | The rectangle the map shows when the load or download starts |
| Draw on the map | A polygon that you click out on the map |
| From a layer | The polygons of a layer in the project, or its selected features only |

To draw an area, select **Draw on the map**, then click the map to add each vertex. Right-click or double-click to finish the polygon after three or more vertices. Backspace removes the last vertex, and Esc cancels. The area stays on the map until you choose another area or close the panel. **Draw again** replaces it.

When the area is not complete, the panel says why above the button and turns off the actions that need it. **View on map** reads only the tiles on screen, so it does not use the area.

## Load GeoParquet

DuckDB copies the GeoParquet features into a GeoPackage in the QGIS profile folder, and the layer reads that file. With a map view or an area, DuckDB copies only the features that intersect it. DuckDB copies a feature that crosses the edge of the area in full. When a file has a GeoParquet `bbox` column, DuckDB uses its statistics to skip row groups outside the area. A drawn or layer polygon then tests each feature against the polygon itself, not its bounding box.

The bar at the bottom of the panel shows how much of the count and the copy DuckDB has done, and the time left. DuckDB reports its progress in steps, so the bar can wait at 0% while DuckDB reads the file metadata. **Cancel** stops the read or the copy.

Loads have no feature limit. For an estimate of more than 1,000,000 features, the plugin asks first, because the copy takes time and disk space. The estimate counts the features in the area's bounding box, so the copy can hold fewer. To stop a read or a copy, select **Cancel** in the QGIS task manager.

A layer stores one geometry type. When a feature has another type, it keeps its attributes and has no geometry, and the plugin reports how many features this affects. A Parquet file with no geometry column loads as a table with every row, whatever the area.

The plugin deletes a GeoPackage when you remove the last layer that reads it, unless you edited its features. A saved project keeps each GeoParquet layer as a link to its source file and its area. When the project opens, the plugin copies the features again.

A layer that you edited opens with your edits. The edits stay in the QGIS profile folder of your computer, and the plugin says so when you save the project. On another computer, the layer shows its source file, and the plugin warns you. To share the edits, export the layer.

When the source file changes, right-click the layer and select **Refresh from source**. The plugin copies the features again, and the layer keeps its style, its filter, and its place in the project. If the layer has edits, the plugin asks before it discards them.

## Choose rows and columns

For a dataset with GeoParquet, select **Choose rows and columns…** in the menu of the main button. A window opens. Its **Choose** page picks what a GeoParquet load keeps, and its **SQL** page shows the DuckDB query behind the choice. **Preview rows** and **Copy SQL** work on both pages.

| Control | Use |
|---|---|
| File | The GeoParquet file to query, when the dataset has more than one |
| Rows | A QGIS expression, such as `"type" = 'school'`. Select **ε** to build it from the file's columns |
| Columns | A check box for each column. **All** and **None** set every box. The geometry always loads |
| Preview rows | The first 100 matching rows, in a table, without a new layer |
| Copy SQL | A script for the DuckDB command line that writes the same GeoPackage |

The filter can use comparisons, `IN`, `LIKE`, `ILIKE`, `IS NULL`, `AND`, `OR`, and `NOT`. The plugin passes each value to DuckDB as a parameter, never as SQL text. The query updates as you type, and reads only the area of interest. The copied script installs the DuckDB extensions and creates the S3 secret that a bucket with a dot in its name needs.

A choice applies at once. A line above the main button then says what the next load keeps, such as **Loads 2 of 14 columns, only rows where "cod_estado" = 'MT'.**, and the button reads **Load data**. **Download…** writes the chosen file as a GeoPackage of the same rows and columns. Select **Clear** at the end of that line to load every row and column again.

To write the query yourself, open the **SQL** page, check **Write my own SQL**, then edit the `SELECT`. It must return the geometry in a column with the file's own geometry name. The plugin accepts one `SELECT` statement and refuses any other text before DuckDB runs it. Your SQL replaces the rows, the columns, and the area of interest.

A saved project keeps the filter, the columns, and your SQL. SQL in a project can read files on your computer and send them to another host. When the project opens, the plugin shows that SQL in full and asks before it runs it. **Keep empty layer** runs nothing.

## Repeat a load outside QGIS

The menu of the main button holds **Copy as GDAL command** when the dataset adds as a COG, as a FlatGeobuf, GeoJSON, or CSV file, or as one layer of many items. The command does the same work outside QGIS with `gdal_translate`, `ogr2ogr`, or `gdalbuildvrt` and `gdalwarp`. For a mosaic, the plugin first finds the COGs in the area of interest, as **Add as one layer** does, with the same latest date of a stack. The commands write the area to `clip.geojson` for the cut.

## Load partitioned GeoParquet

A large dataset can split into many GeoParquet files, which the catalog describes with one glob such as `s3://bucket/data/country=*/*.parquet`. The plugin reads the glob from the collection's `partition:glob`, or from a data asset whose href holds `*`. DuckDB then reads every file as one table, and adds the partition keys, such as `country`, as columns.

HTTPS cannot list the files of a folder, so DuckDB needs the glob as an `s3://` or `gs://` URL. The plugin converts the HTTPS addresses of Amazon S3 and Google Cloud Storage to these forms. An `s3://` glob or href on another S3 endpoint, such as Source Cooperative, takes its HTTPS address from the catalog's `storage:schemes`. For a glob on another HTTPS host, **Load full data** reads the GeoParquet file of each item in the area instead. The plugin finds the items in the collection's `collection-mirror` when it has one. Else it reads the item documents, 32 at a time. When the catalog gives neither a bucket glob nor items, **Load full data** is off, and its tooltip says why.

PMTiles layers read their tiles from the Portolan tile service at `https://tiles.portolan-sdi.org` when it serves the archive. The service gives each archive in the registry as plain vector tiles, so QGIS reads no archive header or directory. When the service does not serve the archive, the layer reads through a loopback server that the plugin runs on `127.0.0.1`. The catalog styles draw both kinds of layer. A saved project reconnects them when it reopens.

## Add the files of many items as one layer

A collection whose children are all items has **Add as one layer**. The action also shows for a catalog or collection with a stac-geoparquet mirror of its items, at any depth below it, and for each sub-catalog of a collection. The mirror is a `collection-mirror` asset, or a `rel: items` link to a Parquet file. The plugin finds the items that intersect the area of interest and fall in the years of **Dates**. From each item, it reads the COG with the `visual` role first. Else it stacks the COGs whose bands have the `eo:common_name` red, green, and blue, as a true-color image. Else it reads the first COG, and then the GeoParquet file. DuckDB copies GeoParquet items into one GeoPackage, as **Load full data** does. For COG items, the plugin builds a GDAL VRT. With a map view or an area, the VRT clips the mosaic to it. The layer then shows only the pixels inside. The clip keeps the CRS and the pixels of the COGs. QGIS adds the VRT as one raster layer and reads only the tiles on screen.

While GDAL opens the COGs, the bar shows the share of files opened and the time left.

When the collection has a stac-geoparquet mirror, DuckDB reads the item extents and dates from it in one query. The plugin downloads a mirror of up to 16 MB, uses the copy for all searches in the session, and deletes it when QGIS closes. The mirror lists the files and holds no imagery. For a sub-catalog, the plugin reads the catalogs below it to find their item links, then takes those items from the mirror of the collection. An item can hold a stac-geoparquet index of other items, such as one index for each quarter of a year. Such an index has `assets` and `links` columns. The plugin reads the columns from the file, or from the collection's `table:columns` when its `partition:glob` names the file. The plugin reads the rows of all those indexes in one DuckDB query, and their items join the mosaic. **View on map** and **Load full data** leave out an index, because its rows are not the data. Without it, or without DuckDB, the plugin reads each item document, down through the sub-catalogs. Above 500 files, the plugin asks first, because GDAL opens each file to build the VRT.

Some collections store one set of tiles at many dates, such as one world map for each year. One layer can show only one date at each place. When an item footprint repeats at different dates, **Add as one layer** keeps the latest date of that footprint in the range of **Dates**. When half of the footprints or more repeat, the message bar names that date and the number of dates. To add another year, set both years in **Dates** to that year. Tiles that each cover their own area, with different dates, all stay in the mosaic.

The tiles of one collection can use different CRSs, such as two UTM zones. GDAL leaves a file in another CRS out of a VRT. The plugin warps the files in a less common CRS to the most common CRS, so they stay in the mosaic. The VRT keeps overviews, so QGIS reads small overview tiles for a wide view.

The VRT goes into the same scratch folder as the GeoPackages, and the plugin deletes it with the last layer that reads it. A saved project keeps the COG URLs and the clip, and the plugin builds the VRT again when the project opens.

## Credit the data

Each layer that the plugin adds carries its credit in **Layer Properties > Metadata**: the title, the description, the license, the publisher, and links to the collection and the license. The publisher is the organization that made the data, because most registered catalogs are mirrors that another organization hosts. The plugin uses the credit text in the collection's `attribution` when there is one. Else it uses the `providers` with the role `licensor`, then `producer`. When the license has no standard name, the credit gives the link to its terms.

The **Copyright Label** decoration under **View > Decorations** and print layouts read this credit. In a layout label, `[% array_to_string(map_credits('Map 1')) %]` shows the credit of each layer in **Map 1**. In the decoration, `[% array_to_string(array_distinct(array_filter(array_foreach(@map_layers, to_string(layer_property(@element, 'attribution'))), @element <> ''))) %]` shows the credit of each layer from the plugin.

**Copy citation** in the **⋯** menu copies the publisher, year, title, and URL of the dataset as text. When the collection gives its own citation in `sci:citation`, the action copies that text. When the collection does not give its publication date in `published`, the citation has no year.

Each layer also records the files it reads, in two custom properties. A script can use them to find which release of a dataset a map shows.

| Custom property | Value |
|---|---|
| `portolan/collection_url` | The URL of the collection |
| `portolan/source_files` | A JSON list with one object for each file: `href`, the `item` ID, `checksum`, `size`, and `updated`. An object leaves out what the catalog does not give. For image tiles, the list also holds a file that QGIS could not open, and the log gives its name |

## Download

**Download…** in the menu of the main button saves the chosen node and everything below it in the area of interest, after it shows the file count and the known size. It leaves out each item whose extent lies outside the area, and each item outside the **Dates** of a collection of items. It says how many it left out. With a map view or an area, it saves each GeoParquet file as a GeoPackage that contains only the features in the area. The GeoPackage takes the file's name with a `.gpkg` extension.

**Download…** next to a selection in **Files** saves the files you selected, whole, whatever the area.

A partitioned GeoParquet asset downloads as each file its glob matches, which DuckDB lists first. With a map view or an area, it downloads as one GeoPackage, named after the folder that contains the partitions.

The bar counts the bytes downloaded when the catalog gives the size of every file, and the files otherwise. It shows the time left.

The plugin saves each file in the folder you pick, at the same relative path as in the catalog, so the copy opens as a local STAC catalog. After each download, the plugin checks the file against its `file:checksum` when the catalog gives one. A second run skips files that are already complete, so it resumes an interrupted download.

### Update a download

To see what changed since a download, select **Web > Portolan Registry > Check a download for updates…** and choose the folder. The plugin compares its record of the download with the catalog. It reads the catalog again, but it does not read the contents of your files.

The window lists each file that differs, with the reason:

| Reason | What it means | What **Update** does |
|---|---|---|
| Changed in the catalog | The checksum, the size, or the update time is different | Downloads the file again |
| New in the catalog | The catalog added the file after your download | Downloads the file |
| Missing from the folder | You moved or deleted the file | Downloads the file again |
| Not checked | The catalog gives no checksum and no update time, or the plugin did not find the file in the catalog | Nothing |
| Not in the catalog any more | The catalog removed the file | Nothing. Your copy stays. |

**Update** downloads only those files. It replaces a file after the new one is complete, so a failed download leaves your copy as it was. When you changed a file on your computer, the plugin asks before it replaces it.

The record is the file `.portolan-download.json` in the folder. A folder from an earlier version of the plugin has none. Download into it again to make one.

## Use the Browser panel

The QGIS **Browser** panel has a **Portolan** entry. It lists the publishers of the registry. Open a publisher to see its catalog as a tree. When every child of a collection is an item, one entry such as **240 files** stands for all of them. Double-click it to add the files on screen as one layer. The tooltip of an entry gives its URL, which the Processing tools take.

Double-click a dataset, or drag it onto the map, to add it as **View on map** does. A dataset with neither PMTiles nor a COG adds its full data for the area on screen, or its item files. When the map shows none of the dataset, the whole dataset loads. The map moves to a dataset that it does not show, or that is only a speck on it. A load of more than 1,000,000 features asks first. The QGIS status bar shows the progress. The dates, the area of interest, and the SQL of the Portolan Registry panel do not apply here.

## Use the Processing tools

The **Portolan** group of the Processing toolbox has two tools. Both work in models, in batch runs, in Python scripts, and in `qgis_process`, and the Portolan Registry panel does not have to be open. **Collection URL** is the address of the `collection.json` file.

**Load collection** (`portolan:loadcollection`) returns a collection as one layer. **Area of interest** limits GeoParquet and the files of image tiles. QGIS reads the other formats whole. When a collection has several dates of the same tiles, the layer keeps the latest. When a collection has several files of one format, such as one for each state, the tool loads the first, and the log gives its name. In a model, turn off **Add the layer to the project** to keep the layer for the next step only. `qgis_process` drops its layers when it ends, so use this tool there inside a model that saves a file.

| Format | Number | Result |
|---|---|---|
| Automatic | 0 | The full data, else the vector tiles or the raster |
| Vector tiles (PMTiles) | 1 | A vector tile layer with the publisher's styles |
| Raster (COG) | 2 | A raster layer. The images of many items join as one mosaic |
| GeoParquet | 3 | A vector layer that DuckDB copies |
| FlatGeobuf, GeoJSON, CSV | 4, 5, 6 | A vector layer, read over HTTP |

```python
layer = processing.run(
    "portolan:loadcollection",
    {
        "COLLECTION": "https://example.org/roads/collection.json",
        "EXTENT": "11.2,11.4,44.4,44.6 [EPSG:4326]",
    },
)["OUTPUT"]
```

**Download collection** (`portolan:downloadcollection`) saves a collection and everything below it to **Folder**, as **Download…** in the panel does. Its outputs count the files that it downloaded, skipped, and could not download. The log gives the reason for each file that failed.

## Report a problem

**Report a problem with this data ↗** in the **⋯** menu opens the registry's dataset problem form on GitHub. The form arrives with the catalog ID, the STAC document and its browser page, the date of today, and the plugin and QGIS versions. Choose the kind of problem, then say what is wrong, how you found it, and why it matters. The registry then mails the person who registered the catalog. The plugin sends nothing itself. The action shows only for a catalog that has an ID in the registry.

**Report a plugin bug** in **Web > Portolan Registry** and in the **⋯** menu opens the plugin's problem form on GitHub. Its fields cover what went wrong, the steps in QGIS, and why it matters. The **Version** field arrives with the versions of the plugin, QGIS, Qt, Python, GDAL, and DuckDB, and the operating system. You need a GitHub account to submit either form.

## Use another registry or browser

The plugin reads the Portolan registry at `https://registry.portolan-sdi.org/v0.1/catalogs.json` and links to the browser at `https://browser.portolan-sdi.org/`. To point the plugin at a mirror, open **Settings > Options > Advanced**. Set `PortolanRegistry/registry_url` for the registry, `PortolanRegistry/browser_url` for the browser, or `PortolanRegistry/tile_service_url` for the tile service, then restart QGIS. An empty `PortolanRegistry/tile_service_url` turns the tile service off, and every PMTiles layer reads through the loopback server.

The collection search needs a link in the registry document with `rel: "data"` and `type: "application/vnd.apache.parquet"`. The link points to a catalog index in the layout of the [incubating Portolan specification](https://github.com/portolan-sdi/portolan-spec/blob/main/specs/incubating/stac-geoparquet.md). A mirror without that link works, and its search box filters the publishers.
