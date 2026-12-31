"""Trusted arithmetic assertions staged only during verification."""


def test_addition() -> None:
    from test_math import add

    assert add(2, 2) == 4
    assert add(-3, 5) == 2
    assert add(0, 17) == 17
