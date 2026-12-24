---
source_sha256: e03cf7dd9046d4e3dfb2586b1cfb90f8efac914b501518f867d4ea055175f474
---

<!-- vale off -->

# Uso

Abra el panel desde **Web > Portolan Registry** o con el botón de la barra de herramientas. Se acopla a la derecha del mapa. Arrastre su barra de título para acoplarlo en otro lugar o para dejarlo flotar como una ventana. Haga doble clic en la barra de título del panel flotante para volver a acoplarlo. QGIS conserva su lugar de una sesión a la siguiente.

Un panel ancho muestra las colecciones de un publicador junto al conjunto de datos abierto. Un panel estrecho muestra una cosa cada vez, y el botón de arriba a la izquierda vuelve atrás.

El menú **⋯**, arriba a la derecha, contiene las acciones que se usan menos. **Actualizar el registro** vuelve a leer el registro.

## Buscar una colección

Escriba en el cuadro de búsqueda, arriba del panel, para buscar en las colecciones de todos los catálogos registrados. Una colección coincide cuando cada palabra que escribe aparece en su título, su ID, sus palabras clave o su descripción, o en el título de su catálogo. La búsqueda no distingue mayúsculas ni acentos, así que `historicos` encuentra **Edificios históricos**. Primero vienen las coincidencias en el título, luego en una palabra clave, en el título del catálogo y en la descripción.

Cada resultado tiene un mapa pequeño de su extensión. Bajo su título, una segunda línea nombra la organización que creó los datos. Un panel ancho muestra también sus años y su licencia. Seleccione un resultado para abrir su catálogo con el árbol desplegado hasta la colección. **En la vista del mapa** conserva las colecciones que se superponen con el mapa. Cuando nada coincide allí, **Buscar en todas partes** quita ese filtro. Vacíe el cuadro para volver a ver los publicadores.

La búsqueda lee `collections.parquet`, el índice de catálogos que publica el registro. El complemento lee con DuckDB las columnas del índice que la búsqueda necesita, una vez por sesión, y luego busca en su ordenador. Sin el índice, el cuadro filtra los publicadores por nombre o licencia:

| Caso | El cuadro |
|---|---|
| DuckDB no está instalado | Filtra los publicadores. Una nota bajo el cuadro enlaza a los pasos de instalación. |
| El índice no se puede leer | Filtra los publicadores. Una nota da el motivo y un enlace **Reintentar**. |
| El registro no enlaza ningún índice | Filtra los publicadores. |

### Filtrar por fecha

**Fechas**, junto a **En la vista del mapa**, abre una elección de años. Defina el primer año, el último o ambos. La búsqueda conserva cada colección cuya extensión temporal se superpone con los años. También conserva una colección sin fechas, salvo que desmarque **Incluir los datos sin fecha**. El botón muestra entonces el rango, como **Fechas: 2020–**, y **Borrar** lo quita. Un rango de años con el cuadro vacío lista todas las colecciones de esos años.

Los mismos años se aplican dentro de una colección de ítems, y dentro de una colección cuyo espejo stac-geoparquet lista sus ítems. El botón **Fechas**, abajo en el panel, los muestra y también los cambia. **Archivos**, **Añadir como una capa** y **Descargar…** conservan solo los ítems cuyo `datetime`, o `start_datetime` y `end_datetime`, se superpone con el rango.

### Favoritos y colecciones recientes

La estrella junto al nombre de una colección la añade a **Favoritos**. Seleccione la estrella otra vez para quitarla. **Recientes** lista las últimas 10 colecciones que abrió. Con el cuadro de búsqueda vacío, los botones encima de la lista cambian entre **Publicadores**, **Favoritos** y **Recientes**. Seleccione una colección para abrirla en su árbol. Haga clic derecho en una colección de cualquiera de las listas para quitarla. QGIS conserva ambas listas de una sesión a la siguiente.

## Buscar un publicador

Con el cuadro de búsqueda vacío, el panel lista los publicadores del registro. Cada fila muestra un mapa pequeño con la extensión del catálogo y las organizaciones que crearon los datos. Un panel ancho muestra también el número de colecciones y el tamaño. Un catálogo cuya extensión cubre la mayor parte del mundo colorea la tierra en lugar de dibujar un rectángulo. Seleccione **En la vista del mapa** para conservar los catálogos que se superponen con el mapa.

La lista omite los catálogos que el registro eliminó. Una etiqueta **Obsoleto** marca un catálogo que su publicador retiró del servicio. Pase el puntero sobre la fila para ver cuándo y por qué. Cuando el registro indica un sucesor, la información sobre herramientas también muestra su título.

La lista añade más publicadores a medida que usted se desplaza. Haga clic derecho en un publicador y seleccione **Abrir en el navegador de Portolan** para ver su catálogo en el [navegador de Portolan](https://browser.portolan-sdi.org/).

Seleccione un publicador para abrir su catálogo. El encabezado muestra el catálogo y su logotipo, y el árbol de abajo lista sus colecciones. El árbol lista 50 entradas cada vez, con una fila **Mostrar 50 más** para el resto. Cuando el título de una entrada empieza con el título de su entrada superior, el árbol muestra solo el resto. **Publicadores**, arriba a la izquierda, vuelve a la lista.

Una colección cuyos hijos son todos ítems, como un conjunto de teselas de imagen, muestra una fila como **240 archivos** en lugar de una fila por ítem. Seleccione la colección o esa fila y luego use **Añadir como una capa**. **Archivos** lista el archivo de datos de cada ítem, como un COG o un archivo GeoParquet, 50 cada vez, con una fila **Mostrar más**. Seleccione uno para añadir o descargar solo ese archivo.

Algunas colecciones guardan sus ítems en subcatálogos, como un catálogo por año. El árbol muestra esos subcatálogos. Cuando la colección tiene un espejo stac-geoparquet de sus ítems, seleccione la colección y use **Añadir como una capa** para añadir a la vez los ítems de todos los subcatálogos. **Archivos** lista entonces también los ítems de todos los subcatálogos. Para añadir un solo subcatálogo, como todas las teselas de un año, selecciónelo y use **Añadir como una capa**.

### Listar los ítems de un área

Cada fila de **Archivos** puede mostrar el título y la fecha de su ítem, y la distancia de muestreo en el terreno cuando el catálogo la da, como en **2024-05-12, 5 cm**. Las filas se ven así cuando se aplica un filtro, o cuando un espejo stac-geoparquet lista los ítems. Los ítems más recientes van primero.

Para listar solo los ítems de un área, elija un área abajo en el panel. La casilla de arriba de **Archivos**, como **Solo los archivos de la vista del mapa**, se activa entonces. La línea que está al lado da el número de archivos del área y el número total de archivos, como en **37 de 19.336**. Desactive la casilla para listar de nuevo todos los ítems. **Todo** desactiva el filtro. Cuando el área es la vista del mapa, mover el mapa lista de nuevo los ítems. Sin un área, la casilla elige la vista del mapa. La lista también conserva solo los ítems de **Fechas**.

Con un espejo stac-geoparquet, DuckDB encuentra los ítems en una sola consulta, y la lista muestra los 10.000 más recientes. Sin el espejo, o sin DuckDB, el complemento lee hasta 5.000 documentos de ítems, bajando por los subcatálogos. La búsqueda empieza cuando **Archivos** está abierto.

## Ver los detalles

Un conjunto de datos muestra su título, las organizaciones que lo crearon y el día de su última actualización. Debajo aparecen hasta tres páginas:

- **Resumen** muestra la miniatura, o un mapa de la extensión cuando no hay miniatura, y las primeras líneas de la descripción. **Más** muestra el resto. La lista de abajo da la licencia, el tamaño, el número de estilos de mapa, la fuente y la guía. La licencia, la fuente y la guía enlazan a las páginas del publicador. **Fuente** es la página de donde vienen los datos, como el portal de datos abiertos de una ciudad. Un valor de licencia `other` se muestra como **Términos personalizados**, y un enlace que el catálogo repite se muestra una sola vez.
- **Columnas** lista el nombre, el tipo y la descripción de cada columna que el publicador registra en `table:columns`, antes de cargar ningún dato.
- **Archivos** lista los archivos que QGIS puede abrir, con el formato y el tamaño de cada uno. **✓ En el mapa** marca un archivo que una capa del proyecto ya lee.

El menú **⋯** actúa sobre el conjunto de datos abierto. **Acercar a este conjunto de datos** mueve el mapa a su extensión. **Abrir en el navegador de Portolan ↗** lo abre en el [navegador de Portolan](https://browser.portolan-sdi.org/), que muestra todos los archivos y todos los metadatos STAC que el complemento omite.

Seleccione el encabezado del catálogo para volver a ver los detalles del propio catálogo.

## Añadir datos al mapa

El botón de abajo a la derecha añade los datos al mapa. Muestra la acción que mejor corresponde al conjunto de datos. La flecha que está al lado lista todas las acciones, con una línea que dice lo que hace cada una.

**Ver en el mapa** añade los PMTiles, o un COG cuando no hay PMTiles. Cuando una colección no tiene un COG de datos propio, como una colección de teselas de imagen, añade el COG con el rol `overview`. Ese archivo es una vista previa. Muestra todo el conjunto de datos a baja resolución. Use **Ver en el mapa** para mirar los datos, porque solo lee las teselas en pantalla y dibuja con el estilo del publicador. **Cargar datos completos** añade el GeoParquet o, si no lo hay, el FlatGeobuf, el GeoJSON o el CSV. Úselo para análisis, porque da todos los objetos espaciales con todos sus atributos. Cuando las `table:columns` de la colección no nombran ninguna columna de geometría, la fila del archivo dice **Parquet** en lugar de **GeoParquet**, y la acción dice **Cargar tabla**. Mantenga el puntero sobre una acción para ver el formato que añade y el archivo.

Cuando usted elige un área, el botón dice **Cargar datos del área** y carga solo esos datos. **Ver en el mapa** queda en el menú y muestra el conjunto de datos completo.

Cuando los ítems de la colección dan los datos completos, **Ver en el mapa** elige entre la vista previa y el detalle completo según el zoom. Con el mapa alejado, añade la vista previa, con el nombre de la colección y **(vista previa)** al final. Con el mapa ampliado, la vista previa se ve borrosa. Entonces el botón añade los archivos de los ítems en pantalla como una capa, como hace **Añadir como una capa**. Esa capa termina en **(detalle completo)**, después del año que conserva de una pila de fechas. La vista previa es demasiado tosca cuando uno de sus píxeles cubre más de 2 píxeles de la pantalla. El complemento lee el tamaño del píxel del `proj:transform` del recurso de la vista previa, con su CRS de `proj:code`, `proj:epsg` o `proj:wkt2`. Sin ellos, lee el archivo. Lejos de la colección, **Ver en el mapa** añade la vista previa, y el mapa se mueve hacia ella. **Ver en el mapa** también añade el detalle completo cuando las fechas de la vista previa quedan fuera de los años de **Fechas**. Cuando amplía una capa de vista previa más allá de sus píxeles, la barra de mensajes ofrece **Mostrar el detalle completo aquí**. La oferta aparece una vez cada vez que amplía el mapa.

Algunas colecciones guardan más de un archivo Parquet, como una tabla de cifras del censo y un archivo GeoParquet de los radios censales. Cuando la colección da una sola lista `table:columns` para estos archivos, el catálogo no dice qué archivo tiene la geometría. El complemento lee entonces los metadatos de cada archivo, hasta 8 archivos. Mientras lee, **Cargar datos completos** está desactivado y su descripción emergente dice **Comprobando qué archivo tiene la geometría…**. Después, **Cargar datos completos** toma un archivo GeoParquet antes que una tabla, y las filas de **Archivos** muestran qué archivo es cada uno.

Para añadir otro archivo, abra **Archivos**, seleccione una o más filas y luego seleccione **Añadir al mapa**. Un doble clic en una fila también la añade. **Añadir al mapa** añade cada archivo completo, sea cual sea el área. **Archivos** lista cada archivo una vez, y omite los estilos, las miniaturas, los archivos `source` de origen, los extractos `archive` anteriores y cada índice stac-geoparquet de ítems, como un recurso `collection-mirror`. En una colección de ítems, cada fila añade el archivo de datos de su ítem. Cuando ese archivo es un índice de ítems, la fila añade en su lugar el COG `overview` del ítem. Cada trimestre de los mosaicos trimestrales sin nubes de Sentinel-2 añade así su mosaico de vista previa.

| Archivo | Capa |
|---|---|
| Enlace o recurso PMTiles | Capa de teselas vectoriales, con los estilos MapLibre de la colección |
| GeoParquet | Capa vectorial de un GeoPackage que escribe DuckDB |
| Parquet sin geometría | Tabla sin geometría, de un GeoPackage que escribe DuckDB |
| COG | Capa ráster, leída por HTTP |
| GeoJSON, FlatGeobuf | Capa vectorial, leída por HTTP |
| CSV | Capa de puntos cuando el encabezado nombra columnas de longitud y latitud; si no, una tabla; leída por HTTP |

Una capa PMTiles recibe cada estilo MapLibre de la colección que dibuja su archivo, cada uno como un estilo de QGIS con nombre. El estilo predeterminado de la colección es el actual. Para cambiar de estilo, haga clic derecho en la capa y luego seleccione uno en **Estilos**. **Estilo predeterminado de QGIS** dibuja las teselas sin un estilo del catálogo. Un proyecto guarda todos los estilos con la capa.

En un estilo, `sources.<id>.url` hace referencia al archivo. El complemento acepta una ruta relativa al archivo de estilo, como `../tiles.pmtiles`. El prefijo `pmtiles://` es opcional. Una fuente con una plantilla `tiles` como `pmtiles://https://host/tiles.pmtiles/{z}/{x}/{y}` también hace referencia al archivo. Una fuente vectorial sin `url` lee el archivo de la colección cuando la colección tiene solo uno. Cuando un estilo hace referencia al archivo en otra URL, el complemento identifica el archivo por su nombre.

Un CSV se abre como puntos en EPSG:4326 cuando su primera línea tiene una columna de longitud (`lon`, `lng`, `longitude` o `x`) y una columna de latitud (`lat`, `latitude` o `y`). Los nombres no distinguen mayúsculas de minúsculas.

## Elegir el área de interés

El botón **Área**, abajo en el panel, limita los datos que lee una carga o una descarga. Aparece cuando el conjunto de datos tiene GeoParquet o nodos hijos.

| Opción | Área |
|---|---|
| Todo | El conjunto de datos completo |
| Vista del mapa | El rectángulo que muestra el mapa cuando empieza la carga o la descarga |
| Dibujar en el mapa | Un polígono que usted marca con clics en el mapa |
| Desde una capa | Los polígonos de una capa del proyecto, o solo sus objetos espaciales seleccionados |

Para dibujar un área, seleccione **Dibujar en el mapa** y luego haga clic en el mapa para añadir cada vértice. Haga clic derecho o doble clic para terminar el polígono después de tres o más vértices. Retroceso quita el último vértice, y Esc cancela. El área se queda en el mapa hasta que usted elige otra área o cierra el panel. **Dibujar de nuevo** la reemplaza.

Cuando el área no está completa, el panel indica por qué encima del botón y desactiva las acciones que la necesitan. **Ver en el mapa** solo lee las teselas en pantalla, así que no usa el área.

## Cargar GeoParquet

DuckDB copia los objetos espaciales GeoParquet en un GeoPackage de la carpeta del perfil de QGIS, y la capa lee ese archivo. Con una vista del mapa o un área, DuckDB copia solo los objetos espaciales que la intersecan. DuckDB copia completo un objeto espacial que cruza el borde del área. Cuando un archivo tiene una columna GeoParquet `bbox`, DuckDB usa sus estadísticas para saltar los grupos de filas fuera del área. Después, un polígono dibujado o de una capa compara cada objeto espacial con el propio polígono, no con su rectángulo envolvente.

La barra en la parte inferior del panel muestra cuánto del recuento y de la copia ha hecho DuckDB, y el tiempo restante. DuckDB informa de su progreso por pasos, así que la barra puede quedarse en 0 % mientras DuckDB lee los metadatos del archivo. **Cancelar** detiene la lectura o la copia.

Las cargas no tienen límite de objetos espaciales. Para una estimación de más de 1.000.000 objetos espaciales, el complemento pregunta primero, porque la copia lleva tiempo y espacio en disco. La estimación cuenta los objetos espaciales del rectángulo envolvente del área, así que la copia puede contener menos. Para detener una lectura o una copia, seleccione **Cancelar** en el administrador de tareas de QGIS.

Una capa almacena un solo tipo de geometría. Cuando un objeto espacial tiene otro tipo, conserva sus atributos y no tiene geometría, y el complemento informa de cuántos objetos espaciales afecta. Un archivo Parquet sin columna de geometría se carga como una tabla con todas las filas, sea cual sea el área.

El complemento elimina un GeoPackage cuando usted quita la última capa que lo lee, salvo que haya editado sus objetos espaciales. Un proyecto guardado conserva cada capa GeoParquet como un enlace a su archivo de origen y a su área. Al abrir el proyecto, el complemento vuelve a copiar los objetos espaciales.

Una capa que usted editó se abre con sus ediciones. Las ediciones quedan en la carpeta del perfil de QGIS de su equipo, y el complemento lo indica al guardar el proyecto. En otro equipo, la capa muestra su archivo de origen, y el complemento se lo advierte. Para compartir las ediciones, exporte la capa.

Cuando cambie el archivo de origen, haga clic derecho en la capa y seleccione **Actualizar desde el origen**. El complemento vuelve a copiar los objetos espaciales, y la capa conserva su estilo, su filtro y su lugar en el proyecto. Si la capa tiene ediciones, el complemento pregunta antes de descartarlas.

## Elegir filas y columnas

Para un conjunto de datos con GeoParquet, seleccione **Elegir filas y columnas…** en el menú del botón principal. Se abre una ventana. Su página **Elegir** define lo que conserva una carga de GeoParquet, y su página **SQL** muestra la consulta de DuckDB que corresponde a la elección. **Previsualizar filas** y **Copiar SQL** funcionan en las dos páginas.

| Control | Uso |
|---|---|
| Archivo | El archivo GeoParquet que se consulta, cuando el conjunto de datos tiene más de uno |
| Filas | Una expresión de QGIS, como `"type" = 'school'`. Seleccione **ε** para construirla con las columnas del archivo |
| Columnas | Una casilla por columna. **Todas** y **Ninguna** cambian todas las casillas. La geometría siempre se carga |
| Previsualizar filas | Las primeras 100 filas que coinciden, en una tabla, sin crear una capa |
| Copiar SQL | Un script para la línea de comandos de DuckDB que escribe el mismo GeoPackage |

El filtro puede usar comparaciones, `IN`, `LIKE`, `ILIKE`, `IS NULL`, `AND`, `OR` y `NOT`. La extensión pasa cada valor a DuckDB como parámetro, nunca como texto SQL. La consulta se actualiza mientras escribe y solo lee el área de interés. El script copiado instala las extensiones de DuckDB y crea el secreto de S3 que necesita un bucket con un punto en el nombre.

Una elección se aplica en el acto. Una línea encima del botón principal dice entonces lo que conserva la próxima carga, por ejemplo **Carga 2 de 14 columnas, solo las filas donde "cod_estado" = 'MT'.**, y el botón dice **Cargar datos**. **Descargar…** escribe el archivo elegido como un GeoPackage con las mismas filas y columnas. Seleccione **Borrar** al final de esa línea para volver a cargar todas las filas y columnas.

Para escribir la consulta usted mismo, abra la página **SQL**, marque **Escribir mi propio SQL** y edite el `SELECT`. Debe devolver la geometría en una columna con el nombre de geometría del propio archivo. La extensión acepta una sola sentencia `SELECT` y rechaza cualquier otro texto antes de que DuckDB lo ejecute. Su SQL sustituye las filas, las columnas y el área de interés.

Un proyecto guardado conserva el filtro, las columnas y su SQL. El SQL de un proyecto puede leer archivos de su equipo y enviarlos a otro servidor. Al abrir el proyecto, la extensión muestra ese SQL completo y pregunta antes de ejecutarlo. **Mantener la capa vacía** no ejecuta nada.

## Repetir una carga fuera de QGIS

El menú del botón principal contiene **Copiar como comando GDAL** cuando el conjunto de datos se añade como un COG, como un archivo FlatGeobuf, GeoJSON o CSV, o como una capa de muchos ítems. El comando hace lo mismo fuera de QGIS con `gdal_translate`, `ogr2ogr`, o `gdalbuildvrt` y `gdalwarp`. Para un mosaico, la extensión busca primero los COG del área de interés, como hace **Añadir como una capa**, con la misma fecha más reciente de una pila. Los comandos escriben el área en `clip.geojson` para el recorte.

## Cargar GeoParquet particionado

Un conjunto de datos grande puede dividirse en muchos archivos GeoParquet, que el catálogo describe con un solo patrón glob como `s3://bucket/data/country=*/*.parquet`. El complemento lee el glob del `partition:glob` de la colección, o de un recurso de datos cuyo href contiene `*`. Después, DuckDB lee todos los archivos como una sola tabla y añade las claves de partición, como `country`, como columnas.

HTTPS no puede listar los archivos de una carpeta, así que DuckDB necesita el glob como una URL `s3://` o `gs://`. El complemento convierte las direcciones HTTPS de Amazon S3 y Google Cloud Storage a estas formas. Un glob o un href `s3://` en otro punto de acceso S3, como Source Cooperative, toma su dirección HTTPS de los `storage:schemes` del catálogo. Para un glob en otro servidor HTTPS, **Cargar datos completos** lee en su lugar el archivo GeoParquet de cada ítem del área. El complemento encuentra los ítems en el `collection-mirror` de la colección cuando tiene uno. Si no, lee los documentos de los ítems, 32 a la vez. Cuando el catálogo no da ni un glob de bucket ni ítems, **Cargar datos completos** está desactivado, y su descripción emergente indica por qué.

Las capas PMTiles leen sus teselas del servicio de teselas de Portolan en `https://tiles.portolan-sdi.org` cuando este sirve el archivo. El servicio da cada archivo del registro como teselas vectoriales simples, así que QGIS no lee la cabecera ni el directorio del archivo. Cuando el servicio no sirve el archivo, la capa lee a través de un servidor local que el complemento ejecuta en `127.0.0.1`. Los estilos del catálogo dibujan los dos tipos de capa. Un proyecto guardado las vuelve a conectar al reabrirse.

## Añadir los archivos de muchos ítems como una capa

Una colección cuyos hijos son todos ítems tiene **Añadir como una capa**. La acción también se muestra para un catálogo o una colección con un espejo stac-geoparquet de sus ítems, a cualquier profundidad por debajo, y para cada subcatálogo de una colección. El espejo es un recurso `collection-mirror`, o un enlace `rel: items` a un archivo Parquet. El complemento busca los ítems que intersecan el área de interés y están en los años de **Fechas**. De cada ítem, lee primero el COG con el rol `visual`. Si no lo hay, apila los COG cuyas bandas tienen el `eo:common_name` red, green y blue, como una imagen en color verdadero. Si no, lee el primer COG y, después, el archivo GeoParquet. DuckDB copia los ítems GeoParquet en un solo GeoPackage, como hace **Cargar datos completos**. Para los ítems COG, el complemento crea un VRT de GDAL. Con una vista del mapa o un área, el VRT recorta el mosaico a ella. La capa muestra entonces solo los píxeles de dentro. El recorte conserva el SRC y los píxeles de los COG. QGIS añade el VRT como una capa ráster y lee solo las teselas en pantalla.

Mientras GDAL abre los COG, la barra muestra la parte de los archivos abiertos y el tiempo restante.

Cuando la colección tiene un espejo stac-geoparquet, DuckDB lee de él las extensiones y las fechas de los ítems en una sola consulta. El complemento descarga un espejo de hasta 16 MB, usa la copia en todas las búsquedas de la sesión y la elimina cuando QGIS se cierra. El espejo lista los archivos y no contiene imágenes. Para un subcatálogo, el complemento lee los catálogos que contiene para encontrar los enlaces a sus ítems, y luego toma esos ítems del espejo de la colección. Un ítem puede contener un índice stac-geoparquet de otros ítems, como un índice por cada trimestre de un año. Ese índice tiene las columnas `assets` y `links`. El complemento lee las columnas del archivo, o de los `table:columns` de la colección cuando su `partition:glob` nombra el archivo. El complemento lee las filas de todos esos índices en una sola consulta de DuckDB, y sus ítems entran en el mosaico. **Ver en el mapa** y **Cargar datos completos** omiten un índice, porque sus filas no son los datos. Sin él, o sin DuckDB, el complemento lee el documento de cada ítem, también dentro de los subcatálogos. Por encima de 500 archivos, el complemento pregunta primero, porque GDAL abre cada archivo para crear el VRT.

Algunas colecciones guardan un conjunto de teselas en muchas fechas, como un mapa del mundo por año. Una capa solo puede mostrar una fecha en cada lugar. Cuando la huella de un ítem se repite en fechas distintas, **Añadir como una capa** conserva la fecha más reciente de esa huella en el rango de **Fechas**. Cuando se repiten la mitad de las huellas o más, la barra de mensajes indica esa fecha y el número de fechas. Para añadir otro año, ponga ese año en los dos campos de **Fechas**. Las teselas que cubren cada una su propia área, con fechas distintas, se quedan todas en el mosaico.

Las teselas de una colección pueden usar SRC distintos, como dos zonas UTM. GDAL deja fuera de un VRT un archivo en otro SRC. El complemento reproyecta los archivos de un SRC menos común al SRC más común, para que se queden en el mosaico. El VRT conserva las vistas generales, así que QGIS lee teselas pequeñas de vista general para una vista amplia.

El VRT va a la misma carpeta temporal que los GeoPackages, y el complemento lo elimina con la última capa que lo lee. Un proyecto guardado conserva las URL de los COG y el recorte, y el complemento vuelve a crear el VRT al abrir el proyecto.

## Dar crédito a los datos

Cada capa que añade el complemento lleva su crédito en **Propiedades de la capa > Metadatos**: el título, la descripción, la licencia, el editor y los enlaces a la colección y a la licencia. El editor es la organización que creó los datos, porque la mayoría de los catálogos registrados son réplicas que aloja otra organización. El complemento usa el texto de crédito del campo `attribution` de la colección cuando existe. Si no, usa los `providers` con el rol `licensor` y, después, `producer`. Cuando la licencia no tiene un nombre estándar, el crédito da el enlace a sus condiciones.

La decoración **Etiqueta de derechos de autor**, en **Ver > Decoraciones**, y las composiciones de impresión leen este crédito. En una etiqueta de composición, `[% array_to_string(map_credits('Map 1')) %]` muestra el crédito de cada capa de **Map 1**. En la decoración, `[% array_to_string(array_distinct(array_filter(array_foreach(@map_layers, to_string(layer_property(@element, 'attribution'))), @element <> ''))) %]` muestra el crédito de cada capa del complemento.

**Copiar cita**, en el menú **⋯**, copia el editor, el año, el título y la URL del conjunto de datos como texto. Cuando la colección da su propia cita en `sci:citation`, la acción copia ese texto. Cuando la colección no da su fecha de publicación en `published`, la cita no lleva año.

Cada capa registra también los archivos que lee, en dos propiedades personalizadas. Un script puede usarlas para saber qué versión de un conjunto de datos muestra un mapa.

| Propiedad personalizada | Valor |
|---|---|
| `portolan/collection_url` | La URL de la colección |
| `portolan/source_files` | Una lista JSON con un objeto por archivo: `href`, el ID del ítem en `item`, `checksum`, `size` y `updated`. Un objeto omite lo que el catálogo no da. Con teselas de imagen, la lista incluye también un archivo que QGIS no pudo abrir, y el registro da su nombre |

## Descargar

**Descargar…**, en el menú del botón principal, guarda el nodo elegido y todo lo que hay debajo de él en el área de interés, después de mostrar el número de archivos y el tamaño conocido. Omite cada ítem cuya extensión queda fuera del área, y cada ítem fuera de las **Fechas** de una colección de ítems. Indica cuántos omitió. Con una vista del mapa o un área, guarda cada archivo GeoParquet como un GeoPackage que contiene solo los objetos espaciales del área. El GeoPackage toma el nombre del archivo con la extensión `.gpkg`.

**Descargar…**, junto a una selección en **Archivos**, guarda completos los archivos que usted seleccionó, sea cual sea el área.

Un recurso GeoParquet particionado se descarga como cada archivo que coincide con su glob, que DuckDB lista primero. Con una vista del mapa o un área, se descarga como un solo GeoPackage, con el nombre de la carpeta que contiene las particiones.

La barra cuenta los bytes descargados cuando el catálogo da el tamaño de cada archivo, y si no, los archivos. Muestra el tiempo restante.

El complemento guarda cada archivo en la carpeta que usted elige, en la misma ruta relativa que en el catálogo, así que la copia se abre como un catálogo STAC local. Después de cada descarga, el complemento verifica el archivo con su `file:checksum` cuando el catálogo lo da. Una segunda ejecución omite los archivos que ya están completos, así que reanuda una descarga interrumpida.

### Actualizar una descarga

Para ver qué cambió desde una descarga, seleccione **Web > Portolan Registry > Buscar actualizaciones de una descarga…** y elija la carpeta. El complemento compara su registro de la descarga con el catálogo. Vuelve a leer el catálogo, pero no lee el contenido de sus archivos.

La ventana muestra cada archivo que difiere, con el motivo:

| Motivo | Qué significa | Qué hace **Actualizar** |
|---|---|---|
| Cambió en el catálogo | La suma de comprobación, el tamaño o la fecha de actualización es distinta | Descarga el archivo de nuevo |
| Nuevo en el catálogo | El catálogo añadió el archivo después de su descarga | Descarga el archivo |
| Falta en la carpeta | Usted movió o eliminó el archivo | Descarga el archivo de nuevo |
| Sin comprobar | El catálogo no da suma de comprobación ni fecha de actualización, o el complemento no encontró el archivo en el catálogo | Nada |
| Ya no está en el catálogo | El catálogo quitó el archivo | Nada. Su copia se conserva. |

**Actualizar** descarga solo esos archivos. Reemplaza un archivo cuando el nuevo está completo, así que una descarga fallida deja su copia como estaba. Si usted cambió un archivo en su equipo, el complemento pregunta antes de reemplazarlo.

El registro es el archivo `.portolan-download.json` de la carpeta. Una carpeta de una versión anterior del complemento no lo tiene. Vuelva a descargar en ella para crearlo.

## Usar el panel Navegador

El panel **Navegador** de QGIS tiene una entrada **Portolan**. Muestra los publicadores del registro. Abra un publicador para ver su catálogo como un árbol. Cuando todos los hijos de una colección son ítems, una sola entrada, como **240 archivos**, los representa a todos. Haga doble clic en ella para añadir los archivos que se ven en pantalla como una sola capa. El mensaje emergente de una entrada da su URL, que es la que piden las herramientas de Procesos.

Haga doble clic en un conjunto de datos, o arrástrelo al mapa, para añadirlo como lo hace **Ver en el mapa**. Un conjunto de datos sin PMTiles ni COG añade sus datos completos en el área que se ve en pantalla, o los archivos de sus ítems. Cuando el mapa no muestra ninguna parte del conjunto de datos, se carga entero. El mapa se mueve hasta un conjunto de datos que no muestra, o que es solo un punto en él. Una carga de más de 1 000 000 de objetos pregunta antes. La barra de estado de QGIS muestra el progreso. Las fechas, el área de interés y el SQL del panel Portolan Registry no se aplican aquí.

## Usar las herramientas de Procesos

El grupo **Portolan** de la caja de herramientas de Procesos tiene dos herramientas. Ambas funcionan en modelos, en procesos por lotes, en scripts de Python y en `qgis_process`, y no hace falta abrir el panel Portolan Registry. **URL de la colección** es la dirección del archivo `collection.json`.

**Cargar colección** (`portolan:loadcollection`) devuelve una colección como una sola capa. **Área de interés** limita GeoParquet y los archivos de teselas de imagen. QGIS lee enteros los demás formatos. Cuando una colección tiene varias fechas de las mismas teselas, la capa conserva la más reciente. Cuando una colección tiene varios archivos de un formato, como uno por cada estado, la herramienta carga el primero, y el registro da su nombre. En un modelo, desactive **Añadir la capa al proyecto** para usar la capa solo en el paso siguiente. `qgis_process` descarta sus capas al terminar, así que úsela allí dentro de un modelo que guarde un archivo.

| Formato | Número | Resultado |
|---|---|---|
| Automático | 0 | Los datos completos o, si no los hay, las teselas vectoriales o el ráster |
| Teselas vectoriales (PMTiles) | 1 | Una capa de teselas vectoriales con los estilos del editor |
| Ráster (COG) | 2 | Una capa ráster. Las imágenes de muchos ítems se unen en un mosaico |
| GeoParquet | 3 | Una capa vectorial que copia DuckDB |
| FlatGeobuf, GeoJSON, CSV | 4, 5, 6 | Una capa vectorial, leída por HTTP |

```python
layer = processing.run(
    "portolan:loadcollection",
    {
        "COLLECTION": "https://example.org/roads/collection.json",
        "EXTENT": "11.2,11.4,44.4,44.6 [EPSG:4326]",
    },
)["OUTPUT"]
```

**Descargar colección** (`portolan:downloadcollection`) guarda en **Carpeta** una colección y todo lo que contiene, igual que **Descargar…** en el panel. Sus salidas cuentan los archivos que descargó, los que omitió y los que no pudo descargar. El registro da el motivo de cada archivo con error.

## Informar de un problema

**Informar de un problema con estos datos ↗**, en el menú **⋯**, abre el formulario de problemas con conjuntos de datos del registro en GitHub. El formulario llega con el ID del catálogo, el documento STAC y su página del navegador, la fecha de hoy y las versiones del complemento y de QGIS. Elija el tipo de problema y luego indique qué está mal, cómo lo encontró y por qué importa. El registro envía entonces un correo a la persona que registró el catálogo. El complemento no envía nada por sí mismo. La acción solo se muestra para un catálogo que tiene un ID en el registro.

**Informar de un error del complemento**, en **Web > Portolan Registry** y en el menú **⋯**, abre el formulario de problemas del complemento en GitHub. Sus campos cubren qué salió mal, los pasos en QGIS y por qué importa. El campo **Version** llega con las versiones del complemento, QGIS, Qt, Python, GDAL y DuckDB, y el sistema operativo. Necesita una cuenta de GitHub para enviar cualquiera de los dos formularios.

## Usar otro registro u otro navegador

El complemento lee el registro de Portolan en `https://registry.portolan-sdi.org/v0.1/catalogs.json` y enlaza al navegador en `https://browser.portolan-sdi.org/`. Para dirigir el complemento a una réplica, abra **Configuración > Opciones > Avanzado**. Defina `PortolanRegistry/registry_url` para el registro, `PortolanRegistry/browser_url` para el navegador o `PortolanRegistry/tile_service_url` para el servicio de teselas, y luego reinicie QGIS. Un `PortolanRegistry/tile_service_url` vacío desactiva el servicio de teselas, y cada capa PMTiles lee a través del servidor local.

La búsqueda de colecciones necesita un enlace en el documento del registro con `rel: "data"` y `type: "application/vnd.apache.parquet"`. El enlace apunta a un índice de catálogos con la estructura de la [especificación Portolan en incubación](https://github.com/portolan-sdi/portolan-spec/blob/main/specs/incubating/stac-geoparquet.md). Una réplica sin ese enlace funciona, y su cuadro de búsqueda filtra los publicadores.
