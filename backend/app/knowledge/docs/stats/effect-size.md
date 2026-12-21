---
title: 效果量（Effect size）
tags: [統計, 解讀]
page: /statistics
related: [p-value]
updated: 2026-12-18
---
## 定義
衡量差異或關聯「有多大」的指標，和樣本數無關。

## 什麼時候用
任何檢定結果都應該一起報告效果量；平台會自動計算。

## 怎麼解讀
- Cohen's d／dz／h：0.2 小、0.5 中、0.8 大。
- 相關係數 r、rank-biserial r、Cramér's V：0.1 小、0.3 中、0.5 大。
- η²、ω²、ε²：0.01 小、0.06 中、0.14 大。
- R²：0.02 小、0.13 中、0.26 大。這些門檻只是慣例，實務意義要看領域。

## 常見錯誤
- 只報 p 值不報效果量。
- 把不同指標的大小直接比較（d 與 r 的尺度不同）。

## 公式或理論依據
Cohen's d = (平均₁ − 平均₂) / 合併標準差；η² = 組間平方和 / 總平方和。

## 參考文獻
- Cohen, J. (1988). Statistical Power Analysis for the Behavioral Sciences.
- Lakens (2013). Calculating and reporting effect sizes. Frontiers in Psychology.
