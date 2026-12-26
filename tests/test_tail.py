"""The last rows on the screen, as twinloop remembers them (tail.py)."""

from twinloop.tail import NO_LINK, RESET, ROWS, Tail, drawn


def fed(*texts, width=20):
    t = Tail()
    for text in texts:
        t.feed(text, width)
    return t


def rows(t, n):
    got = t.last(n)
    return None if got is None else [r.text for r in got]


def test_lines_are_rows():
    t = fed("one\ntwo\n", "three\n")
    assert rows(t, 3) == ["one", "two", "three"] and rows(t, 2) == ["two", "three"]
    assert rows(t, 4) is None and rows(t, 0) is None  # more than is known is nothing


def test_a_row_that_is_not_finished_is_not_above_the_cursor():
    t = fed("one\ntw")
    assert not t.at_start() and rows(t, 1) is None
    t.feed("o\n", 20)
    assert rows(t, 2) == ["one", "two"]


def test_a_long_line_takes_the_rows_the_terminal_gives_it():
    t = fed("a" * 45 + "\n" + "b" * 20 + "\n" + "c" * 21 + "\n")
    assert rows(t, 6) == ["a" * 20, "a" * 20, "a" * 5, "b" * 20, "c" * 20, "c"]  # a full row is one row


def test_colors_go_on_in_the_next_row_and_end_with_their_line():
    t = fed("\x1b[1m\x1b[31m" + "a" * 25 + "\x1b[0m\nplain\n")
    first, second, third = t.last(3)
    assert first.before == "" and first.text == "\x1b[1m\x1b[31m" + "a" * 20
    assert second.before == "\x1b[1m\x1b[31m" and second.text == "aaaaa\x1b[0m"
    assert third.before == "" and third.drawn() == f"{RESET}plain{RESET}"
    assert second.drawn() == f"{RESET}\x1b[1m\x1b[31maaaaa\x1b[0m{RESET}"


def test_the_background_to_the_edge_and_links_are_kept():
    link = "\x1b]8;id=1;https://example.com\x1b\\"
    t = fed(f"\x1b[48;2;56;56;56mcode\x1b[K\x1b[0m\n{link}docs{NO_LINK}\n")
    code, docs = t.last(2)
    assert code.text == "\x1b[48;2;56;56;56mcode\x1b[K\x1b[0m"
    assert docs.text == f"{link}docs{NO_LINK}" and docs.drawn().endswith(NO_LINK)


def test_a_link_that_is_open_goes_on_in_the_next_row():
    link = "\x1b]8;;https://example.com\x07"
    t = fed(link + "d" * 25 + "\n")
    assert t.last(2)[1].before == link


def test_a_code_in_two_pieces():
    t = fed("a\x1b[3", "1mred\x1b", "[0m\n", "\x1b]8;;https://x", ".example\x1b\\b\n")
    assert rows(t, 2) == ["a\x1b[31mred\x1b[0m", "\x1b]8;;https://x.example\x1b\\b"]


def test_anything_it_cannot_follow_makes_it_forget():
    for strange in ("\x1b[2A", "\x1b[H", "\x1b[2J", "\x1b[1K", "\x1b[?25l", "\ta\n", "\x08", "ab\rc\n", "\x1bM", "\x07"):
        t = fed("one\ntwo\n")
        t.feed(strange, 20)
        assert not t.rows and t.below is None, repr(strange)
        t.feed("\nnew\n", 20)  # from the next line on it knows again
        assert rows(t, 1) == ["new"] and rows(t, 3) is None, repr(strange)


def test_a_carriage_return_before_a_new_line_is_fine():
    assert rows(fed("one\r\ntwo\r\n"), 2) == ["one", "two"]


def test_another_width_makes_it_forget():
    t = fed("one\ntwo\n")
    t.feed("three\n", 30)
    assert rows(t, 1) == ["three"] and rows(t, 2) is None and t.width == 30


def test_wide_characters():
    t = fed("日本語\n")
    assert rows(t, 1) == ["日本語"]  # far from the edge: one row for certain
    t = fed("ok\n" + "a" * 14 + "日本\n", "next\n")
    assert rows(t, 1) == ["next"] and rows(t, 2) is None  # near the edge: the terminal may have used two rows
    t = fed("ok\n" + "a" * 19 + "日\nnext\n")
    assert rows(t, 1) == ["next"] and rows(t, 2) is None  # over the edge: not followed


def test_it_keeps_only_so_many():
    t = fed("".join(f"{n}\n" for n in range(100)))
    assert rows(t, ROWS) == [str(n) for n in range(100 - ROWS, 100)] and rows(t, ROWS + 1) is None


def test_the_rows_that_are_left_on_the_screen():
    t = fed("one\n")
    assert t.below is None
    t.seen_at(5)
    t.feed("a\n" + "b" * 30 + "\n", 20)
    assert t.below == 2
    t.feed("c\nd\ne\n", 20)
    assert t.below == 1  # the screen scrolls: the cursor stays in its last row


def test_a_line_the_terminal_broke_is_written_again_as_one_line():
    """So it still copies in one piece: the terminal breaks it again itself."""
    t = fed("a" * 45 + "\nb\n")
    assert [r.goes_on for r in t.last(4)] == [True, True, False, False]
    assert drawn(t.last(4)) == f"{RESET}{'a' * 20}{RESET}{RESET}{'a' * 20}{RESET}{RESET}aaaaa{RESET}\r\n{RESET}b{RESET}\r\n"
