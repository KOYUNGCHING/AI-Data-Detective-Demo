---
title: 背景工作（訓練、AutoML、SHAP 怎麼在背後跑）
tags: [平台, 背景工作, 佇列, Redis, worker, 排隊]
page: /ml
related: [automl, shap]
updated: 2026-12-18
---
## 是什麼
訓練模型、AutoML 搜尋、SHAP 解釋、流程重跑都可能要好幾分鐘，所以平台把它們做成「背景工作」：送出後畫面會顯示排隊中、執行中與進度，可以隨時取消。

## 兩種執行方式
- 本機開發（./dev.sh）：在後端程式裡用執行緒跑，不需要安裝其他東西。
- Docker 版：後端只把工作排進 Redis 佇列，由 worker-ml（訓練、AutoML、流程）與 worker-xai（SHAP）兩個獨立程序執行；後端重開機不會中斷正在跑的工作。

## 常見狀況
- 「背景工作已達上限」：同一個工作區同時排隊或執行的工作有上限（預設 4 個），等一個完成或取消再送。
- 「佇列連不上」：Docker 版的 redis 或 worker 沒啟動，執行 ./scripts/check-docker.sh 檢查。
- 工作一直停在執行中又沒進度：worker 若被強制關閉，超過 5 分鐘沒有心跳的工作會自動標成中斷，重新執行即可。
