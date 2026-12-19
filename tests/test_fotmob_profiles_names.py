from db import fotmob_profiles as P


def test_arabic_map_uses_known_ids_not_fetched_ones():
    """2026-12-18: every club and player fetch was refused, and the names file went out with no clubs and no players."""
    parts = {"10261": "نيوكاسل يونايتد", "760359": "هارفي بارنز", "1": "غيره"}
    got = P.arabic_map(parts, [10261, 999], {"760359", 5})
    assert got == {"teams": {"10261": "نيوكاسل يونايتد"}, "players": {"760359": "هارفي بارنز"}}


def test_matcher_drops_an_empty_cached_map(tmp_path):
    """The empty map of 2026-12-18 sat in the journal's carried cache; a fresh full one must replace it at once."""
    import json
    from news import media as M

    class St:
        def get_json(self, k):
            return {"teams": {"10261": "نيوكاسل يونايتد"}, "players": {"760359": "هارفي بارنز"}} if k == "history/fm/names_ar.json" else None

        def get_state(self, k, default=None):
            return default

    (tmp_path / "fm_names_ar.json").write_text('{"teams": {}, "players": {}}', encoding="utf-8")
    M.load_names(St(), set(), cache_dir=str(tmp_path))
    assert json.loads((tmp_path / "fm_names_ar.json").read_text(encoding="utf-8"))["players"] == {"760359": "هارفي بارنز"}
