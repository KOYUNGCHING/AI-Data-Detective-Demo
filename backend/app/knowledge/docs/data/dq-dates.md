---
title: 日期格式混用或日月順序不明
tags: [資料品質, DQ_MIXED_DATE_FORMATS／DQ_AMBIGUOUS_DATES]
page: /risks
updated: 2026-12-18
---
## 定義
風險中心代碼 `DQ_MIXED_DATE_FORMATS／DQ_AMBIGUOUS_DATES`：同欄有 YYYY-MM-DD 與 DD-MM-YYYY，或 05-03-2024 這種分不出日月的寫法。

## 在平台上怎麼做
確認資料來源慣例，「轉換型別 → datetime」並指定格式與日／月順序。（風險中心可以「預覽建議修正」再「套用修正」，會產生新版本。）

## 怎麼解讀
- 為什麼重要：自動解析可能把 5 月 3 日讀成 3 月 5 日。
