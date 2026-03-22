# parse_ptr.py
# Parser tuned for House PTR text extraction where columns get concatenated:
#   P 01/16/202601/16/2026$500,001 - $1,000,000
# and assets span multiple lines like:
#   SP Alphabet Inc. - Class A Common
#   Stock (GOOGL) [ST]
#   P ...
#   F S: New
#   D: ...
#
# Produces transactions:
#   {
#     "type": "BUY"/"SELL"/"SELL (partial)"/"EXCHANGE"/"UNKNOWN",
#     "tx_date": "MM/DD/YYYY",
#     "notif_date": "MM/DD/YYYY",
#     "ticker_or_asset": "GOOGL" (fallback to asset text),
#     "asset": "Alphabet Inc. - Class A Common Stock (GOOGL) [ST]",
#     "amount_range": "$500,001 - $1,000,000",
#     "description": "D: ..." (optional)
#   }

import re
from typing import List, Dict

DATE_RE = re.compile(r"(0?[1-9]|1[0-2])[\/\-](0?[1-9]|[12]\d|3[01])[\/\-](\d{4})")
TICKER_RE = re.compile(r"\(([A-Z]{1,6})\)")
AMOUNT_RE = re.compile(r"\$\s*\d{1,3}(?:,\d{3})*(?:\s*-\s*\$\s*\d{1,3}(?:,\d{3})*)")

# Matches the transaction "type+dates+amount" even when concatenated
# Examples:
#   P 01/16/202601/16/2026$500,001 - $1,000,000
#   S (partial) 12/30/202512/30/2025$1,000,001 - $5,000,000
TX_LINE_RE = re.compile(
    r"^(?P<type>P|S|E)\s*(?P<qual>\(partial\))?\s*"
    r"(?P<tx_date>\d{1,2}[\/\-]\d{1,2}[\/\-]\d{4})\s*"
    r"(?P<notif_date>\d{1,2}[\/\-]\d{1,2}[\/\-]\d{4})"
    r"(?P<rest>.*)$",
    re.IGNORECASE,
)

FILED_DATE_PATTERNS = [
    re.compile(r"Date of Report\s*[:\-]\s*(?P<d>\d{1,2}[\/\-]\d{1,2}[\/\-]\d{4})", re.IGNORECASE),
    re.compile(r"Filing Date\s*[:\-]\s*(?P<d>\d{1,2}[\/\-]\d{1,2}[\/\-]\d{4})", re.IGNORECASE),
    re.compile(r"Report Date\s*[:\-]\s*(?P<d>\d{1,2}[\/\-]\d{1,2}[\/\-]\d{4})", re.IGNORECASE),
]

def extract_filed_date(text: str) -> str:
    if not text:
        return ""
    t = text.replace("\u00a0", " ")
    for pat in FILED_DATE_PATTERNS:
        m = pat.search(t)
        if m:
            return m.group("d").strip()
    return ""

def _norm(s: str) -> str:
    return re.sub(r"\s+", " ", s.replace("\u00a0", " ")).strip()

def _action_label(letter: str, partial: bool) -> str:
    letter = letter.upper()
    if letter == "P":
        return "BUY"
    if letter == "S":
        return "SELL (partial)" if partial else "SELL"
    if letter == "E":
        return "EXCHANGE"
    return "UNKNOWN"

def parse_transactions(text: str) -> List[Dict]:
    if not text:
        return []

    # Normalize lines
    raw_lines = text.replace("\x00", "").splitlines()
    lines = [_norm(x) for x in raw_lines if _norm(x)]

    txs: List[Dict] = []
    seen = set()

    # We accumulate "asset" lines until we hit a TX line.
    asset_buf: List[str] = []
    last_desc = ""

    i = 0
    while i < len(lines):
        line = lines[i]

        # Description lines often start with "D:"
        if line.startswith("D:") or line.startswith("D :"):
            last_desc = line
            i += 1
            continue

        # Ignore obvious headers
        if line in {"ID Owner Asset Transaction Type Date Notification Date Amount Cap. Gains > $200?"}:
            i += 1
            continue
        if line.startswith("Filing ID"):
            # resets context
            asset_buf = []
            last_desc = ""
            i += 1
            continue

        m = TX_LINE_RE.match(line)
        if m:
            letter = m.group("type").upper()
            partial = bool(m.group("qual"))
            tx_date = m.group("tx_date")
            notif_date = m.group("notif_date")
            rest = m.group("rest") or ""

            # amount might be on same line (rest) OR next line(s) (because of wrap)
            amount = ""
            am = AMOUNT_RE.search(rest)
            if am:
                amount = _norm(am.group(0))
            else:
                # look ahead 1–3 lines for amount
                for j in range(1, 4):
                    if i + j >= len(lines):
                        break
                    am2 = AMOUNT_RE.search(lines[i + j])
                    if am2:
                        amount = _norm(am2.group(0))
                        break

            asset_text = _norm(" ".join(asset_buf))
            ticker = ""
            tm = TICKER_RE.search(asset_text)
            if tm:
                ticker = tm.group(1)

            action = _action_label(letter, partial)

            # fallback identifier for telegram display
            ticker_or_asset = ticker if ticker else (asset_text[:60] + ("…" if len(asset_text) > 60 else ""))

            tx = {
                "type": action,
                "tx_date": tx_date,
                "notif_date": notif_date,
                "ticker_or_asset": ticker_or_asset,
                "asset": asset_text,
                "amount_range": amount or "?",
            }
            if last_desc:
                tx["description"] = last_desc

            key = (tx["type"], tx["tx_date"], tx["notif_date"], tx["ticker_or_asset"], tx["amount_range"])
            if key not in seen:
                seen.add(key)
                txs.append(tx)

            # After consuming a transaction line, reset asset buffer for the next one
            asset_buf = []
            last_desc = ""
            i += 1
            continue

        # Asset-ish lines:
        # examples include "SP Alphabet Inc. - Class A Common" and "Stock (GOOGL) [ST]"
        # we keep them until we hit a TX line.
        if not line.startswith("F S:") and not line.startswith("F S :"):
            asset_buf.append(line)

        i += 1

    return txs