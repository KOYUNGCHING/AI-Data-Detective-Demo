---
title: p 值
tags: [統計, 解讀]
page: /statistics
related: [effect-size, confidence-interval, multiple-comparisons]
updated: 2026-12-18
---
## 定義
假設「其實沒有差異／沒有關聯」（虛無假設）成立時，看到目前這麼大（或更大）差異的機率。

## 什麼時候用
每個假設檢定都會回報 p 值，用來判斷結果是否可能只是隨機波動。

## 怎麼解讀
- p < α（通常 0.05）：證據足以拒絕虛無假設，稱為「統計上顯著」。
- p ≥ α：證據不足，**不代表沒有差異**。
- p 值不是「結論正確的機率」，也不代表差異大小；大小要看效果量。

## 常見錯誤
- 大樣本時微小到沒意義的差異也會顯著，一定要一起看效果量與信賴區間。
- 做很多次檢定再挑顯著的報告（p-hacking），要做多重比較校正。
- 把 p = 0.06 說成「接近顯著」並當成有效果。

## 公式或理論依據
p = P(檢定統計量至少這麼極端 ｜ H₀ 為真)。

## 參考文獻
- Wasserstein & Lazar (2016). The ASA statement on p-values. The American Statistician.
