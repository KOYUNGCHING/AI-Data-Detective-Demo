---
title: 是／否寫法不一
tags: [資料品質, DQ_BOOLEAN_LIKE]
page: /risks
updated: 2026-12-18
---
## 定義
風險中心代碼 `DQ_BOOLEAN_LIKE`：同一個是／否用了多種寫法（yes、Y、是、1、True）。

## 在平台上怎麼做
「轉換型別 → boolean」。（風險中心可以「預覽建議修正」再「套用修正」，會產生新版本。）

## 怎麼解讀
- 為什麼重要：分組時會被當成不同類別。
