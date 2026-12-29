from app.picker.trend_gate import seeded_bounce_entry


def test_seeded_entry_waits_until_20_completed_hourly_closes():
    ready, seed, buy = seeded_bounce_entry([100.0] * 19, price=105, buy_rise=0.02)
    assert (ready, seed, buy) == (False, None, False)


def test_seeded_entry_uses_lowest_close_and_buys_at_bounce_threshold():
    ready, seed, buy = seeded_bounce_entry([110.0] * 19 + [100.0], price=102, buy_rise=0.02)
    assert ready is True
    assert seed == 100.0
    assert buy is True


def test_seeded_entry_does_not_buy_while_price_is_falling_or_below_threshold():
    ready, seed, buy = seeded_bounce_entry([100.0] * 19 + [103.0], price=99, buy_rise=0.02)
    assert ready is True
    assert seed == 100.0
    assert buy is False
