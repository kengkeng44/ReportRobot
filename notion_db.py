"""
Notion 持久化基礎設施。

設計：
- lazy DB 建立：第一次需要時才在 NOTION_PARENT_PAGE_ID 底下找 / 建 DB
- 三個 DB：Todos / Reminders / LineQuota
- 所有 Notion 失敗都 fallback：呼叫端檢查回傳值是否 None，自行處理 in-memory
- 寫入失敗時 print warn（但不 raise），避免拖垮主流程

設定：
- NOTION_TOKEN：integration internal token（secret_xxx）
- NOTION_PARENT_PAGE_ID：父頁面 ID（去除 - 的 32 字元 hex 或帶 -）

注意：
- 使用前要在 Notion 該頁面 Share → Connect to → 選你的 integration，
  否則 API 會回 object_not_found / forbidden。
"""

import sources
import calendar
import os
import threading

import holdings
from datetime import datetime


_TOKEN = os.environ.get("NOTION_TOKEN", "")
_PARENT_PAGE = os.environ.get("NOTION_PARENT_PAGE_ID", "")

_client = None
_db_id_cache = {}  # name → db_id
_section_page_cache = {}  # 區塊名 → page_id
_lock = threading.Lock()


# 新模板的 DB 各自收進一個區塊子頁，不跟核心 DB 混在根頁。
# Todos / Reminders / LineQuota 不列在這裡 —— 它們已經在線上跑，搬家會找不到既有資料。
_SECTIONS = {
    "財務中心": {
        "icon": "💰",
        "dbs": ("帳戶", "交易明細", "信用卡帳單", "起始庫存", "持倉", "淨值快照"),
    },
    "煮飯模板": {
        "icon": "🍳",
        "dbs": ("食材庫存", "食譜", "本週菜單", "採購清單"),
    },
    "語言學習": {
        "icon": "📚",
        "dbs": ("語句庫", "金句庫"),
    },
    # 獨立一頁而不放財務中心：之後要整頁分享給女友看，放在財務中心底下
    # 分享出去就連同信用卡明細、淨值一起被看到。
    "共同記帳": {
        "icon": "💑",
        "dbs": ("共同帳本", "共同帳本紀錄", "記帳成員", "共同待辦"),
    },
    # 其他人（不是你、也不是記帳群組）的私人待辦，一人一張表。
    # 獨立一頁、不分享：每張表只有那個人的事，連結外流也看不到別人的。
    "待辦": {
        "icon": "📝",
        "dbs": (),
    },
    # OwnTracks 原始定位點。刻意不放進「生活紀錄」那頁：那頁會給女友看，
    # 原始座標只是中間產物（每晚整理成每日紀錄後 30 天自動封存）。
    "定位": {
        "icon": "📡",
        "dbs": ("定位點",),
    },
    # 山屋空位監控（hut_monitor 每次檢查寫入）。獨立一區，之後拿來分析各山屋釋出規律。
    "山屋": {
        "icon": "⛰️",
        "dbs": ("山屋空位", "山屋變化紀錄"),
    },
}

_DB_SECTION = {db: sec for sec, cfg in _SECTIONS.items() for db in cfg["dbs"]}


def is_configured():
    """Notion 是否可用。沒 token 或 parent page 就回 False。"""
    return bool(_TOKEN and _PARENT_PAGE)


_RATE_RETRIES = 3       # 被限流最多再試幾次
_RATE_WAIT_CAP = 10     # 每次最多等幾秒：LINE 回覆有時效，不能卡太久


def _retry_wait(err, attempt):
    """照 Notion 給的 Retry-After 等；沒給就 1、2、4 秒。"""
    try:
        sec = float((getattr(err, "headers", None) or {}).get("retry-after"))
    except (TypeError, ValueError):
        sec = 2 ** attempt
    return max(0.5, min(sec, _RATE_WAIT_CAP))


def _make_client(**kw):
    """notion_client.Client，但被限流（429）會等一下再送，不直接失敗。

    只重試 429：Notion 保證限流的請求沒被處理，重送不會多寫一筆。
    502/503 那種可能其實寫進去了，重送會重複，所以不碰。
    """
    import time
    from notion_client import Client
    from notion_client.errors import APIResponseError

    class _RetryClient(Client):
        def request(self, *a, **k):
            for attempt in range(_RATE_RETRIES + 1):
                try:
                    return super().request(*a, **k)
                except APIResponseError as e:
                    if getattr(e, "status", None) != 429 or attempt == _RATE_RETRIES:
                        raise
                    time.sleep(_retry_wait(e, attempt))

    return _RetryClient(**kw)


def _get_client():
    global _client
    if not is_configured():
        return None
    if _client is None:
        try:
            _client = _make_client(auth=_TOKEN)
        except Exception as e:
            print(f"[notion] client 建立失敗：{e}")
            return None
    return _client


def _normalize_id(page_id):
    return (page_id or "").replace("-", "")


def _read_select(props, name, default=""):
    """讀 select 屬性的名稱。欄位不存在或沒選值都回 default。

    遷移前建立的資料列不會有新欄位，所以這裡必須容忍缺欄位。
    """
    sel = (props.get(name, {}) or {}).get("select")
    return (sel or {}).get("name") or default


# ─────────────────────────────────────────────────────────
# DB Schema 定義（每個 DB 對應一個用途）
# ─────────────────────────────────────────────────────────

def _select(*names_colors):
    """(名稱, 顏色) tuple 串 → Notion select options。"""
    return {"select": {"options": [{"name": n, "color": c} for n, c in names_colors]}}


# 消費類別沿用國泰帳單自帶分類，不自創（見 spec 4.1）。
#
# 後段四個（線上付款 / 教育∕學費 / 一般購物 / 家具家飾裝潢）是國泰後來
# 實際送出、被 Notion 自動長出來的選項。2026-08-25 健檢才發現程式碼只認
# 前九個 —— Notion 遇到未定義的 select 值不會報錯而是擴充 schema，所以
# 這種偏移完全沒有訊號，只會讓按類別分組的報表安靜地漏桶。
# 顏色刻意對齊線上現況，避免 _ensure_properties 之後又製造新的差異。
_SPEND_CATEGORIES = (
    ("餐飲", "orange"), ("超市∕量販", "green"), ("百貨公司", "pink"),
    ("服飾∕鞋∕精品", "purple"), ("家電∕３Ｃ通訊", "blue"), ("旅遊", "yellow"),
    ("電信服務", "gray"), ("醫療", "red"), ("訂閱服務", "brown"),
    ("線上付款", "purple"), ("教育∕學費", "gray"), ("一般購物", "orange"),
    ("家具家飾裝潢", "brown"),
    ("其他", "default"),
)

SPEND_CATEGORIES = tuple(name for name, _ in _SPEND_CATEGORIES)

# 名稱對齊 hut_info.PLACE（山屋監控的地點顯示名）
_HUT_PLACES = (
    ("嘉明湖／向陽", "blue"), ("天池", "green"), ("檜谷", "brown"), ("排雲", "purple"),
    ("九九", "orange"), ("雪霸", "yellow"), ("奇萊", "red"), ("南湖", "pink"),
)
SPEND_CATEGORY_DEFAULT = "其他"


def normalize_spend_category(raw):
    """把來源給的消費類別收斂到白名單內。認不出來回「其他」並留下訊息。

    擋在寫入端而不是各個 parser 裡：手動記帳與日後新增的資料源都會經過
    transaction_add，一個關卡就全都保護到。代價是國泰若新增類別會先落入
    「其他」—— 這是刻意的，看得見的「其他」變多，好過 schema 無聲膨脹。
    """
    if not raw:
        return SPEND_CATEGORY_DEFAULT
    text = str(raw).strip()
    if text in SPEND_CATEGORIES:
        return text
    # 國泰信件的斜線實測有全形（∕ U+2215）與半形混用，換算後再比一次，
    # 不要讓一個字元差異把「超市/量販」判成未知類別
    alt = text.replace("/", "∕")
    if alt in SPEND_CATEGORIES:
        return alt
    print(f"[notion] 未知消費類別「{text}」→ 歸入「{SPEND_CATEGORY_DEFAULT}」")
    return SPEND_CATEGORY_DEFAULT

_SCHEMAS = {
    "Todos": {
        "Name": {"title": {}},                                  # 待辦內容
        "UserId": {"rich_text": {}},                            # LINE userId
        "Done": {"checkbox": {}},                               # 完成狀態
        "LocalId": {"number": {"format": "number"}},            # 對應 in-memory 編號（給 user 看）
        # 三大分類。既有 DB 會由 _ensure_properties 自動補上這欄。
        "分類": _select(("工作", "blue"), ("生活", "green"), ("我的專案", "purple")),
        # 起訖日。Notion 原生 date property 支援 start+end，頁面上顯示成
        # 「9月1日 → 9月10日」，排序與篩選吃同一個型別。
        # 既有 DB 由 _ensure_properties 自動補上，現有資料一筆都不會動到。
        "期間": {"date": {}},
        "優先度": _select(("P0", "red"), ("P1", "orange"),
                          ("P2", "yellow"), ("P3", "gray")),
        "類型": _select(("🛒 採購", "green"), ("🧹 家務", "brown"), ("💳 繳費", "red"),
                        ("📅 預約", "blue"), ("💼 工作", "purple"), ("🏡 回家", "orange"),
                        ("📋 手續", "yellow"), ("📚 學習", "pink"), ("🛠 專案", "default"),
                        ("💰 理財", "green"), ("👥 找人", "pink"), ("🤖 自動化", "blue"),
                        ("💻 電腦設定", "purple"), ("📌 其他", "gray")),
        "輸入者": {"rich_text": {}},
        "幫誰記": {"rich_text": {}},
        "完成時間": {"date": {}},
        # 這件事是誰的：儀表板切使用者就看這欄（personal.owner_label 決定）
        "歸屬": _select(("仁和", "blue"), ("小螢", "pink"), ("共同", "green")),
        # 專案：LINE 打「#專案名」或在儀表板指定。用文字欄不用選單：
        # 選單要先在 Notion 加選項才能寫，儀表板沒權限改欄位設定
        "專案": {"rich_text": {}},
    },
    "Reminders": {
        "Name": {"title": {}},                                  # 提醒內容
        "UserId": {"rich_text": {}},
        "FireAt": {"date": {}},                                 # 觸發時間（含時區）
        "Status": {                                             # pending / fired / cancelled
            "select": {
                "options": [
                    {"name": "pending", "color": "yellow"},
                    {"name": "fired", "color": "green"},
                    {"name": "cancelled", "color": "gray"},
                ]
            }
        },
        "LocalId": {"number": {"format": "number"}},
    },
    "LineQuota": {
        "Month": {"title": {}},                                 # YYYY-MM
        "Count": {"number": {"format": "number"}},
    },
    # API 用量成本：一行 = 一個月的一個功能。usage_tracker 持久化用。
    # title「項目」是唯一鍵「YYYY-MM｜功能」，另存月份 / 功能方便 Notion 分組。
    "ApiCost": {
        "項目": {"title": {}},                                  # "YYYY-MM｜功能"（唯一鍵）
        "月份": {"rich_text": {}},                              # YYYY-MM
        "功能": _select(
            ("盤前重點", "gray"), ("今日一則", "orange"), ("天氣新聞", "blue"),
            ("近期活動", "green"), ("今日三句", "purple"), ("待辦解析", "yellow"),
            ("個股查詢", "pink"), ("自由問答", "red"), ("帳單整理", "brown"),
            ("其他", "default"),
        ),
        "呼叫次數": {"number": {"format": "number"}},
        "InputTokens": {"number": {"format": "number"}},
        "OutputTokens": {"number": {"format": "number"}},
        "WebSearch次數": {"number": {"format": "number"}},
        "估算成本USD": {"number": {"format": "dollar"}},
        "更新時間": {"date": {}},
    },
    # 已經講過的小知識/笑話/新鮮事。存在 Notion 而不是記憶體：
    # Railway redeploy 會重啟 process，in-memory 的歷史一歸零就又開始重複。
    "今日一則": {
        "內容": {"title": {}},
        "類型": _select(("小知識", "blue"), ("笑話", "orange"), ("新鮮事", "green")),
        "主題": {"rich_text": {}},
        "日期": {"date": {}},
        # 論壇來源文章連結。同一篇 PTT 文章不要被挑第二次 ——
        # 內容比對擋不住「同一篇但 AI 換句話整理」的情況。
        "來源": {"url": {}},
    },

    # ── 語言學習(2026-09-01)──────────────────────────
    #
    # Preply 沒有公開 API(spec 第 1 節查證結果),所以老師整理的句子
    # 由使用者直接貼進這張表。程式只負責排程與出題。
    #
    # 「下次出現」為空 = 今天就該出現。使用者貼完不必再填任何欄位,
    # 否則這張表就變成一件家事(phrasebook.pick_due 吃這條規則)。
    "語句庫": {
        "句子": {"title": {}},
        "語言": _select(("英文", "blue"), ("西班牙文", "orange")),
        "中文意思": {"rich_text": {}},
        "情境備註": {"rich_text": {}},          # 老師的補充、用法陷阱
        "來源": _select(("Preply課堂", "green"), ("自己整理", "gray"),
                        ("AI生成", "purple")),
        "加入日期": {"date": {}},
        "出現次數": {"number": {"format": "number"}},
        "上次出現": {"date": {}},
        "下次出現": {"date": {}},
    },

    # 中文金句。刻意跟語句庫分開:出現規則不同(隨機不重複 vs 間隔
    # 重複),合成一張表要多一個「模式」欄位,而那欄的值永遠等於語言 ——
    # 兩張表反而少一個可以填錯的地方(spec 2.2)。
    "金句庫": {
        "金句": {"title": {}},
        "出處": {"rich_text": {}},
        # 從舊的「每日一句」搬過來的主題標籤(改變 / 休息 / 力量 …)。
        # 目前只存不用 —— 之後想「只看某個主題」或配合心情出句才用得上,
        # 但資料丟了就回不來,所以搬的時候一起帶進來。
        "主題": {"multi_select": {"options": []}},
        "加入日期": {"date": {}},
        "上次出現": {"date": {}},               # 有值代表講過了
    },

    # ── 財務中心 ────────────────────────────────────────
    "帳戶": {
        "名稱": {"title": {}},
        "類型": _select(("信用卡", "orange"), ("存款", "blue"), ("證券", "green")),
        "銀行": {"rich_text": {}},
        "幣別": _select(("TWD", "default"), ("USD", "green")),
        "末四碼": {"rich_text": {}},
        "目前餘額": {"number": {"format": "number"}},
        # 外幣帳戶「目前餘額」是原幣，這欄是對帳單上的折合台幣（小帳本加總用）
        "折合台幣": {"number": {"format": "number"}},
        "歸屬Gmail": _select(("renhezheng44", "blue"), ("jenho.cheng", "purple")),
        "餘額更新時間": {"date": {}},
    },
    "交易明細": {
        "摘要": {"title": {}},
        "日期": {"date": {}},
        "金額": {"number": {"format": "number"}},
        "方向": _select(("支出", "red"), ("收入", "green"), ("轉帳", "gray"), ("還款", "blue")),
        "類別": _select(*_SPEND_CATEGORIES),
        # 依「錢花在什麼上」分的兩層分類（spend_taxonomy.py）；「類別」是銀行給的店家類型，保留不動
        "大類": _select(("🍚 飲食", "orange"), ("🏠 居家", "brown"), ("🚇 交通", "blue"),
                        ("✈️ 旅遊", "yellow"), ("👕 服飾美容", "pink"), ("📱 數位訂閱", "purple"),
                        ("📚 學習", "green"), ("🏃 運動健康", "red"), ("💑 社交娛樂", "pink"),
                        ("🛡️ 保險規費", "gray"), ("❓待分類", "default")),
        "細項": {"select": {"options": []}},
        "商店": {"rich_text": {}},
        # 國泰的彙整通知連海外消費都已換算台幣，所以目前這欄一律 TWD。
        # 先建起來，之後接券商 / 訂閱扣款信才不必再動一次 schema 與既有資料。
        "幣別": _select(("TWD", "default"), ("USD", "green")),
        # 海外消費（非 TW）的金額是授權當下的台幣估算，結匯後會變 ——
        # 存下來才分得出「這筆還會變」跟「這筆定了」，否則畫面上長得一樣。
        "消費地區": _select(("TW", "default"), ("US", "orange"),
                            ("JP", "pink"), ("EU", "blue")),
        "卡末四碼": {"rich_text": {}},
        # 誰的卡／誰的載具／誰記的，一眼看懂（payment_label.py 由其他欄位推出）
        "付款／載具": {"rich_text": {}},
        # 授權 = 當下刷卡紀錄；已結帳 = 月帳單確認後的最終金額（見 spec 4.3）
        "狀態": _select(("授權中", "yellow"), ("已結帳", "green"), ("待確認", "red")),
        # 在哪裡記的、或哪封信抓來的。顯示名稱與程式內部值的對照見 sources.py
        # —— 內部值是去重指紋的材料，不能跟著顯示名稱改。
        "來源": _select(
            ("💬 LINE私訊", "green"), ("👥 LINE群組", "green"), ("📝 記帳表單", "purple"),
            ("✍️ Notion手打", "gray"), ("💬 LINE（舊）", "default"),
            ("📧 國泰通知信", "blue"), ("📧 國泰帳單", "blue"), ("📧 國泰繳款", "brown"),
            ("📧 富邦轉帳", "orange"), ("📧 國泰轉帳", "orange"), ("📧 郵局轉帳", "orange"),
            ("📸 截圖辨識", "pink"),
            ("📄 PDF對帳單", "gray"), ("🧾 載具發票", "yellow"),
        ),
        # 載具發票補進來的品項（「鮮奶 x2、雞胸肉…」），開頭 ❓ 代表比對不確定，
        # 要人看一下是不是同一筆（einvoice_ledger）
        "明細": {"rich_text": {}},
        # 去重用：同一張發票不管匯入幾次都只處理一次
        "發票號碼": {"rich_text": {}},
        # 比對對不對，你在 Notion 選一個，排程每 5 分鐘處理（einvoice_ledger.review）
        "發票處理": _select(("✅ 正確", "green"), ("➡️ 換下一筆", "yellow"),
                            ("➕ 沒刷卡，新增一筆", "blue")),
        # 「✅ 正確」的快捷：手機上點下拉選單太麻煩，勾這格一樣效果
        "發票正確": {"checkbox": {}},
        # 原始發票（JSON），換下一筆 / 新增一筆時要靠它，不用給人看
        "發票資料": {"rich_text": {}},
        # 同一張發票掛在兩列以上 → 排程勾起來，你刪掉其中一列（einvoice_ledger.dedup）
        "重複待確認": {"checkbox": {}},
        # 誰記的：人記的寫 LINE 暱稱，信件自動抓的寫「🤖 自動」
        "記錄人": {"rich_text": {}},
        # Notion 內建：什麼時候建立、誰建立的（bot 或你在 Notion 手打）
        "建立時間": {"created_time": {}},
        "建立者": {"created_by": {}},
        "原信連結": {"url": {}},
        # 共同消費把「金額」存成我實際負擔的那半，整桌多少錢存這裡。
        # 「金額」欄的語意（我實際負擔）維持不變，六處既有報表才不用改。
        "分攤類型": _select(("個人", "default"), ("共同", "blue")),
        "原始總額": {"number": {"format": "number"}},
        "Fingerprint": {"rich_text": {}},                       # 去重鍵，見 spec 3.3
        # 在 Notion 直接打勾 = 這筆算共同，排程每 5 分鐘撿起來記進共同帳本
        # （couple_ledger.sync_checked）。bot 自己標共同時也會勾上，畫面才一致。
        "算共同": {"checkbox": {}},
        # 反過來：勾「算個人」= 這筆是我自己的，共同帳本那筆拿掉、金額改回整筆
        # 兩格互斥，bot 處理時會把另一格取消（couple_ledger.sync_checked）
        "算個人": {"checkbox": {}},
    },
    # 情侶群組記的帳。跟「交易明細」刻意分開（見 _SECTIONS 的理由）。
    # 「金額」存**整筆**，不像交易明細存我那半 —— 這張表是兩個人的，
    # 沒有「我」；誰該負擔多少由結算時算，不寫死在資料裡。
    "共同帳本": {
        "摘要": {"title": {}},
        "日期": {"date": {}},
        "金額": {"number": {"format": "number"}},
        # 共同 = 兩人平分、列入結算；個人 = 只是順手記在這裡，不列入結算
        "類型": _select(("共同", "blue"), ("個人", "default")),
        "付款人": {"rich_text": {}},
        # 結算靠 ID 不靠名字：LINE 暱稱會改，改了同一個人就變兩個人
        "付款人ID": {"rich_text": {}},
        "類別": _select(*_SPEND_CATEGORIES),
        "來源": _select(("👥 LINE群組", "green"), ("📝 記帳表單", "purple"),
                        ("🔁 從交易明細同步", "orange"), ("✍️ Notion手打", "gray")),
        "建立時間": {"created_time": {}},
        "建立者": {"created_by": {}},
        # 從交易明細同步過來的那筆的 Fingerprint。有值 = 自動同步的，靠它去重
        "來源ID": {"rich_text": {}},
        # 誰按的記帳，跟付款人分開：可以幫對方記（對方付的、我打的字）。
        # 舊資料沒有這兩欄，讀的時候退回付款人。
        "記錄人": {"rich_text": {}},
        "記錄人ID": {"rich_text": {}},
        # 勾了 = 這筆其實是個人的，排程每 5 分鐘處理（couple_ledger.sync_checked）：
        # 從交易明細同步來的 → 那邊改回個人、這筆拿掉；群組/表單記的 → 類型改個人
        "算個人": {"checkbox": {}},
        # 這筆裡面全額算對方的部分（幫對方付）。剩下的照「類型」：共同就平分、個人就是付款人自己的。
        # 空白 = 0，舊資料不受影響
        "幫對方付": {"number": {"format": "number"}},
    },
    # 共同帳本的異動紀錄：誰在什麼時候新增 / 改 / 刪了哪一筆。
    # 另開一張而不是在帳目上加欄位：刪掉的那筆進了垃圾桶，紀錄還要看得到。
    "共同帳本紀錄": {
        "摘要": {"title": {}},
        "時間": {"date": {}},
        "動作": _select(("新增", "green"), ("修改", "blue"), ("刪除", "red")),
        "操作人": {"rich_text": {}},
        "操作人ID": {"rich_text": {}},
        "帳目ID": {"rich_text": {}},
        "內容": {"rich_text": {}},
    },
    # 記帳群組的人。LINE 一般帳號拿不到群組成員清單（那支 API 要認證帳號），
    # 所以名單是「在群組講過話 / 記過帳的人」自己長出來的。
    "記帳成員": {
        "名字": {"title": {}},
        "使用者ID": {"rich_text": {}},
        "角色": _select(("管理員", "red"), ("成員", "default")),
    },
    "信用卡帳單": {
        "期別": {"title": {}},                                   # YYYY-MM
        "結帳日": {"date": {}},
        "繳款截止日": {"date": {}},
        "應繳總額": {"number": {"format": "number"}},
        "最低應繳": {"number": {"format": "number"}},
        "實際繳款": {"number": {"format": "number"}},
        "狀態": _select(("未繳", "red"), ("已繳", "green"), ("自動扣繳", "blue")),
    },
    "持倉": {
        "代號": {"title": {}},
        "名稱": {"rich_text": {}},
        "市場": _select(("TW", "blue"), ("US", "purple")),
        "股數": {"number": {"format": "number"}},
        "平均成本": {"number": {"format": "number"}},
        "現價": {"number": {"format": "number"}},
        "市值": {"number": {"format": "number"}},
        "未實現損益": {"number": {"format": "number"}},
        "報酬率": {"number": {"format": "percent"}},
        "更新時間": {"date": {}},
    },
    # 持倉計算的**輸入**,跟「持倉」那張輸出表刻意分開:那張每天被
    # finance_sync 覆寫,把起始庫存填進去會讓算錯的結果寫回 Notion、
    # 下次當成起點讀回來,錯誤固化成「事實」而且查不出源頭。這張只讀不寫。
    "起始庫存": {
        "代號": {"title": {}},
        "市場": _select(("TW", "blue"), ("US", "purple")),
        "股數": {"number": {"format": "number"}},
        "平均成本": {"number": {"format": "number"}},
        "基準日": {"date": {}},
        "備註": {"rich_text": {}},
    },
    "淨值快照": {
        "日期": {"title": {}},                                   # YYYY-MM-DD
        "現金": {"number": {"format": "number"}},
        "股票市值": {"number": {"format": "number"}},
        "信用卡未繳": {"number": {"format": "number"}},
        "淨值": {"number": {"format": "number"}},
    },

    # ── 定位（OwnTracks，見 owntracks.py）──────────────
    "定位點": {
        "點": {"title": {}},                                     # 裝置-時間戳，看得懂就好
        "時間": {"date": {}},
        "緯度": {"number": {"format": "number"}},
        "經度": {"number": {"format": "number"}},
        "精確度": {"number": {"format": "number"}},              # 公尺
        "速度": {"number": {"format": "number"}},                # km/h，iPhone 常給 -1 或不給
        "裝置": {"rich_text": {}},
    },

    # ── 煮飯模板 ────────────────────────────────────────
    "食材庫存": {
        "名稱": {"title": {}},
        "數量": {"number": {"format": "number"}},
        "單位": _select(("顆", "default"), ("片", "default"), ("克", "default"),
                        ("包", "default"), ("盒", "default"), ("瓶", "default")),
        "購買日": {"date": {}},
        "到期日": {"date": {}},
        "剩餘天數": {"formula": {"expression": 'dateBetween(prop("到期日"), now(), "days")'}},
        "存放位置": _select(("冷藏", "blue"), ("冷凍", "purple"), ("常溫", "brown"), ("調味櫃", "gray")),
        "分類": _select(("蔬菜", "green"), ("肉類", "red"), ("海鮮", "blue"), ("蛋奶", "yellow"),
                        ("主食", "orange"), ("調味料", "brown"), ("罐頭乾貨", "gray")),
        "來源": _select(("載具發票", "purple"), ("手動", "gray")),
        # 營養一律以「每 100g」存，總量交給 Notion formula 算 ——
        # 這樣使用者改了重量克，總熱量會自己跟著更新。
        "重量克": {"number": {"format": "number"}},
        "熱量": {"number": {"format": "number"}},               # 每 100g
        "蛋白質": {"number": {"format": "number"}},             # 每 100g
        "碳水": {"number": {"format": "number"}},               # 每 100g
        "脂肪": {"number": {"format": "number"}},               # 每 100g
        "總熱量": {"formula": {"expression":
                   'round(prop("熱量") * prop("重量克") / 100)'}},
        # 內建對照表推估的值，不是實測。使用者手動查證後可取消勾選。
        "營養為粗估": {"checkbox": {}},
        "狀態": _select(("在庫", "green"), ("用完", "gray"), ("丟棄", "red")),
    },
    "食譜": {
        "名稱": {"title": {}},
        "步驟": {"rich_text": {}},
        "烹調時間": {"number": {"format": "number"}},            # 分鐘
        "難度": _select(("簡單", "green"), ("普通", "yellow"), ("困難", "red")),
        "份數": {"number": {"format": "number"}},
        "每份熱量": {"number": {"format": "number"}},
        "圖片": {"files": {}},
        "來源": {"url": {}},
        "標籤": {"multi_select": {"options": []}},
    },
    "本週菜單": {
        "日期": {"title": {}},
        "餐別": _select(("早餐", "yellow"), ("午餐", "orange"), ("晚餐", "blue")),
        "已完成": {"checkbox": {}},
    },
    "採購清單": {
        "品名": {"title": {}},
        "數量": {"number": {"format": "number"}},
        "分類": _select(("蔬菜", "green"), ("肉類", "red"), ("海鮮", "blue"), ("蛋奶", "yellow"),
                        ("主食", "orange"), ("調味料", "brown"), ("罐頭乾貨", "gray")),
        "已購買": {"checkbox": {}},
        "來源": _select(("手動", "default"), ("低庫存自動", "blue"), ("食譜缺料", "purple")),
    },
    # 山屋空位：每個「地點×單位×住宿日」一列＋每站一列站況，upsert。
    # 過期的列不刪，留著分析；讀取時用住宿日 filter 只拿今天以後的。
    # 設計：docs/superpowers/specs/2026-11-03-hut-dashboard-notion-design.md
    "山屋空位": {
        "鍵": {"title": {}},                                    # site|unit|YYYY-MM-DD；站況列是 site|站況
        "地點": _select(*_HUT_PLACES),
        "單位": {"rich_text": {}},
        "類型": _select(("床位", "blue"), ("營地", "green"), ("站況", "gray")),
        "住宿日": {"date": {}},
        "星期": _select(("一", "default"), ("二", "default"), ("三", "default"),
                        ("四", "default"), ("五", "orange"), ("六", "red"), ("日", "red")),
        "週末": {"checkbox": {}},                                # 住宿日是週五、六、日
        "剩餘": {"number": {"format": "number"}},
        "報名": {"number": {"format": "number"}},
        "更新時間": {"date": {}},                                # 這列最後一次寫入（站況列 = 最後一次檢查）
        "備註": {"rich_text": {}},                               # 站況列：「正常」或錯誤訊息
    },
    # 剩餘數有變才新增一列，只增不改。
    "山屋變化紀錄": {
        "摘要": {"title": {}},                                   # 例「九九 11/21(五) 0→2」
        "地點": _select(*_HUT_PLACES),
        "單位": {"rich_text": {}},
        "住宿日": {"date": {}},
        "週末": {"checkbox": {}},
        "之前": {"number": {"format": "number"}},
        "之後": {"number": {"format": "number"}},
        "變化時間": {"date": {}},
    },
}
# 你、小螢、記帳群組共用的一份待辦，放「共同記帳」頁。欄位同 Todos
# （Todos 只剩欄位定義；沒設 COUPLE_GROUP_ID 時才會真的用到那張表）。
_SCHEMAS["共同待辦"] = _SCHEMAS["Todos"]


# relation 必須等目標 DB 存在才能建，所以獨立成第二階段（見 spec 3.1）。
# 值是「目標 DB 名稱」，會在 _ensure_relations 解析成真實 database_id。
_RELATIONS = {
    # 「交易明細 → 帳戶」曾經定義在這裡，2026-08-25 移除：transaction_add
    # 從來沒寫過這欄，帳戶 DB 本身也是 0 筆，等於一個永遠空的欄位。
    # 卡片辨識已經有「卡末四碼」文字欄可用。
    # 注意 _ensure_properties 只補不刪 —— 線上那欄要手動移除。
    "信用卡帳單": {"卡片": "帳戶"},
    "食譜": {"所需食材": "食材庫存"},
    "本週菜單": {"食譜": "食譜"},
}


def _find_child(children_api, parent_id, title, kind):
    """列出 parent_id 底下的子項目，回第一個標題相符的 id；沒有就回 None。

    kind 是 "child_page" 或 "child_database"。這兩種區塊的 block id
    就是頁面 / 資料庫本身的 id，不用再查一次。

    刻意不用 client.search()：那是**全文搜尋**，只回第一頁 100 筆、
    排序不保證、索引有延遲。拿它來判斷「這個東西存在嗎」，會在最壞的
    時候答錯 —— 2026-09-05 就是這樣連續長出三份「財務中心」，
    每份底下六張空表，整個月的交易資料從信裡消失且不報錯。

    列子項目是確定性的：問的是「這一頁底下有什麼」，不經過搜尋索引。

    重複時取第一個：子項目按文件順序回傳，新建的附在最後，所以第一個
    就是原本那一份（有資料的那份）。
    """
    cursor = None
    while True:
        res = children_api.list(block_id=parent_id, start_cursor=cursor,
                                page_size=100)
        for block in res.get("results", []) or []:
            if block.get("type") != kind:
                continue
            if (block.get(kind, {}) or {}).get("title") == title:
                return block["id"]
        # 單頁上限 100。不分頁就會在第 101 個之後變成「找不到」，
        # 然後建一份新的 —— 跟舊版靠 search 同一種死法。
        if not res.get("has_more"):
            return None
        cursor = res.get("next_cursor")
        if not cursor:
            return None


def get_or_create_section_page(title):
    """在根頁底下找 / 建一個區塊子頁（財務中心、煮飯模板）。回 page_id 或 None。"""
    if title in _section_page_cache:
        return _section_page_cache[title]

    client = _get_client()
    if not client:
        return None

    # 先找既有同名子頁，避免每次部署都長出一個新的
    try:
        found = _find_child(client.blocks.children, _PARENT_PAGE,
                            title, "child_page")
        if found:
            _section_page_cache[title] = found
            print(f"[notion] 重用既有區塊頁：{title} → {found}")
            return found
    except Exception as e:
        # 搜尋失敗 ≠ 沒有這一頁。往下建新的會複製整個區塊。
        #
        # 2026-09-05 真的發生了：匯入 360 句金句之後緊接著部署，Notion 對
        # 這顆 integration 限流，search 拿到 429 → 這裡吞掉 → 建了第二份
        # 「財務中心」，底下六張空表。get_or_create_db 是用「父頁面是誰」
        # 比對的，於是整個月的交易資料從信裡消失，而且不會報任何錯。
        #
        # 寧可這一天沒有這個區塊（呼叫端拿到 None 就整段跳過），
        # 也不要把資料裂成兩半 —— 後者要人工合併，前者隔天自己會好。
        print(f"[notion] search 區塊頁失敗 {title}：{e}　→ 這次不建，跳過")
        return None

    with _lock:
        if title in _section_page_cache:
            return _section_page_cache[title]
        try:
            page = client.pages.create(
                parent={"type": "page_id", "page_id": _PARENT_PAGE},
                icon={"type": "emoji", "emoji": _SECTIONS.get(title, {}).get("icon", "📁")},
                properties={"title": {"title": [{"text": {"content": title}}]}},
            )
            _section_page_cache[title] = page["id"]
            print(f"[notion] 建立區塊頁：{title} → {page['id']}")
            return page["id"]
        except Exception as e:
            print(f"[notion] 建立區塊頁失敗 {title}：{e}")
            return None


def _parent_for(name):
    """這個 DB 該掛在哪一頁底下。區塊頁拿不到就回 None。

    2026-09-05 之前這裡是「子頁建不出來就退回根頁」，理由是「有地方放
    總比整個功能失效好」。那個理由在事故之後不成立了：退回根頁會在根頁
    長出一張同名的空表，而 transactions_load 讀到空表只會安靜地回 0 筆
    —— 不報錯、不通知，只是整個月的消費從信裡消失。

    現在寧可整段跳過（呼叫端拿到 None 就不放這個區塊），隔天自己會好。
    """
    section = _DB_SECTION.get(name)
    if not section:
        return _PARENT_PAGE
    return get_or_create_section_page(section)


def get_or_create_db(name):
    """找 / 建一個 DB。回傳 db_id 或 None。

    核心 DB（Todos / Reminders / LineQuota）放根頁，
    財務與煮飯的 DB 各自收進區塊子頁（見 _SECTIONS）。
    結果 cache 到 _db_id_cache，避免每次重新 search。
    """
    if name in _db_id_cache:
        return _db_id_cache[name]

    client = _get_client()
    if not client:
        return None
    if name not in _SCHEMAS:
        print(f"[notion] 未定義的 DB schema：{name}")
        return None

    parent_page = _parent_for(name)
    if not parent_page:
        # 區塊頁找不到（例如上面那層跳過了）→ 這裡也不能亂建，
        # 否則會建在根頁底下，變成另一種孤兒。
        return None
    db_id = None

    # 1. 先找同名 DB（已建過就重用）
    try:
        db_id = _find_child(client.blocks.children, parent_page,
                            name, "child_database")
        if db_id:
            print(f"[notion] 重用既有 DB：{name} → {db_id}")
    except Exception as e:
        # 同 get_or_create_section_page：搜尋失敗不代表這張表不存在。
        # 建一張空表比完全不建更難發現 —— 不會報錯，只會安靜地讀到 0 筆。
        print(f"[notion] search DB 失敗：{name}：{e}　→ 這次不建，跳過")
        return None

    # 2. 建立新 DB（第一階段：只帶非 relation 欄位）
    if db_id is None:
        with _lock:
            if name in _db_id_cache:
                return _db_id_cache[name]
            try:
                db = client.databases.create(
                    parent={"type": "page_id", "page_id": parent_page},
                    title=[{"type": "text", "text": {"content": name}}],
                    properties=_SCHEMAS[name],
                )
                db_id = db["id"]
                print(f"[notion] 建立 DB：{name} → {db_id}")
            except Exception as e:
                print(f"[notion] 建立 DB 失敗 {name}：{e}")
                return None

    # 先進 cache 再補 schema —— 若兩個 DB 互相 relation，遞迴會在這裡收斂
    _db_id_cache[name] = db_id

    _ensure_properties(db_id, name)
    _ensure_relations(db_id, name)
    return db_id


def _retrieve_props(db_id, name):
    """讀取 DB 目前的 properties。失敗回 None（呼叫端據此放棄，不硬改）。"""
    client = _get_client()
    if not client:
        return None
    try:
        return client.databases.retrieve(database_id=db_id).get("properties", {}) or {}
    except Exception as e:
        print(f"[notion] retrieve DB 失敗 {name}：{e}")
        return None


def _ensure_properties(db_id, name):
    """既有 DB 缺少 schema 欄位時補上。

    只新增缺少的欄位，不動既有欄位定義 —— 使用者可能已經在 Notion 手動
    調整過選項，覆寫會把他的設定洗掉。
    """
    existing = _retrieve_props(db_id, name)
    if existing is None:
        return

    missing = {k: v for k, v in _SCHEMAS.get(name, {}).items() if k not in existing}
    if not missing:
        return
    try:
        _get_client().databases.update(database_id=db_id, properties=missing)
        print(f"[notion] {name} 補上欄位：{list(missing)}")
    except Exception as e:
        print(f"[notion] 補欄位失敗 {name}：{e}")


def _ensure_relations(db_id, name):
    """第二階段：把 _RELATIONS 的目標 DB 名稱解析成真實 id 後補上 relation。"""
    wanted = _RELATIONS.get(name)
    if not wanted:
        return
    existing = _retrieve_props(db_id, name)
    if existing is None:
        return

    props = {}
    for prop_name, target_name in wanted.items():
        if prop_name in existing:
            continue
        target_id = get_or_create_db(target_name)
        if not target_id:
            print(f"[notion] {name}.{prop_name} 的目標 DB「{target_name}」不可用，跳過 relation")
            continue
        props[prop_name] = {
            "relation": {
                "database_id": target_id,
                "type": "single_property",
                "single_property": {},
            }
        }

    if not props:
        return
    try:
        _get_client().databases.update(database_id=db_id, properties=props)
        print(f"[notion] {name} 補上 relation：{list(props)}")
    except Exception as e:
        print(f"[notion] 補 relation 失敗 {name}：{e}")


def ensure_all_dbs():
    """確保 _SCHEMAS 裡每個 DB 都真的存在。回 (成功數, 總數)。

    為什麼需要這支：get_or_create_db 是 lazy 的，只有真的有人要讀寫某個
    DB 時才會建。這在上游有提早 return 時會失效 —— 2026-08-25 健檢發現
    食譜 / 本週菜單 / 採購清單 從上線起就不存在，因為食材庫存是空的，
    daily_report 的 expiring_soon() 一回空就 return，永遠走不到 recipes_load()。
    整條鏈的 log 全綠，沒有任何人會發現。

    呼叫端負責放到背景執行：這裡會打數十次 Notion API（每個 DB 至少
    search + retrieve），而 Notion 限流 3 req/s，同步跑會拖慢啟動。
    """
    if not is_configured():
        print("[notion] 未設定，跳過 ensure_all_dbs")
        return 0, 0
    ok = 0
    for name in _SCHEMAS:
        try:
            if get_or_create_db(name):
                ok += 1
            else:
                print(f"[notion] ensure_all_dbs：{name} 建立失敗")
        except Exception as e:
            # 單一 DB 失敗不該讓其餘的都不建
            print(f"[notion] ensure_all_dbs：{name} 例外 {e}")
    print(f"[notion] ensure_all_dbs 完成：{ok}/{len(_SCHEMAS)}")
    return ok, len(_SCHEMAS)


# ─────────────────────────────────────────────────────────
# LineQuota：當月 push 計數的持久化
# 一行 = 一個月，title=YYYY-MM, count=當月用量
# ─────────────────────────────────────────────────────────

def quota_get_month(month_str):
    """讀取某月計數，回 (page_id, count) 或 (None, 0)。"""
    db_id = get_or_create_db("LineQuota")
    client = _get_client()
    if not db_id or not client:
        return None, 0
    try:
        res = client.databases.query(
            database_id=db_id,
            filter={
                "property": "Month",
                "title": {"equals": month_str},
            },
            page_size=1,
        )
        results = res.get("results", [])
        if not results:
            return None, 0
        page = results[0]
        page_id = page["id"]
        props = page.get("properties", {}) or {}
        count_prop = props.get("Count", {}) or {}
        count = count_prop.get("number") or 0
        return page_id, int(count)
    except Exception as e:
        print(f"[notion] quota_get_month 失敗：{e}")
        return None, 0


def quota_set_month(month_str, count):
    """寫入某月計數。沒有就建，已有就 update。"""
    db_id = get_or_create_db("LineQuota")
    client = _get_client()
    if not db_id or not client:
        return False
    try:
        page_id, _ = quota_get_month(month_str)
        if page_id:
            client.pages.update(
                page_id=page_id,
                properties={"Count": {"number": int(count)}},
            )
        else:
            client.pages.create(
                parent={"database_id": db_id},
                properties={
                    "Month": {"title": [{"text": {"content": month_str}}]},
                    "Count": {"number": int(count)},
                },
            )
        return True
    except Exception as e:
        print(f"[notion] quota_set_month 失敗：{e}")
        return False


# ─────────────────────────────────────────────────────────
# ApiCost：API 用量成本的持久化
# 一行 = 一個月的一個功能，title「項目」= "YYYY-MM｜功能"
# ─────────────────────────────────────────────────────────

def api_cost_get_month(month_str):
    """讀取某月所有功能的累計，回 {feature: {...}}。Notion 不可用回 {}。"""
    db_id = get_or_create_db("ApiCost")
    client = _get_client()
    if not db_id or not client:
        return {}
    try:
        out = {}
        cursor = None
        while True:
            kwargs = {
                "database_id": db_id,
                "filter": {"property": "月份", "rich_text": {"equals": month_str}},
                "page_size": 100,
            }
            if cursor:
                kwargs["start_cursor"] = cursor
            res = client.databases.query(**kwargs)
            for page in res.get("results", []):
                props = page.get("properties", {}) or {}
                feature = _read_select(props, "功能") or _read_title(props, "項目")
                if not feature:
                    continue
                out[feature] = {
                    "calls": int((props.get("呼叫次數", {}) or {}).get("number") or 0),
                    "input_tokens": int((props.get("InputTokens", {}) or {}).get("number") or 0),
                    "output_tokens": int((props.get("OutputTokens", {}) or {}).get("number") or 0),
                    "web_searches": int((props.get("WebSearch次數", {}) or {}).get("number") or 0),
                    "cost_usd": float((props.get("估算成本USD", {}) or {}).get("number") or 0.0),
                }
            if not res.get("has_more"):
                break
            cursor = res.get("next_cursor")
        return out
    except Exception as e:
        print(f"[notion] api_cost_get_month 失敗：{e}")
        return {}


def _api_cost_find(db_id, client, key):
    """依 title「項目」找該列 page_id，找不到回 None。"""
    try:
        res = client.databases.query(
            database_id=db_id,
            filter={"property": "項目", "title": {"equals": key}},
            page_size=1,
        )
        results = res.get("results", [])
        return results[0]["id"] if results else None
    except Exception as e:
        print(f"[notion] api_cost_find 失敗：{e}")
        return None


def api_cost_set(month_str, feature, *, calls, input_tokens, output_tokens,
                 web_searches, cost_usd):
    """寫入某月某功能的累計。沒有就建，已有就 update。"""
    db_id = get_or_create_db("ApiCost")
    client = _get_client()
    if not db_id or not client:
        return False
    key = f"{month_str}｜{feature}"
    props = {
        "月份": {"rich_text": [{"text": {"content": month_str}}]},
        "功能": {"select": {"name": feature}},
        "呼叫次數": {"number": int(calls)},
        "InputTokens": {"number": int(input_tokens)},
        "OutputTokens": {"number": int(output_tokens)},
        "WebSearch次數": {"number": int(web_searches)},
        "估算成本USD": {"number": round(float(cost_usd), 4)},
        "更新時間": {"date": {"start": datetime.now().isoformat(timespec="seconds")}},
    }
    try:
        page_id = _api_cost_find(db_id, client, key)
        if page_id:
            client.pages.update(page_id=page_id, properties=props)
        else:
            props["項目"] = {"title": [{"text": {"content": key}}]}
            client.pages.create(parent={"database_id": db_id}, properties=props)
        return True
    except Exception as e:
        print(f"[notion] api_cost_set 失敗：{e}")
        return False


# ─────────────────────────────────────────────────────────
# 今日一則：已經講過的小知識 / 笑話 / 新鮮事
# 一行 = 一則，給 humor.py 當「不要再講這些」的依據
# ─────────────────────────────────────────────────────────

def daily_extra_recent(kind, limit=25):
    """撈某類型最近講過的內容，新到舊。Notion 不可用就回空 list。

    刻意回 []（而不是 raise）：沒有歷史只是少了去重的保護，
    主題輪替還在，不該讓整段「今日一則」消失。
    """
    db_id = get_or_create_db("今日一則")
    client = _get_client()
    if not db_id or not client:
        return []
    try:
        res = client.databases.query(
            database_id=db_id,
            filter={"property": "類型", "select": {"equals": kind}},
            sorts=[{"property": "日期", "direction": "descending"}],
            page_size=min(int(limit), 100),
        )
        out = []
        for page in res.get("results", []):
            text = _read_title(page.get("properties", {}) or {}, "內容")
            if text:
                out.append(text)
        return out
    except Exception as e:
        print(f"[notion] daily_extra_recent 失敗：{e}")
        return []


def daily_extra_recent_links(kind, limit=60):
    """撈某類型最近用過的來源連結。給 PTT 挑文時排除已經推播過的文章。"""
    db_id = get_or_create_db("今日一則")
    client = _get_client()
    if not db_id or not client:
        return []
    try:
        res = client.databases.query(
            database_id=db_id,
            filter={"property": "類型", "select": {"equals": kind}},
            sorts=[{"property": "日期", "direction": "descending"}],
            page_size=min(int(limit), 100),
        )
        out = []
        for page in res.get("results", []):
            url = (page.get("properties", {}) or {}).get("來源", {}).get("url")
            if url:
                out.append(url)
        return out
    except Exception as e:
        print(f"[notion] daily_extra_recent_links 失敗：{e}")
        return []


def daily_extra_add(kind, text, topic="", day=None, source=None):
    """記下今天講了什麼。寫失敗只 print，不影響已經生出來的內容。"""
    db_id = get_or_create_db("今日一則")
    client = _get_client()
    if not db_id or not client or not text:
        return False
    day_str = (day or datetime.now().date()).isoformat()
    try:
        client.pages.create(
            parent={"database_id": db_id},
            properties={
                # Notion title 上限 2000 字元，這裡的內容遠短於此，不截斷
                "內容": {"title": [{"text": {"content": text}}]},
                "類型": {"select": {"name": kind}},
                "主題": {"rich_text": [{"text": {"content": topic or ""}}]},
                "日期": {"date": {"start": day_str}},
                # url 欄位不接受空字串，沒有來源就送 None
                "來源": {"url": source or None},
            },
        )
        return True
    except Exception as e:
        print(f"[notion] daily_extra_add 失敗：{e}")
        return False


# ─────────────────────────────────────────────────────────
# 語句庫 / 金句庫(2026-09-01)
# ─────────────────────────────────────────────────────────

def _query_all(db_id, client, limit, **extra):
    """分頁撈到 limit 筆。Notion 單頁上限 100,不分頁會安靜地少拿。

    transactions_load 的註解已經記過這個坑:只查一次就回,limit 傳 200
    也只拿得到 100 筆,而且不會報錯。
    """
    out, cursor = [], None
    while len(out) < limit:
        kwargs = dict(extra)
        kwargs["database_id"] = db_id
        kwargs["page_size"] = min(limit - len(out), 100)
        if cursor:
            kwargs["start_cursor"] = cursor
        res = client.databases.query(**kwargs)
        page = res.get("results", [])
        # 空頁但宣稱還有下一頁 → 迴圈永遠跑不完(len(out) 不會長)。
        # 真實的 Notion 不會這樣回,但這是每天早上跑的排程 ——
        # 卡死比報錯難查太多,值得這一行保險。
        if not page:
            break
        out.extend(page)
        if not res.get("has_more"):
            break
        cursor = res.get("next_cursor")
    return out


def phrases_load(language, limit=10000):
    """撈某語言的全部句子。到期判斷交給 phrasebook.pick_due。

    刻意不在 Notion 端 filter 到期日:「下次出現為空」要寫成 is_empty
    的 or 分支,那個分支寫錯不會報錯 —— 只會讓使用者剛貼的句子永遠
    不出現。語句庫是幾百筆等級,全撈一次再在 Python 判斷更安全。
    """
    db_id = get_or_create_db("語句庫")
    client = _get_client()
    if not db_id or not client:
        return []
    out = []
    try:
        rows = _query_all(
            db_id, client, limit,
            filter={"property": "語言", "select": {"equals": language}},
        )
        for r in rows:
            props = r.get("properties", {}) or {}
            sentence = _read_title(props, "句子")
            # 在 Notion 按了新增卻還沒貼句子的那一列不是資料。
            # 不濾掉的話它反而會被優先挑中(「下次出現」也是空的,
            # pick_due 把空的排最前),信裡就出現一行「[EN] 」後面沒東西。
            if not sentence.strip():
                continue
            out.append({
                "page_id": r.get("id"),
                "sentence": sentence,
                "meaning": _read_rich_text(props, "中文意思"),
                "note": _read_rich_text(props, "情境備註"),
                # 手貼的句子不會填這欄。None 會讓 advance 的 +1 變 TypeError
                "appeared": _read_number(props, "出現次數") or 0,
                "due": _read_date(props, "下次出現"),
            })
    except Exception as e:
        print(f"[notion] phrases_load 失敗：{e}")
    return out


def phrase_advance(page_id, fields):
    """寫回出現次數 / 上次出現 / 下次出現。fields 來自 phrasebook.advance()。

    失敗只回 False:信這時已經寄出去了,排程沒推進頂多明天同一句再出現
    一次,不值得把整個每日 job 拉進 error listener。
    """
    client = _get_client()
    if not client or not page_id:
        return False
    try:
        client.pages.update(page_id=page_id, properties={
            "出現次數": {"number": fields["appeared"]},
            "上次出現": {"date": {"start": fields["last_seen"].isoformat()}},
            "下次出現": {"date": {"start": fields["due"].isoformat()}},
        })
        return True
    except Exception as e:
        print(f"[notion] phrase_advance 失敗：{e}")
        return False


def phrase_add(sentence, language, meaning="", note="",
               source="AI生成", day=None, due=None):
    """新增一句到語句庫。AI 補位生的句子走這裡。

    due 由呼叫端算好再傳進來,不在這裡 import phrasebook ——
    notion_db 是底層,反過來相依會變成循環。
    """
    db_id = get_or_create_db("語句庫")
    client = _get_client()
    if not db_id or not client or not sentence:
        return False
    day = day or datetime.now().date()
    due = due or day
    try:
        client.pages.create(parent={"database_id": db_id}, properties={
            "句子": {"title": [{"text": {"content": sentence}}]},
            "語言": {"select": {"name": language}},
            "中文意思": {"rich_text": [{"text": {"content": meaning or ""}}]},
            "情境備註": {"rich_text": [{"text": {"content": note or ""}}]},
            "來源": {"select": {"name": source}},
            "加入日期": {"date": {"start": day.isoformat()}},
            # 生出來當天就用掉了,所以是 1 不是 0
            "出現次數": {"number": 1},
            "上次出現": {"date": {"start": day.isoformat()}},
            "下次出現": {"date": {"start": due.isoformat()}},
        })
        return True
    except Exception as e:
        print(f"[notion] phrase_add 失敗：{e}")
        return False


def quotes_load(limit=10000):
    """撈全部中文金句。挑選交給 phrasebook.pick_quote。

    上限 10000 是「實際上等於沒有上限」。撈不完不會報錯，只會安靜地
    少撈 —— 超過上限的句子永遠不會被 pick_quote 看到，使用者只會覺得
    「怎麼都是同一批」。_query_all 抓到沒資料就停，所以把上限拉高
    不會多花 API 呼叫：360 筆仍然只跑 4 次分頁。
    """
    db_id = get_or_create_db("金句庫")
    client = _get_client()
    if not db_id or not client:
        return []
    out = []
    try:
        for r in _query_all(db_id, client, limit):
            props = r.get("properties", {}) or {}
            sentence = _read_title(props, "金句")
            if not sentence.strip():
                continue          # 同 phrases_load:空白列不是資料
            out.append({
                "page_id": r.get("id"),
                "sentence": sentence,
                "source": _read_rich_text(props, "出處"),
                # 沒講過必須是 None（不是 ""）—— pick_quote 靠它分類
                "last_seen": _read_date(props, "上次出現"),
            })
    except Exception as e:
        print(f"[notion] quotes_load 失敗：{e}")
    return out


def quote_add(sentence, source="", themes=None, day=None):
    """新增一句金句。搬遷腳本 import_quotes.py 走這裡。

    「上次出現」刻意留空 —— 搬進來的一律當作還沒講過,
    pick_quote 會優先挑它們,新庫才不會一開始就在重播。

    Notion 的 multi_select 選項名稱不能含逗號,而 split_themes 正好
    就是用逗號切的,所以切出來的標籤天生安全。
    """
    db_id = get_or_create_db("金句庫")
    client = _get_client()
    if not db_id or not client or not sentence:
        return False
    day = day or datetime.now().date()
    try:
        client.pages.create(parent={"database_id": db_id}, properties={
            "金句": {"title": [{"text": {"content": sentence}}]},
            "出處": {"rich_text": [{"text": {"content": source or ""}}]},
            "主題": {"multi_select": [{"name": t} for t in (themes or [])]},
            "加入日期": {"date": {"start": day.isoformat()}},
        })
        return True
    except Exception as e:
        print(f"[notion] quote_add 失敗：{e}")
        return False


def quote_mark_seen(page_id, today):
    """標記這句金句今天講過了。"""
    client = _get_client()
    if not client or not page_id:
        return False
    try:
        client.pages.update(page_id=page_id, properties={
            "上次出現": {"date": {"start": today.isoformat()}},
        })
        return True
    except Exception as e:
        print(f"[notion] quote_mark_seen 失敗：{e}")
        return False


# ─────────────────────────────────────────────────────────
# Todos：每筆待辦 = Notion DB 一個 page
# ─────────────────────────────────────────────────────────

def _todos_db_name(owner_id):
    """這份待辦清單放哪張表。

    - 你、小螢、記帳群組：同一份「共同待辦」，在「共同記帳」頁
      （舊的 Todos、小螢待辦已併進來並刪除）
    - 其他人：「待辦｜ID 末 6 碼」，收在不分享的「待辦」頁
    - 沒設 COUPLE_GROUP_ID 時你的待辦才放 Todos
    """
    import personal
    owner_id = personal.canonical_owner(owner_id)
    if owner_id and owner_id == os.environ.get("COUPLE_GROUP_ID", "").strip():
        return "共同待辦"
    if owner_id and owner_id == os.environ.get("ADMIN_LINE_USER_ID", "").strip():
        return "Todos"
    if not owner_id:
        return "Todos"
    name = f"待辦｜{owner_id[-6:]}"
    _SCHEMAS.setdefault(name, _SCHEMAS["Todos"])
    _DB_SECTION.setdefault(name, "待辦")
    return name


def partner_line_id():
    """小螢的 LINE userId：PARTNER_LINE_USER_ID 優先，沒設就從記帳成員找非主人的那一位。

    記帳成員有 10 分鐘快取，這裡每筆待辦都會問一次也不會多打 Notion。
    """
    env = os.environ.get("PARTNER_LINE_USER_ID", "").strip()
    if env:
        return env
    try:
        import couple_ledger
        return ((couple_ledger._partner() or {}).get("user_id") or "").strip()
    except Exception as e:
        print(f"[notion] 找不到小螢的 LINE ID（非致命）：{e}")
        return ""


def todos_db_id(owner_id):
    return get_or_create_db(_todos_db_name(owner_id))


def todos_db_url(owner_id):
    db_id = todos_db_id(owner_id)
    return f"https://www.notion.so/{db_id.replace('-', '')}" if db_id else ""


def todos_load_for_user(user_id):
    """載入該 user 所有未完成待辦，回 list of dict
    {page_id, local_id, text, done}。失敗回 []。"""
    db_id = todos_db_id(user_id)
    client = _get_client()
    if not db_id or not client:
        return []
    return _query_open_todos(client, db_id, user_id) or []


def todos_done_counts(user_id, limit=500):
    """已完成待辦的 (專案, 歸屬) 清單，給小工具算專案進度。失敗回 []。"""
    db_id = todos_db_id(user_id)
    client = _get_client()
    if not db_id or not client:
        return []
    out, cursor = [], None
    try:
        while len(out) < limit:
            kw = {"database_id": db_id, "page_size": 100,
                  "filter": {"and": [
                      {"property": "UserId", "rich_text": {"equals": user_id}},
                      {"property": "Done", "checkbox": {"equals": True}},
                  ]}}
            if cursor:
                kw["start_cursor"] = cursor
            res = client.databases.query(**kw)
            for r in res.get("results", []):
                props = r.get("properties", {}) or {}
                out.append((_read_rich_text(props, "專案"), _read_select(props, "歸屬") or ""))
            if not res.get("has_more"):
                break
            cursor = res.get("next_cursor")
        return out
    except Exception as e:
        print(f"[notion] todos_done_counts 失敗：{e}")
        return out


def todos_max_local_id(user_id):
    """這份清單用過的最大編號，連已完成的一起算。失敗回 0。

    下一個編號要接在這後面：只看沒做完的話，會撞到已完成那幾件的號碼，
    儀表板「已完成」裡就出現兩個一樣的編號。
    """
    db_id = todos_db_id(user_id)
    client = _get_client()
    if not db_id or not client:
        return 0
    try:
        res = client.databases.query(
            database_id=db_id,
            filter={"property": "UserId", "rich_text": {"equals": user_id}},
            sorts=[{"property": "LocalId", "direction": "descending"}],
            page_size=1,
        )
        rows = res.get("results", [])
        if not rows:
            return 0
        return int(((rows[0].get("properties") or {}).get("LocalId") or {}).get("number") or 0)
    except Exception as e:
        print(f"[notion] todos_max_local_id 失敗：{e}")
        return 0


def _query_open_todos(client, db_id, user_id):
    try:
        # 篩 user + done=False
        res = client.databases.query(
            database_id=db_id,
            filter={
                "and": [
                    {"property": "UserId", "rich_text": {"equals": user_id}},
                    {"property": "Done", "checkbox": {"equals": False}},
                ]
            },
            sorts=[{"property": "LocalId", "direction": "ascending"}],
            page_size=100,
        )
        out = []
        for r in res.get("results", []):
            props = r.get("properties", {}) or {}
            name_blocks = (props.get("Name", {}) or {}).get("title", []) or []
            text = "".join(b.get("plain_text", "") for b in name_blocks)
            local_id = (props.get("LocalId", {}) or {}).get("number") or 0
            done = (props.get("Done", {}) or {}).get("checkbox", False)
            start, end = _read_date_range(props, "期間")
            out.append({
                "page_id": r["id"],
                "local_id": int(local_id),
                "text": text,
                "done": bool(done),
                "category": _read_select(props, "分類"),
                "start": start,
                "end": end,
                "priority": _read_select(props, "優先度") or None,
                "by": _read_rich_text(props, "輸入者"),
                "for": _read_rich_text(props, "幫誰記"),
                "type": _read_select(props, "類型") or "",
                "owner": _read_select(props, "歸屬") or "",
                "project": _read_rich_text(props, "專案"),
            })
        return out
    except Exception as e:
        print(f"[notion] todos_load_for_user 失敗：{e}")
        return []


TODO_CATEGORIES = ("工作", "生活", "我的專案")
TODO_CATEGORY_DEFAULT = "生活"


def normalize_todo_category(raw):
    """把使用者輸入的分類正規化成三大類之一。認不出來就回預設值。

    接受簡寫（工作/生活/專案）與英文，避免使用者每次都要打全名。
    """
    if not raw:
        return TODO_CATEGORY_DEFAULT
    text = str(raw).strip().lower()
    aliases = {
        "工作": "工作", "work": "工作", "job": "工作", "公事": "工作",
        "生活": "生活", "life": "生活", "私事": "生活", "家裡": "生活",
        "我的專案": "我的專案", "專案": "我的專案", "project": "我的專案",
        "proj": "我的專案", "side": "我的專案",
    }
    return aliases.get(text, TODO_CATEGORY_DEFAULT)


TODO_PRIORITIES = ("P0", "P1", "P2", "P3")


def _prop_date_range(start, end):
    """(date, date|None) → Notion date property，或 None（表示整個欄位不送）。

    Notion 的 date property 不接受 start=None，硬送整筆 create 會失敗。
    所以「沒有日期」的表示法是**不送這個欄位**，不是送一個空的。
    """
    if not start:
        return None
    return {"date": {"start": start.isoformat(),
                     "end": end.isoformat() if end else None}}


def _read_date_range(props, name):
    """Notion date property → (start, end)。兩個都是 datetime.date 或 None。

    遷移前建立的資料列沒有這個欄位，所以必須容忍缺欄位 ——
    這裡炸掉的話所有既有待辦會一起消失。

    使用者在 Notion 上可能連時間一起選，存成
    '2026-09-08T09:00:00.000+08:00'，所以取前 10 個字元。
    """
    from datetime import date as _date

    def _one(value):
        if not value:
            return None
        try:
            y, m, d = str(value)[:10].split("-")
            return _date(int(y), int(m), int(d))
        except (ValueError, TypeError):
            return None

    raw = (props.get(name, {}) or {}).get("date") or {}
    return _one(raw.get("start")), _one(raw.get("end"))


def todos_create(user_id, text, local_id, category=None,
                 start=None, end=None, priority=None, by=None, for_=None,
                 todo_type=None, owner_label=None, project=None):
    """建立一筆待辦。回 page_id 或 None。

    category 未指定時歸到「生活」—— 寧可分錯也不要留空，
    留空的話 Notion 上的分類檢視會漏掉這筆。

    start/end/priority 相反：沒設就**不送那個欄位**。「沒設截止日」
    跟「設成今天」是兩件不同的事，偷偷補預設值會讓隨手記的事
    隔天就變成逾期紅字。
    """
    db_id = todos_db_id(user_id)
    client = _get_client()
    if not db_id or not client:
        return None

    props = {
        "Name": {"title": [{"text": {"content": text}}]},
        "UserId": {"rich_text": [{"text": {"content": user_id}}]},
        "Done": {"checkbox": False},
        "LocalId": {"number": int(local_id)},
        "分類": {"select": {"name": normalize_todo_category(category)}},
    }
    period = _prop_date_range(start, end)
    if period:
        props["期間"] = period
    # 不在白名單內的值直接丟掉：Notion 遇到未定義的 select 值會擴充
    # schema 而不是報錯，那種偏移完全沒有訊號（同 _SPEND_CATEGORIES）
    if priority in TODO_PRIORITIES:
        props["優先度"] = {"select": {"name": priority}}
    if by:
        props["輸入者"] = {"rich_text": [{"text": {"content": by}}]}
    if todo_type:
        props["類型"] = {"select": {"name": todo_type}}
    if for_:
        props["幫誰記"] = {"rich_text": [{"text": {"content": for_}}]}
    if owner_label:
        props["歸屬"] = {"select": {"name": owner_label}}
    if project:
        props["專案"] = {"rich_text": [{"text": {"content": project[:100]}}]}

    try:
        page = client.pages.create(parent={"database_id": db_id}, properties=props)
        return page["id"]
    except Exception as e:
        extra = ("輸入者", "幫誰記", "類型", "歸屬", "專案")
        if any(k in props for k in extra):
            # 表還沒長出這些欄：少一個欄位總比整件事沒記到好
            print(f"[notion] todos_create 帶輸入者失敗，改不帶重試：{e}")
            for k in extra:
                props.pop(k, None)
            try:
                return client.pages.create(parent={"database_id": db_id},
                                           properties=props)["id"]
            except Exception as e2:
                e = e2
        print(f"[notion] todos_create 失敗：{e}")
        return None


def todos_update_fields(page_id, start=None, end=None, priority=None):
    """補上截止日或優先度。回 True/False。

    只送有給的欄位 —— 補截止日時不該順手覆蓋優先度。
    什麼都沒給就不打 API：空的 update 是一次白花的往返。
    """
    props = {}
    period = _prop_date_range(start, end)
    if period:
        props["期間"] = period
    if priority in TODO_PRIORITIES:
        props["優先度"] = {"select": {"name": priority}}
    if not props:
        return False

    client = _get_client()
    if not client:
        return False
    try:
        client.pages.update(page_id=page_id, properties=props)
        return True
    except Exception as e:
        print(f"[notion] todos_update_fields 失敗：{e}")
        return False


def todos_mark_done(page_id, now=None):
    """打勾並記下完成時間，留在表裡給儀表板的「已完成」看。回 True/False。

    以前完成 = 封存，完成紀錄一筆都沒留下。完成時間用台北時間寫：
    Railway 跑在 UTC，不帶時區的話晚上完成的會記成隔天。
    """
    client = _get_client()
    if not client:
        return False
    from datetime import timedelta, timezone
    now = now or datetime.now(timezone(timedelta(hours=8)))
    try:
        client.pages.update(page_id=page_id, properties={
            "Done": {"checkbox": True},
            "完成時間": {"date": {"start": now.isoformat(timespec="seconds")}},
        })
        return True
    except Exception as e:
        print(f"[notion] todos_mark_done 失敗：{e}")
        return False


def todos_delete(page_id):
    """archived=True 等同刪除。"""
    client = _get_client()
    if not client:
        return False
    try:
        client.pages.update(page_id=page_id, archived=True)
        return True
    except Exception as e:
        print(f"[notion] todos_delete 失敗：{e}")
        return False


# ─────────────────────────────────────────────────────────
# Reminders：每筆提醒 = 一個 page，FireAt 是 datetime（含 +08:00 時區）
# Status: pending / fired / cancelled
# ─────────────────────────────────────────────────────────

def reminders_load_pending_all():
    """載入「所有 user 的 pending reminders」（給 startup reschedule 用）。
    回 list of dict {page_id, user_id, local_id, text, fire_at(datetime)}。
    fire_at 一律 timezone-aware (TPE)。"""
    db_id = get_or_create_db("Reminders")
    client = _get_client()
    if not db_id or not client:
        return []
    try:
        res = client.databases.query(
            database_id=db_id,
            filter={"property": "Status", "select": {"equals": "pending"}},
            page_size=100,
        )
        out = []
        for r in res.get("results", []):
            props = r.get("properties", {}) or {}
            uid_blocks = (props.get("UserId", {}) or {}).get("rich_text", []) or []
            user_id = "".join(b.get("plain_text", "") for b in uid_blocks)
            name_blocks = (props.get("Name", {}) or {}).get("title", []) or []
            text = "".join(b.get("plain_text", "") for b in name_blocks)
            local_id = (props.get("LocalId", {}) or {}).get("number") or 0
            fire_obj = (props.get("FireAt", {}) or {}).get("date")
            if not fire_obj or not fire_obj.get("start"):
                continue
            fire_at = datetime.fromisoformat(fire_obj["start"])
            out.append({
                "page_id": r["id"],
                "user_id": user_id,
                "local_id": int(local_id),
                "text": text,
                "fire_at": fire_at,
            })
        return out
    except Exception as e:
        print(f"[notion] reminders_load_pending_all 失敗：{e}")
        return []


def reminders_load_for_user(user_id):
    """載入該 user 的 pending reminders。"""
    return [r for r in reminders_load_pending_all() if r["user_id"] == user_id]


def reminders_create(user_id, text, fire_at, local_id):
    """建一筆 pending reminder。fire_at 必須含時區。回 page_id 或 None。"""
    db_id = get_or_create_db("Reminders")
    client = _get_client()
    if not db_id or not client:
        return None
    try:
        # Notion date 接受 ISO 8601 with timezone offset
        iso = fire_at.isoformat() if fire_at.tzinfo else fire_at.isoformat() + "+08:00"
        page = client.pages.create(
            parent={"database_id": db_id},
            properties={
                "Name": {"title": [{"text": {"content": text}}]},
                "UserId": {"rich_text": [{"text": {"content": user_id}}]},
                "FireAt": {"date": {"start": iso}},
                "Status": {"select": {"name": "pending"}},
                "LocalId": {"number": int(local_id)},
            },
        )
        return page["id"]
    except Exception as e:
        print(f"[notion] reminders_create 失敗：{e}")
        return None


# ─────────────────────────────────────────────────────────
# 食材庫存：一筆食材 = 一個 page
# ─────────────────────────────────────────────────────────

def _prop_number(v):
    return {"number": v} if v is not None else None


def _prop_select(v):
    return {"select": {"name": v}} if v else None


def _prop_date(v):
    return {"date": {"start": v.isoformat()}} if v else None


def _read_number(props, name):
    return (props.get(name, {}) or {}).get("number")


def _read_formula_number(props, name):
    return ((props.get(name, {}) or {}).get("formula") or {}).get("number")


def _read_date(props, name):
    """回 ISO 字串(Notion 就是這樣存的)。沒填回 None。"""
    d = (props.get(name, {}) or {}).get("date") or {}
    return d.get("start") or None


def _read_title(props, name):
    blocks = (props.get(name, {}) or {}).get("title", []) or []
    return "".join(b.get("plain_text", "") for b in blocks)


def pantry_add(item):
    """寫入一筆食材。item 來自 kitchen.describe_item()，另可帶 expiry(date)。

    每個欄位都可能是 None（估不出克數、猜不出分類）—— None 的欄位直接不送，
    Notion 的 select 不接受 name=None，硬送會整筆失敗。
    """
    db_id = get_or_create_db("食材庫存")
    client = _get_client()
    if not db_id or not client:
        return None

    per_100g = item.get("per_100g") or {}
    candidates = {
        "名稱": {"title": [{"text": {"content": item["name"]}}]},
        "數量": _prop_number(item.get("qty")),
        "單位": _prop_select(item.get("unit")),
        "購買日": _prop_date(item.get("bought")),
        "到期日": _prop_date(item.get("expiry")),
        "存放位置": _prop_select(item.get("storage")),
        "分類": _prop_select(item.get("category")),
        "重量克": _prop_number(item.get("grams")),
        "熱量": _prop_number(per_100g.get("kcal")),
        "蛋白質": _prop_number(per_100g.get("protein")),
        "碳水": _prop_number(per_100g.get("carb")),
        "脂肪": _prop_number(per_100g.get("fat")),
        "營養為粗估": {"checkbox": bool(item.get("approximate", True))},
        "狀態": _prop_select("在庫"),
        # 分得出哪些是發票匯入、哪些是手動加的 —— 之後要重跑或清掉
        # 某一批時才有得篩
        "來源": _prop_select(item.get("source")),
    }
    props = {k: v for k, v in candidates.items() if v is not None}

    try:
        page = client.pages.create(parent={"database_id": db_id}, properties=props)
        return page["id"]
    except Exception as e:
        print(f"[notion] pantry_add 失敗 {item.get('name')}：{e}")
        return None


def pantry_load(status="在庫", limit=1000):
    """載入庫存。回 list of dict {page_id, name, qty, unit, days_left, category}。

    必須分頁：Notion 單頁上限是 100，而在庫已經超過 1,100 筆（載具發票
    每次同步都會新增，沒人按「已用掉」的就一直留著）。原本只查一次就回，
    等於從 8% 的樣本裡挑「快過期」——不會報錯，庫存只是靜靜變小。

    這跟 transactions_load 當初被修掉的是同一個 bug。修在一處、另一處
    照舊，正是它能活這麼久的原因。

    limit 是安全閥：庫存長到上萬筆時不該把整個資料庫拉進記憶體。
    """
    db_id = get_or_create_db("食材庫存")
    client = _get_client()
    if not db_id or not client:
        return []
    out = []
    cursor = None
    try:
        while len(out) < limit:
            kwargs = {
                "database_id": db_id,
                # 篩選條件每一頁都要帶 —— 少帶的話第二頁會把「用完」的混進來
                "filter": {"property": "狀態", "select": {"equals": status}},
                "page_size": min(limit - len(out), 100),
            }
            if cursor:
                kwargs["start_cursor"] = cursor
            res = client.databases.query(**kwargs)
            for r in res.get("results", []):
                props = r.get("properties", {}) or {}
                out.append({
                    "page_id": r["id"],
                    "name": _read_title(props, "名稱"),
                    "qty": _read_number(props, "數量"),
                    "unit": _read_select(props, "單位"),
                    "category": _read_select(props, "分類"),
                    "grams": _read_number(props, "重量克"),
                    "days_left": _read_formula_number(props, "剩餘天數"),
                    # 匯入腳本靠 (名稱, 購買日) 去重 —— 少了這個,重跑會寫出兩份
                    "bought": _read_date(props, "購買日"),
                    "source": _read_select(props, "來源"),
                })
            if not res.get("has_more"):
                break
            cursor = res.get("next_cursor")
            if not cursor:
                break
        return out
    except Exception as e:
        # 已經撈到的先回去，總比整個變空好
        print(f"[notion] pantry_load 失敗（已取得 {len(out)} 筆）：{e}")
        return out


# ─────────────────────────────────────────────────────────
# 交易明細：一筆交易 = 一個 page，靠 Fingerprint 去重
# ─────────────────────────────────────────────────────────

def transactions_existing_fingerprints(limit=400, source_names=None):
    """撈近期已存在的指紋集合。

    source_names：只撈這些「來源」顯示名稱的列。轉帳信一次補抓一年份，
    只看最近 400 筆會漏掉舊的、每次開機重寫一遍 —— 那條路要帶來源、limit 開大。
    用來源不用方向：你把房租那筆的方向改成支出，用方向篩就會漏掉、又被寫回來。

    一次撈起來在記憶體比對，而不是每筆交易各查一次 Notion ——
    一天幾十筆的話那是幾十次 API 往返，而且 Notion 有 3 req/s 限流。
    """
    db_id = get_or_create_db("交易明細")
    client = _get_client()
    if not db_id or not client:
        return set()

    if source_names:
        # 篩一個 Notion 上還不存在的 select 選項會直接 400（第一次部署時「📧 國泰轉帳」
        # 還沒有任何一列用過）→ 整批被當成「讀不到指紋」放棄。只留已存在的選項；
        # 一個都不存在 = 還沒有任何一列是這些來源，空集合就是正確答案。
        props = _retrieve_props(db_id, "交易明細")
        if props is None:
            return None
        existing = {o.get("name") for o in
                    ((props.get("來源") or {}).get("select") or {}).get("options", [])}
        source_names = [n for n in source_names if n in existing]
        if not source_names:
            return set()

    out = set()
    cursor = None
    try:
        while len(out) < limit:
            kwargs = {"database_id": db_id, "page_size": 100,
                      "sorts": [{"property": "日期", "direction": "descending"}]}
            if source_names:
                kwargs["filter"] = {"or": [{"property": "來源", "select": {"equals": n}}
                                           for n in source_names]}
            if cursor:
                kwargs["start_cursor"] = cursor
            res = client.databases.query(**kwargs)
            for r in res.get("results", []):
                props = r.get("properties", {}) or {}
                blocks = (props.get("Fingerprint", {}) or {}).get("rich_text", []) or []
                fp = "".join(b.get("plain_text", "") for b in blocks)
                if fp:
                    out.add(fp)
            if not res.get("has_more"):
                break
            cursor = res.get("next_cursor")
    except Exception as e:
        print(f"[notion] 讀取既有指紋失敗：{e}")
        # 回空集合會導致重複寫入，所以這裡回 None 讓呼叫端決定放棄
        return None
    return out


def transaction_add(txn):
    """寫入一筆交易。txn 是 parser 產出的 dict。"""
    db_id = get_or_create_db("交易明細")
    client = _get_client()
    if not db_id or not client:
        return None

    import spend_taxonomy
    import finance_report
    txn = spend_taxonomy.apply(txn)
    # 個人店家規則擋在這裡：國泰、載具、截圖等所有來源都吃得到（已有分攤類型的不動）
    txn = finance_report.apply_personal_rule(txn)
    title = txn.get("shop") or txn.get("category") or "消費"
    candidates = {
        "摘要": {"title": [{"text": {"content": title}}]},
        "日期": {"date": {"start": txn["date"]}},
        "金額": _prop_number(txn.get("amount")),
        # 沒給幣別就當台幣：手動記帳與既有資料都不會帶這欄
        "幣別": _prop_select(txn.get("currency") or "TWD"),
        "消費地區": _prop_select(txn.get("region")),
        "卡末四碼": ({"rich_text": [{"text": {"content": txn["card_last4"]}}]}
                     if txn.get("card_last4") else None),
        "方向": _prop_select(txn.get("direction")),
        # 正規化擋在這裡，所有來源（國泰、手動記帳、日後新 parser）一併受保護。
        # 沒帶類別就維持不寫這欄 —— 硬填「其他」會把「不知道」偽裝成「已分類」。
        "類別": (_prop_select(normalize_spend_category(txn["category"]))
                 if txn.get("category") else None),
        "商店": {"rich_text": [{"text": {"content": txn.get("shop") or ""}}]},
        "大類": _prop_select(txn.get("main_category")),
        "細項": _prop_select(txn.get("sub_category")),
        "狀態": _prop_select(txn.get("status")),
        "來源": _prop_select(sources.txn_display(txn.get("source"), txn.get("channel"))),
        "記錄人": (_rich(txn.get("recorder") or (
            sources.AUTO_RECORDER if sources.is_auto(txn.get("source"))
            else sources.owner_name())) if txn.get("source") else None),
        # 沒帶就不寫這兩欄 —— 國泰同步走的是同一個函式，硬填「個人」
        # 會把「這個來源沒有分攤概念」偽裝成「已經判斷過是個人」。
        "分攤類型": _prop_select(txn.get("split_type")),
        "算共同": {"checkbox": True} if txn.get("split_type") == "共同" else None,
        "算個人": {"checkbox": True} if txn.get("split_type") == "個人" else None,
        "原始總額": _prop_number(txn.get("total")),
        "Fingerprint": {"rich_text": [{"text": {"content": txn["fingerprint"]}}]},
        "明細": _rich(txn["items"]) if txn.get("items") else None,
        "發票資料": _rich(txn["invoice_data"]) if txn.get("invoice_data") else None,
        "發票號碼": _rich(txn["invoice_no"]) if txn.get("invoice_no") else None,
    }
    import payment_label
    _pay = payment_label.label(
        sources.txn_display(txn.get("source"), txn.get("channel")) if txn.get("source") else "",
        txn.get("card_last4") or "", txn.get("invoice_no") or "", txn.get("recorder") or "")
    candidates["付款／載具"] = _rich(_pay) if _pay else None
    if txn.get("mail_url"):
        candidates["原信連結"] = {"url": txn["mail_url"]}
    props = {k: v for k, v in candidates.items() if v is not None}

    try:
        page = client.pages.create(parent={"database_id": db_id}, properties=props)
    except Exception as e:
        print(f"[notion] transaction_add 失敗 {txn.get('fingerprint')}：{e}")
        return None
    # 共同的那筆同步一份到共同帳本。放在這個唯一的寫入關卡，國泰同步
    # （全聯自動共同）、私訊記一筆、表單三條路就都涵蓋到了。
    # 同步失敗不影響這筆本身已經寫好。
    try:
        import couple_ledger
        couple_ledger.mirror_txn(txn)
    except Exception as e:
        print(f"[notion] 共同帳本同步失敗（非致命）：{e}")
    return page["id"]


def couple_add(entry):
    """共同帳本寫一筆。entry: date/item/total/kind/payer/payer_id/category/source。
    成功回 page_id，失敗回 None。"""
    db_id = get_or_create_db("共同帳本")
    client = _get_client()
    if not db_id or not client:
        return None

    def _text(v):
        return {"rich_text": [{"text": {"content": v or ""}}]}

    props = {
        "摘要": {"title": [{"text": {"content": entry.get("item") or "未命名"}}]},
        "日期": {"date": {"start": entry["date"]}},
        "金額": _prop_number(entry.get("total")),
        "類型": _prop_select(entry.get("kind")),
        "付款人": _text(entry.get("payer")),
        "付款人ID": _text(entry.get("payer_id")),
        "類別": (_prop_select(normalize_spend_category(entry["category"]))
                 if entry.get("category") else None),
        "來源": _prop_select(sources.couple_display(entry.get("source") or "LINE")),
        "來源ID": _text(entry["source_id"]) if entry.get("source_id") else None,
        "記錄人": _text(entry["recorder"]) if entry.get("recorder") else None,
        "記錄人ID": _text(entry["recorder_id"]) if entry.get("recorder_id") else None,
        "算個人": {"checkbox": True} if entry.get("kind") == "個人" else None,
        "幫對方付": _prop_number(entry["helped"]) if entry.get("helped") else None,
    }
    props = {k: v for k, v in props.items() if v is not None}
    try:
        page = client.pages.create(parent={"database_id": db_id}, properties=props)
        return page["id"]
    except Exception as e:
        print(f"[notion] couple_add 失敗：{e}")
        return None


def _couple_row(page):
    props = page.get("properties", {}) or {}
    payer = _read_rich_text(props, "付款人")
    payer_id = _read_rich_text(props, "付款人ID")
    return {
        "page_id": page.get("id"),
        "date": (_read_date(props, "日期") or "")[:10],
        "item": _read_title(props, "摘要"),
        "total": _read_number(props, "金額"),
        "helped": _read_number(props, "幫對方付") or 0,
        "kind": _read_select(props, "類型") or "共同",
        "personal_box": bool((props.get("算個人") or {}).get("checkbox")),
        "payer": payer,
        "payer_id": payer_id,
        "category": _read_select(props, "類別"),
        "source": sources.couple_display(_read_select(props, "來源")),
        "source_raw": _read_select(props, "來源"),
        "recorder_raw": _read_rich_text(props, "記錄人"),
        "created_by": (page.get("created_by") or {}).get("id"),
        "source_id": _read_rich_text(props, "來源ID"),
        # 舊資料沒有記錄人 —— 那時只能自己記自己付的，付款人就是記錄人
        "recorder": _read_rich_text(props, "記錄人") or payer,
        "recorder_id": _read_rich_text(props, "記錄人ID") or payer_id,
    }


def _same_id(a, b):
    return (a or "").replace("-", "") == (b or "").replace("-", "")


def _page_in(page_id, db_name):
    """讀一頁並確認它屬於 db_name 那張表、沒被刪。不是就回 None。

    表單送來的 page_id 不能信：不檢查的話，拿財務中心任何一頁的 ID
    就能透過「改共同帳本」去改它。
    """
    client = _get_client()
    db_id = get_or_create_db(db_name)
    if not client or not page_id or not db_id:
        return None
    try:
        page = client.pages.retrieve(page_id=page_id)
    except Exception as e:
        print(f"[notion] 讀取 {db_name} 頁面失敗：{e}")
        return None
    parent = (page.get("parent") or {}).get("database_id")
    if page.get("archived") or not _same_id(parent, db_id):
        return None
    return page


def couple_get(page_id):
    """讀一筆共同帳本。不存在、已刪除、不是共同帳本的頁面回 None。"""
    page = _page_in(page_id, "共同帳本")
    return _couple_row(page) if page else None


def _rich(v):
    return {"rich_text": [{"text": {"content": v or ""}}]}


_COUPLE_FIELDS = {
    "item": ("摘要", lambda v: {"title": [{"text": {"content": v or "未命名"}}]}),
    "date": ("日期", lambda v: {"date": {"start": v}}),
    "total": ("金額", lambda v: _prop_number(v)),
    "kind": ("類型", lambda v: _prop_select(v)),
    "payer": ("付款人", _rich),
    "payer_id": ("付款人ID", _rich),
    "helped": ("幫對方付", lambda v: _prop_number(v or 0)),
    "category": ("類別", lambda v: _prop_select(normalize_spend_category(v)) if v else None),
}


def couple_update(page_id, fields):
    """改一筆共同帳本。fields 只帶要改的欄位（鍵同 _COUPLE_FIELDS）。"""
    client = _get_client()
    if not client or not page_id:
        return False
    props = {}
    for k, v in (fields or {}).items():
        if k in _COUPLE_FIELDS:
            name, conv = _COUPLE_FIELDS[k]
            val = conv(v)
            if val is not None:
                props[name] = val
    if fields and fields.get("kind"):
        props["算個人"] = {"checkbox": fields["kind"] == "個人"}
    if not props:
        return True
    try:
        client.pages.update(page_id=page_id, properties=props)
        return True
    except Exception as e:
        print(f"[notion] couple_update 失敗：{e}")
        return False


def couple_personal_pending(limit=50):
    """共同帳本「算個人」打勾了、但類型還不是個人的 —— 你剛在 Notion 勾的。"""
    db_id = get_or_create_db("共同帳本")
    client = _get_client()
    if not db_id or not client:
        return []
    res = client.databases.query(
        database_id=db_id, page_size=min(limit, 100),
        filter={"and": [
            {"property": "算個人", "checkbox": {"equals": True}},
            {"or": [
                {"property": "類型", "select": {"is_empty": True}},
                {"property": "類型", "select": {"does_not_equal": "個人"}},
            ]},
        ]})
    return [_couple_row(r) for r in res.get("results", [])]


def couple_set_personal_box(page_id, checked=True):
    """只改共同帳本的「算個人」勾勾（舊資料補勾用）。"""
    client = _get_client()
    if not client or not page_id:
        return False
    try:
        client.pages.update(page_id=page_id,
                            properties={"算個人": {"checkbox": bool(checked)}})
        return True
    except Exception as e:
        print(f"[notion] couple_set_personal_box 失敗：{e}")
        return False


def transaction_find_by_source(source_id):
    """共同帳本「來源ID」→ 交易明細那筆。來源ID 是 Fingerprint，
    Notion 手動新增的列沒有 Fingerprint，存的是頁面 ID。找不到回 None。"""
    db_id = get_or_create_db("交易明細")
    client = _get_client()
    if not db_id or not client or not source_id:
        return None
    try:
        res = client.databases.query(
            database_id=db_id, page_size=1,
            filter={"property": "Fingerprint", "rich_text": {"equals": source_id}})
        hits = res.get("results") or []
        if hits:
            return _txn_row(hits[0])
    except Exception as e:
        print(f"[notion] transaction_find_by_source 失敗：{e}")
        return None
    return transaction_get(source_id)


def couple_find_by_source(source_id):
    """自動同步過來的那筆在共同帳本的 page_id。沒有回 None。"""
    db_id = get_or_create_db("共同帳本")
    client = _get_client()
    if not db_id or not client or not source_id:
        return None
    try:
        res = client.databases.query(
            database_id=db_id, page_size=1,
            filter={"property": "來源ID", "rich_text": {"equals": source_id}})
        hits = res.get("results") or []
        return hits[0]["id"] if hits else None
    except Exception as e:
        print(f"[notion] couple_find_by_source 失敗：{e}")
        return None


def couple_log_add(entry):
    """寫一條異動紀錄。entry: at/action/actor/actor_id/entry_id/summary/detail。
    失敗只印 log —— 紀錄寫不進去，不該讓那次修改本身變成失敗。"""
    db_id = get_or_create_db("共同帳本紀錄")
    client = _get_client()
    if not db_id or not client:
        return None
    props = {
        "摘要": {"title": [{"text": {"content": (entry.get("summary") or "")[:200]}}]},
        "時間": {"date": {"start": entry["at"]}},
        "動作": _prop_select(entry.get("action")),
        "操作人": _rich(entry.get("actor")),
        "操作人ID": _rich(entry.get("actor_id")),
        "帳目ID": _rich(entry.get("entry_id")),
        # rich_text 單段上限 2000 字
        "內容": _rich((entry.get("detail") or "")[:1900]),
    }
    props = {k: v for k, v in props.items() if v is not None}
    try:
        return client.pages.create(parent={"database_id": db_id}, properties=props)["id"]
    except Exception as e:
        print(f"[notion] couple_log_add 失敗：{e}")
        return None


def couple_log_load(limit=20, entry_id=None):
    """異動紀錄（新到舊）。給 entry_id 就只看那一筆的。"""
    db_id = get_or_create_db("共同帳本紀錄")
    client = _get_client()
    if not db_id or not client:
        return []
    kwargs = {"database_id": db_id, "page_size": min(limit, 100),
              "sorts": [{"property": "時間", "direction": "descending"}]}
    if entry_id:
        kwargs["filter"] = {"property": "帳目ID", "rich_text": {"equals": entry_id}}
    try:
        res = client.databases.query(**kwargs)
    except Exception as e:
        print(f"[notion] couple_log_load 失敗：{e}")
        return []
    out = []
    for row in res.get("results", []):
        props = row.get("properties", {}) or {}
        out.append({
            "at": _read_date(props, "時間") or "",
            "action": _read_select(props, "動作"),
            "actor": _read_rich_text(props, "操作人"),
            "actor_id": _read_rich_text(props, "操作人ID"),
            "entry_id": _read_rich_text(props, "帳目ID"),
            "summary": _read_title(props, "摘要"),
            "detail": _read_rich_text(props, "內容"),
        })
    return out


def members_load():
    """記帳成員 → [{page_id, user_id, name, role}]。Notion 掛掉丟例外。"""
    db_id = get_or_create_db("記帳成員")
    client = _get_client()
    if not db_id or not client:
        return []
    res = client.databases.query(database_id=db_id, page_size=100)
    out = []
    for row in res.get("results", []):
        props = row.get("properties", {}) or {}
        uid = _read_rich_text(props, "使用者ID")
        if uid:
            out.append({"page_id": row.get("id"), "user_id": uid,
                        "name": _read_title(props, "名字"),
                        "role": _read_select(props, "角色") or "成員"})
    return out


def member_upsert(user_id, name=None, role=None, page_id=None):
    """新增或更新一位成員。有 page_id 改那列，沒有就新增。回 page_id，失敗 None。"""
    db_id = get_or_create_db("記帳成員")
    client = _get_client()
    if not db_id or not client or not user_id:
        return None
    props = {"使用者ID": _rich(user_id)}
    if name:
        props["名字"] = {"title": [{"text": {"content": name}}]}
    if role:
        props["角色"] = _prop_select(role)
    try:
        if page_id:
            client.pages.update(page_id=page_id, properties=props)
            return page_id
        props.setdefault("名字", {"title": [{"text": {"content": "（未知）"}}]})
        props.setdefault("角色", _prop_select("成員"))
        return client.pages.create(parent={"database_id": db_id}, properties=props)["id"]
    except Exception as e:
        print(f"[notion] member_upsert 失敗：{e}")
        return None


_creator_names = {}


def page_creator_name(user_id):
    """Notion 使用者 ID → 名字（在 Notion 手打的那筆是誰建的）。查不到回 ""。"""
    client = _get_client()
    if not client or not user_id:
        return ""
    if user_id not in _creator_names:
        try:
            u = client.users.retrieve(user_id=user_id)
            # bot 自己建的不算人；理論上不會走到（bot 寫入一定帶來源）
            _creator_names[user_id] = "" if u.get("type") == "bot" else (u.get("name") or "")
        except Exception as e:
            print(f"[notion] 查建立者失敗：{e}")
            _creator_names[user_id] = ""
    return _creator_names[user_id]


def transaction_set_origin(page_id, source_display, recorder):
    """補標交易明細的來源與記錄人（舊資料換新名稱用）。"""
    client = _get_client()
    if not client or not page_id:
        return False
    props = {"來源": _prop_select(source_display)}
    if recorder:
        props["記錄人"] = _rich(recorder)
    try:
        client.pages.update(page_id=page_id, properties=props)
        return True
    except Exception as e:
        print(f"[notion] transaction_set_origin 失敗：{e}")
        return False


def couple_set_origin(page_id, source_display, recorder=None):
    """補標共同帳本的來源（與 Notion 手打那筆的記錄人）。"""
    client = _get_client()
    if not client or not page_id:
        return False
    props = {"來源": _prop_select(source_display)}
    if recorder:
        props["記錄人"] = _rich(recorder)
    try:
        client.pages.update(page_id=page_id, properties=props)
        return True
    except Exception as e:
        print(f"[notion] couple_set_origin 失敗：{e}")
        return False


def transaction_get(page_id):
    """讀一筆交易明細（同 transactions_load 的形狀）。不是交易明細的頁面回 None。"""
    page = _page_in(page_id, "交易明細")
    return _txn_row(page) if page else None


def transaction_update(page_id, fields):
    """改一筆交易明細。fields: shop/date/amount/total/split_type/category。

    shop 同時寫進「摘要」和「商店」：transaction_add 兩欄都寫同一個值，
    讀的時候看的是商店 —— 只改摘要的話，畫面上會看不出有改。
    """
    client = _get_client()
    if not client or not page_id:
        return False
    f = fields or {}
    props = {}
    if "shop" in f:
        props["摘要"] = {"title": [{"text": {"content": f["shop"] or "消費"}}]}
        props["商店"] = _rich(f["shop"])
    if "date" in f:
        props["日期"] = {"date": {"start": f["date"]}}
    if "amount" in f:
        props["金額"] = _prop_number(f["amount"])
    if "total" in f:
        props["原始總額"] = _prop_number(f["total"])
    if "split_type" in f:
        props["分攤類型"] = _prop_select(f["split_type"])
        props["算共同"] = {"checkbox": f["split_type"] == "共同"}
        props["算個人"] = {"checkbox": f["split_type"] == "個人"}
    if f.get("category"):
        props["類別"] = _prop_select(normalize_spend_category(f["category"]))
    props = {k: v for k, v in props.items() if v is not None}
    if not props:
        return True
    try:
        client.pages.update(page_id=page_id, properties=props)
        return True
    except Exception as e:
        print(f"[notion] transaction_update 失敗：{e}")
        return False


def transaction_delete(page_id):
    """刪一筆交易明細（archived，Notion 垃圾桶 30 天內救得回來）。"""
    client = _get_client()
    if not client or not page_id:
        return False
    try:
        client.pages.update(page_id=page_id, archived=True)
        return True
    except Exception as e:
        print(f"[notion] transaction_delete 失敗：{e}")
        return False


def couple_load(limit=200, since=None, until=None):
    """撈共同帳本（新到舊）。Notion 掛掉丟例外，讓呼叫端決定怎麼跟人講。

    跟 transactions_load 一樣要分頁、篩選每頁都要重帶（理由見那邊）。
    """
    db_id = get_or_create_db("共同帳本")
    client = _get_client()
    if not db_id or not client:
        return []
    bounds = []
    if since:
        bounds.append({"property": "日期", "date": {"on_or_after": since}})
    if until:
        bounds.append({"property": "日期", "date": {"on_or_before": until}})

    out, cursor = [], None
    while len(out) < limit:
        kwargs = {
            "database_id": db_id,
            "sorts": [{"property": "日期", "direction": "descending"},
                      {"timestamp": "created_time", "direction": "descending"}],
            "page_size": min(limit - len(out), 100),
        }
        if len(bounds) == 1:
            kwargs["filter"] = bounds[0]
        elif bounds:
            kwargs["filter"] = {"and": bounds}
        if cursor:
            kwargs["start_cursor"] = cursor
        res = client.databases.query(**kwargs)
        out.extend(_couple_row(row) for row in res.get("results", []))
        if not res.get("has_more"):
            break
        cursor = res.get("next_cursor")
    return out


def transaction_set_split(page_id, split_type, amount=None, total=None):
    """改一筆交易的分攤類型。共同時一併寫「金額 = 我那半、原始總額 = 整筆」，
    跟私訊記一筆的共同同一套語意 —— 不改金額的話，本月支出會把整筆算成你的。"""
    client = _get_client()
    if not client or not page_id:
        return False
    props = {"分攤類型": _prop_select(split_type),
             "算共同": {"checkbox": split_type == "共同"},
             "算個人": {"checkbox": split_type == "個人"}}
    if amount is not None:
        props["金額"] = _prop_number(amount)
    if total is not None:
        props["原始總額"] = _prop_number(total)
    try:
        client.pages.update(page_id=page_id, properties=props)
        return True
    except Exception as e:
        print(f"[notion] transaction_set_split 失敗：{e}")
        return False


def couple_has_source(source_id):
    """共同帳本裡是否已有這個來源ID。查不到 Notion 時回 True ——
    寧可這次不同步（明天會再試），也不要重複寫入讓結算多算一筆。"""
    db_id = get_or_create_db("共同帳本")
    client = _get_client()
    if not db_id or not client or not source_id:
        return True
    try:
        res = client.databases.query(
            database_id=db_id, page_size=1,
            filter={"property": "來源ID", "rich_text": {"equals": source_id}})
        return bool(res.get("results"))
    except Exception as e:
        print(f"[notion] couple_has_source 失敗：{e}")
        return True


def couple_update_source_id(page_id, source_id):
    """共同帳本那列寫上來源ID（連到交易明細那筆的 Fingerprint）。成功回 True。"""
    client = _get_client()
    if not client or not page_id or not source_id:
        return False
    try:
        client.pages.update(page_id=page_id, properties={"來源ID": _rich(source_id)})
        return True
    except Exception as e:
        print(f"[notion] couple_update_source_id 失敗：{e}")
        return False


def couple_db_url():
    """共同帳本在 Notion 的網址，給群組按鈕卡用。拿不到回空字串。"""
    db_id = get_or_create_db("共同帳本")
    return f"https://www.notion.so/{db_id.replace('-', '')}" if db_id else ""


def couple_delete(page_id):
    """撤銷一筆（archived，Notion 垃圾桶 30 天內救得回來）。"""
    client = _get_client()
    if not client or not page_id:
        return False
    try:
        client.pages.update(page_id=page_id, archived=True)
        return True
    except Exception as e:
        print(f"[notion] couple_delete 失敗：{e}")
        return False


def starting_holdings_load():
    """讀「起始庫存」表 —— 持倉計算的輸入。只讀不寫。

    基準日缺的列直接跳過:基準日決定哪些成交要跳過(快照日以前的已經含在
    庫存裡),猜一個日期就是少算或雙重計算,而且錯得無聲無息。
    寧可少一列,也不要生一個看起來正常的錯數字。

    Notion 掛掉回 [] 不丟例外 —— 每日排程不該因為讀不到設定就整個進
    error listener,退回成交累加就好。
    """
    db_id = get_or_create_db("起始庫存")
    client = _get_client()
    if not db_id or not client:
        return []

    try:
        res = client.databases.query(database_id=db_id, page_size=100)
    except Exception as e:
        print(f"[notion] 起始庫存讀取失敗：{e}")
        return []

    out = []
    for row in res.get("results", []):
        props = row.get("properties", {}) or {}
        ticker = _read_title(props, "代號").strip()
        shares = _read_number(props, "股數")
        asof = ((props.get("基準日", {}) or {}).get("date") or {}).get("start")
        if not ticker or not shares or shares <= 0 or not asof:
            continue
        # 市場沒填就用代號推 —— 手打漏一欄很正常,不要整列丟掉。
        # guess_market 認得 AU9901(臺銀金)是台幣計價。
        out.append({
            "ticker": ticker,
            "market": _read_select(props, "市場") or holdings.guess_market(ticker),
            "shares": int(shares),
            "avg_cost": _read_number(props, "平均成本"),
            "asof": asof[:10],
        })
    return out


def _txn_row(r):
    props = r.get("properties", {}) or {}
    date_obj = (props.get("日期", {}) or {}).get("date") or {}
    return {
        "date": (date_obj.get("start") or "")[:10],
        "amount": _read_number(props, "金額"),
        # 遷移前的資料沒有幣別欄，一律當台幣（那時只有國泰這個來源）
        "currency": _read_select(props, "幣別") or "TWD",
        "region": _read_select(props, "消費地區"),
        "category": _read_select(props, "類別"),
        "shop": _read_rich_text(props, "商店"),
        "direction": _read_select(props, "方向") or "支出",
        "status": _read_select(props, "狀態"),
        # 沒讀這欄就分不出手動記帳與自動同步 —— transaction_add
        # 一直有寫進去，讀不回來只會安靜地得到 None。
        # Notion 上是顯示名稱，換回內部值（"手動"/"國泰消費彙整"…）給統計用
        "source": sources.txn_internal(_read_select(props, "來源")),
        "source_raw": _read_select(props, "來源"),
        "channel": sources.txn_channel(_read_select(props, "來源")),
        "recorder": _read_rich_text(props, "記錄人"),
        "created_by": (r.get("created_by") or {}).get("id"),
        # 遷移前的資料沒有這兩欄。國泰同步的本來就是自己刷的，
        # 一律當個人；原始總額回退成金額 —— 個人消費兩者相等。
        # 沒有這兩條 fallback，所有統計都得特判 None。
        "split_type": _read_select(props, "分攤類型") or "個人",
        # 共同帳本同步靠它去重（couple_ledger.mirror_txn）
        "fingerprint": _read_rich_text(props, "Fingerprint"),
        "invoice_no": _read_rich_text(props, "發票號碼"),
        "items": _read_rich_text(props, "明細"),
        "invoice_data": _read_rich_text(props, "發票資料"),
        "invoice_action": _read_select(props, "發票處理"),
        "invoice_ok": bool((props.get("發票正確") or {}).get("checkbox")),
        "dup_flag": bool((props.get("重複待確認") or {}).get("checkbox")),
        # 「幫他人付 已收到錢／未收到錢」：有值就不算自己的支出（finance_report._is_spending）
        "exception": _read_select(props, "例外處理"),
        # 下面三個給「標成共同」用（couple_ledger.rescan / 整理共同）：
        # split_type 對空值有預設「個人」，分不出「沒標過」跟「標了個人」
        "page_id": r.get("id"),
        "split_raw": _read_select(props, "分攤類型"),
        "shared_box": bool((props.get("算共同") or {}).get("checkbox")),
        "personal_box": bool((props.get("算個人") or {}).get("checkbox")),
        "total_set": _read_number(props, "原始總額") is not None,
        "total": (_read_number(props, "原始總額")
                  if _read_number(props, "原始總額") is not None
                  else _read_number(props, "金額")),
    }


def transactions_checked_pending(limit=50):
    """「算共同」打勾了、但分攤類型還不是共同的 —— 也就是你剛在 Notion 勾的。

    處理完分攤類型就變成共同，下一輪自然不會再撈到，所以這支查詢本身就是
    去重的第一道；第二道是 mirror_txn 用 Fingerprint 查共同帳本有沒有這筆。
    Notion 掛掉丟例外，讓排程印 log。
    """
    db_id = get_or_create_db("交易明細")
    client = _get_client()
    if not db_id or not client:
        return []
    res = client.databases.query(
        database_id=db_id, page_size=min(limit, 100),
        filter={"and": [
            {"property": "算共同", "checkbox": {"equals": True}},
            {"or": [
                {"property": "分攤類型", "select": {"is_empty": True}},
                {"property": "分攤類型", "select": {"does_not_equal": "共同"}},
            ]},
        ]})
    return [_txn_row(r) for r in res.get("results", [])]


def _rich_or_clear(v):
    # 空字串的 text 物件 Notion 會拒收；要清空得給空陣列
    return _rich(v) if v else {"rich_text": []}


def transaction_attach_invoice(page_id, invoice_no, items, data=None, clear_action=False):
    """把載具發票的號碼、品項、原始資料補進那筆（einvoice_ledger）。

    值給 None 就是清空那欄 —— 發票改掛別筆時，原本這筆要整個拿乾淨。
    clear_action：順便把「發票處理」選單清掉（人工確認處理完）。
    """
    client = _get_client()
    if not client or not page_id:
        return False
    props = {"發票號碼": _rich_or_clear(invoice_no), "明細": _rich_or_clear(items),
             "發票資料": _rich_or_clear(data)}
    if clear_action:
        props["發票處理"] = {"select": None}
        props["發票正確"] = {"checkbox": False}
    try:
        import payment_label
        cur = client.pages.retrieve(page_id=page_id)["properties"]
        cur["發票號碼"] = {"rich_text": [{"plain_text": invoice_no or ""}]}
        props["付款／載具"] = payment_label.rich(payment_label.from_props(cur))
    except Exception as e:
        print(f"[notion] 付款／載具重算失敗（非致命）：{e}")
    try:
        client.pages.update(page_id=page_id, properties=props)
        return True
    except Exception as e:
        print(f"[notion] transaction_attach_invoice 失敗：{e}")
        return False


def transaction_set_duplicate(page_id, flag):
    """勾／取消「重複待確認」（einvoice_ledger.dedup）。"""
    client = _get_client()
    if not client or not page_id:
        return False
    try:
        client.pages.update(page_id=page_id, properties={"重複待確認": {"checkbox": bool(flag)}})
        return True
    except Exception as e:
        print(f"[notion] transaction_set_duplicate 失敗：{e}")
        return False


def transaction_clear_invoice_action(page_id):
    client = _get_client()
    if not client or not page_id:
        return False
    try:
        client.pages.update(page_id=page_id, properties={"發票處理": {"select": None},
                                                         "發票正確": {"checkbox": False}})
        return True
    except Exception as e:
        print(f"[notion] transaction_clear_invoice_action 失敗：{e}")
        return False


def transactions_invoice_review(limit=50):
    """「發票處理」有選東西的帳 —— 等著 einvoice_ledger.review 處理。"""
    db_id = get_or_create_db("交易明細")
    client = _get_client()
    if not db_id or not client:
        return []
    res = client.databases.query(
        database_id=db_id, page_size=min(limit, 100),
        filter={"or": [{"property": "發票處理", "select": {"is_not_empty": True}},
                       {"property": "發票正確", "checkbox": {"equals": True}}]})
    return [_txn_row(r) for r in res.get("results", [])]


def transactions_personal_pending(limit=50):
    """「算個人」打勾了、但分攤類型還不是個人的 —— 你剛在 Notion 勾的。"""
    db_id = get_or_create_db("交易明細")
    client = _get_client()
    if not db_id or not client:
        return []
    res = client.databases.query(
        database_id=db_id, page_size=min(limit, 100),
        filter={"and": [
            {"property": "算個人", "checkbox": {"equals": True}},
            {"or": [
                {"property": "分攤類型", "select": {"is_empty": True}},
                {"property": "分攤類型", "select": {"does_not_equal": "個人"}},
            ]},
        ]})
    return [_txn_row(r) for r in res.get("results", [])]


def transaction_set_personal_box(page_id, checked=True):
    """只改「算個人」勾勾（舊資料補勾用）。"""
    client = _get_client()
    if not client or not page_id:
        return False
    try:
        client.pages.update(page_id=page_id,
                            properties={"算個人": {"checkbox": bool(checked)}})
        return True
    except Exception as e:
        print(f"[notion] transaction_set_personal_box 失敗：{e}")
        return False


def transaction_set_shared_box(page_id, checked=True):
    """只改「算共同」勾勾（舊資料補勾用）。"""
    client = _get_client()
    if not client or not page_id:
        return False
    try:
        client.pages.update(page_id=page_id,
                            properties={"算共同": {"checkbox": bool(checked)}})
        return True
    except Exception as e:
        print(f"[notion] transaction_set_shared_box 失敗：{e}")
        return False


# 「共同記帳 → 小螢交易明細」：女友的載具發票帳。不在 _SCHEMAS 裡 —— 表是在
# Notion 匯入建的，程式只讀她勾的「算共同／算個人」、寫回分攤類型，不負責建表。
# ID 不是機密（沒有 token 打不開），環境變數只是留給換表時用。
PARTNER_TXN_DB_ID = os.environ.get("PARTNER_TXN_DB_ID", "ce55917a941d4f7db32989cd71607eac")


def _partner_txn_row(r):
    props = r.get("properties", {}) or {}
    date_obj = (props.get("日期", {}) or {}).get("date") or {}
    return {
        "page_id": r.get("id"),
        "date": (date_obj.get("start") or "")[:10],
        "item": _read_title(props, "摘要"),
        "amount": _read_number(props, "金額"),
        "category": _read_select(props, "類別"),
        "direction": _read_select(props, "方向") or "支出",
        "split_raw": _read_select(props, "分攤類型"),
        "shared_box": bool((props.get("算共同") or {}).get("checkbox")),
        "personal_box": bool((props.get("算個人") or {}).get("checkbox")),
        # 同日同額也出現在我的交易明細：多半是我刷卡、發票進她載具，
        # 那筆由我這邊的交易明細負責進共同帳本，她這筆不能再記一次
        "maybe_dup": bool((props.get("可能跟仁和重複") or {}).get("checkbox")),
        "shop": _read_rich_text(props, "商店"),
        "invoice_no": _read_rich_text(props, "發票號碼"),
        # 欄位是在 Notion 手動加的（這張表不在 _SCHEMAS），沒有就當沒勾
        "dup_flag": bool((props.get("重複待確認") or {}).get("checkbox")),
    }


def partner_txns_load(limit=5000):
    """小螢交易明細整張撈回來（找重複用）。Notion 單頁 100 筆，靠 next_cursor 翻頁。"""
    client = _get_client()
    if not client or not PARTNER_TXN_DB_ID:
        return []
    out, cursor = [], None
    while len(out) < limit:
        kwargs = {"database_id": PARTNER_TXN_DB_ID, "page_size": 100}
        if cursor:
            kwargs["start_cursor"] = cursor
        res = client.databases.query(**kwargs)
        out.extend(_partner_txn_row(r) for r in res.get("results", []))
        if not res.get("has_more"):
            break
        cursor = res.get("next_cursor")
    return out


def partner_txn_set_duplicate(page_id, flag):
    """勾／取消小螢那筆的「重複待確認」（einvoice_ledger.dedup）。"""
    client = _get_client()
    if not client or not page_id:
        return False
    try:
        client.pages.update(page_id=page_id, properties={"重複待確認": {"checkbox": bool(flag)}})
        return True
    except Exception as e:
        print(f"[notion] partner_txn_set_duplicate 失敗：{e}")
        return False


def partner_txns_pending(limit=50):
    """小螢交易明細裡勾了「算共同」或「算個人」、但分攤類型還沒對上的。

    跟 transactions_checked_pending 同一個道理：處理完分攤類型就對上了，
    下一輪不會再撈到。Notion 掛掉丟例外，讓呼叫端印 log。
    個人、共同分兩次查：合成一個篩選會變三層巢狀，Notion 只收兩層。
    """
    client = _get_client()
    if not client or not PARTNER_TXN_DB_ID:
        return []
    out, seen = [], set()
    for box, value in (("算個人", "個人"), ("算共同", "共同")):
        res = client.databases.query(
            database_id=PARTNER_TXN_DB_ID, page_size=min(limit, 100),
            filter={"and": [
                {"property": box, "checkbox": {"equals": True}},
                {"or": [
                    {"property": "分攤類型", "select": {"is_empty": True}},
                    {"property": "分攤類型", "select": {"does_not_equal": value}},
                ]},
            ]})
        for r in res.get("results", []):
            if r.get("id") not in seen:      # 兩格都勾的會兩邊都撈到
                seen.add(r.get("id"))
                out.append(_partner_txn_row(r))
    return out


def partner_txn_set_split(page_id, split_type):
    """改小螢那筆的分攤類型，兩個勾勾跟著對齊。金額不動 —— 她的表一律存整筆。"""
    client = _get_client()
    if not client or not page_id:
        return False
    try:
        client.pages.update(page_id=page_id, properties={
            "分攤類型": _prop_select(split_type),
            "算共同": {"checkbox": split_type == "共同"},
            "算個人": {"checkbox": split_type == "個人"}})
        return True
    except Exception as e:
        print(f"[notion] partner_txn_set_split 失敗：{e}")
        return False


def transactions_load(limit=200, since=None, until=None):
    """撈交易明細（新到舊）。回 list of dict，欄位名對齊 finance_report。

    要真的撈到 limit 筆就必須分頁：Notion 單頁上限是 100，超過得用
    next_cursor 續撈。原本只查一次就回，limit 傳 200 也只拿得到 100 筆 ——
    而且不會報錯，本月支出只是靜靜變小，看起來就像那個月比較省。

    since（ISO 日期字串）讓 Notion 幫忙篩，而不是撈一堆回來在 Python
    端丟掉。「這個月花多少」問的是一段期間，用「最近 N 筆」去逼近它
    只在「N 大於那個月的筆數」時才碰巧正確 —— 而那個前提會隨著記帳
    變勤快而失效，失效時不報錯，只是金額變小。

    until（ISO 日期字串）是另一端。查「上個月」時非有不可：資料是
    新到舊排序，上個月排在後面，只給 since 的話 limit 會在撈到它之前
    就把新資料填滿 —— 於是上個月看起來沒花多少錢。

    limit 在有 since 時仍然是安全閥：since 給了很早的日期也不會把整個
    資料庫拖下來。
    """
    db_id = get_or_create_db("交易明細")
    client = _get_client()
    if not db_id or not client:
        return []
    out = []
    cursor = None
    try:
        while len(out) < limit:
            kwargs = {
                "database_id": db_id,
                "sorts": [{"property": "日期", "direction": "descending"}],
                "page_size": min(limit - len(out), 100),
            }
            # 篩選條件每一頁都要重新帶上 —— 少帶的話第二頁會把更早的
            # 資料混進來，而且看起來只是「那個月比較多筆」。
            bounds = []
            if since:
                bounds.append({"property": "日期",
                               "date": {"on_or_after": since}})
            if until:
                bounds.append({"property": "日期",
                               "date": {"on_or_before": until}})
            if len(bounds) == 1:
                kwargs["filter"] = bounds[0]
            elif bounds:
                kwargs["filter"] = {"and": bounds}
            if cursor:
                kwargs["start_cursor"] = cursor
            res = client.databases.query(**kwargs)
            out.extend(_txn_row(r) for r in res.get("results", []))
            if not res.get("has_more"):
                break
            cursor = res.get("next_cursor")
            if not cursor:
                break
        return out
    except Exception as e:
        # 已經撈到的先回去，總比整個變空好 —— 半個月的資料還是能算
        print(f"[notion] transactions_load 失敗（已取得 {len(out)} 筆）：{e}")
        return out


def transactions_load_month(month, limit=1000):
    """撈某一個月的交易。month 格式 YYYY-MM。

    兩端都夾住，不是只給起點：資料新到舊排序，查上個月時只給起點的話
    limit 會先被這個月的新資料填滿，上個月於是看起來沒花多少錢 ——
    不報錯，只是數字變小。

    limit 預設 1000 而不是 200：一個月的筆數會隨著記帳變勤快而長，
    而這支函式的用途全都是「這個月總共花多少」，少一筆就是錯的。
    """
    last_day = calendar.monthrange(int(month[:4]), int(month[5:7]))[1]
    return transactions_load(limit=limit,
                             since=f"{month}-01",
                             until=f"{month}-{last_day:02d}")

def card_statements_load():
    db_id = get_or_create_db("信用卡帳單")
    client = _get_client()
    if not db_id or not client:
        return []
    try:
        res = client.databases.query(database_id=db_id, page_size=20)
        out = []
        for r in res.get("results", []):
            props = r.get("properties", {}) or {}
            due = (props.get("繳款截止日", {}) or {}).get("date") or {}
            out.append({
                "period": _read_title(props, "期別"),
                "due": (due.get("start") or "")[:10],
                "amount": _read_number(props, "應繳總額"),
                "minimum": _read_number(props, "最低應繳"),
                "status": _read_select(props, "狀態"),
            })
        return out
    except Exception as e:
        print(f"[notion] card_statements_load 失敗：{e}")
        return []


def networth_load(limit=30):
    """撈淨值快照，舊到新。

    必須指定排序：Notion 不給 sorts 時的順序未定義，畫成折線圖會是
    一團亂麻，而且看起來只像「淨值波動很大」，不像程式有問題。
    「日期」是 title（YYYY-MM-DD 字串），字典序剛好等於時間序。
    """
    db_id = get_or_create_db("淨值快照")
    client = _get_client()
    if not db_id or not client:
        return []
    try:
        res = client.databases.query(
            database_id=db_id,
            sorts=[{"property": "日期", "direction": "ascending"}],
            page_size=limit,
        )
        out = []
        for r in res.get("results", []):
            props = r.get("properties", {}) or {}
            out.append({
                "date": _read_title(props, "日期"),
                "cash": _read_number(props, "現金"),
                "stock": _read_number(props, "股票市值"),
                "card_due": _read_number(props, "信用卡未繳"),
                "net": _read_number(props, "淨值"),
            })
        return out
    except Exception as e:
        print(f"[notion] networth_load 失敗：{e}")
        return []


def holdings_sync(rows):
    """把持倉寫進 Notion。以「代號」為鍵 upsert。

    用 update 而非砍掉重建：重建會讓 page id 每天變，
    使用者在 Notion 對某檔加的註解與連結就全沒了。
    回 (更新數, 新增數)。
    """
    db_id = get_or_create_db("持倉")
    client = _get_client()
    if not db_id or not client:
        return 0, 0

    existing = {}
    existing_market = {}
    try:
        res = client.databases.query(database_id=db_id, page_size=100)
        for r in res.get("results", []):
            props0 = r.get("properties", {}) or {}
            code = _read_title(props0, "代號")
            if code:
                existing[code] = r["id"]
                existing_market[code] = ((props0.get("市場") or {}).get("select") or {}).get("name")
    except Exception as e:
        print(f"[notion] 讀取既有持倉失敗：{e}")
        return 0, 0

    now = datetime.now().astimezone().isoformat()
    updated = created = 0

    for row in rows:
        code = row.get("ticker")
        if not code:
            continue
        market_value = None
        if row.get("current") is not None and row.get("shares") is not None:
            market_value = row["shares"] * row["current"]

        candidates = {
            "名稱": {"rich_text": [{"text": {"content": row.get("display") or ""}}]},
            "市場": _prop_select("US" if row.get("is_us") else "TW"),
            "股數": _prop_number(row.get("shares")),
            "平均成本": _prop_number(row.get("avg")),
            "現價": _prop_number(row.get("current")),
            "市值": _prop_number(market_value),
            "未實現損益": _prop_number(row.get("pnl")),
            # Notion 的 percent 格式是「1 = 100%」，所以要除以 100
            "報酬率": _prop_number(row["pnl_pct"] / 100 if row.get("pnl_pct") is not None else None),
            "更新時間": {"date": {"start": now}},
        }
        props = {k: v for k, v in candidates.items() if v is not None}

        try:
            if code in existing:
                client.pages.update(page_id=existing[code], properties=props)
                updated += 1
            else:
                props["代號"] = {"title": [{"text": {"content": code}}]}
                client.pages.create(parent={"database_id": db_id}, properties=props)
                created += 1
        except Exception as e:
            print(f"[notion] 持倉寫入失敗 {code}：{e}")

    # 賣光的股票不會出現在 rows，舊列就一直留著賣之前的股數（2026-12-02 00631L 11/30 全賣還顯示 2000 股）。
    # 歸零不刪（保留頁面上的註解）；只處理這次有資料的市場，免得某個市場的信沒抓到就整批歸零。
    seen = {r.get("ticker") for r in rows if r.get("ticker")}
    markets = {"US" if r.get("is_us") else "TW" for r in rows if r.get("ticker")}
    for code, page_id in existing.items():
        if code in seen or existing_market.get(code) not in markets:
            continue
        try:
            client.pages.update(page_id=page_id, properties={
                "股數": {"number": 0}, "市值": {"number": 0}, "未實現損益": {"number": 0},
                "更新時間": {"date": {"start": now}},
            })
            updated += 1
        except Exception as e:
            print(f"[notion] 持倉歸零失敗 {code}：{e}")

    return updated, created


def holdings_load(limit=100):
    """讀回持倉。回 list of dict，欄位名對齊 holdings_sync 的輸入。

    原本只有 holdings_sync 能寫、沒有東西讀得回來 —— 每日推播是直接從
    Gmail 重算的，所以一直沒人發現這個缺口。Dashboard 需要它。

    報酬率在 Notion 存成 percent 格式（1 = 100%），這裡乘回 100 還原成
    人看的數字，跟 holdings_sync 寫入時除以 100 對稱。
    """
    db_id = get_or_create_db("持倉")
    client = _get_client()
    if not db_id or not client:
        return []
    try:
        res = client.databases.query(database_id=db_id, page_size=limit)
        out = []
        for r in res.get("results", []):
            props = r.get("properties", {}) or {}
            pct = _read_number(props, "報酬率")
            out.append({
                "ticker": _read_title(props, "代號"),
                "display": _read_rich_text(props, "名稱"),
                "market": _read_select(props, "市場"),
                "shares": _read_number(props, "股數"),
                "avg": _read_number(props, "平均成本"),
                "current": _read_number(props, "現價"),
                "value": _read_number(props, "市值"),
                "pnl": _read_number(props, "未實現損益"),
                "pnl_pct": pct * 100 if pct is not None else None,
            })
        # 市值大的排前面；沒市值的沉到最後而不是被當成 0 混在中間
        out.sort(key=lambda r: (r["value"] is None, -(r["value"] or 0)))
        return out
    except Exception as e:
        print(f"[notion] holdings_load 失敗：{e}")
        return []


def account_balance_upsert(name, bank, kind, currency, last4, balance, twd, asof):
    """帳戶表一個帳戶一列（用名稱認），餘額照對帳單覆寫。asof 是 date。

    回 "updated"／"created"／"same"（同一期已寫過）／None（失敗）。
    """
    db_id = get_or_create_db("帳戶")
    client = _get_client()
    if not db_id or not client:
        return None
    props = {
        "銀行": _rich(bank),
        "類型": _prop_select(kind),
        "幣別": _prop_select(currency),
        "末四碼": _rich(last4),
        "目前餘額": _prop_number(balance),
        "折合台幣": _prop_number(twd),
        "歸屬Gmail": _prop_select("renhezheng44"),
        "餘額更新時間": _prop_date(asof),
    }
    props = {k: v for k, v in props.items() if v is not None}
    try:
        res = client.databases.query(
            database_id=db_id,
            filter={"property": "名稱", "title": {"equals": name}},
            page_size=1,
        )
        hit = (res.get("results") or [None])[0]
        if hit:
            old = hit.get("properties") or {}
            same = (_read_date(old, "餘額更新時間") or "")[:10] == asof.isoformat()                 and _read_number(old, "目前餘額") == balance                 and _read_number(old, "折合台幣") == twd
            if same:
                return "same"
            client.pages.update(page_id=hit["id"], properties=props)
            return "updated"
        props["名稱"] = {"title": [{"text": {"content": name}}]}
        client.pages.create(parent={"database_id": db_id}, properties=props)
        return "created"
    except Exception as e:
        print(f"[notion] account_balance_upsert 失敗：{e}")
        return None


def networth_upsert(day, cash=None, stock=None, card_due=None, net=None):
    """一天一筆淨值快照，同一天重跑會覆寫而非新增。"""
    db_id = get_or_create_db("淨值快照")
    client = _get_client()
    if not db_id or not client:
        return None

    candidates = {
        "現金": _prop_number(cash),
        "股票市值": _prop_number(stock),
        "信用卡未繳": _prop_number(card_due),
        "淨值": _prop_number(net),
    }
    props = {k: v for k, v in candidates.items() if v is not None}

    try:
        res = client.databases.query(
            database_id=db_id,
            filter={"property": "日期", "title": {"equals": day}},
            page_size=1,
        )
        hit = (res.get("results") or [None])[0]
        if hit:
            client.pages.update(page_id=hit["id"], properties=props)
            return hit["id"]
        props["日期"] = {"title": [{"text": {"content": day}}]}
        page = client.pages.create(parent={"database_id": db_id}, properties=props)
        return page["id"]
    except Exception as e:
        print(f"[notion] networth_upsert 失敗：{e}")
        return None


def _read_rich_text(props, name):
    blocks = (props.get(name, {}) or {}).get("rich_text", []) or []
    return "".join(b.get("plain_text", "") for b in blocks)


def shopping_load(only_pending=True):
    """採購清單。預設只回還沒買的。"""
    db_id = get_or_create_db("採購清單")
    client = _get_client()
    if not db_id or not client:
        return []
    try:
        kwargs = {"database_id": db_id, "page_size": 100}
        if only_pending:
            kwargs["filter"] = {"property": "已購買", "checkbox": {"equals": False}}
        res = client.databases.query(**kwargs)
        out = []
        for r in res.get("results", []):
            props = r.get("properties", {}) or {}
            out.append({
                "page_id": r["id"],
                "name": _read_title(props, "品名"),
                "qty": _read_number(props, "數量"),
                "category": _read_select(props, "分類"),
                "source": _read_select(props, "來源"),
            })
        return out
    except Exception as e:
        print(f"[notion] shopping_load 失敗：{e}")
        return []


def shopping_add(name, category=None, source="手動", qty=1):
    """加一筆採購項目。已存在同名未購買的就不重複加。"""
    db_id = get_or_create_db("採購清單")
    client = _get_client()
    if not db_id or not client:
        return None

    for row in shopping_load(only_pending=True):
        if row["name"] == name:
            return row["page_id"]      # 已經在清單上，不要長出第二筆

    candidates = {
        "品名": {"title": [{"text": {"content": name}}]},
        "數量": _prop_number(qty),
        "分類": _prop_select(category),
        "已購買": {"checkbox": False},
        "來源": _prop_select(source),
    }
    props = {k: v for k, v in candidates.items() if v is not None}
    try:
        page = client.pages.create(parent={"database_id": db_id}, properties=props)
        return page["id"]
    except Exception as e:
        print(f"[notion] shopping_add 失敗 {name}：{e}")
        return None


def shopping_mark_bought(page_id):
    client = _get_client()
    if not client:
        return False
    try:
        client.pages.update(page_id=page_id,
                            properties={"已購買": {"checkbox": True}})
        return True
    except Exception as e:
        print(f"[notion] shopping_mark_bought 失敗：{e}")
        return False


def _read_relation_ids(props, name):
    return [r.get("id") for r in (props.get(name, {}) or {}).get("relation", []) or []]


def recipes_load(pantry_rows=None):
    """載入食譜。回 list of dict {name, ingredients(名稱), minutes}。

    食材是 relation，只拿得到 page_id。用已載入的庫存在本地對照成名稱，
    避免對每道食譜的每樣食材各打一次 API（N+1）。
    對照不到的 id 直接略過 —— 那代表食材已被刪除。
    """
    db_id = get_or_create_db("食譜")
    client = _get_client()
    if not db_id or not client:
        return []

    id_to_name = {r["page_id"]: r["name"] for r in (pantry_rows or [])}

    try:
        res = client.databases.query(database_id=db_id, page_size=100)
        out = []
        for r in res.get("results", []):
            props = r.get("properties", {}) or {}
            ingredients = [id_to_name[i] for i in _read_relation_ids(props, "所需食材")
                           if i in id_to_name]
            out.append({
                "page_id": r["id"],
                "name": _read_title(props, "名稱"),
                "ingredients": ingredients,
                "minutes": _read_number(props, "烹調時間"),
            })
        return out
    except Exception as e:
        print(f"[notion] recipes_load 失敗：{e}")
        return []


def pantry_set_status(page_id, status):
    """狀態 in {在庫, 用完, 丟棄}。"""
    client = _get_client()
    if not client:
        return False
    try:
        client.pages.update(
            page_id=page_id,
            properties={"狀態": {"select": {"name": status}}},
        )
        return True
    except Exception as e:
        print(f"[notion] pantry_set_status 失敗：{e}")
        return False


def reminders_get_status(page_id):
    """回 pending／fired／cancelled；查不到回 None。"""
    client = _get_client()
    if not client:
        return None
    try:
        page = client.pages.retrieve(page_id=page_id)
        sel = ((page.get("properties") or {}).get("Status") or {}).get("select") or {}
        return sel.get("name")
    except Exception as e:
        print(f"[notion] reminders_get_status 失敗：{e}")
        return None


def reminders_set_status(page_id, status):
    """status in {pending, fired, cancelled}。"""
    client = _get_client()
    if not client:
        return False
    try:
        client.pages.update(
            page_id=page_id,
            properties={"Status": {"select": {"name": status}}},
        )
        return True
    except Exception as e:
        print(f"[notion] reminders_set_status 失敗：{e}")
        return False
