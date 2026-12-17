<p align="center">
  <img src="docs/images/icon.png" alt="MiliKara icon" width="128" height="128">
</p>

<h1 align="center">MiliKara</h1>

<p align="center">
  用一首歌和它的歌词，做出逐字扫光的日语卡拉OK视频。
</p>

<p align="center">
  <a href="LICENSE"><img alt="License: MIT" src="https://img.shields.io/badge/License-MIT-1BA8D8.svg"></a>
  <a href="https://github.com/BilyHurington/MiliKara/releases"><img alt="Release" src="https://img.shields.io/github/v/release/BilyHurington/MiliKara?include_prereleases&color=1BA8D8&label=Release"></a>
  <img alt="Platform: Windows" src="https://img.shields.io/badge/Platform-Windows-1BA8D8.svg">
  <img alt="Platform: macOS" src="https://img.shields.io/badge/Platform-macOS-1BA8D8.svg">
  <img alt="Python 3.11+" src="https://img.shields.io/badge/Python-3.11%2B-1BA8D8.svg">
  <img alt="Runs locally" src="https://img.shields.io/badge/Runs-locally-1BA8D8.svg">
</p>

> 本软件受 [StrangeUtaGame](https://github.com/karaoke-studio/StrangeUtaGame) 启发。MiliKara 是自动对齐工具，不是卡拉OK手动打轴软件；如果需要手动打轴，请使用 StrangeUtaGame 原软件。

> **名称说明**：本项目原名 KiraKara，因与 [KiraKara player](https://rl.fmpeach.top) 及其相关项目重名，从 v1.1.0 起改名为 MiliKara（两者之间没有关系）。旧版本的项目和设置在新版本里可以直接使用。

放入视频（或音频 + 背景图），粘贴网易云 / QQ 音乐的歌曲链接或 LRC 歌词，MiliKara 会自动给汉字注音、分离人声、把每一个假名（拍）对齐到演唱的时间上，然后把带注音、翻译和歌曲信息的卡拉OK字幕直接烧录进视频。全部在本机运行。

<p align="center">
  <img src="docs/images/simple-form.png" alt="极简模式：放入视频，粘贴歌曲链接，选好字幕配色，点“开始制作”" width="640">
  <br>
  <sub>极简模式：放入视频，粘贴歌曲链接，选好字幕配色，点“开始制作”</sub>
</p>

<p align="center">
  <img src="docs/images/detail-review.png" alt="详细模式（人工检查）：每一行、每一个假名的时间都可以试听、拖动修改和局部重跑" width="860">
  <br>
  <sub>详细模式（人工检查）：每一行、每一个假名的时间都可以试听、拖动修改和局部重跑</sub>
</p>

<p align="center">
  <img src="docs/images/output-frame.jpg" alt="成品视频的一帧：逐字扫光、汉字注音，顶部是中文翻译" width="860">
  <br>
  <sub>成品视频的一帧：逐字扫光、汉字注音，顶部是中文翻译</sub>
</p>

## 特点

- **按拍对齐**：每个假名（拍）都有自己的开始和结束时间，扫光跟着演唱一个字一个字走；长音「ー」、促音「っ」、逐个念出的字母（R O M A…）都按实际唱法处理。
- **利用歌词里的时间**：LRC 的每行时间作为软锚点，长前奏、间奏、重复的副歌也不会对错行；视频和歌词差了多少，添加任务时标一下第一句（或交给自动检测）即可。
- **注音**：规则读音 + 可选的 AI 注音（复制提示词到任意 AI 聊天网页，或一键交给 Claude Code / Codex / OpenAI 兼容 API），回复都经过校验再采用。
- **人声分离**：MelBand / BS-RoFormer 分出人声后对齐更准，也能生成降低人声的伴唱视频。
- **歌词共享**：同一首歌做多个版本（换伴奏、换视频、重新对齐）时，直接从另一个项目导入歌词并保持同步——歌词、翻译、读音与发音单元、行时间都在，来源没写的也不会覆盖你本地配好的。
- **好看的字幕**：配色模版（主色 + 辅色自动搭配）、荧光边缘、逐字特效、平假名 / 片假名 / 罗马音注音、翻译、和声（相槌）单独一行居中、开头和结尾的歌曲信息卡；预览和烧录使用同一个渲染器（libass），所见即所得。
- **多人演唱分色**：给每位歌手一个颜色，按整行或逐词指定；几个人一起唱的部分每个字分成几种颜色（上下 / 左右，分色或渐变）。歌词里写着“A：”之类的演唱者时可以自动识别。
- **两种用法**：**极简模式**一键出片，可以排队连续做多首；**详细模式**逐步检查和微调每一个字的时间。
- **可以脚本调用**：所有功能都有本地 HTTP API，例如把别处下载的音频和背景图直接提交成任务。

## 安装

**Windows 离线版**：在 Releases 里下载 `MiliKara-…-windows-x64-cpu.7z`（CPU 版）、`…-cuda.7z`（NVIDIA 显卡版，需要 570 或更新的驱动）或 `…-rocm.7z`（AMD 显卡版，v1.2.0 起：Radeon RX 6800 / 6900、RX 7000 / 9000 系列，以及 Ryzen 的 780M / 760M、Ryzen AI 300 系列和 Ryzen AI Max 核显，请把显卡驱动更新到最新）。超过 2 GB 时分成 `.7z.001`、`.7z.002`… 几个分卷，需要全部下载。用 7-Zip 解压，双击 `MiliKara.bat`。自带 Python、依赖、ffmpeg 和两个默认模型，不需要联网。

**macOS 离线版**（Apple 芯片，macOS 14.8.5 或更新）：下载 `MiliKara-…-macos-arm64.zip`，解压后第一次在访达里右键点 `MiliKara.command` →“打开”，以后双击即可。

**更新离线版**：关闭 MiliKara 后双击文件夹里的 `更新.bat`（macOS：`更新.command`），只下载有变化的部分（程序约 1 MB；从 v1.0 更新时还会补上约 32 MB 的字体），模型、依赖和项目都不用重新下载，出问题可以退回上一版。v1.1.0 之前的旧版（KiraKara）没有这个文件：在 Releases 里下载 `MiliKara-updater-windows.bat`（macOS：`MiliKara-updater-macos.zip`，解压）放进原来的文件夹，双击即可。访问 GitHub 慢时，也可以把程序更新包 `MiliKara-版本-app.zip` 放进文件夹，更新程序会直接用它。

离线版都由 GitHub Actions 构建（`.github/workflows/windows-package.yml`、`macos-package.yml`；打包脚本在 `packaging/`）。

**从源码安装**：需要 Python 3.11+、[uv](https://docs.astral.sh/uv/)，以及带 libass 的 `ffmpeg`（macOS：`brew install ffmpeg-full`）。目前主要在 macOS（Apple 芯片）上使用和测试；Linux / Windows 上可以用 CPU、NVIDIA 显卡或 AMD 显卡（见下）运行。

```bash
git clone <仓库地址> MiliKara && cd MiliKara
uv venv --python 3.12 .venv
uv pip install -e ".[ml,separation]"    # 对齐模型（torch + transformers）和人声分离
```

**AMD 显卡**（ROCm）：在上面的 `uv pip install -e …` 之前，先从 AMD 的软件源装上与显卡对应的 torch：

```bash
uv pip install "torch[device-gfx1100]" --index-url https://stable.repo.amd.com/rocm/whl-next/
```

把 `gfx1100` 换成你的显卡：RX 7900 系列 `gfx1100`，RX 7800 / 7700 `gfx1101`，RX 7600 `gfx1102`，RX 9070 系列 `gfx1201`，RX 9060 `gfx1200`；Radeon 890M / 880M `gfx1150`，Ryzen AI Max `gfx1151`，780M / 760M `gfx1103`（完整列表见 [AMD 的说明](https://rocm.docs.amd.com/projects/ai-ecosystem/en/latest/frameworks/pytorch/install.html)）。显卡驱动请更新到最新（AMD 列出的配套驱动是 Adrenalin 26.10.41.05）。装好后 `python -c "import torch; print(torch.cuda.is_available())"` 应输出 `True`，诊断信息里显示 `ROCm … · 显卡名`；“自动”会使用这块显卡（同时有核显时用独立显卡）。RX 7900 XT 上一首 3 分钟的歌人声分离约 40 秒（同一台电脑上 CPU 版约 6 分钟）。AMD 的 torch 用 CPU 计算时比 CPU 版慢十几倍：显卡用不了时，请删掉 `.venv` 按上面的步骤重新安装（跳过这一步）。

模型在第一次使用时下载到项目目录的 `models/` 里（对齐模型约 1.2 GB，默认的分离模型约 1 GB），之后可以离线使用。环境变量 `KARA_ALIGN_MODELS` 可以把它指到别处。

可选：`python packaging/fetch_fonts.py` 下载内置的中日文字体 Noto Sans CJK（约 40 MB）和彩色 emoji 字体 Noto Color Emoji（约 10 MB，均为 SIL OFL）到 `fonts/`。Windows / Linux 上 Noto Sans CJK 是默认字体，歌词、翻译或歌曲信息里有当前字体没有的字时也会用它；字幕里的彩色 emoji 来自 Noto Color Emoji（没有时 macOS 用系统的 Apple Color Emoji）。离线包里已经自带。

## 使用

```bash
.venv/bin/milikara serve        # 然后打开 http://127.0.0.1:8765
```

默认打开**极简模式**：

1. **放入视频**（或切换到“音频 + 背景”，放入音频和一张背景图 / 一段背景视频）。
2. **粘贴歌词**：网易云 / QQ 音乐的歌曲链接（会自动取歌词和翻译），或直接粘贴 LRC / 纯文本歌词。
3. 选好字幕配色，点 **开始制作**。
4. 几秒后会弹出波形，**标出第一句开始唱的位置**（设置里也可以改成自动检测）；AI 注音选的是“手动（网页聊天）”时，接着把提示词发给 AI 并粘贴回复。
5. 其余步骤自动完成，任务完成后点 **下载视频**。点开任务可以进入详细模式继续调整。

<p align="center">
  <img src="docs/images/simple-tasks.png" alt="任务列表：上面的任务在等你确认第一句的位置，下面的已经完成，可以下载视频" width="760">
  <br>
  <sub>任务列表：上面的任务在等你确认第一句的位置，下面的已经完成，可以下载视频</sub>
</p>

## 改动摘要

### Nagimagi's PR 第06批改动（2026-12-17）

本批在 akira 的听音注音 PR（#2）合并之后加入 `nagi-beta-wip`：

- **工具箱页面**（详细模式侧栏与极简模式导航新增「工具箱」，`frontend/src/components/ToolsPanel.tsx`）：不需要项目的小工具独立成页，Log 窗口保持可见，保存位置会记住上次选择。
  - **视频 / 音频下载**（`kara_align/videodl.py`、`POST /api/video/download`）：粘贴链接用 yt-dlp 直接下载到保存位置（默认 `Source` 文件夹），可选下载视频（MP4）或只提取 MP3（192 kbps）；拒绝无效链接与超过 1 小时的视频，不展开播放列表，失败时清理残留的 `.part` / `.ytdl`。
  - **NCM 转换直接保存到文件夹**（`POST /api/ncm/convert` 新增 `dir` / `save`）：工具箱里的网易云 NCM 转换后保存到所选文件夹并返回路径 / 大小，不再只能由浏览器下载；详细模式「音频与歌词」页的 NCM 卡片保持原来的下载 / 设为原曲行为。
  - **服务器文件夹选择**（`frontend/src/components/DirInput.tsx`、`POST /api/browse/dir`）：网页无法浏览服务器目录，浏览按钮改为调用本机系统文件夹弹窗（tkinter，Windows 退回 PowerShell `FolderBrowserDialog`）；设置页的「导出目录」也改用该控件。
- **用户操作日志**（`frontend/src/lib/userEvents.ts`、`POST /api/logs/events`）：网页上的点击、选择、勾选等操作批量写入运行日志，在 Log → 终端日志显示为 `[用户操作] 点击「…」（对话框：…）`；只记录按钮 / 选项标签和所在页面或对话框，不记录输入框文字。极简模式顶栏也显示 Log 入口。
- **详细模式侧栏新增「工具箱」「设置」页面**（`store/app.ts` 的 `auxPage`）：两者作为独立页面从侧栏打开，点击任意工作流步骤自动返回。
- **新分离预设 `karaoke-roformer-keepchorus`**（`kara_align/audio/separation.py`）：伴奏取「原曲 − 人声」残差而非模型输出，完整保留模型没抓走的和声 / 伴唱（原始波形，无分离伪影），代价是没抓干净的主唱也会留在伴奏里。
- **ASR 下载失败提示更清楚**（`kara_align/reading/asr.py`）：连不上 Hugging Face 或网络超时时给出可操作的中文提示（检查网络或系统代理、设置 `HTTPS_PROXY` / `HF_ENDPOINT`），并保留原始错误。
- **README 截图整理**：为 akira PR 与前五批改动补上 `docs/images/changelog/` 截图块，并整理「改动摘要」的标题层级。
- **依赖与文档**：`yt-dlp>=2025.1` 加入运行时依赖；`docs/api.md` 补充 `/api/browse/dir`、`/api/video/download` 与 NCM 保存参数；测试覆盖用户操作日志与下载失败提示。

<details>
<summary>截图（4 张）</summary>

<p align="center">
  <img src="docs/images/changelog/tools-panel.png" alt="详细模式：工具箱页面" width="720">
  <br>
  <sub>详细模式：工具箱页面（视频 / 音频下载、NCM 转换与保存位置）</sub>
</p>

<p align="center">
  <img src="docs/images/changelog/simple-tools.png" alt="极简模式：工具箱页面" width="720">
  <br>
  <sub>极简模式：工具箱页面</sub>
</p>

<p align="center">
  <img src="docs/images/changelog/detail-settings.png" alt="详细模式侧栏：设置页面" width="720">
  <br>
  <sub>详细模式侧栏：设置页面</sub>
</p>

<p align="center">
  <img src="docs/images/changelog/log-user-events.png" alt="终端日志：用户操作记录" width="560">
  <br>
  <sub>终端日志：网页操作记录为 [用户操作] 行</sub>
</p>

</details>

### Akira's PR 第02批改动（2026-12-17）

PR #2 在听音注音基础上补齐下载源、本地模型导入与取消稳定性：

- **多下载源并发测速与国内镜像切换**（`kara_align/reading/hf_sources.py`、`asr_download.py`、`wav2vec2_ctc.py`）：支持 `auto`（官方 `huggingface.co` 与国内镜像 `hf-mirror.com` 并发测速择优）、`hf-mirror`、`huggingface`、`custom` 四种下载源模式，支持 CLI `--source` / `--custom-endpoint` 与界面切换持久化；对非官方镜像自动隔离 Hugging Face 登录 Token（`token=False`）并关闭 Xet 绕行，网络异常时快速报错并自动回退切换。
- **离线本地模型导入与 4 层校验**（`kara_align/reading/asr.py`、`AsrModelSetupPanel.tsx`）：在设置页与听音对话框提供本地目录指引（`models/asr/<preset>/`）、一键打开模型目录、系统文件夹选择弹窗与 4 层校验（排除 GGUF / faster-whisper / `.ckpt` / `.onnx` / 压缩包、架构与预设匹配、Git LFS 指针与 `.safetensors`/`.bin` 完整性及分片校验、分词器与预处理器离线检查）；默认安全复制到 `models/asr/<preset>/`（支持可选“仅关联路径”模式），非原版 `kana-whisper` 的其他 Whisper 模型允许导入并给出黄色提示，同时具备路径穿越/外链防护、同预设并发锁（409）与重挂载任务接续。
- **下载与取消稳定性修复**：预热 `huggingface_hub` 符号链接检测，修复 Windows 并行下载 `Qwen3-ASR` 触发 `WinError 1314` 的竞态失败；对齐模型 `wav2vec2_ctc` 命中完整本地快照时零联网直载，并补齐听音识别取消检查点、流式中断、队列取消原子性及前端“正在取消…”禁用态，消除点击“取消”后的长时卡顿。

<details>
<summary>截图（2 张）</summary>

<p align="center">
  <img src="docs/images/changelog/simple-asr-settings.png" alt="设置：本地听音注音（日语 ASR）与语言・方言提示" width="560">
  <br>
  <sub>设置：本地听音注音（日语 ASR）与语言・方言提示</sub>
</p>

<p align="center">
  <img src="docs/images/changelog/enhance-audio-readings-dialog.png" alt="详细模式：读音页「听音注音」对话框" width="560">
  <br>
  <sub>详细模式：读音页「听音注音」对话框</sub>
</p>

</details>

### Nagimagi's PR 第05批改动（2026-12-14）

- **Demucs 预设真正可用**：`demucs-htdemucs` 是四分轨模型（人声 / 鼓 / 贝斯 / 其他），不输出名为伴奏的分轨，旧代码直接报“分离器没有输出伴奏分轨”。现在把模型自己输出的非人声分轨（Drums + Bass + Other，同一时间轴，不是原曲减人声）合并为伴奏（`_merge_stems`），报告里记录 `instrumental_merged_from`；二次清理通道同样处理。
- **分离日志更详细**：运行日志从开始到结束全程可见——加载哪个模型、架构、设备、高音预设的降调与二次清理；第一遍结束报告输出分轨数、用时，多分轨合并时列出合并了哪些分轨；收尾报告人声 / 伴奏相对原曲的时间轴偏移（毫秒）和总用时。
- **分轨历史保留与切换**：分离 / 导入 / 二次分离产生的分轨不再替换删除旧的，全部保留（`AudioAsset.active`，只有最新一套默认“使用中”）。注音与分离页的分轨列表可点“使用这条”切换或删除，播放器、对齐、混音、导出、烧录统一只用“使用中”的那套（`Project.asset()` 只返回 active，项目视图也只暴露它）；来自更换前原曲的旧分轨标注且禁止切换。新增 `POST /audio/{id}/activate` 与 `DELETE /audio/{id}`。注意：此前的旧分轨在当时已被删除，历史从本次起积累；不需要的旧分轨建议删掉省磁盘。
- **手动拼接区间毫秒精度 + 获取播放头**：无人声段保留原曲的“手动指定”支持 `m:ss.000`（也接受秒数；`parse_timepoint` 本支持小数秒，补测试固化），每行开始 / 结束旁新增 ⌖ 按钮，一键填入底部播放器的当前播放位置（毫秒）。
- **终端日志面板宽度修复**：日志浮动窗口的“终端日志”页容器是横向 flex 而内容未声明宽度，长行撑不开、右侧大片留白；改为纵向布局 + 内容占满宽度。
- **测试**：新增分轨切换 / 删除 / 过期拒用 / API 端点（`tests/test_stem_switch.py`），多分轨合并（`tests/audio/test_audio.py`），毫秒时间点解析（`tests/test_splice.py`）。

<details>
<summary>截图（2 张）</summary>

<p align="center">
  <img src="docs/images/changelog/enhance-stems.png" alt="现有分轨：历史中切换 / 删除" width="560">
  <br>
  <sub>现有分轨：历史中切换 / 删除</sub>
</p>

<p align="center">
  <img src="docs/images/changelog/karaoke-splice-manual.png" alt="手动指定拼接区间（m:ss.000 与 ⌖ 取播放头）" width="560">
  <br>
  <sub>手动指定拼接区间（m:ss.000 与 ⌖ 取播放头）</sub>
</p>

</details>

### Nagimagi's PR 第04批改动（2026-12-13）

- **共享歌词（同一首歌的多个项目）**：“音频与歌词”新增“共享歌词”卡片：选另一个项目导入它的歌词并保持同步（`Project.lyrics_link`、`Line.linked_from`）。同步正文、类型（歌词 / 和声）、对齐开关、声部、演唱者及其片段、翻译、音译、倒计时、不参与分离，以及**读音与发音单元**、**行时间与锚点**（可关）、歌词语言和整体偏移；再次同步按来源行匹配，本项目的行 id 与时间留在原行上，本地新增的行保留在末尾，来源没写的翻译不会清掉你配好的。来源歌词改动后，打开该页会自动同步一次（可关），也能手动“立即同步”“解除关联”；来源项目被删除时歌词留在本地。接口：`POST …/lyrics/from-project`、`POST …/lyrics/sync`、`PATCH` / `DELETE …/lyrics/link`。

- **和声（相槌）单独一行居中**：歌词类型新增“和声”（`LineKind` 增加 `harmony`，`Line.is_sung`）。和声与歌词一样参与注音、对齐、多人演唱分色与翻译配对，但字幕里可以放在歌词区外**单独一行并居中**：样式“布局 → 排列”下的开关“和声单独一行居中”（`KaraokeLayout.harmony_center`，默认开；靠底时在歌词上方、靠顶时在下方）。和声不占用普通歌词的 1–3 行；它离开后空出的歌词行会立刻由下一句补上，和声之间的短间隙也不再被当成间奏，所以唱和声时仍然同时看得到当前句和下一句；“歌词旁”的翻译会避开和声行。ASS、预览与烧录一致。
- **二次分离上限 20 → 100 个区间**：勾选歌词行做“二次分离所选 N 行”时每行是一个区间，24 行不再报“局部分离需要 1–20 个区间”；一次预览、一次应用。
- **极简模式默认注音改为平假名**（内置“暖阳”预设），罗马音改为按需选择；极简第 4 步在模板调色板返回前就显示任务实际会用的注音方式。
- **NCM 转换兼容更多封面布局**：网易云的 `.ncm` 封面头有“两个长度字段”“只有一个长度字段”等几种写法，封面长度写坏时旧代码会把封面数据当成长度读，报“NCM 文件不完整（读取封面时提前结束）”。现在不再依赖长度字段，而是按候选偏移试解密文件头、确认能认出音频格式后才开始转码，封面损坏也不影响转换。

<details>
<summary>截图（4 张）</summary>

<p align="center">
  <img src="docs/images/changelog/input-shared-lyrics.png" alt="音频与歌词：共享歌词卡片" width="720">
  <br>
  <sub>音频与歌词：共享歌词卡片</sub>
</p>

<p align="center">
  <img src="docs/images/changelog/input-line-kind-harmony.png" alt="行类型新增“和声”" width="720">
  <br>
  <sub>行类型新增“和声”</sub>
</p>

<p align="center">
  <img src="docs/images/changelog/karaoke-harmony-center.png" alt="布局：和声单独一行居中" width="560">
  <br>
  <sub>布局：和声单独一行居中</sub>
</p>

<p align="center">
  <img src="docs/images/changelog/simple-ruby-default.png" alt="极简模式：默认平假名注音" width="720">
  <br>
  <sub>极简模式：默认平假名注音</sub>
</p>

</details>

### Akira's PR 第01批改动（2026-12-12）

本分支在 `nagi-beta-wip` 基础上新增 **本地离线听音注音（日语 ASR + CTC 声学验证）**：

- **按歌曲实际演唱发音自动标读音（两阶段协同）**：
  - **第一阶段（所有预设前置必经）**：复用内置日语歌声模型 `mms-ja`，直接对词典多音字候选（`kara_align/reading/lyrics_dict.py`）逐一做 CTC 声学打分，先稳准选出常用多音词读音，避免受长元音拖拍、颤音或混响干扰；
  - **第二阶段（按预设补抓词典外当て字）**：新增本地 ASR 与多模态模型加载模块（`kara_align/reading/asr.py`、`asr_download.py`、`qwen3_asr_backend/`），跨平台兼容 Windows（CPU / CUDA / ROCm）与 macOS（Apple Silicon / CPU），无需额外 pip 依赖。支持 `mms-dict`（推荐免下载，纯词典声学优选 + 极端异常词音拍补救）、`kana-whisper`（假名直出）、`qwen2.5-omni`（`Qwen/Qwen2.5-Omni-3B` 仅加载 Thinker，照歌词原文听唱音）以及 `qwen3-asr`（`Qwen/Qwen3-ASR-1.7B`，内嵌 Apache-2.0 兼容层离线开箱即用）。
- **锚点假名对齐 + 歌词多音词词典 + CTC 声学门禁**：用已知假名与送假名作为锚点将听到的假名切回歌词词段（`align_kana.py`、`lyrics_dict.py`），并在 `EmissionCache` 上对比新旧读音的声学得分（`audio_reading.py`），自动过滤声学退化并标注置信度（高置信 / 建议试听）。
- **双模式按需触发入口**：
  - **详细模式**：读音页新增「听音注音」按钮、人工检查单行详情新增「听音识读音」按钮，支持对比 Diff、局部人声试听与行内微调读音后应用；
  - **极简模式**：制作表单新增「听音注音」按需开关（开启后在对齐前自动执行并采纳高置信读音）；已完成任务卡片新增「听音重标」按钮，可复用分轨直接听音核对并一键重对齐重新导出视频。
- **本机 OpenAI 兼容 API 免 Key**：`reading/llm.py` 对 `localhost` / `127.0.0.1` / `::1` 允许留空 API Key，方便本地离线运行 Ollama / LM Studio。
- **混合注音与西文片假名音拍对齐**：
  - 支持全局 `mixed`（混合）注音模式与多选标注对象（汉字 / 数字 / 西文 / 假名，默认仅汉字 + 数字）；单字可独立切换文字（原样 / 平假名 / 片假名 / 罗马音）并支持填写「自定义字幕注音（不影响对齐）」；
  - 支持完整 Unicode 拉丁字母（含 `étoile`、`Über`、`C'est`、`rendez-vous` 等非英语西文及括号注音 `Magica(マジカ)` 折入）；仅对手动填了片假名（或手动指定假名对齐）的西文词走日语假名音拍对齐，AI/规则英文词仍保留英文拼写对齐。

<details>
<summary>截图（6 张）</summary>

<p align="center">
  <img src="docs/images/changelog/review-listen-dialog.png" alt="人工检查单行「听音识读音」" width="560">
  <br>
  <sub>人工检查单行「听音识读音」</sub>
</p>

<p align="center">
  <img src="docs/images/changelog/simple-audio-readings-toggle.png" alt="极简模式：制作表单「听音注音」开关" width="720">
  <br>
  <sub>极简模式：制作表单「听音注音」开关</sub>
</p>

<p align="center">
  <img src="docs/images/changelog/simple-task-relisten.png" alt="极简模式：已完成任务的「听音重标」" width="720">
  <br>
  <sub>极简模式：已完成任务的「听音重标」</sub>
</p>

<p align="center">
  <img src="docs/images/changelog/karaoke-ruby-mixed.png" alt="字幕样式：混合注音与标注对象多选" width="560">
  <br>
  <sub>字幕样式：混合注音与标注对象多选</sub>
</p>

<p align="center">
  <img src="docs/images/changelog/readings-edit-dialog.png" alt="单字切换文字与自定义字幕注音" width="560">
  <br>
  <sub>单字切换文字与自定义字幕注音</sub>
</p>

<p align="center">
  <img src="docs/images/changelog/enhance-page.png" alt="注音与分离页：听音注音入口" width="560">
  <br>
  <sub>注音与分离页：听音注音入口</sub>
</p>

</details>

### Nagimagi's PR 第03批改动（2026-12-10）

- **不参与分离（保留原声在伴奏里）**：在“音频与歌词 → 当前歌词”勾选几行后点“不参与分离”，这些行的时间范围改用原曲声音替换伴奏（`Line.keep_vocal`；输出时拼接，不改存盘分轨）。应用内伴奏试听（`playback.wav` 的 instrumental 响应）、导出页的“试听此混音”与伴奏 WAV、降低人声的视频 / 混音、单独导出的伴奏都会保留这些行；标记或行时间变化时 `view.audio.instrumental.keep_vocal_hash` 变化，播放器自动重载。拼接做**响度匹配**：每段原声按附近 8 秒伴奏的典型 RMS 再压低 2 dB（`LEVEL_MATCH_TRIM_DB`），切换不会突兀；相邻很近的保留段会合并，避免交叉淡化重叠。合并 / 拆分歌词会保留该标记。分离后仍多余的残留人声用按行二次分离处理。
- **按行二次分离**：移除注音与分离页的“按区间二次分离”区块；人工检查的“单元”页新增“二次分离人声”，在“局部重跑”后新增“二次分离”标签。自动取当前歌词行的时间（对齐结果或 LRC / 有效时间，两侧各 1.2 秒上下文后裁回），可选输入音轨（伴奏 / 原曲 / 人声）与分离模型，结果直接写入分轨（`POST /api/projects/{pid}/lines/{line_id}/reseparate`，Job `line-reseparate`），随后把播放器切到刚处理的那条音轨（伴奏 / 人声）用“循环试听整行”确认；若该行标记了“不参与分离”会提示先取消标记。**可多选**：像“局部重跑”一样在左侧列表勾选多行，按钮变成“二次分离所选 N 行”，每行各用自己的时间，一次运行、一次应用（`POST /api/projects/{pid}/lines/reseparate`，模型仍对每行各跑一次，但分轨只写一次）；没有时间的行自动跳过，被标记“不参与分离”的行会单独提示。
- **人工检查 UI（Linear 设计语言）**：按 [VoltAgent/awesome-design-md](https://github.com/VoltAgent/awesome-design-md) 的 Linear DESIGN.md 重做：单一强调色、表面阶梯 + 发丝边框、4px 间距、8/12px 圆角、紧凑字号与负字距；标签合并为 4 个（单元 / 提示 / **对比** / 二次分离，候选与局部重跑合并到“对比”），改为分段条样式；详情区两排按钮左对齐、可换行；元信息面板改为 11px 标签 + 13px 值。设计规则同时写入 skill [`.github/skills/ui-design-language/SKILL.md`](.github/skills/ui-design-language/SKILL.md) 和本 README 的“UI 设计参考”。
- **Log 与进度可见**：顶栏“项目包”前新增常驻 **Log** 按钮，打开的是一个可拖动的浮动窗口（拖标题栏移动，右下角拖动缩放，位置和大小会记住，Esc 关闭）：进行中的任务显示百分比、当前步骤、取消与诊断；最近任务列出当前项目最近 8 条完成 / 失败记录；刷新后可恢复服务端仍在运行的任务。窗口里另有“终端日志”：与运行 `milikara serve` 的终端显示相同的文字（启动信息、每个操作的开始 / 阶段 / 结束、警告和失败请求的 traceback），每秒增量刷新，可暂停自动滚动、复制、清空显示（`GET /api/logs`，最近 4000 行）。人工检查里对齐进行中也会显示进度条、消息与取消。顶栏窄屏时隐藏撤销 / 重做 / 快捷键按钮与项目包文字，避免控件溢出。
- **网易云 NCM 转换**：新增 `.ncm` 解密与转码（`audio/ncm.py` 纯 Python AES-128-ECB + RC4，`audio/convert.py` 调 ffmpeg），支持转成 MP3 / WAV / FLAC / M4A / WMA，可选码率、采样率、声道；“音频与歌词”页新增转换卡片，可直接下载或作为项目原曲（`POST /api/ncm/convert`）。
- **背景视频不再循环**：背景视频按原长度播放，可用秒或毫秒设置偏移（支持负数在开头补黑），不足歌曲长度时补黑；预览与烧录使用同一套时间规则。新增“自动对齐”（`POST /api/projects/{pid}/karaoke/background-sync/suggest`）：把背景视频音轨与原曲按 6 秒窗口逐段对比，稳健拟合出 `video_time = ratio × song_time + offset`，同时给出偏移和**拉伸**。Live 录像常与音频速度不同（本次实测快 4.2%，4 分钟差近 10 秒），只填偏移会越到后面越错开；拉伸按 `setpts=PTS×stretch` 把画面拉回歌曲节奏（1.042 = 快 4.2% 的视频放慢到音频速度），滤镜与预览同步，仍可手动微调。对不上时退回按首个可听声音给偏移（`first_audible_ms`，`…/background-offset/suggest`）。
- **音高显示面板**：卡拉OK字幕页右栏可在“字幕样式 / 音高显示”之间切换，新增位置（上 / 下）、高度、曲线颜色与宽度、音名颜色与大小、网格、Hz 标注、不透明度等设置；ASS 生成与预览、烧录一致。
- **一键确认全部读音**：注音与分离页新增“确认全部”，把仍待确认的读音一次性锁定（`POST /api/projects/{pid}/readings/confirm-all`），之后规则与 AI 不再覆盖。
- **测试**：新增 NCM、按行二次分离、保留段响度匹配、背景偏移 / 不循环、音高面板、确认全部读音、以及人工检查 Log / 进度相关的前后端测试。

<details>
<summary>截图（10 张）</summary>

<p align="center">
  <img src="docs/images/changelog/input-keep-vocal.png" alt="音频与歌词：勾选行后“不参与分离”" width="560">
  <br>
  <sub>音频与歌词：勾选行后“不参与分离”</sub>
</p>

<p align="center">
  <img src="docs/images/changelog/review-reseparate-tab.png" alt="人工检查：按行二次分离" width="560">
  <br>
  <sub>人工检查：按行二次分离</sub>
</p>

<p align="center">
  <img src="docs/images/changelog/review-reseparate-multi.png" alt="多选行“二次分离所选 N 行”" width="560">
  <br>
  <sub>多选行“二次分离所选 N 行”</sub>
</p>

<p align="center">
  <img src="docs/images/changelog/review-ui.png" alt="人工检查（Linear 设计语言）" width="560">
  <br>
  <sub>人工检查（Linear 设计语言）</sub>
</p>

<p align="center">
  <img src="docs/images/changelog/log-window.png" alt="Log 浮动窗口" width="560">
  <br>
  <sub>Log 浮动窗口</sub>
</p>

<p align="center">
  <img src="docs/images/changelog/log-terminal.png" alt="终端日志" width="560">
  <br>
  <sub>终端日志</sub>
</p>

<p align="center">
  <img src="docs/images/changelog/input-ncm.png" alt="音频与歌词：NCM 转换卡片" width="720">
  <br>
  <sub>音频与歌词：NCM 转换卡片</sub>
</p>

<p align="center">
  <img src="docs/images/changelog/karaoke-background-sync.png" alt="背景视频：偏移 / 拉伸与“自动对齐”" width="560">
  <br>
  <sub>背景视频：偏移 / 拉伸与“自动对齐”</sub>
</p>

<p align="center">
  <img src="docs/images/changelog/karaoke-pitch-panel.png" alt="卡拉OK字幕页：音高显示面板" width="560">
  <br>
  <sub>卡拉OK字幕页：音高显示面板</sub>
</p>

<p align="center">
  <img src="docs/images/changelog/enhance-confirm-all.png" alt="一键确认全部待确认读音" width="720">
  <br>
  <sub>一键确认全部待确认读音</sub>
</p>

</details>

### Nagimagi's PR 第02批改动（2026-12-09）

本批为高音人声与只分离人声模式：

- **高音人声分离**：女高音、演歌 / 岛呗式高音区、大颤音超出多数模型的训练分布，会漏进伴奏。新增针对性预设：MDX23C（`mdx23c-instvoc`，短 FFT 窗口高频时间分辨率好）、Kim Vocal 2、`instvoc-duality-v2`（偏日系 / anisong）；以及两个"高音增强"预设 `melband-roformer-hi` / `karaoke-roformer-hi`：先把输入降 3 个半音再分离（高音落入模型熟悉的音域、颤音变慢更易跟踪），分轨用精确的整数倍逆变换还原（时间轴不动）；melband 版再用 MDX23C 对伴奏做二次清理，抠出的残留人声加回人声轨。
- **分离默认预设改为 karaoke-roformer**：只剥主唱、和声留在伴奏里；要提取全部人声（含和声）时选 `melband-roformer`。
- **只分离人声模式**（极简模式第三种模式 `separate`）：只需要视频、不需要歌词和字幕，流程为 导入 → 人声分离 → 合成伴奏视频（原视频画面 + 伴奏，无字幕；输入只有音频时导出伴奏 m4a）。可上传独立音源（如无损音频）代替视频内嵌音轨做分离。API `POST /api/tasks` 接受 `mode=separate` 和可选的 `audio` 文件；产物由 `service.offvocal_video` 合成。

<details>
<summary>截图（3 张）</summary>

<p align="center">
  <img src="docs/images/changelog/enhance-presets-hi.png" alt="高音域与“高音增强”分离预设" width="560">
  <br>
  <sub>高音域与“高音增强”分离预设</sub>
</p>

<p align="center">
  <img src="docs/images/changelog/enhance-presets.png" alt="分离预设（默认 karaoke-roformer，含 Demucs 合并伴奏说明）" width="560">
  <br>
  <sub>分离预设（默认 karaoke-roformer，含 Demucs 合并伴奏说明）</sub>
</p>

<p align="center">
  <img src="docs/images/changelog/simple-separate-mode.png" alt="极简模式：只分离人声" width="560">
  <br>
  <sub>极简模式：只分离人声</sub>
</p>

</details>

### Nagimagi's PR 第01批改动（2026-12-07）

本分支相对于 main 的工作进展（尚未发布的改动，详见各文件与 `docs/`）：

- **无人声段拼接（消音保留器乐）**：烧录伴唱 / 降低人声视频时，前奏、间奏、尾奏等超过 8 秒没有人声的段落直接保留原曲，人声段才用消音伴奏——分离模型连同人声一起削掉的二胡、萨克斯等器乐得以保留（`kara_align/audio/splice.py`）。可按歌词自动检测，也可手动指定时间段（CLI `--splice` / `--splice-range`，API `splice` / `splice_ranges`），手动编辑器以自动检测结果为初始值。**自动检测会用人声分轨复核**：高音长音可能让对齐提前结束行、把歌声误判成间奏，人声轨仍有歌声能量的段落会被裁掉 / 跳过（不替换为原曲），并在烧录警告和"填入自动检测结果"的提示里列出（`trim_audible_gaps`，API `splice-gaps` 新增 `rejected` 字段）。
- **视频音高曲线**：烧录视频可选叠加音高曲线和实时估算音名（如 E6）；轻量单音 F0 跟踪（YIN 差分函数，`audio/pitch.py` + `karaoke/pitch.py`），优先分析当前人声分轨，没有时回退原曲并提示可能误判。只影响视频烧录，不改预览或 ASS 导出。
- **AV3A / Audio Vivid 支持**：识别 MP4 中的 AVS3-P3（`av3a`）音频，可通过 `KARA_ALIGN_AV3A_DECODER` 配置外部解码器（MOLAN-AV3A 或"输入 .av3a 包、输出 .wav"的程序）；也可以不做任何设置，把 MOLAN-AV3A 放到设置目录 / `%LOCALAPPDATA%\MiliKara` 等的 `decoders/MOLAN-AV3A/` 下或 PATH 里自动识别；12 声道输出按扬声器顺序下混为立体声，其他未知多声道先平均再复制（`audio/io.py`、`audio/resample.py` 的 `to_stereo`）。
- **区间二次分离**：分离页可按时间段对原曲 / 人声 / 伴奏做局部二次分离，试听每段结果后一键应用更新两条分轨（API `separation-ranges/preview|apply`）；RoFormer 模型输入补齐最短窗口，并新增保留和声的卡拉OK模型预设（karaoke-roformer）。
- **按行重对齐与一键对齐**：局部重跑可用用户选定的行首 / 行尾硬范围单独解码整行（`line_bounds` / `force_line_ids`），不携带该行的旧人工时间，采用时可选择替换本行全部人工锁定（`override_locked`，历史仍保留）；人工检查新增"一键对齐"：锚定行首、保留各单元时长与停顿、消除重叠，可一次撤销（`align_line_sequence`）。
- **相同词一并改读音**：修改某个词的读音时可把同 surface、同语言的其它片段一并更新（`apply_same`）；规则分词会把汉字词后面的全假名括号（宿敵(ライバル)）直接折成该词的读音（`fold_bracket_readings`）。
- **AI 注音语言提示**：设置里新增"语言・方言提示"（`ai.lang_hint`），写进注音提示词并优先于内置规则（如琉球语うちなーぐち）；提示词同时明确方言 / 非标准读法原样采用、不标 uncertain。
- **LRC 导入更稳健**：NetEase 式 JSON 署名行的归一化移到 `lrc.normalize_platform_lrc`，粘贴 / 上传的 LRC 同样处理；带时间的空行 / 占位行（含平台数据错误的 `undefined` / `null`）折叠为前一行演唱的结束标记，导出校准 LRC 时还原；LRC 模式下无时间的行丢弃并计数；开头与歌名相同的行识别为标题。
- **其他**：自定义导出目录（设置 `export_dir`，导出页与 CLI 共用 `exports_dir`）；背景视频可跳过开头 0.5 秒（预览与烧录同步，不改原文件）；前端 `@` 别名改用 `fileURLToPath` 修复 Windows 路径。

<details>
<summary>截图（5 张）</summary>

<p align="center">
  <img src="docs/images/changelog/karaoke-splice.png" alt="烧录：无人声段保留原曲" width="560">
  <br>
  <sub>烧录：无人声段保留原曲</sub>
</p>

<p align="center">
  <img src="docs/images/changelog/karaoke-burn-pitch.png" alt="烧录：显示音高曲线和音名" width="560">
  <br>
  <sub>烧录：显示音高曲线和音名</sub>
</p>

<p align="center">
  <img src="docs/images/changelog/review-line-detail.png" alt="人工检查：局部重跑与一键对齐" width="560">
  <br>
  <sub>人工检查：局部重跑与一键对齐</sub>
</p>

<p align="center">
  <img src="docs/images/changelog/review-compare-tab.png" alt="“对比”标签（候选 + 局部重跑）" width="560">
  <br>
  <sub>“对比”标签（候选 + 局部重跑）</sub>
</p>

<p align="center">
  <img src="docs/images/changelog/readings-apply-same.png" alt="修改读音：相同的词一起改" width="560">
  <br>
  <sub>修改读音：相同的词一起改</sub>
</p>

</details>

## 文档

- **[使用教程](docs/tutorial.md)**：极简模式、详细模式、设置和常见问题，附截图。
- **[HTTP API](docs/api.md)**：所有接口、参数和返回值，以及用脚本提交任务的例子。
- [技术说明](docs/technical.md)：时间与数据约定、对齐算法、命令行、开发。

## UI 设计参考

前端（`frontend/src`，构建产物由 `kara-align serve` / `milikara serve` 从 `kara_align/web/static` 提供）遵循 [VoltAgent/awesome-design-md](https://github.com/VoltAgent/awesome-design-md) 中 **Linear** 的 [DESIGN.md](https://github.com/VoltAgent/awesome-design-md/blob/main/design-md/linear.app/DESIGN.md) 原则。该仓库只作设计参考：不引入运行时依赖，也不复制其中的字体或素材；落地时使用本项目的语义 token（`frontend/src/index.css`）。

- **单一强调色**：`--c-accent` 只用于主 CTA、焦点环和激活态；普通工具条按钮用 `secondary` / `outline` / `ghost`。
- **表面阶梯 + 发丝边框**：`canvas → surface → surface-2 → surface-3`，1px `line` / `line-strong`；不用装饰性渐变、聚光灯卡片或大面积阴影。
- **4px 间距体系**：4 / 8 / 12 / 16 / 24；密集工具条用 6–8px 间距。
- **圆角阶梯**：按钮/输入 8px（`rounded-lg`），面板/卡片 12px（`rounded-xl`），标签与分段条 6–8px；不用胶囊按钮。
- **紧凑排版**：正文 12.5–13px，标题 17px/600（`tracking-[-0.01em]`），元信息标签 11px/500 + `0.06–0.08em` 字距；时间与 ID 用等宽字体（`font-mono` + `.tabular`）。
- **自适应靠换行，不靠压缩**：工具条 `flex-wrap`，标签 `whitespace-nowrap`；窄屏隐藏非必要的顶栏操作，而不是让内容溢出。
- **只用设计系统原语**：优先组合 `frontend/src/components/ui` 中的组件；需要新样式时给原语加 variant（例如人工检查用的 `Tabs variant="solid"`），不要写一次性颜色/圆角。

修改前端界面前请先阅读 skill [`.github/skills/ui-design-language/SKILL.md`](.github/skills/ui-design-language/SKILL.md)，其中包含 token 映射、规则和验证步骤。

## 许可与说明

- MiliKara 本身的代码以 [MIT 协议](LICENSE) 发布。它使用的第三方依赖、模型和工具（如 PyTorch、transformers、python-audio-separator、ffmpeg 等）各自遵循它们自己的许可。
- 默认的对齐模型 [`NextFire/mms-300m-ForcedAligner-karaoke-ja-Latn`](https://huggingface.co/NextFire/mms-300m-ForcedAligner-karaoke-ja-Latn) 的许可是 **CC-BY-NC-SA-4.0（非商用）**；人声分离使用 [python-audio-separator](https://github.com/nomadkaraoke/python-audio-separator) 和它的模型，许可以上游为准。
- 音频、视频和项目文件只保存在本机。只有这些情况会联网：第一次下载模型、从音乐链接获取歌词、AI 注音（歌词会发给你选择的 AI 服务），以及检查新版本（只读取 GitHub 上最新版本的版本号，可以在设置里关闭）。
- 请只处理你有权使用的音视频和歌词。
