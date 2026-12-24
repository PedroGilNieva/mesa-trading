from datetime import datetime, timezone

from mesa_trading.config import load_desk, repo_root
from mesa_trading.loop.cycle import _entry_bots
from mesa_trading.policy.decide import load_policy, policy_counts_as_evidence
from mesa_trading.reports.build import (
    build_calibration,
    build_daily,
    evidence_snapshot,
    render_daily_md,
    _copy_period,
)
from mesa_trading.config import load_promotion
from tests.helpers import make_env, ScriptedJudge, connector_for, bullish, T0

NOW = datetime(2026, 12, 24, 12, tzinfo=timezone.utc)


def _real_desk():
    return load_desk(repo_root() / "config" / "desk.yaml")


def test_house_and_gambler_are_off_in_the_shipped_config():
    config = _real_desk()
    assert config.bots["house"].enabled is False
    assert config.bots["gambler"].enabled is False
    assert config.bots["spy"].enabled is False
    assert config.sombra.tendencia.enabled is True
    assert config.real_money.enabled is False


def test_cycle_has_no_entry_bots_when_off():
    class Env:
        config = _real_desk()

    assert _entry_bots(Env()) == []


def test_daily_report_says_main_book_is_off_and_has_no_filter_alerts():
    config = _real_desk()
    events = [
        {
            "event_type": "CycleFinished",
            "occurred_at": "2026-12-24T11:00:00.000000Z",
            "bot": "",
            "mode": "shadow",
            "payload": {"funnel_reached": {"riesgo": 80}, "funnel_rejected": {}},
            "correlation_id": "x",
            "event_id": "e",
        }
    ]
    report = build_daily(events, config, NOW)
    assert report["libro_principal"]["estado"] == "apagado"
    assert not any(a.startswith("filtro_mudo") for a in report["alertas"])
    assert "APAGADO" in render_daily_md(report)


def test_v3_counts_as_evidence_even_with_a_stale_false_flag():
    assert policy_counts_as_evidence(load_policy()) is True
    stale = _copy_period({"threshold_version": 3, "cuenta_como_evidencia": False, "cierres": 541, "drawdown_usd": "270"})
    assert stale["cuenta_como_evidencia"] is True
    snap = evidence_snapshot({"periodos": {"3": {"threshold_version": 3, "cuenta_como_evidencia": False, "cierres": 541, "drawdown_usd": "270", "pnl_usd": "-269"}}})
    assert snap["cuenta_como_evidencia"] is True
    assert snap["cierres"] == 541
