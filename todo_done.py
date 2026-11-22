"""打「已完成」就把待辦劃掉，不用先叫出清單再按按鈕。

早上 9 點的「今天要做的事」推播之後，最順手的回法就是直接回一句
「已完成」。認得的說法放寬（已完成／完成了／做完了／搞定…），
也認「已完成 3」「麵包已完成」這種帶編號或關鍵字的。

要劃哪一件：
  帶編號 → 那一件
  帶字   → 內容包含那些字的那一件（剛好一件才劃）
  只說「已完成」→ 今天到期＋逾期的剛好一件就劃；沒有到期的、整份清單
                  只有一件也劃；其他情況回清單卡讓人按。
猜不準就回清單，不亂劃 —— 劃錯一件比多按一下糟。
"""

import re

# 單獨一句就算數的說法。不收「好了」「OK」：群組聊天太常講，會誤劃。
_DONE_WORDS = (
    "已經完成了", "已經完成", "已完成", "完成了", "完成啦", "完成",
    "做完了", "做完啦", "做完", "做好了", "弄好了", "辦好了", "處理好了",
    "搞定了", "搞定啦", "搞定", "done", "Done", "DONE",
)
_WORDS = "|".join(re.escape(w) for w in _DONE_WORDS)
_PREFIX_RE = re.compile(r"^(?:" + _WORDS + r")[\s:：，,!！。~]*(.*)$", re.S)
_SUFFIX_RE = re.compile(r"^(.+?)\s*(?:" + _WORDS + r")[\s!！。~]*$", re.S)
_ID_RE = re.compile(r"^\[?#?(\d{1,4})\]?(?:號|件)?$")


def match(text):
    """是「做完了」這類訊息就回參數字串（可能是 ''），不是回 None。"""
    t = (text or "").strip().lstrip("/").strip()
    if not t or len(t) > 40:
        return None
    m = _PREFIX_RE.match(t)
    if m:
        return m.group(1).strip()
    m = _SUFFIX_RE.match(t)
    if m:
        arg = m.group(1).strip(" 了的，,")
        # 「待辦完成」「全部完成」不是在講哪一件
        if arg in ("待辦", "代辦", "全部", "都", "我", "我已經", "已經", "我都"):
            return ""
        return arg
    return None


def resolve(todos, arg, today):
    """→ ('one', 待辦) / ('many', [候選]) / ('none', [])。純邏輯，不碰網路。"""
    import personal

    if not todos:
        return "none", []
    arg = (arg or "").strip()
    if arg:
        m = _ID_RE.match(arg)
        if m:
            tid = int(m.group(1))
            hit = [t for t in todos if t["id"] == tid]
            return ("one", hit[0]) if hit else ("none", [])
        key = arg.strip("「」\"' ")
        hit = [t for t in todos if key in t["text"] or (len(t["text"]) >= 2 and t["text"] in key)]
        if len(hit) == 1:
            return "one", hit[0]
        # 對不到任何一件 → 多半是在聊別的（「我報告完成了」），當沒聽到
        return ("many", hit) if hit else ("none", [])

    due = [t for t in todos if personal._deadline(t) and personal._deadline(t) <= today]
    due.sort(key=personal._deadline)
    if len(due) == 1:
        return "one", due[0]
    if due:
        return "many", due
    if len(todos) == 1:
        return "one", todos[0]
    return "many", list(todos)


def reply(owner, arg):
    """owner：群組 ID 或使用者 ID（跟 personal 的待辦清單主人一致）。"""
    import personal
    from flex_builder import todo_list_flex
    from tz_utils import today_tpe

    todos = personal.list_todos(owner)
    kind, found = resolve(todos, arg, today_tpe())
    if kind == "one":
        if personal.complete_todo(owner, found["id"]):
            left = len(todos) - 1
            tail = f"\n還有 {left} 件" if left else "\n待辦全部清空了 🎉"
            return f"✅ 已完成 [{found['id']}] {found['text']}{tail}"
        return f"找不到編號 {found['id']} 的待辦（可能已經完成了）"
    if kind == "none":
        if arg and not _ID_RE.match(arg):
            return None          # 帶字但對不到 → 不是在講待辦，不回話
        return "現在沒有這件待辦。" if arg else "現在沒有待辦。"
    return ["哪一件做完了？按「完成」就好", todo_list_flex(found, limit=None)]
