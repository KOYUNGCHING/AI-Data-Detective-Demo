---
title: 方法選擇器：該用哪一個檢定？
tags: [統計, 選方法]
page: /statistics
related: [welch-t-test, welch-anova, chi-square, pearson]
updated: 2026-12-18
---
## 定義
依「研究問題 × 變數型態 × 組數 × 是否配對」選出建議方法、替代方法與不適合的方法。

## 在平台上怎麼做
在統計頁描述問題；或問統計顧問，它還會檢查你的資料（組數、樣本數、偏態、變異數）再決定。

## 怎麼解讀
- 數值 × 2 組 → Welch t（偏態且樣本小 → Mann-Whitney）。
- 數值 × 3 組以上 → Welch's ANOVA＋Games-Howell（偏態且樣本小 → Kruskal-Wallis＋Dunn）。
- 類別 × 類別 → 卡方（小樣本 2×2 → Fisher）。
- 數值 × 數值 → Pearson（離群或非線性 → Spearman）。
- 前後測 → 配對 t（非常態 → Wilcoxon）。
