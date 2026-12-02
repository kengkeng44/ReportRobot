import base64

import pikepdf
import pytest

import bank_statement as bs
import command_router as cr


def test_candidate_passwords_order_and_upper():
    env = {"PDF_PASSWORD": "a123456789", "FUBON_BANK_PDF_PASSWORD": "Z999"}
    got = bs.candidate_passwords(env)
    assert got[0] == ("FUBON_BANK_PDF_PASSWORD", "Z999")
    assert ("PDF_PASSWORD", "A123456789") in got
    assert ("PDF_PASSWORD", "a123456789") in got


def test_candidate_passwords_dedup_and_empty():
    assert bs.candidate_passwords({}) == []
    env = {"PDF_PASSWORD": "A1", "PDF_PASSWORD_PREFIX": "A1"}
    assert bs.candidate_passwords(env) == [("PDF_PASSWORD", "A1")]


def test_mask_numbers_keeps_amounts():
    line = "活期儲蓄存款 01234567890123 餘額 85,432 1234567.00"
    out = bs.mask_numbers(line)
    assert "01234567890123" not in out and "0123" in out
    assert "85,432" in out


def test_interesting_lines_filters():
    text = "對帳期間 2026/10/01-2026/10/31\n轉帳 12,870\n  帳戶   餘額   85,432  "
    assert bs.interesting_lines(text) == ["對帳期間 2026/10/01-2026/10/31", "帳戶 餘額 85,432"]


def _encrypted_pdf(tmp_path, pw):
    pdf = pikepdf.new()
    pdf.add_blank_page()
    path = tmp_path / "s.pdf"
    pdf.save(path, encryption=pikepdf.Encryption(owner=pw, user=pw))
    return path.read_bytes()


def test_decrypt_tries_each_password(tmp_path):
    data = _encrypted_pdf(tmp_path, "A123")
    name, text, pages = bs.decrypt_text(data, [("X", "nope"), ("PDF_PASSWORD", "A123")])
    assert name == "PDF_PASSWORD" and pages == 1


def test_decrypt_all_wrong(tmp_path):
    data = _encrypted_pdf(tmp_path, "A123")
    assert bs.decrypt_text(data, [("X", "nope")]) == (None, None, 0)


class _Svc:
    """假 Gmail service：users().messages().list/get/attachments().get"""

    def __init__(self, msgs, msg=None, att=None):
        self._msgs, self._msg, self._att = msgs, msg, att

    def users(self):
        return self

    def messages(self):
        return self

    def attachments(self):
        return self

    def list(self, **kw):
        return _Exec({"messages": self._msgs})

    def get(self, **kw):
        return _Exec(self._att if "messageId" in kw else self._msg)


class _Exec:
    def __init__(self, v):
        self.v = v

    def execute(self):
        return self.v


def test_probe_without_password():
    assert "找不到對帳單密碼" in bs.probe(service=_Svc([]), env={})


def test_probe_no_mail():
    assert "找不到" in bs.probe(service=_Svc([]), env={"PDF_PASSWORD": "A"})


def test_probe_reads_pdf(tmp_path):
    data = _encrypted_pdf(tmp_path, "A123")
    msg = {"payload": {"headers": [{"name": "Subject", "value": "台北富邦銀行2026年10月銀行對帳單"}],
                       "parts": [{"filename": "銀行對帳單.PDF", "body": {"attachmentId": "x"}}]}}
    att = {"data": base64.urlsafe_b64encode(data).decode()}
    out = bs.probe(service=_Svc([{"id": "m"}], msg, att), env={"PDF_PASSWORD": "a123"})
    assert "用 PDF_PASSWORD 解開" in out and "共 1 頁" in out
    assert "a123" not in out and "A123" not in out


@pytest.mark.parametrize("text", ["/富邦對帳單", "銀行餘額", "/讀富邦對帳單"])
def test_command_parses_and_is_admin_only(text):
    assert cr.parse(text)[0] == "bank_statement"
    assert "bank_statement" in cr._ADMIN_KINDS


def test_candidate_passwords_finds_any_fubon_name():
    env = {"FUBAN_PWD": "x1", "Fubon_Statement": "y2", "OTHER": "z"}
    names = [n for n, _ in bs.candidate_passwords(env)]
    assert "FUBAN_PWD" in names and "Fubon_Statement" in names and "OTHER" not in names


def test_candidate_passwords_finds_id_like_value_any_name():
    env = {"MY_SECRET_THING": "a123456789", "LINE_TOKEN": "abc"}
    got = bs.candidate_passwords(env)
    assert ("MY_SECRET_THING", "A123456789") in got
    assert all(n != "LINE_TOKEN" for n, _ in got)


def test_hint_names_only_names():
    env = {"FUBON_PWD": "x", "ID_NO": "y", "LINE_TOKEN": "z", "PDF_PASSWORD": ""}
    assert bs.hint_names(env) == ["FUBON_PWD", "ID_NO"]


def test_candidate_passwords_id_prefix_of_longer_value():
    # 證券用的變數是身分證＋4 碼，銀行對帳單只要前 10 碼
    got = [v for _, v in bs.candidate_passwords({"PDF_PASSWORD_PREFIX": "a1234567890101"})]
    assert "A123456789" in got


_SAMPLE = """對帳單期間：2026/10/01~2026/10/31
資產 本月餘額(折合台幣) 貸款 本月餘額(折合台幣)
存款 1,132.00 分期型房貸 -
台幣存款 939.00 循環型貸款 -
外幣存款 193.00 信用貸款 -
帳戶種類 分行 帳號 幣別 存單號碼 餘額 起存日 到期日 計息方式 定存利率 備註
活期存款 淡水 ****0003****79 TWD 939.00
台幣存款總計 939.00
外幣活期 淡水 ****0003****79 USD 5.92
"""


def test_parse_balances():
    from datetime import date
    d = bs.parse_balances(_SAMPLE)
    assert d["period_end"] == date(2026, 10, 31)
    assert d["total"] == 1132.0 and d["twd"] == 939.0 and d["fx_twd"] == 193.0
    assert d["accounts"] == [
        {"kind": "台幣", "currency": "TWD", "last4": "79", "balance": 939.0},
        {"kind": "外幣", "currency": "USD", "last4": "79", "balance": 5.92},
    ]


def test_parse_balances_unknown_layout():
    assert bs.parse_balances("沒有期間") is None
    assert bs.parse_balances("對帳單期間：2026/10/01~2026/10/31\n沒有帳戶") is None


def test_sync_writes_each_account(monkeypatch):
    calls = []
    monkeypatch.setattr(bs, "fetch_latest_pdf", lambda svc: ("台北富邦銀行2026年10月銀行對帳單", b"pdf"))
    monkeypatch.setattr(bs, "decrypt_text", lambda pdf, pw: ("PDF_PASSWORD", _SAMPLE, 4))
    out = bs.sync(service=object(), env={"PDF_PASSWORD": "A123456789"},
                  upsert=lambda *a: calls.append(a) or "created")
    assert [c[0] for c in calls] == ["台北富邦 活存 ...79", "台北富邦 外幣活存 USD ...79"]
    assert calls[0][5:7] == (939.0, 939.0) and calls[1][5:7] == (5.92, 193.0)
    assert "created" in out


def test_sync_raises_when_undecryptable(monkeypatch):
    monkeypatch.setattr(bs, "fetch_latest_pdf", lambda svc: ("s", b"pdf"))
    monkeypatch.setattr(bs, "decrypt_text", lambda pdf, pw: (None, None, 0))
    with pytest.raises(RuntimeError):
        bs.sync(service=object(), env={"PDF_PASSWORD": "x"}, upsert=lambda *a: "x")
