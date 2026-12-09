# 鐵路網研究工具

```bash
# 建立 .venv、安裝依賴套件並下載原始資料
python3 setup.py

# 啟用虛擬環境
source .venv/bin/activate

# 建置鐵路網路資料庫、計算中心性與區域迂迴成本、驗證並視覺化
python -m rail_data.build.main
python -m centrality.calculate
python -m detour.calculate
python -m detour.validate
python -m visualizers.network_db --check-only
python -m visualizers.network_db --open

# OAT 參數敏感度分析全組合（{全國, tokyo, kinki} × {cutoff, unbounded}，輸出至 network_sensitivity/）
python -m centrality.sensitivity --force

# 指定區域或時間上限模式（各參數皆為選用；--region all 僅算全國）
python -m centrality.sensitivity --region tokyo --cutoff --force
python -m centrality.sensitivity --region kinki --unbounded --force
python -m centrality.sensitivity --region all --cutoff --force

# 下載、建置並驗證 2020 年 250 公尺居住人口（residents_mesh.sqlite）與 2021 年 500 公尺經濟普查（economic_mesh.sqlite），
# 計算各車站組距離衰減周邊人口（居住人口 residents／從業人數 employees）並開啟雙模式視覺化
python shared/scripts/download_population_data.py
python shared/scripts/download_economic_data.py
python -m population_data.build
python -m population_data.build_economic
python -m population_data.calculate
python -m visualizers.population --strict --open
```
