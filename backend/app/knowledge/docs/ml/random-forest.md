---
title: Random Forest（分類／迴歸）
tags: [機器學習, 模型, 分類, 迴歸, 樹模型, 集成]
page: /ml
related: [gradient-boosting, overfitting]
updated: 2026-12-18
---
## 定義
很多棵在隨機子集上訓練的決策樹取平均或投票。

## 什麼時候用
表格資料的穩健預設；有非線性與交互作用時。

## 在平台上怎麼做
在「機器學習」頁選任務、目標、特徵與這個模型，設定驗證協定後「建立並開始訓練」；或請 AI 助手的分析師幫你訓練。

## 怎麼解讀
- 優點：準確、對離群與尺度不敏感、少調參
- 缺點：模型大、外推能力差（預測不會超出訓練範圍）
- 重要參數：n_estimators、max_depth、min_samples_leaf、max_features
