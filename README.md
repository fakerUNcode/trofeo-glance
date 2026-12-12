# Trofeo Glance v2.0 — 利民 TROFEO VISION 9.16 LCD WHITE 桌面设计工坊与智控面板

专为 **利民（Thermalright）TROFEO VISION 9.16 LCD WHITE（1920×462，USB `0416:5408`）** 打造的桌面智能体看板与自由布局设计软件，融合了 [Glance](https://glance.show/zh-CN) 的状态视觉哲学、[VoltAgent/awesome-design-md](https://github.com/VoltAgent/awesome-design-md) 主题体系与 [PetDex](https://petdex.dev/zh/pets/spritesheet-3) 桌面宠物生态。

## 核心特性

- **水泥白磨砂玻璃视觉**：默认采用贴合利民白色喷漆外壳的水泥白底色 + 高斯模糊磨砂玻璃卡片，内置 **24 套 `VoltAgent/awesome-design-md` 主题预览图** 并支持在线导入任意 `DESIGN.md` 主题。
- **官方矢量品牌图标 + 固定任务状态字色**：集成官方矢量商标（Claude、OpenAI/Codex、Gemini、Antigravity、Kiro、Cursor、DeepSeek、Qwen、Kimi、TRAE 等），无论切换何种主题，任务状态短语与提示词字色始终严格按运行状态高亮。
- **多项目 1:1 分屏与滚动显示**：单个项目全宽展示；2 个项目自动 **1:1 左右分屏** 显示项目名与状态；超过 2 个项目自动分页滚动显示。
- **Board 综合看板**：实时展示当前使用模型、工作 Step 以及 5 小时 / 本周剩余额度或真实 Token/步数消耗（拒绝虚假 `0%`）。
- **24+ 自由拖拽与分割模块 + 硬件调光**：GUI Studio 支持自由增删分栏、拖动排序、调整比例与垂直分割，提供 CPU/GPU/内存/网络/磁盘/番茄钟/倒计时/Git/世界时钟等 24+ 信息流模块，支持硬件亮度（15%–100%）与磨砂模糊度调节。
- **桌面宠物工坊（默认佐仓双叶 `spritesheet-3`）**：支持在智能体/Board/时钟或独立模块位置嵌入宠物，并支持一键上传 `.zip` / `.webp` / `.gif` / `.png` 或粘贴 `petdex.dev` 链接傻瓜式导入。
- **原生 WinUSB 免驱直连 + 关闭 GUI 后静默生效**：无需第三方驱动（直接调用 Windows 原生 `winusb.dll`），调整后设置实时写入本地配置文件并由静默后台守护进程持续维持屏幕刷新（关闭设计器窗口或重启开机均可自动生效）。

> **关于「不开任何软件纯脱机显示」的硬件说明**：利民 `0416:5408` 屏幕固件自身不含独立联网芯片，且断帧约 2–3 秒会自动回退原厂 Logo；本软件通过「GUI 设计器 + 静默无感后台守护进程」分离架构实现**免装驱动**及**关闭软件界面后依然持续生效**的体验。

## 快速开始

1. 退出利民官方 `TRCC`（释放 `0416:5408` USB 占用）。
2. 从 [GitHub Releases](https://github.com/fakerUNcode/trofeo-glance/releases) 下载压缩包解压运行 `TrofeoGlanceStudio.exe`（或本机直接打开桌面快捷方式 `Trofeo Glance Studio`）。
3. 如需接入外部脚本：可调用 `POST http://127.0.0.1:8765/api/hook/<provider>` 或使用 `emit.py`。
