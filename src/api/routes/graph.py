"""API route: graph - Neo4j entity / relation queries.

Phase 6.5: read-only queries against the enterprise knowledge graph.
Neo4j access goes through the existing Neo4jClient (src/core/neo4j_client.py);
if Neo4j is unavailable (no NEO4J_PASSWORD, no server, ...) the endpoints
return empty lists rather than errors, so the frontend can show a correct
empty state.  Credentials never leave the process; errors are logged with
credential-safe details only.
"""

from __future__ import annotations

import logging
import threading
from typing import Any

from fastapi import APIRouter, Query

router = APIRouter(tags=["graph"])
logger = logging.getLogger("eae.api.graph")

# One shared Neo4jClient (and therefore one underlying driver + connection
# pool) for the whole process, guarded by a lock so concurrent requests do
# not race on first construction.  Creating a fresh GraphDatabase.driver()
# per request would leak connection pools without bound.
_shared_client: Any | None = None
_shared_client_lock = threading.Lock()


def _neo4j_client() -> Any | None:
    """Return the process-wide Neo4jClient, or None when offline.

    ``Neo4jClient()`` is lazy — constructing it never fails.  When
    ``NEO4J_PASSWORD`` is unset (the normal local-dev / CI case) or the
    server is unreachable, connecting raises :class:`Neo4jUnavailableError`;
    in that case the endpoints return empty lists instead of crashing.

    The client is memoised per process so the neo4j driver's connection pool
    is created exactly once and shared by all requests (no per-request leak).
    """
    global _shared_client
    with _shared_client_lock:
        if _shared_client is None:
            try:
                from src.core.neo4j_client import Neo4jClient, Neo4jUnavailableError

                candidate = Neo4jClient()
                candidate.get_driver()  # force connect so offline shows up here
                _shared_client = candidate
                logger.info("shared Neo4j client initialised for %s", candidate.uri)
            except Neo4jUnavailableError as exc:
                logger.warning("Neo4j offline (%s); returning empty result", exc.message)
                return None
            except Exception:  # noqa: BLE001
                logger.warning("Neo4j client unavailable; returning empty result")
                return None
    return _shared_client


# Business keys used when a node has no display name.  The KG nodes are typed
# (Customer / Order / Invoice / StockItem / Supplier / BuyingGroup / City) and
# only Customer, StockItem, Supplier, BuyingGroup and City carry ``name``;
# Order and Invoice are identified by their numeric id.  Without a fallback the
# UI receives ``target: null`` for every order/invoice relation and renders a
# single broken "null" node.
_ID_KEYS: tuple[tuple[str, str], ...] = (
    ("customer_id", "Customer"),
    ("order_id", "Order"),
    ("invoice_id", "Invoice"),
    ("stock_item_id", "StockItem"),
    ("supplier_id", "Supplier"),
    ("buying_group_id", "BuyingGroup"),
    ("city_id", "City"),
    ("delivery_city_id", "City"),
)

# Per-label business key.  This must take priority over the property order in
# ``_ID_KEYS``: an Order node also carries ``customer_id``, so a naive scan
# would label the order as "Customer #29484" instead of "Order #50756".
_LABEL_ID_KEY: dict[str, str] = {
    "customer": "customer_id",
    "order": "order_id",
    "invoice": "invoice_id",
    "stockitem": "stock_item_id",
    "supplier": "supplier_id",
    "buyinggroup": "buying_group_id",
    "city": "city_id",
}


def _node_label(node: Any) -> str:
    try:
        return str(next(iter(node.labels), ""))
    except Exception:  # noqa: BLE001 - non-Node value from a custom driver
        return ""


def _node_props(node: Any) -> dict[str, Any]:
    try:
        return dict(node)
    except Exception:  # noqa: BLE001
        return {}


def _display_name(node: Any) -> str:
    """Human-readable label for any KG node (never ``None``)."""
    props = _node_props(node)
    name = props.get("name")
    if name not in (None, ""):
        return str(name)
    label = _node_label(node)
    key = _LABEL_ID_KEY.get(label.lower())
    if key:
        value = props.get(key)
        if value not in (None, ""):
            return f"{label} #{value}"
    for key, label in _ID_KEYS:
        value = props.get(key)
        if value not in (None, ""):
            return f"{label} #{value}"
    element_id = getattr(node, "element_id", None)
    return str(element_id) if element_id else ""


def _entity_id(node: Any) -> str:
    """Stable id for a KG node: business key first, element id as fallback."""
    props = _node_props(node)
    label = _node_label(node)
    key = _LABEL_ID_KEY.get(label.lower())
    if key:
        value = props.get(key)
        if value not in (None, ""):
            return str(value)
    for key, _label in (("id", ""), *_ID_KEYS):
        value = props.get(key)
        if value not in (None, ""):
            return str(value)
    element_id = getattr(node, "element_id", None)
    return str(element_id) if element_id else ""


def _query_entities(client: Any, search: str | None, limit: int) -> list[dict[str, Any]]:
    if client is None:
        return []
    if search:
        cypher = (
            "MATCH (n) WHERE n.name CONTAINS $search "
            "RETURN n LIMIT $limit"
        )
        params: dict[str, Any] = {"search": search, "limit": limit}
    else:
        cypher = "MATCH (n) RETURN n LIMIT $limit"
        params = {"limit": limit}

    try:
        result = client.execute_readonly(cypher, parameters=params)
    except Exception:  # noqa: BLE001
        logger.exception("graph entity query failed")
        return []

    entities: list[dict[str, Any]] = []
    for row in result.records:
        node = row.get("n")
        if node is None:
            continue
        try:
            label = next(iter(node.labels), "")
        except AttributeError:  # driver not installed / non-Node value
            continue
        entities.append({
            "id": _entity_id(node),
            "name": _display_name(node),
            "type": label,
            "properties": {k: v for k, v in dict(node).items() if k not in ("id", "name")},
        })
    return entities


def _query_relations(client: Any, entity_name: str | None, limit: int) -> list[dict[str, Any]]:
    if client is None:
        return []
    if entity_name:
        cypher = (
            "MATCH (a {name: $name})-[r]->(b) "
            "RETURN a, type(r) AS rel_type, b LIMIT $limit"
        )
        params: dict[str, Any] = {"name": entity_name, "limit": limit}
    else:
        cypher = (
            "MATCH (a)-[r]->(b) "
            "RETURN a, type(r) AS rel_type, b LIMIT $limit"
        )
        params = {"limit": limit}

    try:
        result = client.execute_readonly(cypher, parameters=params)
    except Exception:  # noqa: BLE001
        logger.exception("graph relation query failed")
        return []

    relations: list[dict[str, Any]] = []
    for row in result.records:
        relations.append({
            "source": _display_name(row.get("a")),
            "type": row.get("rel_type", ""),
            "target": _display_name(row.get("b")),
        })
    return relations


@router.get("/graph/entities")
def list_entities(
    search: str | None = Query(default=None),
    limit: int = Query(default=50, le=200),
) -> list[dict[str, Any]]:
    client = _neo4j_client()
    return _query_entities(client, search, limit)


@router.get("/graph/relations")
def list_relations(
    entity: str | None = Query(default=None, description="Filter relations by entity name"),
    limit: int = Query(default=50, le=200),
) -> list[dict[str, Any]]:
    client = _neo4j_client()
    return _query_relations(client, entity, limit)


__all__ = ["router"]
