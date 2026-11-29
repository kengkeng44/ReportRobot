"""財政部「消費發票彙整通知」→ 食材庫存的自動同步。

跟 finance_sync 同一個形狀(Gmail → parser → 去重 → Notion),差別在
國泰那封是 **HTML 內文**,財政部這封是 **CSV 附件** —— 附件要多一次
attachments().get() 才拿得到內容。

⚠️ 寄件人位址與主旨**尚未以真實信件驗證**(使用者還沒開通該服務)。
查詢條件先用寬鬆的主旨關鍵字 + has:attachment,收到第一封後要回來校正 ——
查詢寫太死會靜默抓不到信,而「沒抓到」跟「沒有新信」在 log 上長得一樣。
"""

import base64

import pytest

import einvoice_sync


def _b64(text):
    """Gmail 的附件內容是 base64url。"""
    raw = text.encode("utf-8") if isinstance(text, str) else text
    return base64.urlsafe_b64encode(raw).decode("ascii")


CSV_TEXT = (
    "載具自訂名稱,發票日期,發票號碼,發票金額,發票狀態,折讓,賣方統一編號,"
    "賣方名稱,賣方地址,買方統編,消費明細_數量,消費明細_單價,消費明細_金額,消費明細_品名\n"
    "手機條碼,20260901,AA11111111,50,開立已確認,否,11111111,測試超市,"
    "台北市測試路1號,,2,25,50,青江菜產銷履歷\n"
)


class FakeAttachments:
    def __init__(self, store):
        self._store = store

    def get(self, userId, messageId, id):
        return _Exec({"data": self._store[id]})


class _Exec:
    def __init__(self, payload):
        self._payload = payload

    def execute(self):
        return self._payload


class FakeMessages:
    def __init__(self, listing, messages, attachments):
        self._listing = listing
        self._messages = messages
        self._attachments = attachments

    def list(self, **kwargs):
        return _Exec(self._listing)

    def get(self, **kwargs):
        return _Exec(self._messages[kwargs["id"]])

    def attachments(self):
        return FakeAttachments(self._attachments)


class FakeUsers:
    def __init__(self, messages):
        self._messages = messages

    def messages(self):
        return self._messages


class FakeService:
    def __init__(self, listing, messages, attachments):
        self._users = FakeUsers(FakeMessages(listing, messages, attachments))

    def users(self):
        return self._users


def _service_with_csv(filename="einvoice.csv", csv_text=CSV_TEXT):
    payload = {
        "mimeType": "multipart/mixed",
        "parts": [
            {"mimeType": "text/html", "body": {"data": _b64("<p>您的消費彙整</p>")}},
            {"mimeType": "text/csv", "filename": filename,
             "body": {"attachmentId": "att1"}},
        ],
    }
    return FakeService(
        listing={"messages": [{"id": "m1"}]},
        messages={"m1": {"payload": payload}},
        attachments={"att1": _b64(csv_text)},
    )


# ── 找附件 ─────────────────────────────────────────────────

def test_finds_csv_attachment():
    payload = _service_with_csv()._users.messages()._messages["m1"]["payload"]

    parts = list(einvoice_sync._csv_parts(payload))

    assert len(parts) == 1
    assert parts[0]["filename"] == "einvoice.csv"


def test_ignores_non_csv_attachment():
    """信裡可能附 PDF 說明,不要拿去餵 CSV parser。"""
    payload = {"parts": [
        {"filename": "說明.pdf", "body": {"attachmentId": "a"}},
        {"filename": "readme.txt", "body": {"attachmentId": "b"}},
    ]}

    assert list(einvoice_sync._csv_parts(payload)) == []


def test_finds_csv_nested_in_multipart():
    """附件常包在巢狀 multipart 裡,要遞迴找。"""
    payload = {"parts": [
        {"parts": [
            {"filename": "data.CSV", "body": {"attachmentId": "deep"}},
        ]},
    ]}

    parts = list(einvoice_sync._csv_parts(payload))

    assert len(parts) == 1, "副檔名大小寫不該影響"


def test_attachment_without_id_is_skipped():
    """沒有 attachmentId 的節點抓不到內容,略過而不是炸掉。"""
    payload = {"parts": [{"filename": "x.csv", "body": {}}]}

    assert list(einvoice_sync._csv_parts(payload)) == []


# ── 解碼 ───────────────────────────────────────────────────

def test_decodes_utf8_with_bom():
    """平台匯出帶 BOM;109/6 起彙整通知也是 UTF-8。"""
    data = _b64("﻿名稱,數量\n青江菜,1\n")

    text = einvoice_sync._decode_attachment(data)

    assert text.startswith("名稱") or text.startswith("﻿名稱")
    assert "青江菜" in text


def test_falls_back_to_big5():
    """109/6 之前的舊檔是 BIG5。解不開就整封信報廢太可惜。"""
    data = base64.urlsafe_b64encode("青江菜".encode("big5")).decode("ascii")

    text = einvoice_sync._decode_attachment(data)

    assert "青江菜" in text


def test_undecodable_returns_empty():
    """兩種編碼都不通就回空字串,讓呼叫端跳過該封,不要丟例外。"""
    data = base64.urlsafe_b64encode(b"\xff\xfe\x00\x01\x80\x81").decode("ascii")

    assert einvoice_sync._decode_attachment(data) == ""


# ── 整合 ───────────────────────────────────────────────────

def test_fetch_rows_from_service():
    """一封信 → 可寫入的食材列。"""
    rows = einvoice_sync.fetch_rows(_service_with_csv())

    assert len(rows) == 1
    assert rows[0]["name"] == "青江菜產銷履歷"
    assert rows[0]["source"] == "載具發票"


def test_no_messages_returns_empty():
    service = FakeService(listing={}, messages={}, attachments={})

    assert einvoice_sync.fetch_rows(service) == []


def test_broken_message_does_not_stop_the_batch():
    """一封信壞掉不該讓整批中斷 —— 這個工作跟每日推播共用 process。"""
    class Exploding(FakeMessages):
        def get(self, **kwargs):
            if kwargs["id"] == "bad":
                raise RuntimeError("boom")
            return super().get(**kwargs)

    good = _service_with_csv()
    inner = good._users.messages()
    service = FakeService(
        listing={"messages": [{"id": "bad"}, {"id": "m1"}]},
        messages=inner._messages,
        attachments=inner._attachments,
    )
    service._users._messages = Exploding(
        service._users._messages._listing,
        inner._messages,
        inner._attachments,
    )

    rows = einvoice_sync.fetch_rows(service)

    assert len(rows) == 1, "壞的那封略過,好的那封照常解析"


# ── 信件識別（等第一封信到達後要用來校正查詢） ──────────────

def _service_with_headers(sender, subject):
    inner = _service_with_csv()._users.messages()
    inner._messages["m1"]["payload"]["headers"] = [
        {"name": "From", "value": sender},
        {"name": "Subject", "value": subject},
    ]
    return FakeService(inner._listing, inner._messages, inner._attachments)


def test_with_meta_reports_sender_and_subject():
    """使用者已開通彙整通知但還不知道寄件人／主旨。

    信真的來的時候要能自動回報，不然得叫使用者自己去信箱翻。
    """
    service = _service_with_headers("einvoice@example.gov.tw", "115年7-8月消費發票彙整通知")

    rows, mails = einvoice_sync.fetch_rows(service, with_meta=True)

    assert len(rows) == 1
    assert mails[0]["from"] == "einvoice@example.gov.tw"
    assert mails[0]["subject"] == "115年7-8月消費發票彙整通知"


def test_with_meta_is_opt_in():
    """預設維持只回 rows —— 既有呼叫端不必改。"""
    rows = einvoice_sync.fetch_rows(_service_with_csv())

    assert isinstance(rows, list)
    assert rows and "name" in rows[0]


def test_missing_headers_do_not_crash():
    """信件缺 header 是常態，不能因此炸掉整批。"""
    rows, mails = einvoice_sync.fetch_rows(_service_with_csv(), with_meta=True)

    assert len(rows) == 1
    assert mails[0]["from"] == ""


# ── 查詢收窄（2026-09-07 收到第一封真實信件後）──────────────
#
# 實際寄件人：einvoice@einvoice.nat.gov.tw
# 實際主旨：財政部電子發票整合服務平台[手機條碼]-消費發票彙整通知，
#           手機條碼: /EK***VW(每月)(E-invoice Platform of Ministry of Finance…)

def test_query_pins_the_real_sender():
    """收窄前是「寬鬆猜」——每次都要把一堆無關的信抓下來拆附件。

    現在寄件人確定了，就該把它釘死：省下無謂的下載，也不會誤抓到
    別人轉寄的同名主旨。
    """
    assert "from:einvoice@einvoice.nat.gov.tw" in einvoice_sync.QUERY


def test_query_keeps_the_proven_subject_keyword():
    """主旨那段是實際命中過的，不要順手改掉。

    真實主旨帶 [手機條碼] 前綴與英文對照，寫死全文會在財政部
    改版時整批漏掉。
    """
    assert "消費發票彙整通知" in einvoice_sync.QUERY
    assert "has:attachment" in einvoice_sync.QUERY


# ── 一次性回報已功成身退 ────────────────────────────────────

def test_sync_no_longer_pushes_an_identity_report():
    """那則通知的用途是「跟使用者要寄件人與主旨」，已經拿到了。

    留著會每個月誤報一次：彙整通知每月一封，新的一封 added>0
    就會再推一則叫「首次命中」、而且類型標成 Error 的訊息。
    """
    import inspect

    src = inspect.getsource(einvoice_sync)

    assert "_report_mail_identity" not in src
    assert "首次命中" not in src


# ── 食材庫存只在使用者主動記時才動（2026-11-29）──────────────

def test_sync_does_not_touch_pantry():
    """排程跑發票同步時，不讀也不寫食材庫存；交易明細補明細照跑。"""

    class Notion:
        def pantry_load(self, *a, **k):
            raise AssertionError("不該讀食材庫存")

        def pantry_add(self, *a, **k):
            raise AssertionError("不該寫食材庫存")

    class Svc:
        def users(self):
            return self

        def messages(self):
            return self

        def list(self, **k):
            return self

        def execute(self):
            return {"messages": []}

    assert einvoice_sync.PANTRY_FROM_EINVOICE is False
    assert einvoice_sync.sync(service=Svc(), notion=Notion()) == (0, 0)
