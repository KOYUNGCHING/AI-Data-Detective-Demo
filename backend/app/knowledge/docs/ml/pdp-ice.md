---
title: 部分相依圖（PDP）與 ICE
tags: [機器學習, 解釋, PDP, ICE, 部分相依]
page: /ml
related: [shap, permutation-importance]
updated: 2026-12-18
---
## 定義
PDP（Partial Dependence Plot）把所有列的某個欄位一起改成同一個值，看模型的平均預測怎麼變；ICE（Individual Conditional Expectation）是每一列各自的那條曲線。

## 在平台上怎麼做
實驗詳細頁先「計算 SHAP」，下方的「部分相依（PDP／ICE）」選一個欄位、按「畫 PDP／ICE」。粗線是 PDP，細線是 ICE；勾「置中」時每條線從 0 開始，比較的是變化量。數值欄位會在 5～95 百分位之間取網格，類別欄位取常見的類別；只用開發資料，不碰最終測試集。

## 怎麼解讀
- 粗線往上：這個欄位變大時，模型平均預測變高；平平的代表模型幾乎不看它。
- ICE 線方向不一致：模型對不同的列有不同反應（有交互作用），只看 PDP 會誤以為「平均」適用每一列。
- 底下的短刻線是實際資料的位置；資料很少的地方，曲線不可信。
- 跟 SHAP dependence 互相對照：SHAP 看每一列的實際貢獻，PDP 看「強制改值」後的平均反應。

## 常見誤解
- PDP 不是因果：把坪數改大，不代表現實中租金一定照著漲。
- 欄位之間高度相關時（例如坪數與房間數），PDP 會產生現實中不存在的組合。

## 參考文獻
- Friedman (2001). Greedy function approximation: A gradient boosting machine. Annals of Statistics.
- Goldstein et al. (2015). Peeking inside the black box: Visualizing statistical learning with plots of individual conditional expectation. JCGS.
