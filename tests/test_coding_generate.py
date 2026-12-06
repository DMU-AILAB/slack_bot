

def test_module_list_only_shown_after_blocked_import():
    from src.coding import generate as G
    from src.coding.problems import Problem
    p = Problem(platform="programmers", problem_id="1", title="t", url="u", statement="s", params=["a"], kind="function")
    assert "사용할 수 있는 모듈" not in G._rules(p)
    assert "사용할 수 있는 모듈" in G._rules(p, show_modules=True)


def test_tidy_hints_normalizes_model_formatting():
    from src.coding.generate import tidy_hints
    raw = "**힌트 1:** 두 수의 차를 계산합니다.\n\n**힌트 2:**  `a - b`는 간단합니다.\n\n힌트는 3:  범위를 고려합니다.\n핵심 개념: 사칙연산"
    assert tidy_hints(raw) == ("*힌트 1*  두 수의 차를 계산합니다.\n*힌트 2*  `a - b`는 간단합니다.\n*힌트 3*  범위를 고려합니다.\n*핵심 개념*  사칙연산")
    assert tidy_hints("그냥 문장입니다.") == "그냥 문장입니다."                      # 형식을 못 읽으면 건드리지 않는다


def test_tidy_approach_drops_boilerplate_and_dangling_tail():
    from src.coding.generate import tidy, tidy_approach
    assert tidy("**굵게** 글") == "*굵게* 글"
    out = tidy_approach("다음은 주어진 문제에 대한 Python 3 코드를 작성한 것입니다.\n\n함수는 두 정수를 받아 차를 반환합니다. 입력값의 범위가 -50000과 50000 사이인 경우")
    assert out == "함수는 두 정수를 받아 차를 반환합니다." and "다음은" not in out
    done = "먼저 정렬하고 투 포인터로 합을 찾습니다."
    assert tidy_approach(done) == done                                           # 온전한 문장은 그대로
