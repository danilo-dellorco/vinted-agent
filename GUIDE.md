# Guida all'Uso di Vinted Agent

Questa guida ti accompagna passo per passo in tutto il flusso reale: dal collegamento del tuo account Vinted, allo scatto e caricamento delle foto, fino alla revisione e pubblicazione del primo annuncio.

Per una panoramica delle funzionalità e per l'installazione, vedi il [README](README.md).

## Indice

1. [Collega il tuo account Vinted](#1-collega-il-tuo-account-vinted)
2. [Carica le foto](#2-carica-le-foto)
3. [Raggruppamento automatico degli articoli](#3-raggruppamento-automatico-degli-articoli)
4. [Correggi un raggruppamento sbagliato](#4-correggi-un-raggruppamento-sbagliato)
5. [Genera titolo e descrizione con l'AI](#5-genera-titolo-e-descrizione-con-lai)
6. [Rivedi la scheda prodotto](#6-rivedi-la-scheda-prodotto)
7. [Verifica e calibra il prezzo](#7-verifica-e-calibra-il-prezzo)
8. [Migliora la descrizione con una nota per l'AI](#8-migliora-la-descrizione-con-una-nota-per-lai)
9. [Pubblica l'annuncio](#9-pubblica-lannuncio)
10. [Gestisci la vetrina dopo la pubblicazione](#10-gestisci-la-vetrina-dopo-la-pubblicazione)
11. [Extra: personalizza lo stile delle descrizioni](#11-extra-personalizza-lo-stile-delle-descrizioni)

---

## 1. Collega il tuo account Vinted

Operazione da fare una sola volta, dalla scheda **Impostazioni**.

![Impostazioni: account Vinted](docs/guide/login1.png)

Premi **Apri browser per login**: si apre una finestra di Chrome dedicata (con un profilo separato, usata solo per questo) già su vinted.it.

![Chrome aperto su vinted.it](docs/guide/login2.png)

Accedi al tuo account Vinted in quella finestra (va bene anche il login con Google o Apple), poi **chiudi la finestra**: la verifica della connessione parte da sola (puoi ripeterla quando vuoi con **Verifica connessione**).

![Verifica in corso](docs/guide/login3.png)

Quando compare **"Login valido"** con il nome del tuo account, sei pronto: la sessione resta salvata nel profilo e non dovrai rifare il login a ogni avvio (solo quando Vinted la fa scadere).

![Login verificato](docs/guide/loginverificato.png)

---

## 2. Carica le foto

Dalla scheda **Carica Foto** puoi scattare o selezionare le foto direttamente dal PC, oppure aprire da smartphone l'indirizzo Wi-Fi mostrato a schermo per scattarle col telefono e vederle comparire subito sul computer.

![Carica Foto](docs/guide/caricafoto.png)

Due modalità di organizzazione:
- **Foto sciolte (consigliato per lotti)**: carichi tutte le foto di più capi insieme, e l'AI le separa in automatico per articolo nel passo successivo.
- **Singolo articolo**: usala quando tutte le foto caricate appartengono allo stesso capo.

Lasciando spuntato **"Importa subito dopo il caricamento"**, al termine dell'upload parte subito l'importazione nel catalogo locale di vinted-agent.

![Foto pronte per l'importazione](docs/guide/importafoto.png)

Nel caso in cui non sia stata attivata l'importazione automatica, è possibile importarle in seguito tramite il pulsante **Avvia importazione nel catalogo**.

---

## 3. Raggruppamento automatico degli articoli

Se hai caricato "foto sciolte", l'AI analizza tutti gli scatti e li raggruppa per articolo, creando una scheda prodotto per ciascuno (badge **Nuovo**, ancora senza titolo e con i "campi mancanti" da completare).

![Catalogo con articoli raggruppati automaticamente](docs/guide/gruppiauto.png)

Da qui puoi selezionare più schede insieme (checkbox in alto a sinistra sulle card) e usare la barra strumenti: **Ri-raggruppa con AI**, **Genera selezionati**, **Carica selezionati**, **Segna pubblicati**, **Elimina selezionati**.

---

## 4. Correggi un raggruppamento sbagliato

Con capi molto simili fotografati in sequenza (es. due jeans chiari) può capitare che l'AI accorpi per errore qualche scatto nell'articolo sbagliato. Si corregge in pochi click, senza dover ricaricare nulla.

Entra nella scheda del prodotto che contiene le foto di troppo: qui, ad esempio, le ultime due foto (jeans strappati) non appartengono in realtà a questo articolo.

![Foto di un prodotto, alcune non pertinenti](docs/guide/modificagruppo1.png)

Seleziona con la spunta le foto da spostare, poi scegli la destinazione dal menu a tendina (**"Nuovo prodotto"** per crearne uno a parte, oppure un prodotto esistente) e premi **Sposta**.

![Selezione foto da spostare](docs/guide/modificagruppo2.png)

Tornato al catalogo, trovi l'articolo separato come nuova scheda indipendente, pronta per essere completata come le altre.

![Nuova scheda creata dallo spostamento](docs/guide/modificagruppo3.png)

> Dallo stesso pannello foto hai anche gli strumenti **Adatta a Vinted (3:4)**, **Rendi 1:1**, **Ripristina originali** ed **Elimina** per le foto selezionate.

---

## 5. Genera titolo e descrizione con l'AI

Seleziona uno o più articoli nel catalogo (checkbox sulle card) e premi **Genera selezionati**.

![Selezione multipla per la generazione](docs/guide/generadescrizioni.png)

L'AI esamina le foto di ciascun articolo e compila titolo, descrizione, categoria, brand, taglia, colori e prezzo consigliato. Al termine, le card mostrano titolo e prezzo reali con lo stato **Bozza**.

![Schede compilate dopo la generazione](docs/guide/generatedescrizioni.png)

---

## 6. Rivedi la scheda prodotto

Apri una scheda per il controllo finale prima della pubblicazione. In alto trovi le foto (trascina per riordinare, la prima è la copertina), e un riquadro **"Da verificare"** con le osservazioni dell'AI su ciò che merita un controllo manuale (taglia non leggibile, composizione non visibile, categoria incerta, ecc.).

![Scheda prodotto: jeans](docs/guide/panoramica1.png)

Sulla destra trovi i **Dettagli Vinted**: categoria (con motore di ricerca testuale), brand, taglia (con "Carica taglie" per ottenere l'elenco ufficiale Vinted per quella categoria), condizioni, dimensione del pacco, colori (massimo 2) ed eventuale flag Unisex.

![Scheda prodotto: felpa](docs/guide/panoramica2.png)

Correggi manualmente solo ciò che il riquadro "Da verificare" segnala o che ti sembra impreciso: il resto è già compilato dall'AI.

---

## 7. Verifica e calibra il prezzo

Nel pannello **Prezzo** trovi il prezzo proposto dall'AI, il **prezzo suggerito da Vinted** (calcolato da Vinted stesso sugli articoli realmente venduti per categoria, brand, condizioni e taglia, con pulsanti **Usa** per applicarlo e **Aggiorna** per ricalcolarlo) e la forbice min–max di riferimento.

Per un confronto diretto con la concorrenza attiva, premi **Confronta su Vinted**: si apre una ricerca sugli annunci simili in vendita in questo momento, con mediana, fascia 25°–75° percentile e l'elenco degli annunci trovati (prezzo, brand, taglia), da cui puoi applicare direttamente la mediana con **Usa mediana**.

![Verifica e confronto prezzo](docs/guide/verificaprezzo.png)

---

## 8. Migliora la descrizione con una nota per l'AI

Se la descrizione generata manca di un'informazione che solo tu conosci (una misura precisa, un difetto, la taglia corretta), scrivila nel campo **"Note per l'AI"** e premi **Rigenera con AI**: la scheda viene ricompilata da capo tenendo conto di quell'informazione aggiuntiva.

![Note per l'AI e rigenerazione](docs/guide/miglioradescrizione.png)

> Attenzione: "Rigenera con AI" sovrascrive i campi con una nuova proposta — eventuali correzioni manuali già fatte vanno quindi ripetute o incluse nella nota.

---

## 9. Pubblica l'annuncio

Quando la scheda è pronta, dalla barra azioni in fondo alla pagina hai a disposizione:
- **Salva**: salva le modifiche senza pubblicare.
- **Salva e segna "Pronto"**: salva e marca l'articolo come pronto per la pubblicazione in serie (utile per pubblicare più articoli insieme da `vinted_agent upload` o dal catalogo).
- **Pubblica ora**: pubblica subito questo singolo annuncio su Vinted.
- **Segna come pubblicato** / **Segna come non pubblicato**: per articoli già pubblicati a mano su Vinted, senza doverli ricaricare.
- **Elimina**: rimuove la scheda dal catalogo locale (non tocca un eventuale annuncio già pubblicato).

---

## 10. Gestisci la vetrina dopo la pubblicazione

La scheda **Vetrina** sincronizza gli annunci realmente pubblicati sul tuo profilo Vinted, con le relative statistiche.

![Vetrina Vinted](docs/guide/vetrina.png)

Da qui puoi:
- vedere a colpo d'occhio quali annunci **non sono nel catalogo locale** (es. pubblicati a mano) e importarli con **Salva nel catalogo**;
- filtrare gli annunci con **poche visualizzazioni** o **tanti preferiti** per decidere cosa rilanciare;
- selezionare in blocco articoli e usare **Ripubblica** (elimina il vecchio annuncio e ne pubblica uno nuovo con foto e testi aggiornati) o **Elimina da Vinted**.

---

## 11. Extra: personalizza lo stile delle descrizioni

Dalla scheda **Impostazioni**, nel riquadro **"Stile Descrizioni AI"**, puoi scegliere uno stile rapido (Professionale, Simpatico, Entusiasta, Sintetico) oppure modificare liberamente il testo del prompt di stile che guida tono di voce, formula del titolo e struttura della descrizione.

![Personalizzazione dello stile delle descrizioni](docs/guide/cambiaprompt.png)

Le modifiche vengono salvate in `prompts/style/description_style.txt` e si applicano da subito alle generazioni successive. Per i dettagli su profili di stile multipli, vedi la sezione [Personalizzazione dei Prompt](README.md#personalizzazione-dei-prompt-e-dello-stile-delle-descrizioni) del README.
