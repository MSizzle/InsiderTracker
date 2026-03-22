# house_source.py
from __future__ import annotations

import os
import re
from typing import List, Dict
from urllib.parse import urljoin

import requests
from bs4 import BeautifulSoup

BASE = "https://disclosures-clerk.house.gov"
VIEWSEARCH_URL = f"{BASE}/FinancialDisclosure/ViewSearch"
VIEWRESULT_URL = f"{BASE}/FinancialDisclosure/ViewMemberSearchResult"

UA = "ptr-watcher/1.0 (personal use)"


def _get_token_from_html(html: str) -> str:
    soup = BeautifulSoup(html, "html.parser")
    el = soup.select_one("input[name='__RequestVerificationToken']")
    if not el or not el.get("value"):
        raise RuntimeError("Could not find __RequestVerificationToken on ViewSearch page.")
    return el["value"]


def _parse_ptr_rows(html: str) -> List[Dict]:
    """
    Parses the returned HTML fragment/page and extracts PTR rows.
    Returns list of dicts:
      { id, member, filing_year, filing, pdf_url, filed_date }
    Note: filed_date isn't in the table; leave blank and extract later from PDF.
    """
    soup = BeautifulSoup(html, "html.parser")
    out: List[Dict] = []

    for row in soup.select("tbody tr"):
        tds = row.select("td")
        if len(tds) < 4:
            continue

        name_td, office_td, year_td, filing_td = tds[:4]
        filing_text = filing_td.get_text(" ", strip=True)

        # Only PTR filings
        if "PTR" not in filing_text:
            continue

        a = name_td.select_one("a[href]")
        if not a:
            continue

        href = a["href"].strip()
        pdf_url = urljoin(BASE + "/", href)

        # Only the actual PTR PDFs
        if "/public_disc/ptr-pdfs/" not in pdf_url:
            continue

        member = a.get_text(" ", strip=True)
        filing_year = year_td.get_text(strip=True)

        m = re.search(r"/ptr-pdfs/\d{4}/(\d+)\.pdf", pdf_url)
        filing_id = m.group(1) if m else pdf_url

        out.append(
            {
                "id": str(filing_id),
                "member": member,
                "filing_year": str(filing_year),
                "filing": filing_text,
                "pdf_url": pdf_url,
                "filed_date": "",
            }
        )

    return out


def fetch_recent_ptrs(last_name: str, filing_year: str = "", limit: int = 50) -> List[Dict]:
    """
    Matches the website behavior:
      1) GET ViewSearch to obtain token + cookies
      2) POST ViewSearch to set criteria in server-side session
      3) POST ViewMemberSearchResult to fetch the results table (HTML)
      4) Parse + filter client-side (robust even if server ignores fields)
    """
    session = requests.Session()

    # Step 1: GET the search page (gets token + cookies)
    r0 = session.get(VIEWSEARCH_URL, headers={"User-Agent": UA}, timeout=30)
    r0.raise_for_status()
    token = _get_token_from_html(r0.text)

    base_headers = {
        "User-Agent": UA,
        "Origin": BASE,
        "Referer": VIEWSEARCH_URL,
    }

    # Step 2: POST ViewSearch (sets query server-side; field names may be ignored by server)
    # Even if ignored, we still filter client-side after parsing.
    search_form = {
        "__RequestVerificationToken": token,
        "LastName": last_name,
        "FilingYear": str(filing_year) if filing_year else "",
        "Office": "",
        "State": "",
        "District": "",
    }

    r1 = session.post(VIEWSEARCH_URL, headers=base_headers, data=search_form, timeout=30)
    r1.raise_for_status()

    # Sometimes results are embedded in r1 already
    rows = _parse_ptr_rows(r1.text)
    if not rows:
        # Step 3: AJAX results fetch (what you saw in Network)
        xhr_headers = dict(base_headers)
        xhr_headers["X-Requested-With"] = "XMLHttpRequest"

        r2 = session.post(
            VIEWRESULT_URL,
            headers=xhr_headers,
            data={"__RequestVerificationToken": token},
            timeout=30,
        )
        r2.raise_for_status()
        rows = _parse_ptr_rows(r2.text)

    # Step 4: Filter client-side (this guarantees Pelosi/2026 works even if server ignores)
    if last_name:
        ln = last_name.lower()
        rows = [r for r in rows if ln in r["member"].lower()]

    if filing_year:
        fy = str(filing_year)
        rows = [r for r in rows if r.get("filing_year") == fy]

    # Sort newest first by numeric id (PTR ids increase over time)
    def _id_key(d: Dict) -> int:
        try:
            return int(d["id"])
        except Exception:
            return 0

    rows.sort(key=_id_key, reverse=True)

    return rows[:limit]


def download_pdf(pdf_url: str, out_dir: str, filing_id: str) -> str:
    os.makedirs(out_dir, exist_ok=True)
    path = os.path.join(out_dir, f"{filing_id}.pdf")

    r = requests.get(pdf_url, headers={"User-Agent": UA}, timeout=60)
    r.raise_for_status()

    if not r.content.startswith(b"%PDF"):
        raise RuntimeError(f"Not a PDF: starts with {r.content[:12]!r}")

    with open(path, "wb") as f:
        f.write(r.content)

    return path