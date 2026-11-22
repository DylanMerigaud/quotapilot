"""Every python block of the README runs as written, alone, in a fresh namespace.

A reader copies one block, not the page: a block that leans on names defined in an earlier
block fails for them (and fails the hub's library harness, gate E2, which runs each block in
its own process). This test holds that contract in the library's own suite.
"""

import re
from pathlib import Path

import pytest

README = Path(__file__).resolve().parent.parent / "README.md"
BLOCKS = re.findall(r"```python\n(.*?)```", README.read_text(encoding="utf-8"), re.S)


def test_the_readme_has_python_blocks():
    assert len(BLOCKS) >= 2


@pytest.mark.parametrize("index", range(len(BLOCKS)))
def test_readme_block_runs_alone(index, capsys):
    exec(compile(BLOCKS[index], f"README block {index + 1}", "exec"), {"__name__": "__readme__"})
    assert capsys.readouterr().out
