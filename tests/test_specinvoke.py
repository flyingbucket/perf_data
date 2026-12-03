from __future__ import annotations

from pathlib import Path

import pytest

from perf_data.spec import SpecError, parse_specinvoke

RUN_DIR = Path("/spec/run/run_base_test_mytest-m64.0000")

SAMPLE = """\
# specinvoke r4356
#  Invoked as: /spec/bin/specinvoke -n -n
# timer ticks over every 1000 ns
# Environment in effect for these runs:
HOME=/home/user
PATH=/usr/bin:/bin
export PATH
unset PWD
# Starting run for copy #0
cd /spec/run/run_base_test_mytest-m64.0000
../run_base_test_mytest-m64.0000/mcf_r_base.mytest-m64 inp.in  > inp.out 2>> inp.err
# Starting run for copy #1
cd /spec/run/run_base_test_mytest-m64.0000
../run_base_test_mytest-m64.0000/mcf_r_base.mytest-m64 inp.in  > inp.out 2>> inp.err
specinvoke exit: rc=0
"""


def test_parse_two_copies() -> None:
    commands = parse_specinvoke(SAMPLE, RUN_DIR)
    assert len(commands) == 2
    first = commands[0]
    assert first.argv == [
        "../run_base_test_mytest-m64.0000/mcf_r_base.mytest-m64",
        "inp.in",
    ]
    assert first.cwd == RUN_DIR
    assert first.stdout == RUN_DIR / "inp.out"
    assert first.stderr == RUN_DIR / "inp.err"
    assert first.stderr_append is True
    assert first.stdout_append is False
    assert first.copy == 0
    assert commands[1].copy == 1


def test_multiple_commands_keep_one_copy() -> None:
    text = """\
# Starting run for copy #0
cd /tmp
/usr/bin/true > first.out
# Starting run for copy #0
cd /tmp
/usr/bin/true > second.out
"""
    commands = parse_specinvoke(text, RUN_DIR)
    assert [command.copy for command in commands] == [0, 0]
    assert [command.stdout for command in commands] == [
        Path("/tmp/first.out"),
        Path("/tmp/second.out"),
    ]


def test_environment_dump_is_ignored() -> None:
    commands = parse_specinvoke(SAMPLE, RUN_DIR)
    assert all("=" not in commands[0].argv[0] for _ in commands)


def test_absolute_paths_and_stdin() -> None:
    text = """\
# Starting run for copy #0
cd /tmp
/usr/bin/cat < input.txt > out.txt
"""
    commands = parse_specinvoke(text, RUN_DIR)
    command = commands[0]
    assert command.argv == ["/usr/bin/cat"]
    assert command.stdin == Path("/tmp/input.txt")
    assert command.stdout == Path("/tmp/out.txt")


def test_attached_redirection() -> None:
    text = """\
# Starting run for copy #0
cd /tmp
/usr/bin/true >out.txt 2>/dev/null
"""
    command = parse_specinvoke(text, RUN_DIR)[0]
    assert command.argv == ["/usr/bin/true"]
    assert command.stdout == Path("/tmp/out.txt")
    assert command.stderr == Path("/dev/null")


def test_no_run_marker_yields_nothing() -> None:
    text = """\
# Environment in effect for these runs:
HOME=/home/user
"""
    assert parse_specinvoke(text, RUN_DIR) == []


def test_unknown_redirection_shape_is_rejected() -> None:
    text = """\
# Starting run for copy #0
cd /tmp
/usr/bin/true >
"""
    with pytest.raises(SpecError):
        parse_specinvoke(text, RUN_DIR)
