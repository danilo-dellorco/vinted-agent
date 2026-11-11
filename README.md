# Vinted Agent

**Riduci drasticamente i tempi di catalogazione, editing e vendita su Vinted sfruttando il raggruppamento automatico e la generazione delle descrizioni tramite AI.**

Vendere lotti di capi o svuotare l'armadio su Vinted richiede solitamente ore di noioso inserimento manuale (titoli, descrizioni, categorie a 4 livelli, taglie, colori e prezzi per ogni singolo articolo).

Con Vinted Agent il processo diventa lineare e immediato: **fai tutte le foto in una sola sessione e carichi l'intero lotto**. L'AI si occupa del lavoro pesante di catalogazione, lasciando a te solo la revisione finale prima della pubblicazione.

```mermaid
flowchart LR
    A["📸 1. Scatto Continuo"] --> B["📤 2. Carica Foto"]
    B --> C["🤖 3. Visione & Catalogazione AI"]
    C --> D["🔍 4. Revisione Umana"]
    D --> E["🚀 5. Pubblicazione Automatica"]
```

1. **Scatto Continuo**:
   Fotografi tutti i capi in sequenza dal tuo smartphone (panoramica, etichette e dettagli) senza fermarti a inserire dati.
2. **Carica Foto**:
   Upload dell'intero lotto in blocco da smartphone via Wi-Fi (`http://IP-LOCALE:8000/#/inbox`) o trascinando da PC.
3. **Visione & Catalogazione AI**:
   L'AI separa gli scatti per capo e compila scheda tecnica, categoria ufficiale Vinted, taglia, misure ed etichette con stima del prezzo.
4. **Revisione Umana**:
   Controllo rapido di prezzi, taglie e descrizioni con applicazione del formato 3:4 anti-taglio alle copertine.
5. **Pubblicazione Automatica**:
   Upload in serie con un click su *"Carica tutti i pronti"* per pubblicare gli annunci verificati direttamente sulla tua vetrina.

📖 **Guida passo-passo con screenshot** (login, caricamento foto, raggruppamento, generazione, revisione, prezzo, pubblicazione): vedi [GUIDE.md](GUIDE.md).

## Indice

- [Guida all'Uso (passo-passo)](GUIDE.md)
- [Panoramica delle Funzionalità](#panoramica-delle-funzionalità)
- [Schermate dell'Applicazione](#schermate-dellapplicazione)
- [Personalizzazione dei Prompt e dello Stile delle Descrizioni](#personalizzazione-dei-prompt-e-dello-stile-delle-descrizioni)
- [Requisiti e Setup](#requisiti-e-setup)
- [Configurazione Backend AI](#configurazione-backend-ai)
- [Comandi CLI](#comandi-cli)
- [Limiti del Progetto ed Errori Noti](#limiti-del-progetto-ed-errori-noti)
- [Come Contribuire](#come-contribuire)
- [Crediti e Ringraziamenti](#crediti-e-ringraziamenti)
- [Disclaimer e Note Legali](#disclaimer-e-note-legali)

---

## Panoramica delle Funzionalità

### 1. Catalogazione e Visione AI
Fornendo solo le foto, l'AI esamina i capi d'abbigliamento e compila in automatico:
- Titolo ottimizzato e descrizione trasparente con dettagli e materiali
- Categoria ufficiale e taglia coerente con gli standard di catalogo
- Condizioni d'uso, brand rilevato, colori e dimensione del pacco
- Prezzo di vendita consigliato basato sulla fascia di mercato

### 2. Photo Studio: Formato 3:4 Anti-Taglio e Ritaglio
Le anteprime nel feed mobile di Vinted sono in formato **verticale 3:4**. Le foto ravvicinate vengono spesso tagliate ai lati (es. maniche e spalle escluse).
- **Incornicia per Vinted**: inserisce la foto in proporzione 3:4 (o 1:1) su sfondo bianco, con slider per scalare la dimensione (es. 85%) e posizionamento libero per evitare ogni taglio.
- **Simulazione card Vinted**: visualizza in tempo reale l'aspetto dell'anteprima nel feed dell'app.
- **Strumento Ritaglio**: ritaglio a mano libera o con formati bloccati (1:1, 3:4, 4:3), griglia compositiva dei terzi e maniglie mobili.
- **Ripristino originale (`↺`)**: salvataggio automatico delle versioni originali non ritoccate e rimozione istantanea di cornici e modifiche (singola foto o selezione multipla).

### 3. Gestione Vetrina Live e Ripubblicazione Rapida
- Sincronizzazione degli annunci pubblicati sul proprio profilo con statistiche (visualizzazioni, preferiti, data di caricamento).
- Controllo incrociato con il catalogo locale tramite badge di stato.
- **Salva nel catalogo**: scarica foto ad alta risoluzione e parametri dai propri annunci esistenti.
- **Ripubblica annuncio**: consente di aggiornare e ricaricare articoli con poche visualizzazioni per rilanciarli.
- **Filtri rapidi**: seleziona in blocco capi con poche visualizzazioni, tanti preferiti o non ancora archiviati.

### 4. Caricamento da Smartphone via Wi-Fi Locale (Carica Foto)
La web app include una vista **Carica Foto** dedicata: aprendo dal telefono l'indirizzo IP locale mostrato a schermo (es. `http://192.168.1.xxx:8000/#/inbox`), è possibile scattare foto direttamente dalla fotocamera o selezionarle dalla galleria del telefono per caricarle direttamente nel catalogo del computer, senza cavi o app esterne.

### 5. Stima Intelligente dei Prezzi e Analisi di Mercato
Il sistema suggerisce un prezzo di vendita competitivo combinando dati storici di vendita e concorrenza live:
- **API Prezzi Suggeriti Vinted (Capi Venduti)**: interroga l'algoritmo ufficiale di Vinted basato sui prezzi effettivi degli articoli già venduti sulla piattaforma, incrociando **categoria**, **brand**, **condizioni d'uso** e **taglia**.
- **Fallback a Cascata**: se i dati storici per la combinazione esatta non sono sufficienti, l'agente allenta progressivamente i filtri (escludendo prima la taglia e poi il brand) per garantire comunque una forbice attendibile (minimo, massimo e valore mediano).
- **Stima di Mercato da Annunci Attivi**: per marchi di nicchia o categorie senza dati ufficiali, l'agente calcola la mediana e la fascia interquartile (25°–75° percentile) analizzando in tempo reale gli annunci simili concorrenti attualmente online.
- **Pannello di Confronto Concorrenza**: direttamente dalla scheda articolo, un click apre la panoramica degli annunci simili in vendita su Vinted (con foto, prezzi e condizioni) per calibrare il prezzo con precisione.

---

## Schermate dell'Applicazione

### Catalogo Prodotti e Caricamento da Smartphone
|              Catalogo Prodotti              |  Caricamento Rapido da Smartphone via Wi-Fi  |
| :-----------------------------------------: | :------------------------------------------: |
| ![Catalogo](./docs/screenshots/catalog.png) | ![Carica Foto](./docs/screenshots/inbox.png) |

### Schede Articolo Compilate dall'AI
|               Scheda Articolo: Felpa Vintage Nike                |                  Scheda Articolo: Jeans Levi's 501                  |
| :--------------------------------------------------------------: | :-----------------------------------------------------------------: |
| ![Editor Felpa Nike](./docs/screenshots/product_editor_nike.png) | ![Editor Jeans Levi's](./docs/screenshots/product_editor_levis.png) |

### Photo Studio Integrato
|               Incorniciatura 3:4 (Feed Vinted)               |             Strumento Ritaglio Avanzato             |
| :----------------------------------------------------------: | :-------------------------------------------------: |
| ![Incornicia per Vinted](./docs/screenshots/frame_modal.png) | ![Ritaglio Foto](./docs/screenshots/crop_modal.png) |

---

## Personalizzazione dei Prompt e dello Stile delle Descrizioni

Vinted Agent organizza i prompt dell'AI nella cartella [`prompts/`](prompts/), separando la logica di sistema dallo stile di scrittura:

- **`prompts/style/` (personalizzabile dall'utente)**:
  - Contiene il file [`description_style.txt`](prompts/style/description_style.txt) che istruisce l'AI su come comporre il titolo, il tono della voce e le sezioni della descrizione.
  - Puoi modificarlo liberamente per adattare gli annunci al tuo stile di vendita (es. boutique vintage, minimalista, streetwear o vendite a lotti).
  - Supporta profili di stile multipli: puoi creare ad esempio `prompts/style/minimal_style.txt` e selezionarlo specificando `STYLE_PROMPT=minimal_style.txt` nel file `.env`.
- **`prompts/system/` (istruzioni di sistema, core)**:
  - Definisce i vincoli strutturali dei campi Vinted, la mappatura delle categorie, la stima dei prezzi di mercato e la lettura del metro da sarta. Rimane separato per garantire stabilità e coerenza del catalogo.

---

## Requisiti e Setup

### Prerequisiti
- Python 3.10 o superiore
- Browser basato su Chromium (installato automaticamente via Playwright)

### Installazione su Windows

```powershell
python -m venv .venv
.venv\Scripts\activate
pip install -r requirements.txt
playwright install chromium
copy .env.example .env
python -m vinted_agent serve
```

### Installazione su Linux / macOS

```bash
python3 -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt
playwright install --with-deps chromium
cp .env.example .env
python3 -m vinted_agent serve
```

L'interfaccia web sarà accessibile dal browser su `http://localhost:8000`.

---

## Configurazione Backend AI

Il progetto è progettato per essere utilizzabile immediatamente a costo zero tramite gli strumenti da riga di comando già autenticati, ma supporta anche chiavi API dedicate:

1. **Antigravity CLI (predefinito — `AI_BACKEND=agy`)**:
   - Usa l'ambiente locale Google Antigravity (`agy`) con modelli Gemini Flash.
   - Non richiede chiavi API esterne poiché sfrutta la sessione locale attiva.

2. **Claude Code CLI (`AI_BACKEND=cli`, `ANTHROPIC_API_KEY=LOCAL`)**:
   - Usa il CLI locale di Claude (`claude -p`) con login già effettuato.
   - Non richiede credenziali API dedicate.

3. **Anthropic API SDK (`AI_BACKEND=api`)**:
   - Inserendo la propria chiave `ANTHROPIC_API_KEY=sk-ant-...` in `.env`, le richieste visive e di testo passano direttamente tramite l'SDK ufficiale con supporto al prompt caching.

---

## Comandi CLI

Oltre alla web app, sono disponibili comandi diretti da terminale:

```bash
# Avvio della web app
python -m vinted_agent serve

# Importa le foto presenti in inbox/ e avvia la generazione delle schede
python -m vinted_agent import

# Rigenera le schede per uno o più ID prodotto
python -m vinted_agent generate [ID...]

# Verifica la validità dei campi senza pubblicare
python -m vinted_agent upload --dry-run

# Pubblica i primi N prodotti contrassegnati come "Pronto"
python -m vinted_agent upload --max 3

# Verifica lo stato della sessione di accesso
python -m vinted_agent check
```

---

## Limiti del Progetto ed Errori Noti

### Limiti Architetturali
- **Esecuzione locale / self-hosted**: l'applicazione è concepita per essere eseguita in locale sul proprio computer o mini-server domestico (es. Raspberry Pi o mini PC) e non come servizio cloud multi-utente. L'accesso da smartphone avviene sulla rete Wi-Fi locale (LAN).
- **Sessione reale del proprio account**: l'autenticazione si basa sulla normale sessione di navigazione dell'utente (collegata via browser dedicato o cookie). Il caricatore applica intervalli naturali e regolari tra una pubblicazione e l'altra per garantire piena stabilità.
- **Focalizzazione su Vinted Italia / EUR**: la mappatura di categorie, taglie e prezzi di riferimento è ottimizzata per il mercato italiano ed europeo (`vinted.it`, valuta EUR).
- **Gestione inventario personale**: pensato specificamente per la vendita e lo smaltimento del proprio guardaroba (non include gestione multi-account simultanea o messaggistica e spedizioni post-vendita).
- **Interfaccia ancora poco rifinita**: la web app è pienamente funzionale ma l'esperienza d'uso non è ancora ottimizzata: alcuni flussi richiedono più click del necessario e la rifinitura visiva è un lavoro in corso.

### Errori Frequenti e Casistiche che Richiedono Intervento Manuale
Durante l'uso reale possono verificarsi alcune imprecisioni dell'agente AI che richiedono una rapida revisione manuale prima del click di pubblicazione:

1. **Brand o taglie non riconosciuti o lasciati vuoti**:
   Se l'etichetta del capo è sbiadita, parzialmente coperta, tagliata o il marchio è di nicchia/vintage (non presente tra i brand più popolari del catalogo Vinted), l'AI potrebbe non riuscire ad abbinare l'ID esatto. In questo caso il campo resta da selezionare manualmente tramite il menu di ricerca brand della web app.
2. **Misure da foto con metro da sarto imprecise**:
   L'agente prova a estrarre le dimensioni in centimetri leggendo il metro a nastro affiancato al capo (es. larghezza spalle, ascella-ascella, lunghezza gamba o vita). Tuttavia, a causa di pieghe del tessuto, riflessi di luce o prospettiva della fotocamera inclinata, **la lettura numerica del metro può sbagliare di qualche centimetro**: è sempre opportuno verificare a colpo d'occhio i valori proposti nelle note o nella descrizione.
3. **Capi molto simili nello stesso lotto (raggruppamento foto)**:
   Se fotografi in sequenza capi identici o molto affini (es. due t-shirt nere basic o due paia di jeans dello stesso lavaggio scuro), l'algoritmo di raggruppamento visivo potrebbe occasionalmente confondere o accorpare uno scatto nel capo adiacente. Dalla web app puoi correggere l'assegnazione in un attimo selezionando le foto e premendo *"Sposta foto"* verso il capo corretto.
4. **Rinnovo periodico della sessione di accesso**:
   Come per qualsiasi servizio online, la sessione di accesso può periodicamente scadere o richiedere una riconferma. In tal caso l'app segnala la necessità di riautenticarsi: basta ripetere il rapido processo di login guidato direttamente dalla scheda **Impostazioni** della web app (oppure avviando `python -m vinted_agent login`) per riprendere immediatamente il caricamento degli articoli.

---

## Come Contribuire

Contributi, segnalazioni di bug e suggerimenti sono benvenuti!

1. Consulta le linee guida nel file [CONTRIBUTING.md](CONTRIBUTING.md).
2. Per modifiche consistenti, apri preventivamente una Issue per discutere la proposta.
3. Assicurati che l'app superi i controlli prima di inviare una Pull Request.

---

## Crediti e Ringraziamenti

Progetti open source di riferimento:

- [**JakobAIOdev/vinted-product-uploader**](https://github.com/JakobAIOdev/vinted-product-uploader) — riferimento per endpoint, payload e validazione campi di Vinted.
- [**JakobAIOdev/vinted-dataset**](https://github.com/JakobAIOdev/vinted-dataset) — dataset di riferimento per brand e categorie.
- [**lexiforest/curl_cffi**](https://github.com/lexiforest/curl_cffi) — gestione del fingerprinting TLS/HTTP2.

---

## Disclaimer e Note Legali

- **Progetto indipendente**: questo software è un progetto open source indipendente e non è affiliato, sponsorizzato, autorizzato o supportato in alcun modo da Vinted UAB o dalle sue controllate.
- **Marchi registrati**: "Vinted" e i relativi marchi o loghi appartengono ai rispettivi proprietari e sono menzionati unicamente a fini descrittivi di interoperabilità.
- **Finalità d'uso**: lo strumento è distribuito esclusivamente a scopo didattico, di studio e per la gestione del proprio inventario personale. L'utente si assume la piena responsabilità per l'utilizzo dell'applicazione in conformità con i Termini di Servizio delle piattaforme terze.
- **Assenza di garanzia**: il software viene fornito "così com'è" (AS IS), senza garanzie di alcun tipo, esplicite o implicite.
