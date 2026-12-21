---
title: 多重比較與校正
tags: [統計, 多重比較]
page: /statistics
related: [tukey-hsd, games-howell, dunn, p-value]
updated: 2026-12-18
---
## 定義
同一份資料做越多次檢定，越容易有幾個「碰巧顯著」。校正是把 p 值調高（或門檻調嚴）來控制整體錯誤。

## 什麼時候用
比較 3 組以上的兩兩差異、或對很多欄位做同一種檢定時。

## 在平台上怎麼做
事後比較（Tukey、Games-Howell、Dunn）已內建校正；自己做多次檢定時，在統計頁的「多重比較」面板選 Holm 或 Benjamini-Hochberg。

## 怎麼解讀
- Holm：控制「至少錯一次」的機率（FWER），比 Bonferroni 不保守。
- Benjamini-Hochberg：控制錯誤發現率（FDR），適合大量探索性檢定。

## 常見錯誤
- 先看哪組差最多再只檢定那一對（等同偷偷做了很多比較）。

## 公式或理論依據
Holm：依 p 值由小到大，第 i 個與 α/(m−i+1) 比較。

## 參考文獻
- Holm (1979). Scandinavian Journal of Statistics.
- Benjamini & Hochberg (1995). JRSS B.
