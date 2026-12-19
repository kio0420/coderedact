# coderedact（M1）

把程式碼裡的敏感文字換成中性佔位符，程式結構不變，再拿去問 AI 邏輯問題；AI 回覆後在本機用對照表還原。

規格來源：《程式碼去識別化系統 設計規格（修訂版）》。這一版只做 M1：L2（註解＋字串）、Python 和 JavaScript／TypeScript、只用詞庫偵測。

## 安裝

需要 Python 3.11 以上。

```bash
python -m venv .venv
. .venv/bin/activate          # Windows：.venv\Scripts\activate
pip install -e ".[dev]"
```

第一次執行時，`tree-sitter-language-pack` 會把 Python／JS／TS 的語法檔下載到使用者的快取資料夾，所以第一次需要網路，之後就不用了。

## 詞庫

repo 裡只放假詞範例（`lexicon/*.example.txt`）。把它們複製成真正的詞庫，再換成你自己的詞：

```bash
cp lexicon/en.example.txt lexicon/en.txt
cp lexicon/zh.example.txt lexicon/zh.txt
cp lexicon/allow.example.txt lexicon/allow.txt
cp lexicon/blocklist.example.txt lexicon/blocklist.txt
```

`lexicon/*.txt` 已列在 `.gitignore`，真實詞彙不會被提交。

- 每行一個詞，`#` 開頭是註解。可以在 Tab 後面寫等級：`explicit`（預設）、`suggestive`、`uncertain`。`uncertain` 不會替換，只列在報告裡。
- 英文、拼音、縮寫要整段相符才算命中：詞庫有 `ban` 時，`banner` 不會命中。複數、-ing 等詞形要逐一列出。
- 中文（含日文假名、韓文）在連續的字裡做子字串比對；正常詞被誤判時，把它加進 `allow.txt`。
- 比對前會做 NFKC 正規化和小寫化，所以 `Banana`、`banana`、`ｂａｎａｎａ` 共用一個代碼，各自用 `_V1`、`_V2` 區分寫法。

### blocklist（硬邊界）

命中 blocklist 時立刻中止，不寫出任何檔案，exit code 是 3，畫面上只列出位置，不印出命中的詞。

工具內建一份最小的 blocklist（`src/coderedact/data/blocklist_builtin.txt`），只放單獨出現就明確指向未成年人與性的詞，一律載入、不能關閉；你的 `lexicon/blocklist.txt` 會加在它上面。blocklist 也會檢查識別字（變數名、函式名），不套用 `allow.txt`。

## 使用

```bash
cp redact.toml.example redact.toml    # 選用；不放的話用預設路徑

coderedact scan src/                          # 只偵測：detections.json + report.md
coderedact redact src/ -o output/ -q "這段的邏輯有 bug 嗎？"
# 把 output/PROMPT.md 的內容貼給 AI
coderedact restore reply.md -m mapping.json   # AI 的回覆，印到畫面
coderedact restore output/ -m mapping.json -o restored/   # 輸出資料夾，還原成和原檔相同
coderedact check src/ -o output/ -m mapping.json          # 只跑驗證器
```

### 網頁介面

```bash
coderedact serve            # 自動開瀏覽器：http://127.0.0.1:8765/
coderedact serve --port 0 --no-browser
```

同一頁就能做完三步：貼上程式碼或選資料夾 → 複製 PROMPT.md 給 AI → 把 AI 的回覆貼回來換回原文。也可以上傳替換後的檔案，下載還原成和原檔相同的版本。

網頁只聽 127.0.0.1，不會對外開放；對照表只放在這個程式的記憶體裡，關掉就消失，要留著就按「下載 mapping.json」，下次再用「用之前存下來的 mapping.json」載入。別的網站沒辦法偷偷呼叫它：伺服器會檢查 Host，而且每個請求都要帶這一頁才有的 token。

常用選項：`--level L1|L2`、`--keep-length`、`--config redact.toml`、`--dry-run`。

`mapping.json` 和 `report.md` 預設寫在目前資料夾，不放進 `output/`，而且工具不允許你把它們指定到 `output/` 裡，因為 `output/` 是要拿去送出的。`mapping.json` 的權限是只有自己能讀。

exit code：0 成功、1 錯誤、2 驗證沒通過、3 命中 blocklist。

## 替換規則

| 位置 | 佔位符 | 說明 |
| --- | --- | --- |
| 註解 | `[REDACTED_COMMENT_007]` | 整段註解換掉，保留 `#`、`//`、`/* */`、`/**`，也保留換行數，行號不會變 |
| 字串 | `[TEXT_012]` | 只換命中的詞或片語，其他文字、跳脫字元、`%s`、`{name}`、`${x}` 都留著 |
| regex／樣式字串 | `RX_TEXT_012` | JS regex literal、`RegExp()`、`.match()`；Python `re.*`、`fnmatch`、`glob`；以及含 regex 特殊字元的字串 |

跳過、只寫進報告的位置：import 路徑、物件／字典的 key、`obj["…"]` 與 `getattr`、`__all__`、工具指令註解（`noqa`、`eslint`、`@ts-` 等）、高熵字串（雜湊、金鑰、base64），以及詞被 regex 語法拆開的樣式（例如 `ban(ana)?`）。

`--keep-length` 只作用於字串：Python 算 code point，JS／TS 算 UTF-16。原文比佔位符長時在後面補 `x`；原文比較短時整段填 `x`，這種位置只能用位置模式還原。

## 驗證

每個有替換的檔案在寫出前都要通過：

1. 重新 parse，不能多出 ERROR 節點。
2. AST 節點型別序列和原檔完全相同。
3. 每個樣式節點的 regex 特殊字元序列（未跳脫的 `[ ] ( ) { } . * + ? | ^ $` 和跳脫序列）和原檔相同。
4. 用剛產生的對照表做位置還原，結果和原檔 byte 完全相同。
5. 選用：`redact.toml` 的 `validate_cmd`（例如 `python -m py_compile {file}`）。

L2 沒通過會自動降級成 L1（只換註解）再驗一次，報告會寫出原因；L1 也沒通過就中止，不寫任何檔案。

## 檔案編碼

UTF-8（含 BOM）直接處理；其他編碼用 `charset-normalizer` 判斷，候選裡有 Big5 時優先用 cp950。輸出保持原編碼，解不回原 byte 的檔案會跳過並寫進報告。換行（LF／CRLF）照原樣保留。

## M1 還沒有的

- L3：識別字、URL、網域、檔名（M2）
- 本地 LLM 偵測 `--llm`（M3）
- HTML、JSON、Markdown、C#（M4）；這些檔案目前不會被複製到 `output/`，報告會列出
- 不支援的語言退回純文字模式

## 開發

```bash
pytest
```

測試只用假詞（banana、香蕉、kumquat），repo 裡不放真實的成人內容。
