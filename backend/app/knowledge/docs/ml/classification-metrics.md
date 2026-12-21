---
title: 分類指標：Accuracy、Precision、Recall、F1、ROC-AUC、PR-AUC
tags: [機器學習, 指標, 分類]
page: /ml
related: [class-imbalance]
updated: 2026-12-18
---
## 定義
Precision＝預測為正的有多少是真的；Recall＝真的正例抓到多少；F1＝兩者的調和平均；ROC-AUC＝排序正負例的能力；PR-AUC＝不平衡時更敏感的版本。

## 怎麼解讀
- 平台預設主要指標是 macro-F1（每類 F1 平均），比 accuracy 公平。
- 不平衡時看 F1、PR-AUC，不要看 accuracy。

## 常見錯誤
- 流失率 5% 時，全部猜「不流失」accuracy 也有 95%。
