def test_after_winners_analysis_follow_up_does_not_reuse_winning_works_as_contests():
    from src import graph
    from src.followup import resolve
    out = graph.w_compose({"entries": [{"url": "https://ex.com/a", "work": "수상작 A"}], "q": "AI 해커톤 수상작"})
    assert out["last_channel"] == "winners"
    assert resolve("그럼 시상은?", out["last_channel"], out["last_results"]) is None
    assert resolve("첫 번째 시상은?", out["last_channel"], out["last_results"]) is None
