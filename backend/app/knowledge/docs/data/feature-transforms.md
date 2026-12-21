---
title: 19 種特徵轉換
tags: [特徵, 特徵工程]
page: /features
updated: 2026-12-18
---
## 在平台上怎麼做
「特徵工程」頁或請 ML 教練建議（會先做洩漏檢查）。

## 怎麼解讀
- 數值：log1p、sqrt、power、standardize、minmax、robust_scale、bin_fixed、bin_quantile。
- 組合：ratio、difference、product。
- 類別：one_hot、frequency_encode、rare_group（合併少見類別）。
- 分組：group_agg（例如每區平均）。
- 時間：date_part、days_between、lag、rolling_mean。

## 常見錯誤
- 用目標欄做 ratio 或 group_agg（洩漏）。
- 時間特徵沒排序就做 lag／rolling。
