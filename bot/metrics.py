"""Performance metrics from a trade journal (ideas from backtesting.py, jesse and QuantConnect Lean).

Pure functions, no I/O. Input: list of dicts with "pnl" (money) and optionally "cost" (money invested).
    stats(trades, capital)  ->  dict with win rate, profit factor, expectancy, SQN, Sharpe/Sortino per trade,
                                max drawdown, Calmar, Kelly fraction, longest losing streak.
"""
import math


def _equity_drawdown(pnls, capital):
    eq = peak = capital
    mdd = 0.0
    for p in pnls:
        eq += p
        peak = max(peak, eq)
        mdd = max(mdd, (peak - eq) / peak * 100 if peak else 0.0)
    return mdd


def kelly(win_rate, avg_win, avg_loss):
    """Kelly fraction of capital per trade; 0 if there is no edge. avg_loss is a positive number."""
    if avg_win <= 0 or avg_loss <= 0:
        return 0.0
    b = avg_win / avg_loss
    return max(0.0, win_rate - (1 - win_rate) / b)


def stats(trades, capital=10000.0):
    pnls = [float(t["pnl"]) for t in trades]
    n = len(pnls)
    if n == 0:
        return {"n": 0}
    wins = [p for p in pnls if p > 0]
    losses = [-p for p in pnls if p < 0]
    mean = sum(pnls) / n
    var = sum((p - mean) ** 2 for p in pnls) / (n - 1) if n > 1 else 0.0
    sd = math.sqrt(var)
    dvar = sum(min(p, 0) ** 2 for p in pnls) / n
    dsd = math.sqrt(dvar)
    gross_win, gross_loss = sum(wins), sum(losses)
    streak = longest = 0
    for p in pnls:
        streak = streak + 1 if p < 0 else 0
        longest = max(longest, streak)
    mdd = _equity_drawdown(pnls, capital)
    total = sum(pnls)
    wr = len(wins) / n
    avg_win = gross_win / len(wins) if wins else 0.0
    avg_loss = gross_loss / len(losses) if losses else 0.0
    return {
        "n": n, "win_rate": wr, "total": total, "expectancy": mean,
        "profit_factor": (gross_win / gross_loss) if gross_loss else (math.inf if gross_win else 0.0),
        "avg_win": avg_win, "avg_loss": avg_loss,
        "sqn": (mean / sd * math.sqrt(n)) if sd else 0.0,   # Van Tharp's System Quality Number
        "sharpe_trade": (mean / sd) if sd else 0.0,
        "sortino_trade": (mean / dsd) if dsd else 0.0,
        "max_drawdown_pct": mdd,
        "calmar": (total / capital * 100 / mdd) if mdd else 0.0,
        "kelly": kelly(wr, avg_win, avg_loss),
        "longest_losing_streak": longest,
    }


def verdict(s):
    """One honest line: is there evidence of an edge? (needs >= 30 trades to say anything)"""
    if s.get("n", 0) < 30:
        return "Too few trades (%d) to say anything; need at least 30." % s.get("n", 0)
    if s["expectancy"] <= 0:
        return "No edge: expectancy per trade is %+.2f $." % s["expectancy"]
    if s["sqn"] < 1.6:
        return "Weak: positive expectancy but SQN %.2f is below 1.6 (likely noise)." % s["sqn"]
    return "Possible edge: SQN %.2f, profit factor %.2f. Confirm out of sample before trusting it." % (s["sqn"], s["profit_factor"])


def text(s):
    if not s.get("n"):
        return "no trades"
    pf = "inf" if s["profit_factor"] == math.inf else "%.2f" % s["profit_factor"]
    return ("%d trades | win %.0f%% | P&L %+.2f $ | expectancy %+.2f $ | profit factor %s | SQN %.2f | "
            "max drawdown %.1f%% | Kelly %.0f%% | longest losing streak %d\n%s") % (
        s["n"], s["win_rate"] * 100, s["total"], s["expectancy"], pf, s["sqn"], s["max_drawdown_pct"],
        s["kelly"] * 100, s["longest_losing_streak"], verdict(s))
