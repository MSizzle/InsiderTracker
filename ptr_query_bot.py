# ptr_query_bot.py
from __future__ import annotations

import os
import time
from pathlib import Path
from datetime import datetime
from typing import Any, Dict, List, Optional, Tuple

import requests
from dotenv import load_dotenv

from house_source import fetch_recent_ptrs, download_pdf
from extract_pdf import extract_text_with_ocr_fallback
from parse_ptr import parse_transactions, extract_filed_date

BASE_DIR = Path(__file__).resolve().parent
load_dotenv(BASE_DIR / ".env")

BOT_TOKEN = os.environ["TELEGRAM_BOT_TOKEN"]
ALLOWED_CHAT_ID = os.getenv("TELEGRAM_ALLOWED_CHAT_ID") or os.environ["TELEGRAM_CHAT_ID"]

DATA_DIR = Path(os.getenv("DATA_DIR", str(BASE_DIR / "data")))
DATA_DIR.mkdir(parents=True, exist_ok=True)

BOT_POLL_SECONDS = int(os.getenv("TELEGRAM_BOT_POLL_SECONDS", "2"))
MAX_LINES = int(os.getenv("MAX_LINES", "12"))


def tg_send(chat_id: str, text: str) -> None:
    url = f"https://api.telegram.org/bot{BOT_TOKEN}/sendMessage"
    r = requests.post(
        url,
        json={"chat_id": chat_id, "text": text, "disable_web_page_preview": True},
        timeout=30,
    )
    r.raise_for_status()


def tg_get_updates(offset: Optional[int]) -> List[Dict[str, Any]]:
    url = f"https://api.telegram.org/bot{BOT_TOKEN}/getUpdates"
    payload: Dict[str, Any] = {"timeout": 25}
    if offset is not None:
        payload["offset"] = offset
    r = requests.get(url, params=payload, timeout=35)
    r.raise_for_status()
    return r.json().get("result", [])


def _format_tx(t: Dict[str, Any]) -> str:
    action = (t.get("type") or "UNKNOWN").strip() or "UNKNOWN"
    traded = (t.get("tx_date") or "").strip()
    notified = (t.get("notif_date") or "").strip()
    ticker_or_asset = (t.get("ticker_or_asset") or t.get("asset") or "Unknown").strip()
    amount = (t.get("amount_range") or t.get("amount") or "?").strip()

    base = f"{traded or 'Unknown'} (notif {notified or 'Unknown'}) | {action} | {ticker_or_asset} | {amount}"

    desc = (t.get("description") or "").strip()
    if desc:
        if len(desc) > 160:
            desc = desc[:157] + "..."
        return f"{base}\n{desc}"
    return base


def _best_match_latest_filing(name_query: str) -> Tuple[Optional[Dict[str, Any]], List[Dict[str, Any]]]:
    """
    Returns (best_match_filing, all_filings_considered).
    We search the current year first, then previous year if nothing found.
    """
    q = name_query.strip()
    if not q:
        return None, []

    years = [str(datetime.now().year), str(datetime.now().year - 1)]
    all_filings: List[Dict[str, Any]] = []

    for y in years:
        # If your fetch_recent_ptrs supports query filtering, this will narrow results.
        # If it doesn't, it will just return a big list and we filter locally below.
        filings = fetch_recent_ptrs(q, y)  # type: ignore[arg-type]
        if not filings:
            filings = fetch_recent_ptrs("", y)
        all_filings.extend(filings)

        # Local filter by member name
        matches = []
        q_lower = q.lower()
        for f in filings:
            member = (f.get("member") or "").lower()
            if q_lower in member:
                matches.append(f)

        if matches:
            # Prefer the most recent by filed_date if present; otherwise just take first
            def sort_key(f: Dict[str, Any]) -> str:
                return (f.get("filed_date") or "")  # YYYY-MM-DD-ish if present

            matches_sorted = sorted(matches, key=sort_key, reverse=True)
            return matches_sorted[0], all_filings

    return None, all_filings


def handle_query(chat_id: str, name_query: str) -> None:
    filing, _ = _best_match_latest_filing(name_query)

    if not filing:
        tg_send(chat_id, f"No PTR filings found matching: {name_query}")
        return

    filing_id = str(filing.get("id", "")).strip()
    pdf_url = (filing.get("pdf_url") or "").strip()
    member = filing.get("member") or "Unknown"

    if not pdf_url or not filing_id:
        tg_send(chat_id, f"Found a match for {member}, but it’s missing a PDF link/id.")
        return

    # Download + parse on demand
    pdf_path = download_pdf(pdf_url, str(DATA_DIR), filing_id)
    full_text = extract_text_with_ocr_fallback(pdf_path)

    filed_date = extract_filed_date(full_text) or (filing.get("filed_date") or "")
    txs = parse_transactions(full_text)

    header = f"Most recent House PTR match: {member} (filed {filed_date or 'Unknown'})"
    lines = [_format_tx(t) for t in txs[:MAX_LINES]]
    body = "\n".join(lines) if lines else "(No transactions parsed — likely formatting/OCR issue.)"

    msg = f"{header}\n{pdf_url}\n\n{body}"
    tg_send(chat_id, msg)


def normalize_text(msg: str) -> str:
    msg = (msg or "").strip()
    if msg.startswith("/ptr"):
        return msg[4:].strip()
    if msg.startswith("/start"):
        return ""
    return msg


def main() -> None:
    tg_send(ALLOWED_CHAT_ID, "PTR query bot is live. Send a name (e.g., 'Pelosi') or /ptr Pelosi")

    offset: Optional[int] = None
    while True:
        try:
            updates = tg_get_updates(offset)
            for u in updates:
                offset = int(u["update_id"]) + 1

                m = u.get("message") or {}
                chat = m.get("chat") or {}
                chat_id = str(chat.get("id") or "")

                if not chat_id or chat_id != str(ALLOWED_CHAT_ID):
                    continue

                text = normalize_text(m.get("text") or "")
                if not text:
                    tg_send(chat_id, "Send a last name or full name. Example: /ptr Pelosi")
                    continue

                handle_query(chat_id, text)

        except (requests.exceptions.ConnectionError, requests.exceptions.Timeout) as e:
            # Transient network error — log locally, don’t spam Telegram
            print(f"[{datetime.now().isoformat()}] Connection error (will retry): {e}")
        except Exception as e:
            # Don’t crash-loop
            print(f"[{datetime.now().isoformat()}] Error: {type(e).__name__}: {e}")
            try:
                tg_send(ALLOWED_CHAT_ID, f"[PTR query bot error] {type(e).__name__}: {e}")
            except Exception:
                pass

        time.sleep(BOT_POLL_SECONDS)


if __name__ == "__main__":
    main()