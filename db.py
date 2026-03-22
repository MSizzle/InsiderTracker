import sqlite3
from pathlib import Path

def init_db(db_path: str):
    Path(db_path).parent.mkdir(parents=True, exist_ok=True)
    with sqlite3.connect(db_path) as con:
        con.execute("""
        CREATE TABLE IF NOT EXISTS filings (
          id TEXT PRIMARY KEY,
          member TEXT,
          filed_date TEXT,
          pdf_url TEXT,
          pdf_path TEXT,
          created_at DATETIME DEFAULT CURRENT_TIMESTAMP
        )
        """)
        con.execute("""
        CREATE TABLE IF NOT EXISTS transactions (
          id INTEGER PRIMARY KEY AUTOINCREMENT,
          filing_id TEXT,
          date TEXT,
          type TEXT,
          ticker_or_asset TEXT,
          amount_range TEXT,
          raw_line TEXT,
          FOREIGN KEY(filing_id) REFERENCES filings(id)
        )
        """)

def seen_filing(db_path: str, filing_id: str) -> bool:
    with sqlite3.connect(db_path) as con:
        cur = con.execute("SELECT 1 FROM filings WHERE id=? LIMIT 1", (filing_id,))
        return cur.fetchone() is not None

def mark_filing(db_path: str, f: dict, pdf_path: str):
    with sqlite3.connect(db_path) as con:
        con.execute(
            "INSERT OR REPLACE INTO filings(id, member, filed_date, pdf_url, pdf_path) VALUES (?,?,?,?,?)",
            (f["id"], f["member"], f["filed_date"], f["pdf_url"], pdf_path)
        )

def insert_transactions(db_path: str, filing_id: str, txs: list[dict]):
    with sqlite3.connect(db_path) as con:
        for t in txs:
            con.execute(
                """INSERT INTO transactions(filing_id, date, type, ticker_or_asset, amount_range, raw_line)
                   VALUES (?,?,?,?,?,?)""",
                (filing_id, t.get("date",""), t.get("type",""), t.get("ticker_or_asset",""),
                 t.get("amount_range",""), t.get("raw_line",""))
            )