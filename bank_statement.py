"""台北富邦銀行每月對帳單（Gmail 附件 PDF，身分證字號加密）→ 帳戶餘額。

2026-12-02：LINE「富邦對帳單」回報提到餘額的行（probe）；
sync() 每天 09:00 看有沒有新一期，有就把台幣／外幣活存餘額寫進 Notion「帳戶」表，
小帳本讀那張表顯示富邦餘額。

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
_ID_RE = re.compile(r"^[A-Za-z][12890]\d{8}$")
_HINT_RE = re.compile(r"PASS|PWD|PDF|FUB|BANK|ID_?NO|IDNUM|SECRET", re.I)


def hint_names(env=None):
    """可能是密碼的變數「名稱」（不含值），解不開時給人看。"""
    env = os.environ if env is None else env
    return sorted(k for k in env if _HINT_RE.search(k) and env.get(k))


def candidate_passwords(env=None):
    """[(變數名稱, 密碼)]，同一個值只試一次；英文字母一律大寫（富邦信上寫的）。"""
    env = os.environ if env is None else env
    out, seen = [], set()
    # 名稱裡有 FUBON／FUBAN（拼法不一定）的變數、或值長得像身分證字號的變數也算，
    # 排在固定名稱前面 —— 使用者取什麼名字都找得到（2026-12-02）
    extra = sorted(k for k in env if k not in PASSWORD_ENVS and (
        re.search(r"FUB[OA]N", k.upper()) or _ID_RE.match((env.get(k) or "").strip())))
    for name in (*extra, *PASSWORD_ENVS):
        val = (env.get(name) or "").strip()
        if not val:
            continue
        # Infisical 的 PDF_PASSWORD_PREFIX 是證券對帳單用的（身分證＋4 碼），
        # 銀行對帳單只要前 10 碼身分證 —— 2026-12-02 實測
        tries = [val, val.upper()]
        if len(val) > 10 and _ID_RE.match(val[:10]):
            tries.append(val[:10].upper())
        for v in tries:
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
        names = "、".join(hint_names(env)) or "（沒有）"
        return (f"🏦 「{subject}」解不開。\n試過的變數：{tried}\n"
                f"這個服務上看起來像密碼的變數名稱：{names}\n"
                "富邦的密碼是身分證字號（英文大寫），或你跟富邦約定的密碼。")
    lines = interesting_lines(text)
    head = [f"🏦 {subject}", f"✅ 用 {name} 解開，共 {pages} 頁，全文 {len(text)} 字"]
    if not lines:
        head.append("⚠️ 沒看到含「餘額／存款／合計」的行，版面要另外看。")
        return "\n".join(head)
    more = f"\n…還有 {len(lines) - _MAX_LINES} 行" if len(lines) > _MAX_LINES else ""
    return "\n".join(head + ["", "提到餘額的行（帳號只留末 4 碼）："] + lines[:_MAX_LINES]) + more


# ───────────────────────── 餘額解析 → Notion ─────────────────────────

_NUM = r"([\d,]+\.\d{2})"
_PERIOD_RE = re.compile(r"對帳單期間[:：]\s*(\d{4})/(\d{1,2})/(\d{1,2})\s*~\s*(\d{4})/(\d{1,2})/(\d{1,2})")
# 明細表一列：活期存款 淡水 ****0003****79 TWD 939.00（帳號富邦自己就遮了一部分）
_ROW_RE = re.compile(r"^(活期存款|活期儲蓄存款|外幣活期)\s+\S+\s+([\d*＊]{6,})\s+([A-Z]{3})\s+" + _NUM)


def _money(s):
    return float(s.replace(",", ""))


def parse_balances(text):
    """對帳單全文 → {"period_end": date, "accounts": [...], "fx_twd", "total"}；看不懂回 None。

    accounts 每個：{"kind": "台幣"/"外幣", "currency", "last4", "balance"}。
    """
    from datetime import date
    m = _PERIOD_RE.search(text or "")
    if not m:
        return None
    period_end = date(int(m.group(4)), int(m.group(5)), int(m.group(6)))
    accounts = []
    for raw in text.splitlines():
        line = re.sub(r"\s+", " ", raw).strip()
        r = _ROW_RE.match(line)
        if r:
            accounts.append({
                "kind": "外幣" if r.group(1) == "外幣活期" else "台幣",
                "currency": r.group(3),
                # 帳號中段被遮，只取最後一段沒遮的數字（最多 4 碼）
                "last4": re.search(r"(\d{1,4})$", r.group(2)).group(1),
                "balance": _money(r.group(4)),
            })

    def _total(label):
        t = re.search(r"^" + label + r"\s+" + _NUM, text, re.M)
        return _money(t.group(1)) if t else None

    if not accounts:
        return None
    return {
        "period_end": period_end,
        "accounts": accounts,
        "twd": _total("台幣存款"),
        "fx_twd": _total("外幣存款"),
        "total": _total("存款"),
    }


def sync(service=None, env=None, upsert=None):
    """最新一期富邦對帳單 → Notion 帳戶表。同一期同金額 upsert 回 same，不會重寫。"""
    if upsert is None:
        import notion_db
        upsert = notion_db.account_balance_upsert
    passwords = candidate_passwords(env)
    if not passwords:
        return "沒有對帳單密碼變數，跳過"
    if service is None:
        from gmail_reader import get_gmail_service
        service = get_gmail_service()
    subject, pdf = fetch_latest_pdf(service)
    if not subject or not pdf:
        return "找不到富邦對帳單"
    name, text, _ = decrypt_text(pdf, passwords)
    if not name:
        raise RuntimeError(f"「{subject}」解不開（試過 {len(passwords)} 組密碼）")
    data = parse_balances(text)
    if not data:
        raise RuntimeError(f"「{subject}」解開了但看不懂版面")
    out = []
    accts = data["accounts"]
    fx_count = sum(a["kind"] == "外幣" for a in accts)
    for a in accts:
        if a["kind"] == "台幣":
            twd, label = a["balance"], f"台北富邦 活存 ...{a['last4']}"
        else:
            # 外幣只有一個幣別時，折合台幣直接用對帳單的「外幣存款」總計
            twd = data["fx_twd"] if fx_count == 1 else None
            label = f"台北富邦 外幣活存 {a['currency']} ...{a['last4']}"
        res = upsert(label, "台北富邦", "存款", a["currency"], a["last4"],
                     a["balance"], twd, data["period_end"])
        out.append(f"{label} {a['balance']:,.2f}：{res}")
    return f"{subject}（{data['period_end']}）\n" + "\n".join(out)
