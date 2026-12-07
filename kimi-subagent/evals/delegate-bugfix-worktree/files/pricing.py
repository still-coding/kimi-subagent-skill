def apply_discount(price: float, percent: float) -> float:
    """Return price after a percentage discount, never below zero."""
    discounted = price - price * percent
    return max(discounted, 0.0)


def cart_total(items: list[tuple[float, int]], percent: float = 0) -> float:
    total = 0.0
    for price, qty in items:
        total += apply_discount(price, percent)
    return round(total, 2)
