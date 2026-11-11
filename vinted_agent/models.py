"""Modelli dati: il prodotto salvato nel catalogo locale."""

from __future__ import annotations

from datetime import datetime, timezone
from typing import Literal

from pydantic import BaseModel, Field

Status = Literal["new", "generating", "draft", "ready", "uploading", "uploaded", "error"]


def now_iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


class Product(BaseModel):
    """Un articolo del catalogo. Tutti i campi sono modificabili dalla web app."""

    id: str
    status: Status = "new"
    created_at: str = Field(default_factory=now_iso)
    updated_at: str = Field(default_factory=now_iso)
    rev: int = 0  # incrementato a ogni salvataggio: versione negli URL delle foto (cache-busting)
    photos: list[str] = Field(default_factory=list, description="Nomi file in ordine (il primo è la copertina)")

    # Campi annuncio
    title: str = ""
    description: str = ""
    catalog_id: int | None = None
    catalog_path: str = ""
    brand: str = ""
    brand_id: int | None = None
    size_label: str = ""
    size_id: int | None = None
    condition_id: int | None = None
    color_ids: list[int] = Field(default_factory=list)
    package_size_id: int | None = None
    price: float | None = None
    currency: str = "EUR"
    is_unisex: bool = False
    # altri attributi obbligatori del form Vinted per la categoria (es. {"skirt_length": [393]})
    extra_attributes: dict[str, list[int]] = Field(default_factory=dict)

    # Supporto prezzo / revisione
    price_min: float | None = None
    price_max: float | None = None
    price_reasoning: str = ""
    # prezzo suggerito da Vinted (vedi vinted.lookup.price_suggestion): {price, min, max, midpoint, sold_items, basis}
    vinted_suggestion: dict | None = None
    ai_notes: list[str] = Field(default_factory=list, description="Cose da verificare segnalate dall'AI")
    user_notes: str = ""

    # Esito upload
    vinted_item_id: int | None = None
    vinted_url: str = ""
    last_error: str = ""
    # errori di validazione restituiti da Vinted all'ultimo upload: [{"field": "size", "label": "Taglia", "message": "..."}]
    vinted_errors: list[dict] = Field(default_factory=list)

    def touch(self) -> None:
        self.updated_at = now_iso()
        self.rev += 1

    def validation_errors(self) -> list[str]:
        """Controlli bloccanti prima dell'upload (stessi del tool Go, size_id facoltativo)."""
        errors = []
        if not self.title.strip():
            errors.append("Titolo mancante")
        if not self.description.strip():
            errors.append("Descrizione mancante")
        if not self.catalog_id:
            errors.append("Categoria (catalog_id) mancante")
        if not self.condition_id:
            errors.append("Condizioni mancanti")
        if not self.package_size_id:
            errors.append("Dimensione pacco mancante")
        if not self.price or self.price <= 0:
            errors.append("Prezzo non valido")
        if not self.photos:
            errors.append("Nessuna foto")
        return errors


# Campi che la web app può modificare con PUT
EDITABLE_FIELDS = {
    "status", "photos", "title", "description", "catalog_id", "catalog_path", "brand", "brand_id",
    "size_label", "size_id", "condition_id", "color_ids", "package_size_id", "price", "currency",
    "is_unisex", "extra_attributes", "price_min", "price_max", "price_reasoning", "ai_notes", "user_notes",
}
