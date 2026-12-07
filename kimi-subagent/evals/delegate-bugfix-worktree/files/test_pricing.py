from pricing import apply_discount, cart_total


def test_discount_percent():
    assert apply_discount(200, 10) == 180


def test_cart_total_quantities():
    assert cart_total([(10.0, 3), (5.0, 2)]) == 40.0


def test_cart_total_with_discount():
    assert cart_total([(100.0, 2)], percent=50) == 100.0


if __name__ == "__main__":
    import sys
    failed = 0
    for name, fn in list(globals().items()):
        if name.startswith("test_") and callable(fn):
            try:
                fn()
                print(f"PASS {name}")
            except AssertionError:
                failed += 1
                print(f"FAIL {name}")
    sys.exit(1 if failed else 0)
