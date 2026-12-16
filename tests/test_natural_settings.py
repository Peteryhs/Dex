import pytest

from dex.config import Config
from dex.nlp.splitter import split
from dex.nlp.system import parse_system
from dex.storage.db import Database
from tests.test_round3 import make_engine


@pytest.mark.parametrize(
    ("phrase", "expected"),
    [
        ("make the screen a little dimmer", ("brightness_step", -5)),
        ("I need it quieter", ("volume_step", -10)),
        ("turn volume down a bit", ("volume_step", -5)),
        ("max brightness", ("brightness_set", 100)),
        ("set brightness to half", ("brightness_set", 50)),
        ("volume to minimum", ("volume_set", 0)),
    ],
)
def test_natural_settings(phrase: str, expected: tuple[str, int]) -> None:
    assert parse_system(phrase) == expected


async def test_combined_settings(config: Config, db: Database) -> None:
    engine, system, *_ = make_engine(config, db)
    result = await engine.run("set the volume to twenty and brightness to half")
    assert result.ok
    assert system.calls == [("volume_set", 20), ("brightness_set", 50)]


@pytest.mark.parametrize(
    "phrase",
    [
        "type max brightness and volume to half",
        "search for max brightness and volume to half",
    ],
)
def test_literal_sink_is_preserved(phrase: str) -> None:
    assert split(phrase) == [phrase]
    assert parse_system(phrase) is None
