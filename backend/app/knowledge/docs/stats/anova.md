---
title: 單因子 ANOVA
tags: [統計, 比較多組]
page: /statistics
related: [welch-anova, tukey-hsd, kruskal-wallis]
updated: 2026-12-18
---
## 定義
比較 3 組以上的平均數是否有差異（整體檢定）。

## 什麼時候用
數值結果、一個類別分組、各組變異數相近。

## 前提假設
- 觀測獨立
- 各組大致常態
- 變異數同質（否則用 Welch's ANOVA）

## 在平台上怎麼做
在「統計檢定」頁用方法選擇器描述問題，或直接選這個方法、填欄位後執行；也可以問 AI 助手的統計顧問。

## 怎麼解讀
- 顯著只代表「至少有一組不同」，要看事後比較才知道是哪幾組。
- 效果量看 η²。

## 常見錯誤
- 變異數不同仍用一般 ANOVA。
- 整體不顯著仍去找兩兩差異。

## 公式或理論依據
F = 組間均方 / 組內均方。

## 參考文獻
- Fisher (1925). Statistical Methods for Research Workers.
