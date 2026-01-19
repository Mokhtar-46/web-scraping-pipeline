from __future__ import annotations

import os
import re
import tempfile
import unicodedata
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Dict, List, Optional
from urllib.parse import urljoin

import camelot
import pandas as pd
from bs4 import BeautifulSoup

from app.utils.http import DEFAULT_USER_AGENT, HttpRequestError, download_binary, fetch_html
from app.utils.logging import configure_logging, get_logger
from app.utils.normalize import normalize_whitespace, to_float_maybe

INPC_PAGE_URL = "https://ansade.mr/fr/note-mensuelle-de-lindice-national-des-prix-a-la-consommation-inpc-decembre-2025/"
OUTPUT_FILENAME = "inpc_table2.csv"
TABLE2_PATTERN = re.compile(r"tableau\s*2", re.IGNORECASE)
CamelotParsingError = Exception
if hasattr(camelot, "core") and hasattr(camelot.core, "CamelotError"):
    CamelotParsingError = camelot.core.CamelotError

MONTHS = {
    "janvier": "01",
    "fevrier": "02",
    "février": "02",
    "mars": "03",
    "avril": "04",
    "mai": "05",
    "juin": "06",
    "juillet": "07",
    "aout": "08",
    "août": "08",
    "septembre": "09",
    "octobre": "10",
    "novembre": "11",
    "decembre": "12",
    "décembre": "12",
}


class InpcExtractionError(RuntimeError):
    pass


@dataclass
class InpcSettings:
    page_url: str
    timeout: int
    output_dir: Path
    user_agent: str
    min_pdf_bytes: int = 10_000

    @classmethod
    def from_env(cls) -> "InpcSettings":
        return cls(
            page_url=os.getenv("INPC_PAGE_URL", INPC_PAGE_URL),
            timeout=int(os.getenv("HTTP_TIMEOUT_SECONDS", "20")),
            output_dir=Path(os.getenv("OUTPUT_DIR", "/out")),
            user_agent=os.getenv("USER_AGENT", DEFAULT_USER_AGENT),
        )


@dataclass
class InpcResult:
    dataframe: pd.DataFrame
    output_file: Path
    kpi: Dict[str, object]


def _strip_accents(value: str) -> str:
    normalized = unicodedata.normalize("NFKD", value)
    return "".join(ch for ch in normalized if not unicodedata.combining(ch))


def _extract_month_from_text(text: str) -> Optional[str]:
    lowered = _strip_accents(text).lower()
    for month_name, month_num in MONTHS.items():
        if month_name in lowered:
            match = re.search(rf"{month_name}\s+(\d{{4}})", lowered)
            if match:
                year = match.group(1)
                return f"{year}-{month_num}"
    return None


def _find_pdf_url(html: str, page_url: str) -> str:
    soup = BeautifulSoup(html, "html.parser")
    preview = soup.select_one("[data-pdf-src]")
    if preview:
        pdf_src = preview.get("data-pdf-src")
        if pdf_src:
            return urljoin(page_url, pdf_src)

    embed = soup.find("embed", {"src": re.compile(r"\.pdf($|\?)", re.IGNORECASE)})
    if embed and embed.get("src"):
        return urljoin(page_url, embed["src"])

    anchor = soup.find("a", href=re.compile(r"\.pdf($|\?)", re.IGNORECASE))
    if anchor and anchor.get("href"):
        return urljoin(page_url, anchor["href"])

    raise InpcExtractionError("Lien PDF introuvable sur la page INPC")


def _extract_published_date(soup: BeautifulSoup) -> Optional[str]:
    strong = soup.find("strong", string=re.compile(r"Publié le", re.IGNORECASE))
    if not strong:
        return None
    match = re.search(r"(\d{2}/\d{2}/\d{4})", strong.get_text())
    if not match:
        return None
    try:
        dt = datetime.strptime(match.group(1), "%d/%m/%Y")
        return dt.date().isoformat()
    except ValueError:
        return None


def _extract_report_period(soup: BeautifulSoup, fallback_date: Optional[str]) -> Optional[str]:
    title = soup.find(["h1", "h2"], class_=re.compile("entry-title"))
    if title:
        period = _extract_month_from_text(title.get_text(" ", strip=True))
        if period:
            return period
    body_text = soup.get_text(" ", strip=True)
    period = _extract_month_from_text(body_text)
    if period:
        return period
    if fallback_date:
        return fallback_date[:7]
    return None


def _slugify_column(value: str, fallback: str) -> str:
    text = normalize_whitespace(value).lower()
    text = _strip_accents(text)
    text = re.sub(r"[^a-z0-9]+", "_", text).strip("_")
    return text or fallback


def _clean_table(df: pd.DataFrame) -> pd.DataFrame:
    df = df.map(lambda v: normalize_whitespace(v))
    df = df.replace("", pd.NA)
    df = df.dropna(how="all")
    if df.empty:
        raise InpcExtractionError("Tableau 2 vide après nettoyage initial")

    mask_tableau = df.apply(lambda row: row.astype(str).str.contains("tableau", case=False).any(), axis=1)
    df = df[~mask_tableau].dropna(how="all")
    df = df.reset_index(drop=True)
    if df.empty:
        raise InpcExtractionError("Tableau 2 sans lignes exploitables")

    header = df.iloc[0]
    columns: List[str] = []
    for idx, value in enumerate(header):
        fallback = "category" if idx == 0 else f"col_{idx}"
        columns.append(_slugify_column(str(value), fallback))

    df = df.iloc[1:].reset_index(drop=True)
    df.columns = columns
    df = df.dropna(how="all")

    numeric_candidates = [col for col in df.columns if col != columns[0]]

    def _parse_numeric(value):
        text = normalize_whitespace(value)
        if text in {"-", "–"}:
            return 0.0
        return to_float_maybe(text)

    for col in numeric_candidates:
        df[col] = df[col].apply(_parse_numeric).fillna(0.0)

    df[columns[0]] = df[columns[0]].astype("string")
    return df.reset_index(drop=True)


def _load_table2_from_pdf(pdf_path: Path, logger) -> pd.DataFrame:
    flavors = ["lattice", "stream"]
    for flavor in flavors:
        tables = camelot.read_pdf(
            str(pdf_path),
            pages="all",
            flavor=flavor,
            strip_text="\n",
        )
        for table in tables:
            df = table.df
            if df.empty:
                continue
            flat_text = " ".join(df.astype(str).values.flatten())
            if TABLE2_PATTERN.search(flat_text):
                logger.debug("Tableau 2 détecté avec Camelot (%s)", flavor)
                return _clean_table(df)
        logger.debug("Aucun tableau 2 détecté avec flavor=%s", flavor)
    raise InpcExtractionError("Impossible de localiser le Tableau 2 dans le PDF")


def _write_output(df: pd.DataFrame, output_dir: Path) -> Path:
    output_dir.mkdir(parents=True, exist_ok=True)
    output_file = output_dir / OUTPUT_FILENAME
    df.to_csv(output_file, index=False, encoding="utf-8", na_rep="")
    return output_file


def _compute_kpi(df: pd.DataFrame, status: str, message: Optional[str] = None) -> Dict[str, object]:
    return {
        "source": "inpc",
        "status": status,
        "message": message,
        "rows": int(len(df)),
        "missing_values": int(df.isna().sum().sum()) if not df.empty else 0,
        "scraped_at": df["scraped_at"].iloc[0] if not df.empty else None,
        "report_period": df["report_period"].iloc[0] if not df.empty and "report_period" in df.columns else None,
    }


def collect_inpc(settings: InpcSettings) -> InpcResult:
    logger = get_logger("inpc")
    logger.info("Collecte INPC | page=%s", settings.page_url)
    try:
        html = fetch_html(
            settings.page_url,
            timeout=settings.timeout,
            user_agent=settings.user_agent,
            logger=logger,
        )
        soup = BeautifulSoup(html, "html.parser")
        published_date = _extract_published_date(soup)
        report_period = _extract_report_period(soup, published_date)

        pdf_url = _find_pdf_url(html, settings.page_url)
        logger.info("PDF détecté | %s", pdf_url)

        scraped_at = datetime.now(timezone.utc).isoformat()
        with tempfile.TemporaryDirectory() as tmp_dir:
            pdf_path = Path(tmp_dir) / "note_inpc.pdf"
            download_binary(
                pdf_url,
                dest_path=pdf_path,
                timeout=settings.timeout,
                user_agent=settings.user_agent,
                logger=logger,
                min_bytes=settings.min_pdf_bytes,
                expected_content_type="pdf",
            )
            logger.info("PDF téléchargé (%s)", pdf_path)
            df = _load_table2_from_pdf(pdf_path, logger)

        df.insert(0, "report_period", report_period)
        df.insert(1, "published_date", published_date)
        df["source_url"] = pdf_url
        df["scraped_at"] = scraped_at

        output_file = _write_output(df, settings.output_dir)
        kpi = _compute_kpi(df, status="OK")
        logger.info("inpc_table2.csv généré | lignes=%s | chemin=%s", len(df), output_file)
        return InpcResult(dataframe=df, output_file=output_file, kpi=kpi)
    except (HttpRequestError, InpcExtractionError, CamelotParsingError) as exc:
        logger.error("Échec collecte INPC: %s", exc)
        empty_df = pd.DataFrame(columns=["report_period", "published_date", "source_url", "scraped_at"])
        kpi = _compute_kpi(empty_df, status="FAIL", message=str(exc))
        return InpcResult(dataframe=empty_df, output_file=settings.output_dir / OUTPUT_FILENAME, kpi=kpi)


def main() -> None:
    configure_logging()
    settings = InpcSettings.from_env()
    result = collect_inpc(settings)
    if result.kpi["status"] != "OK":
        raise SystemExit(1)


if __name__ == "__main__":
    main()
