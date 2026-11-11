"""
Caricamento e gestione modulare dei prompt per Vinted Agent.

Struttura:
- prompts/system/ : logica di base, schemi JSON, regole di catalogazione e prezzi (core).
- prompts/style/  : linee guida di stile, tono, formule per il titolo e struttura delle descrizioni (modificabili).
"""
import logging
from pathlib import Path
from .config import settings

log = logging.getLogger("prompts")


def _get_prompts_dir() -> Path:
    p = getattr(settings, "prompts_dir", None)
    if p and isinstance(p, Path) and p.is_dir():
        return p
    # Fallback standard rispetto alla root del progetto
    fallback = Path(__file__).resolve().parent.parent / "prompts"
    return fallback


def read_prompt(rel_path: str, fallback_text: str = "") -> str:
    """Legge un prompt su file se presente, altrimenti ricorre al fallback interno."""
    prompts_dir = _get_prompts_dir()
    target = prompts_dir / rel_path
    if target.is_file():
        try:
            content = target.read_text(encoding="utf-8").strip()
            if content:
                return content
        except Exception as e:
            log.warning("Impossibile leggere il prompt %s: %s", target, e)
    return fallback_text.strip()


def get_style_prompt(name: str | None = None) -> str:
    """Restituisce il prompt di stile personalizzabile (es. prompts/style/description_style.txt)."""
    filename = name or getattr(settings, "style_prompt", "description_style.txt")
    return read_prompt(f"style/{filename}", fallback_text=DEFAULT_STYLE_PROMPT)


STYLE_PRESETS_META = [
    {
        "key": "professionale",
        "label": "Professionale",
        "icon": "💼",
        "description": "Curato, trasparente e oggettivo (consigliato)",
    },
    {
        "key": "simpatico",
        "label": "Simpatico",
        "icon": "😊",
        "description": "Caloroso, informale ed empatico",
    },
    {
        "key": "entusiasta",
        "label": "Entusiasta",
        "icon": "🔥",
        "description": "Vivace, energico e orientato al look",
    },
    {
        "key": "sintetico",
        "label": "Sintetico",
        "icon": "⚡",
        "description": "Minimale, essenziale e telegrafico",
    },
]


def list_style_presets() -> list[dict]:
    """Restituisce i metadati dei preset di stile disponibili."""
    return STYLE_PRESETS_META


def get_preset_content(key: str) -> str:
    """Carica il testo di un preset specifico (file prompts/style/<key>.txt o fallback)."""
    clean_key = Path(key).stem.lower()
    return read_prompt(f"style/{clean_key}.txt", fallback_text=DEFAULT_STYLE_PROMPT)


def list_style_prompts() -> list[str]:
    """Elenca tutti i file di stile presenti in prompts/style/."""
    style_dir = _get_prompts_dir() / "style"
    if not style_dir.is_dir():
        return ["description_style.txt"]
    files = [f.name for f in style_dir.iterdir() if f.is_file() and f.suffix in (".txt", ".md")]
    if "description_style.txt" not in files:
        files.insert(0, "description_style.txt")
    return sorted(files)


def save_style_prompt(filename: str, content: str) -> Path:
    """Salva il contenuto di uno style prompt in prompts/style/."""
    clean_name = Path(filename).name
    if not clean_name.endswith((".txt", ".md")):
        clean_name += ".txt"
    style_dir = _get_prompts_dir() / "style"
    style_dir.mkdir(parents=True, exist_ok=True)
    target = style_dir / clean_name
    target.write_text(content.strip() + "\n", encoding="utf-8")
    return target


DEFAULT_STYLE_PROMPT = """STILE E TONO: PROFESSIONALE, TRASPARENTE E CURATO
- Tono cordiale, oggettivo e descrittivo: presenta i capi valorizzandone la qualità senza ricorrere a vuoti superlativi commerciali (evita assolutamente "affarone", "stupendo", "imperdibile", "favoloso", emoji urlate e hashtag).
- Trasparenza assoluta su segni d'uso e difetti: se vedi pilling, piccole macchie, segni di usura, orli ritoccati o fili tirati, segnalali con massima franchezza. Chi compra su Vinted apprezza l'onestà e lascia recensioni a 5 stelle.
- Prospettiva naturale del venditore: parla in prima persona come chi ha il capo nell'armadio ("Vendo per cambio taglia/inutilizzo"), evitando formule impersonali come "dalle foto si nota" o "l'immagine evidenzia".
- Sicurezza sulle buone condizioni: in assenza di difetti evidenti, dichiara chiaramente lo stato impeccabile (es. "Nessun buco, macchia o segno d'usura rilevato.").

REGOLE PER IL TITOLO (40-60 caratteri)
- Formula consigliata: [Brand] + [Modello/Tipologia] + [Colore o dettaglio distintivo] + [Taglia].
- Punti di forza: se presenti in etichetta (es. Made in Italy, 100% lino, 100% lana vergine, puro cotone, cashmere o seta), inseriscili nel titolo subito dopo il brand o la tipologia per massimizzare la visibilità nelle ricerche.
- Esempi di titoli efficaci:
  * "Giacca in denim Levi's vintage lavaggio medio taglia L"
  * "Maglione Benetton girocollo 100% lana verde foresta M"
  * "Sneakers bianche in tela con suola in gomma 42"

STRUTTURA DELLA DESCRIZIONE
Organizza il testo in modo ordinato, arioso e leggibile anche da schermo mobile:

1. INTRODUZIONE & VESTIBILITÀ:
   Una o due frasi fluide che presentano il capo, il tipo di taglio e la silhouette.
   Esempio: "Elegante blazer monopetto sfoderato a due bottoni, linea contemporanea e tessuto traspirante. Perfetto sia per occasioni casual che formali."

2. STATO REALE E TAGLIA:
   Dichiara subito e chiaramente condizioni e taglia (niente sezioni nascoste):
   - "Condizioni: Ottime, indossato pochissime volte, privo di difetti."
   - "Taglia: L (vestibilità regolare, corrisponde a una 50 italiana)."
   Se sono presenti difetti, indicali subito qui in modo preciso.

3. DETTAGLI & CARATTERISTICHE:
   Elenco puntato sintetico con le specifiche rilevanti:
   - Brand: [Marca]
   - Modello: [Modello o tipologia specifica]
   - Materiale: [es. 100% cotone / denim / lino]
   - Colore: [Colore principale ed eventuali fantasie]
   - Dettagli distintivi: [tasche, tipo di chiusura, spacchetti, bottoni, finiture]

4. CHIUSURA CORDIALE:
   Breve invito finale per rassicurare l'acquirente:
   "Spedizione rapida entro 24/48 ore. Per qualsiasi domanda, chiarimento o richiesta di foto e misure extra, scrivimi pure in chat!"
"""


def get_catalog_base_prompt() -> str:
    """Restituisce il system prompt base di catalogazione (prompts/system/catalog_base.txt)."""
    return read_prompt("system/catalog_base.txt")


def get_system_prompt() -> str:
    """
    Combina il prompt base di sistema (regole Vinted/pricing) con lo stile di descrizione scelto.
    Viene ricaricato dinamicamente per recepire modifiche immediate senza riavviare.
    """
    base = get_catalog_base_prompt()
    style = get_style_prompt()
    if base and style:
        return f"{base}\n\n---\n\n{style}"
    return base or style


def get_category_prompt() -> str:
    return read_prompt("system/category.txt")


def get_attribute_prompt() -> str:
    return read_prompt("system/attribute.txt")


def get_measure_prompt() -> str:
    return read_prompt("system/measure.txt")


def get_photo_roles_prompt() -> str:
    return read_prompt("system/photo_roles.txt")


def get_label_reading_prompt() -> str:
    return read_prompt("system/label_reading.txt")


def get_grouping_prompt() -> str:
    return read_prompt("system/grouping.txt")
