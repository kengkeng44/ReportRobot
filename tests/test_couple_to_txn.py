"""共同帳本手打的帳 → 補進交易明細（couple_ledger.plan_to_transactions）。"""

from datetime import date

import couple_ledger as cl

OWNER = "Uowner"
TODAY = date(2026, 11, 29)


def _c(pid, d, total, item="鐵板燒", kind="共同", **kw):
    row = {"page_id": pid, "date": d, "total": total, "item": item, "kind": kind,
           "payer_id": OWNER, "payer": "鄭仁和", "helped": 0, "source_raw": "✍️ Notion手打",
           "source_id": "", "category": "餐飲"}
    row.update(kw)
    return row


def _t(d, amount, total=None, fp="fp", direction="支出"):
    return {"date": d, "amount": amount, "total": total, "fingerprint": fp,
            "direction": direction, "page_id": "t-" + fp}


def _plan(couple, txns):
    return cl.plan_to_transactions(couple, txns, OWNER, TODAY)


def test_cash_row_is_added_with_my_half():
    p = _plan([_c("a", "2026-11-20", 460)], [])
    assert [x["fingerprint"] for x in p["add"]] == ["couple:a"]
    txn = p["add"][0]
    assert txn["amount"] == 230 and txn["total"] == 460 and txn["split_type"] == "共同"
    assert txn["shop"] == "鐵板燒" and txn["date"] == "2026-11-20"


def test_personal_row_keeps_full_amount():
    p = _plan([_c("a", "2026-11-20", 120, kind="個人")], [])
    assert p["add"][0]["amount"] == 120


def test_too_recent_waits_for_card_mail():
    # 刷卡通知信可能晚一兩天才進交易明細，太新的先不補，免得跟刷卡那筆重複
    p = _plan([_c("a", "2026-11-28", 460)], [])
    assert p["add"] == []


def test_same_amount_in_ledger_is_linked_not_added():
    p = _plan([_c("a", "2026-11-20", 540)], [_t("2026-11-21", 540, fp="X")])
    assert p["add"] == []
    assert p["link"] == [("a", "X")]


def test_shared_half_amount_matches_by_total():
    p = _plan([_c("a", "2026-11-20", 917)], [_t("2026-11-20", 459, total=917, fp="X")])
    assert p["add"] == [] and p["link"] == [("a", "X")]


def test_split_bill_matching_card_total_is_skipped():
    # 一筆刷卡拆成共同＋個人兩列手打（京鼎樓 737＋396＝1133）
    rows = [_c("a", "2026-11-20", 737), _c("b", "2026-11-20", 396, kind="個人")]
    p = _plan(rows, [_t("2026-11-20", 1133, fp="X")])
    assert p["add"] == []
    assert sorted(p["review"]) == ["a", "b"]


def test_already_linked_and_synced_rows_are_ignored():
    rows = [_c("a", "2026-11-20", 460, source_id="couple:a"),
            _c("b", "2026-11-20", 300, source_raw="🔁 從交易明細同步")]
    assert _plan(rows, [])["add"] == []


def test_partner_paid_and_helped_and_debt_are_not_my_spending():
    rows = [_c("a", "2026-11-20", 400, payer_id="Upartner", payer="C"),
            _c("b", "2026-11-20", 518, helped=518),
            _c("c", "2026-11-20", 3000, item="欠陳小螢（已還清）", kind="個人"),
            _c("d", "2026-11-20", 2000, item="跟小螢借 2,000", kind="個人")]
    assert _plan(rows, [])["add"] == []


def test_income_rows_do_not_count_as_match():
    p = _plan([_c("a", "2026-11-20", 460)], [_t("2026-11-20", 460, direction="收入")])
    assert len(p["add"]) == 1


def test_ambiguous_match_is_reviewed_not_linked():
    p = _plan([_c("a", "2026-11-20", 50)],
              [_t("2026-11-20", 50, fp="X"), _t("2026-11-21", 50, fp="Y")])
    assert p["add"] == [] and p["link"] == [] and p["review"] == ["a"]


def test_split_bill_when_other_half_already_linked():
    # MacSoYo：945 已連到刷卡 1621，676 還沒連 → 676 不能再補一筆
    rows = [_c("a", "2026-11-07", 945, source_id="X"),
            _c("b", "2026-11-07", 676, kind="個人")]
    p = _plan(rows, [_t("2026-11-07", 1149, total=1621, fp="X")])
    assert p["add"] == [] and p["review"] == ["b"]


def test_match_already_synced_means_duplicate_in_couple_ledger():
    rows = [_c("a", "2026-10-30", 80),
            _c("s", "2026-10-29", 80, source_raw="🔁 從交易明細同步", source_id="X")]
    p = _plan(rows, [_t("2026-10-29", 40, total=80, fp="X")])
    assert p["add"] == [] and p["link"] == [] and p["review"] == ["a"]


def test_split_merged_into_linked_txn_is_not_added_again():
    # 實際資料：刷卡那筆改成 原始總額 945、我負擔 1149（945 一半＋請學長 676）
    rows = [_c("a", "2026-11-07", 945, source_id="X"),
            _c("b", "2026-11-07", 676, kind="個人")]
    p = _plan(rows, [_t("2026-11-07", 1149, total=945, fp="X")])
    assert p["add"] == [] and p["review"] == ["b"]


def test_unrelated_cash_on_same_day_as_linked_row_is_still_added():
    rows = [_c("a", "2026-11-18", 917, source_id="X"),
            _c("b", "2026-11-18", 560, item="晚餐 罪漢堡", kind="個人")]
    p = _plan(rows, [_t("2026-11-18", 459, total=917, fp="X")])
    assert [x["shop"] for x in p["add"]] == ["晚餐 罪漢堡"]
