from .. import engine_bridge as eb


def size_trade(entry: float, stop: float, capital: float, max_loss: float, max_pos_pct: float):
    """Whole-share sizing for a BUY or a SELL. The notebook's size_position() assumes a long (risk = entry - stop) and would reject every
    short, so it is called with the stop mirrored to the long side. Risk per share, shares, cost and max loss come out identical in meaning."""
    risk = abs(entry - stop)
    if risk <= 0:
        return None
    return eb.sc.size_position(entry, entry - risk, capital, max_loss, max_pos_pct)
