"""產生「台北租屋」髒資料集，用來演練 AI Data Detective 全流程。

目標欄位：monthly_rent（月租金，回歸）
刻意埋的問題：
- 重複列（完全相同 + ID 相同內容略異）
- 行政區大小寫 / 前後空白 / 同義寫法（大安區、大安、Daan）
- 坪數混用單位字串（"25坪"、"82.6 m2"、"25"）
- 是否有電梯：Y / yes / 1 / 是 / N / no / 0 / 否
- 日期格式混用（2024-03-05、2024/3/5、05-03-2024）
- 缺失值（空白、"NA"、"-"、"N/A"）
- 離群值與不合理值（租金 9999999、屋齡 -3、樓層大於總樓層）
- 常數欄 data_source、識別碼 listing_id
- 洩漏欄 rent_per_ping（由目標算出來的）
"""
import numpy as np
import pandas as pd

rng = np.random.default_rng(42)
N = 1500

districts = {
    "大安區": 1.45, "信義區": 1.40, "中山區": 1.25, "松山區": 1.25,
    "中正區": 1.30, "內湖區": 1.05, "士林區": 1.00, "文山區": 0.85,
    "北投區": 0.85, "萬華區": 0.85, "南港區": 1.00, "大同區": 0.95,
}
alias = {
    "大安區": ["大安", "Daan", " 大安區 "], "信義區": ["信義", "Xinyi"],
    "中山區": ["中山", "zhongshan"], "內湖區": ["內湖", "Neihu "],
    "士林區": ["士林"], "萬華區": ["萬華", "WANHUA"],
}
d_names = list(districts)
d_w = np.array([12, 9, 11, 7, 7, 10, 9, 9, 7, 7, 6, 6], float)
district = rng.choice(d_names, N, p=d_w / d_w.sum())

room_type = rng.choice(["套房", "雅房", "整層住家"], N, p=[0.5, 0.15, 0.35])
area = np.where(room_type == "雅房", rng.normal(5, 1.2, N),
        np.where(room_type == "套房", rng.normal(9, 2.5, N), rng.normal(28, 9, N)))
area = np.clip(area, 2.5, 70).round(1)
rooms = np.where(room_type == "整層住家", rng.choice([1, 2, 3, 4], N, p=[.15, .4, .35, .1]), 1)
total_floors = rng.choice([4, 5, 7, 12, 14, 15, 21, 25], N)
floor = np.array([rng.integers(1, t + 1) for t in total_floors])
building_age = np.clip(rng.gamma(3, 9, N), 0, 60).round().astype(int)
elevator = (total_floors > 5) | (rng.random(N) < 0.1)
mrt_m = np.clip(rng.exponential(450, N), 40, 3000).round().astype(int)
pet = rng.random(N) < 0.3
furnished = rng.random(N) < 0.7
listed = pd.to_datetime("2024-01-01") + pd.to_timedelta(rng.integers(0, 600, N), "D")

mult = np.array([districts[d] for d in district])
rent = (
    area * 1050 * mult
    + np.where(room_type == "雅房", -1200, 0)
    + rooms * 1500
    + elevator * 1200
    - building_age * 45
    - mrt_m * 1.6
    + furnished * 900
    + pet * 600
    + (listed.month.isin([7, 8, 9])) * 700          # 開學前旺季
    + (listed - listed.min()).days * 2.0            # 租金逐月上漲
    + rng.normal(0, 1300, N)
)
rent = np.clip(rent, 3500, None).round(-2).astype(int)

df = pd.DataFrame({
    "listing_id": [f"R{100000 + i}" for i in range(N)],
    "district": district,
    "room_type": room_type,
    "area": area.astype(object),
    "rooms": rooms,
    "floor": floor,
    "total_floors": total_floors,
    "building_age": building_age,
    "has_elevator": elevator,
    "distance_to_mrt_m": mrt_m.astype(float),
    "pet_allowed": pet,
    "furnished": furnished,
    "listed_date": listed,
    "data_source": "591_scrape_v1",
    "monthly_rent": rent.astype(float),
})
df["rent_per_ping"] = (df["monthly_rent"] / area).round(1)   # 洩漏欄

# ---- 開始弄髒 ----
def pick(frac):
    return rng.choice(N, int(N * frac), replace=False)

# 行政區寫法不一
for i in pick(0.18):
    d = df.at[i, "district"]
    if d in alias:
        df.at[i, "district"] = rng.choice(alias[d])

# 坪數單位混用
def fmt_area(v):
    r = rng.random()
    if r < 0.15:
        return f"{v}坪"
    if r < 0.25:
        return f"{round(v * 3.3058, 1)} m2"
    return str(v)
df["area"] = [fmt_area(v) for v in area]

# 布林欄位寫法不一
yes_vals, no_vals = ["Y", "yes", "1", "是", "True"], ["N", "no", "0", "否", "False"]
for col in ["has_elevator", "pet_allowed", "furnished"]:
    df[col] = [rng.choice(yes_vals) if v else rng.choice(no_vals) for v in df[col]]

# 日期格式混用
def fmt_date(d):
    r = rng.random()
    if r < 0.6:
        return d.strftime("%Y-%m-%d")
    if r < 0.85:
        return f"{d.year}/{d.month}/{d.day}"
    return d.strftime("%d-%m-%Y")
df["listed_date"] = [fmt_date(d) for d in listed]

# 缺失值（多種寫法）
miss_tokens = ["", "NA", "-", "N/A"]
for col, frac in [("building_age", 0.08), ("distance_to_mrt_m", 0.06),
                  ("floor", 0.03), ("pet_allowed", 0.05), ("area", 0.02)]:
    df[col] = df[col].astype(object)
    for i in pick(frac):
        df.at[i, col] = rng.choice(miss_tokens)
for i in pick(0.01):
    df.at[i, "monthly_rent"] = np.nan

# 不合理值 / 離群值
for i in pick(0.005):
    df.at[i, "monthly_rent"] = 9999999
for i in pick(0.004):
    df.at[i, "building_age"] = -3
for i in pick(0.006):
    df.at[i, "floor"] = int(df.at[i, "total_floors"]) + 3
for i in pick(0.003):
    df.at[i, "distance_to_mrt_m"] = 99999

# 重複列
dups = df.iloc[pick(0.03)]
near = df.iloc[pick(0.01)].copy()
near["monthly_rent"] = near["monthly_rent"] + 500  # 同 ID 不同租金
df = pd.concat([df, dups, near], ignore_index=True).sample(frac=1, random_state=7)

df.to_csv("taipei_rentals_dirty.csv", index=False, encoding="utf-8-sig")
print(df.shape)
print(df.head())
