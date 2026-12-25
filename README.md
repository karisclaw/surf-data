# surf-data

「海浪與潮汐」小工具的資料來源。GitHub Actions 每半小時取得中央氣象署的浮標觀測與潮汐預報，整理成 `data/latest.json`。

- 資料來源：交通部中央氣象署氣象資料開放平臺
- 授權碼存放於 Actions Secrets（`CWA_API_KEY`），不會寫入任何檔案
- 僅供參考，不適用於航行或下水安全判斷
