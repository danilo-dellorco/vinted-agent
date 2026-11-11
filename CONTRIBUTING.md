# Guida al Contributing

Grazie per l'interesse nel contribuire a **Vinted Agent**! Per mantenere la codebase pulita, tracciabile e di alta qualità, invitiamo a seguire queste linee guida essenziali.

---

## 🌿 Convenzione sui Branch

Crea sempre un branch dedicato partendo da `master`, utilizzando il prefisso appropriato:

- `feature/<descrizione>`: nuove funzionalità (es. `feature/export-csv`, `feature/auto-tagging`)
- `fix/<descrizione>`: correzioni di bug (es. `fix/login-expiry`, `fix/mobile-overflow`)
- `docs/<descrizione>`: modifiche a documentazione o screenshot (es. `docs/update-readme`)
- `refactor/<descrizione>`: ottimizzazioni o ristrutturazione del codice senza cambi funzionali
- `chore/<descrizione>`: manutenzione dipendenze, tooling o file di configurazione

```bash
git checkout -b feature/nuova-funzionalita
```

---

## 📝 Convenzione sui Commit

Adottiamo lo standard **Conventional Commits** per mantenere la cronologia pulita e leggibile:

- `feat:` nuova funzionalità per l'utente finale
- `fix:` correzione di un difetto o bug
- `docs:` modifiche alla documentazione
- `style:` formattazione, layout CSS o modifiche estetiche
- `refactor:` refactoring che non modifica il comportamento dell'applicazione
- `chore:` aggiornamento dipendenze, script interni o configurazioni

*Esempi:*
```bash
git commit -m "feat(web): add responsive mobile drawer in inbox"
git commit -m "fix(uploader): handle expired session token error"
```

---

## 🛠️ Flusso di Lavoro Locale

1. **Configurazione ambiente**:
   ```bash
   python -m venv .venv
   .venv\Scripts\activate       # Windows (oppure `source .venv/bin/activate` su Linux/macOS)
   pip install -r requirements.txt
   ```
2. **Verifiche prima del commit**:
   - Assicurati che l'app web si avvii regolarmente: `python -m vinted_agent serve`
   - Verifica i comandi CLI: `python -m vinted_agent check`
   - **Privacy & Dati sensibili**: non includere mai file `.env`, cookie di sessione, credenziali o foto personali.

---

## 🚀 Pull Request

1. Esegui il push sul tuo fork:
   ```bash
   git push origin feature/nuova-funzionalita
   ```
2. Apri la Pull Request verso `master` specificando:
   - **Obiettivo**: motivazione del cambiamento.
   - **Modifiche principali**: sintesi tecnica puntata.
   - **Come testare**: passaggi per verificare la modifica in locale.

---

## 💡 Segnalazione Bug e Suggerimenti

- **Bug**: apri una Issue descrivendo i passaggi per riprodurre il problema, il sistema operativo e gli eventuali messaggi di errore del terminale (anonimizzati).
- **Nuove idee**: apri una Issue di discussione prima di sviluppare modifiche architetturali estese.
