"""CI runs the suite in parts: every file must be in exactly one of them."""

from tests.conftest import part_of


def test_every_file_is_in_one_part_and_the_parts_are_even() -> None:
    files = [f"test_{n}.py" for n in range(40) for _ in range(n + 1)]
    chosen = part_of(files, 3)
    assert set(chosen) == set(files) and set(chosen.values()) == {1, 2, 3}
    sizes = [sum(chosen[f] == part for f in files) for part in (1, 2, 3)]
    assert sum(sizes) == len(files) and max(sizes) - min(sizes) <= 40
    assert part_of(list(reversed(files)), 3) == chosen  # each machine decides the same
