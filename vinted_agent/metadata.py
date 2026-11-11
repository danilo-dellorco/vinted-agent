"""Metadati Vinted statici: categorie (IT), brand, colori, condizioni, dimensioni pacco.

Fonte categorie: albero del form di vendita Vinted (GET /api/v2/item_upload/catalogs, snapshot novembre 2026):
è quello che conta per pubblicare (le categorie dismesse, es. "Minigonne", vengono rifiutate).
Fonte brand: https://github.com/JakobAIOdev/vinted-dataset (snapshot aprile 2026).
Taglie e brand non presenti vengono risolti live da `vinted.lookup`.
"""

from __future__ import annotations

import difflib
import json
import unicodedata
from dataclasses import dataclass
from functools import lru_cache

from .config import RESOURCES_DIR

# id -> etichetta italiana (id Vinted, validi per tutti i domini)
COLORS: dict[int, str] = {
    1: "Nero", 2: "Marrone", 3: "Grigio", 4: "Beige", 5: "Rosa", 6: "Viola", 7: "Rosso",
    8: "Giallo", 9: "Blu", 10: "Verde", 11: "Arancione", 12: "Bianco", 13: "Argento", 14: "Oro",
    15: "Multicolore", 16: "Cachi", 17: "Turchese", 20: "Crema", 21: "Albicocca", 22: "Corallo",
    23: "Bordeaux", 24: "Rosa antico", 25: "Lilla", 26: "Azzurro", 27: "Blu navy",
    28: "Verde scuro", 29: "Senape", 30: "Verde menta", 32: "Trasparente",
}

# condition id (item_attributes.code = "condition")
CONDITIONS: dict[int, str] = {
    6: "Nuovo con cartellino",
    1: "Nuovo senza cartellino",
    2: "Ottime condizioni",
    3: "Buone condizioni",
    4: "Discrete condizioni",
}

PACKAGE_SIZES: dict[int, str] = {
    1: "Piccolo (max 500 g) – busta grande",
    2: "Medio (max 1 kg) – scatola da scarpe",
    3: "Grande (max 2 kg) – scatola da trasloco",
}


def resolve_package_size_id(catalog_id: int | None, package_size_id: int | None) -> int:
    """Id del pacco da inviare a Vinted: quello scelto (anche un id specifico di categoria, es. 11),
    altrimenti "Piccolo". Se Vinted lo rifiuta per la categoria, gli uploader riprovano con un id
    alternativo (vedi gestione degli errori package_size in vinted/uploader.py e vinted/browser.py)."""
    return package_size_id or 1


def _norm(text: str) -> str:
    text = unicodedata.normalize("NFKD", text).encode("ascii", "ignore").decode()
    return "".join(ch for ch in text.lower() if ch.isalnum())


@dataclass(frozen=True)
class CatalogNode:
    id: int
    title: str
    path: str  # "Donna > Vestiti > Jeans > Jeans skinny"
    depth: int
    is_leaf: bool
    children: tuple[int, ...] = ()


@lru_cache(maxsize=1)
def _catalog_tree() -> list[dict]:
    return json.loads((RESOURCES_DIR / "catalog_it.json").read_text(encoding="utf-8"))


@lru_cache(maxsize=1)
def catalog_nodes() -> dict[int, CatalogNode]:
    nodes: dict[int, CatalogNode] = {}

    def walk(items: list[dict], parents: list[str]) -> None:
        for item in items:
            path = parents + [item["title"]]
            nodes[item["id"]] = CatalogNode(
                id=item["id"], title=item["title"], path=" > ".join(path), depth=len(parents),
                is_leaf=not item["children"], children=tuple(c["id"] for c in item["children"]),
            )
            walk(item["children"], path)

    walk(_catalog_tree(), [])
    return nodes


@lru_cache(maxsize=1)
def catalog_groups_prompt_text() -> str:
    """Solo i nodi NON foglia (≈420 righe invece di ≈2.900): '  1839 Jeans'.

    Il modello sceglie un gruppo; la foglia finale si risolve dopo (vedi `leaves_under`).
    """
    lines: list[str] = []

    def walk(items: list[dict], depth: int) -> None:
        for item in items:
            if item["children"]:
                lines.append(f"{'  ' * depth}{item['id']} {item['title']}")
                walk(item["children"], depth + 1)

    walk(_catalog_tree(), 0)
    return "\n".join(lines)


def leaves_under(node_id: int) -> list[CatalogNode]:
    """Tutte le foglie discendenti di un nodo (il nodo stesso se è una foglia)."""
    nodes = catalog_nodes()
    node = nodes.get(node_id)
    if node is None:
        return []
    if node.is_leaf:
        return [node]
    result: list[CatalogNode] = []
    for child in node.children:
        result.extend(leaves_under(child))
    return result


def _stem(term: str) -> str:
    """Stem grezzo per l'italiano: 'felpa'/'felpe' -> 'felp', 'sneakers' -> 'sneaker'."""
    if len(term) > 4 and term[-1] in "aeios":
        return term[:-1]
    return term


def search_catalog(query: str, limit: int = 30, leaves_only: bool = True) -> list[CatalogNode]:
    synonyms = {"sneaker": "ginnastic", "hoodie": "cappucci", "tshirt": "magliett", "jacket": "giacc"}
    terms = [synonyms.get(_stem(_norm(t)), _stem(_norm(t))) for t in query.split() if _norm(t)]
    results = []
    for node in catalog_nodes().values():
        if leaves_only and not node.is_leaf:
            continue
        haystack = _norm(node.path)
        if all(t in haystack for t in terms):
            results.append(node)
    results.sort(key=lambda n: (n.depth, n.path))
    return results[:limit]


@lru_cache(maxsize=1)
def brands() -> dict[str, int]:
    return json.loads((RESOURCES_DIR / "brands.json").read_text(encoding="utf-8"))


def find_brand_local(name: str) -> tuple[str, int] | None:
    """Match esatto (normalizzato) sul dataset locale dei brand."""
    if not name.strip():
        return None
    target = _norm(name)
    for title, brand_id in brands().items():
        if _norm(title) == target:
            return title, brand_id
    return None


def best_match(label: str, options: list[tuple[int, str]], cutoff: float = 0.75) -> tuple[int, str] | None:
    """Trova l'opzione (id, titolo) più simile a `label`."""
    if not label.strip() or not options:
        return None
    target = _norm(label)
    for opt_id, title in options:
        if _norm(title) == target:
            return opt_id, title
    normalized = {_norm(title): (opt_id, title) for opt_id, title in options}
    close = difflib.get_close_matches(target, list(normalized), n=1, cutoff=cutoff)
    return normalized[close[0]] if close else None
