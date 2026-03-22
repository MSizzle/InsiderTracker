# ptr_watcher.py
from __future__ import annotations

import os
import time
from pathlib import Path
from datetime import datetime
from typing import Any, Dict, List

import requests
from dotenv import load_dotenv

from house_source import fetch_recent_ptrs, download_pdf
from extract_pdf import extract_text_with_ocr_fallback
from parse_ptr import parse_transactions, extract_filed_date
from db import init_db, seen_filing, mark_filing, insert_transactions
from summarize import get_member_info, build_summary


# --- Env loading (robust: always loads the .env next to this file) ---
BASE_DIR = Path(__file__).resolve().parent
load_dotenv(BASE_DIR / ".env")


def _require_env(name: str) -> str:
    val = os.getenv(name)
    if not val:
        raise RuntimeError(f"Missing required environment variable: {name}")
    return val


def _wait_for_network(retries: int = 18, delay: int = 10) -> None:
    """Retry until DNS resolves — handles launchd firing before Wi-Fi is up."""
    import socket
    for _ in range(retries):
        try:
            socket.getaddrinfo("disclosures-clerk.house.gov", 443)
            # Brief pause so the network fully stabilises before we make requests
            time.sleep(3)
            return
        except OSError:
            time.sleep(delay)
    raise RuntimeError("Network unavailable after retries")


_wait_for_network()

BOT_TOKEN = _require_env("TELEGRAM_BOT_TOKEN")
CHAT_ID = _require_env("TELEGRAM_CHAT_ID")

DATA_DIR = Path(os.getenv("DATA_DIR", str(BASE_DIR / "data")))
DB_PATH = Path(os.getenv("DB_PATH", str(DATA_DIR / "ptr.sqlite3")))
POLL_SECONDS = int(os.getenv("POLL_SECONDS", "1800"))
MAX_LINES = int(os.getenv("MAX_LINES", "12"))

DATA_DIR.mkdir(parents=True, exist_ok=True)


def tg_send(text: str) -> None:
    url = f"https://api.telegram.org/bot{BOT_TOKEN}/sendMessage"
    r = requests.post(
        url,
        json={"chat_id": CHAT_ID, "text": text, "disable_web_page_preview": True},
        timeout=30,
    )
    r.raise_for_status()



def run_once() -> None:
    print("Checking for new PTR filings...")

    current_year = str(datetime.now().year)

    # Retry the fetch a few times in case DNS is still settling or server is slow
    for attempt in range(3):
        try:
            filings: List[Dict[str, Any]] = fetch_recent_ptrs("", current_year)
            break
        except (requests.exceptions.ConnectionError, requests.exceptions.ReadTimeout):
            if attempt == 2:
                raise
            print(f"Connection/timeout error on attempt {attempt + 1}, retrying in 30s...")
            time.sleep(30)

    new_filings: List[Dict[str, Any]] = []

    for f in filings:
        filing_id = str(f.get("id", "")).strip()
        if not filing_id:
            continue

        if seen_filing(str(DB_PATH), filing_id):
            continue

        pdf_url = (f.get("pdf_url") or "").strip()
        if not pdf_url:
            continue

        for attempt in range(3):
            try:
                pdf_path = download_pdf(pdf_url, str(DATA_DIR), filing_id)
                break
            except (requests.exceptions.ConnectionError, requests.exceptions.ReadTimeout):
                if attempt == 2:
                    raise
                print(f"Connection/timeout error downloading PDF (attempt {attempt + 1}), retrying in 30s...")
                time.sleep(30)
        full_text = extract_text_with_ocr_fallback(pdf_path)

        # Prefer filed date extracted from PDF text if present
        filed_date = extract_filed_date(full_text) or (f.get("filed_date") or "")
        if filed_date:
            f["filed_date"] = filed_date

        txs = parse_transactions(full_text)

        # Persist
        mark_filing(str(DB_PATH), f, pdf_path)
        insert_transactions(str(DB_PATH), filing_id, txs)

        # Fetch member context for Claude
        member_name = (f.get("member") or "").strip()
        member_info = get_member_info(member_name)

        new_filings.append({
            "member": member_name,
            "filed_date": (f.get("filed_date") or "Unknown").strip(),
            "pdf_url": pdf_url,
            "transactions": txs,
            "member_info": member_info,
        })

    if not new_filings:
        print("No new filings today.")
        return

    print(f"Found {len(new_filings)} new filing(s). Generating Claude summary...")
    summary = build_summary(new_filings)
    tg_send(summary)


def main() -> None:
    init_db(str(DB_PATH))

    while True:
        try:
            run_once()
        except Exception as e:
            # Don’t crash-loop if Telegram is down
            try:
                tg_send(f"[PTR bot error] {type(e).__name__}: {e}")
            except Exception:
                pass
        time.sleep(POLL_SECONDS)


if __name__ == "__main__":
    init_db(str(DB_PATH))
    try:
        run_once()
    except Exception as e:
        try:
            tg_send(f"[PTR bot error] {type(e).__name__}: {e}")
        except Exception:
            pass
        raise