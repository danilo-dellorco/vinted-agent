# Gestione dei Prompt in Vinted Agent

Vinted Agent organizza i prompt dell'intelligenza artificiale in due cartelle distinte:

```text
prompts/
├── system/                    # Prompt di sistema e logica core (NON MODIFICARE)
│   ├── catalog_base.txt       # Regole generali di catalogazione, campi Vinted e prezzi di mercato
│   ├── category.txt           # Classificazione della categoria ufficiale
│   ├── attribute.txt          # Scelta degli attributi e campi del form
│   ├── measure.txt            # Lettura delle misure dal metro da sarta
│   ├── photo_roles.txt        # Identificazione di etichette e cartellini
│   ├── label_reading.txt      # Lettura etichette ad alta risoluzione
│   └── grouping.txt           # Raggruppamento automatico degli scatti per capo
│
└── style/                     # Prompt di stile e tono (PERSONALIZZABILE)
    ├── description_style.txt  # File attivo letto dall'AI (default: Professionale)
    ├── professionale.txt      # Stile curato, oggettivo, trasparente sui difetti
    ├── simpatico.txt          # Stile caloroso, amichevole ed empatico per Vinted
    ├── entusiasta.txt         # Stile vivace, energico e orientato al look
    └── sintetico.txt          # Stile minimale, telegrafico ed essenziale
```

---

## 🎨 Selettore Stili Rapido & Personalizzazione

Dalla sezione **Impostazioni** della web app (`#/settings`) trovi un selettore rapido con 4 preset pronti all'uso:

1. **💼 Professionale (Predefinito)**:
   - Tono sobrio, oggettivo e trasparente. Elenca fatti: materiali autentici, Made in Italy, vestibilità e condizioni reali senza fuffa.
2. **😊 Simpatico**:
   - Tono amichevole e caloroso, ideale per la community di Vinted. Invita alla creazione di set ed evidenzia la cura nei pacchetti con qualche emoji discreta.
3. **🔥 Entusiasta**:
   - Tono vivace e dinamico orientato a valorizzare lo stile e l'outfit (vintage statement, streetwear, festival, serate).
4. **⚡ Sintetico**:
   - Minimale, fluido e in un unico blocco di testo compatto: niente sezioni separate o elenchi puntati, ma tutti i dati tecnici (brand, modello, taglia, materiali da etichetta, condizioni e spedizione) concentrati in un solo paragrafo denso e immediato.

Puoi selezionare uno stile con un click, modificarlo direttamente nell'editor web e salvarlo con effetto immediato sulle successive generazioni.

---

## ⚙️ Prompt di Sistema (`prompts/system/`)

I file all'interno di `prompts/system/` definiscono le istruzioni tecniche, i vincoli dei campi JSON per Vinted Italia, gli standard delle taglie e la logica di calcolo dei prezzi realistici di mercato.  
Si consiglia di **non modificarli**, a meno che tu non stia sviluppando estensioni al core del progetto.
