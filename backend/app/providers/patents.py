"""Patent registries: structured, worldwide patent publications for any person (no LLM involved).

A registry returns raw ``PatentRecord`` rows for an inventor name; deciding which rows are
really about the profile subject is done by ``services.patents`` (identity check), never here.

Implementations:
* ``BigQueryPatents`` — Google Patents Public Datasets (``patents-public-data.patents.publications``),
  worldwide publications from the same data as patents.google.com. Needs a service-account file
  (``GOOGLE_APPLICATION_CREDENTIALS``, kept outside the repo) and ``BQ_PROJECT_ID``. The table is
  not clustered, so one search scans ~37 GB whatever the result size: results are cached on disk
  and a hard ``maximum_bytes_billed`` cap refuses any query that would scan more.
* ``NullPatents`` — no registry configured; the pipeline skips the patent step.

Other registries (EPO OPS, Lens.org, USPTO ODP) plug in by implementing ``search_inventor``.
"""
from __future__ import annotations

import hashlib
import json
import logging
import re
from dataclasses import asdict, dataclass, field
from pathlib import Path

from ..config import get_settings

log = logging.getLogger(__name__)

TABLE = "patents-public-data.patents.publications"
DEFAULT_CACHE_DIR = Path(__file__).resolve().parents[2] / "data" / "patent_cache"


@dataclass
class PatentRecord:
    publication_number: str          # e.g. "US-10223234-B2"
    family_id: str
    country: str
    kind: str
    title: str
    publication_date: str | None     # ISO
    grant_date: str | None           # ISO; None when not granted
    priority_date: str | None
    application_number: str = ""
    inventors: list[str] = field(default_factory=list)
    assignees: list[str] = field(default_factory=list)

    @property
    def url(self) -> str:
        return f"https://patents.google.com/patent/{self.publication_number.replace('-', '')}/en"

    @property
    def granted(self) -> bool:
        return bool(self.grant_date)


def _iso(d) -> str | None:
    """BigQuery stores dates as YYYYMMDD integers; 0 means unknown."""
    s = str(d or "")
    return f"{s[:4]}-{s[4:6]}-{s[6:8]}" if re.fullmatch(r"\d{8}", s) and s != "00000000" else None


def name_tokens(name: str) -> list[str]:
    """Lower-case word tokens of a name (registries write "RAMACHANDRAN, MATHANGI SRI" etc.)."""
    return [t for t in re.findall(r"[a-z0-9]+", (name or "").lower()) if len(t) >= 2]


class PatentRegistry:
    name = "none"
    available = False

    def search_inventor(self, variants: list[str], refresh: bool = False) -> list[PatentRecord]:
        return []


class NullPatents(PatentRegistry):
    pass


class BigQueryPatents(PatentRegistry):
    name = "google_patents_bigquery"

    def __init__(self, credentials_file: str, project: str, max_bytes: int, cache_dir: Path | None = None,
                 client=None):
        self.credentials_file, self.project, self.max_bytes = credentials_file, project, max_bytes
        self.cache_dir = Path(cache_dir or DEFAULT_CACHE_DIR)
        self._client = client
        self.available = bool(client or (credentials_file and project and Path(credentials_file).exists()))
        self.last_bytes_processed = 0
        self.last_from_cache = False

    def client(self):
        if self._client is None:
            from google.cloud import bigquery
            from google.oauth2 import service_account
            creds = service_account.Credentials.from_service_account_file(
                self.credentials_file, scopes=["https://www.googleapis.com/auth/cloud-platform"])
            self._client = bigquery.Client(project=self.project, credentials=creds)
        return self._client

    @staticmethod
    def build_query(variants: list[str]) -> tuple[str, list[tuple[str, str]]]:
        """SQL matching inventors whose name contains every token of at least one variant (any order)."""
        groups, params = [], []
        for vi, v in enumerate(variants):
            toks = name_tokens(v)
            if len(toks) < 2:
                continue  # a single token would match countless namesakes
            conds = []
            for ti, t in enumerate(toks):
                p = f"v{vi}t{ti}"
                params.append((p, rf"\b{re.escape(t)}\b"))
                conds.append(f"REGEXP_CONTAINS(LOWER(i.name), @{p})")
            groups.append("(" + " AND ".join(conds) + ")")
        if not groups:
            raise ValueError("no searchable name variant (need at least two name tokens)")
        sql = f"""
SELECT publication_number, application_number, family_id, country_code, kind_code,
       publication_date, grant_date, priority_date,
       ARRAY(SELECT i.name FROM UNNEST(inventor_harmonized) i) AS inventors,
       ARRAY(SELECT a.name FROM UNNEST(assignee_harmonized) a) AS assignees,
       ARRAY(SELECT AS STRUCT t.text, t.language FROM UNNEST(title_localized) t) AS titles
FROM `{TABLE}`
WHERE EXISTS (SELECT 1 FROM UNNEST(inventor_harmonized) i WHERE {' OR '.join(groups)})
LIMIT 2000"""
        return sql, params

    def _cache_file(self, variants: list[str]) -> Path:
        key = hashlib.sha256(json.dumps(sorted(v.lower() for v in variants)).encode()).hexdigest()[:16]
        return self.cache_dir / f"{key}.json"

    def search_inventor(self, variants: list[str], refresh: bool = False) -> list[PatentRecord]:
        cache = self._cache_file(variants)
        if cache.exists() and not refresh:
            self.last_from_cache, self.last_bytes_processed = True, 0
            return [PatentRecord(**r) for r in json.loads(cache.read_text())["records"]]
        from google.cloud import bigquery
        sql, params = self.build_query(variants)
        cfg = bigquery.QueryJobConfig(
            maximum_bytes_billed=self.max_bytes,  # BigQuery refuses (never bills) a query above the cap
            query_parameters=[bigquery.ScalarQueryParameter(k, "STRING", v) for k, v in params])
        job = self.client().query(sql, job_config=cfg)
        rows = list(job.result())
        self.last_from_cache, self.last_bytes_processed = False, int(job.total_bytes_processed or 0)
        records = [self._record(r) for r in rows]
        cache.parent.mkdir(parents=True, exist_ok=True)
        tmp = cache.with_suffix(".tmp")
        tmp.write_text(json.dumps({"variants": variants, "records": [asdict(r) for r in records]}, indent=1))
        tmp.replace(cache)
        return records

    @staticmethod
    def _record(r) -> PatentRecord:
        titles = list(r["titles"] or [])
        title = next((t["text"] for t in titles if t["language"] == "en"), titles[0]["text"] if titles else "")
        return PatentRecord(
            publication_number=r["publication_number"], family_id=str(r["family_id"] or ""),
            country=r["country_code"] or "", kind=r["kind_code"] or "", title=" ".join((title or "").split()),
            publication_date=_iso(r["publication_date"]), grant_date=_iso(r["grant_date"]),
            priority_date=_iso(r["priority_date"]), application_number=r["application_number"] or "",
            inventors=list(r["inventors"] or []), assignees=list(r["assignees"] or []))


def get_patent_registry() -> PatentRegistry:
    s = get_settings()
    if s.google_application_credentials and s.bq_project_id:
        reg = BigQueryPatents(s.google_application_credentials, s.bq_project_id, s.bq_max_bytes_billed,
                              cache_dir=Path(s.patent_cache_dir))
        if reg.available:
            return reg
    return NullPatents()
