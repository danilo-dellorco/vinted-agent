"""CLI: python -m vinted_agent <comando>

  serve                 avvia la web app (default http://127.0.0.1:8000)
  import [--no-generate] importa inbox/ (sottocartelle = un articolo; foto sciolte = raggruppate
                         automaticamente per articolo) e genera le schede
  generate [ID ...]     (ri)genera le schede; senza ID: tutti i prodotti in stato "new"/"error"
  upload [ID ...]       pubblica su Vinted; senza ID: tutti i prodotti "ready"
         [--dry-run] [--max N]
  check                 verifica che i token Vinted siano validi
"""

from __future__ import annotations

import argparse
import logging
import sys
import time
from concurrent.futures import ThreadPoolExecutor, as_completed

from .config import settings


def cmd_serve(args: argparse.Namespace) -> None:
    import uvicorn
    from .config import get_local_ip

    host = getattr(args, "host", None) or settings.host
    port = getattr(args, "port", None) or settings.port
    local_ip = get_local_ip()

    print("Web app avviata:")
    print(f"  Locale:           http://localhost:{port}")
    if host == "0.0.0.0":
        print(f"  Smartphone / LAN: http://{local_ip}:{port}")
    else:
        print(f"  Host:             http://{host}:{port}")
    uvicorn.run("vinted_agent.web.app:app", host=host, port=port, log_level="info")


def _generate(ids: list[str]) -> int:
    from .generator import ListingGenerator

    generator = ListingGenerator()
    failures = 0
    with ThreadPoolExecutor(max_workers=max(1, settings.generation_workers)) as pool:
        futures = {pool.submit(generator.generate, pid): pid for pid in ids}
        for future in as_completed(futures):
            pid = futures[future]
            try:
                product = future.result()
                print(f"  ✓ {pid}: {product.title} — {product.price} {product.currency}")
                for note in product.ai_notes:
                    print(f"      ! {note}")
            except Exception as exc:
                failures += 1
                print(f"  ✗ {pid}: {exc}")
    return failures


def cmd_import(args: argparse.Namespace) -> int:
    from .store import store

    created = store.import_inbox()
    print(f"Importati {len(created)} prodotti da {settings.inbox_dir}")
    generate = args.generate or (settings.auto_generate and not args.no_generate)
    if created and not generate:
        print("Generazione rimandata: controlla i raggruppamenti, poi esegui `python -m vinted_agent generate`.")
    if created and generate:
        return 1 if _generate([p.id for p in created]) else 0
    return 0


def cmd_generate(args: argparse.Namespace) -> int:
    from .store import store

    ids = args.ids or [p.id for p in store.list() if p.status in ("new", "error") and not p.title]
    if not ids:
        print("Nessun prodotto da generare.")
        return 0
    print(f"Generazione di {len(ids)} prodotti…")
    return 1 if _generate(ids) else 0


def cmd_upload(args: argparse.Namespace) -> int:
    from .store import store
    from .vinted.session import VintedSession, delay_with_jitter
    from .vinted.uploader import Uploader, append_result

    products = [store.get(pid) for pid in args.ids] if args.ids else [p for p in store.list() if p.status == "ready"]
    if args.max:
        products = products[: args.max]
    if not products:
        print("Nessun prodotto da caricare (segna i prodotti come 'Pronto' dalla web app).")
        return 0

    from .checks import upload_blockers

    blockers = {p.id: upload_blockers(p) for p in products}
    invalid = {pid: errs for pid, errs in blockers.items() if errs}
    for pid, errors in invalid.items():
        print(f"  ✗ {pid}: {'; '.join(errors)}")
    products = [p for p in products if p.id not in invalid]

    if args.dry_run:
        for i, p in enumerate(products, 1):
            print(f"[dry-run] #{i} {p.title!r} foto={len(p.photos)} prezzo={p.price} {p.currency} "
                  f"catalog={p.catalog_id} brand={p.brand_id} size={p.size_id}")
        return 1 if invalid else 0

    if settings.upload_mode == "browser":
        from .vinted.browser import BrowserUploader

        uploader = BrowserUploader()
    else:
        uploader = Uploader(VintedSession())
    failures = len(invalid)
    for index, product in enumerate(products, 1):
        print(f"[batch] {index}/{len(products)}: {product.title}")
        product.status = "uploading"
        store.save(product)
        try:
            result = uploader.upload(product, store.photo_files(product))
            product.status, product.vinted_item_id, product.vinted_url, product.last_error = "uploaded", result.id, result.url, ""
            append_result(settings.results_file, product, result)
            print(f"  ✓ pubblicato id={result.id} {result.url}")
        except Exception as exc:
            failures += 1
            product.status, product.last_error = "error", f"Upload fallito: {exc}"
            append_result(settings.results_file, product, None, str(exc))
            print(f"  ✗ {exc}")
        store.save(product)
        if index < len(products):
            wait = delay_with_jitter(settings.delay, settings.delay_jitter)
            print(f"[delay] attendo {wait:.0f}s")
            time.sleep(wait)
    return 1 if failures else 0


def cmd_login(_: argparse.Namespace) -> int:
    from .vinted.browser import get_browser

    browser = get_browser()
    browser.call(lambda b: b.open_login())
    print("Accedi a Vinted nella finestra di Chrome, poi chiudila: la verifica parte da sola…")
    while browser.login_window_open():
        time.sleep(1)
    result = browser.call(lambda b: b.login_check())
    print(result["message"])
    return 0 if result["ok"] else 1


def cmd_check(_: argparse.Namespace) -> int:
    if settings.upload_mode == "browser":
        from .vinted.browser import get_browser

        result = get_browser().call(lambda b: b.status())
        print(result["message"])
        return 0 if result["ok"] else 1
    from .vinted.session import VintedSession

    result = VintedSession().check_login()
    print(result)
    return 0 if result["ok"] else 1


def main(argv: list[str] | None = None) -> int:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(name)s %(message)s", datefmt="%H:%M:%S")
    settings.ensure_dirs()

    parser = argparse.ArgumentParser(prog="vinted_agent", description="Generazione e upload automatico di annunci Vinted")
    sub = parser.add_subparsers(dest="command", required=True)
    p = sub.add_parser("serve", help="avvia la web app")
    p.add_argument("--host", default=None, help="host su cui ascoltare (default: 0.0.0.0 o da .env)")
    p.add_argument("--port", type=int, default=None, help="porta su cui ascoltare (default: 8000)")
    p.set_defaults(func=cmd_serve)
    p = sub.add_parser("import", help="importa le foto da inbox/ e genera le schede")
    p.add_argument("--no-generate", action="store_true", help="solo raggruppamento (default se AUTO_GENERATE=false)")
    p.add_argument("--generate", action="store_true", help="genera subito le descrizioni anche se AUTO_GENERATE=false")
    p.set_defaults(func=cmd_import)
    p = sub.add_parser("generate", help="(ri)genera le schede con l'AI")
    p.add_argument("ids", nargs="*")
    p.set_defaults(func=cmd_generate)
    p = sub.add_parser("upload", help="pubblica su Vinted i prodotti pronti")
    p.add_argument("ids", nargs="*")
    p.add_argument("--dry-run", action="store_true")
    p.add_argument("--max", type=int, default=0)
    p.set_defaults(func=cmd_upload)
    sub.add_parser("login", help="apre Chrome per il login a Vinted (modalità browser)").set_defaults(func=cmd_login)
    sub.add_parser("check", help="verifica il login Vinted").set_defaults(func=cmd_check)

    args = parser.parse_args(argv)
    return args.func(args) or 0


if __name__ == "__main__":
    sys.exit(main())
