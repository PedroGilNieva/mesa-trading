"""API pública de solo lectura. No hay ningún endpoint que cambie la mesa."""

from __future__ import annotations

import json
import os
from datetime import datetime, timezone
from pathlib import Path

from fastapi import FastAPI, HTTPException
from fastapi.responses import HTMLResponse, JSONResponse

from decimal import Decimal

from mesa_trading.config import default_desk_path, load_desk
from mesa_trading.policy.decide import load_policy
from mesa_trading.reports.costos import RESUMEN_KEY, book_cost_view
from mesa_trading.reports.decisions import cached_decision_report
from mesa_trading.sombra.reporte import vista_estado
from mesa_trading.storage import DataRoot, data_root_from_env


def create_app(root: DataRoot | None = None, desk_path: Path | None = None) -> FastAPI:
    app = FastAPI(title="mesa-trading", docs_url=None, redoc_url=None)
    store = root or data_root_from_env()
    config = load_desk(desk_path or default_desk_path())

    @app.get("/health")
    def health() -> dict:
        return {
            "status": "ok",
            "app": "mesa-trading",
            "broker": "simulado",
            "modos": {name: bot.mode for name, bot in config.bots.items()},
            "version": os.environ.get("MESA_GIT_SHA", "dev"),
        }

    @app.get("/estado")
    def estado() -> dict:
        # Un solo objeto. Listar logs/ y abrir cada jsonl deja la petición por
        # encima de 20s en cuanto hay unos cientos de ciclos.
        book = _json(store, "book/state.json")
        state = (book or {}).get("state") or {}
        position = state.get("position")
        unrealized, equity = _mark_to_market(state)
        return {
            "ultimo_ciclo": state.get("last_cycle_id"),
            "ultimo_ciclo_en": state.get("last_cycle_at"),
            "libro_principal": {
                "estado": "apagado" if not any(config.bots[b].enabled for b in ("gambler", "house", "spy")) else "activo",
                "apagados": [b for b in ("gambler", "house") if not config.bots[b].enabled],
                "nota": "NO-GO final (2026-12-23): house y gambler no abren posiciones; solo corre la sombra tendencia.",
            },
            "operaciones_cerradas": state.get("closed_trades", 0),
            "pnl_realizado_usd": state.get("realized_pnl_usd", "0"),
            "pnl_no_realizado_usd": unrealized,
            "equity_usd": equity,
            "pnl_dia_usd": state.get("day_realized_pnl_usd", "0"),
            "comisiones_usd": state.get("fees_usd", "0"),
            "deslizamiento_usd": state.get("slippage_usd", "0"),
            "gas_usd": state.get("gas_usd", "0"),
            # Bruto vs. neto (#26). acumulado_libro es en vivo; lo demás es del último reporte.
            "costos": _costos(store, state, config),
            "ultimos_fills": state.get("recent_fills") or [],
            "posicion_abierta": position,
            "resting_order": state.get("resting_order"),
            "vetos_activos": {
                "halted_until": state.get("halted_until"),
                "halt_rule": state.get("halt_rule"),
            },
            # Carry y tendencia en papel (#31). Libro aparte; un objeto: sombra/resumen.json.
            "sombra": vista_estado(store),
            "broker": "simulado",
        }

    @app.get("/decisiones/hoy")
    def decisiones_hoy():
        # Un día de bitácora, no el bucket entero. /estado sigue leyendo solo el libro.
        return JSONResponse(cached_decision_report(store, datetime.now(timezone.utc), load_policy()))

    @app.get("/reportes", response_class=HTMLResponse)
    def reportes() -> str:
        index = _json(store, "reportes/ultimo.json")
        if not index:
            return "<html><body><p>Aún no hay reporte. El dinero de esta mesa es simulado.</p></body></html>"
        daily = store.read_text(index["diario"]["md"]) or ""
        cal = store.read_text(index["calibracion"]["md"]) or ""
        body = (
            "<html><head><meta charset='utf-8'><title>Reportes mesa-trading</title></head><body>"
            f"<pre>{_escape(daily)}</pre><hr><pre>{_escape(cal)}</pre>"
            "<p>Powered by CoinGecko. Esto no es asesoría financiera.</p></body></html>"
        )
        return body

    @app.get("/reportes/ultimo.json")
    def ultimo():
        payload = _json(store, "reportes/ultimo.json")
        if payload is None:
            raise HTTPException(status_code=404, detail="sin reporte")
        return JSONResponse(payload)

    @app.get("/reportes/diario/{fecha}.json")
    def diario(fecha: str):
        return _report(store, f"reportes/diario/{fecha}.json")

    @app.get("/reportes/calibracion/{fecha}.json")
    def calibracion(fecha: str):
        return _report(store, f"reportes/calibracion/{fecha}.json")

    return app


def _costos(store: DataRoot, state: dict, config) -> dict:
    resumen = _json(store, RESUMEN_KEY) or {}
    return {
        "acumulado_libro": book_cost_view(state, config),
        "actualizado_en": resumen.get("actualizado_en"),
        "ventana_24h": resumen.get("ventana_24h"),
        "por_dia_cdmx": resumen.get("por_dia_cdmx"),
        "acumulado": resumen.get("acumulado"),
        # Comisiones por tipo de mercado (dex / perps), del último reporte (#29).
        # En vivo, desde #29: acumulado_libro.por_tipo_mercado.
        "por_tipo_mercado": resumen.get("por_tipo_mercado"),
        "recalculo_tabla_actual": resumen.get("recalculo_tabla_actual"),
        "modelo_comisiones": resumen.get("modelo_comisiones"),
    }


def _mark_to_market(state: dict) -> tuple[str, str]:
    cash = Decimal(str(state.get("cash_usd") or "0"))
    position = state.get("position") or None
    if not position:
        return "0", format(cash, "f")
    entry = Decimal(str(position.get("entry_price") or "0"))
    qty = Decimal(str(position.get("qty") or "0"))
    prices = state.get("last_prices") or {}
    raw = prices.get(position.get("market"))
    mark = Decimal(str(raw)) if raw is not None else entry
    if position.get("side") == "short":
        unrealized = (entry - mark) * qty
        equity = cash + Decimal(str(position.get("notional_usd") or "0")) + unrealized
    else:
        unrealized = (mark - entry) * qty
        equity = cash + qty * mark
    return format(unrealized, "f"), format(equity, "f")


def _report(store: DataRoot, key: str):
    payload = _json(store, key)
    if payload is None:
        raise HTTPException(status_code=404, detail="no encontrado")
    return JSONResponse(payload)


def _json(store: DataRoot, key: str) -> dict | None:
    text = store.read_text(key)
    if text is None:
        return None
    return json.loads(text)


def _escape(text: str) -> str:
    return text.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")


app = create_app()
