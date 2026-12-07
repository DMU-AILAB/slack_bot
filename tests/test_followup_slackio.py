from src import followup, slack_io

LAST = [{"id": "1", "title": "포항 MICE 해커톤", "url": "u1"}, {"id": "2", "title": "의료 AI 대회", "url": "u2"}]


def test_contest_followup_by_ordinal():
    ch, q = followup.resolve("두 번째 공고 시상 내역 알려줘", "contest", LAST)
    assert ch == "contest" and q.startswith("의료 AI 대회") and "시상" in q
    assert followup.resolve("첫 번째 공고 자격", "contest", LAST)[1].startswith("포항 MICE 해커톤")
    assert followup.resolve("다섯 번째 공고", "contest", LAST) is None      # 범위 밖
    assert followup.resolve("두 번째 공고", None, LAST) is None             # 이전 결과 없음


def test_coding_followup_that_problem():
    last = [{"id": "181936", "platform": "programmers", "title": "공배수", "url": "u"}]
    ch, q = followup.resolve("그 문제 힌트만 줘", "coding", last)
    assert ch == "coding" and "181936번" in q and "힌트" in q


def test_split_message_keeps_code_fences_balanced():
    text = "머리\n\n" + "```python\n" + "\n".join(f"x{i} = {i}" for i in range(400)) + "\n```\n\n끝"
    parts = slack_io.split_message(text, 500)
    assert len(parts) > 1 and all(len(p) <= 520 for p in parts)
    assert all(p.count("```") % 2 == 0 for p in parts)


def test_short_message_not_split():
    assert slack_io.split_message("안녕", 3500) == ["안녕"]


# ---------------------------------------------------------------- 지시어로 이어 묻기(직전 답이 공고 한 건일 때)
ONE = [{"id": "1", "title": "춘천MBC AI영상 공모전", "url": "https://linkareer.com/activity/1"}]
TWO = ONE + [{"id": "2", "title": "선봄 AI 박람회", "url": "https://linkareer.com/activity/2"}]


def test_demonstrative_followup_binds_to_the_single_previous_contest():
    assert followup.resolve("그럼 이 공모전 시상 내역은?", "contest", ONE) == ("contest", "춘천MBC AI영상 공모전 시상 내역은?")
    assert followup.resolve("그거 참가 자격 알려줘", "contest", ONE) == ("contest", "춘천MBC AI영상 공모전 참가 자격 알려줘")
    assert followup.resolve("그럼 시상은?", "contest", ONE) == ("contest", "춘천MBC AI영상 공모전 시상은?")


def test_demonstrative_followup_does_not_hijack_new_topics_or_ambiguous_lists():
    assert followup.resolve("그럼 해커톤 공모전 알려줘", "contest", ONE) is None          # 새 주제: 항목을 묻는 말이 아니므로 이어받지 않는다
    assert followup.resolve("그럼 이 공모전 시상 내역은?", "contest", TWO) is None         # 여러 건이면 어느 것인지 모호(순서로 말해야 함)
    assert followup.resolve("그럼 두 번째 공고 시상은?", "contest", TWO) == ("contest", "선봄 AI 박람회 시상은?")   # 순서 지시는 그대로 동작
    assert followup.resolve("그럼 이 공모전 시상 내역은?", None, None) is None


def test_post_answer_without_thread_posts_continuation_in_the_channel():
    """DM 최상위 대화는 스레드 없이 이어 쓴다: 긴 답의 나머지 조각에 thread_ts를 붙이지 않는다."""
    from src import slack_io

    class Fake:
        def __init__(self):
            self.updates, self.posts = [], []

        def chat_update(self, **kw):
            self.updates.append(kw)

        def chat_postMessage(self, **kw):
            self.posts.append(kw)
    long_text = "\n\n".join(f"문단 {i} " + "가" * 900 for i in range(8))
    c = Fake()
    slack_io.post_answer(c, "D1", None, "111.1", long_text)
    assert len(c.updates) == 1 and c.posts and all("thread_ts" not in p for p in c.posts)
    c2 = Fake()
    slack_io.post_answer(c2, "C1", "222.2", "111.1", long_text)
    assert c2.posts and all(p["thread_ts"] == "222.2" for p in c2.posts)
