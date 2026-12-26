# Display strings intentionally use full-width Chinese punctuation.
# ruff: noqa: RUF001
"""Public chart strategy catalog and dispatch. Register an adapter, not a new route."""

from collections.abc import Callable
from copy import deepcopy
from dataclasses import dataclass, replace
from typing import Literal, NotRequired, TypedDict

import pandas as pd

from freqtrade.rpc.quant_overlay import build_quant_5m_overlay
from freqtrade.rpc.strategy_replay import paper_4h_overlay, rule_overlay, trade_overlay
from freqtrade.rpc.study_receipt import study_overlay
from freqtrade.rpc.trend_replay import trend_overlay
from freqtrade.rpc.weekly_study_receipt import weekly_overlay
from freqtrade.strategy.chan_structure import LOWER
from freqtrade.strategy.swing_5m_core import CostTier


class ChartControl(TypedDict):
    id: str
    label: str
    default: bool
    group: NotRequired[str]


class ChartMarker(TypedDict):
    id: str
    time: int  # UTC Unix seconds (all chart and transaction time fields).
    price: float
    kind: str
    side: Literal["long", "short"]
    label: str
    control: NotRequired[str]
    trade_id: NotRequired[str]
    # Position side remains long/short for compatibility; order_side is the actual action.
    order_side: NotRequired[Literal["buy", "sell"]]
    order_status: NotRequired[Literal["filled", "vetoed", "pending"]]
    order_type: NotRequired[Literal["limit", "market"]]
    limit_price: NotRequired[float]


class ChartLine(TypedDict):
    id: str
    start_time: int
    end_time: int
    start_price: float
    end_price: float
    control: NotRequired[str]
    trade_id: NotRequired[str]
    selected_only: NotRequired[bool]
    dash: NotRequired[bool]
    color: NotRequired[str]
    label: NotRequired[str]


class ChartZone(TypedDict):
    id: str
    start_time: int
    end_time: int
    low: float
    high: float
    control: NotRequired[str]
    label: NotRequired[str]
    color: NotRequired[str]


class ChartTrade(TypedDict):
    id: str
    side: Literal["long", "short"]
    entry_time: int
    exit_time: int
    entry_price: float
    exit_price: float
    exit_reason: str
    pnl_pct: float  # percentage points; trade return, not portfolio return
    entry_order_type: NotRequired[Literal["limit", "market"]]
    entry_limit_price: NotRequired[float]
    exit_order_type: NotRequired[Literal["limit", "market"]]
    exit_limit_price: NotRequired[float]


class ChartSummary(TypedDict):
    trades: int | None
    win_pct: float | None
    net_pct: float | None
    max_drawdown_pct: float | None


class ChartDrawer(TypedDict):
    title: str
    assumptions: str
    message: str
    summary: ChartSummary
    trades: list[ChartTrade]


class StrategyOverlayResult(TypedDict):
    id: str
    name: str
    group: str
    default_timeframe: str
    supported_timeframes: list[str]
    controls: list[ChartControl]
    markers: list[ChartMarker]
    lines: list[ChartLine]
    zones: list[ChartZone]
    drawer: NotRequired[ChartDrawer]
    renderer: NotRequired[str]


@dataclass
class OverlayContext:
    symbol: str
    timeframe: str
    bars: pd.DataFrame
    as_of: pd.Timestamp
    snapshot: dict
    signals: pd.DataFrame
    hourly: Callable[[], pd.DataFrame]
    cost_tier: CostTier = "mixed"
    rule_request: Callable[[], dict | None] = lambda: None
    legacy_quant: bool = False
    daily: Callable[[], pd.DataFrame] | None = None


class StrategyRegistry:
    """Metadata and route resolution share one insertion-ordered source of truth."""

    def __init__(self):
        self._entries = {}

    def register(
        self, strategy_id, name, group, default_timeframe, supported_timeframes, controls, **extra
    ):
        if group not in ("结构看盘", "量化策略") or default_timeframe not in supported_timeframes:
            raise ValueError("Invalid chart strategy metadata")
        if any(tf not in LOWER for tf in supported_timeframes):
            raise ValueError("Unsupported chart candle interval")
        descriptor = dict(
            id=strategy_id,
            name=name,
            group=group,
            default_timeframe=default_timeframe,
            supported_timeframes=list(supported_timeframes),
            controls=controls,
            **extra,
        )

        def decorator(adapter):
            if strategy_id in self._entries:
                raise ValueError(f"Duplicate chart strategy: {strategy_id}")

            def build(ctx) -> StrategyOverlayResult:
                overlay = adapter(ctx)
                return {**deepcopy(descriptor), "markers": [], "lines": [], "zones": [], **overlay}

            self._entries[strategy_id] = (descriptor, build)
            return build

        return decorator

    def catalog(self):
        return [deepcopy(metadata) for metadata, _ in self._entries.values()]

    def timeframe(self, strategy_id, requested):
        metadata, _ = self._entries[strategy_id]
        tf = requested or metadata["default_timeframe"]
        if tf not in metadata["supported_timeframes"]:
            raise ValueError(
                f"此策略不支持 {tf} 周期；支持：{', '.join(metadata['supported_timeframes'])}"
            )
        return tf

    def render(self, strategy_id, ctx):
        return self._entries[strategy_id][1](ctx)


def _control(control_id, label, default=True, **extra):
    return dict(id=control_id, label=label, default=default, **extra)


REGISTRY = StrategyRegistry()
BASE_CONTROLS = [_control("trades", "开平仓"), _control("tradeLevels", "止损止盈线")]


@REGISTRY.register(
    "chan",
    "缠论结构（新笔）",
    "结构看盘",
    "4h",
    LOWER,
    [
        _control("strokes", "笔"),
        _control("zones", "中枢"),
        _control("levels", "关键位"),
        _control("points", "买卖点"),
        _control("advance", "提前预警"),
        _control("power", "笔力度", False),
        _control("confirm", "确认", group="more"),
        _control("all", "全部信号", False, group="more"),
        _control("segments", "线段", False, group="more"),
        _control("segmentZones", "线段中枢", False, group="more"),
        _control("higherZones", "高一级中枢", False, group="more"),
        _control("segmentPoints", "线段买卖点", False, group="more"),
    ],
    renderer="chan-structure",
)
def chan(ctx):
    source = ctx.snapshot
    geometry = source["chan_price"]
    markers = [
        dict(
            id=f"{item['kind']}:{item['confirmed_at']}:{item['pivot_time']}",
            kind="signal",
            time=item["pivot_time"],
            price=item["extreme"],
            side=item["side"],
            label=item["kind"],
            confirmed_at=item["confirmed_at"],
            control="points",
        )
        for item in source["chan_signals"]
    ]
    for item in source.get("chan_nested", []):
        markers.append(
            dict(
                id=f"nested:{item['pivot_time']}:{item['confirmed_at']}",
                kind="signal",
                time=item["pivot_time"],
                price=item["extreme"],
                side="short" if item["kind"] == "nested_top_short" else "long",
                confirmed_at=item["confirmed_at"],
                label="区间预警",
                control="advance",
            )
        )
    early = source.get("chan_early_warning")
    if early:
        markers.append(
            dict(
                id=f"early:{early['time']}",
                kind="signal",
                time=early["time"],
                price=early["live_price"],
                side="short" if early["side"] == "top" else "long",
                label="未收盘预警",
                control="advance",
            )
        )
    lines = [
        dict(
            id=f"stroke:{leg['start']}:{leg['end']}",
            start_time=leg["start"],
            end_time=leg["end"],
            start_price=leg["from_price"],
            end_price=leg["to_price"],
            control="strokes",
        )
        for leg in geometry["strokes"]
    ]
    for level in geometry["key_levels"]:
        lines.append(
            dict(
                id=f"level:{level['kind']}",
                start_time=level["since"],
                end_time=int(ctx.as_of.timestamp()),
                start_price=level["price"],
                end_price=level["price"],
                label=level["label"],
                control="levels",
            )
        )
    zones = [
        dict(
            id=f"zone:{z['start']}",
            start_time=z["start"],
            end_time=z["end"],
            low=z["low"],
            high=z["high"],
            control="zones",
        )
        for z in geometry["zones"]
    ]
    hierarchy = source.get("chan_hierarchy", {})
    seconds = source.get("seconds", 0)
    lines.extend(
        dict(
            id=f"segment:{item['start']}:{item['end']}",
            start_time=item["start"],
            end_time=item["end"],
            start_price=item["from_price"],
            end_price=item["to_price"],
            dash=item["confirmed_at"] is None,
            color="#7852a0",
            confirmed_at=item["confirmed_at"],
            control="segments",
        )
        for item in hierarchy.get("segments", [])
    )
    markers.extend(
        dict(
            id=f"segment-confirm:{item['start']}:{item['end']}",
            kind="segment_confirmation",
            time=item["confirmed_at"] - seconds,
            price=item.get("confirm_price") or item["to_price"],
            side="short" if item["direction"] == "up" else "long",
            label="线段确认",
            control="segmentConfirm",
            confirmed_at=item["confirmed_at"],
            pivot_time=item["end"],
            confirm_price=item.get("confirm_price"),
        )
        for item in hierarchy.get("segments", [])
        if item["confirmed_at"] is not None
    )
    for key, control, color in (
        ("segment_zones", "segmentZones", "rgba(133, 94, 170, .14)"),
        ("higher_zones", "higherZones", "rgba(202, 113, 31, .17)"),
    ):
        for zone in hierarchy.get(key, []):
            label = (
                ("扩展" if zone["kind"] == "expansion" else "升级") + f" · {zone['level']}级中枢"
                if key == "higher_zones"
                else None
            )
            zones.append(
                dict(
                    id=f"{key}:{zone['start']}:{zone['confirmed_at']}:{zone.get('level', 1)}",
                    start_time=zone["start"],
                    end_time=zone["end"],
                    low=zone["zd"],
                    high=zone["zg"],
                    color=color,
                    label=label,
                    control=control,
                )
            )
    # Plot at the actual decision bar; the structural extreme remains in event details.
    markers.extend(
        dict(
            id=f"segment:{point['kind']}:{point['pivot_time']}:{point['confirmed_at']}",
            kind="segment_signal",
            control="segmentPoints",
            time=point["confirmed_at"] - seconds,
            price=point["confirm_price"]
            if point["confirm_price"] is not None
            else point["extreme"],
            label={
                "1B": "一买",
                "2B": "二买",
                "3B": "三买",
                "1S": "一卖",
                "2S": "二卖",
                "3S": "三卖",
            }[point["kind"]],
            **{
                key: point[key]
                for key in (
                    "side",
                    "pivot_time",
                    "extreme",
                    "confirmed_at",
                    "confirm_price",
                    "invalidation_price",
                    "reason",
                )
            },
        )
        for point in hierarchy.get("signals", [])
    )
    return dict(markers=markers, lines=lines, zones=zones)


@REGISTRY.register(
    "swing_5m",
    "5m 量化波段（Swing5mPaper）",
    "量化策略",
    "5m",
    ["5m"],
    [*BASE_CONTROLS, _control("vetoed", "否决点", False)],
)
def five_minute(ctx):
    result = build_quant_5m_overlay(ctx.bars, ctx.hourly(), ctx.as_of, cost_tier=ctx.cost_tier)
    if ctx.legacy_quant:
        ctx.snapshot["quant_overlay"] = result  # existing read-only client contract
    available = result.get("supported", False)
    return trade_overlay(
        result.get("trades", []),
        result.get("vetoed", []),
        available=available,
        message=result.get("message", ""),
        title="5m 单合约历史复盘",
        assumptions=f"使用现有 5m 组合回放和 {ctx.cost_tier} 成本档；不含资金费；非实盘。"
        "回撤按已平仓模拟权益计算，不含持仓内浮亏。",
    )


@REGISTRY.register(
    "swing_4h", "4H 深度波段（Swing4hPaper）", "量化策略", "4h", ["4h"], BASE_CONTROLS
)
def four_hour(ctx):
    return paper_4h_overlay(ctx)


@REGISTRY.register(
    "rule_backtest", "规则回测（RuleBacktestStrategy）", "量化策略", "5m", LOWER, BASE_CONTROLS
)
def rule_backtest(ctx):
    return rule_overlay(ctx)


@REGISTRY.register(
    "trend_breakout", "趋势突破（研究候选）", "量化策略", "15m", ["15m", "1h"], BASE_CONTROLS
)
def trend_breakout(ctx):
    return trend_overlay(ctx)


def _visible_study(ctx, strategy):
    # Snapshot candles omit indicator warm-up bars. A closed research trade is
    # displayable only when its complete entry/exit path fits the actual chart.
    first = pd.Timestamp(ctx.snapshot["candles"][0][0], unit="s", tz="UTC")
    visible = ctx.bars.loc[ctx.bars.date >= first]
    return study_overlay(replace(ctx, bars=visible), strategy)


@REGISTRY.register(
    "funding_reversal",
    "资金费率反转（1.22 离线研究）",
    "量化策略",
    "1h",
    ["1h", "4h"],
    BASE_CONTROLS,
)
def funding_reversal(ctx):
    return _visible_study(ctx, "funding_reversal")


@REGISTRY.register(
    "cs_momentum",
    "跨币种强弱轮动（1.22 离线研究）",
    "量化策略",
    "1d",
    ["1d", "4h"],
    [_control("trades", "开平仓")],
)
def cs_momentum(ctx):
    return _visible_study(ctx, "cs_momentum")


@REGISTRY.register(
    "cs_regime_weekly",
    "强弱轮动 · 周频（1.23 只读研究）",
    "量化策略",
    "1d",
    ["1d", "4h"],
    BASE_CONTROLS,
)
def cs_regime_weekly(ctx):
    return weekly_overlay(ctx)
