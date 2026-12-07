"""Turning a comment body into a list of [command, arguments]."""

import re

import pytest

from ..meeseeksbox.core import (
    bot_name_re,
    parse_mentions,
    parse_on_merge,
    process_mentioning_comment,
)

BOT_RE = re.compile("@?" + re.escape("meeseeksdev") + r"(?:\[bot\])?", re.IGNORECASE)


@pytest.mark.parametrize(
    "body, expected",
    [
        ("@meeseeksdev hello", [["hello", None]]),
        ("@meeseeksdev backport to 1.x", [["backport", "to 1.x"]]),
        ("@MeeseeksDev Hello", [["Hello", None]]),
        ("Hi!\n@meeseeksdev please backport to 2.x\nThanks", [["backport", "to 2.x"]]),
        ("@meeseeksdev run zen", [["zen", None]]),
        ("@meeseeksdev please run zen", [["zen", None]]),
        ("!msbox tag bug", [["tag", "bug"]]),
        ("bot> untag bug", [["untag", "bug"]]),
        ("@meeseeksdev tag a\n@meeseeksdev untag b", [["tag", "a"], ["untag", "b"]]),
        # Quoted lines (replies) never trigger commands.
        ("> @meeseeksdev backport to 1.x\nI disagree", []),
        ("No mention here", []),
        ("", []),
    ],
)
def test_process_mentioning_comment(body, expected):
    assert process_mentioning_comment(body, BOT_RE) == expected


def test_other_bot_name_is_not_a_mention():
    staging_re = re.compile("@?" + re.escape("meeseeksdev-staging") + r"(?:\[bot\])?", re.I)
    assert process_mentioning_comment("@meeseeksdev backport to 1.x", staging_re) == []


# Several names, and how the bot was called.

BODIES = [
    "@meeseeksdev hello",
    "@meeseeksdev backport to 1.x",
    "@MeeseeksDev Hello",
    "Hi!\n@meeseeksdev please backport to 2.x\nThanks",
    "@meeseeksdev run zen",
    "meeseeksdev[bot] do something",
    "@meeseeksdev[bot] do nothing",
    "!msbox tag bug",
    "bot> untag bug",
    "@meeseeksdev tag a\n@meeseeksdev untag b",
    "> @meeseeksdev backport to 1.x\nI disagree",
    "@meeseeksdev-staging hello",
    "ping @meeseeksdev and @meeseeksdev zen",
    "No mention here",
    "",
]


@pytest.mark.parametrize("body", BODIES)
def test_single_name_regex_is_unchanged(body):
    # The regex built from one name behaves exactly like the one it replaced.
    assert process_mentioning_comment(body, bot_name_re(["meeseeksdev"])) == (
        process_mentioning_comment(body, BOT_RE)
    )


def test_aliases_are_all_recognised():
    bot_re = bot_name_re(["meeseeksdev", "@lumberbot"])
    body = "@meeseeksdev hello\n@Lumberbot zen\nlumberbot[bot] tag x"
    assert parse_mentions(body, bot_re) == [
        ["@meeseeksdev", "hello", None],
        ["@lumberbot", "zen", None],
        ["lumberbot", "tag", "x"],
    ]


def test_longest_name_wins():
    bot_re = bot_name_re(["bot", "bot-two"])
    assert parse_mentions("@bot-two hello", bot_re) == [["@bot-two", "hello", None]]


def test_via_for_prefixes():
    assert parse_mentions("!msbox tag bug\nbot> zen", BOT_RE) == [
        ["!msbox", "tag", "bug"],
        ["bot>", "zen", None],
    ]


def _old_on_merge(todo, bot_re):
    """What the on-merge path did: parse "@meeseeksdev <todo>" as a comment."""
    return process_mentioning_comment("@meeseeksdev " + todo, bot_re)


@pytest.mark.parametrize(
    "todo",
    [
        "backport to 1.x",
        "please backport to 1.x",
        "run backport to 1.x",
        "@meeseeksdev backport to 1.x",
        "  backport   to 1.x ",
        "zen",
    ],
)
def test_on_merge_unchanged_with_default_name(todo):
    parsed = parse_on_merge(todo, BOT_RE)
    assert [[c, a] for _, c, a in parsed] == _old_on_merge(todo, BOT_RE)
    assert all(via == "" for via, _, _ in parsed)


def test_on_merge_no_longer_depends_on_the_name():
    # The old path built "@meeseeksdev ..." and parsed it with the configured
    # name: with any other name, on-merge commands were silently dropped.
    other = bot_name_re(["lumberbot"])
    assert _old_on_merge("backport to 1.x", other) == []
    assert parse_on_merge("backport to 1.x", other) == [["", "backport", "to 1.x"]]
    assert parse_on_merge("@lumberbot backport to 1.x", other) == [["", "backport", "to 1.x"]]
