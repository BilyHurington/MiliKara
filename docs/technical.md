# MiliKara 技术说明

面向想了解实现细节或参与开发的读者。日常使用见 [使用教程](tutorial.md)，接口见 [HTTP API](api.md)。

- Python 核心（`kara_align/`），命令行（`milikara`，旧名 `kara-align` 仍可用）与本地 WebUI（`milikara serve`）共用同一套服务层与时间语义。对齐结果是可复用的**逐发音单元时间**（原音频起点起算的整数毫秒，区间 `[start_ms, end_ms)`）。使用现成模型，不训练、不微调。
- 默认 CTC 对齐权重：[`NextFire/mms-300m-ForcedAligner-karaoke-ja-Latn`](https://huggingface.co/NextFire/mms-300m-ForcedAligner-karaoke-ja-Latn)，固定 revision `2ab2b5f4…`，**许可 CC-BY-NC-SA-4.0（非商用）**。
- 可选人声分离：[`python-audio-separator`](https://github.com/nomadkaraoke/python-audio-separator)（MelBand RoFormer（默认）/ BS-RoFormer / MDX-Net / Demucs 预设，许可以上游为准）。

## 模型与数据的位置

- 模型：`$KARA_ALIGN_MODELS`，否则是程序目录下的 `models/`（源码目录或解压即用的程序包；以 pip 包安装时是 `~/.kara_align/models`）。对齐模型在 `models/alignment/`（Hugging Face 的目录结构，加载时显式传入 `cache_dir`；第一次使用时若默认的 Hugging Face 缓存里已有就复制过来），分离模型在 `models/separation/`（作为分离器的 `model_file_dir`；以前放在 `/tmp/audio-separator-models` 或 `~/.kara_align/models/separation` 的会移过来）。模型只在第一次使用时下载，之后离线可用。
- 设置、字幕预设、声学分数缓存：`$KARA_ALIGN_HOME`（默认 `~/.kara_align`）。缓存可以随时清空。
- 项目：`milikara serve --root <目录>`（默认 `~/.kara_align/projects`）下每个项目一个文件夹（`project.json`、按内容指纹命名的 `assets/`、`exports/`）；极简模式的任务队列在 `<目录>/.tasks/`。
- `ffmpeg` 路径可用 `KARA_ALIGN_FFMPEG` 指定。M4A 中的 AVS3-P3 / Audio Vivid（`av3a`）不在普通 FFmpeg 解码器支持范围内；可改用带该解码器的 FFmpeg，或将 `KARA_ALIGN_AV3A_DECODER` 指向有使用许可的外部解码器；也可以不做任何设置，直接把 MOLAN-AV3A 放到设置目录（`$KARA_ALIGN_HOME`）或 `%LOCALAPPDATA%\MiliKara`（macOS：`~/Library/Application Support/MiliKara`，Linux：`~/.local/share/MiliKara`）下的 `decoders/MOLAN-AV3A/` 里，或放进 PATH，会自动识别。若路径名为 `molan-av3a`（或 `molan-av3a.exe`），MiliKara 会直接调用 `molan-av3a decode <M4A> <临时 WAV>`；其他可执行程序接收 `.av3a` 包文件和输出 `.wav` 路径两个参数，`.py` 文件由当前 Python 运行。解码后的音频按常规 WAV 读取；未配置解码器时，导入会提示具体格式和解决方法。
- 人声分离模型按双声道输入运行：单声道会复制为双声道；AV3A 解码器输出的 12 声道按其扬声器顺序下混为立体声，其他未知多声道布局先平均为单声道再复制。只转换临时分离输入，不改原曲；无人声段拼接也会将多声道原曲下混到分轨声道数。烧录“原唱”时，AV3A 或多声道原曲也会先解码并生成临时双声道 WAV，不会直接交给 FFmpeg 解码。

## WebUI 的访问限制

服务只接受发往本机名（`127.0.0.1` / `localhost` / `[::1]`）的请求，其他主机名一律 403；在局域网中用本机地址访问时加 `--allow-host <地址>`。其他网站的页面不能修改数据（带外站 `Origin` 的非 GET 请求 403）。同一个项目目录只由一个服务进程运行极简模式的任务队列，再开第二个进程时它只能查看任务。页面连不上本地服务时顶部会一直显示提示，可点“重试”。

## 详细模式的功能

**详细模式**流程：**选择模式 → 输入音频和歌词 → 可选 AI 注音／人声分离 → LRC 首音校准 → 对齐 → 人工检查 → 演唱者（可选） → 卡拉OK字幕（可选） → 导出**。注音、分离、校准互不等待。

- 歌词：粘贴或上传（同一解析与预览流程）；网易云／QQ 音乐单曲链接、分享文案、短链、`netease:ID` / `qq:MID`；专辑／歌单先列出歌曲再选择。翻译／音译轨单独配对，默认只对齐原文。
- AI 注音（设置里开关，打开后四选一）：手动网页聊天往返（复制提示词到任意网页聊天，把返回的 JSON 粘贴回来；极简模式在添加任务后弹出这个流程），或一键交给本机已登录的 Claude Code / Codex 命令行、任意 OpenAI 兼容 API。回复都经过同样的校验，预览后再应用。
- 音频：原曲可以是音频，也可以是视频（mp4 / mov / mkv 等，自动无损提取第一条音轨继续后续流程）；播放器可在原曲、人声、伴奏之间切换，同步试听，慢速试听时游标和标记仍是原音频时间。换了原曲之后，旧原曲分离出的人声 / 伴奏标为“需重新分离”，在此之前不用于对齐、试听或混音。
- 导出：人声保留比例在“导出”页设置，“试听此混音”用播放器按同一规则试听；以视频为原曲时可直接导出降低人声的视频（画面不重新编码，声音保持原有的音画偏移）。“最近导出”列出项目 `exports` 文件夹里的视频、混音等文件（重启服务后仍在）。导出所用的结果已过期或有行因在音频结束之后而被跳过时，导出会给出提示。
- 校准：波形缩放、定位、局部循环、慢速，标记所选歌词的首个发音 → `user_shift = marked − base`（每次重新计算，不叠加）；可数值微调、确认零偏移、中段／末段检查、“撤销校准”。导入另一份歌词会取消已确认的校准；原来的偏移属于另一份歌词时重置为 0（可撤销）。
- 检查：单元时间与异常提示，定位试听，数值或拖拽修改起止，锁定，撤销／重做（⌘Z / Ctrl+Z，⇧ 重做；只撤销人工检查里的时间修改，不撤销校准），一键按行首顺序对齐整行单元并保存（保留时长与停顿、消除重叠，可一次撤销），局部重跑（只生成候选结果，保留人工锁定，采用需手动确认）；也可按当前行首/行尾硬范围重排整行，试听、对比后手动采用，并在采用时替换本行所有人工锁定（历史仍保留）。
- 快捷键（详细模式）：Space 播放 / 暂停，L 开关循环，首音校准页 M 在播放位置标记，人工检查里 ↑/↓ 选择单元、Enter 播放。焦点在按钮、单选、滑块等控件上时 Space / Enter / 方向键归控件自己；对话框打开时或输入法正在输入时不触发快捷键；按住不放不会重复触发（↑/↓ 除外）。循环打开时跳到循环区间外（点击波形、输入时间等）会关闭循环，区间保留，按 L 重新打开。取消正在进行的操作需要再确认一次。
- 演唱者（多人演唱）：演唱者列表和配色存在字幕样式里（人数不限，只需主色，其余按配色模版的算法推导；前 9 位用固定的几种颜色，之后按黄金角取色相）；谁唱哪几个字存在歌词里（`Line.singers` 与按字符位置记录的 `Line.singer_spans`，不影响对齐，改歌词 / 重新分词 / 合并拆分行都会保留）。一起唱的部分在 ASS 里按演唱者画几份，每份用矩形 `\clip` 只露出自己的一条（上下：每个字按字形上下沿分，注音整个用最上面那个人的颜色；左右：一起唱的一整段从左到右分，跨过这段的每个片段），扫光的 clip 在每条之内移动，所以每个像素只来自一份；渐变是很多细条逐条混色（OKLab），荧光边缘总是渐变，避免模糊的光边被切出缝。组合可以有自己的效果（`mix` / `direction`，空则用默认；一段一起唱的部分找同样演唱者的组合，先按顺序、再不论顺序），注音可选跟着分色、用第一位的颜色或自动（`KaraokeSingers.ruby`，上下时第一位、左右时按位置）。每位演唱者和每个组合（`KaraokeSingers.combos`）有自己的快捷键（`key`，1–9、a–z 去掉 l、p），新添加的取第一个没被占用的，可以修改（被占用时互换）；旧项目按“第 n 位是 n 键”读入。一组演唱者（名字、颜色、快捷键、组合、一起唱的效果）可以存成演唱者预设（`<home>/singer_presets.json`），载入到另一首歌时已指定的部分按名字（没有名字按编号）对应，预设里没有但歌词里用到的人保留在最后。歌词开头的“A：”“【成员】”可以识别后自动指定并去掉。分色列表是歌曲信息之后的第二张角落卡片（同样的避让规则，每行前面是颜色方块）；每句的演唱者标注和句首 / 句尾符号（`karaoke/linetags.py`）算进这一行的宽度（居中、换行、缩小都考虑），两小行的标注按字体的字面框（`Measurer.ink`）对齐歌词的上下沿。彩色 emoji 和图片（`karaoke/pictures.py`）：libass 画不了彩色字形和图片，所以按显示大小缩放、减到最多 64 种颜色后，把每种颜色的像素轮廓写成 ASS 矢量绘图（`\an7\pos` 放在整像素上，字幕画布就是视频分辨率，一个绘图单位就是一个像素），预览、烧录和导出的 ASS 完全一致；emoji 来自内置的 Noto Color Emoji，用 fontTools 读 CBDT 位图和 GSUB 连字（家庭、国旗、肤色是一个字形）。图片让字幕文件变大（每个几十 KB），预览只把当前时刻显示的事件交给 libass。
- 开唱倒计时：第一句前和长间奏（默认 ≥ 6 秒）后的一句，行首上方的圆点按时间倒数（最后几秒每秒一个，最后一个在开始扫光时消失）；可以关掉开头 / 间奏，也可以逐句设为总是 / 从不显示（`Line.countdown`）。曾经试过按节拍检测（Beat This! 模型）让圆点落在拍上，精度和速度都够，但成熟产品（声网、AMLL、Apple Music 等）都按时间倒数，最终选了更简单的做法。
- 卡拉OK字幕：可保存 / 切换的样式预设（内置“默认”“暖阳”）；开头的歌曲信息标题卡（歌名 / 歌手 / 专辑 / 作词作曲，可自定义文字）；独立的配色面板；淡入淡出；荧光边缘；跟着演唱逐字出现的字幕特效（光晕扩散、光环爆开、闪光扫过、星光迸发、花瓣飘落、爱心飘升、跳跃小球）；翻译字幕（单独样式）；布局（靠顶/靠底/居中滚动、1–3 行、左右交替/居中、边距、行距、交替行向中间缩进、和声单独一行居中）、歌词样式（字体、字号、颜色、描边、阴影、扫光方式）、注音（平假名/片假名/罗马音，仅汉字/全部，送假名自动分开，过宽时加宽歌词或允许超出），可在歌词下方显示翻译；任意时刻预览完整画面（与烧录同一 libass 渲染器、同样的画面尺寸，无视频时纯黑）；导出 ASS 或一键烧录成 MP4（原视频或纯黑背景，原声 / 降低人声 / 无声）。烧录视频可选叠加音高曲线和实时音名：优先用当前人声分轨，没有时回退原曲并给出可能误判的提示，默认关闭；勾选后预览同样叠加，位置、颜色、粗细、字号、面板高度与不透明度等外观都在样式的 `pitch` 小节里调整（跟随样式保存），但不影响 ASS 导出。字幕、预览、ASS 和视频总是使用项目的当前对齐结果（在人工检查里看的是别的结果时页面会说明）。

## 命令行

```bash
milikara init work/song --mode lrc
milikara lyrics work/song song.lrc            # 或：cat song.lrc | milikara lyrics work/song -
milikara fetch "https://music.163.com/#/song?id=123" --project work/song --with-track translation
milikara audio work/song song.flac
milikara lines work/song --readings           # 查看规则注音（! = 不确定）
milikara readings work/song                   # 重新生成规则注音（--no-overwrite-rule 保留现有规则读音；人工/AI/已确认读音都不覆盖）
milikara ai-prompt work/song --out prompt.txt # 粘贴到网页聊天
milikara ai-apply work/song reply.txt         # 校验并应用注音补丁（--dry-run 仅预览）
milikara separate work/song --preset bs-roformer   # 可选；预设 melband-roformer（默认）/ karaoke-roformer / bs-roformer / mdx-fast / demucs-htdemucs
   # 高音人声：mdx23c-instvoc / kim-vocal-2 / instvoc-duality-v2
   # 高音增强（降调分离，melband 另加 MDX23C 二次清理）：melband-roformer-hi / karaoke-roformer-hi
milikara calibrate work/song --mark L0001 12950    # 标记首音
milikara calibrate work/song --check L0030 95120   # 中段检查
milikara align work/song                      # --role vocals 使用人声；--lines L0005 局部重跑
milikara show work/song
milikara edit work/song <unit_id> --start 12950 --end 13120
milikara export work/song alignment           # alignment / prepared / project / csv / lrc-line / lrc-unit / lrc-calibrated
milikara mix work/song --vocal 20 --inst 100  # 人声保留 20% 的混音 WAV
milikara video work/song --vocal 20           # 以视频为原曲时：导出降低人声的视频
milikara export work/song karaoke-ass         # 卡拉OK字幕（样式在 WebUI 设置）
milikara burn work/song --audio mix --vocal 20   # 烧录卡拉OK字幕视频（无视频时纯黑背景；--vocal 缺省用字幕样式里的人声保留比例）
milikara package work/song song.kara.zip      # 便携项目包
milikara eval --ref ref.json --hyp base=a.json --hyp lrc=b.json   # 与人工标注比较
milikara serve --allow-host 192.168.1.20      # 另外接受这个主机名的请求（可重复）
```

## 时间与数据约定

- 对外时间统一为原音频起点起算的整数毫秒；内部保留样本／帧坐标，只在输出时取整。每个后端自带帧→样本映射（`FrameMap`），不写死 20 ms。
- LRC `[offset]` 按惯例解释：正值表示歌词提前显示，导入时规范化一次为 `embedded_shift_ms = −offset`，原值保留。
  `base_i = imported_start_i + embedded_shift`，`effective_i = base_i + user_shift`；人工锁定的单行锚点是原音频绝对时间，不随全局平移移动。
  不是有限数字或绝对值超过 1 小时的 `[offset]` 忽略并提示。时间标签接受最多 6 位小数（超过毫秒的部分四舍五入）；秒数 ≥ 60 的标签（`[00:75.00]`）按实际秒数换算并提示。增强 LRC 的逐字标签不作为单元时间，但行尾后面没有文字的逐字标签记为该行的结束时间。
- LRC 导入：同一时间标签下一行带假名、一行不带假名（中文或拉丁字母）的配对至少有两处时，文件被认作双语歌词，不带假名的一行成为翻译；此后同一时间的两行都没有假名时（英文行、全汉字行），另一行是中文或与歌词不同的文字也作为翻译；两行都带假名（对唱）保持为两行歌词；QQ 音乐表示“没有翻译”的 `//` 行永远不作为翻译。“作词：…”“Mixed by: …”等署名行（标签只由署名用词组成）标为信息行不参与演唱；“词”“曲”“鼓”“Mix”这类也常出现在歌词里的单字 / 单词只在第一句演唱之前或 00:00 处才算署名；网易云开头 00:00 的“歌名 - 歌手”行也是信息行。
- 导出的对齐结果已是绝对时间，不再加偏移；“校准后 LRC”直接写有效时间并清除 `[offset]`，原 LRC 里的每个带时间的行（包括不演唱的行、署名行和句尾空行标记）都按校准后的时间写出，没有时间的行原样写出，重新导入不会重复移动。
- 失败或缺失的时间为 `null` 并附原因，不均分填充；声学分数只是归一化 log 概率，不是正确概率。
- 三个独立对象：歌词文档（Line → Segment → Unit）、音频资产（原曲／人声／伴奏，内容指纹与原点映射）、对齐结果（模型原始预测与人工覆盖分开保存，记录模型 revision、转写 profile、配置与输入快照）。

## 算法概要

- 注音：日语按词切分（MeCab / fugashi + UniDic lite）：汉字词连同送假名为一个片段（好き、始まり），助词单独，助动词和接续助词跟随前一个词（なってく、咲いて）；规则读音按上下文取词典读音（君→きみ，は／へ作助词时读わ／え），另附 pykakasi 读音作候选。未安装 MeCab 时退回按字符类别切分。旧项目点“规则注音”会把按字符类别切出的片段按词重新分组（好|き → 好き），读音和发音单元（及其时间）不变；AI 提示词也要求按词切分、熟字训整体一段。
- 声学：wav2vec2 CTC 逐帧 `logp[t, token]`，长音频按固定分块 + 上下文推理，只取中心帧，按卷积步长精确拼接；结果按（音频指纹、模型、revision、分块配置）缓存，改读音／锚点／模式只重新解码。
- 长音与促音：`ー`、`〜`、`～`（以及紧跟假名的 ASCII `~`，如 `ラララ~`）都读作长音 `ー`，是单独的发音单元（字幕里单独扫过），但不给模型单独的声音：连续的元音中间没有停顿，模型无法把同一个元音识别两次（以前 `ー` 因此几乎总是只有一帧）。`ー` 与前一个音平分从前一个音开始到下一个音开始的时间（遇到停顿最多延长 0.8 秒，行末 0.3 秒后再由尾音处理决定），在人工检查里标为“长音”；一个单元内部的 `ー`（如字母名 あーる）直接省略。`っ` / `ー` 只取同一行内的相邻音：行末的 `っ` 没有可重复的辅音、行首的 `ー` 没有可延长的元音，都保持未对齐，不借用上一行 / 下一行。
- 逐个念出的大写字母（`R O M A N T I C`）：每个字母一个发音单元，读音用固定的字母名表（R＝あーる、M＝えむ、C＝しー、W＝だぶりゅー…，个别字母带候选读音供重试），不再按拍拆开；AI 注音的提示词有同样的规则，回复里把一个字母拆成几拍时会合并成一个单元。日语歌词里的英文单词请 AI 按实际唱法写成假名。
- 解码：带时间先验的 CTC Viterbi。普通模式整段有序对齐（局部重跑只解码该行前后相邻行时间之间的一段）；LRC 增强模式按 `W_i = [effective_i − left, next_anchor + right]` 定位局部窗口，紧邻句联合对齐只提交目标句；第一句带时间的行之前的无时间行，窗口从音频开头开始。LRC 时间在音频结束之后的行（例如剪短的视频）不对齐，也不作为其他行的上下文，结果里给出提示。软锚点代价 `−λ·Huber((t − anchor)/σ)` 仅在首次进入句首 token 时计一次；硬锚点在允许区间外为 −∞。
- 间奏保护：一行之内的停顿按秒计代价（行与行之间的停顿不计），有人声分轨时再按分轨能量判断哪里没在唱（相对全曲演唱电平的软阈值，能容忍间奏里的乐器漏音），在没唱的地方放字或在行内停顿都要额外付代价，所以句尾的字不会被扔进间奏。LRC 里句后带时间的空行被当作句尾标记：该侧不再联合邻句，搜索窗口最多到标记后 6 秒。卡拉OK字幕里若一行中间仍有长停顿，停顿期间暂时隐藏该行。
- 检查与重试：覆盖率、异常短／长区间、句首偏差、窗口边缘拥挤、跨句冲突、上下文稳定性、单元内部长停顿（读音可能不符）、行内长停顿、单元落在人声分轨无声处、低置信度（`low_confidence`：单元的声学分数按整首歌的中位数 / MAD 算稳健 z 分数，低于 −4 的单元在一行里至少 2 个且占 30 % 时提示这一行，不触发重试；常见于英文和括号里的和声）；有限预算的候选重试（放宽容差、联合邻句、切换原曲／人声、已确认的读音候选），句首偏差相差不到 150 ms 的候选视为同等（软锚点没有这么准），不会因此替换原结果；明显分歧的候选保留供人工试听。没有模型 token 的单元（行末的 `っ`、模型拼不出的字符）只提示一次，不触发重试；有文字（例如数字 3人）却没有读音的片段不参与对齐，提示 `segment_no_reading`。
- 英文：拉丁字母写的英文单词即使读音写成假名（AI 注音给出 ウィル、ラブ），对齐时也用单词本身的字母（模型听到英文唱段时写出的是英文拼写，"i will give you all my love"，而不是假名的罗马字 "yuu ooru mai rabu"）。字母按各单元的罗马字切分给这些单元（ら "lo"、ぶ "ve"；ー 不分），字幕仍按假名显示。单个字母和按字母名读的大写词（R、OK = おーけー）仍用字母名。只有一个辅音的单元（"Spring" 的 ん "n"、ぐ "g"）本来就很短，不提示 `short_unit`。
- 结尾：后面没有歌词的解码窗口（歌曲最后一组行，一直到音频结束）允许路径在最后一个 token 之后进入“自由尾部”，每帧按 `max logp − 1` 计分，不再把歌词里没有的尾奏演唱硬算成空白（那样最后几行会被拉过整段尾奏）。
- 重试候选的比较：离 LRC 锚点超过 3 秒的候选算一个错误（不再只是和短单元一样的一个警告）；声学分数低于 −4 的单元（模型明显没听到）在比较时各算一个警告。
- 人工修改：重新对齐时，上一结果中的人工时间先套用再做检查；原曲换过时不套用（保留在修改历史中，提示 `manual_audio_changed`）；片段读音改了但单元数相同时按位置跟随（`manual_reading_changed`），无法对应的人工时间逐条列出（`manual_dropped`），不会悄悄丢失。锁定没有时间的单元会被拒绝。
- 尾音：关闭（默认）／保守裁短／基于人声能量的有限修正，记录原值、方法与原因，不覆盖人工锁。
- 人声混音：`mix = master × (p/100·V + q/100·I)`，防削波使用可见的共同母线增益，试听与导出同一规则。

## 中文与粤语

歌词语言 `LyricsDoc.language`（`ja` / `zh` / `yue` / `en` / `other`）决定注音规则，也决定默认后端。

- **识别**：有假名即日语；有汉字时，含粤语口语字（嘅 咗 喺 唔 冇 佢 哋 啲 嚟 睇 咁 乜 嗰 噉）即粤语，否则中文。用标准书面语唱的粤语歌（如《狮子山下》）没有这些口语字，程序认不出，需要手动改：读音页的“歌词语言”下拉框（`PUT /api/projects/<id>/lyrics/language`）。改语言后规则读音按新语言重新生成，人工 / AI / 确认过的读音不动（`reading.prepare.set_doc_language` 只改未被保护的片段的 `lang`，下一次 `prepare_doc` 才会重算，否则 `_refresh_unprotected` 会一直相信旧的 `seg.lang`）。
- **注音**：中文和粤语都是一个汉字一个 unit，reading 是不带声调的拼音 / 粤拼（我 ngo、香 hoeng、咗 zo）。粤拼来自 ToJyutping（`pip install 'milikara[yue]'`，自带词典、不联网；离线包已经带上），没装时退到 pycantonese，两者都没有就用拼音兜底并在诊断里说明。声调数字必须去掉：CTC 词表只有 a–z，`hoeng2` 的 2 会变成不存在的 token。
- **送进模型**：`NextFire/mms-300m-ForcedAligner-karaoke-ja-Latn` 的词表是 a–z，多字母的拼音串（`xiang`、`zoeng`）它拼不出来。转写层 `kara_align/reading/proxy.py` 把每个音节改写成日语拍的拼法：我 wo→`o`、想 xiang→`shan`、光 guang→`gan`、唔 m→`mu`、香 hoeng→`hen`、佢 keoi→`kui`；`is_mora_text()` 检查结果确实能拆成日语拍（粤语的塞音韵尾 -p/-t/-k 没有对应拍，保留为单独的字母）。profile `mixed-mora` 只改写 zh / yue 单元，日语行仍走 `ja-hepburn`（促音、长音规则不变），所以一行里 ja / zh / yue / en 可以混排。
- **后端**：`mms-mixed` 与 `mms-ja` 是同一份权重、同一个 revision，只是 profile 不同、声明支持 ja/zh/yue/en。歌词是中文 / 粤语而后端还是没人动过的默认值时，`service.apply_lyrics` 会自动切到 `mms-mixed` 并提示（`_auto_backend_for`）；用户自己选过后端或填了 `model_id` 就不再自动改。
- **第三个后端 `mms-fa`**：Meta 的 MMS 强制对齐器（`xycld/lyric-align-mms-fa` 的 ONNX 转换，revision 固定，CC-BY-NC-4.0，`pip install 'milikara[fa]'`，离线包已经带上）。它在 1130 种语言的**罗马字文本**上训练，拼音 / 粤拼字母正好就是它的输入，所以不需要拍转写 —— profile 用 `ja-hepburn`，中文 / 粤语单元在那里本来就输出小写字母。只用 onnxruntime，不需要 torch；INT8 权重 317 MB 首次使用时下载，CPU 上约 14× 实时（20 s 音频 1.4 s）。它的输出比模型多一列：导出时在 log-softmax 之后又接了一列恒为 0 的 `*`（概率 1，会赢下每次 argmax），`mms_fa.read_vocab` 把这列丢掉、按剩下的 28 列归一化，`-`（第 0 列）是 CTC 空白。帧长仍是 20 ms（hop 320、感受野 400，与 `conv_output_length` 一致），所以分块、缓存、检查都不用改。**它不是默认值**：自动切换只在 `mms-mixed` 和 `mms-ja` 之间发生，因为换到 `mms-fa` 意味着第一次对齐要下载 317 MB，这种事该由用户自己选。
- **代价**：转写丢掉声调、丢掉部分韵尾，`zoeng` 这样的音节被压成一两拍，所以中文 / 粤语的单元时长不能按日语的 `CheckConfig.min_unit_ms=40` 判断；一个汉字唱几个音（日语有 `ー` + `apply_holds`，中文没有对应物）仍然只能靠人工改时间。
- **校准**：`auto_calibrate` 在歌词含当前后端不支持的语言时把 `confident` 置为 false 并说明原因 —— 听不到这门语言的模型给出的句首时间是系统性偏差，不是整体偏移，按它平移会让整首歌错开。此时请换 `mms-mixed` / `mms-fa` 或手动校准。

实测（本地一次性评估，没有随仓库附歌曲）：把增强 LRC 里的逐字时间当作真值，只把行时间喂给对齐（普通 LRC），再比每个字亮起的时间。三首歌的歌词分别是粤语 302 字、国语 431 字、国语 433 字。表里是**减掉这首歌自己的中位偏移之后**的误差（相当于校准过）：三首歌的 LRC 相对音频分别差 +84…+100 / −190…−221 / −32…−58 ms，三种后端在这一点上互相一致，所以是歌与 LRC 的偏移，不是模型的偏差。

| 歌曲 | 配置 | 中位误差 | ≤100 ms | ≤200 ms | 最大 |
| --- | --- | --- | --- | --- | --- |
| 粤语 | mms-ja · 拼音读音（v1.3.0 的行为） | 68 ms | 64.9 % | 88.1 % | 964 ms |
| 粤语 | mms-mixed · 粤拼读音 · 拍转写 | 55 ms | 73.5 % | 92.4 % | 1035 ms |
| 粤语 | **mms-fa · 粤拼读音 · 原字母** | **54 ms** | **80.8 %** | **97.4 %** | **396 ms** |
| 国语一 | mms-ja · 拼音读音 | 73 ms | 61.0 % | 82.1 % | 11563 ms |
| 国语一 | mms-mixed · 拼音读音 · 拍转写 | 88 ms | 53.4 % | 72.4 % | 11622 ms |
| 国语一 | **mms-fa · 拼音读音 · 原字母** | **49 ms** | **80.3 %** | **94.7 %** | 9015 ms |
| 国语二 | mms-ja · 拼音读音 | 69 ms | 69.5 % | 90.8 % | 4442 ms |
| 国语二 | mms-mixed · 拼音读音 · 拍转写 | 61 ms | 73.0 % | 92.4 % | 4472 ms |
| 国语二 | **mms-fa · 拼音读音 · 原字母** | **44 ms** | **82.0 %** | **97.2 %** | **390 ms** |

结论：读音换成粤拼是粤语歌的第一笔收益（4 秒级的错行消失），拍转写再补一点；但两种走日语模型的做法都撞在“它没学过中文”这堵墙上。`mms-fa` 在三首歌、三个指标上都更好，尤其把多秒级的离群值压到 400 ms 左右（国语一那一行的 9 s 是一个没有演唱的版权 / 声明行，评估脚本的过滤器没排掉），这才是中文 / 粤语歌该用的后端。差量最小的是粤语的中位误差（54 vs 55 ms，打平），差得最多的是 ≤100 ms 的比例（粤语 74 %→81 %、国语 53 %→80 %）。两条老路线仍然保留：不装 `[fa]` 时它们对日语歌是必需的，也是 `mms-fa` 装不上时的退路。判别不出粤语的歌（用标准书面语写的粤语歌）一定要手动切“粤语”，否则走的是拼音那一行。

## 离线版的更新

`packaging/updater/update.py` 是更新程序（只用标准库）；打包时 `packaging/updater/build.py package` 在它前面加一行启动命令，生成 `更新.bat`（一行 cmd，Python 用 `-x` 跳过）和 `更新.command`（sh 行藏在 Python 字符串里），用文件夹里自带的 Python 运行，并写入 `version.json`（版本、平台、Windows 的版本、组件）。这两个文件不在仓库里，只在离线包和 Release 里。Windows 离线包有三个版本：CPU、NVIDIA（CUDA）和 AMD 显卡（ROCm，torch 来自 AMD 的软件源，包含 `windows-package.yml` 里 `ROCM_DEVICES` 列出的显卡系列）；没有 `version.json` 的旧文件夹按 torch 的版本号（`+cu…`、`+rocm…`）区分，更新时换上对应版本的使用说明。

发布 `v*` 标签时，`update-files.yml` 用 `build.py release` 上传：程序包 `MiliKara-<版本>-app.zip`（wheel、两种启动脚本和 fontconfig、各版本的使用说明、许可、manifest）、字体包、单独的更新程序（给没有它的旧文件夹）和 `manifest.json`（版本、标签、各文件的大小和 SHA-256）。更新程序读取最新 Release 的 manifest，比较 `version.json`（旧版没有：按 `kirakara-*.dist-info`、`KiraKara.bat` 推断），用 wheel 的 `Requires-Dist` 检查依赖是否都已满足（不满足则提示下载完整包），把原来的程序、启动脚本、说明移到 `update/backup/<版本>/` 后装入新版本，用新版本试启动，失败就放回。`MILIKARA_UPDATE_BASE` 可以换成镜像（测试里用本地文件夹）。程序本身在打开时通过 `/api/update` 读取同一个 manifest，提示有新版本。

诊断：`milikara serve` 把失败的任务 / 操作（含 traceback）和服务的错误写到 `~/.kara_align/logs/milikara.log`（1 MB 轮换，保留 3 份）；`/api/diagnostics` 生成一份可以直接粘贴的报告（版本、系统、Python、torch / CUDA / ROCm / MPS、ffmpeg 与 libass、视频编码器、主要设置、失败任务的步骤和详情、日志末尾），用户目录替换为 `~`，不含 API Key。

磁盘空间（`kara_align/storage.py`）：项目文件夹按条目分成原曲和视频、分轨、背景、导出、没有条目指向的文件（`unused`）和其他；残留文件还包括已导入任务的上传副本、没有项目文件的项目文件夹、`.deleted-*` 文件夹（10 分钟内的新文件不算，可能正在上传或导入）。替换原曲、视频、分轨或背景时，旧文件在没有别的条目指向时立即删除；删除项目时一起删除只属于它的播放缓存和波形缓存（按音频 sha256，别的项目用到的保留）。有任务或操作在处理的项目不能清理，缓存在有任何任务运行时不能清理。

烧录的视频编码：设置 `hardware_encoding`（默认开）时依次尝试 `h264_nvenc`、`h264_qsv`、`h264_amf`、`h264_videotoolbox`，每个先编码几帧确认可用（结果缓存）；NVENC / QSV / AMF 用恒定质量，VideoToolbox 按画面面积给码率（1080p 标准 10 Mbit/s、高 16 Mbit/s）。macOS 上只在需要解码原视频 / 背景视频时用 VideoToolbox（实测 Apple Silicon 上纯色背景 libx264 更快，60 秒 1080p：6.4 s 对 8.6 s；有 MV 时 10.3 s 对 8.7 s）。显卡编码烧录失败时自动用 libx264 重来。

## 开发与测试

```bash
.venv/bin/pytest            # 默认不跑需要网络 / 模型权重的测试
.venv/bin/pytest -m ml      # 需要已下载的模型
```

HTTP 接口见 [HTTP API](api.md)。

### WebUI 前端

源码在 `frontend/`（Vite + React + TypeScript + Tailwind），构建产物提交在 `kara_align/web/static/`，因此只使用 Python 时不需要 Node。修改前端后：

```bash
cd frontend
npm install
npm run dev        # 开发：http://localhost:5173，/api 代理到 127.0.0.1:8799（KARA_API_PORT 可改）
npm run build      # 类型检查并输出到 kara_align/web/static
```

开发时另开一个终端运行 `milikara serve --port 8799`。

AI 命令行（`kara_align/reading/cli_locate.py`）：Claude Code / Codex 可以来自 PATH、桌面应用自带的一份（Claude 桌面版把 Claude Code 放在数据目录 `…/Claude/claude-code/<版本>/`，ChatGPT / Codex 桌面版在资源里带 `codex-cli`），或 Windows 上的 WSL，也可以手动指定或填写路径。WSL 里的程序经 `wsl.exe -e sh -c` 启动，先用用户的登录 shell（`-lic`，标准输入为 /dev/null）读出 PATH，所以 nvm、`~/.local/bin` 里的命令也能找到。输出用标记包住，shell 启动时打印的内容不会混进来。运行时间由 WSL 里的 `timeout` 限制，pid 记在 WSL 的 /tmp，取消时从外面结束它（只结束 `wsl.exe` 不一定能结束里面的进程）；Codex 的 `-o` 回复文件写在 WSL 的临时目录，读完打印在第二个标记之后。
