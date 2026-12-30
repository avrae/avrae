import pytest

from cogs5e.sheets.beyond import BeyondSheetParser


def ddb_attack(attack_id, name):
    return {
        "id": attack_id,
        "typeId": 1439493548,
        "name": name,
        "desc": "",
        "toHit": 5,
        "damage": "1d4+3[piercing]",
        "saveDc": None,
        "saveStat": None,
        "activationType": 1,
    }


def process_attack_names(names):
    parser = BeyondSheetParser("1")
    parser.character_data = {"attacks": [ddb_attack(i, name) for i, name in enumerate(names)]}
    return [attack.name for _, attack in parser._process_attacks()]


@pytest.mark.parametrize(
    "names, expected",
    [
        (["Dagger"], ["Dagger"]),
        (["Dagger", "Dagger"], ["Dagger", "Dagger 2"]),
        (["Dagger", "Dagger", "Dagger"], ["Dagger", "Dagger 2", "Dagger 3"]),
        (["Dagger", "Dagger", "Dagger", "Dagger"], ["Dagger", "Dagger 2", "Dagger 3", "Dagger 4"]),
        (["Dagger", "Dart", "Dagger", "Dart", "Dagger"], ["Dagger", "Dart", "Dagger 2", "Dart 2", "Dagger 3"]),
        # an attack the player already named "Dagger 2" keeps its name
        (["Dagger", "Dagger 2", "Dagger"], ["Dagger", "Dagger 2", "Dagger 3"]),
    ],
)
def test_duplicate_attack_names_are_numbered_uniquely(names, expected):
    assert process_attack_names(names) == expected
