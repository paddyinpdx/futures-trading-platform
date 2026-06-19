"""
Pydantic models for backtest endpoints.
"""

from datetime import date as DateType, datetime
from typing import TYPE_CHECKING, Any, Literal, Optional
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, model_validator

from schemas.responses import DataHealthResponse

if TYPE_CHECKING:
    from services.data_availability import BacktestAvailabilityReport


class DateRange(BaseModel):
    """Date range for multi-day backtests."""

    start: DateType
    end: DateType

    @model_validator(mode="after")
    def validate_range(self) -> "DateRange":
        """Ensure start is before or equal to end."""
        if self.start > self.end:
            raise ValueError("start date must be before or equal to end date")
        return self


class BacktestRequest(BaseModel):
    """Request to run a backtest.

    Requires either 'date' or 'date_range', and a valid trading profile
    (either specified by name or the active profile).
    """

    # Date selection - one is required
    date: Optional[DateType] = Field(
        default=None,
        description="Single date to backtest (YYYY-MM-DD). Required if date_range not provided.",
    )
    date_range: Optional[DateRange] = Field(
        default=None,
        description="Date range for multi-day backtest. Required if date not provided.",
    )

    # Profile selection - profile must exist and have position.ticker configured
    profile_name: Optional[str] = Field(
        default=None,
        description="Name of trading profile to use. Falls back to active profile if not specified.",
    )
    settings_override: Optional[dict[str, Any]] = Field(
        default=None,
        description="Custom settings to override profile settings.",
    )

    # Convenience parameter to override just the qualification settings
    trade_alert_qualification: Optional[dict[str, Any]] = Field(
        default=None,
        description="Override trade alert qualification config (merged into qualification).",
    )

    # Deprecated trade parameters - values come from profile.position
    ticker: Optional[str] = Field(
        default=None,
        description="DEPRECATED: Ignored. Ticker comes from profile.position.ticker.",
    )
    quantity: Optional[int] = Field(
        default=None,
        ge=1,
        le=100,
        description="DEPRECATED: Ignored. Quantity comes from profile.position.quantity.",
    )

    # Grouping for parallel runs
    group_id: Optional[UUID] = Field(
        default=None,
        description="UUID to group parallel backtest runs launched together.",
    )

    # Run options
    skip_data_check: bool = Field(
        default=False,
        description="Skip data availability check. Use if you know data exists.",
    )

    # Rare override — defaults to 'backfill' which is the production analysis mode.
    # Set to 'live' to replay live-received alerts instead (e.g. to compare what
    # production actually saw vs what backfill reproduces for a session). The two
    # are mutually exclusive — a single BT run must not mix sources.
    alert_origin: Literal["backfill", "live"] = Field(
        default="backfill",
        description="Replay 'backfill' (default) or 'live' alerts. Rare override.",
    )

    # Escape hatch for the EMATAG prime staleness guard. When the primed EMATAG
    # set is stale/missing for a backfill run, POST /backtest returns 409; set this
    # to run anyway against the existing (stale) batch — a deliberate A/B. Does NOT
    # resolve the breadcrumb. See plans/ematag-backtest-prime-guard.md.
    force_stale_ematag: bool = Field(
        default=False,
        description="Run a backfill backtest despite a stale/missing EMATAG prime (deliberate A/B).",
    )

    @model_validator(mode="after")
    def validate_date_params(self) -> "BacktestRequest":
        """Ensure date and date_range are mutually exclusive."""
        if self.date and self.date_range:
            raise ValueError("Cannot specify both 'date' and 'date_range'")
        return self


# === Internal Models (used by backtester, not exposed via API) ===


class PositionConfig(BaseModel):
    """Position configuration from trading profile."""

    ticker: str = Field(description="Ticker to trade (e.g., MES)")
    quantity: int = Field(default=1, ge=1, description="Contracts per trade")


class BacktestRunConfig(BaseModel):
    """Validated configuration for running a backtest.

    This is the internal model passed to the backtester after all validation
    and profile resolution has been completed by the router. No fallbacks
    are needed in the backtester - all required values are present.
    """

    model_config = ConfigDict(arbitrary_types_allowed=True)

    # Date range (always present - validated by router)
    date_start: DateType
    date_end: DateType

    # Profile info
    profile_name: str

    # Position config (from profile.position)
    # Trade alerts must come from this same ticker
    position: PositionConfig

    # Qualification rules (from profile.qualification)
    qualification: dict[str, Any] = Field(default_factory=dict)

    # Run tracking
    backtest_run_id: Optional[UUID] = None

    # Performance optimizations
    skip_qualification: bool = Field(
        default=False,
        description="Skip full qualification pipeline (auto-set for multi-day runs)",
    )
    config_settings: Optional[Any] = Field(
        default=None,
        description="Pre-resolved ProfileSettings to cache for subscribers",
        exclude=True,
    )

    # Alert-source selector for replay. See AlertRepository.get_trade_alerts_for_backtest
    # for full semantics. Default is "backfill" — replay only CSV-backfill-inserted
    # rows, ignoring any soft-replaced live rows. "live" replays only live-received
    # rows (including soft-replaced ones). The two modes are mutually exclusive by
    # design — a single BT run must not mix backfill and live alerts for the same
    # window, because that would double-count.
    alert_origin: Literal["backfill", "live"] = Field(
        default="backfill",
        description="Which alert source to replay: 'backfill' (default) or 'live'",
    )


# === Response Models ===


class BacktestRunResponse(BaseModel):
    """Response model for a backtest run.

    Stats are computed on-the-fly from trades table via /runs/{run_id}/daily-stats.
    Summary is persisted at completion for instant page loads.
    """

    id: UUID
    profile_name: Optional[str] = None
    config_snapshot: dict[str, Any]
    date_range_start: DateType
    date_range_end: DateType
    ticker: str
    quantity: int
    status: str
    started_at: datetime
    completed_at: Optional[datetime]
    error_message: Optional[str]
    data_availability: Optional[dict[str, Any]] = None
    summary: Optional[dict[str, Any]] = None
    group_id: Optional[UUID] = None


class BacktestRunListResponse(BaseModel):
    """List of backtest runs."""

    runs: list[BacktestRunResponse]
    total: int


class BacktestDailyResult(BaseModel):
    """Results for a single day in a backtest."""

    date: str = Field(description="Date (YYYY-MM-DD)")
    trades: int = Field(description="Number of trades")
    wins: int = Field(description="Number of winning trades")
    losses: int = Field(description="Number of losing trades")
    pnl_dollars: float = Field(description="P&L in dollars")
    points: float = Field(default=0, description="Total points")
    alerts_processed: int = Field(default=0, description="Number of alerts processed")
    win_rate: float = Field(default=0, description="Win rate percentage")
    tag_analysis: dict[str, Any] = Field(
        default_factory=dict, description="Tag performance breakdown"
    )
    exit_breakdown: dict[str, int] = Field(default_factory=dict, description="Exit type breakdown")

    class Config:
        extra = "allow"


class PriceGapDetail(BaseModel):
    """A significant gap (>30s) in price data."""

    start: str = Field(description="Gap start time (HH:MM:SS PT)")
    end: str = Field(description="Gap end time (HH:MM:SS PT)")
    duration: str = Field(description="Gap duration (e.g. '150s')")
    missing_points: int = Field(
        description="Number of missing price points (at backtest granularity)"
    )
    trades_open: list[str] = Field(
        default_factory=list,
        description="Trades open during this gap (e.g., 'long @ 5942.50')",
    )


class PriceCoverageDay(BaseModel):
    """Price data coverage summary for a single backtest day."""

    date: str = Field(description="Date (YYYY-MM-DD)")
    expected_points: int = Field(
        description="Total expected price points (at backtest granularity)"
    )
    covered_points: int = Field(description="Number of price points present")
    coverage_pct: float = Field(description="Coverage percentage")
    check_range: str = Field(description="Time range checked (e.g. '06:30–13:00 PT')")
    significant_gaps: list[PriceGapDetail] = Field(
        default_factory=list, description="Gaps > 30 seconds"
    )
    minor_gap_count: int = Field(default=0, description="Number of gaps <= 30 seconds")
    minor_missing_points: int = Field(default=0, description="Points missing from minor gaps")


class ContextDataDay(BaseModel):
    """Context data quality for a single backtest day.

    Reuses DataHealthResponse — same model as the live Levels Data health indicator.
    """

    date: str = Field(description="Date (YYYY-MM-DD)")
    overall_status: str = Field(description="ok, warning, degraded, or error")
    levels: dict[str, DataHealthResponse] = Field(description="Per-source level availability")
    conditions: DataHealthResponse = Field(description="Market conditions status")
    zones: DataHealthResponse = Field(description="FVG zones status")


class BacktestResultResponse(BaseModel):
    """Response from POST /backtest.

    Includes inline summary stats computed from cache before DB flush,
    so the frontend can display results immediately without waiting for
    the flush or fetching from /trades/stats.
    """

    run_id: Optional[str] = Field(default=None, description="ID of saved run")
    date_range_start: Optional[str] = Field(default=None, description="Start date (YYYY-MM-DD)")
    date_range_end: Optional[str] = Field(default=None, description="End date (YYYY-MM-DD)")
    status: str = Field(default="completed", description="Run status: completed, failed, cancelled")
    duration_ms: Optional[int] = Field(
        default=None, description="Time taken to run in milliseconds"
    )
    error: Optional[str] = Field(default=None, description="Error message if backtest failed")
    summary: Optional[dict[str, Any]] = Field(
        default=None,
        description="Inline trade stats computed from cache (total_trades, wins, losses, "
        "win_rate, total_pnl_dollars, total_points, exit_breakdown, source_breakdown, "
        "source_performance, tag_analysis, time_of_day_analysis, daily_results)",
    )
    price_coverage: list[PriceCoverageDay] = Field(
        default_factory=list, description="Price data coverage per day"
    )
    context_data: list[ContextDataDay] = Field(
        default_factory=list, description="Context data quality per day"
    )

    class Config:
        extra = "allow"


class BacktestTradeItem(BaseModel):
    """A trade from a backtest run."""

    id: UUID = Field(description="Trade UUID")
    ticker: str = Field(description="Ticker symbol")
    direction: str = Field(description="Trade direction (long/short)")
    entry_price: float = Field(description="Entry underlying price")
    exit_price: Optional[float] = Field(default=None, description="Exit underlying price")
    pnl_dollars: Optional[float] = Field(default=None, description="P&L in dollars")
    pnl_pct: Optional[float] = Field(default=None, description="P&L percentage")
    exit_reason: Optional[str] = Field(default=None, description="Reason for exit")
    opened_at: datetime = Field(description="Trade open timestamp")
    closed_at: Optional[datetime] = Field(default=None, description="Trade close timestamp")

    # Position sizing
    quantity: Optional[int] = Field(default=None, description="Number of contracts/shares")

    # Trade parameters
    tags: Optional[str] = Field(default=None, description="Trade tags")
    trading_account: Optional[str] = Field(default=None, description="Trading account")

    class Config:
        extra = "allow"


class DataGapItem(BaseModel):
    """A data gap detected during gap analysis."""

    type: Optional[str] = Field(default=None, description="Gap type (alerts, prices, levels, etc.)")
    severity: Optional[str] = Field(
        default=None, description="Severity level (critical, warning, info)"
    )
    date: Optional[str] = Field(default=None, description="Affected date")
    message: Optional[str] = Field(default=None, description="Gap description")

    class Config:
        extra = "allow"


# === Data Availability Check ===


class DataRequirementResponse(BaseModel):
    """A single data requirement and its availability status."""

    data_type: str = Field(description="Type: prices, levels, zones, trade_alerts")
    ticker: str = Field(description="Ticker symbol")
    name: Optional[str] = Field(default=None, description="Level name if applicable")
    status: str = Field(description="ok, partial, or missing")
    coverage_pct: float = Field(default=0, description="Percentage of expected data available")
    available: int = Field(default=0, description="Number of data points available")
    expected: int = Field(default=0, description="Number of data points expected")
    priority: str = Field(description="Trade Alerts, Position, Exit Conditions")
    details: str = Field(default="", description="Human-readable details about availability")
    proximity_threshold: Optional[int] = Field(
        default=None, description="Max distance (points) for zones to be considered relevant"
    )


class DataAvailabilityResponse(BaseModel):
    """Response from GET /backtest/check-availability."""

    profile_name: str = Field(description="Name of the profile checked")
    start_date: str = Field(description="Start date (YYYY-MM-DD)")
    end_date: str = Field(description="End date (YYYY-MM-DD)")
    can_proceed: bool = Field(description="Whether backtest can run with available data")
    has_gaps: bool = Field(description="Whether data has gaps (but can still run)")
    summary: str = Field(description="Human-readable summary of availability")
    requirements: list[DataRequirementResponse] = Field(
        default_factory=list, description="Detailed requirements and their status"
    )

    class Config:
        json_schema_extra = {
            "example": {
                "profile_name": "BACKTEST",
                "start_date": "2026-01-15",
                "end_date": "2026-01-20",
                "can_proceed": True,
                "has_gaps": False,
                "summary": "Data Availability Report: BACKTEST\nDate range: 2026-01-15 to 2026-01-20",
                "requirements": [
                    {
                        "data_type": "trade_alerts",
                        "ticker": "MES",
                        "name": None,
                        "status": "ok",
                        "coverage_pct": 100.0,
                        "available": 12,
                        "expected": 4,
                        "priority": "Trade Alerts",
                        "details": "12 usable of 15 total",
                    },
                    {
                        "data_type": "levels",
                        "ticker": "MES",
                        "name": "KDL",
                        "status": "ok",
                        "coverage_pct": 100.0,
                        "available": 5,
                        "expected": 5,
                        "priority": "Exit Conditions",
                        "details": "5/5 levels",
                    },
                    {
                        "data_type": "zones",
                        "ticker": "MES",
                        "name": None,
                        "status": "ok",
                        "coverage_pct": 100.0,
                        "available": 8,
                        "expected": 25,
                        "priority": "Exit Conditions",
                        "details": "8 of 25 zones within 300 pts",
                        "proximity_threshold": 300,
                    },
                ],
            }
        }

    @classmethod
    def from_report(cls, report: "BacktestAvailabilityReport") -> "DataAvailabilityResponse":
        """Convert from service dataclass to response model."""
        from services.data_availability import DataType, Priority, ZONE_PROXIMITY_THRESHOLD

        requirements = []
        for r in report.results:
            # Add proximity_threshold for zones requirements
            proximity = (
                ZONE_PROXIMITY_THRESHOLD if r.requirement.data_type == DataType.ZONES else None
            )
            requirements.append(
                DataRequirementResponse(
                    data_type=r.requirement.data_type.value,
                    ticker=r.requirement.ticker,
                    name=r.requirement.name,
                    status=r.status.value,
                    coverage_pct=r.coverage_pct,
                    available=r.available,
                    expected=r.expected,
                    priority=Priority.label(r.requirement.priority),
                    details=r.details,
                    proximity_threshold=proximity,
                )
            )

        return cls(
            profile_name=report.profile_name,
            start_date=str(report.date_range[0]),
            end_date=str(report.date_range[1]),
            can_proceed=report.can_proceed,
            has_gaps=report.has_gaps,
            summary=report.summary,
            requirements=requirements,
        )
