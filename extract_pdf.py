import os, subprocess, tempfile
from pypdf import PdfReader

def extract_text_pypdf(path: str) -> str:
    reader = PdfReader(path)
    chunks = []
    for page in reader.pages:
        chunks.append(page.extract_text() or "")
    return "\n".join(chunks)

def ocr_to_searchable_pdf(in_path: str) -> str:
    out_path = in_path.replace(".pdf", ".ocr.pdf")
    if os.path.exists(out_path):
        return out_path
    # ocrmypdf will skip pages that already have text unless forced
    subprocess.run(["ocrmypdf", "--skip-text", "--deskew", in_path, out_path], check=True)
    return out_path

def extract_text_with_ocr_fallback(pdf_path: str) -> str:
    text = extract_text_pypdf(pdf_path)
    # Heuristic: if very little text, OCR
    if len(text.strip()) < 500:
        ocr_pdf = ocr_to_searchable_pdf(pdf_path)
        text = extract_text_pypdf(ocr_pdf)
    return text