---
title: Gradient Boosting（HistGB）
tags: [機器學習, 模型, 分類, 迴歸, 樹模型, 集成]
page: /ml
related: [xgboost, automl]
updated: 2026-12-18
---
## 定義
一棵接一棵修正前面錯誤的樹（scikit-learn 的 HistGradientBoosting）。

## 什麼時候用
追求表格資料的最佳準確度。

## 在平台上怎麼做
在「機器學習」頁選任務、目標、特徵與這個模型，設定驗證協定後「建立並開始訓練」；或請 AI 助手的分析師幫你訓練。

## 怎麼解讀
- 優點：通常最準、內建處理缺值、速度快
- 缺點：參數較多、容易過擬合
- 重要參數：learning_rate、max_depth／max_leaf_nodes、max_iter、l2_regularization
