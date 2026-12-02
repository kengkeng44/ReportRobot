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


def test_auto_probe_respects_deadline(monkeypatch):
    from datetime import datetime
    sent = []
    monkeypatch.setenv("ADMIN_LINE_USER_ID", "U1")
    monkeypatch.setattr(bs, "probe", lambda: "ok")
    late = datetime.fromisoformat("2026-12-03T00:00:00+08:00")
    assert bs.auto_probe_once(lambda u, t: sent.append(t), now=late) is None and not sent
    early = datetime.fromisoformat("2026-12-02T19:00:00+08:00")
    assert bs.auto_probe_once(lambda u, t: sent.append((u, t)), now=early) == "ok"
    assert sent == [("U1", "ok")]


def test_jobs_window(monkeypatch):
    from datetime import datetime
    sent = []
    monkeypatch.setenv("ADMIN_LINE_USER_ID", "U1")
    monkeypatch.setattr(bs, "probe", lambda: "ok")
    since, until = bs.JOBS_PROBE_WINDOW
    push = lambda u, t: sent.append(t)
    for t in ("2026-12-02T15:00:00+08:00", "2026-12-02T21:50:00+08:00"):
        assert bs.auto_probe_once(push, now=datetime.fromisoformat(t), since=since, until=until) is None
    out = bs.auto_probe_once(push, now=datetime.fromisoformat("2026-12-02T21:00:00+08:00"),
                             since=since, until=until)
    assert out.startswith("（jobs 服務讀的）") and len(sent) == 1
