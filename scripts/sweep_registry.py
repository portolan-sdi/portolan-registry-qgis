#!/usr/bin/env python3
"""Run the plugin's core read path on every registered catalog and report what fails.

Each collection gets the checks the GUI makes, without QGIS. Writes Markdown and JSON.
"""

from __future__ import annotations

import argparse
import http.client
import json
import re
import sys
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from collections import Counter
from concurrent.futures import Executor, Future, ThreadPoolExecutor
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import TYPE_CHECKING, Any, cast

if TYPE_CHECKING:
    from collections.abc import Callable, Iterator
    from http.client import HTTPResponse

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from portolan_registry_qgis.core import parquet_query, registry, style  # noqa: E402
from portolan_registry_qgis.core.download import files_of  # noqa: E402
from portolan_registry_qgis.core.loadable import (  # noqa: E402
    needs_probe,
    pick_targets,
    reads_items,
    with_geometry,
)
from portolan_registry_qgis.core.mirror import (  # noqa: E402
    UnresolvedHrefError,
    item_href,
    latest_period,
    mirror_files,
    mirror_href,
)
from portolan_registry_qgis.core.scope import Everything, Wanted  # noqa: E402
from portolan_registry_qgis.core.stac import Document, asset_format, read_document  # noqa: E402

TIMEOUT = 30
USER_AGENT = "portolan-registry-qgis-sweep"
GLOB = re.compile(r"[*?\[]")
IMAGE_MAGIC = (b"\x89PNG", b"\xff\xd8\xff", b"RIFF", b"GIF8")
PMTILES_MAGIC = b"PMTiles"
CATALOG_ERRORS = (OSError, ValueError, http.client.HTTPException)


@dataclass(frozen=True)
class Result:
    """One check on one document."""

    catalog: str
    document: str
    check: str
    ok: bool
    detail: str = ""


def encoded(url: str) -> str:
    """Percent-encode spaces and non-ASCII characters, as QUrl does in tolerant mode."""
    return urllib.parse.quote(url, safe=":/?#[]@!$&'()*+,;=%~")


def open_url(request: urllib.request.Request) -> HTTPResponse:
    """Open a request, and retry once after a timeout."""
    try:
        return cast("HTTPResponse", urllib.request.urlopen(request, timeout=TIMEOUT))
    except (TimeoutError, urllib.error.URLError) as error:
        if isinstance(error, urllib.error.HTTPError):
            raise
        time.sleep(2)
        return cast("HTTPResponse", urllib.request.urlopen(request, timeout=TIMEOUT))


def fetch(url: str, byte_range: str | None = None) -> tuple[bytes, str, dict[str, str]]:
    """Return the body, the final URL after redirects, and the headers of a GET."""
    request = urllib.request.Request(encoded(url), headers={"User-Agent": USER_AGENT})
    if byte_range:
        request.add_header("Range", f"bytes={byte_range}")
    with open_url(request) as response:
        return response.read(), response.url, dict(response.headers)


def head(url: str) -> dict[str, str]:
    """Return the headers of a HEAD request."""
    request = urllib.request.Request(
        encoded(url), method="HEAD", headers={"User-Agent": USER_AGENT}
    )
    with open_url(request) as response:
        return dict(response.headers)


def is_glob(href: str) -> bool:
    """Return whether the path of ``href`` holds a glob character."""
    return bool(GLOB.search(urllib.parse.urlsplit(href).path))


def fetch_document(url: str) -> tuple[Document, dict[str, Any], str]:
    """Fetch and read a STAC document as the plugin does, keyed on the requested URL."""
    body, final, _headers = fetch(url)
    raw = json.loads(body)
    return read_document(raw, url), raw, final


class Sweep:
    """Collect results for one catalog."""

    def __init__(
        self,
        catalog: str,
        max_documents: int,
        con: parquet_query.Connection | None,
        mirror_lists: threading.Semaphore | None = None,
    ) -> None:
        self.catalog = catalog
        self.max_documents = max_documents
        self.con = con
        self.mirror_lists = mirror_lists or threading.Semaphore(1)
        self.results: list[Result] = []

    def record(self, document: str, check: str, run: Callable[[], str]) -> None:
        """Run one check. An exception is a failure, and its text is the detail."""
        try:
            detail = run()
        except CATALOG_ERRORS as error:
            text = f"{type(error).__name__}: {error}".splitlines()[0][:300]
            self.results.append(Result(self.catalog, document, check, False, text))
            return
        self.results.append(Result(self.catalog, document, check, True, detail))

    def flag(self, document: str, check: str, message: str) -> None:
        """Record a failure found without running a request."""
        self.results.append(Result(self.catalog, document, check, False, message))

    def walk(self, root: str) -> Iterator[tuple[Document, dict[str, Any]]]:
        """Yield each catalog and collection, and the first item of each collection."""
        queue, seen, reads = [root], {root}, 0
        while queue and reads < self.max_documents:
            url = queue.pop(0)
            reads += 1
            try:
                document, raw, final = fetch_document(url)
            except CATALOG_ERRORS as error:
                self.flag(url, "read", f"{type(error).__name__}: {error}"[:300])
                continue
            if final != encoded(url):
                self.flag(url, "redirect", f"fetched from {final}; hrefs resolve against {url}")
            yield document, raw
            items = [node for node in document.children if node.kind == "item"][:1]
            others = [node for node in document.children if node.kind != "item"]
            for node in [*others, *items]:
                if node.href not in seen:
                    seen.add(node.href)
                    queue.append(node.href)

    def check(self, document: Document, raw: dict[str, Any]) -> None:
        """Run every check that applies to one document."""
        self.raw_hrefs(document, raw)
        mirror = mirror_href(document)
        if mirror:
            self.record(document.href, "one layer", lambda: self.one_layer(document, mirror))
        if document.kind == "catalog":
            return
        self.targets(document)
        self.styles(document)
        self.thumbnail(document)
        self.downloads(document)
        if mirror:
            self.record(document.href, "mirror", lambda: self.parquet(mirror))

    def one_layer(self, document: Document, mirror: str) -> str:
        """List the item files through the mirror as "Add as one layer" does, and probe one.

        A nested mirror without item URLs passes with a note, because the plugin walks the items.
        """
        with self.mirror_lists:
            return self._one_layer(document, mirror)

    def _one_layer(self, document: Document, mirror: str) -> str:
        """Run the one-layer check while the caller holds a mirror-listing slot."""
        import duckdb

        try:
            files = mirror_files(
                cast("parquet_query.Connection", self.con),
                mirror,
                Wanted(Everything()),
                document=document,
            )
        except duckdb.Error as error:
            raise ValueError(str(error)) from error
        except UnresolvedHrefError as error:
            return f"the plugin walks the items: {error}"
        if not files:
            msg = "the mirror lists no item file"
            raise ValueError(msg)
        period = latest_period(files)
        first = period.files[0]
        probed = self.probe(first.href, asset_format(first.href, None) or "file")
        kept = f", kept {period.label}" if period.dates > 1 else ""
        return f"{len(files)} files, {period.dates} dates{kept}; first file {probed}"

    def raw_hrefs(self, document: Document, raw: dict[str, Any]) -> None:
        """Flag the assets the plugin drops, and a collection with nothing to load."""
        kept = {asset.key for asset in document.assets}
        for key, asset in (raw.get("assets") or {}).items():
            href = asset.get("href", "") if isinstance(asset, dict) else ""
            if key not in kept:
                self.flag(document.href, "asset dropped", f"{key}: {href}")
        if document.kind == "collection" and not document.loadable() and not document.children:
            self.flag(document.href, "no data", "nothing to load and no items")

    def targets(self, document: Document) -> None:
        """Probe the files behind "View on map" and "Load full data".

        As the window does, the sweep first reads which GeoParquet files have geometry.
        """
        hrefs = needs_probe(document)
        if hrefs and self.con is not None:
            document = with_geometry(document, parquet_query.geometry_flags(self.con, hrefs))
        view, load = pick_targets(document.loadable(), duckdb_ok=True)
        if view is not None:
            self.record(
                document.href, f"view {view.format}", lambda: self.probe(view.href, view.format)
            )
        if load is None:
            return
        if reads_items(document, load):
            self.record(document.href, "load parquet", lambda: self.first_item(document))
        elif load.format == "parquet" and load.asset is not None and load.asset.read_url is None:
            self.flag(document.href, "load parquet", f"HTTPS cannot list {load.asset.glob}")
        elif load.format == "parquet":
            url = load.asset.read_url if load.asset is not None else load.href
            self.record(document.href, "load parquet", lambda: self.parquet(url or load.href))
        else:
            self.record(
                document.href, f"load {load.format}", lambda: self.probe(load.href, load.format)
            )

    def probe(self, url: str, kind: str) -> str:
        """Check range support, Content-Length, and the PMTiles magic of one file."""
        headers = head(url)
        if "Content-Length" not in headers:
            msg = "HEAD returned no Content-Length"
            raise ValueError(msg)
        body, _final, got = fetch(url, "0-126")
        if len(body) > 127:
            msg = "server ignored the Range header"
            raise ValueError(msg)
        if kind == "pmtiles" and not body.startswith(PMTILES_MAGIC):
            msg = f"not a PMTiles archive (starts {body[:8]!r})"
            raise ValueError(msg)
        return f"{headers['Content-Length']} bytes, {got.get('Content-Type', '?')}"

    def first_item(self, document: Document) -> str:
        """Read the GeoParquet file of the first item below ``document``, as the item walk does."""
        node = next((child for child in document.children if child.kind == "item"), None)
        if node is None:
            msg = "no item directly below the collection"
            raise ValueError(msg)
        item = read_document(json.loads(fetch(node.href)[0]), node.href)
        href = item_href(item.assets)
        if href is None:
            msg = f"{node.href} has no data file"
            raise ValueError(msg)
        return f"items: {self.parquet(href)}"

    def parquet(self, url: str) -> str:
        """Read the schema, the geo metadata, and the estimate, as "Load full data" does."""
        import duckdb

        try:
            plan = parquet_query.read_plan(cast("parquet_query.Connection", self.con), url)
            count = parquet_query.estimate(cast("parquet_query.Connection", self.con), url, plan)
        except (duckdb.IOException, duckdb.HTTPException, duckdb.InvalidInputException) as error:
            raise ValueError(str(error)) from error
        return f"geometry={plan.geometry!r} estimate={count}"

    def styles(self, document: Document) -> None:
        """Check the default style and that its PMTiles sources resolve to archives."""
        styles, archives = document.styles, style.archive_urls(document)
        if archives and not styles and document.kind == "collection":
            self.flag(document.href, "style", "PMTiles with no style asset")
        if len(styles) > 1 and document.default_style is None:
            self.flag(document.href, "style", f"{len(styles)} styles and none has role default")
        chosen = document.default_style or (styles[0] if styles else None)
        if chosen is not None:
            fallback = archives[0] if len(archives) == 1 else None
            self.record(document.href, "style", lambda: self.style(chosen.href, archives, fallback))

    def style(self, url: str, archives: list[str], fallback: str | None) -> str:
        """Fetch a style, match its sources to archives, and fetch its sprite."""
        body, _final, _headers = fetch(url)
        parsed = style.parse_style(body)
        sources = style.pmtiles_sources(parsed, url, fallback)
        if not sources:
            msg = "no PMTiles source in the style"
            raise ValueError(msg)
        stray = sorted(set(sources.values()) - set(archives))
        for archive in stray:
            self.probe(archive, "pmtiles")
        sprite = style.sprite_root(parsed, url)
        if sprite:
            fetch(f"{sprite}.json")
        return f"{len(sources)} sources, {len(stray)} outside the collection links"

    def thumbnail(self, document: Document) -> None:
        """Fetch the thumbnail and check that it is an image."""
        thumb = document.thumbnail
        if thumb is None:
            if document.kind == "collection":
                self.flag(document.href, "thumbnail", "no thumbnail asset")
            return

        def run() -> str:
            body, _final, _headers = fetch(thumb.href)
            if not body.startswith(IMAGE_MAGIC):
                msg = f"not an image (starts {body[:8]!r})"
                raise ValueError(msg)
            return f"{len(body)} bytes"

        self.record(document.href, "thumbnail", run)

    def downloads(self, document: Document) -> None:
        """Flag download paths with a glob or no file name."""
        for planned in files_of(document, document.href):
            name = planned.path.rsplit("/", 1)[-1]
            if is_glob(planned.url) or not name or name == "index":
                self.flag(document.href, "download path", f"{planned.url} -> {planned.path}")


def sweep_catalog(
    entry: registry.CatalogEntry,
    max_documents: int,
    con: parquet_query.Connection | None,
    checks: Executor,
    mirror_lists: threading.Semaphore | None = None,
) -> list[Result]:
    """Walk one catalog, check its documents on ``checks``, and return the results in walk order."""
    sweep = Sweep(entry.id, max_documents, con, mirror_lists)
    parts: list[tuple[Sweep, Future[None]]] = []
    for document, raw in sweep.walk(entry.url):
        part = Sweep(entry.id, max_documents, con, mirror_lists)
        parts.append((part, checks.submit(part.check, document, raw)))
    for part, done in parts:
        done.result()
        sweep.results.extend(part.results)
    return sweep.results


def markdown(results: list[Result]) -> str:
    """Return the failures as a Markdown report with a count per check."""
    failures = [result for result in results if not result.ok]
    counts = Counter(result.check for result in failures)
    lines = [
        f"# Registry sweep: {len(failures)} failures in {len(results)} checks",
        "",
        "| Check | Failures |",
        "|---|---|",
        *(f"| {check} | {count} |" for check, count in counts.most_common()),
        "",
        "| Catalog | Document | Check | Detail |",
        "|---|---|---|---|",
    ]
    lines += [
        f"| {r.catalog} | {r.document} | {r.check} | {r.detail.replace('|', '/')} |"
        for r in sorted(failures, key=lambda r: (r.check, r.catalog, r.document))
    ]
    return "\n".join(lines) + "\n"


def registry_entries(only: list[str] | None) -> list[registry.CatalogEntry]:
    """Return the registered catalogs, or those whose ids are in ``only``."""
    body, _final, _headers = fetch(registry.REGISTRY_URL)
    entries = registry.parse_registry(json.loads(body), registry.REGISTRY_URL)
    if not entries:
        msg = "The registry export has no readable catalog links"
        raise registry.RegistryError(msg)
    selected = [entry for entry in entries if entry.id in only] if only else entries
    if not selected:
        msg = "No requested catalog IDs are present in the registry"
        raise registry.RegistryError(msg)
    return selected


def write_report(out: Path, results: list[Result], *, catalog_warnings: bool = False) -> int:
    """Write both reports and return the status for the selected catalog policy."""
    out.mkdir(parents=True, exist_ok=True)
    (out / "sweep.json").write_text(json.dumps([asdict(r) for r in results], indent=1))
    (out / "sweep.md").write_text(markdown(results))
    return int(not catalog_warnings and any(not result.ok for result in results))


def main(argv: list[str] | None = None) -> int:
    """Sweep the registry and write the report."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--out", type=Path, default=Path("sweep"))
    parser.add_argument("--only", nargs="*", default=None, help="catalog ids to sweep")
    parser.add_argument("--max-documents", type=int, default=300)
    parser.add_argument("--workers", type=int, default=8, help="catalogs to walk at once")
    parser.add_argument(
        "--check-workers", type=int, default=8, help="documents to check at once, in all catalogs"
    )
    parser.add_argument(
        "--mirror-workers", type=int, default=2, help="mirror listings to hold in memory at once"
    )
    parser.add_argument(
        "--catalog-warnings", action="store_true", help="report downstream catalog findings"
    )
    args = parser.parse_args(argv)
    entries = registry_entries(args.only)
    con = parquet_query.connection()
    lock = threading.Lock()
    mirror_lists = threading.BoundedSemaphore(args.mirror_workers)
    results: list[Result] = []

    def run(entry: registry.CatalogEntry, checks: Executor) -> None:
        found = sweep_catalog(entry, args.max_documents, con, checks, mirror_lists)
        with lock:
            results.extend(found)
        print(f"{entry.id}: {sum(not r.ok for r in found)} failures", file=sys.stderr)

    with ThreadPoolExecutor(args.check_workers) as checks, ThreadPoolExecutor(args.workers) as pool:
        list(pool.map(lambda entry: run(entry, checks), entries))
    return write_report(args.out, results, catalog_warnings=args.catalog_warnings)


if __name__ == "__main__":
    sys.exit(main())
