---
title: Permutation importance
tags: [機器學習, 解釋]
page: /ml
related: [shap]
updated: 2026-12-18
---
## 定義
把某個特徵的值打亂後，驗證分數下降多少。下降越多越重要。

## 怎麼解讀
- 負值代表那個特徵可能只是雜訊。
- 相關特徵會互相掩護。
