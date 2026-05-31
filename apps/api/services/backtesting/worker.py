"""
Backtest Worker - Subprocess entry point for parallel backtesting.

Each worker runs in a separate Python process (via ProcessPoolExecutor),
providing natural isolation of all module-level globals (trade cache,
event bus, profile config, etc.) without any changes to trading logic.

Usage:
    from services.backtesting.worker import backtest_worker

    # Called by ProcessPoolExecutor in backtest_service.run_backtest()
    result_json = backtest_worker(run_config_json, verbose_stdout=True)
"""

import asyncio
import json
import logging
import os
from pathlib import Path
from typing import cast


def backtest_worker(run_config_json: str, verbose_stdout: bool = True) -> str:
    """Sync entry point for ProcessPoolExecutor.

    Bootstraps a minimal backtest environment (DB pool, event bus, subscribers,
    trading engine) and runs _run_backtest_impl in a fresh event loop.

    Args:
        run_config_json: Serialized BacktestRunConfig (model_dump_json output).
            Does not include config_settings (excluded from serialization) -
            the worker resolves it from the backtest_run record in DB.
        verbose_stdout: If True, stream full logs to stdout (solo run).
            If False, only log to per-run file (parallel run).

    Returns:
        JSON string of backtest results dict.
    """
    config_data = json.loads(run_config_json)
    run_id = str(config_data.get("backtest_run_id", "unknown"))

    _configure_worker_logging(run_id, verbose_stdout)

    return asyncio.run(_async_worker(run_config_json))


def _configure_worker_logging(run_id: str, verbose_stdout: bool) -> None:
    """Configure logging for this worker process.

    Always writes full logs to logs/backtests/{run_id}.log.
    Optionally streams to stdout based on verbose_stdout flag.
    """
    log_dir = Path("logs/backtests")
    log_dir.mkdir(parents=True, exist_ok=True)

    short_id = run_id[:8]
    fmt = logging.Formatter(f"%(asctime)s [BT-{short_id}] %(levelname)s %(message)s")

    # File handler - always active
    file_handler = logging.FileHandler(log_dir / f"{run_id}.log")
    file_handler.setLevel(logging.DEBUG)
    file_handler.setFormatter(fmt)

    root = logging.getLogger()
    # Clear any handlers from previous runs (process reuse)
    root.handlers.clear()
    root.setLevel(logging.DEBUG)
    root.addHandler(file_handler)

    if verbose_stdout:
        stream_handler = logging.StreamHandler()
        stream_handler.setLevel(logging.INFO)
        stream_handler.setFormatter(fmt)
        root.addHandler(stream_handler)


async def _async_worker(run_config_json: str) -> str:
    """Bootstrap backtest environment and run _run_backtest_impl."""
    import asyncpg

    from config.loader import load_system_config
    from domain.types import QualificationConfigDict, SystemConfigDict, TradingEngineProtocol
    from events import init_event_bus
    from schemas.backtest import BacktestRunConfig
    from schemas.trading_profiles import ProfileSettings
    from services.price_provider import DbPriceProvider
    from services.profile_config import ProfileConfigService, set_profile_config_service
    from services.trading.trade_service import TradeService
    from subscribers import register_alert_subscribers, register_subscribers

    # 1. Connect to DB
    database_url = os.environ["DATABASE_URL"]
    pool = await asyncpg.create_pool(database_url, min_size=1, max_size=3)
    assert pool is not None

    try:
        # 2. Load system config from DB + YAML + env
        system_config = await load_system_config(pool)

        # 3. Create ProfileConfigService (global singleton in this process)
        profile_config_dict: SystemConfigDict = cast(SystemConfigDict, system_config.model_dump())
        pcs = ProfileConfigService(pool, profile_config_dict)
        await pcs.load_active_profile()
        set_profile_config_service(pcs)

        # 4. Create EventBus (global singleton in this process)
        event_bus = init_event_bus()

        # 5. Create trading engine
        price_provider = DbPriceProvider(pool)
        profile_settings = await pcs.get_profile_settings()
        qualification_config = cast(
            QualificationConfigDict,
            profile_settings.qualification.model_dump(exclude={"alert_types"}),
        )
        trading_engine = TradeService(pool, system_config, price_provider, qualification_config)

        # 6. Register subscribers (skip_during_backtest handlers auto-skipped in backtest mode)
        register_subscribers(
            event_bus=event_bus,
            get_trading_engine=lambda: trading_engine,
            get_db_pool=lambda: pool,
            get_profile_config_service=lambda: pcs,
        )
        register_alert_subscribers(
            event_bus=event_bus,
            get_db_pool=lambda: pool,
            get_profile_config_service=lambda: pcs,
            get_trading_engine=lambda: trading_engine,
            get_price_provider=lambda: price_provider,
        )

        # HTFMR mechanism — turns replayed LRCTAG / HTFPVTSWP alerts into
        # trades via the synthetic-zone state machine on replayed prices.
        from subscribers.htfmr_subscriber import register_htfmr_subscriber

        register_htfmr_subscriber(
            event_bus=event_bus,
            get_db_pool=lambda: pool,
            get_profile_config_service=lambda: pcs,
        )

        # 7. Deserialize run config
        run_config = BacktestRunConfig.model_validate_json(run_config_json)

        # 8. Resolve config_settings from backtest_run record in DB.
        # The router creates the run record with config_snapshot before dispatching.
        # config_settings is exclude=True on BacktestRunConfig so it's not in the JSON.
        if run_config.backtest_run_id:
            from repositories.backtest_runs import BacktestRunRepository

            run_repo = BacktestRunRepository(pool)
            run_record = await run_repo.get_by_id(run_config.backtest_run_id)
            if run_record and run_record.get("config_snapshot"):
                snapshot = run_record["config_snapshot"]
                if isinstance(snapshot, str):
                    snapshot = json.loads(snapshot)
                assert isinstance(snapshot, dict)
                # Strip metadata keys (e.g. _settings_override) added by the router
                # for UI re-display — not part of ProfileSettings schema
                snapshot = {k: v for k, v in snapshot.items() if not k.startswith("_")}
                run_config.config_settings = ProfileSettings.model_validate(snapshot)

        # 9. Run the backtest (identical to in-process execution)
        from services.backtesting.backtest_service import _run_backtest_impl

        config_dict = cast(SystemConfigDict, system_config.model_dump())
        engine = cast(TradingEngineProtocol, trading_engine)
        result = await _run_backtest_impl(run_config, pool, engine, config_dict)

        return json.dumps(result, default=str)
    finally:
        await pool.close()
