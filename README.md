# Trofeo Glance v3.1.1 — 利民 TROFEO VISION 9.16 LCD 跨平台智控与设计工坊

支持 **Windows（原生 WinUSB 免驱）** 与 **macOS（libusb / PyUSB）** 驱动 **利民（Thermalright）TROFEO VISION 9.16 LCD WHITE（1920×462，`0416:5408`）**。

## 核心特性

- **硬件最大帧率自适应 + 原速 60 帧丝滑补帧**：支持 `--probe-fps` 与 Studio 一键实测硬件 USB 吞吐上限，采用 WinUSB 零拷贝发送与异步单槽推流；支持 `fps_mode: "max"` 自动跑满屏幕硬件上限，并通过 **预乘 Alpha 双向光流补帧**（宠物）、**`vinyl_phase_s` 恒速旋转 + 暂停定格**（黑胶）、**静态底图缓存 + 原速插帧**（昼夜全景窗/GIF/视频）实现 1.0× 原速播放且绝不加速。
- **自由画布与动态背景引擎**：支持分栏网格与自由像素画布双模式，内置真实天气昼夜全景窗（晴/雨/雪/雾 + 昼/夜/黄昏）、GIF/WebP/视频背景与自由贴纸。
- **多场景自动化引擎 + AI 紧急事件横幅**：支持按前台进程、窗口标题、全屏游戏、音乐播放、键鼠闲置、天气与时段自动防抖切换场景，并在非 AI 场景自动弹出 5 秒顶部紧急审批/报错提示横幅。
- **黑胶歌词频谱 & 离屏 Web 插件**：原生对接 Windows SMTC 媒体信息、WASAPI Loopback 48 频段实时频谱、本地/在线 LRC 同步歌词，以及 Edge/Chrome 离屏 WebView 3D 星海/HTML 插件。
- **公司级独特设计语言主题 + 多项目 1:1 分屏**：内置水泥白磨砂、Google Gemini、Apple Liquid Glass、Claude Paper、Figma Canvas、Vercel Geist、Stripe Mesh、Linear Dark、机场翻牌、山手线电车等 24+ 主题，官方矢量品牌图标，2 个项目自动 **1:1 左右分屏**，实时展示模型、工作 Step 与 5h/周额度。
- **全元素鼠标自由拖拽 + 小屏字体自适应排版**：支持在顶部屏幕预览上直接用鼠标拖拽调整时钟、宠物、天气与所有卡片的位置和大小；支持全局与单卡片字号缩放（75%–150%）及加粗开关，自动适配紧凑小屏；支持底部拖卡片边缘自动上滚。
- **防卡 Logo 自愈 + 一键唤醒屏幕**：关闭时等待完整帧传输结束再释放 WinUSB 句柄，连接阶段自动执行 IN FIFO 排空、管道复位与 EP0 控制复位；Studio 与托盘菜单内置 **「⚡ 一键唤醒屏幕」**，极端卡死时可一键软重启 USB 端口无需手动拔插。
- **跨平台天气 & 音乐自动切场景 & 一键自动更新**：修复 macOS SSL/IP 天气定位与缓存路径；无运行智能体时看板显示「当前无任务」；修复 SMTC 多会话优先与国产播放器兜底切黑胶场景；内置 GitHub Releases 自动推送、忽略版本记忆与一键下载安装重启。
- **静默后台守护 + 开机自启**：关闭 Studio 窗口依然维持硬件帧流与 HTTP 预览/MJPEG 推流（`/frame.jpg`、`/stream.mjpg`）。

## 快速开始

1. 退出利民官方 `TRCC`（释放 `0416:5408` USB 占用）。
2. 从 [GitHub Releases](https://github.com/fakerUNcode/trofeo-glance/releases) 下载对应平台包：
   - **Windows (`win64`)**：解压运行 `TrofeoGlanceStudio.exe`。
   - **macOS (`macos-arm64`)**：双击 `install_macos.command` 安装至 `/Applications/TrofeoGlance` 并开启 LaunchAgent 自启。
