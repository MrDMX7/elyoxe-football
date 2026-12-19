from db import fotmob_profiles as P


def test_arabic_map_uses_known_ids_not_fetched_ones():
    """2026-12-18: every club and player fetch was refused, and the names file went out with no clubs and no players."""
    parts = {"10261": "نيوكاسل يونايتد", "760359": "هارفي بارنز", "1": "غيره"}
    got = P.arabic_map(parts, [10261, 999], {"760359", 5})
    assert got == {"teams": {"10261": "نيوكاسل يونايتد"}, "players": {"760359": "هارفي بارنز"}}
