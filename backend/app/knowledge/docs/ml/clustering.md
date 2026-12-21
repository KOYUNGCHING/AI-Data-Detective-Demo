---
title: 分群：K-Means、DBSCAN、Agglomerative、Gaussian Mixture
tags: [機器學習, 分群]
page: /ml
updated: 2026-12-18
---
## 定義
沒有目標欄位，找出相似的資料群。

## 在平台上怎麼做
在「機器學習」頁選「分群」任務，選特徵（不需要目標）。

## 怎麼解讀
- K-Means：要指定群數 k，群大致球形。
- DBSCAN：依密度找群，可以找出雜訊點，不用指定群數（eps、min_samples）。
- Agglomerative：階層式合併。
- Gaussian Mixture：軟分群，給每點屬於各群的機率。
- 評估看 silhouette（越接近 1 越好）、Davies-Bouldin（越小越好）。

## 常見錯誤
- 沒有標準化就分群（尺度大的欄位主導距離）。
- 把分群結果當成真實存在的類別。
