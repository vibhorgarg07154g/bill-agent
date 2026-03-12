"""
PDF text extraction and file I/O utilities.
"""

import logging
from pathlib import Path

logger = logging.getLogger(__name__)


def extract_text_from_pdf(pdf_path: str, max_chars: int = 8000) -> str:
    """
    Extract text from a PDF using pdfplumber.
    Joins all pages with newlines. Truncates to max_chars.
    Returns empty string on any error.
    """
    try:
        import pdfplumber

        with pdfplumber.open(pdf_path) as pdf:
            pages_text = []
            for page in pdf.pages:
                text = page.extract_text()
                if text:
                    pages_text.append(text)
            full_text = "\n".join(pages_text)

        if len(full_text) > max_chars:
            logger.debug(
                "PDF text truncated from %d to %d chars: %s",
                len(full_text),
                max_chars,
                pdf_path,
            )
            full_text = full_text[:max_chars]

        logger.debug("Extracted %d chars from %s", len(full_text), pdf_path)
        return full_text

    except Exception as e:
        logger.error("Failed to extract text from %s: %s", pdf_path, e)
        return ""


def save_pdf_bytes(data: bytes, output_path: str) -> str:
    """
    Write PDF bytes to output_path, creating parent directories as needed.
    Returns the output_path string.
    """
    path = Path(output_path)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(data)
    logger.debug("Saved %d bytes to %s", len(data), output_path)
    return output_path
