# summarize.py
from __future__ import annotations

import os
import re
import requests
import anthropic

# Free, no-key-required dataset maintained by @unitedstates project
_LEGISLATORS_URL = "https://theunitedstates.io/congress-legislators/legislators-current.json"
_COMMITTEES_URL  = "https://theunitedstates.io/congress-legislators/committees-current.json"

_legislators_cache: list[dict] | None = None
_committees_cache: dict[str, str] | None = None  # thomas_id → committee name


def _load_legislators() -> list[dict]:
    global _legislators_cache
    if _legislators_cache is None:
        r = requests.get(_LEGISLATORS_URL, timeout=20)
        r.raise_for_status()
        _legislators_cache = r.json()
    return _legislators_cache


def _load_committees() -> dict[str, str]:
    """Returns {thomas_id: committee_name}."""
    global _committees_cache
    if _committees_cache is None:
        r = requests.get(_COMMITTEES_URL, timeout=20)
        r.raise_for_status()
        _committees_cache = {
            c["thomas_id"]: c["name"]
            for c in r.json()
            if "thomas_id" in c and "name" in c
        }
    return _committees_cache


def _normalize(name: str) -> str:
    """Lower-case, strip titles/punctuation for fuzzy matching."""
    name = name.lower()
    for prefix in ("rep.", "sen.", "mr.", "ms.", "mrs.", "dr."):
        name = name.replace(prefix, "")
    return re.sub(r"[^a-z ]", "", name).strip()


def get_member_info(full_name: str) -> dict:
    """
    Look up a House member by name using the unitedstates.io public dataset.
    Returns a dict with: party, state, seniority_years, committees.
    Returns empty dict on any failure so the summary still works without it.
    """
    try:
        legislators = _load_legislators()
        committees_map = _load_committees()

        # Normalize input: "Last, First" → "First Last"
        name = full_name.strip()
        if "," in name:
            parts = name.split(",", 1)
            name = f"{parts[1].strip()} {parts[0].strip()}"
        needle = _normalize(name)

        best: dict | None = None
        for leg in legislators:
            n = leg.get("name", {})
            official = _normalize(f"{n.get('first','')} {n.get('last','')}")
            # Also try "last first" order
            reverse  = _normalize(f"{n.get('last','')} {n.get('first','')}")
            if needle in official or needle in reverse or official in needle:
                # Prefer House members
                terms = leg.get("terms", [])
                if any(t.get("type") == "rep" for t in terms):
                    best = leg
                    break
                if best is None:
                    best = leg

        if not best:
            return {}

        terms = best.get("terms", [])
        house_terms = [t for t in terms if t.get("type") == "rep"]
        seniority_years = len(house_terms) * 2

        current_term = house_terms[-1] if house_terms else {}
        party_map = {"Democrat": "D", "Republican": "R", "Independent": "I"}
        party_full = current_term.get("party", best.get("party", ""))
        party = party_map.get(party_full, party_full)

        # Committee memberships stored under best["terms"][-1]["committee_assignments"]
        # or via separate committees-current.json keyed by thomas_id
        bio = best.get("bio", {})
        term_committees = current_term.get("committee_assignments", [])
        committee_names = [
            committees_map.get(c.get("committee", ""), c.get("committee", ""))
            for c in term_committees
            if c.get("committee")
        ]

        return {
            "party": party,
            "state": current_term.get("state", ""),
            "seniority_years": seniority_years,
            "committees": committee_names,
        }

    except Exception:
        return {}


def _format_filing_for_prompt(filing: dict) -> str:
    """Format a single filing dict into a text block for the prompt."""
    member = filing.get("member", "Unknown")
    filed_date = filing.get("filed_date", "Unknown")
    pdf_url = filing.get("pdf_url", "")
    txs = filing.get("transactions", [])
    info = filing.get("member_info", {})

    lines = [f"Member: {member}"]
    if info:
        if info.get("title"):
            lines.append(f"Title: {info['title']}")
        if info.get("party") or info.get("state"):
            lines.append(f"Party/State: {info.get('party','')} / {info.get('state','')}")
        if info.get("seniority_years"):
            lines.append(f"Approx. years in House: {info['seniority_years']}")
        if info.get("committees"):
            lines.append(f"Committees: {', '.join(info['committees'])}")

    lines.append(f"Filed: {filed_date}")
    lines.append(f"PDF: {pdf_url}")
    lines.append(f"Transactions ({len(txs)} total):")

    for t in txs:
        action = t.get("type", "?")
        asset = t.get("ticker_or_asset") or t.get("asset", "?")
        amount = t.get("amount_range") or t.get("amount", "?")
        tx_date = t.get("tx_date") or t.get("date", "?")
        lines.append(f"  {tx_date} | {action} | {asset} | {amount}")

    return "\n".join(lines)


def build_summary(filings: list[dict]) -> str:
    """
    Takes a list of filing dicts (each with transactions + member_info already attached),
    calls Claude, and returns a plain-text summary ready to send via Telegram.
    """
    api_key = os.getenv("ANTHROPIC_API_KEY", "")
    if not api_key:
        raise RuntimeError("ANTHROPIC_API_KEY not set")

    client = anthropic.Anthropic(api_key=api_key)

    filings_text = "\n\n---\n\n".join(
        _format_filing_for_prompt(f) for f in filings
    )

    prompt = f"""You are an analyst tracking U.S. House member stock disclosures (Periodic Transaction Reports).

Below are today's new filings. For each one I've included the member's committee memberships and seniority where available.

{filings_text}

Write a tight daily briefing (plain text, no markdown, Telegram-friendly) with these four sections:
1. HEADLINE: 1 sentence only
2. NOTABLE: top 2-3 trades max — senior members or Finance/Intel/Armed Services/Appropriations/Energy committees, $250K+
3. FLOWS: biggest single purchase and biggest single sale, one line each
4. PATTERNS: one line only, or "None" if nothing stands out

Keep it under 1800 characters total. Cut anything that isn't actionable."""

    message = client.messages.create(
        model="claude-sonnet-4-6",
        max_tokens=1024,
        messages=[{"role": "user", "content": prompt}],
    )

    return message.content[0].text
