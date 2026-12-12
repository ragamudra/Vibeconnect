"""Optional user-uploaded documents (PDF profiles, LinkedIn data-export CSVs, plain text).

Uploads are a convenience for profile owners who have their own material (for example a
LinkedIn "Save to PDF" or data export). Profiles without uploads work the same way.

Rules:
* The upload becomes an ordinary Source (``source_type="user_document"``), so extraction,
  verbatim-quote checks and review apply unchanged. It is labelled as supplied by the
  profile owner, not as an independent public source.
* Sensitive data is never stored (R11): CSV files keep only allow-listed career columns,
  and e-mail addresses and phone numbers are redacted from all text.
* CSV rows are rendered as plain sentences ("Title at Company (start – end). Description")
  so extracted quotes can be checked word for word against the stored text.
"""
from __future__ import annotations

import csv
import hashlib
import io
import re
from dataclasses import dataclass

from .privacy import redact  # noqa: F401  (re-exported: uploads use the shared rule)

MAX_UPLOAD_BYTES = 10_000_000
MAX_TEXT_CHARS = 200_000

# LinkedIn data-export files we understand, and the only columns we keep from each.
LINKEDIN_CSV = {
    "positions": ("Company Name", "Title", "Description", "Location", "Started On", "Finished On"),
    "education": ("School Name", "Degree Name", "Notes", "Activities", "Start Date", "End Date"),
    "profile": ("First Name", "Last Name", "Headline", "Summary", "Industry", "Geo Location"),
    "publications": ("Name", "Published On", "Publisher", "Description", "Url"),
    "patents": ("Title", "Description", "Url", "Issued On", "Number", "Inventors"),
    "honors": ("Title", "Description", "Issued On"),
    "projects": ("Title", "Description", "Url", "Started On", "Finished On"),
    "certifications": ("Name", "Url", "Authority", "Started On", "Finished On"),
}

class UploadError(ValueError):
    pass


@dataclass
class ParsedUpload:
    kind: str       # pdf | linkedin_csv | text
    title: str
    text: str
    content_hash: str


def _pdf_text(data: bytes) -> str:
    from pypdf import PdfReader
    try:
        reader = PdfReader(io.BytesIO(data))
        return "\n\n".join((page.extract_text() or "") for page in reader.pages)
    except Exception as exc:  # pypdf raises many types for broken files
        raise UploadError(f"Could not read the PDF: {exc.__class__.__name__}") from exc


def _linkedin_kind(header: list[str]) -> str | None:
    cols = {h.strip() for h in header}
    best, best_hits = None, 0
    for kind, wanted in LINKEDIN_CSV.items():
        hits = len(cols & set(wanted))
        if hits > best_hits:
            best, best_hits = kind, hits
    return best if best_hits >= 2 else None


def _csv_text(data: bytes, person_name: str) -> tuple[str, str]:
    raw = data.decode("utf-8-sig", errors="replace")
    # LinkedIn exports sometimes start with "Notes:" lines before the header row.
    lines = raw.splitlines()
    start = next((i for i, l in enumerate(lines) if l.count(",") >= 2), 0)
    rows = list(csv.reader(io.StringIO("\n".join(lines[start:]))))
    if not rows:
        raise UploadError("The CSV file is empty.")
    header = [h.strip() for h in rows[0]]
    kind = _linkedin_kind(header)
    if kind is None:
        raise UploadError("Only LinkedIn data-export CSV files are supported (Positions, Education, Profile, "
                          "Publications, Patents, Honors, Projects, Certifications).")
    keep = [header.index(c) for c in LINKEDIN_CSV[kind] if c in header]
    out = [f"LinkedIn data export ({kind}) supplied by the profile owner for {person_name}."]
    for row in rows[1:]:
        vals = {header[i]: row[i].strip() for i in keep if i < len(row) and row[i].strip()}
        if vals:
            out.append(_render_row(kind, vals))
    if len(out) == 1:
        raise UploadError("The CSV file has no rows.")
    return kind, "\n".join(out)


def _span(start: str, end: str) -> str:
    if not start and not end:
        return ""
    return f" ({start or '?'} – {end or 'present'})"


def _render_row(kind: str, v: dict) -> str:
    if kind == "positions":
        s = f"{v.get('Title', 'Role')} at {v.get('Company Name', '?')}"
        s += _span(v.get("Started On", ""), v.get("Finished On", ""))
        s += f", {v['Location']}" if v.get("Location") else ""
        return s + "." + (f" {v['Description']}" if v.get("Description") else "")
    if kind == "education":
        s = f"{v.get('Degree Name', 'Studied')} at {v.get('School Name', '?')}"
        s += _span(v.get("Start Date", ""), v.get("End Date", ""))
        return s + "." + "".join(f" {v[k]}" for k in ("Notes", "Activities") if v.get(k))
    return ". ".join(f"{k}: {val}" for k, val in v.items()) + "."


def parse_upload(filename: str, data: bytes, person_name: str) -> ParsedUpload:
    if not data:
        raise UploadError("The file is empty.")
    if len(data) > MAX_UPLOAD_BYTES:
        raise UploadError("The file is larger than 10 MB.")
    name = filename.lower()
    if name.endswith(".pdf") or data[:5] == b"%PDF-":
        kind, title, text = "pdf", filename, _pdf_text(data)
    elif name.endswith(".csv"):
        sub, text = _csv_text(data, person_name)
        kind, title = "linkedin_csv", f"LinkedIn export: {sub}"
    elif name.endswith((".txt", ".md")):
        kind, title, text = "text", filename, data.decode("utf-8", errors="replace")
    else:
        raise UploadError("Supported files: PDF, LinkedIn export CSV, .txt or .md.")
    text = redact(re.sub(r"[ \t]+", " ", text)).strip()[:MAX_TEXT_CHARS]
    if len(text) < 80:
        raise UploadError("No readable text was found in the file (scanned PDFs are not supported).")
    return ParsedUpload(kind=kind, title=title[:300], text=text,
                        content_hash=hashlib.sha256(text.encode()).hexdigest())
