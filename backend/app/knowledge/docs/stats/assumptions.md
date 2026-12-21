---
title: 檢定的前提：常態、變異數同質、獨立
tags: [統計, 假設檢查]
page: /statistics
related: [welch-t-test, mann-whitney, kruskal-wallis]
updated: 2026-12-18
---
## 定義
參數檢定（t 檢定、ANOVA）假設資料大致常態、各組變異數相近、觀測彼此獨立。

## 在平台上怎麼做
每個檢定結果都附「假設檢查」：常態用 Shapiro-Wilk 與偏態，變異數用 Levene；統計顧問會依檢查結果自動換方法。

## 怎麼解讀
- 樣本 ≥ 30 時，t 檢定對輕微非常態相當穩健；嚴重偏態或離群值才需要換方法。
- 變異數不同時用 Welch（t 或 ANOVA），不用另外檢查。
- 獨立性無法用檢定確認，要看資料怎麼收集（同一個人重複出現就不獨立）。

## 常見錯誤
- 大樣本時 Shapiro 幾乎一定顯著，不要只因此就放棄 t 檢定。

## 參考文獻
- Delacre, Lakens & Leys (2017). Why psychologists should by default use Welch's t-test. IRSP.
