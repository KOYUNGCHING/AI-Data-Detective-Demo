---
title: 類別不平衡
tags: [機器學習, 分類, 診斷]
page: /ml
related: [classification-metrics]
updated: 2026-12-18
---
## 定義
某一類別非常少（例如流失只有 5%）。

## 怎麼解讀
- 看 F1、PR-AUC，不看 accuracy。
- 用 class_weight=balanced 與分層切分。
- 必要時調整分類門檻。
