# 衡策雙行情原有血管運作鎖定｜2026-12-07（Asia/Taipei）

使用者確認 FinMind 已年繳續費一年；沿用原有 FINMIND_TOKEN 與 FUGLE_API_KEY。年期以供應商帳戶帳單為準，預估下次到期 2027-12-07（尚未核對帳單確切日期，不當作已驗證截止日）。不要求重複付費或重新設定憑證，除非實際供應商證據顯示到期或權限異常。

## 強制恢復及每次報告順序
1. 先讀 V2 獨立出報契約及原版模型收據。V2（TDCC_EARLY_CONFIRM_LOCK_V2）不依賴盤中行情血管；其他區缺漏不阻斷 V2，不修改凍結模型、排名、門檻或九年母體。
2. 行情以本 repo 原有 API 為準。FinMind 全上市普通股盤中價量／廣度使用 `escape_live/finmind_twse_common_status.json`、`escape_live/finmind_twse_common_context.json`、`escape_live/intraday_monitor.json`；Fugle 個股報價讀 `legacy_live/frozen_single_name_status.json` 及 `legacy_live/quotes/<ticker>.json`，電子100股沿用原受治理範圍。不得將 ChatGPT 富果插件權限當成 Fugle 原有 API 權限，亦不得將 FinMind 故障套用到 Fugle。
3. 驗證資料日期、來源時間、實際成交時間、覆蓋率、來源、完整性與既有時效門檻。正式收據與盤中研究快照分開；歷史報價不得稱今日即時報價。缺值不補零，未完成交易時段及非交易日不製造訊號。
4. FinMind 原工作流 `.github/workflows/hengce-escape-twse-full-market-finmind-shadow.yml`：原五分鐘交易日排程、原觸發守門、原發布及凍結時效檢查不改；如需即時刷新，使用現有 `hengce/finmind_scan_request.json`（只改 request_id / requested_at_taipei，RESEARCH_ONLY_NO_ORDERS）。已驗證 finmind-mcp==0.1.2，不浮動升級。Fugle 原工作流 `.github/workflows/hengce-frozen-single-name-live-quotes.yml` 及 `.github/workflows/hengce-legacy-live-quotes.yml` 保留各自原排程、母體及速率限制。優先讀最新有效收據，避免重複發送請求。不得另建行情血管或擴權。
5. 工作流 green 但抓取步驟 skipped，不等於資料更新成功；排程延遲或舊快取 = STALE/PENDING，不等於憑證失效。實際供應商授權拒絕、網路故障、限流、發布故障、資料缺漏分開呈報，列時間、來源、失敗步驟及收據。不要無限重試或掩蓋真故障。只有同時點雙來源有效資料才稱交叉驗證成功；不同時間／範圍不可冒充。
6. 9A81 分點資料沿用原歷史端點及受治理工作流；資料授權限制照舊，FinMind 原始授權逐股資料不公開、不任意保存或轉傳。盤中研究不取得正式 Escape、EOD、選股、資本或交易權限。
7. GitHub 排程為 best-effort，不能保證每五分鐘成功；使用既有受治理刷新入口恢復，不放寬時效、完整性、發布或模型守門。2027-02-01 FinMind 即時端點每次最多50檔的未來變更應提前依當時官方規格及使用者授權測試分批傳輸，不得靜默改動正式模型。此文件不是程式排程修復或成功保證。

## 2026-12-07 已核驗基線
- Fugle：Run 47732484638，09:59:19，3042/6257/6782 3/3 成功；原 API 使用正常。
- FinMind：Run 47741042670，11:15:50，1,088 檔 transport 覆蓋，1,087 檔當日有效，99.91%，完整性與新鮮度 PASS；11:36:30 更新亦可讀取。2431 缺當日資料，不補零。
- 9A81：Run 47741433273 續費後 receipt `research/9a81_finmind_existing_token_probe.json`，三個歷史日期 200，392/1431/383 筆、日期及分點識別皆通過。
- 過往 register 錯誤與使用者確認的訂閱到期一致；續費後已恢復，不得以過去錯誤當成當前狀態。
- 不記錄、不外露 Token 或金鑰內容。此操作鎖不變更 V2、正式 Escape、研究指標、正式資料源權限或任何交易授權。
