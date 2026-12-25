# Phasyn Studio 1.2

[English](README.md) | **繁體中文** | [日本語](README.ja.md) · [官網](https://phasyn.dev/zh-hant/) · [安裝](#安裝)

用自己的顯示卡做有聲動畫。先畫分鏡、排走位，再讓 MiniMax-H3 同步生成影像和聲音。從挑選鏡頭到剪出成片，都用同一條時間軸。Image Studio 和 Video Studio 共用專案與素材庫。

**1.2 新功能** · [自研 CUDA 核心](#rtx-5080-上的-h3-注意力實測) · [走位接鏡](#切到反打機位先看兩人有沒有換邊) · [有聲試拍與動作對拍](#把落地那一刻提前兩格) · [重用編碼結果](#按下渲染之後)

## RTX 5080 上的 H3 注意力實測

我們為 H3 寫了[自己的 CUDA 核心](runtimes/h3/src/phasyn_h3/recipe/runtime/native_sparse/)，讓每個注意力頭各自挑出需要精算的影像區塊。這次重測，和密集注意力 Flash SDPA 相比，**速度比的中位數為 1.83 倍，41 組輸入全部更快**，逐組計算的耗時降幅中位數為 **45.38%**。

![RTX 5080 注意力重測，耗時中位數從密集計算的 54.44 毫秒降至 Phasyn 稀疏計算的 29.76 毫秒](docs/images/attention-1.2.zh-Hant.svg)

我們用三個 H3 校準案例的同一批 41 組 BF16 輸入重測，每組涵蓋一層中的八個注意力頭。暖機後，兩種實作交替計時三輪。每組用密集計算的耗時中位數除以稀疏計算的耗時中位數，再取 41 組比值的中位數。分開看兩種實作，耗時中位數從 **54.44 毫秒降到 29.76 毫秒**。

首次測得 1.80 倍（53.94 毫秒降到 30.05 毫秒），兩次的執行環境不同，無法用這個差距判定版本提升。兩次量到的數值誤差一致，影像部分的注意力輸出相對 L2 誤差最高為 4.56%。這項測試只涵蓋注意力運算，無法據此推算整個鏡頭的加速倍數或判斷成片畫質。

[看實測比較](https://phasyn.dev/zh-hant/showcase/#attention) · [重測數據（CSV）](https://phasyn.dev/data/attention-1.2-replay.csv) · [首次數據（CSV）](https://phasyn.dev/data/attention-1.2.csv)

<details>
<summary>哪些部分做稀疏運算？要怎麼啟用？</summary>

- **逐頭選區塊。** 每 64 個影像 token 分成一塊。各注意力頭依內容排序，對選中的區塊做完整運算，其他區塊保留加權摘要。只有生成中影像的查詢採用這種近似算法。文字、聲音和參考素材的查詢仍會讀取所有有效的鍵。
- **保留完整運算。** [執行排程](runtimes/h3/src/phasyn_h3/recipe/runtime/sparse_attention.py)讓前兩步全部採用密集計算，每一步的第 0 層也一樣。以 8 步、50 層計算，每次生成共呼叫 400 次注意力，其中 294 次使用稀疏核心。
- **啟用條件。** 從 [FP8 PAI 8 步範例](examples/components/dit-ref2va-fp8-pai8.json)開始。採用近似模式、[符合條件](runtimes/h3/src/phasyn_h3/attention_plan.py)且未指定 `ext_attn` 時，Studio 會自動選用內建核心，本機需有 `nvcc`。將 `ext_attn` 設成 `false` 可切換成密集計算做對照。FP8 用在部分模型權重，注意力使用 BF16。

</details>

**短片實測**　[《雪夜信號》](https://phasyn.dev/zh-hant/showcase/#timings)用一張 H200 生成了 11 次，全都啟用自研核心。每次生成 1344 × 768、107 格，音畫共同去噪的耗時中位數為 44.53 秒。最後挑出七段，以每秒 24 格剪成 23 秒。這批使用不同的顯示卡，沒有另跑密集運算做對照。

## 先把動作排好，再決定用哪一版

![鏡頭工作區，左側是四個鏡頭，中央預覽選用版本，右側編寫提示詞，下方是全片時間軸](docs/images/shot-workspace.zh-Hant.webp)

*六張截圖均為 v1.2.0 繁體中文介面。示範專案使用靜幀作為片段，圖中的提示詞與參數用於說明操作。*

### 切到反打機位，先看兩人有沒有換邊

開啟 **鏡頭 → 備註 → 構圖預演**。在「走位接鏡」的俯視圖上安排最多八名角色，調整每個人的位置與面向。下一鏡選「沿用上一鏡站位」，再試「反打機位」，對照剪點兩側，看有沒有人突然從房間的一頭跳到另一頭。

走位標記供接鏡檢查，試拍時模型讀的是分鏡原畫。在「圖層與機位」排入原畫、圖片或 3D 人偶，分別設定位置、大小和運鏡的關鍵格。想讓人物多停兩格、鏡頭繼續推進，只要把下一張原畫延後兩格，機位關鍵格照舊。

![構圖預演中的原畫軌、停留格數與機位控制](docs/images/shot-previs.zh-Hant.webp)

### 把落地那一刻提前兩格

1. **先看動作、聽聲音。** 安裝相容的 [H3 試拍流程](examples/pipelines/previs-fl2va-local.json)後，在每秒 24 格的彩色分鏡上選 22、39 或 56 格，搭配鏡頭提示詞做「有聲試拍」。可以只指定首尾格，也可以開啟「分鏡引導」來引導中間的動作節奏。原先選用的版本會保留。
2. **檢查哪一格碰到地面。** 在分鏡選落地姿勢，框住腳。Studio 會依[畫面相似度估算對應格號](apps/frontend/src/features/studio/previs/beatMatch.ts)。從這一格前後逐格看，就能確認腳真正落地的時間。
3. **重新安排節奏。** 展開「把試拍拆回原畫」，選「動作對拍」並擷取原畫。假設腳在第 16 格著地，可以把這個姿勢[鎖到短版的第 14 格](apps/frontend/src/features/studio/previs/TrialCadence.tsx)，預覽後再存成短版原畫。這一步只重排畫面，原片和聲音都保留。

畫布寬高均須為 32 的倍數，每邊最多 4096 像素。送出試拍時，Studio 會固定當下的分鏡，讓首尾格和動作引導取自同一批影格。

### 從一張圖開始拍

在 **Image Studio** 用 Qwen-Image 2.1 從文字生圖，或用遮罩修改圖片的一部分。把選好的圖送到 Video Studio 當首幀或參考圖。把角色和場景留在素材庫，拍下一鏡時就能接著用。

![Image Studio 中的霓虹書店、三個候選版本與生成設定](docs/images/image-studio.zh-Hant.webp)

### 同一個瞬間，哪一版演得好？

在 **Video Studio** 寫下主體、動作、運鏡與環境聲。可以只用文字，指定首尾幀，或附上圖片、影片和聲音當參考。一次最多生成八個版本。至少有兩個可播放版本時，開啟「比較檢視」，連同可選的參考原片，最多同步看六個畫面。

![同一鏡的海島與草原兩個版本共用播放頭](docs/images/shot-takes-compare.zh-Hant.webp)

按空白鍵播放或暫停，用左右方向鍵逐格看，加按 Shift 每次移動半秒。選好版本後，「修正」可依已安裝的流程還原細節、補幀、換聲音、局部重拍或延長鏡頭。

### 剪接與交付

切到「編輯」繼續用同一條時間軸。左邊的來源監看器用來挑素材，右邊的節目監看器顯示剪接結果。修剪片段、加轉場、調色、混音，最後加字幕和圖形。有對應的語音模型時，也能轉錄對白或為單句配音。

![剪輯頁同時顯示神殿來源素材、海島節目畫面與多軌時間軸](docs/images/edit-workspace.zh-Hant.webp)

在「匯出」選擇完整序列或入點到出點，指定尺寸與品質後輸出 MP4。要交給其他剪輯軟體，可用 OpenTimelineIO（OTIO）交換剪輯資料。換機繼續在 Studio 工作時，則可把專案和素材打包成可攜檔。

![匯出與交付視窗，可選範圍、尺寸、品質、剪輯交換與專案可攜檔](docs/images/export-dialog.zh-Hant.webp)

## 按下渲染之後

| 階段 | Studio 的處理方式 |
| --- | --- |
| 選擇流程 | 自動模式依輸入尋找已就緒的 H3 PAI 8 步流程，分為[文字](examples/pipelines/t2va-local.json)、[首尾幀](examples/pipelines/fl2va-local.json)和[多媒體參考](examples/pipelines/ref2va-local.json)。也可手動選擇其他已設定的流程。 |
| 排程 | Controller 提供介面與 API，在提交時固定各步驟設定，再依相依關係與可用資源組派工。每台運算主機的 Node 以獨立程序執行各元件。到「渲染」可查工作進度、階段耗時與推理設定。 |
| 只改提示詞 | 若像素與編碼設定相同，[影片編碼器](runtimes/h3/src/phasyn_h3/recipe/runtime/board_cache.py)可重用已編碼的分鏡原畫。 |
| 只換種子 | [輸出快取](packages/controller/src/phasyn_controller/runner/output_cache.py)可重用原來的提示詞編碼。限宣告可重用的步驟。系統會核對輸入內容、參數、已載入的模型、執行環境和原檔，並記下來源。預設上限為 256 筆、64 GiB。 |
| 生成音畫 | H3 在同一輪去噪中處理影像和聲音的潛在表示，再分別解碼、封裝成影片。 |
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
- 不包含 AI 模型。每個模型都有自己的授權，也限制了使用的地區和方式。MiniMax-H3 和它做出來的影片，不能在歐盟、英國、韓國和美國使用或展示，
  Qwen-Image 2.1 只能用於非商業用途。
- 用 MiniMax-H3 做出來的影片，不能拿去訓練其他 AI 模型。
- 只使用你有權利的圖片、影片和聲音，也不要把 AI 生成的內容當成真的或冒充別人。詳細內容見
  [THIRD_PARTY_NOTICES.md](THIRD_PARTY_NOTICES.md)。
- 示範角色的造型來自網路社群的同人創作，原作者為 ZipZipPipe 與上善無形（溟月），版權歸原作者所有，本專案僅作非商業示範。
