---
title: 異常偵測：Isolation Forest、LOF、One-Class SVM
tags: [機器學習, 異常偵測]
page: /ml
updated: 2026-12-18
---
## 定義
找出和大多數資料不同的列。

## 在平台上怎麼做
在「機器學習」頁選「異常偵測」任務。

## 怎麼解讀
- Isolation Forest：越容易被隨機切出來越異常，適合高維。
- LOF：比較局部密度。
- One-Class SVM：學出正常資料的邊界。
- 結果是異常分數排名；門檻用 contamination 決定。

## 常見錯誤
- 把異常當成錯誤直接刪掉——要先確認。
