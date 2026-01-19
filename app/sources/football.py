from __future__ import annotations

import os
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Dict, List, Optional, Tuple

import pandas as pd
from bs4 import BeautifulSoup

from app.utils.http import DEFAULT_USER_AGENT, HttpRequestError, fetch_html
from app.utils.logging import configure_logging, get_logger
from app.utils.normalize import normalize_whitespace

FOOTBALL_URL = "https://www.tntsports.co.uk/football/mauritanian-league/calendar-results.shtml"
OUTPUT_FILENAME = "football_results.csv"

FOOTBALL_SCHEMA = [
    "match_date",
    "match_date_raw",
    "home_team",
    "away_team",
    "home_score",
    "away_score",
    "status",
    "source_url",
    "scraped_at",
]

DATE_FORMATS = [
    "%d/%m/%Y",
    "%d-%m-%Y",
    "%d.%m.%Y",
    "%d %B %Y",
    "%d %b %Y",
]

STATUS_MAP = {
    "FT": "FINISHED",
    "FULL TIME": "FINISHED",
    "LIVE": "LIVE",
    "IN PLAY": "LIVE",
    "UPCOMING": "SCHEDULED",
    "SCHEDULED": "SCHEDULED",
    "POSTPONED": "POSTPONED",
    "CANCELLED": "CANCELLED",
}


@dataclass
class FootballSettings:
    url: str
    timeout: int
    output_dir: Path
    user_agent: str

    @classmethod
    def from_env(cls) -> "FootballSettings":
        return cls(
            url=os.getenv("FOOTBALL_URL", FOOTBALL_URL),
            timeout=int(os.getenv("HTTP_TIMEOUT_SECONDS", "20")),
            output_dir=Path(os.getenv("OUTPUT_DIR", "/out")),
            user_agent=os.getenv("USER_AGENT", DEFAULT_USER_AGENT),
        )


@dataclass
class FootballResult:
    dataframe: pd.DataFrame
    output_file: Path
    kpi: Dict[str, object]


def _parse_date(value: str) -> Tuple[Optional[str], str]:
    raw = normalize_whitespace(value)
    for fmt in DATE_FORMATS:
        try:
            parsed = datetime.strptime(raw, fmt)
            return parsed.date().isoformat(), raw
        except ValueError:
            continue
    return None, raw


def _text_or_none(element) -> Optional[str]:
    if not element:
        return None
    text = normalize_whitespace(element.get_text(" ", strip=True))
    return text or None


def _parse_score_value(value: Optional[str]) -> Optional[int]:
    if not value:
        return None
    cleaned = value.strip()
    if cleaned.isdigit():
        return int(cleaned)
    return None


def _detect_status(home_score: Optional[int], away_score: Optional[int], status_label: Optional[str]) -> str:
    if status_label:
        normalized = status_label.upper()
        if normalized in STATUS_MAP:
            mapped = STATUS_MAP[normalized]
            if mapped:
                return mapped

    if home_score is not None and away_score is not None:
        return "FINISHED"
    if home_score is None and away_score is None:
        return "SCHEDULED"
    return "LIVE"


def _extract_match_rows(soup: BeautifulSoup, source_url: str, scraped_at: str) -> List[Dict[str, object]]:
    rows: List[Dict[str, object]] = []

    for container in soup.select("[data-testid='match-cards']"):
        match_date_iso, match_date_raw = _parse_date(
            _text_or_none(
                container.find_previous("div", class_=lambda c: c and "section-title-4" in c)
            )
            or ""
        )

        for card in container.select("[data-testid='match-card']"):
            team_badges = card.select("[data-testid='team-name-badge']")
            if len(team_badges) < 2:
                continue

            home_team = _text_or_none(team_badges[0])
            away_team = _text_or_none(team_badges[1])

            score_block = card.select_one("[data-testid='live-score-element']")
            score_spans = score_block.find_all("span") if score_block else []
            home_score = _parse_score_value(_text_or_none(score_spans[0]) if len(score_spans) > 0 else None)
            away_score = _parse_score_value(_text_or_none(score_spans[1]) if len(score_spans) > 1 else None)

            status_element = card.select_one("[data-testid='match-status-pill'], [data-testid='status-pill']")
            status_label = _text_or_none(status_element)
            status = _detect_status(home_score, away_score, status_label)

            rows.append(
                {
                    "match_date": match_date_iso,
                    "match_date_raw": match_date_raw,
                    "home_team": home_team,
                    "away_team": away_team,
                    "home_score": home_score,
                    "away_score": away_score,
                    "status": status,
                    "source_url": source_url,
                    "scraped_at": scraped_at,
                }
            )
    return rows


def _build_dataframe(rows: List[Dict[str, object]]) -> pd.DataFrame:
    df = pd.DataFrame(rows)
    if df.empty:
        return pd.DataFrame(columns=FOOTBALL_SCHEMA)

    df = df.drop_duplicates(subset=["match_date_raw", "home_team", "away_team"])
    df = df[FOOTBALL_SCHEMA]
    df["home_score"] = pd.to_numeric(df["home_score"], errors="coerce").astype("Int64")
    df["away_score"] = pd.to_numeric(df["away_score"], errors="coerce").astype("Int64")
    df["match_date"] = df["match_date"].astype("string")
    df["match_date_raw"] = df["match_date_raw"].astype("string")
    df["home_team"] = df["home_team"].astype("string")
    df["away_team"] = df["away_team"].astype("string")
    df["status"] = df["status"].astype("string")
    return df.sort_values(by=["match_date", "home_team", "away_team"], na_position="last").reset_index(drop=True)


def _compute_kpi(df: pd.DataFrame, status: str, message: Optional[str] = None) -> Dict[str, object]:
    return {
        "source": "football",
        "status": status,
        "message": message,
        "rows": int(len(df)),
        "missing_values": int(df.isna().sum().sum()),
        "scraped_at": df["scraped_at"].iloc[0] if not df.empty else None,
    }


def _write_output(df: pd.DataFrame, output_dir: Path) -> Path:
    output_dir.mkdir(parents=True, exist_ok=True)
    output_file = output_dir / OUTPUT_FILENAME
    df.to_csv(output_file, index=False, encoding="utf-8", na_rep="")
    return output_file


def collect_football(settings: FootballSettings) -> FootballResult:
    logger = get_logger("football")
    logger.info("Collecte résultats football | url=%s | timeout=%ss", settings.url, settings.timeout)
    try:
        html = fetch_html(
            settings.url,
            timeout=settings.timeout,
            user_agent=settings.user_agent,
            logger=logger,
        )
        soup = BeautifulSoup(html, "html.parser")
        scraped_at = datetime.now(timezone.utc).isoformat()
        rows = _extract_match_rows(soup, settings.url, scraped_at)
        if not rows:
            raise RuntimeError("Aucun match détecté sur la page (structure HTML modifiée ?)")
        df = _build_dataframe(rows)
        output_file = _write_output(df, settings.output_dir)
        kpi = _compute_kpi(df, status="OK")
        logger.info("football_results.csv généré | lignes=%s | chemin=%s", len(df), output_file)
        return FootballResult(dataframe=df, output_file=output_file, kpi=kpi)
    except (HttpRequestError, RuntimeError) as exc:
        logger.error("Échec collecte football: %s", exc)
        empty_df = pd.DataFrame(columns=FOOTBALL_SCHEMA)
        kpi = _compute_kpi(empty_df, status="FAIL", message=str(exc))
        return FootballResult(dataframe=empty_df, output_file=settings.output_dir / OUTPUT_FILENAME, kpi=kpi)


def main() -> None:
    configure_logging()
    settings = FootballSettings.from_env()
    result = collect_football(settings)
    if result.kpi["status"] != "OK":
        raise SystemExit(1)


if __name__ == "__main__":
    main()
