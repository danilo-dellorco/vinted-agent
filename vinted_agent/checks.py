"""Controlli prima della pubblicazione (oltre a Product.validation_errors, che è solo locale)."""

from __future__ import annotations

import logging

from .models import Product

log = logging.getLogger("checks")

SIZE_REQUIRED = "Taglia mancante: per questa categoria Vinted la richiede"


def upload_blockers(product: Product, allow_network: bool = True) -> list[str]:
    """Errori che impedirebbero la pubblicazione.

    allow_network=False usa solo la cache delle taglie (per le risposte veloci della web app);
    True la scarica se manca (prima di mettere in coda un upload).
    """
    errors = product.validation_errors()
    if product.catalog_id and not product.size_id:
        from .vinted import lookup

        try:
            sizes = lookup.sizes_for_catalog(product.catalog_id) if allow_network else lookup.cached_sizes(product.catalog_id)
        except Exception as exc:  # lookup non disponibile: lo dirà Vinted all'upload
            log.info("[checks] taglie non verificabili per %s: %s", product.catalog_id, exc)
            sizes = None
        if sizes:
            errors.append(SIZE_REQUIRED)
    if product.catalog_id:
        from . import metadata

        node = metadata.catalog_nodes().get(product.catalog_id)
        if node is None or not node.is_leaf:
            errors.append("Categoria non più valida su Vinted: scegline una nuova")
        errors += missing_extra_attributes(product, allow_network)
    return errors


def missing_extra_attributes(product: Product, allow_network: bool = True) -> list[str]:
    """Attributi obbligatori della categoria (oltre a taglia/condizioni) non ancora compilati."""
    from .vinted import lookup

    try:
        attributes = (lookup.category_attributes(product.catalog_id) if allow_network
                      else lookup.cached_attributes(product.catalog_id))
    except Exception as exc:  # lookup non disponibile: lo dirà Vinted all'upload
        log.info("[checks] attributi non verificabili per %s: %s", product.catalog_id, exc)
        return []
    return [f"{a['title']} mancante: per questa categoria Vinted la richiede"
            for a in lookup.required_extra_attributes(attributes or [])
            if not (product.extra_attributes or {}).get(a["code"])]
