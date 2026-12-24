"""Extract PDF text for MongoDB indexing. Each nonempty page becomes a source record with title, file name and page number so answers can cite its location; shared ingestion preprocessing may split it into chunks. Parsing runs in a child process because a hostile PDF can loop forever and a thread cannot be stopped."""

import json
import subprocess
import sys
from pathlib import Path
from typing import Dict, List

from pypdf import PdfReader

from app.config.settings import settings
from app.logger import logger

BACKEND_ROOT = Path(__file__).resolve().parents[2]
PARSE_TIMEOUT_SECONDS = 60


def load_documents_from_pdf(file_path: str) -> List[Dict[str, str]]:
    """Extract nonempty PDF pages in a child process, killed after PARSE_TIMEOUT_SECONDS. Raise ValueError when the PDF cannot be read."""
    try:
        result = subprocess.run(
            [sys.executable, "-m", "app.data_ingest.pdf_ingest", str(Path(file_path).resolve())],
            cwd=BACKEND_ROOT, capture_output=True, timeout=PARSE_TIMEOUT_SECONDS,
        )
    except subprocess.TimeoutExpired as exc:
        logger.warning("PDF parsing timed out.")
        raise ValueError("The PDF took too long to read.") from exc
    if result.returncode:
        logger.bind(reason=result.stderr.decode(errors="replace")[-500:]).warning("PDF parsing failed.")
        raise ValueError(f"The PDF is invalid or exceeds {settings.max_ingest_documents} pages.")
    documents = json.loads(result.stdout)
    logger.bind(document_count=len(documents)).info("PDF pages extracted.")
    return documents


def _extract_pages(file_path: str) -> List[Dict[str, str]]:
    """Return title, snippet, category, source, page_number, total_pages and file_name for each nonempty page."""
    pages = PdfReader(file_path).pages
    total_pages = len(pages)
    if total_pages > settings.max_ingest_documents:
        raise ValueError("Too many pages.")
    file_name = Path(file_path).stem
    documents: List[Dict[str, str]] = []
    for page_num, page in enumerate(pages, start=1):
        text = (page.extract_text() or "").strip()
        if not text:
            continue
        documents.append({
            "title": f"{file_name} - Page {page_num}",
            "snippet": text,  # Shared chunking preserves the end of every page.
            "category": "pdf-document",
            "source": f"pdf-ingest:{file_name}",
            "page_number": str(page_num),
            "total_pages": str(total_pages),
            "file_name": file_name,
        })
    return documents


if __name__ == "__main__":
    # ASCII JSON survives any stdout encoding; lone surrogates from broken fonts become "?".
    pages = _extract_pages(sys.argv[1])
    for page in pages:
        page["snippet"] = page["snippet"].encode("utf-8", "replace").decode("utf-8")
    print(json.dumps(pages))
