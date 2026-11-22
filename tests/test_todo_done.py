"""打「已完成」劃掉待辦＋待辦的各種說法。"""
from datetime import date

import pytest

import todo_done
import todo_parse

TODAY = date(2026, 11, 22)  # 週日


@pytest.mark.parametrize("text,arg", [
    ("已完成", ""), ("完成了", ""), ("做完了！", ""), ("搞定", ""), ("done", ""),
    ("已完成 3", "3"), ("完成 [3]", "[3]"), ("麵包已完成", "麵包"), ("拿麵包 搞定了", "拿麵包"),
    ("待辦完成", ""),
])
def test_match(text, arg):
    assert todo_done.match(text) == arg


@pytest.mark.parametrize("text", ["好了", "OK", "午餐 120", "我今天好累", ""])
def test_not_done(text):
    assert todo_done.match(text) is None


def _t(i, text, start=None):
    return {"id": i, "text": text, "start": start, "end": None}


def test_bare_picks_the_only_due_one():
    todos = [_t(0, "拿咖啡乳酪麵包", date(2026, 11, 17)), _t(1, "回淡水", date(2026, 11, 27))]
    assert todo_done.resolve(todos, "", TODAY) == ("one", todos[0])


def test_bare_with_many_due_asks():
    todos = [_t(0, "a", TODAY), _t(1, "b", date(2026, 11, 20))]
    kind, cands = todo_done.resolve(todos, "", TODAY)
    assert kind == "many" and [t["id"] for t in cands] == [1, 0]


def test_bare_single_undated_todo():
    todos = [_t(4, "買衛生紙")]
    assert todo_done.resolve(todos, "", TODAY) == ("one", todos[0])


def test_by_id_and_keyword():
    todos = [_t(2, "回淡水拿小太陽"), _t(3, "繳電費")]
    assert todo_done.resolve(todos, "3", TODAY)[1]["id"] == 3
    assert todo_done.resolve(todos, "小太陽", TODAY)[1]["id"] == 2
    assert todo_done.resolve(todos, "報告", TODAY) == ("none", [])


@pytest.mark.parametrize("text,due,rest", [
    ("回淡水拿小太陽 下禮拜五", date(2026, 11, 27), "回淡水拿小太陽"),
    ("下個禮拜五前回淡水拿小太陽", date(2026, 11, 27), "回淡水拿小太陽"),
    ("下星期的五 回淡水", date(2026, 11, 27), "回淡水"),
    ("這週末去爬山", TODAY, "去爬山"),
    ("下禮拜交報告", date(2026, 11, 27), "交報告"),
    ("月底繳卡費", date(2026, 11, 30), "繳卡費"),
    ("下個月初續約", date(2026, 12, 1), "續約"),
    ("25號 繳電費", date(2026, 11, 25), "繳電費"),
    ("明天早上 買早餐", date(2026, 11, 23), "買早餐"),
    ("今天晚上洗衣服", TODAY, "洗衣服"),
    ("3天內回信", date(2026, 11, 25), "回信"),
    ("兩個禮拜後回診", date(2026, 12, 6), "回診"),
    ("一個月後換濾心", date(2026, 12, 22), "換濾心"),
    ("過兩天打給媽", date(2026, 11, 24), "打給媽"),
])
def test_more_date_phrases(text, due, rest):
    start, end, left = todo_parse.parse_dates(text, TODAY)
    assert (start, left) == (due, rest)


def test_bare_number_still_not_a_date():
    assert todo_parse.parse_dates("買915號的東西", TODAY)[0] is None


@pytest.mark.parametrize("text,body", [
    ("待辦 回淡水", "回淡水"), ("代辦 回淡水", "回淡水"), ("待辦：回淡水", "回淡水"),
    ("加待辦 回淡水", "回淡水"), ("代辦回淡水", "回淡水"),
])
def test_group_todo_aliases(text, body):
    import couple_ledger
    m = couple_ledger._TODO_RE.match(text) or couple_ledger._TODO_RE_TIGHT.match(text)
    assert m and m.group(1).strip() == body
