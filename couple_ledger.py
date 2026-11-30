"""
情侶記帳群組：在群組裡直接打「午餐 120」就記進 Notion「共同帳本」。

跟私訊的「記一筆」是兩條線：
  私訊   → 交易明細（我的帳；共同只記我那半）
  本群組 → 共同帳本（兩個人的帳；記整筆，誰付的另外記，月底結算）

預設是共同 —— 這個群組存在的理由就是記一起花的錢。尾巴寫「個人」或
「單人」才是自己的，那種只記錄、不列入結算。

哪個群組是記帳群組由 COUPLE_GROUP_ID 決定。在群組裡打「記帳群組」
會回這個群組的 ID（只有 ADMIN_LINE_USER_ID 本人打才回）。
"""

import os
import re
import time

# 跟 command_router._QUICK_ENTRY_RE 同一個形狀，多吃一個可有可無的
# 「記一筆」前綴。不共用那支：兩邊的分攤預設相反，綁在一起改一邊會壞另一邊。
_ENTRY_RE = re.compile(
    r"^(?:記一筆|記帳)?\s*(?=[^\d])(.{1,12}?)\s*(\d+(?:\.\d+)?)\s*(?:元|塊)?"
    r"\s*(個人|單人|共同)?$")
_CJK_RE = re.compile(r"[一-鿿]")
_MENU_RE = re.compile(r"^(?:記一筆|記帳)\s*(.*)$")

_SETUP_KEYWORDS = {"記帳群組", "設定記帳群組"}
_SETTLE_KEYWORDS = {"結算", "本月結算", "這個月結算"}
_SETTLE_LAST_KEYWORDS = {"上個月結算", "上月結算"}
_RECENT_KEYWORDS = {"共同明細", "最近", "明細", "最近幾筆"}
_UNDO_KEYWORDS = {"撤銷", "刪掉上一筆", "刪除上一筆", "取消上一筆", "記錯了"}
_HELP_KEYWORDS = {"記帳說明", "記帳教學"}
_PANEL_KEYWORDS = {"選單", "面板", "記帳選單"}
_LOG_KEYWORDS = {"編輯紀錄", "異動紀錄", "修改紀錄", "紀錄"}
# 「午餐 120 小美付」：尾巴「某某付」= 幫某某記。名字要在記帳成員名單上
_PAYER_SUFFIX_RE = re.compile(r"^(.*\S)\s+(\S{1,12})付$")
_CHART_RE = re.compile(r"^(?:圖表|圓餅圖|圓餅|統計)(?:\s*(.+))?$")
# 「10月圖表」「上個月圖表」：月份寫在前面也要認
_CHART_PREFIX_RE = re.compile(r"^(.+?)\s*的?(?:圖表|圓餅圖|圓餅|統計)$")
# 「幫陳小螢記 要買麵包 11/2」：沒有金額的「幫某某記」是替對方記一件待辦
_TODO_FOR_RE = re.compile(r"^幫\s*@?(\S{1,12}?)\s*記\s*[：:]?\s*(.+)$", re.S)
# re.S：「待辦」換行接一串清單也要認得，不然整段掉到私訊指令那邊
# 「代辦」「待辦：」「加待辦」也認：每次打的字不一樣，不要逼人照範例格式
_TODO_RE = re.compile(r"^(?:加|新增)?(?:待辦事項|代辦事項|待辦|代辦|帶辦|todo)(?:[\s:：，,]+(.*))?$",
                      re.IGNORECASE | re.S)
_TODO_RE_TIGHT = re.compile(r"^(?:加|新增)?(?:待辦|代辦)(?!清單|事項)(\S.*)$", re.S)
# 「記 今天晚上要預約銀行」：「記」後面一定要空白或冒號，才不會吃到「記一筆」「記帳」
_JOT_RE = re.compile(r"^記(?:\s+|\s*[：:]\s*)(.+)$", re.S)

HELP_TEXT = (
    "💑 共同記帳怎麼用\n\n"
    "直接打就好，不用打「記一筆」：\n"
    "　午餐 120　　← 共同，兩人平分\n"
    "　衣服 990 個人　← 自己的，不列入結算（單人也可以）\n"
    "　午餐 120 @小美　← 幫小美記（小美付的），也可以打「午餐 120 小美付」\n\n"
    "其他：\n"
    "　記一筆　　← 跳常記的按鈕，按一下就記好\n"
    "　結算　　　← 這個月誰該給誰多少\n"
    "　上個月結算 / 結算 9月　← 看任何一個月\n"
    "　最近　　　← 最近 10 筆，每筆都能按「編輯」改或刪\n"
    "　撤銷　　　← 刪掉你自己記的最後一筆\n"
    "　編輯紀錄　← 誰在什麼時候新增、改了、刪了哪一筆\n"
    "　成員　　　← 看誰是管理員（設管理員 @某人）\n"
    "　圖表　　　← 本月共同支出圓餅圖（圖表 9月 看別的月）" + chr(10) +
    "　選單　　　← 叫出按鈕卡，長按設成公告就會釘在最上面\n\n"
    "兩人共用的待辦：\n"
    "　待辦 買衛生紙　← 新增（換行打很多行＝一次加很多件）\n"
    "　記 今晚預約銀行　← 一樣是新增待辦（有金額的「記 午餐 120」照樣記帳）\n"
    "　幫小螢記 要買麵包 11/2　← 記一件小螢的事，日期一起記\n"
    "　待辦　　　　　← 看清單，按「完成」就劃掉\n\n"
    "群組提醒（時間到推到這個群組）：\n"
    "　提醒 明天 18:00 小螢去關車門\n"
    "　提醒 30 分鐘後 出門　　提醒　← 看清單\n\n"
    "沒指定的話，誰打的字就算誰付的錢。私訊或表單記成「共同」的、" + chr(10) +
    "全聯刷卡，也會自動同步過來（算你付的）。" + chr(10) + chr(10) +
    "結算：每筆共同的錢兩人各出一半，" + chr(10) +
    "多付的人收回差額 —— 只看當月，月與月分開算。"
)


def couple_group_id():
    return os.environ.get("COUPLE_GROUP_ID", "").strip()


def is_couple_chat(ctx):
    gid = couple_group_id()
    return bool(ctx and gid
                and ctx.get("source_type") in ("group", "room")
                and ctx.get("group_id") == gid)


def setup_reply(text, ctx):
    """「記帳群組」→ 回這個群組的 ID，給使用者貼進 Infisical。

    只回本人：群組 ID 不是機密，但任何群組成員一打就跳一串亂碼，
    家人群組裡會很莫名其妙。
    """
    if (text or "").strip().lstrip("/") not in _SETUP_KEYWORDS:
        return None
    if not ctx or ctx.get("source_type") not in ("group", "room"):
        return None
    admin = os.environ.get("ADMIN_LINE_USER_ID", "")
    if not admin or ctx.get("user_id") != admin:
        return None
    gid = ctx.get("group_id") or ""
    if gid and gid == couple_group_id():
        return "✅ 這個群組已經是記帳群組了。打「記帳說明」看怎麼用。"
    return ("這個群組的 ID：\n\n"
            f"{gid}\n\n"
            "把它貼到 Infisical 的 COUPLE_GROUP_ID，部署完之後\n"
            "這個群組打「午餐 120」就會記進共同帳本。")


def parse_entry(text):
    """「午餐 120」/「記一筆 晚餐 600 個人」→ {item, total, kind}。不是記帳回 None。"""
    m = _ENTRY_RE.match((text or "").strip())
    if not m:
        return None
    item = m.group(1).strip()
    if not item or not _CJK_RE.search(item):
        return None
    total = float(m.group(2))
    total = int(total) if total == int(total) else total
    if total <= 0:
        return None
    kind = "個人" if m.group(3) in ("個人", "單人") else "共同"
    return {"item": item, "total": total, "kind": kind}


# ── 快取（給按鈕用；理由同 command_router._TXN_CACHE）───────────
_CACHE = {"at": 0.0, "rows": None}
_CACHE_TTL = 600


def _cached_rows():
    import notion_db
    now = time.monotonic()
    if _CACHE["rows"] is None or now - _CACHE["at"] > _CACHE_TTL:
        _CACHE["rows"] = notion_db.couple_load()
        _CACHE["at"] = now
    return _CACHE["rows"]


def warm_cache():
    import notion_db
    if couple_group_id() and notion_db.is_configured():
        _cached_rows()


def _as_txns(rows):
    """共同帳本的列 → finance_report 統計函式吃的形狀，按鈕邏輯整套沿用。"""
    return [{"source": "手動", "direction": "支出", "date": r.get("date"),
             "shop": r.get("item"), "total": r.get("total"),
             "amount": r.get("total"), "split_type": r.get("kind")}
            for r in rows or []]


def suggestions(limit_items=13):
    """表單與按鈕用的建議：一鍵組合、常記品項、各品項常用金額。"""
    import finance_report as fr
    txns = _as_txns(_cached_rows())
    items = fr.frequent_expense_items(txns, limit=limit_items)
    return {
        "combos": [{"item": s, "total": t, "kind": k}
                   for s, t, k in fr.frequent_combos(txns)],
        "items": items,
        "amounts": {i: fr.frequent_amounts(txns, i, limit=6) for i in items},
    }


# ── 記帳 ─────────────────────────────────────────────────

def _name(user_id, group_id=None):
    """LINE 暱稱。查不到留空 —— 錢的紀錄比名字重要，結算靠 ID 不靠名字。"""
    import line_sender
    return line_sender.group_member_name(group_id or couple_group_id(), user_id) or ""


def record(entry, user_id, group_id=None, source="LINE", payer_id=None):
    # source 是舊的內部值（LINE / 表單），寫入時由 sources.couple_display 換成顯示名稱
    """寫進共同帳本。回 (成功與否, 寫入的列)。

    記錄人 = 打字的人；付款人預設也是他，有指定（@某人、表單選別人）就是被指定的人。
    """
    import finance_report
    import notion_db
    from tz_utils import today_tpe

    payer_id = payer_id or user_id or ""
    recorder = _name(user_id, group_id)
    payer = recorder if payer_id == user_id else _name(payer_id, group_id)
    row = {
        "date": entry.get("date") or today_tpe().isoformat(),
        "item": entry["item"],
        "total": entry["total"],
        "kind": entry["kind"],
        "helped": entry.get("helped") or 0,
        "other": _other_name(payer_id) if entry.get("helped") else "",
        "payer": payer,
        "payer_id": payer_id,
        "recorder": recorder,
        "recorder_id": user_id or "",
        "category": finance_report.guess_category(entry["item"]),
        "source": source,
    }
    page_id = notion_db.couple_add(row)
    if not page_id:
        return False, row
    row["page_id"] = page_id
    if _CACHE["rows"] is not None:
        _CACHE["rows"] = [row] + list(_CACHE["rows"])
    _log("新增", user_id, recorder, row, describe(row))
    return True, row


def _other_name(payer_id):
    """付款人以外的那位記帳成員叫什麼。查不到寫「對方」—— 確認訊息兩個人都看得到，寫名字比「對方」清楚。"""
    try:
        import couple_members
        names = [m["name"] for m in couple_members.for_form() if m["id"] != payer_id]
    except Exception:
        names = []
    return names[0] if len(names) == 1 else "對方"


def owed_to_payer(row):
    """這筆另一個人要還付款人多少：幫對方付的全額 + 共同部分的一半。"""
    total = row.get("total") or 0
    helped = min(max(row.get("helped") or 0, 0), total)
    rest = total - helped
    return helped + (rest / 2 if row.get("kind") != "個人" else 0)


def confirm_text(row):
    who = row.get("payer") or "你"
    by = ""
    if row.get("recorder_id") and row.get("recorder_id") != row.get("payer_id"):
        by = f"，{row.get('recorder') or '別人'}記"
    helped = row.get("helped") or 0
    if helped:
        owe = owed_to_payer(row)
        other = row.get("other") or "對方"
        if helped >= row["total"]:
            how = f"全部幫{other}付"
        else:
            how = f"其中幫{other}付 NT${_fmt(helped)}，剩下{'平分' if row['kind'] != '個人' else '是' + who + '的'}"
        return f"✅ {row['item']} NT${row['total']:,}（{who}付・{how}，{other}要還{who} NT${_fmt(owe)}{by}）"
    if row["kind"] == "個人":
        return f"✅ {row['item']} NT${row['total']:,}（{who} 個人，不列入結算{by}）"
    return f"✅ {row['item']} NT${row['total']:,}（共同・{who}付{by}）"


def describe(row):
    """一筆帳的一行摘要，紀錄與訊息共用。"""
    who = row.get("payer") or "?"
    helped = row.get("helped") or 0
    extra = f"・其中幫對方付 {_fmt(helped)}" if helped else ""
    return (f"{(row.get('date') or '')[5:]} {row.get('item')} "
            f"NT${_fmt(row.get('total') or 0)} {row.get('kind') or '共同'}・{who}付{extra}")


# ── 編輯 / 刪除 / 異動紀錄 ───────────────────────────────

def _log(action, actor_id, actor, row, detail):
    """寫一條異動紀錄。失敗不影響帳本身 —— notion_db 那邊已經吞掉例外。"""
    import notion_db
    from tz_utils import now_tpe
    try:
        notion_db.couple_log_add({
            "at": now_tpe().isoformat(timespec="seconds"),
            "action": action,
            "actor": actor or _name(actor_id),
            "actor_id": actor_id or "",
            "entry_id": row.get("page_id") or "",
            "summary": f"{action} {row.get('item') or ''}".strip(),
            "detail": detail,
        })
    except Exception as e:
        print(f"共同帳本紀錄寫入失敗：{e}")


_FIELD_LABELS = (("item", "品項"), ("total", "金額"), ("date", "日期"),
                 ("kind", "類型"), ("payer", "付款人"), ("helped", "幫對方付"))


def _diff(old, new):
    parts = []
    for key, label in _FIELD_LABELS:
        a, b = old.get(key), new.get(key)
        if key in ("total", "helped"):
            a, b = _fmt(a or 0), _fmt(b or 0)
        if a != b:
            parts.append(f"{label} {a or '（空）'}→{b or '（空）'}")
    return "、".join(parts)


def update_entry(page_id, changes, actor_id, actor=None):
    """改一筆共同帳本。changes: item/total/kind/date/payer_id。

    回 (成功與否, 給人看的訊息)。沒有任何變動也算成功，不寫紀錄。
    """
    import finance_report
    import notion_db

    old = notion_db.couple_get(page_id)
    if not old:
        return False, "找不到這筆，可能已經被刪掉了。"
    new = dict(old)
    for k in ("item", "total", "kind", "date"):
        if changes.get(k) not in (None, ""):
            new[k] = changes[k]
    if changes.get("helped") is not None:
        new["helped"] = changes["helped"]
    if changes.get("payer_id") and changes["payer_id"] != old.get("payer_id"):
        new["payer_id"] = changes["payer_id"]
        new["payer"] = _name(changes["payer_id"])
    diff = _diff(old, new)
    if not diff:
        return True, "沒有變動。"

    fields = {k: new[k] for k in ("item", "total", "kind", "date", "payer", "payer_id", "helped")
              if new.get(k) != old.get(k)}
    if "item" in fields:
        fields["category"] = finance_report.guess_category(new["item"])
    if not notion_db.couple_update(page_id, fields):
        return False, "寫入 Notion 失敗，請稍後再試。"
    _CACHE["rows"] = None
    actor = actor or _name(actor_id)
    _log("修改", actor_id, actor, new, diff)
    return True, f"✏️ {actor or '有人'}改了 {old.get('item')}：{diff}"


def delete_entry(page_id, actor_id, actor=None, row=None):
    """刪一筆（進 Notion 垃圾桶）並寫紀錄。回 (成功與否, 訊息)。"""
    import notion_db

    row = row or notion_db.couple_get(page_id)
    if not row:
        return False, "找不到這筆，可能已經被刪掉了。"
    if not notion_db.couple_delete(page_id):
        return False, "刪除失敗，請稍後再試。"
    if _CACHE["rows"] is not None:
        _CACHE["rows"] = [r for r in _CACHE["rows"] if r.get("page_id") != page_id]
    actor = actor or _name(actor_id)
    _log("刪除", actor_id, actor, row, describe(row))
    return True, f"🗑️ {actor or '有人'}刪了：{describe(row)}"


def log_text(limit=15):
    import notion_db
    rows = notion_db.couple_log_load(limit=limit)
    if not rows:
        return "還沒有任何異動紀錄。"
    icon = {"新增": "➕", "修改": "✏️", "刪除": "🗑️"}
    out = ["📜 編輯紀錄（新到舊）"]
    for r in rows:
        when = (r.get("at") or "")[5:16].replace("T", " ")
        out.append(f"{icon.get(r.get('action'), '・')} {when} {r.get('actor') or '?'}"
                   f"{_NL}　{r.get('detail') or r.get('summary') or ''}")
    return _NL.join(out)


# ── 從交易明細自動同步 ───────────────────────────────────

def mirror_txn(txn):
    """交易明細裡「共同」的那筆，同步一份到共同帳本。回 True 表示這次有寫入。

    付款人一律是你（ADMIN_LINE_USER_ID）：交易明細是你的帳 —— 你的信用卡、
    你私訊記的、你的表單 —— 錢都是你付的。金額用原始總額（整筆），結算
    時才分一半；交易明細的「金額」已經是你那半，拿它會少算一半。

    去重靠交易明細的 Fingerprint：國泰同步每天都會重跑，沒有去重的話
    同一筆全聯會每天多一筆。
    """
    import finance_report
    import line_sender
    import notion_db

    if not txn or txn.get("split_type") != "共同" or txn.get("direction") == "收入":
        return False
    gid = couple_group_id()
    admin = os.environ.get("ADMIN_LINE_USER_ID", "")
    # 在 Notion 手動新增的列沒有 Fingerprint，退而用頁面 ID 去重
    fp = txn.get("fingerprint") or txn.get("page_id")
    if not (gid and admin and fp):
        return False
    if notion_db.couple_has_source(fp):
        return False

    total = txn.get("total") if txn.get("total") is not None else txn.get("amount")
    if not total:
        return False
    item = (txn.get("shop") or txn.get("category") or "消費").strip()
    row = {
        "date": (txn.get("date") or "")[:10],
        "item": item,
        "total": int(total) if float(total) == int(total) else total,
        "kind": "共同",
        "payer": line_sender.group_member_name(gid, admin) or "",
        "payer_id": admin,
        "category": txn.get("category") or finance_report.guess_category(item),
        "source": "自動同步",
        "source_id": fp,
    }
    page_id = notion_db.couple_add(row)
    if not page_id:
        return False
    row["page_id"] = page_id
    if _CACHE["rows"] is not None:
        _CACHE["rows"] = [row] + list(_CACHE["rows"])
    return True


def mark_shared(txn):
    """把交易明細的一筆改成共同（金額改成我那半）並同步進共同帳本。

    只有「原始總額還沒填」時才砍半：那代表金額欄還是整筆。已經填過的
    （私訊記的共同、全聯自動規則）金額本來就是我那半，再砍會變四分之一。
    """
    import finance_report
    import notion_db

    t = dict(txn)
    if not t.get("total_set"):
        total = t.get("amount")
        if not total:
            return False
        half = finance_report.my_share_of(total)
        if not notion_db.transaction_set_split(t["page_id"], "共同", half, total):
            return False
        t.update(amount=half, total=total, total_set=True)
    elif t.get("split_raw") != "共同":
        if not notion_db.transaction_set_split(t["page_id"], "共同"):
            return False
    t["split_type"] = t["split_raw"] = "共同"
    mirror_txn(t)
    return True


def mark_personal(txn):
    """把交易明細的一筆改回個人：金額改回整筆、共同帳本裡同步的那筆刪掉。"""
    import notion_db

    total = txn.get("total") if txn.get("total") is not None else txn.get("amount")
    if not notion_db.transaction_set_split(txn["page_id"], "個人", total, total):
        return False
    fp = txn.get("fingerprint") or txn.get("page_id")
    mirror = notion_db.couple_find_by_source(fp) if fp else None
    if mirror:
        delete_entry(mirror, os.environ.get("ADMIN_LINE_USER_ID", ""))
    return True


_BOX = "Notion 勾選"     # 不知道是誰勾的，紀錄上寫這個


def couple_mark_personal(row):
    """共同帳本勾了「算個人」。

    從交易明細同步來的：改交易明細那筆（金額改回整筆），mark_personal 會順手
    把這筆刪掉 —— 不然明天重掃，交易明細還是共同，又會同步回來。
    群組 / 表單記的：沒有對應的交易明細，類型改成個人（留著、不列入結算）。
    """
    import notion_db

    admin = os.environ.get("ADMIN_LINE_USER_ID", "")
    if row.get("source_id"):
        txn = notion_db.transaction_find_by_source(row["source_id"])
        if txn and txn.get("page_id"):
            return mark_personal(txn)
        return delete_entry(row["page_id"], admin, _BOX, row=row)[0]   # 原本那筆已經不在了
    return update_entry(row["page_id"], {"kind": "個人"}, admin, _BOX)[0]


def sync_checked():
    """在 Notion 勾了「算共同」的，標成共同並記進共同帳本。排程每 5 分鐘跑。

    「算個人」先處理：兩格都勾的時候以個人為準（處理完算共同會被取消，
    下面那輪就撈不到了）。

    不重複記帳靠兩道：撈的條件是「勾了但分攤類型還不是共同」，處理完就不再
    符合；萬一中途失敗重跑，mirror_txn 會用 Fingerprint 查共同帳本有沒有這筆。
    收入不分攤，勾了也不動。
    """
    import notion_db

    n = 0
    for row in notion_db.couple_personal_pending():
        if row.get("page_id") and couple_mark_personal(row):
            n += 1
    for t in notion_db.transactions_personal_pending():
        if t.get("page_id") and mark_personal(t):
            n += 1
    for t in notion_db.transactions_checked_pending():
        if t.get("direction") == "收入" or not t.get("page_id"):
            continue
        if mark_shared(t):
            n += 1
    # 小螢那張表另外包一層：她的表權限或欄位出問題，不能拖垮我這邊的同步
    try:
        n += sync_partner_checked()
    except Exception as e:
        print(f"[couple] 小螢交易明細同步失敗（非致命）：{e}")
    return n


# ── 小螢交易明細：她在 Notion 勾的 ─────────────────────────

def _partner():
    """記帳成員裡不是主人的那一位 —— 小螢交易明細的錢是她付的。

    剛好一位才回；零位（名單還沒長出來）或多位（不知道是誰）都回 None，
    讓那幾筆留著下一輪再試，不要猜錯付款人 —— 猜錯結算就整個反過來。
    """
    import couple_members

    owner = couple_members.owner_id()
    others = [m for m in couple_members.load() if m.get("user_id") and m["user_id"] != owner]
    return others[0] if len(others) == 1 else None


def mirror_partner_txn(t, partner):
    """小螢交易明細的一筆記進共同帳本，付款人是她。回 True 表示這次有寫入。

    她的表存整筆，直接當原始總額。去重用她那筆的頁面 ID（她的表沒有 Fingerprint）。
    """
    import finance_report
    import line_sender
    import notion_db

    pid = t.get("page_id")
    if not pid or not t.get("amount") or notion_db.couple_has_source(pid):
        return False
    total = t["amount"]
    item = (t.get("item") or t.get("category") or "消費").strip()
    row = {
        "date": t.get("date") or "",
        "item": item,
        "total": int(total) if float(total) == int(total) else total,
        "kind": "共同",
        "payer": partner.get("name") or line_sender.group_member_name(
            couple_group_id(), partner["user_id"]) or "",
        "payer_id": partner["user_id"],
        "category": finance_report.guess_category(item),
        "source": "自動同步",
        "source_id": pid,
    }
    page_id = notion_db.couple_add(row)
    if not page_id:
        return False
    row["page_id"] = page_id
    if _CACHE["rows"] is not None:
        _CACHE["rows"] = [row] + list(_CACHE["rows"])
    return True


def sync_partner_checked():
    """小螢在她的交易明細勾「算共同／算個人」→ 對齊分攤類型，共同的記進共同帳本。

    跟我這邊同一套規則：兩格都勾以個人為準；改成個人時把共同帳本那筆拿掉。
    「可能跟仁和重複」的只標共同、不記帳本 —— 那筆錢我的交易明細已經有了。
    先記帳本、再改分攤類型：中途失敗下一輪還撈得到，couple_has_source 擋重複。
    """
    import notion_db

    n, partner = 0, None
    for t in notion_db.partner_txns_pending():
        pid = t.get("page_id")
        if not pid:
            continue
        if t.get("personal_box"):
            if not notion_db.partner_txn_set_split(pid, "個人"):
                continue
            mirror = notion_db.couple_find_by_source(pid)
            if mirror:
                delete_entry(mirror, os.environ.get("ADMIN_LINE_USER_ID", ""))
            n += 1
            continue
        if t.get("direction") == "收入":
            continue
        if not t.get("maybe_dup"):
            partner = partner or _partner()
            if not partner:
                print("[couple] 找不到小螢的 LINE ID（記帳成員要剛好一位非主人），下一輪再試")
                return n
            # 寫入失敗就先不標共同，留著下一輪重試；標了就再也撈不到、會漏記
            if not (notion_db.couple_has_source(pid) or mirror_partner_txn(t, partner)):
                continue
        if notion_db.partner_txn_set_split(pid, "共同"):
            n += 1
    return n


def rescan(limit=1000):
    """重掃交易明細，該進共同帳本的都補進去。每天排程跑，也可手動觸發。重跑安全。

    三種會被抓到：
      1. 已經是共同、但還沒進帳本的（國泰同步、私訊記一筆）
      2. 你在 Notion 手動把分攤類型改成共同的 —— 金額欄還是整筆，順手砍成你那半
      3. 還沒標分攤、但店名在自動共同清單裡的（全聯、康達盛通），舊資料一起補標
    標了「個人」的不動：那是你明確決定過的。
    """
    import finance_report
    import notion_db

    stats = {"mirrored": 0, "marked": 0}
    for t in notion_db.transactions_load(limit=limit):
        if t.get("direction") == "收入" or not t.get("page_id"):
            continue
        if t.get("split_raw") == "個人" and not t.get("personal_box"):
            notion_db.transaction_set_personal_box(t["page_id"], True)
        if t.get("split_raw") == "共同":
            # 「算共同」欄是後來才加的：舊的共同那幾筆補勾上，Notion 畫面才一致
            if not t.get("shared_box"):
                notion_db.transaction_set_shared_box(t["page_id"], True)
            if not t.get("total_set"):
                if mark_shared(t):
                    stats["marked"] += 1
            elif mirror_txn(t):
                stats["mirrored"] += 1
        elif not t.get("split_raw") and finance_report.is_shared_shop(t.get("shop")):
            if mark_shared(t):
                stats["marked"] += 1
    try:
        stats["boxed"] = backfill_personal_box()
    except Exception as e:
        print(f"[couple] 共同帳本補勾失敗（非致命）：{e}")
    return stats


def backfill_personal_box(limit=2000):
    """共同帳本類型是個人、但「算個人」沒勾的補勾 —— 欄位是後來才加的，
    在 Notion 直接改類型的也會漏。回補勾筆數。"""
    import time
    import notion_db

    n = 0
    for row in notion_db.couple_load(limit=limit):
        if row.get("kind") == "個人" and not row.get("personal_box"):
            if notion_db.couple_set_personal_box(row["page_id"], True):
                n += 1
            time.sleep(0.4)
    return n


# ── 共同帳本手打的帳 → 交易明細 ─────────────────────────────
# 2026-11-29 使用者要求：在共同帳本手打的（現金、拆帳）小帳本看不到，
# 因為小帳本只讀交易明細。三天一次把「我付的、交易明細還沒有的」補過去。

_TO_TXN_SETTLE_DAYS = 3     # 刷卡信可能晚一兩天才進交易明細，太新的先等
_TO_TXN_LOOKBACK = 45
_NOT_SPENDING = ("欠", "借", "還款", "還錢")   # 借貸不是花費


def _days_apart(a, b):
    from datetime import date
    try:
        return abs((date.fromisoformat(a[:10]) - date.fromisoformat(b[:10])).days)
    except (TypeError, ValueError):
        return 99


def plan_to_transactions(couple_rows, txn_rows, owner_id, today):
    """決定共同帳本哪些列要補進交易明細。純函式，不碰 Notion。

    回 {"add": [txn dict], "link": [(共同帳本 page_id, 交易明細 Fingerprint)],
        "review": [共同帳本 page_id]}
      add    交易明細找不到同一筆 → 新增，Fingerprint 用 couple:<page_id>
      link   剛好一筆同日（±2 天）同額 → 不新增，把來源ID 連上，之後勾共同不會重複
      review 對到不只一筆、或幾列加起來等於一筆刷卡（拆帳）→ 不動，留給人看
    """
    import finance_report
    import sources
    from datetime import date

    spend = [t for t in txn_rows if t.get("direction") != "收入"]
    known = {r.get("source_id") for r in couple_rows if r.get("source_id")}
    mine = [r for r in couple_rows
            if r.get("payer_id") == owner_id
            or (not r.get("payer_id") and r.get("payer") == sources.owner_name())]
    cands = []
    for r in mine:
        if r.get("source_raw") == sources.SYNCED or r.get("source_id"):
            continue
        if r.get("helped") or not r.get("total") or r.get("kind") not in ("共同", "個人"):
            continue
        if any(w in (r.get("item") or "") for w in _NOT_SPENDING):
            continue
        try:
            age = (today - date.fromisoformat(r["date"][:10])).days
        except (KeyError, TypeError, ValueError):
            continue
        if age < _TO_TXN_SETTLE_DAYS:
            continue
        cands.append(r)

    def hits(amount, day):
        return [t for t in spend if _days_apart(t.get("date"), day) <= 2
                and amount in (t.get("amount"), t.get("total"))]

    # 拆帳：同一天兩列加起來剛好是一筆刷卡 → 還沒連的那列不補。
    # 另一半可能已經連好了（MacSoYo 945 連上、676 沒有），所以配對對象用我付的全部列
    cand_ids = {r["page_id"] for r in cands}
    by_fp = {t.get("fingerprint"): t for t in spend if t.get("fingerprint")}
    review = set()
    for a in cands:
        for b in mine:
            if b is a or not b.get("total") or a["date"][:10] != (b.get("date") or "")[:10]:
                continue
            if hits(a["total"] + b["total"], a["date"]):
                review.update(x["page_id"] for x in (a, b) if x["page_id"] in cand_ids)
            # 另一半已連到交易明細，而那筆「我負擔」比它自己該分的多 → 拆帳已經併進去了
            linked = by_fp.get(b.get("source_id"))
            if linked and linked.get("amount") is not None:
                own = finance_report.my_share_of(b["total"]) if b.get("kind") == "共同" else b["total"]
                if linked["amount"] > own:
                    review.add(a["page_id"])

    plan = {"add": [], "link": [], "review": []}
    for r in cands:
        if r["page_id"] in review:
            plan["review"].append(r["page_id"])
            continue
        h = hits(r["total"], r["date"])
        if len(h) == 1 and h[0].get("fingerprint") in known:
            # 那筆早就同步進共同帳本了 → 共同帳本自己記了兩次，人來刪
            plan["review"].append(r["page_id"])
            continue
        if len(h) == 1 and h[0].get("fingerprint"):
            plan["link"].append((r["page_id"], h[0]["fingerprint"]))
            continue
        if h:
            plan["review"].append(r["page_id"])
            continue
        shared = r["kind"] == "共同"
        plan["add"].append({
            "couple_page_id": r["page_id"],
            "date": r["date"][:10], "shop": r.get("item") or "消費", "direction": "支出",
            "category": r.get("category") or None,
            "amount": finance_report.my_share_of(r["total"]) if shared else r["total"],
            "total": r["total"], "split_type": r["kind"],
            "source": "手動", "channel": sources.NOTION, "recorder": sources.owner_name(),
            "fingerprint": "couple:" + r["page_id"].replace("-", ""),
        })
    return plan


def to_transactions(today=None):
    """三天一次：共同帳本手打、我付的帳補進交易明細。重跑安全。

    先寫共同帳本的來源ID 再新增交易明細：transaction_add 會順手 mirror_txn，
    看到來源ID 已經在帳本裡就不會再同步一筆回來。
    """
    from datetime import timedelta
    import notion_db
    from tz_utils import today_tpe

    today = today or today_tpe()
    if today.toordinal() % 3:
        return "今天不是三天一次的那天，跳過"
    owner = os.environ.get("ADMIN_LINE_USER_ID", "")
    if not owner:
        return "沒設 ADMIN_LINE_USER_ID，跳過"
    since = (today - timedelta(days=_TO_TXN_LOOKBACK)).isoformat()
    couple = notion_db.couple_load(limit=1000, since=since)
    txns = notion_db.transactions_load(limit=2000, since=(today - timedelta(days=_TO_TXN_LOOKBACK + 3)).isoformat())
    if not txns:
        return "讀不到交易明細，這次不補（寧可漏也不要重複）"
    plan = plan_to_transactions(couple, txns, owner, today)

    added = linked = 0
    for pid, fp in plan["link"]:
        if notion_db.couple_update_source_id(pid, fp):
            linked += 1
        time.sleep(0.4)
    for txn in plan["add"]:
        pid = txn.pop("couple_page_id")
        if not notion_db.couple_update_source_id(pid, txn["fingerprint"]):
            continue
        if notion_db.transaction_add(txn):
            added += 1
        else:
            # 寫失敗要把來源ID 清掉，不然這列被當成已處理，下一輪也不會再補
            notion_db.couple_update_source_id(pid, "")
        time.sleep(0.4)
    return {"added": added, "linked": linked, "review": len(plan["review"])}


def backfill(limit=1000):
    """舊名保留給 /admin/couple-backfill。"""
    st = rescan(limit)
    return st["mirrored"] + st["marked"]


# ── 私訊「整理共同」：一筆一筆點 ─────────────────────────

_REVIEW_KEYWORDS = {"整理共同", "標共同", "整理雙人"}
# 換行用 chr(10)：這個專案的編輯流程把字面量 \n 轉成真的換行踩過好幾次
_NL = chr(10)
_REVIEW = {"rows": [], "skip": set()}


def _pending_review(refresh=False):
    """還沒標分攤的支出（新到舊）。整理期間用快取，每按一下不必重撈 Notion。"""
    import notion_db
    if refresh or not _REVIEW["rows"]:
        _REVIEW["rows"] = [t for t in notion_db.transactions_load(limit=1000)
                           if not t.get("split_raw") and t.get("page_id")
                           and t.get("direction") != "收入" and t.get("amount")]
        _REVIEW["skip"] = set()
    return [t for t in _REVIEW["rows"] if t["page_id"] not in _REVIEW["skip"]]


def _review_card(note=""):
    rows = _pending_review()
    if not rows:
        return (note + _NL if note else "") + "✅ 沒有還沒分的帳了。"
    t = rows[0]
    name = (t.get("shop") or "").strip() or f"（{t.get('category') or '沒有店名'}）"
    src = "國泰" if (t.get("source") or "").startswith("國泰") else (t.get("source") or "")
    body = (f"{(t.get('date') or '')[5:]}　{name}{_NL}NT${int(t['amount']):,}　{src}"
            f"{_NL}{_NL}這筆是兩個人一起的嗎？（還有 {len(rows)} 筆）")
    if note:
        body = note + _NL + _NL + body

    def _pb(label, choice):
        return {"type": "action", "action": {
            "type": "postback", "label": label, "displayText": label,
            "data": f"action=split_mark&pid={t['page_id']}&s={choice}"}}

    return {"type": "text", "text": body, "quickReply": {"items": [
        _pb("共同", "shared"), _pb("個人", "personal"),
        _pb("跳過", "skip"), _pb("先到這", "stop")]}}


def review_start():
    return _review_card()


def review_postback(page_id, choice):
    """按了共同 / 個人 / 跳過 / 先到這。回下一張卡。"""
    import notion_db

    if choice == "stop":
        _REVIEW["rows"] = []
        return "好，先整理到這。想繼續再打「整理共同」。"
    t = next((r for r in _REVIEW["rows"] if r["page_id"] == page_id), None)
    if t is None:
        # 伺服器重啟過或卡片太舊，重新撈一次接著整理
        _pending_review(refresh=True)
        return _review_card("那張卡片過期了，從最新的接著整理：")
    note = ""
    if choice == "shared":
        note = "👍 已標共同，也進共同帳本了。" if mark_shared(t) else "⚠️ 寫入失敗，這筆先跳過。"
    elif choice == "personal":
        note = ("已標個人。" if notion_db.transaction_set_split(page_id, "個人")
                else "⚠️ 寫入失敗，這筆先跳過。")
    _REVIEW["skip"].add(page_id)
    return _review_card(note)


# ── 結算 ─────────────────────────────────────────────────

def settle_text(rows, label):
    """這段期間誰該給誰多少。rows 是 couple_load 的輸出。

    每筆另一個人欠付款人 owed_to_payer(r)：幫對方付的全額 + 共同部分的一半。
    兩個人的話互相抵銷；只有一個人付過錢時另一個人的名字無從得知，寫「對方」。
    """
    rows = [r for r in rows if r.get("total")]
    if not rows:
        return f"💑 {label}還沒有記帳。"

    # Notion 手打的列常常只有付款人名字沒有 ID —— 用同名列的 ID 補上，
    # 不然同一個人會被拆成兩個，結算變成「付款人超過兩位」
    id_by_name = {r["payer"]: r["payer_id"] for r in rows
                  if r.get("payer") and r.get("payer_id")}

    def pid_of(r):
        return r.get("payer_id") or id_by_name.get(r.get("payer")) or r.get("payer") or "?"

    names = {}
    for r in rows:
        if r.get("payer"):
            names.setdefault(pid_of(r), r["payer"])

    def helped(r):
        return min(max(r.get("helped") or 0, 0), r["total"])

    shared = [r for r in rows if r.get("kind") != "個人" and r["total"] - helped(r) > 0]
    paid, helps, own, owed = {}, {}, {}, {}
    for r in rows:
        pid = pid_of(r)
        owed[pid] = owed.get(pid, 0) + owed_to_payer(r)
        rest = r["total"] - helped(r)
        if r.get("kind") != "個人":
            paid[pid] = paid.get(pid, 0) + rest
        elif rest > 0:
            own[pid] = own.get(pid, 0) + rest
        if helped(r):
            helps[pid] = helps.get(pid, 0) + helped(r)

    lines = []
    if shared:
        total = sum(r["total"] - helped(r) for r in shared)
        lines.append(f"💑 {label}共同支出 NT${_fmt(total)}（{len(shared)} 筆）")
        for pid, amt in sorted(paid.items(), key=lambda kv: -kv[1]):
            if amt:
                lines.append(f"・{names.get(pid, '對方')} 付了 NT${_fmt(amt)}")
    else:
        lines.append(f"💑 {label}沒有共同支出")
    for pid, amt in sorted(helps.items(), key=lambda kv: -kv[1]):
        other = next((names[p] for p in names if p != pid), "對方")
        lines.append(f"・{names.get(pid, '對方')} 幫 {other} 付了 NT${_fmt(amt)}")

    payers = [p for p, v in owed.items() if v or p in paid]
    if len(payers) == 1:
        pid = payers[0]
        if owed[pid] >= 1:
            lines.append(f"→ 對方要給 {names.get(pid, '付款的人')} NT${_fmt(owed[pid])}")
    elif len(payers) == 2:
        (a, oa), (b, ob) = sorted(((p, owed[p]) for p in payers), key=lambda kv: -kv[1])
        diff = oa - ob
        if diff >= 1:
            lines.append(f"→ {names.get(b, '對方')} 要給 {names.get(a, '對方')} NT${_fmt(diff)}")
        else:
            lines.append("→ 剛好打平 👍")
    elif payers:
        lines.append("（付款人超過兩位，請到 Notion 看明細）")

    if own:
        parts = [f"{names.get(p, '對方')} NT${_fmt(v)}" for p, v in own.items()]
        lines.append("")
        lines.append("個人（不列入結算）：" + "、".join(parts))
    return "\n".join(lines)


def _fmt(n):
    n = int(n + 0.5) if isinstance(n, float) else n
    return f"{n:,}"


_SETTLE_MONTH_RE = re.compile(
    r"^(?:結算\s*(?:(\d{4})[-/年])?(\d{1,2})\s*月?|(?:(\d{4})[-/年])?(\d{1,2})\s*月\s*結算)$")


def _settle_offset(text, today):
    """「結算」→0、「上個月結算」→-1、「結算 9月」「9月結算」「結算 2026-09」→ 跟今天差幾個月。
    不是結算指令回 None。未來的月份當成去年的（10 月打「結算 12」是去年 12 月）。"""
    if text in _SETTLE_KEYWORDS:
        return 0
    if text in _SETTLE_LAST_KEYWORDS:
        return -1
    m = _SETTLE_MONTH_RE.match(text)
    if not m:
        return None
    year = m.group(1) or m.group(3)
    month = int(m.group(2) or m.group(4))
    if not 1 <= month <= 12:
        return None
    y = int(year) if year else today.year
    offset = (y - today.year) * 12 + (month - today.month)
    if offset > 0 and not year:
        offset -= 12
    return offset if offset <= 0 else None


def _settle_reply(rows, label, offset, today):
    """結算文字 + 前後月份按鈕，一路點回去看每個月。"""
    from flex_builder import quick_reply_text

    options = []
    for off in (offset - 1, offset + 1, 0):
        if off > 0 or off == offset or any(o[1] == _month_cmd(today, off) for o in options):
            continue
        options.append((_month_label(today, off), _month_cmd(today, off)))
    return quick_reply_text(settle_text(rows, label) + _db_line(), options)


def _db_line():
    """回覆最後一行附共同帳本的 Notion 連結，想看細項直接點。拿不到就不附。"""
    try:
        import notion_db
        url = notion_db.couple_db_url()
    except Exception as e:
        print(f"共同帳本網址取得失敗：{e}")
        url = ""
    return f"\n📒 共同帳本：{url}" if url else ""


def _chart_reply(offset, today):
    """圓餅圖 + 一句總結（附前後月份按鈕）。沒資料就只回文字。"""
    import couple_chart
    import notion_db
    from flex_builder import quick_reply_text

    since, until, label = _month_bounds(today, offset)
    rows = notion_db.couple_load(limit=500, since=since, until=until)
    image = couple_chart.chart_messages(rows, label)
    if not image:
        return f"💑 {label}還沒有共同支出，沒有圖可以畫。{_db_line()}"
    options = []
    for off in (offset - 1, offset + 1):
        if off <= 0:
            options.append((_month_label(today, off),
                            "圖表 " + _month_cmd(today, off).split(" ", 1)[1]))
    options.append(("看結算", _month_cmd(today, offset)))
    text = (f"{label}共同支出依品項分。打「結算」看誰該給誰。"
            f"\n🖼 圖表：{image['originalContentUrl']}{_db_line()}")
    return [image, quick_reply_text(text, options)]


def _ym(today, offset):
    y, m = today.year, today.month + offset
    while m < 1:
        y, m = y - 1, m + 12
    return y, m


def _month_label(today, offset):
    y, m = _ym(today, offset)
    return f"{m} 月" if y == today.year else f"{y} 年 {m} 月"


def _month_cmd(today, offset):
    y, m = _ym(today, offset)
    return f"結算 {y}-{m:02d}"


def _month_bounds(today, offset=0):
    """offset=0 本月、-1 上個月 → (since, until, 標籤)。"""
    import calendar
    from datetime import date
    y, m = _ym(today, offset)
    last = calendar.monthrange(y, m)[1]
    return (date(y, m, 1).isoformat(), date(y, m, last).isoformat(),
            _month_label(today, offset))


def _by(r):
    """「家豪記」—— 記錄人跟付款人不同才寫，相同的話多一個名字只是噪音。"""
    if r.get("recorder_id") and r.get("recorder_id") != r.get("payer_id"):
        return f"{r.get('recorder') or '?'}記"
    return ""


def recent_text(rows, n=10):
    if not rows:
        return "共同帳本還是空的。打「午餐 120」記第一筆。"
    out = ["💑 最近幾筆"]
    for r in rows[:n]:
        tag = "個人" if r.get("kind") == "個人" else "共同"
        who = r.get("payer") or ""
        by = _by(r)
        out.append(f"{r.get('date', '')[5:]}　{r.get('item')}　"
                   f"NT${_fmt(r.get('total') or 0)}　{tag}{('・' + who + '付') if who else ''}"
                   f"{('（' + by + '）') if by else ''}")
    return "\n".join(out)


def recent_reply(rows, n=10):
    """最近幾筆，每筆一顆「編輯」開表單。沒設 LIFF 就退回純文字。"""
    import liff_api
    if not rows or not liff_api.liff_url():
        return recent_text(rows, n) + _db_line()

    def _row(r):
        tag = "個人" if r.get("kind") == "個人" else "共同"
        sub = f"{(r.get('date') or '')[5:]}・{tag}・{r.get('payer') or '?'}付"
        if _by(r):
            sub += f"・{_by(r)}"
        return {"type": "box", "layout": "horizontal", "spacing": "sm",
                "alignItems": "center", "contents": [
                    {"type": "box", "layout": "vertical", "flex": 5, "contents": [
                        {"type": "box", "layout": "horizontal", "contents": [
                            {"type": "text", "text": r.get("item") or "（未命名）",
                             "size": "sm", "weight": "bold", "flex": 3, "wrap": False},
                            {"type": "text", "text": f"NT${_fmt(r.get('total') or 0)}",
                             "size": "sm", "align": "end", "flex": 2}]},
                        {"type": "text", "text": sub, "size": "xxs", "color": "#8a96a0"}]},
                    {"type": "button", "style": "link", "height": "sm", "flex": 2,
                     "action": {"type": "uri", "label": "編輯",
                                "uri": liff_api.edit_url("couple", r["page_id"])}}]}

    body = [{"type": "text", "text": "💑 最近幾筆", "weight": "bold", "size": "lg"}]
    for r in rows[:n]:
        if r.get("page_id"):
            body.append({"type": "separator"})
            body.append(_row(r))
    body.append({"type": "text", "text": "按「編輯」可以改品項、金額、日期、誰付的，或刪掉。",
                 "size": "xxs", "color": "#8a96a0", "wrap": True})
    db = _db_line().strip()
    if db:
        url = db.split("：", 1)[1]
        body.append({"type": "button", "style": "link", "height": "sm",
                     "action": {"type": "uri", "label": "📒 Notion 共同帳本", "uri": url}})
    return {"type": "flex", "altText": recent_text(rows, n)[:300],
            "contents": {"type": "bubble", "body": {
                "type": "box", "layout": "vertical", "spacing": "sm", "contents": body}}}


# ── 按鈕 ─────────────────────────────────────────────────

def _menu_reply(arg):
    """「記一筆」→ 表單 + 一鍵組合 + 常記品項；「記一筆 午餐」→ 金額按鈕。"""
    import finance_report as fr
    import liff_api
    from flex_builder import QUICK_REPLY_MAX, quick_reply_text

    try:
        txns = _as_txns(_cached_rows())
    except Exception as e:
        print(f"共同帳本載入失敗：{e}")
        return HELP_TEXT

    if arg:
        amounts = fr.frequent_amounts(txns, arg)
        hint = f"{arg} 多少錢？點下面的，或直接打「{arg} 95」"
        return quick_reply_text(hint, [(f"{a:,}" if isinstance(a, int) else str(a),
                                        f"{arg} {a}") for a in amounts])

    options = []
    url = liff_api.liff_url()
    if url:
        options.append(("📝 表單", url))
    for s, t, k in fr.frequent_combos(txns):
        tail = " 個人" if k == "個人" else ""
        label = (f"{s} {t:,}" if isinstance(t, int) else f"{s} {t}") + tail
        options.append((label, f"{s} {t}{tail}"))
    room = QUICK_REPLY_MAX - len(options)
    options += [(n, f"記一筆 {n}")
                for n in fr.frequent_expense_items(txns, limit=max(room, 0))]
    return quick_reply_text("要記什麼？按組合直接記好，按品項再選金額。\n"
                            "也可以直接打「午餐 120」。", options)


# ── 入口 ─────────────────────────────────────────────────

def handle(text, ctx):
    """記帳群組的訊息。不是記帳相關回 None，讓 command_router 照常處理。"""
    import notion_db
    from tz_utils import today_tpe

    import couple_members

    t = (text or "").strip().lstrip("/").strip()
    if not t:
        return None
    user_id = (ctx or {}).get("user_id")

    # 講過話的人補進成員名單，表單「誰付的」才選得到他
    try:
        couple_members.touch(user_id)
    except Exception as e:
        print(f"成員名單更新失敗：{e}")

    if t in _HELP_KEYWORDS:
        return HELP_TEXT

    reply = couple_members.handle(t, ctx)
    if reply is not None:
        return reply

    if t in _PANEL_KEYWORDS:
        return panel_flex()

    # 「已完成」：直接劃掉今天到期那件（早上推播後最順手的回法）
    import todo_done
    arg = todo_done.match(t)
    if arg is not None and (ctx or {}).get("group_id"):
        try:
            done = todo_done.reply(ctx["group_id"], arg)
        except Exception as e:
            print(f"已完成處理失敗：{e}")
            done = "待辦暫時連不上，等一下再試。"
        if done is not None:
            return done

    # 待辦要排在記帳之前：「待辦 繳電費 1200」長得像一筆帳
    if t in ("待辦清單", "代辦清單"):
        return _todo("", ctx)
    m = _TODO_RE.match(t) or _TODO_RE_TIGHT.match(t)
    if m:
        body = (m.group(1) or "").strip()
        return _todo("" if body in ("清單", "列表") else body, ctx)

    # 「記 今天晚上要預約銀行」＝待辦；「記 午餐 120」有金額就拿掉「記」照常記帳
    m = _JOT_RE.match(t)
    if m:
        body = m.group(1).strip()
        if parse_entry(_without_dates(body)):
            t = body
        else:
            return _todo(body, ctx)

    # 有金額的「幫小螢記 午餐 120」仍是記帳（往下走），沒金額的才是待辦
    # 先把日期拿掉再判斷：「要買麵包 11/2」的 2 會被當成金額
    m = _TODO_FOR_RE.match(t)
    if m and not parse_entry(_without_dates(m.group(2))):
        return _todo_for(m.group(1), m.group(2).strip(), ctx)

    try:
        today = today_tpe()

        m = _CHART_RE.match(t) or _CHART_PREFIX_RE.match(t)
        if m:
            # 「圖表 9月」借用結算的月份解析，兩個指令吃一樣的月份寫法
            arg = (m.group(1) or "").strip()
            if arg in ("上個月", "上月"):
                offset = -1
            elif arg in ("這個月", "本月"):
                offset = 0
            else:
                offset = _settle_offset(("結算 " + arg) if arg else "結算", today)
            if offset is not None:
                return _chart_reply(offset, today)

        offset = _settle_offset(t, today)
        if offset is not None:
            since, until, label = _month_bounds(today, offset)
            rows = notion_db.couple_load(limit=500, since=since, until=until)
            return _settle_reply(rows, label, offset, today)

        if t in _RECENT_KEYWORDS:
            return recent_reply(notion_db.couple_load(limit=10))

        if t in _LOG_KEYWORDS:
            return log_text()

        if t in _UNDO_KEYWORDS:
            return _undo(user_id)

        text_wo, payer_id = _strip_payer(t, ctx)
        entry = parse_entry(text_wo)
        if entry:
            ok, row = record(entry, user_id, (ctx or {}).get("group_id"),
                             payer_id=payer_id)
            if not ok:
                return "寫入 Notion 失敗，請稍後再試。"
            from flex_builder import quick_reply_text
            # 打錯字最常見的補救就是馬上刪掉，按鈕放在確認訊息上最順手
            return quick_reply_text(confirm_text(row), [("撤銷這筆", "撤銷")])

        m = _MENU_RE.match(t)
        if m:
            return _menu_reply(m.group(1).strip())
    except Exception as e:
        print(f"共同記帳失敗：{e}")
        return "共同帳本暫時連不上，等一下再試。"

    return None


def _strip_payer(t, ctx):
    """「午餐 120 @小美」/「午餐 120 小美付」→ (「午餐 120」, 小美的 ID)。

    @提及靠 LINE 給的位置把那段字挖掉，不用正規式猜 —— 暱稱裡可能有空白。
    位置是對原始訊息算的，所以只在訊息沒被前處理改過時才挖。
    """
    import couple_members

    ctx = ctx or {}
    mentions = ctx.get("mentions") or []
    spans = ctx.get("mention_spans") or []
    raw = ctx.get("raw_text")
    if mentions and spans and raw is not None and raw.strip() == t:
        chars = list(raw)
        for start, length in sorted(spans, reverse=True):
            del chars[start:start + length]
        return "".join(chars).strip(), mentions[0]

    m = _PAYER_SUFFIX_RE.match(t)
    if m:
        name = m.group(2)
        hits = [x for x in couple_members.load() if x.get("name") == name]
        if len(hits) == 1:
            return m.group(1).strip(), hits[0]["user_id"]
    return t, None


def _todo_card(key):
    """群組清單卡，底下附這個群組自己的 Notion 待辦表（跟你私人的分開）。"""
    import notion_db
    import personal
    from flex_builder import todo_list_flex
    try:
        url = notion_db.todos_db_url(key)
    except Exception as e:
        print(f"待辦表網址取得失敗：{e}")
        url = ""
    return todo_list_flex(personal.list_todos(key), db_url=url)


def _todo(body, ctx):
    """群組待辦：兩人共用一份，用群組 ID 當清單主人。

    personal.py 的待辦本來就是「依 ID 分清單」，拿群組 ID 當 ID 就得到一份
    共用清單，存取、Notion 同步、完成按鈕全部沿用。每日個人信只讀
    PERSONAL_USER_ID 那份，所以群組待辦不會混進你的信裡。
    """
    import command_router
    import personal
    from flex_builder import todo_list_flex

    key = (ctx or {}).get("group_id")
    if not key:
        return None
    try:
        if not body:
            return _todo_card(key)
        by = _name((ctx or {}).get("user_id"), key)
        lines = [ln.strip() for ln in body.splitlines()]
        # 貼上來的清單常常第一行又是「待辦」或空行，這些不是事情
        lines = [ln for ln in lines if ln and ln.lower() not in ("待辦", "todo")]
        if len(lines) > 1:
            # 一次很多件就不逐件問截止日，不然一張清單換來六張按鈕卡
            for ln in lines:
                personal.add_todo(key, ln, by=by)
            return [f"✅ 已加 {len(lines)} 件到待辦清單" + (f"（{by}）" if by else ""),
                    _todo_card(key)]
        return command_router._handle_todo_subcmd(key, lines[0] if lines else body, by=by)
    except Exception as e:
        print(f"群組待辦失敗：{e}")
        return "待辦暫時連不上，等一下再試。"


def _without_dates(text):
    import todo_parse
    from tz_utils import today_tpe
    return todo_parse.parse_dates(text.strip(), today_tpe())[2].strip()


def _todo_for(who, body, ctx):
    """「幫陳小螢記 要買麵包 11/2」→ 群組清單多一件，標上是誰的、誰記的。

    日期用規則解析就好；認不出就不設，不再跳截止日按鈕 —— 這句話本來
    就是隨口交代，追問反而打斷對話。記下的時間 Notion 自己有（建立時間）。
    """
    import personal
    import todo_parse
    from flex_builder import todo_list_flex
    from tz_utils import now_tpe, today_tpe

    key = (ctx or {}).get("group_id")
    if not key:
        return None
    by = _name((ctx or {}).get("user_id"), key)
    try:
        start, end, rest = todo_parse.parse_dates(body, today_tpe())
        content = rest.strip() or body
        personal.add_todo(key, content, start=start, end=end, by=by, for_=who)
        when = f"📅 {start.month}/{start.day}　" if start else ""
        stamp = now_tpe().strftime("%m/%d %H:%M")
        return [f"✅ 幫 {who} 記下：{content}\n{when}✍️ {by or '有人'} {stamp} 記",
                _todo_card(key)]
    except Exception as e:
        print(f"幫人記待辦失敗：{e}")
        return "待辦暫時連不上，等一下再試。"


def panel_flex():
    """群組的常駐面板：一張大按鈕卡，設成公告就會一直釘在群組最上面。

    LINE 的六格選單只出現在跟 bot 的私訊，群組裡唯一能「一直看得到」的
    是公告。所以做一張卡讓使用者長按設成公告，而不是每次打字叫出來。
    """
    import liff_api

    def _btn(label, action, style="secondary", color=None):
        b = {"type": "button", "style": style, "height": "md", "action": action}
        if color:
            b["color"] = color
        return b

    def _msg(label, text):
        return {"type": "message", "label": label, "text": text}

    rows = []
    url = liff_api.liff_url()
    if url:
        # 黃底黑字：整個聊天室裡最亮的一塊，一眼就找得到
        rows.append(_btn("記帳", {"type": "uri", "label": "📝 開記帳表單", "uri": url},
                         style="secondary", color="#FFD400"))
    rows.append({"type": "box", "layout": "horizontal", "spacing": "sm", "contents": [
        _btn("結算", _msg("結算", "結算")),
        _btn("最近", _msg("最近", "最近")),
    ]})
    rows.append({"type": "box", "layout": "horizontal", "spacing": "sm", "contents": [
        _btn("待辦", _msg("待辦", "待辦")),
        _btn("撤銷", _msg("撤銷", "撤銷")),
    ]})
    rows.append({"type": "box", "layout": "horizontal", "spacing": "sm", "contents": [
        _btn("圖表", _msg("📊 圓餅圖", "圖表")),
        _btn("紀錄", _msg("📜 編輯紀錄", "編輯紀錄")),
    ]})
    try:
        import notion_db
        notion_url = notion_db.couple_db_url()
    except Exception as e:
        print(f"共同帳本網址取得失敗：{e}")
        notion_url = ""
    if notion_url:
        rows.append(_btn("Notion", {"type": "uri", "label": "📒 Notion 共同帳本",
                                    "uri": notion_url}, style="link"))

    return {
        "type": "flex",
        "altText": "💑 記帳面板",
        "contents": {
            "type": "bubble",
            "body": {
                "type": "box", "layout": "vertical", "spacing": "md",
                "contents": [
                    {"type": "text", "text": "💑 我們的記帳", "weight": "bold", "size": "lg"},
                    {"type": "text", "wrap": True, "size": "xs", "color": "#8a96a0",
                     "text": "也可以直接打「午餐 120」。長按這張卡 → 設為公告，就會釘在最上面。"},
                    *rows,
                ],
            },
        },
    }


def _undo(user_id):
    """刪掉這個人自己記的最後一筆（看記錄人，不看付款人 ——
    幫對方記錯了也要能撤）。要刪別人記的，從「最近」按編輯。"""
    import notion_db
    rows = notion_db.couple_load(limit=30)
    mine = next((r for r in rows
                 if (r.get("recorder_id") or r.get("payer_id")) == user_id), None)
    if not mine:
        return "找不到你記過的帳。"
    ok, _ = delete_entry(mine["page_id"], user_id, row=mine)
    if not ok:
        return "刪除失敗，請稍後再試。"
    return (f"🗑️ 已撤銷：{mine['date'][5:]} {mine['item']} "
            f"NT${_fmt(mine.get('total') or 0)}")


# ── 私訊也能用的共同帳本指令 ─────────────────────────────

_DM_RECENT_KEYWORDS = {"共同明細", "共同最近", "共同帳本"}


def handle_dm(text, ctx):
    """私訊裡的共同帳本指令：群組成員才能用。不是這類指令回 None。"""
    import couple_members
    import line_sender
    import notion_db

    if not ctx or ctx.get("source_type") != "user" or not couple_group_id():
        return None
    t = (text or "").strip().lstrip("/").strip()
    is_cmd = (t in _DM_RECENT_KEYWORDS or t in _LOG_KEYWORDS
              or t in couple_members._LIST_KEYWORDS or couple_members._ROLE_RE.match(t))
    if not is_cmd:
        return None
    # 私訊沒有群組可以對，問 LINE「他在不在記帳群組」；陌生人一律當沒聽到
    if not line_sender.group_member_name(couple_group_id(), ctx.get("user_id")):
        return None
    try:
        if t in _DM_RECENT_KEYWORDS:
            return recent_reply(notion_db.couple_load(limit=10))
        if t in _LOG_KEYWORDS:
            return log_text()
        return couple_members.handle(t, ctx)
    except Exception as e:
        print(f"私訊共同帳本失敗：{e}")
        return "共同帳本暫時連不上，等一下再試。"
