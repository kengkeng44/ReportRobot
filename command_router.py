"""
解析使用者輸入文字，dispatch 到對應的查詢函式。
支援多種觸發：/2330、2330、查2330、AAPL、查AAPL、仁和持股、我的持股、持股 等。
"""

import re
from datetime import date as _date


_PORTFOLIO_KEYWORDS = {
    "仁和持股", "我的持股", "持股", "持倉", "我的股票",
    "portfolio", "Portfolio", "PORTFOLIO",
}

_HELP_KEYWORDS = {
    "help", "Help", "HELP", "說明", "指令", "功能", "幫助", "教學", "?", "？",
}

_COST_KEYWORDS = {
    "cost", "Cost", "COST", "用量", "費用", "成本", "stats",
}
_LINE_QUOTA_KEYWORDS = {
    "額度", "line額度", "LINE額度", "line配額", "LINE配額", "quota", "Quota", "QUOTA",
}

# 投資分頁那兩顆按鈕。功能本來就寫好了（markets / premarket），
# 只是一直沒接上指令，所以按下去會掉進付費的 free_query。
_MARKET_KEYWORDS = {
    "大盤", "指數", "大盤指數", "market", "Market", "MARKET",
}

# 發票品項查詢。「買了什麼」要排在 _PANTRY_ADD_RE 前面，
# 不然會被「買了」的前綴吃掉變成入庫指令。
_EINVOICE_KEYWORDS = {
    "買了什麼", "品項", "發票", "明細", "消費明細", "發票明細",
}
_PREMARKET_KEYWORDS = {
    "盤前", "盤前報告", "premarket", "Premarket", "PREMARKET",
}

# 個人指令（只在 1 對 1 chat 觸發）
_REMINDER_RE = re.compile(r"^(?:提醒|remind)\s*(.*)$", re.IGNORECASE)
_REMINDER_LIST_KEYWORDS = {"提醒", "remind", "提醒清單", "我的提醒"}
_REMINDER_CANCEL_RE = re.compile(r"^(?:取消提醒|cancel)\s+(\d+)$")
_TODO_RE = re.compile(r"^(?:加|新增)?(?:待辦事項|代辦事項|待辦|代辦|帶辦|todo)[\s:：，,]*(.*)$", re.IGNORECASE)
_TODO_LIST_KEYWORDS = {"待辦", "代辦", "todo", "待辦清單", "代辦清單", "待辦事項", "代辦事項"}

# 煮飯模板。Rich Menu 的煮飯分頁會送出這些字串，一定要解析得到。
# 「買了 / 用掉」用行首錨定的 regex，不需要前綴 —— 家人講「我今天買了菜」
# 不是以「買了」開頭，所以不會誤觸發。
_PANTRY_LIST_KEYWORDS = {"庫存", "食材", "冰箱", "pantry"}
_PANTRY_EXPIRING_KEYWORDS = {"快過期", "過期", "即期", "expiring"}
_COOK_KEYWORDS = {"煮什麼", "吃什麼", "今天煮什麼", "cook"}
_SHOPPING_KEYWORDS = {"採購", "採購清單", "購物清單", "shopping"}
_PANTRY_ADD_RE = re.compile(r"^(?:買了|買|採買)\s*(.*)$")
_PANTRY_CONSUME_RE = re.compile(r"^(?:用掉|吃掉|用完)\s*(.*)$")

# 財務分頁。同樣用行首錨定，不要求前綴。
_SPENDING_KEYWORDS = {"本月支出", "這個月花多少", "月支出", "spending"}
_RECENT_KEYWORDS = {"最近交易", "最近消費", "近期交易", "recent"}
# 原本是每日推播的第五張卡，2026-08-16 拿掉改成要看時自己問。
# 跟 _RECENT_KEYWORDS 的差別：這個只看「資料裡最新的那一天」並附本月累計
# 與資料過舊警告，最近交易則是平鋪最近 10 筆。
_LATEST_DAY_KEYWORDS = {"最新消費", "最近一天消費", "昨天花多少", "今天花多少"}
_CARD_KEYWORDS = {"卡費", "信用卡帳單", "帳單", "card"}
_NETWORTH_KEYWORDS = {"淨值", "資產", "networth"}
# 讀一次富邦銀行對帳單 PDF（admin-only，2026-12-02）
_BANK_STATEMENT_KEYWORDS = {"富邦對帳單", "銀行餘額", "讀富邦對帳單"}
_MANUAL_RE = re.compile(r"^(?:記一筆|記帳)\s*(.*)$")
# 「品項 金額 [個人|單人|共同]」整句。品項要有中文且不以數字開頭：
# 「2330」是查股票、「0050 0056」是聊天，都不該被當成一筆帳。
# 品項限 12 字以內 —— 一整句聊天「我今天走了 8000」不是在記帳。
_QUICK_ENTRY_RE = re.compile(
    r"^(?=[^\d])(?=.*[一-鿿])(.{1,12}?)\s*(\d+(?:\.\d+)?)\s*(?:元|塊)?\s*(個人|單人|共同)?$")
_SHOPPING_ADD_RE = re.compile(r"^(?:要買|待買)\s*(.*)$")
_SHOPPING_BOUGHT_RE = re.compile(r"^(?:買好了|買到了)\s*(.*)$")
_PREVIEW_KEYWORDS = {"預覽", "preview", "Preview", "PREVIEW", "test", "預覽報告"}
_WHOAMI_KEYWORDS = {"我的id", "我的ID", "我的Id", "myid", "MyID", "MYID", "whoami", "我是誰"}

# Admin-only（user 本人 LINE userId == ADMIN_LINE_USER_ID 才能用）
# Gmail 含財務 PII 一律歸這類
_FINANCE_OVERVIEW_KEYWORDS = {
    "財務", "我的財務", "finance", "Finance", "FINANCE", "財務總覽",
    "帳單", "信用卡", "信用卡帳單", "對帳單",
    "訂閱", "訂閱費", "月費", "subscription", "subscriptions",
    "扣款", "自動扣繳", "繳費", "autopay",
}
_FINANCE_DETAIL_KEYWORDS = {
    "財務詳細", "詳細財務", "財務 詳細", "詳細 財務",
    "finance detail", "finance details", "finance full",
}

PERSONAL_ONLY_MSG = (
    "🤫 這是私人指令，請在 1 對 1 chat 跟我說。\n"
    "在 LINE 找「喵管家」單獨對話，不會打擾家庭群組。"
)
ADMIN_ONLY_MSG = (
    "🔒 這個指令會讀取本人 Gmail 財務資訊，只有專案擁有者本人能用。"
)

HELP_TEXT = (
    "🐱 喵管家指令清單\n"
    "\n"
    "📈 查股票（直接打代號）\n"
    "  • 台股：2330 / /2330 / 查2330\n"
    "  • 美股：AAPL / /aapl / 查TSLA\n"
    "  • ETF：00631L / 0050 / SPY / QQQ\n"
    "  • 中文公司名（要加 / 或 查）：/鼎天 / 查台積\n"
    "\n"
    "📊 比較兩檔績效（要加 /）\n"
    "  • /比較 0050 0056 1y\n"
    "  • /比較 加權 櫃買 ytd\n"
    "  • /SPY vs QQQ 3m\n"
    "  • /台積 跟 鴻海 比較 6m\n"
    "  區間：1m / 3m / 6m / 1y / ytd / 5y / max（可省略）\n"
    "\n"
    "📊 大盤與盤前\n"
    "  • /大盤 或 /指數   ← 台股加權、美股、匯率等即時報價（免費）\n"
    "  • /盤前            ← 跟早上推播同一份盤前報告\n"
    "    ℹ️ 盤前含 AI 整理那段會計費，但同一天只算一次（早上跑過就重用）\n"
    "\n"
    "💼 查仁和持倉\n"
    "  • 仁和持股 / 我的持股 / 持股 / 持倉\n"
    "\n"
    "💳 財務（1 對 1 才能用）\n"
    "  • 本月支出 / 最近交易 / 卡費 / 淨值\n"
    "  • 最新消費   ← 最新一天的明細 + 本月累計（原本在每日推播，已改成用問的）\n"
    "  • 午餐 120      ← 私訊直接打就記好(預設個人),不用打「記一筆」\n"
    "  • 記一筆        ← 跳常記的組合,按一下就記好;也有表單按鈕\n"
    "  • 記一筆 午餐 120 個人   ← 舊寫法照樣可以\n"
    "  • 記一筆 晚餐 600 共同   ← 共同消費自動除以 2 記你那半\n"
    "  • 記一筆 薪水 50000     ← 含薪水/獎金/退款會記成收入\n"
    "  信用卡消費每天 15:30 自動同步進 Notion\n"
    "\n"
    "🧾 買了什麼（具體品項）\n"
    "  • /買了什麼 或 /品項 或 /發票\n"
    "  ℹ️ 信用卡通知只有「商店名 + 金額」，買了哪些菜銀行收不到。\n"
    "     品項來自財政部手機條碼載具，只有結帳時掃了條碼的才查得到\n"
    "\n"
    "🍳 煮飯（1 對 1 才能用）\n"
    "  • 買了          ← 只打這兩個字會跳一排常買清單，點一下就入庫\n"
    "  • 買了 高麗菜1顆 番茄5顆   ← 一次加好幾樣還是打字快，沒寫數量當 1\n"
    "  • 庫存 / 快過期 / 煮什麼\n"
    "  • 用掉 高麗菜   ← 標成用完，並自動排進採購清單\n"
    "  分類、到期日、營養都會自動帶入（營養是粗估）\n"
    "\n"
    "🛒 採買清單（1 對 1 才能用）\n"
    "  • 要買 醬油     ← 加進採購清單\n"
    "  • 採購          ← 看目前要買什麼\n"
    "  • 買好了 醬油   ← 從清單移走（買回來的請用「買了」入庫存）\n"
    "\n"
    "🤖 自由問答（要加 /）\n"
    "  • /Fed 最新利率動向       ← 預設精簡版（200-350 字）\n"
    "  • /詳細 黃金未來價格      ← 詳細版（IC Memo、bull/base/bear 6 塊）\n"
    "  • 詳細版觸發詞：詳細 / 完整 / 深入 / 深度 / 詳盡 / 分析報告 / detail / full\n"
    "  • 不認得的中文指令會丟給 AI 上網查\n"
    "\n"
    "💰 看 AI 用量與費用\n"
    "  • /cost 或 /用量 或 /費用 或 /成本\n"
    "\n"
    "📊 LINE Push 月配額\n"
    "  • /額度 或 /quota\n"
    "  ℹ️ Free Plan 200 則/月；超 80%/90%/100% 自動 warn admin\n"
    "\n"
    "📋 待辦清單（只在 1 對 1 chat 有效）\n"
    "  • /待辦 加 [內容]    新增\n"
    "  • /待辦              看清單卡片（可直接按「完成」按鈕）\n"
    "  • /待辦 完成 [編號]  完成（自動移除）\n"
    "  • /待辦 刪 [編號]    刪除\n"
    "  • /待辦 清空         清掉全部\n"
    "  ℹ️ 不會自動 nag，請定期打 /待辦 看清單\n"
    "\n"
    "⏰ 提醒（1 對 1 chat 和記帳群組有效，響一次就結束）\n"
    "  • /提醒 30 分鐘後 喝水\n"
    "  • /提醒 2 小時後 開會\n"
    "  • /提醒 明天 9:30 會議\n"
    "  • /提醒 今天 18:00 倒垃圾\n"
    "  • /提醒              看清單卡片（可直接按「延後 30 分」「取消」）\n"
    "  • /取消提醒 [編號]\n"
    "\n"
    "🧪 預覽每日情報（只在 1 對 1 chat 有效）\n"
    "  • /預覽 或 /preview\n"
    "  ℹ️ 1-2 分鐘內 push 一份天氣 + 盤前給你（force 強跑、不發群組）\n"
    "\n"
    "💳 個人 Gmail 財務查詢（限本人 LINE 帳號）\n"
    "  • /財務     ← 精簡版：持股概況 + 信用卡分類總和 + ⚡ 大筆消費(≥3000)\n"
    "  • /財務詳細 ← 詳細版：信用卡逐筆 + 訂閱 + 證券手續費 + 月加總\n"
    "  • 同義詞：/帳單 /訂閱 /扣款 都觸發精簡版\n"
    "  ℹ️ 要先設 ADMIN_LINE_USER_ID（用 /我的id 取得自己的 LINE userId）\n"
    "\n"
    "🆔 取得自己的 LINE userId（首次設定 admin 用）\n"
    "  • /我的id 或 /whoami\n"
    "  ℹ️ 把回傳的 U 開頭字串貼到 Infisical 的 ADMIN_LINE_USER_ID\n"
    "\n"
    "⚠️ 即時警示（自動推送，不用打指令；每 5 分鐘背景檢查）\n"
    "  • CWA 颱風警報新發布 → 群組 + admin（卡片式）\n"
    "  • 重要 Gmail（GMAIL_FORWARD_FROM 設的寄件人）→ admin\n"
    "\n"
    "🆘 顯示這個說明\n"
    "  • help / 說明 / 指令 / 功能 / 幫助 / 教學 / ?\n"
    "\n"
    "📅 每天早上自動推送（橫滑卡片，1 則，只有三張）\n"
    "  • 💫 今日一則（小知識或笑話 + 節日）\n"
    "  • 🌤️ 淡水區天氣 + 近期活動\n"
    "  • 📊 盤前報告（週末略過）\n"
    "  ℹ️ 食材提醒與消費卡片已拿掉，改成想看時自己問：\n"
    "     打「快過期」看食材（每樣附「已用掉」按鈕），打「最新消費」看花費\n"
    "\n"
    "ℹ️ 一般聊天不會被當指令，家人聊天不會被打擾。"
)


def _format_cost_stats(stats):
    """把 usage_tracker.get_stats() 的 dict 轉成 LINE 友善排版（當月、依功能）。"""
    month = stats.get("month", "")
    lines = [f"<b>💰 AI 用量統計（{month}）</b>", ""]

    by_feature = stats.get("by_feature", {})
    if not by_feature:
        lines.append("（本月尚無 AI 呼叫紀錄）")
    else:
        lines.append("＜依功能＞")
        for feature, data in by_feature.items():
            ws = data.get("web_searches", 0)
            ws_str = f"、🔍{ws}" if ws else ""
            lines.append(f"• {feature}：${data['estimated_cost_usd']:.4f}")
            lines.append(f"    呼叫 {data['calls']} 次{ws_str}")
        lines.append("")

    if stats.get("web_search_calls"):
        lines.append(f"🔍 Web Search 共 {stats['web_search_calls']} 次"
                     f"（約 ${stats['web_search_cost_usd']:.4f}）")
        lines.append("")

    lines.append(f"📊 本月累計：${stats.get('total_estimated_cost_usd', 0):.4f}")
    lines.append("")
    persist = "✅ Notion 持久化（跨 redeploy 保留）" if stats.get("persisted") \
        else "⚠️ in-memory 計數（redeploy 歸零）"
    lines.append(f"ℹ️ {persist}")
    return "\n".join(lines)

# 偵測前綴：開頭是 / 或「查」
_HAS_PREFIX_RE = re.compile(r"^\s*[/查]")
# 真正去掉前綴 + 內外空白
_STRIP_PREFIX_RE = re.compile(r"^\s*[/查]?\s*")

_TW_RE = re.compile(r"^(\d{4,6}[A-Z]?)$")               # 台股 4-6 位數字（可選一個英文）
_US_LOOSE_RE = re.compile(r"^([A-Za-z]{1,5})$")         # 帶前綴時：放寬大小寫
_US_STRICT_RE = re.compile(r"^([A-Z]{2,5})$")           # 不帶前綴：全大寫且 ≥ 2 字
                                                          # 避免 'hi'/'ok' 等日常字觸發
_CJK_RE = re.compile(r"[一-鿿]")                # 中日韓統一漢字


def _strip_prefix(text):
    if not text:
        return ""
    return _STRIP_PREFIX_RE.sub("", text).strip()


# 比較指令的 regex（支援多種寫法）
_COMPARE_PATTERNS = [
    re.compile(r"^比較\s*[:：]?\s*(\S+)\s+(\S+)(?:\s+(\S+))?$"),         # 比較 X Y [period]
    re.compile(r"^(\S+)\s+vs\s+(\S+)(?:\s+(\S+))?$", re.IGNORECASE),      # X vs Y [period]
    re.compile(r"^(\S+)\s*(?:跟|和|對)\s*(\S+)\s*比較?(?:\s+(\S+))?$"),    # X 跟 Y 比較 [period]
    re.compile(r"^(\S+)\s*(?:跟|和|對)\s*(\S+)\s+(\S+)\s*比較?$"),         # X 跟 Y period 比較
]


# 選單的「比較」是預填鍵盤，使用者可能只補一檔就送出。那樣會漏到付費的
# free_query 買一段廢話，所以攔下來回用法就好。
_COMPARE_INCOMPLETE_RE = re.compile(r"^比較\s*[:：]?\s*(\S*)$")

COMPARE_USAGE = (
    "要比哪兩檔?這樣打:\n"
    "/比較 0050 0056 1y\n\n"
    "區間可省略,支援 1m / 3m / 6m / 1y / ytd / 5y / max。\n"
    "中文名也可以:/比較 台積電 鴻海"
)


def _try_parse_compare(cleaned):
    """試 parse 比較指令；成功回 (sym1, sym2, period_or_None)。"""
    for pat in _COMPARE_PATTERNS:
        m = pat.match(cleaned)
        if m:
            groups = m.groups()
            sym1, sym2 = groups[0], groups[1]
            period = groups[2] if len(groups) >= 3 else None
            return (sym1, sym2, period)
    return None


def _find_tw_ticker_by_name(query):
    """從 twstock 對照表反查包含 query 的 ticker；多個 match 取最短代號（通常是主要的）。
    找不到時印 log 方便 debug typo（如永崴/永葳/永威），但不主動回應使用者。"""
    if not query or not _CJK_RE.search(query):
        return None
    try:
        import twstock
        candidates = [code for code, info in twstock.codes.items()
                      if info.name and query in info.name]
        if not candidates:
            print(f"中文反查無 match: {query!r}（可能是 typo 或 twstock 對照表沒收錄）")
            return None
        # 過濾掉超過 6 位的（權證、特殊金融商品代號通常 6 位以上）
        normal = [c for c in candidates if len(c) <= 6]
        pool = normal or candidates
        return min(pool, key=len)
    except Exception as e:
        print(f"twstock 中文名查詢失敗 ({query}): {e}")
        return None


_PRIVATE_SHORTCUTS = {"整理定位", "定位整理", "整理今天定位", "明天行程", "明日行程", "共同明細", "共同最近", "共同帳本", "山屋", "山屋空位"}


def parse(text):
    """回 (kind, arg) 或 None。kind ∈ {'help', 'portfolio', 'stock', 'compare', 'free_query'}。"""
    if not text:
        return None
    has_prefix = bool(_HAS_PREFIX_RE.match(text))
    cleaned = _strip_prefix(text)
    if not cleaned:
        return None

    if cleaned in _HELP_KEYWORDS:
        return ("help", None)

    # 生活選單的本人專用按鈕（整理定位、明天行程、共同明細）。本人在 handle()
    # 最前面就被接走了；走到這裡的是家人按到 —— 回一句說明，不能掉進付費 AI 問答
    if cleaned in _PRIVATE_SHORTCUTS:
        return ("private_shortcut", cleaned)

    if cleaned in _COST_KEYWORDS:
        return ("cost", None)

    if cleaned in _LINE_QUOTA_KEYWORDS:
        return ("line_quota", None)

    # 要排在 _PANTRY_ADD_RE 前面：「買了什麼」會被「買了」的前綴吃掉
    if cleaned in _EINVOICE_KEYWORDS:
        return ("einvoice_items", None)

    # 要排在股票代號查詢前面：「大盤」「盤前」都是中文，會被中文反查吃掉
    if cleaned in _MARKET_KEYWORDS:
        return ("market", None)

    if cleaned in _PREMARKET_KEYWORDS:
        return ("premarket", None)

    if cleaned in _PORTFOLIO_KEYWORDS:
        return ("portfolio", None)

    if cleaned in _PREVIEW_KEYWORDS:
        return ("preview", None)

    if cleaned in _WHOAMI_KEYWORDS:
        return ("whoami", None)

    # 個人 Gmail 財務查詢（admin-only）— /財務詳細 優先比對（含「財務」字也算詳細）
    if cleaned in _BANK_STATEMENT_KEYWORDS:
        return ("bank_statement", None)
    if cleaned in _FINANCE_DETAIL_KEYWORDS:
        return ("finance_overview_detail", None)
    if cleaned in _FINANCE_OVERVIEW_KEYWORDS:
        return ("finance_overview", None)

    # 個人指令：提醒
    if cleaned in _REMINDER_LIST_KEYWORDS:
        return ("reminder_list", None)
    m = _REMINDER_CANCEL_RE.match(cleaned)
    if m:
        return ("reminder_cancel", int(m.group(1)))
    m = _REMINDER_RE.match(cleaned)
    if m and m.group(1).strip():
        return ("reminder_add", m.group(1).strip())

    # 個人指令：待辦
    if cleaned in _TODO_LIST_KEYWORDS:
        return ("todo_list", None)
    m = _TODO_RE.match(cleaned)
    if m and m.group(1).strip():
        return ("todo", m.group(1).strip())

    # 個人指令：煮飯模板
    if cleaned in _PANTRY_LIST_KEYWORDS:
        return ("pantry_list", None)
    if cleaned in _PANTRY_EXPIRING_KEYWORDS:
        return ("pantry_expiring", None)
    if cleaned in _COOK_KEYWORDS:
        return ("cook_what", None)
    if cleaned in _SHOPPING_KEYWORDS:
        return ("shopping_list", None)
    m = _SHOPPING_ADD_RE.match(cleaned)
    if m:
        return ("shopping_add", m.group(1).strip() or None)
    m = _SHOPPING_BOUGHT_RE.match(cleaned)
    if m:
        return ("shopping_bought", m.group(1).strip() or None)
    m = _PANTRY_ADD_RE.match(cleaned)
    if m:
        # Rich Menu 的「買了」格子送出的是不帶品項的 /買了 → arg=None，回提示
        return ("pantry_add", m.group(1).strip() or None)
    m = _PANTRY_CONSUME_RE.match(cleaned)
    if m:
        return ("pantry_consume", m.group(1).strip() or None)

    # 個人指令：財務
    if cleaned in _SPENDING_KEYWORDS:
        return ("fin_spending", None)
    if cleaned in _RECENT_KEYWORDS:
        return ("fin_recent", None)
    if cleaned in _LATEST_DAY_KEYWORDS:
        return ("fin_latest_day", None)
    if cleaned in _CARD_KEYWORDS:
        return ("fin_card", None)
    if cleaned in _NETWORTH_KEYWORDS:
        return ("fin_networth", None)
    m = _MANUAL_RE.match(cleaned)
    if m:
        return ("fin_manual", m.group(1).strip() or None)

    # 比較指令（必須要前綴，避免「台積跟鴻海比較」之類聊天誤觸發）
    if has_prefix:
        compare = _try_parse_compare(cleaned)
        if compare:
            return ("compare", compare)
        # 只補了一檔（或什麼都沒補）就送出 —— 回用法，別漏到付費的 AI
        if _COMPARE_INCOMPLETE_RE.match(cleaned):
            return ("compare", None)

    if _TW_RE.match(cleaned):
        return ("stock", cleaned)

    # 美股：帶前綴接受任意大小寫；不帶前綴必須全大寫且 ≥ 2 字
    if has_prefix:
        m = _US_LOOSE_RE.match(cleaned)
        if m:
            return ("stock", cleaned.upper())
    else:
        m = _US_STRICT_RE.match(cleaned)
        if m:
            return ("stock", cleaned)

    # 中文公司名 → 反查 twstock 拿 ticker（例：/鼎天 → 3306、台積 → 2330）
    # 必須帶前綴 / 或 查 才接受，避免家人講「我有買台積」誤觸發
    if has_prefix and _CJK_RE.search(cleaned):
        ticker = _find_tw_ticker_by_name(cleaned)
        if ticker:
            return ("stock", ticker)
        # 既然有 / 前綴 + 中文 + 找不到對應股票/指令，就丟給 AI 自由發揮
        return ("free_query", cleaned)

    # 不帶「記一筆」的記帳：「午餐 120」「晚餐 600 共同」。排在最後，
    # 前面所有指令都沒接走才算。是否真的記帳由 _dispatch 依聊天室決定 ——
    # 家人群組裡講「便當 80」不能被記進誰的帳。
    if not has_prefix and _QUICK_ENTRY_RE.match(cleaned):
        return ("quick_entry", cleaned)

    return None  # 不認得就靜默不回應，避免騷擾家人聊天


_PERSONAL_KINDS = {"reminder_add", "reminder_list", "reminder_cancel",
                   "todo", "todo_list", "preview", "whoami",
                   # 庫存與財務都是個人資料，不該在家人群組裡被查
                   "pantry_list", "pantry_expiring", "cook_what",
                   "pantry_add", "pantry_consume", "shopping_list",
                   "shopping_add", "shopping_bought",
                   "fin_spending", "fin_recent", "fin_card",
                   "fin_networth", "fin_manual", "fin_latest_day",
                   # 買了什麼菜是個人消費資料
                   "einvoice_items"}

# Admin-only kinds（要 1 對 1 + LINE userId == ADMIN_LINE_USER_ID）
_ADMIN_KINDS = {"finance_overview", "finance_overview_detail", "bank_statement"}


def _is_personal_chat(ctx):
    return bool(ctx) and ctx.get("source_type") == "user"


def _is_admin(ctx):
    """admin = 在 1 對 1 chat + user_id 對到 ADMIN_LINE_USER_ID。
    沒設 ADMIN_LINE_USER_ID 一律 deny（不要因 misconfig 變全開）。"""
    import os
    if not _is_personal_chat(ctx):
        return False
    admin_id = os.environ.get("ADMIN_LINE_USER_ID", "")
    if not admin_id:
        return False
    return ctx.get("user_id") == admin_id


_EINVOICE_SETUP_MSG = (
    "還沒接上財政部電子發票。\n\n"
    "信用卡的通知信只有「商店名 + 金額」,買了什麼銀行收不到,\n"
    "所以品項只能從財政部的手機條碼載具撈。\n\n"
    "要開通的話:\n"
    "1. 到 https://einvoice.nat.gov.tw/APCONSUMER/BTC605W/ 申請 AppID\n"
    "2. 把 AppID、手機條碼、手機條碼驗證碼設成環境變數\n"
    "   EINVOICE_APP_ID / EINVOICE_CARD_NO / EINVOICE_CARD_ENCRYPT\n\n"
    "⚠️ 只有結帳時出示手機條碼的發票才查得到。"
)


def _today():
    """抽出來讓測試可以固定日期。"""
    return _date.today()


def _handle_einvoice_items():
    """本月發票的品項明細。沒設定就講怎麼設定 —— 這功能的門檻是
    使用者要自己去申請 AppID,講不清楚等於沒做。"""
    import einvoice

    if not einvoice.is_configured():
        return _EINVOICE_SETUP_MSG

    today = _today()
    try:
        invoices = einvoice.fetch_month(today.year, today.month)
    except einvoice.EInvoiceError as e:
        # 這個訊息已經是人話（explain_code 翻過），直接給使用者
        return f"查發票失敗:{e}"
    except Exception as e:
        print(f"發票查詢失敗:{e}")
        return "查發票失敗,稍後再試。"

    return einvoice.format_purchases(invoices)


def _is_postback_owner(user_id):
    """postback 沒有 ctx，只拿得到按的人是誰，所以直接比對 ADMIN_LINE_USER_ID。

    沒設就一律放行 —— 這跟 _is_admin 的 deny-by-default 相反是刻意的：
    那邊擋的是 Gmail 財務 PII（外洩代價高），這邊只是把自家冰箱裡的
    菜標成用完，misconfig 時整個功能死掉的代價比誤按高。
    """
    import os
    admin_id = os.environ.get("ADMIN_LINE_USER_ID", "")
    return (not admin_id) or user_id == admin_id


# 子命令關鍵字。第一個詞落在這裡但整串沒被前面的分支接走，
# 就是打錯了 —— 不要把它記成一件待辦。
_TODO_SUBCOMMANDS = {
    "加", "新增", "add", "完成", "做完", "done",
    "刪", "刪除", "del", "remove", "清空", "全清", "clear",
}


TODO_USAGE = (
    "用法：" + chr(10)
    + "　待辦 P0 下週一交社宅資料　新增（可帶日期與 P0-P3）" + chr(10)
    + "　/待辦　　　　只列 P0" + chr(10)
    + "　/待辦 全部　　完整清單" + chr(10)
    + "　/待辦 完成 3　完成（自動移除）" + chr(10)
    + "　/待辦 刪 3　　刪除"
)


def _handle_todo_subcmd(user_id, body, by=None):
    """處理 /待辦 加|完成|刪|清完成 子命令；用 regex 支援「加X」黏在一起。"""
    import personal
    body = body.strip()

    # 加 / 新增（中間可有可無空白）
    m = re.match(r"^(?:加|新增|add)\s*(.+)$", body, re.IGNORECASE)
    if m:
        item = m.group(1).strip()
        if not item:
            return TODO_USAGE
        # 走完整解析，跟預填鍵盤同一條路 —— 兩種寫法得到同樣的結果
        return _record_spoken_todo(user_id, item, by=by)

    # 完成：LINE 清單拿掉，Notion 打勾留紀錄（儀表板「已完成」看得到）
    m = re.match(r"^(?:完成|做完|done)\s*(\d+)$", body, re.IGNORECASE)
    if m:
        tid = int(m.group(1))
        if personal.complete_todo(user_id, tid):
            return f"✅ 待辦 [{tid}] 完成（已移到已完成）"
        return f"找不到編號 {tid} 的待辦"

    # 刪
    m = re.match(r"^(?:刪|刪除|del|remove)\s*(\d+)$", body, re.IGNORECASE)
    if m:
        tid = int(m.group(1))
        if personal.delete_todo(user_id, tid):
            return f"🗑️ 待辦 [{tid}] 已刪除"
        return f"找不到編號 {tid} 的待辦"

    # 清空全部
    if body in ("清空", "全清", "clear", "clear all"):
        items = personal.list_todos(user_id)
        for t in items:
            personal.delete_todo(user_id, t["id"])
        return f"🧹 已清空 {len(items)} 筆待辦"

    # 全部待辦（Rich Menu 的「全部待辦」格送這個）
    if body in ("全部", "所有", "all"):
        from flex_builder import todo_list_flex
        return todo_list_flex(personal.list_todos(user_id), limit=None)

    # 打錯的子命令不該變成一件待辦。「待辦 完成 abc」是手滑，
    # 不是一件叫「完成 abc」的事。比對第一個詞而不是用 regex 詞界：
    # 詞界符號在中文旁邊的行為跟直覺相反（中文字元也算文字字元）。
    words = body.split()
    if words and words[0].lower() in _TODO_SUBCOMMANDS:
        return TODO_USAGE

    # 其餘一律當成新待辦的內容 —— Rich Menu 的「加 P0」會預填
    # 「待辦 P0 」，使用者補完內容送出後就走到這裡。
    if not body:
        return TODO_USAGE
    return _record_spoken_todo(user_id, body, by=by)


def _handle_preview(user_id):
    """/預覽：背景跑天氣 + 盤前 (force) 並 push 給該 user，立即 reply 確認訊息。
    避免在 reply 路徑內阻塞 30 秒以上把 replyToken 用爆。"""
    import threading
    from tz_utils import today_tpe

    def _bg():
        from line_sender import push_to_user_sync
        try:
            today = today_tpe().strftime("%Y-%m-%d")
            try:
                from weather import get_weather_report
                weather_msg, _ = get_weather_report()
                push_to_user_sync(
                    user_id,
                    f"<b>🧪 預覽 - 每日情報</b>  {today}\n\n"
                    f"<b>🌤️ 天氣報告</b>\n\n{weather_msg}",
                )
            except Exception as e:
                push_to_user_sync(user_id, f"⚠️ 預覽天氣失敗：{e}")

            try:
                from premarket import build_premarket_report
                pre = build_premarket_report(force=True)  # force=週末也產
                if pre:
                    push_to_user_sync(user_id, pre)
                else:
                    push_to_user_sync(user_id, "（盤前報告無內容）")
            except Exception as e:
                push_to_user_sync(user_id, f"⚠️ 預覽盤前失敗：{e}")
        except Exception as e:
            print(f"預覽背景執行失敗：{e}")

    threading.Thread(target=_bg, daemon=True).start()
    return ("⏳ 預覽生成中，1-2 分鐘內 push 給你（不會發到群組）。\n"
            "ℹ️ 即使週末也會強跑盤前段。")


_BUY_USAGE = (
    "要加什麼食材?這樣打:\n"
    "買了 高麗菜1顆 番茄5顆 雞胸肉2片\n\n"
    "沒寫數量就當 1。分類、到期日、營養會自動帶入。"
)

_CONSUME_USAGE = "要用掉哪一樣?這樣打:\n用掉 高麗菜"

# LINE 的 quick reply 一定要掛在一則訊息上,沒辦法只送按鈕不送字。
# 2026-08-19 依使用者要求砍到剩一行,畫面上幾乎只剩那排按鈕。
# 完整用法說明留在 _BUY_USAGE(Notion 掛掉、沒常買清單時才會跳)。
_BUY_QUICK_HINT = "要加什麼?"


def _buy_quick_reply():
    """「買了」不帶參數 → 常買清單按鈕。Notion 掛掉就退回原本的用法說明。

    在庫 + 用完都撈：只看在庫的話,常買但剛好吃完的會從清單上消失,
    而那正是最該出現在「要買什麼」按鈕列上的東西。
    """
    import kitchen
    import notion_db
    from flex_builder import quick_reply_text

    if not notion_db.is_configured():
        return _BUY_USAGE

    try:
        rows = list(notion_db.pantry_load()) + list(notion_db.pantry_load("用完"))
    except Exception as e:
        print(f"常買清單載入失敗:{e}")
        return _BUY_USAGE

    names = kitchen.frequent_items(rows)
    if not names:
        return _BUY_USAGE
    return quick_reply_text(_BUY_QUICK_HINT, [(n, f"買了 {n}") for n in names])


def _handle_kitchen(kind, arg):
    """煮飯模板的六個指令。Notion 掛掉時回可讀的訊息，不丟例外。"""
    import kitchen
    import notion_db

    if kind == "pantry_add":
        if not arg:
            return _buy_quick_reply()
        items, unknown = kitchen.parse_purchase(arg)
        today = _date.today()
        added = []
        for it in items:
            desc = kitchen.describe_item(it["name"], it["qty"], it["unit"])
            desc["bought"] = today
            desc["expiry"] = kitchen.estimate_expiry(
                today, desc["category"], desc["storage"])
            if notion_db.pantry_add(desc):
                added.append(desc)
        if items and not added:
            return "寫入 Notion 失敗,請稍後再試。"
        return kitchen.format_added(added, unknown)

    if kind == "pantry_consume":
        if not arg:
            return _CONSUME_USAGE
        rows = notion_db.pantry_load()
        hits = [r for r in rows if arg in r["name"]]
        if not hits:
            return f"庫存裡找不到「{arg}」。"
        if len(hits) > 1:
            names = "、".join(r["name"] for r in hits)
            return f"有多樣符合:{names}\n請打完整一點。"
        item = hits[0]
        notion_db.pantry_set_status(item["page_id"], "用完")
        # 用完就自動排進採購清單 —— 不然「用掉」跟「要再買」之間會斷掉
        notion_db.shopping_add(item["name"], category=item.get("category"),
                               source="低庫存自動")
        return f"✅ 已把「{item['name']}」標成用完,並加進採購清單。"

    if kind == "pantry_list":
        return kitchen.format_pantry(notion_db.pantry_load())

    if kind == "pantry_expiring":
        # 附「已用掉」按鈕的卡片版。這組按鈕原本掛在每日推播的食材提醒上,
        # 2026-08-16 那張卡拿掉了,搬來這裡 —— 要看時自己問,看到就能直接處理。
        pantry = notion_db.pantry_load()
        items, more = kitchen.expiring_actions(pantry)
        if items:
            from flex_builder import kitchen_reminder_bubble
            from tz_utils import today_tpe
            return kitchen_reminder_bubble(
                items, subtitle=today_tpe().strftime("%Y-%m-%d"), more_count=more)
        # 撈不到 page_id(或根本沒有快過期的)就退回純文字,提醒不會消失
        return kitchen.format_expiring(pantry)

    if kind == "cook_what":
        pantry = notion_db.pantry_load()
        recipes = notion_db.recipes_load(pantry)
        if not recipes:
            return ("食譜庫是空的,還沒辦法推薦。\n"
                    "先到 Notion 的「煮飯模板 → 食譜」加幾道常煮的菜。")
        return kitchen.format_recommendations(kitchen.recommend(pantry, recipes))

    if kind == "shopping_add":
        if not arg:
            return "要買什麼?這樣打:\n要買 醬油"
        added = []
        for it, _unknown in [kitchen.parse_purchase(arg)]:
            for x in it:
                if notion_db.shopping_add(x["name"],
                                          category=kitchen.guess_category(x["name"])):
                    added.append(x["name"])
        if not added:
            return "沒有解析到品項。試試「要買 醬油」。"
        return "🛒 已加進採購清單:" + "、".join(added)

    if kind == "shopping_bought":
        rows = notion_db.shopping_load()
        hits = [r for r in rows if arg and arg in r["name"]]
        if not hits:
            return f"採購清單裡找不到「{arg}」。"
        notion_db.shopping_mark_bought(hits[0]["page_id"])
        return f"✅ 已把「{hits[0]['name']}」標成買好了。"

    if kind == "shopping_list":
        return kitchen.format_shopping(notion_db.shopping_load())

    return None


_MANUAL_USAGE = (
    "要記什麼?這樣打:\n"
    "記一筆 午餐 120 個人\n"
    "記一筆 晚餐 600 共同　← 自動除以 2,記你那半\n"
    "記一筆 薪水 50000\n\n"
    "金額一定要有。含「薪水、獎金、退款」等字會自動記成收入。"
)

_MANUAL_QUICK_HINT = (
    "要記什麼?點下面常記的,或直接打:\n"
    "記一筆 午餐 120 個人\n\n"
    "點完品項與金額還會問是個人還是共同。\n"
    "含「薪水、獎金、退款」等字會記成收入。"
)


# ── 記帳按鈕用的交易快取 ─────────────────────────────────
# 「記一筆」每一段都要算常記品項 / 金額，原本每按一下就從 Notion 撈
# 200 筆（兩次分頁查詢，1～3 秒）。按鈕只需要「大概的習慣」，十分鐘前
# 的資料完全夠用；自己剛記的那筆則直接塞進快取，不必等過期。
_TXN_CACHE = {"at": 0.0, "rows": None}
_TXN_CACHE_TTL = 600


def _cached_txns():
    """回快取的交易明細；過期或沒有才去 Notion 撈。撈失敗丟例外給呼叫端。"""
    import time

    import notion_db

    now = time.monotonic()
    rows = _TXN_CACHE["rows"]
    if rows is None or now - _TXN_CACHE["at"] > _TXN_CACHE_TTL:
        rows = notion_db.transactions_load()
        _TXN_CACHE["rows"] = rows
        _TXN_CACHE["at"] = now
    return rows


def _remember_txn(txn):
    """剛寫進 Notion 的那筆放到快取最前面（資料是新到舊）。

    不放的話，剛記的組合要等快取過期才會出現在按鈕上 ——
    使用者連記兩天咖啡，第二天的按鈕卻還沒有它。
    """
    if _TXN_CACHE["rows"] is not None:
        _TXN_CACHE["rows"] = [txn] + list(_TXN_CACHE["rows"])


def warm_caches():
    """開機後背景先撈一次，第一個按「記一筆」的人不用等。失敗就算了。"""
    try:
        _cached_txns()
    except Exception as e:
        print(f"記帳快取預熱失敗（非致命）：{e}")
    try:
        import couple_ledger
        couple_ledger.warm_cache()
    except Exception as e:
        print(f"共同帳本快取預熱失敗（非致命）：{e}")
    try:
        # 順便載入共同待辦，第一個打「待辦」的人不用等
        import os
        import personal
        gid = os.environ.get("COUPLE_GROUP_ID", "").strip()
        if gid:
            personal.list_todos(gid)
    except Exception as e:
        print(f"共同待辦預載失敗（非致命）：{e}")


def _combo_label(shop, total, split):
    """一鍵按鈕的字。個人不寫（多數是個人，寫了只是佔字數）。"""
    tail = " 共同" if split == "共同" else ""
    return f"{shop} {total:,}{tail}" if isinstance(total, int) else f"{shop} {total}{tail}"


def _liff_option():
    """有設 LIFF_ID 才給「表單」按鈕。沒設時按鈕不存在，而不是點了壞掉。"""
    import liff_api
    url = liff_api.liff_url()
    return [("📝 表單", url)] if url else []


def _manual_item_quick_reply():
    """「記一筆」不帶參數 → 一鍵組合 + 常記品項按鈕。Notion 掛掉就退回用法說明。

    排列：表單 → 一鍵組合（按了直接記好）→ 品項（再選金額）。
    組合放前面是因為它最省事；品項放後面當「這次不一樣」的出口。
    """
    import finance_report
    import notion_db
    from flex_builder import QUICK_REPLY_MAX, quick_reply_text

    if not notion_db.is_configured():
        return _MANUAL_USAGE

    try:
        txns = _cached_txns()
    except Exception as e:
        print(f"常記品項載入失敗:{e}")
        return _MANUAL_USAGE

    options = _liff_option()
    for shop, total, split in finance_report.frequent_combos(txns):
        options.append((_combo_label(shop, total, split),
                        f"記一筆 {shop} {total} {split}"))
    room = QUICK_REPLY_MAX - len(options)
    names = finance_report.frequent_expense_items(txns, limit=max(room, 0))
    options += [(n, f"記一筆 {n}") for n in names]

    if not options:
        return _MANUAL_USAGE
    return quick_reply_text(_MANUAL_QUICK_HINT, options)


def _manual_amount_quick_reply(item):
    """「記一筆 午餐」→ 常用金額按鈕。

    沒有可用金額(使用者自己打的品項且無歷史)就只回文字提示 ——
    空的 quickReply 物件會被 LINE 當格式錯誤,整則訊息退回。
    """
    import finance_report
    import notion_db
    from flex_builder import quick_reply_text

    # 範例帶上「個人」：少了分攤類型會再跳一段，那就不叫「直接打」了
    hint = f"{item} 多少錢?點下面的,或直接打:\n記一筆 {item} 95 個人"

    if not notion_db.is_configured():
        return hint

    try:
        txns = _cached_txns()
    except Exception as e:
        print(f"常用金額載入失敗:{e}")
        return hint

    amounts = finance_report.frequent_amounts(txns, item)
    if not amounts:
        return hint
    return quick_reply_text(hint,
                            [(str(a), f"記一筆 {item} {a}") for a in amounts])


def _quick_entry_arg(text):
    """私訊直接打的「午餐 120」→ 交給 fin_manual 的參數。

    沒寫分攤就當個人：跟人分的錢現在記在情侶群組，私訊這邊幾乎都是
    自己的。再跳一段「個人 / 共同」就失去「打完就好」的意義。
    「單人」是使用者習慣的講法，跟「個人」同義。
    """
    cleaned = (text or "").strip()
    if cleaned.endswith("單人"):
        return cleaned[:-2].strip() + " 個人"
    if cleaned.endswith(("個人", "共同")):
        return cleaned
    return cleaned + " 個人"


def _manual_split_quick_reply(item, total):
    """「記一筆 晚餐 600」→ 個人 / 共同按鈕。

    兩顆靜態按鈕，不碰 Notion —— 前兩段沒有 Notion 會退回文字提示，
    但走到這一段的人已經把品項與金額都打完了，不該卡在最後一步。

    順序固定「個人」在前:多數記錄是個人消費，常用的放左邊少移動一次拇指。
    """
    from flex_builder import quick_reply_text

    return quick_reply_text(
        f"{item} NT${total:,} —— 這筆是自己的還是一起分的?",
        [("個人", f"記一筆 {item} {total} 個人"),
         ("共同", f"記一筆 {item} {total} 共同")])


def _handle_finance(kind, arg):
    """財務分頁的五個功能。Notion 掛掉時回可讀訊息，不丟例外。"""
    import finance_report
    import notion_db

    if kind == "fin_manual":
        if not arg:
            return _manual_item_quick_reply()
        txn = finance_report.parse_manual(arg)
        if not txn:
            # 有品項沒金額 —— 這是兩段式的第二段，不是錯誤
            return _manual_amount_quick_reply(arg.strip())
        if txn["split_type"] is None:
            # 有金額沒分攤類型 —— 第三段。收入不會走到這裡（parse_manual
            # 直接給「個人」），薪水不用跟人分。
            return _manual_split_quick_reply(txn["shop"], txn["total"])
        import sources
        txn["channel"] = sources.LINE_DM
        if not notion_db.transaction_add(txn):
            return "寫入 Notion 失敗,請稍後再試。"
        _remember_txn(txn)
        sign = "+" if txn["direction"] == "收入" else "-"
        if txn["split_type"] == "共同":
            # 兩個數字都要看得到:整桌多少、我付多少
            return (f"✅ 已記錄:{txn['shop']}　共同 NT${txn['total']:,}\n"
                    f"　你分攤 {sign}NT${txn['amount']:,}（{txn['category']}）")
        return (f"✅ 已記錄:{txn['shop']}　{sign}NT${txn['amount']:,}"
                f"（{txn['category']}）")

    if kind == "fin_spending":
        from tz_utils import today_tpe
        month = today_tpe().strftime("%Y-%m")
        # 用月份查而不是「最近 200 筆」：後者只在「200 大於那個月的
        # 筆數」時碰巧正確，而三餐補記上線後那個前提會失效。
        return finance_report.format_monthly_spending(
            notion_db.transactions_load_month(month), month)

    if kind == "fin_recent":
        return finance_report.recent_reply(notion_db.transactions_load())

    if kind == "fin_latest_day":
        from tz_utils import today_tpe
        text = finance_report.format_latest_day_spending(
            notion_db.transactions_load(), today_tpe())
        return text or "還沒有任何消費紀錄。"

    if kind == "fin_card":
        return finance_report.format_card_bills(notion_db.card_statements_load())

    if kind == "fin_networth":
        return finance_report.format_net_worth(notion_db.networth_load())

    return None


# 換行字元。直接寫字面量在這個專案的編輯流程裡踩過雷，
# daily_report.py 也是同一個寫法。
_NL = chr(10)

_TODO_DUE_CHOICES = (
    ("今天", "today"),
    ("明天", "tomorrow"),
    ("週五", "friday"),
    ("下週一", "next_monday"),
    ("不設", "none"),
)


def _format_due(start, end):
    """(date, date|None) → '9/08（一）' 或 '9/01（二） → 9/10（四）'。"""
    names = "一二三四五六日"

    def _one(d):
        return f"{d.month}/{d.day:02d}（{names[d.weekday()]}）"

    return _one(start) + (f" → {_one(end)}" if end else "")


def _record_spoken_todo(user_id, text, by=None):
    """待命中收到的自由文字 → 記成待辦。回覆給 reply_message。

    **內容先寫進 Notion，才問缺的欄位。** 順序是刻意的：使用者中途跑掉、
    或 LINE 連線斷了，至少那件事已經記住了。先問再存的話，中斷等於
    整件事沒記到 —— 那正是待辦最不能發生的事。
    """
    import personal
    import todo_parse
    from tz_utils import today_tpe

    parsed = todo_parse.parse(text, today_tpe())
    content = parsed["text"]
    if not content:
        return "沒聽到內容，取消新增。"

    tid = personal.add_todo(
        user_id, content,
        start=parsed["start"], end=parsed["end"], priority=parsed["priority"],
        by=by,
    )

    lines = [f"✅ 已加到待辦清單：{content}"]
    tail = f"📅 {_format_due(parsed['start'], parsed['end'])}" if parsed["start"] else ""
    if parsed["priority"]:
        tail += ("　" if tail else "") + parsed["priority"]
    if tail:
        lines.append(tail)
    # 沒講日期就不設，不再跳按鈕逼人選（使用者 2026-11-22 指定）：
    # 要日期會自己打在句子裡，「待辦 回淡水拿小太陽 下禮拜五」
    return _NL.join(lines)


def _due_from_key(key, today):
    """防呆按鈕的 key → date。'none' 與認不出來的 key 都回 None。

    複用 todo_parse 的星期演算法，不要在這裡重寫一次 —— 那支已經有
    跨月跨年的測試守著。
    """
    from datetime import timedelta

    import todo_parse

    if key == "today":
        return today
    if key == "tomorrow":
        return today + timedelta(days=1)
    if key == "friday":
        # 下一個週五，今天是週五就取今天。**不能用「本週」**：
        # 週六按下去會得到昨天，一按就逾期。
        return todo_parse._weekday_date(today, None, 4)
    if key == "next_monday":
        return todo_parse._weekday_date(today, "下", 0)
    return None


# 「解除待命，但那個指令照常跑」的哨兵。用一個獨一無二的物件而不是
# None / False：那兩個都是合法的回覆值。
_PENDING_CANCELLED = object()


def _intercept_pending_todo(text, ctx, parsed):
    """待命中的訊息處理。

    回傳語意有三種：
      None                → 不在待命，照常處理
      _PENDING_CANCELLED  → 解除待命，但那個指令要照常執行
      其他                → 已記成待辦，這一輪結束
    """
    import personal

    user_id = (ctx or {}).get("user_id")
    if not user_id or not _is_personal_chat(ctx):
        return None
    if not personal.is_pending_todo(user_id):
        return None

    personal.clear_pending_todo(user_id)

    if parsed:
        return _PENDING_CANCELLED
    if not (text or "").strip():
        return "沒聽到內容，取消新增。"
    return _record_spoken_todo(user_id, text)


def handle(text, ctx=None):
    """parse + dispatch；回字串 / dict / list（給 reply_message 直接送）或 None。
    ctx={'source_type': 'user'/'group'/'room', 'user_id': ..., 'group_id': ...}
    個人指令只在 source_type=='user' 才執行。

    待命攔截排在最前面：使用者按了 ➕ 之後講的話，只要不是已知指令
    就記成待辦。已知指令則解除待命、回一句「已取消」，然後照常執行 ——
    Rich Menu 的按鈕送的是**文字訊息**且不一定有斜線（`記一筆` 就沒有），
    所以「以 / 開頭才解除」行不通。

    攔截必須排在所有指令分派之前（否則使用者講的「待辦」「快過期」
    會先被指令吃掉），但在 parse 之後（否則已知指令會被記成待辦）。
    """
    # 情侶記帳群組有自己的一套（預設共同、記進共同帳本），排最前面。
    # 它沒接走的（查股票、說明）照常往下走。
    import couple_ledger
    # 私訊「整理共同」：一筆一筆把還沒分的刷卡紀錄點成共同 / 個人（只限本人）
    if (text or "").strip().lstrip("/") in couple_ledger._REVIEW_KEYWORDS and _is_admin(ctx):
        try:
            couple_ledger._pending_review(refresh=True)
            return couple_ledger.review_start()
        except Exception as e:
            print(f"整理共同失敗：{e}")
            return "交易明細暫時連不上，等一下再試。"
    # 私訊「整理定位」：OwnTracks 今天到現在的定位馬上寫進每日紀錄（只限本人）
    import owntracks
    if (text or "").strip().lstrip("/") in owntracks.REFRESH_KEYWORDS and _is_admin(ctx):
        return owntracks.refresh_today_reply()
    # 私訊「明天行程」：生活選單那格（只限本人）
    import couple_calendar
    if (text or "").strip().lstrip("/") in couple_calendar.TOMORROW_KEYWORDS and _is_admin(ctx):
        return couple_calendar.tomorrow_reply()
    # 私訊「山屋」：最新一次山屋空位摘要（只限本人）
    import hut_monitor
    if (text or "").strip().lstrip("/") in hut_monitor.KEYWORDS and _is_admin(ctx):
        return hut_monitor.line_reply()
    reply = couple_ledger.setup_reply(text, ctx)
    if reply is None and couple_ledger.is_couple_chat(ctx):
        # 「提醒 明天 18:00 X」排在記帳前面：「18:00」會被當成一筆金額
        reply = _couple_reminder(text, ctx)
    if reply is None and couple_ledger.is_couple_chat(ctx):
        reply = couple_ledger.handle(text, ctx)
    if reply is None:
        # 私訊也能看共同帳本最近幾筆 / 編輯紀錄 / 成員（限記帳群組成員）
        reply = couple_ledger.handle_dm(text, ctx)
    if reply is not None:
        return reply

    # 私訊打「已完成」：劃掉自己今天到期那件
    if _is_personal_chat(ctx) and (ctx or {}).get("user_id"):
        import todo_done
        arg = todo_done.match(text)
        if arg is not None:
            try:
                done = todo_done.reply(ctx["user_id"], arg)
            except Exception as e:
                print(f"已完成處理失敗：{e}")
                done = "待辦暫時連不上，等一下再試。"
            if done is not None:
                return done

    parsed = parse(text)
    intercepted = _intercept_pending_todo(text, ctx, parsed)

    if intercepted is not None and intercepted is not _PENDING_CANCELLED:
        return intercepted

    result = _dispatch(text, ctx, parsed)

    if intercepted is _PENDING_CANCELLED:
        note = "已取消新增待辦。"
        if result is None:
            return note
        return [note] + (result if isinstance(result, list) else [result])
    return result


_REMINDER_KINDS = {"reminder_add", "reminder_list", "reminder_cancel"}


def _couple_reminder(text, ctx):
    """記帳群組裡的提醒：時間到推回群組（清單主人是群組，跟群組待辦一樣）。

    只接得出時間的「提醒 明天 18:00 X」、「提醒」清單和「取消提醒 N」。
    聊天講「提醒小螢明天要繳費」解析不出時間就當沒聽到 —— 群組裡每次都
    回一串用法太吵。"""
    parsed = parse(text)
    if not parsed or parsed[0] not in _REMINDER_KINDS:
        return None
    kind, arg = parsed
    if kind == "reminder_add" and not _personal().parse_reminder_input(arg):
        return None
    group_ctx = dict(ctx, user_id=ctx["group_id"])
    return _reminder_reply(kind, arg, group_ctx)


def _personal():
    import personal
    return personal


def _reminder_reply(kind, arg, ctx):
    """提醒三個指令。ctx["user_id"] 是提醒的主人（私訊是本人、記帳群組是群組 ID），
    時間到就推給它。"""
    personal = _personal()
    if kind == "reminder_list":
        from flex_builder import reminder_list_flex
        return reminder_list_flex(personal.list_reminders(ctx["user_id"]))

    if kind == "reminder_cancel":
        if personal.cancel_reminder(ctx["user_id"], arg):
            return f"🗑️ 提醒 [{arg}] 已取消"
        return f"找不到編號 {arg} 的提醒"

    from line_sender import push_to_user_sync
    parsed_time = personal.parse_reminder_input(arg)
    if not parsed_time:
        return ("無法解析時間，可用格式：\n"
                "  /提醒 30 分鐘後 喝水\n"
                "  /提醒 2 小時後 開會\n"
                "  /提醒 明天 9:30 會議\n"
                "  /提醒 今天 18:00 倒垃圾")
    fire_at, content = parsed_time
    rid = personal.add_reminder(ctx["user_id"], content, fire_at, push_to_user_sync)
    if rid is None:
        return "⚠️ 排程系統未就緒，請稍後再試"
    return (f"✅ 已設定提醒 [{rid}]\n"
            f"⏰ {fire_at.strftime('%Y-%m-%d %H:%M')}\n"
            f"📝 {content}")


def _dispatch(text, ctx, parsed):
    """指令分派本體（原本的 handle）。parsed 由呼叫端傳入 ——
    待命攔截需要先看過 parse 結果才能決定要不要解除待命。"""
    if not parsed:
        return None

    kind, arg = parsed

    # 不帶前綴的「午餐 120」只在私訊算記帳；其他聊天室一律當沒聽到，
    # 不回「請私訊」—— 那會讓家人群組每講一句價錢就被 bot 插嘴。
    if kind == "quick_entry":
        if not _is_personal_chat(ctx):
            return None
        return _handle_finance("fin_manual", _quick_entry_arg(arg))

    # 權限檢查
    if kind in _ADMIN_KINDS and not _is_admin(ctx):
        return ADMIN_ONLY_MSG
    if kind in _PERSONAL_KINDS and not _is_personal_chat(ctx):
        return PERSONAL_ONLY_MSG

    try:
        if kind == "help":
            return HELP_TEXT

        if kind == "private_shortcut":
            return "🔒 這是仁和自己用的功能（共同帳本要在記帳群組裡的人才看得到）。"

        if kind == "cost":
            from usage_tracker import get_stats
            return _format_cost_stats(get_stats())

        if kind == "line_quota":
            import line_quota
            return line_quota.format_stats()

        if kind == "einvoice_items":
            return _handle_einvoice_items()

        if kind == "market":
            import markets
            return markets.build_market_summary()

        if kind == "premarket":
            import premarket
            # force=True：排程週末會 skip，但使用者主動按就是想看，
            # 回一句「週末沒有」對按鈕來說是最沒用的回答。
            # AI 那段有當日快取，早上推播跑過就不會重複付費。
            return (premarket.build_premarket_report(force=True)
                    or "盤前資料暫時取不到，等一下再試。")

        if kind in ("pantry_list", "pantry_expiring", "cook_what",
                    "pantry_add", "pantry_consume", "shopping_list",
                    "shopping_add", "shopping_bought"):
            return _handle_kitchen(kind, arg)

        if kind in ("fin_spending", "fin_recent", "fin_card",
                    "fin_networth", "fin_manual", "fin_latest_day"):
            return _handle_finance(kind, arg)

        if kind == "portfolio":
            from gmail_reader import get_portfolio_from_gmail
            from portfolio import build_portfolio_flex, build_portfolio_summary
            portfolio = get_portfolio_from_gmail()
            flex = build_portfolio_flex(portfolio)
            if flex:
                return flex
            # fallback 文字版（理論上空持倉才會走到這）
            return build_portfolio_summary(portfolio) or "目前無持倉資料"

        if kind == "stock":
            from stock_news import get_stock_report
            from flex_builder import stock_report_carousel
            text = get_stock_report(arg)
            carousel = stock_report_carousel(text)
            return carousel or text  # 解析失敗 fallback 純文字

        if kind == "compare":
            if not arg:
                return COMPARE_USAGE
            from compare import compare_returns
            return compare_returns(*arg)

        if kind == "free_query":
            from free_query import answer
            return answer(arg)

        if kind in _REMINDER_KINDS:
            return _reminder_reply(kind, arg, ctx)

        if kind == "todo_list":
            import personal
            from flex_builder import todo_list_flex
            # 只列 P0（使用者 2026-09-07 指定）。其餘走「全部待辦」，
            # 清單卡片底部也放了那顆按鈕。
            return todo_list_flex(personal.todos_important(ctx["user_id"]),
                                  only_important=True)

        if kind == "todo":
            return _handle_todo_subcmd(ctx["user_id"], arg)

        if kind == "preview":
            return _handle_preview(ctx["user_id"])

        if kind == "finance_overview":
            import finance_query
            return finance_query.format_overview(detailed=False)

        if kind == "finance_overview_detail":
            import finance_query
            return finance_query.format_overview(detailed=True)

        if kind == "bank_statement":
            import bank_statement
            return bank_statement.probe()

        if kind == "whoami":
            uid = ctx.get("user_id") or "(unknown)"
            return (
                "🆔 你的 LINE userId：\n\n"
                f"{uid}\n\n"
                "把這串複製貼到 Infisical / Railway 的 ADMIN_LINE_USER_ID 環境變數，"
                "之後 /財務 等管理員指令就會認得你。\n"
                "（其他人即使知道這串也用不出去，是 LINE 平台內部識別碼。）"
            )

    except Exception as e:
        print(f"指令處理失敗 ({kind}/{arg})：{e}")
        import traceback; traceback.print_exc()
        try:
            from admin_notify import notify_admin
            notify_admin(e, {
                "module": "command_router",
                "section": str(kind),
                "extra": f"arg={str(arg)[:80]}",
            })
        except Exception:
            pass
        return f"查詢失敗：{e}"

    return None


# ════════════════════════════════════════
# Postback handler（按 Flex 按鈕觸發的 webhook 事件）
# ════════════════════════════════════════

def handle_postback(data, user_id, ctx=None):
    """處理 Flex 卡片按鈕的 postback。
    data: 'action=todo_complete&id=5' urlencoded
    user_id: 來自 event.source.userId（信任 LINE 平台，不從 data 取）
    回 str | dict | list，給 reply_message 直接送。"""
    from urllib.parse import parse_qs

    if not data or not user_id:
        return None

    parsed = parse_qs(data)
    action = (parsed.get("action") or [""])[0]
    if not action:
        return None

    def _int_param(key, default=0):
        try:
            return int((parsed.get(key) or [str(default)])[0])
        except (ValueError, TypeError):
            return default

    # 記帳群組的待辦是兩人共用一份，清單主人是群組不是按的人
    # （見 couple_ledger._todo）。只換待辦類 —— 食材按鈕仍要認本人。
    import couple_ledger
    if action.startswith("todo_") and couple_ledger.is_couple_chat(ctx):
        if action == "todo_add_start":
            return "群組裡直接打「待辦 內容」就好，例如：待辦 買衛生紙"
        user_id = ctx["group_id"]
    # 群組提醒也是一樣：清單卡片上的「取消」「延後」要對群組那份
    if action.startswith("reminder_") and couple_ledger.is_couple_chat(ctx):
        user_id = ctx["group_id"]

    if action == "split_mark":
        if not _is_postback_owner(user_id):
            return "這是本人的帳，這顆按鈕對你沒有作用。"
        pid = (parsed.get("pid") or [""])[0]
        choice = (parsed.get("s") or [""])[0]
        try:
            return couple_ledger.review_postback(pid, choice)
        except Exception as e:
            print(f"整理共同按鈕失敗：{e}")
            return "寫入失敗，等一下再打「整理共同」。"

    try:
        if action == "todo_add_start":
            import personal
            personal.start_pending_todo(user_id)
            return ("請說。" + _NL + _NL
                    + "可以一句話講完，例如：" + _NL
                    + "　P0 下週一交社宅資料" + _NL + _NL
                    + "（10 分鐘內沒說就自動取消）")

        if action == "todo_set_due":
            tid = _int_param("id")
            key = (parsed.get("d") or [""])[0]
            import personal
            from tz_utils import today_tpe

            due = _due_from_key(key, today_tpe())
            if due is None:
                # 「不設」不是「設成今天」——沒有截止日的待辦仍然存在，
                # 只是不會進每日信。LINE 打「待辦」照樣看得到。
                if key == "none":
                    return "好，這筆不設截止日。（LINE 打「待辦」還是看得到）"
                return "認不出那個日期選項。"

            if not personal.set_todo_due(user_id, tid, due):
                return f"找不到編號 {tid} 的待辦。"
            return "✅ 已設截止日" + _NL + f"📅 {_format_due(due, None)}"

        if action == "todo_complete":
            tid = _int_param("id")
            import personal
            from flex_builder import todo_list_flex
            ok = personal.complete_todo(user_id, tid)
            new_list = todo_list_flex(personal.list_todos(user_id))
            if ok:
                return [f"✅ 已完成 [{tid}]", new_list]
            return f"找不到編號 {tid} 的待辦（可能已完成）"

        if action == "reminder_cancel":
            rid = _int_param("id")
            import personal
            from flex_builder import reminder_list_flex
            ok = personal.cancel_reminder(user_id, rid)
            new_list = reminder_list_flex(personal.list_reminders(user_id))
            if ok:
                return [f"🗑️ 已取消提醒 [{rid}]", new_list]
            return f"找不到編號 {rid} 的提醒"

        if action == "pantry_used":
            pid = (parsed.get("pid") or [""])[0]
            name = (parsed.get("n") or [""])[0] or "那樣食材"
            # 每日情報是推到家人群組的，這顆按鈕誰都按得到。庫存在
            # _PERSONAL_KINDS 裡是個人資料，寫入更該只認本人。
            if not _is_postback_owner(user_id):
                return "庫存只有本人能改，這顆按鈕對你沒有作用。"
            if not pid:
                return (f"這張卡片定位不到「{name}」在 Notion 的位置。\n"
                        f"改打「用掉 {name}」就可以。")
            import notion_db
            row = next((r for r in notion_db.pantry_load()
                        if r.get("page_id") == pid), None)
            if row is None:
                # 推播卡片會一直留在聊天室，隔天再按到是常態不是錯誤，
                # 講清楚就好，別再寫一次 Notion 也別重複加採購清單
                return f"「{name}」已經標成用完了，不用再按一次。"
            if not notion_db.pantry_set_status(pid, "用完"):
                return f"「{name}」寫入 Notion 失敗，請稍後再試。"
            # 用完就自動排進採購清單 —— 跟打「用掉」走同一條路
            notion_db.shopping_add(row["name"], category=row.get("category"),
                                   source="低庫存自動")
            return f"✅ 已把「{row['name']}」標成用完，並加進採購清單。"

        if action == "reminder_snooze":
            from datetime import datetime, timedelta
            rid = _int_param("id")
            mins = _int_param("min", 30)
            import personal
            from line_sender import push_to_user_sync
            from flex_builder import reminder_list_flex
            # 找原提醒、取消、用同樣文字 reschedule
            items = personal.list_reminders(user_id)
            target = next((t for t in items if t["id"] == rid), None)
            if not target:
                return f"找不到編號 {rid} 的提醒"
            personal.cancel_reminder(user_id, rid)
            from tz_utils import now_tpe
            # 要帶台北時區：容器是 UTC，naive 的 now() 存進 Notion 會差 8 小時
            new_fire = now_tpe() + timedelta(minutes=mins)
            new_id = personal.add_reminder(
                user_id, target["text"], new_fire, push_to_user_sync,
            )
            if new_id is None:
                return "⚠️ 排程系統未就緒，請稍後再試"
            confirm = (
                f"⏳ 已延後 {mins} 分至 {new_fire.strftime('%H:%M')}\n"
                f"📝 {target['text']}"
            )
            new_list = reminder_list_flex(personal.list_reminders(user_id))
            return [confirm, new_list]

    except Exception as e:
        print(f"Postback 處理失敗 (action={action})：{e}")
        import traceback; traceback.print_exc()
        try:
            from admin_notify import notify_admin
            notify_admin(e, {
                "module": "command_router",
                "section": f"postback/{action}",
                "extra": f"data={data[:80]}",
            })
        except Exception:
            pass
        return f"操作失敗：{e}"

    print(f"未知的 postback action：{action}")
    return None
