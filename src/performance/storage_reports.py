from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from decimal import (
    Context,
    Decimal,
    DivisionByZero,
    InvalidOperation,
    MAX_EMAX,
    MIN_EMIN,
    Overflow,
    ROUND_HALF_EVEN,
    localcontext,
)
import json
import math
import os
from typing import Any, Iterable

from src.storage.sqlite_store import SQLiteStore


_AMOUNT_BASIS = "stored_trade_outcome_fields"


@dataclass(frozen=True)
class ReportArtifacts:
    json_path: str
    text_path: str


def generate_reports_from_storage(
    store: SQLiteStore,
    run_id: str,
    report_type: str,
    *,
    output_dir: str = "output/reports",
) -> ReportArtifacts:
    report_type = report_type.lower()
    if report_type not in {"daily", "weekly", "cumulative"}:
        raise ValueError(f"Unsupported report type: {report_type}")

    run = store.fetch_run(run_id)
    run_started = (run or {}).get("started_at_utc") or (run or {}).get("started_at")
    run_date = _run_date_label(run_started)
    output_base = os.path.join(
        output_dir,
        f"{report_type}_{run_date}_run_{run_id}",
    )
    os.makedirs(output_dir, exist_ok=True)

    trades = _normalize_trade_outcomes(store.fetch_trade_outcomes(run_id))
    latest_snapshot = _latest_snapshot(store.fetch_performance_snapshots(run_id))

    summary = _summarize_trades(trades)
    payload: dict[str, Any] = {
        "run_id": run_id,
        "report_type": report_type,
        "generated_from": "storage",
        "amount_basis": _AMOUNT_BASIS,
        "as_of": run_started,
        "summary": summary,
        "by_strategy": _build_buckets(trades, "strategy_name"),
        "by_trader_type": _build_buckets(trades, "trader_type"),
        "exit_category_distribution": _exit_category_distribution(latest_snapshot),
        "rule_adherence": _rule_adherence(latest_snapshot),
    }

    if report_type in {"daily", "weekly"}:
        payload["periods"] = _grouped_report(trades, report_type)

    json_path = f"{output_base}.json"
    text_path = f"{output_base}.txt"
    with open(json_path, "w", encoding="utf-8") as handle:
        handle.write(json.dumps(payload, ensure_ascii=False, sort_keys=True))
    with open(text_path, "w", encoding="utf-8") as handle:
        handle.write(_format_summary_text(report_type.upper(), summary))
    return ReportArtifacts(json_path=json_path, text_path=text_path)


def _run_date_label(run_started: str | None) -> str:
    if not run_started:
        return "unknown"
    try:
        return datetime.fromisoformat(run_started).date().isoformat()
    except ValueError:
        return "unknown"


def _normalize_trade_outcomes(rows: Iterable[dict[str, Any]]) -> list[dict[str, Any]]:
    trades: list[dict[str, Any]] = []
    for row in rows:
        trades.append(
            {
                "symbol": row.get("symbol") or "UNKNOWN",
                "trader_type": row.get("trader_type") or "UNKNOWN",
                "strategy_name": row.get("strategy_name") or "UNKNOWN",
                "gross_realised_pnl": _finite_amount(row.get("gross_realised_pnl")),
                "commission": _finite_amount(row.get("commission")),
                "net_realised_pnl": _finite_amount(row.get("net_realised_pnl")),
                "outcome": row.get("outcome") or "UNKNOWN",
                "closed_at": row.get("closed_at"),
            }
        )
    return trades


def _finite_amount(value: object) -> float | None:
    if isinstance(value, bool):
        return None
    try:
        amount = float(value)
    except (TypeError, ValueError, OverflowError):
        return None
    return amount if math.isfinite(amount) else None


def _latest_snapshot(rows: Iterable[dict[str, Any]]) -> dict[str, Any] | None:
    snapshots = list(rows)
    if not snapshots:
        return None
    latest = snapshots[-1]
    payload_json = latest.get("payload_json")
    if not payload_json:
        return None
    try:
        return json.loads(payload_json)
    except json.JSONDecodeError:
        return None


def _after_costs(trades: list[dict[str, Any]], net_total: float | None) -> dict[str, Any] | None:
    """Only compare complete stored amounts. Net already includes commission."""
    if not trades or net_total is None:
        return None
    winners, losers = [], []
    to_loss = to_flat = 0
    for trade in trades:
        gross, fee, net = (trade[k] for k in ("gross_realised_pnl", "commission", "net_realised_pnl"))
        if gross is None or fee is None or net is None:
            return None
        # The trade outcome factory rounds USD net to cents after sub-cent fees.
        amounts = tuple(Decimal(str(value)) for value in (gross, fee, net))
        # Decimal operations inherit ambient process precision. Cover the full
        # aligned coefficient span so identical stored rows reconcile the same
        # way regardless of unrelated callers' Decimal context.
        least_exponent = min(value.as_tuple().exponent for value in amounts)
        greatest_adjusted = max(value.adjusted() for value in amounts)
        reconciliation_context = Context(
            prec=max(28, greatest_adjusted - least_exponent + 4),
            rounding=ROUND_HALF_EVEN,
            Emin=MIN_EMIN,
            Emax=MAX_EMAX,
            capitals=1,
            clamp=0,
            traps=[InvalidOperation, DivisionByZero, Overflow],
        )
        with localcontext(reconciliation_context):
            difference = abs(amounts[0] - amounts[1] - amounts[2])
        if difference > Decimal("0.005"):
            return None
        if net > 0:
            winners.append(net)
        elif net < 0:
            losers.append(net)
            if gross > 0 and fee > 0:
                to_loss += 1
        elif gross > 0 and fee > 0:
            to_flat += 1
    return {
        "win_rate": len(winners) / len(trades),
        "average_winner": _finite_amount(sum(winners) / len(winners)) if winners else None,
        "average_loser": _finite_amount(sum(losers) / len(losers)) if losers else None,
        "expectancy": net_total / len(trades),
        "gross_winners_to_loss": to_loss,
        "gross_winners_to_flat": to_flat,
    }


def _summarize_trades(trades: list[dict[str, Any]]) -> dict[str, Any]:
    total = len(trades)
    wins = sum(1 for trade in trades if trade.get("outcome") == "WIN")
    losses = sum(1 for trade in trades if trade.get("outcome") == "LOSS")
    flats = sum(1 for trade in trades if trade.get("outcome") == "FLAT")

    gross_amounts = [trade["gross_realised_pnl"] for trade in trades if trade["gross_realised_pnl"] is not None]
    commissions = [trade["commission"] for trade in trades if trade["commission"] is not None]
    recorded_net = [trade for trade in trades if trade["net_realised_pnl"] is not None]
    net_amounts = [trade["net_realised_pnl"] for trade in recorded_net if trade["commission"] is not None]

    def complete_total(amounts: list[float]) -> float | None:
        return _finite_amount(sum(amounts, 0.0)) if len(amounts) == total else None

    net_pnl = complete_total(net_amounts)
    return {
        "total_trades": total,
        "wins": wins,
        "losses": losses,
        "flats": flats,
        "win_rate": wins / total if total else 0.0,
        "gross_pnl": complete_total(gross_amounts),
        "total_commissions": complete_total(commissions),
        "net_pnl": net_pnl,
        "after_costs": _after_costs(trades, net_pnl),
        "avg_pnl_per_trade": None if net_pnl is None else net_pnl / max(total, 1),
        "amount_coverage": {
            "gross": len(gross_amounts),
            "commission": len(commissions),
            "net_recorded": len(recorded_net),
            "net_with_commission": len(net_amounts),
        },
    }


def _build_buckets(trades: list[dict[str, Any]], key: str) -> dict[str, dict[str, Any]]:
    buckets: dict[str, list[dict[str, Any]]] = {}
    for trade in trades:
        buckets.setdefault(trade.get(key, "UNKNOWN"), []).append(trade)
    return {bucket: _summarize_trades(rows) for bucket, rows in buckets.items()}


def _grouped_report(trades: list[dict[str, Any]], period: str) -> dict[str, dict[str, Any]]:
    grouped: dict[str, list[dict[str, Any]]] = {}
    for trade in trades:
        timestamp = trade.get("closed_at")
        if not timestamp:
            continue
        try:
            trade_dt = datetime.fromisoformat(timestamp)
        except ValueError:
            continue
        if period == "daily":
            key = trade_dt.date().isoformat()
        else:
            iso_year, iso_week, _ = trade_dt.isocalendar()
            key = f"{iso_year}-W{iso_week:02d}"
        grouped.setdefault(key, []).append(trade)
    report: dict[str, dict[str, Any]] = {}
    for key, group_trades in sorted(grouped.items()):
        summary = _summarize_trades(group_trades)
        report[key] = {
            "summary": summary,
            "summary_text": _format_summary_text(key, summary),
        }
    return report


def _format_summary_text(label: str, summary: dict[str, Any]) -> str:
    net = summary["net_pnl"]
    average = summary["avg_pnl_per_trade"]
    net_label = "UNKNOWN" if net is None else f"{net:.2f}"
    average_label = "UNKNOWN" if average is None else f"{average:.2f}"
    total = summary["total_trades"]
    coverage = summary["amount_coverage"]
    return (
        f"{label} | total={total} "
        f"wins={summary['wins']} losses={summary['losses']} "
        f"flats={summary['flats']} win_rate={summary['win_rate']:.2f} "
        f"net_pnl={net_label} avg_pnl={average_label} net_coverage={coverage['net_with_commission']}/{total} "
        f"gross_coverage={coverage['gross']}/{total} commission_coverage={coverage['commission']}/{total} "
        f"amount_basis={_AMOUNT_BASIS}"
    )


def _exit_category_distribution(snapshot: dict[str, Any] | None) -> dict[str, int]:
    if not snapshot:
        return {}
    outcomes = snapshot.get("trade_outcomes")
    if not isinstance(outcomes, list):
        return {}
    distribution: dict[str, int] = {}
    for trade in outcomes:
        if not isinstance(trade, dict):
            continue
        category = trade.get("exit_category", "UNKNOWN")
        distribution[category] = distribution.get(category, 0) + 1
    return distribution


def _rule_adherence(snapshot: dict[str, Any] | None) -> dict[str, Any]:
    if not snapshot:
        return {}
    rule_adherence = snapshot.get("rule_adherence")
    return rule_adherence if isinstance(rule_adherence, dict) else {}
