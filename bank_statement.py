"""台北富邦銀行每月對帳單（Gmail 附件 PDF，身分證字號加密）→ 帳戶餘額。

2026-12-02 第一版只「讀一次看看」：解密最新一期，把提到餘額的那幾行回給本人，
確認 PDF 版面後才寫正式解析、再接進淨值的「現金」。

密碼放 Railway 環境變數，名稱不確定使用者用哪個，依序試 PASSWORD_ENVS，
回報只說是哪個變數名稱成功，不回密碼本身。
"""

import base64
import os
import re
import tempfile

QUERY = 'from:service@bhu.taipeifubon.com.tw subject:銀行對帳單'

PASSWORD_ENVS = ("FUBON_BANK_PDF_PASSWORD", "FUBON_PDF_PASSWORD", "FUBON_PASSWORD",
                 "BANK_PDF_PASSWORD", "PDF_PASSWORD", "PDF_PASSWORD_PREFIX")

_KEYWORDS = ("餘額", "存款", "合計", "總計", "資產", "結存", "對帳期間", "資料日期")
_MAX_LINES = 40


def candidate_passwords(env=None):
    """[(變數名稱, 密碼)]，同一個值只試一次；英文字母一律大寫（富邦信上寫的）。"""
    env = os.environ if env is None else env
    out, seen = [], set()
    # 名稱裡有 FUBON／FUBAN（拼法不一定）的變數也算，排在固定名稱前面
    extra = sorted(k for k in env if re.search(r"FUB[OA]N", k.upper()) and k not in PASSWORD_ENVS)
    for name in (*extra, *PASSWORD_ENVS):
        val = (env.get(name) or "").strip()
        if not val:
            continue
        for v in (val, val.upper()):
            if v not in seen:
                seen.add(v)
                out.append((name, v))
    return out


def mask_numbers(line):
    """帳號這類 8 碼以上的連續數字只留末 4 碼；金額有逗號或小數點，不會被遮。"""
    return re.sub(r"\d{8,}", lambda m: "＊" * 4 + m.group(0)[-4:], line)


def interesting_lines(text):
    lines = []
    for raw in (text or "").splitlines():
        line = re.sub(r"\s+", " ", raw).strip()
        if line and any(k in line for k in _KEYWORDS):
            lines.append(mask_numbers(line))
    return lines


def _pdf_parts(payload):
    if not isinstance(payload, dict):
        return
    name = payload.get("filename") or ""
    body = payload.get("body") or {}
    if name.lower().endswith(".pdf") and body.get("attachmentId"):
        yield payload
    for sub in payload.get("parts") or []:
        yield from _pdf_parts(sub)


def _subject(payload):
    for h in payload.get("headers") or []:
        if (h.get("name") or "").lower() == "subject":
            return h.get("value") or ""
    return ""


def fetch_latest_pdf(service):
    """(主旨, PDF bytes)；找不到回 (None, None)。"""
    res = service.users().messages().list(userId="me", q=QUERY, maxResults=1).execute()
    msgs = res.get("messages") or []
    if not msgs:
        return None, None
    msg = service.users().messages().get(userId="me", id=msgs[0]["id"]).execute()
    payload = msg.get("payload") or {}
    for part in _pdf_parts(payload):
        att = service.users().messages().attachments().get(
            userId="me", messageId=msgs[0]["id"], id=part["body"]["attachmentId"]).execute()
        return _subject(payload), base64.urlsafe_b64decode(att["data"])
    return _subject(payload), None


def decrypt_text(pdf_bytes, passwords):
    """試每組密碼 → (成功的變數名稱, 全文, 頁數)；都不行回 (None, None, 0)。"""
    import pdfplumber
    import pikepdf

    fd, src = tempfile.mkstemp(suffix=".pdf")
    os.close(fd)
    dst = src + ".plain.pdf"
    try:
        with open(src, "wb") as f:
            f.write(pdf_bytes)
        for name, pw in passwords:
            try:
                with pikepdf.open(src, password=pw) as pdf:
                    pdf.save(dst)
            except pikepdf.PasswordError:
                continue
            with pdfplumber.open(dst) as pdf:
                pages = [p.extract_text() or "" for p in pdf.pages]
            return name, "\n".join(pages), len(pages)
        return None, None, 0
    finally:
        for p in (src, dst):
            try:
                os.remove(p)
            except OSError:
                pass


def probe(service=None, env=None):
    """讀最新一期對帳單，回給 LINE 的文字。不寫任何東西。"""
    passwords = candidate_passwords(env)
    if not passwords:
        return ("🏦 Railway 上找不到對帳單密碼。\n變數名稱要含 FUBON，或用其中一個："
                + "、".join(PASSWORD_ENVS))
    if service is None:
        from gmail_reader import get_gmail_service
        service = get_gmail_service()
    subject, pdf = fetch_latest_pdf(service)
    if not subject:
        return "🏦 Gmail 找不到台北富邦銀行對帳單的信。"
    if not pdf:
        return f"🏦 找到「{subject}」，但信裡沒有 PDF 附件。"
    name, text, pages = decrypt_text(pdf, passwords)
    if not name:
        tried = "、".join(dict.fromkeys(n for n, _ in passwords))
        return (f"🏦 「{subject}」解不開。\n試過的變數：{tried}\n"
                "富邦的密碼是身分證字號（英文大寫），或你跟富邦約定的密碼。")
    lines = interesting_lines(text)
    head = [f"🏦 {subject}", f"✅ 用 {name} 解開，共 {pages} 頁，全文 {len(text)} 字"]
    if not lines:
        head.append("⚠️ 沒看到含「餘額／存款／合計」的行，版面要另外看。")
        return "\n".join(head)
    more = f"\n…還有 {len(lines) - _MAX_LINES} 行" if len(lines) > _MAX_LINES else ""
    return "\n".join(head + ["", "提到餘額的行（帳號只留末 4 碼）："] + lines[:_MAX_LINES]) + more
