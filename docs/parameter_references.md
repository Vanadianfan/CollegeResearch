# 鐵路網模型參數參照來源與差異對照表

本文件整理鐵路網路徑探索、結構中心性、車站組迂迴成本（網路調和效率損失）以及周邊人口距離衰減模型中各項基準參數的外部文獻依據、官方手冊規範，以及現行設定與官方標準之差異分析，供判定是否調整參數。

---

## 1. 參數外部參照來源、官方數值與詳細連結

| 參數項目 | 現行設定值 | 對應官方文檔使用值 | 外部官方基準 / 規範文獻 | 詳細資料來源與連結 |
| :--- | :---: | :---: | :--- | :--- |
| **步行速度 $v_{\text{walk}}$** | **80 m/min**<br>(約 1.33 m/s) | **80 m/min** | • 不動產表示公正競爭規約（第9條）<br>• 國土交通省《都市構造評估手冊》 | • [不動産公正取引協議会連合会：不動産の表示に関する公正競争規約施行規則](https://www.rftc.jp/kisaikijun/)（公定徒步 1 分鐘 = 80 m）<br>• [國土交通省：都市構造の評価に関するハンドブック（平成26年）](https://www.mlit.go.jp/toshi/toshi_gaiyo_tk_000049.html) |
| **步行繞行係數 $\alpha$** | **1.2** | **1.1～1.3**<br>（標準 1.2） | • 都市街路步行迂回率（Circuity Factor）實證研究（平均值約 1.2）<br>• 日本都市計畫直線→實歩行距離換算基準（1.15～1.25） | • R. H. Ballou, H. Rahardja & N. Sakai (2002): *Selected country circuity factors for road travel distance estimation* (*Transportation Research Part A*, Vol. 36, pp. 843–848)<br>• D. J. Giacomin & D. M. Levinson (2015): *Road network circuity in metropolitan areas* (*Environment and Planning B*, Vol. 42, pp. 1040–1053)<br>• G. Boeing (2019): *The Morphology and Circuity of Walkable and Drivable Street Networks* (*The Mathematics of Urban Morphology*, pp. 271–287) |
| **轉乘容許距離 $D_{\text{trans}}$** | **600 m**<br>(感度: 300/800m) | **800 m**（鐵路徒步圈）<br>**500～600 m**（站間轉乘負荷臨界） | • 國土交通省《都市構造の評価に関するハンドブック》（鐵路標準徒步圈 800 m）<br>• 國土交通省《大都市交通センサス》乗換え施設実態調査（500～600 m 為轉乘心理負擔急增臨界；東京駅京葉線連絡約 565～600 m） | • [國土交通省：立地適正化計画作成の手引き（公共交通徒歩圏 800m）](https://www.mlit.go.jp/toshi/city_plan/toshi_city_plan_tk_000035.html)<br>• [國土交通省：大都市交通センサス（乗換え施設実態調査）](https://www.mlit.go.jp/sogoseisaku/transport/sosei_transport_tk_000035.html) |
| **固定轉乘懲罰 $T_{\text{pen}}$** | **180 s**<br>(3 分鐘) | **300～360 s**（一般化心理阻抗 5～6 分）<br>**平均 3.4～4.4 分**（大都市交通普查實測） | • 國土交通省《鉄道プロジェクトの評価手法マニュアル》（一般化時間法）<br>• 國土交通省《大都市交通センサス》實測平均轉乘時間（首都圏尖峰 4.4 分・離峰 3.4 分；近畿圏 4.4 分・3.8 分）<br>• 導航大數據與土木學會轉乘阻抗實證 | • [國土交通省：鉄道プロジェクトの評価手法マニュアル（2012改訂版/2022最新）](https://www.mlit.go.jp/tetudo/tetudo_tk5_000001.html)<br>• [國土交通省：大都市交通センサス（三大都市圏平均乗換時間）](https://www.mlit.go.jp/sogoseisaku/transport/sosei_transport_tk_000035.html)<br>• [國土技術政策総合研究所 研究資料：交通結節点の乗り換え利便性の評価](https://www.nilim.go.jp/lab/bcg/siryou/tnr/tnr0424.htm) |
| **在來線列車巡航速度 $v_{\text{train}}$** | **50 km/h**<br>(加停站損失) | **30～45 km/h**<br>(表定速度) | • 日本各大鐵路事業者一般通勤車輛性能與最高限速設計<br>• 官方統計都市鐵路實際表定速度 | • 配合停站懲罰換算等效表定速度為 35.3～41.4 km/h，與官方統計相符。<br>• [大久保彰洋・岸本達也 (2023)：列車種別を考慮した鉄道路線ネットワーク解析と駅のアクセシビリティ評価（都市計画論文集）](https://www.jstage.jst.go.jp/article/journalcpij/58/3/58_531/_article/-char/ja/) |
| **停站/加減速懲罰 $T_{\text{stop}}$** | **30 s/站**<br>(感度: 15/60s) | **約 30 s**<br>(停靠 20s + 加減速) | • 都市在來線客扱時間（20～30秒）＋加減速損失時間 | • [大久保彰洋・岸本達也 (2023)：列車種別を考慮した鉄道路線ネットワーク解析と駅のアクセシビリティ評価（都市計画論文集）](https://www.jstage.jst.go.jp/article/journalcpij/58/3/58_531/_article/-char/ja/) |
| **新幹線巡航速度 $v_{\text{shinkansen}}$** | **200 km/h**（現行主路網は除外済み） | **200～240 km/h**<br>(表定速度) | • 新幹線表定/最高運行速度規格（東海道・山陽・東北） | • [國土交通省：全国新幹線鉄道整備法及び関係データ](https://www.mlit.go.jp/tetudo/tetudo_tk5_000002.html) |
| **時間截斷閾值 $T_{\text{cutoff}}$** | **120 min**<br>(7,200 秒) | **120 min** | • 國土交通省《大都市交通センサス》都市圈調查對象基準（東京駅・大阪駅出發 2 小時以內） | • [國土交通省：大都市交通センサス（首都圏・近畿圏・中京圏通勤流動）](https://www.mlit.go.jp/sogoseisaku/transport/sosei_transport_tk_000035.html) |
| **都市圈評價範圍** | **東京圏 1都3県**<br>**近畿圏 2府4県** | **東京圏 1都3県**<br>**近畿圏 2府4県** | • 國土交通省三大都市圏行政統計口徑（東京圏：埼玉・千葉・東京・神奈川）<br>• 國土交通省《近畿圏パーソントリップ調査》對象區域（滋賀・京都・大阪・兵庫・奈良・和歌山） | • [國土交通省：近畿圏パーソントリップ調査（2府4県全域）](https://www.mlit.go.jp/toshi/tosiko/toshi_tosiko_tk_000031.html)<br>• [國土交通省：三大都市圏統計（東京圏 1都3県）](https://www.mlit.go.jp/kokudoseisaku/index.html) |
| **周邊人口距離衰減函數 $w(d)$** | **負指數型**<br>$\exp(-d / \lambda)$ | **負指數型**<br>$e^{-\beta d}$ | • 空間互動最大熵理論（Wilson, 1971）<br>• 大眾運輸步行可達性實證研究（Zhao et al., 2003） | • [A. G. Wilson (1971): A Family of Spatial Interaction Models, and Associated Developments (*Environment and Planning*, Vol. 3, pp. 1–32)](https://doi.org/10.1068/a030001)（最大熵原理下空間距離阻抗呈負指數型）<br>• [F. Zhao, L.-F. Chow, M.-T. Li, I. Ubaka, A. Gan (2003): Forecasting Transit Walk Accessibility: Regression Model Alternative to Buffer Method (*Transportation Research Record*, Vol. 1835, pp. 34–41)](https://doi.org/10.3141/1835-05)（證實負指數距離衰減優於固定圓形緩衝區） |
| **人口距離衰減基準距離 $\lambda$** | **800 m**<br>($\beta = 0.00125\text{ m}^{-1}$) | **800 m**<br>(國際實證約 769 m) | • 國土交通省《都市構造の評価に関するハンドブック》・《立地適正化計画作成の手引き》（鐵路車站標準徒歩圏 800 m）<br>• 大眾運輸步行衰減實證值（$\beta \approx 0.0013\text{ m}^{-1}$） | • [國土交通省：都市構造の評価に関するハンドブック（平成26年）](https://www.mlit.go.jp/toshi/toshi_gaiyo_tk_000049.html)<br>• [國土交通省：立地適正化計画作成の手引き（公共交通徒歩圏 800m）](https://www.mlit.go.jp/toshi/city_plan/toshi_city_plan_tk_000035.html)<br>• [F. Zhao et al. (2003), *Transportation Research Record*, Vol. 1835](https://doi.org/10.3141/1835-05)（實證擬合 $\beta \approx 0.0013\text{ m}^{-1}$，換算特徵距離 $1/\beta \approx 769\text{ m}$） |
| **人口網格最大探索半徑 $R_{\max}$** | **3,000 m**<br>(可變參數，預設 3 km) | **800 m（徒歩圏）**<br>**2,000～3,000 m（自転車圏）** | • 國土交通省《大都市交通センサス》端末交通手段（徒歩圏 800 m～1 km、自転車圏 2～3 km）<br>• 總務省統計局 250 m 地域網格邊界平滑收斂需求 | • [國土交通省：大都市交通センサス（端末交通手段・駅勢圏）](https://www.mlit.go.jp/sogoseisaku/transport/sosei_transport_tk_000035.html)<br>• [總務省統計局：令和2年国勢調査 地域メッシュ統計（250mメッシュ T001142）](https://www.e-stat.go.jp/)（$\lambda = 800\text{ m}$ 時，3,000 m 處權重已自然衰減至 $e^{-3.75} \approx 2.35\%$） |
| **迂迴脆弱度綜合指標 $\Delta E(G_k)$** | **網路調和效率損失**<br>（排除起訖為 $G_k$ 之純中繼 OD，$T_{\text{cutoff}} = 120\text{ min}$） | **全域效率損失 $\Delta E$**<br>（Latora & Marchiori 指標） | • 複雜網路全域效率與節點移除脆弱度理論（Latora & Marchiori, 2001, 2005）<br>• 軌道交通系統抗毀性與脆弱度評估綜述（Mattsson & Jenelius, 2015） | • [V. Latora & M. Marchiori (2001): Efficient Behavior of Small-World Networks (*Physical Review Letters*, Vol. 87, 198701)](https://doi.org/10.1103/PhysRevLett.87.198701)（以波士頓地鐵網實證 $1/d_{ij}$ 效率定義，自然處理斷鏈 $1/\infty = 0$）<br>• [V. Latora & M. Marchiori (2005): Vulnerability and protection of infrastructure networks (*Physical Review E*, Vol. 71, 015103(R))](https://doi.org/10.1103/PhysRevE.71.015103)（確立節點移除效率損失 $\Delta E$ 作為基礎設施關鍵度指標）<br>• [L.-G. Mattsson & E. Jenelius (2015): Vulnerability and resilience of transport systems (*Transportation Research Part A*, Vol. 81, pp. 16–34)](https://doi.org/10.1016/j.tra.2015.06.002) |
| **車站組移除拓撲規則** | **車站組全部 `station_anchor` 及端點連接之物理 `graph_edge` 同步失效** | **節點刪除（含相連邊）** | • 軌道交通網路節點失效模擬標準（含物理共用軌段之通過列車阻斷） | • 透過 `operational_edge_has_graph_edge` 連動失效經過該車站組實體軌段之快速／直通邊，模擬車站全面封鎖或災害運休情境；並輔以 600 m 既有步行轉乘邊反映周邊替代韌性。 |

---

## 2. 數值不同者之差異比對與判定建議

以下僅針對上述與官方/文獻數值存在具體落差的項目進行分析，供判定是否調整：

### ① 轉乘距離上限（現行 600 m vs 官方標準 800 m）
- **官方文檔使用值**：**800 m**。國土交通省在《都市構造評估手冊》與《立地適正化計畫手引》中，將鐵路車站標準徒步圈（一次站勢圈）統一定為半徑 800 m（以 80 m/min 步行 10 分鐘計），巴士站才為 300 m。
- **現行模型設定值**：**600 m**（徒步約 7.5 分鐘）。
- **數值差異成因**：現行 600 m 屬於偏嚴格的保守設定，出發點是考量「站間換乘（帶行李、上下樓梯、進出閘門）之體力負擔高於單純空手進站」。
- **判定建議**：
  - 先前 OAT 敏感度分析已實測 `trans_800m`，全網順位相關係數達 $\rho = 0.9973$，Top-50 一致率為 49/50，代表改為 800 m 對整體結構極為穩定。
  - **若追求名詞嚴格吻合**：可直接改為 800 m，完全對齊國土交通省「鐵路 800 m 徒步圈」規範。
  - **若維持 600 m**：在論文中抗辯為「站間轉乘之體力消耗折減係數（800m × 0.75）」，亦具備充分學術防禦力。

### ② 固定轉乘時間懲罰（現行 180 秒 vs 文獻心理阻抗 300～360 秒）
- **官方文檔/文獻使用值**：**300～360 秒（5～6 分鐘）**。國土交通省專案評估手冊採一般化時間換算；民間導航大數據與土木學會路徑選擇實證顯示，民眾對「多一次換乘」之純心理抗拒時間約等價於 5～6 分鐘。
- **現行模型設定值**：**180 秒（3 分鐘）**。
- **數值差異成因**：
  - 現行模型公式為：$T_{\text{transfer}} = \frac{\text{距離} \times 1.2}{v_{\text{walk}}} + T_{\text{pen}}$。
  - 180 秒僅為「固定通過閘門與月台平均等車」之基底時間；加上實際步行時間（1～5 分鐘）後，總轉乘阻抗約為 **4～8 分鐘**，已涵蓋文獻之心理抗拒區間。
- **判定建議**：
  - **建議維持 180 秒**。若單純把固定項 $T_{\text{pen}}$ 拉高到 300 秒，加上步行時間後總換乘成本將達 7～11 分鐘，容易在大型樞紐（如新宿、東京、大手町）造成不自然的過度抗拒換乘、甚至繞遠路直通。現行 180 秒能平衡過度跳站與過度直通。

### ③ 周邊人口最大探索半徑（現行 3,000 m vs 標準徒歩圏 800 m）
- **官方文檔使用值**：國土交通省《都市構造の評価に関するハンドブック》將鐵路標準徒歩圏定為 **800 m**；《大都市交通センサス》所統計之端末交通手段（徒歩＋自転車）實用駅勢圏則涵蓋 **2,000～3,000 m**。
- **現行模型設定值**：探索上限預設 **$R_{\max} = 3,000\text{ m}$**（可於執行時調整），並搭配 **$\lambda = 800\text{ m}$** 之負指數距離衰減函數。
- **數值差異成因**：
  - 若直接以 800 m 作為硬性截斷半徑，250 m 網格重心在邊界處（例如 790 m 與 810 m）會產生劇烈的「100% 驟降至 0%」斷崖失真，且完全忽略自転車接駁人口。
  - 透過將衰減尺度 $\lambda$ 錨定在官方標準 **800 m**、同時將探索上限延伸至 **3,000 m**，既讓 800 m 內的徒歩圏人口成為核心主體（$w = 1.00 \sim 0.368$），又平滑納入了 1～3 km 的自転車駅勢圏，並在 3,000 m 處自然收斂至僅剩 $2.35\%$ 權重。
- **判定建議**：
  - **建議維持 $R_{\max} = 3,000\text{ m}$、$\lambda = 800\text{ m}$ 為基準設定**，並在後續分析中利用可變參數針對 $R_{\max}$ 與 $\lambda$ 補做敏感度檢查。

### ④ 迂迴成本之純中繼 OD 範圍與時間上限（現行排除 $G_s = G_k, G_t = G_k$ ＋ 120 分鐘 vs 經典全域 $\Delta E$）
- **經典文獻使用方式**：原始 Latora & Marchiori (2005) 的全域效率損失常將「以被移除節點 $v$ 自身為起點或終點」的 OD 對也留在分母與損失中，且不設時間上限。
- **現行模型設定值**：僅計算東京圈與近畿圈獨立子圖，套用 $T_{\text{cutoff}} = 120\text{ 分鐘}$，並**排除起訖點為被移除車站組 $G_k$ 本身的 OD**（僅評估其餘車站組間之 $P_0(G_k)$），同時將超過 120 分鐘者與拓撲斷鏈者拆分為兩個獨立欄位紀錄。
- **數值差異成因**：
  - 若計入 $G_k$ 自身作為起訖點的 OD，高可達性大站會單純因「失去自己」而獲得高分，導致迂迴指標在數學定義上與調和中心性（`regional_harmonic_centrality`）人為重疊，模糊兩者各自測量的不同面向，干擾後續指標獨立性檢驗與乖離分析。
  - 排除自身起訖 OD 後，$\Delta E(G_k)$ 純粹刻畫該車站組作為**通道與轉乘中繼點**的不可替代性；配合 `regional_detour_ratio`、`regional_cutoff_loss_ratio` 與 `regional_disconnect_ratio` 拆解欄位，即可同時區分「繞遠路」與「單線斷鏈」兩種不同脆弱型態。
- **判定建議**：
  - **建議維持現行純中繼 $P_0(G_k)$ 與 $T_{\text{cutoff}} = 120\text{ 分鐘}$ 定義**，使迂迴成本與區域中心性維持相同空間與時間尺度，並最大化對「潛在脆弱型」車站的鑑別力。
