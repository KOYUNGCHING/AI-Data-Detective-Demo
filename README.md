# AI Data Detective — Northflank Demo

這是 **AI Data Detective** 的公開展示部署版。完整版採用 Redis、RQ workers 與獨立 Python sandbox；此 repository 為了符合 Northflank 免費 Sandbox 的資源限制，使用單一容器與 inline jobs。

## 展示版保留功能

- CSV、Excel、Parquet 上傳與不可變資料版本
- 清理、EDA、統計檢定、Feature Set 與機器學習
- Workflow 重跑、步驟參數與 lineage
- 案件、證據更新、風險中心與 Dashboard
- 報告 revision、完整性檢查、鎖定與伺服器端 PDF
- 帳號登入、邀請、角色與 audit log
- SQLite、Parquet 與 artifact 持久化（掛載 `/data` volume 後）

## 免費展示版限制

- 工作在 API 內以 inline queue 執行；同時只接受一個重型工作。
- 上傳檔案預設限制為 10 MB，EDA 與 SQL 回傳筆數也較小。
- 公開環境停用任意 Python 程式執行，避免第三方濫用主機。
- AutoML、SHAP、大型 PDF 與大型資料集可能超出免費主機記憶體。
- AI 助手預設停用；若要啟用，請在 Northflank secrets 設定供應商與 API key。

## 本機建置

先產生一個設定碼，再建置並啟動：

```bash
docker build -t ai-data-detective-demo .
docker run --rm -p 8080:8080 \
  -e ADD_SETUP_TOKEN='請換成一組長且隨機的設定碼' \
  -v add-demo-data:/data \
  ai-data-detective-demo
```

打開 <http://localhost:8080>，用 `ADD_SETUP_TOKEN` 建立第一個 owner 帳號。

健康檢查：<http://localhost:8080/api/v1/health>

## Northflank 部署

1. 在 Northflank 建立 `Developer Sandbox` project。
2. 建立新的 deployment service，來源選這個 GitHub repository 的 `main` branch。
3. Build type 選 `Dockerfile`，路徑使用 `/Dockerfile`，build context 使用 `/`。
4. 對外開放 HTTP port `8080`，health check path 設成 `/api/v1/health`。
5. 建立最小可用的 persistent volume 並掛載到 `/data`。
6. 在 Secrets／Environment variables 加入：

   ```text
   ADD_SETUP_TOKEN=<至少 24 字元的隨機字串>
   ```

   `ADD_SETUP_TOKEN` 不可寫入 GitHub；部署後建立第一個帳號時會用到。

7. 建議資源先選免費 Sandbox 額度內可用的最高記憶體配置，再按 Deploy。
8. 打開 Northflank 提供的公開網址，建立第一個 owner 帳號。

如果不掛載 `/data`，重新部署或重啟後，帳號、資料集與報告可能消失。

## 可選 AI 助手設定

只在 Northflank secrets 設定，不要 commit `.env`：

```text
ADD_LLM_PROVIDER=gemini
ADD_LLM_MODEL=<模型名稱>
ADD_LLM_API_KEY=<金鑰>
```

公開展示會消耗你的 API 額度；不需要 AI 助手時維持預設的 `ADD_LLM_PROVIDER=none`。

## 與完整版的關係

完整版是功能與測試的主要來源；此 repo 只保存公開展示需要的程式與部署設定，不包含內部進度文件、真實使用資料、API keys 或正式環境憑證。
