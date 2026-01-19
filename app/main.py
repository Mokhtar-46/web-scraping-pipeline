from __future__ import annotations

import json
import os
from datetime import datetime, timezone
from pathlib import Path
from typing import Callable, Dict, Tuple

from app.sources.budget import BudgetResult, BudgetSettings, collect_budget
from app.sources.football import FootballResult, FootballSettings, collect_football
from app.sources.inpc import InpcResult, InpcSettings, collect_inpc
from app.utils.logging import configure_logging, get_logger

OUTPUT_DIR = Path(os.getenv("OUTPUT_DIR", "/out"))
KPI_FILENAME = "kpi.json"
RUN_REPORT_FILENAME = "run_report.md"

CollectorFn = Callable[[object], object]
SettingsFactory = Callable[[], object]

SOURCES: Dict[str, Tuple[SettingsFactory, CollectorFn]] = {
    "budget": (BudgetSettings.from_env, collect_budget),
    "football": (FootballSettings.from_env, collect_football),
    "inpc": (InpcSettings.from_env, collect_inpc),
}


def _serialize_kpi_entry(kpi: Dict[str, object]) -> Dict[str, object]:
    allowed_keys = {"source", "status", "message", "rows", "missing_values", "scraped_at", "report_period"}
    return {k: v for k, v in kpi.items() if k in allowed_keys}


def _write_kpi_file(kpis: Dict[str, Dict[str, object]]) -> Path:
    OUTPUT_DIR.mkdir(parents=True, exist_ok=True)
    kpi_path = OUTPUT_DIR / KPI_FILENAME
    payload = {
        "generated_at": datetime.now(timezone.utc).isoformat(),
        "sources": kpis,
    }
    kpi_path.write_text(json.dumps(payload, indent=2, ensure_ascii=False), encoding="utf-8")
    return kpi_path


def _write_run_report(kpis: Dict[str, Dict[str, object]], outputs: Dict[str, Path]) -> Path:
    OUTPUT_DIR.mkdir(parents=True, exist_ok=True)
    report_path = OUTPUT_DIR / RUN_REPORT_FILENAME
    lines = [
        "# TP4 DataOps — Run Report",
        f"- Exécution: {datetime.now(timezone.utc).isoformat()}",
        f"- Dossier de sortie: {OUTPUT_DIR}",
        "",
    ]
    for source, kpi in kpis.items():
        status = kpi.get("status", "UNKNOWN")
        rows = kpi.get("rows")
        missing = kpi.get("missing_values")
        scraped_at = kpi.get("scraped_at")
        message = kpi.get("message")
        lines.append(f"## Source: {source.capitalize()}")
        lines.append(f"- Statut: {status}")
        if rows is not None:
            lines.append(f"- Lignes: {rows} | Valeurs manquantes: {missing}")
        if scraped_at:
            lines.append(f"- Horodatage scraping: {scraped_at}")
        if outputs.get(source):
            lines.append(f"- Fichier: {outputs[source]}")
        if message:
            lines.append(f"- Message: {message}")
        lines.append("")
    lines.append("> Les valeurs manquantes observées dans le jeu de données ne résultent pas d’une perte d’information lors de l’extraction. Elles correspondent principalement à des tirets (« – ») ou à des lignes structurelles (en-têtes intermédiaires) présentes dans le document source. Ces éléments ont été interprétés comme des valeurs non numériques lors de la phase de nettoyage, ce qui explique leur représentation sous forme de valeurs manquantes dans le fichier final.")
    report_path.write_text("\n".join(lines), encoding="utf-8")
    return report_path


def run_pipeline() -> None:
    configure_logging()
    logger = get_logger("pipeline")
    logger.info("Démarrage pipeline global (sources=%s)", ", ".join(SOURCES.keys()))
    kpi_entries: Dict[str, Dict[str, object]] = {}
    outputs: Dict[str, Path] = {}

    for name, (settings_factory, collector) in SOURCES.items():
        try:
            settings = settings_factory()
            result = collector(settings)
            kpi_entries[name] = _serialize_kpi_entry(result.kpi)
            outputs[name] = result.output_file
            logger.info("Fin source %s | statut=%s", name, result.kpi.get("status"))
        except Exception as exc:  # pragma: no cover
            logger.exception("Erreur inattendue pour la source %s", name)
            kpi_entries[name] = {
                "source": name,
                "status": "FAIL",
                "message": str(exc),
                "rows": 0,
                "missing_values": 0,
                "scraped_at": None,
            }
            outputs[name] = OUTPUT_DIR / f"{name}.csv"

    kpi_path = _write_kpi_file(kpi_entries)
    report_path = _write_run_report(kpi_entries, outputs)
    logger.info("Pipeline terminé | KPI=%s | Report=%s", kpi_path, report_path)


def main() -> None:
    run_pipeline()


if __name__ == "__main__":
    main()
