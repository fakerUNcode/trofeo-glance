# Trofeo Glance v2.1 — 利民 TROFEO VISION 9.16 LCD 跨平台智控与设计工坊

支持 **Windows（原生 WinUSB 免驱）** 与 **macOS（libusb / PyUSB）** 驱动 **利民（Thermalright）TROFEO VISION 9.16 LCD WHITE（1920×462，`0416:5408`）**。

## 核心特性

- **公司级独特设计语言主题**：内置水泥白磨砂（匹配白色喷漆外壳）、Google Gemini、Apple Liquid Glass、Claude Paper、Figma Canvas、Vercel Geist、Stripe Mesh、Linear Dark 等 `VoltAgent/awesome-design-md` 精选设计语言。
- **官方矢量品牌图标 + 固定任务状态字色**：集成官方矢量商标，任务状态短语与重要提示词字色始终严格按运行状态变化，不随主题改变。
- **多项目 1:1 分屏 & Board 看板**：2 个项目自动 **1:1 左右分屏**，3+ 自动滚动；Board 实时展示当前模型、工作 Step 与 5h/周额度或真实用量。
- **极简拖拽 Studio + 25 个组件预览图**：组件预览图直接拖入任意分栏，支持垂直分割、调节屏幕亮度（15%–100%）、佐仓双叶默认宠物与自定义导入。
- **关闭窗口依然生效**：静默后台守护进程维持硬件帧流并支持开机自启。

## 快速开始

1. 退出利民官方 `TRCC`（释放 `0416:5408` USB 占用）。
2. 从 [GitHub Releases](https://github.com/fakerUNcode/trofeo-glance/releases) 下载对应平台包：
   - **Windows (`win64`)**：解压运行 `TrofeoGlanceStudio.exe`。
   - **macOS (`macos-arm64`)**：双击 `install_macos.command` 安装至 `/Applications/TrofeoGlance` 并开启 LaunchAgent 自启。
