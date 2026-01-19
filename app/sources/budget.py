from __future__ import annotations

import os
import re
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Dict, List, Optional, Any

import pandas as pd
from bs4 import BeautifulSoup



from app.utils.http import DEFAULT_USER_AGENT, HttpRequestError, fetch_html, http_get
from app.utils.logging import configure_logging, get_logger
from app.utils.normalize import normalize_whitespace, to_float_maybe


BUDGET_URL = "https://services.tresor.mr/budget"
BUDGET_API_DEFAULT = "https://services.tresor.mr/secure/public/budget/level1/"
OUTPUT_FILENAME = "budget_execution.csv"

BUDGET_SCHEMA = [
    "report_period",
    "entity_code",
    "entity_label",
    "original_amount_mro",
    "spent_amount_mro",
    "execution_rate_pct",
    "remaining_amount_mro",
    "is_total",
    "source_url",
    "scraped_at",
]

ENTITY_PATTERN = re.compile(r"^\s*(?P<code>\d+)\s+(?P<label>.+)$")


class BudgetExtractionError(RuntimeError):
    pass


@dataclass
class BudgetSettings:
    url: str
    api_url: Optional[str]
    timeout: int
    output_dir: Path
    user_agent: str

    @classmethod
    def from_env(cls) -> "BudgetSettings":
        return cls(
            url=os.getenv("BUDGET_URL", BUDGET_URL),
            api_url=os.getenv("BUDGET_API_URL", BUDGET_API_DEFAULT).strip() or None,
            timeout=int(os.getenv("HTTP_TIMEOUT_SECONDS", "20")),
            output_dir=Path(os.getenv("OUTPUT_DIR", "/out")),
            user_agent=os.getenv("USER_AGENT", DEFAULT_USER_AGENT),
        )


@dataclass
class BudgetResult:
    dataframe: pd.DataFrame
    output_file: Path
    kpi: Dict[str, object]


def _split_entity(value: str) -> tuple[Optional[str], str]:
    text = normalize_whitespace(value)
    match = ENTITY_PATTERN.match(text)
    if match:
        return match.group("code"), normalize_whitespace(match.group("label"))
    return None, text


def _extract_rows(table, source_url: str, report_period: str, scraped_at: str) -> List[Dict[str, object]]:
    rows: List[Dict[str, object]] = []
    tbody = table.find("tbody")
    if tbody:
        for tr in tbody.find_all("tr"):
            cells = [td.get_text(" ", strip=True) for td in tr.find_all("td")]
            if len(cells) != 5:
                continue
            entity_code, entity_label = _split_entity(cells[0])
            rows.append(
                {
                    "report_period": report_period,
                    "entity_code": entity_code,
                    "entity_label": entity_label,
                    "original_amount_mro": to_float_maybe(cells[1]),
                    "spent_amount_mro": to_float_maybe(cells[2]),
                    "execution_rate_pct": to_float_maybe(cells[3]),
                    "remaining_amount_mro": to_float_maybe(cells[4]),
                    "is_total": False,
                    "source_url": source_url,
                    "scraped_at": scraped_at,
                }
            )

    tfoot = table.find("tfoot")
    if tfoot:
        tr = tfoot.find("tr")
        if tr:
            cells = [cell.get_text(" ", strip=True) for cell in tr.find_all(["th", "td"])]
            if len(cells) == 5:
                rows.append(
                    {
                        "report_period": report_period,
                        "entity_code": None,
                        "entity_label": normalize_whitespace(cells[0]),
                        "original_amount_mro": to_float_maybe(cells[1]),
                        "spent_amount_mro": to_float_maybe(cells[2]),
                        "execution_rate_pct": to_float_maybe(cells[3]),
                        "remaining_amount_mro": to_float_maybe(cells[4]),
                        "is_total": True,
                        "source_url": source_url,
                        "scraped_at": scraped_at,
                    }
                )
    return rows


def _find_budget_table(soup: BeautifulSoup):
    table = soup.find("table", {"id": "pn_id_3-table"})
    if table:
        return table
    header_keywords = {"المبلغ الأصلي", "المبلغ المنفق", "المبلغ المتبقي"}
    for candidate in soup.find_all("table"):
        header = candidate.find("thead")
        if not header:
            continue
        header_text = header.get_text(" ", strip=True)
        if all(keyword in header_text for keyword in header_keywords):
            return candidate
    return None


def _parse_budget_table(html: str, source_url: str) -> pd.DataFrame:
    soup = BeautifulSoup(html, "html.parser")
    table = _find_budget_table(soup)
    if table is None:
        raise BudgetExtractionError("Table pn_id_3-table introuvable (structure HTML modifiée ?)")

    scraped_at = datetime.now(timezone.utc)
    report_period = scraped_at.date().isoformat()
    rows = _extract_rows(table, source_url, report_period, scraped_at.isoformat())

    if not rows:
        raise BudgetExtractionError("Aucune ligne budget extraite (tableau vide).")

    df = pd.DataFrame(rows).drop_duplicates()
    for column in BUDGET_SCHEMA:
        if column not in df.columns:
            df[column] = None
    df = df[BUDGET_SCHEMA]
    numeric_columns = [
        "original_amount_mro",
        "spent_amount_mro",
        "execution_rate_pct",
        "remaining_amount_mro",
    ]
    for col in numeric_columns:
        df[col] = pd.to_numeric(df[col], errors="coerce")
    df["is_total"] = df["is_total"].fillna(False).astype(bool)
    df["entity_code"] = df["entity_code"].astype("string")
    df["entity_label"] = df["entity_label"].astype("string")
    return df


def _parse_budget_api(payload: Dict[str, Any], source_url: str) -> pd.DataFrame:
    scraped_at = datetime.now(timezone.utc)
    report_period = scraped_at.date().isoformat()
    rows: List[Dict[str, Any]] = []

    for item in payload.get("items", []):
        entity_label = normalize_whitespace(item.get("title") or "")
        entity_code = str(item.get("noTitle")) if item.get("noTitle") is not None else None
        rows.append(
            {
                "report_period": report_period,
                "entity_code": entity_code,
                "entity_label": entity_label,
                "original_amount_mro": item.get("total"),
                "spent_amount_mro": item.get("used"),
                "execution_rate_pct": item.get("percent"),
                "remaining_amount_mro": item.get("available"),
                "is_total": False,
                "source_url": source_url,
                "scraped_at": scraped_at.isoformat(),
            }
        )

    total = payload.get("total")
    if total:
        rows.append(
            {
                "report_period": report_period,
                "entity_code": None,
                "entity_label": normalize_whitespace(total.get("title") or "TOTAL"),
                "original_amount_mro": total.get("total"),
                "spent_amount_mro": total.get("used"),
                "execution_rate_pct": total.get("percent"),
                "remaining_amount_mro": total.get("available"),
                "is_total": True,
                "source_url": source_url,
                "scraped_at": scraped_at.isoformat(),
            }
        )

    df = pd.DataFrame(rows)
    if df.empty:
        raise BudgetExtractionError("Réponse JSON budget vide.")

    df = df[BUDGET_SCHEMA]
    numeric_columns = [
        "original_amount_mro",
        "spent_amount_mro",
        "execution_rate_pct",
        "remaining_amount_mro",
    ]
    for col in numeric_columns:
        df[col] = pd.to_numeric(df[col], errors="coerce")
    df["is_total"] = df["is_total"].fillna(False).astype(bool)
    df["entity_code"] = df["entity_code"].astype("string")
    df["entity_label"] = df["entity_label"].astype("string")
    return df


def _fetch_budget_api(api_url: str, timeout: int, user_agent: str, logger) -> pd.DataFrame:
    response = http_get(api_url, timeout=timeout, user_agent=user_agent, logger=logger)
    try:
        payload = response.json()
    except ValueError as exc:
        raise BudgetExtractionError(f"Réponse JSON invalide depuis {api_url}") from exc
    return _parse_budget_api(payload, api_url)


def _compute_kpi(df: pd.DataFrame, status: str, message: Optional[str] = None) -> Dict[str, object]:
    return {
        "source": "budget",
        "status": status,
        "message": message,
        "rows": int(len(df)),
        "missing_values": int(df.isna().sum().sum()),
        "scraped_at": df["scraped_at"].iloc[0] if not df.empty else None,
        "report_period": df["report_period"].iloc[0] if not df.empty else None,
    }


def _write_output(df: pd.DataFrame, output_dir: Path) -> Path:
    output_dir.mkdir(parents=True, exist_ok=True)
    output_file = output_dir / OUTPUT_FILENAME
    df.to_csv(output_file, index=False, encoding="utf-8", na_rep="")
    return output_file


def collect_budget(settings: BudgetSettings) -> BudgetResult:
    logger = get_logger("budget")
    try:
        if settings.api_url:
            logger.info("Collecte budget via API | url=%s | timeout=%ss", settings.api_url, settings.timeout)
            df = _fetch_budget_api(settings.api_url, settings.timeout, settings.user_agent, logger)
        else:
            logger.info("Collecte budget via HTML | url=%s | timeout=%ss", settings.url, settings.timeout)
            html = fetch_html(
                settings.url,
                timeout=settings.timeout,
                user_agent=settings.user_agent,
                logger=logger,
            )
            df = _parse_budget_table(html, settings.url)
        output_file = _write_output(df, settings.output_dir)
        kpi = _compute_kpi(df, status="OK")
        logger.info(
            "budget_execution.csv généré | lignes=%s | chemin=%s",
            len(df),
            output_file,
        )
        return BudgetResult(dataframe=df, output_file=output_file, kpi=kpi)
    except (HttpRequestError, BudgetExtractionError) as exc:
        logger.error("Échec collecte budget: %s", exc)
        empty_df = pd.DataFrame(columns=BUDGET_SCHEMA)
        kpi = _compute_kpi(empty_df, status="FAIL", message=str(exc))
        return BudgetResult(dataframe=empty_df, output_file=settings.output_dir / OUTPUT_FILENAME, kpi=kpi)


def main() -> None:
    configure_logging()
    settings = BudgetSettings.from_env()
    result = collect_budget(settings)
    if result.kpi["status"] != "OK":
        raise SystemExit(1)


if __name__ == "__main__":
    main()
