from __future__ import annotations

import pytest

from portolan_registry_qgis.core import parquet_query


@pytest.fixture(scope="module")
def con():
    """Open the shared DuckDB connection for one module, then close it."""
    pytest.importorskip("duckdb")
    connection = parquet_query.connection()
    yield connection
    parquet_query.close()
