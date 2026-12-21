---
title: SHAP 模型解釋
tags: [機器學習, 解釋, SHAP]
page: /ml
related: [permutation-importance]
updated: 2026-12-18
---
## 定義
把每一筆預測拆成「基準值＋每個特徵的貢獻」，加起來等於模型輸出。

## 在平台上怎麼做
實驗詳細頁按「計算 SHAP」：Mean |SHAP| 看整體重要性，beeswarm 看方向與分布，dependence 看某個特徵的影響形狀，單筆解釋看 waterfall。

## 怎麼解讀
- 描述的是模型的行為，不是現實中的因果效果。
- 高度相關的特徵會互相分攤重要性。
- 編碼後的欄位（例如 room_type_套房）會彙總回原始欄位。

## 參考文獻
- Lundberg & Lee (2017). A unified approach to interpreting model predictions. NeurIPS.
