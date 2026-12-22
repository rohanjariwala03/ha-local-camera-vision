"""Known vehicles: plates compared letters and digits only, one misread character forgiven on longer plates."""

from __future__ import annotations

from custom_components.blink_instant_events.ai.pipeline import summarize
from custom_components.blink_instant_events.ai.plates import distance, matches, normalize


def test_matching() -> None:
    assert normalize("hb-ab 123") == "HBAB123"
    assert (distance("ABC123", "ABC123"), distance("A8C123", "ABC123"), distance("ABC12", "ABC123")) == (0, 1, 1)
    known = {"HBAB123": "Alex's car", "KL5": "Scooter", "ZZ1": "Van"}
    assert matches(["HB-AB 128"], known) == ["Alex's car"]  # one character off on a long plate
    assert matches(["HBAB1"], known) == []  # two off
    assert matches(["KL6"], known) == []  # short plates must be exact
    assert matches(["ZZ1", "KL5", "HBAB123", "HBAB123"], known) == ["Alex's car", "Scooter", "Van"]
    assert matches([], known) == []


def test_summary_names_the_vehicle() -> None:
    frame = {"faces": [], "objects": [{"label": "car", "group": "vehicle", "score": 0.9, "box": [0, 0, 9, 9]}]}
    answer = summarize([frame], vehicles=["Alex's car"])
    assert (answer["summary"], answer["vehicles"]) == ("Alex's car", ["Alex's car"])
    assert {"vehicle", "known_vehicle"} <= set(answer["labels"])
    assert summarize([frame])["summary"] == "A vehicle"
