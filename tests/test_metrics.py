"""
backtest_metrics 边界与口径测试（第五轮审查修复的金样例）。
"""

import pytest

from module.modules.backtest_metrics import calculate_metrics


def test_annual_return_overflow_guarded():
    """极短窗口 + 高收益：年化指数爆 float 上限时给 inf 而不是崩溃。"""
    curve = [
        {"time": "2024-01-01 00:00", "equity": 1000.0, "equity_close": 1000.0},
        {"time": "2024-01-01 00:30", "equity": 1500.0, "equity_close": 1500.0},
    ]

    m = calculate_metrics(curve, [], 1000.0, 1500.0)

    assert m["annual_return_pct"] == float("inf")
    assert m["total_return_pct"] == pytest.approx(50.0)


def test_drawdown_peak_uses_best_trough_uses_worst():
    """峰值按最有利权益、谷底按最不利权益：
    手算 peak=200（bar2 best）、trough=140（bar3 worst）→ -30%。"""
    curve = [
        {"time": "2024-01-01", "equity": 100.0, "equity_close": 100.0,
         "equity_worst": 100.0, "equity_best": 100.0},
        {"time": "2024-01-02", "equity": 200.0, "equity_close": 200.0,
         "equity_worst": 150.0, "equity_best": 200.0},
        {"time": "2024-01-03", "equity": 140.0, "equity_close": 140.0,
         "equity_worst": 140.0, "equity_best": 145.0},
    ]

    m = calculate_metrics(curve, [], 100.0, 140.0)

    assert m["max_drawdown_pct"] == pytest.approx(-30.0)


def test_liquidation_row_no_phantom_peak():
    """强平 bar 的 equity_best 已落地结算后 cash：不会造一个仓位从未
    实现的幽灵峰抬高后续回撤分母。手算：峰=200（bar2），强平 bar3
    结算到 50（best/worst 都是 50），后续无更高峰 → 回撤 -75%。"""
    curve = [
        {"time": "2024-01-01", "equity": 100.0, "equity_close": 100.0,
         "equity_worst": 100.0, "equity_best": 100.0},
        {"time": "2024-01-02", "equity": 200.0, "equity_close": 200.0,
         "equity_worst": 200.0, "equity_best": 200.0},
        # 强平 bar：若 best 仍是虚拟极值（如 250）会造幽灵峰
        {"time": "2024-01-03", "equity": 50.0, "equity_close": 50.0,
         "equity_worst": 50.0, "equity_best": 50.0, "liquidated": True},
    ]

    m = calculate_metrics(curve, [], 100.0, 50.0)

    assert m["max_drawdown_pct"] == pytest.approx(-75.0)


def test_sharpe_skipped_when_equity_non_positive():
    """权益穿零后 pct_change 符号全错：夏普必须跳过而不是输出垃圾值。"""
    values = [1000.0, -100.0, -150.0, -100.0]
    curve = [
        {"time": f"2024-01-0{i + 1}", "equity": v, "equity_close": v}
        for i, v in enumerate(values)
    ]

    m = calculate_metrics(curve, [], 1000.0, -100.0)

    assert m["sharpe_ratio"] == 0.0


def test_drawdown_window_marks_peak_trough_and_recovery():
    """最大回撤的起止与 max_drawdown_pct 同口径：峰值按最有利权益（bar2 best=200），
    谷底按最不利权益（bar4 worst=120），之后第一次回到 200 的是 bar6（best=205）。
    更早的一段小回撤（bar1 → 150）不是最大回撤，不影响起止。"""
    rows = [(100, 100, 100), (150, 160, 150), (190, 200, 180), (160, 170, 150),
            (125, 130, 120), (170, 180, 160), (200, 205, 190), (198, 199, 195)]
    curve = [{"time": f"2024-01-0{i + 1} 00:00", "equity": c, "equity_close": c, "equity_best": b, "equity_worst": w}
             for i, (c, b, w) in enumerate(rows)]

    m = calculate_metrics(curve, [], 100.0, 198.0)

    assert m["max_drawdown_pct"] == pytest.approx(-40.0)
    assert m["max_drawdown_peak_time"] == "2024-01-03 00:00:00"
    assert m["max_drawdown_trough_time"] == "2024-01-05 00:00:00"
    assert m["max_drawdown_recovery_time"] == "2024-01-07 00:00:00"
    assert m["max_drawdown_peak_equity"] == pytest.approx(200.0)
    assert m["max_drawdown_trough_equity"] == pytest.approx(120.0)

    # 还没回到峰值：恢复时间为 None；没有回撤时不给这些字段
    m = calculate_metrics(curve[:6], [], 100.0, 170.0)
    assert m["max_drawdown_recovery_time"] is None
    flat = [{"time": f"2024-01-0{i + 1}", "equity": 100.0 + i, "equity_close": 100.0 + i} for i in range(3)]
    assert "max_drawdown_peak_time" not in calculate_metrics(flat, [], 100.0, 102.0)
