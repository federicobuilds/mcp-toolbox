"""LaTeX-to-PDF compilation logic."""

import asyncio
import os
import shutil
import tempfile
import time
from typing import Optional


def _inject_metadata(pdf_bytes: bytes, metadata: dict) -> bytes:
    """Inject PDF metadata (Title, Author, Subject) using pypdf."""
    try:
        from pypdf import PdfReader, PdfWriter
        import io
        reader = PdfReader(io.BytesIO(pdf_bytes))
        writer = PdfWriter()
        writer.append_pages_from_reader(reader)
        writer.add_metadata({
            "/Title": metadata.get("title", ""),
            "/Author": metadata.get("author", ""),
            "/Subject": metadata.get("subject", ""),
        })
        output = io.BytesIO()
        writer.write(output)
        return output.getvalue()
    except ImportError:
        return pdf_bytes
    except Exception:
        return pdf_bytes


async def compile_latex(
    tex_source: str,
    engine: str = "pdflatex",
    metadata: dict | None = None,
) -> dict:
    """Compile LaTeX source to PDF.

    Args:
        tex_source: Complete LaTeX document source.
        engine: 'pdflatex' or 'xelatex'.
        metadata: Optional dict with 'title', 'author', 'subject' for PDF metadata.

    Returns:
        dict with keys:
            - pdf_bytes: bytes of the compiled PDF
            - page_count: int
            - file_size: int (bytes)
            - compilation_time_ms: float
            - log: str (compilation log, truncated)
        On failure, returns dict with:
            - error: str
            - log: str
    """
    # Check that the engine is available
    engine_path = shutil.which(engine)
    if not engine_path:
        return {
            "error": f"LaTeX engine '{engine}' not found on this system. "
                     f"Install TeX Live or MacTeX to get {engine}.",
            "log": "",
        }

    tmpdir = tempfile.mkdtemp(prefix="resumake_")
    tex_path = os.path.join(tmpdir, "main.tex")
    pdf_path = os.path.join(tmpdir, "main.pdf")
    log_path = os.path.join(tmpdir, "main.log")

    try:
        with open(tex_path, "w", encoding="utf-8") as f:
            f.write(tex_source)

        start = time.monotonic()

        proc = await asyncio.create_subprocess_exec(
            engine,
            "-interaction=nonstopmode",
            "-halt-on-error",
            "-output-directory", tmpdir,
            tex_path,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
            cwd=tmpdir,
        )

        stdout, stderr = await asyncio.wait_for(proc.communicate(), timeout=60)
        elapsed_ms = (time.monotonic() - start) * 1000

        log_text = ""
        if os.path.exists(log_path):
            with open(log_path, "r", encoding="utf-8", errors="replace") as lf:
                log_text = lf.read()

        if proc.returncode != 0 or not os.path.exists(pdf_path):
            error_msg = _extract_error(log_text)
            if not error_msg:
                error_msg = f"{engine} exited with code {proc.returncode}"
            return {
                "error": error_msg,
                "log": log_text[-3000:] if len(log_text) > 3000 else log_text,
            }

        with open(pdf_path, "rb") as pf:
            pdf_bytes = pf.read()

        # Inject metadata if provided
        if metadata and pdf_bytes:
            pdf_bytes = _inject_metadata(pdf_bytes, metadata)

        page_count = _count_pages(pdf_bytes)

        return {
            "pdf_bytes": pdf_bytes,
            "page_count": page_count,
            "file_size": len(pdf_bytes),
            "compilation_time_ms": round(elapsed_ms, 1),
            "log": log_text[-2000:] if len(log_text) > 2000 else log_text,
        }

    except asyncio.TimeoutError:
        return {
            "error": f"Compilation timed out after 60 seconds",
            "log": "",
        }
    except Exception as e:
        return {
            "error": f"Compilation failed: {str(e)}",
            "log": "",
        }
    finally:
        shutil.rmtree(tmpdir, ignore_errors=True)


def _extract_error(log: str) -> str:
    """Extract the first meaningful error from a LaTeX log."""
    lines = log.split("\n")
    for i, line in enumerate(lines):
        if line.startswith("!"):
            # Grab the error line and a few lines of context
            context = lines[i:i + 5]
            return "\n".join(context)
    return ""


def _count_pages(pdf_bytes: bytes) -> int:
    """Count pages in a PDF. Uses pypdf if available, fallback to regex."""
    try:
        from pypdf import PdfReader
        import io
        reader = PdfReader(io.BytesIO(pdf_bytes))
        return len(reader.pages)
    except ImportError:
        pass
    # Fallback: count /Type /Page occurrences (rough estimate)
    import re
    matches = re.findall(rb"/Type\s*/Page[^s]", pdf_bytes)
    return len(matches) if matches else 1
