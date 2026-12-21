---
title: Cleaning Studio 的 11 種清理操作
tags: [資料清理]
page: /cleaning
updated: 2026-12-18
---
## 定義
每次套用都會產生新版本，原始資料不變，可以隨時切回。

## 在平台上怎麼做
選操作與欄位 →「預覽」（影響幾列、前後對照）→「套用」。AI 助手的分析師也會先預覽，套用前請你核准。

## 怎麼解讀
- convert_type：轉換型別（數值、日期、布林、類別）。
- drop_columns：移除欄位。
- drop_duplicates：移除重複列（可指定 subset）。
- drop_missing：刪除含缺值的列。
- extract_number：抽取數字並換算單位。
- fill_missing：填補缺值（平均、中位數、眾數、固定值）。
- flag_invalid：標記不合理的值。
- flag_outliers：標記離群值（IQR、z-score）。
- rename_column：改欄名。
- replace_missing_tokens：把「N/A」「-」「未知」等記號換成缺值。
- standardize_categories：統一類別寫法（大小寫、空白、對照表）。

## 常見錯誤
- 先刪離群值再看它是什麼。
- 轉型別後大量變成缺值卻沒發現——通常是選錯型別或沒先處理缺值記號。
