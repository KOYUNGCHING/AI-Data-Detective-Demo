---
title: 資料洩漏（Data leakage）
tags: [機器學習, 洩漏, 診斷]
page: /ml
related: [feature-engineering, sealed-test-set]
updated: 2026-12-18
---
## 定義
特徵裡含有預測當下不會知道的資訊（例如由答案算出來的欄位），模型分數會虛高，上線後失準。

## 在平台上怎麼做
風險中心掃描「資料洩漏」面向；特徵工程預覽會檢查；ML 教練會點名可疑特徵並提供「移除後重新訓練」。

## 怎麼解讀
- 例：用 monthly_rent ÷ 坪數算出的 rent_per_ping 去預測 monthly_rent。
- 警訊：分數好得不合理、單一特徵重要性占一大半、特徵名稱像由目標算出。

## 常見錯誤
- 用全部資料做標準化或補值後才切分。
