# Phasyn Studio

[English](README.md) | **繁體中文** | [日本語](README.ja.md) · [官網](https://phasyn.dev/zh-hant/) · [安裝](#安裝)

Phasyn Studio 是在本機製作有聲短片的工作室。先畫出運鏡和走位，讓 MiniMax-H3 一起生成影像與聲音，再從同一鏡的多個版本中選片、剪輯、交付。Image Studio 和 Video Studio 共用專案與素材庫。

![鏡頭工作區，左側是四個鏡頭，中央預覽選用版本，右側編寫提示詞，下方是全片時間軸](docs/images/shot-workspace.zh-Hant.webp)

*圖為 v1.2.0 的繁體中文介面。示範專案把[官網展示作品](https://phasyn.dev/zh-hant/showcase/)的公開靜幀放進時間軸，方便看清操作位置。圖中的提示詞與參數僅供示意。*

## 從分鏡到成片

### 先排走位，再試拍

開啟 **鏡頭 → 備註 → 構圖預演**。在「圖層與機位」排入原畫、圖片或 3D 人偶，用關鍵格控制位置、大小和鏡頭。想讓一個動作多停兩格，只要把下一張原畫延後兩格，運鏡可以照舊。「走位接鏡」能安排最多八名角色，也能對照上一鏡結尾的位置，檢查切鏡時有沒有人突然換邊。

![構圖預演中的原畫軌、停留格數與機位控制](docs/images/shot-previs.zh-Hant.webp)

有相容的 [H3 試拍流程](examples/pipelines/previs-fl2va-local.json)時，可以在每秒 24 格的彩色分鏡上選取 22、39 或 56 格，配合鏡頭提示詞做**有聲試拍**。只指定首尾格，模型就能自由安排中間動作。需要跟著分鏡節奏時，改用分鏡引導。試拍另存，可逐格對照、擷取原畫再調整，原先選用的版本會保留。

<details>
<summary>試拍怎麼跟著分鏡走？如何檢查動作有沒有準時？</summary>

- 畫布寬高都須為 32 的倍數，每邊最多 4096 像素。送出試拍時，Studio 會固定當下的分鏡，讓首尾格和動作引導來自同一批影格。只改提示詞時，若像素與編碼設定都沒變，[影片編碼器](runtimes/h3/src/phasyn_h3/recipe/runtime/board_cache.py)可重用已編碼的原畫。
- 要確認腳落地的時機，先選落地姿勢，再框住腳。Studio 會依[畫面相似度估算時間](apps/frontend/src/features/studio/previs/beatMatch.ts)，比對不明確時仍要逐格確認。也可把指定姿勢固定在短版的新格號，保留原片與聲音。

</details>

### 讓圖片成為鏡頭的起點

在 **Image Studio** 用 Qwen-Image 2.1 從文字生圖，或以現有圖片和遮罩指定修改範圍。把選好的圖送到 Video Studio 作為參考圖或首幀。角色和場景也能跨鏡頭重複使用。

![Image Studio 中的霓虹書店、三個候選版本與生成設定](docs/images/image-studio.zh-Hant.webp)

### 比較同一瞬間

在 **Video Studio** 寫下主體、動作、運鏡與環境聲。除了純文字，也可以指定首尾幀，或提供圖片、影片與聲音作參考。一次最多生成八個版本。至少有兩個可播放版本時，開啟**比較檢視**，連同可選的參考原片，最多同步看六個畫面。

![同一鏡的海島與草原兩個版本共用播放頭](docs/images/shot-takes-compare.zh-Hant.webp)

按空白鍵播放或暫停，用左右方向鍵逐格看，加按 Shift 每次移動半秒。選好版本後，「修正」可依已安裝的流程還原細節、補幀、換聲音、局部重拍或延長鏡頭。

### 剪接與交付

切到**編輯**，左邊的來源監看器用來挑素材，右邊的節目監看器顯示剪接結果。下方沿用鏡頭頁的時間軸，可修剪片段、加轉場、調色、混音、加字幕及圖形。有對應的語音模型時，也能轉錄對白或為單句配音。

![剪輯頁同時顯示神殿來源素材、海島節目畫面與多軌時間軸](docs/images/edit-workspace.zh-Hant.webp)

在**匯出**選擇完整序列或入點到出點，設定尺寸和品質後輸出 MP4。要交給其他剪輯軟體，可用 OpenTimelineIO（OTIO）交換剪輯資料。要換機繼續在 Studio 工作，則可把專案和素材打包成可攜檔。

![匯出與交付視窗，可選範圍、尺寸、品質、剪輯交換與專案可攜檔](docs/images/export-dialog.zh-Hant.webp)

## 一個鏡頭如何算出來

| 階段 | Studio 的處理方式 |
| --- | --- |
| 選擇流程 | 自動模式依輸入尋找已就緒的 H3 PAI 8 步流程，分為[文字](examples/pipelines/t2va-local.json)、[首尾幀](examples/pipelines/fl2va-local.json)和[多媒體參考](examples/pipelines/ref2va-local.json)。也可手動選擇其他已設定的流程。 |
| 排程 | Controller 提供介面與 API，在提交時固定各步驟設定，再依相依關係與可用資源組派工。每台運算主機的 Node 以獨立程序執行各元件。到「渲染」可查工作、階段耗時與推理設定。 |
| 重用運算 | 只對宣告可重用的步驟啟用[輸出快取](packages/controller/src/phasyn_controller/runner/output_cache.py)。輸入內容、參數和已載入的模型與執行環境都吻合，且原檔可讀時，才沿用結果並記下來源。只換種子時，未變的文字編碼就有機會直接重用。預設上限為 256 筆、64 GiB。 |
| 生成音畫 | H3 在同一輪去雜訊中處理影像和聲音的潛在表示，再分別解碼、封裝成影片。符合條件的 FP8 PAI 8 步流程在近似模式下預設用[內建稀疏注意力](runtimes/h3/src/phasyn_h3/attention_plan.py)，需要本機 nvcc。前兩步和每一步的第一個區塊仍採密集計算。將 `ext_attn` 設為 `false` 可改用密集注意力。 |
| 輸出 | 剪輯時可用代理檔預覽。輸出時回到原始素材逐格合成，以 48 kHz 混音，檢查音畫長度，交付 H.264／AAC MP4。 |

## 可選工具與模型

安裝程式分別檢查影片、圖片、視覺分析和放大功能。下列進階工具各有自己的元件或模型需求，可參考[流程範例](examples/pipelines/)。

- **參考圖解析度**可和輸出尺寸分開設定。Ref2VA 範例可將參考圖短邊固定為 [736 像素](examples/pipelines/ref2va-local-ref736.json)（建議）或 [1024 像素](examples/pipelines/ref2va-local-ref1024.json)。
- **後製**可用 SeedVR2 修復、RIFE 補幀、Anime4K 放大兩倍，或以 Wan 重拍和延伸。選用的[臉部保留流程](examples/pipelines/finish-take-facekeep-local.json)預設關閉，會把原片臉部融合回修復後的畫面，遇到多人或臉部過小的鏡頭會先停止。手繪修改可透過 Krita 來回傳送。
- **角色資料**可用 `phasyn-studio sources` 從資料夾或 novel-studio 讀取。`sync` 只將條目和圖片加入本機鏡像，`cast` 把選定資料寫入 Studio 專案，兩者都不回寫來源。
- **推理 Studio → LoRA 訓練**需要 H3 權重、訓練元件和大容量 GPU 記憶體。使用有訓練權的影片，指定風格後，系統會切片、篩選、加註描述、遮擋字幕與浮水印，保留評估片段，並分段儲存進度供中斷後續訓。另有 H3 渲染流程時，可固定提示詞與種子比較不同強度，再決定是否保留。每個影片模型最多疊加四個 LoRA，其中至多一個加速 LoRA。

## 安裝

Linux 搭配支援 CUDA 13.0 的 NVIDIA 驅動程式（R580 以上）。沒有 GPU 時只能使用介面。影片權重約需 200 GB，圖片約 31 GB，視覺分析約 8 GB。Qwen-Image 生成需要 x86_64。

過去測試過的硬體包括 RTX 3060、RTX 5080 和 DGX Spark（GB10）。各功能是否可用，以安裝計畫為準。

先安裝 uv 並用 Git 取得程式。第一個安裝指令會準備專案虛擬環境，列出 GPU 分工、空間、缺少的模型與授權。第二個指令會在確認計畫後安裝並啟動服務。

```sh
git clone https://github.com/phasyn/phasyn-studio.git
cd phasyn-studio
./install.sh --dry-run
./install.sh
```

完成後開啟 <http://127.0.0.1:8080>。另見[硬體與安裝選項](INSTALL.md)、[手動安裝設定](docs/install.md)或 [AI 代理安裝指南](docs/agent-install.md)。

<details>
<summary>複製給 AI 代理的安裝指示</summary>

```text
請依照 https://github.com/phasyn/phasyn-studio/blob/main/docs/agent-install.md 幫我安裝 Phasyn Studio。
```

</details>

## 授權

- Phasyn Studio 以 [Apache License 2.0](LICENSE) 開源。名稱和標誌不在授權範圍內，見 [NOTICE](NOTICE)。
- 不包含 AI 模型。每個模型都有自己的授權，也限制了使用的地區和方式：MiniMax-H3 和它做出來的影片，不能在歐盟、英國、韓國和美國使用或展示，
  Qwen-Image 2.1 只能用於非商業用途。
- 用 MiniMax-H3 做出來的影片，不能拿去訓練其他 AI 模型。
- 只使用你有權利的圖片、影片和聲音，也不要把 AI 生成的內容當成真的或冒充別人。詳細內容見
  [THIRD_PARTY_NOTICES.md](THIRD_PARTY_NOTICES.md)。
- 示範角色的造型來自網路社群的同人創作，原作者為 ZipZipPipe 與上善無形（溟月），版權歸原作者所有，本專案僅作非商業示範。
