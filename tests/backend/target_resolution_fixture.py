from pathlib import Path

_FIXTURES = Path(__file__).parents[1] / "fixtures" / "backend"


def load_target_resolution_help() -> tuple[str, str, frozenset[str]]:
    sender = (_FIXTURES / "doubletake-0.5-source-help.txt").read_text()
    ctl = (_FIXTURES / "doubletake-ctl-0.5-target-resolution-help.txt").read_text()
    tokens = frozenset(
        (_FIXTURES / "doubletake-0.5-target-resolution-capabilities.txt")
        .read_text().splitlines()
    )
    return sender, ctl, tokens
