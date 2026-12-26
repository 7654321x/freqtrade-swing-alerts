"""Feature-sequence segments over the project's immutable strokes."""

from dataclasses import dataclass


@dataclass(frozen=True)
class _Feature:
    low: float
    high: float
    stroke: int


def _direction(stroke):
    return 1 if stroke["to_price"] > stroke["from_price"] else -1


def _overlap(strokes):
    lows = [min(s["from_price"], s["to_price"]) for s in strokes]
    highs = [max(s["from_price"], s["to_price"]) for s in strokes]
    return max(lows) < min(highs)


def _opening(strokes, start):
    return start + 3 <= len(strokes) and _overlap(strokes[start : start + 3])


def _turns(strokes, start, direction):
    """Opposite strokes are the feature sequence. Keep the extreme's source index."""
    blocks = []
    for i in range(start + 1, len(strokes), 2):
        stroke = strokes[i]
        low, high = sorted((stroke["from_price"], stroke["to_price"]))
        if blocks:
            last = blocks[-1]
            if (low <= last.low and high >= last.high) or (low >= last.low and high <= last.high):
                strongest = high > last.high if direction > 0 else low < last.low
                choose = max if direction > 0 else min
                blocks[-1] = _Feature(
                    choose(low, last.low), choose(high, last.high), i if strongest else last.stroke
                )
                continue
        blocks.append(_Feature(low, high, i))
    for left, middle, right in zip(blocks[:-2], blocks[1:-1], blocks[2:], strict=True):
        if (
            direction > 0
            and middle.high > max(left.high, right.high)
            and middle.low > max(left.low, right.low)
        ):
            yield middle.stroke, middle.low > left.high
        elif (
            direction < 0
            and middle.low < min(left.low, right.low)
            and middle.high < min(left.high, right.high)
        ):
            yield middle.stroke, middle.high < left.low


def _ending(strokes, start):
    direction = _direction(strokes[start])
    origin = strokes[start]["from_price"]
    for turn, has_gap in _turns(strokes, start, direction):
        extreme = strokes[turn]["from_price"]
        if turn < start + 3 or not _opening(strokes, turn) or direction * (extreme - origin) <= 0:
            continue
        if has_gap:
            # A renewed extreme first invalidates the prospective endpoint.
            end = next(
                (
                    i
                    for i in range(turn + 1, len(strokes))
                    if direction * (strokes[i]["to_price"] - extreme) > 0
                ),
                len(strokes),
            )
            if not any(_turns(strokes[:end], turn, -direction)):
                continue
        return turn, "gap_reversal" if has_gap else "feature_fractal"
    return None


def _segment(strokes, start, end, known=None, rule=None):
    """The end index is exclusive. The confirming stroke is outside these members."""
    members = strokes[start:end]
    first, last = members[0], members[-1]
    prices = [first["from_price"], *(s["to_price"] for s in members)]
    return {
        "start": first["start"],
        "end": last["end"],
        "from_price": first["from_price"],
        "to_price": last["to_price"],
        "low": min(prices),
        "high": max(prices),
        "direction": "up" if _direction(first) > 0 else "down",
        "stroke_count": len(members),
        "confirmed_at": known,
        "rule": rule,
    }


def _locked_runs(strokes, as_of):
    run = []
    for stroke in strokes:
        known = stroke["locked_at"]
        if known is None or known > as_of:
            if run:
                yield run
                run = []
            continue
        if run and (run[-1]["end"] != stroke["start"] or _direction(run[-1]) == _direction(stroke)):
            yield run
            run = []
        run.append(stroke)
    if run:
        yield run


def segment_runs(strokes, as_of):
    """Process each successive locked prefix. Subsequent candles cannot revise a confirmed cut."""
    for run in _locked_runs(strokes, as_of):
        found = []
        start = None
        for i in range(2, len(run)):
            seen = run[: i + 1]
            if start is None:
                if not _opening(seen, i - 2):
                    continue
                start = i - 2
            while _opening(seen, start):
                cut = _ending(seen, start)
                if cut is None:
                    break
                turn, rule = cut
                found.append(_segment(seen, start, turn, seen[-1]["locked_at"], rule))
                start = turn
        if start is not None and _opening(run, start):
            direction = _direction(run[start])
            end = max(range(start + 2, len(run), 2), key=lambda i: direction * run[i]["to_price"])
            if direction * (run[end]["to_price"] - run[start]["from_price"]) > 0:
                found.append(_segment(run, start, end + 1))
        if found:
            yield found
